from __future__ import annotations

import ast
import csv
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import unescape as html_unescape
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any
from urllib.parse import parse_qs, parse_qsl, quote_plus, urlparse

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from migration_toolkit.audit import (
    INSTITUTION_ONLY_PLACES_SQL,
    KEPT_ORIGIN_COUNT_SQL,
    KEPT_PLACE_COUNT_SQL,
    ORIGIN_PLACES_SQL,
    PUBLICATION_AUTHOR_POLICIES,
    PUBLICATION_AUTHOR_POLICY_FALLBACK,
    PUBLICATION_AUTHOR_POLICY_LEGACY_ID,
    PUBLICATION_AUTHOR_POLICY_USERNAME,
    PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
    LegacyMigrationAuditError,
    PublicationAuthorPolicy,
    configure_read_only_session,
    database_name,
    legacy_url_from_env,
    report_to_dict,
    require_tables,
    run_audit,
    target_url_from_env,
)
from migration_toolkit.backend_contract import (
    DEFAULT_HISTORICAL_ITEM_TYPE_LABELS,
    BackendContract,
    BackendContractError,
    backend_choice_values,
    load_backend_contract,
)
from migration_toolkit.carousel import CarouselImagePathError, CarouselTitleError, carousel_image_path, carousel_title
from migration_toolkit.copyright_notices import copyright_notice
from migration_toolkit.dates import (
    UNREAD,
    Current,
    DatesPlan,
    DateWrites,
    FreeDate,
    LegacyDate,
    TargetDates,
    date_years,
    plan_date_writes,
    plan_dates,
    ref_label,
)
from migration_toolkit.hand_descriptions import (
    HandDescriptionsPlan,
    HandDescriptionWrites,
    TargetHandDescription,
    TargetHandDescriptions,
    plan_hand_description_writes,
    plan_hand_descriptions,
)
from migration_toolkit.pages import (
    LEGACY_STATUS_DRAFT,
    LEGACY_STATUS_PUBLISHED,
    TARGET_STATUS_DRAFT,
    TARGET_STATUS_PUBLISHED,
    PagesConfig,
    PagesConfigError,
    PagesPlan,
    load_pages_config,
    merge_nav_order,
    plan_pages,
)
from migration_toolkit.publication_tags import PublicationTagWrites, plan_publication_tag_writes
from migration_toolkit.source_mapping import (
    BUILTIN_CHARACTER_TYPES,
    BUILTIN_REPOSITORY_LABEL_FALLBACKS_BY_ID,
    DEFAULT_SOURCE_MAPPING,
    ITEM_PART_LINKS_SQL,
    SourceMapping,
    SourceMappingError,
    load_source_mapping,
    resolve_item_part_links,
)
from migration_toolkit.texts import (
    TargetText,
    TargetTextLink,
    TargetTexts,
    TextsPlan,
    TextWrites,
    plan_text_writes,
    plan_texts,
)


class LegacyMigrationImportError(RuntimeError):
    pass


class CharacterTypeError(ValueError):
    """A legacy character type cannot be mapped to the reviewed target values."""


class HistoricalItemTypeError(ValueError):
    """A legacy historical item type cannot be mapped to current backend choices."""


class PublicationStatusError(ValueError):
    pass


YEAR_RE = re.compile(r"(?<!\d)([1-2]\d{3}|[5-9]\d{2})(?!\d)")
LEGACY_IMAGE_EXTENSIONS = frozenset({".jp2", ".tif", ".tiff", ".jpg", ".jpeg", ".png"})
PUBLICATION_DIGIPAL_HREF_RE = re.compile(
    r"(?P<prefix>\bhref\s*=\s*)(?P<quote>[\"'])"
    r"(?P<url>(?:https?://[^\"']+?)?/digipal/page/(?P<image_id>\d+)/?(?:\?(?P<query>[^\"']*))?)"
    r"(?P=quote)",
    re.IGNORECASE,
)
PUBLICATION_DIGIPAL_MANUSCRIPT_HREF_RE = re.compile(
    r"(?P<prefix>\bhref\s*=\s*)(?P<quote>[\"'])"
    r"(?P<url>(?:https?://[^\"']+?)?/digipal/manuscripts/(?P<item_part_id>\d+)/?"
    r"(?:(?P<texts_path>texts/view)/?(?:\?(?P<query>[^\"']*))?)?)"
    r"(?P=quote)",
    re.IGNORECASE,
)
PUBLICATION_SHORT_HREF_RE = re.compile(
    r"(?P<prefix>\bhref\s*=\s*)(?P<quote>[\"'])"
    r"(?P<url>https?://goo\.gl/[A-Za-z0-9_-]+)/?"
    r"(?P=quote)",
    re.IGNORECASE,
)
PUBLICATION_PROJECT_URL_ATTR_RE = re.compile(
    r"(?P<prefix>\b(?:href|src|action)\s*=\s*)(?P<quote>[\"'])(?P<url>[^\"']+)(?P=quote)",
    re.IGNORECASE,
)
PUBLICATION_DIGIPAL_URL_RE = re.compile(r"/digipal/page/\d+/?(?:\?[^#\s<]*)?", re.IGNORECASE)
PUBLICATION_LEGACY_MEDIA_URL_RE = re.compile(
    r"https?://(?:www\.)?modelsofauthority\.ac\.uk(?P<path>/media/uploads/)",
    re.IGNORECASE,
)
PUBLICATION_DEAD_STORIFY_EMBED_RE = re.compile(
    r"\s*<div\b(?=[^>]*\bclass\s*=\s*([\"'])[^\"']*\bstorify\b[^\"']*\1)[^>]*>\s*"
    r"<iframe\b(?=[^>]*\bsrc\s*=\s*([\"'])(?:(?:https?:)?//)?storify\.com/[^\"']*\2)"
    r"[\s\S]*?</iframe>\s*(?:\[[\s\S]*?Storify[\s\S]*?\])?\s*</div>",
    re.IGNORECASE,
)
CAROUSEL_LEGACY_PAGE_PATH_RE = re.compile(r"^/digipal/page/(?P<image_id>\d+)$", re.IGNORECASE)
CAROUSEL_LEGACY_MANUSCRIPT_PATH_RE = re.compile(
    r"^/digipal/manuscripts/(?P<item_part_id>\d+)(?:/(?P<texts_path>texts/view))?$",
    re.IGNORECASE,
)
CAROUSEL_LEGACY_SEARCH_PATH = "/digipal/search/facets"
# Built-in defaults; a source mapping file (migration_toolkit.source_mapping) replaces them.
REVIEWED_CHARACTER_TYPES = frozenset(BUILTIN_CHARACTER_TYPES)
REVIEWED_REPOSITORY_LABEL_FALLBACKS_BY_ID = dict(BUILTIN_REPOSITORY_LABEL_FALLBACKS_BY_ID)
DEFAULT_HISTORICAL_ITEM_TYPE_VALUES = backend_choice_values(DEFAULT_HISTORICAL_ITEM_TYPE_LABELS)
CAROUSEL_CURRENT_ABOUT_PATH = "/about/about-the-project"
CAROUSEL_LEGACY_SEARCH_IGNORED_PARAMS = {
    "@xp_allograph",
    "@xp_result_type",
    "img_is_public",
    "page",
    "pgs",
    "result_type",
    "view",
}
# Only current-project legacy hosts are rewritten. DigiPal and Exon
# Domesday publication links are historical external references and are
# preserved exactly as stored in the legacy content.
PUBLICATION_OLD_PROJECT_HOSTS = (
    "http://www.modelsofauthority.ac.uk",
    "https://www.modelsofauthority.ac.uk",
    "https://mofa-stg.dighum.kcl.ac.uk",
)
PUBLICATION_LEGACY_HOSTS = PUBLICATION_OLD_PROJECT_HOSTS
PUBLICATION_OLD_PROJECT_NETLOCS = frozenset(urlparse(host).netloc.lower() for host in PUBLICATION_OLD_PROJECT_HOSTS)
PUBLICATION_EXTERNAL_REFERENCE_HOSTS = (
    "http://digipal.eu",
    "https://digipal.eu",
    "http://www.digipal.eu",
    "https://www.digipal.eu",
    "http://exondomesday.ac.uk",
    "https://exondomesday.ac.uk",
    "http://www.exondomesday.ac.uk",
    "https://www.exondomesday.ac.uk",
)
PUBLICATION_EXTERNAL_REFERENCE_NETLOCS = frozenset(
    urlparse(host).netloc.lower() for host in PUBLICATION_EXTERNAL_REFERENCE_HOSTS
)
PUBLICATION_MOA_HOSTS = (
    "http://www.modelsofauthority.ac.uk",
    "https://www.modelsofauthority.ac.uk",
)
PUBLICATION_LEGACY_ABOUT_PATH_REWRITES = {
    "/about/project-team/": "/about/about-the-project",
}
PUBLICATION_LEGACY_MOA_PATH_REWRITES = {
    "/events/conferece/": "/publications/news/models-of-authority-public-conference",
    "/events/exhibition/": "/publications/news/models-of-authority-exhibition-at-the-nrs-now-open",
}
PUBLICATION_LEGACY_BLOG_CATEGORY_REWRITES = {
    "/blog/category/blog/": "/publications/blogs",
    "/blog/category/news/": "/publications/news",
    "/blog/category/feature-of-the-month/": "/publications/feature",
}
PUBLICATION_LEGACY_MANUAL_BLOG_SLUG_REWRITES = {
    "digipal-wins-inaugural-maa-digital-humanities-prize": (
        "/publications/news/software-behind-models-of-authority-website-wins-inaugural-maa-digital-humanities-prize"
    ),
}
PUBLICATION_LEGACY_EXACT_URL_REWRITES = {
    "http://www.modelsofauthority.ac.uk": "/",
    "http://www.modelsofauthority.ac.uk/": "/",
    "https://www.modelsofauthority.ac.uk": "/",
    "https://www.modelsofauthority.ac.uk/": "/",
}
PUBLICATION_LEGACY_SEARCH_URL_REWRITES = {
    "/digipal/search/facets/?img_is_public=1&result_type=images"
    "&repo_place=Edinburgh%2C+National+Library+of+Scotland&pgs=90&page=1&view=grid": (
        "/search/images?selected_facets=repository_city_exact:Edinburgh"
        "&selected_facets=repository_name_exact:National+Library+of+Scotland&limit=90&offset=0&view=grid"
    ),
    "/digipal/search/facets/?page=1&result_type=images&img_is_public=1&view=grid": (
        "/search/images?limit=20&offset=0&view=grid"
    ),
    "/digipal/search/facets/?result_type=manuscripts&page=1&pgs=100&img_is_public=1&view=grid": (
        "/search/manuscripts?limit=100&offset=0&view=grid"
    ),
    "http://www.modelsofauthority.ac.uk/digipal/search/facets/?allograph=m&page=1&img_is_public=1"
    "&locus=face&_st_allograph=o&chartype=letter&feature=final+limb+extended%2C+turned+left"
    "&view=grid&result_type=graphs&_xp_allograph=1": (
        "/search/graphs?selected_facets=allograph_exact:m&selected_facets=locus_exact:face"
        "&selected_facets=character_type_exact:Minuscule+Letter"
        "&selected_facets=component_features_exact:Limb+-+extended+and+turned+to+left"
        "&limit=20&offset=0&view=grid"
    ),
    "http://www.modelsofauthority.ac.uk/digipal/search/facets/?sort=content&clause_type=Person+Name"
    "&result_type=people&img_is_public=1&locus=face&pgs=100&text_type=Transcription&page=1&view=images": (
        "/search/people?selected_facets=person_type_exact:name"
        "&selected_facets=text_type_exact:Transcription&limit=100&offset=0&ordering=name&view=table"
    ),
    "http://www.modelsofauthority.ac.uk/digipal/search/facets/?view=grid&result_type=texts"
    "&img_is_public=1&&pgs=100": "/search/texts?limit=100&offset=0&view=table",
    "https://mofa-stg.dighum.kcl.ac.uk/digipal/search/facets/?terms=%22dei+gratia%22"
    "&hi_date_diff_op=lte&page=1&wr=0result_type%3Dtexts&view=snippet&result_type=texts&pgs=10": (
        "/search/texts?q=%22dei+gratia%22&limit=10&offset=0&view=table"
    ),
}
PUBLICATION_SHORT_IMAGE_IDS = {
    "http://goo.gl/75dkrk": 5483,
    "http://goo.gl/toqjaq": 5483,
    "http://goo.gl/dxvvrb": 88,
}
PUBLICATION_TEXT_LOCUS_ALIASES = {
    "recto": "face",
    "r": "face",
    "verso": "dorse",
    "v": "dorse",
}

DESCRIPTION_POLICY_FAIL = "fail"
DESCRIPTION_POLICY_SKIP = "skip"
DESCRIPTION_POLICIES: tuple[str, ...] = (DESCRIPTION_POLICY_FAIL, DESCRIPTION_POLICY_SKIP)
CATALOGUE_NUMBER_POLICY_SKIP_UNSUPPORTED = "skip-unsupported"

PHASE_ORDER: tuple[str, ...] = (
    "core_vocabularies",
    "copyright_notices",
    "symbols",
    "manuscripts",
    "scribes_hands",
    "dates",
    "texts",
    "hand_descriptions",
    "image_text",
    "annotations",
    "publications",
    "publication_tags",
    "pages",
    "target_only",
)

LEGACY_PAGES_TABLES: set[str] = {"pages_page", "pages_richtextpage"}

REQUIRED_LEGACY_TABLES: set[str] = {
    "auth_user",
    "blog_blogcategory",
    "blog_blogpost",
    "blog_blogpost_categories",
    "django_content_type",
    "digipal_allograph",
    "digipal_allograph_aspects",
    "digipal_allographcomponent",
    "digipal_allographcomponent_features",
    "digipal_annotation",
    "digipal_aspect",
    "digipal_carouselitem",
    "digipal_cataloguenumber",
    "digipal_character",
    "digipal_characterform",
    "digipal_component",
    "digipal_component_features",
    "digipal_currentitem",
    "digipal_date",
    "digipal_dateevidence",
    "digipal_description",
    "digipal_feature",
    "digipal_format",
    "digipal_graph",
    "digipal_graph_aspects",
    "digipal_graphcomponent",
    "digipal_graphcomponent_features",
    "digipal_hand",
    "digipal_hand_images",
    "digipal_handdescription",
    "digipal_hair",
    "digipal_historicalitem",
    "digipal_historicalitemdate",
    "digipal_historicalitemtype",
    "digipal_idiograph",
    "digipal_image",
    "digipal_institution",
    "digipal_itemorigin",
    "digipal_itempart",
    "digipal_itempartitem",
    "digipal_language",
    "digipal_mediapermission",
    "digipal_ontograph",
    "digipal_ontographtype",
    "digipal_place",
    "digipal_reference",
    "digipal_repository",
    "digipal_scribe",
    "digipal_script",
    "digipal_source",
    "digipal_text",
    "digipal_textitempart",
    "digipal_text_textcontent",
    "digipal_text_textcontenttype",
    "digipal_text_textcontentxml",
    "digipal_text_textcontentxmlstatus",
    "generic_assignedkeyword",
    "generic_keyword",
}

REQUIRED_TARGET_TABLES: set[str] = {
    "annotations_graph",
    "annotations_graph_positions",
    "annotations_graphcomponent",
    "annotations_graphcomponent_features",
    "auth_user",
    "common_appsettings",
    "common_date",
    "common_place",
    "common_sitelabel",
    "manuscripts_bibliographicsource",
    "manuscripts_cataloguenumber",
    "manuscripts_currentitem",
    "manuscripts_historicalitem",
    "manuscripts_historicalitemdescription",
    "manuscripts_historicalitemorigin",
    "manuscripts_historicalitemprobabledate",
    "manuscripts_imagetext",
    "manuscripts_itemformat",
    "manuscripts_itemimage",
    "manuscripts_itempart",
    "manuscripts_msdescarea",
    "manuscripts_repository",
    "manuscripts_text",
    "manuscripts_textitempart",
    "pages_page",
    "publications_carouselitem",
    "publications_event",
    "publications_partner",
    "publications_publication",
    "publications_publication_keywords",
    "publications_tagulous_publication_keywords",
    "scribes_hand",
    "scribes_hand_item_part_images",
    "scribes_handdescription",
    "scribes_handprobabledate",
    "scribes_scribe",
    "scribes_script",
    "symbols_structure_allograph",
    "symbols_structure_allographcomponent",
    "symbols_structure_allographcomponentfeature",
    "symbols_structure_allographposition",
    "symbols_structure_character",
    "symbols_structure_component",
    "symbols_structure_component_features",
    "symbols_structure_feature",
    "symbols_structure_position",
}

TARGET_DOMAIN_TABLES: tuple[str, ...] = (
    "common_date",
    "common_place",
    "manuscripts_itemformat",
    "manuscripts_bibliographicsource",
    "manuscripts_repository",
    "manuscripts_currentitem",
    "manuscripts_historicalitem",
    "manuscripts_historicalitemdescription",
    "manuscripts_cataloguenumber",
    "manuscripts_historicalitemorigin",
    "manuscripts_itempart",
    "manuscripts_msdescarea",
    "manuscripts_itemimage",
    "manuscripts_imagetext",
    "manuscripts_text",
    "manuscripts_textitempart",
    "scribes_scribe",
    "scribes_script",
    "scribes_hand",
    "scribes_handdescription",
    "scribes_hand_item_part_images",
    "manuscripts_historicalitemprobabledate",
    "scribes_handprobabledate",
    "symbols_structure_character",
    "symbols_structure_allograph",
    "symbols_structure_feature",
    "symbols_structure_component",
    "symbols_structure_component_features",
    "symbols_structure_allographcomponent",
    "symbols_structure_allographcomponentfeature",
    "symbols_structure_position",
    "symbols_structure_allographposition",
    "annotations_graph",
    "annotations_graphcomponent",
    "annotations_graphcomponent_features",
    "annotations_graph_positions",
    "publications_publication",
    "publications_publication_keywords",
    "publications_carouselitem",
    "publications_tagulous_publication_keywords",
)

SEQUENCE_TABLES: tuple[str, ...] = TARGET_DOMAIN_TABLES + (
    "publications_tagulous_publication_keywords",
    "publications_publication_keywords",
    "symbols_structure_allographposition",
    "annotations_graph_positions",
    "annotations_graphcomponent_features",
)

PUBLICATION_TAG_TABLES = ("publications_tagulous_publication_keywords", "publications_publication_keywords")

PHASE_TARGET_TABLES: dict[str, tuple[str, ...]] = {
    "core_vocabularies": (
        "common_date",
        "common_place",
        "manuscripts_itemformat",
        "manuscripts_bibliographicsource",
        "manuscripts_repository",
    ),
    # Fills in repositories that have no notice, so it never requires empty tables.
    "copyright_notices": (),
    "symbols": (
        "symbols_structure_character",
        "symbols_structure_allograph",
        "symbols_structure_feature",
        "symbols_structure_component",
        "symbols_structure_component_features",
        "symbols_structure_allographcomponent",
        "symbols_structure_allographcomponentfeature",
        "symbols_structure_position",
        "symbols_structure_allographposition",
    ),
    "manuscripts": (
        "manuscripts_currentitem",
        "manuscripts_historicalitem",
        "manuscripts_historicalitemdescription",
        "manuscripts_cataloguenumber",
        "manuscripts_historicalitemorigin",
        "manuscripts_itempart",
        "manuscripts_msdescarea",
        "manuscripts_itemimage",
    ),
    "scribes_hands": (
        "scribes_scribe",
        "scribes_script",
        "scribes_hand",
        "scribes_hand_item_part_images",
    ),
    "dates": (),
    "texts": (),
    "hand_descriptions": (),
    "image_text": ("manuscripts_imagetext",),
    "annotations": (
        "annotations_graph",
        "annotations_graphcomponent",
        "annotations_graphcomponent_features",
        "annotations_graph_positions",
    ),
    "publications": (
        "publications_tagulous_publication_keywords",
        "publications_publication",
        "publications_publication_keywords",
        "publications_carouselitem",
    ),
    # Fills in posts imported before, so it never requires empty tables.
    "publication_tags": (),
    # pages_page holds rows the backend seeds, so this phase never requires an
    # empty table: it inserts by slug and skips slugs the target already has.
    "pages": (),
    "target_only": (),
}

PUBLICATION_TAG_LINK_COUNT_SQL = (
    "SELECT count(*) "
    "FROM generic_assignedkeyword ak "
    "JOIN django_content_type ct ON ct.id = ak.content_type_id "
    "JOIN generic_keyword k ON k.id = ak.keyword_id "
    "JOIN blog_blogpost b ON b.id = ak.object_pk "
    "WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'"
)

SOURCE_COUNT_SQL: dict[str, dict[str, str]] = {
    "core_vocabularies": {
        "common_date": "SELECT count(*) FROM digipal_date",
        "common_place": KEPT_PLACE_COUNT_SQL,
        "manuscripts_itemformat": "SELECT count(*) FROM digipal_format",
        "manuscripts_bibliographicsource": "SELECT count(*) FROM digipal_source",
        "manuscripts_repository": "SELECT count(*) FROM digipal_repository",
    },
    "copyright_notices": {
        "manuscripts_repository": "SELECT count(*) FROM digipal_repository WHERE copyright_notice <> ''",
    },
    "symbols": {
        "symbols_structure_character": "SELECT count(*) FROM digipal_character",
        "symbols_structure_allograph": "SELECT count(*) FROM digipal_allograph",
        "symbols_structure_feature": "SELECT count(*) FROM digipal_feature",
        "symbols_structure_component": "SELECT count(*) FROM digipal_component",
        "symbols_structure_component_features": "SELECT count(*) FROM digipal_component_features",
        "symbols_structure_allographcomponent": "SELECT count(*) FROM digipal_allographcomponent WHERE id <> 46",
        "symbols_structure_allographcomponentfeature": (
            "SELECT count(*) FROM digipal_allographcomponent_features WHERE id <> 127"
        ),
        "symbols_structure_position": "SELECT count(*) FROM digipal_aspect",
        "symbols_structure_allographposition": "SELECT count(*) FROM digipal_allograph_aspects",
    },
    "manuscripts": {
        "manuscripts_currentitem": "SELECT count(*) FROM digipal_currentitem",
        "manuscripts_historicalitem": "SELECT count(*) FROM digipal_historicalitem",
        "manuscripts_historicalitemdescription": "SELECT count(*) FROM digipal_description",
        "manuscripts_cataloguenumber": (
            "SELECT count(*) FROM digipal_cataloguenumber c "
            "WHERE c.historical_item_id IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM digipal_historicalitem h WHERE h.id = c.historical_item_id)"
        ),
        "manuscripts_historicalitemorigin": KEPT_ORIGIN_COUNT_SQL,
        "manuscripts_itempart": (
            "SELECT count(*) + CASE WHEN EXISTS (SELECT 1 FROM digipal_image WHERE item_part_id IS NULL) "
            "THEN 1 ELSE 0 END FROM digipal_itempart"
        ),
        "manuscripts_itemimage": "SELECT count(*) FROM digipal_image",
    },
    "scribes_hands": {
        "scribes_scribe": "SELECT count(*) + 1 FROM digipal_scribe",
        "scribes_script": "SELECT count(*) FROM digipal_script",
        "scribes_hand": "SELECT count(*) FROM digipal_hand",
        "scribes_hand_item_part_images": "SELECT count(*) FROM digipal_hand_images",
    },
    "dates": {},
    "texts": {
        "manuscripts_text": "SELECT count(*) FROM digipal_text",
        "manuscripts_textitempart": "SELECT count(*) FROM digipal_textitempart",
    },
    "hand_descriptions": {
        "scribes_handdescription": "SELECT count(*) FROM digipal_handdescription",
        "scribes_hand": (
            "SELECT count(*) FROM digipal_hand WHERE concat_ws('', display_note, internal_note, comments) ~ '\\S'"
        ),
    },
    "image_text": {
        "manuscripts_imagetext": (
            "SELECT count(*) FROM digipal_text_textcontentxml WHERE content IS NOT NULL AND btrim(content) <> ''"
        ),
    },
    "annotations": {
        "annotations_graph": "SELECT count(*) FROM digipal_annotation",
        "annotations_graphcomponent": (
            "SELECT count(*) FROM ("
            "SELECT DISTINCT ON (a.id, gc.component_id) gc.id "
            "FROM digipal_graphcomponent gc "
            "JOIN digipal_annotation a ON a.graph_id = gc.graph_id "
            "ORDER BY a.id, gc.component_id, gc.id"
            ") x"
        ),
        "annotations_graphcomponent_features": (
            "WITH mapped_gc AS ("
            "SELECT gc.id, min(gc.id) OVER (PARTITION BY a.id, gc.component_id) AS target_gc_id "
            "FROM digipal_graphcomponent gc JOIN digipal_annotation a ON a.graph_id = gc.graph_id"
            ") "
            "SELECT count(*) FROM ("
            "SELECT DISTINCT mg.target_gc_id, gcf.feature_id "
            "FROM digipal_graphcomponent_features gcf JOIN mapped_gc mg ON mg.id = gcf.graphcomponent_id"
            ") x"
        ),
        "annotations_graph_positions": (
            "SELECT count(*) FROM ("
            "SELECT DISTINCT a.id, ga.aspect_id "
            "FROM digipal_graph_aspects ga JOIN digipal_annotation a ON a.graph_id = ga.graph_id"
            ") x"
        ),
    },
    "publications": {
        "publications_tagulous_publication_keywords": (
            "SELECT count(*) FROM ("
            "SELECT DISTINCT k.id "
            "FROM generic_assignedkeyword ak "
            "JOIN django_content_type ct ON ct.id = ak.content_type_id "
            "JOIN generic_keyword k ON k.id = ak.keyword_id "
            "JOIN blog_blogpost b ON b.id = ak.object_pk "
            "WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'"
            ") x"
        ),
        "publications_publication": "SELECT count(*) FROM blog_blogpost",
        "publications_publication_keywords": PUBLICATION_TAG_LINK_COUNT_SQL,
        "publications_carouselitem": "SELECT count(*) FROM digipal_carouselitem",
    },
    "publication_tags": {
        "publications_publication_keywords": PUBLICATION_TAG_LINK_COUNT_SQL,
    },
    "pages": {
        "pages_page": "SELECT count(*) FROM pages_page",
    },
    "target_only": {},
}

LEGACY_PAGES_SQL = """
SELECT
  p.id,
  p.parent_id,
  p._order AS sort_order,
  p.title,
  p.slug,
  p.content_model,
  p.status,
  p.login_required,
  p.in_menus,
  COALESCE(p.publish_date, p.created) AS created,
  p.publish_date,
  p.expiry_date,
  r.content
FROM pages_page p
LEFT JOIN pages_richtextpage r ON r.page_ptr_id = p.id
ORDER BY p.id
"""
SITE_FEATURES_SECTION_ORDER_KEY = "site_features.sectionOrder"
PAGES_SCHEMA_MISSING_MESSAGE = (
    "The target has no menu headings (pages_menuheading / pages_page.menu_heading_id); the pages phase needs the "
    "backend from archetype-pal/frontend#146. Migrate the target with that backend, or leave out --phase pages."
)
HAND_INTERNAL_NOTE_MISSING_MESSAGE = (
    "The target has no scribes_hand.internal_note; the hand_descriptions phase needs the backend from "
    "archetype-pal/backend#323. Migrate the target with that backend, or leave out --phase hand_descriptions."
)


@dataclass(frozen=True)
class ImportOptions:
    legacy_url: str | None = None
    target_url: str | None = None
    phases: tuple[str, ...] = ("all",)
    execute: bool = False
    allow_non_empty_target: bool = False
    allow_warnings: bool = False
    unsupported_description_policy: str = DESCRIPTION_POLICY_FAIL
    unsupported_description_output_path: Path | None = None
    publication_author_policy: str = PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK
    publication_author_id: int | None = None
    publication_author_username: str | None = None
    skip_post_audit: bool = False
    manifest_path: Path | None = None
    backend_root: Path | None = None
    pages_config_path: Path | None = None
    source_mapping_path: Path | None = None


@dataclass
class PhaseResult:
    key: str
    status: str
    started_at: str
    finished_at: str
    rows_planned: dict[str, int] = field(default_factory=dict)
    rows_imported: dict[str, int] = field(default_factory=dict)
    rows_skipped: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass
class ImportReport:
    dry_run: bool
    legacy_database: str
    target_database: str
    phases: list[PhaseResult]
    target_row_counts_before: dict[str, int]
    target_row_counts_after: dict[str, int]
    backend_contract: dict[str, Any] = field(default_factory=dict)
    import_policies: dict[str, Any] = field(default_factory=dict)
    generated_artifacts: list[dict[str, Any]] = field(default_factory=list)
    source_profile: dict[str, Any] = field(default_factory=dict)
    source_warnings: list[str] = field(default_factory=list)
    audit: dict[str, Any] | None = None

    @property
    def status(self) -> str:
        if any(phase.status == "fail" for phase in self.phases):
            return "fail"
        if self.audit and self.audit.get("status") == "fail":
            return "fail"
        if self.source_warnings:
            return "warn"
        if any(phase.status == "warn" for phase in self.phases):
            return "warn"
        if self.audit and self.audit.get("status") == "warn":
            return "warn"
        return "ok"


class ImportContext:
    def __init__(
        self,
        legacy_conn: Connection[Any],
        target_conn: Connection[Any],
        options: ImportOptions,
        backend_contract: BackendContract,
        publication_author_assignments: dict[int, int] | None = None,
        pages_config: PagesConfig | None = None,
        source_mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
    ) -> None:
        self.legacy_conn = legacy_conn
        self.target_conn = target_conn
        self.options = options
        self.backend_contract = backend_contract
        self.source_mapping = source_mapping
        self.publication_author_assignments = publication_author_assignments or {}
        self.pages_config = pages_config or PagesConfig()
        self.phase_warnings: list[str] = []
        self.dates_plan: DatesPlan | None = None
        self.texts_plan: TextsPlan | None = None
        self.hand_descriptions_plan: HandDescriptionsPlan | None = None


@dataclass(frozen=True)
class PublicationGraphLinkTarget:
    graph_id: int
    image_id: int


@dataclass
class PublicationLinkRewriteStats:
    legacy_href_count: int = 0
    rewritten_href_count: int = 0
    manuscript_href_count: int = 0
    rewritten_manuscript_href_count: int = 0
    short_href_count: int = 0
    rewritten_short_href_count: int = 0
    graph_href_count: int = 0
    resolved_graph_href_count: int = 0
    visible_text_rewrite_count: int = 0
    legacy_media_url_count: int = 0
    rewritten_media_url_count: int = 0
    dead_external_embed_count: int = 0
    removed_dead_external_embed_count: int = 0
    legacy_project_url_count: int = 0
    rewritten_project_url_count: int = 0
    report_only_project_urls: set[str] = field(default_factory=set)
    unresolved_graph_ids: set[int] = field(default_factory=set)
    unresolved_image_ids: set[int] = field(default_factory=set)
    unresolved_item_part_ids: set[int] = field(default_factory=set)
    unresolved_text_view_item_part_ids: set[int] = field(default_factory=set)

    def merge(self, other: PublicationLinkRewriteStats) -> None:
        self.legacy_href_count += other.legacy_href_count
        self.rewritten_href_count += other.rewritten_href_count
        self.manuscript_href_count += other.manuscript_href_count
        self.rewritten_manuscript_href_count += other.rewritten_manuscript_href_count
        self.short_href_count += other.short_href_count
        self.rewritten_short_href_count += other.rewritten_short_href_count
        self.graph_href_count += other.graph_href_count
        self.resolved_graph_href_count += other.resolved_graph_href_count
        self.visible_text_rewrite_count += other.visible_text_rewrite_count
        self.legacy_media_url_count += other.legacy_media_url_count
        self.rewritten_media_url_count += other.rewritten_media_url_count
        self.dead_external_embed_count += other.dead_external_embed_count
        self.removed_dead_external_embed_count += other.removed_dead_external_embed_count
        self.legacy_project_url_count += other.legacy_project_url_count
        self.rewritten_project_url_count += other.rewritten_project_url_count
        self.report_only_project_urls.update(other.report_only_project_urls)
        self.unresolved_graph_ids.update(other.unresolved_graph_ids)
        self.unresolved_image_ids.update(other.unresolved_image_ids)
        self.unresolved_item_part_ids.update(other.unresolved_item_part_ids)
        self.unresolved_text_view_item_part_ids.update(other.unresolved_text_view_item_part_ids)


def utc_now_iso() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat()


def expand_phases(phases: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    requested = tuple(phases) or ("all",)
    if "all" in requested:
        if len(requested) > 1:
            raise LegacyMigrationImportError("--phase all cannot be combined with other phases")
        return PHASE_ORDER

    unknown = sorted(set(requested) - set(PHASE_ORDER))
    if unknown:
        raise LegacyMigrationImportError(f"Unknown migration phase(s): {', '.join(unknown)}")

    ordered = [phase for phase in PHASE_ORDER if phase in requested]
    return tuple(ordered)


def parse_date_weights(
    date_text: str | None, min_weight: Any = None, max_weight: Any = None, weight: Any = None
) -> tuple[int, int]:
    if min_weight is not None and max_weight is not None:
        stored = int(min_weight), int(max_weight)
        # 0 to 0, and -5000 or 5000 for an open end, are placeholders and not years.
        if stored != (0, 0) and UNREAD[0] < stored[0] <= stored[1] < UNREAD[1]:
            return stored

    read_years = date_years(date_text)
    if read_years:
        return read_years

    years = [int(value) for value in YEAR_RE.findall(date_text or "")]
    if years:
        return min(years), max(years)

    fallback_values = [min_weight, max_weight, weight]
    numeric = [int(value) for value in fallback_values if value is not None]
    if numeric:
        return min(numeric), max(numeric)

    return 0, 0


def legacy_image_path(
    iipimage: str | None,
    image: str | None = None,
    *,
    image_id: int | None = None,
    mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> str:
    override = mapping.item_image_path_overrides.get(image_id) if image_id is not None else None
    if override is not None:
        iipimage, image = override.iipimage, None
    for value in (iipimage, image):
        path = _normalised_legacy_image_path(value)
        if path:
            return path
    return ""


def _normalised_legacy_image_path(value: Any) -> str:
    path = "" if value is None else str(value).strip()
    if path.startswith("jp2/"):
        path = path[4:]
    if not _is_media_relative_image_path(path):
        return ""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".tiff":
        return f"{path[:-5]}.jp2"
    if suffix == ".tif":
        return f"{path[:-4]}.jp2"
    return path


def _is_media_relative_image_path(path: str) -> bool:
    if not path or "\\" in path:
        return False
    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return False
    posix_path = PurePosixPath(path)
    return (
        not posix_path.is_absolute()
        and all(part not in {"", ".", ".."} for part in posix_path.parts)
        and posix_path.suffix.lower() in LEGACY_IMAGE_EXTENSIONS
    )


def _query_string(items: list[tuple[str, str]]) -> str:
    return "&".join(f"{quote_plus(key)}={quote_plus(value, safe=':')}" for key, value in items)


def _first_query_value(query_pairs: list[tuple[str, str]], key: str) -> str | None:
    for candidate_key, value in query_pairs:
        if candidate_key == key:
            return value
    return None


def _positive_int(value: str | None, default: int) -> int:
    try:
        parsed = int(value or "")
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def _current_carousel_search_view(raw: str | None, result_type: str) -> str:
    value = (raw or "").strip().lower()
    if value == "list":
        return "table"
    if value in {"table", "grid"}:
        return value
    if result_type == "graphs" and value in {"timeline", "distribution", "map"}:
        return value
    return "table"


def _rewrite_legacy_carousel_search_url(path: str, query: str) -> str | None:
    if path.rstrip("/") != CAROUSEL_LEGACY_SEARCH_PATH:
        return None

    query_pairs = parse_qsl(query, keep_blank_values=True)
    result_type = (_first_query_value(query_pairs, "result_type") or "").strip().lower()
    if result_type not in {"images", "graphs"}:
        return None

    selected_facets: list[str] = []
    unsupported_params: set[str] = set()
    for key, value in query_pairs:
        if key == "repo_place":
            city, separator, repository_name = value.partition(",")
            if not separator:
                unsupported_params.add(key)
                continue
            selected_facets.append(f"repository_city_exact:{city.strip()}")
            selected_facets.append(f"repository_name_exact:{repository_name.strip()}")
        elif key == "hi_type":
            selected_facets.append(f"type_exact:{value.strip()}")
        elif key == "allograph":
            selected_facets.append(f"allograph_exact:{value.strip()}")
        elif key not in CAROUSEL_LEGACY_SEARCH_IGNORED_PARAMS and value.strip():
            unsupported_params.add(key)

    if unsupported_params:
        return None

    limit = _positive_int(_first_query_value(query_pairs, "pgs"), 20)
    page = _positive_int(_first_query_value(query_pairs, "page"), 1)
    view = _current_carousel_search_view(_first_query_value(query_pairs, "view"), result_type)

    current_query_pairs = [("selected_facets", facet) for facet in selected_facets if facet.split(":", 1)[1]]
    current_query_pairs.extend(
        [
            ("limit", str(limit)),
            ("offset", str((page - 1) * limit)),
            ("view", view),
        ]
    )
    return f"/search/{result_type}?{_query_string(current_query_pairs)}"


def _rewrite_legacy_carousel_page_url(
    path: str,
    query: str,
    image_item_part_by_id: dict[int, int],
    graph_targets: dict[int, PublicationGraphLinkTarget],
) -> str | None:
    match = CAROUSEL_LEGACY_PAGE_PATH_RE.fullmatch(path.rstrip("/"))
    if match is None:
        return None

    new_image_id = int(match.group("image_id"))
    old_graph_id = _publication_legacy_graph_id(query)
    new_graph_id: int | None = None

    if old_graph_id is not None:
        graph_target = graph_targets.get(old_graph_id)
        if graph_target is not None and graph_target.image_id in image_item_part_by_id:
            new_image_id = graph_target.image_id
            new_graph_id = graph_target.graph_id

    item_part_id = image_item_part_by_id.get(new_image_id)
    if item_part_id is None:
        return None

    return _publication_route(item_part_id, new_image_id, new_graph_id)


def _rewrite_legacy_carousel_manuscript_url(
    path: str,
    query: str,
    item_part_ids: set[int],
    item_part_image_by_locus: dict[int, dict[str, int]],
) -> str | None:
    match = CAROUSEL_LEGACY_MANUSCRIPT_PATH_RE.fullmatch(path.rstrip("/"))
    if match is None:
        return None

    item_part_id = int(match.group("item_part_id"))
    if item_part_id not in item_part_ids:
        return None

    if not match.group("texts_path"):
        return f"/manuscripts/{item_part_id}"

    image_id = _publication_text_view_image_id(item_part_id, query, item_part_image_by_locus)
    if image_id is None:
        return None
    return _publication_text_route(item_part_id, image_id)


def carousel_url(
    link: str | None,
    image_item_part_by_id: dict[int, int] | None = None,
    graph_targets: dict[int, PublicationGraphLinkTarget] | None = None,
    item_part_ids: set[int] | None = None,
    item_part_image_by_locus: dict[int, dict[str, int]] | None = None,
) -> str:
    value = html_unescape(link or "").strip()
    if not value:
        return ""

    parsed = urlparse(value)
    path = parsed.path

    if path in {"/about", "/about/"}:
        return CAROUSEL_CURRENT_ABOUT_PATH
    if path.startswith("/digipal/collection/"):
        return ""

    rewritten = _rewrite_legacy_carousel_search_url(path, parsed.query)
    if rewritten is not None:
        return rewritten

    image_map = image_item_part_by_id or {}
    graph_map = graph_targets or {}
    rewritten = _rewrite_legacy_carousel_page_url(path, parsed.query, image_map, graph_map)
    if rewritten is not None:
        return rewritten

    resolved_item_part_ids = set(item_part_ids or set())
    resolved_item_part_ids.update(image_map.values())
    text_image_by_locus = item_part_image_by_locus or {}
    rewritten = _rewrite_legacy_carousel_manuscript_url(path, parsed.query, resolved_item_part_ids, text_image_by_locus)
    if rewritten is not None:
        return rewritten

    return value


def parse_annotation(raw: str | dict[str, Any] | list[Any] | None) -> dict[str, Any] | list[Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict | list):
        return raw
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        try:
            value = ast.literal_eval(raw)
        except (SyntaxError, ValueError):
            return {"legacy_raw": raw}
    if isinstance(value, dict | list):
        return value
    return {"legacy_raw": raw}


def truncate(value: Any, max_length: int, default: str = "") -> str:
    text = default if value is None else str(value)
    return text[:max_length]


def text_or_blank(value: Any) -> str:
    return "" if value is None else str(value)


LEGACY_PUBLICATION_STATUSES = {
    LEGACY_STATUS_DRAFT: TARGET_STATUS_DRAFT,
    LEGACY_STATUS_PUBLISHED: TARGET_STATUS_PUBLISHED,
}


def publication_outside_window(publish_date: datetime | None, expiry_date: datetime | None, now: datetime) -> bool:
    return any(
        (
            publish_date is not None and _utc_aware(publish_date) > now,
            expiry_date is not None and _utc_aware(expiry_date) < now,
        )
    )


def _utc_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def publication_status(
    value: Any,
    publish_date: datetime | None = None,
    expiry_date: datetime | None = None,
    *,
    now: datetime | None = None,
    publication_id: int | None = None,
) -> str:
    context = f" for blog post id {publication_id}" if publication_id is not None else ""
    try:
        status = LEGACY_PUBLICATION_STATUSES[int(value)]
    except (KeyError, TypeError, ValueError):
        raise PublicationStatusError(f"Unsupported legacy blog post status{context}: {value!r}") from None
    if status == TARGET_STATUS_PUBLISHED and publication_outside_window(
        publish_date, expiry_date, now or datetime.now(tz=UTC)
    ):
        return TARGET_STATUS_DRAFT
    return status


def repository_label(
    repository_id: int, name: Any, short_name: Any, *, mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> str:
    label = mapping.repository_label_fallbacks.get(repository_id) or short_name or name
    return truncate(label, 30, default=f"repo-{repository_id}")


def repository_type(place: Any) -> str | None:
    place_value = truncate(place or "", 50)
    if not place_value or place_value.lower() == "unknown":
        return None
    return "library"


def character_type(
    ontograph_type_name: Any,
    form_name: Any = None,
    *,
    character_id: int | None = None,
    mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> str:
    """Return the reviewed target Character.type value from legacy ontograph type and character form."""

    target = mapping.character_type(ontograph_type_name, form_name)
    context = f" for character id {character_id}" if character_id is not None else ""
    if target is None:
        raise CharacterTypeError(f"Unsupported legacy ontograph type{context}: {ontograph_type_name!r}")
    return target


def publication_link_rewrite_maps(
    legacy_conn: Connection[Any], target_conn: Connection[Any]
) -> tuple[dict[int, int], dict[int, PublicationGraphLinkTarget], set[int], dict[int, dict[str, int]]]:
    image_item_part_by_id = {
        int(row["id"]): int(row["item_part_id"])
        for row in fetch_rows(
            target_conn,
            """
            SELECT id, item_part_id
            FROM manuscripts_itemimage
            ORDER BY id
            """,
        )
        if row["item_part_id"] is not None
    }
    item_part_ids = {
        int(row["id"])
        for row in fetch_rows(
            target_conn,
            """
            SELECT id
            FROM manuscripts_itempart
            ORDER BY id
            """,
        )
    }
    item_part_image_by_locus: dict[int, dict[str, int]] = {}
    for row in fetch_rows(
        target_conn,
        """
        SELECT id, item_part_id, lower(locus) AS locus
        FROM manuscripts_itemimage
        WHERE item_part_id IS NOT NULL
        ORDER BY
          item_part_id,
          CASE
            WHEN lower(COALESCE(locus, '')) = 'face' THEN 0
            WHEN lower(COALESCE(locus, '')) LIKE 'face%%' THEN 1
            ELSE 2
          END,
          id
        """,
    ):
        locus = text_or_blank(row["locus"]).strip().lower()
        if not locus:
            continue
        item_part_id = int(row["item_part_id"])
        item_part_image_by_locus.setdefault(item_part_id, {}).setdefault(locus, int(row["id"]))
    target_graph_image_by_id = {
        int(row["id"]): int(row["item_image_id"])
        for row in fetch_rows(
            target_conn,
            """
            SELECT id, item_image_id
            FROM annotations_graph
            ORDER BY id
            """,
        )
        if row["item_image_id"] is not None
    }

    graph_targets: dict[int, PublicationGraphLinkTarget] = {}
    for row in fetch_rows(
        legacy_conn,
        """
        SELECT id AS annotation_id, graph_id AS legacy_graph_id
        FROM digipal_annotation
        WHERE graph_id IS NOT NULL
        ORDER BY graph_id
        """,
    ):
        target_graph_id = int(row["annotation_id"])
        target_image_id = target_graph_image_by_id.get(target_graph_id)
        if target_image_id is not None:
            graph_targets[int(row["legacy_graph_id"])] = PublicationGraphLinkTarget(
                graph_id=target_graph_id,
                image_id=target_image_id,
            )

    return image_item_part_by_id, graph_targets, item_part_ids, item_part_image_by_locus


def _publication_legacy_graph_id(query: str | None) -> int | None:
    values = parse_qs(html_unescape(query or ""), keep_blank_values=True).get("graph", [])
    if not values or not values[0].isdigit():
        return None
    return int(values[0])


def _publication_text_view_locus(query: str | None) -> str | None:
    match = re.search(r"image/locus/(?P<locus>[^/;&]+)", html_unescape(query or ""), re.IGNORECASE)
    if match is None:
        return None
    locus = match.group("locus").strip().lower()
    return PUBLICATION_TEXT_LOCUS_ALIASES.get(locus, locus)


def _publication_text_view_image_id(
    item_part_id: int,
    query: str | None,
    item_part_image_by_locus: dict[int, dict[str, int]],
) -> int | None:
    image_by_locus = item_part_image_by_locus.get(item_part_id, {})
    if len(image_by_locus) == 1:
        return next(iter(image_by_locus.values()))

    locus = _publication_text_view_locus(query)
    if locus is None:
        return None
    return image_by_locus.get(locus)


def _publication_route(item_part_id: int, image_id: int, graph_id: int | None = None) -> str:
    route = f"/manuscripts/{item_part_id}/images/{image_id}"
    if graph_id is not None:
        route = f"{route}?graph={graph_id}"
    return route


def _publication_text_route(item_part_id: int, image_id: int) -> str:
    return f"{_publication_route(item_part_id, image_id)}/texts"


def _boolish(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"", "0", "false", "f", "no", "none"}


def _publication_kind_from_flags(row: dict[str, Any]) -> str:
    if _boolish(row.get("is_news")):
        return "news"
    if _boolish(row.get("is_blog_post")):
        return "blogs"
    if _boolish(row.get("is_featured")):
        return "feature"
    return "blogs"


def _publication_url_variants(url: str) -> set[str]:
    value = html_unescape(url).strip()
    if not value:
        return set()
    variants = {value}
    parsed = urlparse(value)
    if parsed.query or parsed.fragment:
        return variants

    if value.endswith("/"):
        root_values = {"/"}
        if parsed.scheme and parsed.netloc:
            root_values.add(f"{parsed.scheme}://{parsed.netloc}/")
        if value not in root_values:
            variants.add(value.rstrip("/"))
    else:
        variants.add(f"{value}/")
    return variants


def _add_publication_url_rewrite(rewrites: dict[str, str], old_url: str, new_url: str) -> None:
    for variant in _publication_url_variants(old_url):
        rewrites[variant] = new_url


def _add_publication_path_rewrites(
    rewrites: dict[str, str], path_rewrites: dict[str, str], hosts: tuple[str, ...]
) -> None:
    for old_path, new_url in path_rewrites.items():
        _add_publication_url_rewrite(rewrites, old_path, new_url)
        for host in hosts:
            _add_publication_url_rewrite(rewrites, f"{host}{old_path}", new_url)


def legacy_publication_url_rewrite_map(publication_rows: list[dict[str, Any]] | None = None) -> dict[str, str]:
    rewrites: dict[str, str] = {}
    for old_url, new_url in PUBLICATION_LEGACY_EXACT_URL_REWRITES.items():
        _add_publication_url_rewrite(rewrites, old_url, new_url)
    for old_url, new_url in PUBLICATION_LEGACY_SEARCH_URL_REWRITES.items():
        _add_publication_url_rewrite(rewrites, old_url, new_url)
    _add_publication_path_rewrites(rewrites, PUBLICATION_LEGACY_ABOUT_PATH_REWRITES, PUBLICATION_OLD_PROJECT_HOSTS)
    _add_publication_path_rewrites(rewrites, PUBLICATION_LEGACY_MOA_PATH_REWRITES, PUBLICATION_MOA_HOSTS)
    _add_publication_path_rewrites(rewrites, PUBLICATION_LEGACY_BLOG_CATEGORY_REWRITES, PUBLICATION_OLD_PROJECT_HOSTS)

    for old_slug, new_url in PUBLICATION_LEGACY_MANUAL_BLOG_SLUG_REWRITES.items():
        path = f"/blog/{old_slug}/"
        _add_publication_url_rewrite(rewrites, path, new_url)
        for host in PUBLICATION_OLD_PROJECT_HOSTS:
            _add_publication_url_rewrite(rewrites, f"{host}{path}", new_url)

    for row in publication_rows or []:
        slug = text_or_blank(row.get("slug")).strip().strip("/")
        if not slug:
            continue
        new_url = f"/publications/{_publication_kind_from_flags(row)}/{slug}"
        path = f"/blog/{slug}/"
        _add_publication_url_rewrite(rewrites, path, new_url)
        for host in PUBLICATION_OLD_PROJECT_HOSTS:
            _add_publication_url_rewrite(rewrites, f"{host}{path}", new_url)
    return rewrites


def _publication_legacy_url_target(old_url: str, publication_url_rewrites: dict[str, str]) -> str | None:
    for variant in _publication_url_variants(old_url):
        target = publication_url_rewrites.get(variant)
        if target is not None:
            return target
    return None


def _is_preserved_external_publication_url(url: str) -> bool:
    value = html_unescape(url).strip()
    if not value:
        return False
    return urlparse(value).netloc.lower() in PUBLICATION_EXTERNAL_REFERENCE_NETLOCS


def _is_legacy_project_publication_url(url: str) -> bool:
    value = html_unescape(url).strip()
    if not value:
        return False
    parsed = urlparse(value)
    path = parsed.path or value.split("?", 1)[0]
    if parsed.netloc:
        if parsed.netloc.lower() not in PUBLICATION_OLD_PROJECT_NETLOCS:
            return False
        return not path.startswith(("/digipal/page/", "/digipal/manuscripts/"))

    return path.startswith(("/blog/", "/events/", "/digipal/search/")) or path in {
        "/about/project-team",
        "/about/project-team/",
    }


def _normalise_publication_short_url(url: str) -> str:
    return html_unescape(url).strip().rstrip("/").lower()


def _legacy_publication_visible_text_candidates(old_url: str) -> set[str]:
    candidates = {old_url, html_unescape(old_url)}
    for value in list(candidates):
        match = PUBLICATION_DIGIPAL_URL_RE.search(value)
        if match is None:
            parsed = urlparse(value)
            if parsed.netloc.lower() in PUBLICATION_OLD_PROJECT_NETLOCS:
                path_query = parsed.path or "/"
                if parsed.query:
                    path_query = f"{path_query}?{parsed.query}"
                candidates.add(path_query)
                candidates.update(f"{host}{path_query}" for host in PUBLICATION_OLD_PROJECT_HOSTS)
            elif value.startswith(("/blog/", "/events/", "/digipal/", "/about/project-team")):
                candidates.update(f"{host}{value}" for host in PUBLICATION_OLD_PROJECT_HOSTS)
            continue
        relative_url = match.group(0)
        candidates.add(relative_url)
        candidates.update(f"{host}{relative_url}" for host in PUBLICATION_LEGACY_HOSTS)
    return candidates


def _rewrite_exact_visible_publication_link_text(html: str, old_url: str, new_url: str) -> tuple[str, int]:
    candidates = _legacy_publication_visible_text_candidates(old_url)
    anchor_re = re.compile(
        r"(?P<start><a\b(?=[^>]*\bhref\s*=\s*[\"']"
        + re.escape(new_url)
        + r"[\"'])[^>]*>)(?P<body>[^<>]*)(?P<end></a>)",
        re.IGNORECASE,
    )
    rewrite_count = 0

    def replace_anchor(match: re.Match[str]) -> str:
        nonlocal rewrite_count
        body = match.group("body")
        if body.strip() not in candidates:
            return match.group(0)
        leading = body[: len(body) - len(body.lstrip())]
        trailing = body[len(body.rstrip()) :]
        rewrite_count += 1
        return f"{match.group('start')}{leading}{new_url}{trailing}{match.group('end')}"

    return anchor_re.sub(replace_anchor, html), rewrite_count


def normalize_publication_media_urls(html: str) -> tuple[str, int]:
    rewrite_count = 0

    def replace_legacy_media_url(match: re.Match[str]) -> str:
        nonlocal rewrite_count
        rewrite_count += 1
        return match.group("path")

    return PUBLICATION_LEGACY_MEDIA_URL_RE.sub(replace_legacy_media_url, html), rewrite_count


def remove_dead_publication_embeds(html: str) -> tuple[str, int]:
    return PUBLICATION_DEAD_STORIFY_EMBED_RE.subn("", html)


def rewrite_legacy_publication_links(
    html: str,
    image_item_part_by_id: dict[int, int],
    graph_targets: dict[int, PublicationGraphLinkTarget],
    item_part_ids: set[int] | None = None,
    item_part_image_by_locus: dict[int, dict[str, int]] | None = None,
    short_image_link_targets: dict[str, int] | None = None,
    publication_url_rewrites: dict[str, str] | None = None,
) -> tuple[str, PublicationLinkRewriteStats]:
    stats = PublicationLinkRewriteStats()
    visible_text_rewrites: list[tuple[str, str]] = []
    resolved_item_part_ids = set(item_part_ids or set())
    resolved_item_part_ids.update(image_item_part_by_id.values())
    resolved_item_part_ids.update((item_part_image_by_locus or {}).keys())
    project_url_rewrites = {**legacy_publication_url_rewrite_map(), **(publication_url_rewrites or {})}
    text_image_by_locus = item_part_image_by_locus or {}
    short_targets = short_image_link_targets or PUBLICATION_SHORT_IMAGE_IDS

    def replace_page_href(match: re.Match[str]) -> str:
        old_url = match.group("url")
        if _is_preserved_external_publication_url(old_url):
            return match.group(0)

        stats.legacy_href_count += 1
        old_image_id = int(match.group("image_id"))
        old_graph_id = _publication_legacy_graph_id(match.group("query"))
        new_image_id = old_image_id
        new_graph_id: int | None = None

        if old_graph_id is not None:
            stats.graph_href_count += 1
            graph_target = graph_targets.get(old_graph_id)
            if graph_target is None:
                stats.unresolved_graph_ids.add(old_graph_id)
            elif graph_target.image_id in image_item_part_by_id:
                new_image_id = graph_target.image_id
                new_graph_id = graph_target.graph_id
                stats.resolved_graph_href_count += 1
            else:
                stats.unresolved_image_ids.add(graph_target.image_id)

        item_part_id = image_item_part_by_id.get(new_image_id)
        if item_part_id is None:
            stats.unresolved_image_ids.add(new_image_id)
            return match.group(0)

        new_url = _publication_route(item_part_id, new_image_id, new_graph_id)
        stats.rewritten_href_count += 1
        visible_text_rewrites.append((old_url, new_url))
        return f"{match.group('prefix')}{match.group('quote')}{new_url}{match.group('quote')}"

    def replace_manuscript_href(match: re.Match[str]) -> str:
        old_url = match.group("url")
        if _is_preserved_external_publication_url(old_url):
            return match.group(0)

        stats.manuscript_href_count += 1
        item_part_id = int(match.group("item_part_id"))

        if item_part_id not in resolved_item_part_ids:
            stats.unresolved_item_part_ids.add(item_part_id)
            return match.group(0)

        if match.group("texts_path"):
            image_id = _publication_text_view_image_id(item_part_id, match.group("query"), text_image_by_locus)
            if image_id is None:
                stats.unresolved_text_view_item_part_ids.add(item_part_id)
                return match.group(0)
            new_url = _publication_text_route(item_part_id, image_id)
        else:
            new_url = f"/manuscripts/{item_part_id}"

        stats.rewritten_manuscript_href_count += 1
        visible_text_rewrites.append((old_url, new_url))
        return f"{match.group('prefix')}{match.group('quote')}{new_url}{match.group('quote')}"

    def replace_short_href(match: re.Match[str]) -> str:
        stats.short_href_count += 1
        old_url = match.group("url")
        image_id = short_targets.get(_normalise_publication_short_url(old_url))
        if image_id is None:
            return match.group(0)

        item_part_id = image_item_part_by_id.get(image_id)
        if item_part_id is None:
            stats.unresolved_image_ids.add(image_id)
            return match.group(0)

        new_url = _publication_route(item_part_id, image_id)
        stats.rewritten_short_href_count += 1
        visible_text_rewrites.append((old_url, new_url))
        return f"{match.group('prefix')}{match.group('quote')}{new_url}{match.group('quote')}"

    def replace_project_url_attr(match: re.Match[str]) -> str:
        old_url = match.group("url")
        if PUBLICATION_LEGACY_MEDIA_URL_RE.search(old_url):
            return match.group(0)

        new_url = _publication_legacy_url_target(old_url, project_url_rewrites)
        is_legacy_project_url = new_url is not None or _is_legacy_project_publication_url(old_url)
        if not is_legacy_project_url:
            return match.group(0)

        stats.legacy_project_url_count += 1
        if new_url is None:
            stats.report_only_project_urls.add(html_unescape(old_url).strip())
            return match.group(0)

        stats.rewritten_project_url_count += 1
        visible_text_rewrites.append((old_url, new_url))
        return f"{match.group('prefix')}{match.group('quote')}{new_url}{match.group('quote')}"

    rewritten_html = PUBLICATION_DIGIPAL_HREF_RE.sub(replace_page_href, html)
    rewritten_html = PUBLICATION_DIGIPAL_MANUSCRIPT_HREF_RE.sub(replace_manuscript_href, rewritten_html)
    rewritten_html = PUBLICATION_SHORT_HREF_RE.sub(replace_short_href, rewritten_html)
    rewritten_html = PUBLICATION_PROJECT_URL_ATTR_RE.sub(replace_project_url_attr, rewritten_html)
    for old_url, new_url in visible_text_rewrites:
        rewritten_html, rewrite_count = _rewrite_exact_visible_publication_link_text(rewritten_html, old_url, new_url)
        stats.visible_text_rewrite_count += rewrite_count

    rewritten_html, media_url_count = normalize_publication_media_urls(rewritten_html)
    stats.legacy_media_url_count += media_url_count
    stats.rewritten_media_url_count += media_url_count

    rewritten_html, dead_embed_count = remove_dead_publication_embeds(rewritten_html)
    stats.dead_external_embed_count += dead_embed_count
    stats.removed_dead_external_embed_count += dead_embed_count

    return rewritten_html, stats


def publication_link_rewrite_warnings(stats: PublicationLinkRewriteStats) -> list[str]:
    warnings: list[str] = []
    if stats.unresolved_graph_ids:
        graph_ids = ", ".join(str(graph_id) for graph_id in sorted(stats.unresolved_graph_ids))
        warnings.append(
            f"Publication link rewrite omitted unresolved legacy graph ids from rewritten image links: {graph_ids}."
        )
    if stats.unresolved_image_ids:
        image_ids = ", ".join(str(image_id) for image_id in sorted(stats.unresolved_image_ids))
        warnings.append(
            f"Publication link rewrite left legacy DigiPal hrefs unchanged for missing target image ids: {image_ids}."
        )
    if stats.unresolved_item_part_ids:
        item_part_ids = ", ".join(str(item_part_id) for item_part_id in sorted(stats.unresolved_item_part_ids))
        warnings.append(
            "Publication link rewrite left legacy DigiPal manuscript hrefs unchanged for missing target item part ids: "
            f"{item_part_ids}."
        )
    if stats.unresolved_text_view_item_part_ids:
        item_part_ids = ", ".join(
            str(item_part_id) for item_part_id in sorted(stats.unresolved_text_view_item_part_ids)
        )
        warnings.append(
            "Publication link rewrite left legacy DigiPal text-view hrefs unchanged for ambiguous target "
            "item part ids: "
            f"{item_part_ids}."
        )
    if stats.report_only_project_urls:
        urls = ", ".join(sorted(stats.report_only_project_urls))
        warnings.append(
            "Publication link rewrite left old internal publication URL(s) unchanged because no current route has "
            "been explicitly mapped: "
            f"{urls}."
        )
    return warnings


def choice_value(value: Any, *, max_length: int | None = None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    lowered = text.lower()
    return lowered[:max_length] if max_length else lowered


def historical_item_type(
    value: Any,
    *,
    historical_item_id: int | None = None,
    allowed_values: frozenset[str] | None = None,
) -> str:
    """Return a current backend HistoricalItem.type value from a legacy lookup label."""

    normalized = choice_value(value)
    supported_values = allowed_values or DEFAULT_HISTORICAL_ITEM_TYPE_VALUES
    context = f" for historical item id {historical_item_id}" if historical_item_id is not None else ""
    if normalized not in supported_values:
        raise HistoricalItemTypeError(f"Unsupported legacy historical item type{context}: {value!r}")
    return normalized


def fetch_rows(
    conn: Connection[Any], query: str, params: tuple[Any, ...] | dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(query, params)
        return list(cursor.fetchall())


def scalar(conn: Connection[Any], query: str, params: tuple[Any, ...] | dict[str, Any] | None = None) -> Any:
    with conn.cursor() as cursor:
        cursor.execute(query, params)
        row = cursor.fetchone()
    if row is None:
        raise LegacyMigrationImportError("Expected one row but query returned none")
    return row[0]


def optional_scalar(
    conn: Connection[Any], query: str, params: tuple[Any, ...] | dict[str, Any] | None = None
) -> Any | None:
    with conn.cursor() as cursor:
        cursor.execute(query, params)
        row = cursor.fetchone()
    if row is None:
        return None
    return row[0]


def insert_rows(conn: Connection[Any], query: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    with conn.cursor() as cursor:
        cursor.executemany(query, rows)
    return len(rows)


def target_domain_counts(conn: Connection[Any]) -> dict[str, int]:
    return {table: int(scalar(conn, f"SELECT count(*) FROM {table}")) for table in TARGET_DOMAIN_TABLES}


def supported_historical_description_count(legacy_conn: Connection[Any]) -> int:
    return int(
        scalar(
            legacy_conn,
            """
            SELECT count(*)
            FROM digipal_description d
            WHERE d.historical_item_id IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM digipal_historicalitem h WHERE h.id = d.historical_item_id
              )
            """,
        )
    )


def unsupported_description_count(profile: dict[str, Any]) -> int:
    counts = profile["description_relationships"]["counts"]
    return int(counts["text_only"] + counts["neither_link"] + counts["dangling_historical_item"])


def supported_catalogue_number_count(legacy_conn: Connection[Any]) -> int:
    return int(
        scalar(
            legacy_conn,
            """
            SELECT count(*)
            FROM digipal_cataloguenumber c
            WHERE c.historical_item_id IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM digipal_historicalitem h WHERE h.id = c.historical_item_id
              )
            """,
        )
    )


def unsupported_catalogue_number_count(profile: dict[str, Any]) -> int:
    counts = profile["catalogue_number_relationships"]["counts"]
    return int(counts["missing_historical_item"] + counts["dangling_historical_item"])


def unsupported_description_rows(legacy_conn: Connection[Any]) -> list[dict[str, Any]]:
    return fetch_rows(
        legacy_conn,
        """
        SELECT
          d.id,
          d.historical_item_id,
          d.text_id,
          d.source_id,
          s.name AS source_name,
          d.description AS content,
          CASE
            WHEN d.historical_item_id IS NULL AND d.text_id IS NOT NULL THEN 'text_only'
            WHEN d.historical_item_id IS NULL AND d.text_id IS NULL THEN 'neither_link'
            WHEN d.historical_item_id IS NOT NULL AND h.id IS NULL THEN 'dangling_historical_item'
          END AS reason
        FROM digipal_description d
        LEFT JOIN digipal_historicalitem h ON h.id = d.historical_item_id
        LEFT JOIN digipal_source s ON s.id = d.source_id
        WHERE (d.historical_item_id IS NULL AND d.text_id IS NOT NULL)
           OR (d.historical_item_id IS NULL AND d.text_id IS NULL)
           OR (d.historical_item_id IS NOT NULL AND h.id IS NULL)
        ORDER BY d.id
        """,
    )


def unsupported_catalogue_number_rows(legacy_conn: Connection[Any]) -> list[dict[str, Any]]:
    return fetch_rows(
        legacy_conn,
        """
        SELECT
          c.id,
          c.historical_item_id,
          c.source_id AS catalogue_id,
          s.name AS catalogue_name,
          c.number,
          c.url,
          CASE
            WHEN c.historical_item_id IS NULL THEN 'missing_historical_item'
            WHEN c.historical_item_id IS NOT NULL AND h.id IS NULL THEN 'dangling_historical_item'
          END AS reason
        FROM digipal_cataloguenumber c
        LEFT JOIN digipal_historicalitem h ON h.id = c.historical_item_id
        LEFT JOIN digipal_source s ON s.id = c.source_id
        WHERE c.historical_item_id IS NULL
           OR (c.historical_item_id IS NOT NULL AND h.id IS NULL)
        ORDER BY c.id
        """,
    )


def default_unsupported_description_output_path(manifest_path: Path | None) -> Path | None:
    if manifest_path is None:
        return None
    return manifest_path.with_name(f"{manifest_path.stem}-skipped-descriptions.json")


def default_unsupported_catalogue_number_output_path(manifest_path: Path | None) -> Path | None:
    if manifest_path is None:
        return None
    return manifest_path.with_name(f"{manifest_path.stem}-skipped-catalogue-numbers.json")


def unsupported_description_export_to_dict(
    *,
    legacy_database: str,
    target_database: str,
    generated_at: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    reason_counts: dict[str, int] = {}
    for row in rows:
        reason = str(row["reason"])
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {
        "artifact_type": "unsupported_digipal_descriptions",
        "generated_at": generated_at,
        "legacy_database": legacy_database,
        "target_database": target_database,
        "source_table": "digipal_description",
        "target_table": "manuscripts_historicalitemdescription",
        "policy": DESCRIPTION_POLICY_SKIP,
        "row_count": len(rows),
        "reason_counts": reason_counts,
        "rows": rows,
    }


def unsupported_catalogue_number_export_to_dict(
    *,
    legacy_database: str,
    target_database: str,
    generated_at: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    reason_counts: dict[str, int] = {}
    for row in rows:
        reason = str(row["reason"])
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {
        "artifact_type": "unsupported_digipal_catalogue_numbers",
        "generated_at": generated_at,
        "legacy_database": legacy_database,
        "target_database": target_database,
        "source_table": "digipal_cataloguenumber",
        "target_table": "manuscripts_cataloguenumber",
        "policy": CATALOGUE_NUMBER_POLICY_SKIP_UNSUPPORTED,
        "row_count": len(rows),
        "reason_counts": reason_counts,
        "rows": rows,
    }


def write_unsupported_description_export(
    path: Path,
    *,
    legacy_database: str,
    target_database: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    artifact = unsupported_description_export_to_dict(
        legacy_database=legacy_database,
        target_database=target_database,
        generated_at=utc_now_iso(),
        rows=rows,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return artifact


def write_unsupported_catalogue_number_export(
    path: Path,
    *,
    legacy_database: str,
    target_database: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    artifact = unsupported_catalogue_number_export_to_dict(
        legacy_database=legacy_database,
        target_database=target_database,
        generated_at=utc_now_iso(),
        rows=rows,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return artifact


def phase_plan_counts(
    legacy_conn: Connection[Any],
    phase: str,
    *,
    unsupported_description_policy: str = DESCRIPTION_POLICY_FAIL,
    mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> dict[str, int]:
    planned = {table: int(scalar(legacy_conn, query)) for table, query in SOURCE_COUNT_SQL[phase].items()}
    if phase == "manuscripts" and mapping.item_part_links.placeholder_id is not None:
        needs_placeholder = scalar(
            legacy_conn,
            "SELECT EXISTS (SELECT 1 FROM digipal_image WHERE item_part_id IS NULL) OR EXISTS ("
            "SELECT 1 FROM digipal_itempart p WHERE NOT EXISTS ("
            "SELECT 1 FROM digipal_itempartitem i WHERE i.item_part_id = p.id))",
        )
        planned["manuscripts_historicalitem"] += int(bool(needs_placeholder))
    if phase == "manuscripts" and unsupported_description_policy == DESCRIPTION_POLICY_SKIP:
        planned["manuscripts_historicalitemdescription"] = supported_historical_description_count(legacy_conn)
    if phase == "manuscripts":
        planned["manuscripts_cataloguenumber"] = supported_catalogue_number_count(legacy_conn)
    return planned


def description_relationship_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    counts = fetch_rows(
        legacy_conn,
        """
        SELECT
          count(*) FILTER (WHERE historical_item_id IS NOT NULL AND text_id IS NULL) AS historical_only,
          count(*) FILTER (WHERE historical_item_id IS NULL AND text_id IS NOT NULL) AS text_only,
          count(*) FILTER (WHERE historical_item_id IS NOT NULL AND text_id IS NOT NULL) AS both_links,
          count(*) FILTER (WHERE historical_item_id IS NULL AND text_id IS NULL) AS neither_link,
          count(*) FILTER (
            WHERE historical_item_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM digipal_historicalitem h WHERE h.id = digipal_description.historical_item_id
              )
          ) AS dangling_historical_item
        FROM digipal_description
        """,
    )[0]
    samples = {
        "text_only": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT id
                FROM digipal_description
                WHERE historical_item_id IS NULL AND text_id IS NOT NULL
                ORDER BY id
                LIMIT 10
                """,
            )
        ],
        "both_links": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT id
                FROM digipal_description
                WHERE historical_item_id IS NOT NULL AND text_id IS NOT NULL
                ORDER BY id
                LIMIT 10
                """,
            )
        ],
        "neither_link": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT id
                FROM digipal_description
                WHERE historical_item_id IS NULL AND text_id IS NULL
                ORDER BY id
                LIMIT 10
                """,
            )
        ],
        "dangling_historical_item": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT d.id
                FROM digipal_description d
                LEFT JOIN digipal_historicalitem h ON h.id = d.historical_item_id
                WHERE d.historical_item_id IS NOT NULL AND h.id IS NULL
                ORDER BY d.id
                LIMIT 10
                """,
            )
        ],
    }
    return {
        "counts": {key: int(value or 0) for key, value in counts.items()},
        "samples": samples,
    }


def catalogue_number_relationship_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    counts = fetch_rows(
        legacy_conn,
        """
        SELECT
          count(*) FILTER (WHERE c.historical_item_id IS NOT NULL AND h.id IS NOT NULL) AS supported,
          count(*) FILTER (WHERE c.historical_item_id IS NULL) AS missing_historical_item,
          count(*) FILTER (WHERE c.historical_item_id IS NOT NULL AND h.id IS NULL) AS dangling_historical_item
        FROM digipal_cataloguenumber c
        LEFT JOIN digipal_historicalitem h ON h.id = c.historical_item_id
        """,
    )[0]
    samples = {
        "missing_historical_item": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT id
                FROM digipal_cataloguenumber
                WHERE historical_item_id IS NULL
                ORDER BY id
                LIMIT 10
                """,
            )
        ],
        "dangling_historical_item": [
            row["id"]
            for row in fetch_rows(
                legacy_conn,
                """
                SELECT c.id
                FROM digipal_cataloguenumber c
                LEFT JOIN digipal_historicalitem h ON h.id = c.historical_item_id
                WHERE c.historical_item_id IS NOT NULL AND h.id IS NULL
                ORDER BY c.id
                LIMIT 10
                """,
            )
        ],
    }
    return {
        "counts": {key: int(value or 0) for key, value in counts.items()},
        "samples": samples,
    }


def historical_item_type_profile(legacy_conn: Connection[Any], backend_contract: BackendContract) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT h.id, t.name AS legacy_type
        FROM digipal_historicalitem h
        LEFT JOIN digipal_historicalitemtype t ON t.id = h.historical_item_type_id
        ORDER BY h.id
        """,
    )
    mapped: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    distribution: dict[str, int] = {}
    invalid_distribution: dict[str, int] = {}

    for row in rows:
        try:
            target_type = historical_item_type(
                row["legacy_type"],
                historical_item_id=int(row["id"]),
                allowed_values=backend_contract.historical_item_type_values,
            )
        except HistoricalItemTypeError as exc:
            legacy_type = "<null>" if row["legacy_type"] is None else str(row["legacy_type"])
            invalid_distribution[legacy_type] = invalid_distribution.get(legacy_type, 0) + 1
            invalid.append(
                {
                    "id": row["id"],
                    "legacy_type": row["legacy_type"],
                    "error": str(exc),
                }
            )
            continue

        distribution[target_type] = distribution.get(target_type, 0) + 1
        mapped.append({"id": row["id"], "legacy_type": row["legacy_type"], "target_type": target_type})

    return {
        "row_count": len(rows),
        "valid_count": len(mapped),
        "invalid_count": len(invalid),
        "backend_contract_source": backend_contract.source,
        "supported_values": sorted(backend_contract.historical_item_type_values),
        "distribution": dict(sorted(distribution.items())),
        "invalid_distribution": dict(sorted(invalid_distribution.items())),
        "types": mapped,
        "invalid": invalid,
    }


def allograph_character_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT a.id, a.name, a.character_id
        FROM digipal_allograph a
        LEFT JOIN digipal_character c ON c.id = a.character_id
        WHERE a.character_id IS NULL OR c.id IS NULL
        ORDER BY a.id
        LIMIT 10
        """,
    )
    count = int(
        scalar(
            legacy_conn,
            """
            SELECT count(*)
            FROM digipal_allograph a
            LEFT JOIN digipal_character c ON c.id = a.character_id
            WHERE a.character_id IS NULL OR c.id IS NULL
            """,
        )
    )
    return {"missing_character_count": count, "sample": rows}


def place_list_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    merged = fetch_rows(
        legacy_conn,
        """
        SELECT p.id, p.name, min(kept.id) AS kept_id
        FROM digipal_place p
        JOIN digipal_place kept ON lower(coalesce(kept.name, '')) = lower(coalesce(p.name, ''))
        GROUP BY p.id, p.name
        HAVING p.id <> min(kept.id)
        ORDER BY p.id
        """,
    )
    added_institutions = fetch_rows(
        legacy_conn, f"SELECT id, name FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places ORDER BY id"
    )
    name_clashes = fetch_rows(
        legacy_conn,
        f"""
        WITH kept_places AS (
          SELECT DISTINCT ON (lower(coalesce(name, ''))) id, name
          FROM digipal_place
          ORDER BY lower(coalesce(name, '')), id
        ),
        imported_places AS (
          SELECT id, name FROM kept_places
          UNION ALL
          SELECT id, name FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places
        ),
        cut_places AS (
          SELECT id, name, lower(left(coalesce(name, ''), 150)) AS cut_name FROM imported_places
        )
        SELECT id, name
        FROM cut_places
        WHERE cut_name IN (SELECT cut_name FROM cut_places GROUP BY cut_name HAVING count(*) > 1)
        ORDER BY id
        """,
    )
    return {
        "merged_count": len(merged),
        "merged": merged,
        "added_institution_count": len(added_institutions),
        "added_institutions": added_institutions,
        "name_clash_count": len(name_clashes),
        "name_clashes": name_clashes,
    }


def origin_place_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, historical_item_id
        FROM digipal_itemorigin
        WHERE place_id IS NULL AND institution_id IS NULL
        ORDER BY id
        LIMIT 10
        """,
    )
    count = int(
        scalar(
            legacy_conn,
            "SELECT count(*) FROM digipal_itemorigin WHERE place_id IS NULL AND institution_id IS NULL",
        )
    )
    merged = fetch_rows(
        legacy_conn,
        f"""
        SELECT id, historical_item_id, place_id, kept_id
        FROM (
          SELECT
            origins.id,
            origins.historical_item_id,
            origins.place_id,
            min(origins.id) OVER (PARTITION BY origins.historical_item_id, origins.place_id) AS kept_id
          FROM ({ORIGIN_PLACES_SQL}) origins
          WHERE origins.place_id IS NOT NULL
        ) resolved
        WHERE id <> kept_id
        ORDER BY id
        """,
    )
    return {"missing_place_count": count, "sample": rows, "merged_count": len(merged), "merged": merged}


def item_part_link_profile(
    legacy_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> dict[str, Any]:
    part_ids = [int(row["id"]) for row in fetch_rows(legacy_conn, "SELECT id FROM digipal_itempart ORDER BY id")]
    resolved = resolve_item_part_links(part_ids, fetch_rows(legacy_conn, ITEM_PART_LINKS_SQL), mapping.item_part_links)
    placeholder_id = mapping.item_part_links.placeholder_id
    if placeholder_id is not None and scalar(
        legacy_conn, "SELECT count(*) FROM digipal_historicalitem WHERE id = %s", (placeholder_id,)
    ):
        resolved["errors"].append(
            f"placeholder historical item id {placeholder_id} is already a legacy historical item"
        )
    return {
        "policy": mapping.item_part_links.report(),
        "item_part_count": len(part_ids),
        "exact_duplicate_link_count": len(resolved["exact_duplicates"]),
        "multiple_link_count": len(resolved["multiple"]),
        "unlinked_count": len(resolved["unlinked"]),
        "exact_duplicates": resolved["exact_duplicates"],
        "multiple": resolved["multiple"],
        "unlinked_sample": resolved["unlinked"][:20],
        "errors": resolved["errors"],
    }


def character_type_profile(
    legacy_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT c.id, c.name, ot.name AS ontograph_type_name, cf.name AS form_name
        FROM digipal_character c
        LEFT JOIN digipal_characterform cf ON cf.id = c.form_id
        LEFT JOIN digipal_ontograph o ON o.id = c.ontograph_id
        LEFT JOIN digipal_ontographtype ot ON ot.id = o.ontograph_type_id
        ORDER BY c.id
        """,
    )
    mapped: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    distribution: dict[str, int] = {}

    for row in rows:
        try:
            target_type = character_type(
                row["ontograph_type_name"], row["form_name"], character_id=int(row["id"]), mapping=mapping
            )
        except CharacterTypeError as exc:
            invalid.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "ontograph_type_name": row["ontograph_type_name"],
                    "form_name": row["form_name"],
                    "error": str(exc),
                }
            )
            continue

        distribution[target_type] = distribution.get(target_type, 0) + 1
        mapped.append(
            {
                "id": row["id"],
                "name": row["name"],
                "ontograph_type_name": row["ontograph_type_name"],
                "form_name": row["form_name"],
                "target_type": target_type,
            }
        )

    return {
        "row_count": len(rows),
        "valid_count": len(mapped),
        "invalid_count": len(invalid),
        "distribution": dict(sorted(distribution.items())),
        "types": mapped,
        "invalid": invalid,
    }


def legacy_publication_author_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT b.user_id AS id, u.username, count(*) AS post_count
        FROM blog_blogpost b
        JOIN auth_user u ON u.id = b.user_id
        GROUP BY b.user_id, u.username
        ORDER BY b.user_id
        """,
    )
    return {"authors": rows}


def legacy_publication_author_ids(legacy_conn: Connection[Any]) -> list[int]:
    return [int(row["id"]) for row in legacy_publication_author_profile(legacy_conn)["authors"]]


def publication_status_profile(legacy_conn: Connection[Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(tz=UTC)
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, title, status, publish_date, expiry_date
        FROM blog_blogpost
        ORDER BY id
        """,
    )
    invalid: list[dict[str, Any]] = []
    outside_window: list[dict[str, Any]] = []
    distribution: dict[str, int] = {}
    for row in rows:
        try:
            target_status = publication_status(
                row["status"], row["publish_date"], row["expiry_date"], now=now, publication_id=int(row["id"])
            )
        except PublicationStatusError as exc:
            invalid.append({"id": row["id"], "title": row["title"], "status": row["status"], "error": str(exc)})
            continue
        if target_status == TARGET_STATUS_DRAFT and int(row["status"]) == LEGACY_STATUS_PUBLISHED:
            outside_window.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "publish_date": row["publish_date"],
                    "expiry_date": row["expiry_date"],
                }
            )
        distribution[target_status] = distribution.get(target_status, 0) + 1
    return {
        "row_count": len(rows),
        "valid_count": len(rows) - len(invalid),
        "invalid_count": len(invalid),
        "outside_window_count": len(outside_window),
        "distribution": dict(sorted(distribution.items())),
        "invalid": invalid,
        "outside_window": outside_window,
    }


def carousel_image_path_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, image_file, image
        FROM digipal_carouselitem
        ORDER BY id
        """,
    )
    normalized: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for row in rows:
        try:
            canonical = carousel_image_path(row["image_file"], row["image"], carousel_id=int(row["id"]))
        except CarouselImagePathError as exc:
            invalid.append(
                {
                    "id": row["id"],
                    "image_file": row["image_file"],
                    "image": row["image"],
                    "error": str(exc),
                }
            )
        else:
            normalized.append(
                {
                    "id": row["id"],
                    "image_file": row["image_file"],
                    "image": row["image"],
                    "canonical": canonical,
                }
            )
    return {
        "row_count": len(rows),
        "valid_count": len(normalized),
        "invalid_count": len(invalid),
        "paths": normalized,
        "invalid": invalid,
    }


def carousel_title_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, title
        FROM digipal_carouselitem
        ORDER BY id
        """,
    )
    normalized: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for row in rows:
        try:
            canonical = carousel_title(row["title"], carousel_id=int(row["id"]))
        except CarouselTitleError as exc:
            invalid.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "error": str(exc),
                }
            )
        else:
            normalized.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "canonical": canonical,
                }
            )
    return {
        "row_count": len(rows),
        "valid_count": len(normalized),
        "invalid_count": len(invalid),
        "titles": normalized,
        "invalid": invalid,
    }


def missing_target_publication_author_ids(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> list[int]:
    legacy_author_ids = legacy_publication_author_ids(legacy_conn)
    if not legacy_author_ids:
        return []
    rows = fetch_rows(target_conn, "SELECT id FROM auth_user WHERE id = ANY(%s)", (legacy_author_ids,))
    target_author_ids = {int(row["id"]) for row in rows}
    return sorted(author_id for author_id in legacy_author_ids if author_id not in target_author_ids)


def target_users_by_username(target_conn: Connection[Any], usernames: list[str]) -> dict[str, dict[str, Any]]:
    if not usernames:
        return {}
    rows = fetch_rows(
        target_conn,
        "SELECT id, username FROM auth_user WHERE username = ANY(%s) ORDER BY username",
        (sorted(set(usernames)),),
    )
    return {str(row["username"]): row for row in rows}


def restricted_image_profile(legacy_conn: Connection[Any]) -> dict[str, Any]:
    """Images the legacy site did not show in full to visitors: their own permission, or their repository's.

    100 is private, 200 thumbnail only, 300 public; with neither set, the legacy site treated an image as private.
    """
    rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          r.id AS repository_id,
          r.name AS repository,
          CASE WHEN coalesce(own.permission, inherited.permission, 100) <= 100
               THEN 'private' ELSE 'thumbnail_only' END AS permission,
          count(*) AS image_count,
          string_agg(i.id::text, ',' ORDER BY i.id) AS image_ids
        FROM digipal_image i
        LEFT JOIN digipal_itempart ip ON ip.id = i.item_part_id
        LEFT JOIN digipal_currentitem ci ON ci.id = ip.current_item_id
        LEFT JOIN digipal_repository r ON r.id = ci.repository_id
        LEFT JOIN digipal_mediapermission own ON own.id = i.media_permission_id
        LEFT JOIN digipal_mediapermission inherited ON inherited.id = r.media_permission_id
        WHERE coalesce(own.permission, inherited.permission, 100) < 300
        GROUP BY 1, 2, 3
        ORDER BY 1 NULLS LAST, 3
        """,
    )
    return {"count": sum(int(row["image_count"]) for row in rows), "by_repository": rows}


def build_source_profile(
    legacy_conn: Connection[Any],
    backend_contract: BackendContract,
    mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> dict[str, Any]:
    return {
        "place_list": place_list_profile(legacy_conn),
        "description_relationships": description_relationship_profile(legacy_conn),
        "catalogue_number_relationships": catalogue_number_relationship_profile(legacy_conn),
        "origin_place_integrity": origin_place_profile(legacy_conn),
        "historical_item_types": historical_item_type_profile(legacy_conn, backend_contract),
        "allograph_character_integrity": allograph_character_profile(legacy_conn),
        "character_types": character_type_profile(legacy_conn, mapping),
        "item_part_links": item_part_link_profile(legacy_conn, mapping),
        "legacy_publication_authors": legacy_publication_author_profile(legacy_conn),
        "publication_statuses": publication_status_profile(legacy_conn),
        "carousel_image_paths": carousel_image_path_profile(legacy_conn),
        "carousel_titles": carousel_title_profile(legacy_conn),
        "restricted_images": restricted_image_profile(legacy_conn),
    }


def source_profile_warnings(profile: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    description_counts = profile["description_relationships"]["counts"]
    if description_counts["text_only"]:
        warnings.append(
            "Legacy digipal_description contains text-only rows that are not imported by the current "
            f"historical-item description mapping: {description_counts['text_only']}"
        )
    if description_counts["both_links"]:
        warnings.append(
            "Legacy digipal_description contains rows linked to both a historical item and text; the current "
            f"importer treats them as historical-item descriptions: {description_counts['both_links']}"
        )
    if description_counts["neither_link"]:
        warnings.append(
            "Legacy digipal_description contains rows linked to neither a historical item nor text: "
            f"{description_counts['neither_link']}"
        )
    if description_counts["dangling_historical_item"]:
        warnings.append(
            "Legacy digipal_description contains rows whose historical_item_id does not exist: "
            f"{description_counts['dangling_historical_item']}"
        )

    item_part_links = profile.get("item_part_links", {})
    if item_part_links.get("exact_duplicate_link_count"):
        warnings.append(
            "Legacy digipal_itempartitem contains exact duplicate links, collapsed to one: "
            f"{item_part_links['exact_duplicate_link_count']}"
        )
    if item_part_links.get("multiple_link_count"):
        warnings.append(
            "Legacy digipal_itempart rows linked to several historical items; one link is kept, the others are "
            f"listed in source_profile.item_part_links.multiple: {item_part_links['multiple_link_count']}"
        )
    if item_part_links.get("unlinked_count"):
        warnings.append(
            "Legacy digipal_itempart rows without any historical item link: "
            f"{item_part_links['unlinked_count']} (policy: {item_part_links['policy']['unlinked_policy']})"
        )

    catalogue_counts = profile.get("catalogue_number_relationships", {}).get(
        "counts",
        {"missing_historical_item": 0, "dangling_historical_item": 0},
    )
    if catalogue_counts["missing_historical_item"]:
        warnings.append(
            "Legacy digipal_cataloguenumber contains rows without historical_item_id that are not imported as "
            f"target catalogue numbers: {catalogue_counts['missing_historical_item']}"
        )
    if catalogue_counts["dangling_historical_item"]:
        warnings.append(
            "Legacy digipal_cataloguenumber contains rows whose historical_item_id does not exist: "
            f"{catalogue_counts['dangling_historical_item']}"
        )

    place_list = profile.get("place_list", {})
    if int(place_list.get("merged_count", 0)):
        warnings.append(
            "Legacy digipal_place contains rows that share a name, ignoring case, with an earlier row and are "
            f"merged into it: {place_list['merged_count']}"
        )
    if int(place_list.get("added_institution_count", 0)):
        warnings.append(
            "Legacy digipal_institution contains rows used as a scriptorium or by an origin without a place, with no "
            f"place of the same name, which are added to the place list: {place_list['added_institution_count']}"
        )
    if int(place_list.get("name_clash_count", 0)):
        warnings.append(
            "Legacy digipal_place or digipal_institution contains place names that are the same, ignoring case, in "
            f"their first 150 characters but differ after them: {place_list['name_clash_count']}"
        )
    missing_origin_places = int(profile.get("origin_place_integrity", {}).get("missing_place_count", 0))
    if missing_origin_places:
        warnings.append(
            f"Legacy digipal_itemorigin contains rows with neither a place nor an institution: {missing_origin_places}"
        )
    merged_origins = int(profile.get("origin_place_integrity", {}).get("merged_count", 0))
    if merged_origins:
        warnings.append(
            "Legacy digipal_itemorigin contains rows that share a historical item and a place with an earlier row "
            f"and are merged into it: {merged_origins}"
        )

    invalid_historical_item_types = int(profile.get("historical_item_types", {}).get("invalid_count", 0))
    if invalid_historical_item_types:
        warnings.append(
            "Legacy digipal_historicalitem contains type values outside current HistoricalItem.type choices: "
            f"{invalid_historical_item_types}"
        )

    missing_allograph_characters = profile["allograph_character_integrity"]["missing_character_count"]
    if missing_allograph_characters:
        warnings.append(
            f"Legacy digipal_allograph contains rows with missing character links: {missing_allograph_characters}"
        )
    invalid_character_types = int(profile.get("character_types", {}).get("invalid_count", 0))
    if invalid_character_types:
        warnings.append(
            f"Legacy digipal_character contains unsupported ontograph type values: {invalid_character_types}"
        )
    invalid_carousel_paths = int(profile.get("carousel_image_paths", {}).get("invalid_count", 0))
    if invalid_carousel_paths:
        warnings.append(
            f"Legacy digipal_carouselitem contains image paths that cannot be mapped safely: {invalid_carousel_paths}"
        )
    invalid_carousel_titles = int(profile.get("carousel_titles", {}).get("invalid_count", 0))
    if invalid_carousel_titles:
        warnings.append(
            f"Legacy digipal_carouselitem contains titles that cannot be mapped safely: {invalid_carousel_titles}"
        )
    invalid_publication_statuses = int(profile.get("publication_statuses", {}).get("invalid_count", 0))
    if invalid_publication_statuses:
        warnings.append(f"Legacy blog_blogpost contains unsupported status values: {invalid_publication_statuses}")
    outside_window_publications = int(profile.get("publication_statuses", {}).get("outside_window_count", 0))
    if outside_window_publications:
        warnings.append(
            "Legacy blog_blogpost contains published posts outside their publish or expiry window, imported as "
            f"Draft: {outside_window_publications}"
        )
    restricted_images = int(profile.get("restricted_images", {}).get("count", 0))
    if restricted_images:
        warnings.append(
            "Images the legacy site did not show in full to visitors. The new site has no such setting and shows every "
            f"image it has a file for; listed in source_profile.restricted_images: {restricted_images}"
        )
    return warnings


def source_profile_blockers(
    profile: dict[str, Any],
    phases: tuple[str, ...],
    *,
    unsupported_description_policy: str = DESCRIPTION_POLICY_FAIL,
) -> list[str]:
    blockers: list[str] = []
    if "core_vocabularies" in phases and int(profile.get("place_list", {}).get("name_clash_count", 0)):
        blockers.append(
            "The core_vocabularies phase cannot import place names that are the same, ignoring case, in their first "
            "150 characters, because names are cut to 150 characters and must stay unique ignoring case. Review "
            "source_profile.place_list.name_clashes and repair the source data."
        )
    if "manuscripts" in phases:
        unsupported_descriptions = unsupported_description_count(profile)
        if unsupported_descriptions and unsupported_description_policy == DESCRIPTION_POLICY_FAIL:
            blockers.append(
                "The manuscripts phase cannot safely import all digipal_description rows. "
                "Run a dry run and review source_profile.description_relationships before choosing a mapping, "
                "quarantine, or exclusion policy. Use --unsupported-description-policy skip only after the "
                "skipped rows have been reviewed and recorded in the manifest."
            )
    historical_item_types = profile.get("historical_item_types", {})
    if "manuscripts" in phases and int(historical_item_types.get("invalid_count", 0)):
        blockers.append(
            "The manuscripts phase contains historical item type values outside current HistoricalItem.type "
            "choices. Review source_profile.historical_item_types.invalid and define an explicit mapping or "
            "source correction."
        )
    if "manuscripts" in phases and int(profile.get("origin_place_integrity", {}).get("missing_place_count", 0)):
        blockers.append(
            "The manuscripts phase cannot import origins with neither a place nor an institution, because every "
            "current origin needs a place. Repair the source data or define an explicit policy."
        )
    if "manuscripts" in phases and profile.get("item_part_links", {}).get("errors"):
        blockers.append(
            "The manuscripts phase needs exactly one historical item per item part: "
            + "; ".join(profile["item_part_links"]["errors"][:5])
            + ". Set item_part_links policies in the source mapping file after review."
        )
    if "symbols" in phases and profile["allograph_character_integrity"]["missing_character_count"]:
        blockers.append(
            "The symbols phase cannot import allographs whose character_id is missing from digipal_character. "
            "Repair the source data or define an explicit placeholder policy."
        )
    character_types = profile.get("character_types", {})
    if "symbols" in phases and int(character_types.get("invalid_count", 0)):
        blockers.append(
            "The symbols phase contains character ontograph type values that are not in the reviewed mapping. "
            "Review source_profile.character_types.invalid and define an explicit source-to-target mapping."
        )
    carousel_paths = profile.get("carousel_image_paths", {})
    if "publications" in phases and int(carousel_paths.get("invalid_count", 0)):
        blockers.append(
            "The publications phase contains carousel image paths that cannot be mapped safely. "
            "Review source_profile.carousel_image_paths.invalid and define an explicit source-to-target mapping."
        )
    carousel_titles = profile.get("carousel_titles", {})
    if "publications" in phases and int(carousel_titles.get("invalid_count", 0)):
        blockers.append(
            "The publications phase contains carousel titles that cannot be mapped safely. "
            "Review source_profile.carousel_titles.invalid and define an explicit source-to-target mapping."
        )
    if "publications" in phases and int(profile.get("publication_statuses", {}).get("invalid_count", 0)):
        blockers.append(
            "The publications phase contains blog post status values other than draft (1) and published (2). "
            "Review source_profile.publication_statuses.invalid and repair the source data; no post is published "
            "without a reviewed status."
        )
    return blockers


def assert_target_ready(counts: dict[str, int], phases: tuple[str, ...], *, allow_non_empty_target: bool) -> None:
    if allow_non_empty_target:
        return
    checked_tables = [table for phase in phases for table in PHASE_TARGET_TABLES[phase]]
    non_empty = {table: counts[table] for table in checked_tables if counts.get(table, 0)}
    if non_empty:
        formatted = ", ".join(f"{table}={count}" for table, count in sorted(non_empty.items()))
        raise LegacyMigrationImportError(
            "Target import tables are not empty. Refusing write import without --allow-non-empty-target. "
            f"Non-empty tables: {formatted}"
        )


def resolve_publication_author_id(conn: Connection[Any], *, author_id: int | None, username: str | None) -> int:
    if author_id is not None and username:
        raise LegacyMigrationImportError(
            "Use either --publication-author-id or --publication-author-username, not both"
        )
    if author_id is None and not username:
        raise LegacyMigrationImportError(
            "The publications phase requires --publication-author-id or --publication-author-username"
        )
    if author_id is not None:
        count = int(scalar(conn, "SELECT count(*) FROM auth_user WHERE id = %s", (author_id,)))
        if count != 1:
            raise LegacyMigrationImportError(f"No target auth_user found for id {author_id}")
        return author_id

    row_id = optional_scalar(conn, "SELECT id FROM auth_user WHERE username = %s", (username,))
    if row_id is None:
        raise LegacyMigrationImportError(f'No target auth_user found for username "{username}"')
    return int(row_id)


def target_author_username(conn: Connection[Any], author_id: int) -> str:
    username = optional_scalar(conn, "SELECT username FROM auth_user WHERE id = %s", (author_id,))
    if username is None:
        raise LegacyMigrationImportError(f"No target auth_user found for id {author_id}")
    return str(username)


def resolve_publication_author_assignments(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    options: ImportOptions,
) -> tuple[dict[int, int], PublicationAuthorPolicy, dict[str, Any]]:
    legacy_authors = legacy_publication_author_profile(legacy_conn)["authors"]

    if options.publication_author_policy == PUBLICATION_AUTHOR_POLICY_FALLBACK:
        resolved_author_id = resolve_publication_author_id(
            target_conn,
            author_id=options.publication_author_id,
            username=options.publication_author_username,
        )
        resolved_author_username = target_author_username(target_conn, resolved_author_id)
        return (
            {int(row["id"]): resolved_author_id for row in legacy_authors},
            PublicationAuthorPolicy(
                mode=PUBLICATION_AUTHOR_POLICY_FALLBACK,
                fallback_author_id=resolved_author_id,
                fallback_author_username=resolved_author_username,
            ),
            {
                "mode": PUBLICATION_AUTHOR_POLICY_FALLBACK,
                "target_author_id": resolved_author_id,
                "target_author_username": resolved_author_username,
                "status": "resolved",
            },
        )

    if options.publication_author_policy == PUBLICATION_AUTHOR_POLICY_LEGACY_ID:
        missing_ids = missing_target_publication_author_ids(legacy_conn, target_conn)
        if missing_ids:
            sample_ids = missing_ids[:10]
            raise LegacyMigrationImportError(
                "Legacy publication author id preservation requires matching target auth_user ids. "
                f"Missing target auth_user ids (sample): {', '.join(str(value) for value in sample_ids)}"
            )
        return (
            {int(row["id"]): int(row["id"]) for row in legacy_authors},
            PublicationAuthorPolicy(mode=PUBLICATION_AUTHOR_POLICY_LEGACY_ID),
            {
                "mode": PUBLICATION_AUTHOR_POLICY_LEGACY_ID,
                "status": "resolved",
                "mapped_legacy_author_count": len(legacy_authors),
            },
        )

    if options.publication_author_policy in (
        PUBLICATION_AUTHOR_POLICY_USERNAME,
        PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
    ):
        usernames = [str(row["username"]) for row in legacy_authors if row.get("username")]
        target_users = target_users_by_username(target_conn, usernames)
        fallback_author_id = None
        fallback_author_username = None
        if options.publication_author_policy == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK:
            fallback_author_id = resolve_publication_author_id(
                target_conn,
                author_id=options.publication_author_id,
                username=options.publication_author_username,
            )
            fallback_author_username = target_author_username(target_conn, fallback_author_id)

        assignments: dict[int, int] = {}
        missing_authors: list[dict[str, Any]] = []
        for legacy_author in legacy_authors:
            legacy_id = int(legacy_author["id"])
            legacy_username = str(legacy_author["username"])
            target_user = target_users.get(legacy_username)
            if target_user:
                assignments[legacy_id] = int(target_user["id"])
                continue
            missing_authors.append(legacy_author)
            if fallback_author_id is not None:
                assignments[legacy_id] = fallback_author_id

        if missing_authors and fallback_author_id is None:
            sample = ", ".join(str(row["username"]) for row in missing_authors[:10])
            raise LegacyMigrationImportError(
                "Publication username policy requires matching target users for every legacy author. "
                f"Missing target usernames (sample): {sample}"
            )

        report: dict[str, Any] = {
            "mode": options.publication_author_policy,
            "status": "resolved",
            "mapped_legacy_author_count": len(legacy_authors) - len(missing_authors),
            "fallback_legacy_author_count": len(missing_authors),
        }
        if fallback_author_id is not None:
            report["fallback_author_id"] = fallback_author_id
            report["fallback_author_username"] = fallback_author_username
        if missing_authors:
            report["fallback_legacy_author_sample"] = [
                {"id": row["id"], "username": row["username"], "post_count": row["post_count"]}
                for row in missing_authors[:10]
            ]
        return (
            assignments,
            PublicationAuthorPolicy(
                mode=options.publication_author_policy,
                fallback_author_id=fallback_author_id,
                fallback_author_username=fallback_author_username,
            ),
            report,
        )

    formatted = ", ".join(PUBLICATION_AUTHOR_POLICIES)
    raise LegacyMigrationImportError(
        f"Publication author policy must be one of: {formatted}. Got: {options.publication_author_policy}"
    )


def reset_sequences(conn: Connection[Any], tables: tuple[str, ...] = SEQUENCE_TABLES) -> int:
    reset_count = 0
    with conn.cursor() as cursor:
        for table in dict.fromkeys(tables):
            cursor.execute(
                """
                SELECT pg_get_serial_sequence(%s, 'id')
                """,
                (table,),
            )
            sequence_name = cursor.fetchone()[0]
            if not sequence_name:
                continue
            cursor.execute(
                f"""
                SELECT setval(%s, GREATEST(COALESCE((SELECT MAX(id) FROM {table}), 0), 1), true)
                """,
                (sequence_name,),
            )
            reset_count += 1
    return reset_count


def import_core_vocabularies(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}

    date_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, date, min_weight, max_weight, weight
        FROM digipal_date
        ORDER BY id
        """,
    )
    date_values = []
    for row in date_rows:
        min_weight, max_weight = parse_date_weights(row["date"], row["min_weight"], row["max_weight"], row["weight"])
        date_values.append(
            {"id": row["id"], "date": text_or_blank(row["date"]), "min_weight": min_weight, "max_weight": max_weight}
        )
    rows_imported["common_date"] = insert_rows(
        target_conn,
        """
        INSERT INTO common_date (id, date, min_weight, max_weight)
        VALUES (%(id)s, %(date)s, %(min_weight)s, %(max_weight)s)
        """,
        date_values,
    )

    place_rows = fetch_rows(
        legacy_conn,
        """
        SELECT p.id, p.name, min(kept.id) AS kept_id
        FROM digipal_place p
        JOIN digipal_place kept ON lower(coalesce(kept.name, '')) = lower(coalesce(p.name, ''))
        GROUP BY p.id, p.name
        ORDER BY p.id
        """,
    )
    rows_imported["common_place"] = insert_rows(
        target_conn,
        "INSERT INTO common_place (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": truncate(row["name"], 150)} for row in place_rows if row["id"] == row["kept_id"]],
    )
    institution_place_rows = fetch_rows(
        legacy_conn, f"SELECT id, name FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places ORDER BY id"
    )
    if institution_place_rows:
        rows_imported["common_place"] += insert_rows(
            target_conn,
            "INSERT INTO common_place (id, name) VALUES (%(id)s, %(name)s)",
            [{"id": row["id"], "name": truncate(row["name"], 150)} for row in institution_place_rows],
        )

    format_rows = fetch_rows(legacy_conn, "SELECT id, name FROM digipal_format ORDER BY id")
    rows_imported["manuscripts_itemformat"] = insert_rows(
        target_conn,
        "INSERT INTO manuscripts_itemformat (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": truncate(row["name"], 100)} for row in format_rows],
    )

    source_rows = fetch_rows(legacy_conn, "SELECT id, name, label FROM digipal_source ORDER BY id")
    rows_imported["manuscripts_bibliographicsource"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_bibliographicsource (id, name, label)
        VALUES (%(id)s, %(name)s, %(label)s)
        """,
        [
            {
                "id": row["id"],
                "name": text_or_blank(row["name"]),
                "label": truncate(row["label"] or row["name"], 100),
            }
            for row in source_rows
        ],
    )

    repository_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          r.id,
          r.name,
          r.short_name,
          r.url,
          p.name AS place,
          (
            SELECT min(kept.id)
            FROM digipal_place linked
            JOIN digipal_place kept ON lower(coalesce(kept.name, '')) = lower(coalesce(linked.name, ''))
            WHERE linked.id = r.place_id
          ) AS place_id
        FROM digipal_repository r
        LEFT JOIN digipal_place p ON p.id = r.place_id
        ORDER BY r.id
        """,
    )
    repositories = []
    for row in repository_rows:
        label = repository_label(int(row["id"]), row["name"], row["short_name"], mapping=ctx.source_mapping)
        repositories.append(
            {
                "id": row["id"],
                "name": truncate(row["name"] or label, 100),
                "label": label,
                "place_id": row["place_id"],
                "url": row["url"] or None,
                "type": repository_type(row["place"]),
            }
        )
    rows_imported["manuscripts_repository"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_repository (id, name, label, place_id, url, type)
        VALUES (%(id)s, %(name)s, %(label)s, %(place_id)s, %(url)s, %(type)s)
        """,
        repositories,
    )
    return rows_imported


def copyright_notice_writes(
    legacy_conn: Connection[Any], target_conn: Connection[Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The notices of the repositories that have none in the target, and a warning for each link left out."""
    empty_ids = {
        int(row["id"])
        for row in fetch_rows(
            target_conn, "SELECT id FROM manuscripts_repository WHERE attribution = '' AND rights_statement = ''"
        )
    }
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for legacy_row in fetch_rows(legacy_conn, "SELECT id, copyright_notice FROM digipal_repository ORDER BY id"):
        row_id = int(legacy_row["id"])
        notice = copyright_notice(legacy_row["copyright_notice"])
        if row_id not in empty_ids or not notice.attribution:
            continue
        rows.append({"id": row_id, "attribution": notice.attribution, "rights_statement": notice.rights_statement})
        if notice.dropped_links:
            warnings.append(
                f"The copyright notice of repository {row_id} linked to the legacy site; the words are kept, the "
                f"address is not: {', '.join(notice.dropped_links)}"
            )
    return rows, warnings


def import_copyright_notices(ctx: ImportContext) -> dict[str, int]:
    """Fill in the notice of each repository that has none, so a site imported before can get them too."""
    rows, warnings = copyright_notice_writes(ctx.legacy_conn, ctx.target_conn)
    ctx.phase_warnings.extend(warnings)
    updated = insert_rows(
        ctx.target_conn,
        """
        UPDATE manuscripts_repository
        SET attribution = %(attribution)s, rights_statement = %(rights_statement)s
        WHERE id = %(id)s
        """,
        rows,
    )
    return {"manuscripts_repository": updated}


def import_symbols(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}

    character_rows = fetch_rows(
        legacy_conn,
        """
        SELECT c.id, c.name, ot.name AS ontograph_type_name, cf.name AS form_name
        FROM digipal_character c
        LEFT JOIN digipal_characterform cf ON cf.id = c.form_id
        LEFT JOIN digipal_ontograph o ON o.id = c.ontograph_id
        LEFT JOIN digipal_ontographtype ot ON ot.id = o.ontograph_type_id
        ORDER BY c.id
        """,
    )
    rows_imported["symbols_structure_character"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_character (id, name, type)
        VALUES (%(id)s, %(name)s, %(type)s)
        """,
        [
            {
                "id": row["id"],
                "name": text_or_blank(row["name"]),
                "type": character_type(
                    row["ontograph_type_name"],
                    row["form_name"],
                    character_id=int(row["id"]),
                    mapping=ctx.source_mapping,
                )
                or None,
            }
            for row in character_rows
        ],
    )

    allograph_rows = fetch_rows(legacy_conn, "SELECT id, name, character_id FROM digipal_allograph ORDER BY id")
    allographs = [
        {"id": row["id"], "name": text_or_blank(row["name"]), "character_id": row["character_id"]}
        for row in allograph_rows
    ]
    rows_imported["symbols_structure_allograph"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_allograph (id, name, character_id)
        VALUES (%(id)s, %(name)s, %(character_id)s)
        """,
        allographs,
    )

    feature_rows = fetch_rows(legacy_conn, "SELECT id, name FROM digipal_feature ORDER BY id")
    rows_imported["symbols_structure_feature"] = insert_rows(
        target_conn,
        "INSERT INTO symbols_structure_feature (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": text_or_blank(row["name"])} for row in feature_rows],
    )

    component_rows = fetch_rows(legacy_conn, "SELECT id, name FROM digipal_component ORDER BY id")
    rows_imported["symbols_structure_component"] = insert_rows(
        target_conn,
        "INSERT INTO symbols_structure_component (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": text_or_blank(row["name"])} for row in component_rows],
    )

    component_feature_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, component_id, feature_id
        FROM digipal_component_features
        ORDER BY id
        """,
    )
    rows_imported["symbols_structure_component_features"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_component_features (id, component_id, feature_id)
        VALUES (%(id)s, %(component_id)s, %(feature_id)s)
        """,
        component_feature_rows,
    )

    allograph_component_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, allograph_id, component_id
        FROM digipal_allographcomponent
        WHERE id <> 46
        ORDER BY id
        """,
    )
    rows_imported["symbols_structure_allographcomponent"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_allographcomponent (id, allograph_id, component_id)
        VALUES (%(id)s, %(allograph_id)s, %(component_id)s)
        """,
        allograph_component_rows,
    )

    allograph_component_feature_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, allographcomponent_id AS allograph_component_id, feature_id, false AS set_by_default
        FROM digipal_allographcomponent_features
        WHERE id <> 127
        ORDER BY id
        """,
    )
    rows_imported["symbols_structure_allographcomponentfeature"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_allographcomponentfeature (
          id, allograph_component_id, feature_id, set_by_default
        )
        VALUES (%(id)s, %(allograph_component_id)s, %(feature_id)s, %(set_by_default)s)
        """,
        allograph_component_feature_rows,
    )

    position_rows = fetch_rows(legacy_conn, "SELECT id, name FROM digipal_aspect ORDER BY id")
    rows_imported["symbols_structure_position"] = insert_rows(
        target_conn,
        "INSERT INTO symbols_structure_position (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": text_or_blank(row["name"])} for row in position_rows],
    )

    allograph_position_rows = fetch_rows(
        legacy_conn,
        """
        SELECT allograph_id, aspect_id AS position_id
        FROM digipal_allograph_aspects
        ORDER BY allograph_id, aspect_id
        """,
    )
    rows_imported["symbols_structure_allographposition"] = insert_rows(
        target_conn,
        """
        INSERT INTO symbols_structure_allographposition (allograph_id, position_id)
        VALUES (%(allograph_id)s, %(position_id)s)
        """,
        allograph_position_rows,
    )
    return rows_imported


def merge_origin_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda row: row["id"]):
        groups.setdefault((row["historical_item_id"], row["place_id"]), []).append(row)
    merged: list[dict[str, Any]] = []
    for group in groups.values():
        kept = group[0]
        evidence = text_or_blank(kept["evidence"])
        if len(group) > 1:
            parts: list[str] = []
            for row in group:
                text = text_or_blank(row["evidence"]).strip()
                if text and text not in parts:
                    parts.append(text)
            evidence = "; ".join(parts)
        merged.append(
            {
                "id": kept["id"],
                "historical_item_id": kept["historical_item_id"],
                "place_id": kept["place_id"],
                "evidence": evidence,
                "dubitable": any(bool(row["dubitable"]) for row in group),
            }
        )
    return merged


def import_manuscripts(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}

    current_item_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, repository_id, shelfmark, description
        FROM digipal_currentitem
        ORDER BY id
        """,
    )
    rows_imported["manuscripts_currentitem"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_currentitem (id, repository_id, shelfmark, description)
        VALUES (%(id)s, %(repository_id)s, %(shelfmark)s, %(description)s)
        """,
        [
            {
                "id": row["id"],
                "repository_id": row["repository_id"],
                "shelfmark": truncate(row["shelfmark"], 60),
                "description": text_or_blank(row["description"]),
            }
            for row in current_item_rows
        ],
    )

    historical_item_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          h.id,
          t.name AS type,
          h.historical_item_format_id AS format_id,
          l.name AS language,
          hair.label AS hair_type
        FROM digipal_historicalitem h
        LEFT JOIN digipal_historicalitemtype t ON t.id = h.historical_item_type_id
        LEFT JOIN digipal_language l ON l.id = h.language_id
        LEFT JOIN digipal_hair hair ON hair.id = h.hair_id
        ORDER BY h.id
        """,
    )
    rows_imported["manuscripts_historicalitem"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_historicalitem (id, type, format_id, language, hair_type)
        VALUES (%(id)s, %(type)s, %(format_id)s, %(language)s, %(hair_type)s)
        """,
        [
            {
                "id": row["id"],
                "type": historical_item_type(
                    row["type"],
                    historical_item_id=int(row["id"]),
                    allowed_values=ctx.backend_contract.historical_item_type_values,
                ),
                "format_id": row["format_id"],
                "language": row["language"] or None,
                "hair_type": choice_value(row["hair_type"], max_length=20),
            }
            for row in historical_item_rows
        ],
    )

    if ctx.options.unsupported_description_policy == DESCRIPTION_POLICY_SKIP:
        description_rows = fetch_rows(
            legacy_conn,
            """
            SELECT d.id, d.historical_item_id, d.source_id, d.description AS content
            FROM digipal_description d
            WHERE d.historical_item_id IS NOT NULL
              AND EXISTS (
                SELECT 1 FROM digipal_historicalitem h WHERE h.id = d.historical_item_id
              )
            ORDER BY d.id
            """,
        )
    else:
        description_rows = fetch_rows(
            legacy_conn,
            """
            SELECT id, historical_item_id, source_id, description AS content
            FROM digipal_description
            ORDER BY id
            """,
        )
    rows_imported["manuscripts_historicalitemdescription"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_historicalitemdescription (id, historical_item_id, source_id, content)
        VALUES (%(id)s, %(historical_item_id)s, %(source_id)s, %(content)s)
        """,
        [
            {
                "id": row["id"],
                "historical_item_id": row["historical_item_id"],
                "source_id": row["source_id"],
                "content": text_or_blank(row["content"]),
            }
            for row in description_rows
        ],
    )

    catalogue_rows = fetch_rows(
        legacy_conn,
        """
        SELECT c.id, c.historical_item_id, c.source_id AS catalogue_id, c.number, c.url
        FROM digipal_cataloguenumber c
        WHERE c.historical_item_id IS NOT NULL
          AND EXISTS (
            SELECT 1 FROM digipal_historicalitem h WHERE h.id = c.historical_item_id
          )
        ORDER BY c.id
        """,
    )
    rows_imported["manuscripts_cataloguenumber"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_cataloguenumber (id, historical_item_id, catalogue_id, number, url)
        VALUES (%(id)s, %(historical_item_id)s, %(catalogue_id)s, %(number)s, %(url)s)
        """,
        [
            {
                "id": row["id"],
                "historical_item_id": row["historical_item_id"],
                "catalogue_id": row["catalogue_id"],
                "number": truncate(row["number"], 30),
                "url": row["url"] or None,
            }
            for row in catalogue_rows
        ],
    )

    origin_rows = fetch_rows(legacy_conn, f"SELECT * FROM ({ORIGIN_PLACES_SQL}) origins ORDER BY origins.id")
    rows_imported["manuscripts_historicalitemorigin"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_historicalitemorigin (id, historical_item_id, place_id, evidence, dubitable)
        VALUES (%(id)s, %(historical_item_id)s, %(place_id)s, %(evidence)s, %(dubitable)s)
        """,
        merge_origin_rows(origin_rows),
    )

    links_policy = ctx.source_mapping.item_part_links
    placeholder_id = links_policy.placeholder_id
    item_part_rows = fetch_rows(
        legacy_conn,
        """
        SELECT ip.id, ip.current_item_id, ip.custom_label, ip.locus AS item_part_locus
        FROM digipal_itempart ip
        ORDER BY ip.id
        """,
    )
    resolved = resolve_item_part_links(
        [int(row["id"]) for row in item_part_rows], fetch_rows(legacy_conn, ITEM_PART_LINKS_SQL), links_policy
    )
    if resolved["errors"]:
        raise LegacyMigrationImportError("; ".join(resolved["errors"]))
    null_image_count = int(scalar(legacy_conn, "SELECT count(*) FROM digipal_image WHERE item_part_id IS NULL"))
    if placeholder_id is not None and (resolved["unlinked"] or null_image_count):
        placeholder = links_policy.placeholder_historical_item
        assert placeholder is not None
        rows_imported["manuscripts_historicalitem"] += insert_rows(
            target_conn,
            "INSERT INTO manuscripts_historicalitem (id, type) VALUES (%(id)s, %(type)s)",
            [
                {
                    "id": placeholder.id,
                    "type": historical_item_type(
                        placeholder.type,
                        historical_item_id=placeholder.id,
                        allowed_values=ctx.backend_contract.historical_item_type_values,
                    ),
                }
            ],
        )
    item_parts = []
    for row in item_part_rows:
        link = resolved["chosen"][int(row["id"])]
        item_parts.append(
            {
                "id": row["id"],
                "current_item_id": row["current_item_id"],
                "historical_item_id": link["historical_item_id"] if link else placeholder_id,
                "current_item_locus": truncate((link or {}).get("locus") or row["item_part_locus"] or "", 30),
                "custom_label": truncate(row["custom_label"] or "", 80),
            }
        )
    if null_image_count:
        item_parts.insert(
            0,
            {
                "id": -1,
                "current_item_id": None if placeholder_id is not None else 2,
                "historical_item_id": placeholder_id if placeholder_id is not None else 1,
                "current_item_locus": "-public.manuscripts_itemimage",
                "custom_label": "Created for all the nulls contained in public.digipal_image ",
            },
        )
    rows_imported["manuscripts_itempart"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_itempart (
          id, historical_item_id, custom_label, current_item_id, current_item_locus
        )
        VALUES (%(id)s, %(historical_item_id)s, %(custom_label)s, %(current_item_id)s, %(current_item_locus)s)
        """,
        item_parts,
    )

    image_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, item_part_id, iipimage, image, locus
        FROM digipal_image
        ORDER BY id
        """,
    )
    rows_imported["manuscripts_itemimage"] = insert_rows(
        target_conn,
        """
        INSERT INTO manuscripts_itemimage (id, item_part_id, image, locus)
        VALUES (%(id)s, %(item_part_id)s, %(image)s, %(locus)s)
        """,
        [
            {
                "id": row["id"],
                "item_part_id": row["item_part_id"] or -1,
                "image": truncate(
                    legacy_image_path(
                        row["iipimage"], row["image"], image_id=int(row["id"]), mapping=ctx.source_mapping
                    ),
                    200,
                ),
                "locus": truncate(row["locus"] or "", 72),
            }
            for row in image_rows
        ],
    )
    return rows_imported


def assign_hand_display_orders(hands: list[dict[str, Any]]) -> None:
    """Number each item part's hands 1, 2, … like backend migration scribes 0019 does.

    The backend replaced Hand.num/priority/is_default with one display_order. Legacy hands
    have no priority/default flag, so the order is legacy ``num``, then name, then id.
    """

    position_by_part: dict[Any, int] = {}
    for hand in sorted(
        hands,
        key=lambda h: (h["item_part_id"] is None, h["item_part_id"] or 0, h["num"], h["name"].casefold(), h["id"]),
    ):
        position = position_by_part.get(hand["item_part_id"], 0) + 1
        position_by_part[hand["item_part_id"]] = position
        hand["display_order"] = position


def import_scribes_hands(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}

    scribe_rows = fetch_rows(
        legacy_conn,
        f"""
        SELECT
          scribe.id,
          scribe.name,
          (
            SELECT coalesce(
              (
                SELECT min(existing.id)
                FROM digipal_place existing
                WHERE lower(coalesce(existing.name, '')) = lower(coalesce(institution.name, ''))
              ),
              (
                SELECT institution_places.id
                FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places
                WHERE institution_places.name_key = lower(coalesce(institution.name, ''))
              )
            )
            FROM digipal_institution institution
            WHERE institution.id = scribe.scriptorium_id
          ) AS scriptorium_id
        FROM digipal_scribe scribe
        ORDER BY scribe.id
        """,
    )
    scribes = [{"id": -1, "name": "[name] update records relations later", "scriptorium_id": None, "period_id": None}]
    scribes.extend(
        {
            "id": row["id"],
            "name": text_or_blank(row["name"]),
            "scriptorium_id": row["scriptorium_id"],
            "period_id": None,
        }
        for row in scribe_rows
    )
    rows_imported["scribes_scribe"] = insert_rows(
        target_conn,
        """
        INSERT INTO scribes_scribe (id, name, scriptorium_id, period_id)
        VALUES (%(id)s, %(name)s, %(scriptorium_id)s, %(period_id)s)
        """,
        scribes,
    )

    script_rows = fetch_rows(legacy_conn, "SELECT id, name FROM digipal_script ORDER BY id")
    rows_imported["scribes_script"] = insert_rows(
        target_conn,
        "INSERT INTO scribes_script (id, name) VALUES (%(id)s, %(name)s)",
        [{"id": row["id"], "name": text_or_blank(row["name"])} for row in script_rows],
    )

    hand_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          id,
          item_part_id,
          scribe_id,
          script_id,
          assigned_date_id,
          (
            SELECT min(kept.id)
            FROM digipal_place assigned
            JOIN digipal_place kept ON lower(coalesce(kept.name, '')) = lower(coalesce(assigned.name, ''))
            WHERE assigned.id = digipal_hand.assigned_place_id
          ) AS assigned_place_id,
          label,
          display_label,
          num
        FROM digipal_hand
        ORDER BY id
        """,
    )
    hands = []
    for row in hand_rows:
        hands.append(
            {
                "id": row["id"],
                "scribe_id": row["scribe_id"] or -1,
                "item_part_id": row["item_part_id"],
                "script_id": row["script_id"],
                "name": truncate(row["label"] or row["display_label"] or f"Hand {row['id']}", 100),
                "num": row["num"] or 1,
                "date_id": row["assigned_date_id"],
                "place_id": row["assigned_place_id"],
            }
        )
    assign_hand_display_orders(hands)
    rows_imported["scribes_hand"] = insert_rows(
        target_conn,
        """
        INSERT INTO scribes_hand (
          id, scribe_id, item_part_id, script_id, name, display_order, date_id, place_id
        )
        VALUES (
          %(id)s, %(scribe_id)s, %(item_part_id)s, %(script_id)s, %(name)s, %(display_order)s,
          %(date_id)s, %(place_id)s
        )
        """,
        hands,
    )
    hand_image_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, hand_id, image_id AS itemimage_id
        FROM digipal_hand_images
        ORDER BY id
        """,
    )
    rows_imported["scribes_hand_item_part_images"] = insert_rows(
        target_conn,
        """
        INSERT INTO scribes_hand_item_part_images (id, hand_id, itemimage_id)
        VALUES (%(id)s, %(hand_id)s, %(itemimage_id)s)
        """,
        hand_image_rows,
    )
    return rows_imported


def legacy_dates_plan(legacy_conn: Connection[Any]) -> DatesPlan:
    dates = {
        int(row["id"]): LegacyDate(
            int(row["id"]),
            text_or_blank(row["date"]),
            parse_date_weights(row["date"], row["min_weight"], row["max_weight"], row["weight"]),
        )
        for row in fetch_rows(legacy_conn, "SELECT id, date, min_weight, max_weight, weight FROM digipal_date")
    }
    return plan_dates(
        dates,
        items=fetch_rows(legacy_conn, "SELECT id, date, date_sort FROM digipal_historicalitem"),
        item_evidence=fetch_rows(
            legacy_conn,
            """
            SELECT id, historical_item_id, date_id, date_description, is_firm_date, evidence
            FROM digipal_dateevidence
            WHERE historical_item_id IS NOT NULL
            """,
        ),
        item_dates=fetch_rows(
            legacy_conn,
            """
            SELECT id, historical_item_id, date_id, evidence, dubitable, addition, vernacular
            FROM digipal_historicalitemdate
            """,
        ),
        hands=fetch_rows(legacy_conn, "SELECT id, assigned_date_id FROM digipal_hand"),
        hand_evidence=fetch_rows(
            legacy_conn,
            """
            SELECT e.id, e.hand_id, e.date_id, e.date_description, e.evidence, r.name AS reference
            FROM digipal_dateevidence e
            LEFT JOIN digipal_reference r ON r.id = e.reference_id
            WHERE e.hand_id IS NOT NULL
            """,
        ),
        scribes=fetch_rows(legacy_conn, "SELECT id, date FROM digipal_scribe"),
    )


def target_dates_state(conn: Connection[Any]) -> TargetDates:
    def records(query: str) -> dict[int, Current]:
        return {
            int(row["id"]): Current(row["date_id"], text_or_blank(row["dating_notes"]))
            for row in fetch_rows(conn, query)
        }

    def links(query: str) -> set[tuple[int, int]]:
        return {(int(row["owner_id"]), int(row["date_id"])) for row in fetch_rows(conn, query)}

    return TargetDates(
        dates={
            int(row["id"]): text_or_blank(row["date"]) for row in fetch_rows(conn, "SELECT id, date FROM common_date")
        },
        items=records("SELECT id, date_id, dating_notes FROM manuscripts_historicalitem"),
        hands=records("SELECT id, date_id, dating_notes FROM scribes_hand"),
        scribes=records("SELECT id, period_id AS date_id, dating_notes FROM scribes_scribe"),
        item_links=links("SELECT historical_item_id AS owner_id, date_id FROM manuscripts_historicalitemprobabledate"),
        hand_links=links("SELECT hand_id AS owner_id, date_id FROM scribes_handprobabledate"),
    )


def insert_new_dates(conn: Connection[Any], new_dates: dict[str, FreeDate]) -> dict[str, int]:
    new_ids: dict[str, int] = {}
    if new_dates:
        # A database restored or imported by hand can have its sequence behind its ids.
        reset_sequences(conn, ("common_date",))
    with conn.cursor() as cursor:
        for key, date in new_dates.items():
            start, end = date.years or (0, 0)
            cursor.execute(
                "INSERT INTO common_date (date, min_weight, max_weight) VALUES (%s, %s, %s) RETURNING id",
                (date.label, start, end),
            )
            new_ids[key] = int(cursor.fetchone()[0])
    return new_ids


def execute_statements(conn: Connection[Any], statements: tuple[tuple[str, list[tuple[Any, ...]]], ...]) -> None:
    with conn.cursor() as cursor:
        for query, params in statements:
            if params:
                cursor.executemany(query, params)


def apply_date_writes(conn: Connection[Any], writes: DateWrites) -> dict[str, int]:
    new_ids = insert_new_dates(conn, writes.new_dates)

    def date_id(ref: int | str) -> int:
        return new_ids[ref] if isinstance(ref, str) else ref

    statements = (
        (
            "UPDATE manuscripts_historicalitem SET date_id = %s WHERE id = %s AND date_id IS NULL",
            [(date_id(ref), item_id) for item_id, ref in writes.item_dates.items()],
        ),
        (
            "DELETE FROM manuscripts_historicalitemprobabledate p USING manuscripts_historicalitem i "
            "WHERE p.historical_item_id = %s AND p.date_id = %s AND i.id = p.historical_item_id AND i.date_id = %s",
            [(item_id, linked, date_id(writes.item_dates[item_id])) for item_id, linked in writes.item_unlinks],
        ),
        (
            "UPDATE manuscripts_historicalitem SET dating_notes = %s WHERE id = %s AND coalesce(dating_notes, '') = ''",
            [(notes, item_id) for item_id, notes in writes.item_notes.items()],
        ),
        (
            "INSERT INTO manuscripts_historicalitemprobabledate (historical_item_id, date_id) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            [(item_id, date_id(ref)) for item_id, ref in writes.item_links],
        ),
        (
            "UPDATE scribes_hand SET dating_notes = %s WHERE id = %s AND coalesce(dating_notes, '') = ''",
            [(notes, hand_id) for hand_id, notes in writes.hand_notes.items()],
        ),
        (
            "INSERT INTO scribes_handprobabledate (hand_id, date_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [(hand_id, date_id(ref)) for hand_id, ref in writes.hand_links],
        ),
        (
            "UPDATE scribes_scribe SET period_id = %s WHERE id = %s AND period_id IS NULL",
            [(date_id(ref), scribe_id) for scribe_id, ref in writes.scribe_periods.items()],
        ),
        (
            "UPDATE scribes_scribe SET dating_notes = %s WHERE id = %s AND coalesce(dating_notes, '') = ''",
            [(notes, scribe_id) for scribe_id, notes in writes.scribe_notes.items()],
        ),
    )
    execute_statements(conn, statements)
    return {
        "common_date": len(writes.new_dates),
        "manuscripts_historicalitem": len(writes.item_dates.keys() | writes.item_notes.keys()),
        "manuscripts_historicalitemprobabledate": len(writes.item_links),
        "scribes_hand": len(writes.hand_notes),
        "scribes_handprobabledate": len(writes.hand_links),
        "scribes_scribe": len(writes.scribe_periods.keys() | writes.scribe_notes.keys()),
    }


def dates_plan_counts(plan: DatesPlan) -> dict[str, int]:
    return {
        "manuscripts_historicalitem": sum(1 for item in plan.items if item.date is not None or item.notes),
        "manuscripts_historicalitemprobabledate": sum(len(item.probable_dates) for item in plan.items),
        "scribes_hand": sum(1 for hand in plan.hands if hand.notes),
        "scribes_handprobabledate": sum(len(hand.probable_dates) for hand in plan.hands),
        "scribes_scribe": sum(1 for scribe in plan.scribes if scribe.date is not None or scribe.notes),
    }


def dates_plan_warnings(plan: DatesPlan) -> list[str]:
    if not plan.unread:
        return []
    shown = "; ".join(plan.unread[:10]) + ("; ..." if len(plan.unread) > 10 else "")
    return [
        f"Dates phase leaves out {len(plan.unread)} date labels that are undated or have no readable years, "
        f"and keeps their words in the dating notes: {shown}"
    ]


def import_dates(ctx: ImportContext) -> dict[str, int]:
    plan = ctx.dates_plan or legacy_dates_plan(ctx.legacy_conn)
    writes = plan_date_writes(plan, target_dates_state(ctx.target_conn))
    counts = apply_date_writes(ctx.target_conn, writes)
    if writes.item_unlinks:
        ctx.phase_warnings.append(
            f"Dates phase removed {len(writes.item_unlinks)} probable dates that are now their item's date."
        )
    for kind, count in writes.missing.items():
        if count:
            ctx.phase_warnings.append(f"Dates phase skipped {count} {kind} that are not in the target database.")
    return counts


def default_dates_output_path(manifest_path: Path | None) -> Path | None:
    if manifest_path is None:
        return None
    return manifest_path.with_name(f"{manifest_path.stem}-dates.csv")


def write_dates_export(path: Path, plan: DatesPlan) -> dict[str, Any]:
    columns = ["record", "id", "rule", "date", "probable_dates", "dating_notes"]
    rows = [
        {
            "record": record.record,
            "id": record.record_id,
            "rule": record.rule,
            "date": ref_label(record.date, plan.dates) if record.date is not None else "",
            "probable_dates": "; ".join(ref_label(ref, plan.dates) for ref in record.probable_dates),
            "dating_notes": " | ".join(record.notes),
        }
        for record in plan.items + plan.hands + plan.scribes
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    reason_counts: dict[str, int] = {}
    for record in plan.items + plan.hands + plan.scribes:
        reason = f"{record.record}: {record.rule}"
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    return {"artifact_type": "legacy_dates_plan", "row_count": len(rows), "reason_counts": reason_counts}


TEXTS_SKIPPED_WARNINGS = {
    "texts": "Texts phase skipped {count} texts whose id or name another text already uses in the target database.",
    "links": (
        "Texts phase skipped {count} text links whose id or item part and text another link already uses, or whose "
        "text was skipped."
    ),
    "item parts": "Texts phase skipped {count} text links whose item part is not in the target database.",
    "dates": "Texts phase skipped {count} dates that are not in the target database.",
}


def legacy_texts_plan(legacy_conn: Connection[Any]) -> TextsPlan:
    return plan_texts(
        (row["date"] for row in fetch_rows(legacy_conn, "SELECT date FROM digipal_date")),
        fetch_rows(legacy_conn, "SELECT id, name, date, date_sort FROM digipal_text"),
        fetch_rows(legacy_conn, "SELECT id, text_id, item_part_id, date, locus FROM digipal_textitempart"),
    )


def target_texts_state(conn: Connection[Any]) -> TargetTexts:
    return TargetTexts(
        dates={
            int(row["id"]): text_or_blank(row["date"]) for row in fetch_rows(conn, "SELECT id, date FROM common_date")
        },
        texts={
            int(row["id"]): TargetText(text_or_blank(row["name"]), row["date_id"], text_or_blank(row["dating_notes"]))
            for row in fetch_rows(conn, "SELECT id, name, date_id, dating_notes FROM manuscripts_text")
        },
        links={
            int(row["id"]): TargetTextLink(
                int(row["text_id"]), int(row["item_part_id"]), row["copy_date_id"], text_or_blank(row["locus"])
            )
            for row in fetch_rows(
                conn, "SELECT id, text_id, item_part_id, copy_date_id, locus FROM manuscripts_textitempart"
            )
        },
        item_parts={int(row["id"]) for row in fetch_rows(conn, "SELECT id FROM manuscripts_itempart")},
    )


def apply_text_writes(conn: Connection[Any], writes: TextWrites) -> dict[str, int]:
    new_ids = insert_new_dates(conn, writes.new_dates)

    def date_id(ref: int | str | None) -> int | None:
        return new_ids[ref] if isinstance(ref, str) else ref

    execute_statements(
        conn,
        (
            (
                "INSERT INTO manuscripts_text (id, name, date_id, dating_notes) VALUES (%s, %s, %s, %s)",
                [(text_id, name, date_id(ref), notes) for text_id, name, ref, notes in writes.new_texts],
            ),
            (
                "UPDATE manuscripts_text SET date_id = %s WHERE id = %s AND date_id IS NULL",
                [(date_id(ref), text_id) for text_id, ref in writes.text_dates.items()],
            ),
            (
                "UPDATE manuscripts_text SET dating_notes = %s WHERE id = %s AND dating_notes = ''",
                [(notes, text_id) for text_id, notes in writes.text_notes.items()],
            ),
            (
                "INSERT INTO manuscripts_textitempart (id, text_id, item_part_id, copy_date_id, locus) "
                "VALUES (%s, %s, %s, %s, %s)",
                [
                    (link_id, text_id, item_part_id, date_id(ref), locus)
                    for link_id, text_id, item_part_id, ref, locus in writes.new_links
                ],
            ),
            (
                "UPDATE manuscripts_textitempart SET copy_date_id = %s WHERE id = %s AND copy_date_id IS NULL",
                [(date_id(ref), link_id) for link_id, ref in writes.link_copy_dates.items()],
            ),
            (
                "UPDATE manuscripts_textitempart SET locus = %s WHERE id = %s AND locus = ''",
                [(locus, link_id) for link_id, locus in writes.link_loci.items()],
            ),
        ),
    )
    reset_sequences(conn, ("manuscripts_text", "manuscripts_textitempart"))
    return {
        "common_date": len(writes.new_dates),
        "manuscripts_text": len(writes.new_texts) + len(writes.text_dates.keys() | writes.text_notes.keys()),
        "manuscripts_textitempart": len(writes.new_links)
        + len(writes.link_copy_dates.keys() | writes.link_loci.keys()),
    }


def texts_plan_warnings(plan: TextsPlan) -> list[str]:
    warnings = []
    for kind, labels in (("text dates", plan.unread_text_dates()), ("copy dates", plan.unread_copy_dates())):
        if labels:
            shown = "; ".join(sorted(set(labels))[:10])
            warnings.append(
                f"Texts phase leaves {len(labels)} {kind} empty because they are undated or have no readable "
                f"years: {shown}"
            )
    return warnings


def import_texts(ctx: ImportContext) -> dict[str, int]:
    plan = ctx.texts_plan or legacy_texts_plan(ctx.legacy_conn)
    writes = plan_text_writes(plan, target_texts_state(ctx.target_conn))
    counts = apply_text_writes(ctx.target_conn, writes)
    ctx.phase_warnings.extend(
        TEXTS_SKIPPED_WARNINGS[reason].format(count=count) for reason, count in writes.skipped.items() if count
    )
    return counts


HAND_DESCRIPTIONS_SKIPPED_WARNINGS = {
    "old descriptions": (
        "Hand descriptions phase kept {count} old hand descriptions that hold the hand notes, because the hand's "
        "internal note already has other text."
    ),
    "descriptions": "Hand descriptions phase skipped {count} descriptions whose id another description already uses.",
    "hands": "Hand descriptions phase skipped {count} descriptions whose hand is not in the target database.",
    "sources": "Hand descriptions phase skipped {count} descriptions whose source is not in the target database.",
    "notes": "Hand descriptions phase skipped {count} hand notes whose hand is not in the target database.",
}


def legacy_hand_descriptions_plan(legacy_conn: Connection[Any]) -> HandDescriptionsPlan:
    return plan_hand_descriptions(
        fetch_rows(
            legacy_conn,
            "SELECT id, hand_id, source_id, label, description FROM digipal_handdescription ORDER BY id",
        ),
        fetch_rows(legacy_conn, "SELECT id, display_note, internal_note, comments FROM digipal_hand ORDER BY id"),
    )


def target_hand_descriptions_state(conn: Connection[Any]) -> TargetHandDescriptions:
    return TargetHandDescriptions(
        internal_notes={
            int(row["id"]): text_or_blank(row["internal_note"])
            for row in fetch_rows(conn, "SELECT id, internal_note FROM scribes_hand")
        },
        sources={int(row["id"]) for row in fetch_rows(conn, "SELECT id FROM manuscripts_bibliographicsource")},
        descriptions={
            int(row["id"]): TargetHandDescription(int(row["hand_id"]), row["source_id"], text_or_blank(row["content"]))
            for row in fetch_rows(conn, "SELECT id, hand_id, source_id, content FROM scribes_handdescription")
        },
    )


def apply_hand_description_writes(conn: Connection[Any], writes: HandDescriptionWrites) -> dict[str, int]:
    statements = (
        ("DELETE FROM scribes_handdescription WHERE id = %s", [(description_id,) for description_id in writes.removed]),
        (
            "INSERT INTO scribes_handdescription (id, hand_id, source_id, content) VALUES (%s, %s, %s, %s)",
            writes.new_descriptions,
        ),
        (
            "UPDATE scribes_hand SET internal_note = %s WHERE id = %s AND internal_note = ''",
            [(note, hand_id) for hand_id, note in writes.internal_notes.items()],
        ),
    )
    with conn.cursor() as cursor:
        for query, params in statements:
            if params:
                cursor.executemany(query, params)
    reset_sequences(conn, ("scribes_handdescription",))
    return {"scribes_handdescription": len(writes.new_descriptions), "scribes_hand": len(writes.internal_notes)}


def hand_descriptions_plan_warnings(plan: HandDescriptionsPlan) -> list[str]:
    if not plan.unknown_markup:
        return []
    shown = "; ".join(f"{name} ({count})" for name, count in sorted(plan.unknown_markup.items())[:10])
    return [
        f"Hand descriptions phase found {sum(plan.unknown_markup.values())} v2 markup elements without a conversion "
        f"rule; their text is kept and their tags are dropped: {shown}"
    ]


def import_hand_descriptions(ctx: ImportContext) -> dict[str, int]:
    plan = ctx.hand_descriptions_plan or legacy_hand_descriptions_plan(ctx.legacy_conn)
    writes = plan_hand_description_writes(plan, target_hand_descriptions_state(ctx.target_conn))
    counts = apply_hand_description_writes(ctx.target_conn, writes)
    if writes.removed:
        ctx.phase_warnings.append(
            f"Hand descriptions phase removed {len(writes.removed)} old hand descriptions that held the hand notes; "
            "those notes are now in the hand's internal note."
        )
    if writes.unmatched:
        shown = ", ".join(str(description_id) for description_id in writes.unmatched[:20])
        shown += ", ..." if len(writes.unmatched) > 20 else ""
        ctx.phase_warnings.append(
            f"Hand descriptions phase left {len(writes.unmatched)} hand descriptions with no source on hands that have "
            "v2 notes, because they do not match what the old importer wrote; they may still hold the notes, so "
            f"check them by hand: {shown}"
        )
    ctx.phase_warnings.extend(
        HAND_DESCRIPTIONS_SKIPPED_WARNINGS[reason].format(count=count)
        for reason, count in writes.skipped.items()
        if count
    )
    return counts


def import_image_text(ctx: ImportContext) -> dict[str, int]:
    rows = fetch_rows(
        ctx.legacy_conn,
        """
        WITH image_choice AS (
          SELECT DISTINCT ON (item_part_id)
            item_part_id,
            id AS item_image_id
          FROM digipal_image
          WHERE item_part_id IS NOT NULL
          ORDER BY
            item_part_id,
            CASE
              WHEN lower(COALESCE(locus, '')) = 'face' THEN 0
              WHEN lower(COALESCE(locus, '')) LIKE 'face%%' THEN 1
              ELSE 2
            END,
            id
        )
        SELECT
          x.content,
          x.created,
          x.modified,
          t.slug AS type_slug,
          s.slug AS status_slug,
          '' AS language,
          ic.item_image_id
        FROM digipal_text_textcontentxml x
        JOIN digipal_text_textcontent c ON c.id = x.text_content_id
        JOIN digipal_text_textcontenttype t ON t.id = c.type_id
        JOIN digipal_text_textcontentxmlstatus s ON s.id = x.status_id
        JOIN image_choice ic ON ic.item_part_id = c.item_part_id
        WHERE x.content IS NOT NULL AND btrim(x.content) <> ''
        ORDER BY c.item_part_id, t.slug, x.id
        """,
    )
    values = []
    for row in rows:
        type_value = "Translation" if row["type_slug"] == "translation" else "Transcription"
        status_value = {
            "draft": "Draft",
            "review": "Review",
            "live": "Live",
            "reviewed": "Reviewed",
        }.get(row["status_slug"], "Draft")
        values.append(
            {
                "item_image_id": row["item_image_id"],
                "content": row["content"],
                "type": type_value,
                "status": status_value,
                "language": row["language"] or "",
                "created": row["created"],
                "modified": row["modified"],
            }
        )
    return {
        "manuscripts_imagetext": insert_rows(
            ctx.target_conn,
            """
            INSERT INTO manuscripts_imagetext (
              item_image_id, content, type, status, language, created, modified, review_assignee_id
            )
            VALUES (
              %(item_image_id)s, %(content)s, %(type)s, %(status)s, %(language)s, %(created)s, %(modified)s, NULL
            )
            """,
            values,
        )
    }


def import_annotations(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}

    annotation_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          a.id,
          a.image_id AS item_image_id,
          a.geo_json,
          a.display_note,
          a.internal_note,
          a.type,
          a.created,
          a.graph_id,
          g.hand_id,
          i.allograph_id
        FROM digipal_annotation a
        LEFT JOIN digipal_graph g ON g.id = a.graph_id
        LEFT JOIN digipal_idiograph i ON i.id = g.idiograph_id
        ORDER BY a.id
        """,
    )
    annotations = []
    missing_image_links = []
    for row in annotation_rows:
        annotation_type = row["type"] or ("image" if row["graph_id"] is not None else "unknown")
        allograph_id = row["allograph_id"] if annotation_type == "image" else None
        hand_id = row["hand_id"] if annotation_type == "image" else None
        if annotation_type == "image" and (allograph_id is None or hand_id is None):
            missing_image_links.append(row["id"])
        annotations.append(
            {
                "id": row["id"],
                "item_image_id": row["item_image_id"],
                "annotation": json.dumps(parse_annotation(row["geo_json"])),
                "note": text_or_blank(row["display_note"]),
                "internal_note": text_or_blank(row["internal_note"]),
                "allograph_id": allograph_id,
                "hand_id": hand_id,
                "annotation_type": annotation_type,
                "created": row["created"],
            }
        )
    if missing_image_links:
        sample = ", ".join(str(value) for value in missing_image_links[:10])
        raise LegacyMigrationImportError(f"Image annotations are missing hand/allograph links. Sample ids: {sample}")

    rows_imported["annotations_graph"] = insert_rows(
        target_conn,
        """
        INSERT INTO annotations_graph (
          id, item_image_id, annotation, note, internal_note, allograph_id, hand_id, annotation_type, created
        )
        VALUES (
          %(id)s, %(item_image_id)s, %(annotation)s::jsonb, %(note)s, %(internal_note)s, %(allograph_id)s,
          %(hand_id)s, %(annotation_type)s, %(created)s
        )
        """,
        annotations,
    )

    graph_component_rows = fetch_rows(
        legacy_conn,
        """
        SELECT DISTINCT ON (a.id, gc.component_id)
          gc.id,
          a.id AS graph_id,
          gc.component_id
        FROM digipal_graphcomponent gc
        JOIN digipal_annotation a ON a.graph_id = gc.graph_id
        ORDER BY a.id, gc.component_id, gc.id
        """,
    )
    rows_imported["annotations_graphcomponent"] = insert_rows(
        target_conn,
        """
        INSERT INTO annotations_graphcomponent (id, graph_id, component_id)
        VALUES (%(id)s, %(graph_id)s, %(component_id)s)
        """,
        graph_component_rows,
    )

    graph_component_feature_rows = fetch_rows(
        legacy_conn,
        """
        WITH mapped_gc AS (
          SELECT
            gc.id,
            min(gc.id) OVER (PARTITION BY a.id, gc.component_id) AS target_gc_id
          FROM digipal_graphcomponent gc
          JOIN digipal_annotation a ON a.graph_id = gc.graph_id
        )
        SELECT DISTINCT
          mg.target_gc_id AS graphcomponent_id,
          gcf.feature_id
        FROM digipal_graphcomponent_features gcf
        JOIN mapped_gc mg ON mg.id = gcf.graphcomponent_id
        ORDER BY mg.target_gc_id, gcf.feature_id
        """,
    )
    rows_imported["annotations_graphcomponent_features"] = insert_rows(
        target_conn,
        """
        INSERT INTO annotations_graphcomponent_features (graphcomponent_id, feature_id)
        VALUES (%(graphcomponent_id)s, %(feature_id)s)
        """,
        graph_component_feature_rows,
    )

    graph_position_rows = fetch_rows(
        legacy_conn,
        """
        SELECT DISTINCT
          a.id AS graph_id,
          ga.aspect_id AS position_id
        FROM digipal_graph_aspects ga
        JOIN digipal_annotation a ON a.graph_id = ga.graph_id
        ORDER BY a.id, ga.aspect_id
        """,
    )
    rows_imported["annotations_graph_positions"] = insert_rows(
        target_conn,
        """
        INSERT INTO annotations_graph_positions (graph_id, position_id)
        VALUES (%(graph_id)s, %(position_id)s)
        """,
        graph_position_rows,
    )
    return rows_imported


def import_publications(ctx: ImportContext) -> dict[str, int]:
    legacy_conn = ctx.legacy_conn
    target_conn = ctx.target_conn
    rows_imported: dict[str, int] = {}
    image_item_part_by_id, graph_targets, item_part_ids, item_part_image_by_locus = publication_link_rewrite_maps(
        legacy_conn, target_conn
    )
    link_rewrite_stats = PublicationLinkRewriteStats()

    keyword_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          k.id,
          k.title AS name,
          k.slug,
          count(ak.id) AS count
        FROM generic_keyword k
        JOIN generic_assignedkeyword ak ON ak.keyword_id = k.id
        JOIN django_content_type ct ON ct.id = ak.content_type_id
        JOIN blog_blogpost b ON b.id = ak.object_pk
        WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'
        GROUP BY k.id, k.title, k.slug
        ORDER BY k.id
        """,
    )
    rows_imported["publications_tagulous_publication_keywords"] = insert_rows(
        target_conn,
        """
        INSERT INTO publications_tagulous_publication_keywords (id, name, slug, count, protected)
        VALUES (%(id)s, %(name)s, %(slug)s, %(count)s, false)
        """,
        [
            {
                "id": row["id"],
                "name": text_or_blank(row["name"]),
                "slug": text_or_blank(row["slug"]),
                "count": row["count"],
            }
            for row in keyword_rows
        ],
    )

    publication_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          b.id,
          b.user_id AS legacy_author_id,
          b.title,
          b.slug,
          b.content,
          b.description,
          b.allow_comments,
          b.status,
          b.publish_date,
          b.expiry_date,
          b.created,
          b.updated,
          EXISTS (
            SELECT 1 FROM blog_blogpost_categories bc
            JOIN blog_blogcategory c ON c.id = bc.blogcategory_id
            WHERE bc.blogpost_id = b.id AND c.slug = 'blog'
          ) AS is_blog_post,
          EXISTS (
            SELECT 1 FROM blog_blogpost_categories bc
            JOIN blog_blogcategory c ON c.id = bc.blogcategory_id
            WHERE bc.blogpost_id = b.id AND c.slug = 'news'
          ) AS is_news,
          EXISTS (
            SELECT 1 FROM blog_blogpost_categories bc
            JOIN blog_blogcategory c ON c.id = bc.blogcategory_id
            WHERE bc.blogpost_id = b.id AND c.slug = 'feature-of-the-month'
          ) AS is_featured
        FROM blog_blogpost b
        ORDER BY b.id
        """,
    )
    publication_insert_rows = []
    publication_url_rewrites = legacy_publication_url_rewrite_map(publication_rows)
    now = datetime.now(tz=UTC)
    for row in publication_rows:
        content, content_stats = rewrite_legacy_publication_links(
            text_or_blank(row["content"]),
            image_item_part_by_id,
            graph_targets,
            item_part_ids,
            item_part_image_by_locus,
            publication_url_rewrites=publication_url_rewrites,
        )
        preview, preview_stats = rewrite_legacy_publication_links(
            text_or_blank(row["description"]),
            image_item_part_by_id,
            graph_targets,
            item_part_ids,
            item_part_image_by_locus,
            publication_url_rewrites=publication_url_rewrites,
        )
        link_rewrite_stats.merge(content_stats)
        link_rewrite_stats.merge(preview_stats)
        publication_insert_rows.append(
            {
                "id": row["id"],
                "title": truncate(row["title"] or f"Legacy publication {row['id']}", 350),
                "slug": truncate(row["slug"] or f"legacy-publication-{row['id']}", 150),
                "content": content,
                "preview": preview,
                "author_id": ctx.publication_author_assignments[int(row["legacy_author_id"])],
                "status": publication_status(
                    row["status"], row["publish_date"], row["expiry_date"], now=now, publication_id=int(row["id"])
                ),
                "is_blog_post": row["is_blog_post"],
                "is_news": row["is_news"],
                "is_featured": row["is_featured"],
                "allow_comments": bool(row["allow_comments"]),
                "published_at": row["publish_date"],
                "created_at": row["created"] or row["publish_date"],
                "updated_at": row["updated"] or row["publish_date"],
            }
        )

    rows_imported["publications_publication"] = insert_rows(
        target_conn,
        """
        INSERT INTO publications_publication (
          id, title, slug, content, preview, author_id, status, is_blog_post, is_news, is_featured,
          allow_comments, published_at, created_at, updated_at
        )
        VALUES (
          %(id)s, %(title)s, %(slug)s, %(content)s, %(preview)s, %(author_id)s, %(status)s,
          %(is_blog_post)s, %(is_news)s, %(is_featured)s, %(allow_comments)s, %(published_at)s,
          %(created_at)s, %(updated_at)s
        )
        """,
        publication_insert_rows,
    )
    ctx.phase_warnings.extend(publication_link_rewrite_warnings(link_rewrite_stats))

    publication_keyword_rows = fetch_rows(
        legacy_conn,
        """
        SELECT
          ak.id,
          ak.object_pk AS publication_id,
          ak.keyword_id AS tagulous_publication_keywords_id
        FROM generic_assignedkeyword ak
        JOIN django_content_type ct ON ct.id = ak.content_type_id
        JOIN generic_keyword k ON k.id = ak.keyword_id
        JOIN blog_blogpost b ON b.id = ak.object_pk
        WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'
        ORDER BY ak.id
        """,
    )
    rows_imported["publications_publication_keywords"] = insert_rows(
        target_conn,
        """
        INSERT INTO publications_publication_keywords (id, publication_id, tagulous_publication_keywords_id)
        VALUES (%(id)s, %(publication_id)s, %(tagulous_publication_keywords_id)s)
        """,
        publication_keyword_rows,
    )

    carousel_rows = fetch_rows(
        legacy_conn,
        """
        SELECT id, sort_order, image, image_file, title, link
        FROM digipal_carouselitem
        ORDER BY id
        """,
    )
    rows_imported["publications_carouselitem"] = insert_rows(
        target_conn,
        """
        INSERT INTO publications_carouselitem (id, ordering, image, title, url)
        VALUES (%(id)s, %(ordering)s, %(image)s, %(title)s, %(url)s)
        """,
        [
            {
                "id": row["id"],
                "ordering": row["sort_order"] or 0,
                "image": carousel_image_path(row["image_file"], row["image"], carousel_id=int(row["id"])),
                "title": carousel_title(row["title"], carousel_id=int(row["id"])),
                "url": truncate(
                    carousel_url(
                        row["link"],
                        image_item_part_by_id,
                        graph_targets,
                        item_part_ids,
                        item_part_image_by_locus,
                    ),
                    200,
                ),
            }
            for row in carousel_rows
        ],
    )
    return rows_imported


def target_supports_hand_internal_note(conn: Connection[Any]) -> bool:
    return bool(
        scalar(
            conn,
            """
            SELECT EXISTS (
              SELECT 1 FROM information_schema.columns
              WHERE table_schema = 'public' AND table_name = 'scribes_hand' AND column_name = 'internal_note'
            )
            """,
        )
    )


def publication_tag_writes(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> PublicationTagWrites:
    return plan_publication_tag_writes(
        legacy_tags=fetch_rows(
            legacy_conn,
            """
            SELECT ak.object_pk AS publication_id, b.slug AS publication_slug, k.title AS name, k.slug
            FROM generic_assignedkeyword ak
            JOIN django_content_type ct ON ct.id = ak.content_type_id
            JOIN generic_keyword k ON k.id = ak.keyword_id
            JOIN blog_blogpost b ON b.id = ak.object_pk
            WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'
            ORDER BY ak.id
            """,
        ),
        legacy_categories=fetch_rows(
            legacy_conn,
            """
            SELECT bc.blogpost_id AS publication_id, b.slug AS publication_slug, c.slug
            FROM blog_blogpost_categories bc
            JOIN blog_blogcategory c ON c.id = bc.blogcategory_id
            JOIN blog_blogpost b ON b.id = bc.blogpost_id
            """,
        ),
        publication_slugs={
            row["id"]: row["slug"] for row in fetch_rows(target_conn, "SELECT id, slug FROM publications_publication")
        },
        target_tags=fetch_rows(target_conn, "SELECT name, slug FROM publications_tagulous_publication_keywords"),
        target_links=fetch_rows(
            target_conn,
            """
            SELECT pk.id, pk.publication_id, t.slug
            FROM publications_publication_keywords pk
            JOIN publications_tagulous_publication_keywords t ON t.id = pk.tagulous_publication_keywords_id
            ORDER BY pk.id
            """,
        ),
    )


def import_publication_tags(ctx: ImportContext) -> dict[str, int]:
    target_conn = ctx.target_conn
    writes = publication_tag_writes(ctx.legacy_conn, target_conn)
    # A database restored or imported by hand can have sequences behind its ids.
    reset_sequences(target_conn, PUBLICATION_TAG_TABLES)
    with target_conn.cursor() as cursor:
        cursor.execute("DELETE FROM publications_publication_keywords WHERE id = ANY(%s)", (writes.removed_link_ids,))
    rows_imported = {
        "publications_tagulous_publication_keywords": insert_rows(
            target_conn,
            """
            INSERT INTO publications_tagulous_publication_keywords (name, slug, count, protected)
            VALUES (%(name)s, %(slug)s, 0, false)
            """,
            writes.new_tags,
        ),
        "publications_publication_keywords": insert_rows(
            target_conn,
            """
            INSERT INTO publications_publication_keywords (publication_id, tagulous_publication_keywords_id)
            SELECT %(publication_id)s, id FROM publications_tagulous_publication_keywords WHERE slug = %(slug)s
            """,
            writes.new_links,
        ),
    }
    with target_conn.cursor() as cursor:
        # Tagulous keeps the number of uses on the tag and drops a tag nothing uses.
        cursor.execute(
            """
            UPDATE publications_tagulous_publication_keywords t
            SET count = used.count
            FROM (
              SELECT tag.id, count(pk.id) AS count
              FROM publications_tagulous_publication_keywords tag
              LEFT JOIN publications_publication_keywords pk ON pk.tagulous_publication_keywords_id = tag.id
              GROUP BY tag.id
            ) used
            WHERE used.id = t.id AND t.count <> used.count
            """
        )
        cursor.execute(
            """
            DELETE FROM publications_tagulous_publication_keywords
            WHERE slug = ANY(%s) AND count = 0 AND NOT protected
            """,
            (list(writes.removed_slugs),),
        )
    ctx.phase_warnings.extend(writes.warnings())
    return rows_imported


def target_supports_menu_headings(conn: Connection[Any]) -> bool:
    """Whether the target schema has menu headings (backend for archetype-pal/frontend#146)."""
    return bool(
        scalar(
            conn,
            """
            SELECT EXISTS (
              SELECT 1 FROM information_schema.columns
              WHERE table_schema = 'public' AND table_name = 'pages_page' AND column_name = 'menu_heading_id'
            ) AND EXISTS (
              SELECT 1 FROM information_schema.tables
              WHERE table_schema = 'public' AND table_name = 'pages_menuheading'
            )
            """,
        )
    )


def legacy_pages_plan(legacy_conn: Connection[Any], target_conn: Connection[Any], config: PagesConfig) -> PagesPlan:
    target_page_slugs = [row["slug"] for row in fetch_rows(target_conn, "SELECT slug FROM pages_page")]
    target_heading_slugs = [row["slug"] for row in fetch_rows(target_conn, "SELECT slug FROM pages_menuheading")]
    target_next_order = {
        row["slug"]: row["next_order"]
        for row in fetch_rows(
            target_conn,
            """
            SELECT h.slug, MAX(p."order") + 1 AS next_order
            FROM pages_page p
            LEFT JOIN pages_menuheading h ON h.id = p.menu_heading_id
            GROUP BY h.slug
            """,
        )
    }
    return plan_pages(
        fetch_rows(legacy_conn, LEGACY_PAGES_SQL),
        config,
        target_page_slugs=target_page_slugs,
        target_heading_slugs=target_heading_slugs,
        target_next_order=target_next_order,
    )


def default_pages_output_path(manifest_path: Path | None) -> Path | None:
    if manifest_path is None:
        return None
    return manifest_path.with_name(f"{manifest_path.stem}-pages.json")


def write_pages_export(
    path: Path,
    *,
    legacy_database: str,
    target_database: str,
    config: PagesConfig,
    plan: PagesPlan,
) -> dict[str, Any]:
    artifact = {
        "artifact_type": "legacy_pages_plan",
        "generated_at": utc_now_iso(),
        "legacy_database": legacy_database,
        "target_database": target_database,
        "source_table": "pages_page",
        "target_tables": ["pages_menuheading", "pages_page", "common_appsettings"],
        "config": config.to_dict(),
        **plan.to_dict(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(artifact, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    return artifact


def import_pages(ctx: ImportContext) -> dict[str, int]:
    target_conn = ctx.target_conn
    plan = legacy_pages_plan(ctx.legacy_conn, target_conn, ctx.pages_config)
    rows_imported: dict[str, int] = {}

    # Headings are matched by slug: an existing heading (an earlier run, or one
    # an admin created) is reused as is, not retitled.
    existing_heading_slugs = {row["slug"] for row in fetch_rows(target_conn, "SELECT slug FROM pages_menuheading")}
    rows_imported["pages_menuheading"] = insert_rows(
        target_conn,
        """
        INSERT INTO pages_menuheading (slug, title, created_at, updated_at)
        VALUES (%(slug)s, %(title)s, now(), now())
        """,
        [
            {"slug": heading.slug, "title": Jsonb({"en": heading.title})}
            for heading in plan.headings
            if heading.slug not in existing_heading_slugs
        ],
    )
    heading_ids = {
        row["slug"]: row["id"]
        for row in fetch_rows(
            target_conn,
            "SELECT id, slug FROM pages_menuheading WHERE slug = ANY(%s)",
            ([heading.slug for heading in plan.headings],),
        )
    }

    rows_imported["pages_page"] = insert_rows(
        target_conn,
        """
        INSERT INTO pages_page
          (slug, title, content, status, menu_heading_id, "order", include_in_quick_link, created_at, updated_at)
        VALUES
          (%(slug)s, %(title)s, %(content)s, %(status)s, %(menu_heading_id)s, %(order)s,
           %(include_in_quick_link)s, COALESCE(%(created)s, now()), now())
        """,
        [
            {
                "slug": page.slug,
                "title": Jsonb({"en": page.title}),
                "content": Jsonb({"en": page.content}),
                "status": page.status,
                "menu_heading_id": heading_ids[page.heading_slug] if page.heading_slug else None,
                "order": page.order,
                "include_in_quick_link": page.include_in_quick_link,
                "created": page.created,
            }
            for page in plan.pages
        ],
    )

    stored_order = optional_scalar(
        target_conn, "SELECT value FROM common_appsettings WHERE key = %s", (SITE_FEATURES_SECTION_ORDER_KEY,)
    )
    if stored_order is None:
        # Creating the row alone would make the site-features endpoint serve a
        # config with only sectionOrder; leave it to the admin instead.
        ctx.phase_warnings.append(
            f"No {SITE_FEATURES_SECTION_ORDER_KEY} setting in the target; the legacy menu-bar order was not applied. "
            f"Set it in Site Features: {', '.join(plan.nav_order)}."
        )
        rows_imported["common_appsettings"] = 0
    else:
        current = json.loads(stored_order)
        if not isinstance(current, list):
            ctx.phase_warnings.append(
                f"The {SITE_FEATURES_SECTION_ORDER_KEY} setting is not a list; the legacy menu-bar order was not "
                f"applied. Set it in Site Features: {', '.join(plan.nav_order)}."
            )
            return {**rows_imported, "common_appsettings": 0}
        merged = merge_nav_order(current, plan.nav_order)
        rows_imported["common_appsettings"] = 0
        # A re-run leaves the row (and its updated_at) alone.
        if merged != current:
            with target_conn.cursor() as cursor:
                cursor.execute(
                    "UPDATE common_appsettings SET value = %s, updated_at = now() WHERE key = %s",
                    (json.dumps(merged), SITE_FEATURES_SECTION_ORDER_KEY),
                )
            rows_imported["common_appsettings"] = 1
    return rows_imported


def import_target_only(_ctx: ImportContext) -> dict[str, int]:
    return {}


PHASE_IMPORTERS = {
    "core_vocabularies": import_core_vocabularies,
    "copyright_notices": import_copyright_notices,
    "symbols": import_symbols,
    "manuscripts": import_manuscripts,
    "scribes_hands": import_scribes_hands,
    "dates": import_dates,
    "texts": import_texts,
    "hand_descriptions": import_hand_descriptions,
    "image_text": import_image_text,
    "annotations": import_annotations,
    "publications": import_publications,
    "publication_tags": import_publication_tags,
    "pages": import_pages,
    "target_only": import_target_only,
}


def import_report_to_dict(report: ImportReport) -> dict[str, Any]:
    return {
        "status": report.status,
        "dry_run": report.dry_run,
        "legacy_database": report.legacy_database,
        "target_database": report.target_database,
        "backend_contract": report.backend_contract,
        "import_policies": report.import_policies,
        "generated_artifacts": report.generated_artifacts,
        "source_profile": report.source_profile,
        "source_warnings": report.source_warnings,
        "target_row_counts_before": report.target_row_counts_before,
        "target_row_counts_after": report.target_row_counts_after,
        "phases": [
            {
                "key": phase.key,
                "status": phase.status,
                "started_at": phase.started_at,
                "finished_at": phase.finished_at,
                "rows_planned": phase.rows_planned,
                "rows_imported": phase.rows_imported,
                "rows_skipped": phase.rows_skipped,
                "warnings": phase.warnings,
            }
            for phase in report.phases
        ],
        "audit": report.audit,
    }


def render_import_report_json(report: ImportReport) -> str:
    return json.dumps(import_report_to_dict(report), indent=2, sort_keys=True, default=str) + "\n"


def audit_failure_summary(audit_dict: dict[str, Any]) -> str:
    failures: list[str] = []
    for mapping in audit_dict.get("mappings", []):
        if mapping.get("status") != "fail":
            continue
        comparison = mapping.get("id_comparison") or {}
        detail_parts = []
        if comparison.get("unexpected_missing_count"):
            detail_parts.append(f"unexpected missing: {comparison['unexpected_missing_count']}")
        if comparison.get("unexpected_extra_count"):
            detail_parts.append(f"unexpected extra: {comparison['unexpected_extra_count']}")
        detail = f" ({'; '.join(detail_parts)})" if detail_parts else ""
        failures.append(f"{mapping.get('key') or mapping.get('title')}{detail}")
    for check in audit_dict.get("checks", []):
        if check.get("status") == "fail":
            failures.append(f"{check.get('key') or check.get('title')}: {check.get('summary')}")
    if not failures:
        return "No failed mappings/checks were included in the audit report."
    return "; ".join(failures[:8])


def validate_import_options(options: ImportOptions) -> None:
    if options.unsupported_description_policy not in DESCRIPTION_POLICIES:
        formatted = ", ".join(DESCRIPTION_POLICIES)
        raise LegacyMigrationImportError(
            f"Unsupported description policy must be one of: {formatted}. Got: {options.unsupported_description_policy}"
        )
    if options.publication_author_policy not in PUBLICATION_AUTHOR_POLICIES:
        formatted = ", ".join(PUBLICATION_AUTHOR_POLICIES)
        raise LegacyMigrationImportError(
            f"Publication author policy must be one of: {formatted}. Got: {options.publication_author_policy}"
        )
    if options.publication_author_id is not None and options.publication_author_username:
        raise LegacyMigrationImportError(
            "Use either --publication-author-id or --publication-author-username, not both"
        )


def run_import(options: ImportOptions) -> ImportReport:
    validate_import_options(options)
    phases = expand_phases(options.phases)
    legacy_url = options.legacy_url or legacy_url_from_env(base_url=options.target_url)
    target_url = options.target_url or target_url_from_env()

    try:
        legacy_conn = psycopg.connect(legacy_url)
        target_conn = psycopg.connect(target_url)
    except psycopg.Error as exc:
        raise LegacyMigrationImportError(f"Could not connect to legacy/target databases: {exc}") from exc

    configure_read_only_session(legacy_conn)
    target_conn.autocommit = True

    with legacy_conn, target_conn:
        legacy_db = database_name(legacy_conn)
        target_db = database_name(target_conn)
        if legacy_db == target_db:
            raise LegacyMigrationImportError("Legacy and target database URLs point at the same database.")

        try:
            require_tables(
                legacy_conn,
                REQUIRED_LEGACY_TABLES | (LEGACY_PAGES_TABLES if "pages" in phases else set()),
                database_label=f"legacy database {legacy_db}",
            )
            require_tables(target_conn, REQUIRED_TARGET_TABLES, database_label=f"target database {target_db}")
        except LegacyMigrationAuditError as exc:
            raise LegacyMigrationImportError(str(exc)) from exc

        try:
            backend_contract = load_backend_contract(options.backend_root)
        except BackendContractError as exc:
            raise LegacyMigrationImportError(str(exc)) from exc
        try:
            source_mapping = load_source_mapping(options.source_mapping_path)
        except SourceMappingError as exc:
            raise LegacyMigrationImportError(str(exc)) from exc
        source_profile = build_source_profile(legacy_conn, backend_contract, source_mapping)
        source_warnings = source_profile_warnings(source_profile)
        execute_blockers = source_profile_blockers(
            source_profile,
            phases,
            unsupported_description_policy=options.unsupported_description_policy,
        )
        skipped_description_rows: list[dict[str, Any]] = []
        unsupported_description_artifact_path = default_unsupported_description_output_path(options.manifest_path)
        if options.unsupported_description_output_path:
            unsupported_description_artifact_path = options.unsupported_description_output_path
        if "manuscripts" in phases and options.unsupported_description_policy == DESCRIPTION_POLICY_SKIP:
            skipped_description_rows = unsupported_description_rows(legacy_conn)
            if skipped_description_rows and unsupported_description_artifact_path is None and options.execute:
                execute_blockers.append(
                    "Skipping unsupported digipal_description rows in execute mode requires --manifest or "
                    "--unsupported-description-output so the excluded rows are preserved as a quarantine artifact."
                )
        skipped_catalogue_number_rows: list[dict[str, Any]] = []
        unsupported_catalogue_number_artifact_path = default_unsupported_catalogue_number_output_path(
            options.manifest_path
        )
        if "manuscripts" in phases:
            skipped_catalogue_number_rows = unsupported_catalogue_number_rows(legacy_conn)
            if skipped_catalogue_number_rows and unsupported_catalogue_number_artifact_path is None and options.execute:
                execute_blockers.append(
                    "Skipping unsupported digipal_cataloguenumber rows in execute mode requires --manifest so the "
                    "excluded rows are preserved as a quarantine artifact."
                )
        publication_author_policy: PublicationAuthorPolicy | None = None
        publication_author_policy_report: dict[str, Any] = {"mode": "not-applicable"}
        publication_author_assignments: dict[int, int] = {}
        if "publications" in phases:
            publication_author_policy_report = {
                "mode": options.publication_author_policy,
                "target_author_id": options.publication_author_id,
                "target_author_username": options.publication_author_username,
                "status": "unresolved",
            }
            try:
                (
                    publication_author_assignments,
                    publication_author_policy,
                    publication_author_policy_report,
                ) = resolve_publication_author_assignments(
                    legacy_conn,
                    target_conn,
                    options,
                )
            except LegacyMigrationImportError as exc:
                publication_author_policy_report["message"] = str(exc)
                if options.execute:
                    execute_blockers.append(str(exc))
        pages_config = PagesConfig()
        pages_plan: PagesPlan | None = None
        if "pages" in phases:
            try:
                pages_config = load_pages_config(options.pages_config_path)
            except PagesConfigError as exc:
                raise LegacyMigrationImportError(str(exc)) from exc
            if target_supports_menu_headings(target_conn):
                pages_plan = legacy_pages_plan(legacy_conn, target_conn, pages_config)
            else:
                execute_blockers.append(PAGES_SCHEMA_MISSING_MESSAGE)
        if "hand_descriptions" in phases and not target_supports_hand_internal_note(target_conn):
            execute_blockers.append(HAND_INTERNAL_NOTE_MISSING_MESSAGE)
        if options.execute and execute_blockers:
            formatted = "\n- ".join(execute_blockers)
            raise LegacyMigrationImportError(
                "Source/target preflight blocked execute import before any data was written. "
                "Run a dry run and review source_profile in the manifest.\n- "
                f"{formatted}"
            )

        dates_plan = legacy_dates_plan(legacy_conn) if "dates" in phases else None
        texts_plan = legacy_texts_plan(legacy_conn) if "texts" in phases else None
        hand_descriptions_plan = legacy_hand_descriptions_plan(legacy_conn) if "hand_descriptions" in phases else None

        before_counts = target_domain_counts(target_conn)
        if options.execute:
            assert_target_ready(before_counts, phases, allow_non_empty_target=options.allow_non_empty_target)

        context = ImportContext(
            legacy_conn,
            target_conn,
            options,
            backend_contract,
            publication_author_assignments=publication_author_assignments,
            pages_config=pages_config,
            source_mapping=source_mapping,
        )
        context.dates_plan = dates_plan
        context.texts_plan = texts_plan
        context.hand_descriptions_plan = hand_descriptions_plan
        phase_results: list[PhaseResult] = []

        for phase in phases:
            started_at = utc_now_iso()
            planned = phase_plan_counts(
                legacy_conn,
                phase,
                unsupported_description_policy=options.unsupported_description_policy,
                mapping=source_mapping,
            )
            imported: dict[str, int] = {}
            skipped: dict[str, int] = {}
            warnings: list[str] = []
            context.phase_warnings = warnings

            if phase == "target_only":
                warnings.append("No target-only data is imported from the legacy source database by design.")
            if phase == "dates" and dates_plan is not None:
                planned = dates_plan_counts(dates_plan)
                warnings.extend(dates_plan_warnings(dates_plan))
            if phase == "texts" and texts_plan is not None:
                warnings.extend(texts_plan_warnings(texts_plan))
            if phase == "hand_descriptions" and hand_descriptions_plan is not None:
                warnings.extend(hand_descriptions_plan_warnings(hand_descriptions_plan))
            if phase == "pages":
                if pages_plan is None:
                    warnings.append(PAGES_SCHEMA_MISSING_MESSAGE)
                else:
                    skipped["pages_page"] = len(pages_plan.skipped)
                    warnings.extend(pages_plan.warnings())
            # With the core_vocabularies phase in the same dry run, the repositories are not in the target yet.
            if phase == "copyright_notices" and not options.execute and "core_vocabularies" not in phases:
                notice_rows, notice_warnings = copyright_notice_writes(legacy_conn, target_conn)
                planned = {"manuscripts_repository": len(notice_rows)}
                warnings.extend(notice_warnings)
            # With the publications phase in the same dry run, the posts are not in the target yet.
            if phase == "publication_tags" and not options.execute and "publications" not in phases:
                warnings.extend(publication_tag_writes(legacy_conn, target_conn).warnings())
            if phase == "manuscripts":
                if options.unsupported_description_policy == DESCRIPTION_POLICY_SKIP:
                    if skipped_description_rows:
                        skipped["digipal_description"] = len(skipped_description_rows)
                        artifact_message = (
                            f" Quarantine export: {unsupported_description_artifact_path}"
                            if unsupported_description_artifact_path
                            else " No quarantine export path was provided."
                        )
                        warnings.append(
                            "Skipped unsupported digipal_description rows by explicit policy. "
                            "Review source_profile.description_relationships and record this in the manifest."
                            f"{artifact_message}"
                        )
                if skipped_catalogue_number_rows:
                    skipped["digipal_cataloguenumber"] = len(skipped_catalogue_number_rows)
                    artifact_message = (
                        f" Quarantine export: {unsupported_catalogue_number_artifact_path}"
                        if unsupported_catalogue_number_artifact_path
                        else " No quarantine export path was provided."
                    )
                    warnings.append(
                        "Skipped unsupported digipal_cataloguenumber rows because they are not linked to an "
                        "existing historical item. Review source_profile.catalogue_number_relationships and record "
                        f"this in the manifest.{artifact_message}"
                    )

            if options.execute and phase != "target_only":
                try:
                    with target_conn.transaction():
                        imported = PHASE_IMPORTERS[phase](context)
                        reset_sequences(target_conn, PHASE_TARGET_TABLES[phase])
                except Exception as exc:
                    phase_results.append(
                        PhaseResult(
                            key=phase,
                            status="fail",
                            started_at=started_at,
                            finished_at=utc_now_iso(),
                            rows_planned=planned,
                            rows_imported=imported,
                            rows_skipped=skipped,
                            warnings=[str(exc)],
                        )
                    )
                    raise LegacyMigrationImportError(f"Phase {phase} failed: {exc}") from exc

            phase_status = "warn" if warnings else "ok"
            phase_results.append(
                PhaseResult(
                    key=phase,
                    status=phase_status,
                    started_at=started_at,
                    finished_at=utc_now_iso(),
                    rows_planned=planned,
                    rows_imported=imported,
                    rows_skipped=skipped,
                    warnings=warnings,
                )
            )

        after_counts = target_domain_counts(target_conn)
        generated_artifacts: list[dict[str, Any]] = []
        dates_artifact_path = default_dates_output_path(options.manifest_path)
        if dates_plan is not None and dates_artifact_path:
            artifact = write_dates_export(dates_artifact_path, dates_plan)
            generated_artifacts.append(
                {
                    "type": artifact["artifact_type"],
                    "path": str(dates_artifact_path),
                    "row_count": artifact["row_count"],
                    "reason_counts": artifact["reason_counts"],
                }
            )
        if skipped_description_rows and unsupported_description_artifact_path:
            artifact = write_unsupported_description_export(
                unsupported_description_artifact_path,
                legacy_database=legacy_db,
                target_database=target_db,
                rows=skipped_description_rows,
            )
            generated_artifacts.append(
                {
                    "type": artifact["artifact_type"],
                    "path": str(unsupported_description_artifact_path),
                    "row_count": artifact["row_count"],
                    "reason_counts": artifact["reason_counts"],
                }
            )
        pages_artifact_path = default_pages_output_path(options.manifest_path)
        if pages_plan is not None and pages_artifact_path:
            # Written on dry runs too: it is the plan editors review before executing.
            artifact = write_pages_export(
                pages_artifact_path,
                legacy_database=legacy_db,
                target_database=target_db,
                config=pages_config,
                plan=pages_plan,
            )
            generated_artifacts.append(
                {
                    "type": artifact["artifact_type"],
                    "path": str(pages_artifact_path),
                    "row_count": len(pages_plan.pages),
                    "reason_counts": artifact["skipped_reason_counts"],
                }
            )
        if skipped_catalogue_number_rows and unsupported_catalogue_number_artifact_path:
            artifact = write_unsupported_catalogue_number_export(
                unsupported_catalogue_number_artifact_path,
                legacy_database=legacy_db,
                target_database=target_db,
                rows=skipped_catalogue_number_rows,
            )
            generated_artifacts.append(
                {
                    "type": artifact["artifact_type"],
                    "path": str(unsupported_catalogue_number_artifact_path),
                    "row_count": artifact["row_count"],
                    "reason_counts": artifact["reason_counts"],
                }
            )

    audit_dict = None
    if options.execute and not options.skip_post_audit:
        try:
            audit_report = run_audit(
                legacy_url=legacy_url,
                target_url=target_url,
                publication_author_policy=publication_author_policy,
                backend_root=options.backend_root,
                source_mapping=source_mapping,
            )
        except LegacyMigrationAuditError as exc:
            raise LegacyMigrationImportError(f"Post-import audit failed to run: {exc}") from exc
        audit_dict = report_to_dict(audit_report)

    report = ImportReport(
        dry_run=not options.execute,
        legacy_database=legacy_db,
        target_database=target_db,
        phases=phase_results,
        target_row_counts_before=before_counts,
        target_row_counts_after=after_counts,
        backend_contract=backend_contract.to_dict(),
        import_policies={
            "unsupported_description_policy": options.unsupported_description_policy,
            "unsupported_catalogue_number_policy": CATALOGUE_NUMBER_POLICY_SKIP_UNSUPPORTED,
            "publication_author_policy": publication_author_policy_report,
            "source_mapping": source_mapping.report(),
        },
        generated_artifacts=generated_artifacts,
        source_profile=source_profile,
        source_warnings=source_warnings,
        audit=audit_dict,
    )
    if options.manifest_path:
        options.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        options.manifest_path.write_text(render_import_report_json(report), encoding="utf-8")

    if audit_dict and audit_dict["status"] == "fail":
        raise LegacyMigrationImportError(
            "Post-import audit completed with status: fail. "
            f"Failed mappings/checks: {audit_failure_summary(audit_dict)}"
        )
    if audit_dict and audit_dict["status"] == "warn" and not options.allow_warnings:
        raise LegacyMigrationImportError(
            "Post-import audit completed with warnings. Re-run with --allow-warnings after recording them."
        )
    return report

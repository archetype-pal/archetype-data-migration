from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any
from unicodedata import category
from urllib.parse import ParseResult, quote, urlparse, urlunparse

import psycopg
from psycopg import Connection, sql
from psycopg.rows import dict_row

from migration_toolkit.backend_contract import (
    BackendContract,
    BackendContractError,
    load_backend_contract,
)
from migration_toolkit.copyright_notices import copyright_notice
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

DEFAULT_POSTGRES_HOST = "postgres"
DEFAULT_POSTGRES_PORT = "5432"
DEFAULT_POSTGRES_USER = "postgres"
DEFAULT_LEGACY_DATABASE_NAME = "legacy_source"
DEFAULT_TARGET_DATABASE_NAME = "target_current"

TABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
OPERATOR_HELPER_TABLE_RE = re.compile(r"(?:_backup_\d{8}(?:_\d{2,6})?|_map_\d{8}(?:_\d{2,6})?)$")

# This contract is intentionally independent of the importer implementation.
# A post-import audit must catch a mapper regression, not reproduce it.
_AUDIT_CAROUSEL_IMAGE_MAX_LENGTH = 100
_AUDIT_CAROUSEL_TITLE_MAX_LENGTH = 150
_AUDIT_ITEM_IMAGE_EXTENSIONS = frozenset({".jp2", ".tif", ".tiff", ".jpg", ".jpeg", ".png"})
_AUDIT_CAROUSEL_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("media", "uploads", "carousel"),
    ("media", "carousel"),
    ("uploads", "carousel"),
    ("carousel",),
)
_AUDIT_CAROUSEL_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_AUDIT_PUBLICATION_STATUSES: dict[int, str] = {1: "Draft", 2: "Published"}
_AUDIT_CURATED_CAROUSEL_TITLES: dict[int, tuple[str, str]] = {
    5: (
        'About Models of Authority.</a> <span style="font-size: 75%">Detail from '
        '<a href="http://digital.nls.uk/scotlandspages/timeline/1159.html">Kelso Charter</a> '
        "reproduced by permission of His Grace The Duke of Roxburghe</span>",
        "About Models of Authority",
    ),
}
# Built-in defaults; a source mapping file (migration_toolkit.source_mapping) replaces them.
REVIEWED_CHARACTER_TYPES: frozenset[str] = frozenset(BUILTIN_CHARACTER_TYPES)
EXPECTED_SITE_LABEL_KEYS: frozenset[str] = frozenset(
    {
        "historicalItem",
        "catalogueNumber",
        "position",
        "date",
        "appManuscripts",
        "fieldHairType",
        "fieldShelfmark",
        "fieldDateMinWeight",
        "fieldDateMaxWeight",
        "searchCategoryImages",
        "searchCategoryScribes",
        "searchCategoryHands",
        "searchCategoryGraphs",
        "searchCategoryTexts",
        "searchCategoryClauses",
        "searchCategoryPeople",
        "searchCategoryPlaces",
        "siteTitle",
        "siteTagline",
        "footerLine1",
        "footerLine2",
        "footerBottomLine",
        # backend common 0017_sitelabel_home_page_copy
        "homeAboutUrl",
        "homeCardContextDesc",
        "homeCardContextTitle",
        "homeCardHandsDesc",
        "homeCardHandsTitle",
        "homeCardManuscriptsDesc",
        "homeCardManuscriptsTitle",
        "homeContextUrl",
        "homeHeroEyebrow",
        "homeHeroSubtitle",
        "homeHeroTitle",
        "homeHeroTitleEmphasis",
        "homeQuote",
        "homeQuoteLinkLabel",
        "siteDescription",
    }
)
EXPECTED_PUBLIC_SITE_FEATURE_KEYS: frozenset[str] = frozenset(
    {
        "site_features.sections.search",
        "site_features.sections.collection",
        "site_features.sections.lightbox",
        "site_features.sections.news",
        "site_features.sections.blogs",
        "site_features.sections.featureArticles",
        "site_features.sections.about",
        "site_features.sectionOrder",
        # backend common 0015_seed_theme_colors and 0016_seed_branding_and_header_colors
        "site_features.branding.logoUrl",
        "site_features.theme.accentColor",
        "site_features.theme.navBarBackgroundColor",
        "site_features.theme.navBarTextColor",
        "site_features.theme.primaryColor",
        "site_features.theme.primaryForegroundColor",
        "site_features.theme.titleBarBackgroundColor",
        "site_features.theme.titleBarTextColor",
        "site_features.features.manuscriptDescriptions",
        "site_features.searchCategories.manuscripts.enabled",
        "site_features.searchCategories.manuscripts.visibleColumns",
        "site_features.searchCategories.manuscripts.visibleFacets",
        "site_features.searchCategories.images.enabled",
        "site_features.searchCategories.images.visibleColumns",
        "site_features.searchCategories.images.visibleFacets",
        "site_features.searchCategories.scribes.enabled",
        "site_features.searchCategories.scribes.visibleColumns",
        "site_features.searchCategories.scribes.visibleFacets",
        "site_features.searchCategories.hands.enabled",
        "site_features.searchCategories.hands.visibleColumns",
        "site_features.searchCategories.hands.visibleFacets",
        "site_features.searchCategories.graphs.enabled",
        "site_features.searchCategories.graphs.visibleColumns",
        "site_features.searchCategories.graphs.visibleFacets",
        "site_features.searchCategories.texts.enabled",
        "site_features.searchCategories.texts.visibleColumns",
        "site_features.searchCategories.texts.visibleFacets",
        "site_features.searchCategories.clauses.enabled",
        "site_features.searchCategories.clauses.visibleColumns",
        "site_features.searchCategories.clauses.visibleFacets",
        "site_features.searchCategories.people.enabled",
        "site_features.searchCategories.people.visibleColumns",
        "site_features.searchCategories.people.visibleFacets",
        "site_features.searchCategories.places.enabled",
        "site_features.searchCategories.places.visibleColumns",
        "site_features.searchCategories.places.visibleFacets",
    }
)
# Only on sites created before backend#377, which dropped it. Nothing reads it.
RETIRED_PUBLIC_SITE_FEATURE_KEYS: frozenset[str] = frozenset({"site_features.sections.events"})


class LegacyMigrationAuditError(RuntimeError):
    pass


PUBLICATION_AUTHOR_POLICY_LEGACY_ID = "legacy-id"
PUBLICATION_AUTHOR_POLICY_USERNAME = "username"
PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK = "username-fallback"
PUBLICATION_AUTHOR_POLICY_FALLBACK = "fallback"
REVIEWED_REPOSITORY_LABEL_FALLBACKS_BY_ID = dict(BUILTIN_REPOSITORY_LABEL_FALLBACKS_BY_ID)
PUBLICATION_AUTHOR_POLICIES: tuple[str, ...] = (
    PUBLICATION_AUTHOR_POLICY_LEGACY_ID,
    PUBLICATION_AUTHOR_POLICY_USERNAME,
    PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
    PUBLICATION_AUTHOR_POLICY_FALLBACK,
)

SUPPORTED_HISTORICAL_DESCRIPTION_COUNT_SQL = """
SELECT count(*)
FROM digipal_description d
WHERE d.historical_item_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM digipal_historicalitem h WHERE h.id = d.historical_item_id
  )
"""

SUPPORTED_HISTORICAL_DESCRIPTION_IDS_SQL = """
SELECT d.id
FROM digipal_description d
WHERE d.historical_item_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM digipal_historicalitem h WHERE h.id = d.historical_item_id
  )
ORDER BY d.id
"""

SUPPORTED_CATALOGUE_NUMBER_COUNT_SQL = """
SELECT count(*)
FROM digipal_cataloguenumber c
WHERE c.historical_item_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM digipal_historicalitem h WHERE h.id = c.historical_item_id
  )
"""

SUPPORTED_CATALOGUE_NUMBER_IDS_SQL = """
SELECT c.id
FROM digipal_cataloguenumber c
WHERE c.historical_item_id IS NOT NULL
  AND EXISTS (
    SELECT 1 FROM digipal_historicalitem h WHERE h.id = c.historical_item_id
  )
ORDER BY c.id
"""

INSTITUTION_ONLY_PLACES_SQL = """
SELECT
  (SELECT coalesce(max(id), 0) FROM digipal_place) + row_number() OVER (ORDER BY min(institution.id)) AS id,
  (array_agg(institution.name ORDER BY institution.id))[1] AS name,
  lower(coalesce(institution.name, '')) AS name_key
FROM digipal_institution institution
WHERE institution.id IN (
    SELECT scriptorium_id FROM digipal_scribe
    UNION
    SELECT institution_id FROM digipal_itemorigin WHERE place_id IS NULL
  )
  AND NOT EXISTS (
    SELECT 1
    FROM digipal_place existing
    WHERE lower(coalesce(existing.name, '')) = lower(coalesce(institution.name, ''))
  )
GROUP BY lower(coalesce(institution.name, ''))
"""

KEPT_PLACE_COUNT_SQL = f"""
SELECT
  (SELECT count(DISTINCT lower(coalesce(name, ''))) FROM digipal_place)
  + (SELECT count(*) FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places)
"""

KEPT_PLACE_IDS_SQL = f"""
SELECT min(id)
FROM digipal_place
GROUP BY lower(coalesce(name, ''))
UNION ALL
SELECT id FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places
ORDER BY 1
"""

ORIGIN_PLACES_SQL = f"""
SELECT
  origin.id,
  origin.historical_item_id,
  origin.evidence,
  origin.dubitable,
  coalesce(
    (
      SELECT min(kept.id)
      FROM digipal_place linked
      JOIN digipal_place kept ON lower(coalesce(kept.name, '')) = lower(coalesce(linked.name, ''))
      WHERE linked.id = origin.place_id
    ),
    (
      SELECT min(existing.id)
      FROM digipal_institution institution
      JOIN digipal_place existing ON lower(coalesce(existing.name, '')) = lower(coalesce(institution.name, ''))
      WHERE institution.id = origin.institution_id
    ),
    (
      SELECT institution_places.id
      FROM ({INSTITUTION_ONLY_PLACES_SQL}) institution_places
      JOIN digipal_institution institution
        ON lower(coalesce(institution.name, '')) = institution_places.name_key
      WHERE institution.id = origin.institution_id
    )
  ) AS place_id
FROM digipal_itemorigin origin
"""

KEPT_ORIGIN_COUNT_SQL = f"""
SELECT count(*)
FROM (
  SELECT 1
  FROM ({ORIGIN_PLACES_SQL}) origins
  GROUP BY origins.historical_item_id, origins.place_id
) kept_origins
"""

KEPT_ORIGIN_IDS_SQL = f"""
SELECT min(origins.id)
FROM ({ORIGIN_PLACES_SQL}) origins
GROUP BY origins.historical_item_id, origins.place_id
ORDER BY 1
"""


@dataclass(frozen=True)
class PublicationAuthorPolicy:
    mode: str = PUBLICATION_AUTHOR_POLICY_LEGACY_ID
    fallback_author_id: int | None = None
    fallback_author_username: str | None = None


@dataclass(frozen=True)
class EntityMapping:
    key: str
    title: str
    legacy_table: str | None
    target_table: str
    category: str
    strategy: str
    notes: str
    strict_ids: bool = True
    legacy_count_sql: str | None = None
    target_count_sql: str | None = None
    legacy_ids_sql: str | None = None
    target_ids_sql: str | None = None
    compare_counts: bool = True
    allowed_extra_target_ids: frozenset[int] = field(default_factory=frozenset)
    allowed_missing_target_ids: frozenset[int] = field(default_factory=frozenset)
    allow_new_target_ids: bool = False


@dataclass(frozen=True)
class IdComparison:
    legacy_count: int
    target_count: int
    common_count: int
    missing_in_target_count: int
    extra_in_target_count: int
    unexpected_missing_count: int
    unexpected_extra_count: int
    missing_sample: list[int]
    extra_sample: list[int]


@dataclass(frozen=True)
class MappingResult:
    key: str
    title: str
    category: str
    strategy: str
    status: str
    legacy_count: int
    target_count: int
    notes: str
    id_comparison: IdComparison | None


@dataclass(frozen=True)
class CheckResult:
    key: str
    title: str
    status: str
    summary: str
    details: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ValueAuditCoverage:
    entity_key: str
    target_table: str
    audited_fields: tuple[str, ...]
    check_keys: tuple[str, ...]
    coverage_type: str
    notes: str


@dataclass(frozen=True)
class AuditReport:
    legacy_database: str
    target_database: str
    legacy_table_count: int
    target_table_count: int
    mappings: list[MappingResult]
    checks: list[CheckResult]
    backend_contract: dict[str, Any] = field(default_factory=dict)
    value_audit_coverage: dict[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        statuses = [result.status for result in self.mappings] + [check.status for check in self.checks]
        if "fail" in statuses:
            return "fail"
        if "warn" in statuses:
            return "warn"
        return "ok"


ENTITY_MAPPINGS: tuple[EntityMapping, ...] = (
    EntityMapping(
        key="dates",
        title="Dates",
        legacy_table="digipal_date",
        target_table="common_date",
        category="common",
        strategy="id-preserved with target-only date seeds",
        notes=(
            "Legacy sortable dates map to common.Date with the years legacy stored. Target ids 1-16 are newer "
            "target-only date seeds. The dates phase adds dates read from free text after the legacy ids."
        ),
        allowed_extra_target_ids=frozenset(range(1, 17)),
        allow_new_target_ids=True,
    ),
    EntityMapping(
        key="places",
        title="Places",
        legacy_table="digipal_place",
        target_table="common_place",
        category="common",
        strategy="id-preserved names, duplicate names merged ignoring case",
        notes=(
            "Legacy place names map to the shared place list. A place with the same name as an earlier one, ignoring "
            "case, is merged into it; place types, regions, counties and coordinates are not imported. An "
            "institution used as a scriptorium, or by an origin without a place, that has no place of the same name "
            "is added after the legacy place ids."
        ),
        legacy_count_sql=KEPT_PLACE_COUNT_SQL,
        legacy_ids_sql=KEPT_PLACE_IDS_SQL,
    ),
    EntityMapping(
        key="edit_events",
        title="Edit events",
        legacy_table=None,
        target_table="common_editevent",
        category="common",
        strategy="target-only workflow table",
        notes="Current append-only editorial audit log; not imported from the legacy source database.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
    ),
    EntityMapping(
        key="site_labels",
        title="Site labels",
        legacy_table=None,
        target_table="common_sitelabel",
        category="common",
        strategy="target-only current-system seed data",
        notes="Current UI label translations are seeded/edited in the current system; not legacy-mapped.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
        compare_counts=False,
    ),
    EntityMapping(
        key="app_settings",
        title="App settings",
        legacy_table=None,
        target_table="common_appsettings",
        category="common",
        strategy="target-only current-system configuration",
        notes=(
            "Current site-features settings are seeded/edited in the current system; legacy conf_setting is not "
            "imported wholesale."
        ),
        strict_ids=False,
        legacy_count_sql="SELECT 0",
        compare_counts=False,
    ),
    EntityMapping(
        key="item_formats",
        title="Item formats",
        legacy_table="digipal_format",
        target_table="manuscripts_itemformat",
        category="manuscripts",
        strategy="id-preserved",
        notes="Legacy formats map directly to ItemFormat.",
    ),
    EntityMapping(
        key="bibliographic_sources",
        title="Bibliographic sources",
        legacy_table="digipal_source",
        target_table="manuscripts_bibliographicsource",
        category="manuscripts",
        strategy="id-preserved",
        notes="Legacy sources map to BibliographicSource.",
    ),
    EntityMapping(
        key="repositories",
        title="Repositories",
        legacy_table="digipal_repository",
        target_table="manuscripts_repository",
        category="manuscripts",
        strategy="id-preserved transformed fields",
        notes="Place/type labels are denormalised in the target. Blank labels need explicit fallback labels.",
    ),
    EntityMapping(
        key="current_items",
        title="Current items",
        legacy_table="digipal_currentitem",
        target_table="manuscripts_currentitem",
        category="manuscripts",
        strategy="id-preserved transformed fields",
        notes="Shelfmark width is reduced in the target; validate truncation before applying a fresh import.",
    ),
    EntityMapping(
        key="historical_items",
        title="Historical items",
        legacy_table="digipal_historicalitem",
        target_table="manuscripts_historicalitem",
        category="manuscripts",
        strategy="id-preserved transformed lookups",
        notes=(
            "Legacy type/language/hair lookup data is flattened into target fields; the post-import audit "
            "checks HistoricalItem.type values against current backend choices by id. The dates phase fills the "
            "date and dating notes."
        ),
    ),
    EntityMapping(
        key="historical_item_descriptions",
        title="Historical item descriptions",
        legacy_table="digipal_description",
        target_table="manuscripts_historicalitemdescription",
        category="manuscripts",
        strategy="id-preserved supported historical-item descriptions",
        notes=(
            "Only descriptions linked to an existing historical item can become target HistoricalItemDescription "
            "rows. Text-only, unattached, or dangling source descriptions require explicit review."
        ),
        legacy_count_sql=SUPPORTED_HISTORICAL_DESCRIPTION_COUNT_SQL,
        legacy_ids_sql=SUPPORTED_HISTORICAL_DESCRIPTION_IDS_SQL,
    ),
    EntityMapping(
        key="catalogue_numbers",
        title="Catalogue numbers",
        legacy_table="digipal_cataloguenumber",
        target_table="manuscripts_cataloguenumber",
        category="manuscripts",
        strategy="id-preserved supported historical-item catalogue numbers",
        notes=(
            "Only catalogue numbers linked to an existing historical item can become target CatalogueNumber rows. "
            "Unattached or dangling source catalogue numbers require explicit review."
        ),
        legacy_count_sql=SUPPORTED_CATALOGUE_NUMBER_COUNT_SQL,
        legacy_ids_sql=SUPPORTED_CATALOGUE_NUMBER_IDS_SQL,
    ),
    EntityMapping(
        key="origins",
        title="Manuscript origins",
        legacy_table="digipal_itemorigin",
        target_table="manuscripts_historicalitemorigin",
        category="manuscripts",
        strategy="id-preserved, place through the place merge or the institution's name, same item and place merged",
        notes=(
            "Each legacy origin keeps its evidence and dubitable flag. Its place is the legacy place, through the "
            "merged place ids, or the place that has its institution's name. Origins of one historical item that "
            "land on the same place are merged into the lowest id, which joins their distinct evidence and is "
            "dubitable when any of them was. An origin with neither a place nor an institution blocks the import "
            "before any write."
        ),
        legacy_count_sql=KEPT_ORIGIN_COUNT_SQL,
        legacy_ids_sql=KEPT_ORIGIN_IDS_SQL,
    ),
    EntityMapping(
        key="item_parts",
        title="Item parts",
        legacy_table="digipal_itempart",
        target_table="manuscripts_itempart",
        category="manuscripts",
        strategy="id-preserved with placeholder",
        notes="The target has a synthetic -1 placeholder part; historical linkage comes from digipal_itempartitem.",
        allowed_extra_target_ids=frozenset({-1}),
    ),
    EntityMapping(
        key="item_images",
        title="Item images",
        legacy_table="digipal_image",
        target_table="manuscripts_itemimage",
        category="manuscripts",
        strategy="id-preserved transformed fields",
        notes="Legacy iipimage/image fields map into the IIIF-backed image field.",
    ),
    EntityMapping(
        key="image_texts",
        title="Image texts",
        legacy_table=None,
        target_table="manuscripts_imagetext",
        category="manuscripts",
        strategy="content-preserved, ids not preserved",
        notes=(
            "Non-empty legacy TextContentXML rows map to ImageText; empty draft translation/transcription rows "
            "are excluded."
        ),
        strict_ids=False,
        legacy_count_sql=(
            "SELECT count(*) FROM digipal_text_textcontentxml x WHERE x.content IS NOT NULL AND btrim(x.content) <> ''"
        ),
    ),
    EntityMapping(
        key="image_text_status_transitions",
        title="Image text status transitions",
        legacy_table=None,
        target_table="manuscripts_statustransition",
        category="manuscripts",
        strategy="target-only workflow table",
        notes="Current review workflow audit log; not imported from the legacy source database.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
    ),
    EntityMapping(
        key="historical_item_date_assessments",
        title="Historical item date assessments",
        legacy_table=None,
        target_table="manuscripts_historicalitemdateassessment",
        category="manuscripts",
        strategy="target-only derived metadata",
        notes="Current per-item date assessment metadata; created from current target date metadata.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
    ),
    EntityMapping(
        key="historical_item_probable_dates",
        title="Historical item probable dates",
        legacy_table="digipal_historicalitemdate",
        target_table="manuscripts_historicalitemprobabledate",
        category="manuscripts",
        strategy="dates phase: other item evidence dates and linked dates that are not additions",
        notes=(
            "The legacy count is every item evidence row and every linked item date that is not an addition. The "
            "item's own date, repeats, and undated or unreadable labels are left out, so counts differ."
        ),
        strict_ids=False,
        legacy_count_sql=(
            "SELECT (SELECT count(*) FROM digipal_dateevidence WHERE historical_item_id IS NOT NULL) "
            "+ (SELECT count(*) FROM digipal_historicalitemdate WHERE addition IS NOT TRUE)"
        ),
        compare_counts=False,
    ),
    EntityMapping(
        key="texts",
        title="Texts",
        legacy_table="digipal_text",
        target_table="manuscripts_text",
        category="manuscripts",
        strategy="id-preserved",
        notes=(
            "The texts phase copies each legacy text with its id and name. The text date is matched or read from the "
            "legacy free text date. When it is undated or has no readable years, it stays empty and its words go into "
            "the text's dating notes. The id comparison warns, and lists up to 10 ids, when a legacy text the phase "
            "skipped is missing from the target or the target has a text that v2 does not. A text skipped because a "
            "v3 text already holds its id under another name passes and shows only in the phase warning."
        ),
        strict_ids=False,
        legacy_ids_sql="SELECT id FROM digipal_text ORDER BY id",
        target_ids_sql="SELECT id FROM manuscripts_text ORDER BY id",
    ),
    EntityMapping(
        key="text_item_parts",
        title="Texts in item parts",
        legacy_table="digipal_textitempart",
        target_table="manuscripts_textitempart",
        category="manuscripts",
        strategy="id-preserved",
        notes=(
            "The texts phase copies each legacy text link with its id, text, item part, copy date, and locus. The id "
            "comparison warns, and lists up to 10 ids, when a legacy link the phase skipped is missing from the target "
            "or the target has a link that v2 does not. A link skipped because another link already holds its id "
            "passes and shows only in the phase warning."
        ),
        strict_ids=False,
        legacy_ids_sql="SELECT id FROM digipal_textitempart ORDER BY id",
        target_ids_sql="SELECT id FROM manuscripts_textitempart ORDER BY id",
    ),
    EntityMapping(
        key="scribes",
        title="Scribes",
        legacy_table="digipal_scribe",
        target_table="scribes_scribe",
        category="scribes",
        strategy="id-preserved with placeholder",
        notes=(
            "The target has a synthetic -1 scribe for unmapped/unknown data. The dates phase sets the period from "
            "the legacy free text date, or keeps that text in the dating notes."
        ),
        allowed_extra_target_ids=frozenset({-1}),
    ),
    EntityMapping(
        key="scribe_probable_dates",
        title="Scribe probable dates",
        legacy_table=None,
        target_table="scribes_scribeprobabledate",
        category="scribes",
        strategy="target-only backoffice data",
        notes="Legacy scribes have only a free text date, which becomes the period; probable dates are added later.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
    ),
    EntityMapping(
        key="scripts",
        title="Scripts",
        legacy_table="digipal_script",
        target_table="scribes_script",
        category="scribes",
        strategy="id-preserved",
        notes="No script rows are present in the inspected legacy dataset.",
    ),
    EntityMapping(
        key="hands",
        title="Hands",
        legacy_table="digipal_hand",
        target_table="scribes_hand",
        category="scribes",
        strategy="id-preserved transformed fields",
        notes=(
            "Legacy labels collapse into the target name; display notes, internal notes and comments become the "
            "hand's staff only internal note, each with its prefix; the assigned place becomes the hand's place. The "
            "dates phase fills the dating notes from the hand's date evidence."
        ),
    ),
    EntityMapping(
        key="hand_descriptions",
        title="Hand descriptions",
        legacy_table="digipal_handdescription",
        target_table="scribes_handdescription",
        category="scribes",
        strategy="id-preserved transformed content",
        notes=(
            "Legacy hand descriptions keep their ids, hands and sources; v2 markup becomes plain HTML and a legacy "
            "label goes on top of the content. Hand notes never become descriptions. The id comparison warns, and "
            "lists up to 10 ids, when a legacy description the phase skipped is missing from the target or the "
            "target has a description that v2 does not, such as a kept old note row or one that staff added. A "
            "description skipped because another row already holds its id passes and shows only in the phase warning."
        ),
        strict_ids=False,
        legacy_ids_sql="SELECT id FROM digipal_handdescription ORDER BY id",
        target_ids_sql="SELECT id FROM scribes_handdescription ORDER BY id",
    ),
    EntityMapping(
        key="hand_probable_dates",
        title="Hand probable dates",
        legacy_table="digipal_dateevidence",
        target_table="scribes_handprobabledate",
        category="scribes",
        strategy="dates phase: hand evidence dates other than the hand's date",
        notes=(
            "The legacy count is every hand evidence row. Rows with the hand's own date, repeats, and undated or "
            "unreadable labels are left out and only reach the dating notes, so counts differ."
        ),
        strict_ids=False,
        legacy_count_sql="SELECT count(*) FROM digipal_dateevidence WHERE hand_id IS NOT NULL",
        compare_counts=False,
    ),
    EntityMapping(
        key="hand_images",
        title="Hand image links",
        legacy_table="digipal_hand_images",
        target_table="scribes_hand_item_part_images",
        category="scribes",
        strategy="id-preserved",
        notes="Legacy hand/image many-to-many table maps directly.",
    ),
    EntityMapping(
        key="characters",
        title="Characters",
        legacy_table="digipal_character",
        target_table="symbols_structure_character",
        category="symbols",
        strategy="id-preserved transformed type",
        notes=(
            "Legacy ontograph types, and the character form of letters, map to the target type field; the "
            "post-import audit checks every transformed type by id."
        ),
    ),
    EntityMapping(
        key="allographs",
        title="Allographs",
        legacy_table="digipal_allograph",
        target_table="symbols_structure_allograph",
        category="symbols",
        strategy="id-preserved",
        notes="Synthetic allograph placeholders require an explicit source-specific policy.",
    ),
    EntityMapping(
        key="components",
        title="Components",
        legacy_table="digipal_component",
        target_table="symbols_structure_component",
        category="symbols",
        strategy="id-preserved",
        notes="Direct vocabulary mapping.",
    ),
    EntityMapping(
        key="features",
        title="Features",
        legacy_table="digipal_feature",
        target_table="symbols_structure_feature",
        category="symbols",
        strategy="id-preserved",
        notes="Direct vocabulary mapping.",
    ),
    EntityMapping(
        key="component_features",
        title="Component feature links",
        legacy_table="digipal_component_features",
        target_table="symbols_structure_component_features",
        category="symbols",
        strategy="id-preserved",
        notes="Component-level feature vocabulary links are preserved.",
    ),
    EntityMapping(
        key="allograph_components",
        title="Allograph components",
        legacy_table="digipal_allographcomponent",
        target_table="symbols_structure_allographcomponent",
        category="symbols",
        strategy="id-preserved with one omitted duplicate/stale row",
        notes="One legacy row is absent in the inspected target.",
        allowed_missing_target_ids=frozenset({46}),
    ),
    EntityMapping(
        key="allograph_component_features",
        title="Allograph component feature links",
        legacy_table="digipal_allographcomponent_features",
        target_table="symbols_structure_allographcomponentfeature",
        category="symbols",
        strategy="id-preserved with one omitted duplicate/stale row",
        notes="One legacy row is absent in the inspected target.",
        allowed_missing_target_ids=frozenset({127}),
    ),
    EntityMapping(
        key="positions",
        title="Positions",
        legacy_table="digipal_aspect",
        target_table="symbols_structure_position",
        category="symbols",
        strategy="id-preserved rename",
        notes="Legacy aspects become target positions.",
    ),
    EntityMapping(
        key="allograph_positions",
        title="Allograph position links",
        legacy_table="digipal_allograph_aspects",
        target_table="symbols_structure_allographposition",
        category="symbols",
        strategy="ids not preserved",
        notes="Legacy allograph/aspect links are re-keyed in the target.",
        strict_ids=False,
    ),
    EntityMapping(
        key="annotations",
        title="Annotations",
        legacy_table="digipal_annotation",
        target_table="annotations_graph",
        category="annotations",
        strategy="annotation ids preserved with target extras",
        notes=(
            "Legacy annotations become target Graph rows. Image annotations join through digipal_graph; "
            "text/editorial rows remain annotation-like."
        ),
        allowed_extra_target_ids=frozenset({27336, 27337, 27350}),
    ),
    EntityMapping(
        key="graph_components",
        title="Graph components",
        legacy_table="digipal_graphcomponent",
        target_table="annotations_graphcomponent",
        category="annotations",
        strategy="mostly id-preserved, filtered",
        notes="Rows tied to omitted/legacy-only graph material are not fully represented.",
        strict_ids=False,
    ),
    EntityMapping(
        key="graph_component_features",
        title="Graph component feature links",
        legacy_table="digipal_graphcomponent_features",
        target_table="annotations_graphcomponent_features",
        category="annotations",
        strategy="mostly id-preserved, filtered",
        notes="Tracks the graph component filtering.",
        strict_ids=False,
    ),
    EntityMapping(
        key="graph_positions",
        title="Graph position links",
        legacy_table="digipal_graph_aspects",
        target_table="annotations_graph_positions",
        category="annotations",
        strategy="ids not preserved, filtered",
        notes="Legacy graph aspects become target graph positions, are re-keyed, and are filtered with graph rows.",
        strict_ids=False,
    ),
    EntityMapping(
        key="publications",
        title="Publications",
        legacy_table="blog_blogpost",
        target_table="publications_publication",
        category="publications",
        strategy="id-preserved transformed fields",
        notes="Blog posts become publications. Author ids require special handling; see custom checks.",
    ),
    EntityMapping(
        key="publication_keywords",
        title="Publication keyword links",
        legacy_table="generic_assignedkeyword",
        target_table="publications_publication_keywords",
        category="publications",
        strategy="ids not preserved",
        notes="Legacy generic blogpost keyword assignments become tagulous publication keyword links.",
        strict_ids=False,
        legacy_count_sql=(
            "SELECT count(*) "
            "FROM generic_assignedkeyword ak "
            "JOIN django_content_type ct ON ct.id = ak.content_type_id "
            "JOIN generic_keyword k ON k.id = ak.keyword_id "
            "JOIN blog_blogpost b ON b.id = ak.object_pk "
            "WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'"
        ),
    ),
    EntityMapping(
        key="publication_keyword_terms",
        title="Publication keyword terms",
        legacy_table="generic_keyword",
        target_table="publications_tagulous_publication_keywords",
        category="publications",
        strategy="ids not preserved",
        notes="Legacy generic keywords assigned to blog posts become the tagulous publication keyword vocabulary.",
        strict_ids=False,
        legacy_count_sql=(
            "SELECT count(*) FROM ("
            "SELECT DISTINCT k.id "
            "FROM generic_assignedkeyword ak "
            "JOIN django_content_type ct ON ct.id = ak.content_type_id "
            "JOIN generic_keyword k ON k.id = ak.keyword_id "
            "JOIN blog_blogpost b ON b.id = ak.object_pk "
            "WHERE ct.app_label = 'blog' AND ct.model = 'blogpost'"
            ") x"
        ),
    ),
    EntityMapping(
        key="pages",
        title="Pages",
        legacy_table=None,
        target_table="pages_page",
        category="pages",
        strategy="legacy page tree mapped to menu headings and pages; slugs re-keyed",
        notes=(
            "The pages phase maps the Mezzanine page tree onto menu headings and flat pages "
            "(archetype-pal/frontend#146). Counts cannot match: the target keeps its seeded pages, and legacy "
            "fragments, forms, empty pages and links are not pages. Review the per-page dispositions, drafts and "
            "redirects in the *-pages.json import artifact."
        ),
        strict_ids=False,
        compare_counts=False,
        legacy_count_sql=(
            "SELECT count(*) FROM pages_page p JOIN pages_richtextpage r ON r.page_ptr_id = p.id "
            "WHERE p.status = 2 AND btrim(COALESCE(r.content, '')) <> ''"
        ),
    ),
    EntityMapping(
        key="carousel_items",
        title="Carousel items",
        legacy_table="digipal_carouselitem",
        target_table="publications_carouselitem",
        category="publications",
        strategy="id-preserved transformed fields",
        notes=(
            "Legacy sort_order/link/image fields map to target ordering/url/image; every image path must match "
            "the canonical source-to-target mapping by id and carousel URLs use current frontend routes."
        ),
    ),
    EntityMapping(
        key="partners",
        title="Partners",
        legacy_table=None,
        target_table="publications_partner",
        category="publications",
        strategy="intentionally not imported pending product decision",
        notes=(
            "Legacy footer logo HTML is not imported into Partner rows unless product decides the footer logos "
            "should be mapped instead of rebuilt manually."
        ),
        strict_ids=False,
        legacy_count_sql=(
            "SELECT count(*) FROM pages_page p JOIN pages_richtextpage r ON r.page_ptr_id = p.id "
            "WHERE p.slug = 'fragments/footerlogos' AND btrim(COALESCE(r.content, '')) <> ''"
        ),
    ),
    EntityMapping(
        key="events",
        title="Events",
        legacy_table=None,
        target_table="publications_event",
        category="publications",
        strategy="target-only current-system data; current frontend UI unused",
        notes=(
            "Events are not imported from the legacy source database. Keep publications_event as target-only "
            "current-system data while the current frontend has no public or backoffice Events UI."
        ),
        strict_ids=False,
        legacy_count_sql="SELECT 0",
        compare_counts=False,
    ),
    EntityMapping(
        key="worksets",
        title="Worksets",
        legacy_table=None,
        target_table="worksets_workset",
        category="worksets",
        strategy="target-only feature table",
        notes="Current user-saved/citable workset feature; not imported from the legacy source database.",
        strict_ids=False,
        legacy_count_sql="SELECT 0",
    ),
)


VALUE_AUDIT_COVERAGE: tuple[ValueAuditCoverage, ...] = (
    ValueAuditCoverage(
        entity_key="repositories",
        target_table="manuscripts_repository",
        audited_fields=("name", "label", "place", "url", "type", "attribution", "rights_statement"),
        check_keys=("repository_fields", "repository_copyright_notices"),
        coverage_type="row-value",
        notes="Compares repository labels, linked place names, URLs, derived type values, and copyright notices by "
        "preserved id.",
    ),
    ValueAuditCoverage(
        entity_key="current_items",
        target_table="manuscripts_currentitem",
        audited_fields=("repository_id", "shelfmark", "description"),
        check_keys=("current_item_fields",),
        coverage_type="row-value",
        notes="Compares repository linkage, shelfmark truncation, and blank-safe description values by preserved id.",
    ),
    ValueAuditCoverage(
        entity_key="historical_items",
        target_table="manuscripts_historicalitem",
        audited_fields=("type",),
        check_keys=("historical_item_types",),
        coverage_type="row-value",
        notes="Compares legacy historical item type labels to target values using the backend choice contract.",
    ),
    ValueAuditCoverage(
        entity_key="item_images",
        target_table="manuscripts_itemimage",
        audited_fields=("item_part_id", "image", "locus"),
        check_keys=("item_image_fields",),
        coverage_type="row-value",
        notes=(
            "Compares item image placeholder linkage, IIIF image path normalization, and locus values by preserved id."
        ),
    ),
    ValueAuditCoverage(
        entity_key="characters",
        target_table="symbols_structure_character",
        audited_fields=("type",),
        check_keys=("character_types",),
        coverage_type="row-value",
        notes="Compares mapped legacy ontograph types to target character type values by preserved id.",
    ),
    ValueAuditCoverage(
        entity_key="carousel_items",
        target_table="publications_carouselitem",
        audited_fields=("image", "title", "url"),
        check_keys=("carousel_image_paths", "carousel_titles", "carousel_urls"),
        coverage_type="row-value",
        notes="Checks reviewed carousel image/title mappings and current frontend route URLs.",
    ),
    ValueAuditCoverage(
        entity_key="site_labels",
        target_table="common_sitelabel",
        audited_fields=("key",),
        check_keys=("site_label_keys",),
        coverage_type="target-only key set",
        notes="Checks current-system label keys seeded in the target schema.",
    ),
    ValueAuditCoverage(
        entity_key="app_settings",
        target_table="common_appsettings",
        audited_fields=("key",),
        check_keys=("public_site_feature_settings",),
        coverage_type="target-only key set",
        notes="Checks current public site_features.* setting keys seeded in the target schema.",
    ),
    ValueAuditCoverage(
        entity_key="publications",
        target_table="publications_publication",
        audited_fields=("content", "media references", "status"),
        check_keys=("publication_media_paths", "publication_legacy_project_links", "publication_statuses"),
        coverage_type="content invariant",
        notes=(
            "Checks migrated publication HTML for approved media paths and unresolved current-project links, and "
            "each publication status against its legacy blog post status by id."
        ),
    ),
)


def _database_url_with_name(database_url: str, database_name: str) -> str:
    parsed = urlparse(database_url)
    if not parsed.scheme or not parsed.netloc:
        return database_url
    path = f"/{database_name}"
    replaced = ParseResult(
        scheme=parsed.scheme,
        netloc=parsed.netloc,
        path=path,
        params=parsed.params,
        query=parsed.query,
        fragment=parsed.fragment,
    )
    return urlunparse(replaced)


def _fallback_database_url(database_name: str) -> str:
    user = quote(os.environ.get("POSTGRES_USER", DEFAULT_POSTGRES_USER), safe="")
    password = os.environ.get("POSTGRES_PASSWORD")
    auth = user
    if password:
        auth = f"{auth}:{quote(password, safe='')}"

    host = os.environ.get("POSTGRES_HOST", DEFAULT_POSTGRES_HOST)
    port = os.environ.get("POSTGRES_PORT", DEFAULT_POSTGRES_PORT)
    return f"postgresql://{auth}@{host}:{port}/{database_name}"


def legacy_url_from_env(base_url: str | None = None) -> str:
    explicit = os.environ.get("LEGACY_DATABASE_URL")
    if explicit:
        return explicit

    legacy_database_name = os.environ.get("LEGACY_DATABASE_NAME", DEFAULT_LEGACY_DATABASE_NAME)
    base_url = base_url or os.environ.get("TARGET_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if base_url:
        return _database_url_with_name(base_url, legacy_database_name)

    return _fallback_database_url(legacy_database_name)


def target_url_from_env() -> str:
    explicit = os.environ.get("TARGET_DATABASE_URL")
    if explicit:
        return explicit

    # DATABASE_URL is the backend's own working database: a target named apart must win over it.
    target_database_name = os.environ.get("TARGET_DATABASE_NAME")
    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        return _database_url_with_name(database_url, target_database_name) if target_database_name else database_url

    return _fallback_database_url(target_database_name or os.environ.get("POSTGRES_DB") or DEFAULT_TARGET_DATABASE_NAME)


def _validate_table_name(table_name: str) -> None:
    if not TABLE_NAME_RE.fullmatch(table_name):
        raise LegacyMigrationAuditError(f"Unsafe or unsupported table name: {table_name!r}")


def _count_sql(table_name: str) -> sql.Composed:
    _validate_table_name(table_name)
    return sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table_name))


def _ids_sql(table_name: str) -> sql.Composed:
    _validate_table_name(table_name)
    return sql.SQL("SELECT id FROM {} ORDER BY id").format(sql.Identifier(table_name))


def _scalar(conn: Connection[Any], query: str | sql.Composed) -> Any:
    with conn.cursor() as cursor:
        cursor.execute(query)
        row = cursor.fetchone()
    if row is None:
        raise LegacyMigrationAuditError("Expected one row but query returned none")
    return row[0]


def _dict_rows(
    conn: Connection[Any],
    query: str | sql.Composed,
    params: tuple[Any, ...] | dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(query, params)
        return list(cursor.fetchall())


def _id_set(conn: Connection[Any], query: str | sql.Composed) -> set[int]:
    with conn.cursor() as cursor:
        cursor.execute(query)
        return {int(row[0]) for row in cursor.fetchall()}


def compare_id_sets(
    legacy_ids: set[int],
    target_ids: set[int],
    *,
    allowed_extra_target_ids: set[int] | frozenset[int] = frozenset(),
    allowed_missing_target_ids: set[int] | frozenset[int] = frozenset(),
    sample_size: int = 10,
) -> IdComparison:
    missing = legacy_ids - target_ids
    extra = target_ids - legacy_ids
    unexpected_missing = missing - set(allowed_missing_target_ids)
    unexpected_extra = extra - set(allowed_extra_target_ids)
    return IdComparison(
        legacy_count=len(legacy_ids),
        target_count=len(target_ids),
        common_count=len(legacy_ids & target_ids),
        missing_in_target_count=len(missing),
        extra_in_target_count=len(extra),
        unexpected_missing_count=len(unexpected_missing),
        unexpected_extra_count=len(unexpected_extra),
        missing_sample=sorted(missing)[:sample_size],
        extra_sample=sorted(extra)[:sample_size],
    )


def configure_read_only_session(conn: Connection[Any]) -> None:
    conn.autocommit = True
    conn.execute("SET default_transaction_read_only = on")
    conn.autocommit = False


def _mapping_status(
    mapping: EntityMapping,
    comparison: IdComparison | None,
    legacy_count: int,
    target_count: int,
) -> str:
    if comparison:
        if comparison.unexpected_missing_count or comparison.unexpected_extra_count:
            return "fail" if mapping.strict_ids else "warn"
        if comparison.missing_in_target_count or comparison.extra_in_target_count:
            return "warn"
        return "ok"

    if legacy_count == target_count:
        return "ok"
    if not mapping.compare_counts:
        return "ok"
    return "warn"


def build_value_audit_coverage() -> dict[str, Any]:
    covered_entity_keys = {coverage.entity_key for coverage in VALUE_AUDIT_COVERAGE}
    count_or_id_only = [
        {
            "entity_key": mapping.key,
            "target_table": mapping.target_table,
            "strategy": mapping.strategy,
        }
        for mapping in ENTITY_MAPPINGS
        if mapping.key not in covered_entity_keys
    ]
    return {
        "covered": [
            {
                "entity_key": coverage.entity_key,
                "target_table": coverage.target_table,
                "audited_fields": list(coverage.audited_fields),
                "check_keys": list(coverage.check_keys),
                "coverage_type": coverage.coverage_type,
                "notes": coverage.notes,
            }
            for coverage in VALUE_AUDIT_COVERAGE
        ],
        "count_or_id_only": count_or_id_only,
    }


def audit_mapping(legacy_conn: Connection[Any], target_conn: Connection[Any], mapping: EntityMapping) -> MappingResult:
    legacy_count_query = mapping.legacy_count_sql or _count_sql(mapping.legacy_table or "")
    target_count_query = mapping.target_count_sql or _count_sql(mapping.target_table)
    legacy_count = int(_scalar(legacy_conn, legacy_count_query))
    target_count = int(_scalar(target_conn, target_count_query))

    comparison = None
    if mapping.strict_ids or mapping.legacy_ids_sql or mapping.target_ids_sql:
        if mapping.legacy_table is None and mapping.legacy_ids_sql is None:
            raise LegacyMigrationAuditError(f"{mapping.key} asks for id comparison but has no legacy table/sql")
        legacy_ids = _id_set(legacy_conn, mapping.legacy_ids_sql or _ids_sql(mapping.legacy_table or ""))
        target_ids = _id_set(target_conn, mapping.target_ids_sql or _ids_sql(mapping.target_table))
        allowed_extra = set(mapping.allowed_extra_target_ids)
        if mapping.allow_new_target_ids:
            allowed_extra |= {target_id for target_id in target_ids if target_id > max(legacy_ids, default=0)}
        comparison = compare_id_sets(
            legacy_ids,
            target_ids,
            allowed_extra_target_ids=allowed_extra,
            allowed_missing_target_ids=mapping.allowed_missing_target_ids,
        )

    return MappingResult(
        key=mapping.key,
        title=mapping.title,
        category=mapping.category,
        strategy=mapping.strategy,
        status=_mapping_status(mapping, comparison, legacy_count, target_count),
        legacy_count=legacy_count,
        target_count=target_count,
        notes=mapping.notes,
        id_comparison=comparison,
    )


def database_name(conn: Connection[Any]) -> str:
    return str(_scalar(conn, "SELECT current_database()"))


def public_table_count(conn: Connection[Any]) -> int:
    rows = _dict_rows(
        conn,
        (
            "SELECT table_name "
            "FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        ),
    )
    return sum(1 for row in rows if not is_operator_helper_table_name(str(row["table_name"])))


def is_operator_helper_table_name(table_name: str) -> bool:
    return bool(OPERATOR_HELPER_TABLE_RE.search(table_name))


def operator_helper_tables(conn: Connection[Any]) -> list[str]:
    rows = _dict_rows(
        conn,
        (
            "SELECT table_name "
            "FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
            "ORDER BY table_name"
        ),
    )
    return [str(row["table_name"]) for row in rows if is_operator_helper_table_name(str(row["table_name"]))]


def require_tables(conn: Connection[Any], tables: set[str], *, database_label: str) -> None:
    rows = _dict_rows(
        conn,
        (
            "SELECT table_name "
            "FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        ),
    )
    present = {str(row["table_name"]) for row in rows}
    missing = sorted(tables - present)
    if missing:
        raise LegacyMigrationAuditError(f"{database_label} is missing required tables: {', '.join(missing)}")


def legacy_publication_authors(conn: Connection[Any]) -> list[dict[str, Any]]:
    return _dict_rows(
        conn,
        """
        SELECT b.user_id AS id, u.username, count(*) AS post_count
        FROM blog_blogpost b
        JOIN auth_user u ON u.id = b.user_id
        GROUP BY b.user_id, u.username
        ORDER BY b.user_id
        """,
    )


def target_publication_authors(conn: Connection[Any]) -> list[dict[str, Any]]:
    return _dict_rows(
        conn,
        """
        SELECT p.author_id AS id, u.username, count(*) AS post_count
        FROM publications_publication p
        JOIN auth_user u ON u.id = p.author_id
        GROUP BY p.author_id, u.username
        ORDER BY p.author_id
        """,
    )


def target_author_row(conn: Connection[Any], policy: PublicationAuthorPolicy) -> dict[str, Any] | None:
    if policy.fallback_author_id is not None:
        rows = _dict_rows(
            conn,
            "SELECT id, username FROM auth_user WHERE id = %s",
            (policy.fallback_author_id,),
        )
        return rows[0] if rows else None
    if policy.fallback_author_username:
        rows = _dict_rows(
            conn,
            "SELECT id, username FROM auth_user WHERE username = %s",
            (policy.fallback_author_username,),
        )
        return rows[0] if rows else None
    return None


def check_publication_fallback_author_policy(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    policy: PublicationAuthorPolicy,
) -> CheckResult:
    expected_author = target_author_row(target_conn, policy)
    legacy_rows = legacy_publication_authors(legacy_conn)
    target_rows = target_publication_authors(target_conn)
    details = [
        {
            "policy": {
                "mode": policy.mode,
                "fallback_author_id": policy.fallback_author_id,
                "fallback_author_username": policy.fallback_author_username,
            },
            "expected_target_author": expected_author,
            "legacy_authors": legacy_rows,
            "target_authors": target_rows,
        }
    ]

    if not expected_author:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary="Fallback publication author policy is selected, but the target author was not found.",
            details=details,
        )

    unexpected_target_authors = [row for row in target_rows if row["id"] != expected_author["id"]]
    if unexpected_target_authors:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary=(
                "Fallback publication author policy expected every imported publication to use "
                f"{expected_author['username']}, but other target authors are present."
            ),
            details=details,
        )

    legacy_publication_count = sum(int(row["post_count"] or 0) for row in legacy_rows)
    target_publication_count = sum(int(row["post_count"] or 0) for row in target_rows)
    if legacy_publication_count != target_publication_count:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary=(
                "Fallback publication author policy is selected, but source/target publication counts differ: "
                f"{legacy_publication_count} legacy rows and {target_publication_count} target rows."
            ),
            details=details,
        )

    return CheckResult(
        key="publication_author_mapping",
        title="Publication author mapping",
        status="warn",
        summary=(
            "Explicit fallback publication author policy applied: "
            f"{target_publication_count} publications assigned to target user {expected_author['username']}. "
            "Legacy author identities are preserved in this audit detail for operator sign-off."
        ),
        details=details,
    )


def target_users_for_legacy_publication_authors(
    target_conn: Connection[Any],
    legacy_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    usernames = sorted({str(row["username"]) for row in legacy_rows if row.get("username")})
    if not usernames:
        return {}
    rows = _dict_rows(
        target_conn,
        "SELECT id, username FROM auth_user WHERE username = ANY(%s) ORDER BY username",
        (usernames,),
    )
    return {str(row["username"]): row for row in rows}


def check_publication_username_policy(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    policy: PublicationAuthorPolicy,
) -> CheckResult:
    legacy_rows = legacy_publication_authors(legacy_conn)
    target_rows = target_publication_authors(target_conn)
    target_users = target_users_for_legacy_publication_authors(target_conn, legacy_rows)
    fallback_author = (
        target_author_row(target_conn, policy) if policy.mode == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK else None
    )
    expected_counts: dict[str, int] = {}
    missing_legacy_authors: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        legacy_username = str(legacy_row["username"])
        post_count = int(legacy_row["post_count"] or 0)
        if legacy_username in target_users:
            expected_username = legacy_username
        elif fallback_author:
            expected_username = str(fallback_author["username"])
            missing_legacy_authors.append(legacy_row)
        else:
            missing_legacy_authors.append(legacy_row)
            continue
        expected_counts[expected_username] = expected_counts.get(expected_username, 0) + post_count

    target_counts = {str(row["username"]): int(row["post_count"] or 0) for row in target_rows}
    mismatches: list[dict[str, Any]] = []
    for username, expected_count in sorted(expected_counts.items()):
        actual_count = target_counts.get(username, 0)
        if actual_count != expected_count:
            mismatches.append(
                {
                    "username": username,
                    "expected_post_count": expected_count,
                    "target_post_count": actual_count,
                }
            )
    for username, actual_count in sorted(target_counts.items()):
        if username not in expected_counts:
            mismatches.append(
                {
                    "username": username,
                    "expected_post_count": 0,
                    "target_post_count": actual_count,
                }
            )

    details = [
        {
            "policy": {
                "mode": policy.mode,
                "fallback_author_id": policy.fallback_author_id,
                "fallback_author_username": policy.fallback_author_username,
            },
            "fallback_author": fallback_author,
            "legacy_authors": legacy_rows,
            "target_users_by_username": list(target_users.values()),
            "missing_legacy_authors": missing_legacy_authors,
            "expected_target_author_counts": expected_counts,
            "target_authors": target_rows,
            "mismatches": mismatches,
        }
    ]

    if policy.mode == PUBLICATION_AUTHOR_POLICY_USERNAME and missing_legacy_authors:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary=(
                "Publication username policy requires every legacy publication author username to exist in the "
                f"target. Missing target users: {len(missing_legacy_authors)}."
            ),
            details=details,
        )
    if policy.mode == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK and missing_legacy_authors and not fallback_author:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary="Publication username-fallback policy is selected, but the fallback target author was not found.",
            details=details,
        )
    if mismatches:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="fail",
            summary="Publication author counts do not match the selected username mapping policy.",
            details=details,
        )
    if missing_legacy_authors:
        fallback_username = fallback_author["username"] if fallback_author else "<missing>"
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="warn",
            summary=(
                "Publication username-fallback policy applied: "
                f"{len(missing_legacy_authors)} legacy authors were assigned to fallback user {fallback_username}."
            ),
            details=details,
        )
    return CheckResult(
        key="publication_author_mapping",
        title="Publication author mapping",
        status="ok",
        summary="Publication authors map by matching legacy usernames to target usernames.",
        details=details,
    )


def check_publication_author_mapping(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    policy: PublicationAuthorPolicy | None = None,
) -> CheckResult:
    policy = policy or PublicationAuthorPolicy()
    if policy.mode == PUBLICATION_AUTHOR_POLICY_FALLBACK:
        return check_publication_fallback_author_policy(legacy_conn, target_conn, policy)
    if policy.mode in (PUBLICATION_AUTHOR_POLICY_USERNAME, PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK):
        return check_publication_username_policy(legacy_conn, target_conn, policy)
    if policy.mode != PUBLICATION_AUTHOR_POLICY_LEGACY_ID:
        raise LegacyMigrationAuditError(f"Unsupported publication author policy: {policy.mode}")

    legacy_rows = legacy_publication_authors(legacy_conn)
    target_rows = target_publication_authors(target_conn)
    target_by_id = {row["id"]: row for row in target_rows}
    mismatches: list[dict[str, Any]] = []
    for legacy_row in legacy_rows:
        target_row = target_by_id.get(legacy_row["id"])
        if not target_row:
            mismatches.append(
                {
                    "legacy_id": legacy_row["id"],
                    "legacy_username": legacy_row["username"],
                    "target_username": None,
                    "post_count": legacy_row["post_count"],
                }
            )
            continue
        if target_row["username"] != legacy_row["username"]:
            mismatches.append(
                {
                    "legacy_id": legacy_row["id"],
                    "legacy_username": legacy_row["username"],
                    "target_username": target_row["username"],
                    "post_count": legacy_row["post_count"],
                }
            )

    if mismatches:
        return CheckResult(
            key="publication_author_mapping",
            title="Publication author mapping",
            status="warn",
            summary=(
                "Publication author ids are not a safe migration key because target user ids do not match the "
                "legacy ones. Map authors by username/email or choose an explicit fallback author."
            ),
            details=mismatches,
        )

    return CheckResult(
        key="publication_author_mapping",
        title="Publication author mapping",
        status="ok",
        summary="Publication author ids resolve to matching usernames.",
    )


def check_legacy_description_relationships(legacy_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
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
    )
    counts = {key: int(value or 0) for key, value in rows[0].items()}
    unsupported = counts["text_only"] + counts["neither_link"] + counts["dangling_historical_item"]
    supported = counts["historical_only"] + counts["both_links"] - counts["dangling_historical_item"]
    details = [{"supported_historical_descriptions": supported, "unsupported_descriptions": unsupported, **counts}]

    if unsupported:
        return CheckResult(
            key="legacy_description_relationships",
            title="Legacy description relationships",
            status="warn",
            summary=(
                f"{supported} legacy descriptions are supported historical-item descriptions; "
                f"{unsupported} text-only, unattached, or dangling descriptions require review/quarantine."
            ),
            details=details,
        )

    return CheckResult(
        key="legacy_description_relationships",
        title="Legacy description relationships",
        status="ok",
        summary=f"{supported} legacy descriptions are supported historical-item descriptions.",
        details=details,
    )


def check_legacy_catalogue_number_relationships(legacy_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
        legacy_conn,
        """
        SELECT
          count(*) FILTER (WHERE c.historical_item_id IS NOT NULL AND h.id IS NOT NULL) AS supported,
          count(*) FILTER (WHERE c.historical_item_id IS NULL) AS missing_historical_item,
          count(*) FILTER (WHERE c.historical_item_id IS NOT NULL AND h.id IS NULL) AS dangling_historical_item
        FROM digipal_cataloguenumber c
        LEFT JOIN digipal_historicalitem h ON h.id = c.historical_item_id
        """,
    )
    counts = {key: int(value or 0) for key, value in rows[0].items()}
    unsupported = counts["missing_historical_item"] + counts["dangling_historical_item"]
    details = [
        {
            "supported_catalogue_numbers": counts["supported"],
            "unsupported_catalogue_numbers": unsupported,
            **counts,
        }
    ]

    if unsupported:
        return CheckResult(
            key="legacy_catalogue_number_relationships",
            title="Legacy catalogue number relationships",
            status="warn",
            summary=(
                f"{counts['supported']} legacy catalogue numbers are supported historical-item catalogue numbers; "
                f"{unsupported} unattached or dangling catalogue numbers require review/quarantine."
            ),
            details=details,
        )

    return CheckResult(
        key="legacy_catalogue_number_relationships",
        title="Legacy catalogue number relationships",
        status="ok",
        summary=f"{counts['supported']} legacy catalogue numbers are supported historical-item catalogue numbers.",
        details=details,
    )


def check_annotation_shape(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
        legacy_conn,
        """
        SELECT
          count(*) AS annotation_total,
          count(*) FILTER (WHERE graph_id IS NOT NULL) AS image_like_annotations,
          count(*) FILTER (WHERE graph_id IS NULL AND type = 'text') AS text_annotations,
          count(*) FILTER (WHERE graph_id IS NULL AND type = 'editorial') AS editorial_annotations
        FROM digipal_annotation
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT
          count(*) AS graph_total,
          count(*) FILTER (WHERE annotation_type = 'image') AS image_graphs,
          count(*) FILTER (WHERE annotation_type = 'text') AS text_graphs,
          count(*) FILTER (WHERE annotation_type = 'editorial') AS editorial_graphs,
          count(*) FILTER (
            WHERE annotation_type = 'image' AND (allograph_id IS NULL OR hand_id IS NULL)
          ) AS image_graphs_missing_required_fk,
          count(*) FILTER (
            WHERE annotation_type IN ('text', 'editorial') AND (allograph_id IS NOT NULL OR hand_id IS NOT NULL)
          ) AS non_image_graphs_with_legacy_fk
        FROM annotations_graph
        """,
    )
    details = [{**rows[0], **target_rows[0]}]
    if target_rows[0]["image_graphs_missing_required_fk"]:
        return CheckResult(
            key="annotation_shape",
            title="Annotation shape",
            status="fail",
            summary="Some target image annotations are missing allograph or hand links.",
            details=details,
        )
    if target_rows[0]["non_image_graphs_with_legacy_fk"]:
        return CheckResult(
            key="annotation_shape",
            title="Annotation shape",
            status="warn",
            summary=(
                "Target text/editorial annotations retain allograph/hand values. This is valid under the current "
                "database constraint but differs from the model comment that treats those links as optional."
            ),
            details=details,
        )
    return CheckResult(
        key="annotation_shape",
        title="Annotation shape",
        status="ok",
        summary="Target annotation shape matches expected graph/type constraints.",
        details=details,
    )


def check_legacy_text_exclusions(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    details = _dict_rows(
        legacy_conn,
        """
        SELECT
          s.slug AS status,
          t.slug AS type,
          count(*) AS rows,
          count(*) FILTER (WHERE x.content IS NULL OR btrim(x.content) = '') AS empty_rows
        FROM digipal_text_textcontentxml x
        JOIN digipal_text_textcontentxmlstatus s ON s.id = x.status_id
        JOIN digipal_text_textcontent c ON c.id = x.text_content_id
        JOIN digipal_text_textcontenttype t ON t.id = c.type_id
        GROUP BY s.slug, t.slug
        ORDER BY t.slug, s.slug
        """,
    )
    legacy_non_empty = int(
        _scalar(
            legacy_conn,
            "SELECT count(*) FROM digipal_text_textcontentxml WHERE content IS NOT NULL AND btrim(content) <> ''",
        )
    )
    target_count = int(_scalar(target_conn, _count_sql("manuscripts_imagetext")))
    status = "ok" if legacy_non_empty == target_count else "warn"
    return CheckResult(
        key="legacy_text_exclusions",
        title="Legacy text exclusions",
        status=status,
        summary=f"Non-empty legacy text XML rows: {legacy_non_empty}; target ImageText rows: {target_count}.",
        details=details,
    )


def _audit_truncate(value: Any, max_length: int, default: str = "") -> str:
    text = default if value is None else str(value)
    return text[:max_length]


def _audited_repository_row(
    legacy_row: dict[str, Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> dict[str, Any]:
    repository_id = int(legacy_row["id"])
    label_source = (
        mapping.repository_label_fallbacks.get(repository_id) or legacy_row.get("short_name") or legacy_row.get("name")
    )
    label = _audit_truncate(
        label_source,
        30,
        default=f"repo-{repository_id}",
    )
    place = _audit_truncate(legacy_row.get("place") or "", 150)
    return {
        "name": _audit_truncate(legacy_row.get("name") or label, 100),
        "label": label,
        "place": place,
        "url": legacy_row.get("url") or None,
        "type": "library" if place and place.lower() != "unknown" else None,
    }


def check_repository_fields(
    legacy_conn: Connection[Any], target_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> CheckResult:
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT r.id, r.name, r.short_name, r.url, kept.name AS place
        FROM digipal_repository r
        LEFT JOIN digipal_place kept ON kept.id = (
          SELECT min(candidate.id)
          FROM digipal_place linked
          JOIN digipal_place candidate ON lower(coalesce(candidate.name, '')) = lower(coalesce(linked.name, ''))
          WHERE linked.id = r.place_id
        )
        ORDER BY r.id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT r.id, r.name, r.label, coalesce(p.name, '') AS place, r.url, r.type
        FROM manuscripts_repository r
        LEFT JOIN common_place p ON p.id = r.place_id
        ORDER BY r.id
        """,
    )
    target_by_id = {int(row["id"]): row for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        expected = _audited_repository_row(legacy_row, mapping)
        target_row = target_by_id.get(row_id)
        if target_row is None:
            problems.append({"id": row_id, "reason": "missing_target_row", "expected": expected, "actual": None})
            continue

        actual = {
            "name": target_row.get("name"),
            "label": target_row.get("label"),
            "place": target_row.get("place"),
            "url": target_row.get("url"),
            "type": target_row.get("type"),
        }
        for field_name, expected_value in expected.items():
            actual_value = actual[field_name]
            if actual_value != expected_value:
                problems.append(
                    {
                        "id": row_id,
                        "field": field_name,
                        "reason": "target_field_mismatch",
                        "expected": expected_value,
                        "actual": actual_value,
                    }
                )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        target_row = target_by_id[row_id]
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": {
                    "name": target_row.get("name"),
                    "label": target_row.get("label"),
                    "place": target_row.get("place"),
                    "url": target_row.get("url"),
                    "type": target_row.get("type"),
                },
            }
        )

    if problems:
        reason_counts = {
            reason: sum(1 for problem in problems if problem["reason"] == reason)
            for reason in sorted({problem["reason"] for problem in problems})
        }
        reason_summary = "; ".join(f"{reason}={count}" for reason, count in reason_counts.items())
        return CheckResult(
            key="repository_fields",
            title="Repository fields",
            status="fail",
            summary=(
                f"{len(problems)} repository field issue(s) found ({reason_summary}). Target name, label, place, "
                "url, and type must match the reviewed source projection."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="repository_fields",
        title="Repository fields",
        status="ok",
        summary=f"All {len(legacy_rows)} repository row(s) match the reviewed source projection.",
    )


def check_repository_copyright_notices(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    """A difference is a warning, not a failure: staff may edit notices, and older imports did not bring them."""
    legacy = {
        int(row["id"]): copyright_notice(row["copyright_notice"])
        for row in _dict_rows(legacy_conn, "SELECT id, copyright_notice FROM digipal_repository ORDER BY id")
    }
    problems = []
    for row in _dict_rows(
        target_conn, "SELECT id, attribution, rights_statement FROM manuscripts_repository ORDER BY id"
    ):
        expected = legacy.get(int(row["id"]))
        actual = (row["attribution"], row["rights_statement"])
        if expected is None or not expected.attribution or actual == expected[:2]:
            continue
        problems.append(
            {
                "id": int(row["id"]),
                "reason": "changed_notice" if any(actual) else "missing_notice",
                "expected": expected[:2],
                "actual": actual,
            }
        )
    if problems:
        missing = sum(problem["reason"] == "missing_notice" for problem in problems)
        return CheckResult(
            key="repository_copyright_notices",
            title="Repository copyright notices",
            status="warn",
            summary=(
                f"{len(problems)} repository notice(s) differ from the legacy ones. Missing: {missing} "
                f"(--phase copyright_notices fills these in); changed: {len(problems) - missing}."
            ),
            details=problems,
        )
    notices = sum(bool(notice.attribution) for notice in legacy.values())
    return CheckResult(
        key="repository_copyright_notices",
        title="Repository copyright notices",
        status="ok",
        summary=f"All {notices} legacy repository notice(s) match.",
    )


def _audited_item_image_path(iipimage: str | None, image: str | None) -> str:
    for value in (iipimage, image):
        path = _audited_normalised_item_image_path(value)
        if path:
            return _audit_truncate(path, 200)
    return ""


def _audited_normalised_item_image_path(value: Any) -> str:
    path = "" if value is None else str(value).strip()
    if path.startswith("jp2/"):
        path = path[4:]
    if not _audited_media_relative_image_path(path):
        return ""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".tiff":
        return f"{path[:-5]}.jp2"
    if suffix == ".tif":
        return f"{path[:-4]}.jp2"
    return path


def _audited_media_relative_image_path(path: str) -> bool:
    if not path or "\\" in path:
        return False
    parsed = urlparse(path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return False
    posix_path = PurePosixPath(path)
    return (
        not posix_path.is_absolute()
        and all(part not in {"", ".", ".."} for part in posix_path.parts)
        and posix_path.suffix.lower() in _AUDIT_ITEM_IMAGE_EXTENSIONS
    )


def _audited_current_item_row(legacy_row: dict[str, Any]) -> dict[str, Any]:
    return {
        "repository_id": int(legacy_row["repository_id"]) if legacy_row["repository_id"] is not None else None,
        "shelfmark": _audit_truncate(legacy_row.get("shelfmark"), 60),
        "description": "" if legacy_row.get("description") is None else str(legacy_row["description"]),
    }


def check_current_item_fields(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT id, repository_id, shelfmark, description
        FROM digipal_currentitem
        ORDER BY id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, repository_id, shelfmark, description
        FROM manuscripts_currentitem
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        expected = _audited_current_item_row(legacy_row)
        target_row = target_by_id.get(row_id)
        if target_row is None:
            problems.append({"id": row_id, "reason": "missing_target_row", "expected": expected, "actual": None})
            continue

        actual = {
            "repository_id": int(target_row["repository_id"]) if target_row["repository_id"] is not None else None,
            "shelfmark": target_row.get("shelfmark"),
            "description": target_row.get("description"),
        }
        for field_name, expected_value in expected.items():
            actual_value = actual[field_name]
            if actual_value != expected_value:
                problems.append(
                    {
                        "id": row_id,
                        "field": field_name,
                        "reason": "target_field_mismatch",
                        "expected": expected_value,
                        "actual": actual_value,
                    }
                )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        target_row = target_by_id[row_id]
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": {
                    "repository_id": target_row.get("repository_id"),
                    "shelfmark": target_row.get("shelfmark"),
                    "description": target_row.get("description"),
                },
            }
        )

    if problems:
        reason_counts = {
            reason: sum(1 for problem in problems if problem["reason"] == reason)
            for reason in sorted({problem["reason"] for problem in problems})
        }
        reason_summary = "; ".join(f"{reason}={count}" for reason, count in reason_counts.items())
        return CheckResult(
            key="current_item_fields",
            title="Current item fields",
            status="fail",
            summary=(
                f"{len(problems)} current item field issue(s) found ({reason_summary}). Target repository_id, "
                "shelfmark, and description must match the reviewed source projection."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="current_item_fields",
        title="Current item fields",
        status="ok",
        summary=f"All {len(legacy_rows)} current item row(s) match the reviewed source projection.",
    )


def _audited_item_image_row(
    legacy_row: dict[str, Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> dict[str, Any]:
    iipimage, image = legacy_row.get("iipimage"), legacy_row.get("image")
    override = mapping.item_image_path_overrides.get(int(legacy_row["id"])) if "id" in legacy_row else None
    if override is not None:
        iipimage, image = override.iipimage, None
    return {
        "item_part_id": int(legacy_row["item_part_id"]) if legacy_row["item_part_id"] is not None else -1,
        "image": _audited_item_image_path(iipimage, image),
        "locus": _audit_truncate(legacy_row.get("locus") or "", 72),
    }


def check_item_image_fields(
    legacy_conn: Connection[Any], target_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> CheckResult:
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT id, item_part_id, iipimage, image, locus
        FROM digipal_image
        ORDER BY id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, item_part_id, image, locus
        FROM manuscripts_itemimage
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        expected = _audited_item_image_row(legacy_row, mapping)
        target_row = target_by_id.get(row_id)
        if target_row is None:
            problems.append({"id": row_id, "reason": "missing_target_row", "expected": expected, "actual": None})
            continue

        actual = {
            "item_part_id": int(target_row["item_part_id"]) if target_row["item_part_id"] is not None else None,
            "image": target_row.get("image"),
            "locus": target_row.get("locus"),
        }
        for field_name, expected_value in expected.items():
            actual_value = actual[field_name]
            if actual_value != expected_value:
                problems.append(
                    {
                        "id": row_id,
                        "field": field_name,
                        "reason": "target_field_mismatch",
                        "expected": expected_value,
                        "actual": actual_value,
                    }
                )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        target_row = target_by_id[row_id]
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": {
                    "item_part_id": target_row.get("item_part_id"),
                    "image": target_row.get("image"),
                    "locus": target_row.get("locus"),
                },
            }
        )

    if problems:
        reason_counts = {
            reason: sum(1 for problem in problems if problem["reason"] == reason)
            for reason in sorted({problem["reason"] for problem in problems})
        }
        reason_summary = "; ".join(f"{reason}={count}" for reason, count in reason_counts.items())
        return CheckResult(
            key="item_image_fields",
            title="Item image fields",
            status="fail",
            summary=(
                f"{len(problems)} item image field issue(s) found ({reason_summary}). Target item_part_id, image, "
                "and locus must match the reviewed source projection."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="item_image_fields",
        title="Item image fields",
        status="ok",
        summary=f"All {len(legacy_rows)} item image row(s) match the reviewed source projection.",
    )


def check_item_part_historical_items(
    legacy_conn: Connection[Any], target_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> CheckResult:
    part_ids = [int(row["id"]) for row in _dict_rows(legacy_conn, "SELECT id FROM digipal_itempart ORDER BY id")]
    resolved = resolve_item_part_links(part_ids, _dict_rows(legacy_conn, ITEM_PART_LINKS_SQL), mapping.item_part_links)
    target = {
        int(row["id"]): row["historical_item_id"]
        for row in _dict_rows(target_conn, "SELECT id, historical_item_id FROM manuscripts_itempart")
    }
    placeholder_id = mapping.item_part_links.placeholder_id
    problems = []
    for part_id in part_ids:
        link = resolved["chosen"][part_id]
        expected = link["historical_item_id"] if link else placeholder_id
        if part_id in target and target[part_id] != expected:
            problems.append({"id": part_id, "expected": expected, "actual": target[part_id]})
    if problems:
        return CheckResult(
            key="item_part_historical_items",
            title="Item part historical items",
            status="fail",
            summary=(f"{len(problems)} item part(s) link a different historical item than the source mapping chooses."),
            details=problems[:20],
        )
    return CheckResult(
        key="item_part_historical_items",
        title="Item part historical items",
        status="ok",
        summary=f"All {len(part_ids)} item part(s) link the historical item the source mapping chooses.",
    )


def _audited_historical_item_type(
    legacy_type: str | None,
    *,
    historical_item_id: int,
    allowed_values: frozenset[str],
) -> str:
    value = "" if legacy_type is None else str(legacy_type).strip().lower()
    if value not in allowed_values:
        raise ValueError(f"Unsupported legacy historical item type for id {historical_item_id}: {legacy_type!r}")
    return value


def check_historical_item_types(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    backend_contract: BackendContract | None = None,
) -> CheckResult:
    contract = backend_contract or load_backend_contract()
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT h.id, t.name AS legacy_type
        FROM digipal_historicalitem h
        LEFT JOIN digipal_historicalitemtype t ON t.id = h.historical_item_type_id
        ORDER BY h.id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, type
        FROM manuscripts_historicalitem
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row.get("type") for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        try:
            expected = _audited_historical_item_type(
                legacy_row.get("legacy_type"),
                historical_item_id=row_id,
                allowed_values=contract.historical_item_type_values,
            )
        except ValueError as exc:
            problems.append(
                {
                    "id": row_id,
                    "reason": "invalid_source_type",
                    "legacy_type": legacy_row.get("legacy_type"),
                    "error": str(exc),
                    "actual": target_by_id.get(row_id),
                }
            )
            continue

        if row_id not in target_by_id:
            problems.append(
                {
                    "id": row_id,
                    "reason": "missing_target_row",
                    "legacy_type": legacy_row.get("legacy_type"),
                    "expected": expected,
                    "actual": None,
                }
            )
            continue

        actual = target_by_id[row_id]
        if actual != expected:
            problems.append(
                {
                    "id": row_id,
                    "reason": "target_type_mismatch",
                    "legacy_type": legacy_row.get("legacy_type"),
                    "expected": expected,
                    "actual": actual,
                }
            )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        actual = target_by_id[row_id]
        if actual not in contract.historical_item_type_values:
            problems.append(
                {
                    "id": row_id,
                    "reason": "unexpected_target_row",
                    "expected": None,
                    "actual": actual,
                }
            )

    if problems:
        reason_counts = {
            reason: sum(1 for problem in problems if problem["reason"] == reason)
            for reason in sorted({problem["reason"] for problem in problems})
        }
        reason_summary = "; ".join(f"{reason}={count}" for reason, count in reason_counts.items())
        return CheckResult(
            key="historical_item_types",
            title="Historical item types",
            status="fail",
            summary=(
                f"{len(problems)} historical item type issue(s) found ({reason_summary}). Target values must use "
                f"current HistoricalItem.type choices from {contract.source}: "
                f"{', '.join(sorted(contract.historical_item_type_values))}."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="historical_item_types",
        title="Historical item types",
        status="ok",
        summary=(
            f"All {len(legacy_rows)} historical item type value(s) use current HistoricalItem.type choices from "
            f"{contract.source}."
        ),
    )


def _audited_character_type(
    ontograph_type_name: str | None,
    form_name: str | None,
    *,
    character_id: int,
    mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> str | None:
    value = mapping.character_type(ontograph_type_name, form_name)
    if value is None:
        raise ValueError(f"Unsupported legacy ontograph type for character id {character_id}: {ontograph_type_name!r}")
    return value or None


def check_character_types(
    legacy_conn: Connection[Any], target_conn: Connection[Any], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> CheckResult:
    legacy_rows = _dict_rows(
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
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, type
        FROM symbols_structure_character
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row.get("type") for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        try:
            expected = _audited_character_type(
                legacy_row.get("ontograph_type_name"),
                legacy_row.get("form_name"),
                character_id=row_id,
                mapping=mapping,
            )
        except ValueError as exc:
            problems.append(
                {
                    "id": row_id,
                    "reason": "invalid_source_type",
                    "name": legacy_row.get("name"),
                    "ontograph_type_name": legacy_row.get("ontograph_type_name"),
                    "form_name": legacy_row.get("form_name"),
                    "error": str(exc),
                }
            )
            continue

        if row_id not in target_by_id:
            problems.append(
                {
                    "id": row_id,
                    "reason": "missing_target_row",
                    "expected": expected,
                    "actual": None,
                }
            )
            continue

        actual = target_by_id[row_id]
        if actual != expected:
            problems.append(
                {
                    "id": row_id,
                    "reason": "target_type_mismatch",
                    "name": legacy_row.get("name"),
                    "ontograph_type_name": legacy_row.get("ontograph_type_name"),
                    "form_name": legacy_row.get("form_name"),
                    "expected": expected,
                    "actual": actual,
                }
            )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": target_by_id[row_id],
            }
        )

    if problems:
        return CheckResult(
            key="character_types",
            title="Character types",
            status="fail",
            summary=(
                f"{len(problems)} character type issue(s) found. Target values must match the mapped "
                "legacy ontograph type and character form by preserved character id."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="character_types",
        title="Character types",
        status="ok",
        summary=f"All {len(legacy_rows)} character type value(s) match the mapped legacy ontograph types.",
    )


def check_site_label_keys(target_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
        target_conn,
        """
        SELECT key
        FROM common_sitelabel
        ORDER BY key
        """,
    )
    actual_keys = {str(row["key"]) for row in rows}
    missing = sorted(EXPECTED_SITE_LABEL_KEYS - actual_keys)
    unexpected = sorted(actual_keys - EXPECTED_SITE_LABEL_KEYS)

    if missing or unexpected:
        return CheckResult(
            key="site_label_keys",
            title="Site label keys",
            status="fail",
            summary=(
                "SiteLabel target-only seed keys do not match the current backend contract. "
                f"Missing: {len(missing)}; unexpected: {len(unexpected)}."
            ),
            details=[{"missing": missing, "unexpected": unexpected}],
        )

    return CheckResult(
        key="site_label_keys",
        title="Site label keys",
        status="ok",
        summary=f"All {len(EXPECTED_SITE_LABEL_KEYS)} current SiteLabel key(s) are present.",
    )


def check_public_site_feature_settings(target_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
        target_conn,
        """
        SELECT key, is_active, is_public
        FROM common_appsettings
        WHERE key LIKE 'site_features.%'
        ORDER BY key
        """,
    )
    actual_keys = {str(row["key"]) for row in rows}
    missing = sorted(EXPECTED_PUBLIC_SITE_FEATURE_KEYS - actual_keys)
    unexpected = sorted(actual_keys - EXPECTED_PUBLIC_SITE_FEATURE_KEYS - RETIRED_PUBLIC_SITE_FEATURE_KEYS)
    inactive_or_private = sorted(
        str(row["key"])
        for row in rows
        if row["key"] in EXPECTED_PUBLIC_SITE_FEATURE_KEYS and (not row["is_active"] or not row["is_public"])
    )

    if missing or unexpected or inactive_or_private:
        return CheckResult(
            key="public_site_feature_settings",
            title="Public site feature settings",
            status="fail",
            summary=(
                "Public site_features.* AppSettings rows do not match the current backend contract. "
                f"Missing: {len(missing)}; unexpected: {len(unexpected)}; inactive/private: {len(inactive_or_private)}."
            ),
            details=[
                {
                    "missing": missing,
                    "unexpected": unexpected,
                    "inactive_or_private": inactive_or_private,
                }
            ],
        )

    return CheckResult(
        key="public_site_feature_settings",
        title="Public site feature settings",
        status="ok",
        summary=f"All {len(EXPECTED_PUBLIC_SITE_FEATURE_KEYS)} public site_features.* setting key(s) are present.",
    )


def _audited_carousel_image_path(
    image_file: str | None,
    image: str | None,
    *,
    carousel_id: int,
) -> str:
    candidates: list[str] = []
    for value in (image_file, image):
        if value is None:
            continue
        raw = str(value)
        if not raw.strip():
            continue
        candidates.append(raw.strip(" "))

    context = f" for carousel id {carousel_id}"
    if not candidates:
        raise ValueError(f"Carousel image path is empty{context}")

    expected_paths: list[str] = []
    for raw in candidates:
        if raw.startswith("//") or "\\" in raw or "://" in raw or "?" in raw or "#" in raw:
            raise ValueError(f"Carousel image path is not a safe relative path{context}: {raw!r}")
        if any(category(character) == "Cc" for character in raw):
            raise ValueError(f"Carousel image path contains a control character{context}: {raw!r}")

        path = raw[1:] if raw.startswith("/") else raw
        parts = path.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError(f"Carousel image path contains an unsafe segment{context}: {raw!r}")

        folded_parts = tuple(part.casefold() for part in parts)
        suffix: list[str] | None = None
        for prefix in _AUDIT_CAROUSEL_PREFIXES:
            if folded_parts[: len(prefix)] == prefix:
                suffix = parts[len(prefix) :]
                break
        if not suffix:
            raise ValueError(f"Unsupported carousel image path{context}: {raw!r}")

        expected = "/".join(("carousel", *suffix))
        if len(expected) > _AUDIT_CAROUSEL_IMAGE_MAX_LENGTH:
            raise ValueError(
                f"Canonical carousel image path{context} exceeds "
                f"{_AUDIT_CAROUSEL_IMAGE_MAX_LENGTH} characters: {expected!r}"
            )
        expected_paths.append(expected)

    if len(set(expected_paths)) != 1:
        raise ValueError(f"Conflicting carousel image paths{context}: image_file={image_file!r}, image={image!r}")
    return expected_paths[0]


def check_carousel_image_paths(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT id, image_file, image
        FROM digipal_carouselitem
        ORDER BY id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, image
        FROM publications_carouselitem
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row.get("image") for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        try:
            expected = _audited_carousel_image_path(
                legacy_row.get("image_file"),
                legacy_row.get("image"),
                carousel_id=row_id,
            )
        except ValueError as exc:
            problems.append(
                {
                    "id": row_id,
                    "reason": "invalid_source_path",
                    "source_image_file": legacy_row.get("image_file"),
                    "source_image": legacy_row.get("image"),
                    "error": str(exc),
                }
            )
            continue

        if row_id not in target_by_id:
            problems.append(
                {
                    "id": row_id,
                    "reason": "missing_target_row",
                    "expected": expected,
                    "actual": None,
                }
            )
            continue

        actual = target_by_id[row_id]
        if actual != expected or not str(actual).startswith("carousel/"):
            problems.append(
                {
                    "id": row_id,
                    "reason": "target_path_mismatch",
                    "source_image_file": legacy_row.get("image_file"),
                    "source_image": legacy_row.get("image"),
                    "expected": expected,
                    "actual": actual,
                }
            )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": target_by_id[row_id],
            }
        )

    if problems:
        return CheckResult(
            key="carousel_image_paths",
            title="Carousel image paths",
            status="fail",
            summary=(
                f"{len(problems)} carousel image path issue(s) found. "
                "Target values must match the canonical source mapping and use carousel/... paths."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="carousel_image_paths",
        title="Carousel image paths",
        status="ok",
        summary=f"All {len(legacy_rows)} carousel image path(s) match the canonical source-to-target mapping.",
    )


def _audited_carousel_title(title: str | None, *, carousel_id: int) -> str:
    context = f" for carousel id {carousel_id}"
    raw = "" if title is None else str(title)
    cleaned = raw.strip(" ")
    if not cleaned:
        raise ValueError(f"Carousel title is empty{context}")
    if any(category(character) == "Cc" for character in raw):
        raise ValueError(f"Carousel title contains a control character{context}: {raw!r}")

    curated = _AUDIT_CURATED_CAROUSEL_TITLES.get(carousel_id)
    if curated and cleaned == curated[0]:
        return curated[1]

    if _AUDIT_CAROUSEL_HTML_TAG_RE.search(cleaned):
        raise ValueError(f"Carousel title contains HTML that has no reviewed target mapping{context}: {raw!r}")
    if len(cleaned) > _AUDIT_CAROUSEL_TITLE_MAX_LENGTH:
        raise ValueError(
            f"Carousel title{context} exceeds {_AUDIT_CAROUSEL_TITLE_MAX_LENGTH} characters and must not be "
            f"truncated: {raw!r}"
        )
    return cleaned


def check_carousel_titles(legacy_conn: Connection[Any], target_conn: Connection[Any]) -> CheckResult:
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT id, title
        FROM digipal_carouselitem
        ORDER BY id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, title
        FROM publications_carouselitem
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row.get("title") for row in target_rows}
    legacy_ids: set[int] = set()
    problems: list[dict[str, Any]] = []

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        legacy_ids.add(row_id)
        try:
            expected = _audited_carousel_title(legacy_row.get("title"), carousel_id=row_id)
        except ValueError as exc:
            problems.append(
                {
                    "id": row_id,
                    "reason": "invalid_source_title",
                    "source_title": legacy_row.get("title"),
                    "error": str(exc),
                }
            )
            continue

        if row_id not in target_by_id:
            problems.append(
                {
                    "id": row_id,
                    "reason": "missing_target_row",
                    "expected": expected,
                    "actual": None,
                }
            )
            continue

        actual = target_by_id[row_id]
        if actual != expected:
            problems.append(
                {
                    "id": row_id,
                    "reason": "target_title_mismatch",
                    "source_title": legacy_row.get("title"),
                    "expected": expected,
                    "actual": actual,
                }
            )

    for row_id in sorted(set(target_by_id) - legacy_ids):
        problems.append(
            {
                "id": row_id,
                "reason": "unexpected_target_row",
                "expected": None,
                "actual": target_by_id[row_id],
            }
        )

    if problems:
        return CheckResult(
            key="carousel_titles",
            title="Carousel titles",
            status="fail",
            summary=(
                f"{len(problems)} carousel title issue(s) found. "
                "Target values must match reviewed display titles and must not be raw-truncated HTML."
            ),
            details=problems[:20],
        )

    return CheckResult(
        key="carousel_titles",
        title="Carousel titles",
        status="ok",
        summary=f"All {len(legacy_rows)} carousel title(s) match the reviewed source-to-target mapping.",
    )


def check_carousel_urls(target_conn: Connection[Any]) -> CheckResult:
    bad_rows = _dict_rows(
        target_conn,
        """
        SELECT id, title, url
        FROM publications_carouselitem
        WHERE btrim(COALESCE(url, '')) <> ''
          AND (
            url ~* '(^https?://[^/]+)?/digipal/'
            OR url ~* '(^https?://[^/]+)?/search/facets'
            OR url ~* '(^|[?&])view=list(&|$)'
            OR url IN ('/about', '/about/')
          )
        ORDER BY id
        LIMIT 20
        """,
    )

    if bad_rows:
        return CheckResult(
            key="carousel_urls",
            title="Carousel URLs",
            status="fail",
            summary=(
                f"{len(bad_rows)} sampled carousel URL(s) still use a legacy route, /about/ placeholder, "
                "or legacy view=list value."
            ),
            details=bad_rows,
        )

    return CheckResult(
        key="carousel_urls",
        title="Carousel URLs",
        status="ok",
        summary="Carousel URLs use current frontend routes.",
    )


def _audited_publication_status(
    status: Any, publish_date: datetime | None, expiry_date: datetime | None, *, publication_id: int, now: datetime
) -> str:
    try:
        expected = _AUDIT_PUBLICATION_STATUSES[int(status)]
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"Unsupported legacy blog post status for blog post id {publication_id}: {status!r}") from None
    if expected != "Published":
        return expected
    if publish_date is not None and _audit_utc(publish_date) > now:
        return "Draft"
    if expiry_date is not None and _audit_utc(expiry_date) < now:
        return "Draft"
    return expected


def _audit_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def check_publication_statuses(
    legacy_conn: Connection[Any], target_conn: Connection[Any], now: datetime | None = None
) -> CheckResult:
    now = now or datetime.now(tz=UTC)
    legacy_rows = _dict_rows(
        legacy_conn,
        """
        SELECT id, status, publish_date, expiry_date
        FROM blog_blogpost
        ORDER BY id
        """,
    )
    target_rows = _dict_rows(
        target_conn,
        """
        SELECT id, status
        FROM publications_publication
        ORDER BY id
        """,
    )
    target_by_id = {int(row["id"]): row.get("status") for row in target_rows}
    problems: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    for legacy_row in legacy_rows:
        row_id = int(legacy_row["id"])
        try:
            expected = _audited_publication_status(
                legacy_row.get("status"),
                legacy_row.get("publish_date"),
                legacy_row.get("expiry_date"),
                publication_id=row_id,
                now=now,
            )
        except ValueError as exc:
            problems.append(
                {
                    "id": row_id,
                    "reason": "unsupported_source_status",
                    "source_status": legacy_row.get("status"),
                    "actual": target_by_id.get(row_id),
                    "error": str(exc),
                }
            )
            continue

        counts[expected] = counts.get(expected, 0) + 1
        if row_id not in target_by_id:
            problems.append({"id": row_id, "reason": "missing_target_row", "expected": expected, "actual": None})
            continue

        actual = target_by_id[row_id]
        if actual != expected:
            problems.append(
                {
                    "id": row_id,
                    "reason": "target_status_mismatch",
                    "source_status": legacy_row.get("status"),
                    "publish_date": legacy_row.get("publish_date"),
                    "expiry_date": legacy_row.get("expiry_date"),
                    "expected": expected,
                    "actual": actual,
                }
            )

    if problems:
        return CheckResult(
            key="publication_statuses",
            title="Publication statuses",
            status="fail",
            summary=(
                f"{len(problems)} legacy blog post(s) have a target publication status that differs from the "
                "expected one: 1 is Draft, 2 is Published unless outside its publish or expiry window, any other "
                "status is unsupported. A legacy draft may be public."
            ),
            details=problems,
        )

    return CheckResult(
        key="publication_statuses",
        title="Publication statuses",
        status="ok",
        summary=(
            f"All {len(legacy_rows)} publication status(es) match their legacy blog post by id: "
            f"{counts.get('Draft', 0)} Draft, {counts.get('Published', 0)} Published."
        ),
    )


def check_publication_media_paths(target_conn: Connection[Any]) -> CheckResult:
    bad_rows = _dict_rows(
        target_conn,
        """
        WITH bodies AS (
            SELECT id, slug, 'content' AS field, content AS body
            FROM publications_publication
            UNION ALL
            SELECT id, slug, 'preview' AS field, preview AS body
            FROM publications_publication
        )
        SELECT id, slug, field, match[1] AS legacy_prefix
        FROM bodies
        CROSS JOIN LATERAL regexp_matches(
            body,
            '(https?://(www\\.)?modelsofauthority\\.ac\\.uk/media/uploads/)',
            'gi'
        ) AS match
        WHERE body IS NOT NULL
        ORDER BY id, field, legacy_prefix
        LIMIT 20
        """,
    )

    if bad_rows:
        return CheckResult(
            key="publication_media_paths",
            title="Publication media paths",
            status="fail",
            summary=(
                f"{len(bad_rows)} sampled publication media URL(s) still use old absolute current-project media hosts. "
                "Normalize them to same-origin /media/uploads/... paths."
            ),
            details=bad_rows,
        )

    return CheckResult(
        key="publication_media_paths",
        title="Publication media paths",
        status="ok",
        summary="Current-project publication media URLs use same-origin /media/uploads/ paths.",
    )


def check_publication_legacy_project_links(target_conn: Connection[Any]) -> CheckResult:
    rows = _dict_rows(
        target_conn,
        """
        WITH bodies AS (
            SELECT id, slug, 'content' AS field, content AS body
            FROM publications_publication
            UNION ALL
            SELECT id, slug, 'preview' AS field, preview AS body
            FROM publications_publication
        )
        SELECT id, slug, field, match[2] AS legacy_url
        FROM bodies
        CROSS JOIN LATERAL regexp_matches(
            body,
            $$(^|[^A-Za-z0-9_/.-])((https?://(www\\.)?modelsofauthority\\.ac\\.uk(/[^"'<>[:space:])]+)?)|(https://mofa-stg\\.dighum\\.kcl\\.ac\\.uk(/[^"'<>[:space:])]+)?)|(/(digipal|blog|events)/[^"'<>[:space:])]+)|(/about/project-team/?))$$,
            'gi'
        ) AS match
        WHERE body IS NOT NULL
        ORDER BY id, field, legacy_url
        LIMIT 50
        """,
    )

    if rows:
        return CheckResult(
            key="publication_legacy_project_links",
            title="Publication legacy project links",
            status="warn",
            summary=(
                f"{len(rows)} sampled old internal publication URL(s) remain. "
                "Each must be explicitly mapped to a current route or accepted as a legacy route."
            ),
            details=rows,
        )

    return CheckResult(
        key="publication_legacy_project_links",
        title="Publication legacy project links",
        status="ok",
        summary="Publication HTML has no remaining old internal URLs requiring migration policy.",
    )


def check_operator_helper_tables_absent(target_conn: Connection[Any]) -> CheckResult:
    helper_tables = operator_helper_tables(target_conn)
    if helper_tables:
        return CheckResult(
            key="operator_helper_tables",
            title="Operator helper tables",
            status="fail",
            summary=(
                f"{len(helper_tables)} operator-created helper table(s) are present in the target database. "
                "Drop them or exclude them before creating a final deployment dump."
            ),
            details=[{"table_name": table_name} for table_name in helper_tables],
        )

    return CheckResult(
        key="operator_helper_tables",
        title="Operator helper tables",
        status="ok",
        summary="No operator-created helper tables are present in the target database.",
    )


def entity_mappings_for_source(
    mappings: tuple[EntityMapping, ...] | list[EntityMapping], source_mapping: SourceMapping
) -> list[EntityMapping]:
    """Allow the reviewed synthetic rows a source mapping adds (e.g. the placeholder historical item)."""

    placeholder_id = source_mapping.item_part_links.placeholder_id
    if placeholder_id is None:
        return list(mappings)
    return [
        replace(mapping, allowed_extra_target_ids=mapping.allowed_extra_target_ids | {placeholder_id})
        if mapping.key == "historical_items"
        else mapping
        for mapping in mappings
    ]


def run_audit(
    legacy_url: str | None = None,
    target_url: str | None = None,
    publication_author_policy: PublicationAuthorPolicy | None = None,
    backend_root: Path | str | None = None,
    source_mapping: SourceMapping | None = None,
) -> AuditReport:
    legacy_url = legacy_url or legacy_url_from_env()
    target_url = target_url or target_url_from_env()
    try:
        backend_contract = load_backend_contract(backend_root)
    except BackendContractError as exc:
        raise LegacyMigrationAuditError(str(exc)) from exc
    if source_mapping is None:
        try:
            source_mapping = load_source_mapping()
        except SourceMappingError as exc:
            raise LegacyMigrationAuditError(str(exc)) from exc

    try:
        legacy_conn = psycopg.connect(legacy_url)
        target_conn = psycopg.connect(target_url)
    except psycopg.Error as exc:
        raise LegacyMigrationAuditError(f"Could not connect to legacy/target databases: {exc}") from exc

    configure_read_only_session(legacy_conn)
    configure_read_only_session(target_conn)

    with legacy_conn, target_conn:
        legacy_db = database_name(legacy_conn)
        target_db = database_name(target_conn)
        if legacy_db == target_db:
            raise LegacyMigrationAuditError("Legacy and target database URLs point at the same database.")

        require_tables(
            legacy_conn,
            {
                "blog_blogpost",
                "digipal_annotation",
                "digipal_carouselitem",
                "digipal_character",
                "digipal_characterform",
                "digipal_currentitem",
                "digipal_date",
                "digipal_graph",
                "digipal_historicalitem",
                "digipal_historicalitemtype",
                "digipal_ontograph",
                "digipal_ontographtype",
                "pages_page",
                "pages_richtextpage",
            },
            database_label=f"legacy database {legacy_db}",
        )
        require_tables(
            target_conn,
            {
                "annotations_graph",
                "common_appsettings",
                "common_date",
                "common_sitelabel",
                "manuscripts_currentitem",
                "manuscripts_historicalitem",
                "publications_carouselitem",
                "pages_page",
                "publications_event",
                "publications_partner",
                "publications_publication",
                "symbols_structure_character",
            },
            database_label=f"target database {target_db}",
        )

        mappings = [
            audit_mapping(legacy_conn, target_conn, mapping)
            for mapping in entity_mappings_for_source(ENTITY_MAPPINGS, source_mapping)
        ]
        checks = [
            check_legacy_description_relationships(legacy_conn),
            check_legacy_catalogue_number_relationships(legacy_conn),
            check_publication_author_mapping(legacy_conn, target_conn, publication_author_policy),
            check_annotation_shape(legacy_conn, target_conn),
            check_legacy_text_exclusions(legacy_conn, target_conn),
            check_repository_fields(legacy_conn, target_conn, source_mapping),
            check_repository_copyright_notices(legacy_conn, target_conn),
            check_current_item_fields(legacy_conn, target_conn),
            check_item_image_fields(legacy_conn, target_conn, source_mapping),
            check_item_part_historical_items(legacy_conn, target_conn, source_mapping),
            check_historical_item_types(legacy_conn, target_conn, backend_contract),
            check_character_types(legacy_conn, target_conn, source_mapping),
            check_site_label_keys(target_conn),
            check_public_site_feature_settings(target_conn),
            check_carousel_image_paths(legacy_conn, target_conn),
            check_carousel_titles(legacy_conn, target_conn),
            check_carousel_urls(target_conn),
            check_publication_statuses(legacy_conn, target_conn),
            check_publication_media_paths(target_conn),
            check_publication_legacy_project_links(target_conn),
            check_operator_helper_tables_absent(target_conn),
        ]

        return AuditReport(
            legacy_database=legacy_db,
            target_database=target_db,
            legacy_table_count=public_table_count(legacy_conn),
            target_table_count=public_table_count(target_conn),
            mappings=mappings,
            checks=checks,
            backend_contract=backend_contract.to_dict(),
            value_audit_coverage=build_value_audit_coverage(),
        )


def report_to_dict(report: AuditReport) -> dict[str, Any]:
    def id_comparison_to_dict(comparison: IdComparison | None) -> dict[str, Any] | None:
        if comparison is None:
            return None
        return {
            "legacy_count": comparison.legacy_count,
            "target_count": comparison.target_count,
            "common_count": comparison.common_count,
            "missing_in_target_count": comparison.missing_in_target_count,
            "extra_in_target_count": comparison.extra_in_target_count,
            "unexpected_missing_count": comparison.unexpected_missing_count,
            "unexpected_extra_count": comparison.unexpected_extra_count,
            "missing_sample": comparison.missing_sample,
            "extra_sample": comparison.extra_sample,
        }

    return {
        "status": report.status,
        "legacy_database": report.legacy_database,
        "target_database": report.target_database,
        "backend_contract": report.backend_contract,
        "value_audit_coverage": report.value_audit_coverage,
        "legacy_table_count": report.legacy_table_count,
        "target_table_count": report.target_table_count,
        "mappings": [
            {
                "key": result.key,
                "title": result.title,
                "category": result.category,
                "strategy": result.strategy,
                "status": result.status,
                "legacy_count": result.legacy_count,
                "target_count": result.target_count,
                "notes": result.notes,
                "id_comparison": id_comparison_to_dict(result.id_comparison),
            }
            for result in report.mappings
        ],
        "checks": [
            {
                "key": check.key,
                "title": check.title,
                "status": check.status,
                "summary": check.summary,
                "details": check.details,
            }
            for check in report.checks
        ],
    }


def render_json(report: AuditReport) -> str:
    return json.dumps(report_to_dict(report), indent=2, sort_keys=True, default=str)


def render_markdown(report: AuditReport) -> str:
    lines = [
        "# Legacy Migration Audit",
        "",
        f"Status: `{report.status}`",
        "",
        "| Database | Application public tables |",
        "| --- | ---: |",
        f"| `{report.legacy_database}` | {report.legacy_table_count} |",
        f"| `{report.target_database}` | {report.target_table_count} |",
        "",
        "## Backend Contract",
        "",
        f"- Source: `{report.backend_contract.get('source', 'unknown')}`",
        f"- Historical item type values: `{', '.join(report.backend_contract.get('historical_item_type_values', []))}`",
        "",
    ]
    if report.value_audit_coverage:
        lines.extend(
            [
                "## Value Audit Coverage",
                "",
                "| Entity | Target table | Audited fields | Checks | Coverage type |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for coverage in report.value_audit_coverage.get("covered", []):
            lines.append(
                f"| `{coverage['entity_key']}` | `{coverage['target_table']}` | "
                f"`{', '.join(coverage['audited_fields'])}` | `{', '.join(coverage['check_keys'])}` | "
                f"{coverage['coverage_type']} |"
            )
        count_or_id_only = report.value_audit_coverage.get("count_or_id_only", [])
        if count_or_id_only:
            count_only_keys = ", ".join(f"`{item['entity_key']}`" for item in count_or_id_only)
            lines.extend(
                [
                    "",
                    f"Mappings not listed above are still primarily count/ID audits: {count_only_keys}.",
                    "",
                ]
            )
        else:
            lines.append("")
    lines.extend(
        [
            "## Entity Mappings",
            "",
            "| Status | Entity | Legacy rows | Target rows | Strategy |",
            "| --- | --- | ---: | ---: | --- |",
        ]
    )
    for result in report.mappings:
        lines.append(
            f"| `{result.status}` | {result.title} | {result.legacy_count} | "
            f"{result.target_count} | {result.strategy} |"
        )

    lines.extend(["", "## Checks", "", "| Status | Check | Summary |", "| --- | --- | --- |"])
    for check in report.checks:
        lines.append(f"| `{check.status}` | {check.title} | {check.summary} |")

    warnings = [result for result in report.mappings if result.status != "ok"]
    if warnings:
        lines.extend(["", "## Mapping Details", ""])
        for result in warnings:
            lines.extend(
                [
                    f"### {result.title}",
                    "",
                    f"- Status: `{result.status}`",
                    f"- Strategy: {result.strategy}",
                    f"- Notes: {result.notes}",
                ]
            )
            if result.id_comparison:
                comparison = result.id_comparison
                lines.extend(
                    [
                        f"- Missing in target: {comparison.missing_in_target_count}; sample: "
                        f"`{comparison.missing_sample}`",
                        f"- Extra in target: {comparison.extra_in_target_count}; sample: `{comparison.extra_sample}`",
                    ]
                )
            lines.append("")

    detailed_checks = [check for check in report.checks if check.status != "ok" and check.details]
    if detailed_checks:
        lines.extend(["", "## Check Details", ""])
        for check in detailed_checks:
            lines.extend([f"### {check.title}", "", f"{check.summary}", ""])
            lines.append("```json")
            lines.append(json.dumps(check.details, indent=2, sort_keys=True, default=str))
            lines.append("```")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"

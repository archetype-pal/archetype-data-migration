from datetime import UTC, datetime
import json

import pytest

from commands.migrate_legacy_data import main as migrate_main
from migration_toolkit.backend_contract import BackendContract
from migration_toolkit.dates import DateWrites, FreeDate, LegacyDate, plan_dates
from migration_toolkit.importer import (
    DESCRIPTION_POLICY_SKIP,
    PHASE_ORDER,
    PHASE_TARGET_TABLES,
    PUBLICATION_AUTHOR_POLICY_USERNAME,
    PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
    REQUIRED_LEGACY_TABLES,
    REQUIRED_TARGET_TABLES,
    SOURCE_COUNT_SQL,
    TARGET_DOMAIN_TABLES,
    CarouselImagePathError,
    CarouselTitleError,
    CharacterTypeError,
    HistoricalItemTypeError,
    ImportContext,
    ImportOptions,
    ImportReport,
    LegacyMigrationImportError,
    PhaseResult,
    PublicationGraphLinkTarget,
    PublicationStatusError,
    apply_date_writes,
    apply_text_writes,
    audit_failure_summary,
    carousel_image_path,
    carousel_image_path_profile,
    carousel_title,
    carousel_title_profile,
    carousel_url,
    character_type,
    character_type_profile,
    default_dates_output_path,
    default_unsupported_catalogue_number_output_path,
    default_unsupported_description_output_path,
    expand_phases,
    historical_item_type,
    historical_item_type_profile,
    import_core_vocabularies,
    import_dates,
    import_image_text,
    import_manuscripts,
    import_pages,
    import_publications,
    import_report_to_dict,
    import_scribes_hands,
    import_texts,
    legacy_image_path,
    legacy_publication_url_rewrite_map,
    origin_place_profile,
    parse_annotation,
    parse_date_weights,
    place_list_profile,
    publication_link_rewrite_warnings,
    publication_status,
    publication_status_profile,
    repository_label,
    repository_type,
    resolve_publication_author_assignments,
    restricted_image_profile,
    rewrite_legacy_publication_links,
    source_profile_blockers,
    source_profile_warnings,
    texts_plan_warnings,
    unsupported_catalogue_number_count,
    unsupported_catalogue_number_export_to_dict,
    unsupported_description_count,
    unsupported_description_export_to_dict,
    validate_import_options,
    write_dates_export,
    write_unsupported_catalogue_number_export,
    write_unsupported_description_export,
)
from migration_toolkit.pages import plan_pages
from migration_toolkit.texts import TextWrites, plan_texts


def test_expand_phases_defaults_to_full_order():
    phases = expand_phases(("all",))

    assert phases[0] == "core_vocabularies"
    assert phases[-1] == "target_only"
    assert "annotations" in phases


def test_expand_phases_rejects_mixed_all():
    with pytest.raises(LegacyMigrationImportError):
        expand_phases(("all", "manuscripts"))


def test_msdescarea_is_tracked_as_target_schema_not_legacy_source():
    assert "manuscripts_msdescarea" in REQUIRED_TARGET_TABLES
    assert "manuscripts_msdescarea" in TARGET_DOMAIN_TABLES
    assert "manuscripts_msdescarea" in PHASE_TARGET_TABLES["manuscripts"]
    assert "manuscripts_msdescarea" not in SOURCE_COUNT_SQL["manuscripts"]


def test_origins_are_planned_one_per_historical_item_and_place():
    origin_sql = SOURCE_COUNT_SQL["manuscripts"]["manuscripts_historicalitemorigin"]

    assert "FROM digipal_itemorigin origin" in origin_sql
    assert "GROUP BY origins.historical_item_id, origins.place_id" in origin_sql


def test_publication_keyword_tables_are_required_and_planned_from_generic_keywords():
    assert "django_content_type" in REQUIRED_LEGACY_TABLES
    assert "generic_assignedkeyword" in REQUIRED_LEGACY_TABLES
    assert "generic_keyword" in REQUIRED_LEGACY_TABLES

    vocabulary_sql = SOURCE_COUNT_SQL["publications"]["publications_tagulous_publication_keywords"]
    links_sql = SOURCE_COUNT_SQL["publications"]["publications_publication_keywords"]

    assert "generic_assignedkeyword" in vocabulary_sql
    assert "generic_keyword" in vocabulary_sql
    assert "django_content_type" in vocabulary_sql
    assert "blog_blogpost_categories" not in vocabulary_sql
    assert "generic_assignedkeyword" in links_sql
    assert "generic_keyword" in links_sql
    assert "django_content_type" in links_sql
    assert "blog_blogpost_categories" not in links_sql


def test_current_content_decision_tables_are_required_but_not_imported():
    current_only_tables = {
        "common_appsettings",
        "common_sitelabel",
        "pages_page",
        "publications_event",
        "publications_partner",
    }

    assert current_only_tables <= REQUIRED_TARGET_TABLES
    assert current_only_tables.isdisjoint(TARGET_DOMAIN_TABLES)
    assert current_only_tables.isdisjoint(set().union(*PHASE_TARGET_TABLES.values()))


@pytest.mark.parametrize(
    ("source", "form", "expected"),
    (
        ("letter", "majuscule", "Majuscule Letter"),
        ("letter", "minuscule", "Minuscule Letter"),
        ("letter", "n/a", ""),
        ("abbreviation", "n/a", "Symbol"),
        ("abbreviation", "minuscule", "Symbol"),
        ("character-sequence", "majuscule", "Symbol"),
        ("punctuation", "n/a", "Punctuation"),
        ("accent", "n/a", "Accent"),
    ),
)
def test_character_type_maps_reviewed_ontograph_types_to_backend_labels(source, form, expected):
    assert character_type(source, form, character_id=1) == expected


@pytest.mark.parametrize("source", ("", None, "ligature", "majuscule", "minuscule", "n/a", "unknown"))
def test_character_type_rejects_non_reviewed_values(source):
    with pytest.raises(CharacterTypeError):
        character_type(source, character_id=1)


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        ("Agreement", "agreement"),
        ("Charter", "charter"),
        ("Letter", "letter"),
        (" charter ", "charter"),
    ),
)
def test_historical_item_type_maps_current_backend_choices(source, expected):
    assert historical_item_type(source, historical_item_id=1) == expected


@pytest.mark.parametrize("source", ("", None, "Brieve", "Settlement", "Notification"))
def test_historical_item_type_rejects_unsupported_legacy_values(source):
    with pytest.raises(HistoricalItemTypeError):
        historical_item_type(source, historical_item_id=1)


@pytest.mark.parametrize(
    ("repository_id", "name", "short_name", "expected"),
    (
        (2, "National Records of Scotland", "NRS", "NRS"),
        (3, "Charters of the Abbey of Melrose", "", "CAM"),
        (8, "Papers of the Maule Family, Earls of Dalhousie", "", "PMFED"),
        (11, "London, The National Archives", None, "LTNA"),
        (99, "Fallback Repository", "", "Fallback Repository"),
        (100, None, None, "repo-100"),
    ),
)
def test_repository_label_uses_reviewed_fallbacks(repository_id, name, short_name, expected):
    assert repository_label(repository_id, name, short_name) == expected


@pytest.mark.parametrize(
    ("place", "expected"),
    (
        ("London", "library"),
        ("London, The National Archives", "library"),
        ("Unknown", None),
        ("unknown", None),
        ("", None),
        (None, None),
    ),
)
def test_repository_type_uses_backend_choice_values(place, expected):
    assert repository_type(place) == expected


def test_image_text_import_sql_matches_backend_0024_schema():
    source = import_image_text.__code__.co_consts
    insert_sql = next(
        value for value in source if isinstance(value, str) and "INSERT INTO manuscripts_imagetext" in value
    )

    assert "content_dpt_legacy" not in insert_sql
    assert "review_assignee_id" in insert_sql


def test_parse_date_weights_keeps_the_stored_years_over_the_label():
    assert parse_date_weights("Ca 1075", min_weight=1070.0, max_weight=1080.0, weight=1075.0) == (1070, 1080)
    assert parse_date_weights("24 May 1153 X 1159", min_weight=1153, max_weight=1160) == (1153, 1160)


def test_parse_date_weights_reads_the_label_when_no_years_are_stored():
    assert parse_date_weights("24 May 1153 X 1159") == (1153, 1159)
    assert parse_date_weights("Ca 1075", weight=1075.0) == (1070, 1080)
    assert parse_date_weights("mid-thirteenth century", weight=0) == (1233, 1266)
    assert parse_date_weights("X 8 March 1185") == (1185, 1185)
    assert parse_date_weights("Ca 1075", min_weight=1070.0) == (1070, 1080)


@pytest.mark.parametrize("stored", ((0, 0), (-5000, 5000), (1200, 5000), (-5000, 1230), (1230, 1200)))
def test_parse_date_weights_reads_the_label_when_the_stored_years_are_placeholders(stored):
    assert parse_date_weights("early 13th century", min_weight=stored[0], max_weight=stored[1], weight=0) == (
        1200,
        1230,
    )


def test_parse_date_weights_falls_back_to_legacy_weights():
    assert parse_date_weights("", min_weight=1100, max_weight=1125, weight=None) == (1100, 1125)
    assert parse_date_weights(None, weight=1099) == (1099, 1099)
    assert parse_date_weights(None) == (0, 0)


def test_legacy_image_path_converts_iip_tif_paths():
    assert legacy_image_path("jp2/BLno1/path/k90069_51.tif") == "BLno1/path/k90069_51.jp2"
    assert legacy_image_path("jp2/BLno1/path/k90069_51.tiff") == "BLno1/path/k90069_51.jp2"
    assert legacy_image_path(None, "already.jp2") == "already.jp2"


def test_legacy_image_path_ignores_non_media_path_markers():
    assert legacy_image_path("", "present") == ""
    assert legacy_image_path("http://example.com/image.jp2") == ""
    assert legacy_image_path("/absolute/image.jp2") == ""
    assert legacy_image_path("../outside/image.jp2") == ""
    assert legacy_image_path("not-a-path", "fallback/f.1.jpg") == "fallback/f.1.jpg"


REAL_LEGACY_CAROUSEL_PATHS = (
    (1, "/media/uploads/Carousel/browse.jpg", "carousel/browse.jpg"),
    (2, "/media/uploads/Carousel/search.jpg", "carousel/search.jpg"),
    (3, "/media/uploads/Carousel/annotating.jpg", "carousel/annotating.jpg"),
    (4, "/media/uploads/Carousel/seal.jpg", "carousel/seal.jpg"),
    (5, "/media/uploads/Carousel/kelso_image.jpg", "carousel/kelso_image.jpg"),
    (7, "/media/uploads/Carousel/editing.jpg", "carousel/editing.jpg"),
    (8, "/media/uploads/Carousel/allographs.jpg", "carousel/allographs.jpg"),
    (9, "/media/uploads/Carousel/collections.jpg", "carousel/collections.jpg"),
)

LEGACY_CAROUSEL_TITLE_5 = (
    'About Models of Authority.</a> <span style="font-size: 75%">Detail from '
    '<a href="http://digital.nls.uk/scotlandspages/timeline/1159.html">Kelso Charter</a> '
    "reproduced by permission of His Grace The Duke of Roxburghe</span>"
)
REAL_LEGACY_CAROUSEL_TITLES = (
    (1, "Browsing images of the charters", "Browsing images of the charters"),
    (2, "Results of a search", "Results of a search"),
    (3, "Annotating a charter", "Annotating a charter"),
    (
        4,
        "One of the many seals soon to be available in the Models of Authority database",
        "One of the many seals soon to be available in the Models of Authority database",
    ),
    (5, LEGACY_CAROUSEL_TITLE_5, "About Models of Authority"),
    (
        7,
        "The text viewer showing an edited version of a charter alongside its translation",
        "The text viewer showing an edited version of a charter alongside its translation",
    ),
    (
        8,
        'Search results for allograph "d" in charters from the National Library of Scotland ',
        'Search results for allograph "d" in charters from the National Library of Scotland',
    ),
    (
        9,
        "Add your favourite manuscripts and graphs to a personal Collection",
        "Add your favourite manuscripts and graphs to a personal Collection",
    ),
)


@pytest.mark.parametrize(("carousel_id", "source", "expected"), REAL_LEGACY_CAROUSEL_PATHS)
def test_carousel_image_path_normalizes_every_current_legacy_row(carousel_id, source, expected):
    assert carousel_image_path("", source, carousel_id=carousel_id) == expected


@pytest.mark.parametrize(
    "source",
    (
        "/media/uploads/Carousel/Browse.JPG",
        "media/uploads/carousel/Browse.JPG",
        "/uploads/Carousel/Browse.JPG",
        "uploads/carousel/Browse.JPG",
        "/media/carousel/Browse.JPG",
        "media/carousel/Browse.JPG",
        "/carousel/Browse.JPG",
        "carousel/Browse.JPG",
    ),
)
def test_carousel_image_path_accepts_reviewed_variants_and_is_idempotent(source):
    assert carousel_image_path(source) == "carousel/Browse.JPG"


def test_carousel_image_path_falls_back_from_blank_image_file_and_accepts_equivalent_fields():
    assert carousel_image_path("   ", "/media/uploads/Carousel/search.jpg") == "carousel/search.jpg"
    assert carousel_image_path(" /media/uploads/Carousel/search.jpg ") == "carousel/search.jpg"
    assert carousel_image_path("/media/uploads/Carousel/search.jpg", "carousel/search.jpg") == "carousel/search.jpg"


def test_carousel_image_path_rejects_conflicting_fields():
    with pytest.raises(CarouselImagePathError, match="Conflicting carousel image paths for carousel id 4"):
        carousel_image_path(
            "/media/uploads/Carousel/seal.jpg",
            "/media/uploads/Carousel/editing.jpg",
            carousel_id=4,
        )


@pytest.mark.parametrize(
    "source",
    (
        "",
        "browse.jpg",
        "https://example.test/media/uploads/Carousel/browse.jpg",
        "//media/uploads/Carousel/browse.jpg",
        r"media\uploads\Carousel\browse.jpg",
        "/media/uploads/Carousel/../browse.jpg",
        "/media/uploads/Carousel//browse.jpg",
        "/media/uploads/Carousel/browse.jpg?size=large",
        "/media/uploads/Carousel/browse.jpg#slide",
        "/media/uploads/Carousel/browse.jpg\0",
        "\t/media/uploads/Carousel/browse.jpg",
        "/media/uploads/Carousel/browse.jpg\n",
        "/media/uploads/Carousel/browse.jpg\x7f",
        "/media/uploads/Carousel/browse.jpg\x85",
    ),
)
def test_carousel_image_path_rejects_missing_unknown_or_unsafe_values(source):
    with pytest.raises(CarouselImagePathError):
        carousel_image_path(source)


def test_carousel_image_path_enforces_database_field_length_without_truncating():
    assert len(carousel_image_path(f"carousel/{'a' * 87}.jpg")) == 100
    with pytest.raises(CarouselImagePathError, match="exceeds 100 characters"):
        carousel_image_path(f"carousel/{'a' * 88}.jpg")


def test_carousel_image_path_profile_records_canonical_paths_and_invalid_rows(monkeypatch):
    rows = [
        {"id": 1, "image_file": "", "image": "/media/uploads/Carousel/browse.jpg"},
        {"id": 2, "image_file": "", "image": "/unexpected/search.jpg"},
    ]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: rows)

    profile = carousel_image_path_profile(None)

    assert profile["row_count"] == 2
    assert profile["valid_count"] == 1
    assert profile["invalid_count"] == 1
    assert profile["paths"][0]["canonical"] == "carousel/browse.jpg"
    assert profile["paths"][0]["image_file"] == ""
    assert profile["paths"][0]["image"] == "/media/uploads/Carousel/browse.jpg"
    assert profile["invalid"][0]["id"] == 2


@pytest.mark.parametrize(("carousel_id", "source", "expected"), REAL_LEGACY_CAROUSEL_TITLES)
def test_carousel_title_maps_every_current_legacy_row(carousel_id, source, expected):
    assert carousel_title(source, carousel_id=carousel_id) == expected


@pytest.mark.parametrize(
    "source",
    (
        "",
        "   ",
        "<em>Unreviewed title</em>",
        "Plain title\nwith newline",
        "x" * 151,
    ),
)
def test_carousel_title_rejects_missing_html_control_or_overlong_values(source):
    with pytest.raises(CarouselTitleError):
        carousel_title(source, carousel_id=99)


def test_carousel_title_profile_records_canonical_titles_and_invalid_rows(monkeypatch):
    rows = [
        {"id": 5, "title": LEGACY_CAROUSEL_TITLE_5},
        {"id": 99, "title": "<span>Needs review</span>"},
    ]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: rows)

    profile = carousel_title_profile(None)

    assert profile["row_count"] == 2
    assert profile["valid_count"] == 1
    assert profile["invalid_count"] == 1
    assert profile["titles"][0]["canonical"] == "About Models of Authority"
    assert profile["titles"][0]["title"] == LEGACY_CAROUSEL_TITLE_5
    assert profile["invalid"][0]["id"] == 99


def test_import_publications_imports_generic_keywords_not_category_labels(monkeypatch):
    fetch_queries = []
    fetch_responses = iter(
        [
            [{"id": 16, "name": "Palaeography", "slug": "palaeography", "count": 1}],
            [
                {
                    "id": 4,
                    "legacy_author_id": 1,
                    "title": "Publication title",
                    "slug": "publication-title",
                    "content": "",
                    "description": "",
                    "allow_comments": True,
                    "status": 2,
                    "publish_date": None,
                    "expiry_date": None,
                    "created": None,
                    "updated": None,
                    "is_blog_post": True,
                    "is_news": False,
                    "is_featured": False,
                },
                {
                    "id": 5,
                    "legacy_author_id": 1,
                    "title": "Draft title",
                    "slug": "draft-title",
                    "content": "",
                    "description": "",
                    "allow_comments": True,
                    "status": 1,
                    "publish_date": None,
                    "expiry_date": None,
                    "created": None,
                    "updated": None,
                    "is_blog_post": True,
                    "is_news": False,
                    "is_featured": False,
                },
                {
                    "id": 6,
                    "legacy_author_id": 1,
                    "title": "Scheduled title",
                    "slug": "scheduled-title",
                    "content": "",
                    "description": "",
                    "allow_comments": True,
                    "status": 2,
                    "publish_date": datetime(2999, 1, 1, tzinfo=UTC),
                    "expiry_date": None,
                    "created": None,
                    "updated": None,
                    "is_blog_post": True,
                    "is_news": False,
                    "is_featured": False,
                },
            ],
            [{"id": 99, "publication_id": 4, "tagulous_publication_keywords_id": 16}],
            [],
        ]
    )

    def fake_fetch_rows(_conn, query, _params=None):
        fetch_queries.append(query)
        return next(fetch_responses)

    inserted = {}
    inserted_queries = {}

    def fake_insert_rows(_conn, query, rows):
        if "INSERT INTO publications_tagulous_publication_keywords" in query:
            key = "keyword_terms"
        elif "INSERT INTO publications_publication_keywords" in query:
            key = "keyword_links"
        elif "INSERT INTO publications_publication" in query:
            key = "publications"
        elif "INSERT INTO publications_carouselitem" in query:
            key = "carousel"
        else:
            raise AssertionError(query)
        inserted[key] = list(rows)
        inserted_queries[key] = query
        return len(inserted[key])

    monkeypatch.setattr("migration_toolkit.importer.publication_link_rewrite_maps", lambda *_args: ({}, {}, set(), {}))
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
        publication_author_assignments={1: 7},
    )

    result = import_publications(ctx)

    assert result["publications_tagulous_publication_keywords"] == 1
    assert result["publications_publication_keywords"] == 1
    assert inserted["keyword_terms"] == [{"id": 16, "name": "Palaeography", "slug": "palaeography", "count": 1}]
    assert inserted["keyword_links"] == [{"id": 99, "publication_id": 4, "tagulous_publication_keywords_id": 16}]
    assert inserted["publications"][0]["author_id"] == 7
    assert inserted["publications"][0]["is_blog_post"] is True
    assert [row["status"] for row in inserted["publications"]] == ["Published", "Draft", "Draft"]
    assert "%(status)s" in inserted_queries["publications"]
    assert "'Published'" not in inserted_queries["publications"]
    assert "b.expiry_date" in fetch_queries[1]
    assert "generic_keyword" in fetch_queries[0]
    assert "generic_assignedkeyword" in fetch_queries[0]
    assert "blog_blogpost_categories" not in fetch_queries[0]
    assert "generic_assignedkeyword" in fetch_queries[2]
    assert "blog_blogpost_categories" not in fetch_queries[2]


@pytest.mark.parametrize(("legacy", "expected"), ((1, "Draft"), (2, "Published"), ("1", "Draft")))
def test_publication_status_maps_legacy_blog_post_status(legacy, expected):
    assert publication_status(legacy) == expected


@pytest.mark.parametrize("legacy", (None, 0, 3, "", "published"))
def test_publication_status_rejects_unknown_values_instead_of_publishing(legacy):
    with pytest.raises(PublicationStatusError, match="Unsupported legacy blog post status for blog post id 7"):
        publication_status(legacy, publication_id=7)


NOW = datetime(2026, 12, 3, 12, tzinfo=UTC)
PAST = datetime(2020, 1, 1, tzinfo=UTC)
FUTURE = datetime(2999, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("publish_date", "expiry_date", "expected"),
    (
        (PAST, FUTURE, "Published"),
        (FUTURE, None, "Draft"),
        (PAST, PAST, "Draft"),
        (datetime(2999, 1, 1), None, "Draft"),
        (datetime(2020, 1, 1), datetime(2999, 1, 1), "Published"),
        (None, datetime(2020, 1, 1), "Draft"),
        (None, None, "Published"),
    ),
)
def test_publication_status_drafts_a_published_post_outside_its_window(publish_date, expiry_date, expected):
    assert publication_status(2, publish_date, expiry_date, now=NOW) == expected


@pytest.mark.parametrize(("publish_date", "expiry_date"), ((PAST, FUTURE), (FUTURE, None), (None, PAST), (None, None)))
def test_publication_status_keeps_a_legacy_draft_as_draft_whatever_its_window(publish_date, expiry_date):
    assert publication_status(1, publish_date, expiry_date, now=NOW) == "Draft"


def test_publication_status_rejects_unknown_status_even_outside_its_window():
    with pytest.raises(PublicationStatusError):
        publication_status(3, FUTURE, None, now=NOW)


def test_publication_status_profile_counts_statuses_and_records_invalid_rows(monkeypatch):
    rows = [
        {"id": 1, "title": "Published post", "status": 2, "publish_date": PAST, "expiry_date": None},
        {"id": 2, "title": "Draft post", "status": 1, "publish_date": FUTURE, "expiry_date": None},
        {"id": 3, "title": "Another published post", "status": 2, "publish_date": None, "expiry_date": None},
        {"id": 4, "title": "Unknown post", "status": 3, "publish_date": None, "expiry_date": None},
        {"id": 5, "title": "Scheduled post", "status": 2, "publish_date": FUTURE, "expiry_date": None},
        {"id": 6, "title": "Expired post", "status": 2, "publish_date": PAST, "expiry_date": PAST},
    ]
    queries = []

    def fake_fetch_rows(_conn, query, _params=None):
        queries.append(query)
        return rows

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)

    profile = publication_status_profile(None, now=NOW)

    assert "expiry_date" in queries[0]
    assert profile["row_count"] == 6
    assert profile["valid_count"] == 5
    assert profile["invalid_count"] == 1
    assert profile["distribution"] == {"Draft": 3, "Published": 2}
    assert profile["invalid"][0]["id"] == 4
    assert profile["invalid"][0]["status"] == 3
    assert profile["outside_window_count"] == 2
    assert [row["id"] for row in profile["outside_window"]] == [5, 6]


def test_import_core_vocabularies_imports_places_and_merges_case_duplicates(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_place p" in query:
            return [
                {"id": 3, "name": "Worcester", "kept_id": 3},
                {"id": 7, "name": "NE France", "kept_id": 7},
                {"id": 9, "name": "ne france", "kept_id": 7},
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = list(rows)
        return len(inserted[table])

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )

    result = import_core_vocabularies(ctx)

    assert inserted["common_place"] == [{"id": 3, "name": "Worcester"}, {"id": 7, "name": "NE France"}]
    assert result["common_place"] == 2
    assert "common_place" in PHASE_TARGET_TABLES["core_vocabularies"]
    assert "common_place" in TARGET_DOMAIN_TABLES
    assert "common_place" in REQUIRED_TARGET_TABLES


def test_import_core_vocabularies_keeps_the_stored_years_of_each_date(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_date" in query:
            return [
                {"id": 1, "date": "Ca 1075", "min_weight": 1070.0, "max_weight": 1080.0, "weight": 1075.0},
                {"id": 2, "date": "DELETED - REUSE SLOT!", "min_weight": None, "max_weight": None, "weight": 910.0},
                {"id": 3, "date": "Saec. xi1", "min_weight": None, "max_weight": None, "weight": 1025.0},
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = list(rows)
        return len(inserted[table])

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    import_core_vocabularies(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    assert inserted["common_date"] == [
        {"id": 1, "date": "Ca 1075", "min_weight": 1070, "max_weight": 1080},
        {"id": 2, "date": "DELETED - REUSE SLOT!", "min_weight": 910, "max_weight": 910},
        {"id": 3, "date": "Saec. xi1", "min_weight": 1000, "max_weight": 1050},
    ]


def test_import_core_vocabularies_links_repositories_to_their_kept_place(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_repository" in query:
            return [
                {
                    "id": 4,
                    "name": "British Library",
                    "short_name": "BL",
                    "url": "",
                    "place": "London",
                    "place_id": 12,
                    "copyright_notice": "<p>© British Library Board</p>",
                },
                {
                    "id": 5,
                    "name": "Private owner",
                    "short_name": "PO",
                    "url": "",
                    "place": None,
                    "place_id": None,
                    "copyright_notice": None,
                },
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = list(rows)
        return len(inserted[table])

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    import_core_vocabularies(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    repositories = inserted["manuscripts_repository"]
    assert [(row["id"], row["place_id"]) for row in repositories] == [(4, 12), (5, None)]
    assert all("place" not in row for row in repositories)
    assert [row["attribution"] for row in repositories] == ["© British Library Board", ""]


def test_import_core_vocabularies_adds_institutions_with_no_place_of_that_name(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_place p" in query:
            return [{"id": 3, "name": "Worcester", "kept_id": 3}]
        if "institution_places" in query:
            return [{"id": 8, "name": "St Albans Abbey"}]
        return []

    inserted = []

    def fake_insert_rows(_conn, query, rows):
        if "INSERT INTO common_place" in query:
            inserted.extend(rows)
        return len(rows)

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )

    result = import_core_vocabularies(ctx)

    assert inserted == [{"id": 3, "name": "Worcester"}, {"id": 8, "name": "St Albans Abbey"}]
    assert result["common_place"] == 2


def test_import_scribes_hands_links_scribes_to_their_scriptorium(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_scribe scribe" in query:
            return [
                {"id": 1, "name": "Scribe A", "scriptorium_id": 8},
                {"id": 2, "name": "Scribe B", "scriptorium_id": None},
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted.setdefault(table, list(rows))
        return len(rows)

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    import_scribes_hands(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    assert [(row["id"], row["scriptorium_id"]) for row in inserted["scribes_scribe"]] == [(-1, None), (1, 8), (2, None)]


def test_import_manuscripts_imports_origins_with_their_place(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_itemorigin origin" in query:
            return [
                {"id": 1, "historical_item_id": 384, "evidence": "Ker 1957", "dubitable": True, "place_id": 75},
                {"id": 2, "historical_item_id": 390, "evidence": None, "dubitable": False, "place_id": 13},
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = list(rows)
        return len(rows)

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)
    monkeypatch.setattr("migration_toolkit.importer.scalar", lambda *_args, **_kwargs: 0)

    import_manuscripts(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    assert inserted["manuscripts_historicalitemorigin"] == [
        {"id": 1, "historical_item_id": 384, "place_id": 75, "evidence": "Ker 1957", "dubitable": True},
        {"id": 2, "historical_item_id": 390, "place_id": 13, "evidence": "", "dubitable": False},
    ]
    assert "manuscripts_historicalitemorigin" in PHASE_TARGET_TABLES["manuscripts"]


def test_import_manuscripts_merges_origins_that_share_an_item_and_place(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "FROM digipal_itemorigin origin" in query:
            return [
                {"id": 24, "historical_item_id": 429, "evidence": "colophon 45v", "dubitable": True, "place_id": 31},
                {"id": 23, "historical_item_id": 429, "evidence": "by association", "dubitable": False, "place_id": 31},
                {"id": 25, "historical_item_id": 429, "evidence": " colophon 45v ", "dubitable": False, "place_id": 31},
                {"id": 26, "historical_item_id": 429, "evidence": None, "dubitable": False, "place_id": 32},
                {"id": 27, "historical_item_id": 430, "evidence": " Ker 1957 ", "dubitable": False, "place_id": 31},
            ]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = list(rows)
        return len(rows)

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)
    monkeypatch.setattr("migration_toolkit.importer.scalar", lambda *_args, **_kwargs: 0)

    import_manuscripts(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    assert inserted["manuscripts_historicalitemorigin"] == [
        {
            "id": 23,
            "historical_item_id": 429,
            "place_id": 31,
            "evidence": "by association; colophon 45v",
            "dubitable": True,
        },
        {"id": 26, "historical_item_id": 429, "place_id": 32, "evidence": "", "dubitable": False},
        {"id": 27, "historical_item_id": 430, "place_id": 31, "evidence": " Ker 1957 ", "dubitable": False},
    ]


def test_import_scribes_hands_leaves_hand_notes_out_of_the_descriptions(monkeypatch):
    fetch_responses = iter(
        [
            [{"id": 1, "name": "Scribe", "scriptorium_id": None}],
            [],
            [
                {
                    "id": 10,
                    "item_part_id": 5,
                    "scribe_id": 1,
                    "script_id": None,
                    "assigned_date_id": None,
                    "assigned_place_id": 3,
                    "label": "Main hand",
                    "display_label": None,
                    "num": 1,
                },
                {
                    "id": 11,
                    "item_part_id": 5,
                    "scribe_id": 1,
                    "script_id": None,
                    "assigned_date_id": None,
                    "assigned_place_id": None,
                    "label": "Second hand",
                    "display_label": None,
                    "num": 2,
                },
            ],
            [],
        ]
    )
    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = (query, list(rows))
        return len(inserted[table][1])

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: next(fetch_responses))
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )

    result = import_scribes_hands(ctx)

    hand_query, hands = inserted["scribes_hand"]
    hand_columns = {column.strip() for column in hand_query.split("(", 1)[1].split(")", 1)[0].split(",")}
    assert hand_columns <= {
        "id",
        "name",
        "item_part_id",
        "scribe_id",
        "script_id",
        "date_id",
        "display_order",
        "place_id",
    }
    assert [hand["id"] for hand in hands] == [10, 11]
    assert [hand["display_order"] for hand in hands] == [1, 2]
    assert all("place" not in hand and "description" not in hand for hand in hands)
    assert "scribes_handdescription" not in inserted
    assert "scribes_handdescription" not in result
    assert "scribes_handdescription" not in PHASE_TARGET_TABLES["scribes_hands"]
    assert "scribes_handdescription" in REQUIRED_TARGET_TABLES


def test_import_scribes_hands_links_hands_to_their_assigned_place(monkeypatch):
    def hand(hand_id, place_id):
        return {
            "id": hand_id,
            "item_part_id": 5,
            "scribe_id": 1,
            "script_id": None,
            "assigned_date_id": None,
            "assigned_place_id": place_id,
            "label": f"Hand {hand_id}",
            "display_label": None,
            "internal_note": None,
            "display_note": None,
            "comments": None,
            "num": 1,
        }

    def fake_fetch_rows(_conn, query, _params=None):
        if "digipal_hand_images" in query:
            return []
        if "FROM digipal_hand" in query:
            return [hand(10, 7), hand(11, None)]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = (query, list(rows))
        return len(inserted[table][1])

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)

    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )

    import_scribes_hands(ctx)

    hand_query, hands = inserted["scribes_hand"]
    assert "place_id" in hand_query.split("VALUES", 1)[0]
    assert [(row["id"], row["place_id"]) for row in hands] == [(10, 7), (11, None)]


def test_assign_hand_display_orders_breaks_name_ties_ignoring_case():
    from migration_toolkit.importer import assign_hand_display_orders

    hands = [
        {"id": 1, "item_part_id": 10, "num": 1, "name": "Main Hand (Latin)"},
        {"id": 2, "item_part_id": 10, "num": 1, "name": "Main Hand (imitative)"},
        {"id": 3, "item_part_id": 10, "num": 1, "name": "Main Hand (47r)"},
    ]
    assign_hand_display_orders(hands)
    assert {h["id"]: h["display_order"] for h in hands} == {3: 1, 2: 2, 1: 3}


def test_character_type_profile_records_reviewed_types_and_invalid_rows(monkeypatch):
    rows = [
        {"id": 1, "name": "a", "ontograph_type_name": "letter", "form_name": "minuscule"},
        {"id": 2, "name": "7", "ontograph_type_name": "abbreviation", "form_name": "n/a"},
        {"id": 3, "name": ".", "ontograph_type_name": "punctuation", "form_name": "n/a"},
        {"id": 4, "name": "&", "ontograph_type_name": "ligature", "form_name": "n/a"},
    ]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: rows)

    profile = character_type_profile(None)

    assert profile["row_count"] == 4
    assert profile["valid_count"] == 3
    assert profile["invalid_count"] == 1
    assert profile["distribution"] == {"Minuscule Letter": 1, "Punctuation": 1, "Symbol": 1}
    assert profile["types"][0]["target_type"] == "Minuscule Letter"
    assert profile["invalid"][0]["id"] == 4


def test_historical_item_type_profile_records_supported_and_invalid_rows(monkeypatch):
    rows = [
        {"id": 1, "legacy_type": "Charter"},
        {"id": 2, "legacy_type": "Agreement"},
        {"id": 3, "legacy_type": "Brieve"},
        {"id": 4, "legacy_type": "Settlement"},
    ]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: rows)

    profile = historical_item_type_profile(
        None,
        BackendContract(
            historical_item_type_labels=("Agreement", "Charter", "Letter"),
            historical_item_type_values=frozenset({"agreement", "charter", "letter"}),
            source="test",
        ),
    )

    assert profile["row_count"] == 4
    assert profile["valid_count"] == 2
    assert profile["invalid_count"] == 2
    assert profile["backend_contract_source"] == "test"
    assert profile["supported_values"] == ["agreement", "charter", "letter"]
    assert profile["distribution"] == {"agreement": 1, "charter": 1}
    assert profile["invalid_distribution"] == {"Brieve": 1, "Settlement": 1}
    assert profile["types"][0]["target_type"] == "charter"
    assert profile["invalid"][0]["id"] == 3


def test_carousel_url_rewrites_legacy_image_search_to_current_grid_route():
    assert (
        carousel_url("/digipal/search/facets/?page=1&result_type=images&img_is_public=1&view=grid")
        == "/search/images?limit=20&offset=0&view=grid"
    )


def test_carousel_url_rewrites_legacy_list_view_to_current_table_route():
    assert carousel_url(
        "/digipal/search/facets/?repo_place=Edinburgh%2C+National+Library+of+Scotland"
        "&hi_type=Agreement&result_type=images&page=1&view=list"
    ) == (
        "/search/images?selected_facets=repository_city_exact:Edinburgh"
        "&selected_facets=repository_name_exact:National+Library+of+Scotland"
        "&selected_facets=type_exact:Agreement&limit=20&offset=0&view=table"
    )


def test_carousel_url_rewrites_legacy_graph_search_to_current_grid_route():
    assert carousel_url(
        "/digipal/search/facets/?allograph=d&%40xp_result_type=1&img_is_public=1"
        "&result_type=graphs&repo_place=Edinburgh%2C+National+Library+of+Scotland"
        "&pgs=100&%40xp_allograph=1&page=1&view=grid"
    ) == (
        "/search/graphs?selected_facets=allograph_exact:d"
        "&selected_facets=repository_city_exact:Edinburgh"
        "&selected_facets=repository_name_exact:National+Library+of+Scotland"
        "&limit=100&offset=0&view=grid"
    )


def test_carousel_url_rewrites_legacy_page_graph_route():
    assert (
        carousel_url(
            "/digipal/page/77/?graph=1066",
            {77: 238},
            {1066: PublicationGraphLinkTarget(graph_id=1066, image_id=77)},
        )
        == "/manuscripts/238/images/77?graph=1066"
    )


def test_carousel_url_rewrites_legacy_text_view_route():
    assert (
        carousel_url(
            "/digipal/manuscripts/239/texts/view/",
            item_part_ids={239},
            item_part_image_by_locus={239: {"face": 79}},
        )
        == "/manuscripts/239/images/79/texts"
    )


def test_carousel_url_rewrites_about_and_blanks_legacy_collection_route():
    assert carousel_url("/about/") == "/about/about-the-project"
    assert carousel_url("/digipal/collection/shared/1/?collection=%7B%7D") == ""


def test_parse_annotation_accepts_legacy_python_dict_strings():
    assert parse_annotation("{'shapes': [{'type': 'rect'}]}") == {"shapes": [{"type": "rect"}]}
    assert parse_annotation("not parseable") == {"legacy_raw": "not parseable"}


def test_rewrite_legacy_publication_links_maps_image_href_to_current_route():
    html, stats = rewrite_legacy_publication_links(
        '<p><a href="/digipal/page/91/">image</a></p>',
        {91: 259},
        {},
    )

    assert html == '<p><a href="/manuscripts/259/images/91">image</a></p>'
    assert stats.legacy_href_count == 1
    assert stats.rewritten_href_count == 1
    assert stats.graph_href_count == 0
    assert stats.unresolved_graph_ids == set()


def test_rewrite_legacy_publication_links_maps_legacy_graph_id_to_annotation_graph_id():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/page/98/?graph=348&amp;display=default">graph</a>',
        {98: 220},
        {348: PublicationGraphLinkTarget(graph_id=349, image_id=98)},
    )

    assert html == '<a href="/manuscripts/220/images/98?graph=349">graph</a>'
    assert stats.graph_href_count == 1
    assert stats.resolved_graph_href_count == 1
    assert stats.unresolved_graph_ids == set()


def test_rewrite_legacy_publication_links_uses_graph_target_image_for_route():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/page/91/?graph=348">graph</a>',
        {91: 259, 98: 220},
        {348: PublicationGraphLinkTarget(graph_id=349, image_id=98)},
    )

    assert html == '<a href="/manuscripts/220/images/98?graph=349">graph</a>'
    assert stats.resolved_graph_href_count == 1


def test_rewrite_legacy_publication_links_omits_unresolved_graph_param():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/page/91/?graph=375">graph</a>',
        {91: 259},
        {},
    )

    assert html == '<a href="/manuscripts/259/images/91">graph</a>'
    assert stats.graph_href_count == 1
    assert stats.resolved_graph_href_count == 0
    assert stats.unresolved_graph_ids == {375}
    assert publication_link_rewrite_warnings(stats) == [
        "Publication link rewrite omitted unresolved legacy graph ids from rewritten image links: 375."
    ]


def test_rewrite_legacy_publication_links_rewrites_exact_visible_legacy_url_text_only():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/page/91/"> http://www.modelsofauthority.ac.uk/digipal/page/91/</a>'
        "<p>http://www.modelsofauthority.ac.uk/digipal/page/91/</p>",
        {91: 259},
        {},
    )

    assert html == (
        '<a href="/manuscripts/259/images/91"> /manuscripts/259/images/91</a>'
        "<p>http://www.modelsofauthority.ac.uk/digipal/page/91/</p>"
    )
    assert stats.visible_text_rewrite_count == 1


def test_rewrite_legacy_publication_links_leaves_missing_image_href_unchanged():
    html, stats = rewrite_legacy_publication_links(
        '<a href="http://www.modelsofauthority.ac.uk/digipal/page/999/">missing</a>',
        {},
        {},
    )

    assert html == '<a href="http://www.modelsofauthority.ac.uk/digipal/page/999/">missing</a>'
    assert stats.rewritten_href_count == 0
    assert stats.unresolved_image_ids == {999}


def test_rewrite_legacy_publication_links_maps_manuscript_href_to_item_part_route():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/manuscripts/237/">local</a>'
        '<a href="http://www.digipal.eu/digipal/manuscripts/497/">absolute</a>',
        {},
        {},
        {237, 497},
        {},
    )

    assert html == (
        '<a href="/manuscripts/237">local</a><a href="http://www.digipal.eu/digipal/manuscripts/497/">absolute</a>'
    )
    assert stats.manuscript_href_count == 1
    assert stats.rewritten_manuscript_href_count == 1


def test_rewrite_legacy_publication_links_maps_text_view_href_to_image_text_route():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/manuscripts/644/texts/view/?east=translation/whole//;'
        "&amp;north=image/locus/r/;olv:1,931,-521,0;&amp;center=transcription/whole//;"
        '&amp;#text-viewer">text</a>',
        {},
        {},
        {644},
        {644: {"face": 7170, "dorse": 7171}},
    )

    assert html == '<a href="/manuscripts/644/images/7170/texts">text</a>'
    assert stats.manuscript_href_count == 1
    assert stats.rewritten_manuscript_href_count == 1


def test_rewrite_legacy_publication_links_leaves_ambiguous_text_view_href_unchanged():
    html, stats = rewrite_legacy_publication_links(
        '<a href="/digipal/manuscripts/644/texts/view/?center=transcription/whole//;">text</a>',
        {},
        {},
        {644},
        {644: {"face": 7170, "dorse": 7171}},
    )

    assert html == '<a href="/digipal/manuscripts/644/texts/view/?center=transcription/whole//;">text</a>'
    assert stats.rewritten_manuscript_href_count == 0
    assert stats.unresolved_text_view_item_part_ids == {644}
    assert publication_link_rewrite_warnings(stats) == [
        "Publication link rewrite left legacy DigiPal text-view hrefs unchanged for ambiguous target "
        "item part ids: 644."
    ]


def test_rewrite_legacy_publication_links_maps_verified_short_image_href():
    html, stats = rewrite_legacy_publication_links(
        '<a href="http://goo.gl/75DkRk"><img src="/media/uploads/FOM/August_2015/nrs_gd90:1:5a.jpg"></a>',
        {5483: 667},
        {},
        {667},
        {667: {"face": 5483}},
    )

    assert html == (
        '<a href="/manuscripts/667/images/5483"><img src="/media/uploads/FOM/August_2015/nrs_gd90:1:5a.jpg"></a>'
    )
    assert stats.short_href_count == 1
    assert stats.rewritten_short_href_count == 1


def test_rewrite_legacy_publication_links_normalizes_old_current_project_media_urls_only():
    html, stats = rewrite_legacy_publication_links(
        '<img src="http://www.digipal.eu/media/uploads/PDFs/logistics.pdf">'
        '<a href="http://www.modelsofauthority.ac.uk/media/uploads/DigiPal/lg_banner.jpg">banner</a>'
        '<img src="https://www.modelsofauthority.ac.uk/media/uploads/Blog/2022/programme_2b.pdf">'
        '<a href="http://www.exondomesday.ac.uk/media/uploads/Events/poster.pdf">poster</a>',
        {},
        {},
    )

    assert html == (
        '<img src="http://www.digipal.eu/media/uploads/PDFs/logistics.pdf">'
        '<a href="/media/uploads/DigiPal/lg_banner.jpg">banner</a>'
        '<img src="/media/uploads/Blog/2022/programme_2b.pdf">'
        '<a href="http://www.exondomesday.ac.uk/media/uploads/Events/poster.pdf">poster</a>'
    )
    assert stats.legacy_media_url_count == 2
    assert stats.rewritten_media_url_count == 2


def test_rewrite_legacy_publication_links_removes_dead_storify_embed():
    html, stats = rewrite_legacy_publication_links(
        '<div class="storify"><img height="458" src="/media/uploads/Blog/2016/story1.jpg" width="1328"></div>\n'
        '<div class="storify"><iframe frameborder="no" height="750" '
        'src="//storify.com/example/dead-story/embed?header=false&amp;border=false&amp;template=grid" '
        'width="100%"></iframe> [&lt;a href="//storify.com/example/dead-story" target="_blank"&gt;'
        'View the story "Session 494 at Kalamazoo 2016" on Storify&lt;/a&gt;]</div>'
        "<p>After</p>",
        {},
        {},
    )

    assert html == (
        '<div class="storify"><img height="458" src="/media/uploads/Blog/2016/story1.jpg" width="1328"></div>'
        "<p>After</p>"
    )
    assert "<iframe" not in html
    assert "storify.com" not in html
    assert stats.dead_external_embed_count == 1
    assert stats.removed_dead_external_embed_count == 1


def test_legacy_publication_url_rewrite_map_uses_migrated_publication_categories():
    rewrites = legacy_publication_url_rewrite_map(
        [
            {"slug": "introduction", "is_blog_post": True, "is_news": False, "is_featured": False},
            {"slug": "programme", "is_blog_post": False, "is_news": True, "is_featured": False},
            {"slug": "handwriting", "is_blog_post": True, "is_news": False, "is_featured": True},
        ]
    )

    assert rewrites["/blog/introduction/"] == "/publications/blogs/introduction"
    assert rewrites["http://www.modelsofauthority.ac.uk/blog/programme/"] == "/publications/news/programme"
    assert rewrites["https://www.modelsofauthority.ac.uk/blog/handwriting"] == "/publications/blogs/handwriting"
    assert "http://www.digipal.eu/blog/programme/" not in rewrites
    assert "http://www.exondomesday.ac.uk/blog/programme/" not in rewrites


def test_rewrite_legacy_publication_links_maps_old_blog_and_category_routes():
    rewrites = legacy_publication_url_rewrite_map(
        [{"slug": "standardisation-brieves", "is_blog_post": True, "is_news": False, "is_featured": True}]
    )
    html, stats = rewrite_legacy_publication_links(
        '<a href="/blog/standardisation-brieves/">simple brieve</a>'
        '<a href="/blog/category/feature-of-the-month/">Feature of the Month</a>',
        {},
        {},
        publication_url_rewrites=rewrites,
    )

    assert html == (
        '<a href="/publications/blogs/standardisation-brieves">simple brieve</a>'
        '<a href="/publications/feature">Feature of the Month</a>'
    )
    assert stats.legacy_project_url_count == 2
    assert stats.rewritten_project_url_count == 2


def test_rewrite_legacy_publication_links_maps_current_project_about_event_and_manual_slug_routes():
    html, stats = rewrite_legacy_publication_links(
        '<a href="https://www.modelsofauthority.ac.uk/about/project-team/">team</a>'
        '<a href="http://www.modelsofauthority.ac.uk/events/conferece/">conference</a>'
        '<a href="http://www.modelsofauthority.ac.uk/blog/'
        'digipal-wins-inaugural-maa-digital-humanities-prize/">DigiPal</a>',
        {},
        {},
    )

    assert html == (
        '<a href="/about/about-the-project">team</a>'
        '<a href="/publications/news/models-of-authority-public-conference">conference</a>'
        '<a href="/publications/news/'
        'software-behind-models-of-authority-website-wins-inaugural-maa-digital-humanities-prize">DigiPal</a>'
    )
    assert stats.legacy_project_url_count == 3
    assert stats.rewritten_project_url_count == 3


def test_rewrite_legacy_publication_links_preserves_digipal_and_exon_links_exactly():
    html, stats = rewrite_legacy_publication_links(
        '<a href="http://www.digipal.eu/about/project-team/">DigiPal team</a>'
        '<a href="http://www.digipal.eu/blog/john-coffin-memorial-lecture-2017/">DigiPal post</a>'
        '<a href="https://www.exondomesday.ac.uk/blog/john-coffin-memorial-lecture-2017/">Exon post</a>'
        '<a href="http://www.digipal.eu/digipal/manuscripts/497/">DigiPal manuscript</a>',
        {497: 497},
        {},
        {497},
    )

    assert html == (
        '<a href="http://www.digipal.eu/about/project-team/">DigiPal team</a>'
        '<a href="http://www.digipal.eu/blog/john-coffin-memorial-lecture-2017/">DigiPal post</a>'
        '<a href="https://www.exondomesday.ac.uk/blog/john-coffin-memorial-lecture-2017/">Exon post</a>'
        '<a href="http://www.digipal.eu/digipal/manuscripts/497/">DigiPal manuscript</a>'
    )
    assert stats.legacy_project_url_count == 0
    assert stats.rewritten_project_url_count == 0
    assert stats.manuscript_href_count == 0


def test_rewrite_legacy_publication_links_maps_supported_legacy_search_routes():
    html, stats = rewrite_legacy_publication_links(
        (
            '<a href="http://www.modelsofauthority.ac.uk/digipal/search/facets/?'
            'view=grid&amp;result_type=texts&amp;img_is_public=1&amp;&amp;pgs=100">text database</a>'
        ),
        {},
        {},
    )

    assert html == '<a href="/search/texts?limit=100&offset=0&view=table">text database</a>'
    assert stats.legacy_project_url_count == 1
    assert stats.rewritten_project_url_count == 1


def test_rewrite_legacy_publication_links_reports_unmapped_current_project_urls_without_rewriting():
    url = "http://www.modelsofauthority.ac.uk/blog/the-problem-of-digital-dating-part-i/"
    html, stats = rewrite_legacy_publication_links(
        f'<a href="{url}">the first of the DigiPal blog posts</a><a href="http://example.com/events/1">external</a>',
        {},
        {},
    )

    assert html == (
        '<a href="http://www.modelsofauthority.ac.uk/blog/the-problem-of-digital-dating-part-i/">'
        'the first of the DigiPal blog posts</a><a href="http://example.com/events/1">external</a>'
    )
    assert stats.legacy_project_url_count == 1
    assert stats.rewritten_project_url_count == 0
    assert stats.report_only_project_urls == {url}
    assert "the-problem-of-digital-dating-part-i" in publication_link_rewrite_warnings(stats)[0]


def test_migrate_legacy_data_cli_renders_report(monkeypatch, capsys):
    def fake_run_import(options):
        assert options.execute is False
        assert options.phases == ("manuscripts",)
        assert options.unsupported_description_policy == DESCRIPTION_POLICY_SKIP
        assert options.unsupported_description_output_path.name == "skipped.json"
        assert options.backend_root.name == "backend"
        return ImportReport(
            dry_run=True,
            legacy_database="legacy_source",
            target_database="new_target",
            phases=[
                PhaseResult(
                    key="manuscripts",
                    status="ok",
                    started_at="2026-06-09T00:00:00+00:00",
                    finished_at="2026-06-09T00:00:01+00:00",
                    rows_planned={"manuscripts_itemimage": 2},
                    rows_imported={},
                )
            ],
            target_row_counts_before={},
            target_row_counts_after={},
        )

    monkeypatch.setattr("commands.migrate_legacy_data.run_import", fake_run_import)

    assert (
        migrate_main(
            [
                "--phase",
                "manuscripts",
                "--unsupported-description-policy",
                "skip",
                "--unsupported-description-output",
                "skipped.json",
                "--backend-root",
                "backend",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    data = json.loads(output)

    assert data["dry_run"] is True
    assert data["phases"][0]["rows_planned"] == {"manuscripts_itemimage": 2}
    assert data["source_profile"] == {}


def test_migrate_legacy_data_cli_passes_publication_author_policy(monkeypatch):
    def fake_run_import(options):
        assert options.publication_author_policy == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK
        assert options.publication_author_username == "anthony"
        return ImportReport(
            dry_run=True,
            legacy_database="legacy_source",
            target_database="new_target",
            phases=[],
            target_row_counts_before={},
            target_row_counts_after={},
        )

    monkeypatch.setattr("commands.migrate_legacy_data.run_import", fake_run_import)

    assert (
        migrate_main(
            [
                "--phase",
                "publications",
                "--publication-author-policy",
                "username-fallback",
                "--publication-author-username",
                "anthony",
            ]
        )
        == 0
    )


def test_migrate_legacy_data_cli_defaults_to_username_fallback_author_policy(monkeypatch):
    def fake_run_import(options):
        assert options.publication_author_policy == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK
        assert options.publication_author_username == "anthony"
        return ImportReport(
            dry_run=True,
            legacy_database="legacy_source",
            target_database="new_target",
            phases=[],
            target_row_counts_before={},
            target_row_counts_after={},
        )

    monkeypatch.setattr("commands.migrate_legacy_data.run_import", fake_run_import)

    assert (
        migrate_main(
            [
                "--phase",
                "publications",
                "--publication-author-username",
                "anthony",
            ]
        )
        == 0
    )


def test_resolve_publication_author_assignments_maps_by_username(monkeypatch):
    def fake_fetch_rows(conn, query, params=None):
        query_text = str(query)
        if "FROM blog_blogpost" in query_text:
            return [{"id": 2, "username": "sbrookes", "post_count": 51}]
        if "FROM auth_user WHERE username = ANY" in query_text:
            return [{"id": 8, "username": "sbrookes"}]
        raise AssertionError(f"Unexpected query: {query_text}")

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)

    assignments, policy, report = resolve_publication_author_assignments(
        object(),
        object(),
        ImportOptions(publication_author_policy=PUBLICATION_AUTHOR_POLICY_USERNAME),
    )

    assert assignments == {2: 8}
    assert policy.mode == PUBLICATION_AUTHOR_POLICY_USERNAME
    assert report["mapped_legacy_author_count"] == 1
    assert report["fallback_legacy_author_count"] == 0


def test_resolve_publication_author_assignments_uses_fallback_for_missing_username(monkeypatch):
    def fake_fetch_rows(conn, query, params=None):
        query_text = str(query)
        if "FROM blog_blogpost" in query_text:
            return [
                {"id": 2, "username": "sbrookes", "post_count": 51},
                {"id": 19, "username": "gnoel", "post_count": 1},
            ]
        if "FROM auth_user WHERE username = ANY" in query_text:
            return [{"id": 8, "username": "sbrookes"}]
        raise AssertionError(f"Unexpected query: {query_text}")

    def fake_optional_scalar(conn, query, params=None):
        query_text = str(query)
        if "SELECT id FROM auth_user WHERE username" in query_text:
            return 10
        if "SELECT username FROM auth_user WHERE id" in query_text:
            return "anthony"
        raise AssertionError(f"Unexpected query: {query_text}")

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.optional_scalar", fake_optional_scalar)

    assignments, policy, report = resolve_publication_author_assignments(
        object(),
        object(),
        ImportOptions(
            publication_author_policy=PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
            publication_author_username="anthony",
        ),
    )

    assert assignments == {2: 8, 19: 10}
    assert policy.mode == PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK
    assert policy.fallback_author_username == "anthony"
    assert report["fallback_legacy_author_count"] == 1


def test_validate_import_options_rejects_unknown_publication_author_policy():
    with pytest.raises(LegacyMigrationImportError, match="Publication author policy"):
        validate_import_options(ImportOptions(publication_author_policy="unknown"))


def test_source_profile_warnings_describe_unsupported_source_shapes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 10,
                "text_only": 2,
                "both_links": 1,
                "neither_link": 3,
                "dangling_historical_item": 4,
            },
            "samples": {},
        },
        "catalogue_number_relationships": {
            "counts": {
                "supported": 8,
                "missing_historical_item": 6,
                "dangling_historical_item": 7,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 5, "sample": []},
    }

    warnings = source_profile_warnings(profile)

    assert len(warnings) == 7
    assert "text-only rows" in warnings[0]
    assert "missing character links" in warnings[-1]


def test_source_profile_blockers_apply_to_selected_phases():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 10,
                "text_only": 2,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 1, "sample": []},
    }

    assert source_profile_blockers(profile, ("image_text",)) == []
    assert len(source_profile_blockers(profile, ("manuscripts",))) == 1
    assert (
        source_profile_blockers(
            profile,
            ("manuscripts",),
            unsupported_description_policy=DESCRIPTION_POLICY_SKIP,
        )
        == []
    )
    assert len(source_profile_blockers(profile, ("symbols",))) == 1
    assert len(source_profile_blockers(profile, ("symbols", "manuscripts"))) == 2
    assert (
        len(
            source_profile_blockers(
                profile,
                ("symbols", "manuscripts"),
                unsupported_description_policy=DESCRIPTION_POLICY_SKIP,
            )
        )
        == 1
    )


def test_source_profile_blockers_reject_invalid_historical_item_types_before_manuscript_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "catalogue_number_relationships": {
            "counts": {
                "supported": 0,
                "missing_historical_item": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "historical_item_types": {"invalid_count": 1},
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
    }

    assert source_profile_blockers(profile, ("symbols",)) == []
    blockers = source_profile_blockers(profile, ("manuscripts",))
    assert len(blockers) == 1
    assert "historical item type values" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert warnings[-1].endswith(": 1")


def test_source_profile_blockers_reject_origins_without_a_place_before_manuscript_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "place_list": {"merged_count": 1, "added_institution_count": 2},
        "origin_place_integrity": {"missing_place_count": 3, "sample": []},
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
    }

    assert source_profile_blockers(profile, ("core_vocabularies", "scribes_hands")) == []
    blockers = source_profile_blockers(profile, ("manuscripts",))
    assert len(blockers) == 1
    assert "neither a place nor an institution" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert len(warnings) == 3
    assert "digipal_place" in warnings[0] and warnings[0].endswith(": 1")
    assert "digipal_institution" in warnings[1] and warnings[1].endswith(": 2")
    assert "digipal_itemorigin" in warnings[2] and warnings[2].endswith(": 3")


def test_origin_place_profile_lists_origins_merged_into_an_earlier_one(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "kept_id" in query:
            return [{"id": 24, "historical_item_id": 429, "place_id": 31, "kept_id": 23}]
        return []

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.scalar", lambda *_args, **_kwargs: 0)

    profile = origin_place_profile(None)

    assert profile["merged_count"] == 1
    assert profile["merged"] == [{"id": 24, "historical_item_id": 429, "place_id": 31, "kept_id": 23}]


def test_origin_place_profile_leaves_origins_without_a_place_out_of_the_merge_list(monkeypatch):
    queries = []

    def fake_fetch_rows(_conn, query, _params=None):
        queries.append(query)
        return []

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.scalar", lambda *_args, **_kwargs: 0)

    origin_place_profile(None)

    merge_query = next(query for query in queries if "kept_id" in query)
    assert "WHERE origins.place_id IS NOT NULL" in merge_query


def test_source_profile_warns_about_merged_origins_without_blocking_manuscripts():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "origin_place_integrity": {"missing_place_count": 0, "sample": [], "merged_count": 2, "merged": []},
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
    }

    assert source_profile_blockers(profile, ("manuscripts",)) == []
    assert source_profile_warnings(profile) == [
        "Legacy digipal_itemorigin contains rows that share a historical item and a place with an earlier row "
        "and are merged into it: 2"
    ]


def test_place_list_profile_lists_place_names_that_clash_once_cut_to_150_characters(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "cut_name" in query:
            return [{"id": 3, "name": "a" * 150 + " north"}, {"id": 4, "name": "A" * 150 + " south"}]
        return []

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)

    profile = place_list_profile(None)

    assert profile["name_clash_count"] == 2
    assert [row["id"] for row in profile["name_clashes"]] == [3, 4]


def test_source_profile_blocks_place_names_that_clash_once_cut_to_150_characters():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "place_list": {"merged_count": 0, "added_institution_count": 0, "name_clash_count": 2, "name_clashes": []},
        "origin_place_integrity": {"missing_place_count": 0, "sample": []},
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
    }

    assert source_profile_blockers(profile, ("manuscripts", "scribes_hands")) == []
    blockers = source_profile_blockers(profile, ("core_vocabularies",))
    assert len(blockers) == 1
    assert "first 150 characters" in blockers[0]
    assert source_profile_warnings(profile) == [
        "Legacy digipal_place or digipal_institution contains place names that are the same, ignoring case, in "
        "their first 150 characters but differ after them: 2"
    ]


def test_source_profile_blockers_reject_invalid_character_types_before_symbol_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
        "character_types": {"invalid_count": 1},
    }

    assert source_profile_blockers(profile, ("manuscripts",)) == []
    blockers = source_profile_blockers(profile, ("symbols",))
    assert len(blockers) == 1
    assert "ontograph type values" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert warnings[-1].endswith(": 1")


def test_source_profile_blockers_reject_invalid_carousel_paths_before_publication_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
        "carousel_image_paths": {"invalid_count": 1},
    }

    assert source_profile_blockers(profile, ("image_text",)) == []
    blockers = source_profile_blockers(profile, ("publications",))
    assert len(blockers) == 1
    assert "cannot be mapped safely" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert warnings[-1].endswith(": 1")
    report = ImportReport(
        dry_run=True,
        legacy_database="legacy_source",
        target_database="target_current",
        phases=[],
        target_row_counts_before={},
        target_row_counts_after={},
        source_profile=profile,
        source_warnings=warnings,
    )
    assert report.status == "warn"


def test_source_profile_blockers_reject_invalid_carousel_titles_before_publication_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
        "carousel_titles": {"invalid_count": 1},
    }

    assert source_profile_blockers(profile, ("image_text",)) == []
    blockers = source_profile_blockers(profile, ("publications",))
    assert len(blockers) == 1
    assert "carousel titles" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert warnings[-1].endswith(": 1")
    report = ImportReport(
        dry_run=True,
        legacy_database="legacy_source",
        target_database="target_current",
        phases=[],
        target_row_counts_before={},
        target_row_counts_after={},
        source_profile=profile,
        source_warnings=warnings,
    )
    assert report.status == "warn"


def test_source_profile_blockers_reject_unknown_publication_statuses_before_publication_writes():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
        "publication_statuses": {"invalid_count": 1},
    }

    assert source_profile_blockers(profile, ("image_text",)) == []
    blockers = source_profile_blockers(profile, ("publications",))
    assert len(blockers) == 1
    assert "blog post status values" in blockers[0]
    warnings = source_profile_warnings(profile)
    assert warnings[-1] == "Legacy blog_blogpost contains unsupported status values: 1"


def test_source_profile_warns_but_does_not_block_on_published_posts_outside_their_window():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 0,
                "text_only": 0,
                "both_links": 0,
                "neither_link": 0,
                "dangling_historical_item": 0,
            },
            "samples": {},
        },
        "allograph_character_integrity": {"missing_character_count": 0, "sample": []},
        "publication_statuses": {"invalid_count": 0, "outside_window_count": 2},
    }

    assert source_profile_blockers(profile, ("publications",)) == []
    assert source_profile_warnings(profile) == [
        "Legacy blog_blogpost contains published posts outside their publish or expiry window, imported as Draft: 2"
    ]


def test_unsupported_description_count_excludes_both_link_rows():
    profile = {
        "description_relationships": {
            "counts": {
                "historical_only": 10,
                "text_only": 2,
                "both_links": 99,
                "neither_link": 3,
                "dangling_historical_item": 4,
            },
            "samples": {},
        }
    }

    assert unsupported_description_count(profile) == 9


def test_unsupported_catalogue_number_count_reports_unmappable_rows():
    profile = {
        "catalogue_number_relationships": {
            "counts": {
                "supported": 10,
                "missing_historical_item": 2,
                "dangling_historical_item": 3,
            },
            "samples": {},
        }
    }

    assert unsupported_catalogue_number_count(profile) == 5


def test_import_report_status_warns_on_source_warnings():
    report = ImportReport(
        dry_run=True,
        legacy_database="legacy_source",
        target_database="new_target",
        phases=[],
        target_row_counts_before={},
        target_row_counts_after={},
        source_warnings=["unsupported source shape"],
    )

    assert report.status == "warn"


def test_import_report_records_policies_and_skipped_rows():
    report = ImportReport(
        dry_run=False,
        legacy_database="legacy_source",
        target_database="new_target",
        phases=[
            PhaseResult(
                key="manuscripts",
                status="warn",
                started_at="2026-06-09T00:00:00+00:00",
                finished_at="2026-06-09T00:00:01+00:00",
                rows_planned={"manuscripts_historicalitemdescription": 10},
                rows_imported={"manuscripts_historicalitemdescription": 8},
                rows_skipped={"digipal_description": 2},
                warnings=["Skipped unsupported digipal_description rows by explicit policy."],
            )
        ],
        target_row_counts_before={},
        target_row_counts_after={},
        import_policies={"unsupported_description_policy": DESCRIPTION_POLICY_SKIP},
        generated_artifacts=[
            {
                "type": "unsupported_digipal_descriptions",
                "path": "reports/import-skipped-descriptions.json",
                "row_count": 2,
            }
        ],
    )

    data = import_report_to_dict(report)

    assert data["status"] == "warn"
    assert data["import_policies"]["unsupported_description_policy"] == "skip"
    assert data["generated_artifacts"][0]["type"] == "unsupported_digipal_descriptions"
    assert data["phases"][0]["rows_skipped"] == {"digipal_description": 2}


def test_default_unsupported_description_output_path_uses_manifest_stem(tmp_path):
    manifest_path = tmp_path / "legacy-migration-import-dry-run.json"

    assert default_unsupported_description_output_path(manifest_path) == (
        tmp_path / "legacy-migration-import-dry-run-skipped-descriptions.json"
    )
    assert default_unsupported_description_output_path(None) is None


def test_default_unsupported_catalogue_number_output_path_uses_manifest_stem(tmp_path):
    manifest_path = tmp_path / "legacy-migration-import-dry-run.json"

    assert default_unsupported_catalogue_number_output_path(manifest_path) == (
        tmp_path / "legacy-migration-import-dry-run-skipped-catalogue-numbers.json"
    )
    assert default_unsupported_catalogue_number_output_path(None) is None


def test_unsupported_description_export_groups_reason_counts():
    rows = [
        {
            "id": 1,
            "historical_item_id": None,
            "text_id": 10,
            "source_id": 6,
            "source_name": "Catalogue",
            "content": "Text-linked description",
            "reason": "text_only",
        },
        {
            "id": 2,
            "historical_item_id": None,
            "text_id": None,
            "source_id": 6,
            "source_name": "Catalogue",
            "content": "Unattached description",
            "reason": "neither_link",
        },
    ]

    data = unsupported_description_export_to_dict(
        legacy_database="legacy_source",
        target_database="target_current",
        generated_at="2026-06-16T00:00:00+00:00",
        rows=rows,
    )

    assert data["row_count"] == 2
    assert data["reason_counts"] == {"text_only": 1, "neither_link": 1}
    assert data["rows"][0]["content"] == "Text-linked description"


def test_unsupported_catalogue_number_export_groups_reason_counts():
    rows = [
        {
            "id": 1,
            "historical_item_id": None,
            "catalogue_id": 6,
            "catalogue_name": "Catalogue",
            "number": "A.1",
            "url": "",
            "reason": "missing_historical_item",
        },
        {
            "id": 2,
            "historical_item_id": 999,
            "catalogue_id": 6,
            "catalogue_name": "Catalogue",
            "number": "A.2",
            "url": "",
            "reason": "dangling_historical_item",
        },
    ]

    data = unsupported_catalogue_number_export_to_dict(
        legacy_database="legacy_source",
        target_database="target_current",
        generated_at="2026-06-17T00:00:00+00:00",
        rows=rows,
    )

    assert data["artifact_type"] == "unsupported_digipal_catalogue_numbers"
    assert data["row_count"] == 2
    assert data["reason_counts"] == {"missing_historical_item": 1, "dangling_historical_item": 1}
    assert data["rows"][0]["number"] == "A.1"


def test_write_unsupported_description_export_writes_json(tmp_path):
    output_path = tmp_path / "skipped.json"

    write_unsupported_description_export(
        output_path,
        legacy_database="legacy_source",
        target_database="target_current",
        rows=[
            {
                "id": 1,
                "historical_item_id": None,
                "text_id": 10,
                "source_id": 6,
                "source_name": "Catalogue",
                "content": "Text-linked description",
                "reason": "text_only",
            }
        ],
    )

    data = json.loads(output_path.read_text(encoding="utf-8"))
    assert data["artifact_type"] == "unsupported_digipal_descriptions"
    assert data["row_count"] == 1


def test_write_unsupported_catalogue_number_export_writes_json(tmp_path):
    output_path = tmp_path / "skipped-catalogue-numbers.json"

    write_unsupported_catalogue_number_export(
        output_path,
        legacy_database="legacy_source",
        target_database="target_current",
        rows=[
            {
                "id": 1,
                "historical_item_id": None,
                "catalogue_id": 6,
                "catalogue_name": "Catalogue",
                "number": "A.1",
                "url": "",
                "reason": "missing_historical_item",
            }
        ],
    )

    data = json.loads(output_path.read_text(encoding="utf-8"))
    assert data["artifact_type"] == "unsupported_digipal_catalogue_numbers"
    assert data["row_count"] == 1


def test_audit_failure_summary_includes_failed_mapping_counts():
    summary = audit_failure_summary(
        {
            "mappings": [
                {
                    "key": "historical_item_descriptions",
                    "status": "fail",
                    "id_comparison": {
                        "unexpected_missing_count": 356,
                        "unexpected_extra_count": 0,
                    },
                }
            ],
            "checks": [
                {
                    "key": "annotation_shape",
                    "status": "fail",
                    "summary": "Some annotations are missing links.",
                }
            ],
        }
    )

    assert "historical_item_descriptions" in summary
    assert "unexpected missing: 356" in summary
    assert "annotation_shape" in summary


def test_assign_hand_display_orders_numbers_each_part_like_backend_migration():
    from migration_toolkit.importer import assign_hand_display_orders

    hands = [
        {"id": 3, "item_part_id": 10, "num": 2, "name": "B"},
        {"id": 1, "item_part_id": 10, "num": 1, "name": "Z"},
        {"id": 2, "item_part_id": 10, "num": 1, "name": "A"},
        {"id": 4, "item_part_id": 11, "num": 5, "name": "Only"},
    ]
    assign_hand_display_orders(hands)
    assert {h["id"]: h["display_order"] for h in hands} == {2: 1, 1: 2, 3: 3, 4: 1}


def test_import_pages_leaves_a_non_list_section_order_alone(monkeypatch):
    monkeypatch.setattr("migration_toolkit.importer.legacy_pages_plan", lambda *_args: plan_pages([]))
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", lambda _conn, _query, rows: len(list(rows)))
    monkeypatch.setattr("migration_toolkit.importer.optional_scalar", lambda *_args: json.dumps({"about": 1}))
    ctx = ImportContext(
        legacy_conn=None,
        target_conn=None,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )

    assert import_pages(ctx)["common_appsettings"] == 0
    assert "is not a list" in ctx.phase_warnings[0]


def test_the_dates_phase_runs_after_hands_and_never_needs_an_empty_target():
    assert PHASE_ORDER.index("dates") == PHASE_ORDER.index("scribes_hands") + 1
    assert PHASE_TARGET_TABLES["dates"] == ()
    assert {"manuscripts_historicalitemprobabledate", "scribes_handprobabledate"} <= REQUIRED_TARGET_TABLES
    assert {"digipal_historicalitemdate", "digipal_reference", "digipal_scribe"} <= REQUIRED_LEGACY_TABLES
    assert expand_phases(("dates",)) == ("dates",)


def test_import_manuscripts_leaves_the_item_date_to_the_dates_phase(monkeypatch):
    def fake_fetch_rows(_conn, query, _params=None):
        if "hair.label AS hair_type" in query:
            return [{"id": 1, "type": "Charter", "format_id": None, "language": None, "hair_type": None}]
        return []

    inserted = {}

    def fake_insert_rows(_conn, query, rows):
        table = query.split("INSERT INTO ", 1)[1].split()[0]
        inserted[table] = (query, list(rows))
        return len(rows)

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.insert_rows", fake_insert_rows)
    monkeypatch.setattr("migration_toolkit.importer.scalar", lambda *_args, **_kwargs: 0)

    import_manuscripts(
        ImportContext(
            legacy_conn=None,
            target_conn=None,
            options=ImportOptions(),
            backend_contract=BackendContract(
                historical_item_type_labels=("Charter",),
                historical_item_type_values=frozenset({"charter"}),
                source="test",
            ),
        )
    )

    query, rows = inserted["manuscripts_historicalitem"]
    assert "date_id" not in query
    assert rows == [{"id": 1, "type": "charter", "format_id": None, "language": None, "hair_type": None}]


class _RecordingCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, params=None):
        self.conn.statements.append((" ".join(query.split()), params))

    def executemany(self, query, params):
        self.conn.statements.append((" ".join(query.split()), list(params)))

    def fetchone(self):
        self.conn.next_id += 1
        return (self.conn.next_id,)


class _RecordingConnection:
    def __init__(self):
        self.statements = []
        self.next_id = 500

    def cursor(self, row_factory=None):
        return _RecordingCursor(self)


def test_apply_date_writes_fills_only_empty_fields_of_the_fixed_tables(monkeypatch):
    conn = _RecordingConnection()
    resets = []
    monkeypatch.setattr("migration_toolkit.importer.reset_sequences", lambda _conn, tables: resets.append(tables))
    writes = DateWrites(
        new_dates={"803": FreeDate("803", (803, 803))},
        item_dates={1: "803", 2: 5},
        item_notes={3: "Date in v2: before 1096"},
        item_links=[(2, "803")],
        item_unlinks=[(1, 7), (2, 9)],
        hand_notes={8: "Saec. x2 (Ker 1957)"},
        hand_links=[(8, 5)],
        scribe_periods={4: "803"},
    )

    counts = apply_date_writes(conn, writes)

    assert resets == [("common_date",)]
    assert conn.statements == [
        ("INSERT INTO common_date (date, min_weight, max_weight) VALUES (%s, %s, %s) RETURNING id", ("803", 803, 803)),
        ("UPDATE manuscripts_historicalitem SET date_id = %s WHERE id = %s AND date_id IS NULL", [(501, 1), (5, 2)]),
        (
            "DELETE FROM manuscripts_historicalitemprobabledate p USING manuscripts_historicalitem i "
            "WHERE p.historical_item_id = %s AND p.date_id = %s AND i.id = p.historical_item_id AND i.date_id = %s",
            [(1, 7, 501), (2, 9, 5)],
        ),
        (
            "UPDATE manuscripts_historicalitem SET dating_notes = %s WHERE id = %s AND coalesce(dating_notes, '') = ''",
            [("Date in v2: before 1096", 3)],
        ),
        (
            "INSERT INTO manuscripts_historicalitemprobabledate (historical_item_id, date_id) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            [(2, 501)],
        ),
        (
            "UPDATE scribes_hand SET dating_notes = %s WHERE id = %s AND coalesce(dating_notes, '') = ''",
            [("Saec. x2 (Ker 1957)", 8)],
        ),
        (
            "INSERT INTO scribes_handprobabledate (hand_id, date_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [(8, 5)],
        ),
        ("UPDATE scribes_scribe SET period_id = %s WHERE id = %s AND period_id IS NULL", [(501, 4)]),
    ]
    assert counts == {
        "common_date": 1,
        "manuscripts_historicalitem": 3,
        "manuscripts_historicalitemprobabledate": 1,
        "scribes_hand": 1,
        "scribes_handprobabledate": 1,
        "scribes_scribe": 1,
    }


def test_import_dates_reads_the_target_and_warns_about_missing_rows(monkeypatch):
    target_rows = {
        "FROM common_date": [{"id": 5, "date": "Saec. x2"}],
        "FROM manuscripts_historicalitem": [{"id": 1, "date_id": None, "dating_notes": ""}],
        "FROM scribes_hand": [{"id": 8, "date_id": None, "dating_notes": "Typed by an editor."}],
        "FROM scribes_scribe": [],
        "FROM manuscripts_historicalitemprobabledate": [],
        "FROM scribes_handprobabledate": [{"owner_id": 8, "date_id": 5}],
    }

    def fake_fetch_rows(_conn, query, _params=None):
        return next(rows for marker, rows in target_rows.items() if query.rstrip().endswith(marker.split()[-1]))

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    ctx = ImportContext(
        legacy_conn=None,
        target_conn=_RecordingConnection(),
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )
    ctx.dates_plan = plan_dates(
        {5: LegacyDate(5, "Saec. x2", (950, 1000))},
        [{"id": 1, "date": "s. x2", "date_sort": None}, {"id": 2, "date": "803", "date_sort": None}],
        [],
        [],
        [{"id": 8, "assigned_date_id": None}],
        [{"id": 1, "hand_id": 8, "date_id": 5, "date_description": "Saec. x2", "evidence": "", "reference": "Ker"}],
        [{"id": 4, "date": "803"}],
    )

    counts = import_dates(ctx)

    assert counts["manuscripts_historicalitem"] == 1
    assert counts["scribes_hand"] == 0
    assert counts["scribes_handprobabledate"] == 0
    assert ctx.target_conn.statements == [
        ("UPDATE manuscripts_historicalitem SET date_id = %s WHERE id = %s AND date_id IS NULL", [(5, 1)])
    ]
    assert ctx.phase_warnings == [
        "Dates phase skipped 1 items that are not in the target database.",
        "Dates phase skipped 1 scribes that are not in the target database.",
    ]


def test_import_dates_warns_about_the_probable_links_it_removes(monkeypatch):
    target_rows = {
        "FROM common_date": [{"id": 5, "date": "Saec. x2"}],
        "FROM manuscripts_historicalitem": [{"id": 1, "date_id": None, "dating_notes": ""}],
        "FROM scribes_hand": [],
        "FROM scribes_scribe": [],
        "FROM manuscripts_historicalitemprobabledate": [{"owner_id": 1, "date_id": 5}],
        "FROM scribes_handprobabledate": [],
    }

    def fake_fetch_rows(_conn, query, _params=None):
        return next(rows for marker, rows in target_rows.items() if query.rstrip().endswith(marker.split()[-1]))

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    ctx = ImportContext(
        legacy_conn=None,
        target_conn=_RecordingConnection(),
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )
    ctx.dates_plan = plan_dates(
        {5: LegacyDate(5, "Saec. x2", (950, 1000))},
        [{"id": 1, "date": "Saec. x2", "date_sort": None}],
        [],
        [],
        [],
        [],
        [],
    )

    counts = import_dates(ctx)

    assert counts["manuscripts_historicalitemprobabledate"] == 0
    assert ctx.phase_warnings == ["Dates phase removed 1 probable dates that are now their item's date."]


def test_write_dates_export_lists_each_planned_record_and_its_rule(tmp_path):
    plan = plan_dates(
        {1: LegacyDate(1, "Saec. xi1", (1000, 1050)), 5: LegacyDate(5, "Saec. x2", (950, 1000))},
        [{"id": 1, "date": "803", "date_sort": None}],
        [],
        [
            {
                "id": 1,
                "historical_item_id": 1,
                "date_id": 5,
                "evidence": "Script",
                "dubitable": True,
                "addition": False,
                "vernacular": False,
            }
        ],
        [{"id": 8, "assigned_date_id": 1}],
        [{"id": 1, "hand_id": 8, "date_id": 5, "date_description": "", "evidence": "", "reference": "Ker 1957"}],
        [{"id": 4, "date": "1020s/1030s"}],
    )
    path = tmp_path / "run-dates.csv"

    artifact = write_dates_export(path, plan)

    assert path.read_text(encoding="utf-8").splitlines() == [
        "record,id,rule,date,probable_dates,dating_notes",
        "item,1,free text,803,Saec. x2,Saec. x2 (doubtful): Script",
        "hand,8,hand date unchanged,,Saec. x2,Saec. x2 (Ker 1957)",
        "scribe,4,unread free text,,,Date in v2: 1020s/1030s",
    ]
    assert artifact == {
        "artifact_type": "legacy_dates_plan",
        "row_count": 3,
        "reason_counts": {"item: free text": 1, "hand: hand date unchanged": 1, "scribe: unread free text": 1},
    }
    assert default_dates_output_path(tmp_path / "run.json") == tmp_path / "run-dates.csv"
    assert default_dates_output_path(None) is None


def test_the_texts_phase_runs_after_dates_and_copies_both_legacy_tables():
    assert PHASE_ORDER.index("texts") == PHASE_ORDER.index("dates") + 1
    assert PHASE_TARGET_TABLES["texts"] == ()
    assert {"manuscripts_text", "manuscripts_textitempart"} <= REQUIRED_TARGET_TABLES
    assert {"manuscripts_text", "manuscripts_textitempart"} <= set(TARGET_DOMAIN_TABLES)
    assert {"digipal_text", "digipal_textitempart"} <= REQUIRED_LEGACY_TABLES
    assert "FROM digipal_text" in SOURCE_COUNT_SQL["texts"]["manuscripts_text"]
    assert "FROM digipal_textitempart" in SOURCE_COUNT_SQL["texts"]["manuscripts_textitempart"]


def test_apply_text_writes_keeps_ids_fills_only_empty_fields_and_resets_the_sequences(monkeypatch):
    reset = []
    monkeypatch.setattr("migration_toolkit.importer.reset_sequences", lambda _conn, tables: reset.append(tables))
    conn = _RecordingConnection()
    writes = TextWrites(
        new_dates={"1053x1066": FreeDate("1053x1066", (1053, 1066))},
        new_texts=[(1, "charter S. 2", "1053x1066", ""), (3, "charter S. 3", None, "Date in v2: Unknown")],
        text_dates={2: 7},
        text_notes={2: "Date in v2: undated", 4: "Date in v2: Unknown"},
        new_links=[(11, 1, 5, 9, "fol. 2r")],
        link_copy_dates={10: "1053x1066"},
        link_loci={12: "fol. 3v"},
    )

    counts = apply_text_writes(conn, writes)

    assert conn.statements == [
        (
            "INSERT INTO common_date (date, min_weight, max_weight) VALUES (%s, %s, %s) RETURNING id",
            ("1053x1066", 1053, 1066),
        ),
        (
            "INSERT INTO manuscripts_text (id, name, date_id, dating_notes) VALUES (%s, %s, %s, %s)",
            [(1, "charter S. 2", 501, ""), (3, "charter S. 3", None, "Date in v2: Unknown")],
        ),
        ("UPDATE manuscripts_text SET date_id = %s WHERE id = %s AND date_id IS NULL", [(7, 2)]),
        (
            "UPDATE manuscripts_text SET dating_notes = %s WHERE id = %s AND dating_notes = ''",
            [("Date in v2: undated", 2), ("Date in v2: Unknown", 4)],
        ),
        (
            "INSERT INTO manuscripts_textitempart (id, text_id, item_part_id, copy_date_id, locus) "
            "VALUES (%s, %s, %s, %s, %s)",
            [(11, 1, 5, 9, "fol. 2r")],
        ),
        (
            "UPDATE manuscripts_textitempart SET copy_date_id = %s WHERE id = %s AND copy_date_id IS NULL",
            [(501, 10)],
        ),
        ("UPDATE manuscripts_textitempart SET locus = %s WHERE id = %s AND locus = ''", [("fol. 3v", 12)]),
    ]
    assert reset == [("common_date",), ("manuscripts_text", "manuscripts_textitempart")]
    assert counts == {"common_date": 1, "manuscripts_text": 4, "manuscripts_textitempart": 3}


def test_import_texts_warns_about_skipped_rows(monkeypatch):
    target_rows = {
        "FROM common_date": [],
        "FROM manuscripts_text": [{"id": 1, "name": "Another text", "date_id": None, "dating_notes": ""}],
        "FROM manuscripts_textitempart": [],
        "FROM manuscripts_itempart": [{"id": 5}],
    }

    def fake_fetch_rows(_conn, query, _params=None):
        return target_rows[next(marker for marker in target_rows if query.endswith(marker.split()[-1]))]

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.reset_sequences", lambda *_args: 0)
    ctx = ImportContext(
        legacy_conn=None,
        target_conn=_RecordingConnection(),
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )
    ctx.texts_plan = plan_texts(
        ["Easter term"],
        [
            {"id": 1, "name": "charter S. 1", "date": None, "date_sort": None},
            {"id": 2, "name": "charter S. 2", "date": "Easter term", "date_sort": None},
        ],
        [
            {"id": 10, "text_id": 1, "item_part_id": 5, "date": None, "locus": None},
            {"id": 11, "text_id": 2, "item_part_id": 6, "date": None, "locus": None},
        ],
    )

    counts = import_texts(ctx)

    assert counts == {"common_date": 0, "manuscripts_text": 1, "manuscripts_textitempart": 0}
    assert ctx.phase_warnings == [
        "Texts phase skipped 1 texts whose id or name another text already uses in the target database.",
        "Texts phase skipped 1 text links whose id or item part and text another link already uses, or whose "
        "text was skipped.",
        "Texts phase skipped 1 text links whose item part is not in the target database.",
        "Texts phase skipped 1 dates that are not in the target database.",
    ]


def test_import_texts_writes_unread_text_dates_into_empty_dating_notes(monkeypatch):
    target_rows = {
        "FROM common_date": [],
        "FROM manuscripts_text": [
            {"id": 1, "name": "charter S. 1", "date_id": None, "dating_notes": ""},
            {"id": 2, "name": "charter S. 2", "date_id": None, "dating_notes": "Typed by an editor."},
        ],
        "FROM manuscripts_textitempart": [],
        "FROM manuscripts_itempart": [{"id": 5}],
    }

    def fake_fetch_rows(_conn, query, _params=None):
        return target_rows[next(marker for marker in target_rows if query.endswith(marker.split()[-1]))]

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.reset_sequences", lambda *_args: 0)
    conn = _RecordingConnection()
    ctx = ImportContext(
        legacy_conn=None,
        target_conn=conn,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )
    ctx.texts_plan = plan_texts(
        [],
        [
            {"id": 1, "name": "charter S. 1", "date": "Unknown", "date_sort": None},
            {"id": 2, "name": "charter S. 2", "date": "Unknown", "date_sort": None},
            {"id": 3, "name": "charter S. 3", "date": "undated", "date_sort": None},
        ],
        [{"id": 10, "text_id": 3, "item_part_id": 5, "date": "undated", "locus": None}],
    )

    counts = import_texts(ctx)

    assert conn.statements == [
        (
            "INSERT INTO manuscripts_text (id, name, date_id, dating_notes) VALUES (%s, %s, %s, %s)",
            [(3, "charter S. 3", None, "Date in v2: undated")],
        ),
        (
            "UPDATE manuscripts_text SET dating_notes = %s WHERE id = %s AND dating_notes = ''",
            [("Date in v2: Unknown", 1)],
        ),
        (
            "INSERT INTO manuscripts_textitempart (id, text_id, item_part_id, copy_date_id, locus) "
            "VALUES (%s, %s, %s, %s, %s)",
            [(10, 3, 5, None, "")],
        ),
    ]
    assert counts == {"common_date": 0, "manuscripts_text": 2, "manuscripts_textitempart": 1}


def test_texts_plan_warnings_count_the_text_and_copy_dates_left_empty():
    plan = plan_texts(
        ["Saec. xi1"],
        [{"id": 1, "name": "charter S. 1", "date": "Unknown", "date_sort": None}],
        [
            {"id": 10, "text_id": 1, "item_part_id": 5, "date": "undated", "locus": None},
            {"id": 11, "text_id": 1, "item_part_id": 6, "date": "s. xi1", "locus": None},
        ],
    )

    assert texts_plan_warnings(plan) == [
        "Texts phase leaves 1 text dates empty because they are undated or have no readable years: Unknown",
        "Texts phase leaves 1 copy dates empty because they are undated or have no readable years: undated",
    ]


def test_restricted_images_are_reported_as_a_warning(monkeypatch):
    rows = [{"repository_id": 4, "repository": "BL", "permission": "private", "image_count": 2, "image_ids": "7,9"}]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args: rows)

    assert restricted_image_profile(None) == {"count": 2, "by_repository": rows}

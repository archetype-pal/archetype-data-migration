from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from migration_toolkit.audit import AuditReport, report_to_dict

PROCEDURE_VERSION = "2026-10-20"


@dataclass(frozen=True)
class SafetyGate:
    key: str
    title: str
    rule: str
    evidence: str


@dataclass(frozen=True)
class MigrationPhase:
    key: str
    title: str
    objective: str
    source_tables: tuple[str, ...]
    target_tables: tuple[str, ...]
    importer_contract: tuple[str, ...]
    validation: tuple[str, ...]
    rollback: str


SAFETY_GATES: tuple[SafetyGate, ...] = (
    SafetyGate(
        key="compose_only",
        title="Run through Docker Compose",
        rule="Run backend migration commands in the Compose API container, not host Python.",
        evidence="Command log shows docker compose run/exec for every DB operation.",
    ),
    SafetyGate(
        key="backups_required",
        title="Backups before writes",
        rule="Create verified custom-format dumps of legacy and target databases before any write importer runs.",
        evidence="Manifest records dump filenames, checksums, sizes, and storage location.",
    ),
    SafetyGate(
        key="separate_databases",
        title="Refuse same source and target",
        rule="The legacy URL and target URL must resolve to different database names.",
        evidence="Preflight/audit exits before import when the names match.",
    ),
    SafetyGate(
        key="audit_gate",
        title="Read-only audit gate",
        rule=(
            "Run audit_legacy_migration before and after import. An empty-target baseline normally fails for "
            "missing target rows; after import, fail is a blocker and warnings require sign-off."
        ),
        evidence="Manifest stores baseline and post-import audit paths, statuses, and accepted warnings.",
    ),
    SafetyGate(
        key="backend_contract",
        title="Backend contract recorded",
        rule="Audit and import commands must record the backend choice contract used for target values.",
        evidence="Audit/import report includes backend_contract.source and historical item type values.",
    ),
    SafetyGate(
        key="empty_target_default",
        title="Empty target by default",
        rule="Run the write importer only against a freshly migrated target DB unless explicitly approved.",
        evidence="Preflight row-count report is attached to the manifest.",
    ),
    SafetyGate(
        key="disposable_reset_only",
        title="Guarded disposable reset",
        rule="Recreate whole disposable trial databases instead of deleting target tables by hand.",
        evidence="Reset report records the disposable database name, confirmation, and follow-up migration steps.",
    ),
    SafetyGate(
        key="author_policy",
        title="Publication author policy",
        rule=(
            "Do not map publication authors by legacy numeric id unless target ids intentionally match. "
            "Prefer username mapping or username mapping with explicit fallback."
        ),
        evidence="Manifest records the chosen author policy and sample resolved posts.",
    ),
    SafetyGate(
        key="description_policy",
        title="Unsupported description policy",
        rule=(
            "Treat text-only, unattached, or dangling legacy descriptions as explicit migration policy decisions. "
            "Do not skip them unless the skipped rows are reviewed and recorded."
        ),
        evidence=(
            "Import report records source_profile counts, the selected unsupported-description policy, "
            "and skipped rows."
        ),
    ),
    SafetyGate(
        key="catalogue_number_policy",
        title="Unsupported catalogue number policy",
        rule=(
            "Treat catalogue numbers without an existing historical item as unmappable to target CatalogueNumber. "
            "Do not lose them silently."
        ),
        evidence=(
            "Import report records source_profile counts and skipped catalogue rows; with --manifest, a "
            "*-skipped-catalogue-numbers.json quarantine artifact is written."
        ),
    ),
    SafetyGate(
        key="phase_transactions",
        title="Transaction per phase",
        rule="Each import phase must be atomic and independently auditable.",
        evidence="Manifest records phase start/end time, status, row counts, and rollback reference.",
    ),
    SafetyGate(
        key="sequence_reset",
        title="Reset sequences after explicit ids",
        rule="Run sequence synchronization after id-preserving imports and before application writes resume.",
        evidence="Manifest records just sync-sequences output or equivalent SQL result.",
    ),
    SafetyGate(
        key="target_only_policy",
        title="Target-only data is not legacy data",
        rule=(
            "Create current-only workflow/product rows only from current-system sources, "
            "never by guessing legacy source data."
        ),
        evidence="Manifest records skipped target-only tables or the approved current-system source for each.",
    ),
)


MIGRATION_PHASES: tuple[MigrationPhase, ...] = (
    MigrationPhase(
        key="00_preflight",
        title="Preflight",
        objective="Confirm environment, database URLs, schema state, table availability, and target readiness.",
        source_tables=("legacy source public schema",),
        target_tables=("Django migration table", "current public schema"),
        importer_contract=(
            "Verify legacy and target URLs are present and point to different databases.",
            "Run and preserve the read-only baseline audit before any write step.",
            "Profile source-specific optional relationships and data-quality cases before execution.",
            "Collect target migration state and current domain row counts.",
            "Stop if the target is non-empty unless an explicit audit/update mode is approved.",
            "For repeat trials, recreate only explicitly named disposable target databases.",
        ),
        validation=(
            "audit_legacy_migration completes and its expected empty-target failures are understood.",
            "showmigrations reports all expected target migrations applied.",
            "Manifest contains operator, environment, source dump, target dump, and approval fields.",
        ),
        rollback="No rollback needed; this phase must be read-only.",
    ),
    MigrationPhase(
        key="01_backups",
        title="Backups And Restore Point",
        objective="Create restorable source and target snapshots before trial or production imports.",
        source_tables=("legacy source database",),
        target_tables=("target database",),
        importer_contract=(
            "Create pg_dump custom-format dumps for legacy and target databases.",
            "Record sha256 checksums and byte sizes in the manifest.",
            "Store dumps outside the live Postgres Docker volume.",
        ),
        validation=(
            "pg_restore --list succeeds for every dump.",
            "Checksums in the manifest match the stored files.",
        ),
        rollback="Restore the target dump with pg_restore after dropping/recreating the target DB.",
    ),
    MigrationPhase(
        key="02_users_authors",
        title="Users And Publication Authors",
        objective="Define the identity policy required before publication rows can be imported safely.",
        source_tables=("auth_user", "blog_blogpost"),
        target_tables=("auth_user", "publications_publication"),
        importer_contract=(
            "Map legacy users by username first.",
            "Use one explicit fallback target author only for missing usernames, unless the migration owner approves "
            "assigning every publication to one fallback author.",
            "Prefer legacy-id publication author mapping after an explicit auth_user id reconciliation: move "
            "colliding current/seeded users to unused ids, update their current target foreign keys, then restore "
            "legacy auth_user ids before importing publication rows.",
            "Do not rely on numeric legacy auth_user ids in a fresh target unless target ids intentionally match.",
            "Record original legacy usernames where the fallback author is used.",
            "Run post-import audit with the same publication author policy selected for import.",
        ),
        validation=(
            "Publication author audit warning is either eliminated or explicitly accepted.",
            "Sample migrated publication authors resolve to expected target users.",
            "When current users are moved aside, their target-only references such as auth tokens and worksets "
            "still point to the moved current user ids.",
        ),
        rollback="Delete imported publications for the phase or restore the target backup.",
    ),
    MigrationPhase(
        key="03_core_vocabularies",
        title="Core Vocabularies",
        objective="Import stable shared vocabularies before dependent manuscript rows.",
        source_tables=(
            "digipal_date",
            "digipal_place",
            "digipal_institution",
            "digipal_format",
            "digipal_source",
            "digipal_repository",
        ),
        target_tables=(
            "common_date",
            "common_place",
            "manuscripts_itemformat",
            "manuscripts_bibliographicsource",
            "manuscripts_repository",
        ),
        importer_contract=(
            "Preserve ids where the audit says ids are preserved.",
            "Keep target-only date seed rows documented and do not overwrite them.",
            "Keep the years each legacy date stored; read years from its label when none are stored, or only a "
            "placeholder (0 to 0, or -5000 or 5000 for an open end).",
            "Merge places that share a name, ignoring case, into the first one and list them in "
            "source_profile.place_list.",
            "Block the import when two place names are the same, ignoring case, in their first 150 characters but "
            "differ after them, because names are cut to 150 characters; list them in source_profile.place_list.",
            "Apply repository label/type/place transformations explicitly.",
            "Link each repository to its place, through the merged place ids.",
            "Import each repository's copyright notice in the copyright_notices phase, as text with the address of "
            "each link; a Creative Commons or rightsstatements.org address goes into rights_statement.",
            "On a target imported before its notices were, run the copyright_notices phase on its own: it fills in "
            "repositories that have none and leaves the others.",
            "List the images the legacy site did not show in full to visitors in source_profile.restricted_images; "
            "the target shows every image it has a file for, so decide on them before copying image files.",
            "Add each institution used as a scriptorium, or by an origin without a place, that has no place of the "
            "same name to the place list after the legacy place ids, and list them in source_profile.place_list.",
        ),
        validation=(
            "Audit mappings for dates, places, item formats, sources, and repositories match accepted warnings.",
            "Foreign key lookups used by manuscript phases resolve.",
        ),
        rollback="Delete rows imported by this phase after dependent phases are rolled back, or restore backup.",
    ),
    MigrationPhase(
        key="04_symbols",
        title="Symbol Structure",
        objective="Import characters, allographs, components, features, and positions before graph annotations.",
        source_tables=(
            "digipal_character",
            "digipal_characterform",
            "digipal_ontograph",
            "digipal_ontographtype",
            "digipal_allograph",
            "digipal_component",
            "digipal_feature",
            "digipal_aspect",
        ),
        target_tables=(
            "symbols_structure_character",
            "symbols_structure_allograph",
            "symbols_structure_component",
            "symbols_structure_feature",
            "symbols_structure_position",
        ),
        importer_contract=(
            "Preserve ids for direct vocabularies.",
            "Map Character.type from digipal_character.ontograph_id through digipal_ontograph.ontograph_type_id "
            "to digipal_ontographtype.name, then to a backend character type; digipal_characterform.name only "
            "decides whether a letter is majuscule or minuscule. Do not infer it from ontograph name.",
            "Create symbol placeholder rows only when a source-specific policy requires them.",
            "Skip known stale/duplicate rows only when listed in the accepted audit warnings.",
        ),
        validation=(
            "Unique allograph/component/position constraints pass.",
            "Every Character.type value matches the mapped digipal_ontographtype.name by preserved character id.",
            "Audit mappings for symbol tables are ok or match accepted warnings.",
        ),
        rollback="Delete symbol rows only before annotations are imported, or restore backup.",
    ),
    MigrationPhase(
        key="05_manuscripts",
        title="Manuscripts And Images",
        objective="Import manuscript hierarchy and IIIF-backed item images.",
        source_tables=(
            "digipal_currentitem",
            "digipal_historicalitem",
            "digipal_historicalitemtype",
            "digipal_description",
            "digipal_cataloguenumber",
            "digipal_itemorigin",
            "digipal_place",
            "digipal_institution",
            "digipal_itempart",
            "digipal_itempartitem",
            "digipal_image",
        ),
        target_tables=(
            "manuscripts_currentitem",
            "manuscripts_historicalitem",
            "manuscripts_historicalitemdescription",
            "manuscripts_cataloguenumber",
            "manuscripts_historicalitemorigin",
            "manuscripts_itempart",
            "manuscripts_msdescarea",
            "manuscripts_itemimage",
        ),
        importer_contract=(
            "Preserve ids for current items, historical items, descriptions, catalogue numbers, "
            "item parts, and images.",
            "Map HistoricalItem.type only to current backend choices agreement, charter, and letter; block legacy "
            "types such as Brieve, Settlement, and Notification until an explicit mapping or source correction "
            "is approved.",
            "Fail on unsupported digipal_description relationships unless an explicit skip policy is approved.",
            "Treat manuscripts_msdescarea as target-only schema tracking unless an explicit msDesc seed policy is "
            "approved.",
            "Import each origin with its evidence and dubitable flag; its place is the legacy place, through the "
            "merged place ids, or the place that has its institution's name.",
            "Merge origins of one historical item that land on the same place into the lowest id, which joins "
            "their distinct evidence and is dubitable when any of them was; the dry run lists the merged ids.",
            "Block the import when an origin has neither a place nor an institution.",
            "Create the documented -1 item-part placeholder only if needed.",
            "Validate shortened shelfmark/current locus fields before insert.",
            "Leave each historical item's date to the dates phase.",
        ),
        validation=(
            "All manuscript foreign keys are valid.",
            "Every HistoricalItem.type value uses the current backend choices agreement, charter, or letter.",
            "Item image counts match the audit.",
            "Sample IIIF image paths resolve in the application.",
        ),
        rollback="Delete imported manuscript rows in reverse dependency order or restore target backup.",
    ),
    MigrationPhase(
        key="06_scribes_hands",
        title="Scribes And Hands",
        objective="Import scribes, hands, and image-hand links after item parts and images exist.",
        source_tables=(
            "digipal_scribe",
            "digipal_place",
            "digipal_institution",
            "digipal_script",
            "digipal_hand",
            "digipal_hand_images",
        ),
        target_tables=(
            "scribes_scribe",
            "scribes_script",
            "scribes_hand",
            "scribes_hand_item_part_images",
        ),
        importer_contract=(
            "Preserve ids for scribes, scripts, hands, and hand-image links.",
            "Create documented placeholder scribe -1 only if needed.",
            "Set each hand's display_order to its position in its item part, by legacy num, then name ignoring "
            "case, then id.",
            "Link each hand to its assigned place, through the merged place ids.",
            "Link each scribe to the place that has its scriptorium's name.",
        ),
        validation=(
            "Hand ordering works for sampled item parts.",
            "Audit mappings for scribes, hands, and hand-image links match accepted warnings.",
        ),
        rollback="Delete hand-image links, hands, and scribes for the phase or restore backup.",
    ),
    MigrationPhase(
        key="07_dates",
        title="Dates",
        objective="Fill item, hand, and scribe dates, probable dates, and dating notes from legacy date data.",
        source_tables=(
            "digipal_date",
            "digipal_historicalitem",
            "digipal_dateevidence",
            "digipal_historicalitemdate",
            "digipal_hand",
            "digipal_reference",
            "digipal_scribe",
        ),
        target_tables=(
            "common_date",
            "manuscripts_historicalitem",
            "manuscripts_historicalitemprobabledate",
            "scribes_hand",
            "scribes_handprobabledate",
            "scribes_scribe",
        ),
        importer_contract=(
            "Fill only empty fields and missing rows, matched by legacy ids, so a second run writes nothing and the "
            "phase can fill a database imported before.",
            "Set each historical item's date from its first firm item evidence row, else the legacy free text date, "
            "else its first linked item date that is neither doubtful nor an addition.",
            "Make the item's other evidence dates and its other linked dates that are not additions its probable "
            "dates, never repeating the item's date.",
            "Keep each hand's date as the hands phase copied it, and make its other evidence dates probable dates.",
            "Set each scribe's period from the legacy free text date.",
            "Match a free text date to an existing date by its label, ignoring case, spacing, and the short forms of "
            "saeculum, or create a date that keeps the label and the years read from it.",
            "Never set a date labelled undated, or a free text date without readable years; keep its words in the "
            "dating notes.",
            "Write evidence texts, flags, additions, sources, and labels left out into the dating notes of items, "
            "hands, and scribes that have none.",
            "Write the plan, with the rule behind each date, next to the manifest as <manifest>-dates.csv, on dry "
            "runs too.",
        ),
        validation=(
            "A second run of the phase writes no rows.",
            "Sampled items, hands, and scribes show the dates and notes the CSV plan lists.",
            "The dates audit mapping lists only dates created from free text as new target ids.",
        ),
        rollback="Restore the target backup; the phase only fills empty fields, so it can run again after a fix.",
    ),
    MigrationPhase(
        key="08_texts",
        title="Texts",
        objective="Import legacy texts and the links that place them in item parts, with their text and copy dates.",
        source_tables=("digipal_text", "digipal_textitempart", "digipal_date"),
        target_tables=("manuscripts_text", "manuscripts_textitempart", "common_date"),
        importer_contract=(
            "Preserve ids for texts and text links.",
            "Fill only empty fields and missing rows, so a second run writes nothing and the phase can fill a database "
            "imported before.",
            "Match or create the text date from the legacy free text date, and the copy date from the link's date, the "
            "way the dates phase does; leave a date that is undated or has no readable years empty and count it in "
            "the phase warnings.",
            'Write the words of a text date left empty into the text\'s dating notes as "Date in v2: <label>", only '
            "when the notes are empty; a copy date left empty has no notes to go to.",
            "Skip, with a warning, a text whose id or name another target text already uses, a link whose id or item "
            "part and text another link already uses, and a link whose item part is missing.",
            "Reset the text and text link id sequences after inserting.",
        ),
        validation=(
            "Audit mappings for texts and text links match accepted warnings.",
            "A second run of the phase writes no rows.",
        ),
        rollback="Delete the text links, then the texts, or restore the target backup.",
    ),
    MigrationPhase(
        key="09_hand_descriptions",
        title="Hand Descriptions And Notes",
        objective="Import sourced hand descriptions and keep hand notes staff only, after hands and sources exist.",
        source_tables=("digipal_handdescription", "digipal_hand", "digipal_source"),
        target_tables=("scribes_handdescription", "scribes_hand"),
        importer_contract=(
            "Preserve ids, hands, and sources for hand descriptions.",
            "Convert v2 data-dpt markup to plain HTML: characters bold italic, foreign words and titles italic, "
            "superscripts and small caps kept, inline notes as numbered endnotes, and v2 hand and manuscript "
            "references as links to /hands/<id> and /manuscripts/<id>.",
            "Put a legacy description label on top of its content.",
            "Write display notes, internal notes, and comments only to the hand's staff only internal_note, each "
            "with its prefix, never to public descriptions.",
            "Fill only: add missing descriptions by id and write empty internal notes, so a second run writes "
            "nothing; on a database imported before, first delete the old joined note rows.",
            "Report rows that cannot be placed and markup without a conversion rule.",
        ),
        validation=(
            "Audit mapping for hand descriptions matches legacy ids.",
            "Sampled public hand pages show the sourced descriptions and none of the hand notes.",
            "After a reindex, hand search no longer finds hand note text.",
        ),
        rollback="Delete the phase's hand description rows and clear hand internal notes, or restore target backup.",
    ),
    MigrationPhase(
        key="10_image_text",
        title="Image Text",
        objective="Import non-empty transcription/translation XML as target image text rows.",
        source_tables=("digipal_text_textcontentxml",),
        target_tables=("manuscripts_imagetext",),
        importer_contract=(
            "Import only rows with non-empty content.",
            "Do not preserve legacy XML ids unless a later importer design explicitly requires it.",
            "Leave review_assignee_id and status transitions to current workflows.",
            "Backend migration 0024 removed the temporary content_dpt_legacy retention column; do not import it.",
        ),
        validation=(
            "Legacy text exclusions check reports matching non-empty XML and ImageText counts.",
            "Unique one-text-per-image/type constraint passes.",
        ),
        rollback="Delete image text rows imported by the phase or restore target backup.",
    ),
    MigrationPhase(
        key="11_annotations",
        title="Annotations And Graph Details",
        objective="Import image/text/editorial annotations and graph through tables after symbols, hands, and images.",
        source_tables=(
            "digipal_annotation",
            "digipal_graph",
            "digipal_idiograph",
            "digipal_graphcomponent",
            "digipal_graphcomponent_features",
            "digipal_graph_aspects",
        ),
        target_tables=(
            "annotations_graph",
            "annotations_graphcomponent",
            "annotations_graphcomponent_features",
            "annotations_graph_positions",
        ),
        importer_contract=(
            "Preserve legacy annotation ids for Graph rows.",
            "Filter graph components/features/positions consistently with omitted graph material.",
            "Require allograph and hand for image graphs; text/editorial links may follow accepted legacy shape.",
        ),
        validation=(
            "Annotation shape check has no fail status.",
            "Graph component and position counts match accepted audit warnings.",
            "Sample image annotations render in viewer/API responses.",
        ),
        rollback="Delete graph through rows first, then graph rows for the phase, or restore target backup.",
    ),
    MigrationPhase(
        key="12_publications",
        title="Publications And Carousel",
        objective="Import public CMS records represented in the current application.",
        source_tables=(
            "blog_blogpost",
            "blog_blogpost_categories",
            "django_content_type",
            "generic_assignedkeyword",
            "generic_keyword",
            "digipal_carouselitem",
        ),
        target_tables=(
            "publications_publication",
            "publications_publication_keywords",
            "publications_carouselitem",
        ),
        importer_contract=(
            "Use the approved author policy from phase 02.",
            "Preserve publication and carousel ids where the audit says ids are preserved.",
            "Normalize legacy /media/uploads/Carousel/... image values to canonical MEDIA_ROOT-relative "
            "carousel/... paths; reject unknown or unsafe path forms instead of copying them.",
            "Map carousel titles to reviewed plain display labels; specifically curate legacy carousel id 5 to "
            "'About Models of Authority' and reject unreviewed HTML or overlong titles instead of truncating them.",
            "Rewrite carousel URLs from legacy DigiPal search/page/manuscript/about routes to current frontend "
            "routes; translate legacy search view=list to view=table and keep explicit view parameters.",
            "Leave obsolete legacy collection carousel links blank until a current collection route is approved.",
            "Import legacy draft blog posts (status 1) as Draft and published ones (status 2) as Published; "
            "block the phase before any write on any other status instead of publishing it.",
            "Import a published blog post as Draft when its publish_date is in the future or its expiry_date has "
            "passed at import time, as Mezzanine hid it; it does not publish itself later. The dry run counts "
            "such posts and warns.",
            "Use blog categories only for publication type flags.",
            "Re-key Mezzanine generic blogpost keyword assignments through current tagulous tables.",
            "On a target imported before its keywords came from v2 tags, run the publication_tags phase on its own: "
            "it removes keywords that only repeat a post's blog category and adds the v2 tags to posts left without "
            "any. It lists posts with other keywords instead of changing them, and a second run writes nothing. "
            "Its dry run shows the same counts and lists before anything is written.",
            "Rewrite legacy /digipal/page/... publication hrefs to /manuscripts/{item_part_id}/images/{image_id}.",
            "Map legacy graph query values through digipal_annotation.graph_id to annotations_graph.id.",
            "Rewrite safe legacy /digipal/manuscripts/... hrefs to current manuscript and image text routes.",
            "Rewrite verified legacy short image links only when the target image id is known and preserved.",
            "Rewrite old Mezzanine publication links from relative /blog/{slug}/ paths and current-project "
            "legacy hosts to current /publications/{kind}/{slug} routes only when the slug is part of the "
            "migrated publication corpus.",
            "Rewrite approved old relative/current-project about/category/event/search publication links to "
            "current frontend routes.",
            "Preserve absolute DigiPal and Exon Domesday publication links exactly as external historical "
            "references, including their /about, /blog, /digipal, and media paths.",
            "Normalize known legacy absolute publication media URLs from current-project hosts to same-origin "
            "/media/uploads/... paths.",
            "Keep static /media/uploads/... publication asset paths unless a verified replacement asset path exists.",
            "Remove dead legacy external publication embeds while preserving adjacent restored local media.",
            "Audit remaining old internal publication links; DigiPal and Exon Domesday external links are "
            "intentionally preserved.",
            "Preserve legacy bracket-note publication text such as [5]; the current frontend renders matching "
            "Notes entries as internal anchors.",
        ),
        validation=(
            "Publication counts match the audit.",
            "Every publication status matches its legacy blog post status by id, with published posts outside "
            "their publish or expiry window as Draft; the audit judges the window when it runs.",
            "Sample slugs, statuses, publication dates, and author displays are correct.",
            "Publication HTML has no remaining legacy /digipal/page/... hrefs after import.",
            "Publication HTML has no remaining safely resolvable legacy /digipal/manuscripts/... hrefs after import.",
            "Every carousel image path matches its canonical source-to-target mapping by id and starts with carousel/.",
            "Every carousel title matches its reviewed source-to-target display mapping by id.",
            "copy_legacy_media reports every referenced carousel/... file as present in the deployment media root, "
            "or the file is listed in an approved asset-deployment artifact before go-live.",
            "Carousel URLs use current frontend routes and have no remaining legacy /digipal/... routes, "
            "/about/ placeholder, or view=list values.",
            "Publication HTML has no remaining old absolute /media/uploads/... host prefixes.",
            "Sample rewritten manuscript image/text links resolve, and graph query parameters open existing "
            "annotations.",
            "copy_legacy_media reports every publication /media/uploads/... file as present, or the missing files "
            "have an explicitly accepted asset plan.",
            "Publication pages with legacy bracket notes render matching note references as clickable internal "
            "anchors.",
        ),
        rollback="Delete publication keyword links, publications, and carousel rows for the phase or restore backup.",
    ),
    MigrationPhase(
        key="13_pages",
        title="Pages And Menu Headings",
        objective="Map the legacy Mezzanine page tree onto current menu headings, pages, and menu-bar order.",
        source_tables=("pages_page", "pages_richtextpage"),
        target_tables=("pages_menuheading", "pages_page", "common_appsettings"),
        importer_contract=(
            "Require a target migrated with the menu-heading backend (archetype-pal/frontend#146); refuse to "
            "execute otherwise.",
            "Load this instance's choices from --pages-config: its own legacy hosts, legacy link paths that map "
            "to built-in sections, About slugs, and slug prefixes to skip.",
            "Map the top-level About entry to the built-in About menu, legacy links to built-in features (search, "
            "collection, lightbox, blog) to their section keys, and every other top-level entry with pages under "
            "it to a menu heading.",
            "Import a heading's own text (a top-level rich-text page with children) as the heading's first page.",
            "Flatten deeper levels into their top-level heading, depth-first, keeping the legacy order.",
            "Import legacy drafts, login-only pages, pages outside their legacy publish/expiry window, and pages "
            "in neither the legacy top nor footer menu as Draft, so nothing hidden in the legacy site becomes public.",
            "Skip fragments, forms, empty pages, and links inside headings, each with a recorded reason.",
            "Derive page slugs from the legacy slug only, never overwrite a target page that already has the slug, "
            "and reuse an existing heading with the same slug.",
            "Rewrite links to migrated pages in page HTML to /about/{slug}; count other internal legacy links.",
            "Put the legacy menu-bar order first in site_features.sectionOrder, then the target's remaining entries.",
            "Write the plan (dispositions, drafts, redirects, link stats) to the *-pages.json artifact, on dry runs "
            "too.",
        ),
        validation=(
            "Editors review the *-pages.json plan from the dry run before executing.",
            "Every published legacy menu page is a Published page under its heading, or has a recorded reason.",
            "Headings appear in the site header in the legacy order, next to the built-in sections.",
            "The redirects in the artifact are installed in the web server before the old domain is switched.",
        ),
        rollback="Delete the imported pages and menu headings by slug from the artifact, restore sectionOrder, or "
        "restore the target backup.",
    ),
    MigrationPhase(
        key="14_target_only",
        title="Target-Only Current Data",
        objective="Handle current-only tables without inventing unsupported legacy source mappings.",
        source_tables=("current-system sources only",),
        target_tables=(
            "common_appsettings",
            "common_editevent",
            "common_sitelabel",
            "manuscripts_historicalitemdateassessment",
            "manuscripts_statustransition",
            "publications_event",
            "publications_partner",
            "worksets_workset",
        ),
        importer_contract=(
            "Treat common_sitelabel and common_appsettings as current-system seed/configuration data, not "
            "legacy-mapped content.",
            "Document publications_partner as intentionally not imported until product decides whether footer "
            "logos are rebuilt manually or mapped from the legacy footerlogos fragment.",
            "Treat publications_event as target-only current-system data while the current Events UI is unused; "
            "do not map legacy event pages into it.",
            "Do not derive edit events, status transitions, worksets, partners, or events from legacy source "
            "data without a product decision.",
            "Create historical item date assessments only from approved current target metadata.",
            "Record skipped target-only tables in the manifest.",
        ),
        validation=(
            "Target-only warnings in the audit are accepted and documented.",
            "No unsupported legacy source table is used for target-only workflow data.",
        ),
        rollback="Delete current-only rows created during the phase or restore target backup.",
    ),
    MigrationPhase(
        key="15_final_validation",
        title="Final Validation",
        objective="Prove the imported target is internally consistent and application-ready.",
        source_tables=("all mapped legacy tables",),
        target_tables=("all target domain tables",),
        importer_contract=(
            "Run full audit_legacy_migration.",
            "Run sequence synchronization.",
            "Run focused tests and smoke checks.",
            "Rebuild Meilisearch indexes after target validation.",
        ),
        validation=(
            "Audit has no fail status and all warnings are listed in the manifest.",
            "No operator-created helper or backup tables remain in the target public schema.",
            "Foreign key checks and target constraints pass.",
            "Search indexes rebuild successfully.",
        ),
        rollback="Restore target backup if validation fails after import phases have committed.",
    ),
    MigrationPhase(
        key="16_cutover",
        title="Deployment Cutover",
        objective="Promote the validated target database as a deliberate deployment operation.",
        source_tables=("validated target database",),
        target_tables=("production target database",),
        importer_contract=(
            "Run as a manual deployment job with explicit approval.",
            "Create final deployment dumps only after temporary operator helper tables are dropped or excluded.",
            "Attach final manifest, final audit, and rollback instructions to the deployment record.",
            "Keep the legacy source database read-only until post-cutover acceptance is complete.",
        ),
        validation=(
            "Application smoke checks pass.",
            "API docs and key public endpoints respond.",
            "Business owner signs off sampled migrated records.",
        ),
        rollback="Restore the pre-cutover target dump and return traffic to the previous deployment.",
    ),
)


COMMANDS: tuple[tuple[str, str], ...] = (
    (
        "Generate the operator guide",
        "./scripts/backend-compose-run.sh python -m commands.legacy_migration_procedure "
        "--output docs/operator-guide.md "
        "--manifest-template manifests/legacy-migration-manifest-template.json",
    ),
    (
        "Generate the guide with a live read-only audit summary",
        "./scripts/backend-compose-run.sh python -m commands.legacy_migration_procedure "
        "--with-live-audit --output docs/operator-guide.md "
        "--manifest-template manifests/legacy-migration-manifest-template.json",
    ),
    (
        "Write the read-only audit report",
        "./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration "
        "--format markdown --output reports/legacy-migration-audit.md",
    ),
    (
        "Write the post-import audit with legacy-id publication author policy",
        "./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration "
        "--format markdown --publication-author-policy legacy-id --output reports/legacy-migration-post-audit.md",
    ),
    (
        "Plan the legacy import without writing data",
        "./scripts/backend-compose-run.sh python -m commands.migrate_legacy_data "
        "--manifest reports/legacy-migration-import-dry-run.json",
    ),
    (
        "Run the legacy import against a reconciled fresh target database",
        "./scripts/backend-compose-run.sh python -m commands.migrate_legacy_data --execute "
        "--publication-author-policy legacy-id "
        "--allow-warnings --manifest reports/legacy-migration-import-run.json",
    ),
    (
        "List the media files the imported rows reference without copying them",
        "./scripts/backend-compose-run.sh python -m commands.copy_legacy_media "
        "--manifest reports/legacy-media-copy-dry-run.json",
    ),
    (
        "Copy the media files the imported rows reference",
        "./scripts/backend-compose-run.sh python -m commands.copy_legacy_media --execute "
        "--manifest reports/legacy-media-copy-run.json",
    ),
    (
        "Recreate a disposable target between trials",
        "./scripts/backend-compose-run.sh python -m commands.recreate_disposable_target "
        "--database-name legacy_import_trial_YYYYMMDD "
        "--confirm-name legacy_import_trial_YYYYMMDD "
        "--execute --manifest reports/legacy_import_trial_YYYYMMDD-recreate.json",
    ),
    (
        "Run strict audit in CI or pre-cutover",
        "./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration --fail-on-warning",
    ),
    ("Synchronize target sequences after explicit ids", "just sync-sequences"),
    ("Rebuild search after final validation", "just sync-all-search-indexes"),
)


def build_manifest_template(audit_report: AuditReport | None = None) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "procedure_version": PROCEDURE_VERSION,
        "operator": "",
        "environment": "",
        "created_at": "",
        "legacy": {
            "database_url_env": "LEGACY_DATABASE_URL",
            "dump_path": "",
            "dump_sha256": "",
            "dump_size_bytes": "",
        },
        "target": {
            "database_url_env": "TARGET_DATABASE_URL or DATABASE_URL",
            "dump_path_before_import": "",
            "dump_sha256_before_import": "",
            "dump_size_bytes_before_import": "",
            "django_migration_state": "",
        },
        "approval": {
            "approved_by": "",
            "approved_at": "",
            "author_policy": "",
            "unsupported_description_policy": "fail",
            "allow_non_empty_target": False,
            "accepted_warnings": [],
        },
        "audit": {
            "status": audit_report.status if audit_report else "",
            "legacy_database": audit_report.legacy_database if audit_report else "",
            "target_database": audit_report.target_database if audit_report else "",
            "report_path": "",
        },
        "quarantine_artifacts": {
            "unsupported_descriptions": "",
        },
        "phases": [
            {
                "key": phase.key,
                "title": phase.title,
                "status": "pending",
                "started_at": "",
                "finished_at": "",
                "rows_imported": {},
                "accepted_warnings": [],
                "validation_evidence": [],
                "rollback_reference": "",
                "notes": "",
            }
            for phase in MIGRATION_PHASES
        ],
        "final_validation": {
            "audit_status": "",
            "tests": [],
            "sequence_sync": "",
            "search_rebuild": "",
            "signoff": "",
        },
    }


def build_procedure_dict(audit_report: AuditReport | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "procedure_version": PROCEDURE_VERSION,
        "purpose": "Controlled legacy source to current Archetype schema migration procedure.",
        "artifacts": [
            "docs/database-map.md",
            "docs/legacy-migration-plan.md",
            "docs/legacy-migration-audit.md",
            "migration_toolkit/audit.py",
            "migration_toolkit/procedure.py",
            "migration_toolkit/importer.py",
            "migration_toolkit/media.py",
        ],
        "safety_gates": [
            {
                "key": gate.key,
                "title": gate.title,
                "rule": gate.rule,
                "evidence": gate.evidence,
            }
            for gate in SAFETY_GATES
        ],
        "phases": [
            {
                "key": phase.key,
                "title": phase.title,
                "objective": phase.objective,
                "source_tables": list(phase.source_tables),
                "target_tables": list(phase.target_tables),
                "importer_contract": list(phase.importer_contract),
                "validation": list(phase.validation),
                "rollback": phase.rollback,
            }
            for phase in MIGRATION_PHASES
        ],
        "commands": [{"title": title, "command": command} for title, command in COMMANDS],
        "manifest_template": build_manifest_template(audit_report),
    }
    if audit_report:
        data["live_audit"] = report_to_dict(audit_report)
    return data


def render_procedure_json(audit_report: AuditReport | None = None) -> str:
    return json.dumps(build_procedure_dict(audit_report), indent=2, sort_keys=True, default=str) + "\n"


def render_manifest_template(audit_report: AuditReport | None = None) -> str:
    return json.dumps(build_manifest_template(audit_report), indent=2, sort_keys=True, default=str) + "\n"


def render_procedure_markdown(audit_report: AuditReport | None = None) -> str:
    lines = [
        "# Legacy Migration Operator Guide",
        "",
        f"Procedure version: `{PROCEDURE_VERSION}`",
        "",
        "This is the operational wrapper around the database map, migration plan, and read-only audit. "
        "It is designed for deployment runbooks, safe trial imports, and final migration evidence.",
        "",
        "The current safe position is deliberate: generate instructions, run preflight checks, plan the import, "
        "write a manifest, execute only with explicit flags, and audit the result.",
        "",
        "## Source Artifacts",
        "",
        "- `docs/database-map.md`: target schema map and current row counts.",
        "- `docs/legacy-migration-plan.md`: mapping policy and risk notes.",
        "- `docs/legacy-migration-audit.md`: checked-in live comparison snapshot.",
        "- `migration_toolkit/audit.py`: read-only audit/check engine.",
        "- `migration_toolkit/procedure.py`: this operator procedure definition.",
        "- `migration_toolkit/importer.py`: guarded write importer used by `migrate_legacy_data`.",
        "- `migration_toolkit/media.py`: media file copy used by `copy_legacy_media`.",
        "",
    ]

    if audit_report:
        lines.extend(
            [
                "## Live Audit Summary",
                "",
                f"- Status: `{audit_report.status}`",
                f"- Legacy database: `{audit_report.legacy_database}` ({audit_report.legacy_table_count} tables)",
                f"- Target database: `{audit_report.target_database}` ({audit_report.target_table_count} tables)",
                "",
            ]
        )

    lines.extend(
        [
            "## Deployment Rule",
            "",
            "This migration should be a manual deployment lane, not an automatic step on every deploy. "
            "The automatic deploy can run tests and the read-only audit; the write importer should require "
            "explicit environment variables, approvals, backups, and a filled manifest.",
            "",
            "## Command Semantics",
            "",
            "- `legacy_migration_procedure` renders instructions and a manifest template; it does not test an import.",
            "- `audit_legacy_migration` compares source and target contents without writing. Against a fresh empty "
            "target, `fail` and a non-zero exit are normally expected because source rows are missing from the "
            "target; the generated report is still the useful baseline evidence.",
            "- `migrate_legacy_data` without `--execute` validates connections, tables, planning queries, phase "
            "order, and planned counts. It does not test inserts or target constraints.",
            "- `migrate_legacy_data --execute` writes supported mappings and then runs the post-import audit.",
            "- `copy_legacy_media` lists the media files the imported rows reference and compares them with the target "
            "media root; with `--execute` it copies them. Run it after the import.",
            "- `recreate_disposable_target` drops and recreates only explicitly named disposable trial databases; "
            "it is not a generic target-table cleanup command.",
            "- A post-import `fail` is a blocker. `--allow-warnings` accepts reviewed warnings only and never "
            "accepts `fail`.",
            "- `--unsupported-description-policy fail` is the default. Use `skip` only when text-only, "
            "unattached, or dangling `digipal_description` rows have been reviewed and accepted as excluded.",
            "- When unsupported descriptions are skipped and `--manifest` is provided, the importer writes a "
            "sibling `*-skipped-descriptions.json` quarantine artifact with every skipped row.",
            "- Legacy catalogue numbers without an existing historical item are skipped from target "
            "`CatalogueNumber`; with `--manifest`, the importer writes a sibling "
            "`*-skipped-catalogue-numbers.json` quarantine artifact.",
            "- `--publication-author-policy username` maps legacy authors to target users with the same username.",
            "- `--publication-author-policy username-fallback` maps by username and assigns missing legacy authors "
            "to one explicit fallback target user.",
            "- `--publication-author-policy fallback` assigns every imported publication to one explicit fallback "
            "target user.",
            "- `--publication-author-policy legacy-id` preserves numeric author ids only when target `auth_user.id` "
            "values intentionally match the legacy database.",
            "- For final full migrations, prefer `legacy-id` only after an explicit auth-user reconciliation step "
            "has moved colliding current users to unused ids and updated their target-only references.",
            "- `--publication-author-username` must name an existing target `auth_user` when the selected policy "
            "needs a fallback user; the importer does not create that user.",
            "- Post-import audit should use the same publication author policy as the import so the manifest "
            "records the decision explicitly.",
            "",
            "## Source Database Variability",
            "",
            "DigiPal databases can share a schema while containing different identifiers, optional relationships, "
            "vocabularies, and data-quality cases. The checked-in audit describes one inspected source snapshot, "
            "not every DigiPal installation. Review every new source independently and do not silently remove rows "
            "to make an import pass.",
            "",
            "Legacy `digipal_description` rows may refer to a historical item or to a text. The current importer "
            "supports historical-item descriptions. Text-only descriptions and rows linked to neither entity "
            "require an explicit mapping, quarantine, or approved exclusion policy before execution. When the "
            "approved decision is exclusion, run with `--unsupported-description-policy skip`; the report records "
            "the selected policy, skipped row counts, and a quarantine artifact when `--manifest` is provided.",
            "",
            "The current backend also has `manuscripts_msdescarea` for TEI msDesc area fragments attached to "
            "item parts. The importer treats it as target-only schema tracking; it is not populated from "
            "`digipal_description` or generated TEI exports unless an explicit seed policy is approved.",
            "",
            "Legacy `digipal_cataloguenumber` rows must point at an existing historical item to become target "
            "`CatalogueNumber` rows. Rows with no historical item or a dangling historical item are reported in "
            "the source profile, skipped from the target table, and exported to "
            "`*-skipped-catalogue-numbers.json` when `--manifest` is provided.",
            "",
            "## Safety Gates",
            "",
            "| Gate | Rule | Evidence |",
            "| --- | --- | --- |",
        ]
    )
    for gate in SAFETY_GATES:
        lines.append(f"| {gate.title} | {gate.rule} | {gate.evidence} |")

    lines.extend(
        [
            "",
            "## Phase Overview",
            "",
            "| Phase | Objective | Source | Target |",
            "| --- | --- | --- | --- |",
        ]
    )
    for phase in MIGRATION_PHASES:
        lines.append(
            f"| `{phase.key}` {phase.title} | {phase.objective} | "
            f"{', '.join(phase.source_tables)} | {', '.join(phase.target_tables)} |"
        )

    lines.extend(["", "## Phase Details", ""])
    for phase in MIGRATION_PHASES:
        lines.extend(
            [
                f"### `{phase.key}` {phase.title}",
                "",
                phase.objective,
                "",
                "Importer contract:",
            ]
        )
        lines.extend([f"- {item}" for item in phase.importer_contract])
        lines.append("")
        lines.append("Validation:")
        lines.extend([f"- {item}" for item in phase.validation])
        lines.extend(["", f"Rollback: {phase.rollback}", ""])

    lines.extend(
        [
            "## Deployment Integration",
            "",
            "- CI should run unit tests for the audit/procedure modules.",
            "- Pre-cutover should run `audit_legacy_migration`; fail status blocks the deployment.",
            "  This refers to the populated target after import, not the expected empty-target baseline.",
            "- Warning status requires a human to list accepted warnings in the manifest.",
            "- `migrate_legacy_data` plans by default and writes only with `--execute`.",
            "- The write import should run against a freshly migrated target unless "
            "`--allow-non-empty-target` is explicitly approved.",
            "- Trial resets should recreate a disposable target database and then rerun backend migrations.",
            "- Post-cutover should run sequence sync, focused tests, smoke checks, and search rebuild.",
            "",
            "## Command Reference",
            "",
        ]
    )
    for title, command in COMMANDS:
        lines.extend([f"### {title}", "", "```bash", command, "```", ""])

    lines.extend(
        [
            "## Manifest",
            "",
            "Use `manifests/legacy-migration-manifest-template.json` as the starting point for a real migration run. "
            "The completed manifest is the audit trail for backups, approvals, accepted warnings, phase results, "
            "validation evidence, and rollback references.",
            "",
            "## Write Importer",
            "",
            "Plan first. This connects to both databases and returns expected row counts without writing:",
            "",
            "```bash",
            "./scripts/backend-compose-run.sh python -m commands.migrate_legacy_data \\",
            '  --legacy-url "$LEGACY_DATABASE_URL" \\',
            '  --target-url "$TARGET_DATABASE_URL" \\',
            "  --manifest reports/legacy-migration-import-dry-run.json",
            "```",
            "",
            "A successful dry run proves that the import can be planned. It does not prove that inserts, foreign "
            "keys, unique constraints, or post-import comparisons will pass.",
            "",
            "Execute only against a backed-up, freshly migrated target database:",
            "",
            "```bash",
            "./scripts/backend-compose-run.sh python -m commands.migrate_legacy_data --execute \\",
            '  --legacy-url "$LEGACY_DATABASE_URL" \\',
            '  --target-url "$TARGET_DATABASE_URL" \\',
            "  --publication-author-policy legacy-id \\",
            "  --allow-warnings \\",
            "  --manifest reports/legacy-migration-import-run.json",
            "```",
            "",
            "Use `--publication-author-policy legacy-id` only after the target has been reconciled so legacy "
            "`auth_user.id` values intentionally match. If preserving ids is not approved, use "
            "`username-fallback` with an explicit existing fallback username. `--allow-warnings` permits reviewed "
            "warning status but never permits fail status.",
            "",
            "If the source profile reports text-only, unattached, or dangling `digipal_description` rows, the "
            "default execute mode stops before writing. To run after an approved exclusion decision, add "
            "`--unsupported-description-policy skip`; the command then imports only descriptions linked to an "
            "existing historical item and records skipped rows in the manifest. With `--manifest`, the command "
            "also writes a sibling `*-skipped-descriptions.json` quarantine artifact.",
            "",
            "The command refuses same-database URLs, missing tables, and non-empty import targets by default. "
            "Use `--allow-non-empty-target` only for an approved recovery or incremental trial.",
            "",
            "For repeat trials, use `recreate_disposable_target` on an explicitly named disposable database. "
            "After recreating it, apply backend migrations and recreate/verify the target publication author.",
            "",
            "## Media Files",
            "",
            "The importer writes database rows only. After it, copy the files those rows reference:",
            "",
            "```bash",
            "export LEGACY_MEDIA_ROOT=/path/to/legacy/media",
            "export TARGET_MEDIA_ROOT=/path/to/target/media",
            "./scripts/backend-compose-run.sh python -m commands.copy_legacy_media \\",
            "  --manifest reports/legacy-media-copy-dry-run.json",
            "./scripts/backend-compose-run.sh python -m commands.copy_legacy_media --execute \\",
            "  --manifest reports/legacy-media-copy-run.json",
            "```",
            "",
            "The Compose helper mounts these directories into the container, the legacy ones read-only. The container "
            "user must be able to write to the target directory.",
            "",
            "| Kind | Files | Legacy path to target path |",
            "| --- | --- | --- |",
            "| `carousel` | Home page carousel images | `uploads/Carousel/x.jpg` to `carousel/x.jpg` |",
            "| `publications`, `pages`, `descriptions` | `/media/...` files that the imported HTML shows or links | "
            "unchanged |",
            "| `item-images` | Page scans | `jp2/a/x.jp2` to `a/x.jp2` |",
            "",
            "Every kind is copied by default; repeat `--kind` to choose. Page scans can be very large: copy them "
            "apart, or leave them out when they are deployed another way. When the legacy image server had its own "
            "root, set `LEGACY_IMAGE_ROOT` too. Absolute URLs in the imported HTML count as local only for the "
            "`instance_hosts` of `--pages-config`; the others are `external`. If the manifest lists the legacy "
            "site's own host there, add it to `instance_hosts` to copy its files, and edit those URLs: they still "
            "point to the old site.",
            "",
            "The image server needs JPEG 2000 scans. When the legacy ones are TIFFs, convert a writable copy of them "
            "first, with the backend's script. It needs libvips and Pillow (`apt-get install libvips-tools "
            "python3-pil`), keeps the TIFFs, writes each `.jp2` beside its TIFF, and skips those that already have one. "
            "If it was interrupted, delete the newest `.jp2` before running it again: that file may be incomplete.",
            "",
            "```bash",
            "python3 ../backend/scripts/convert_tif_to_jp2.py /path/to/copy/of/scans",
            "export LEGACY_IMAGE_ROOT=/path/to/copy/of/scans",
            "```",
            "",
            "Leave out the scans of images that must stay private (`source_profile.restricted_images`): the target "
            "shows every image it has a file for.",
            "",
            "| Status | Meaning |",
            "| --- | --- |",
            "| `to_copy`, `copied` | Found in the legacy root; planned or copied. |",
            "| `unchanged` | The target already has the same file. |",
            "| `target_only` | Not in the legacy root, but the target has a file at this path. |",
            "| `external` | A `/media/` URL on another host. Not copied. |",
            "| `missing` | In neither root. Find the file or accept the gap in the run manifest. |",
            "| `needs_conversion` | Only the `.tif` original exists while the row points at `.jp2`. "
            "Convert it, as above. |",
            "| `conflict` | The target, or a second legacy file for the same path, has different content. Nothing is "
            "copied. `--overwrite` replaces a different target file. |",
            "| `invalid`, `error` | Unsafe or unsupported path, or a read or write error; see `detail`. |",
            "",
            "The command also runs the carousel, publication media and item image path checks of the audit. It exits "
            "non-zero when a check fails or a file has a status from `missing` down. It is safe to repeat: after a "
            "complete copy, a second run reports every file as `unchanged`.",
        ]
    )

    return "\n".join(lines).rstrip() + "\n"

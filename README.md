# Archetype Data Migration

This repository is the dedicated operational home for the Archetype legacy-to-current database migration.
It keeps the migration process outside the backend application while still running real database work through the backend Docker Compose runtime.

`tei_exporter/` is intentionally preserved as the existing TEI export utility and export collection. The rest of the active repository focuses on migration audit, planning, guarded import, manifests, and operator evidence.

## Repository Layout

| Path | Purpose |
| --- | --- |
| `migration_toolkit/` | Standalone Python package for audit, import, and procedure generation. |
| `commands/` | CLI entry points runnable with `python -m commands.<name>`. |
| `docs/` | Current migration guide, plan, audit notes, and target database map. |
| `manifests/` | Manifest template and operator-run metadata shape. |
| `reports/` | Generated audits/import reports. Committed only as selected evidence. |
| `scripts/` | Helpers for running the toolkit inside the backend Compose API container. |
| `tests/` | Unit tests for the toolkit and CLI wrappers. |
| `tei_exporter/` | Existing TEI exporter directory, left intact. |

## Runtime Model

For real database work, run the toolkit inside the backend API container:

```bash
BACKEND_REPO=../backend ./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration --help
```

The backend checkout supplies the current Django environment, Postgres network, and dependency set. This repo supplies the migration code and reports.
The audit/import commands also read the backend contract for configured target choices such as `HISTORICAL_ITEM_TYPES`;
pass `--backend-root` only when the backend checkout cannot be discovered from `BACKEND_REPO` or `/app`.

List the source's document types in the backend's `HISTORICAL_ITEM_TYPES` before an import: the built-in list is general,
and the import stops before writing when a source type is not in it. For Models of Authority:
`Agreement,Brieve,Brieve-Charter,Charter,Charter/Brieve,Diploma,Inquest,Letter,Memorandum,Notification,Notitia,Papal letter,Receipt,Settlement`.

Direct local Python is fine for unit tests and offline rendering, but trial/staging/production database operations should use the Compose helper.

## Configuration

Copy `.env.example` to `.env` and fill the values for your environment:

```bash
cp .env.example .env
```

Use explicit URLs for serious runs:

```text
LEGACY_DATABASE_URL=postgresql://<user>:<password>@<host>:<port>/<legacy_database>
TARGET_DATABASE_URL=postgresql://<user>:<password>@<host>:<port>/<target_database>
```

The toolkit can also derive a legacy URL from the target URL when both databases live on the same Postgres server. In that case set `LEGACY_DATABASE_NAME` and either `TARGET_DATABASE_URL` or `DATABASE_URL`. `TARGET_DATABASE_NAME`, when set, replaces the database in `DATABASE_URL`.

## Numbering the images of Models of Authority

Archetype orders a manuscript's images by their Position (`sequence`) field, which the importer leaves empty. Until the
images are numbered, a charter's dorse is shown before its face. This applies to a site that already holds this data and
moves to a version with that field, and to a new import.

Back up the database, finish the update (migrations included) or the import, then run this in the infrastructure
repository, with `MIGRATION_REPO` set to this repository's path:

```bash
just setup-search-indexes
docker compose exec -T api python manage.py shell < "$MIGRATION_REPO/scripts/number_moa_images.py"
docker compose exec -T -e WRITE=1 api python manage.py shell < "$MIGRATION_REPO/scripts/number_moa_images.py"
just reindex
```

The first script run only shows the counts. Numbers that editors have already set are kept. Other projects set the order
in the backoffice, or adapt the script's three words.

## Source Database Compatibility

The toolkit was developed and smoke-tested against one inspected DigiPal
database snapshot. Other DigiPal installations can use the same schema while
containing different optional relationships, identifiers, vocabularies, and
historical data-quality conditions. A successful run against one source does
not prove that every DigiPal database can be imported unchanged.

Before a write trial, review the baseline audit and dry-run counts for the
specific source database. Do not silently remove source rows to make an import
pass. Record unsupported or ambiguous rows in the run manifest and agree a
mapping, quarantine, or explicitly accepted exclusion policy.

## Common Commands

```bash
just test
just procedure
just audit
just dry-run-import
just execute-import-username-fallback <target-author-username>
just execute-import <fallback-author-username>
just dry-run-copy-media
just copy-media
just recreate-disposable-target <disposable-db-name>
```

The commands have different purposes:

| Command | Purpose | What success means |
| --- | --- | --- |
| `just procedure` | Generate the operator guide and manifest template. | Documentation rendered; no migration was tested or executed. |
| `just audit` | Compare the current source and target contents without writing. | The audit completed and produced evidence. An empty target normally produces `fail` and a non-zero command exit because source rows are missing from the target. |
| `just dry-run-import` | Check connections, required tables, planning queries, phase order, source-profile warnings, and expected row counts. | Planning completed. Inserts, foreign keys, target constraints, and post-import equality were not tested. |
| `just execute-import-username-fallback USERNAME` | Write supported mappings into a fresh target, mapping publication authors by username and using `USERNAME` only for missing target users. | All write phases completed and the post-import audit returned `ok` or an explicitly accepted `warn`. |
| `just execute-import USERNAME` | Write supported mappings into a fresh target and intentionally assign every imported publication to one fallback author. | All write phases completed and the post-import audit returned the expected fallback-author warning. |
| `just dry-run-copy-media`, `just copy-media` | Compare, then copy, the media files that the imported rows reference: carousel images, files in publication, page and description HTML, and page scans. Run after the import, with `LEGACY_MEDIA_ROOT` and `TARGET_MEDIA_ROOT` set. | Every referenced file is in the target media root. A missing or conflicting file gives a non-zero exit. See "Media Files" in [operator-guide.md](docs/operator-guide.md). |

`USERNAME` must already exist in the target database as an `auth_user.username`.
It is used only when the selected publication author policy needs a fallback
target user; it is not a new user created by the migration command. A freshly
migrated database has no accounts, so create it there first, for instance with
the backend's `createsuperuser` run with
`-e DATABASE_URL=<TARGET_DATABASE_URL>`.

Audit status must be interpreted in context:

- Before import into an empty target, `fail` is expected for missing target rows
  and is useful as a baseline comparison. The command can therefore exit
  non-zero after successfully writing the baseline report.
- After import, `fail` is a blocker and indicates unresolved missing/extra IDs,
  invalid annotation shape, or another failed audit check.
- `warn` requires review and sign-off. `--allow-warnings` accepts reviewed
  warnings only; it never accepts `fail`.

Dry-run reports include `source_profile` and `source_warnings`. Review those
fields before executing; execution is blocked before any writes when the current
source contains unsupported description relationships, unsupported catalogue
number relationships, broken allograph-character links, or a missing publication
author policy.

Publication author import supports explicit policies:

- `username`: map each legacy author to a target user with the same username.
- `username-fallback`: map by username and assign missing legacy authors to one
  approved fallback target user.
- `fallback`: assign every imported publication to one approved fallback target
  user.
- `legacy-id`: preserve numeric author IDs only when target `auth_user.id`
  values intentionally match the legacy database.

For final full migrations, prefer `legacy-id` only after an explicit auth-user
reconciliation step has moved colliding current users to unused ids and updated
their target-only references. Use `username-fallback` when preserving legacy
user ids is not approved.

If the publications phase intentionally uses a fallback user, run post-import
audit with the same policy so the warning records the decision instead of only
showing a legacy numeric-ID mismatch:

```bash
./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration \
  --publication-author-policy username-fallback \
  --publication-author-username <target-author-username>
```

Unsupported description relationships default to `fail`. If text-only,
unattached, or dangling `digipal_description` rows have been reviewed and the
approved decision is to exclude them from `manuscripts_historicalitemdescription`,
run the importer with `--unsupported-description-policy skip`. The import report
then records the selected policy and skipped row counts. When `--manifest` is
provided, the importer also writes a sibling
`*-skipped-descriptions.json` quarantine artifact containing every skipped row
and its reason. Do not use this flag until those rows are reviewed and the
artifact is listed in the run manifest.

Catalogue numbers are imported only when they point at an existing historical
item. Rows without a historical item, or with a dangling historical item, are
reported in `source_profile.catalogue_number_relationships`, skipped from the
target `CatalogueNumber` table, and written to a sibling
`*-skipped-catalogue-numbers.json` quarantine artifact when `--manifest` is
provided.

Equivalent direct Compose commands:

```bash
./scripts/backend-compose-run.sh python -m commands.legacy_migration_procedure \
  --output docs/operator-guide.md \
  --manifest-template manifests/legacy-migration-manifest-template.json

./scripts/backend-compose-run.sh python -m commands.audit_legacy_migration \
  --format markdown \
  --output reports/legacy-migration-audit.md

./scripts/backend-compose-run.sh python -m commands.migrate_legacy_data \
  --manifest reports/legacy-migration-import-dry-run.json
```

Write imports require `--execute` and should only run after backups, audit review, and manifest sign-off.

For a disposable local execute test, follow [local-smoke-test.md](docs/local-smoke-test.md). Do not commit local database dumps or generated run reports unless the team explicitly wants them preserved as reviewed evidence.

For repeated trials, prefer recreating a disposable target database rather than
manually deleting rows from target tables:

```bash
just recreate-disposable-target legacy_import_trial_YYYYMMDD
```

The helper refuses normal database names by default and requires explicit
confirmation internally. After it recreates the empty database, apply backend
Django migrations and recreate/verify the target publication author before
running the dry-run or execute importer again.

## Backend Version Contract

Every trial or production run should record:

- backend git SHA
- migration repo git SHA
- Django migration state
- backend contract source and choice values reported by the audit/import command
- source database fingerprint
- target database fingerprint
- command arguments
- dry-run versus execute mode
- pre/post row counts
- accepted warnings
- backup file names, checksums, and restore location

The manifest template in `manifests/legacy-migration-manifest-template.json` is the starting point for that record.

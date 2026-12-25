from __future__ import annotations

import argparse
from pathlib import Path
import sys

from migration_toolkit.audit import (
    PUBLICATION_AUTHOR_POLICIES,
    PUBLICATION_AUTHOR_POLICY_FALLBACK,
    PUBLICATION_AUTHOR_POLICY_LEGACY_ID,
    PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK,
    LegacyMigrationAuditError,
    PublicationAuthorPolicy,
    legacy_url_from_env,
    render_json,
    render_markdown,
    run_audit,
    target_url_from_env,
)
from migration_toolkit.source_mapping import SourceMappingError, load_source_mapping


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only audit of a legacy source database against the current Archetype schema."
    )
    parser.add_argument(
        "--legacy-url",
        default=None,
        help=(
            "Legacy PostgreSQL URL. Defaults to LEGACY_DATABASE_URL, or a database named by "
            "LEGACY_DATABASE_NAME derived from --target-url, TARGET_DATABASE_URL, or DATABASE_URL."
        ),
    )
    parser.add_argument(
        "--target-url",
        default=None,
        help=(
            "Target PostgreSQL URL. Defaults to TARGET_DATABASE_URL, or DATABASE_URL with its database "
            "replaced by TARGET_DATABASE_NAME when set, or a compose-style URL from POSTGRES_* env."
        ),
    )
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="Output format.")
    parser.add_argument("--output", type=Path, help="Optional output file path. Writes to stdout when omitted.")
    parser.add_argument(
        "--fail-on-warning",
        action="store_true",
        help="Exit non-zero when the audit has warnings as well as hard failures.",
    )
    parser.add_argument(
        "--publication-author-policy",
        choices=PUBLICATION_AUTHOR_POLICIES,
        default=PUBLICATION_AUTHOR_POLICY_LEGACY_ID,
        help=(
            "How to audit publication authors. Default legacy-id compares legacy numeric user IDs. "
            "Use username/username-fallback after an import that mapped legacy authors by target username. "
            "Use fallback after an import that intentionally assigned publications to one target author."
        ),
    )
    parser.add_argument(
        "--publication-author-id",
        type=int,
        default=None,
        help="Expected fallback target auth_user.id when fallback or username-fallback is used.",
    )
    parser.add_argument(
        "--publication-author-username",
        default=None,
        help="Expected fallback target auth_user.username when fallback or username-fallback is used.",
    )
    parser.add_argument(
        "--backend-root",
        type=Path,
        default=None,
        help=(
            "Optional path to the backend checkout whose settings define the current target contract. "
            "Defaults to BACKEND_REPO, /app inside the backend container, or the toolkit fallback."
        ),
    )
    parser.add_argument(
        "--source-mapping",
        type=Path,
        default=None,
        help=(
            "JSON file of reviewed per-source mapping decisions (character types, repository label "
            "fallbacks, item image path overrides). Defaults to $SOURCE_MAPPING_PATH, else built-in defaults. "
            "See migration_toolkit/source_mapping.py."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    target_url = options.target_url or target_url_from_env()
    legacy_url = options.legacy_url or legacy_url_from_env(base_url=target_url)
    if options.publication_author_id is not None and options.publication_author_username:
        parser.error("Use either --publication-author-id or --publication-author-username, not both.")
    if (
        options.publication_author_policy
        in (PUBLICATION_AUTHOR_POLICY_FALLBACK, PUBLICATION_AUTHOR_POLICY_USERNAME_FALLBACK)
        and options.publication_author_id is None
        and not options.publication_author_username
    ):
        parser.error(
            "--publication-author-policy fallback/username-fallback requires --publication-author-id or "
            "--publication-author-username."
        )

    try:
        source_mapping = load_source_mapping(options.source_mapping)
    except SourceMappingError as exc:
        parser.error(str(exc))

    try:
        report = run_audit(
            legacy_url=legacy_url,
            target_url=target_url,
            publication_author_policy=PublicationAuthorPolicy(
                mode=options.publication_author_policy,
                fallback_author_id=options.publication_author_id,
                fallback_author_username=options.publication_author_username,
            ),
            backend_root=options.backend_root,
            source_mapping=source_mapping,
        )
    except LegacyMigrationAuditError as exc:
        parser.error(str(exc))

    rendered = render_json(report) if options.format == "json" else render_markdown(report)
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(rendered, encoding="utf-8")
        print(f"Wrote legacy migration audit to {options.output}")
    else:
        print(rendered)

    if report.status == "fail" or (report.status == "warn" and options.fail_on_warning):
        print(f"Legacy migration audit completed with status: {report.status}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from migration_toolkit.audit import legacy_url_from_env, target_url_from_env
from migration_toolkit.media import MEDIA_KINDS, LegacyMediaError, render_media_report_json, run_media_copy
from migration_toolkit.pages import PagesConfigError, load_pages_config
from migration_toolkit.source_mapping import SourceMappingError, load_source_mapping


def _env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Copy the media files that the imported rows reference from a legacy MEDIA_ROOT to the target one. "
            "Run it after the import; it only reads the databases."
        )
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
    parser.add_argument(
        "--legacy-media-root",
        type=Path,
        default=_env_path("LEGACY_MEDIA_ROOT"),
        help="Local directory of the legacy site's MEDIA_ROOT. Defaults to LEGACY_MEDIA_ROOT.",
    )
    parser.add_argument(
        "--target-media-root",
        type=Path,
        default=_env_path("TARGET_MEDIA_ROOT"),
        help="MEDIA_ROOT of the target backend. Defaults to TARGET_MEDIA_ROOT.",
    )
    parser.add_argument(
        "--legacy-image-root",
        type=Path,
        default=_env_path("LEGACY_IMAGE_ROOT"),
        help=(
            "Root of the legacy image server, searched for page scans before the legacy media root. "
            "Defaults to LEGACY_IMAGE_ROOT."
        ),
    )
    parser.add_argument(
        "--kind",
        action="append",
        choices=("all", *MEDIA_KINDS),
        default=None,
        help="Kind of media to copy. Repeat for several kinds. Default: all.",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Actually copy files. Without this flag the command only reports."
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace target files whose content differs from the legacy file. Without it they are conflicts.",
    )
    parser.add_argument("--manifest", type=Path, default=None, help="Optional JSON output path listing every file.")
    parser.add_argument(
        "--pages-config",
        type=Path,
        default=None,
        help="The pages config used for the import; absolute URLs to its instance_hosts count as local files.",
    )
    parser.add_argument(
        "--source-mapping",
        type=Path,
        default=None,
        help=(
            "The source mapping used for the import, for its item image path overrides. "
            "Defaults to $SOURCE_MAPPING_PATH, else built-in defaults."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    if options.legacy_media_root is None or options.target_media_root is None:
        parser.error("Set --legacy-media-root and --target-media-root, or LEGACY_MEDIA_ROOT and TARGET_MEDIA_ROOT.")
    kinds = options.kind or ["all"]
    target_url = options.target_url or target_url_from_env()
    try:
        report = run_media_copy(
            legacy_url=options.legacy_url or legacy_url_from_env(base_url=target_url),
            target_url=target_url,
            legacy_media_root=options.legacy_media_root,
            target_media_root=options.target_media_root,
            legacy_image_root=options.legacy_image_root,
            kinds=MEDIA_KINDS if "all" in kinds else tuple(dict.fromkeys(kinds)),
            execute=options.execute,
            overwrite=options.overwrite,
            source_mapping=load_source_mapping(options.source_mapping),
            instance_netlocs=load_pages_config(options.pages_config).instance_netlocs,
        )
    except (LegacyMediaError, PagesConfigError, SourceMappingError) as exc:
        parser.error(str(exc))

    if options.manifest:
        options.manifest.parent.mkdir(parents=True, exist_ok=True)
        options.manifest.write_text(render_media_report_json(report) + "\n", encoding="utf-8")
    print(render_media_report_json(report, problems_only=True))
    if report.dry_run:
        print("Dry run only. Re-run with --execute to copy files.", file=sys.stderr)
    print(f"Legacy media copy completed with status: {report.status}", file=sys.stderr)
    return 1 if report.status == "fail" else 0


if __name__ == "__main__":
    raise SystemExit(main())

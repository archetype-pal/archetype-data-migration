"""Copy the media files that the imported rows reference from a legacy MEDIA_ROOT to the target one.

The importer only writes database rows. Carousel images also change place on the way
(``uploads/Carousel/x.jpg`` becomes ``carousel/x.jpg``), so copying the legacy directory as it is
does not fit the imported paths. This module lists every referenced file with the same path mapping
as the importer, then copies it, never overwriting a different target file unless told to.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
import filecmp
from html import unescape as html_unescape
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from typing import Any
from unicodedata import category
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import Connection, sql

from migration_toolkit.audit import (
    CheckResult,
    LegacyMigrationAuditError,
    check_carousel_image_paths,
    check_item_image_fields,
    check_publication_media_paths,
    configure_read_only_session,
    database_name,
    require_tables,
)
from migration_toolkit.carousel import CarouselImagePathError, carousel_image_path
from migration_toolkit.importer import fetch_rows, legacy_image_path
from migration_toolkit.source_mapping import DEFAULT_SOURCE_MAPPING, SourceMapping

MEDIA_URL = "/media/"

KIND_CAROUSEL = "carousel"
KIND_ITEM_IMAGES = "item-images"
# Target HTML columns that can embed or link media files.
HTML_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "publications": (("publications_publication", "content"), ("publications_publication", "preview")),
    "pages": (("pages_page", "content"),),
    "descriptions": (
        ("manuscripts_historicalitemdescription", "content"),
        ("scribes_handdescription", "content"),
    ),
}
MEDIA_KINDS = (KIND_CAROUSEL, *HTML_COLUMNS, KIND_ITEM_IMAGES)

STATUS_COPIED = "copied"
STATUS_TO_COPY = "to_copy"
STATUS_UNCHANGED = "unchanged"
STATUS_TARGET_ONLY = "target_only"
STATUS_EXTERNAL = "external"
STATUS_MISSING = "missing"
STATUS_NEEDS_CONVERSION = "needs_conversion"
STATUS_CONFLICT = "conflict"
STATUS_INVALID = "invalid"
STATUS_ERROR = "error"
OK_STATUSES = frozenset({STATUS_COPIED, STATUS_TO_COPY, STATUS_UNCHANGED, STATUS_TARGET_ONLY, STATUS_EXTERNAL})

# Only the opening quote ends the URL: a file name can contain the other one ("King's seal.jpg").
_MEDIA_ATTR_RE = re.compile(
    r"\b(?:src|href|poster)\s*=\s*(?P<quote>[\"'])(?P<url>.*?)(?P=quote)", re.IGNORECASE | re.DOTALL
)


class LegacyMediaError(RuntimeError):
    """The media copy cannot start with the given databases or directories."""


@dataclass(frozen=True)
class MediaReference:
    kind: str
    row: str
    # Path under the target MEDIA_ROOT, or the raw value when it is invalid or external.
    target: str
    # Places to look for the file under the legacy roots, best first.
    sources: tuple[str, ...] = ()
    # The same file in a format the target does not serve (a .tif scan imported as .jp2).
    unconverted_sources: tuple[str, ...] = ()
    problem: str | None = None
    # A /media/ URL on a host that is not known to be the legacy site: reported, not copied.
    external: bool = False


@dataclass
class MediaFile:
    target: str
    status: str
    source: str | None = None
    size: int = 0
    detail: str = ""
    referenced_by: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES


@dataclass
class MediaCopyReport:
    dry_run: bool
    kinds: tuple[str, ...]
    files: list[MediaFile]
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def status(self) -> str:
        failed = any(not file.ok for file in self.files) or any(check.status == "fail" for check in self.checks)
        return "fail" if failed else "ok"

    def to_dict(self, *, problems_only: bool = False) -> dict[str, Any]:
        return {
            "status": self.status,
            "dry_run": self.dry_run,
            "kinds": list(self.kinds),
            "counts": dict(sorted(Counter(file.status for file in self.files).items())),
            "bytes_to_copy": sum(file.size for file in self.files if file.status in (STATUS_TO_COPY, STATUS_COPIED)),
            "checks": [vars(check) for check in self.checks],
            "problems" if problems_only else "files": [
                vars(file) for file in self.files if not (problems_only and file.ok)
            ],
        }


def media_path(value: str) -> str | None:
    """Return the path relative to MEDIA_ROOT, or None when it is empty or could leave MEDIA_ROOT."""

    if "\\" in value or any(category(character) == "Cc" for character in value):
        return None
    parts = PurePosixPath(value.lstrip("/")).parts
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def carousel_references(rows: Iterable[dict[str, Any]]) -> list[MediaReference]:
    references = []
    for row in rows:
        label = f"digipal_carouselitem:{row['id']}"
        try:
            target = carousel_image_path(row["image_file"], row["image"], carousel_id=int(row["id"]))
        except CarouselImagePathError as exc:
            raw = str(row["image_file"] or row["image"] or "")
            references.append(MediaReference(KIND_CAROUSEL, label, raw, problem=str(exc)))
            continue
        raw_values = [str(value).strip(" ") for value in (row["image_file"], row["image"]) if (value or "").strip()]
        sources = [value.lstrip("/").removeprefix(MEDIA_URL.lstrip("/")) for value in raw_values]
        # The legacy site put the value in a URL, so it can be percent-encoded while the file name is not.
        decoded = [path for path in map(media_path, map(unquote, sources)) if path]
        references.append(MediaReference(KIND_CAROUSEL, label, target, _unique([*sources, *decoded, target])))
    return references


def item_image_references(
    rows: Iterable[dict[str, Any]], mapping: SourceMapping = DEFAULT_SOURCE_MAPPING
) -> list[MediaReference]:
    references = []
    for row in rows:
        image_id = int(row["id"])
        target = legacy_image_path(row["iipimage"], row["image"], image_id=image_id, mapping=mapping)
        label = f"digipal_image:{image_id}"
        override = mapping.item_image_path_overrides.get(image_id)
        values = (override.iipimage,) if override else (row["iipimage"], row["image"])
        if not target:
            unmapped = next((str(value).strip() for value in values if (value or "").strip()), None)
            if unmapped:
                problem = "Unsupported image path; the row was imported without an image."
                references.append(MediaReference(KIND_ITEM_IMAGES, label, unmapped, problem=problem))
            continue
        raw = next(str(value).strip() for value in values if legacy_image_path(value))
        suffix = PurePosixPath(target).suffix
        converted = str(PurePosixPath(raw).with_suffix(suffix))
        originals = _unique([raw, raw.removeprefix("jp2/")]) if converted != raw else ()
        references.append(MediaReference(KIND_ITEM_IMAGES, label, target, _unique([converted, target]), originals))
    return references


def html_references(
    kind: str, row: str, html: str | None, instance_netlocs: frozenset[str] = frozenset()
) -> list[MediaReference]:
    """References to ``/media/...`` files in imported HTML; those on other hosts are marked external."""

    references = []
    for match in _MEDIA_ATTR_RE.finditer(html or ""):
        url = html_unescape(match.group("url")).strip()
        try:
            parsed = urlparse(url)
            netloc = (parsed.hostname or "").removeprefix("www.")
        except ValueError:
            continue
        if parsed.scheme not in ("", "http", "https"):
            continue
        # A trailing slash is a link to a directory, not to a file.
        if not parsed.path.startswith(MEDIA_URL) or parsed.path.endswith("/"):
            continue
        if netloc and netloc not in instance_netlocs:
            references.append(MediaReference(kind, row, url, external=True))
            continue
        path = media_path(unquote(parsed.path.removeprefix(MEDIA_URL)))
        if path is None:
            references.append(MediaReference(kind, row, url, problem=f"Unsafe media path: {url!r}"))
        else:
            references.append(MediaReference(kind, row, path, (path,)))
    return references


def copy_media(
    references: Iterable[MediaReference],
    *,
    legacy_media_root: Path,
    target_media_root: Path,
    legacy_image_root: Path | None = None,
    execute: bool = False,
    overwrite: bool = False,
) -> list[MediaFile]:
    """Copy each referenced file once and report its status; without ``execute``, only report."""

    by_target: dict[str, list[MediaReference]] = {}
    files: list[MediaFile] = []
    for reference in references:
        if reference.problem:
            files.append(
                MediaFile(reference.target, STATUS_INVALID, detail=reference.problem, referenced_by=[reference.row])
            )
        elif reference.external:
            files.append(MediaFile(reference.target, STATUS_EXTERNAL, referenced_by=[reference.row]))
        else:
            by_target.setdefault(reference.target, []).append(reference)

    image_roots = [root for root in (legacy_image_root, legacy_media_root) if root is not None]
    for target, target_references in by_target.items():
        file = MediaFile(target, STATUS_MISSING, referenced_by=list(_unique(ref.row for ref in target_references)))
        try:
            _copy_one(
                file,
                target_references,
                legacy_media_root=legacy_media_root,
                image_roots=image_roots,
                target_media_root=target_media_root,
                execute=execute,
                overwrite=overwrite,
            )
        except OSError as exc:
            file.status, file.detail = STATUS_ERROR, str(exc)
        files.append(file)
    return files


def _copy_one(
    file: MediaFile,
    references: list[MediaReference],
    *,
    legacy_media_root: Path,
    image_roots: list[Path],
    target_media_root: Path,
    execute: bool,
    overwrite: bool,
) -> None:
    destination = target_media_root / file.target
    sources: list[Path] = []
    unconverted: Path | None = None
    for reference in references:
        roots = image_roots if reference.kind == KIND_ITEM_IMAGES else [legacy_media_root]
        source = _first_file(roots, reference.sources)
        if source is not None and source not in sources:
            sources.append(source)
        unconverted = unconverted or _first_file(roots, reference.unconverted_sources)

    if not sources:
        if destination.is_file():
            file.status = STATUS_TARGET_ONLY
        elif unconverted is not None:
            file.status, file.source = STATUS_NEEDS_CONVERSION, str(unconverted)
            file.detail = f"Only the original exists; convert it to {destination.suffix} at the target path."
        return

    source = sources[0]
    file.source = str(source)
    file.size = source.stat().st_size
    different = next((other for other in sources[1:] if not filecmp.cmp(source, other, shallow=False)), None)
    if different is not None:
        file.status, file.detail = STATUS_CONFLICT, f"A different legacy file maps to the same path: {different}"
    elif destination.exists() and filecmp.cmp(source, destination):
        file.status = STATUS_UNCHANGED
    elif destination.exists() and not overwrite:
        file.status, file.detail = STATUS_CONFLICT, "The target already has a different file at this path."
    elif not execute:
        file.status = STATUS_TO_COPY
    else:
        _copy_file(source, destination)
        file.status = STATUS_COPIED


def _copy_file(source: Path, destination: Path) -> None:
    """Copy through a temporary name, so an interrupted run never leaves a partial file in place."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".copy-{os.getpid()}.part")
    try:
        # Not copy2: a private legacy file mode would hide the file from nginx and SIPI. The
        # modification time is kept so that a re-run compares large files without reading them.
        shutil.copyfile(source, partial)
        stat = source.stat()
        os.utime(partial, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def _first_file(roots: Iterable[Path], paths: tuple[str, ...]) -> Path | None:
    return next((root / path for root in roots for path in paths if (root / path).is_file()), None)


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def collect_references(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    kinds: Iterable[str],
    *,
    source_mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
    instance_netlocs: frozenset[str] = frozenset(),
) -> list[MediaReference]:
    references: list[MediaReference] = []
    for kind in kinds:
        if kind == KIND_CAROUSEL:
            rows = fetch_rows(legacy_conn, "SELECT id, image_file, image FROM digipal_carouselitem ORDER BY id")
            references.extend(carousel_references(rows))
        elif kind == KIND_ITEM_IMAGES:
            rows = fetch_rows(legacy_conn, "SELECT id, iipimage, image FROM digipal_image ORDER BY id")
            references.extend(item_image_references(rows, source_mapping))
        else:
            for table, column in HTML_COLUMNS[kind]:
                query = sql.SQL(
                    "SELECT id, {column} AS html FROM {table} WHERE {column} LIKE '%/media/%' ORDER BY id"
                ).format(column=sql.Identifier(column), table=sql.Identifier(table))
                for row in fetch_rows(target_conn, query):
                    label = f"{table}:{row['id']}"
                    references.extend(html_references(kind, label, row["html"], instance_netlocs))
    return references


def audit_checks(
    legacy_conn: Connection[Any],
    target_conn: Connection[Any],
    kinds: Iterable[str],
    source_mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
) -> list[CheckResult]:
    """The audit checks proving that the target rows hold the paths the files are copied to."""

    checks = []
    if KIND_CAROUSEL in kinds:
        checks.append(check_carousel_image_paths(legacy_conn, target_conn))
    if "publications" in kinds:
        checks.append(check_publication_media_paths(target_conn))
    if KIND_ITEM_IMAGES in kinds:
        checks.append(check_item_image_fields(legacy_conn, target_conn, source_mapping))
    return checks


def run_media_copy(
    *,
    legacy_url: str,
    target_url: str,
    legacy_media_root: Path,
    target_media_root: Path,
    legacy_image_root: Path | None = None,
    kinds: tuple[str, ...] = MEDIA_KINDS,
    execute: bool = False,
    overwrite: bool = False,
    source_mapping: SourceMapping = DEFAULT_SOURCE_MAPPING,
    instance_netlocs: frozenset[str] = frozenset(),
) -> MediaCopyReport:
    for label, root in (
        ("Legacy media root", legacy_media_root),
        ("Legacy image root", legacy_image_root),
        ("Target media root", target_media_root),
    ):
        if root is not None and not root.is_dir():
            raise LegacyMediaError(f"{label} is not a directory: {root}")

    legacy_tables = {
        table
        for kind, table in ((KIND_CAROUSEL, "digipal_carouselitem"), (KIND_ITEM_IMAGES, "digipal_image"))
        if kind in kinds
    }
    target_tables = {table for kind in kinds for table, _column in HTML_COLUMNS.get(kind, ())}
    if KIND_CAROUSEL in kinds:
        target_tables.add("publications_carouselitem")
    if KIND_ITEM_IMAGES in kinds:
        target_tables.add("manuscripts_itemimage")

    try:
        legacy_conn = psycopg.connect(legacy_url)
        target_conn = psycopg.connect(target_url)
    except psycopg.Error as exc:
        raise LegacyMediaError(f"Could not connect to legacy/target databases: {exc}") from exc

    configure_read_only_session(legacy_conn)
    configure_read_only_session(target_conn)
    with legacy_conn, target_conn:
        legacy_db, target_db = database_name(legacy_conn), database_name(target_conn)
        if legacy_db == target_db:
            raise LegacyMediaError("Legacy and target database URLs point at the same database.")
        try:
            require_tables(legacy_conn, legacy_tables, database_label=f"legacy database {legacy_db}")
            require_tables(target_conn, target_tables, database_label=f"target database {target_db}")
        except LegacyMigrationAuditError as exc:
            raise LegacyMediaError(str(exc)) from exc
        references = collect_references(
            legacy_conn, target_conn, kinds, source_mapping=source_mapping, instance_netlocs=instance_netlocs
        )
        checks = audit_checks(legacy_conn, target_conn, kinds, source_mapping)

    files = copy_media(
        references,
        legacy_media_root=legacy_media_root,
        target_media_root=target_media_root,
        legacy_image_root=legacy_image_root,
        execute=execute,
        overwrite=overwrite,
    )
    return MediaCopyReport(dry_run=not execute, kinds=kinds, files=files, checks=checks)


def render_media_report_json(report: MediaCopyReport, *, problems_only: bool = False) -> str:
    return json.dumps(report.to_dict(problems_only=problems_only), indent=2, default=str)

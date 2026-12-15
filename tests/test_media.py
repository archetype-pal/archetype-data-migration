import json
import os

import pytest

from commands.copy_legacy_media import main as copy_main
from migration_toolkit.audit import CheckResult
from migration_toolkit.media import (
    MEDIA_KINDS,
    LegacyMediaError,
    MediaCopyReport,
    MediaFile,
    carousel_references,
    collect_references,
    copy_media,
    html_references,
    item_image_references,
    media_path,
    run_media_copy,
)
from migration_toolkit.source_mapping import ImagePathOverride, SourceMapping


@pytest.fixture
def roots(tmp_path):
    legacy, target = tmp_path / "legacy", tmp_path / "target"
    legacy.mkdir()
    target.mkdir()
    return {"legacy_media_root": legacy, "target_media_root": target}


def write(root, path, content="data"):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    return file


def carousel_row(image, image_file="", row_id=1):
    return {"id": row_id, "image_file": image_file, "image": image}


def image_row(iipimage, image="", row_id=1):
    return {"id": row_id, "iipimage": iipimage, "image": image}


def statuses(files):
    return {file.target: file.status for file in files}


def test_carousel_file_moves_to_its_imported_path(roots):
    write(roots["legacy_media_root"], "uploads/Carousel/browse.jpg", "browse")
    references = carousel_references([carousel_row("/media/uploads/Carousel/browse.jpg")])

    files = copy_media(references, **roots, execute=True)

    assert statuses(files) == {"carousel/browse.jpg": "copied"}
    assert files[0].referenced_by == ["digipal_carouselitem:1"]
    assert (roots["target_media_root"] / "carousel/browse.jpg").read_text() == "browse"


def test_carousel_url_encoded_path_finds_the_decoded_file(roots):
    write(roots["legacy_media_root"], "uploads/Carousel/a seal.jpg")
    references = carousel_references([carousel_row("/media/uploads/Carousel/a%20seal.jpg")])

    # The backend quotes the stored name again in its URL, so the target keeps the imported name.
    assert statuses(copy_media(references, **roots)) == {"carousel/a%20seal.jpg": "to_copy"}


def test_invalid_carousel_path_is_reported(roots):
    files = copy_media(carousel_references([carousel_row("/media/../secret.jpg")]), **roots, execute=True)

    assert [file.status for file in files] == ["invalid"]
    assert "unsafe segment" in files[0].detail


def test_dry_run_copies_nothing(roots):
    write(roots["legacy_media_root"], "uploads/a.jpg", "12345")
    files = copy_media(html_references("pages", "pages_page:1", '<img src="/media/uploads/a.jpg">'), **roots)

    assert (files[0].status, files[0].size) == ("to_copy", 5)
    assert list(roots["target_media_root"].iterdir()) == []


def test_second_run_changes_nothing(roots):
    write(roots["legacy_media_root"], "uploads/a.jpg")
    references = html_references("pages", "pages_page:1", '<img src="/media/uploads/a.jpg">')

    assert statuses(copy_media(references, **roots, execute=True)) == {"uploads/a.jpg": "copied"}
    assert statuses(copy_media(references, **roots, execute=True)) == {"uploads/a.jpg": "unchanged"}
    assert [path.name for path in (roots["target_media_root"] / "uploads").iterdir()] == ["a.jpg"]


def test_copied_file_is_readable_even_when_the_legacy_one_was_private(roots):
    source = write(roots["legacy_media_root"], "uploads/a.jpg")
    source.chmod(0o600)
    previous = os.umask(0o022)
    try:
        copy_media(html_references("pages", "p:1", '<img src="/media/uploads/a.jpg">'), **roots, execute=True)
    finally:
        os.umask(previous)

    copied = roots["target_media_root"] / "uploads/a.jpg"
    assert copied.stat().st_mode & 0o777 == 0o644
    assert copied.stat().st_mtime == source.stat().st_mtime


def test_different_target_file_is_kept_unless_overwrite(roots):
    write(roots["legacy_media_root"], "uploads/a.jpg", "legacy")
    target = write(roots["target_media_root"], "uploads/a.jpg", "edited later")
    references = html_references("pages", "p:1", '<img src="/media/uploads/a.jpg">')

    assert statuses(copy_media(references, **roots, execute=True)) == {"uploads/a.jpg": "conflict"}
    assert target.read_text() == "edited later"
    assert statuses(copy_media(references, **roots, execute=True, overwrite=True)) == {"uploads/a.jpg": "copied"}
    assert target.read_text() == "legacy"


def test_two_different_legacy_files_for_one_target_are_a_conflict(roots):
    write(roots["legacy_media_root"], "uploads/Carousel/a.jpg", "one")
    write(roots["legacy_media_root"], "carousel/a.jpg", "two")
    references = carousel_references(
        [carousel_row("/media/uploads/Carousel/a.jpg"), carousel_row("/media/carousel/a.jpg", row_id=2)]
    )

    files = copy_media(references, **roots, execute=True)

    assert statuses(files) == {"carousel/a.jpg": "conflict"}
    assert files[0].referenced_by == ["digipal_carouselitem:1", "digipal_carouselitem:2"]
    assert not (roots["target_media_root"] / "carousel/a.jpg").exists()


def test_missing_and_target_only_files(roots):
    write(roots["target_media_root"], "uploads/new.jpg")
    html = '<img src="/media/uploads/new.jpg"><img src="/media/uploads/gone.jpg">'

    files = copy_media(html_references("publications", "p:1", html), **roots, execute=True)

    assert statuses(files) == {"uploads/new.jpg": "target_only", "uploads/gone.jpg": "missing"}
    assert [file.ok for file in files] == [True, False]


def test_copy_error_is_reported_and_does_not_stop_the_run(roots):
    write(roots["legacy_media_root"], "uploads/a.jpg")
    write(roots["legacy_media_root"], "docs/b.pdf")
    write(roots["target_media_root"], "uploads", "a file where a directory is needed")
    html = '<img src="/media/uploads/a.jpg"><a href="/media/docs/b.pdf">b</a>'

    files = copy_media(html_references("publications", "p:1", html), **roots, execute=True)

    assert statuses(files) == {"uploads/a.jpg": "error", "docs/b.pdf": "copied"}


def test_html_references_cover_local_files_only():
    html = """
      <img src="/media/uploads/Help page/a.jpg?x=1#top"> <a href='/media/uploads/b%20c.pdf'>pdf</a>
      <img src="/media/uploads/x:y&amp;z.jpg"> <a href="https://www.legacy.example/media/uploads/own.pdf">own</a>
      <img src="http://www.digipal.eu/media/uploads/external.jpg"> <img src="/static/img/logo.png">
      <a href="/media/uploads/">directory</a> <a href="mailto:someone@example.org">mail</a>
    """

    references = html_references("publications", "p:1", html, frozenset({"legacy.example"}))

    assert [reference.target for reference in references if reference.external] == [
        "http://www.digipal.eu/media/uploads/external.jpg"
    ]
    assert [reference.target for reference in references if not reference.external] == [
        "uploads/Help page/a.jpg",
        "uploads/b c.pdf",
        "uploads/x:y&z.jpg",
        "uploads/own.pdf",
    ]
    assert html_references("publications", "p:1", None) == []


def test_html_reference_can_contain_the_other_quote():
    html = """
      <img src=""><img src="/media/uploads/King's seal.jpg"> <a href='/media/uploads/the "big" one.pdf'>pdf</a>
    """

    assert [reference.target for reference in html_references("publications", "p:1", html)] == [
        "uploads/King's seal.jpg",
        'uploads/the "big" one.pdf',
    ]


def test_media_on_another_host_is_listed_but_not_a_problem(roots):
    html = '<img src="http://www.modelsofauthority.ac.uk/media/uploads/d.jpg">'

    files = copy_media(html_references("descriptions", "d:1", html), **roots, execute=True)

    assert statuses(files) == {"http://www.modelsofauthority.ac.uk/media/uploads/d.jpg": "external"}
    assert files[0].ok


def test_html_reference_cannot_leave_the_media_root():
    references = html_references("pages", "p:1", '<img src="/media/%2e%2e/settings.py">')

    assert "Unsafe media path" in references[0].problem


@pytest.mark.parametrize(
    ("value", "expected"),
    [("/uploads//a.jpg", "uploads/a.jpg"), ("../a.jpg", None), ("a\\b.jpg", None), ("a\0.jpg", None), ("", None)],
)
def test_media_path(value, expected):
    assert media_path(value) == expected


def test_item_images_come_from_the_image_root_then_the_media_root(tmp_path, roots):
    images = tmp_path / "images"
    write(images, "jp2/moa/one.jp2", "one")
    write(roots["legacy_media_root"], "uploads/images/two.jpg", "two")
    references = item_image_references(
        [image_row("jp2/moa/one.tif"), image_row("", "uploads/images/two.jpg", 2), image_row(None, None, 3)]
    )

    files = copy_media(references, **roots, legacy_image_root=images, execute=True)

    assert statuses(files) == {"moa/one.jp2": "copied", "uploads/images/two.jpg": "copied"}
    assert (roots["target_media_root"] / "moa/one.jp2").read_text() == "one"


def test_unconverted_scan_is_reported_not_copied_under_the_wrong_format(roots):
    write(roots["legacy_media_root"], "jp2/moa/one.tif")

    files = copy_media(item_image_references([image_row("jp2/moa/one.tif")]), **roots, execute=True)

    assert statuses(files) == {"moa/one.jp2": "needs_conversion"}
    assert not (roots["target_media_root"] / "moa/one.jp2").exists()


def test_item_image_with_an_unsupported_path_is_reported(roots):
    rows = [image_row("/m/abs.tif"), image_row("", "jp2/a/b", 2), image_row(" ", None, 3)]

    files = copy_media(item_image_references(rows), **roots, execute=True)

    assert statuses(files) == {"/m/abs.tif": "invalid", "jp2/a/b": "invalid"}


def test_item_image_uses_the_source_mapping_override(roots):
    write(roots["legacy_media_root"], "jp2/moa/good.jp2")
    mapping = SourceMapping(item_image_path_overrides={1: ImagePathOverride("jp2/moa/good.tif", "tampered row")})

    files = copy_media(item_image_references([image_row("jp2/bad;.tif")], mapping), **roots)

    assert statuses(files) == {"moa/good.jp2": "to_copy"}


def test_collect_references_reads_paths_from_both_databases(monkeypatch):
    rows = {
        "digipal_carouselitem": [carousel_row("/media/uploads/Carousel/a.jpg")],
        "digipal_image": [image_row("jp2/b.jp2")],
    }

    def fake_rows(conn, query):
        if conn == "legacy":
            return next(value for table, value in rows.items() if table in query)
        table = query.as_string(None).split('FROM "')[1].split('"')[0]
        return [{"id": 7, "html": f'<img src="/media/uploads/{table}.jpg">'}]

    monkeypatch.setattr("migration_toolkit.media.fetch_rows", fake_rows)

    targets = {reference.target for reference in collect_references("legacy", "target", MEDIA_KINDS)}

    assert targets == {
        "carousel/a.jpg",
        "b.jp2",
        "uploads/publications_publication.jpg",
        "uploads/pages_page.jpg",
        "uploads/manuscripts_historicalitemdescription.jpg",
        "uploads/scribes_handdescription.jpg",
    }


def test_report_fails_on_a_failed_audit_check():
    files = [MediaFile("carousel/a.jpg", "unchanged")]

    assert MediaCopyReport(True, ("carousel",), files).status == "ok"
    failed = CheckResult("carousel_image_paths", "Carousel image paths", "fail", "mismatch")
    assert MediaCopyReport(True, ("carousel",), files, [failed]).status == "fail"


def test_run_rejects_a_root_that_is_not_a_directory(tmp_path):
    with pytest.raises(LegacyMediaError, match="Legacy media root is not a directory"):
        run_media_copy(legacy_url="", target_url="", legacy_media_root=tmp_path / "nope", target_media_root=tmp_path)


def test_cli_writes_every_file_to_the_manifest_and_prints_problems(tmp_path, monkeypatch, capsys):
    calls = {}

    def fake_run(**kwargs):
        calls.update(kwargs)
        files = [MediaFile("carousel/a.jpg", "to_copy", size=3), MediaFile("uploads/b.jpg", "missing")]
        return MediaCopyReport(not kwargs["execute"], kwargs["kinds"], files)

    monkeypatch.setattr("commands.copy_legacy_media.run_media_copy", fake_run)
    manifest = tmp_path / "reports" / "media.json"
    arguments = ["--legacy-media-root", "/legacy", "--target-media-root", "/target", "--manifest", str(manifest)]

    assert copy_main([*arguments, "--kind", "carousel", "--kind", "publications"]) == 1

    assert calls["kinds"] == ("carousel", "publications")
    assert calls["execute"] is False
    assert len(json.loads(manifest.read_text())["files"]) == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["counts"] == {"missing": 1, "to_copy": 1}
    assert printed["bytes_to_copy"] == 3
    assert [file["target"] for file in printed["problems"]] == ["uploads/b.jpg"]


def test_cli_requires_both_roots(monkeypatch, capsys):
    monkeypatch.delenv("LEGACY_MEDIA_ROOT", raising=False)
    monkeypatch.delenv("TARGET_MEDIA_ROOT", raising=False)

    with pytest.raises(SystemExit):
        copy_main([])
    assert "--legacy-media-root" in capsys.readouterr().err

from types import SimpleNamespace

import pytest

from migration_toolkit.audit import check_repository_copyright_notices
from migration_toolkit.copyright_notices import copyright_notice
from migration_toolkit.importer import (
    PHASE_IMPORTERS,
    PHASE_ORDER,
    PHASE_TARGET_TABLES,
    import_copyright_notices,
    restricted_image_profile,
)

CC = "https://creativecommons.org/licenses/by-nc/4.0/"


@pytest.mark.parametrize(
    ("html", "attribution", "rights_statement"),
    [
        (None, "", ""),
        ("<p>&nbsp;</p><!-- none -->", "", ""),
        (
            "<p>&copy; British Library Board.</p>\n<p>All rights reserved.<br>Ask first.</p>",
            "© British Library Board. All rights reserved. Ask first.",
            "",
        ),
        ("<style>p{}</style><p>The <em>N</em>LS</p>", "The NLS", ""),
        ('See <a href="https://www.nls.uk/">the library</a>.', "See the library (https://www.nls.uk/).", ""),
        ('See <a href="https://www.nls.uk/">https://www.nls.uk/</a>', "See https://www.nls.uk/", ""),
        ('Write to <a href="mailto:a@example.org">us</a>', "Write to us (a@example.org)", ""),
        (f'Under a <a href="{CC}">CC licence</a>.', "Under a CC licence.", CC),
        (f'<a href="{CC}"><img alt="CC BY-NC" src="x.png"></a>', "CC BY-NC", CC),
        (f"Under {CC}.", f"Under {CC}.", CC),
        (
            f'<a href="{CC}">One</a> or <a href="https://rightsstatements.org/vocab/InC/1.0/">two</a>',
            f"One ({CC}) or two (https://rightsstatements.org/vocab/InC/1.0/)",
            "",
        ),
        (f'<a href="{CC}">CC BY-NC</a>: ask first', "CC BY-NC: ask first", CC),
        (f'<a href="{CC}">CC BY-NC</a><sup>1</sup>', "CC BY-NC1", CC),
        ('See <a href="/about/copyright/">our policy</a>', "See our policy", ""),
        ('<a href="https://www.nls.uk/">Unclosed', "Unclosed (https://www.nls.uk/)", ""),
    ],
)
def test_copyright_notice(html, attribution, rights_statement):
    assert copyright_notice(html)[:2] == (attribution, rights_statement)


def test_a_licence_too_long_for_its_field_stays_in_the_text():
    address = CC + "x" * 200

    notice = copyright_notice(f'<a href="{address}">Licence</a>')

    assert notice[:2] == (f"Licence ({address})", "")


def test_a_link_to_the_legacy_site_is_listed_as_dropped():
    notice = copyright_notice('<a href="/about/copyright/">Policy</a>, <a href="#top">top</a>')

    assert notice.dropped_links == ("/about/copyright/",)


def test_the_phase_runs_after_repositories_and_can_fill_a_database_imported_before():
    assert PHASE_ORDER.index("copyright_notices") == PHASE_ORDER.index("core_vocabularies") + 1
    assert PHASE_TARGET_TABLES["copyright_notices"] == ()
    assert PHASE_IMPORTERS["copyright_notices"] is import_copyright_notices


def test_the_phase_fills_only_repositories_without_a_notice(monkeypatch):
    legacy = [
        {"id": 1, "copyright_notice": f'<p>Under <a href="{CC}">CC BY-NC</a>, see <a href="/terms/">terms</a></p>'},
        {"id": 2, "copyright_notice": "<p>Legacy words</p>"},
        {"id": 3, "copyright_notice": None},
    ]
    written = []
    monkeypatch.setattr(
        "migration_toolkit.importer.fetch_rows",
        lambda _conn, query, _params=None: legacy if "digipal_repository" in query else [{"id": 1}, {"id": 3}],
    )
    monkeypatch.setattr(
        "migration_toolkit.importer.insert_rows", lambda _conn, _query, rows: written.extend(rows) or len(rows)
    )
    ctx = SimpleNamespace(legacy_conn=None, target_conn=None, phase_warnings=[])

    assert import_copyright_notices(ctx) == {"manuscripts_repository": 1}
    assert written == [{"id": 1, "attribution": "Under CC BY-NC, see terms", "rights_statement": CC}]
    assert len(ctx.phase_warnings) == 1
    assert "repository 1" in ctx.phase_warnings[0]
    assert "/terms/" in ctx.phase_warnings[0]


@pytest.mark.parametrize(
    ("attribution", "status", "reason"),
    [("Old words", "ok", None), ("", "warn", "missing_notice"), ("New words", "warn", "changed_notice")],
)
def test_the_audit_warns_about_a_notice_that_differs(monkeypatch, attribution, status, reason):
    rows = iter(
        (
            [{"id": 1, "copyright_notice": "<p>Old words</p>"}, {"id": 2, "copyright_notice": ""}],
            [
                {"id": 1, "attribution": attribution, "rights_statement": ""},
                {"id": 2, "attribution": "Added by staff", "rights_statement": ""},
            ],
        )
    )
    monkeypatch.setattr("migration_toolkit.audit._dict_rows", lambda *_args: next(rows))

    result = check_repository_copyright_notices(None, None)

    assert result.status == status
    assert [problem["reason"] for problem in result.details or []] == ([reason] if reason else [])


def test_restricted_images_are_counted_by_repository(monkeypatch):
    rows = [{"repository_id": 4, "repository": "BL", "permission": "private", "image_count": 2, "image_ids": "7,9"}]
    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", lambda *_args: rows)

    assert restricted_image_profile(None) == {"count": 2, "by_repository": rows}

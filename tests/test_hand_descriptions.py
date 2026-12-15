import pytest

from migration_toolkit.backend_contract import BackendContract
from migration_toolkit.hand_descriptions import (
    TargetHandDescription,
    TargetHandDescriptions,
    convert_markup,
    convert_markup_with_report,
    description_content,
    hand_internal_note,
    old_hand_description,
    plan_hand_description_writes,
    plan_hand_descriptions,
    record_route,
)
from migration_toolkit.importer import (
    PHASE_IMPORTERS,
    PHASE_ORDER,
    PHASE_TARGET_TABLES,
    REQUIRED_LEGACY_TABLES,
    SOURCE_COUNT_SQL,
    ImportContext,
    ImportOptions,
    LegacyMigrationImportError,
    hand_descriptions_plan_warnings,
    import_hand_descriptions,
    legacy_hand_descriptions_plan,
    run_import,
    target_supports_hand_internal_note,
)


def test_convert_markup_shows_characters_bold_italic():
    source = 'The <span data-dpt="record" data-dpt-model="character">æ</span> is tall.'

    assert convert_markup(source) == "The <strong><em>æ</em></strong> is tall."


def test_convert_markup_shows_foreign_words_and_titles_italic():
    source = (
        'Ker, <span data-dpt="title" data-dpt-level="m" >Catalogue</span>, <span data-dpt="foreign">pace</span> Ker.'
    )

    assert convert_markup(source) == "Ker, <em>Catalogue</em>, <em>pace</em> Ker."


def test_convert_markup_moves_notes_to_numbered_endnotes():
    source = (
        '<p>First,<span data-dpt="note" data-dpt-place="bottom" data-dpt-n="16">Ker, '
        '<span data-dpt="title" data-dpt-level="m">Catalogue</span>, p. 66.</span> then second.'
        '<span data-dpt="note" data-dpt-place="bottom" data-dpt-n="21"> See <span data-dpt="ref" '
        'data-dpt-target="/digipal/hands/363/">G.65-1</span>. </span></p>'
    )

    assert convert_markup(source) == (
        "<p>First,<sup>1</sup> then second.<sup>2</sup></p>"
        '<ol><li>Ker, <em>Catalogue</em>, p. 66.</li><li>See <a href="/hands/363">G.65-1</a>.</li></ol>'
    )


def test_convert_markup_links_v2_hand_and_manuscript_pages():
    source = (
        'See <span data-dpt="ref" data-dpt-target="/digipal/hands/548/">G.294-1</span> and '
        '<span data-dpt="ref" data-dpt-target="/digipal/manuscripts/400/">S.1394</span>.'
    )

    assert convert_markup(source) == ('See <a href="/hands/548">G.294-1</a> and <a href="/manuscripts/400">S.1394</a>.')


def test_convert_markup_repairs_a_ref_tag_broken_in_the_source():
    source = 'documents and particularly <ref target="/digipal/manuscripts/1/"S.1399</span>, and all three'

    assert convert_markup(source) == 'documents and particularly <a href="/manuscripts/1">S.1399</a>, and all three'


def test_convert_markup_keeps_superscripts_and_small_caps():
    source = (
        's. x<span data-dpt="hi" data-dpt-rend="sup">2</span>, '
        'eu<span data-dpt="hi" data-dpt-rend="smallcap">g</span>enius'
    )

    assert convert_markup(source) == 's. x<sup>2</sup>, eu<span style="font-variant: small-caps">g</span>enius'


def test_convert_markup_keeps_only_the_text_of_graphs_headings_and_plain_highlights():
    source = (
        '<p><span data-dpt="heading" data-dpt-cat="words" data-dpt-level="2">Summary</span></p>'
        '<span data-dpt="record" data-dpt-model="graph">#66205</span> '
        '<span data-dpt="hi">[*but is this really Glossator 2?]</span>'
    )

    assert convert_markup_with_report(source) == (
        "<p>Summary</p>#66205 [*but is this really Glossator 2?]",
        [],
    )


def test_convert_markup_turns_an_empty_c_span_into_a_space():
    source = 'typical in Phase-II<span data-dpt="c"/>Square minuscule.'

    assert convert_markup(source) == "typical in Phase-II Square minuscule."


def test_convert_markup_keeps_plain_html_and_writes_entities_as_their_characters():
    source = (
        '<p><strong>Scribe:</strong> Ker 35<br /><span style="background-color: #ffe5b4;">Source:</span>'
        '&nbsp;<a href="http://www.le.ac.uk/em.htm#EM.SC.0216">EM</a> &amp; <em>s.</em> &#230; 1 & 2</p>'
    )

    assert convert_markup(source) == (
        '<p><strong>Scribe:</strong> Ker 35<br /><span style="background-color: #ffe5b4;">Source:</span>'
        '\xa0<a href="http://www.le.ac.uk/em.htm#EM.SC.0216">EM</a> &amp; <em>s.</em> \xe6 1 &amp; 2</p>'
    )


def test_convert_markup_escapes_a_bare_ampersand():
    assert convert_markup("<p>Ker 35, &c. and AT&T</p>") == "<p>Ker 35, &amp;c. and AT&amp;T</p>"


def test_convert_markup_leaves_a_space_for_block_tags_without_a_rule():
    source = "<div>Line one</div><div>Line two</div><h2>Head</h2>Text<table><tr><td>a</td><td>b</td></tr></table>c<hr>d"

    content, unknown = convert_markup_with_report(source)

    assert content == "Line one Line two Head Text a b c d"
    assert set(unknown) == {"div", "h2", "table", "tr", "td", "hr"}


def test_convert_markup_drops_the_content_of_script_style_and_title():
    content, unknown = convert_markup_with_report(
        "<style>p { color: red }</style>Kept<script>alert(1)</script> text<title>Page <b>title</b></title>"
    )

    assert content == "Kept text"
    assert unknown == ["style", "script", "title"]


def test_convert_markup_gives_plain_links_to_v2_pages_their_new_address():
    content, unknown = convert_markup_with_report(
        '<a href="/digipal/hands/12/">Hand</a>, <a href="/digipal/search/?q=1">search</a> and '
        '<a href="http://example.org/digipal/x">elsewhere</a>'
    )

    assert content == ('<a href="/hands/12">Hand</a>, search and <a href="http://example.org/digipal/x">elsewhere</a>')
    assert unknown == ["link /digipal/search/?q=1"]


def test_convert_markup_keeps_the_text_of_markup_without_a_rule_and_reports_it():
    source = (
        '<span data-dpt="stint">Main</span> <span data-dpt="ref" data-dpt-target="/digipal/search/">search</span> '
        '<span data-dpt="hi" data-dpt-rend="bold">bold</span> <span data-dpt="record" data-dpt-model="hand">H</span> '
        "<font>old</font>"
    )

    assert convert_markup_with_report(source) == (
        "Main search bold H old",
        ["span stint", "ref /digipal/search/", "hi bold", "record hand", "font"],
    )


def test_convert_markup_closes_unclosed_elements_and_drops_stray_end_tags():
    assert convert_markup("<p>Open <em>emphasis</p></span> tail") == "<p>Open <em>emphasis</em></p> tail"


@pytest.mark.parametrize("value", (None, "", "   "))
def test_convert_markup_returns_blank_for_empty_values(value):
    assert convert_markup(value) == ""


@pytest.mark.parametrize(
    ("target", "expected"),
    (
        ("/digipal/hands/222/", "/hands/222"),
        ("/digipal/hands/222", "/hands/222"),
        ("/digipal/manuscripts/1/", "/manuscripts/1"),
        ("/digipal/scribes/4/", None),
        ("https://example.org/digipal/hands/1/", None),
        (None, None),
    ),
)
def test_record_route_maps_only_v2_hand_and_manuscript_pages(target, expected):
    assert record_route(target) == expected


def test_description_content_puts_the_label_on_top():
    assert description_content(" Item #219 ", "<p>A round hand</p>") == (
        "<p><strong>Item #219</strong></p><p>A round hand</p>"
    )
    assert description_content("A < B", "text") == "<p><strong>A &lt; B</strong></p>text"
    assert description_content(None, "<p>A round hand</p>") == "<p>A round hand</p>"
    assert description_content("  ", "text") == "text"


def test_hand_internal_note_prefixes_each_note_and_joins_them_with_a_blank_line():
    row = {"display_note": " Shown note ", "internal_note": "CHECK this", "comments": "Ker 35\nsecond line"}

    assert hand_internal_note(row) == (
        "[Display note] Shown note\n\n[Internal note] CHECK this\n\n[Comments] Ker 35\nsecond line"
    )


def test_hand_internal_note_skips_empty_notes():
    assert hand_internal_note({"display_note": None, "internal_note": "  ", "comments": "Ker 35"}) == (
        "[Comments] Ker 35"
    )
    assert hand_internal_note({"display_note": None, "internal_note": "", "comments": None}) == ""


def test_old_hand_description_matches_what_the_previous_importer_wrote():
    row = {"display_note": "Upright", "internal_note": " Checked ", "comments": None}

    assert old_hand_description(row) == "Upright\n\nChecked"
    assert old_hand_description({"display_note": " ", "internal_note": None, "comments": None}) == ""


def _description(row_id, hand_id, source_id, description, label=None):
    return {"id": row_id, "hand_id": hand_id, "source_id": source_id, "label": label, "description": description}


def _hand(hand_id, display_note=None, internal_note=None, comments=None):
    return {"id": hand_id, "display_note": display_note, "internal_note": internal_note, "comments": comments}


def _apply(target, writes):
    for description_id in writes.removed:
        del target.descriptions[description_id]
    for description_id, hand_id, source_id, content in writes.new_descriptions:
        target.descriptions[description_id] = TargetHandDescription(hand_id, source_id, content)
    target.internal_notes.update(writes.internal_notes)


def test_plan_hand_descriptions_converts_content_and_keeps_ids_hands_and_sources():
    plan = plan_hand_descriptions(
        [
            _description(1808, 299, 7, '<p><span data-dpt="foreign">pace</span></p>', label="EM Hand: 1"),
            _description(12, 5, None, '<span data-dpt="stint">Main</span>'),
        ],
        [_hand(299, comments=" Ker 35 "), _hand(5), _hand(6, internal_note="CHECK", display_note="Shown")],
    )

    assert [(row.id, row.hand_id, row.source_id, row.content) for row in plan.descriptions] == [
        (12, 5, None, "Main"),
        (1808, 299, 7, "<p><strong>EM Hand: 1</strong></p><p><em>pace</em></p>"),
    ]
    assert [(note.hand_id, note.internal_note, note.old_description) for note in plan.notes] == [
        (6, "[Display note] Shown\n\n[Internal note] CHECK", "Shown\n\nCHECK"),
        (299, "[Comments] Ker 35", "Ker 35"),
    ]
    assert dict(plan.unknown_markup) == {"span stint": 1}


def test_plan_hand_description_writes_fills_a_fresh_target():
    plan = plan_hand_descriptions(
        [_description(12, 5, 11, "Stokes text"), _description(13, 6, None, "No source")],
        [_hand(5, comments="Working note"), _hand(6)],
    )
    target = TargetHandDescriptions(internal_notes={5: "", 6: ""}, sources={11}, descriptions={})

    writes = plan_hand_description_writes(plan, target)

    assert writes.removed == []
    assert writes.new_descriptions == [(12, 5, 11, "Stokes text"), (13, 6, None, "No source")]
    assert writes.internal_notes == {5: "[Comments] Working note"}
    assert set(writes.skipped.values()) == {0}


def test_plan_hand_description_writes_replaces_old_note_rows_on_a_database_imported_before():
    plan = plan_hand_descriptions(
        [
            _description(1, 5, 11, "Stokes on hand 5"),
            _description(2, 6, 11, "Stokes on hand 6"),
            _description(3, 7, 11, "Stokes on hand 7"),
        ],
        [
            _hand(5, display_note="Upright", internal_note=" Checked "),
            _hand(6, comments="Edited later"),
            _hand(7, comments="Ker 12"),
        ],
    )
    target = TargetHandDescriptions(
        internal_notes={5: "", 6: "", 7: "", 8: ""},
        sources={11},
        descriptions={
            1: TargetHandDescription(5, None, "Upright\n\nChecked"),
            2: TargetHandDescription(8, None, "<p></p>"),
            4: TargetHandDescription(6, None, "Edited later, and cleaned up"),
            9: TargetHandDescription(7, None, "Ker 12"),
        },
    )

    writes = plan_hand_description_writes(plan, target)

    assert writes.removed == [1, 9]
    assert writes.unmatched == [4]
    assert writes.new_descriptions == [(1, 5, 11, "Stokes on hand 5"), (3, 7, 11, "Stokes on hand 7")]
    assert writes.internal_notes == {
        5: "[Display note] Upright\n\n[Internal note] Checked",
        6: "[Comments] Edited later",
        7: "[Comments] Ker 12",
    }
    assert writes.skipped["descriptions"] == 1


def test_plan_hand_description_writes_writes_nothing_on_a_second_run():
    plan = plan_hand_descriptions(
        [_description(1, 5, 11, "Stokes on hand 5"), _description(3, 7, None, "No source")],
        [_hand(5, display_note="Upright"), _hand(7, comments="Ker 12")],
    )
    target = TargetHandDescriptions(
        internal_notes={5: "", 7: ""},
        sources={11},
        descriptions={1: TargetHandDescription(5, None, "Upright"), 2: TargetHandDescription(7, None, "Ker 12")},
    )
    _apply(target, plan_hand_description_writes(plan, target))
    target.descriptions[3] = TargetHandDescription(7, None, "No source, edited in the backoffice")

    writes = plan_hand_description_writes(plan, target)

    assert (writes.removed, writes.new_descriptions, writes.internal_notes) == ([], [], {})
    assert writes.unmatched == [3]
    assert writes.skipped == {"old descriptions": 0, "descriptions": 1, "hands": 0, "sources": 0, "notes": 0}


def test_plan_hand_description_writes_leaves_a_v2_description_with_the_old_joined_text_alone_on_a_rerun():
    plan = plan_hand_descriptions([_description(12, 5, None, "Upright")], [_hand(5, display_note="Upright")])
    target = TargetHandDescriptions(internal_notes={5: ""}, sources=set(), descriptions={})
    _apply(target, plan_hand_description_writes(plan, target))

    writes = plan_hand_description_writes(plan, target)

    assert (writes.removed, writes.new_descriptions, writes.internal_notes, writes.unmatched) == ([], [], {}, [])
    assert set(writes.skipped.values()) == {0}


def test_plan_hand_description_writes_keeps_an_imported_sourced_description_edited_later():
    plan = plan_hand_descriptions([_description(1, 5, 11, "Stokes on hand 5")], [_hand(5, display_note="Upright")])
    target = TargetHandDescriptions(
        internal_notes={5: "[Display note] Upright"},
        sources={11},
        descriptions={1: TargetHandDescription(5, 11, "Stokes on hand 5, edited in the backoffice")},
    )

    writes = plan_hand_description_writes(plan, target)

    assert (writes.removed, writes.new_descriptions, writes.unmatched) == ([], [], [])
    assert set(writes.skipped.values()) == {0}


def test_plan_hand_description_writes_skips_a_v2_description_whose_id_a_kept_old_row_holds():
    plan = plan_hand_descriptions([_description(1, 5, None, "Stokes notes")], [_hand(5, comments="Working note")])
    target = TargetHandDescriptions(
        internal_notes={5: "Typed by an editor"},
        sources=set(),
        descriptions={1: TargetHandDescription(5, None, "Working note")},
    )

    writes = plan_hand_description_writes(plan, target)

    assert (writes.removed, writes.new_descriptions, writes.unmatched) == ([], [], [])
    assert writes.skipped["old descriptions"] == 1
    assert writes.skipped["descriptions"] == 1


def test_plan_hand_description_writes_lists_old_rows_on_v2_ids_and_skips_those_v2_descriptions():
    plan = plan_hand_descriptions(
        [_description(1, 5, 7, "Stokes on hand 5"), _description(2, 6, 7, "Stokes on hand 6")],
        [_hand(5, display_note="Upright"), _hand(6, comments="Ker 12")],
    )
    target = TargetHandDescriptions(
        internal_notes={5: "", 6: ""},
        sources={7},
        descriptions={
            1: TargetHandDescription(5, None, "Upright, edited in the backoffice"),
            2: TargetHandDescription(6, None, "Stokes on hand 6"),
        },
    )

    writes = plan_hand_description_writes(plan, target)

    assert writes.unmatched == [1, 2]
    assert (writes.removed, writes.new_descriptions) == ([], [])
    assert writes.skipped["descriptions"] == 2


def test_plan_hand_description_writes_keeps_old_rows_when_the_internal_note_has_other_text():
    plan = plan_hand_descriptions([], [_hand(5, comments="Working note")])
    target = TargetHandDescriptions(
        internal_notes={5: "Typed by an editor"},
        sources=set(),
        descriptions={40: TargetHandDescription(5, None, "Working note")},
    )

    writes = plan_hand_description_writes(plan, target)

    assert (writes.removed, writes.internal_notes) == ([], {})
    assert writes.skipped["old descriptions"] == 1


def test_plan_hand_description_writes_skips_rows_whose_hand_or_source_is_missing():
    plan = plan_hand_descriptions(
        [
            _description(1, 5, 99, "Unknown source"),
            _description(2, 6, 11, "Missing hand"),
            _description(3, None, 11, "No hand"),
        ],
        [_hand(6, comments="Missing hand note")],
    )
    target = TargetHandDescriptions(internal_notes={5: ""}, sources={11}, descriptions={})

    writes = plan_hand_description_writes(plan, target)

    assert (writes.new_descriptions, writes.internal_notes) == ([], {})
    assert writes.skipped == {"old descriptions": 0, "descriptions": 0, "hands": 2, "sources": 1, "notes": 1}


class _RecordingCursor:
    def __init__(self, statements):
        self.statements = statements

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def executemany(self, query, params):
        words = query.split()
        self.statements.append((words[0], words[1] if words[0] == "UPDATE" else words[2], list(params)))


class _RecordingConnection:
    def __init__(self):
        self.statements = []

    def cursor(self):
        return _RecordingCursor(self.statements)


def _context(target_conn, legacy_conn=None):
    return ImportContext(
        legacy_conn=legacy_conn,
        target_conn=target_conn,
        options=ImportOptions(),
        backend_contract=BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )


def test_import_hand_descriptions_deletes_inserts_and_fills_in_that_order(monkeypatch):
    target_rows = {
        "FROM scribes_hand": [{"id": 5, "internal_note": ""}, {"id": 6, "internal_note": "Typed by an editor"}],
        "FROM manuscripts_bibliographicsource": [{"id": 11}],
        "FROM scribes_handdescription": [
            {"id": 1, "hand_id": 5, "source_id": None, "content": "Upright"},
            {"id": 2, "hand_id": 6, "source_id": None, "content": "Ker 12"},
            {"id": 3, "hand_id": 6, "source_id": 11, "content": "Another hand's text"},
            {"id": 4, "hand_id": 5, "source_id": None, "content": "Upright, edited in the backoffice"},
        ],
    }
    reset_tables = []

    def fake_fetch_rows(_conn, query, _params=None):
        return target_rows[next(marker for marker in target_rows if query.endswith(marker))]

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)
    monkeypatch.setattr("migration_toolkit.importer.reset_sequences", lambda _conn, tables: reset_tables.append(tables))
    connection = _RecordingConnection()
    ctx = _context(connection)
    ctx.hand_descriptions_plan = plan_hand_descriptions(
        [_description(1, 5, 11, "Stokes on hand 5"), _description(3, 5, 11, "Clashes with hand 6's row")],
        [_hand(5, display_note="Upright"), _hand(6, comments="Ker 12"), _hand(7, comments="No such hand")],
    )

    counts = import_hand_descriptions(ctx)

    assert connection.statements == [
        ("DELETE", "scribes_handdescription", [(1,)]),
        ("INSERT", "scribes_handdescription", [(1, 5, 11, "Stokes on hand 5")]),
        ("UPDATE", "scribes_hand", [("[Display note] Upright", 5)]),
    ]
    assert reset_tables == [("scribes_handdescription",)]
    assert counts == {"scribes_handdescription": 1, "scribes_hand": 1}
    assert ctx.phase_warnings == [
        "Hand descriptions phase removed 1 old hand descriptions that held the hand notes; those notes are now in "
        "the hand's internal note.",
        "Hand descriptions phase left 1 hand descriptions with no source on hands that have v2 notes, because they "
        "do not match what the old importer wrote; they may still hold the notes, so check them by hand: 4",
        "Hand descriptions phase kept 1 old hand descriptions that hold the hand notes, because the hand's internal "
        "note already has other text.",
        "Hand descriptions phase skipped 1 descriptions whose id another description already uses.",
        "Hand descriptions phase skipped 1 hand notes whose hand is not in the target database.",
    ]


def test_legacy_hand_descriptions_plan_reads_descriptions_and_hand_notes(monkeypatch):
    queries = []

    def fake_fetch_rows(_conn, query, _params=None):
        queries.append(query)
        if "FROM digipal_handdescription" in query:
            return [_description(12, 5, 11, "Text", label="Main text")]
        return [_hand(5, internal_note="FIX")]

    monkeypatch.setattr("migration_toolkit.importer.fetch_rows", fake_fetch_rows)

    plan = legacy_hand_descriptions_plan(None)

    assert [row.content for row in plan.descriptions] == ["<p><strong>Main text</strong></p>Text"]
    assert [note.internal_note for note in plan.notes] == ["[Internal note] FIX"]
    assert "label" in queries[0] and "source_id" in queries[0]
    assert "display_note" in queries[1] and "comments" in queries[1]


def test_hand_descriptions_plan_warnings_report_markup_without_a_rule():
    plan = plan_hand_descriptions(
        [_description(1, 5, None, '<span data-dpt="stint">a</span><span data-dpt="stint">b</span><font>c</font>')],
        [],
    )

    assert hand_descriptions_plan_warnings(plan) == [
        "Hand descriptions phase found 3 v2 markup elements without a conversion rule; their text is kept and "
        "their tags are dropped: font (1); span stint (2)"
    ]
    assert hand_descriptions_plan_warnings(plan_hand_descriptions([], [])) == []


def test_hand_descriptions_phase_runs_after_hands_and_can_fill_a_database_imported_before():
    assert PHASE_ORDER.index("hand_descriptions") > PHASE_ORDER.index("scribes_hands")
    assert PHASE_ORDER[PHASE_ORDER.index("texts") + 1] == "hand_descriptions"
    assert PHASE_TARGET_TABLES["hand_descriptions"] == ()
    assert PHASE_IMPORTERS["hand_descriptions"] is import_hand_descriptions
    assert "digipal_handdescription" in REQUIRED_LEGACY_TABLES
    assert SOURCE_COUNT_SQL["hand_descriptions"]["scribes_handdescription"] == (
        "SELECT count(*) FROM digipal_handdescription"
    )
    assert "internal_note" in SOURCE_COUNT_SQL["hand_descriptions"]["scribes_hand"]
    assert "scribes_handdescription" not in SOURCE_COUNT_SQL["scribes_hands"]


def test_target_supports_hand_internal_note_looks_for_the_column(monkeypatch):
    queries = []

    def fake_scalar(_conn, query, _params=None):
        queries.append(" ".join(query.split()))
        return False

    monkeypatch.setattr("migration_toolkit.importer.scalar", fake_scalar)

    assert target_supports_hand_internal_note(object()) is False
    assert "table_name = 'scribes_hand' AND column_name = 'internal_note'" in queries[0]


def test_run_import_blocks_an_execute_hand_descriptions_run_without_the_internal_note_column(monkeypatch):
    class _Connection:
        autocommit = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    names = iter(["legacy", "target"])
    monkeypatch.setattr("migration_toolkit.importer.psycopg.connect", lambda _url: _Connection())
    monkeypatch.setattr("migration_toolkit.importer.configure_read_only_session", lambda _conn: None)
    monkeypatch.setattr("migration_toolkit.importer.database_name", lambda _conn: next(names))
    monkeypatch.setattr("migration_toolkit.importer.require_tables", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "migration_toolkit.importer.load_backend_contract",
        lambda _root: BackendContract(
            historical_item_type_labels=("Charter",),
            historical_item_type_values=frozenset({"charter"}),
            source="test",
        ),
    )
    monkeypatch.setattr("migration_toolkit.importer.load_source_mapping", lambda _path: None)
    monkeypatch.setattr("migration_toolkit.importer.build_source_profile", lambda *_args: {})
    monkeypatch.setattr("migration_toolkit.importer.source_profile_warnings", lambda _profile: [])
    monkeypatch.setattr("migration_toolkit.importer.source_profile_blockers", lambda *_args, **_kwargs: [])
    monkeypatch.setattr("migration_toolkit.importer.target_supports_hand_internal_note", lambda _conn: False)
    options = ImportOptions(
        legacy_url="postgresql://legacy", target_url="postgresql://target", phases=("hand_descriptions",), execute=True
    )

    with pytest.raises(LegacyMigrationImportError, match="before any data was written") as error:
        run_import(options)

    assert "scribes_hand.internal_note" in str(error.value)

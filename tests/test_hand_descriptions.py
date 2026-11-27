import pytest

from migration_toolkit.hand_descriptions import (
    convert_markup,
    convert_markup_with_report,
    description_content,
    hand_internal_note,
    old_hand_description,
    record_route,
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

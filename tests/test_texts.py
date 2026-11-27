from migration_toolkit.dates import FreeDate
from migration_toolkit.texts import (
    TargetText,
    TargetTextLink,
    TargetTexts,
    plan_text_writes,
    plan_texts,
)

DATE_LABELS = ["Saec. xi1", "730 for 780"]
TARGET_DATES = {1: "Saec. xi1", 2: "730 for 780"}


def _text(text_id, name, date=None, date_sort=None):
    return {"id": text_id, "name": name, "date": date, "date_sort": date_sort}


def _link(link_id, text_id, item_part_id, date=None, locus=None):
    return {"id": link_id, "text_id": text_id, "item_part_id": item_part_id, "date": date, "locus": locus}


def _plan():
    return plan_texts(
        DATE_LABELS,
        [
            _text(2, "charter S. 1", "730 for 780"),
            _text(1, " charter S. 2 ", "1053x1066"),
            _text(3, "charter S. 3", "Unknown"),
        ],
        [
            _link(11, 1, 5, "s. xi1", " fol. 2r "),
            _link(10, 2, 5, "undated"),
            _link(12, 3, 6),
            _link(13, 2, 99, "s. xi1"),
        ],
    )


def _target(texts=None, links=None, item_parts=(5, 6)):
    return TargetTexts(dict(TARGET_DATES), texts or {}, links or {}, set(item_parts))


def _apply(writes, target):
    ids = {}
    for key, date in writes.new_dates.items():
        ids[key] = max(target.dates) + 1
        target.dates[ids[key]] = date.label

    def real(ref):
        return ids.get(ref, ref)

    for text_id, name, ref, notes in writes.new_texts:
        target.texts[text_id] = TargetText(name, real(ref), notes)
    for text_id, ref in writes.text_dates.items():
        target.texts[text_id] = target.texts[text_id]._replace(date_id=real(ref))
    for text_id, notes in writes.text_notes.items():
        target.texts[text_id] = target.texts[text_id]._replace(dating_notes=notes)
    for link_id, text_id, item_part_id, ref, locus in writes.new_links:
        target.links[link_id] = TargetTextLink(text_id, item_part_id, real(ref), locus)
    for link_id, ref in writes.link_copy_dates.items():
        target.links[link_id] = target.links[link_id]._replace(copy_date_id=real(ref))
    for link_id, locus in writes.link_loci.items():
        target.links[link_id] = target.links[link_id]._replace(locus=locus)


def test_plan_texts_reads_text_and_copy_dates_and_keeps_names_and_loci_trimmed():
    plan = plan_texts(
        DATE_LABELS,
        [_text(1, " charter S. 2 ", "s. xi (after 1066)", date_sort="1066x1100"), _text(2, "charter S. 1")],
        [_link(10, 1, 5, "s. x2", " fol. 2r "), _link(11, 2, 5)],
    )

    assert [(text.id, text.name, text.date) for text in plan.texts] == [
        (1, "charter S. 2", FreeDate("s. xi (after 1066)", (1066, 1100))),
        (2, "charter S. 1", None),
    ]
    assert [(link.id, link.copy_date, link.locus) for link in plan.links] == [
        (10, FreeDate("s. x2", (950, 1000)), "fol. 2r"),
        (11, None, ""),
    ]


def test_plan_texts_lists_text_and_copy_dates_that_stay_empty():
    plan = _plan()

    assert plan.unread_text_dates() == ["Unknown"]
    assert plan.unread_copy_dates() == ["undated"]


def test_text_writes_fill_a_fresh_target_with_ids_matched_dates_and_new_dates():
    writes = plan_text_writes(_plan(), _target())

    assert writes.new_dates == {"1053x1066": FreeDate("1053x1066", (1053, 1066))}
    assert writes.new_texts == [
        (1, "charter S. 2", "1053x1066", ""),
        (2, "charter S. 1", 2, ""),
        (3, "charter S. 3", None, "Date in v2: Unknown"),
    ]
    assert writes.new_links == [(10, 2, 5, None, ""), (11, 1, 5, 1, "fol. 2r"), (12, 3, 6, None, "")]
    assert writes.skipped == {"texts": 0, "links": 0, "item parts": 1, "dates": 0}


def test_a_second_run_writes_nothing():
    plan = _plan()
    target = _target()
    writes = plan_text_writes(plan, target)
    assert not writes.is_empty()

    _apply(writes, target)

    assert plan_text_writes(plan, target).is_empty()


def test_text_writes_fill_only_the_empty_fields_of_existing_rows():
    target = _target(
        texts={
            1: TargetText("Charter S. 2", None),
            2: TargetText("charter S. 1", 1),
            3: TargetText("charter S. 3", None),
        },
        links={
            10: TargetTextLink(2, 5, None, "fol. 1"),
            11: TargetTextLink(1, 5, None, ""),
            12: TargetTextLink(3, 6, None, ""),
        },
    )

    writes = plan_text_writes(_plan(), target)

    assert (writes.new_texts, writes.new_links) == ([], [])
    assert writes.text_dates == {1: "1053x1066"}
    assert writes.link_copy_dates == {11: 1}
    assert writes.link_loci == {11: "fol. 2r"}


def test_text_writes_skip_rows_whose_id_name_or_pair_another_row_uses():
    target = _target(
        texts={
            1: TargetText("Another text", None),
            7: TargetText("CHARTER S. 1", None),
            3: TargetText("charter S. 3", 1),
        },
        links={12: TargetTextLink(3, 5, None, ""), 20: TargetTextLink(3, 6, None, "")},
    )

    writes = plan_text_writes(_plan(), target)

    assert writes.new_texts == []
    assert writes.new_links == []
    assert writes.skipped == {"texts": 2, "links": 4, "item parts": 0, "dates": 0}


def test_text_writes_skip_a_new_link_whose_pair_another_link_already_has():
    target = _target(
        texts={
            1: TargetText("charter S. 2", None),
            2: TargetText("charter S. 1", 2),
            3: TargetText("charter S. 3", None),
        },
        links={20: TargetTextLink(3, 6, None, "")},
    )

    writes = plan_text_writes(_plan(), target)

    assert [link[0] for link in writes.new_links] == [10, 11]
    assert writes.skipped == {"texts": 0, "links": 1, "item parts": 1, "dates": 0}


def test_long_names_are_cut_once_so_a_second_run_writes_nothing():
    long_name = "x" * 199 + " tail"
    plan = plan_texts(DATE_LABELS, [_text(1, long_name)], [_link(10, 1, 5)])
    target = _target()

    writes = plan_text_writes(plan, target)

    assert writes.new_texts == [(1, "x" * 199, None, "")]
    _apply(writes, target)
    assert plan_text_writes(plan, target).is_empty()


def test_names_that_match_once_cut_are_one_name():
    plan = plan_texts(DATE_LABELS, [_text(1, "y" * 200 + " one"), _text(2, "Y" * 200 + " two")], [])

    writes = plan_text_writes(plan, _target())

    assert writes.new_texts == [(1, "y" * 200, None, "")]
    assert writes.skipped["texts"] == 1


def test_a_new_text_whose_date_is_undated_or_unread_keeps_the_label_in_its_dating_notes():
    plan = plan_texts(
        DATE_LABELS,
        [_text(1, "charter S. 1", "Unknown"), _text(2, "charter S. 2", "undated"), _text(3, "charter S. 3", "s. xi1")],
        [],
    )

    writes = plan_text_writes(plan, _target())

    assert writes.new_texts == [
        (1, "charter S. 1", None, "Date in v2: Unknown"),
        (2, "charter S. 2", None, "Date in v2: undated"),
        (3, "charter S. 3", 1, ""),
    ]
    assert writes.text_notes == {}


def test_an_existing_text_with_empty_dating_notes_gets_the_unread_date_label():
    target = _target(texts={3: TargetText("charter S. 3", None, "")})

    writes = plan_text_writes(_plan(), target)

    assert writes.text_notes == {3: "Date in v2: Unknown"}
    assert writes.text_dates == {}


def test_existing_dating_notes_are_never_changed():
    target = _target(
        texts={
            1: TargetText("charter S. 2", None, "Typed by an editor."),
            3: TargetText("charter S. 3", None, "Typed by an editor."),
        }
    )

    writes = plan_text_writes(_plan(), target)

    assert writes.text_notes == {}
    assert writes.text_dates == {1: "1053x1066"}


def test_an_unread_copy_date_stays_empty_and_writes_no_notes():
    plan = plan_texts(DATE_LABELS, [_text(1, "charter S. 1", "730 for 780")], [_link(10, 1, 5, "undated")])

    writes = plan_text_writes(plan, _target())

    assert writes.new_texts == [(1, "charter S. 1", 2, "")]
    assert writes.new_links == [(10, 1, 5, None, "")]
    assert writes.text_notes == {}
    assert plan.unread_copy_dates() == ["undated"]


def test_a_second_run_writes_no_dating_notes():
    plan = _plan()
    target = _target(texts={3: TargetText("charter S. 3", None, "")})
    writes = plan_text_writes(plan, target)
    assert writes.text_notes == {3: "Date in v2: Unknown"}

    _apply(writes, target)

    assert target.texts[3].dating_notes == "Date in v2: Unknown"
    assert plan_text_writes(plan, target).is_empty()


def test_a_date_v2_knows_but_the_target_does_not_hold_stays_empty_goes_into_the_notes_and_is_counted():
    plan = plan_texts(
        ["Saec. xi1", "Easter term"],
        [_text(1, "charter S. 4", "Easter term")],
        [_link(14, 1, 5, "Easter term")],
    )

    writes = plan_text_writes(plan, _target())

    assert writes.new_dates == {}
    assert writes.new_texts == [(1, "charter S. 4", None, "Date in v2: Easter term")]
    assert writes.new_links == [(14, 1, 5, None, "")]
    assert writes.skipped["dates"] == 2


def test_an_existing_text_gets_a_date_the_target_does_not_hold_in_its_notes_once():
    plan = plan_texts(["Easter term"], [_text(1, "charter S. 4", "Easter term")], [])
    target = _target(texts={1: TargetText("charter S. 4", None)})

    writes = plan_text_writes(plan, target)

    assert (writes.text_dates, writes.text_notes) == ({}, {1: "Date in v2: Easter term"})
    _apply(writes, target)
    assert plan_text_writes(plan, target).is_empty()


def test_a_locus_that_holds_only_spaces_is_left_alone_so_a_rerun_writes_nothing():
    plan = plan_texts(DATE_LABELS, [_text(1, "charter S. 2")], [_link(11, 1, 5, locus="fol. 2r")])
    target = _target(texts={1: TargetText("charter S. 2", None)}, links={11: TargetTextLink(1, 5, None, "  ")})

    writes = plan_text_writes(plan, target)

    assert writes.link_loci == {}
    assert writes.is_empty()

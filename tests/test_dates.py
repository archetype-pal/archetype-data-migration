import pytest

from migration_toolkit.dates import (
    Current,
    DatePlan,
    DatesPlan,
    FreeDate,
    LegacyDate,
    TargetDates,
    date_years,
    is_undated,
    label_key,
    plan_date_writes,
    plan_dates,
)


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("780", (780, 780)),
        ("1035/6", (1035, 1036)),
        ("s. xi1", (1000, 1050)),
        ("Saec. xi2/4", (1025, 1050)),
        ("Saec. xi2/3", (1033, 1066)),
        ("saec. x/xi", (980, 1020)),
        ("Saec. xi in.", (1000, 1030)),
        ("Saec. xi med.", (1033, 1066)),
        ("Saec. xi ex.", (1070, 1100)),
        ("Ca 1075", (1070, 1080)),
        ("Ca 1002×1023", (1000, 1025)),
        ("c. 950x68", (950, 970)),
        ("1053x1066", (1053, 1066)),
        ("1080s", (1080, 1090)),
        ("1143 X 24 August 1147", (1143, 1147)),
        ("circa 1221 x circa 1247", (1215, 1255)),
        ("? 1107", (1107, 1107)),
    ],
)
def test_date_years_reads_labels_the_way_v2_did(label, years):
    assert date_years(label) == years


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("730 for 780", (780, 780)),
        ("989 (for 983×985)", (983, 985)),
        ("670 (? for 937) or 937", (937, 937)),
    ],
)
def test_date_years_reads_a_for_in_brackets_as_the_corrected_date(label, years):
    assert date_years(label) == years


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("1016×1020, prob. 1018", (1016, 1020)),
        ("1053x1066, (prob. 1057x1066)", (1053, 1066)),
        ("Saec x ex.", (970, 1000)),
        ("saec. x2 (?)", (950, 1000)),
        ("Saec. xi1/3", (1000, 1033)),
        ("Saec. xi3/3", (1066, 1100)),
    ],
)
def test_date_years_reads_the_shapes_v2_missed(label, years):
    assert date_years(label) == years


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("s. x med. + additions", (933, 966)),
        ("A.D. 1031 and additions", (1031, 1031)),
        ("Saec. xi1 AND ADDITIONS", (1000, 1050)),
    ],
)
def test_date_years_ignore_trailing_additions(label, years):
    assert date_years(label) == years


@pytest.mark.parametrize(
    ("label", "years"),
    [
        ("early 13th century", (1200, 1230)),
        ("mid 13th century", (1233, 1266)),
        ("mid-thirteenth century", (1233, 1266)),
        ("late 12th century", (1170, 1200)),
        ("probably early 13C", (1200, 1230)),
        ("probably early 13th century", (1200, 1230)),
        ("13th century", (1200, 1300)),
    ],
)
def test_date_years_gives_english_centuries_the_years_of_the_latin_words(label, years):
    assert date_years(label) == years


@pytest.mark.parametrize(
    "label",
    [
        "undated",
        "x 8 March 1185",
        "after 1049",
        "before 1096",
        "prob. by 1018",
        "1020s/1030s",
        "Unknown",
        "",
        None,
        "s. xi ex. or x/xii",
        "Saec. x/xii",
        "Saec. xi uncertain",
        "Saec. xi1/0",
    ],
)
def test_date_years_gives_nothing_for_labels_without_both_years(label):
    assert date_years(label) is None


def test_is_undated_only_matches_the_word_undated():
    assert is_undated("undated")
    assert is_undated(" Undated. ")
    assert not is_undated("undated (early 1200s)")
    assert not is_undated("Saec. xi")
    assert not is_undated(None)


def test_label_key_ignores_case_spacing_the_times_sign_and_the_short_saeculum():
    assert label_key("s. xi1") == label_key("Saec.  xi1") == label_key("s. xi 1") == label_key("s.xi1")
    assert label_key("Saec x ex.") == label_key("Saec. x ex.")
    assert label_key("? 1107") == label_key("?1107")
    assert label_key("1143 X 1147") == label_key("1143 × 1147") == label_key("1143 x 1147")
    assert label_key("s. xi1") != label_key("s. xi2")
    assert label_key("Saeculum") == "saeculum"


DATES = {
    1: LegacyDate(1, "Saec. xi1", (1000, 1050)),
    2: LegacyDate(2, "Saec. xi med.", (1033, 1066)),
    3: LegacyDate(3, "1182 X 31 December 1232", (1182, 1232)),
    4: LegacyDate(4, "probably 1220 x 1232", (1220, 1232)),
    5: LegacyDate(5, "Saec. x2", (950, 1000)),
    6: LegacyDate(6, "undated", (1100, 1100)),
    7: LegacyDate(7, "Saec. xi1", (1000, 1050)),
}


def _item(item_id, date=None, date_sort=None):
    return {"id": item_id, "date": date, "date_sort": date_sort}


def _evidence(row_id, item_id, date_id, firm=False, text="", description=None):
    return {
        "id": row_id,
        "historical_item_id": item_id,
        "date_id": date_id,
        "date_description": description,
        "is_firm_date": firm,
        "evidence": text,
    }


def _linked(row_id, item_id, date_id, text="", dubitable=False, addition=False, vernacular=False):
    return {
        "id": row_id,
        "historical_item_id": item_id,
        "date_id": date_id,
        "evidence": text,
        "dubitable": dubitable,
        "addition": addition,
        "vernacular": vernacular,
    }


def _hand_row(row_id, hand_id, date_id, reference="", text="", description=None):
    return {
        "id": row_id,
        "hand_id": hand_id,
        "date_id": date_id,
        "date_description": description,
        "evidence": text,
        "reference": reference,
    }


def _items(items, evidence=(), linked=()):
    return {plan.record_id: plan for plan in plan_dates(DATES, items, evidence, linked, [], [], []).items}


def test_a_firm_evidence_date_is_the_item_date_and_the_other_evidence_is_probable():
    evidence = [_evidence(7, 1, 4, text="PoMS probable date"), _evidence(8, 1, 3, firm=True, text="Witness list")]

    plan = _items([_item(1, "1190")], evidence=evidence)[1]

    assert (plan.rule, plan.date) == ("firm evidence", 3)
    assert plan.probable_dates == [4]
    assert plan.notes == [
        "Date in v2: 1190",
        "1182 X 31 December 1232: Witness list",
        "probably 1220 x 1232: PoMS probable date",
    ]


def test_an_item_with_only_probable_evidence_gets_no_date():
    plan = _items([_item(1)], evidence=[_evidence(9, 1, 4)])[1]

    assert (plan.rule, plan.date, plan.probable_dates) == ("none", None, [4])


def test_the_free_text_date_comes_before_linked_dates():
    linked = [
        _linked(1, 1, 1, text="Script"),
        _linked(2, 1, 2, addition=True),
        _linked(3, 1, 5, text="Content", dubitable=True, vernacular=True),
    ]

    plan = _items([_item(1, "803")], linked=linked)[1]

    assert (plan.rule, plan.date) == ("free text", FreeDate("803", (803, 803)))
    assert plan.probable_dates == [5, 1]
    assert plan.notes == ["Saec. xi1: Script", "Saec. x2 (doubtful, vernacular): Content", "Addition, Saec. xi med."]


def test_without_free_text_the_first_linked_date_neither_doubtful_nor_an_addition_wins():
    linked = [_linked(1, 1, 2, addition=True), _linked(2, 1, 5, dubitable=True), _linked(3, 1, 1), _linked(4, 1, 3)]

    plan = _items([_item(1)], linked=linked)[1]

    assert (plan.rule, plan.date) == ("linked date", 1)
    assert plan.probable_dates == [5, 3]
    assert plan.notes == ["Saec. x2 (doubtful)", "Addition, Saec. xi med."]


def test_a_free_text_date_without_readable_years_falls_through_to_the_notes():
    plans = _items([_item(1, "before 1096"), _item(2, "before 1096")], linked=[_linked(1, 1, 1)])

    assert (plans[1].rule, plans[1].date, plans[1].notes) == ("linked date", 1, ["Date in v2: before 1096"])
    assert (plans[2].rule, plans[2].date, plans[2].notes) == ("unread free text", None, ["Date in v2: before 1096"])
    assert plans[2].left_out == ["before 1096"]


def test_an_undated_label_never_becomes_a_date():
    plan = _items([_item(1, "undated")], evidence=[_evidence(1, 1, 6, firm=True)])[1]

    assert (plan.rule, plan.date, plan.probable_dates) == ("undated", None, [])
    assert plan.notes == ["Date in v2: undated", "undated"]


def test_a_free_text_date_matching_the_item_date_adds_no_note():
    plan = _items([_item(1, "1182 x 31 December 1232")], evidence=[_evidence(1, 1, 3, firm=True)])[1]

    assert plan.date == 3
    assert plan.notes == []


def test_probable_dates_skip_the_item_date_and_repeats_even_under_another_id():
    evidence = [_evidence(1, 1, 1, firm=True), _evidence(2, 1, 7), _evidence(3, 1, 5), _evidence(4, 1, 5)]

    plan = _items([_item(1)], evidence=evidence)[1]

    assert (plan.date, plan.probable_dates) == (1, [5])


def test_free_text_years_come_from_the_sort_date_first():
    plan = _items([_item(1, "s. xi (after 1066)", date_sort="1066x1100")])[1]

    assert plan.date == FreeDate("s. xi (after 1066)", (1066, 1100))


def test_items_without_any_date_are_left_out_of_the_plan():
    assert _items([_item(1), _item(2, "  ")]) == {}


def test_hand_evidence_other_than_the_hand_date_becomes_probable_dates():
    rows = [
        _hand_row(1, 8, 1, "Sawyer 1968"),
        _hand_row(2, 8, 1, "Keller 1906"),
        _hand_row(3, 8, 5, "Ker 1957", "Material of 1038"),
        _hand_row(4, 8, None, "Gneuss 2001", description="Saec. xi med."),
        _hand_row(5, 8, None, "Ker 1957", description="saec. xi1"),
        _hand_row(6, 8, None, "Ker 1957", description="1020s/1030s"),
        _hand_row(7, 8, 7, "Bishop 1971"),
    ]
    hands = [{"id": 8, "assigned_date_id": 1}, {"id": 9, "assigned_date_id": 2}]

    [plan] = plan_dates(DATES, [], [], [], hands, rows, []).hands

    assert (plan.record_id, plan.rule, plan.date) == (8, "hand date unchanged", None)
    assert plan.probable_dates == [5, FreeDate("Saec. xi med.", (1033, 1066))]
    assert plan.notes == [
        "1020s/1030s (Ker 1957)",
        "Saec. x2 (Ker 1957): Material of 1038",
        "Saec. xi1 (Sawyer 1968; Keller 1906; Ker 1957; Bishop 1971)",
        "Saec. xi med. (Gneuss 2001)",
    ]
    assert plan.left_out == ["1020s/1030s"]


def test_a_hand_without_a_date_gets_all_its_evidence_as_probable_dates():
    rows = [_hand_row(1, 8, 1, "Sawyer 1968"), _hand_row(2, 8, 5, "Ker 1957")]

    [plan] = plan_dates(DATES, [], [], [], [{"id": 8, "assigned_date_id": None}], rows, []).hands

    assert plan.probable_dates == [5, 1]


def test_scribe_free_text_dates_become_periods_and_unreadable_ones_notes():
    scribes = [
        {"id": 1, "date": "saec. xi2"},
        {"id": 2, "date": ""},
        {"id": 3, "date": "1002–1023"},
        {"id": 4, "date": "undated"},
        {"id": 5, "date": "1020s/1030s"},
    ]

    plan = plan_dates(DATES, [], [], [], [], [], scribes)

    assert [(scribe.record_id, scribe.rule, scribe.date, scribe.notes) for scribe in plan.scribes] == [
        (1, "free text", FreeDate("saec. xi2", (1050, 1100)), []),
        (3, "free text", FreeDate("1002–1023", (1002, 1023)), []),
        (4, "undated", None, ["Date in v2: undated"]),
        (5, "unread free text", None, ["Date in v2: 1020s/1030s"]),
    ]
    assert plan.unread == ["1020s/1030s", "undated"]


def _target(items=None, hands=None, scribes=None, item_links=(), hand_links=(), dates=None):
    return TargetDates(
        dates={date.id: date.label for date in DATES.values()} if dates is None else dates,
        items=items or {},
        hands=hands or {},
        scribes=scribes or {},
        item_links=set(item_links),
        hand_links=set(hand_links),
    )


def _apply(writes, target):
    ids = {}
    for key, date in writes.new_dates.items():
        ids[key] = max(target.dates) + 1
        target.dates[ids[key]] = date.label

    def real(ref):
        return ids.get(ref, ref)

    for item_id, ref in writes.item_dates.items():
        target.items[item_id] = Current(real(ref), target.items[item_id].notes)
    for item_id, notes in writes.item_notes.items():
        target.items[item_id] = Current(target.items[item_id].date_id, notes)
    target.item_links -= set(writes.item_unlinks)
    target.item_links |= {(owner, real(ref)) for owner, ref in writes.item_links}
    for hand_id, notes in writes.hand_notes.items():
        target.hands[hand_id] = Current(target.hands[hand_id].date_id, notes)
    target.hand_links |= {(owner, real(ref)) for owner, ref in writes.hand_links}
    for scribe_id, ref in writes.scribe_periods.items():
        target.scribes[scribe_id] = Current(real(ref), target.scribes[scribe_id].notes)
    for scribe_id, notes in writes.scribe_notes.items():
        target.scribes[scribe_id] = Current(target.scribes[scribe_id].date_id, notes)


def _sample_plan():
    return plan_dates(
        DATES,
        [_item(1, "s. xi1"), _item(2, "803"), _item(3, "1020s/1030s")],
        [],
        [_linked(1, 2, 5)],
        [{"id": 8, "assigned_date_id": 1}],
        [_hand_row(1, 8, 5, "Ker 1957")],
        [{"id": 4, "date": "803"}],
    )


def _fresh_target():
    return _target(
        items={1: Current(None, ""), 2: Current(None, ""), 3: Current(None, "")},
        hands={8: Current(1, "")},
        scribes={4: Current(None, "")},
    )


def test_date_writes_fill_a_fresh_target_and_create_only_dates_they_cannot_match():
    writes = plan_date_writes(_sample_plan(), _fresh_target())

    assert writes.new_dates == {"803": FreeDate("803", (803, 803))}
    assert writes.item_dates == {1: 1, 2: "803"}
    assert writes.item_links == [(2, 5)]
    assert writes.item_notes == {3: "Date in v2: 1020s/1030s"}
    assert writes.hand_links == [(8, 5)]
    assert writes.hand_notes == {8: "Saec. x2 (Ker 1957)"}
    assert writes.scribe_periods == {4: "803"}
    assert writes.scribe_notes == {}


def test_a_second_run_writes_nothing():
    plan = _sample_plan()
    target = _fresh_target()
    writes = plan_date_writes(plan, target)
    assert not writes.is_empty()

    _apply(writes, target)

    assert plan_date_writes(plan, target).is_empty()


def test_date_writes_keep_what_the_target_already_has():
    plan = plan_dates(
        DATES,
        [_item(1, "803")],
        [],
        [_linked(1, 1, 5, text="Script")],
        [{"id": 8, "assigned_date_id": None}],
        [_hand_row(1, 8, 5, "Ker 1957")],
        [{"id": 4, "date": "Saec. x2"}],
    )
    target = _target(
        items={1: Current(2, "Typed by an editor.")},
        hands={8: Current(5, "")},
        scribes={4: Current(3, "")},
        item_links={(1, 5)},
    )

    writes = plan_date_writes(plan, target)

    assert (writes.item_dates, writes.item_notes) == ({}, {})
    assert writes.item_links == [(1, "803")]
    assert writes.hand_links == []
    assert writes.hand_notes == {8: "Saec. x2 (Ker 1957)"}
    assert (writes.scribe_periods, writes.scribe_notes) == ({}, {})


def test_date_writes_count_records_and_dates_missing_from_the_target():
    target = _target(items={2: Current(None, "")}, hands={8: Current(None, "")}, dates={1: "Saec. xi1"})

    writes = plan_date_writes(_sample_plan(), target)

    assert writes.missing == {"items": 2, "hands": 0, "scribes": 1, "dates": 2}
    assert writes.item_dates == {2: "803"}


def test_setting_an_item_date_removes_its_probable_links_to_that_date_or_its_label():
    plan = DatesPlan(DATES, [DatePlan("item", 1, rule="free text", date=FreeDate("s. xi1", (1000, 1050)))], [], [], [])
    target = _target(items={1: Current(None, "")}, item_links={(1, 1), (1, 7), (1, 5)})

    writes = plan_date_writes(plan, target)

    assert writes.item_dates == {1: 1}
    assert writes.item_unlinks == [(1, 1), (1, 7)]
    assert writes.item_links == []
    _apply(writes, target)
    assert target.item_links == {(1, 5)}
    assert plan_date_writes(plan, target).is_empty()


def test_an_item_that_already_has_a_date_keeps_its_probable_links():
    plan = DatesPlan(DATES, [DatePlan("item", 1, rule="free text", date=FreeDate("s. xi1", (1000, 1050)))], [], [], [])
    target = _target(items={1: Current(5, "")}, item_links={(1, 5)})

    writes = plan_date_writes(plan, target)

    assert (writes.item_dates, writes.item_unlinks) == ({}, [])
    assert writes.item_links == [(1, 1)]


def test_a_label_already_linked_under_another_id_is_not_linked_again():
    probable = [FreeDate("s. xi1", (1000, 1050))]
    plan = DatesPlan(
        DATES,
        [DatePlan("item", 1, probable_dates=probable)],
        [DatePlan("hand", 8, rule="hand date unchanged", probable_dates=probable)],
        [],
        [],
    )
    target = _target(
        items={1: Current(None, "")}, hands={8: Current(None, "")}, item_links={(1, 7)}, hand_links={(8, 7)}
    )

    writes = plan_date_writes(plan, target)

    assert (writes.item_links, writes.hand_links) == ([], [])
    assert writes.is_empty()


def test_dating_notes_of_one_record_are_separated_by_a_blank_line():
    plan = DatesPlan(
        DATES,
        [DatePlan("item", 1, notes=["Date in v2: before 1096", "Saec. x2: Script"])],
        [DatePlan("hand", 8, rule="hand date unchanged", notes=["Saec. x2 (Ker 1957)", "Saec. xi1 (Gneuss)"])],
        [DatePlan("scribe", 4, notes=["Date in v2: c. 1100", "Active in Durham"])],
        [],
    )
    target = _target(items={1: Current(None, "")}, hands={8: Current(None, "")}, scribes={4: Current(None, "")})

    writes = plan_date_writes(plan, target)

    assert writes.item_notes == {1: "Date in v2: before 1096\n\nSaec. x2: Script"}
    assert writes.hand_notes == {8: "Saec. x2 (Ker 1957)\n\nSaec. xi1 (Gneuss)"}
    assert writes.scribe_notes == {4: "Date in v2: c. 1100\n\nActive in Durham"}


def test_dating_notes_that_hold_only_spaces_are_left_alone_so_a_rerun_writes_nothing():
    plan = DatesPlan(
        DATES,
        [DatePlan("item", 1, notes=["Date in v2: before 1096"])],
        [DatePlan("hand", 8, rule="hand date unchanged", notes=["Saec. x2 (Ker 1957)"])],
        [DatePlan("scribe", 4, notes=["Active in Durham"])],
        [],
    )
    target = _target(items={1: Current(None, "  ")}, hands={8: Current(None, "\n")}, scribes={4: Current(None, " ")})

    writes = plan_date_writes(plan, target)

    assert (writes.item_notes, writes.hand_notes, writes.scribe_notes) == ({}, {}, {})
    assert writes.is_empty()


def test_a_chosen_date_the_target_does_not_hold_goes_into_the_dating_notes():
    plan = DatesPlan(
        DATES,
        [
            DatePlan("item", 1, rule="linked date", date=7, notes=["Saec. x2: Script"]),
            DatePlan("item", 2, rule="free text", date=FreeDate("Easter term", None)),
        ],
        [],
        [DatePlan("scribe", 4, rule="free text", date=FreeDate("Easter term", None))],
        [],
    )
    target = _target(
        items={1: Current(None, ""), 2: Current(None, "")}, scribes={4: Current(None, "")}, dates={1: "Saec. xi"}
    )

    writes = plan_date_writes(plan, target)

    assert (writes.item_dates, writes.scribe_periods, writes.new_dates) == ({}, {}, {})
    assert writes.item_notes == {1: "Date in v2: Saec. xi1\n\nSaec. x2: Script", 2: "Date in v2: Easter term"}
    assert writes.scribe_notes == {4: "Date in v2: Easter term"}
    assert writes.missing["dates"] == 3
    _apply(writes, target)
    assert plan_date_writes(plan, target).is_empty()

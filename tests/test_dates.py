import pytest

from migration_toolkit.dates import date_years, is_undated, label_key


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

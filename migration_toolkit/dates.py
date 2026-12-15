from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import re
from typing import Any, NamedTuple

UNREAD = (-5000, 5000)
DATE_LABEL_LENGTH = 100
_ROMAN = {"i": 1, "v": 5, "x": 10}
_CENTURY_NUMERALS = (
    "i",
    "ii",
    "iii",
    "iv",
    "v",
    "vi",
    "vii",
    "viii",
    "ix",
    "x",
    "xi",
    "xii",
    "xiii",
    "xiv",
    "xv",
    "xvi",
    "xvii",
    "xviii",
    "xix",
    "xx",
)
_ORDINAL_WORDS = {
    "first": 1,
    "second": 2,
    "third": 3,
    "fourth": 4,
    "fifth": 5,
    "sixth": 6,
    "seventh": 7,
    "eighth": 8,
    "ninth": 9,
    "tenth": 10,
    "eleventh": 11,
    "twelfth": 12,
    "thirteenth": 13,
    "fourteenth": 14,
    "fifteenth": 15,
    "sixteenth": 16,
    "seventeenth": 17,
    "eighteenth": 18,
    "nineteenth": 19,
    "twentieth": 20,
}
_CENTURY_PARTS = {"early": " in.", "mid": " med.", "middle": " med.", "late": " ex."}
_ENGLISH_CENTURY = re.compile(
    r"(?i)^(?:(early|mid|middle|late)[\s-]+)?(?:(\d{1,2})(?:st|nd|rd|th)?|("
    + "|".join(_ORDINAL_WORDS)
    + r"))[\s-]*(?:century|cent\.?|c\.?)$"
)
_WEEKDAYS = re.compile(r"(?iu)(monday|tuesday|wednesday|thursday|friday|saturday|sunday)")
_MONTHS = re.compile(
    r"(?iu)((\d{1,2})\s)?(autumn|fall|summer|winter|spring|jan(\.|\s)|feb(\.|\s)|mar(\.|\s)|apr(\.|\s)"
    r"|jun(\.|\s)|jul(\.|\s)|aug(\.|\s)|sept(\.|\s)|oct(\.|\s)|nov(\.|\s)|dec\.|january|february|march"
    r"|april|may|june|july|august|september|october|november|december),?"
)
_SAECULUM = re.compile(r"\bs\.|\bsaec\b\.?")


def _roman(numeral: str) -> int:
    values = [_ROMAN[character] for character in numeral.lower()]
    return sum(
        -value if index + 1 < len(values) and values[index + 1] > value else value for index, value in enumerate(values)
    )


def _is_unread(found: list[float]) -> bool:
    return found[0] == UNREAD[0] and found[1] == UNREAD[1]


def _english_century(text: str) -> str:
    match = _ENGLISH_CENTURY.match(text)
    if not match:
        return text
    part, digits, word = match.groups()
    century = int(digits) if digits else _ORDINAL_WORDS[word.lower()]
    if not 1 <= century <= len(_CENTURY_NUMERALS):
        return text
    return "Saec. " + _CENTURY_NUMERALS[century - 1] + (_CENTURY_PARTS[part.lower()] if part else "")


def _range(text: str | None) -> list[float]:
    found = _simple(text)
    if text is not None and _is_unread(found):
        parts = text.replace("×", "x").split("x")
        if len(parts) == 2:
            start, end = _simple(parts[0]), _simple(parts[1])
            if not _is_unread(start) or not _is_unread(end):
                found = [start[0], end[1]]
    return found


def _simple(text: str | None) -> list[float]:
    found: list[float] = list(UNREAD)
    if not text:
        return found
    s = _WEEKDAYS.sub("", text.replace("–", "-").replace("—", "-"))
    s = _MONTHS.sub("", s)
    s = re.sub(r"\bs\.\s", "Saec. ", s)
    s = re.sub(r"(?i)\bsaec\s+", "Saec. ", s)
    s = re.sub(r"\bcirca\b", "Ca", s)
    s = re.sub(r"\bc(?:\.|\s)(\d{4,4})", r"c. \1", s)
    s = re.sub(r"\bc\.\s", "Ca ", s)
    s = re.sub(r"^\s*undated\s+\((.*)\)\s*$", r"\1", s)
    s = re.sub(r",\s*\(?\s*(?:prob\.|probably)\s.*$", "", s)
    s = re.sub(r"(prob.|probably)\s", "", s).strip()
    s = re.sub(r"\?|A\.D\.", "", s).strip()
    s = re.sub(r"(?i)\s*(?:\band|\+)\s*additions\s*$", "", s).strip()
    s = re.sub(r"\(\s*(for\s[^)]*)\)", r" \1 ", s)
    s = re.sub(r"\([^)]*\)", "", s).strip()
    s = re.sub(r".*\sfor\s", "", s).strip()
    s = re.sub(r"^\s*x\s*(\d{1,4})\s*$", r"before \1", s).strip()
    s = re.sub(r"^(\d{1,4})\s*x\s*$", r"after \1", s).strip()
    s = _english_century(s)

    if re.match(r"\d+$", s):
        return [int(s), int(s)]
    match = re.match(r"(\d+)/(\d+)$", s)
    if match:
        found = [int(match.group(1)), int(match.group(1))]
        if len(match.group(2)) < len(match.group(1)):
            found[1] = int(match.group(1)[0 : -len(match.group(2))] + match.group(2))
    match = re.match(r"(?iu)(before|after)\s(\d+)$", s)
    if match:
        if match.group(1) == "before":
            found[1] = int(match.group(2))
        else:
            found[0] = int(match.group(2))

    parts = re.split(r"\bor\b", s)
    if len(parts) == 1:
        parts = re.split(r"and", s)
    if len(parts) > 1:
        found = _range(parts[0].strip())
        for part in parts[1:]:
            part = part.strip()
            if not part.lower().startswith("saec.") and s.lower().startswith("saec."):
                part = "Saec. " + part
            other = _range(part)
            found = [min(found[0], other[0]), max(found[1], other[1])]
        return found

    match = re.match(r"(?iu)ca\.?\s*(\d+)$", s)
    if match:
        year = int(match.group(1))
        s = f"Ca {year - 5}x{year + 5}"
    match = re.match(r"(?iu)(?:ca\s)?(\d+)\s*[-x\xd7]\s*(\d+)$", s)
    if match:
        found = [int(match.group(1)), int(match.group(2))]
        if len(match.group(2)) < len(match.group(1)):
            found[1] = int(match.group(1)[0 : -len(match.group(2))] + match.group(2))
        if s.lower().startswith("ca "):
            found[0] = found[0] - (found[0] % 5)
            if found[1] % 5:
                found[1] = found[1] - (found[1] % 5) + 5
    match = re.match(r"(?iu)(\d+0)s$", s)
    if match:
        found = [int(match.group(1)), int(match.group(1)) + 10]
    match = re.match(r"(?iu)Saec. ([ivx]+)(.*)$", s)
    if match:
        modifier = match.group(2).strip()
        century = _roman(match.group(1))
        found = [(century - 1) * 100, century * 100]
        fraction = re.match(r"([1-9])/([1-9])$", modifier)
        turn = re.match(r"/([ivx]+)$", modifier)
        if not modifier:
            pass
        elif fraction and int(fraction.group(1)) <= int(fraction.group(2)):
            part, parts = int(fraction.group(1)), int(fraction.group(2))
            found = [found[0] + (part - 1) * 100 // parts, found[0] + part * 100 // parts]
        elif modifier == "ex.":
            found[0] = found[1] - 30
        elif modifier == "in.":
            found[1] = found[0] + 30
        elif modifier == "med.":
            found[1] = found[0] + 66
            found[0] = found[0] + 33
        elif modifier == "1":
            found[1] = found[0] + 50
        elif modifier == "2":
            found[0] = found[0] + 50
        elif turn and _roman(turn.group(1)) == century + 1:
            found = [found[1] - 20, found[1] + 20]
        else:
            found = list(UNREAD)
    return [int(found[0]), int(found[1])]


def date_years(text: str | None) -> tuple[int, int] | None:
    start, end = _range(text)
    if start == UNREAD[0] or end == UNREAD[1] or start > end:
        return None
    return int(start), int(end)


def label_key(label: str | None) -> str:
    folded = _SAECULUM.sub("saec.", (label or "").replace("×", "x").casefold())
    return "".join(folded.split())


def is_undated(label: str | None) -> bool:
    return label_key(label).strip(".") == "undated"


@dataclass(frozen=True)
class LegacyDate:
    id: int
    label: str
    years: tuple[int, int]


@dataclass(frozen=True)
class FreeDate:
    label: str
    years: tuple[int, int] | None


DateRef = int | FreeDate


@dataclass
class DatePlan:
    record: str
    record_id: int
    rule: str = "none"
    date: DateRef | None = None
    probable_dates: list[DateRef] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)


@dataclass
class DatesPlan:
    dates: dict[int, LegacyDate]
    items: list[DatePlan]
    hands: list[DatePlan]
    scribes: list[DatePlan]
    unread: list[str]


class Current(NamedTuple):
    date_id: int | None
    notes: str


@dataclass
class TargetDates:
    dates: dict[int, str]
    items: dict[int, Current]
    hands: dict[int, Current]
    scribes: dict[int, Current]
    item_links: set[tuple[int, int]]
    hand_links: set[tuple[int, int]]


TargetRef = int | str


@dataclass
class DateWrites:
    new_dates: dict[str, FreeDate] = field(default_factory=dict)
    item_dates: dict[int, TargetRef] = field(default_factory=dict)
    item_notes: dict[int, str] = field(default_factory=dict)
    item_links: list[tuple[int, TargetRef]] = field(default_factory=list)
    item_unlinks: list[tuple[int, int]] = field(default_factory=list)
    hand_notes: dict[int, str] = field(default_factory=dict)
    hand_links: list[tuple[int, TargetRef]] = field(default_factory=list)
    scribe_periods: dict[int, TargetRef] = field(default_factory=dict)
    scribe_notes: dict[int, str] = field(default_factory=dict)
    missing: dict[str, int] = field(default_factory=lambda: {"items": 0, "hands": 0, "scribes": 0, "dates": 0})

    def is_empty(self) -> bool:
        return not any(
            (
                self.new_dates,
                self.item_dates,
                self.item_notes,
                self.item_links,
                self.item_unlinks,
                self.hand_notes,
                self.hand_links,
                self.scribe_periods,
                self.scribe_notes,
            )
        )


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _group(rows: Iterable[Mapping[str, Any]], key: str) -> dict[int, list[Mapping[str, Any]]]:
    grouped: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        if row[key] is not None:
            grouped[row[key]].append(row)
    return grouped


def ref_label(ref: DateRef, dates: Mapping[int, LegacyDate]) -> str:
    if isinstance(ref, FreeDate):
        return ref.label
    return dates[ref].label if ref in dates else f"date {ref}"


def _ref_key(ref: DateRef, dates: Mapping[int, LegacyDate]) -> str:
    return label_key(ref_label(ref, dates))


def _ref_sort(ref: DateRef, dates: Mapping[int, LegacyDate]) -> tuple[int, int, str]:
    if isinstance(ref, FreeDate):
        start, end = ref.years or (0, 0)
        return start, end, ref.label
    date = dates.get(ref)
    return (date.years[0], date.years[1], date.label) if date else (0, 0, "")


def is_usable(ref: DateRef, dates: Mapping[int, LegacyDate], known: set[str]) -> bool:
    if isinstance(ref, FreeDate):
        if is_undated(ref.label) or len(ref.label) > DATE_LABEL_LENGTH:
            return False
        return ref.years is not None or label_key(ref.label) in known
    return ref in dates and not is_undated(dates[ref].label)


def _evidence_ref(row: Mapping[str, Any]) -> DateRef | None:
    if row["date_id"] is not None:
        return int(row["date_id"])
    label = _clean(row["date_description"])
    return FreeDate(label, date_years(label)) if label else None


def free_date(label: Any, sort_text: Any = None) -> FreeDate | None:
    text = _clean(label)
    if not text:
        return None
    return FreeDate(text, date_years(_clean(sort_text)) or date_years(text))


def _line(*parts: str) -> str:
    return ": ".join(part for part in parts if part)


def _add_probable(
    plan: DatePlan, refs: Iterable[DateRef], dates: Mapping[int, LegacyDate], known: set[str], exclude: DateRef | None
) -> None:
    taken = {_ref_key(exclude, dates)} if exclude is not None else set()
    for ref in refs:
        key = _ref_key(ref, dates)
        if not is_usable(ref, dates, known):
            plan.left_out.append(ref_label(ref, dates))
        elif key not in taken:
            taken.add(key)
            plan.probable_dates.append(ref)
    plan.probable_dates.sort(key=lambda ref: _ref_sort(ref, dates))


def _plan_item(
    item: Mapping[str, Any],
    dates: Mapping[int, LegacyDate],
    known: set[str],
    evidence: list[Mapping[str, Any]],
    linked: list[Mapping[str, Any]],
) -> DatePlan:
    plan = DatePlan("item", int(item["id"]))
    evidence = sorted(evidence, key=lambda row: (not row["is_firm_date"], row["id"]))
    linked = sorted(linked, key=lambda row: (bool(row["addition"]), row["id"]))
    free = free_date(item["date"], item.get("date_sort"))

    candidates: list[tuple[str, DateRef]] = [
        ("firm evidence", ref) for row in evidence if row["is_firm_date"] and (ref := _evidence_ref(row)) is not None
    ]
    if free is not None:
        candidates.append(("free text", free))
    candidates.extend(
        ("linked date", int(row["date_id"])) for row in linked if not row["addition"] and not row["dubitable"]
    )
    chosen = next(((rule, ref) for rule, ref in candidates if is_usable(ref, dates, known)), None)
    if chosen is not None:
        plan.rule, plan.date = chosen
    elif free is not None:
        plan.rule = "undated" if is_undated(free.label) else "unread free text"
    if free is not None and not is_usable(free, dates, known):
        plan.left_out.append(free.label)

    others = [ref for row in evidence if (ref := _evidence_ref(row)) is not None]
    others.extend(int(row["date_id"]) for row in linked if not row["addition"])
    _add_probable(plan, others, dates, known, plan.date)

    used = {_ref_key(ref, dates) for ref in [plan.date, *plan.probable_dates] if ref is not None}
    if free is not None and label_key(free.label) not in used:
        plan.notes.append(f"Date in v2: {free.label}")
    for row in evidence:
        ref = _evidence_ref(row)
        text = _clean(row["evidence"])
        if text or (ref is not None and not is_usable(ref, dates, known)):
            plan.notes.append(_line(ref_label(ref, dates) if ref is not None else "", text))
    for row in linked:
        ref = int(row["date_id"])
        flags = [word for name, word in (("dubitable", "doubtful"), ("vernacular", "vernacular")) if row.get(name)]
        head = ("Addition, " if row["addition"] else "") + ref_label(ref, dates)
        head += f" ({', '.join(flags)})" if flags else ""
        text = _clean(row["evidence"])
        if row["addition"] or flags or text or not is_usable(ref, dates, known):
            plan.notes.append(_line(head, text))
    plan.notes = list(dict.fromkeys(plan.notes))
    return plan


def _plan_hand(
    hand: Mapping[str, Any], dates: Mapping[int, LegacyDate], known: set[str], rows: list[Mapping[str, Any]]
) -> DatePlan:
    plan = DatePlan("hand", int(hand["id"]), rule="hand date unchanged")
    assigned = hand["assigned_date_id"]
    refs = [ref for row in rows if (ref := _evidence_ref(row)) is not None]
    _add_probable(plan, refs, dates, known, int(assigned) if assigned is not None else None)

    labels: dict[str, str] = {}
    sorts: dict[str, tuple[int, int, str]] = {}
    sources: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        ref = _evidence_ref(row)
        label = ref_label(ref, dates) if ref is not None else ""
        key = label_key(label)
        labels.setdefault(key, label)
        sorts.setdefault(key, _ref_sort(ref, dates) if ref is not None else (0, 0, ""))
        references = sources.setdefault((key, _clean(row["evidence"])), [])
        if (reference := _clean(row["reference"])) and reference not in references:
            references.append(reference)
    for key, text in sorted(sources, key=lambda source: (sorts[source[0]], source[1])):
        references = sources[(key, text)]
        head = labels[key] + (f" ({'; '.join(references)})" if references else "")
        if line := _line(head.strip(), text):
            plan.notes.append(line)
    return plan


def _plan_scribe(scribe: Mapping[str, Any], dates: Mapping[int, LegacyDate], known: set[str]) -> DatePlan | None:
    free = free_date(scribe["date"])
    if free is None:
        return None
    plan = DatePlan("scribe", int(scribe["id"]))
    if is_usable(free, dates, known):
        plan.rule, plan.date = "free text", free
    else:
        plan.rule = "undated" if is_undated(free.label) else "unread free text"
        plan.notes.append(f"Date in v2: {free.label}")
        plan.left_out.append(free.label)
    return plan


def plan_dates(
    dates: Mapping[int, LegacyDate],
    items: Iterable[Mapping[str, Any]],
    item_evidence: Iterable[Mapping[str, Any]],
    item_dates: Iterable[Mapping[str, Any]],
    hands: Iterable[Mapping[str, Any]],
    hand_evidence: Iterable[Mapping[str, Any]],
    scribes: Iterable[Mapping[str, Any]],
) -> DatesPlan:
    known = {label_key(date.label) for date in dates.values()}
    evidence_by_item = _group(item_evidence, "historical_item_id")
    linked_by_item = _group((row for row in item_dates if row["date_id"] is not None), "historical_item_id")
    evidence_by_hand = _group(
        (
            row
            for row in hand_evidence
            if row["date_id"] is not None
            or any(_clean(row[name]) for name in ("date_description", "evidence", "reference"))
        ),
        "hand_id",
    )
    item_plans = []
    for item in sorted(items, key=lambda row: row["id"]):
        plan = _plan_item(item, dates, known, evidence_by_item.get(item["id"], []), linked_by_item.get(item["id"], []))
        if plan.date is not None or plan.probable_dates or plan.notes:
            item_plans.append(plan)
    hand_plans = [
        _plan_hand(hand, dates, known, sorted(evidence_by_hand[hand["id"]], key=lambda row: row["id"]))
        for hand in sorted(hands, key=lambda row: row["id"])
        if evidence_by_hand.get(hand["id"])
    ]
    scribe_plans = [
        plan for scribe in sorted(scribes, key=lambda row: row["id"]) if (plan := _plan_scribe(scribe, dates, known))
    ]
    unread = sorted({label for plan in item_plans + hand_plans + scribe_plans for label in plan.left_out})
    return DatesPlan(dict(dates), item_plans, hand_plans, scribe_plans, unread)


class DateResolver:
    def __init__(self, dates: Mapping[int, str]) -> None:
        self.labels = dict(dates)
        self.by_key: dict[str, int] = {}
        for date_id in sorted(dates):
            self.by_key.setdefault(label_key(dates[date_id]), date_id)
        self.new_dates: dict[str, FreeDate] = {}

    def key(self, ref: DateRef | int) -> str | None:
        if isinstance(ref, FreeDate):
            return label_key(ref.label)
        return label_key(self.labels[ref]) if ref in self.labels else None

    def resolve(self, ref: DateRef) -> TargetRef | None:
        if not isinstance(ref, FreeDate):
            return ref if ref in self.labels else None
        key = label_key(ref.label)
        if key in self.by_key:
            return self.by_key[key]
        if key in self.new_dates:
            return key
        if ref.years is None:
            return None
        self.new_dates[key] = ref
        return key


def _links(
    owner_id: int,
    refs: Iterable[DateRef],
    taken: set[str],
    existing: set[tuple[int, int]],
    resolver: DateResolver,
    writes: DateWrites,
) -> list[tuple[int, TargetRef]]:
    links = []
    for ref in refs:
        key = resolver.key(ref)
        if key is None:
            writes.missing["dates"] += 1
            continue
        if key in taken:
            continue
        resolved = resolver.resolve(ref)
        if resolved is None:
            writes.missing["dates"] += 1
            continue
        taken.add(key)
        if not isinstance(resolved, int) or (owner_id, resolved) not in existing:
            links.append((owner_id, resolved))
    return links


def _by_owner(links: Iterable[tuple[int, int]]) -> dict[int, set[int]]:
    owners: dict[int, set[int]] = defaultdict(set)
    for owner_id, date_id in links:
        owners[owner_id].add(date_id)
    return owners


def plan_date_writes(plan: DatesPlan, target: TargetDates) -> DateWrites:
    resolver = DateResolver(target.dates)
    writes = DateWrites(new_dates=resolver.new_dates)
    item_links = _by_owner(target.item_links)
    hand_links = _by_owner(target.hand_links)
    for item in plan.items:
        current = target.items.get(item.record_id)
        if current is None:
            writes.missing["items"] += 1
            continue
        refs = list(item.probable_dates)
        notes = list(item.notes)
        attributed: TargetRef | None = current.date_id
        if attributed is None and item.date is not None:
            attributed = resolver.resolve(item.date)
            if attributed is None:
                writes.missing["dates"] += 1
                notes.insert(0, f"Date in v2: {ref_label(item.date, plan.dates)}")
            else:
                writes.item_dates[item.record_id] = attributed
        elif item.date is not None:
            refs.insert(0, item.date)
        taken = set()
        if attributed is not None:
            key = attributed if isinstance(attributed, str) else resolver.key(attributed)
            taken = {key} if key is not None else set()
        existing = sorted(item_links[item.record_id])
        if item.record_id in writes.item_dates:
            writes.item_unlinks.extend(
                (item.record_id, date_id)
                for date_id in existing
                if date_id == attributed or resolver.key(date_id) in taken
            )
        taken.update(key for date_id in existing if (key := resolver.key(date_id)) is not None)
        writes.item_links.extend(_links(item.record_id, refs, taken, target.item_links, resolver, writes))
        if current.notes == "" and notes:
            writes.item_notes[item.record_id] = "\n\n".join(dict.fromkeys(notes))
    for hand in plan.hands:
        current = target.hands.get(hand.record_id)
        if current is None:
            writes.missing["hands"] += 1
            continue
        taken = set()
        if current.date_id is not None and (key := resolver.key(current.date_id)) is not None:
            taken.add(key)
        taken.update(key for date_id in hand_links[hand.record_id] if (key := resolver.key(date_id)) is not None)
        writes.hand_links.extend(
            _links(hand.record_id, hand.probable_dates, taken, target.hand_links, resolver, writes)
        )
        if current.notes == "" and hand.notes:
            writes.hand_notes[hand.record_id] = "\n\n".join(hand.notes)
    for scribe in plan.scribes:
        current = target.scribes.get(scribe.record_id)
        if current is None:
            writes.missing["scribes"] += 1
            continue
        notes = list(scribe.notes)
        if current.date_id is None and scribe.date is not None:
            period = resolver.resolve(scribe.date)
            if period is None:
                writes.missing["dates"] += 1
                notes.insert(0, f"Date in v2: {ref_label(scribe.date, plan.dates)}")
            else:
                writes.scribe_periods[scribe.record_id] = period
        if current.notes == "" and notes:
            writes.scribe_notes[scribe.record_id] = "\n\n".join(notes)
    return writes

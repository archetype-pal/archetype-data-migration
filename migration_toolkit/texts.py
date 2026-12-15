from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from migration_toolkit.dates import DateResolver, FreeDate, TargetRef, free_date, is_usable, label_key

TEXT_NAME_LENGTH = 200
LOCUS_LENGTH = 60


@dataclass(frozen=True)
class LegacyText:
    id: int
    name: str
    date: FreeDate | None


@dataclass(frozen=True)
class LegacyTextLink:
    id: int
    text_id: int
    item_part_id: int
    copy_date: FreeDate | None
    locus: str


@dataclass
class TextsPlan:
    texts: list[LegacyText]
    links: list[LegacyTextLink]
    known: set[str]

    def unread_text_dates(self) -> list[str]:
        return [text.date.label for text in self.texts if text.date and is_unread(text.date, self.known)]

    def unread_copy_dates(self) -> list[str]:
        return [link.copy_date.label for link in self.links if link.copy_date and is_unread(link.copy_date, self.known)]


class TargetText(NamedTuple):
    name: str
    date_id: int | None
    dating_notes: str = ""


class TargetTextLink(NamedTuple):
    text_id: int
    item_part_id: int
    copy_date_id: int | None
    locus: str


@dataclass
class TargetTexts:
    dates: dict[int, str]
    texts: dict[int, TargetText]
    links: dict[int, TargetTextLink]
    item_parts: set[int]


@dataclass
class TextWrites:
    new_dates: dict[str, FreeDate] = field(default_factory=dict)
    new_texts: list[tuple[int, str, TargetRef | None, str]] = field(default_factory=list)
    text_dates: dict[int, TargetRef] = field(default_factory=dict)
    text_notes: dict[int, str] = field(default_factory=dict)
    new_links: list[tuple[int, int, int, TargetRef | None, str]] = field(default_factory=list)
    link_copy_dates: dict[int, TargetRef] = field(default_factory=dict)
    link_loci: dict[int, str] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=lambda: {"texts": 0, "links": 0, "item parts": 0, "dates": 0})

    def is_empty(self) -> bool:
        return not any(
            (
                self.new_dates,
                self.new_texts,
                self.text_dates,
                self.text_notes,
                self.new_links,
                self.link_copy_dates,
                self.link_loci,
            )
        )


def _text(value: Any) -> str:
    return str(value or "").strip()


def _name_key(name: str) -> str:
    return name.strip().lower()


def is_unread(date: FreeDate, known: set[str]) -> bool:
    return not is_usable(date, {}, known)


def date_note(date: FreeDate | None, known: set[str]) -> str:
    return f"Date in v2: {date.label}" if date is not None and is_unread(date, known) else ""


def plan_texts(
    date_labels: Iterable[Any], texts: Iterable[Mapping[str, Any]], links: Iterable[Mapping[str, Any]]
) -> TextsPlan:
    return TextsPlan(
        texts=[
            LegacyText(
                int(row["id"]),
                _text(row["name"])[:TEXT_NAME_LENGTH].rstrip(),
                free_date(row["date"], row.get("date_sort")),
            )
            for row in sorted(texts, key=lambda row: row["id"])
        ],
        links=[
            LegacyTextLink(
                int(row["id"]),
                int(row["text_id"]),
                int(row["item_part_id"]),
                free_date(row["date"]),
                _text(row["locus"]),
            )
            for row in sorted(links, key=lambda row: row["id"])
        ],
        known={label_key(label) for label in date_labels if label},
    )


def plan_text_writes(plan: TextsPlan, target: TargetTexts) -> TextWrites:
    resolver = DateResolver(target.dates)
    writes = TextWrites(new_dates=resolver.new_dates)

    def date_ref(date: FreeDate | None) -> TargetRef | None:
        if date is None or not is_usable(date, {}, plan.known):
            return None
        ref = resolver.resolve(date)
        if ref is None:
            writes.skipped["dates"] += 1
        return ref

    def text_date(date: FreeDate | None) -> tuple[TargetRef | None, str]:
        ref = date_ref(date)
        return ref, (f"Date in v2: {date.label}" if date is not None and ref is None else "")

    names = {_name_key(text.name): text_id for text_id, text in target.texts.items()}
    ours: set[int] = set()
    for text in plan.texts:
        current = target.texts.get(text.id)
        if current is not None:
            if _name_key(current.name) != _name_key(text.name):
                writes.skipped["texts"] += 1
                continue
            ours.add(text.id)
            if current.date_id is None:
                ref, note = text_date(text.date)
                if ref is not None:
                    writes.text_dates[text.id] = ref
            else:
                note = date_note(text.date, plan.known)
            if current.dating_notes == "" and note:
                writes.text_notes[text.id] = note
        elif names.setdefault(_name_key(text.name), text.id) != text.id:
            writes.skipped["texts"] += 1
        else:
            ours.add(text.id)
            ref, note = text_date(text.date)
            writes.new_texts.append((text.id, text.name, ref, note))

    pairs = {(link.item_part_id, link.text_id): link_id for link_id, link in target.links.items()}
    for link in plan.links:
        current = target.links.get(link.id)
        if link.text_id not in ours:
            writes.skipped["links"] += 1
        elif current is not None:
            if (current.text_id, current.item_part_id) != (link.text_id, link.item_part_id):
                writes.skipped["links"] += 1
                continue
            if current.copy_date_id is None and (ref := date_ref(link.copy_date)) is not None:
                writes.link_copy_dates[link.id] = ref
            if current.locus == "" and link.locus:
                writes.link_loci[link.id] = link.locus[:LOCUS_LENGTH]
        elif link.item_part_id not in target.item_parts:
            writes.skipped["item parts"] += 1
        elif pairs.setdefault((link.item_part_id, link.text_id), link.id) != link.id:
            writes.skipped["links"] += 1
        else:
            writes.new_links.append(
                (link.id, link.text_id, link.item_part_id, date_ref(link.copy_date), link.locus[:LOCUS_LENGTH])
            )
    return writes

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser
import re
from typing import Any, NamedTuple

HAND_NOTE_FIELDS: tuple[tuple[str, str], ...] = (
    ("display_note", "[Display note]"),
    ("internal_note", "[Internal note]"),
    ("comments", "[Comments]"),
)

KEPT_TAGS = frozenset(
    {"a", "b", "blockquote", "br", "em", "i", "li", "ol", "p", "s", "small", "span", "strong", "sub", "sup", "u", "ul"}
)
VOID_TAGS = frozenset({"br"})
BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "dd",
        "div",
        "dl",
        "dt",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "pre",
        "section",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
    }
)
RAW_TEXT_TAGS = frozenset({"script", "style", "textarea", "title"})
PLAIN_SPAN_KINDS = frozenset({"c", "heading"})

_BROKEN_REF_RE = re.compile(r'<ref target="([^"<>]*)"([^<>]*)</span>')
_RECORD_ROUTES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"/digipal/hands/(\d+)/?"), "/hands/{}"),
    (re.compile(r"/digipal/manuscripts/(\d+)/?"), "/manuscripts/{}"),
)
_NOTE = None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def record_route(target: Any) -> str | None:
    value = _text(target)
    for pattern, route in _RECORD_ROUTES:
        match = pattern.fullmatch(value)
        if match:
            return route.format(match.group(1))
    return None


def _attributes(attrs: list[tuple[str, str | None]]) -> str:
    return "".join(
        f' {name}="{escape(value, quote=True)}"' if value is not None else f" {name}"
        for name, value in attrs
        if not name.startswith("data-dpt")
    )


class _MarkupConverter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[list[str]] = [[]]
        self.stack: list[tuple[str, str, int | None]] = []
        self.notes: list[str] = []
        self.unknown: list[str] = []
        self.discarding = False

    def _span(self, values: dict[str, str | None]) -> tuple[str, str | None]:
        kind = values.get("data-dpt")
        model = values.get("data-dpt-model")
        if model == "character":
            return "<strong><em>", "</em></strong>"
        if kind in {"foreign", "title"}:
            return "<em>", "</em>"
        if kind == "note":
            return "", _NOTE
        if kind == "hi":
            rend = values.get("data-dpt-rend")
            if rend == "sup":
                return "<sup>", "</sup>"
            if rend == "smallcap":
                return '<span style="font-variant: small-caps">', "</span>"
            if rend:
                self.unknown.append(f"hi {rend}")
            return "", ""
        if kind == "ref":
            route = record_route(values.get("data-dpt-target"))
            if route:
                return f'<a href="{escape(route, quote=True)}">', "</a>"
            self.unknown.append(f"ref {values.get('data-dpt-target')}")
            return "", ""
        if kind == "record":
            if model != "graph":
                self.unknown.append(f"record {model}")
            return "", ""
        if kind not in PLAIN_SPAN_KINDS:
            self.unknown.append(f"span {kind}")
        return "", ""

    def _link(self, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str | None]] | None:
        href = (dict(attrs).get("href") or "").strip()
        if not href.startswith("/digipal/"):
            return attrs
        route = record_route(href)
        if route is None:
            self.unknown.append(f"link {href}")
            return None
        return [(name, route if name == "href" else value) for name, value in attrs]

    def _element(self, tag: str, attrs: list[tuple[str, str | None]]) -> tuple[str, str | None]:
        if tag == "span" and any(name.startswith("data-dpt") for name, _ in attrs):
            return self._span(dict(attrs))
        if tag == "a":
            link = self._link(attrs)
            return (f"<a{_attributes(link)}>", "</a>") if link is not None else ("", "")
        if tag in KEPT_TAGS:
            return f"<{tag}{_attributes(attrs)}>", f"</{tag}>"
        self.unknown.append(tag)
        return "", ""

    def _separate(self) -> None:
        last = next((part for part in reversed(self.parts[-1]) if part), "")
        if last and not last[-1].isspace():
            self.parts[-1].append(" ")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.discarding:
            return
        if tag in RAW_TEXT_TAGS:
            self.unknown.append(tag)
            self.discarding = True
            self.stack.append((tag, "", None))
            return
        if tag in BLOCK_TAGS or tag == "hr":
            self._separate()
        if tag == "hr":
            self.unknown.append(tag)
            return
        if tag in VOID_TAGS:
            self.parts[-1].append(f"<{tag}{_attributes(attrs)} />")
            return
        opening, closing = self._element(tag, attrs)
        if closing is _NOTE:
            self.notes.append("")
            self.parts[-1].append(f"<sup>{len(self.notes)}</sup>")
            self.parts.append([])
            self.stack.append((tag, "", len(self.notes) - 1))
            return
        self.parts[-1].append(opening)
        self.stack.append((tag, closing, None))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "span" and dict(attrs).get("data-dpt") == "c":
            self.parts[-1].append(" ")
            return
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.discarding and tag not in RAW_TEXT_TAGS:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                break
        else:
            return
        while len(self.stack) > index:
            self._close(self.stack.pop())

    def _close(self, entry: tuple[str, str, int | None]) -> None:
        tag, closing, note = entry
        if tag in RAW_TEXT_TAGS:
            self.discarding = False
        elif tag in BLOCK_TAGS:
            self._separate()
        elif note is None:
            self.parts[-1].append(closing)
        else:
            self.notes[note] = "".join(self.parts.pop()).strip()

    def handle_data(self, data: str) -> None:
        if not self.discarding:
            self.parts[-1].append(escape(data, quote=False))

    def result(self) -> str:
        self.close()
        while self.stack:
            self._close(self.stack.pop())
        body = "".join(self.parts[0]).strip()
        if self.notes:
            body += "<ol>" + "".join(f"<li>{note}</li>" for note in self.notes) + "</ol>"
        return body


def convert_markup_with_report(value: Any) -> tuple[str, list[str]]:
    converter = _MarkupConverter()
    converter.feed(_BROKEN_REF_RE.sub(r'<span data-dpt="ref" data-dpt-target="\1">\2</span>', _text(value)))
    return converter.result(), converter.unknown


def convert_markup(value: Any) -> str:
    return convert_markup_with_report(value)[0]


def description_content(label: Any, content: str) -> str:
    heading = _text(label)
    return f"<p><strong>{escape(heading, quote=False)}</strong></p>{content}" if heading else content


def hand_internal_note(row: Mapping[str, Any]) -> str:
    return "\n\n".join(f"{prefix} {text}" for field, prefix in HAND_NOTE_FIELDS if (text := _text(row.get(field))))


def old_hand_description(row: Mapping[str, Any]) -> str:
    return "\n\n".join(text for field, _prefix in HAND_NOTE_FIELDS if (text := _text(row.get(field))))


@dataclass(frozen=True)
class LegacyHandDescription:
    id: int
    hand_id: int | None
    source_id: int | None
    content: str


@dataclass(frozen=True)
class LegacyHandNotes:
    hand_id: int
    internal_note: str
    old_description: str


@dataclass
class HandDescriptionsPlan:
    descriptions: list[LegacyHandDescription]
    notes: list[LegacyHandNotes]
    unknown_markup: Counter[str] = field(default_factory=Counter)


class TargetHandDescription(NamedTuple):
    hand_id: int
    source_id: int | None
    content: str


@dataclass
class TargetHandDescriptions:
    internal_notes: dict[int, str]
    sources: set[int]
    descriptions: dict[int, TargetHandDescription]


@dataclass
class HandDescriptionWrites:
    removed: list[int] = field(default_factory=list)
    unmatched: list[int] = field(default_factory=list)
    new_descriptions: list[tuple[int, int, int | None, str]] = field(default_factory=list)
    internal_notes: dict[int, str] = field(default_factory=dict)
    skipped: dict[str, int] = field(
        default_factory=lambda: {"old descriptions": 0, "descriptions": 0, "hands": 0, "sources": 0, "notes": 0}
    )


def _optional_id(value: Any) -> int | None:
    return None if value is None else int(value)


def plan_hand_descriptions(
    descriptions: Iterable[Mapping[str, Any]], hands: Iterable[Mapping[str, Any]]
) -> HandDescriptionsPlan:
    plan = HandDescriptionsPlan(descriptions=[], notes=[])
    for row in sorted(descriptions, key=lambda row: row["id"]):
        content, unknown = convert_markup_with_report(row["description"])
        plan.unknown_markup.update(unknown)
        plan.descriptions.append(
            LegacyHandDescription(
                int(row["id"]),
                _optional_id(row["hand_id"]),
                _optional_id(row["source_id"]),
                description_content(row.get("label"), content),
            )
        )
    for row in sorted(hands, key=lambda row: row["id"]):
        internal_note = hand_internal_note(row)
        if internal_note:
            plan.notes.append(LegacyHandNotes(int(row["id"]), internal_note, old_hand_description(row)))
    return plan


def plan_hand_description_writes(plan: HandDescriptionsPlan, target: TargetHandDescriptions) -> HandDescriptionWrites:
    writes = HandDescriptionWrites()
    notes = {note.hand_id: note for note in plan.notes}
    for note in plan.notes:
        current = target.internal_notes.get(note.hand_id)
        if current is None:
            writes.skipped["notes"] += 1
        elif current == "":
            writes.internal_notes[note.hand_id] = note.internal_note

    imported = {
        (description.id, description.hand_id): description.content
        for description in plan.descriptions
        if description.source_id is None
    }
    for description_id, current in sorted(target.descriptions.items()):
        note = notes.get(current.hand_id)
        if current.source_id is not None or note is None:
            continue
        if imported.get((description_id, current.hand_id)) == current.content:
            continue
        if current.content != note.old_description:
            writes.unmatched.append(description_id)
            continue
        if note.hand_id in writes.internal_notes or target.internal_notes.get(note.hand_id) == note.internal_note:
            writes.removed.append(description_id)
        else:
            writes.skipped["old descriptions"] += 1

    removed = set(writes.removed)
    for description in plan.descriptions:
        current = target.descriptions.get(description.id)
        if current is not None and description.id not in removed:
            same_row = (current.hand_id, current.source_id) == (description.hand_id, description.source_id)
            if not same_row or (description.source_id is None and current.content != description.content):
                writes.skipped["descriptions"] += 1
            continue
        if description.hand_id is None or description.hand_id not in target.internal_notes:
            writes.skipped["hands"] += 1
        elif description.source_id is not None and description.source_id not in target.sources:
            writes.skipped["sources"] += 1
        else:
            writes.new_descriptions.append(
                (description.id, description.hand_id, description.source_id, description.content)
            )
    return writes

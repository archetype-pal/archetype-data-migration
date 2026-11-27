from __future__ import annotations

import re

UNREAD = (-5000, 5000)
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

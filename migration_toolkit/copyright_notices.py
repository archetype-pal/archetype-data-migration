"""Turn a legacy repository's HTML copyright notice into the target's plain text and licence address."""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import NamedTuple

LICENCE_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:creativecommons\.org/(?:licenses|publicdomain)|rightsstatements\.org/(?:vocab|page))/"
    r"[\w./?=&%#~-]+",
    re.IGNORECASE,
)
MAX_RIGHTS_STATEMENT_LENGTH = 200
INLINE_TAGS = frozenset(
    {"a", "abbr", "b", "cite", "em", "font", "i", "img", "s", "small", "span", "strong", "sub", "sup", "u"}
)
IGNORED_TAGS = frozenset({"script", "style"})


class CopyrightNotice(NamedTuple):
    attribution: str = ""
    rights_statement: str = ""
    dropped_links: tuple[str, ...] = ()


class _NoticeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[tuple[int, str]] = []
        self.dropped_links: list[str] = []
        self.open_link: tuple[int, str] | None = None
        self.ignoring = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in IGNORED_TAGS:
            self.ignoring += 1
        values = dict(attrs)
        if tag not in INLINE_TAGS:
            self.parts.append(" ")
        elif tag == "img":
            self.parts.append(values.get("alt") or "")
        elif tag == "a":
            self.close_link()
            self.open_link = (len(self.parts), (values.get("href") or "").strip())

    def handle_endtag(self, tag: str) -> None:
        if tag in IGNORED_TAGS:
            self.ignoring = max(0, self.ignoring - 1)
        if tag == "a":
            self.close_link()
        elif tag not in INLINE_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.ignoring:
            self.parts.append(data)

    def close_link(self) -> None:
        if self.open_link is None:
            return
        start, href = self.open_link
        self.open_link = None
        if href.startswith("//"):
            href = f"https:{href}"
        if not href.lower().startswith(("http://", "https://", "mailto:")):
            # An address on the legacy site itself: no use to a reader of plain text.
            if href and not href.startswith("#"):
                self.dropped_links.append(href)
            return
        address = href.removeprefix("mailto:")
        if address not in "".join(self.parts[start:]):
            self.links.append((len(self.parts), address))
            self.parts.append(f" ({address})")


def copyright_notice(html: str | None) -> CopyrightNotice:
    """The notice as text, each web or mail link's address after its words, and the licence it names, if exactly one.

    Only a Creative Commons or rightsstatements.org address counts as the licence: a link to the
    library's own site says nothing about what a reader may do.
    """
    parser = _NoticeParser()
    parser.feed(html or "")
    parser.close()
    parser.close_link()

    text = "".join(parser.parts)
    licences = {url.rstrip(".?") for url in LICENCE_URL_RE.findall(text)}
    licence = licences.pop() if len(licences) == 1 else ""
    if len(licence) > MAX_RIGHTS_STATEMENT_LENGTH:
        licence = ""
    if licence:
        # The target shows the licence address on its own line, so an added one is not repeated here.
        for position, address in parser.links:
            if address == licence:
                parser.parts[position] = ""
        text = "".join(parser.parts)
    return CopyrightNotice(" ".join(text.split()), licence, tuple(parser.dropped_links))

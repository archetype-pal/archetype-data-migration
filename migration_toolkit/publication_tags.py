"""Plan the v2 blog tags to add to publications that were imported before.

Until August 2026 the importer stored each post's v2 blog category ("News",
"Blog", "Feature Article") as its keyword and left out its tags. This module is
pure: it turns rows into the writes that swap those keywords for the v2 tags.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PublicationTagWrites:
    new_tags: list[dict[str, str]] = field(default_factory=list)
    # Links name their tag by slug: a new tag has no id until it is inserted.
    new_links: list[dict[str, Any]] = field(default_factory=list)
    removed_link_ids: list[int] = field(default_factory=list)
    removed_slugs: set[str] = field(default_factory=set)
    incomplete_publication_ids: list[int] = field(default_factory=list)
    missing_publication_ids: list[int] = field(default_factory=list)

    def warnings(self) -> list[str]:
        """What the phase changes and leaves to the operator, for a dry run and an execute run alike."""
        messages = []
        if self.removed_link_ids or self.new_links:
            messages.append(
                f"Publication tags phase: removes {len(self.removed_link_ids)} keywords that only repeat a post's v2 "
                f"blog category ({', '.join(sorted(self.removed_slugs)) or 'none'}) and adds {len(self.new_links)} "
                "v2 tags to posts."
            )
        for publication_ids, reason in (
            (self.incomplete_publication_ids, "already have other keywords, so their v2 tags are not all added"),
            (self.missing_publication_ids, "have v2 tags but no publication with the same id and slug"),
        ):
            if publication_ids:
                messages.append(
                    f"Publication tags phase: {len(publication_ids)} v2 posts {reason}; check them by hand: "
                    f"{', '.join(map(str, publication_ids))}"
                )
        return messages


def plan_publication_tag_writes(
    *,
    legacy_tags: Iterable[Mapping[str, Any]],
    legacy_categories: Iterable[Mapping[str, Any]],
    publication_slugs: Mapping[int, str],
    target_tags: Iterable[Mapping[str, Any]],
    target_links: Iterable[Mapping[str, Any]],
) -> PublicationTagWrites:
    """Fill only: a post that keeps any keyword of its own is reported, not changed."""
    writes = PublicationTagWrites()
    slugs = {tag["slug"] for tag in target_tags}
    slug_by_name = {tag["name"].lower(): tag["slug"] for tag in target_tags}

    missing: set[int] = set()
    wanted: defaultdict[int, dict[str, None]] = defaultdict(dict)
    for row in legacy_tags:
        publication_id = row["publication_id"]
        # A post added in v3 can hold the id of a newer v2 post.
        if publication_slugs.get(publication_id) != row["publication_slug"]:
            missing.add(publication_id)
            continue
        slug = slug_by_name.get(row["name"].lower(), row["slug"])
        if slug not in slugs:
            slugs.add(slug)
            slug_by_name[row["name"].lower()] = slug
            writes.new_tags.append({"name": row["name"], "slug": slug})
        wanted[publication_id][slug] = None

    categories: defaultdict[int, set[str]] = defaultdict(set)
    for row in legacy_categories:
        if publication_slugs.get(row["publication_id"]) == row["publication_slug"]:
            categories[row["publication_id"]].add(row["slug"])

    kept: defaultdict[int, set[str]] = defaultdict(set)
    for link in target_links:
        publication_id, slug = link["publication_id"], link["slug"]
        if slug in categories[publication_id] and slug not in wanted[publication_id]:
            writes.removed_link_ids.append(link["id"])
            writes.removed_slugs.add(slug)
        else:
            kept[publication_id].add(slug)

    for publication_id, tag_slugs in wanted.items():
        missing_slugs = [slug for slug in tag_slugs if slug not in kept[publication_id]]
        # A v2 tag can be named like the post's category, whose keyword is the importer's own.
        if kept[publication_id] <= categories[publication_id]:
            writes.new_links += [{"publication_id": publication_id, "slug": slug} for slug in missing_slugs]
        elif missing_slugs:
            writes.incomplete_publication_ids.append(publication_id)
    used = {link["slug"] for link in writes.new_links}
    writes.new_tags = [tag for tag in writes.new_tags if tag["slug"] in used]
    writes.missing_publication_ids = sorted(missing)
    return writes

from migration_toolkit.importer import PHASE_IMPORTERS, PHASE_ORDER, PHASE_TARGET_TABLES
from migration_toolkit.publication_tags import plan_publication_tag_writes

PUBLICATIONS = {1: "part-1", 2: "part-2"}
BLOG = {"name": "Blog", "slug": "blog"}
SCRIBES = {"name": "scribes", "slug": "scribes"}


def v2_tag(publication_id, name, slug, publication_slug=None):
    return {
        "publication_id": publication_id,
        "publication_slug": publication_slug or PUBLICATIONS[publication_id],
        "name": name,
        "slug": slug,
    }


def v2_category(publication_id, slug="blog"):
    return {"publication_id": publication_id, "publication_slug": PUBLICATIONS[publication_id], "slug": slug}


def plan(legacy_tags, *, categories=(), tags=(), links=()):
    return plan_publication_tag_writes(
        legacy_tags=legacy_tags,
        legacy_categories=categories,
        publication_slugs=PUBLICATIONS,
        target_tags=tags,
        target_links=[
            {"id": id_, "publication_id": publication_id, "slug": slug} for id_, publication_id, slug in links
        ],
    )


def test_category_keywords_give_way_to_the_v2_tags():
    writes = plan(
        [
            v2_tag(1, "describing handwriting", "describing-handwriting"),
            v2_tag(1, "Scribes", "scribes-2"),
            v2_tag(2, "describing handwriting", "describing-handwriting"),
        ],
        categories=[v2_category(1), v2_category(2)],
        tags=[BLOG, SCRIBES],
        links=[(10, 1, "blog"), (11, 2, "blog")],
    )

    assert writes.removed_link_ids == [10, 11]
    assert writes.removed_slugs == {"blog"}
    assert writes.new_tags == [{"name": "describing handwriting", "slug": "describing-handwriting"}]
    assert writes.new_links == [
        {"publication_id": 1, "slug": "describing-handwriting"},
        {"publication_id": 1, "slug": "scribes"},
        {"publication_id": 2, "slug": "describing-handwriting"},
    ]


def test_a_target_that_already_has_the_v2_tags_is_left_alone():
    # A post can carry a v2 tag named like its own category.
    writes = plan(
        [v2_tag(1, "scribes", "scribes"), v2_tag(2, "Blog", "blog")],
        categories=[v2_category(1), v2_category(2)],
        tags=[BLOG, SCRIBES],
        links=[(10, 1, "scribes"), (11, 2, "blog")],
    )

    assert writes == plan([])


def test_a_v2_tag_named_like_the_category_does_not_hold_back_the_others():
    v2_tags = [v2_tag(1, "Blog", "blog"), v2_tag(1, "latin", "latin")]
    writes = plan(v2_tags, categories=[v2_category(1)], tags=[BLOG], links=[(10, 1, "blog")])

    assert writes.new_links == [{"publication_id": 1, "slug": "latin"}]
    assert (writes.removed_link_ids, writes.incomplete_publication_ids) == ([], [])


def test_warnings_name_the_removed_keywords_and_the_posts_to_check():
    writes = plan(
        [v2_tag(1, "latin", "latin"), v2_tag(2, "latin", "latin"), v2_tag(3, "latin", "latin", "gone")],
        categories=[v2_category(1)],
        tags=[BLOG, SCRIBES],
        links=[(10, 1, "blog"), (11, 2, "scribes")],
    )

    changes, incomplete, missing = writes.warnings()
    assert "removes 1 keywords" in changes and "(blog)" in changes and "adds 1 v2 tags" in changes
    assert incomplete.endswith("by hand: 2")
    assert missing.endswith("by hand: 3")
    assert plan([]).warnings() == []


def test_posts_with_other_keywords_are_listed_not_changed():
    writes = plan([v2_tag(1, "latin", "latin")], tags=[SCRIBES], links=[(10, 1, "scribes")])

    assert writes.incomplete_publication_ids == [1]
    assert (writes.new_tags, writes.new_links, writes.removed_link_ids) == ([], [], [])


def test_tags_never_go_to_another_post_that_holds_the_v2_id():
    writes = plan([v2_tag(1, "latin", "latin", publication_slug="a-newer-v2-post")])

    assert writes.missing_publication_ids == [1]
    assert writes.new_links == []


def test_publication_tags_phase_runs_on_a_filled_target_after_publications():
    assert PHASE_ORDER.index("publication_tags") == PHASE_ORDER.index("publications") + 1
    assert PHASE_TARGET_TABLES["publication_tags"] == ()
    assert "publication_tags" in PHASE_IMPORTERS

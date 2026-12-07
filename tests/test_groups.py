"""Related items grouped into one entry (issue #20, step 1): repository series and links."""

from __future__ import annotations

import time
from datetime import timedelta

import feedparser
import pytest

from news.dedup import make_id
from news.feed_xml import build_atom, entries
from news.groups import group_ids, links, repo_series
from news.store import SchemaError, Validator, news_document, search_document
from news.util import make_item

from .conftest import NOW

GH = "https://github.com"


def _item(url, hours=0.0, text="", title=None, source="X", **kw):
    when = NOW - timedelta(hours=hours)
    i = make_item(source_id=source.lower(), source_name=source, type_="lean", title=title or url.rsplit("/", 1)[-1],
                  url=url, published=when, fetched=when, text=text)
    i["id"] = make_id(i["url"])
    i.update(kw)
    return i


def _groups(items):
    """{lead title: {member titles}} for each group."""
    title = {i["id"]: i["title"] for i in items}
    out: dict[str, set[str]] = {}
    for member, lead in group_ids(items).items():
        out.setdefault(title[lead], set()).add(title[member])
    return out


@pytest.mark.parametrize(
    "url, expected",
    [
        (f"{GH}/google-deepmind/formal-papers", ("google-deepmind", "formal-papers", False)),
        (f"{GH}/google-deepmind/formal-papers-2026", ("google-deepmind", "formal-papers", True)),
        (f"{GH}/google-deepmind/formal-papers-1990s", ("google-deepmind", "formal-papers", True)),
        (f"{GH}/Google-DeepMind/Formal-Papers-v2", ("google-deepmind", "formal-papers", True)),
        (f"{GH}/google-deepmind/formal-papers-1500s", ("google-deepmind", "formal-papers", True)),
        (f"{GH}/acme/tool_1.0", ("acme", "tool", True)),
        (f"{GH}/acme/tool-v1.2-2026", ("acme", "tool", True)),
        (f"{GH}/acme/lean4", ("acme", "lean4", False)),  # no separator: not a version
        (f"{GH}/acme/2026", ("acme", "2026", False)),  # only digits: kept as it is
        (f"{GH}/acme/sha-1", ("acme", "sha-1", False)),  # bare numbers are not versions
        (f"{GH}/acme/sha-256", ("acme", "sha-256", False)),
        (f"{GH}/acme/task-2", ("acme", "task-2", False)),
        (f"{GH}/acme/tool/tree/main/sub", None),  # not a repository's own page
        ("https://gitlab.com/acme/tool-2", None),
    ],
)
def test_repo_series(url, expected):
    assert repo_series(url) == expected


def test_links_are_normalised_and_lose_trailing_punctuation():
    text = "See https://github.com/acme/tool. And (https://arxiv.org/pdf/2611.01234v2), https://e.org/a?utm_source=x!"
    assert links(text) == {"https://github.com/acme/tool", "https://arxiv.org/abs/2611.01234", "https://e.org/a"}


def test_a_link_that_cannot_be_parsed_is_skipped_not_fatal():
    assert links("Lean proof: https://example.org\uff1a443/x and https://e.org/a") == {"https://e.org/a"}
    a = _item("https://e.org/a", hours=2, title="a")
    post = _item("https://mathstodon.xyz/@a/1", hours=1, title="post", type="social",
                 text="Lean proof: https://example.org\uff1a443/x see https://e.org/a")
    assert _groups([a, post]) == {"a": {"a", "post"}}


def test_long_dotted_names_do_not_stall_the_suffix_rule():
    name = "tool-" + ".".join(["1"] * 400) + "-beta"
    start = time.monotonic()
    assert repo_series(f"{GH}/acme/{name}") == ("acme", name, False)
    assert time.monotonic() - start < 0.5


def test_a_repository_burst_is_one_group_led_by_the_name_without_a_suffix():
    items = [_item(f"{GH}/google-deepmind/formal-papers-{y}", hours=h) for y, h in (("2026", 30), ("1990s", 2), ("2013", 31))]
    items.append(_item(f"{GH}/google-deepmind/formal-papers", hours=20))  # not the oldest, still the lead
    items.append(_item(f"{GH}/google-deepmind/other-thing", hours=5))  # another name
    items.append(_item(f"{GH}/axiommath/formal-papers", hours=5))  # another owner
    assert _groups(items) == {"formal-papers": {"formal-papers", "formal-papers-2026", "formal-papers-1990s", "formal-papers-2013"}}


def test_a_group_fits_within_seven_days_from_its_first_item_to_its_last():
    day = 24
    apart = [_item(f"{GH}/acme/tool-2026", hours=0), _item(f"{GH}/acme/tool-2025", hours=7 * day + 1)]
    assert _groups(apart) == {}
    # one every six days: no chain keeps an old group going
    steady = [_item(f"{GH}/acme/tool-v{k}", hours=(12 - 6 * k) * day) for k in range(3)]
    assert _groups(steady) == {"tool-v0": {"tool-v0", "tool-v1"}}
    # a post may not stretch a group past seven days either
    repo = _item(f"{GH}/acme/tool", hours=10 * day)
    late = _item(f"{GH}/acme/tool-v2", hours=4 * day)
    post = _item("https://mathstodon.xyz/@a/9", hours=1, title="post", type="social", text=f"New: {GH}/acme/tool")
    assert _groups([repo, late, post]) == {"tool": {"tool", "tool-v2"}}


def test_an_item_linking_to_exactly_one_item_joins_it_and_does_not_lead():
    repo = _item(f"{GH}/google-deepmind/formal-papers", hours=40)
    burst = _item(f"{GH}/google-deepmind/formal-papers-2026", hours=30)
    post = _item("https://mathstodon.xyz/@a/1", hours=10, title="post", type="social",
                 text="Formal Papers: https://github.com/google-deepmind/formal-papers built on Mathlib")
    thread = _item("https://leanprover.zulipchat.com/#narrow/channel/1-general/topic/PaperLib/near/5", hours=35,
                   title="thread", text="Google just uploaded this: https://github.com/google-deepmind/formal-papers")
    assert _groups([post, burst, repo, thread]) == {"formal-papers": {"formal-papers", "formal-papers-2026", "post", "thread"}}


def test_links_that_do_not_join():
    a = _item("https://e.org/a", hours=5, title="a")
    b = _item("https://e.org/b", hours=5, title="b")
    social = {"type": "social"}
    roundup = _item("https://m.example/r", hours=1, title="roundup", text="Read https://e.org/a and https://e.org/b", **social)
    own = _item("https://news.example/story", hours=1, title="own", text="Link: https://news.example/story. Discussed", **social)
    late = _item("https://m.example/late", hours=-200, title="late", text="Old news: https://e.org/a", **social)
    missing = _item("https://m.example/m", hours=1, title="missing", text="https://e.org/not-an-item", **social)
    blog = _item("https://blog.example/p", hours=1, title="blog", type="blog", text="We build on https://e.org/a")
    cut = _item("https://m.example/c", hours=1, title="cut", text="See https://e.org/a and also…", **social)
    assert _groups([a, b, roundup, own, late, missing, blog, cut]) == {}


def test_a_roundup_connects_nothing_from_either_side():
    a = _item("https://m.example/a", hours=3, title="a", type="social", text="Our write-up: https://e.org/r")
    b = _item("https://m.example/b", hours=2, title="b", type="social", text="Also in https://e.org/r")
    r = _item("https://e.org/r", hours=1, title="r", type="social", text="This week: https://m.example/a https://m.example/b")
    assert _groups([a, b, r]) == {}


def test_links_follow_normalised_addresses_and_zulip_topics_count():
    paper = _item("https://arxiv.org/abs/2611.01234", hours=50, title="paper")
    toot = _item("https://mathstodon.xyz/@b/2", hours=2, title="toot", type="social", text="Paper: https://arxiv.org/pdf/2611.01234v2.")
    blog = _item("https://blog.example/post", hours=20, title="blog", type="blog")
    topic = _item("https://leanprover.zulipchat.com/#narrow/channel/2-general/topic/Post/near/9", hours=3, title="topic",
                  text="Nice write-up: [post](https://blog.example/post/)")
    assert _groups([toot, blog, paper, topic]) == {"paper": {"paper", "toot"}, "blog": {"blog", "topic"}}


def test_news_document_counts_a_group_as_one_entry_and_marks_its_items():
    singles = [_item(f"https://e.org/{k}", hours=k + 1, title=f"single {k}") for k in range(305)]
    burst = [_item(f"{GH}/acme/tool-v{k}", hours=0.5 + k / 100) for k in range(10)]
    old = _item(f"{GH}/acme/tool", hours=100)  # within the window of the burst's chain, older than the cut
    old["published"] = burst[-1]["published"]  # keep it in the window
    items = singles + burst + [old]
    groups = group_ids(items)
    doc = news_document(items, groups)
    grouped = [i for i in doc["items"] if "group" in i]
    assert len(grouped) == 11 and {i["group"] for i in grouped} == {old["id"]}
    assert len(doc["items"]) == 299 + 11  # the group is the newest entry, then 299 single items
    assert all("group" not in i for i in doc["items"] if i["url"].startswith("https://e.org/"))
    assert news_document(list(reversed(items)), groups) == doc
    Validator().check(doc, "news.json")


def test_search_rows_carry_the_group():
    a = _item(f"{GH}/acme/tool", hours=2)
    b = _item(f"{GH}/acme/tool-v2", hours=1)
    c = _item("https://e.org/c", hours=1)
    doc = search_document([a, b, c], [], group_ids([a, b, c]))
    col = doc["fields"].index("group")
    assert {r[0]: r[col] for r in doc["rows"]} == {a["id"]: a["id"], b["id"]: a["id"], c["id"]: ""}


def test_schema_accepts_a_group_id_only():
    v = Validator()
    v.check({"version": 1, "items": [_item("https://e.org/a", group="u:0123456789abcdef")]}, "ok")
    with pytest.raises(SchemaError):
        v.check({"version": 1, "items": [_item("https://e.org/a", group="not an id")]}, "bad")


def _feed(items):
    doc = news_document(items, group_ids(items))
    return feedparser.parse(build_atom(doc["items"], {"url": "https://example.org/", "title": "T"}).encode()), doc


def test_the_feed_has_one_entry_per_group_with_every_link():
    lead = _item(f"{GH}/acme/tool", hours=30, summary="A tool.")
    newer = _item(f"{GH}/acme/tool-v2", hours=1)
    other = _item("https://e.org/c", hours=5, summary="Other.")
    d, doc = _feed([newer, other, lead])
    assert [(e[0]["title"], len(e[1])) for e in entries(doc["items"])] == [("tool", 2), ("c", 1)]
    assert not d.bozo and len(d.entries) == 2
    first = d.entries[0]
    assert first.link == lead["url"] and first.published == lead["published"] and first.updated == newer["fetched"]
    assert first.summary == "A tool. (X, and 1 related item)"
    assert f"- tool-v2 (X): {newer['url']}" in first.content[0].value
    assert d.entries[1].summary == "Other. (X)" and "content" not in d.entries[1]
    assert d.entries[1].updated == other["published"]  # single items keep their old update time


def test_a_group_entry_is_updated_when_an_older_item_is_fetched_later():
    lead = _item(f"{GH}/acme/tool", hours=30)
    newer = _item(f"{GH}/acme/tool-v2", hours=1)
    before, _ = _feed([newer, lead])
    late = _item(f"{GH}/acme/tool-v1", hours=20)
    late["fetched"] = (NOW + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    after, _ = _feed([newer, late, lead])
    assert after.entries[0].updated == late["fetched"] != before.entries[0].updated
    again, _ = _feed([newer, late, lead])
    assert again.entries[0].updated == after.entries[0].updated


def test_zulip_text_keeps_links_written_in_angle_brackets():
    from news.sources.zulip import _text
    assert _text({"content": "See https://e.org/a and <https://e.org/b> today, @**Ann**."}) == \
        "See https://e.org/a and https://e.org/b today, Ann."

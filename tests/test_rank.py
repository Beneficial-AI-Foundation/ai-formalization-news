"""The Top order (issue #19, D50): the ranking rule, ranks in the outputs, the counts the
parsers store, and the coverage a repeat delivery of a stored item adds."""

from __future__ import annotations

import json
import math
import random
import re
from datetime import datetime, timedelta

from news.config import load_config
import pytest

from news.dedup import link_id
from news.rank import (HALF_LIFE_DAYS, POINT_UNITS, UNJUDGED_SCORE, engagement_bonus, entry_rank, platform_of,
                       point_units, points, rank_document, with_coverage)
from news.run import run
from news.sources import hackernews, hf_papers
from news.store import SchemaError, Validator, dump_json, hidden_document, news_document
from news.util import engagement, iso

from .conftest import NOW, FakeClaude, FixtureFetcher, fixture_path, parse_fixture

CFG = load_config()
PLATFORM = platform_of(CFG)
CFG_KEYWORDS = __import__("news.keywords", fromlist=["compile_keywords"]).compile_keywords(CFG.keywords)


def ranks(items, groups):
    """The rank rank_document gives each item, with `groups` mapping item ids to their lead."""
    doc = {"items": [dict(i, group=groups[i["id"]]) if i["id"] in groups else dict(i) for i in items]}
    rank_document(doc, PLATFORM)
    return {i["id"]: i.get("rank") for i in doc["items"]}


def item(id_, source_id="xena", score=3, published="2026-11-22T10:00:00Z", **extra):
    return {"id": id_, "type": "blog", "source": source_id, "source_id": source_id, "title": f"Item {id_}",
            "url": f"https://example.org/{id_.split(':')[1]}", "authors": [], "published": published,
            "fetched": published, "source_text": "", "summary": None, "score": score,
            "relevant": None if score is None else True, **extra}


# ---------- the ranking rule ----------

def test_base_is_the_lead_score_not_the_best_member():
    # An arXiv paper scored 2 and a Mathstodon repost scored 4: the repost adds coverage but
    # cannot raise the paper's grade (it did when the base was the group's best score).
    paper = item("u:paper", "arxiv-api", score=2)
    repost = item("u:repost", "mathstodon-itp", score=4, published="2026-11-24T10:00:00Z")
    assert points(paper, [paper, repost], PLATFORM) == 2 + 1


def test_unjudged_lead_uses_the_earliest_judged_member():
    lead = item("u:lead", score=None)
    later = item("u:later", "hackernews", score=5, published="2026-11-23T00:00:00Z")
    earlier = item("u:earlier", "lean-zulip", score=2, published="2026-11-22T12:00:00Z")
    assert points(lead, [lead, later, earlier], PLATFORM) == 2 + 2


def test_unjudged_entry_counts_as_the_median_score():
    a, b = item("u:a", score=None), item("u:b", score=None)
    assert points(a, [a], PLATFORM) == UNJUDGED_SCORE == 3
    assert points(a, [a, b], PLATFORM) == UNJUDGED_SCORE  # same source: no coverage


def test_a_platform_counts_once_and_coverage_is_capped():
    lead = item("u:a", "mathstodon-leanprover")
    same_platform = [lead, item("u:b", "mathstodon-itp"), item("u:c", "mathstodon-rocq")]
    assert points(lead, same_platform, PLATFORM) == 3  # three hashtag feeds, one platform
    wide = [lead, item("u:b", "hackernews"), item("u:c", "lean-zulip"), item("u:d", "xena")]
    assert points(lead, wide, PLATFORM) == 3 + 2  # four platforms, capped at +2
    # Sources recorded in also_from count as coverage too, by platform.
    covered = item("u:e", "arxiv-api", also_from=["arxiv-rss", "hackernews-top"])
    assert points(covered, [covered], PLATFORM) == 3 + 1


def test_any_count_the_schema_allows_is_safe():
    assert engagement_bonus(item("u:a", engagement={"hn_points": 10 ** 320, "hf_upvotes": 10 ** 400})) == 0.5


def test_engagement_bonus_is_capped_and_takes_the_best_count():
    assert engagement_bonus(item("u:a")) == 0
    assert engagement_bonus(item("u:a", engagement={"hn_points": 100})) == 0.25
    assert engagement_bonus(item("u:a", engagement={"hn_points": 900, "hn_comments": 500})) == 0.5
    assert engagement_bonus(item("u:a", engagement={"hf_upvotes": 10, "hn_points": 20})) == 0.25
    quiet, loud = item("u:q"), item("u:l", "xena", engagement={"hn_points": 200})
    assert points(quiet, [quiet, loud], PLATFORM) == 3 + 0.5  # one platform, best member's bonus


def test_points_are_a_whole_number_of_units():
    # Score 1 and 56 Hacker News points: added as floats, 1 + 0.5 * (56 / 200) gave
    # 1.1400000000000001. Counted in 1/400 of a point it is exactly 456, divided once: 1.14. The
    # Lean port can then start from the same integer (issue #22).
    lone = item("u:a", score=1, engagement={"hn_points": 56})
    assert point_units(lone, [lone], PLATFORM) == 456 and points(lone, [lone], PLATFORM) == 456 / POINT_UNITS == 1.14
    when = datetime.fromisoformat("2026-11-22T10:00:00+00:00").timestamp() / 86400
    assert entry_rank(lone, [lone], PLATFORM) == round(when + HALF_LIFE_DAYS * math.log2(456 / 400), 6)
    # The schema also accepts whole numbers written as 1.0; the units stay a Python int.
    written = item("u:f", score=1.0, engagement={"hn_points": 56.0})
    assert type(point_units(written, [written], PLATFORM)) is int
    least = item("u:b", score=1)
    most = [item("u:c", "xena", score=5, engagement={"hn_points": 10 ** 17}), item("u:d", "arxiv-api"), item("u:e", "hackernews")]
    units = [point_units(least, [least], PLATFORM), point_units(most[0], most, PLATFORM)]
    assert units == [400, 3000] and all(type(u) is int for u in units)


def test_rank_uses_the_exact_earliest_time():
    # Cut to whole days, 5 points at 00:00 on 1 Dec would beat 4 points at 23:00 on 3 Dec;
    # with exact times the 4-point story is fresher by more than its lower points cost.
    five = item("u:five", score=5, published="2026-12-01T00:00:00Z")
    four = item("u:four", score=4, published="2026-12-03T23:00:00Z")
    r = ranks([five, four], {})
    assert r["u:four"] > r["u:five"]
    # A group is as old as its earliest item: a later repost does not make it fresher.
    paper = item("u:paper", "arxiv-api", score=4, published="2026-12-03T00:00:00Z")
    repost = item("u:repost", "mathstodon-itp", score=4, published="2026-12-07T00:00:00Z")
    grouped = ranks([repost, paper], {"u:paper": "u:paper", "u:repost": "u:paper"})
    alone = ranks([paper], {})
    assert grouped["u:paper"] == grouped["u:repost"]
    assert math.isclose(grouped["u:paper"] - alone["u:paper"], HALF_LIFE_DAYS * math.log2(5 / 4), abs_tol=2e-6)


def test_rank_orders_like_decay_at_any_time():
    rng = random.Random(19)
    entries = [item(f"u:{n}", rng.choice(["xena", "hackernews", "lean-zulip"]), score=rng.randint(1, 5),
                    published=iso(NOW - timedelta(hours=rng.randint(0, 24 * 14))),
                    engagement={"hn_points": rng.randint(0, 400)}) for n in range(60)]
    r = ranks(entries, {})
    by_rank = sorted(entries, key=lambda i: -r[i["id"]])
    for now in (NOW, NOW + timedelta(days=3), NOW + timedelta(days=30)):
        def decayed(i):
            age = (now - datetime.fromisoformat(i["published"].replace("Z", "+00:00"))).total_seconds() / 86400
            return points(i, [i], PLATFORM) * 0.5 ** (age / HALF_LIFE_DAYS)
        assert [i["id"] for i in by_rank] == [i["id"] for i in sorted(entries, key=lambda i: -decayed(i))]


def test_every_group_member_carries_the_group_rank():
    a, b, c = item("u:a", "xena"), item("u:b", "hackernews", score=5), item("u:c", "tao-blog")
    r = ranks([a, b, c], {"u:a": "u:a", "u:b": "u:a"})
    assert r["u:a"] == r["u:b"] != r["u:c"]
    assert set(r) == {"u:a", "u:b", "u:c"}


def test_platforms_in_the_config():
    for s in CFG.sources:
        if s.id.startswith("mathstodon-") or s.id in ("tao-mathstodon", "lean-mastodon"):
            assert PLATFORM(s.id) == "mastodon", s.id
    pairs = [("hackernews", "hackernews-top"), ("lean-zulip", "lean-zulip-discussions"), ("arxiv-api", "arxiv-rss"),
             ("quanta-math", "quanta-cs"), ("lean-fro-bluesky", "buzzard-bluesky"),
             ("anthropic-news", "anthropic-research"), ("anthropic-news", "anthropic-engineering")]
    for a, b in pairs:
        assert PLATFORM(a) == PLATFORM(b), (a, b)
    assert PLATFORM("xena") == "xena" and PLATFORM("removed-source") == "removed-source"
    assert PLATFORM("hf-daily-papers") != PLATFORM("arxiv-api")  # a different venue for the same papers


# ---------- ranks in the outputs, never in the archive ----------

def test_documents_carry_ranks_on_copies():
    a, b = item("u:a"), item("u:b", "hackernews", hidden=True, score=1, relevant=False)
    news, hidden = news_document([a, b]), hidden_document([a, b])
    assert rank_document(news, PLATFORM) == [] and rank_document(hidden, PLATFORM) == []
    assert [i["rank"] for i in news["items"]] == [ranks([a], {})["u:a"]]
    assert [i["rank"] for i in hidden["items"]] == [ranks([b], {})["u:b"]]
    assert "rank" not in a and "rank" not in b
    Validator().check(news, "news.json")
    Validator().check(hidden, "hidden.json")


def test_an_unreadable_date_leaves_its_entry_unranked():
    # The schema checks only the shape of a date, so 31 November gets through.
    bad = item("u:bad", published="2020-11-31T00:00:00Z", rank=99999.5)  # a stale rank copied by hand
    good = item("u:good")
    doc = {"items": [good, bad]}
    assert rank_document(doc, PLATFORM) == ["u:bad"]
    assert "rank" not in doc["items"][1] and isinstance(doc["items"][0]["rank"], float)
    # In a group, the readable dates still rank the entry.
    grouped = ranks([good, bad], {"u:good": "u:good", "u:bad": "u:good"})
    assert grouped["u:good"] == grouped["u:bad"] is not None


def test_monthly_archive_files_cannot_hold_rank_or_group():
    v = Validator()
    for extra in ({"rank": 99999.5}, {"group": "u:a"}):
        ranked = item("u:a", **extra)
        v.check({"version": 1, "updated": None, "items": [ranked]}, "news.json")
        with pytest.raises(SchemaError):
            v.check({"version": 1, "month": "2026-11", "items": [ranked]}, "archive/2026-11.json")


def test_schema_accepts_old_records_and_new_fields():
    v = Validator()
    old = item("u:old")
    assert v.item_error(old) is None
    new = item("u:new", engagement={"hn_points": 12, "hn_comments": 0, "hf_upvotes": 3}, also_from=["hackernews"], rank=20450.5)
    assert v.item_error(new) is None
    assert v.item_error(item("u:bad", engagement={"hn_points": -1})) is not None
    assert v.item_error(item("u:top", engagement={"hn_points": 10 ** 18 - 1})) is None
    assert v.item_error(item("u:bad", engagement={"hn_points": 10 ** 18})) is not None  # past the count limit
    assert v.item_error(item("u:bad", engagement={"likes": 3})) is not None


def test_engagement_helper_leaves_out_malformed_counts():
    assert engagement(hn_points=12, hn_comments="7", hf_upvotes=None) == {"hn_points": 12, "hn_comments": 7}
    assert engagement(hn_points=-3, hn_comments=2.5, hf_upvotes=True) == {}
    assert engagement(hn_points="lots", hn_comments="²", hf_upvotes="١٢") == {}  # digits int() rejects or Python reads as 12


def test_a_malformed_count_costs_only_its_own_story():
    created = int((NOW - timedelta(hours=1)).timestamp())
    hits = [{"objectID": "1", "title": "Formal verification in Lean 4, part 1", "url": "https://example.org/1",
             "points": "N/A", "num_comments": 3, "created_at_i": created},
            {"objectID": "2", "title": "Formal verification in Lean 4, part 2", "url": "https://example.org/2",
             "points": 40, "num_comments": "many", "created_at_i": created}]
    items = hackernews.select(CFG.source("hackernews"), hits, CFG_KEYWORDS, NOW)
    assert [i["title"] for i in items] == ["Formal verification in Lean 4, part 2"]  # no readable points: below 5
    assert items[0]["engagement"] == {"hn_points": 40}
    assert "40 points, 0 comments" in items[0]["source_text"]
    rows = [{"paper": {"id": "2612.00001", "title": "One", "upvotes": "²", "summary": "s"}, "publishedAt": "2026-11-22T00:00:00Z"},
            {"paper": {"id": "2612.00002", "title": "Two", "upvotes": 7, "summary": "s"}, "publishedAt": "2026-11-22T00:00:00Z"}]
    papers = hf_papers.parse(CFG.source("hf-daily-papers"), json.dumps(rows).encode(), NOW)
    assert [("engagement" in p, p["source_text"][:5]) for p in papers] == [(False, "s"), (True, "7 upv")]


def test_parsers_store_counts():
    hf = parse_fixture(CFG.source("hf-daily-papers"), fixture_path("hf-daily-papers").read_bytes(), NOW, [])
    rows = [r for r in json.loads(fixture_path("hf-daily-papers").read_bytes()) if r["paper"].get("id")]
    assert len(hf) == len(rows) and any("engagement" in i for i in hf)
    assert [i.get("engagement", {}).get("hf_upvotes") for i in hf] == [r["paper"].get("upvotes") for r in rows]
    top = parse_fixture(CFG.source("hackernews-top"), fixture_path("hackernews-top").read_bytes(), NOW, [])
    hits = {h["title"]: h for h in json.loads(fixture_path("hackernews-top").read_bytes())["hits"]}
    assert top
    for i in top:
        hit = hits[i["title"]]
        assert i["engagement"]["hn_points"] == hit["points"]
        assert i["engagement"].get("hn_comments") == hit.get("num_comments")


# ---------- repeat deliveries add coverage and counts ----------

def test_with_coverage_merges_only_new_information():
    stored = item("u:a", "arxiv-api", same_as=None, summary="s")
    hn = dict(item("u:a", "hackernews", score=None), engagement={"hn_points": 50, "hn_comments": 3})
    merged = with_coverage(stored, hn)
    assert merged["also_from"] == ["hackernews"] and merged["engagement"] == {"hn_points": 50, "hn_comments": 3}
    assert {k: v for k, v in merged.items() if k not in ("also_from", "engagement")} == stored
    assert with_coverage(merged, hn) is None  # nothing new
    lower = dict(hn, engagement={"hn_points": 40, "hn_comments": 9})
    assert with_coverage(merged, lower)["engagement"] == {"hn_points": 50, "hn_comments": 9}  # each count keeps its larger value
    assert with_coverage(stored, item("u:a", "arxiv-api")) is None  # its own source again
    assert "also_from" not in stored  # the stored item is not changed in place


def test_a_story_is_as_old_as_its_earliest_delivery_whichever_came_first():
    # Hacker News dates a story by its submission, arXiv by the paper: the same id, two dates.
    hn = dict(item("arxiv:2612.05735", "hackernews", score=4, published="2026-12-07T09:00:00Z"),
              engagement={"hn_points": 250})
    paper = item("arxiv:2612.05735", "arxiv-api", score=4, published="2026-12-01T00:00:00Z")
    hn_first = with_coverage(hn, paper)
    paper_first = with_coverage(paper, hn)
    assert hn_first["earliest_published"] == "2026-12-01T00:00:00Z"
    assert hn_first["published"] == "2026-12-07T09:00:00Z"  # Newest still shows the story where it arrived
    assert "earliest_published" not in paper_first
    assert ranks([hn_first], {}) == ranks([paper_first], {})
    assert with_coverage(hn_first, paper) is None  # nothing new the second time


PAPER_URL = "https://arxiv.org/abs/2612.05735"
FEED = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>Formal verification of a sorting network</title><link>{PAPER_URL}</link>
<pubDate>Sun, 22 Nov 2026 10:00:00 +0000</pubDate></item></channel></rss>""".encode()


def hn_reply(points, url=PAPER_URL, title="Formal verification of a sorting network, in Lean 4"):
    created = int((NOW - timedelta(hours=2)).timestamp())
    return json.dumps({"hits": [{"objectID": "1", "title": title, "url": url, "points": points,
                                 "num_comments": 12, "author": "a", "created_at_i": created}]}).encode()


def _cfg(*ids):
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id in ids
    return cfg


def _run(tmp_path, cfg, overrides, now=NOW, **kw):
    return run(cfg, data_dir=tmp_path / "data", fetcher=FixtureFetcher(overrides), now=now, use_claude=kw.pop("use_claude", False),
               synonyms=[], log=lambda s: None, ignore_schedule=True, **kw)


def _archive(tmp_path):
    return {i["id"]: i for f in (tmp_path / "data" / "archive").glob("*.json") for i in json.loads(f.read_text())["items"]}


def _news(tmp_path, name="news.json"):
    return json.loads((tmp_path / "data" / name).read_text())["items"]


def _edit(tmp_path, item_id, **fields):
    for f in (tmp_path / "data" / "archive").glob("*.json"):
        doc = json.loads(f.read_text())
        for i in doc["items"]:
            if i["id"] == item_id:
                i.update(fields)
        f.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")


def test_a_later_delivery_adds_its_source_and_counts(tmp_path):
    _run(tmp_path, _cfg("xena"), {"xena": FEED})
    (paper_id,) = _archive(tmp_path)
    _edit(tmp_path, paper_id, score=4, relevant=True, summary="A paper.", same_as=None)
    before = _archive(tmp_path)[paper_id]
    meta = _run(tmp_path, _cfg("xena", "hackernews"), {"xena": FEED, "hackernews": hn_reply(250)}, now=NOW + timedelta(hours=1))
    after = _archive(tmp_path)[paper_id]
    assert after["also_from"] == ["hackernews"]
    assert after["engagement"] == {"hn_points": 250, "hn_comments": 12}
    assert {k: v for k, v in after.items() if k not in ("also_from", "engagement")} == before
    assert meta["counts"]["new_kept"] == 0 and len(_archive(tmp_path)) == 1
    (shown,) = _news(tmp_path)
    assert shown["rank"] == ranks([after], {})[paper_id]


def test_a_delivery_in_the_same_run_is_merged_before_storing(tmp_path):
    _run(tmp_path, _cfg("xena", "hackernews"), {"xena": FEED, "hackernews": hn_reply(250)})
    (stored,) = _archive(tmp_path).values()
    assert {stored["source_id"], *stored["also_from"]} == {"xena", "hackernews"}
    assert stored["engagement"]["hn_points"] == 250


def test_counts_rise_but_never_fall_and_survive_a_failed_poll(tmp_path):
    cfg = _cfg("hackernews")
    _run(tmp_path, cfg, {"hackernews": hn_reply(50)})
    (item_id,) = _archive(tmp_path)
    _run(tmp_path, cfg, {"hackernews": hn_reply(300)}, now=NOW + timedelta(hours=1))
    assert _archive(tmp_path)[item_id]["engagement"]["hn_points"] == 300
    _run(tmp_path, cfg, {"hackernews": hn_reply(250)}, now=NOW + timedelta(hours=2))
    assert _archive(tmp_path)[item_id]["engagement"]["hn_points"] == 300
    meta = _run(tmp_path, cfg, {"hackernews": b"not json"}, now=NOW + timedelta(hours=3))
    assert any(e["source"] == "hackernews" for e in meta["errors"])
    assert _archive(tmp_path)[item_id]["engagement"]["hn_points"] == 300
    assert "also_from" not in _archive(tmp_path)[item_id]  # its own source, polled again


def test_coverage_reaches_an_item_stored_under_an_older_id(tmp_path):
    # Zulip items used to be keyed by a hash of their link; their current id is the message id.
    url = "https://leanprover.zulipchat.com/#narrow/channel/113486-announce/topic/Release/near/647576765"
    old = item(link_id(url), "lean-zulip", score=4, published="2026-11-22T10:00:00Z", url=url, type="lean")
    data = tmp_path / "data" / "archive"
    data.mkdir(parents=True)
    (data / "2026-11.json").write_text(dump_json({"version": 1, "month": "2026-11", "items": [old]}))
    _run(tmp_path, _cfg("hackernews"), {"hackernews": hn_reply(80, url=url)})
    stored = _archive(tmp_path)
    assert list(stored) == [old["id"]]
    assert stored[old["id"]]["also_from"] == ["hackernews"] and stored[old["id"]]["engagement"]["hn_points"] == 80


def _archive_of(tmp_path, items):
    data = tmp_path / "data" / "archive"
    data.mkdir(parents=True, exist_ok=True)
    months = {}
    for i in items:
        months.setdefault(i["published"][:7], []).append(i)
    for month, its in months.items():
        (data / f"{month}.json").write_text(dump_json({"version": 1, "month": month, "items": its}))


@pytest.mark.parametrize("within_page", [True, False])
def test_an_impossible_date_never_stops_the_run(tmp_path, within_page):
    bad = item("u:bad", published="2020-11-31T00:00:00Z")
    count = 3 if within_page else 301  # 301 newer entries push it off the page
    newer = [item(f"u:n{n}", published=iso(NOW - timedelta(minutes=n + 1))) for n in range(count)]
    _archive_of(tmp_path, newer + [bad])
    _run(tmp_path, _cfg(), {})
    shown = {i["id"]: i for i in _news(tmp_path)}
    assert len(shown) == min(count + 1, 300)
    assert ("u:bad" in shown) == within_page
    assert "rank" not in shown.get("u:bad", {}) and all("rank" in i for k, i in shown.items() if k != "u:bad")


def test_a_copy_found_only_by_title_records_nothing(tmp_path):
    _run(tmp_path, _cfg("xena"), {"xena": FEED})
    other = hn_reply(250, url="https://example.org/elsewhere", title="Formal verification of a sorting network")
    _run(tmp_path, _cfg("xena", "hackernews"), {"xena": FEED, "hackernews": other}, now=NOW + timedelta(hours=1))
    (stored,) = _archive(tmp_path).values()
    assert "also_from" not in stored and "engagement" not in stored


def test_a_second_run_on_the_same_replies_changes_nothing(tmp_path):
    cfg = _cfg("xena", "hackernews")
    overrides = {"xena": FEED, "hackernews": hn_reply(250)}
    _run(tmp_path, cfg, overrides)
    snapshot = {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name not in ("meta.json", "http_cache.json")}
    second = _run(tmp_path, cfg, overrides, now=NOW + timedelta(minutes=5))
    assert second["_changed"] == []
    after = {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name not in ("meta.json", "http_cache.json")}
    assert after == snapshot


def test_full_run_ranks_every_shown_item_and_keeps_the_archive_clean(tmp_path):
    run(load_config(), data_dir=tmp_path / "data", fetcher=FixtureFetcher(), now=NOW, use_claude=False,
        synonyms=[], log=lambda s: None)
    shown = _news(tmp_path)
    assert shown and all(isinstance(i["rank"], float) for i in shown)
    groups = {}
    for i in shown:
        if i.get("group"):
            groups.setdefault(i["group"], set()).add(i["rank"])
    assert all(len(r) == 1 for r in groups.values())
    assert all("rank" not in i and "group" not in i for i in _archive(tmp_path).values())


def test_hidden_items_are_ranked_alone(tmp_path):
    cfg = _cfg("xena")
    cfg.source("xena").params["trusted"] = False

    def reject(lines):
        return "end_turn", [{"id": l["id"], "relevant": False, "type": "blog", "score": 1, "summary": "no"} for l in lines]

    _run(tmp_path, cfg, {"xena": FEED}, use_claude=True, claude_client=FakeClaude([reject]))
    (hidden,) = _news(tmp_path, "hidden.json")
    assert hidden["rank"] == ranks([_archive(tmp_path)[hidden["id"]]], {})[hidden["id"]]


# ---------- round-2 review fixes ----------

PLAIN_TITLE = "A sorting network result"  # no keyword in it


def hf_reply(title=PLAIN_TITLE, paper="2612.05735", upvotes=3):
    return json.dumps([{"paper": {"id": paper, "title": title, "upvotes": upvotes, "summary": "A paper."},
                        "publishedAt": "2026-11-22T00:00:00Z"}]).encode()


def _relevant(lines):
    return "end_turn", [{"id": l["id"], "relevant": True, "type": "news", "score": 4, "summary": "On topic."} for l in lines]


def test_the_first_copy_in_a_run_is_kept_and_later_copies_add_coverage(tmp_path):
    # Which copy is kept is the rule from before #19 (the first, in config order); a later
    # copy of the same paper, here one that fails its keyword filter, adds its source, its
    # count and its earlier date, and a second run on the same replies changes nothing.
    cfg = _cfg("hf-daily-papers", "hackernews-top")
    fake = FakeClaude([_relevant] * 3)
    replies = {"hf-daily-papers": hf_reply(upvotes=15), "hackernews-top": hn_reply(250, title=PLAIN_TITLE)}
    _run(tmp_path, cfg, replies, use_claude=True, claude_client=fake)
    (stored,) = _archive(tmp_path).values()
    assert stored["source_id"] == "hackernews-top" and stored["relevant"] is True and len(fake.requests) == 1
    assert stored["also_from"] == ["hf-daily-papers"]
    assert stored["engagement"] == {"hn_points": 250, "hn_comments": 12, "hf_upvotes": 15}
    assert stored["earliest_published"] == "2026-11-22T00:00:00Z"
    snapshot = {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name not in ("meta.json", "http_cache.json")}
    again = _run(tmp_path, cfg, replies, now=NOW + timedelta(minutes=5), use_claude=True, claude_client=FakeClaude([_relevant] * 3))
    assert again["_changed"] == []
    assert snapshot == {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name not in ("meta.json", "http_cache.json")}


def _month_file(tmp_path):
    return next((tmp_path / "data" / "archive").glob("2026-11.json"))


def _rewrite(tmp_path, change):
    path = _month_file(tmp_path)
    path.write_text(change(path.read_text()))


def _json_edit(change):
    def edit(text):
        doc = json.loads(text)
        change(doc)
        return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    return edit


def _all_files(tmp_path):
    return {str(p.relative_to(tmp_path)): p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file()}


SAME_MONTH = FEED.replace(b"https://arxiv.org/abs/2612.05735", b"https://example.org/same-month") \
                 .replace(b"Formal verification of a sorting network", b"A different story in November")


@pytest.mark.parametrize("change, message", [
    (_json_edit(lambda d: d.update(itmes=d.pop("items"))), "'items' is a required property"),  # misspelt: not an empty month
    (lambda t: t.replace('"items": [', '"items": [], "items": [', 1), "appears twice"),  # json would keep the empty one
    (_json_edit(lambda d: d["items"].append(dict(d["items"][0], title="Another row"))), "is also at"),  # one id, two rows
    (_json_edit(lambda d: d.update(version=2)), "version"),
    (_json_edit(lambda d: d.update(month="2000-01")), "does not match the file name"),
    (_json_edit(lambda d: d["items"][0].update(rank=99999.5)), "rank"),  # copied from news.json by mistake
    (_json_edit(lambda d: d["items"][0].update(engagement={"hn_points": 10 ** 18})), "hn_points"),  # past the count limit
    (lambda t: t.replace('"source_text"', '"engagement": {"hn_points": ' + "9" * 4301 + '}, "source_text"', 1), "hn_points"),
    # Numbers Python would change on reading, where a reader that keeps them exact would not
    # (issue #22): a decimal count it rounds, a whole number written as a decimal, and a
    # 19-digit number it would read as text, which then passed as a title.
    (lambda t: t.replace('"source_text"', '"engagement": {"hn_points": 9007199254740993.0}, "source_text"', 1), "hn_points"),
    (lambda t: t.replace('"score": null', '"score": 3.0', 1), "score"),
    (lambda t: t.replace('"score": null', '"score": NaN', 1), "score"),
    (lambda t: re.sub(r'"title": "[^"]*"', '"title": 1234567890123456789', t, count=1), "title"),
])
def test_a_broken_month_file_stops_the_run_before_anything_happens(tmp_path, change, message):
    cfg = _cfg("xena")
    _run(tmp_path, cfg, {"xena": FEED})
    _rewrite(tmp_path, change)
    before = _all_files(tmp_path)
    fetcher, fake = FixtureFetcher({"xena": SAME_MONTH}), FakeClaude([_relevant] * 3)
    with pytest.raises(SchemaError, match=message):
        run(cfg, data_dir=tmp_path / "data", fetcher=fetcher, now=NOW + timedelta(hours=1), use_claude=True,
            claude_client=fake, synonyms=[], log=lambda s: None, ignore_schedule=True)
    assert fetcher.calls == {} and fake.requests == [] and fake.match_requests == []
    assert _all_files(tmp_path) == before  # the month's rows survive, every file unchanged


def test_without_the_check_that_arrival_would_overwrite_the_month(tmp_path, monkeypatch):
    # The fixture above really stores an item in the damaged month: read unchecked, the month
    # looks empty and loses its rows.
    import news.run as run_module
    cfg = _cfg("xena")
    _run(tmp_path, cfg, {"xena": FEED})
    _rewrite(tmp_path, _json_edit(lambda d: d.update(itmes=d.pop("items"))))
    unchecked = run_module.Archive
    monkeypatch.setattr(run_module, "Archive", lambda data_dir, validator=None: unchecked(data_dir))
    _run(tmp_path, cfg, {"xena": SAME_MONTH}, now=NOW + timedelta(hours=1))
    rows = json.loads(_month_file(tmp_path).read_text())["items"]
    assert [r["title"] for r in rows] == ["A different story in November"]


def test_copies_before_the_kept_one_add_their_coverage_in_the_same_run(tmp_path):
    # Without Claude the screened Hacker News copy waits, and the trusted blog's copy is kept;
    # the HN copy still adds its source and points in this run, so an identical replay changes nothing.
    cfg = _cfg("hackernews-top", "xena")
    replies = {"hackernews-top": hn_reply(250), "xena": FEED}
    _run(tmp_path, cfg, replies)
    (stored,) = _archive(tmp_path).values()
    assert stored["source_id"] == "xena" and stored["also_from"] == ["hackernews-top"]
    assert stored["engagement"]["hn_points"] == 250
    snapshot = _all_files(tmp_path)
    again = _run(tmp_path, cfg, replies, now=NOW + timedelta(hours=1))
    assert again["_changed"] == []
    changed = {k for k, v in _all_files(tmp_path).items() if snapshot.get(k) != v}
    assert changed <= {"data/meta.json", "data/http_cache.json"}


def test_numbers_too_long_to_be_counts_are_left_out():
    created = int((NOW - timedelta(hours=1)).timestamp())
    huge = "9" * 4301  # past Python's limit on converting long numbers (3.11 and later)
    content = ('{"hits": [{"objectID": "1", "title": "Formal verification in Lean 4, part 1", "url": "https://example.org/1", '
               f'"points": {huge}, "num_comments": "{huge}", "created_at_i": {created}}}, '
               '{"objectID": "2", "title": "Formal verification in Lean 4, part 2", "url": "https://example.org/2", '
               f'"points": 40, "num_comments": 2, "created_at_i": {created}}}]}}').encode()
    items = hackernews.parse(CFG.source("hackernews"), content, NOW, CFG_KEYWORDS)
    assert [(i["title"][-6:], i["engagement"]) for i in items] == [("part 2", {"hn_points": 40, "hn_comments": 2})]
    assert engagement(hn_points=huge, hn_comments="1" * 19) == {}
    rows = ('[{"paper": {"id": "2612.00001", "title": "One", "upvotes": ' + huge + ', "summary": "s"}, "publishedAt": "2026-11-22T00:00:00Z"},'
            ' {"paper": {"id": "2612.00002", "title": "Two", "upvotes": "' + huge + '", "summary": "s"}, "publishedAt": "2026-11-22T00:00:00Z"},'
            ' {"paper": {"id": "2612.00003", "title": "Three", "upvotes": 7, "summary": "s"}, "publishedAt": "2026-11-22T00:00:00Z"}]')
    papers = hf_papers.parse(CFG.source("hf-daily-papers"), rows.encode(), NOW)
    assert [p.get("engagement") for p in papers] == [None, None, {"hf_upvotes": 7}]


def test_the_unjudged_lead_fallback_ignores_delivery_order():
    lead = item("u:lead", "lab-lean-repos", score=None, published="2026-12-02T00:00:00Z")
    late = item("u:low", "lab-lean-repos", score=2, published="2026-12-07T00:00:00Z", earliest_published="2026-12-01T00:00:00Z")
    early = item("u:low", "lab-lean-repos", score=2, published="2026-12-01T00:00:00Z")
    high = item("u:high", "lab-lean-repos", score=5, published="2026-12-03T00:00:00Z")
    assert points(lead, [lead, late, high], PLATFORM) == points(lead, [lead, early, high], PLATFORM) == 2


@pytest.mark.parametrize("order", [(150, 50), (50, 150), (5, 4), (4, 5)])
def test_one_poll_keeps_the_largest_count_hacker_news_gave(order):
    from types import SimpleNamespace

    from news.keywords import compile_keywords
    from news.sources import FetchContext
    replies = iter(hn_reply(p, title="Formal verification of a sorting network, in Lean 4") for p in order)

    class Http:
        def get(self, url, params=None, conditional=True, **kw):
            return SimpleNamespace(status=200, content=next(replies))

    ctx = FetchContext(http=Http(), now=NOW, keywords=compile_keywords(["formal verification", "Lean 4"]))
    (story,) = hackernews.fetch(CFG.source("hackernews"), ctx).items
    assert story["engagement"]["hn_points"] == max(order)


def test_a_readable_date_repairs_an_unreadable_one():
    broken = item("u:a", published="2026-11-31T00:00:00Z")
    assert ranks([broken], {})["u:a"] is None
    fixed = with_coverage(broken, item("u:a", published="2026-11-22T00:00:00Z"))
    assert fixed["earliest_published"] == "2026-11-22T00:00:00Z" and ranks([fixed], {})["u:a"] is not None
    assert with_coverage(fixed, item("u:a", published="2026-11-22T00:00:00Z")) is None


def test_github_feeds_are_one_platform():
    a = item("u:a", "anthropic-formal-math", score=5)
    b = item("u:b", "openai-math", score=5)
    assert points(a, [a, b], PLATFORM) == 5  # two commit feeds on GitHub: one platform
    hn = item("u:c", "hackernews")
    assert points(a, [a, hn], PLATFORM) == 6  # a Hacker News story about the repository counts


def test_after_a_week_identical_replies_change_only_the_dedup_state(tmp_path):
    cfg = _cfg("xena")
    _run(tmp_path, cfg, {"xena": FEED})
    later = _run(tmp_path, cfg, {"xena": FEED}, now=NOW + timedelta(days=8))
    assert later["_changed"] == ["seen.json"]  # the title key expired; news.json, ranks included, did not move


def test_the_built_site_ships_the_shared_code_inside_app_js(tmp_path):
    from news.config import ROOT
    from news.serve import build_site
    out = build_site(tmp_path / "_site", data_dir=tmp_path / "data")
    app = (out / "app.js").read_text()
    assert app.startswith((ROOT / "site" / "feed-core.js").read_text())
    assert app.endswith((ROOT / "site" / "app.js").read_text())
    assert "feed-core.js" not in (out / "index.html").read_text()


# ---------- round-3 review fixes ----------

def _hn_fetch(*replies, keywords=("formal verification", "Lean 4", "progress")):
    """Run the keyword Hacker News source on these replies, one per keyword search."""
    from types import SimpleNamespace

    from news.keywords import compile_keywords
    from news.sources import FetchContext
    queue = iter(replies)

    class Http:
        def get(self, url, params=None, conditional=True, **kw):
            return SimpleNamespace(status=200, content=next(queue, b'{"hits": []}'))

    ctx = FetchContext(http=Http(), now=NOW, keywords=compile_keywords(list(keywords)))
    return hackernews.fetch(CFG.source("hackernews"), ctx).items


def _hits_reply(*hits):
    return json.dumps({"hits": list(hits)}).encode()


def _hit(oid="7", title="Formal verification in Lean 4", points=50, comments=3, created=None, url="https://example.org/story"):
    return {"objectID": oid, "title": title, "url": url, "points": points, "num_comments": comments,
            "created_at_i": int((NOW - timedelta(hours=1)).timestamp()) if created is None else created}


def test_hacker_news_keeps_the_latest_copy_of_a_submission_with_its_largest_counts():
    ms = int((NOW - timedelta(hours=1)).timestamp() * 1000)  # milliseconds by mistake: year 57000
    items = _hn_fetch(_hits_reply(_hit(points=60, comments=2), _hit(oid="8", url="https://example.org/sibling", points=30)),
                      _hits_reply(_hit(points=50, comments=9), _hit(oid="9", url="https://example.org/bad-time", points=500, created=ms)))
    by_url = {i["url"]: i for i in items}
    assert by_url["https://example.org/story"]["engagement"] == {"hn_points": 60, "hn_comments": 9}
    assert set(by_url) == {"https://example.org/story", "https://example.org/sibling"}  # the bad time costs only its story


def test_hacker_news_submissions_are_told_apart_by_their_id_as_before():
    # Two submissions of one paper stay two items (the run keeps the first, as before) ...
    items = _hn_fetch(_hits_reply(_hit(oid="8", title="Formal verification of X, newer"), _hit(oid="7", title="Formal verification of X")))
    assert sorted(i["title"] for i in items) == ["Formal verification of X", "Formal verification of X, newer"]
    # ... and one submission whose link changed between two searches stays one item, the latest.
    items = _hn_fetch(_hits_reply(_hit(url="https://example.org/draft")), _hits_reply(_hit(url="https://example.org/final")))
    assert [i["url"] for i in items] == ["https://example.org/final"]


def test_a_malformed_earlier_copy_is_only_read_for_its_counts():
    broken = dict(_hit(points=99), title=["Formal verification"])  # not a string
    items = _hn_fetch(_hits_reply(broken, _hit(oid="8", url="https://example.org/sibling")), _hits_reply(_hit(points=40)))
    by_url = {i["url"]: i for i in items}
    assert set(by_url) == {"https://example.org/story", "https://example.org/sibling"}
    assert by_url["https://example.org/story"]["engagement"]["hn_points"] == 99


def test_long_ids_stay_distinct_and_the_count_limit_is_the_same_for_numbers_and_text():
    content = ('{"hits": [' + ",".join(
        '{"objectID": %s, "title": "Formal verification in Lean 4, %s", "url": "", "points": 9, "created_at_i": %d}'
        % (oid, oid[-1], int((NOW - timedelta(hours=1)).timestamp())) for oid in ("1000000000000000000", "1000000000000000001")) + "]}").encode()
    items = hackernews.parse(CFG.source("hackernews"), content, NOW, CFG_KEYWORDS)
    assert len({i["url"] for i in items}) == 2
    top = 10 ** 18 - 1
    assert engagement(a=top, b=str(top)) == {"a": top, "b": top}
    assert engagement(a=top + 1, b=str(top + 1)) == {}


def test_a_score_without_a_verdict_is_not_a_judgement():
    pending_lead = item("u:lead", score=5, relevant=None)
    judged_member = item("u:m", score=2, published="2026-11-23T00:00:00Z")
    assert points(pending_lead, [pending_lead, judged_member], PLATFORM) == 2
    unjudged = item("u:lead", score=None)
    pending_member = item("u:p", score=5, relevant=None, published="2026-11-21T00:00:00Z")  # earlier, but no verdict
    assert points(unjudged, [unjudged, pending_member, judged_member], PLATFORM) == 2
    trusted_no = item("u:t", score=1, relevant=False)  # a "no" for a visible trusted item is still a verdict
    assert points(trusted_no, [trusted_no], PLATFORM) == 1


def test_the_site_build_fails_without_its_shared_code_and_keeps_the_old_build(tmp_path):
    from news.config import ROOT
    from news.serve import build_site
    out = build_site(tmp_path / "_site", data_dir=tmp_path / "data")
    built = (out / "app.js").read_text()
    site = tmp_path / "site"
    site.mkdir()
    for f in ("index.html", "app.js"):
        (site / f).write_text((ROOT / "site" / f).read_text())
    with pytest.raises(FileNotFoundError, match="feed-core.js"):
        build_site(tmp_path / "_site", site_dir=site, data_dir=tmp_path / "data")
    assert (out / "app.js").read_text() == built

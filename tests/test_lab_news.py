"""AI lab news (issue #21): lab blogs judged by Claude, security and cryptography where AI or
formal methods are involved, and a warning when a source has stopped posting."""

from __future__ import annotations

import json
from datetime import timedelta
from email.utils import format_datetime

import pytest

from news.claude import SYSTEM_PROMPT
from news.config import ConfigError, load_config
from news.fetch import SourceReport, fetch_sources, note_last_post
from news.net import HttpClient
from news.sources import SourceResult, feed
from news.util import iso

from .conftest import NOW, FakeClaude, FixtureFetcher, fixture_path
from .test_pipeline import _run

LABS = ["deepmind-blog", "openai-news", "anthropic-news", "anthropic-research", "anthropic-engineering", "mistral"]


def _report(src):
    return SourceReport(id=src.id, name=src.name, type=src.type)


def test_lab_blogs_are_judged_by_claude_and_meta_stays_off():
    cfg = load_config()
    enabled = {s.id: s for s in cfg.enabled_sources}
    for sid in LABS:
        assert enabled[sid].param("needs_claude") is True and enabled[sid].filter == "none", sid
    assert enabled["mistral"].url == "https://mistral.ai/rss.xml"
    assert "meta-ai" not in enabled
    assert {sid: enabled[sid].param("stale_after_days") for sid in LABS} == {
        "deepmind-blog": 21, "openai-news": 21, "anthropic-news": 30, "anthropic-research": 21,
        "anthropic-engineering": 180, "mistral": 45}


def test_the_prompt_covers_ai_and_security_but_not_security_products():
    assert "security and cryptography where AI or formal methods are involved" in SYSTEM_PROMPT
    assert "weaknesses their models found in widely used cryptography" in SYSTEM_PROMPT
    assert "an exploit that makes a proof checker accept a false proof" in SYSTEM_PROMPT
    assert "announcements for AI security tools and services are not findings" in SYSTEM_PROMPT
    assert "no connection to AI, proof assistants or formal methods" in SYSTEM_PROMPT


@pytest.mark.parametrize("value", [0, -3, "21", 2.5, True, 3651, 1000000])
def test_stale_after_days_must_be_a_whole_number_of_days(tmp_path, value):
    p = tmp_path / "s.yaml"
    p.write_text("sources:\n  - {id: a, name: A, kind: feed, type: news, url: 'https://e.org', stale_after_days: %s}\n"
                 % json.dumps(value))
    with pytest.raises(ConfigError, match="stale_after_days"):
        load_config(p)


def _rss(*items: tuple[str, str | None]) -> bytes:
    """An RSS feed with (title, RFC 822 date or None) items."""
    body = "".join(f"<item><title>{title}</title><link>https://lab.example/{k}</link>"
                   + (f"<pubDate>{date}</pubDate>" if date else "") + "</item>"
                   for k, (title, date) in enumerate(items))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Lab</title>{body}</channel></rss>'.encode()


def _note(source_id, st, content, now):
    """Parse a feed with the real RSS parser and note its newest post, as fetch_sources does."""
    src = load_config().source(source_id)
    rep = _report(src)
    note_last_post(src, st, rep, feed.parse(src, content, now) if content else [], now)
    return rep


def _rfc(dt):
    return format_datetime(dt, usegmt=True)


def test_a_source_is_stale_once_its_newest_post_is_older_than_its_limit():
    st: dict = {}  # mistral: 45 days
    rep = _note("mistral", st, _rss(("a", _rfc(NOW - timedelta(days=44))), ("b", _rfc(NOW - timedelta(days=50)))), NOW)
    assert st["last_post"] == iso(NOW - timedelta(days=44)) and not rep.stale and rep.warning is None
    # a later run that gets no items (not modified, skipped, or failed) keeps the date
    later = NOW + timedelta(days=2)
    rep = _note("mistral", st, None, later)
    assert rep.stale and rep.last_post == st["last_post"]
    assert rep.warning == f"no new post since {st['last_post'][:10]} (more than 45 days)"
    # a new post clears it
    rep = _note("mistral", st, _rss(("c", _rfc(later - timedelta(days=1)))), later)
    assert not rep.stale and st["last_post"] == iso(later - timedelta(days=1))


def test_undated_future_dated_and_unreadable_posts_do_not_count():
    st: dict = {}
    content = _rss(("undated", None), ("future", _rfc(NOW + timedelta(days=300))))
    rep = _note("anthropic-news", st, content, NOW)  # 30 days
    assert rep.last_post is None and not rep.stale
    # still only undated and future-dated posts 31 days later: flagged
    rep = _note("anthropic-news", st, content, NOW + timedelta(days=31))
    assert rep.stale and rep.warning == f"no dated post seen since {iso(NOW)[:10]} (more than 30 days)"
    src = load_config().source("anthropic-news")
    rep = _report(src)
    note_last_post(src, {}, rep, [{"url": "https://e.org\uff1a443/x", "published": iso(NOW - timedelta(days=1)),
                                  "fetched": iso(NOW)}], NOW)
    assert rep.last_post is None


def test_an_empty_feed_is_flagged_once_its_limit_has_passed_since_watching_began():
    st: dict = {}
    empty = _rss()
    assert not _note("anthropic-news", st, empty, NOW).stale
    assert not _note("anthropic-news", st, empty, NOW + timedelta(days=29)).stale
    rep = _note("anthropic-news", st, empty, NOW + timedelta(days=31))
    assert rep.stale and "no dated post seen since" in rep.warning


def test_a_long_warning_keeps_the_staleness_note_whole():
    src = load_config().source("deepmind-blog")
    rep = _report(src)
    rep.warning = "x" * 400
    note_last_post(src, {"last_post": "2020-01-01T00:00:00Z"}, rep, [], NOW)
    assert len(rep.warning) <= 300 and rep.warning.endswith("no new post since 2020-01-01 (more than 21 days)")


def test_sources_judged_by_claude_are_always_fetched_in_full():
    seen = {}

    def fetcher(kind):
        def fetch(source, ctx):
            seen[source.id] = ctx.conditional
            return SourceResult(items=[], http_status=200)
        return fetch

    cfg = load_config()
    fetch_sources(cfg, HttpClient(), {}, NOW, ignore_schedule=True, fetcher=fetcher, budget_seconds=None, log=lambda s: None)
    for s in cfg.enabled_sources:
        if s.param("needs_claude"):
            assert seen[s.id] is False, s.id
    assert seen["lean-blog"] is True  # other feeds still send If-None-Match


def test_meta_json_reports_the_newest_post_and_staleness(tmp_path):
    _run(tmp_path, FixtureFetcher())
    meta = json.loads((tmp_path / "data" / "meta.json").read_text())
    sources = {s["id"]: s for s in meta["sources"]}
    assert all("last_post" in s and "stale" in s for s in sources.values())
    assert sources["mistral"]["last_post"] and not sources["mistral"]["stale"]
    # a year on, every source with a limit is stale; one without a limit is not
    _run(tmp_path, FixtureFetcher(), ignore_schedule=True, now=NOW + timedelta(days=365))
    sources = {s["id"]: s for s in json.loads((tmp_path / "data" / "meta.json").read_text())["sources"]}
    assert sources["mistral"]["stale"] and sources["deepmind-blog"]["stale"] and sources["anthropic-engineering"]["stale"]
    assert not sources["lean-blog"]["stale"]
    assert "no new post since" in sources["mistral"]["warning"]


def test_a_lab_post_judged_relevant_reaches_the_page_and_the_rest_is_dropped(tmp_path):
    """Claude is faked here: the measured verdicts are in D48. This checks the plumbing."""
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "anthropic-news"
    content = _rss(("Joint statement on weaknesses AI models found in cryptography", _rfc(NOW - timedelta(days=2))),
                   ("Introducing Claude for small businesses", _rfc(NOW - timedelta(days=1))))

    def crypto_only(lines):
        return "end_turn", [{"id": x["id"], "relevant": "cryptography" in x["title"], "type": "news",
                             "score": 5 if "cryptography" in x["title"] else 1, "summary": "S."} for x in lines]

    fake = FakeClaude(script=[crypto_only])
    meta = _run(tmp_path, FixtureFetcher({"anthropic-news": content}), cfg=cfg, use_claude=True, claude_client=fake)
    news = json.loads((tmp_path / "data" / "news.json").read_text())["items"]
    assert [i["title"] for i in news] == ["Joint statement on weaknesses AI models found in cryptography"]
    assert meta["claude"]["dropped"] == 1
    seen = json.loads((tmp_path / "data" / "seen.json").read_text())["ids"]
    assert len(seen) == 2  # the dropped post is not judged again


def test_lab_posts_wait_for_claude_and_are_not_stored_without_it(tmp_path):
    _run(tmp_path, FixtureFetcher())
    news = json.loads((tmp_path / "data" / "news.json").read_text())["items"]
    assert not [i for i in news if i["source_id"] in LABS]
    assert fixture_path("anthropic-news").exists()

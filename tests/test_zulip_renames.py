"""A renamed or moved Zulip topic is the same item (keyed by its first message's id)."""

from __future__ import annotations

import json
from datetime import timedelta

from news.dedup import SeenStore, link_id, make_id, zulip_message
from news.store import Archive, dump_json

from .conftest import NOW, FixtureFetcher, fixture_path
from .test_pipeline import _news, _run

SITE = "https://leanprover.zulipchat.com/#narrow"
TOPIC = "Lean v4.37.0 released"
LATER = NOW + timedelta(days=10)  # past the 7-day window of the same-title check


def _renamed(old: str, new: str) -> bytes:
    """The announcements fixture with one topic renamed."""
    data = json.loads(fixture_path("lean-zulip").read_bytes())
    for reply in data.values():
        for m in reply["messages"]:
            if m["subject"] == old:
                m["subject"] = new
    return json.dumps(data).encode()


def _as_before(tmp_path, store: bool) -> int:
    """Rewrite a first run's data as the code before message ids left it: every Zulip item
    under its link id, either stored (store=True) or only marked seen. Returns their number."""
    data = tmp_path / "data"
    archive = Archive(data)
    seen = SeenStore.load(data / "seen.json")
    zulip = [i for i in archive.all_items() if i["id"].startswith("zulip:")]
    for item in zulip:
        archive.remove(item["id"])
        seen.ids.pop(item["id"])
        if store:
            archive.put(dict(item, id=link_id(item["url"])))
        seen.add(link_id(item["url"]), NOW)
    for f in (data / "archive").glob("*.json"):
        f.unlink()
    for month, doc in archive.documents().items():
        (data / "archive" / f"{month}.json").write_text(dump_json(doc), encoding="utf-8")
    (data / "seen.json").write_text(dump_json(seen.to_json()), encoding="utf-8")
    return len(zulip)


def test_a_message_keeps_its_id_when_its_topic_is_renamed_or_moved():
    a = f"{SITE}/channel/113488-general/topic/PaperLib.3A.208000.20papers/near/647393949"
    b = f"{SITE}/channel/113488-general/topic/PaperLib.3A.2024000.20papers/near/647393949"
    c = f"{SITE}/channel/579630-Project.20announcements/topic/PaperLib/near/647393949"
    assert make_id(a) == make_id(b) == make_id(c) == "zulip:leanprover.zulipchat.com/647393949"
    assert make_id(f"{SITE}/channel/113488-general/topic/Other/near/647393950") != make_id(a)
    # a Zulip link that names no message, and other sites, keep the link id
    assert make_id(f"{SITE}/channel/113488-general") == link_id(f"{SITE}/channel/113488-general")
    assert zulip_message("https://example.org/#narrow/topic/x/near/1") is None


def test_message_ids_follow_the_host_suffix_not_the_rule_for_configured_sites():
    """make_id keys a message by its host's .zulipchat.com suffix and its near/<n>, whatever source
    delivered the link: a host the config would refuse as a Zulip site (several labels) still
    gets message ids, and a Zulip link on another host loses its fragment, so its messages share
    one u: id (pinned as it is today, D53 and docs/LEAN_BACKEND.md)."""
    fragment = "/#narrow/channel/7-general/topic/x/near/"
    assert make_id("https://a.b.zulipchat.com" + fragment + "41") == "zulip:a.b.zulipchat.com/41"
    assert make_id("https://a.b.zulipchat.com" + fragment + "42") == "zulip:a.b.zulipchat.com/42"
    other = [make_id("https://chat.example.org" + fragment + n) for n in ("41", "42")]
    assert other[0] == other[1] == link_id("https://chat.example.org/") and other[0].startswith("u:")


def test_a_renamed_topic_is_not_added_again(tmp_path):
    first = _run(tmp_path, FixtureFetcher())
    titles = {i["title"] for i in _news(tmp_path) if i["source_id"] == "lean-zulip"}
    assert TOPIC in titles and first["counts"]["new_kept"] > 0
    renamed = FixtureFetcher({"lean-zulip": _renamed(TOPIC, "Lean v4.37.0 released (with notes)")})
    second = _run(tmp_path, renamed, ignore_schedule=True, now=NOW + timedelta(minutes=5))
    assert second["counts"]["new_kept"] == 0
    assert {i["title"] for i in _news(tmp_path) if i["source_id"] == "lean-zulip"} == titles


def test_items_stored_under_the_old_ids_are_not_added_again_even_renamed(tmp_path):
    _run(tmp_path, FixtureFetcher())
    count = _as_before(tmp_path, store=True)
    assert count > 0
    renamed = FixtureFetcher({"lean-zulip": _renamed(TOPIC, "Lean v4.37.0 released (with notes)")})
    second = _run(tmp_path, renamed, ignore_schedule=True, now=LATER)
    assert second["counts"]["new_kept"] == 0
    stored = [i for i in Archive(tmp_path / "data").all_items() if i["source_id"].startswith("lean-zulip")]
    assert len(stored) == count and all(i["id"].startswith("u:") for i in stored)


def test_messages_only_marked_seen_under_the_old_ids_are_not_added(tmp_path):
    """Such as a Zulip copy of a story another source had kept: marked seen, never stored."""
    _run(tmp_path, FixtureFetcher())
    assert _as_before(tmp_path, store=False) > 0
    second = _run(tmp_path, FixtureFetcher(), ignore_schedule=True, now=LATER)
    assert second["counts"]["new_kept"] == 0
    assert not [i for i in Archive(tmp_path / "data").all_items() if i["source_id"].startswith("lean-zulip")]


def test_only_recent_stored_items_with_a_changed_id_are_marked_seen():
    url = f"{SITE}/channel/113486-announce/topic/A/near/7"
    recent = {"id": link_id(url), "url": url, "fetched": "2026-11-20T00:00:00Z"}
    old = {"id": link_id(url + "8"), "url": url + "8", "fetched": "2026-07-01T00:00:00Z"}
    other = {"id": make_id("https://example.org/a"), "url": "https://example.org/a", "fetched": "2026-11-20T00:00:00Z"}
    seen = SeenStore()
    assert seen.add_current_ids([recent, old, other], NOW) == 1
    assert set(seen.ids) == {"zulip:leanprover.zulipchat.com/7"}
    assert seen.add_current_ids([recent], NOW) == 0  # already seen


def test_has_item_looks_up_the_old_link_id_and_records_the_new_one():
    url = f"{SITE}/channel/113486-announce/topic/A/near/7"
    item = {"id": make_id(url), "url": url}
    seen = SeenStore()
    assert not seen.has_item(item, NOW)
    seen.add(link_id(url), NOW)
    assert seen.has_item(item, NOW) and item["id"] in seen.ids

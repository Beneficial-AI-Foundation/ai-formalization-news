"""Stored rows and incoming items (phase 0a-1 of #18): a broken entry or text costs only its
own row, a damaged stored row stops the run before anything is fetched or written, a release
never replaces a stored row, and held-back copies survive a run without Claude."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
from datetime import timedelta
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from news.claude import WINDOW, accept_matches
from news.config import load_config
from news.dedup import SeenStore, link_id, make_id, normalize_url
from news.fetch import prepare_items
from news.net import FetchError
from news import build as build_module
from news import store
from news.run import run
from news.sources import FetchContext, SourceResult, arxiv, arxiv_rss, feed, hf_papers
from news.store import Archive, SchemaError, Validator, dump_json, write_if_changed
from news.util import iso, make_item, unwritable_text

from .conftest import NOW, FakeClaude, FixtureFetcher
from .test_pipeline import _news, _run
from .test_rank import _all_files
from .test_review_fixes import DUP_FEED, _atom

# A full-width colon in the host: Python's URL parser refuses it (it becomes ":" under NFKC).
BAD_HOST = "：443"


def _http(body: bytes):
    return SimpleNamespace(get=lambda url, **kw: SimpleNamespace(status=200, content=body, not_modified=False))


def _ctx(body: bytes) -> FetchContext:
    return FetchContext(http=_http(body), now=NOW, keywords=[])


# ---------- feedparser reads the body, never a file it names ----------

def test_feed_body_naming_a_file_is_not_read_from_it(tmp_path):
    real = tmp_path / "feed.xml"
    real.write_bytes(b'<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>'
                     b"<item><title>x</title><link>https://example.org/x</link></item></channel></rss>")
    with pytest.raises(FetchError):
        feed.parse_feed(str(real).encode())


# ---------- a bad link in one entry skips that entry only ----------

SOCIAL = f"""<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>T</title>
<item><link>https://mathstodon.xyz{BAD_HOST}/@a/1</link><description>Proving things in Lean</description><pubDate>Sun, 22 Nov 2026 10:00:00 +0000</pubDate></item>
<item><link>https://mathstodon.xyz/@b/2</link><description>More proofs in Lean</description><pubDate>Sun, 22 Nov 2026 09:00:00 +0000</pubDate></item>
</channel></rss>""".encode()

ARXIV_API = f"""<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>q</title>
<entry><id>http://arxiv.org{BAD_HOST}/abs/2611.00001v1</id><title>Paper one</title><published>2026-11-21T00:00:00Z</published><summary>s</summary></entry>
<entry><id>http://arxiv.org/abs/2611.00002v1</id><title>Paper two</title><published>2026-11-21T00:00:00Z</published><summary>s</summary></entry>
</feed>""".encode()

ARXIV_RSS = f"""<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>cs.LO updates</title>
<item><title>Paper one</title><link>https://arxiv.org{BAD_HOST}/abs/2611.00001</link><description>arXiv:2611.00001v1 Announce Type: new Abstract: x</description><dc:creator>A</dc:creator><arxiv:announce_type>new</arxiv:announce_type></item>
<item><title>Paper two</title><link>https://arxiv.org/abs/2611.00002</link><description>arXiv:2611.00002v1 Announce Type: new Abstract: y</description><dc:creator>B</dc:creator><arxiv:announce_type>new</arxiv:announce_type></item>
</channel></rss>""".encode()


@pytest.mark.parametrize("module,source_id,body,kept", [
    (feed, "mathstodon-leanprover", SOCIAL, "https://mathstodon.xyz/@b/2"),
    (arxiv, "arxiv-api", ARXIV_API, "https://arxiv.org/abs/2611.00002"),
    (arxiv_rss, "arxiv-rss", ARXIV_RSS, "https://arxiv.org/abs/2611.00002"),
])
def test_entry_with_unreadable_link_costs_only_itself(module, source_id, body, kept):
    src = load_config().source(source_id)
    problems: list[str] = []
    assert [i["url"] for i in module.parse(src, body, NOW, problems)] == [kept]
    assert len(problems) == 1 and "bad link" in problems[0] and json.dumps(BAD_HOST)[1:-1] in problems[0]
    assert [i["url"] for i in module.parse(src, body, NOW)] == [kept]  # without a problems list too
    res = module.fetch(src, _ctx(body))
    assert [i["url"] for i in res.items] == [kept]
    assert res.warnings == [f"1 unreadable entry skipped, first: {problems[0]}"]


def _with_bad_id(page: bytes, n: int) -> bytes:
    good = f"http://arxiv.org/abs/2611.{n:05d}v1".encode()
    assert good in page
    return page.replace(good, f"http://arxiv.org{BAD_HOST}/abs/2611.{n:05d}v1".encode())


def test_skipped_arxiv_entry_still_counts_toward_a_full_page(monkeypatch):
    """A full page is 100 entries, not 100 papers kept: a skipped entry must not stop the second
    page, nor hide that both pages were full."""
    pages = [_with_bad_id(_atom(100, 0), 7), _with_bad_id(_atom(100, 100), 150)]
    calls = []

    def get(url, params=None, **kw):
        calls.append(params["start"])
        return SimpleNamespace(status=200, content=pages.pop(0))

    monkeypatch.setattr(arxiv.time, "sleep", lambda s: None)
    ctx = FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[])
    res = arxiv.fetch(load_config().source("arxiv-api"), ctx)
    assert calls == [0, 100] and len(res.items) == 198
    # The fixed notice comes first, so the 300-character source warning never cuts it off.
    assert res.warnings[0] == "both pages full and recent; older papers may have been missed"
    assert res.warnings[1].startswith("2 unreadable entries skipped, first: bad link")


def test_skipped_old_arxiv_entry_counts_toward_the_page_date(monkeypatch):
    """99 recent papers and one old entry with a bad link: the page is not recent throughout, so
    no second page is asked for."""
    page = _with_bad_id(_atom(100, 0), 99).replace(
        b"<published>2026-11-21T00:00:00Z</published><summary>s</summary><author><name>A</name></author></entry></feed>",
        b"<published>2025-01-01T00:00:00Z</published><summary>s</summary><author><name>A</name></author></entry></feed>")
    assert b"2025-01-01" in page
    calls = []

    def get(url, params=None, **kw):
        calls.append(params["start"])
        return SimpleNamespace(status=200, content=page)

    res = arxiv.fetch(load_config().source("arxiv-api"), FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[]))
    assert calls == [0] and len(res.items) == 99


# ---------- an incoming text that cannot be written as UTF-8 skips its row ----------

HF_REPLY = json.dumps([
    {"paper": {"id": "2611.00001", "title": "\ud800 Lean proofs", "summary": "Formal proofs in Lean.",
               "authors": [{"name": "A"}]}, "publishedAt": "2026-11-22T00:00:00.000Z"},
    {"paper": {"id": "2611.00002", "title": "Lean proofs at scale", "summary": "Formal proofs in Lean.",
               "authors": [{"name": "B"}]}, "publishedAt": "2026-11-22T00:00:00.000Z"},
]).encode()  # json.dumps escapes the lone surrogate as \ud800, as a server would send it


def test_incoming_text_that_cannot_be_written_skips_its_row():
    items = hf_papers.parse(load_config().source("hf-daily-papers"), HF_REPLY, NOW)
    good, problems = prepare_items(items, Validator())
    assert [i["url"] for i in good] == ["https://arxiv.org/abs/2611.00002"]
    assert problems == ['"https://arxiv.org/abs/2611.00001": title cannot be written as UTF-8']
    # Any text, lists included.
    item = dict(good[0], authors=["B", "\udfff"])
    assert prepare_items([item], Validator())[1] == ['"https://arxiv.org/abs/2611.00002": authors/1 cannot be written as UTF-8']


def test_run_keeps_the_good_row_of_a_reply_with_an_unwritable_text(tmp_path):
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "hf-daily-papers"
    meta = _run(tmp_path, FixtureFetcher({"hf-daily-papers": HF_REPLY}), cfg=cfg)
    hf = next(s for s in meta["sources"] if s["id"] == "hf-daily-papers")
    assert hf["status"] == "ok" and hf["fetched"] == 1 and "cannot be written as UTF-8" in hf["warning"]
    assert [i["url"] for i in _news(tmp_path)] == ["https://arxiv.org/abs/2611.00002"]


def test_unwritable_text_paths():
    assert unwritable_text({"a": ["x", {"b": "ok"}], "c": "fine"}) is None
    assert unwritable_text("\ud800") == "text"
    assert unwritable_text({"engagement": {"\ud800": 1}}) == 'engagement/"\\ud800" (a key)'
    assert unwritable_text({"also_from": ["x", "y\udc80"]}) == "also_from/1"


# ---------- a damaged stored row stops the run before any request or write ----------

def _row(url: str, title: str, *, item_id: str | None = None, **fields) -> dict:
    item = make_item(source_id="xena", source_name="Xena (Kevin Buzzard)", type_="blog", title=title, url=url,
                     published=NOW - timedelta(hours=3), fetched=NOW - timedelta(hours=2))
    item["id"] = item_id or make_id(url)
    item.update(fields)
    return item


def _store(tmp_path, items: list[dict], seen: SeenStore | None = None, *, ascii_only: bool = False):
    """Write `items` as archive months (and `seen`) the way a run writes them. With `ascii_only`,
    a lone surrogate is written as the escape \\ud800, as a hand edit or another writer might."""
    data = tmp_path / "data"
    archive = Archive(data)
    for i in items:
        archive.put(i)
    for month, doc in archive.documents().items():
        text = json.dumps(doc, indent=1) + "\n" if ascii_only else dump_json(doc)
        write_if_changed(data / "archive" / f"{month}.json", text)
    if seen is not None:
        write_if_changed(data / "seen.json", dump_json(seen.to_json()))
    return data


@pytest.mark.parametrize("url", ["https:///no-host", f"https://example.org{BAD_HOST}/post", "https://[::1/post"])
def test_stored_link_that_does_not_normalise_stops_the_run_before_fetching(tmp_path, url):
    good = _row("https://example.org/good", "A good post")
    _store(tmp_path, [good, _row(url, "A bad link", item_id="u:0000000000000bad")])
    before = _all_files(tmp_path)
    fetcher = FixtureFetcher()
    with pytest.raises(SchemaError, match=r'item "u:0000000000000bad" \(number \d\): link .* does not normalise'):
        _run(tmp_path, fetcher)
    assert fetcher.calls == {} and _all_files(tmp_path) == before


def test_stored_text_that_cannot_be_written_stops_the_run_before_fetching(tmp_path):
    bad = _row("https://example.org/bad", "\ud800 a lone surrogate")
    data = _store(tmp_path, [_row("https://example.org/good", "A good post"), bad], ascii_only=True)
    assert "\\ud800" in (data / "archive" / "2026-11.json").read_text()
    before = _all_files(tmp_path)
    fetcher = FixtureFetcher()
    with pytest.raises(SchemaError, match=f'item "{bad["id"]}" \\(number \\d\\): title cannot be written as UTF-8'):
        _run(tmp_path, fetcher)
    assert fetcher.calls == {} and _all_files(tmp_path) == before


# ---------- every output is encoded before the first file is replaced ----------

NEW_POST = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>A new post on Lean proofs</title><link>https://xenaproject.wordpress.com/new</link><pubDate>Mon, 23 Nov 2026 02:00:00 +0000</pubDate></item>
</channel></rss>"""


class _BrokenSource(FixtureFetcher):
    """afp fails with an error whose text holds a lone surrogate."""

    def __init__(self, error=RuntimeError):
        super().__init__()
        self.error = error

    def __call__(self, kind):
        inner = super().__call__(kind)

        def fetch(source, ctx):
            if source.id == "afp":
                raise self.error("broken \ud800")
            return inner(source, ctx)

        return fetch


def test_output_that_cannot_be_written_leaves_every_file_as_it_was(tmp_path, monkeypatch):
    _run(tmp_path, FixtureFetcher())
    before = _all_files(tmp_path)
    # The second run has a new item, so the archive, news.json and the rest would change, and a
    # feed.xml that cannot be written (it comes after them in the order of writing).
    monkeypatch.setattr(build_module, "build_atom", lambda items, site: "<feed>\ud800</feed>")
    with pytest.raises(ValueError) as failed:
        _run(tmp_path, FixtureFetcher({"xena": NEW_POST}), now=NOW + timedelta(hours=7), ignore_schedule=True)
    assert _all_files(tmp_path) == before
    assert "feed.xml cannot be written as UTF-8" in str(failed.value) and "no file was written" in str(failed.value)


@pytest.mark.parametrize("error,shown", [(RuntimeError, "unexpected error while reading the reply"),
                                         (FetchError, "broken \\ud800")])
def test_source_error_quoting_a_lone_surrogate_does_not_stop_the_others(tmp_path, capsys, monkeypatch, error, shown):
    """With the real logger: printed raw, the error would fail in the handler and stop the loop.
    Standard output is strict, as on the runner; standard error escapes, as Python's always does
    (the traceback goes there)."""
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="backslashreplace"))
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id in ("afp", "xena")  # afp comes first in the config
    meta = run(cfg, data_dir=tmp_path / "data", fetcher=_BrokenSource(error), now=NOW, use_claude=False,
               synonyms=[], log=print)
    afp, xena = (next(s for s in meta["sources"] if s["id"] == i) for i in ("afp", "xena"))
    assert afp["status"] == "error" and afp["error"] == shown
    assert xena["status"] == "ok" and xena["kept"] > 0
    assert f"[error] afp: {shown}" in capsys.readouterr().out


# ---------- files are compared as bytes ----------

def test_file_differing_only_in_line_endings_is_rewritten(tmp_path):
    path = tmp_path / "news.json"
    text = dump_json({"version": 1, "items": []})
    path.write_bytes(text.replace("\n", "\r\n").encode())
    assert write_if_changed(path, text) is True and path.read_bytes() == text.encode()
    assert write_if_changed(path, text) is False
    path.write_bytes(b"\xff\xfe not UTF-8")  # read as text, this would fail the run
    assert write_if_changed(path, text.encode()) is True and path.read_bytes() == text.encode()


# ---------- a file is replaced in one step, through a new file of its own (D62) ----------

@pytest.mark.parametrize("linked", [True, False])
def test_a_write_goes_through_nothing_already_in_the_folder(tmp_path, monkeypatch, linked):
    """A link or a file at the name the writer used before D62 is left alone, and one at the name it
    picks now stops the write: they, what a link leads to, and the file itself stay as they were."""
    kept, data = tmp_path / "kept", tmp_path / "data"
    kept.write_text("sentinel")
    data.mkdir()

    def plant(name):
        path = data / name
        path.symlink_to(kept) if linked else path.write_text("sentinel")
        return path

    old = plant("news.json.tmp")
    assert write_if_changed(data / "news.json", "one") is True
    assert (data / "news.json").read_text() == "one" and not (data / "news.json").is_symlink()
    monkeypatch.setattr(store.secrets, "token_hex", lambda n: "0" * 2 * n)
    new = plant(".news.json.0000000000000000.tmp")
    with pytest.raises(FileExistsError):
        write_if_changed(data / "news.json", "two")
    assert (data / "news.json").read_text() == "one" and kept.read_text() == "sentinel"
    assert all(p.is_symlink() == linked and p.read_text() == "sentinel" for p in (old, new))


def test_a_link_in_a_files_place_is_replaced(tmp_path):
    """Also one that leads to what the file should hold: a recorded run refuses a linked file."""
    (tmp_path / "kept").write_text("one")
    for text in ("one", "two"):
        path = tmp_path / f"{text}.json"
        path.symlink_to(tmp_path / "kept")
        assert write_if_changed(path, text) is True and not path.is_symlink() and path.read_text() == text
    assert (tmp_path / "kept").read_text() == "one"


@pytest.mark.parametrize("kind", ["a link", "a broken link", "a file"])
def test_a_run_refuses_an_archive_that_is_no_folder_of_its_own(tmp_path, kind):
    """Before anything is fetched or written: the months would go where a link leads."""
    data, outside = tmp_path / "data", tmp_path / "outside"
    data.mkdir()
    if kind == "a link":
        outside.mkdir()
    if kind == "a file":
        (data / "archive").write_text("")
    else:
        (data / "archive").symlink_to(outside)
    fetcher = FixtureFetcher()
    with pytest.raises(SchemaError, match="^archive: a link or not a folder$"):
        _run(tmp_path, fetcher)
    assert fetcher.calls == {} and [p.name for p in data.iterdir()] == ["archive"]
    assert kind != "a link" or list(outside.iterdir()) == []


@pytest.mark.parametrize("umask,mode", [(0o022, 0o644), (0o077, 0o600)])
def test_a_written_file_has_the_mode_of_any_new_file(tmp_path, umask, mode):
    """The site's upload must be able to read it."""
    before = os.umask(umask)
    try:
        assert write_if_changed(tmp_path / "news.json", "one") is True
    finally:
        os.umask(before)
    assert stat.S_IMODE((tmp_path / "news.json").stat().st_mode) == mode


@pytest.mark.parametrize("fails", ["the write", "the rename", "the rename and the clean-up"])
def test_a_write_that_fails_leaves_the_old_file(tmp_path, monkeypatch, fails):
    """And nothing beside it, unless the new file cannot be removed; the error raised is the first."""
    path = tmp_path / "news.json"
    assert write_if_changed(path, "one") is True

    class Full(io.FileIO):
        def write(self, data):
            super().write(data[:1])
            raise OSError("first")

    def refuse(message):
        def call(*args, **kwargs):
            raise OSError(message)
        return call

    with monkeypatch.context() as m:
        if fails == "the write":
            m.setattr(store, "open", lambda p, mode: Full(p, mode.replace("b", "")), raising=False)
        else:
            m.setattr(type(path), "replace", refuse("first"))
        if fails == "the rename and the clean-up":
            m.setattr(type(path), "unlink", refuse("second"))
        with pytest.raises(OSError, match="first"):
            write_if_changed(path, "two")
    left = sorted(p.name for p in tmp_path.iterdir())
    assert path.read_text() == "one" and len(left) == (2 if fails == "the rename and the clean-up" else 1)


# ---------- releases never replace a stored row ----------

DUP_TITLE = "A new approach to checking proofs"


def _untrusted_xena_only():
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "xena"
    cfg.source("xena").params["trusted"] = False  # Claude's "no" hides the item
    return cfg


def _reject(item_id):
    def script(lines):
        assert [line["id"] for line in lines] == [item_id]
        return "end_turn", [{"id": item_id, "relevant": False, "type": "blog", "score": 1, "summary": "no"}]

    return script


def test_release_skips_a_copy_whose_id_is_already_stored(tmp_path):
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    stored = _row("https://one.example.org/kept", "Kept and judged", relevant=True, score=4, summary="kept",
                  same_as=None)
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    # Two held-back copies of the waiting item: the first has the stored row's id.
    copy_stored = _row("https://one.example.org/kept", DUP_TITLE)
    copy_new = _row("https://three.example.org/b", DUP_TITLE)
    seen = SeenStore(alts={waiting["id"]: [copy_stored, copy_new]})
    _store(tmp_path, [stored, waiting], seen)
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True,
                claude_client=FakeClaude([_reject(waiting["id"])]))
    archive = Archive(tmp_path / "data", Validator())
    assert archive.get(stored["id"]) == stored  # untouched: same verdict, same fetch time
    released = archive.get(copy_new["id"])
    assert released is not None and released["relevant"] is None and released["fetched"] == iso(NOW)
    assert archive.get(waiting["id"])["hidden"] is True
    assert meta["claude"]["released"] == 1
    assert SeenStore.load(tmp_path / "data" / "seen.json").alts == {}


def test_release_keeps_the_copies_after_the_released_one_held(tmp_path):
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    stored = _row("https://one.example.org/kept", "Kept and judged", relevant=True, score=4, summary="kept",
                  same_as=None)
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    copies = [_row("https://one.example.org/kept", DUP_TITLE), _row("https://three.example.org/b", DUP_TITLE),
              _row("https://four.example.org/c", DUP_TITLE)]
    _store(tmp_path, [stored, waiting], SeenStore(alts={waiting["id"]: copies}))
    _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(waiting["id"])]))
    assert SeenStore.load(tmp_path / "data" / "seen.json").alts == {copies[1]["id"]: [copies[2]]}
    # The released copy is rejected in turn: the copy held behind it is released.
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(copies[1]["id"])]),
                now=NOW + timedelta(minutes=1))
    assert meta["claude"]["released"] == 1
    assert Archive(tmp_path / "data", Validator()).get(copies[2]["id"])["relevant"] is None


def test_release_passes_over_a_copy_the_next_run_could_not_load(tmp_path):
    """Copies held by older code can break today's archive checks: a link with no host (older
    normalisers kept it), a count written as a decimal."""
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    no_host = _row("https:///no-host", DUP_TITLE, item_id="u:00000000000000aa")
    decimal = _row("https://four.example.org/c", DUP_TITLE, engagement={"hn_points": 1.0})
    valid = _row("https://three.example.org/b", DUP_TITLE)
    _store(tmp_path, [waiting], SeenStore(alts={waiting["id"]: [no_host, decimal, valid]}))
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(waiting["id"])]))
    assert meta["claude"]["released"] == 1
    archive = Archive(tmp_path / "data", Validator())  # the next run's check: it must load
    assert archive.get(valid["id"]) is not None
    assert archive.get(no_host["id"]) is None and archive.get(decimal["id"]) is None


def test_release_passes_over_a_copy_stored_under_an_earlier_id(tmp_path):
    """A Zulip message stored under its old link id is the same item as a copy under its message id."""
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    url = "https://leanprover.zulipchat.com/#narrow/channel/113486-announce/topic/x/near/600001"
    legacy = _row(url, "Kept and judged", item_id=link_id(url), relevant=True, score=4, summary="kept", same_as=None)
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    copy = _row(url, DUP_TITLE)
    assert copy["id"] == "zulip:leanprover.zulipchat.com/600001" != legacy["id"]
    _store(tmp_path, [legacy, waiting], SeenStore(alts={waiting["id"]: [copy]}))
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(waiting["id"])]))
    assert meta["claude"]["released"] == 0
    assert [i["id"] for i in _news(tmp_path) if i["url"] == url] == [legacy["id"]]


def test_release_with_every_copy_already_stored_releases_nothing(tmp_path):
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    stored = _row("https://one.example.org/kept", "Kept and judged", relevant=True, score=4, summary="kept",
                  same_as=None)
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    seen = SeenStore(alts={waiting["id"]: [_row("https://one.example.org/kept", DUP_TITLE)]})
    _store(tmp_path, [stored, waiting], seen)
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True,
                claude_client=FakeClaude([_reject(waiting["id"])]))
    assert Archive(tmp_path / "data", Validator()).get(stored["id"]) == stored
    assert meta["claude"]["released"] == 0


# ---------- held-back copies survive a run without Claude ----------

def test_held_copy_survives_a_run_without_claude_and_is_released_later(tmp_path):
    cfg = _untrusted_xena_only()
    fetcher = FixtureFetcher({"xena": DUP_FEED})
    down = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    # 1. Claude is down: the first copy waits, the second is held back behind it.
    _run(tmp_path, fetcher, cfg=cfg, use_claude=True, claude_client=FakeClaude(error=down))
    first = make_id(normalize_url("https://one.example.org/a"))
    held = SeenStore.load(tmp_path / "data" / "seen.json").alts
    assert list(held) == [first] and [c["url"] for c in held[first]] == ["https://two.example.org/b"]
    # 2. A run without Claude keeps the held copy.
    _run(tmp_path, fetcher, cfg=cfg, use_claude=False, now=NOW + timedelta(minutes=1))
    assert SeenStore.load(tmp_path / "data" / "seen.json").alts == held
    # 3. Claude rejects the first copy: the held copy is released and waits for its own verdict.
    meta = _run(tmp_path, fetcher, cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(first)]),
                now=NOW + timedelta(minutes=2))
    assert meta["claude"]["released"] == 1
    assert [(i["url"], i["relevant"]) for i in _news(tmp_path)] == [("https://two.example.org/b", None)]


# ---------- the same-story answer check on its own ----------

def _dated(item_id: str, days: float) -> dict:
    return {"id": item_id, "published": iso(NOW - timedelta(days=days))}


def test_accept_matches():
    sent = {i["id"]: i for i in [_dated("a", 0), _dated("b", 1), _dated("c", 0), _dated("d", 0), _dated("e", 0),
                                 _dated("f", 0), _dated("far", WINDOW.days + 1)]}
    check = [sent[k] for k in ("a", "b", "c", "d", "e", "f")]
    answers = [("a", "b"), ("a", "c"), ("zz", "a"), ("b", "b"), ("c", "far"), ("d", " "), ("e", "nope")]
    matches, errors = accept_matches(answers, check, sent)
    assert matches == {"a": "b", "d": None}
    assert errors == [
        'ignored a same-story answer for "a": not asked, or repeated',
        'ignored a same-story answer for "zz": not asked, or repeated',
        f'ignored a same-story answer for "b": "b" is the item itself, not sent, or more than {WINDOW.days} days apart',
        f'ignored a same-story answer for "c": "far" is the item itself, not sent, or more than {WINDOW.days} days apart',
        f'ignored a same-story answer for "e": "nope" is the item itself, not sent, or more than {WINDOW.days} days apart',
        "no same-story answer for 1 item(s): f",
    ]
    assert accept_matches([], [], sent) == ({}, [])
    # The first answer for an id decides, even when it is unusable: a later one is a repeat.
    matches, errors = accept_matches([("a", "a"), ("a", "b")], [sent["a"]], sent)
    assert matches == {} and errors == [
        f'ignored a same-story answer for "a": "a" is the item itself, not sent, or more than {WINDOW.days} days apart',
        'ignored a same-story answer for "a": not asked, or repeated',
    ]


# ---------- a skipped row's warning never stops the run ----------

class _Rows(FixtureFetcher):
    """xena returns these rows (and warnings) as they are; the other sources their fixtures."""

    def __init__(self, rows, warnings=()):
        super().__init__()
        self.rows, self.warnings = rows, list(warnings)

    def __call__(self, kind):
        inner = super().__call__(kind)
        return lambda source, ctx: (SourceResult(items=self.rows, http_status=200, warnings=self.warnings)
                                    if source.id == "xena" else inner(source, ctx))


def test_warning_quoting_a_lone_surrogate_is_escaped(tmp_path):
    """Problem lines escape what they quote; a source's own warning may quote its reply raw."""
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "xena"
    bad = make_item(source_id="xena", source_name="Xena", type_="blog", title="Bad link on Lean",
                    url=f"https://exa\ud800mple.org{BAD_HOST}/x", published=NOW - timedelta(hours=1), fetched=NOW)
    good = make_item(source_id="xena", source_name="Xena", type_="blog", title="Good link on Lean",
                     url="https://example.org/good", published=NOW - timedelta(hours=1), fetched=NOW)
    meta = _run(tmp_path, _Rows([bad, good], warnings=["the reply named a channel \ud800"]), cfg=cfg)
    xena = next(s for s in meta["sources"] if s["id"] == "xena")
    assert xena["fetched"] == 1 and "\\ud800" in xena["warning"] and "\ud800" not in xena["warning"]
    assert xena["warning"].startswith("the reply named a channel \\ud800; 1 malformed item(s) skipped")
    assert [i["url"] for i in _news(tmp_path)] == ["https://example.org/good"]
    assert json.loads((tmp_path / "data" / "meta.json").read_text())["sources"][0]["warning"] == xena["warning"]


# ---------- a link or text is checked as delivered ----------

def test_link_that_is_not_text_costs_only_its_row(tmp_path):
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "xena"
    bad = make_item(source_id="xena", source_name="Xena", type_="blog", title="Odd row on Lean",
                    url="https://example.org/odd", published=NOW - timedelta(hours=1), fetched=NOW)
    bad["url"] = 17  # as a JSON reply might deliver it
    good = make_item(source_id="xena", source_name="Xena", type_="blog", title="Good row on Lean",
                     url="https://example.org/good", published=NOW - timedelta(hours=1), fetched=NOW)
    meta = _run(tmp_path, _Rows([bad, good]), cfg=cfg)
    xena = next(s for s in meta["sources"] if s["id"] == "xena")
    assert xena["status"] == "ok" and xena["fetched"] == 1 and 'bad link "17": not text' in xena["warning"]


def test_row_is_checked_before_its_link_is_normalised():
    """Normalising drops the fragment, and the lone surrogate in it with it: the row as delivered
    holds one, so it is skipped."""
    def row(url, title):
        return make_item(source_id="xena", source_name="Xena", type_="blog", title=title, url=url,
                         published=NOW, fetched=NOW)

    good, problems = prepare_items([row("https://example.org/tag#\ud800", "First copy"),
                                    row("https://example.org/tag", "Second copy")], Validator())
    assert [i["title"] for i in good] == ["Second copy"]
    assert problems == ['"https://example.org/tag#\\ud800": url cannot be written as UTF-8']


def test_arxiv_warning_names_the_link_that_failed():
    body = f"""<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>q</title>
<entry><id>urn:example:record</id><link href="http://arxiv.org{BAD_HOST}/abs/2611.00001v1"/><title>One</title><published>2026-11-21T00:00:00Z</published></entry>
</feed>""".encode()
    problems: list[str] = []
    assert arxiv.parse(load_config().source("arxiv-api"), body, NOW, problems) == []
    assert problems[0].startswith(f"bad link {json.dumps('http://arxiv.org' + BAD_HOST + '/abs/2611.00001v1')}")


# ---------- a Zulip topic whose name cannot be written ----------

@pytest.mark.parametrize("topic,channel_name", [("\ud800 topic", "general"), ("Odd channel topic", "gen\ud800")])
def test_zulip_topic_with_an_unwritable_name_costs_only_itself(monkeypatch, topic, channel_name):
    from news.sources import zulip

    from .test_parsers import _FakeZulip

    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "k")
    ts = int(NOW.timestamp())

    def m(i, subject, recipient="general"):
        return {"id": i, "subject": subject, "timestamp": ts - 3600 + i, "sender_id": i % 6,
                "sender_full_name": f"P{i % 6}", "stream_id": 1, "display_recipient": recipient, "content": f"m{i}"}

    fresh = [m(10 + k, "Fresh topic") for k in range(12)]
    odd = [m(40 + k, topic, channel_name) for k in range(12)]
    http = _FakeZulip({"general": fresh + odd}, firsts={"Fresh topic": fresh[0], topic: odd[0]})
    result = zulip.fetch(load_config().source("lean-zulip-discussions"), FetchContext(http=http, now=NOW, keywords=[]))
    assert [i["title"] for i in result.items] == ["Fresh topic"]
    assert result.warnings == [f"1 unreadable entry skipped, first: topic {json.dumps(topic)} in #general: "
                               "a name cannot be written as UTF-8"]
    looked_up = [r["topic"] for r in http.requests if "topic" in r]
    assert looked_up == (["Fresh topic"] if "\ud800" in topic else ["Fresh topic", topic])


def test_run_without_claude_or_held_copies_skips_the_waiting_list(tmp_path):
    """With no held-back copies, the waiting list is not worked out (as before), so a run
    without Claude does not depend on `retry_days` (the config check bounds it in 0a-2)."""
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = False
    cfg.claude.retry_days = 10 ** 9  # date arithmetic with it overflows
    _store(tmp_path, [_row("https://example.org/good", "A good post")])
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg)
    assert meta["counts"]["archive_total"] == 1



# ---------- round-2 review: rows the archive's check would refuse never reach it ----------

def _xena_only():
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id == "xena"
    return cfg


def _post(title, url, **fields):
    item = make_item(source_id="xena", source_name="Xena", type_="blog", title=title, url=url,
                     published=NOW - timedelta(hours=1), fetched=NOW)
    item.update(fields)
    return item


def test_incoming_count_written_as_a_decimal_is_skipped(tmp_path):
    """The schema takes 1.0 as a whole number; the archive's reader refuses its spelling, so the
    row would be stored and the next run could not load the month."""
    rows = [_post("Decimal count on Lean", "https://example.org/decimal", engagement={"hn_points": 1.0}),
            _post("Good row on Lean", "https://example.org/good")]
    meta = _run(tmp_path, _Rows(rows), cfg=_xena_only())
    xena = next(s for s in meta["sources"] if s["id"] == "xena")
    assert xena["fetched"] == 1 and "hn_points" in xena["warning"]
    assert [i["url"] for i in Archive(tmp_path / "data", Validator()).all_items()] == ["https://example.org/good"]


@pytest.mark.parametrize("published", [17, "2026-11-23T02:00:00Z\ud800"])
def test_malformed_date_costs_only_its_row(tmp_path, published):
    rows = [_post("Odd date on Lean", "https://example.org/odd", published=published),
            _post("Good row on Lean", "https://example.org/good")]
    meta = _run(tmp_path, _Rows(rows), cfg=_xena_only())
    xena = next(s for s in meta["sources"] if s["id"] == "xena")
    assert xena["status"] == "ok" and xena["fetched"] == 1 and xena["last_post"] == rows[1]["published"]
    assert [i["url"] for i in _news(tmp_path)] == ["https://example.org/good"]


def test_held_copy_with_a_field_only_pages_carry_is_passed_over(tmp_path):
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    grouped = _row("https://four.example.org/c", DUP_TITLE, group="u:0000000000000001")
    valid = _row("https://three.example.org/b", DUP_TITLE)
    _store(tmp_path, [waiting], SeenStore(alts={waiting["id"]: [grouped, valid]}))
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(waiting["id"])]))
    assert meta["claude"]["released"] == 1
    archive = Archive(tmp_path / "data", Validator())
    assert archive.get(valid["id"]) is not None and archive.get(grouped["id"]) is None


def _seen_with_damaged_copies(tmp_path, waiting, valid):
    """seen.json as written by hand or older code: a copy with an escaped lone surrogate, a null."""
    damaged = dict(valid, id="u:00000000000000dd", url="https://five.example.org/d", title="\ud800 broken")
    seen = SeenStore(alts={waiting["id"]: [damaged, None, valid]}).to_json()
    (tmp_path / "data" / "seen.json").write_text(json.dumps(seen, indent=1) + "\n")


def test_damaged_held_copies_are_dropped_when_seen_is_loaded(tmp_path):
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    waiting = _row("https://two.example.org/a", DUP_TITLE)
    valid = _row("https://three.example.org/b", DUP_TITLE)
    _store(tmp_path, [waiting])
    _seen_with_damaged_copies(tmp_path, waiting, valid)
    _run(tmp_path, FixtureFetcher(), cfg=cfg)  # without Claude: seen.json is written again
    assert SeenStore.load(tmp_path / "data" / "seen.json").alts == {waiting["id"]: [valid]}
    _seen_with_damaged_copies(tmp_path, waiting, valid)
    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([_reject(waiting["id"])]),
                now=NOW + timedelta(minutes=1))
    assert meta["claude"]["released"] == 1
    assert Archive(tmp_path / "data", Validator()).get(valid["id"]) is not None


def test_two_releases_in_one_run_find_each_other(tmp_path):
    """A Zulip message held under its old link id in one queue and under its message id in
    another: rejected in the same reply, it is released once."""
    cfg = _untrusted_xena_only()
    for s in cfg.sources:
        s.enabled = False
    url = "https://leanprover.zulipchat.com/#narrow/channel/113486-announce/topic/x/near/600001"
    w1 = _row("https://two.example.org/a", DUP_TITLE)
    w2 = _row("https://six.example.org/e", "Another story")
    old = _row(url, DUP_TITLE, item_id=link_id(url))
    new = _row(url, "Another story")
    _store(tmp_path, [w1, w2], SeenStore(alts={w1["id"]: [old], w2["id"]: [new]}))

    def reject_both(lines):
        assert {line["id"] for line in lines} == {w1["id"], w2["id"]}
        # The queue holding the old id is answered first: the second release must find the first
        # by the message's current id (the other order is caught by the copy's own id).
        return "end_turn", [{"id": i, "relevant": False, "type": "blog", "score": 1, "summary": "no"}
                            for i in (w1["id"], w2["id"])]

    meta = _run(tmp_path, FixtureFetcher(), cfg=cfg, use_claude=True, claude_client=FakeClaude([reject_both]))
    assert meta["claude"]["released"] == 1
    assert len([i for i in _news(tmp_path) if i["url"] == url]) == 1



def test_newest_post_ignores_a_row_whose_link_is_not_text():
    """The stale check reads raw rows when called on its own (tests do); a non-text link counts as unreadable."""
    from news.fetch import SourceReport, note_last_post

    src = load_config().source("xena")
    rep = SourceReport(id="xena", name="Xena", type="blog")
    note_last_post(src, {}, rep, [{"url": 17, "published": iso(NOW - timedelta(days=1)), "fetched": iso(NOW)}], NOW)
    assert rep.last_post is None

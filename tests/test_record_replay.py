"""Recording and replay of a run (phase 0b of #18, D55).

Each test records a run whose sources answer through a scripted `requests` transport (or a server
on this machine) and whose Claude requests go to an httpx2 mock transport behind the real SDK (or,
through the SDK's own client, to a server on this machine), then copies the bundle to a clean
folder and replays it there. A replay runs with a clock, a sleep, a random source and a source
transport that all fail if touched, and with other credential values in the environment: it may
use only what the bundle holds."""

from __future__ import annotations

import base64
import contextlib
import gzip
import http.cookiejar
import itertools
import json
import os
import re
import shutil
import socket
import stat
import threading
import time
import types
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import anthropic
import httpx2
import pytest
import requests
import urllib3

from news import claude, net, record, util
from news import fetch as fetch_module
from news import run as run_module
from news.config import CONFIG_PATH, ROOT, load_config
from news.sources import feed

from .conftest import FIXTURES, NOW, FakeClock, FakeRaw
from .test_review_fixes import _atom

# Each checkpoint with its attributes (docs/LEAN_BACKEND.md, "Recordings").
CHECKPOINTS = {"run.start": [], "fetch.source": ["source"], "http.wait": ["url", "wait"], "http.attempt": ["url"],
               "arxiv.second_page": ["source"], "hackernews.keyword": ["phrase", "source"], "judge.chunk": ["items"],
               "claude.attempt": ["step"], "claude.wait": ["step", "wait"], "claude.fallback": ["step"],
               "match.check": []}
PLANTED = {
    "ANTHROPIC_API_KEY": "sk-ant-planted-anthropic-key-0123456789",
    "OPENROUTER_API_KEY": "sk-or-planted-openrouter-key-0123456789",
    "ZULIP_EMAIL": "planted-bot@leanprover.zulipchat.com",
    "ZULIP_API_KEY": "planted-zulip-key-0123456789",
    "GITHUB_TOKEN": "ghp_planted_github_token_0123456789",
}
COOKIE = "planted-cookie-value-0123456789"
_counter = itertools.count()
REAL_SLEEP = time.sleep
REAL_GIT = record._git


@pytest.fixture(autouse=True)
def quick_git(monkeypatch):
    """bundle.json's revisions come from git; subprocess's timeout polls with time.sleep, which
    conftest forbids, when git exits slowly. The real call has its own test."""
    monkeypatch.setattr(record, "_git", lambda folder, *args: None)


def test_revisions_come_from_git(tmp_path, monkeypatch):
    """The real call, on a repository with a known commit (C2-F-21)."""
    from .test_data_branch import git
    monkeypatch.setattr(time, "sleep", REAL_SLEEP)
    repo = tmp_path / "repo"
    git(tmp_path, "init", "--quiet", "-b", "main", str(repo))
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "--quiet", "-m", "one")
    assert REAL_GIT(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
    assert re.fullmatch(r"[0-9a-f]{40}", REAL_GIT(repo, "rev-parse", "HEAD"))
    assert REAL_GIT(tmp_path / "no-such-folder", "rev-parse", "HEAD") is None


# ---------- the network of sources ----------

class Network(requests.adapters.BaseAdapter):
    """A `requests` transport that answers each request with `answer(request)`: (status,
    headers, body) or an exception to raise. `sent` keeps the requests."""

    def __init__(self):
        super().__init__()
        self.answer = lambda request: (404, {}, b"")
        self.sent: list[requests.PreparedRequest] = []

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        self.sent.append(request)
        step = self.answer(request)
        if isinstance(step, BaseException):
            raise step
        status, headers, body = step
        raw = FakeRaw([body] if body else [])
        raw.status, raw.headers = status, urllib3.HTTPHeaderDict(headers)
        return requests.adapters.HTTPAdapter().build_response(request, raw)

    def close(self):
        pass


@pytest.fixture
def network(monkeypatch):
    """The HttpClient a run makes for itself (a replay's too) sends through a Network. The
    session trusts the environment, as in production (conftest points NETRC at no file)."""
    transport = Network()
    real = net.HttpClient._make_session

    def make():
        session = real()
        session.mount("https://", transport)
        session.mount("http://", transport)
        return session

    monkeypatch.setattr(net.HttpClient, "_make_session", staticmethod(make))
    return transport


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


class Sources:
    """Replies for the sources the tests enable: Xena fails once with 503 (then sets a cookie and
    an ETag, and answers 304 to that ETag), arXiv gives a full first page and a short second one,
    Hacker News, the Lean Zulip and the Lean 4 releases give their fixtures (Zulip answers a
    topic's first message from it), Tao's blog refuses the connection, and any other address
    answers 404."""

    def __init__(self, xena_failures: int = 1, zulip: dict | None = None, xena_body: bytes | None = None):
        self.xena_failures = xena_failures
        self.calls: Counter[str] = Counter()
        self.zulip = zulip or json.loads(fixture("lean-zulip.json"))
        self.xena_body = xena_body or fixture("xena.xml")

    def __call__(self, request):
        url = urlsplit(request.url)
        query = parse_qs(url.query)
        self.calls[url.hostname] += 1
        if url.hostname == "xenaproject.wordpress.com":
            if request.headers.get("If-None-Match") == '"x1"':
                return 304, {"ETag": '"x1"'}, b""
            if self.calls[url.hostname] <= self.xena_failures:
                return 503, {"Retry-After": "3600"}, b""
            return 200, {"ETag": '"x1"', "Set-Cookie": f"session={COOKIE}; Path=/"}, self.xena_body
        if url.hostname == "export.arxiv.org":
            start = int(query["start"][0])
            return 200, {}, _atom(100 if start == 0 else 50, start)
        if url.hostname == "hn.algolia.com":
            top = "points>=" in query.get("numericFilters", [""])[0]
            return 200, {}, fixture("hackernews-top.json" if top else "hackernews.json")
        if url.hostname == "leanprover.zulipchat.com":
            narrow = json.loads(query["narrow"][0])
            reply = self.zulip[next(o["operand"] for o in narrow if o["operator"] == "channel")]
            topic = next((o["operand"] for o in narrow if o["operator"] == "topic"), None)
            if topic is not None:
                first_ = sorted((m for m in reply["messages"] if m["subject"] == topic), key=lambda m: m["id"])[:1]
                reply = {"result": "success", "messages": first_}
            return 200, {}, json.dumps(reply).encode()
        if url.hostname == "api.github.com":
            return 200, {"ETag": '"r1"'}, fixture("lean4-releases.json")
        if url.hostname == "terrytao.wordpress.com":
            return requests.ConnectionError("refused")
        return 404, {}, b""


def xena_quoting(text: str) -> bytes:
    """Xena's feed with its first post's link unreadable: the post is skipped, and the source's
    warning, in the log and in meta.json, quotes the link, so it holds `text`."""
    link = b"<link>https://xenaproject.wordpress.com/2026/11/21/lean-for-the-working-mathematician/</link>"
    body = fixture("xena.xml")
    assert body.count(link) == 1
    return body.replace(link, f"<link>https://[{text}</link>".encode())


def write_config(tmp_path: Path, *enabled: str, urls: dict[str, str] | None = None) -> Path:
    """config/sources.yaml with only `enabled` switched on (and some addresses replaced)."""
    urls = urls or {}
    lines, current = [], None
    for line in CONFIG_PATH.read_text(encoding="utf-8").splitlines(keepends=True):
        m = re.match(r"  - id: (\S+)\s*$", line)
        if m:
            current = m.group(1)
        elif re.fullmatch(r"    enabled: (true|false)\n", line):
            line = f"    enabled: {'true' if current in enabled else 'false'}\n"
        elif current in urls and re.fullmatch(r"    url: \S+\n", line):
            line = f"    url: {urls[current]}\n"
        lines.append(line)
    path = tmp_path / f"sources-{next(_counter)}.yaml"
    path.write_text("".join(lines), encoding="utf-8")
    assert {s.id for s in load_config(path).enabled_sources} == set(enabled)
    return path


# ---------- the Claude API ----------

def _items(body):
    content = body["messages"][0]["content"]
    return [json.loads(line) for line in content.split("</items>")[0].splitlines() if line.startswith("{")]


def claude_message(body) -> bytes:
    """A usable answer: every item judged relevant, or for the same-story check, the first item
    checked reported as the same story as the second."""
    if body["system"] == claude.MATCH_PROMPT:
        check = body["messages"][0]["content"].split("<check>")[1].split("</check>")[0].split()
        rows = [{"id": c, "same_as": check[1] if n == 0 and len(check) > 1 else ""} for n, c in enumerate(check)]
    else:
        rows = [{"id": i["id"], "relevant": True, "type": "paper", "score": 3, "summary": f"About {i['title']}"[:150]}
                for i in _items(body)]
    return json.dumps({"id": "msg", "type": "message", "role": "assistant", "model": body["model"],
                       "content": [{"type": "text", "text": json.dumps({"items": rows})}], "stop_reason": "end_turn",
                       "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}).encode()


def claude_reply(body, gzipped: bool = False) -> httpx2.Response:
    data = claude_message(body)
    headers = {"content-type": "application/json", "request-id": "req_1", "set-cookie": f"cf={COOKIE}; Path=/"}
    if gzipped:
        return httpx2.Response(200, headers={**headers, "content-encoding": "gzip"}, content=gzip.compress(data))
    return httpx2.Response(200, headers=headers, content=data)


def api_error(status, headers=None):
    return httpx2.Response(status, headers=headers or {},
                           json={"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})


class ClaudeApi:
    """Both routes of the Claude API: each attempt takes the next step of `script` (a function of
    the request that returns a reply, a reply, or an httpx2 exception to raise); after the script,
    every request gets a usable answer."""

    def __init__(self, script=(), gzipped: bool = False):
        self.script, self.gzipped, self.sent = list(script), gzipped, []

    def __call__(self, request):
        self.sent.append(request)
        step = self.script.pop(0) if self.script else None
        if callable(step):
            step = step(request)
        if isinstance(step, Exception):
            raise step
        return step if step is not None else claude_reply(json.loads(request.content), self.gzipped)


# ---------- recording and replaying ----------

def record_run(tmp_path, config: Path, api: ClaudeApi | None = None, *, now=NOW, no_claude=False, data=None,
               name=None, ignore_schedule=False):
    folder = tmp_path / (name or f"bundle-{next(_counter)}")
    data = data or tmp_path / f"data-{next(_counter)}"
    meta = record.record_run(folder, data_dir=data, config_path=str(config), now=now, no_claude=no_claude,
                             ignore_schedule=ignore_schedule,
                             claude_transport=httpx2.MockTransport(api) if api else None, log=lambda s: None)
    return folder, data, meta


NO_COOKIES = net.no_cookies


def untouchable(*args, **kwargs):
    raise AssertionError("a replay must not read the clock, wait, draw a random number or send a request")


def clean_copy(tmp_path, folder: Path) -> Path:
    copy = tmp_path / f"clean-{next(_counter)}" / "bundle"
    shutil.copytree(folder, copy, symlinks=True)
    return copy


def replay_clean(tmp_path, folder: Path, monkeypatch, network=None) -> tuple[Path, list[str]]:
    """Copy the bundle to a clean folder and replay it there, with nothing else to lean on; return
    the folder of replayed files and the differences."""
    copy = clean_copy(tmp_path, folder)
    with monkeypatch.context() as m:
        for name in ("clock", "sleep", "wall_clock", "jitter"):
            m.setattr(util, name, untouchable)
        if network is not None:
            m.setattr(network, "answer", untouchable)
        for name in record.CREDENTIALS:
            m.setenv(name, "another-value-than-recorded")
        m.setattr(net, "no_cookies", NO_COOKIES)  # also for a recording made with `cookies_kept`
        out, problems = record.replay(copy, log=lambda s: None)
    assert out == copy / "replay"
    return out, problems


def events(folder: Path) -> list[dict]:
    return [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]


def files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def without_meta(found: dict[str, bytes]) -> dict[str, bytes]:
    return {k: v for k, v in found.items() if k != "meta.json"}


def first(ev, kind, name=None):
    return next(e for e in ev if e["event"] == kind and (name is None or e.get("name") == name))


def reseal(folder: Path) -> None:
    """complete.json again, after a test edited a sealed file."""
    record._write_complete(folder)


def rewrite(folder: Path, change) -> None:
    ev = events(folder)
    change(ev)
    (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ev))
    reseal(folder)


def edit_info(folder: Path, change) -> None:
    info = json.loads((folder / "bundle.json").read_text())
    change(info)
    (folder / "bundle.json").write_text(json.dumps(info, indent=1))
    reseal(folder)


def new_body(folder: Path, data: bytes) -> str:
    ref = record._sha256(data)
    (folder / "bodies" / ref).write_bytes(data)
    return ref


def no_staging(parent: Path) -> bool:
    return not [p for p in parent.iterdir() if p.name.endswith(".staging")]


def full_scenario(tmp_path, monkeypatch, network, clock, gzipped=False):
    """Every kind of event: a source retry (503, then a reply with a cookie and an ETag), a source
    that answers 404, one whose connection is refused three times, arXiv's second page and pause,
    Hacker News keyword searches, the Lean Zulip with credentials, GitHub with a token; Claude's
    judge step fails on Anthropic (429 with Retry-After as a date, then 500 on the retry), falls
    back to OpenRouter (500, a wait with jitter, then an answer), and the same-story check is
    answered on OpenRouter."""
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)
    network.answer = Sources()

    def dated(request):  # Retry-After 5 s ahead, as an HTTP date on the fake wall clock
        return api_error(429, {"retry-after": formatdate(clock.wall_clock() + 5, usegmt=True)})

    api = ClaudeApi([dated, api_error(500), api_error(500)], gzipped=gzipped)
    config = write_config(tmp_path, "xena", "arxiv-api", "hackernews", "lean-zulip", "lean4-releases", "lean-blog",
                          "tao-blog")
    return config, api


# ---------- round trips ----------

def test_round_trip_with_every_kind_of_event(tmp_path, monkeypatch, network, clock):
    config, api = full_scenario(tmp_path, monkeypatch, network, clock)
    folder, data, meta = record_run(tmp_path, config, api)

    # The run went as planned, and the recording says so event by event.
    assert meta["claude"]["fallback"] and meta["claude"]["route"] == "openrouter" and meta["claude"]["judged"] > 0
    assert meta["claude"]["errors"][0].startswith("Anthropic failed (HTTP 500 overloaded_error: Overloaded); "
                                                  "this run used OpenRouter instead")
    assert meta["claude"]["same_story_checked"] > 0
    ev = events(folder)
    assert {e["name"]: sorted(e["attrs"]) for e in ev if e["event"] == "check"} == CHECKPOINTS
    assert first(ev, "check", "hackernews.keyword")["attrs"] == {"source": "hackernews", "phrase": "Lean 4"}
    assert first(ev, "check", "arxiv.second_page")["attrs"] == {"source": "arxiv-api"}
    assert first(ev, "check", "http.wait")["attrs"] == {"url": "https://xenaproject.wordpress.com/feed/", "wait": 0.0}
    assert first(ev, "check", "judge.chunk")["attrs"] == {"items": 100}
    assert ev[0] == {"event": "check", "name": "run.start", "attrs": {}, "t": 0.0}
    assert [e["seconds"] for e in ev if e["event"] == "wait"] == [3.0, 0.0, 0.0, 2.0, 5.0, 0.4375]  # config order
    assert [e["which"] for e in ev if e["event"] == "value"] == ["wall_clock", "jitter"]
    claude_part = [(e["event"], e.get("name") or e.get("which") or e.get("seconds")
                    or (e["request"]["url"].split("/")[2], e["outcome"].get("reply", {}).get("status")))
                   for e in ev[next(n for n, e in enumerate(ev) if e.get("name") == "judge.chunk"):]]
    assert claude_part == [
        ("check", "judge.chunk"), ("check", "claude.attempt"), ("claude", ("api.anthropic.com", 429)),
        ("value", "wall_clock"), ("check", "claude.wait"), ("wait", 5.0),
        ("check", "claude.attempt"), ("claude", ("api.anthropic.com", 500)), ("check", "claude.fallback"),
        ("check", "judge.chunk"), ("check", "claude.attempt"), ("claude", ("openrouter.ai", 500)), ("value", "jitter"),
        ("check", "claude.wait"), ("wait", 0.4375), ("check", "claude.attempt"), ("claude", ("openrouter.ai", 200)),
        ("check", "match.check"), ("check", "match.check"), ("check", "claude.attempt"),
        ("claude", ("openrouter.ai", 200)),
    ]
    xena = [e for e in ev if e["event"] == "http" and "xenaproject" in e["request"]["url"]]
    assert xena[0]["outcome"] == {"reply": {"status": 503, "url": "https://xenaproject.wordpress.com/feed/",
                                            "headers": {"retry-after": "3600"}, "body": None}}
    assert xena[1]["outcome"]["reply"]["status"] == 200 and xena[1]["request"]["timeout"] == 20
    assert xena[1]["outcome"]["reply"]["headers"]["set-cookie"] == record.COOKIE_PLACEHOLDER
    assert [s["error"] for s in meta["sources"] if s["id"] in ("lean-blog", "tao-blog")] == [
        "HTTP 404 from https://leanprover-community.github.io/blog/rss.xml",
        "request to https://terrytao.wordpress.com/feed/ failed: could not connect"]
    tao = [e["outcome"] for e in ev if e["event"] == "http" and "terrytao" in e["request"]["url"]]
    assert tao == [{"failure": {"kind": "connect", "status": None}}] * 3
    zulip = [e for e in ev if e["event"] == "http" and "zulipchat" in e["request"]["url"]]
    assert zulip and all(e["request"]["auth"] == ["basic"] for e in zulip)
    github = [e for e in ev if e["event"] == "http" and "api.github.com" in e["request"]["url"]]
    assert github[0]["request"]["auth"] == ["bearer"]
    assert github[0]["request"]["headers"]["x-github-api-version"] == "2022-11-28"
    calls = [e for e in ev if e["event"] == "claude"]
    assert all(e["request"]["auth"] == ["bearer"] and e["request"]["headers"]["anthropic-version"] for e in calls)
    assert [e["request"]["timeout"] for e in calls] == [120.0] * len(calls)
    assert calls[-1]["outcome"]["reply"]["url"] == "https://openrouter.ai/api/v1/messages"
    info = json.loads((folder / "bundle.json").read_text())
    assert info["claude"] == {"enabled": True, "routes": ["anthropic", "openrouter"], "model": "claude-haiku-5-5"}
    assert info["zulip_credentials"] and info["github_auth"] == "token" and info["run_finished"]
    assert info["start_wall"] == clock.wall_start  # read with run.start's monotonic reading
    assert (folder / record.COMPLETE).exists()

    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == []
    assert without_meta(files(out)) == without_meta(files(data))


def test_the_recorded_request_is_the_one_sent(tmp_path, monkeypatch, network, clock):
    """Each source event describes the very request object the transport received (F-7)."""
    config, api = full_scenario(tmp_path, monkeypatch, network, clock)
    folder, _, _ = record_run(tmp_path, config, api)
    http = [e["request"] for e in events(folder) if e["event"] == "http"]
    assert len(http) == len(network.sent) > 40
    for recorded, sent in zip(http, network.sent):
        assert recorded["url"] == sent.url and recorded["method"] == sent.method
        assert recorded["headers"]["user-agent"] == sent.headers["User-Agent"]
        assert recorded["cookie"] == ("Cookie" in sent.headers)
        assert recorded["auth"] == record._auth_kinds(sent.headers)


def test_round_trip_with_a_gzip_claude_reply(tmp_path, monkeypatch, network, clock):
    """A Claude reply sent compressed is kept decoded, and handed to the SDK once decoded, both
    while recording and in the replay."""
    config, api = full_scenario(tmp_path, monkeypatch, network, clock, gzipped=True)
    folder, data, meta = record_run(tmp_path, config, api)
    assert meta["claude"]["judged"] > 0
    reply = [e for e in events(folder) if e["event"] == "claude"][-1]["outcome"]["reply"]
    assert reply["headers"]["content-encoding"] == "gzip"
    assert json.loads((folder / "bodies" / reply["body"]).read_bytes())["type"] == "message"
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_round_trip_without_zulip_credentials(tmp_path, monkeypatch, network, clock):
    """No Zulip credentials: the Zulip source fails as usual and nothing goes to Zulip."""
    network.answer = Sources()
    config = write_config(tmp_path, "xena", "lean-zulip")
    folder, data, meta = record_run(tmp_path, config, no_claude=True)
    assert [s["error"] for s in meta["sources"] if s["id"] == "lean-zulip"] == ["ZULIP_EMAIL and ZULIP_API_KEY are not set"]
    assert not [e for e in events(folder) if e["event"] == "http" and "zulipchat" in e["request"]["url"]]
    assert json.loads((folder / "bundle.json").read_text())["zulip_credentials"] is False
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_a_blank_credential_replays_as_blank(tmp_path, monkeypatch, network, clock):
    """A credential of white space in an older recording, made before such a one counted as missing
    (D74): recorded as blank and replayed as " ". Zulip tests the address for truth, so a blank one
    still sends its requests, in the replay too (F-8)."""
    monkeypatch.setenv("ZULIP_EMAIL", " ")
    monkeypatch.setenv("ZULIP_API_KEY", PLANTED["ZULIP_API_KEY"])
    network.answer = Sources()
    config = write_config(tmp_path, "lean-zulip")
    with monkeypatch.context() as m:
        for module in (record, run_module):
            m.setattr(module, "usable_keys", lambda log: contextlib.nullcontext())
        folder, data, _ = record_run(tmp_path, config, no_claude=True)
    assert [e["request"]["auth"] for e in events(folder) if e["event"] == "http"][0] == ["basic"]
    assert json.loads((folder / "bundle.json").read_text())["credentials"]["ZULIP_EMAIL"] == "blank"
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_an_older_recording_with_an_address_no_run_uses_now_is_replayed(tmp_path, monkeypatch, network, clock):
    """An http address of another machine, from before D74: a replay sends nothing to it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gateway.example.org")
    network.answer = Sources(xena_failures=0)
    with monkeypatch.context() as m:
        for module in (record, run_module):
            m.setattr(module, "usable_keys", lambda log: contextlib.nullcontext())
        m.setattr(claude, "address_fault", lambda address: None)
        folder, data, meta = record_run(tmp_path, write_config(tmp_path, "xena"), ClaudeApi())
    assert meta["claude"]["judged"] > 0
    assert {e["request"]["url"] for e in events(folder) if e["event"] == "claude"} == {"http://gateway.example.org/v1/messages"}
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_a_request_with_authentication_from_netrc_is_not_recorded(tmp_path, monkeypatch, network, capsys):
    """~/.netrc names a source's host, so requests would add Basic authentication the code did not
    supply: no clean replay could match it, so the recording stops and keeps no bundle (C2-F-9,
    through the CLI). The request goes out as in an unrecorded run (D57)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".netrc").write_text("machine xenaproject.wordpress.com login reader password planted-netrc-pass-0123\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NETRC")  # requests then reads ~/.netrc, as on a developer's machine
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    assert run_module.main(["--record", str(tmp_path / "b"), "--no-claude", "--config", str(config),
                            "--data-dir", str(tmp_path / "data")]) == 4  # the run went on unrecorded (D57)
    err = capsys.readouterr().err
    assert "carried authentication the code did not supply" in err and "planted-netrc-pass" not in err
    assert [r.headers["Authorization"].split()[0] for r in network.sent] == ["Basic"]
    assert (tmp_path / "data" / "news.json").exists() and not (tmp_path / "b").exists() and no_staging(tmp_path)


def test_a_replay_takes_no_credentials_from_netrc(tmp_path, monkeypatch, network, small):
    """A replay points NETRC at no file, so a ~/.netrc on the replaying machine adds nothing (F-8)."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".netrc").write_text("machine xenaproject.wordpress.com login reader password p\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("NETRC")
    assert replay_clean(tmp_path, small, monkeypatch, network)[1] == []
    assert "NETRC" not in os.environ  # put back as it was


def test_round_trip_across_a_deadline_while_preparing_a_prompt(tmp_path, monkeypatch, network, clock):
    """The judge chunk's check passes with 1.5 s left; preparing the prompt takes a second, so the
    Claude attempt's check finds 0.5 s and sends nothing (and with nothing judged, there is no
    same-story check). The replay makes the same decisions from the recorded times alone."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    api = ClaudeApi()
    keep = run_module.keep_storable_alts
    render = claude.render_items

    def slow_dedup(*args, **kwargs):
        clock.advance(478.5 - (clock.now - clock.start))
        return keep(*args, **kwargs)

    def slow_prompt(items):
        clock.advance(1.0)
        return render(items)

    with monkeypatch.context() as m:
        m.setattr(run_module, "keep_storable_alts", slow_dedup)
        m.setattr(claude, "render_items", slow_prompt)
        folder, data, meta = record_run(tmp_path, config, api)
    assert api.sent == [] and meta["claude"]["judged"] == 0
    assert meta["claude"]["errors"] == ["time budget used up (items: u:08638e800f91cf17, u:493748425ffbe989, "
                                        "u:cffadc382921a71f)"]
    assert [(e["event"], e.get("name"), e.get("t")) for e in events(folder)][-2:] == [
        ("check", "judge.chunk", 478.5), ("check", "claude.attempt", 479.5)]
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_recorder_time_is_not_charged_to_the_run(tmp_path, monkeypatch, network):
    """Near a cutoff, a recorder write that takes 20 ms must not move a decision (F-13): Xena's
    fetch check comes 148.99 s into the run, with 1.01 s left, in the plain run and in the
    recorded one, although storing lean-blog's body took 0.02 s."""
    config = write_config(tmp_path, "xena", "lean-blog")  # lean-blog comes first
    real_due, real_put = fetch_module.is_due, record._Bodies.put

    def run_once(recorded: bool):
        with monkeypatch.context() as m:
            c = fresh_clock(m)
            network.answer = lambda request: (200, {}, fixture("xena.xml"))

            def due(source, last_fetch, now):
                if source.id == "xena":
                    c.advance(148.99)
                return real_due(source, last_fetch, now)

            m.setattr(fetch_module, "is_due", due)
            if not recorded:
                return run_module.run(load_config(config), data_dir=tmp_path / "plain", now=NOW, use_claude=False,
                                      log=lambda s: None), tmp_path / "plain"

            def slow_put(self, data):
                ref = real_put(self, data)
                c.advance(0.02)
                return ref

            m.setattr(record._Bodies, "put", slow_put)
            _, data, meta = record_run(tmp_path, config, no_claude=True, data=tmp_path / "recorded")
            return meta, data

    (plain, plain_dir), (recorded, recorded_dir) = run_once(False), run_once(True)
    status = {s["id"]: s["status"] for s in recorded["sources"]}
    assert status == {s["id"]: s["status"] for s in plain["sources"]} == {"lean-blog": "ok", "xena": "ok"}
    assert files(plain_dir) == files(recorded_dir)


def test_round_trip_of_a_later_run_on_earlier_data(tmp_path, monkeypatch, network, clock):
    """A second run on the data the first left (the archive, seen.json, http_cache.json with
    Xena's ETag, the published files), an hour later and with --ignore-schedule: Xena answers 304
    to its ETag. The replay restores before/ and reproduces the files."""
    network.answer = Sources()
    config = write_config(tmp_path, "xena", "hackernews-top", "lean4-releases")
    data = tmp_path / "data"
    run_module.run(load_config(config), data_dir=data, now=NOW, use_claude=False, log=lambda s: None)
    cache = json.loads((data / "http_cache.json").read_text())
    assert cache["validators"]["https://xenaproject.wordpress.com/feed/"] == {"etag": '"x1"'}
    earlier = files(data)
    network.answer = Sources()
    folder, _, _ = record_run(tmp_path, config, data=data, now=NOW.replace(hour=4), ignore_schedule=True,
                              no_claude=True)
    xena = [e for e in events(folder) if e["event"] == "http" and "xenaproject" in e["request"]["url"]]
    assert xena[0]["request"]["headers"]["if-none-match"] == '"x1"' and xena[0]["outcome"]["reply"]["status"] == 304
    info = json.loads((folder / "bundle.json").read_text())
    assert info["before"]["absent"] == [] and info["flags"]["ignore_schedule"] is True
    assert files(folder / "before" / "data") == earlier
    assert set(info["before"]["files"]) == set(earlier)
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_round_trip_of_a_starved_run_and_the_run_that_resumes(tmp_path, monkeypatch, network, clock):
    """Issue #39: arXiv's API hangs until the fetch stage ends, so the first run leaves
    `next_source`; the second starts there. Both recordings replay to the same files."""
    answer = Sources()

    def hang(request):
        if urlsplit(request.url).hostname == "export.arxiv.org":
            clock.advance(60)
            return requests.ReadTimeout("timed out")
        return answer(request)

    network.answer = hang
    config = write_config(tmp_path, "arxiv-api", "lean4-releases", "xena")
    ids = [s.id for s in load_config(config).enabled_sources]
    data = tmp_path / "data"
    for hour, order in ((3, ids), (4, ids[1:] + ids[:1])):
        folder, _, _ = record_run(tmp_path, config, data=data, now=NOW.replace(hour=hour), ignore_schedule=True,
                                  no_claude=True)
        assert [e["attrs"]["source"] for e in events(folder) if e.get("name") == "fetch.source"] == order
        assert json.loads((data / "http_cache.json").read_text())["next_source"] == ids[1]
        out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
        assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_round_trip_with_a_sonnet_model_and_another_base_url(tmp_path, monkeypatch, network, clock):
    """CLAUDE_MODEL and ANTHROPIC_BASE_URL are settings, set again in the replay (here the
    environment holds others); the base URL is recorded without a user part, query or fragment. A
    Sonnet model asks for the server-side fallback with the beta header, which is matched."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    monkeypatch.setenv("CLAUDE_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://claude-gateway.example.org")
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    folder, data, meta = record_run(tmp_path, config, ClaudeApi())
    assert meta["claude"]["judged"] > 0 and meta["claude"]["model"] == "claude-sonnet-5-5"
    calls = [e["request"] for e in events(folder) if e["event"] == "claude"]
    assert calls and all(r["url"] == "https://claude-gateway.example.org/v1/messages" for r in calls)
    assert all(r["headers"]["anthropic-beta"] == claude.FALLBACK_BETA for r in calls)
    assert json.loads((folder / "bundle.json").read_text())["settings"] == {
        "ANTHROPIC_BASE_URL": "https://claude-gateway.example.org", "CLAUDE_MODEL": "claude-sonnet-5-5"}
    monkeypatch.setenv("CLAUDE_MODEL", "claude-haiku-5-5")
    monkeypatch.delenv("ANTHROPIC_BASE_URL")
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))
    assert os.environ["CLAUDE_MODEL"] == "claude-haiku-5-5" and "ANTHROPIC_BASE_URL" not in os.environ


@pytest.mark.parametrize("base", [" https://reader:planted-pass@gateway.invalid", "https://gateway.invalid/?key=planted",
                                  "https://gateway.invalid/#planted", "not an address planted", "http://planted.invalid"])
def test_no_recording_holds_an_address_that_no_run_uses(tmp_path, monkeypatch, network, base):
    """One with a user part, a query or a fragment, none at all, or one without encryption: the run
    goes on without it, with Claude off too (C2-F-1, D74)."""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)
    network.answer = Sources(xena_failures=0)
    folder, _, _ = record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True)
    assert json.loads((folder / "bundle.json").read_text())["settings"]["ANTHROPIC_BASE_URL"] is None
    assert b"planted" not in b"".join(files(folder).values()) and os.environ["ANTHROPIC_BASE_URL"] == base


@pytest.mark.parametrize("base,used", [("  https://gateway.example.org  ", "https://gateway.example.org"), (" ", None)])
def test_an_address_is_recorded_as_it_is_used(tmp_path, monkeypatch, network, base, used):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)
    network.answer = Sources(xena_failures=0)
    folder, _, _ = record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True)
    assert json.loads((folder / "bundle.json").read_text())["settings"]["ANTHROPIC_BASE_URL"] == used


def test_a_site_url_with_a_user_part_is_refused_through_the_record_entry_point(tmp_path, network):
    """The site's address is copied into the bundle and published in feed.xml: one with a user part
    is refused when the recording loads its config, and nothing is kept (C2-F-1)."""
    config = tmp_path / "sources.yaml"
    config.write_text(write_config(tmp_path, "xena").read_text().replace(
        "  url: https://beneficial-ai-foundation.github.io", "  url: https://reader:planted-pass@beneficial-ai-foundation.github.io", 1))
    with pytest.raises(record.BundleError, match=r"site: url must not hold a user name or password") as e:
        record.record_run(tmp_path / "b", data_dir=tmp_path / "data", config_path=str(config), no_claude=True)
    assert "planted-pass" not in str(e.value) and not (tmp_path / "b").exists() and no_staging(tmp_path)


def test_a_recording_sends_through_the_sdks_own_client(tmp_path):
    """Without a stand-in, a recording sends through the job's client for Claude, which is the SDK's own (its
    transport and proxies) without redirects, recording at its send boundary (no request is sent here)."""
    client = record.Recorder(tmp_path / "b").claude_http_client()
    assert isinstance(client, record._RecordingClient) and isinstance(client, anthropic.DefaultHttpxClient)
    assert not client.follow_redirects and isinstance(client._transport, httpx2.HTTPTransport)


# ---------- Claude through the SDK's own client, against a server on this machine ----------

class _ClaudeServer(BaseHTTPRequestHandler):
    """The first request is dropped without a reply; the second is answered compressed (gzip), with a
    cookie; the third is sent on (307) to /v1/final, where no request should come. `hits` keeps the paths."""

    hits: list[str] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        _ClaudeServer.hits.append(self.path)
        if len(_ClaudeServer.hits) == 1:
            self.close_connection = True
            return
        if len(_ClaudeServer.hits) == 3:
            self.send_response(307)
            self.send_header("Location", "/v1/final")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = gzip.compress(claude_message(json.loads(body)))
        self.send_response(200)
        for name, value in (("Content-Type", "application/json"), ("Content-Encoding", "gzip"),
                            ("Content-Length", str(len(data))), ("Set-Cookie", f"cf={COOKIE}; Path=/")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def claude_server(loopback, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy",
                 "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    _ClaudeServer.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ClaudeServer)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_claude_through_the_sdks_own_client(tmp_path, monkeypatch, network, clock, claude_server):
    """The real SDK client, unwrapped transport and all, against a server on this machine: a
    dropped connection (a `protocol` failure, retried), a gzip reply, and a 307, which is not
    followed (D74). One event per attempt (F-9, F-19); the replay serves them with the network blocked."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    monkeypatch.setenv("ANTHROPIC_BASE_URL", claude_server)
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    folder = tmp_path / "bundle"
    meta = record.record_run(folder, data_dir=tmp_path / "data", config_path=str(config), now=NOW,
                             log=lambda s: None)
    assert meta["claude"]["judged"] > 0 and meta["claude"]["same_story_checked"] == 0
    assert "same-story check: HTTP 307" in json.dumps(meta["claude"]["errors"])
    assert _ClaudeServer.hits == ["/v1/messages"] * 3
    calls = [e for e in events(folder) if e["event"] == "claude"]
    assert [e["outcome"].get("failure", {}).get("kind") or e["outcome"]["reply"]["status"] for e in calls] == [
        "protocol", 200, 307]
    assert all(e["request"]["url"] == f"{claude_server}/v1/messages" for e in calls)
    assert {e["outcome"]["reply"]["url"] for e in calls[1:]} == {f"{claude_server}/v1/messages"}
    assert calls[1]["outcome"]["reply"]["headers"]["content-encoding"] == "gzip"
    assert COOKIE.encode() not in b"".join(files(folder).values())
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and len(_ClaudeServer.hits) == 3  # the replay sent nothing


@pytest.mark.usefixtures("cookies_kept")
def test_a_claude_cookie_goes_with_the_next_attempt_in_the_replay_too(tmp_path, monkeypatch, network, clock):
    """A Claude reply that sets a cookie: the SDK client sends it with its retry. The cookie flag
    is part of the Claude request, and the replay's client holds the recorded cookie (F-10)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=0)
    api = ClaudeApi([api_error(500, {"set-cookie": f"cf={COOKIE}; Path=/"})])
    folder, data, _ = record_run(tmp_path, write_config(tmp_path, "xena"), api)
    calls = [e for e in events(folder) if e["event"] == "claude"]
    assert [e["request"]["cookie"] for e in calls][:2] == [False, True]
    assert calls[0]["cookies"] == [{"name": "cf", "domain": "api.anthropic.com", "path": "/", "secure": False,
                                    "expires": None}]
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


# ---------- cookies, and the network, on a server on this machine ----------

class _Feeds(BaseHTTPRequestHandler):
    """/a answers a feed and sets a cookie; /b answers a feed; /expiring answers 503 twice, the
    first time with a cookie for one second, then the feed. `cookies` keeps each request's Cookie."""

    cookies: list[str | None] = []
    seen: Counter = Counter()
    body = fixture("xena.xml")

    def log_message(self, *args):
        pass

    def do_GET(self):
        _Feeds.cookies.append(self.headers.get("Cookie"))
        _Feeds.seen[self.path] += 1
        if self.path == "/expiring" and _Feeds.seen[self.path] <= 2:
            self.send_response(503)
            if _Feeds.seen[self.path] == 1:
                self.send_header("Set-Cookie", f"k={COOKIE}; Path=/; Max-Age=1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        if self.path == "/a":
            self.send_header("Set-Cookie", f"k={COOKIE}; Path=/")
        if self.path == "/a-short":
            self.send_header("Set-Cookie", f"k={COOKIE}; Path=/; Max-Age=1")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)


@pytest.fixture
def feed_server(loopback, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy",
                 "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    _Feeds.cookies, _Feeds.seen = [], Counter()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Feeds)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.usefixtures("cookies_kept")
def test_a_cookie_from_one_reply_goes_with_the_next_in_the_replay_too(tmp_path, monkeypatch, feed_server, clock):
    """The first feed sets a cookie that `requests` sends to the second (same host). The bundle
    keeps the cookie's name, domain, path and expiry, not its value; the replay puts a dummy cookie
    in its jar, so its second request carries one too and matches."""
    # lean-blog comes before xena in the config
    config = write_config(tmp_path, "xena", "lean-blog", urls={"lean-blog": f"{feed_server}/a", "xena": f"{feed_server}/b"})
    folder, data, _ = record_run(tmp_path, config, no_claude=True)
    assert _Feeds.cookies == [None, f"k={COOKIE}"]
    http = [e for e in events(folder) if e["event"] == "http"]
    assert [e["request"]["cookie"] for e in http] == [False, True]
    assert http[0]["cookies"] == [{"name": "k", "domain": "127.0.0.1", "path": "/", "secure": False, "expires": None}]
    assert COOKIE.encode() not in b"".join(files(folder).values())
    out, problems = replay_clean(tmp_path, folder, monkeypatch)
    assert problems == [] and _Feeds.cookies == [None, f"k={COOKIE}"]  # the replay sent nothing


@pytest.mark.usefixtures("cookies_kept")
def test_a_cookie_that_expires_during_a_wait_is_not_sent_in_the_replay_either(tmp_path, monkeypatch, feed_server,
                                                                              clock):
    """A cookie for one second, set by a 503: the retry right after sends it, the one after the
    2 s wait does not. The replay judges expiry at its virtual wall time (F-10)."""
    fake_time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    fake_time.time = clock.wall_clock
    monkeypatch.setattr(http.cookiejar, "time", fake_time)  # the jar reads the fake wall clock
    config = write_config(tmp_path, "xena", urls={"xena": f"{feed_server}/expiring"})
    folder, data, meta = record_run(tmp_path, config, no_claude=True)
    assert _Feeds.cookies == [None, f"k={COOKIE}", None] and meta["sources"][0]["status"] == "ok"
    http_events = [e for e in events(folder) if e["event"] == "http"]
    assert [e["request"]["cookie"] for e in http_events] == [False, True, False]
    assert http_events[0]["cookies"][0]["expires"] == int(clock.wall_start) + 1
    out, problems = replay_clean(tmp_path, folder, monkeypatch)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_replay_blocks_the_network(tmp_path, monkeypatch, feed_server, clock):
    """Anything in a replayed run that tries to connect, even to this machine, stops the replay."""
    config = write_config(tmp_path, "xena", urls={"xena": f"{feed_server}/b"})
    folder, _, _ = record_run(tmp_path, config, no_claude=True)
    assert _Feeds.cookies == [None]
    real = run_module.run

    def run_that_connects(*args, **kwargs):
        requests.get(f"{feed_server}/b", timeout=5)
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "run", run_that_connects)
    with pytest.raises(record.ReplayFailure, match="tried to reach the network during replay"):
        replay_clean(tmp_path, folder, monkeypatch)
    assert _Feeds.cookies == [None]


@pytest.mark.parametrize("call,name", [
    (lambda: socket.gethostbyname("localhost"), "gethostbyname"),  # names this machine resolves itself
    (lambda: socket.getaddrinfo("localhost", 443), "getaddrinfo"),
    (lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("127.0.0.1", 9)), "sendto"),
])
def test_the_replay_guard_covers_name_lookups_and_datagrams(tmp_path, monkeypatch, network, small, call, name):
    """The in-process guard (D55 states what it covers) stops name lookups and datagram sends too."""
    real = run_module.run

    def run_that_calls(*args, **kwargs):
        call()
        return real(*args, **kwargs)

    monkeypatch.setattr(run_module, "run", run_that_calls)
    with pytest.raises(record.ReplayFailure, match=f"socket {name}"):
        replay_clean(tmp_path, small, monkeypatch, network)


# ---------- recording changes nothing; no secret in a bundle ----------

def fresh_clock(m) -> FakeClock:
    c = FakeClock()
    m.setattr(util, "clock", c)
    m.setattr(util, "sleep", c.sleep)
    m.setattr(util, "wall_clock", c.wall_clock)
    m.setattr(util, "jitter", lambda: c.random)
    return c


def test_recording_does_not_change_the_files_written(tmp_path, monkeypatch, network):
    """The same run with the same replies, once plainly and once recorded: every file is the same,
    meta.json included (the fake clock makes the elapsed times equal)."""
    for name, value in PLANTED.items():
        monkeypatch.setenv(name, value)
    config = write_config(tmp_path, "xena", "arxiv-api", "hackernews", "lean-zulip", "lean4-releases", "lean-blog",
                          "tao-blog")

    def script(c):
        return [lambda r: api_error(429, {"retry-after": formatdate(c.wall_clock() + 5, usegmt=True)}),
                api_error(500), api_error(500)]

    with monkeypatch.context() as m:
        c = fresh_clock(m)
        network.answer = Sources()
        api = ClaudeApi(script(c))
        real = claude.make_client

        def with_mock(route, **kwargs):
            kwargs.setdefault("http_client", claude.HttpClient(transport=httpx2.MockTransport(api)))
            return real(route, **kwargs)

        m.setattr(claude, "make_client", with_mock)
        plain = run_module.run(load_config(config), data_dir=tmp_path / "plain", now=NOW, log=lambda s: None)
    with monkeypatch.context() as m:
        c = fresh_clock(m)
        network.answer = Sources()
        _, recorded, meta = record_run(tmp_path, config, ClaudeApi(script(c)), data=tmp_path / "recorded")
    assert plain["claude"]["fallback"] and meta["claude"]["fallback"]
    assert files(tmp_path / "plain") == files(recorded)


def test_no_planted_secret_appears_in_the_bundle(tmp_path, monkeypatch, network, clock):
    """Credentials in the environment (Claude's keys, the Zulip pair, a GitHub token) and the
    values of Set-Cookie headers from a source and from Claude appear nowhere in the bundle, in any
    form a request carries them."""
    config, api = full_scenario(tmp_path, monkeypatch, network, clock)
    folder, _, _ = record_run(tmp_path, config, api)
    planted = [v.encode() for v in PLANTED.values()] + [COOKIE.encode()]
    planted += [quote(v, safe="").encode() for v in PLANTED.values()]
    planted.append(base64.b64encode(f"{PLANTED['ZULIP_EMAIL']}:{PLANTED['ZULIP_API_KEY']}".encode()))
    assert len(files(folder)) > 10
    found = [(name, v) for name, data in files(folder).items() for v in planted if v in data]
    assert found == []
    assert json.loads((folder / "bundle.json").read_text())["credentials"] == {
        "ANTHROPIC_API_KEY": "set", "ANTHROPIC_AUTH_TOKEN": "absent", "OPENROUTER_API_KEY": "set",
        "ZULIP_EMAIL": "set", "ZULIP_API_KEY": "set", "GITHUB_TOKEN": "set"}


@pytest.mark.parametrize("echo,label", [
    ("ghp_echoed_token_0123456789", "GITHUB_TOKEN"),
    ("ghp_echoed%2Ftoken%3D0123", "GITHUB_TOKEN"),  # the URL-encoded form of ghp_echoed/token=0123
    ("ghp+echoed+token+0123", "GITHUB_TOKEN"),  # form encoding of "ghp echoed token 0123": + for a space
    (COOKIE, "a cookie value"),
])
def test_a_bundle_that_would_hold_a_credential_is_not_kept(tmp_path, monkeypatch, network, clock, echo, label):
    """The last check searches the whole staged bundle for every credential value (any length, and
    URL-encoded) and every cookie value the run saw; a find keeps no bundle and removes only what
    the recording made (F-2, F-3)."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_echoed/token=0123" if "%" in echo else
                       "ghp echoed token 0123" if "+" in echo else "ghp_echoed_token_0123456789")
    (tmp_path / "notes.txt").write_text("mine")

    # The reply sets a cookie and echoes a value in another header, which is kept as it came.
    network.answer = lambda request: (200, {"ETag": '"r1"', "Set-Cookie": f"s={COOKIE}; Path=/", "X-Echo": echo},
                                      fixture("lean4-releases.json"))
    config = write_config(tmp_path, "lean4-releases")
    with pytest.raises(record.BundleError, match=f"{label} in events.jsonl"):
        record_run(tmp_path, config, no_claude=True, name="leaky")
    assert not (tmp_path / "leaky").exists() and no_staging(tmp_path) and (tmp_path / "notes.txt").exists()


def test_a_credential_of_any_length_is_searched_for(tmp_path, monkeypatch):
    """Even a short credential value is searched for (it would otherwise be missed)."""
    monkeypatch.setenv("GITHUB_TOKEN", "k7")
    (tmp_path / "a.txt").write_text("…k7…")
    assert record.find_secrets(tmp_path) == ["GITHUB_TOKEN in a.txt"]


# ---------- paths, reservation and publication ----------

def test_paths_that_overlap_the_data_or_the_site_are_refused(tmp_path, network):
    """A bundle may not be the data folder, lie inside it or hold it, nor touch data/, site/,
    _site/ or the repository (F-1). Nothing is created or removed."""
    config = write_config(tmp_path, "xena")
    data = tmp_path / "data"
    data.mkdir()
    (data / "seen.json").write_text("{}")
    for folder, data_dir in ((data, data), (data / "rec", data), (tmp_path / "outer", tmp_path / "outer" / "data"),
                             (ROOT / "data" / "rec", data), (ROOT / "_site" / "rec", data), (ROOT.parent, data)):
        with pytest.raises(record.BundleError, match="refused"):
            record.record_run(folder, data_dir=data_dir, config_path=str(config), no_claude=True, log=lambda s: None)
    assert files(data) == {"seen.json": b"{}"} and not (ROOT / "data" / "rec").exists()
    assert not (tmp_path / "outer").exists() and not (ROOT / "_site" / "rec").exists()
    with pytest.raises(record.BundleError, match="refused"):
        record.replay(ROOT / "data" / "rec")


def test_an_existing_folder_is_never_used_or_removed(tmp_path, network):
    """A recording reserves its folder with an exclusive mkdir: an existing one, empty or not, is
    refused and left as it was (F-1, F-3)."""
    config = write_config(tmp_path, "xena")
    for content in ({}, {"notes.txt": b"do not delete"}):
        folder = tmp_path / f"b-{next(_counter)}"
        folder.mkdir()
        for name, data in content.items():
            (folder / name).write_bytes(data)
        with pytest.raises(record.BundleError, match="already exists"):
            record.record_run(folder, data_dir=tmp_path / "data", config_path=str(config), no_claude=True)
        assert files(folder) == content and no_staging(tmp_path)


def test_the_bundle_is_private_and_published_whole(tmp_path, monkeypatch, network, clock):
    network.answer = Sources(xena_failures=0)
    folder, _, _ = record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True)
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700 and no_staging(tmp_path)
    complete = json.loads((folder / record.COMPLETE).read_text())
    assert complete == {"format": 1, "files": {n: record._sha256((folder / n).read_bytes()) for n in record.SEALED}}


def test_an_interrupted_recording_leaves_nothing(tmp_path, monkeypatch, network, clock):
    """Interrupted during the final search, before anything was published: the staging folder and
    the reserved folder (both made by this call) are removed, and nothing else (F-3)."""
    network.answer = Sources(xena_failures=0)
    (tmp_path / "notes.txt").write_text("mine")

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(record, "find_secrets", interrupted)
    with pytest.raises(KeyboardInterrupt):
        record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True, name="cut")
    assert not (tmp_path / "cut").exists() and no_staging(tmp_path) and (tmp_path / "notes.txt").exists()


def test_a_recording_that_fails_at_its_last_write_leaves_nothing(tmp_path, monkeypatch, network, clock):
    """complete.json is the last file written into the staging folder, before the one rename that
    publishes it: failing there publishes nothing (C2-F-19)."""
    network.answer = Sources(xena_failures=0)

    def fails(folder):
        raise OSError("disk full")

    monkeypatch.setattr(record, "_write_complete", fails)
    with pytest.raises(OSError):
        record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True, name="unsealed")
    assert not (tmp_path / "unsealed").exists() and no_staging(tmp_path)


def test_a_recording_that_cannot_make_its_staging_folder_leaves_nothing(tmp_path, monkeypatch, network):
    """Cleanup starts right after the reservation: a staging folder that cannot be made leaves no
    empty reserved folder behind (C2-F-19)."""
    def fails(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr(record.tempfile, "mkdtemp", fails)
    with pytest.raises(OSError):
        record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True, name="reserved")
    assert not (tmp_path / "reserved").exists()


def test_a_bundle_without_its_completion_marker_is_not_replayed(tmp_path, monkeypatch, network, small, capsys):
    copy = clean_copy(tmp_path, small)
    (copy / record.COMPLETE).unlink()
    assert run_module.main(["--replay", str(copy)]) == 2
    assert "complete.json is missing" in capsys.readouterr().err


def test_a_recorder_failure_never_sends_a_claude_call_twice(tmp_path, monkeypatch, network, clock):
    """Storing Claude's answer fails once: the recording stops, the call the provider already
    answered is not sent again, the run goes on with its answer, and no bundle is kept (F-4,
    D57)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=0)
    real_put = record._Bodies.put
    failed = []

    def faulty(self, data):
        if b'"role": "assistant"' in data and not failed:
            failed.append(True)
            raise OSError("disk full")
        return real_put(self, data)

    monkeypatch.setattr(record._Bodies, "put", faulty)
    api = ClaudeApi()
    with pytest.raises(record.RecordingFailed, match="the recording stopped during the run: OSError"):
        record_run(tmp_path, write_config(tmp_path, "xena"), api, name="failed", data=tmp_path / "data")
    judging = [r for r in api.sent if json.loads(r.content)["system"] != claude.MATCH_PROMPT]
    assert failed and len(judging) == 1
    assert json.loads((tmp_path / "data" / "meta.json").read_text())["claude"]["judged"] > 0
    assert not (tmp_path / "failed").exists() and no_staging(tmp_path)


def test_a_recorder_failure_is_not_a_source_error(tmp_path, monkeypatch, network, clock):
    """Storing Xena's body fails: the recording stops, Xena's reply still counts (`ok`, not a
    source error), the run goes on to Tao's blog, and no bundle is kept (F-4, D57)."""
    network.answer = Sources(xena_failures=0)
    real_put = record._Bodies.put

    def faulty(self, data):
        if data == fixture("xena.xml"):
            raise OSError("disk full")
        return real_put(self, data)

    monkeypatch.setattr(record._Bodies, "put", faulty)
    with pytest.raises(record.RecordingFailed):
        record_run(tmp_path, write_config(tmp_path, "xena", "tao-blog"), no_claude=True, name="failed",
                   data=tmp_path / "data")
    assert [urlsplit(r.url).hostname for r in network.sent][:2] == ["xenaproject.wordpress.com",
                                                                     "terrytao.wordpress.com"]
    statuses = {s["id"]: s["status"] for s in json.loads((tmp_path / "data" / "meta.json").read_text())["sources"]}
    assert statuses == {"xena": "ok", "tao-blog": "error"}
    assert not (tmp_path / "failed").exists() and no_staging(tmp_path)


def test_the_run_reads_the_config_and_synonyms_it_recorded(tmp_path, monkeypatch, network, clock):
    """The config and synonyms are read once, into the bundle, and the run reads those copies: a
    change to the files during the run changes neither the bundle nor the run (F-6)."""
    synonyms = tmp_path / "synonyms.yaml"
    synonyms.write_text("synonyms:\n  - [coq, rocq]\n")
    monkeypatch.setattr(record, "SYNONYMS_PATH", synonyms)
    config = write_config(tmp_path, "xena")
    original = config.read_bytes()
    sources = Sources(xena_failures=0)

    def answer(request):
        synonyms.write_text("synonyms:\n  - [lean, mathlib]\n")
        config.write_text(original.decode().replace("    enabled: true\n", "    enabled: false\n"))
        return sources(request)

    network.answer = answer
    folder, data, meta = record_run(tmp_path, config, no_claude=True)
    assert (folder / "before" / "config" / "search_synonyms.yaml").read_text() == "synonyms:\n  - [coq, rocq]\n"
    assert (folder / "before" / "config" / "sources.yaml").read_bytes() == original
    assert json.loads((data / "search.json").read_text())["synonyms"] == [["coq", "rocq"]]
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == []


def test_a_config_with_a_user_part_is_refused_before_anything_runs(tmp_path, network):
    """A user name or password in a source's address is refused by the config check (F-2), so it
    can never be copied into a bundle."""
    config = tmp_path / "sources.yaml"
    config.write_text(write_config(tmp_path, "xena").read_text().replace(
        "https://xenaproject.wordpress.com/feed/", "https://reader:planted-pass@xenaproject.wordpress.com/feed/"))
    with pytest.raises(record.BundleError, match=r"url must not hold a user name or password") as e:
        record.record_run(tmp_path / "b", data_dir=tmp_path / "data", config_path=str(config), no_claude=True)
    assert "planted-pass" not in str(e.value) and not (tmp_path / "b").exists() and network.sent == []


# ---------- mismatches ----------

@pytest.fixture
def small(tmp_path, monkeypatch, network, clock):
    """A bundle with source retries (waits of 0 and 2 s), a request with a query (Hacker News over
    200 points), and Claude's judge and same-story requests on Anthropic."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=2)
    config = write_config(tmp_path, "xena", "hackernews-top")
    folder, _, meta = record_run(tmp_path, config, ClaudeApi())
    assert meta["claude"]["judged"] > 0 and meta["claude"]["same_story_checked"] > 0
    return folder


def change_prompt(folder):
    def change(ev):
        call = first(ev, "claude")
        body = json.loads((folder / "bodies" / call["request"]["body"]).read_bytes())
        body["messages"][0]["content"] = body["messages"][0]["content"].replace("<items>", "<items>\nx", 1)
        call["request"]["body"] = new_body(folder, json.dumps(body).encode())
    return change


def swap_checks(ev):
    a = ev.index(first(ev, "check", "fetch.source"))
    ev[a], ev[a + 1] = ev[a + 1], ev[a]


HN = "https://hn.algolia.com/api/v1/search_by_date?hitsPerPage&numericFilters&tags"
MISMATCHES = {
    "missing event": (lambda folder: lambda ev: ev.append(dict(ev[-1])),
                      ["the run ended with 1 recorded events left",
                       "expected: claude request POST https://api.anthropic.com/v1/messages",
                       "actual:   the end of the run"]),
    "extra request": (lambda folder: lambda ev: ev.pop(),
                      ["went past the end of the recording", "expected: the end of the recording",
                       "actual:   claude request POST https://api.anthropic.com/v1/messages"]),
    "changed header": (lambda folder: lambda ev: first(ev, "http")["request"]["headers"].update({"user-agent": "x"}),
                       ["header user-agent: expected 1 characters (sha256 ", "first difference at character 0",
                        f"expected: http request GET {HN}", f"actual:   http request GET {HN}"]),
    "changed JSON body": (change_prompt, ["body messages/0/content: expected ", "first difference at character 8",
                                          "actual:   claude request"]),
    "changed check name": (lambda folder: lambda ev: first(ev, "check", "fetch.source").update(name="fetch.other"),
                           ["check name: expected fetch.other, actual fetch.source",
                            'expected: check fetch.other {"source":"hackernews-top"}',
                            'actual:   check fetch.source {"source":"hackernews-top"}']),
    "changed check order": (lambda folder: swap_checks, ["check name: expected http.attempt, actual fetch.source"]),
    "changed check attributes": (lambda folder: lambda ev: first(ev, "check", "http.wait")["attrs"].update(wait=1.0),
                                 ["attribute wait: expected 1.0, actual 0.0"]),
    "changed wait": (lambda folder: lambda ev: [e for e in ev if e["event"] == "wait"][1].update(seconds=2.5),
                     ["wait: expected 2.5 s, actual 2.0 s", "expected: wait of 2.5 s", "actual:   wait of 2.0 s"]),
    "changed kind": (lambda folder: lambda ev: ev.remove(first(ev, "check", "http.wait")),
                     ["is not what the run did", "expected: wait of 0.0 s", 'actual:   check http.wait']),
}


@pytest.mark.parametrize("case", list(MISMATCHES))
def test_a_mismatch_stops_the_replay_showing_expected_and_actual(tmp_path, monkeypatch, network, small, case):
    change, shown = MISMATCHES[case]
    rewrite(small, change(small))
    with pytest.raises(record.ReplayFailure) as e:
        replay_clean(tmp_path, small, monkeypatch, network)
    for words in shown:
        assert words in str(e.value), str(e.value)
    assert "<items>" not in str(e.value) and "baif-news-bot" not in str(e.value)


FIELDS = {
    "method": ("http", lambda r: r.update(method="POST"), "method: expected POST, actual GET"),
    "address": ("http", lambda r: r.update(url=r["url"].replace("/v1/", "/v2/")),
                "endpoint: expected https://hn.algolia.com/api/v2/search_by_date, "
                "actual https://hn.algolia.com/api/v1/search_by_date"),
    "query value": ("hn", lambda r: r.update(url=r["url"].replace("hitsPerPage=200", "hitsPerPage=20")),
                    "query parameters differ: hitsPerPage"),
    "query pair": ("hn", lambda r: r.update(url=r["url"] + "&extra=1"), "query parameters differ: extra"),
    "Accept": ("http", lambda r: r["headers"].update(accept="text/html"), "header accept: expected 9 characters"),
    "a header that was absent": ("http", lambda r: r["headers"].update({"if-none-match": '"z"'}),
                                 "header if-none-match: expected present, actual absent"),
    "auth": ("http", lambda r: r.update(auth=["basic"]), 'auth: expected ["basic"], actual []'),
    "cookie": ("http", lambda r: r.update(cookie=True), "cookie: expected true, actual false"),
    "timeout": ("http", lambda r: r.update(timeout=19.5), "timeout: expected 19.5, actual 20"),
    "Claude address": ("claude", lambda r: r.update(url=r["url"].replace("/v1/", "/v2/")),
                       "endpoint: expected https://api.anthropic.com/v2/messages"),
    "Claude version header": ("claude", lambda r: r["headers"].update({"anthropic-version": "2000-01-01"}),
                              "header anthropic-version: expected 10 characters"),
    "Claude auth": ("claude", lambda r: r.update(auth=["api_key"]), 'auth: expected ["api_key"], actual ["bearer"]'),
    "Claude cookie": ("claude", lambda r: r.update(cookie=True), "cookie: expected true, actual false"),
    "Claude timeout": ("claude", lambda r: r.update(timeout=60.0), "timeout: expected 60.0, actual 120.0"),
}


@pytest.mark.parametrize("field", list(FIELDS))
def test_each_matched_request_field_is_compared(tmp_path, monkeypatch, network, small, field):
    where, change, words = FIELDS[field]

    def edit(ev):
        if where == "hn":
            change(next(e for e in ev if e["event"] == "http" and "algolia" in e["request"]["url"])["request"])
        else:
            change(first(ev, where)["request"])

    rewrite(small, edit)
    with pytest.raises(record.ReplayFailure) as e:
        replay_clean(tmp_path, small, monkeypatch, network)
    assert words in str(e.value), str(e.value)


def test_query_pairs_in_another_order_and_json_key_order_still_match(tmp_path, monkeypatch, network, small):
    """Query parameters are compared as pairs, order ignored; a JSON body as parsed, so key order
    and spacing do not count; a timeout as a number (20.0 is 20)."""
    def edit(ev):
        hn = next(e for e in ev if e["event"] == "http" and "algolia" in e["request"]["url"])["request"]
        base, query = hn["url"].split("?")
        hn["url"] = base + "?" + "&".join(reversed(query.split("&")))
        hn["timeout"] = 20.0
        call = first(ev, "claude")
        body = json.loads((small / "bodies" / call["request"]["body"]).read_bytes())
        call["request"]["body"] = new_body(small, json.dumps(dict(reversed(list(body.items()))), indent=3).encode())

    rewrite(small, edit)
    assert replay_clean(tmp_path, small, monkeypatch, network)[1] == []


def test_json_bodies_are_compared_with_exact_numbers_and_no_repeated_key():
    """The four counterexamples of the review (F-14), and the cases that must still match."""
    diff = record._body_difference
    assert diff(b'{"a":1.0}', b'{"a":1.0000000000000001}') is not None
    assert diff(b'{"a":1e400}', b'{"a":2e400}') is not None
    assert diff(b'{"a":1,"a":2}', b'{"a":2}') is not None
    assert diff(b'{"a":1}', b'{"a":1.0}') is not None  # an integer and a decimal differ
    assert diff(b'{"a":true}', b'{"a":1}') is not None
    assert diff(b'{"a":1.5,"b":[1,2]}', b'{ "b": [1, 2], "a": 1.50 }') is None
    request = {"method": "GET", "url": "https://e.org/a", "headers": {}, "auth": [], "cookie": False}
    assert record.request_difference(dict(request, timeout=20), dict(request, timeout=20.0)) is None
    assert record.request_difference(dict(request, timeout=20), dict(request, timeout=20.5)) is not None
    assert record._same_value(Decimal("1e400"), Decimal("1e400")) and not record._same_value(True, 1)


def test_the_same_address_rule_for_checkpoints_and_requests(tmp_path, monkeypatch, network, clock):
    """A configured address with its own query: parameters in another order match in the
    checkpoint as in the request, while two octets that are not UTF-8 (%FE, %FF) stay apart (F-17)."""
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena", urls={"xena": "https://xenaproject.wordpress.com/feed/?b=2&a=1&x=%FE"})
    folder, _, _ = record_run(tmp_path, config, no_claude=True)

    def edit(old, new):
        def change(ev):
            for e in ev:
                if e["event"] == "check" and "url" in e["attrs"]:
                    e["attrs"]["url"] = e["attrs"]["url"].replace(old, new)
                if e["event"] == "http":
                    e["request"]["url"] = e["request"]["url"].replace(old, new)
        return change

    reordered = clean_copy(tmp_path, folder)
    rewrite(reordered, edit("b=2&a=1", "a=1&b=2"))
    assert replay_clean(tmp_path, reordered, monkeypatch, network)[1] == []
    other = clean_copy(tmp_path, folder)
    rewrite(other, edit("%FE", "%FF"))
    with pytest.raises(record.ReplayFailure, match="attribute url: query parameters differ: x"):
        replay_clean(tmp_path, other, monkeypatch, network)


def test_replay_messages_never_show_a_prompt_or_a_topic(tmp_path, monkeypatch, network, clock, capsys):
    """A mismatch in a Zulip request (whose query holds a topic) or in a Claude prompt is reported
    by endpoint, parameter names, lengths and hashes: the planted texts reach neither stdout nor
    stderr (F-16)."""
    for name in ("ANTHROPIC_API_KEY", "ZULIP_EMAIL", "ZULIP_API_KEY"):
        monkeypatch.setenv(name, PLANTED[name])
    zulip = json.loads(fixture("lean-zulip.json"))
    for m in zulip["General announcements"]["messages"]:
        if m["subject"] == "Lean v4.37.0 released":  # a topic inside the look-back window
            m["subject"] = "PLANTED-TOPIC-SECRET-1234"
    xena = fixture("xena.xml").replace(b"<title>", b"<title>PLANTED-PROMPT-SECRET-5678 ")
    network.answer = Sources(xena_failures=0, zulip=zulip, xena_body=xena)
    config = write_config(tmp_path, "xena", "lean-zulip")
    folder, _, meta = record_run(tmp_path, config, ClaudeApi(), now=datetime(2026, 11, 25, tzinfo=timezone.utc))
    ev = events(folder)
    topic_requests = [e for e in ev if e["event"] == "http"
                      and "PLANTED-TOPIC" in json.dumps(parse_qs(urlsplit(e["request"]["url"]).query))]
    assert topic_requests and meta["claude"]["judged"] > 0

    def zulip_topic(ev):
        for e in ev:
            if e["event"] == "http" and "zulipchat" in e["request"]["url"] and "PLANTED-TOPIC" in \
                    json.dumps(parse_qs(urlsplit(e["request"]["url"]).query)):
                e["request"]["url"] = e["request"]["url"].replace("SECRET-1234", "SECRET-1235")
                return

    def prompt(copy):
        def change(ev):
            call = first(ev, "claude")
            body = (copy / "bodies" / call["request"]["body"]).read_bytes()
            assert b"PLANTED-PROMPT-SECRET-5678" in body
            call["request"]["body"] = new_body(copy, body.replace(b"SECRET-5678", b"SECRET-5679"))
        return change

    for change, words in ((lambda copy: zulip_topic, "query parameters differ: narrow"),
                          (prompt, "body messages/0/content")):
        copy = clean_copy(tmp_path, folder)
        rewrite(copy, change(copy))
        capsys.readouterr()
        assert run_module.main(["--replay", str(copy)]) == 1
        out = capsys.readouterr()
        assert words in out.err
        assert "PLANTED" not in out.out + out.err


# ---------- the bundle and the comparison afterwards ----------

def test_the_bundle_holds_the_inputs_and_the_produced_files(tmp_path, monkeypatch, network, clock):
    """before/ holds every managed file as it was (and names the absent ones), the config,
    synonyms and schema; each body is stored once, as exact bytes, under its sha256; produced.json
    has every managed file after the run."""
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    data = tmp_path / "data"
    (data / "archive").mkdir(parents=True)
    (data / "archive" / "2026-10.json").write_text('{"version": 1, "month": "2026-10", "items": []}\n')
    (data / "seen.json").write_text('{"ids": {}}\n')
    folder, data, _ = record_run(tmp_path, config, no_claude=True, data=data)
    before = files(folder / "before")
    assert before["data/archive/2026-10.json"] == b'{"version": 1, "month": "2026-10", "items": []}\n'
    assert before["data/seen.json"] == b'{"ids": {}}\n' and "data/news.json" not in before
    assert before["config/sources.yaml"] == config.read_bytes()
    assert set(before) >= {"config/search_synonyms.yaml", "schema/news.schema.json"}
    info = json.loads((folder / "bundle.json").read_text())
    assert info["before"]["absent"] == ["http_cache.json", "news.json", "hidden.json", "search.json", "meta.json",
                                        "feed.xml"]
    assert set(info["before"]["files"]) == {"archive/2026-10.json", "seen.json"}
    assert info["before"]["inputs"] == {name: {"size": len(before[name]), "sha256": record._sha256(before[name])}
                                        for name in ("config/sources.yaml", "config/search_synonyms.yaml",
                                                     "schema/news.schema.json")}
    assert info["start"] == "2026-11-23T03:17:00Z" and info["flags"] == {
        "no_claude": True, "ignore_schedule": False, "config": str(config)}
    assert set(info["versions"]) >= {"python", "requests", "feedparser", "anthropic", "httpx2"}
    bodies = files(folder / "bodies")
    assert all(record._sha256(data_) == name for name, data_ in bodies.items())
    xena = [e for e in events(folder) if e["event"] == "http"][0]
    assert bodies[xena["outcome"]["reply"]["body"]] == fixture("xena.xml")
    produced = json.loads((folder / "produced.json").read_text())["files"]
    assert set(produced) == set(record.FIXED_FILES) | {"archive/2026-10.json", "archive/2026-11.json"}
    for name, entry in produced.items():
        assert entry == {"size": len((data / name).read_bytes()), "sha256": record._sha256((data / name).read_bytes())}
    assert produced["meta.json"]["sha256"] in bodies  # kept for the comparison without elapsed times


def test_the_comparison_finds_missing_extra_and_changed_files(tmp_path, monkeypatch, network, small):
    out, problems = replay_clean(tmp_path, small, monkeypatch, network)
    assert problems == []
    bundle = record.load_bundle(out.parent)
    (out / "news.json").write_bytes((out / "news.json").read_bytes() + b" ")
    (out / "feed.xml").unlink()
    (out / "archive" / "1999-01.json").write_text("{}")
    meta = json.loads((out / "meta.json").read_text())
    meta["duration_seconds"], meta["claude"]["seconds"] = 12345.6, 99.9  # elapsed times may differ
    (out / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n")
    produced = bundle.produced["files"]
    size = produced["news.json"]["size"]
    assert record.compare_produced(bundle, out) == [
        "archive/1999-01.json: extra (the recorded run left no such file)",
        f"feed.xml: missing (the recorded run wrote {produced['feed.xml']['size']} bytes)",
        f"news.json: expected {size} bytes (sha256 {produced['news.json']['sha256'][:12]}), actual {size + 1} bytes "
        f"(sha256 {record._sha256((out / 'news.json').read_bytes())[:12]})",
    ]
    meta["counts"]["new_kept"] += 1
    (out / "meta.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False) + "\n")
    assert record.compare_produced(bundle, out)[2].startswith(
        "meta.json differs beyond its elapsed times: counts/new_kept: expected integer")


@pytest.mark.parametrize("damage,words", [
    (lambda text: text + " ", "meta.json (written) is not written as the run writes it"),
    (lambda text: text.replace("\n", "\r\n"), "meta.json (written) is not written as the run writes it"),
    (lambda text: text.replace('{\n "version": 1,', '{\n "version": 1,\n "version": 1,', 1),
     "meta.json (written) is not strict JSON"),
    (lambda text: re.sub(r'"duration_seconds": [0-9.]+', '"duration_seconds": "fast"', text),
     "meta.json duration_seconds (written) is not a number"),
])
def test_meta_json_differs_only_in_its_two_elapsed_numbers(tmp_path, monkeypatch, network, small, damage, words):
    """Bytes outside the elapsed values count: a trailing space, CRLF line ends, a repeated key, an
    elapsed time that is not a number (F-11)."""
    out, problems = replay_clean(tmp_path, small, monkeypatch, network)
    assert problems == []
    (out / "meta.json").write_text(damage((out / "meta.json").read_text()), newline="")
    assert record.compare_produced(record.load_bundle(out.parent), out) == [words]


MALFORMED = {
    "events.jsonl missing": (lambda f: (f / "events.jsonl").unlink(), "events.jsonl is missing"),
    "produced.json missing": (lambda f: (f / "produced.json").unlink(), "produced.json is missing"),
    "truncated event": (lambda f: ((f / "events.jsonl").write_text((f / "events.jsonl").read_text()[:-20] + "\n"),
                                   reseal(f)), "events.jsonl line "),
    "start not a time": (lambda f: edit_info(f, lambda i: i.update(start="yesterday")), "start is not a time"),
    "a setting not text": (lambda f: edit_info(f, lambda i: i["settings"].update(CLAUDE_MODEL=5)),
                           "settings are malformed"),
    "credential state": (lambda f: edit_info(f, lambda i: i["credentials"].update(GITHUB_TOKEN="maybe")),
                         "credentials are malformed"),
    "unfinished run": (lambda f: edit_info(f, lambda i: i.update(run_finished=False)), "did not finish"),
    "body reference outside": (lambda f: rewrite(f, lambda ev: first(ev, "claude")["request"].update(
        body="../../outside")), "the request's body is not a sha256"),
    "damaged body": (lambda f: (f / "bodies" / first(events(f), "claude")["outcome"]["reply"]["body"]).write_bytes(b"{}"),
                     "does not match its sha256"),
    "linked body": (lambda f: _link_body(f), "cannot be read (a link"),
    "extra file in before/data": (lambda f: ((f / "before" / "data").mkdir(exist_ok=True),
                                             (f / "before" / "data" / "notes.txt").write_text("x")),
                                  "before/data/ does not hold exactly the files bundle.json lists"),
    "link in before/data": (lambda f: ((f / "before" / "data").mkdir(exist_ok=True),
                                       (f / "before" / "data" / "seen.json").symlink_to(f / "bundle.json")),
                            "before/data/ does not hold exactly the files bundle.json lists"),
    "linked config": (lambda f: ((f / "before" / "config" / "sources.yaml").unlink(),
                                 (f / "before" / "config" / "sources.yaml").symlink_to(CONFIG_PATH)),
                      "before/config/sources.yaml cannot be read (a link"),
    "another schema": (lambda f: (f / "before" / "schema" / "news.schema.json").write_text("{}"),
                       "before/schema/news.schema.json does not match bundle.json"),
    "recorded with another schema": (lambda f: _other_schema(f), "the schema differs from the one recorded"),
    "swapped synonyms": (lambda f: (f / "before" / "config" / "search_synonyms.yaml").write_text("synonyms: []\n"),
                         "before/config/search_synonyms.yaml does not match bundle.json"),
    "start_wall too large": (lambda f: edit_info(f, lambda i: i.update(start_wall=10 ** 400)),
                             "start_wall is not a number"),
    "start far east of UTC": (lambda f: edit_info(f, lambda i: i.update(start="0001-01-01T00:00:00+14:00")),
                              "start is not a time"),
    "a lone surrogate in a setting": (lambda f: edit_info(f, lambda i: i["settings"].update(CLAUDE_MODEL="\ud800")),
                                      "settings are malformed"),
    "a 503 with a body": (lambda f: rewrite(f, lambda ev: next(
        e for e in ev if e["event"] == "http" and e["outcome"].get("reply", {}).get("status") == 503)["outcome"]["reply"]
        .update(body=first(ev, "claude")["request"]["body"])), "a reply of 400 or more has a body"),
    "a reply without a body field": (lambda f: rewrite(f, lambda ev: next(
        e for e in ev if e["event"] == "http" and e["outcome"].get("reply", {}).get("status") == 503)["outcome"]["reply"]
        .pop("body")), "reply is malformed"),
    "an interval ending before it starts": (lambda f: rewrite(f, lambda ev: first(ev, "http").update(t0=10, t1=0)),
                                            "t0 and t1"),
    "a reply to a request not prepared": (lambda f: rewrite(f, lambda ev: next(
        e for e in ev if e["event"] == "http" and "reply" in e["outcome"])["request"].update(prepared=False)),
        "a reply to a request that was not prepared"),
    "a file both present and absent": (lambda f: edit_info(f, lambda i: i["before"]["files"].update(
        {"news.json": {"size": 0, "sha256": record._sha256(b"")}})), "do not each name every managed file once"),
    "recorded meta.json not a run's": (lambda f: _bad_meta(f), "meta.json duration_seconds (recorded) is not a number"),
    "a file that cannot be read": (lambda f: _unreadable(f), "events.jsonl cannot be read"),
    "no final line break": (lambda f: ((f / "events.jsonl").write_text((f / "events.jsonl").read_text()[:-1]),
                                       reseal(f)), "events.jsonl does not end with a line break"),
}


def _other_schema(folder: Path) -> None:
    """A bundle, consistent in itself, recorded with a schema other than the code's."""
    (folder / "before" / "schema" / "news.schema.json").write_text("{}")
    edit_info(folder, lambda i: i["before"]["inputs"].update({"schema/news.schema.json": {
        "size": 2, "sha256": record._sha256(b"{}")}}))


def _bad_meta(folder: Path) -> None:
    """produced.json's meta.json replaced, consistently, by one whose elapsed time is text."""
    produced = json.loads((folder / "produced.json").read_text())
    meta = json.loads((folder / "bodies" / produced["files"]["meta.json"]["sha256"]).read_text())
    meta["duration_seconds"] = "fast"
    data = (json.dumps(meta, ensure_ascii=False, indent=1) + "\n").encode()
    produced["files"]["meta.json"] = {"size": len(data), "sha256": new_body(folder, data)}
    (folder / "produced.json").write_text(json.dumps(produced, indent=1) + "\n")
    reseal(folder)


_REAL_OPEN = os.open


def _unreadable(folder: Path) -> None:
    """events.jsonl that cannot be read (as for a file without permission, whoever runs the test)."""
    def refusing(path, *args, **kwargs):
        if str(path).endswith("events.jsonl") and str(path).startswith(str(folder)):
            raise PermissionError(13, "Permission denied")
        return _REAL_OPEN(path, *args, **kwargs)

    _UNREADABLE.append(refusing)


_UNREADABLE: list = []


def _link_body(folder: Path) -> None:
    ref = first(events(folder), "claude")["outcome"]["reply"]["body"]
    target = folder.parent / "body-elsewhere"
    target.write_bytes((folder / "bodies" / ref).read_bytes())
    (folder / "bodies" / ref).unlink()
    (folder / "bodies" / ref).symlink_to(target)


@pytest.mark.parametrize("case", list(MALFORMED))
def test_a_malformed_bundle_exits_2_and_changes_nothing(tmp_path, monkeypatch, network, small, capsys, case):
    """Every part of a bundle is checked before anything changes: a damaged one exits with 2,
    names the file (and line), leaves the environment as it was and writes no replay folder
    (F-5, F-12)."""
    damage, words = MALFORMED[case]
    copy = clean_copy(tmp_path, small)
    _UNREADABLE.clear()
    damage(copy)
    for refusing in _UNREADABLE:
        monkeypatch.setattr(os, "open", refusing)
    monkeypatch.setenv("CLAUDE_MODEL", "mine")
    before = dict(os.environ)
    capsys.readouterr()
    assert run_module.main(["--replay", str(copy)]) == 2
    assert words in capsys.readouterr().err
    assert dict(os.environ) == before and not (copy / "replay").exists()


def test_a_line_separator_inside_an_event_is_not_a_line_break(tmp_path, monkeypatch, network, small):
    """Only "\\n" ends an event's line: a reply header holding U+2028, written as it is (another
    backend may), still reads as one event (F-12)."""
    copy = clean_copy(tmp_path, small)
    ev = events(copy)
    first(ev, "http")["outcome"]["reply"]["headers"]["x-note"] = "one\u2028two\u0085three"
    (copy / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ev), encoding="utf-8")
    reseal(copy)
    assert run_module.main(["--replay", str(copy)]) == 0


def test_a_bundle_where_no_replay_folder_can_be_made_exits_2(tmp_path, monkeypatch, network, small, capsys):
    """A read-only copy (here the refusal is made directly: root may write anywhere) exits 2."""
    copy = clean_copy(tmp_path, small)
    real_mkdir = os.mkdir

    def read_only(path, *args, **kwargs):
        if Path(path).parent == copy:
            raise PermissionError(13, "Permission denied")
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", read_only)
    assert run_module.main(["--replay", str(copy)]) == 2
    assert "cannot make a replay folder in the bundle" in capsys.readouterr().err


class _Capture(requests.adapters.BaseAdapter):
    """Keeps what each send receives: the request and the arguments."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append((request.method, request.url, dict(request.headers), request.body, kwargs))
        raw = FakeRaw([b"ok"])
        raw.status, raw.headers = 200, urllib3.HTTPHeaderDict({})
        return requests.adapters.HTTPAdapter().build_response(request, raw)

    def close(self):
        pass


def test_an_attempt_sends_what_session_get_sent(monkeypatch, clock):
    """`_attempt` now prepares the request itself and sends it with the session's settings: with
    or without a recording, the transport gets the same request and the same arguments (stream,
    timeout, verify, cert, proxies) as `session.get` gave it before (F-7)."""
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.org:3128")

    def session():
        s, adapter = requests.Session(), _Capture()
        s.headers["User-Agent"] = net.USER_AGENT
        s.mount("https://", adapter)
        return s, adapter

    s1, before = session()
    s1.get("https://e.org/feed", params={"q": "a b"}, headers={"If-None-Match": '"x"'}, auth=("u", "p"), timeout=7.5,
           stream=True)
    s2, after = session()
    net.HttpClient({}, session=s2)._attempt("https://e.org/feed", {"q": "a b"}, {"If-None-Match": '"x"'}, ("u", "p"),
                                            20, clock.now, 7.5)
    assert before.calls == after.calls and before.calls[0][4]["proxies"]


def test_replay_writes_into_a_fresh_folder_and_never_removes_one(tmp_path, monkeypatch, network, small):
    """An existing replay folder is never reused or removed: the next replay writes into replay-2
    (F-1)."""
    copy = clean_copy(tmp_path, small)
    (copy / "replay").mkdir()
    (copy / "replay" / "notes.txt").write_text("do not delete")
    out, problems = record.replay(copy, log=lambda s: None)
    assert out == copy / "replay-2" and problems == []
    assert files(copy / "replay") == {"notes.txt": b"do not delete"}
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o700


def test_a_replay_leaves_the_environment_and_the_clock_as_it_found_them(tmp_path, monkeypatch, network, small):
    monkeypatch.setenv("CLAUDE_MODEL", "mine")
    before = (util.clock, util.sleep, util.wall_clock, util.jitter)
    env = dict(os.environ)
    record.replay(small, log=lambda s: None)
    assert (util.clock, util.sleep, util.wall_clock, util.jitter) == before and util.session() is None
    assert dict(os.environ) == env


# ---------- the command line ----------

def test_command_line_records_and_replays(tmp_path, monkeypatch, network, capsys):
    network.answer = Sources()
    config = write_config(tmp_path, "xena")
    bundle, data = tmp_path / "bundle", tmp_path / "data"
    assert run_module.main(["--record", str(bundle), "--no-claude", "--config", str(config), "--data-dir", str(data)]) == 0
    assert (data / "news.json").exists() and (bundle / record.COMPLETE).exists()
    # A recording that cannot be made exits with 3: the run did not start (D57).
    assert run_module.main(["--record", str(bundle), "--no-claude", "--config", str(config), "--data-dir", str(data)]) == 3
    assert "already exists" in capsys.readouterr().err
    clean = tmp_path / "clean"
    shutil.copytree(bundle, clean)
    assert run_module.main(["--replay", str(clean)]) == 0
    assert "files match the recording" in capsys.readouterr().out
    rewrite(clean, lambda ev: first(ev, "wait").update(seconds=1.0))
    assert run_module.main(["--replay", str(clean)]) == 1
    assert "wait: expected 1.0 s, actual 0.0 s" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [["--no-claude"], ["--data-dir", "d"], ["--config", "c"], ["--record", "r"]])
def test_replay_takes_no_other_flags(extra, capsys):
    with pytest.raises(SystemExit) as e:
        run_module.main(["--replay", "b", *extra])
    assert e.value.code == 2 and "give it alone" in capsys.readouterr().err


def test_checkpoints_are_listed_in_the_lean_spec():
    spec = (CONFIG_PATH.parent.parent / "docs" / "LEAN_BACKEND.md").read_text(encoding="utf-8")
    assert all(f"`{name}`" in spec for name in CHECKPOINTS)


# ---------- feedparser's date without a year ----------

YEARLESS = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>'
            b'<entry><id>https://e.org/a</id><title>A post</title><link href="https://e.org/a"/>'
            b'<updated>--11-05</updated></entry></feed>')


def test_a_date_without_a_year_takes_the_year_of_the_run_start():
    """feedparser fills in a missing year from the clock; it is fixed at the run's start (here
    2031), so the same reply gives the same date on any day, and in a replay."""
    src = load_config().source("xena")
    start = datetime(2031, 12, 1, tzinfo=timezone.utc)
    assert [i["published"] for i in feed.parse(src, YEARLESS, start)] == ["2031-11-05T00:00:00Z"]
    later = datetime(2032, 12, 1, tzinfo=timezone.utc)
    assert [i["published"] for i in feed.parse(src, YEARLESS, later)] == ["2032-11-05T00:00:00Z"]
    real = feed._feedparser_iso8601.time
    with feed.dates_at(start):
        assert feed._feedparser_iso8601.time.gmtime().tm_year == 2031
        assert feed._feedparser_iso8601.time.gmtime(0).tm_year == 1970
    assert feed._feedparser_iso8601.time is real


def test_overlapping_parses_put_feedparsers_clock_back(tmp_path):
    """Two parses at once, the second entering while the first holds the fixed clock and leaving
    after it: every parse holds one lock, so the second waits, each sees its own year, and the
    real clock is back at the end (F-18)."""
    real = feed._feedparser_iso8601.time
    a_inside, b_inside, years = threading.Event(), threading.Event(), {}

    def a():
        with feed.dates_at(datetime(2031, 1, 1, tzinfo=timezone.utc)):
            a_inside.set()
            b_inside.wait(0.5)  # without the lock, B enters here, and leaves after A
            years["a"] = feed._feedparser_iso8601.time.gmtime().tm_year

    def b():
        a_inside.wait(5)
        with feed.dates_at(datetime(2032, 1, 1, tzinfo=timezone.utc)):
            b_inside.set()
            time_ = feed._feedparser_iso8601.time
            years["b"] = time_.gmtime().tm_year
            threading.Event().wait(0.2)

    threads = [threading.Thread(target=a), threading.Thread(target=b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert years == {"a": 2031, "b": 2032} and feed._feedparser_iso8601.time is real


def test_a_run_fixes_the_year_at_its_start(tmp_path, monkeypatch, network, clock):
    """Through a whole recorded run and its replay: the feed's item is dated in the run's year."""
    network.answer = lambda request: (200, {}, YEARLESS)
    config = write_config(tmp_path, "xena")
    start = datetime(2031, 12, 1, tzinfo=timezone.utc)
    folder, data, _ = record_run(tmp_path, config, no_claude=True, now=start)
    assert json.loads((data / "archive" / "2031-11.json").read_text())["items"][0]["published"] == "2031-11-05T00:00:00Z"
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and (out / "archive" / "2031-11.json").exists()


# ---------- round 2 of the review ----------

class _Hops(BaseHTTPRequestHandler):
    """/start redirects to /end and sets a cookie that /end replaces; /end echoes the first value
    (and a short cookie's value) in a header."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/end")
            self.send_header("Set-Cookie", "s=first-hop-value-0123; Path=/")
            self.send_header("Set-Cookie", "t=abc123; Path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = fixture("xena.xml")
        self.send_response(200)
        self.send_header("Set-Cookie", "s=second-hop-value-0123; Path=/")
        self.send_header("X-Echo", _Hops.echo)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.parametrize("echo,kept", [("first-hop-value-0123", False), ("abc123", True)])
def test_a_cookie_set_on_a_redirect_hop_is_searched_for(tmp_path, monkeypatch, loopback, clock, echo, kept):
    """A cookie a redirect sets and the next hop replaces is in neither the final jar nor the final
    headers, but every hop gives its cookie values to the final search: echoed in a kept header,
    it keeps the bundle from being published. A cookie value under 8 characters is not searched
    for (Jin's ruling: it would match ordinary text) (C2-F-2)."""
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    _Hops.echo = echo
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hops)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        config = write_config(tmp_path, "xena", urls={"xena": f"http://127.0.0.1:{server.server_address[1]}/start"})
        if kept:
            folder, _, _ = record_run(tmp_path, config, no_claude=True, name="b")
            assert b"abc123" in (folder / "events.jsonl").read_bytes()
        else:
            with pytest.raises(record.BundleError, match="a cookie value in events.jsonl"):
                record_run(tmp_path, config, no_claude=True, name="b")
            assert not (tmp_path / "b").exists()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("echo", ["ghp_echoed%2ftoken%3d0123", "%67%68%70%5f%65%63%68%6f%65%64%2f%74%6f%6b%65%6e%3d%30%31%32%33"],
                         ids=["mixed case", "every character encoded"])
def test_a_credential_in_any_percent_encoding_is_found(tmp_path, monkeypatch, network, clock, echo):
    """The search also reads each file percent-decoded, so another encoding of a credential (lower
    case, or every character encoded) is found too (K2-F-2)."""
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_echoed/token=0123")
    network.answer = lambda request: (200, {"ETag": '"r1"', "X-Echo": echo}, fixture("lean4-releases.json"))
    with pytest.raises(record.BundleError, match="GITHUB_TOKEN in events.jsonl"):
        record_run(tmp_path, write_config(tmp_path, "lean4-releases"), no_claude=True, name="b")
    assert not (tmp_path / "b").exists()


def test_a_bundle_is_never_inside_the_code_checkout(tmp_path, network):
    """The code checkout holds data-branch/, which the hourly job commits whole, and is itself a
    git checkout: a bundle may lie in neither, whatever --data-dir names (C2-F-3)."""
    config = write_config(tmp_path, "xena")
    for folder in (ROOT / "data-branch" / "capture", ROOT / "capture", ROOT / "news" / "capture"):
        with pytest.raises(record.BundleError, match="refused"):
            record.record_run(folder, data_dir=tmp_path / "data", config_path=str(config), no_claude=True)
        assert not folder.exists()


def test_a_matching_replay_shows_no_server_text(tmp_path, monkeypatch, network, clock, capsys):
    """The replay command shows only counts of the replayed run's own log and errors: a reply's
    text, quoted in a warning, and a parser's traceback reach neither stdout nor stderr, unless
    --diagnostics asks for them (C2-F-4)."""
    sources = Sources(xena_failures=0, xena_body=xena_quoting("PLANTED-SERVER-TEXT"))

    def answer(request):
        if urlsplit(request.url).hostname == "huggingface.co":
            return 200, {}, b"[null]"  # a row the parser cannot read: an unexpected error, with a traceback
        return sources(request)

    network.answer = answer
    folder, _, meta = record_run(tmp_path, write_config(tmp_path, "xena", "hf-daily-papers"), no_claude=True)
    assert {s["id"]: s["status"] for s in meta["sources"]} == {"xena": "ok", "hf-daily-papers": "error"}
    capsys.readouterr()
    assert run_module.main(["--replay", str(clean_copy(tmp_path, folder))]) == 0
    out = capsys.readouterr()
    assert "PLANTED" not in out.out + out.err and "Traceback" not in out.out + out.err
    assert "lines of errors, not shown" in out.out and "files match the recording" in out.out
    logged = int(re.search(r"wrote (\d+) log lines", out.out)[1])
    assert run_module.main(["--replay", str(clean_copy(tmp_path, folder)), "--diagnostics"]) == 0
    out = capsys.readouterr()
    assert "PLANTED-SERVER-TEXT" in out.out and "Traceback" in out.out
    assert len(out.out.splitlines()) == logged + 1  # each line of the traceback was counted


def test_free_text_attributes_and_body_numbers_are_not_shown(tmp_path, monkeypatch, network, small):
    """A checkpoint's free text (a Hacker News phrase) and a number in a request body are shown by
    kind, length and hash only (C2-F-4, K2-F-4)."""
    copy = clean_copy(tmp_path, small)

    def change(ev):
        call = first(ev, "claude")
        body = json.loads((copy / "bodies" / call["request"]["body"]).read_bytes())
        body["max_tokens"] = 987654
        call["request"]["body"] = new_body(copy, json.dumps(body).encode())

    rewrite(copy, change)
    with pytest.raises(record.ReplayFailure) as e:
        replay_clean(tmp_path, copy, monkeypatch, network)
    assert "body max_tokens: expected integer (sha256 " in str(e.value)
    assert "987654" not in str(e.value) and "16000" not in str(e.value)
    assert record._safe_attrs({"source": "hackernews", "phrase": "PLANTED phrase", "url": "https://e.org/a?q=x"}) == \
        '{"phrase":"a string of 14 characters (sha256 %s)","source":"hackernews","url":"https://e.org/a?q"}' % \
        record._hash_text("PLANTED phrase")


def test_a_linked_managed_file_is_refused_when_recording(tmp_path, network):
    """A managed file (or the archive folder) that is a link is refused, so the bundle never holds
    another file's bytes (C2-F-5)."""
    config = write_config(tmp_path, "xena")
    elsewhere = tmp_path / "elsewhere.xml"
    elsewhere.write_text("not the data")
    for name in ("feed.xml", "archive"):
        data = tmp_path / f"data-{name}"
        data.mkdir()
        (data / name).symlink_to(elsewhere if name == "feed.xml" else tmp_path)
        with pytest.raises(record.BundleError, match="is a link or not a regular file"):
            record.record_run(tmp_path / f"b-{name}", data_dir=data, config_path=str(config), no_claude=True)
        assert not (tmp_path / f"b-{name}").exists()


def test_a_replay_uses_the_bytes_it_checked(tmp_path, monkeypatch, network, small):
    """The bundle's files are read once, checked, and those bytes are used: replacing the config,
    the synonyms and the schema after the check changes nothing (C2-F-5)."""
    copy = clean_copy(tmp_path, small)
    real = record.load_bundle

    def checked_then_replaced(folder):
        bundle = real(folder)
        (folder / "before" / "config" / "sources.yaml").write_text("sources: []\n")
        (folder / "before" / "config" / "search_synonyms.yaml").write_text("synonyms: []\n")
        (folder / "before" / "schema" / "news.schema.json").write_text("{}")
        return bundle

    monkeypatch.setattr(record, "load_bundle", checked_then_replaced)
    out, problems = record.replay(copy, log=lambda s: None)
    assert problems == []


def test_the_run_validates_with_the_schema_in_its_bundle(tmp_path, monkeypatch, network, clock):
    """Both validators of a recorded run read the schema copy in the bundle: the schema file
    changing after it was copied changes neither the run nor the bundle (C2-F-6)."""
    schema = tmp_path / "news.schema.json"
    original = record.store.SCHEMA_PATH.read_bytes()
    schema.write_bytes(original)
    monkeypatch.setattr(record.store, "SCHEMA_PATH", schema)
    real = record._capture_inputs

    def capture_then_break(*args, **kwargs):
        before = real(*args, **kwargs)
        schema.write_text('{"$schema": "https://json-schema.org/draft/2020-12/schema", "$defs": {}, "type": "string"}')
        return before

    monkeypatch.setattr(record, "_capture_inputs", capture_then_break)
    network.answer = Sources(xena_failures=0)
    folder, data, meta = record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True)
    assert meta["sources"][0]["status"] == "ok" and (folder / "before" / "schema" / "news.schema.json").read_bytes() == original
    schema.write_bytes(original)
    assert replay_clean(tmp_path, folder, monkeypatch, network)[1] == []


def test_recorder_time_does_not_move_a_retry_after_date(tmp_path, monkeypatch, network):
    """A Retry-After given as a date 61 s ahead ends the call (over 60 s) in a plain run. Recorded,
    with 2 s spent storing a body before it, the physical wall clock would give 59 s and a retry;
    the recorded run's wall clock leaves out the recorder's time, so it ends the call too (C2-F-7)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    config = write_config(tmp_path, "xena")
    real_put = record._Bodies.put

    def once(recorded: bool):
        with monkeypatch.context() as m:
            c = fresh_clock(m)
            network.answer = Sources(xena_failures=0)
            date = formatdate(c.wall_start + 61, usegmt=True)
            api = ClaudeApi([api_error(429, {"retry-after": date})])
            if not recorded:
                real_client = claude.make_client

                def with_mock(route, **kwargs):
                    kwargs.setdefault("http_client", claude.HttpClient(transport=httpx2.MockTransport(api)))
                    return real_client(route, **kwargs)

                m.setattr(claude, "make_client", with_mock)
                meta = run_module.run(load_config(config), data_dir=tmp_path / "plain", now=NOW, log=lambda s: None)
                return meta, api, tmp_path / "plain"

            def slow_put(self, data):
                ref = real_put(self, data)
                if data == fixture("xena.xml"):
                    c.advance(2.0)
                return ref

            m.setattr(record._Bodies, "put", slow_put)
            _, data, meta = record_run(tmp_path, config, api, data=tmp_path / "recorded")
            return meta, api, data

    (plain, plain_api, plain_dir), (recorded, recorded_api, recorded_dir) = once(False), once(True)
    assert len(plain_api.sent) == len(recorded_api.sent) == 1  # the 429; nothing judged, so no same-story check
    assert plain["claude"]["errors"][0].startswith("time budget used up (items:")
    assert recorded["claude"]["errors"] == plain["claude"]["errors"]
    assert files(plain_dir) == files(recorded_dir)


@pytest.mark.usefixtures("cookies_kept")
def test_cookie_expiry_follows_the_recorded_jar_second(tmp_path, monkeypatch, feed_server, clock):
    """A cookie for one second, then 5 s spent storing a body (the recorder's time, no wait of the
    run): the jar, reading the physical clock, no longer sends it. The replay judges expiry at the
    second each request's jar used, so it agrees (C2-F-8)."""
    fake_time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    fake_time.time = clock.wall_clock
    monkeypatch.setattr(http.cookiejar, "time", fake_time)
    real_put = record._Bodies.put

    def slow_put(self, data):
        ref = real_put(self, data)
        clock.advance(5.0)
        return ref

    monkeypatch.setattr(record._Bodies, "put", slow_put)
    config = write_config(tmp_path, "xena", "lean-blog",
                          urls={"lean-blog": f"{feed_server}/a-short", "xena": f"{feed_server}/b"})
    folder, data, _ = record_run(tmp_path, config, no_claude=True)
    assert _Feeds.cookies == [None, None]
    http_events = [e for e in events(folder) if e["event"] == "http"]
    assert [e["request"]["cookie"] for e in http_events] == [False, False]
    assert http_events[1]["cookie_clock"] >= http_events[0]["cookies"][0]["expires"]
    monkeypatch.setattr(record._Bodies, "put", real_put)
    assert replay_clean(tmp_path, folder, monkeypatch)[1] == []


def test_a_replay_that_cannot_prepare_a_request_is_not_served_a_reply(tmp_path, monkeypatch, network, small):
    """A request the replaying backend fails to prepare matches only a recorded preparation
    failure: no recorded reply is served for it (C2-F-10)."""
    def broken(self, *args, **kwargs):
        raise requests.exceptions.InvalidURL("broken builder")

    monkeypatch.setattr(net.HttpClient, "prepare", broken)
    with pytest.raises(record.ReplayFailure, match="preparation: expected prepared, actual not prepared"):
        replay_clean(tmp_path, small, monkeypatch, network)


def test_a_status_up_to_999_round_trips(tmp_path, monkeypatch, network, clock):
    """Python's HTTP reader accepts any three-digit status; the bundle keeps such a reply and the
    replay fails the attempt the same way (C2-F-11)."""
    network.answer = lambda request: (999, {}, b"")
    folder, data, meta = record_run(tmp_path, write_config(tmp_path, "xena"), no_claude=True)
    assert meta["sources"][0]["error"] == "HTTP 999 from https://xenaproject.wordpress.com/feed/"
    assert first(events(folder), "http")["outcome"]["reply"]["status"] == 999
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == [] and without_meta(files(out)) == without_meta(files(data))


def test_the_comparison_checks_sizes_too(tmp_path, monkeypatch, network, small):
    """A manifest whose size disagrees with its sha256 is not taken as a match (C2-F-12)."""
    out, problems = replay_clean(tmp_path, small, monkeypatch, network)
    bundle = record.load_bundle(out.parent)
    bundle.produced["files"]["news.json"]["size"] += 1
    assert [p for p in record.compare_produced(bundle, out) if p.startswith("news.json")]


def test_one_run_per_process(tmp_path, monkeypatch, network, clock, small):
    """While a recording runs, an ordinary run, one from the command line, a replay and an export in
    another thread are refused before they change anything: no environment, though it holds a key to
    set aside, no network guard, no events added (C2-F-14)."""
    sources = Sources(xena_failures=0)
    inside, release, outcome = threading.Event(), threading.Event(), {}

    def answer(request):
        inside.set()
        release.wait(10)
        return sources(request)

    network.answer = answer
    config = write_config(tmp_path, "xena")
    worker = threading.Thread(target=lambda: outcome.update(meta=record_run(tmp_path, config, no_claude=True,
                                                                              name="first")))
    worker.start()
    assert inside.wait(10)
    monkeypatch.setenv("GITHUB_TOKEN", "planted\nkey")
    env, connect = dict(os.environ), socket.socket.connect
    try:
        with pytest.raises(RuntimeError, match="another run, recording or replay is already in progress"):
            run_module.run(load_config(config), data_dir=tmp_path / "other", now=NOW, use_claude=False,
                           log=lambda s: None)
        with pytest.raises(RuntimeError, match="another run, recording or replay is already in progress"):
            run_module.main(["--data-dir", str(tmp_path / "other"), "--config", str(config)])
        assert run_module.main(["--record", str(tmp_path / "third"), "--data-dir", str(tmp_path / "other"), "--config",
                                str(config)]) == record.RERUN_WITHOUT_RECORDING
        with pytest.raises(record.BundleError, match="another run, recording or replay is already in progress"):
            record.replay(clean_copy(tmp_path, small), log=lambda s: None)
        with pytest.raises(record.BundleError, match="another run, recording or replay is already in progress"):
            record.export_fixtures(small, tmp_path / "exported", log=lambda s: None)  # D57, C2-F-11
        assert dict(os.environ) == env and socket.socket.connect is connect and not (tmp_path / "other").exists()
        assert not (tmp_path / "exported").exists()
    finally:
        release.set()
        worker.join(10)
    assert outcome["meta"][2]["sources"][0]["status"] == "ok"
    assert [e["request"]["url"] for e in events(tmp_path / "first") if e["event"] == "http"] == [
        "https://xenaproject.wordpress.com/feed/"]


def test_a_fragment_is_its_own_part_of_an_address():
    """Reordered parameters with the same fragment match; another fragment does not (C2-F-16)."""
    assert record._url_difference("https://e.org/a?a=1&b=2#same", "https://e.org/a?b=2&a=1#same") is None
    assert record._url_difference("https://e.org/a?a=1#x", "https://e.org/a?a=1#y") == "fragment differs"
    assert record._url_difference("https://e.org/a?a=1#x", "https://e.org/a?a=1") == "fragment differs"
    assert record._endpoint("https://e.org/a?a=1&b=2#secret") == "https://e.org/a?a&b#"


def test_a_fractional_start_is_used_as_recorded(tmp_path, monkeypatch, network, clock):
    """An item fetched exactly 3 days (claude.retry_days) before the start is still waiting for
    Claude. Given a start half a second later, the recording runs on the start it records (whole
    seconds), so the replay waits for the same items (C2-F-17)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=0)
    config = write_config(tmp_path, "xena")
    data = tmp_path / "data"
    run_module.run(load_config(config), data_dir=data, now=NOW - timedelta(days=3), use_claude=False,
                   log=lambda s: None)
    folder, _, meta = record_run(tmp_path, config, ClaudeApi(), data=data, now=NOW.replace(microsecond=500000),
                                 ignore_schedule=True)
    assert meta["claude"]["items_sent"] > 0
    assert json.loads((folder / "bundle.json").read_text())["start"] == "2026-11-23T03:17:00Z"
    assert replay_clean(tmp_path, folder, monkeypatch, network)[1] == []


def test_numbers_past_the_comparers_limits_fall_back_to_bytes():
    """A body with an integer of more than 4,300 digits or an exponent Decimal cannot hold is
    compared byte for byte, without an error (C2-F-18)."""
    long = b"1" * 4301
    assert record._body_difference(b'{"a":' + long + b"}", b'{"a": ' + long + b"}").startswith("body: expected")
    assert record._body_difference(b'{"a":' + long + b"}", b'{"a":' + long + b"}") is None
    huge = b"1e99999999999999999999"
    assert record._body_difference(b'{"a":' + huge + b"}", b'{"a": ' + huge + b"}") is not None


def test_a_parse_without_a_start_waits_for_one_with_its_clock_fixed(monkeypatch):
    """One thread parses a dateless-year feed with a fixed start; another calls parse_feed without
    one meanwhile. The second waits for the lock, so it reads the real year, and the first its own
    (C2-F-20)."""
    real_parse = feed.feedparser.parse
    a_inside, b_parsed, years = threading.Event(), threading.Event(), {}

    def slow_parse(stream, *args, **kwargs):
        if threading.current_thread().name == "a":
            a_inside.set()
            b_parsed.wait(0.5)  # without the lock, B parses here, while A's year is fixed
            return real_parse(stream, *args, **kwargs)
        result = real_parse(stream, *args, **kwargs)
        b_parsed.set()
        return result

    monkeypatch.setattr(feed.feedparser, "parse", slow_parse)

    def a():
        years["a"] = feed.parse_feed(YEARLESS, datetime(2031, 12, 1, tzinfo=timezone.utc)).entries[0].updated_parsed.tm_year

    def b():
        a_inside.wait(5)
        years["b"] = feed.parse_feed(YEARLESS).entries[0].updated_parsed.tm_year

    threads = [threading.Thread(target=a, name="a"), threading.Thread(target=b, name="b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert years == {"a": 2031, "b": time.gmtime().tm_year}


def test_a_claude_cookie_value_echoed_in_a_reply_is_found(tmp_path, monkeypatch, network, clock):
    """A Claude reply's cookie value, collected as the reply is processed, is searched for too: echoed
    in another header of the reply, it keeps the bundle from being published (C2-F-2)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLANTED["ANTHROPIC_API_KEY"])
    network.answer = Sources(xena_failures=0)

    def echoing(request):
        reply = claude_reply(json.loads(request.content))
        reply.headers["set-cookie"] = "cf=claude-only-cookie-0123; Path=/"  # set by no source
        reply.headers["x-echo"] = "claude-only-cookie-0123"
        return reply

    with pytest.raises(record.BundleError, match="a cookie value in events.jsonl"):
        record_run(tmp_path, write_config(tmp_path, "xena"), ClaudeApi([echoing]), name="b")
    assert not (tmp_path / "b").exists()


def test_a_replayed_run_that_crashes_shows_no_server_text(tmp_path, monkeypatch, network, small, capsys):
    """An error that stops the replayed run (here a schema error quoting a value) shows only its
    type, exit 1; --diagnostics raises it as it is (C2-F-4)."""
    from news.store import SchemaError

    def crashing(*args, **kwargs):
        raise SchemaError("news.json: first at items/0/title: 'PLANTED-SCHEMA-VALUE' is too long")

    monkeypatch.setattr(run_module, "run", crashing)
    capsys.readouterr()
    assert run_module.main(["--replay", str(clean_copy(tmp_path, small))]) == 1
    out = capsys.readouterr()
    assert "stopped with an error (SchemaError)" in out.err
    assert "PLANTED" not in out.out + out.err and "Traceback" not in out.out + out.err
    with pytest.raises(SchemaError, match="PLANTED-SCHEMA-VALUE"):
        run_module.main(["--replay", str(clean_copy(tmp_path, small)), "--diagnostics"])

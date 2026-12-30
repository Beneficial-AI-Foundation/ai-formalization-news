"""Shared test helpers. Every test runs offline: opening a socket fails. No test waits in real
time: `time.sleep` fails, and the run's own waits (`news.util.sleep`) return at once."""

from __future__ import annotations

import http.cookiejar
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
import urllib3

from news import net, util
from news.claude import MATCH_PROMPT
from news.config import load_config
from news.keys import CREDENTIALS
from news.net import FetchError
from news.sources import (SourceResult, arxiv, arxiv_rss, feed, github_releases, github_repos, hackernews, hf_papers,
                          zulip)

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 23, 3, 17, tzinfo=timezone.utc)

PARSERS = {
    "feed": feed.parse,
    "arxiv": arxiv.parse,
    "arxiv_rss": arxiv_rss.parse,
    "github_releases": github_releases.parse,
    "github_repos": github_repos.parse,
    "hf_papers": hf_papers.parse,
    "zulip": zulip.parse,
}


REAL_CONNECT = socket.socket.connect
REAL_CREATE_CONNECTION = socket.create_connection


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def guard(*args, **kwargs):
        raise RuntimeError("tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


NO_NETRC = Path(__file__).parent / "no-such-netrc"  # never created


@pytest.fixture(autouse=True)
def no_netrc(monkeypatch):
    """`requests` looks for credentials in ~/.netrc before sending; tests must not read the
    developer's."""
    monkeypatch.setenv("NETRC", str(NO_NETRC))


@pytest.fixture
def loopback(monkeypatch):
    """Let a test connect to a server of its own on 127.0.0.1, and nowhere else."""
    def connect(sock, address):
        if address[0] != "127.0.0.1":
            raise RuntimeError("tests must not use the network")
        return REAL_CONNECT(sock, address)

    def create_connection(address, *args, **kwargs):  # Claude's client connects this way
        if address[0] != "127.0.0.1":
            raise RuntimeError("tests must not use the network")
        return REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)


@pytest.fixture
def cookies_kept(monkeypatch):
    """The run keeps cookies, as it did before D74, for a recording as one made then. `replay_clean` replays it by
    today's rule."""
    monkeypatch.setattr(net, "no_cookies", http.cookiejar.DefaultCookiePolicy)


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    """A retry wait or arXiv's pause returns at once; anything else that sleeps (such as the SDK's
    own retries, which the code switches off) fails the test instead of waiting."""
    def guard(seconds):
        raise RuntimeError(f"tests must not sleep in real time ({seconds} s)")

    monkeypatch.setattr(time, "sleep", guard)
    monkeypatch.setattr(util, "sleep", lambda seconds: None)


class FakeClock:
    """Stands in for `news.util.clock`, `sleep`, `wall_clock` and `jitter`: time moves only when a
    test says so or something waits, and every wait is recorded. `late` makes each wait end that
    much later than asked (a busy runner); `random` is what `jitter` returns."""

    def __init__(self, start: float = 1000.0, wall: float = 1_800_000_000.0):
        self.now = start
        self.start, self.wall_start = start, wall
        self.waits: list[float] = []
        self.late = 0.0
        self.random = 0.5

    def __call__(self) -> float:
        return self.now

    def wall_clock(self) -> float:
        return self.wall_start + (self.now - self.start)

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds + self.late

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(util, "clock", c)
    monkeypatch.setattr(util, "sleep", c.sleep)
    monkeypatch.setattr(util, "wall_clock", c.wall_clock)
    monkeypatch.setattr(util, "jitter", lambda: c.random)
    return c


class FakeSock:
    """Records the timeouts HttpClient sets on the socket before each body read."""

    def __init__(self):
        self.timeouts: list[float] = []

    def settimeout(self, seconds: float) -> None:
        self.timeouts.append(seconds)


class FakeRaw:
    """A reply body for ScriptedAdapter, read as `requests` gives it to HttpClient (`read1`). Each
    read returns the next chunk and moves `clock` on by `per_read` seconds (one number, or one per
    read, the last repeated); `error` is raised once the chunks are used up. `connection.sock`
    records the socket timeouts set before each read. Closing takes `close_delay` seconds.
    `stream` is how `requests` itself reads a body (a redirect's, before following it); a closed
    one gives nothing more, as urllib3's does."""

    def __init__(self, chunks: list[bytes], clock: FakeClock | None = None, per_read: float | list[float] = 0.0,
                 error: Exception | None = None, close_delay: float = 0.0):
        self.chunks, self.clock, self.error, self.close_delay = list(chunks), clock, error, close_delay
        self.per_read = list(per_read) if isinstance(per_read, list) else [per_read]
        self.reads, self.closed = 0, False
        self.status, self.reason, self.headers = 200, "OK", {}
        self.connection = SimpleNamespace(sock=FakeSock())

    def read1(self, amt=None, decode_content=None) -> bytes:
        if self.closed:
            return b""
        self.reads += 1
        if self.clock is not None:
            self.clock.advance(self.per_read[min(self.reads, len(self.per_read)) - 1])
        if self.chunks:
            return self.chunks.pop(0)
        if self.error is not None:
            raise self.error
        return b""

    def stream(self, amt=None, decode_content=None):
        while self.chunks and not self.closed:
            yield self.chunks.pop(0)
        if self.error is not None and not self.closed:
            raise self.error

    def close(self) -> None:
        self.closed = True
        if self.clock is not None and self.close_delay:
            self.clock.advance(self.close_delay)
            self.close_delay = 0.0


class ScriptedAdapter(requests.adapters.BaseAdapter):
    """A `requests` transport that answers from a script, one step per attempt: an exception to
    raise, (status, headers, body) with the body as bytes or a FakeRaw, or a function of the
    request that returns one of those. `sent` records each attempt's URL, headers and timeout."""

    def __init__(self, script):
        super().__init__()
        self.script = list(script)
        self.sent: list[dict[str, Any]] = []

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        self.sent.append({"url": request.url, "headers": dict(request.headers), "timeout": timeout, "stream": stream})
        step = self.script.pop(0)
        if callable(step):
            step = step(request)
        if isinstance(step, BaseException):
            raise step
        status, headers, body = step
        raw = body if isinstance(body, FakeRaw) else FakeRaw([body] if body else [])
        raw.status, raw.headers = status, urllib3.HTTPHeaderDict(headers)
        return requests.adapters.HTTPAdapter().build_response(request, raw)

    def close(self):
        pass


def scripted_session(script) -> tuple[requests.Session, ScriptedAdapter]:
    session, adapter = requests.Session(), ScriptedAdapter(script)
    session.trust_env = False  # no proxies or ~/.netrc credentials from the developer's machine
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session, adapter


@pytest.fixture(autouse=True)
def no_api_keys(monkeypatch):
    """Keys and switches from the developer's shell must not change what a test sees or records, nor
    be shown by one that fails; tests that need them set them."""
    for name in (*CREDENTIALS, "ANTHROPIC_BASE_URL", "CLAUDE_MODEL", "USE_CLAUDE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def cfg():
    return load_config()


def fixture_path(source_id: str) -> Path:
    for ext in ("xml", "json"):
        p = FIXTURES / f"{source_id}.{ext}"
        if p.exists():
            return p
    raise FileNotFoundError(source_id)


def parse_fixture(source, content: bytes, now: datetime, keywords) -> list[dict[str, Any]]:
    if source.kind == "hackernews":
        return hackernews.parse(source, content, now, keywords)
    return PARSERS[source.kind](source, content, now)


class FixtureFetcher:
    """Stands in for the network: each source returns its saved fixture.

    `overrides` maps a source id to bytes (for example a broken response).
    `calls` counts fetches per source.
    """

    def __init__(self, overrides: dict[str, bytes] | None = None):
        self.overrides = overrides or {}
        self.calls: dict[str, int] = {}

    def __call__(self, kind: str):
        def fetch(source, ctx):
            self.calls[source.id] = self.calls.get(source.id, 0) + 1
            content = self.overrides.get(source.id)
            if content is None:
                content = fixture_path(source.id).read_bytes()
            try:
                items = parse_fixture(source, content, ctx.now, ctx.keywords)
            except FetchError:
                raise
            return SourceResult(items=items, http_status=200)

        return fetch


class FakeClaude:
    """Mimics client.messages.create / client.beta.messages.create with a JSON schema.

    `script` is a list of callables, one per request, each taking the list of
    item dicts sent and returning (stop_reason, list of judgement dicts or None).
    None rows give the text a real reply would have: prose for a refusal, JSON
    cut off for max_tokens. When the script runs out, every item is judged relevant.

    Same-story requests (news.claude.match) go to `match_requests` instead, so tests that
    count judge requests see only those. `match_script` holds one callable per such request,
    taking the ids to check and the item dicts sent and returning (stop_reason, list of
    {"id", "same_as"} dicts or None); when it runs out, no item matches. `match_tokens`
    adds up the input tokens these replies report.
    """

    def __init__(self, script=None, error: Exception | None = None, match_script=None):
        self.script = list(script or [])
        self.match_script = list(match_script or [])
        self.error = error
        self.requests: list[dict[str, Any]] = []
        self.match_requests: list[dict[str, Any]] = []
        self.match_tokens = 0
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        import json

        if kwargs.get("system") == MATCH_PROMPT:
            return self._match(kwargs)
        self.requests.append(kwargs)
        if self.error is not None:
            raise self.error
        body = kwargs["messages"][0]["content"]
        lines = [json.loads(line) for line in body.splitlines() if line.startswith("{")]
        step = self.script.pop(0) if self.script else None
        if step is None:
            stop, rows = "end_turn", [
                {"id": x["id"], "relevant": True, "type": "paper", "score": 3, "summary": f"Summary of {x['title']}"}
                for x in lines
            ]
        else:
            stop, rows = step(lines)
        if rows is not None:
            text = json.dumps({"items": rows})
        elif stop == "refusal":
            text = "I can't help with classifying this content."
        else:
            text = '{"items": [{"id": "'
        details = SimpleNamespace(category="cyber", explanation="test") if stop == "refusal" else None
        return SimpleNamespace(
            stop_reason=stop,
            stop_details=details,
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=100 * len(lines), output_tokens=30 * len(lines)),
        )

    def _match(self, kwargs):
        import json

        self.match_requests.append(kwargs)
        if self.error is not None:
            raise self.error
        body = kwargs["messages"][0]["content"]
        items = [json.loads(line) for line in body.split("</items>")[0].splitlines() if line.startswith("{")]
        check = body.split("<check>")[1].split("</check>")[0].split()
        step = self.match_script.pop(0) if self.match_script else None
        stop, rows = ("end_turn", [{"id": c, "same_as": ""} for c in check]) if step is None else step(check, items)
        if rows is not None:
            text = json.dumps({"items": rows})
        elif stop == "refusal":
            text = "I can't help with comparing these items."
        else:
            text = '{"items": [{"id": "'
        self.match_tokens += 10 * len(items)
        return SimpleNamespace(
            stop_reason=stop,
            stop_details=None,
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=10 * len(items), output_tokens=10 * len(check)),
        )

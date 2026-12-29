"""Deadlines and error wording (phase 0a-3 of #18, D54): no request, retry or wait passes its
phase's end; sources and Claude retry in our own loops; `meta.json` reports failures in fixed
words of our own, never a library's text or an exception's class name.

Time is a fake clock (`clock` in conftest) unless a test says otherwise, so nothing waits."""

from __future__ import annotations

import gc
import json
import os
import re
import socket
import threading
import weakref
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
import requests
import urllib3
from requests.adapters import HTTPAdapter

from news import claude, net, util
from news import run as run_module
from news.config import load_config
from news.fetch import FETCH_SECONDS, fetch_sources, prepare_items
from news.net import FetchError, HttpClient
from news.sources import FetchContext, SourceResult, arxiv, github_releases, github_repos, hackernews, hf_papers, \
    skip_entry, zulip
from news.sources.feed import parse_feed
from news.dedup import SeenStore
from news.store import Archive, SchemaError, Validator, _stored_row_problem, row_problem, schema_problem
from news.util import Deadline, make_item

from .conftest import NOW, FakeClaude, FakeRaw, FixtureFetcher, scripted_session
from .test_stored_rows import BAD_HOST
from .test_openrouter import ITEMS
from .test_pipeline import _run
from .test_review_fixes import _atom

URL = "https://e.org/feed"
CLASS_NAME = re.compile(r"[A-Za-z]+(Error|Exception)\b")


def _client(script, deadline: Deadline | None = None):
    session, adapter = scripted_session(script)
    http = HttpClient({}, session=session)
    http.deadline = deadline
    return http, adapter


def _fails(http, **kw) -> FetchError:
    with pytest.raises(FetchError) as e:
        http.get(URL, **kw)
    return e.value


# ---------- the clock ----------

def test_deadline_counts_on_the_replaceable_clock(clock):
    d, c = Deadline.after(10), {"check": "test"}  # every reading names its time decision (D55)
    assert d.at == clock.now + 10 and d.left(**c) == 10 and not d.passed(**c) and d.allows(9, **c)
    assert not d.allows(9.5, **c)
    clock.advance(10)
    assert d.left(**c) == 0 and d.passed(**c) and not d.allows(**c)


# ---------- source retries (choice 3a) ----------

def test_source_503_twice_then_ok_takes_three_attempts_and_waits_0_and_2(clock):
    http, adapter = _client([(503, {}, b""), (503, {}, b""), (200, {}, b"<rss/>")])
    assert http.get(URL).content == b"<rss/>"
    assert len(adapter.sent) == 3 and clock.waits == [0.0, 2.0]


def test_source_503_three_times_fails_with_its_status(clock):
    http, adapter = _client([(503, {}, b"")] * 3)
    e = _fails(http)
    assert str(e) == f"HTTP 503 from {URL}" and e.http_status == 503 and e.kind == "http"
    assert len(adapter.sent) == 3 and clock.waits == [0.0, 2.0]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_source_retried_statuses(clock, status):
    http, adapter = _client([(status, {}, b""), (200, {}, b"ok")])
    assert http.get(URL).content == b"ok" and len(adapter.sent) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 501, 505])
def test_source_other_statuses_are_not_retried(clock, status):
    http, adapter = _client([(status, {}, b""), (200, {}, b"ok")])
    assert str(_fails(http)) == f"HTTP {status} from {URL}" and len(adapter.sent) == 1 and clock.waits == []


def test_source_connection_error_three_times_reads_could_not_connect(clock):
    http, adapter = _client([requests.ConnectionError("Max retries exceeded with url: /feed")] * 3)
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: could not connect" and e.http_status is None
    assert len(adapter.sent) == 3 and clock.waits == [0.0, 2.0]


def test_source_retry_after_is_ignored(clock):
    http, adapter = _client([(503, {"Retry-After": "3600"}, b"")] * 2 + [(200, {}, b"ok")])
    assert http.get(URL).content == b"ok" and clock.waits == [0.0, 2.0]


def test_source_wait_that_does_not_fit_is_not_started(clock):
    """1.5 s left after the second failure: the 2 s wait would leave nothing for a third attempt."""
    http, adapter = _client([(503, {}, b"")] * 3, Deadline.after(1.5))
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: time budget used up" and e.kind == "out_of_time"
    assert e.http_status == 503  # the status that was not retried
    assert len(adapter.sent) == 2 and clock.waits == [0.0]


def test_source_attempt_does_not_start_with_less_than_a_second_left(clock):
    http, adapter = _client([(200, {}, b"ok")], Deadline.after(0.9))
    assert str(_fails(http)) == f"request to {URL} failed: time budget used up" and adapter.sent == []


def test_source_attempt_is_limited_to_the_time_left(clock):
    http, adapter = _client([(200, {}, b"ok"), (200, {}, b"ok")], Deadline.after(5))
    http.get(URL)
    http.get(URL, timeout=60)
    assert [s["timeout"] for s in adapter.sent] == [5, 5]
    http.deadline = None
    http.session.adapters["https://"].script.append((200, {}, b"ok"))
    http.get(URL, timeout=60)
    assert adapter.sent[-1]["timeout"] == 60


def test_source_slow_body_is_cut_at_the_attempt_limit_and_retried(clock):
    """The limit is for the whole attempt: a body that keeps arriving, a chunk a second, is cut
    after 20 s (the default timeout), not read for its 30 s."""
    slow = FakeRaw([b"x"] * 30, clock, per_read=1.0)
    http, adapter = _client([(200, {}, slow), (200, {}, b"<rss/>")])
    start = clock.now
    assert http.get(URL).content == b"<rss/>"
    assert len(adapter.sent) == 2 and slow.reads == 20 and clock.now - start == 20


def test_source_slow_body_three_times_reads_timed_out(clock):
    http, adapter = _client([(200, {}, FakeRaw([b"x"] * 30, clock, per_read=1.0)) for _ in range(3)])
    assert str(_fails(http)) == f"request to {URL} failed: timed out" and len(adapter.sent) == 3


def test_source_request_running_at_the_fetch_end_is_cut_there(clock):
    slow = FakeRaw([b"x"] * 100, clock, per_read=1.0)
    end = Deadline.after(10)
    http, adapter = _client([(200, {}, slow)], end)
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: time budget used up" and e.kind == "out_of_time"
    assert clock.now == end.at and len(adapter.sent) == 1


def test_each_body_read_waits_only_for_what_is_left(clock):
    """Before each read the socket's timeout is set to what is left of the attempt's limit."""
    raw = FakeRaw([b"a", b"b", b"c"], clock, per_read=1.0)
    http, _ = _client([(200, {}, raw)])
    assert http.get(URL).content == b"abc" and raw.connection.sock.timeouts == [20, 19, 18, 17]


def test_source_end_of_body_after_the_limit_is_not_accepted(clock):
    """Data after 0.9 s, the end of the body 0.9 s later, with 1.5 s left: the reply came too late,
    so it fails and its ETag is not kept."""
    raw = FakeRaw([b"data"], clock, per_read=[0.9, 0.9])
    http, adapter = _client([(200, {"ETag": '"v"'}, raw)], Deadline.after(1.5))
    assert str(_fails(http)) == f"request to {URL} failed: time budget used up"
    assert raw.connection.sock.timeouts == [1.5, pytest.approx(0.6)] and http.pending == {} and len(adapter.sent) == 1


def test_a_wait_that_ends_late_leaves_no_attempt_with_under_a_second(clock):
    """The time left is read again after the wait: a 2 s wait that ends 0.3 s late leaves 0.8 s."""
    clock.late = 0.3
    http, adapter = _client([(503, {}, b"")] * 3, Deadline.after(3.4))
    assert str(_fails(http)) == f"request to {URL} failed: time budget used up"
    assert len(adapter.sent) == 2 and clock.waits == [0.0, 2.0]


class _Chunk(bytearray):
    """Bytes a weak reference can follow."""


def test_a_failed_attempts_body_is_let_go_before_the_next(clock):
    chunk = _Chunk(b"x" * 1000)
    ref = weakref.ref(chunk)
    slow = FakeRaw([chunk] + [b"x"] * 30, clock, per_read=1.0)
    del chunk
    alive = []

    def second(request):
        gc.collect()
        alive.append(ref() is not None)
        return 200, {}, b"ok"

    http, _ = _client([(200, {}, slow), second])
    assert http.get(URL).content == b"ok" and alive == [False]


def test_an_address_with_spaces_around_it_still_loses_its_user_part(clock):
    """requests trims the address before sending; the shown address is trimmed first too."""
    url = " https://user:sample@example.invalid/feed "
    http, _ = _client([(404, {}, b"")])
    with pytest.raises(FetchError) as e:
        http.get(url)
    assert str(e.value) == "HTTP 404 from https://example.invalid/feed"
    http, _ = _client([], Deadline.after(0.5))
    with pytest.raises(FetchError) as e:
        http.get(url)
    assert str(e.value) == "request to https://example.invalid/feed failed: time budget used up"


def test_a_status_after_the_limit_is_not_read(clock):
    """A 404 that arrives after the attempt's end fails like a late body, not as HTTP 404."""
    def late(request):
        clock.advance(2)
        return 404, {}, b""

    http, _ = _client([late], Deadline.after(1.5))
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: time budget used up" and e.kind == "out_of_time"


def test_arxiv_page_two_with_a_late_404_keeps_page_one(clock):
    """Codex's case through the real client: page one, the 3 s pause, then page two answers 404
    1.6 s later, after the end; page one's papers stay, with the skip warning."""
    def page_two(request):
        clock.advance(1.6)
        return 404, {}, b""

    session, _ = scripted_session([(200, {}, _atom(100, 0)), page_two])
    end = Deadline.after(4.5)
    http = HttpClient({}, session=session)
    http.deadline = end
    res = arxiv.fetch(load_config().source("arxiv-api"), FetchContext(http=http, now=NOW, keywords=[], deadline=end))
    assert len(res.items) == 100 and res.warnings == [arxiv.SECOND_PAGE_SKIPPED]


def test_a_reply_closed_after_the_limit_is_not_accepted(clock):
    """The body ends in time, but closing the response takes 2 s more, past the 1.5 s left: the
    attempt fails and its ETag is not kept."""
    raw = FakeRaw([b"<rss/>"], clock, close_delay=2.0)
    http, _ = _client([(200, {"ETag": '"v"'}, raw)], Deadline.after(1.5))
    assert str(_fails(http)) == f"request to {URL} failed: time budget used up" and http.pending == {}


@pytest.mark.parametrize("left,phrase,attempts", [(None, "timed out", 3), (5, "time budget used up", 1)])
def test_a_read_timeout_on_a_redirect_body_reads_as_a_timeout(clock, left, phrase, attempts):
    """requests reads a redirect's body itself and wraps its read timeout in a ConnectionError."""
    def redirect():
        return 302, {"Location": "/next"}, FakeRaw([], error=urllib3.exceptions.ReadTimeoutError(None, URL, "Read timed out."))

    http, adapter = _client([redirect() for _ in range(3)], Deadline.after(left) if left else None)
    assert str(_fails(http)) == f"request to {URL} failed: {phrase}" and len(adapter.sent) == attempts


def test_a_long_address_leaves_room_for_the_reason(clock):
    """A 320-character path: the shown address is cut so the source's error keeps `failed: timed out`."""
    long_url = "https://e.org/" + "p" * 320
    session, adapter = scripted_session([requests.ReadTimeout()] * 3)

    def fetcher(kind):
        return lambda source, ctx: ctx.http.get(long_url)

    rep = fetch_sources(_only("xena"), HttpClient({}, session=session), {}, NOW, ignore_schedule=True,
                        fetcher=fetcher, log=lambda line: None)[0]
    assert len(adapter.sent) == 3 and len(rep.error) == 300
    assert rep.error == "request to https://e.org/" + "p" * (300 - len("request to https://e.org/ failed: timed out")) \
        + " failed: timed out"


def test_tests_never_read_the_developers_netrc():
    assert not Path(os.environ["NETRC"]).exists()


def test_scripted_sessions_send_no_credentials_from_netrc(tmp_path, monkeypatch, clock):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine e.org login someone password secret\n")
    monkeypatch.setenv("NETRC", str(netrc))
    http, adapter = _client([(200, {}, b"ok")])
    http.get(URL)
    assert "Authorization" not in adapter.sent[0]["headers"]


def test_an_error_shows_the_address_without_its_user_part(clock):
    url = "https://user:secret@e.org/feed?page=2"
    http, _ = _client([(404, {}, b"")])
    with pytest.raises(FetchError) as e:
        http.get(url)
    assert str(e.value) == "HTTP 404 from https://e.org/feed?page=2"
    http, _ = _client([], Deadline.after(0.5))  # refused before anything is sent
    with pytest.raises(FetchError) as e:
        http.get(url)
    assert str(e.value) == "request to https://e.org/feed?page=2 failed: time budget used up"
    assert net.shown_url("https://a@b@e.org/x@y?k=a@b") == "https://e.org/x@y?k=a@b"


# ---------- wording of a failed request (choice 5a) ----------

PROTOCOL = urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError(104, "Connection reset by peer"))
REFUSED = urllib3.exceptions.NewConnectionError(None, "Failed to establish a new connection: [Errno 111] Connection refused")
UNKNOWN_HOST = urllib3.exceptions.NameResolutionError("e.org", None, socket.gaierror(-2, "Name or service not known"))


def _never_connected(reason) -> requests.ConnectionError:
    """What `requests` raises when no connection was made: urllib3's reason inside a MaxRetryError."""
    return requests.ConnectionError(urllib3.exceptions.MaxRetryError(None, "/feed", reason))


@pytest.mark.parametrize("error,phrase,attempts", [
    (requests.ConnectionError("Failed to resolve 'e.org'"), "could not connect", 3),
    (_never_connected(REFUSED), "could not connect", 3),
    (_never_connected(UNKNOWN_HOST), "could not connect", 3),
    (requests.exceptions.SSLError("certificate verify failed"), "could not connect", 3),
    (requests.ConnectTimeout("Connection to e.org timed out"), "timed out", 3),
    (requests.ReadTimeout("Read timed out. (read timeout=20)"), "timed out", 3),
    (requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead"), "connection lost", 3),
    (requests.ConnectionError(PROTOCOL), "connection lost", 3),
    (requests.exceptions.ContentDecodingError("Received response with content-encoding: gzip"), "connection lost", 3),
    (requests.TooManyRedirects("Exceeded 30 redirects."), "too many redirects", 1),
    (requests.exceptions.InvalidURL("Failed to parse"), "invalid address", 1),
])
def test_each_requests_failure_maps_to_its_phrase(clock, error, phrase, attempts):
    http, adapter = _client([error] * 3)
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: {phrase}" and len(adapter.sent) == attempts
    assert not CLASS_NAME.search(str(e))


def test_a_refused_connection_near_the_end_is_not_the_time_budget(clock):
    """With 10 s left the time left sets each attempt's limit, but a refusal is no timeout: the
    source failed by itself, and does not count as cut off by the end of the fetch stage."""
    http, adapter = _client([_never_connected(REFUSED)] * 3, Deadline.after(10))
    e = _fails(http)
    assert str(e) == f"request to {URL} failed: could not connect" and e.kind == "connect"
    assert [s["timeout"] for s in adapter.sent] == [10, 10, 8]


@pytest.mark.parametrize("error,phrase", [
    (urllib3.exceptions.ReadTimeoutError(None, URL, "Read timed out."), "timed out"),
    (PROTOCOL, "connection lost"),
    (urllib3.exceptions.IncompleteRead(10, 90), "connection lost"),
    (urllib3.exceptions.DecodeError("bad gzip"), "connection lost"),
])
def test_a_failure_while_the_body_is_read_maps_to_its_phrase(clock, error, phrase):
    http, adapter = _client([(200, {}, FakeRaw([b"x"], error=error)) for _ in range(3)])
    assert str(_fails(http)) == f"request to {URL} failed: {phrase}" and len(adapter.sent) == 3


@pytest.mark.parametrize("url", ["http://[bad", "ftp://e.org/x", "e.org/feed"])
def test_an_address_requests_refuses_reads_invalid_address(url):
    with pytest.raises(FetchError) as e:
        HttpClient().get(url)
    assert str(e.value) == f"request to {url} failed: invalid address"


# ---------- a real server on this machine: the limit holds for the whole attempt ----------

class _Slow(BaseHTTPRequestHandler):
    """/drip sends its 25-byte body a byte every 0.2 s (5 s in all); /stall sends the headers and
    then nothing for 5 s; /progress-stall sends one byte after 1 s and then nothing; /late-eof
    (no Content-Length, so the body ends when the connection closes) sends its body after 1 s
    and closes 5 s later; /slow-once drips on its first request only; /etag answers 304, with
    no body, to the ETag it gave; /always-503 always answers 503; /redir redirects to /current,
    which answers 503 the first time; /cookie answers 503 with a cookie the first time. `paths`
    and `cookies` record each request's path and Cookie header."""

    stop = threading.Event()
    seen: dict[str, int] = {}
    paths: list[str] = []
    cookies: list[str | None] = []

    def log_message(self, *args):
        pass

    def _reply(self, status, headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()

    def do_GET(self):
        n = _Slow.seen[self.path] = _Slow.seen.get(self.path, 0) + 1
        _Slow.paths.append(self.path)
        _Slow.cookies.append(self.headers.get("Cookie"))
        if self.path == "/etag" and self.headers.get("If-None-Match") == '"v1"':
            return self._reply(304, {"ETag": '"v1"'})
        if self.path == "/always-503" or (self.path == "/current" and n == 1):
            return self._reply(503, {"Content-Length": "0"})
        if self.path == "/cookie" and n == 1:
            return self._reply(503, {"Content-Length": "0", "Set-Cookie": "k=v; Path=/"})
        if self.path == "/redir":
            return self._reply(302, {"Location": "/current", "Content-Length": "0"})
        headers = {"ETag": '"v1"'} if self.path in ("/etag", "/late-eof") else {}
        if self.path != "/late-eof":
            headers["Content-Length"] = "25"
        self._reply(200, headers)
        try:
            if self.path == "/stall":
                self.wfile.flush()
                _Slow.stop.wait(5)
            elif self.path in ("/progress-stall", "/late-eof"):
                if _Slow.stop.wait(1.0):
                    return
                self.wfile.write(b"x" if self.path == "/progress-stall" else b"y" * 25)
                self.wfile.flush()
                _Slow.stop.wait(5)
            elif self.path == "/drip" or (self.path == "/slow-once" and n == 1):
                for _ in range(25):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    if _Slow.stop.wait(0.2):
                        return
            else:
                self.wfile.write(b"y" * 25)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client cut the attempt, as it should


@pytest.fixture
def slow_server(loopback, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    _Slow.stop.clear()
    _Slow.seen, _Slow.paths, _Slow.cookies = {}, [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    _Slow.stop.set()
    server.shutdown()
    server.server_close()


def _real_failure(url: str) -> FetchError:
    with pytest.raises(FetchError) as e:
        HttpClient().get(url)
    return e.value


def test_a_real_refused_connection_reads_could_not_connect(slow_server):
    """The libraries' own exception, not one a test made: the port is taken by a
    socket that does not listen."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{s.getsockname()[1]}/feed"
        e = _real_failure(url)
    assert str(e) == f"request to {url} failed: could not connect" and e.kind == "connect"


def test_a_real_unknown_host_reads_could_not_connect(slow_server, monkeypatch):
    def unknown(*args, **kw):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    e = _real_failure("http://no-such-host.invalid/feed")
    assert str(e) == "request to http://no-such-host.invalid/feed failed: could not connect" and e.kind == "connect"


def test_a_real_connection_that_times_out_still_reads_timed_out(slow_server, monkeypatch):
    def too_slow(sock, address):
        raise TimeoutError("timed out")

    monkeypatch.setattr(socket.socket, "connect", too_slow)
    e = _real_failure("http://127.0.0.1:9/feed")
    assert str(e) == "request to http://127.0.0.1:9/feed failed: timed out" and e.kind == "timeout"


@pytest.mark.parametrize("path", ["/drip", "/stall"])
def test_real_slow_reply_is_cut_at_the_time_left(slow_server, path):
    http = HttpClient()
    http.deadline = Deadline.after(1.5)
    t0 = util.clock()
    with pytest.raises(FetchError) as e:
        http.get(slow_server + path)
    took = util.clock() - t0
    assert str(e.value) == f"request to {slow_server}{path} failed: time budget used up"
    assert 1.4 <= took < 2.2, took


@pytest.mark.parametrize("path", ["/progress-stall", "/late-eof"])
def test_real_reply_that_stalls_after_progress_is_cut_at_the_time_left(slow_server, path):
    """Data after 1 s, then nothing (a stall, or a body that ends only when the connection closes):
    the read after the data waits only for the 0.5 s left, and the late reply's ETag is not kept."""
    http = HttpClient()
    http.deadline = Deadline.after(1.5)
    t0 = util.clock()
    with pytest.raises(FetchError) as e:
        http.get(slow_server + path)
    took = util.clock() - t0
    assert str(e.value) == f"request to {slow_server}{path} failed: time budget used up"
    assert 1.4 <= took < 1.9, took
    assert http.pending == {}


def test_a_retry_repeats_the_whole_redirect_chain(slow_server):
    """As curl --retry does: the retry starts again from the source's address (D54)."""
    resp = HttpClient().get(slow_server + "/redir")
    assert resp.content == b"y" * 25 and _Slow.paths == ["/redir", "/current", "/redir", "/current"]


def test_a_cookie_from_a_retried_reply_is_sent_with_the_retry(slow_server):
    """As any cookie a reply sets: the session keeps it for the rest of the run (D54)."""
    assert HttpClient().get(slow_server + "/cookie").content == b"y" * 25
    assert _Slow.paths == ["/cookie", "/cookie"] and _Slow.cookies == [None, "k=v"]


def test_injected_session_makes_no_retries_of_its_own(slow_server):
    session = requests.Session()
    session.mount("http://", HTTPAdapter(max_retries=urllib3.util.Retry(total=5, status_forcelist=[503],
                                                                         backoff_factor=0)))
    with pytest.raises(FetchError):
        HttpClient(session=session).get(slow_server + "/always-503")
    assert _Slow.seen["/always-503"] == 3  # our three attempts, each sent once


def test_real_not_modified_reply(slow_server):
    """Most hourly requests are conditional: a real 304 has no body to read."""
    http = HttpClient()
    http.deadline = Deadline.after(60)
    first = http.get(slow_server + "/etag")
    assert first.status == 200 and first.content == b"y" * 25
    http.commit()
    again = http.get(slow_server + "/etag")
    assert again.not_modified and again.content == b"" and _Slow.seen["/etag"] == 2


def test_real_slow_body_is_cut_at_its_timeout_and_retried(slow_server):
    t0 = util.clock()
    resp = HttpClient().get(slow_server + "/slow-once", timeout=1)
    took = util.clock() - t0
    assert resp.content == b"y" * 25 and _Slow.seen["/slow-once"] == 2
    assert 0.9 <= took < 1.8, took


# ---------- the fetch stage's end ----------

def _only(*ids):
    cfg = load_config()
    for s in cfg.sources:
        s.enabled = s.id in ids
    return cfg


def test_sources_not_started_by_the_fetch_end_are_skipped(clock):
    def fetcher(kind):
        def fetch(source, ctx):
            clock.advance(200)  # the first source uses up the stage
            return SourceResult(items=[], http_status=200)
        return fetch

    cfg = _only("xena", "afp", "lean-blog")
    reports = fetch_sources(cfg, HttpClient(), {}, NOW, ignore_schedule=True, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in reports] == ["ok", "skipped", "skipped"]
    assert all(r.warning == "time budget used up; fetched on the next run" for r in reports[1:])


def test_a_slow_first_source_does_not_starve_the_sources_after_it(clock):
    """Issue #39: while the first source keeps using up the 150 s fetch stage and failing, the next
    run resumes at the first source skipped instead of starting from the top again, and reports stay
    in config/sources.yaml order."""
    calls: list[str] = []
    fixtures = FixtureFetcher()

    def fetcher(kind):
        inner = fixtures(kind)

        def fetch(source, ctx):
            calls.append(source.id)
            if source.id == "arxiv-api":
                clock.advance(FETCH_SECONDS)
                raise net.request_failed("https://export.arxiv.org/api/query", "out_of_time")
            clock.advance(1)
            return inner(source, ctx)
        return fetch

    cfg = _only("arxiv-api", "afp", "xena")
    state: dict = {}
    first = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert [r.id for r in first] == ["arxiv-api", "afp", "xena"]
    assert [r.status for r in first] == ["error", "skipped", "skipped"]
    assert calls == ["arxiv-api"] and state.get("next_source") == "afp"

    calls.clear()
    second = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert calls == ["afp", "xena", "arxiv-api"]
    assert [r.id for r in second] == ["arxiv-api", "afp", "xena"]
    assert [r.status for r in second] == ["error", "ok", "ok"]
    assert second[1].fetched > 0 and second[2].fetched > 0


def test_resumed_fetch_order_keeps_the_first_copy_in_config_order(clock, tmp_path):
    """Even when a resumed run fetches a later source before an earlier one that has just recovered,
    intake and meta.json follow config/sources.yaml order (D50), and a clean run clears next_source."""
    calls: list[str] = []
    fail_arxiv = True
    fixtures = FixtureFetcher()

    def fetcher(kind):
        inner = fixtures(kind)

        def fetch(source, ctx):
            calls.append(source.id)
            if source.id == "arxiv-api" and fail_arxiv:
                clock.advance(FETCH_SECONDS)
                raise net.request_failed("https://export.arxiv.org/api/query", "out_of_time")
            clock.advance(1)
            return inner(source, ctx)
        return fetch

    cfg = _only("arxiv-api", "arxiv-rss")
    first = _run(tmp_path, fetcher, cfg=cfg, now=NOW)
    assert [s["status"] for s in first["sources"]] == ["error", "skipped"]
    cache = json.loads((tmp_path / "data" / "http_cache.json").read_text())
    assert cache.get("next_source") == "arxiv-rss"

    calls.clear()
    fail_arxiv = False
    from datetime import timedelta

    second = _run(tmp_path, fetcher, cfg=cfg, now=NOW + timedelta(hours=1))
    assert calls == ["arxiv-rss", "arxiv-api"]
    assert [s["id"] for s in second["sources"]] == ["arxiv-api", "arxiv-rss"]
    assert [s["status"] for s in second["sources"]] == ["ok", "ok"]
    rss = second["sources"][1]
    assert rss["fetched"] == 4 and rss["new"] == 0  # arxiv-api's copy won, as in config order
    news_items = json.loads((tmp_path / "data" / "news.json").read_text())["items"]
    assert news_items and all(i["source_id"] == "arxiv-api" for i in news_items)
    assert any(i.get("also_from") == ["arxiv-rss"] for i in news_items)
    cache_after = json.loads((tmp_path / "data" / "http_cache.json").read_text())
    assert "next_source" not in cache_after


def test_two_slow_failing_sources_still_advance_to_the_rest(clock):
    calls: list[str] = []
    fixtures = FixtureFetcher()

    def fetcher(kind):
        inner = fixtures(kind)

        def fetch(source, ctx):
            calls.append(source.id)
            if source.id in ("arxiv-api", "arxiv-rss"):
                clock.advance(FETCH_SECONDS)
                raise net.request_failed("https://export.arxiv.org/api/query", "out_of_time")
            clock.advance(1)
            return inner(source, ctx)
        return fetch

    cfg = _only("arxiv-api", "arxiv-rss", "afp", "xena")
    state: dict = {}
    r1 = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in r1] == ["error", "skipped", "skipped", "skipped"]
    assert state.get("next_source") == "arxiv-rss"

    r2 = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in r2] == ["skipped", "error", "skipped", "skipped"]
    assert state.get("next_source") == "afp"

    calls.clear()
    r3 = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert calls == ["afp", "xena", "arxiv-api"]
    assert [r.status for r in r3] == ["error", "skipped", "ok", "ok"]


def test_a_later_source_cut_mid_fetch_with_none_skipped_resumes_next(clock):
    """When the last due source starts with a few seconds left and is cut mid-fetch by the stage
    budget (no source after it is due to be skipped), the next run starts at that cut source."""
    calls: list[str] = []
    cfg = _only("xena", "afp")
    first_id, second_id = [s.id for s in cfg.enabled_sources]
    state: dict = {}

    def fetcher(kind):
        def fetch(source, ctx):
            calls.append(source.id)
            if source.id == first_id:
                clock.advance(142)
                raise net.request_failed("https://e.org/1", "timeout")
            assert ctx.deadline is not None
            if ctx.deadline.left(check="http.attempt", attrs={"url": "https://e.org/2"}) < 15:
                clock.advance(8)
                raise net.request_failed("https://e.org/2", "out_of_time")
            clock.advance(15)
            return SourceResult(items=[], http_status=200)
        return fetch

    r1 = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in r1] == ["error", "error"]
    assert state.get("next_source") == second_id

    calls.clear()
    r2 = fetch_sources(cfg, HttpClient(), state, NOW, fetcher=fetcher, log=lambda s: None)
    assert calls == [second_id, first_id]
    assert [r.status for r in r2] == ["error", "ok"]


def test_a_slow_second_source_after_a_fast_first_resumes_at_the_skipped_third(clock):
    """When a fast first source succeeds and the second hogs the rest of the stage, the next run
    resumes at the skipped third source rather than giving the second another full stage first."""
    cfg = _only("lean4-releases", "afp", "xena")
    s0, s1, s2 = [s.id for s in cfg.enabled_sources]

    def fetcher(kind):
        def fetch(source, ctx):
            if source.id == s1:
                clock.advance(FETCH_SECONDS)
                raise net.request_failed("https://e.org/slow", "out_of_time")
            clock.advance(1)
            return SourceResult(items=[], http_status=200)
        return fetch

    state: dict = {}
    r1 = fetch_sources(cfg, HttpClient(), state, NOW, ignore_schedule=True, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in r1] == ["ok", "error", "skipped"]
    assert state.get("next_source") == s2

    r2 = fetch_sources(cfg, HttpClient(), state, NOW, ignore_schedule=True, fetcher=fetcher, log=lambda s: None)
    assert [r.status for r in r2] == ["ok", "error", "ok"]


@pytest.mark.parametrize("stage, sources, first_run, later_runs", [
    # A slow last source costs the healthy ones nothing.
    (150, {"arxiv-rss": (1, True), "afp": (1, True), "xena": (1, True), "lab-lean-repos": (150, False)},
     "ok ok ok error", "ok ok ok error"),
    # Two sources cut in one run: the squeezed one goes first next time, not the slow one.
    (122, {"arxiv-api": (120, False), "arxiv-rss": (4, True), "lean4-releases": (0.25, True)},
     "error error skipped", "error ok ok"),
    # A squeezed source goes before the skipped ones after it.
    (150, {"arxiv-api": (148, False), "arxiv-rss": (4, True), "lean4-releases": (0.5, True), "afp": (0.5, True),
           "xena": (0.5, True)},
     "error error skipped skipped skipped", "error ok ok ok ok"),
    # A slow first source (issue #39) or second source holds the others up on one run only.
    (150, {"arxiv-api": (150, False), "afp": (1, True), "xena": (1, True)}, "error skipped skipped", "error ok ok"),
    (150, {"arxiv-api": (1, True), "arxiv-rss": (150, False), "afp": (1, True), "xena": (1, True)},
     "ok error skipped skipped", "ok error ok ok"),
], ids=["slow last", "two cut", "squeezed before skipped", "slow first", "slow second"])
def test_only_a_squeezed_source_is_moved_to_the_front(clock, stage, sources, first_run, later_runs):
    """Each source: the seconds it takes, and whether it then succeeds. Every source is due on every run."""
    def fetcher(kind):
        def fetch(source, ctx):
            seconds, works = sources[source.id]
            left = ctx.deadline.at - clock.now
            clock.advance(min(seconds, left))
            if not works or seconds > left:
                raise net.request_failed("https://e.org/x", "out_of_time")
            return SourceResult(items=[], http_status=200)
        return fetch

    cfg = _only(*sources)
    state: dict = {}
    runs = []
    for _ in range(5):
        reports = fetch_sources(cfg, HttpClient(), state, NOW, ignore_schedule=True, budget_seconds=stage,
                                fetcher=fetcher, log=lambda s: None)
        runs.append(" ".join(r.status for r in reports))
    assert runs == [first_run] + [later_runs] * 4


def test_unknown_or_filtered_next_source_leaves_normal_order_intact(clock):
    cfg = _only("afp", "xena")
    state = {"next_source": "no-such-source"}
    calls: list[str] = []

    def fetcher(kind):
        def fetch(source, ctx):
            calls.append(source.id)
            return SourceResult(items=[], http_status=200)
        return fetch

    fetch_sources(cfg, HttpClient(), state, NOW, ignore_schedule=True, fetcher=fetcher, log=lambda s: None)
    assert calls == [s.id for s in cfg.enabled_sources]
    assert "next_source" not in state

    state["next_source"] = "xena"
    for only, expected in (({"afp"}, ["afp"]), ({"afp", "xena"}, ["afp", "xena"])):
        calls.clear()
        fetch_sources(cfg, HttpClient(), state, NOW, ignore_schedule=True, only=only, fetcher=fetcher,
                      log=lambda s: None)
        assert calls == expected and state["next_source"] == "xena"


def test_a_source_mid_request_at_the_fetch_end_fails_with_the_fixed_words(clock):
    session, _ = scripted_session([(200, {}, FakeRaw([b"x"] * 1000, clock, per_read=1.0))])
    start = clock.now
    reports = fetch_sources(_only("xena"), HttpClient({}, session=session), {}, NOW, ignore_schedule=True,
                            budget_seconds=15, log=lambda s: None)  # 15 s left, under the 20 s timeout
    assert reports[0].status == "error" and clock.now == start + 15
    assert reports[0].error == "request to https://xenaproject.wordpress.com/feed/ failed: time budget used up"


class _Recorder(FixtureFetcher):
    def __init__(self):
        super().__init__()
        self.deadlines = []

    def __call__(self, kind):
        inner = super().__call__(kind)

        def fetch(source, ctx):
            self.deadlines.append(ctx.deadline)
            return inner(source, ctx)
        return fetch


def test_the_run_counts_both_ends_from_its_start(clock, tmp_path, monkeypatch):
    """Fetching ends 150 s after the run starts; Claude's requests 480 s after it (540 s for the
    run, less 60 s kept for building and writing the files)."""
    seen = {}

    def judge(queue, settings, client=None, deadline=None, **kw):
        seen["judge"] = deadline  # every item judged, so the same-story check has items to check
        return claude.JudgeResult(model="m", judgements={i["id"]: claude.Judgement(
            id=i["id"], relevant=True, type="blog", score=3, summary="s") for i in queue})

    def match(check, pool, settings, client=None, deadline=None, **kw):
        seen["match"] = deadline
        return claude.MatchResult(model="m")

    def slow_archive(*args, **kwargs):
        clock.advance(5)  # reading the archive takes time: the ends still count from the run's start
        return Archive(*args, **kwargs)

    monkeypatch.setattr(claude, "judge", judge)
    monkeypatch.setattr(claude, "match", match)
    monkeypatch.setattr(run_module, "Archive", slow_archive)
    start, fetcher, http = clock.now, _Recorder(), HttpClient()
    _run(tmp_path, fetcher, cfg=_only("xena"), use_claude=True, http=http)
    assert fetcher.deadlines == [Deadline(start + 150)] and http.deadline == Deadline(start + 150)
    assert seen == {"judge": Deadline(start + 480), "match": Deadline(start + 480)}


class _SlowFetch(FixtureFetcher):
    """Fetching takes `seconds`, so Claude's step starts that long after the run."""

    def __init__(self, clock, seconds):
        super().__init__()
        self.clock, self.seconds = clock, seconds

    def __call__(self, kind):
        inner = super().__call__(kind)

        def fetch(source, ctx):
            self.clock.advance(self.seconds)
            return inner(source, ctx)
        return fetch


@pytest.mark.parametrize("at,sent", [(470, True), (479.5, False)])
def test_claude_requests_end_480_s_after_the_run_starts(clock, tmp_path, at, sent):
    """The run's 540 s less the 60 s held back for publishing: at 470 s a request starts with the
    10 s left as its timeout; at 479.5 s, with under a second left, none does."""
    fake = FakeClaude()
    meta = _run(tmp_path, _SlowFetch(clock, at), cfg=_only("xena"), use_claude=True, claude_client=fake)
    if sent:
        assert len(fake.requests) == 1 and fake.requests[0]["timeout"] == pytest.approx(10)
    else:
        assert fake.requests == [] and meta["claude"]["errors"][0].startswith("time budget used up; ")


def test_a_claude_attempt_in_flight_can_end_well_after_the_end(clock, tmp_path, anthropic_key):
    """The end is a cutoff for starting attempts (D54). A request starts with 10 s left; the SDK
    follows two redirects, each hop with the same 10 s timeout, and each answer comes 9 s after
    its request, so the reply arrives 17 s after the end. It is used, and no later request (the
    same-story check) starts."""
    sent = []

    def handler(request):
        sent.append((str(request.url), request.extensions["timeout"]["read"]))
        clock.advance(9)
        if len(sent) < 3:
            return httpx2.Response(307, headers={"location": f"https://api.anthropic.com/v1/messages?hop={len(sent)}"})
        return _message(json.loads(request.content))

    client = claude.make_client("anthropic", http_client=httpx2.Client(transport=httpx2.MockTransport(handler),
                                                                       follow_redirects=True))
    start = clock.now
    meta = _run(tmp_path, _SlowFetch(clock, 470), cfg=_only("xena"), use_claude=True, claude_client=client)
    assert [t for _, t in sent] == [pytest.approx(10)] * 3 and clock.now - (start + 480) == pytest.approx(17)
    assert meta["claude"]["judged"] > 0 and len(sent) == 3  # the same-story check sent nothing
    assert any(e.startswith("time budget used up;") and "same-story check" in e for e in meta["claude"]["errors"])


def _hn_context(clock, results):
    """Hacker News keyword searches answering, in turn, `ok` (no hits) or `cut` (the fetch end)."""
    reply = json.dumps({"hits": []}).encode()
    answers = iter(results)

    def get(url, params=None, **kw):
        if next(answers) == "cut":
            raise net.request_failed(url, "out_of_time")
        return SimpleNamespace(status=200, content=reply)

    keywords = [SimpleNamespace(phrase=f"kw{k}") for k in range(len(results))]
    return FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=keywords, deadline=Deadline.after(100))


def test_hacker_news_keyword_cut_at_the_end_counts_as_skipped(clock):
    res = hackernews.fetch(load_config().source("hackernews"), _hn_context(clock, ["ok", "cut", "cut"]))
    assert res.http_status == 200 and res.warnings == ["2 keyword searches skipped (time budget)"]


def test_hacker_news_with_every_keyword_cut_fails_with_the_time_budget(clock):
    """Nothing searched and nothing failed: the source fails as cut by time, so it stays due."""
    with pytest.raises(FetchError) as e:
        hackernews.fetch(load_config().source("hackernews"), _hn_context(clock, ["cut", "cut"]))
    assert str(e.value) == f"request to {hackernews.API_URL} failed: time budget used up" and e.value.kind == "out_of_time"


def test_hacker_news_skips_the_keywords_left_at_the_end(clock):
    reply = json.dumps({"hits": []}).encode()
    asked = []

    def get(url, params=None, **kw):
        asked.append(params["query"])
        clock.advance(4)
        return SimpleNamespace(status=200, content=reply)

    keywords = [SimpleNamespace(phrase=f"kw{k}") for k in range(10)]
    ctx = FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=keywords, deadline=Deadline.after(10))
    res = hackernews.fetch(load_config().source("hackernews"), ctx)
    assert asked == ["kw0", "kw1", "kw2"]  # 10 s: after 3 requests of 4 s, too little is left
    assert res.warnings == ["7 keyword searches skipped (time budget)"]


@pytest.mark.parametrize("left,pages", [(3.5, [0]), (4.5, [0, 100])])
def test_arxiv_second_page_only_when_its_pause_fits(clock, left, pages):
    """The 3 s pause between pages is a wait like any other: page two needs it and a second more."""
    calls = []

    def get(url, params=None, **kw):
        calls.append(params["start"])
        return SimpleNamespace(status=200, content=_atom(100, params["start"]))

    ctx = FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[], deadline=Deadline.after(left))
    res = arxiv.fetch(load_config().source("arxiv-api"), ctx)
    assert calls == pages and clock.waits == ([3.0] if len(pages) == 2 else [])
    assert res.warnings == ([arxiv.SECOND_PAGE_SKIPPED] if len(pages) == 1
                            else ["both pages full and recent; older papers may have been missed"])


@pytest.mark.parametrize("kind,kept", [("out_of_time", True), ("http", False)])
def test_arxiv_second_page_cut_at_the_end_keeps_the_first(clock, kind, kept):
    """Cut by the fetch end, page two is skipped with a warning and page one's papers stay; any
    other failure of page two still fails the source."""
    def get(url, params=None, **kw):
        if params["start"]:
            raise net.request_failed(url, "out_of_time") if kind == "out_of_time" else net.status_failed(url, 503)
        return SimpleNamespace(status=200, content=_atom(100, 0))

    ctx = FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[], deadline=Deadline.after(60))
    if kept:
        res = arxiv.fetch(load_config().source("arxiv-api"), ctx)
        assert len(res.items) == 100 and res.warnings == [arxiv.SECOND_PAGE_SKIPPED]
    else:
        with pytest.raises(FetchError, match="HTTP 503"):
            arxiv.fetch(load_config().source("arxiv-api"), ctx)


def _out_of_time(*args, **kwargs):
    raise net.request_failed("https://api.example.org", "out_of_time")


def test_github_readme_request_that_cannot_fit_fails_the_source():
    """A README lookup that fails otherwise leaves the item its name only; one cut by the fetch
    end fails the source, which is fetched in full on the next run."""
    repo = {"full_name": "o/r", "html_url": "https://github.com/o/r", "created_at": "2026-11-22T00:00:00Z",
            "description": "", "owner": {"login": "o"}}
    replies = iter([SimpleNamespace(status=200, content=json.dumps({"items": [repo]}).encode())] * 2)

    def get(url, **kw):
        if url.endswith("/readme"):
            return _out_of_time()
        return next(replies)

    src = load_config().source("lab-lean-repos")
    with pytest.raises(FetchError, match="time budget used up"):
        github_repos.fetch(src, FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[]))


def test_zulip_channel_request_that_cannot_fit_fails_the_source(monkeypatch):
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "k")
    ok = json.dumps({"result": "success", "messages": []}).encode()
    replies = iter([SimpleNamespace(status=200, content=ok)])

    def get(url, **kw):
        try:
            return next(replies)
        except StopIteration:
            return _out_of_time()

    src = load_config().source("lean-zulip-discussions")
    assert len(zulip.channels_of(src)) > 1
    with pytest.raises(FetchError, match="time budget used up"):
        zulip.fetch(src, FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[]))


# ---------- Claude retries (choice 4a), through the real SDK on a mock transport ----------

def _message(body):
    reply = {"items": [{"id": i["id"], "relevant": True, "type": "paper", "score": 3, "summary": "ok"}
                       for i in map(json.loads, body["messages"][0]["content"].splitlines()[1:-1])]}
    return httpx2.Response(200, json={
        "id": "msg", "type": "message", "role": "assistant", "model": body["model"],
        "content": [{"type": "text", "text": json.dumps(reply)}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5}})


def _api_error(status, headers=None, message="Overloaded", kind="overloaded_error"):
    return httpx2.Response(status, headers=headers or {}, json={"type": "error", "error": {"type": kind, "message": message}})


class _Api:
    """A scripted Anthropic API: each request takes the next step (a status reply, or an httpx2
    exception to raise); once the script is used up, every request succeeds."""

    def __init__(self, script):
        self.script, self.sent = list(script), []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.sent.append(request)
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        return step if step is not None else _message(json.loads(request.content))

    def client(self, route="anthropic"):
        return claude.make_client(route, http_client=httpx2.Client(transport=httpx2.MockTransport(self)))


@pytest.fixture
def anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")


def _judge(api, **kw):
    return claude.judge(ITEMS, load_config().claude, client=api.client(), **kw)


def test_claude_retry_after_over_60_s_ends_the_call_at_once(clock, anthropic_key):
    api = _Api([_api_error(429, {"retry-after": "3600"}, "Rate limited", "rate_limit_error")])
    r = _judge(api)
    assert len(api.sent) == 1 and clock.waits == [] and not r.judgements
    assert r.errors == [f"time budget used up (items: {', '.join(i['id'] for i in ITEMS)})"]


@pytest.mark.parametrize("seconds", ["61", "3600"])
def test_claude_retry_after_over_60_s_ends_the_call_even_with_time_to_spare(clock, anthropic_key, seconds):
    api = _Api([_api_error(429, {"retry-after": seconds}, "Rate limited", "rate_limit_error")])
    r = _judge(api, deadline=Deadline.after(7200))
    assert len(api.sent) == 1 and clock.waits == [] and r.errors[0].startswith("time budget used up (items:")


def test_claude_retry_after_over_60_s_falls_back_to_openrouter(clock, anthropic_key, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    api, backup = _Api([_api_error(429, {"retry-after": "3600"}, "Rate limited", "rate_limit_error")]), FakeClaude()
    r = _judge(api, fallback_client=backup)
    assert len(api.sent) == 1 and len(backup.requests) == 1 and clock.waits == []
    assert r.fallback and set(r.judgements) == {i["id"] for i in ITEMS}
    assert r.errors == ["Anthropic failed (time budget used up); this run used OpenRouter instead"]
    assert r.requests == 1  # replies received: the failed Anthropic attempt does not count


def _times_out_at_the_end(clock):
    def handler(request):
        clock.advance(request.extensions["timeout"]["read"])  # the attempt uses all its time
        raise httpx2.ReadTimeout("slow")
    return claude.make_client("anthropic", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))


def test_no_fallback_is_recorded_when_no_openrouter_request_can_start(clock, anthropic_key, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    backup = FakeClaude()
    r = claude.judge(ITEMS, load_config().claude, client=_times_out_at_the_end(clock), fallback_client=backup,
                     deadline=Deadline.after(30))
    assert backup.requests == [] and not r.fallback and r.route == "anthropic" and r.requests == 0
    assert r.errors == [f"time budget used up (items: {', '.join(i['id'] for i in ITEMS)})"]
    m = claude.match([_dated("a")], [], load_config().claude, client=_times_out_at_the_end(clock),
                     fallback_client=backup, deadline=Deadline.after(30))
    assert backup.match_requests == [] and not m.fallback and m.route == "anthropic"
    assert m.errors == ["same-story check: time budget used up"]


def test_fallback_is_recorded_only_when_its_first_request_starts(clock, anthropic_key, monkeypatch):
    """Time for the switch, but it runs out while the request is prepared: nothing went to
    OpenRouter, so no fallback is recorded."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    renders, real = [], claude.render_items

    def render(chunk):
        renders.append(1)
        if len(renders) == 2:
            clock.advance(50)
        return real(chunk)

    monkeypatch.setattr(claude, "render_items", render)
    backup = FakeClaude()
    r = claude.judge(ITEMS, load_config().claude, client=FakeClaude(error=_status_error(529, None)),
                     fallback_client=backup, deadline=Deadline.after(40))
    assert backup.requests == [] and not r.fallback and r.route == "anthropic"
    assert r.errors == ["Anthropic failed (HTTP 529)",  # the cause is kept; no claim that OpenRouter was used
                        f"time budget used up (items: {', '.join(i['id'] for i in ITEMS)})"]


def test_fallback_to_a_closed_client_is_recorded_as_attempted(clock, anthropic_key, monkeypatch):
    """`fallback` means an OpenRouter request was attempted: here its client cannot send at all."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    closed = httpx2.Client(transport=httpx2.MockTransport(lambda request: _message(json.loads(request.content))))
    closed.close()
    backup = claude.make_client("openrouter", http_client=closed)
    r = claude.judge(ITEMS, load_config().claude, client=FakeClaude(error=_status_error(529, None)),
                     fallback_client=backup, deadline=Deadline.after(400))
    assert r.fallback and r.route == "openrouter" and not r.judgements
    assert r.errors == ["Anthropic failed (HTTP 529); this run used OpenRouter instead",
                        f"could not connect (items: {', '.join(i['id'] for i in ITEMS)})"]


def test_both_causes_are_kept_when_openrouter_fails_too(clock, anthropic_key, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    primary = FakeClaude(error=_status_error(500, {"error": {"type": "api_error", "message": "down"}}))
    backup = FakeClaude(error=_status_error(400, {"error": {"type": "invalid_request_error", "message": "no credit"}}))
    r = claude.judge(ITEMS, load_config().claude, client=primary, fallback_client=backup, deadline=Deadline.after(400))
    assert r.errors == ["Anthropic failed (HTTP 500 api_error: down); this run used OpenRouter instead",
                        f"HTTP 400 invalid_request_error: no credit (items: {', '.join(i['id'] for i in ITEMS)})"]
    assert r.fallback and len(primary.requests) == 2 and len(backup.requests) == 1


@pytest.mark.parametrize("usage,content", [
    ({"input_tokens": "unknown", "output_tokens": 5}, None),
    ({"input_tokens": True, "output_tokens": 5}, None),
    ({"input_tokens": -1, "output_tokens": 5}, None),
    ({"input_tokens": 10, "output_tokens": 5}, [{"type": "text", "text": None}]),
])
def test_a_reply_with_malformed_fields_reads_unexpected_reply(clock, anthropic_key, usage, content):
    """Codex's replies: a count that is not a whole number, a text that is not text. The SDK builds
    them without complaint; nothing is counted and the call fails in fixed words."""
    def handler(request):
        reply = _message(json.loads(request.content)).json()
        reply["usage"] = usage
        if content is not None:
            reply["content"] = content
        return httpx2.Response(200, json=reply)

    r = claude.judge(ITEMS, load_config().claude, client=claude.make_client(
        "anthropic", http_client=httpx2.Client(transport=httpx2.MockTransport(handler))))
    assert r.errors == [f"unexpected reply (items: {', '.join(i['id'] for i in ITEMS)})"]
    assert (r.requests, r.input_tokens, r.output_tokens) == (0, 0, 0) and not r.judgements


def test_a_run_with_a_malformed_reply_still_publishes_through_openrouter(tmp_path, anthropic_key, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    monkeypatch.setattr(claude, "make_client", lambda route, **kw: FakeClaude())  # the OpenRouter client

    def handler(request):
        reply = _message(json.loads(request.content)).json()
        reply["content"] = [{"type": "text", "text": None}]
        return httpx2.Response(200, json=reply)

    primary = anthropic.Anthropic(http_client=httpx2.Client(transport=httpx2.MockTransport(handler)), max_retries=0)
    meta = _run(tmp_path, FixtureFetcher(), cfg=_only("xena"), use_claude=True, claude_client=primary)
    written = json.loads((tmp_path / "data" / "meta.json").read_text())
    assert written["claude"]["fallback"] is True and written["claude"]["judged"] > 0
    assert written["claude"]["errors"][0] == "Anthropic failed (unexpected reply); this run used OpenRouter instead"
    assert meta["counts"]["items_in_news"] > 0


def _dated(item_id):
    item = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url=f"https://e.org/{item_id}",
                     published=NOW, fetched=NOW)
    item.update(id=f"u:00000000000000{item_id}a", summary="s")
    return item


@pytest.mark.parametrize("headers,wait", [({"retry-after": "2"}, 2.0), ({"retry-after-ms": "1500"}, 1.5),
                                          ({"retry-after": "60"}, 60.0)])
def test_claude_retry_after_is_honoured_when_it_fits(clock, anthropic_key, headers, wait):
    api = _Api([_api_error(429, headers, "Rate limited", "rate_limit_error")])
    r = _judge(api)
    assert len(api.sent) == 2 and clock.waits == [wait] and set(r.judgements) == {i["id"] for i in ITEMS}


def test_claude_retry_after_as_a_date_an_hour_ahead_ends_the_call(clock, anthropic_key):
    api = _Api([_api_error(503, {"retry-after": formatdate(clock.wall_clock() + 3600, usegmt=True)})])
    r = _judge(api)
    assert len(api.sent) == 1 and clock.waits == [] and r.errors[0].startswith("time budget used up (items:")


def test_claude_wait_past_the_claude_end_ends_the_call(clock, anthropic_key):
    api = _Api([_api_error(429, {"retry-after": "30"}, "Rate limited", "rate_limit_error")])
    r = _judge(api, deadline=Deadline.after(20))
    assert len(api.sent) == 1 and clock.waits == [] and r.errors[0].startswith("time budget used up (items:")


def test_claude_500_without_retry_after_waits_the_sdk_backoff(clock, anthropic_key):
    api = _Api([_api_error(500, message="Internal error", kind="api_error")])
    r = _judge(api)
    assert len(api.sent) == 2 and len(clock.waits) == 1 and 0.375 <= clock.waits[0] <= 0.5 and r.judgements


@pytest.mark.parametrize("step", [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow"),
                                  _api_error(408), _api_error(409), _api_error(529)])
def test_claude_retried_failures(clock, anthropic_key, step):
    api = _Api([step])
    assert _judge(api).judgements and len(api.sent) == 2 and len(clock.waits) == 1


@pytest.mark.parametrize("status,headers,retried", [(500, {"x-should-retry": "false"}, False),
                                                    (400, {"x-should-retry": "true"}, True),
                                                    (400, {}, False), (401, {}, False), (404, {}, False)])
def test_claude_retry_rule_follows_status_and_x_should_retry(clock, anthropic_key, status, headers, retried):
    api = _Api([_api_error(status, headers, "No", "invalid_request_error")])
    r = _judge(api)
    assert len(api.sent) == (2 if retried else 1) and bool(r.judgements) == retried


def test_claude_makes_at_most_one_retry(clock, anthropic_key):
    api = _Api([_api_error(500, message="Internal error", kind="api_error")] * 5)
    r = _judge(api)
    assert claude.CALL_RETRIES == 1 and len(api.sent) == 1 + claude.CALL_RETRIES
    assert r.errors[0].startswith("HTTP 500 api_error: Internal error (items:")


def test_claude_timeout_on_an_attempt_cut_to_the_time_left_reads_time_budget_used_up(clock, anthropic_key):
    api = _Api([httpx2.ReadTimeout("slow")])
    r = _judge(api, deadline=Deadline.after(30))
    assert len(api.sent) == 1 and r.errors[0].startswith("time budget used up (items:")


def test_standalone_judge_has_time_for_one_retry_after_a_timeout(clock, anthropic_key):
    """Without the run's end (the model comparison), a judge step ends BUDGET_SECONDS (300 s) after
    it starts: an attempt that uses its whole 120 s and times out is still retried, in full."""
    sent = []

    def handler(request):
        sent.append(request.extensions["timeout"]["read"])
        if len(sent) == 1:
            clock.advance(claude.CALL_TIMEOUT_SECONDS)
            raise httpx2.ReadTimeout("slow")
        return _message(json.loads(request.content))

    client = claude.make_client("anthropic", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    r = claude.judge(ITEMS, load_config().claude, client=client)
    assert claude.BUDGET_SECONDS == 300 and sent == [120, 120] and len(clock.waits) == 1
    assert set(r.judgements) == {i["id"] for i in ITEMS} and r.errors == []


def test_claude_request_timeout_is_the_time_left(clock, anthropic_key):
    api = _Api([])
    _judge(api, deadline=Deadline.after(30))
    assert api.sent[0].extensions["timeout"]["read"] == 30
    api = _Api([])
    _judge(api, deadline=Deadline.after(400))
    assert api.sent[0].extensions["timeout"]["read"] == claude.CALL_TIMEOUT_SECONDS


def test_claude_client_makes_no_retries_of_its_own(anthropic_key):
    assert claude.make_client("anthropic").max_retries == 0


def test_injected_sdk_client_makes_no_retries_of_its_own(clock, anthropic_key):
    """A client built elsewhere keeps the SDK's two retries; the step turns them off, so the wire
    sees our two attempts, not six (and no SDK sleep, which would fail this test)."""
    api = _Api([_api_error(500, message="Internal error", kind="api_error")] * 9)
    client = anthropic.Anthropic(http_client=httpx2.Client(transport=httpx2.MockTransport(api)))
    assert client.max_retries == 2
    r = claude.judge(ITEMS, load_config().claude, client=client, deadline=Deadline.after(400))
    assert len(api.sent) == 2 and r.errors[0].startswith("HTTP 500 api_error: Internal error (items:")


def test_unreadable_claude_reply_reads_unexpected_reply(clock, anthropic_key):
    api = _Api([httpx2.Response(200, headers={"content-type": "application/json"}, content=b"{")])
    r = _judge(api)
    assert len(api.sent) == 1 and r.errors == [f"unexpected reply (items: {', '.join(i['id'] for i in ITEMS)})"]


def test_unknown_stop_reason_reads_unknown(clock, anthropic_key):
    body = {"id": "msg", "type": "message", "role": "assistant", "model": "m", "stop_sequence": None,
            "content": [{"type": "text", "text": "not json"}], "stop_reason": "odd\ud800\nreason",
            "usage": {"input_tokens": 1, "output_tokens": 1}}
    api = _Api([httpx2.Response(200, headers={"content-type": "application/json"}, content=json.dumps(body).encode())])
    r = _judge(api)
    assert r.errors == [f"no usable output (stop_reason=unknown) for items: {', '.join(i['id'] for i in ITEMS)}"]


def test_unknown_stop_reason_leaves_meta_json_writable(tmp_path):
    fake = FakeClaude([lambda lines: ("odd\ud800", None)])
    _run(tmp_path, FixtureFetcher(), cfg=_only("xena"), use_claude=True, claude_client=fake)
    written = json.loads((tmp_path / "data" / "meta.json").read_text())
    assert written["claude"]["errors"][0].startswith("no usable output (stop_reason=unknown) for items: ")


BAD_DATE = "Wed, 01 Jan 10000 00:00:00 GMT"  # parses, but Python cannot convert the year


def test_claude_retry_after_date_python_cannot_convert_uses_the_backoff(clock, anthropic_key):
    api = _Api([_api_error(429, {"retry-after": BAD_DATE}, "Rate limited", "rate_limit_error")])
    r = _judge(api)
    assert len(api.sent) == 2 and clock.waits == [0.5 * (1 - 0.25 * clock.random)] and r.judgements


def test_claude_final_attempt_does_not_read_the_retry_timing(clock, anthropic_key, monkeypatch):
    api = _Api([_api_error(429, {"retry-after": BAD_DATE}, "Rate limited", "rate_limit_error")] * 2)
    asked, real = [], claude.retry_wait
    monkeypatch.setattr(claude, "retry_wait", lambda e, n: (asked.append(n), real(e, n))[1])
    r = _judge(api)
    assert asked == [0] and r.errors[0].startswith("HTTP 429 rate_limit_error: Rate limited (items:")


@pytest.mark.parametrize("random,started", [(0.0, False), (1.0, True)])
def test_claude_backoff_comes_from_the_replaceable_jitter(clock, anthropic_key, random, started):
    """1.45 s left after a 500: a 0.5 s wait (no jitter) would leave under a second, so the call
    ends; a 0.375 s wait (the most jitter) leaves 1.075 s, so the retry starts."""
    clock.random = random
    api = _Api([_api_error(500, message="Internal error", kind="api_error")])
    r = _judge(api, deadline=Deadline.after(1.45))
    assert len(api.sent) == (2 if started else 1) and clock.waits == ([0.375] if started else [])
    assert bool(r.judgements) == started


@pytest.mark.parametrize("header", ["retry-after", "retry-after-ms"])
@pytest.mark.parametrize("value,waits,sent", [("nan", [0.5 * (1 - 0.25 * 0.5)], 2), ("inf", [], 1)])
def test_claude_retry_after_nan_and_inf(clock, anthropic_key, header, value, waits, sent):
    """NaN is no positive wait, so the ordinary backoff applies; infinity is over 60 s, so the call
    ends at once with `time budget used up`, before any wait (the Lean port must do the same)."""
    api = _Api([_api_error(429, {header: value}, "Rate limited", "rate_limit_error")])
    r = _judge(api, deadline=Deadline.after(400))
    assert clock.waits == waits and len(api.sent) == sent
    assert bool(r.judgements) == (sent == 2)
    if sent == 1:
        assert r.errors[0].startswith("time budget used up (items:")


def test_claude_retry_after_date_counts_from_the_replaceable_wall_clock(clock, anthropic_key):
    api = _Api([_api_error(503, {"retry-after": formatdate(clock.wall_clock() + 30, usegmt=True)})])
    _judge(api, deadline=Deadline.after(400))
    assert clock.waits == [30.0] and len(api.sent) == 2


# ---------- wording of a failed Claude call (choice 5a) ----------

LIMIT = "You have reached your specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC."


def test_claude_status_error_reads_its_status_type_and_message(clock, anthropic_key):
    api = _Api([httpx2.Response(400, json={"error": {"type": "invalid_request_error", "message": LIMIT}})])
    r = _judge(api)
    assert r.errors[0].startswith(f"HTTP 400 invalid_request_error: {LIMIT} (items: ")


@pytest.mark.parametrize("step,words", [(httpx2.ConnectError("[Errno 111] Connection refused"), "could not connect"),
                                        (httpx2.ReadTimeout("The read operation timed out"), "timed out")])
def test_claude_connection_failures_read_fixed_words(clock, anthropic_key, step, words):
    r = _judge(_Api([step, step]), deadline=Deadline.after(400))  # time to spare: no attempt is cut short
    assert r.errors[0].startswith(f"{words} (items: ")


def _status_error(status, body):
    return anthropic.APIStatusError("Error code: %d - %r" % (status, body), body=body,
                                    response=httpx2.Response(status, request=httpx2.Request("POST", "https://x")))


@pytest.mark.parametrize("body,words", [
    ({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}, "HTTP 529 overloaded_error: Overloaded"),
    ({"error": {"message": "Insufficient credits", "code": 402}}, "HTTP 529: Insufficient credits"),
    ({"error": {"type": "api_error"}}, "HTTP 529 api_error"),
    ("<html>Bad gateway</html>", "HTTP 529"),
    (None, "HTTP 529"),
    ({"error": {"type": "x", "message": "m" * 500}}, "HTTP 529 x: " + "m" * 200),
    ({"error": {"type": "x", "message": "a lone \ud800 surrogate"}}, "HTTP 529 x: a lone \\ud800 surrogate"),
    ({"error": {"type": "x", "message": "one\ntwo\u2028three"}}, "HTTP 529 x: one\\u000atwo\\u2028three"),
    ({"error": {"type": "x", "message": "x" * 199 + "\ud800"}}, "HTTP 529 x: " + "x" * 199),
    ({"error": {"type": "x", "message": "x" * 194 + "\ud800"}}, "HTTP 529 x: " + "x" * 194 + "\\ud800"),
])
def test_call_wording_from_the_reply_body(body, words):
    assert claude.call_wording(_status_error(529, body)) == words


@pytest.mark.parametrize("kind,shown", [("t" * 500, "t" * 200), ("odd \udfff type", "odd \\udfff type")])
def test_call_wording_cuts_and_escapes_the_error_type(kind, shown):
    assert claude.call_wording(_status_error(500, {"error": {"type": kind}})) == f"HTTP 500 {shown}"


def test_no_claude_request_starts_with_less_than_a_second_left(clock):
    """Each step says so in its own words before anything is sent."""
    fake = FakeClaude()
    r = claude.judge(ITEMS, load_config().claude, client=fake, deadline=Deadline.after(0.9))
    assert fake.requests == [] and r.errors == [f"time budget used up; 3 item(s) wait for the next run: "
                                                f"{', '.join(i['id'] for i in ITEMS)}"]
    item = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                     published=NOW, fetched=NOW)
    item.update(id="u:00000000000000aa", summary="s")
    m = claude.match([item], [], load_config().claude, client=fake, deadline=Deadline.after(0.9))
    assert fake.match_requests == [] and m.errors == [
        "time budget used up; 1 item(s) wait for the same-story check on the next run"]


def test_call_wording_never_uses_the_sdks_text():
    request = httpx2.Request("POST", "https://x")
    assert claude.call_wording(anthropic.APIConnectionError(request=request)) == "could not connect"
    assert claude.call_wording(anthropic.APITimeoutError(request=request)) == "timed out"
    invalid = anthropic.APIResponseValidationError(httpx2.Response(200, request=request), body=None)
    assert claude.call_wording(invalid) == "unexpected reply"


def test_server_message_with_a_lone_surrogate_does_not_stop_the_run(tmp_path):
    """The server's message reaches meta.json; written raw, a lone surrogate would stop the run."""
    error = _status_error(400, {"error": {"type": "invalid_request_error", "message": "bad \ud800 text"}})
    meta = _run(tmp_path, FixtureFetcher(), cfg=_only("xena"), use_claude=True, claude_client=FakeClaude(error=error))
    written = json.loads((tmp_path / "data" / "meta.json").read_text())
    assert written["claude"]["errors"] == meta["claude"]["errors"]
    assert "HTTP 400 invalid_request_error: bad \\ud800 text (items:" in written["claude"]["errors"][0]


# ---------- parser errors and item warnings in our own words (choice 6a) ----------

def test_parser_errors_in_fixed_words():
    cfg = load_config()

    def error(fn, *args):
        with pytest.raises(FetchError) as e:
            fn(*args)
        return str(e.value)

    assert error(parse_feed, b"<html><body>not a feed") == "not a valid feed"
    assert error(github_releases.parse, cfg.source("lean4-releases"), b"{oops", NOW) == "releases response is not JSON"
    assert error(github_releases.parse, cfg.source("lean4-releases"), b'{"message": "Not Found"}', NOW) \
        == "unexpected releases response"
    assert error(hf_papers.parse, cfg.source("hf-daily-papers"), b"{oops", NOW) == "daily papers response is not JSON"
    assert error(hackernews.parse, cfg.source("hackernews"), b"{oops", NOW, []) == "Hacker News response is not JSON"
    assert error(github_repos.parse, cfg.source("lab-lean-repos"), b"{oops", NOW) \
        == "GitHub search response is not JSON"
    assert error(zulip._reply, b"{oops") == "Zulip response is not JSON"
    assert error(zulip._reply, b"[1, 2]") == "unexpected Zulip response"
    assert error(zulip._reply, b'{"result": "error", "msg": "Invalid API key"}') == "Zulip error"
    assert error(zulip._reply, b'{"result": "error"}') == "Zulip error"


def test_bad_link_warning_in_fixed_words():
    problems: list[str] = []
    skip_entry(problems, "https://[::1/post")
    assert problems == ['bad link "https://[::1/post": not readable']
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://[::1/post",
                    published=NOW, fetched=NOW)
    assert prepare_items([row], Validator())[1] == ['bad link "https://[::1/post": not readable']


# ---------- text from a reply is quoted as JSON writes it (Jin, 10 Dec 2026) ----------

def test_quoted_text_is_cut_first_then_quoted_with_ascii_escapes():
    link = "https://ex\u00e4mple.org/" + "p" * 100 + "\ud800"
    problems: list[str] = []
    skip_entry(problems, link)
    assert problems == ['bad link "https://ex\\u00e4mple.org/' + "p" * 53 + '": not readable']  # 80 characters
    assert util.quoted("ab" + "\u00e9" * 3, 12) == '"ab\\u00e9"'  # the next escape would pass 12: it is left out whole
    assert util.quoted("caf\u00e9 \ud800 \U0001F600 \"x\"\n") == '"caf\\u00e9 \\ud800 \\ud83d\\ude00 \\"x\\"\\n"'


def test_zulip_topic_is_cut_first_then_quoted():
    problems: list[str] = []
    zulip._skip_topic(problems, "general", "\u00e9" * 100)
    assert problems == ['topic "' + "\\u00e9" * 13 + '" in #general: a name cannot be written as UTF-8']  # 80 characters


def test_repeated_key_is_quoted():
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    row[1], row["1"] = "a", "b"  # JSON writes both keys as "1"
    assert prepare_items([row], Validator())[1] == ['"https://e.org/a": key "1" appears twice in one object']


def test_archive_month_is_quoted(tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "2026-11.json").write_text(json.dumps({"version": 1, "month": "2026-10", "items": []}))
    with pytest.raises(SchemaError) as e:
        Archive(tmp_path, Validator())
    assert str(e.value) == 'archive/2026-11.json: month "2026-10" does not match the file name'


def test_ids_in_claudes_answer_are_quoted():
    def answer(lines):
        return "end_turn", [{"id": "caf\u00e9", "relevant": True, "type": "paper", "score": 3, "summary": "s"}]

    r = claude.judge(ITEMS[:1], load_config().claude, client=FakeClaude([answer]))
    assert r.errors[0] == 'ignored a judgement for "caf\\u00e9": not in this request, or repeated'


def test_held_copy_id_in_the_log_is_quoted():
    lines: list[str] = []
    seen = SeenStore(alts={"u:\ud800": [{"id": "x"}]})
    assert run_module.keep_storable_alts(seen, Validator(), lines.append) == 1
    assert lines == ['[dedup] held-back copies of "u:\\ud800" dropped: the id cannot be written as UTF-8']


def test_stored_link_that_does_not_normalise_in_fixed_words():
    item = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://[::1/post",
                     published=NOW, fetched=NOW)
    assert _stored_row_problem(item) == 'link "https://[::1/post" does not normalise'


@pytest.mark.parametrize("url,shown", [({"primary": False}, '"{\\"primary\\":false}"'), (True, '"true"'),
                                       (17, '"17"'), (None, '"null"'), ({1, 2}, '"?"')])
def test_link_that_is_not_text_shows_its_json_value(url, shown):
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    row["url"] = url
    assert prepare_items([row], Validator())[1] == [f"bad link {shown}: not text"]


@pytest.mark.parametrize("order", [("zeta", "alpha"), ("alpha", "zeta")])
def test_extra_fields_are_named_in_code_point_order(order):
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    for name in order:
        row[name] = 1
    assert prepare_items([row], Validator())[1] == ['"https://e.org/a": alpha: is not allowed (additionalProperties)']


@pytest.mark.parametrize("url", [{"b": 1, "a": 2}, {"a": 2, "b": 1}])
def test_a_non_text_link_reads_the_same_whatever_its_key_order(url):
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    row["url"] = url
    assert prepare_items([row], Validator())[1] == ['bad link "{\\"a\\":2,\\"b\\":1}": not text']


def test_a_non_text_link_that_is_not_a_finite_number_reads_a_question_mark():
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    row["url"] = float("nan")
    assert prepare_items([row], Validator())[1] == ['bad link "?": not text']


def test_empty_and_slashed_names_are_quoted_in_a_path():
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    assert prepare_items([dict(row, **{"": 1})], Validator())[1] == [
        '"https://e.org/a": "": is not allowed (additionalProperties)']
    assert prepare_items([dict(row, **{"engagement/likes": 3})], Validator())[1] == [
        '"https://e.org/a": "engagement/likes": is not allowed (additionalProperties)']
    assert prepare_items([dict(row, engagement={"likes": 3})], Validator())[1] == [
        '"https://e.org/a": engagement/likes: is not allowed (additionalProperties)']


def test_a_row_that_is_not_an_object_reads_as_the_wrong_type():
    """Kimi's case: a null row, alone or in a month file, is described, never a crash."""
    v = Validator()
    assert row_problem(None, v) == "item: has the wrong type (type)"
    doc = {"version": 1, "month": "0000-00", "items": [None]}
    assert [schema_problem(e, ("items", 0)) for e in v.errors(doc)] == [
        "item: has the wrong type (type)", "item: is not allowed here (not)"]


def test_names_in_a_path_are_escaped():
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                    published=NOW, fetched=NOW)
    odd = dict(row, **{'bad\n[error] "forged" \u00e9\\': 1})
    assert prepare_items([odd], Validator())[1] == [
        '"https://e.org/a": bad\\n[error] \\"forged\\" \\u00e9\\\\: is not allowed (additionalProperties)']
    odd = dict(row, engagement={"a\nb": "\ud800"})
    assert prepare_items([odd], Validator())[1] == ['"https://e.org/a": engagement/a\\nb cannot be written as UTF-8']


def test_schema_warning_in_fixed_words():
    def row(**fields):
        item = make_item(source_id="xena", source_name="Xena", type_="blog", title="T", url="https://e.org/a",
                         published=NOW, fetched=NOW)
        item.update(fields)
        return item

    missing = row()
    del missing["title"]
    rows = [row(engagement={"hn_points": 1.0}), row(score=7), row(group="u:0000000000000001"),
            row(engagement={"likes": 3}), missing, row(extra={1, 2})]
    assert prepare_items(rows, Validator())[1] == [
        '"https://e.org/a": engagement/hn_points: has the wrong type (type)',
        '"https://e.org/a": score: is above the maximum (maximum)',
        '"https://e.org/a": group: is not allowed here (not)',
        '"https://e.org/a": engagement/likes: is not allowed (additionalProperties)',
        '"https://e.org/a": title: is missing (required)',
        '"https://e.org/a": the row cannot be written as JSON',
    ]


LOCAL = "local-words-q7x"  # what the parser bug says: it must not reach meta.json
ZULIPS = "zulips-words-q7x"  # what Zulip says of its error: nor must it (D62)


class _Broken(FixtureFetcher):
    """Every source answers garbage its parser cannot read; one source has a parser bug; the Zulip
    discussions source runs its real fetch, and its first channel answers with an error, so the
    source publishes a warning."""

    def __call__(self, kind):
        inner = super().__call__(kind)

        def fetch(source, ctx):
            if source.id == "afp":
                raise KeyError(LOCAL)
            if source.id == "lean-zulip-discussions":
                first = zulip.channels_of(source)[0]
                bad = json.dumps({"result": "error", "msg": ZULIPS}).encode()
                ok = json.dumps({"result": "success", "messages": []}).encode()
                http = SimpleNamespace(get=lambda url, params=None, **kw: SimpleNamespace(
                    status=200, content=bad if first in params["narrow"] else ok))
                return zulip.fetch(source, FetchContext(http=http, now=ctx.now, keywords=ctx.keywords))
            return inner(source, ctx)
        return fetch


def test_meta_json_errors_hold_our_words_and_claudes(tmp_path, monkeypatch):
    """Every source error is one of our fixed phrases; the parser bug's text and class stay out,
    and so do Zulip's words for its error; Claude's own words are kept as they are in its errors,
    even when they say TimeoutError."""
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "k")
    cfg = load_config()
    garbage = {s.id: b"\x00{not json, not a feed" for s in cfg.enabled_sources if s.id != "xena"}  # xena's go to Claude
    error = _status_error(400, {"error": {"type": "invalid_request_error", "message": "Upstream TimeoutError"}})
    meta = _run(tmp_path, _Broken(garbage), use_claude=True, claude_client=FakeClaude(error=error))
    text = (tmp_path / "data" / "meta.json").read_text()
    written = json.loads(text)
    fixed = {"not a valid feed", "feed has no entries and no title", "unexpected error while reading the reply",
             "Zulip response is not JSON", "Hacker News response is not JSON", "daily papers response is not JSON",
             "releases response is not JSON", "GitHub search response is not JSON",
             "ZULIP_EMAIL and ZULIP_API_KEY are not set"}
    errors = {s["id"]: s["error"] for s in written["sources"] if s["status"] == "error"}
    assert errors and set(errors.values()) <= fixed, set(errors.values()) - fixed
    assert errors["afp"] == "unexpected error while reading the reply" and LOCAL not in text and "KeyError" not in text
    assert ZULIPS not in text
    first = zulip.channels_of(cfg.source("lean-zulip-discussions"))[0]
    warnings = {s["id"]: s["warning"] for s in written["sources"] if s["warning"]}
    assert warnings == {"lean-zulip-discussions": f"1 channel(s) failed, first: {first}: Zulip error"}
    claude_errors = meta["claude"]["errors"]
    assert claude_errors and all(e.startswith("HTTP 400 invalid_request_error: Upstream TimeoutError (items: ")
                                 or e == "same-story check: HTTP 400 invalid_request_error: Upstream TimeoutError"
                                 for e in claude_errors), claude_errors


ESCAPES = re.compile(r"(?:[^\\]|\\u[0-9a-f]{4}|\\[^u])*")  # no escape cut in two


def test_a_long_escaped_link_keeps_its_reason_in_the_source_warning(clock):
    link = "https://exa" + "\u00e9" * 70 + "mple.org" + BAD_HOST + "/x"  # Python's URL parser refuses it
    row = make_item(source_id="xena", source_name="Xena", type_="blog", title="Lean", url=link,
                    published=NOW, fetched=NOW)

    def fetcher(kind):
        return lambda source, ctx: SourceResult(items=[row], http_status=200)

    rep = fetch_sources(_only("xena"), HttpClient(), {}, NOW, ignore_schedule=True, fetcher=fetcher,
                        log=lambda line: None)[0]
    # The problem line quotes the link (escapes such as \u00e9); the source's warning, made safe by
    # `writable`, writes each of those backslashes as \\.
    shown = util.quoted(link, 80)
    assert len(shown) <= 80 and rep.warning == f"1 malformed item(s) skipped, first: bad link {util.writable(shown)}: not readable"
    assert "\\\\u00e9" in rep.warning and ESCAPES.fullmatch(rep.warning)


def test_the_claude_errors_summary_cuts_after_a_backslash_whole(tmp_path):
    """A server message of backslash-and-newline pairs: each reads \\\\ then \\u000a (8 characters).
    111 characters of frame and type, then 23 pairs, then a backslash: the newline after it would
    pass 300 and is left out whole."""
    error = _status_error(400, {"error": {"type": "t" * 100, "message": "\\\n" * 30}})
    _run(tmp_path, FixtureFetcher(), cfg=_only("xena"), use_claude=True, claude_client=FakeClaude(error=error))
    summary = next(e["error"] for e in json.loads((tmp_path / "data" / "meta.json").read_text())["errors"]
                   if e["source"] == "claude")
    assert summary == "HTTP 400 " + "t" * 100 + ": " + "\\\\\\u000a" * 23 + "\\\\"


def test_the_claude_errors_summary_never_cuts_an_escape(tmp_path):
    """`HTTP 400 ` and a 100-character type take 109 characters, `: ` two more, then 33 escapes of
    six: character 300 falls inside the 32nd, which is left out whole."""
    error = _status_error(400, {"error": {"type": "t" * 100, "message": "\x01" * 60}})
    _run(tmp_path, FixtureFetcher(), cfg=_only("xena"), use_claude=True, claude_client=FakeClaude(error=error))
    summary = next(e["error"] for e in json.loads((tmp_path / "data" / "meta.json").read_text())["errors"]
                   if e["source"] == "claude")
    assert summary == "HTTP 400 " + "t" * 100 + ": " + "\\u0001" * 31


class _Says(FixtureFetcher):
    """xena warns, or fails, with `text`; the other sources answer their fixtures."""

    def __init__(self, text, fail=False):
        super().__init__()
        self.text, self.fail = text, fail

    def __call__(self, kind):
        inner = super().__call__(kind)

        def fetch(source, ctx):
            if source.id != "xena":
                return inner(source, ctx)
            if self.fail:
                raise FetchError(self.text)
            return SourceResult(items=[], http_status=200, warnings=[self.text])
        return fetch


@pytest.mark.parametrize("fail", [False, True])
def test_a_source_warning_or_error_is_cut_without_splitting_an_escape(fail):
    """A source's own text with lone surrogates: `a` then 49 escapes is 295 characters; the 50th
    would pass 300 and is left out whole."""
    rep = fetch_sources(_only("xena"), HttpClient(), {}, NOW, ignore_schedule=True,
                        fetcher=_Says("a" + "\ud800" * 100, fail), log=lambda line: None)[0]
    assert (rep.error if fail else rep.warning) == "a" + "\\ud800" * 49


@pytest.mark.parametrize("name,kept", [("a" * 300, "a" * 172), ("a" * 169 + "\\u1234" + "a" * 100, "a" * 169)])
def test_a_zulip_channel_warning_is_cut_without_splitting_an_escape(monkeypatch, name, kept):
    """At 200 characters, or before an escape that would pass them: a channel's name is the
    config's, and may hold a backslash."""
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "k")
    src = load_config().source("lean-zulip-discussions")
    src.params["channels"] = [name, "general"]

    def get(url, params=None, **kw):
        if json.loads(params["narrow"])[0]["operand"] == name:
            raise net.status_failed(url, 400)
        return SimpleNamespace(status=200, content=json.dumps({"result": "success", "messages": []}).encode())

    res = zulip.fetch(src, FetchContext(http=SimpleNamespace(get=get), now=NOW, keywords=[]))
    assert res.warnings == ["1 channel(s) failed, first: " + kept]


@pytest.mark.parametrize("text,limit,cut", [("ab\\u00e9cd", 4, "ab"), ("ab\\u00e9cd", 8, "ab\\u00e9"),
                                            (util.plain("a\\\nb"), 4, "a\\\\"), (util.writable("a\\\ud800"), 4, "a\\\\"),
                                            ('a\\"b', 2, "a"), ("abc", 2, "ab")])
def test_clip_never_cuts_an_escape(text, limit, cut):
    assert util.clip(text, limit) == cut


@pytest.mark.parametrize("every", [True, False])
def test_zulips_own_error_words_reach_neither_meta_json_nor_the_log(tmp_path, monkeypatch, capsys, every):
    """The request carries the bot's key, which Zulip's `msg` could repeat, and the log is public
    (D62): the error of a source whose every channel failed, and the warning of one that lost its
    first channel, say `Zulip error` and nothing of the reply."""
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "echoed-key-q7x")
    cfg = _only("lean-zulip-discussions")
    channels = zulip.channels_of(cfg.source("lean-zulip-discussions"))
    failing = channels if every else channels[:1]

    def get(url, params=None, **kw):
        if json.loads(params["narrow"])[0]["operand"] in failing:
            reply = {"result": "error", "msg": "bad key echoed-key-q7x\nand more"}
        else:
            reply = {"result": "success", "messages": []}
        return SimpleNamespace(status=200, content=json.dumps(reply).encode())

    http = SimpleNamespace(get=get, commit=lambda: None, discard=lambda: None)
    run_module.run(cfg, data_dir=tmp_path / "data", http=http, now=NOW, use_claude=False, synonyms=[])
    text = (tmp_path / "data" / "meta.json").read_text(encoding="utf-8")
    source, = json.loads(text)["sources"]
    if every:
        said = source["error"]
        assert said == "every Zulip channel failed: " + "; ".join(f"{c}: Zulip error" for c in channels[:3])
    else:
        said = source["warning"]
        assert said == f"1 channel(s) failed, first: {channels[0]}: Zulip error" and source["error"] is None
    out, err = capsys.readouterr()
    assert said in out and not any(word in text + out + err for word in ("echoed-key", "and more"))


def test_budget_of_zero_seconds_leaves_no_time(clock):
    reports = fetch_sources(_only("xena"), HttpClient(), {}, NOW, ignore_schedule=True, fetcher=FixtureFetcher(),
                            budget_seconds=0, log=lambda line: None)
    assert reports[0].status == "skipped" and reports[0].warning == "time budget used up; fetched on the next run"

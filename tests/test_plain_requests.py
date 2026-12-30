"""What the job no longer does with its requests, and what it now refuses (D74): no cookie is kept, no redirect of
Claude's is followed, no reply is read past `REPLY_LIMIT`, and a key that no request can carry, or one that would go
out without encryption, counts as missing, though it is still searched for in what the job shows and publishes."""

from __future__ import annotations

import base64
import gzip
import json
import os
import threading
import tracemalloc
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import httpx2
import pytest

from news import claude, compare_models, fetch, keys, net, record, util
from news import run as run_module
from news.config import load_config
from news.net import FetchError, HttpClient

from .conftest import NOW, FakeRaw, scripted_session
from .test_openrouter import ITEMS
from .test_record_replay import ClaudeApi, Sources, events, record_run, replay_clean, write_config, network, small  # noqa: F401

URL = "https://e.org/feed"
REPLY = {"id": "m", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn", "stop_sequence": None,
         "content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1, "output_tokens": 1}}


def packed(size: int, how: str = "gzip") -> bytes:
    """`size` zeros in gzip or deflate, made a megabyte at a time."""
    packer = zlib.compressobj(9, wbits={"gzip": 31, "deflate": 15}[how])
    return b"".join([*(packer.compress(b"0" * min(10**6, size - n)) for n in range(0, size, 10**6)), packer.flush()])


# ---------- cookies and sizes, of a source, on a real server ----------

class _Server(BaseHTTPRequestHandler):
    """/hop redirects to /hop2 and that to /feed, each with a cookie and a body said to be larger than any; /big is
    REPLY_LIMIT and one byte more, and /gzip and /deflate 300 MB packed so; /most is REPLY_LIMIT exactly. A POST is answered
    as Claude's service would. `cookies` keeps each request's path and Cookie."""

    cookies: list[tuple[str, str | None]] = []
    bombs = {f"/{how}": packed(300_000_000, how) for how in ("gzip", "deflate")}

    def log_message(self, *args):
        pass

    def do_GET(self):
        _Server.cookies.append((self.path, self.headers.get("Cookie")))
        body = ({"/big": b"x" * (net.REPLY_LIMIT + 1), "/most": b"x" * net.REPLY_LIMIT} | _Server.bombs).get(self.path, b"feed")
        leads = {"/hop": "/hop2", "/hop2": "/feed"}.get(self.path)
        self.send_response(302 if leads else 200)
        self.send_header("Set-Cookie", f"sid{len(_Server.cookies)}=abcdefgh; Path=/")
        if leads:
            self.send_header("Location", leads)
        if self.path in _Server.bombs:
            self.send_header("Content-Encoding", self.path[1:])
        self.send_header("Content-Length", str(10**12 if leads else len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client left, as it should

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        _Server.cookies.append((self.path, self.headers.get("Cookie")))
        body = json.dumps(REPLY).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(loopback, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(net, "REPLY_LIMIT", 200_000)
    _Server.cookies = []
    s = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()
    s.server_close()


def test_no_cookie_goes_back_to_a_source_not_even_on_a_redirect(server):
    http = HttpClient()
    assert http.get(server + "/hop").content == b"feed" and http.get(server + "/other").status == 200
    assert _Server.cookies == [(p, None) for p in ("/hop", "/hop2", "/feed", "/other")] and list(http.session.cookies) == []


def test_a_supplied_session_loses_the_cookies_it_holds(clock):
    session, adapter = scripted_session([(200, {}, b"feed")])
    session.cookies.set("sid", "abcdefgh", domain="e.org", path="/")
    session.headers["Cookie"] = "other=abcdefgh"
    HttpClient(session=session).get(URL)
    assert "cookie" not in {name.lower() for name in adapter.sent[0]["headers"]}


def test_a_supplied_session_loses_its_hooks(clock, monkeypatch):
    """One that reads a body would do so before it is measured."""
    monkeypatch.setattr(net, "REPLY_LIMIT", 10)
    session, _ = scripted_session([(200, {}, b"x" * 200)])
    session.hooks["response"].append(lambda r, **kwargs: r.content)
    with pytest.raises(FetchError, match="reply too large"):
        HttpClient(session=session).get(URL)


@pytest.mark.parametrize("path", ["/big", "/gzip", "/deflate"])
def test_a_reply_past_the_limit_fails_at_once_and_is_not_asked_for_again(server, path):
    with pytest.raises(FetchError) as e:
        HttpClient().get(server + path)
    assert str(e.value) == f"request to {server}{path} failed: reply too large" and e.value.kind == "too_large"
    assert _Server.cookies == [(path, None)]


def test_a_reply_at_the_limit_is_read(server):
    assert len(HttpClient().get(server + "/most").content) == net.REPLY_LIMIT


def test_no_more_is_read_than_the_limit(clock, monkeypatch):
    monkeypatch.setattr(net, "REPLY_LIMIT", 10)
    body = FakeRaw([b"12345"] * 100)
    http = HttpClient(session=scripted_session([(200, {"ETag": '"v"'}, body)])[0])
    with pytest.raises(FetchError, match="reply too large"):
        http.get(URL)
    assert len(body.chunks) == 97 and body.closed and http.pending == {}


def test_the_limit():
    assert net.REPLY_LIMIT == 32 * 1024 * 1024


@pytest.mark.parametrize("how", ["gzip", "deflate"])
@pytest.mark.parametrize("ask", ["a source", "Claude"])
def test_a_packed_reply_is_unpacked_in_small_steps(server, key, ask, how):
    """300 MB of zeros in 300 kB: what is unpacked at a time stays small, so the limit bounds the memory too. That is
    the libraries' doing, and holds for the pinned versions."""
    client = _call(lambda r: httpx2.Response(200, headers={"content-encoding": how, "content-type": "application/json"},
                                             stream=httpx2.ByteStream(_Server.bombs[f"/{how}"])))[0]
    tracemalloc.start()
    try:
        with pytest.raises((FetchError, claude.ReplyTooLarge)):
            HttpClient().get(f"{server}/{how}") if ask == "a source" else _create(client)
        assert tracemalloc.get_traced_memory()[1] < 5_000_000  # the limit is 200,000 here
    finally:
        tracemalloc.stop()


class Pieces(httpx2.SyncByteStream):
    """A body in many pieces. `read` counts those taken, and `failure` is raised after the last."""

    def __init__(self, piece: bytes, count: int, failure: Exception | None = None):
        self.piece, self.count, self.failure, self.read, self.closed = piece, count, failure, 0, False

    def __iter__(self):
        for _ in range(self.count):
            self.read += 1
            yield bytes(bytearray(self.piece))  # each one an object of its own
        if self.failure is not None:
            raise self.failure

    def close(self):
        self.closed = True


@pytest.mark.parametrize("ask", ["a source", "Claude"])
def test_a_reply_in_tiny_pieces_takes_no_more_memory(clock, monkeypatch, ask):
    """Kept as a list, 50,000 pieces of two bytes would take 2 MB."""
    raw = FakeRaw([b"%02d" % (n % 100) for n in range(50_000)])
    raw.connection.sock.settimeout = lambda seconds: None  # the stand-in would note each one
    http = HttpClient(session=scripted_session([(200, {}, raw)])[0])
    client = claude.HttpClient(transport=httpx2.MockTransport(lambda r: httpx2.Response(200, stream=Pieces(b"ab", 50_000))))
    request = client.build_request("GET", URL)
    tracemalloc.start()
    try:
        body = http.get(URL).content if ask == "a source" else client.send(request).content
        assert len(body) == 100_000 and tracemalloc.get_traced_memory()[1] < 1_000_000
    finally:
        tracemalloc.stop()


# ---------- Claude's client ----------

def _call(handler):
    """The job's client for Claude on a pretended server, and the requests it sent."""
    sent: list[httpx2.Request] = []

    def answer(request):
        sent.append(request)
        return handler(request)

    return claude.make_client("anthropic", http_client=claude.HttpClient(transport=httpx2.MockTransport(answer))), sent


def _create(client):
    return client.messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "private text"}])


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")


def test_claudes_client_is_the_jobs_own(key):
    assert isinstance(claude.make_client("anthropic")._client, claude.HttpClient)
    assert issubclass(record._RecordingClient, claude.HttpClient)


def test_a_supplied_client_has_to_be_the_jobs_own(key, monkeypatch):
    """Any other would follow redirects, keep cookies and read without a limit. Nothing is sent."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")

    def answer(request):
        pytest.fail("a request was sent")

    other = httpx2.Client(transport=httpx2.MockTransport(answer), follow_redirects=True)
    for route in ("anthropic", "openrouter"):
        with pytest.raises(TypeError, match="news.claude.HttpClient"):
            claude.make_client(route, http_client=other)
    with pytest.raises(TypeError, match="news.claude.HttpClient"):
        claude.judge(ITEMS, load_config().claude, client=anthropic.Anthropic(http_client=other))


def test_a_client_for_an_address_no_run_uses_is_refused(key, monkeypatch):
    """Such as one made before the keys were looked at, or without a look at them. Nothing is sent."""
    client, sent = _call(lambda r: httpx2.Response(200, json=REPLY))
    with monkeypatch.context() as m, pytest.raises(ValueError, match="it is no https address"):
        m.setenv("ANTHROPIC_BASE_URL", "http://gateway.example")
        claude.make_client("anthropic")
    with pytest.raises(ValueError, match="it is no https address"):
        claude.judge(ITEMS, load_config().claude, client=client.with_options(base_url="http://gateway.example"))
    with pytest.raises(TypeError):
        claude.HttpClient(cookies={"sid": "abcdefgh"})
    assert sent == []


def test_an_http_address_of_this_machine_is_asked_past_a_proxy(server, key, monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")  # nothing answers there
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server)
    _create(claude.make_client("anthropic"))
    assert _Server.cookies == [("/v1/messages", None)]


def test_claudes_client_sends_no_cookie_back(key):
    client, sent = _call(lambda r: httpx2.Response(200, headers={"set-cookie": "cf=abcdefgh; Path=/"}, json=REPLY))
    _create(client), _create(client)
    assert [r.headers.get("cookie") for r in sent] == [None, None]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("more", [{}, {"x-should-retry": "true"}, {"x-should-retry": "true", "retry-after": "61"}])
def test_a_redirect_of_claudes_is_not_followed_and_not_tried_again(key, clock, status, more):
    client, sent = _call(lambda r: httpx2.Response(status, headers={"location": "https://other.example/x"} | more))
    r = claude.judge(ITEMS, load_config().claude, client=client)
    assert [e.split(" (")[0] for e in r.errors] == [f"HTTP {status}"] and not r.judgements
    assert [q.url.host for q in sent] == ["api.anthropic.com"]


def test_a_redirect_whose_body_fails_is_a_redirect_all_the_same(key, clock):
    """A failure while its body is read would count as a lost connection, and be tried again."""
    body = Pieces(b"x", 1, httpx2.ReadTimeout("late"))
    client, sent = _call(lambda r: httpx2.Response(307, headers={"location": "https://other.example/x"}, stream=body))
    r = claude.judge(ITEMS, load_config().claude, client=client)
    assert [e.split(" (")[0] for e in r.errors] == ["HTTP 307"] and len(sent) == 1 and body.read == 0 and body.closed


def test_a_redirect_with_a_large_body_is_a_redirect_all_the_same(key, monkeypatch):
    """Also when a transport gives the body whole."""
    monkeypatch.setattr(net, "REPLY_LIMIT", 10)
    client, _ = _call(lambda r: httpx2.Response(307, headers={"location": "https://other.example/x"}, content=b"x" * 11))
    with pytest.raises(anthropic.APIStatusError) as e:
        _create(client)
    assert claude.call_wording(e.value) == "HTTP 307" and e.value.response.content == b""


def test_no_single_call_can_ask_for_a_redirect_to_be_followed(key):
    sent = []

    def answer(request):
        sent.append(request)
        return httpx2.Response(307, headers={"location": "https://other.example/x"})

    client = claude.HttpClient(transport=httpx2.MockTransport(answer))
    reply = client.send(client.build_request("POST", "https://e.org/x"), follow_redirects=True, stream=True)
    assert reply.status_code == 307 and len(sent) == 1


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("packed", [False, True])
def test_a_reply_of_claude_past_the_limit(key, monkeypatch, status, packed):
    monkeypatch.setattr(net, "REPLY_LIMIT", 1000)
    text = json.dumps(REPLY | {"more": "x" * 1000}).encode()
    headers = {"content-type": "application/json"} | ({"content-encoding": "gzip"} if packed else {})
    client, sent = _call(lambda r: httpx2.Response(status, headers=headers, stream=httpx2.ByteStream(
        gzip.compress(text) if packed else text)))
    with pytest.raises(claude.ReplyTooLarge) as e:
        _create(client)
    assert claude.call_wording(e.value) == "reply too large" and claude.retry_wait(e.value, 0) is None and len(sent) == 1


@pytest.mark.parametrize("stream", [False, True])
def test_claudes_client_reads_no_more_than_the_limit(monkeypatch, stream):
    """Also when a stream is asked for, and when the reply is there already."""
    monkeypatch.setattr(net, "REPLY_LIMIT", 10)
    body = Pieces(b"12345", 100)
    for reply in (httpx2.Response(200, stream=body), httpx2.Response(200, content=b"12345678901")):
        client = claude.HttpClient(transport=httpx2.MockTransport(lambda request, reply=reply: reply))
        with pytest.raises(claude.ReplyTooLarge):
            client.send(client.build_request("GET", "https://e.org/x"), stream=stream)
    assert body.read == 3 and body.closed


def test_a_reply_of_claude_within_the_limit_is_as_before(key, monkeypatch):
    text = json.dumps(REPLY).encode()
    monkeypatch.setattr(net, "REPLY_LIMIT", len(text))
    client, _ = _call(lambda r: httpx2.Response(200, headers={"content-type": "application/json", "content-encoding": "gzip"},
                                               stream=httpx2.ByteStream(gzip.compress(text))))
    assert _create(client).content[0].text == "{}"
    http = client._client
    reply = http.send(http.build_request("GET", URL), stream=True)  # a caller can still go through it in pieces
    assert b"".join(reply.iter_bytes()) == text == reply.content


# ---------- recorded and replayed ----------

def test_a_sources_reply_too_large_is_recorded_and_replayed(tmp_path, monkeypatch, network, clock):  # noqa: F811
    """The first source's is, the second's is as always."""
    monkeypatch.setattr(net, "REPLY_LIMIT", 400_000)
    sources = Sources(xena_failures=0)
    network.answer = lambda r: (200, {"ETag": '"v"'}, b"x" * 400_001) if "e.org" in r.url else sources(r)
    folder, data, meta = record_run(tmp_path, write_config(tmp_path, "xena", "lean-blog", urls={"lean-blog": URL}),
                                    no_claude=True)
    first, second = [e for e in events(folder) if e["event"] == "http"]
    assert first["outcome"] == {"failure": {"kind": "too_large", "status": None}} and "reply" in second["outcome"]
    assert {s["id"]: s["status"] for s in meta["sources"]} == {"lean-blog": "error", "xena": "ok"}
    assert "reply too large" in json.dumps(meta) and "e.org" not in (data / "http_cache.json").read_text()
    assert replay_clean(tmp_path, folder, monkeypatch, network)[1] == []


def test_a_reply_of_claude_too_large_is_recorded_and_replayed(tmp_path, monkeypatch, network, clock, key):  # noqa: F811
    network.answer = Sources(xena_failures=0)
    api = ClaudeApi([lambda request: httpx2.Response(200, stream=httpx2.ByteStream(b"x" * 9_000_000))])
    monkeypatch.setattr(net, "REPLY_LIMIT", 8_000_000)
    folder, data, meta = record_run(tmp_path, write_config(tmp_path, "xena"), api)
    calls = [e for e in events(folder) if e["event"] == "claude"]
    assert calls[0]["outcome"] == {"failure": {"kind": "too_large"}} and "reply too large" in json.dumps(meta["claude"])
    out, problems = replay_clean(tmp_path, folder, monkeypatch, network)
    assert problems == []


# ---------- keys ----------

BAD = "ghp_SECRET\nVALUE"


@pytest.mark.parametrize("value,fault", [
    ("sk-ant-api03_A.b-C~!", None), ("bot@example.org", None), ("", "it is blank"),
    ("a b", "it holds white space or a line break"), ("a\nb", "it holds white space or a line break"),
    ("a\u3000b", "it holds white space or a line break"), ("a\x00b", "it holds a character that no key has"),
    ("caf\u00e9", "it holds a character that no key has"), ("a\x7f", "it holds a character that no key has")])
def test_key_fault(value, fault):
    assert keys.key_fault(value) == fault


@pytest.mark.parametrize("address,fault", [
    ("https://api.anthropic.com", None), ("https://gateway.example:8443/v1", None), ("http://localhost:8080", None),
    ("http://127.0.0.1", None), ("http://[::1]:80/x", None), ("HTTPS://Gateway.example", None),
    ("http://gateway.example", "it is no https address"), ("http://localhost.example", "it is no https address"),
    ("http://127.0.0.1.example", "it is no https address"), ("ftp://e.org", "it is no https address"),
    ("https://u:p@e.org", "it holds a user name, a password, a query or a fragment"),
    ("http://localhost@e.org", "it holds a user name, a password, a query or a fragment"),
    ("https://e.org?key=1", "it holds a user name, a password, a query or a fragment"),
    ("https://e.org#", "it holds a user name, a password, a query or a fragment"),
    ("https://.e.org", "it cannot be read"), ("https://e..org", "it cannot be read"), ("https://[v1.fe]", "it cannot be read"),
    ("https://999.1.1.1", "it cannot be read"),
    ("https://a<b", "it cannot be read"), ("https://a\\b", "it cannot be read"), ("https://e.org/\u00e9", "it cannot be read"),
    ("https://e.org:x", "it cannot be read"), ("https://[e.org", "it cannot be read"), ("https://", "it cannot be read"),
    ("e.org", "it cannot be read"), ("https://e.org/a b", "it cannot be read")])
def test_address_fault(address, fault):
    assert keys.address_fault(address) == fault


def _within(names=(*keys.CREDENTIALS, "ANTHROPIC_BASE_URL")):
    """What a run finds in the environment, and what the log says of the rest."""
    said: list[str] = []
    before = dict(os.environ)
    given = {n: before.get(n) for n in keys.CREDENTIALS}
    with keys.usable_keys(said.append):
        found = {n: os.environ[n] for n in names if n in os.environ}
        with keys.usable_keys(pytest.fail):  # a recorded run looks twice
            assert found == {n: os.environ[n] for n in names if n in os.environ}
            assert {n: keys.given(n) for n in keys.CREDENTIALS} == given
        assert {n: keys.given(n) for n in keys.CREDENTIALS} == given
    assert {n for n in before.keys() | os.environ.keys() if before.get(n) != os.environ.get(n)} == set()  # names only
    assert not keys._given
    return found, said


@pytest.mark.parametrize("name", keys.CREDENTIALS)
def test_a_key_no_request_can_carry_counts_as_missing(monkeypatch, name):
    for n in keys.CREDENTIALS:
        monkeypatch.setenv(n, "good-key")
    monkeypatch.setenv(name, BAD)
    found, said = _within()
    assert said == [f"[keys] {name} is not used: it holds white space or a line break"]
    assert found == dict.fromkeys(set(keys.CREDENTIALS) - {name}, "good-key")


def test_white_space_at_the_ends_is_left_out_and_an_empty_one_left_alone(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", " ghp_good\n")
    monkeypatch.setenv("ZULIP_EMAIL", "")
    monkeypatch.setenv("ZULIP_API_KEY", " \n")
    assert _within() == ({"GITHUB_TOKEN": "ghp_good", "ZULIP_EMAIL": ""}, ["[keys] ZULIP_API_KEY is not used: it is blank"])


@pytest.mark.parametrize("address,used", [("http://gateway.example", False), (" https://gateway.example\n", True)])
def test_a_key_meant_for_an_address_that_must_not_be_used_goes_nowhere_else(monkeypatch, address, used):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", address)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, "sk-test")
    found, _ = _within()
    assert found == {"OPENROUTER_API_KEY": "sk-test"} | ({"ANTHROPIC_BASE_URL": address.strip(), "ANTHROPIC_API_KEY": "sk-test",
                                                          "ANTHROPIC_AUTH_TOKEN": "sk-test"} if used else {})


@pytest.mark.parametrize("address", ["", " \n"])
def test_a_blank_address_counts_as_none(monkeypatch, address):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", address)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    with keys.usable_keys(pytest.fail):
        assert "ANTHROPIC_BASE_URL" not in os.environ
        assert str(claude.make_client("anthropic").base_url) == "https://api.anthropic.com"


class Looked(Exception):
    pass


@pytest.mark.parametrize("module,first", [(fetch, "load_config"), (compare_models, "Archive")])
def test_the_other_commands_look_at_the_keys_too(monkeypatch, capsys, module, first):
    monkeypatch.setenv("GITHUB_TOKEN", BAD)

    def look(*args):
        assert "GITHUB_TOKEN" not in os.environ
        raise Looked

    monkeypatch.setattr(module, first, look)
    with pytest.raises(Looked):
        module.main([])
    assert os.environ["GITHUB_TOKEN"] == BAD and "GITHUB_TOKEN is not used" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["main", "main --record", "run", "record_run"])
def test_every_way_to_start_a_run_looks_at_the_keys(tmp_path, monkeypatch, capsys, network, how):  # noqa: F811
    """A GitHub token with a line break, and a key of Claude's whose address is not encrypted: the run goes on without
    them, says so once, and shows neither."""
    monkeypatch.setenv("GITHUB_TOKEN", BAD)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gateway.example")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    sent, sources = [], Sources(xena_failures=0)
    network.answer = lambda r: sent.append("Authorization" in r.headers) or sources(r)
    config, data, bundle = write_config(tmp_path, "xena", "lean4-releases"), tmp_path / "data", tmp_path / "bundle"
    if how == "run":
        run_module.run(load_config(config), data_dir=data, now=NOW)
    elif how == "record_run":
        record.record_run(bundle, data_dir=data, config_path=config, now=NOW)
    else:
        more = ["--record", str(bundle)] if "--record" in how else []
        assert run_module.main(["--data-dir", str(data), "--config", str(config), *more]) == 0
    shown = capsys.readouterr()
    assert len(sent) == 2 and not any(sent) and json.loads((data / "meta.json").read_text())["claude"]["enabled"] is False
    assert shown.out.count("GITHUB_TOKEN is not used") == 1 == shown.out.count("ANTHROPIC_BASE_URL is not used")
    for hidden in ("SECRET", "VALUE", "gateway", "sk-test"):
        assert hidden not in shown.out + shown.err
    if bundle.exists():
        states = json.loads((bundle / "bundle.json").read_text())["credentials"]
        assert states["GITHUB_TOKEN"] == states["ANTHROPIC_API_KEY"] == "absent"


@pytest.mark.parametrize("how", ["main", "main --record"])
@pytest.mark.parametrize("name,value,address", [
    ("ANTHROPIC_API_KEY", "sk-still-a-key", "http://gateway.example"),
    ("GITHUB_TOKEN", "caf\u00e9-token", None), ("GITHUB_TOKEN", "byte-\udcff-token", None)])
def test_a_key_that_is_set_aside_is_still_looked_for(tmp_path, monkeypatch, capsys, network, how, name, value,  # noqa: F811
                                                     address):
    """It may stand in an older file or in a source's words: a line of the log that holds it is not shown, and files
    that hold it are not published."""
    monkeypatch.setenv(name, value)
    if address:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", address)
    data = tmp_path / "data"
    data.mkdir()
    (data / "archive").mkdir()
    (data / "feed.xml").write_bytes(b"<old>" + os.fsencode(value) + b"</old>")
    monkeypatch.setattr(run_module, "write_if_changed", lambda *args, **kwargs: False)

    def broken(items, validator):
        raise ValueError(f"cannot read {value}")

    monkeypatch.setattr(fetch, "prepare_items", broken)
    network.answer = Sources(xena_failures=0)
    more = ["--record", str(tmp_path / "bundle")] if "--record" in how else []
    assert run_module.main(["--data-dir", str(data), "--config", str(write_config(tmp_path, "xena")), *more]) == 1
    shown = capsys.readouterr()
    assert f"{name} in feed.xml" in shown.err and not (tmp_path / "bundle").exists()
    assert "cannot read" not in (shown.out + shown.err).replace('f"cannot read {value}"', "")


@pytest.mark.parametrize("how", ["main", "main --record"])
def test_a_key_on_two_lines_is_not_shown_by_the_log(tmp_path, monkeypatch, capsys, network, how):  # noqa: F811
    """Each of its lines alone is no key. The files are clean, so the run is good."""
    monkeypatch.setenv("GITHUB_TOKEN", BAD)

    def broken(items, validator):
        raise ValueError(f"cannot read {BAD}")

    monkeypatch.setattr(fetch, "prepare_items", broken)
    network.answer = Sources(xena_failures=0)
    more = ["--record", str(tmp_path / "bundle")] if "--record" in how else []
    assert run_module.main(["--data-dir", str(tmp_path / "data"), "--config", str(write_config(tmp_path, "xena")), *more]) == 0
    shown = capsys.readouterr()
    assert "[log] not shown, as it holds GITHUB_TOKEN" in shown.out
    assert "SECRET" not in shown.out + shown.err and "VALUE" not in shown.out + shown.err


@pytest.mark.parametrize("pair", ["bot@example.org:planted\n", "bot@example.org:planted"])
def test_an_older_file_with_the_zulip_pair_is_found_as_given_and_as_sent(tmp_path, monkeypatch, pair):
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "planted\n")
    (tmp_path / "old").write_bytes(base64.b64encode(pair.encode()))
    assert record.find_secrets(tmp_path) == ["ZULIP_EMAIL and ZULIP_API_KEY (Basic) in old"]


def test_a_blank_zulip_pair_is_not_looked_for(tmp_path, monkeypatch):
    """`:` in Basic form is `Og==`, which can stand in any text."""
    monkeypatch.setenv("ZULIP_EMAIL", " ")
    monkeypatch.setenv("ZULIP_API_KEY", "\n")
    (tmp_path / "news.json").write_bytes(b"Og== " + base64.b64encode(b" :\n"))
    assert record.find_secrets(tmp_path) == []


def _elsewhere(act):
    """What `act` raises, or None, in another thread."""
    said = []

    def tried():
        try:
            act()
            said.append(None)
        except Exception as e:
            said.append(e)

    worker = threading.Thread(target=tried)
    worker.start()
    worker.join(10)
    return said[0]


def test_the_lock_is_held_until_all_is_searched(tmp_path, monkeypatch, network):  # noqa: F811
    """A replay in another thread would put its own keys in the place of the real ones."""
    network.answer = Sources(xena_failures=0)
    refused, real = [], record._held

    def held(data, needles):
        refused.append(isinstance(_elsewhere(lambda: util.exclusive_run("other").__enter__()), RuntimeError))
        return real(data, needles)

    monkeypatch.setattr(record, "_held", held)
    for more in ([], ["--record", str(tmp_path / "bundle")]):
        refused.clear()
        assert run_module.main(["--data-dir", str(tmp_path / "data"), "--config", str(write_config(tmp_path, "xena")), *more]) == 0
        assert refused and all(refused)


@pytest.mark.parametrize("module", [fetch, compare_models])
def test_the_other_commands_wait_for_no_run_and_change_nothing_of_it(monkeypatch, capsys, module):
    monkeypatch.setenv("GITHUB_TOKEN", BAD)
    with util.exclusive_run("a run"):
        assert "already in progress" in str(_elsewhere(lambda: module.main([])))
        assert os.environ["GITHUB_TOKEN"] == BAD
    assert "[keys]" not in capsys.readouterr().out

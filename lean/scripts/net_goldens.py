"""Write the golden of the Lean tests on the transport and the clock from Python, the oracle (D69):

    python3.12 lean/scripts/net_goldens.py [--check]

tests/fixtures/lean/net.txt has a line `KIND<TAB>ARGUMENTS<TAB>ANSWER` for each question put to Python's own
code (`news/util.py`, `net.py`, `record.py`, `claude.py` and the sources). A time in the first three kinds is
a double, written as its 16 hex digits. Every other value is in the form of `quoting_goldens.py`.

- `left`: ENDS T, and `Deadline.left` at the time T.
- `allows`: ENDS T WAIT, and `Deadline.allows`.
- `limit`: CLIENT ENDS TIMEOUT T STEP. An attempt that never gets an answer, by `HttpClient.get` or by a call
  of Claude, on a clock that first reads T and STEP more at each later reading. The answer is `late` when no
  attempt started, or the attempt's limit and what it then failed with, `timeout` or `out_of_time`; for a
  source also the reading it counts from, which comes first.
- `keys`: the six credentials, and their states with the kind of sign-in for GitHub, Zulip, Anthropic and
  OpenRouter (`null`: none).
- `headers`: a reply's headers as they came, and as the code sees and a recording writes them.
- `kept`: a client and a request's headers, and those of them a recording keeps.
- `check`: a time decision with all it is about, and its attributes in a recording with the wait it asks about.
- `names`: the words Python has for something, in its order.

The rows are at each limit of the rules (D69 lists them), then random ones from a fixed seed. No row asks what
`failure_kind` makes of a connection that fails: that is for the task that reads `curl`'s errors (3d).

While the script asks, the run's clock and waits are its own, and the environment is the row's: no variable of
this machine, no `~/.netrc` and no network. Python 3.12 only, as the libraries are pinned for it. `--check`
writes nothing and exits 1 if the file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import contextlib
import io
import math
import os
import random
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterator, Sequence
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import anthropic  # noqa: E402
import httpx2  # noqa: E402
import requests  # noqa: E402
import urllib3  # noqa: E402

import generated_files  # noqa: E402
from news import claude, fetch, net, record, util  # noqa: E402
from news.config import ClaudeSettings, Source  # noqa: E402
from news.sources import FetchContext, arxiv, hackernews, zulip  # noqa: E402
from news.util import Deadline  # noqa: E402
from quoting_goldens import Number, form  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"
URL = "https://example.org/"
NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


def bits(x: float) -> str:
    return struct.pack(">d", x).hex()


def double(digits: str) -> float:
    return struct.unpack(">d", bytes.fromhex(digits))[0]


def line(kind: str, *given: Any, answer: str) -> str:
    """A row. Its arguments and its answer are texts in their form already."""
    return f"{kind}\t{' '.join(given)}\t{answer}"


# ---------- Python's surroundings ----------


@contextlib.contextmanager
def environment(**variables: str | None) -> Iterator[None]:
    """These variables and no others. (A home folder that is not there, so that no library finds a file in it.)"""
    given = {name: value for name, value in variables.items() if value is not None}
    with mock.patch.dict(os.environ, {"HOME": "/nonexistent", **given}, clear=True):
        yield


@contextlib.contextmanager
def clock(*, at: float, step: float = 0.0) -> Iterator[list[float]]:
    """The run's clock, which reads `at` and then `step` more each time. Gives the list of its readings."""
    readings: list[float] = []

    def read() -> float:
        readings.append(at + step * len(readings) if readings else at)  # -0.0 + 0.0 would be 0.0
        return readings[-1]

    with mock.patch.multiple(util, clock=read, sleep=lambda seconds: None, jitter=lambda: 0.5):
        yield readings


@contextlib.contextmanager
def checks() -> Iterator[list[tuple[str, dict[str, Any], float]]]:
    """The time decisions made inside: the name, the attributes and the wait of each."""
    seen: list[tuple[str, dict[str, Any], float]] = []
    checkpoint, allows = util.checkpoint, Deadline.allows

    def noted(name: str, attrs: dict[str, Any] | None = None) -> float:
        seen.append((name, dict(attrs or {}), 0.0))
        return checkpoint(name, attrs)

    def asked(self: Deadline, wait: float = 0.0, **named: Any) -> bool:
        answer = allows(self, wait, **named)
        seen[-1] = (*seen[-1][:2], wait)
        return answer

    with mock.patch.object(util, "checkpoint", noted), mock.patch.object(Deadline, "allows", asked):
        yield seen


class Adapter(requests.adapters.BaseAdapter):
    """Answers a source's request in the place of the network: with `status` and `headers`, or, without a
    status, never. It notes each attempt's limit."""

    def __init__(self, status: int | None = None, headers: Sequence[tuple[str, str]] = ()):
        super().__init__()
        self.status, self.headers, self.limits = status, headers, []

    def send(self, request: requests.PreparedRequest, timeout: Any = None, **_: Any) -> requests.Response:
        self.limits.append(timeout)
        if self.status is None:
            raise requests.ReadTimeout
        held = urllib3.HTTPHeaderDict()
        for name, value in self.headers:
            held.add(name, value)
        raw = urllib3.HTTPResponse(body=b"", headers=held, status=self.status, preload_content=False)
        return requests.adapters.HTTPAdapter().build_response(request, raw)

    def close(self) -> None:
        pass


class Http(net.HttpClient):
    """The sources' client on an `Adapter`, without headers of its own. It notes the reading each attempt
    counts from."""

    def __init__(self, adapter: Adapter, ends: float | None = None):
        super().__init__()
        self.session.trust_env = False  # no proxy from the environment, and no ~/.netrc
        self.session.headers.clear()
        self.session.mount("https://", adapter)
        self.deadline = Deadline(ends) if ends is not None else None
        self.started: list[float] = []

    def _attempt(self, url: str, params: Any, headers: Any, auth: Any, timeout: float, started: float, *rest: Any,
                 **named: Any) -> net.Response:
        self.started.append(started)
        return super()._attempt(url, params, headers, auth, timeout, started, *rest, **named)


class Sent(Exception):
    """A request got as far as being sent."""


# ---------- times ----------


def left(ends: float, t: float) -> str:
    with clock(at=t):
        return bits(Deadline(ends).left(check="fetch.source"))


def allows(ends: float, t: float, wait: float) -> str:
    with clock(at=t):
        return str(Deadline(ends).allows(wait, check="http.wait")).lower()


def source_limit(ends: float, timeout: float, t: float, step: float) -> str:
    adapter = Adapter()
    http = Http(adapter, ends)
    with clock(at=t, step=step) as readings, mock.patch.object(net, "ATTEMPTS", 1):
        try:
            http.get(URL, timeout=timeout)
        except net.FetchError as e:
            kind = e.kind
    assert readings == [t], "an attempt takes one reading of the clock before it is sent"
    if not adapter.limits:
        assert kind == "out_of_time"
        return "late"
    return f"{bits(http.started[0])} {bits(adapter.limits[0])} {kind}"


def claude_limit(ends: float, timeout: float, t: float, step: float) -> str:
    limits: list[float] = []

    def create(timeout: float, **_: Any) -> None:
        limits.append(timeout)
        raise anthropic.APITimeoutError(httpx2.Request("POST", URL))

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    call = claude._Call(client, "m", ClaudeSettings(), claude.StepResult(model="m", route="anthropic"), "", {},
                        claude.Judgements, Deadline(ends))
    with clock(at=t, step=step) as readings, \
            mock.patch.multiple(claude, CALL_TIMEOUT_SECONDS=timeout, CALL_RETRIES=0):
        try:
            call._send({})
        except claude.CallFailed as e:
            kind = {claude.OUT_OF_TIME: "out_of_time", "timed out": "timeout"}[e.wording]
    assert readings == [t], "a call takes one reading of the clock before it is sent"
    return f"{bits(limits[0])} {kind}" if limits else "late"


def time_rows(ends: float, t: float, wait: float, timeout: float, step: float = 0.25) -> Iterator[str]:
    yield line("left", bits(ends), bits(t), answer=left(ends, t))
    yield line("allows", bits(ends), bits(t), bits(wait), answer=allows(ends, t, wait))
    limits = [(client, limit(ends, timeout, t, step)) for client, limit in (("sources", source_limit), ("claude", claude_limit))]
    for client, answer in limits:
        yield line("limit", client, *map(bits, (ends, timeout, t, step)), answer=answer)
    # The Lean backend has one function for both.
    assert limits[0][1].split(" ")[-2:] == limits[1][1].split(" ")[-2:], (ends, t, timeout)


def around(x: float) -> list[float]:
    """`x` and the doubles on either side of it."""
    return [math.nextafter(x, -math.inf), x, math.nextafter(x, math.inf)]


def limit_rows() -> Iterator[str]:
    """Each limit of each rule, and a step to either side."""
    for ends in (150.0, 480.0, 1150.7, 12345.678901 + 540 - 60):
        for wait, timeout in ((0.0, 20.0), (2.0, 60.0), (3.0, 1.0), (0.4375, 120.0), (59.9, 7.0)):
            for t in (*around(ends - 1), *around(ends - 1 - wait), *around(ends - timeout), *around(ends), ends - 100, ends - 200, ends + 5):
                yield from time_rows(ends, t, wait, timeout)
    # At 0 the time left is `ends` itself, so that these are the doubles beside 1 and beside the timeout. (Further
    # on, a step of the clock is a hundred steps there.)
    for ends, wait in (*((x, 0.0) for x in around(1.0)), *((x, 2.0) for x in around(3.0)), *((x, 0.0) for x in around(20.0))):
        yield from time_rows(ends, 0.0, wait, 20.0)
    yield line("left", bits(-0.0), bits(0.0), answer=left(-0.0, 0.0))  # the difference is -0.0, and Python gives 0.0
    # The same steps in another order would decide otherwise: the wait added to the time, or to the second that
    # must be left; or taken off the end first, which says yes in place of no, and no in place of yes.
    for ends, t, wait in ((480.0, 478.591375, 0.408625), (150.0, 133.691, 15.309), (150.0, 142.889, 6.111), (150.0, 127.777, 21.223)):
        yield from time_rows(ends, t, wait, 20.0)


def random_time_rows(r: random.Random, rounds: int) -> Iterator[str]:
    for _ in range(rounds):
        ends = r.choice([150.0, 480.0, r.random() * 1e5 + 150, r.random() * 1e5 + 540 - 60])
        wait = r.choice([0.0, 2.0, 3.0, 0.5 * (1 - 0.25 * r.random()), r.random() * 60])
        timeout = r.choice([20.0, 60.0, 120.0, float(r.randrange(1, 121))])
        t = r.choice([ends - 1, ends - wait - 1, ends - timeout, ends, ends - r.random() * 200, ends + 5])
        for _ in range(r.randrange(5)):
            t = math.nextafter(t, r.choice([-math.inf, math.inf]))
        yield from time_rows(ends, t, wait, timeout, r.choice([0.25, r.random() * 30]))


# ---------- sign-ins ----------


def github_auth() -> list[str]:
    return record.source_request(Http(Adapter()), URL, None, net.github_headers(), None, 20.0)["auth"]


def zulip_auth() -> list[str]:
    """That of the source's first request; none when it makes no request."""
    pairs: list[tuple[str, str]] = []

    def get(*_: Any, auth: tuple[str, str], **__: Any) -> None:
        pairs.append(auth)
        raise Sent

    source = Source(id="zulip", name="Zulip", kind="zulip", type="lean")
    with contextlib.suppress(Sent, net.FetchError):
        zulip.fetch(source, SimpleNamespace(http=SimpleNamespace(get=get), now=NOW))
    return record.source_request(Http(Adapter()), URL, None, {}, pairs[0], 20.0)["auth"] if pairs else []


def claude_auth(route: str) -> list[str]:
    """That of a request on this route, when the run can come to use it."""
    first = claude.api_route()
    step = claude._Requests(claude.JudgeResult(model="m", route=first), ClaudeSettings(), "m", object(), object(), "", {},
                            claude.Judgements)
    if not (first == route or route == "openrouter" and step.can_fall_back):
        return []
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        raise Sent

    # The SDK says on standard error which of two made-up keys it takes.
    with contextlib.redirect_stderr(io.StringIO()):
        client = claude.make_client(route, http_client=claude.HttpClient(transport=httpx2.MockTransport(handle)))
    with contextlib.suppress(Sent, anthropic.APIError):
        client.messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}])
    return record.claude_request(seen[0])[0]["auth"]


def key_row(values: list[str | None]) -> str:
    """The credentials in the order of CREDENTIALS."""
    with environment(**dict(zip(record.CREDENTIALS, values, strict=True))):
        states = [record._credential_state(name) for name in record.CREDENTIALS]
        kinds = [github_auth(), zulip_auth(), claude_auth("anthropic"), claude_auth("openrouter")]
    assert all(len(kind) <= 1 for kind in kinds), kinds
    return line("keys", form(values), answer=f"{form(states)} {form([kind[0] if kind else None for kind in kinds])}")


# Made up: nothing here opens anything. White space as Python takes it, and what only looks like it.
KEYS = [None, "", " ", "\t\r\n\x0b\x0c", "\x1c\x1f", "\x85\u00a0", "\u3000", "\u2003 \u2028", "k", " k ", "k\n", "\u3000k", "\u200b", "\ufeff",
        "\x01", "\u00e9"]


def key_rows() -> Iterator[str]:
    size = len(record.CREDENTIALS)
    for n in range(size):
        for value in KEYS:
            yield key_row([value if n == k else None for k in range(size)])
            yield key_row([value if n == k else "k" for k in range(size)])
    r = random.Random(69)
    for _ in range(60):
        yield key_row([r.choice([None, "", " ", "\u3000", "k", "\u00e9"]) for _ in range(size)])


# ---------- headers ----------


def header_row(raw: list[tuple[str, str]]) -> str:
    """A reply's headers, by the sources' client, and by Claude's where a name is one that client can read."""
    http = Http(Adapter(404, raw))
    with clock(at=0.0):
        try:
            http.get(URL)
        except net.FetchError as e:
            assert e.reply is not None
            seen = record._reply_headers(e.reply[1])
    if all(name.isascii() for name, _ in raw):
        reply = httpx2.Response(200, headers=[(name.encode(), value.encode()) for name, value in raw])
        assert list(record._reply_headers(reply.headers).items()) == list(seen.items()), raw
    return line("headers", form([list(pair) for pair in raw]), answer=form([list(pair) for pair in seen.items()]))


def header_rows() -> Iterator[str]:
    names = ["ETag", "etag", "Set-Cookie", "SET-COOKIE", "Set-Cookie2", "X-One", "x-one", "Retry-After"]
    for raw in ([], [("ETag", '"a"')], [("etag", "a"), ("ETag", "b"), ("X", "1")], [("A", "1"), ("b", "2"), ("a", "3"), ("A", "1")],
                [("Set-Cookie", "k=v")], [("Set-Cookie", "a=b"), ("X", "1"), ("set-cookie", "c=d"), ("SET-COOKIE", "e=f")],
                [("X", "1"), ("SET-COOKIE", ""), ("Set-Cookie2", "a=b")], [("X-Set-Cookie", "a=b")],
                [("\u00c9-Test", "one"), ("\u00e9-test", "two")], [("A", ""), ("a", "")], [("A", "b, c"), ("a", "d")],
                [("ETag", '"\u00e9\u00ff"')], [("Last-Modified", "Mon, 01 Jan 2035 00:00:00 GMT")]):
        yield header_row(raw)
    r = random.Random(70)
    for _ in range(60):
        yield header_row([(r.choice(names), r.choice(["", "a", "b=c; Path=/", "1, 2"])) for _ in range(r.randrange(7))])


# The headers a caller can give, as they are usually written, and others that no recording keeps.
GIVEN = ("Accept", "anthropic-beta", "anthropic-version", "Content-Type", "If-Modified-Since", "If-None-Match", "User-Agent",
         "X-GitHub-Api-Version")
OTHERS = {"Authorization": "Bearer k", "Cookie": "a=b", "X-Api-Key": "k", "Accept-Encoding": "gzip", "X-Stainless-Lang": "python"}


def kept_rows() -> Iterator[str]:
    """Each header alone, each left out, all and none; `accept` is always there."""
    others = GIVEN[1:]
    for names in [GIVEN, GIVEN[:1], *((GIVEN[0], n) for n in others), *((GIVEN[0], *(o for o in others if o != n)) for n in others)]:
        given = {name: f"{n} of {len(names)}" for n, name in enumerate(names)}
        sent = {**given, **OTHERS}
        kept = {
            "sources": record.source_request(Http(Adapter()), URL, None, sent, None, 20.0)["headers"],
            "claude": record.claude_request(httpx2.Request("POST", URL, headers=sent, content=b"{}"))[0]["headers"]}
        for client, headers in kept.items():
            yield line("kept", form(client), form({name.lower(): value for name, value in given.items()}), answer=form(headers))


# ---------- time decisions ----------


def check_row(name: str, attrs: dict[str, Any], wait: float, **more: Any) -> str:
    """`more` is what the decision is about and the attributes do not have, or have in another form."""
    def spelled(values: dict[str, Any]) -> str:
        return form({key: Number(repr(value)) if isinstance(value, float) else value for key, value in values.items()})
    return line("check", form(name), spelled({**attrs, **more}), answer=f"{spelled(attrs)} {wait!r}")


def full_page() -> bytes:
    """A first page of arXiv's reply after which the second is asked for."""
    entry = "<entry><id>http://arxiv.org/abs/2612.%05d</id><title>t</title><published>2026-12-28T00:00:00Z</published></entry>"
    return ('<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>'
            + "".join(entry % n for n in range(arxiv.PAGE_SIZE)) + "</feed>").encode()


def fetch_stage(source: Source) -> None:
    """The fetch loop as it comes to this source, with no time left, as in the two below."""
    http = SimpleNamespace(discard=lambda: None)
    fetch.fetch_sources(SimpleNamespace(keywords=[], enabled_sources=[source]), http, {}, NOW, deadline=Deadline(0.0), log=lambda text: None)


def keyword_searches(source: Source) -> None:
    keywords = [SimpleNamespace(phrase="Lean 4"), SimpleNamespace(phrase='"\u00e9"')]
    hackernews.fetch(source, FetchContext(None, NOW, keywords, {}, deadline=Deadline(0.0)))


def second_page(source: Source) -> None:
    http = SimpleNamespace(get=lambda *_, **__: net.Response(URL, 200, full_page()))
    arxiv.fetch(source, FetchContext(http, NOW, [], {}, deadline=Deadline(0.0)))


def source_checks() -> Iterator[str]:
    # The address as the source asked for it: the parameters are not in it, and a user part is taken out.
    for url in (URL, "https://user:pass@example.org/a?b=c@d#e", "https://a@b@example.org", "https://example.org/\ud800/x",
                "https://\ud83d@example.org/\ude00", "https://example.org/\ud83d\ude00"):
        with clock(at=0.0), checks() as seen, contextlib.suppress(net.FetchError):
            Http(Adapter(), 150.0).get(url, params={"q": "a b"})
        for name, attrs, wait in seen:
            yield check_row(name, attrs, wait, url=url)
    # Two sources, so that neither's name can stand for the other's.
    for name in ("some-source", "another"):
        source = Source(id=name, name="S", kind="k", type="news", enabled=True)
        for run in (fetch_stage, keyword_searches, second_page):
            with clock(at=0.0), checks() as seen, contextlib.suppress(net.FetchError):
                run(source)
            assert seen
            for check, attrs, wait in seen:
                yield check_row(check, attrs, wait, **({"pause": wait} if check == "arxiv.second_page" else {}))


def claude_checks() -> Iterator[str]:
    """Both steps, with a server that fails each time: a retry, and the switch to OpenRouter."""
    def create(**_: Any) -> None:
        raise anthropic.APIConnectionError(request=httpx2.Request("POST", URL))

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    items = [{"id": str(n), "source": "s", "title": "t", "published": "2026-12-28T00:00:00Z"} for n in range(3)]
    for step in (lambda: claude.judge(items, ClaudeSettings(), client, fallback_client=client, deadline=Deadline(480.0)),
                 lambda: claude.judge(items[:2], ClaudeSettings(), client, fallback_client=client, deadline=Deadline(480.0)),
                 lambda: claude.match(items[:1], items, ClaudeSettings(), client, fallback_client=client, deadline=Deadline(480.0))):
        with environment(ANTHROPIC_API_KEY="k", OPENROUTER_API_KEY="k"), clock(at=0.0), checks() as seen:
            step()
        for name, attrs, wait in seen:
            yield check_row(name, attrs, wait)


# ---------- the file ----------

NAMES: dict[str, Callable[[], Any]] = {
    "credentials": lambda: record.CREDENTIALS, "states": lambda: record.CREDENTIAL_STATES,
    "failures of sources": lambda: record.SOURCE_FAILURES, "failures of claude": lambda: record.CLAUDE_FAILURES,
    "a cookie": lambda: [record.COOKIE_PLACEHOLDER]}


def rows() -> Iterator[str]:
    yield from limit_rows()
    yield from random_time_rows(random.Random(68), 150)
    yield from key_rows()
    yield from header_rows()
    yield from kept_rows()
    yield check_row("run.start", {}, 0.0)
    yield from source_checks()
    yield from claude_checks()
    for what, words in NAMES.items():
        yield line("names", form(what), answer=form(list(words())))


def contents() -> dict[str, bytes]:
    # No run of this process may meet the clock and the environment of the rows (the test suite calls this).
    with util.exclusive_run("net_goldens"), environment():
        if util.session() is not None:
            raise SystemExit("net_goldens: a run is being recorded or replayed in this process")
        lines = dict.fromkeys(rows())  # each once, in this order
    return {"net.txt": "".join(row + "\n" for row in lines).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/net_goldens.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"net_goldens: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # other scripts' goldens are there too
    if remove:
        print(f"net_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"net_goldens: missing or stale: {', '.join(stale)} (run python3.12 lean/scripts/net_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""HTTP client: deadlines, retries, a plain User-Agent, and conditional requests."""

from __future__ import annotations

import os
import re
from http.cookiejar import DefaultCookiePolicy
from dataclasses import dataclass, field
from typing import Any, Callable

import requests
import urllib3.exceptions
from requests.adapters import HTTPAdapter
from requests.hooks import default_hooks
from urllib3.util.retry import Retry

from news import util
from news.util import MIN_ATTEMPT_SECONDS, Deadline, clip

USER_AGENT = "baif-news-bot/1.0 (+https://github.com/Beneficial-AI-Foundation/ai-formalization-news)"
TIMEOUT_SECONDS = 20  # each attempt's limit, connect and body together, unless a source sets its own
ATTEMPTS = 3
# Before the second and the third attempt (what urllib3's Retry with backoff_factor=1 waited).
# A server's Retry-After is ignored: it may ask for an hour, which would use up the run.
RETRY_WAITS = (0.0, 2.0)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Body reads return as soon as some bytes arrive (`read1`), so the attempt's limit is checked
# between them even when a server sends one byte at a time.
CHUNK_BYTES = 65536
# The most a reply may hold, unpacked (D74). All 93 replies of one run were 17 MB together, while 300 kB sent can
# unpack to 300 MB.
REPLY_LIMIT = 32 * 1024 * 1024

# How a request failed, in the words `meta.json` shows (`request to {url} failed: {phrase}`);
# a status of 400 or more reads `HTTP {status} from {url}` instead (kind "http"), and a reply
# that a source cannot read has the source's own fixed words (kind "reply").
PHRASES = {
    "connect": "could not connect",  # DNS, refused, TLS
    "timeout": "timed out",
    "broken": "connection lost",
    "redirects": "too many redirects",
    "address": "invalid address",
    "out_of_time": "time budget used up",
    "too_large": "reply too large",  # more than REPLY_LIMIT
}
RETRIED_KINDS = frozenset({"connect", "timeout", "broken"})  # and kind "http" with a status in RETRY_STATUSES


class FetchError(RuntimeError):
    """A source could not be fetched or parsed. `kind` says how (see PHRASES); the message is
    fixed wording of our own, never a library's text."""

    def __init__(self, message: str, http_status: int | None = None, kind: str = "reply"):
        super().__init__(message)
        self.http_status = http_status
        self.kind = kind
        # For a status of 400 or more, the reply's final address and headers, which a recording
        # keeps (D55); the code itself reads neither.
        self.reply: tuple[str, dict[str, str]] | None = None


_USERINFO = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/?#]*@")


# A source's error in meta.json has at most this many characters (fetch_sources cuts there).
ERROR_LIMIT = 300


def without_userinfo(url: str) -> str:
    """`url` without a user name or password before the host: everything up to the last @
    between // and the next /, ? or # is dropped."""
    return _USERINFO.sub(r"\1", url)


def shown_url(url: str, room: int = ERROR_LIMIT) -> str:
    """`url` for an error that `meta.json` publishes: trimmed of white space at either end (as
    `requests` trims it before sending), then without a user name or password before the host
    (`without_userinfo`), then cut to `room` characters, so the error keeps its reason. The query
    is kept, so a source's address must not carry a key there (README)."""
    return clip(without_userinfo(url.strip()), room)


def request_failed(url: str, kind: str, http_status: int | None = None) -> FetchError:
    frame = ("request to ", f" failed: {PHRASES[kind]}")
    shown = shown_url(url, ERROR_LIMIT - len(frame[0]) - len(frame[1]))
    return FetchError(frame[0] + shown + frame[1], http_status, kind)


def status_failed(url: str, status: int) -> FetchError:
    prefix = f"HTTP {status} from "
    return FetchError(prefix + shown_url(url, ERROR_LIMIT - len(prefix)), http_status=status, kind="http")


def failure_kind(error: BaseException) -> str:
    """The kind of a failed attempt, from the exception `requests` (or, while the body is read,
    urllib3) raised. A timeout is checked before a connection error: ConnectTimeout is both."""
    if isinstance(error, requests.TooManyRedirects):
        return "redirects"
    if isinstance(error, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema,
                          requests.exceptions.InvalidSchema, requests.exceptions.URLRequired)):
        return "address"
    if isinstance(error, (requests.Timeout, urllib3.exceptions.TimeoutError, TimeoutError)):  # the last is socket's
        return "timeout"
    if isinstance(error, requests.ConnectionError) and not isinstance(error, requests.exceptions.SSLError):
        # Raised for a connection that broke after it was made too (urllib3's ProtocolError), and
        # for a read that timed out inside `requests` (ReadTimeoutError).
        reason = error.args[0] if error.args else None
        reason = getattr(reason, "reason", reason)
        # A refused connection or an unknown host: in urllib3 2 a TimeoutError too, so asked first.
        if isinstance(reason, urllib3.exceptions.NewConnectionError):
            return "connect"
        if isinstance(reason, urllib3.exceptions.TimeoutError):
            return "timeout"
        return "broken" if isinstance(reason, urllib3.exceptions.ProtocolError) else "connect"
    if isinstance(error, requests.exceptions.SSLError):
        return "connect"
    return "broken"  # a reply cut short or not decodable, or any other failure on the way


def no_cookies() -> DefaultCookiePolicy:
    """The policy of a cookie jar that takes no cookie and sends none (D74): no source needs one, and a run starts
    without any. What a reply's Set-Cookie holds is still searched for before anything is published (news/record.py)."""
    return DefaultCookiePolicy(allowed_domains=[])


def leave_redirect_body(response: requests.Response, *args: Any, **kwargs: Any) -> None:
    """A response hook: a redirect that is followed is closed with its body unread. `requests` would read all of it,
    whatever its size, and use none."""
    if response.is_redirect and response.headers.get("location"):
        response.close()


def attempt_limit(timeout: float, left: float | None) -> float:
    """An attempt's limit: `timeout`, or the time `left` before the deadline when that is shorter."""
    return left if left is not None and left < timeout else timeout


def body_socket(raw: Any) -> Any:
    """The socket a reply's body is read from, or None once the body has ended. http.client's
    reader holds it (`raw._fp.fp.raw._sock`) whether or not the connection stays open; urllib3's
    connection keeps it (`raw.connection.sock`) only while the connection may be reused."""
    reader = getattr(getattr(raw, "_fp", None), "fp", None)
    sock = getattr(getattr(reader, "raw", None), "_sock", None)
    return sock if sock is not None else getattr(getattr(raw, "connection", None), "sock", None)


@dataclass
class Response:
    url: str
    status: int
    content: bytes
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def not_modified(self) -> bool:
        return self.status == 304

    def validators(self) -> dict[str, str]:
        out = {}
        if self.headers.get("etag"):
            out["etag"] = self.headers["etag"]
        if self.headers.get("last-modified"):
            out["last_modified"] = self.headers["last-modified"]
        return out


class HttpClient:
    """Thin wrapper over requests.Session, with our own retries and deadline.

    `validators` maps a cache key (normally the URL) to the ETag and
    Last-Modified values from the last successful fetch. Sources send them back
    with If-None-Match and If-Modified-Since. New validators are collected in
    `pending` and only stored by the caller after the response parsed cleanly,
    so a parse failure never hides items behind a 304 on the next run.

    `deadline` is the end of the phase the client serves (the fetch stage sets it): every
    attempt and wait is cut to the time left (`_attempt` says what can still pass it), and a
    request that cannot finish by then fails with `time budget used up`.
    """

    def __init__(self, validators: dict[str, dict[str, str]] | None = None, session: requests.Session | None = None):
        self.validators = validators if validators is not None else {}
        self.pending: dict[str, dict[str, str]] = {}
        self.session = self._without_retries(session) if session is not None else self._make_session()
        # A supplied session may hold cookies, or hooks that read a body before it is measured. (A replay fills the
        # jar later.)
        self.session.cookies.clear()
        self.session.cookies.set_policy(no_cookies())
        self.session.headers.pop("Cookie", None)
        self.session.hooks = default_hooks()
        self.deadline: Deadline | None = None

    @staticmethod
    def _without_retries(session: requests.Session) -> requests.Session:
        """A supplied session's `requests` adapters set to make no retries of their own, which
        would sleep outside the deadline and multiply ATTEMPTS. Other adapters are left alone."""
        for adapter in session.adapters.values():
            if isinstance(adapter, HTTPAdapter):
                adapter.max_retries = Retry(0, read=False)
        return session

    @staticmethod
    def _make_session() -> requests.Session:
        # The adapters' default makes no retries; `get` retries in its own loop, which can cap
        # every attempt and wait by the deadline (urllib3's Retry cannot).
        s = requests.Session()
        s.headers["User-Agent"] = USER_AGENT
        return s

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        conditional: bool = True,
        auth: tuple[str, str] | None = None,
        timeout: float | None = None,
    ) -> Response:
        """Up to ATTEMPTS attempts, waiting RETRY_WAITS between them. A failure to connect, a
        timeout, a reply cut short and a status in RETRY_STATUSES are retried; any other status
        of 400 or more, too many redirects, an invalid address and a reply too large are not. Each attempt, connect
        and body together, is limited to `timeout` (TIMEOUT_SECONDS by default) or to the time
        left before the deadline, whichever is shorter; no attempt starts with less than
        MIN_ATTEMPT_SECONDS left, and no wait is started that would leave less."""
        hdrs = dict(headers or {})
        key = url if not params else url + "?" + "&".join(f"{k}={v}" for k, v in sorted(params.items()))
        if conditional:
            cached = self.validators.get(key) or {}
            if cached.get("etag"):
                hdrs["If-None-Match"] = cached["etag"]
            if cached.get("last_modified"):
                hdrs["If-Modified-Since"] = cached["last_modified"]
        timeout = timeout or TIMEOUT_SECONDS
        last_status: int | None = None  # only the status is kept: a failed attempt's body is let go
        for attempt in range(ATTEMPTS):
            if attempt:
                wait = RETRY_WAITS[attempt - 1]
                if self.deadline is not None and not self.deadline.allows(
                        wait, check="http.wait", attrs={"url": without_userinfo(url), "wait": wait}):
                    raise request_failed(url, "out_of_time", last_status)
                util.sleep(wait)
            # One reading of the clock, after any wait, decides both whether the attempt may
            # start and its limit (a wait can end late).
            started = util.checkpoint("http.attempt", {"url": without_userinfo(url)})
            left = self.deadline.at - started if self.deadline is not None else None
            if left is not None and left < MIN_ATTEMPT_SECONDS:
                raise request_failed(url, "out_of_time", last_status)
            try:
                # While a run is recorded the attempt is written down; in a replay the recorded
                # outcome is served instead, and nothing is sent (news.record, D55).
                session = util.session()
                if session is None:
                    resp = self._attempt(url, params, hdrs, auth, timeout, started, left)
                else:
                    resp = session.http_attempt(self, url, params, hdrs, auth, timeout, started, left)
            except FetchError as e:
                retried = e.kind in RETRIED_KINDS or (e.kind == "http" and e.http_status in RETRY_STATUSES)
                if not retried or attempt == ATTEMPTS - 1:
                    raise
                last_status = e.http_status
                continue
            # Only an accepted attempt stages its validators.
            if conditional and resp.status == 200 and resp.validators():
                self.pending[key] = resp.validators()
            return resp
        raise AssertionError("unreachable")

    def prepare(self, url: str, params: dict[str, Any] | None, headers: dict[str, str],
                auth: tuple[str, str] | None) -> requests.PreparedRequest:
        """An attempt's first hop as `requests.Session.get` would prepare it: the session's headers and
        authentication merged in. `_attempt` sends this very object, and a recording or replay
        describes it (news/record.py, D55)."""
        prepared = self.session.prepare_request(requests.Request("GET", url, headers=headers, data={},
                                                                 params=params or {}, auth=auth))
        # Each request has a jar of its own, by which `requests` takes a redirect's cookies and sends them on.
        prepared._cookies.set_policy(no_cookies())
        return prepared

    def _attempt(self, url: str, params: dict[str, Any] | None, headers: dict[str, str],
                 auth: tuple[str, str] | None, timeout: float, started: float, left: float | None,
                 observe: Callable[[requests.PreparedRequest], None] | None = None) -> Response:
        """One attempt, limited as a whole to `timeout` or to the time `left` before the
        deadline, whichever is shorter, counted from `started`. A timeout while the time left
        set the limit reads `time budget used up`, otherwise `timed out`.

        Connecting, the headers and any redirects happen inside `requests`: each socket operation
        there, on each redirect hop, gets the whole limit, and looking up the host's address is
        not limited by it at all. The body is read here: before each read the socket's timeout is
        set to what is left of the limit (a read that must take several packets before it can
        decode anything gives each of them that time). The clock is checked when the headers
        are in, before a status is read, and again after the response is closed, before it is
        accepted: a reply past the limit fails like a late body, whatever its status. A body of more
        than REPLY_LIMIT, unpacked, fails as soon as that much has come, and the body of a redirect is
        not read at all.

        The request is prepared (`prepare`) and sent with the session's own settings, as
        `session.get` does; `observe`, when given, sees the prepared request just before it is sent."""
        capped = left is not None and left < timeout
        limit = attempt_limit(timeout, left)
        timed_out = "out_of_time" if capped else "timeout"
        end = started + limit
        try:
            prepared = self.prepare(url, params, headers, auth)
            prepared.hooks.setdefault("response", []).append(leave_redirect_body)
            if observe is not None:
                observe(prepared)
            settings = self.session.merge_environment_settings(prepared.url, {}, True, None, None)
            r = self.session.send(prepared, timeout=limit, allow_redirects=True, **settings)
        except requests.RequestException as e:
            kind = failure_kind(e)
            raise request_failed(url, timed_out if kind == "timeout" else kind) from e
        try:
            if util.clock() >= end:  # the headers came too late: no status counts
                raise request_failed(url, timed_out)
            if r.status_code >= 400:
                error = status_failed(url, r.status_code)
                error.reply = (r.url, {k.lower(): v for k, v in r.headers.items()})
                raise error
            body = bytearray()  # not a list of pieces: a server may send one byte at a time
            while True:
                remaining = end - util.clock()
                if remaining <= 0:
                    raise request_failed(url, timed_out)
                sock = body_socket(r.raw)
                if sock is not None:
                    sock.settimeout(remaining)
                try:
                    chunk = r.raw.read1(CHUNK_BYTES, decode_content=True)
                except (urllib3.exceptions.HTTPError, requests.RequestException, OSError) as e:
                    kind = failure_kind(e)
                    raise request_failed(url, timed_out if kind == "timeout" else kind) from e
                if not chunk:
                    break
                body += chunk
                if len(body) > REPLY_LIMIT:
                    raise request_failed(url, "too_large")
            resp = Response(url=r.url, status=r.status_code, content=bytes(body),
                            headers={k.lower(): v for k, v in r.headers.items()})
        finally:
            r.close()
        if util.clock() >= end:  # the end of the body, or closing, came too late
            raise request_failed(url, timed_out)
        return resp

    def commit(self) -> None:
        self.validators.update(self.pending)
        self.pending = {}

    def discard(self) -> None:
        self.pending = {}


def github_headers() -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h

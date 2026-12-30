"""Small helpers for time, text and items."""

from __future__ import annotations

import calendar
import html
import json
import random
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# The most characters a quoted link or Zulip topic, and a quoted key or id, takes in a problem
# line or error, so the line keeps its reason within its limit (a source's warning has 300).
LINK_LIMIT = 80
NAME_LIMIT = 60

# No request starts with less time than this left before its phase's end: it could hardly do
# anything in less, and a retry that cannot run is better not waited for.
MIN_ATTEMPT_SECONDS = 1.0


def clock() -> float:
    """Seconds on a monotonic clock, for the run's deadlines. Read through the module (`util.clock()`),
    so tests can replace it, and a recording or replay can route it (`start_session`)."""
    return time.monotonic()


def sleep(seconds: float) -> None:
    """Wait before a retry or between pages. Read through the module, like `clock`, so no test
    waits in real time."""
    time.sleep(seconds)


def wall_clock() -> float:
    """Seconds since the epoch, for a Retry-After given as an HTTP date. Replaceable like `clock`."""
    return time.time()


def jitter() -> float:
    """A number from 0 up to 1, for the random part of a Claude retry's wait. Replaceable like
    `clock`, so a test (and a replay) can fix the wait before it is checked against the
    deadline."""
    return random.random()


# The recording or replay of the current run (news.record), or None (D55).
_session: Any = None
_replaced: tuple[Any, ...] | None = None
# One run per process (D55): `run`, a recording and a replay each hold this lock throughout, so no
# two of them share the session above, the replay's environment or its network guard.
_RUN_LOCK = threading.RLock()


@contextmanager
def exclusive_run(what: str, error: type[Exception] = RuntimeError) -> Iterator[None]:
    """Hold the process's run lock, or raise `error` at once, before anything changes, when another
    thread holds it. The same thread may enter again (a recording runs `run` inside it)."""
    if not _RUN_LOCK.acquire(blocking=False):
        raise error(f"{what}: another run, recording or replay is already in progress in this process")
    try:
        yield
    finally:
        _RUN_LOCK.release()


def session() -> Any:
    """The recording or replay of the current run, or None: `HttpClient` and `claude.make_client`
    ask it to record or serve their requests."""
    return _session


def start_session(new: Any) -> None:
    """Route `clock`, `sleep`, `wall_clock` and `jitter` through `new` (a `news.record` Recorder or
    Replayer) until `end_session`. `new.bind` receives the four functions as they are now, which
    a recording reads (a test's fake clock included); `checkpoint` goes to `new.check`."""
    global _session, _replaced, clock, sleep, wall_clock, jitter
    if _session is not None:
        raise RuntimeError("a recording or replay is already running")
    _replaced = (clock, sleep, wall_clock, jitter)
    new.bind(*_replaced)
    _session = new
    clock, sleep, wall_clock, jitter = new.clock, new.sleep, new.wall_clock, new.jitter


def end_session() -> None:
    """Put back the four functions `start_session` replaced."""
    global _session, _replaced, clock, sleep, wall_clock, jitter
    if _replaced is not None:
        clock, sleep, wall_clock, jitter = _replaced
    _session = _replaced = None


def checkpoint(check: str, attrs: dict[str, Any] | None = None) -> float:
    """The clock at a time decision named `check`, which `attrs` (JSON values) tell apart from the
    others of its name (docs/LEAN_BACKEND.md, "Recordings", lists them). It is `clock()`, except
    that a recording also writes it down and a replay gives the recorded time instead (D55)."""
    if _session is not None:
        return _session.check(check, dict(attrs or {}))
    return clock()


@dataclass(frozen=True)
class Deadline:
    """A point on `clock()` by which a phase of the run must end. Every request, retry and wait
    in that phase takes the time left, so none of them outlasts it. Each reading of the time
    left is a time decision with a name and attributes (`checkpoint`)."""

    at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(clock() + seconds)

    def left(self, *, check: str, attrs: dict[str, Any] | None = None) -> float:
        return max(0.0, self.at - checkpoint(check, attrs))

    def passed(self, *, check: str, attrs: dict[str, Any] | None = None) -> bool:
        return checkpoint(check, attrs) >= self.at

    def allows(self, wait: float = 0.0, *, check: str, attrs: dict[str, Any] | None = None) -> bool:
        """Whether a request that starts after waiting `wait` seconds still has MIN_ATTEMPT_SECONDS."""
        return self.at - checkpoint(check, attrs) - wait >= MIN_ATTEMPT_SECONDS


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    d = dt.astimezone(timezone.utc)
    # strftime("%Y") does not pad years below 1000 ("1-01-01"); some feeds date pages 1 Jan 0001.
    return f"{d.year:04d}-{d:%m-%dT%H:%M:%S}Z"


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except OverflowError:
        # The offset takes it outside years 1 to 9999 in UTC: unreadable, like any bad date.
        return None


def from_struct_time(st: time.struct_time | None) -> datetime | None:
    """feedparser gives UTC struct_time values; turn one into an aware datetime."""
    if not st:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)
    except (OverflowError, ValueError):
        return None


_DECIMAL_REFERENCE_RE = re.compile(r"&#([0-9]+)(;?)")

def _unescape(text: str) -> str:
    """`html.unescape`, without CPython's limit on converting digits.

    A decimal character reference of more than 4,300 digits makes
    `html.unescape` raise ValueError, where a hexadecimal one is read fine.
    Decimal references are first written in their shortest form, leading
    zeros dropped, and a value past the last character (U+10FFFF) as
    `&#1114112;`, which unescape reads as U+FFFD, as it does a hexadecimal
    reference past the end. Every other reference is left for
    `html.unescape` to read as before.
    """

    def shortest(match: re.Match[str]) -> str:
        digits = match.group(1).lstrip("0") or "0"
        if len(digits) > 7 or int(digits) > 0x10FFFF:
            digits = "1114112"
        return f"&#{digits}{match.group(2)}"

    return html.unescape(_DECIMAL_REFERENCE_RE.sub(shortest, text))


def strip_html(text: str | None) -> str:
    """Remove tags, decode entities and collapse whitespace."""
    if not text:
        return ""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", " ", text)
    text = _TAG_RE.sub("", text)
    text = _unescape(text)
    return _WS_RE.sub(" ", text).strip()


def clean_line(text: str | None) -> str:
    return _WS_RE.sub(" ", _unescape(text or "")).strip()


def truncate(text: str, limit: int) -> str:
    """Cut text to at most `limit` characters, on a word boundary when possible."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,.;:-") + "…"


def make_item(
    *,
    source_id: str,
    source_name: str,
    type_: str,
    title: str,
    url: str,
    published: datetime | None,
    fetched: datetime,
    authors: list[str] | None = None,
    text: str = "",
    text_limit: int = 600,
) -> dict[str, Any]:
    """Build an item in the common schema. `id` is filled in later by dedup."""
    pub = published or fetched
    if pub > fetched:  # a feed dated in the future would pin itself to the top
        pub = fetched
    return {
        "id": "",
        "type": type_,
        "source": source_name,
        "source_id": source_id,
        "title": clean_line(title)[:500] or "(untitled)",
        "url": url,
        "authors": [clean_line(a) for a in (authors or []) if clean_line(a)][:20],
        "published": iso(pub),
        "fetched": iso(fetched),
        "source_text": truncate(text, text_limit) if text else "",
        "summary": None,
        "score": None,
        "relevant": None,
    }


def quoted(text: Any, limit: int | None = None) -> str:
    """`text` in double quotes, as JSON writes a string with ASCII escapes, for a problem line or
    warning that quotes a link, a name or an id from a reply: a lone surrogate reads \\ud800 and
    any other character outside ASCII \\uXXXX. Python's repr has its own rules for which
    characters it escapes, which another backend would have to copy. Another JSON value is
    written as JSON writes it (a missing value reads null).

    With `limit`, the text is cut first, to its longest beginning whose quoted form has at most
    `limit` characters, quotes included: the line keeps room for its reason, and no escape is
    split."""
    if limit is None or not isinstance(text, str):
        return json.dumps(text)
    return '"' + _fit(text, limit - 2, lambda ch: json.dumps(ch)[1:-1]) + '"'


def plain(text: str, limit: int | None = None) -> str:
    """Words a server sent (a Claude error message, a refusal's category), for a diagnostic: kept as they are,
    except that a backslash reads \\\\ and line breaks and other control characters (U+0000 to
    U+001F, U+007F to U+009F, U+2028, U+2029) and lone surrogates read as \\uXXXX escapes, so the
    text stays on its log line, can be written as UTF-8, and follows the escapes `clip` reads.
    With `limit`, its longest beginning whose escaped form has at most `limit` characters."""
    def escape(ch: str) -> str:
        o = ord(ch)
        if o < 0x20 or 0x7F <= o <= 0x9F or o in (0x2028, 0x2029) or 0xD800 <= o <= 0xDFFF:
            return f"\\u{o:04x}"
        return "\\\\" if ch == "\\" else ch

    return _fit(text, len(text) * 6 if limit is None else limit, escape)


def _fit(text: str, limit: int, escape: Any) -> str:
    """The escaped form of the longest beginning of `text` whose escaped form fits `limit`."""
    out, size = [], 0
    for ch in text:
        e = escape(ch)
        if size + len(e) > limit:
            break
        out.append(e)
        size += len(e)
    return "".join(out)


def clip(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters without splitting an escape that `quoted`,
    `plain` or `writable` wrote: a backslash and `u` start a six-character escape, a backslash
    and any other character a two-character one. For a warning or an error made of several
    parts, after each part's own limit."""
    if len(text) <= limit:
        return text
    i = 0
    while i < len(text):
        step = 6 if text.startswith("\\u", i) else 2 if text[i] == "\\" else 1
        if i + step > limit:
            break
        i += step
    return text[:i]


def path_segment(name: Any) -> str:
    """One name in a field's path for a problem line: a key escaped as JSON escapes a string's
    characters (no quotes; a line break reads \\n, a lone surrogate \\ud800), an index as it is.
    An empty key, or one holding `/`, is quoted (`""`, `"engagement/likes"`), so no two paths
    read the same."""
    if not isinstance(name, str):
        return str(name)
    return json.dumps(name) if name == "" or "/" in name else json.dumps(name)[1:-1]


def unwritable_text(value: Any, where: str = "") -> str | None:
    """Where the first text in `value` (a string, or lists and objects of them, keys included)
    that cannot be written as UTF-8 sits, as a path such as "authors/1" (names escaped by
    `path_segment`), or None if there is none. Such a text holds a lone surrogate (JSON
    "\\ud800" reads as one), and would stop the run when its file is written."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return where or "text"
        return None
    if isinstance(value, dict):
        for key, v in value.items():
            if unwritable_text(key):
                return f"{where}/{quoted(key, NAME_LIMIT)} (a key)" if where else f"{quoted(key, NAME_LIMIT)} (a key)"
            found = unwritable_text(v, f"{where}/{path_segment(key)}" if where else path_segment(key))
            if found:
                return found
    elif isinstance(value, list):
        for n, v in enumerate(value):
            found = unwritable_text(v, f"{where}/{n}" if where else str(n))
            if found:
                return found
    return None


def writable(text: str) -> str:
    """`text` with each backslash written \\\\ and each lone surrogate escaped (as \\ud800), so it can
    be written as UTF-8 and printed, and every backslash starts an escape `clip` reads: for
    warnings and errors that may quote a malformed reply. An escape already in the text (one
    `quoted` wrote) is escaped again, so it reads \\\\u00e9."""
    return text.replace("\\", "\\\\").encode("utf-8", "backslashreplace").decode("utf-8")


COUNT_DIGITS = 18  # a longer number is not a count; it is left out, never passed to int()


def bounded_int(text: str) -> int | str:
    """For json.loads(parse_int=...): a number with more than COUNT_DIGITS digits stays text,
    so a broken reply cannot reach Python's limit on converting long numbers (4300 digits),
    which would fail the whole reply, and two long ids stay different. Counts in text form
    longer than that are left out by engagement()."""
    return int(text) if len(text.lstrip("-")) <= COUNT_DIGITS else text


def engagement(**counts: Any) -> dict[str, int]:
    """Counts a source reported, for an item's `engagement` (for example
    hn_points=...). A count that is not a whole number from 0 to COUNT_DIGITS digits, as a
    number or as ASCII digits, is left out, so a malformed value never costs the item its
    place."""
    out: dict[str, int] = {}
    for key, value in counts.items():
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,%d}" % COUNT_DIGITS, value.strip()):
            value = int(value.strip())  # ASCII digits only: "²" passes str.isdigit but not int()
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** COUNT_DIGITS:
            out[key] = value
    return out

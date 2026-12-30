"""Recording and replay of one run (phase 0b of issue #18, D55).

    python -m news.run --record DIR [flags]   # a normal run that also writes a recording to DIR
    python -m news.run --replay DIR           # run DIR's recording again, offline, and compare

A recording (a bundle) is a folder:

    bundle.json      the run's flags, start and environment (credentials by kind, never a value),
                     its code and data revisions, the library versions, and the files in before/
    before/          every file the run manages as it was before the run (before/data/), and the
                     config, synonyms and schema the run read
    events.jsonl     every event of the run in order, one JSON object per line
    bodies/<sha256>  each body once, as exact bytes
    produced.json    every managed file after the run: its size and sha256, or null when absent
    complete.json    the sha256 of bundle.json, events.jsonl and produced.json, written last into
                     the staging folder before the one rename that publishes the bundle. A bundle
                     without it did not finish; it is not replayed.

docs/LEAN_BACKEND.md ("Recordings") gives the checkpoints, the event format and the matching
rules. A replay runs the same code on a copy of `before/` with the network blocked: each request,
time decision, wait and random value must match the next recorded event, which then gives the
reply, the time or the value. Afterwards the files written are compared with `produced.json`.

Only one run, recording or replay may be in progress in a process (`util.exclusive_run`), and
nothing else may write the data folder while a run is recorded (the single-writer rule).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import errno
import hashlib
import http.cookiejar
import io
import itertools
import json
import math
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import traceback
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NoReturn
from urllib.parse import parse_qsl, quote, quote_plus, unquote_plus, unquote_to_bytes, urlencode

import anthropic
import httpx2
import requests

from news import claude, net, serve, store, util
from news import run as run_module
from news.config import CONFIG_PATH, ROOT, SYNONYMS_PATH, Config, ConfigError, Source, load_config
from news.keys import CREDENTIALS, given, usable_keys
from news.sources.github_repos import SEARCH_URL as GITHUB_SEARCH_URL
from news.store import _no_repeated_keys, dump_json
from news.util import iso, parse_iso, path_segment, utcnow, writable

FORMAT = 1
COMPLETE = "complete.json"
SEALED = ("bundle.json", "events.jsonl", "produced.json")  # the files complete.json gives the sha256 of
# The files a run manages besides the archive months (archive/*.json).
FIXED_FILES = ("seen.json", "http_cache.json", "news.json", "hidden.json", "search.json", "meta.json", "feed.xml")
SYNONYMS_ENTRY = "config/search_synonyms.yaml"  # how bundle.json names an absent synonyms file
INPUTS = ("config/sources.yaml", SYNONYMS_ENTRY, "schema/news.schema.json")
# Request headers kept and matched, by name in lower case. Any other header (Accept-Encoding,
# Connection, the SDK's User-Agent and x-stainless-* headers, credentials, cookies) is left out:
# a library sets it, or it holds a secret, which is recorded by kind only.
SOURCE_HEADERS = ("accept", "content-type", "if-modified-since", "if-none-match", "user-agent", "x-github-api-version")
CLAUDE_HEADERS = ("accept", "anthropic-beta", "anthropic-version", "content-type")
AUTH_KINDS = ("api_key", "basic", "bearer", "other")
# Checkpoint attributes shown as they are in a message (ids from the config, the Claude step);
# any other text attribute is shown by length and hash, an address by its endpoint.
PLAIN_ATTRS = ("source", "step")
# A reply's Set-Cookie value is replaced by this; its other headers are kept as they came.
COOKIE_PLACEHOLDER = "<removed>"
REPLAYED_COOKIE = "replayed"  # the value a replay gives the cookies a recorded attempt left
# Cookie values the final search looks for need at least this many characters (Jin's ruling of
# 11 Dec 2026): shorter ones, such as `no` or `1`, match ordinary text in every reply.
COOKIE_SECRET_MIN = 8
# Headers left out of a replayed Claude reply: its body is kept decoded.
UNSERVED = ("content-encoding", "content-length", "transfer-encoding", "set-cookie")
# Each of CREDENTIALS (news/keys.py) is recorded as one of these states, and replayed as unset, "", " " or a
# dummy value.
CREDENTIAL_STATES = ("absent", "empty", "blank", "set")
# The others, recorded as the run uses them: an address that `usable_keys` sets aside is none.
SETTINGS = ("ANTHROPIC_BASE_URL", "CLAUDE_MODEL")
# What a replay sets or clears, and puts back afterwards. NETRC points requests at no file, so a
# replay never takes credentials from ~/.netrc.
REPLAYED_ENV = CREDENTIALS + SETTINGS + ("USE_CLAUDE", "NETRC")
LIBRARIES = ("anthropic", "feedparser", "httpx2", "jsonschema", "PyYAML", "requests", "urllib3")
SOURCE_FAILURES = ("connect", "timeout", "broken", "redirects", "address", "out_of_time", "too_large", "unexpected")
# The kinds of a Claude attempt's failure, and what a replay raises for each.
CLAUDE_FAILURES: dict[str, type[httpx2.RequestError] | type[claude.ReplyTooLarge]] = {
    "timeout": httpx2.ReadTimeout,
    "connect": httpx2.ConnectError,
    "protocol": httpx2.RemoteProtocolError,
    "redirects": httpx2.TooManyRedirects,  # none since D74: no redirect is followed
    "too_large": claude.ReplyTooLarge,
}
STATUSES = range(100, 1000)  # the three-digit statuses Python's HTTP reader accepts
_HEX64 = re.compile(r"[0-9a-f]{64}")


class BundleError(RuntimeError):
    """A bundle that cannot be written (its folder exists or overlaps the data or the checkout, a
    credential would be in it) or read (missing, damaged or of another shape; another schema). A
    replay or an export exits with 2; a recording exits as `record_command` says."""


class InputRefused(BundleError):
    """The run's own inputs, refused before it starts: a config that cannot be read or does not
    load, or a managed file or the archive folder that is a link or not a regular file. A plain
    run could not or should not start on them either, so `record_command` exits with 2, and the
    hourly job does not run again without recording (D57)."""


class CredentialInOutput(BundleError):
    """A credential or a cookie value the run saw is in a file the run wrote for publication, or
    those files could not be searched: `record_command` exits with 1, so the hourly job commits,
    caches and deploys nothing (D57)."""


class RecordingFailed(BaseException):
    """The recorder itself failed (a body could not be written), or a request carried
    authentication the code did not supply. A BaseException, so that neither a source's `except
    Exception` nor the SDK's retry handling takes it for a failed request. Inside the recorder it
    stops the recording, never the run (`Recorder.stop`, D57); out of `record_run`, after the run,
    it says the bundle was not kept."""


class ReplayFailure(BaseException):
    """A replay that stopped: a call that does not match the next recorded event, a call past the
    recording's end, events left at the end, or the network reached. A BaseException, so that no
    `except Exception` on the way (each source's, the SDK's) can take it for a failed request."""


# ---------- JSON, hashes and files ----------

def _json_value(value: Any) -> Any:
    """`value` as JSON can hold it: tuples as lists, and NaN and infinities as the strings "NaN",
    "Infinity" and "-Infinity", so every file of a bundle is standard JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if value != value else ("Infinity" if value > 0 else "-Infinity")
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    return value


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def _dumps(value: Any) -> str:
    return json.dumps(_json_value(value), ensure_ascii=True, allow_nan=False)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _entry(data: bytes) -> dict[str, Any]:
    return {"size": len(data), "sha256": _sha256(data)}


def _refuse_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not standard JSON")


def _strict_json(text: str | bytes, exact: bool = False) -> Any:
    """JSON that refuses a key given twice and NaN or Infinity; with `exact`, a number with a
    fraction or an exponent is a Decimal (an integer stays an int), so no digit is lost."""
    extra: dict[str, Any] = {"parse_float": Decimal} if exact else {}
    return json.loads(text, object_pairs_hook=_no_repeated_keys, parse_constant=_refuse_constant, **extra)


def _read_regular(path: Path, label: str) -> bytes:
    """The bytes of `path`, which must be a regular file and not a link: opened without following
    a link, checked as opened, and read once. Every problem is a BundleError naming `label`."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise BundleError(f"{label} is missing") from None
    except OSError:
        raise BundleError(f"{label} cannot be read (a link, a special file, or no permission)") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise BundleError(f"{label} is not a regular file (a link or a special file)")
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        raise BundleError(f"{label} cannot be read") from None
    finally:
        os.close(fd)


def _real_dir(path: Path, label: str) -> None:
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        raise BundleError(f"{label} is missing") from None
    except OSError:
        raise BundleError(f"{label} cannot be read") from None
    if not stat.S_ISDIR(mode):
        raise BundleError(f"{label} is not a folder (a link or a file)")


# A recording's bodies may take at most BODY_LIMIT bytes, and no file of a recording (its snapshot
# of the data and inputs, or a body) is written if it would leave less than FREE_SPACE bytes free
# on its disk, so a recording never takes the space the run's own files need (D57). A refusal
# before the run starts refuses the recording; during the run, it stops the recording.
BODY_LIMIT = 512 * 2**20
FREE_SPACE = 2**30


def _free_space(folder: Path) -> int:
    return shutil.disk_usage(folder).free


def _write_within_floor(path: Path, data: bytes) -> None:
    """Write `data` to `path`, unless that would leave less than FREE_SPACE bytes free."""
    if _free_space(path.parent) - len(data) < FREE_SPACE:
        raise OSError(errno.ENOSPC, f"writing {len(data)} bytes would leave less than {FREE_SPACE} bytes free")
    path.write_bytes(data)


class _Bodies:
    """Bodies stored once each under their sha256 (`bodies/<sha256>`), within BODY_LIMIT and
    FREE_SPACE."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.size = 0

    def put(self, data: bytes) -> str:
        ref = _sha256(data)
        path = self.folder / ref
        if not path.exists():
            if self.size + len(data) > BODY_LIMIT:
                raise OSError(errno.EFBIG, f"the bodies would pass {BODY_LIMIT} bytes")
            self.folder.mkdir(parents=True, exist_ok=True)
            _write_within_floor(path, data)
            self.size += len(data)
        return ref

    def get(self, ref: Any) -> bytes:
        """A stored body. The reference must be 64 lower-case hex digits before anything is
        opened, and the file a regular one whose bytes, read once, have that sha256."""
        if not isinstance(ref, str) or not _HEX64.fullmatch(ref):
            raise BundleError("a body reference is not a sha256 (64 lower-case hex digits)")
        _real_dir(self.folder, "bodies/")
        data = _read_regular(self.folder / ref, f"bodies/{ref}")
        if _sha256(data) != ref:
            raise BundleError(f"bodies/{ref} does not match its sha256")
        return data


def _managed_name(name: Any) -> bool:
    """Whether `name` is a path a run manages: one of FIXED_FILES or archive/<name>.json."""
    if not isinstance(name, str):
        return False
    if name in FIXED_FILES:
        return True
    month = name[len("archive/"):] if name.startswith("archive/") else ""
    return bool(month.endswith(".json") and "/" not in month and "\\" not in month and "\x00" not in month
                and month not in (".json",) and not month.startswith(".."))


def managed_files(data_dir: Path) -> dict[str, Path]:
    """The files a run manages that exist in `data_dir`, by path: the archive months and
    FIXED_FILES (after a run, which writes each as a regular file)."""
    found = {name: data_dir / name for name in FIXED_FILES if (data_dir / name).is_file()}
    archive = data_dir / "archive"
    if archive.is_dir():
        for f in sorted(archive.glob("*.json")):
            if f.is_file():
                found[f"archive/{f.name}"] = f
    return dict(sorted(found.items()))


def _capture_files(data_dir: Path) -> dict[str, bytes]:
    """The managed files in `data_dir` before the run, each read once, by path. A managed file or
    the archive folder that is a link, or not a regular file or folder, is refused: the bundle
    keeps only the data's own bytes."""
    def refused(name: str) -> BundleError:
        return InputRefused(f"the data folder's {writable(name)} is a link or not a regular file; a recording "
                            "copies only regular files, and the run should not write through it")

    found: dict[str, bytes] = {}
    for name in FIXED_FILES:
        if os.path.lexists(data_dir / name):
            try:
                found[name] = _read_regular(data_dir / name, name)
            except BundleError:
                raise refused(name) from None
    archive = data_dir / "archive"
    if os.path.lexists(archive):
        if archive.is_symlink() or not archive.is_dir():
            raise refused("archive")
        for f in sorted(archive.glob("*.json")):
            name = f"archive/{f.name}"
            if not _managed_name(name):
                raise BundleError(f"the data folder holds a file a recording cannot name: {writable(name)}")
            try:
                found[name] = _read_regular(f, name)
            except BundleError:
                raise refused(name) from None
    return dict(sorted(found.items()))


def _check_paths(folder: Path, data_dir: Path | None) -> Path:
    """`folder` resolved, after refusing one that is a link, or is, contains or lies inside the
    code checkout (which holds data/, data-branch/, site/ and _site/), or the data folder
    (serve's check, both directions)."""
    protected = [ROOT, ROOT / "data", ROOT / "data-branch", ROOT / "site", ROOT / "_site"]
    if data_dir is not None:
        protected.append(data_dir)
    try:
        return serve.check_overlap(folder, ROOT, protected)
    except serve.UnsafeOutput as e:
        raise BundleError(f"refused: {e}") from None


# ---------- requests as sent ----------

def _auth_kinds(headers: Mapping[str, Any]) -> list[str]:
    """How a request authenticates, by kind only: `bearer`, `basic` or `other` for each
    Authorization header, `api_key` for an X-Api-Key header; sorted."""
    kinds = []
    for name, value in headers.items():
        name = name.lower()
        if name == "authorization":
            scheme = str(value).split(" ", 1)[0].lower()
            kinds.append(scheme if scheme in ("bearer", "basic") else "other")
        elif name == "x-api-key":
            kinds.append("api_key")
    return sorted(kinds)


def _kept_headers(headers: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, str]:
    kept = {}
    for name, value in headers.items():
        if name.lower() in names:
            kept[name.lower()] = value.decode("latin-1") if isinstance(value, bytes) else str(value)
    return dict(sorted(kept.items()))


def describe_prepared(prepared: requests.PreparedRequest, limit: float) -> dict[str, Any]:
    """A source attempt's request from the very object `requests` sends (its first hop): whether it
    was prepared (yes), the method, the address with its query (without a user name or password),
    the headers in SOURCE_HEADERS, the kinds of authentication, whether a cookie goes with it, and
    the limit."""
    headers = prepared.headers
    return {
        "prepared": True,
        "method": prepared.method,
        "url": net.without_userinfo(prepared.url or ""),
        "headers": _kept_headers(headers, SOURCE_HEADERS),
        "auth": _auth_kinds(headers),
        "cookie": "Cookie" in headers,
        "timeout": limit,
    }


def describe_unprepared(session: requests.Session, url: str, params: dict[str, Any] | None,
                        headers: dict[str, str], auth: tuple[str, str] | None, limit: float) -> dict[str, Any]:
    """A request `requests` could not prepare (the attempt fails before anything is sent),
    described from what the client was given, and marked so: it matches only another such
    request, and no reply is ever served for it."""
    sent = {**session.headers, **headers}
    return {
        "prepared": False,
        "method": "GET",
        "url": net.without_userinfo(url + ("?" + urlencode(params, doseq=True) if params else "")),
        "headers": _kept_headers(sent, SOURCE_HEADERS),
        "auth": sorted(_auth_kinds(sent) + (["basic"] if auth else [])),
        "cookie": False,
        "timeout": limit,
    }


def source_request(client: net.HttpClient, url: str, params: dict[str, Any] | None, headers: dict[str, str],
                   auth: tuple[str, str] | None, limit: float) -> dict[str, Any]:
    """The request an attempt would send, built by the client's own `prepare` (a replay's way)."""
    try:
        return describe_prepared(client.prepare(url, params, headers, auth), limit)
    except (requests.RequestException, ValueError):
        return describe_unprepared(client.session, url, params, headers, auth, limit)


def claude_request(request: httpx2.Request) -> tuple[dict[str, Any], bytes]:
    """A Claude attempt's request as the SDK hands it to its HTTP client (before redirects): the
    method, the address, the headers in CLAUDE_HEADERS, the kinds of authentication, whether a
    cookie goes with it, the read timeout, and the body (by sha256; returned as bytes too)."""
    request.read()
    body = request.content
    kinds = _auth_kinds(request.headers)
    if (request.url.username or request.url.password) and "authorization" not in request.headers:
        kinds = sorted(kinds + ["basic"])  # httpx sends a user part as Basic authentication
    return {
        "method": request.method,
        "url": net.without_userinfo(str(request.url)),
        "headers": _kept_headers(request.headers, CLAUDE_HEADERS),
        "auth": kinds,
        "cookie": "cookie" in request.headers,
        "timeout": (request.extensions.get("timeout") or {}).get("read"),
        "body": _sha256(body),
    }, body


def _reply_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """A reply's headers as the code sees them (names in lower case, repeated headers joined
    with ", "), with each Set-Cookie value replaced by COOKIE_PLACEHOLDER."""
    out = {}
    for name in headers.keys():
        out[name.lower()] = COOKIE_PLACEHOLDER if name.lower() == "set-cookie" else headers[name]
    return out


def _cookies(jar: Any) -> list[dict[str, Any]]:
    """The cookies in a jar, without their values: name, domain (a leading dot: it applies to
    subdomains too), path, whether it goes only over HTTPS, and when it expires (seconds since the
    epoch, or null for the end of the session)."""
    found = [{"name": c.name, "domain": c.domain, "path": c.path, "secure": bool(c.secure),
              "expires": None if c.expires is None else int(c.expires)} for c in jar]
    return sorted(found, key=lambda c: (c["domain"], c["path"], c["name"]))


def _cookie_clock() -> int:
    """The second the cookie jar judges expiry by (http.cookiejar reads `time.time()` and keeps
    whole seconds), read just after a request was prepared."""
    return int(http.cookiejar.time.time())


def _live(cookies: list[dict[str, Any]], second: float) -> list[dict[str, Any]]:
    """The cookies not expired at `second`, by the jar's own rule (expired when expires <= it)."""
    now = int(second)
    return [c for c in cookies if c.get("expires") is None or c["expires"] > now]


def _set_cookies(jar: Any, cookies: list[dict[str, Any]]) -> None:
    """Fill `jar` with `cookies`, each with a dummy value and no expiry of its own (a replay has
    already left out those expired at the recorded second)."""
    jar.clear()
    for c in cookies:
        jar.set_cookie(requests.cookies.create_cookie(c["name"], REPLAYED_COOKIE, domain=c["domain"], path=c["path"],
                                                      secure=c["secure"]))


_SET_COOKIE_PAIR = re.compile(r"(?:^|,)\s*[^=;,\s]+=([^;,]*)")


def _cookie_values(jar: Any, set_cookie: list[str | None]) -> set[str]:
    """Every cookie value in `jar` and in the Set-Cookie headers given (never written anywhere;
    the final search looks for them)."""
    found = {c.value for c in jar if c.value} if jar is not None else set()
    for header in set_cookie:
        if header:
            found.update(v.strip() for v in _SET_COOKIE_PAIR.findall(header) if v.strip())
    return found


def _claude_failure(error: BaseException) -> str:
    if isinstance(error, httpx2.TimeoutException):
        return "timeout"
    if isinstance(error, httpx2.ConnectError):
        return "connect"
    if isinstance(error, httpx2.TooManyRedirects):
        return "redirects"
    if isinstance(error, claude.ReplyTooLarge):
        return "too_large"
    return "protocol"  # the SDK reads every failure but a timeout as "could not connect"


# ---------- matching, and messages that never show text from a request or reply ----------

def _split_url(url: str) -> tuple[str, list[tuple[str, str]], str | None]:
    """The address before `?`, its query as decoded name-value pairs, sorted (`+` reads as a
    space; an octet that is not UTF-8 stays apart from every other, as a lone surrogate), and its
    fragment (after `#`), or None."""
    url, hash_, fragment = url.partition("#")
    base, _, query = url.partition("?")
    pairs = sorted(parse_qsl(query, keep_blank_values=True, encoding="utf-8", errors="surrogateescape"))
    return base, pairs, fragment if hash_ else None


def _endpoint(url: str) -> str:
    """An address for a message: before `?`, then the names of its parameters, never their
    values, and `#` alone for a fragment."""
    base, pairs, fragment = _split_url(url)
    names = sorted({name for name, _ in pairs})
    return writable(base + ("?" + "&".join(names) if names else "") + ("#" if fragment is not None else ""))


def _url_difference(expected: str, actual: str) -> str | None:
    """The address rule for requests and checkpoints: the part before `?` exactly, the query
    parameters as pairs in any order, the fragment exactly."""
    (e_base, e_query, e_frag), (a_base, a_query, a_frag) = _split_url(expected), _split_url(actual)
    if e_base != a_base:
        return f"endpoint: expected {writable(e_base)}, actual {writable(a_base)}"
    if e_query != a_query:
        e, a = Counter(e_query), Counter(a_query)
        names = sorted({name for name, _ in (e - a) + (a - e)})
        return "query parameters differ: " + ", ".join(writable(n) for n in names)
    if e_frag != a_frag:
        return "fragment differs"
    return None


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def _text_difference(expected: str, actual: str) -> str:
    """Two texts that differ, by length, sha256 and the first differing character, never content."""
    offset = next((n for n, (x, y) in enumerate(zip(expected, actual)) if x != y), min(len(expected), len(actual)))
    return (f"expected {len(expected)} characters (sha256 {_hash_text(expected)}), actual {len(actual)} characters "
            f"(sha256 {_hash_text(actual)}), first difference at character {offset}")


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, (float, Decimal)):
        return "decimal"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object" if isinstance(value, dict) else "value"


def _shape(value: Any) -> str:
    """A value for a message, without its content: its kind, a text's length, a container's size,
    and for a text or a number the sha256 of how it is written."""
    kind = _kind(value)
    if kind == "string":
        return f"a string of {len(value)} characters (sha256 {_hash_text(value)})"
    if kind == "array":
        return f"an array of {len(value)}"
    if kind == "object":
        return f"an object of {len(value)} keys"
    if kind == "null":
        return "null"
    return f"{kind} (sha256 {_hash_text(str(value) if kind != 'boolean' else _canonical(value))})"


def _json_difference(expected: Any, actual: Any, where: str = "") -> str | None:
    """Where two JSON values first differ, or None. An integer and a decimal are different values;
    two decimals are equal when their exact values are. Values are shown by kind, length and hash
    only (`_shape`), never as they are."""
    here = where or "(the whole value)"
    if _kind(expected) != _kind(actual):
        return f"{here}: expected {_shape(expected)}, actual {_shape(actual)}"
    if isinstance(expected, dict):
        for key in sorted(set(expected) | set(actual)):
            path = f"{where}/{path_segment(key)}" if where else path_segment(key)
            if key not in actual:
                return f"{path}: expected present, actual absent"
            if key not in expected:
                return f"{path}: expected absent, actual present"
            found = _json_difference(expected[key], actual[key], path)
            if found:
                return found
        return None
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{here}: expected an array of {len(expected)}, actual an array of {len(actual)}"
        for n, (e, a) in enumerate(zip(expected, actual)):
            found = _json_difference(e, a, f"{where}/{n}" if where else str(n))
            if found:
                return found
        return None
    if isinstance(expected, str):
        return None if expected == actual else f"{here}: {_text_difference(expected, actual)}"
    return None if expected == actual else f"{here}: expected {_shape(expected)}, actual {_shape(actual)}"


def _byte_difference(expected: bytes, actual: bytes) -> str:
    offset = next((n for n, (x, y) in enumerate(zip(expected, actual)) if x != y), min(len(expected), len(actual)))
    return (f"body: expected {len(expected)} bytes (sha256 {_sha256(expected)[:12]}), actual {len(actual)} bytes "
            f"(sha256 {_sha256(actual)[:12]}), first difference at byte {offset}")


def _body_difference(expected: bytes, actual: bytes) -> str | None:
    """None when two bodies match: as JSON with exact numbers (key order and spacing ignored) when
    both are standard JSON without a repeated key and within what the comparer can hold (an
    integer of at most 4,300 digits, a decimal whose exponent `Decimal` can represent); otherwise
    byte for byte."""
    if expected == actual:
        return None
    try:
        e, a = _strict_json(expected, exact=True), _strict_json(actual, exact=True)
        found = _json_difference(e, a)
    except (ValueError, RecursionError, ArithmeticError):
        return _byte_difference(expected, actual)
    return f"body {found}" if found else None


def _same_value(expected: Any, actual: Any) -> bool:
    """Equal JSON values, numbers compared as numbers (20 and 20.0 are the same timeout)."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(expected) is type(actual) and expected == actual
    numbers = (int, float, Decimal)
    if isinstance(expected, numbers) and isinstance(actual, numbers):
        return expected == actual
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(_same_value(expected[k], actual[k]) for k in expected)
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(_same_value(e, a) for e, a in zip(expected, actual))
    return type(expected) is type(actual) and expected == actual


def _value_text(value: Any) -> str:
    """A timing value (a timeout, a wait, a number of items) for a message: numbers as they are."""
    return _shape(value) if isinstance(value, (str, list, dict)) else _canonical(value)


def _attrs_difference(expected: dict[str, Any], actual: dict[str, Any]) -> str | None:
    """A checkpoint's attributes: `url` by the address rule, numbers as numbers, texts exactly."""
    for key in sorted(set(expected) | set(actual)):
        name = writable(key)
        if key not in actual or key not in expected:
            return f"attribute {name}: expected {'present' if key in expected else 'absent'}, " \
                   f"actual {'present' if key in actual else 'absent'}"
        e, a = expected[key], actual[key]
        if key == "url" and isinstance(e, str) and isinstance(a, str):
            found = _url_difference(e, a)
            if found:
                return f"attribute url: {found}"
            continue
        if not _same_value(e, a):
            if isinstance(e, str) and isinstance(a, str):
                return f"attribute {name}: {_text_difference(e, a)}"
            return f"attribute {name}: expected {_value_text(e)}, actual {_value_text(a)}"
    return None


def request_difference(expected: dict[str, Any], actual: dict[str, Any],
                       bodies: tuple[bytes, bytes] | None = None) -> str | None:
    """The first way a request differs from the recorded one, or None. Compared: whether it was
    prepared; the method; the address before `?` exactly, its query as pairs in any order, and its
    fragment; each kept header; the kinds of authentication; whether a cookie is sent; the
    timeout, as a number; and the body (`bodies`: the recorded and the actual bytes)."""
    if expected.get("prepared", True) is not actual.get("prepared", True):
        shown = {True: "prepared", False: "not prepared (it fails before anything is sent)"}
        return (f"preparation: expected {shown[expected.get('prepared', True)]}, "
                f"actual {shown[actual.get('prepared', True)]}")
    if expected.get("method") != actual.get("method"):
        return f"method: expected {writable(str(expected.get('method')))}, actual {writable(str(actual.get('method')))}"
    found = _url_difference(expected.get("url", ""), actual.get("url", ""))
    if found:
        return found
    e_headers, a_headers = expected.get("headers", {}), actual.get("headers", {})
    for name in sorted(set(e_headers) | set(a_headers)):
        e, a = e_headers.get(name), a_headers.get(name)
        if e != a:
            if e is None or a is None:
                return f"header {writable(name)}: expected {'absent' if e is None else 'present'}, " \
                       f"actual {'absent' if a is None else 'present'}"
            return f"header {writable(name)}: {_text_difference(e, a)}"
    if list(expected.get("auth", [])) != list(actual.get("auth", [])):
        return f"auth: expected {_canonical(expected.get('auth'))}, actual {_canonical(actual.get('auth'))}"
    if expected.get("cookie") is not actual.get("cookie"):
        return f"cookie: expected {_canonical(expected.get('cookie'))}, actual {_canonical(actual.get('cookie'))}"
    if not _same_value(expected.get("timeout"), actual.get("timeout")):
        return f"timeout: expected {_value_text(expected.get('timeout'))}, actual {_value_text(actual.get('timeout'))}"
    if bodies is not None:
        return _body_difference(*bodies)
    return None


def _safe_attrs(attrs: dict[str, Any]) -> str:
    """A checkpoint's attributes for a message: an address by its endpoint, the ids in PLAIN_ATTRS
    and numbers as they are, any other text by length and hash."""
    def shown(key: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        if key == "url":
            return _endpoint(value)
        return writable(value) if key in PLAIN_ATTRS else _shape(value)

    return _canonical({k: shown(k, v) for k, v in attrs.items()})


def _summary(event: dict[str, Any]) -> str:
    kind = event.get("event")
    if kind == "check":
        return f"check {writable(str(event.get('name')))} {_safe_attrs(event.get('attrs') or {})}"
    if kind in ("http", "claude"):
        request = event.get("request") or {}
        return f"{kind} request {writable(str(request.get('method')))} {_endpoint(str(request.get('url', '')))}"
    if kind == "wait":
        return f"wait of {_canonical(event.get('seconds'))} s"
    if kind == "value":
        return f"value of {writable(str(event.get('which')))}"
    return "an event of another kind"


# ---------- meta.json and the comparison with produced.json ----------

ELAPSED = (("duration_seconds",), ("claude", "seconds"))


def _lookup(doc: Any, path: tuple[str, ...]) -> tuple[bool, Any]:
    for key in path:
        if not isinstance(doc, dict) or key not in doc:
            return False, None
        doc = doc[key]
    return True, doc


def _store(doc: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        doc = doc[key]
    doc[path[-1]] = value


def _meta_doc(data: bytes, label: str) -> dict[str, Any]:
    """A meta.json as the run writes it: strict JSON (no repeated key), an object, equal to its own
    `dump_json` form, with each elapsed time a number when present. Else a BundleError-worded
    problem, raised as ValueError."""
    try:
        doc = _strict_json(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError(f"meta.json ({label}) is not strict JSON") from None
    if not isinstance(doc, dict):
        raise ValueError(f"meta.json ({label}) is not an object")
    if dump_json(doc).encode("utf-8") != data:
        raise ValueError(f"meta.json ({label}) is not written as the run writes it")
    for path in ELAPSED:
        has, value = _lookup(doc, path)
        if has and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError(f"meta.json {'/'.join(path)} ({label}) is not a number")
    return doc


def _meta_difference(recorded: bytes, written: bytes) -> str | None:
    """None when two meta.json files differ only in their elapsed times: each as the run writes it
    (`_meta_doc`), each elapsed time in both or in neither, and the written file, with the recorded
    elapsed times put in, equal to the recorded one byte for byte."""
    try:
        rec, out = _meta_doc(recorded, "recorded"), _meta_doc(written, "written")
    except ValueError as e:
        return str(e)
    for path in ELAPSED:
        (e_has, e), (a_has, _) = _lookup(rec, path), _lookup(out, path)
        if e_has != a_has:
            return (f"meta.json {'/'.join(path)}: expected {'present' if e_has else 'absent'}, "
                    f"actual {'present' if a_has else 'absent'}")
        if e_has:
            _store(out, path, e)
    if dump_json(out).encode("utf-8") == recorded:
        return None
    found = _json_difference(_strict_json(recorded, exact=True), _strict_json(dump_json(out), exact=True))
    return f"meta.json differs beyond its elapsed times: {found or 'the bytes differ'}"


def compare_produced(bundle: Bundle, out: Path) -> list[str]:
    """How the files in `out` differ from the bundle's produced.json, one line each (none when
    they match). meta.json is compared without its elapsed times (`_meta_difference`); every other
    file by size and sha256; a file that is missing or extra counts, and so does anything that is
    not a regular file."""
    produced = bundle.produced["files"]
    actual: dict[str, Path] = {}
    for p in sorted(out.rglob("*")):
        if p.is_symlink() or p.is_file() or not p.is_dir():
            actual[p.relative_to(out).as_posix()] = p
    problems = []
    for name in sorted(set(produced) | set(actual)):
        want, path = produced.get(name), actual.get(name)
        shown = writable(name)
        if want is None and path is None:
            continue
        if want is None:
            problems.append(f"{shown}: extra (the recorded run left no such file)")
            continue
        if path is None:
            problems.append(f"{shown}: missing (the recorded run wrote {want['size']} bytes)")
            continue
        if path.is_symlink() or not path.is_file():
            problems.append(f"{shown}: not a regular file")
            continue
        data = path.read_bytes()
        if _sha256(data) == want["sha256"] and len(data) == want["size"]:
            continue
        if name == "meta.json":
            problem = _meta_difference(bundle.meta, data)
            if problem:
                problems.append(problem)
            continue
        problems.append(f"{shown}: expected {want['size']} bytes (sha256 {want['sha256'][:12]}), "
                        f"actual {len(data)} bytes (sha256 {_sha256(data)[:12]})")
    return problems


# ---------- recording ----------

class _RecordingClient(claude.HttpClient):
    """The HTTP client of a run's Claude calls. Each `send` is one Claude attempt and one event: the
    request as the SDK built it, and the reply (status, address, headers, decoded body) or the
    failure. Every reply gives its cookie values to the final search, also once the recording has
    stopped; it then sends as it would without a recording and records nothing else (D57, D62)."""

    def __init__(self, recorder: Recorder, **kwargs: Any):
        super().__init__(event_hooks={"response": [self._each_hop]}, **kwargs)
        self._recorder = recorder

    def _each_hop(self, response: httpx2.Response) -> None:
        self._recorder.see_cookies(None, response.headers.get_list("set-cookie"))

    def send(self, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        rec = self._recorder
        if not rec.stopped:
            with rec.recording():
                described, body = claude_request(request)
                rec.bodies.put(body)
                before = _cookies(self.cookies.jar)
                second = _cookie_clock()
        if rec.stopped:
            return super().send(request, **kwargs)
        t0 = rec.clock()
        try:
            response = super().send(request, **kwargs)
            content = response.read()
        except Exception as e:
            t1 = rec.clock()
            if not rec.stopped:
                with rec.recording():
                    rec.add_exchange("claude", described, {"failure": {"kind": _claude_failure(e)}}, before,
                                     self.cookies.jar, t0, t1, second)
            raise
        t1 = rec.clock()
        if not rec.stopped:
            with rec.recording():
                reply = {"status": response.status_code, "url": net.without_userinfo(str(response.url)),
                         "headers": _reply_headers(response.headers), "body": rec.bodies.put(content)}
                rec.add_exchange("claude", described, {"reply": reply}, before, self.cookies.jar, t0, t1, second)
        return response


class Recorder:
    """The session of a recorded run (`util.start_session`): every time decision, wait, random
    value, source attempt and Claude attempt is written down as it happens, and the run goes on as
    without a recording. Elapsed time counts from the first reading of the clock, `run.start`,
    whose monotonic and wall-clock readings are taken together. While recording, the run's clocks
    (monotonic and wall) read that time less the time spent in the recorder's own work (describing,
    hashing, writing: `bookkeeping`), so the run decides as an unrecorded one would, and a replay,
    given the same numbers, makes the same decisions to the last bit. A failure of that work stops
    the recording, never the run (`stop`, D57). With no folder nothing is recorded, as once the
    recording has stopped: only the replies' cookie values are kept, for `shown_log`."""

    def __init__(self, folder: Path | None, claude_transport: httpx2.BaseTransport | None = None):
        self.folder = folder
        self.bodies = _Bodies(folder / "bodies") if folder is not None else None
        self.events: list[dict[str, Any]] = []
        self.claude_transport = claude_transport  # tests pass a mock; None sends for real
        self.origin: float | None = None
        self.start_wall: float | None = None
        self.overhead = 0.0
        self.cookie_values: set[str] = set()
        self.cookies_missed = False  # whether a reply's cookie values could not be kept
        self.failure: BaseException | None = None
        self.stopped = folder is None
        self._depth = 0
        self._clock: Callable[[], float] = util.clock
        self._sleep: Callable[[float], None] = util.sleep
        self._wall_clock: Callable[[], float] = util.wall_clock
        self._jitter: Callable[[], float] = util.jitter

    def bind(self, clock: Callable[[], float], sleep: Callable[[float], None], wall_clock: Callable[[], float],
             jitter: Callable[[], float]) -> None:
        self._clock, self._sleep, self._wall_clock, self._jitter = clock, sleep, wall_clock, jitter

    @contextmanager
    def bookkeeping(self) -> Iterator[None]:
        """The recorder's own work: its time is left out of the run's clocks, and any error in it
        stops the recording (`stop`) and is raised as RecordingFailed, never as a failed request."""
        if self._depth:
            yield
            return
        self._depth = 1
        start = self._clock()
        try:
            yield
        except RecordingFailed as e:  # a call no clean replay could match
            self.stop(e)
            raise
        except Exception as e:
            self.stop(e)
            raise RecordingFailed(f"the recording failed and was stopped ({type(e).__name__})") from e
        finally:
            self._depth = 0
            if self.origin is not None:
                self.overhead += self._clock() - start

    @contextmanager
    def recording(self) -> Iterator[None]:
        """`bookkeeping` for a hook's own work, which a hook enters only while the recording runs:
        a failure stops the recording and goes no further, and the hook then makes the run's call as
        an unrecorded run would (`stopped` tells it)."""
        try:
            with self.bookkeeping():
                yield
        except RecordingFailed:
            pass

    def stop(self, error: BaseException) -> None:
        """Stop the recording for good (D57): every hook passes its call through from now on, the
        clocks keep their origin and the recorder's time so far, so no deadline moves, nothing more
        is written, and bodies/ and the snapshot of the data (before/data) are removed at once to
        free their space; before/config and before/schema stay, as the run reads its synonyms and
        schema there. The run finishes; no bundle is kept."""
        if self.failure is None:
            self.failure = error
        self.stopped = True
        self.events.clear()
        if self.folder is not None:
            shutil.rmtree(self.folder / "bodies", ignore_errors=True)
            shutil.rmtree(self.folder / "before" / "data", ignore_errors=True)

    def see_cookies(self, jar: Any, set_cookie: list[str | None]) -> None:
        """Keep the cookie values of one reply for the search of the run's files (`_check_outputs`).
        That search follows every run that finished, so this goes on after the recording has stopped
        (D62); values that could not be kept fail it."""
        with self.recording():
            try:
                self.cookie_values |= _cookie_values(jar, set_cookie)
            except Exception:
                self.cookies_missed = True
                raise

    def clock(self) -> float:
        now = self._clock()
        if self.origin is None:
            self.origin = now
            self.start_wall = self._wall_clock()  # read together with run.start's monotonic reading
        return now - self.origin - self.overhead

    def check(self, name: str, attrs: dict[str, Any]) -> float:
        t = self.clock()
        if not self.stopped:
            with self.recording():
                self.events.append({"event": "check", "name": name, "attrs": _json_value(attrs), "t": t})
        return t

    def sleep(self, seconds: float) -> None:
        if not self.stopped:
            t = self.clock()
            with self.recording():
                self.events.append({"event": "wait", "seconds": _json_value(seconds), "t": t})
        self._sleep(seconds)

    def wall_clock(self) -> float:
        """The wall clock less the recorder's own time, as the run's monotonic clock reads it."""
        value = self._wall_clock() - self.overhead
        if not self.stopped:
            with self.recording():
                self.events.append({"event": "value", "which": "wall_clock", "value": value})
        return value

    def jitter(self) -> float:
        value = self._jitter()
        if not self.stopped:
            with self.recording():
                self.events.append({"event": "value", "which": "jitter", "value": value})
        return value

    def add_exchange(self, kind: str, request: dict[str, Any], outcome: dict[str, Any], before: list[dict[str, Any]],
                     jar: Any, t0: float, t1: float, second: int | None) -> None:
        """An `http` or `claude` event: `cookies` when the attempt changed the jar, and
        `cookie_clock`, the second the jar judged cookie expiry by when the request was prepared.
        (Cookie values were collected on each hop as it was processed.)"""
        event: dict[str, Any] = {"event": kind, "request": request, "outcome": outcome}
        after = _cookies(jar)
        if after != before:
            event["cookies"] = after
        if second is not None:
            event["cookie_clock"] = second
        event.update(t0=t0, t1=t1)
        self.events.append(event)

    def http_attempt(self, client: net.HttpClient, url: str, params: dict[str, Any] | None, headers: dict[str, str],
                     auth: tuple[str, str] | None, timeout: float, started: float, left: float | None) -> net.Response:
        """One source attempt, made as without a recording and written down: the request from the
        object sent (`observe`), then the reply as the code saw it (status, final address, headers,
        and the body, or null for a status of 400 or more, whose body the code does not read) or
        the failure that came instead, the cookies it left when it changed them, and the elapsed
        time at its start and end. A request carrying authentication the code did not supply (from
        ~/.netrc) stops the recording, since no clean replay could match it, and is sent as in an
        unrecorded run. Each reply's cookie values are kept, whether the recording still runs or not."""
        def each_hop(response: requests.Response, *args: Any, **kwargs: Any) -> None:
            self.see_cookies(response.cookies, [response.headers.get("set-cookie")])

        def watch(prepared: requests.PreparedRequest) -> None:
            prepared.hooks.setdefault("response", []).append(each_hop)  # every hop, redirects included

        if not self.stopped:
            with self.recording():
                limit = net.attempt_limit(timeout, left)
                before = _cookies(client.session.cookies)
        if self.stopped:
            return client._attempt(url, params, headers, auth, timeout, started, left, observe=watch)
        seen: list[tuple[dict[str, Any], int]] = []

        def observe(prepared: requests.PreparedRequest) -> None:
            watch(prepared)
            if self.stopped:
                return
            supplied = auth is not None or any(k.lower() == "authorization" for k in headers)
            with self.recording():
                if "Authorization" in prepared.headers and not supplied:
                    raise RecordingFailed(f"a request to {_endpoint(prepared.url or '')} carried authentication the "
                                          "code did not supply (such as from ~/.netrc), which no clean replay could "
                                          "match")
                seen.append((describe_prepared(prepared, limit), _cookie_clock()))

        result: Any = None
        error: BaseException | None = None
        try:
            result = client._attempt(url, params, headers, auth, timeout, started, left, observe=observe)
            return result
        except BaseException as e:
            error = e
            raise
        finally:
            if not self.stopped and (error is None or isinstance(error, Exception)):
                t1 = self.clock()
                with self.recording():
                    request, second = seen[0] if seen else (
                        describe_unprepared(client.session, url, params, headers, auth, limit), None)
                    if error is None:
                        outcome = {"reply": {"status": result.status, "url": net.without_userinfo(result.url),
                                             "headers": _reply_headers(result.headers),
                                             "body": self.bodies.put(result.content)}}
                    elif isinstance(error, net.FetchError) and error.kind == "http" and error.reply is not None:
                        address, reply_headers = error.reply  # a status of 400 or more: its body is not read
                        outcome = {"reply": {"status": error.http_status, "url": net.without_userinfo(address),
                                             "headers": _reply_headers(reply_headers), "body": None}}
                    elif isinstance(error, net.FetchError):
                        outcome = {"failure": {"kind": error.kind, "status": None}}
                    else:  # a fault in the attempt itself: its source fails with "unexpected error"
                        outcome = {"failure": {"kind": "unexpected", "status": None}}
                    self.add_exchange("http", request, outcome, before, client.session.cookies, started, t1, second)

    def claude_http_client(self) -> httpx2.Client:
        if self.claude_transport is not None:
            return _RecordingClient(self, transport=self.claude_transport)
        return _RecordingClient(self)


def _credential_state(name: str) -> str:
    value = os.environ.get(name)
    if value is None:
        return "absent"
    if value == "":
        return "empty"
    return "blank" if not value.strip() else "set"


def _git(folder: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip()


def _versions() -> dict[str, str | None]:
    found: dict[str, str | None] = {"python": platform.python_version()}
    for name in LIBRARIES:
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            found[name] = None
    return found


def describe(cfg: Config, *, use_claude: bool, no_claude: bool, ignore_schedule: bool, config_path: str | None,
             data_dir: Path, settings: dict[str, str | None]) -> dict[str, Any]:
    """bundle.json's fields that are known before the run."""
    code_changes = _git(ROOT, "status", "--porcelain", "--untracked-files=no")
    data_top = _git(data_dir, "rev-parse", "--show-toplevel")
    data_revision = None
    if data_top and Path(data_top).resolve() == data_dir.resolve():  # only a checkout of the data itself
        data_revision = _git(data_dir, "rev-parse", "HEAD")
    return {
        "format": FORMAT,
        "flags": {"no_claude": no_claude, "ignore_schedule": ignore_schedule, "config": config_path},
        "claude": {
            "enabled": use_claude,
            "routes": [r for r, key in (("anthropic", "ANTHROPIC_API_KEY"), ("openrouter", "OPENROUTER_API_KEY"))
                       if os.environ.get(key, "").strip()],
            "model": claude.model_name(cfg.claude),
        },
        "zulip_credentials": all(os.environ.get(name) for name in ("ZULIP_EMAIL", "ZULIP_API_KEY")),
        "github_auth": "token" if os.environ.get("GITHUB_TOKEN") else "none",
        "credentials": {name: _credential_state(name) for name in CREDENTIALS},
        "settings": settings,
        "code_revision": _git(ROOT, "rev-parse", "HEAD"),
        "code_changed": None if code_changes is None else bool(code_changes),
        "data_revision": data_revision,
        "versions": _versions(),
    }


def _forms(value: str) -> set[bytes]:
    """The ways a value can stand in a bundle or a log: as it is, URL-encoded, JSON-escaped, and as
    Python quotes it in an error (a file or a line is also searched once percent-decoded, which
    covers other percent encodings). A byte that is no UTF-8 stands in a variable of the environment as
    half a surrogate pair, and is searched for as that byte."""
    found = {value, quote(value, safe="", errors="surrogateescape"), quote_plus(value, errors="surrogateescape"),
             json.dumps(value)[1:-1],
             json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1], repr('"' + value)[2:-1]}
    found |= {writable(f) for f in found}  # a warning is logged through `writable`
    return {f.encode("utf-8", how) for f in found if f for how in ("surrogatepass", "surrogateescape")}


def find_secrets(folder: Path, cookie_values: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Which credentials appear in a file under `folder`, searched as the file is and once
    percent-decoded: every credential value the run was given, one it could not use included
    (`keys.given`), of any length, in each of its forms (`_forms`); the Zulip pair as Basic
    authentication writes it; and every cookie value the run saw, on any hop, of at least
    COOKIE_SECRET_MIN characters. Returns the variable's name (or "a cookie value") and the file,
    never the value."""
    return _search(_files_under(folder), _needles(cookie_values))


def _files_under(folder: Path) -> dict[str, Path]:
    return {p.relative_to(folder).as_posix(): p for p in sorted(folder.rglob("*")) if p.is_file() and not p.is_symlink()}


def published_secrets(data_dir: Path, cookie_values: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """`find_secrets` over the files the run manages in `data_dir`: what the hourly job commits,
    caches and publishes."""
    return _search(managed_files(data_dir), _needles(cookie_values))


def _needles(cookie_values: set[str] | frozenset[str]) -> list[tuple[str, bytes]]:
    needles: list[tuple[str, bytes]] = []
    for name in CREDENTIALS:
        raw = given(name)  # also one that was set aside
        if raw and raw.strip():
            for value in {raw, raw.strip()}:
                needles += [(name, f) for f in _forms(value)]
    email, key = given("ZULIP_EMAIL"), given("ZULIP_API_KEY")
    if email and key and email.strip() and key.strip():  # `:` alone, in Basic form, is a scrap of ordinary text
        for pair in {f"{email}:{key}", f"{email.strip()}:{key.strip()}"}:  # as given, and as it is sent
            for encoding in ("utf-8", "latin-1"):
                with contextlib.suppress(UnicodeEncodeError):
                    needles.append(("ZULIP_EMAIL and ZULIP_API_KEY (Basic)", base64.b64encode(pair.encode(encoding))))
    for value in cookie_values:
        if len(value) >= COOKIE_SECRET_MIN:
            needles += [("a cookie value", f) for f in _forms(value)]
    return needles


def _search(files: dict[str, Path], needles: list[tuple[str, bytes]]) -> list[str]:
    return sorted({f"{label} in {name}" for name, path in files.items() for label in _held(path.read_bytes(), needles)})


def _held(data: bytes, needles: list[tuple[str, bytes]]) -> set[str]:
    """The names of the needles in `data`, as it is or once percent-decoded."""
    renderings = (data, unquote_to_bytes(data)) if b"%" in data else (data,)
    return {label for label, needle in needles if any(needle in r for r in renderings)}


def shown_log(text: str, recorder: Recorder | None) -> str:
    """`text` as the job's public log may show it: each line that holds a credential of the
    environment or a cookie value the run saw (as `find_secrets` looks for them) is replaced by
    one that names what it held, and all of `text` when a reply's cookie values could not be kept.
    A reply's cookies are kept before any of its words can be logged, so a line may be printed as
    soon as it comes. A value cut short (`clip`) is not found."""
    if recorder is not None and recorder.cookies_missed:
        return "[log] not shown: it could not be searched for every cookie value the run saw"
    needles = _needles(recorder.cookie_values if recorder is not None else frozenset())
    # A key with a line break in it, which no request can carry, would stand on two lines.
    held = _held(text.encode("utf-8", "surrogatepass"), [n for n in needles if b"\n" in n[1]])
    if held:
        return f"[log] not shown, as it holds {' and '.join(sorted(held))}"
    lines = []
    for line in text.split("\n"):
        held = _held(line.encode("utf-8", "surrogatepass"), needles)
        lines.append(f"[log] a line is not shown, as it holds {' and '.join(sorted(held))}" if held else line)
    return "\n".join(lines)


def _end_with(error: BaseException, recorder: Recorder | None) -> int:
    """End the command with an error that stopped its run: raised as it is, unless a line of the
    traceback Python would print for it must not be shown (`shown_log`). Then the rest of the
    traceback is printed here, with the error's type, which never quotes a reply, and the exit
    status is 1, as for an error raised."""
    text = "".join(traceback.format_exception(error))
    shown = shown_log(text, recorder)
    if shown == text:
        raise error
    print(shown.rstrip("\n"), file=sys.stderr)
    print(f"[log] the run stopped with {type(error).__name__}", file=sys.stderr)
    return 1


def _capture_inputs(stage: Path, captured: dict[str, bytes], config_path: Path) -> dict[str, Any]:
    """Copy the managed files as `_capture_files` read them, the config, the synonyms and the
    schema into stage/before, each within the free-space floor; return bundle.json's `before` (the
    managed files and the inputs, each with its size and sha256, and what was absent). The run
    reads its config, synonyms and schema from these copies."""
    before = stage / "before"
    files: dict[str, Any] = {}
    for name, data in captured.items():
        dest = before / "data" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        _write_within_floor(dest, data)
        files[name] = _entry(data)
    absent = [name for name in FIXED_FILES if name not in files]
    inputs = {}
    (before / "config").mkdir(parents=True)
    try:
        config = Path(config_path).read_bytes()
    except OSError as e:
        raise InputRefused(f"the config cannot be read ({type(e).__name__}): {writable(str(config_path))}") from None
    _write_within_floor(before / "config" / "sources.yaml", config)
    inputs["config/sources.yaml"] = _entry(config)
    try:
        synonyms = SYNONYMS_PATH.read_bytes()
    except FileNotFoundError:
        absent.append(SYNONYMS_ENTRY)
    else:
        _write_within_floor(before / "config" / "search_synonyms.yaml", synonyms)
        inputs[SYNONYMS_ENTRY] = _entry(synonyms)
    schema = store.SCHEMA_PATH.read_bytes()
    (before / "schema").mkdir(parents=True)
    _write_within_floor(before / "schema" / "news.schema.json", schema)
    inputs["schema/news.schema.json"] = _entry(schema)
    return {"absent": absent, "files": files, "inputs": inputs}


def _write_bundle(stage: Path, recorder: Recorder, info: dict[str, Any], data_dir: Path | None) -> None:
    """events.jsonl, produced.json (when the run finished: `data_dir`) and bundle.json, in staging."""
    (stage / "events.jsonl").write_text("".join(_dumps(e) + "\n" for e in recorder.events), encoding="utf-8")
    if data_dir is not None:
        files: dict[str, Any] = {name: None for name in FIXED_FILES}
        for name, path in managed_files(data_dir).items():
            data = path.read_bytes()
            files[name] = _entry(data)
            if name == "meta.json":
                recorder.bodies.put(data)  # for the comparison that leaves out its elapsed times
        produced = {"format": FORMAT, "files": dict(sorted(files.items()))}
        (stage / "produced.json").write_text(json.dumps(produced, indent=1) + "\n", encoding="utf-8")
    (stage / "bundle.json").write_text(json.dumps(_json_value(info), indent=1, ensure_ascii=True) + "\n",
                                       encoding="utf-8")


def _write_complete(folder: Path) -> None:
    """complete.json, the last file written into the staging folder."""
    files = {name: _sha256((folder / name).read_bytes()) for name in SEALED}
    (folder / COMPLETE).write_text(json.dumps({"format": FORMAT, "files": files}, indent=1) + "\n", encoding="utf-8")


@contextmanager
def _schema_from(path: Path) -> Iterator[None]:
    """Every validator made while inside reads the schema at `path` (the bundle's copy)."""
    real = store.SCHEMA_PATH
    store.SCHEMA_PATH = path
    try:
        yield
    finally:
        store.SCHEMA_PATH = real


def _check_outputs(data_dir: Path, cookie_values: set[str]) -> None:
    """After a run that finished, recorded or not, search the files it manages (what the hourly
    job commits, caches and publishes) for every credential in the environment and every cookie
    value the run saw (`published_secrets`). A find, or a search that cannot finish, is
    CredentialInOutput: the files must not be published (D57)."""
    try:
        leaked = published_secrets(data_dir, cookie_values)
    except Exception as e:
        raise CredentialInOutput(f"the run's files could not be searched for credentials ({_failure_text(e)}), so "
                                 "they must not be published") from None
    if leaked:
        raise CredentialInOutput("a credential or a cookie value is in the run's files, which must not be "
                                 "published: " + "; ".join(leaked))


@dataclass
class Progress:
    """How far a recording got, for the command line (`record_command`). `run` is "not started"
    until the run begins, "running" while it runs, "finished" once it has written its files, and
    "failed" when it stopped with an error of its own, kept in `error`. A recorder failure stops
    only the recording (D57), so a run that did not start wrote nothing; one still "running" when
    an error came out of `record_run` was stopped by something that escaped a recorder hook, after
    live work (a Claude request) may have been done, and whether it wrote its files is unknown.
    `recorder` holds the cookie values the run saw, which its log is searched for."""
    run: str = "not started"
    error: BaseException | None = None
    recorder: Recorder | None = None


def record_run(folder: Path, *, data_dir: Path, config_path: str | Path | None = None, no_claude: bool = False,
               ignore_schedule: bool = False, now: Any = None, claude_transport: httpx2.BaseTransport | None = None,
               log: Callable[[str], None] = print, progress: Progress | None = None) -> dict[str, Any] | None:
    """A normal run (`news.run.run`) that also writes a bundle to `folder`, a new folder outside
    the code checkout and the data (`_check_paths`). Refused at once, before anything changes,
    when another run, recording or replay is in progress in this process. The folder is reserved
    with an exclusive mkdir (mode 0700); everything is written into a private staging folder next
    to it, which is searched for credentials, gets complete.json last, and is renamed into place
    in one step. Nothing this call did not create is ever removed. The run reads its config,
    synonyms and schema from the copies in the bundle, and writes the same files as without the
    recording; nothing else may write the data folder meanwhile (the single-writer rule). Returns
    the run's meta. `claude_transport` stands in for the network for Claude (tests). `progress`,
    when given, tells how far the run got (`Progress`)."""
    progress = progress if progress is not None else Progress()
    with util.exclusive_run("record", BundleError), usable_keys(log):
        folder, data_dir = Path(folder), Path(data_dir)
        captured = _capture_files(data_dir)  # first: a link in the data refuses the run's inputs, not the recording
        target = _check_paths(folder, data_dir)
        settings = {name: os.environ.get(name) for name in SETTINGS}
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(target, 0o700)
        except FileExistsError:
            raise BundleError(f"{folder} already exists; a recording needs a new folder") from None
        stage: Path | None = None
        published = False
        try:
            stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=".staging", dir=target.parent))
            recorder = progress.recorder = Recorder(stage, claude_transport)
            info: dict[str, Any] = {}
            before = _capture_inputs(stage, captured, Path(config_path) if config_path else CONFIG_PATH)
            try:
                cfg = load_config(stage / "before" / "config" / "sources.yaml")
            except ConfigError as e:
                raise InputRefused(f"the config does not load: {e}") from None
            use_claude = False if no_claude else claude.enabled()
            info = describe(cfg, use_claude=use_claude, no_claude=no_claude, ignore_schedule=ignore_schedule,
                            config_path=str(config_path) if config_path else None, data_dir=data_dir, settings=settings)
            info["before"] = before
            now = parse_iso(iso(now or utcnow()))  # whole seconds, as bundle.json keeps it; read last
            meta, run_error = None, None
            with _schema_from(stage / "before" / "schema" / "news.schema.json"):
                util.start_session(recorder)
                progress.run = "running"
                try:
                    meta = run_module.run(cfg, data_dir=data_dir, now=now, use_claude=use_claude,
                                          ignore_schedule=ignore_schedule, log=log,
                                          synonyms_path=stage / "before" / "config" / "search_synonyms.yaml")
                    progress.run = "finished"
                except Exception as e:  # the run failed: its bundle is kept for inspection, never replayed
                    run_error = e
                    progress.run, progress.error = "failed", e
                finally:
                    util.end_session()
            if run_error is None:  # the run wrote its files: check them, whatever becomes of the bundle
                if recorder.cookies_missed:
                    raise CredentialInOutput("the run's files could not be searched for every cookie value the run "
                                             "saw, so they must not be published")
                _check_outputs(data_dir, recorder.cookie_values)
            if recorder.failure is not None:
                raise RecordingFailed(f"the recording stopped during the run: {_failure_text(recorder.failure)}")
            info.update(start=iso(now), start_wall=recorder.start_wall, run_finished=run_error is None)
            _write_bundle(stage, recorder, info, data_dir if run_error is None else None)
            found = find_secrets(stage, recorder.cookie_values)
            if found:
                raise BundleError("the recording held a credential and was not kept: " + "; ".join(found))
            if run_error is None:
                _write_complete(stage)
            os.replace(stage, target)  # publish, in one step: the reserved, empty folder is replaced
            published = True
            if run_error is not None:
                raise run_error
            return meta
        finally:
            if not published:
                if stage is not None:
                    shutil.rmtree(stage, ignore_errors=True)  # made by this call
                try:
                    os.rmdir(target)  # reserved by this call; left alone if anything was put in it
                except OSError:
                    pass


# Exit statuses of `--record` besides 0 (recorded), 1 (the run's own error, a credential in its
# files, or an unknown end) and 2 (a usage error, or refused inputs). The hourly job's step runs
# again without recording on the first and goes on without a bundle on the second
# (.github/scripts/recording.sh, D57).
RERUN_WITHOUT_RECORDING = 3  # the recording was refused before the run started
WRITTEN_WITHOUT_RECORDING = 4  # the run wrote its files, as without a recording; the bundle was not kept


def _failure_text(error: BaseException) -> str:
    """A recording failure for a message: the recording's own words, an OSError's reason and file,
    or else only the error's type."""
    if isinstance(error, (BundleError, RecordingFailed)):
        return writable(str(error))
    if isinstance(error, OSError):
        where = f" ({error.filename})" if error.filename else ""
        return writable(f"{type(error).__name__}: {error.strerror or 'no reason given'}{where}")
    return f"the recording failed ({type(error).__name__})"


class _Busy(BundleError):
    """Another run holds the lock."""


def record_command(folder: Path, *, data_dir: Path, config_path: str | None, no_claude: bool,
                   ignore_schedule: bool) -> int:
    """`python -m news.run --record DIR`: 0 when the run finished and its bundle was published. A
    failure of the recording, whatever raised it, never ends as the run's own error would: 3
    (RERUN_WITHOUT_RECORDING) only when the recording was refused before the run started (the
    folder refused or taken, no staging folder, too little free space for the snapshot, another run
    in this process), so it wrote nothing; 4 (WRITTEN_WITHOUT_RECORDING) when the run
    finished and wrote its files as without a recording (the recorder stopped during it, a
    credential found in the bundle only, a bundle file not written). 2 when the run's inputs are
    refused (`InputRefused`); 1 when the run's files hold a credential or a cookie value, or could
    not be searched (`CredentialInOutput`), and when an error escaped while the run was running,
    so whether it wrote its files is unknown; and the run's own error is raised as without a
    recording (exit 1), even when its unfinished bundle could not be kept either. Messages are the
    recording's own words, or an error's type (and an OSError's reason), never text from a reply.
    The run's log is printed when it ends, however it ends, without the lines that hold a credential
    or a cookie value (`shown_log`), and not at all on `CredentialInOutput`: a warning in it can
    quote the same reply (D62). The traceback of an error that ends the command is searched too.
    The lock is held until all of that is searched: a replay in another thread would put its own keys
    in the place of the real ones."""
    try:
        with util.exclusive_run("record", _Busy):
            return _record_command(folder, data_dir=data_dir, config_path=config_path, no_claude=no_claude,
                                   ignore_schedule=ignore_schedule)
    except _Busy as e:
        print(f"[record] {_failure_text(e)}", file=sys.stderr)
        print("[record] the run did not start, so it wrote no file", file=sys.stderr)
        return RERUN_WITHOUT_RECORDING


def _record_command(folder: Path, *, data_dir: Path, config_path: str | None, no_claude: bool,
                    ignore_schedule: bool) -> int:
    progress = Progress()
    lines: list[str] = []
    try:
        try:
            record_run(folder, data_dir=data_dir, config_path=config_path, no_claude=no_claude,
                       ignore_schedule=ignore_schedule, progress=progress, log=lines.append)
        except CredentialInOutput:
            lines = ["[record] the run's log is not shown, as it can quote what the files hold"]
            raise
        finally:
            if lines:
                print(shown_log("\n".join(lines), progress.recorder))
        return 0
    except InputRefused as e:
        print(f"[record] {writable(str(e))}", file=sys.stderr)
        return 2
    except CredentialInOutput as e:
        print(f"[record] {writable(str(e))}", file=sys.stderr)
        return 1
    except (Exception, RecordingFailed) as e:
        if progress.run == "failed":
            if e is not progress.error:
                print(f"[record] the run stopped with an error, and its unfinished recording was not kept either: "
                      f"{_failure_text(e)}", file=sys.stderr)
                progress.error.__suppress_context__ = True  # the recording's failure has its line above
            return _end_with(progress.error, progress.recorder)
        print(f"[record] {_failure_text(e)}", file=sys.stderr)
        if progress.run == "finished":
            print("[record] the run finished and wrote its files; only its recording was not kept", file=sys.stderr)
            return WRITTEN_WITHOUT_RECORDING
        if progress.run == "running":  # escaped a recorder hook: live work may be done, no second run
            print("[record] the run was stopped while running; whether it wrote its files is unknown (completion "
                  "unknown)", file=sys.stderr)
            return 1
        print("[record] the run did not start, so it wrote no file", file=sys.stderr)
        return RERUN_WITHOUT_RECORDING
    except BaseException as e:  # interrupted
        return _end_with(e, progress.recorder)


def unrecorded_command(cfg: Config, *, data_dir: Path, no_claude: bool, ignore_schedule: bool) -> int:
    """`python -m news.run` without `--record`, such as the hourly job's second try: each line of the
    log is printed as it comes, unless it holds a credential or a cookie value (`shown_log`), and
    an error that stops the run is raised under the same condition (`_end_with`). The files of a
    run that finished are searched as after a recorded one: 1 when they must not be published."""
    with util.exclusive_run("run"):  # until all is searched, as in `record_command`
        recorder = Recorder(None)
        try:
            util.start_session(recorder)
            try:
                run_module.run(cfg, data_dir=data_dir, use_claude=False if no_claude else None,
                               ignore_schedule=ignore_schedule, log=lambda line: print(shown_log(line, recorder)))
            finally:
                util.end_session()
        except BaseException as e:
            return _end_with(e, recorder)
        try:  # the run wrote its files: search them, as after a recorded run
            if recorder.cookies_missed:
                raise CredentialInOutput("the run's files could not be searched for every cookie value the run "
                                         "saw, so they must not be published")
            _check_outputs(data_dir, recorder.cookie_values)
        except CredentialInOutput as e:
            print(f"[run] {writable(str(e))}", file=sys.stderr)
            return 1
        return 0


# ---------- reading and checking a bundle ----------

@dataclass
class Bundle:
    folder: Path
    info: dict[str, Any]
    events: list[dict[str, Any]]
    produced: dict[str, Any]
    bodies: _Bodies
    meta: bytes  # the recorded meta.json
    data: dict[str, bytes] = field(default_factory=dict)  # before/data, verified, by path
    inputs: dict[str, bytes] = field(default_factory=dict)  # config, synonyms and schema, verified


def _need(condition: Any, message: str) -> None:
    if not condition:
        raise BundleError(message)


def _is_number(value: Any) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:  # an integer too large for a float
        return False


def _is_size(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def _is_entry(value: Any) -> bool:
    return isinstance(value, dict) and _is_size(value.get("size")) and _is_hex(value.get("sha256"))


def _parse_json(data: bytes, label: str) -> Any:
    try:
        return _strict_json(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise BundleError(f"{label} is not valid JSON") from None


def _environment_text(value: Any) -> bool:
    """A text the environment can hold: no NUL, and writable as UTF-8 (no lone surrogate)."""
    if not isinstance(value, str) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _check_info(info: Any) -> None:
    _need(isinstance(info, dict), "bundle.json is not an object")
    _need(info.get("format") == FORMAT, f"bundle.json: format is not {FORMAT}")
    _need(info.get("run_finished") is True, "bundle.json: the recorded run did not finish")
    start = info.get("start")
    try:
        parsed = parse_iso(start) if isinstance(start, str) else None
    except (OverflowError, ValueError):
        parsed = None
    _need(parsed is not None and iso(parsed) == start, "bundle.json: start is not a time written as the run writes it")
    _need(_is_number(info.get("start_wall")), "bundle.json: start_wall is not a number")
    flags = info.get("flags")
    _need(isinstance(flags, dict) and isinstance(flags.get("no_claude"), bool)
          and isinstance(flags.get("ignore_schedule"), bool)
          and (flags.get("config") is None or isinstance(flags.get("config"), str)), "bundle.json: flags are malformed")
    _need(isinstance(info.get("claude"), dict) and isinstance(info["claude"].get("enabled"), bool),
          "bundle.json: claude.enabled is not true or false")
    credentials = info.get("credentials")
    _need(isinstance(credentials, dict) and set(credentials) == set(CREDENTIALS)
          and all(v in CREDENTIAL_STATES for v in credentials.values()), "bundle.json: credentials are malformed")
    settings = info.get("settings")
    _need(isinstance(settings, dict) and set(settings) == set(SETTINGS)
          and all(v is None or _environment_text(v) for v in settings.values()), "bundle.json: settings are malformed")
    before = info.get("before")
    _need(isinstance(before, dict) and isinstance(before.get("absent"), list) and isinstance(before.get("files"), dict)
          and isinstance(before.get("inputs"), dict), "bundle.json: before is malformed")
    absent, files = before["absent"], before["files"]
    _need(all(a in FIXED_FILES or a == SYNONYMS_ENTRY for a in absent) and len(set(absent)) == len(absent),
          "bundle.json: before.absent is malformed")
    _need(all(_managed_name(name) and _is_entry(entry) for name, entry in files.items()),
          "bundle.json: before.files is malformed")
    _need(all((name in files) != (name in absent) for name in FIXED_FILES),
          "bundle.json: before.files and before.absent do not each name every managed file once")
    wanted = set(INPUTS) - ({SYNONYMS_ENTRY} if SYNONYMS_ENTRY in absent else set())
    _need(set(before["inputs"]) == wanted and all(_is_entry(e) for e in before["inputs"].values()),
          "bundle.json: before.inputs is malformed")


def _check_produced(doc: Any) -> None:
    _need(isinstance(doc, dict) and doc.get("format") == FORMAT and isinstance(doc.get("files"), dict),
          "produced.json is malformed")
    for name, entry in doc["files"].items():
        _need(_managed_name(name), "produced.json names a file a run does not manage")
        _need(entry is None or _is_entry(entry), "produced.json: an entry is malformed")
    _need(all(name in doc["files"] for name in FIXED_FILES), "produced.json does not list every managed file")
    _need(isinstance(doc["files"].get("meta.json"), dict), "produced.json has no meta.json")


def _check_cookies(cookies: Any, where: str) -> None:
    _need(isinstance(cookies, list), f"{where}: cookies is not a list")
    for c in cookies:
        _need(isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("domain"), str)
              and isinstance(c.get("path"), str) and isinstance(c.get("secure"), bool)
              and (c.get("expires") is None or (isinstance(c.get("expires"), int) and not isinstance(c["expires"], bool)
                                                and _is_number(c["expires"]))),
              f"{where}: a cookie is malformed")


def _check_exchange(event: dict[str, Any], where: str) -> list[str]:
    """An `http` or `claude` event's shape, by the same outcome rule the writer follows; returns
    the body references it holds."""
    kind = event["event"]
    request = event.get("request")
    _need(isinstance(request, dict) and isinstance(request.get("method"), str) and isinstance(request.get("url"), str)
          and isinstance(request.get("headers"), dict)
          and all(isinstance(k, str) and isinstance(v, str) for k, v in request["headers"].items())
          and isinstance(request.get("auth"), list) and all(a in AUTH_KINDS for a in request["auth"])
          and isinstance(request.get("cookie"), bool)
          and (request.get("timeout") is None or _is_number(request.get("timeout"))), f"{where}: request is malformed")
    refs = []
    if kind == "http":
        _need(isinstance(request.get("prepared"), bool), f"{where}: request.prepared is not true or false")
    else:
        _need(_is_hex(request.get("body")), f"{where}: the request's body is not a sha256")
        refs.append(request["body"])
    outcome = event.get("outcome")
    _need(isinstance(outcome, dict) and len(outcome) == 1 and ("reply" in outcome or "failure" in outcome),
          f"{where}: outcome is neither a reply nor a failure")
    if "reply" in outcome:
        reply = outcome["reply"]
        _need(isinstance(reply, dict) and isinstance(reply.get("status"), int) and not isinstance(reply["status"], bool)
              and reply["status"] in STATUSES and isinstance(reply.get("url"), str) and "body" in reply
              and isinstance(reply.get("headers"), dict)
              and all(isinstance(k, str) and isinstance(v, str) for k, v in reply["headers"].items()),
              f"{where}: reply is malformed")
        if kind == "http":
            _need(request["prepared"], f"{where}: a reply to a request that was not prepared")
            if reply["status"] >= 400:
                _need(reply["body"] is None, f"{where}: a reply of 400 or more has a body (the code does not read one)")
            else:
                _need(_is_hex(reply["body"]), f"{where}: the reply's body is not a sha256")
                refs.append(reply["body"])
        else:
            _need(_is_hex(reply["body"]), f"{where}: the reply's body is not a sha256")
            refs.append(reply["body"])
    else:
        failure = outcome["failure"]
        kinds = SOURCE_FAILURES if kind == "http" else tuple(CLAUDE_FAILURES)
        _need(isinstance(failure, dict) and failure.get("kind") in kinds and failure.get("status") is None,
              f"{where}: failure is malformed")
    if "cookies" in event:
        _check_cookies(event["cookies"], where)
    if kind == "claude" or request.get("prepared"):
        _need(isinstance(event.get("cookie_clock"), int) and not isinstance(event["cookie_clock"], bool)
              and _is_number(event["cookie_clock"]), f"{where}: cookie_clock is not a whole number")
    _need(_is_number(event.get("t0")) and _is_number(event.get("t1")) and event["t0"] <= event["t1"],
          f"{where}: t0 and t1 are not numbers with t0 <= t1")
    return refs


def _parse_events(data: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise BundleError("events.jsonl is not UTF-8") from None
    events, refs = [], []
    lines = text.split("\n")  # only "\n" ends a line: JSON text may hold other line separators
    _need(lines[-1] == "", "events.jsonl does not end with a line break")
    for n, line in enumerate(lines[:-1], 1):
        where = f"events.jsonl line {n}"
        try:
            event = _strict_json(line)
        except (ValueError, RecursionError):
            raise BundleError(f"{where} is not valid JSON") from None
        _need(isinstance(event, dict), f"{where} is not an object")
        kind = event.get("event")
        if kind == "check":
            _need(isinstance(event.get("name"), str) and isinstance(event.get("attrs"), dict) and _is_number(event.get("t")),
                  f"{where}: a check is malformed")
        elif kind == "wait":
            _need(_is_number(event.get("seconds")) and _is_number(event.get("t")), f"{where}: a wait is malformed")
        elif kind == "value":
            _need(event.get("which") in ("wall_clock", "jitter") and _is_number(event.get("value")),
                  f"{where}: a value is malformed")
        elif kind in ("http", "claude"):
            refs += _check_exchange(event, where)
        else:
            raise BundleError(f"{where}: an event of an unknown kind")
        events.append(event)
    return events, refs


def _read_before(before: Path, declared: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """before/'s files, each read once and checked against its size and sha256: exactly the declared
    data files and inputs (config, synonyms unless absent, schema), as regular files, no links and
    no other entry. Returns the verified bytes."""
    def verified(path: Path, label: str, entry: dict[str, Any]) -> bytes:
        data = _read_regular(path, label)
        _need(len(data) == entry["size"] and _sha256(data) == entry["sha256"], f"{label} does not match bundle.json")
        return data

    _real_dir(before, "before/")
    for entry in os.scandir(before):
        _need(entry.name in ("data", "config", "schema"), "before/ holds an entry a bundle does not have")
    found: set[str] = set()
    data_dir = before / "data"
    if os.path.lexists(data_dir):
        _real_dir(data_dir, "before/data/")
        for entry in os.scandir(data_dir):
            if entry.name == "archive" and entry.is_dir(follow_symlinks=False):
                found.update(f"archive/{month.name}" for month in os.scandir(entry.path))
            else:
                found.add(entry.name)
    _need(found == set(declared["files"]), "before/data/ does not hold exactly the files bundle.json lists")
    data = {name: verified(data_dir / name, f"before/data/{writable(name)}", entry)
            for name, entry in declared["files"].items()}
    for sub, names in (("config", ("sources.yaml", "search_synonyms.yaml")), ("schema", ("news.schema.json",))):
        _real_dir(before / sub, f"before/{sub}/")
        for entry in os.scandir(before / sub):
            _need(entry.name in names and f"{sub}/{entry.name}" in declared["inputs"],
                  f"before/{sub}/ holds an entry bundle.json does not list")
    inputs = {name: verified(before / name, f"before/{name}", entry) for name, entry in declared["inputs"].items()}
    return data, inputs


def load_bundle(folder: Path) -> Bundle:
    """The bundle in `folder`, after checking all of it before anything else happens, reading each
    file once and keeping the verified bytes: complete.json and the files it seals; the shape of
    bundle.json, produced.json and every event; the recorded meta.json; every body referenced (64
    hex digits, a regular file with that sha256); and before/. Any problem is a BundleError naming
    the file, and the line for an event."""
    _real_dir(folder, "the bundle folder")
    try:
        complete_bytes = _read_regular(folder / COMPLETE, COMPLETE)
    except BundleError:
        raise BundleError(f"{COMPLETE} is missing or not a file: the recorded run did not finish, "
                          "or the recording did not pass its checks") from None
    complete = _parse_json(complete_bytes, COMPLETE)
    _need(isinstance(complete, dict) and complete.get("format") == FORMAT and isinstance(complete.get("files"), dict),
          f"{COMPLETE} is malformed")
    sealed = {}
    for name in SEALED:
        sealed[name] = _read_regular(folder / name, name)
        _need(_sha256(sealed[name]) == complete["files"].get(name), f"{name} does not match {COMPLETE}")
    info = _parse_json(sealed["bundle.json"], "bundle.json")
    _check_info(info)
    produced = _parse_json(sealed["produced.json"], "produced.json")
    _check_produced(produced)
    events, refs = _parse_events(sealed["events.jsonl"])
    bodies = _Bodies(folder / "bodies")
    for ref in refs:
        bodies.get(ref)
    meta_entry = produced["files"]["meta.json"]
    meta = bodies.get(meta_entry["sha256"])
    _need(len(meta) == meta_entry["size"], "produced.json: meta.json's size does not match its body")
    try:
        _meta_doc(meta, "recorded")
    except ValueError as e:
        raise BundleError(str(e)) from None
    data, inputs = _read_before(folder / "before", info["before"])
    return Bundle(folder, info, events, produced, bodies, meta, data, inputs)


# ---------- replay ----------

class _Unreachable(httpx2.BaseTransport):
    def __init__(self, replayer: Replayer):
        self.replayer = replayer

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.replayer.fail("the run sent a Claude request past the replay\n  expected: a replayed attempt\n"
                           "  actual:   a request to the transport")


class _ReplayClient(claude.HttpClient):
    """Serves the recorded Claude attempts, in order, after matching each request. Its cookie jar
    holds the recorded cookies (dummy values), less those expired at the second the recorded
    request's jar judged expiry by."""

    def __init__(self, replayer: Replayer):
        super().__init__(transport=_Unreachable(replayer))
        self.cookies.jar.set_policy(http.cookiejar.DefaultCookiePolicy())  # older recordings have cookies
        self._replayer = replayer
        self._cookie_list: list[dict[str, Any]] = []

    def build_request(self, *args: Any, **kwargs: Any) -> httpx2.Request:
        _set_cookies(self.cookies.jar, _live(self._cookie_list, self._replayer.cookie_second("claude")))
        return super().build_request(*args, **kwargs)

    def send(self, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        r = self._replayer
        described, body = claude_request(request)
        actual = f"claude request {writable(described['method'])} {_endpoint(described['url'])}"
        event = r.take("claude", actual)
        recorded = event["request"]
        r.match(request_difference(recorded, described, (r.body(recorded["body"]), body)), event, actual)
        if "cookies" in event:
            self._cookie_list = event["cookies"]
        r.now = event["t1"]
        outcome = event["outcome"]
        if "failure" in outcome:
            kind = outcome["failure"]["kind"]
            raise CLAUDE_FAILURES[kind](f"{kind} (replayed)", request=request)
        reply = outcome["reply"]
        served = [(k, v) for k, v in reply["headers"].items() if k.lower() not in UNSERVED]
        return httpx2.Response(reply["status"], headers=served, content=r.body(reply["body"]),
                               request=httpx2.Request(request.method, reply["url"]))


class Replayer:
    """The session of a replayed run: each call must match the next recorded event, which then
    gives the time, the value or the outcome. Nothing is sent and nothing waits; the run's clock
    reads the time of the last event (only `duration_seconds` and Claude's `seconds` read it
    outside a time decision); cookie expiry is judged at the second each recorded request's jar
    used."""

    replaying = True  # the environment is the recording's (`util.replaying`)

    def __init__(self, bundle: Bundle):
        self.bundle = bundle
        self.events = bundle.events
        self.bodies = bundle.bodies
        self.start_wall = float(bundle.info["start_wall"])
        self.next = 0
        self.now = 0.0
        self.failure: ReplayFailure | None = None
        self.source_cookies: list[dict[str, Any]] = []

    @property
    def position(self) -> str:
        return f"{self.next} of {len(self.events)}"

    def bind(self, *replaced: Callable[..., Any]) -> None:
        pass  # a replay reads no clock, waits for nothing and draws no random number

    def cookie_second(self, kind: str) -> float:
        """The second the next event's request judged cookie expiry by, if that event is of `kind`
        and recorded it; else the virtual wall time (the recorded start plus the elapsed time)."""
        if self.next < len(self.events):
            event = self.events[self.next]
            if event.get("event") == kind and "cookie_clock" in event:
                return event["cookie_clock"]
        return self.start_wall + self.now

    def fail(self, message: str) -> NoReturn:
        """Stop the replay. The first failure is kept: `finish` raises it again even if something
        on the way caught it."""
        error = ReplayFailure(message)
        if self.failure is None:
            self.failure = error
        raise error

    def body(self, ref: Any) -> bytes:
        try:
            return self.bodies.get(ref)
        except BundleError as e:
            self.fail(f"event {self.position}: {e}")

    def take(self, kind: str, actual: str) -> dict[str, Any]:
        """The next recorded event, which must be of `kind`; `actual` describes the run's call."""
        if self.failure is not None:
            raise self.failure
        if self.next >= len(self.events):
            self.fail(f"the run went past the end of the recording ({len(self.events)} events)\n"
                      f"  expected: the end of the recording\n  actual:   {actual}")
        event = self.events[self.next]
        self.next += 1
        if event.get("event") != kind:
            self.fail(f"event {self.position} is not what the run did\n"
                      f"  expected: {_summary(event)}\n  actual:   {actual}")
        return event

    def match(self, difference: str | None, event: dict[str, Any], actual: str) -> None:
        if difference is not None:
            self.fail(f"event {self.position}: {difference}\n  expected: {_summary(event)}\n  actual:   {actual}")

    def clock(self) -> float:
        return self.now

    def check(self, name: str, attrs: dict[str, Any]) -> float:
        attrs = _json_value(attrs)
        actual = f"check {writable(name)} {_safe_attrs(attrs)}"
        event = self.take("check", actual)
        if event["name"] != name:
            self.match(f"check name: expected {writable(event['name'])}, actual {writable(name)}", event, actual)
        self.match(_attrs_difference(event["attrs"], attrs), event, actual)
        self.now = event["t"]
        return event["t"]

    def sleep(self, seconds: float) -> None:
        actual = f"wait of {_canonical(_json_value(seconds))} s"
        event = self.take("wait", actual)
        if not _same_value(event["seconds"], _json_value(seconds)):
            self.match(f"wait: expected {_canonical(event['seconds'])} s, actual {_canonical(_json_value(seconds))} s",
                       event, actual)
        self.now = event["t"] + seconds  # not slept

    def _value(self, which: str) -> float:
        event = self.take("value", f"value of {which}")
        if event["which"] != which:
            self.match(f"value: expected {event['which']}, actual {which}", event, f"value of {which}")
        return float(event["value"])

    def wall_clock(self) -> float:
        return self._value("wall_clock")

    def jitter(self) -> float:
        return self._value("jitter")

    def http_attempt(self, client: net.HttpClient, url: str, params: dict[str, Any] | None, headers: dict[str, str],
                     auth: tuple[str, str] | None, timeout: float, started: float, left: float | None) -> net.Response:
        """The recorded outcome of the next source attempt, once its request (built by the client's
        own `prepare`, with the recorded cookies not expired at the recorded second) matches,
        whether it was prepared included: a reply, or the failure rebuilt with the code's own
        wording (`status_failed` for a reply of 400 or more, `request_failed`)."""
        _set_cookies(client.session.cookies, _live(self.source_cookies, self.cookie_second("http")))
        request = source_request(client, url, params, headers, auth, net.attempt_limit(timeout, left))
        actual = f"http request {writable(request['method'])} {_endpoint(request['url'])}"
        event = self.take("http", actual)
        self.match(request_difference(event["request"], request), event, actual)
        if "cookies" in event:
            self.source_cookies = event["cookies"]
        self.now = event["t1"]
        outcome = event["outcome"]
        if "reply" in outcome:
            reply = outcome["reply"]
            if reply["body"] is None:  # a status of 400 or more, which fails the attempt
                error = net.status_failed(url, reply["status"])
                error.reply = (reply["url"], dict(reply["headers"]))
                raise error
            return net.Response(url=reply["url"], status=reply["status"], content=self.body(reply["body"]),
                                headers=dict(reply["headers"]))
        kind = outcome["failure"]["kind"]
        if kind == "unexpected":
            raise RuntimeError("an unexpected error in this attempt (replayed)")
        raise net.request_failed(url, kind)

    def claude_http_client(self) -> httpx2.Client:
        return _ReplayClient(self)

    def finish(self) -> None:
        """Raise the replay's failure, if any, or a failure for recorded events the run never reached."""
        if self.failure is not None:
            raise self.failure
        if self.next < len(self.events):
            self.fail(f"the run ended with {len(self.events) - self.next} recorded events left\n"
                      f"  expected: {_summary(self.events[self.next])}\n  actual:   the end of the run")


# What the in-process guard stops: in the replaying Python process, these socket calls and name
# lookups. It does not reach other processes or code that bypasses Python's socket module; an
# operating-system boundary (such as `docker run --network none`) covers those.
BLOCKED = ((socket.socket, ("connect", "connect_ex", "sendto", "sendmsg")),
           (socket, ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr")))


@contextmanager
def network_blocked(replayer: Replayer) -> Iterator[None]:
    """While inside, each call in BLOCKED stops the replay."""
    saved = [(owner, name, getattr(owner, name)) for owner, names in BLOCKED for name in names]

    def refuse(name: str) -> Callable[..., NoReturn]:
        def blocked(*args: Any, **kwargs: Any) -> NoReturn:
            replayer.fail(f"the run tried to reach the network during replay\n"
                          f"  expected: no network\n  actual:   socket {name}")
        return blocked

    try:
        for owner, name, _ in saved:
            setattr(owner, name, refuse(name))
        yield
    finally:
        for owner, name, value in saved:
            setattr(owner, name, value)


@contextmanager
def replay_environment(info: dict[str, Any], out: Path) -> Iterator[None]:
    """The environment as the recording found it: each credential unset, empty, blank (" ") or a
    dummy value as it was absent, empty, blank or set; the settings as recorded; USE_CLAUDE unset;
    and NETRC naming no file, so requests takes no credentials from ~/.netrc. All put back after."""
    saved = {name: os.environ.get(name) for name in REPLAYED_ENV}
    try:
        for name in REPLAYED_ENV:
            os.environ.pop(name, None)
        for name, state in info["credentials"].items():
            value = {"absent": None, "empty": "", "blank": " ",
                     "set": f"replay-dummy-{name.lower().replace('_', '-')}"}[state]
            if value is not None:
                os.environ[name] = value
        for name, value in info["settings"].items():
            if value is not None:
                os.environ[name] = value
        os.environ["NETRC"] = str(out / ".no-netrc")  # never created
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _fresh_output(folder: Path) -> Path:
    """A new folder for the replayed files: folder/replay, else replay-2, replay-3, ... (an
    exclusive mkdir, mode 0700). An existing one is never reused or removed."""
    for n in itertools.count(1):
        out = folder / ("replay" if n == 1 else f"replay-{n}")
        try:
            os.mkdir(out, 0o700)
        except FileExistsError:
            if n >= 1000:
                raise BundleError("too many replay folders in the bundle") from None
            continue
        except OSError as e:
            raise BundleError(f"cannot make a replay folder in the bundle ({type(e).__name__})") from None
        return out
    raise AssertionError("unreachable")


def replay(folder: Path, *, log: Callable[[str], None] = print) -> tuple[Path, list[str]]:
    """Run the recording in `folder` again into a fresh folder inside it (`_fresh_output`), from the
    verified bytes of the files it declares in `before/`, with its config, synonyms, schema, flags
    and start, the recorded environment (dummy credentials), and the network blocked. Refused at
    once when another run, recording or replay is in progress in this process. The whole bundle is
    checked first (`load_bundle`), before anything changes. Raises BundleError when the bundle
    cannot be replayed and ReplayFailure when a call does not match the recording; returns the
    output folder and how the files written differ from produced.json (nothing when they match)."""
    with util.exclusive_run("replay", BundleError):
        folder = Path(folder)
        _check_paths(folder, None)
        bundle = load_bundle(folder)
        if bundle.inputs["schema/news.schema.json"] != store.SCHEMA_PATH.read_bytes():
            raise BundleError("the schema differs from the one recorded; replay with the code the recording was "
                              "made with")
        private = Path(tempfile.mkdtemp(prefix="news-replay-inputs-"))  # the verified inputs, read by the run
        try:
            for name, data in bundle.inputs.items():
                (private / name).parent.mkdir(parents=True, exist_ok=True)
                (private / name).write_bytes(data)
            try:
                cfg = load_config(private / "config" / "sources.yaml")
            except ConfigError as e:
                raise BundleError(f"the recorded config does not load: {e}") from None
            out = _fresh_output(folder)
            try:
                for name, data in bundle.data.items():
                    (out / name).parent.mkdir(parents=True, exist_ok=True)
                    (out / name).write_bytes(data)
            except OSError as e:
                raise BundleError(f"cannot write the replay folder ({type(e).__name__})") from None
            replayer = Replayer(bundle)
            with replay_environment(bundle.info, out), network_blocked(replayer), \
                    _schema_from(private / "schema" / "news.schema.json"):
                util.start_session(replayer)
                try:
                    run_module.run(cfg, data_dir=out, now=parse_iso(bundle.info["start"]),
                                   use_claude=bundle.info["claude"]["enabled"],
                                   ignore_schedule=bundle.info["flags"]["ignore_schedule"], log=log,
                                   synonyms_path=private / SYNONYMS_ENTRY)
                finally:
                    util.end_session()
            replayer.finish()
            return out, compare_produced(bundle, out)
        finally:
            shutil.rmtree(private, ignore_errors=True)  # made by this call


def replay_command(folder: Path, diagnostics: bool = False) -> int:
    """`python -m news.run --replay DIR`: 0 when the replay matches, 1 when a valid recording
    disagrees with the run, 2 when the bundle cannot be replayed. Messages name events, paths,
    lengths and hashes, never text from a request or reply. The replayed run's own log
    (with a parser's traceback, which can quote a reply) and anything it writes to stderr are
    counted, not shown, unless `diagnostics` is set; so is an error that stops the replayed run
    (exit 1), which then shows only its type, and with `diagnostics` is raised as it is."""
    lines: list[str] = []
    captured = io.StringIO()
    log: Callable[[str], None] = print if diagnostics else lines.append
    quiet = contextlib.nullcontext() if diagnostics else contextlib.redirect_stderr(captured)
    try:
        with quiet:
            out, problems = replay(folder, log=log)
    except BundleError as e:
        print(f"[replay] cannot replay: {writable(str(e))}", file=sys.stderr)
        return 2
    except ReplayFailure as e:
        print(f"[replay] stopped: {writable(str(e))}", file=sys.stderr)
        return 1
    except Exception as e:  # the replayed run itself failed; its message can quote a reply
        if diagnostics:
            raise
        print(f"[replay] the replayed run stopped with an error ({type(e).__name__}); --diagnostics shows it",
              file=sys.stderr)
        return 1
    finally:
        if not diagnostics:
            logged = sum(line.count("\n") + 1 for line in lines)
            print(f"[replay] the replayed run wrote {logged} log lines and "
                  f"{len(captured.getvalue().splitlines())} lines of errors, not shown (--diagnostics shows them)")
    if problems:
        print("[replay] the files differ from the recording:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    matched = sum(1 for p in out.rglob("*") if p.is_file())  # with no difference, exactly produced.json's files
    print(f"[replay] all {matched} files match the recording "
          f"(meta.json without its elapsed times), and every recorded event was used; written to {writable(str(out))}")
    return 0


# ---------- test fixtures from a recording (D57) ----------

# The source kinds whose replies may become test fixtures, each with the extension tests/fixtures
# gives its replies (`fixture_path` in tests/conftest.py): public sources only. Zulip is never
# exported: its replies hold people's messages, and its fixtures stay synthetic.
EXPORT_KINDS = {"feed": "xml", "arxiv": "xml", "arxiv_rss": "xml", "github_releases": "json",
                "github_repos": "json", "hackernews": "json", "hf_papers": "json"}
NEVER_EXPORTED = ("zulip",)
EXPORT_MANIFEST = "manifest.json"
# A query parameter whose name holds one of these, in any case, keeps its name in the manifest but
# not its value.
CREDENTIAL_PARAMS = ("key", "token", "secret", "pass", "auth", "sig", "session", "cookie", "cred")
REMOVED = "<removed>"


def _scrubbed_url(url: str) -> str:
    """An attempt's address for the export manifest: as recorded (no user name or password), with
    the value of each query parameter whose name suggests a credential (CREDENTIAL_PARAMS)
    replaced by <removed>, and no fragment. Everything else is kept as it was sent, in order."""
    base, mark, query = url.partition("#")[0].partition("?")

    def secret(text: str) -> bool:
        return any(word in unquote_plus(text).lower() for word in CREDENTIAL_PARAMS)

    pairs = [f"{pair.partition('=')[0]}={REMOVED}" if secret(pair.partition("=")[0]) else pair
             for pair in query.split("&")] if mark else []
    return base + mark + "&".join(pairs)


def _source_attempts(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Each source's attempts (`http` events), in order. The fetch loop runs one source at a time
    and only sources send `http` events, so an attempt belongs to the source named by the last
    `fetch.source` checkpoint before it."""
    found: dict[str, list[dict[str, Any]]] = {}
    current: str | None = None
    for event in events:
        if event["event"] == "check" and event["name"] == "fetch.source":
            source = event["attrs"].get("source")
            current = source if isinstance(source, str) else None
        elif event["event"] == "http" and current is not None:
            found.setdefault(current, []).append(event)
    return found


def _sources_from(data: bytes, label: str) -> tuple[dict[str, Source], list[str]]:
    """The sources of a config given as bytes, by id in config order, and its keywords."""
    private = Path(tempfile.mkdtemp(prefix="news-export-config-"))
    try:
        path = private / "sources.yaml"
        path.write_bytes(data)
        try:
            cfg = load_config(path)
        except ConfigError as e:
            raise BundleError(f"{label} does not load: {e}") from None
    finally:
        shutil.rmtree(private, ignore_errors=True)  # made by this call
    return {s.id: s for s in cfg.sources}, list(cfg.keywords)


def _committed_config() -> bytes:
    """config/sources.yaml as committed in the code checkout (git's HEAD), not as it may have been
    edited since: the reviewed sources an export binds to. The checkout must be a git checkout of
    its own, not a folder inside another repository; one without .git exports nothing."""
    try:
        top = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=30, check=True).stdout.strip()
        if not top or Path(top).resolve() != ROOT.resolve():
            raise BundleError(f"the code in {writable(str(ROOT))} is not a git checkout of its own, so its committed "
                              "config/sources.yaml cannot be read")
        done = subprocess.run(["git", "-C", str(ROOT), "show", "HEAD:config/sources.yaml"], capture_output=True,
                              timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        raise BundleError("the committed config/sources.yaml cannot be read (git show HEAD:config/sources.yaml)") \
            from None
    return done.stdout


def _source_reports(bundle: Bundle) -> dict[str, str]:
    """Each source's status in the run's meta.json as recorded (`ok`, `not_modified`, `skipped` or
    `error`), by id; a list of reports of another shape is refused."""
    reports = _strict_json(bundle.meta).get("sources")
    _need(isinstance(reports, list) and all(isinstance(r, dict) and isinstance(r.get("id"), str)
                                            and isinstance(r.get("status"), str) for r in reports),
          "the recorded meta.json: its source reports are malformed")
    return {r["id"]: r["status"] for r in reports}


def _authenticated(recorded: dict[str, Source], attempts: dict[str, list[dict[str, Any]]]) -> list[str]:
    """The sources other than Zulip's with a request that carried authentication. Every source
    shares one session, so a cookie an authenticated reply set could go with a later request of
    another source; the recording shows authentication on each first hop only."""
    return [sid for sid, events in attempts.items()
            if getattr(recorded.get(sid), "kind", None) not in NEVER_EXPORTED and any(e["request"]["auth"] for e in events)]


def _same_settings(recorded: Source, committed: Source | None, keywords: bool) -> bool:
    """Whether a source is as committed: every setting but `enabled` (which drives no request),
    and for a Hacker News source that searches by keyword, the keywords too (`keywords`)."""
    if committed is None or dataclasses.replace(recorded, enabled=committed.enabled) != committed:
        return False
    return keywords or recorded.kind != "hackernews" or recorded.param("match") == "any"


def _first_reply(bundle: Bundle, source_id: str, recorded: Source | None, bound: bool, status: Any,
                 attempts: list[dict[str, Any]]) -> tuple[int, bytes] | str:
    """The position (from 1) and body of a source's first attempt answered 200 with a body, or why
    the source cannot be exported: its name is the manifest's; it is not in the recording's
    config; its kind is Zulip or off the allowlist; it is not as committed (`bound`,
    `_same_settings`); the run did not report it `ok` (its parser may have refused the reply); or
    that reply came after a redirect (its final address is not the one asked), since a hop's
    authentication and a new address (such as a signed one) are not recorded. For a `github_repos`
    source, only a reply of GitHub's repository search counts, never a README lookup. A cookie is
    allowed: a run starts with an empty jar, so any cookie it sent was set by a server earlier in
    the same run, never by the person recording (D57). The first reply, not the last: a source
    that asks more than once asks its main request first (arXiv's first page, Hacker News's first
    keyword, GitHub's first repository search) and then others (arXiv's second page, the other
    keywords, README lookups), which a parser for the source may not read. A fixture that joins
    several replies, such as `lab-lean-repos.json` (both repository searches), still needs the
    others joined by hand."""
    if f"{source_id}.json" == EXPORT_MANIFEST:
        return "has the name of the export's manifest"
    if recorded is None:
        return "is not in the recording's config"
    kind = recorded.kind
    if kind in NEVER_EXPORTED:
        return "is a Zulip source, and Zulip fixtures stay synthetic"
    if kind not in EXPORT_KINDS:
        return f"is of kind {writable(kind)}, which is not on the export allowlist"
    if not bound:
        return "is not in the committed config/sources.yaml with the same settings (and keywords, for a search)"
    if status != "ok":
        return f"was not read in the run (its report says {writable(str(status))})"
    for n, event in enumerate(attempts, 1):
        reply = event["outcome"].get("reply")
        if reply is None or reply["status"] != 200 or reply["body"] is None:
            continue
        if kind == "github_repos" and event["request"]["url"].partition("?")[0] != GITHUB_SEARCH_URL:
            continue
        data = bundle.bodies.get(reply["body"])
        if not data:
            continue
        if reply["url"] != event["request"]["url"]:
            return "came after a redirect: its first reply of 200 is from another address than the one asked"
        return n, data
    return "has no reply of 200 with a body in the recording" + (
        " from GitHub's repository search" if kind == "github_repos" else "")


def export_fixtures(folder: Path, out: Path, sources: list[str] | None = None,
                    log: Callable[[str], None] = print) -> list[dict[str, Any]]:
    """Write test fixtures from the complete bundle in `folder` (checked whole by `load_bundle`; an
    unfinished one is refused) into `out`, a new folder outside the code checkout (so never inside
    tests/fixtures: a developer inspects the files locally and copies in the ones to keep, before
    pushing), outside the bundle, and not inside a data folder (one holding seen.json or
    meta.json). Refused at once while another run, recording or replay is in progress in this
    process (`util.exclusive_run`), whose environment could hide a credential from the search. The
    whole bundle is refused when a request of a source other than Zulip's carried authentication
    (`_authenticated`). For each source named in `sources`, or each source with an attempt when
    None, that `_first_reply` accepts: the body of its first attempt answered 200 with a body, as
    `<source-id>.xml` or `.json` (the name tests/fixtures uses), and an entry in manifest.json: the
    source, its kind, the file, the attempt's address (`_scrubbed_url`), which of its attempts it
    was, the status, the content type, the size and the sha256. Request headers, other reply
    headers, cookies and credentials are never written; a body is copied as it came, so a cookie
    value shorter than COOKIE_SECRET_MIN that a server echoed in it is not found by the search. A
    source named in `sources` that cannot be exported is refused, before anything is written; with
    `sources` None, it is left out and logged. The folder's name is reserved at once (an empty
    folder); the files are written into a private staging folder beside it, searched for every
    credential in the environment as it was when the export began (`find_secrets`), and renamed
    into place in one step, so the folder is ready when this returns (the command's exit 0); a
    find keeps nothing. A process killed meanwhile can leave the empty folder and a `.staging`
    folder beside it. Every refusal, a folder that cannot be made or written included, is a
    BundleError. Returns the manifest's entries."""
    with util.exclusive_run("export", BundleError):
        needles = _needles(frozenset())  # the credentials as they are now, under the lock
        folder, out = Path(folder), Path(out)
        target = _check_paths(out, folder)
        data_root = next((p for p in target.parents if (p / "seen.json").exists() or (p / "meta.json").exists()),
                         None)
        if data_root is not None:
            raise BundleError(f"refused: {out} is inside a data folder ({data_root} holds seen.json or meta.json)")
        bundle = load_bundle(folder)
        recorded, recorded_keywords = _sources_from(bundle.inputs["config/sources.yaml"], "the recorded config")
        committed, committed_keywords = _sources_from(_committed_config(), "the committed config/sources.yaml")
        reports = _source_reports(bundle)
        attempts = _source_attempts(bundle.events)
        authenticated = _authenticated(recorded, attempts)
        if authenticated:
            raise BundleError("refused: requests of " + ", ".join(writable(s) for s in authenticated) + " carried "
                              "authentication, and all sources share one session, so nothing in this recording is "
                              "exported; record without credentials (such as GITHUB_TOKEN) to export")
        wanted = list(dict.fromkeys(sources)) if sources else [sid for sid in recorded if sid in attempts]
        picked: list[tuple[str, str, int, bytes]] = []
        for source_id in wanted:
            source = recorded.get(source_id)
            bound = source is not None and _same_settings(source, committed.get(source_id),
                                                          recorded_keywords == committed_keywords)
            found = _first_reply(bundle, source_id, source, bound, reports.get(source_id),
                                 attempts.get(source_id, []))
            if isinstance(found, str):
                if sources:
                    raise BundleError(f"refused: {writable(source_id)} {found}")
                log(f"[export] left out: {source_id} {found}")
                continue
            picked.append((source_id, recorded[source_id].kind, *found))
        if not picked:
            raise BundleError("no source in the recording can be exported")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise BundleError(f"refused: {out} cannot be made ({_failure_text(e)})") from None
        try:
            os.mkdir(target, 0o700)
        except FileExistsError:
            raise BundleError(f"{out} already exists; an export needs a new folder") from None
        except OSError as e:
            raise BundleError(f"refused: {out} cannot be made ({_failure_text(e)})") from None
        stage: Path | None = None
        published = False
        try:
            stage = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=".staging", dir=target.parent))
            entries = []
            for source_id, kind, n, data in picked:
                event = attempts[source_id][n - 1]
                reply = event["outcome"]["reply"]
                name = f"{source_id}.{EXPORT_KINDS[kind]}"
                (stage / name).write_bytes(data)
                entries.append({"source": source_id, "kind": kind, "file": name,
                                "url": _scrubbed_url(event["request"]["url"]),
                                "attempt": n, "attempts": len(attempts[source_id]), "status": reply["status"],
                                "content_type": reply["headers"].get("content-type"), "size": len(data),
                                "sha256": _sha256(data)})
                log(f"[export] {name}: {len(data)} bytes (sha256 {_sha256(data)[:12]}), attempt {n} of "
                    f"{len(attempts[source_id])}")
            manifest = {"format": FORMAT, "recorded": bundle.info["start"],
                        "code_revision": bundle.info.get("code_revision"), "files": entries}
            (stage / EXPORT_MANIFEST).write_text(json.dumps(manifest, indent=1, ensure_ascii=True) + "\n",
                                                 encoding="utf-8")
            found_secrets = _search(_files_under(stage), needles)
            if found_secrets:
                raise BundleError("the export held a credential and was not kept: " + "; ".join(found_secrets))
            os.replace(stage, target)  # publish, in one step: the reserved, empty folder is replaced
            published = True
            return entries
        except OSError as e:
            raise BundleError(f"the export could not be written ({_failure_text(e)})") from None
        finally:
            if not published:
                if stage is not None:
                    shutil.rmtree(stage, ignore_errors=True)  # made by this call
                try:
                    os.rmdir(target)  # reserved by this call; left alone if anything was put in it
                except OSError:
                    pass


def main(argv: list[str] | None = None) -> int:
    """`python -m news.record export BUNDLE --out DIR [--source ID ...]`: 0 when written, 2 when
    refused."""
    ap = argparse.ArgumentParser(prog="python -m news.record",
                                 description="Make test fixtures from a recording (D57). Recording and replay "
                                             "themselves are `python -m news.run --record` and `--replay`.")
    commands = ap.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help="write the first reply of each public source in a recording as a "
                                                "fixture, into a new folder outside the code checkout")
    export.add_argument("bundle", metavar="BUNDLE", help="a complete recording, made on your own machine")
    export.add_argument("--out", metavar="DIR", required=True,
                        help="a new folder outside the code checkout; review its files before copying any "
                             "into tests/fixtures")
    export.add_argument("--source", metavar="ID", action="append", default=None,
                        help="export only this source (repeat for more); refused if it cannot be exported")
    args = ap.parse_args(argv)
    try:
        entries = export_fixtures(Path(args.bundle), Path(args.out), args.source)
    except BundleError as e:
        print(f"[export] {writable(str(e))}", file=sys.stderr)
        return 2
    print(f"[export] {len(entries)} fixtures and {EXPORT_MANIFEST} written to {writable(str(args.out))}; review "
          "them before copying any into tests/fixtures")
    return 0


if __name__ == "__main__":
    # The command runs from news.record itself, not from this __main__ copy of the module, so the
    # errors it raises are the classes everyone else catches.
    from news.record import main as _main

    raise SystemExit(_main())

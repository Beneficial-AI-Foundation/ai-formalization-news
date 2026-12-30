"""The credentials of a run, looked at once before anything is fetched (D74).

A key that no request can carry, such as one pasted with a line break in it, used to fail in a way of its own at each
service, and a replay could not repeat all of them. An address for Claude without encryption sent the key readable by
anyone on the way. Both now count as missing: the run says so in its log, never showing a value, and goes on without
them, so the site is still updated.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Callable, Iterator
from urllib.parse import urlsplit

import httpx2

from news.config import ConfigError, check_link

# The environment variables a run reads that hold a credential.
CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENROUTER_API_KEY", "ZULIP_EMAIL", "ZULIP_API_KEY",
               "GITHUB_TOKEN")
THIS_MACHINE = ("localhost", "127.0.0.1", "::1")


def key_fault(value: str) -> str | None:
    """Why no request can carry `value`, without white space at its ends, as a key; None when one can. Every key of
    our services is made of visible ASCII characters."""
    if not value:
        return "it is blank"
    if any(c.isspace() for c in value):
        return "it holds white space or a line break"
    if not all("!" <= c <= "~" for c in value):
        return "it holds a character that no key has"
    return None


def address_fault(address: str) -> str | None:
    """Why Claude is not asked at `address`, without white space at its ends; None when it may be. It has to be an
    https address, or an http one of this machine, with a host as the config's links need one (`check_link`) and as
    the HTTP client takes it, and has nothing in it where a key could hide."""
    try:
        parts = urlsplit(address)
        host, _ = parts.hostname, parts.port  # a port that is no number raises
    except ValueError:
        return "it cannot be read"
    if key_fault(address) is not None or not host:
        return "it cannot be read"
    if "@" in parts.netloc or "?" in address or "#" in address:
        return "it holds a user name, a password, a query or a fragment"
    if parts.scheme != "https" and not (parts.scheme == "http" and host in THIS_MACHINE):
        return "it is no https address"
    try:
        check_link(address)
        httpx2.Request("POST", address)  # its own rules for a host; a client made with such an address raises
    except (ConfigError, httpx2.InvalidURL, ValueError):
        return "it cannot be read"
    return None


_given: dict[str, str] = {}  # each credential that `usable_keys` changed or took out, as the run was given it


def given(name: str) -> str | None:
    """The credential `name` as the run was given it, also while it is set aside: what the log and the files are
    searched for before anything is shown or published (news/record.py). For nothing else."""
    return _given.get(name, os.environ.get(name))


def _checked(log: Callable[[str], None]) -> dict[str, str | None]:
    """The variables that the run does not use as they are, each with what it uses in its place (None: nothing)."""
    use: dict[str, str | None] = {}
    for name in CREDENTIALS:
        value = os.environ.get(name)
        if not value:  # an empty one stays: GitHub Actions passes a missing secret so
            continue
        fault = key_fault(value.strip())
        if fault is not None:
            use[name] = None
            log(f"[keys] {name} is not used: {fault}")
        elif value != value.strip():
            use[name] = value.strip()
    value = os.environ.get("ANTHROPIC_BASE_URL")
    if value is not None:
        address = value.strip()
        fault = address_fault(address) if address else None
        if fault is not None:  # the key was meant for that address, and goes to no other
            use |= dict.fromkeys(("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"))
            log(f"[keys] ANTHROPIC_BASE_URL is not used, nor Anthropic's key: {fault}")
        elif value != address or not address:  # the SDK would keep the white space, and ask nowhere at a blank one
            use["ANTHROPIC_BASE_URL"] = address or None
    return use


def _put(values: dict[str, str | None]) -> None:
    for name, value in values.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@contextmanager
def usable_keys(log: Callable[[str], None] = print) -> Iterator[None]:
    """Within it, the environment holds only credentials that a request can carry, and Anthropic's only with an
    address that may be used, so that everything that reads them finds the others missing. White space at the ends of
    a usable one is left out, and a blank address counts as none. Afterwards all is as it was. The environment is the
    process's: a run enters this under its lock (`util.exclusive_run`). Within another one it changes nothing."""
    global _given
    use = _checked(log)
    before = {name: os.environ.get(name) for name in use}
    outer = _given
    _given = {n: v for n, v in before.items() if v is not None and n in CREDENTIALS} | outer
    _put(use)
    try:
        yield
    finally:
        _put(before)
        _given = outer

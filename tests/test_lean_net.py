"""The Python side of the Lean backend's transport and clock (task 3b of #18, D69): the golden is what Python
gives on any machine, it holds the cases that tell each rule from its neighbours, and a secret's text can be
had in few places."""

from __future__ import annotations

import math
import os
import re
import threading

import pytest

from news import util
from news.config import ROOT
from news.net import without_userinfo

from .conftest import FIXTURES
from .test_lean import strict_modules
from .test_lean_text import LEAN, _script, needs_312
from .test_record_replay import CHECKPOINTS

GOLDENS = _script("net_goldens")
VALUES = _script("quoting_goldens").values
ROWS = [line.split("\t") for line in (FIXTURES / "lean" / "net.txt").read_text(encoding="ascii").splitlines()]
BEFORE_1 = math.nextafter(1, 0)
MODULES = [f"lean/News/Net/{name}.lean" for name in ("Secret", "Time", "Transport", "Real")]


def rows(kind: str) -> list[tuple[list, list]]:
    """The arguments and the answer of each row of a kind: doubles as numbers, other values as Python has them."""
    def read(text: str) -> list:
        if kind in ("left", "allows", "limit"):
            return [GOLDENS.double(w) if re.fullmatch("[0-9a-f]{16}", w) else w for w in text.split(" ")]
        return VALUES(text)
    return [(read(given), read(answer)) for name, given, answer in ROWS if name == kind]


@needs_312
def test_the_golden_is_the_same_on_any_machine(tmp_path, monkeypatch):
    """Nothing of the environment or of a home folder is in it, and all that the script replaces while it
    asks is put back."""
    (tmp_path / ".netrc").write_text("machine example.org login someone password planted-in-netrc\n")
    planted = {"HOME": str(tmp_path), "NETRC": str(tmp_path / ".netrc"), "HTTPS_PROXY": "http://127.0.0.1:9",
               "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "CLAUDE_MODEL": "another",
               **dict.fromkeys(GOLDENS.record.CREDENTIALS, "planted-key")}
    for name, value in planted.items():
        monkeypatch.setenv(name, value)
    def functions():
        return util.clock, util.sleep, util.jitter, util.checkpoint, util.Deadline.allows
    # Of the environment only names are compared and shown: it may hold a developer's own keys.
    before, held = functions(), {name: hash(value) for name, value in os.environ.items()}
    same = GOLDENS.contents()["net.txt"] == (FIXTURES / "lean" / "net.txt").read_bytes()
    after = {name: hash(value) for name, value in os.environ.items()}
    changed = sorted(name for name in held.keys() | after.keys() if held.get(name) != after.get(name))
    assert changed == [] and functions() == before
    assert same, "net.txt is not what the script writes here"


@needs_312
def test_the_script_refuses_to_start_beside_a_run():
    """A run in another thread would meet the script's clock and its environment, and the script the run's."""
    entered, leave = threading.Event(), threading.Event()

    def run():
        with util.exclusive_run("a run"):
            entered.set()
            leave.wait(10)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(10)
        with pytest.raises(RuntimeError, match="net_goldens: another run, recording or replay is already in progress"):
            GOLDENS.contents()
    finally:
        leave.set()
        thread.join()
    with util.exclusive_run("a run", AssertionError):  # and it leaves the lock free
        pass


# ---------- each rule and its neighbours ----------

def _limit(starts=lambda left: left >= 1, cut=lambda left, timeout: left < timeout, kind=lambda client, cut: cut, again=False):
    """An attempt's limit with one of its rules changed."""
    def answer(client: str, ends: float, timeout: float, t: float, step: float) -> list:
        left = ends - t
        if not starts(left):
            return ["late"]
        if again:
            left = ends - (t + step)
        is_cut = cut(left, timeout)
        limit = [left if is_cut else timeout, "out_of_time" if kind(client, is_cut) else "timeout"]
        return [t, *limit] if client == "sources" else limit
    return answer


def _states(blank=lambda text: not text.strip()):
    return lambda values: ["absent" if v is None else "empty" if v == "" else "blank" if blank(v) else "set" for v in values]


def _keys(states=_states(), github=("blank", "set"), zulip=("blank", "set"), claude=("set",), both=all, token=False):
    def answer(values: list) -> list:
        s = states(values)
        anthropic = s[0] in claude or token and s[1] in claude
        return [s, ["bearer" if s[5] in github else None, "basic" if both(x in zulip for x in s[3:5]) else None,
                    "bearer" if anthropic else None, "bearer" if s[2] in claude else None]]
    return answer


def _headers(lower=str.lower, joint=", ", last=False, cookie=lambda values: "<removed>", first=True):
    def answer(raw: list) -> list:
        held: dict[str, list[str]] = {}
        for name, value in raw:
            if not first and lower(name) in held:
                held[lower(name)] = held.pop(lower(name))
            held.setdefault(lower(name), []).append(value)
        return [[[name, cookie(values) if name == "set-cookie" else values[-1] if last else joint.join(values)] for name, values in held.items()]]
    return answer


def _ascii_lower(text: str) -> str:
    return "".join(c.lower() if c.isascii() else c for c in text)


def _kept(sources=GOLDENS.record.SOURCE_HEADERS, claude=GOLDENS.record.CLAUDE_HEADERS):
    return lambda client, given: [{name: given[name] for name in sorted(given) if name in {"sources": sources, "claude": claude}[client]}]


def _check(url=without_userinfo, pause=False, wait=True, **fixed):
    def answer(name: str, about: dict) -> list:
        attrs = {k: url(v) if k == "url" else fixed.get(k, v) for k, v in about.items() if pause or k != "pause"}
        return [attrs, about.get("wait", about.get("pause", 0.0)) if wait else 0.0]
    return answer


# Python's own rules as this file writes them, each of which gives every answer of the golden.
RULES = {
    "left": lambda ends, t: [max(0.0, ends - t)],
    "allows": lambda ends, t, wait: [str(ends - t - wait >= 1).lower()],
    "limit": _limit(), "keys": _keys(), "headers": _headers(), "kept": _kept(), "check": _check(),
}
# What would be given if a rule were another one, under the number of the rule in D69: some row must differ.
NEIGHBOURS = {
    "1: a second reading sets the limit": ("limit", _limit(again=True)),
    "3: the wait added to the time": ("allows", lambda ends, t, wait: [str(ends - (t + wait) >= 1).lower()]),
    "3: the wait added to the second": ("allows", lambda ends, t, wait: [str(ends - t >= 1 + wait).lower()]),
    "3: the wait taken off the end": ("allows", lambda ends, t, wait: [str(ends - wait - t >= 1).lower()]),
    "3: no wait": ("allows", lambda ends, t, wait: [str(ends - t >= 1).lower()]),
    "3: more than a second": ("allows", lambda ends, t, wait: [str(ends - t - wait > 1).lower()]),
    "3: any time": ("allows", lambda ends, t, wait: [str(ends - t - wait > 0).lower()]),
    "3: the double before a second": ("allows", lambda ends, t, wait: [str(ends - t - wait >= BEFORE_1).lower()]),
    "4: not with exactly a second": ("limit", _limit(starts=lambda left: left > 1)),
    "4: the double before a second": ("limit", _limit(starts=lambda left: left >= BEFORE_1)),
    "4: with any time": ("limit", _limit(starts=lambda left: left > 0)),
    "4: the timeout itself is cut": ("limit", _limit(cut=lambda left, timeout: left <= timeout)),
    "4: never cut": ("limit", _limit(cut=lambda left, timeout: False)),
    "4: always cut": ("limit", _limit(cut=lambda left, timeout: True)),
    "4: a time left below 0": ("left", lambda ends, t: [ends - t]),
    "4: a time left of -0.0": ("left", lambda ends, t: [ends - t if ends - t >= 0 else 0.0]),
    "4: a time left of a second or nothing": ("left", lambda ends, t: [ends - t if ends - t >= 1 else 0.0]),
    "5: a time-out is always one": ("limit", _limit(kind=lambda client, cut: False)),
    "5: only a source's time is used up": ("limit", _limit(kind=lambda client, cut: cut and client == "sources")),
    "5: only Claude's time is used up": ("limit", _limit(kind=lambda client, cut: cut and client == "claude")),
    "6: with the user part": ("check", _check(url=lambda url: url)),
    "6: without what follows the path": ("check", _check(url=lambda url: re.split("[?#]", without_userinfo(url))[0])),
    "6: a surrogate replaced": ("check", _check(url=lambda url: without_userinfo(url).encode("utf-8", "replace").decode())),
    "6: arXiv's pause as an attribute": ("check", _check(pause=True)),
    "6: one source for all": ("check", _check(source="some-source")),
    "6: one phrase for all": ("check", _check(phrase="Lean 4")),
    "6: chunks of one size": ("check", _check(items=3)),
    "6: one step for both": ("check", _check(step="judge")),
    "6: no check has a wait": ("check", _check(wait=False)),
    "7: only ASCII letters in lower case": ("headers", _headers(lower=_ascii_lower)),
    "7: names as they came": ("headers", _headers(lower=str)),
    "7: joined without a space": ("headers", _headers(joint=",")),
    "7: the last value": ("headers", _headers(last=True)),
    "7: at the place of the last": ("headers", _headers(first=False)),
    "7: a mark for each cookie": ("headers", _headers(cookie=lambda values: ", ".join("<removed>" for _ in values))),
    "7: a cookie's value": ("headers", _headers(cookie=", ".join)),
    "7: no mark for an empty cookie": ("headers", _headers(cookie=lambda values: "<removed>" if any(values) else "")),
    "7: Claude's user-agent kept": ("kept", _kept(claude=(*GOLDENS.record.CLAUDE_HEADERS, "user-agent"))),
    "7: a source's user-agent not kept": ("kept", _kept(sources=[n for n in GOLDENS.record.SOURCE_HEADERS if n != "user-agent"])),
    "7: one list for both": ("kept", _kept(claude=GOLDENS.record.SOURCE_HEADERS)),
    "8: ASCII white space only": ("keys", _keys(states=_states(blank=lambda text: not text.strip(" \t\n\r\x0b\x0c")))),
    "8: spaces only": ("keys", _keys(states=_states(blank=lambda text: not text.strip(" ")))),
    "8: what looks blank": ("keys", _keys(states=_states(blank=lambda text: not text.strip().strip("\u200b\ufeff")))),
    "8: any white space": ("keys", _keys(states=_states(blank=lambda text: text != text.strip()))),
    "8: a blank token is none for GitHub": ("keys", _keys(github=("set",))),
    "8: an empty token counts for GitHub": ("keys", _keys(github=("empty", "blank", "set"))),
    "8: a blank key is none for Zulip": ("keys", _keys(zulip=("set",))),
    "8: half of Zulip's pair": ("keys", _keys(both=any)),
    "8: a blank key counts for Claude": ("keys", _keys(claude=("blank", "set"))),
    "8: Anthropic's token counts": ("keys", _keys(token=True)),
}


def _same(ours: list, golden: list) -> bool:
    """Equal, an object's keys in the same order and 0.0 not taken for -0.0. (`repr` of a double is exact.)"""
    return ours == golden and repr(ours) == repr(golden)


@pytest.mark.parametrize("kind", RULES)
def test_the_rules_as_written_here_are_the_goldens(kind):
    assert rows(kind) and all(_same(RULES[kind](*given), answer) for given, answer in rows(kind))


@pytest.mark.parametrize("rule", NEIGHBOURS)
def test_the_golden_tells_a_rule_from_its_neighbour(rule):
    kind, other = NEIGHBOURS[rule]
    assert any(not _same(other(*given), answer) for given, answer in rows(kind))


def test_the_golden_has_the_designs_own_case():
    """No, where the wait added to the time first would say yes."""
    assert ([480.0, 478.591375, 0.408625], ["false"]) in rows("allows") and 480.0 - (478.591375 + 0.408625) >= 1


def test_the_golden_has_the_doubles_beside_a_second_and_a_timeout():
    """The time left, as Python works it out, is each of them, not only near one: `t` is 0 there."""
    left = {(client, ends - t, timeout) for (client, ends, timeout, t, _), _ in rows("limit")}
    for x in (BEFORE_1, 1.0, math.nextafter(1, 2), math.nextafter(20, 0), 20.0, math.nextafter(20, 21)):
        assert {("sources", x, 20.0), ("claude", x, 20.0)} <= left, x
    assert {BEFORE_1, 1.0, math.nextafter(1, 2)} <= {ends - t - wait for (ends, t, wait), _ in rows("allows")}


def test_the_golden_has_every_checkpoint():
    """Those a recorded run makes (`test_record_replay.py`), with the same attributes."""
    found: dict[str, set[tuple[str, ...]]] = {}
    for (name, _), (attrs, _) in rows("check"):
        found.setdefault(name, set()).add(tuple(sorted(attrs)))
    assert found == {name: {tuple(attrs)} for name, attrs in CHECKPOINTS.items()}
    assert {attrs["step"] for _, (attrs, _) in rows("check") if "step" in attrs} == {"judge", "match"}


# ---------- the modules ----------

def test_the_modules_are_strict():
    assert set(MODULES) <= set(strict_modules())


# The files that may ask for a secret's text: 3d (the header it makes) and 5j (the search) add theirs.
MAY_REVEAL = {"lean/News/Net/Secret.lean", "lean/NewsTest/Net.lean"}
OPENS = re.compile(r"\breveal\b|\bSecret\.(?:rec|recOn|casesOn)\b")


def test_a_secrets_text_is_read_in_few_places():
    """Slips, not intent: `cases` on a secret opens it too, and passes this."""
    files = [p for p in LEAN.rglob("*.lean") if ".lake" not in p.parts]
    assert {str(p.relative_to(ROOT)) for p in files if OPENS.search(p.read_text(encoding="utf-8"))} == MAY_REVEAL
    for text in ("s.reveal", "Secret.reveal s", "(·.reveal)", "open Secret in reveal s", "Secret.casesOn s", "@Secret.rec",
                 "News.Net.Secret.recOn s"):
        assert OPENS.search(text), text
    assert not OPENS.search("it reveals nothing; a Secret.ofText recording")

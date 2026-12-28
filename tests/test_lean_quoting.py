"""The Python side of the Lean backend's quoting and fixed words (phase 1j of #18, D65): the golden is
what Python gives, it holds the cases that tell each rule from its neighbours, and the modules are
scanned as strict ones."""

from __future__ import annotations

import json
import math
import re
import sys

import pytest

from news import util
from news.net import shown_url, without_userinfo
from news.util import clip, plain, quoted, unwritable_text, writable

from .conftest import FIXTURES
from .test_lean import strict_modules
from .test_lean_text import _script

GOLDENS = _script("quoting_goldens")
ROWS = [line.split("\t") for line in (FIXTURES / "lean" / "quoting.txt").read_text(encoding="ascii").splitlines()]


def test_the_golden_is_what_python_writes(capsys):
    assert GOLDENS.main(["--check"]) == 0, capsys.readouterr().err


@pytest.mark.parametrize("limit", [0, 640, 4301])
def test_the_script_needs_pythons_own_limit_on_digits(limit, tmp_path, monkeypatch, capsys):
    """Under another one it would write other answers, or stop halfway."""
    monkeypatch.setattr(GOLDENS, "OUT", tmp_path)
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(limit)
    try:
        for argv in ([], ["--check"]):
            assert GOLDENS.main(argv) == 2 and "its own limit on the digits of whole numbers" in capsys.readouterr().err
    finally:
        sys.set_int_max_str_digits(before)
    assert list(tmp_path.iterdir()) == []


def test_the_form_of_a_value_keeps_what_json_would_lose():
    pair, joined = "\ud83d\ude00", "\U0001f600"
    assert json.loads(json.dumps(pair)) == joined
    for text, form in [(pair, '"<d83d><de00>"'), (joined, '"<1f600>"'), ("", '""'), ('<"\n \\', '"<3c><22><a> \\"')]:
        assert GOLDENS.form(text) == form and GOLDENS.values(form) == [text]
    zero, infinite, whole = GOLDENS.values("-0 1e400 1" + "0" * 4300)
    assert (type(zero), infinite, whole) == (int, math.inf, 10 ** 4300)
    assert GOLDENS.values('{"a":[null,true],"<d800>":{}} [] "a b"') == [{"a": [None, True], "\ud800": {}}, [], "a b"]


def _joined(text: str) -> str:
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass")


def _halves(text: str) -> str:
    """Each character past U+FFFF as the two surrogates of its pair."""
    data = text.encode("utf-16-be", "surrogatepass")
    return "".join(chr(data[i] << 8 | data[i + 1]) for i in range(0, len(data), 2))


def _fit(text: str, limit: int, escape, skip: bool = False) -> str:
    out = ""
    for e in map(escape, text):
        if len(out) + len(e) <= limit:
            out += e
        elif not skip:
            break
    return out


def _json(c: str) -> str:
    return json.dumps(c)[1:-1]


def _compact(value, **settings) -> str:
    try:
        return json.dumps(value, **{"separators": (",", ":"), "sort_keys": True, "allow_nan": False, **settings})
    except ValueError:
        return "?"


def _sorted_by(value, key):
    if isinstance(value, dict):
        return {k: _sorted_by(value[k], key) for k in sorted(value, key=key)}
    return [_sorted_by(v, key) for v in value] if isinstance(value, list) else value


def _path_with_whole_keys(*args) -> str | None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(util, "NAME_LIMIT", None)
        return unwritable_text(*args)


# What a function would give if one of its rules were another one: some row of the golden must differ.
NEIGHBOURS = {
    "quoted: the quotes not counted": ("quoted", lambda t, n=None: f'"{_fit(t, n, _json)}"' if isinstance(t, str) and n else quoted(t, n)),
    "quoted: a later character that fits": ("quoted", lambda t, n=None: f'"{_fit(t, n - 2, _json, True)}"' if isinstance(t, str) and n else quoted(t, n)),
    "quoted: a pair joined": ("quoted", lambda t, n=None: quoted(_joined(t) if isinstance(t, str) else t, n)),
    "quoted: half of a character's pair": ("quoted", lambda t, n=None: quoted(_halves(t) if isinstance(t, str) else t, n)),
    "quoted: nothing below 2": ("quoted", lambda t, n=None: "" if isinstance(t, str) and n in (0, 1) else quoted(t, n)),
    "quoted: a limit for any value": ("quoted", lambda t, n=None: quoted(t, n) if n is None or isinstance(t, str) else quoted(t)[:n]),
    "quoted: compact": ("quoted", lambda t, n=None: quoted(t, n) if isinstance(t, str) else json.dumps(t, separators=(",", ":"))),
    "quoted: sorted": ("quoted", lambda t, n=None: quoted(t, n) if isinstance(t, str) else json.dumps(t, sort_keys=True)),
    "quoted: U+007F as it is": ("quoted", lambda t, n=None: quoted(t, n).replace("\\u007f", "\x7f")),
    "quoted: upper-case hex": ("quoted", lambda t, n=None: re.sub(r"\\u....", lambda m: "\\u" + m[0][2:].upper(), quoted(t, n))),
    "plain: a line break as \\n": ("plain", lambda t, n=None: plain(t, n).replace("\\u000a", "\\n")),
    "plain: quotes escaped": ("plain", lambda t, n=None: plain(t, n).replace('"', '\\"')),
    "plain: U+007F as it is": ("plain", lambda t, n=None: plain(t, n).replace("\\u007f", "\x7f")),
    "plain: U+009F as it is": ("plain", lambda t, n=None: plain(t, n).replace("\\u009f", "\x9f")),
    "plain: U+00A0 escaped": ("plain", lambda t, n=None: plain(t, n).replace("\xa0", "\\u00a0")),
    "plain: U+2028 as it is": ("plain", lambda t, n=None: plain(t, n).replace("\\u2028", "\u2028")),
    "plain: U+2029 as it is": ("plain", lambda t, n=None: plain(t, n).replace("\\u2029", "\u2029")),
    "plain: a pair joined": ("plain", lambda t, n=None: plain(_joined(t), n)),
    "clip: through an escape": ("clip", lambda t, n: t[:n]),
    "clip: short of the limit": ("clip", lambda t, n: clip(t, n - 1) if len(t) > n > 0 else t[:n]),
    "clip: a text that fits cut too": ("clip", lambda t, n: clip(t + "aaaaaa", n)[:len(t)]),
    "clip: more than one for a character outside ASCII": ("clip", lambda t, n: clip(t, max(0, n - sum(c > "\x7f" for c in t[:n])))),
    "clip: every escape of two": ("clip", lambda t, n: clip(t.replace("\\u", "\\x"), n).replace("\\x", "\\u")),
    "clip: `\\\\u` read as an escape of six": ("clip", lambda t, n: t if len(t) <= n else re.sub(r"\\(u.{0,4}|)$", "", t[:n], flags=re.S)),
    "writable: surrogates first": ("writable", lambda t: t.encode("utf-8", "backslashreplace").decode().replace("\\", "\\\\")),
    "writable: a backslash as it is": ("writable", lambda t: t.encode("utf-8", "backslashreplace").decode()),
    "path_segment: always quoted": ("path_segment", lambda k: quoted(k)),
    "path_segment: never quoted": ("path_segment", lambda k: quoted(k).strip('"')),
    "path_segment: an empty key as nothing": ("path_segment", lambda k: "" if k == "" else util.path_segment(k)),
    "path_segment: a slash as it is": ("path_segment", lambda k: _json(k) if "/" in str(k) else util.path_segment(k)),
    "unwritable_text: a value before its key": ("unwritable_text", lambda v, w="": (
        isinstance(v, dict) and not w and next(filter(None, (unwritable_text(x, util.path_segment(k)) for k, x in v.items())), None)
        or unwritable_text(v, w))),
    "unwritable_text: a key not cut": ("unwritable_text", _path_with_whole_keys),
    "unwritable_text: nothing for a text at the top": ("unwritable_text", lambda v, w="": w if isinstance(v, str) and unwritable_text(v)
                                                       else unwritable_text(v, w)),
    "json_text: keys in UTF-16 order": ("json_text", lambda v: _compact(
        _sorted_by(v, lambda k: k.encode("utf-16-be", "surrogatepass")), sort_keys=False)),
    "json_text: keys as they came": ("json_text", lambda v: _compact(v, sort_keys=False)),
    "json_text: only the outer keys sorted": ("json_text", lambda v: _compact(
        {k: v[k] for k in sorted(v)} if isinstance(v, dict) else v, sort_keys=False)),
    "json_text: spaces": ("json_text", lambda v: _compact(v, separators=(", ", ": "))),
    "json_text: NaN and the infinities": ("json_text", lambda v: _compact(v, allow_nan=True)),
    "without_userinfo: the first @": ("without_userinfo", lambda u: re.sub(r"\A([A-Za-z][A-Za-z0-9+.-]*://)[^/?#@]*@", r"\1", u)),
    "without_userinfo: past a /, ? or #": ("without_userinfo", lambda u: re.sub(r"\A([A-Za-z][A-Za-z0-9+.-]*://)[\s\S]*@", r"\1", u)),
    "without_userinfo: a line break ends the host": ("without_userinfo", lambda u: re.sub(r"\A([A-Za-z][A-Za-z0-9+.-]*://)[^/?#\n]*@", r"\1", u)),
    "without_userinfo: anywhere": ("without_userinfo", lambda u: re.sub(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/?#]*@", r"\1", u)),
    "without_userinfo: a scheme that begins with a digit": ("without_userinfo", lambda u: re.sub(r"\A([A-Za-z0-9+.-]+://)[^/?#]*@", r"\1", u)),
    "without_userinfo: a scheme of letters": ("without_userinfo", lambda u: re.sub(r"\A([A-Za-z]+://)[^/?#]*@", r"\1", u)),
    "without_userinfo: letters of any script": ("without_userinfo", lambda u: re.sub(r"\A([^\W\d_][\w+.-]*://)[^/?#]*@", r"\1", u)),
    "without_userinfo: no scheme": ("without_userinfo", lambda u: re.sub(r"\A((?:[A-Za-z][A-Za-z0-9+.-]*)?://)[^/?#]*@", r"\1", u)),
    "shown_url: as it came": ("shown_url", lambda u, n=300: clip(without_userinfo(u), n)),
    "shown_url: ASCII white space only": ("shown_url", lambda u, n=300: clip(without_userinfo(u.strip(" \t\n\r\x0b\x0c")), n)),
    "shown_url: cut before the user goes": ("shown_url", lambda u, n=300: without_userinfo(clip(u.strip(), n))),
    "shown_url: the user before white space": ("shown_url", lambda u, n=300: clip(without_userinfo(u).strip(), n)),
    "shown_url: a plain cut": ("shown_url", lambda u, n=300: without_userinfo(u.strip())[:n]),
    "plain: only some controls after U+007F": ("plain", lambda t, n=None: plain(t, n).replace("\\u0085", "\x85")),
}
# A scheme whose first character or whose others have one more or one less at an end of a range.
for what, first, others in [("no A", "B-Za-z", "B-Za-z0-9+.-"), ("no Z", "A-Ya-z", "A-Ya-z0-9+.-"), ("no a", "A-Zb-z", "A-Zb-z0-9+.-"),
                            ("no z", "A-Za-y", "A-Za-y0-9+.-"), ("no 0", "A-Za-z", "A-Za-z1-9+.-"), ("no 9", "A-Za-z", "A-Za-z0-8+.-"),
                            *((f"{c} too", "A-Za-z" + re.escape(c), f"A-Za-z0-9+.{re.escape(c)}-") for c in "@[`{"),
                            *((f"{c} inside too", "A-Za-z", f"A-Za-z0-9+.{re.escape(c)}-") for c in "/;,"),
                            *((f"{c} first", "A-Za-z" + re.escape(c), "A-Za-z0-9+.-") for c in "09+.-")]:
    NEIGHBOURS[f"without_userinfo: a scheme with {what}"] = (
        "without_userinfo", lambda u, scheme=re.compile(rf"\A([{first}][{others}]*://)[^/?#]*@"): scheme.sub(r"\1", u))


@pytest.mark.parametrize("rule", NEIGHBOURS)
def test_the_golden_tells_a_rule_from_its_neighbour(rule):
    name, other = NEIGHBOURS[rule]
    assert any(GOLDENS.form(other(*GOLDENS.values(given))) != answer for fn, given, answer in ROWS if fn == name)


def test_the_golden_holds_each_kind_of_number():
    """What Python makes of a number's spelling, which only the golden's own form of a number can ask."""
    answers = {given: answer.strip('"') for name, given, answer in ROWS if name == "json_text"}
    whole = "1" + "0" * 309
    assert {spelling: answers[spelling] for spelling in ("-0", "-0e0", "1.00", "1e2", "1e16", "0.00001", whole, whole + ".0", "NaN", "1e400")} == {
        "-0": "0", "-0e0": "-0.0", "1.00": "1.0", "1e2": "100.0", "1e16": "1e+16", "0.00001": "1e-05", whole: whole, whole + ".0": "?",
        "NaN": "?", "1e400": "?"}
    assert answers["9" * 4300] == "9" * 4300 and answers["1" + "0" * 4300] == answers["-" + "9" * 4301] == "?"
    assert answers["1" + "0" * 4300 + "e-4300"] == "1.0"  # the limit on digits is for whole numbers alone
    shown = {given: answer.strip('"') for name, given, answer in ROWS if name == "quoted"}
    assert [shown[n] for n in ("-0", "NaN", "1e400", "-1e400", "9" * 4300)] == ["0", "NaN", "Infinity", "-Infinity", "9" * 4300]


def test_the_golden_holds_every_limit():
    """For the texts of each function that have more than a few limits: from 0 to one past the length of
    the whole answer."""
    for name, function in (("quoted", quoted), ("plain", plain), ("clip", str)):
        limits: dict[str, set[int]] = {}
        for fn, given, _ in ROWS:
            if fn == name and re.search('" [0-9]+$', given):
                text, limit = given.rsplit(" ", 1)
                limits.setdefault(text, set()).add(int(limit))
        swept = {text: seen for text, seen in limits.items() if len(seen) > 8}
        assert len(swept) >= 5, name
        for text, seen in swept.items():
            assert seen >= set(range(len(function(*GOLDENS.values(text))) + 2)), (name, text)
    lengths = {len(GOLDENS.values(answer)[0]) for name, given, answer in ROWS if name == "shown_url" and given[-1] == '"'}
    assert {299, 300} <= lengths and max(lengths) == 300


def test_the_modules_are_strict():
    assert {f"lean/News/{name}.lean" for name in ("Json/Decoded", "Json/Escape", "Json/Float", "Json/Loose", "Text/Quote",
                                                  "Text/ShownUrl")} <= set(strict_modules())


def test_the_limits_are_pythons():
    """The four limits, as Lean's modules name them."""
    from news import fetch, net, store

    from news.config import ROOT
    text = "".join((ROOT / "lean" / "News" / "Text" / name).read_text(encoding="utf-8") for name in ("Quote.lean", "ShownUrl.lean"))
    lean = {name: int(n) for name, n in re.findall(r"^def (\w+Limit) : Nat := (\d+)$", text, re.M)}
    assert lean == {"linkLimit": util.LINK_LIMIT, "nameLimit": util.NAME_LIMIT, "pathLimit": store.PATH_LIMIT, "errorLimit": net.ERROR_LIMIT}
    assert fetch.PATH_LIMIT == store.PATH_LIMIT

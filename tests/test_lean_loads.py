"""The Python side of the Lean backend's JSON of replies (phase 1k of #18, D71): the golden the Lean tests read
holds the texts that tell each rule from its neighbour, with the answers D71 states; Python's limit on depth is
where Lean's number comes from; and the modules are scanned as strict ones."""

from __future__ import annotations

import itertools
import json
import re
import subprocess
import sys
from typing import Any

import pydantic_core
import pytest
from pydantic import RootModel

from news.config import ROOT
from news.store import Validator, row_problem
from news.util import COUNT_DIGITS

from .conftest import FIXTURES
from .test_lean import strict_modules
from .test_lean_text import _script

GOLDENS, VALUES = _script("loads_goldens"), _script("quoting_goldens").values
needs_312 = pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="the limit on depth is Python 3.12's")
LINES = [line.split("\t") for line in (FIXTURES / "lean" / "loads.txt").read_text(encoding="ascii").splitlines()]
ROWS = {(entry, rules, GOLDENS.unpacked(column)): answer for entry, rules, column, answer in LINES}
REFUSED, DEEP = "refused", "too_deep"
MOST, LONG, OPEN = "9" * 4300, "9" * 4301, "[" * 10100


def _bytes(text: str) -> bytes:
    """Bytes in hexadecimal, or else a text in UTF-8 that may hold halves."""
    return bytes.fromhex(text) if re.fullmatch("[0-9A-F]{2}( [0-9A-F]{2})+", text) else text.encode("utf-8", "surrogatepass")


def _utf(encoding: str, text: str) -> str:
    return text.encode(encoding, "surrogatepass").hex(" ").upper()


# The rules of D71, each with the entry and the rules it is read by, texts, and what Python makes of them: a value
# in the golden's form (`<d800>` is that code point), or one of the two refusals. Bytes are in capital hexadecimal.
RULES: dict[str, dict[str, dict[str, str]]] = {
    "1, the last value of a repeated key, in the first one's place": {"bytes/plain": {
        r'{"a":1,"b":2,"\u0061":3}': '{"a":3,"b":2}', '{"a":1,"a":2,"b":3,"a":4}': '{"a":4,"b":3}',
        '{"b":1,"a":{"x":1,"x":2},"b":[]}': '{"b":[],"a":{"x":2}}', '{"a":1,"A":2,"a ":3}': '{"a":1,"A":2,"a ":3}'}},
    "2, two escapes make a pair, and nothing else does": {"bytes/plain": {
        r'"\ud83d\ude00"': '"<1f600>"', "22 ED A0 BD ED B8 80 22": '"<d83d><de00>"', '"\ud83d\\ude00"': '"<d83d><de00>"',
        '"\\ud83d\ude00"': '"<d83d><de00>"', r'"\ud83d\ud83d\ude00"': '"<d83d><1f600>"', r'"\ude00\ud83d"': '"<de00><d83d>"',
        r'"\ud83d\\ude00"': '"<d83d>\\ude00"', r'["\ud83d","\ude00"]': '["<d83d>","<de00>"]'},
        "text/plain": {"22 ED A0 BD ED B8 80 22": '"<d83d><de00>"', r'"\ud83d\ude00"': '"<1f600>"'}},
    "3, UTF-16 joins its pairs, and UTF-32 never does": {"bytes/plain": {
        _utf("utf-32-le", '"\ud83d\ude00"'): '"<d83d><de00>"', _utf("utf-32-be", '"\ud83d\ude00"'): '"<d83d><de00>"',
        _utf("utf-16-le", '"\U0001f600"'): '"<1f600>"', _utf("utf-16-be", '"\ud83d"'): '"<d83d>"',
        _utf("utf-16-le", '"\ude00\ud83d"'): '"<de00><d83d>"',
        "22 00 00 00 FF FF 10 00 22 00 00 00": '"<10ffff>"', "22 00 00 00 00 00 11 00 22 00 00 00": REFUSED,
        "00 00 00 22 00 11 00 00 00 00 00 22": REFUSED}},
    "4, a mark first, UTF-32's before UTF-16's, then the zero bytes": {"bytes/plain": {
        "FF FE 00 00 31 00 00 00": "1", "00 00 FE FF 00 00 00 31": "1", "FF FE 31 00": "1", "FE FF 00 31": "1", "31 00": "1", "00 31": "1",
        "31 00 00 00": "1", "00 00 00 31": "1", "22 00 00 4E 22 00": '"<4e00>"', "00 22 4E 00 00 22": '"<4e00>"', "31 20": "1",
        "31 00 00": REFUSED, "00 31 00": REFUSED, "FF FE 00 00 31 00": REFUSED}},
    "5, a mark and an encoding are for bytes alone": {
        "bytes/plain": {"EF BB BF 31": "1", "31 00": "1", "00 31": "1", "22 ED A0 80 22": '"<d800>"', "EF BB BF EF BB BF 31": REFUSED,
                        r'"\ud800"': '"<d800>"'},
        "file/plain": {"EF BB BF 31": REFUSED, "31 00": REFUSED, "00 31": REFUSED, "22 ED A0 80 22": REFUSED, "EF BB BF EF BB BF 31": REFUSED,
                       r'"\ud800"': '"<d800>"', "\r\n[1,\r2]": "[1,2]"},
        "text/plain": {"\ufeff1": REFUSED, "31 00": REFUSED, "00 31": REFUSED, "22 ED A0 80 22": '"<d800>"', '"\ufeff"': '"<feff>"',
                       r'"\ud800"': '"<d800>"'}},
    "6, all bytes are decoded before a value is read": {
        where: {OPEN: DEEP, _utf("latin-1", OPEN + "\xff"): REFUSED} for where in ("bytes/plain", "file/plain")},
    "7, the first problem in reading order, too deep or not": {
        "bytes/plain": {f"[{LONG},{OPEN}": REFUSED, f"[{LONG}.0,{OPEN}": DEEP, f"{OPEN}?": DEEP, f"[?{OPEN}": REFUSED,
                        f"[{LONG}.,{OPEN}": REFUSED, f"[{LONG}e+,{OPEN}": REFUSED},
        "file/standard": {f'{{"a":1,"a":{OPEN}': DEEP, f'{{"a":{{"b":1,"b":1}},"c":{OPEN}': REFUSED, f"[NaN,{OPEN}": REFUSED},
        "bytes/bounded": {f"[{LONG},{OPEN}": DEEP, f"[{LONG}.,{OPEN}": REFUSED}},
    "8, a whole number has at most 4,300 digits, read or not": {"bytes/plain": {
        MOST: MOST, f"-{MOST}": f"-{MOST}", LONG: REFUSED, f"-{LONG}": REFUSED, f'{{"x":{LONG},"x":0}}': REFUSED, f"[[1,{LONG}]]": REFUSED,
        f"{LONG}.5": f"{LONG}.5", f"-{LONG}e1": f"-{LONG}e1"}},
    "9, a longer one than 18 digits is a text to Hacker News": {"bytes/bounded": {
        "9" * 18: "9" * 18, "9" * 19: '"' + "9" * 19 + '"', "-" + "1" * 18: "-" + "1" * 18, "-" + "1" * 19: '"-' + "1" * 19 + '"',
        LONG: f'"{LONG}"', "9" * 19 + "e0": "9" * 19 + "e0", "9" * 19 + ".0": "9" * 19 + ".0"}},
    "10, how a number is spelled": {"bytes/plain": {
        **{text: text for text in ("0", "-0", "1.5", "-0.0", "1E5", "1e+5", "1.0E-05", "1e400")},
        **dict.fromkeys(["01", "-01", "1.", ".5", "1e", "1e+", "1.e5", "-", "--1", "+1", "0x10", "1_0", "\uff11", "1\u0661"], REFUSED)}},
    "11, the words": {"bytes/plain": {
        "[NaN,Infinity,-Infinity]": "[NaN,Infinity,-Infinity]", "true": "true", "null": "null",
        **dict.fromkeys(["nan", "-NaN", "+Infinity", "Infinit", "inf", "True", "None", "nul", "truee", "NaNN"], REFUSED)}},
    "12, control characters and white space": {"bytes/plain": {
        **dict.fromkeys([f'"a{chr(point)}b"' for point in range(0x20)], REFUSED), '"a\x7fb"': '"a<7f>b"', '"a\x85b"': '"a<85>b"',
        '"a\u2028b"': '"a<2028>b"', **dict.fromkeys(["\t1", "\n1", "\r1", " 1"], "1"),
        **dict.fromkeys(["\x0b1", "\x0c1", "\xa01", "\u20281", "[1\ufeff]", "\x1f1", "1//"], REFUSED)}},
    "13, one value and no more": {"bytes/plain": dict.fromkeys(["", " ", "[1],", "{} {}", "1 2", "[1,]", '{"a":1,}', "[1]]"], REFUSED)},
    "15, the files of a recording": {where: {
        r'{"a":1,"\u0061":1}': REFUSED, '[{"b":{"a":1,"a":1}}]': REFUSED, "[NaN]": REFUSED,
        '{"a":{"b":1},"b":{"a":1}}': '{"a":{"b":1},"b":{"a":1}}',
        '{"a":-Infinity}': REFUSED, r'[1e400,"\ud800",-0]': '[1e400,"<d800>",-0]'} for where in ("bytes/standard", "text/standard", "file/standard")},
    "16, no half in any text or key": {
        **{where: {r'{"\ud800":1}': REFUSED, r'{"a":"\ud800","a":"b"}': REFUSED, r'{"a":{"\ud800":1},"a":1}': REFUSED,
                   r'"\ud83d\ude00"': '"<1f600>"', '["\ud7ff\ue000"]': '["<d7ff><e000>"]'} for where in ("bytes/no_halves", "text/pydantic")},
        "bytes/plain": {r'{"a":"\ud800","a":"b"}': '{"a":"b"}'}},
    "17, Pydantic's limits": {"text/pydantic": {
        f'{{"x":{LONG}.0,"x":0}}': REFUSED, f"{LONG}.5": REFUSED, f"-{LONG}e1": REFUSED, f"{MOST}.5": f"{MOST}.5", MOST: MOST,
        f"0.{LONG}": f"0.{LONG}",
        **{"[" * n + core + "]" * n: "[" * n + core + "]" * n for n, core in ((200, "1"), (200, "[]"), (200, "{}"), (199, "[1]"))},
        **{"[" * n + core + "]" * n: REFUSED for n, core in ((200, "[1]"), (200, '{"a":1}'), (201, "1"), (201, "[]"))},
        '{"a":' * 200 + "{}" + "}" * 200: '{"a":' * 200 + "{}" + "}" * 200, "\ufeff1": REFUSED,
        "[NaN,Infinity,-Infinity]": "[NaN,Infinity,-Infinity]"}},
}
RULES["16, no half in any text or key"]["bytes/no_halves"] |= {
    _utf("utf-32-le", '"\ud83d\ude00"'): REFUSED, _utf("utf-16-le", '"\U0001f600"'): '"<1f600>"', "22 ED A0 BD 22": REFUSED}


@pytest.mark.parametrize("rule", RULES)
def test_the_golden_tells_a_rule_from_its_neighbour(rule):
    for where, texts in RULES[rule].items():
        entry, rules = where.split("/")
        keys = {text: (entry, rules, _bytes(text)) for text in texts}
        assert [text[:80] for text, key in keys.items() if key not in ROWS] == [], where
        assert {text: ROWS[key] for text, key in keys.items()} == texts, where


@needs_312
def test_a_bracket_counts_even_when_it_is_empty():
    """Rule 14, on Python itself: no golden can stand at the limit, which moves with the caller (here all calls come
    from one place). Lean's side is `depth` in NewsTest/Loads.lean."""
    def read(text: str) -> bool:
        try:
            json.loads(text)
            return True
        except RecursionError:
            return False
    deepest, high = 1, 100000
    while deepest < high:
        middle = (deepest + high + 1) // 2
        if read("[" * middle + "1" + "]" * middle):
            deepest = middle
        else:
            high = middle - 1
    for start, end in (("[", "]"), ('{"a":', "}")):
        for core, most in (("1", deepest), ("[]", deepest - 1), ("{}", deepest - 1)):
            assert read(start * most + core + end * most), (start, core)
            assert not read(start * (most + 1) + core + end * (most + 1)), (start, core)


DEEPEST = """
import json
low, high = 1, 100000
while low < high:
    middle = (low + high + 1) // 2
    try:
        json.loads("[" * middle + "]" * middle)
        low = middle
    except RecursionError:
        high = middle - 1
print(low)
"""


@needs_312
def test_how_deep_python_reads():
    """Python counts 10,000 steps of C, some of them taken by the caller: 9,997 are left in a fresh interpreter, and
    9,994 where a run reads a source's reply or a state file, which is Lean's number (D71). When this fails, the
    number has moved with Python, and `pythonDepth` has to be measured again."""
    result = subprocess.run([sys.executable, "-c", DEEPEST], capture_output=True, text=True)
    assert (result.stdout, result.stderr) == ("9997\n", "")
    assert _numbers("Loads")["pythonDepth"] == 9994


def _numbers(module: str) -> dict[str, int]:
    text = (ROOT / "lean" / "News" / "Json" / f"{module}.lean").read_text(encoding="utf-8")
    return {name: int(n) for name, n in re.findall(r"^def (\w+) : Nat := (\d+)$", text, re.M)}


def test_the_limits_on_digits_are_pythons():
    numbers = _numbers("Float")
    assert (numbers["pythonDigits"], numbers["countDigits"]) == (sys.int_info.default_max_str_digits, COUNT_DIGITS)


def test_pydantics_reader_is_the_one_a_reply_is_read_by():
    """`news/claude.py` calls `model_validate_json`; the golden asks `from_json`, which gives the value without a
    model. They take the same texts, and read in them what `json.loads` does."""
    rows = [(data.decode("utf-8", "surrogatepass"), answer) for (_, rules, data), answer in ROWS.items() if rules == "pydantic"]
    assert len(rows) >= 500 and sum(answer != REFUSED for _, answer in rows) >= 200
    for text, answer in rows:
        try:
            value: Any = RootModel[Any].model_validate_json(text).root
        except ValueError:
            assert answer == REFUSED, text[:100]
        else:
            assert answer != REFUSED and repr(value) == repr(pydantic_core.from_json(text)) == repr(json.loads(text)), text[:100]


def test_the_golden_holds_every_short_text_and_enough_random_ones():
    awkward = bytes.fromhex("00 FF FE EF BB BF 31 5B 5D 22 20 D8 DC")
    assert all(("bytes", "plain", bytes(t)) in ROWS for size in range(4) for t in itertools.product(awkward, repeat=size))
    assert len(ROWS) == len(LINES) and GOLDENS.RANDOM == 2000
    drawn = [(entry, rules, answer) for entry, rules, _, answer in LINES[-2000:]]
    assert sum(answer not in (REFUSED, DEEP) for _, _, answer in drawn) >= 800
    where = {*itertools.product(("bytes", "file", "text"), ("plain", "bounded", "standard", "no_halves")), ("text", "pydantic")}
    assert {(entry, rules) for entry, rules, _ in drawn} == where
    assert DEEP not in {answer for (_, rules, _), answer in ROWS.items() if rules == "pydantic"}  # it has one failure


def test_the_golden_holds_each_encoding_with_and_without_its_mark():
    for (encoding, mark), text in itertools.product(GOLDENS.MARKS.items(), ("1", '"\U0010ffff\ud7ff\ue000"', '"\ud83d\ude00"', "[1")):
        data = text.encode(encoding, "surrogatepass")
        value = "1" if text == "1" else REFUSED if text == "[1" else GOLDENS.form(data.decode(encoding, "surrogatepass")[1:-1])
        assert ROWS["bytes", "plain", data] == ROWS["bytes", "plain", mark + data] == value, (encoding, text)
        whole = mark + '["\u00e9\u4e2d\U0001f600"]'.encode(encoding)  # cut at each byte
        assert [ROWS["bytes", "plain", whole[:n]] != REFUSED for n in range(len(whole) + 1)] == [False] * len(whole) + [True]
        one, unit = "1 ".encode(encoding), len(" ".encode(encoding))
        assert [ROWS["bytes", "plain", mark + one[:unit + n]] for n in range(unit + 1)] == ["1", *[REFUSED] * (unit - 1), "1"]


def test_a_list_with_a_damaged_row_is_read_in_full():
    """A copy in `seen.json` that no longer fits is a row that is read, and is refused later (task 3r)."""
    [data] = [data for entry, rules, data in ROWS if (entry, rules) == ("file", "plain") and b"source_text" in data]
    first, damaged, last = VALUES(ROWS["file", "plain", data])[0]
    assert (first["title"], last["title"], damaged["source_text"]) == ("One \u00e9", "Two", "\ud800")
    problems = [row_problem(row, Validator()) for row in json.loads(data)]
    assert problems[0] is None and problems[1] is not None and problems[2] is None, problems
    assert json.dumps([first, damaged, last]) == json.dumps(json.loads(data))
    assert ROWS["file", "standard", data] == REFUSED


def test_a_column_of_bytes_reads_back():
    for data in (b"", b"[", b"[" * 39, b"[" * 40, b"[" * 10100 + b"\xff", b'{"a":' * 200 + b"{}" + b"}" * 200, bytes(range(256)),
                 b"ab" * 50 + b"a"):
        assert GOLDENS.unpacked(GOLDENS.packed(data)) == data and "\t" not in GOLDENS.packed(data)
    assert [GOLDENS.packed(data) for data in (b"", b"[1", b"[" * 10100 + b"?")] == ["-", "5b31", "5b*10100 3f"]


def test_a_column_of_bytes_has_a_limit():
    """A count written wrong must fail the tests, and not fill the memory first. Lean's reader of the file has the
    same limit (`rowTests` in NewsTest/Loads.lean)."""
    assert len(GOLDENS.unpacked("5b*1048576")) == GOLDENS.ROW_BYTES == 2**20
    for column in ("5b*1048577", "5b*600000 5b*600000", "5b5b*524288 5b", "5b*1000000000000000"):
        with pytest.raises(ValueError, match="more than 1048576 bytes"):
            GOLDENS.unpacked(column)


@needs_312
def test_a_half_is_looked_for_at_any_depth():
    """The search is this script's own, so it may not fail where `json.loads` reads. (That one goes on through
    thousands of levels; a Python function that calls itself stops after a few hundred.)"""
    read = GOLDENS.READS["no_halves"][0]
    for size in (400, 4000):
        for start, end in (("[", "]"), ('{"a":', "}"), ('[{"a":', "}]")):
            for core in ("0", '{"b":[["c"]]}'):
                read(start * size + core + end * size)
            for core in (r'"\ud800"', r'{"\ud800":1}', r'{"b":[["\ud800"]]}', r'{"b":"\ud800","b":1}'):
                with pytest.raises(ValueError):
                    read(start * size + core + end * size)


def test_the_random_rows_are_new_ones_or_the_script_stops(monkeypatch):
    written = GOLDENS.written_rows()
    drawn = GOLDENS.random_rows(written)
    assert len(drawn) == len(set(drawn) - set(written)) == 2000
    assert [(entry, rules, GOLDENS.packed(data)) for entry, rules, data in drawn] == [tuple(line[:3]) for line in LINES[-2000:]]
    few, draws = [("bytes", "plain", b"no row %d" % n) for n in range(100)], []

    def draw(r):
        draws.append(r.choice(few))
        return draws[-1]
    monkeypatch.setattr(GOLDENS, "random_row", draw)
    with pytest.raises(SystemExit, match="4000 draws gave only 100 new random rows, not 2000"):
        GOLDENS.random_rows(written)
    assert len(draws) == 4000


@pytest.mark.parametrize("limit", [0, 640, 4301])
def test_the_script_needs_pythons_own_limit_on_digits(limit, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(GOLDENS, "OUT", tmp_path)
    monkeypatch.setattr(GOLDENS.sys, "version_info", (3, 12, 0))
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(limit)
    try:
        for argv in ([], ["--check"]):
            assert GOLDENS.main(argv) == 2 and "its own limit on the digits of whole numbers" in capsys.readouterr().err
    finally:
        sys.set_int_max_str_digits(before)
    assert list(tmp_path.iterdir()) == []


def test_the_modules_are_strict():
    assert {f"lean/News/Json/{name}.lean" for name in ("Lex", "Encoding", "Loads", "Raw")} <= set(strict_modules())

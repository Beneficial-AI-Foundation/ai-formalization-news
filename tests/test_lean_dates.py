"""The Python side of the Lean backend's dates (phase 1h of #18, D67): the golden the Lean tests read holds
the texts that tell each rule of `parse_iso` from its neighbour and each operation at both ends, the script
that writes it needs the `datetime` the hourly job has, and the modules are scanned as strict ones."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from news import eval as driver

from .conftest import FIXTURES
from .test_lean import _sweep_module, strict_modules
from .test_lean_text import _script

GOLDENS = _script("date_goldens")
needs_312 = pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="dates.txt is Python 3.12's")
ROWS = {(name, given): answer for name, given, answer in (
    line.split("\t") for line in (FIXTURES / "lean" / "dates.txt").read_text(encoding="ascii").splitlines())}
T = "2026-11-23T"
DAY, READ = "2026-11-23T00:00", "2026-11-23T03:17"  # what most of the texts below stand for


def _answer(name: str, *args: object) -> object:
    key = (name, " ".join(map(GOLDENS.form, args)))
    assert key in ROWS, f"dates.txt has no row {key}"
    return GOLDENS.values(ROWS[key])[0] if ROWS[key][0] != "[" else json.loads(ROWS[key])


def _count(moment: str) -> int:
    """The microseconds from the beginning of year 1 to a moment in the form every Python reads."""
    return (datetime.fromisoformat(moment) - datetime(1, 1, 1)) // timedelta(microseconds=1)


# The rules of `parse_iso` (D67), each with texts it reads, and the moment, and texts it refuses.
RULES = {
    "1, Z is +00:00 wherever it stands, and nothing is trimmed": (
        {"2026-11-23Z": DAY, "2026-11-23ZZ": DAY, "2026-11-23Z+01:00": "2026-11-22T23:00", f"{T}03:17:00Z": READ},
        ["", "Z", f"{T}03:17:00ZZ", f"{T}03:17:00z", f"{T}03:17:00Z ", f"{T}03:17:00Z\n", " 2026-11-23", "2026-11-23 ",
         "2026-11-23Z03:17:00"]),
    "2, six forms of a day, in ASCII digits": (
        {"2026-11-23": DAY, "20261123": DAY, "2026-W48": DAY, "2026-W48-1": DAY, "2026W48": DAY, "2026W481": DAY},
        ["2026-1123", "202611-23", "2026-327", "2026327", "2026-11", "202611", "2026-1-23", "\uff12026-11-23", "2026-11-2\uff13",
         "2026-w48", "2026/11/23", "2026-W4", "12026-11-23"]),
    "3, the day exists": (
        {"2024-02-29": "2024-02-29T00:00", "2000-02-29": "2000-02-29T00:00", "0001-01-01": "0001-01-01T00:00",
         "2026-W53-7": "2027-01-03T00:00", "2020-W53": "2020-12-28T00:00", "9999-W52-5": "9999-12-31T00:00"},
        ["2026-02-29", "1900-02-29", "2026-11-31", "2026-11-00", "2026-00-31", "2026-13-31", "0000-01-01", "2025-W53-1", "2024-W53",
         "2026-W00", "2026-W54", "9999-W52-6", "2026-W53-0", "2026-W53-8"]),
    "4, the weekday after YYYY-Www": (
        {"2026-W48-1T03:17": READ, "2026-W48-12": "2026-11-23T12:00", "2026-W48-12:30": "2026-11-23T12:30",
         "2026-W48-01": "2026-11-23T01:00"},
        ["2026-W48-0T03", "2026-W48-9T03", "2026-W48-103", "2026-W48--03", "2026-W48-\uff13"]),
    "5, the weekday after YYYYWww": (
        {"2026W48103": "2026-11-23T03:00", "2026W48303": "2026-11-23T03:00", "2026W4811030": "2026-11-23T10:30",
         "2026W48110305": "2026-11-23T03:05", "2026W48310305": "2026-11-25T03:05", "2026W533": "2026-12-30T00:00",
         "2026W48T03": "2026-11-23T03:00"},
        ["2026W4803", "2026W48-103"]),
    "6, any one character separates": (
        {"2026-11-23\u00e903:17": READ, "20261123012": "2026-11-23T12:00", "2026-11-23-08:00": "2026-11-23T08:00",
         "2026-11-23\U0001f9ee03": "2026-11-23T03:00", "2026-11-23\x0003": "2026-11-23T03:00"},
        ["2026-11-23T", "20261123T", "2026-11-2303"]),
    "7, a time and an offset, cut at the first sign": (
        {f"{T}03:17:00+05": "2026-11-22T22:17", f"{T}03:17:00+0530": "2026-11-22T21:47", f"{T}03-05:30": "2026-11-23T08:30",
         f"{T}03:17:00-05:30:15": "2026-11-23T08:47:15", f"{T}03:17:00+01.5": "2026-11-23T02:16:59.500000",
         f"{T}03:17:00+01000055": "2026-11-23T02:16:59.450000"},
        [f"{T}03:1700", f"{T}0317:00", f"{T}03:17:00+5", f"{T}03:17:00+05:3", f"{T}03:17:00+", f"{T}03:17:00\u221205:30",
         f"{T}03:17:00+05:30+01:00", f"{T}03:17:00+-05:30", f"{T}+03:17"]),
    "8, a fraction after any pair": (
        {f"{T}03.5Z": "2026-11-23T03:00:00.500000", f"{T}03:17,1": "2026-11-23T03:17:00.100000",
         f"{T}03:17:00:5Z": "2026-11-23T03:17:00.500000", f"{T}03170055": "2026-11-23T03:17:00.550000"},
        [f"{T}03:17:0055", f"{T}03:17:1", f"{T}0317:12"]),
    "9, a fraction is cut at six digits": (
        {f"{T}03:17:00.1": "2026-11-23T03:17:00.100000", f"{T}03:17:00.12345": "2026-11-23T03:17:00.123450",
         f"{T}03:17:00.1234569": "2026-11-23T03:17:00.123456"},
        [f"{T}03:17:00.12345 Z", f"{T}03:17:00.123456 any"]),
    "10, what is passed over before an offset": (
        {"2026-11-23 03:17:00 +0530": "2026-11-22T21:47", f"{T}03:17:00.Z": READ, f"{T}0317005Z": READ, f"{T}03:17:00:Z": READ,
         f"{T}03:17:00.123456 any Z": "2026-11-23T03:17:00.123456", f"{T}03:17:00.123456\u00e9Z": "2026-11-23T03:17:00.123456",
         "20261123121200Z": "2026-11-23T21:20"},
        [f"{T}03:17:00.", f"{T}0317005", f"{T}03:17:00\u00e9Z", f"{T}03:17:00  +0530", f"{T}03:17:00 UTC", f"{T}03:17:00+05:30 "]),
    "11, U+0000 is the end": (
        {f"{T}03:17:00\0": READ, f"{T}03:17:00Z\0": READ, f"{T}03:17:00.1234567\0 any": "2026-11-23T03:17:00.123456",
         f"{T}03:17:00+05:30:00.123456\0any": "2026-11-22T21:46:59.876544"},
        [f"{T}03:17:00\0 any", f"{T}03:17:00\0\0", f"{T}03:17:00.123456x\0", f"{T}03:17:00.12345\0", f"{T}03:17:00+05:30\0x"]),
    "12, the numbers of a time and of an offset": (
        {f"{T}23:59:59": "2026-11-23T23:59:59", f"{T}03:17:00+00:99": "2026-11-23T01:38",
         f"{T}03:17:00+23:59:59.999999": "2026-11-22T03:17:00.000001"},
        [f"{T}24", f"{T}24:00", f"{T}00:60", f"{T}23:59:60", f"{T}03:17:00+24:00", f"{T}03:17:00-24:00", f"{T}03:17:00+23:60"]),
    "13, an offset without a whole second": (
        {f"{T}03:17:00+00:00:00.5": READ, f"{T}03:17:00-00:00:00.5": READ, f"{T}03:17:00+00:00:01.5": "2026-11-23T03:16:58.500000"}, []),
    "14, the years 1 to 9999 in UTC": (
        {"0001-01-01T05:30:00+05:30": "0001-01-01T00:00", "9999-12-31T18:29:59.999999-05:30": "9999-12-31T23:59:59.999999"},
        ["0001-01-01T00:00:00+00:01", "0001-01-01T05:29:59.999999+05:30", "9999-12-31T18:30:00-05:30", "9999-12-31T23:59:59.999999-00:01"]),
    "15, half a surrogate pair": (
        {"2026-11-23\ud80003": "2026-11-23T03:00", "20261123\udfff03": "2026-11-23T03:00", "2026W48\ud80003": "2026-11-23T03:00",
         "2026W48T03\ud800+05:30": "2026-11-22T21:30"},
        ["2026W48Z\ud800+05:30", "2026W48T03:\ud800+05:30", "2026W48\ud80003\ud800+05:30", "2026-11-23\ud800\udfff03", f"{T}03:17:00.123456\ud800Z"]),
}


@pytest.mark.parametrize("rule", RULES)
def test_the_golden_tells_a_rule_from_its_neighbour(rule):
    read, refused = RULES[rule]
    assert {text: _answer("parse_iso", text) for text in read} == {text: _count(moment) for text, moment in read.items()}
    assert {text: _answer("parse_iso", text) for text in refused} == dict.fromkeys(refused)


def test_the_golden_holds_each_operation_at_both_ends():
    second, end = 10**6, _count("9999-12-31T23:59:59.999999") + 1
    epoch, week = _count("1970-01-01"), 7 * 86400 * 10**6
    for t, d, there in [(0, -1, False), (0, 1, True), (1, -1, True), (end - 1, 1, False), (end - 2, 1, True), (0, end - 1, True),
                        (0, end, False)]:
        assert _answer("add", t, d) == _answer("sub", t, -d) == (t + d if there else None), (t, d)
    for d in (week, -week, end, 0):
        assert _answer("abs", d) == abs(d)
    assert [_answer("span", unit, 7) for unit in ("seconds", "minutes", "hours", "days")] == [
        7 * second, 420 * second, 25200 * second, week]
    assert _answer("since", 0, end - 1) == 1 - end and _answer("since", end - 1, 0) == end - 1
    assert _answer("order", 0, 1) == [True, True, False, 0, 1, "lt"] and _answer("order", 1, 0) == [False, False, False, 0, 1, "gt"]
    assert _answer("order", epoch, epoch) == [False, True, True, epoch, epoch, "eq"]
    assert _answer("span_order", -1, 1) == [True, True, False, "lt"] and _answer("span_order", week, week) == [False, True, True, "eq"]
    # Rounded down, half a second before 1970 is -1; cut towards 0 it would be 0.
    assert _answer("epoch_micros", epoch - second // 2) == -second // 2 and _answer("epoch_seconds", epoch - second // 2) == -1
    for first, last, name in [(-epoch, end - 1 - epoch, "of_epoch_micros"), (-62135596800, 253402300799, "of_epoch_seconds")]:
        assert _answer(name, first) == 0 and _answer(name, first - 1) is None is _answer(name, last + 1)
        assert _answer(name, last) == (end - 1 if name == "of_epoch_micros" else end - second)
    assert _answer("of_epoch_seconds", 10**18) is _answer("of_epoch_seconds", 10**30) is None  # Python raises another error for each
    # Only the year and the month have to exist.
    assert _answer("timegm", 2026, 2, 30, 0, 0, 0) == _answer("timegm", 2026, 3, 1, 0, 0, 0) + 86400
    assert _answer("timegm", 2026, 2, 0, 0, 0, 0) == _answer("timegm", 2026, 2, 1, 0, 0, 0) - 86400
    assert _answer("timegm", 9999, 12, 31, 24, 0, 0) == 253402300800
    assert [_answer("timegm", *parts, 1, 0, 0, 0) for parts in [(2026, 0), (2026, 13), (0, 6), (10000, 6), (-1, 6)]] == [None] * 5


def test_whole_seconds_since_1970_are_exact_where_pythons_double_is_not():
    """`epochSeconds` is exact. `int(t.timestamp())` gives the same for whole seconds; of a fraction it cuts
    towards 0, and before that `timestamp()` may have rounded it up to the next second."""
    def through_a_double(moment: str) -> int:
        return int(datetime.fromisoformat(moment).replace(tzinfo=timezone.utc).timestamp())
    for moment, exact, python in [("1969-12-31T23:59:59.500000", -1, 0), ("3000-01-01T00:00:00.999999", 32503680000, 32503680001),
                                  ("9999-12-31T23:59:59.999999", 253402300799, 253402300800), ("0001-01-01T00:00:00", -62135596800, -62135596800),
                                  ("9999-12-31T23:59:59", 253402300799, 253402300799)]:
        assert (_answer("epoch_seconds", _count(moment)), through_a_double(moment)) == (exact, python), moment


def test_the_golden_writes_days_as_python_does():
    end = _count("9999-12-31T23:59:59.999999")
    assert (_answer("iso", end), _answer("iso_day", end), _answer("iso_micros", end)) == (
        "9999-12-31T23:59:59Z", "9999-12-31", "9999-12-31T23:59:59.999999Z")
    assert (_answer("iso", 0), _answer("iso_day", 0), _answer("iso_micros", 0)) == (
        "0001-01-01T00:00:00Z", "0001-01-01", "0001-01-01T00:00:00.000000Z")
    texts = {given: answer.strip('"') for (name, given), answer in ROWS.items() if name == "iso_micros"}
    assert {text[20:26] for text in texts.values()} == {"000000", "000001", "000010", "100000", "999999"}
    assert {text[:4] for text in texts.values()} == {"0001", "0004", "0100", "0400", "1900", "2000", "2024", "2026", "9999"}
    assert all(ROWS["iso", given] == f'"{text[:19]}Z"' and ROWS["iso_day", given] == f'"{text[:10]}"' for given, text in texts.items())
    assert _answer("fields", 0) == [0, 1, 1, 1, 0, 0, 0]  # 1 January of year 1 is a Monday, and day 0
    assert max(json.loads(answer)[0] for (name, _), answer in ROWS.items() if name == "fields") == end // (86400 * 10**6)
    years = "".join(answer.strip('"') for (name, _), answer in ROWS.items() if name == "iso_years")
    assert len(years) == 9999 and sum(digit in "89abcde" for digit in years) == 1775  # with a week 53: 71 in 400 years


@needs_312
def test_the_golden_holds_1500_random_texts_and_a_third_are_read(monkeypatch):
    """Each is another one, and none is among those written by hand. A generator that repeats itself stops the
    script."""
    written = GOLDENS.written_texts()
    texts = GOLDENS.random_texts(written)
    assert len(texts) == len(set(texts) - set(written)) == 1500
    assert sum(name == "parse_iso" for name, _ in ROWS) == len(written) + len(texts)
    assert sum(_answer("parse_iso", text) is not None for text in texts) * 3 > len(texts)
    few = [f"no date {n}" for n in range(100)]
    monkeypatch.setattr(GOLDENS, "random_text", lambda r: r.choice(few))
    with pytest.raises(SystemExit, match="3000 draws gave only 100 new random texts, not 1500"):
        GOLDENS.random_texts(written)


@needs_312
def test_the_script_needs_the_datetime_in_c(tmp_path, monkeypatch, capsys):
    """The one in Python reads some texts differently, and is what `datetime` becomes where the other is missing."""
    import _pydatetime
    monkeypatch.setattr(GOLDENS, "OUT", tmp_path)
    monkeypatch.setattr(GOLDENS.util, "datetime", _pydatetime.datetime)
    for argv in ([], ["--check"]):
        assert GOLDENS.main(argv) == 2 and "must have its datetime in C" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
    assert GOLDENS.parse_iso("20261123121200Z") != _answer("parse_iso", "20261123121200Z")


@needs_312
def test_the_sweeps_dates_tell_each_rule_from_its_neighbour():
    """What each context gives for a digit, a digit of another script, a space, a dot, a sign, U+0000 and `Z`:
    read (`+`) or not (`-`), so that no two contexts give the same for all; and what some of them read."""
    contexts = _sweep_module().COVERED["parse_iso"][1]

    def answers(c: str) -> list[str | None]:
        return [driver.answer(json.dumps({"fn": "parse_iso", "args": args}).encode())["ok"] for args in contexts(c)]

    def results(c: str) -> str:
        return "".join("-" if answer is None else "+" for answer in answers(c))

    # What separates after YYYYWww; a day's last digit; a fraction's digit; its mark; one character before an
    # offset, and at the end; and after six digits of a fraction, before an offset and in one.
    seen = {c: results(c) for c in ("3", "\uff13", " ", ".", "+", "\0", "Z")}
    assert seen == {"3": "+++-+-+-", "\uff13": "+-----+-", " ": "+---+-+-", ".": "+--++-+-", "+": "+--+----", "\0": "+---++++",
                    "Z": "--+--+--"}
    assert len(set(zip(*seen.values()))) == 8
    assert answers("3") == ["2026-11-23T03:00:00.000000Z", "2026-11-23T03:17:00.000000Z", "2026-11-23T03:17:00.300000Z", None,
                            "2026-11-22T21:47:00.000000Z", None, "2026-11-22T21:47:00.123456Z", None]
    assert answers("\0")[4:] == ["2026-11-22T21:47:00.000000Z", "2026-11-23T03:17:00.000000Z", "2026-11-22T21:47:00.123456Z",
                                 "2026-11-22T21:46:59.876544Z"]
    assert answers(".")[3] == "2026-11-23T03:17:00.050000Z" and answers("+")[3] == "2026-11-22T22:17:00.000000Z"


def test_the_modules_are_strict():
    assert {f"lean/News/Dates/{name}.lean" for name in ("Calendar", "Instant", "Iso")} <= set(strict_modules())

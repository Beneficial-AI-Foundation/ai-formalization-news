"""The Python side of the Lean backend's JSON writers and floats (phase 1b of #18, D61): what the
goldens of `lean/scripts/goldens.py` must hold for the Lean tests to mean something, and the script
that reads and writes back every JSON file of a data folder."""

from __future__ import annotations

import json
import math
import os
import re
import struct
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from news.config import ROOT, load_config
from news.eval import dumps as eval_dumps
from news.run import run
from news.store import dump_json

from .conftest import FIXTURES, NOW, FixtureFetcher
from .test_build_eval import _no_sources
from .test_lean import BASH, LEAN, _fake, _workflow

GOLDENS = FIXTURES / "lean"


def _rows(name: str) -> list[list[str]]:
    return [line.split("\t") for line in (GOLDENS / name).read_text(encoding="ascii").splitlines()]


def _double(bits: str) -> float:
    return struct.unpack(">d", bytes.fromhex(bits))[0]


# ---------- the goldens ----------

def _is_tie(text: str, x: float) -> bool:
    """Whether `x` is exactly halfway between `text` and a neighbour with as many digits."""
    unit = Fraction(10) ** Decimal(text).as_tuple().exponent
    return abs(Fraction(text) - Fraction(x)) * 2 == unit


def test_the_repr_golden_holds_the_cases_that_tell_rules_apart():
    reprs = {_double(bits): text for bits, text in _rows("float-repr.txt")}
    assert len(reprs) > 8000 and all(float(text) == x for x, text in reprs.items())
    assert {math.ldexp(1.0, k) for k in range(-1074, 1024)} <= set(reprs)
    assert {float(f"1e{k}") for k in range(-323, 309)} <= set(reprs)
    texts = {text for _, text in _rows("float-repr.txt")}  # `reprs` holds one key for both zeros
    # Decision 7's forms, and both sides of each limit of the exponent form.
    assert {"0.0", "-0.0", "1.2e-05", "1e-06", "7.0", "-20810.716021", "0.0001", "9.999999999999999e-05", "1e-05", "1e+16",
            "9999999999999998.0", "1.0000000000000002e+16", "5e-324", "1.7976931348623157e+308"} <= texts
    # The last digit at a tie, even: down from ...25 (a 2) and up from ...75 (an 8).
    ties = [text for x, text in reprs.items() if "e" not in text and not text.endswith(".0") and _is_tie(text, x)]
    assert len(ties) >= 40 and {text[-1] for text in ties} == set("28")
    # A power of two whose nearest decimal of that length does not read back, since the double below
    # it is nearer than the one above.
    assert reprs[2.0 ** -44] == "5.684341886080802e-14"
    assert abs(Fraction("5.684341886080801e-14") - Fraction(2) ** -44) < abs(Fraction("5.684341886080802e-14") - Fraction(2) ** -44)
    # An end point of the interval, taken for an even last bit.
    assert reprs[1e23] == "1e+23" and Fraction(10) ** 23 != Fraction(1e23)


def _off_halfway(value: Fraction, x: float) -> tuple[Fraction, Fraction]:
    """How far `value`, read as the double `x` >= 0, lies above (below: negative) the point halfway
    between `x` and its neighbour on that side, and the distance of those two doubles."""
    here = Fraction(x)
    there = math.nextafter(x, math.inf if value > here else 0.0)
    step = Fraction(there) - here if math.isfinite(there) else Fraction(math.ulp(x))
    return value - (here + step / 2), abs(step)


def test_the_read_golden_holds_exact_ties_and_their_neighbours():
    """Halfway points between two doubles, as they are and with zeros after the 800 digits Lean
    keeps; numbers just above one and just below one, told apart by a digit past those 800 too; and
    the least double, the largest, and what rounds past them."""
    ties, long_ties, ties_below_a_power, above, long_above, below, long_below = 0, 0, 0, 0, 0, 0, 0
    for lexeme, bits in _rows("float-read.txt"):
        x = abs(_double(bits))
        json.loads(lexeme)  # a JSON number
        assert struct.pack(">d", float(lexeme)).hex() == bits
        if not math.isfinite(x) or re.search("e-?99999", lexeme, re.I):  # a power Fraction would work out
            continue
        value, long = abs(Fraction(lexeme)), len(Decimal(lexeme).as_tuple().digits) > 800
        if value == Fraction(x):
            continue
        off, step = _off_halfway(value, x)
        if off == 0:
            assert int(bits, 16) % 2 == 0, lexeme
            ties += 1
            long_ties += long
            # Rounded up to a power of two, where the neighbour below is half as far as the one above.
            ties_below_a_power += value < x and math.frexp(x)[0] == 0.5 and x > sys.float_info.min
        elif 0 < off < step / 10 ** 20:
            above += 1
            long_above += long
        elif -step / 10 ** 20 < off < 0:
            below += 1
            long_below += long
    assert ties >= 40 and long_ties >= 20 and ties_below_a_power >= 4
    assert above >= 40 and long_above >= 20 and below >= 40 and long_below >= 20
    values = {_double(bits) for _, bits in _rows("float-read.txt")}
    assert {5e-324, 1.7976931348623157e308, math.inf, -math.inf} <= values


def test_the_published_golden_holds_both_sides_of_pythons_limit_on_digits():
    """`published` keeps a whole number whole up to the digits Python converts, 4,300 by default, the
    sign not counted: a longer one stops `json.loads`, so no data file Python reads can hold it."""
    assert sys.int_info.default_max_str_digits == 4300
    rows = dict(_rows("published-numbers.txt"))
    whole = {lexeme: line for lexeme, line in rows.items() if lexeme.lstrip("-").isdigit()}
    sizes = {(lexeme[0] == "-", len(lexeme.lstrip("-")), line != "refused") for lexeme, line in whole.items()}
    assert {(sign, digits, digits <= 4300) for sign in (False, True) for digits in (4300, 4301)} <= sizes
    assert all(line == lexeme for lexeme, line in whole.items() if line != "refused" and lexeme != "-0")
    assert (rows["-0"], rows["-0.0"], rows["1000000000000000000"], rows["1000000000000000000.0"]) == \
        ("0", "-0.0", "1000000000000000000", "1e+18")
    assert {rows[lexeme] for lexeme in ("NaN", "Infinity", "-Infinity", "1e400")} == {"refused"}


def test_the_drivers_line_takes_no_number_that_is_not_finite():
    """The goldens' lines come from `news.eval.dumps` itself: were it to write `NaN`, which is not
    JSON, this fails and so does the comparison of json-writers.txt."""
    for value in (math.nan, math.inf, [{"rank": -math.inf}]):
        with pytest.raises(ValueError):
            eval_dumps(value)
    lines = {name: line for name, line, _, _ in _rows("json-writers.txt")}
    assert [name for name, line in lines.items() if line == "refused"] == ["nan", "infinities", "nan_nested"]


def test_the_writer_golden_holds_each_shape():
    rows = {name: (line, bytes.fromhex(data).decode(), bytes.fromhex(cache).decode())
            for name, line, data, cache in _rows("json-writers.txt")}
    assert rows["array_empty"] == ("[]", "[]\n", "[]\n")
    assert rows["double_negative_zero"] == ("-0.0", "-0.0\n", "-0.0\n")
    assert rows["infinities"] == ("refused", "[\n Infinity,\n -Infinity\n]\n", "[\n Infinity,\n -Infinity\n]\n")
    assert rows["text_del"][1] == '"\x7f~ "\n' and rows["text_del"][2] == '"\\u007f~ "\n'
    assert "\u2028" in rows["texts_raw"][1] and "\\u2028" in rows["texts_raw"][2]
    assert '"b": {\n  "d": 1' in rows["keys_at_depth"][1] and '"i": 5,\n      "j": 4' in rows["keys_at_depth"][2]


def test_the_cache_golden_is_what_a_run_writes(tmp_path):
    """A run with no source and without Claude changes nothing in the cache, and so writes the state
    file's cache back: byte for byte the golden, its keys sorted and in ASCII."""
    state, written = ((GOLDENS / name).read_bytes() for name in ("http-cache-state.json", "http-cache.json"))
    data = tmp_path / "data"
    data.mkdir()
    (data / "http_cache.json").write_bytes(state)
    run(load_config(_no_sources(tmp_path)), data_dir=data, fetcher=FixtureFetcher(), now=NOW, use_claude=False,
        synonyms=[], log=lambda s: None)
    assert (data / "http_cache.json").read_bytes() == written != state
    # What makes the two differ, and tells one order of the keys from another.
    cache = json.loads(state)
    keys = list(cache["validators"])
    assert sorted(keys) != keys and sorted(keys) != sorted(keys, key=lambda k: k.encode("utf-16-be"))
    assert any(isinstance(v, str) for v in cache.values())  # a text beside the objects
    assert not state.isascii() and written.isascii() and b"null" in state


def test_python_gives_the_round_trip_fixtures_back():
    """`lake test` reads and writes back these files; Python does too, so they are ones
    `dump_json` wrote, and one holds floats."""
    files = sorted((FIXTURES / "build").rglob("*.json"))
    assert len(files) == 5
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert dump_json(json.loads(text)) == text, path
    items = json.loads((FIXTURES / "build" / "expected" / "news.json").read_text(encoding="utf-8"))["items"]
    assert any(isinstance(item["rank"], float) and item["rank"] % 1 for item in items)


# ---------- the round-trip script ----------

PASSED = "round trip: 8 files, 1908811 bytes, each written back as it was read; 1459 rows, each the same through its item type"


def _script(*args: str, news_test: str, summary: str = "") -> subprocess.CompletedProcess:
    """The script's result. No `timeout`: with one, `subprocess` sleeps while it waits for a program
    that closed its output but has not ended yet, and the suite's guard refuses any sleep."""
    return subprocess.run([BASH, "lean/scripts/roundtrip.sh", *args], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "NEWS_TEST": news_test, "GITHUB_STEP_SUMMARY": summary})


def _roundtrip(tmp_path: Path, *args: str, body: str = f"echo '{PASSED}'", summary: str = ""):
    return _script(*args, news_test=_fake(tmp_path, "news_test", body), summary=summary)


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_round_trip_script_passes_only_what_the_program_passed(tmp_path):
    summary = tmp_path / "summary.md"
    result = _roundtrip(tmp_path, str(tmp_path), body=f'[ "$*" = "roundtrip {tmp_path}" ] && echo "{PASSED}"',
                        summary=str(summary))
    assert (result.returncode, result.stdout) == (0, PASSED + "\n"), result.stderr
    assert summary.read_text() == f"- {PASSED}\n"
    result = _roundtrip(tmp_path, str(tmp_path), body="echo 'round trip: news.json: missing' >&2; exit 1")
    assert result.returncode == 1 and "news.json: missing" in result.stderr and "status 1" in result.stderr
    # A data folder without any item: more likely another folder than the data branch.
    result = _roundtrip(tmp_path, str(tmp_path), body=f"echo '{PASSED.replace('1459', '0')}'")
    assert result.returncode == 1 and "no item was found" in result.stderr and "old build" not in result.stderr
    # A program that exits 0 without the round trip, as an older build does (it ran the tests, or left
    # the rows out), or that had no file to compare.
    for body in ("echo 'all tests passed'", "true", f"echo '{PASSED}'; echo more",
                 f"echo '{PASSED.partition(';')[0]}'", f"echo '{PASSED.replace('1459', '')}'", f"echo '{PASSED.replace('8 files', '0 files')}'"):
        result = _roundtrip(tmp_path, str(tmp_path), body=body)
        assert result.returncode == 1 and "did not do the round trip" in result.stderr, body


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_the_round_trip_script_needs_a_folder_and_a_build(tmp_path):
    assert _roundtrip(tmp_path).returncode == 2
    assert _roundtrip(tmp_path, str(tmp_path), "more").returncode == 2
    result = _roundtrip(tmp_path, str(tmp_path / "none"))
    assert result.returncode == 1 and "is not a folder" in result.stderr
    # Not there, a folder (which has the execute permission too), and a file without it.
    (tmp_path / "plain").write_text("#!/bin/sh\n")
    for name in ("none", ".", "plain"):
        result = _script(str(tmp_path), news_test=str(tmp_path / name))
        assert result.returncode == 1 and "is not built" in result.stderr, name
    assert (LEAN / "scripts" / "roundtrip.sh").stat().st_mode & 0o111 == 0o111


def test_the_lean_workflow_round_trips_the_data_branch():
    """After the tests and the two comparisons, so a difference there shows first; steps may follow."""
    doc, _ = _workflow("lean.yml")
    steps = doc["jobs"]["lean"]["steps"]
    place = {step.get("run"): n for n, step in enumerate(steps)}
    here = place["lean/scripts/roundtrip.sh data-branch"]
    assert steps[here] == {"name": "Round-trip the data branch's JSON files", "run": "lean/scripts/roundtrip.sh data-branch"}
    assert max(place["lake test"], place["lean/scripts/parity.sh generated 1 1000"],
               place["lean/scripts/parity.sh stored data-branch"]) < here

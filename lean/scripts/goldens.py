"""Write the Lean tests' goldens from Python, the oracle (D59):

    python lean/scripts/goldens.py [--check]

- tests/fixtures/lean/line-writer.txt: `name<TAB>line`, each value of WRITER as the driver writes an
  answer line (`json.dumps(value, ensure_ascii=True, allow_nan=False)`). NewsTest/Units.lean builds
  the same values by hand, by name, so the writer is tested apart from the reader.
- tests/fixtures/lean/rank-finite.txt: `lexeme<TAB>1|0`, whether `float(lexeme)` is finite, for
  lexemes on both sides of 2**1024 - 2**970 in many spellings (the `rank` exception, S4).
- tests/fixtures/lean/driver-lines.txt: `hex<TAB>answer`, a line's bytes in hex and
  `news.eval.answer`'s line for it: raw bytes the hand-written fixtures never hold (invalid UTF-8, a
  byte-order mark, NUL, `\\r`, U+2028), every rule of `bad_line`, names, and title starts.

Each file's lines are the same on Python 3.10 and 3.12 (no Unicode table is involved); they were
written with Python 3.12. `--check` writes nothing and exits 1 if a file differs (the test suite
runs the same comparison).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from news.eval import answer, dumps  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"

# ---------- the line writer ----------

WRITER: list[tuple[str, object]] = [
    ("null", None),
    ("true", True),
    ("false", False),
    ("zero", 0),
    ("negative", -7),
    ("int18", 999999999999999999),
    ("int18_negative", -999999999999999999),
    ("int_big", 2 ** 70),
    ("text_empty", ""),
    ("text_plain", "Merge pull request #12 from x/y"),
    ("text_quote_backslash_slash", 'a "b" \\ c / d'),
    ("text_controls", "".join(chr(c) for c in range(0x20))),
    ("text_del", "\x7f~ "),
    ("text_latin1", "\u00e9 \u00fc \u00a0 \u0080 \u009f \u00ff"),
    ("text_bmp", "\u2028\u2029 \ufeff \ufffe \uffff \u4e2d \u212a"),
    ("text_astral", "\U00010000 \U0001f600 \U0010ffff \U0001d53d"),
    ("text_mixed", '\u00dcn\u00ef "x"\n\t\U0001f469\u200d\U0001f4bb'),
    ("array_empty", []),
    ("object_empty", {}),
    ("arrays_nested", [[], [1, [2, [3, []]]], [[[]]]]),
    ("object_key_order", {"b": 1, "a": 2, "c": {"z": None, "y": [True, False]}}),
    ("object_escaped_keys", {"\u00e9\n": "v", '"': "\\", "\U0001f600": []}),
    ("answer_ok", {"ok": True}),
    ("answer_error", {"error": "bad_line"}),
    ("answer_nested", {"ok": {"document": {"items": [{"id": "u:1", "rank": 3}]}, "unranked": ["u:2"]}}),
]


def writer_lines() -> list[str]:
    return [f"{name}\t{json.dumps(value, ensure_ascii=True, allow_nan=False)}" for name, value in WRITER]


# ---------- whether a decimal is finite as a double ----------

THRESHOLD = 2 ** 1024 - 2 ** 970
T = str(THRESHOLD)  # 309 digits
MAX = str(int(sys.float_info.max))  # the largest double, exactly


def rank_lexemes() -> list[str]:
    below = str(THRESHOLD - 1)
    out = [
        "0", "-0", "1", "1.5", "-1.5", "1e308", "1e309", "1E308", "1e+308", "1e400", "-1e400", "1e-400",
        "-1e-400", "1.7976931348623157e308", "1.7976931348623158e308", "1.797693134862315807e308",
        "1.797693134862315808e308", "1.7976931348623159e308", "-1.7976931348623159e308",
        "0e99999999999999999999", "0.0e99999999999999999999", "1e99999999999999999999",
        "1e-99999999999999999999", "-1e99999999999999999999", "0.000e-5",
        T, "-" + T, below, "-" + below, MAX, "-" + MAX, T + ".0", T + ".000000", below + ".999999999",
        below + "." + "9" * 1000, T[:1] + "." + T[1:] + "e308", T[:1] + "." + T[1:] + "e+308",
        T[:-1] + "e1", below[:100] + "." + below[100:] + "e208", T + "e-0", T + "0e-1", T + "1e-1",
        "0." + T + "e309", "0.0" + T + "e310", "0.0" + below + "e310", "10e307",
        "17976931348623159e292", "1797693134862315807e290", "1797693134862315808e290",
        "1" + "0" * 4999, "0." + "0" * 4999 + "1", "1" * 400 + "e-92", "1" * 400 + "e-91",
        "1" * 5000 + "e-4691", "1" * 5000 + "e-4692", "9" * 309, "9" * 308,
        "NaN", "Infinity", "-Infinity",
    ]
    return out


def rank_lines() -> list[str]:
    return [f"{lexeme}\t{int(math.isfinite(float(lexeme)))}" for lexeme in rank_lexemes()]


# ---------- driver lines ----------

def call(fn: str, *args: object) -> bytes:
    return dumps({"fn": fn, "args": list(args)}).encode("ascii")


def tsw(text_json: bytes, phrases_json: bytes = b"[]") -> bytes:
    """A title_starts_with line with its first argument written as given (raw bytes allowed)."""
    return b'{"fn": "title_starts_with", "args": [' + text_json + b", " + phrases_json + b"]}"


def rank_doc(rank: bytes) -> bytes:
    return b'{"fn": "rank_document", "args": [{"version": 1, "items": [{"id": "u:1", "rank": ' + rank + b"}]}, {}]}"


def driver_lines() -> list[bytes]:
    lines: list[bytes] = []
    add = lines.append
    # Raw bytes inside a text: invalid UTF-8 of every kind, and characters that are not line breaks.
    for raw in [b"\xff", b"\x80", b"a\xc3", b"\xc0\x80", b"\xc1\xbf", b"\xe0\x80\x80", b"\xe0\x9f\xbf",
                b"\xed\xa0\x80", b"\xed\xbf\xbf", b"\xf0\x80\x80\x80", b"\xf0\x8f\xbf\xbf", b"\xf4\x90\x80\x80",
                b"\xf5\x80\x80\x80", b"\xf8\x88\x80\x80\x80", b"\xe2\x82", b"\xf0\x9f\x98", b"\x80A",
                b"\xc2\x80", b"\xdf\xbf", b"\xe0\xa0\x80", b"\xed\x9f\xbf", b"\xee\x80\x80", b"\xef\xbf\xbf",
                b"\xf0\x90\x80\x80", b"\xf4\x8f\xbf\xbf", b"\xef\xbb\xbf", b"\xe2\x80\xa8", b"\xe2\x80\xa9",
                b"\xc2\x85", b"\x7f", b"\x00", b"\x01", b"\x1f", b"\t", b"\r", b"\x0b", b"\x0c"]:
        add(tsw(b'"x' + raw + b'y"', b'["x"]'))
    # Raw bytes around the value: JSON white space is space, tab, \r (and \n, which ends a line).
    base = call("title_starts_with", "Bump x", ["Bump"])
    for before, after in [(b"", b""), (b" \t\r", b"\r"), (b"\r", b"\r\r"), (b"\xef\xbb\xbf", b""),
                          (b" \xef\xbb\xbf", b""), (b"\xe2\x80\xa8", b""), (b"", b"\xe2\x80\xa8"),
                          (b"\xc2\x85", b""), (b"\x0b", b""), (b"\x0c", b""), (b"\x00", b""), (b"", b"\x00"),
                          (b"\xc2\xa0", b""), (b"", b" x")]:
        add(before + base + after)
    add(b'{"fn":\r"title_starts_with",\t"args":["a\xe2\x80\xa8b",["a"]]\r}')
    add(b'{"fn": "title_starts_with", "args": ["a", ["a"]]}\xe2\x80\xa8')
    # Escapes.
    for text in [rb'"\u0041"', rb'"\u00e9"', rb'"\u00E9"', rb'"\ud83d\ude00"', rb'"\uD83D\uDE00"', rb'"\ud800"',
                 rb'"\udc00"', rb'"\ude00\ud83d"', rb'"\ud83d\u0041"', rb'"x\ud83d"', rb'"\ud83d\ud83d\ude00"',
                 rb'"\u0000"', rb'"\/\b\f\n\r\t\"\\"', rb'"\x41"', rb"'a'", b'"\\\'"', rb'"\u12"', rb'"\U0041"',
                 rb'"\u004G"', rb'"\uffff"', rb'"\ufeff"', rb'"\u2028"']:
        add(tsw(text, b'["A"]'))
    add(b'{"fn": "title_starts_with", "args": [["\\ud800"], []]}')
    add(b'{"fn": "title_starts_with", "args": [{"\\ud800": 1}, []]}')
    add(b'{"fn": "title_starts_with", "args": [{"\\ud800": 1, "\\ud800": 2}, []]}')
    # Keys: compared as decoded texts, at every depth.
    add(b'{"\\u0066n": "title_starts_with", "args": ["Bump", ["Bump"]]}')
    add(b'{"fn": "title\\u005fstarts_with", "\\u0061rgs": ["Bump", ["Bump"]], "n\\u006fte": "x"}')
    add(b'{"fn": "title_starts_with", "\\u0066n": "title_starts_with", "args": []}')
    add(b'{"fn": "title_starts_with", "args": [{"a": 1, "\\u0061": 2}, []]}')
    add(b'{"fn": "title_starts_with", "args": [{"a": {"b": 1, "b": 2}}, []]}')
    add(b'{"fn": "title_starts_with", "args": [{"a": 1, "A": 2}, []]}')
    add(b'{"fn": "title_starts_with", "args": [{"\\ud83d\\ude00": 1, "\xf0\x9f\x98\x80": 2}, []]}')
    add(b'{"fn": "title_starts_with", "args": [{"\\u00e9": 1, "e\\u0301": 2}, []]}')
    # Numbers: the archive's rule (D51) outside a rank.
    for number in [b"1", b"-0", b"0", b"999999999999999999", b"-999999999999999999", b"1000000000000000000",
                   b"-1000000000000000000", b"1.0", b"1.5", b"5.0", b"1e2", b"1E2", b"-1e-5", b"1e+2", b"0e0",
                   b"-0.0", b"01", b"-01", b"00", b"-", b"1.", b".5", b"+1", b"1e", b"1e+", b"0x10", b"NaN",
                   b"-NaN", b"Infinity", b"-Infinity", b"+Infinity", b"infinity", b"nan", b"1_000", b"\xd9\xa3"]:
        add(tsw(number))
    for literal in [b"true", b"false", b"null", b"True", b"nul", b"truex", b"[]", b"{}"]:
        add(tsw(literal))
    # The rank exception: rank_document only, at args[0].items[*].rank only, finite only. A call
    # Python takes is not in this build (a fault for Lean); one it refuses is a bad line for both.
    for rank in [b"1.5", b"-1.5", b"1e18", b"1000000000000000000", b"1000000000000000000.0", b"3",
                 b"1e308", b"1e309", b"1e400", b"-1e400", b"1e-400", b"1.7976931348623157e308",
                 b"1.797693134862315808e308", T.encode(), str(THRESHOLD - 1).encode(), b"NaN", b"Infinity",
                 b"-Infinity", b"1e99999999999999999999", b"0e99999999999999999999", b"1e-99999999999999999999",
                 b"1" + b"0" * 4999, b"1" * 5000 + b"e-4692", b"01.5", b"1.", b'"1.5"', b"null"]:
        add(rank_doc(rank))
    add(b'{"fn": "rank\\u005fdocument", "args": [{"\\u0069tems": [{"r\\u0061nk": 1.5}]}, {}]}')
    add(b'{"fn": "rank_document", "\\u0061rgs": [{"items": [{"rank": 1e400}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5}, {"rank": 2.5}, 7, [1.5]]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5, "score": 1.5}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"rank": 1.5, "items": []}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5}]}, {"items": [{"rank": 1.5}]}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"x": {"rank": 1.5}}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": {"rank": 1.5}}, {}]}')
    add(b'{"fn": "rank_document", "args": [[{"items": [{"rank": 1.5}]}], {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": [1.5]}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5}]}], "note": 1.5}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5}]}], "extra": 1}')
    add(b'{"fn": "news_document", "args": [{"items": [{"rank": 1.5}]}, null]}')
    add(b'{"fn": "rank_documents", "args": [{"items": [{"rank": 1.5}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5, "rank": 1.5}]}, {}]}')
    add(b'{"fn": "rank_document", "args": [{"items": [{"rank": 1.5, "title": "\\ud800"}]}, {}]}')
    # Depth: the line's own object is 1; more than 20 is a bad line, however deep.
    for depth in (19, 20, 21):
        add(b'{"fn": "title_starts_with", "args": [' + b"[" * (depth - 2) + b"]" * (depth - 2) + b", []]}")
    add(b'{"fn": "title_starts_with", "args": [' + b'{"a": ' * 18 + b"1" + b"}" * 18 + b", []]}")
    add(b'{"fn": "title_starts_with", "args": [' + b'{"a": ' * 19 + b"1" + b"}" * 19 + b", []]}")
    add(b"[" * 5000 + b"]" * 5000)  # past Python's recursion limit; NewsTest/Units.lean tries 100,000
    add(b'{"a": ' * 5000 + b"1" + b"}" * 5000)
    add(b"[" * 5000)
    # Shapes.
    for line in [b"", b" ", b"\r", b"1", b'"x"', b"null", b"[]", b"{}", b'{"fn": "title_starts_with"}',
                 b'{"args": []}', b'{"fn": null, "args": []}', b'{"fn": "title_starts_with", "args": null}',
                 b'{"fn": "title_starts_with", "args": {}}', b'{"fn": "title_starts_with", "args": "x"}',
                 b'{"fn": "title_starts_with", "args": [], "note": null}',
                 b'{"fn": "title_starts_with", "args": [], "note": 5}',
                 b'{"fn": "title_starts_with", "args": [], "note": "fine"}',
                 b'{"fn": "title_starts_with", "args": [], "Note": "x"}',
                 b'{"fn": "title_starts_with", "args": [], "extra": 1}',
                 b'{"fn": "title_starts_with", "args": []} {}', b'{"fn": "title_starts_with", "args": []},',
                 b'{"fn": "title_starts_with", "args": [],}', b'{"fn": "title_starts_with", "args": [1,]}',
                 b'{"fn" "title_starts_with", "args": []}', b'{fn: "title_starts_with", "args": []}',
                 b"{'fn': 'title_starts_with', 'args': []}", b'{"fn": "title_starts_with", "args": []',
                 b'{"fn": "title_starts_with", "args": [}', b'{"fn": "title_starts_with", "args": ["x", []]}}']:
        add(line)
    # Names: compared exactly; one of the 20 that this build lacks is a fault for Lean.
    for name in ["no_such_function", "Title_starts_with", "title_starts_with ", " title_starts_with", "",
                 "title-starts-with", "TITLE_STARTS_WITH", "normalize_url", "make_id", "accept_matches",
                 "parse_iso", "item_matches"]:
        add(call(name, "x", ["x"]))
    # title_starts_with's arguments and rules.
    for args in [[], ["x"], ["x", ["x"], 1], [1, ["x"]], [None, ["x"]], [True, ["x"]], [["x"], ["x"]],
                 ["x", "x"], ["x", None], ["x", [1]], ["x", [None]], ["x", [""]], ["x", ["x", ""]],
                 ["x", [["x"]]], ["x", []], ["", []], ["", ["x"]], ["", ["#"]]]:
        add(call("title_starts_with", *args))
    for text, phrases in [
            ("Bump", ["bump"]), ("BUMP it", ["bump"]), ("Bumped", ["Bump"]), ("Bump_x", ["Bump"]),
            ("Bump-x", ["Bump"]), ("Bump\u00e9", ["Bump"]), ("Bump\u0661", ["Bump"]), ("Bump\uff10", ["Bump"]),
            ("Bump\u212a", ["Bump"]), ("bump", ["BUMP"]), ("\u212aelvin", ["kelvin"]), ("kelvin", ["\u212aelvin"]),
            ("\u00dcber", ["\u00fcber"]), ("\u00fcber", ["\u00fcber"]), ("\u0130stanbul", ["istanbul"]),
            ("stra\u00dfe", ["STRASSE"]), ("\u01c5x", ["\u01c4x"]), ("v12", ["v#"]), ("v12x", ["v#"]),
            ("v12_", ["v#"]), ("v12.", ["v#"]), ("v\u0661", ["v#"]), ("v\uff11", ["v#"]), ("v", ["v#"]),
            ("v1a", ["v#a"]), ("v12a", ["v#a"]), ("v1 a", ["v# a"]), ("1", ["#"]), ("", ["#"]),
            ("12", ["##"]), ("12", ["#1"]), ("##", ["##"]), ("#", ["#"]), ("Re: x", ["Re:"]),
            ("Re:x", ["Re:"]), ("a--b", ["a-"]), ("a-b", ["a-"]), ("a b", ["a "]), ("ab", ["a "]),
            ("x", ["y", "x"]), ("x", ["y", "z"]), ("Lean 4 challenge 12: sums", ["Lean 4 challenge #"]),
            ("Merge  pull request", ["Merge pull request"]), ("\U0001f600 x", ["\U0001f600"]),
            ("\U0001f600x", ["\U0001f600"]), ("a\u2028b", ["a"]), ("a\rb", ["a"]), ("a\u0000", ["a"]),
            ("\u0000", ["\u0000"]), ("e\u0301", ["\u00e9"]), ("_x", ["_"]), ("__", ["_"]), ("9", ["9"]),
            ("99", ["9"]), ("[bot] x", ["[bot]"]), ("[bot]x", ["[bot]"]),
            # Non-ASCII letters whose case is ASCII: they match only themselves.
            ("\u0131", ["I"]), ("\u017f", ["S"]), ("I", ["\u0131"]), ("S", ["\u017f"]),
            ("\u0131x", ["ix"]), ("\u017ftop", ["Stop"]), ("a#", ["a"]), ("0#", ["#"])]:
        add(call("title_starts_with", text, phrases))
    return lines


def driver_line_pairs() -> list[str]:
    out = []
    for line in driver_lines():
        assert b"\n" not in line, line
        out.append(f"{line.hex()}\t{dumps(answer(line))}")
    return out


FILES = {
    "line-writer.txt": writer_lines,
    "rank-finite.txt": rank_lines,
    "driver-lines.txt": driver_line_pairs,
}


def contents() -> dict[str, bytes]:
    return {name: "".join(line + "\n" for line in make()).encode("ascii") for name, make in FILES.items()}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python lean/scripts/goldens.py [--check]", file=sys.stderr)
        return 2
    stale = []
    for name, data in contents().items():
        path = OUT / name
        if argv:
            if not path.exists() or path.read_bytes() != data:
                stale.append(name)
        else:
            OUT.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    if stale:
        print(f"stale: {', '.join(stale)} (run python lean/scripts/goldens.py)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Write the Lean tests' goldens from Python, the oracle (D59):

    python lean/scripts/goldens.py [--check]

- tests/fixtures/lean/line-writer.txt: `name<TAB>line`, each value of WRITER as the driver writes an
  answer line (`news.eval.dumps`). NewsTest/Units.lean builds the same values by hand, by name, so
  the writer is tested apart from the reader.
- tests/fixtures/lean/rank-finite.txt: `lexeme<TAB>1|0`, whether `float(lexeme)` is finite, for
  lexemes on both sides of 2**1024 - 2**970 in many spellings (the `rank` exception, S4).
- tests/fixtures/lean/driver-lines.txt: `hex<TAB>answer`, a line's bytes in hex and
  `news.eval.answer`'s line for it: raw bytes the hand-written fixtures never hold (invalid UTF-8, a
  byte-order mark, NUL, `\\r`, U+2028), every rule of `bad_line`, names, and title starts.
- tests/fixtures/lean/driver-values.txt: `number<TAB>args`, the arguments `news.eval.read_call`
  reads from that line of driver-lines.txt, written back as an answer line would hold them: every
  line it takes, so every rank it turns into a float.
- tests/fixtures/lean/json-writers.txt: `name<TAB>line<TAB>data<TAB>cache`, each value of WRITER and
  of SHAPES as the three JSON writers write it: the driver's line (`refused` where `news.eval.dumps`
  raises), and in hex `store.dump_json`'s text and that of the write of `http_cache.json` in
  news/run.py. NewsTest/Json.lean builds the same values by hand, by name.
- tests/fixtures/lean/http-cache-state.json and http-cache.json: a made-up `http_cache.json` with its
  keys in the order they were added, as `dump_json` writes it, and as news/run.py writes it.
- tests/fixtures/lean/float-repr.txt: `bits<TAB>repr`, a double's bits in hex and Python's `repr`.
- tests/fixtures/lean/float-read.txt: `lexeme<TAB>bits`, a JSON number and the double `float` reads.
- tests/fixtures/lean/published-numbers.txt: `lexeme<TAB>line`, a JSON number as `json.loads` reads it,
  written back by `news.eval.dumps`; `refused` for one no data file can hold: more digits than Python
  converts, or past a double's range.

Each file's lines are the same on Python 3.10 and 3.12 (no Unicode table is involved); they were
written with Python 3.12, through generated_files.py: never through a link, never half a file.
`--check` writes nothing and exits 1 if a file differs or is not a file (the test suite compares
them too).
"""

from __future__ import annotations

import json
import math
import random
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news.eval import Refusal, answer, dumps, read_call  # noqa: E402
from news.store import dump_json  # noqa: E402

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
    return [f"{name}\t{dumps(value)}" for name, value in WRITER]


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


def driver_values() -> list[str]:
    out = []
    for number, line in enumerate(driver_lines(), 1):
        try:
            _, args = read_call(line)
        except Refusal:
            continue
        out.append(f"{number}\t{dumps(args)}")
    return out


# ---------- the data-file and cache writers ----------

NAN, INFINITY = float("nan"), float("inf")

SHAPES: list[tuple[str, object]] = [
    ("double_zero", 0.0),
    ("double_negative_zero", -0.0),
    ("double_whole", 7.0),
    ("double_small", 1.2e-05),
    ("double_rank", 20810.716021),
    ("double_large", 1e16),
    ("double_nested", [0.5, {"rank": -1.5, "n": 3}]),
    ("nan", NAN),
    ("infinities", [INFINITY, -INFINITY]),
    ("nan_nested", {"a": [{"b": NAN}]}),
    ("containers", {"a": [], "b": {}, "c": [[], {}, [[]], [{}], {"x": {}, "y": []}],
                    "d": [1, [2, [3, 4]], {"k": [5, {"l": None}]}], "e": {"f": {"g": {"h": True}}}}),
    ("array_of_one", [[[1]]]),
    ("texts_raw", ["\x7f", "\x80\x9f\u00a0", "\u2028\u2029", "\ufeff\uffff", "\U0001f600", "\x1f \b\f\n\r\t\"\\/"]),
    # Code points against UTF-16, where U+10000 is D800 DC00 and comes before U+E000 and U+FFFF.
    ("keys_code_points", {"\U00010000": 1, "\uffff": 2, "\ue000": 3, "\ud7ff": 4, "\U0010ffff": 5, "z": 6,
                          "\x7f": 7, "\u00e9": 8, "e\u0301": 9, "e": 10, "Z": 11, "": 12, "a b": 13, "a": 14,
                          "ab": 15, "10": 16, "9": 17, "\u2028": 18, "\n": 19, '"': 20}),
    ("keys_at_depth", {"b": {"d": 1, "c": {"f": 2, "e": [{"h": 3, "g": {"j": 4, "i": 5}}]}},
                       "a": [[{"l": 6, "k": 7}], {"n": 8, "m": 9}]}),
]


def cache_text(cache: object) -> str:
    """`http_cache.json`, as news/run.py writes it (tests/test_lean_json.py checks that it does)."""
    return json.dumps(cache, indent=1, sort_keys=True) + "\n"


def shape_lines() -> list[str]:
    out = []
    for name, value in WRITER + SHAPES:
        try:
            line = dumps(value)
        except ValueError:
            line = "refused"
        texts = [text.encode("utf-8").hex() for text in (dump_json(value), cache_text(value))]
        out.append("\t".join([name, line, *texts]))
    return out


# Made up, in the shape news/net.py and news/fetch.py give the cache: no real source, link or tag.
HTTP_CACHE = {
    "version": 1,
    "validators": {
        "https://example.org/z.xml": {"last_modified": "Mon, 14 Dec 2026 08:00:00 GMT", "etag": 'W/"5f-\u00e9"'},
        "https://example.org/\U0001d53d/feed": {"etag": '"astral"'},
        "https://example.org/\ufb01/feed": {"etag": '"bmp"', "last_modified": None},
        "https://example.org/a.xml?b=1&a=2": {},
        "https://example.org/\u00e9t\u00e9": {"last_modified": "a\u2028b\x7f\\"},
    },
    "sources": {
        "zeta-blog": {"watched_since": "2026-12-01T00:00:00Z", "last_fetch": "2026-12-22T03:17:00Z"},
        "alpha": {"last_post": None, "last_fetch": "2026-12-22T03:17:01Z"},
        "Alpha": {"watched_since": "2026-11-30T09:00:00Z", "last_post": "2026-12-21T10:00:00Z", "notes": [
            {"b": [], "a": {}}, "\u4e2d\u6587", 3]},
    },
    "a_text": "\u00e9lan \U0001f600",
}


# ---------- doubles ----------

def bits_of(x: float) -> int:
    return struct.unpack(">Q", struct.pack(">d", x))[0]


def double_of(bits: int) -> float:
    return struct.unpack(">d", struct.pack(">Q", bits))[0]


def near(x: float, n: int) -> list[float]:
    """The doubles up to `n` places before and after a positive `x`."""
    return [double_of(bits_of(x) + i) for i in range(-n, n + 1)]


def halfway_reprs() -> list[float]:
    """Doubles exactly halfway between the two shortest decimals that read back as them, such as
    1125899906842624.25 between ...624.2 and ...624.3: the even last digit is taken."""
    places = [(20, 11), (21, 11), (23, 10), (24, 10), (26, 9), (27, 9), (29, 8), (30, 8), (31, 8), (33, 7),
              (34, 7), (36, 6), (37, 6), (39, 5), (40, 5), (41, 5), (43, 4), (44, 4), (46, 3), (47, 3), (49, 2), (50, 2)]
    return [2.0 ** k + j / 2 ** n for k, n in places for j in (1, 3)]


def doubles() -> list[float]:
    r = random.Random(61)
    out = [
        # Decision 7's cases: how `rank` and the times of meta.json look.
        0.0, -0.0, 1.0, -1.0, 7.0, 20810.0, 1.2e-05, -1.2e-05, 1e-06, 5e-06, 0.5, -0.5, 0.1, 0.3, 0.1 + 0.2, 2.675,
        20818.511404, 20810.716021, -20810.716021, 27.0, 3.9, 123456789012.0, 1e15, 1e21, 1e22, 1e23, 9.5367431640625e-07,
        math.pi, 1 / 3, 2 / 3, 1.7976931348623157e308, 2.2250738585072014e-308, 2.225073858507201e-308, 5e-324,
    ]
    out += [round(r.uniform(-30000, 30000), 6) for _ in range(300)]
    out += [round(r.uniform(-0.001, 0.001), 6) for _ in range(60)]
    # Where the exponent form starts and ends, and where whole numbers leave gaps.
    for x in (1e-4, 1e-5, 0.001, 1e15, 1e16, 1e17, 2.0 ** 53, 2.0 ** 63, 2.0 ** 64):
        out += near(x, 6)
    # Every power of two: the neighbour below is half as far as the one above.
    out += [math.ldexp(1.0, k) for k in range(-1074, 1024)]
    # Every power of ten, and the ties between two shortest decimals.
    out += [float(f"1e{k}") for k in range(-323, 309)]
    out += halfway_reprs()
    # Subnormals, and the first normal doubles.
    out += [double_of(b) for b in range(1, 41)]
    out += [double_of(r.randrange(1, 1 << 52)) for _ in range(200)]
    out += near(2.0 ** -1022, 5)
    out += [double_of(bits_of(sys.float_info.max) - i) for i in range(5)]
    # Any bits at all.
    drawn = [double_of(r.getrandbits(64)) for _ in range(5000)]
    return out + [x for x in drawn if math.isfinite(x)]


def repr_lines() -> list[str]:
    lines = [f"{bits_of(x):016x}\t{x!r}" for x in doubles()]
    return list(dict.fromkeys(lines))  # each double once, in this order


def halfway_after(x: float) -> tuple[int, int]:
    """The point halfway between a finite `x` >= 0 and the next double, exactly: (d, e), d x 10**e."""
    bits = bits_of(x)
    field, fraction = bits >> 52, bits % (1 << 52)
    m, e = (fraction, -1074) if field == 0 else (fraction + (1 << 52), field - 1075)
    d, e = 2 * m + 1, e - 1  # (m + 1/2) x 2**e
    return (d << e, 0) if e >= 0 else (d * 5 ** -e, e)


def read_lexemes() -> list[str]:
    r = random.Random(62)
    out = [
        # Spellings.
        "0.0", "-0.0", "0e0", "-0e5", "0.000e-5", "0E99999999999999999999", "1.0", "1.50", "1e0", "1E0", "1e+0", "1e-0",
        "1e007", "1E-007", "12.5e1", "0.00125e4", "1250e-2", "125000000000000000000000e-22", "-1.5e-3", "100000.0e-5",
        "1000000000000000000", "1000000000000000000.0", "1e18", "123456789012345678901234567890",
        # Halfway points, spelled short: a tie goes to the double whose last bit is 0.
        "1e23", "-1e23", "8.5e22", "9007199254740993.0", "9007199254740995.0", "9007199254740993e0", "4503599627370497.5",
        "4503599627370498.5", "36028797018963970.0", "36028797018963972.0",
        "9007199254740993.00000000000000000000000000000001", "9007199254740992.99999999999999999999999999999999",
        # The least double, and half of it.
        "5e-324", "4.9406564584124654e-324", "3e-324", "2e-324", "2.4703282292062327e-324", "2.4703282292062328e-324",
        "7.4109846876186981e-324", "7.4109846876186982e-324", "1e-323", "1e-324", "1e-325", "1e-400", "-1e-400",
        "2.2250738585072011e-308", "2.2250738585072012e-308", "2.2250738585072014e-308",
        # The largest, and what rounds past it.
        "1.7976931348623157e308", "1.7976931348623158e308", "1.7976931348623159e308", "-1.7976931348623159e308",
        "1.797693134862315807e308", "1.797693134862315808e308", "1e308", "1e309", "-1e309",
        T, "-" + T, T + ".0", str(THRESHOLD - 1), str(THRESHOLD - 1) + "." + "9" * 900, "0." + T + "e309",
        # Exponents and lengths past any double, which decide the result alone.
        "1e99999999999999999999", "-1e99999999999999999999", "1e-99999999999999999999", "-1e-99999999999999999999",
        "0e-99999999999999999999", "0." + "0" * 1000 + "1e1001", "1" + "0" * 1000 + "e-1000", "1" * 1000 + "e-999",
        "0." + "0" * 1000 + "1", "1" + "0" * 1000,
    ]
    # Around exact halfway points: the point itself (a tie), with zeros after it past the digits
    # Lean keeps (still a tie), with a 1 after those (above it), and just below it.
    points = [0.0, double_of(1), double_of(2), double_of(6), double_of((1 << 52) - 1), double_of(1 << 52), 2.0 ** -1021,
              double_of(bits_of(2.0 ** -1021) - 1), 1e-300, 1.0, double_of(bits_of(1.0) - 1), 0.1, 20810.716021,
              2.0 ** 52, 2.0 ** 60, 1e300]
    points += [abs(double_of(r.getrandbits(63) % bits_of(math.inf))) for _ in range(4)]
    for x in points:
        d, e = halfway_after(x)
        for digits, power in [(d, e), (d * 10 ** 900, e - 900), (d * 10 ** 900 + 1, e - 900), (d * 10 + 1, e - 1),
                              (d * 10 - 1, e - 1), (d * 10 ** 900 - 1, e - 900)]:
            out.append(f"{r.choice(['', '-'])}{digits}e{power}")
    # A tie, or not, at the last digit Lean keeps (800) and the first it leaves out.
    d, e = halfway_after(1.0)
    for zeros in (798, 799, 800, 801):
        k = zeros - len(str(d))
        out += [f"{d}{'0' * k}1e{e - k - 1}", f"{d}{'0' * k}01e{e - k - 2}", f"{d}{'0' * k}0e{e - k - 1}"]
    # Ordinary numbers, of more digits and exponents than `repr` writes.
    for _ in range(300):
        digits = str(r.randrange(10 ** r.randrange(1, 40)))
        out.append(f"{digits[0]}.{digits[1:] or '0'}e{r.randrange(-330, 310)}")
        out.append(f"{r.randrange(10 ** r.randrange(1, 20))}.{r.randrange(10 ** 9)}")
    return out


def read_lines() -> list[str]:
    return [f"{lexeme}\t{bits_of(float(lexeme)):016x}" for lexeme in read_lexemes()]


# ---------- the numbers of news.json, hidden.json and meta.json ----------

PUBLISHED = [
    # Whole numbers stay whole, `-0` as 0, up to the 4,300 digits Python converts; the sign is not one.
    "0", "-0", "7", "-7", "999999999999999999", "-999999999999999999", "1000000000000000000", "-1000000000000000000",
    "9007199254740993", "18446744073709551616", "1" + "0" * 24, "123456789" * 40, "-" + "123456789" * 40,
    "9" * 4299, "9" * 4300, "-" + "9" * 4300, "1" + "0" * 4299,
    "1" + "0" * 4300, "-1" + "0" * 4300, "9" * 4301, "7" * 5000,
    # A fraction or an exponent makes a double, however whole its value; `-0.0` keeps its sign.
    "0.0", "-0.0", "-0e0", "7.0", "1e2", "1E2", "1e18", "1000000000000000000.0", "20810.716021", "1.2e-05",
    "0.1000000000000000055", "1e-400", "-1e-400", "1.7976931348623157e308", "1" * 4301 + "e-4300", "0." + "0" * 4400 + "1",
    # What no double holds.
    "1e400", "-1e400", "1.7976931348623159e308", "1e99999999999999999999", "NaN", "Infinity", "-Infinity",
]


def published_lines() -> list[str]:
    out = []
    for lexeme in PUBLISHED:
        try:
            line = dumps(json.loads(lexeme))
        except ValueError:
            line = "refused"
        out.append(f"{lexeme}\t{line}")
    return out


FILES = {
    "line-writer.txt": writer_lines,
    "rank-finite.txt": rank_lines,
    "driver-lines.txt": driver_line_pairs,
    "driver-values.txt": driver_values,
    "json-writers.txt": shape_lines,
    "float-repr.txt": repr_lines,
    "float-read.txt": read_lines,
    "published-numbers.txt": published_lines,
}
TEXTS = {
    "http-cache-state.json": lambda: dump_json(HTTP_CACHE),
    "http-cache.json": lambda: cache_text(HTTP_CACHE),
}


def contents() -> dict[str, bytes]:
    out = {name: "".join(line + "\n" for line in make()).encode("ascii") for name, make in FILES.items()}
    out.update((name, make().encode("utf-8")) for name, make in TEXTS.items())
    return out


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python lean/scripts/goldens.py [--check]", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # text_goldens.py's are there too
    if remove:
        print(f"goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"goldens: missing or stale: {', '.join(stale)} (run python lean/scripts/goldens.py)", file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

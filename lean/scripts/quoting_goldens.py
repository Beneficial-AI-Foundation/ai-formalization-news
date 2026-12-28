"""Write the golden of the Lean tests on quoting from Python, the oracle (D65):

    python lean/scripts/quoting_goldens.py [--check]

tests/fixtures/lean/quoting.txt has a line `NAME<TAB>ARGUMENTS<TAB>ANSWER` for each call of FUNCTIONS.
JSON would lose what these functions are about (two surrogates in a row read back as one character,
and `-0`, `1.00` and `1e400` as other numbers), so a value has a form of its own:

- a text is in double quotes, each code point from space to `~` as itself, and any other, as also `"`
  and `<`, as its number in hexadecimal: `"a<22><d83d><de00>"`;
- a number is as it is spelled in JSON, or `NaN`, `Infinity` or `-Infinity`; `null`, `true` and `false`;
- `[VALUE,VALUE]` and `{TEXT:VALUE,TEXT:VALUE}`, the keys in the order given, no space anywhere.

ARGUMENTS are such values with a space between them, and ANSWER is one (a text, or `null` for None). The
script makes its call from the ARGUMENTS it wrote, so Python and NewsTest/Quoting.lean read the same.

The file is the same on Python 3.10 and 3.12 (of Unicode it needs only which characters are white
space), but not under another limit on the digits of whole numbers than Python's own, 4,300: the script
then stops. `--check` writes nothing and exits 1 if the file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import json
import random
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news.fetch import json_text  # noqa: E402
from news.net import shown_url, without_userinfo  # noqa: E402
from news.util import clip, path_segment, plain, quoted, unwritable_text, writable  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"

FUNCTIONS: dict[str, Callable[..., str | None]] = {f.__name__: f for f in (
    quoted, plain, clip, path_segment, unwritable_text, writable, json_text, without_userinfo, shown_url)}

# ---------- values and their form ----------


class Number(str):
    """A number by its spelling."""


def form(value: Any) -> str:
    if isinstance(value, Number):
        return str(value)
    if isinstance(value, str):
        return '"' + "".join(c if " " <= c <= "~" and c not in '"<' else f"<{ord(c):x}>" for c in value) + '"'
    if isinstance(value, list):
        return "[" + ",".join(map(form, value)) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{form(k)}:{form(v)}" for k, v in value.items()) + "}"
    return {None: "null", True: "true", False: "false"}[value] if value is None or isinstance(value, bool) else str(value)


TOKEN = re.compile(r'"((?:[ !#-;=-~]|<[0-9a-f]+>)*)"|([-+.\w]+)|[][{}:, ]')


def number(spelling: str) -> int | float:
    """The number `json.loads` reads. It refuses a whole one of more than 4,300 digits, which code can
    still make: that one is put together from its parts."""
    if len(spelling) < 4300 or not re.fullmatch("-?[0-9]+", spelling):
        return json.loads(spelling)
    n = 0
    for start in range(0, len(spelling), 1000):
        part = spelling[start:start + 1000].lstrip("-")
        n = n * 10 ** len(part) + int(part)
    return -n if spelling[0] == "-" else n


def values(arguments: str) -> list[Any]:
    """The values ARGUMENTS holds, as Python has them."""
    tokens = list(TOKEN.finditer(arguments))
    assert "".join(t[0] for t in tokens) == arguments, arguments
    at = 0

    def value() -> Any:
        nonlocal at
        token = tokens[at]
        at += 1
        if token[1] is not None:
            return re.sub("<(.*?)>|(.)", lambda m: chr(int(m[1], 16)) if m[1] else m[2], token[1])
        if token[2]:
            words = {"null": None, "true": True, "false": False}
            return words[token[2]] if token[2] in words else number(token[2])
        out: Any = [] if token[0] == "[" else {}
        while tokens[at][0] not in "]}":
            at += tokens[at][0] == ","
            if isinstance(out, list):
                out.append(value())
            else:
                key = value()
                at += 1  # the colon
                assert key not in out, arguments
                out[key] = value()
        at += 1
        return out

    out = [value()]
    while at < len(tokens):
        at += 1  # the space
        out.append(value())
    return out


# ---------- the calls ----------

HIGH, LOW, PAIRED = "\ud83d", "\ude00", "\U0001f600"
KEYS_IN_ORDER = {"\U00010000": 1, "\uffff": 2, "\ue000": 3, "\udfff": 4, "\ud800\udc00": 5, "\ud800": 6, "\ud7ff": 7,
                 "ab": 8, "a": 9, "": 10, "Z": 11, "\u00e9": 12, "\ud83d\ude00": 13, "\U0001f600": 14, "a\ud800": 15}
C1 = "".join(map(chr, range(0x7F, 0xA1)))  # U+007F, the controls after it, and the first character after those
BORDERS = "".join(map(chr, [0x7E, 0x7F, 0x80, 0x9F, 0xA0, 0xFF, 0x2027, 0x2028, 0x2029, 0x202A, 0xD7FF, 0xD800, 0xDBFF,
                            0xDC00, 0xDFFF, 0xE000, 0xFEFF, 0xFFFF, 0x10000, 0x10FFFF]))
WHOLE_310 = "1" + "0" * 309
NUMBERS = list(map(Number, [
    "0", "-0", "7", "-7", "1000000000000000000000", "-0e0", "-0.0", "0.0", "0e5", "1.0", "1.00", "1e2", "1E2", "1e+2", "-1e-2",
    "1e15", "1e16", "1e22", "1e23", "0.0001", "0.00001", "1.5", "20810.716021", "5e-324", "1e-400", "-1e-400",
    WHOLE_310, "-" + WHOLE_310, WHOLE_310 + ".0", WHOLE_310 + "e0", "1.7976931348623157e308", "1.7976931348623159e308",
    "-1.7976931348623159e308", "1e400", "-1e400", "NaN", "Infinity", "-Infinity",
    "9" * 4300, "-" + "9" * 4300, "1" + "0" * 4300 + "e-4300"]))  # the last is 1.0: more digits, but no whole number
TOO_LONG = list(map(Number, ["1" + "0" * 4300, "-" + "9" * 4301]))  # json.dumps cannot write these

ESCAPED = r"a\u00e9\\n\n\\u0041\"" + "\u00e9" + PAIRED + HIGH + r"\\\ud800z"
ADDRESSES = [
    "https://user:pass@example.org/a?b=c#d", "http://a@b@c/d@e", "http://a/b@c", "http://a?b@c", "http://a#b@c", "http://@", "http://a@",
    "http://a\nb@c\n/d", "http://a\\b@c", "http://a:b@[::1]:80/", "http://u@http://v@w/", "http://u@h/http://v@w/",
    "HtTp://u@h", "h2+x.y-z://u@h", "1http://u@h", "+a://u@h", "h_t://u@h", "h\u00e9://u@h", " http://u@h", "xhttp//u@h", "://u@h",
    "http:/u@h", "http:u@h", "http//u@h", "a://u@h", "", "u@h", "@", "http://", "http://h", "\nhttp://u@h", "http://u\ud800@h",
    "http://u@h\ud800", "h\ud800://u@h", "http://\ud83d@\ude00/", "http://\u00e9:\U0001f600@h/\u00e9", "http://u\uff20h/@",
    "//u:p@h",
    # The first and last of each range a scheme may hold, and their neighbours outside it.
    "Az09aZ://u@h", "Za://u@h", "zA://u@h", "@a://u@h", "[a://u@h", "`a://u@h", "{a://u@h", "a@b://u@h", "a[b://u@h", "a`b://u@h",
    "a{b://u@h", "a/b://u@h", "a;b://u@h", "a,b://u@h", "0a://u@h", "9a://u@h", "-a://u@h", ".a://u@h"]
SPACES = ["", " ", "\t\n\x0b\x0c\r", "\x1c\x1d\x1e\x1f", "\x85", "\u00a0\u1680", "\u2000\u200a\u2028\u2029\u202f\u205f\u3000"]
NOT_SPACES = ["\x00", "\x1b", "\u200b", "\ufeff", "\u180e", HIGH, LOW]


def quoting_calls() -> Iterator[tuple[Any, ...]]:
    controls = "".join(map(chr, range(0x20)))
    for text in ["", "a", controls, "".join(map(chr, range(0x20, 0x7F))), "/\"\\", BORDERS, HIGH + LOW, LOW + HIGH, PAIRED,
                 C1, HIGH + HIGH + LOW, "\\u00e9", "\\\ud800", "a\u00e9" + PAIRED]:
        yield "quoted", text
        yield "plain", text
        yield "writable", text
        yield "path_segment", text
        yield "unwritable_text", text
        yield "json_text", text
    # Every limit: where a character does not fit, a later and shorter one is not taken.
    for text in ["ab\u00e9c\n" + PAIRED + "d", HIGH + LOW, PAIRED + "a", "\n\"\\ab", "\x7f\u2028\ud800\\b\u00e9a", "", ESCAPED]:
        for limit in range(max(len(quoted(text)), len(plain(text))) + 2):  # past the longest form
            yield "quoted", text, limit
            yield "plain", text, limit
            yield "clip", text, limit
    for limit in (60, 80):  # NAME_LIMIT, LINK_LIMIT
        for size in range(limit - 4, limit + 2):
            yield "quoted", "a" * size, limit
            yield "quoted", "a" * (size - 6) + "\u00e9", limit
            yield "quoted", "a" * (size - 12) + PAIRED, limit
    # Whole and unfinished escapes at the end, and backslashes in a row before a `u`.
    for text in [r"\u00e9", r"\\u00e9", r"\\\u00e9", r"ab\n", "ab\\", r"ab\u", r"ab\u00", r"\u\u\u", r"\u12\n4z", "\\\ud800u0041", r"\U00e9",
                 r"\uzzzz\\", "\u00e9" * 5, PAIRED * 5, (HIGH + LOW) * 3, HIGH * 2 + PAIRED]:
        for limit in range(len(text) + 2):
            yield "clip", text, limit
    for key in ["/", "a/b", "/a", "a/", "\n", "\"", "\\", "\ud800", "a/\ud800", "1", " ", *map(Number, ["0", "7", "10", "100000"])]:
        yield "path_segment", key


def value_calls() -> Iterator[tuple[Any, ...]]:
    bad = "\ud800"
    for args in [
            ([],), ({},), (None,), (True,), (Number("1"),), (bad, "a/b"), ("a", "a/b"), ([bad],), ([bad], "a"), (["a", "b", bad],),
            ([[], ["a", ["b", "c", bad]]],), ({"authors": ["a", bad]},), ({"authors": ["a", bad]}, "items/3"), ({"a": bad, "b": bad},),
            ([bad, {bad: bad}],), ({bad: bad},), ({bad: bad}, "a"), ({"a": {bad: "b"}},), ({"a": bad, bad: "b"},), ({bad: "b", "a": bad},),
            ({"": bad},), ({"": {"": bad}},), ({"a/b": bad}, "c"), ({"\n\"\\\u00e9": bad},), ({"a": None, "b": Number("1"), "c": True, "d": bad},),
            ({HIGH + LOW: 1},), ({PAIRED: [HIGH + LOW]},), ({PAIRED: PAIRED},), ({"a" * 80: bad},), ({"a" * 80 + bad: "b"},),
            ({"a" * 51 + bad + "b": "b"},), ({"a" * 52 + bad: "b"},), ({"a" * 53 + bad: "b"}, "c"), ([["a"] * 11 + [bad]],)]:
        yield "unwritable_text", *args
    for number in NUMBERS + TOO_LONG:
        yield "json_text", number
        yield "json_text", {"b": [number], "a": "x"}
    for number in NUMBERS:
        yield "quoted", number
        yield "quoted", [number, {"a": number}]
    for value in [None, True, False, [], {}, [[]], [{}], {"a": []}, [None, True, False], [1, [2, [3]], {"b": 4, "a": {"d": 5, "c": [6, 7]}}],
                  KEYS_IN_ORDER, dict(reversed(KEYS_IN_ORDER.items())), {HIGH + LOW: 1, PAIRED: 2}, {PAIRED: 1, HIGH + LOW: 2},
                  {"\n": "\u00e9", "\"": bad, "b": {"\u00e9": 1, "e": [{"z": 1, "y": 2}]}}, ["a, b: c", ","],
                  [Number("NaN"), 1], [Number("1"), {"a": [Number("1e400")]}]]:
        yield "json_text", value
        yield "quoted", value
        yield "quoted", value, 5  # a limit is for a text only


def address_calls() -> Iterator[tuple[Any, ...]]:
    for url in ADDRESSES:
        yield "without_userinfo", url
        yield "shown_url", url
    for space in SPACES + NOT_SPACES:
        for url in ("http://u@h/", "a b"):
            yield "shown_url", space + url + space
            yield "shown_url", url + space, 5
            yield "shown_url", space + url, 5
    for size in range(290, 296):  # ERROR_LIMIT, after the user name has gone
        yield "shown_url", " http://user@" + "a" * size + " "
        yield "shown_url", "http://user@" + "a" * size + r"\u00e9"
    for room in range(24):
        yield "shown_url", " http://u:p@h/\\u00e9\\n" + HIGH + PAIRED + "\u00e9", room


# The awkward pieces: whatever a rule takes for a mark of its own, and what looks like one.
PIECES = [HIGH, LOW, "\ud800", "\udfff", HIGH + LOW, LOW + HIGH, PAIRED, "\U0010ffff", "\ue000", "\\", "\\\\", "\\u", "\\n", "\\ud800", "u",
          "u00", "\x00", "\n", "\x1f", "\x7f", "\x80", "\x9f", "\u2028", "\"", "<", ">", "/", "@", "?", "#", ":", "://", "a", "b", "7", " ", "\u00a0",
          "\u00e9", "\u4e2d", "~"]


def random_text(r: random.Random, most: int = 10) -> str:
    return "".join(r.choice(PIECES) for _ in range(r.randrange(most + 1)))


def random_address(r: random.Random) -> str:
    parts = [r.choice(["", "", " ", "\n", "\u3000"]), r.choice(["http", "https", "h+t.p-2", "2http", "h\u00e9", ""]),
             r.choice(["://", "://", "://", ":/", "//"]), random_text(r, 3), r.choice(["@", "@", ""]), random_text(r, 3),
             r.choice(["/", "?", "#", "@", ""]), random_text(r, 4), r.choice(["", "", " ", "\x85"])]
    return "".join(parts)


def random_number(r: random.Random) -> Number:
    if r.random() < 0.5:
        return r.choice(NUMBERS[:-11])  # the finite ones of at most 310 digits
    whole = r.choice(["", "-"]) + str(r.randrange(10 ** r.choice([1, 2, 18, 40])))
    return Number(whole + r.choice(["", "", "." + str(r.randrange(1000)), "e" + str(r.randrange(-330, 311)), "E+0", ".50e-3"]))


def random_value(r: random.Random, depth: int = 3) -> Any:
    kind = r.random()
    if depth == 0 or kind < 0.5:
        return r.choice([None, True, False]) if kind < 0.05 else random_number(r) if kind < 0.2 else random_text(r, 3)
    if kind < 0.75:
        return [random_value(r, depth - 1) for _ in range(r.randrange(5))]
    return {random_text(r, 2): random_value(r, depth - 1) for _ in range(r.randrange(6))}


def random_calls(r: random.Random, rounds: int) -> Iterator[tuple[Any, ...]]:
    for _ in range(rounds):
        text, value, url = random_text(r), random_value(r), random_address(r)
        yield "quoted", text
        yield "quoted", text, r.randrange(70)
        yield "quoted", value
        yield "plain", text
        yield "plain", text, r.randrange(40)
        yield "clip", text, r.randrange(20)
        yield "path_segment", random_text(r, 3)
        yield "unwritable_text", value
        yield "unwritable_text", value, r.choice(["", "a", "items/3", "\u00e9"])
        yield "writable", text
        yield "json_text", value
        yield "without_userinfo", url
        yield "shown_url", url
        yield "shown_url", url, r.randrange(25)


def line(name: str, *args: Any) -> str:
    arguments = " ".join(map(form, args))
    return f"{name}\t{arguments}\t{form(FUNCTIONS[name](*values(arguments)))}"


def lines() -> list[str]:
    calls = [*quoting_calls(), *value_calls(), *address_calls(), *random_calls(random.Random(65), 60)]
    return list(dict.fromkeys(line(*call) for call in calls))  # each once, in this order


def contents() -> dict[str, bytes]:
    return {"quoting.txt": "".join(text + "\n" for text in lines()).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python lean/scripts/quoting_goldens.py [--check]", file=sys.stderr)
        return 2
    if getattr(sys, "get_int_max_str_digits", lambda: None)() != 4300:
        print("quoting_goldens: Python must have its own limit on the digits of whole numbers, 4300 "
              "(PYTHONINTMAXSTRDIGITS and -X int_max_str_digits change it)", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)
    if remove:
        print(f"quoting_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"quoting_goldens: missing or stale: {', '.join(stale)} (run python lean/scripts/quoting_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

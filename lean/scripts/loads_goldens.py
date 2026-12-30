"""Write the golden of the Lean tests on the JSON of replies from Python, the oracle (D71):

    python3.12 lean/scripts/loads_goldens.py [--check]

tests/fixtures/lean/loads.txt has a line `ENTRY<TAB>RULES<TAB>BYTES<TAB>ANSWER` for each text that is read.

- ENTRY is how Python gets it: `bytes` (a reply), `text` (a `str`), or `file` (`Path.read_text` in UTF-8).
- RULES is how `json.loads` is called, by the names of READS.
- BYTES is the text in hexadecimal, in parts with a space between them, or `-` when it is empty. `5b*10100` is
  a part that comes 10,100 times. For `text` it is UTF-8 in which half a surrogate pair is its three bytes.
- ANSWER is the value in the form of quoting.txt (quoting_goldens.py says how), its numbers as they were
  spelled; or `refused` for a ValueError, or `too_deep` for a RecursionError.

Python is asked twice: as `news/` calls it, for whether it reads the text, and with hooks that keep each number's
spelling, for the value. The first is needed since such hooks also lift the limit on digits.

The rows are the texts of D71's rules with their neighbours, each encoding with and without its mark, texts cut
short, bad sequences, every text of up to three awkward bytes, and random texts from a fixed seed. No row is
nested about as deep as Python goes, since that moves with the caller; some are far deeper.

Python 3.12 only, which the hourly job runs, and only with its own limit on the digits of whole numbers, 4,300.
`--check` writes nothing and exits 1 if the file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import io
import itertools
import json
import random
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import pydantic_core

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news.dedup import make_id  # noqa: E402
from news.record import _strict_json  # noqa: E402
from news.store import _no_repeated_keys  # noqa: E402
from news.util import bounded_int, make_item  # noqa: E402
from quoting_goldens import Number, form  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"

# ---------- what Python gives ----------


def _refuse_halves(*values: Any) -> None:
    """A ValueError when one of `values`, or a text in the lists among them, holds half a surrogate pair. An object is
    passed over: its pairs were searched when it closed. There is no recursion, which would call a text too deep
    that `json.loads` reads."""
    left = list(values)
    while left:
        value = left.pop()
        if isinstance(value, str):
            value.encode("utf-8")
        elif isinstance(value, list):
            left += value


def _pairs_without_halves(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """An object's pairs come here before one replaces another, so what is replaced is searched too."""
    _refuse_halves(*itertools.chain.from_iterable(pairs))
    return dict(pairs)


def _without_halves(text: str | bytes) -> Any:
    """`json.loads`, and then a refusal of halves, which no caller has. Where a text is refused for a half and is too
    deep as well, this says `too_deep`, whichever comes first: no such text may be a row."""
    value = json.loads(text, object_pairs_hook=_pairs_without_halves)
    _refuse_halves(value)
    return value


def _pydantic(text: str) -> Any:
    try:
        return pydantic_core.from_json(text, allow_inf_nan=True)
    except TypeError:  # what it raises for a `str` that holds a half; `model_validate_json` raises a ValueError
        _refuse_halves(text)
        raise


# RULES, by the names Lean's tests know: the call, and the hooks that keep more than a number's spelling.
READS: dict[str, tuple[Callable[[Any], Any], dict[str, Any]]] = {
    "plain": (json.loads, {}),
    "bounded": (lambda text: json.loads(text, parse_int=bounded_int),
                {"parse_int": lambda s: Number(s) if isinstance(bounded_int(s), int) else bounded_int(s)}),
    "standard": (_strict_json, {"object_pairs_hook": _no_repeated_keys}),
    "no_halves": (_without_halves, {}),
    "pydantic": (_pydantic, {}),
}


def given(entry: str, data: bytes) -> str | bytes:
    """What `json.loads` gets. Bytes that do not decode are a ValueError here."""
    if entry == "bytes":
        return data
    if entry == "file":  # as `Path.read_text` opens it, line breaks included
        return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8").read()
    return data.decode("utf-8", "surrogatepass")


def answer(entry: str, rules: str, data: bytes) -> str:
    read, hooks = READS[rules]
    try:
        text = given(entry, data)
        read(text)
    except RecursionError:
        return "too_deep"
    except ValueError:
        return "refused"
    return form(json.loads(text, **{"parse_int": Number, "parse_float": Number, "parse_constant": Number, **hooks}))


# ---------- BYTES ----------

RUN = re.compile(rb"(.{1,6}?)\1{39,}", re.S)
ROW_BYTES = 2**20  # most bytes of a row: a count written wrong may not fill the memory


def packed(data: bytes) -> str:
    parts, end = [], 0
    for run in RUN.finditer(data):
        parts += [data[end:run.start()].hex(), f"{run[1].hex()}*{len(run[0]) // len(run[1])}"]
        end = run.end()
    return " ".join(filter(None, [*parts, data[end:].hex()])) or "-"


def unpacked(column: str) -> bytes:
    """The bytes of a column. A ValueError when they are more than ROW_BYTES, before they are made."""
    split = (part.partition("*") for part in column.split(" ") if part != "-")
    parts = [(bytes.fromhex(piece), int(times or 1)) for piece, _, times in split]
    if sum(len(piece) * times for piece, times in parts) > ROW_BYTES:
        raise ValueError(f"a row of more than {ROW_BYTES} bytes")
    return b"".join(piece * times for piece, times in parts)


# ---------- the texts ----------

Row = tuple[str, str, bytes]  # ENTRY, RULES and the bytes
PAIRED, HALVES, HIGH, LOW = "\U0001f600", "\ud83d\ude00", "\ud83d", "\ude00"
ESCAPED = r"\ud83d\ude00"
SPACES = " \t\r\n"
MARKS = {"utf-8": b"\xef\xbb\xbf", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff", "utf-32-le": b"\xff\xfe\0\0",
         "utf-32-be": b"\0\0\xfe\xff"}
AWKWARD = bytes.fromhex("00 ff fe ef bb bf 31 5b 5d 22 20 d8 dc")


def encoded(text: str, encoding: str = "utf-8") -> bytes:
    return text.encode(encoding, "surrogatepass")


def rows(where: str, *texts: str | bytes) -> Iterator[Row]:
    """The texts as each of `where`, words such as `file/plain`."""
    for entry, rules in (word.split("/") for word in where.split()):
        for text in texts:
            yield entry, rules, text if isinstance(text, bytes) else encoded(text)


def value_rows() -> Iterator[Row]:
    """Objects, texts, numbers, words and white space: rules 1, 2 and 8 to 13."""
    most, long = "9" * 4300, "9" * 4301
    yield from rows("bytes/plain bytes/standard text/pydantic",
                    r'{"a":1,"b":2,"\u0061":3}', '{"a":1,"a":2,"b":3,"a":4}', '{"b":1,"a":{"x":1,"x":2},"b":[]}', '{"":1,"":1}',
                    '{"a":1,"A":2,"a ":3}', '{"a":{"a":{"a":1}}}', '[{"a":1},{"a":2}]', '{"\u00e9":1,"e\u0301":2,"\\u00e9":3}')
    yield from rows("bytes/plain bytes/standard", f'{{"{PAIRED}":1,"{ESCAPED}":2,"{HALVES}":3,"{HIGH}\\ude00":4}}',
                    '{"\\ud800":1,"\\udc00":2,"\ud800":3}')
    yield from rows(  # Two escapes make a pair, and nothing else does.
        "bytes/plain text/plain bytes/no_halves text/pydantic", *(f'"{text}"' for text in [
            ESCAPED, HALVES, HIGH + r"\ude00", r"\ud83d" + LOW, r"\ud83d\ud83d\ude00", r"\ude00\ud83d", r"\ud83d", LOW,
            r"\ud83d\\ude00", r"\ud83dx\ude00", r"\ud83d\n\ude00", r"\ud83d\u0041", r"\uD83D\uDE00", r"\ud800\udc00",
            r"\udbff\udfff", r"\udbff\udbff", r"\udc00\udc00", r"\ud7ff\udc00", r"\ud800\ue000", r"\ue000\udfff", r"\ud7ff", PAIRED,
            "\ue000", "\ud7ff"]),
        r'["\ud83d","\ude00"]')
    # Beside an escape or a half, a text is read one character at a time: a character for each first byte UTF-8 has.
    each = [*range(0x80, 0x800, 0x40), 0x7FF, *range(0x800, 0x10000, 0x1000), 0xFFFF, 0x10000, *range(0x40000, 0x110000, 0x40000), 0x10FFFF]
    yield from rows("bytes/plain text/plain", *(f'"{chr(point)}{other}{chr(point)}"' for point in each for other in (r"\n", HIGH)
                                                if not 0xD800 <= point <= 0xDFFF))
    yield from rows("bytes/plain", *(f'"{text}"' for text in [
        r"\"\\\/\b\f\n\r\t", r"\u0000\u001f\u007F\uabcd\uABCD\uffff", r"\x41", r"\u12", r"\u004", r"\u123g", r"\u 041", r"\u+041",
        r"\U0041", r"\'", r"\a", r"\v", r"\0", r"\ ", "\\\n", "\\\u00e9", r"\ud83d\u", r"\ud83d\ude0", r"\ud83d\u12g4", "\\"]))
    numbers = ["0", "-0", "1", "-10", "1.5", "0.50", "-0.0", "1e5", "1E5", "1e+5", "1.0E-05", "0e0", "1e400", "-1e400", "1e-400",
               "01", "-01", "00", "1.", "-1.", ".5", "-.5", "1e", "1e+", "1E-", "1.e5", "1.5e", "-", "--1", "+1", "- 1", "1 .5",
               "1.5.5", "1e5.0", "1e5e5", "0x10", "1_0", "1f", "-a", "\uff11", "1\u0661", "1.\u0661"]
    words = ["NaN", "Infinity", "-Infinity", "nan", "-NaN", "+Infinity", "inf", "-inf", "infinity", "Infinit", "-Infinit", "- Infinity",
             "NaNN", "-Infinity1", "true", "false", "null", "True", "FALSE", "None", "tru", "fals", "nul", "truee", "true1", "undefined"]
    yield from rows("bytes/plain bytes/standard text/pydantic", *numbers, *words, "[NaN,Infinity,-Infinity]", '{"a":[NaN,1e400,-0]}')
    yield from rows("bytes/plain text/pydantic", most, "-" + most, long, "-" + long, long + ".5", f"-{long}e1", most + ".5", f"-{most}E-2",
                    f'{{"x":{long},"x":0}}', f'{{"x":{long}.0,"x":0}}', f"[[1,{long}]]", f"0.{long}", "1e" + "0" * 4301 + "1")
    for size in (17, 18, 19, 4300, 4301):
        yield from rows("bytes/bounded", "9" * size, "-" + "1" * size, "9" * size + "e0", "9" * size + ".0")
    yield from rows("bytes/bounded", '{"id":1234567890123456789,"n":[-0,1.50,NaN],"id":12345678901234567890}', "0" * 19)
    for point in (*range(0x21), 0x22, 0x5C, 0x7F, 0x80, 0x85, 0xA0, 0x1680, 0x2028, 0x3000, 0xFEFF):
        character = chr(point)
        yield from rows("bytes/plain file/plain", f'"a{character}b"', character + "1", f"[1{character}]", f"[{character}1,2]")
    everywhere = '~{~"a"~:~[~1~,~2~]~,~"b"~:~{~}~,~"c":[~]~}~'
    yield from rows("bytes/plain", *(everywhere.replace("~", space) for space in (*SPACES, SPACES)))
    yield from rows("bytes/plain text/pydantic", "", " ", "\n\n", "[1],", "{} {}", "1 2", "[1]]", "[1,]", "[,1]", "[1 2]", "[1,,2]", "[", "]",
                    "{", "}", "[}", "{]", "[1", "[1,", "[1}", '{"a":1]', '{"a"}', '{"a":}', '{"a" 1}', '{"a":1,}', '{,"a":1}', '{"a":1 "b":2}',
                    '{"a":1', '{"a":', '{"a"', '{"a', "{a:1}", "{'a':1}", "{1:2}", "{null:1}", '"', '"a', '"a\\"', "'a'", '"a" "b"', "// a\n1",
                    "1//", "1;", "x")


def encoding_rows() -> Iterator[Row]:
    """Encodings, marks and entries: rules 3 to 5."""
    texts = ["1", f' [1, "\u00e9\u4e2d{PAIRED}", {{"k\\ud800": null}}]\n', f'"{HALVES}"', f'"{HIGH}"', f'"{LOW}{HIGH}"', f'"{HIGH}\u4e2d"',
             f'"{HIGH}', f'"{HIGH}{HIGH}{LOW}"', f'"{ESCAPED}"', f'"{HIGH}\\ude00"', '"\u4e00"', '"\U0010ffff\ud7ff\ue000"',
             '{"a":1,"a":[true,false]}', "", "[1", "\ufeff1"]
    for (encoding, mark), text in itertools.product(MARKS.items(), texts):
        data = encoded(text, encoding)
        yield from rows("bytes/plain bytes/no_halves", data, mark + data)
    # Cut at each byte, also right after a whole value, where only the cut unit is wrong.
    for (encoding, mark), whole in itertools.product(MARKS.items(), (f'["\u00e9\u4e2d{PAIRED}"]', "1 ")):
        for data in (encoded(whole, encoding), mark + encoded(whole, encoding)):
            yield from rows("bytes/plain" + " file/plain" * (encoding == "utf-8"), *(data[:n] for n in range(len(data) + 1)))
    for order in ("little", "big"):  # UTF-32: the last code point, the one after it, and a byte too many in front
        quote = (0x22).to_bytes(4, order)
        yield from rows("bytes/plain", *(quote + n.to_bytes(4, order) + quote for n in (0x10FFFF, 0x110000, 0x200041, 0x1000041, 0xFFFFFFFF)))
    yield from rows("bytes/plain", *map(bytes.fromhex, [
        "ff fe 00 00 31 00 00 00", "ff fe 00 00 31 00", "ff fe 31 00", "fe ff 00 31", "31 00", "00 31", "31 20", "31 00 00", "00 31 00",
        "00 00 31", "31 00 00 00", "00 00 00 31", "31 00 20 00", "00 31 00 20", "22 00 00 4e 22 00", "00 22 4e 00 00 22", "00 00 fe ff",
        "00 00 ff fe 31 00 00 00"]))
    marked = ["ef bb bf 31", "ef bb bf ef bb bf 31", "20 ef bb bf 31", "31 ef bb bf", "31 00", "00 31", "22 ed a0 80 22", "22 ed a0 bd ed b8 80 22"]
    yield from rows("bytes/plain file/plain text/plain text/pydantic file/standard", *map(bytes.fromhex, marked), r'"\ud800"',
                    "\r\n[1,\r2]", '"\r"')
    yield from rows("text/plain text/standard", '"\ufeff"', f'["{HALVES}","{HIGH}\\ude00","{ESCAPED}"]')
    for sequence in ["80", "bf", "c0 80", "c1 bf", "c2", "c2 7f", "c2 80", "c2 c0", "df bf", "df", "e0 80 80", "e0 9f bf", "e0 a0 80", "e0 a0 7f",
                     "e1 80", "e1 7f 80", "e1 c0 80", "e1 80 c0", "e1 bf bf", "ec bf bf", "ed 7f 80", "ed 80 80", "ed 9f bf", "ed a0 80", "ed ad bf",
                     "ed b0 80", "ed bf bf", "ed a0", "ed a0 c0", "ee 80 80", "ef bf bf", "ef bf", "f0 80 80 80", "f0 8f bf bf", "f0 90 80 80",
                     "f0 bf bf bf", "f1 80 80", "f1 7f 80 80", "f1 80 7f 80", "f1 80 80 7f", "f1 c0 80 80", "f1 80 c0 80", "f1 80 80 c0",
                     "f3 bf bf bf", "f4 80 80 80", "f4 8f bf bf", "f4 90 80 80", "f5 80 80 80", "f8 88 80 80 80", "fe", "ff"]:
        yield from rows("bytes/plain file/plain", b'"a' + bytes.fromhex(sequence) + b'"', b'1 ' + bytes.fromhex(sequence))


def order_rows() -> Iterator[Row]:
    """Which failure counts, on texts deeper than any limit: rules 6 and 7."""
    deep, long = b"[" * 10100, b"9" * 4301
    yield from rows("bytes/plain file/plain", deep, deep + b"\xff", deep + b"?", b"[?" + deep, b"[" + long + b"," + deep,
                    b"[" + long + b".0," + deep, b"[" + long + b".," + deep, b"[" + long + b"e+," + deep, b'{"a":1,"a":' + deep,
                    b'{"a":' * 10100, deep + b"]" * 10100)
    yield from rows("file/standard", b'{"a":1,"a":' + deep, b'{"a":{"b":1,"b":1},"c":' + deep, b"[NaN," + deep, b"[1e400," + deep)
    yield from rows("bytes/bounded", b"[" + long + b"," + deep, b"[" + long + b".," + deep)


def rule_rows() -> Iterator[Row]:
    """What some callers refuse, and Pydantic's limits: rules 15 to 17."""
    yield from rows("bytes/standard text/standard file/standard bytes/plain",
                    r'{"a":1,"\u0061":1}', '[{"b":{"a":1,"a":1}}]', '{"a":{"b":1,"b":1},"a":2}',
                    '{"a":{"b":1},"b":{"a":1}}', "[NaN]", '{"a":-Infinity}', '{"a":NaN,"a":1}', r'[1e400,"\ud800",-0]', '{"\\ud800":1,"\ud800":1}')
    yield from rows("bytes/no_halves text/no_halves text/pydantic bytes/plain",
                    r'{"\ud800":1}', r'{"a":"\ud800","a":"b"}', r'{"a":{"\ud800":1},"a":1}',
                    r'{"a":[1,["\udfff"]],"a":1}', r'["a",["b\udc00"]]', '{"a":"\ud800","a":"b"}', '{"\udfff":1}', '["\ud7ff\ue000"]',
                    '{"a":1,"a":NaN}')
    cores = ["1", "[]", "{}", "[ ]", "{\t}", "[1]", '{"a":1}', "[[]]", '""', "[", "?"]
    for size, (start, end) in itertools.product((199, 200, 201), (("[", "]"), ('{"a":', "}"), (" [\n", " ]"))):
        yield from rows("text/pydantic", *(start * size + core + end * size for core in cores))
    for size in (100, 101):  # two levels each time
        yield from rows("text/pydantic", *('[{"a":' * size + core + "}]" * size for core in cores[:6]))
    # A list whose second row is damaged is read all the same, with the two valid rows: refusing that row is another's task.
    then, good = datetime(2026, 12, 29, 8, tzinfo=timezone.utc), []
    for title, url in (("One \u00e9", "https://example.org/1"), ("Two", "https://example.org/2")):
        item = make_item(source_id="xena", source_name="Xena (Kevin Buzzard)", type_="blog", title=title, url=url, published=then,
                         fetched=then + timedelta(hours=1))
        good.append(json.dumps(item | {"id": make_id(url)}))
    yield from rows("file/plain file/standard", f'[{good[0]},{{"source_text":"\\ud800","n":NaN,"n":1e400}},{good[1]}]')


# ---------- random texts ----------

RANDOM = 2000  # the last rows of the file
CHARACTERS = [*"ab/{[,:'", "\u00e9", "\u2028", "\x7f", "\x80", "\ufeff", "\uffff", "\U0010ffff", PAIRED, HIGH, LOW, "\ud800", "\udfff"]
ESCAPES = [r"\"", r"\\", r"\/", r"\b", r"\f", r"\n", r"\r", r"\t", r"\u0061", r"\u00E9", r"\ud83d", r"\uDE00", ESCAPED, r"\uD800", r"\udfff",
           r"\u0000"]
MISTAKES = [r"\x", r"\u12", r"\u123g", "\t", "\n", "\0", "\\", '"', r"\ud83d\u", r"\ud83d\ude0"]
RANDOM_KEYS = ["a", r"\u0061", "b", ESCAPED, PAIRED, HALVES, HIGH + r"\ude00", "", r"\ud800", "\ud800"]
NUMBERS = ["0", "-0", "1", "-12", "9" * 18, "1" + "0" * 18, "-" + "9" * 19, "1.5", "-0.0", "1e5", "1E+5", "1e-5", "1e400", "1.0", "10.50e10",
           "NaN", "Infinity", "-Infinity", "true", "false", "null"]
NO_NUMBERS = ["01", "1.", ".5", "1e", "+1", "-", "-NaN", "nan", "Infinit", "tru", "1\u0661"]


def random_text(r: random.Random) -> str:
    pick = [*CHARACTERS] * 5 + [*ESCAPES] * 5 + MISTAKES[:r.choice([0, 0, 0, 10])]
    return '"' + "".join(r.choice(pick) for _ in range(r.choice([0, 1, 1, 2, 4, 8]))) + '"'


def random_value(r: random.Random, depth: int) -> str:
    def space() -> str:
        return r.choice(["", "", "", *SPACES])
    kind = r.random()
    if depth and kind < 0.3:
        return "[" + space() + ",".join(space() + random_value(r, depth - 1) + space() for _ in range(r.randrange(4))) + "]"
    if depth and kind < 0.65:
        keys = [f'"{r.choice(RANDOM_KEYS)}"' if r.random() < 0.8 else random_text(r) for _ in range(r.randrange(5))]
        pairs = (space() + key + space() + ":" + space() + random_value(r, depth - 1) + space() for key in keys)
        return "{" + space() + ",".join(pairs) + "}"
    return random_text(r) if kind < 0.8 else r.choice(NUMBERS) if kind < 0.985 else r.choice(NO_NUMBERS)


def damaged(r: random.Random, text: str) -> str:
    at, other = r.randrange(len(text) + 1), r.randrange(len(text) + 1)
    return r.choice([text[:at] + text[at + 1:], text[:at] + r.choice('[]{},:"\\ 0-.eu\0\ud800\ufeff') + text[at:], text[:at],
                     text[:at] + text[min(at, other):max(at, other)] + text[at:]])


def random_row(r: random.Random) -> Row:
    where = [*itertools.product(("bytes", "file", "text"), ("plain", "bounded", "standard", "no_halves"))]
    entry, rules = r.choice(where + [("bytes", "plain")] * 5 + [("text", "pydantic")] * 3)
    text = r.choice(["", " ", "\n"]) + random_value(r, r.randrange(5)) + r.choice(["", " ", "\r\n"])
    if r.random() < 0.2:
        text = damaged(r, text)
    if entry == "file" or (rules in ("no_halves", "pydantic") and r.random() < 0.8):
        text = re.sub("[\ud800-\udfff]", "", text)
    if rules in ("no_halves", "pydantic") and r.random() < 0.8:
        text = re.sub(r"\\u[dD][89a-fA-F]", r"\\u00", text)
    encoding = r.choice([*MARKS]) if entry == "bytes" and r.random() < 0.4 else "utf-8"
    data = (MARKS[encoding] if entry == "bytes" and r.random() < 0.2 else b"") + encoded(text, encoding)
    if entry != "text" and r.random() < 0.08:
        at = r.randrange(len(data) + 1)
        data = data[:at] + bytes([r.choice([0, 0x80, 0xED, 0xEF, 0xFF, r.randrange(256)])]) + data[at + r.randrange(2):]
    return entry, rules, data


# ---------- the file ----------

def written_rows() -> dict[Row, None]:
    """The rows that are not random, each once."""
    short = (bytes(t) for size in range(4) for t in itertools.product(AWKWARD, repeat=size))
    return dict.fromkeys([*value_rows(), *encoding_rows(), *order_rows(), *rule_rows(), *rows("bytes/plain", *short)])


def random_rows(written: dict[Row, None]) -> list[Row]:
    """RANDOM random rows, each once and none of them written above. The script stops if so many do not come out of
    twice as many draws: then `random_row` makes too few different ones."""
    r, drawn = random.Random(71), {}
    for _ in range(2 * RANDOM):
        row = random_row(r)
        if row not in written:
            drawn[row] = None
        if len(drawn) == RANDOM:
            return list(drawn)
    raise SystemExit(f"loads_goldens: {2 * RANDOM} draws gave only {len(drawn)} new random rows, not {RANDOM}")


def lines() -> list[str]:
    written = written_rows()
    out = []
    for entry, rules, data in (*written, *random_rows(written)):
        column = packed(data)
        assert unpacked(column) == data
        out.append(f"{entry}\t{rules}\t{column}\t{answer(entry, rules, unpacked(column))}")
    return out


def contents() -> dict[str, bytes]:
    return {"loads.txt": "".join(line + "\n" for line in lines()).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/loads_goldens.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"loads_goldens: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    if getattr(sys, "get_int_max_str_digits", lambda: None)() != 4300:
        print("loads_goldens: Python must have its own limit on the digits of whole numbers, 4300 "
              "(PYTHONINTMAXSTRDIGITS and -X int_max_str_digits change it)", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # other scripts' goldens are there too
    if remove:
        print(f"loads_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"loads_goldens: missing or stale: {', '.join(stale)} (run python3.12 lean/scripts/loads_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Write the golden of the Lean tests on items from Python, the oracle (D68):

    python lean/scripts/items_goldens.py [--check]

tests/fixtures/lean/items.txt has lines `KIND<TAB>JSON<TAB>ANSWER`. JSON is on one line, in ASCII, its
numbers spelled as a file could spell them, and may be what no file should hold (a key twice, `NaN`, half
of a surrogate pair). The kinds, and what ANSWER says:

- `stored` and `page`: whether JSON is a row of an archive file, or of `news.json` and `hidden.json`, by
  its shape alone (`item`): `refused`, or the bytes `dump_json` writes the row as, without their line
  breaks (a text has none: JSON escapes it).
- `later`: a stored row that has the shape, and why the archive's row check refuses it all the same
  (`row_problem`), as a JSON text. The Lean types take each of them; task 2c refuses them.
- `same`: whether Python finds two page rows equal.
- `flags`: of a stored row, `[hidden, has a verdict, judged]`.
- `sort`: of an array of stored rows, their places (from 0) in the order `sort_newest_first` gives.
- `entries`: of an array of page rows, `[LEAD, [MEMBER, ...]]` for each entry, by their places. The rows of
  one array all differ, so a place says which row it is.

The shape is the schema's, read from its file, without the rules on what a text or an array holds, which
are those of other tasks (`LATER`). As the schema takes `3.0` for a whole number, scores and counts are
checked for that apart.

The file is the same on Python 3.10 and 3.12. `--check` writes nothing and exits 1 if it differs or is
missing (the test suite runs it).
"""

from __future__ import annotations

import functools
import itertools
import json
import math
import random
import sys
from pathlib import Path
from typing import Any, Iterator

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news import store  # noqa: E402
from news.feed_xml import entries  # noqa: E402
from news.rank import judged  # noqa: E402
from news.util import unwritable_text  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"

# ---------- Python's answers ----------

# The rules on what a text or an array holds, which the types leave to the schema check and the row check.
LATER = {"pattern", "minLength", "maxLength", "maxItems", "uniqueItems"}


def _shape(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {k: _shape(v) for k, v in schema.items() if k not in LATER}
    return [_shape(v) for v in schema] if isinstance(schema, list) else schema


@functools.cache
def _validator() -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator(_shape(json.loads(store.SCHEMA_PATH.read_text(encoding="utf-8"))))


@functools.cache
def _checked() -> store.Validator:
    return store.Validator()


def _finite(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(text)
    return number


def _refuse(text: str) -> Any:
    raise ValueError(text)


# How each kind of file is read: an archive file as `Archive` reads it, and a page file as `json` does, but
# for a number that no double holds and a key given twice.
HOOKS: dict[str, dict[str, Any]] = {
    "stored": {"parse_int": store._stored_int, "parse_float": store._NotAStoredNumber, "parse_constant": store._NotAStoredNumber},
    "page": {"parse_float": _finite, "parse_constant": _refuse},
}


def read(kind: str, text: str) -> Any:
    value = json.loads(text, object_pairs_hook=store._no_repeated_keys, **HOOKS[kind])
    if where := unwritable_text(value):
        raise ValueError(where)
    return value


def is_item(kind: str, row: Any) -> bool:
    """Whether a row has the shape of its kind, as the only row of a document: a month's forbids `group` and
    `rank`."""
    document = {"version": 1, "items": [row], **({"month": "2026-12"} if kind == "stored" else {})}
    if not _validator().is_valid(document):
        return False
    return all(isinstance(n, int) for n in [row["score"] or 0, *row.get("engagement", {}).values()])


def item(kind: str, text: str) -> dict[str, Any] | None:
    try:
        row = read(kind, text)
    except ValueError:
        return None
    return row if is_item(kind, row) else None


def written(row: dict[str, Any]) -> str:
    return store.dump_json(row).replace("\n", "")


def places(rows: list[dict[str, Any]], chosen: list[dict[str, Any]]) -> list[int]:
    """Where each row of `chosen` stands in `rows`: that very row, not one equal to it."""
    at = {id(row): n for n, row in enumerate(rows)}
    return [at[id(row)] for row in chosen]


def _rows(kind: str, text: str) -> list[dict[str, Any]]:
    rows = read(kind, text)
    assert all(is_item(kind, row) for row in rows) and len({written(row) for row in rows}) == len(rows), text
    return rows


def answer(kind: str, text: str) -> str:
    if kind in HOOKS:
        row = item(kind, text)
        return "refused" if row is None else written(row)
    if kind == "later":
        (row,) = _rows("stored", f"[{text}]")
        problem = store.row_problem(row, _checked())
        assert problem is not None, text
        return json.dumps(problem)
    if kind == "same":
        a, b = read("page", text)
        assert is_item("page", a) and is_item("page", b), text
        return json.dumps(a == b)
    if kind == "flags":
        (row,) = _rows("stored", f"[{text}]")
        return json.dumps([store.is_hidden(row), row.get("relevant") is not None, judged(row)])
    if kind == "sort":
        rows = _rows("stored", text)
        return json.dumps(places(rows, store.sort_newest_first(rows)))
    assert kind == "entries", kind
    rows = _rows("page", text)
    return json.dumps([[*places(rows, [lead]), places(rows, members)] for lead, members in entries(rows)])


# ---------- rows, as pairs of a key and its value's JSON ----------

ROW = {"id": '"u:a"', "type": '"news"', "source": '"S"', "source_id": '"s"', "title": '"T"', "url": '"https://a.org/"',
       "authors": '["A"]', "published": '"2026-12-01T00:00:00Z"', "fetched": '"2026-12-01T01:00:00Z"', "source_text": '""',
       "summary": "null", "score": "3", "relevant": "true"}
OPTIONAL = {"same_as": '"u:b"', "hidden": "true", "engagement": '{"hn_points": 1, "hn_comments": 2}',
            "earliest_published": '"2026-11-30T00:00:00Z"', "also_from": '["b", "c"]'}
PAGE_ONLY = {"group": '"u:a"', "rank": "12.5"}
KEYS = [*ROW, *OPTIONAL, *PAGE_ONLY]
# The orders in which the 945 items stored on 29 Dec 2026 have their optional keys.
ORDERS = [order.split() for order in (
    "same_as", "hidden", "also_from same_as", "engagement same_as", "same_as also_from", "also_from hidden",
    "same_as also_from earliest_published", "same_as engagement", "same_as also_from engagement earliest_published",
    "engagement same_as also_from", "same_as also_from engagement", "also_from same_as engagement",
    "same_as engagement also_from", "engagement same_as also_from earliest_published", "hidden also_from earliest_published",
    "hidden also_from engagement earliest_published")]
COUNTS = ["hn_points", "hn_comments", "hf_upvotes"]
LARGEST = "9" * 18

# A value of every kind, for every key; then the values of one key that stand at a limit of its rule.
ANY = ["null", "true", "false", "0", "1", "3.0", '""', '"x"', "[]", '["x"]', "[1]", "{}", '{"x": 1}', '{"hn_points": 1}']
SPECIAL = {
    "id": ['"u:Z-9./"', '"\\u0061"', '"\\u00e9\\ud83d\\ude00\\n\\u007f\\\\"', '"\\ud800"', '"\\ude00\\ud83d"', '"\\u12"', '"\\t"', "'a'"],
    "type": [f'"{t}"' for t in ("paper", "lean", "news", "event", "blog", "social", "Paper", "opportunity", "paper ")],
    "authors": ['["A", "B"]', '["B", "A", "A", ""]', '["A", null]', '["A", ["B"]]', json.dumps(["A"] * 21), '["\\ud800"]'],
    "published": ['"2026-13-45T99:00:00Z"', '"2026-12-01"'],
    "summary": ['"S"'],
    "score": ["2", "3", "4", "5", "6", "-1", "-0", "-3", "3e0", "30e-1", '"3"', "1" + "0" * 18, "03", "+3", "NaN"],
    "also_from": ['["b", "a"]', '["a", "a"]', '[""]', '["a", 1]'],
    "engagement": [*("{" + ", ".join(f'"{k}": {n}' for n, k in enumerate(keys)) + "}"
                     for size in range(1, 4) for keys in itertools.permutations(COUNTS, size)),
                   *(f'{{"{k}": {n}}}' for k in COUNTS
                     for n in (LARGEST, "1" + "0" * 18, "-1", "-0", "6.0", "6e0", "1e400", "null", "true", '"1"', "[]")),
                   '{"hn_points": 1, "hn_points": 1}', '{"hn_points": 1, "hn_\\u0070oints": 2}', '{"Hn_points": 1}', '{"": 1}',
                   '{"hn_points": 1, "rank": 2}', '{"hn_points": 1, "x": {}}'],
    "group": ['"u:Z"'],
    "rank": ["3", "-0", "-0.0", "0.0", "1.50", "1e22", "0.00001", "20810.716021", "-1.5e-7", "5e-324", "1e-400", "1e400", "-1e400",
             "1" + "0" * 309 + ".0", "NaN", "Infinity", "-Infinity", "7" * 400, "-" + "7" * 400, "1" + "0" * 18, '"3"', "3."],
}


def spell(pairs: Any) -> str:
    """Pairs (or a dict) as a JSON object; a key stands as it is given, so it can be spelled in more than one
    way, and twice."""
    pairs = pairs.items() if isinstance(pairs, dict) else pairs
    return "{" + ", ".join(f'"{k}": {v}' for k, v in pairs) + "}"


def row_lines() -> Iterator[tuple[str, str]]:
    for kind in HOOKS:
        full = {**ROW, **OPTIONAL, **(PAGE_ONLY if kind == "page" else {})}
        for pairs in (ROW, full, dict(reversed(full.items())), dict(sorted(full.items()))):
            yield kind, spell(pairs)
        for key in KEYS:
            yield kind, spell({k: v for k, v in full.items() if k != key})
            values = [*ANY, *SPECIAL.get(key, [])]
            if kind == "page" and key not in PAGE_ONLY:  # the two kinds of file differ only in how they read numbers
                values = [v for v in values if any(c.isdigit() for c in v)]
            for value in dict.fromkeys(values):
                yield kind, spell({**ROW, key: value})
        for order in ORDERS:
            yield kind, spell({**ROW, **{k: OPTIONAL[k] for k in order}})
        for key in ("x", "", "Id", "sameAs", "hn_points", "\\ud800", "id ", "groups"):
            yield kind, spell([*ROW.items(), (key, '"x"')])
        for key, value in [("id", '"u:a"'), ("\\u0069d", '"u:b"'), ("score", "3")]:
            yield kind, spell([*ROW.items(), (key, value)])
        for text in ["null", "true", "3", "3.0", '"x"', "[]", "{}", f"[{spell(ROW)}]", spell(ROW)[:-1], spell(ROW) + " x",
                     f" {spell(ROW)} ", "[" * 25 + "]" * 25]:
            yield kind, text
    # `group` and `rank` after the other optional keys, as the job sets them; before them; and in their middle.
    for order in ORDERS:
        optional = [(k, OPTIONAL[k]) for k in order]
        for at in dict.fromkeys([len(optional), 0, 1]):
            yield "page", spell([*ROW.items(), *optional[:at], *PAGE_ONLY.items(), *optional[at:]])
    yield "page", spell({**PAGE_ONLY, **ROW})
    yield "page", spell([*ROW.items(), *reversed(PAGE_ONLY.items())])


def later_lines() -> Iterator[tuple[str, str]]:
    """Each rule of the row check that the types leave out, broken in each key that has it."""
    long = {"title": 501, "source_text": 601, "summary": 161}
    for key, value in [
            *((key, '"x"') for key in ("id", "url", "published", "fetched", "same_as", "earliest_published")),
            *((key, '""') for key in ("source", "source_id", "title")),
            *((key, json.dumps("a" * size)) for key, size in long.items()),
            ("authors", json.dumps(["A"] * 21)), ("also_from", '["b", ""]'), ("also_from", '["b", "c", "b"]'),
            ("url", '"https:///a"'), ("url", '"https://[::1/a"')]:
        yield "later", spell({**ROW, key: value})


def same_lines() -> Iterator[tuple[str, str]]:
    full = {**ROW, **OPTIONAL, **PAGE_ONLY}

    def pair(a: Any, b: Any) -> tuple[str, str]:
        return "same", f"[{spell(a)}, {spell(b)}]"

    yield pair(full, full)
    yield pair(full, reversed(full.items()))
    yield pair(full, {**full, "engagement": '{"hn_comments": 2, "hn_points": 1}'})
    for key in KEYS:
        if key not in ROW:
            yield pair(full, {k: v for k, v in full.items() if k != key})
            yield pair({k: v for k, v in full.items() if k != key}, full)
    for key, other in [("id", '"u:b"'), ("type", '"blog"'), ("title", '"t"'), ("authors", '["A", "B"]'), ("summary", '""'), ("score", "4"),
                       ("score", "null"), ("relevant", "false"), ("relevant", "null"), ("same_as", "null"), ("engagement", "{}"),
                       ("engagement", '{"hn_points": 1}'), ("engagement", '{"hn_points": 1, "hn_comments": 3}'),
                       ("engagement", '{"hn_points": 1, "hf_upvotes": 2}'), ("also_from", '["c", "b"]'), ("group", '"u:b"')]:
        yield pair(full, {**full, key: other})
    for key, empty in [("same_as", "null"), ("engagement", "{}"), ("also_from", "[]"), ("group", '""')]:  # there, and absent
        yield pair({**ROW, key: empty}, ROW)
    yield pair({**ROW, "same_as": "null"}, {**ROW, "same_as": "null"})
    yield pair({**ROW, "summary": '""'}, {**ROW, "summary": "null"})
    for a, b in [("3", "3"), ("3", "4"), ("3", "3.0"), ("3.0", "3"), ("-3", "3.0"), ("-3", "-3.0"), ("0.0", "-0.0"), ("0", "-0.0"),
                 ("0", "5e-324"), ("5e-324", "1e-323"), ("0.5", "0.5"), ("0.5", "-0.5"), ("0", "0.5"), ("9007199254740993", "9007199254740992.0"),
                 ("9007199254740992", "9007199254740992.0"), ("1" + "0" * 22, "1e22"), ("1" + "0" * 23, "1e23"), ("12.5", "12.500000000000002"),
                 (str(2 ** 1023), repr(2.0 ** 1023)), (str(2 ** 1023 + 1), repr(2.0 ** 1023)), ("7" * 400, "1e308")]:
        yield pair({**ROW, "rank": a}, {**ROW, "rank": b})


def flag_lines() -> Iterator[tuple[str, str]]:
    for relevant, score, hidden in itertools.product(["null", "true", "false"], ["null", "1", "5"], [False, True]):
        yield "flags", spell({**ROW, "relevant": relevant, "score": score, **({"hidden": "true"} if hidden else {})})


def array(rows: list[dict[str, str]]) -> str:
    """Rows as an array, each with its place as its title, so that no two are equal."""
    return "[" + ", ".join(spell({**ROW, **row, "title": f'"{n}"'}) for n, row in enumerate(rows)) + "]"


DAY = "2026-12-{:02d}T00:00:00Z"
# Pairs that another order of texts would turn round: by letters without their case, by UTF-16, by length,
# as numbers.
IDS = ["u:a", "u:Z", "u:z", "u:A", "u:aa", "u:a-", "u:a.", "u:a/", "u:a0", "u:9", "u:10", "u:", "arxiv:2412.00001", "arxiv:2412.00002",
       "zulip:a.zulipchat.com/9", "zulip:a.zulipchat.com/10", "u:\u00e9", "u:\uffff", "u:\U00010000"]
DATES = [DAY.format(2), DAY.format(10), "2026-02-30T00:00:00Z", "2026-13-45T99:99:99Z", "0000-00-00T00:00:00Z", "9999-12-31T23:59:59Z",
         "2026-12-02T00:00:01Z", "2026-12-02", ""]


def sort_lines() -> Iterator[tuple[str, str]]:
    def at(day: str, name: str) -> dict[str, str]:
        return {"published": json.dumps(day), "id": json.dumps(name)}

    yield "sort", "[]"
    yield "sort", array([at(DAY.format(1), "u:a")])
    for a, b in itertools.permutations(range(3), 2):  # the id decides only when the dates are the same
        yield "sort", array([at(DAY.format(1 + a // 2), f"u:{a}"), at(DAY.format(1 + b // 2), f"u:{b}")])
    yield "sort", array([at(DAY.format(1), name) for name in IDS])
    yield "sort", array([at(DAY.format(1), name) for name in sorted(IDS)])
    yield "sort", array([at(day, "u:a") for day in DATES])
    yield "sort", array([at(day, f"u:{n}") for n, day in enumerate(DATES)])
    # Equal in both, around others: they keep their order.
    yield "sort", array([at(DAY.format(d), i) for d, i in [(1, "u:a"), (2, "u:a"), (1, "u:a"), (1, "u:b"), (1, "u:a"), (2, "u:a")]])
    r = random.Random(63)
    for size in (5, 20, 60):
        yield "sort", array([at(r.choice(DATES[:4]), r.choice(IDS[:8])) for _ in range(size)])


def entry_lines() -> Iterator[tuple[str, str]]:
    def named(*rows: tuple[str, str | None]) -> tuple[str, str]:
        return "entries", array([{"id": json.dumps(i), **({} if g is None else {"group": json.dumps(g)})} for i, g in rows])

    yield named()
    yield named(("u:a", None))
    yield named(("u:a", None), ("u:b", None), ("u:a", None))
    for order in itertools.permutations(["u:a", "u:b", "u:c"]):  # the lead first, in the middle and last
        yield named(*((i, "u:a") for i in order))
    yield named(("u:b", "u:a"), ("u:c", "u:a"), ("u:d", "u:a"))  # no lead: the last item
    yield named(("u:b", "u:a"))
    yield named(("u:a", None), ("u:b", "u:a"), ("u:c", "u:a"))  # the item so named stands alone
    yield named(("u:b", "u:a"), ("u:a", "u:b"), ("u:c", "u:a"), ("u:d", "u:b"))  # each lead is in the other group
    yield named(("u:b", "u:a"), ("u:x", None), ("u:d", "u:c"), ("u:a", "u:a"), ("u:y", None), ("u:c", "u:c"), ("u:e", "u:a"))
    yield named(("u:a", ""), ("u:b", ""), ("u:c", "u:c"), ("", ""), ("u:d", "u:c"), ("", ""))  # an empty group is none
    yield named(("u:a", "u:Z"), ("u:Z", "u:Z"), ("u:A", "u:z"), ("u:z", "u:z"))
    yield named(*((f"u:a{c}b", f"u:a{d}b") for c, d in [("-", "."), (".", "/"), ("/", "-"), ("", ""), ("/", "."), (".", "."), ("-", "-")]))
    yield named(("u:b", "u:a"), ("u:a", "u:a"), ("u:a", "u:a"), ("u:c", "u:a"))  # two items of the group's name: the first
    r = random.Random(63)
    for size in (8, 25, 60):
        yield named(*((r.choice(IDS[:10]), r.choice([None, None, "", *IDS[:5]])) for _ in range(size)))


def lines() -> list[str]:
    asked = dict.fromkeys([*row_lines(), *later_lines(), *same_lines(), *flag_lines(), *sort_lines(), *entry_lines()])  # each once
    return [f"{kind}\t{text}\t{answer(kind, text)}" for kind, text in asked]


def contents() -> dict[str, bytes]:
    return {"items.txt": "".join(line + "\n" for line in lines()).encode("utf-8")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python lean/scripts/items_goldens.py [--check]", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # the other goldens are there too
    if remove:
        print(f"items_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"items_goldens: missing or stale: {', '.join(stale)} (run python lean/scripts/items_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

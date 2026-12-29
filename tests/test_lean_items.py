"""The Python side of the Lean backend's item types (task 2a of #18, D68): the golden holds the cases that
tell each rule from its neighbours, the Lean source has the schema's keys, types and limits, and the
modules are scanned as strict ones."""

from __future__ import annotations

import json
import re

import pytest

from news import store
from news.config import ROOT
from news.feed_xml import entries
from news.rank import judged
from news.util import unwritable_text

from .conftest import FIXTURES
from .test_lean import strict_modules
from .test_lean_text import _script

GOLDENS = _script("items_goldens")
ROWS = [line.split("\t") for line in (FIXTURES / "lean" / "items.txt").read_text(encoding="utf-8").split("\n")[:-1]]
SCHEMA = json.loads(store.SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]["item"]
LEAN = (ROOT / "lean" / "News" / "Items" / "Item.lean").read_text(encoding="utf-8")


# ---------- the golden tells each rule from its neighbours ----------

def _reads(change):
    """What the golden would say if a row were read after `change`, a function on its dict."""
    def other(kind: str, text: str) -> str:
        try:
            row = GOLDENS.read(kind, text)
        except ValueError:
            return "refused"
        if isinstance(row, dict):
            row = change(kind, dict(row))
        return GOLDENS.written(row) if GOLDENS.is_item(kind, row) else "refused"
    return ("stored", "page"), other


def _writes(change):
    """What it would say if an item were written after `change`."""
    def other(kind: str, text: str) -> str:
        row = GOLDENS.item(kind, text)
        return "refused" if row is None else GOLDENS.written(change(dict(row)))
    return ("stored", "page"), other


def _without(row: dict, *keys: str) -> dict:
    return {k: v for k, v in row.items() if k not in keys}


def _counts(row: dict, change) -> dict:
    counts = row.get("engagement")
    return {**row, "engagement": change(counts)} if isinstance(counts, dict) else row


def _whole(value):
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _last_counts(kind: str, text: str) -> str:
    """A key given twice: the last value counts, as `json` has it."""
    try:
        row = json.loads(text, **GOLDENS.HOOKS[kind])
        return GOLDENS.written(row) if GOLDENS.is_item(kind, row) and not unwritable_text(row) else "refused"
    except ValueError:
        return "refused"


def _flags(hidden=store.is_hidden, verdict=lambda i: i.get("relevant") is not None, both=judged):
    def other(_: str, text: str) -> str:
        row = GOLDENS.read("stored", text)
        return json.dumps([bool(hidden(row)), bool(verdict(row)), bool(both(row))])
    return ("flags",), other


def _sort(key, reverse: bool = True):
    def other(_: str, text: str) -> str:
        rows = GOLDENS.read("stored", text)
        return json.dumps(GOLDENS.places(rows, sorted(rows, key=key, reverse=reverse)))
    return ("sort",), other


def _backwards(kind: str, text: str) -> str:
    rows = GOLDENS.read("stored", text)
    return json.dumps(GOLDENS.places(rows, store.sort_newest_first(rows[::-1])))


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-be")


def _entries(change=lambda rows: rows, after=lambda rows, made: made):
    """The entries if the rows were read after `change`, or the entries made changed by `after`."""
    def other(_: str, text: str) -> str:
        rows = GOLDENS.read("page", text)
        changed = change([dict(row) for row in rows])
        made = after(changed, entries(changed))
        return json.dumps([[*GOLDENS.places(changed, [lead]), GOLDENS.places(changed, members)] for lead, members in made])
    return ("entries",), other


def _lead(choose):
    """Another lead for each entry of a group: `choose(rows, group, members)`."""
    return _entries(after=lambda rows, made: [(choose(rows, ms[0]["group"], ms) if ms[0].get("group") else lead, ms) for lead, ms in made])


def _named(rows, group):
    return next((r for r in rows if r["id"] == group), None)


def _same(equal):
    def other(_: str, text: str) -> str:
        return json.dumps(equal(*GOLDENS.read("page", text)))
    return ("same",), other


# What the golden would say if one of the rules were another one: some line must differ.
NEIGHBOURS = {
    # The keys and their order.
    "keys in the schema's order": _writes(lambda i: {k: i[k] for k in SCHEMA["properties"] if k in i}),
    "keys by name": _writes(lambda i: dict(sorted(i.items()))),
    "group and rank always last": _writes(lambda i: {**_without(i, *GOLDENS.PAGE_ONLY), **{k: v for k, v in i.items() if k in GOLDENS.PAGE_ONLY}}),
    "counts by name": _writes(lambda i: _counts(i, lambda c: dict(sorted(c.items())))),
    "counts in the schema's order": _writes(lambda i: _counts(i, lambda c: {k: c[k] for k in GOLDENS.COUNTS if k in c})),
    "a key given twice": (("stored", "page"), _last_counts),
    "an unknown key left out": _reads(lambda kind, i: {k: v for k, v in i.items() if k in GOLDENS.KEYS}),
    "an unknown count left out": _reads(lambda kind, i: _counts(i, lambda c: {k: v for k, v in c.items() if k in GOLDENS.COUNTS})),
    "group and rank left out of a stored row": _reads(lambda kind, i: _without(i, *GOLDENS.PAGE_ONLY) if kind == "stored" else i),
    # Absent, null and empty.
    "same_as: null as absent": _writes(lambda i: _without(i, "same_as") if i.get("same_as", 0) is None else i),
    "same_as: absent as null": _writes(lambda i: i if "same_as" in i else {**i, "same_as": None}),
    **{f"{key}: absent as null": _reads(lambda kind, i, key=key: i if key in i else {**i, key: None}) for key in ("summary", "score", "relevant")},
    **{f"{key}: null as absent": _reads(lambda kind, i, key=key: _without(i, key) if i.get(key, 0) is None else i)
       for key in ("hidden", "engagement", "earliest_published", "also_from", "group", "rank")},
    "hidden: false as absent": _reads(lambda kind, i: _without(i, "hidden") if i.get("hidden") is False else i),
    "no counts as absent": _writes(lambda i: _without(i, "engagement") if i.get("engagement") == {} else i),
    "no other source as absent": _writes(lambda i: _without(i, "also_from") if i.get("also_from") == [] else i),
    "an empty group as absent": _writes(lambda i: _without(i, "group") if i.get("group") == "" else i),
    "other sources sorted": _writes(lambda i: {**i, "also_from": sorted(i["also_from"])} if "also_from" in i else i),
    "other sources once": _writes(lambda i: {**i, "also_from": list(dict.fromkeys(i["also_from"]))} if "also_from" in i else i),
    # Numbers.
    "a score of 3.0": _reads(lambda kind, i: {**i, "score": _whole(i.get("score"))} if "score" in i else i),
    "a count of 6.0": _reads(lambda kind, i: _counts(i, lambda c: {k: _whole(v) for k, v in c.items()})),
    "true as a score": _reads(lambda kind, i: {**i, "score": 1} if i.get("score") is True else i),
    "true as a count": _reads(lambda kind, i: _counts(i, lambda c: {k: 1 if v is True else v for k, v in c.items()})),
    "1 as true": _reads(lambda kind, i: {k: v == 1 if k in ("relevant", "hidden") and type(v) is int else v for k, v in i.items()}),
    "a score below 1": _reads(lambda kind, i: {**i, "score": 1} if type(i.get("score")) is int and i["score"] < 1 else i),
    "a score above 5": _reads(lambda kind, i: {**i, "score": 5} if type(i.get("score")) is int and i["score"] > 5 else i),
    "a count below 0": _reads(lambda kind, i: _counts(i, lambda c: {k: max(0, v) if type(v) is int else v for k, v in c.items()})),
    "a count of 10^18": _reads(lambda kind, i: _counts(i, lambda c: {k: min(v, 10 ** 18 - 1) if type(v) is int else v for k, v in c.items()})),
    "a whole rank as a double": _writes(lambda i: {**i, "rank": float(i["rank"])} if abs(i.get("rank", 10 ** 300)) < 10 ** 300 else i),
    "a rank that is a whole number as one": _writes(lambda i: {**i, "rank": _whole(i["rank"])} if "rank" in i else i),
    "a rank of -0.0 as 0.0": _writes(lambda i: {**i, "rank": i["rank"] + 0.0} if i.get("rank", 1) == 0 and type(i["rank"]) is float else i),
    # What is hidden, and what has been judged.
    "hidden: a verdict of false": _flags(hidden=lambda i: i["relevant"] is False),
    "hidden: only when judged": _flags(hidden=lambda i: store.is_hidden(i) and judged(i)),
    "verdict: only yes": _flags(verdict=lambda i: i["relevant"]),
    "verdict: a score too": _flags(verdict=judged),
    "judged: a verdict alone": _flags(both=lambda i: i["relevant"] is not None),
    "judged: a score alone": _flags(both=lambda i: i["score"] is not None),
    "judged: relevant with a score": _flags(both=lambda i: i["relevant"] and i["score"]),
    # The order.
    "sort: oldest first": _sort(store._sort_key, reverse=False),
    "sort: by date alone": _sort(lambda i: i["published"]),
    "sort: by id first": _sort(lambda i: (i["id"], i["published"])),
    "sort: ids up": (("sort",), lambda _, text: json.dumps((lambda rows: GOLDENS.places(rows, sorted(
        sorted(rows, key=lambda i: i["id"]), key=lambda i: i["published"], reverse=True)))(GOLDENS.read("stored", text)))),
    "sort: letters without their case": _sort(lambda i: (i["published"], i["id"].lower(), i["id"])),
    "sort: ids by UTF-16": _sort(lambda i: (i["published"], _utf16(i["id"]))),
    "sort: numbers in ids by value": _sort(lambda i: (i["published"], [(p.isdigit(), int(p) if p.isdigit() else 0, p) for p in re.split("([0-9]+)", i["id"])])),
    "sort: ids by length": _sort(lambda i: (i["published"], len(i["id"]), i["id"])),
    "sort: dates by the day": _sort(lambda i: (i["published"][:10], i["id"])),
    "sort: a date of no calendar last": _sort(lambda i: (store.parse_iso(i["published"]) is not None, i["published"], i["id"])),
    "sort: equal ones the other way round": (("sort",), _backwards),
    # The entries.
    "entries: the first leads without a lead": _lead(lambda rows, g, ms: _named(ms, g) or ms[0]),
    "entries: the first leads always": _lead(lambda rows, g, ms: ms[0]),
    "entries: the last leads always": _lead(lambda rows, g, ms: ms[-1]),
    "entries: the last of the group's name leads": _lead(lambda rows, g, ms: _named(ms[::-1], g) or ms[-1]),
    "entries: a lead outside the group": _lead(lambda rows, g, ms: _named(rows, g) or ms[-1]),
    "entries: at the lead's place": _entries(after=lambda rows, made: sorted(made, key=lambda e: GOLDENS.places(rows, [e[0]]))),
    "entries: at the last item's place": _entries(after=lambda rows, made: sorted(made, key=lambda e: GOLDENS.places(rows, [e[1][-1]]))),
    "entries: the lead first in its group": _entries(after=lambda rows, made: [(lead, [lead, *(m for m in ms if m is not lead)]) for lead, ms in made]),
    "entries: groups before single items": _entries(after=lambda rows, made: sorted(made, key=lambda e: not e[0].get("group"))),
    "entries: an empty group is one": _entries(change=lambda rows: [{**r, "group": "\0"} if r.get("group") == "" else r for r in rows]),
    "entries: a group of one left out": _entries(after=lambda rows, made: [e for e in made if len(e[1]) > 1 or not e[0].get("group")]),
    "entries: the item so named joins its group": _entries(change=lambda rows: [
        {**r, "group": r["id"]} if not r.get("group") and any(r["id"] == o.get("group") for o in rows) else r for r in rows]),
    "entries: groups without their case": _entries(change=lambda rows: [{**r, "group": r["group"].lower()} if "group" in r else r for r in rows]),
    # Equality.
    "same: the order of keys counts": _same(lambda a, b: list(a.items()) == list(b.items())),
    "same: the order of counts counts": _same(lambda a, b: a == b and list(a.get("engagement", {})) == list(b.get("engagement", {}))),
    "same: absent and null alike": _same(lambda a, b: {k: v for k, v in a.items() if v is not None} == {k: v for k, v in b.items() if v is not None}),
    "same: no counts as absent": _same(lambda a, b: {"engagement": {}, **a} == {"engagement": {}, **b}),
    "same: every key of the first": _same(lambda a, b: all(k in b and b[k] == v for k, v in a.items())),
    "same: every key of the second": _same(lambda a, b: all(k in a and a[k] == v for k, v in b.items())),
    "same: other sources in any order": _same(lambda a, b: a == b or "also_from" in a and "also_from" in b
                                              and sorted(a["also_from"]) == sorted(b["also_from"])
                                              and _without(a, "also_from") == _without(b, "also_from")),
    "same: 3 is not 3.0": _same(lambda a, b: a == b and type(a.get("rank")) is type(b.get("rank"))),
    "same: 0.0 is not -0.0": _same(lambda a, b: a == b and (repr(a.get("rank")) == repr(b.get("rank")) or a["rank"] != 0
                                                          or type(a["rank"]) is not type(b["rank"]))),
    "same: ranks as doubles": _same(lambda a, b: _without(a, "rank") == _without(b, "rank")
                                    and (a.get("rank") == b.get("rank") or "rank" in a and "rank" in b and max(a["rank"], b["rank"]) < 10 ** 300
                                         and float(a["rank"]) == float(b["rank"]))),
}


# The rules on the order of keys. Any other one must show in what a row holds: a neighbour that moved a key by
# mistake would differ on lines that say nothing of its rule.
ON_ORDER = {"keys in the schema's order", "keys by name", "group and rank always last", "counts by name", "counts in the schema's order"}


def _held(kind: str, answer: str) -> str:
    """An answer without the order of its keys, numbers as they are written."""
    return json.dumps(json.loads(answer), sort_keys=True) if kind in GOLDENS.HOOKS and answer != "refused" else answer


@pytest.mark.parametrize("rule", NEIGHBOURS)
def test_the_golden_tells_a_rule_from_its_neighbour(rule):
    kinds, other = NEIGHBOURS[rule]
    lines = [(kind, answer, other(kind, text)) for kind, text, answer in ROWS if kind in kinds]
    differ = [line for line in lines if line[1] != line[2]]
    assert differ
    # Each line that differs does so by the rule: in what is held, or only in the order, but not some of both.
    assert {_held(kind, answer) == _held(kind, said) for kind, answer, said in differ} == {rule in ON_ORDER}


def test_the_neighbours_start_from_what_python_says():
    """Each way to ask a neighbour gives Python's own answer when it changes nothing, so a difference is the
    neighbour's."""
    for kinds, other in (_reads(lambda kind, i: i), _writes(lambda i: i), _flags(), _sort(store._sort_key), _entries(), _same(lambda a, b: a == b)):
        assert all(other(kind, text) == answer for kind, text, answer in ROWS if kind in kinds), kinds


def test_the_golden_has_each_key_missing_null_and_of_every_kind():
    asked = {(kind, text): answer for kind, text, answer in ROWS}
    for kind, keys in (("stored", [*GOLDENS.ROW, *GOLDENS.OPTIONAL]), ("page", GOLDENS.KEYS)):
        full = {k: {**GOLDENS.ROW, **GOLDENS.OPTIONAL, **GOLDENS.PAGE_ONLY}[k] for k in keys}
        for key in keys:
            missing = asked[kind, GOLDENS.spell({k: v for k, v in full.items() if k != key})]
            assert (missing == "refused") == (key in GOLDENS.ROW), (kind, key)
    for key in GOLDENS.KEYS:
        kind = "page" if key in GOLDENS.PAGE_ONLY else "stored"
        answers = {value: asked[kind, GOLDENS.spell({**GOLDENS.ROW, key: value})] for value in GOLDENS.ANY}
        assert (answers["null"] != "refused") == (key in ("summary", "score", "relevant", "same_as")), key
        assert len({a for a in answers.values() if a != "refused"}) >= (key != "type"), key


def test_the_golden_has_each_order_of_the_archive():
    asked = {(kind, text): answer for kind, text, answer in ROWS}
    assert len({tuple(order) for order in GOLDENS.ORDERS}) == len(GOLDENS.ORDERS) == 16
    for order in GOLDENS.ORDERS:
        text = GOLDENS.spell({**GOLDENS.ROW, **{k: GOLDENS.OPTIONAL[k] for k in order}})
        for kind in ("stored", "page"):
            assert list(json.loads(asked[kind, text]))[len(GOLDENS.ROW):] == order


def test_the_golden_has_what_the_row_check_must_still_refuse():
    """Each rule that the types leave out, in every key that has it, and the link: task 2c takes them up."""
    said = {json.loads(answer) for kind, _, answer in ROWS if kind == "later"}
    rules = {f"{path}: {store.SCHEMA_RULES[rule]} ({rule})" for key, spec in SCHEMA["properties"].items() if key not in GOLDENS.PAGE_ONLY
             for path, part in ((key, spec), (f"{key}/1", spec.get("items", {}))) for rule in part if rule in GOLDENS.LATER}
    assert rules <= said and all("link " in words for words in said - rules) and said - rules


def test_the_row_that_the_driver_tests_start_from_is_one_the_archive_takes():
    """NewsTest/Items.lean (`refusals`) makes its rows from the golden's first. If the row check refused that
    one, or one of the two it makes with another id and another title, a refusal would say nothing."""
    kind, text, answer = ROWS[0]
    assert kind == "stored" and answer != "refused"
    for old, new in [("", ""), ('"u:a"', '"u:b"'), ('"T"', '"U"')]:
        assert text.count(old) == 1 or not old
        assert store.row_problem(json.loads(text.replace(old, new)), store.Validator()) is None


# ---------- the Lean source and the schema ----------

def _names(what: str) -> dict[str, str]:
    """The names of a `Named` instance, by constructor."""
    block = re.search(rf"^instance : Named {re.escape(what)} where\n(.*?)\n\n", LEAN, re.M | re.S).group(1)
    return dict(re.findall(r'\| \.(\w+) => "(\w+)"', block))


def _arms(name: str) -> dict[str, str]:
    """The arms of a definition by cases on a key: the constructor and what stands after `=>`."""
    block = re.search(rf"^(?:@\[reducible\] )?def {re.escape(name)} : .*?\n(.*?)\n\n", LEAN, re.M | re.S).group(1)
    return {key.strip(" ."): value for keys, value in re.findall(r"^  \| (.*?) => (.*)$", block, re.M) for key in keys.split("|")}


def test_the_names_are_the_schemas():
    properties = SCHEMA["properties"]
    assert list(_names("ItemType").values()) == properties["type"]["enum"]
    assert list(_names("CountKey").values()) == list(properties["engagement"]["properties"])
    names = _names("(Key p)")
    assert set(names.values()) == set(properties)
    assert {name for key, name in names.items() if re.search(rf"^  \| {key} : Key true$", LEAN, re.M)} == set(GOLDENS.PAGE_ONLY)
    assert {name for key, name in names.items() if re.search(rf"^  \| {key} \{{p\}} : Key p$", LEAN, re.M)} == set(properties) - set(GOLDENS.PAGE_ONLY)


def test_the_required_keys_are_the_schemas():
    names = _names("(Key p)")
    arms = _arms("Key.required")
    assert arms.pop("_") == "true" and set(arms.values()) == {"false"}
    assert {name for key, name in names.items() if key not in arms} == set(SCHEMA["required"])


def test_the_type_of_each_key_is_the_schemas():
    arms = _arms("Key.Val")
    lean = {name: arms.get(key, arms["_"]) for key, name in _names("(Key p)").items()}

    def expected(key: str, spec: dict) -> str:
        if key in ("type", "engagement"):
            return {"type": "ItemType", "engagement": "Counts"}[key]
        if "const" in spec:
            assert spec["const"] is True
            return "Unit"
        kinds = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        kind = {"string": "String", "integer": "Score", "boolean": "Bool", "number": "Rank", "array": "Array String"}[kinds[0]]
        return f"Option {kind}" if kinds[1:] == ["null"] else kind

    assert lean == {key: expected(key, spec) for key, spec in SCHEMA["properties"].items()}


def test_the_limits_are_the_schemas():
    low, high = map(int, re.search(r"^structure Score where\n  val : Nat\n  low : (\d+) ≤ val\n  high : val ≤ (\d+)\n", LEAN, re.M).groups())
    assert (low, high) == (SCHEMA["properties"]["score"]["minimum"], SCHEMA["properties"]["score"]["maximum"])
    power = int(re.search(r"^structure Count where\n  val : Nat\n  high : val < 10 \^ (\d+)\n", LEAN, re.M).group(1))
    for spec in SCHEMA["properties"]["engagement"]["properties"].values():
        assert (spec["type"], spec["minimum"], spec["maximum"]) == ("integer", 0, 10 ** power - 1)


def test_the_modules_are_strict():
    assert {"lean/News/Json/Value.lean", *(f"lean/News/Items/{name}.lean" for name in ("Fields", "Item", "Order"))} <= set(strict_modules())

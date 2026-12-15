"""The single-function driver: Python's answer for one pure function at a time (D56).

    python -m news.eval < calls.jsonl > results.jsonl

Each input line is a JSON object `{"fn": NAME, "args": [...]}` (and optionally `"note"`, a text
that is ignored). Each gives one output line, in order: `{"ok": RESULT}`, or `{"error": KIND}` with
KIND one of the words in KINDS. The planned Lean backend gets a driver that reads the same lines
(`news-lean eval`), and the two outputs must be equal byte for byte. docs/LEAN_BACKEND.md ("The
single-function driver") lists the functions, what each takes and returns, and the rules of the kinds.

Lines end at `\\n` only. An output line is written as events.jsonl lines are (D55): key order kept,
every character outside ASCII as a `\\u` escape, `, ` and `: ` between items; each is flushed as it
is written, so a client may send one call and wait for its answer. Exit status 0 when every line
got its answer; 1, at once, when a function fails in a way no kind names (a fault in the driver or
the function: its line number and the error's type go to standard error).
"""

from __future__ import annotations

import json
import math
import re
import sys
from datetime import datetime, timezone
from typing import Any, BinaryIO, Callable

from news import claude, dedup, keywords, rank, store, util
from news.groups import group_ids
from news.sources.feed import title_starts_with
from news.store import _no_repeated_keys
from news.util import COUNT_DIGITS

BAD_LINE = "bad_line"
UNKNOWN_FUNCTION = "unknown_function"
BAD_ARGUMENTS = "bad_arguments"
BAD_LINK = "bad_link"
KINDS = (BAD_LINE, UNKNOWN_FUNCTION, BAD_ARGUMENTS, BAD_LINK)

MAX_DEPTH = 20  # objects and arrays nested in a line, the line's own object included


class Refusal(Exception):
    """A call answered with an error kind instead of a result."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


# ---------- reading a line ----------

class _Deferred:
    """A number the archive's rule refuses (one with a fraction or an exponent, or a whole number of
    more than 18 digits), kept as written: a bad line, except as the `rank` of an item of the
    document `rank_document` takes (`_ranks_read`)."""

    def __init__(self, text: str):
        self.text = text


def _whole(text: str) -> int | _Deferred:
    if len(text.lstrip("-")) > COUNT_DIGITS:
        return _Deferred(text)
    return int(text)


def _not_finite(text: str) -> Any:
    raise ValueError("NaN or an infinity")


def _ranks_read(value: Any) -> None:
    """Turn each `_Deferred` at `args[0].items[*].rank` of a `rank_document` call into its float,
    in place, when that is finite: the rank a published document holds, which the function leaves
    out and works out again. Every other `_Deferred` stays, and makes the line a bad one."""
    if not (isinstance(value, dict) and value.get("fn") == "rank_document" and isinstance(value.get("args"), list)
            and value["args"] and isinstance(value["args"][0], dict)
            and isinstance(value["args"][0].get("items"), list)):
        return
    for item in value["args"][0]["items"]:
        if isinstance(item, dict) and isinstance(item.get("rank"), _Deferred):
            number = float(item["rank"].text)
            if math.isfinite(number):
                item["rank"] = number


def _too_deep(value: Any) -> bool:
    """Whether objects and arrays nest more than MAX_DEPTH deep in `value`, or a `_Deferred` is
    left in it, checked without recursion, so any depth the JSON reader accepted can be counted."""
    stack = [(value, 1)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, _Deferred):
            return True
        if isinstance(v, (dict, list)):
            if depth > MAX_DEPTH:
                return True
            stack.extend((x, depth + 1) for x in (v.values() if isinstance(v, dict) else v))
    return False


def read_call(line: bytes) -> tuple[str, list[Any]]:
    """The function name and arguments of one line, or Refusal(bad_line): the line is not UTF-8,
    not one JSON object (a repeated key counts as not JSON), holds a number with a fraction or an
    exponent, or a whole number of more than 18 digits (the archive's number rule, D51; except a
    finite `rank` in `rank_document`'s document), NaN or Infinity, a text with a lone surrogate
    (an unpaired `\\ud800` escape), or objects and arrays nested deeper than MAX_DEPTH; or its
    object has a key other than `fn`, `args` and `note`, or lacks `fn` or `args`, or `fn` is not a
    text, `args` not an array, or `note` not a text."""
    try:
        text = line.decode("utf-8")
        value = json.loads(text, object_pairs_hook=_no_repeated_keys, parse_int=_whole,
                           parse_float=_Deferred, parse_constant=_not_finite)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise Refusal(BAD_LINE) from None
    _ranks_read(value)
    if _too_deep(value) or util.unwritable_text(value):
        raise Refusal(BAD_LINE)
    if not isinstance(value, dict) or set(value) - {"fn", "args", "note"} or not {"fn", "args"} <= set(value):
        raise Refusal(BAD_LINE)
    if not isinstance(value["fn"], str) or not isinstance(value["args"], list):
        raise Refusal(BAD_LINE)
    if not isinstance(value.get("note", ""), str):
        raise Refusal(BAD_LINE)
    return value["fn"], value["args"]


# ---------- what an argument must be ----------

_VALIDATOR: store.Validator | None = None


def _validator() -> store.Validator:
    global _VALIDATOR
    if _VALIDATOR is None:
        _VALIDATOR = store.Validator()
    return _VALIDATOR


def _need(ok: bool) -> None:
    if not ok:
        raise Refusal(BAD_ARGUMENTS)


def _args(args: list[Any], n: int) -> list[Any]:
    _need(len(args) == n)
    return args


def _text(v: Any) -> str:
    _need(isinstance(v, str))
    return v


def _text_or_null(v: Any) -> str | None:
    _need(v is None or isinstance(v, str))
    return v


def _whole_from(v: Any, low: int) -> int:
    _need(isinstance(v, int) and not isinstance(v, bool) and v >= low)
    return v


def _texts(v: Any, *, non_empty: bool = False) -> list[str]:
    _need(isinstance(v, list) and all(isinstance(t, str) and (t or not non_empty) for t in v))
    return v


def _text_map(v: Any, *, non_empty: bool = False) -> dict[str, str]:
    _need(isinstance(v, dict) and all(isinstance(t, str) and (t or not non_empty) for t in v.values()))
    return v


_ID: re.Pattern[str] | None = None


def _item_ids() -> re.Pattern[str]:
    """The schema's rule for an item id, used as the schema check uses it (`re.search`, where `$`
    also matches before a final line break)."""
    global _ID
    if _ID is None:
        schema = json.loads(store.SCHEMA_PATH.read_text(encoding="utf-8"))
        _ID = re.compile(schema["$defs"]["item"]["properties"]["id"]["pattern"])
    return _ID


def _groups(v: Any) -> dict[str, str] | None:
    """null, or an object from item id to item id (the lead's), both by the schema's id rule."""
    if v is None:
        return None
    ids = _item_ids()
    _need(isinstance(v, dict) and all(isinstance(t, str) and ids.search(k) and ids.search(t) for k, t in v.items()))
    return v


def _item(v: Any) -> dict[str, Any]:
    """A row the archive would store: `row_problem` finds nothing (the item schema, as the only row
    of a month file, so no `group` or `rank`; a link that normalises; texts that can be written)."""
    _need(isinstance(v, dict) and store.row_problem(v, _validator()) is None)
    return v


def _items(v: Any) -> list[dict[str, Any]]:
    """A list of rows with no id twice, as the archive holds them."""
    _need(isinstance(v, list))
    rows = [_item(i) for i in v]
    ids = [i["id"] for i in rows]
    _need(len(set(ids)) == len(ids))
    return rows


def _document(v: Any) -> dict[str, Any]:
    """A published document, as `news_document` or `hidden_document` makes it: the schema of
    news.json and hidden.json (no `month`), and items that are rows once `group` and `rank` are
    left out, with no id twice."""
    _need(isinstance(v, dict) and "month" not in v and not _validator().errors(v))
    _items([{k: x for k, x in i.items() if k not in ("group", "rank")} for i in v["items"]])
    return v


def _platform(v: Any) -> Callable[[str], str]:
    """The platform map as data: a source id to its platform (non-empty text); a source id not in
    the map is its own platform, as `rank.platform_of` reads a source with no `platform` setting
    or one no longer in the config."""
    platforms = _text_map(v, non_empty=True)
    return lambda source_id: platforms.get(source_id, source_id)


def _link(fn: Callable[[str], str], url: str) -> str:
    """`fn` on a link, or Refusal(bad_link) where `normalize_url` refuses it (docs/LEAN_BACKEND.md
    gives the rule). Only that call is guarded: `fn` runs outside it, so a failure after the link
    normalised (such as in hashing) is a fault, not a refusal."""
    try:
        dedup.normalize_url(url)
    except ValueError:
        raise Refusal(BAD_LINK) from None
    return fn(url)


def _instant(dt: datetime | None) -> str | None:
    """A time `parse_iso` read, to the microsecond, in UTC: `YYYY-MM-DDTHH:MM:SS.ffffffZ`."""
    if dt is None:
        return None
    d = dt.astimezone(timezone.utc)
    return f"{d.year:04d}-{d:%m-%dT%H:%M:%S}.{d.microsecond:06d}Z"


def _sorted_map(m: dict[str, Any]) -> dict[str, Any]:
    """A map whose order nothing reads, by key in code-point order."""
    return dict(sorted(m.items()))


# ---------- the adapters, one per function ----------

def _normalize_url(args: list[Any]) -> Any:
    (url,) = _args(args, 1)
    return _link(dedup.normalize_url, _text(url))


def _make_id(args: list[Any]) -> Any:
    (url,) = _args(args, 1)
    return _link(dedup.make_id, _text(url))


def _link_id(args: list[Any]) -> Any:
    (url,) = _args(args, 1)
    return _link(dedup.link_id, _text(url))


def _normalize_title(args: list[Any]) -> Any:
    (title,) = _args(args, 1)
    return dedup.normalize_title(_text(title))


def _title_key(args: list[Any]) -> Any:
    (title,) = _args(args, 1)
    return dedup.title_key(_text(title))


REFERENCE_DIGITS = 4300  # CPython's default limit on converting digits to a number
_LONG_REFERENCE = re.compile("&#[0-9]{%d}" % (REFERENCE_DIGITS + 1))
# The steps strip_html takes before html.unescape, as news/util.py has them.
_BREAKS = re.compile(r"(?i)<br\s*/?>|</p>|</li>|</div>")


def _unescaped(fn: Callable[[str | None], str], text: str | None, tags: bool) -> str:
    """`fn` (strip_html, with `tags`, or clean_line) on `text`, or Refusal(bad_arguments) when the
    text `html.unescape` gets (for strip_html, once its tags are taken out) holds `&#` and more than
    4,300 decimal digits, which CPython's default limit refuses to convert (a follow-up in D56).
    Decided by that rule on the text, before the call; the call then runs with no limit on
    converting digits, so the answer does not depend on the interpreter's own setting."""
    if text is not None:
        unescaped = util._TAG_RE.sub("", _BREAKS.sub(" ", text)) if tags else text
        if _LONG_REFERENCE.search(unescaped):
            raise Refusal(BAD_ARGUMENTS)
    get_limit = getattr(sys, "get_int_max_str_digits", None)
    if get_limit is None:  # a Python with no such limit
        return fn(text)
    limit = get_limit()
    sys.set_int_max_str_digits(0)
    try:
        return fn(text)
    finally:
        sys.set_int_max_str_digits(limit)


def _strip_html(args: list[Any]) -> Any:
    (text,) = _args(args, 1)
    return _unescaped(util.strip_html, _text_or_null(text), True)


def _clean_line(args: list[Any]) -> Any:
    (text,) = _args(args, 1)
    return _unescaped(util.clean_line, _text_or_null(text), False)


def _truncate(args: list[Any]) -> Any:
    text, limit = _args(args, 2)
    return util.truncate(_text(text), _whole_from(limit, 1))


def _item_matches(args: list[Any]) -> Any:
    phrases, item = _args(args, 2)
    return keywords.item_matches(_item(item), keywords.compile_keywords(_texts(phrases)))


def _title_starts_with(args: list[Any]) -> Any:
    text, phrases = _args(args, 2)
    return title_starts_with(_text(text), _texts(phrases, non_empty=True))


def _parse_iso(args: list[Any]) -> Any:
    """Refusal(bad_arguments) for a date `fromisoformat` reads whose offset takes it outside years
    1 to 9999 in UTC, where `parse_iso` raises OverflowError (a follow-up in D56)."""
    (text,) = _args(args, 1)
    try:
        return _instant(util.parse_iso(_text_or_null(text)))
    except OverflowError:
        raise Refusal(BAD_ARGUMENTS) from None


def _sort_newest_first(args: list[Any]) -> Any:
    (items,) = _args(args, 1)
    return store.sort_newest_first(_items(items))


def _with_coverage(args: list[Any]) -> Any:
    target, incoming = _args(args, 2)
    return rank.with_coverage(_item(target), _item(incoming))


def _group_ids(args: list[Any]) -> Any:
    (items,) = _args(args, 1)
    return _sorted_map(group_ids(_items(items)))


def _point_units(args: list[Any]) -> Any:
    lead, members, platform = _args(args, 3)
    lead, members = _item(lead), _items(members)
    _need(len(members) > 0)
    return rank.point_units(lead, members, _platform(platform))


def _rank_document(args: list[Any]) -> Any:
    doc, platform = _args(args, 2)
    doc, lookup = _document(doc), _platform(platform)
    unranked = rank.rank_document(doc, lookup)
    return {"document": doc, "unranked": unranked}


def _news_document(args: list[Any]) -> Any:
    items, groups = _args(args, 2)
    return store.news_document(_items(items), _groups(groups))


def _hidden_document(args: list[Any]) -> Any:
    (items,) = _args(args, 1)
    return store.hidden_document(_items(items))


def _search_document(args: list[Any]) -> Any:
    items, synonyms, groups = _args(args, 3)
    items = _items(items)
    _need(isinstance(synonyms, list) and all(isinstance(g, list) for g in synonyms))
    for g in synonyms:
        _texts(g)
    return store.search_document(items, synonyms, _groups(groups))


def _accept_matches(args: list[Any]) -> Any:
    answers, check, sent = _args(args, 3)
    _need(isinstance(answers, list) and all(isinstance(a, list) and len(a) == 2 for a in answers))
    for a in answers:
        _texts(a)
    check = _items(check)
    _need(isinstance(sent, dict))
    sent = {k: _item(v) for k, v in sent.items()}
    # As the run builds it: each row under its own id, and each checked row the one sent.
    _need(all(row["id"] == k for k, row in sent.items()))
    _need(all(sent.get(i["id"]) == i for i in check))
    matches, errors = claude.accept_matches([(a[0], a[1]) for a in answers], check, sent)
    return {"matches": _sorted_map(matches), "errors": errors}


# The functions of the plan for phase 0c, by the name a line gives.
ADAPTERS: dict[str, Callable[[list[Any]], Any]] = {
    "normalize_url": _normalize_url,
    "make_id": _make_id,
    "link_id": _link_id,
    "normalize_title": _normalize_title,
    "title_key": _title_key,
    "strip_html": _strip_html,
    "clean_line": _clean_line,
    "truncate": _truncate,
    "item_matches": _item_matches,
    "title_starts_with": _title_starts_with,
    "parse_iso": _parse_iso,
    "sort_newest_first": _sort_newest_first,
    "with_coverage": _with_coverage,
    "group_ids": _group_ids,
    "point_units": _point_units,
    "rank_document": _rank_document,
    "news_document": _news_document,
    "hidden_document": _hidden_document,
    "search_document": _search_document,
    "accept_matches": _accept_matches,
}


# ---------- the driver ----------

def answer(line: bytes) -> dict[str, Any]:
    """`{"ok": result}` or `{"error": kind}` for one input line (without its `\\n`). Any other
    exception is a fault, and propagates."""
    try:
        fn, args = read_call(line)
        adapter = ADAPTERS.get(fn)
        if adapter is None:
            raise Refusal(UNKNOWN_FUNCTION)
        return {"ok": adapter(args)}
    except Refusal as r:
        return {"error": r.kind}


def dumps(value: Any) -> str:
    """One output line, without its `\\n`: as events.jsonl lines are written (D55)."""
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


def run(source: BinaryIO, out: BinaryIO, err: Any = sys.stderr) -> int:
    """Answer each line of `source` on `out`, one at a time. A binary stream's lines end at `\\n`
    only, and a final `\\n` ends the last line rather than starting an empty one."""
    for n, raw in enumerate(source, 1):
        line = raw[:-1] if raw.endswith(b"\n") else raw
        try:
            result = dumps(answer(line))
        except Exception as e:  # a fault: no kind names it, so no line is written for it
            print(f"[eval] line {n}: the call failed in a way no error kind names ({type(e).__name__}); stopped",
                  file=err)
            out.flush()
            return 1
        out.write(result.encode("ascii") + b"\n")
        out.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv if argv is not None else sys.argv[1:]:
        print("usage: python -m news.eval < calls.jsonl > results.jsonl (no arguments)", file=sys.stderr)
        return 2
    return run(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    raise SystemExit(main())

"""Read and write the files under data/: archive, news.json, search.json, meta.json."""

from __future__ import annotations

import contextlib
import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import jsonschema

from news.config import ROOT
from news.dedup import make_id
from news.util import COUNT_DIGITS, LINK_LIMIT, NAME_LIMIT, clip, parse_iso, path_segment, quoted, unwritable_text

SCHEMA_PATH = ROOT / "schema" / "news.schema.json"
NEWS_LIMIT = 300
HIDDEN_LIMIT = 300
SEARCH_TEXT_LIMIT = 300
SEARCH_FIELDS = ["id", "type", "source", "title", "url", "published", "text", "authors", "source_id", "group"]


class SchemaError(ValueError):
    """An item file failed the schema check; nothing was written."""


PATH_LIMIT = 100  # characters of a field's path in a schema warning

# A failed schema keyword in our own words, for the warning about a skipped row: jsonschema's
# message quotes the value as Python writes it, which another backend could not reproduce.
SCHEMA_RULES = {
    "type": "has the wrong type",
    "required": "is missing",
    "additionalProperties": "is not allowed",
    "enum": "is not one of the allowed values",
    "const": "is not the allowed value",
    "pattern": "does not match the allowed pattern",
    "format": "is not in the allowed format",
    "minLength": "is too short",
    "maxLength": "is too long",
    "minimum": "is below the minimum",
    "maximum": "is above the maximum",
    "minItems": "has too few entries",
    "maxItems": "has too many entries",
    "uniqueItems": "has repeated entries",
    "anyOf": "matches none of the allowed forms",
    "not": "is not allowed here",
}


def schema_problem(error: jsonschema.ValidationError, prefix: tuple[Any, ...] = ()) -> str:
    """`{path}: {rule} ({keyword})` for one schema error, with the path taken below `prefix`
    ("item" when it is the row itself). A missing field, a field the schema does not allow (the
    first in code-point order, whatever the row's order), or a field a forbidden form requires
    (`not` with `required`, as for `group` in a month file; the first in the schema's order) is
    named in the path. Each name in the path is escaped as JSON escapes a string's characters
    (`path_segment`), and the path is cut to PATH_LIMIT characters."""
    path = list(error.path)
    if path[:len(prefix)] == list(prefix):
        path = path[len(prefix):]
    instance = error.instance
    if error.validator == "required" and isinstance(instance, dict):
        path += [next((f for f in error.validator_value if f not in instance), "")]
    elif error.validator == "additionalProperties" and isinstance(instance, dict):
        allowed = error.schema.get("properties", {}) if isinstance(error.schema, dict) else {}
        path += sorted(f for f in instance if f not in allowed)[:1]
    elif error.validator == "not" and isinstance(instance, dict) and isinstance(error.validator_value, dict):
        forms = error.validator_value.get("anyOf", [error.validator_value])
        named = [f for form in forms if isinstance(form, dict) for f in form.get("required", []) if f in instance]
        path += named[:1]
    where = clip("/".join(path_segment(p) for p in path), PATH_LIMIT) or "item"
    rule = SCHEMA_RULES.get(str(error.validator), "breaks a rule of the schema")
    return f"{where}: {rule} ({error.validator})"


def _sort_key(item: dict[str, Any]) -> tuple[str, str]:
    return (item["published"], item["id"])


def sort_newest_first(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=_sort_key, reverse=True)


def dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def write_if_changed(path: Path, text: str | bytes) -> bool:
    """Write only when the content differs, so unchanged files keep a clean git diff. Text is
    written as UTF-8, and the file's bytes are compared, not its text: read as text, a file
    that differs only in line endings (CRLF) would pass as unchanged and never be rewritten.
    A link in the file's place is replaced by a file, whatever it leads to (D62)."""
    data = text.encode("utf-8") if isinstance(text, str) else text
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    _replace_file(path, data)
    return True


def _replace_file(path: Path, data: bytes) -> None:
    """Put `data` at `path` in one step: written to a new file beside it, which then takes its
    place. The new file's name is random and must be free ("x" creates the file or fails, and
    follows no link), so nothing already in the folder is written through (D62)."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    f = open(tmp, "xb")
    try:
        with f:
            f.write(data)
        tmp.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):  # the first error is the one to raise
            tmp.unlink()  # made by this call
        raise


def encode_outputs(outputs: list[tuple[str, str]]) -> list[tuple[str, bytes]]:
    """Every output as UTF-8, before the first file is replaced: a text that cannot be written
    (a lone surrogate) stops the run with every file as it was, instead of after some files
    were already replaced."""
    encoded = []
    for name, text in outputs:
        try:
            encoded.append((name, text.encode("utf-8")))
        except UnicodeEncodeError as e:
            raise ValueError(f"{name} cannot be written as UTF-8 ({e}); no file was written") from e
    return encoded


class Validator:
    def __init__(self, schema_path: Path | None = None):
        # SCHEMA_PATH is read at each call, so a recording or replay can point every validator of
        # its run at the schema copy in its bundle (news/record.py, D55).
        schema = json.loads((schema_path or SCHEMA_PATH).read_text(encoding="utf-8"))
        self._v = jsonschema.Draft202012Validator(schema)
        item_schema = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": "#/$defs/item"}
        self._item = jsonschema.Draft202012Validator(item_schema)

    def item_error(self, item: dict[str, Any]) -> str | None:
        """First schema error of one item, or None if it is valid."""
        err = next(iter(self._item.iter_errors(item)), None)
        if err is None:
            return None
        where = "/".join(str(p) for p in err.path) or "item"
        return f"{where}: {err.message}"[:200]

    def errors(self, doc: dict[str, Any]) -> list[jsonschema.ValidationError]:
        """The schema errors of a document, by path (`check` names the first)."""
        return sorted(self._v.iter_errors(doc), key=lambda e: list(e.path))

    def check(self, doc: dict[str, Any], label: str) -> None:
        errors = self.errors(doc)
        if errors:
            first = errors[0]
            where = "/".join(str(p) for p in first.path)
            path = list(first.path)
            rows = doc.get("items") if isinstance(doc, dict) else None
            if len(path) >= 2 and path[0] == "items" and isinstance(path[1], int) and isinstance(rows, list) and path[1] < len(rows):
                row = rows[path[1]]
                where += f" (item {row.get('id')})" if isinstance(row, dict) and row.get("id") else f" (item number {path[1]})"
            raise SchemaError(f"{label}: {len(errors)} schema error(s); first at {where}: {first.message}")


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """For json.loads: a key given twice in one object (json keeps the last, silently)."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"key {quoted(key, NAME_LIMIT)} appears twice in one object")
        out[key] = value
    return out


class _NotAStoredNumber:
    """A number in an archive file that no stored field holds: one written with a fraction or an
    exponent (scores and counts are whole numbers, and Python would round a large one, while a
    reader that keeps numbers exact would not), NaN or Infinity, or a whole number of more than
    COUNT_DIGITS digits (which Python would otherwise read as text, so it could pass as a title).
    The schema check rejects it where it stands, naming the field."""

    def __init__(self, text: str):
        self.text = text

    def __repr__(self) -> str:
        shown = self.text if len(self.text) <= 30 else self.text[:30] + "…"
        return f"the number {shown} (not a whole number of at most {COUNT_DIGITS} digits)"


def _stored_int(text: str) -> int | _NotAStoredNumber:
    return int(text) if len(text.lstrip("-")) <= COUNT_DIGITS else _NotAStoredNumber(text)


def _stored_row_problem(item: dict[str, Any]) -> str | None:
    """Why a schema-valid row cannot be carried by a run, or None: a text that cannot be written
    as UTF-8 (a lone surrogate, which would stop the run when its month is written), or a link
    that does not normalise (each run works out every stored item's current id from its link)."""
    where = unwritable_text(item)
    if where:
        return f"{where} cannot be written as UTF-8"
    try:
        make_id(item["url"])
    except ValueError:  # Python's message is left out, as for a bad link at intake
        return f"link {quoted(item['url'], LINK_LIMIT)} does not normalise"
    return None


def row_problem(item: Any, validator: Validator) -> str | None:
    """Why the checked archive loader would refuse `item` as a stored row, or None. The row is
    written and read back as the loader reads a month file (repeated keys, numbers with a
    fraction or an exponent, NaN, more than COUNT_DIGITS digits), checked as the only row of a
    month file (the month's schema also forbids fields such as `group` and `rank`, which only
    the page files carry), then for its texts and its link. Incoming rows and held-back copies
    from `seen.json` pass this before they are stored, so a run never writes a month the next
    run cannot load. The answer is in our own words (`schema_problem` for a schema error)."""
    where = unwritable_text(item)
    if where:
        return f"{where} cannot be written as UTF-8"
    try:
        text = json.dumps(item)
    except (TypeError, ValueError):  # a value JSON has no form for, such as a set
        return "the row cannot be written as JSON"
    try:
        reread = json.loads(text, object_pairs_hook=_no_repeated_keys, parse_int=_stored_int,
                            parse_float=_NotAStoredNumber, parse_constant=_NotAStoredNumber)
    except ValueError as e:  # json.dumps wrote the text, so only our own check of keys can refuse it
        return str(e)
    published = reread.get("published") if isinstance(reread, dict) else None
    month = published[:7] if isinstance(published, str) else "0000-00"
    errors = validator.errors({"version": 1, "month": month, "items": [reread]})
    if errors:
        return schema_problem(errors[0], ("items", 0))
    return _stored_row_problem(reread)


class Archive:
    """Every kept item, one file per month of `published`, never trimmed."""

    def __init__(self, data_dir: Path, validator: Validator | None = None):
        """With a validator, every month file is checked as it is read, before the run does
        anything else: a hand edit that breaks a file (a misspelt or repeated "items", a stray
        field, an item id used twice, a number written as a decimal or too long to be a count,
        a link that does not normalise, a text that cannot be written as UTF-8) stops the run
        instead of losing rows or changing values, which the next write of that month would
        make permanent. An archive folder that is a link is refused: the run would write
        through it (D62)."""
        self.dir = data_dir / "archive"
        if self.dir.is_symlink() or (self.dir.exists() and not self.dir.is_dir()):
            raise SchemaError("archive: a link or not a folder")
        self.months: dict[str, dict[str, dict[str, Any]]] = {}
        self.dirty: set[str] = set()
        where: dict[str, str] = {}  # item id -> the file and position it was first read at
        if self.dir.exists():
            for f in sorted(self.dir.glob("*.json")):
                text = f.read_text(encoding="utf-8")
                if validator is None:
                    doc = json.loads(text)
                else:
                    label = f"archive/{f.name}"
                    try:
                        doc = json.loads(text, object_pairs_hook=_no_repeated_keys, parse_int=_stored_int,
                                         parse_float=_NotAStoredNumber, parse_constant=_NotAStoredNumber)
                    except ValueError as e:
                        raise SchemaError(f"{label}: {e}") from e
                    validator.check(doc, label)
                    if doc.get("month") != f.stem:
                        raise SchemaError(f"{label}: month {quoted(doc.get('month'))} does not match the file name")
                    for n, i in enumerate(doc["items"]):
                        if i["id"] in where:
                            raise SchemaError(f"{label}: item {i['id']} (number {n}) is also at {where[i['id']]}")
                        where[i["id"]] = f"{label} number {n}"
                        problem = _stored_row_problem(i)
                        if problem:
                            raise SchemaError(f"{label}: item {quoted(i['id'])} (number {n}): {problem}")
                self.months[f.stem] = {i["id"]: i for i in doc.get("items", [])}

    @staticmethod
    def month_of(item: dict[str, Any]) -> str:
        return item["published"][:7]

    def get(self, item_id: str) -> dict[str, Any] | None:
        for items in self.months.values():
            if item_id in items:
                return items[item_id]
        return None

    def put(self, item: dict[str, Any]) -> None:
        """Add a new item or replace an existing one with the same id."""
        self.remove(item["id"])
        month = self.month_of(item)
        self.months.setdefault(month, {})[item["id"]] = item
        self.dirty.add(month)

    def remove(self, item_id: str) -> bool:
        for month, items in self.months.items():
            if item_id in items:
                del items[item_id]
                self.dirty.add(month)
                return True
        return False

    def all_items(self) -> list[dict[str, Any]]:
        return sort_newest_first([i for items in self.months.values() for i in items.values()])

    def pending(self, now: datetime, retry_days: int) -> list[dict[str, Any]]:
        """Items Claude has not judged yet that are still young enough to retry."""
        cut = now - timedelta(days=retry_days)
        return [i for i in self.all_items() if i.get("relevant") is None and (parse_iso(i["fetched"]) or now) >= cut]

    def documents(self) -> dict[str, dict[str, Any]]:
        return {
            month: {"version": 1, "month": month, "items": sort_newest_first(list(items.values()))}
            for month, items in sorted(self.months.items())
        }


def is_hidden(item: dict[str, Any]) -> bool:
    """Judged off topic by Claude (from a source that is not trusted)."""
    return item.get("hidden") is True


def _document(items: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    items = sort_newest_first(items)[:limit]
    # "updated" is the newest fetch time among the items, not the run time, so a
    # run that finds nothing new leaves the file byte-for-byte unchanged.
    updated = max((i["fetched"] for i in items), default=None)
    return {"version": 1, "updated": updated, "items": items}


def news_document(archive_items: list[dict[str, Any]], groups: dict[str, str] | None = None) -> dict[str, Any]:
    """The newest items the page shows: everything except hidden items.

    `groups` maps the id of each grouped item to its group's lead (news.groups). A group
    counts as one entry toward NEWS_LIMIT, placed by its newest item, and brings all its
    items, each marked with `group`, the lead's id."""
    visible = sort_newest_first([i for i in archive_items if not is_hidden(i)])
    if not groups:
        return _document(visible, NEWS_LIMIT)
    members: dict[str, list[dict[str, Any]]] = {}
    for i in visible:
        if i["id"] in groups:
            members.setdefault(groups[i["id"]], []).append(i)
    chosen: list[dict[str, Any]] = []
    entries: set[str] = set()
    for i in visible:
        if len(entries) >= NEWS_LIMIT:
            break
        lead = groups.get(i["id"])
        key = lead or i["id"]
        if key in entries:
            continue
        entries.add(key)
        if lead:
            chosen.extend(dict(m, group=lead) for m in members[lead])
        else:
            chosen.append(i)
    return _document(chosen, len(chosen))


def hidden_document(archive_items: list[dict[str, Any]]) -> dict[str, Any]:
    """The newest hidden items, which the page loads only when asked to show them."""
    return _document([i for i in archive_items if is_hidden(i)], HIDDEN_LIMIT)


def search_document(archive_items: list[dict[str, Any]], synonyms: list[list[str]],
                    groups: dict[str, str] | None = None) -> dict[str, Any]:
    """Every visible item for the search box. `group` is the lead's id for a grouped item,
    otherwise empty, so a hit on any item can show its whole group."""
    groups = groups or {}
    rows = []
    for i in sort_newest_first(archive_items):
        if is_hidden(i):
            continue
        text = (i.get("summary") or i.get("source_text") or "")[:SEARCH_TEXT_LIMIT]
        authors = ", ".join(i.get("authors", [])[:5])
        rows.append([i["id"], i["type"], i["source"], i["title"], i["url"], i["published"], text, authors, i["source_id"],
                     groups.get(i["id"], "")])
    return {"version": 1, "fields": SEARCH_FIELDS, "rows": rows, "synonyms": synonyms}


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))

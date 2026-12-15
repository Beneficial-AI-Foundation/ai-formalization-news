"""Load config/sources.yaml and config/search_synonyms.yaml.

Both files are read in a subset of YAML (`SubsetLoader`), and every setting is checked against
one table (`SETTINGS`), so that the Lean backend (#18), which has its own reader, accepts exactly
the files this one accepts and resolves the same values from them (`resolved_settings`). A file
outside the rules stops the run before anything is fetched. A setting's error names the file,
the source or section and the key; a YAML error names the file and line, and also the section,
source and key when the reader has got that far.

`python -m news.config` loads both files and says whether they are valid, without fetching.
"""

from __future__ import annotations

import argparse
import copy
import ipaddress
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from news.keywords import compile_keywords

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "sources.yaml"
SYNONYMS_PATH = ROOT / "config" / "search_synonyms.yaml"

TYPES = ("paper", "lean", "news", "blog", "social")
KINDS = ("feed", "arxiv", "arxiv_rss", "github_releases", "github_repos", "hackernews", "hf_papers", "zulip")
FILTERS = ("none", "keywords")
EVERY = ("1h", "6h", "daily")
SECTIONS = ("site", "keywords", "claude", "sources")

# Fields every source has; its other settings are kept in `params`. `note` is free text for
# maintainers: it is checked like any setting, but not kept.
_BASE_FIELDS = {"id", "name", "kind", "type", "url", "enabled", "filter", "every", "note"}


class ConfigError(ValueError):
    """Raised when config/sources.yaml or config/search_synonyms.yaml is not valid."""


@dataclass
class Source:
    id: str
    name: str
    kind: str
    type: str
    url: str | None = None
    enabled: bool = False
    filter: str = "none"
    every: str = "1h"
    params: dict[str, Any] = field(default_factory=dict)

    def param(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)


@dataclass
class ClaudeSettings:
    model: str = "claude-haiku-5-5"
    effort: str = "low"
    max_items_per_run: int = 100
    max_tokens: int = 16000
    retry_days: int = 3


@dataclass
class Config:
    sources: list[Source]
    keywords: list[str]
    claude: ClaudeSettings
    site: dict[str, str]

    @property
    def enabled_sources(self) -> list[Source]:
        return [s for s in self.sources if s.enabled]

    def source(self, source_id: str) -> Source:
        for s in self.sources:
            if s.id == source_id:
                return s
        raise KeyError(source_id)


# ---------- the YAML subset ----------

_STR = "tag:yaml.org,2002:str"
# Plain (unquoted) values that YAML 1.1 reads as something other than text, and the one way each
# may be written. PyYAML reads yes, no, on, off, true and false as booleans when written in
# lower case, with a capital or in capitals (so yEs stays text), ~, Null and NULL as null, and
# 017 (as 15), 0x1F, 1_000, 1:30 (as 90) and +5 as numbers; refusing those means a second
# reader needs only these forms. 09 and 1e3 are text to PyYAML, so they stay text.
_ONE_FORM = {
    "tag:yaml.org,2002:bool": (re.compile(r"true|false"), "a boolean", "write true or false"),
    "tag:yaml.org,2002:null": (re.compile(r"(null)?"), "null", "write null, or leave the value out"),
    "tag:yaml.org,2002:int": (re.compile(r"-?(0|[1-9][0-9]*)"), "a number",
                              "write a whole number in decimal, without a leading zero or a + sign"),
}
# Plain values of the other types PyYAML resolves (dates are left out below, so read as text).
_NEVER = {
    "tag:yaml.org,2002:float": "a number with a fraction or an exponent (settings take whole numbers)",
    "tag:yaml.org,2002:merge": "a merge key",
    "tag:yaml.org,2002:value": "a value key",
}


class SubsetError(yaml.MarkedYAMLError):
    """A file outside the YAML subset the config files may use."""


class SubsetLoader(yaml.SafeLoader):
    """PyYAML's safe loader, cut down to the YAML the config files and their tests use: one
    document of mappings and lists, in block or flow form, comments, and plain, quoted and
    block (`|`, `>`) texts, whole numbers, booleans and null, each written one way.

    Refused, with the line: aliases, anchors and tags (`*a`, `&a`, `!!str`); directives
    (`%YAML`, `%TAG`); document markers (`---`, `...`), even around a single document, so a
    second document cannot be written either; complex keys (`? key`); a key given twice in one
    mapping (PyYAML would keep the last); a key that is not text; merge keys (`<<`); floats;
    the YAML 1.1 spellings of booleans, null and numbers; a number with more digits than any
    setting takes; and a text that cannot be written as UTF-8, such as an escaped surrogate
    (`"\\ud83d\\ude80"`, which JSON would read as one emoji: write the character itself). Dates
    are read as text.

    The refusals made while composing name the nearest section, source and key as well; those
    the scanner makes (directives, markers, complex keys, syntax) name only the line, since the
    scanner reads ahead of what has been composed.
    """

    # Dates are read as text: YAML 1.1 reads 2026-11-24 as a date, which a second reader
    # would have to copy, and the code reads such settings as text anyway.
    yaml_implicit_resolvers = {
        first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._path: list[str | int] = []  # keys and list positions down to the node being composed
        self._ids: dict[int, str] = {}  # a source's position in `sources` -> its id, once read

    # Directives, document markers and complex keys are refused by the scanner where it meets
    # them, so the error has their line (Jin's ruling of 10 Dec 2026: keep the forms the files
    # use, refuse the rest).
    def fetch_directive(self) -> None:
        raise SubsetError(None, None, "directives (%YAML, %TAG) are not allowed", self.get_mark())

    def fetch_document_start(self) -> None:
        raise SubsetError(None, None, "document markers (---) are not allowed; the file is one document",
                          self.get_mark())

    def fetch_document_end(self) -> None:
        raise SubsetError(None, None, "document markers (...) are not allowed; the file is one document",
                          self.get_mark())

    def fetch_key(self) -> None:
        raise SubsetError(None, None, "complex keys (? key) are not allowed", self.get_mark())

    def _where(self, problem: str) -> str:
        """`problem` after the nearest known section, source and key, such as
        "source arxiv-api: enabled: ..." or "sources: entry 3: ..." before the id is read."""
        path, parts = self._path, []
        if len(path) >= 2 and path[0] == "sources" and isinstance(path[1], int):
            n = path[1]
            parts.append(f"source {self._ids[n]}" if n in self._ids else f"sources: entry {n + 1}")
            path = path[2:]
        parts += [f"entry {p + 1}" if isinstance(p, int) else p for p in path]
        return ": ".join([*parts, problem])

    def compose_node(self, parent: Any, index: Any) -> Any:
        # A mapping's value is composed with its key node as `index`, a list's item with its
        # position; a key itself is composed with None and adds nothing to the path.
        label = index.value if isinstance(index, yaml.ScalarNode) else index if isinstance(index, int) else None
        if label is not None:
            self._path.append(label)
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            raise SubsetError(None, None, self._where(f"aliases (*{event.anchor}) are not allowed"), event.start_mark)
        if event.anchor is not None:
            raise SubsetError(None, None, self._where(f"anchors (&{event.anchor}) are not allowed"), event.start_mark)
        if event.tag is not None:
            raise SubsetError(None, None, self._where(f"tags ({event.tag}) are not allowed"), event.start_mark)
        node = super().compose_node(parent, index)
        if isinstance(node, yaml.ScalarNode):
            _check_scalar(node, self._where)
            if len(self._path) == 3 and self._path[0] == "sources" and self._path[2] == "id":
                self._ids[self._path[1]] = node.value
        elif isinstance(node, yaml.MappingNode):
            keys = set()
            for key_node, _ in node.value:
                if not isinstance(key_node, yaml.ScalarNode) or key_node.tag != _STR:
                    raise SubsetError(None, None, self._where("a key must be text"), key_node.start_mark)
                if key_node.value in keys:
                    raise SubsetError(None, None, self._where(f"{key_node.value} is given twice"), key_node.start_mark)
                keys.add(key_node.value)
        if label is not None:
            self._path.pop()
        return node


def _check_scalar(node: Any, where: Any) -> None:
    """Refuse a text that cannot be written as UTF-8; a plain value that resolved to a boolean,
    null or number unless it is written in the one accepted form; a number with more digits
    than any setting takes (before PyYAML turns it into an int); and floats, merge keys and `=`
    always. `where` puts the nearest section, source and key before the problem."""
    try:
        node.value.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate from an escape such as "\ud800"
        raise SubsetError(None, None, where("a text holds a character that cannot be written as UTF-8"),
                          node.start_mark) from None
    if node.style is not None or node.tag == _STR:  # quoted, folded, or plain text
        return
    if node.tag in _ONE_FORM:
        form, what, fix = _ONE_FORM[node.tag]
        if form.fullmatch(node.value):
            if node.tag == "tag:yaml.org,2002:int" and len(node.value.lstrip("-")) > _MAX_DIGITS:
                problem = f"{node.value} has more digits than any setting takes (at most {_MAX_DIGITS})"
                raise SubsetError(None, None, where(problem), node.start_mark)
            return
        problem = f"{node.value} would be read as {what}; {fix}, or quote it if it is text"
    else:
        what = _NEVER.get(node.tag, node.tag)
        problem = f"{node.value} would be read as {what}, which is not allowed; quote it if it is text"
    raise SubsetError(None, None, where(problem), node.start_mark)


# YAML's line breaks, which PyYAML counts lines by: \r\n, \r, \n, U+0085, U+2028 and U+2029.
_LINE_BREAK = re.compile("\r\n|[\r\n\x85\u2028\u2029]")


def _line_at(text: str, position: int) -> int:
    return len(_LINE_BREAK.findall(text, 0, position)) + 1


def _read_yaml(path: Path) -> Any:
    """The file's content read with `SubsetLoader`; every problem is a ConfigError naming the
    file and the line, where it can be known. A missing file raises FileNotFoundError."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:  # the bytes before e.start are valid UTF-8, so they can be counted
        prefix = data[:e.start].decode("utf-8")
        line = _line_at(prefix, len(prefix))
        raise ConfigError(f"{path}, line {line}: not UTF-8 text (byte {e.start} of the file)") from None
    loader = None
    try:
        loader = SubsetLoader(text)  # its reader refuses control characters at once
        return loader.get_single_data()
    except yaml.MarkedYAMLError as e:  # also PyYAML's own syntax errors
        mark = e.problem_mark or e.context_mark
        line = f", line {mark.line + 1}" if mark else ""
        # Not chained: PyYAML's text quotes the lines around the error, which may hold a link with a
        # password, and the message already has the line and the problem.
        raise ConfigError(f"{path}{line}: {', '.join(t for t in (e.context, e.problem) if t)}") from None
    except yaml.reader.ReaderError as e:  # it knows the character's offset, not its line
        char = e.character if isinstance(e.character, int) else ord(e.character)
        raise ConfigError(f"{path}, line {_line_at(text, e.position)}: unacceptable character #x{char:04x}: "
                          f"{e.reason}") from e
    except (ValueError, OverflowError) as e:  # PyYAML's chr() on an escape such as "\U00110000" or "\UFFFFFFFF"
        line = f", line {loader.get_mark().line + 1}" if loader is not None else ""
        raise ConfigError(f"{path}{line}: a value cannot be read: {e}") from None
    except RecursionError:  # PyYAML composes nested mappings and lists recursively
        line = f", line {loader.get_mark().line + 1}" if loader is not None else ""
        raise ConfigError(f"{path}{line}: mappings and lists are nested too deeply") from None
    finally:
        if loader is not None:
            loader.dispose()


# ---------- the settings ----------

@dataclass(frozen=True)
class Setting:
    """One key of the config: where it may appear, what it must hold, and its default.

    `kinds` lists the source kinds the key applies to, or names its section: ("site",),
    ("claude",), or ("top",) for the top level. `low` and `high` bound a whole number, or a
    list's number of entries; `form` is a regular expression a text must match in full, with
    words for the error. `default` is what the code reads when the key is left out (the
    `source.param(key, default)` calls and the dataclasses above; a test checks that they
    agree); `resolved_settings` then applies the fallbacks the code applies to it, such as a
    source's id for a missing platform.
    """

    key: str
    kinds: tuple[str, ...]
    type: str  # "text", "bool", "whole", "list", "date", "link", "site_url", "title_starts" or "zulip_site"
    default: Any = None
    low: int | None = None
    high: int | None = None
    choices: tuple[str, ...] = ()
    form: tuple[str, str] | None = None
    required: bool = False
    longest: int | None = None  # for a list: the most characters in one entry


_ALL = KINDS
_DATE = (r"[0-9]{4}-[0-9]{2}-[0-9]{2}", "a date like 2026-11-25")
DEFAULT_ZULIP_SITE = "https://leanprover.zulipchat.com"
DEFAULT_SITE_TITLE = "AI and formalization news"  # what feed_xml.build_atom puts in feed.xml without one

# Every key the config may hold. The upper bounds keep date and count arithmetic far from
# overflow and leave room above every live value (Jin's ruling of 9 Dec 2026).
SETTINGS: tuple[Setting, ...] = (
    Setting("title", ("site",), "text", DEFAULT_SITE_TITLE),
    Setting("url", ("site",), "site_url", ""),  # left out: no address, as feed_xml.build_atom reads it
    Setting("repository", ("site",), "text"),
    Setting("keywords", ("top",), "list", [], 1, 200, longest=100),
    Setting("model", ("claude",), "text", "claude-haiku-5-5"),
    Setting("effort", ("claude",), "text", "low"),  # the API checks the value
    Setting("max_items_per_run", ("claude",), "whole", 100, 1, 1000),
    Setting("max_tokens", ("claude",), "whole", 16000, 1, 128000),
    Setting("retry_days", ("claude",), "whole", 3, 1, 30),
    # Every source
    Setting("id", _ALL, "text", required=True, form=(r"[a-z0-9-]+", "lower-case letters, digits and hyphens")),
    Setting("name", _ALL, "text", required=True),
    Setting("kind", _ALL, "text", required=True, choices=KINDS),
    Setting("type", _ALL, "text", required=True, choices=TYPES),
    Setting("url", ("feed", "arxiv_rss", "hf_papers"), "link", required=True),
    Setting("enabled", _ALL, "bool", False),
    Setting("filter", _ALL, "text", "none", choices=FILTERS),
    Setting("every", _ALL, "text", "1h", choices=EVERY),
    Setting("note", _ALL, "text"),
    Setting("platform", _ALL, "text"),  # left out: the source's id (rank.platform_of)
    Setting("trusted", _ALL, "bool", False),
    Setting("needs_claude", _ALL, "bool", False),
    Setting("max_age_days", _ALL, "whole", 30, 1, 3650),
    Setting("stale_after_days", _ALL, "whole", None, 1, 3650),  # left out: no warning
    # One kind each
    Setting("exclude_title_starts", ("feed",), "title_starts", [], 1, 20, longest=100),
    Setting("categories", ("feed",), "list", [], 1, 100),
    Setting("author", ("feed",), "text"),  # left out: the entry's own author
    Setting("query", ("arxiv",), "text", ""),
    Setting("timeout", ("arxiv",), "whole", None, 1, 120),  # left out: the HTTP client's TIMEOUT_SECONDS
    Setting("repo", ("github_releases",), "text", required=True,
            form=(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "owner/name, such as leanprover/lean4")),
    Setting("label", ("github_releases",), "text"),  # left out: the repo
    Setting("stable_only", ("github_releases",), "bool", False),
    Setting("orgs", ("github_repos",), "list", [], 1, 100, required=True),
    Setting("language", ("github_repos",), "text"),  # left out: any language
    Setting("search_days", ("github_repos",), "whole", 120, 1, 3650),
    Setting("watch_start", ("github_repos",), "date", form=_DATE),  # left out: none
    Setting("min_points", ("hackernews",), "whole", 5, 0, 100000),
    Setting("lookback_hours", ("hackernews",), "whole", 48, 1, 8760),
    Setting("match", ("hackernews",), "text", choices=("any",)),  # left out: a keyword must match
    Setting("site", ("zulip",), "zulip_site", DEFAULT_ZULIP_SITE),
    Setting("channels", ("zulip",), "list", None, 1, 100),  # left out: [channel] (zulip.channels_of)
    Setting("channel", ("zulip",), "text", "General announcements"),
    Setting("messages", ("zulip",), "whole", 1000, 1, 5000),
    Setting("min_messages", ("zulip",), "whole", 1, 1, 1000),
    Setting("min_people", ("zulip",), "whole", 1, 1, 1000),
    Setting("lookback_hours", ("zulip",), "whole", None, 1, 8760),  # left out: no time limit
)

# The longest number any setting takes, so a longer one is refused before PyYAML makes an int
# of it (a thousands-digit one would hit Python's limit on converting digits).
_MAX_DIGITS = max(len(str(s.high)) for s in SETTINGS if s.type == "whole")

# Keys that are gone, and what took their place.
_REPLACED = {
    "exclude_titles": "exclude_title_starts, a list of the phrases a skipped title starts with (see the README)",
}


def settings_of(kind: str) -> dict[str, Setting]:
    """The settings of a source kind, or of a section ("site", "claude", "top"), by key."""
    return {s.key: s for s in SETTINGS if kind in s.kinds}


_EVERY_SOURCE = {s.key: s for s in SETTINGS if s.kinds == _ALL}


def _shown(value: Any) -> str:
    """A wrong value for an error message: a text in quotes, a number, boolean or null as written,
    and a list or mapping by its type only, since it may hold a link (a url written as a list, or
    the sources written without their dashes)."""
    if isinstance(value, str):
        return f"the text {json.dumps(value, ensure_ascii=False)}"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "a mapping"
    return json.dumps(value, ensure_ascii=False, default=str)


def _check_value(s: Setting, value: Any, where: str) -> None:
    """Raise ConfigError unless `value` fits setting `s`; `where` names the section or source.
    The type comes first, so "false" and 1 are not booleans and true is not a number. A link's
    error never shows the link, which may hold a password or a token."""
    name = f"{where}: {s.key}"
    if value is None:
        raise ConfigError(f"{name} has no value; give one, or leave the key out to use its default")
    if s.type == "bool":
        if not isinstance(value, bool):
            raise ConfigError(f"{name} must be true or false, not {_shown(value)}")
    elif s.type == "whole":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f"{name} must be a whole number from {s.low} to {s.high}, not {_shown(value)}")
        if value < s.low:
            raise ConfigError(f"{name} must be at least {s.low}, not {value}")
        if value > s.high:
            raise ConfigError(f"{name} must be at most {s.high}, not {value}")
    elif s.type in ("list", "title_starts"):
        if not isinstance(value, list):
            raise ConfigError(f"{name} must be a list, not {_shown(value)}")
        if not s.low <= len(value) <= s.high:
            raise ConfigError(f"{name} must have from {s.low} to {s.high} entries, not {len(value)}")
        for entry in value:
            if not isinstance(entry, str) or not entry:
                raise ConfigError(f"{name}: each entry must be a non-empty text, not {_shown(entry)}")
            if s.longest is not None and len(entry) > s.longest:
                raise ConfigError(f"{name}: each entry must have at most {s.longest} characters: {entry!r}")
            if s.type == "title_starts" and re.search(r"#[#0-9]", entry):
                raise ConfigError(f"{name}: in {entry!r}, a # is followed by a digit or another #, which it would "
                                  "take as its own digits, so the phrase could never match")
    else:  # text, and the texts with rules of their own
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{name} must be a non-empty text, not {_shown(value)}")
        if s.choices and value not in s.choices:
            raise ConfigError(f"{name} must be one of {', '.join(s.choices)}, not {value!r}")
        if s.form is not None and not re.fullmatch(s.form[0], value):
            raise ConfigError(f"{name} must be {s.form[1]}, not {value!r}")
        if s.type == "date":
            try:
                date.fromisoformat(value)
            except ValueError as e:  # such as 2026-02-30, which has the form of a date
                raise ConfigError(f"{name} must be {_DATE[1]}, not {value!r} ({e})") from e
        elif s.type == "site_url" and _USER_PART.match(value.strip()):
            # published in feed.xml and copied into recordings (D55); the value is not shown
            raise ConfigError(f"{name} must not hold a user name or password (user@)")
        elif s.type in ("link", "zulip_site"):
            check = check_link if s.type == "link" else check_zulip_site
            try:
                check(value)
            except ConfigError as e:
                raise ConfigError(f"{name} {e}") from None  # the rule, not the link


def _parse_source(raw: Any, number: int) -> Source:
    if not isinstance(raw, dict):
        raise ConfigError(f"sources: entry {number} must be a mapping of settings, not {_shown(raw)}")
    missing = [k for k in ("id", "name", "kind", "type") if k not in raw]
    if missing:
        ident = raw["id"] if isinstance(raw.get("id"), str) else "no id"
        raise ConfigError(f"sources: entry {number} ({ident}) is missing {', '.join(missing)}")
    _check_value(_EVERY_SOURCE["id"], raw["id"], f"sources: entry {number}")
    where = f"source {raw['id']}"
    _check_value(_EVERY_SOURCE["kind"], raw["kind"], where)
    kind = raw["kind"]
    allowed = settings_of(kind)
    for key, value in raw.items():
        if key in _REPLACED:
            raise ConfigError(f"{where}: {key} is replaced by {_REPLACED[key]}")
        if key not in allowed:  # such as a typo, enable: true, which would leave the source off
            raise ConfigError(f"{where}: {key} is not a setting of kind {kind}")
        _check_value(allowed[key], value, where)
    for s in allowed.values():
        if s.required and s.key not in raw:
            raise ConfigError(f"{where}: kind {kind} needs {s.key}")
        if s.type == "zulip_site" and s.key not in raw:  # the default site obeys the same rule
            _check_value(s, s.default, f"{where} (default)")
    if raw.get("needs_claude") is True and raw.get("filter") == "keywords":
        # run.py sends a screened source's items to Claude before the keyword filter, which so
        # never runs
        raise ConfigError(f"{where}: needs_claude: true and filter: keywords cannot go together: Claude screens "
                          "the items first, so the keyword filter would never run")
    if kind == "zulip":  # a topic counts its messages and people among the newest `messages` only
        messages = raw.get("messages", allowed["messages"].default)
        for key in ("min_messages", "min_people"):
            least = raw.get(key, allowed[key].default)
            if least > messages:
                raise ConfigError(f"{where}: {key} ({least}) must be at most messages ({messages}), the number of "
                                  "newest messages read from each channel, or no topic could qualify")
    return Source(
        id=raw["id"],
        name=raw["name"],
        kind=kind,
        type=raw["type"],
        url=raw.get("url"),
        enabled=raw.get("enabled", allowed["enabled"].default),
        filter=raw.get("filter", allowed["filter"].default),
        every=raw.get("every", allowed["every"].default),
        params={k: v for k, v in raw.items() if k not in _BASE_FIELDS},
    )


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    """The checked settings of the `site` or `claude` section (empty when it is left out)."""
    if name not in data:
        return {}
    raw = data[name]
    if not isinstance(raw, dict):
        raise ConfigError(f"{name} must be a mapping of settings, not {_shown(raw)}")
    allowed = settings_of(name)
    for key, value in raw.items():
        if key not in allowed:  # before, an unknown claude key was dropped without a word
            raise ConfigError(f"{name}: {key} is not a setting of {name}")
        _check_value(allowed[key], value, name)
    return dict(raw)


def _check_keywords(keywords: list[str], sources: list[Source]) -> None:
    """Each keyword must give the matcher something to match, and an enabled source that keeps
    only matching items, or a Hacker News source that searches by keyword, needs at least one:
    without, it would reject every item and mark it seen for 90 days."""
    for number, phrase in enumerate(keywords, 1):
        if not compile_keywords([phrase]):
            raise ConfigError(f"top level: keywords: entry {number} ({phrase!r}) has only spaces and hyphens, "
                              "which the matcher ignores, so it would match nothing")
    users = [s.id for s in sources if s.enabled and (s.filter == "keywords"
                                                      or (s.kind == "hackernews" and s.param("match") != "any"))]
    if users and not keywords:
        raise ConfigError(f"top level: keywords are needed, since these enabled sources use them: {', '.join(users)}")


def _parse_config(data: Any) -> Config:
    if data is None:  # an empty or truncated file must not run with no sources
        raise ConfigError("the file is empty; for a config with no sources, write sources: []")
    if not isinstance(data, dict):
        raise ConfigError(f"the file must be a mapping of sections ({', '.join(SECTIONS)}), not {_shown(data)}")
    for key in data:
        if key not in SECTIONS:
            raise ConfigError(f"{key} is not a section; the sections are {', '.join(SECTIONS)}")
    site = _section(data, "site")
    claude = _section(data, "claude")
    keywords = settings_of("top")["keywords"]
    if "keywords" in data:
        _check_value(keywords, data["keywords"], "top level")
    if "sources" not in data:
        raise ConfigError("sources is missing; for a config with no sources, write sources: []")
    raw_sources = data["sources"]
    if not isinstance(raw_sources, list):
        raise ConfigError(f"sources must be a list of sources, not {_shown(raw_sources)}")
    sources = [_parse_source(s, n) for n, s in enumerate(raw_sources, 1)]
    ids = [s.id for s in sources]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ConfigError(f"duplicate source ids: {sorted(dupes)}")
    phrases = list(data.get("keywords", keywords.default))
    _check_keywords(phrases, sources)
    return Config(
        sources=sources,
        keywords=phrases,
        claude=ClaudeSettings(**{s.key: claude.get(s.key, s.default) for s in settings_of("claude").values()}),
        site=site,
    )


# ---------- links ----------

_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*")  # urlsplit gives the host in lower case


def check_link(text: str) -> None:
    """Raise ConfigError unless `text` is a link the HTTP client can request: http:// or
    https://; no user name or password before the host (a credential would be copied into the
    config, the error messages and a recording; D55); a host that is an IPv6 address in brackets,
    or else an IPv4 address or name made of dot-separated, non-empty labels of ASCII letters,
    digits and hyphens (an international name is written in punycode, xn--...); and a port that
    is a number from 0 to 65535 if one is given. A rule of our own rather than a call into
    requests, so the Lean backend can follow it. The error says which rule failed, never the link."""
    if re.search(r"\s", text):
        raise ConfigError("must be a link without spaces")
    try:
        parts = urlsplit(text)
        host, _port = parts.hostname, parts.port  # .port raises for a port that is not a number in range
    except ValueError:  # such as https://[ (an unclosed bracket) or https://e.org:abc/
        raise ConfigError("must be a link with a valid host and port") from None
    if parts.scheme not in ("http", "https") or not text.lower().startswith(f"{parts.scheme}://"):
        raise ConfigError("must start with http:// or https://")
    if "@" in parts.netloc:
        raise ConfigError("must not hold a user name or password (user@)")
    if not host:
        raise ConfigError("must name a host")
    if "[" in parts.netloc:  # Python's own check of the address in brackets differs by version
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ConfigError("must have only an IPv6 address in brackets") from None
    elif not _HOST.fullmatch(host):  # such as .example.org, or a name outside ASCII
        raise ConfigError("must have a host of ASCII letters, digits and hyphens between dots "
                          "(write an international name in punycode, xn--...)")


# A user name or password before the host: everything up to an @ between // and the next /, ? or #.
_USER_PART = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/?#]*@")
_ZULIP_HOST = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.zulipchat\.com")


def check_zulip_site(text: str) -> None:
    """Raise ConfigError unless `text` is a Zulip organization on zulipchat.com:
    https://<name>.zulipchat.com, where :443 and a final / are allowed, and scheme and host
    are compared in lower case (decision 9 of the plan for #18, Jin's choice 7(a)). The error
    says which rule failed, never the link.

    Only links on *.zulipchat.com keep the #narrow/... part that gives each message its own id
    (D25), and the code appends /api/v1/messages to the site and builds message links from it,
    so a path, query or fragment would change both.
    """
    # urlsplit drops tabs, newlines and leading spaces, which the code would still send.
    if not re.fullmatch(r"[!-~]+", text):
        raise ConfigError("must be a link without spaces or characters outside ASCII")
    try:
        parts = urlsplit(text)
    except ValueError:  # such as https://[ (an unclosed IPv6 address)
        raise ConfigError("is not a valid link") from None
    if parts.scheme != "https":
        raise ConfigError("must start with https://")
    if "@" in parts.netloc:
        raise ConfigError("must not hold a user name (user@)")
    host = parts.hostname or ""  # lower-cased by urlsplit
    if not _ZULIP_HOST.fullmatch(host):
        raise ConfigError("must be on a host of the form <name>.zulipchat.com")
    if parts.netloc.lower() not in (host, f"{host}:443"):
        raise ConfigError("must use port 443 or name no port")
    if parts.path not in ("", "/"):
        raise ConfigError("must not have a path")
    if "#" in text:
        raise ConfigError("must not have a fragment (#...)")
    if "?" in text:
        raise ConfigError("must not have a query (?...)")


# ---------- loading ----------

def load_config(path: Path | str = CONFIG_PATH) -> Config:
    path = Path(path)
    data = _read_yaml(path)
    try:
        return _parse_config(data)
    except ConfigError as e:
        raise ConfigError(f"{path}: {e}") from e


# Checked, but not kept in a Source (as before), so not resolved: free text for maintainers.
_NOT_RESOLVED = {"note"}


def resolved_settings(cfg: Config) -> dict[str, Any]:
    """Every setting of `cfg` with the defaults filled in, as plain JSON values, in the order
    of `SETTINGS`: what the Lean backend's reader must resolve from the same file. Where the code
    falls back on something the config knows, the value is that fallback, worked out with the
    code's own helpers and constants: a source's id for its platform, [channel] for a Zulip
    source's channels, the repo for a release label, the HTTP client's timeout. null is left
    only where nothing takes the setting's place (no warning, any language, no time limit, the
    entry's own author)."""
    from news.net import TIMEOUT_SECONDS  # the source modules import this one, so not at the top
    from news.rank import platform_of
    from news.sources.zulip import channels_of

    platform = platform_of(cfg)

    def resolve(kind: str, given: dict[str, Any]) -> dict[str, Any]:
        return {s.key: copy.deepcopy(given.get(s.key, s.default))
                for s in SETTINGS if kind in s.kinds and s.key not in _NOT_RESOLVED}

    sources = []
    for src in cfg.sources:
        given = {"id": src.id, "name": src.name, "kind": src.kind, "type": src.type, "url": src.url,
                 "enabled": src.enabled, "filter": src.filter, "every": src.every, **src.params}
        out = resolve(src.kind, given)
        out["platform"] = platform(src.id)
        if src.kind == "zulip":
            out["channels"] = channels_of(src)
        elif src.kind == "arxiv" and out["timeout"] is None:
            out["timeout"] = TIMEOUT_SECONDS
        elif src.kind == "github_releases" and out["label"] is None:
            out["label"] = out["repo"]  # as github_releases.parse: label or repo
        sources.append(out)
    return {
        "site": resolve("site", cfg.site),
        "keywords": list(cfg.keywords),
        "claude": resolve("claude", vars(cfg.claude)),
        "sources": sources,
    }


def load_synonyms(path: Path | str = SYNONYMS_PATH, required: bool = False) -> list[list[str]]:
    """The synonym groups in `path`. A missing file means no synonyms, unless `required` (a file
    named on a command line, D56), when FileNotFoundError is raised."""
    p = Path(path)
    try:  # read once: a file deleted between a check and the read would otherwise stop the run
        data = _read_yaml(p)
    except FileNotFoundError:  # the search box then has no synonyms, as before
        if required:
            raise
        return []
    try:
        return _parse_synonyms(data)
    except ConfigError as e:
        raise ConfigError(f"{p}: {e}") from e


def _parse_synonyms(data: Any) -> list[list[str]]:
    if data is None:
        raise ConfigError("the file is empty; for no synonyms, write synonyms: [] or delete the file")
    if not isinstance(data, dict):
        raise ConfigError(f"the file must be a mapping with the key synonyms, not {_shown(data)}")
    for key in data:
        if key != "synonyms":
            raise ConfigError(f"{key} is not a key of this file; it holds only synonyms")
    if "synonyms" not in data:
        raise ConfigError("synonyms is missing; for no synonyms, write synonyms: [] or delete the file")
    raw_groups = data["synonyms"]
    if not isinstance(raw_groups, list):
        raise ConfigError(f"synonyms must be a list of groups, not {_shown(raw_groups)}")
    groups = []
    for number, group in enumerate(raw_groups, 1):
        if not isinstance(group, list):
            raise ConfigError(f"synonyms: group {number} must be a list of words or phrases, not {_shown(group)}")
        for term in group:
            if not isinstance(term, str):
                raise ConfigError(f"synonyms: group {number}: each word or phrase must be text, not {_shown(term)}")
        terms = [t.strip().lower() for t in group if t.strip()]
        if len(terms) >= 2:
            groups.append(terms)
    return groups


def main(argv: list[str] | None = None) -> int:
    """Check both config files offline: python -m news.config [sources.yaml [search_synonyms.yaml]].
    Another argument or an option is refused (exit status 2), so a typo cannot pass unchecked."""
    ap = argparse.ArgumentParser(prog="python -m news.config",
                                 description="Check the config files without fetching anything.")
    ap.add_argument("sources", nargs="?", type=Path, default=CONFIG_PATH, help="default: config/sources.yaml")
    ap.add_argument("synonyms", nargs="?", type=Path, default=SYNONYMS_PATH,
                    help="default: config/search_synonyms.yaml (a missing file means no synonyms)")
    args = ap.parse_args(argv)
    sources_path, synonyms_path = args.sources, args.synonyms
    try:
        cfg = load_config(sources_path)
        groups = load_synonyms(synonyms_path)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 1
    print(f"{sources_path}: {len(cfg.sources)} sources, {len(cfg.enabled_sources)} enabled; "
          f"{synonyms_path}: {len(groups)} synonym groups")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""One config language (phase 0a-2 of #18): the YAML subset both config files are read in, each
setting checked by type and range against `SETTINGS`, the title-start list that replaced the
`exclude_titles` regular expression, the link and Zulip `site` rules, and the defaults
`resolved_settings` fills in. A file outside them stops the run before anything is fetched.

Each refusal is checked by its own wording, since several are caught a second time by a later
check (a float by the type check, a user name in a Zulip site by the port check), and a test that
only asked for some error would still pass with the first check gone.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import json
import re
import subprocess
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
import yaml

from news import config
from news.config import (CONFIG_PATH, DEFAULT_ZULIP_SITE, KINDS, ROOT, SETTINGS, SYNONYMS_PATH, ClaudeSettings,
                         ConfigError, Source, SubsetLoader, check_link, check_zulip_site, load_config, load_synonyms,
                         resolved_settings, settings_of)
from news.sources.feed import title_starts_with

from .conftest import FIXTURES, NOW, FixtureFetcher, fixture_path, scripted_session

# The settings each kind needs, so a test source differs from a valid one in one setting only.
NEEDS = {
    "feed": {"url": "https://e.org/feed"},
    "arxiv_rss": {"url": "https://e.org/rss"},
    "hf_papers": {"url": "https://e.org/papers"},
    "github_releases": {"repo": "leanprover/lean4"},
    "github_repos": {"orgs": ["leanprover"]},
}


def _source(kind: str = "feed", **settings) -> dict:
    return {"id": "s", "name": "S", "kind": kind, "type": "news", **NEEDS.get(kind, {}), **settings}


def _write(tmp_path, text: str, name: str = "s.yaml"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def _load(tmp_path, text: str):
    return load_config(_write(tmp_path, text))


def _json(data: dict) -> str:
    """A config written as JSON, which is YAML too: every text quoted, numbers and booleans plain."""
    return json.dumps(data, ensure_ascii=False)


def _refused(tmp_path, text: str, match: str) -> ConfigError:
    with pytest.raises(ConfigError, match=match) as e:
        _load(tmp_path, text)
    return e.value


def _yaml(text: str):
    return yaml.load(text, Loader=SubsetLoader)


def _netloc(url: str) -> str:
    """What comes between // and the next /, without parsing (urlsplit refuses some of these)."""
    return url.split("//", 1)[1].split("/", 1)[0] if "//" in url else ""


SOURCE_LINES = "sources:\n  - id: s\n    name: S\n    kind: hackernews\n    type: news\n"


# ---------- YAML ----------

@pytest.mark.parametrize("text, match", [
    # an anchor alone, an anchor with its alias, and an alias without an anchor (PyYAML would
    # report it as undefined, in other words); each names the section and key it is in
    ("claude:\n  max_tokens: &n 100\n", r"s\.yaml, line 2: claude: max_tokens: anchors \(&n\) are not allowed"),
    ("claude:\n  max_tokens: &n 100\n  retry_days: *n\n", r"s\.yaml, line 2: claude: max_tokens: anchors \(&n\)"),
    ("claude:\n  max_tokens: 100\n  retry_days: *n\n", r"s\.yaml, line 3: claude: retry_days: aliases \(\*n\) are not"),
    ("site:\n  title: !!str 5\n", r"s\.yaml, line 2: site: title: tags \(tag:yaml\.org,2002:str\) are not allowed"),
    ("site:\n  title: !!python/name:os.system ''\n",
     r"s\.yaml, line 2: site: title: tags \(tag:yaml\.org,2002:python/name:os\.system\) are not allowed"),
    ("site: !!map {title: A}\n", r"s\.yaml, line 1: site: tags \(tag:yaml\.org,2002:map\) are not allowed"),
    # a second document needs a marker, so refusing markers refuses it too; the scanner makes
    # these refusals ahead of the composer, so they name only the line
    ("site:\n  title: A\n---\nsite:\n  title: B\n", r"s\.yaml, line 3: document markers \(---\) are not allowed"),
    ("---\nsite:\n  title: A\n", r"s\.yaml, line 1: document markers \(---\) are not allowed; the file is one document"),
    ("site:\n  title: A\n...\n", r"s\.yaml, line 3: document markers \(\.\.\.\) are not allowed"),
    ("%YAML 1.1\n---\nsite:\n  title: A\n", r"s\.yaml, line 1: directives \(%YAML, %TAG\) are not allowed"),
    ("# config\n%TAG !e! tag:example.org,2026:\n---\nsite:\n  title: !e!t A\n",
     r"s\.yaml, line 2: directives \(%YAML, %TAG\) are not allowed"),
    ("? site\n: {title: A}\n", r"s\.yaml, line 1: complex keys \(\? key\) are not allowed"),
    ("site: {? title : A}\n", r"s\.yaml, line 1: complex keys \(\? key\) are not allowed"),
    ("site:\n  title: A\nsite:\n  title: B\n", r"s\.yaml, line 3: site is given twice"),
    (SOURCE_LINES + "    enabled: true\n    enabled: false\n", r"s\.yaml, line 7: source s: enabled is given twice"),
    ("claude:\n  <<: {max_tokens: 100}\n", r"s\.yaml, line 2: claude: << would be read as a merge key, which is not"),
    ("1: a\n", r"s\.yaml, line 1: a key must be text"),
    ("site:\n  title: \"\\ud800\"\n", r"s\.yaml, line 2: site: title: a text holds a character that cannot be written"),
    ("site:\n  title: \"\\U00110000\"\n", r"s\.yaml, line 2: a value cannot be read: chr\(\) arg not in range"),
    ("site:\n  title: \"\\UFFFFFFFF\"\n", r"s\.yaml, line 2: a value cannot be read: Python int too large"),
    ("sources: " + "[" * 3000 + "]" * 3000 + "\n", r"s\.yaml, line 1: mappings and lists are nested too deeply"),
    (SOURCE_LINES + "    min_points: 1234567\n",
     r"s\.yaml, line 6: source s: min_points: 1234567 has more digits than any setting takes \(at most 6\)"),
    (SOURCE_LINES + "    min_points: " + "9" * 5000 + "\n", r"line 6: source s: min_points: 9+ has more digits"),
    ("sources:\n  - name: S\n    enabled: yes\n    id: s\n", r"line 3: sources: entry 1: enabled: yes would be read"),
    ("keywords:\n  - Lean\n  - &k Coq\n", r"line 3: keywords: entry 2: anchors \(&k\) are not allowed"),
], ids=["anchor", "anchor-and-alias", "alias", "tag-str", "tag-python", "tag-map", "two-documents",
        "document-start", "document-end", "directive-yaml", "directive-tag", "complex-key", "complex-key-flow",
        "repeated-key", "repeated-key-in-source", "merge-key", "key-not-text", "lone-surrogate", "no-such-character",
        "escape-too-big", "nested-too-deeply", "too-many-digits", "thousands-of-digits", "source-before-its-id", "list-entry"])
def test_yaml_outside_the_subset_is_refused_with_its_line(tmp_path, text, match):
    _refused(tmp_path, text, match)


def test_flow_collections_and_block_texts_are_read():
    assert _yaml("a: {b: [1, 'c'], d: x}\ne: |\n  one\n  two\nf: >-\n  three\n  four\n") == {
        "a": {"b": [1, "c"], "d": "x"}, "e": "one\ntwo\n", "f": "three four"}


def test_yaml_errors_of_pyyaml_itself_name_the_file_and_line(tmp_path):
    _refused(tmp_path, "site:\n  title: a\x07b\n", r"s\.yaml, line 2: unacceptable character #x0007")
    # YAML's other line breaks count as PyYAML counts them: \r\n once, U+0085, U+2028, U+2029
    _refused(tmp_path, "# a\x85# b\u2028# c\u2029site: a\x07\n", r"s\.yaml, line 4: unacceptable character #x0007")
    _refused(tmp_path, "site: [a\n", r"s\.yaml, line 2: ")
    p = tmp_path / "s.yaml"
    for text, line in [(b"site:\n  title: a\n  url: \xff\n", 3), (b"site:\r\n  title: \xff\r\n", 2),
                       (b"site:\r\n  title: a\x07\r\n", 2)]:
        p.write_bytes(text)
        with pytest.raises(ConfigError, match=rf"s\.yaml, line {line}: (not UTF-8 text|unacceptable character)"):
            load_config(p)


def test_raw_yaml_cases_shared_with_the_lean_reader(tmp_path):
    """tests/fixtures/config-yaml-cases.json: raw YAML with the typed value it reads as, or a
    refusal, written by hand for both backends. JSON keeps true apart from 1, so the values are
    compared as JSON."""
    cases = json.loads((FIXTURES / "config-yaml-cases.json").read_text(encoding="utf-8"))
    assert len(cases) > 60
    for case in cases:
        path = _write(tmp_path, case["yaml"], "case.yaml")
        if case.get("refused"):
            with pytest.raises(ConfigError, match=r"case\.yaml, line \d+: "):
                config._read_yaml(path)
        else:
            got = config._read_yaml(path)
            assert json.dumps(got, sort_keys=True) == json.dumps(case["value"], sort_keys=True), case["yaml"]


# ---------- scalars ----------

@pytest.mark.parametrize("key, value, what", [
    ("enabled", "yes", "a boolean"),
    ("enabled", "No", "a boolean"),
    ("enabled", "on", "a boolean"),
    ("enabled", "~", "null"),
    ("min_points", "017", "a number"),  # PyYAML reads 15, which min_points would take
    ("min_points", "0x1F", "a number"),
    ("min_points", "1_000", "a number"),
    ("min_points", "1:30", "a number"),  # 90
    ("min_points", "+5", "a number"),
    ("min_points", ".5", "a number with a fraction"),
    ("min_points", "1.0", "a number with a fraction"),
    ("min_points", ".inf", "a number with a fraction"),
    ("enabled", "=", "a value key"),
], ids=["yes", "No", "on", "tilde", "017", "0x1F", "1_000", "1:30", "+5", ".5", "1.0", ".inf", "equals"])
def test_plain_values_in_other_forms_are_refused(tmp_path, key, value, what):
    _refused(tmp_path, SOURCE_LINES + f"    {key}: {value}\n",
             rf"s\.yaml, line 6: source s: {key}: {re.escape(value)} would be read as {what}")


def test_plain_values_in_the_one_form_each_are_read():
    assert _yaml("a: true\nb: false\nc: null\nd:\ne: 0\nf: -3\ng: 42\nh: '017'\ni: yes please\nj: yEs\n") == {
        "a": True, "b": False, "c": None, "d": None, "e": 0, "f": -3, "g": 42, "h": "017", "i": "yes please",
        "j": "yEs"}


def test_dates_are_read_as_text(tmp_path):
    assert _yaml("note: 2026-11-24\nwhen: 2026-11-24 10:00:00\n") == {"note": "2026-11-24", "when": "2026-11-24 10:00:00"}
    cfg = _load(tmp_path, "sources:\n  - id: r\n    name: R\n    kind: github_repos\n    type: lean\n"
                          "    orgs: [leanprover]\n    watch_start: 2026-11-24\n    note: 2026-11-24\n")
    assert cfg.source("r").param("watch_start") == "2026-11-24"
    _refused(tmp_path, _json({"sources": [_source("github_repos", watch_start="2026-02-30")]}),
             r"source s: watch_start must be a date like 2026-11-25, not '2026-02-30'")
    _refused(tmp_path, _json({"sources": [_source("github_repos", watch_start="26-11-24")]}),
             r"source s: watch_start must be a date like 2026-11-25")


# ---------- types and ranges ----------

def _setting_config(s, value) -> dict:
    """The smallest config that sets `s` to `value`."""
    if s.kinds == ("top",):
        return {s.key: value, "sources": []}
    if s.kinds in (("site",), ("claude",)):
        return {s.kinds[0]: {s.key: value}, "sources": []}
    return {"sources": [_source(s.kinds[0], **{s.key: value})]}


def _where(s) -> str:
    return {("top",): "top level", ("site",): "site", ("claude",): "claude"}.get(s.kinds, "source s")


NUMBERS = [s for s in SETTINGS if s.type == "whole"]
LISTS = [s for s in SETTINGS if s.type in ("list", "title_starts")]
FLAGS = [s for s in SETTINGS if s.type == "bool"]

# Jin's ranges (choice 1(a), 9 Dec 2026, and the title-start list, 10 Dec), written out here so
# that a change to the table shows: (kinds, key) -> (low, high[, longest entry]).
RANGES = {
    (("claude",), "max_items_per_run"): (1, 1000), (("claude",), "max_tokens"): (1, 128000),
    (("claude",), "retry_days"): (1, 30), (KINDS, "max_age_days"): (1, 3650), (KINDS, "stale_after_days"): (1, 3650),
    (("arxiv",), "timeout"): (1, 120), (("github_repos",), "search_days"): (1, 3650),
    (("hackernews",), "min_points"): (0, 100000), (("hackernews",), "lookback_hours"): (1, 8760),
    (("zulip",), "lookback_hours"): (1, 8760), (("zulip",), "messages"): (1, 5000),
    (("zulip",), "min_messages"): (1, 1000), (("zulip",), "min_people"): (1, 1000),
    (("top",), "keywords"): (1, 200, 100), (("feed",), "categories"): (1, 100, None),
    (("feed",), "exclude_title_starts"): (1, 20, 100), (("github_repos",), "orgs"): (1, 100, None),
    (("zulip",), "channels"): (1, 100, None),
}


def test_the_table_has_the_approved_ranges():
    got = {(s.kinds, s.key): (s.low, s.high) if s.type == "whole" else (s.low, s.high, s.longest)
           for s in SETTINGS if s.low is not None}
    assert got == RANGES


@pytest.mark.parametrize("s", NUMBERS, ids=lambda s: f"{s.kinds[0]}.{s.key}")
def test_each_number_is_checked_at_both_ends_of_its_range(tmp_path, s):
    for value in (s.low, s.high):
        cfg = _load(tmp_path, _json(_setting_config(s, value)))
        given = vars(cfg.claude) if s.kinds == ("claude",) else cfg.sources[0].params
        assert given[s.key] == value
    _refused(tmp_path, _json(_setting_config(s, s.low - 1)), rf"{_where(s)}: {s.key} must be at least {s.low}, not")
    _refused(tmp_path, _json(_setting_config(s, s.high + 1)), rf"{_where(s)}: {s.key} must be at most {s.high}, not")
    _refused(tmp_path, _json(_setting_config(s, True)), rf"{_where(s)}: {s.key} must be a whole number .*, not true")
    _refused(tmp_path, _json(_setting_config(s, "5")), rf"{_where(s)}: {s.key} must be a whole number .*, not the text")


@pytest.mark.parametrize("s", LISTS, ids=lambda s: f"{s.kinds[0]}.{s.key}")
def test_each_list_is_checked_at_both_ends_of_its_length(tmp_path, s):
    for n in (s.low, s.high):
        _load(tmp_path, _json(_setting_config(s, [f"e{k}" for k in range(n)])))
    for n in (s.low - 1, s.high + 1):
        _refused(tmp_path, _json(_setting_config(s, [f"e{k}" for k in range(n)])),
                 rf"{_where(s)}: {s.key} must have from {s.low} to {s.high} entries, not {n}")
    _refused(tmp_path, _json(_setting_config(s, ["a", 5])), rf"{_where(s)}: {s.key}: each entry must be a non-empty text")
    _refused(tmp_path, _json(_setting_config(s, "a")), rf"{_where(s)}: {s.key} must be a list")


@pytest.mark.parametrize("key", ["keywords", "exclude_title_starts"])
def test_list_entries_are_at_most_100_characters(tmp_path, key):
    s = settings_of("top" if key == "keywords" else "feed")[key]
    _load(tmp_path, _json(_setting_config(s, ["k" * 100])))
    _refused(tmp_path, _json(_setting_config(s, ["k" * 101])), rf"{_where(s)}: {key}: each entry must have at most 100")


@pytest.mark.parametrize("s", FLAGS, ids=lambda s: f"{s.kinds[0]}.{s.key}")
def test_each_flag_takes_only_true_or_false(tmp_path, s):
    for value in (True, False):
        _load(tmp_path, _json(_setting_config(s, value)))
    _refused(tmp_path, _json(_setting_config(s, "false")), rf"source s: {s.key} must be true or false, not the text \"false\"")
    _refused(tmp_path, _json(_setting_config(s, 1)), rf"source s: {s.key} must be true or false, not 1")


def test_a_quoted_false_no_longer_switches_a_source_on(tmp_path):
    _refused(tmp_path, SOURCE_LINES + '    enabled: "false"\n', r"source s: enabled must be true or false")


@pytest.mark.parametrize("settings, match", [
    ({"name": 5}, r"source s: name must be a non-empty text, not 5"),
    ({"name": ""}, r"source s: name must be a non-empty text"),
    ({"type": "video"}, r"source s: type must be one of paper, lean, news, blog, social, not 'video'"),
    ({"filter": "all"}, r"source s: filter must be one of none, keywords"),
    ({"every": "2h"}, r"source s: every must be one of 1h, 6h, daily"),
    ({"note": None}, r"source s: note has no value"),
], ids=["name-number", "name-empty", "type", "filter", "every", "note-null"])
def test_texts_are_checked(tmp_path, settings, match):
    _refused(tmp_path, _json({"sources": [_source("feed", **settings)]}), match)


def test_ids_kinds_and_owner_names_are_checked(tmp_path):
    _refused(tmp_path, _json({"sources": [_source(id="Lab_News")]}), r"sources: entry 1: id must be lower-case letters")
    _refused(tmp_path, _json({"sources": [_source(kind="video")]}), r"source s: kind must be one of feed, arxiv")
    _refused(tmp_path, _json({"sources": [_source("github_releases", repo="lean4")]}), r"source s: repo must be owner/name")
    _refused(tmp_path, _json({"sources": [_source("hackernews", match="all")]}), r"source s: match must be one of any")
    _refused(tmp_path, _json({"sources": [_source(), _source()]}), r"duplicate source ids: \['s'\]")


@pytest.mark.parametrize("kind, key", [("feed", "url"), ("arxiv_rss", "url"), ("hf_papers", "url"),
                                       ("github_releases", "repo"), ("github_repos", "orgs")])
def test_each_kind_gets_the_settings_it_needs(tmp_path, kind, key):
    source = _source(kind)
    del source[key]
    _refused(tmp_path, _json({"sources": [source]}), rf"source s: kind {kind} needs {key}")


def test_unknown_keys_are_refused(tmp_path):
    _refused(tmp_path, SOURCE_LINES + "    enable: true\n", r"source s: enable is not a setting of kind hackernews")
    _refused(tmp_path, _json({"sources": [_source("feed", repo="a/b")]}), r"source s: repo is not a setting of kind feed")
    _refused(tmp_path, _json({"sources": [_source("hackernews", url="https://e.org")]}),
             r"source s: url is not a setting of kind hackernews")
    _refused(tmp_path, "claude:\n  max_token: 100\n", r"claude: max_token is not a setting of claude")
    _refused(tmp_path, "site:\n  name: A\n", r"site: name is not a setting of site")
    _refused(tmp_path, "keyword:\n  - Lean\n", r"keyword is not a section")


def test_sections_and_sources_must_have_their_shape(tmp_path):
    _refused(tmp_path, "- a\n", r"the file must be a mapping of sections")
    _refused(tmp_path, "claude: 5\nsources: []\n", r"claude must be a mapping of settings, not 5")
    _refused(tmp_path, "sources: {id: a}\n", r"sources must be a list of sources")
    _refused(tmp_path, "sources:\n", r"sources must be a list of sources, not null")
    _refused(tmp_path, "sources:\n  - a\n", r"sources: entry 1 must be a mapping of settings")
    _refused(tmp_path, "sources:\n  - {id: a, name: A}\n", r"sources: entry 1 \(a\) is missing kind, type")


@pytest.mark.parametrize("text", ["", "# only a comment\n", "null\n"], ids=["empty", "comment", "null"])
def test_an_empty_file_is_refused_and_no_sources_must_be_said(tmp_path, text):
    """An empty or truncated file would run with no sources and could still change the archive."""
    _refused(tmp_path, text, r"s\.yaml: the file is empty; for a config with no sources, write sources: \[\]")
    _refused(tmp_path, "site:\n  title: A\n", r"s\.yaml: sources is missing; for a config with no sources, write")
    assert _load(tmp_path, "sources: []\n").sources == []


# ---------- keywords ----------

KEYWORD_FEED = {**_source(enabled=True, filter="keywords")}


@pytest.mark.parametrize("phrase", ["---", " ", " - - "], ids=["hyphens", "space", "spaces-and-hyphens"])
def test_a_keyword_the_matcher_cannot_use_is_refused(tmp_path, phrase):
    _refused(tmp_path, _json({"keywords": ["Lean", phrase], "sources": []}),
             rf"top level: keywords: entry 2 \({re.escape(repr(phrase))}\) has only spaces and hyphens")


def test_sources_that_use_keywords_need_some(tmp_path):
    hn_search = _source("hackernews", enabled=True)
    for source in (KEYWORD_FEED, hn_search):
        _refused(tmp_path, _json({"sources": [source]}),
                 r"top level: keywords are needed, since these enabled sources use them: s")
        assert _load(tmp_path, _json({"keywords": ["Lean"], "sources": [source]})).keywords == ["Lean"]
    # Hacker News top stories (match: any) and disabled sources do not search or filter by keyword
    _load(tmp_path, _json({"sources": [_source("hackernews", enabled=True, match="any")]}))
    _load(tmp_path, _json({"sources": [{**KEYWORD_FEED, "enabled": False}]}))


def test_a_screened_source_cannot_also_filter_by_keywords(tmp_path):
    """run.py sends a needs_claude source's items to Claude before the keyword filter, which would
    so never run; a Hacker News keyword search still needs keywords on its own."""
    _refused(tmp_path, _json({"keywords": ["Lean"], "sources": [{**KEYWORD_FEED, "needs_claude": True}]}),
             r"source s: needs_claude: true and filter: keywords cannot go together")
    _load(tmp_path, _json({"sources": [_source(enabled=True, needs_claude=True)]}))  # filter: none
    _refused(tmp_path, _json({"sources": [_source("hackernews", enabled=True, needs_claude=True)]}),
             r"top level: keywords are needed, since these enabled sources use them: s")


@pytest.mark.parametrize("settings, match", [
    ({"messages": 10, "min_messages": 10, "min_people": 10}, None),
    ({"messages": 10, "min_messages": 11}, r"source s: min_messages \(11\) must be at most messages \(10\)"),
    ({"messages": 10, "min_people": 11}, r"source s: min_people \(11\) must be at most messages \(10\)"),
    ({"min_messages": 1000, "min_people": 1000}, None),  # messages left at its 1000
], ids=["equal", "min-messages-above", "min-people-above", "default-messages"])
def test_zulip_thresholds_fit_within_the_messages_read(tmp_path, settings, match):
    text = _json({"sources": [_source("zulip", **settings)]})
    if match is None:
        _load(tmp_path, text)
    else:
        _refused(tmp_path, text, match)


# ---------- the title-start list ----------

@pytest.mark.parametrize("text, phrases, starts", [
    ("Lean 4 challenge 31: prove it", ["Lean 4 challenge #"], True),
    ("Lean 4 challenge 31", ["Lean 4 challenge #"], True),
    ("Lean 4 challenge 31a", ["Lean 4 challenge #"], False),  # a # ends on a word boundary, as \d+\b did
    ("Lean 4 challenge : no number", ["Lean 4 challenge #"], False),
    ("Lean 4 challenge \u0663", ["Lean 4 challenge #"], False),  # an Arabic-Indic digit is not an ASCII digit
    ("Reto 31 de Lean 4: hola", ["Reto # de Lean 4"], True),
    ("Reto 31 de Lean 45", ["Reto # de Lean 4"], False),
    ("Merge pull request #12 from x", ["Merge pull request"], True),
    ("Merge pull requests", ["Merge pull request"], False),
    ("MERGE BRANCH 'main'", ["Merge branch"], True),
    ("merge branch", ["Merge branch"], True),
    ("Bump lean to v4.26", ["Bump"], True),
    ("Bump: lean", ["Bump"], True),
    ("Bumped lean", ["Bump"], False),
    (" Bump lean", ["Bump"], False),  # from the first character, as ^ did; no stripping
    ("Add a proof. Merge pull request", ["Merge pull request"], False),
    ("\u212aelvin", ["kelvin"], False),  # the Kelvin sign is not a k: only ASCII letters fold
    ("caf\u00e9 au lait", ["CAF\u00c9"], False),  # nor do other letters
    ("caf\u00e9 au lait", ["caf\u00e9"], True),
    ("a_b", ["a"], False), ("a-b", ["a"], True), ("a", ["a-"], False), ("a-", ["a-"], True), ("a-b", ["a-"], True),
    ("a--b", ["a-"], True), ("Re: x", ["Re:"], True), ("Re:x", ["Re:"], True),  # a phrase ending otherwise is a prefix
    ("x", ["x", "y"], True), ("y", ["x", "y"], True), ("z", ["x", "y"], False), ("", ["x"], False),
], ids=["challenge-colon", "challenge-end", "challenge-31a", "challenge-no-number", "arabic-indic-digit", "reto",
        "reto-45", "merge-pr", "merge-prs", "merge-branch-caps", "merge-branch-lower", "bump-space", "bump-colon",
        "bumped", "leading-space", "not-at-start", "kelvin-sign", "cafe-caps", "cafe", "underscore", "hyphen",
        "phrase-longer", "hyphen-end", "hyphen-then-letter", "hyphen-then-hyphen", "colon-then-space",
        "colon-then-letter", "first-of-two", "second-of-two", "neither", "empty-text"])
def test_title_starts_with(text, phrases, starts):
    assert title_starts_with(text, phrases) is starts


def test_title_starts_with_is_linear_on_long_texts():
    import time

    text = "1" * 100_000 + "a"  # a # takes all the digits once, and nothing goes back
    t0 = time.perf_counter()
    assert title_starts_with(text, ["#"] * 20) is False
    assert time.perf_counter() - t0 < 2


def test_title_starts_are_checked_in_the_config(tmp_path):
    _refused(tmp_path, _json({"sources": [_source(exclude_title_starts=["Lean 4 challenge ##"])]}),
             r"source s: exclude_title_starts: in 'Lean 4 challenge ##', a # is followed by a digit or another #")
    _refused(tmp_path, _json({"sources": [_source(exclude_title_starts=["#1"])]}), r"a # is followed by a digit")
    _refused(tmp_path, _json({"sources": [_source("hackernews", exclude_title_starts=["Ask HN"])]}),
             r"source s: exclude_title_starts is not a setting of kind hackernews")
    _refused(tmp_path, _json({"sources": [_source(exclude_titles="^Merge")]}),
             r"source s: exclude_titles is replaced by exclude_title_starts, a list of the phrases")


def test_the_live_title_starts_are_read_whole():
    """A # after a space starts a YAML comment, so an unquoted "Lean 4 challenge #" would lose
    its #; the live phrases must arrive as written."""
    cfg = load_config()
    for sid, phrases in {"mathstodon-leanprover": ["Lean 4 challenge #", "Reto # de Lean 4"],
                         "anthropic-formal-math": ["Merge pull request", "Merge branch", "Bump"],
                         "openai-math": ["Merge pull request", "Merge branch", "Bump"]}.items():
        assert cfg.source(sid).param("exclude_title_starts") == phrases


@pytest.mark.parametrize("sid, pattern", [
    ("mathstodon-leanprover", r"^(Lean 4 challenge \d+|Reto \d+ de Lean 4)\b"),
    ("anthropic-formal-math", r"^(Merge pull request|Merge branch|Bump )"),
    ("openai-math", r"^(Merge pull request|Merge branch|Bump )"),
], ids=["mathstodon-leanprover", "anthropic-formal-math", "openai-math"])
def test_live_title_starts_skip_what_the_old_patterns_skipped(sid, pattern):
    """Each live source keeps exactly the items of its fixture that its regular expression kept,
    the old rule worked out as feed.parse applied it: on each entry's parsed title and, for a
    social source, its full text, not on the title and text the items show."""
    import copy

    from news.sources import feed

    src = load_config().source(sid)
    content = fixture_path(sid).read_bytes()
    old = re.compile(pattern, re.IGNORECASE)
    excluded = {feed.entry_link(e) for e in feed.parse_feed(content).entries
                if old.search(e.get("title") or "") or (src.type == "social" and old.search(feed.entry_text(e)))}
    everything = copy.deepcopy(src)
    del everything.params["exclude_title_starts"]
    every_item = feed.parse(everything, content, NOW)
    assert excluded and [i["url"] for i in feed.parse(src, content, NOW)] == [
        i["url"] for i in every_item if i["url"] not in excluded]


def test_a_social_post_is_checked_on_its_title_and_on_its_text():
    """For a social source both inputs count: the entry's title, checked first, and its full text
    (HTML removed, whitespace collapsed); a post whose title starts with a phrase is skipped even
    when its text does not."""
    from news.sources import feed

    rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
<item><title>Bump</title><description>A theorem</description><link>https://e.org/1</link></item>
<item><title>Post</title><description>&lt;p&gt;Bump   lean&lt;/p&gt;</description><link>https://e.org/2</link></item>
<item><title>Post</title><description>A lemma, Bump</description><link>https://e.org/3</link></item>
</channel></rss>"""
    src = Source(id="s", name="S", kind="feed", type="social", url="https://e.org/feed",
                 params={"exclude_title_starts": ["Bump"]})
    assert [i["url"] for i in feed.parse(src, rss, NOW)] == ["https://e.org/3"]


# ---------- links and the Zulip site ----------

@pytest.mark.parametrize("url, match", [
    ("ftp://e.org/feed", "must start with http:// or https://"),  # requests has no adapter for it
    ("https://e.org/a feed", "must be a link without spaces"),  # requests would send a%20feed
], ids=["ftp", "space"])
def test_a_link_with_another_scheme_or_a_space_is_refused(tmp_path, url, match):
    _refused(tmp_path, _json({"sources": [_source(url=url)]}), rf"source s: url {match}")


@pytest.mark.parametrize("url, match", [
    ("https:/e.org/feed", "must start with http:// or https://"),
    ("https://:443/feed", "must name a host"),
    ("https:///feed", "must name a host"),
    ("https://example.org:abc/feed", "must be a link with a valid host and port"),
    ("https://example.org:99999/feed", "must be a link with a valid host and port"),
    ("https://[::1/feed", "must be a link with a valid host and port"),
    ("https://[example.org]/feed", "must be a link with a valid host and port|must have only an IPv6 address"),
    ("https://[v1.fe]/feed", "must have only an IPv6 address in brackets"),  # urlsplit takes it, requests does not
    ("https://.example.org/feed", "must have a host of ASCII letters, digits and hyphens between dots"),
    ("https://\U0001F34E.example.org/feed", r"must have a host of ASCII .* \(write an international name in punycode"),
], ids=["one-slash", "port-only", "no-host", "port-text", "port-too-big", "open-bracket", "name-in-brackets",
        "ipvfuture", "leading-dot", "emoji-host"])
def test_a_link_the_http_client_cannot_request_is_refused(tmp_path, url, match):
    e = _refused(tmp_path, _json({"sources": [_source(url=url)]}), rf"source s: url {match}")
    host = _netloc(url)
    assert url not in str(e) and (not host or host not in str(e))
    with pytest.raises((requests.exceptions.RequestException, ValueError)):
        requests.Request("GET", url).prepare()  # what the job would have met at fetch time


@pytest.mark.parametrize("url", ["https://example..org/feed", "https://exa_mple.org/feed", "https://example.org./feed"],
                         ids=["empty-label", "underscore", "final-dot"])
def test_a_host_outside_the_portable_rule_is_refused(tmp_path, url):
    """The host rule is the config's own, for both backends: labels of ASCII letters, digits and
    hyphens between dots, none empty. requests would take these, but they are not needed."""
    e = _refused(tmp_path, _json({"sources": [_source(url=url)]}), r"source s: url must have a host of ASCII letters")
    assert _netloc(url) not in str(e)


@pytest.mark.parametrize("url", ["https://e.org/feed", "http://e.org:8080/a?b=c#d", "https://[::1]/feed",
                                 "HTTPS://E.org/feed", "https://xn--80ak6aa92e.com/feed",
                                 "https://192.0.2.7/feed", "https://my-site.example.org/feed"])
def test_a_link_the_http_client_can_request_is_accepted(tmp_path, url):
    check_link(url)
    _load(tmp_path, _json({"sources": [_source(url=url)]}))
    requests.Request("GET", url).prepare()


@pytest.mark.parametrize("url", ["https://user:pw@e.org/feed", "https://user@e.org/feed", "https://:pw@e.org/feed",
                                 "http://u@192.0.2.7:8080/feed"])
def test_a_link_with_a_user_part_is_refused(tmp_path, url):
    """A user name or password before the host would be copied into the config a recording keeps
    and sent as Basic authentication (D55): refused, without showing the link."""
    e = _refused(tmp_path, _json({"sources": [_source(url=url)]}),
                 r"source s: url must not hold a user name or password \(user@\)$")
    assert url not in str(e) and _netloc(url) not in str(e) and "pw" not in str(e)


@pytest.mark.parametrize("url", ["https://user:pw@news.example.org/", " https://pw@news.example.org/"])
def test_a_site_url_with_a_user_part_is_refused(tmp_path, url):
    """The site's address is published in feed.xml and copied into recordings: a user part is
    refused, without showing it (D55). Left out, it is still empty."""
    e = _refused(tmp_path, _json({"site": {"url": url}, "sources": [_source()]}),
                 r"site: url must not hold a user name or password \(user@\)$")
    assert "pw" not in str(e) and "news.example.org" not in str(e)
    assert _load(tmp_path, _json({"sources": [_source()]})).site.get("url", "") == ""


SECRET = "https://MARKERUSER:MARKERPASS@example.org/feed?token=MARKERQUERY"


@pytest.mark.parametrize("text, match", [
    (_json({"sources": [_source(url="https://MARKERUSER:MARKERPASS@example.org:abc/feed?token=MARKERQUERY")]}),
     r"s\.yaml: source s: url must be a link with a valid host and port$"),
    (_json({"sources": [_source("zulip", site="https://MARKERUSER:MARKERPASS@leanprover.zulipchat.com/?token=MARKERQUERY")]}),
     r"s\.yaml: source s: site must not hold a user name \(user@\)$"),
    # PyYAML's own errors would print the line they are on
    ('sources:\n  - {id: s, name: S, kind: feed, type: blog, url: "https://e.org/f", url: "' + SECRET + '"}\n',
     r"s\.yaml, line 2: source s: url is given twice$"),
    ('sources:\n  - {url: "' + SECRET + '"\n  - x\n',  # PyYAML quotes the first 36 characters after the {
     r"s\.yaml, line 3: while parsing a flow mapping, expected ',' or '\}', but got '-'$"),
    # a value of the wrong shape is described by its type, never its contents
    ('sources:\n  - {id: s, name: S, kind: feed, type: blog, url: ["https://example.org/feed?token=MARKER"]}\n',
     r"s\.yaml: source s: url must be a non-empty text, not a list$"),
    ('sources:\n  id: s\n  name: S\n  kind: feed\n  type: blog\n  url: "' + SECRET + '"\n',  # the dash left out
     r"s\.yaml: sources must be a list of sources, not a mapping$"),
    ('sources:\n  - {id: s, name: S, kind: zulip, type: lean, site: {"' + SECRET + '": 1}}\n',
     r"s\.yaml: source s: site must be a non-empty text, not a mapping$"),
], ids=["url", "zulip-site", "repeated-key", "syntax", "url-as-list", "sources-without-dash", "site-as-mapping"])
def test_a_link_is_never_shown_in_an_error(tmp_path, text, match):
    """A link may hold a password or a token: an error names the file, source, key and rule only,
    in the message and anywhere in the chained exceptions a traceback would print."""
    e = _refused(tmp_path, text, match)
    shown = "".join(traceback.format_exception(type(e), e, e.__traceback__))
    assert "MARKER" not in shown


@pytest.mark.parametrize("site", [
    "https://leanprover.zulipchat.com",
    "https://leanprover.zulipchat.com/",
    "https://leanprover.zulipchat.com:443",
    "https://leanprover.zulipchat.com:443/",
    "HTTPS://LeanProver.ZulipChat.COM",  # scheme and host are compared in lower case
    "https://a-b.zulipchat.com",
])
def test_zulip_site_on_zulipchat_is_accepted(site):
    check_zulip_site(site)


@pytest.mark.parametrize("site, match", [
    ("http://leanprover.zulipchat.com", "must start with https://"),
    ("https://leanprover.zulipchat.com:8443", "must use port 443 or name no port"),
    ("https://leanprover.zulipchat.com:", "must use port 443 or name no port"),
    ("https://user@leanprover.zulipchat.com", r"must not hold a user name \(user@\)"),
    ("https://zulipchat.com", "must be on a host of the form <name>.zulipchat.com"),
    ("https://a.zulipchat.com.evil.org", "must be on a host of the form"),
    ("https://evil.org", "must be on a host of the form"),
    ("https://a.b.zulipchat.com", "must be on a host of the form"),
    ("https://leanprover.zulipchat.com/api", "must not have a path"),
    ("https://leanprover.zulipchat.com/?a=1", "must not have a query"),
    ("https://leanprover.zulipchat.com?", "must not have a query"),
    ("https://leanprover.zulipchat.com/#narrow", "must not have a fragment"),
    ("https://lean\tprover.zulipchat.com", "must be a link without spaces"),  # urlsplit drops the tab
    (" https://leanprover.zulipchat.com", "must be a link without spaces"),  # and a leading space
    ("https://[leanprover.zulipchat.com", "is not a valid link"),
], ids=["http", "port-8443", "empty-port", "user", "bare-zulipchat", "zulipchat-then-other", "other-host", "two-labels",
        "path", "query", "empty-query", "fragment", "tab", "leading-space", "unclosed-ipv6"])
def test_zulip_site_elsewhere_is_refused(site, match):
    with pytest.raises(ConfigError, match=match):
        check_zulip_site(site)


def test_zulip_site_is_checked_in_the_config(tmp_path):
    e = _refused(tmp_path, _json({"sources": [_source("zulip", site="https://zulip.example.org")]}),
                 r"source s: site must be on a host of the form <name>.zulipchat.com$")
    assert "example.org" not in str(e)


def test_the_default_zulip_site_is_checked_when_a_source_leaves_it_out(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(config, "check_zulip_site", lambda text: seen.append(text))
    _load(tmp_path, _json({"sources": [_source("zulip")]}))
    assert seen == [DEFAULT_ZULIP_SITE]


# ---------- synonyms ----------

def test_synonyms_are_read_in_the_subset_and_checked(tmp_path):
    p = tmp_path / "syn.yaml"
    p.write_text("synonyms:\n  - [Coq, ' rocq ', '']\n  - [solo]\n", encoding="utf-8")
    assert load_synonyms(p) == [["coq", "rocq"]]
    for text, match in [("synonyms:\n  - &g [a, b]\n", r"syn\.yaml, line 2: synonyms: entry 1: anchors \(&g\)"),
                        ("synonyms:\n  - [a, 1]\n", r"syn\.yaml: synonyms: group 1: each word or phrase must be text, not 1"),
                        ("synonyms:\n  - a\n", r"syn\.yaml: synonyms: group 1 must be a list"),
                        ("synonym:\n  - [a, b]\n", r"syn\.yaml: synonym is not a key of this file"),
                        ("null\n", r"syn\.yaml: the file is empty; for no synonyms, write synonyms: \[\] or delete"),
                        ("", r"syn\.yaml: the file is empty"),
                        ("synonyms:\n", r"syn\.yaml: synonyms must be a list of groups, not null")]:
        p.write_text(text, encoding="utf-8")
        with pytest.raises(ConfigError, match=match):
            load_synonyms(p)
    p.write_text("synonyms: []\n", encoding="utf-8")
    assert load_synonyms(p) == []
    assert load_synonyms(tmp_path / "missing.yaml") == []  # no file: no synonyms, as before
    assert load_synonyms(SYNONYMS_PATH)


# ---------- the live config ----------

# What the loader before 0a-2 left out of `params` (written out, so a change to the loader shows).
BASE_FIELDS_BEFORE = {"id", "name", "kind", "type", "url", "enabled", "filter", "every", "note"}


class _FullYamlButDates(yaml.SafeLoader):
    """PyYAML's full YAML 1.1 reader, as the loader before 0a-2 used it, but with dates left as
    text at every level, as both readers now leave them."""

    yaml_implicit_resolvers = {first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
                               for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()}


def test_live_config_reads_as_the_loader_before_read_it():
    """The live file gives the values the loader before 0a-2 gave: PyYAML's full reader (dates
    aside, which are now text), then that loader's conversions (str() of site values and
    keywords, ClaudeSettings, Source): the subset loses nothing the config uses. The comparison
    with the old loader itself, dates and the old exclude_titles included, is on fixed fixtures:
    the migration tests above and the gate run on a copy of the live data."""
    raw = yaml.load(CONFIG_PATH.read_text(encoding="utf-8"), Loader=_FullYamlButDates) or {}
    cfg = load_config()
    assert cfg.keywords == [str(k) for k in raw.get("keywords") or []]
    assert cfg.site == {k: str(v) for k, v in (raw.get("site") or {}).items()}
    fields = {f.name for f in dataclasses.fields(ClaudeSettings)}
    assert dataclasses.asdict(cfg.claude) == {**dataclasses.asdict(ClaudeSettings()),
                                              **{k: v for k, v in (raw.get("claude") or {}).items() if k in fields}}
    entries = raw.get("sources") or []
    assert len(cfg.sources) == len(entries)
    resolved = resolved_settings(cfg)
    assert json.loads(json.dumps(resolved)) == resolved
    for entry, src, res in zip(entries, cfg.sources, resolved["sources"]):
        assert (src.id, src.name, src.kind, src.type, src.url, src.enabled, src.filter, src.every) == (
            str(entry["id"]), str(entry["name"]), str(entry["kind"]), str(entry["type"]), entry.get("url"),
            bool(entry.get("enabled", False)), str(entry.get("filter", "none")), str(entry.get("every", "1h")))
        assert src.params == {k: v for k, v in entry.items() if k not in BASE_FIELDS_BEFORE}
        assert {k: v for k, v in entry.items() if k != "note"} == {k: res[k] for k in entry if k != "note"}


# ---------- resolved settings and defaults ----------

ONE_OF_EACH = {"sources": [
    {"id": "f", "name": "F", "kind": "feed", "type": "blog", "url": "https://e.org/feed", "note": "text"},
    {"id": "a", "name": "A", "kind": "arxiv", "type": "paper"},
    {"id": "r", "name": "R", "kind": "arxiv_rss", "type": "paper", "url": "https://e.org/rss"},
    {"id": "g", "name": "G", "kind": "github_releases", "type": "lean", "repo": "leanprover/lean4"},
    {"id": "o", "name": "O", "kind": "github_repos", "type": "lean", "orgs": ["leanprover"]},
    {"id": "h", "name": "H", "kind": "hackernews", "type": "news", "min_points": 7},
    {"id": "p", "name": "P", "kind": "hf_papers", "type": "paper", "url": "https://e.org/papers"},
    {"id": "z", "name": "Z", "kind": "zulip", "type": "lean", "channel": "Research"},
]}


def test_resolved_settings_fill_in_what_the_code_falls_back_on(tmp_path):
    """Pinned by hand for one minimal source of each kind, in the order of the table: each
    platform is its id, the Zulip channels are [channel], the release label is the repo, the
    arXiv timeout is the HTTP client's, the feed title is the Atom feed's, note is left out,
    and null is left only where nothing takes a setting's place."""
    cfg = _load(tmp_path, _json(ONE_OF_EACH))

    def every(sid: str) -> dict:
        return {"enabled": False, "filter": "none", "every": "1h", "platform": sid, "trusted": False,
                "needs_claude": False, "max_age_days": 30, "stale_after_days": None}

    expected = {
        "site": {"title": "AI and formalization news", "url": "", "repository": None},
        "keywords": [],
        "claude": {"model": "claude-haiku-5-5", "effort": "low", "max_items_per_run": 100, "max_tokens": 16000,
                   "retry_days": 3},
        "sources": [
            {"id": "f", "name": "F", "kind": "feed", "type": "blog", "url": "https://e.org/feed", **every("f"),
             "exclude_title_starts": [], "categories": [], "author": None},
            {"id": "a", "name": "A", "kind": "arxiv", "type": "paper", **every("a"), "query": "", "timeout": 20},
            {"id": "r", "name": "R", "kind": "arxiv_rss", "type": "paper", "url": "https://e.org/rss", **every("r")},
            {"id": "g", "name": "G", "kind": "github_releases", "type": "lean", **every("g"),
             "repo": "leanprover/lean4", "label": "leanprover/lean4", "stable_only": False},
            {"id": "o", "name": "O", "kind": "github_repos", "type": "lean", **every("o"), "orgs": ["leanprover"],
             "language": None, "search_days": 120, "watch_start": None},
            {"id": "h", "name": "H", "kind": "hackernews", "type": "news", **every("h"), "min_points": 7,
             "lookback_hours": 48, "match": None},
            {"id": "p", "name": "P", "kind": "hf_papers", "type": "paper", "url": "https://e.org/papers", **every("p")},
            {"id": "z", "name": "Z", "kind": "zulip", "type": "lean", **every("z"),
             "site": "https://leanprover.zulipchat.com", "channels": ["Research"], "channel": "Research",
             "messages": 1000, "min_messages": 1, "min_people": 1, "lookback_hours": None},
        ],
    }
    assert json.dumps(resolved_settings(cfg)) == json.dumps(expected)  # the order of keys too


def test_resolved_fallbacks_are_what_the_consumers_use(tmp_path, monkeypatch):
    """The values pinned above, observed where the code uses them."""
    from news.feed_xml import build_atom
    from news.net import HttpClient
    from news.rank import platform_of
    from news.sources import FetchContext, arxiv, github_releases, zulip

    cfg = _load(tmp_path, _json(ONE_OF_EACH))
    # feed.xml's title without a site title
    assert "<title>AI and formalization news (Beneficial AI Foundation)</title>" in build_atom([], {})
    # feed.xml built from the site as given and from the site as resolved: the same id and links
    import xml.etree.ElementTree as ET

    def head(site):
        root = ET.fromstring(build_atom([], site))
        ns = {"a": "http://www.w3.org/2005/Atom"}
        return (root.find("a:id", ns).text, root.find("a:title", ns).text,
                sorted((link.get("rel"), link.get("href")) for link in root.findall("a:link", ns)))

    for site in ({}, {"url": "https://example.org/news"}, {"url": "https://example.org/news/", "title": "T"}):
        given = _load(tmp_path, _json({"site": site, "sources": []}))
        assert head(given.site) == head(resolved_settings(given)["site"])
    # the platform Top counts coverage by
    assert platform_of(cfg)("g") == "g"
    # the release titles
    titles = [i["title"] for i in github_releases.parse(cfg.source("g"), fixture_path("lean4-releases").read_bytes(), NOW)]
    assert titles and all(t.startswith("leanprover/lean4 ") or "leanprover/lean4" in t.lower() for t in titles)
    # the arXiv request's timeout (a full first page asks for a second one)
    page = fixture_path("arxiv-api").read_bytes()
    session, adapter = scripted_session([(200, {}, page), (200, {}, page)])
    monkeypatch.setattr(arxiv, "PAUSE_SECONDS", 0)
    arxiv.fetch(cfg.source("a"), FetchContext(http=HttpClient({}, session=session), now=NOW, keywords=[]))
    assert adapter.sent and {s["timeout"] for s in adapter.sent} == {20}
    # the Zulip channels and site requested
    monkeypatch.setenv("ZULIP_EMAIL", "bot@example.org")
    monkeypatch.setenv("ZULIP_API_KEY", "key")
    asked = []

    def zulip_get(url, params=None, **kw):
        asked.append((url, json.loads(params["narrow"])[0]["operand"]))
        return SimpleNamespace(status=200, content=b'{"result": "success", "messages": []}', not_modified=False)

    zulip.fetch(cfg.source("z"), FetchContext(http=SimpleNamespace(get=zulip_get), now=NOW, keywords=[]))
    assert asked == [("https://leanprover.zulipchat.com/api/v1/messages", "Research")]


def _param_default(path, call, module) -> object:
    """The default a `source.param(key, default)` call gives, positional or as default=, or None
    when it gives none. A form this cannot read (more arguments, *args, **kwargs, another
    keyword) fails the test rather than pass unread."""
    readable = (not any(isinstance(a, ast.Starred) for a in call.args) and len(call.args) + len(call.keywords) <= 2
                and all(k.arg == "default" for k in call.keywords) and len(call.args) >= 1)
    assert readable, f"{path}:{call.lineno}: cannot read this param() call"
    given = call.args[1:] + [k.value for k in call.keywords]
    if not given:
        return None
    arg = given[0]
    if isinstance(arg, ast.Name):
        if hasattr(module, arg.id):
            return getattr(module, arg.id)
        # within_age takes the default from its caller: run.py and fetch_sources pass DEFAULT_MAX_AGE_DAYS
        assert (path.name, arg.id) == ("fetch.py", "max_age_days"), f"{path}: unknown default {arg.id}"
        return module.DEFAULT_MAX_AGE_DAYS
    return ast.literal_eval(arg)


def test_every_param_call_agrees_with_the_table():
    """Each `source.param(key, default)` in the code reads a key of the table for the kinds it
    serves (its own kind in news/sources/, every kind the key applies to elsewhere) with the
    table's default, of the same type. A boolean read with no default is read for its truth,
    so None there is the table's False."""
    calls = 0
    for path in sorted((ROOT / "news").rglob("*.py")):
        found = [call for call in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                 if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "param"]
        if not found:
            continue
        module = importlib.import_module(".".join(path.relative_to(ROOT).with_suffix("").parts))
        for call in found:
            calls += 1
            key = ast.literal_eval(call.args[0])
            default = _param_default(path, call, module)
            kinds = [path.stem] if path.stem in KINDS else [k for k in KINDS if key in settings_of(k)]
            assert kinds, f"{path}:{call.lineno}: {key} is not a setting of any kind"
            for kind in kinds:
                setting = settings_of(kind).get(key)
                assert setting is not None, f"{path}:{call.lineno}: {key} is not a setting of kind {kind}"
                expected = setting.default
                if default is None and setting.type == "bool":
                    expected = None if expected is False else expected
                assert (type(default), default) == (type(expected), expected), \
                    f"{path}:{call.lineno}: {kind}.{key} defaults to {default!r}, table {expected!r}"
    assert calls >= 30


def test_dataclass_defaults_agree_with_the_table():
    from news.sources import zulip

    claude = settings_of("claude")
    assert {k: (type(v), v) for k, v in dataclasses.asdict(ClaudeSettings()).items()} == {
        k: (type(s.default), s.default) for k, s in claude.items()}
    plain = Source(id="s", name="S", kind="feed", type="news")
    for key in ("enabled", "filter", "every"):
        default = settings_of("feed")[key].default
        assert (type(getattr(plain, key)), getattr(plain, key)) == (type(default), default)
    assert zulip.DEFAULT_SITE == DEFAULT_ZULIP_SITE == settings_of("zulip")["site"].default


# Settings whose default is "none given": required ones, and those whose absence means no
# value at all (resolved_settings fills in the fallbacks of the others).
ABSENT = {"id", "name", "kind", "type", "url", "repo", "repository", "note", "platform", "stale_after_days", "author",
          "timeout", "label", "language", "watch_start", "match", "channels", "lookback_hours"}
TYPE_OF = {"bool": bool, "whole": int, "list": list, "title_starts": list, "text": str, "date": str, "link": str,
           "zulip_site": str, "site_url": str}


@pytest.mark.parametrize("s", SETTINGS, ids=lambda s: f"{s.kinds[0]}.{s.key}")
def test_every_default_has_its_settings_type_and_fits(s):
    """A default is of its setting's type exactly (0 is not False), and a non-empty one fits the
    setting like a given value; an empty list or text stands for none given."""
    if s.default is None:
        assert s.key in ABSENT
        return
    assert type(s.default) is TYPE_OF[s.type]
    if s.default not in ([], ""):
        config._check_value(s, s.default, "default")


# ---------- a config error stops the run before anything is fetched or written ----------

def _existing_data(tmp_path, cfg):
    from news.run import run

    run(cfg, data_dir=tmp_path / "data", fetcher=FixtureFetcher(), now=NOW, use_claude=False,
        synonyms=[["coq", "rocq"]], log=lambda s: None)
    return {str(p.relative_to(tmp_path)): p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file()}


def _files(tmp_path):
    return {str(p.relative_to(tmp_path)): p.read_bytes() for p in (tmp_path / "data").rglob("*") if p.is_file()}


def _one_enabled_source():
    cfg = load_config()
    cfg.sources = [cfg.source("xena")]
    assert cfg.sources[0].enabled
    return cfg


def test_a_broken_synonyms_file_stops_the_run_before_anything_is_fetched_or_written(tmp_path, monkeypatch):
    from news import run as run_module

    before = _existing_data(tmp_path, _one_enabled_source())
    bad = _write(tmp_path, "synonyms:\n  - [a, yes]\n", "syn.yaml")
    monkeypatch.setattr(run_module, "load_synonyms", lambda: load_synonyms(bad))
    fetcher = FixtureFetcher()
    with pytest.raises(ConfigError, match=r"syn\.yaml, line 2: synonyms: entry 1: entry 2: yes would be read as a boolean"):
        run_module.run(_one_enabled_source(), data_dir=tmp_path / "data", fetcher=fetcher, now=NOW, use_claude=False,
                       log=lambda s: None)
    assert fetcher.calls == {} and _files(tmp_path) == before


@pytest.mark.parametrize("text, match", [
    ('keywords: ["---"]\nsources: [{id: s, name: S, kind: feed, type: blog, url: "https://e.org/f", enabled: true}]\n',
     r"keywords: entry 1 \('---'\) has only spaces and hyphens"),
    ("sources:\n  - {id: s, name: S, kind: feed, type: blog, url: 'https://e.org/f', enabled: true, enable: true}\n",
     r"source s: enable is not a setting of kind feed"),
    ("", r"the file is empty"),
], ids=["keyword", "unknown-key", "empty"])
def test_a_broken_sources_file_stops_the_run_before_anything_is_fetched_or_written(tmp_path, monkeypatch, text, match):
    from news import run as run_module

    before = _existing_data(tmp_path, _one_enabled_source())
    fetched = []
    monkeypatch.setattr(run_module, "fetch_sources", lambda *a, **kw: fetched.append(a))
    bad = _write(tmp_path, text)
    with pytest.raises(ConfigError, match=match):
        run_module.main(["--config", str(bad), "--data-dir", str(tmp_path / "data"), "--no-claude"])
    assert fetched == [] and _files(tmp_path) == before


def test_the_offline_check_refuses_arguments_it_does_not_know():
    """An unknown option or a third path is refused (exit status 2), so `--synonyms bad.yaml`
    cannot pass as a check of a file that was never read."""
    for argv in (["config/sources.yaml", "--synonyms", "bad.yaml"], ["a.yaml", "b.yaml", "c.yaml"]):
        with pytest.raises(SystemExit) as e:
            config.main(argv)
        assert e.value.code == 2
    r = subprocess.run([sys.executable, "-B", "-m", "news.config", "config/sources.yaml", "--synonyms", "bad.yaml"],
                       cwd=ROOT, capture_output=True, text=True)
    # Python 3.12's argparse reads bad.yaml as the second path and names only --synonyms; 3.10 names both.
    assert r.returncode == 2 and "unrecognized arguments: --synonyms" in r.stderr


def test_the_synonyms_file_is_read_once(tmp_path, monkeypatch):
    """A synonyms file deleted between a check and the read means no synonyms, like a missing
    one; any other failure to read it is still an error."""
    p = _write(tmp_path, "synonyms: [[a, b]]\n", "syn.yaml")
    real = Path.read_bytes

    def failing(error):
        return lambda self: (_ for _ in ()).throw(error(self)) if self == p else real(self)

    monkeypatch.setattr(Path, "read_bytes", failing(FileNotFoundError))
    assert load_synonyms(p) == []
    monkeypatch.setattr(Path, "read_bytes", failing(PermissionError))
    with pytest.raises(PermissionError):
        load_synonyms(p)


def test_the_offline_check_loads_both_files(tmp_path, capsys):
    assert config.main([]) == 0
    assert "sources" in capsys.readouterr().out
    bad = _write(tmp_path, "synonyms:\n  - [a, 1]\n", "syn.yaml")
    assert config.main([str(CONFIG_PATH), str(bad)]) == 1
    assert "each word or phrase must be text" in capsys.readouterr().err

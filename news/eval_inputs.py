"""Inputs for the single-function driver (news/eval.py, D56): calls made from a fixed seed, or
from every stored item of an archive.

    python -m news.eval_inputs --seed N [--size K]       # K generated calls of each function (default 100)
    python -m news.eval_inputs --data-dir DIR [--config P] [--synonyms Q]   # calls on every stored item

Either mode takes `--only NAME,...`: only the calls of those functions, exactly the lines the full
output holds for them, in the same order (so K generated calls of each name given).

Both write one call per line, as the driver reads them. Generated calls depend only on the seed and
the size: the same bytes on every run and every supported Python (3.10 to 3.12), since they use
only `random.Random(int)` with `randrange` and `choice`, and characters from fixed lists, never a
set's order or a Unicode category. Each function has its own random source, so changing one
generator leaves the calls of the others as they were. The Lean backend reads the same files; it
never reproduces Python's random source.

Calls on stored items (`stored`) are, first, calls the hourly run makes with that archive and
config: each item's link and dates, and the whole archive's order (on the rows as loaded), groups,
documents, ranks and search rows; and second, synthetic probes over stored items, which the run does
not make with these arguments: the title starts of the item's own source on its stored title (and,
for a social feed, its stored text), which the run checks on the title and text as delivered, before
they are cleaned; the title and text functions on its title and text; its keyword match; its
coverage by itself; its points alone; and the stored same-story answers checked against every
visible item. Each call's `note`
names its item and argument (or "archive"). Stored mode writes the whole corpus, every stored text
included, to standard output: send it to a file outside the code checkout, never committed.
"""

from __future__ import annotations

import argparse
import hashlib
import random
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

from news.build import Refused, read_inputs
from news.config import CONFIG_PATH
from news.eval import dumps
from news.groups import group_ids
from news.rank import platform_of
from news.store import hidden_document, is_hidden, news_document
from news.util import writable

# ---------- characters and words, from fixed lists ----------

# White space and near-white space of many kinds: ASCII, the C1 NEL, no-break and wide spaces,
# line and paragraph separators, a zero-width space and a byte-order mark (neither is white space).
SPACES = [" ", "\t", "\n", "\r", "\x0b", "\x0c", "\x1c", "\x1f", "\x85", "\xa0", "\u1680", "\u2003",
          "\u2007", "\u200a", "\u2028", "\u2029", "\u202f", "\u3000", "\u200b", "\ufeff"]
CONTROLS = ["\x00", "\x01", "\x07", "\x08", "\x1b", "\x7f", "\x80", "\x9f"]
# Words in many scripts, all assigned by Unicode 13.0 (Python 3.10's tables): Latin with
# accents, Greek, Cyrillic, Han, Hangul, Arabic, Hebrew, Devanagari, Thai, emoji (one with a joiner),
# combining marks, ligatures, full-width forms, the Kelvin sign, dotted and dotless i, the sharp s,
# mathematical letters, superscripts and a Roman numeral.
WORDS = ["Lean", "proof", "theorem", "Coq", "Rocq", "Isabelle", "Agda", "Mathlib", "formal", "verification",
         "autoformalization", "autoformalisation", "LLM", "AI", "model", "benchmark", "4", "2026", "v1.2",
         "Théorème", "Gödel", "Łukasiewicz", "Erdős", "naïve", "Straße", "Θεώρημα", "λόγος", "Теорема",
         "доказательство", "定理", "証明", "형식", "검증", "برهان", "הוכחה", "प्रमेय", "ทฤษฎีบท", "🧮", "✅",
         "👩\u200d💻", "e\u0301", "a\u0308", "ﬁ", "ﬀ", "Ｌｅａｎ", "４", "\u212a", "İ", "ı", "ß", "𝔽", "𝕃𝕖𝕒𝕟", "x²",
         "Ⅻ", "C++", "F*", "TLA+", "Isabelle/HOL", "miniF2F", "Lean-4", "LEAN4", "Coquand", "Leaning"]
PUNCTUATION = [":", "-", "—", ",", ".", "!", "?", "(", ")", "[", "]", "'", '"', "/", "#", "&", "…", "：", "_"]

SCHEMES = ["https", "http", "HTTPS", "Http", "", "ftp"]
HOSTS = ["example.org", "EXAMPLE.org", "www.example.org.", "arxiv.org", "www.arxiv.org", "export.arxiv.org",
         "huggingface.co", "leanprover.zulipchat.com", "github.com", "news.ycombinator.com", "bücher.example",
         "xn--bcher-kva.example", "127.0.0.1", "[::1]", "[2001:db8::1]", "[::1", "ex：org", "ex／org",
         "", "user:pw@example.org", "example.org:80", "example.org:443", "example.org:443:443",
         "example.org:80:80", "example.org:8080", "example.org:", ":443"]
PATHS = ["", "/", "//", "/a", "/a/", "/a//", "/abs/2401.12345", "/abs/2401.12345v2", "/pdf/2401.12345v1.pdf",
         "/html/2401.12345", "/abs/2401.12345//", "/abs/math.AG/0601001", "/abs/hep-th/9901001v3",
         "/papers/2401.12345", "/%7Euser", "/a%zzb", "/a%e9b", "/a%ff", "/a%", "/ü", "/a b", "/a+b",
         "/trailing/ ", "/x/\t", "/owner/repo", "/owner/repo-2026", "/../a", "/a;b"]
QUERIES = ["", "?", "?a=1", "?a=1&a=2", "?a=&b", "?utm_source=x&id=3", "?UTM_Medium=y", "?q=a+b", "?q=%20",
           "?q=%zz", "?q=%e9", "?q=%C3%A9", "?&&", "?a=1;b=2", "?x=ü", "?=", "?a==b", "?%61=1"]
FRAGMENTS = ["", "#", "#top", "#narrow/stream/1-general/topic/x/near/123", "#narrow/channel/2-ai/near/abc",
             "#narrow/near/7", "#Narrow/x"]
DATES = ["2026-11-23T03:17:00Z", "2026-11-20T00:00:00Z", "2026-11-30T23:59:59Z", "2026-12-01T00:00:00Z",
         "2024-02-29T12:00:00Z", "2026-02-29T12:00:00Z", "2026-13-01T00:00:00Z", "2026-00-10T00:00:00Z",
         "2026-11-31T00:00:00Z", "0000-01-01T00:00:00Z", "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z",
         "2026-11-23T24:00:00Z", "2026-11-23T23:60:00Z", "2026-11-23T23:59:60Z"]
# Other forms of date text, as replies give them. Python 3.11 reads more forms than 3.10 (such as
# 20260101T000000Z or a fraction of one digit), so these give different results there; the job
# runs 3.12. Offsets stay off years 1 and 9999, where Python's conversion to UTC fails.
DATE_FORMS = ["2026-11-23", "2026-11-23T03:17", "2026-11-23T03:17:00+05:30", "2026-11-23T03:17:00-08:00",
              "2026-11-23T03:17:00.5Z", "2026-11-23T03:17:00.123456Z", "2026-11-23T03:17:00.123Z",
              "2026-11-23 03:17:00Z", "20261123T031700Z", "2026-W48-1T00:00:00Z", "2026-11-23T03Z",
              "2026-11-23T03:17:00,5Z", "2026-11-23T03:17:00+0530", "", "garbage", "2026-11-23T03:17:00ZZ",
              " 2026-11-23T03:17:00Z", "1000-01-01T00:30:00+01:00"]
PHRASES = ["Lean 4", "Lean", "Coq", "Rocq", "Isabelle", "formal verification", "proof assistant", "theorem prover",
           "autoformalization", "autoformalisation", "Agda", "Mathlib", "SMT", "C++", "F*", "a.b", "x-y", "  ", "-",
           "Lean-4", "LEAN4", "TLA+", "Dafny", "HOL4", "Isabelle/HOL", "miniF2F", "proof", "proofs", "Théorème",
           "定理", "\u212a", "İ"]
TITLE_STARTS = ["Merge pull request", "Merge branch", "Bump", "bump:", "Lean 4 challenge #", "Reto # de Lean 4",
                "a-", "Release v#", "#", "x#y", "[bot]", "Ünï", "Re: ", "_", "##", "#1"]
HTML_PARTS = ["<p>", "</p>", "<br>", "<BR/>", "<br />", "</li>", "<li>", "<div class='x'>", "</div>",
              '<a href="https://example.org/x">', "</a>", "<", ">", "<<b>>", "<!-- c -->", "&amp;", "&lt;",
              "&gt;", "&quot;", "&#39;", "&nbsp;", "&notit;", "&not", "&notin;", "&#x80;", "&#0;", "&#x0;",
              "&#xd800;", "&#1114112;", "&#128512;", "&#x1F600;", "&amp;amp;", "&ampx", "&#;", "&#x;",
              "&unknown;", "&AMP;", "&eacute;", "&Eacute", "&#9;", "&#13;", "&#x85;", "&#65;&#x42;"]
SOURCES = [("arxiv-api", "arXiv"), ("arxiv-rss", "arXiv cs.LO"), ("hackernews", "Hacker News"),
           ("hackernews-top", "Hacker News"), ("hf-daily-papers", "Hugging Face"), ("lean-zulip", "Lean Zulip"),
           ("mathstodon-leanprover", "#leanprover"), ("lab-lean-repos", "GitHub"), ("tao-blog", "Terence Tao")]
PLATFORMS = ["arxiv", "hackernews", "github", "lean-zulip", "mathstodon", "bluesky"]
TYPES = ["paper", "lean", "news", "event", "blog", "social"]


def _rng(seed: int, name: str) -> random.Random:
    """The random source of one function's calls: seeded with an integer made from the seed and
    the function's name (sha256), so each generator has its own sequence."""
    digest = hashlib.sha256(f"{seed}:{name}".encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def _chance(rng: random.Random, percent: int) -> bool:
    return rng.randrange(100) < percent


def _pick_some(rng: random.Random, pool: list[Any], most: int) -> list[Any]:
    return [rng.choice(pool) for _ in range(rng.randrange(most + 1))]


def _noise(rng: random.Random, text: str) -> str:
    """`text` with a white space or control character inserted, now and then."""
    if not text or not _chance(rng, 25):
        return text
    at = rng.randrange(len(text) + 1)
    return text[:at] + rng.choice(SPACES + CONTROLS) + text[at:]


# ---------- links, texts, dates ----------

def link(rng: random.Random) -> str:
    """A link: schemes, hosts (default ports, user parts, IPv6, a full-width colon), paths (paper
    links in every form, bad percent escapes, trailing slashes and spaces), queries (`+`, blank and
    repeated parameters, utm_ ones) and fragments (Zulip messages), with spaces around now and then."""
    scheme = rng.choice(SCHEMES)
    head = f"{scheme}://" if scheme or _chance(rng, 50) else rng.choice(["//", "", "https:"])
    url = head + rng.choice(HOSTS) + rng.choice(PATHS) + rng.choice(QUERIES) + rng.choice(FRAGMENTS)
    url = _noise(rng, url)
    if _chance(rng, 15):
        url = rng.choice(SPACES) + url + rng.choice(SPACES)
    return url


def title(rng: random.Random, most: int = 8) -> str:
    words = [rng.choice(WORDS + PUNCTUATION) for _ in range(rng.randrange(most + 1))]
    text = "".join(w + (rng.choice(SPACES) if _chance(rng, 10) else " ") for w in words).rstrip(" ")
    return _noise(rng, text)


def html_text(rng: random.Random) -> str:
    parts = [rng.choice(HTML_PARTS + WORDS + SPACES) for _ in range(rng.randrange(12))]
    return "".join(p + (" " if _chance(rng, 30) else "") for p in parts)


def date_text(rng: random.Random) -> str | None:
    if _chance(rng, 5):
        return None
    return rng.choice(DATES + DATE_FORMS)


# ---------- stored rows ----------

def _stamp(rng: random.Random, readable: int = 95) -> str:
    """A date in the archive's form (the schema's pattern), within a few weeks, ties likely; now and
    then one that matches the pattern but is no date."""
    if not _chance(rng, readable):
        return rng.choice(["2026-02-30T00:00:00Z", "2026-13-01T00:00:00Z", "2026-11-23T25:00:00Z"])
    day, hour = rng.randrange(1, 29), rng.choice([0, 0, 3, 12, 23])
    return f"2026-{rng.choice(['10', '11', '11', '12'])}-{day:02d}T{hour:02d}:{rng.choice([0, 17, 59]):02d}:00Z"


MISSING_ID = "u:0000000000000000"  # an id no generated row has


def _row_link(rng: random.Random, n: int) -> tuple[str, str]:
    """A normalised link and its id (as make_id gives it, worked out here so that the calls do not
    depend on the functions they test): papers, repositories in series, Zulip messages, posts and
    pages."""
    kind = rng.randrange(6)
    if kind == 0:
        paper = f"2411.{10000 + rng.randrange(40):05d}"
        return f"https://arxiv.org/abs/{paper}", f"arxiv:{paper}"
    if kind == 1:
        owner = rng.choice(["deepmind", "openai", "leanprover"])
        name = rng.choice(["formal-papers", "lean-proofs", "mathlib-tools"])
        suffix = rng.choice(["", "", "-2026", "-v2", "_1.0", "-1990s", "-1", "-256", "-v1.2"])
        url = f"https://github.com/{owner}/{name}{suffix}"
    elif kind == 2:
        message = 500 + n
        url = f"https://leanprover.zulipchat.com/#narrow/channel/113488-general/topic/t{n}/near/{message}"
        return url, f"zulip:leanprover.zulipchat.com/{message}"
    elif kind == 3:
        url = f"https://mathstodon.xyz/@lean/{1000 + rng.randrange(30)}"
    else:
        url = f"https://example.org/post/{rng.randrange(30)}"
    return url, "u:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def row(rng: random.Random, n: int, earlier: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """One stored row that the archive's row check accepts, its optional fields in a random order:
    verdicts of every kind (a score without a verdict included), hidden or not, every state of
    `same_as` (absent, null, an earlier row's id, an id no row has, its own id), counts, other
    sources and an earlier date. A post's text can link to earlier rows."""
    earlier = earlier or []
    url, item_id = _row_link(rng, n)
    source_id, source = rng.choice(SOURCES)
    social = source_id.startswith("mathstodon") or "zulipchat" in url
    text = html_text(rng) if _chance(rng, 30) else title(rng, 12)
    if social and earlier and _chance(rng, 60):  # a post that links to other items, maybe cut short
        text = " ".join(rng.choice(earlier)["url"] for _ in range(rng.randrange(1, 3))) + " " + text
        if _chance(rng, 20):
            text += "…"
    item: dict[str, Any] = {
        "id": item_id,
        "type": "social" if social else rng.choice(TYPES),
        "source": source,
        "source_id": source_id,
        "title": (title(rng) or "(untitled)")[:500],
        "url": url,
        "authors": [w for w in _pick_some(rng, WORDS, 6)],
        "published": _stamp(rng),
        "fetched": _stamp(rng, 98),
        "source_text": text[:600],
        "summary": None if _chance(rng, 40) else title(rng, 6)[:160],
        "score": None if _chance(rng, 30) else rng.randrange(1, 6),
        "relevant": rng.choice([None, True, True, False]),
    }
    extra: list[tuple[str, Any]] = []
    if _chance(rng, 15):
        extra.append(("hidden", True))
    if _chance(rng, 50):
        others = [e["id"] for e in earlier] or [MISSING_ID]
        extra.append(("same_as", rng.choice([None, rng.choice(others), rng.choice(others), MISSING_ID, item_id])))
    if _chance(rng, 25):
        counts = {}
        for key in rng.choice([["hn_points"], ["hf_upvotes"], ["hn_points", "hn_comments"], []]):
            counts[key] = rng.choice([0, 1, 7, 150, 199, 200, 201, 5000, 999999999999999999])
        extra.append(("engagement", counts))
    if _chance(rng, 20):
        others = [s for s, _ in SOURCES if s != source_id]
        start = rng.randrange(len(others))
        extra.append(("also_from", sorted(others[start:start + rng.randrange(1, 3)])))
    if _chance(rng, 15):
        extra.append(("earliest_published", _stamp(rng, 85)))
    rng.shuffle(extra)
    item.update(extra)
    return item


def rows(rng: random.Random, most: int = 25) -> list[dict[str, Any]]:
    """Up to `most` rows, with no id twice."""
    out: list[dict[str, Any]] = []
    for n in range(rng.randrange(most + 1)):
        r = row(rng, n, out)
        if all(o["id"] != r["id"] for o in out):
            out.append(r)
    return out


def platform_map(rng: random.Random) -> dict[str, str]:
    return {s: rng.choice(PLATFORMS) for s, _ in SOURCES if _chance(rng, 60)}


def group_map(rng: random.Random, items: list[dict[str, Any]]) -> dict[str, str] | None:
    """null, or a map of some ids to a lead: another item's id, the item's own, or one no item has."""
    if _chance(rng, 20) or not items:
        return None
    ids = [i["id"] for i in items]
    out: dict[str, str] = {}
    for _ in range(rng.randrange(len(ids) + 1)):
        out[rng.choice(ids)] = rng.choice(ids + [MISSING_ID])
    return out


def document(rng: random.Random) -> dict[str, Any]:
    """A published document as rank_document receives it: items with `group` now and then (the
    lead among them or not), the newest fetch time as `updated`."""
    items = rows(rng)
    ids = [i["id"] for i in items]
    for i in items:
        if ids and _chance(rng, 30):
            i["group"] = rng.choice(ids + [MISSING_ID])
    return {"version": 1, "updated": max((i["fetched"] for i in items), default=None), "items": items}


# ---------- one generator per function ----------

def _call(fn: str, *args: Any) -> dict[str, Any]:
    return {"fn": fn, "args": list(args)}


def _phrases_for(rng: random.Random, text: str) -> list[str]:
    """Phrases for title_starts_with: fixed ones, and beginnings of the text with ASCII case
    flipped and digits replaced by #."""
    out = _pick_some(rng, TITLE_STARTS, 3)
    if text and _chance(rng, 60):
        start = text[:rng.randrange(1, len(text) + 1)]
        start = "".join(c.swapcase() if c.isascii() and _chance(rng, 30) else c for c in start)
        out.append("".join("#" if c in "0123456789" else c for c in start) if _chance(rng, 30) else start)
    return out


def _title_starts_call(rng: random.Random) -> dict[str, Any]:
    text = rng.choice(TITLE_STARTS + [""]) + rng.choice(["", " ", ":", "1", "12", "x", "_"]) + title(rng, 4)
    return _call("title_starts_with", text, _phrases_for(rng, text))


def _matches_item(rng: random.Random) -> dict[str, Any]:
    item = row(rng, 0)
    item["title"] = (title(rng) + " " + rng.choice(PHRASES).replace(" ", rng.choice([" ", "-", "", "  "]))
                     + rng.choice(["", "s", "es", "isation", "ing"]))[:500]
    return item


def _accept_matches_call(rng: random.Random) -> dict[str, Any]:
    items = [i for i in rows(rng, 12)]
    if not items:
        return _call("accept_matches", [], [], {})
    check = [i for i in items if _chance(rng, 50)] or items[:1]
    sent = {i["id"]: i for i in items if i in check or _chance(rng, 70)}
    ids = [i["id"] for i in items]
    answers = []
    for _ in range(rng.randrange(len(check) + 3)):
        asked = rng.choice([c["id"] for c in check] + ids + ["u:ffffffffffffffff"])
        same = rng.choice(["", " ", rng.choice(ids), " " + rng.choice(ids) + " ", asked, "u:ffffffffffffffff",
                           "\u00a0" + rng.choice(ids)])
        answers.append([asked, same])
    return _call("accept_matches", answers, check, sent)


def _point_units_call(rng: random.Random) -> dict[str, Any]:
    members = rows(rng, 6) or [row(rng, 0)]
    lead = rng.choice(members) if _chance(rng, 90) else row(rng, 99)
    return _call("point_units", lead, members, platform_map(rng))


def _coverage_call(rng: random.Random) -> dict[str, Any]:
    target, incoming = row(rng, 0), row(rng, 1)
    if _chance(rng, 60):
        incoming["id"], incoming["url"] = target["id"], target["url"]
    if _chance(rng, 30):
        incoming["source_id"] = target["source_id"]
    return _call("with_coverage", target, incoming)


def _news_call(rng: random.Random) -> dict[str, Any]:
    items = rows(rng)
    return _call("news_document", items, group_map(rng, items))


def _search_call(rng: random.Random) -> dict[str, Any]:
    items = rows(rng)
    synonyms = [_pick_some(rng, PHRASES, 4) for _ in range(rng.randrange(4))]
    return _call("search_document", items, synonyms, group_map(rng, items))


GENERATORS: dict[str, Callable[[random.Random], dict[str, Any]]] = {
    "normalize_url": lambda rng: _call("normalize_url", link(rng)),
    "make_id": lambda rng: _call("make_id", link(rng)),
    "link_id": lambda rng: _call("link_id", link(rng)),
    "normalize_title": lambda rng: _call("normalize_title", title(rng)),
    "title_key": lambda rng: _call("title_key", title(rng)),
    "strip_html": lambda rng: _call("strip_html", None if _chance(rng, 5) else html_text(rng)),
    "clean_line": lambda rng: _call("clean_line", None if _chance(rng, 5) else html_text(rng)),
    "truncate": lambda rng: _call("truncate", title(rng, 30), rng.choice([1, 2, 5, 10, 16, 40, 140, 160, 600])),
    "item_matches": lambda rng: _call("item_matches", _pick_some(rng, PHRASES, 5), _matches_item(rng)),
    "title_starts_with": _title_starts_call,
    "parse_iso": lambda rng: _call("parse_iso", date_text(rng)),
    "sort_newest_first": lambda rng: _call("sort_newest_first", rows(rng)),
    "with_coverage": _coverage_call,
    "group_ids": lambda rng: _call("group_ids", [i for i in rows(rng) if not is_hidden(i)]),
    "point_units": _point_units_call,
    "rank_document": lambda rng: _call("rank_document", document(rng), platform_map(rng)),
    "news_document": _news_call,
    "hidden_document": lambda rng: _call("hidden_document", rows(rng)),
    "search_document": _search_call,
    "accept_matches": _accept_matches_call,
}


def generated(seed: int, size: int, only: frozenset[str] | None = None) -> Iterator[dict[str, Any]]:
    """`size` calls of each function (of those in `only`, if given), function by function in the
    order of GENERATORS. Each function has its own random source, so leaving one out changes no
    other's calls."""
    for name, make in GENERATORS.items():
        if only is not None and name not in only:
            continue
        rng = _rng(seed, name)
        for _ in range(size):
            yield make(rng)


# ---------- calls on the stored items ----------

def stored(data_dir: Path, config_path: Path = CONFIG_PATH, synonyms_path: Path | None = None) -> Iterator[dict[str, Any]]:
    """The calls on every stored item of `data_dir`'s archive, with this config and these synonyms
    (the module's docstring says which the hourly run makes and which are probes). The inputs are
    read first, with build mode's checks (`news.build.read_inputs`, which raises Refused); the
    calls come after, one at a time."""
    cfg, synonyms, _, archive = read_inputs(data_dir, config_path, synonyms_path)
    loaded = [i for items in archive.months.values() for i in items.values()]  # month files, in file order
    return _stored_calls(cfg, synonyms, archive.all_items(), loaded)


def _stored_calls(cfg: Any, synonyms: list[list[str]], items: list[dict[str, Any]],
                  loaded: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    lookup = platform_of(cfg)
    platforms = {s.id: lookup(s.id) for s in cfg.sources}
    sources = {s.id: s for s in cfg.sources}

    def call(fn: str, note: str, *args: Any) -> dict[str, Any]:
        return {"fn": fn, "args": list(args), "note": note}

    for i in items:
        about = i["id"]
        for fn in ("normalize_url", "make_id", "link_id"):
            yield call(fn, f"{about} url", i["url"])
        for key in ("published", "fetched", "earliest_published"):
            if key in i:
                yield call("parse_iso", f"{about} {key}", i[key])
        # Synthetic probes over the stored item. The title starts of its own source (none for a
        # source no longer in the config, or one without the setting; a social feed's text too): the
        # run checks the title and text as delivered, before make_item cleans them, so on the
        # stored ones the answer can differ (two spaces in "Merge  pull request" become one).
        source = sources.get(i["source_id"])
        starts = source.param("exclude_title_starts", []) if source is not None else []
        if starts:
            yield call("title_starts_with", f"{about} title, source {source.id} (probe)", i["title"], starts)
            if source.type == "social":
                yield call("title_starts_with", f"{about} text, source {source.id} (probe)", i["source_text"], starts)
        for fn in ("normalize_title", "title_key", "clean_line"):
            yield call(fn, f"{about} title (probe)", i["title"])
        yield call("strip_html", f"{about} text (probe)", i["source_text"])
        yield call("truncate", f"{about} text (probe)", i["source_text"], 160)
        yield call("item_matches", f"{about} keywords (probe)", cfg.keywords, i)
        yield call("point_units", f"{about} alone (probe)", i, [i], platforms)
        yield call("with_coverage", f"{about} itself (probe)", i, i)
    visible = [i for i in items if not is_hidden(i)]
    groups = group_ids(visible)
    yield call("sort_newest_first", "archive, as loaded", loaded)
    yield call("group_ids", "archive", visible)
    yield call("news_document", "archive", items, groups)
    yield call("hidden_document", "archive", items)
    yield call("rank_document", "archive", news_document(items, groups), platforms)
    yield call("rank_document", "archive", hidden_document(items), platforms)
    yield call("search_document", "archive", items, synonyms, groups)
    checked = [i for i in visible if "same_as" in i]
    yield call("accept_matches", "archive (probe)", [[i["id"], i["same_as"] or ""] for i in checked], checked,
               {i["id"]: i for i in visible})


def only_names(text: str) -> frozenset[str]:
    """The function names `--only` gives, comma-separated: each one of the driver's, none empty."""
    names = text.split(",")
    unknown = [n for n in names if n not in GENERATORS]
    if unknown:
        raise ValueError(f"not a driver function: {', '.join(repr(n) for n in unknown)}")
    return frozenset(names)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m news.eval_inputs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=None, help="generate calls from this seed")
    ap.add_argument("--size", type=int, default=None, help="with --seed: generated calls of each function (default 100)")
    ap.add_argument("--data-dir", default=None,
                    help="calls on every stored item of this data folder's archive: the whole corpus, to standard output")
    ap.add_argument("--config", default=None, help="with --data-dir; default: config/sources.yaml")
    ap.add_argument("--synonyms", default=None,
                    help="with --data-dir; default: config/search_synonyms.yaml (missing: no synonyms); a file named "
                         "here must exist")
    ap.add_argument("--only", default=None, metavar="NAME,...",
                    help="only the calls of these driver functions (comma-separated), as the full output has them")
    args = ap.parse_args(argv)
    if (args.seed is None) == (args.data_dir is None):
        ap.error("give --seed or --data-dir, not both")
    only = None
    if args.only is not None:
        try:
            only = only_names(args.only)
        except ValueError as e:
            ap.error(f"--only: {e}")
    if args.seed is not None:
        if args.config is not None or args.synonyms is not None:
            ap.error("--config and --synonyms go with --data-dir")
        if args.size is not None and args.size < 0:
            ap.error("--size must be 0 or more")
        calls = generated(args.seed, 100 if args.size is None else args.size, only)
    else:
        if args.size is not None:
            ap.error("--size goes with --seed; --data-dir writes a call for every stored item")
        try:
            calls = stored(Path(args.data_dir), CONFIG_PATH if args.config is None else Path(args.config),
                           None if args.synonyms is None else Path(args.synonyms))
        except Refused as e:
            print(f"[eval_inputs] refused: {writable(str(e))}", file=sys.stderr)
            return 2
        if only is not None:
            calls = (c for c in calls if c["fn"] in only)
    out = sys.stdout.buffer
    for call in calls:
        out.write(dumps(call).encode("ascii") + b"\n")
    out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

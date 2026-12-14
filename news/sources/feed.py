"""Generic RSS and Atom reader, used for blogs, newsletters, Bluesky and Mastodon."""

from __future__ import annotations

import calendar
import io
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator
from urllib.parse import urlparse

import feedparser
from feedparser.datetimes import iso8601 as _feedparser_iso8601

from news.config import Source
from news.net import FetchError
from news.sources import FetchContext, SourceResult, entry_warnings, skip_entry
from news.util import from_struct_time, make_item, strip_html, truncate

SOCIAL_TEXT_LIMIT = 300
SOCIAL_TITLE_LIMIT = 140

_DIGITS = "0123456789"
_WORD = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ" + _DIGITS + "_")


def _fold(ch: str) -> str:
    """An ASCII capital in lower case; any other character as it is. str.lower() would also fold
    other scripts (and the Kelvin sign to k), which a second backend would need tables for."""
    return chr(ord(ch) + 32) if "A" <= ch <= "Z" else ch


def _starts_with(text: str, phrase: str) -> bool:
    """Whether `text` starts with `phrase` (see title_starts_with). One pass, no backtracking:
    a # takes every ASCII digit there is, and the config refuses a # followed by a digit or
    another #, which therefore could never match."""
    i = 0
    for ch in phrase:
        if ch == "#":
            start = i
            while i < len(text) and text[i] in _DIGITS:
                i += 1
            if i == start:
                return False
        elif i < len(text) and _fold(text[i]) == _fold(ch):
            i += 1
        else:
            return False
    # A phrase ending in a word character, or in #, which matched digits, must not be followed by
    # a word character ("Bump" skips "Bump lean" and "Bump: lean", not "Bumped"); any other
    # phrase is a plain prefix ("a-" skips "a--b").
    ends_in_word = phrase[-1] == "#" or phrase[-1] in _WORD
    return not (ends_in_word and i < len(text) and text[i] in _WORD)


def title_starts_with(text: str, phrases: list[str]) -> bool:
    """Whether `text` starts with one of `phrases`, the rule of `exclude_title_starts` (Jin's
    ruling of 10 Dec 2026, in place of a regular expression): matched from the first character
    of the text as given; ASCII letters match either case, every other character only itself;
    # stands for one or more ASCII digits; if the phrase's last character is a word character (an
    ASCII letter, digit or underscore) or #, the next character of the text, if any, must not be a
    word character, and any other phrase is a plain prefix. Each phrase reads the text once from
    its start, never going back, so no title or post can make it slow."""
    return any(_starts_with(text, phrase) for phrase in phrases)


def fetch(source: Source, ctx: FetchContext) -> SourceResult:
    resp = ctx.http.get(source.url, conditional=ctx.conditional)
    if resp.not_modified:
        return SourceResult(items=[], http_status=304, not_modified=True)
    problems: list[str] = []
    items = parse(source, resp.content, ctx.now, problems)
    return SourceResult(items=items, http_status=resp.status, warnings=entry_warnings(problems))


class _FrozenTime:
    """The `time` module, except that `gmtime()` without an argument gives the moment `at`."""

    def __init__(self, at: float):
        self.at = at

    def gmtime(self, secs: float | None = None) -> time.struct_time:
        return time.gmtime(self.at if secs is None else secs)

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


# Every feedparser call of ours holds this lock, so no two parses overlap while one of them has
# feedparser's clock fixed: the fix is a module global of feedparser's, which a second parse
# would otherwise save and put back in the wrong order (D55).
_PARSE_LOCK = threading.RLock()


@contextmanager
def dates_at(now: datetime) -> Iterator[None]:
    """While inside, feedparser fills the parts a date leaves out from `now` (the run's start)
    instead of the clock: the year of a date without one (`--11-05`), the century of a two-digit
    year, and the month and day where those are missing too. Its ISO 8601 reader reads them from
    `time.gmtime()`, so the same reply could give another date on another day, and a replay
    another result (D55). Holds `_PARSE_LOCK` throughout."""
    with _PARSE_LOCK:
        real = _feedparser_iso8601.time
        _feedparser_iso8601.time = _FrozenTime(calendar.timegm(now.utctimetuple()))
        try:
            yield
        finally:
            _feedparser_iso8601.time = real


def parse_feed(content: bytes, now: datetime | None = None) -> Any:
    """Parse bytes with feedparser; raise FetchError if nothing usable came back. The body goes
    in as a byte stream: given bytes or text, feedparser first tries them as the name of a file
    to open (or an address to fetch), so a reply that happens to name one would be read from it.
    The error is in our own words; feedparser's exception is left out. The parts a date leaves
    out are taken from `now` (`dates_at`); every source passes the run's start, and only a direct
    call without it reads the clock."""
    with _PARSE_LOCK:
        if now is None:
            d = feedparser.parse(io.BytesIO(content))
        else:
            with dates_at(now):
                d = feedparser.parse(io.BytesIO(content))
    if d.bozo and not d.entries:
        raise FetchError("not a valid feed")
    if not d.entries and not d.get("feed", {}).get("title"):
        raise FetchError("feed has no entries and no title")
    return d


def entry_link(entry: Any) -> str | None:
    link = entry.get("link")
    if link and link.startswith("http"):
        return link
    for alt in entry.get("links") or []:
        href = alt.get("href", "")
        if href.startswith("http") and alt.get("rel", "alternate") == "alternate":
            return href
    guid = entry.get("id", "")
    if guid.startswith("http"):  # Hugging Face blog items carry the URL only in guid
        return guid
    return None


def entry_published(entry: Any) -> datetime | None:
    return from_struct_time(entry.get("published_parsed") or entry.get("updated_parsed"))


def entry_authors(entry: Any) -> list[str]:
    names = [a.get("name", "") for a in entry.get("authors") or [] if a.get("name")]
    if not names and entry.get("author"):
        names = [entry["author"]]
    return names


def entry_text(entry: Any) -> str:
    if entry.get("summary"):
        return strip_html(entry["summary"])
    for c in entry.get("content") or []:
        if c.get("value"):
            return strip_html(c["value"])
    return ""


def mastodon_author(link: str) -> str | None:
    """https://mathstodon.xyz/@user/123 gives @user@mathstodon.xyz. Some servers put a
    prefix before the account (/g/group/@user/posts/...), so search the whole path."""
    p = urlparse(link)
    m = re.search(r"/@([^/@]+)/", p.path)
    if m:
        return f"@{m.group(1)}@{p.netloc}"
    return None


def parse(source: Source, content: bytes, now: datetime, problems: list[str] | None = None) -> list[dict[str, Any]]:
    """The feed's items. An entry whose link Python's URL parser refuses is skipped, with a line
    in `problems` when that is given; the rest of the feed still counts."""
    d = parse_feed(content, now)
    wanted_categories = {c.lower() for c in source.param("categories", []) or []}
    excluded_starts = source.param("exclude_title_starts", [])
    items = []
    for entry in d.entries:
        link = entry_link(entry)
        if not link:
            continue
        if excluded_starts and title_starts_with(entry.get("title") or "", excluded_starts):
            continue  # for example a merge commit, which repeats the commit before it
        if wanted_categories:
            terms = {t.get("term", "").lower() for t in entry.get("tags") or []}
            if not terms & wanted_categories:
                continue
        text = entry_text(entry)
        if excluded_starts and source.type == "social" and title_starts_with(text, excluded_starts):
            continue  # a post has no title, so its text is checked instead
        authors = entry_authors(entry)
        if source.type == "social":
            # Posts have no title: show the opening words, keep at most 300 characters,
            # credit the author and link back to the post.
            try:
                author = source.param("author") or (authors[0] if authors else None) or mastodon_author(link)
            except ValueError:
                skip_entry(problems, link)
                continue
            title = truncate(text.split("\n")[0], SOCIAL_TITLE_LIMIT) if text else (entry.get("title") or "Post")
            items.append(
                make_item(
                    source_id=source.id,
                    source_name=source.name,
                    type_="social",
                    title=title,
                    url=link,
                    published=entry_published(entry),
                    fetched=now,
                    authors=[author] if author else [],
                    text=text,
                    text_limit=SOCIAL_TEXT_LIMIT,
                )
            )
            continue
        items.append(
            make_item(
                source_id=source.id,
                source_name=source.name,
                type_=source.type,
                title=entry.get("title") or truncate(text, SOCIAL_TITLE_LIMIT),
                url=link,
                published=entry_published(entry),
                fetched=now,
                authors=authors,
                text=text,
            )
        )
    return items

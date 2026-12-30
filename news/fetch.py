"""Fetch every enabled source that is due. A failing source never stops the others.

    python -m news.fetch --dry-run              # every enabled source, print status and items
    python -m news.fetch --dry-run --source xena
"""

from __future__ import annotations

import argparse
import json
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from news.config import Config, Source, load_config
from news.dedup import make_id, normalize_url
from news.keys import usable_keys
from news.keywords import compile_keywords
from news.net import FetchError, HttpClient
from news.sources import FetchContext, SourceResult, fetcher_for
from news.store import Validator, row_problem
from news.util import LINK_LIMIT, MIN_ATTEMPT_SECONDS, Deadline, clip, exclusive_run, iso, parse_iso, quoted, \
    unwritable_text, utcnow, writable

US_EASTERN = ZoneInfo("America/New_York")
# A little under the nominal interval, because scheduled runs start a few minutes late.
INTERVALS = {"1h": timedelta(minutes=50), "6h": timedelta(hours=5, minutes=50)}
# arXiv posts new papers around midnight US Eastern; an hour of margin avoids racing it.
DAILY_HOUR_EASTERN = 1
DEFAULT_MAX_AGE_DAYS = 30
PATH_LIMIT = 100  # characters of a field's path in a problem line
# The fetch stage ends this many seconds after the run starts (D54): no request, retry or wait
# passes that point, and a source not started by then is fetched on the next run.
FETCH_SECONDS = 150


@dataclass
class SourceReport:
    id: str
    name: str
    type: str
    status: str = "skipped"  # ok, not_modified, skipped, error
    http_status: int | None = None
    fetched: int = 0
    new: int = 0
    kept: int = 0
    error: str | None = None
    warning: str | None = None
    last_fetch: str | None = None
    last_post: str | None = None  # publication time of the newest post the source has shown
    stale: bool = False  # last_post is older than the source's stale_after_days
    items: list[dict[str, Any]] = field(default_factory=list, repr=False)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "enabled": True,
            "status": self.status,
            "http_status": self.http_status,
            "fetched": self.fetched,
            "new": self.new,
            "kept": self.kept,
            "error": self.error,
            "warning": self.warning,
            "last_fetch": self.last_fetch,
            "last_post": self.last_post,
            "stale": self.stale,
        }


def note_last_post(src: Source, st: dict[str, Any], rep: SourceReport, items: list[dict[str, Any]],
                   now: datetime) -> None:
    """Keep the newest publication time the source has shown in its state (it survives runs
    that answer "not modified"), and mark the report stale when that is older than the
    source's `stale_after_days`, or when no dated post has been seen in that long since the
    source was first watched (a feed that comes back empty).

    Only posts with a readable link and a date of their own count: make_item gives an
    undated or future-dated post its fetch time, which would make a dead feed look alive."""
    dates = []
    for i in items:
        published = i.get("published")
        if not published or published == i.get("fetched") or published > iso(now):
            continue
        url = i.get("url")
        if not isinstance(url, str) or unwritable_text(url):
            continue
        try:
            normalize_url(url)
        except ValueError:
            continue
        dates.append(published)
    newest = max(dates, default=None)
    if newest and newest > st.get("last_post", ""):
        st["last_post"] = newest
    rep.last_post = st.get("last_post")
    days = src.param("stale_after_days")
    if not days:
        return
    st.setdefault("watched_since", iso(now))
    cut = iso(now - timedelta(days=int(days)))
    if rep.last_post:
        if rep.last_post >= cut:
            return
        note = f"no new post since {rep.last_post[:10]} (more than {int(days)} days)"
    elif st["watched_since"] < cut:
        note = f"no dated post seen since {st['watched_since'][:10]} (more than {int(days)} days)"
    else:
        return
    rep.stale = True
    rep.warning = f"{clip(rep.warning, 300 - len(note) - 2)}; {note}" if rep.warning else note


def is_due(source: Source, last_fetch: str | None, now: datetime) -> bool:
    last = parse_iso(last_fetch)
    if last is None:
        return True
    if source.every == "daily":
        # Due once per day, on the first run at or after 01:00 US Eastern.
        now_et = now.astimezone(US_EASTERN)
        boundary = now_et.replace(hour=DAILY_HOUR_EASTERN, minute=0, second=0, microsecond=0)
        if now_et < boundary:
            boundary -= timedelta(days=1)
        return last.astimezone(US_EASTERN) < boundary
    return now - last >= INTERVALS[source.every]


def within_age(source: Source, items: list[dict[str, Any]], now: datetime, max_age_days: int) -> list[dict[str, Any]]:
    """Drop items published longer ago than `max_age_days` (some feeds return their
    whole history: the Archive of Formal Proofs feed has every entry ever).

    There is deliberately no count cap here: a cap applied before dedup would hide
    the same overflow items on every later run, so they would never be seen.
    """
    cut = iso(now - timedelta(days=int(source.param("max_age_days", max_age_days))))
    return sorted((i for i in items if i["published"] >= cut), key=lambda i: i["published"], reverse=True)


def json_text(value: Any) -> str:
    """A value as compact JSON (ASCII escapes, an object's keys in sorted order), or `?` for one JSON
    cannot write (NaN and infinities included): for a problem line that shows a link that is not
    text. The same value always reads the same, whatever order the reply gave its keys."""
    try:
        return json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return "?"


def prepare_items(items: list[dict[str, Any]], validator: Validator) -> tuple[list[dict[str, Any]], list[str]]:
    """Check that every text of the item as delivered can be written as UTF-8, normalise its
    link, set the id, and check the item against the schema. A malformed item is dropped on its
    own; the rest of the source still counts."""
    good, problems = [], []
    for item in items:
        url = item.get("url")
        if not isinstance(url, str):
            problems.append(f"bad link {quoted(json_text(url), LINK_LIMIT)}: not text")
            continue
        # A lone surrogate (a JSON reply's "\ud800") would stop the run when its file is written.
        # The item is checked as delivered: normalising could drop the part that holds one.
        where = unwritable_text(item)
        if where:
            problems.append(f"{quoted(url, LINK_LIMIT)}: {clip(where, PATH_LIMIT)} cannot be written as UTF-8")
            continue
        try:
            item["url"] = normalize_url(url)
            item["id"] = make_id(item["url"])
        except ValueError:  # Python's message (it can quote the host) is not ours to show
            problems.append(f"bad link {quoted(url, LINK_LIMIT)}: not readable")
            continue
        err = row_problem(item, validator)  # the schema, as the archive's own check reads a row
        if err:
            problems.append(f"{quoted(item['url'], LINK_LIMIT)}: {err}")
            continue
        good.append(item)
    return good, problems


def fetch_sources(
    cfg: Config,
    http: HttpClient,
    state: dict[str, Any],
    now: datetime,
    *,
    ignore_schedule: bool = False,
    conditional: bool = True,
    only: set[str] | None = None,
    fetcher: Callable[[str], Callable[[Source, FetchContext], SourceResult]] = fetcher_for,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    budget_seconds: float | None = FETCH_SECONDS,
    log: Callable[[str], None] = print,
    deadline: Deadline | None = None,
) -> list[SourceReport]:
    """Fetch due sources. `state["sources"][id]["last_fetch"]` is updated on success.

    The stage ends at `deadline` (the run passes its fetch end, counted from the run's start),
    or else `budget_seconds` after this call (no end only for None; 0 leaves no time). A source
    that cannot start a request by then is skipped, and every request and retry wait is cut to
    the time left (through `http.deadline`; HttpClient says what a request can still overrun),
    so a request still running fails its source.

    When `state["next_source"]` names an enabled source (and `only` is not set), the fetch loop
    starts there and wraps around through the earlier enabled sources, while reports are always
    returned in `config/sources.yaml` order so intake keeps the first copy in config order (D50).
    At the end, `state["next_source"]` records the first source, in this run's order, that had no
    fair share of the stage: skipped by the deadline, or failed with `out_of_time` after starting
    with less than half the time the first started source had. When there is none, but another
    source failed with `out_of_time`, it keeps the source this run's loop started at. It is omitted
    when neither applies or when that source is the first enabled one in the config."""
    keywords = compile_keywords(cfg.keywords)
    validator = Validator()
    source_state = state.setdefault("sources", {})
    if deadline is None and budget_seconds is not None:
        deadline = Deadline.after(budget_seconds)
    if hasattr(http, "deadline"):  # test doubles may not have one
        http.deadline = deadline
    enabled = [src for src in cfg.enabled_sources if not only or src.id in only]
    start = 0
    if not only:
        resume = state.get("next_source")
        if isinstance(resume, str):
            start = next((i for i, src in enumerate(enabled) if src.id == resume), 0)
    order = enabled[start:] + enabled[:start]
    reports: dict[str, SourceReport] = {}
    full: float | None = None  # the time left when the first source started
    resume_at: str | None = None  # the first source, in this run's order, that had no fair share of the stage
    ran_out = False  # whether a source that did have one was still cut short
    for src in order:
        st = source_state.setdefault(src.id, {})
        rep = SourceReport(id=src.id, name=src.name, type=src.type, last_fetch=st.get("last_fetch"))
        reports[src.id] = rep
        if not ignore_schedule and not is_due(src, st.get("last_fetch"), now):
            log(f"[skip] {src.id}: not due (every {src.every}, last {st.get('last_fetch')})")
            note_last_post(src, st, rep, [], now)
            continue
        left = None if deadline is None else deadline.left(check="fetch.source", attrs={"source": src.id})
        if left is not None and left < MIN_ATTEMPT_SECONDS:
            resume_at = resume_at or src.id
            rep.warning = "time budget used up; fetched on the next run"
            log(f"[skip] {src.id}: {rep.warning}")
            note_last_post(src, st, rep, [], now)
            continue
        if full is None:
            full = left
        # A source whose items Claude must judge before they are stored is always fetched in
        # full: after a "not modified" reply, posts left unjudged (no Claude, an API error, or
        # over the per-run limit) would never be offered to Claude again.
        ctx = FetchContext(http=http, now=now, keywords=keywords, state=st,
                           conditional=conditional and not src.param("needs_claude"), deadline=deadline)
        try:
            result = fetcher(src.kind)(src, ctx)
            # Every delivered row is checked before the age filter reads its date, and only checked
            # rows count toward the source's newest post.
            valid, problems = prepare_items(result.items, validator)
            items = within_age(src, valid, now, max_age_days)
            rep.items = items
            rep.fetched = len(items)
            rep.http_status = result.http_status
            rep.status = "not_modified" if result.not_modified else "ok"
            notes = list(result.warnings)
            if problems:
                notes.append(f"{len(problems)} malformed item(s) skipped, first: {problems[0]}")
            # A skipped row's problem line can quote its text (Python's URL parser copies the host
            # into its error), so a lone surrogate is escaped: written raw, it would stop the run.
            rep.warning = clip(writable("; ".join(notes)), 300) or None
            note_last_post(src, st, rep, valid, now)
            http.commit()
            st["last_fetch"] = iso(now)
            rep.last_fetch = st["last_fetch"]
            log(f"[{rep.status}] {src.id}: HTTP {rep.http_status}, {len(result.items)} items parsed, "
                f"{rep.fetched} kept for dedup" + (f" ({rep.warning})" if rep.warning else ""))
        except FetchError as e:
            http.discard()
            if e.kind == "out_of_time" and left is not None and full is not None:
                if left < full / 2:  # squeezed by the sources before it: its turn comes first next time
                    resume_at = resume_at or src.id
                else:  # slow by itself: never moved to the front
                    ran_out = True
            rep.status, rep.error, rep.http_status = "error", clip(writable(str(e)), 300), e.http_status
            log(f"[error] {src.id}: {rep.error}")
            note_last_post(src, st, rep, [], now)
        except Exception:  # a parser bug in one source must not stop the others
            http.discard()
            # The exception's text is Python's or a library's, so meta.json gets fixed words; the
            # traceback keeps the details in the job's log, through `log`, so that it is searched
            # for credentials as every line is (news/record.py, `shown_log`).
            rep.status, rep.error = "error", "unexpected error while reading the reply"
            log(f"[error] {src.id}: {rep.error}")
            log(traceback.format_exc().rstrip("\n").encode("utf-8", "backslashreplace").decode("utf-8"))
            note_last_post(src, st, rep, [], now)
    if not only:
        if resume_at is None and ran_out:
            resume_at = order[0].id  # this order served everyone else, so keep it
        if resume_at is not None and enabled and resume_at != enabled[0].id:
            state["next_source"] = resume_at
        else:
            state.pop("next_source", None)
    return [reports[src.id] for src in enabled]


@exclusive_run("fetch")
@usable_keys()
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="fetch and print only; never write (the only mode)")
    ap.add_argument("--source", action="append", help="limit to these source ids")
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    cfg = load_config(args.config) if args.config else load_config()
    now = utcnow()
    reports = fetch_sources(cfg, HttpClient(), {}, now, ignore_schedule=True, conditional=False,
                            only=set(args.source or []) or None, budget_seconds=None)
    print()
    empty = 0
    for rep in reports:
        first = rep.items[0]["title"][:90] if rep.items else "-"
        print(f"{rep.id:32} {rep.status:12} HTTP {str(rep.http_status):4} {rep.fetched:3} items  first: {first}")
        if rep.status == "error" or not rep.items:
            empty += 1
    print(f"\n{len(reports)} enabled sources, {len(reports) - empty} returned items, {empty} returned none or failed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

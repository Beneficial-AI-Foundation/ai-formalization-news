"""arXiv API search (Atom). One query, paged at most once, 3 seconds between calls."""

from __future__ import annotations

import time  # noqa: F401 (the pause goes through util.sleep; earlier tests patch arxiv.time.sleep)
from datetime import datetime, timedelta
from typing import Any

from news import util
from news.config import Source
from news.dedup import arxiv_id_from_url
from news.net import FetchError
from news.sources import FetchContext, SourceResult, entry_warnings, skip_entry
from news.sources.feed import entry_authors, entry_published, parse_feed
from news.util import make_item, strip_html

API_URL = "https://export.arxiv.org/api/query"
PAGE_SIZE = 100
PAUSE_SECONDS = 3.0
SECOND_PAGE_SKIPPED = "second page skipped (time budget); older papers may have been missed"


def fetch(source: Source, ctx: FetchContext) -> SourceResult:
    query = " ".join(str(source.param("query", "")).split())
    params = {
        "search_query": query,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": PAGE_SIZE,
        "start": 0,
    }
    timeout = source.param("timeout")
    resp = ctx.http.get(API_URL, params=params, conditional=False, timeout=timeout)
    problems: list[str] = []
    d = parse_feed(resp.content, ctx.now)
    items = parse_entries(source, d, ctx.now, problems)
    warnings = []
    # `published` is the submission time, not when a paper became visible, so it
    # cannot serve as a watermark. Fetch the one permitted extra page whenever the
    # first page is full and still inside the age window; dedup drops repeats. A page is
    # full by its entries, not by the papers kept from it, so a skipped entry does not
    # stop the second page.
    window = ctx.now - timedelta(days=int(source.param("max_age_days", 30)))

    def full_and_recent(page: Any) -> bool:
        """By the page's entries, skipped ones included: every entry counts toward a full page,
        and every entry's date (the fetch time when it has none, as for a kept paper) toward a
        recent one."""
        return (len(page.entries) == PAGE_SIZE
                and all((entry_published(e) or ctx.now) > window for e in page.entries))

    # The second page is skipped when the pause and a request no longer fit before the end of
    # the fetch stage, or when its request is cut there; the first page's papers still count,
    # with a warning. Any other failure of the second page fails the source, as before.
    if full_and_recent(d):
        resp2 = None
        if not ctx.out_of_time(PAUSE_SECONDS, check="arxiv.second_page", attrs={"source": source.id}):
            util.sleep(PAUSE_SECONDS)
            try:
                resp2 = ctx.http.get(API_URL, params={**params, "start": PAGE_SIZE}, conditional=False, timeout=timeout)
            except FetchError as e:
                if e.kind != "out_of_time":
                    raise
        if resp2 is None:
            warnings.append(SECOND_PAGE_SKIPPED)
        else:
            d2 = parse_feed(resp2.content, ctx.now)
            items += parse_entries(source, d2, ctx.now, problems)
            if full_and_recent(d2):
                warnings.append("both pages full and recent; older papers may have been missed")
    return SourceResult(items=items, http_status=resp.status, warnings=warnings + entry_warnings(problems))


def parse(source: Source, content: bytes, now: datetime, problems: list[str] | None = None) -> list[dict[str, Any]]:
    """The papers in one page of results. An entry whose link Python's URL parser refuses is
    skipped, with a line in `problems` when that is given."""
    return parse_entries(source, parse_feed(content, now), now, problems)


def parse_entries(source: Source, d: Any, now: datetime, problems: list[str] | None = None) -> list[dict[str, Any]]:
    """`parse` for a feed `parse_feed` has already read."""
    items = []
    for e in d.entries:
        candidate = e.get("id", "")
        try:
            aid = arxiv_id_from_url(candidate)
            if not aid:
                candidate = e.get("link", "")
                aid = arxiv_id_from_url(candidate)
        except ValueError:
            skip_entry(problems, candidate)  # the link that failed, not always the entry's id
            continue
        if not aid:
            continue
        primary = (e.get("arxiv_primary_category") or {}).get("term")
        items.append(
            make_item(
                source_id=source.id,
                source_name=f"arXiv {primary}" if primary else source.name,
                type_=source.type,
                title=e.get("title", ""),
                url=f"https://arxiv.org/abs/{aid}",
                published=entry_published(e),
                fetched=now,
                authors=entry_authors(e),
                text=strip_html(e.get("summary", "")),
            )
        )
    return items

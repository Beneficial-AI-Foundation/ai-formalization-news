"""One module per kind of source. Each has `fetch(source, ctx)` and `parse(...)`."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from news.config import Source
from news.keywords import Keyword
from news.net import HttpClient
from news.util import LINK_LIMIT, Deadline, quoted


@dataclass
class FetchContext:
    http: HttpClient
    now: datetime
    keywords: list[Keyword]
    state: dict[str, Any] = field(default_factory=dict)  # this source's saved state
    conditional: bool = True  # send If-None-Match and If-Modified-Since
    deadline: Deadline | None = None  # the end of the fetch stage; `http` keeps to it too

    def out_of_time(self, wait: float = 0.0, *, check: str, attrs: dict[str, Any] | None = None) -> bool:
        """Whether a request started after waiting `wait` seconds would have too little time
        before the end of the fetch stage (the client would refuse it). A source that can do
        without the request (more Hacker News keywords, arXiv's second page) skips it. `check`
        and `attrs` name the time decision (`util.checkpoint`)."""
        return self.deadline is not None and not self.deadline.allows(wait, check=check, attrs=attrs)


@dataclass
class SourceResult:
    items: list[dict[str, Any]]
    http_status: int | None = None
    not_modified: bool = False
    warnings: list[str] = field(default_factory=list)


def skip_entry(problems: list[str] | None, link: str) -> None:
    """Note an entry a parser skips because Python's URL parser refuses its link (an invalid
    IPv6 address, or a host that changes under NFKC normalisation, such as one with a full-width
    colon): the entry costs only itself, not the whole source. The line is in our own words (the
    parser's message is Python's), the link quoted in at most LINK_LIMIT characters."""
    if problems is not None:
        problems.append(f"bad link {quoted(link, LINK_LIMIT)}: not readable")


def entry_warnings(problems: list[str]) -> list[str]:
    """The warning for the entries a parser skipped, naming the first, or none."""
    if not problems:
        return []
    n = len(problems)
    return [f"{n} unreadable entr{'y' if n == 1 else 'ies'} skipped, first: {problems[0]}"]


def fetcher_for(kind: str) -> Callable[[Source, FetchContext], SourceResult]:
    from news.sources import arxiv, arxiv_rss, feed, github_releases, github_repos, hackernews, hf_papers, zulip

    return {
        "feed": feed.fetch,
        "arxiv": arxiv.fetch,
        "arxiv_rss": arxiv_rss.fetch,
        "github_releases": github_releases.fetch,
        "github_repos": github_repos.fetch,
        "hackernews": hackernews.fetch,
        "hf_papers": hf_papers.fetch,
        "zulip": zulip.fetch,
    }[kind]

"""Read CHANGELOG.md: check its headings, list its releases, and print one release's notes.

    python -m news.changelog 0.2.0      # print the notes of version 0.2.0 (v0.2.0 works too)

The notes are the version's section without its heading, with each pull request link such
as [#12] written as #12, which GitHub links by itself in a release. The command fails, and
prints nothing on stdout, if the changelog is malformed or the version is missing or empty.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date

from news.config import ROOT

CHANGELOG = ROOT / "CHANGELOG.md"

UNRELEASED = "## [Unreleased]"
# "## [0.1.0] - 2026-12-07": MAJOR.MINOR.PATCH without leading zeros, and a date
RELEASE = re.compile(r"## \[((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))\] - (\d{4}-\d{2}-\d{2})")
# "[#12]: https://..." at the start of a line; the definitions close the file
DEFINITION = re.compile(r"^\[([^\]]+)\]:[ \t]*(\S+)[ \t]*$")
# A pull request or issue link written as a reference, "[#12]", and not its definition
PR_LINK = re.compile(r"\[#(\d+)\](?!:)")


class ChangelogError(ValueError):
    """CHANGELOG.md breaks the format the release steps rely on."""


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    body: str


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def parse(text: str) -> list[Release]:
    """The releases, newest first. Every level-two heading outside a code block must be
    the single `## [Unreleased]`, first, or `## [X.Y.Z] - YYYY-MM-DD`, with versions and
    dates running from newest to oldest. Raises ChangelogError otherwise."""
    heads: list[tuple[int, str]] = []
    definitions_start = None
    lines = text.splitlines()
    fenced = False
    for i, line in enumerate(lines):
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            if definitions_start is not None:
                raise ChangelogError(f"line {i + 1}: a heading after the link definitions")
            heads.append((i, line.rstrip()))
        elif not fenced and definitions_start is None and DEFINITION.match(line):
            definitions_start = i
    if not heads or heads[0][1] != UNRELEASED:
        raise ChangelogError(f"the first section must be {UNRELEASED}")
    ends = [i for i, _ in heads[1:]] + [len(lines) if definitions_start is None else definitions_start]
    releases: list[Release] = []
    for (start, heading), end in list(zip(heads, ends))[1:]:
        m = RELEASE.fullmatch(heading)
        if not m:
            raise ChangelogError(f"line {start + 1}: {heading!r} is not '## [X.Y.Z] - YYYY-MM-DD'")
        version, day = m.groups()
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ChangelogError(f"line {start + 1}: {day} is not a date") from None
        if releases and _key(version) >= _key(releases[-1].version):
            raise ChangelogError(f"line {start + 1}: {version} is not older than {releases[-1].version}")
        if releases and day > releases[-1].date:
            raise ChangelogError(f"line {start + 1}: {version} is dated after {releases[-1].version}")
        releases.append(Release(version, day, "\n".join(lines[start + 1:end]).strip()))
    return releases


def definitions(text: str) -> dict[str, str]:
    """The reference link definitions, label to address."""
    return {m.group(1): m.group(2) for m in map(DEFINITION.match, text.splitlines()) if m}


def notes(text: str, version: str) -> str:
    """The section of `version` for its GitHub release. Raises ChangelogError if the
    changelog is malformed, or has no such version, or the section is empty."""
    version = version.removeprefix("v")
    for release in parse(text):
        if release.version == version:
            if not release.body:
                raise ChangelogError(f"version {version} has no notes")
            return PR_LINK.sub(r"#\1", release.body)
    raise ChangelogError(f"no version {version}")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        body = notes(CHANGELOG.read_text(encoding="utf-8"), args[0])
    except ChangelogError as e:
        print(f"CHANGELOG.md: {e}", file=sys.stderr)
        return 1
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

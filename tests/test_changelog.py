"""CHANGELOG.md, the footer and pyproject.toml must agree on the version (issue #23)."""

from __future__ import annotations

import re

import pytest

from news.changelog import CHANGELOG, PR_LINK, ChangelogError, definitions, main, notes, parse
from news.config import ROOT

REPO = "https://github.com/Beneficial-AI-Foundation/ai-formalization-news"
TEXT = CHANGELOG.read_text(encoding="utf-8")

HEAD = "# Changelog\n\n## [Unreleased]\n\n- Next thing ([#9]).\n\n"
TAIL = "\n[#1]: https://example.org/1\n[#9]: https://example.org/9\n"


def test_changelog_parses_with_a_dated_release():
    releases = parse(TEXT)  # raises on a malformed heading, an order or a date problem
    assert releases and all(r.body for r in releases)


def test_footer_and_pyproject_show_the_newest_release():
    latest = parse(TEXT)[0].version
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "([^"]+)"$', pyproject, re.M).group(1) == latest
    page = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert f'<a href="{REPO}/releases/latest">Version {latest}</a>' in page
    assert f'<a href="{REPO}">Source code on GitHub</a>' in page


def test_version_and_pull_request_links_are_all_defined_and_used():
    defs = definitions(TEXT)
    versions = [r.version for r in parse(TEXT)]
    assert defs["Unreleased"] == f"{REPO}/compare/v{versions[0]}...HEAD"
    for version in versions:
        assert defs[version] == f"{REPO}/releases/tag/v{version}"
    used = {f"#{n}" for n in PR_LINK.findall(TEXT)}
    defined = {label for label in defs if label.startswith("#")}
    assert used - defined == set(), "pull request links without a definition"
    assert defined - used == set(), "definitions that no line uses"
    assert set(defs) == defined | {"Unreleased", *versions}


def test_notes_hold_the_section_with_plain_pull_request_numbers():
    body = notes(TEXT, "0.1.0")
    assert body.startswith("The first tagged release")
    assert "(#2)" in body and "[#" not in body and "\n## " not in body and "]: http" not in body
    assert notes(TEXT, "v0.1.0") == body


def test_notes_stop_at_the_next_version_and_skip_code_blocks():
    text = HEAD + (
        "## [0.2.0] - 2027-01-02\n\n- New thing ([#9]):\n\n```\n## [9.9.9] - 2099-01-01\n```\n\n"
        "## [0.1.0] - 2026-12-07\n\n- Old thing ([#1]).\n"
    ) + TAIL
    assert [r.version for r in parse(text)] == ["0.2.0", "0.1.0"]
    assert notes(text, "0.2.0") == "- New thing (#9):\n\n```\n## [9.9.9] - 2099-01-01\n```"
    assert notes(text, "0.1.0") == "- Old thing (#1)."


@pytest.mark.parametrize(
    "sections, problem",
    [
        ("## [0.1.0] - 2026-12-07\n\n- A.\n## [0.1.0] - 2026-12-07\n\n- B.\n", "not older"),
        ("## [0.1.0] - 2026-12-07\n\n- A.\n## [0.2.0] - 2026-12-01\n\n- B.\n", "not older"),
        ("## [0.2.0] - 2026-12-01\n\n- A.\n## [0.1.0] - 2026-12-07\n\n- B.\n", "dated after"),
        ("## [0.1.0] - 2026-99-99\n\n- A.\n", "not a date"),
        ("## [0.2.0] - 2027-1-02\n\n- A.\n", "is not"),
        ("## [01.2.0] - 2026-12-07\n\n- A.\n", "is not"),
        ("## [0.1] - 2026-12-07\n\n- A.\n", "is not"),
        ("## [Unreleased]\n\n## [0.1.0] - 2026-12-07\n\n- A.\n", "is not"),
        ("## Notes\n\n- A.\n", "is not"),
    ],
)
def test_malformed_changelogs_are_refused(sections, problem):
    with pytest.raises(ChangelogError, match=problem):
        parse(HEAD + sections + TAIL)


def test_unreleased_must_come_first_spelled_exactly():
    with pytest.raises(ChangelogError, match="first section"):
        parse(HEAD.replace("[Unreleased]", "[unreleased]") + "## [0.1.0] - 2026-12-07\n\n- A.\n")
    with pytest.raises(ChangelogError, match="first section"):
        parse("# Changelog\n\n## [0.1.0] - 2026-12-07\n\n- A.\n## [Unreleased]\n")


def test_notes_refuse_a_missing_or_empty_version():
    text = HEAD + "## [0.2.0] - 2027-01-02\n\n## [0.1.0] - 2026-12-07\n\n- Old thing ([#1]).\n" + TAIL
    with pytest.raises(ChangelogError, match="no notes"):
        notes(text, "0.2.0")
    with pytest.raises(ChangelogError, match="no version 0.3.0"):
        notes(text, "0.3.0")


def test_command_prints_notes_only_on_success(capsys):
    assert main(["v0.1.0"]) == 0
    assert capsys.readouterr().out.startswith("The first tagged release")
    assert main(["9.9.9"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "no version 9.9.9" in err
    assert main([]) == 2

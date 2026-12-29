#!/usr/bin/env bash
# Read each JSON file of a data folder with the Lean backend and write it back with its data-file
# writer: the bytes must be the same (docs/IMPLEMENTATION_NOTES.md, D61). Run it from the
# repository's top folder, with the Lean tests built (cd lean && lake build):
#
#   lean/scripts/roundtrip.sh DATA_DIR      a checkout of the data branch, or a copy of it
#
# archive/*.json, search.json and seen.json are read as the archive's numbers are (whole, at most 18
# digits); news.json, hidden.json and meta.json with their floats too, and whole numbers as long as
# Python reads (4,300 digits). When every file has come back the same, each row of archive/*.json,
# news.json and hidden.json goes through its item type and back (D68), and must come back the same too.
#
# It fails on a file that comes back different or cannot be read; when one of those five names is
# missing, archive/ holds no file, or no file holds an item; on any other .json file, which has no policy; and on a symbolic
# link or a special file of any name, which it does not open. The .git at the top is left out. It
# does not know which months archive/ should hold, so a missing one goes unnoticed.
#
# The files hold the archive's text, so a failure gives a file's name, quoted, and a byte offset
# or a row's number, never what is there. DATA_DIR must not change while it runs; it may itself be a link.
#
# Environment: NEWS_TEST (default: lean/.lake/build/bin/news_test), and GITHUB_STEP_SUMMARY, which
# gets the counts when set.
set -euo pipefail
export LC_ALL=C

news_test=${NEWS_TEST:-lean/.lake/build/bin/news_test}
fail() { echo "roundtrip: $1" >&2; exit 1; }

[ "$#" -eq 1 ] || { echo "usage: $0 DATA_DIR" >&2; exit 2; }
[ -d "$1" ] || fail "$1 is not a folder"
[ -f "$news_test" ] && [ -x "$news_test" ] || fail "$news_test is not built (cd lean && lake build)"

status=0
result=$("$news_test" roundtrip "$1") || status=$?
[ "$status" -eq 0 ] || fail "the round trip failed (status $status)"
# A build older than the round trip runs its tests instead, and one older than the item types leaves the
# rows out; both exit 0 too.
[[ "$result" =~ ^"round trip: "[1-9][0-9]*" files, "[1-9][0-9]*" bytes, each written back as it was read; "([0-9]+)" rows, each the same through its item type"$ ]] \
  || fail "$news_test did not do the round trip (an old build?)"
[ "${BASH_REMATCH[1]}" -gt 0 ] || fail "no item was found in archive/, news.json and hidden.json: is this the data branch?"
echo "$result"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "- $result" >> "$GITHUB_STEP_SUMMARY"
fi

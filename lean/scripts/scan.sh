#!/usr/bin/env bash
# The scan gate of the Lean backend (docs/IMPLEMENTATION_NOTES.md, D59). Run it from the
# repository's top folder:
#
#   lean/scripts/scan.sh [FILE.lean ...]   (default: every .lean file under lean/, outside lean/.lake)
#
# It fails (exit 1, each finding on standard error) on:
# - `sorry`, `sorryAx`, `admit`, `axiom`, `native_decide`, `ofReduceBool` or `ofReduceNat` anywhere
#   in a file, comments included;
# - each `set_option` on a line, except an option ALLOWED_OPTIONS lists for that file (each entry
#   needs its reason in the pull request that adds it);
# - in the modules the proofs of #22 will be about (STRICT; Jin's ruling Q4-A of 21 Dec 2026),
#   `partial`, `unsafe`, `implemented_by`, `extern` or `opaque`: those must be total definitions;
# - a STRICT module that is missing, a file it cannot list or read: the scan itself failed.
# Files are matched to STRICT and ALLOWED_OPTIONS by identity, however their paths are written.
set -euo pipefail
export LC_ALL=C

# "path:option" pairs that may use set_option. Empty.
ALLOWED_OPTIONS=()

# The modules that must be total. The title modules, the hash and the Unicode tables with their
# lookups are here (phase 1c); the URL, id and keyword modules join as they arrive (phases 1e and 1f).
# News/Text/TitleStarts.lean and News/Text/Truncate.lean, which #22 does not name, are total by choice.
STRICT=(
  lean/News/Text/TitleStarts.lean
  lean/News/Hash/Words.lean
  lean/News/Hash/Sha1.lean
  lean/News/Hash/Sha256.lean
  lean/News/Unicode.lean
  lean/News/Unicode/Cased.lean
  lean/News/Unicode/CaseIgnorable.lean
  lean/News/Unicode/Decimal.lean
  lean/News/Unicode/Lower.lean
  lean/News/Unicode/NfkdAscii.lean
  lean/News/Unicode/Space.lean
  lean/News/Text/Title.lean
  lean/News/Text/Truncate.lean
)

BANNED='sorry|sorryAx|admit|axiom|native_decide|ofReduceBool|ofReduceNat'
PARTIAL='partial|unsafe|implemented_by|extern|opaque'

findings=0
report() { echo "scan: $1" >&2; findings=$((findings + 1)); }
broken() { echo "scan: $1; the scan did not finish" >&2; exit 2; }

# grep, with "no match" (status 1) told apart from a failure (status 2 and up).
search() {  # pattern file -> the matching lines, numbered; exit 0 either way, or stop the scan
  local status=0
  grep -anwE "$1" "$2" || status=$?
  [ "$status" -le 1 ] || broken "grep could not read $2 (status $status)"
}

files=()
if [ "$#" -gt 0 ]; then
  files=("$@")
else
  listing=$(mktemp)
  trap 'rm -f "$listing"' EXIT
  status=0
  find lean -name '*.lean' -not -path 'lean/.lake/*' -print0 > "$listing" || status=$?
  [ "$status" -eq 0 ] || broken "listing the .lean files under lean/ failed (find status $status)"
  while IFS= read -r -d '' file; do files+=("$file"); done < <(sort -z "$listing")
fi
[ "${#files[@]}" -gt 0 ] || broken "no .lean files to scan"

for strict in "${STRICT[@]}"; do
  [ -f "$strict" ] || report "$strict: listed in STRICT but not found (moved or renamed?)"
done

for file in "${files[@]}"; do
  [ -f "$file" ] || { report "$file: no such file"; continue; }
  [ -r "$file" ] || broken "$file cannot be read"
  hits=$(search "$BANNED" "$file")
  while IFS= read -r hit; do
    [ -n "$hit" ] && report "$file:$hit"
  done <<< "$hits"
  # Every set_option on each line, with the option after it (none when the line ends there).
  hits=$(search 'set_option' "$file")
  while IFS= read -r hit; do
    [ -n "$hit" ] || continue
    while IFS= read -r use; do
      option=$(awk '{ print $2 }' <<< "$use")
      allowed=0
      for pair in "${ALLOWED_OPTIONS[@]+"${ALLOWED_OPTIONS[@]}"}"; do
        if [ -n "$option" ] && [ "${pair##*:}" = "$option" ] && [ "$file" -ef "${pair%:*}" ]; then allowed=1; fi
      done
      [ "$allowed" -eq 1 ] || report "$file:${hit%%:*}: set_option ${option:-(no option)} is not allowed here"
    done < <(grep -aowE 'set_option([[:space:]]+[^[:space:]]+)?' <<< "${hit#*:}")
  done <<< "$hits"
  for strict in "${STRICT[@]}"; do
    if [ "$file" -ef "$strict" ]; then
      hits=$(search "$PARTIAL" "$file")
      while IFS= read -r hit; do
        [ -n "$hit" ] && report "$file:$hit (a strict module: total definitions only)"
      done <<< "$hits"
    fi
  done
done

if [ "$findings" -gt 0 ]; then
  echo "scan: $findings finding(s) in ${#files[@]} file(s)" >&2
  exit 1
fi
echo "scan: ${#files[@]} file(s), no findings (strict: ${STRICT[*]})"

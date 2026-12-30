#!/usr/bin/env bash
# The scan gate of the Lean backend (docs/IMPLEMENTATION_NOTES.md, D59). Run it from the
# repository's top folder:
#
#   lean/scripts/scan.sh [FILE.lean ...]   (default: every .lean file under lean/, outside lean/.lake)
#
# It fails (exit 1, each finding on standard error) on:
# - `sorry`, `sorryAx`, `admit`, `axiom`, `native_decide`, `ofReduceBool` or `ofReduceNat` anywhere
#   in a file, comments included;
# - `dbg_trace`, `dbgTrace` and its like, and `panic` and its own, in the same way: they write a text to the
#   log, or wait, in code that is a plain function and can do neither (D69). (`unreachable!`, `get!` and
#   `a[i]!` pass: what they write holds no value of the program.)
# - each `set_option` on a line, except an option ALLOWED_OPTIONS lists for that file (each entry
#   needs its reason in the pull request that adds it);
# - in the modules the proofs of #22 will be about (STRICT; Jin's ruling Q4-A of 21 Dec 2026),
#   `partial`, `unsafe`, `implemented_by`, `extern` or `opaque`: those must be total definitions;
# - in the same modules, a loop without a bound, which Lean makes of a definition that is not total
#   (D65): a line with the words `while ... do`, or on which `while` or `repeat` is the first word or
#   follows `do`, `=>` or `;`. A bounded `for`, or a recursion, does the same work;
# - a STRICT module that is missing, a file it cannot list or read: the scan itself failed.
# Every line is read as it stands, comments and texts too: a comment that trips a rule is written in
# other words. Nor does the scan know Lean: a loop in another place (`else repeat`) or by another name
# (`for _ in Loop.mk`), or a call of a definition elsewhere that is not total, passes it. The check of the
# compiled code (#70, V0) is where that belongs; until then, a strict module may import only strict ones
# of ours (tests/test_lean.py).
# Files are matched to STRICT and ALLOWED_OPTIONS by identity, however their paths are written.
set -euo pipefail
export LC_ALL=C

# "path:option" pairs that may use set_option. Empty.
ALLOWED_OPTIONS=()

# The modules that must be total, in a block for each topic: a new one goes at the end of its topic's
# (D66). Some are here by choice, since #22 does not name them: docs/IMPLEMENTATION_NOTES.md says so
# where each was added.
STRICT=(
  # json
  lean/News/Json/Decoded.lean
  lean/News/Json/Escape.lean
  lean/News/Json/Float.lean
  lean/News/Json/Loose.lean
  lean/News/Json/Value.lean
  lean/News/Json/Lex.lean
  lean/News/Json/Raw.lean
  lean/News/Json/Encoding.lean
  lean/News/Json/Loads.lean

  # links
  lean/News/Url/Percent.lean
  lean/News/Url/Host.lean
  lean/News/Url/Split.lean
  lean/News/Url/Join.lean
  lean/News/Links.lean

  # text
  lean/News/Unicode.lean
  lean/News/Unicode/Cased.lean
  lean/News/Unicode/CaseIgnorable.lean
  lean/News/Unicode/Decimal.lean
  lean/News/Unicode/Lower.lean
  lean/News/Unicode/NfkdAscii.lean
  lean/News/Unicode/Space.lean
  lean/News/Text/TitleStarts.lean
  lean/News/Text/Title.lean
  lean/News/Text/Truncate.lean
  lean/News/Text/Partition.lean
  lean/News/Text/Utf8.lean
  lean/News/Text/Quote.lean
  lean/News/Text/ShownUrl.lean

  # hash
  lean/News/Hash/Words.lean
  lean/News/Hash/Sha1.lean
  lean/News/Hash/Sha256.lean

  # dates
  lean/News/Dates/Calendar.lean
  lean/News/Dates/Instant.lean
  lean/News/Dates/Iso.lean

  # items
  lean/News/Items/Fields.lean
  lean/News/Items/Item.lean
  lean/News/Items/Order.lean

  # network
  lean/News/Net/Secret.lean
  lean/News/Net/Time.lean
  lean/News/Net/Transport.lean
  lean/News/Net/Real.lean
)

BANNED='sorry|sorryAx|admit|axiom|native_decide|ofReduceBool|ofReduceNat'
BANNED+='|dbg_trace|dbgTrace|dbgTraceVal|dbgTraceIfShared|dbgStackTrace|dbgStackTraceIf|dbgSleep'
BANNED+='|panic|panicCore|panicWithPos|panicWithPosWithDecl'
PARTIAL='partial|unsafe|implemented_by|extern|opaque'
# With its own edges for a word, where the others use grep -w.
LOOP='(^|[^[:alnum:]_.])while[[:space:]].*[[:space:]]do([[:space:]]|$)'
LOOP+='|(^|(^|[^[:alnum:]_.])do|=>|;)[[:space:]]*(while|repeat)([[:space:]]|$)'

findings=0
report() { echo "scan: $1" >&2; findings=$((findings + 1)); }
broken() { echo "scan: $1; the scan did not finish" >&2; exit 2; }

# grep, with "no match" (status 1) told apart from a failure (status 2 and up).
search() {  # options pattern file -> the matching lines, numbered; exit 0 either way, or stop the scan
  local status=0
  grep "-an$1" "$2" "$3" || status=$?
  [ "$status" -le 1 ] || broken "grep could not read $3 (status $status)"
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
  hits=$(search wE "$BANNED" "$file")
  while IFS= read -r hit; do
    [ -n "$hit" ] && report "$file:$hit"
  done <<< "$hits"
  # Every set_option on each line, with the option after it (none when the line ends there).
  hits=$(search wE 'set_option' "$file")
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
      hits=$(search wE "$PARTIAL" "$file")
      while IFS= read -r hit; do
        [ -n "$hit" ] && report "$file:$hit (a strict module: total definitions only)"
      done <<< "$hits"
      hits=$(search E "$LOOP" "$file")
      while IFS= read -r hit; do
        [ -n "$hit" ] && report "$file:$hit (a strict module: no loop without a bound)"
      done <<< "$hits"
    fi
  done
done

if [ "$findings" -gt 0 ]; then
  echo "scan: $findings finding(s) in ${#files[@]} file(s)" >&2
  exit 1
fi
echo "scan: ${#files[@]} file(s), no findings (strict: ${STRICT[*]})"

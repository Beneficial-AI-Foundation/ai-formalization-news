#!/usr/bin/env bash
# Compare `news-lean eval` with `python -m news.eval`, byte for byte, on one set of calls
# (docs/LEAN_BACKEND.md, "The single-function driver"; D59). Run it from the repository's top
# folder, with Python 3.12 (the hourly job's) holding requirements.txt, and news-lean built:
#
#   lean/scripts/parity.sh generated SEED SIZE [NAME,...]   SIZE generated calls of each function named
#                                                           (default: every function of the build)
#   lean/scripts/parity.sh stored DATA_DIR                  the calls on DATA_DIR's stored items
#   lean/scripts/parity.sh sweep                            tests/lean/sweep.py's calls on every code point;
#                                                           names the functions it leaves out, and why
#   lean/scripts/parity.sh names [FILE]                     the build's functions (lean/eval-functions.txt)
#
# The build's functions are those lean/eval-functions.txt names; a name outside them is refused.
# The calls are made first and used only when their maker exited 0 and every call is of a selected
# function, in the number expected: exactly SIZE of each for generated calls, as many of each as
# sweep.py states, and at least one stored call, one of each link function, and the one call on the
# whole archive of a function that has one (parity_check.py, ON_THE_ARCHIVE). Then each driver
# answers them, and the answers are compared only when both exited 0 and wrote one newline-ended
# answer per call, and every call of a function whose calls stay in its domain (parity_check.py,
# OK_ONLY) got an `ok` answer, or, for the link functions (LINKS), enough of them did, so a batch
# that never reached the function cannot pass. On a difference, the first differing line alone is
# shown.
#
# Stored calls hold the archive's text: they, the drivers' answers and every message of the calls'
# maker and of the drivers stay in a private temporary folder (under RUNNER_TEMP in CI), deleted at
# the end, and a failure on them is reported by stage, status and line number only.
#
# Environment: PYTHON (default: python), NEWS_LEAN (default: lean/.lake/build/bin/news-lean), and
# GITHUB_STEP_SUMMARY, which gets the counts and times when set.
set -euo pipefail
export LC_ALL=C

python=${PYTHON:-python}
lean=${NEWS_LEAN:-lean/.lake/build/bin/news-lean}
check=lean/scripts/parity_check.py
usage() { echo "usage: $0 generated SEED SIZE [NAME,...] | stored DATA_DIR | sweep | names [FILE]" >&2; exit 2; }
fail() { echo "parity: $1" >&2; exit 1; }

[ -f lean/eval-functions.txt ] || fail "run from the repository's top folder"

# The functions a file of eval-functions.txt's format names (NewsTest/Harness.lean, parseDeclared):
# a line whose first non-blank character is # is a comment; any other non-blank line starts with a
# name, followed by skip=REASON words, separated by spaces or tabs.
names_in() { awk '!/^[[:space:]]*#/ && NF { print $1 }' "$1" | paste -sd, -; }

mode=${1:-}
if [ "$mode" = names ]; then
  [ "$#" -le 2 ] || usage
  names_in "${2:-lean/eval-functions.txt}"
  exit 0
fi

# Python 3.12, the hourly job's, which the Lean backend follows: its patch release first.
version=$("$python" -c 'import sys; print(sys.version.split()[0])') || fail "$python does not run"
echo "Python $version"
case "$version" in
  3.12.*) ;;
  *) fail "Python 3.12 is needed, as the hourly job runs it (this is $version)" ;;
esac

build=$(names_in lean/eval-functions.txt)
[ -n "$build" ] || fail "lean/eval-functions.txt names no function"
in_build() {  # every name of a comma-separated list is one of the build's
  local name
  for name in ${1//,/ }; do
    case ",$build," in *",$name,"*) ;; *) fail "$name is not a function of this build ($build)" ;; esac
  done
}

work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/lean-parity.XXXXXX")
trap 'rm -rf "$work"' EXIT
calls=$work/calls.jsonl
: > "$work/left-out"  # the sweep's functions with no calls, each with its reason
private=
case "$mode" in
  generated)
    [ "$#" -eq 3 ] || [ "$#" -eq 4 ] || usage
    seed=$2 size=$3 names=${4:-$build}
    [ "$size" -ge 1 ] 2> /dev/null || fail "SIZE must be a whole number of at least 1"
    [ -n "$names" ] || fail "no function named"
    in_build "$names"
    label="generated calls, seed $seed, size $size"
    if ! "$python" -m news.eval_inputs --seed "$seed" --size "$size" --only "$names" > "$calls" 2> "$work/make.err"; then
      head -c 2000 "$work/make.err" >&2
      fail "news.eval_inputs failed ($label)"
    fi
    count_rule=(--each "$size")
    ;;
  stored)
    [ "$#" -eq 2 ] || usage
    names=$build private=--private
    label="calls on the stored items"
    status=0
    "$python" -m news.eval_inputs --data-dir "$2" --only "$names" > "$calls" 2> "$work/make.err" || status=$?
    [ "$status" -eq 0 ] || fail "news.eval_inputs exited with $status ($label; its messages are kept private)"
    count_rule=(--at-least 1)
    ;;
  sweep)
    [ "$#" -eq 1 ] || usage
    names=$build
    label="every code point"
    want=$("$python" tests/lean/sweep.py --only "$names" --count 2> "$work/make.err") \
      || { head -c 2000 "$work/make.err" >&2; fail "sweep.py could not count its calls"; }
    "$python" tests/lean/sweep.py --only "$names" > "$calls" 2> "$work/make.err" \
      || { head -c 2000 "$work/make.err" >&2; fail "sweep.py failed"; }
    grep '^\[sweep\] ' "$work/make.err" > "$work/left-out" || true
    grep -v '^\[sweep\] ' "$work/make.err" >&2 || true  # a warning of Python's, say
    count_rule=(--counts "$want")
    ;;
  *) usage ;;
esac

by_function=$("$python" -I "$check" calls "$calls" --names "$names" "${count_rule[@]}" $private) \
  || fail "the calls are not as expected ($label)"
count=$(tr -cd '\n' < "$calls" | wc -c | tr -d ' ')

# Each driver once, timed; each must exit 0 with one newline-ended answer per call.
drive() {  # name, command...
  local name=$1 start end status=0
  shift
  start=$(date +%s.%N)
  "$@" < "$calls" > "$work/$name.jsonl" 2> "$work/$name.err" || status=$?
  end=$(date +%s.%N)
  if [ "$status" -ne 0 ]; then
    [ -n "$private" ] || head -n 5 "$work/$name.err" | cut -c 1-1000 >&2
    fail "$name exited with $status ($label)"
  fi
  "$python" -I "$check" answers "$work/$name.jsonl" "$count" || fail "$name's answers are not one per call ($label)"
  awk -v s="$start" -v e="$end" -v n="$count" -v who="$name" \
    'BEGIN { t = e - s; printf "%s: %.2f s, %d calls a second\n", who, t, (t > 0 ? n / t : 0) }' >> "$work/times"
}
drive python "$python" -m news.eval
drive lean "$lean" eval

"$python" -I "$check" probes "$calls" "$work/python.jsonl" $private \
  || fail "a call that should reach its function did not ($label)"
if ! cmp -s "$work/python.jsonl" "$work/lean.jsonl"; then
  "$python" -I "$check" diff "$calls" "$work/python.jsonl" "$work/lean.jsonl" $private || true
  fail "the answers differ ($label)"
fi

summary="$label: $count calls ($by_function), the same answers from both; Python $version"
echo "$summary"
cat "$work/left-out" "$work/times"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  { echo "- $summary"; sed 's/^/  - /' "$work/left-out" "$work/times"; } >> "$GITHUB_STEP_SUMMARY"
fi

#!/usr/bin/env bash
# The hourly job records each run and replays the recording after the deploy (D57).
#
#   recording.sh run DATA_DIR BUNDLE [ARGS...]   run news.run on DATA_DIR, recording it into BUNDLE,
#                                                a new folder; ARGS go to news.run as well
#   recording.sh replay BUNDLE                   replay a copy of BUNDLE, if it is complete
#
# run: a recording that fails must not stop the site from updating. news.run exits with 3 when the
# recording was refused before the run started: the run is repeated without recording, and the
# step ends as that run does. It exits with 4 when the run wrote its files but its recording was
# not kept: the files are as without a recording, so the step goes on, with no bundle. Any other
# status ends the step as it is: the run's own error, refused inputs (2), or a credential the
# recording found in the run's files (1). With a complete bundle, `bundle=complete` is written to
# $GITHUB_OUTPUT for the replay step; failing to write it only skips the replay.
#
# replay: the bundle is copied beside it and the copy replayed with `python -m news.run --replay`,
# both within REPLAY_SECONDS (default 240), with TMPDIR in the copy's scratch folder. The replay's
# own output goes to replay.log there (a difference can name a path taken from a reply), and the
# step prints one fixed line. Its status is the step's: 0 when every file matches, 1 when the run
# differs from the recording, 2 when the recording cannot be copied or replayed, 124 or 137 when
# out of time. When JOB_STARTED (seconds since the epoch) and JOB_MINUTES (the job's limit) leave
# too little of the job's time for it, the replay is skipped (exit 0).
#
# Run it from the code checkout. PYTHON names the interpreter (default: python).
set -euo pipefail

usage() { echo "usage: $0 run DATA_DIR BUNDLE [ARGS...] | replay BUNDLE" >&2; exit 2; }
[ "$#" -ge 1 ] || usage
python=${PYTHON:-python}

output() {  # a step output, when run by GitHub Actions; one that cannot be written fails nothing
  if [ -n "${GITHUB_OUTPUT:-}" ] && ! printf '%s=%s\n' "$1" "$2" >> "$GITHUB_OUTPUT"; then
    echo "::warning::Could not write the step output $1; the recording will not be replayed."
  fi
}

case "$1" in
  run)
    [ "$#" -ge 3 ] || usage
    data=$2 bundle=$3
    shift 3
    rc=0
    "$python" -m news.run --data-dir "$data" --record "$bundle" "$@" || rc=$?
    case "$rc" in
      0)
        if [ -f "$bundle/complete.json" ]; then
          output bundle complete
          echo "Recorded the run into ${bundle}."
        else
          echo "::warning::The run finished, but ${bundle} holds no complete recording; nothing will be replayed."
        fi
        ;;
      3)
        echo "::warning::The recording was refused before the run started (the [record] lines above say why), so the run is repeated without recording."
        rc=0
        "$python" -m news.run --data-dir "$data" "$@" || rc=$?
        exit "$rc"
        ;;
      4)
        echo "::warning::The run wrote its files, but its recording was not kept (the [record] lines above say why); nothing will be replayed."
        ;;
      *)
        exit "$rc"
        ;;
    esac
    ;;

  replay)
    [ "$#" -eq 2 ] || usage
    bundle=$2
    seconds=${REPLAY_SECONDS:-240}
    if [ ! -f "$bundle/complete.json" ]; then
      echo "No complete recording in ${bundle}; nothing to replay."
      exit 0
    fi
    # The replay's limit, its kill grace and a minute for the step itself must fit in the job's time.
    if [ -n "${JOB_STARTED:-}" ] && [ -n "${JOB_MINUTES:-}" ] &&
        [ $((JOB_STARTED + JOB_MINUTES * 60 - $(date +%s))) -lt $((seconds + 10 + 60)) ]; then
      echo "Replay: skipped, too little of the job's time is left."
      exit 0
    fi
    if ! copy=$(mktemp -d "$(dirname "$bundle")/news-replay.XXXXXX" 2>/dev/null) || ! : 2>/dev/null > "$copy/replay.log"; then
      echo "::warning::Replay: the recording could not be copied or replayed (exit 2)."
      exit 2
    fi
    rc=0
    # shellcheck disable=SC2016  # the inner script's variables are its own arguments
    TMPDIR="$copy" timeout --kill-after=10 "$seconds" bash -c 'cp -R -p "$1" "$2/bundle" || exit 2; exec "$3" -m news.run --replay "$2/bundle"' \
      replay "$bundle" "$copy" "$python" >> "$copy/replay.log" 2>&1 || rc=$?
    case "$rc" in
      0) echo "Replay: every file matches the recording." ;;
      1) echo "::warning::Replay: the run differs from its recording (exit 1)." ;;
      2) echo "::warning::Replay: the recording could not be copied or replayed (exit 2)." ;;
      124|137) echo "::warning::Replay: it did not finish within ${seconds} s (exit ${rc})." ;;
      *) echo "::warning::Replay: it stopped with exit ${rc}." ;;
    esac
    exit "$rc"
    ;;

  *) usage ;;
esac

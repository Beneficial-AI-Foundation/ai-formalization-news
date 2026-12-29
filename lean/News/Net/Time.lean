/-
The run's clock and what is decided by it (D69; `Deadline` and `checkpoint` in `news/util.py`,
`attempt_limit` in `news/net.py`).

Every decision on time reads the clock once, under a name (`Check`). A replay answers with the recorded
times, one by one, and stops at the first check that is not the next one. So what is read, how often and
in which order is part of what both backends must do alike.

Times are seconds as doubles, worked out in Python's own steps: `(ends - t) - wait` and `ends - (t + wait)`
can differ in the last bit, and then in the decision. For the same reason each comparison is written as
Python makes it, and not with `min` or `max`, which treat NaN in another way.
-/
import News.Text.ShownUrl

namespace News.Net

open News.Json

/-- The step of a run that a request to Claude belongs to. -/
inductive ClaudeStep where
  | judge | sameStory
  deriving DecidableEq, Repr

def ClaudeStep.name : ClaudeStep → String
  | .judge => "judge"
  | .sameStory => "match"

/-- A decision on time (docs/LEAN_BACKEND.md, "Checkpoints"). A `url` is the address a source asked for,
before the parameters are added. It can hold half a surrogate pair, since a repository's name comes from a
reply. -/
inductive Check where
  | runStart
  | fetchSource (source : String)
  | httpWait (url : Decoded) (wait : Float)
  | httpAttempt (url : Decoded)
  | arxivSecondPage (source : String) (pause : Float)
  | hackernewsKeyword (source phrase : String)
  | judgeChunk (items : Nat)
  | claudeAttempt (step : ClaudeStep)
  | claudeWait (step : ClaudeStep) (wait : Float)
  | claudeFallback (step : ClaudeStep)
  | matchCheck
  deriving BEq

/-- The value of an attribute. A replay compares an address by the rule for addresses, numbers as numbers
and texts exactly. -/
inductive Attr where
  | address (url : Decoded)
  | text (s : String)
  | whole (n : Nat)
  | seconds (x : Float)
  deriving BEq

def Check.name : Check → String
  | .runStart => "run.start"
  | .fetchSource _ => "fetch.source"
  | .httpWait .. => "http.wait"
  | .httpAttempt _ => "http.attempt"
  | .arxivSecondPage .. => "arxiv.second_page"
  | .hackernewsKeyword .. => "hackernews.keyword"
  | .judgeChunk _ => "judge.chunk"
  | .claudeAttempt _ => "claude.attempt"
  | .claudeWait .. => "claude.wait"
  | .claudeFallback _ => "claude.fallback"
  | .matchCheck => "match.check"

/-- What tells a check from the others of its name, as a recording has it: an address without its user part,
and nothing of arXiv's pause, which Python does not record. -/
def Check.attrs : Check → List (String × Attr)
  | .runStart | .matchCheck => []
  | .fetchSource source | .arxivSecondPage source _ => [("source", .text source)]
  | .httpWait url wait => [("url", .address url.withoutUserinfo), ("wait", .seconds wait)]
  | .httpAttempt url => [("url", .address url.withoutUserinfo)]
  | .hackernewsKeyword source phrase => [("source", .text source), ("phrase", .text phrase)]
  | .judgeChunk items => [("items", .whole items)]
  | .claudeAttempt step | .claudeFallback step => [("step", .text step.name)]
  | .claudeWait step wait => [("step", .text step.name), ("wait", .seconds wait)]

/-- The wait a check is about, 0 for most: it asks whether a request still fits after that wait. -/
def Check.wait : Check → Float
  | .httpWait _ wait | .claudeWait _ wait | .arxivSecondPage _ wait => wait
  | _ => 0

/-- `MIN_ATTEMPT_SECONDS`: no request starts with less than this left before its deadline. -/
def minAttempt : Float := 1.0

/-- When a phase of the run must end, on the run's clock. -/
structure Deadline where
  ends : Float

/-- How long an attempt may take. -/
structure Limit where
  /-- The reading of the clock that let it start. A source's attempt as a whole ends at `started + seconds`;
  for Claude, `seconds` limits each operation. -/
  started : Float
  seconds : Float
  /-- Whether the time left before the deadline set `seconds`, and not the request's own timeout. -/
  cut : Bool
  deriving BEq

/-- `Deadline.left` at the time `t`: never below 0. -/
def Deadline.leftAt (d : Deadline) (t : Float) : Float :=
  let left := d.ends - t
  if left > 0 then left else 0

/-- `Deadline.allows` at the time `t`: whether a request that starts after `wait` seconds more still has
`minAttempt`. -/
def Deadline.allowsAt (d : Deadline) (t wait : Float) : Bool := d.ends - t - wait ≥ minAttempt

/-- What one reading of the clock says of an attempt with a timeout of its own: its limit (`attempt_limit`),
or `none` when too little time is left to start it. (Times are finite, as `load_bundle` demands of a
recording. For NaN, Python's two callers differ from each other.) -/
def Deadline.limitAt (d : Deadline) (t timeout : Float) : Option Limit :=
  let left := d.ends - t
  if left < minAttempt then none
  else some { started := t, seconds := if left < timeout then left else timeout, cut := left < timeout }

/-- The run's clock, its waits and its random numbers, in the monad `m`: `IO` in the program, a pure one in
tests. -/
structure Clock (m : Type → Type) where
  /-- The time at a decision. -/
  check : Check → m Float
  /-- The same clock, for the elapsed times a run reports and inside an attempt. A recording has no event for
  it. -/
  now : m Float
  /-- Waits at least this long. A wait of 0 seconds is asked for too: a recording has it. -/
  sleep : Float → m Unit
  /-- Seconds since the epoch, for a `Retry-After` given as a date. (A recorder also reads it once, with
  `run.start`.) -/
  wallClock : m Float
  /-- A number from 0 up to 1, without 1, for the wait of a Claude retry. -/
  jitter : m Float

variable {m : Type → Type} [Monad m]

/-- `Deadline.left`: the time left, by one reading. -/
def Clock.left (clock : Clock m) (d : Deadline) (which : Check) : m Float := return d.leftAt (← clock.check which)

/-- `Deadline.allows` after the wait the check is about, by one reading. -/
def Clock.allows (clock : Clock m) (d : Deadline) (which : Check) : m Bool :=
  return d.allowsAt (← clock.check which) which.wait

/-- Whether an attempt may start, and its limit: one reading decides both (`Deadline.limitAt`). It is taken
after any wait, which can end late. -/
def Clock.limit (clock : Clock m) (d : Deadline) (which : Check) (timeout : Float) : m (Option Limit) :=
  return d.limitAt (← clock.check which) timeout

end News.Net

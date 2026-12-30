/-
The transport and the clock (D69): the rules on time, on sign-ins, on headers and on checkpoints against the
golden `lean/scripts/net_goldens.py` wrote from Python; the words for failures against tables written by hand;
a source's requests and a call of Claude, in small, on the fake world of `NewsTest/Fake.lean`; that world's own
rules; and the machine's clock.
-/
import News
import NewsTest.Fake
import NewsTest.Json
import NewsTest.Quoting

namespace NewsTest.Net

open News.Net News.Json News.Text

/-! ### The golden -/

/-- The kinds of its rows. -/
def rowKinds : List String := ["left", "allows", "limit", "keys", "headers", "kept", "check", "names"]

/-- A double from its 16 hex digits. -/
def double? (digits : String) : Option Float :=
  if digits.length == 16 then (NewsTest.Json.hexNat? digits).map NewsTest.Json.ofBits else none

def bits (x : Float) : String := String.ofList ((List.range 16).map fun i => Nat.digitChar (x.toBits.toNat >>> (60 - 4 * i) % 16))

/-- What `act` gives on a clock that reads `t` and then something later, if all it asks is the time at `which`,
once. -/
def oneReading {α : Type} (which : Check) (t later : Float) (act : Play α) : Option α :=
  match ({ readings := some [t, t + later] } : World).play act with
  | (.ok x, { asked := #[.check asked], .. }) => if asked == which then some x else none
  | _ => none

def text? : Loose → Option String
  | .str (.text s) => some s
  | _ => none

def texts? : Loose → Option (List String)
  | .arr items => items.toList.mapM text?
  | _ => none

/-- An object of texts, or a list of pairs of them. -/
def pairs? : Loose → Option (List (String × String))
  | .obj fields => fields.toList.mapM fun (name, value) => return (← text? (.str name), ← text? value)
  | .arr items => items.toList.mapM fun item => do
    let [name, value] ← texts? item | none
    return (name, value)
  | _ => none

/-- The six credentials of a row, in Python's order; `null` for one that is not set. -/
def keys? : Loose → Option Keys
  | .arr items => do
    let values ← items.toList.mapM fun
      | .null => some none
      | item => (text? item).map some
    if values.length != Credential.all.length then none
    let named := (Credential.all.map (·.variable)).zip values
    return Id.run (Keys.readWith fun name => (named.lookup name).join)
  | _ => none

def requestHeaders? (about : List (String × String)) : Option RequestHeaders := do
  let known := ["accept", "anthropic-beta", "anthropic-version", "content-type", "if-modified-since", "if-none-match",
    "user-agent", "x-github-api-version"]
  if !about.all fun (name, _) => known.contains name then none
  return {
    accept := ← about.lookup "accept", anthropicBeta := about.lookup "anthropic-beta"
    anthropicVersion := about.lookup "anthropic-version", contentType := about.lookup "content-type"
    ifModifiedSince := about.lookup "if-modified-since", ifNoneMatch := about.lookup "if-none-match"
    userAgent := about.lookup "user-agent", githubVersion := about.lookup "x-github-api-version" }

def client? : String → Option Client
  | "sources" => some .sources
  | "claude" => some .claude
  | _ => none

/-- The time decision of a row, by its name and all it is about. -/
def check? (name : String) (about : List (String × Loose)) : Option Check := do
  let text (name : String) : Option String := do text? (← about.lookup name)
  let number (name : String) : Option String := match about.lookup name with
    | some (.num x) => some x
    | _ => none
  let seconds (name : String) : Option Float := (number name).bind doubleOf?
  let url : Option Decoded := match about.lookup "url" with
    | some (.str url) => some url
    | _ => none
  let step : Option ClaudeStep := do
    match ← text "step" with
    | "judge" => some .judge
    | "match" => some .sameStory
    | _ => none
  match name, about.map (·.1) with
  | "run.start", [] => some .runStart
  | "fetch.source", ["source"] => return .fetchSource (← text "source")
  | "http.wait", ["url", "wait"] => return .httpWait (← url) (← seconds "wait")
  | "http.attempt", ["url"] => return .httpAttempt (← url)
  | "arxiv.second_page", ["source", "pause"] => return .arxivSecondPage (← text "source") (← seconds "pause")
  | "hackernews.keyword", ["source", "phrase"] => return .hackernewsKeyword (← text "source") (← text "phrase")
  | "judge.chunk", ["items"] => return .judgeChunk (← (← number "items").toNat?)
  | "claude.attempt", ["step"] => return .claudeAttempt (← step)
  | "claude.wait", ["step", "wait"] => return .claudeWait (← step) (← seconds "wait")
  | "claude.fallback", ["step"] => return .claudeFallback (← step)
  | "match.check", [] => some .matchCheck
  | _, _ => none

/-- A check's attributes as a recording has them. -/
def recorded (which : Check) : Loose := .obj (which.attrs.toArray.map fun (name, value) => (name, match value with
  | .address url => .str url
  | .text s => .str s
  | .whole n => .num (toString n)
  | .seconds x => .num x.pyRepr))

/-- The words Lean has for something. -/
def words : String → Option (List String)
  | "credentials" => some (Credential.all.map (·.variable))
  | "states" => some ([KeyState.absent, .empty, .blank, .set].map (·.name))
  | "failures of sources" => some (failures.map (·.kind .sources))
  | "failures of claude" => some (failures.map (·.kind .claude))
  | "a cookie" => some [cookiePlaceholder]
  | _ => none
where failures : List Failure := [.connect, .timeout, .outOfTime, .broken, .redirects, .address, .tooLarge, .unexpected]

/-- Lean's answer to a question on time, in the form of the golden. Each is asked of the pure rule and of a clock
that would read something else a second time. -/
def timeAnswer? : List String → Option String
  | ["left", ends, t] => do
    let (d, t) := (Deadline.mk (← double? ends), ← double? t)
    let left ← oneReading (.fetchSource "s") t 5 (fakeClock.left d (.fetchSource "s"))
    if left.toBits == (d.leftAt t).toBits then some (bits left) else none
  | ["allows", ends, t, wait] => do
    let (d, t, wait) := (Deadline.mk (← double? ends), ← double? t, ← double? wait)
    let allows ← oneReading (.claudeWait .judge wait) t 5 (fakeClock.allows d (.claudeWait .judge wait))
    if allows == d.allowsAt t wait then some (toString allows) else none
  | ["limit", client, ends, timeout, t, step] => do
    let (d, timeout, t) := (Deadline.mk (← double? ends), ← double? timeout, ← double? t)
    let limit ← oneReading (.httpAttempt "u") t (← double? step) (fakeClock.limit d (.httpAttempt "u") timeout)
    if limit != d.limitAt t timeout then none
    match limit, ← client? client with
    | none, _ => some "late"
    | some limit, .sources => some s!"{bits limit.started} {bits limit.seconds} {(limit.timedOut .sources).kind .sources}"
    | some limit, .claude =>
      if limit.timedOut .claude != .timeout then none
      some s!"{bits limit.seconds} {if limit.cut then "out_of_time" else "timeout"}"
  | _ => none

/-- Lean's answer to any other question, as values of the golden. -/
def answer? (kind : String) (about : List Loose) : Option (List Loose) := do
  let str (s : String) : Loose := .str s
  let object (pairs : List (String × String)) : Loose := .obj (pairs.toArray.map fun (name, value) => (name, str value))
  match kind, about with
  | "keys", [values] =>
    let keys ← keys? values
    let kinds := [Account.github, .zulip, .anthropic, .openrouter].map (·.kind keys.state)
    return [.arr (Credential.all.toArray.map fun c => str (keys.state c).name),
      .arr (kinds.toArray.map fun kind => (kind.map fun kind => str kind.name).getD .null)]
  | "headers", [raw] =>
    let headers := Headers.of (← pairs? raw)
    -- A replay makes its headers of recorded ones, which must stay as they are.
    if (Headers.of headers.pairs).pairs != headers.pairs then none
    return [.arr (headers.pairs.toArray.map fun (name, value) => .arr #[str name, str value])]
  | "kept", [client, headers] => return [object ((← requestHeaders? (← pairs? headers)).kept (← client? (← text? client)))]
  | "check", [name, .obj about] =>
    let about ← about.toList.mapM fun (name, value) => return (← text? (.str name), value)
    let which ← check? (← text? name) about
    if some which.name != text? name then none
    return [recorded which, .num which.wait.pyRepr]
  | "names", [what] => return [.arr ((← words (← text? what)).toArray.map str)]
  | _, _ => none

/-- Equal values: numbers as they are spelled, an object's keys in the same order. -/
partial def same : Loose → Loose → Bool
  | .null, .null => true
  | .bool a, .bool b => a == b
  | .num a, .num b => a == b
  | .str a, .str b => a == b
  | .arr a, .arr b => a.size == b.size && (a.zip b).all fun (x, y) => same x y
  | .obj a, .obj b => a.size == b.size && (a.zip b).all fun ((k, x), (l, y)) => k == l && same x y
  | _, _ => false

def shown (values : List Loose) : String := " ".intercalate (values.map quotedValue)

/-- One row: Lean's answer is Python's. The words for a failure are compared as sets, since two failures can have
one word and each side has its own order. -/
def row (c : Checks) (kind arguments answer : String) : Checks :=
  let call := s!"{kind} {display arguments.toUTF8}"
  if ["left", "allows", "limit"].contains kind then
    let lean := timeAnswer? (kind :: arguments.splitOn " ")
    c.check (lean == some answer) s!"{call}: Lean {lean}, Python {answer}"
  else match Quoting.values? arguments, Quoting.values? answer with
    | some about, some python =>
      let lean := answer? kind about
      let equal := match kind, lean, python with
        | "names", some [lean], [python] => match texts? lean, texts? python with
          | some lean, some python => lean == python || (((about.head?.bind text?).getD "").startsWith "failures" &&
              lean.all python.contains && python.all lean.contains)
          | _, _ => false
        | _, some lean, python => lean.length == python.length && (lean.zip python).all fun (a, b) => same a b
        | _, none, _ => false
      c.check equal s!"{call}: Lean {lean.map shown}, Python {shown python}"
    | _, _ => c.check false s!"{call}: values that cannot be read"

/-- The rows of a golden: how many each kind has, and the checks. A kind without one fails. -/
def golden (file : ByteArray) : String × Checks := Id.run do
  let (lines, rows) := NewsTest.Text.rowsOf "net.txt" file rowKinds 3
  let mut c := lines
  let mut counts : List String := []
  for kind in rowKinds do
    let rows := rows.filter (·.head? == some kind)
    counts := counts ++ [s!"{kind} {rows.size}"]
    c := c.check (!rows.isEmpty) s!"net.txt has no line for {kind}"
    for r in rows do c := row c kind ((r[1]?).getD "") ((r[2]?).getD "")
  return (", ".intercalate counts, c)

/-- Rows no golden may have, each of which must fail a check, beside one of each kind that is good. (480 is
`407e…`, 479 and 1 follow from it.) -/
def rowTests : Checks := Id.run do
  let (ends, late, one, two) := ("407e000000000000", "407df00000000000", "3ff0000000000000", "4000000000000000")
  let good := [s!"left\t{ends} {late}\t{one}", s!"allows\t{ends} {late} {one}\tfalse",
    s!"limit\tsources {ends} {two} {late} {one}\t{late} {one} out_of_time",
    "keys\t[\"k\",null,\"\",\" \",\"k\",\" \"]\t[\"set\",\"absent\",\"empty\",\"blank\",\"set\",\"blank\"] [\"bearer\",\"basic\",\"bearer\",null]",
    "headers\t[[\"A\",\"b\"]]\t[[\"a\",\"b\"]]", "kept\t\"claude\" {\"accept\":\"a\",\"user-agent\":\"b\"}\t{\"accept\":\"a\"}",
    "check\t\"claude.wait\" {\"step\":\"match\",\"wait\":2.0}\t{\"step\":\"match\",\"wait\":2.0} 2.0", "names\t\"a cookie\"\t[\"<3c>removed>\"]"]
  let failures (lines : List String) : Nat := (golden (String.join (lines.map (· ++ "\n"))).toUTF8).2.failures.size
  let mut c : Checks := {}
  c := c.check (failures good == 0) s!"good rows pass: {(golden (String.join (good.map (· ++ "\n"))).toUTF8).2.failures}"
  for h : n in [0:good.length] do
    c := c.check (failures (good.eraseIdx n) > 0) s!"a golden without `{good[n]}` must fail"
  for bad in [s!"left\t{ends} {late}\t{two}", s!"left\t{ends}\t{one}", s!"left\t{ends} 1\t{one}", s!"allows\t{ends} {late} {one}\ttrue",
      s!"limit\tsources {ends} {two} {late} {one}\tlate", s!"limit\tsources {ends} {two} {late} {one}\t{late} {one} timeout",
      s!"limit\tclaude {ends} {two} {late} {one}\t{one} timeout", s!"limit\tnobody {ends} {two} {late} {one}\t{one} out_of_time",
      "keys\t[\"k\"]\t[\"set\"] [\"bearer\"]", "headers\t[[\"A\"]]\t[[\"a\"]]", "headers\t[[\"A\",\"b\"]]\t[[\"A\",\"b\"]]",
      "kept\t\"claude\" {\"accept\":\"a\",\"cookie\":\"b\"}\t{\"accept\":\"a\"}", "kept\t\"claude\" {\"user-agent\":\"b\"}\t{}",
      "check\t\"claude.wait\" {\"step\":\"match\",\"wait\":2.0}\t{\"step\":\"match\",\"wait\":2.0} 0.0",
      "check\t\"claude.wait\" {\"step\":\"other\",\"wait\":2.0}\t{\"step\":\"other\",\"wait\":2.0} 2.0",
      "check\t\"match.check\" {\"step\":\"match\"}\t{} 0.0", "check\t\"another\" {}\t{} 0.0", "names\t\"a cookie\"\t[\"removed\"]",
      "names\t\"states\"\t[\"set\",\"blank\",\"empty\",\"absent\"]", "names\t\"failures of claude\"\t[\"timeout\",\"connect\",\"protocol\"]",
      "names\t\"failures of claude\"\t[\"timeout\",\"connect\",\"protocol\",\"redirects\",\"more\"]", "names\t\"another\"\t[]"] do
    c := c.check (failures (good ++ [bad]) > 0) s!"the row `{bad}` must fail"
  return c

/-! ### Failures, by hand -/

/-- Every failure, with its word in a recording for a source and for Claude. -/
def kindTable : List (Failure × String × String) := [
  (.connect, "connect", "connect"), (.timeout, "timeout", "timeout"), (.outOfTime, "out_of_time", "timeout"),
  (.broken, "broken", "protocol"), (.redirects, "redirects", "redirects"), (.address, "address", "protocol"),
  (.tooLarge, "too_large", "too_large"), (.unexpected, "unexpected", "protocol")]

example : ∀ failure : Failure, failure ∈ kindTable.map (·.1) := by intro failure; cases failure <;> decide

/-- Words in a recording, with the failure each is for a source and for Claude: those of the other client and
unknown ones are none. -/
def readTable : List (String × Option Failure × Option Failure) := [
  ("connect", some .connect, some .connect), ("timeout", some .timeout, some .timeout), ("out_of_time", some .outOfTime, none),
  ("broken", some .broken, none), ("redirects", some .redirects, some .redirects), ("address", some .address, none),
  ("too_large", some .tooLarge, some .tooLarge), ("unexpected", some .unexpected, none), ("protocol", none, some .broken), ("http", none, none), ("reply", none, none),
  ("Timeout", none, none), ("timeout ", none, none), ("", none, none)]

def failureTables : Checks := Id.run do
  let mut c : Checks := {}
  for (failure, source, claude) in kindTable do
    c := c.check (failure.kind .sources == source) s!"{repr failure} of a source is {failure.kind .sources}, not {source}"
    c := c.check (failure.kind .claude == claude) s!"{repr failure} of Claude is {failure.kind .claude}, not {claude}"
  for (word, source, claude) in readTable do
    for (client, want) in [(Client.sources, source), (.claude, claude)] do
      let got := Failure.ofKind? client word
      c := c.check (got == want) s!"`{word}` of {repr client} is {repr got}, not {repr want}"
  -- What a time-out is depends on the limit for a source alone.
  for (cut, client, want) in [(true, Client.sources, Failure.outOfTime), (false, .sources, .timeout),
      (true, .claude, .timeout), (false, .claude, .timeout)] do
    let got := (Limit.mk 0 1 cut).timedOut client
    c := c.check (got == want) s!"a time-out of {repr client}, cut {cut}, is {repr got}, not {repr want}"
  return c

/-- A header is found by its name in lower case, among others: its own value, an empty one too. -/
def headerLookup : Checks := Id.run do
  let headers := Headers.of [("ETag", "\"a\""), ("X-One", "1"), ("Set-Cookie", "s=made-up"), ("x-one", "2"), ("Empty", "")]
  let mut c : Checks := {}
  for (name, want) in [("etag", some "\"a\""), ("x-one", some "1, 2"), ("set-cookie", some "<removed>"), ("empty", some ""),
      ("ETag", none), ("missing", none), ("", none)] do
    c := c.check (headers.get? name == want) s!"the header `{name}` is {headers.get? name}, not {want}"
  return c

/-! ### A source's requests, as 3e will write them, and a call of Claude, as 4c will -/

section
variable {m : Type → Type} [Monad m]

/-- How a source's request ends without a reply: an attempt's failure, a status, or no time for another attempt,
with the status of the last one. -/
inductive Wrong where
  | failed (failure : Failure)
  | http (status : Nat)
  | outOfTime (last : Option Nat)

instance : ToString Wrong where
  toString
    | .failed failure => failure.kind .sources
    | .http status => s!"HTTP {status}"
    | .outOfTime last => s!"no time left, last status {last}"

def Wrong.retried : Wrong → Bool
  | .failed failure => [Failure.connect, .timeout, .broken].contains failure
  | .http status => [429, 500, 502, 503, 504].contains status
  | .outOfTime _ => false

/-- `HttpClient.get`: an attempt, then one more after each of the waits. `last` is the status of the attempt
before. -/
def fetch (clock : Clock m) (send : Transport m) (ends : Deadline) (url : Decoded) (request : Limit → Request) (timeout : Float)
    (last : Option Nat) (waits : List Float) : m (Except Wrong Reply) := do
  let some limit ← clock.limit ends (.httpAttempt url) timeout | return .error (.outOfTime last)
  let wrong ← match (← send (request limit)).outcome with
    | .ok reply => if reply.status < 400 then return .ok reply else pure (Wrong.http reply.status)
    | .error failure => pure (.failed failure)
  let last := match wrong with
    | .http status => some status
    | _ => none
  match waits with
  | [] => return .error wrong
  | wait :: waits =>
    if !wrong.retried then return .error wrong
    if !(← clock.allows ends (.httpWait url wait)) then return .error (.outOfTime last)
    clock.sleep wait
    fetch clock send ends url request timeout last waits

inductive CallFailed where
  | outOfTime | timedOut | couldNotConnect | tooLarge
  | http (status : Nat)

instance : ToString CallFailed where
  toString
    | .outOfTime => "no time left"
    | .timedOut => "timed out"
    | .couldNotConnect => "could not connect"
    | .tooLarge => "reply too large"
    | .http status => s!"HTTP {status}"

/-- `_Call._send`: an attempt and `retries` more. `retryAfter` is the wait a reply asks for. (Every failure of a
connection and every status is retried here, but no redirect and no reply too large.) -/
def call (clock : Clock m) (send : Transport m) (ends : Deadline) (step : ClaudeStep) (request : Limit → Request)
    (retryAfter : Reply → m (Option Float)) (retries : Nat) : m (Except CallFailed Reply) := do
  let some limit ← clock.limit ends (.claudeAttempt step) 120 | return .error .outOfTime
  let outcome := (← send (request limit)).outcome
  let wrong ← match outcome with
    | .ok reply =>
      if 200 ≤ reply.status && reply.status < 300 then return .ok reply
      if 300 ≤ reply.status && reply.status < 400 then return .error (.http reply.status)
      pure (CallFailed.http reply.status)
    | .error .timeout => if limit.cut then return .error .outOfTime else pure .timedOut
    | .error .tooLarge => return .error .tooLarge
    | .error _ => pure .couldNotConnect
  match retries with
  | 0 => return .error wrong
  | retries + 1 =>
    let asked ← match outcome with
      | .ok reply => retryAfter reply
      | .error _ => pure none
    let wait ← match asked.filter (· > 0) with
      | some wait => pure wait
      | none => pure (0.5 * (1 - 0.25 * (← clock.jitter)))
    if wait > 60 then return .error .outOfTime
    if !(← clock.allows ends (.claudeWait step wait)) then return .error .outOfTime
    clock.sleep wait
    call clock send ends step request retryAfter retries

/-- `_Call.__call__`: a call and the seconds it took, read however it ends. -/
def timed {α : Type} (clock : Clock m) (act : m α) : m (α × Float) := do
  let start ← clock.now
  let result ← act
  return (result, (← clock.now) - start)

def sourceHeaders : RequestHeaders := { accept := "*/*", userAgent := "bot" }
def claudeHeaders : RequestHeaders := { accept := "application/json", contentType := "application/json", anthropicVersion := "v" }

/-- A source's request of `https://e.org/x` with a parameter. -/
def sourceRequest (limit : Limit) : Request :=
  { asked := "https://e.org/x?q=1", url := .ok "https://e.org/x?q=1", headers := sourceHeaders, signIn := some .github, limit }

def claudeRequest (limit : Limit) : Request :=
  { method := .post "{}".toUTF8, asked := "https://c.org/m", url := .ok "https://c.org/m", headers := claudeHeaders,
    signIn := some .anthropic, limit }

/-- A source's request in a stage that ends at `ends`. -/
def oneSource (o : Outside m) (ends : Float) : m (Except Wrong Reply) := do
  let send ← o.connect .sources
  fetch o.clock send ⟨ends⟩ "https://user@e.org/x" sourceRequest 20 none [0, 2]

/-- The one date the calls below can read, 105 seconds after the epoch. (Reading any is 4c's.) -/
def date : String := "Thu, 01 Jan 1970 00:01:45 GMT"

/-- A call of Claude in a step that ends at `ends`. A `Retry-After` that is no date is no wait, and then the wall
clock is not read. -/
def oneCall (o : Outside m) (ends : Float) : m (Except CallFailed Reply × Float) := do
  let send ← o.connect .claude
  timed o.clock <| call o.clock send ⟨ends⟩ .sameStory claudeRequest (retries := 1) fun reply => do
    if reply.headers.get? "retry-after" == some date then return some (105 - (← o.clock.wallClock)) else return none

end

/-- The end of a request or a call: the status and the body, or how it failed. -/
def ending {ε : Type} [ToString ε] : Except ε Reply → String
  | .ok reply => s!"{reply.status} {display reply.body}"
  | .error e => toString e

/-- A script: the world, the end of the stage or step, how the run must end and all it must ask, in order. -/
structure Script where
  name : String
  world : World
  ends : Float
  said : String
  asked : List String

/-- A source's requests. (Python's own loop is run on these and on the calls below, outside the repository: D69.) -/
def sourceScripts : List Script :=
  let check := "http.attempt url=https://e.org/x"
  let try_ (limit : String) := [check, s!"0: GET https://e.org/x?q=1 {limit}"]
  let asks (wait : String) := s!"http.wait url=https://e.org/x wait={wait}"
  let waits (wait : String) := [asks wait, s!"wait {wait}"]
  let script (name : String) (world : World) (ends : Float) (said : String) (asked : List String) : Script :=
    { name, world, ends, said, asked := "client for sources" :: asked }
  [ script "a reply at once" { answers := [.ok "body"] } 1150.5 "200 body" (try_ "from 1000.5 for 20.0"),
    script "a wait of 0 seconds, then one of 2" { answers := [.ok "error" 503 (took := 1), .failed .connect 0.5, .ok "body"] } 1150.5
      "200 body" (try_ "from 1000.5 for 20.0" ++ waits "0.0" ++ try_ "from 1001.5 for 20.0" ++ waits "2.0" ++ try_ "from 1004.0 for 20.0"),
    script "three failures" { answers := [.failed .broken, .failed .timeout, .ok "" 500] } 1150.5
      "HTTP 500" (try_ "from 1000.5 for 20.0" ++ waits "0.0" ++ try_ "from 1000.5 for 20.0" ++ waits "2.0" ++ try_ "from 1002.5 for 20.0"),
    script "a failure that is final" { answers := [.failed .redirects] } 1150.5 "redirects" (try_ "from 1000.5 for 20.0"),
    script "a reply too large" { answers := [.failed .tooLarge] } 1150.5 "too_large" (try_ "from 1000.5 for 20.0"),
    script "a wait that ends late: the reading after it decides"
      { answers := [.ok "" 503, .ok "body"], readings := some [100, 101, 140] } 150
      "200 body" (try_ "from 100.0 for 20.0" ++ waits "0.0" ++ try_ "from 140.0 for 10.0 (cut)"),
    script "a wait that ends too late" { answers := [.ok "" 503], readings := some [100, 101, 149.5] } 150
      "no time left, last status (some 503)" (try_ "from 100.0 for 20.0" ++ waits "0.0" ++ [check]),
    script "no room for the wait and an attempt" { answers := [.ok "" 503, .failed .connect], readings := some [140, 141, 142, 147.5] } 150
      "no time left, last status none"
      (try_ "from 140.0 for 10.0 (cut)" ++ waits "0.0" ++ try_ "from 142.0 for 8.0 (cut)" ++ [asks "2.0"]),
    script "too late to start" {} 1001 "no time left, last status none" [check],
    script "cut by the time left" { answers := [.ok "late" (took := 5)] } 1005.5 "out_of_time" (try_ "from 1000.5 for 5.0 (cut)"),
    script "a reply long after its limit: no time is given back" { answers := [.ok "late" (took := 60), .ok "body"] } 1030.5
      "no time left, last status none" (try_ "from 1000.5 for 20.0" ++ [asks "0.0"]),
    script "a reply at the very end of its limit, by Python's steps" { time := 1004.4, answers := [.ok "late" (took := 20), .ok "body"] } 1150.5
      "200 body" (try_ "from 1004.4 for 20.0" ++ waits "0.0" ++ try_ "from 1024.4 for 20.0") ]

/-- Calls of Claude, with the seconds each says it took. -/
def claudeScripts : List Script :=
  let check := "claude.attempt step=match"
  let try_ (limit : String) := [check, s!"0: POST https://c.org/m {limit}"]
  let asks (wait : String) := s!"claude.wait step=match wait={wait}"
  let waits (wait : String) := [asks wait, s!"wait {wait}"]
  let later := [("Retry-After", date)]
  let script (name : String) (world : World) (ends : Float) (said : String) (asked : List String) : Script :=
    { name, world, ends, said, asked := "client for Claude" :: "now" :: asked ++ ["now"] }
  [ script "a retry after the wait a date asks for" { answers := [.ok "" 429 later 1, .ok "body" (took := 2)], wallClocks := [102] } 1480
      "200 body in 6.0" (try_ "from 1000.5 for 120.0" ++ ["wall clock"] ++ waits "3.0" ++ try_ "from 1004.5 for 120.0"),
    script "a date that has passed" { answers := [.ok "" 429 later, .ok "body"], wallClocks := [106], jitters := [0.5] } 1480
      "200 body in 0.4375"
      (try_ "from 1000.5 for 120.0" ++ ["wall clock", "jitter"] ++ waits "0.4375" ++ try_ "from 1000.9375 for 120.0"),
    script "what is no date" { answers := [.ok "" 429 [("Retry-After", "a date")], .ok "body"], jitters := [0.5] } 1480
      "200 body in 0.4375" (try_ "from 1000.5 for 120.0" ++ ["jitter"] ++ waits "0.4375" ++ try_ "from 1000.9375 for 120.0"),
    script "two failures: the time is read all the same" { answers := [.failed .timeout 120, .failed .address 3], jitters := [0] } 1480
      "could not connect in 123.5" (try_ "from 1000.5 for 120.0" ++ ["jitter"] ++ waits "0.5" ++ try_ "from 1121.0 for 120.0"),
    script "a redirect is not asked for again" { answers := [.ok "" 307 [("X-Should-Retry", "true"), ("Retry-After", date)] 2] } 1480
      "HTTP 307 in 2.0" (try_ "from 1000.5 for 120.0"),
    script "a reply too large is not asked for again" { answers := [.failed .tooLarge 2] } 1480
      "reply too large in 2.0" (try_ "from 1000.5 for 120.0"),
    script "a time-out while the time left set the limit" { answers := [.failed .timeout 30] } 1030.5
      "no time left in 30.0" (try_ "from 1000.5 for 30.0 (cut)"),
    script "a late reply is used" { answers := [.ok "body" (took := 50)] } 1030.5 "200 body in 50.0" (try_ "from 1000.5 for 30.0 (cut)"),
    script "no room for the wait" { answers := [.ok "" 429 later 1], wallClocks := [75] } 1030.5
      "no time left in 1.0" (try_ "from 1000.5 for 30.0 (cut)" ++ ["wall clock", asks "30.0"]),
    script "a wait of more than a minute" { answers := [.ok "" 429 later 1], wallClocks := [44] } 1480
      "no time left in 1.0" (try_ "from 1000.5 for 120.0" ++ ["wall clock"]),
    script "too late to start" {} 1001 "no time left in 0.0" [check] ]

/-- What a request holds besides the limit, by the name of each part, in words that show no more than a recording
has. -/
def parts (client : Client) (r : Request) : List (String × String) := [
  ("the address asked for", writable r.asked),
  ("the address sent", match r.url with
    | .ok url => url
    | .error failure => failure.kind client),
  ("the account", (r.signIn.map reprStr).getD "none"),
  ("the headers", toString (r.headers.kept client)),
  ("the body", match r.method with
    | .get => "none"
    | .post body => display body)]

/-- What every request of these scripts must hold. -/
def wantedParts : Client → List String
  | .sources => ["https://e.org/x?q=1", "https://e.org/x?q=1", "News.Net.Account.github", "[(accept, */*), (user-agent, bot)]", "none"]
  | .claude => ["https://c.org/m", "https://c.org/m", "News.Net.Account.anthropic",
      "[(accept, application/json), (anthropic-version, v), (content-type, application/json)]", "{}"]

/-- The parts of the requests sent that are not as wanted, by name. -/
def wrongParts (client : Client) (w : World) : List String :=
  (w.asked.toList.map fun
    | .send _ r => ((parts client r).zip (wantedParts client)).filterMap fun ((name, got), want) => if got == want then none else some name
    | _ => []).flatten

/-- Each script in the pure world and in `IO`, which must ask alike, and what its requests hold. -/
def scripts (client : Client) (all : List Script) (act : {m : Type → Type} → [Monad m] → Outside m → Float → m String) : IO Checks := do
  let mut c : Checks := {}
  for script in all do
    let (result, after) := script.world.play (act fakeOutside script.ends)
    let said := match result with
      | .ok said => said
      | .error e => s!"stopped: {e}"
    c := c.check (said == script.said && after.lines == script.asked) s!"{script.name}: {said}, {after.lines}"
    c := c.check (wrongParts client after).isEmpty s!"{script.name}: a request is wrong in {wrongParts client after}"
    let (world, clock, outside) ← script.world.inIO
    let said ← try act (outside clock) script.ends catch e => pure s!"stopped: {e}"
    let lines := (← world.get).lines
    c := c.check (said == script.said && lines == script.asked) s!"{script.name}, in IO: {said}, {lines}"
  return c

def sourceLoops : IO Checks := scripts .sources sourceScripts fun o ends => return ending (← oneSource o ends)

def claudeLoops : IO Checks := scripts .claude claudeScripts fun o ends => do
  let (result, took) ← oneCall o ends
  return s!"{ending result} in {took.pyRepr}"

/-! ### The fake world's own rules -/

/-- An attempt of a client with this limit, on a clock that reads `time`: how it ended, and the time after it. -/
def attempt (client : Client) (answer : Answer) (limit : Limit := ⟨1000.5, 20, false⟩) (request : Limit → Request := sourceRequest)
    (time : Float := 1000.5) : String :=
  let (result, after) := ({ time, answers := [answer] } : World).play do
    let send ← (fakeOutside).connect client
    return (← send (request limit)).outcome
  match result with
  | .ok (.ok reply) => s!"{reply.status} {display reply.body} at {after.time.pyRepr}"
  | .ok (.error failure) => s!"{failure.kind client} at {after.time.pyRepr}"
  | .error e => s!"stopped: {e}"

def cookie (name : String) : Cookie := { name, domain := "e.org", path := "/", secure := true, expires := none }

/-- What each attempt's client holds after it, when the sources' client and one of Claude take turns, and which
cookie values are known in the end. -/
def cookies (turns : List (Client × Answer)) : List (List String) × Option (List String) :=
  let (result, _) := ({ answers := turns.map (·.2) } : World).play do
    let o := fakeOutside
    let (sources, claude) := (← o.connect .sources, ← o.connect .claude)
    let mut held := []
    for (client, _) in turns do
      let send := if client == .sources then sources else claude
      held := held ++ [(← send (sourceRequest ⟨1000.5, 20, false⟩)).cookies.map (·.name)]
    return (held, (← o.cookieValues).map (·.map (·.reveal)))
  match result with
  | .ok found => found
  | .error _ => ([], none)

def fakeRules : Checks := Id.run do
  let unprepared := "without a prepared request there is no reply and no cookie, and Claude's is always prepared"
  let unsaid := "a cookie came, and the script does not say which values it had"
  let mut c : Checks := {}
  let cut : Limit := ⟨1000.5, 20, true⟩
  for (what, got, want) in [
      ("a reply in time", attempt .sources (.ok "x" (took := 19.5)), "200 x at 1020.0"),
      ("a source's reply at the limit is a time-out", attempt .sources (.ok "x" (took := 20)), "timeout at 1020.5"),
      ("a late one is a time-out, and has taken all its time", attempt .sources (.ok "x" (took := 60)) cut, "out_of_time at 1060.5"),
      ("the end is the start and the limit, added: 1024.4",
        attempt .sources (.ok "x" (took := 20)) ⟨1004.4, 20, false⟩ (time := 1004.4), "timeout at 1024.4"),
      ("where the same sum less the start is under 20",
        attempt .sources (.ok "x" (took := 20)) ⟨1004.1, 20, false⟩ (time := 1004.1), "timeout at 1024.1"),
      ("the reply comes at the start and what it took, added",
        attempt .sources (.ok "x" (took := 19.999999999999996)), "timeout at 1020.5"),
      ("Claude's late reply is a reply", attempt .claude (.ok "x" (took := 60)) (request := claudeRequest), "200 x at 1060.5"),
      ("a time-out of the script", attempt .sources (.failed .timeout 20) cut, "out_of_time at 1020.5"),
      ("a time-out of Claude", attempt .claude (.failed .timeout 20) cut claudeRequest, "timeout at 1020.5"),
      ("another failure stays what it is, however late", attempt .sources (.failed .connect 60) cut, "connect at 1060.5"),
      ("a source's reply of 400 or more has no body", attempt .sources (.ok "x" 400), "400  at 1000.5"),
      ("and one below has", attempt .sources (.ok "x" 399), "399 x at 1000.5"),
      ("as has Claude's", attempt .claude (.ok "x" 500) (request := claudeRequest), "500 x at 1000.5"),
      ("a limit from a clock that started earlier", attempt .sources (.ok "x") ⟨0, 20, false⟩, "timeout at 1000.5"),
      ("a limit from one that is ahead", attempt .sources (.ok "x") ⟨1001, 20, false⟩, "stopped: an attempt that begins before its limit"),
      ("a request that cannot be prepared",
        attempt .sources (.ok "x") (request := fun limit => { sourceRequest limit with url := .error .address }), "address at 1000.5"),
      ("but none of Claude's",
        attempt .claude (.ok "x") (request := fun limit => { claudeRequest limit with url := .error .address }),
        "stopped: Claude's client prepares every request"),
      ("a key that cannot be sent", attempt .sources { Answer.failed .broken with prepared := false }, "broken at 1000.5"),
      ("no reply without a request", attempt .sources { Answer.ok "x" with prepared := false },
        s!"stopped: {unprepared}"),
      ("nor a cookie", attempt .sources { Answer.failed .broken with prepared := false, cookies := some [cookie "a"] },
        s!"stopped: {unprepared}"),
      ("nor a cookie's value", attempt .sources { Answer.failed .broken with prepared := false, cookieValues := .lost },
        s!"stopped: {unprepared}"),
      ("nor a request of Claude's", attempt .claude { Answer.failed .broken with prepared := false } (request := claudeRequest),
        s!"stopped: {unprepared}"),
      ("Claude's attempts know nothing of the run's time", attempt .claude (.failed .outOfTime 20) cut claudeRequest,
        "stopped: the run's time is not used up: it did not set this limit"),
      ("nor does a source's whose own timeout is the limit", attempt .sources (.failed .outOfTime 20),
        "stopped: the run's time is not used up: it did not set this limit"),
      ("but one that was cut does", attempt .sources (.failed .outOfTime 20) cut, "out_of_time at 1020.5"),
      ("time does not go backwards", attempt .sources (.ok "x" (took := -5)), "stopped: no attempt takes -5.0 seconds"),
      ("nor on without end", attempt .claude (.failed .timeout (1 / 0)) (request := claudeRequest), "stopped: no attempt takes inf seconds"),
      ("no limit is shorter than a second", attempt .sources (.ok "x") ⟨1000.5, 0.5, true⟩,
        "stopped: no attempt has a limit of 0.5 seconds from 1000.5"),
      ("nor of no number", attempt .claude (.ok "x") ⟨1000.5, 0 / 0, true⟩ claudeRequest,
        "stopped: no attempt has a limit of nan seconds from 1000.5"),
      ("nor does it start at none", attempt .sources (.ok "x") ⟨-1 / 0, 20, false⟩,
        "stopped: no attempt has a limit of 20.0 seconds from -inf"),
      ("a limit that is ahead, on an address that cannot be prepared",
        attempt .sources (.ok "x") ⟨1001, 20, false⟩ (fun limit => { sourceRequest limit with url := .error .address }),
        "stopped: an attempt that begins before its limit"),
      ("a cookie whose values nobody said", attempt .sources (.ok "x" 200 [("Set-Cookie", "sid=made-up-1")]), s!"stopped: {unsaid}"),
      ("on a redirect too", attempt .sources { Answer.failed .broken with cookies := some [cookie "a"] }, s!"stopped: {unsaid}"),
      ("there may be none", attempt .claude { Answer.ok "x" 200 [("Set-Cookie", "sid=")] with cookieValues := .kept [] } (request := claudeRequest),
        "200 x at 1000.5")] do
    c := c.check (got == want) s!"{what}: {got}, not {want}"
  -- A script that has run out, and numbers and times that no clock gives.
  let run (w : World) (act : Play Unit) : Option String := match (w.play act).1 with
    | .ok _ => none
    | .error e => some e
  let send : Play Unit := do discard <| (← (fakeOutside).connect .sources) (sourceRequest ⟨1000.5, 20, false⟩)
  let check : Play Unit := do discard (fakeClock.check .matchCheck)
  let empty : World := { readings := some [] }
  for (w, act, want) in ([
      (empty, send, "no answer left for https://e.org/x?q=1"), (empty, do discard fakeClock.wallClock, "no wall clock left"),
      (empty, do discard fakeClock.jitter, "no random number left"), (empty, check, "no reading left for match.check"),
      ({ readings := some [100, 99] }, do check; check, "no clock goes from 100.0 to 99.0"),
      ({ readings := some [100, 101] }, do check; fakeClock.sleep 2; check, "no clock goes from 102.0 to 101.0"),
      ({ readings := some [0 / 0] }, check, "no clock goes from nan to nan"),
      ({ readings := some [100, 1 / 0] }, do check; check, "no clock goes from 100.0 to inf"),
      ({}, fakeClock.sleep (-10), "no wait takes -10.0 seconds"), ({}, fakeClock.sleep (0 / 0), "no wait takes nan seconds"),
      ({}, fakeClock.sleep (1 / 0), "no wait takes inf seconds"), ({ wallClocks := [0 / 0] }, do discard fakeClock.wallClock, "no wall clock reads nan"),
      ({ jitters := [1] }, do discard fakeClock.jitter, "no random number is 1.0"),
      ({ jitters := [-0.5] }, do discard fakeClock.jitter, "no random number is -0.5")] : List (World × Play Unit × String)) do
    let got := run w act
    c := c.check (got == some want) s!"{got}, not {want}"
  c := c.check ((({ readings := some [100, 101] } : World).play fakeClock.now).1.toOption == some 100) "the world begins at its first reading"
  -- What an exchange has besides its outcome.
  let request := { sourceRequest ⟨1000.5, 20, false⟩ with url := .error .broken }
  let prepared (answer : Answer) (request : Request := sourceRequest ⟨1000.5, 20, false⟩) : Option (Option (Bool × Int)) :=
    match (({ answers := [answer] } : World).play do (← (fakeOutside).connect .sources) request).1 with
    | .ok exchange => some (exchange.prepared.map fun p => (p.cookie, p.second))
    | .error _ => none
  c := c.check (prepared { Answer.failed .connect with cookie := true, second := 7 } == some (some (true, 7))) "a failed attempt was prepared"
  c := c.check (prepared { Answer.failed .broken with prepared := false } == some none && prepared (.ok "x") request == some none)
    "a request that was not prepared"
  -- Cookies: each client's own, and the values of all.
  let sets (names : List String) (cookieValues : CookieValues) : Answer :=
    { Answer.failed .broken with cookies := some (names.map cookie), cookieValues }
  let quiet : Answer := .ok "x"
  let taken := cookies [(.sources, sets ["a", "b"] (.kept ["one"])), (.claude, quiet), (.claude, sets ["c"] (.kept ["two", "three"])),
    (.sources, quiet), (.claude, quiet), (.sources, sets [] (.kept []))]
  c := c.check (taken == ([["a", "b"], [], ["c"], ["a", "b"], ["c"], []], some ["one", "two", "three"]))
    s!"each client's cookies, and the values of all, failed attempts too: {taken}"
  let lost := cookies [(.sources, sets ["a"] .lost), (.sources, sets [] (.kept ["one"])), (.claude, sets ["c"] (.kept ["two"]))]
  c := c.check (lost == ([["a"], [], ["c"]], none)) s!"a value that is lost stays lost, whoever comes after: {lost}"
  -- A reply that repeats its cookie's value in another header, which `Headers.of` leaves there: the value is known as
  -- soon as the reply is.
  let repeated := { Answer.ok "x" 200 [("Set-Cookie", "sid=made-up-1"), ("X-Echo", "made-up-1")] with cookieValues := .kept ["made-up-1"] }
  let (found, after) := ({ answers := [repeated, sets [] (.kept ["made-up-2"])] } : World).play do
    let o := fakeOutside
    let send ← o.connect .sources
    let reply := (← send (sourceRequest ⟨1000.5, 20, false⟩)).outcome.toOption
    let first ← o.cookieValues
    discard <| send (sourceRequest ⟨1000.5, 20, false⟩)
    return (reply.map (·.headers.pairs), [first, ← o.cookieValues].map (·.map (·.map (·.reveal))))
  c := c.check (found.toOption == some (some [("set-cookie", "<removed>"), ("x-echo", "made-up-1")],
    [some ["made-up-1"], some ["made-up-1", "made-up-2"]])) "a value repeated in another header, and one of a failed attempt"
  c := c.check (after.lines.filter (·.startsWith "cookie") == ["cookie values", "cookie values"] && after.lines.getLast? == some "cookie values")
    s!"questions for the cookie values: {after.lines}"
  return c

/-- The same run on a world in `IO`, whose outside counts on another clock than the world's own: one that starts
at 0, as a recorder's does. -/
def inIO : IO Checks := do
  let script : World := { answers := [.ok "" 503 (took := 1), .ok "late" (took := 60), .ok "body"] }
  let (world, clock, outside) ← script.inIO
  let elapsed : Clock IO := { clock with check := fun which => return (← clock.check which) - 1000.5, now := return (← clock.now) - 1000.5 }
  let result ← oneSource (outside elapsed) 10
  let lines := (← world.get).lines
  let mut c : Checks := {}
  c := c.check (ending result == "out_of_time" && lines == ["client for sources", "http.attempt url=https://e.org/x",
      "0: GET https://e.org/x?q=1 from 0.0 for 10.0 (cut)", "http.wait url=https://e.org/x wait=0.0", "wait 0.0",
      "http.attempt url=https://e.org/x", "0: GET https://e.org/x?q=1 from 1.0 for 9.0 (cut)"] && (← world.get).time == 1061.5)
    s!"a run on a clock that starts at 0: {ending result}, {lines}, the world at {(← world.get).time}"
  -- The limit is from the world's clock, the attempt on the other.
  let (_, clock, outside) ← script.inIO
  let o := outside { clock with now := return (← clock.now) - 1000.5 }
  let stopped ← try discard (oneSource o 1100); pure "" catch e => pure (toString e)
  c := c.check (stopped == "an attempt that begins before its limit") s!"two clocks in one run: {stopped}"
  return c

/-! ### Secrets and credentials -/

-- No message can be made of a secret, nor of what can hold one or a reply, by an oversight.
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Secret
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Secret
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth BEq Secret
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Keys
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Keys
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Headers
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Headers
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Reply
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Reply
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Exchange
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Exchange
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth Repr Request
/-- error: failed to synthesize -/
#guard_msgs (substring := true) in
#synth ToString Request
/-- error: Field `value` from structure `News.Net.Secret` is private -/
#guard_msgs (substring := true) in
example (s : Secret) : String := s.value

example : ∀ c : Credential, c ∈ Credential.all := by intro c; cases c <;> decide

/-- The six variables are looked up by name, each once. (`Keys.read` asks the environment; no test does, since
it would be this machine's.) -/
def credentials : Checks := Id.run do
  let look (name : String) : StateM (List String) (Option String) := do
    modify (· ++ [name])
    return if name == "ZULIP_EMAIL" then some " " else if name == "GITHUB_TOKEN" then some "made up" else none
  let (keys, asked) := (Keys.readWith look).run []
  let mut c : Checks := {}
  c := c.check (asked == Credential.all.map (·.variable) && asked.eraseDups.length == 6) s!"the variables looked up: {asked}"
  c := c.check (Credential.all.map (fun credential => (keys.value credential).map (·.reveal)) ==
    [none, none, none, some " ", none, some "made up"]) "their values"
  c := c.check (Credential.all.map keys.state == [.absent, .absent, .absent, .blank, .absent, .set]) "their states"
  return c

/-! ### The machine's clock -/

def rounding : Checks := Id.run do
  let mut c : Checks := {}
  -- The first double after 0.043 times 1000 is 43.0, which would be too short.
  let above := Float.ofBits 0x3fa604189374bc6b
  for (seconds, want) in ([(0.0, some 0), (-0.0, some 0), (0.0001, some 1), (0.001, some 1), (0.0010001, some 2), (0.043, some 43),
      (above, some 44), (0.4375, some 438), (0.43701, some 438), (1, some 1000), (2, some 2000), (59.9999, some 60000), (60, some 60000),
      (4294967.295, some 4294967295),
      (4294967.296, none), (-0.001, none), (-1, none), (0 / 0, none), (1 / 0, none), (-1 / 0, none)] : List (Float × Option UInt32)) do
    c := c.check (milliseconds seconds == want) s!"{seconds.pyRepr} s are {milliseconds seconds} ms, not {want}"
  -- Never shorter than asked, and at most one too many: from a thousandth of a second to a minute, and the doubles beside each.
  let mut wrong : List Float := []
  for n in [1:60001] do
    let x := n.toFloat / 1000
    for seconds in [Float.ofBits (x.toBits - 1), x, Float.ofBits (x.toBits + 1)] do
      let fits := (milliseconds seconds).any fun ms => seconds ≤ ms.toFloat / 1000 && (ms.toNat - 2).toFloat / 1000 < seconds
      if !fits then wrong := seconds :: wrong
  c := c.check wrong.isEmpty s!"too short, or longer than needed: {(wrong.take 5).map (·.pyRepr)}"
  let bytes (first rest : UInt8) : ByteArray := ⟨#[first, rest, rest, rest, rest, rest, rest, rest]⟩
  for (given, want) in [(bytes 0 0, 0.0), (bytes 0x80 0, 0.5), (bytes 0xFF 0xFF, 1 - 1 / 9007199254740992), (bytes 0x40 0, 0.25),
      (⟨#[0, 0, 0, 0, 0, 0, 0x08, 0]⟩, 1 / 9007199254740992), (⟨#[0, 0, 0, 0, 0, 0, 0x07, 0xFF]⟩, 0),
      (⟨#[0x01, 0x23, 0x45, 0x67, 0x89, 0xAB, 0xCD, 0xEF]⟩, 0.004444444444444362)] do
    c := c.check (fraction given == want) s!"{given} give {(fraction given).pyRepr}, not {want.pyRepr}"
  return c

/-- Only what holds however slow the machine is: the readings of `check` and `now` go forward in turn, and a wait
is not shorter than asked. -/
def realClock : IO Checks := do
  let clock := Clock.real
  let mut c : Checks := {}
  let mut last ← clock.now
  let first := last
  for n in [0:100] do
    let next ← if n % 2 == 0 then clock.check .matchCheck else clock.now
    c := c.check (last ≤ next) s!"the clock went from {last} to {next}"
    last := next
  let monotonic := (← IO.monoNanosNow).toFloat / 1e9
  c := c.check (first ≤ monotonic && monotonic - first < 600) s!"{first} is not of the monotonic clock, which reads {monotonic}"
  for seconds in [0.0, 0.0012, 0.0207] do
    let start ← clock.now
    clock.sleep seconds
    let took := (← clock.now) - start
    c := c.check (seconds ≤ took) s!"a wait of {seconds.pyRepr} s took {took.pyRepr} s"
  for (name, seconds) in [("-1", -1.0), ("NaN", 0 / 0), ("infinity", 1 / 0), ("50 days", 4320000)] do
    let refused ← try clock.sleep seconds; pure false catch _ => pure true
    c := c.check refused s!"a wait of {name}"
  -- Of the wall clock only that it is one, in seconds: after this was written, and less than a century later.
  let wall ← clock.wallClock
  c := c.check (1.79e9 < wall && wall < 5e9) s!"the wall clock reads {wall}"
  let numbers ← (List.range 200).mapM fun _ => clock.jitter
  c := c.check (numbers.all (fun x => 0 ≤ x && x < 1) && numbers.any (· < 0.5) && numbers.any (0.5 ≤ ·) && numbers.eraseDups.length > 190)
    "random numbers from 0 up to 1"
  return c

def reports (root : System.FilePath) : Reports := [
  do
    let (counts, checks) := golden (← readGolden root "net.txt")
    return (s!"transport and clock (golden from Python: {counts})", checks),
  do return ("rows of transport and clock no golden may have", rowTests),
  do return ("words for failures", failureTables),
  do return ("a header by its name", headerLookup),
  do return ("a source's requests on the fake world", ← sourceLoops),
  do return ("calls of Claude on the fake world", ← claudeLoops),
  do return ("the fake world's own rules", fakeRules),
  do return ("the fake world on another clock", ← inIO),
  do return ("credentials by name", credentials),
  do return ("milliseconds and random numbers", rounding),
  do return ("the machine's clock", ← realClock),
]

end NewsTest.Net

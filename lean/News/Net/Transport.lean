/-
Requests, replies and failures (D69), and the one function type behind which `curl`, a replay, a recorder and
a test each stand.

One call is one attempt: a source's redirects are followed inside it, Claude's are not (D74), and trying again
is the caller's. An attempt that fails is a value. An exception of the monad is a stop: the run is over, as
when a replay meets a difference, and nothing on the way may take it for a failed request. (Python needs a
`BaseException` for that.) What asks the outside is therefore written for any monad, `{m} [Monad m]`, where it
can neither catch one nor read a file, a key or the machine's clock.

No type here that can hold a reply or a secret has a `Repr` or a `ToString`.
-/
import News.Net.Secret
import News.Net.Time

namespace News.Net

open News.Json

/-- Who sends: the sources, all through one client, or a step of the run that asks Claude. -/
inductive Client where
  | sources | claude
  deriving DecidableEq, Repr

/-! ### Failures -/

/-- How an attempt fails. Python sorts the exceptions of its libraries into these (`failure_kind` in
`news/net.py`, `_claude_failure` in `news/record.py`); in Lean each way `curl` can end gets one (3d). -/
inductive Failure where
  /-- No address for the host, no connection, no TLS. -/
  | connect
  /-- The attempt's own time was up. -/
  | timeout
  /-- The time left before the deadline was up. Only an attempt of a source says so. -/
  | outOfTime
  /-- The connection was lost, the reply was cut short or cannot be decoded, or a header cannot be sent. -/
  | broken
  /-- Too many redirects. -/
  | redirects
  /-- Nothing can be sent to that address. -/
  | address
  /-- The reply holds more than either program reads (`REPLY_LIMIT` in `news/net.py`, D74). -/
  | tooLarge
  /-- A fault in the attempt itself. -/
  | unexpected
  deriving DecidableEq, Repr

/-- The `kind` a recording gives a failure: one of `SOURCE_FAILURES`, or one of `CLAUDE_FAILURES`. -/
def Failure.kind : Client → Failure → String
  | .sources, .connect | .claude, .connect => "connect"
  | .sources, .timeout | .claude, .timeout | .claude, .outOfTime => "timeout"
  | .sources, .redirects | .claude, .redirects => "redirects"
  | .sources, .outOfTime => "out_of_time"
  | .sources, .tooLarge | .claude, .tooLarge => "too_large"
  | .sources, .broken => "broken"
  | .sources, .address => "address"
  | .sources, .unexpected => "unexpected"
  | .claude, .broken | .claude, .address | .claude, .unexpected => "protocol"

/-- The failure a recorded `kind` stands for, whatever the limit was; `protocol` is `broken`. `none` for a kind
this client does not have. -/
def Failure.ofKind? (client : Client) (kind : String) : Option Failure :=
  [.connect, .timeout, .outOfTime, .broken, .redirects, .address, .tooLarge, .unexpected].find? (·.kind client == kind)

/-- What a real attempt fails with when its time is up. For a source, a limit that was cut means that the
run's time is used up; an attempt for Claude says `timeout`, and its caller looks at `cut`. -/
def Limit.timedOut (limit : Limit) : Client → Failure
  | .sources => if limit.cut then .outOfTime else .timeout
  | .claude => .timeout

/-! ### Requests -/

/-- The headers a caller gives a request: those a recording can keep. There is no place for another,
`authorization` and `cookie` among them: those, and what else a request needs, the transport adds. -/
structure RequestHeaders where
  accept : String
  anthropicBeta : Option String := none
  anthropicVersion : Option String := none
  contentType : Option String := none
  ifModifiedSince : Option String := none
  ifNoneMatch : Option String := none
  userAgent : Option String := none
  githubVersion : Option String := none

/-- Those a recording keeps and a replay compares, sorted by name (`SOURCE_HEADERS`, `CLAUDE_HEADERS`): a
source's `user-agent` is one of them, and Claude's is not. -/
def RequestHeaders.kept (h : RequestHeaders) (client : Client) : List (String × String) :=
  let known := match client with
    | .sources => [("accept", some h.accept), ("content-type", h.contentType),
        ("if-modified-since", h.ifModifiedSince), ("if-none-match", h.ifNoneMatch), ("user-agent", h.userAgent),
        ("x-github-api-version", h.githubVersion)]
    | .claude => [("accept", some h.accept), ("anthropic-beta", h.anthropicBeta),
        ("anthropic-version", h.anthropicVersion), ("content-type", h.contentType)]
  known.filterMap fun (name, value) => value.map (name, ·)

inductive Method where
  | get
  | post (body : ByteArray)

/-- One attempt. -/
structure Request where
  method : Method := .get
  /-- The address asked for, with its parameters and without a user part: what a recording shows of a request
  that could not be prepared. It can hold half a surrogate pair. -/
  asked : Decoded
  /-- The address as Python sends it; or, when Python cannot prepare such a request, what the attempt then
  fails with. (Only a source's request can be one: Claude's client prepares every request.) -/
  url : Except Failure String
  headers : RequestHeaders
  /-- Whose key goes with it, if there is one. The transport finds the key, and knows where it may go. -/
  signIn : Option Account := none
  limit : Limit

/-! ### Replies -/

/-- What stands in the place of a cookie's value (`COOKIE_PLACEHOLDER`). -/
def cookiePlaceholder : String := "<removed>"

/-- The headers of a reply, each name once. `Headers.of` makes them. -/
structure Headers where
  private mk ::
  pairs : List (String × String)

/-- Headers as Python's code sees them: names in lower case, the values of a repeated one joined with `, ` at
the place of the first; and no cookie, since one `<removed>` stands for all values of `set-cookie`. -/
def Headers.of (raw : List (String × String)) : Headers :=
  let add (pairs : List (String × String)) : String × String → List (String × String)
    | (name, value) =>
      let name := Unicode.lower name
      match pairs.lookup name with
      | none => pairs ++ [(name, value)]
      | some before => pairs.map fun (n, v) => (n, if n == name then before ++ ", " ++ value else v)
  ⟨(raw.foldl add []).map fun (n, v) => (n, if n == "set-cookie" then cookiePlaceholder else v)⟩

/-- A header by its name in lower case. -/
def Headers.get? (headers : Headers) (name : String) : Option String := headers.pairs.lookup name

/-- A reply, after its redirects. -/
structure Reply where
  status : Nat
  /-- The final address, without a user part. -/
  url : String
  headers : Headers
  /-- The body, decompressed. That of a source's reply of 400 or more is not read, and is empty here. -/
  body : ByteArray

/-- A cookie a client holds, as Python's jar has it, but without its value. -/
structure Cookie where
  name : String
  domain : String
  path : String
  secure : Bool
  /-- Seconds since the epoch; `none` for a cookie that lasts as long as the run. -/
  expires : Option Int
  deriving DecidableEq

/-- The first hop of an attempt as it was prepared, whether or not it then went out. -/
structure Prepared where
  /-- Whether a cookie goes with it. -/
  cookie : Bool
  /-- The second by which the client judged which cookies had expired (`cookie_clock`): of the machine's own
  clock, which the transport reads itself, and not of the run's `wallClock`. -/
  second : Int

/-- What came of an attempt. Its caller needs only the `outcome`; a recording needs the rest, also when the
attempt failed. -/
structure Exchange where
  outcome : Except Failure Reply
  /-- `none` only for a source's request that could not be prepared: for its address, a header or a key. -/
  prepared : Option Prepared
  /-- All cookies the client holds after the attempt, in any order. -/
  cookies : List Cookie

/-- Send this request, and get what came of it. -/
abbrev Transport (m : Type → Type) := Request → m Exchange

/-- What a run has of the world outside. -/
structure Outside (m : Type → Type) where
  clock : Clock m
  /-- A new client, without cookies. The sources share one for the whole run; to Claude there is one for each
  route of each step. -/
  connect : Client → m (Transport m)
  /-- Which credentials there are. -/
  keys : Credential → KeyState
  /-- Every cookie value Python would look for in what the run writes: of every reply so far, on every hop and
  in failed attempts too. They are here before the call that met them returns. `none` once one may be missing,
  for the rest of the run: then nothing may be shown or published (5j). -/
  cookieValues : m (Option (List Secret))

end News.Net

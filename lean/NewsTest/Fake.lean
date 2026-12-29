/-
A world for the tests of whatever asks the outside (D69). It answers from a script, in a pure monad, and keeps
what it was asked, in order. A script that has run out, or that no run could follow, is an error and never a
guess. Its own rules are tested in `NewsTest/Net.lean`.
-/
import News.Net.Transport
import News.Json.Float

namespace NewsTest

open News News.Net News.Json News.Text

/-- What a script says of the values of the cookies that an attempt's replies set, on any hop. -/
inductive CookieValues where
  /-- Nothing, which is right only when no cookie came. -/
  | unsaid
  /-- These, and there may be none. -/
  | kept (values : List String)
  /-- They could not be kept. -/
  | lost

/-- What an attempt meets. It is a real attempt in this: a reply to a source that comes at the end of the
attempt's limit or later is a time-out (`Limit.timedOut`), though it takes all its time, which can be more than
the limit; so is a `timeout` of the script; and a source's reply of 400 or more has no body. -/
structure Answer where
  outcome : Except Failure Reply
  /-- The seconds it takes. -/
  took : Float := 0
  /-- A script with a cookie has to say this: a real transport keeps the values before `Headers.of` drops them. -/
  cookieValues : CookieValues := .unsaid
  /-- The client's cookies after it; `none` when they stay as they were. -/
  cookies : Option (List Cookie) := none
  /-- False for a source's request whose key cannot be put in a header. -/
  prepared : Bool := true
  /-- Of the first hop: whether a cookie goes with it, and the second its cookies were judged by. -/
  cookie : Bool := false
  second : Int := 0

/-- A reply. -/
def Answer.ok (body : String) (status : Nat := 200) (headers : List (String × String) := []) (took : Float := 0) : Answer :=
  { outcome := .ok { status, url := "https://e.org/", headers := .of headers, body := body.toUTF8 }, took }

def Answer.failed (failure : Failure) (took : Float := 0) : Answer := { outcome := .error failure, took }

/-- A number of seconds something can take. (NaN is not.) -/
def isSpan (seconds : Float) : Bool := 0 ≤ seconds && seconds.isFinite

/-- Why no attempt of this client under this limit could be so, if none could. -/
def Answer.fault? (answer : Answer) (client : Client) (limit : Limit) : Option String :=
  let said := !(answer.cookieValues matches .unsaid)
  let cookie := answer.cookies.isSome || match answer.outcome with
    | .ok reply => (reply.headers.get? "set-cookie").isSome
    | .error _ => false
  if !isSpan answer.took then some s!"no attempt takes {answer.took.pyRepr} seconds"
  else if !answer.prepared && (client == .claude || answer.outcome.isOk || cookie || said) then
    some "without a prepared request there is no reply and no cookie, and Claude's is always prepared"
  else if cookie && !said then some "a cookie came, and the script does not say which values it had"
  else if answer.outcome matches .error .outOfTime && limit.timedOut client != .outOfTime then
    some "the run's time is not used up: it did not set this limit"
  else none

/-- What the world was asked. `client` counts the clients from 0, in the order they were made. -/
inductive Asked where
  | check (which : Check)
  | now
  | sleep (seconds : Float)
  | wallClock
  | jitter
  | cookieValues
  | connect (client : Client)
  | send (client : Nat) (request : Request)

structure World where
  /-- The time at each check, in order; `none` for a clock that moves only by waits and by what attempts take.
  A reading can be later than those would make it, and not earlier. -/
  readings : Option (List Float) := none
  /-- The time at the start: the first reading, or else one that is not 0, so that a time counted from another
  start is seen. -/
  time : Float := match readings with
    | some (first :: _) => first
    | _ => 1000.5
  answers : List Answer := []
  wallClocks : List Float := []
  jitters : List Float := []
  /-- The cookies each client holds. -/
  jars : Array (List Cookie) := #[]
  cookieValues : Option (List Secret) := some []
  asked : Array Asked := #[]
  /-- Whether an attempt reads the clock for itself, which is no question of the caller's (`World.inIO`). -/
  inside : Bool := false

/-- What asks a world: an error is the script's fault, or a stop. -/
abbrev Play := ExceptT String (StateM World)

/-- What the act gives, and the world after it. -/
def World.play {α : Type} (w : World) (act : Play α) : Except String α × World := act.run.run w

def World.note (what : Asked) : Play Unit := modify fun w => { w with asked := w.asked.push what }

def fakeClock : Clock Play where
  check which := do
    World.note (.check which)
    match (← get).readings with
    | none => return (← get).time
    | some [] => throw s!"no reading left for {which.name}"
    | some (t :: rest) =>
      let before := (← get).time
      if !(before ≤ t && t.isFinite) then throw s!"no clock goes from {before.pyRepr} to {t.pyRepr}"
      modify fun w => { w with readings := some rest, time := t }
      return t
  now := do
    unless (← get).inside do World.note .now
    return (← get).time
  sleep seconds := do
    World.note (.sleep seconds)
    if !isSpan seconds then throw s!"no wait takes {seconds.pyRepr} seconds"
    modify fun w => { w with time := w.time + seconds }
  wallClock := do
    World.note .wallClock
    let x :: rest := (← get).wallClocks | throw "no wall clock left"
    if !x.isFinite then throw s!"no wall clock reads {x.pyRepr}"
    modify fun w => { w with wallClocks := rest }
    return x
  jitter := do
    World.note .jitter
    let x :: rest := (← get).jitters | throw "no random number left"
    if !(0 ≤ x && x < 1) then throw s!"no random number is {x.pyRepr}"
    modify fun w => { w with jitters := rest }
    return x

def fakeConnect (client : Client) : Play Nat := do
  World.note (.connect client)
  let n := (← get).jars.size
  modify fun w => { w with jars := w.jars.push [] }
  return n

/-- An attempt of client `n` that begins at `t`, on the clock the run has: its limit must count on the same one,
and be one that `Deadline.limitAt` can give. A request that cannot be prepared takes no answer from the script. -/
def fakeSend (client : Client) (n : Nat) (t : Float) : Transport Play := fun request => do
  World.note (.send n request)
  let limit := request.limit
  if !(limit.started.isFinite && limit.seconds.isFinite && limit.seconds ≥ minAttempt) then
    throw s!"no attempt has a limit of {limit.seconds.pyRepr} seconds from {limit.started.pyRepr}"
  if limit.started > t then throw "an attempt that begins before its limit"
  let held := (← get).jars[n]?.getD []
  if let .error failure := request.url then
    if client == .claude then throw "Claude's client prepares every request"
    return { outcome := .error failure, prepared := none, cookies := held }
  let answer :: rest := (← get).answers | throw s!"no answer left for {writable request.asked}"
  if let some fault := answer.fault? client limit then throw fault
  -- In Python's steps: `t + took - started` can be another double, and then another decision.
  let late := client == .sources && t + answer.took ≥ limit.started + limit.seconds
  let outcome := match answer.outcome with
    | .ok reply =>
      if late then .error (limit.timedOut client)
      else .ok (if client == .sources && reply.status ≥ 400 then { reply with body := .empty } else reply)
    | .error .timeout => .error (limit.timedOut client)
    | .error failure => .error failure
  let cookies := answer.cookies.getD held
  let values := match answer.cookieValues with
    | .unsaid => some []
    | .kept values => some (values.map Secret.ofText)
    | .lost => none
  modify fun w => { w with
    answers := rest, time := w.time + answer.took, jars := w.jars.setIfInBounds n cookies
    cookieValues := do return (← w.cookieValues) ++ (← values) }
  let prepared := if answer.prepared then some { cookie := answer.cookie, second := answer.second } else none
  return { outcome, prepared, cookies }

def fakeOutside (keys : Credential → KeyState := fun _ => .absent) : Outside Play where
  clock := fakeClock
  connect client := do
    let n ← fakeConnect client
    return fun request => do fakeSend client n (← get).time request
  keys := keys
  cookieValues := do
    World.note .cookieValues
    return (← get).cookieValues

/-- A world for tests that need `IO`: its clock, and the rest of it built on the clock it is given, as in the
program, where a recorder's clock can stand between the two. An error is thrown. -/
def World.inIO (w : World) (keys : Credential → KeyState := fun _ => .absent) :
    IO (IO.Ref World × Clock IO × (Clock IO → Outside IO)) := do
  let ref ← IO.mkRef w
  let run {α : Type} (act : Play α) : IO α := do
    let (result, after) := (← ref.get).play act
    ref.set after
    IO.ofExcept result
  let clock : Clock IO := {
    check := (run <| fakeClock.check ·), now := run fakeClock.now, sleep := (run <| fakeClock.sleep ·)
    wallClock := run fakeClock.wallClock, jitter := run fakeClock.jitter }
  return (ref, clock, fun clock => {
    clock, keys, cookieValues := run (fakeOutside keys).cookieValues
    connect := fun client => do
      let n ← run (fakeConnect client)
      return fun request => do
        run (modify ({ · with inside := true }))
        let t ← clock.now
        run (modify ({ · with inside := false }))
        run (fakeSend client n t request) })

def Attr.line : Attr → String
  | .address url => writable url
  | .text s => s
  | .whole n => toString n
  | .seconds x => x.pyRepr

/-- One question on one line. Of a request it has the client, the method, the address asked for and the limit. -/
def Asked.line : Asked → String
  | .check which => " ".intercalate (which.name :: which.attrs.map fun (name, value) => s!"{name}={Attr.line value}")
  | .now => "now"
  | .sleep seconds => s!"wait {seconds.pyRepr}"
  | .wallClock => "wall clock"
  | .jitter => "jitter"
  | .cookieValues => "cookie values"
  | .connect .sources => "client for sources"
  | .connect .claude => "client for Claude"
  | .send n r =>
    let method := match r.method with | .get => "GET" | .post _ => "POST"
    let cut := if r.limit.cut then " (cut)" else ""
    s!"{n}: {method} {writable r.asked} from {r.limit.started.pyRepr} for {r.limit.seconds.pyRepr}{cut}"

/-- What the world was asked, a line each. -/
def World.lines (w : World) : List String := w.asked.toList.map Asked.line

end NewsTest

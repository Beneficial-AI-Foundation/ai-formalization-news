/-
The clock and the credentials of a real run (D69).
-/
import Std.Time.DateTime.Timestamp
import News.Net.Transport

namespace News.Net

/-- A wait in the whole milliseconds `IO.sleep` takes: never less than was asked, and at most one more than
needed. The product can round down to a number of milliseconds that is too short, so it is compared back.
`none` for what is no wait: a negative number, NaN, or more than `IO.sleep` can take, which is 49 days. -/
def milliseconds (seconds : Float) : Option UInt32 :=
  if 0 ≤ seconds && seconds ≤ 4294967.295 then
    let n := (seconds * 1000).ceil.toUInt32
    some (if n.toFloat / 1000 < seconds then n + 1 else n)
  else none

/-- A number from 0 up to 1, without 1, of 8 random bytes: their first 53 bits, all that a double holds, as
`random.random` makes it. -/
def fraction (bytes : ByteArray) : Float :=
  (bytes.foldl (fun n b => n * 256 + b.toUInt64) 0 >>> 11).toFloat / 9007199254740992

/-- The machine's clocks. `check` and `now` read the same one, which only goes forward. `sleep` throws for what
is no wait, as `time.sleep` raises. -/
def Clock.real : Clock IO :=
  let now : IO Float := return (← IO.monoNanosNow).toFloat / 1e9
  { check := fun _ => now
    now
    sleep := fun seconds => match milliseconds seconds with
      | some n => IO.sleep n
      | none => throw (IO.userError s!"no wait takes {seconds} seconds")
    wallClock := return Float.ofInt (← Std.Time.Timestamp.now).toNanosecondsSinceUnixEpoch.val / 1e9
    jitter := return fraction (← IO.getRandomBytes 8) }

/-- The credentials, each looked up once by the name of its variable. -/
def Keys.readWith {m : Type → Type} [Monad m] (look : String → m (Option String)) : m Keys := do
  let found ← Credential.all.mapM fun c => return (c, (← look c.variable).map Secret.ofText)
  return { value := fun c => (found.lookup c).join }

/-- The credentials of the environment. -/
def Keys.read : IO Keys := Keys.readWith (IO.getEnv ·)

end News.Net

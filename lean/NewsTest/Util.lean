/-
Helpers for the tests: files split into lines at `\n` bytes only, hex, a record of checks, and a module's
lines of the report.
-/
namespace NewsTest

/-- The lines of `bytes`, split at `\n` (byte 10) only, so a `\r` or a U+2028 stays inside its line;
a final `\n` ends the last line rather than starting an empty one, as the driver reads its input. -/
def splitLines (bytes : ByteArray) : Array ByteArray := Id.run do
  let mut out : Array ByteArray := #[]
  let mut start := 0
  for h : i in [0:bytes.size] do
    if bytes[i] == 10 then
      out := out.push (bytes.extract start i)
      start := i + 1
  if start < bytes.size then out := out.push (bytes.extract start bytes.size)
  return out

/-- The bytes of a hex text (two digits a byte), or `none`. -/
def unhex (s : String) : Option ByteArray := do
  let digit (c : Char) : Option Nat :=
    if '0' ≤ c && c ≤ '9' then some (c.toNat - 48)
    else if 'a' ≤ c && c ≤ 'f' then some (c.toNat - 87)
    else none
  let cs := s.toList.toArray
  if cs.size % 2 != 0 then none
  let mut out := ByteArray.emptyWithCapacity (cs.size / 2)
  for i in [0:cs.size / 2] do
    let hi ← digit cs[2 * i]!
    let lo ← digit cs[2 * i + 1]!
    out := out.push (hi * 16 + lo).toUInt8
  return out

/-- The text of ASCII or UTF-8 bytes, `?` marking any that are not UTF-8. -/
def display (b : ByteArray) : String :=
  match String.fromUTF8? b with
  | some s => if s.length > 160 then (s.take 160).toString ++ "…" else s
  | none => s!"<{b.size} bytes, not UTF-8>"

/-- A running record of checks: how many ran, and the failures, each with its message. -/
structure Checks where
  ran : Nat := 0
  failures : Array String := #[]

def Checks.check (c : Checks) (ok : Bool) (what : String) : Checks :=
  { ran := c.ran + 1, failures := if ok then c.failures else c.failures.push what }

def Checks.merge (a b : Checks) : Checks := { ran := a.ran + b.ran, failures := a.failures ++ b.failures }

/-- Read a file of the repository (`root` is its top folder). -/
def readRepo (root : System.FilePath) (path : String) : IO ByteArray :=
  IO.FS.readBinFile (root / path)

/-- Read a golden, by its name in `tests/fixtures/lean/`. -/
def readGolden (root : System.FilePath) (name : String) : IO ByteArray :=
  readRepo root s!"tests/fixtures/lean/{name}"

/-- The lines a module adds to the report of `lake test`, in order, each a name and its checks.
`NewsTest/Main.lean` joins the modules' lists (D66). Checks that take long must be a function of an
argument (`(_ : Unit)`), or the program works them out each time it starts, as a driver too. -/
abbrev Reports := List (IO (String × Checks))

end NewsTest

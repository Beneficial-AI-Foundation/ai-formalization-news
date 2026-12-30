/-
JSON as Python's `json.loads` reads it (D71), into a value as Python then holds it (`Loose`): the replies of the
sources and of Claude, `seen.json`, `http_cache.json` and the files of a recording.

The archive's reader (`News.Json.Read`) is strict. This one takes what Python takes: the last value of a
repeated key, half a surrogate pair, `NaN` and the infinities. What Python lets a caller choose by its hooks is
in `Rules`, and so is what sets the JSON reader of Pydantic apart, which reads the text the model wrote.

A caller of `json.loads` has to tell two failures apart: `tooDeep` is Python's `RecursionError`, and any other a
`ValueError`. The text the model wrote (`Rules.pydantic`) has one failure: Pydantic refuses it, whatever is wrong,
so there `tooDeep` is a refusal like the others and stops nothing. Python's words are in nothing that is
published. The rest of an error is for a log: its offset counts the bytes of the text in UTF-8, without a byte
order mark, and of two mistakes in one number Python may name the other.

There is no limit on the size of a reply; that is the transport's.
-/
import Std.Data.HashMap
import News.Json.Encoding
import News.Json.Loose

namespace News.Json

/-- What becomes of a number with many digits. A sign is no digit. -/
inductive LongWhole where
  /-- A whole number of more than 4,300 digits is refused, as Python's `int` refuses it. One with a fraction
  or an exponent is a double to Python, and may have any number of digits. -/
  | refuse
  /-- A whole number of more than 18 digits is a text, of any length: `parse_int=bounded_int` (`news/util.py`). -/
  | text
  /-- Any number with more than 4,300 digits before its point or exponent is refused, as Pydantic does. -/
  | refuseAny
  deriving Repr, BEq

/-- How deep Python's reader goes, the outermost array or object counted as 1. It stops when 10,000 steps of C
are used up, some of them by whoever calls it: 9,994 is what a source and a state file have, measured inside a
run (`python -m`). A reply of Claude has 9,989, and a fresh interpreter 9,997. Within a few levels of its limit
Python may still differ. -/
def pythonDepth : Nat := 9994

/-- What a caller asks of the reader. The defaults are plain `json.loads`. -/
structure Rules where
  longWhole : LongWhole := .refuse
  /-- Whether a key may be given twice in one object. The last value then stands in the first one's place. -/
  repeated : Bool := true
  /-- Whether `NaN`, `Infinity` and `-Infinity` are read. -/
  constants : Bool := true
  /-- Whether half a surrogate pair may stand in a text or a key, also in one that a later value replaces. -/
  halves : Bool := true
  /-- How deep arrays and objects may go; never more than `pythonDepth`, whatever is asked. -/
  maxDepth : Nat := pythonDepth
  /-- Whether an empty array or object may stand one level deeper, `pythonDepth` being the limit for it too. -/
  emptyDeeper : Bool := false
  deriving Repr, BEq

/-- `json.loads(content, parse_int=bounded_int)`: Hacker News and Hugging Face, whose long ids stay apart. -/
def Rules.bounded : Rules := { longWhole := .text }

/-- `_strict_json` of `news/record.py`: no key twice and no constant. For what describes a recording (`bundle.json`,
the events and the like; the state files in it are read by the defaults), for the bodies a replay compares, and
for `meta_total` of `news/build.py`. -/
def Rules.standard : Rules := { repeated := false, constants := false }

/-- `model_validate_json` of Pydantic, before any field is looked at: for the text the model wrote. Every error
means that the text is refused, `tooDeep` too: the reply that held it was read, and counts. -/
def Rules.pydantic : Rules := { longWhole := .refuseAny, halves := false, maxDepth := 200, emptyDeeper := true }

namespace Loads
open Read

/-- The first offset from `i` on that holds no digit, `stop` at the latest. -/
def digitsEnd (b : ByteArray) (i stop : Nat) : Nat :=
  if _ : i < stop then
    if isDigit (byteAt b i) then digitsEnd b (i + 1) stop else i
  else i
termination_by stop - i

/-- The number that `scanNumber` found from `i` to `j`. Its digits are counted before anything is copied, and none
from `j` on: more can follow, as in `01`, where the number is `0`. -/
def numberOf (rules : Rules) (b : ByteArray) (i j : Nat) : Except ReadError Loose := do
  let first := if byteAt b i == 45 then i + 1 else i
  let stop := min j b.size
  let point := digitsEnd b first stop  -- where the digits before a point or an exponent end
  let digits := point - first
  let whole := point == stop
  match rules.longWhole with
  | .refuse => if whole && digits > pythonDigits then throw (.longNumber i)
  | .text => if whole && digits > countDigits then return .str (.text (← slice b i j))
  | .refuseAny => if digits > pythonDigits then throw (.longNumber i)
  return .num (← slice b i j)

/-- The text whose opening quote is at `i`, and the offset after its closing one. -/
def textAt (rules : Rules) (b : ByteArray) (i : Nat) : Except ReadError (Decoded × Nat) := do
  let j ← scanText b (i + 1)
  let text := textOf b (i + 1) j
  if !rules.halves && text.hasSurrogate then throw (.half i)
  return (text, j + 1)

/-- The value at `i` that is no array and no object, and the offset just past it. -/
def scalar (rules : Rules) (b : ByteArray) (i : Nat) : Except ReadError (Loose × Nat) := do
  let c := byteAt b i
  let constant (word : String) : Except ReadError (Loose × Nat) :=
    if rules.constants then .ok (.num word, i + word.utf8ByteSize) else .error (.constant i)
  if c == 34 then
    let (text, j) ← textAt rules b i
    return (.str text, j)
  else if isDigit c || (c == 45 && !spelt b i "-Infinity") then
    let j ← scanNumber b i
    return (← numberOf rules b i j, j)
  else if spelt b i "true" then return (.bool true, i + 4)
  else if spelt b i "false" then return (.bool false, i + 5)
  else if spelt b i "null" then return (.null, i + 4)
  else if spelt b i "NaN" then constant "NaN"
  else if spelt b i "Infinity" then constant "Infinity"
  else if spelt b i "-Infinity" then constant "-Infinity"
  else throw (.syntax i)

/-- Python's `dict` of the pairs of an object: of a repeated key the last value, in the place of the first. Keys
are compared as decoded texts. (The map is made here, once the object is read. Kept beside the pairs from the
start, it was copied at each key.) -/
def dictOf (pairs : Array (Decoded × Loose)) : Array (Decoded × Loose) := Id.run do
  let mut places : Std.HashMap Decoded Nat := {}
  let mut dict : Array (Decoded × Loose) := #[]
  for (key, v) in pairs do
    match places[key]? with
    | some place => dict := dict.setIfInBounds place (key, v)
    | none =>
      places := places.insert key dict.size
      dict := dict.push (key, v)
  return dict

/-- The items of an array from `i` on, after `items`, and the offset after its `]`; `element` reads one item.
Each item takes at least a byte, so with more `steps` than there are bytes they do not run out. -/
def array (element : Nat → Except ReadError (Loose × Nat)) (b : ByteArray) :
    (steps i : Nat) → (items : Array Loose) → Except ReadError (Loose × Nat)
  | 0, i, _ => .error (.syntax i)
  | steps + 1, i, items => do
    let (item, j) ← element i
    let j := skipSpace b j
    let items := items.push item
    if byteAt b j == 44 then array element b steps (j + 1) items
    else if byteAt b j == 93 then return (.arr items, j + 1)
    else throw (.syntax j)

/-- The pairs of an object from `i` on, after `pairs`, and the offset after its `}`; `element` reads one value,
and `steps` is as in `array`. A repeated key is dealt with at the `}`, as Python does, so another failure before
it counts first. -/
def object (rules : Rules) (element : Nat → Except ReadError (Loose × Nat)) (b : ByteArray) :
    (steps i : Nat) → (pairs : Array (Decoded × Loose)) → Except ReadError (Loose × Nat)
  | 0, i, _ => .error (.syntax i)
  | steps + 1, i, pairs => do
    let i := skipSpace b i
    if byteAt b i != 34 then throw (.syntax i)
    let (key, j) ← textAt rules b i
    let j := skipSpace b j
    if byteAt b j != 58 then throw (.syntax j)
    let (v, j) ← element (j + 1)
    let j := skipSpace b j
    let pairs := pairs.push (key, v)
    if byteAt b j == 44 then object rules element b steps (j + 1) pairs
    else if byteAt b j == 125 then
      let dict := dictOf pairs
      if !rules.repeated && dict.size != pairs.size then throw (.repeatedKey j)
      return (.obj dict, j + 1)
    else throw (.syntax j)

/-- The value at `i`, after white space, and the offset just past it; arrays and objects may go `room` deep. The
recursion is on `room`, and on the stack, which is why `whole` holds it down. -/
def value (rules : Rules) (b : ByteArray) : (room i : Nat) → Except ReadError (Loose × Nat)
  | room, i => do
    let i := skipSpace b i
    let isArray := byteAt b i == 91
    if !isArray && byteAt b i != 123 then scalar rules b i else
    let j := skipSpace b (i + 1)
    let isEmpty := byteAt b j == (if isArray then 93 else 125)
    let empty : Loose := if isArray then .arr #[] else .obj #[]
    match room with
    | 0 => if isEmpty && rules.emptyDeeper then return (empty, j + 1) else throw (.tooDeep i)
    | room + 1 =>
      if isEmpty then return (empty, j + 1)
      let element := fun i => value rules b room i
      if isArray then array element b (b.size + 1) j #[] else object rules element b (b.size + 1) j #[]

/-- One value, with nothing but white space around it. Nothing stands deeper than `pythonDepth`, an empty array or
object neither. -/
def whole (rules : Rules) (b : ByteArray) : Except ReadError Loose := do
  let room := min rules.maxDepth pythonDepth
  let (v, j) ← value { rules with emptyDeeper := rules.emptyDeeper && room < pythonDepth } b room 0
  let j := skipSpace b j
  if j != b.size then throw (.syntax j)
  return v

end Loads

/-- `json.loads(content)`: the bytes of a reply, in whichever of Python's encodings their beginning tells, with a
byte order mark or without. -/
def loads (content : ByteArray) (rules : Rules := {}) : Except ReadError Loose :=
  match decoded? content with
  | some b => Loads.whole rules b
  | none => .error .notUTF8

/-- `json.loads(text)`: no encoding is looked for, and a byte order mark is refused, since it begins no value.
The text may hold half a surrogate pair, as one that a server's own charset decoded can; a `String`, which is
accepted here too, holds none. A `units` made by hand must hold code points alone, as every text of Python and of
our readers does: a number past U+10FFFF would be read as some other character. -/
def loadsText (text : Decoded) (rules : Rules := {}) : Except ReadError Loose := Loads.whole rules (bytesOf text)

/-- `json.loads(path.read_text(encoding="utf-8"))`: the bytes of a state file or of a recording's, UTF-8 without
a mark. (`read_text` also makes each `\r` a `\n`. Both are white space, and neither may stand in a text, so that
changes no answer.) -/
def loadsFile (content : ByteArray) (rules : Rules := {}) : Except ReadError Loose :=
  if content.validateUTF8 then Loads.whole rules content else .error .notUTF8

/-- `dict.get`: the value of a key among an object's pairs, `none` when it is not there. The key may be a `units`
made by hand, of code points alone (a number past U+10FFFF would be taken for U+0000). It looks at one pair after
the other, which is right for a row and not for the ids of `seen.json`. -/
def lookup? (pairs : Array (Decoded × Loose)) (key : Decoded) : Option Loose :=
  let key := match key with
    | .text _ => key
    | .units u => .ofUnits u
  (pairs.find? (·.1 == key)).map (·.2)

end News.Json

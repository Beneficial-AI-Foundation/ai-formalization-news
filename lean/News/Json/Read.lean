/-
The strict JSON reader over bytes (D59): the grammar Python's `json.loads` reads, on text that must
be UTF-8 as Python's strict decoder takes it.

It refuses a text that is not UTF-8 (`ByteArray.validateUTF8`, the check `String.fromUTF8?` makes,
refuses exactly what Python's decoder does:
surrogates written in UTF-8, overlong forms, anything past U+10FFFF, stray and missing continuation
bytes), and so a leading byte-order mark too, which is no JSON value; anything but one value with
JSON white space (space, tab, `\r`, `\n`) around it; a control character in a text; an escape other
than `\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t` and `\u` with four hex digits; a key given twice
in one object, compared as decoded texts (`"a"` and `"\u0061"` are one key); and objects and arrays
nested deeper than the limit given, counting the outermost as 1, which it stops at as it reads, so
no input can exhaust the stack.

`NaN`, `Infinity` and `-Infinity`, which Python's `json` also reads, are kept as number lexemes for
a policy to refuse. Numbers follow JSON's grammar: `-` and digits, no leading zero, then perhaps a
fraction and an exponent; a `.` or an `e` not followed by digits ends the value where it stands,
and the reader then refuses what follows, as Python's does.

The tokens (white space, texts, numbers, words) are in `News.Json.Lex`; here are the values made of them.
-/
import Std.Data.HashSet
import News.Json.Lex
import News.Json.Raw

namespace News.Json

namespace Read

mutual

/-- The value starting at `i` (white space already skipped) inside containers `depth` deep, and the
offset just past it. -/
partial def value (b : ByteArray) (maxDepth depth i : Nat) : Except ReadError (Raw × Nat) := do
  let c := byteAt b i
  if i ≥ b.size then throw (.syntax i)
  else if c == 123 then object b maxDepth (depth + 1) i
  else if c == 91 then array b maxDepth (depth + 1) i
  else if c == 34 then
    let j ← scanText b (i + 1)
    pure (.str (← slice b (i + 1) j), j + 1)
  else if spelt b i "true" then pure (.bool true, i + 4)
  else if spelt b i "false" then pure (.bool false, i + 5)
  else if spelt b i "null" then pure (.null, i + 4)
  else if spelt b i "NaN" then pure (.num "NaN", i + 3)
  else if spelt b i "Infinity" then pure (.num "Infinity", i + 8)
  else if spelt b i "-Infinity" then pure (.num "-Infinity", i + 9)
  else if c == 45 || isDigit c then
    let j ← scanNumber b i
    pure (.num (← slice b i j), j)
  else throw (.syntax i)

/-- The array whose `[` is at `i`, at depth `depth`. -/
partial def array (b : ByteArray) (maxDepth depth i : Nat) : Except ReadError (Raw × Nat) := do
  if depth > maxDepth then throw (.tooDeep i)
  let i := skipSpace b (i + 1)
  if byteAt b i == 93 then return (.arr #[], i + 1)
  let rec items (i : Nat) (acc : Array Raw) : Except ReadError (Raw × Nat) := do
    let (v, j) ← value b maxDepth depth (skipSpace b i)
    let j := skipSpace b j
    let acc := acc.push v
    if byteAt b j == 44 then items (j + 1) acc
    else if byteAt b j == 93 then pure (.arr acc, j + 1)
    else throw (.syntax j)
  items i #[]

/-- The object whose `{` is at `i`, at depth `depth`. -/
partial def object (b : ByteArray) (maxDepth depth i : Nat) : Except ReadError (Raw × Nat) := do
  if depth > maxDepth then throw (.tooDeep i)
  let i := skipSpace b (i + 1)
  if byteAt b i == 125 then return (.obj #[], i + 1)
  let rec fields (i : Nat) (seen : Std.HashSet Decoded) (acc : Array (String × Raw)) :
      Except ReadError (Raw × Nat) := do
    let i := skipSpace b i
    if byteAt b i != 34 then throw (.syntax i)
    let j ← scanText b (i + 1)
    let key ← slice b (i + 1) j
    let decoded := decode key
    if seen.contains decoded then throw (.repeatedKey i)
    let j := skipSpace b (j + 1)
    if byteAt b j != 58 then throw (.syntax j)
    let (v, k) ← value b maxDepth depth (skipSpace b (j + 1))
    let k := skipSpace b k
    let acc := acc.push (key, v)
    if byteAt b k == 44 then fields (k + 1) (seen.insert decoded) acc
    else if byteAt b k == 125 then pure (.obj acc, k + 1)
    else throw (.syntax k)
  fields i {} #[]

end

end Read

/-- One JSON value from `bytes` (D59), with containers nested at most `maxDepth` deep. -/
def read (bytes : ByteArray) (maxDepth : Nat) : Except ReadError Raw := do
  if !bytes.validateUTF8 then throw .notUTF8
  let (v, j) ← Read.value bytes maxDepth 0 (Read.skipSpace bytes 0)
  let j := Read.skipSpace bytes j
  if j != bytes.size then throw (.syntax j)
  pure v

end News.Json

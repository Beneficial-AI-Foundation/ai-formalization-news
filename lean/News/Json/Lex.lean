/-
The tokens of JSON over bytes (D59, D71): white space, texts, numbers, words, and the decoding of a text.
Two readers share them: the archive's, which is strict (`News.Json.Read`), and the one that reads as
Python's `json.loads` does (`News.Json.Loads`).

Everything here is total: each step moves on in the bytes, and nothing is read past their end. The bytes are
UTF-8 in which half a surrogate pair may stand as its three bytes (`ED A0 80` for U+D800). The archive's reader
has refused such bytes before it looks for a token. Whatever ends a token is ASCII, so the same tokens serve both.
-/
import News.Json.Decoded

namespace News.Json

/-- Why a reader refused a text: where it stopped, as a byte offset. The last three are reasons of
`News.Json.Loads` alone. -/
inductive ReadError where
  | notUTF8
  | syntax (at_ : Nat)
  | tooDeep (at_ : Nat)
  | repeatedKey (at_ : Nat)
  /-- A number of more digits than the rules take. -/
  | longNumber (at_ : Nat)
  /-- `NaN`, `Infinity` or `-Infinity`, where the rules refuse them. -/
  | constant (at_ : Nat)
  /-- Half a surrogate pair, where the rules refuse one. -/
  | half (at_ : Nat)
  deriving Repr, BEq

/-- The byte at `i`, or 0 past the end (0 never starts or continues a token). -/
@[inline] def byteAt (b : ByteArray) (i : Nat) : UInt8 := if h : i < b.size then b[i] else 0

/-- The first half of a surrogate pair. -/
def isHigh (u : UInt32) : Bool := 0xD800 ≤ u && u ≤ 0xDBFF
/-- The second half of a surrogate pair. -/
def isLow (u : UInt32) : Bool := 0xDC00 ≤ u && u ≤ 0xDFFF
/-- The one code point that the two halves of a pair stand for. -/
def joined (high low : UInt32) : UInt32 := (0x10000 : UInt32) + ((high - 0xD800) <<< 10) + (low - 0xDC00)

namespace Read

def isSpace (c : UInt8) : Bool := c == 32 || c == 9 || c == 10 || c == 13
def isDigit (c : UInt8) : Bool := 48 ≤ c && c ≤ 57
def isHex (c : UInt8) : Bool := isDigit c || (97 ≤ c && c ≤ 102) || (65 ≤ c && c ≤ 70)

/-- The value of a hex digit, in either case. -/
def hexValue (c : UInt8) : Option UInt32 :=
  if 48 ≤ c && c ≤ 57 then some (c - 48).toUInt32
  else if 97 ≤ c && c ≤ 102 then some (c - 87).toUInt32
  else if 65 ≤ c && c ≤ 70 then some (c - 55).toUInt32
  else none

/-- The four hex digits at `i`, as one UTF-16 code unit. -/
def hex4 (b : ByteArray) (i : Nat) : Option UInt32 := do
  let w ← hexValue (byteAt b i)
  let x ← hexValue (byteAt b (i + 1))
  let y ← hexValue (byteAt b (i + 2))
  let z ← hexValue (byteAt b (i + 3))
  pure (((w <<< 12) ||| (x <<< 8)) ||| ((y <<< 4) ||| z))

/-- The first offset from `i` on that holds no white space. -/
def skipSpace (b : ByteArray) (i : Nat) : Nat :=
  if h : i < b.size then
    if isSpace b[i] then skipSpace b (i + 1) else i
  else i
termination_by b.size - i

/-- The first offset from `i` on that holds no digit. -/
def skipDigits (b : ByteArray) (i : Nat) : Nat :=
  if h : i < b.size then
    if isDigit b[i] then skipDigits b (i + 1) else i
  else i
termination_by b.size - i

/-- From just after an opening quote: the offset of the closing quote. -/
def scanText (b : ByteArray) (i : Nat) : Except ReadError Nat :=
  if h : i < b.size then
    let c := b[i]
    if c == 34 then .ok i
    else if c < 0x20 then .error (.syntax i)
    else if c == 92 then
      let e := byteAt b (i + 1)
      if e == 34 || e == 92 || e == 47 || e == 98 || e == 102 || e == 110 || e == 114 || e == 116 then
        scanText b (i + 2)
      else if e == 117 && isHex (byteAt b (i + 2)) && isHex (byteAt b (i + 3)) && isHex (byteAt b (i + 4))
          && isHex (byteAt b (i + 5)) then
        scanText b (i + 6)
      else .error (.syntax i)
    else scanText b (i + 1)
  else .error (.syntax i)
termination_by b.size - i

/-- From the first character of a number (`-` or a digit): the offset just past it. -/
def scanNumber (b : ByteArray) (i : Nat) : Except ReadError Nat := do
  let j := if byteAt b i == 45 then i + 1 else i
  let c := byteAt b j
  let k ←
    if c == 48 then pure (j + 1)
    else if 49 ≤ c && c ≤ 57 then pure (skipDigits b (j + 1))
    else throw (.syntax j)
  let k ←
    if byteAt b k == 46 then
      if isDigit (byteAt b (k + 1)) then pure (skipDigits b (k + 1)) else throw (.syntax k)
    else pure k
  if byteAt b k == 101 || byteAt b k == 69 then
    let m := if byteAt b (k + 1) == 43 || byteAt b (k + 1) == 45 then k + 2 else k + 1
    if isDigit (byteAt b m) then pure (skipDigits b m) else throw (.syntax k)
  else pure k

/-- The text of bytes `s` to `e` as they stand, `notUTF8` when they are none. Cut where a reader found
ASCII delimiters in UTF-8 that it has already checked, they always are. -/
def slice (b : ByteArray) (s e : Nat) : Except ReadError String :=
  match String.fromUTF8? (b.extract s e) with
  | some t => .ok t
  | none => .error .notUTF8

/-- Whether `word` is spelt at `i`, all of it before the end of `b`. -/
def spelt (b : ByteArray) (i : Nat) (word : String) : Bool :=
  let w := word.toUTF8
  i + w.size ≤ b.size && (List.range w.size).all fun k => byteAt b (i + k) == byteAt w k

/-! ### The text between two quotes -/

/-- Whether `b` holds a backslash from `i` on. -/
def hasEscape (b : ByteArray) (i : Nat) : Bool :=
  if h : i < b.size then
    if b[i] == 92 then true else hasEscape b (i + 1)
  else false
termination_by b.size - i

/-- The code point at `i` of a text that `scanText` took, and where the next one begins. Two escapes that
make a surrogate pair are one code point, as Python's `json` joins them. Any other half stays alone: one
that stands in the bytes is never joined, neither to another such half nor to an escape. (A `\u` without
its four digits, which `scanText` refuses, begins nothing: the next one is at `i` again.) -/
def pointAt (b : ByteArray) (i : Nat) : UInt32 × Nat :=
  let c := byteAt b i
  let low6 (k : Nat) : UInt32 := (byteAt b (i + k) &&& 0x3F).toUInt32
  if c == 92 then
    match byteAt b (i + 1) with
    | 117 =>  -- \uXXXX, perhaps the first of a pair
      match hex4 b (i + 2) with
      | none => (0, i)
      | some u =>
        if isHigh u && byteAt b (i + 6) == 92 && byteAt b (i + 7) == 117 then
          match hex4 b (i + 8) with
          | some v => if isLow v then (joined u v, i + 12) else (u, i + 6)
          | none => (u, i + 6)
        else (u, i + 6)
    | 98 => (8, i + 2)
    | 102 => (12, i + 2)
    | 110 => (10, i + 2)
    | 114 => (13, i + 2)
    | 116 => (9, i + 2)
    | e => (e.toUInt32, i + 2)  -- `"`, `\` and `/` stand for themselves
  -- One UTF-8 character: its length from its first byte.
  else if c < 0x80 then (c.toUInt32, i + 1)
  else if c < 0xE0 then (((c &&& 0x1F).toUInt32 <<< 6) ||| low6 1, i + 2)
  else if c < 0xF0 then (((c &&& 0x0F).toUInt32 <<< 12) ||| (low6 1 <<< 6) ||| low6 2, i + 3)
  else (((c &&& 0x07).toUInt32 <<< 18) ||| (low6 1 <<< 12) ||| (low6 2 <<< 6) ||| low6 3, i + 4)

/-- The code points of a text that `scanText` took, from `i` on, after `points`. -/
def textPoints (text : ByteArray) (i : Nat) (points : Array UInt32) : Array UInt32 :=
  if i < text.size then
    let (point, next) := pointAt text i
    if i < next then textPoints text next (points.push point) else points
  else points
termination_by text.size - i

/-- The decoded text of the bytes `s` to `e`, those between two quotes. They are cut out first, so that
nothing from `e` on is read: an escape there could be the other half of a pair. Without a backslash they are
the text as it stands, unless a half stands among them, which no `String` holds. -/
def textOf (b : ByteArray) (s e : Nat) : Decoded :=
  let text := b.extract s e
  match if hasEscape text 0 then none else String.fromUTF8? text with
  | some t => .text t
  | none => .ofUnits (textPoints text 0 #[])

end Read
end News.Json

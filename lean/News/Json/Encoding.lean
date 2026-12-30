/-
The encoding of JSON bytes (D71): what Python's `json.loads` does with bytes before it reads a value,
`content.decode(json.detect_encoding(content), "surrogatepass")`.

The result is bytes again: UTF-8 in which half a surrogate pair may stand as its three bytes (`ED A0 80` for
U+D800), as Python takes one in every encoding and no `String` can hold it. The tokens of `News.Json.Lex` read
such bytes as they are.
-/
import News.Json.Lex

namespace News.Json

/-- How JSON bytes are encoded. -/
inductive Encoding where
  | utf8
  | utf16 (big : Bool)
  | utf32 (big : Bool)
  deriving Repr, BEq

/-- `json.detect_encoding`: the encoding, and how many bytes its byte order mark takes. A mark decides first,
UTF-32's before UTF-16's, which begins like it (`FF FE`). Without one it is which of the first four bytes are
zero, since JSON begins with an ASCII character; and of only two bytes, which of the two. -/
def Encoding.detect (b : ByteArray) : Encoding × Nat :=
  let n := b.size
  let (b0, b1, b2, b3) := (byteAt b 0, byteAt b 1, byteAt b 2, byteAt b 3)
  if n ≥ 4 && b0 == 0 && b1 == 0 && b2 == 0xFE && b3 == 0xFF then (.utf32 true, 4)
  else if n ≥ 4 && b0 == 0xFF && b1 == 0xFE && b2 == 0 && b3 == 0 then (.utf32 false, 4)
  else if n ≥ 2 && b0 == 0xFE && b1 == 0xFF then (.utf16 true, 2)
  else if n ≥ 2 && b0 == 0xFF && b1 == 0xFE then (.utf16 false, 2)
  else if n ≥ 3 && b0 == 0xEF && b1 == 0xBB && b2 == 0xBF then (.utf8, 3)
  else if n ≥ 4 then
    if b0 == 0 then (if b1 != 0 then .utf16 true else .utf32 true, 0)
    else if b1 == 0 then (if b2 != 0 || b3 != 0 then .utf16 false else .utf32 false, 0)
    else (.utf8, 0)
  else if n == 2 then
    if b0 == 0 then (.utf16 true, 0) else if b1 == 0 then (.utf16 false, 0) else (.utf8, 0)
  else (.utf8, 0)

/-! ### From code points to bytes -/

/-- `out` and a code point in UTF-8, half a surrogate pair as its three bytes. `point` is at most U+10FFFF: a larger
number is no code point, and would lose its upper bits and be written as another one. -/
def pushPoint (out : ByteArray) (point : UInt32) : ByteArray :=
  let last6 (shift : UInt32) : UInt8 := (0x80 : UInt8) ||| ((point >>> shift) &&& 0x3F).toUInt8
  if point < 0x80 then out.push point.toUInt8
  else if point < 0x800 then (out.push ((0xC0 : UInt8) ||| (point >>> 6).toUInt8)).push (last6 0)
  else if point < 0x10000 then
    ((out.push ((0xE0 : UInt8) ||| (point >>> 12).toUInt8)).push (last6 6)).push (last6 0)
  else (((out.push ((0xF0 : UInt8) ||| (point >>> 18).toUInt8)).push (last6 12)).push (last6 6)).push (last6 0)

/-- The bytes of a text, half a surrogate pair as its three. Two halves that stand next to each other stay two. A
`units` made by hand must hold code points alone (see `pushPoint`). -/
def bytesOf : Decoded → ByteArray
  | .text s => s.toUTF8
  | .units u => u.foldl pushPoint (ByteArray.emptyWithCapacity (3 * u.size))

/-! ### From bytes to UTF-8 -/

/-- The size of the UTF-8 sequence at `i`, half a surrogate pair counted as one of three bytes; 0 when there is
none, or when `i` is past the end. (The ranges are those of table 3-7 of the Unicode standard, but for `ED`,
after which that table allows only `80` to `9F`.) -/
def sequenceAt (b : ByteArray) (i : Nat) : Nat :=
  if i ≥ b.size then 0 else
  let first := byteAt b i
  let within (k : Nat) (low high : UInt8) : Bool := low ≤ byteAt b (i + k) && byteAt b (i + k) ≤ high
  if first < 0x80 then 1
  else if 0xC2 ≤ first && first ≤ 0xDF then if within 1 0x80 0xBF then 2 else 0
  else if 0xE0 ≤ first && first ≤ 0xEF then
    if within 1 (if first == 0xE0 then 0xA0 else 0x80) 0xBF && within 2 0x80 0xBF then 3 else 0
  else if 0xF0 ≤ first && first ≤ 0xF4 then
    if within 1 (if first == 0xF0 then 0x90 else 0x80) (if first == 0xF4 then 0x8F else 0xBF)
        && within 2 0x80 0xBF && within 3 0x80 0xBF then 4 else 0
  else 0

/-- Whether `b` is UTF-8 from `i` on, halves of surrogate pairs allowed. -/
def allowsHalves (b : ByteArray) (i : Nat) : Bool :=
  if _ : i < b.size then
    let size := sequenceAt b i
    if _ : 0 < size then allowsHalves b (i + size) else false
  else true
termination_by b.size - i

/-- UTF-16 from `i` on as UTF-8, after `out`; `none` when it ends in the middle of a unit. A high half right
before a low one is one character with it, and any other half stays alone. -/
def fromUtf16 (b : ByteArray) (big : Bool) (i : Nat) (out : ByteArray) : Option ByteArray :=
  let unit (i : Nat) : UInt32 :=
    let (x, y) := (byteAt b i, byteAt b (i + 1))
    if big then (x.toUInt32 <<< 8) ||| y.toUInt32 else (y.toUInt32 <<< 8) ||| x.toUInt32
  if _ : i < b.size then
    if i + 1 < b.size then
      let u := unit i
      if isHigh u && i + 3 < b.size && isLow (unit (i + 2)) then
        fromUtf16 b big (i + 4) (pushPoint out (joined u (unit (i + 2))))
      else fromUtf16 b big (i + 2) (pushPoint out u)
    else none
  else some out
termination_by b.size - i

/-- UTF-32 from `i` on as UTF-8, after `out`; `none` when it ends in the middle of a unit, or when a unit is past
U+10FFFF. Two halves are never joined. -/
def fromUtf32 (b : ByteArray) (big : Bool) (i : Nat) (out : ByteArray) : Option ByteArray :=
  if _ : i < b.size then
    if i + 3 < b.size then
      let part (k : Nat) : UInt32 := (byteAt b (i + k)).toUInt32
      let point := if big then (part 0 <<< 24) ||| (part 1 <<< 16) ||| (part 2 <<< 8) ||| part 3
        else (part 3 <<< 24) ||| (part 2 <<< 16) ||| (part 1 <<< 8) ||| part 0
      if point ≤ 0x10FFFF then fromUtf32 b big (i + 4) (pushPoint out point) else none
    else none
  else some out
termination_by b.size - i

/-- The text of JSON bytes without its mark, as UTF-8 in which halves may stand; `none` where Python raises
`UnicodeDecodeError`, a `ValueError`. It is all of the bytes, so one that does not decode counts before
anything a reader would find. -/
def decoded? (b : ByteArray) : Option ByteArray :=
  match Encoding.detect b with
  | (.utf8, mark) =>
    let text := if mark == 0 then b else b.extract mark b.size
    -- The first check is core's, and the faster one; nearly every reply passes it.
    if text.validateUTF8 || allowsHalves text 0 then some text else none
  | (.utf16 big, mark) => fromUtf16 b big mark (ByteArray.emptyWithCapacity b.size)
  | (.utf32 big, mark) => fromUtf32 b big mark (ByteArray.emptyWithCapacity b.size)

end News.Json

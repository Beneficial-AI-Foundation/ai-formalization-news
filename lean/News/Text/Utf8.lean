/-
Bytes to text as Python's `bytes.decode("utf-8", "replace")` reads them (D64): bytes that are not
UTF-8 become U+FFFD, one for each longest beginning of a sequence that could have gone on. So
`E2 82` alone gives one, `C0 80` two (nothing starts with `C0`), and `ED A0 80`, a surrogate half,
three. Core's `String.fromUTF8Lossy` follows another rule: it gives one for each of these, as it
passes over every continuation byte after a bad one.
-/
namespace News.Text

/-- What Python's `replace` writes for bytes that are not UTF-8. -/
def replacement : Char := '\ufffd'

/-- A sequence of two to four bytes, begun and not yet at its end. -/
structure Sequence where
  /-- The bits read so far. -/
  value : Nat
  /-- How many bytes are still to come, at least one. -/
  left : Nat
  /-- The range the next byte must be in: `80` to `BF`, but for the second byte after `E0`, `ED`,
  `F0` and `F4`, where the rest of the range would spell a character a shorter sequence has, a
  surrogate, or a number past U+10FFFF. -/
  low : UInt8 := 0x80
  high : UInt8 := 0xBF

/-- The sequence that starts with `b`, or `none` for a byte none starts with: a continuation byte,
`C0`, `C1`, and `F5` onward. -/
def sequence? (b : UInt8) : Option Sequence :=
  if 0xC2 ≤ b && b ≤ 0xDF then some { value := b.toNat - 0xC0, left := 1 }
  else if b == 0xE0 then some { value := 0, left := 2, low := 0xA0 }
  else if b == 0xED then some { value := 0xD, left := 2, high := 0x9F }
  else if 0xE1 ≤ b && b ≤ 0xEF then some { value := b.toNat - 0xE0, left := 2 }
  else if b == 0xF0 then some { value := 0, left := 3, low := 0x90 }
  else if 0xF1 ≤ b && b ≤ 0xF3 then some { value := b.toNat - 0xF0, left := 3 }
  else if b == 0xF4 then some { value := 4, left := 3, high := 0x8F }
  else none

/-- A text as far as its bytes are read: what is written, and the sequence begun, if any. -/
structure Decoder where
  out : String := ""
  begun : Option Sequence := none

/-- `out`, then a byte that goes on no sequence. -/
def Decoder.start (out : String) (b : UInt8) : Decoder :=
  if b < 0x80 then { out := out.push (Char.ofNat b.toNat) } else
  match sequence? b with
  | some begun => { out, begun := some begun }
  | none => { out := out.push replacement }

/-- One more byte: it goes on the sequence begun, or leaves it cut short and starts anew. -/
def Decoder.add (d : Decoder) (b : UInt8) : Decoder :=
  match d with
  | { out, begun := none } => Decoder.start out b
  | { out, begun := some s } =>
    if s.low ≤ b && b ≤ s.high then
      let value := 64 * s.value + (b.toNat - 0x80)
      if s.left ≤ 1 then { out := out.push (Char.ofNat value) }
      else { out, begun := some { value, left := s.left - 1 } }
    else Decoder.start (out.push replacement) b

/-- The text once no byte follows: a sequence still begun was cut short. -/
def Decoder.finish (d : Decoder) : String :=
  match d with
  | { out, begun := none } => out
  | { out, begun := some _ } => out.push replacement

/-- `bytes.decode("utf-8", "replace")`. -/
def decodeReplace (bytes : ByteArray) : String := (bytes.foldl Decoder.add {}).finish

end News.Text

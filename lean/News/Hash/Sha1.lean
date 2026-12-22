/-
SHA-1 (FIPS 180-4), as `hashlib.sha1(data).hexdigest()` gives it: item ids and title keys are cut
from it. Core Lean and Std have none. It is no protection against a forged input, and is not used as
one.
-/
namespace News.Sha1

/-- `x` rotated left by `n` bits, 0 < n < 32. -/
private def rotl (x n : UInt32) : UInt32 := (x <<< n) ||| (x >>> (32 - n))

/-- The message with its padding: the byte 0x80, zeros up to 8 bytes short of a multiple of 64, and
the message's length in bits in 8 bytes, the highest first. -/
private def pad (data : ByteArray) : ByteArray := Id.run do
  let bits := (8 * data.size).toUInt64
  let mut out := data.push 0x80
  for _ in [0:(119 - data.size % 64) % 64] do out := out.push 0
  for i in [0:8] do out := out.push (bits >>> (56 - 8 * i).toUInt64).toUInt8
  return out

/-- The five words of the hash. -/
private structure State where
  a : UInt32 := 0x67452301
  b : UInt32 := 0xEFCDAB89
  c : UInt32 := 0x98BADCFE
  d : UInt32 := 0x10325476
  e : UInt32 := 0xC3D2E1F0

/-- The byte at `i`, or 0 past the end, which `hex` never asks for: a padded message is whole blocks. -/
private def byteAt (bytes : ByteArray) (i : Nat) : UInt32 := if h : i < bytes.size then bytes[i].toUInt32 else 0

/-- The word of four bytes at `i`, the highest first. -/
private def wordAt (bytes : ByteArray) (i : Nat) : UInt32 :=
  (byteAt bytes i <<< 24) ||| (byteAt bytes (i + 1) <<< 16) ||| (byteAt bytes (i + 2) <<< 8) ||| byteAt bytes (i + 3)

/-- One of the 80 steps: `t` counts them from 0, `w` is the step's word. -/
private def step (s : State) (t : Nat) (w : UInt32) : State :=
  let (f, k) : UInt32 × UInt32 :=
    if t < 20 then ((s.b &&& s.c) ||| (~~~s.b &&& s.d), 0x5A827999)
    else if t < 40 then (s.b ^^^ s.c ^^^ s.d, 0x6ED9EBA1)
    else if t < 60 then ((s.b &&& s.c) ||| (s.b &&& s.d) ||| (s.c &&& s.d), 0x8F1BBCDC)
    else (s.b ^^^ s.c ^^^ s.d, 0xCA62C1D6)
  { a := rotl s.a 5 + f + s.e + k + w, b := s.a, c := rotl s.b 30, d := s.c, e := s.d }

/-- The hash after the block of 64 bytes that starts at `start`. A step's word is the block's own for
the first 16, and then comes from the words 3, 8, 14 and 16 steps back: `w` keeps the last 16, that
of step `t` at `t % 16`. -/
private def block (bytes : ByteArray) (h : State) (start : Nat) : State := Id.run do
  let mut w := Vector.ofFn fun (t : Fin 16) => wordAt bytes (start + 4 * t)
  let mut s := h
  for t in [0:80] do
    if t ≥ 16 then
      let x := w[(t - 3) % 16] ^^^ w[(t - 8) % 16] ^^^ w[(t - 14) % 16] ^^^ w[t % 16]
      w := w.set (t % 16) (rotl x 1)
    s := step s t w[t % 16]
  return { a := h.a + s.a, b := h.b + s.b, c := h.c + s.c, d := h.d + s.d, e := h.e + s.e }

/-- A word as 8 lower-case hex digits. -/
private def hexWord (x : UInt32) : String :=
  String.ofList ((List.range 8).map fun i => Nat.digitChar ((x >>> (28 - 4 * i).toUInt32) &&& 15).toNat)

/-- The SHA-1 of `data`, as 40 lower-case hex digits. -/
def hex (data : ByteArray) : String := Id.run do
  let bytes := pad data
  let mut h : State := {}
  for i in [0:bytes.size / 64] do h := block bytes h (64 * i)
  return hexWord h.a ++ hexWord h.b ++ hexWord h.c ++ hexWord h.d ++ hexWord h.e

end News.Sha1

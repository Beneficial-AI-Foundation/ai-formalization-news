/-
SHA-1 (FIPS 180-4), as `hashlib.sha1(data).hexdigest()` gives it: item ids and title keys are cut
from it. Core Lean and Std have none. It is no protection against a forged input, and is not used as
one.
-/
import News.Hash.Words

namespace News.Sha1

open News.Hash

/-- `x` rotated left by `n` bits, 0 < n < 32. -/
private def rotl (x n : UInt32) : UInt32 := (x <<< n) ||| (x >>> (32 - n))

/-- The five words of the hash. -/
private structure State where
  a : UInt32 := 0x67452301
  b : UInt32 := 0xEFCDAB89
  c : UInt32 := 0x98BADCFE
  d : UInt32 := 0x10325476
  e : UInt32 := 0xC3D2E1F0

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

/-- The SHA-1 of `data`, as 40 lower-case hex digits. -/
def hex (data : ByteArray) : String := Id.run do
  let bytes := pad data
  let mut h : State := {}
  for i in [0:bytes.size / 64] do h := block bytes h (64 * i)
  return hexWord h.a ++ hexWord h.b ++ hexWord h.c ++ hexWord h.d ++ hexWord h.e

end News.Sha1

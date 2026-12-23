/-
SHA-256 (FIPS 180-4), as `hashlib.sha256(data).hexdigest()` gives it: the schema's revision is known
by it, and a recording names each body by it. Core Lean and Std have none.
-/
import News.Hash.Words

namespace News.Sha256

open News.Hash

/-- `x` rotated right by `n` bits, 0 < n < 32. -/
private def rotr (x n : UInt32) : UInt32 := (x >>> n) ||| (x <<< (32 - n))

/-- The constant of each of the 64 steps. -/
private def constants : Vector UInt32 64 := #v[
  0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
  0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
  0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
  0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
  0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
  0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
  0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
  0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2]

/-- The eight words of the hash. -/
private structure State where
  a : UInt32 := 0x6A09E667
  b : UInt32 := 0xBB67AE85
  c : UInt32 := 0x3C6EF372
  d : UInt32 := 0xA54FF53A
  e : UInt32 := 0x510E527F
  f : UInt32 := 0x9B05688C
  g : UInt32 := 0x1F83D9AB
  h : UInt32 := 0x5BE0CD19

/-- One of the 64 steps: `k` is the step's constant, `w` its word. -/
private def step (s : State) (k w : UInt32) : State :=
  let choice := (s.e &&& s.f) ^^^ (~~~s.e &&& s.g)
  let majority := (s.a &&& s.b) ^^^ (s.a &&& s.c) ^^^ (s.b &&& s.c)
  let t1 := s.h + (rotr s.e 6 ^^^ rotr s.e 11 ^^^ rotr s.e 25) + choice + k + w
  let t2 := (rotr s.a 2 ^^^ rotr s.a 13 ^^^ rotr s.a 22) + majority
  { a := t1 + t2, b := s.a, c := s.b, d := s.c, e := s.d + t1, f := s.e, g := s.f, h := s.g }

/-- The hash after the block of 64 bytes that starts at `start`. A step's word is the block's own for
the first 16, and then comes from the words 2, 7, 15 and 16 steps back: `w` keeps the last 16, that
of step `t` at `t % 16`. -/
private def block (bytes : ByteArray) (before : State) (start : Nat) : State := Id.run do
  let mut w := Vector.ofFn fun (t : Fin 16) => wordAt bytes (start + 4 * t)
  let mut s := before
  for h : t in [0:64] do
    if t ≥ 16 then
      let x := w[(t - 2) % 16]
      let y := w[(t - 15) % 16]
      w := w.set (t % 16) ((rotr x 17 ^^^ rotr x 19 ^^^ (x >>> 10)) + w[(t - 7) % 16] +
        (rotr y 7 ^^^ rotr y 18 ^^^ (y >>> 3)) + w[t % 16])
    s := step s constants[t] w[t % 16]
  return { a := before.a + s.a, b := before.b + s.b, c := before.c + s.c, d := before.d + s.d,
           e := before.e + s.e, f := before.f + s.f, g := before.g + s.g, h := before.h + s.h }

/-- The SHA-256 of `data`, as 64 lower-case hex digits. -/
def hex (data : ByteArray) : String := Id.run do
  let bytes := pad data
  let mut s : State := {}
  for i in [0:bytes.size / 64] do s := block bytes s (64 * i)
  return hexWord s.a ++ hexWord s.b ++ hexWord s.c ++ hexWord s.d ++
    hexWord s.e ++ hexWord s.f ++ hexWord s.g ++ hexWord s.h

end News.Sha256

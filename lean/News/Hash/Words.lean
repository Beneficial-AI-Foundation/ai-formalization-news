/-
What SHA-1 and SHA-256 share (FIPS 180-4): how a message is padded, how its 32-bit words are read,
and how the words of a hash are written.
-/
namespace News.Hash

/-- What follows a message of `size` bytes: the byte 0x80, zeros up to 8 bytes short of a multiple of
64, and the message's length in bits in 8 bytes, the highest first. -/
def padding (size : Nat) : ByteArray := Id.run do
  let bits := (8 * size).toUInt64
  let mut out := ByteArray.empty.push 0x80
  for _ in [0:(119 - size % 64) % 64] do out := out.push 0
  for i in [0:8] do out := out.push (bits >>> (56 - 8 * i).toUInt64).toUInt8
  return out

/-- `step` over each block of 64 bytes of the message with its padding, from `first` on: `step` gets
the bytes that hold the block, and where in them it starts. Only what follows the message's last whole
block is copied, never the message. -/
@[inline] def foldBlocks {α : Type} (data : ByteArray) (first : α) (step : ByteArray → α → Nat → α) : α := Id.run do
  let whole := data.size / 64
  let mut s := first
  for i in [0:whole] do s := step data s (64 * i)
  let rest := data.extract (64 * whole) data.size ++ padding data.size
  for i in [0:rest.size / 64] do s := step rest s (64 * i)
  return s

/-- The byte at `i`, or 0 past the end, which neither hash asks for: a padded message is whole
blocks. -/
private def byteAt (bytes : ByteArray) (i : Nat) : UInt32 := if h : i < bytes.size then bytes[i].toUInt32 else 0

/-- The word of four bytes at `i`, the highest first. -/
def wordAt (bytes : ByteArray) (i : Nat) : UInt32 :=
  (byteAt bytes i <<< 24) ||| (byteAt bytes (i + 1) <<< 16) ||| (byteAt bytes (i + 2) <<< 8) ||| byteAt bytes (i + 3)

/-- A word as 8 lower-case hex digits. -/
def hexWord (x : UInt32) : String :=
  String.ofList ((List.range 8).map fun i => Nat.digitChar ((x >>> (28 - 4 * i).toUInt32) &&& 15).toNat)

end News.Hash

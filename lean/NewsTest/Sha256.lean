/-
SHA-256 against the golden `lean/scripts/sha256_goldens.py` wrote from Python, with a message of each
length from 1 to 130 bytes, on FIPS 180's own examples, and the padding of messages too long to try.
-/
import News
import NewsTest.Util
import NewsTest.Text

namespace NewsTest.Sha256

open News

/-- `sha256.txt`'s lines: bytes and their SHA-256, one message of each length. -/
def lengths (golden : ByteArray) : Checks := Id.run do
  let (lines, rows) := Text.rowsOf "sha256.txt" golden ["sha256"] 3
  let mut c := lines
  let mut sizes : Array Nat := #[]
  for row in rows do
    let given := (row[1]?).getD ""
    let want := (row[2]?).getD ""
    match unhex given with
    | none => c := c.check false s!"sha256.txt: `{given}` is not hex"
    | some message =>
      sizes := sizes.push message.size
      let got := Sha256.hex message
      c := c.check (got == want) s!"SHA-256 of {given}: Lean {got}, Python {want}"
  return c.check (sizes == (Array.range 130).map (· + 1)) s!"sha256.txt has messages of {sizes} bytes, not of 1 to 130"

/-- The examples of FIPS 180 (SHA-256 of one block, of two, and of a million times `a`), the empty
message, and the 896-bit message of the same collection. -/
def examples (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  for (name, message, want) in [
      ("the empty message", "", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
      ("abc", "abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
      ("448 bits", "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"),
      ("896 bits", "abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmn\
        hijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
        "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1"),
      ("a million a", String.ofList (List.replicate 1000000 'a'),
        "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0")] do
    let got := Sha256.hex message.toUTF8
    c := c.check (got == want) s!"SHA-256 of {name}: {got}, not {want}"
  return c

/-- The padding of messages around 2^32 bits, where their length needs a fifth byte, of the longest
FIPS 180 allows in whole bytes, and of one whose length has eight different bytes, which shows that
they are in order. SHA-1 has the same. -/
def paddings : Checks := Id.run do
  let mut c : Checks := {}
  for (size, zeros, bits) in [(2 ^ 29 - 1, 56, "00000000fffffff8"), (2 ^ 29, 55, "0000000100000000"),
      (2 ^ 61 - 1, 56, "fffffffffffffff8"), (0x0020406080A0C0E1, 22, "0102030405060708")] do
    let want := "80" ++ String.join (List.replicate zeros "00") ++ bits
    c := c.check (some (Hash.padding size) == unhex want) s!"the padding of {size} bytes: not {want}"
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("SHA-256 (golden from Python)", lengths (← readGolden root "sha256.txt")),
  do return ("SHA-256 examples", examples ()),
  do return ("padding of long messages", paddings),
]

end NewsTest.Sha256

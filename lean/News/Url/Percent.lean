/-
`%XX` escapes and query strings, as Python's `urllib.parse` reads and writes them (D64): `quote`,
`quote_plus`, `unquote_to_bytes`, `unquote`, `unquote_plus`, `parse_qsl` and `urlencode`, with their
default UTF-8.
-/
import News.Text.Partition
import News.Text.Utf8
import News.Unicode

namespace News.Url

open News.Text (partition decodeReplace)

/-! ### Writing -/

/-- A hex digit as `quote` writes it, in upper case. -/
def upperHex (n : Nat) : Char := (Nat.digitChar n).toUpper

/-- `%XX` for a byte. -/
def escape (b : UInt8) : List Char := ['%', upperHex (b.toNat / 16), upperHex (b.toNat % 16)]

/-- A character `quote` never escapes: an ASCII letter or digit, or one of `_.-~`. -/
def isAlwaysSafe (c : Char) : Bool := c.isAlphanum || c == '_' || c == '.' || c == '-' || c == '~'

/-- A character as `quote` writes it: itself if it is `safe`, else the escapes of its UTF-8 bytes. -/
def quoteChar (safe : Char → Bool) (c : Char) : List Char :=
  if safe c then [c] else (String.utf8EncodeChar c).flatMap escape

/-- `quote(text, safe)`: safe are the characters that always are, and the ASCII ones of `safe`; Python
leaves out what it has outside ASCII. -/
def quote (text : String) (safe : String := "/") : String :=
  let more := safe.toList.filter Unicode.isAscii
  String.ofList (text.toList.flatMap (quoteChar fun c => isAlwaysSafe c || more.contains c))

/-- `quote_plus(text)`: only what always is safe is, and a space is `+`. -/
def quotePlus (text : String) : String :=
  String.ofList (text.toList.flatMap fun c => if c == ' ' then ['+'] else quoteChar isAlwaysSafe c)

/-- `urlencode(pairs)`: each pair as `key=value`, both by `quote_plus`, with `&` between pairs. A key
that had no `=` gets one, as nothing here tells it from a key with an empty value. -/
def urlencode (pairs : List (String × String)) : String :=
  "&".intercalate (pairs.map fun (key, value) => quotePlus key ++ "=" ++ quotePlus value)

/-! ### Reading -/

/-- The value of a hex digit in either case. -/
def hexValue? (c : Char) : Option Nat :=
  if '0' ≤ c && c ≤ '9' then some (c.toNat - '0'.toNat)
  else if 'a' ≤ c && c ≤ 'f' then some (c.toNat - 'a'.toNat + 10)
  else if 'A' ≤ c && c ≤ 'F' then some (c.toNat - 'A'.toNat + 10)
  else none

/-- The rest of some bytes, each escape as the byte it stands for, written after `out`. A `%` without
two hex digits after it stands for itself, and what follows it is read as usual: `%%41` is `%A`. -/
def unescape (out : ByteArray) : List UInt8 → ByteArray
  | 0x25 :: a :: b :: rest =>
    match hexValue? (Char.ofUInt8 a), hexValue? (Char.ofUInt8 b) with
    | some high, some low => unescape (out.push (16 * high + low).toUInt8) rest
    | _, _ => unescape (out.push 0x25) (a :: b :: rest)
  | b :: rest => unescape (out.push b) rest
  | [] => out

/-- `unquote_to_bytes(bytes)`: bytes that are no escape stay, UTF-8 or not. -/
def unquoteBytes (bytes : ByteArray) : ByteArray := unescape .empty bytes.data.toList

/-- `unquote_to_bytes(text)`, which reads a text as its UTF-8 bytes. -/
def unquoteToBytes (text : String) : ByteArray := unquoteBytes text.toUTF8

/-- `unquote(text)`: the text those bytes spell, with U+FFFD where they spell none (`decodeReplace`).
Python decodes each run of ASCII characters apart, escapes included, and keeps the characters between
as they are, which comes to the same: the first byte of such a character goes on no sequence, so one
cut short before it is given up there, as in `%E2%82` and then `é`. -/
def unquote (text : String) : String := decodeReplace (unquoteToBytes text)

/-- The bytes a key or a value of a query stands for: a `+` is a space, but `%2B` is a `+`. -/
def unquotePlusBytes (text : List Char) : ByteArray :=
  unquoteToBytes (String.ofList (text.map fun c => if c == '+' then ' ' else c))

/-- `unquote_plus(text)`. -/
def unquotePlus (text : String) : String := decodeReplace (unquotePlusBytes text.toList)

/-- The parts of a query between `&` (`;` separates nothing), empty ones left out, each a key and a
value on either side of its first `=`, as the bytes they stand for. A part without `=` is a key with an
empty value. Bytes that are not UTF-8 stay apart here, as in Python's `parse_qsl` with
`errors="surrogateescape"`, by which a replay compares addresses. -/
def parseQslBytes (query : String) : List (ByteArray × ByteArray) :=
  ((query.toList.splitOn '&').filter (!·.isEmpty)).map fun part =>
    let (key, value) := partition '=' part
    (unquotePlusBytes key, unquotePlusBytes (value.getD []))

/-- `parse_qsl(query, keep_blank_values=True)`: those keys and values as texts. -/
def parseQsl (query : String) : List (String × String) :=
  (parseQslBytes query).map fun (key, value) => (decodeReplace key, decodeReplace value)

end News.Url

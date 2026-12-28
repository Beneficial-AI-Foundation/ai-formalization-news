/-
Addresses as an error shows them (`news/net.py`, D65): `without_userinfo` and `shown_url`. An error of a
source goes to `meta.json`, which the site publishes, so the user name and password an address may hold
before its host are taken out.

Nothing else is. The query stays, so a source's address must not carry a key there (README); an address
without a scheme keeps its user name (`//u:p@h`), as does one whose scheme is not ASCII; and a line
break or another control character inside an address stays as it is, for `plain` or `quoted` to escape.
-/
import News.Unicode
import News.Text.Quote

namespace News.Text

open News.Json

/-- `ERROR_LIMIT`: the most characters of a source's error in `meta.json`. -/
def errorLimit : Nat := 300

/-- An ASCII letter. -/
def isLetter (point : UInt32) : Bool := (0x41 ≤ point && point ≤ 0x5A) || (0x61 ≤ point && point ≤ 0x7A)

/-- What may stand in an address's scheme: an ASCII letter or digit, `+`, `.` or `-`. -/
def isSchemePoint (point : UInt32) : Bool :=
  isLetter point || (0x30 ≤ point && point ≤ 0x39) || point == 0x2B || point == 0x2E || point == 0x2D

/-- Whether a code point ends the part of an address that names the host: `/`, `?` or `#`. -/
def endsHost (point : UInt32) : Bool := point == 0x2F || point == 0x3F || point == 0x23

/-- An address after its scheme and `://`, without what stands before the last `@` of its host part (and
that `@`). Without an `@` there, nothing is dropped. -/
def dropUser (rest : List UInt32) : List UInt32 :=
  let host := rest.takeWhile (!endsHost ·)
  (host.reverse.takeWhile (· != 0x40)).reverse ++ rest.drop host.length

/-- `without_userinfo` on code points. The scheme begins with a letter at the very start. -/
def dropUserinfo (url : List UInt32) : List UInt32 :=
  let scheme := url.takeWhile isSchemePoint
  let rest := url.drop scheme.length
  if scheme.head?.any isLetter && [0x3A, 0x2F, 0x2F].isPrefixOf rest then
    scheme ++ rest.take 3 ++ dropUser (rest.drop 3)
  else url

/-- White space, as `str.strip` takes it. (No surrogate is, nor is U+0000, which `charOf` gives for one.) -/
def isSpacePoint (point : UInt32) : Bool := Unicode.isSpace (charOf point)

/-- `strip` on code points. -/
def stripPoints (text : List UInt32) : List UInt32 :=
  ((text.dropWhile isSpacePoint).reverse.dropWhile isSpacePoint).reverse

/-- `without_userinfo`: an address without a user name or password before the host. After a scheme and
`://`, everything up to the last `@` before the next `/`, `?` or `#` is dropped. -/
def withoutUserinfo (url : String) : String := url.onPoints dropUserinfo

@[inherit_doc withoutUserinfo]
def _root_.News.Json.Decoded.withoutUserinfo (url : Decoded) : Decoded := url.onPoints dropUserinfo

/-- `shown_url`: an address for an error that is published: without white space at either end, then
without a user name or password, then cut by `clip` to `room` characters, so that the error keeps its
reason. -/
def shownUrl (url : String) (room : Nat := errorLimit) : String :=
  clip (withoutUserinfo (url.onPoints stripPoints)) room

@[inherit_doc shownUrl]
def _root_.News.Json.Decoded.shownUrl (url : Decoded) (room : Nat := errorLimit) : Decoded :=
  (url.onPoints stripPoints).withoutUserinfo.clip room

end News.Text

/-
Titles as they are compared (`news/dedup.py`): `normalize_title`, and `title_key`, by which one
story from two sources is recognised.
-/
import News.Hash.Sha1
import News.Unicode

namespace News.Text

/-- A character a normalised title keeps: `a` to `z` and `0` to `9`. -/
def isKept (c : Char) : Bool := c.isLower || c.isDigit

/-- A normalised title as far as it is read: what is written, and whether a character that is not
kept has come since the last kept one. -/
structure Normalized where
  out : String := ""
  gap : Bool := false

/-- One more ASCII character: in lower case it is kept, after a space if there was a gap, or it only
leaves a gap. No space comes first, and a gap at the end writes none. -/
def Normalized.add (n : Normalized) (c : Char) : Normalized :=
  let c := c.toLower
  if isKept c then { out := (if n.gap && !n.out.isEmpty then n.out.push ' ' else n.out).push c }
  else { n with gap := true }

/-- `normalize_title`: the ASCII characters of the title's NFKD form, in lower case, with every run
of anything but `a-z0-9` as one space, and none at either end. -/
def normalizeTitle (title : String) : String :=
  (title.foldl (fun n c => (Unicode.nfkdAscii c).foldl Normalized.add n) {}).out

/-- `title_key`: the first 16 hex digits of the normalised title's SHA-1, or `none` for a title too
short to compare safely, of fewer than 16 characters or 3 words. -/
def titleKey (title : String) : Option String :=
  let norm := normalizeTitle title
  let words := norm.foldl (fun n c => if c == ' ' then n + 1 else n) 1
  if norm.length < 16 || words < 3 then none else some ((Sha1.hex norm.toUTF8).take 16).toString

end News.Text

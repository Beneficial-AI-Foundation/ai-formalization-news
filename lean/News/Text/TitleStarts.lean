/-
`title_starts_with` (D53; `news/sources/feed.py`): whether a title starts with one of a list of
phrases, the rule of `exclude_title_starts`.

- Matched from the text's first character.
- ASCII letters match in either case; every other character matches only itself, so no Unicode
  case table is needed.
- `#` stands for one or more ASCII digits, and takes every one there is, never going back.
- If the phrase's last character is an ASCII letter, digit or `_`, or `#`, the next character of the
  text, if any, must not be an ASCII letter, digit or underscore (`a` matches `a#`, and `#` matches
  `0#`); any other phrase is a plain prefix (`a-` matches `a--b`).

Written as total definitions on lists of characters: one pass, no backtracking.
-/

namespace News.Text

/-- An ASCII digit. -/
def isDigit (c : Char) : Bool := '0' ≤ c && c ≤ '9'

/-- A word character of the rule: an ASCII letter or digit, or `_`. -/
def isWord (c : Char) : Bool :=
  ('a' ≤ c && c ≤ 'z') || ('A' ≤ c && c ≤ 'Z') || isDigit c || c == '_'

/-- An ASCII capital in lower case; any other character as it is. -/
def fold (c : Char) : Char :=
  if 'A' ≤ c && c ≤ 'Z' then Char.ofNat (c.toNat + 32) else c

/-- What is left of `text` after `phrase` matched at its start, or `none` when it does not. -/
def matchStart : List Char → List Char → Option (List Char)
  | [], text => some text
  | '#' :: phrase, text =>
    if (text.head?.map isDigit).getD false then matchStart phrase (text.dropWhile isDigit) else none
  | p :: phrase, t :: text => if fold t == fold p then matchStart phrase text else none
  | _ :: _, [] => none

/-- Whether `text` starts with `phrase` (see the module's description). -/
def startsWith (text phrase : List Char) : Bool :=
  match matchStart phrase text with
  | none => false
  | some rest =>
    let endsInWord := match phrase.getLast? with
      | some c => c == '#' || isWord c
      | none => false
    !(endsInWord && (rest.head?.map isWord).getD false)

/-- Whether `text` starts with one of `phrases`. -/
def titleStartsWith (text : String) (phrases : Array String) : Bool :=
  let t := text.toList
  phrases.any fun p => startsWith t p.toList

end News.Text

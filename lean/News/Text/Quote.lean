/-
Texts from a reply made safe to show in a warning, an error or a problem line (`news/util.py`, D65):
`quoted`, `plain`, `clip`, `path_segment` and `writable`.

Each escapes one code point at a time, by a rule of its own (`jsonEscape`, `plainEscape`,
`writableEscape`). In what they write, every backslash starts an escape: of six characters when a `u`
follows it, and of two otherwise. `clip` reads that, and never cuts inside one.
-/
import News.Json.Escape

namespace News.Text

open News.Json

/-- `LINK_LIMIT`: the most characters a quoted link or Zulip topic takes. -/
def linkLimit : Nat := 80
/-- `NAME_LIMIT`: the most characters a quoted key or id takes. -/
def nameLimit : Nat := 60
/-- `PATH_LIMIT` (`news/fetch.py`, `news/store.py`): the most characters of a field's path. -/
def pathLimit : Nat := 100

/-! ### Escapes -/

/-- A code point as `json.dumps` writes it in a text: `é` is `\u00e9`, a line break `\n`. -/
def jsonEscape (point : UInt32) : String := pushEscaped true "" point

/-- A code point as `plain` writes it: a backslash twice; a control character (U+0000 to U+001F,
U+007F to U+009F), U+2028, U+2029 and a surrogate as `\uXXXX`; any other as it is. -/
def plainEscape (point : UInt32) : String :=
  if point < 0x20 || (0x7F ≤ point && point ≤ 0x9F) || point == 0x2028 || point == 0x2029 || isSurrogate point then
    pushHex4 "" point.toNat
  else if point == 0x5C then "\\\\"
  else String.singleton (charOf point)

/-- A code point as `writable` writes it: a backslash twice, a surrogate as `\uXXXX`, any other as it
is. -/
def writableEscape (point : UInt32) : String :=
  if isSurrogate point then pushHex4 "" point.toNat
  else if point == 0x5C then "\\\\"
  else String.singleton (charOf point)

/-- `_fit`, written after `out`: the escaped form of the longest beginning of a text whose escaped form
has at most `room` characters. It ends at the first code point that does not fit, also when a later
one would. -/
def fit (escape : UInt32 → String) (out : String) (room : Nat) : List UInt32 → String
  | [] => out
  | point :: rest =>
    let e := escape point
    if e.length ≤ room then fit escape (out ++ e) (room - e.length) rest else out

/-- The escaped form of a text: all of it, or with a limit what `fit` keeps. -/
def escaped (escape : UInt32 → String) (limit : Option Nat) (text : List UInt32) : String :=
  match limit with
  | none => text.foldl (fun out point => out ++ escape point) ""
  | some room => fit escape "" room text

/-! ### The functions -/

/-- `quoted` of a text: in double quotes, as `json.dumps` writes it in ASCII. With a limit, the text is
cut first, to its longest beginning whose quoted form has at most `limit` characters, the quotes
included; below 2 not even the quotes fit, and the answer is `""` all the same, as in Python. -/
def quoted (text : Decoded) (limit : Option Nat := none) : String :=
  "\"" ++ escaped jsonEscape (limit.map (· - 2)) text.points ++ "\""

/-- `plain`: a server's words, kept as they are but for what `plainEscape` escapes. With a limit, their
longest beginning whose escaped form has at most `limit` characters. -/
def plain (text : Decoded) (limit : Option Nat := none) : String := escaped plainEscape limit text.points

/-- `writable`: a finished line that can be written as UTF-8 and in which every backslash starts an
escape. An escape already in it is escaped again: `\u00e9` reads `\\u00e9`. -/
def writable (text : Decoded) : String := escaped writableEscape none text.points

/-- How many characters the escape at the beginning of a text has, or 1 where none begins. -/
def stepLength : List UInt32 → Nat
  | 0x5C :: 0x75 :: _ => 6  -- `\u`
  | 0x5C :: _ => 2
  | _ => 1

theorem stepLength_pos (text : List UInt32) : 0 < stepLength text := by
  unfold stepLength; split <;> decide

/-- How many characters the longest run of whole escapes and other characters at the beginning of
`text` has, `room` at most, added to `kept`. The text is longer than `room`. -/
def wholeSteps (kept room : Nat) (text : List UInt32) : Nat :=
  let step := stepLength text
  if step ≤ room then wholeSteps (kept + step) (room - step) (text.drop step) else kept
termination_by room
decreasing_by have := stepLength_pos text; omega

/-- `clip` on code points. -/
def clipPoints (limit : Nat) (text : List UInt32) : List UInt32 :=
  if text.length ≤ limit then text else text.take (wholeSteps 0 limit text)

/-- `clip`: the text whole if it has at most `limit` characters, and otherwise its longest beginning of
at most `limit` that ends inside no escape. For a line made of several parts, each cut to its own
limit before. -/
def clip (text : String) (limit : Nat) : String := text.onPoints (clipPoints limit)

@[inherit_doc clip]
def _root_.News.Json.Decoded.clip (text : Decoded) (limit : Nat) : Decoded := text.onPoints (clipPoints limit)

/-- One step of the way to a place in a JSON value: a key of an object, or an index in an array. -/
inductive Step where
  | key (k : Decoded)
  | index (n : Nat)
  deriving BEq, Hashable, Inhabited

/-- `path_segment`: a step in a field's path. An index is its number; a key is escaped as in `quoted`,
without the quotes, except that an empty key or one that holds `/` keeps them, so that it is not taken
for no step or for two. A path is for reading, not for comparing: the key `0` and the index 0 read
alike, and so do two surrogates and the character of their pair. To compare, use `Step`s. -/
def pathSegment : Step → String
  | .index n => toString n
  | .key k =>
    let points := k.points
    let shown := escaped jsonEscape none points
    if points.isEmpty || points.contains 0x2F then "\"" ++ shown ++ "\"" else shown

end News.Text

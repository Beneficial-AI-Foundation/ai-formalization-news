/-
JSON values in two forms (D59; plan for phase 1, S2).

`Raw` is what the reader gives: objects keep their keys in file order, and every number and
text is kept as its lexeme, as written between its first and last character, escapes included.
A text can hold a lone surrogate escape (`"\ud800"`), which a Lean `String` cannot hold, so
turning lexemes into values is left to a policy (`News.Json.Policy`), which reports it.

`Value`, which a policy gives and the writers take, is in a module of its own (`News.Json.Value`).
-/
import News.Json.Lex
import News.Json.Value

namespace News.Json

/-- A JSON value as read. `num` holds a number's lexeme as written (`-0`, `1.50`, `1e400`), or one
of the constants `NaN`, `Infinity` and `-Infinity`, which Python's `json` reads too; `str` holds the
text between the quotes, escapes as written; `obj` holds the pairs in file order, each key as a
lexeme. The reader has already refused a key given twice in one object. -/
inductive Raw where
  | null
  | bool (b : Bool)
  | num (lexeme : String)
  | str (lexeme : String)
  | arr (items : Array Raw)
  | obj (fields : Array (String × Raw))
  deriving Inhabited

/-- A text lexeme decoded (see `Decoded`): an escaped surrogate pair is joined, as Python's `json` joins it,
and any other escaped surrogate stays alone. A lexeme with no backslash is already its text. -/
def decode (lexeme : String) : Decoded :=
  let bytes := lexeme.toUTF8
  if Read.hasEscape bytes 0 then .ofUnits (Read.textPoints bytes 0 #[]) else .text lexeme

/-- The text of a lexeme, or `none` when it holds a lone surrogate. -/
def decodeText? (lexeme : String) : Option String :=
  match decode lexeme with
  | .text s => some s
  | .units _ => none

end News.Json

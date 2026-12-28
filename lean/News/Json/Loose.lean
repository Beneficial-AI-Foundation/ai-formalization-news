/-
A JSON value as Python holds it after `json.loads`, and what a warning says of one (D65):
`unwritable_text` and `quoted` (`news/util.py`) and `json_text` (`news/fetch.py`).

`Raw` keeps texts and numbers as written, and `Value` holds only texts that can be written as UTF-8.
An item as a source built it is neither: its texts are decoded, and one of them may hold a surrogate,
which is what `unwritable_text` looks for.
-/
import News.Json.Float
import News.Text.Quote

namespace News.Json

open News.Text

/-- A JSON value as Python holds it after `json.loads`: texts decoded, a lone surrogate kept. Numbers
stay as written.

Whoever builds one promises that:
- the keys of an object are different as decoded texts, and stand in the order in which they first came
  (Python's `json` keeps the last value of a repeated key, in the place of the first);
- each text and key is made by `Decoded.ofUnits` or is a `String`, so equal ones have equal forms;
- a `num` is a JSON number as written, or `NaN`, `Infinity` or `-Infinity`, and has passed the reader's
  own rule for long whole numbers: Python's `json` refuses one of more than 4,300 digits. -/
inductive Loose where
  | null
  | bool (b : Bool)
  | num (lexeme : String)
  | str (d : Decoded)
  | arr (items : Array Loose)
  | obj (fields : Array (Decoded × Loose))
  deriving Inhabited

/-- A value in an object is smaller than the object, so a function may call itself on it. -/
theorem sizeOf_value {fields : Array (Decoded × Loose)} {key : Decoded} {value : Loose} (h : (key, value) ∈ fields) :
    sizeOf value < sizeOf fields := by
  have := Array.sizeOf_lt_of_mem h
  simp at this; omega

/-! ### A text that cannot be written -/

/-- The way to the first text that holds a surrogate, or `none`: a key counts too, and comes before its
value. Each part of the way is as it is shown; a key that cannot be written is the last, quoted and with
` (a key)` after it. The parts are made only on the way back from a find, as there is nearly always none. -/
def Loose.unwritable : Loose → Option (List String)
  | .str text => if text.hasSurrogate then some [] else none
  | .arr items => items.attach.zipIdx.findSome? fun (⟨item, _⟩, n) =>
    item.unwritable.map (pathSegment (.index n) :: ·)
  | .obj fields => fields.attach.findSome? fun ⟨(key, value), h⟩ =>
    have := sizeOf_value h
    if key.hasSurrogate then some [quoted key nameLimit ++ " (a key)"]
    else value.unwritable.map (pathSegment (.key key) :: ·)
  | _ => none

/-- `unwritable_text`: where the first text in `v` that holds a surrogate stands, as a path from `path` on
such as `authors/1` (see `Loose.unwritable`), or `none`. When `v` is itself such a text and there is no
path, it is `text`. -/
def unwritableText (v : Loose) (path : String := "") : Option String :=
  v.unwritable.map fun way =>
    match (if path.isEmpty then way else path :: way) with
    | [] => "text"
    | way => "/".intercalate way

/-! ### A value as JSON -/

/-- A number as `json.dumps` writes the one `json.loads` read. With a point or an exponent it is a double,
written by `repr`, one past a double's range as `Infinity` or `-Infinity`. Any other is a whole number
and stays as it stands, however large, except that `-0` is `0`; so do `NaN` and the two infinities. -/
def numberText (lexeme : String) : String :=
  if lexeme.any fun c => c == '.' || c == 'e' || c == 'E' then ((doubleOf? lexeme).map Float.jsonRepr).getD lexeme
  else if lexeme == "-0" then "0" else lexeme

/-- Whether `json.dumps` with `allow_nan=False` can write a number: a whole one of at most 4,300 digits, or
one with a point or an exponent that is finite as a double. -/
def canWriteNumber (lexeme : String) : Bool := (whole? pythonDigits lexeme).isSome || finiteAsDouble lexeme

/-- Whether it can write every number in a value. -/
def Loose.canWrite : Loose → Bool
  | .num lexeme => canWriteNumber lexeme
  | .arr items => items.attach.all fun ⟨item, _⟩ => item.canWrite
  | .obj fields => fields.attach.all fun ⟨(_, value), h⟩ => have := sizeOf_value h; value.canWrite
  | _ => true

/-- A value with the keys of its objects in code-point order, at every depth (`sort_keys`). Each key's code
points are worked out once, and not at each comparison. -/
def Loose.sortKeys : Loose → Loose
  | .arr items => .arr (items.attach.map fun ⟨item, _⟩ => item.sortKeys)
  | .obj fields =>
    let fields := fields.attach.map fun ⟨(key, value), h⟩ => have := sizeOf_value h; (key.points, key, value.sortKeys)
    .obj ((fields.mergeSort fun a b => pointsLe a.1 b.1).map (·.2))
  | v => v

/-- A value as `json.dumps` writes it in ASCII, after `out`: `comma` stands between the parts of an array
or object, and `colon` between a key and its value. -/
def Loose.pushJson (comma colon out : String) : Loose → String
  | .null => out ++ "null"
  | .bool b => out ++ (if b then "true" else "false")
  | .num lexeme => out ++ numberText lexeme
  | .str text => out ++ quoted text
  | .arr items =>
    let (out, _) := items.attach.foldl (init := (out ++ "[", "")) fun (out, gap) ⟨item, _⟩ =>
      (item.pushJson comma colon (out ++ gap), comma)
    out ++ "]"
  | .obj fields =>
    let (out, _) := fields.attach.foldl (init := (out ++ "{", "")) fun (out, gap) ⟨(key, value), h⟩ =>
      have := sizeOf_value h
      (value.pushJson comma colon (out ++ gap ++ quoted key ++ colon), comma)
    out ++ "}"

/-- `quoted` of a value that is not a text: as `json.dumps` writes it, `null` for a missing one. A limit
changes nothing there, so there is none. (Python can neither read nor write a whole number of more than
4,300 digits, so none occurs; this would write it as it stands.) -/
def quotedValue (v : Loose) : String := v.pushJson ", " ": " ""

/-- `json_text`: a value as compact JSON in ASCII, the keys of its objects in code-point order; or `?`, for
the whole value, when it holds a number `json.dumps` cannot write (`canWriteNumber`). The same value
always reads the same, whatever order a reply gave its keys. (A key given twice in one object does not
occur: see `Loose`.) -/
def jsonText (v : Loose) : String := if v.canWrite then v.sortKeys.pushJson "," ":" "" else "?"

end News.Json

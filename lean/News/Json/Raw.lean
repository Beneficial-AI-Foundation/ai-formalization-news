/-
JSON values in two forms (D59; plan for phase 1, S2).

`Raw` is what the reader gives: objects keep their keys in file order, and every number and
text is kept as its lexeme, as written between its first and last character, escapes included.
A text can hold a lone surrogate escape (`"\ud800"`), which a Lean `String` cannot hold, so
turning lexemes into values is left to a policy (`News.Json.Policy`), which reports it.

`Value` is what a policy gives and the writers take: texts are `String`s, and a number is a
whole number (`int`) or a double (`float`).
-/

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

/-- A JSON value after a policy: texts are `String`s and numbers are whole numbers or doubles.
`obj` keeps its pairs in the order given. -/
inductive Value where
  | null
  | bool (b : Bool)
  | int (n : Int)
  | float (x : Float)
  | str (s : String)
  | arr (items : Array Value)
  | obj (fields : Array (String × Value))
  deriving Inhabited

/-- A text decoded from its lexeme: `text` when it holds only Unicode scalar values, `units` (the
code points, with each surrogate that is not half of a pair kept as its own value) when it holds a
lone surrogate. Two lexemes name the same key exactly when their forms are equal, as Python's
`json` compares the texts it decoded (`"a"` and `"\u0061"` are one key). -/
inductive Decoded where
  | text (s : String)
  | units (u : Array UInt32)
  deriving BEq, Hashable, Inhabited

private def hexValue (b : UInt8) : Option UInt32 :=
  if 48 ≤ b && b ≤ 57 then some (b - 48).toUInt32
  else if 97 ≤ b && b ≤ 102 then some (b - 87).toUInt32
  else if 65 ≤ b && b ≤ 70 then some (b - 55).toUInt32
  else none

/-- The byte at `i`, or 0 past the end (0 is no hex digit and no backslash). -/
@[inline] private def byteAt (b : ByteArray) (i : Nat) : UInt8 := if h : i < b.size then b[i] else 0

/-- The four hex digits at `i` of `bytes`, as one UTF-16 code unit. -/
private def hex4 (bytes : ByteArray) (i : Nat) : Option UInt32 := do
  let a ← hexValue (byteAt bytes i)
  let b ← hexValue (byteAt bytes (i + 1))
  let c ← hexValue (byteAt bytes (i + 2))
  let d ← hexValue (byteAt bytes (i + 3))
  pure (((a <<< 12) ||| (b <<< 8)) ||| ((c <<< 4) ||| d))

private def isHigh (u : UInt32) : Bool := 0xD800 ≤ u && u ≤ 0xDBFF
private def isLow (u : UInt32) : Bool := 0xDC00 ≤ u && u ≤ 0xDFFF

/-- The code points of a text lexeme the reader accepted (valid UTF-8, no control character, every
escape well formed), with an escaped surrogate pair joined, as Python's `json` joins it, and any
other escaped surrogate kept alone. -/
partial def codePoints (lexeme : String) : Array UInt32 :=
  let bytes := lexeme.toUTF8
  let rec go (i : Nat) (acc : Array UInt32) : Array UInt32 :=
    if i ≥ bytes.size then acc
    else
      let b := byteAt bytes i
      if b == 92 then  -- a backslash
        let e := byteAt bytes (i + 1)
        match e with
        | 117 =>  -- \uXXXX, perhaps a pair
          match hex4 bytes (i + 2) with
          | none => acc  -- not reached: the reader checked every escape
          | some u =>
            if isHigh u && byteAt bytes (i + 6) == 92 && byteAt bytes (i + 7) == 117 then
              match hex4 bytes (i + 8) with
              | some v =>
                if isLow v then go (i + 12) (acc.push ((0x10000 : UInt32) + ((u - 0xD800) <<< 10) + (v - 0xDC00)))
                else go (i + 6) (acc.push u)
              | none => go (i + 6) (acc.push u)
            else go (i + 6) (acc.push u)
        | 98 => go (i + 2) (acc.push 8)
        | 102 => go (i + 2) (acc.push 12)
        | 110 => go (i + 2) (acc.push 10)
        | 114 => go (i + 2) (acc.push 13)
        | 116 => go (i + 2) (acc.push 9)
        | _ => go (i + 2) (acc.push e.toUInt32)  -- `"`, `\` and `/` stand for themselves
      else
        -- One UTF-8 character: its length from its first byte (the lexeme is valid UTF-8).
        let n := if b < 0x80 then 1 else if b < 0xE0 then 2 else if b < 0xF0 then 3 else 4
        let first : UInt32 :=
          if n == 1 then b.toUInt32
          else if n == 2 then (b &&& 0x1F).toUInt32
          else if n == 3 then (b &&& 0x0F).toUInt32
          else (b &&& 0x07).toUInt32
        let cp : UInt32 := (List.range (n - 1)).foldl
          (fun (c : UInt32) k => (c <<< 6) ||| ((byteAt bytes (i + 1 + k)) &&& 0x3F).toUInt32) first
        go (i + n) (acc.push cp)
  go 0 #[]

/-- A text lexeme decoded (see `Decoded`). A lexeme with no backslash is already its text. -/
def decode (lexeme : String) : Decoded :=
  if !lexeme.any (· == '\\') then .text lexeme
  else
    let cps := codePoints lexeme
    if cps.any (fun u => 0xD800 ≤ u && u ≤ 0xDFFF) then .units cps
    else .text (String.ofList (cps.toList.map fun u => Char.ofNat u.toNat))

/-- The text of a lexeme, or `none` when it holds a lone surrogate. -/
def decodeText? (lexeme : String) : Option String :=
  match decode lexeme with
  | .text s => some s
  | .units _ => none

end News.Json

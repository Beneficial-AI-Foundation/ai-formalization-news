/-
Number and text policies: from `Raw` to `Value` (D59; plan for phase 1, S2 and S4).

A policy decides, from lexemes alone, which numbers it takes and that every text and key holds no
lone surrogate (`check`), and then turns a value it took into a `Value` (`toValue`). The decision
never needs a double: whether a decimal is finite as a double is worked out exactly on its digits.

Policies of this build:
- `strict`, the archive's number rule (D51): a whole number of at most 18 digits, without a fraction
  or an exponent; `-0` reads as 0.
- `driverLine`, the driver's line (D56): `strict`, except that in a call of `rank_document` the
  `rank` of each item of the document (`args[0].items[*].rank`) may be any number a double holds,
  in any spelling (`1e18`, `1000000000000000000.0`); one past a double's range (`1e400`) is refused.
  Such a rank becomes a double only in `toValue`, which this build cannot do yet: decimal-to-double
  conversion comes with the data-file writers (phase 1b), and no function of this build takes a
  document, so `toValue` answers `notConverted` there.
-/
import News.Json.Raw

namespace News.Json

inductive Policy where
  | strict
  | driverLine
  deriving Repr, BEq

/-- Why a policy refused a value, or could not convert one. -/
inductive Problem where
  /-- A number the policy refuses, as written. -/
  | number (lexeme : String)
  /-- A text or a key holding a lone surrogate. -/
  | loneSurrogate
  /-- A number the policy takes but this build cannot turn into a value yet (a double; 1b). -/
  | notConverted (lexeme : String)
  deriving Repr, BEq

/-- Most digits of a whole number the archive keeps (D51; `COUNT_DIGITS` in `news/util.py`). -/
def countDigits : Nat := 18

private def digitsValue (s : List Char) : Nat :=
  s.foldl (fun n c => n * 10 + (c.toNat - 48)) 0

/-- The whole number a lexeme spells under the archive's rule: `-?(0|[1-9][0-9]*)` with at most 18
digits, `-0` as 0; `none` for anything else (a fraction, an exponent, more digits, a constant). A
lexeme longer than 19 bytes is refused by its length, before anything is built from it. -/
def strictWhole? (lexeme : String) : Option Int :=
  if lexeme.utf8ByteSize > countDigits + 1 then none else
  let cs := lexeme.toList
  let (neg, ds) := match cs with
    | '-' :: rest => (true, rest)
    | _ => (false, cs)
  if ds.isEmpty || ds.length > countDigits || !ds.all Char.isDigit then none
  else if ds.length > 1 && ds.head? == some '0' then none
  else
    let n : Int := digitsValue ds
    some (if neg then -n else n)

/-- 2^1024 − 2^970, written in decimal (309 digits): the least magnitude a decimal can have and
round to infinity as a double, ties to even (IEEE 754, section 7.4). -/
def overflowDigits : ByteArray := (toString (2 ^ 1024 - 2 ^ 970 : Nat)).toUTF8

/-- The cap on an exponent's magnitude: exact for every lexeme shorter than 10^18 − 400 bytes. -/
private def expCap : Nat := 10 ^ 18

@[inline] private def byteAt (b : ByteArray) (i : Nat) : UInt8 := if h : i < b.size then b[i] else 0
@[inline] private def isDigitByte (c : UInt8) : Bool := 48 ≤ c && c ≤ 57

/-- Whether a number lexeme the reader accepted is finite as a double, as Python's
`math.isfinite(float(lexeme))` says, decided on its digits with no double: a value whose
magnitude is at least 2^1024 − 2^970 rounds to infinity. `NaN` and the infinities are not.

One pass over the bytes, keeping only the count of significant digits, the count of fraction
digits, the exponent (capped) and the first 309 significant digits, so a long lexeme costs no more
memory than a short one. -/
def finiteAsDouble (lexeme : String) : Bool := Id.run do
  let b := lexeme.toUTF8
  let width := overflowDigits.size
  let mut i := if byteAt b 0 == 45 then 1 else 0
  if !isDigitByte (byteAt b i) then return false  -- NaN, Infinity, -Infinity
  -- The value is D × 10^(exp − fraction digits), D the digits of both parts without leading zeros.
  let mut significant := 0
  let mut head := ByteArray.emptyWithCapacity width
  let mut fraction := 0
  let mut inFraction := false
  while i < b.size do
    let c := byteAt b i
    if isDigitByte c then
      if significant > 0 || c != 48 then
        significant := significant + 1
        if head.size < width then head := head.push c
      if inFraction then fraction := fraction + 1
      i := i + 1
    else if c == 46 && !inFraction then
      inFraction := true
      i := i + 1
    else break
  let mut exp : Int := 0
  if byteAt b i == 101 || byteAt b i == 69 then
    i := i + 1
    let negative := byteAt b i == 45
    if negative || byteAt b i == 43 then i := i + 1
    let mut magnitude := 0
    while i < b.size && isDigitByte (byteAt b i) do
      magnitude := min expCap (magnitude * 10 + (byteAt b i - 48).toNat)
      i := i + 1
    exp := if negative then -(magnitude : Int) else magnitude
  if significant == 0 then return true
  let top : Int := significant + (exp - fraction)  -- 10^(top-1) ≤ value < 10^top
  if top < width then return true
  if top > width then return false
  -- The same number of integer digits as the threshold: compare digit by digit, the missing ones
  -- zeros; equal to the threshold, or above it by the digits left over, is infinite.
  for k in [0:width] do
    let d := byteAt head k
    let d := if k < head.size then d else 48
    let t := byteAt overflowDigits k
    if d < t then return true
    if d > t then return false
  return false

private partial def checkStrict : Raw → Except Problem Unit
  | .null | .bool _ => pure ()
  | .num l => if (strictWhole? l).isSome then pure () else throw (.number l)
  | .str l => if (decodeText? l).isSome then pure () else throw .loneSurrogate
  | .arr xs => xs.forM checkStrict
  | .obj fs => fs.forM fun (k, v) => do
      if (decodeText? k).isNone then throw .loneSurrogate
      checkStrict v

/-- The value of key `name` in `fields`, keys compared as decoded texts. -/
def field? (fields : Array (String × Raw)) (name : String) : Option Raw :=
  (fields.find? fun (k, _) => decodeText? k == some name).map (·.2)

/-- Whether `r` is a line calling `rank_document` (its `fn`, decoded, is that name). -/
def callsRankDocument (r : Raw) : Bool :=
  match r with
  | .obj fs =>
    match field? fs "fn" with
    | some (.str l) => decodeText? l == some "rank_document"
    | _ => false
  | _ => false

/-- One level of `driverLine`'s walk to the ranks: `onSpecial` takes the value of the field named
`special` (keys compared decoded), and `elsewhere` every other value. -/
private def walkFields (fs : Array (String × Raw)) (special : String) (onSpecial : Raw → Except Problem Unit)
    (elsewhere : Raw → Except Problem Unit) : Except Problem Unit :=
  fs.forM fun (k, v) => do
    match decodeText? k with
    | none => throw .loneSurrogate
    | some name => if name == special then onSpecial v else elsewhere v

private def checkRank (v : Raw) : Except Problem Unit :=
  match v with
  | .num l => if (strictWhole? l).isSome || finiteAsDouble l then pure () else throw (.number l)
  | other => checkStrict other

private def checkItem (v : Raw) : Except Problem Unit :=
  match v with
  | .obj fs => walkFields fs "rank" checkRank checkStrict
  | other => checkStrict other

private def checkItems (v : Raw) : Except Problem Unit :=
  match v with
  | .arr xs => xs.forM checkItem
  | other => checkStrict other

private def checkDocument (v : Raw) : Except Problem Unit :=
  match v with
  | .obj fs => walkFields fs "items" checkItems checkStrict
  | other => checkStrict other

private def checkArgs (v : Raw) : Except Problem Unit :=
  match v with
  | .arr xs => do
    for h : n in [0:xs.size] do
      if n == 0 then checkDocument xs[n] else checkStrict xs[n]
  | other => checkStrict other

/-- Whether `p` takes `r` (see the module's description), decided on lexemes alone. -/
def check (p : Policy) (r : Raw) : Except Problem Unit :=
  match p, r with
  | .driverLine, .obj fs => if callsRankDocument r then walkFields fs "args" checkArgs checkStrict else checkStrict r
  | _, _ => checkStrict r

private partial def convert (atRank : Bool) : Raw → Except Problem Value
  | .null => pure .null
  | .bool b => pure (.bool b)
  | .num l => match strictWhole? l with
    | some n => pure (.int n)
    | none => throw (if atRank && finiteAsDouble l then .notConverted l else .number l)
  | .str l => match decodeText? l with
    | some s => pure (.str s)
    | none => throw .loneSurrogate
  | .arr xs => return .arr (← xs.mapM (convert false))
  | .obj fs => return .obj (← fs.mapM fun (k, v) => do
      match decodeText? k with
      | some key => pure (key, ← convert false v)
      | none => throw .loneSurrogate)

private def convertFields (fs : Array (String × Raw)) (special : String) (onSpecial : Raw → Except Problem Value)
    (elsewhere : Raw → Except Problem Value) : Except Problem Value := do
  return .obj (← fs.mapM fun (k, v) => do
    match decodeText? k with
    | none => throw .loneSurrogate
    | some name => return (name, ← if name == special then onSpecial v else elsewhere v))

private def convertItem (v : Raw) : Except Problem Value :=
  match v with
  | .obj fs => convertFields fs "rank" (convert true) (convert false)
  | other => convert false other

private def convertItems (v : Raw) : Except Problem Value :=
  match v with
  | .arr xs => return .arr (← xs.mapM convertItem)
  | other => convert false other

private def convertDocument (v : Raw) : Except Problem Value :=
  match v with
  | .obj fs => convertFields fs "items" convertItems (convert false)
  | other => convert false other

private def convertArgs (v : Raw) : Except Problem Value :=
  match v with
  | .arr xs => return .arr (← xs.mapIdxM fun n x => if n == 0 then convertDocument x else convert false x)
  | other => convert false other

/-- `r` as a `Value` under `p`, by the same walk as `check`. Call it only after `check p r`
passed: then the only problem left is a rank that needs a double (`notConverted`), which this
build cannot convert yet. -/
def toValue (p : Policy) (r : Raw) : Except Problem Value :=
  match p, r with
  | .driverLine, .obj fs =>
    if callsRankDocument r then convertFields fs "args" convertArgs (convert false) else convert false r
  | _, _ => convert false r

end News.Json

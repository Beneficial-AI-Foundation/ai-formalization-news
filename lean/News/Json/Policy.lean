/-
Number and text policies: from `Raw` to `Value` (D59, D61; plan for phase 1, S2 and S4).

A policy decides, from lexemes alone, which numbers it takes and that every text and key holds no
lone surrogate (`check`), and then turns a value it took into a `Value` (`toValue`). The decision
never needs a double: whether a decimal is finite as a double is worked out exactly on its digits.

Policies of this build:
- `strict`, the archive's number rule (D51): a whole number of at most 18 digits, without a fraction
  or an exponent; `-0` reads as 0.
- `published`, for the files that hold doubles too (`news.json`, `hidden.json` and `meta.json`),
  reads numbers as Python's `json` does, anywhere in the file. A whole number stays whole up to the
  4,300 digits Python converts, and a longer one is refused: `meta.json` holds totals of the token
  counts a reply gives, for which `_count` in `news/claude.py` sets no limit, so D51's 18 digits do
  not hold there. A number with a fraction or an exponent is the double nearest to it (`doubleOf?`);
  one past a double's range is refused, as are `NaN` and the infinities.
- `driverLine`, the driver's line (D56): `strict`, except that in a call of `rank_document` the
  `rank` of each item of the document (`args[0].items[*].rank`) may be any number a double holds,
  in any spelling (`1e18`, `1000000000000000000.0`); one past a double's range (`1e400`) is refused.
  Such a rank becomes a double, a whole number of more than 18 digits included, as `_ranks_read` in
  `news/eval.py` reads it.
-/
import News.Json.Raw
import News.Json.Float

namespace News.Json

inductive Policy where
  | strict
  | published
  | driverLine
  deriving Repr, BEq

/-- Why a policy refused a value. -/
inductive Problem where
  /-- A number the policy refuses, as written. -/
  | number (lexeme : String)
  /-- A text or a key holding a lone surrogate. -/
  | loneSurrogate
  deriving Repr, BEq

/-- Most digits of a whole number the archive keeps (D51; `COUNT_DIGITS` in `news/util.py`). -/
def countDigits : Nat := 18

/-- Most digits of a whole number Python converts from or to text, unless it is told otherwise
(`sys.int_info.default_max_str_digits`); the sign does not count. -/
def pythonDigits : Nat := 4300

private def digitsValue (s : List Char) : Nat :=
  s.foldl (fun n c => n * 10 + (c.toNat - 48)) 0

/-- The whole number a lexeme spells, `-?(0|[1-9][0-9]*)` with at most `most` digits, `-0` as 0;
`none` for anything else (a fraction, an exponent, more digits, a constant). A lexeme longer than
`most` digits and a sign is refused by its length, before anything is built from it. -/
def whole? (most : Nat) (lexeme : String) : Option Int :=
  if lexeme.utf8ByteSize > most + 1 then none else
  let cs := lexeme.toList
  let (neg, ds) := match cs with
    | '-' :: rest => (true, rest)
    | _ => (false, cs)
  if ds.isEmpty || ds.length > most || !ds.all Char.isDigit then none
  else if ds.length > 1 && ds.head? == some '0' then none
  else
    let n : Int := digitsValue ds
    some (if neg then -n else n)

/-- The whole number a lexeme spells under the archive's rule (D51). -/
def strictWhole? (lexeme : String) : Option Int := whole? countDigits lexeme

/-- Which numbers a policy takes at one place of a value, and how it reads them. -/
inductive NumberRule where
  /-- Whole numbers of at most 18 digits. -/
  | whole
  /-- Whole numbers of at most 4,300 digits, and a number with a fraction or an exponent that is
  finite as a double. -/
  | decimal
  /-- Whole numbers of at most 18 digits, and any other number finite as a double, a longer whole
  one too. -/
  | rank
  deriving Repr, BEq

/-- Most digits of a number the rule keeps whole. -/
def NumberRule.digits : NumberRule → Nat
  | .decimal => pythonDigits
  | .whole | .rank => countDigits

/-- Whether the rule takes a number, decided on its lexeme alone. (What `decimal` does not keep whole
and a double holds has a fraction or an exponent, since 10^4300 is far past a double's range.) -/
def NumberRule.takes (rule : NumberRule) (lexeme : String) : Bool :=
  (whole? rule.digits lexeme).isSome || (rule != .whole && finiteAsDouble lexeme)

/-- The value of a number the rule takes, whole or the double nearest to it; `none` for any other. -/
def NumberRule.value? (rule : NumberRule) (lexeme : String) : Option Value :=
  match whole? rule.digits lexeme with
  | some n => some (.int n)
  | none => if rule == .whole then none else ((doubleOf? lexeme).filter Float.isFinite).map .float

/-- The rule a policy takes numbers by, everywhere but at the ranks of a `driverLine`. -/
def Policy.rule : Policy → NumberRule
  | .published => .decimal
  | .strict | .driverLine => .whole

/-- Whether `rule` takes every number of a value, and every text and key has a value. -/
private partial def checkAll (rule : NumberRule) : Raw → Except Problem Unit
  | .null | .bool _ => pure ()
  | .num l => if rule.takes l then pure () else throw (.number l)
  | .str l => if (decodeText? l).isSome then pure () else throw .loneSurrogate
  | .arr xs => xs.forM (checkAll rule)
  | .obj fs => fs.forM fun (k, v) => do
      if (decodeText? k).isNone then throw .loneSurrogate
      checkAll rule v

private def checkStrict : Raw → Except Problem Unit := checkAll .whole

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
  | .num _ => checkAll .rank v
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
  | _, _ => checkAll p.rule r

private partial def convertAll (rule : NumberRule) : Raw → Except Problem Value
  | .null => pure .null
  | .bool b => pure (.bool b)
  | .num l => match rule.value? l with
    | some v => pure v
    | none => throw (.number l)
  | .str l => match decodeText? l with
    | some s => pure (.str s)
    | none => throw .loneSurrogate
  | .arr xs => return .arr (← xs.mapM (convertAll rule))
  | .obj fs => return .obj (← fs.mapM fun (k, v) => do
      match decodeText? k with
      | some key => pure (key, ← convertAll rule v)
      | none => throw .loneSurrogate)

private def convert : Raw → Except Problem Value := convertAll .whole

private def convertFields (fs : Array (String × Raw)) (special : String) (onSpecial : Raw → Except Problem Value)
    (elsewhere : Raw → Except Problem Value) : Except Problem Value := do
  return .obj (← fs.mapM fun (k, v) => do
    match decodeText? k with
    | none => throw .loneSurrogate
    | some name => return (name, ← if name == special then onSpecial v else elsewhere v))

private def convertRank (v : Raw) : Except Problem Value :=
  match v with
  | .num _ => convertAll .rank v
  | other => convert other

private def convertItem (v : Raw) : Except Problem Value :=
  match v with
  | .obj fs => convertFields fs "rank" convertRank convert
  | other => convert other

private def convertItems (v : Raw) : Except Problem Value :=
  match v with
  | .arr xs => return .arr (← xs.mapM convertItem)
  | other => convert other

private def convertDocument (v : Raw) : Except Problem Value :=
  match v with
  | .obj fs => convertFields fs "items" convertItems convert
  | other => convert other

private def convertArgs (v : Raw) : Except Problem Value :=
  match v with
  | .arr xs => return .arr (← xs.mapIdxM fun n x => if n == 0 then convertDocument x else convert x)
  | other => convert other

/-- `r` as a `Value` under `p`, by the same walk as `check`. It refuses what `check p` refuses, so
after `check p r` passed it gives a value. -/
def toValue (p : Policy) (r : Raw) : Except Problem Value :=
  match p, r with
  | .driverLine, .obj fs =>
    if callsRankDocument r then convertFields fs "args" convertArgs convert else convert r
  | _, _ => convertAll p.rule r

end News.Json

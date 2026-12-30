/-
Numbers as JSON spells them (D61, D65; plan for phase 1, S2 and S3): the whole number a lexeme spells
(`whole?`); and doubles and decimals: Python's `repr` of a float (`Float.pyRepr`), and the double
nearest to a decimal, as Python's `float` reads it (`Float.ofDecimal`, and `doubleOf?` on a JSON
number's lexeme).

These two are exact: they work on whole numbers of any size (`Nat`, `Int`) taken from and turned into
the double's bits (`Float.toBits`, `Float.ofBits`), with no arithmetic on doubles and no
`Float.toString`, whose format could not be checked. A finite double is `m × 2^e` with
`m < 2^53` and `e ≥ -1074`.

They are bounded too: no number is built whose size the lexeme does not need. An exponent past a
double's range decides the result at once, and of a long lexeme the first 800 significant digits
and whether a later one is not zero are enough (`keptDigits`).
-/
namespace News.Json

/-! ### Whole numbers -/

/-- Most digits of a whole number Python converts from or to text, unless it is told otherwise
(`sys.int_info.default_max_str_digits`); the sign does not count. -/
def pythonDigits : Nat := 4300

/-- Most digits of a whole number the archive keeps (D51; `COUNT_DIGITS` in `news/util.py`). -/
def countDigits : Nat := 18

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

/-! ### A number's lexeme taken apart -/

/-- How many significant digits of a decimal are kept. Rounding needs only to know on which side of
a halfway point (the middle of two neighbouring doubles) the decimal lies. A halfway point is a
whole number below 2^54 times 2^k, with k at least -1075, so it has at most 768 significant digits:
no halfway point lies strictly between two decimals that share their first 800. -/
def keptDigits : Nat := 800

/-- The cap on an exponent's magnitude: exact for every lexeme shorter than 10^18 − 400 bytes. -/
private def expCap : Nat := 10 ^ 18

/-- A decimal by its significant digits: its magnitude is `0.d₁d₂d₃… × 10^top`, `d₁` not zero. -/
structure Decimal where
  negative : Bool
  /-- The first `keptDigits` significant digits, in ASCII; empty when the number is zero. -/
  digits : ByteArray
  /-- Whether a digit after those is not zero. -/
  more : Bool
  top : Int

@[inline] private def byteAt (b : ByteArray) (i : Nat) : UInt8 := if h : i < b.size then b[i] else 0
@[inline] private def isDigitByte (c : UInt8) : Bool := 48 ≤ c && c ≤ 57

/-- Byte `i` of a text's UTF-8, read in place; 0 past its end. -/
@[inline] private def textByte (s : String) (i : Nat) : UInt8 :=
  if h : i < s.utf8ByteSize then s.getUTF8Byte ⟨i⟩ h else 0

/-- A JSON number taken apart; `none` for a text that is not one from its first byte to its last,
`-?(0|[1-9][0-9]*)([.][0-9]+)?([eE][+-]?[0-9]+)?`, and so for `NaN` and the infinities. One pass over
the text's own bytes, which keeps counts and the first `keptDigits` significant digits. (Each run of
digits is a loop over the bytes left, which ends at the first that is no digit.) -/
def Decimal.ofLexeme? (lexeme : String) : Option Decimal := Id.run do
  let negative := textByte lexeme 0 == 45
  let mut i := if negative then 1 else 0
  if textByte lexeme i == 48 && isDigitByte (textByte lexeme (i + 1)) then return none
  -- The value is D × 10^(exp − fraction digits), D the digits of both parts without leading zeros.
  let mut significant := 0
  let mut digits := ByteArray.empty
  let mut more := false
  let mut fraction := 0
  for inFraction in [false, true] do
    if inFraction then
      if textByte lexeme i != 46 then break
      i := i + 1
    if !isDigitByte (textByte lexeme i) then return none
    for _ in [i:lexeme.utf8ByteSize] do
      let c := textByte lexeme i
      if !isDigitByte c then break
      if significant > 0 || c != 48 then
        significant := significant + 1
        if digits.size < keptDigits then digits := digits.push c
        else if c != 48 then more := true
      if inFraction then fraction := fraction + 1
      i := i + 1
  let mut exp : Int := 0
  if textByte lexeme i == 101 || textByte lexeme i == 69 then
    i := i + 1
    let below := textByte lexeme i == 45
    if below || textByte lexeme i == 43 then i := i + 1
    if !isDigitByte (textByte lexeme i) then return none
    let mut magnitude := 0
    for _ in [i:lexeme.utf8ByteSize] do
      let c := textByte lexeme i
      if !isDigitByte c then break
      if magnitude < expCap then magnitude := min expCap (magnitude * 10 + (c - 48).toNat)
      i := i + 1
    exp := if below then -(magnitude : Int) else magnitude
  if i != lexeme.utf8ByteSize then return none
  return some { negative, digits, more, top := significant + (exp - fraction) }

/-! ### Whether a decimal is finite as a double -/

/-- 2^1024 − 2^970, written in decimal (309 digits): the least magnitude a decimal can have and
round to infinity as a double, ties to even (IEEE 754, section 7.4). -/
def overflowDigits : ByteArray := (toString (2 ^ 1024 - 2 ^ 970 : Nat)).toUTF8

/-- Whether a JSON number is finite as a double, as Python's `math.isfinite(float(lexeme))` says,
decided on its digits with no double: a value whose magnitude is at least 2^1024 − 2^970 rounds to
infinity. False for a text that is not a JSON number, `NaN` and the infinities among them. -/
def finiteAsDouble (lexeme : String) : Bool := Id.run do
  let some d := Decimal.ofLexeme? lexeme | return false
  let width := overflowDigits.size
  if d.digits.isEmpty || d.top < width then return true
  if d.top > width then return false
  -- As many integer digits as the threshold: compare digit by digit, the missing ones zeros; equal
  -- to the threshold, or above it by the digits left over, is infinite.
  for k in [0:width] do
    let c := if k < d.digits.size then byteAt d.digits k else 48
    let t := byteAt overflowDigits k
    if c < t then return true
    if c > t then return false
  return false

/-! ### From a decimal to a double -/

/-- The bits of positive infinity: every finite magnitude's bits are below them. -/
private def infinityBits : Nat := 0x7FF * 2 ^ 52

/-- The bits of the double nearest to `digits × 10^exponent`, a tie to the even one. -/
private def magnitudeBits (digits : Nat) (exponent : Int) : Nat :=
  if digits == 0 then 0
  else if exponent > 308 then infinityBits  -- at least 10^309
  -- Below 2^(log2 digits + 1) × 8^exponent, and so below half the least double, 2^-1075.
  else if (digits.log2 : Int) + 1 + 3 * exponent ≤ -1075 then 0
  else
    -- The value is num / den, and 2^log ≤ num / den < 2^(log + 1).
    let num := digits * 10 ^ exponent.toNat
    let den := 10 ^ (-exponent).toNat
    let guess : Int := (num.log2 : Int) - den.log2
    let log := if num * 2 ^ (-guess).toNat < den * 2 ^ guess.toNat then guess - 1 else guess
    -- In units of 2^e, the spacing of the doubles there, rounded once to a whole number.
    let e := max (-1074) (log - 52)
    let n := num * 2 ^ (-e).toNat
    let d := den * 2 ^ e.toNat
    let q := n / d
    let twice := 2 * (n % d)
    let m := if twice > d || (twice == d && q % 2 == 1) then q + 1 else q
    -- A subnormal has e = -1074 and m < 2^52. A normal double's exponent field is e + 1075, and
    -- its leading bit, 2^52, which the bits leave out, adds the one missing here; so does the
    -- carry when m was rounded up to 2^53.
    min infinityBits ((e + 1074).toNat * 2 ^ 52 + m)

/-- The double nearest to `± digits × 10^exponent`, exactly, a tie going to the one whose last bit
is 0: an infinity from 2^1024 − 2^970 on, and a zero up to 2^-1075, each with the sign given. -/
def _root_.Float.ofDecimal (negative : Bool) (digits : Nat) (exponent : Int) : Float :=
  let sign : UInt64 := if negative then 0x8000000000000000 else 0
  Float.ofBits (sign ||| (magnitudeBits digits exponent).toUInt64)

/-- The double Python's `float` reads from a JSON number (an infinity past a double's range; `-0.0`
keeps its sign); `none` for a text that is not one, `NaN` and the infinities among them. -/
def doubleOf? (lexeme : String) : Option Float :=
  (Decimal.ofLexeme? lexeme).map fun d =>
    let kept := d.digits.foldl (fun n c => n * 10 + (c - 48).toNat) 0
    let exponent : Int := d.top - (d.digits.size : Int)
    -- A 1 after the kept digits stands for the digits left out: it lies on the same side of every
    -- halfway point as they do (`keptDigits`).
    if d.more then Float.ofDecimal d.negative (kept * 10 + 1) (exponent - 1)
    else Float.ofDecimal d.negative kept exponent

/-! ### From a double to its shortest decimal -/

/-- The search for `shortest`, from the power `p` down: the multiples of 10^p on both sides of
`value`, until one of them is between `low` and `high` (the ends too, when `closed`). The numbers
are in units of 10^p / `unit`. When both are, the nearer is taken, or the even one at a tie. -/
private def search (closed : Bool) (unit : Nat) : Nat → (low value high : Nat) → Int → Nat × Int
  | 0, _, value, _, p => (value / unit, p)  -- not reached: 17 digits always read back
  | steps + 1, low, value, high, p =>
    let below := value / unit
    let above := below + 1
    let readsBack (d : Nat) : Bool :=
      if closed then low ≤ d * unit && d * unit ≤ high else low < d * unit && d * unit < high
    let left := value - below * unit
    let right := above * unit - value
    match readsBack below, readsBack above with
    | true, true => (if left < right || (left == right && below % 2 == 0) then below else above, p)
    | true, false => (below, p)
    | false, true => (above, p)
    | false, false => search closed unit steps (10 * low) (10 * value) (10 * high) (p - 1)

/-- The decimal `d × 10^p` with the fewest digits that reads back as the double `m × 2^e`, and of
those the nearest to it, a tie going to the even `d`.

It takes the one pair (m, e) a positive finite double's bits give, as `Float.pyRepr` passes it:
2^52 ≤ m < 2^53 and -1074 ≤ e ≤ 971 for a normal double, 0 < m < 2^52 and e = -1074 for a
subnormal one. Another pair of the same value (1 and -2 for 0.25) has a wrong idea of how far the
neighbours are, and gives a decimal that reads back as another double.

The decimals that read back as a double are those between the halfway points to its two
neighbours, and the halfway points too when `m` is even, since a tie goes to the even one. The
neighbour below a power of two is half as far as the one above. -/
private def shortest (m : Nat) (e : Int) : Nat × Int :=
  -- In quarters of 2^e.
  let value := 4 * m
  let high := value + 2
  let low := if m == 2 ^ 52 && e > -1074 then value - 1 else value - 2
  -- A power of ten above `high`: 0.30103 is just over log10 2. The search ends within 19 steps, at
  -- 17 digits.
  let p : Int := (m.log2 + e + 1) * 30103 / 100000 + 1
  let scale := 2 ^ (e - 2).toNat * 10 ^ (-p).toNat
  let unit := 2 ^ (2 - e).toNat * 10 ^ p.toNat
  search (m % 2 == 0) unit 20 (low * scale) (value * scale) (high * scale) p

/-- `digits × 10^p` as Python's `repr` lays a float out: with an exponent of at least two digits
when the value is below 1e-4 or from 1e16 on (`1e-05`, `1.5e+16`), and otherwise in full, with a
`.0` on a whole number. -/
private def layOut (digits : String) (p : Int) : String :=
  let n := digits.length
  let zeros (k : Nat) := "".pushn '0' k
  let point : Int := n + p  -- how many digits stand before the point; below 0, zeros after it
  if -4 < point && point ≤ 16 then
    if point ≤ 0 then "0." ++ zeros (-point).toNat ++ digits
    else if point ≥ n then digits ++ zeros (point - n).toNat ++ ".0"
    else (digits.take point.toNat).toString ++ "." ++ (digits.drop point.toNat).toString
  else
    let exponent := point - 1
    let size := toString exponent.natAbs
    (digits.take 1).toString ++ (if n > 1 then "." ++ (digits.drop 1).toString else "")
      ++ (if exponent < 0 then "e-" else "e+") ++ (if size.length < 2 then "0" ++ size else size)

/-- Python's `repr` of a float: the fewest digits that read back as the same double (`shortest`),
with the sign of a negative zero; `inf`, `-inf` and `nan` for the rest. -/
def _root_.Float.pyRepr (x : Float) : String :=
  let bits := x.toBits.toNat
  let sign := if bits ≥ 2 ^ 63 then "-" else ""
  let field : Nat := bits / 2 ^ 52 % 2 ^ 11
  let fraction : Nat := bits % 2 ^ 52
  if field == 0x7FF then (if fraction == 0 then sign ++ "inf" else "nan")
  else if field == 0 && fraction == 0 then sign ++ "0.0"
  else
    let (d, p) := if field == 0 then shortest fraction (-1074) else shortest (2 ^ 52 + fraction) ((field : Int) - 1075)
    sign ++ layOut (toString d) p

/-- A double as Python's `json.dumps` writes it: its `repr`, but for the three that are not finite. -/
def _root_.Float.jsonRepr (x : Float) : String :=
  match x.pyRepr with
  | "nan" => "NaN"
  | "inf" => "Infinity"
  | "-inf" => "-Infinity"
  | s => s

end News.Json

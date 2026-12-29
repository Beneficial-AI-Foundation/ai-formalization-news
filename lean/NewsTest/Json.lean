/-
Tests of doubles, the `published` policy and the JSON writers (D61), against goldens Python wrote
(`lean/scripts/goldens.py`) and, for the policy, cases built here.
-/
import News
import NewsTest.Util
import NewsTest.Units

namespace NewsTest.Json

open News.Json News.Eval NewsTest.Units

/-- The double whose bits are `n`. -/
def ofBits (n : Nat) : Float := Float.ofBits n.toUInt64

/-- The number a text of hex digits spells. -/
def hexNat? (s : String) : Option Nat := do
  let bytes ← unhex s
  if bytes.isEmpty then none
  pure (bytes.foldl (fun n b => n * 256 + b.toNat) 0)

/-- A double's bits, in hex, for a message. -/
def showBits (x : Float) : String := "0x" ++ String.ofList (Nat.toDigits 16 x.toBits.toNat)

def short (s : String) : String := if s.length > 60 then s!"{s.take 60}… ({s.length} characters)" else s

/-- `Float.pyRepr` against Python's `repr`, and the text `repr` gives read back to the same bits. -/
def floatRepr (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 8000) s!"float-repr.txt has {rows.size} lines"
  for r in rows do
    match r[0]?.bind hexNat?, r[1]? with
    | some bits, some text =>
      let x := ofBits bits
      c := c.check (x.pyRepr == text) s!"pyRepr {showBits x}: Lean {x.pyRepr}, Python {text}"
      c := c.check ((doubleOf? text).any (·.toBits == x.toBits))
        s!"doubleOf? {text}: Lean {(doubleOf? text).map showBits}, not {showBits x}"
    | _, _ => c := c.check false s!"float-repr.txt: not bits and a repr: {r}"
  for (bits, text) in [(0x7FF0000000000000, "inf"), (0xFFF0000000000000, "-inf"), (0x7FF8000000000000, "nan"),
      -- A NaN with its sign bit set, and a signalling one: `nan` as in Python (`toBits` gives every NaN
      -- the same bits).
      (0xFFF8000000000000, "nan"), (0x7FF0000000000001, "nan")] do
    c := c.check ((ofBits bits).pyRepr == text) s!"pyRepr of 0x{String.ofList (Nat.toDigits 16 bits)}: {(ofBits bits).pyRepr}, not {text}"
  return c

/-- `doubleOf?`, and so `Float.ofDecimal`, against Python's `float`; and `finiteAsDouble`, which
decides the same question without a double, against both. -/
def floatRead (golden rankFinite : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 700) s!"float-read.txt has {rows.size} lines"
  for r in rows do
    match r[0]?, r[1]?.bind hexNat? with
    | some lexeme, some bits =>
      let got := doubleOf? lexeme
      c := c.check (got.any (·.toBits.toNat == bits))
        s!"doubleOf? {short lexeme}: Lean {got.map showBits}, Python {showBits (ofBits bits)}"
      c := c.check (finiteAsDouble lexeme == (ofBits bits).isFinite) s!"finiteAsDouble {short lexeme}"
      for rule in [NumberRule.whole, .decimal, .rank] do
        c := c.check (rule.takes lexeme == (rule.value? lexeme).isSome) s!"takes and value? differ on {short lexeme}, {repr rule}"
    | _, _ => c := c.check false "float-read.txt: not a lexeme and bits"
  for r in (splitLines rankFinite).map fields do
    let lexeme := r[0]?.getD ""
    c := c.check ((doubleOf? lexeme).any Float.isFinite == finiteAsDouble lexeme)
      s!"doubleOf? and finiteAsDouble differ on {short lexeme}"
  -- What is not a JSON number from its first byte to its last has no double, whoever asks.
  for text in ["NaN", "Infinity", "-Infinity", "", "-", "+1", "01", "-01", "00", "01.5", "1.", "-1.", ".5", "-.5", "1.e5",
      "1e", "1E", "1e+", "1e-", "1.5e", "1.2.3", "1e5.0", "1e5e5", "1.5abc", "1a", "1e5 ", " 1.5", "1.5\x00", "--1", "0x10",
      "1_0.5", "1,5", "\u0661.5"] do
    c := c.check (doubleOf? text).isNone s!"doubleOf? {text.quote}"
    c := c.check (!finiteAsDouble text) s!"finiteAsDouble {text.quote}"
    for rule in [NumberRule.whole, .decimal, .rank] do
      c := c.check (!rule.takes text && (rule.value? text).isNone) s!"{repr rule} takes {text.quote}"
  -- `ofDecimal` itself, with exponents no lexeme's digits come with.
  for (negative, digits, exponent, bits) in [(false, 0, (10 : Int) ^ 30, 0), (true, 0, 5, 0x8000000000000000),
      (false, 1, 10 ^ 30, 0x7FF0000000000000), (true, 1, 10 ^ 30, 0xFFF0000000000000), (false, 1, -10 ^ 30, 0),
      (true, 1, -10 ^ 30, 0x8000000000000000), (false, 10 ^ 1000, -1000, 0x3FF0000000000000),
      (false, 15, -1, 0x3FF8000000000000)] do
    c := c.check ((Float.ofDecimal negative digits exponent).toBits.toNat == bits)
      s!"ofDecimal {negative} {short (toString digits)} {exponent}"
  return c

/-- Lexemes of 2,000,000 digits: decided from their first 800 significant ones. (A function, so that
the test program does not work it out when it starts, before a round trip.) -/
def largeDecimals (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let zeros := "".pushn '0' 2000000
  let nines := "".pushn '9' 2000000
  for (name, lexeme, bits) in [
      ("1.000…0", "1." ++ zeros, 0x3FF0000000000000),
      ("0.999…9", "0." ++ nines, 0x3FF0000000000000),
      ("0.000…01", "0." ++ zeros ++ "1", 0),
      ("-0.000…01", "-0." ++ zeros ++ "1", 0x8000000000000000),
      ("1000…0.0", "1" ++ zeros ++ ".0", 0x7FF0000000000000),
      ("0.000…01e2000001", "0." ++ zeros ++ "1e2000001", 0x3FF0000000000000),
      ("1000…0e-2000000", "1" ++ zeros ++ "e-2000000", 0x3FF0000000000000),
      -- 2^53 + 1 is halfway between two doubles: a tie, and then just above it.
      ("2^53 + 1 and zeros", "9007199254740993." ++ zeros, 0x4340000000000000),
      ("2^53 + 1, zeros and a 1", "9007199254740993." ++ zeros ++ "1", 0x4340000000000001),
      -- An exponent of 2,000,000 digits is capped as it is read.
      ("1e999…9", "1e" ++ nines, 0x7FF0000000000000),
      ("1e-999…9", "1e-" ++ nines, 0)] do
    c := c.check ((doubleOf? lexeme).any (·.toBits.toNat == bits)) s!"doubleOf? {name}, 2,000,000 digits"
  return c

/-- The values of `SHAPES` in `lean/scripts/goldens.py`, by name, built here without the reader. -/
def shapes : Array (String × Value) :=
  let nan := .float (ofBits 0x7FF8000000000000)
  let one (key : String) (v : Value) : Value := .obj #[(key, v)]
  #[
  ("double_zero", .float (ofBits 0)),
  ("double_negative_zero", .float (ofBits 0x8000000000000000)),
  ("double_whole", .float (ofBits 0x401C000000000000)),
  ("double_small", .float (Float.ofDecimal false 12 (-6))),
  ("double_rank", .float (Float.ofDecimal false 20810716021 (-6))),
  ("double_large", .float (Float.ofDecimal false 1 16)),
  ("double_nested", .arr #[.float (ofBits 0x3FE0000000000000),
    .obj #[("rank", .float (ofBits 0xBFF8000000000000)), ("n", .int 3)]]),
  ("nan", nan),
  ("infinities", .arr #[.float (ofBits 0x7FF0000000000000), .float (ofBits 0xFFF0000000000000)]),
  ("nan_nested", one "a" (.arr #[one "b" nan])),
  ("containers", .obj #[("a", .arr #[]), ("b", .obj #[]),
    ("c", .arr #[.arr #[], .obj #[], .arr #[.arr #[]], .arr #[.obj #[]], .obj #[("x", .obj #[]), ("y", .arr #[])]]),
    ("d", .arr #[.int 1, .arr #[.int 2, .arr #[.int 3, .int 4]], one "k" (.arr #[.int 5, one "l" .null])]),
    ("e", one "f" (one "g" (one "h" (.bool true))))]),
  ("array_of_one", .arr #[.arr #[.arr #[.int 1]]]),
  ("texts_raw", .arr #[.str (cps [0x7F]), .str (cps [0x80, 0x9F, 0xA0]), .str (cps [0x2028, 0x2029]),
    .str (cps [0xFEFF, 0xFFFF]), .str (cps [0x1F600]), .str (cps [0x1F, 32, 8, 12, 10, 13, 9, 34, 92, 47])]),
  ("keys_code_points", .obj #[(cps [0x10000], .int 1), (cps [0xFFFF], .int 2), (cps [0xE000], .int 3),
    (cps [0xD7FF], .int 4), (cps [0x10FFFF], .int 5), ("z", .int 6), (cps [0x7F], .int 7), (cps [0xE9], .int 8),
    (cps [0x65, 0x301], .int 9), ("e", .int 10), ("Z", .int 11), ("", .int 12), ("a b", .int 13), ("a", .int 14),
    ("ab", .int 15), ("10", .int 16), ("9", .int 17), (cps [0x2028], .int 18), ("\n", .int 19), ("\"", .int 20)]),
  ("keys_at_depth", .obj #[
    ("b", .obj #[("d", .int 1), ("c", .obj #[("f", .int 2),
      ("e", .arr #[.obj #[("h", .int 3), ("g", .obj #[("j", .int 4), ("i", .int 5)])]])])]),
    ("a", .arr #[.arr #[.obj #[("l", .int 6), ("k", .int 7)]], .obj #[("n", .int 8), ("m", .int 9)]])])
]

/-- The three writers on the same values, each against Python's text. -/
def writers (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  let cases := writerCases ++ shapes
  c := c.check (rows.size == cases.size) s!"json-writers.txt has {rows.size} lines, the Lean cases {cases.size}"
  for (name, v) in cases do
    match rows.find? (·[0]? == some name) with
    | some #[_, oneLine, data, cache] =>
      let got := match line v with
        | .ok text => text
        | .error .notFinite => "refused"
      c := c.check (got == oneLine) s!"line {name}: wrote {got}, Python {oneLine}"
      for (writer, got, want) in [("dumpJson", dumpJson v, data), ("cacheJson", cacheJson v, cache)] do
        c := c.check (unhex want == some got.toUTF8)
          s!"{writer} {name}: wrote {got.quote}, Python {((unhex want).map display).map String.quote}"
    | _ => c := c.check false s!"json-writers.txt: no line of four fields named {name}"
  return c

/-- A made-up `http_cache.json`: read in the order its keys were added and written back so by
`dumpJson`, and sorted at every depth and in ASCII by `cacheJson`. -/
def httpCache (state written : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let value := do
    let raw ← (read state maxDepth).toOption
    (toValue .strict raw).toOption
  let some v := value | return c.check false "http-cache-state.json could not be read"
  c := c.check ((dumpJson v).toUTF8 == state) "dumpJson gives http-cache-state.json back"
  c := c.check ((cacheJson v).toUTF8 == written) "cacheJson gives http-cache.json"
  return c

/-- The driver's lines become values as Python's `read_call` reads them: `toValue` takes every line
Python took, and written back its arguments are Python's, ranks that are doubles included. -/
def driverValues (lines golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let lines := splitLines lines
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 100) s!"driver-values.txt has {rows.size} lines"
  for r in rows do
    let some number := r[0]?.bind String.toNat? | c := c.check false "driver-values.txt: no line number"
    let args := do
      let bytes ← ((lines[number - 1]?.map fields).bind (·[0]?)).bind unhex
      let raw ← (read bytes maxDepth).toOption
      if (check .driverLine raw).toOption.isNone then none
      let .obj fs ← (toValue .driverLine raw).toOption | none
      let (_, v) ← fs.find? (·.1 == "args")
      (line v).toOption
    c := c.check (args == r[1]?) s!"driver-lines.txt line {number}: the arguments read as {args}, by Python as {r[1]?}"
  return c

/-- What `published` makes of one number, at the top level and deep in a value alike: `line`'s text
for its value, or `none` when it is refused. -/
def publishedNumber (lexeme : String) : Option String := do
  let deep := "{\"items\": [{\"rank\": " ++ lexeme ++ "}, [[" ++ lexeme ++ "]]], \"n\": " ++ lexeme ++ "}"
  let one ← (read deep.toUTF8 maxDepth).toOption
  if (check .published one).toOption.isSome != (toValue .published one).toOption.isSome then
    some "check and toValue differ"
  else
    let .obj #[(_, .arr #[.obj #[(_, a)], .arr #[.arr #[b]]]), (_, c)] ← (toValue .published one).toOption | none
    let texts := #[a, b, c].filterMap fun v => (line v).toOption
    if texts.size == 3 && texts.all (· == texts[0]!) then texts[0]? else some s!"{texts}"

/-- `published` on numbers against Python's `json`, on both sides of the 4,300 digits it converts. -/
def published (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 30) s!"published-numbers.txt has {rows.size} lines"
  for r in rows do
    let some lexeme := r[0]? | c := c.check false "published-numbers.txt: an empty line"
    let want := if r[1]? == some "refused" then none else r[1]?
    let got := publishedNumber lexeme
    c := c.check (r.size == 2 && got == want) s!"published {short lexeme}: {got.map short}, Python {r[1]?.map short}"
    if want.isNone then
      let refused := match (read lexeme.toUTF8 maxDepth).toOption.map (check .published) with
        | some (.error (.number l)) => l == lexeme
        | _ => false
      c := c.check refused s!"published names the number it refuses, {short lexeme}"
  -- Texts and keys as under every policy.
  for text in ["\"\\ud800\"", "{\"\\ud800\": 1.5}", "[{\"a\": \"\\udc00x\"}]"] do
    match read text.toUTF8 maxDepth with
    | .ok raw => c := c.check (match check .published raw, toValue .published raw with
        | .error .loneSurrogate, .error .loneSurrogate => true | _, _ => false) s!"published refuses {text}"
    | .error _ => c := c.check false s!"read {text}"
  -- The archive's rule has not moved.
  for lexeme in ["1.5", "1e2", "7.0", "-0.0", "1000000000000000000"] do
    c := c.check (match toValue .strict (.num lexeme) with | .error (.number _) => true | _ => false)
      s!"strict refuses {lexeme}"
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("doubles to repr and back (golden from Python)", floatRepr (← readGolden root "float-repr.txt")),
  do return ("decimals to doubles (golden from Python)",
    floatRead (← readGolden root "float-read.txt") (← readGolden root "rank-finite.txt")),
  do return ("large decimals", largeDecimals ()),
  do return ("published numbers (golden from Python)", published (← readGolden root "published-numbers.txt")),
  do return ("the three JSON writers (golden from Python)", writers (← readGolden root "json-writers.txt")),
  do return ("http_cache.json (golden from Python)",
    httpCache (← readGolden root "http-cache-state.json") (← readGolden root "http-cache.json")),
  do return ("the driver's lines as values (golden from Python)",
    driverValues (← readGolden root "driver-lines.txt") (← readGolden root "driver-values.txt")),
]

end NewsTest.Json

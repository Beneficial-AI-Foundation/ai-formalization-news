/-
Unit tests: the line writer on values built here by hand, the reader and the policies called
directly, and the goldens Python wrote (`lean/scripts/goldens.py`): the writer's lines, which
decimals are finite as doubles, and the driver's answers on lines of raw bytes.
-/
import News
import NewsTest.Util

namespace NewsTest.Units

open News.Json News.Eval

/-- A text from code points. -/
def cps (xs : List Nat) : String := String.ofList (xs.map Char.ofNat)

/-- The values of `WRITER` in `lean/scripts/goldens.py`, by name, built here without the reader. -/
def writerCases : Array (String × Value) := #[
  ("null", .null),
  ("true", .bool true),
  ("false", .bool false),
  ("zero", .int 0),
  ("negative", .int (-7)),
  ("int18", .int 999999999999999999),
  ("int18_negative", .int (-999999999999999999)),
  ("int_big", .int (2 ^ 70)),
  ("text_empty", .str ""),
  ("text_plain", .str "Merge pull request #12 from x/y"),
  ("text_quote_backslash_slash", .str "a \"b\" \\ c / d"),
  ("text_controls", .str (cps (List.range 32))),
  ("text_del", .str (cps [0x7F, 0x7E, 0x20])),
  ("text_latin1", .str (cps [0xE9, 32, 0xFC, 32, 0xA0, 32, 0x80, 32, 0x9F, 32, 0xFF])),
  ("text_bmp", .str (cps [0x2028, 0x2029, 32, 0xFEFF, 32, 0xFFFE, 32, 0xFFFF, 32, 0x4E2D, 32, 0x212A])),
  ("text_astral", .str (cps [0x10000, 32, 0x1F600, 32, 0x10FFFF, 32, 0x1D53D])),
  ("text_mixed", .str (cps [0xDC, 0x6E, 0xEF, 32, 0x22, 0x78, 0x22, 10, 9, 0x1F469, 0x200D, 0x1F4BB])),
  ("array_empty", .arr #[]),
  ("object_empty", .obj #[]),
  ("arrays_nested", .arr #[.arr #[], .arr #[.int 1, .arr #[.int 2, .arr #[.int 3, .arr #[]]]],
    .arr #[.arr #[.arr #[]]]]),
  ("object_key_order", .obj #[("b", .int 1), ("a", .int 2),
    ("c", .obj #[("z", .null), ("y", .arr #[.bool true, .bool false])])]),
  ("object_escaped_keys", .obj #[(cps [0xE9, 10], .str "v"), ("\"", .str "\\"), (cps [0x1F600], .arr #[])]),
  ("answer_ok", .obj #[("ok", .bool true)]),
  ("answer_error", .obj #[("error", .str "bad_line")]),
  ("answer_nested", .obj #[("ok", .obj #[
    ("document", .obj #[("items", .arr #[.obj #[("id", .str "u:1"), ("rank", .int 3)]])]),
    ("unranked", .arr #[.str "u:2"])])])
]

/-- The fields of a golden line: the parts between tabs. -/
def fields (line : ByteArray) : Array String :=
  match String.fromUTF8? line with
  | some s => (s.splitOn "\t").toArray
  | none => #[]

def writer (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  c := c.check (rows.size == writerCases.size)
    s!"line-writer.txt has {rows.size} lines, the Lean cases {writerCases.size}"
  for (name, v) in writerCases do
    match rows.find? (fun r => r[0]? == some name) with
    | none => c := c.check false s!"writer: no golden line named {name}"
    | some r =>
      match line v with
      | .ok text => c := c.check (some text == r[1]?) s!"writer {name}: wrote {text}, Python {r[1]?.getD "?"}"
      | .error _ => c := c.check false s!"writer {name}: refused"
  -- Doubles, finite or not, are in `NewsTest.Json`.
  return c

def rankFinite (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 50) s!"rank-finite.txt has {rows.size} lines"
  for r in rows do
    match r[0]?, r[1]? with
    | some lexeme, some flag =>
      c := c.check (finiteAsDouble lexeme == (flag == "1"))
        s!"finiteAsDouble {(lexeme.take 60).toString}: Lean {finiteAsDouble lexeme}, Python {flag}"
    | _, _ => c := c.check false "rank-finite.txt: a line without a tab"
  return c

/-- The driver on lines of raw bytes against Python's answers: a `bad_line` or `unknown_function`
answer, and any answer to a function this build has, must be the same line; a function of the 20
this build lacks must be a fault, decided after every rule of `bad_line` and before any number
becomes a value (S7). The last check gives every line to a driver that lacks all 20, so the fault is
tested whatever the build has. -/
def driverLines (golden : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let isFault : Outcome → Bool
    | .fault m => (m.splitOn "is not in this build").length > 1
    | .answer _ => false
  let mut faults := 0  -- of the driver that lacks all 20
  let mut wrong : Array String := #[]
  let rows := (splitLines golden).map fields
  c := c.check (rows.size ≥ 200) s!"driver-lines.txt has {rows.size} lines"
  for h : n in [0:rows.size] do
    let r := rows[n]
    match r[0]?.bind unhex, r[1]? with
    | some bytes, some expected =>
      let got := answer bytes
      let python := expected == errorLine .badLine || expected == errorLine .unknownFunction
      let name := match read bytes maxDepth with
        | .ok raw => callName? raw
        | .error _ => none
      let inBuild := (name.bind (find? registry ·)).isSome
      if python || inBuild then
        c := c.check (got == .answer expected)
          s!"driver-lines.txt line {n + 1} ({display bytes}): Lean {repr got}, Python {expected}"
      else
        c := c.check (isFault got)
          s!"driver-lines.txt line {n + 1} ({display bytes}): Lean {repr got}, expected the not-in-this-build fault"
      let bare := answerWith #[] bytes
      if isFault bare then faults := faults + 1
      unless if python then bare == .answer expected else isFault bare do
        wrong := wrong.push s!"line {n + 1} ({display bytes}): {repr bare}"
    | _, _ => c := c.check false s!"driver-lines.txt line {n + 1}: not hex and an answer"
  c := c.check (faults > 0 && wrong.isEmpty)
    s!"driver-lines.txt, a driver that lacks all 20: {faults} faults, {wrong.size} wrong lines, first {(wrong[0]?).getD "none"}"
  return c

def rawOf (s : String) : Except ReadError Raw := read s.toUTF8 maxDepth

def reader : Checks := Id.run do
  let mut c : Checks := {}
  -- The archive's number rule (D51).
  for (lexeme, want) in [("0", some 0), ("-0", some 0), ("7", some 7), ("-7", some (-7)),
      ("999999999999999999", some 999999999999999999), ("-999999999999999999", some (-999999999999999999)),
      ("1000000000000000000", none), ("1.0", none), ("1e2", none), ("-0.0", none), ("01", none),
      ("-", none), ("", none), ("NaN", none), ("Infinity", none), ("-Infinity", none)] do
    c := c.check (strictWhole? lexeme == want) s!"strictWhole? {lexeme}"
  match rawOf "-0" >>= fun r => (toValue .strict r).mapError fun _ => ReadError.notUTF8 with
  | .ok v => c := c.check (match line v with | .ok "0" => true | _ => false) "-0 reads as 0"
  | .error _ => c := c.check false "-0 refused"
  -- Depth: the outermost container is 1; 20 is taken, 21 refused as the reader reaches it.
  let nest (n : Nat) := String.join (List.replicate n "[") ++ String.join (List.replicate n "]")
  c := c.check ((rawOf (nest 20)).toOption.isSome) "20 nested arrays are read"
  c := c.check (match rawOf (nest 21) with | .error (.tooDeep 20) => true | _ => false) "21 nested arrays"
  c := c.check (match rawOf (String.join (List.replicate 100000 "[")) with
    | .error (.tooDeep _) => true | _ => false) "100,000 open brackets stop at depth 21"
  c := c.check (match rawOf (String.join (List.replicate 100000 "{\"a\": ")) with
    | .error (.tooDeep _) => true | _ => false) "100,000 open objects stop at depth 21"
  -- Keys are compared as decoded texts; the reader keeps lexemes.
  c := c.check (match rawOf "{\"a\": 1, \"\\u0061\": 2}" with | .error (.repeatedKey 9) => true | _ => false)
    "a key and its escaped spelling are one key"
  c := c.check (match rawOf "{\"\\ud800\": 1, \"\\ud800\": 2}" with
    | .error (.repeatedKey _) => true | _ => false) "two keys with the same lone surrogate are one key"
  c := c.check (match rawOf "{\"\\ud800\": 1, \"\\udc00\": 2}" with
    | .ok _ => true | _ => false) "two different lone surrogates are two keys"
  c := c.check (match rawOf "{\"a\\u0301\": 1, \"\\u00e1\": 2}" with
    | .ok _ => true | _ => false) "keys are not normalised"
  c := c.check (match rawOf "{\"k\": \"\\u0041\"}" with
    | .ok (.obj #[("k", .str "\\u0041")]) => true | _ => false) "a text keeps its lexeme"
  c := c.check (decode "\\ud83d\\ude00" == .text (cps [0x1F600])) "an escaped pair is one character"
  c := c.check (decode "\\ude00\\ud83d" == .units #[0xDE00, 0xD83D]) "a reversed pair is two lone surrogates"
  c := c.check (decodeText? "\\ud83d\\u0041" == none) "a high surrogate before another escape stays alone"
  c := c.check (decodeText? "x\\/\\b\\f\\n\\r\\t\\\"\\\\" == some (cps [0x78, 0x2F, 8, 12, 10, 13, 9, 0x22, 0x5C]))
    "the short escapes"
  c := c.check (match read (ByteArray.mk #[0xEF, 0xBB, 0xBF, 0x31]) maxDepth with
    | .error (.syntax 0) => true | _ => false) "a leading byte-order mark is no value"
  c := c.check (match read (ByteArray.mk #[0x22, 0xFF, 0x22]) maxDepth with
    | .error .notUTF8 => true | _ => false) "invalid UTF-8 in a text"
  -- The rank exception: on lexemes, at args[0].items[*].rank of rank_document only.
  let doc (fn rank : String) := s!"\{\"fn\": \"{fn}\", \"args\": [\{\"items\": [\{\"rank\": {rank}}]}, \{}]}"
  for (fn, rank, ok) in [("rank_document", "1.5", true), ("rank_document", "1e400", false),
      ("rank_document", "1e308", true), ("rank_document", "NaN", false), ("news_document", "1.5", false),
      ("rank_document", "3", true), ("rank_document", "1e99999999999999999999", false),
      ("rank_document", "1e-99999999999999999999", true)] do
    match rawOf (doc fn rank) with
    | .ok raw =>
      c := c.check ((check .driverLine raw).toOption.isSome == ok) s!"check {fn} rank {rank}"
      let strictOk := (check .strict raw).toOption.isSome == (ok && rank == "3")
      c := c.check strictOk s!"the strict policy has no rank exception ({fn} rank {rank})"
    | .error _ => c := c.check false s!"read {fn} rank {rank}"
  match rawOf (doc "rank_document" "1.5") with
  | .ok raw =>
    let read := match toValue .driverLine raw with
      | .ok v => (line v).toOption
      | .error _ => none
    c := c.check (read == some (doc "rank_document" "1.5")) "a double rank becomes a value"
  | .error _ => c := c.check false "read rank 1.5"
  match rawOf (doc "rank_document" "3") with
  | .ok raw =>
    c := c.check ((toValue .driverLine raw).toOption.isSome) "a whole rank becomes a value"
  | .error _ => c := c.check false "read rank 3"
  -- A known name not in the build (here none is) is a fault, before any number becomes a value.
  c := c.check (match answerWith #[] (doc "rank_document" "1.5").toUTF8 with
    | .fault m => (m.splitOn "is not in this build").length > 1 | _ => false)
    "rank_document with a double rank: the not-in-this-build fault, not a conversion"
  c := c.check (answer (doc "rank_document" "1e400").toUTF8 == .answer (errorLine .badLine))
    "rank_document with a rank past a double's range: bad_line"
  -- The registry against the 20 names.
  c := c.check (knownFunctions.size == 20) "20 known functions"
  c := c.check (registry.all fun e => knownFunctions.contains e.name) "the registry names known functions"
  return c

/-- Numbers of two million digits: refused or decided by their length and digits, with nothing
built from them that grows with them (a regression for C-F-3 of the first review). (A function, so
that the test program does not work it out when it starts, before a round trip.) -/
def largeNumbers (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let digits := "".pushn '7' 2000000
  c := c.check (strictWhole? digits).isNone "a 2,000,000-digit whole number is refused"
  c := c.check (strictWhole? ("-" ++ digits)).isNone "a negative 2,000,000-digit whole number is refused"
  c := c.check (whole? pythonDigits digits).isNone "a 2,000,000-digit whole number is past Python's limit"
  c := c.check (!finiteAsDouble ("1".pushn '0' 2000000))
    "10^2,000,000 is infinite as a double"
  c := c.check (finiteAsDouble ("0.".pushn '0' 2000000 ++ "1"))
    "10^-2,000,001 is finite as a double"
  c := c.check (finiteAsDouble ("".pushn '9' 308 ++ "." ++ digits))
    "308 nines and 2,000,000 fraction digits are finite"
  c := c.check (!finiteAsDouble ("".pushn '9' 309 ++ "." ++ digits))
    "309 nines and 2,000,000 fraction digits are infinite"
  let line := s!"\{\"fn\": \"title_starts_with\", \"args\": [{digits}, []]}"
  c := c.check (answer line.toUTF8 == .answer (errorLine .badLine)) "a 2,000,000-digit argument is a bad line"
  return c

/-- `run` on streams that fail: a failed read or write stops it with status 1 and the line's
number, and a failed write is not tried again. -/
def failingStreams : IO Checks := do
  let mut c : Checks := {}
  let call := "{\"fn\": \"title_starts_with\", \"args\": [\"Bump\", [\"Bump\"]]}\n"
  let quiet : IO.FS.Stream := { flush := pure (), read := fun _ => pure .empty, write := fun _ => pure (),
                                getLine := pure "", putStr := fun _ => pure (), isTty := pure false }
  -- The second write fails.
  let input ← IO.mkRef ({ data := (call ++ call ++ call).toUTF8 } : IO.FS.Stream.Buffer)
  let writes ← IO.mkRef 0
  let errors ← IO.mkRef ({} : IO.FS.Stream.Buffer)
  let output := { quiet with write := fun _ => do
    let k ← writes.modifyGet fun k => (k + 1, k + 1)
    if k ≥ 2 then throw (IO.userError "broken pipe (a test)") }
  let status ← run (IO.FS.Stream.ofBuffer input) output (IO.FS.Stream.ofBuffer errors)
  let err := (String.fromUTF8? (← errors.get).data).getD ""
  c := c.check (status == 1 && (err.splitOn "line 2: writing the answer failed").length > 1
    && (← writes.get) == 2) s!"a failed write: status {status}, {← writes.get} writes, error {err}"
  -- The first read fails.
  let errors ← IO.mkRef ({} : IO.FS.Stream.Buffer)
  let input := { quiet with read := fun _ => throw (IO.userError "input error (a test)") }
  let status ← run input quiet (IO.FS.Stream.ofBuffer errors)
  let err := (String.fromUTF8? (← errors.get).data).getD ""
  c := c.check (status == 1 && (err.splitOn "line 1: reading the input failed").length > 1)
    s!"a failed read: status {status}, error {err}"
  return c

def titleStarts : Checks := Id.run do
  let mut c : Checks := {}
  for (text, phrases, want) in [("Bump", #["Bump"], true), ("Bumped", #["Bump"], false),
      ("Lean 4 challenge 12", #["Lean 4 challenge #"], true), ("Reto 7 de Lean 4", #["Reto # de Lean 4"], true),
      ("##12", #["##"], false), ("", #["Bump"], false), ("x", #[], false), ("a--b", #["a-"], true),
      ("a#", #["a"], true), ("0#", #["#"], true)] do
    c := c.check (News.Text.titleStartsWith text phrases == want) s!"titleStartsWith {text} {phrases}"
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("line writer (golden from Python)", writer (← readGolden root "line-writer.txt")),
  do return ("finite as a double (golden from Python)", rankFinite (← readGolden root "rank-finite.txt")),
  do return ("driver lines of raw bytes (golden from Python)", driverLines (← readGolden root "driver-lines.txt")),
  do return ("reader and policies", reader),
  do return ("large numbers", largeNumbers ()),
  do return ("failing streams", ← failingStreams),
  do return ("title starts", titleStarts),
]

end NewsTest.Units

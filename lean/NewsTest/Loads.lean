/-
The JSON of replies (D71) against the golden `lean/scripts/loads_goldens.py` wrote from Python: each text through
the entry and the rules Python read it by. Then what Python cannot be asked, since its own limit on depth moves
with the caller: how deep each entry reads, and what is said past that. Then the offsets of errors, the helpers
at and past their ends, and long texts.
-/
import News
import NewsTest.Util
import NewsTest.Text
import NewsTest.Quoting
import NewsTest.Net

namespace NewsTest.Loads

open News.Json

/-! ### The golden -/

/-- The rules of the golden, by the names of `READS` in the script. -/
def rulesOf? : String → Option Rules
  | "plain" => some {}
  | "bounded" => some .bounded
  | "standard" => some .standard
  | "no_halves" => some { halves := false }
  | "pydantic" => some .pydantic
  | _ => none

/-- The entries, and under which rules the golden must have rows of each. -/
def asked : List (String × List String) :=
  let every := ["plain", "bounded", "standard", "no_halves"]
  [("bytes", every), ("file", every), ("text", every ++ ["pydantic"])]

/-- Most bytes of a row, `ROW_BYTES` in the script: a count written wrong may not fill the memory. -/
def rowBytes : Nat := 1048576

/-- The bytes of a column: parts in hex with a space between them, `HEX*COUNT` for one that comes COUNT times;
`-` for none. `none` for any other text, and for more than `rowBytes`, before they are made. -/
def unpack? (column : String) : Option ByteArray := do
  if column == "-" then return .empty
  let parts ← (column.splitOn " ").mapM fun part => do
    let (hex, times) ← match part.splitOn "*" with
      | [hex] => some (hex, 1)
      | [hex, times] => (hex, ·) <$> times.toNat?
      | _ => none
    let piece ← unhex hex
    if piece.isEmpty || times == 0 then none
    return (piece, times)
  if (parts.map fun (piece, times) => piece.size * times).sum > rowBytes then none
  return parts.foldl (init := .empty) fun out (piece, times) => times.fold (init := out) fun _ _ out => out ++ piece

/-- The code points of UTF-8 in which half a surrogate pair is its three bytes: core reads what stands between
the halves. (In such bytes `ED` begins a sequence wherever it stands.) -/
def pointsOf? (b : ByteArray) : Option (Array UInt32) := do
  let mut points := #[]
  let mut start := 0
  for i in [0:b.size] do
    let (second, third) := (byteAt b (i + 1), byteAt b (i + 2))
    if byteAt b i == 0xED && 0xA0 ≤ second then
      if second > 0xBF || third < 0x80 || third > 0xBF then none
      points := points ++ (← String.fromUTF8? (b.extract start i)).points
      points := points.push ((0xD000 : UInt32) ||| ((second &&& 0x3F).toUInt32 <<< 6) ||| (third &&& 0x3F).toUInt32)
      start := i + 3
  return points ++ (← String.fromUTF8? (b.extract start b.size)).points

/-- What Lean reads by an entry, once for each form its text can have; `none` for no entry. -/
def read? (entry : String) (rules : Rules) (b : ByteArray) : Option (List (Except ReadError Loose)) :=
  match entry with
  | "bytes" => some [loads b rules]
  | "file" => some [loadsFile b rules]
  | "text" => (pointsOf? b).map fun points => [loadsText (.ofUnits points) rules, loadsText (.units points) rules]
  | _ => none

/-- Whether Lean's answer is Python's: the same value, the same refusal. Pydantic has one failure for everything. -/
def agrees (rules python : String) : Except ReadError Loose → Bool
  | .error (.tooDeep _) => python == if rules == "pydantic" then "refused" else "too_deep"
  | .error _ => python == "refused"
  | .ok v => match Quoting.values? python with
    | some [wanted] => Net.same v wanted
    | _ => false

/-- One character past U+FFFF, which a surrogate pair stands for. -/
def face : Char := charOf 0x1F600

def shown : Except ReadError Loose → String
  | .ok v => Json.short (quotedValue v)
  | .error e => reprStr e

/-- The rows of a golden: how many each entry has, and the checks. An entry without a row under one of its rules
fails, as does a row that cannot be read. -/
def golden (file : ByteArray) : String × Checks := Id.run do
  let (lines, rows) := NewsTest.Text.rowsOf "loads.txt" file (asked.map (·.1)) 4
  let mut c := lines
  for (entry, names) in asked do
    for name in names do
      c := c.check (rows.any (·.take 2 == [entry, name])) s!"loads.txt has no line for {entry} under {name}"
  for r in rows do
    if let [entry, name, column, python] := r then
      let row := s!"{entry} {name} {Json.short column}"
      match do read? entry (← rulesOf? name) (← unpack? column) with
      | some answers =>
        for lean in answers do
          c := c.check (agrees name python lean) s!"{row}: Lean {shown lean}, Python {Json.short python}"
      | none => c := c.check false s!"{row}: rules or bytes that cannot be read"
  return (", ".intercalate (asked.map fun (entry, _) => s!"{entry} {(rows.filter (·.head? == some entry)).size}"), c)

/-- Rows no golden may have, each of which must fail a check, beside a good one for each entry and rules. -/
def rowTests : Checks := Id.run do
  let good := asked.flatMap fun (entry, names) => names.map fun name => s!"{entry}\t{name}\t5b 31\trefused"
  let failures (lines : List String) : Nat := (golden (String.join (lines.map (· ++ "\n"))).toUTF8).2.failures.size
  let mut c : Checks := {}
  c := c.check (failures good == 0) "good rows pass"
  for h : n in [0:good.length] do
    c := c.check (failures (good.eraseIdx n) > 0) s!"a golden without `{good[n]}` must fail"
  c := c.check (failures (good ++ ["bytes\tplain\t5b*3 5d*3\t[[[]]]", "text\tplain\t22eda080c3a922\t\"<d800><e9>\"",
    "text\tpydantic\t5b*300\trefused", "bytes\tplain\t5b*10000\ttoo_deep", "file\tplain\t-\trefused",
    "bytes\tplain\t5b*1048576\ttoo_deep"]) == 0) "more good rows pass"
  for bad in ["bytes\tplain\t31\t2", "bytes\tplain\t31\t1.0", "bytes\tplain\t31\trefused", "bytes\tplain\t31\ttoo_deep",
      "bytes\tplain\t31\t1 1", "bytes\tplain\t5b\ttoo_deep", "bytes\tplain\t5b\t[]", "bytes\tplain\t5b*10000\trefused",
      "text\tpydantic\t5b*300\ttoo_deep", "bytes\tplain\t5b\tdeep", "bytes\tplain\t7b7d\t[]",
      "bytes\tplain\t22eda0bdedb88022\t\"<1f600>\"", "text\tplain\t22eda022\trefused", "text\tplain\tff\trefused",
      "bytes\tplain\t3\trefused", "bytes\tplain\t\trefused", "bytes\tplain\t5b*\trefused", "bytes\tplain\t5b*0\trefused",
      "bytes\tplain\t5b*1048577\ttoo_deep", "bytes\tplain\t5b*600000 5b*600000\ttoo_deep", "bytes\tplain\t5b5b*524288 5b\ttoo_deep",
      "bytes\tplain\t5b*1000000000000000\ttoo_deep",
      "bytes\tplain\t5b*2*2\trefused", "bytes\tplain\t5b  5b\trefused", "bytes\tstrict\t5b\trefused", "byte\tplain\t5b\trefused",
      "bytes\tplain\t5b", "bytes\tplain\t5b\trefused\t"] do
    c := c.check (failures (good ++ [bad]) > 0) s!"the row `{bad}` must fail"
  return c

/-! ### Depth -/

/-- Whether an answer is a refusal, and the one given. -/
def refusedBy (error : ReadError) : Except ReadError Loose → Bool
  | .error e => e == error
  | .ok _ => false

/-- Why a text was refused, for a message: a value that deep is not shown. -/
def refusal : Except ReadError Loose → Option ReadError
  | .error e => some e
  | .ok _ => none

/-- What each entry gives for a text. -/
def everyEntry (text : String) (rules : Rules := {}) : List (Except ReadError Loose) :=
  [loads text.toUTF8 rules, loadsFile text.toUTF8 rules, loadsText text rules]

/-- How deep arrays and objects are read, and what is said past that. Python's own limit moves with its caller, so
no golden can hold these. (A function, so that the test program does not work it out when it starts.) -/
def depth (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let many (n : Nat) (s : String) : String := String.join (List.replicate n s)
  let arrays (n : Nat) (core : String) := many n "[" ++ core ++ many n "]"
  let objects (n : Nat) (core : String) := many n "{\"a\":" ++ core ++ many n "}"
  let both (n : Nat) (core : String) := many (n / 2) "[{\"a\":" ++ (if n % 2 == 1 then "[" ++ core ++ "]" else core) ++ many (n / 2) "}]"
  -- Each kind with a value inside, and where its last bracket stands.
  for (name, nest, last) in [("arrays", arrays, fun n => n - 1), ("objects", objects, fun n => 5 * (n - 1)),
      ("both in turn", both, fun n => 6 * ((n - 1) / 2) + (n - 1) % 2)] do
    for (rules, most) in [(({} : Rules), 9994), ({ maxDepth := 10000000 }, 9994), ({ maxDepth := 9989 }, 9989), ({ maxDepth := 1 }, 1),
        (.bounded, 9994), (.standard, 9994), (.pydantic, 200)] do
      for size in [most - 1, most] do
        for got in everyEntry (nest size "1") rules do
          c := c.check (match got with | .ok v => jsonText v == nest size "1" | _ => false) s!"{size} {name} are read ({most})"
      for got in everyEntry (nest (most + 1) "1") rules do
        c := c.check (refusedBy (.tooDeep (last (most + 1))) got) s!"{most + 1} {name} are too deep ({most})"
  -- An empty array or object counts as a level, except to Pydantic.
  for (text, isEmpty) in [("[]", true), ("{}", true), ("[ ]", true), ("[1]", false), ("[", false)] do
    let read (n : Nat) (rules : Rules) : Bool := (loadsText (arrays n text) rules).toOption.isSome
    c := c.check (read 9993 {} == (text != "[") && !read 9994 {}) s!"plain: {text} at 9,994 and 9,995"
    c := c.check (read 199 .pydantic == (text != "[") && read 200 .pydantic == isEmpty && !read 201 .pydantic)
      s!"Pydantic: {text} at 200, 201 and 202"
    c := c.check (refusedBy (.tooDeep 0) (loadsText text { maxDepth := 0 })) s!"{text} is too deep for a limit of 0"
  c := c.check (loadsText "1" { maxDepth := 0 }).toOption.isSome "a number is no level"
  -- Nor does an empty one go below the limit that no caller may pass.
  for (text, inside) in [("[]", "[1]"), ("{}", "{\"a\":1}")] do
    for (asked, most) in [(9993, 9994), (9994, 9994), (10000000, 9994)] do
      let rules : Rules := { maxDepth := asked, emptyDeeper := true }
      let room := min asked 9994
      for got in everyEntry (arrays (most - 1) text) rules do c := c.check got.toOption.isSome s!"{text} at {most}, asked for {asked}"
      for got in everyEntry (arrays most text) rules do
        c := c.check (refusedBy (.tooDeep room) got) s!"{text} at {most + 1}, asked for {asked}: {(refusal got).map reprStr}"
      for got in everyEntry (arrays room inside) rules do
        c := c.check (refusedBy (.tooDeep room) got) s!"{inside} at {room + 1}, asked for {asked}: {(refusal got).map reprStr}"
  -- Deeper than any stack, and which failure counts.
  let open_ := many 200000 "["
  let digits := many 4301 "9"
  for (name, text, error) in [("alone", open_, ReadError.tooDeep 9994), ("before a mistake", open_ ++ "?", .tooDeep 9994),
      ("after a mistake", "[?" ++ open_, .syntax 1), ("after a long number", "[" ++ digits ++ "," ++ open_, .longNumber 1),
      ("after a long fraction", "[" ++ digits ++ ".5," ++ open_, .tooDeep (4305 + 9993)),
      ("under a key given twice", "{\"a\":1,\"a\":" ++ open_, .tooDeep (11 + 9993)),
      ("as objects", many 200000 "{\"a\":", .tooDeep (5 * 9994))] do
    for rules in [({} : Rules), .standard, { maxDepth := 10000000 }] do
      for got in everyEntry text rules do c := c.check (refusedBy error got) s!"200,000 brackets {name}: {shown got}"
  -- A half where none is allowed counts where it stands, too.
  for (text, error) in [("[\"\\ud800\"," ++ open_, ReadError.half 1), ("{\"\\ud800\":" ++ open_, .half 1), (open_ ++ "\"\\ud800\"", .tooDeep 9994)] do
    for got in everyEntry text { halves := false } do
      c := c.check (refusedBy error got) s!"200,000 brackets and a half: {(refusal got).map reprStr}, not {repr error}"
  let damaged := open_.toUTF8.push 0xFF
  c := c.check (refusedBy .notUTF8 (loads damaged) && refusedBy .notUTF8 (loadsFile damaged)) "200,000 brackets before a byte FF"
  c := c.check (refusedBy (.tooDeep 9994) (loads (many 1000000 "[").toUTF8 { maxDepth := 10000000 })) "a million brackets"
  -- What later tasks do with a value that deep.
  let half : Loose := .str (.units #[0xD800])
  for (name, nest, step) in [("arrays", arrays, "0"), ("objects", objects, "a")] do
    match loadsText (nest 9994 "\"\\ud800\"") with
    | .ok v =>
      c := c.check (jsonText v == nest 9994 "\"\\ud800\"") s!"jsonText of 9,994 {name}"
      c := c.check (unwritableText v == some ("/".intercalate (List.replicate 9994 step))) s!"unwritableText of 9,994 {name}"
      let around (v : Loose) : Loose := if step == "0" then .arr #[v] else .obj #[("a", v)]
      c := c.check (Net.same v (Nat.fold 9994 (init := half) fun _ _ v => around v)) s!"the value of 9,994 {name}"
    | .error e => c := c.check false s!"9,994 {name} around a half: {repr e}"
  return c

/-! ### Offsets and helpers -/

/-- Where an error stands: bytes of the text in UTF-8, without its mark, whatever the encoding was. -/
def offsets : Checks := Id.run do
  let mut c : Checks := {}
  let long := "".pushn '9' 4301
  let noHalves : Rules := { halves := false }
  for (text, rules, error) in [("", ({} : Rules), ReadError.syntax 0), ("  ", {}, .syntax 2), ("[1,?]", {}, .syntax 3),
      ("[1 2]", {}, .syntax 3), ("1 2", {}, .syntax 2), ("\"a", {}, .syntax 2), ("\"\u00e9\\x\"", {}, .syntax 3), ("[01]", {}, .syntax 2),
      ("[1.]", {}, .syntax 2), ("[-]", {}, .syntax 2), ("{\"a\" 1}", {}, .syntax 5), ("{1:1}", {}, .syntax 1),
      ("{\"a\":1,}", {}, .syntax 7), ("nul", {}, .syntax 0),
      ("[" ++ long ++ "]", {}, .longNumber 1), ("[-" ++ long ++ "]", {}, .longNumber 1), ("[ " ++ long ++ ".0]", .pydantic, .longNumber 2),
      ("0" ++ "".pushn '9' 4300, .pydantic, .syntax 1), ("0" ++ "".pushn '9' 4301, {}, .syntax 1), ("-0" ++ long, .bounded, .syntax 2),
      ("{\"a\":1,\"a\":2}", .standard, .repeatedKey 12), ("[{\"a\":1, \"\\u0061\":2 }, NaN]", .standard, .repeatedKey 20),
      ("[1,NaN]", .standard, .constant 3), ("[-Infinity]", .standard, .constant 1), ("{\"a\":Infinity}", .standard, .constant 5),
      ("[\"\\ud800\"]", noHalves, .half 1), ("{\"b\":1,\"\\udc00\":2}", noHalves, .half 7), ("[\"\\ud800\"]", .pydantic, .half 1)] do
    for got in everyEntry text rules do c := c.check (refusedBy error got) s!"{Json.short text}: {shown got}, not {repr error}"
  let bytes (l : List UInt8) : ByteArray := ⟨l.toArray⟩
  for (name, content, error) in [("UTF-8 with a mark", bytes [0xEF, 0xBB, 0xBF, 0x5B, 0x3F], ReadError.syntax 1),
      ("UTF-16", bytes [0x22, 0, 0xE9, 0, 0x22, 0, 0x3F, 0], .syntax 4),
      ("UTF-32 with a mark", bytes [0, 0, 0xFE, 0xFF, 0, 0, 0, 0x5B], .syntax 1),
      ("a mark twice", bytes [0xEF, 0xBB, 0xBF, 0xEF, 0xBB, 0xBF, 0x31], .syntax 0),
      ("a unit cut in two", bytes [0x31, 0, 0x20, 0, 0x20], .notUTF8),
      ("three bytes, two of them zero", bytes [0x31, 0, 0], .syntax 1), ("three bytes, a zero at each end", bytes [0, 0x31, 0], .syntax 0)] do
    let got := loads content
    c := c.check (refusedBy error got) s!"{name}: {shown got}, not {repr error}"
  return c

/-- The helpers other tasks may call, at the ends of their input and past them. -/
def helpers : Checks := Id.run do
  let mut c : Checks := {}
  let bytes (l : List UInt8) : ByteArray := ⟨l.toArray⟩
  let (e, faces, half) := ("\u00e9".toUTF8, face.toString.toUTF8, bytes [0xED, 0xA0, 0x80])
  for (b, i, size) in [(ByteArray.empty, 0, 0), (e, 0, 2), (e, 1, 0), (e, 2, 0), (e, 9, 0), (e.extract 0 1, 0, 0), (half, 0, 3),
      (half.extract 0 2, 0, 0), ("\u4e2d".toUTF8, 0, 3), (faces, 0, 4), (faces.extract 0 3, 0, 0), ("a\x00".toUTF8, 1, 1),
      ("a".toUTF8, 1, 0)] do
    c := c.check (sequenceAt b i == size) s!"sequenceAt {b.toList} {i}: {sequenceAt b i}"
  for (text, i, word, there) in [("null", 0, "null", true), ("nul", 0, "null", false), ("[null", 1, "null", true),
      ("null", 1, "null", false), ("", 0, "null", false), ("", 0, "\x00", false), ("a", 1, "\x00", false), ("a", 9, "\x00", false),
      ("a\x00", 1, "\x00", true), ("a", 1, "", true), ("a", 2, "", false)] do
    c := c.check (Read.spelt text.toUTF8 i word == there) s!"spelt {text.quote} {i} {word.quote}"
  -- Nothing from the end on is read: the escape there is the other half of the pair.
  let (pair, halves) := ("\\ud83d\\ude00".toUTF8, half ++ half)
  for (b, s, stop, want) in [(pair, 0, 6, (.units #[0xD83D] : Decoded)), (pair, 6, 12, .units #[0xDE00]), (pair, 0, 12, face.toString),
      (pair, 0, 99, face.toString), (pair, 12, 12, ""), (pair, 50, 99, ""), (pair, 6, 0, ""), (halves, 0, 3, .units #[0xD800]),
      (halves, 0, 6, .units #[0xD800, 0xD800]), (half ++ "\\udc00".toUTF8, 0, 9, .units #[0xD800, 0xDC00]),
      ("a\\n\u00e9".toUTF8, 0, 5, "a\n\u00e9"), ("ab".toUTF8, 1, 2, "b")] do
    c := c.check (Read.textOf b s stop == want) s!"textOf {b.toList} {s} {stop}: {repr (Read.textOf b s stop).points}"
  -- A lexeme that no reader took: it ends where a `\u` has no four digits, and a backslash alone is U+0000.
  for (lexeme, want) in [("a\\u12z", ("a" : Decoded)), ("\\ud83d\\u", .units #[0xD83D]), ("\\u", ""), ("a\\", "a\x00"), ("\\x", "x")] do
    c := c.check (decode lexeme == want) s!"decode {lexeme.quote}: {(decode lexeme).points}"
  let skips := [Read.skipSpace " \t\r\n1".toUTF8 0, Read.skipSpace "  ".toUTF8 0, Read.skipSpace .empty 3, Read.skipDigits "a12".toUTF8 1,
    Read.skipDigits "12a".toUTF8 0, Read.skipDigits .empty 3]
  c := c.check (skips == [4, 2, 3, 3, 2, 3]) s!"skipSpace and skipDigits: {skips}"
  for (text, want) in [((s!"a\u00e9\u4e2d{face}" : Decoded), [0x61, 0xC3, 0xA9, 0xE4, 0xB8, 0xAD, 0xF0, 0x9F, 0x98, 0x80]),
      (.units #[0xD83D, 0xDE00], [0xED, 0xA0, 0xBD, 0xED, 0xB8, 0x80]), (.units #[0x61, 0x7F, 0x80, 0x7FF], [0x61, 0x7F, 0xC2, 0x80, 0xDF, 0xBF]),
      (.units #[0x800, 0xFFFF], [0xE0, 0xA0, 0x80, 0xEF, 0xBF, 0xBF]),
      (.units #[0x10000, 0x10FFFF], [0xF0, 0x90, 0x80, 0x80, 0xF4, 0x8F, 0xBF, 0xBF])] do
    c := c.check ((bytesOf text).toList == want) s!"bytesOf {text.points}: {(bytesOf text).toList}"
  -- The decoded bytes, of which `loads` shows only what is read of them.
  for (b, want) in [(bytes [0x3D, 0xD8, 0, 0xDE], none), (bytes [0xFF, 0xFE, 0x3D, 0xD8, 0, 0xDE], some [0xF0, 0x9F, 0x98, 0x80]),
      (bytes [0xFF, 0xFE, 0, 0xDE, 0x3D, 0xD8], some [0xED, 0xB8, 0x80, 0xED, 0xA0, 0xBD]),
      (bytes [0xFF, 0xFE, 0, 0, 0x3D, 0xD8, 0, 0, 0, 0xDE, 0, 0], some [0xED, 0xA0, 0xBD, 0xED, 0xB8, 0x80]),
      (bytes [0xEF, 0xBB, 0xBF], some []), (bytes [], some []), (bytes [0xFF, 0xFE, 0x31], none),
      (bytes [0x31, 0, 0], some [0x31, 0, 0]), (bytes [0, 0x31, 0], some [0, 0x31, 0])] do
    c := c.check ((decoded? b).map (·.toList) == want) s!"decoded? {b.toList}: {(decoded? b).map (·.toList)}"
  -- The encoding itself, which a refusal does not show: each mark, then each pattern of zero bytes, by size.
  for (b, encoding, mark) in [([0, 0, 0xFE, 0xFF], Encoding.utf32 true, 4), ([0xFF, 0xFE, 0, 0], .utf32 false, 4), ([0xFE, 0xFF], .utf16 true, 2),
      ([0xFF, 0xFE], .utf16 false, 2), ([0xFF, 0xFE, 0], .utf16 false, 2), ([0xFF, 0xFE, 0, 0x31], .utf16 false, 2), ([0xEF, 0xBB, 0xBF], .utf8, 3),
      ([0, 0, 0, 0x31], .utf32 true, 0), ([0, 0x31, 0, 0], .utf16 true, 0), ([0x31, 0, 0, 0], .utf32 false, 0), ([0x31, 0, 0, 0x31], .utf16 false, 0),
      ([0x31, 0, 0x31, 0], .utf16 false, 0), ([0x31, 0x31, 0, 0], .utf8, 0), ([0, 0x31], .utf16 true, 0), ([0x31, 0], .utf16 false, 0),
      ([0, 0], .utf16 true, 0), ([0x31, 0x31], .utf8, 0), ([0x31, 0, 0], .utf8, 0), ([0, 0x31, 0], .utf8, 0), ([0, 0, 0x31], .utf8, 0),
      ([0, 0, 0xFE], .utf8, 0), ([0xEF, 0xBB], .utf8, 0), ([0], .utf8, 0), ([], .utf8, 0)] do
    let got := Encoding.detect (bytes b)
    c := c.check (got == (encoding, mark)) s!"Encoding.detect {b}: {repr got}"
  -- A number is what stands from its first byte to the last one given, whatever digits follow.
  let nines := "".pushn '9' 4302
  let twenty := "12345678901234567890"
  for (text, stop, rules, want) in [(twenty, 19, Rules.bounded, "text 1234567890123456789"), (twenty, 18, .bounded, "number 123456789012345678"),
      (nines, 4301, {}, reprStr (ReadError.longNumber 0)), (nines, 4301, .pydantic, reprStr (ReadError.longNumber 0)),
      (nines, 4300, {}, "number " ++ "".pushn '9' 4300), ("-12", 2, {}, "number -1"), ("1.5", 3, .bounded, "number 1.5"),
      (twenty, 20, .bounded, "text " ++ twenty), (twenty, 99, .bounded, "text " ++ twenty)] do
    let got := match Loads.numberOf rules text.toUTF8 0 stop with
      | .ok (.num lexeme) => "number " ++ lexeme
      | .ok (.str (.text lexeme)) => "text " ++ lexeme
      | .ok _ => "something else"
      | .error e => reprStr e
    c := c.check (got == want) s!"numberOf {Json.short text} to {stop}: {Json.short got}, not {Json.short want}"
  -- A key by either form of its text; the object as a `String`, which is accepted for a text.
  let text : String := "{\"a\":1,\"\\ud800\":2,\"\\ud83d\\ude00\":3,\"a\":4}"
  match loadsText text with
  | .ok (.obj fields) =>
    c := c.check (fields.size == 3) "three keys"
    for (key, want) in [(("a" : Decoded), some "4"), (.units #[0x61], some "4"), (.units #[0xD800], some "2"), (face.toString, some "3"),
        (.units #[0x1F600], some "3"), (.units #[0xD83D, 0xDE00], none), (.units #[0xD801], none), ("b", none), ("", none), ("A", none)] do
      c := c.check ((lookup? fields key).map quotedValue == want) s!"lookup? {key.points}: {(lookup? fields key).map quotedValue}"
  | got => c := c.check false s!"an object: {shown got}"
  return c

/-! ### Sizes -/

/-- Many keys, a long text and a long number, in time and without running out of stack. (A function, so that the
test program does not work it out when it starts.) -/
def largeTexts (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let million := 1000000
  let many (n : Nat) (s : String) : String := String.join (List.replicate n s)
  let wide := 200000
  let object (key : Nat → Nat) : String := "{" ++ ",".intercalate ((List.range wide).map fun n => s!"\"k{key n}\":{n}") ++ "}"
  match loads (object id).toUTF8, loads (object (· % 1000)).toUTF8, loads (object id).toUTF8 .standard with
  | .ok (.obj fields), .ok (.obj few), .ok (.obj again) =>
    let holds (fields : Array (Decoded × Loose)) (n : Nat) (key value : String) : Bool :=
      (fields[n]?).any fun (k, v) => k == key && quotedValue v == value
    c := c.check (fields.size == wide && again.size == wide && holds fields (wide - 1) "k199999" "199999") "200,000 keys"
    c := c.check (few.size == 1000 && holds few 7 "k7" "199007") "200,000 pairs with 1,000 keys"
  | _, _, _ => c := c.check false "200,000 keys are read"
  let text (inside : String) (rules : Rules := {}) : Option Decoded := match loads ("\"" ++ inside ++ "\"").toUTF8 rules with
    | .ok (.str text) => some text
    | _ => none
  c := c.check (text (many million "\\n") == some ("".pushn '\n' million)) "a text of a million escapes"
  c := c.check (text (many million "\\ud83d\\ude00") == some ("".pushn face million)) "a text of a million pairs"
  let halves := many million "\\ud800"
  c := c.check (text halves == some (.units (.replicate million 0xD800)) && text halves .pydantic == none) "a text of a million halves"
  c := c.check (text (many million "\u00e9") == some ("".pushn '\u00e9' million)) "a text of a million characters"
  let digits := "".pushn '7' million
  let number (text : String) (rules : Rules := {}) : String := match loads text.toUTF8 rules with
    | .ok (.num lexeme) => "a number" ++ (if lexeme == text then "" else ", another one")
    | .ok (.str lexeme) => "a text" ++ (if lexeme == .text text then "" else ", another one")
    | .ok _ => "something else"
    | .error e => reprStr e
  let refused := reprStr (ReadError.longNumber 0)
  for (text, rules, want) in [(digits, ({} : Rules), refused), ("-" ++ digits, {}, refused), (digits, .bounded, "a text"),
      ("-" ++ digits, .bounded, "a text"), (digits ++ ".5", {}, "a number"), (digits ++ "e1", .bounded, "a number"),
      (digits ++ ".5", .pydantic, refused), ("0." ++ digits, .pydantic, "a number")] do
    let got := number text rules
    c := c.check (got == want) s!"a million digits, {Json.short text}: {got}, not {want}"
  c := c.check (match loads ("[" ++ many million "0," ++ "0]").toUTF8 with
    | .ok (.arr items) => items.size == million + 1
    | _ => false) "a million items"
  c := c.check (match loads ("".pushn ' ' million ++ "1" ++ "".pushn '\n' million).toUTF8 with
    | .ok (.num "1") => true
    | _ => false) "two million blanks around a number"
  return c

def reports (root : System.FilePath) : Reports := [
  do
    let (counts, checks) := golden (← readGolden root "loads.txt")
    return (s!"JSON of replies (golden from Python: {counts})", checks),
  do return ("rows of JSON no golden may have", rowTests),
  do return ("how deep JSON is read", depth ()),
  do return ("where JSON is refused", offsets),
  do return ("the helpers of the JSON readers", helpers),
  do return ("JSON of many keys, long texts and long numbers", largeTexts ()),
]

end NewsTest.Loads

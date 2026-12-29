/-
`lake test`: the unit tests, the harness's own tests, the harness on the hand-written cases
(`tests/fixtures/eval/`), and the protocol through real pipes. Exit 1 on any failure.
-/
import News
import NewsTest.Util
import NewsTest.Units
import NewsTest.Json
import NewsTest.RoundTrip
import NewsTest.Harness
import NewsTest.Protocol
import NewsTest.Text
import NewsTest.Links
import NewsTest.Quoting
import NewsTest.Sha256

open NewsTest News.Eval

/-- The repository's top folder: this program is `lean/.lake/build/bin/news_test`. -/
def repoRoot : IO System.FilePath := do
  let exe ← IO.appPath
  let some bin := exe.parent | throw (IO.userError "no folder for the test program")
  let root := bin / ".." / ".." / ".." / ".."
  unless ← (root / "lean" / "eval-functions.txt").pathExists do
    throw (IO.userError s!"{root} holds no lean/eval-functions.txt")
  return root

def report (name : String) (c : Checks) : IO Bool := do
  IO.println s!"{name}: {c.ran - c.failures.size} of {c.ran} checks passed"
  for f in c.failures do IO.println s!"  FAIL {f}"
  return c.failures.isEmpty

def main (args : List String) : IO UInt32 := do
  match args with
  | [] => pure ()
  | ["roundtrip", dir] => return ← RoundTrip.main dir
  | _ =>
    IO.eprintln "usage: news_test [roundtrip DATA_DIR]"
    return 2
  let root ← repoRoot
  let fixture (path : String) := readRepo root path
  let mut ok := true
  ok := (← report "line writer (golden from Python)" (Units.writer (← fixture "tests/fixtures/lean/line-writer.txt"))) && ok
  ok := (← report "finite as a double (golden from Python)" (Units.rankFinite (← fixture "tests/fixtures/lean/rank-finite.txt"))) && ok
  ok := (← report "driver lines of raw bytes (golden from Python)" (Units.driverLines (← fixture "tests/fixtures/lean/driver-lines.txt"))) && ok
  ok := (← report "reader and policies" Units.reader) && ok
  ok := (← report "large numbers" (Units.largeNumbers ())) && ok
  ok := (← report "doubles to repr and back (golden from Python)" (Json.floatRepr (← fixture "tests/fixtures/lean/float-repr.txt"))) && ok
  ok := (← report "decimals to doubles (golden from Python)" (Json.floatRead (← fixture "tests/fixtures/lean/float-read.txt") (← fixture "tests/fixtures/lean/rank-finite.txt"))) && ok
  ok := (← report "large decimals" (Json.largeDecimals ())) && ok
  ok := (← report "published numbers (golden from Python)" (Json.published (← fixture "tests/fixtures/lean/published-numbers.txt"))) && ok
  ok := (← report "the three JSON writers (golden from Python)" (Json.writers (← fixture "tests/fixtures/lean/json-writers.txt"))) && ok
  ok := (← report "http_cache.json (golden from Python)" (Json.httpCache (← fixture "tests/fixtures/lean/http-cache-state.json") (← fixture "tests/fixtures/lean/http-cache.json"))) && ok
  ok := (← report "the driver's lines as values (golden from Python)" (Json.driverValues (← fixture "tests/fixtures/lean/driver-lines.txt") (← fixture "tests/fixtures/lean/driver-values.txt"))) && ok
  ok := (← report "round trip of data files" (← RoundTrip.tests root)) && ok
  ok := (← report "failing streams" (← Units.failingStreams)) && ok
  ok := (← report "title starts" Units.titleStarts) && ok
  ok := (← report "Unicode lookups on every code point (golden from Python)" (Text.lookups (← fixture "tests/fixtures/lean/unicode.txt"))) && ok
  ok := (← report "SHA-1, lower case, titles and truncate (golden from Python)" (Text.texts (← fixture "tests/fixtures/lean/text.txt"))) && ok
  ok := (← report "lines and words no golden may have" Text.goldenTests) && ok
  ok := (← report "packed tables" Text.decoding) && ok
  ok := (← report "SHA-1 examples" Text.sha1Examples) && ok
  ok := (← report "SHA-256 (golden from Python)" (Sha256.lengths (← fixture "tests/fixtures/lean/sha256.txt"))) && ok
  ok := (← report "SHA-256 examples" Sha256.examples) && ok
  ok := (← report "padding of long messages" Sha256.paddings) && ok
  ok := (← report "texts of a million characters" Text.longTexts) && ok
  ok := (← report "links and ids (golden from Python)" (Links.golden (← fixture "tests/fixtures/lean/links.txt"))) && ok
  ok := (← report "rows no golden of links may have, and faults" Links.rules) && ok
  ok := (← report "links of a million characters" (Links.longTexts ())) && ok
  let (counts, quoting) := Quoting.golden (← fixture "tests/fixtures/lean/quoting.txt")
  ok := (← report s!"quoting and fixed words (golden from Python: {counts})" quoting) && ok
  ok := (← report "rows of quoting no golden may have" Quoting.rowTests) && ok
  ok := (← report "quoting long texts, long lists and deep values" (Quoting.largeValues ())) && ok
  ok := (← report "harness self-tests" Harness.selfTests) && ok
  -- The harness on the hand-written cases.
  let declaredText ← IO.FS.readFile (root / "lean" / "eval-functions.txt")
  match Harness.parseDeclared declaredText with
  | .error e => IO.println s!"FAIL {e}"; ok := false
  | .ok declared =>
    let mismatches := Harness.checkDeclared registry declared
    for m in mismatches do IO.println s!"FAIL eval-functions.txt: {m}"
    ok := mismatches.isEmpty && ok
    let mut pairs : Array Harness.Pair := #[]
    let files := #[("cases.jsonl", "expected.jsonl"), ("cases-3.12.jsonl", "expected-3.12.jsonl")]
    for (cases, expected) in files do
      match Harness.pairsOf cases (← fixture s!"tests/fixtures/eval/{cases}") (← fixture s!"tests/fixtures/eval/{expected}") with
      | .ok ps => pairs := pairs ++ ps
      | .error e => IO.println s!"FAIL {e}"; ok := false
    let r := Harness.run registry declared pairs answer
    IO.println "harness on tests/fixtures/eval/:"
    for l in r.fileLines (files.map (·.1)) ++ r.lines do IO.println s!"  {l}"
    for f in r.failures do IO.println s!"  FAIL {f}"
    ok := r.failures.isEmpty && ok
  -- The protocol, through the program itself.
  let some bin := (← IO.appPath).parent | throw (IO.userError "no folder for the test program")
  ok := (← report "protocol through pipes" (← Protocol.run (bin / "news-lean"))) && ok
  IO.println (if ok then "all tests passed" else "TESTS FAILED")
  return if ok then 0 else 1

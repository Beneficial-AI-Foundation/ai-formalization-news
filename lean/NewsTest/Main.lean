/-
`lake test`: the unit tests, the harness's own tests, the harness on the hand-written cases
(`tests/fixtures/eval/`), and the protocol through real pipes. Exit 1 on any failure.
-/
import News
import NewsTest.Util

-- driver
import NewsTest.Units
import NewsTest.Harness
import NewsTest.Protocol

-- json
import NewsTest.Json
import NewsTest.RoundTrip
import NewsTest.Loads

-- links
import NewsTest.Links

-- text
import NewsTest.Text
import NewsTest.Quoting

-- hash
import NewsTest.Sha256

-- dates
import NewsTest.Dates

-- items
import NewsTest.Items

-- network
import NewsTest.Net

open NewsTest News.Eval

/-- The repository's top folder: this program is `lean/.lake/build/bin/news_test`. -/
def repoRoot : IO System.FilePath := do
  let exe ← IO.appPath
  let some bin := exe.parent | throw (IO.userError "no folder for the test program")
  let root := bin / ".." / ".." / ".." / ".."
  unless ← (root / "lean" / "eval-functions.txt").pathExists do
    throw (IO.userError s!"{root} holds no lean/eval-functions.txt")
  return root

/-- The lines of the report: each test module's own, in a block for each topic. A new module's import
and its line here go at the end of its topic's blocks (D66). -/
def reports (root : System.FilePath) : Reports := List.flatten [
  -- driver
  Units.reports root,
  Harness.reports,
  Protocol.reports,

  -- json
  Json.reports root,
  RoundTrip.reports root,
  Loads.reports root,

  -- links
  Links.reports root,

  -- text
  Text.reports root,
  Quoting.reports root,

  -- hash
  Sha256.reports root,

  -- dates
  Dates.reports root,

  -- items
  Items.reports root,

  -- network
  Net.reports root,
]

def report (name : String) (c : Checks) : IO Bool := do
  IO.println s!"{name}: {c.ran - c.failures.size} of {c.ran} checks passed"
  for f in c.failures do IO.println s!"  FAIL {f}"
  return c.failures.isEmpty

def main (args : List String) : IO UInt32 := do
  match args with
  | [] => pure ()
  | ["roundtrip", dir] => return ← RoundTrip.main dir
  | ["eval"] => return ← Protocol.evalOne
  | _ =>
    IO.eprintln "usage: news_test [roundtrip DATA_DIR | eval]"
    return 2
  let root ← repoRoot
  let mut ok := true
  for line in reports root do
    let (name, checks) ← line
    ok := (← report name checks) && checks.ran > 0 && ok  -- a line without checks is a mistake
  -- The harness on the hand-written cases.
  let fixture (path : String) := readRepo root path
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
  IO.println (if ok then "all tests passed" else "TESTS FAILED")
  return if ok then 0 else 1

/-
The harness (D59; plan for phase 1, S5): `news-lean eval`'s answers against Python's on the
hand-written cases, paired by line number.

A line is compared when Python answered `bad_line` or `unknown_function` (decided before any
function runs, so they hold from the first build on), or when its function is in the registry,
unless one of that function's declared skips applies. Any other line is not selected: its function
is not in this build. Every selected line ends compared or skipped for a reason
`lean/eval-functions.txt` declares for its function; anything else fails the harness, as does a
registry function with no compared line, or no compared line at all.
-/
import News
import NewsTest.Util

namespace NewsTest.Harness

open News.Json News.Eval

/-- A function `lean/eval-functions.txt` declares, with the skips it may make. -/
structure Declared where
  name : String
  skips : Array String
  deriving Repr, BEq

/-- Repeats in a list, each once. -/
def repeats (xs : Array String) : Array String := Id.run do
  let mut seen : Array String := #[]
  let mut out : Array String := #[]
  for x in xs do
    if seen.contains x then
      unless out.contains x do out := out.push x
    else seen := seen.push x
  return out

/-- The sample of `lean/eval-functions.txt`'s format that all three of its readers are tested on
(tests/test_lean.py holds the same text). -/
def sampleDeclarations : String :=
  "# a comment\n  \t# an indented comment\n\ntitle_starts_with\n\titem_matches\tskip=unless-ok  skip=x \n"

/-- `lean/eval-functions.txt`. Its format, which `lean/scripts/parity.sh names` and
`tests/test_lean.py` read alike: a line whose first non-blank character is `#` is a comment, and a
blank line is ignored; any other line is a function's name and then a `skip=REASON` word for each
skip it declares, separated by spaces or tabs. A name or a reason given twice is refused. -/
def parseDeclared (text : String) : Except String (Array Declared) := do
  let mut out : Array Declared := #[]
  for raw in text.splitOn "\n" do
    let line := raw.trimAscii.toString
    if line.isEmpty || line.startsWith "#" then continue
    let words := ((line.replace "\t" " ").splitOn " ").filter (!·.isEmpty)
    match words with
    | [] => continue
    | name :: rest =>
      let mut skips : Array String := #[]
      for w in rest do
        if w.startsWith "skip=" && w.length > 5 then skips := skips.push (w.drop 5).toString
        else throw s!"eval-functions.txt: `{w}` after {name} is not skip=REASON"
      if out.any (·.name == name) then throw s!"eval-functions.txt: {name} twice"
      unless (repeats skips).isEmpty do throw s!"eval-functions.txt: {name} declares {repeats skips} twice"
      out := out.push { name, skips }
  return out

/-- Whether the registry and the declarations name the same functions with the same skips, each
function and each skip of a function once on both sides (a repeated name would leave one adapter
unreachable and credit it with the other's lines). -/
def checkDeclared (reg : Array Entry) (declared : Array Declared) : Array String := Id.run do
  let mut out : Array String := #[]
  for name in repeats (reg.map (·.name)) do
    out := out.push s!"{name} is in the registry more than once"
  for name in repeats (declared.map (·.name)) do
    out := out.push s!"{name} is in eval-functions.txt more than once"
  for e in reg do
    let reasons := e.skips.map (·.reason)
    for r in repeats reasons do
      out := out.push s!"{e.name}: the registry has two skips named {r}"
    match declared.find? (·.name == e.name) with
    | none => out := out.push s!"{e.name} is in the registry but not in eval-functions.txt"
    | some d =>
      unless reasons.all d.skips.contains && d.skips.all reasons.contains do
        out := out.push s!"{e.name}: the registry skips {reasons}, eval-functions.txt declares {d.skips}"
  for d in declared do
    unless reg.any (·.name == d.name) do
      out := out.push s!"{d.name} is in eval-functions.txt but not in the registry"
  return out

/-- One case and Python's answer to it. -/
structure Pair where
  file : String
  number : Nat
  case : ByteArray
  expected : ByteArray

/-- The pairs of a cases file and its answers file, by line number. -/
def pairsOf (file : String) (cases expected : ByteArray) : Except String (Array Pair) := do
  let cs := splitLines cases
  let es := splitLines expected
  if cs.size != es.size then throw s!"{file}: {cs.size} cases but {es.size} answers"
  return (cs.zip es).mapIdx fun n (c, e) => { file, number := n + 1, case := c, expected := e }

/-- What the harness does with one pair. -/
inductive Decision where
  /-- Compared, counted under `bad_line`, `unknown_function` or the function's name. -/
  | compare (group : String)
  /-- Not selected: a function this build does not have. -/
  | notSelected (fn : String)
  /-- Skipped by one of the function's skip rules. -/
  | skip (fn reason : String)
  /-- Python answered with a function's result, but the harness cannot read the function's name. -/
  | unreadable
  deriving Repr, BEq

def classify (reg : Array Entry) (p : Pair) : Decision :=
  let expected := (String.fromUTF8? p.expected).getD ""
  if expected == errorLine .badLine then .compare "bad_line"
  else if expected == errorLine .unknownFunction then .compare "unknown_function"
  else
    match (read p.case maxDepth).toOption.bind callName? with
    | none => .unreadable
    | some fn =>
      match find? reg fn with
      | none => .notSelected fn
      | some e =>
        match e.skips.find? (·.applies p.expected) with
        | some rule => .skip fn rule.reason
        | none => .compare fn

/-- Counts by key, in the order keys first appear. -/
def bump (xs : Array (String × Nat)) (k : String) : Array (String × Nat) :=
  match xs.findIdx? (·.1 == k) with
  | some i => xs.modify i fun (k, n) => (k, n + 1)
  | none => xs.push (k, 1)

def countOf (xs : Array (String × Nat)) (k : String) : Nat := ((xs.find? (·.1 == k)).map (·.2)).getD 0

structure Report where
  compared : Array (String × Nat) := #[]
  skipped : Array (String × Nat) := #[]
  notSelected : Array (String × Nat) := #[]
  /-- Lines by file, and by file and outcome (`compared`, `skipped`, `not selected`). -/
  byFile : Array (String × Nat) := #[]
  failures : Array String := #[]

/-- The harness on `pairs`, with the functions of `reg`, the declarations `declared`, and the
driver's answer `answerOf`. -/
def run (reg : Array Entry) (declared : Array Declared) (pairs : Array Pair)
    (answerOf : ByteArray → Outcome) : Report := Id.run do
  let mut r : Report := {}
  for p in pairs do
    let at_ := s!"{p.file} line {p.number}"
    let decision := classify reg p
    let outcome := match decision with
      | .compare _ => "compared"
      | .skip _ _ => "skipped"
      | .notSelected _ => "not selected"
      | .unreadable => "unreadable"
    r := { r with byFile := bump (bump r.byFile p.file) s!"{p.file} {outcome}" }
    match decision with
    | .compare group =>
      r := { r with compared := bump r.compared group }
      let expected := (String.fromUTF8? p.expected).getD ""
      let got := answerOf p.case
      unless got == .answer expected do
        let msg := s!"{at_} ({display p.case}): Lean {repr got}, Python {display p.expected}"
        r := { r with failures := r.failures.push msg }
    | .notSelected fn => r := { r with notSelected := bump r.notSelected fn }
    | .skip fn reason =>
      let isDeclared := declared.any fun d => d.name == fn && d.skips.contains reason
      if isDeclared then r := { r with skipped := bump r.skipped s!"{fn} ({reason})" }
      else r := { r with failures := r.failures.push s!"{at_}: an undeclared skip of {fn} ({reason})" }
    | .unreadable =>
      let msg := s!"{at_}: Python answered {display p.expected}, but the harness cannot read the line's function"
      r := { r with failures := r.failures.push msg }
  for e in reg do
    if countOf r.compared e.name == 0 then
      r := { r with failures := r.failures.push s!"{e.name} is in this build but no line of it was compared" }
  if r.compared.all (·.2 == 0) then
    r := { r with failures := r.failures.push "no line was compared" }
  return r

/-- One line for each file: its lines, and how many were compared, skipped and not selected. -/
def Report.fileLines (r : Report) (files : Array String) : Array String :=
  files.map fun f =>
    s!"{f}: {countOf r.byFile f} lines, {countOf r.byFile s!"{f} compared"} compared, " ++
    s!"{countOf r.byFile s!"{f} skipped"} skipped, {countOf r.byFile s!"{f} not selected"} not selected"

def Report.lines (r : Report) : Array String :=
  #["compared, by function or error kind:"] ++ r.compared.map (fun (k, n) => s!"  {k}: {n}") ++
  #[s!"skipped, by declared reason: {if r.skipped.isEmpty then "none" else ""}"] ++
    r.skipped.map (fun (k, n) => s!"  {k}: {n}") ++
  #[s!"not selected (not in this build): {r.notSelected.foldl (· + ·.2) 0} lines of " ++
    s!"{r.notSelected.size} functions"]

/-- The harness's own tests: each way it must fail, on made-up pairs and a registry of its own
(one function, `title_starts_with`), so they hold whatever the build's registry holds. -/
def selfTests : Checks := Id.run do
  let mut c : Checks := {}
  let single : Array Entry := #[{ name := "title_starts_with", adapter := titleStartsWithAdapter }]
  let ask := answerWith single
  -- A function of the 20 this registry does not have.
  let absent := (knownFunctions.find? fun name => (find? single name).isNone).getD ""
  let tsw := { file := "t", number := 1, case := "{\"fn\": \"title_starts_with\", \"args\": [\"Bump\", [\"Bump\"]]}".toUTF8,
               expected := "{\"ok\": true}".toUTF8 : Pair }
  let badLine := { file := "t", number := 2, case := "not json".toUTF8, expected := (errorLine .badLine).toUTF8 : Pair }
  let declared : Array Declared := #[{ name := "title_starts_with", skips := #[] }]
  let skipping := single.map fun e => { e with skips := #[{ reason := "made-up", applies := fun _ => true }] }
  let has (r : Report) (s : String) := r.failures.any fun f => (f.splitOn s).length > 1
  -- A good pair passes, and is counted by file.
  let r := run single declared #[tsw, badLine] ask
  c := c.check (r.failures.isEmpty && countOf r.byFile "t compared" == 2) "harness: a good pair passes"
  -- A skip its declarations do not name fails; a declared one is counted, not compared.
  c := c.check (has (run skipping declared #[tsw, badLine] ask) "an undeclared skip")
    "harness: an undeclared skip fails"
  let declaredSkip := #[{ name := "title_starts_with", skips := #["made-up"] : Declared }]
  let r := run skipping declaredSkip #[tsw, badLine] ask
  c := c.check (!has r "undeclared" && countOf r.skipped "title_starts_with (made-up)" == 1)
    "harness: a declared skip is counted"
  c := c.check (has r "no line of it was compared") "harness: a function with only skipped lines fails"
  -- No compared line of a registry function, or none at all.
  c := c.check (has (run single declared #[badLine] ask) "no line of it was compared")
    "harness: a registry function with no compared line fails"
  c := c.check (has (run single declared #[] ask) "no line was compared") "harness: no compared line fails"
  -- A wrong answer, a fault on a selected line, and a line whose function cannot be read.
  c := c.check (has (run single declared #[{ tsw with expected := "{\"ok\": false}".toUTF8 }] ask) "Lean")
    "harness: a different answer fails"
  let fault := { file := "t", number := 3, case := s!"\{\"fn\": \"{absent}\", \"args\": [\"x\"]}".toUTF8,
                 expected := (errorLine .badLine).toUTF8 : Pair }
  c := c.check (has (run single declared #[tsw, fault] ask) "not in this build")
    "harness: a fault on a selected line fails"
  c := c.check (has (run single declared #[tsw, { badLine with expected := "{\"ok\": 1}".toUTF8 }] ask)
    "cannot read") "harness: an unreadable line fails"
  -- The declarations against the registry, repeats on either side included.
  c := c.check (checkDeclared single declared).isEmpty "harness: the registry matches its declarations"
  c := c.check (!(checkDeclared single #[]).isEmpty) "harness: a function missing from eval-functions.txt"
  c := c.check (!(checkDeclared skipping declared).isEmpty) "harness: a skip missing from eval-functions.txt"
  c := c.check (!(checkDeclared single (declared.push { name := absent, skips := #[] })).isEmpty)
    "harness: a declared function missing from the registry"
  let twice := single.push { name := "title_starts_with", adapter := fun _ => pure (.bool false) }
  c := c.check ((checkDeclared twice declared).any fun m => (m.splitOn "more than once").length > 1)
    "harness: two adapters under one name"
  let twoRules := single.map fun e => { e with skips := #[{ reason := "r", applies := fun _ => true },
                                                          { reason := "r", applies := fun _ => false }] }
  c := c.check ((checkDeclared twoRules #[{ name := "title_starts_with", skips := #["r"] }]).any
    fun m => (m.splitOn "two skips named r").length > 1) "harness: two predicates under one reason"
  -- eval-functions.txt's format: spaces or tabs, comments after leading blanks, no repeats.
  c := c.check ((parseDeclared sampleDeclarations).toOption ==
    some #[{ name := "title_starts_with", skips := #[] }, { name := "item_matches", skips := #["unless-ok", "x"] }])
    "harness: eval-functions.txt is read"
  c := c.check ((parseDeclared "a\na\n").toOption.isNone) "harness: a function declared twice"
  c := c.check ((parseDeclared "a skip=r skip=r\n").toOption.isNone) "harness: a reason declared twice"
  c := c.check ((parseDeclared "a b\n").toOption.isNone) "harness: a word that is not skip=REASON"
  return c

def reports : Reports := [
  do return ("harness self-tests", selfTests),
]

end NewsTest.Harness

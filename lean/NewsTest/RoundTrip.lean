/-
The round trip (D61): every JSON file of a data folder, read under its policy and written back by
`dumpJson`, gives the same bytes. `news_test roundtrip DATA_DIR` runs it for
`lean/scripts/roundtrip.sh`, and `lake test` runs it on `tests/fixtures/build/`.

Beside that, each row of an archive file, of `news.json` and of `hidden.json` goes through its item type
and back (D68), once every file has come back the same.

The files can hold the archive's text, so a failure names the file and a byte offset (from 0), and
never what stands there. The names are the folder's own, so they are quoted (`quoted`).

It opens nothing but folders and regular files of the data folder: a symbolic link, a pipe or any
other special file there is a failure, whatever its name. An entry is looked at first and opened
afterwards, so the folder must not change meanwhile.
-/
import News
import NewsTest.Util

namespace NewsTest.RoundTrip

open News.Json System

/-- Containers nested in a data file; the published ones nest 5 deep. -/
def maxDepth : Nat := 20

/-- A file's place in the data folder, folder by folder. -/
abbrev Place := List String

def pathOf (dir : FilePath) (place : Place) : FilePath :=
  place.foldl (fun (p : FilePath) (name : String) => p / name) dir

/-- A place as a failure names it: a JSON text in ASCII, so a line break or an escape character in a
name cannot start a line of the CI log or change how it shows. -/
def quoted (place : Place) : String :=
  pushQuoted true "" (if place.isEmpty then "." else "/".intercalate place)

/-- The policy each JSON file of the data branch is read under (docs/LEAN_BACKEND.md, "Files and
state"); none for a file it does not know. -/
def policyOf? : Place → Option Policy
  | ["archive", _] | ["search.json"] | ["seen.json"] => some .strict
  | ["news.json"] | ["hidden.json"] | ["meta.json"] => some .published
  | _ => none

def policyName : Policy → String
  | .strict => "strict"
  | .published => "published"
  | .driverLine => "driver line"

/-- The files a data folder must hold, besides one or more in `archive/`. -/
def named : Array String := #["news.json", "hidden.json", "search.json", "seen.json", "meta.json"]

/-- Why the system refused to read something, in words of our own: its message holds the path. -/
def unreadable : IO.Error → String
  | .noFileOrDirectory .. => "could not be read: no such file or folder"
  | .permissionDenied .. => "could not be read: permission denied"
  | _ => "could not be read"

/-- The `.json` files in and below `dir`, in order, `.git` at its top left out; and among them, with
the reason, each entry that is neither a regular file nor a folder, or that could not be read. Only
`dir` itself may be a symbolic link. -/
partial def entries (dir : FilePath) (above : Place := []) : IO (Array (Place × Option String)) := do
  let listed ← match ← (pathOf dir above).readDir.toBaseIO with
    | .ok listed => pure (listed.qsort (·.fileName < ·.fileName))
    | .error e => return #[(above, some (unreadable e))]
  let mut out := #[]
  for entry in listed do
    let place := above ++ [entry.fileName]
    if place == [".git"] then continue
    match ← entry.path.symlinkMetadata.toBaseIO with
    | .error e => out := out.push (place, some (unreadable e))
    | .ok info => match info.type with
      | .dir => out := out ++ (← entries dir place)
      | .file => if entry.fileName.endsWith ".json" then out := out.push (place, none)
      | .symlink => out := out.push (place, some "a symbolic link")
      | .other => out := out.push (place, some "neither a file nor a folder")
  return out

/-- The offset of the first byte that is not part of a UTF-8 character, from `i` on. -/
partial def firstNotUTF8 (b : ByteArray) (i : Nat := 0) : Nat :=
  if h : b.validateUTF8At i = true then
    firstNotUTF8 b (i + (b[i]'(ByteArray.lt_size_of_validateUTF8At h)).utf8ByteSize (ByteArray.isUTF8FirstByte_of_validateUTF8At h))
  else i

/-- The offset of the first number of valid JSON that `rule` does not take, or the first text that
holds a lone surrogate, from `i` on. -/
partial def firstRefused (rule : NumberRule) (b : ByteArray) (i : Nat := 0) : Nat :=
  if h : i < b.size then
    let c := b[i]
    if c == 34 then
      match Read.scanText b (i + 1) with
      | .ok j =>
        if ((Read.slice b (i + 1) j).toOption.bind decodeText?).isNone then i else firstRefused rule b (j + 1)
      | .error _ => i
    else if c == 45 || (48 ≤ c && c ≤ 57) then
      match Read.scanNumber b i with
      | .ok j => if (Read.slice b i j).toOption.any rule.takes then firstRefused rule b j else i
      | .error _ => i  -- -Infinity
    else if c == 73 || c == 78 then i  -- Infinity and NaN
    else firstRefused rule b (i + 1)
  else i

/-- The offset of the first byte in which `a` and `b` differ, from `i` on, or the length of the
shorter. -/
partial def firstDifference (a b : ByteArray) (i : Nat := 0) : Nat :=
  if h : i < a.size ∧ i < b.size then
    if a[i]'h.1 == b[i]'h.2 then firstDifference a b (i + 1) else i
  else i

/-- What is wrong with a file's round trip under a policy, if anything. -/
def problem? (policy : Policy) (bytes : ByteArray) : Option String :=
  match read bytes maxDepth with
  | .error .notUTF8 => some s!"not UTF-8 at byte {firstNotUTF8 bytes}"
  | .error (.syntax i) => some s!"not JSON at byte {i}"
  | .error (.tooDeep i) => some s!"nested more than {maxDepth} deep at byte {i}"
  | .error (.repeatedKey i) => some s!"a key given twice at byte {i}"
  | .error e => some s!"refused for a reason this reader does not have: {repr e}"
  | .ok raw =>
    match check policy raw, toValue policy raw with
    | .ok (), .ok v =>
      let written := (dumpJson v).toUTF8
      if written == bytes then none
      else some <| s!"written back, it differs first at byte {firstDifference bytes written} " ++
        s!"({bytes.size} bytes read, {written.size} written)"
    | .error _, .error _ =>
      some s!"the {policyName policy} policy refuses what is at byte {firstRefused policy.rule bytes}"
    | _, _ => some "the policy's check and its conversion disagree"

/-- The round trip of one regular file: its size, and what is wrong, if anything. -/
def roundTrip (dir : FilePath) (place : Place) : IO (Nat × Option String) := do
  let some policy := policyOf? place | return (0, some "a JSON file with no policy")
  match ← (IO.FS.readBinFile (pathOf dir place)).toBaseIO with
  | .ok bytes => return (bytes.size, problem? policy bytes)
  | .error e => return (0, some (unreadable e))

/-- What a run found: the files that came back the same, and a line for each failure. -/
structure Report where
  same : Array Place := #[]
  bytes : Nat := 0
  failures : Array String := #[]

def Report.fail (r : Report) (place : Place) (what : String) : Report :=
  { r with failures := r.failures.push s!"{quoted place}: {what}" }

/-- The round trip of every JSON file under `dir`, which must hold the files `required` names and,
with `archive`, one or more files in `archive/`. -/
def run (dir : FilePath) (required : Array String) (archive : Bool) : IO Report := do
  let mut r : Report := {}
  let found ← entries dir
  for name in required do
    unless found.any (·.1 == [name]) do r := r.fail [name] "missing"
  if archive && !found.any (fun (p, _) => p.length == 2 && p.head? == some "archive") then
    r := r.fail ["archive", "*.json"] "missing"
  for (place, refused) in found do
    let (size, wrong) ← if refused.isSome then pure (0, refused) else roundTrip dir place
    r := { r with bytes := r.bytes + size }
    r := match wrong with
      | none => { r with same := r.same.push place }
      | some what => r.fail place what
  return r

/-! ### Rows through their types -/

/-- Whether the rows of a file are those of a page (`some true`) or stored ones; none for another file. -/
def pageRows? : Place → Option Bool
  | ["archive", _] => some false
  | ["news.json"] | ["hidden.json"] => some true
  | _ => none

/-- What is wrong with a row as an item, if anything. `write` is `Item.toValue`, but in the tests. -/
def rowProblem? (page : Bool) (row : Value) (write : News.Items.Item page → Value) : Option String :=
  match News.Items.Item.ofValue? row with
  | none => some s!"is no {if page then "item of a page file" else "stored item"}"
  | some i => if dumpJson (write i) == dumpJson row then none else some "is written back otherwise by its type"

/-- How many rows `bytes` holds, a file whose rows are of a page or stored, and what is wrong with each, by
its number (from 0). -/
def rowsOf (page : Bool) (bytes : ByteArray) (write : News.Items.Item page → Value := News.Items.Item.toValue) :
    Nat × Array String :=
  match (read bytes maxDepth).toOption.bind fun raw => (toValue (if page then .published else .strict) raw).toOption with
  | some (.obj fields) =>
    match fields.find? (·.1 == "items") with
    | some (_, .arr rows) =>
      (rows.size, rows.zipIdx.filterMap fun (row, n) => (rowProblem? page row write).map (s!"item number {n} {·}"))
    | _ => (0, #["holds no array of items"])
  | _ => (0, #["holds no array of items"])

/-- The rows of every file under `dir` whose rows have a type: how many there are, and a line for each
failure. The files are those a round trip has just passed. -/
def runRows (dir : FilePath) (places : Array Place) : IO (Nat × Array String) := do
  let mut count := 0
  let mut failures := #[]
  for place in places do
    let some page := pageRows? place | continue
    let (rows, wrong) ← match ← (IO.FS.readBinFile (pathOf dir place)).toBaseIO with
      | .ok bytes => pure (rowsOf page bytes)
      | .error e => pure (0, #[unreadable e])
    count := count + rows
    failures := failures ++ wrong.map (s!"{quoted place}: {·}")
  return (count, failures)

/-- `news_test roundtrip DATA_DIR`: the failures on standard error with status 1, or one line on standard
output, `round trip: N files, B bytes, each written back as it was read; R rows, each the same through its
item type`, with status 0. -/
def main (dir : FilePath) : IO UInt32 := do
  let r ← run dir named true
  for f in r.failures do IO.eprintln s!"round trip: {f}"
  unless r.failures.isEmpty do return 1
  let (rows, failures) ← runRows dir r.same
  for f in failures do IO.eprintln s!"round trip: {f}"
  unless failures.isEmpty do return 1
  IO.println (s!"round trip: {r.same.size} files, {r.bytes} bytes, each written back as it was read; " ++
    s!"{rows} rows, each the same through its item type")
  return 0

/-! ### Tests -/

/-- `ln` and `mkfifo`, since `IO.FS` makes neither a symbolic link nor a pipe. -/
def command (cmd : String) (args : Array String) : IO Unit := do
  let done ← IO.Process.output { cmd, args }
  unless done.exitCode == 0 do throw (IO.userError s!"{cmd} {args}: {done.stderr}")

/-- The check on `tests/fixtures/build/`, and each way it must fail, on made-up folders. -/
def tests (root : FilePath) : IO Checks := do
  let mut c : Checks := {}
  let build := root / "tests" / "fixtures" / "build"
  for (dir, required, archive, files) in [(build / "snapshot", #[], true, 2),
      (build / "expected", #["news.json", "hidden.json", "search.json"], false, 3)] do
    let r ← run dir required archive
    c := c.check (r.failures.isEmpty && r.same.size == files) s!"round trip of {dir}: {r.same}, {r.failures}"
  -- A folder with every named file passes; `secret` must show in no failure.
  let secret := "SENTINEL"
  let items := "{\n \"items\": [\n  {\n   \"title\": \"" ++ secret ++ " \u00e9\",\n   \"rank\": "
  let month : Place := ["archive", "2026-12.json"]
  let good : List (Place × ByteArray) := [
    (["news.json"], (items ++ "-1.2e-05\n  }\n ]\n}\n").toUTF8), (["hidden.json"], (items ++ "20810.0\n  }\n ]\n}\n").toUTF8),
    (["meta.json"], "{\n \"seconds\": 3.9,\n \"claude\": {},\n \"errors\": []\n}\n".toUTF8),
    (["search.json"], "[]\n".toUTF8), (["seen.json"], "{}\n".toUTF8), (month, (items ++ "12\n  }\n ]\n}\n").toUTF8),
    (["README.md"], "not JSON".toUTF8), ([".git", "x.json"], "not JSON".toUTF8)]
  let runOn (files : List (Place × ByteArray)) (more : FilePath → IO Unit) : IO Report := IO.FS.withTempDir fun dir => do
    for (place, bytes) in files do
      let path := pathOf dir place
      if let some parent := path.parent then IO.FS.createDirAll parent
      IO.FS.writeBinFile path bytes
    more dir
    run dir named true
  let without (place : Place) := good.filter (·.1 != place)
  let put (place : Place) (bytes : ByteArray) := without place ++ [(place, bytes)]
  let text (place : Place) (s : String) := put place s.toUTF8
  let nothing (_ : FilePath) : IO Unit := pure ()
  let link (target name : String) (dir : FilePath) := command "ln" #["-s", target, (dir / name).toString]
  let pipe (name : String) (dir : FilePath) := command "mkfifo" #[(dir / name).toString]
  -- Folders that pass. `meta.json` may hold a longer token total than the archive's 18 digits.
  let ones (n : Nat) := "".pushn '1' n
  let total (digits : String) := "{\n \"claude\": {\n  \"input_tokens\": " ++ digits ++ "\n }\n}\n"
  let mut pass := [("a good folder", good), ("a 19-digit token total", text ["meta.json"] (total "1000000000000000000")),
    ("a token total of 4,300 digits", text ["meta.json"] (total (ones 4300)))]
  -- The changed file of each case, and the failures expected.
  let at_ := items.utf8ByteSize  -- the offset of the number after `items`
  let mut cases : List (List (Place × ByteArray) × (FilePath → IO Unit) × Array String) :=
    named.toList.map (fun name => (without [name], nothing, #[s!"\"{name}\": missing"]))
  -- The policy of each file, on numbers one of the two takes.
  for number in ["1.5", "1000000000000000000"] do
    for name in ["news.json", "hidden.json", "meta.json"] do
      pass := pass ++ [(s!"{number} in {name}", text [name] (number ++ "\n"))]
    for place in [["search.json"], ["seen.json"], month] do
      cases := cases ++ [(text place (number ++ "\n"), nothing, #[s!"{quoted place}: the strict policy refuses what is at byte 0"])]
  for (name, files) in pass do
    let r ← runOn files nothing
    c := c.check (r.failures.isEmpty && r.same.size == 6) s!"round trip of {name}: {r.failures}"
  cases := cases ++ [
    (without month, nothing, #["\"archive/*.json\": missing"]),
    (text ["other.json"] "{}\n", nothing, #["\"other.json\": a JSON file with no policy"]),
    (text ["archive", "old", "2025-01.json"] "{}\n", nothing, #["\"archive/old/2025-01.json\": a JSON file with no policy"]),
    (text ["archive", ".git", "x.json"] "{}\n", nothing, #["\"archive/.git/x.json\": a JSON file with no policy"]),
    (text ["seen.json"] "{}", nothing, #["\"seen.json\": written back, it differs first at byte 2 (2 bytes read, 3 written)"]),
    (text ["seen.json"] ("{\n \"" ++ secret ++ "\": \"\\u00e9\"\n}\n"), nothing,
      #["\"seen.json\": written back, it differs first at byte 16 (26 bytes read, 22 written)"]),
    (text ["meta.json"] "{\n \"seconds\": 3.90\n}\n", nothing,
      #["\"meta.json\": written back, it differs first at byte 17 (21 bytes read, 20 written)"]),
    (text ["meta.json"] "{\n \"seconds\": 1E+16\n}\n", nothing,
      #["\"meta.json\": written back, it differs first at byte 15 (22 bytes read, 22 written)"]),
    (text ["meta.json"] (total (ones 4301)), nothing, #["\"meta.json\": the published policy refuses what is at byte 33"]),
    (text month (items ++ "1.5\n  }\n ]\n}\n"), nothing,
      #[s!"\"archive/2026-12.json\": the strict policy refuses what is at byte {at_}"]),
    (text ["news.json"] (items ++ "1e400\n  }\n ]\n}\n"), nothing,
      #[s!"\"news.json\": the published policy refuses what is at byte {at_}"]),
    (text ["news.json"] (items ++ "-Infinity\n  }\n ]\n}\n"), nothing,
      #[s!"\"news.json\": the published policy refuses what is at byte {at_}"]),
    (text ["news.json"] ("[1, NaN, \"" ++ secret ++ "\"]"), nothing, #["\"news.json\": the published policy refuses what is at byte 4"]),
    (text ["seen.json"] ("[\"" ++ secret ++ "\", \"\\ud800\"]"), nothing,
      #["\"seen.json\": the strict policy refuses what is at byte 13"]),
    (text ["seen.json"] ("{\"" ++ secret ++ "\": 1, \"" ++ secret ++ "\": 2}"), nothing, #["\"seen.json\": a key given twice at byte 16"]),
    (text ["seen.json"] ("[\"" ++ secret ++ "\"] x"), nothing, #["\"seen.json\": not JSON at byte 13"]),
    (text ["seen.json"] ("".pushn '[' 21), nothing, #["\"seen.json\": nested more than 20 deep at byte 20"]),
    (put ["seen.json"] ("[\"é".toUTF8 ++ ⟨#[0xC3, 0x22, 0x5D]⟩), nothing, #["\"seen.json\": not UTF-8 at byte 4"]),
    -- Links, to a file that would pass too, to a folder, to one above, to nothing; and pipes, which
    -- would keep the program waiting if it opened one.
    (without ["hidden.json"], link "news.json" "hidden.json", #["\"hidden.json\": a symbolic link"]),
    (good, link "archive" "more", #["\"more\": a symbolic link"]),
    (without month ++ [([".git", "2026-12.json"], "[]\n".toUTF8)], link ".git" "archive",
      #["\"archive/*.json\": missing", "\"archive\": a symbolic link"]),
    (good, link ".." "archive/loop", #["\"archive/loop\": a symbolic link"]),
    (without ["seen.json"], link "nowhere" "seen.json", #["\"seen.json\": a symbolic link"]),
    (good, link "nowhere" "notes", #["\"notes\": a symbolic link"]),
    (without ["news.json"], pipe "news.json", #["\"news.json\": neither a file nor a folder"]),
    (good, pipe "archive/pipe", #["\"archive/pipe\": neither a file nor a folder"]),
    -- Names that would start a line of their own, or a command of the CI log.
    (text ["bad\n::error::x.json"] "{}\n", nothing, #["\"bad\\n::error::x.json\": a JSON file with no policy"]),
    (text ["::error::x\r.json"] "{}\n", nothing, #["\"::error::x\\r.json\": a JSON file with no policy"]),
    (text ["\x1b[2K\u2028\"é", "x.json"] "{}\n", nothing, #["\"\\u001b[2K\\u2028\\\"\\u00e9/x.json\": a JSON file with no policy"]),
    (good, link "nowhere" "\n::error::", #["\"\\n::error::\": a symbolic link"])]
  for (files, more, want) in cases do
    let r ← runOn files more
    c := c.check (r.failures == want) s!"round trip: {r.failures}, not {want}"
    c := c.check (!r.failures.any fun f => (f.splitOn secret).length > 1) s!"round trip: a file's text in {want}"
    c := c.check (r.failures.all fun f => f.all fun ch => ' ' ≤ ch && ch ≤ '~') s!"round trip: more than plain ASCII in {want}"
  -- The data folder itself may be a link. What cannot be read is a failure, not the end of the run.
  c := c.merge (← IO.FS.withTempDir fun dir => do
    let mut c : Checks := {}
    IO.FS.createDirAll (dir / "data")
    IO.FS.writeFile (dir / "data" / "seen.json") "{}\n"
    link "data" "linked" dir
    let r ← run (dir / "linked") #["seen.json"] false
    c := c.check (r.failures.isEmpty && r.same == #[["seen.json"]]) s!"round trip of a linked data folder: {r.failures}"
    let gone ← roundTrip dir ["seen.json"]
    c := c.check (gone == (0, some "could not be read: no such file or folder")) s!"round trip of a file that is gone: {gone}"
    let r ← run (dir / "none") #[] false
    c := c.check (r.failures == #["\".\": could not be read: no such file or folder"]) s!"round trip of no folder: {r.failures}"
    return c)
  -- The two offsets, past characters of each length.
  let long := "aé\u2028😀".toUTF8
  for (bytes, want) in [(long, 10), (long ++ ⟨#[0xFF]⟩, 10), (long ++ ⟨#[0xF0, 0x9F, 0x98]⟩, 10), (ByteArray.empty, 0)] do
    c := c.check (firstNotUTF8 bytes == want) s!"firstNotUTF8: {firstNotUTF8 bytes}, not {want}"
  for (a, b, want) in [("", "", 0), ("abc", "abc", 3), ("abc", "ab", 2), ("ab", "abc", 2), ("abc", "abd", 2), ("xbc", "abc", 0)] do
    c := c.check (firstDifference a.toUTF8 b.toUTF8 == want) s!"firstDifference {a} {b}"
  return c

/-- The rows of `tests/fixtures/build/`, and each way the check of rows must fail. -/
def rowTests (root : FilePath) : IO Checks := do
  let mut c : Checks := {}
  let build := root / "tests" / "fixtures" / "build"
  for (dir, required, archive, rows) in [(build / "snapshot", #[], true, 23), (build / "expected", #["news.json"], false, 23)] do
    let got ← runRows dir (← run dir required archive).same
    c := c.check (got == (rows, #[])) s!"rows of {dir}: {got}"
  let secret := "SENTINEL"
  let row (more : String) : String :=
    "{\"id\": \"u:a\", \"type\": \"news\", \"source\": \"S\", \"source_id\": \"s\", \"title\": \"" ++ secret ++
    "\", \"url\": \"U\", \"authors\": [], \"published\": \"P\", \"fetched\": \"F\", \"source_text\": \"\", " ++
    "\"summary\": null, \"score\": null, \"relevant\": null" ++ more ++ "}"
  let file (rows : List String) : ByteArray := ("{\"version\": 1, \"items\": [" ++ ", ".intercalate rows ++ "]}").toUTF8
  let ranked := row ", \"group\": \"u:a\", \"rank\": 1.5"
  for (what, page, bytes, want) in [
      ("stored rows", false, file [row "", row ", \"hidden\": true"], (2, #[])),
      ("page rows", true, file [row "", ranked], (2, #[])),
      ("a page row in the archive", false, file [row "", row ", \"group\": \"u:a\"", row ""], (3, #["item number 1 is no stored item"])),
      ("rows that are no items", true, file [row ", \"x\": 1", ranked, "{}"],
        (3, #["item number 0 is no item of a page file", "item number 2 is no item of a page file"])),
      ("no array of items", true, "{\"items\": {}}".toUTF8, (0, #["holds no array of items"])),
      ("no items", false, "{\"version\": 1}".toUTF8, (0, #["holds no array of items"])),
      ("no object", false, "[]".toUTF8, (0, #["holds no array of items"]))] do
    let got := rowsOf page bytes
    c := c.check (got == want) s!"{what}: {got}, not {want}"
    c := c.check (!got.2.any fun f => (f.splitOn secret).length > 1) s!"{what}: a row's text in a failure"
  -- An item that comes back otherwise: here, one with its keys turned round.
  let turned (i : News.Items.Item true) : Value := match i.toValue with
    | .obj fields => if i.group.isSome then .obj fields.reverse else .obj fields
    | v => v
  let got := rowsOf true (file [row "", ranked]) turned
  c := c.check (got == (2, #["item number 1 is written back otherwise by its type"])) s!"an item that comes back otherwise: {got}"
  -- Which files have rows, and of which kind; and a failure by the file's quoted name.
  c := c.check ([["archive", "2026-12.json"], ["news.json"], ["hidden.json"], ["search.json"], ["seen.json"], ["meta.json"]].map pageRows? ==
    [some false, some true, some true, none, none, none]) "the files with rows"
  c := c.merge (← IO.FS.withTempDir fun dir => do
    IO.FS.createDirAll (dir / "archive")
    IO.FS.writeBinFile (dir / "archive" / "x\n.json") (file [row ", \"group\": \"u:a\""])
    IO.FS.writeBinFile (dir / "news.json") (file [ranked])
    let got ← runRows dir #[["archive", "x\n.json"], ["news.json"], ["seen.json"]]
    let want := (2, #["\"archive/x\\n.json\": item number 0 is no stored item"])
    let gone ← (runRows dir #[["archive", "gone\n.json"], ["news.json"]]).toBaseIO
    let c := ({} : Checks).check (got == want) s!"rows of two files: {got}, not {want}"
    return match gone with
      | .ok gone => c.check (gone == (1, #["\"archive/gone\\n.json\": could not be read: no such file or folder"])) s!"rows of a file that is gone: {gone}"
      | .error _ => c.check false "rows of a file that is gone: the system's own error")
  return c

def reports (root : FilePath) : Reports := [
  do return ("round trip of data files", ← tests root),
  do return ("rows through their item types", ← rowTests root),
]

end NewsTest.RoundTrip

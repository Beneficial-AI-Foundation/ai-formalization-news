/-
The protocol through real pipes (D56, D59): the `news-lean` program, run as a client runs it.

Every read from the program has a deadline, after which the program is killed, so a missing flush
fails these tests instead of hanging them.

A fault needs a function the driver lacks, and `news-lean` will lack none one day. So the test program is
a driver too (`news_test eval`), of `title_starts_with` alone.
-/
import News
import NewsTest.Util

namespace NewsTest.Protocol

open IO.Process News.Eval

/-- How long a test waits for one answer, or for the program to end. -/
def deadlineMs : UInt32 := 10000

abbrev Piped : StdioConfig := { stdin := .piped, stdout := .piped, stderr := .piped }

def spawnEval (exe : System.FilePath) (args : Array String := #["eval"]) : IO (Child Piped) :=
  spawn { cmd := exe.toString, args, stdin := .piped, stdout := .piped, stderr := .piped }

/-- Bytes up to and including the next `\n`, or to the end of the stream. -/
partial def readLine (h : IO.FS.Handle) (acc : ByteArray := .empty) : IO ByteArray := do
  let b ← h.read 1
  if b.isEmpty then return acc
  let acc := acc.push (b.get! 0)
  if b.get! 0 == 10 then return acc else readLine h acc

/-- `act`'s result, or `none` when it takes longer than the deadline. -/
def within (act : IO α) : IO (Option α) := do
  let work ← IO.asTask (prio := .dedicated) (some <$> act)
  -- The timer wakes every 20 ms, so it ends soon after it is cancelled: the program waits for its
  -- tasks before it exits.
  let timer ← IO.asTask (prio := .dedicated) do
    let start ← IO.monoMsNow
    while (← IO.monoMsNow) - start < deadlineMs.toNat && !(← IO.checkCanceled) do
      IO.sleep 20
    return none
  let first ← IO.waitAny [work, timer]
  IO.cancel timer
  match first with
  | .ok r => return r
  | .error e => throw e

/-- What a run gave: its exit status, its standard output and its standard error. -/
structure Ran where
  status : UInt32
  out : ByteArray
  err : String

/-- Kill the program and wait for it, so no process is left behind. -/
def stop (child : Child { Piped with stdin := .null }) : IO Unit := do
  child.kill
  let _ ← child.wait

/-- Run `news-lean` with `args` on all of `input`, standard input closed after it; `none` (the
program killed and reaped) if it does not end within the deadline. A task of its own writes the
input while the output and the errors are read, so a large input cannot fill a pipe and block; it
holds the only reference to the program's standard input, which is closed when it ends. -/
def runOn (exe : System.FilePath) (input : ByteArray) (args : Array String := #["eval"]) : IO (Option Ran) := do
  let child ← spawnEval exe args
  let (stdin, child) ← child.takeStdin
  let writer ← IO.asTask (prio := .dedicated) do
    stdin.write input
    stdin.flush
  let ran ← within do
    let errors ← IO.asTask (prio := .dedicated) child.stderr.readToEnd
    let out ← child.stdout.readBinToEnd
    let err ← IO.ofExcept (← IO.wait errors)
    let status ← child.wait
    return { status, out, err : Ran }
  if ran.isNone then stop child
  let _ ← IO.wait writer  -- a program that ends early may close its input first: not a failure here
  return ran

def call (text : String) (phrases : String) : String :=
  s!"\{\"fn\": \"title_starts_with\", \"args\": [\"{text}\", [\"{phrases}\"]]}"

def bytes (parts : List (List UInt8)) : ByteArray := ⟨parts.flatten.toArray⟩

/-- Send each call and wait for its answer within the deadline. `stdin` is the only reference to
the program's standard input, so it is closed when this returns. Returns the checks and whether an
answer did not come. -/
def exchange (stdin stdout : IO.FS.Handle) (exchanges : List (String × String)) : IO (Checks × Bool) := do
  let mut c : Checks := {}
  let mut answered := 0
  for (line, want) in exchanges do
    stdin.write (line ++ "\n").toUTF8
    stdin.flush
    match ← within (readLine stdout) with
    | none =>
      return (c.check false s!"protocol: no answer to call {answered + 1} within {deadlineMs} ms while the client waits", true)
    | some got =>
      c := c.check (got == (want ++ "\n").toUTF8) s!"protocol: call {answered + 1} answered {display got}, not {want}"
      answered := answered + 1
  return (c, false)

/-- One call at a time: each answer arrives before the next call is sent; then, with the input
closed, the program ends with status 0, nothing more on standard output and nothing on standard
error. -/
def oneAtATime (exe : System.FilePath) : IO Checks := do
  let child ← spawnEval exe
  let (stdin, child) ← child.takeStdin
  let exchanges := [(call "Bump x" "Bump", "{\"ok\": true}"), (call "Bumped" "Bump", "{\"ok\": false}"),
    ("not json", "{\"error\": \"bad_line\"}"), (call "Lean 4 challenge 7" "Lean 4 challenge #", "{\"ok\": true}")]
  let (c, late) ← exchange stdin child.stdout exchanges
  if late then
    stop child
    return c
  match ← within do
      let rest ← child.stdout.readBinToEnd
      let err ← child.stderr.readToEnd
      return (rest, err, ← child.wait) with
  | none =>
    stop child
    return c.check false "protocol: the driver did not end after its input closed"
  | some (rest, err, status) =>
    return c.check (rest.isEmpty && err.isEmpty && status == 0)
      s!"protocol: after the last answer, output {display rest}, error {err} and status {status}"

/-- `news_test eval`: the driver with one function, whatever the build has. -/
def evalOne : IO UInt32 := do
  News.Eval.run (← IO.getStdin) (← IO.getStdout) (← IO.getStderr)
    #[{ name := "title_starts_with", adapter := titleStartsWithAdapter }]

def run : IO Checks := do
  let test ← IO.appPath
  let some bin := test.parent | throw (IO.userError "no folder for the test program")
  let exe := bin / "news-lean"
  let mut c ← oneAtATime exe
  let expect (name : String) (input : ByteArray) (status : UInt32) (out : String) (err : String → Bool := (·.isEmpty))
      (args : Array String := #["eval"]) (exe : System.FilePath := exe) (c : Checks) : IO Checks := do
    match ← runOn exe input args with
    | none => return c.check false s!"protocol, {name}: no end within {deadlineMs} ms"
    | some r =>
      return c.check (r.status == status && r.out == out.toUTF8 && err r.err)
        s!"protocol, {name}: status {r.status}, output {display r.out}, error {r.err}"
  let ok := "{\"ok\": true}\n"
  let bad := "{\"error\": \"bad_line\"}\n"
  let tsw := (call "a" "a").toUTF8.toList
  -- `\r` and U+2028 are inside their line: three lines, three answers.
  let input := bytes [
    "{\"fn\":\r\"title_starts_with\",\"args\":[\"a".toUTF8.toList, [0xE2, 0x80, 0xA8], "b\",[\"a\"]]}\r\n".toUTF8.toList,
    tsw, [0xE2, 0x80, 0xA8, 10],
    "{\"fn\": \"title_starts_with\", \"args\": [\"a\rb\", [\"a\"]]}\n".toUTF8.toList]
  c ← expect "\\r and U+2028 inside a line" input 0 (ok ++ bad ++ bad) (c := c)
  -- No final newline: the last line still gets its answer.
  c ← expect "no final newline" (bytes [tsw, [10], tsw]) 0 (ok ++ ok) (c := c)
  c ← expect "a final newline ends the last line" (bytes [tsw, [10]]) 0 ok (c := c)
  -- Empty lines are bad lines; empty input has no lines.
  c ← expect "an empty line" (bytes [[10]]) 0 bad (c := c)
  c ← expect "a call and an empty line" (bytes [tsw, [10, 10]]) 0 (ok ++ bad) (c := c)
  c ← expect "no input" ByteArray.empty 0 "" (c := c)
  -- Bytes no text may hold, each a bad line.
  c ← expect "invalid UTF-8, NUL and a byte-order mark" (bytes [[0xFF, 10, 0, 10, 0xEF, 0xBB, 0xBF], tsw, [10]])
    0 (bad ++ bad ++ bad) (c := c)
  -- The reason the driver reads bytes: a raw 0xFF in a text is no UTF-8 (a bad line), while the
  -- U+FFFD a text reader would have put in its place is a character like any other.
  let ffLine := bytes ["{\"fn\": \"title_starts_with\", \"args\": [\"x".toUTF8.toList, [0xFF],
    "y\", [\"x\"]]}\n".toUTF8.toList]
  let fffdLine := bytes ["{\"fn\": \"title_starts_with\", \"args\": [\"x".toUTF8.toList, [0xEF, 0xBF, 0xBD],
    "y\", [\"x\"]]}\n".toUTF8.toList]
  c ← expect "a raw 0xFF, then U+FFFD, then an ordinary call" (ffLine ++ fffdLine ++ bytes [tsw, [10]]) 0
    (bad ++ ok ++ ok) (c := c)
  -- A fault: no answer for its line, its number on standard error, status 1, nothing after it.
  let says (words : List String) (e : String) : Bool := words.all fun w => (e.splitOn w).length > 1
  let fault := "{\"fn\": \"make_id\", \"args\": [\"https://example.org\"]}".toUTF8.toList
  c ← expect "a fault" (bytes [tsw, [10], fault, [10], tsw, [10]]) 1 ok (says ["line 2", "not in this build"])
    (exe := test) (c := c)
  c ← expect "a fault on the first line" (bytes [fault, [10], tsw, [10]]) 1 "" (says ["line 1", "not in this build"])
    (exe := test) (c := c)
  -- `news-lean` itself, stopped by an input it cannot read, a folder: the same end.
  c ← expect "an input that cannot be read" ByteArray.empty 1 "" (says ["line 1", "reading the input failed"])
    #["-c", "exec \"$0\" eval < /", exe.toString] "sh" (c := c)
  -- Anything but `eval` alone is refused.
  c ← expect "no command" ByteArray.empty 2 "" (!·.isEmpty) #[] (c := c)
  c ← expect "an argument after eval" ByteArray.empty 2 "" (!·.isEmpty) #["eval", "x"] (c := c)
  c ← expect "another command" ByteArray.empty 2 "" (!·.isEmpty) #["build"] (c := c)
  return c

def reports : Reports := [
  do return ("protocol through pipes", ← run),
]

end NewsTest.Protocol

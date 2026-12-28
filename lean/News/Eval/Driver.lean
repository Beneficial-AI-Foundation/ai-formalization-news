/-
`news-lean eval`, the single-function driver (D56, D59): the same lines in and out as
`python -m news.eval`, byte for byte.

- Input is read one byte at a time, and a line ends at `\n` only (a `\r` or a U+2028 is part of its
  line); a final `\n` ends the last line rather than starting an empty one. Reading one byte at a
  time is what lets a client send one call and wait: `IO.FS.Stream.read n` waits for all n bytes.
- Each line gets its answer, decided in this order: `bad_line` (the reader and the `driverLine`
  policy, on lexemes, with no double; then the call's shape); `unknown_function` for a name outside
  the 20; then a fault for a name of the 20 not in this build; and only then the arguments become
  values and the function runs.
- Each answer is written and flushed before the next line is read.
- Exit 0 when every line got its answer. A fault writes no line for its call, writes the line's
  number and what failed on standard error, and stops with status 1. So does a failure to read the
  input or to write an answer (a transport fault), best effort.
-/
import News.Json.Read
import News.Json.Policy
import News.Json.Write
import News.Eval.Registry

namespace News.Eval

open News.Json

/-- Objects and arrays nested in a line, the line's own object included (D56). -/
def maxDepth : Nat := 20

/-- What the driver does with one line. -/
inductive Outcome where
  /-- The answer line, without its `\n`. -/
  | answer (line : String)
  /-- A failure no kind names: no answer is written, and the driver stops. -/
  | fault (message : String)
  deriving Repr, BEq

/-- The answer line for an error kind. -/
def errorLine (k : Kind) : String := "{\"error\": \"" ++ k.word ++ "\"}"

/-- The function name of a line the policy took, when the line has a call's shape: an object
whose keys are `fn`, `args` and perhaps `note`, with `fn` a text, `args` an array and `note` a
text. Keys are compared as decoded texts. -/
def callName? (r : Raw) : Option String :=
  match r with
  | .obj fs =>
    let keys := fs.map fun (k, _) => decodeText? k
    if keys.any fun k => !(k == some "fn" || k == some "args" || k == some "note") then none else
    match field? fs "fn", field? fs "args", field? fs "note" with
    | some (.str fn), some (.arr _), none => decodeText? fn
    | some (.str fn), some (.arr _), some (.str _) => decodeText? fn
    | _, _, _ => none
  | _ => none

/-- The outcome of one line (without its `\n`), with the functions of `reg`. -/
def answerWith (reg : Array Entry) (line : ByteArray) : Outcome :=
  let bad := Outcome.answer (errorLine .badLine)
  match read line maxDepth with
  | .error _ => bad
  | .ok raw =>
  match check .driverLine raw with
  | .error _ => bad
  | .ok () =>
  match callName? raw with
  | none => bad
  | some fn =>
  if !knownFunctions.contains fn then .answer (errorLine .unknownFunction) else
  match find? reg fn with
  | none => .fault s!"{fn} is not in this build"
  | some entry =>
  match toValue .driverLine raw with
  | .error p => .fault s!"the line could not become values ({repr p})"
  | .ok (.obj fs) =>
    match ((fs.find? (·.1 == "args")).map (·.2) : Option Value) with
    | some (.arr args) =>
      match entry.adapter args with
      | .error (.refused k) => .answer (errorLine k)
      | .error (.fault message) => .fault message
      | .ok v =>
        match Json.line (.obj #[("ok", v)]) with
        | .ok text => .answer text
        | .error p => .fault s!"the answer could not be written ({repr p})"
    | _ => .fault "the call lost its arguments"
  | .ok _ => .fault "the call is not an object"

/-- The outcome of one line with this build's functions. -/
def answer (line : ByteArray) : Outcome := answerWith registry line

/-- Write a line on standard error, best effort: a failure here has nowhere left to go. -/
def tell (err : IO.FS.Stream) (message : String) : IO Unit := do
  try
    err.putStrLn message
    err.flush
  catch _ => pure ()

/-- Answer each line of `input` on `output`, one at a time, each flushed before the next line is
read. Returns the exit status: 0 when every line got its answer; 1 at a fault of a call, and 1
when reading the input or writing an answer fails (a transport fault, such as a closed pipe), each
reported with its line's number on `err`. A failed write is not tried again. -/
def run (input output err : IO.FS.Stream) (reg : Array Entry := registry) : IO UInt32 := do
  let mut line := ByteArray.empty
  let mut n := 0
  repeat
    let b ← try input.read 1 catch e => do
      tell err s!"[news-lean eval] line {n + 1}: reading the input failed ({e}); stopped"
      return 1
    let last := b.isEmpty
    if !last && b.get! 0 != 10 then
      line := line.push (b.get! 0)
    else if last && line.isEmpty then
      return 0
    else
      n := n + 1
      match answerWith reg line with
      | .answer text =>
        try
          output.write (text ++ "\n").toUTF8
          output.flush
        catch e =>
          tell err s!"[news-lean eval] line {n}: writing the answer failed ({e}); stopped"
          return 1
      | .fault message =>
        try output.flush catch _ => pure ()
        tell err s!"[news-lean eval] line {n}: {message}; stopped"
        return 1
      if last then return 0
      line := ByteArray.empty
  return 0

end News.Eval

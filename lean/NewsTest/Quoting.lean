/-
Quoting and fixed words (D65) against the golden `lean/scripts/quoting_goldens.py` wrote from Python:
every call of the nine functions, on a text in each form it can have. Then two rules that need no
Python (no cut inside an escape, no answer longer than its limit), and long texts, long lists and deep
values.
-/
import News
import NewsTest.Util
import NewsTest.Text

namespace NewsTest.Quoting

open News.Json News.Text

/-! ### The golden's values -/

/-- The code points of a text of the golden from after its opening `"`, and what follows its closing one:
`<HEX>` is one code point, and any other character itself. -/
partial def text? (units : Array UInt32) : List Char → Option (Decoded × List Char)
  | '"' :: rest => some (.ofUnits units, rest)
  | '<' :: rest => do
    let digits := rest.takeWhile (· != '>')
    let n ← NewsTest.Text.hexNat? (String.ofList digits)
    if n > 0x10FFFF then none
    text? (units.push n.toUInt32) (rest.drop (digits.length + 1))
  | c :: rest => if ' ' ≤ c && c ≤ '~' then text? (units.push c.val) rest else none
  | [] => none

mutual

/-- One value at the beginning of a text, and what follows it. -/
partial def value? : List Char → Option (Loose × List Char)
  | '"' :: rest => (text? #[] rest).map fun (text, rest) => (.str text, rest)
  | '[' :: ']' :: rest => some (.arr #[], rest)
  | '[' :: rest => items? #[] rest
  | '{' :: '}' :: rest => some (.obj #[], rest)
  | '{' :: rest => fields? #[] rest
  | rest =>
    let word := String.ofList (rest.takeWhile fun c => c.isAlphanum || c == '-' || c == '+' || c == '.')
    let rest := rest.drop word.length
    match word with
    | "" => none
    | "null" => some (.null, rest)
    | "true" => some (.bool true, rest)
    | "false" => some (.bool false, rest)
    | _ => if canWriteNumber word || (doubleOf? word).isSome || ["NaN", "Infinity", "-Infinity"].contains word then
        some (.num word, rest) else none

/-- The items of an array, from the first on. -/
partial def items? (items : Array Loose) (rest : List Char) : Option (Loose × List Char) := do
  let (item, rest) ← value? rest
  match rest with
  | ',' :: rest => items? (items.push item) rest
  | ']' :: rest => some (.arr (items.push item), rest)
  | _ => none

/-- The fields of an object, from the first on. -/
partial def fields? (fields : Array (Decoded × Loose)) (rest : List Char) : Option (Loose × List Char) := do
  let (.str key, ':' :: rest) ← value? rest | none
  if fields.any (·.1 == key) then none
  let (value, rest) ← value? rest
  match rest with
  | ',' :: rest => fields? (fields.push (key, value)) rest
  | '}' :: rest => some (.obj (fields.push (key, value)), rest)
  | _ => none

end

/-- Values with a space between them, to the end of a text. -/
partial def values? (text : String) : Option (List Loose) := go text.toList where
  go (rest : List Char) : Option (List Loose) := do
    match ← value? rest with
    | (value, []) => some [value]
    | (value, ' ' :: rest) => return value :: (← go rest)
    | _ => none

/-! ### Python's answers -/

/-- The functions of the golden, by Python's names. -/
def functions : List String := ["quoted", "plain", "clip", "path_segment", "unwritable_text", "writable", "json_text",
  "without_userinfo", "shown_url"]

/-- A text as it is and as a `units` made by hand, which no function may take for another text. -/
def forms (text : Decoded) : List Decoded := [text, .units text.points.toArray]

/-- What a function from texts to texts gives for each form of `text`, and for the `String` it may be. -/
def bothWays (text : Decoded) (onDecoded : Decoded → Decoded) (onString : String → String) : List (Option Decoded) :=
  (forms text).map (some <| onDecoded ·) ++ match text with
    | .text s => [some (.text (onString s))]
    | .units _ => []

/-- Lean's answers for one call, one for each way to make it; `none` for a call no function takes. The
limits are numbers in the arguments, as written. -/
def answers? (name : String) (args : List Loose) : Option (List (Option Decoded)) :=
  let shown (text : Decoded) (f : Decoded → String) : List (Option Decoded) := (forms text).map fun text => some (.text (f text))
  match name, args with
  | "quoted", [.str text] => some (shown text quoted ++ [some (.text (quotedValue (.str text)))])
  | "quoted", [.str text, .num limit] => limit.toNat?.map fun limit => shown text (quoted · limit)
  | "quoted", [v] | "quoted", [v, .num _] => some [some (.text (quotedValue v))]
  | "plain", [.str text] => some (shown text plain)
  | "plain", [.str text, .num limit] => limit.toNat?.map fun limit => shown text (plain · limit)
  | "clip", [.str text, .num limit] => limit.toNat?.map fun limit => bothWays text (·.clip limit) (clip · limit)
  | "path_segment", [.str key] => some (shown key fun key => pathSegment (.key key))
  | "path_segment", [.num index] => index.toNat?.map fun index => [some (.text (pathSegment (.index index)))]
  | "unwritable_text", [.str text] => some ((forms text).map fun text => (unwritableText (.str text)).map .text)
  | "unwritable_text", [v] => some [(unwritableText v).map .text]
  | "unwritable_text", [v, .str (.text path)] => some [(unwritableText v path).map .text]
  | "writable", [.str text] => some (shown text writable)
  | "json_text", [v] => some [some (.text (jsonText v))]
  | "without_userinfo", [.str url] => some (bothWays url (·.withoutUserinfo) withoutUserinfo)
  | "shown_url", [.str url] => some (bothWays url (·.shownUrl) (shownUrl ·))
  | "shown_url", [.str url, .num room] => room.toNat?.map fun room => bothWays url (·.shownUrl room) (shownUrl · room)
  | _, _ => none

/-- Whether every escape in a text is whole: a `\`, a `u` and four hex digits, or a `\` and one
character other than `u`. -/
def wholeEscapes : List Char → Bool
  | '\\' :: 'u' :: a :: b :: c :: d :: rest => [a, b, c, d].all (fun x => x.isDigit || ('a' ≤ x && x ≤ 'f')) && wholeEscapes rest
  | '\\' :: 'u' :: _ => false
  | '\\' :: _ :: rest => wholeEscapes rest
  | ['\\'] => false
  | _ :: rest => wholeEscapes rest
  | [] => true

/-- The two rules without Python, on one call and its answer: `clip` at every limit cuts what `quoted`,
`plain` and `writable` wrote (up to 60 characters of it) inside no escape and to no more than the limit;
and no answer is longer than the limit it was given (`quoted` has its two quotes even so). -/
def ownRules (name : String) (args : List Loose) (answer : Decoded) : Bool :=
  let escapes := match answer with
    | .text s => !["quoted", "plain", "writable"].contains name || s.length > 60 ||
      (List.range (s.length + 2)).all fun limit =>
        let cut := clip s limit
        wholeEscapes cut.toList && cut.length ≤ limit && s.startsWith cut
    | .units _ => true
  let size := match args with
    | [.str _, .num limit] => answer.points.length ≤ max (limit.toNat?.getD 0) (if name == "quoted" then 2 else 0)
    | [.str _] => name != "shown_url" || answer.points.length ≤ errorLimit
    | _ => true
  escapes && size

/-- One row: every way to make its call gives Python's answer, and the answer keeps the two rules. -/
def row (c : Checks) (name arguments answer : String) : Checks :=
  let call := s!"{name} {display arguments.toUTF8}"
  match values? arguments, values? answer with
  | some args, some [wanted] =>
    let python : Option (Option Decoded) := match wanted with
      | .str text => some (some text)
      | .null => some none
      | _ => none
    match python, answers? name args with
    | some python, some lean =>
      let c := c.check (lean.all (· == python)) s!"{call}: Lean {lean.map (·.map quoted)}, Python {python.map quoted}"
      match python with
      | some text => c.check (ownRules name args text) s!"{call}: an escape cut in two, or an answer longer than its limit"
      | none => c
    | _, _ => c.check false s!"{call}: no call of the function, or no text for its answer"
  | _, _ => c.check false s!"{call}: values that cannot be read"

/-- The rows of a golden: how many each function has, and the checks. A function without one fails. -/
def golden (file : ByteArray) : String × Checks := Id.run do
  let (lines, rows) := NewsTest.Text.rowsOf "quoting.txt" file functions 3
  let mut c := lines
  let mut counts : List String := []
  for name in functions do
    let rows := rows.filter (·.head? == some name)
    counts := counts ++ [s!"{name} {rows.size}"]
    c := c.check (!rows.isEmpty) s!"quoting.txt has no line for {name}"
    for r in rows do c := row c name ((r[1]?).getD "") ((r[2]?).getD "")
  return (", ".intercalate counts, c)

/-- Rows no golden may have, each of which must fail a check, beside one of each function that is good. -/
def rowTests : Checks := Id.run do
  let good := ["quoted\t\"a\" 3\t\"<22>a<22>\"", "plain\t\"<e9>\"\t\"<e9>\"", "clip\t\"ab\" 1\t\"a\"",
    "path_segment\t0\t\"0\"", "unwritable_text\t{\"a\":[1,null]}\tnull", "writable\t\"\"\t\"\"", "json_text\t[1,2]\t\"[1,2]\"",
    "without_userinfo\t\"a\"\t\"a\"", "shown_url\t\" <d800> \"\t\"<d800>\""]
  let failures (lines : List String) : Nat := (golden (String.join (lines.map (· ++ "\n"))).toUTF8).2.failures.size
  let mut c : Checks := {}
  c := c.check (failures good == 0) "good rows pass"
  for h : n in [0:good.length] do
    c := c.check (failures (good.eraseIdx n) > 0) s!"a golden without `{good[n]}` must fail"
  for bad in ["quoted\t\"a\" 3\t\"a\"", "clip\t\"a<d800>\" 1\t\"a<d800>\"", "unwritable_text\t\"<d800>\"\tnull", "unwritable_text\t\"a\"\t\"text\"",
      "writable\ta\t\"a\"", "writable\t\"a\t\"a\"", "writable\t\"a\"b\t\"a\"", "writable\t\"a\"\t\"a\" \"a\"", "writable\t\"a\"\t1",
      "writable\t\"<>\"\t\"\"", "writable\t\"<g>\"\t\"g\"", "writable\t\"<110000>\"\t\"<0>\"", "writable\t\"a\" 1\t\"a\"", "writable\t1\t\"1\"",
      "clip\t\"a\"\t\"a\"", "clip\t\"a\" -1\t\"\"", "clip\t\"a\" 1 \t\"a\"", "json_text\t[1,]\t\"[1]\"", "json_text\t[1\t\"[1]\"",
      "json_text\t{\"a\":1,\"a\":1}\t\"{<22>a<22>:1}\"", "json_text\t{1:1}\t\"?\"", "json_text\t01\t\"01\"", "json_text\tnone\t\"null\"",
      "json_text\t1. \t\"?\"", "path_segment\ttrue\t\"true\"", "path_segment\t-1\t\"-1\"", "writables\t\"a\"\t\"a\"", "writable\t\"a\""] do
    c := c.check (failures (good ++ [bad]) > 0) s!"the row `{bad}` must fail"
  c := c.check (["", "a\\\\u", "\\u00e9\\n"].all (wholeEscapes ·.toList) && !["\\", "\\\\\\", "a\\u", "\\u00e", "\\u00eg"].any (wholeEscapes ·.toList))
    "whole escapes are told from cut ones"
  c := c.check (pathSegment (.key "0") == pathSegment (.index 0) && Step.key "0" != .index 0 && Step.key "0" == .key "0" &&
    Step.key (.units #[0xD83D, 0xDE00]) != .key (.text (ofPoints [0x1F600]))) "steps that read alike are compared as they are"
  return c

/-! ### Sizes -/

/-- Texts of a million characters, a list and an object of 100,000 members and values nested 1,000 deep,
through every function without running out of stack; and values in which one long key could be read again
and again. These are Lean's own tests: Python stops some of them with a `RecursionError` (D65). (A
function, so that the test program does not work it out when it starts.) -/
def largeValues (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let million := 1000000
  let many (n : Nat) (s : String) : String := String.join (List.replicate n s)
  -- Four kinds of code point, 250,000 times: a letter, a backslash, one past U+FFFF and a surrogate.
  let repeated (n : Nat) : List UInt32 := (List.replicate n [0x61, 0x5C, 0x1F600, 0xD83D]).flatten
  let ofList (points : List UInt32) : Decoded := .ofUnits points.toArray
  let points := repeated (million / 4)
  let text := ofList points
  let json := many (million / 4) "a\\\\\\ud83d\\ude00\\ud83d"
  c := c.check (quoted text == "\"" ++ json ++ "\"" && quoted text (some (json.length + 2)) == "\"" ++ json ++ "\"")
    "quoted: a million characters"
  c := c.check (pathSegment (.key text) == json) "pathSegment: a million characters"
  let words := many (million / 4) s!"a\\\\{charOf 0x1F600}\\ud83d"
  c := c.check (plain text == words && plain text (some (3 * million)) == words) "plain: a million characters"
  c := c.check (writable text == words) "writable: a million characters"
  c := c.check (text.clip (million / 2) == ofList (repeated (million / 8)) && text.clip million == text) "clip: a million characters"
  let shown := ofList ("http://".points ++ points)
  let user := ofList ("http://".points ++ points ++ "@".points ++ points)
  c := c.check (user.withoutUserinfo == shown && user.shownUrl (2 * million) == shown) "an address of 2,000,000 characters"
  let longer := ofList (points ++ [0])
  c := c.check (text.le longer && !longer.le text && text.le text) "the order of texts of a million characters"
  let blanks := many million "\u3000"
  c := c.check (shownUrl (blanks ++ "a" ++ blanks) == "a") "shownUrl: a million blanks at either end"
  let wide := 100000
  let bad : Loose := .str (.units #[0xD800])
  let zeros := Array.replicate wide (Loose.num "-0")
  c := c.check (jsonText (.arr zeros) == "[0" ++ many (wide - 1) ",0" ++ "]") "jsonText: a list of 100,000"
  c := c.check (quotedValue (.arr zeros) == "[0" ++ many (wide - 1) ", 0" ++ "]") "quotedValue: a list of 100,000"
  c := c.check (unwritableText (.arr zeros) == none && unwritableText (.arr (zeros.push bad)) == some "100000")
    "unwritableText: a list of 100,000"
  let key (n : Nat) : Decoded := s!"k{wide + n}"
  let keys (order : Nat → Nat) : Loose := .obj ((Array.range wide).map fun n => (key (order n), .null))
  let inOrder := jsonText (keys id)
  c := c.check (inOrder.length == 15 * wide + 1 && inOrder.startsWith "{\"k100000\":null,\"k100001\":null," &&
    jsonText (keys fun n => n * 7919 % wide) == inOrder) "jsonText: an object of 100,000, in any order"
  c := c.check (unwritableText (keys id) == none) "unwritableText: an object of 100,000"
  -- One key of a million characters: worked out once for the order, and not for each value under it.
  -- (Otherwise either would take half a minute or more.)
  let long : Decoded := many million "k"
  let pad (n : Nat) (first : String) : Array (Decoded × Loose) := (Array.range n).map fun k => (s!"{first}{million + k}", .null)
  let fields := pad 4095 "a" ++ #[(long, .null)] ++ pad 4096 "b"
  let sorted := pad 4095 "a" ++ pad 4096 "b" ++ #[(long, .null)]
  c := c.check (jsonText (.obj fields) == (Loose.obj sorted).pushJson "," ":" "") "jsonText: one long key among 8,191 short ones"
  let under (items : Array Loose) : Loose := .obj #[(long, .arr items)]
  let nulls := Array.replicate million Loose.null
  c := c.check (unwritableText (under nulls) == none &&
    unwritableText (under (nulls.push bad)) == some (many million "k" ++ "/1000000")) "unwritableText: a list of 1,000,000 under a long key"
  let deep (n : Nat) (core : Loose) : Loose := n.fold (init := core) fun _ _ v => .obj #[("a", .arr #[v])]
  let (left, right) := (many 500 "{\"a\":[", many 500 "]}")
  c := c.check (jsonText (deep 500 bad) == left ++ "\"\\ud800\"" ++ right) "jsonText: 1,000 deep"
  c := c.check (jsonText (deep 500 (.num "NaN")) == "?") "jsonText: NaN 1,000 deep"
  c := c.check (quotedValue (deep 500 (.num "NaN")) == many 500 "{\"a\": [" ++ "NaN" ++ right) "quotedValue: 1,000 deep"
  c := c.check (unwritableText (deep 500 bad) == some ((many 500 "/a/0").drop 1).toString) "unwritableText: 1,000 deep"
  return c

def reports (root : System.FilePath) : Reports := [
  do
    let (counts, checks) := golden (← readGolden root "quoting.txt")
    return (s!"quoting and fixed words (golden from Python: {counts})", checks),
  do return ("rows of quoting no golden may have", rowTests),
  do return ("quoting long texts, long lists and deep values", largeValues ()),
]

end NewsTest.Quoting

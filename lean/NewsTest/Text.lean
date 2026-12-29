/-
Unicode, SHA-1, titles and `truncate` (D60) against the goldens `lean/scripts/text_goldens.py` wrote
from Python 3.12: each lookup on every code point, `lower` around a capital sigma, SHA-1 at every
padding edge, and the title functions at each limit of their rules. A line or a word of a golden
that these tests cannot read fails them. Then FIPS 180's own examples, and texts of a million
characters.
-/
import News
import NewsTest.Util

namespace NewsTest.Text

open News News.Eval

/-- The lines of `file` as the parts between their tabs, and a check of each: it is UTF-8, its first
part is one of `names`, and it has `columns` parts, none of them empty. -/
def rowsOf (file : String) (golden : ByteArray) (names : List String) (columns : Nat) :
    Checks × Array (List String) := Id.run do
  let mut c : Checks := {}
  let mut rows := #[]
  let lines := splitLines golden
  for h : i in [0:lines.size] do
    let row := ((String.fromUTF8? lines[i]).getD "").splitOn "\t"
    let good := names.contains (row.headD "") && row.length == columns && row.all (!·.isEmpty)
    c := c.check good s!"{file} line {i + 1}: not one of {names} and {columns - 1} more parts ({display lines[i]})"
    if good then rows := rows.push row
  return (c, rows)

/-- A number in lower-case hex. -/
def hexNat? (s : String) : Option Nat :=
  if s.isEmpty then none else s.toList.foldlM (init := 0) fun n c =>
    if c.isDigit then some (16 * n + (c.toNat - 48))
    else if 'a' ≤ c && c ≤ 'f' then some (16 * n + (c.toNat - 87))
    else none

/-- A word of `unicode.txt`, `FIRST[-LAST][=NUMBER,...]`: its run of code points and its numbers. -/
def entry? (word : String) : Option (Nat × Nat × List Nat) := do
  let parts := word.splitOn "="
  let value ← match parts with
    | [_] => some []
    | [_, value] => (value.splitOn ",").mapM hexNat?
    | _ => none
  match ← ((parts.headD "").splitOn "-").mapM hexNat? with
  | [first] => return (first, first, value)
  | [first, last] => if first < last && last ≤ 0x10FFFF then return (first, last, value) else none
  | _ => none

/-- Python's answer for `name` on each code point, by number: `none` where it is the plain one. A
word that cannot be read fails a check. -/
def answersFor (rows : Array (List String)) (name : String) : Checks × Array (Option (List Nat)) := Id.run do
  let mut c : Checks := {}
  let mut out : Array (Option (List Nat)) := Array.replicate 0x110000 none
  for row in rows do
    if row.head? == some name then
      for word in ((row[1]?).getD "").splitOn " " do
        match entry? word with
        | none => c := c.check false s!"unicode.txt, {name}: `{word}` is no entry"
        | some (first, last, value) => for n in [first:last + 1] do out := out.set! n (some value)
  return (c, out)

/-- Lean's answers against the golden's for `name` on every code point, surrogates aside; `got`
writes Lean's as the golden does, `none` where it is the plain one. The message names the first code
points that differ. -/
def onEveryCodePoint (rows : Array (List String)) (name : String) (got : Char → Option (List Nat)) : Checks := Id.run do
  let (entries, answers) := answersFor rows name
  let mut seen := 0
  let mut wrong := 0
  let mut first : Array String := #[]
  for h : n in [0:answers.size] do
    if 0xD800 ≤ n && n ≤ 0xDFFF then continue
    seen := seen + 1
    let lean := got (Char.ofNat n)
    unless lean == answers[n] do
      wrong := wrong + 1
      if first.size < 5 then
        first := first.push s!"U+{String.ofList (Nat.toDigits 16 n)}: Lean {lean}, Python {answers[n]}"
  let mut c := entries
  c := c.check (seen == 0x110000 - 0x800) s!"{name}: {seen} code points tried"
  c := c.check (answers.any (·.isSome)) s!"{name}: unicode.txt has nothing for it"
  return c.check (wrong == 0) s!"{name}: {wrong} code points differ from Python, first {first}"

/-- The characters a lookup gave, as the golden writes them. -/
def told (plain got : List Char) : Option (List Nat) := if got == plain then none else some (got.map Char.toNat)

/-- The `finalSigma` bits of `c`: in which of `cΣ`, `acΣ`, `aΣc` and `aΣca` the sigma is final. -/
def sigmaBits (c : Char) : Nat :=
  let isFinal (text : List Char) (place : List Char → Option Char) : Bool :=
    place (Unicode.lower (String.ofList text)).toList == some 'ς'
  (if isFinal [c, 'Σ'] (·.getLast?) then 8 else 0) + (if isFinal ['a', c, 'Σ'] (·.getLast?) then 4 else 0) +
    (if isFinal ['a', 'Σ', c] (·[1]?) then 2 else 0) + (if isFinal ['a', 'Σ', c, 'a'] (·[1]?) then 1 else 0)

def lookups (golden : ByteArray) : Checks :=
  let member (f : Char → Bool) (c : Char) : Option (List Nat) := if f c then some [] else none
  let compared : List (String × (Char → Option (List Nat))) := [
    ("nfkdAscii", fun c => told (if c.toNat < 128 then [c] else []) (Unicode.nfkdAscii c)),
    ("nfkcHasDelimiter", member Unicode.nfkcHasDelimiter),
    ("isSpace", member Unicode.isSpace),
    ("isDecimal", member Unicode.isDecimal),
    ("lowerChar", fun c => told [c] (Unicode.lowerChar c)),
    ("finalSigma", fun c =>
      let bits := sigmaBits c
      if bits == 3 then none else some [bits])]
  let (lines, rows) := rowsOf "unicode.txt" golden (compared.map (·.1)) 2
  compared.foldl (fun c (name, got) => c.merge (onEveryCodePoint rows name got)) lines

/-- `text.txt`'s lines: bytes and their SHA-1, texts and their lower case, calls and their answers. -/
def texts (golden : ByteArray) : Checks := Id.run do
  let kinds := [("sha1", 30), ("lower", 100), ("call", 100)]
  let (lines, rows) := rowsOf "text.txt" golden (kinds.map (·.1)) 3
  let mut c := lines
  for (name, atLeast) in kinds do
    let rows := rows.filter (·.head? == some name)
    c := c.check (rows.size ≥ atLeast) s!"text.txt has {rows.size} lines for {name}"
    for row in rows do
      let given := (row[1]?).getD ""
      let want := (row[2]?).getD ""
      let got := match name with
        | "sha1" => (unhex given).map Sha1.hex
        | "lower" => ((unhex given).bind String.fromUTF8?).map Unicode.lower
        | _ => match answer given.toUTF8 with
          | .answer text => some text
          | .fault message => some s!"a fault: {message}"
      let want := if name == "lower" then (unhex want).bind String.fromUTF8? else some want
      c := c.check (want.isSome && got == want) s!"{name} {given}: Lean {got}, Python {want}"
  return c

/-- Lines and words no golden may have: each must fail a check, and a good one none. -/
def goldenTests : Checks := Id.run do
  let mut c : Checks := {}
  let failed (c : Checks) : Bool := !c.failures.isEmpty
  let lines (golden : ByteArray) : Checks := (rowsOf "a golden" golden ["isSpace", "isDecimal"] 2).1
  c := c.check (!failed (lines "isSpace\t20 85\nisDecimal\t30-39\n".toUTF8)) "goldens: good lines pass"
  for (name, golden) in [
      ("a name not known", "isSpace\t20\nisspace\t85\n".toUTF8),
      ("a line that is not UTF-8", "isSpace\t20\nisSpace\t".toUTF8 ++ ⟨#[0x38, 0xFF, 10]⟩),
      ("a line without a tab", "isSpace\n".toUTF8),
      ("a column too many", "isSpace\t20\t85\n".toUTF8),
      ("an empty part", "isSpace\t20\nisDecimal\t\n".toUTF8),
      ("an empty line", "isSpace\t20\n\nisDecimal\t30\n".toUTF8)] do
    c := c.check (failed (lines golden)) s!"goldens: {name} must fail"
  c := c.check (entry? "2000-200a" == some (0x2000, 0x200a, []) && entry? "130=69,307" == some (0x130, 0x130, [0x69, 0x307]))
    "goldens: good words are read"
  for word in ["", "20-", "20-1f", "20=", "20=1=2", "1-2-3", "2G", "2A", "110000-110001", "20=1,"] do
    c := c.check (failed (answersFor #[["isSpace", word]] "isSpace").1) s!"goldens: the word `{word}` must fail"
  return c

/-- The packed form of a table, an empty table included, which has no entry for U+0000. -/
def decoding : Checks := Id.run do
  let mut c : Checks := {}
  c := c.check (Unicode.toRuns "" == #[] && Unicode.toMap "" == #[]) "an empty table has no entry"
  c := c.check (Unicode.toRuns "85 2000-200a" == #[(0x85, 0x85), (0x2000, 0x200a)]) "runs of one and of more"
  c := c.check (Unicode.toMap "a0=20 130=69,307" == #[(0xa0, [' ']), (0x130, ['i', Char.ofNat 0x307])])
    "one character and two for a code point"
  c := c.check (Unicode.lower "" == "" && Unicode.strip [] == []) "the empty text"
  return c

/-- The examples of FIPS 180 (SHA-1 of one block, of two, and of a million times `a`), the empty
message, and the 896-bit message of the same collection. -/
def sha1Examples (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  for (name, message, want) in [
      ("the empty message", "", "da39a3ee5e6b4b0d3255bfef95601890afd80709"),
      ("abc", "abc", "a9993e364706816aba3e25717850c26c9cd0d89d"),
      ("448 bits", "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "84983e441c3bd26ebaae4aa1f95129e5e54670f1"),
      ("896 bits", "abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmn\
        hijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
        "a49b2446a02c645bf419f995b67091253a04a259"),
      ("a million a", String.ofList (List.replicate 1000000 'a'), "34aa973cd4c4daa4f61eeb2bdbad27316534016f")] do
    let got := Sha1.hex message.toUTF8
    c := c.check (got == want) s!"SHA-1 of {name}: {got}, not {want}"
  return c

/-- Texts of a million characters and more: every function goes through them without running out of
stack. -/
def longTexts (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let many (n : Nat) (s : String) : String := String.join (List.replicate n s)
  let title := many 250000 "É—ﬁ "
  c := c.check (News.Text.normalizeTitle title == (many 250000 "efi ").trimAsciiEnd.toString)
    "a title of 1,000,000 characters"
  c := c.check (News.Text.titleKey title).isSome "its key"
  let blanks := many 1000000 "\u3000"
  c := c.check (News.Text.truncate (blanks ++ many 1000000 "é" ++ blanks) 999999 == many 999998 "é" ++ "…")
    "a text of 1,000,000 characters between blanks, cut by two"
  c := c.check (News.Text.truncate ("é" ++ many 1000000 " " ++ "é") 1000001 == "é…") "1,000,000 spaces at the cut"
  c := c.check (Unicode.lower ("Α" ++ many 1000000 "\u0301" ++ "Σ" ++ many 1000000 "\u0301") ==
    "α" ++ many 1000000 "\u0301" ++ "ς" ++ many 1000000 "\u0301") "a sigma between 2,000,000 combining marks"
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("Unicode lookups on every code point (golden from Python)", lookups (← readGolden root "unicode.txt")),
  do return ("SHA-1, lower case, titles and truncate (golden from Python)", texts (← readGolden root "text.txt")),
  do return ("lines and words no golden may have", goldenTests),
  do return ("packed tables", decoding),
  do return ("SHA-1 examples", sha1Examples ()),
  do return ("texts of a million characters", longTexts ()),
]

end NewsTest.Text

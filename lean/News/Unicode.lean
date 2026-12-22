/-
Python's Unicode, as far as the pipeline uses it (D60): what NFKD leaves in ASCII, `str.lower`,
white space, decimal digits, and the characters `urlsplit` refuses in a host. Python 3.12's tables
(Unicode 15.0.0) are in `News/Unicode/`, one packed text for each, written by
`lean/scripts/gen_tables.py`; each is decoded once, when the program starts, into a sorted array.

Every lookup decides an ASCII character by a rule of its own and searches a table only for the
others, so what a function does to ASCII is a fact about its definition, not about a table.
-/
import News.Unicode.NfkdAscii
import News.Unicode.Lower
import News.Unicode.Cased
import News.Unicode.CaseIgnorable
import News.Unicode.Space
import News.Unicode.Decimal

namespace News.Unicode

/-! ### The tables, decoded -/

/-- The value of a lower-case hex digit. -/
def hexDigit (c : Char) : Nat := if c ≤ '9' then c.toNat - '0'.toNat else c.toNat - 'a'.toNat + 10

/-- The words of a packed table, each as the hex numbers it holds: a space ends a word; `=`, `,` and
`-` end a number inside one. An empty text has none. -/
def words (packed : String) : Array (List Nat) :=
  if packed.isEmpty then #[] else
  let (done, word, n) := packed.toList.foldl (init := ((#[], [], 0) : Array (List Nat) × List Nat × Nat))
    fun (done, word, n) c =>
      if c == ' ' then (done.push (word ++ [n]), [], 0)
      else if c == '=' || c == ',' || c == '-' then (done, word ++ [n], 0)
      else (done, word, 16 * n + hexDigit c)
  done.push (word ++ [n])

/-- A table from code points to characters (`KEY=VALUE,…`), sorted by code point. -/
def toMap (packed : String) : Array (Nat × List Char) :=
  (words packed).map fun w => (w.headD 0, w.tail.map Char.ofNat)

/-- A set of code points as runs (`FIRST-LAST`, or `FIRST` alone), sorted. -/
def toRuns (packed : String) : Array (Nat × Nat) :=
  (words packed).map fun w => (w.headD 0, w.getLastD 0)

def nfkdAsciiMap : Array (Nat × List Char) := toMap Packed.nfkdAscii
def lowerMap : Array (Nat × List Char) := toMap Packed.lower
def casedRuns : Array (Nat × Nat) := toRuns Packed.cased
def caseIgnorableRuns : Array (Nat × Nat) := toRuns Packed.caseIgnorable
def spaceRuns : Array (Nat × Nat) := toRuns Packed.space
def decimalRuns : Array (Nat × Nat) := toRuns Packed.decimal

/-- What a map gives for `c`, or `none`. -/
def valueIn (map : Array (Nat × List Char)) (c : Char) : Option (List Char) :=
  (map.binSearch (c.toNat, []) fun a b => a.1 < b.1).map (·.2)

/-- Whether `c` is in a run: one run is before another when it ends before the other starts, so a
search for `c` as a run of its own finds the run that holds it. -/
def inRuns (runs : Array (Nat × Nat)) (c : Char) : Bool :=
  runs.binSearchContains (c.toNat, c.toNat) fun a b => a.2 < b.1

/-- An ASCII character. -/
def isAscii (c : Char) : Bool := c.toNat < 128

/-! ### The lookups -/

/-- The ASCII characters in `c`'s NFKD form, in order. Those of a text's NFKD form are these, one
character after another: normalising a whole text only reorders combining marks, none of which is
ASCII. -/
def nfkdAscii (c : Char) : List Char :=
  if isAscii c then [c] else (valueIn nfkdAsciiMap c).getD []

/-- Whether `c`'s NFKC form holds one of `/ ? # @ :`, for which `urlsplit` refuses a host (it leaves
the host's own ASCII ones out first). NFKC has one of them exactly where NFKD has it
(`gen_tables.py` checks every code point), so this needs no table of its own. -/
def nfkcHasDelimiter (c : Char) : Bool :=
  (nfkdAscii c).any fun d => d == '/' || d == '?' || d == '#' || d == '@' || d == ':'

/-- White space, as `str.isspace`, `str.strip`, `str.split` and `\s` of `re` take it. -/
def isSpace (c : Char) : Bool :=
  if isAscii c then c == ' ' || ('\t' ≤ c && c ≤ '\r') || ('\x1c' ≤ c && c ≤ '\x1f') else inRuns spaceRuns c

/-- A decimal digit of any script, as `\d` of `re` takes it. -/
def isDecimal (c : Char) : Bool :=
  if isAscii c then c.isDigit else inRuns decimalRuns c

/-- `text.strip()`, on a text's characters. -/
def strip (text : List Char) : List Char :=
  ((text.dropWhile isSpace).reverse.dropWhile isSpace).reverse

/-! ### `str.lower` -/

/-- A cased character that is not case-ignorable. -/
def isCased (c : Char) : Bool := if isAscii c then c.isAlpha else inRuns casedRuns c

/-- A case-ignorable character, such as an apostrophe or a combining mark. -/
def isCaseIgnorable (c : Char) : Bool :=
  if isAscii c then c == '\'' || c == '.' || c == ':' || c == '^' || c == '`' else inRuns caseIgnorableRuns c

/-- `c.lower()` for a character alone: one character, or two for `İ`. -/
def lowerChar (c : Char) : List Char :=
  if isAscii c then [c.toLower] else (valueIn lowerMap c).getD [c]

/-- Whether the first character of `cs` that is not case-ignorable is cased. -/
def meetsCased : List Char → Bool
  | [] => false
  | c :: cs => if isCaseIgnorable c then meetsCased cs else isCased c

/-- `lower` on the rest of a text: `out` is what is written, `before` what is read, last first. -/
def lowerFrom (out : String) (before : List Char) : List Char → String
  | [] => out
  | c :: rest =>
    let low := if c == 'Σ' then [if meetsCased before && !meetsCased rest then 'ς' else 'σ'] else lowerChar c
    lowerFrom (low.foldl String.push out) (c :: before) rest

/-- `text.lower()`: each character by itself, except a capital sigma, which becomes a final sigma
(`ς`) where a cased character comes before it and none after it, case-ignorable characters passed
over on both sides: `ΑΣ` gives `ας` and `ΑΣΑ` gives `ασα`. -/
def lower (text : String) : String := lowerFrom "" [] text.toList

end News.Unicode

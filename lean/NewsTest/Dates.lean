/-
Dates (D67) against the golden `lean/scripts/date_goldens.py` wrote from Python 3.12: `parse_iso` on each
text in every form it can have, texts of a million characters among them, `iso`, and each operation on
moments and spans. Then what needs no Python: the calendar on every day there is, against `Std.Time` too;
texts written and read back; the two spans the hourly job compares with; and the lines of the hand-written
cases that the harness skips until R4 (#56) is in.
-/
import News
import NewsTest.Harness
import NewsTest.Quoting
import NewsTest.Text
import NewsTest.Util
import Std.Time

namespace NewsTest.Dates

open News.Json News.Dates News.Eval

/-! ### Python's answers -/

/-- The functions of the golden, as `FUNCTIONS` of the script has them. -/
def functions : List String := ["parse_iso", "parse_iso_run", "iso", "iso_day", "iso_micros", "fields", "iso_years",
  "span", "span_order", "abs", "add", "sub", "since", "order", "epoch_micros", "epoch_seconds", "of_epoch_micros", "of_epoch_seconds",
  "timegm"]

/-- A number, or null, as the golden writes it. -/
def orNull [ToString α] (x : Option α) : String := (x.map toString).getD "null"

/-- The count of a moment there may be. -/
def countOf (t : Option Instant) : String := orNull (t.map (·.micros))

/-- The word for an order, as a text of the golden. -/
def orderWord : Ordering → String
  | .lt => "\"lt\""
  | .eq => "\"eq\""
  | .gt => "\"gt\""

/-- For each year from `first` to `last` a digit: 3 and the days from 1 January to its first ISO week, and 8
more where it has a week 53; `none` where a year has no such day. -/
def isoYears (first last : Nat) : Option String := do
  let mut out := ""
  for year in [first:last + 1] do
    let monday ← weekDayNumber? year 1 1
    out := out.push (Nat.digitChar (3 + monday - (← dayNumber? year 1 1) + if (weekDayNumber? year 53 1).isSome then 8 else 0))
  return out

/-- An operation's answer on whole numbers, as the golden writes it, or `none` for a call that is none. A
moment is given by its count. -/
def operation? (name : String) (args : List Int) : Option String := do
  let at? := Instant.ofMicros?
  match name, args with
  | "iso", [t] => return s!"\"{iso (← at? t)}\""
  | "iso_day", [t] => return s!"\"{isoDay (← at? t)}\""
  | "iso_micros", [t] => return s!"\"{isoMicros (← at? t)}\""
  | "fields", [t] =>
    let t ← at? t
    let (year, month, day) := dateOf t.day
    return s!"[{t.day},{year},{month},{day},{weekday t.day},{t.secondOfDay},{t.micro}]"
  | "iso_years", [first, last] => (isoYears first.toNat last.toNat).map fun digits => s!"\"{digits}\""
  | "span_order", [a, b] =>
    let (a, b) : Span × Span := (⟨a⟩, ⟨b⟩)
    return s!"[{decide (a < b)},{decide (a ≤ b)},{a == b},{orderWord (compare a b)}]"
  | "abs", [d] => return toString (Span.abs ⟨d⟩).micros
  | "add", [t, d] => return countOf ((← at? t).add? ⟨d⟩)
  | "sub", [t, d] => return countOf ((← at? t).sub? ⟨d⟩)
  | "since", [t, earlier] => return toString ((← at? t).since (← at? earlier)).micros
  | "order", [a, b] =>
    let (a, b) := (← at? a, ← at? b)
    return s!"[{decide (a < b)},{decide (a ≤ b)},{a == b},{(min a b).micros},{(max a b).micros},{orderWord (compare a b)}]"
  | "epoch_micros", [t] => return toString (← at? t).epochMicros
  | "epoch_seconds", [t] => return toString (← at? t).epochSeconds
  | "of_epoch_micros", [n] => return countOf (Instant.ofEpochMicros? n)
  | "of_epoch_seconds", [n] => return countOf (Instant.ofEpochSeconds? n)
  | "timegm", [year, month, day, hour, minute, second] => return orNull (timegm year month day hour minute second)
  | _, _ => none

/-- Lean's answers to one call, one for each way to make it, or `none` for a call no function takes. -/
def answers? (name : String) (args : List Loose) : Option (List String) :=
  let parsed (text : Decoded) : List String := (Quoting.forms text).map (countOf <| parseIso ·)
  match name, args with
  | "parse_iso", [.str text] => some (parsed text)
  | "parse_iso_run", [.str before, .str character, .num size, .str after] => size.toNat?.map fun size =>
    parsed (.ofUnits (before.points ++ (List.replicate size character.points).flatten ++ after.points).toArray)
  | "span", [.str (.text unit), .num n] => do
    let make ← [("seconds", Span.seconds), ("minutes", Span.minutes), ("hours", Span.hours), ("days", Span.days)].lookup unit
    return [toString (make (← n.toInt?)).micros]
  | _, _ => do
    let numbers ← args.mapM fun
      | .num n => n.toInt?
      | _ => none
    return [← operation? name numbers]

/-- The rows of a golden: how many each function has, and the checks. A function without one fails. -/
def golden (file : ByteArray) : String × Checks := Id.run do
  let (lines, rows) := Text.rowsOf "dates.txt" file functions 3
  let mut c := lines
  let mut counts : List String := []
  for name in functions do
    let size := (rows.filter (·.head? == some name)).size
    counts := counts ++ [s!"{name} {size}"]
    c := c.check (size > 0) s!"dates.txt has no line for {name}"
  for row in rows do
    let (name, given, want) := (row.headD "", (row[1]?).getD "", (row[2]?).getD "")
    match (Quoting.values? given).bind (answers? name) with
    | none => c := c.check false s!"{name} {given}: no call of the function"
    | some lean => c := c.check (lean.all (· == want)) s!"{name} {given}: Lean {lean}, Python {want}"
  return (", ".intercalate counts, c)

/-- Rows no golden may have, each of which must fail a check, beside one of each function that is good. -/
def rowTests : Checks := Id.run do
  let good := ["parse_iso\t\"2026-11-23\"\t63930988800000000", "parse_iso_run\t\"2026-11\" \"-\" 1 \"23\"\t63930988800000000",
    "iso\t0\t\"0001-01-01T00:00:00Z\"", "iso_day\t0\t\"0001-01-01\"", "iso_micros\t1\t\"0001-01-01T00:00:00.000001Z\"",
    "fields\t86400000000\t[1,1,1,2,1,0,0]", "iso_years\t1 2\t\"32\"", "span\t\"days\" -1\t-86400000000",
    "span_order\t-1 1\t[true,true,false,\"lt\"]", "abs\t-1\t1", "add\t1 1\t2", "sub\t1 2\tnull", "since\t0 1\t-1",
    "order\t1 0\t[false,false,false,0,1,\"gt\"]", "epoch_micros\t0\t-62135596800000000", "epoch_seconds\t0\t-62135596800",
    "of_epoch_micros\t0\t62135596800000000", "of_epoch_seconds\t0\t62135596800000000", "timegm\t1970 1 1 0 0 1\t1"]
  let failures (lines : List String) : Nat := (golden (String.join (lines.map (· ++ "\n"))).toUTF8).2.failures.size
  let mut c : Checks := {}
  c := c.check (failures good == 0) "dates.txt: good rows pass"
  for h : n in [0:good.length] do
    c := c.check (failures (good.eraseIdx n) > 0) s!"dates.txt without `{good[n]}` must fail"
  for bad in ["parse_iso\t\"2026-11-23\"\tnull", "parse_iso\tnull\tnull", "parse_iso\t20261123\tnull", "parse_iso\t\"2026-11-23\t0",
      "span\t\"weeks\" 1\t604800000000", "abs\t\"1\"\t1", "abs\t1 1\t1", "iso\t-1\tnull", "add\t1.0 1\t2", "adds\t1 1\t2",
      "iso_years\t0 1\t\"33\"", "timegm\t1970 1 1 0 0\t0"] do
    c := c.check (failures (good ++ [bad]) > 0) s!"dates.txt: the row `{bad}` must fail"
  return c

/-! ### The calendar on every day -/

/-- On each day there is: its date comes after the one before, has the day's number, and is the date that
`Std.Time` gives, with its weekday. The first day that is wrong ends it. (These checks are functions, so
that the test program does not work them out when it starts.) -/
def everyDay (_ : Unit) : Checks := Id.run do
  let mut last := (0, 0, 0)
  for n in [0:dayCount] do
    let date := dateOf n
    let (year, month, day) := date
    let std := Std.Time.PlainDate.ofEpochDay (.ofInt ((n : Int) - epochDay))
    let right := before last date && dayNumber? year month day == some n && std.year.toInt == year &&
      std.month.toInt == month && std.day.toInt == day && std.weekday.toOrdinal.val == weekday n + 1
    unless right do return Checks.check { ran := n } false s!"day {n}: {date}, after {last}"
    last := date
  return Checks.check { ran := dayCount } (last == (9999, 12, 31)) s!"the last day is {last}"
where
  before (a b : Nat × Nat × Nat) : Bool :=
    a.1 < b.1 || (a.1 == b.1 && (a.2.1 < b.2.1 || (a.2.1 == b.2.1 && a.2.2 < b.2.2)))

/-- Every ISO year, week and weekday in order, with those past each limit: the ones there are have the
numbers 0, 1, 2 and so on, to the last day. The first that is wrong ends it. -/
def everyWeek (_ : Unit) : Checks := Id.run do
  let mut next := 0
  for year in [0:10001] do
    for week in [0:55] do
      for day in [0:9] do
        if let some n := weekDayNumber? year week day then
          unless n == next && weekday n + 1 == day do
            return Checks.check { ran := next } false s!"day {day} of week {week} of {year}: {n}, not {next}"
          next := next + 1
  return Checks.check { ran := next } (next == dayCount) s!"ISO weeks have {next} days"

/-! ### Texts written and read back -/

/-- `size` moments, one each `step` microseconds from `first` on: `parseIso` reads `isoMicros` back, and `iso`
without the fraction; and the texts of `iso`, compared as texts, never go down (P3.4 of
docs/LEAN_BACKEND.md). The first that is wrong ends it. -/
def readBack (first step size : Nat) : Checks := Id.run do
  let mut last := ""
  for k in [0:size] do
    let some t := Instant.ofMicros? (first + k * step) | return Checks.check { ran := k } false s!"no moment {first + k * step}"
    let text := iso t
    unless parseIso (isoMicros t) == some t && (parseIso text).map (·.micros) == some (t.micros - t.micro) && last ≤ text do
      return Checks.check { ran := k } false s!"{isoMicros t}, {text} after {last}"
    last := text
  return { ran := size }

/-- 200,000 moments from the first day to the last, 20,000 a third of a second apart around 1970, and the last
moment there is. -/
def writtenAndRead (_ : Unit) : Checks :=
  let last := endMicros - 1
  (readBack 0 (last / 199999) 200000).merge
    ((readBack (Instant.epoch - 10000 * 333331) 333331 20000).merge (readBack last 1 1))

/-! ### What the hourly job asks -/

/-- Exactly 50 minutes (`is_due`) and 7 days (`group_ids`), and a microsecond to each side; `since` and `sub?`
say the same of a window's edge, where the edge is a moment. Where it is not, only `since` has an answer:
Python, which works out the edge, raises `OverflowError`. -/
def windows : Checks := Id.run do
  let mut c : Checks := {}
  let some now := parseIso "2026-12-29T09:00:00Z" | return c.check false "no moment to begin with"
  for (name, window, micros) in [("50 minutes", Span.minutes 50, 3000000000), ("7 days", Span.days 7, 604800000000)] do
    for (more, young, old) in [(-1, true, false), (0, true, true), (1, false, true)] do
      match now.sub? ⟨micros + more⟩, now.sub? window with
      | some last, some cut =>
        let asked := [decide (now.since last ≤ window), decide (cut ≤ last), decide (now.since last ≥ window)]
        c := c.check (asked == [young, young, old]) s!"{name} and {more} microseconds: {asked}"
      | _, _ => c := c.check false s!"{name} before {iso now}: none"
  let some first := Instant.ofMicros? 0 | return c.check false "no first moment"
  return c.check (first.since first ≤ .days 1 && first.sub? (.days 1) == none) "a day before the first moment"

/-- `fraction?` by itself, since a proof may use it where `clock?` does not: what it takes, and whether
something was passed over. -/
def fractions : Checks := Id.run do
  let mut c : Checks := {}
  for (text, want) in [("", none), ("x", none), ("1", some (100000, false)), ("12345", some (123450, false)), ("12345x", none),
      ("123456", some (123456, false)), ("1234569", some (123456, false)), ("123456x", some (123456, true)),
      ("123456\x00x", some (123456, false))] do
    c := c.check (fraction? text.toList == want) s!"the fraction {display text.toUTF8}: {fraction? text.toList}, not {want}"
  return c

/-! ### What the harness skips -/

/-- The two dates of the hand-written cases that Python refuses until R4 (#56) is in. Lean gives null for them,
as Python then will. They go with the skip. -/
def untilR4Texts : List String := ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"]

/-- The one argument of a call, if it has one and that is a text. -/
def onlyText? (line : ByteArray) : Option String := do
  let .obj fields ← (read line maxDepth).toOption | none
  let some (.arr #[.str text]) := field? fields "args" | none
  decodeText? text

/-- Each line of `parse_iso` that Python answered `bad_arguments`. The harness skips them all, since a skip
sees Python's answer alone (`untilR4`), so they are compared here: the driver gives Python's answer, but null
for the two texts above. None at all is a mistake: a number as the argument stays one of them. -/
def skippedLines (pairs : Array Harness.Pair) : Checks := Id.run do
  let mut c : Checks := {}
  let bad := errorLine .badArguments
  for p in pairs do
    if p.expected == bad.toUTF8 && ((read p.case maxDepth).toOption.bind callName?) == some "parse_iso" then
      let want := if (onlyText? p.case).any untilR4Texts.contains then "{\"ok\": null}" else bad
      let got := News.Eval.answer p.case
      c := c.check (got == .answer want) s!"{p.file} line {p.number} ({display p.case}): {repr got}, not {want}"
  return c.check (c.ran > 0) "no line of parse_iso that Python answered bad_arguments"

/-- `skippedLines` on made-up lines: a new one with an argument of another kind is compared, and only the two
exact texts may be answered null. -/
def skippedLinesTests : Checks := Id.run do
  let mut c : Checks := {}
  let failures (lines : List (String × String)) : Nat :=
    (skippedLines (lines.toArray.map fun (args, expected) =>
      { file := "t", number := 1, case := s!"\{\"fn\": \"parse_iso\", \"args\": {args}}".toUTF8, expected := expected.toUTF8 })).failures.size
  let bad := errorLine .badArguments
  let good := [("[1]", bad), ("[true]", bad)] ++ untilR4Texts.map fun text => (s!"[\"{text}\"]", bad)
  c := c.check (failures good == 0) "skipped lines: arguments of a wrong kind, and the two texts"
  for args in ["[null]", "[\"2026-11-23\"]", "[\"garbage\"]", "[\"0001-01-01T00:00:00+00:01\"]"] do
    c := c.check (failures (good ++ [(args, bad)]) == 1) s!"skipped lines: {args} is answered otherwise, and must fail"
  c := c.check (failures [("[1]", "{\"ok\": null}")] == 1) "skipped lines: none at all must fail"
  return c

/-- The driver's `parse_iso` on arguments of every kind, few of which the hand-written cases have. -/
def driver : Checks := Id.run do
  let mut c : Checks := {}
  let bad := errorLine .badArguments
  let null := "{\"ok\": null}"
  for (args, want) in [("null", null), ("\"\"", null), ("\"2026-11-23\"", "{\"ok\": \"2026-11-23T00:00:00.000000Z\"}"),
      ("\"0001-01-01T00:00:00+01:00\"", null), ("\"9999-12-31T23:59:59-01:00\"", null), ("20261123", bad), ("true", bad), ("0", bad), ("false", bad),
      ("[\"2026-11-23\"]", bad), ("{}", bad), ("\"2026-11-23\", null", bad), ("null, null", bad), ("", bad)] do
    let got := News.Eval.answer s!"\{\"fn\": \"parse_iso\", \"args\": [{args}]}".toUTF8
    c := c.check (got == .answer want) s!"parse_iso [{args}]: {repr got}, not {want}"
  return c

def reports (root : System.FilePath) : Reports := [
  do
    let (counts, checks) := golden (← readGolden root "dates.txt")
    return (s!"dates (golden from Python: {counts})", checks),
  do return ("rows of dates no golden may have", rowTests),
  do return ("every day of the calendar", everyDay ()),
  do return ("every ISO week", everyWeek ()),
  do return ("moments written and read back", writtenAndRead ()),
  do return ("the hourly job's windows, and fractions", windows.merge fractions),
  do return ("the driver's parse_iso", driver.merge skippedLinesTests),
  do
    let mut c : Checks := {}
    let mut pairs : Array Harness.Pair := #[]
    for (cases, answers) in [("cases.jsonl", "expected.jsonl"), ("cases-3.12.jsonl", "expected-3.12.jsonl")] do
      let file (name : String) := readRepo root s!"tests/fixtures/eval/{name}"
      match Harness.pairsOf cases (← file cases) (← file answers) with
      | .ok ps => pairs := pairs ++ ps
      | .error e => c := c.check false e
    return ("lines of parse_iso the harness skips", c.merge (skippedLines pairs)),
]

end NewsTest.Dates

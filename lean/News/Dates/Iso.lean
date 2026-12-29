/-
Dates as texts (D67): `iso` and `parse_iso` of `news/util.py`.

`parse_iso` reads what `datetime.fromisoformat` of CPython 3.12.16 reads, whose rules are in C
(`Modules/_datetimemodule.c`) and take more than ISO 8601 has. `_pydatetime.py`, which says the same in
Python, reads some texts differently and is not what runs. D67 has the rules in short. Some look like slips;
they are copied, so that both backends give an item the same date.
-/
import News.Dates.Instant
import News.Json.Decoded

namespace News.Dates

open News.Json

/-! ### Writing -/

/-- A number with zeros in front, to at least `width` digits. -/
def padded (width n : Nat) : String :=
  let digits := toString n
  "".pushn '0' (width - digits.length) ++ digits

/-- The day of a moment, `YYYY-MM-DD`. -/
def isoDay (t : Instant) : String :=
  let (year, month, day) := dateOf t.day
  s!"{padded 4 year}-{padded 2 month}-{padded 2 day}"

/-- The time of day of a moment, `HH:MM:SS`. -/
def timeText (t : Instant) : String :=
  let s := t.secondOfDay
  s!"{padded 2 (s / 3600)}:{padded 2 (s / 60 % 60)}:{padded 2 (s % 60)}"

/-- `iso`: `YYYY-MM-DDTHH:MM:SSZ`, without the fraction of the second. -/
def iso (t : Instant) : String := s!"{isoDay t}T{timeText t}Z"

/-- What the driver answers for `parse_iso`: as `iso`, with the second's fraction in six digits. -/
def isoMicros (t : Instant) : String := s!"{isoDay t}T{timeText t}.{padded 6 t.micro}Z"

/-! ### Reading a day -/

/-- The number that `width` ASCII digits at the beginning of a text spell, and what follows them. -/
def digits? (width : Nat) (text : List Char) : Option (Nat × List Char) :=
  go width 0 text
where
  go : Nat → Nat → List Char → Option (Nat × List Char)
    | 0, n, rest => some (n, rest)
    | left + 1, n, c :: rest => if c.isDigit then go left (10 * n + (c.toNat - 48)) rest else none
    | _ + 1, _, [] => none

/-- The weekday after an ISO week, and what follows it; Monday where the text gives none. After `YYYY-Www`
(`dash`), a hyphen and a digit are the weekday unless one more digit follows: then the hyphen separates the
day from the time. After `YYYYWww`, the first of the digits that follow is the weekday if there is one or
an even number of them. -/
def weekdayAfter? (dash : Bool) (text : List Char) : Option (Nat × List Char) :=
  if dash then
    match text with
    | '-' :: rest => do
      let (day, after) ← digits? 1 rest
      if after.head?.any Char.isDigit then some (1, text) else some (day, after)
    | _ => some (1, text)
  else
    let run := text.findIdx (!·.isDigit)
    if run == 1 || (run > 0 && run % 2 == 0) then digits? 1 text else some (1, text)

/-- The day at the beginning of a text, as its number, and what follows it. It is written `YYYY-MM-DD`,
`YYYYMMDD`, `YYYY-Www`, `YYYY-Www-D`, `YYYYWww` or `YYYYWwwD`. -/
def date? (text : List Char) : Option (Nat × List Char) := do
  let (year, rest) ← digits? 4 text
  let (dash, rest) := match rest with
    | '-' :: rest => (true, rest)
    | _ => (false, rest)
  match rest with
  | 'W' :: rest =>
    let (week, rest) ← digits? 2 rest
    let (day, rest) ← weekdayAfter? dash rest
    return (← weekDayNumber? year week day, rest)
  | _ =>
    let (month, rest) ← digits? 2 rest
    let rest ← match dash, rest with
      | true, '-' :: rest => some rest
      | true, _ => none
      | false, _ => some rest
    let (day, rest) ← digits? 2 rest
    return (← dayNumber? year month day, rest)

/-! ### Reading a time or an offset -/

/-- A time of day or an offset as it is written, its numbers in no range yet. -/
structure Clock where
  /-- Its pairs of digits: the hour, then the minute and the second where the text has them. -/
  pairs : List Nat
  micro : Nat := 0
  /-- Whether characters at its end were passed over, which only a time before an offset may have. -/
  extra : Bool := false
  deriving Repr

/-- Its whole seconds. -/
def Clock.seconds (c : Clock) : Nat := (c.pairs.zip [3600, 60, 1]).foldl (fun sum (n, unit) => sum + n * unit) 0

/-- Whether it is a time of day: an hour up to 23, a minute and a second up to 59. -/
def Clock.isTime (c : Clock) : Bool := (c.pairs.zip [23, 59, 59]).all fun (n, most) => n ≤ most

/-- A fraction of a second: one to five digits and the end of the text, or six and any more, and then
whatever follows. It is cut to microseconds and not rounded. With it comes whether something was passed
over after the digits: U+0000 there, and all that follows it, does not count. Digits past the sixth are
only stepped over, so a long fraction costs no large number. -/
def fraction? : List Char → Option (Nat × Bool)
  | [] => none
  | text => go 6 0 text
where
  go : Nat → Nat → List Char → Option (Nat × Bool)
    | 0, n, rest => some (n, (rest.dropWhile Char.isDigit).head?.any (· != '\x00'))
    | left + 1, n, [] => some (n * 10 ^ (left + 1), false)
    | left + 1, n, c :: rest => if c.isDigit then go left (10 * n + (c.toNat - 48)) rest else none

/-- A whole text as a time of day or an offset: one to three pairs of digits, with a colon after each or
after none, and a fraction of a second, which may follow any of the pairs. -/
def clock? (text : List Char) : Option Clock := do
  let (hour, rest) ← digits? 2 text
  go 2 (rest.head? == some ':') [hour] rest
where
  /-- What follows a pair, where at most `left` pairs may still come. One character alone is passed over if
  it is ASCII, whatever it is; U+0000 is the text's end to the C code, and does not count. -/
  go (left : Nat) (colon : Bool) (pairs : List Nat) : List Char → Option Clock
    | [] => some { pairs }
    | [c] => if c.toNat < 128 then some { pairs, extra := c != '\x00' } else none
    | c :: rest => do
      let withFraction (text : List Char) : Option Clock :=
        (fraction? text).map fun (micro, extra) => { pairs, micro, extra }
      if c == '.' || c == ',' then withFraction rest
      else if colon && c != ':' then none
      else
        let rest := if colon then rest else c :: rest
        match left with
        | 0 => withFraction rest
        | left + 1 =>
          let (pair, rest) ← digits? 2 rest
          go left colon (pairs ++ [pair]) rest

/-! ### Reading a moment -/

/-- A moment from its characters, in which no `Z` is left: a day, then nothing, or any one character and a
time, and from the first `+` or `-` on an offset. Without an offset it is in UTC. A moment that its offset
takes outside the years 1 to 9999 is `none` (R4, #56). -/
def read? (text : List Char) : Option Instant := do
  let (day, rest) ← date? text
  let start := day * 86400
  match rest with
  | [] => Instant.ofMicros? (start * 1000000)
  | _ :: rest =>
    let (time, offset) := rest.span fun c => c != '+' && c != '-'
    let time ← clock? time
    if !time.isTime then none
    let here : Int := (start + time.seconds) * 1000000 + time.micro
    match offset with
    | [] => if time.extra then none else Instant.ofMicros? here
    | sign :: offset =>
      let offset ← clock? offset
      if offset.extra || offset.seconds ≥ 86400 then none
      -- Python takes an offset without a whole second for UTC, whatever its fraction.
      let micros : Int := if offset.seconds == 0 then 0 else offset.seconds * 1000000 + offset.micro
      Instant.ofMicros? (if sign == '-' then here + micros else here - micros)

/-- `text.replace("Z", "+00:00")`, on code points. -/
def zuluReplaced (points : List UInt32) : List UInt32 :=
  points.flatMap fun p => if p == 'Z'.val then "+00:00".points else [p]

/-- The first half of a surrogate pair among characters 7, 8 and 10 as a `T`: Python lets one separate the
day from the time, and looks for it at the three places where a day can end. -/
def separatorMended (points : List UInt32) : List UInt32 :=
  match [7, 8, 10].find? fun k => (points[k]?).any isSurrogate with
  | some k => points.set k 'T'.val
  | none => points

/-- Whether a text begins with four ASCII digits, as every date does. This looks at four characters only. -/
def beginsWithYear (text : Decoded) : Bool :=
  let start := match text with
    | .text s => (s.take 4).toString.points
    | .units u => (u.extract 0 4).toList
  start.length == 4 && start.all fun p => (charOf p).isDigit

/-- `parse_iso` of a text (what a null means is the caller's): the moment, or `none` for a text that is no
date. A text that does not begin with a year is refused before anything is copied. -/
def parseIso (text : Decoded) : Option Instant :=
  if !beginsWithYear text then none else
  let points := separatorMended (zuluReplaced text.points)
  if points.any isSurrogate then none else read? (points.map charOf)

end News.Dates

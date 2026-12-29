/-
The calendar (D67): which days there are in the years 1 to 9999, their numbers and weekdays, by the date
and by the ISO week, and `calendar.timegm`. It is Python's (`datetime`): today's rules for leap years, in
every year.

A day's number is how many days it comes after 1 January of year 1, which is a Monday.
-/
namespace News.Dates

/-- A year with 29 February. -/
def isLeap (year : Nat) : Bool := year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)

/-- The days of a month, 0 for a month that is none. -/
def daysInMonth (year month : Nat) : Nat :=
  match month with
  | 1 | 3 | 5 | 7 | 8 | 10 | 12 => 31
  | 4 | 6 | 9 | 11 => 30
  | 2 => if isLeap year then 29 else 28
  | _ => 0

/-- The days before a year, from year 1 on. -/
def daysBeforeYear (year : Nat) : Nat :=
  let y := year - 1
  365 * y + y / 4 - y / 100 + y / 400

/-- The days of a year before a month. -/
def daysBeforeMonth (year : Nat) : Nat → Nat
  | 0 | 1 => 0
  | month + 1 => daysBeforeMonth year month + daysInMonth year month

/-- How many days there are: the last, 9999-12-31, has the number before this one. -/
def dayCount : Nat := 3652059

/-- The number of a day, or `none` where there is no such day in the years 1 to 9999. -/
def dayNumber? (year month day : Nat) : Option Nat :=
  if 1 ≤ year ∧ year ≤ 9999 ∧ 1 ≤ day ∧ day ≤ daysInMonth year month then
    some (daysBeforeYear year + daysBeforeMonth year month + (day - 1))
  else none

/-- The weekday of a day's number: 0 for Monday to 6 for Sunday. -/
def weekday (number : Nat) : Nat := number % 7

/-- The Monday that begins a year's first ISO week, the one with its first Thursday. Year 1 begins with
such a Monday, so nothing here goes below 0. -/
def firstMonday (year : Nat) : Nat :=
  let first := daysBeforeYear year
  if weekday first ≤ 3 then first - weekday first else first + (7 - weekday first)

/-- The ISO weeks of a year: 53 where it begins on a Thursday, or on a Wednesday and has 29 February. -/
def weeksInYear (year : Nat) : Nat :=
  let first := weekday (daysBeforeYear year)
  if first == 3 || (first == 2 && isLeap year) then 53 else 52

/-- The number of a day by its ISO year, week and weekday (1 for Monday), or `none` where there is no such
day in the years 1 to 9999. The last of them, 9999-12-31, is a Friday, so the week that holds it ends there. -/
def weekDayNumber? (year week day : Nat) : Option Nat :=
  let number := firstMonday year + 7 * (week - 1) + (day - 1)
  if 1 ≤ year ∧ 1 ≤ week ∧ week ≤ weeksInYear year ∧ 1 ≤ day ∧ day ≤ 7 ∧ number < dayCount then some number
  else none

/-- The month and the day in it, from how many days of the year come before that day. -/
def monthAndDay (year : Nat) (days : Nat) : Nat × Nat :=
  go 11 1 days
where
  go : Nat → Nat → Nat → Nat × Nat
    | 0, month, days => (month, days + 1)
    | left + 1, month, days =>
      let length := daysInMonth year month
      if days < length then (month, days + 1) else go left (month + 1) (days - length)

/-- The year, the month and the day of a day's number. -/
def dateOf (number : Nat) : Nat × Nat × Nat :=
  let (n400, rest) := (number / 146097, number % 146097)
  let n100 := min (rest / 36524) 3  -- the last day of 400 years would begin a fifth century
  let rest := rest - 36524 * n100
  let (n4, rest) := (rest / 1461, rest % 1461)
  let n1 := min (rest / 365) 3  -- and the last of four years a fifth year
  let year := 400 * n400 + 100 * n100 + 4 * n4 + n1 + 1
  (year, monthAndDay year (rest - 365 * n1))

/-- The number of 1 January 1970. -/
def epochDay : Nat := 719162

/-- Python's `calendar.timegm`: the seconds from 1970 to a time given in UTC, or `none` where there is no
such year (1 to 9999) or month. The rest are numbers added up, whatever they are: 30 February is 2 March,
day 0 the last of the month before, and the result may lie outside the years 1 to 9999. -/
def timegm (year month day hour minute second : Int) : Option Int := do
  let first ← dayNumber? year.toNat month.toNat 1  -- a number below 0 becomes 0, which is none either
  return (((first + day - 1 - epochDay) * 24 + hour) * 60 + minute) * 60 + second

end News.Dates

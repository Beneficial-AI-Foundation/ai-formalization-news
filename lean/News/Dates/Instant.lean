/-
A moment in UTC and the span between two (D67): Python's `datetime`, as this project uses it, and
`timedelta`. Python compares both to the microsecond, and so do these.
-/
import News.Dates.Calendar

namespace News.Dates

/-! ### Spans -/

/-- A length of time, forwards or backwards: Python's `timedelta`, but without its limit. Python raises
`OverflowError` for a span of more than 999,999,999 days, which here is a span like any other. It is a type
of its own, so that seconds cannot be taken for microseconds. -/
@[ext] structure Span where
  micros : Int
  deriving DecidableEq, Repr

namespace Span

def seconds (n : Int) : Span := ⟨n * 1000000⟩
def minutes (n : Int) : Span := seconds (n * 60)
def hours (n : Int) : Span := seconds (n * 3600)
def days (n : Int) : Span := seconds (n * 86400)

/-- The same length, forwards. -/
def abs (s : Span) : Span := ⟨s.micros.natAbs⟩

instance : LE Span := ⟨fun a b => a.micros ≤ b.micros⟩
instance : LT Span := ⟨fun a b => a.micros < b.micros⟩
instance : DecidableLE Span := fun a b => inferInstanceAs (Decidable (a.micros ≤ b.micros))
instance : DecidableLT Span := fun a b => inferInstanceAs (Decidable (a.micros < b.micros))
instance : Ord Span := ⟨compareOn (·.micros)⟩

theorem le_iff {a b : Span} : a ≤ b ↔ a.micros ≤ b.micros := Iff.rfl
theorem lt_iff {a b : Span} : a < b ↔ a.micros < b.micros := Iff.rfl

end Span

/-! ### Moments -/

/-- The microseconds from 0001-01-01T00:00:00Z to the end of the year 9999. -/
def endMicros : Nat := dayCount * 86400000000

/-- A moment in UTC, to the microsecond, in the years 1 to 9999: exactly what a `datetime` in UTC can hold.
It is one count, so order and differences are those of numbers. -/
@[ext] structure Instant where
  /-- The microseconds since 0001-01-01T00:00:00Z. -/
  micros : Nat
  inRange : micros < endMicros
  deriving DecidableEq, Repr

namespace Instant

instance : LE Instant := ⟨fun a b => a.micros ≤ b.micros⟩
instance : LT Instant := ⟨fun a b => a.micros < b.micros⟩
instance : DecidableLE Instant := fun a b => inferInstanceAs (Decidable (a.micros ≤ b.micros))
instance : DecidableLT Instant := fun a b => inferInstanceAs (Decidable (a.micros < b.micros))
instance : Ord Instant := ⟨compareOn (·.micros)⟩
instance : Min Instant := minOfLe
instance : Max Instant := maxOfLe

theorem le_iff {a b : Instant} : a ≤ b ↔ a.micros ≤ b.micros := Iff.rfl
theorem lt_iff {a b : Instant} : a < b ↔ a.micros < b.micros := Iff.rfl

/-- The order is a linear one, so core's lemmas on `min` and `max` hold for it. -/
instance : Std.IsLinearOrder Instant where
  le_refl _ := Nat.le_refl _
  le_trans _ _ _ := Nat.le_trans
  le_antisymm _ _ h h' := Instant.ext (Nat.le_antisymm h h')
  le_total _ _ := Nat.le_total _ _

instance : Std.LawfulOrderLT Instant where
  lt_iff a b := by simp only [le_iff, lt_iff]; omega

/-- `t - earlier`: how long after `earlier` it is, less than nothing where it comes before. This is a name
and not `-`, since Lean would take the right side of `now - last ≥ .minutes 50` for a moment. -/
def since (t earlier : Instant) : Span := ⟨(t.micros : Int) - earlier.micros⟩

/-- The moment so many microseconds after the beginning of year 1, or `none` outside the years 1 to 9999.
Every other way to make a moment from a number goes through this one. -/
def ofMicros? (micros : Int) : Option Instant :=
  if h : 0 ≤ micros ∧ micros.toNat < endMicros then some ⟨micros.toNat, h.2⟩ else none

/-- `t + d`, or `none` where Python raises `OverflowError`. -/
def add? (t : Instant) (d : Span) : Option Instant := ofMicros? (t.micros + d.micros)

/-- `t - d`, or `none` where Python raises `OverflowError`. To ask whether `t` is at most `d` old,
`now.since t ≤ d` needs no moment and cannot fail. It says what Python's `now - d <= t` says wherever
`now - d` is a moment; a caller that must fail where Python does asks `now.sub? d` first. -/
def sub? (t : Instant) (d : Span) : Option Instant := ofMicros? (t.micros - d.micros)

/-- 1970-01-01T00:00:00Z, in microseconds since the beginning of year 1. -/
def epoch : Nat := epochDay * 86400000000

/-- The microseconds since 1970, below 0 before it. -/
def epochMicros (t : Instant) : Int := (t.micros : Int) - epoch

/-- The whole seconds since 1970, rounded down. This is exact. Python's `int(t.timestamp())` goes through a
double and cuts that towards 0. It gives the same for every whole second, but can be one more for a
fraction: half a second before 1970 is -1 here and 0 there, and 3000-01-01T00:00:00.999999Z is 32503680000
here and 32503680001 there, as a double that large rounds it up to the next second. -/
def epochSeconds (t : Instant) : Int := t.epochMicros / 1000000

/-- The moment so many microseconds after 1970, or `none` outside the years 1 to 9999. -/
def ofEpochMicros? (micros : Int) : Option Instant := ofMicros? (epoch + micros)

/-- `datetime.fromtimestamp(n, utc)` of a whole number, or `none` where Python raises one of its three
errors: outside the years 1 to 9999. -/
def ofEpochSeconds? (seconds : Int) : Option Instant := ofEpochMicros? (seconds * 1000000)

/-- The number of its day, for `dateOf` and `weekday`. -/
def day (t : Instant) : Nat := t.micros / 86400000000

/-- The seconds since its day began. -/
def secondOfDay (t : Instant) : Nat := t.micros / 1000000 % 86400

/-- The microseconds since its second began. -/
def micro (t : Instant) : Nat := t.micros % 1000000

end Instant

end News.Dates

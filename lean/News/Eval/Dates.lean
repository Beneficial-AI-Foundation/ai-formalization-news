/-
The driver's functions on dates (D67): their adapters and their entries in the registry.
-/
import News.Dates.Iso
import News.Eval.Entry

namespace News.Eval

open News.Json

/-- `parse_iso`: a text or null (D56); the moment to the microsecond, or null for no date. -/
def parseIsoAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [.null] => pure .null
  | [.str text] => pure (((News.Dates.parseIso text).map fun t => .str (News.Dates.isoMicros t)).getD .null)
  | _ => throw .badArguments

/-- Lines Python answered `bad_arguments`. Until R4 (#56) is in, it gives that for a date which its offset
takes outside the years 1 to 9999, where Lean gives null. A skip sees Python's answer alone, so this one
also hides a call with a wrong argument; `NewsTest/Dates.lean` compares every line it hides (`skippedLines`).
It goes when R4 is in, with its use below and its word in `lean/eval-functions.txt`. -/
def untilR4 : SkipRule :=
  { reason := "until-R4", applies := (· == "{\"error\": \"bad_arguments\"}".toUTF8) }

/-- The entries of this topic; a new function's goes at the end. -/
def dateEntries : Array Entry := #[
  { name := "parse_iso", adapter := parseIsoAdapter, skips := #[untilR4] },
]

end News.Eval

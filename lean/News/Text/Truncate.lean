/-
`truncate` (`news/util.py`): a text cut to a limit, on a word boundary when possible.
-/
import News.Unicode

namespace News.Text

/-- `limit * 0.6` in doubles, as Python works it out; 0.6 is given by its bits, not by a decimal
literal. `truncate` turns the limit and a place in the text into doubles, where Python compares the
place as a whole number. Both are below the text's length, which is far below 2^53, so both are exact
as doubles and the comparison is the same. -/
def sixTenths (limit : Nat) : Float := limit.toUInt64.toFloat * Float.ofBits 0x3FE3333333333333

/-- A character taken off the end of a cut text: one of ` ,.;:-`. -/
def isCutEnd (c : Char) : Bool := c == ' ' || c == ',' || c == '.' || c == ';' || c == ':' || c == '-'

/-- `truncate`: the text without white space at its ends, whole if it has at most `limit` characters.
Otherwise its first `limit - 1` characters, cut at their last space if that is past six tenths of
the limit, without spaces and `,.;:-` at the end, and then `…`. The limit is at least 1. -/
def truncate (text : String) (limit : Nat) : String :=
  let text := Unicode.strip text.toList
  if text.length ≤ limit then String.ofList text else
  let cut := (text.take (limit - 1)).reverse  -- the last character first
  let cut := match cut.idxOf? ' ' with
    | some back =>
      let space := cut.length - 1 - back  -- the last space's place in the text
      if space.toUInt64.toFloat > sixTenths limit then cut.drop (back + 1) else cut
    | none => cut
  String.ofList (cut.dropWhile isCutEnd).reverse ++ "…"

end News.Text

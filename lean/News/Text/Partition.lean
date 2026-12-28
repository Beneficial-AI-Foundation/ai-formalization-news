/-
Python's `str.partition` and the last part of `str.rpartition`, on a text's characters.
-/
namespace News.Text

/-- `text.partition(mark)`: what comes before the first `mark`, and what comes after it, or `none`
where there is no `mark`. -/
def partition (mark : Char) (text : List Char) : List Char × Option (List Char) :=
  match text.span (· != mark) with
  | (before, _ :: after) => (before, some after)
  | (before, []) => (before, none)

/-- `text.rpartition(mark)[2]`: what comes after the last `mark`, or the whole text where there is
none. -/
def afterLast (mark : Char) (text : List Char) : List Char :=
  (text.reverse.takeWhile (· != mark)).reverse

end News.Text

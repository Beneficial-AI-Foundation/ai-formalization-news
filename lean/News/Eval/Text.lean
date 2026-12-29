/-
The driver's functions on titles and other texts (D59, D60): their adapters and their entries in the
registry.
-/
import News.Eval.Entry
import News.Text.Title
import News.Text.TitleStarts
import News.Text.Truncate

namespace News.Eval

open News.Json

/-- `title_starts_with`: a text and an array of non-empty texts (D56). -/
def titleStartsWithAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [.str text, .arr phrases] => do
    let ps ← phrases.mapM fun
      | .str p => if p.isEmpty then throw .badArguments else pure p
      | _ => throw .badArguments
    pure (.bool (News.Text.titleStartsWith text ps))
  | _ => throw .badArguments

/-- `normalize_title`: a text (D56). -/
def normalizeTitleAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [.str title] => pure (.str (News.Text.normalizeTitle title))
  | _ => throw .badArguments

/-- `title_key`: a text; the key, or null for a title too short to compare (D56). -/
def titleKeyAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [.str title] => pure (((News.Text.titleKey title).map Value.str).getD .null)
  | _ => throw .badArguments

/-- `truncate`: a text and a limit, a whole number of at least 1 (D56). -/
def truncateAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [.str text, .int limit] =>
    if limit < 1 then throw .badArguments else pure (.str (News.Text.truncate text limit.toNat))
  | _ => throw .badArguments

/-- The entries of this topic; a new function's goes at the end. -/
def textEntries : Array Entry := #[
  { name := "normalize_title", adapter := normalizeTitleAdapter },
  { name := "title_key", adapter := titleKeyAdapter },
  { name := "truncate", adapter := truncateAdapter },
  { name := "title_starts_with", adapter := titleStartsWithAdapter },
]

end News.Eval

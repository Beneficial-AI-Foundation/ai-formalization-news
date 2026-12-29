/-
The driver's functions on items (D68): their adapters and their entries in the registry.

An argument is refused here for what the item types can tell and for an id given twice. The rest of a
row's check comes with task 2c. Until then, lines that Python refuses are not compared (`unlessOk`).
-/
import Std.Data.HashSet
import News.Eval.Entry
import News.Items.Order

namespace News.Eval

open News.Json News.Items

/-- The skip of every line that Python does not answer `ok`: this build may still take a row there that
the archive's row check refuses. Task 2c brings that check, and takes this skip out. -/
def unlessOk : SkipRule :=
  let ok := "{\"ok\": ".toUTF8
  { reason := "unless-ok", applies := fun answer => answer.extract 0 ok.size != ok }

/-- An array of stored rows, with no id twice (D56). -/
def itemsArgument : Value → Except Kind (Array Stored)
  | .arr rows => do
    let some items := rows.mapM (Item.ofValue? (p := false)) | throw .badArguments
    if (Std.HashSet.ofArray (items.map Item.id)).size != items.size then throw .badArguments
    pure items
  | _ => throw .badArguments

/-- `sort_newest_first`: an array of stored rows (D56). -/
def sortNewestFirstAdapter (args : Array Value) : Except Kind Value :=
  match args.toList with
  | [rows] => do return .arr ((sortNewestFirst (← itemsArgument rows)).map Item.toValue)
  | _ => throw .badArguments

/-- The entries of this topic; a new function's goes at the end. -/
def itemEntries : Array Entry := #[
  { name := "sort_newest_first", adapter := sortNewestFirstAdapter, skips := #[unlessOk] },
]

end News.Eval

/-
The driver's functions on links and ids (D64): their adapters and their entries in the registry.
-/
import News.Eval.Entry
import News.Links

namespace News.Eval

open News.Json

/-- `fn`, one of the three link functions, on a link (D56): `bad_link` where `normalize_url` refuses it.
Only that decides the kind, as in Python's driver: a failure on a link that normalises is a fault. Each
of the three normalises the link first, so where one has a result `normalize_url` has one. -/
def linkAdapter (name : String) (fn : String → Option String) (args : Array Value) : Except Failure Value :=
  match args.toList with
  | [.str url] =>
    match fn url with
    | some result => pure (.str result)
    | none =>
      if (News.Links.normalizeUrl url).isNone then throw (.refused .badLink)
      else throw (.fault s!"{name} failed on a link that normalises")
  | _ => throw (.refused .badArguments)

/-- The entries of this topic; a new function's goes at the end. -/
def linkEntries : Array Entry := #[
  { name := "normalize_url", adapter := linkAdapter "normalize_url" News.Links.normalizeUrl },
  { name := "make_id", adapter := linkAdapter "make_id" News.Links.makeId },
  { name := "link_id", adapter := linkAdapter "link_id" News.Links.linkId },
]

end News.Eval

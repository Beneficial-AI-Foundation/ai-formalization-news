/-
The error kinds, the driver's 20 names, and the registry of what this build answers (D56, D59).

A name of the 20 that is not in the registry is a fault when called (`not in this build`), never
`unknown_function`, which is a real answer. `lean/eval-functions.txt` lists the registry's names and
the skips each declares; a Lean test checks the two agree.
-/
import News.Json.Raw
import News.Links
import News.Text.Title
import News.Text.TitleStarts
import News.Text.Truncate

namespace News.Eval

open News.Json

/-- The error kinds of D56, each decided by a rule on the input. -/
inductive Kind where
  | badLine
  | unknownFunction
  | badArguments
  | badLink
  deriving Repr, BEq, Inhabited

/-- The word an answer line gives for a kind. -/
def Kind.word : Kind → String
  | .badLine => "bad_line"
  | .unknownFunction => "unknown_function"
  | .badArguments => "bad_arguments"
  | .badLink => "bad_link"

-- BEGIN known functions (tests/test_lean.py compares this list with news/eval.py's ADAPTERS)
/-- The driver's functions (D56), by the name a line gives, compared exactly. -/
def knownFunctions : Array String := #[
  "normalize_url",
  "make_id",
  "link_id",
  "normalize_title",
  "title_key",
  "strip_html",
  "clean_line",
  "truncate",
  "item_matches",
  "title_starts_with",
  "parse_iso",
  "sort_newest_first",
  "with_coverage",
  "group_ids",
  "point_units",
  "rank_document",
  "news_document",
  "hidden_document",
  "search_document",
  "accept_matches"
]
-- END known functions

/-- A skip the harness may make on a registry function's line, declared with its reason. -/
structure SkipRule where
  /-- One word naming the skip, as `lean/eval-functions.txt` declares it. -/
  reason : String
  /-- Whether a line is skipped, given Python's answer line to it. -/
  applies : ByteArray → Bool

/-- Why a call has no result. -/
inductive Failure where
  /-- The call is answered with an error kind. -/
  | refused (k : Kind)
  /-- The function failed in a way no kind names: no answer is written, and the driver stops. The
  message names the function, never what it was called with. -/
  | fault (message : String)
  deriving Repr, BEq

/-- An adapter that cannot fail in any other way than by a kind. -/
instance : Coe (Array Value → Except Kind Value) (Array Value → Except Failure Value) :=
  ⟨fun adapter args => (adapter args).mapError .refused⟩

/-- A function this build answers. -/
structure Entry where
  name : String
  /-- The function on a call's arguments: its result, or why there is none. -/
  adapter : Array Value → Except Failure Value
  /-- The skips the harness may make on this function's lines. -/
  skips : Array SkipRule := #[]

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

/-- What this build answers. -/
def registry : Array Entry := #[
  { name := "normalize_url", adapter := linkAdapter "normalize_url" News.Links.normalizeUrl },
  { name := "make_id", adapter := linkAdapter "make_id" News.Links.makeId },
  { name := "link_id", adapter := linkAdapter "link_id" News.Links.linkId },
  { name := "normalize_title", adapter := normalizeTitleAdapter },
  { name := "title_key", adapter := titleKeyAdapter },
  { name := "truncate", adapter := truncateAdapter },
  { name := "title_starts_with", adapter := titleStartsWithAdapter }
]

/-- The registry's entry for `name`. -/
def find? (reg : Array Entry) (name : String) : Option Entry := reg.find? (·.name == name)

end News.Eval

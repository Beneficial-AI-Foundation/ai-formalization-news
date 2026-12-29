/-
The driver's 20 names, and the registry of what this build answers (D56, D59), joined from the lists
of the topics' files beside this one (D66).

A name of the 20 that is not in the registry is a fault when called (`not in this build`), never
`unknown_function`, which is a real answer. `lean/eval-functions.txt` lists the registry's names and
the skips each declares; a Lean test checks the two agree.
-/
-- links
import News.Eval.Links

-- text
import News.Eval.Text

-- dates
import News.Eval.Dates

-- items
import News.Eval.Items

namespace News.Eval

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

/-- What this build answers: each topic's entries, joined. A function is added in its topic's file; a
topic's first one brings that file, its import above and its line here. -/
def registry : Array Entry := Array.flatten #[
  -- links
  linkEntries,

  -- text
  textEntries,

  -- dates
  dateEntries,

  -- items
  itemEntries
]

/-- The registry's entry for `name`. -/
def find? (reg : Array Entry) (name : String) : Option Entry := reg.find? (·.name == name)

end News.Eval

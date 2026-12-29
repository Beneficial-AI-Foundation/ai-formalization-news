/-
The item types (D68) against the golden `lean/scripts/items_goldens.py` wrote from Python: what is an
item and the bytes it is written as, equality, the flags, the order and the entries. Then what needs no
Python: setting and dropping keys against a plain list of pairs, values that no file can give, the
driver's refusals, and 100,000 rows.
-/
import News
import NewsTest.Util
import NewsTest.Text

namespace NewsTest.Items

open News.Json News.Items News.Eval

/-! ### Reading rows -/

/-- The value of a text, read as an archive file is or, with `page`, as a page file is. -/
def valueOf? (page : Bool) (text : String) : Option Value := do
  let raw ← (read text.toUTF8 maxDepth).toOption
  (toValue (if page then .published else .strict) raw).toOption

def itemOf? (page : Bool) (text : String) : Option (Item page) := (valueOf? page text).bind Item.ofValue?

/-- The rows of an array, or `none` when one of them is no item. -/
def itemsOf? (page : Bool) (text : String) : Option (Array (Item page)) :=
  match valueOf? page text with
  | some (.arr rows) => rows.mapM Item.ofValue?
  | _ => none

/-- An item with every key, each with a value of its own. -/
def full : String :=
  "{\"id\": \"u:a\", \"type\": \"blog\", \"source\": \"S\", \"source_id\": \"s\", \"title\": \"T\", \"url\": \"U\", " ++
  "\"authors\": [\"A\", \"B\"], \"published\": \"P\", \"fetched\": \"F\", \"source_text\": \"X\", \"summary\": \"Y\", " ++
  "\"score\": 4, \"relevant\": false, \"same_as\": \"u:b\", \"hidden\": true, \"engagement\": {\"hf_upvotes\": 6}, " ++
  "\"earliest_published\": \"E\", \"also_from\": [\"c\"], \"group\": \"G\", \"rank\": 1.5}"

/-- A value as `dump_json` writes it, without its line breaks, as the golden has it. -/
def oneLine (v : Value) : String := (dumpJson v).replace "\n" ""

def written (i : Item p) : String := oneLine i.toValue

/-- The rows at some places of `rows`, as text: a place outside gives no text. -/
def at_ (rows : Array (Item p)) (places : Array Value) : Array (Option String) :=
  places.map fun
    | .int n => if n < 0 then none else (rows[n.toNat]?).map written
    | _ => none

/-! ### The golden -/

/-- What Lean says to a line of the golden, `none` for one that cannot be read. For `sort` and `entries`,
whose answers are places, it is that answer when the rows there are the ones Lean gives, as written. -/
def answerTo (kind text want : String) : Option String :=
  let places := valueOf? false want
  match kind with
  | "stored" => some (((itemOf? false text).map written).getD "refused")
  | "page" => some (((itemOf? true text).map written).getD "refused")
  | "same" => do
    let rows ← itemsOf? true text
    some (toString ((← rows[0]?).sameFields (← rows[1]?)))
  | "flags" => do
    let i ← itemOf? false text
    some s!"[{i.hidden}, {i.hasVerdict}, {i.judged}]"
  | "sort" => do
    let rows ← itemsOf? false text
    let some (.arr places) := places | none
    let got := (sortNewestFirst rows).map written
    some (if got.map some == at_ rows places then want else s!"{got}")
  | "entries" => do
    let rows ← itemsOf? true text
    let some (.arr places) := places | none
    let want' ← places.mapM fun
      | .arr #[lead, .arr members] => some (at_ rows #[lead], at_ rows members)
      | _ => none
    let got := (entries rows).map fun e => (#[some (written e.lead)], (e.members.map (some ∘ written)).toArray)
    some (if got == want' then want else s!"{got}")
  | _ => none

/-- Places inside an array and outside it, and an answer of the golden with a place that no array has. -/
def placesTests : Checks := Id.run do
  let mut c : Checks := {}
  let text := "[" ++ full ++ "]"
  let some rows := itemsOf? true text | return c.check false "an array of one item"
  let row := (rows[0]?).map written
  c := c.check (row.isSome && at_ rows #[.int 0, .int 1, .int (-1), .float 0, .null] == #[row, none, none, none, none]) "places of one row"
  c := c.check (answerTo "entries" text "[[0, [0]]]" == some "[[0, [0]]]") "an entry of one row"
  for wrong in ["[[-1, [0]]]", "[[0, [-1]]]", "[[1, [0]]]", "[[0, []]]", "[[0]]", "[0]", "[]", "{}", "[[0, [0]]"] do
    c := c.check (answerTo "entries" text wrong != some wrong) s!"entries: {wrong} must fail"
  return c

/-- The call of `sort_newest_first` on one row, and the driver's answer. -/
def sortOne (row : String) : Outcome := answer (s!"\{\"fn\": \"sort_newest_first\", \"args\": [[{row}]]}").toUTF8

/-- The golden's kinds, and the fewest lines of each. -/
def kinds : List (String × Nat) :=
  [("stored", 400), ("page", 300), ("later", 15), ("same", 50), ("flags", 18), ("sort", 15), ("entries", 20)]

def golden (bytes : ByteArray) : Checks := Id.run do
  let (lines, rows) := Text.rowsOf "items.txt" bytes (kinds.map (·.1)) 3
  let mut c := lines
  for (kind, fewest) in kinds do
    let rows := rows.filter (·.head? == some kind)
    c := c.check (rows.size ≥ fewest) s!"items.txt has {rows.size} lines for {kind}"
    for row in rows do
      let text := (row[1]?).getD ""
      let want := (row[2]?).getD ""
      let shown := s!"{kind} {(text.take 600).toString}"
      if kind == "later" then
        -- The one place that asks the driver to take such rows. With the row check (2c) it must refuse them:
        -- then this check turns round, and the skip `unless-ok` goes.
        c := c.check (itemOf? false text).isSome s!"{shown}: the types refuse it, before the row check"
        c := c.check (sortOne text == .answer s!"\{\"ok\": [{text}]}") s!"{shown}: the driver answers {repr (sortOne text)}"
      else
        let got := answerTo kind text want
        c := c.check (got == some want) s!"{shown}: Lean {got}, Python {want}"
      if kind == "same" then  -- `==` holds just when the bytes are the same
        match itemsOf? true text with
        | some #[a, b] =>
          c := c.check ((a == b) == (written a == written b)) s!"{shown}: == is {a == b}"
          c := c.check ((Page.row a == Page.row b) == (written (Page.row a) == written (Page.row b))) s!"{shown}: == of the stored rows"
        | _ => c := c.check false s!"{shown}: not two rows"
  return c

/-! ### Against a plain list of pairs -/

abbrev Pairs := Array (String × Value)

/-- What a Python dict does when a key is set. -/
def setPair (pairs : Pairs) (key : String) (v : Value) : Pairs :=
  match pairs.findIdx? (·.1 == key) with
  | some n => pairs.modify n fun _ => (key, v)
  | none => pairs.push (key, v)

def dropPairs (pairs : Pairs) (keys : List String) : Pairs := pairs.filter fun (key, _) => !keys.contains key

def pairsOf (i : Item p) : Pairs := match i.toValue with | .obj pairs => pairs | _ => #[]

/-- A check that a value is written as `want` is. (The message is made only for a failure: there are tens of
thousands of these.) -/
def alike (c : Checks) (what : String) (got : Value) (want : Pairs) : Checks :=
  if dumpJson got == dumpJson (.obj want) then c.check true ""
  else c.check false s!"{what}: {oneLine got}, not {oneLine (.obj want)}"

/-- Setting and dropping each key of `donors`, on one item. -/
def stepsOn (i : Item p) (donors : Array (Item p)) : Checks := Id.run do
  let mut c : Checks := {}
  let pairs := pairsOf i
  for donor in donors do
    for ⟨k, v⟩ in donor.fields.list do
      let name := Named.name k
      let now := i.set k v
      c := alike c s!"setting {name}" now.toValue (setPair pairs name (Held.write v))
      c := c.check ((now.get? k).any (· == v)) s!"{name} after it was set"
      let without := i.fields.drop k
      c := alike c s!"dropping {name}" (.obj (without.toPairs fun _ => Held.write)) (dropPairs pairs [name])
      c := c.check (without.get? k).isNone s!"{name} after it was dropped"
  return c

/-- The rows of the golden that are items, as they are written. -/
def itemsIn (page : Bool) (bytes : ByteArray) : Array (Item page) :=
  let kind := if page then "page" else "stored"
  (Text.rowsOf "items.txt" bytes (kinds.map (·.1)) 3).2.filterMap fun
    | [k, text, want] => if k == kind && want != "refused" then itemOf? page text else none
    | _ => none

/-- Each step of the types on every row of the golden, against the same step on its pairs. -/
def steps (bytes : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let stored := itemsIn false bytes
  let pages := itemsIn true bytes
  c := c.check (stored.size ≥ 80 && pages.size ≥ 100) s!"items.txt has {stored.size} stored items and {pages.size} of a page"
  -- An item with every key, in two orders.
  let mostStored := stored.filter (·.fields.list.length == 18)
  let mostPages := pages.filter (·.fields.list.length == 20)
  c := c.check (mostStored.size ≥ 2 && mostPages.size ≥ 2) "items with every key"
  for i in stored do
    c := c.merge (stepsOn i (mostStored.extract 0 2))
    let page := Stored.onPage i
    c := alike c "onPage" page.toValue (pairsOf i)
    c := c.check (page.row == i) s!"the row of a page row made of {written i}"
    c := c.check ((Item.ofValue? i.toValue).any (· == i)) s!"read back: {written i}"
    for group in ["u:a", ""] do
      let now := page.set .group group
      c := alike c "group on a page row" now.toValue ((pairsOf i).push ("group", .str group))
      c := c.check (now.group == some group) s!"the group {group.quote} as it stands"
  for i in pages do
    c := c.merge (stepsOn i (mostPages.extract 0 2))
    c := alike c "row" (Page.row i).toValue (dropPairs (pairsOf i) ["group", "rank"])
    c := alike c "dropRank" (Page.dropRank i).toValue (dropPairs (pairsOf i) ["rank"])
    c := alike c "a rank after dropRank" ((Page.dropRank i).set .rank (.whole 7)).toValue
      ((dropPairs (pairsOf i) ["rank"]).push ("rank", .int 7))
    c := c.check ((Item.ofValue? i.toValue).any (· == i)) s!"read back: {written i}"
    -- The same keys the other way round are equal as Python compares dicts, but are written otherwise.
    if let some (turned : Page) := Item.ofValue? (.obj (pairsOf i).reverse) then
      c := c.check (i.sameFields turned && turned.sameFields i && !(i == turned)) s!"turned round: {written i}"
    else c := c.check false s!"turned round, it is no item: {written i}"
  return c

/-! ### The parts of an item -/

/-- Each function on an item gives its own key's value, and tells absent from null. -/
def parts : Checks := Id.run do
  let mut c : Checks := {}
  let some i := itemOf? true full | return c.check false "an item with every key"
  let texts := [i.id, i.source, i.sourceId, i.title, i.url, i.published, i.fetched, i.sourceText]
  c := c.check (texts == ["u:a", "S", "s", "T", "U", "P", "F", "X"]) s!"the texts of an item: {texts}"
  c := c.check (i.type == .blog && i.authors == #["A", "B"]) "its type and authors"
  c := c.check (i.summary == some "Y" && i.score.map (·.val) == some 4 && i.relevant == some false) "its verdict"
  c := c.check (i.sameAs == some (some "u:b") && i.earliestPublished == some "E" && i.alsoFrom == some #["c"] && i.hidden)
    "its optional keys"
  c := c.check (i.group == some "G" && i.rank.isSome && i.rank == Rank.ofFloat? 1.5) "its group and its rank"
  let count (key : CountKey) := (i.engagement.bind (·.get? key)).map (·.val)
  c := c.check ([count .hnPoints, count .hnComments, count .hfUpvotes] == [none, none, some 6]) "its counts"
  let nulls := (((i.set .sameAs none).set .summary none).set .score none).set .relevant none
  c := c.check (nulls.sameAs == some none && nulls.summary.isNone && nulls.score.isNone && nulls.relevant.isNone) "nulls"
  let least : Option Page := Item.ofValue? (.obj ((pairsOf i).extract 0 13))
  c := c.check (least.any fun i => i.sameAs == none && i.engagement.isNone && i.earliestPublished.isNone && i.alsoFrom.isNone &&
    i.group.isNone && i.rank.isNone && !i.hidden) "an item without optional keys"
  return c

/-! ### What no file can give -/

/-- Values made by hand: the reader and its policies refuse a key given twice, and numbers that the types
must refuse too, before a type sees them. -/
def byHand : Checks := Id.run do
  let mut c : Checks := {}
  let some i := itemOf? true full | return c.check false "an item with every key"
  let pairs := pairsOf i
  let taken (pairs : Pairs) : Bool := (Item.ofValue? (.obj pairs) : Option Page).isSome
  c := c.check (taken pairs) "the item itself"
  for (key, v) in pairs do
    c := c.check (!taken (pairs.push (key, v))) s!"{key} twice"
  let counts (pairs : Pairs) : Value := .obj pairs
  for (what, key, v) in [
      ("a count twice", "engagement", counts #[("hn_points", .int 1), ("hn_points", .int 1)]),
      ("a count of 10^18", "engagement", counts #[("hn_points", .int (10 ^ 18))]),
      ("a count of -1", "engagement", counts #[("hn_points", .int (-1))]),
      ("a score of 0", "score", .int 0), ("a score of 6", "score", .int 6), ("a score of 5 - 2^64", "score", .int (5 - 2 ^ 64)),
      ("a score of 3.0", "score", .float 3), ("a score of 5 + 2^64", "score", .int (5 + 2 ^ 64)),
      ("hidden: false", "hidden", .bool false), ("hidden: null", "hidden", .null),
      ("a rank of NaN", "rank", .float (0.0 / 0.0)), ("an infinite rank", "rank", .float (1.0 / 0.0)),
      ("a rank of -Infinity", "rank", .float (-1.0 / 0.0)), ("a null rank", "rank", .null)] do
    c := c.check (!taken (setPair pairs key v)) what
  for (what, key, v) in [("a count of 10^18 - 1", "engagement", counts #[("hn_points", .int (10 ^ 18 - 1))]),
      ("a score of 1", "score", .int 1), ("a score of 5", "score", .int 5), ("a rank of 0", "rank", .int 0)] do
    c := c.check (taken (setPair pairs key v)) what
  -- A whole rank has at most the digits that the reader takes: what a page row holds can be read back.
  for (what, n, fits) in [("4,300 nines", (10 : Int) ^ 4300 - 1, true), ("4,300 nines below 0", 1 - 10 ^ 4300, true),
      ("10^4300", 10 ^ 4300, false), ("-10^4300", -10 ^ 4300, false)] do
    c := c.check (taken (setPair pairs "rank" (.int n)) == fits) s!"a rank of {what}, as a value"
    c := c.check ((itemOf? true (oneLine (.obj (setPair pairs "rank" (.int n))))).isSome == fits) s!"a rank of {what}, as a text"
  -- `==` on ranks: written alike. `sameNumber` is Python's, which the golden asks.
  let ranks := #[Rank.whole 3, .whole 0] ++ #[3.0, 0.0, -0.0].filterMap Rank.ofFloat?
  for h : m in [0:ranks.size] do
    for h' : n in [0:ranks.size] do
      c := c.check ((ranks[m] == ranks[n]) == (m == n)) s!"ranks {m} and {n}"
  return c

/-- A name that no stored key has cannot be set on a stored row, or read there. -/
example (k : Key false) : Named.name k ≠ "group" ∧ Named.name k ≠ "rank" := by cases k <;> decide

/-- Each kind's own steps, also on what `set` gives; and no step or key of the other kind. -/
example (stored : Stored) (page : Page) : True := by
  have := [(stored.set .title "T").onPage, (page.set .title "T").dropRank, (page.set .title "T").row.onPage, stored.onPage.row.onPage]
  have := (sortNewestFirst #[stored]).map (·.onPage)
  fail_if_success have := page.onPage
  fail_if_success have := stored.row
  fail_if_success have := stored.dropRank
  fail_if_success have := stored.set .group "u:a"
  trivial

/-- Setting a key leaves every other as it was, for any item: what the proofs about a step rest on. -/
example (i : Stored) (sources : Array String) : (i.set .alsoFrom sources).relevant = i.relevant := by
  simp [Item.relevant, Item.get, Item.set]

/-! ### The driver -/

/-- What the driver refuses: the wrong arguments, a row that the types refuse, and an id given twice. The rows
are made from the golden's first, which the archive's row check takes too (tests/test_lean_items.py), so each
is refused for the one thing that is wrong with it, now and when that check is here. -/
def refusals (bytes : ByteArray) : Checks := Id.run do
  let mut c : Checks := {}
  let some ["stored", a, _] := (Text.rowsOf "items.txt" bytes (kinds.map (·.1)) 3).2[0]? | return c.check false "items.txt begins with a stored row"
  let ask (args : String) : Outcome := answer s!"\{\"fn\": \"sort_newest_first\", \"args\": {args}}".toUTF8
  let b := a.replace "\"u:a\"" "\"u:b\""
  let other := a.replace "\"T\"" "\"U\""
  c := c.check (b != a && other != a) "two other rows"
  for args in ["[]", "[[], []]", "[null]", "[{}]", s!"[{a}]", s!"[[{a}], 1]", s!"[[[{a}]]]", s!"[[{a}, null]]", s!"[[{b}, {a}, {a}]]",
      s!"[[{a}, {b}, {other}]]"] do
    c := c.check (ask args == .answer (errorLine .badArguments)) s!"sort_newest_first {args}: {repr (ask args)}"
  for (old, new) in [("\"score\": 3", "\"score\": 6"), ("\"score\": 3", "\"score\": true"), ("\"score\": 3, ", ""), ("\"news\"", "\"talk\""),
      ("\"relevant\": true", "\"relevant\": true, \"hidden\": false"), ("\"relevant\": true", "\"relevant\": true, \"group\": \"u:a\""),
      ("\"relevant\": true", "\"relevant\": true, \"rank\": 1"), ("\"relevant\": true", "\"relevant\": true, \"x\": 1")] do
    let bad := a.replace old new
    c := c.check (bad != a && ask s!"[[{b}, {bad}]]" == .answer (errorLine .badArguments)) s!"sort_newest_first with {new} for {old}: {repr (ask s!"[[{b}, {bad}]]")}"
  c := c.check (ask "[[]]" == .answer "{\"ok\": []}") "sort_newest_first of nothing"
  c := c.check (ask s!"[[{a}, {b}]]" == .answer s!"\{\"ok\": [{b}, {a}]}") s!"sort_newest_first of two rows: {repr (ask s!"[[{a}, {b}]]")}"
  -- The skip: every line that Python did not answer `ok`.
  for (line, skipped) in [("{\"ok\": []}", false), ("{\"error\": \"bad_arguments\"}", true), ("{\"ok\":", true), ("", true)] do
    c := c.check (unlessOk.applies line.toUTF8 == skipped) s!"unless-ok on `{line}`"
  return c

/-! ### Many rows -/

/-- What `f` gives, and how many milliseconds it took. (The reference is made between the two looks at the
clock, so the work is done there.) -/
def timed (f : Unit → α) : IO (α × Nat) := do
  let start ← IO.monoMsNow
  let made ← IO.mkRef (f ())
  let stop ← IO.monoMsNow
  return (← made.get, stop - start)

/-- As many rows as each of `sizes` says, sorted, and as entries: each in a group of its own, all in one, and
none in any. `entries` goes through the rows a fixed number of times, so it takes about as long as the sort.
The limit is far above that, and far below what a pass over the rows for each entry takes. It stops at the
first size that fails, since the next one could take very long. (The sizes are an argument, or the program
would work everything out as it starts, before the clock is looked at.) -/
def manyRows (sizes : List Nat) : IO Checks := do
  let mut c : Checks := {}
  let some i := itemOf? true full | return c.check false "an item with every key"
  for size in sizes do
    let rows := (Array.range size).map fun n => i.set .id s!"u:{n * 7919 % size}"
    let (sorted, sorting) ← timed fun _ => sortNewestFirst rows
    let ids := sorted.map (·.id)
    c := c.check (ids.size == size && (List.range (size - 1)).all fun n => ids[n + 1]! < ids[n]!) s!"{size} rows in order"
    for (what, group, count) in [("each in its own group", fun (i : Page) => i.id, size), ("all in one group", fun _ => "u:5", 1),
        ("no group", fun _ => "", size)] do
      let rows := rows.map fun i => i.set .group (group i)
      let (made, took) ← timed fun _ => entries rows
      let members := made.foldl (fun n e => n + e.members.length) 0
      c := c.check (made.size == count && members == size) s!"{size} rows, {what}: {made.size} entries of {members} rows"
      c := c.check (took ≤ 20 * sorting + 2000) s!"{size} rows, {what}: {took} ms, where the sort took {sorting} ms"
    unless c.failures.isEmpty do return c
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("items (golden from Python)", golden (← readGolden root "items.txt")),
  do return ("places of items in an array", placesTests),
  do return ("items against plain lists of pairs", steps (← readGolden root "items.txt")),
  do return ("the parts of an item", parts),
  do return ("items that no file can give", byHand),
  do return ("the driver's refusals of items", refusals (← readGolden root "items.txt")),
  do return ("10,000 and 100,000 items", ← manyRows [10000, 100000]),
]

end NewsTest.Items

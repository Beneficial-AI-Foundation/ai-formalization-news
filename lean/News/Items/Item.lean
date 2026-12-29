/-
The item types (D68): `Stored`, a row of an archive file, and `Page`, a row of `news.json` or
`hidden.json`, which may also have `group` and `rank`. The shape is that of an item in
`schema/news.schema.json`.

Both are one type, `Item`, with a flag, so a function on either kind is written once. A key that a kind
does not have cannot be set, so `group` and `rank` never reach the archive. Scores (1 to 5) and counts
(below 10^18) are in range by their types.

What a text holds (its pattern, its length, a link that can be read) and how many authors or sources
there are is not said here: that belongs to the row check (2c).
-/
import News.Json.Float
import News.Json.Value
import News.Items.Fields

namespace News.Items

open News.Json (Value pythonDigits)

/-! ### What a key can hold -/

inductive ItemType where
  | paper | lean | news | event | blog | social
  deriving DecidableEq, Repr

instance : Named ItemType where
  all := [.paper, .lean, .news, .event, .blog, .social]
  complete t := by cases t <;> decide
  name
    | .paper => "paper" | .lean => "lean" | .news => "news" | .event => "event" | .blog => "blog"
    | .social => "social"

/-- Claude's score of an item. -/
structure Score where
  val : Nat
  low : 1 ≤ val
  high : val ≤ 5
  deriving DecidableEq, Repr

def Score.of? (n : Int) : Option Score :=
  if h : 1 ≤ n ∧ n ≤ 5 then some ⟨n.toNat, by omega, by omega⟩ else none

/-- A count that a source reported, of at most the 18 digits the archive keeps (D51). -/
structure Count where
  val : Nat
  high : val < 10 ^ 18
  deriving DecidableEq, Repr

def Count.of? (n : Int) : Option Count :=
  if h : 0 ≤ n ∧ n < 10 ^ 18 then some ⟨n.toNat, by omega⟩ else none

inductive CountKey where
  | hnPoints | hnComments | hfUpvotes
  deriving DecidableEq, Repr

instance : Named CountKey where
  all := [.hnPoints, .hnComments, .hfUpvotes]
  complete k := by cases k <;> decide
  name | .hnPoints => "hn_points" | .hnComments => "hn_comments" | .hfUpvotes => "hf_upvotes"

/-- The object `engagement`, which keeps an order of keys of its own. -/
abbrev Counts := Fields CountKey fun _ => Count

/-- A rank as it was read, a whole number or a finite double, so that `3` is written back as `3` and
`3.0` as `3.0`. A whole one has at most the digits that Python and our reader take, 4,300, so that what is
written can be read. (`.whole 3` finds its own proof; for a number that is not a literal, use `ofInt?`.) -/
inductive Rank where
  | whole (n : Int) (short : n.natAbs < 10 ^ pythonDigits := by decide +kernel)
  | real (x : Float) (finite : x.isFinite)

/-- The rank of a whole number, or `none` for one of more than 4,300 digits. -/
def Rank.ofInt? (n : Int) : Option Rank :=
  if h : n.natAbs < 10 ^ pythonDigits then some (.whole n h) else none

/-- The rank of a double, or `none` for NaN and the infinities. -/
def Rank.ofFloat? (x : Float) : Option Rank := if h : x.isFinite then some (.real x h) else none

/-- Equal ranks are written alike: `3` is not `3.0`, and `0.0` is not `-0.0`. -/
instance : BEq Rank where
  beq
    | .whole a _, .whole b _ => a == b
    | .real x _, .real y _ => x.toBits == y.toBits
    | _, _ => false

/-- A finite double times 2^1075, which is a whole number. -/
private def scaled (x : Float) : Int :=
  let bits := x.toBits.toNat
  let field := bits / 2 ^ 52 % 2 ^ 11
  let digits := bits % 2 ^ 52 + if field == 0 then 0 else 2 ^ 52
  let size : Nat := digits * 2 ^ max field 1
  if bits ≥ 2 ^ 63 then -size else size

/-- Whether two ranks are one number, as Python's `==` says, exactly: `3` and `3.0` are, and so are `0.0`
and `-0.0`. -/
def Rank.sameNumber : Rank → Rank → Bool
  | .whole a _, .whole b _ => a == b
  | .whole n _, .real x _ | .real x _, .whole n _ => n * 2 ^ 1075 == scaled x
  | .real x _, .real y _ => scaled x == scaled y

/-! ### Reading, writing and comparing what a key holds -/

/-- A type of value that a key can have. -/
class Held (α : Type) extends BEq α where
  write : α → Value
  /-- `none` for a value that is not one of this type. -/
  read? : Value → Option α
  back (a : α) : read? (write a) = some a
  /-- Whether Python finds two values equal. `==` asks for more: that they are written alike. -/
  same (a b : α) : Bool := a == b

open Held (write read? back)

instance : Held String where
  write := .str
  read? | .str s => some s | _ => none
  back _ := rfl

instance : Held Bool where
  write := .bool
  read? | .bool b => some b | _ => none
  back _ := rfl

/-- The value of `hidden`, which is `true` wherever the key is. -/
instance : Held Unit where
  write _ := .bool true
  read? | .bool true => some () | _ => none
  back _ := rfl

instance : Held ItemType where
  write t := .str (Named.name t)
  read? | .str s => Named.ofName? s | _ => none
  back t := by cases t <;> rfl

instance : Held Score where
  write n := .int n.val
  read? | .int n => Score.of? n | _ => none
  back n := by
    have := n.low; have := n.high
    simp only [Score.of?]
    rw [dite_eq_left (by omega)]
    rfl

instance : Held Count where
  write n := .int n.val
  read? | .int n => Count.of? n | _ => none
  back n := by
    have := n.high
    simp only [Count.of?]
    rw [dite_eq_left (by omega)]
    rfl

instance : Held Rank where
  write | .whole n _ => .int n | .real x _ => .float x
  read? | .int n => Rank.ofInt? n | .float x => Rank.ofFloat? x | _ => none
  back
    | .whole _ h => dite_eq_left h
    | .real _ h => dite_eq_left h
  same := Rank.sameNumber

instance : Held Counts where
  write c := .obj (c.toPairs fun _ => write)
  read? | .obj pairs => Fields.ofPairs? (fun _ => read?) pairs | _ => none
  back c := Fields.ofPairs?_toPairs _ _ (fun k => by cases k <;> rfl) (fun _ => back) c
  same := Fields.sameAs fun _ => (· == ·)

/-- An array of texts, in its order. -/
instance : Held (Array String) where
  write xs := .arr (xs.map write)
  read? | .arr xs => xs.mapM read? | _ => none
  back xs := by
    simp only [Array.mapM_map]
    exact (Array.mapM_pure (f := fun s : String => s)).trans (by simp)

/-- A value that can also be null. No value of these types is written as null itself. -/
@[reducible] def nullable (α : Type) [Held α] (notNull : ∀ a : α, write a ≠ .null) : Held (Option α) where
  write | none => .null | some a => write a
  read? | .null => some none | v => (read? v).map some
  back
    | none => rfl
    | some a => by
      have := notNull a
      simp [back]
  same | some a, some b => Held.same a b | none, none => true | _, _ => false

instance : Held (Option String) := nullable String fun _ => nofun
instance : Held (Option Bool) := nullable Bool fun _ => nofun
instance : Held (Option Score) := nullable Score fun _ => nofun

/-! ### Keys -/

/-- The keys of an item: `Key false`, the 18 of a stored row; `Key true`, those of a page row, which are
the same and two more. -/
inductive Key : Bool → Type where
  | id {p} : Key p
  | type {p} : Key p
  | source {p} : Key p
  | sourceId {p} : Key p
  | title {p} : Key p
  | url {p} : Key p
  | authors {p} : Key p
  | published {p} : Key p
  | fetched {p} : Key p
  | sourceText {p} : Key p
  | summary {p} : Key p
  | score {p} : Key p
  | relevant {p} : Key p
  | sameAs {p} : Key p
  | hidden {p} : Key p
  | engagement {p} : Key p
  | earliestPublished {p} : Key p
  | alsoFrom {p} : Key p
  | group : Key true
  | rank : Key true
  deriving DecidableEq, Repr

variable {p : Bool}

/-- The type of a key's value. -/
@[reducible] def Key.Val : Key p → Type
  | .type => ItemType
  | .summary | .sameAs => Option String
  | .score => Option Score
  | .relevant => Option Bool
  | .authors | .alsoFrom => Array String
  | .hidden => Unit
  | .engagement => Counts
  | .rank => Rank
  | _ => String

instance (k : Key p) : Held k.Val := by cases k <;> dsimp only [Key.Val] <;> infer_instance

instance : Named (Key p) where
  all := [.id, .type, .source, .sourceId, .title, .url, .authors, .published, .fetched, .sourceText, .summary,
      .score, .relevant, .sameAs, .hidden, .engagement, .earliestPublished, .alsoFrom] ++
    match p with
    | true => [.group, .rank]
    | false => []
  complete k := by cases k <;> simp
  name
    | .id => "id" | .type => "type" | .source => "source" | .sourceId => "source_id" | .title => "title"
    | .url => "url" | .authors => "authors" | .published => "published" | .fetched => "fetched"
    | .sourceText => "source_text" | .summary => "summary" | .score => "score" | .relevant => "relevant"
    | .sameAs => "same_as" | .hidden => "hidden" | .engagement => "engagement"
    | .earliestPublished => "earliest_published" | .alsoFrom => "also_from" | .group => "group" | .rank => "rank"

theorem Key.ofName?_name (k : Key p) : Named.ofName? (Named.name k) = some k := by
  cases p <;> cases k <;> rfl

/-- Whether every item has the key. -/
def Key.required : Key p → Bool
  | .sameAs | .hidden | .engagement | .earliestPublished | .alsoFrom | .group | .rank => false
  | _ => true

/-! ### Items -/

/-- An item, stored (`Item false`) or of a page file (`Item true`). -/
structure Item (page : Bool) where
  fields : Fields (Key page) Key.Val
  whole : ∀ k, k.required → (fields.get? k).isSome

/-- A row of an archive file, or a copy held back in `seen.json`. -/
abbrev Stored := Item false

/-- A row of `news.json` or `hidden.json`. -/
abbrev Page := Item true

/-- Equal items are written alike: the same keys in the same order, with values that are written alike. -/
instance : BEq (Item p) := ⟨fun i j => i.fields == j.fields⟩

namespace Item

/-- The value of a key, or `none` when the item does not have it. -/
def get? (i : Item p) (k : Key p) : Option k.Val := i.fields.get? k

/-- The value of a key that every item has. -/
def get (i : Item p) (k : Key p) (h : k.required := by rfl) : k.Val := (i.fields.get? k).get (i.whole k h)

/-- `v` for `k`, as a Python dict sets it: a key that is there keeps its place, and a new one goes last. -/
def set (i : Item p) (k : Key p) (v : k.Val) : Item p where
  fields := i.fields.set k v
  whole j h := by
    by_cases e : k = j
    · subst e; simp
    · rw [Fields.get?_set_ne _ _ e]; exact i.whole j h

/-! The keys that every item has. `summary`, `score` and `relevant` can be null (`none`). -/

def id (i : Item p) : String := i.get .id
def type (i : Item p) : ItemType := i.get .type
def source (i : Item p) : String := i.get .source
def sourceId (i : Item p) : String := i.get .sourceId
def title (i : Item p) : String := i.get .title
def url (i : Item p) : String := i.get .url
def authors (i : Item p) : Array String := i.get .authors
/-- The time as the text it is in the file, which the schema's pattern lets be a date no calendar has. -/
def published (i : Item p) : String := i.get .published
/-- See `published`. -/
def fetched (i : Item p) : String := i.get .fetched
def sourceText (i : Item p) : String := i.get .sourceText
def summary (i : Item p) : Option String := i.get .summary
def score (i : Item p) : Option Score := i.get .score
def relevant (i : Item p) : Option Bool := i.get .relevant

/-! The keys that may be absent. -/

/-- The item Claude found to report the same story: `none` when no usable answer is stored, so that it may
be asked again; `some none` (null) when it found no such item. -/
def sameAs (i : Item p) : Option (Option String) := i.get? .sameAs
def engagement (i : Item p) : Option Counts := i.get? .engagement
def earliestPublished (i : Item p) : Option String := i.get? .earliestPublished
def alsoFrom (i : Item p) : Option (Array String) := i.get? .alsoFrom
/-- The key `group` as it stands. An empty one is there too, which only `entries` reads as none. -/
def group (i : Page) : Option String := i.get? .group
def rank (i : Page) : Option Rank := i.get? .rank

/-- `is_hidden`: judged off topic by Claude, and so left out of the page. -/
def hidden (i : Item p) : Bool := (i.get? .hidden).isSome

/-- Whether Claude has said if the item is relevant, yes or no: such an item waits for no verdict. -/
def hasVerdict (i : Item p) : Bool := i.relevant.isSome

/-- `judged`: a verdict and a score. A score without a verdict, as a half-done edit by hand leaves, does
not count. -/
def judged (i : Item p) : Bool := i.hasVerdict && i.score.isSome

/-- Whether Python finds the two dicts equal: the same keys, in any order, with equal values. The keys of
`engagement` may be in any order too, and a rank counts by its value (`Rank.sameNumber`). -/
def sameFields (i j : Item p) : Bool := i.fields.sameAs (fun _ => Held.same) j.fields

/-! ### Reading and writing -/

/-- The item as an object, with its keys in their order. -/
def toValue (i : Item p) : Value := .obj (i.fields.toPairs fun _ => write)

/-- The item that an object spells: every key is one of this kind of item, given once, with a value of its
type, and no required one is missing. -/
def ofValue? : Value → Option (Item p)
  | .obj pairs => do
    let fields ← Fields.ofPairs? (fun _ => read?) pairs
    if h : ∀ k ∈ Named.all (K := Key p), k.required → (fields.get? k).isSome then
      some ⟨fields, fun k => h k (Named.complete k)⟩
    else none
  | _ => none

/-- An item that was written is read back the same, in the same order of keys. -/
theorem ofValue?_toValue (i : Item p) : ofValue? i.toValue = some i := by
  simp only [ofValue?, toValue, Fields.ofPairs?_toPairs _ _ Key.ofName?_name (fun _ => back), Option.bind_eq_bind,
    Option.bind_some]
  exact dite_eq_left fun k _ => i.whole k

end Item

/-! ### Between the two kinds -/

/-- A stored row's key as a page row's. -/
def Key.lift : Key false → Key true
  | .id => .id | .type => .type | .source => .source | .sourceId => .sourceId | .title => .title | .url => .url
  | .authors => .authors | .published => .published | .fetched => .fetched | .sourceText => .sourceText
  | .summary => .summary | .score => .score | .relevant => .relevant | .sameAs => .sameAs | .hidden => .hidden
  | .engagement => .engagement | .earliestPublished => .earliestPublished | .alsoFrom => .alsoFrom

/-- The way back, with no key for `group` and `rank`. -/
def Key.lower? : Key true → Option (Key false)
  | .id => some .id | .type => some .type | .source => some .source | .sourceId => some .sourceId
  | .title => some .title | .url => some .url | .authors => some .authors | .published => some .published
  | .fetched => some .fetched | .sourceText => some .sourceText | .summary => some .summary
  | .score => some .score | .relevant => some .relevant | .sameAs => some .sameAs | .hidden => some .hidden
  | .engagement => some .engagement | .earliestPublished => some .earliestPublished | .alsoFrom => some .alsoFrom
  | .group | .rank => none

theorem Key.lower?_lift (k : Key false) : k.lift.lower? = some k := by cases k <;> rfl

theorem Key.lift_lower {k : Key true} {j : Key false} (h : k.lower? = some j) : j.lift = k := by
  cases k <;> cases h <;> rfl

theorem Key.lift_inj {j k : Key false} (h : j.lift = k.lift) : j = k :=
  Option.some.inj (by rw [← j.lower?_lift, h, k.lower?_lift])

theorem Key.exists_lower {k : Key true} (h : k.required) : ∃ j, k.lower? = some j := by
  cases k <;> first | exact ⟨_, rfl⟩ | cases h

theorem Key.val_lift (k : Key false) : k.lift.Val = k.Val := by cases k <;> rfl

theorem Key.required_lift (k : Key false) : k.lift.required = k.required := by cases k <;> rfl

namespace Item

/-- A stored row as a page row: the same keys in the same order. -/
def onPage (i : Stored) : Page where
  fields := i.fields.mapKeys (some <| Key.lift ·) (fun k _ h => Option.some.inj h ▸ k.val_lift.symm)
    (fun _ _ _ ha hb => Key.lift_inj (Option.some.inj (ha.trans hb.symm)))
  whole k h := by
    obtain ⟨j, hj⟩ := Key.exists_lower h
    obtain rfl := Key.lift_lower hj
    rw [Fields.get?_mapKeys (some <| Key.lift ·) _ _ _ rfl, Option.isSome_map]
    exact i.whole j (j.required_lift.symm.trans h)

/-- A page row as the archive stores it: without `group` and `rank`, wherever they stand. -/
def row (i : Page) : Stored where
  fields := i.fields.mapKeys Key.lower? (fun k j h => by rw [← Key.lift_lower h, j.val_lift])
    (fun _ _ _ ha hb => (Key.lift_lower ha).symm.trans (Key.lift_lower hb))
  whole k h := by
    rw [Fields.get?_mapKeys _ _ _ _ k.lower?_lift, Option.isSome_map]
    exact i.whole _ (k.required_lift.trans h)

/-- A page row without its rank. A rank set after that stands last. -/
def dropRank (i : Page) : Page where
  fields := i.fields.drop .rank
  whole k h := by
    rw [Fields.get?_drop_ne _ (by rintro rfl; cases h)]
    exact i.whole k h

end Item

/-! The three by the kind they take. They are defined for `Item`, so that Lean finds `.onPage` on an
`Item false` too, as `set` and `sortNewestFirst` give it. -/

abbrev Stored.onPage := Item.onPage
abbrev Page.row := Item.row
abbrev Page.dropRank := Item.dropRank

end News.Items

/-
The two orders of items (D68): `sort_newest_first` (`news/store.py`), and the entries of a page file, a
group of related items or a single one (`entries` in `news/feed_xml.py`).
-/
import Std.Data.HashMap
import News.Items.Item

namespace News.Items

variable {p : Bool}

/-! ### Newest first -/

/-- Whether `a` comes before `b` in the order, or neither before the other: by `published` and then by `id`,
both down, as texts by code point. So `u:a` comes before `u:Z`, and a date that no calendar has is compared
as a text. -/
def newerOrSame (a b : Item p) : Bool :=
  if a.published = b.published then b.id ≤ a.id else b.published < a.published

/-- `sort_newest_first`. Items with the same date and the same id keep their order. -/
def sortNewestFirst (items : Array (Item p)) : Array (Item p) := (items.toList.mergeSort newerOrSame).toArray

/-! ### Entries -/

/-- An entry of a page file: the items of a group, or one item, in the order they came, and the one of
them that leads. -/
structure Entry where
  lead : Page
  members : List Page
  mem : lead ∈ members

/-- The entry of a group's items. The one whose id is the group's name leads, and without it the last. -/
def Entry.ofGroup (group : String) (first : Page) (rest : List Page) : Entry :=
  match h : (first :: rest).find? (·.id == group) with
  | some lead => ⟨lead, first :: rest, List.mem_of_find?_eq_some h⟩
  | none => ⟨(first :: rest).getLast (by simp), first :: rest, List.getLast_mem _⟩

/-- The group that an item is in. An empty name is none, here and nowhere else. -/
def groupOf (item : Page) : Option String := item.group.filter (· ≠ "")

/-- Each group's items, in the order they came. -/
def groupsOf (items : List Page) : Std.HashMap String (List Page) :=
  items.reverse.foldl (init := {}) fun groups item =>
    match groupOf item with
    | none => groups
    | some group => groups.insert group (item :: groups.getD group [])

/-- The entries of `items` after `out`. A group's items are taken out of `left` when its first one comes,
so its others add no entry. -/
def entriesFrom (left : Std.HashMap String (List Page)) (out : Array Entry) : List Page → Array Entry
  | [] => out
  | item :: rest =>
    match groupOf item with
    | none => entriesFrom left (out.push ⟨item, [item], by simp⟩) rest
    | some group =>
      match left[group]? with
      | some (first :: more) => entriesFrom (left.erase group) (out.push (.ofGroup group first more)) rest
      | _ => entriesFrom left out rest

/-- `entries`: one for each group and one for each other item, in the place of its first item. -/
def entries (items : Array Page) : Array Entry := entriesFrom (groupsOf items.toList) #[] items.toList

end News.Items

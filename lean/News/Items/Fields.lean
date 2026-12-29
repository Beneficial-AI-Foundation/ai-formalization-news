/-
An ordered map with a fixed set of keys, each with a type of its own: the form of an object in the data
files (D68).

A file must come out byte for byte, and the order of an object's keys differs from one to the next, since
Python adds a key when it is first set. So the order is part of the value here, and `set` does what a
Python dict does. That setting or dropping a key leaves the others as they were is one lemma each, on
which every proof about what a step may change can rest.
-/
namespace News.Items

/-- What an object holds, each key once, in the order they were first set, as a Python dict keeps them. -/
structure Fields (K : Type) [DecidableEq K] (Val : K → Type) where
  list : List ((k : K) × Val k)
  once : (list.map (·.1)).Nodup

namespace Fields

variable {K : Type} [DecidableEq K] {Val : K → Type}

/-! ### On a list of pairs -/

/-- The value of the first pair with the key `k`. -/
def find (k : K) : List ((k : K) × Val k) → Option (Val k)
  | [] => none
  | ⟨j, v⟩ :: rest => if h : j = k then some (h ▸ v) else find k rest

/-- The pairs with `v` for `k`: in the place of the one that has the key, or else at the end. -/
def put (k : K) (v : Val k) : List ((k : K) × Val k) → List ((k : K) × Val k)
  | [] => [⟨k, v⟩]
  | ⟨j, w⟩ :: rest => if j = k then ⟨k, v⟩ :: rest else ⟨j, w⟩ :: put k v rest

theorem isSome_find (k : K) (l : List ((k : K) × Val k)) : (find k l).isSome ↔ k ∈ l.map (·.1) := by
  induction l with
  | nil => simp [find]
  | cons a rest ih =>
    obtain ⟨j, v⟩ := a
    by_cases h : j = k
    · subst h; simp [find]
    · simp [find, h, ih, Ne.symm h]

theorem mem_put (k : K) (v : Val k) (l : List ((k : K) × Val k)) (j : K) :
    j ∈ (put k v l).map (·.1) ↔ j = k ∨ j ∈ l.map (·.1) := by
  induction l with
  | nil => simp [put]
  | cons a rest ih =>
    obtain ⟨i, w⟩ := a
    by_cases h : i = k
    · subst h; simp [put]
    · simp only [put, h, ite_false, List.map_cons, List.mem_cons, ih]
      exact or_left_comm

theorem once_put (k : K) (v : Val k) (l : List ((k : K) × Val k)) (h : (l.map (·.1)).Nodup) :
    ((put k v l).map (·.1)).Nodup := by
  induction l with
  | nil => simp [put]
  | cons a rest ih =>
    obtain ⟨i, w⟩ := a
    simp only [List.map_cons, List.nodup_cons] at h
    by_cases e : i = k
    · subst e; simpa [put] using h
    · simp only [put, e, ite_false, List.map_cons, List.nodup_cons, mem_put]
      exact ⟨fun m => h.1 (m.resolve_left id), ih h.2⟩

theorem find_put_self (k : K) (v : Val k) (l : List ((k : K) × Val k)) : find k (put k v l) = some v := by
  induction l with
  | nil => simp [put, find]
  | cons a rest ih =>
    obtain ⟨i, w⟩ := a
    by_cases e : i = k
    · subst e; simp [put, find]
    · simp [put, find, e, ih]

theorem find_put_ne {k j : K} (v : Val k) (l : List ((k : K) × Val k)) (h : k ≠ j) : find j (put k v l) = find j l := by
  induction l with
  | nil => simp [put, find, h]
  | cons a rest ih =>
    obtain ⟨i, w⟩ := a
    by_cases e : i = k
    · subst e; simp [put, find, h]
    · by_cases e' : i = j
      · subst e'; simp [put, find, e]
      · simp [put, find, e, e', ih]

theorem find_filter_ne {k j : K} (l : List ((k : K) × Val k)) (h : k ≠ j) : find j (l.filter (·.1 ≠ k)) = find j l := by
  induction l with
  | nil => rfl
  | cons a rest ih =>
    obtain ⟨i, w⟩ := a
    by_cases e : i = k
    · subst e; simpa [List.filter_cons, find, h] using ih
    · by_cases e' : i = j
      · subst e'; simp [find, e]
      · simpa [List.filter_cons, find, e, e'] using ih

/-! ### The map -/

/-- No key. -/
def empty : Fields K Val := ⟨[], List.nodup_nil⟩

/-- The value of `k`, or `none` when the key is absent. -/
def get? (f : Fields K Val) (k : K) : Option (Val k) := find k f.list

/-- `v` for `k`: a key that is there keeps its place, and a new one goes last. -/
def set (f : Fields K Val) (k : K) (v : Val k) : Fields K Val := ⟨put k v f.list, once_put k v f.list f.once⟩

/-- Without `k`. Setting it again puts it last. -/
def drop (k : K) (f : Fields K Val) : Fields K Val where
  list := f.list.filter (·.1 ≠ k)
  once := f.once.sublist (List.filter_sublist.map _)

@[simp] theorem get?_set_self (f : Fields K Val) (k : K) (v : Val k) : (f.set k v).get? k = some v :=
  find_put_self k v f.list

@[simp] theorem get?_set_ne (f : Fields K Val) {k j : K} (v : Val k) (h : k ≠ j) : (f.set k v).get? j = f.get? j :=
  find_put_ne v f.list h

@[simp] theorem get?_drop_self (f : Fields K Val) (k : K) : (f.drop k).get? k = none := by
  rw [← Option.not_isSome_iff_eq_none, get?, isSome_find]
  simp [drop]

@[simp] theorem get?_drop_ne (f : Fields K Val) {k j : K} (h : k ≠ j) : (f.drop k).get? j = f.get? j :=
  find_filter_ne f.list h

/-! ### Under other keys -/

section
variable {J : Type} {Wal : J → Type} (to : K → Option J) (val : ∀ k j, to k = some j → Val k = Wal j)

/-- A pair under its other key, or `none` where `to` gives none. -/
def rename (pair : (k : K) × Val k) : Option ((j : J) × Wal j) :=
  match h : to pair.1 with
  | some j => some ⟨j, cast (val pair.1 j h) pair.2⟩
  | none => none

omit [DecidableEq K] in
theorem rename_some {k : K} {j : J} (h : to k = some j) (v : Val k) :
    rename to val ⟨k, v⟩ = some ⟨j, cast (val k j h) v⟩ := by
  unfold rename
  split
  next m e => cases Option.some.inj (h.symm.trans e); rfl
  next e => cases h.symm.trans e

omit [DecidableEq K] in
theorem rename_none {k : K} (h : to k = none) (v : Val k) : rename to val ⟨k, v⟩ = none := by
  unfold rename
  split
  next m e => cases h.symm.trans e
  next => rfl

variable (one : ∀ a b j, to a = some j → to b = some j → a = b)
include one

omit [DecidableEq K] in
theorem mem_rename {k : K} {j : J} (h : to k = some j) (l : List ((k : K) × Val k)) :
    j ∈ (l.filterMap (rename to val)).map (·.1) ↔ k ∈ l.map (·.1) := by
  induction l with
  | nil => simp
  | cons a rest ih =>
    obtain ⟨i, v⟩ := a
    cases e : to i with
    | none =>
      have : k ≠ i := by rintro rfl; simp [h] at e
      simp only [List.filterMap_cons, rename_none to val e, ih, List.map_cons, List.mem_cons, this, false_or]
    | some m =>
      have : j = m ↔ k = i :=
        ⟨fun hj => one k i j h (hj ▸ e), fun hk => Option.some.inj (h.symm.trans (hk ▸ e))⟩
      simp only [List.filterMap_cons, rename_some to val e, ih, List.map_cons, List.mem_cons, this]

variable [DecidableEq J]

/-- The same values in the same order under the keys `to` gives, without the ones it gives none for. -/
def mapKeys (f : Fields K Val) : Fields J Wal where
  list := f.list.filterMap (rename to val)
  once := by
    obtain ⟨l, h⟩ := f
    simp only
    induction l with
    | nil => simp
    | cons a rest ih =>
      obtain ⟨i, v⟩ := a
      simp only [List.map_cons, List.nodup_cons] at h
      cases e : to i with
      | none => simpa only [List.filterMap_cons, rename_none to val e] using ih h.2
      | some m =>
        simp only [List.filterMap_cons, rename_some to val e, List.map_cons, List.nodup_cons]
        exact ⟨fun hm => h.1 ((mem_rename to val one e rest).mp hm), ih h.2⟩

theorem get?_mapKeys (f : Fields K Val) {k : K} {j : J} (h : to k = some j) :
    (f.mapKeys to val one).get? j = (f.get? k).map (cast (val k j h)) := by
  obtain ⟨l, once⟩ := f
  simp only [get?, mapKeys]
  clear once
  induction l with
  | nil => rfl
  | cons a rest ih =>
    obtain ⟨i, v⟩ := a
    by_cases hi : i = k
    · subst hi
      simp [rename_some to val h, find]
    · cases e : to i with
      | none => simp only [List.filterMap_cons, rename_none to val e, find, hi, dite_false, ih]
      | some m =>
        have : m ≠ j := fun hm => hi (one i k j (hm ▸ e) h)
        simp only [List.filterMap_cons, rename_some to val e, find, hi, this, dite_false, ih]

end

/-! ### Comparing -/

/-- Whether two lists hold the same pairs in the same order. -/
def sameList [∀ k, BEq (Val k)] : List ((k : K) × Val k) → List ((k : K) × Val k) → Bool
  | [], [] => true
  | ⟨a, v⟩ :: as, ⟨b, w⟩ :: bs => (if h : a = b then h ▸ v == w else false) && sameList as bs
  | _, _ => false

/-- The same pairs in the same order: such maps are written alike. -/
instance [∀ k, BEq (Val k)] : BEq (Fields K Val) := ⟨fun f g => sameList f.list g.list⟩

/-- Whether two maps hold the same keys, in any order, with values that `same` finds equal, as Python
compares two dicts. -/
def sameAs (same : (k : K) → Val k → Val k → Bool) (f g : Fields K Val) : Bool :=
  f.list.length == g.list.length && f.list.all fun ⟨k, v⟩ => (g.get? k).any (same k v)

end Fields

/-! ### Names -/

/-- A finite set of keys, or of other words, and the name each has in the files. -/
class Named (K : Type) where
  all : List K
  complete : ∀ k, k ∈ all
  name : K → String

/-- The key with a name, or `none` for a name that no key has. -/
def Named.ofName? {K : Type} [Named K] (name : String) : Option K := all.find? (Named.name · == name)

namespace Fields

variable {K : Type} [DecidableEq K] [Named K] {Val : K → Type} {W : Type}

/-- The map as pairs of a name and what `write` makes of the value. -/
def toPairs (write : (k : K) → Val k → W) (f : Fields K Val) : Array (String × W) :=
  (f.list.map fun ⟨k, v⟩ => (Named.name k, write k v)).toArray

/-- The map that pairs spell, or `none` for a name that is no key, a value that `read` refuses, or a key
given twice. -/
def ofPairs? (read : (k : K) → W → Option (Val k)) (pairs : Array (String × W)) : Option (Fields K Val) := do
  let list ← pairs.toList.mapM fun (name, w) => do
    let k ← Named.ofName? name
    let v ← read k w
    return (⟨k, v⟩ : (k : K) × Val k)
  if h : (list.map (·.1)).Nodup then some ⟨list, h⟩ else none

/-- What was written is read back the same, in the same order. -/
theorem ofPairs?_toPairs (write : (k : K) → Val k → W) (read : (k : K) → W → Option (Val k))
    (names : ∀ k : K, Named.ofName? (Named.name k) = some k) (back : ∀ k v, read k (write k v) = some v)
    (f : Fields K Val) : ofPairs? read (f.toPairs write) = some f := by
  obtain ⟨l, once⟩ := f
  suffices (l.map fun ⟨k, v⟩ => (Named.name k, write k v)).mapM (fun (name, w) => do
      let k ← Named.ofName? name
      let v ← read k w
      return (⟨k, v⟩ : (k : K) × Val k)) = some l by
    simp only [ofPairs?, toPairs, this]
    simp [once]
  clear once
  induction l with
  | nil => rfl
  | cons a rest ih =>
    obtain ⟨k, v⟩ := a
    simp only [List.map_cons, List.mapM_cons, names, back, Option.bind_eq_bind, Option.bind_some, Option.pure_def] at ih ⊢
    rw [ih]; rfl

end Fields

end News.Items

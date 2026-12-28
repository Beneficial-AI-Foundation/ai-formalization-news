/-
Texts as Python holds them (D59, D65). Python's `json` reads `"\ud800"` as a text that holds half of
a surrogate pair. No Lean `String` can hold one, and no UTF-8 can write it, so a text from a reply is
a `Decoded` until a function that escapes such a half has made a `String` of it.

A rule for such texts is written once, on their code points, and `onPoints` applies it to a `String`
or to a `Decoded`.
-/
namespace News.Json

/-- One half of a surrogate pair: a code point that is no character. -/
def isSurrogate (point : UInt32) : Bool := 0xD800 ≤ point && point ≤ 0xDFFF

/-- The character of a code point that is no surrogate. (For a surrogate or a number past U+10FFFF,
which has none, it gives U+0000.) -/
def charOf (point : UInt32) : Char := Char.ofNat point.toNat

/-- A decoded text: `text` when it holds only characters, `units` (its code points, each surrogate one
of its own) when it holds a surrogate. `Decoded.ofUnits` chooses, so two texts are equal exactly when
their forms are, as Python compares them (`"a"` and `"\u0061"` are one key).

A high surrogate can stand right before a low one: `"\ud83d<b></b>\ude00"` without its tags is a text
of two code points, which Python never joins to the one character of that pair. -/
inductive Decoded where
  | text (s : String)
  | units (u : Array UInt32)
  deriving BEq, Hashable, Inhabited

/-- A `String` is a decoded text. -/
instance : Coe String Decoded := ⟨.text⟩

/-- The code points of a `String`. -/
def _root_.String.points (s : String) : List UInt32 := s.toList.map Char.val

/-- The `String` of code points without a surrogate. -/
def ofPoints (points : List UInt32) : String := points.foldl (fun s point => s.push (charOf point)) ""

/-- The code points of a text. A `units` made by hand need not hold a surrogate: what reads the code
points does not rest on the form. -/
def Decoded.points : Decoded → List UInt32
  | .text s => s.points
  | .units u => u.toList

/-- The text of code points: `text` exactly when none of them is a surrogate. -/
def Decoded.ofUnits (units : Array UInt32) : Decoded :=
  if units.any isSurrogate then .units units else .text (ofPoints units.toList)

/-- Whether a text holds a surrogate, and so cannot be written as UTF-8. -/
def Decoded.hasSurrogate : Decoded → Bool
  | .text _ => false
  | .units u => u.any isSurrogate

/-- `rule` applied to a `String`'s code points. The rule adds no surrogate. -/
def _root_.String.onPoints (rule : List UInt32 → List UInt32) (s : String) : String := ofPoints (rule s.points)

/-- `rule` applied to a text's code points. A text whose surrogates it takes away becomes a `text`. -/
def Decoded.onPoints (rule : List UInt32 → List UInt32) (text : Decoded) : Decoded :=
  .ofUnits (rule text.points).toArray

/-- Whether `a` comes before `b` or is equal to it, by the first code point in which they differ, as
Python orders texts. -/
def pointsLe : (a b : List UInt32) → Bool
  | [], _ => true
  | _ :: _, [] => false
  | a :: as, b :: bs => if a == b then pointsLe as bs else a < b

/-- Python's order of texts, `a <= b`: by code point, a surrogate by its own number. So U+D800 comes
before U+E000, and that before U+10000, whose surrogate pair would come first. -/
def Decoded.le (a b : Decoded) : Bool := pointsLe a.points b.points

end News.Json

/-
What a function of the driver is made of (D56, D59): its name, its adapter from a call's arguments to
a result, an error kind or a fault, and the skips the harness may make. Each topic's functions are in a
file of their own beside this one, such as `Links.lean`; `Registry.lean` joins them (D66).
-/
import News.Json.Raw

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

end News.Eval

/-
A JSON value whose texts are `String`s and whose numbers are whole numbers or doubles (D59): what a
policy (`News.Json.Policy`) makes of what the reader gives, and what the writers take. It stands apart
from `Raw`, whose module holds more than total definitions, so that a strict module can use it (D68).
-/
namespace News.Json

/-- A JSON value after a policy: texts are `String`s and numbers are whole numbers or doubles.
`obj` keeps its pairs in the order given. -/
inductive Value where
  | null
  | bool (b : Bool)
  | int (n : Int)
  | float (x : Float)
  | str (s : String)
  | arr (items : Array Value)
  | obj (fields : Array (String × Value))
  deriving Inhabited

end News.Json

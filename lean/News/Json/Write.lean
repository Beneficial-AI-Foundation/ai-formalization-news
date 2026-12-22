/-
The driver's line writer (D56, D59): one value as Python writes an `events.jsonl` line (D55),
`json.dumps(value, ensure_ascii=True, allow_nan=False)`.

- Keys keep their order.
- `", "` separates items and `": "` a key from its value.
- In a text, `"` and `\` are escaped, as are `\b`, `\f`, `\n`, `\r` and `\t`; every other character
  outside space to `~` is `\u` and four lower-case hex digits (so U+007F is `\u007f`), and one
  outside the Basic Multilingual Plane a surrogate pair of them. `/` stays as it is.
- Whole numbers in decimal. A double is Python's shortest round-trip form, which this build does not
  write yet (phase 1b): `line` answers `float` for it, and the driver stops as at a fault.

The output is pure ASCII.
-/
import News.Json.Raw

namespace News.Json

/-- Why the writer could not write a value. -/
inductive WriteProblem where
  /-- A double: Python's `repr` arrives in phase 1b. -/
  | float
  deriving Repr, BEq

private def hexDigit (n : Nat) : Char :=
  if n < 10 then Char.ofNat (48 + n) else Char.ofNat (87 + n)

private def pushHex4 (out : String) (u : Nat) : String :=
  out ++ "\\u" |>.push (hexDigit ((u >>> 12) % 16)) |>.push (hexDigit ((u >>> 8) % 16))
    |>.push (hexDigit ((u >>> 4) % 16)) |>.push (hexDigit (u % 16))

/-- `s` quoted as `json.dumps` with `ensure_ascii=True` quotes it, appended to `out`. -/
def pushQuoted (out : String) (s : String) : String :=
  let body := s.foldl (init := out.push '"') fun acc c =>
    match c with
    | '"' => acc ++ "\\\""
    | '\\' => acc ++ "\\\\"
    | '\n' => acc ++ "\\n"
    | '\r' => acc ++ "\\r"
    | '\t' => acc ++ "\\t"
    | '\x08' => acc ++ "\\b"
    | '\x0c' => acc ++ "\\f"
    | c =>
      let v := c.toNat
      if 0x20 ≤ v && v ≤ 0x7E then acc.push c
      else if v < 0x10000 then pushHex4 acc v
      else
        let w := v - 0x10000
        pushHex4 (pushHex4 acc (0xD800 + (w >>> 10))) (0xDC00 + (w % 1024))
  body.push '"'

/-- `v` written after `out`. -/
partial def pushValue (out : String) (v : Value) : Except WriteProblem String :=
  match v with
  | .null => pure (out ++ "null")
  | .bool true => pure (out ++ "true")
  | .bool false => pure (out ++ "false")
  | .int n => pure (out ++ toString n)
  | .float _ => throw .float
  | .str s => pure (pushQuoted out s)
  | .arr xs => do
    let mut acc := out.push '['
    for h : n in [0:xs.size] do
      if n > 0 then acc := acc ++ ", "
      acc ← pushValue acc xs[n]
    pure (acc.push ']')
  | .obj fs => do
    let mut acc := out.push '{'
    for h : n in [0:fs.size] do
      if n > 0 then acc := acc ++ ", "
      acc := pushQuoted acc fs[n].1 ++ ": "
      acc ← pushValue acc fs[n].2
    pure (acc.push '}')

/-- One answer line, without its `\n`. -/
def line (v : Value) : Except WriteProblem String := pushValue "" v

end News.Json

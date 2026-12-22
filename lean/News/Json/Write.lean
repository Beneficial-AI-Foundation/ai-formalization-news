/-
The three JSON writers (D56, D59, D61; plan for phase 1, S3), each byte for byte as Python's
`json.dumps` with the settings Python's code gives it:

- `line`, the driver's answer lines, written as `events.jsonl` lines are (D55): `ensure_ascii=True,
  allow_nan=False`, on one line, with no `\n` at its end;
- `dumpJson`, the data files (`dump_json` in `news/store.py`): `ensure_ascii=False, indent=1`, and a
  final `\n`;
- `cacheJson`, `http_cache.json` (the write in `news/run.py`): `indent=1, sort_keys=True`, and a final
  `\n`.

What they share:
- In a text, `"` and `\` are escaped, as are `\b`, `\f`, `\n`, `\r` and `\t`; every other character
  below a space is `\u` and four lower-case hex digits. With `ensure_ascii`, so is every character
  after `~` (U+007F is `\u007f`), one outside the Basic Multilingual Plane as a surrogate pair;
  without it, all of those stay as they are (U+007F and U+2028 too). `/` is never escaped.
- `": "` separates a key from its value. On one line, `", "` separates items. With `indent=1`, each
  item is on a line of its own, one space deeper than its container, and an empty array or object
  is `[]` or `{}`.
- Whole numbers are in decimal, and a double is Python's `repr` (`Float.pyRepr`). A double that is
  not finite is `NaN`, `Infinity` or `-Infinity`, except in a `line`, which refuses it, where Python
  raises.
- Keys keep their order, except with `sort_keys`: by code point, at every depth.
-/
import News.Json.Raw
import News.Json.Float

namespace News.Json

/-- Why the line writer could not write a value. -/
inductive WriteProblem where
  /-- A double that is not finite, which Python refuses with `allow_nan=False`. -/
  | notFinite
  deriving Repr, BEq

private def hexDigit (n : Nat) : Char :=
  if n < 10 then Char.ofNat (48 + n) else Char.ofNat (87 + n)

private def pushHex4 (out : String) (u : Nat) : String :=
  out ++ "\\u" |>.push (hexDigit ((u >>> 12) % 16)) |>.push (hexDigit ((u >>> 8) % 16))
    |>.push (hexDigit ((u >>> 4) % 16)) |>.push (hexDigit (u % 16))

/-- `s` quoted as `json.dumps` quotes it, with `ensure_ascii` as `ascii` says, appended to `out`. -/
def pushQuoted (ascii : Bool) (out : String) (s : String) : String :=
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
      if 0x20 ≤ v && (v ≤ 0x7E || !ascii) then acc.push c
      else if v < 0x10000 then pushHex4 acc v
      else
        let w := v - 0x10000
        pushHex4 (pushHex4 acc (0xD800 + (w >>> 10))) (0xDC00 + (w % 1024))
  body.push '"'

/-- A double as `json.dumps` writes it: `repr`, but for the three that are not finite. -/
private def double (x : Float) : String :=
  match x.pyRepr with
  | "nan" => "NaN"
  | "inf" => "Infinity"
  | "-inf" => "-Infinity"
  | s => s

/-- The settings of `json.dumps` in which the three writers differ. -/
structure Style where
  /-- `ensure_ascii`. -/
  ascii : Bool
  /-- `indent=1`, or everything on one line. -/
  indent : Bool
  /-- `sort_keys`. -/
  sortKeys : Bool

/-- What stands before item `n` of a container `depth` deep, and with `indent` also before its
closing bracket (`n = 0`, one level up). -/
private def pushBreak (style : Style) (depth n : Nat) (out : String) : String :=
  if style.indent then ((if n > 0 then out.push ',' else out).push '\n').pushn ' ' depth
  else if n > 0 then out ++ ", " else out

/-- `v`, inside containers `depth` deep, written after `out`. -/
partial def pushValue (style : Style) (depth : Nat) (out : String) (v : Value) : String :=
  match v with
  | .null => out ++ "null"
  | .bool true => out ++ "true"
  | .bool false => out ++ "false"
  | .int n => out ++ toString n
  | .float x => out ++ double x
  | .str s => pushQuoted style.ascii out s
  | .arr xs => if xs.isEmpty then out ++ "[]" else Id.run do
    let mut acc := out.push '['
    for h : n in [0:xs.size] do
      acc := pushValue style (depth + 1) (pushBreak style (depth + 1) n acc) xs[n]
    return (pushBreak style depth 0 acc).push ']'
  | .obj fs => if fs.isEmpty then out ++ "{}" else Id.run do
    let fs := if style.sortKeys then fs.mergeSort fun a b => a.1 ≤ b.1 else fs
    let mut acc := out.push '{'
    for h : n in [0:fs.size] do
      acc := pushQuoted style.ascii (pushBreak style (depth + 1) n acc) fs[n].1 ++ ": "
      acc := pushValue style (depth + 1) acc fs[n].2
    return (pushBreak style depth 0 acc).push '}'

/-- Whether every double in `v` is finite. -/
private partial def allFinite : Value → Bool
  | .float x => x.isFinite
  | .arr xs => xs.all allFinite
  | .obj fs => fs.all fun (_, v) => allFinite v
  | _ => true

/-- One answer line, without its `\n`; refused when it holds a double that is not finite. -/
def line (v : Value) : Except WriteProblem String :=
  if allFinite v then .ok (pushValue { ascii := true, indent := false, sortKeys := false } 0 "" v)
  else .error .notFinite

/-- `v` as a data file, as Python's `dump_json` writes it. -/
def dumpJson (v : Value) : String :=
  (pushValue { ascii := false, indent := true, sortKeys := false } 0 "" v).push '\n'

/-- `v` as `http_cache.json`, as `news/run.py` writes it. -/
def cacheJson (v : Value) : String :=
  (pushValue { ascii := true, indent := true, sortKeys := true } 0 "" v).push '\n'

end News.Json

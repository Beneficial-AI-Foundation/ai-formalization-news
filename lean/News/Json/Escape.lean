/-
The escapes of Python's `json.dumps` in a text, one code point at a time (D61, D65): what the JSON
writers (`News.Json.Write`) and the functions that quote a text in a warning (`News.Text.Quote`) share.
-/
import News.Json.Decoded

namespace News.Json

private def hexDigit (n : Nat) : Char :=
  if n < 10 then Char.ofNat (48 + n) else Char.ofNat (87 + n)

/-- `\u` and the four lower-case hex digits of `u`, after `out`. -/
def pushHex4 (out : String) (u : Nat) : String :=
  out ++ "\\u" |>.push (hexDigit ((u >>> 12) % 16)) |>.push (hexDigit ((u >>> 8) % 16))
    |>.push (hexDigit ((u >>> 4) % 16)) |>.push (hexDigit (u % 16))

/-- One code point as `json.dumps` writes it in a text, with `ensure_ascii` as `ascii` says, after
`out`. With `ensure_ascii`, a character past U+FFFF is the two escapes of its surrogate pair, and a
lone surrogate one escape. (Without it Python writes a surrogate as it is, which no `String` holds, so
only characters are given to this function then.) -/
def pushEscaped (ascii : Bool) (out : String) (point : UInt32) : String :=
  match point with
  | 0x22 => out ++ "\\\""
  | 0x5C => out ++ "\\\\"
  | 0x0A => out ++ "\\n"
  | 0x0D => out ++ "\\r"
  | 0x09 => out ++ "\\t"
  | 0x08 => out ++ "\\b"
  | 0x0C => out ++ "\\f"
  | _ =>
    if 0x20 ≤ point && (point ≤ 0x7E || !ascii) then out.push (charOf point)
    else
      let v := point.toNat
      if v < 0x10000 then pushHex4 out v
      else
        let w := v - 0x10000
        pushHex4 (pushHex4 out (0xD800 + (w >>> 10))) (0xDC00 + (w % 1024))

/-- `s` quoted as `json.dumps` quotes it, with `ensure_ascii` as `ascii` says, appended to `out`. -/
def pushQuoted (ascii : Bool) (out : String) (s : String) : String :=
  (s.foldl (fun out c => pushEscaped ascii out c.val) (out.push '"')).push '"'

end News.Json

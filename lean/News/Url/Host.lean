/-
The checks Python 3.12's `urlsplit` makes on a network location, the part of a link between `//` and
the next `/`, `?` or `#` (D64): what its brackets may hold, by the rules of the standard library's
`ipaddress`, and which characters outside ASCII it may have.
-/
import News.Text.Partition
import News.Unicode
import News.Url.Percent

namespace News.Url

open News.Text (partition afterLast)

/-- A hex digit in either case. -/
def isHex (c : Char) : Bool := (hexValue? c).isSome

/-- The whole number ASCII digits spell. -/
def digitsValue (digits : List Char) : Nat := digits.foldl (fun n c => 10 * n + (c.toNat - '0'.toNat)) 0

/-! ### Addresses -/

/-- A part of an IPv4 address: one to three ASCII digits, at most 255, with no zero before others. (The
length comes first, so that no long number is built.) -/
def isOctet (part : List Char) : Bool :=
  !part.isEmpty && part.length ≤ 3 && part.all Char.isDigit && digitsValue part ≤ 255 &&
    (part.length == 1 || part.head? != some '0')

/-- An IPv4 address, as `ipaddress.IPv4Address` reads it. -/
def isIPv4 (text : List Char) : Bool :=
  let parts := text.splitOn '.'
  parts.length == 4 && parts.all isOctet

/-- One of the eight groups of an IPv6 address as it is written: one to four hex digits. -/
def isGroup (part : List Char) : Bool := !part.isEmpty && part.length ≤ 4 && part.all isHex

/-- How many groups `text` writes with a `:` between each two, or `none` when it is anything else. No
text writes no group. With `endsAddress` the last part may be an IPv4 address, which counts as two. -/
def countGroups (text : List Char) (endsAddress : Bool) : Option Nat :=
  if text.isEmpty then some 0 else
  let parts := text.splitOn ':'
  if parts.all isGroup then some parts.length
  else if endsAddress && parts.dropLast.all isGroup && (parts.getLast?.any isIPv4) then some (parts.length + 1)
  else none

/-- What comes before and after the first `::`; `before` is what was passed over, last first. -/
def atGap (before : List Char) : List Char → Option (List Char × List Char)
  | ':' :: ':' :: after => some (before.reverse, after)
  | c :: rest => atGap (c :: before) rest
  | [] => none

/-- An IPv6 address without a scope, as `ipaddress.IPv6Address` reads it: eight groups, or at most
seven around one `::`, which stands for at least one. A second `::`, and a `:` alone at either end,
leave a group empty, so they are refused with every other part that is no group. `ipaddress` has three
limits more, which no text that fits this passes: 3 to 9 parts between colons, counted in at most 10,
and 45 characters. -/
def isIPv6 (text : List Char) : Bool :=
  match atGap [] text with
  | none => countGroups text true == some 8
  | some (before, after) =>
    match countGroups before false, countGroups after true with
    | some a, some b => a + b ≤ 7
    | _, _ => false

/-- An IPv6 address, perhaps with a scope after a `%`: any text but an empty one or one with another
`%`. A `/` is refused anywhere, though no network location holds one. -/
def isScopedIPv6 (text : List Char) : Bool :=
  let (address, scope) := partition '%' text
  !text.contains '/' && isIPv6 address && scope.all fun s => !s.isEmpty && !s.contains '%'

/-- What follows the `v` in the form RFC 3986 keeps for later kinds of address: one or more hex digits,
a `.`, and at least one more character. A line feed is none of them, as `.` in Python's pattern takes
none, though `urlsplit` has dropped every one by then. -/
def isFutureAddress (afterV : List Char) : Bool :=
  match afterV.span isHex with
  | (_ :: _, '.' :: rest) => !rest.isEmpty && !rest.contains '\n'
  | _ => false

/-- What `urlsplit` takes as a host in brackets: a later kind of address if it starts with a small `v`,
else an IPv6 address. An IPv4 address is refused. -/
def isBracketedHost (host : List Char) : Bool :=
  match host with
  | 'v' :: rest => isFutureAddress rest
  | _ => isScopedIPv6 host

/-! ### The network location -/

/-- The host `urlsplit` checks in a network location that holds both brackets, or `none` where it
refuses the location at once. Only what follows the last `@` counts. With a `[` there, nothing may
come before it, and what follows its `]` must be nothing or start with `:`; without one, the text up
to the first `:` is checked as if it stood in brackets, so `https://u]@[::1/` passes. -/
def hostToCheck? (netloc : List Char) : Option (List Char) :=
  let place := afterLast '@' netloc
  match partition '[' place with
  | (_, none) => some (partition ':' place).1
  | (before, some inside) =>
    let (host, after) := partition ']' inside
    let startsPort := match after with
      | some (c :: _) => c == ':'
      | _ => true
    if before.isEmpty && startsPort then some host else none

/-- The brackets of a network location: neither kind, or both and a host that may stand in them. -/
def bracketsAllowed (netloc : List Char) : Bool :=
  match netloc.contains '[', netloc.contains ']' with
  | false, false => true
  | true, true => (hostToCheck? netloc).any isBracketedHost
  | _, _ => false

/-- Whether a network location holds no character that NFKC turns into one of `/ ? # @ :`, such as a
full-width colon. Python takes the location's own `@`, `:`, `#` and `?` out, normalises the rest, and
looks for the five in the result. Asking each character outside ASCII comes to the same: none of the
five is part of a canonical composition, so none appears or is lost between characters
(`link_goldens.py` checks this on every code point), and an ASCII `/` never gets here. -/
def charactersAllowed (netloc : List Char) : Bool :=
  netloc.all fun c => Unicode.isAscii c || !Unicode.nfkcHasDelimiter c

/-- Whether `urlsplit` takes the network location. -/
def netlocAllowed (netloc : List Char) : Bool := bracketsAllowed netloc && charactersAllowed netloc

end News.Url

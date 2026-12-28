/-
`urlsplit` and `urlunsplit` of Python 3.12's `urllib.parse`, and the host, port and user part of a
split link (D64). `urlsplit` gives `none` where Python raises `ValueError`.
-/
import News.Text.Partition
import News.Unicode
import News.Url.Host

namespace News.Url

open News.Text (partition afterLast)

/-- Python's `SplitResult`: a link in five parts, each empty when the link has none. -/
structure Split where
  scheme : String := ""
  netloc : String := ""
  path : String := ""
  query : String := ""
  fragment : String := ""
  deriving Repr, BEq, DecidableEq

/-! ### `urlsplit` -/

/-- A C0 control or a space, U+0000 to U+0020, which `urlsplit` strips from a link's start. No other
white space is, and nothing at the end. -/
def isC0OrSpace (c : Char) : Bool := c ≤ ' '

/-- A character `urlsplit` takes out wherever it stands: a tab, `\r` or `\n`. -/
def isTabOrBreak (c : Char) : Bool := c == '\t' || c == '\r' || c == '\n'

/-- The scheme given for a link that has none, as `urlsplit` cleans it: stripped at both ends. -/
def cleanScheme (scheme : String) : String :=
  let stripped := ((scheme.toList.dropWhile isC0OrSpace).reverse.dropWhile isC0OrSpace).reverse
  String.ofList (stripped.filter (!isTabOrBreak ·))

/-- The link's own scheme, in lower case, and what follows its `:`: the text before the first `:`, if
it starts with an ASCII letter and holds only ASCII letters, digits, `+`, `-` and `.`. -/
def splitScheme? (url : List Char) : Option (String × List Char) :=
  match partition ':' url with
  | (scheme, some rest) =>
    let allowed := scheme.all fun c => c.isAlphanum || c == '+' || c == '-' || c == '.'
    if scheme.head?.any Char.isAlpha && allowed then some (String.ofList (scheme.map Char.toLower), rest)
    else none
  | (_, none) => none

/-- The network location, from `//` to the next `/`, `?` or `#`, and what follows it. -/
def splitNetloc (rest : List Char) : List Char × List Char :=
  match rest with
  | '/' :: '/' :: rest => rest.span fun c => c != '/' && c != '?' && c != '#'
  | _ => ([], rest)

/-- `urlsplit(url, scheme)`. The fragment starts at the first `#`, and the query at the first `?`
before it. -/
def urlsplit (url : String) (scheme : String := "") : Option Split :=
  let url := (url.toList.dropWhile isC0OrSpace).filter (!isTabOrBreak ·)
  let (scheme, rest) := (splitScheme? url).getD (cleanScheme scheme, url)
  let (netloc, rest) := splitNetloc rest
  if !netlocAllowed netloc then none else
  let (rest, fragment) := partition '#' rest
  let (path, query) := partition '?' rest
  some {
    scheme
    netloc := String.ofList netloc
    path := String.ofList path
    query := String.ofList (query.getD [])
    fragment := String.ofList (fragment.getD []) }

/-! ### `urlunsplit` -/

/-- Python's `uses_netloc`: the schemes for which `urlunsplit` writes the `//` of an empty network
location. -/
def usesNetloc : List String :=
  ["", "ftp", "http", "gopher", "nntp", "telnet", "imap", "wais", "file", "mms", "https", "shttp",
    "snews", "prospero", "rtsp", "rtsps", "rtspu", "rsync", "svn", "svn+ssh", "sftp", "nfs", "git",
    "git+ssh", "ws", "wss", "itms-services"]

/-- The network location and path as `urlunsplit` writes them. A path gets a `/` before it if it has
none and there is a network location. Without one, `//` is still written before a path that starts
with `//`, which would else read as a location, and before an empty path or one that starts with `/`
under a scheme of `usesNetloc`. -/
def netlocAndPath (s : Split) : String :=
  if !s.netloc.isEmpty then
    "//" ++ s.netloc ++ (if s.path.isEmpty || s.path.startsWith "/" then "" else "/") ++ s.path
  else if s.path.startsWith "//" ||
      (!s.scheme.isEmpty && usesNetloc.contains s.scheme && (s.path.isEmpty || s.path.startsWith "/")) then
    "//" ++ s.path
  else s.path

/-- `urlunsplit(s)`: the parts as one link, each empty one left out with its mark. -/
def urlunsplit (s : Split) : String :=
  (if s.scheme.isEmpty then "" else s.scheme ++ ":") ++ netlocAndPath s ++
    (if s.query.isEmpty then "" else "?" ++ s.query) ++
    (if s.fragment.isEmpty then "" else "#" ++ s.fragment)

/-! ### The parts of a network location -/

/-- The host and the port's text, as Python takes them from what follows the last `@`: around the
first `:`, or, where there is a `[`, what the brackets hold and what follows the first `:` after
them. -/
def hostAndPort (netloc : String) : List Char × List Char :=
  let place := afterLast '@' netloc.toList
  match partition '[' place with
  | (_, none) =>
    let (host, port) := partition ':' place
    (host, port.getD [])
  | (_, some inside) =>
    let (host, after) := partition ']' inside
    (host, (partition ':' (after.getD [])).2.getD [])

/-- `.hostname`: `none` when it is empty, else in lower case (`str.lower`) up to its first `%`; a
scope, from there on, is kept as it is. -/
def Split.host (s : Split) : Option String :=
  let (host, _) := hostAndPort s.netloc
  if host.isEmpty then none else
  let (name, scope) := partition '%' host
  some (Unicode.lower (String.ofList name) ++ (scope.elim "" fun s => String.ofList ('%' :: s)))

/-- What `.port` gives. -/
inductive Port where
  /-- No port, or an empty one. -/
  | absent
  | number (n : Nat)
  /-- Python raises `ValueError`. -/
  | refused
  deriving Repr, BEq, DecidableEq

/-- Most digits Python turns into a whole number, unless it is told otherwise, zeros at the start
counted. -/
def mostDigits : Nat := 4300

/-- `.port`: a whole number from 0 to 65535, in ASCII digits. It may start with zeros. -/
def Split.port (s : Split) : Port :=
  let (_, port) := hostAndPort s.netloc
  if port.isEmpty then .absent
  else if !port.all Char.isDigit || port.length > mostDigits then .refused
  else
    let n := digitsValue port
    if n ≤ 65535 then .number n else .refused

/-- Whether the network location has a user part, however empty: an `@`. -/
def Split.hasUserPart (s : Split) : Bool := s.netloc.contains '@'

end News.Url

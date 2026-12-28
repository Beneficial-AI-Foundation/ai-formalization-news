/-
`urljoin` of Python 3.12's `urllib.parse`: what a link on a page leads to (D64).
-/
import News.Url.Split

namespace News.Url

open News.Text (partition)

/-- Python's `uses_relative`: the schemes a relative link can be joined under. Python's `urljoin` then
asks whether the scheme is in `uses_netloc` too; each of these is, so that is not asked here
(`link_goldens.py` checks that it stays so). -/
def usesRelative : List String :=
  ["", "ftp", "http", "gopher", "nntp", "imap", "wais", "file", "https", "shttp", "mms", "prospero",
    "rtsp", "rtsps", "rtspu", "sftp", "svn", "svn+ssh", "ws", "wss"]

/-- Python's `uses_params`: the schemes whose last path segment may have parameters after a `;`. -/
def usesParams : List String :=
  ["", "ftp", "hdl", "prospero", "http", "imap", "https", "shttp", "rtsp", "rtsps", "rtspu", "sip",
    "sips", "mms", "sftp", "tel"]

/-- Python's `ParseResult`: a split link whose path has lost its parameters, and the parameters. -/
structure Parsed extends Split where
  params : String := ""
  deriving Repr, BEq

/-- `urlparse(url, scheme)`: `urlsplit`, and the parameters, what follows the first `;` of the path's
last segment, under a scheme of `usesParams`. -/
def urlparse (url : String) (scheme : String := "") : Option Parsed :=
  (urlsplit url scheme).map fun s =>
    if !usesParams.contains s.scheme then { toSplit := s } else
    let (last, folder) := s.path.toList.reverse.span (· != '/')  -- both backwards
    let (segment, params) := partition ';' last.reverse
    { s with path := String.ofList (folder.reverse ++ segment), params := String.ofList (params.getD []) }

/-- `urlunparse(p)`: `urlunsplit`, with the parameters, if any, written back after the path. -/
def urlunparse (p : Parsed) : String :=
  urlunsplit { p.toSplit with path := if p.params.isEmpty then p.path else p.path ++ ";" ++ p.params }

/-- The segments that `path`, on a page whose path is `base`, goes through. A path from the root
stands alone. Any other follows the base's folder, the base up to its last `/`, and then empty
segments between the first and the last are left out. -/
def joinedSegments (base path : List Char) : List (List Char) :=
  if path.head? == some '/' then path.splitOn '/' else
  let folder := base.splitOn '/'
  let folder := if folder.getLast? == some [] then folder else folder.dropLast
  match folder ++ path.splitOn '/' with
  | first :: rest => first :: (rest.dropLast.filter (!·.isEmpty) ++ rest.getLast?.toList)
  | [] => []

/-- The segments that are left once `.` and `..` are followed, last first: `.` is dropped, and `..`
takes away the segment before it, or nothing when none is left. -/
def followed (segments : List (List Char)) : List (List Char) :=
  segments.foldl (init := []) fun out segment =>
    if segment == ['.', '.'] then out.tail else if segment == ['.'] then out else segment :: out

/-- The path a relative `path` leads to from `base`. A `.` or `..` at the end leaves a folder, so a
`/`, and no path at all is `/`. -/
def joinPaths (base path : String) : String :=
  let segments := joinedSegments base.toList path.toList
  let last := segments.getLast?
  let left := followed segments
  let left := if last == some ['.'] || last == some ['.', '.'] then [] :: left else left
  let path := ['/'].intercalate left.reverse
  if path.isEmpty then "/" else String.ofList path

/-- `urljoin(base, url)`, or `none` where Python raises `ValueError` as it reads either link. An empty
`base` gives `url` and an empty `url` gives `base`, both unread; so does, once both are read, a `url`
under another scheme, or one no relative link is joined under. A `url` with a host of its own keeps
all its parts, and one with no path and no parameters takes the base's, and the base's query if it
has none. -/
def urljoin (base url : String) : Option String := do
  if base.isEmpty then return url
  if url.isEmpty then return base
  let b ← urlparse base
  let u ← urlparse url b.scheme
  if u.scheme != b.scheme || !usesRelative.contains u.scheme then return url
  if !u.netloc.isEmpty then return urlunparse u
  if u.path.isEmpty && u.params.isEmpty then
    let query := if u.query.isEmpty then b.query else u.query
    return urlunparse { b with query, fragment := u.fragment }
  return urlunparse { u with netloc := b.netloc, path := joinPaths b.path u.path }

end News.Url

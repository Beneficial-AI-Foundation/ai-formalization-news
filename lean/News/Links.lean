/-
Links and item ids (`news/dedup.py`; D64): `normalize_url`, by which two spellings of one link are
one link, and `make_id` and `link_id`, the ids items are stored and marked seen under. Each gives
`none` where Python raises `ValueError`: the link is a bad one.
-/
import News.Hash.Sha1
import News.Unicode
import News.Url.Percent
import News.Url.Split

namespace News.Links

open News.Url News.Unicode

/-- `text.strip()`. -/
def stripped (text : String) : String := String.ofList (strip text.toList)

/-! ### The host -/

/-- A host, backwards, without `:80` at its end, however often it is there. -/
def dropPort80 : List Char → List Char
  | '0' :: '8' :: ':' :: host => dropPort80 host
  | host => host

/-- A host, backwards, without `:443` at its end, however often it is there. -/
def dropPort443 : List Char → List Char
  | '3' :: '4' :: '4' :: ':' :: host => dropPort443 host
  | host => host

/-- `host` without the port its scheme uses anyway. -/
def withoutDefaultPort (scheme host : String) : String :=
  if scheme == "http" then String.ofList (dropPort80 host.toList.reverse).reverse
  else if scheme == "https" then String.ofList (dropPort443 host.toList.reverse).reverse
  else host

/-- A link's scheme, `https` when it has none. -/
def schemeOf (p : Split) : String := if p.scheme.isEmpty then "https" else p.scheme

/-- A link's network location in lower case, without its scheme's default port. -/
def hostOf (p : Split) : String := withoutDefaultPort (schemeOf p) (lower p.netloc)

/-! ### Papers -/

/-- An arXiv id since 2007 at the start of a text, `\d{4}\.\d{4,5}`, and what follows it. As in
Python's pattern, a digit is a decimal digit of any script. A longer run of digits is no id: nothing
that may follow one starts with a digit. -/
def newPaper? (text : List Char) : Option (List Char × List Char) :=
  match text.span isDecimal with
  | (month, '.' :: rest) =>
    let (number, rest) := rest.span isDecimal
    if month.length == 4 && (number.length == 4 || number.length == 5) then some (month ++ '.' :: number, rest)
    else none
  | _ => none

/-- A subject class at the start of a text, `\.[A-Z]{2}` or nothing, and what follows it. -/
def subject (text : List Char) : List Char × List Char :=
  match text with
  | '.' :: a :: b :: rest => if a.isUpper && b.isUpper then (['.', a, b], rest) else ([], text)
  | _ => ([], text)

/-- An older arXiv id at the start of a text, `[a-z][a-z\-]*(\.[A-Z]{2})?/\d{7}`, and what follows
it: `hep-th/9901001`, `math.AG/0601001`. The letters are ASCII. -/
def oldPaper? (text : List Char) : Option (List Char × List Char) :=
  let (archive, rest) := text.span fun c => c.isLower || c == '-'
  let (subject, rest) := subject rest
  match rest with
  | '/' :: rest =>
    let (number, rest) := rest.span isDecimal
    if archive.head?.any Char.isLower && number.length == 7 then
      some (archive ++ subject ++ '/' :: number, rest)
    else none
  | _ => none

/-- A text without the version at its start, `v\d+`, if it has one. -/
def dropVersion (text : List Char) : List Char :=
  match text with
  | 'v' :: d :: rest => if isDecimal d then rest.dropWhile isDecimal else text
  | _ => text

/-- The paper an arXiv path names: `/abs/`, `/pdf/` or `/html/`, an id, and at most a version, `.pdf`
and a `/`, in that order. -/
def arxivPaper? (path : List Char) : Option (List Char) :=
  let starts := ["/abs/".toList, "/pdf/".toList, "/html/".toList]
  let ends := [[], ['/'], ".pdf".toList, ".pdf/".toList]
  match (starts.findSome? (·.isPrefixOf? path)).bind fun text => newPaper? text <|> oldPaper? text with
  | some (id, rest) => if ends.contains (dropVersion rest) then some id else none
  | none => none

/-- The paper a Hugging Face path names: `/papers/`, an id since 2007, and at most a `/`. -/
def huggingFacePaper? (path : List Char) : Option (List Char) :=
  match ("/papers/".toList.isPrefixOf? path).bind newPaper? with
  | some (id, rest) => if rest.isEmpty || rest == ['/'] then some id else none
  | none => none

/-- The arXiv id of the paper a split link leads to, without its version. -/
def paperOf? (p : Split) : Option String :=
  let host := hostOf p
  if ["arxiv.org", "www.arxiv.org", "export.arxiv.org"].contains host then
    (arxivPaper? p.path.toList).map String.ofList
  else if ["huggingface.co", "www.huggingface.co"].contains host then
    (huggingFacePaper? p.path.toList).map String.ofList
  else none

/-- `arxiv_id_from_url`: the id, `some none` for a link that leads to no paper, and `none` for a link
`urlsplit` refuses. -/
def arxivId? (url : String) : Option (Option String) := (urlsplit (stripped url)).map paperOf?

/-! ### Zulip messages -/

/-- Whether a link keeps its fragment: Zulip names the message there (`#narrow/...`). -/
def keepsFragment (host fragment : String) : Bool :=
  host.endsWith ".zulipchat.com" && fragment.startsWith "narrow/"

/-- The message a fragment names, `narrow/.*/near/(\d+)$`: the decimal digits, of any script, at its
end. The slash after `narrow` and the one before `near` are two, so `narrow/near/5` names none. -/
def messageOf? (fragment : List Char) : Option (List Char) :=
  match "narrow/".toList.isPrefixOf? fragment with
  | none => none
  | some rest =>
    let (number, before) := rest.reverse.span isDecimal  -- both backwards
    if !number.isEmpty && "/near/".toList.reverse.isPrefixOf before then some number.reverse else none

/-- `zulip_message`: `HOST/NUMBER` for a link that points at a message, `some none` for any other, and
`none` for a link `urlsplit` refuses. -/
def zulipMessage? (url : String) : Option (Option String) :=
  (urlsplit (stripped url)).map fun p =>
    let host := lower p.netloc
    if keepsFragment host p.fragment then
      (messageOf? p.fragment.toList).map fun number => host ++ "/" ++ String.ofList number
    else none

/-! ### Links and ids -/

/-- The one link of a paper. -/
def paperLink (id : String) : String := "https://arxiv.org/abs/" ++ id

/-- A query without its `utm_` parameters, in any case, written again: what `parse_qsl` reads is
written by `urlencode`, so a key alone gets a `=` and a space is `+`. -/
def cleanQuery (query : String) : String :=
  urlencode ((parseQsl query).filter fun (key, _) => !(lower key).startsWith "utm_")

/-- A path without the run of slashes and white space at its end; `/` when nothing is left. -/
def cleanPath (path : String) : String :=
  let left := (path.toList.reverse.dropWhile fun c => c == '/' || isSpace c).reverse
  if left.isEmpty then "/" else String.ofList left

/-- `normalize_url`: scheme and host in lower case, no default port, no `utm_` parameter, no slash at
the end, no fragment but a Zulip message's, and one link for every spelling of a paper's. Refused are
a link `urlsplit` refuses, one without a host, and one that `urlsplit` refuses once it is written
again: `https://u]@[::443/` becomes `https://u]@[:/`. -/
def normalizeUrl (url : String) : Option String := do
  let p ← urlsplit (stripped url)
  -- Python looks for a paper here already. It saves work alone: the look below would find the same.
  if let some id := paperOf? p then return paperLink id
  let host := hostOf p
  if host.isEmpty then none
  let out := urlunsplit {
    scheme := schemeOf p
    netloc := host
    path := cleanPath p.path
    query := cleanQuery p.query
    fragment := if keepsFragment host p.fragment then p.fragment else "" }
  -- A paper's link that shows only now, such as `.../abs/2401.12345//`.
  if let some id ← arxivId? out then return paperLink id
  return out

/-- `link_id`: `u:` and the first 16 hex digits of the SHA-1 of the link normalised. -/
def linkId (url : String) : Option String :=
  (normalizeUrl url).map fun link => "u:" ++ ((Sha1.hex link.toUTF8).take 16).toString

/-- `make_id`: `arxiv:ID` for a paper, `zulip:HOST/NUMBER` for a Zulip message, so that a topic renamed
or moved keeps its id, and `link_id` for any other link. The link is normalised first, and `linkId`
normalises it once more, which changes nothing. -/
def makeId (url : String) : Option String := do
  let link ← normalizeUrl url
  if let some id ← arxivId? link then return "arxiv:" ++ id
  if let some message ← zulipMessage? link then return "zulip:" ++ message
  linkId link

end News.Links

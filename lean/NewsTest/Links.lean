/-
Links and ids (D64) against the golden `lean/scripts/link_goldens.py` wrote from Python 3.12: escapes,
queries, `urlsplit` with its hosts and ports, `urljoin`, and the three link functions, at each limit
of their rules and on random links. A line these tests cannot read fails them. Then two things that
hold for every link of the golden, whatever function its row asks: normalising twice changes nothing,
and a link that normalises has its ids. Last, the driver's rule for a failure that is no refusal, and
texts of a million characters.
-/
import News
import NewsTest.Text
import NewsTest.Util

namespace NewsTest.Links

open News News.Json News.Eval News.Url

/-- A row's answer: `none` where Python raises `ValueError`. -/
abbrev Answer := Option Value

/-- A text, or null. -/
def orNull (text : Option String) : Value := (text.map Value.str).getD .null

def hexOf (bytes : ByteArray) : String :=
  bytes.foldl (init := "") fun out b => (out.push (Nat.digitChar (b.toNat / 16))).push (Nat.digitChar (b.toNat % 16))

/-- What the golden's `urlsplit` rows hold: the five parts, the host, the port, and whether there is an
`@`. -/
def splitValue (s : Split) : Value :=
  let port := match s.port with
    | .absent => .null
    | .number n => .int n
    | .refused => .str "refused"
  .arr #[.str s.scheme, .str s.netloc, .str s.path, .str s.query, .str s.fragment, orNull s.host, port,
    .bool s.hasUserPart]

/-- The pairs of `urlencode`'s argument. -/
def pairs? (rows : Array Value) : Option (List (String × String)) :=
  rows.toList.mapM fun
    | .arr #[.str key, .str value] => some (key, value)
    | _ => none

/-- The function a row names on its arguments, each function as `FUNCTIONS` of the script has it, or
`none` for a row that names none or has other arguments. The three functions of `ids` are all asked:
where one refuses a link and another does not, that is `none` too, which no row holds. -/
def answerOf (name : String) (args : List Value) : Option Answer :=
  match name, args with
  | "decode", [.str hex] => (unhex hex).map fun bytes => some (.str (News.Text.decodeReplace bytes))
  | "quote", [.str text] => some (some (.str (quote text)))
  | "quote", [.str text, .str safe] => some (some (.str (quote text safe)))
  | "quote_plus", [.str text] => some (some (.str (quotePlus text)))
  | "unquote_bytes", [.str hex] => (unhex hex).map fun bytes => some (.str (hexOf (unquoteBytes bytes)))
  | "unquote_to_bytes", [.str text] => some (some (.str (hexOf (unquoteToBytes text))))
  | "unquote", [.str text] => some (some (.str (unquote text)))
  | "unquote_plus", [.str text] => some (some (.str (unquotePlus text)))
  | "parse_qsl", [.str query] =>
    some (some (.arr ((parseQsl query).map fun (key, value) => .arr #[.str key, .str value]).toArray))
  | "parse_qsl_bytes", [.str query] =>
    let pair (key value : ByteArray) : Value := .arr #[.str (hexOf key), .str (hexOf value)]
    some (some (.arr ((parseQslBytes query).map fun (key, value) => pair key value).toArray))
  | "urlencode", [.arr rows] => (pairs? rows).map fun pairs => some (.str (urlencode pairs))
  | "bracketed_host", [.str host] => some (some (.bool (isBracketedHost host.toList)))
  | "urlsplit", [.str url] => some ((urlsplit url).map splitValue)
  | "urlsplit", [.str url, .str scheme] => some ((urlsplit url scheme).map splitValue)
  | "urlunsplit", [.str scheme, .str netloc, .str path, .str query, .str fragment] =>
    some (some (.str (urlunsplit { scheme, netloc, path, query, fragment })))
  | "urlparse", [.str url] => some ((urlparse url).map fun p =>
    .arr #[.str p.scheme, .str p.netloc, .str p.path, .str p.params, .str p.query, .str p.fragment])
  | "urljoin", [.str base, .str url] => some ((urljoin base url).map .str)
  | "arxiv_id_from_url", [.str url] => some ((Links.arxivId? url).map orNull)
  | "zulip_message", [.str url] => some ((Links.zulipMessage? url).map orNull)
  | "ids", [.str url] =>
    match Links.normalizeUrl url, Links.makeId url, Links.linkId url with
    | some link, some id, some hash => some (some (.arr #[.str link, .str id, .str hash]))
    | none, none, none => some none
    | _, _, _ => none
  | _, _ => none

/-- An answer as the golden writes it. -/
def written (answer : Answer) : Option String :=
  match answer with
  | none => some "refused"
  | some v => (line v).toOption

/-- The arguments of a row, a JSON array. -/
def argumentsOf (text : String) : Option (List Value) := do
  let raw ← (read text.toUTF8 maxDepth).toOption
  match toValue .strict raw with
  | .ok (.arr args) => some args.toList
  | _ => none

def names : List String :=
  ["decode", "quote", "quote_plus", "unquote_bytes", "unquote_to_bytes", "unquote", "unquote_plus",
    "parse_qsl_bytes", "parse_qsl", "urlencode", "bracketed_host", "urlsplit", "urlunsplit", "urlparse",
    "urljoin", "arxiv_id_from_url", "zulip_message", "ids"]

/-- The arguments of a row that are links. -/
def linksOf (name : String) (args : List Value) : List String :=
  let count := match name with
    | "urlsplit" | "urlparse" | "arxiv_id_from_url" | "zulip_message" | "ids" => 1
    | "urljoin" => 2
    | _ => 0
  (args.take count).filterMap fun
    | .str url => some url
    | _ => none

/-- What must hold for any link: normalising it again changes nothing, and if it normalises, it has an
id, which is the id of the link normalised. -/
def anyLink (url : String) : Checks :=
  match Links.normalizeUrl url with
  | none => {}
  | some link =>
    let c := ({} : Checks).check (Links.normalizeUrl link == some link) s!"normalising {url.quote} twice changes it"
    c.check ((Links.makeId url).isSome && Links.makeId link == Links.makeId url)
      s!"the id of {url.quote} and of the link normalised"

/-- Every row of the golden, and every link it holds. -/
def golden (file : ByteArray) : Checks := Id.run do
  let (lines, rows) := Text.rowsOf "links.txt" file names 3
  let mut c := lines
  for name in names do
    let count := (rows.filter (·.head? == some name)).size
    c := c.check (count ≥ 100) s!"links.txt has {count} lines for {name}"
  for row in rows do
    let name := row.headD ""
    let given := (row[1]?).getD ""
    let want := row[2]?
    let args := argumentsOf given
    let got := (args.bind (answerOf name)).bind written
    c := c.check (got.isSome && got == want) s!"{name} {given}: Lean {got}, Python {want}"
    for url in linksOf name (args.getD []) do c := c.merge (anyLink url)
  return c

/-- Rows no golden may have fail, and the driver tells a refusal from a fault: `bad_link` only where
`normalize_url` refuses the link, whatever else fails. -/
def rules : Checks := Id.run do
  let mut c : Checks := {}
  let failed (row : String) : Bool :=
    (golden s!"{row}\n".toUTF8).failures.any fun f => (f.splitOn "Python").length > 1
  c := c.check (!failed "quote\t[\"a b\"]\t\"a%20b\"") "links.txt: a good row passes"
  for row in ["quote\t[\"a b\"]\t\"a+b\"", "quote\t[1]\t\"1\"", "quote\t\"a\"\t\"a\"", "quote\t[\"a\"\t\"a\"",
      "urlsplit\t[\"https://[\"]\tnull", "urlencode\t[[[\"a\"]]]\t\"a=\"", "decode\t[\"4\"]\t\"\""] do
    c := c.check (failed row) s!"links.txt: `{row}` must fail"
  -- Two checks more for each link of a row, and for `urljoin` that is both.
  let ran (row : String) : Nat := (golden s!"{row}\n".toUTF8).ran
  let bare := ran "quote\t[\"https://a/\"]\t\"\""
  for (row, links) in [("urljoin\t[\"https://a/b\", \"https://c\"]\t\"\"", 2),
      ("urlsplit\t[\"https://a/\", \"https\"]\t\"\"", 1),
      ("urlparse\t[\"https://a/\"]\t\"\"", 1), ("arxiv_id_from_url\t[\"https://a/\"]\t\"\"", 1),
      ("zulip_message\t[\"https://a/\"]\t\"\"", 1), ("ids\t[\"https://a/\"]\t\"\"", 1)] do
    c := c.check (ran row == bare + 2 * links) s!"links.txt: the links of `{row}` are normalised twice"
  let failing := #[{ name := "make_id", adapter := linkAdapter "make_id" fun _ => none : Entry }]
  let ask (args : String) : Outcome := answerWith failing s!"\{\"fn\": \"make_id\", \"args\": {args}}".toUTF8
  c := c.check (ask "[\"https://[/\"]" == .answer (errorLine .badLink)) "a failure on a link that is refused: bad_link"
  c := c.check (ask "[\"https://a/SECRET\"]" == .fault "make_id failed on a link that normalises")
    "a failure on a link that normalises: a fault, without the link"
  c := c.check (ask "[1]" == .answer (errorLine .badArguments)) "a link that is no text: bad_arguments"
  return c

/-- Texts of a million characters and more: every function goes through them without running out of
stack. (A function, so that the test program does not work it out when it starts.) -/
def longTexts (_ : Unit) : Checks := Id.run do
  let mut c : Checks := {}
  let many (n : Nat) (s : String) : String := String.join (List.replicate n s)
  let million := 1000000
  let long := many million "a"
  -- Bytes and escapes.
  let cut := many (million / 2) "\ufffd"
  c := c.check (News.Text.decodeReplace ⟨Array.replicate million 0x80⟩ == cut ++ cut)
    "1,000,000 bytes that are not UTF-8"
  c := c.check (unquote (many (million / 2) "%E2%82") == cut) "1,000,000 escapes, each two cut short"
  c := c.check (unquotePlus (many million "+") == many million " ") "1,000,000 plus signs"
  c := c.check ((unquoteToBytes (many million "%41%")).size == 2 * million) "1,000,000 escapes to bytes"
  c := c.check (unquoteBytes ⟨Array.replicate million 0xFF⟩ == ⟨Array.replicate million 0xFF⟩)
    "1,000,000 bytes that are no escape"
  c := c.check (quote (many million "é") == many million "%C3%A9") "1,000,000 characters to escape"
  c := c.check (quotePlus (many million " ") == many million "+") "1,000,000 spaces"
  c := c.check ((parseQsl (many million "a&")).length == million) "a query of 1,000,000 parts"
  c := c.check (parseQsl long == [(long, "")]) "a query of one part of 1,000,000 characters"
  c := c.check (urlencode (List.replicate million ("a", "")) == (many million "a=&").dropEnd 1) "1,000,000 pairs"
  -- Hosts.
  for (host, want) in [("::" ++ long, false), (many million "1:", false), (many million ":", false),
      (many million "[", false), ("::1.2.3." ++ many million "9", false), ("::" ++ many million "1.", false),
      ("::1%" ++ long, true), ("v" ++ long ++ "." ++ long, true)] do
    c := c.check (isBracketedHost host.toList == want) s!"a host in brackets of {host.length} characters"
  -- Each part of a link.
  let all := s!"{long}://{many million "u@"}{long}:1/{long}?{long}#{long}"
  c := c.check ((urlsplit all).map urlunsplit == some all) "a link with each part of 1,000,000 characters"
  c := c.check (((urlsplit all).map fun s => (s.host, s.port, s.hasUserPart)) == some (some long, .number 1, true))
    "its host and port"
  c := c.check ((urlsplit (many million "\t ")).map (·.path) == some "") "1,000,000 tabs and spaces"
  c := c.check (((urlsplit s!"https://h:{many million "0"}1/").map Split.port) == some .refused)
    "a port of 1,000,001 digits"
  c := c.check ((urlsplit s!"https://{many million "é"}：/").isNone) "a full-width colon after 1,000,000 characters"
  -- Paths that go down and up again.
  let half := million / 2
  c := c.check (urljoin s!"https://h/{many half "a/"}" s!"{many half "b/"}{many million "../"}c" ==
    some "https://h/c") "1,000,000 folders up"
  c := c.check (urljoin "https://h/a;p" s!"b{many million "/"}{many million ";"}" ==
    some s!"https://h/b/{many million ";"}") "1,000,000 empty segments and as many `;`"
  -- Links and ids.
  let query := many half "utm_a&b=1&"
  let link := s!"https://a.zulipchat.com{many half ":443"}/{long}{many half "/ "}?{query}#narrow/{many half "/near/1"}"
  let want := s!"https://a.zulipchat.com/{long}?{(many half "b=1&").dropEnd 1}#narrow/{many half "/near/1"}"
  c := c.check (Links.normalizeUrl link == some want) "a link of over 1,000,000 characters, normalised"
  c := c.check (Links.makeId s!"https://a.zulipchat.com#narrow/{long}/near/{many million "1"}" ==
    some s!"zulip:a.zulipchat.com/{many million "1"}") "the id of a message with a long topic and number"
  c := c.check ((Links.linkId s!"https://a/{long}").isSome) "a link id"
  c := c.check (Links.normalizeUrl s!"http://a{many million ":80"}" == some "http://a/") "1,000,000 default ports"
  c := c.check (Links.arxivId? s!"https://arxiv.org/abs/{many million "a-"}/1234567v{many million "1"}" ==
    some (some s!"{many million "a-"}/1234567")) "a paper of an archive with a long name, and its version"
  return c

def reports (root : System.FilePath) : Reports := [
  do return ("links and ids (golden from Python)", golden (← readGolden root "links.txt")),
  do return ("rows no golden of links may have, and faults", rules),
  do return ("links of a million characters", longTexts ()),
]

end NewsTest.Links

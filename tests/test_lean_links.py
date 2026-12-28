"""The Python side of the Lean backend's links and ids (phase 1e of #18, D64): the golden the Lean tests
read is what Python 3.12 gives, it holds the cases that tell each rule from its neighbour, and the
modules are scanned as strict ones."""

from __future__ import annotations

import json
import sys

import pytest

from news import eval as driver
from news import eval_inputs
from news.config import ROOT

from .conftest import FIXTURES
from .test_lean import _check_module, strict_modules
from .test_lean_text import _script

NEWS = ROOT / "lean" / "News"
needs_312 = pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="links.txt is Python 3.12's")
REFUSED = object()  # what a row gives where Python raises; the text "refused" is an answer like any other


def _rows() -> dict[tuple[str, str], object]:
    """The golden's answers by function and arguments."""
    rows = [line.split("\t") for line in (FIXTURES / "lean" / "links.txt").read_text(encoding="ascii").splitlines()]
    return {(name, args): REFUSED if want == "refused" else json.loads(want) for name, args, want in rows}


ROWS = _rows()


def _answer(name: str, *args: object) -> object:
    key = (name, json.dumps(list(args)))
    assert key in ROWS, f"links.txt has no row {key}"
    return ROWS[key]


# ---------- the golden ----------

@needs_312
def test_the_golden_is_what_python_writes(capsys):
    assert _script("link_goldens").main(["--check"]) == 0, capsys.readouterr().err


@needs_312
def test_the_script_stops_when_a_fact_it_rests_on_fails(monkeypatch):
    script = _script("link_goldens")
    normalize = script.unicodedata.normalize
    with monkeypatch.context() as patch, pytest.raises(SystemExit, match=r"U\+00E9 has one of / \? # @ :"):
        patch.setattr(script.unicodedata, "normalize", lambda form, c: "e:" if c == "\u00e9" else normalize(form, c))
        script.contents()
    monkeypatch.setattr(script.up, "uses_relative", [*script.up.uses_relative, "x"])
    with pytest.raises(SystemExit, match=r"uses_relative has \['x'\]"):
        script.contents()


def test_the_script_takes_no_failure_after_the_link_normalised_for_a_refusal(monkeypatch):
    """As in the driver, only `normalize_url` refuses a link: a ValueError in an id's hash is a fault."""
    script = _script("link_goldens")
    assert script.answer("ids", ["https:a"]) == "refused" and script.answer("ids", ["https://a/b"]).startswith("[")

    def fail(_: str) -> str:
        raise ValueError("no")
    monkeypatch.setattr(script.dedup, "link_id", fail)
    assert script.answer("ids", ["https:a"]) == "refused"
    with pytest.raises(RuntimeError, match="which normalises"):
        script.answer("ids", ["https://a/b"])


def test_a_refusal_is_told_from_the_text_that_reads_like_it():
    assert _answer("quote", "refused") == "refused" != REFUSED
    assert _answer("urlsplit", "https://[/") is REFUSED


# What an `urlsplit` row holds, in order.
SPLIT = ["scheme", "netloc", "path", "query", "fragment", "host", "port", "user part"]


@pytest.mark.parametrize("url, wanted", [
    # 1. C0 controls and spaces go from the start alone, tabs and line breaks from anywhere.
    ("\x00\x1f \x08https://a/", {"scheme": "https", "netloc": "a", "path": "/"}),
    ("\u00a0https://a/", {"scheme": "", "netloc": "", "path": "\u00a0https://a/"}),
    ("https://a/ ", {"path": "/ "}),
    ("https://a/\x00", {"path": "/\x00"}),
    ("ht\ttps:/\r/a\n.org/b\t?c\r#d\n",
    {"scheme": "https", "netloc": "a.org", "path": "/b", "query": "c", "fragment": "d"}),
    ("https://a\x0bb/c", {"netloc": "a\x0bb"}),
    # The scheme: a letter first, then scheme characters alone, before the first `:`; in lower case.
    ("HTTPS://A/B", {"scheme": "https", "netloc": "A", "path": "/B", "host": "a"}),
    ("a+-.1://h/", {"scheme": "a+-.1"}),
    ("1a://h/", {"scheme": "", "path": "1a://h/"}),
    ("a_b://h/", {"scheme": "", "path": "a_b://h/"}),
    (":a://h/", {"scheme": "", "path": ":a://h/"}),
    ("\u212a://h/", {"scheme": "", "path": "\u212a://h/"}),
    # The fragment is cut off before the query, and either ends the network location.
    ("https://a#b/c?d", {"netloc": "a", "path": "", "query": "", "fragment": "b/c?d"}),
    ("https://a?b/c#d", {"netloc": "a", "path": "", "query": "b/c", "fragment": "d"}),
    ("https://a/b#c?d#e", {"path": "/b", "query": "", "fragment": "c?d#e"}),
    # 2. Brackets.
    ("https://[::1", REFUSED),
    ("https://::1]/", REFUSED),
    ("https://a[::1]/", REFUSED),
    ("https://[::1]x:80/", REFUSED),
    ("https://[::1]:x/", {"host": "::1", "port": "refused"}),
    ("https://u]@[::1/", {"host": "::1", "port": None, "user part": True}),
    ("https://[x]@h/", REFUSED),
    ("https://[x]@v1.a/", {"host": "v1.a"}),
    ("https://a/[", {"path": "/["}),
    # 4. NFKC, on the host alone; a full-width dot, and `=` with a stroke through it, are no delimiters.
    ("https://ex\uff1aorg/", REFUSED),
    ("https://\u2100/", REFUSED),
    ("https://\u00e9\uff1a@h/", REFUSED),
    ("https://\u00e9:1/", {"host": "\u00e9", "port": 1}),
    ("https://\u00e9@h/", {"host": "h"}),
    ("https://ex\uff0eorg/", {"host": "ex\uff0eorg"}),
    ("https://=\u0338/", {"host": "=\u0338"}),
    ("https://a/\uff0f", {"path": "/\uff0f"}),
    # 5. The host in lower case by Unicode's rule, but not after a `%`.
    ("https://\u0391\u03a3%\u0391\u03a3/", {"host": "\u03b1\u03c2%\u0391\u03a3"}),
    ("https://[::1%ETH0]/", {"host": "::1%ETH0"}),
    ("https://A%B%C:1/", {"host": "a%B%C", "port": 1}),
    # The port: ASCII digits, at most 65535, and no more of them than Python converts.
    ("https://h:/", {"host": "h", "port": None}),
    ("https://h:0", {"port": 0}),
    ("https://h:00080/", {"port": 80}),
    ("https://h:65535/", {"port": 65535}),
    ("https://h:65536/", {"port": "refused"}),
    ("https://h:1:2/", {"port": "refused"}),
    ("https://h:\u0661/", {"port": "refused"}),
    ("https://h:" + "0" * 4298 + "80/", {"port": 80}),
    ("https://h:" + "0" * 4299 + "80/", {"port": "refused"}),
    ("https://:80/", {"host": None, "port": 80}),
    # The user part: up to the last `@`, however empty.
    ("https://u:p@w@H:1/", {"netloc": "u:p@w@H:1", "host": "h", "port": 1, "user part": True}),
    ("https://@h/", {"host": "h", "user part": True}),
    ("https://u:1/", {"host": "u", "user part": False}),
])
def test_split_links(url, wanted):
    got = _answer("urlsplit", url)
    assert (got if got is REFUSED else {k: v for k, v in zip(SPLIT, got) if k in wanted}) == wanted


def test_the_scheme_given_is_cleaned_at_both_ends_and_used_only_without_one():
    for url, given, scheme in [
            ("//h/a", " https\x00", "https"), ("//h/a", "a\tb\n", "ab"), ("//h/a", "\u00a0a", "\u00a0a"),
            ("//h/a", "HTTP", "HTTP"), ("http://h/a", "https", "http")]:
        assert _answer("urlsplit", url, given)[0] == scheme


@pytest.mark.parametrize("host, taken", [
    # 3. The later kind of address: a small `v`, hex digits, a dot, and something after it.
    ("v1.a", True), ("vFf0.a", True), ("v1..", True), ("V1.a", False), ("v.a", False), ("v1.", False), ("v1.\n", False),
    ("v1.a\nb", False), ("v1.\r", True), ("vg.a", False),
    ("v1", False),
    # Eight groups, or up to seven around one `::`.
    ("1:2:3:4:5:6:7:8", True), ("1:2:3:4:5:6:7", False), ("1:2:3:4:5:6:7:8:9", False), ("::", True), (":", False),
    ("1", False), (":::", False),
    ("1:2:3:4:5:6:7::", True), ("::1:2:3:4:5:6:7", True), ("1:2:3::4:5:6:7", True), ("1:2:3:4:5:6:7:8::", False),
    ("::1:2:3:4:5:6:7:8", False),
    ("1:2:3:4::5:6:7:8", False), ("1::2::3", False), ("1:2:3:4:5:6:7:8:9:a", False), ("1:2:3:4:5::6:7:8:9:a", False),
    # A `:` at an end only as part of `::`.
    (":1:2:3:4:5:6:7", False), ("1:2:3:4:5:6:7:", False), ("1::2:", False), (":1::2", False),
    # A group: one to four hex digits.
    ("::0000", True), ("::FfF0", True), ("::00000", False), ("::g", False), ("::\u0661", False), ("::1_0", False),
    ("::+1", False),
    # An IPv4 address at the end, for two groups; alone it is refused.
    ("1.2.3.4", False), ("::1.2.3.4", True), ("1:2:3:4:5:6:1.2.3.4", True), ("1:2:3:4:5:1.2.3.4", False),
    ("1:2:3:4:5:6:7:1.2.3.4", False),
    ("::1:2:3:4:5:1.2.3.4", True), ("::1:2:3:4:5:6:1.2.3.4", False), ("1.2.3.4::", False), ("::1.2.3.4:1", False),
    ("::255.255.255.255", True), ("::256.1.1.1", False), ("::0.0.0.0", True), ("::01.2.3.4", False),
    ("::1.2.3.1000", False), ("::1.2.3", False),
    ("::1.2.3.4.5", False), ("::1.2.3.\u0661", False), ("::1..3.4", False),
    # A scope: one `%`, and something after it.
    ("::1%eth0", True), ("::1%", False), ("::1%a%b", False), ("::1%%", False), ("::1%\u00e9", True), ("::1%a/b", False),
    ("1.2.3.4%eth0", False),
    # 45 characters, a scope not counted.
    ("ffff:" * 6 + "255.255.255.255", True), ("ffff:" * 6 + "255.255.255.255%" + "a" * 50, True),
    ("ffff:" * 6 + "255.255.255.2550", False),
])
def test_hosts_in_brackets(host, taken):
    assert _answer("bracketed_host", host) is taken


def test_there_are_hosts_enough():
    hosts = [want for (name, _), want in ROWS.items() if name == "bracketed_host"]
    assert len(hosts) >= 300 and hosts.count(True) >= 80


@pytest.mark.parametrize("url, link", [
    # 5, 6. Lower case with the final sigma; the scheme's own default port, each time it is there.
    ("https://\u0391\u03a3/", "https://\u03b1\u03c2/"),
    ("http://a.org:80:80/b", "http://a.org/b"),
    ("http://a.org:443/b", "http://a.org:443/b"),
    ("https://a.org:80/b", "https://a.org:80/b"),
    ("https://a.org:443:80:443/b", "https://a.org:443:80/b"),
    ("https://a.org:0443/b", "https://a.org:0443/b"),
    ("//a.org:443/b", "https://a.org/b"),
    ("ftp://a.org:80/b", "ftp://a.org:80/b"),
    ("https:/a", REFUSED), ("https://:443/", REFUSED), ("https://:80/", "https://:80/"),
    # 7. A digit of any script, but ASCII letters.
    ("https://arxiv.org/abs/\u0662\u0663\u0660\u0661.\u0660\u0660\u0660\u0660\u0661",
     "https://arxiv.org/abs/\u0662\u0663\u0660\u0661.\u0660\u0660\u0660\u0660\u0661"),
    ("https://arxiv.org/pdf/2401.12345", "https://arxiv.org/abs/2401.12345"),
    ("https://arxiv.org/html/2401.12345v1", "https://arxiv.org/abs/2401.12345"),
    ("https://arxiv.org/abs/2401.12345v\u0662", "https://arxiv.org/abs/2401.12345"),
    ("https://arxiv.org/abs/2401.12345v1.pdf", "https://arxiv.org/abs/2401.12345"),
    ("https://arxiv.org/abs/2401.12345v", "https://arxiv.org/abs/2401.12345v"),
    ("https://arxiv.org/abs/2401.12345.pdfv1", "https://arxiv.org/abs/2401.12345.pdfv1"),
    ("https://arxiv.org/abs/hep-th/9901001v3.pdf", "https://arxiv.org/abs/hep-th/9901001"),
    ("https://huggingface.co/papers/2401.12345", "https://arxiv.org/abs/2401.12345"),
    ("https://huggingface.co/papers/2401.12345v1", "https://huggingface.co/papers/2401.12345v1"),
    ("https://huggingface.co/papers/hep-th/9901001", "https://huggingface.co/papers/hep-th/9901001"),
    # 8. The path's end.
    ("https://a", "https://a/"), ("https://a//", "https://a/"), ("https://a/b/ \u3000/\x1c", "https://a/b"),
    ("https://a/b\u200b/", "https://a/b\u200b"), ("https://a//b//c", "https://a//b//c"),
    # 11, 12. The query, read and written again; `utm_` in any case, escaped too.
    ("https://a/?a", "https://a/?a="), ("https://a/?&", "https://a/"), ("https://a/?a=1;b=2", "https://a/?a=1%3Bb%3D2"),
    ("https://a/?q=a+b%20c%2B", "https://a/?q=a+b+c%2B"), ("https://a/?%75tm%5Fa=1", "https://a/"),
    ("https://a/?xutm_a=1", "https://a/?xutm_a=1"),
    ("https://a/?+utm_a=1", "https://a/?+utm_a=1"), ("https://a/?utm-a=1", "https://a/?utm-a=1"),
    ("https://a/?UTM_Source=x&b=1", "https://a/?b=1"),
    # The fragment.
    ("https://a/#narrow/x/near/5", "https://a/"), ("https://zulipchat.com/#narrow/x/near/5", "https://zulipchat.com/"),
    ("https://a.zulipchat.com/#Narrow/a/near/5", "https://a.zulipchat.com/"),
    ("https://A.ZulipChat.com/#narrow/X/near/5", "https://a.zulipchat.com/#narrow/X/near/5"),
    # 14. The second look: a paper's link found only then, and a refusal only then.
    ("https://arxiv.org/abs/2401.12345//", "https://arxiv.org/abs/2401.12345"),
    ("https://u]@[::443/", REFUSED), ("https://u]@[::1:443/", "https://u]@[::1/"),
    ("http://u]@[::443/", "http://u]@[::443/"),
])
def test_links(url, link):
    got = _answer("ids", url)
    assert (got if got is REFUSED else got[0]) == link


@pytest.mark.parametrize("paper, is_one", [
    ("2401.1234", True), ("2401.12345", True), ("2401.123", False), ("2401.123456", False), ("240.12345", False),
    ("24011.2345", False),
    ("\u00b2401.12345", False), ("2401.1234\uff15", True), ("2401.12345V2", False), ("2401.12345v2v3", False),
    ("2401.12345.PDF", False),
    ("hep-th/9901001", True), ("hep-th/990100", False), ("hep-th/99010012", False), ("math.AG/0601001", True),
    ("math.Ag/0601001", False),
    ("math.AGT/0601001", False), ("math.A/0601001", False), ("math.\uff21G/0601001", False), ("Math.AG/0601001", False),
    ("-hep/9901001", False), ("h-/9901001", True), ("/9901001", False),
])
def test_paper_ids(paper, is_one):
    """7. Each part of the two forms of an arXiv id, one longer and one shorter."""
    link, item_id, link_id = _answer("ids", f"https://arxiv.org/abs/{paper}")
    assert item_id == (f"arxiv:{paper}" if is_one else link_id) and link.startswith("https://arxiv.org/abs/")


@pytest.mark.parametrize("url, item_id", [
    ("https://arxiv.org/abs/2401.12345v2", "arxiv:2401.12345"),
    ("https://a.zulipchat.com/#narrow/a/near/5", "zulip:a.zulipchat.com/5"),
    ("https://a.zulipchat.com:443/#narrow/x/near/5", "zulip:a.zulipchat.com/5"),
    ("https://a.zulipchat.com:8443/#narrow/x/near/5", None),
    ("https://a.zulipchat.com/#narrow//near/5", "zulip:a.zulipchat.com/5"),
    ("https://a.zulipchat.com/#narrow/near/5", None),
    ("https://a.zulipchat.com/#narrow/a/near/5/near/6", "zulip:a.zulipchat.com/6"),
    ("https://a.zulipchat.com/#narrow/a/near/\u06655", "zulip:a.zulipchat.com/\u06655"),
    ("https://a.zulipchat.com/#narrow/a/near/5\u00b2", None),
    ("https://a.zulipchat.com/#narrow/a/near5", None),
    ("https://a.zulipchat.com/#narrow/a/near/", None),
])
def test_ids(url, item_id):
    """15. `make_id` by the kind of link, and `link_id` where it is of no kind."""
    _, got, link_id = _answer("ids", url)
    assert got == (item_id or link_id) and link_id.startswith("u:")


def test_the_arxiv_and_zulip_functions_on_links_not_normalised():
    assert _answer("arxiv_id_from_url", "https://arxiv.org/abs/2401.12345//") is None
    assert _answer("arxiv_id_from_url", "https://arxiv.org/abs/2401.12345/") == "2401.12345"
    assert _answer("zulip_message", "https://a.zulipchat.com:443/#narrow/x/near/5") is None  # the port stays there
    assert _answer("zulip_message", "https://A.ZulipChat.com/#narrow/X/near/5") == "a.zulipchat.com/5"
    assert _answer("zulip_message", "https://[") == _answer("arxiv_id_from_url", "https://[") == REFUSED


@pytest.mark.parametrize("name, given, wanted", [
    # 9. A run of ASCII characters is decoded apart from what is around it; `+` is a space before that.
    ("unquote", "%E2%82\u00e9%AC", "\ufffd\u00e9\ufffd"), ("unquote", "%E2%82%AC", "\u20ac"),
    ("unquote", "%c3%a9", "\u00e9"),
    ("unquote", "%%41", "%A"), ("unquote", "%4%41", "%4A"), ("unquote", "%zz", "%zz"), ("unquote", "%`a", "%`a"),
    ("unquote", "%2541", "%41"),
    ("unquote", "a+b%2Bc", "a+b+c"), ("unquote_plus", "a+b%2Bc", "a b+c"), ("unquote_plus", "%+1", "% 1"),
    ("unquote_to_bytes", "%E2%82\u00e9%AC", "e282c3a9ac"),
    # The same on bytes, which need not be UTF-8: `\xff%41`, `%4\xff`, `%%41`, and `caf\xc3%A9`.
    ("unquote_bytes", "ff253431", "ff41"), ("unquote_bytes", "2534ff", "2534ff"), ("unquote_bytes", "25253431", "2541"),
    ("unquote_bytes", "636166c3254139", "636166c3a9"),
    # 10. One U+FFFD for each longest beginning of a sequence.
    ("decode", "e282", "\ufffd"), ("decode", "c080", "\ufffd" * 2), ("decode", "eda080", "\ufffd" * 3),
    ("decode", "f4908080", "\ufffd" * 4),
    ("decode", "f09f98", "\ufffd"), ("decode", "e282e282ac", "\ufffd\u20ac"), ("decode", "f48fbfbf", "\U0010ffff"),
    ("decode", "efbbbf61", "\ufeffa"),
    # 11. Only `&` separates; empty parts go; the first `=` counts; a key alone has an empty value.
    ("parse_qsl", "a=1;b=2", [["a", "1;b=2"]]), ("parse_qsl", "&a=1&", [["a", "1"]]),
    ("parse_qsl", "a==b", [["a", "=b"]]),
    ("parse_qsl", "a", [["a", ""]]), ("parse_qsl", "=", [["", ""]]), ("parse_qsl", "a%3D1=2", [["a=1", "2"]]),
    ("parse_qsl", "%26=%3D", [["&", "="]]),
    # 12. `quote_plus`, in upper-case hex; `quote` leaves `/`.
    ("urlencode", [["_.-~", "*!()'"]], "_.-~=%2A%21%28%29%27"), ("urlencode", [["a b", "c d"]], "a+b=c+d"),
    ("urlencode", [["a", ""]], "a="),
    ("quote_plus", "a+b", "a%2Bb"), ("quote", "\u00e9 \u00fc", "%C3%A9%20%C3%BC"),
    ("quote", "!*'();:@&=+$,/?#[]", "%21%2A%27%28%29%3B%3A%40%26%3D%2B%24%2C/%3F%23%5B%5D"),
])
def test_escapes_and_queries(name, given, wanted):
    assert _answer(name, given) == wanted


def test_the_bytes_of_a_query_tell_apart_what_its_texts_do_not():
    """What a replay compares (`_split_url` in news/record.py): each bad byte stays itself."""
    queries = ["a=%80", "a=%81", "a=%E2%82", "a=%EF%BF%BD"]
    assert [_answer("parse_qsl_bytes", q) for q in queries] == [[["61", b]] for b in ("80", "81", "e282", "efbfbd")]
    assert [_answer("parse_qsl", q) for q in queries] == [[["a", "\ufffd"]]] * 4
    assert _answer("parse_qsl_bytes", "a=%EF%BF%BD") == _answer("parse_qsl_bytes", "a=\ufffd")
    # `+` and `%2B`, a blank value, a key alone, and pairs that repeat, in their order.
    assert _answer("parse_qsl_bytes", "a=+%2B%80") == [["61", "202b80"]]
    assert _answer("parse_qsl_bytes", "%80") == [["80", ""]]
    assert _answer("parse_qsl_bytes", "a=%80&a=%80&a=%81") == [["61", "80"], ["61", "80"], ["61", "81"]]


def test_quote_leaves_out_what_safe_has_outside_ascii():
    assert _answer("quote", "\u00e9 \u00fc", "\u00e9 ") == "%C3%A9 %C3%BC"
    assert _answer("quote", "%41", "%+") == "%41" and _answer("quote", "%41", "/") == "%2541"


@pytest.mark.parametrize("parts, wanted", [
    # 13. Who gets `//` for an empty network location.
    (("https", "", "/a", "", ""), "https:///a"), (("https", "", "", "", ""), "https://"),
    (("https", "", "a", "", ""), "https:a"),
    (("mailto", "", "/a", "", ""), "mailto:/a"), (("", "", "/", "", ""), "/"), (("", "", "//a", "", ""), "////a"),
    (("x", "", "//a", "", ""), "x:////a"),
    (("x", "h", "a", "q", "f"), "x://h/a?q#f"), (("https", "h", "", "", "f"), "https://h#f"),
    (("itms-services", "", "/a", "", ""), "itms-services:///a"),
])
def test_links_written_from_their_parts(parts, wanted):
    assert _answer("urlunsplit", *parts) == wanted


@pytest.mark.parametrize("base, link, wanted", [
    ("", "https://[/", "https://[/"), ("https://[/", "", "https://[/"), ("", "a/../b", "a/../b"),
    ("https://[/", "a", REFUSED), ("https://a/", "x://[/", REFUSED),
    ("https://a/b", "HTTP://c/../d?", "HTTP://c/../d?"), ("https://a/b", "//c/../d?", "https://c/../d"),
    ("mailto:x", "mailto:y", "mailto:y"),
    ("https://a/b;p?q#f", "?", "https://a/b;p?q"), ("https://a/b;p?q#f", "?x", "https://a/b;p?x"),
    ("https://a/b;p?q#f", ";x", "https://a/;x"),
    ("https://a/b//c", "d", "https://a/b/d"), ("https://a/b", "/c//d", "https://a/c//d"),
    ("https://a/b", "c//", "https://a/c/"),
    ("https://a/b/c", "/../x", "https://a/x"), ("https://a/b/c", "../../..", "https://a/"),
    ("https://a/b/c", "d/..", "https://a/b/"),
    ("https://a/b/c", "d/.", "https://a/b/d/"), ("https://a/b/c", "...", "https://a/b/..."), ("a", "..", "/"),
    ("a/b", "..", "/"),
    ("http://a/b/c/d;p?q", "../../../g", "http://a/g"), ("http://a/b/c/d;p?q", "g;x=1/../y", "http://a/b/c/y"),
    ("svn://h/a/b", "c", "svn://h/a/c"), ("git://h/a/b", "c", "c"), ("ftp:/a/b;p", "..;q", "ftp:///;q"),
    ("gopher:/a/b;p", "..;q", "gopher:///a/..;q"), ("?q", "b", "/b"), ("https:", "b", "https:///b"),
    ("https://a/b/c", "..;x", "https://a/;x"), ("https://a/b;c/d", ";e", "https://a/b;c/;e"),
])
def test_joined_links(base, link, wanted):
    assert _answer("urljoin", base, link) == wanted


@needs_312
def test_every_scheme_of_pythons_lists_is_written_parsed_and_joined():
    """A scheme missing from one of the Lean lists, or one too many, gives another answer in these rows."""
    assert _answer("urlparse", "tel:/a/b;p") == ["tel", "", "/a/b", "p", "", ""]
    assert _answer("urlparse", "ws:/a/b;p") == ["ws", "", "/a/b;p", "", "", ""]
    script = _script("link_goldens")
    lists = {*script.up.uses_relative, *script.up.uses_netloc, *script.up.uses_params}
    assert lists | {"mailto", "x"} <= set(script.SCHEMES)
    for scheme in script.SCHEMES:
        _answer("urlunsplit", scheme, "", "/a", "", "")
        _answer("urljoin", f"{scheme}://h/a/b" if scheme else "//h/a/b", "c")
        _answer("urlparse", f"{scheme}:/a/b;p" if scheme else "/a/b;p")


# ---------- the comparison with the driver ----------

def test_enough_of_the_generated_links_normalise():
    """parity_check.py asks that one in LEAST_OK of a link function's calls has a result; the generator
    gives more than half, so no seed comes near."""
    check = _check_module()
    assert set(check.LINKS) == {"normalize_url", "make_id", "link_id"} and check.LEAST_OK == 4
    for name in check.LINKS:
        answers = [driver.dumps(driver.answer(json.dumps(call).encode())).encode() + b"\n"
                   for call in eval_inputs.generated(1, 1000, frozenset([name]))]
        assert len(answers) == 1000 and sum(a != check.BAD_LINK for a in answers) > 500
        assert all(check._right(name, a) for a in answers), name


# ---------- the modules ----------

def test_the_modules_are_strict():
    ours = [*(NEWS / "Url").iterdir(), NEWS / "Links.lean", NEWS / "Text" / "Utf8.lean", NEWS / "Text" / "Partition.lean"]
    assert len(ours) == 7 and {str(p.relative_to(ROOT)) for p in ours} <= set(strict_modules())

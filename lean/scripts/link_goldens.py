"""Write the golden of the Lean tests on links and ids from Python, the oracle (D64):

    python3.12 lean/scripts/link_goldens.py [--check]

tests/fixtures/lean/links.txt has one call a line, `NAME<TAB>ARGUMENTS<TAB>ANSWER`: a name of
FUNCTIONS, an array of its arguments, and what Python gives, both as JSON in ASCII; or the word
`refused`, which is no JSON, where Python raises ValueError (a link function, as it normalises the
link: a failure after that stops the script). Bytes are in hex. Most of the functions
are not the driver's (`urlsplit` with host and port, `quote`, `parse_qsl`, `urljoin`, ...), so only
this file compares them. Its rows are at each limit of the rules (D64 lists them), and then random
ones, made of awkward pieces from a fixed seed.

Python 3.12 only: 3.10 takes any text in a host's brackets. The script stops if one of two facts that
the Lean code rests on no longer holds (`check_facts`). `--check` writes nothing and exits 1 if the
file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import itertools
import random
import sys
import unicodedata
import urllib.parse as up
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news import dedup  # noqa: E402
from news.eval import dumps  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"
Call = tuple[str, list[Any]]

# ---------- what Python gives ----------


def _port(parts: up.SplitResult) -> int | str | None:
    try:
        return parts.port
    except ValueError:
        return "refused"


def _split(url: str, scheme: str = "") -> list[Any]:
    """The five parts, the host, the port (a number, null, or `refused` alone), whether there is an `@`."""
    p = up.urlsplit(url, scheme)
    return [*p, p.hostname, _port(p), p.username is not None]


def _bracketed(host: str) -> bool:
    try:
        up._check_bracketed_host(host)
    except ValueError:
        return False
    return True


def _pairs_of_bytes(query: str) -> list[list[str]]:
    """The keys and values as the bytes they stand for, by the reading that keeps each byte that is not
    UTF-8 apart, as a lone surrogate (`_split_url` in news/record.py)."""
    pairs = up.parse_qsl(query, keep_blank_values=True, errors="surrogateescape")
    return [[text.encode("utf-8", "surrogateescape").hex() for text in pair] for pair in pairs]


def _ids(url: str) -> list[str]:
    """The three functions of the driver on one link. Only `normalize_url` refuses one, as in the driver."""
    link = dedup.normalize_url(url)
    try:
        return [link, dedup.make_id(url), dedup.link_id(url)]
    except ValueError as e:
        raise RuntimeError(f"make_id or link_id failed on {url!r}, which normalises") from e


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "decode": lambda data: bytes.fromhex(data).decode("utf-8", "replace"),
    "quote": up.quote,
    "quote_plus": up.quote_plus,
    "unquote_bytes": lambda data: up.unquote_to_bytes(bytes.fromhex(data)).hex(),
    "unquote_to_bytes": lambda text: up.unquote_to_bytes(text).hex(),
    "unquote": up.unquote,
    "unquote_plus": up.unquote_plus,
    "parse_qsl_bytes": _pairs_of_bytes,
    "parse_qsl": lambda query: up.parse_qsl(query, keep_blank_values=True),
    "urlencode": lambda pairs: up.urlencode([(k, v) for k, v in pairs]),
    "bracketed_host": _bracketed,
    "urlsplit": _split,
    "urlunsplit": lambda *parts: up.urlunsplit(parts),
    "urlparse": lambda url: list(up.urlparse(url)),
    "urljoin": up.urljoin,
    "arxiv_id_from_url": dedup.arxiv_id_from_url,
    "zulip_message": dedup.zulip_message,
    "ids": _ids,
}


def answer(name: str, args: list[Any]) -> str:
    try:
        return dumps(FUNCTIONS[name](*args))
    except ValueError:
        return "refused"


# ---------- two facts the Lean code rests on ----------


def check_facts() -> None:
    """- No canonical composition or decomposition has one of the five characters `urlsplit` looks for in
      a host's NFKC form, so asking each character of the host is asking the whole
      (`charactersAllowed` in lean/News/Url/Host.lean).
    - Every scheme of `uses_relative` is one of `uses_netloc`, so `urljoin` in lean/News/Url/Join.lean
      need not ask."""
    five = set("/?#@:")
    for n in range(sys.maxunicode + 1):
        c = chr(n)
        if not 0xD800 <= n <= 0xDFFF and c not in five and five & set(unicodedata.normalize("NFD", c)):
            raise SystemExit(f"U+{n:04X} has one of / ? # @ : in its canonical decomposition: links.txt was not written")
    if other := set(up.uses_relative) - set(up.uses_netloc):
        raise SystemExit(f"uses_relative has {sorted(other)}, and uses_netloc does not: links.txt was not written")


# ---------- bytes, escapes and queries ----------

FIRST = "00 41 7f 80 bf c0 c1 c2 df e0 e1 ec ed ee ef f0 f1 f3 f4 f5 f8 ff".split()
SECOND = "41 7f 80 8f 90 9f a0 bf c0 c2 f0".split()


def decode_calls() -> Iterator[Call]:
    """Every kind of first byte before every kind of second, then nothing, one or two bytes that go on
    a sequence, or one that does not: cut short, overlong, surrogate and too large among them."""
    yield "decode", [""]
    for first in FIRST:
        yield "decode", [first]
        yield "decode", [first + "61"]
        for second in SECOND:
            begun = first + second
            yield "decode", ["61".join([begun + "8080", begun + "80bf80", begun + "80", begun])]
            yield "decode", [begun + "80"]
    for text in ("e282", "c080", "eda080", "f4908080", "f09f", "f09f98", "f09f9880", "f0908080", "f48fbfbf",
                 "e28241", "e282e282ac", "f09fe282ac", "efbfbd", "efbbbf61"):
        yield "decode", [text]


TEXTS = ["", "a b", "a+b", "é ü", "_.-~", "!*'();:@&=+$,/?#[]", "%", "%41", "\x00\x1f\x7f", "\x80\u2028", "定理\U0001f9ee",
         "<>\"\\^`{|}", "AZaz09", "\ufffd"]


def quote_calls() -> Iterator[Call]:
    for text in TEXTS:
        yield "quote", [text]  # `/` is safe
        for safe in ("", "/", "~()*!.'", ":/?#[]@!$&'()*+,;=%", "é ", "%+"):
            yield "quote", [text, safe]
        yield "quote_plus", [text]
    yield "quote", ["".join(map(chr, range(256))), ""]
    yield "quote", ["refused"]  # a text that reads like the word for a refusal


ESCAPED = ["", "abc", "%41", "%4a%4A", "%zz", "%4", "%", "%%41", "%4%41", "%41%", "%2541", "%+1", "%é1", "%4é", "% 41",
           "%C3%A9", "%c3%a9", "%C3é%A9", "%E2%82é%AC", "%E2%82%AC", "%E2%82", "%E2%82%41", "é%E2%82", "%C3a%A9",
           "%FF%FE", "%C0%80", "%ED%A0%80", "%F4%90%80%80", "%F0%9F%A7%AE", "a+b%2Bc", "+", "%2b+", "%00", "定%E5%AE%9A",
           "%@A", "%G0", "%0G", "%`a", "%/0", "%:0", "%0:", "%１1", "\x7f%80\x80"]


# Bytes that are no UTF-8 among escapes and in them, as a file searched for a credential may hold.
RAW = ["", "ff253431", "2534ff", "25ff34", "2534", "25", "25253431", "253431ff", "636166c3254139", "636166c3a9",
       "63254333a9",
       "25c3a9", "2566462546662566", "2b", "00253030", "efbfbd2546460a"]


def unquote_calls() -> Iterator[Call]:
    for text in ESCAPED:
        for name in ("unquote", "unquote_plus", "unquote_to_bytes"):
            yield name, [text]
        yield "unquote_bytes", [text.encode("utf-8").hex()]
    for data in RAW:
        yield "unquote_bytes", [data]


QUERIES = ["", "&", "&&", "a", "a=", "=", "=b", "a=1", "a=1&a=2", "a==b", "a=b=c", "&a=1&", "a=1&&b=2", "a=1;b=2", ";",
           "a;b",
           "a+b=c+d", "%61=%62", "%26=%3D", "a%3D1=2", "a%261", "%C3%A9=é", "%E9", "q=%zz", "a=%E2%82&b=%AC", "a\u00a0=1",
           "a =1", "%", "%=%", "a=1#b", "?a=1"]


# Values that differ in their bytes and not once each bad byte is U+FFFD, and that character itself.
BAD_BYTES = ["a=%80", "a=%81", "a=%E2%82", "a=%E2%82%41", "a=%EF%BF%BD", "a=\ufffd", "%80=a&%81=a", "a=%80&a=%80&a=%81",
             "a=%80+%81",
             "a=+%2B%80", "%80", "%80=", "=%80", "a=%C3é", "a=é%A9", "a=%ED%A0%80", "&a=%FF&&"]


def query_calls() -> Iterator[Call]:
    for query in [*QUERIES, *BAD_BYTES]:
        yield "parse_qsl", [query]
        yield "parse_qsl_bytes", [query]
    for pairs in ([], [["", ""]], [["a", ""]], [["a", "1"], ["a", "2"]], [["a b", "c d"]], [["é", "定"]],
                  [["a&b", "c=d"]], [["+", "%"]], [["_.-~", "*!()'"]], [["/", "?#"]]):
        yield "urlencode", [pairs]


# ---------- hosts in brackets ----------


def address(groups: int, gap: int | None = None, end: str | None = None) -> str:
    """An address of so many groups, with `::` before the group `gap` counts to, and perhaps another end."""
    parts = [f"{n:x}" for n in range(1, groups + 1)] + ([end] if end else [])
    if gap is None:
        return ":".join(parts)
    return ":".join(parts[:gap]) + "::" + ":".join(parts[gap:])


BAD_PARTS = ["g", "12345", "00000", "FfF0", "0000", "١", "1 ", "-1", "+1", "1_0", "1.2", "1.2.3.4"]
BAD_IPV4 = ["1.2.3.4", "0.0.0.0", "255.255.255.255", "256.1.1.1", "1.1.1.256", "01.2.3.4", "1.2.3.04", "00.1.1.1",
            "1.2.3",
            "1.2.3.4.5", "1..3.4", "1.2.3.", ".1.2.3", "1.2.3.1000", "1.2.3.0255", "1.2.3.a", "1.2.3.١", "1.2.3.+4",
            "1.2.3.4 ",
            "."]
FUTURES = ["v1.a", "V1.a", "v.a", "v1.", "v1", "v", "vFf0.a", "vg.a", "v1g.a", "v1..", "v1.\n", "v1.a\n", "v1.a\nb",
           "v1.\r", "v1.a.b", "v1.[", "v1.a:b", "v١.a",
           "v1.é", "v1.%", "v1.a/b", " v1.a", "v 1.a"]
SCOPES = ["%", "%eth0", "%25eth0", "%a%b", "%a%", "%%", "%é", "%a/b", "% ", "%[", "%a:b"]


def hosts() -> Iterator[str]:
    yield from ("", ":", "::", ":::", "::::", "1", "1:2", "1::", "::1", ":1", "1:", "1::2::3", "::1::", "1:::2", "::1:",
                ":1::", "1::2:", ":1::2", "[::1", "::1]", "::1 ", " ::1", "::1/64", "example.org")
    for groups in range(1, 11):
        yield address(groups)
        yield address(groups) + ":"
        yield ":" + address(groups)
        for end in ("1.2.3.4", "1.2.3"):
            yield address(groups, None, end)
        for gap in {0, 1, groups // 2, groups - 1, groups}:
            yield address(groups, gap)
        yield address(groups, 0, "1.2.3.4")
        yield address(groups, groups, "1.2.3.4")
    for part in BAD_PARTS:
        yield address(7).replace("7", part) + ":8"
        yield f"::{part}"
        yield f"{part}::"
        yield f"::{part}:1"
    for ipv4 in BAD_IPV4:
        yield ipv4
        yield f"::{ipv4}"
        yield f"::ffff:{ipv4}"
    yield from ("1.2.3.4::", "1.2.3.4::1", "::1.2.3.4:1", ":1.2.3.4", "::1.2.3.4::", "1.2.3.4%a", "::1.2.3.4%a")
    # 45 characters is the most an address has; a scope is not counted.
    longest = "ffff:" * 6 + "255.255.255.255"
    yield from (longest, longest + "0", "f" + longest, longest + "%" + "a" * 50, "0" * 46, "::" + "0" * 44)
    yield from FUTURES
    for scope in SCOPES:
        yield "::1" + scope
        yield "1.2.3.4" + scope
    # Eight groups or one gap, with a character dropped, doubled or changed.
    rng = random.Random(64)
    for _ in range(160):
        text = rng.choice([address(8), address(7, rng.randrange(8)), address(6, None, "1.2.3.4"),
                           address(5, 2, "10.0.0.1"), "::", "1::", "::1%a", "v1f.a", "2001:db8::ff00:42:8329"])
        at = rng.randrange(len(text))
        yield text[:at] + rng.choice(["", "", text[at] * 2, ":", "::", ".", "0", "g", "%"]) + text[at + 1:]


# ---------- split links ----------

SPLITS = [
    "", "/", "//", "///", "////", "?", "#", ":", "a", "a:b", "https:", "https:a", "https:/a", "https://", "https:///a",
    "https:////a/b",
    # The start: C0 controls and spaces go, no other white space does; the end stays as it is.
    " https://a/", "\x00\x1f \x08https://a/", "\u00a0https://a/", "\x7fhttps://a/", "\x85https://a/", "\u3000//a/",
    "https://a/ ",
    "https://a/\x00", "https://a/b \t",
    # Tabs and line breaks go anywhere, other controls only from the start.
    "ht\ttps:/\r/a\n.org/b\t?c\r#d\n", "\t \nhttps://a", "https://a\x0bb/c", "https://a/\x0b\x0c", "https://a b/c d",
    # The scheme.
    "HTTPS://A/B", "a+-.1://h/", "1a://h/", "+a://h/", "a_b://h/", "a b://h/", ":a://h/", "é://h/", "aé://h/", "//h:80/",
    "h:80/",
    "a/b:c", "a?b:c", "a#b:c", "mailto:a@b", "MailTo:x?y#z", "\u212a://h/",
    # The network location ends at the first `/`, `?` or `#`; the fragment is cut before the query.
    "https://a?b", "https://a#b", "https://a?b/c#d", "https://a#b/c?d", "https://a/b#c?d#e", "https://a/b?c?d#e",
    "a?b?c", "a#b#c",
    "https://a/;p", "https://a\\b/c",
    # Host, port and user part.
    "https://H:80/", "https://h:/", "https://h:0", "https://h:00080/", "https://h:65535/", "https://h:65536/",
    "https://h:99999/",
    "https://h:-1/", "https://h:+1/", "https://h: 1/", "https://h:1_0/", "https://h:x/", "https://h:1:2/",
    "https://h:\u0661/",
    "https://h:" + "0" * 4298 + "80/", "https://h:" + "0" * 4299 + "80/", "https://:80/", "https://:/",
    "https://u@h/", "https://u:p@h:1/", "https://u:p@w@H:1/", "https://@h/", "https://@/", "https://@:1/", "https://U@/",
    "https://u:1/", "https://A%B/", "https://A%B%C:1/", "https://%A/", "https://ΑΣ/", "https://ΑΣ%ΑΣ/", "https://É:1/",
    "https://İ/",
    # Brackets.
    "https://[::1]/", "https://[::1]:80/", "https://[::1]:/", "https://[::1]80/", "https://[::1]x:80/",
    "https://[::1]:x/",
    "https://[::1]:1:2/", "https://[::1", "https://::1]/", "https://[/", "https://]/", "https://[]/", "https://][/",
    "https://a[::1]/",
    "https://u@[::1]/", "https://u@a[::1]/", "https://[::1]@h/", "https://[x]@h/", "https://[x]@v1.a/",
    "https://[x]@V1.a:80/",
    "https://u]@[::1/", "https://u]@[::1:443/", "https://u]@[::443/", "https://u[@::1]/", "https://[::1]]/",
    "https://[[::1]]/",
    "https://[::1%ETH0]/", "https://[::1%25ETH0]:1/", "https://[1.2.3.4]/", "https://[v1.A]:1/", "https://[V1.a]/",
    "https://[::FfFf]/",
    "https://[::1]?[", "https://a/[", "https://a?]", "[::1]", "https:[::1", "https:/[/", "https://u@[::1]:2@h/",
    "https://u@h@[::1]/",
    # Characters NFKC turns into a delimiter, in the host and elsewhere.
    "https://ex\uff1aorg/", "https://ex\uff0forg/", "https://ex\uff1forg/", "https://ex\uff03org/",
    "https://ex\uff20org/", "https://\u2100/",
    "https://\u2a74/", "https://\u2048/", "https://ex\uff0eorg/", "https://é\uff1a@h/", "https://é:1/", "https://é@h/",
    "https://a/\uff0f",
    "https://a?\uff1f", "https://ｅx/", "https:ex\uff1aorg/", "https://=\u0338/", "https://\u037e/",
]
SCHEMES = sorted({*up.uses_relative, *up.uses_netloc, *up.uses_params, *up.non_hierarchical, *up.uses_query,
                  *up.uses_fragment, "x", "HTTP", "git+ssh2"})


PARSED = ["https://a/b;c", "https://a/b;c;d", "https://a/b;", "https://a/;c", "https://a/b;c/d", "https://a/b;c/d;e",
          "https://a;b",
          ";", "a;b", "a;b/c", "a/b?c;d", "https://a/b;c?d#e;f", "https://a/b/", "https://[;"]


def split_calls() -> Iterator[Call]:
    for url in SPLITS:
        yield "urlsplit", [url]
    # The scheme of a link that has none: cleaned at both ends, and kept in its case.
    for scheme in ("https", "HTTP", " https\x00", "\u00a0a", "a\tb\n", "a b"):
        for url in ("//h/a", "http://h/a", "a", ""):
            yield "urlsplit", [url, scheme]
    for url in PARSED:
        yield "urlparse", [url]
    for scheme in SCHEMES:
        yield "urlparse", [f"{scheme}:/a/b;p" if scheme else "/a/b;p"]
        for path in ("", "/a", "a", "//a"):
            yield "urlunsplit", [scheme, "", path, "", ""]
    for scheme, netloc, path, query, fragment in itertools.product(
            ("", "https", "x"), ("", "h"), ("", "a", "/", "//a", "///"), ("", "q"), ("", "f")):
        yield "urlunsplit", [scheme, netloc, path, query, fragment]


# ---------- joined links ----------

RFC_BASE = "http://a/b/c/d;p?q"
RFC_LINKS = ["g:h", "g", "./g", "g/", "/g", "//g", "?y", "g?y", "#s", "g#s", "g?y#s", ";x", "g;x", "g;x?y#s", "", ".",
             "./", "..",
             "../", "../g", "../..", "../../", "../../g", "../../../g", "../../../../g", "/./g", "/../g", "g.", ".g",
             "g..", "..g",
             "./../g", "./g/.", "g/./h", "g/../h", "g;x=1/./y", "g;x=1/../y", "g?y/./x", "g?y/../x", "g#s/./x",
             "g#s/../x", "http:g"]
JOINS = [
    # An empty link on either side: the other as it is, unread.
    ("", "https://[/"), ("https://[/", ""), ("", ""), ("", "a/../b"), ("HTTP://A/../b", ""),
    # Refused: either link, once both are read.
    ("https://[/", "a"), ("https://a/", "//[/"), ("https://a/", "x://[/"), ("https://a/", "//\uff1a/"),
    # Another scheme, or one nothing is joined under: the link as it is, not written again.
    ("https://a/b", "HTTP://c/../d?"), ("https://a/b", "mailto:x"), ("mailto:x", "y"), ("mailto:x", "mailto:y"),
    ("x://a/b", "c"),
    ("https://a/b", "HTTPS:c"), ("https://a/b", "https:c"), ("https://a/b", "//c/../d?"), ("https://a/b", " \tc"),
    ("a/b", "c"),
    ("/a/b", "../c"), ("//h/a", "b"), ("https://a", "b"), ("https://a", "../b"), ("https:a/b", "c"),
    # No path: the base's, and its query unless the link has one. Parameters alone are a path.
    ("https://a/b;p?q#f", "?"), ("https://a/b;p?q#f", "#"), ("https://a/b;p?q#f", "?x"), ("https://a/b;p?q#f", "#x"),
    ("https://a/b;p?q#f", ";"), ("https://a/b;p?q#f", ";x"), ("https://a/b/;p", "c"), ("https://a/b;p/c;d", "?x"),
    ("https://a?q", "#x"),
    ("https://a/b?q", ";?x"), ("https://a/b/c", "d;e/f;g"), ("https://a/b;c/d", ";e"),
    # Empty segments: left out inside the joined path only, never at its ends or from the root.
    ("https://a/b//c", "d"), ("https://a/b/", "c//d"), ("https://a//b//c", "../d"), ("https://a/b", "/c//d"),
    ("https://a/b", "/c/..//d"),
    ("https://a/b", "c//"), ("https://a/b", "c///"), ("https://a//", "b"), ("https://a/b", ".//c"), ("a//b", "c"),
    ("https://a/b/c", "..//d"),
    # `.` and `..`, at the end and above the root.
    ("https://a/b/c/", ".."), ("https://a/b/c/", "../"), ("https://a/b/c/", "."), ("https://a/b/c", "d/."),
    ("https://a/b/c", "d/.."),
    ("https://a/b/c", "/.."), ("https://a/b/c", "/."), ("https://a/b/c", "/../.."), ("https://a/b/c", "/../x"),
    ("https://a/b/../c", "d"),
    ("https://a/b/c", "..."), ("https://a/b/c", "../../.."), ("https://a/b/c", "../../../"), ("a", ".."), ("a", "."),
    ("a", "../.."), ("a/b", ".."), ("https://a/b/c", "%2e%2e/d"), ("https://a/..", "b"), ("https://a/b/..", "c"),
    ("https://a/b/.", "c"),
    ("?q", "b"), ("https:", "b"), ("#f", "../b"), ("https:", ""),
    ("https://a/b;x/..", "c"), ("https://a/b/c", "..;x"), ("https://a/b/c", ".;x"), ("https://a/b/c", "d/..;x"),
    ("https://a/b/c", "é/../定"), ("https://a:80/b", "c"), ("https://u@a/b", "/c"),
]


def join_calls() -> Iterator[Call]:
    for link in RFC_LINKS:
        yield "urljoin", [RFC_BASE, link]
    for base, link in JOINS:
        yield "urljoin", [base, link]
    for scheme in SCHEMES:
        yield "urljoin", [f"{scheme}://h/a/b" if scheme else "//h/a/b", "c"]
        yield "urljoin", [f"{scheme}:/a/b;p" if scheme else "/a/b;p", "..;q"]  # `..` only where `;` is a mark


# ---------- links and ids ----------

ARXIV = ["2401.12345", "2401.1234", "2401.123", "2401.123456", "240.12345", "24011.2345", "2401-12345", "2401.12345v2",
         "2401.12345v",
         "2401.12345v12", "2401.12345v2v3", "2401.12345V2", "2401.12345v2x", "2401.12345x", "2401.12345.pdf",
         "2401.12345v1.pdf",
         "2401.12345.pdfv1", "2401.12345.PDF", "2401.12345.pdf.pdf", "2401.12345.pd", "2401.1234v5678",
         "٢٣٠١.٠٠٠٠١", "2401.1234５", "2401.12345v٢", "²401.12345", "2401．12345",
         "hep-th/9901001", "hep-th/9901001v3", "hep-th/9901001v3.pdf", "hep-th/990100", "hep-th/99010012",
         "math.AG/0601001",
         "math.Ag/0601001", "math.AGT/0601001", "math.A/0601001", "math./0601001", "Math.AG/0601001", "math.ＡG/0601001",
         "-hep/9901001",
         "h/9901001", "h-/9901001", "hep_th/9901001", "é/9901001", "/9901001", "hep-th9901001", "hep-th/٠٩٠١٠٠١",
         "math.AG.AG/0601001",
         "math.AG0601001", "2401/1234567", ""]
ZULIP = ["narrow/a/near/5", "narrow/near/5", "narrow//near/5", "narrow/near/near/5", "narrow/a/near/5/near/6",
         "narrow/a/near/", "narrow/a/near/5 ",
         "narrow/a/near/5x", "narrow/a/near/x5", "narrow/a/near5", "narrow/a/NEAR/5", "narrow/a/near/٥5",
         "narrow/a/near/5²", "narrow/a/near/5/",
         "narrow/a/near//5", "narrow", "narrow/", "Narrow/a/near/5", "xnarrow/a/near/5", "narrow/a b?c#d/near/5",
         "narrow/é/near/5",
         "narrow/near/", "narrow/5", "narrow/a/anear/5", ""]
LINKS = [
    # The link's two ends: every Unicode white space, then C0 controls at the start alone.
    " https://a/b ", "\u3000\u00a0https://a/b\u2003\x85", "\x1f\x1chttps://a/b\x1f", "\x00https://a/b\x00",
    "\u3000\x00 https://a/b", "\x00\u3000https://a/b",
    "\u200bhttps://a/b", "\ufeffhttps://a/b",
    # Scheme, host and default port.
    "HTTPS://EXAMPLE.org/A", "//a.org/b", "ftp://a.org:443/b", "ftp://a.org:80/b", "http://a.org:80/b",
    "http://a.org:443/b", "https://a.org:80/b",
    "https://a.org:443/b", "//a.org:443/b", "//a.org:80/b", "http://a.org:80:80/b", "https://a.org:443:443:443/b",
    "https://a.org:443:80:443/b",
    "https://a.org:0443/b", "https://a.org:/b", "https://a.org:443:/b", "https://a443/b", "https://u:443@a.org/b",
    "https://U:P@A.org/b",
    "https://a.org:４43/b", "https://ΑΣ/", "https://ΑΣ.org/", "https://İ.org/", "https://ß.org/", "https://\u212a.org/",
    "https://ǅ/",
    # No host, or no host once the port is gone.
    "", " ", "/a", "a", "https:a", "https:/a", "https:///a", "https://:443/", "https://:443:443/", "http://:80",
    "http://:443/", "https://:80/", "//:443",
    "https://?a", "https://#a", "mailto:a@b", "javascript:alert(1)", "https://@/", "https:// /",
    # Refused once it is written again, and links that are not.
    "https://u]@[::443/", "https://u]@[::1:443/", "https://u]@[::443:443/", "http://u]@[::443/", "https://u]@[::1/",
    "https://[::1]:443/x", "https://[::1]:443:443/x",
    "https://[::1%A]/", "https://[V1.a]/", "https://u]@[1::443/", "https://u]@[1::2:443/", "https://[::1]:x/",
    # The path's end, and paths kept as they are.
    "https://a", "https://a/", "https://a//", "https://a/b/", "https://a/b//", "https://a/b /",
    "https://a/b/ \u3000/\x1c", "https://a/b\u200b/", "https://a/b\x00/",
    "https://a/ /", "https://a/ ?x", "https://a/b/?x", "https://a/b /#x", "https://a//b//c", "https://a/%2F/",
    "https://a/b;c/", "https://a/B%7e%zz", "https://a/./b/../c",
    "https://a/é ü",
    # The query, read and written again.
    "https://a/?", "https://a/?&", "https://a/?a", "https://a/?a=", "https://a/?=", "https://a/?=b",
    "https://a/?b=1&a=2&b=3", "https://a/?a=1;b=2", "https://a/?a=1&&b=2",
    "https://a/?q=a+b%20c%2B", "https://a/?q=%zz%4&r=%", "https://a/?q=%E2%82&r=%e9", "https://a/?q=é&%C3%A9=1",
    "https://a/?q=~*'()!", "https://a/?q=a/b:c@d",
    "https://a/?q=%00%7f", "https://a/?a?b=c?d", "https://a/?q= a ", "https://a/?q=\u3000",
    # `utm_`, in any case, escaped or not, and what only looks like it.
    "https://a/?utm_source=x", "https://a/?UTM_Source=x&b=1", "https://a/?uTm_=x&utm_", "https://a/?utm=1",
    "https://a/?utm-a=1", "https://a/?%75tm%5Fa=1", "https://a/?utm%5fa",
    "https://a/?xutm_a=1", "https://a/?+utm_a=1", "https://a/?a=utm_b", "https://a/?ｕtm_a=1",
    "https://a/?a=1&utm_b=2;c=3", "https://a/?utm_a%3D1",
    # The fragment.
    "https://a/#b", "https://a/b#", "https://a/#narrow/x/near/5", "https://zulipchat.com/#narrow/x/near/5",
    "https://azulipchat.com/#narrow/x/near/5",
    "https://.zulipchat.com/#narrow/x/near/5", "https://a.b.zulipchat.com/#narrow/x/near/5",
    "https://A.ZulipChat.com/#narrow/X/near/5",
    "https://a.zulipchat.com:443/#narrow/x/near/5", "https://a.zulipchat.com:8443/#narrow/x/near/5",
    "http://a.zulipchat.com:443/#narrow/x/near/5",
    "https://u@a.zulipchat.com/#narrow/x/near/5", "https://a.zulipchat.com./#narrow/x/near/5",
    "https://a.zulipchat.com/x/?utm_a=1&b#narrow/x/near/5",
    "https://a.zulipchat.com/#narrow/x\x00", "https://a.zulipchat.com/#nar\nrow/x/near/5\n",
    "ftp://a.zulipchat.com/#narrow/x/near/5",
    # Papers: hosts, folders, and links that are one only once normalised.
    "http://arxiv.org/abs/2401.12345", "https://ArXiv.org/abs/2401.12345", "https://www.arxiv.org/abs/2401.12345",
    "https://export.arxiv.org/abs/2401.12345",
    "https://xarxiv.org/abs/2401.12345", "https://arxiv.org:443/abs/2401.12345", "http://arxiv.org:80/abs/2401.12345",
    "https://arxiv.org:80/abs/2401.12345",
    "//arxiv.org/abs/2401.12345", "ftp://arxiv.org/abs/2401.12345", "https://u@arxiv.org/abs/2401.12345",
    "https://arxiv.org/pdf/2401.12345", "https://arxiv.org/html/2401.12345v1",
    "https://arxiv.org/ABS/2401.12345", "https://arxiv.org/ps/2401.12345", "https://arxiv.org/x/abs/2401.12345",
    "https://arxiv.org//abs/2401.12345", "https://arxiv.org/abs2401.12345",
    "https://arxiv.org/abs/2401.12345/", "https://arxiv.org/abs/2401.12345//", "https://arxiv.org/abs/2401.12345 /",
    "https://arxiv.org/abs/2401.12345\u3000", "https://arxiv.org/abs/2401.12345v2.pdf/",
    "https://arxiv.org/abs/2401.12345v2.pdf//", "https://arxiv.org/abs/2401.12345?utm_a=1#b",
    "https://arxiv.org/abs/2401.12345;x", "https://arxiv.org/abs/2401%2E12345",
    "https://ar\nxiv.org/abs/24\t01.12345", "https://arxiv.org", "https://arxiv.org/abs/",
    "https://huggingface.co/papers/2401.12345", "https://www.huggingface.co/papers/2401.12345/",
    "http://HuggingFace.co:80/papers/2401.1234", "https://huggingface.co/papers/2401.12345v1",
    "https://huggingface.co/papers/2401.12345.pdf", "https://huggingface.co/papers/2401.12345//",
    "https://huggingface.co/papers/hep-th/9901001", "https://huggingface.co/abs/2401.12345",
    "https://huggingface.co/papers/٢٣٠١.٠٠٠٠١", "https://huggingface.co/papers/2401.123456",
    "https://arxiv.org/papers/2401.12345", "https://export.huggingface.co/papers/2401.12345",
]


def link_calls() -> Iterator[Call]:
    links = [*LINKS, *(f"https://arxiv.org/abs/{paper}" for paper in ARXIV),
             *(f"https://a.zulipchat.com/#{fragment}" for fragment in ZULIP)]
    for link in links:
        yield "ids", [link]
    # On links as they come, not normalised.
    for link in links:
        if "arxiv" in link.lower() or "huggingface" in link.lower():
            yield "arxiv_id_from_url", [link]
        if "zulipchat" in link.lower():
            yield "zulip_message", [link]
    for link in ("https://[", "\u3000https://arxiv.org/abs/2401.12345\u3000",
                 "\u3000https://a.zulipchat.com/#narrow/a/near/5\u3000"):
        yield "arxiv_id_from_url", [link]
        yield "zulip_message", [link]


# ---------- random links ----------

HEADS = ["https://", "https://", "https://", "http://", "HTTPS://", "//", "ftp://", "svn+ssh://", "https:", "https:/",
         "", "x://", " https://",
         "\x00https://", "\u3000https://", "ht\ttps://"]
NETLOCS = ["a.org", "A.Org", "arxiv.org", "www.arxiv.org", "export.ARXIV.org", "huggingface.co", "x.zulipchat.com",
           "X.b.zulipchat.com", "[::1]", "u@a.org",
           "u:p@A.org", "é.org", "ΑΣ", "ΑΣ.org"]
NETLOC_PIECES = ["a", "B", ".", ":", ":80", ":443", ":443", ":80", ":8080", "@", "@", "[", "]", "[", "]", "::", "::1",
                 "1:2", "v1.a", "V1.", "%", "%25e", "1.2.3.4",
                 "\uff1a", "\uff0f", "\uff20", "é", "Σ", "\u0301", " ", "\u00a0", "０", "٣", "\t", "\\"]
PATHS = ["/abs/", "/pdf/", "/html/", "/papers/", "/", "//", "2401.12345", "2401.1234", "٢٣٠١.٠٠٠٠١", "hep-th/9901001",
         "math.AG/0601001", "v2", "v", ".pdf", "/", "/", " ",
         "\u2003", "\x85", "\x1c", "a", "B", ";", ";p", "%", "%2F", ".", "..", "/../", "/./", "é", "\x00", "\n", ":",
         "@", "[", "]"]
QUERY_PIECES = ["&", "&", "=", "=", "+", ";", "utm_", "UTM_", "uTm_a", "utm%5F", "%75tm_b", "utm", "a", "b", "é", "%",
                "%4", "%41", "%zz", "%E2%82", "%AC", "%e9", "%C3%A9",
                "%2B", "%26", "%3d", "%00", " ", "\u3000", "/", "?", ":", "\uff06", "\U0001f9ee", "'", "~"]
FRAGMENT_PIECES = ["narrow/", "narrow/", "near/", "/near/", "/near/", "5", "123", "٥", "/", "a", "Narrow/", "#", "?",
                   " ", "é", "\r", "\x1f", "."]
PAPER_PIECES = ["2401.", "2401", "12345", "1234", "7", ".", "hep", "-th", "math", ".AG", ".A", "/", "/9901001", "990100"]
NOISE = [" ", "\t", "\n", "\r", "\x00", "\x0b", "\x1c", "\x1f", "\x7f", "\x85", "\u00a0", "\u2028", "\u3000", "\u200b",
         "\ufeff", "%", "@", ":", "/", "[", "]", "#", "?"]


def _some(rng: random.Random, pieces: list[str], most: int) -> str:
    return "".join(rng.choice(pieces) for _ in range(rng.randrange(most + 1)))


def random_link(rng: random.Random) -> str:
    link = rng.choice(HEADS)
    if rng.randrange(3):
        link += rng.choice(NETLOCS) + rng.choice(["", "", "", ":443", ":80", ":443:443"])
    else:
        link += _some(rng, NETLOC_PIECES, 6)
    link += _some(rng, PATHS, 5)
    if rng.randrange(2):
        link += "?" + _some(rng, QUERY_PIECES, 8)
    if rng.randrange(2):
        link += "#" + _some(rng, FRAGMENT_PIECES, 6)
    if link and not rng.randrange(4):
        at = rng.randrange(len(link) + 1)
        link = link[:at] + rng.choice(NOISE) + link[at:]
    return link


def random_paper(rng: random.Random) -> str:
    """A link on a host that has papers, often one to a paper."""
    link = rng.choice(["https://arxiv.org/abs/", "https://arxiv.org/pdf/", "http://www.arxiv.org:80/html/",
                       "https://huggingface.co/papers/"])
    link += rng.choice(["2401.12345", "2401.1234", "٢٣٠١.٠٠٠٠١", "hep-th/9901001", "math.AG/0601001",
                        _some(rng, PAPER_PIECES, 5)])
    return link + _some(rng, ["v2", "v", "v٣", ".pdf", ".pdf", "/", "/", "1", "x", " "], 3)


def random_message(rng: random.Random) -> str:
    """A link into a Zulip site, often one to a message."""
    link = rng.choice(["https://a.zulipchat.com", "https://A.b.ZulipChat.com:443", "https://zulipchat.com",
                       "//u@a.zulipchat.com"])
    return link + "/#narrow/" + _some(rng, FRAGMENT_PIECES, 3) + rng.choice(["/near/", "/near/", "near/"]) \
        + rng.choice(["5", "123", "٥", ""]) + _some(rng, FRAGMENT_PIECES, 1)


def random_relative(rng: random.Random) -> str:
    """A link as a page has it, mostly relative."""
    if not rng.randrange(4):
        return random_link(rng)
    path = _some(rng, ["..", "..", ".", "/", "/", "/", "a", "b", ";", ";p", "", "//", "...", "%2e", ":", "é"], 8)
    return path + rng.choice(["", "", "?", "?x=1"]) + rng.choice(["", "", "#", "#f"])


def random_host(rng: random.Random) -> str:
    return _some(rng, [":", ":", ":", "::", "1", "ab", "FFFF", "0", "12345", "g", "1.2.3.4", "1.2.3", "255", ".", "%",
                       "%e", "v", "v1.", "é", " "], 12)


def random_bytes(rng: random.Random) -> str:
    return _some(rng, FIRST + SECOND + ["80", "80", "bf", "a9", "e2", "82", "ac", "61"], 11)


def random_raw(rng: random.Random) -> str:
    """Bytes with `%`, hex digits and bytes that are no UTF-8 beside each other, in hex."""
    return _some(rng, ["25", "25", "25", "34", "31", "41", "66", "46", "67", "ff", "c3", "a9", "80", "2b", "00"], 12)


def random_calls(rng: random.Random, size: int) -> Iterator[Call]:
    """`size` calls of every function, on texts made of the pieces above."""
    for _ in range(size):
        yield "decode", [random_bytes(rng)]
        text = _some(rng, QUERY_PIECES + TEXTS, 6)
        yield "quote", [text, rng.choice(["", "/", "~()*!.'", ":/?#[]@!$&'()*+,;=%"])]
        yield "quote_plus", [text]
        text = _some(rng, QUERY_PIECES, 10)
        for name in ("unquote", "unquote_plus", "unquote_to_bytes", "parse_qsl", "parse_qsl_bytes"):
            yield name, [text]
        yield "unquote_bytes", [random_raw(rng)]
        yield "urlencode", [[[_some(rng, QUERY_PIECES, 3), _some(rng, QUERY_PIECES, 3)] for _ in range(rng.randrange(4))]]
        yield "bracketed_host", [random_host(rng)]
        yield "urlsplit", [random_link(rng), rng.choice(["", "", "https", " X\t"])]
        yield "urlunsplit", [rng.choice(SCHEMES), rng.choice(["", "", "h"]), _some(rng, PATHS, 3), rng.choice(["", "q"]),
                             rng.choice(["", "f"])]
        yield "urlparse", [random_link(rng)]
        yield "urljoin", [rng.choice([random_link(rng), "https://h/" + random_relative(rng)]), random_relative(rng)]
        yield "arxiv_id_from_url", [random_paper(rng)]
        yield "zulip_message", [random_message(rng)]
        yield "ids", [rng.choice([random_link, random_link, random_paper, random_message])(rng)]


# ---------- the file ----------


def calls() -> Iterator[Call]:
    yield from decode_calls()
    yield from quote_calls()
    yield from unquote_calls()
    yield from query_calls()
    for host in dict.fromkeys(hosts()):
        yield "bracketed_host", [host]
    yield from split_calls()
    yield from join_calls()
    yield from link_calls()
    yield from random_calls(random.Random(64), 150)


def contents() -> dict[str, bytes]:
    check_facts()
    lines = dict.fromkeys(f"{name}\t{dumps(args)}\t{answer(name, args)}\n" for name, args in calls())  # each once
    return {"links.txt": "".join(lines).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/link_goldens.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"link_goldens: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # other scripts' goldens are there too
    if remove:
        print(f"link_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"link_goldens: missing or stale: {', '.join(stale)} (run python3.12 lean/scripts/link_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

"""Atom feed of the newest items, written to data/feed.xml and served as /feed.xml."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

ATOM_NS = "http://www.w3.org/2005/Atom"
FEED_LIMIT = 50
# Characters XML 1.0 does not allow: control characters other than tab, newline and carriage
# return, lone surrogates, U+FFFE and U+FFFF. ElementTree writes them as they are, and a feed
# reader then rejects the whole file, so they are left out of every text and attribute.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def xml_safe(text: str) -> str:
    return _NOT_XML.sub("", text)


def entries(items: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """(lead, every item) of each entry, newest first: one entry per group of related items
    (items with the same `group`), placed by its newest item, and one per other item."""
    out: list[tuple[str | None, list[dict[str, Any]]]] = []
    groups: dict[str, list[dict[str, Any]]] = {}
    for i in items:
        g = i.get("group")
        if not g:
            out.append((None, [i]))
        elif g in groups:
            groups[g].append(i)
        else:
            groups[g] = [i]
            out.append((g, groups[g]))
    # The lead is the item named by `group`; if it is missing, the oldest item.
    return [(next((m for m in ms if m["id"] == g), ms[-1]) if g else ms[0], ms) for g, ms in out]


def build_atom(items: list[dict[str, Any]], site: dict[str, str]) -> str:
    ET.register_namespace("", ATOM_NS)

    def el(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> ET.Element:
        e = ET.SubElement(parent, f"{{{ATOM_NS}}}{tag}", {k: xml_safe(v) for k, v in attrs.items()})
        if text is not None:
            e.text = xml_safe(text)
        return e

    site_url = site.get("url", "").rstrip("/") + "/"
    title = site.get("title", "AI and formalization news")
    newest = entries(items)[:FEED_LIMIT]
    feed = ET.Element(f"{{{ATOM_NS}}}feed")
    el(feed, "id", site_url)
    el(feed, "title", f"{title} (Beneficial AI Foundation)")
    el(feed, "subtitle", "New papers, proof assistant updates (Lean, Isabelle, Rocq and more), and writing on AI for formal verification.")
    # Newest item time, not the run time, so an unchanged run leaves the file unchanged.
    el(feed, "updated", max((m["fetched"] for _, ms in newest for m in ms), default="1970-01-01T00:00:00Z"))
    el(feed, "link", href=site_url, rel="alternate", type="text/html")
    el(feed, "link", href=site_url + "feed.xml", rel="self", type="application/atom+xml")
    author = el(feed, "author")
    el(author, "name", "Beneficial AI Foundation")
    for i, members in newest:
        entry = el(feed, "entry")
        el(entry, "id", i["url"])
        el(entry, "title", i["title"])
        el(entry, "link", href=i["url"], rel="alternate")
        el(entry, "published", i["published"])
        others = [m for m in members if m is not i]
        # A group's entry changes whenever an item joins it, even one published earlier, so
        # its update time is the newest fetch time among its items.
        el(entry, "updated", max(m["fetched"] for m in members) if others else i["published"])
        for name in i.get("authors", [])[:5] or [i["source"]]:
            a = el(entry, "author")
            el(a, "name", name)
        el(entry, "category", term=i["type"])
        summary = i.get("summary") or i.get("source_text") or ""
        note = i["source"] + (f", and {len(others)} related item{'s' if len(others) != 1 else ''}" if others else "")
        if summary or others:
            el(entry, "summary", f"{summary} ({note})" if summary else f"({note})", type="text")
        if others:  # every related item stays reachable from the feed
            lines = [f"{summary} ({i['source']})" if summary else i["title"], "", "Related items:"]
            lines += [f"- {m['title']} ({m['source']}): {m['url']}" for m in others]
            el(entry, "content", "\n".join(lines), type="text")
    ET.indent(feed, space=" ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(feed, encoding="unicode") + "\n"

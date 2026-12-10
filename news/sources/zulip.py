"""Lean Zulip (optional): one item per new topic in a list of channels. Needs ZULIP_EMAIL
and ZULIP_API_KEY, the address and key of a Zulip bot.

Announcement channels keep every new topic. Discussion channels set `min_messages` and
`min_people`, so only busy topics count, like the points threshold on Hacker News: a topic
below them is left out (not marked seen) and can qualify on a later run.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import quote

from news.config import Source
from news.net import FetchError
from news.sources import FetchContext, SourceResult, entry_warnings
from news.util import LINK_LIMIT, clip, make_item, plain, quoted, strip_html, unwritable_text, writable

DEFAULT_SITE = "https://leanprover.zulipchat.com"

# Given a channel and a topic, return the topic's first message, or None if it has none.
FirstMessage = Callable[[str, str], "dict[str, Any] | None"]


def channels_of(source: Source) -> list[str]:
    return [str(c) for c in (source.param("channels") or [source.param("channel", "General announcements")])]


def fetch(source: Source, ctx: FetchContext) -> SourceResult:
    email = os.environ.get("ZULIP_EMAIL")
    key = os.environ.get("ZULIP_API_KEY")
    if not email or not key:
        raise FetchError("ZULIP_EMAIL and ZULIP_API_KEY are not set")
    api = source.param("site", DEFAULT_SITE).rstrip("/") + "/api/v1/messages"

    def get(narrow: list[dict[str, str]], **params: Any) -> dict[str, Any]:
        params.update(apply_markdown="false", narrow=json.dumps(narrow))
        resp = ctx.http.get(api, params=params, conditional=False, auth=(email, key))
        return _reply(resp.content)

    def first_message(channel: str, topic: str) -> dict[str, Any] | None:
        narrow = [{"operator": "channel", "operand": channel}, {"operator": "topic", "operand": topic}]
        msgs = get(narrow, anchor="oldest", num_before=0, num_after=1).get("messages") or []
        return msgs[0] if msgs else None

    replies: dict[str, dict[str, Any]] = {}
    errors = []
    for channel in channels_of(source):
        try:
            replies[channel] = get([{"operator": "channel", "operand": channel}], anchor="newest",
                                   num_before=int(source.param("messages", 1000)), num_after=0)
        except FetchError as e:  # for example a renamed channel: report it, keep the others
            if e.kind == "out_of_time":
                raise  # the source fails and is fetched in full on the next run
            errors.append(f"{channel}: {e}")
    if not replies:
        raise FetchError("every Zulip channel failed: " + "; ".join(errors[:3]))
    problems: list[str] = []
    items = select(source, replies, ctx.now, first_message, problems)
    warnings = [clip(f"{len(errors)} channel(s) failed, first: {errors[0]}", 200)] if errors else []
    return SourceResult(items=items, http_status=200, warnings=warnings + entry_warnings(problems))


def _reply(content: bytes) -> dict[str, Any]:
    """The reply as an object, or a FetchError in our own words; Zulip's own error message (its
    `msg`) is kept when it gives one, as the server's words (`plain`: its line breaks and other
    control characters escaped, at most 200 characters)."""
    try:
        data = json.loads(content)
    except ValueError as e:
        raise FetchError("Zulip response is not JSON") from e
    if not isinstance(data, dict):
        raise FetchError("unexpected Zulip response")
    if data.get("result") != "success":
        msg = data.get("msg")
        raise FetchError(f"Zulip error: {plain(msg, 200)}" if isinstance(msg, str) and msg else "Zulip error")
    return data


def _zulip_hash(text: str) -> str:
    """Zulip's narrow URLs percent-encode and then use '.' in place of '%'."""
    return quote(text, safe="").replace(".", "%2E").replace("%", ".")


def _text(message: dict[str, Any]) -> str:
    """Message text without HTML, with mentions (@**Name**, @_**Name|12**) reduced to the name.
    Links written as <https://...> keep their address (as tags, strip_html would drop them)."""
    content = re.sub(r"<(https?://[^\s<>]+)>", r"\1", str(message.get("content") or ""))
    return re.sub(r"@_?\*\*([^*|]+)(?:\|\d+)?\*\*", r"\1", strip_html(content))


# Zulip's own system bots. When a topic moves to another channel, Notification Bot leaves
# "This topic was moved to #**...** by ..." as the only message in the old topic, which
# would otherwise look like a new topic; it also posts notices such as "marked this topic
# as resolved". Welcome Bot greets new members.
SYSTEM_BOTS = ("Notification Bot", "Welcome Bot")
SYSTEM_BOT_EMAILS = ("notification-bot@", "welcome-bot@")


def is_system_notice(message: dict[str, Any]) -> bool:
    email = str(message.get("sender_email") or "").lower()
    return message.get("sender_full_name") in SYSTEM_BOTS or email.startswith(SYSTEM_BOT_EMAILS)


def select(source: Source, replies: dict[str, dict[str, Any]], now: datetime,
           first_message: FirstMessage | None = None, problems: list[str] | None = None) -> list[dict[str, Any]]:
    """One item per topic that started within `lookback_hours` and has at least
    `min_messages` messages from `min_people` people in the window.

    A topic whose name cannot be written as UTF-8 (a lone surrogate in the JSON reply) is skipped
    before its first message is looked up; one whose channel's display name (from that first
    message) cannot be written is skipped before its link is built. Either adds a line to
    `problems` when that is given: the link quotes both names, so it could not be built.

    Each reply holds a channel's newest messages, so a long-quiet topic with a new reply
    looks new. `first_message` looks up the real start of each topic that qualifies; the
    saved test replies have none and are taken as they are.
    """
    site = source.param("site", DEFAULT_SITE).rstrip("/")
    min_messages = int(source.param("min_messages", 1))
    min_people = int(source.param("min_people", 1))
    lookback = source.param("lookback_hours")
    since = (now - timedelta(hours=float(lookback))).timestamp() if lookback else None
    busy_only = min_messages > 1 or min_people > 1
    items = []
    for channel, data in replies.items():
        topics: dict[str, list[dict[str, Any]]] = {}
        for m in sorted(data.get("messages") or [], key=lambda m: m.get("id", 0)):
            if is_system_notice(m):
                continue  # neither a topic of its own nor a message that counts
            topics.setdefault(m.get("subject") or "", []).append(m)
        for topic, msgs in topics.items():
            first = msgs[0]
            if since is not None and (first.get("timestamp") or 0) < since:
                continue
            if unwritable_text(topic):  # checked before the topic is looked up or quoted
                _skip_topic(problems, channel, topic)
                continue
            people = len({m.get("sender_id") or m.get("sender_full_name") for m in msgs})
            if len(msgs) < min_messages or people < min_people:
                continue
            if first_message is not None:
                real = first_message(channel, topic)
                if real is not None and is_system_notice(real) and real.get("timestamp", 0) >= (since or 0):
                    real = first  # a topic the bot started: its first message from a person counts
                if real is None or real.get("id") != first.get("id"):
                    if real is None or (since is not None and (real.get("timestamp") or 0) < since):
                        continue  # an older topic with new replies, not a new one
                    first = real
            if unwritable_text(str(first.get("display_recipient") or channel)):
                _skip_topic(problems, channel, topic)
                continue
            text = _text(first)
            if busy_only:
                text = f"Discussed on the Lean Zulip in #{channel}: {len(msgs)} messages from {people} people. {text}"
            stream = f"{first.get('stream_id')}-{_zulip_hash(str(first.get('display_recipient') or channel))}"
            ts = first.get("timestamp")
            items.append(
                make_item(
                    source_id=source.id,
                    source_name=source.name,
                    type_=source.type,
                    title=topic or _text(first)[:120],
                    url=f"{site}/#narrow/channel/{stream}/topic/{_zulip_hash(topic)}/near/{first.get('id')}",
                    published=datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None,
                    fetched=now,
                    authors=[first["sender_full_name"]] if first.get("sender_full_name") else [],
                    text=text,
                )
            )
    return items


def _skip_topic(problems: list[str] | None, channel: str, topic: str) -> None:
    if problems is not None:
        # The channel is the config's name; the topic is the reply's, so it is quoted.
        problems.append(f"topic {quoted(topic, LINK_LIMIT)} in #{writable(channel)}: a name cannot be written as UTF-8")


def parse(source: Source, content: bytes, now: datetime) -> list[dict[str, Any]]:
    """Parse saved replies: a JSON object mapping each channel to its `GET /messages` reply,
    or a single reply for a source with one channel."""
    try:
        data = json.loads(content)
    except ValueError as e:
        raise FetchError("Zulip response is not JSON") from e
    if isinstance(data, dict) and "result" in data:
        data = {channels_of(source)[0]: data}
    if not isinstance(data, dict):
        raise FetchError("Zulip fixture is not a JSON object")
    return select(source, {ch: _reply(json.dumps(r).encode()) for ch, r in data.items()}, now)

"""A private podcast feed: RSS 2.0 with the iTunes and Podcasting 2.0 namespaces.

The feed sets <itunes:block>Yes</itunes:block> so it stays out of podcast directories;
it is meant to be added to a podcast app by its (unguessable) URL. Each item can point at
its Podcasting 2.0 JSON chapters and its WebVTT transcript.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime

__all__ = ["FeedChannel", "FeedItem", "ITUNES_NS", "PODCAST_NS", "build_rss"]

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
PODCAST_NS = "https://podcastindex.org/namespace/1.0"
ATOM_NS = "http://www.w3.org/2005/Atom"


@dataclass
class FeedChannel:
    title: str
    link: str
    description: str
    language: str = "en"
    author: str = "Reddit Listener"
    image_url: str | None = None   # square artwork, 1400-3000 px for most apps
    self_url: str | None = None    # the feed's own URL (atom:link rel="self")
    explicit: bool = False


@dataclass
class FeedItem:
    guid: str
    title: str
    description: str
    pub_date: datetime               # naive datetimes are taken as UTC
    enclosure_url: str
    enclosure_length: int            # bytes
    enclosure_type: str = "audio/mpeg"
    duration_s: float | None = None
    link: str | None = None          # the episode's page in the web app
    chapters_url: str | None = None  # Podcasting 2.0 JSON chapters
    transcript_url: str | None = None  # WebVTT
    image_url: str | None = None


# Characters XML 1.0 does not allow at all (they cannot even be escaped).
_INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")


def _clean(value: object) -> str:
    return _INVALID_XML.sub("", str(value))


def _text(value: object) -> str:
    return _clean(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attr(value: object) -> str:
    return (_text(value).replace('"', "&quot;").replace("\n", "&#10;").replace("\r", "&#13;")
            .replace("\t", "&#9;"))


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _rfc2822(value: datetime) -> str:
    """"Wed, 02 Dec 2026 19:50:00 GMT" (or with a numeric offset for other zones)."""
    value = _aware(value)
    utc = value.utcoffset() == timezone.utc.utcoffset(None)
    return format_datetime(value.astimezone(timezone.utc) if utc else value, usegmt=utc)


def _element(name: str, text: object | None = None, **attrs: object) -> str:
    attributes = "".join(f' {key}="{_attr(value)}"' for key, value in attrs.items() if value is not None)
    if text is None:
        return f"<{name}{attributes}/>"
    return f"<{name}{attributes}>{_text(text)}</{name}>"


def build_rss(channel: FeedChannel, items: Iterable[FeedItem]) -> str:
    """Render the feed as an XML string (items in the order given, usually newest first)."""
    items = list(items)
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           f'<rss version="2.0" xmlns:itunes="{ITUNES_NS}" xmlns:podcast="{PODCAST_NS}" '
           f'xmlns:atom="{ATOM_NS}">',
           "  <channel>"]

    def add(line: str, depth: int = 2) -> None:
        out.append("  " * depth + line)

    add(_element("title", channel.title))
    add(_element("link", channel.link))
    add(_element("description", channel.description))
    add(_element("language", channel.language))
    add(_element("generator", "Reddit Listener"))
    if items:
        add(_element("lastBuildDate", _rfc2822(max(_aware(item.pub_date) for item in items))))
    if channel.self_url:
        add(_element("atom:link", href=channel.self_url, rel="self", type="application/rss+xml"))
    add(_element("itunes:author", channel.author))
    add(_element("itunes:summary", channel.description))
    add(_element("itunes:explicit", "true" if channel.explicit else "false"))
    add(_element("itunes:block", "Yes"))
    if channel.image_url:
        add(_element("itunes:image", href=channel.image_url))
        add("<image>")
        add(_element("url", channel.image_url), 3)
        add(_element("title", channel.title), 3)
        add(_element("link", channel.link), 3)
        add("</image>")

    for item in items:
        if int(item.enclosure_length) < 0:
            raise ValueError(f"enclosure_length must not be negative (item {item.guid!r})")
        add("<item>")
        add(_element("guid", item.guid, isPermaLink="false"), 3)
        add(_element("title", item.title), 3)
        add(_element("description", item.description), 3)
        add(_element("itunes:summary", item.description), 3)
        add(_element("pubDate", _rfc2822(item.pub_date)), 3)
        if item.link:
            add(_element("link", item.link), 3)
        add(_element("enclosure", url=item.enclosure_url, length=int(item.enclosure_length),
                     type=item.enclosure_type), 3)
        if item.duration_s is not None:
            add(_element("itunes:duration", int(round(item.duration_s))), 3)
        add(_element("itunes:episodeType", "full"), 3)
        add(_element("itunes:explicit", "true" if channel.explicit else "false"), 3)
        if item.image_url:
            add(_element("itunes:image", href=item.image_url), 3)
        if item.chapters_url:
            add(_element("podcast:chapters", url=item.chapters_url, type="application/json+chapters"), 3)
        if item.transcript_url:
            add(_element("podcast:transcript", url=item.transcript_url, type="text/vtt",
                         language=channel.language), 3)
        add("</item>")

    out += ["  </channel>", "</rss>", ""]
    return "\n".join(out)

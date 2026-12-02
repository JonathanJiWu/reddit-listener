"""The private podcast feed: RSS 2.0 with the iTunes and Podcasting 2.0 namespaces."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from listener.feed import ITUNES_NS, PODCAST_NS, FeedChannel, FeedItem, build_rss  # noqa: E402

NS = {"itunes": ITUNES_NS, "podcast": PODCAST_NS, "atom": "http://www.w3.org/2005/Atom"}


def _channel(**overrides) -> FeedChannel:
    values = dict(title="Reddit Listener", link="http://localhost:8000/",
                  description="Digests of Reddit threads, read aloud.", language="en",
                  author="Reddit Listener", image_url="http://localhost:8000/static/cover.png",
                  self_url="http://localhost:8000/feed/abc123.xml")
    values.update(overrides)
    return FeedChannel(**values)


def _item(n: int = 1, **overrides) -> FeedItem:
    values = dict(
        guid=f"episode-{n}",
        title=f"Episode {n}",
        description=f"What people said in thread {n}.",
        pub_date=datetime(2026, 12, n, 19, 50, tzinfo=timezone.utc),
        enclosure_url=f"http://localhost:8000/media/{n}/episode.mp3",
        enclosure_length=1234567 + n,
        duration_s=612.4,
        link=f"http://localhost:8000/digests/{n}",
        chapters_url=f"http://localhost:8000/media/{n}/episode.chapters.json",
        transcript_url=f"http://localhost:8000/media/{n}/episode.vtt",
    )
    values.update(overrides)
    return FeedItem(**values)


def _parse(xml: str) -> ET.Element:
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    return ET.fromstring(xml.encode("utf-8"))


def test_feed_has_required_channel_elements():
    xml = build_rss(_channel(), [_item(2), _item(1)])
    assert f'xmlns:itunes="{ITUNES_NS}"' in xml
    assert 'xmlns:podcast="https://podcastindex.org/namespace/1.0"' in xml
    rss = _parse(xml)
    assert rss.tag == "rss" and rss.get("version") == "2.0"
    channel = rss.find("channel")
    assert channel.findtext("title") == "Reddit Listener"
    assert channel.findtext("link") == "http://localhost:8000/"
    assert channel.findtext("description") == "Digests of Reddit threads, read aloud."
    assert channel.findtext("language") == "en"
    assert channel.findtext("itunes:author", namespaces=NS) == "Reddit Listener"
    assert channel.findtext("itunes:explicit", namespaces=NS) == "false"
    assert channel.findtext("itunes:block", namespaces=NS) == "Yes"
    assert channel.find("itunes:image", NS).get("href") == "http://localhost:8000/static/cover.png"
    assert channel.find("image").findtext("url") == "http://localhost:8000/static/cover.png"
    self_link = channel.find("atom:link", NS)
    assert self_link.get("rel") == "self" and self_link.get("href").endswith("/feed/abc123.xml")
    # lastBuildDate is the newest item's date
    assert parsedate_to_datetime(channel.findtext("lastBuildDate")) == datetime(2026, 12, 2, 19, 50,
                                                                                 tzinfo=timezone.utc)


def test_feed_items():
    rss = _parse(build_rss(_channel(), [_item(2), _item(1)]))
    items = rss.findall("channel/item")
    assert [item.findtext("guid") for item in items] == ["episode-2", "episode-1"]  # order kept
    item = items[0]
    guid = item.find("guid")
    assert guid.get("isPermaLink") == "false"
    assert item.findtext("title") == "Episode 2"
    assert item.findtext("description") == "What people said in thread 2."
    pub = parsedate_to_datetime(item.findtext("pubDate"))
    assert pub == datetime(2026, 12, 2, 19, 50, tzinfo=timezone.utc)
    assert item.findtext("pubDate") == "Wed, 02 Dec 2026 19:50:00 GMT"
    enclosure = item.find("enclosure")
    assert enclosure.attrib == {"url": "http://localhost:8000/media/2/episode.mp3",
                                "length": "1234569", "type": "audio/mpeg"}
    assert item.findtext("itunes:duration", namespaces=NS) == "612"
    chapters = item.find("podcast:chapters", NS)
    assert chapters.get("url").endswith("/episode.chapters.json")
    assert chapters.get("type") == "application/json+chapters"
    transcript = item.find("podcast:transcript", NS)
    assert transcript.get("url").endswith("/episode.vtt")
    assert transcript.get("type") == "text/vtt"
    assert item.findtext("link") == "http://localhost:8000/digests/2"


def test_optional_elements_are_omitted():
    channel = _channel(image_url=None, self_url=None)
    item = _item(1, duration_s=None, link=None, chapters_url=None, transcript_url=None)
    rss = _parse(build_rss(channel, [item]))
    ch = rss.find("channel")
    assert ch.find("itunes:image", NS) is None and ch.find("image") is None
    assert ch.find("atom:link", NS) is None
    it = ch.find("item")
    for path in ("itunes:duration", "podcast:chapters", "podcast:transcript", "link"):
        assert it.find(path, NS) is None, path
    assert it.find("enclosure") is not None


def test_empty_feed_is_valid():
    rss = _parse(build_rss(_channel(), []))
    channel = rss.find("channel")
    assert channel.findall("item") == []
    assert channel.find("lastBuildDate") is None
    assert channel.findtext("itunes:block", namespaces=NS) == "Yes"


def test_xml_escaping_round_trips():
    nasty = 'Tom & Jerry <script>alert("x")</script> it\'s 100% > 5 ]]> & &amp;'
    url = "http://localhost:8000/media/1/episode.mp3?a=1&b=<2>&c=\"3\""
    channel = _channel(title=nasty, description=nasty, author='A "quoted" & <odd> author')
    item = _item(1, title=nasty, description=nasty + "\nsecond line", enclosure_url=url,
                 guid="id&<>\"'", chapters_url=url)
    xml = build_rss(channel, [item])
    assert "<script>" not in xml
    rss = _parse(xml)
    ch = rss.find("channel")
    assert ch.findtext("title") == nasty
    assert ch.findtext("itunes:author", namespaces=NS) == 'A "quoted" & <odd> author'
    it = ch.find("item")
    assert it.findtext("title") == nasty
    assert it.findtext("description") == nasty + "\nsecond line"
    assert it.findtext("guid") == "id&<>\"'"
    assert it.find("enclosure").get("url") == url
    assert it.find("podcast:chapters", NS).get("url") == url


def test_unicode_and_control_characters():
    title = "Café ☕ — “quotes” 😂 日本語"
    item = _item(1, title=title + "\x00\x07\x1b", description="tab\there")
    rss = _parse(build_rss(_channel(), [item]))
    it = rss.find("channel/item")
    assert it.findtext("title") == title  # characters XML 1.0 forbids are dropped
    assert it.findtext("description") == "tab\there"


def test_dates_naive_and_other_timezones():
    naive = _item(1, pub_date=datetime(2026, 12, 2, 8, 0))
    offset = _item(2, pub_date=datetime(2026, 12, 2, 8, 0, tzinfo=timezone(timedelta(hours=-5))))
    rss = _parse(build_rss(_channel(), [offset, naive]))
    dates = [parsedate_to_datetime(item.findtext("pubDate")) for item in rss.findall("channel/item")]
    assert dates[0] == datetime(2026, 12, 2, 13, 0, tzinfo=timezone.utc)
    assert dates[0].utcoffset() == timedelta(hours=-5)
    assert dates[1] == datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)  # naive is taken as UTC


def test_explicit_flag_and_duration_rounding():
    rss = _parse(build_rss(_channel(explicit=True), [_item(1, duration_s=59.6)]))
    ch = rss.find("channel")
    assert ch.findtext("itunes:explicit", namespaces=NS) == "true"
    assert ch.find("item").findtext("itunes:explicit", namespaces=NS) == "true"
    assert ch.find("item").findtext("itunes:duration", namespaces=NS) == "60"


def test_negative_enclosure_length_is_rejected():
    with pytest.raises(ValueError):
        build_rss(_channel(), [_item(1, enclosure_length=-1)])

"""Recognize Reddit thread URLs in all their common shapes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

REDDIT_HOSTS = {
    "reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com", "m.reddit.com",
    "i.reddit.com", "amp.reddit.com", "sh.reddit.com", "nm.reddit.com", "pay.reddit.com",
}
SHORT_HOSTS = {"redd.it", "www.redd.it"}
_ID = r"[a-z0-9]{2,12}"
_ID_RE = re.compile(rf"^{_ID}$")


@dataclass(frozen=True)
class RedditLink:
    kind: str  # "thread" | "comment" | "share" | "short"
    post_id: str | None
    comment_id: str | None
    subreddit: str | None
    url: str  # canonical https://www.reddit.com/... URL, or the original share URL
    needs_browser: bool = False  # share links can only be resolved by opening them in a browser
    sort: str | None = None

    @property
    def thread_url(self) -> str | None:
        if not self.post_id:
            return None
        sub = f"r/{self.subreddit}/" if self.subreddit else ""
        return f"https://www.reddit.com/{sub}comments/{self.post_id}/"


def parse_reddit_url(raw: str) -> RedditLink | None:
    """Parse a Reddit URL into its parts, or return None if it isn't a Reddit thread link."""
    text = (raw or "").strip().strip("<>\"'")
    if not text:
        return None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.I):
        text = "https://" + text.lstrip("/")
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    path = re.sub(r"\.json$", "", path)
    segments = [s for s in path.split("/") if s]
    query = dict(
        pair.split("=", 1) if "=" in pair else (pair, "") for pair in (parts.query or "").split("&") if pair
    )
    sort = query.get("sort") or None

    if host in SHORT_HOSTS:
        if segments and _ID_RE.match(segments[0].lower()):
            pid = segments[0].lower()
            return RedditLink("short", pid, None, None, f"https://www.reddit.com/comments/{pid}/", sort=sort)
        return None
    if host not in REDDIT_HOSTS:
        return None

    subreddit: str | None = None
    lower = [s.lower() for s in segments]
    # /r/{sub}/s/{share_id}
    if len(segments) >= 4 and lower[0] == "r" and lower[2] == "s":
        return RedditLink("share", None, None, segments[1], f"https://www.reddit.com{path}", needs_browser=True)
    if len(segments) >= 2 and lower[0] in ("r", "u", "user"):
        if lower[0] == "r":
            subreddit = segments[1]
        rest, rest_raw = lower[2:], segments[2:]
    else:
        rest, rest_raw = lower, segments
    if len(rest) >= 2 and rest[0] in ("comments", "gallery", "duplicates") and _ID_RE.match(rest[1]):
        post_id = rest[1]
        comment_id = None
        tail = rest[2:]
        # /comments/{id}/{slug}/{comment_id}/  or  /comments/{id}/comment/{comment_id}/  or /comments/{id}/_/{cid}
        if len(tail) >= 2 and _ID_RE.match(tail[1]):
            comment_id = tail[1]
        elif len(tail) == 1 and tail[0] == "comment":
            comment_id = None
        if comment_id and len(rest_raw) > 3 and rest_raw[2] not in ("comment", "_") and not _looks_like_slug(rest_raw[2]):
            comment_id = None
        canonical = f"https://www.reddit.com/{'r/' + subreddit + '/' if subreddit else ''}comments/{post_id}/"
        if comment_id:
            return RedditLink("comment", post_id, comment_id, subreddit, f"{canonical}_/{comment_id}/", sort=sort)
        return RedditLink("thread", post_id, None, subreddit, canonical, sort=sort)
    return None


def _looks_like_slug(segment: str) -> bool:
    return bool(re.match(r"^[\w%-]+$", segment))


def is_reddit_url(raw: str) -> bool:
    return parse_reddit_url(raw) is not None

"""Recognize Reddit thread URLs in all their common shapes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urlsplit

# The same rules as extension/lib/capture-core.js and the Android app's RedditUrls; all three are
# tested against contracts/reddit-urls.json.
REDDIT_HOST_RE = re.compile(r"^(?:(?:www|old|new|np|m|i|amp|sh)\.)?reddit\.com$")
SHORT_HOST_RE = re.compile(r"^(?:www\.)?redd\.it$")
_ID_RE = re.compile(r"^[a-z0-9]{1,13}$")
_PROFILE_PREFIXES = ("r", "u", "user")
_SUBREDDIT_RE = re.compile(r"^/?r/([A-Za-z0-9][A-Za-z0-9_]{1,20})/?$", re.I)
_USER_RE = re.compile(r"^/?(?:u|user)/([A-Za-z0-9_-]{3,20})/?$", re.I)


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


def _to_url(raw: str):
    text = (raw or "").strip().strip("<>\"'")
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    elif not re.match(r"^[a-z][a-z0-9+.-]*:", text, re.I):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return parts


def parse_reddit_url(raw: str) -> RedditLink | None:
    """Parse a Reddit URL into its parts, or return None if it isn't a Reddit thread link.

    Accepts thread and comment links on every Reddit host, redd.it short links and /s/ share
    links (which only a browser can resolve). Query strings and fragments are ignored.
    """
    parts = _to_url(raw) if isinstance(raw, str) else None
    if parts is None:
        return None
    host = parts.hostname.lower()
    segments = [s for s in (parts.path or "/").split("/") if s]
    if segments:
        segments[-1] = re.sub(r"\.json$", "", segments[-1], flags=re.I)
    query = dict(
        pair.split("=", 1) if "=" in pair else (pair, "") for pair in (parts.query or "").split("&") if pair
    )
    sort = query.get("sort") or None

    if SHORT_HOST_RE.match(host):
        pid = segments[0].lower() if segments else ""
        if len(segments) != 1 or not _ID_RE.match(pid):
            return None
        return RedditLink("short", pid, None, None, f"https://www.reddit.com/comments/{pid}/", sort=sort)
    if not REDDIT_HOST_RE.match(host):
        return None

    # /r/{sub}/s/{code} and /u/{name}/s/{code}: share links.
    if len(segments) >= 4 and segments[0].lower() in _PROFILE_PREFIXES and segments[2] == "s" and segments[3]:
        subreddit = segments[1] if segments[0].lower() == "r" else None
        path = "/" + "/".join(segments)
        return RedditLink("share", None, None, subreddit, f"https://www.reddit.com{path}", needs_browser=True)

    if len(segments) >= 2 and segments[0].lower() == "gallery":
        pid = segments[1].lower()
        if not _ID_RE.match(pid):
            return None
        return RedditLink("thread", pid, None, None, f"https://www.reddit.com/comments/{pid}/", sort=sort)

    subreddit = None
    if len(segments) >= 2 and segments[0].lower() == "comments":
        rest = segments[1:]
    elif len(segments) >= 4 and segments[0].lower() in _PROFILE_PREFIXES and segments[2].lower() == "comments":
        rest = segments[3:]
        if segments[0].lower() == "r":
            subreddit = segments[1]
    else:
        return None
    post_id = rest[0].lower()
    if not _ID_RE.match(post_id):
        return None
    # After the id: [], [slug], [slug, comment], ["comment", comment], [slug, "comment", comment], ["_", comment].
    after = rest[1:]
    marker = next((i for i, s in enumerate(after) if s.lower() == "comment"), -1)
    candidate = (after[marker + 1] if marker + 1 < len(after) else None) if marker >= 0 else \
        (after[1] if len(after) > 1 else None)
    comment_id = candidate.lower() if candidate and _ID_RE.match(candidate.lower()) else None
    canonical = f"https://www.reddit.com/{'r/' + subreddit + '/' if subreddit else ''}comments/{post_id}/"
    if comment_id:
        return RedditLink("comment", post_id, comment_id, subreddit, f"{canonical}_/{comment_id}/", sort=sort)
    return RedditLink("thread", post_id, None, subreddit, canonical, sort=sort)


@dataclass(frozen=True)
class BrowseTarget:
    kind: str  # "thread" | "share" | "subreddit" | "user" | "page" | "search" | "home"
    url: str


def browse_target(raw: str) -> BrowseTarget:
    """Where the "Go to" box should take you: a thread, r/name, u/name, any Reddit page, or a search.

    The web Browse page and the Android browser's address bar follow the same rules
    (contracts/browse-targets.json).
    """
    text = " ".join((raw or "").split())
    if not text:
        return BrowseTarget("home", "https://www.reddit.com/")
    link = parse_reddit_url(text)
    if link is not None:
        return BrowseTarget("share" if link.needs_browser else "thread", link.url)
    m = _SUBREDDIT_RE.match(text)
    if m:
        return BrowseTarget("subreddit", f"https://www.reddit.com/r/{m.group(1)}/")
    m = _USER_RE.match(text)
    if m:
        return BrowseTarget("user", f"https://www.reddit.com/user/{m.group(1)}/")
    if " " not in text and "." in text:
        parts = _to_url(text)
        host = parts.hostname.lower() if parts is not None else ""
        if REDDIT_HOST_RE.match(host):
            host = host if host in ("www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com") \
                else "www.reddit.com"
            query = f"?{parts.query}" if parts.query else ""
            return BrowseTarget("page", f"https://{host}{parts.path or '/'}{query}")
    return BrowseTarget("search", "https://www.reddit.com/search/?q=" + quote_plus(text))


def _looks_like_slug(segment: str) -> bool:
    return bool(re.match(r"^[\w%-]+$", segment))


def is_reddit_url(raw: str) -> bool:
    return parse_reddit_url(raw) is not None

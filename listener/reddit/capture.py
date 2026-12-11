"""Load and validate capture bundles (see docs/capture-format.md)."""

from __future__ import annotations

import json
import zlib
from typing import Any

BUNDLE_FORMAT = "forum-listener.capture.v1"
# Captures saved before the product was renamed from Reddit Listener say this. They are read the same way.
LEGACY_BUNDLE_FORMATS = ("reddit-listener.capture.v1",)
MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_INFLATED_BYTES = 256 * 1024 * 1024  # a gzip body is refused if it inflates past this


class CaptureError(ValueError):
    """A capture or imported file could not be understood. The message is shown to the user."""


def _is_listing(obj: Any) -> bool:
    return isinstance(obj, dict) and obj.get("kind") == "Listing" and isinstance(obj.get("data"), dict)


def _is_thread_response(obj: Any) -> bool:
    return (
        isinstance(obj, list) and len(obj) == 2 and _is_listing(obj[0]) and _is_listing(obj[1])
        and any(child.get("kind") == "t3" for child in obj[0]["data"].get("children", []) if isinstance(child, dict))
    )


def _post_of(listing_pair: list[Any]) -> dict[str, Any]:
    for child in listing_pair[0]["data"].get("children", []):
        if isinstance(child, dict) and child.get("kind") == "t3":
            return child.get("data") or {}
    raise CaptureError("The thread file has no post in it.")


def parse_bytes(data: bytes) -> Any:
    if len(data) > MAX_BUNDLE_BYTES:
        raise CaptureError("The file is larger than 64 MB.")
    if data[:2] == b"\x1f\x8b":
        try:
            inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
            data = inflater.decompress(data, MAX_INFLATED_BYTES + 1)
        except zlib.error as exc:
            raise CaptureError("The file looks gzip-compressed but could not be decompressed.") from exc
        if len(data) > MAX_INFLATED_BYTES or inflater.unconsumed_tail:
            raise CaptureError("The capture is larger than 256 MB once decompressed.")
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CaptureError(f"The file is not valid JSON ({exc.__class__.__name__}).") from exc


def coerce_bundle(obj: Any, *, source: str = "file_import") -> dict[str, Any]:
    """Accept a capture bundle or a raw saved thread (`/comments/{id}.json`) and return a valid bundle."""
    if _is_thread_response(obj):
        post = _post_of(obj)
        permalink = post.get("permalink") or f"/comments/{post.get('id')}/"
        return {
            "format": BUNDLE_FORMAT,
            "source": source,
            "captured_at": None,
            "url": f"https://www.reddit.com{permalink}",
            "requested_url": None,
            "post_id": post.get("id"),
            "focus_comment_id": None,
            "sort": None,
            "listings": [obj],
            "more_children": [],
            "unexpanded": [],
            "stats": {},
            "client": {"name": "file", "version": "0", "mode": "full"},
        }
    if isinstance(obj, dict) and obj.get("format") in (BUNDLE_FORMAT, *LEGACY_BUNDLE_FORMATS):
        listings = obj.get("listings")
        if not isinstance(listings, list) or not listings:
            raise CaptureError("The capture has no thread data (empty 'listings').")
        for n, pair in enumerate(listings):
            if not _is_thread_response(pair):
                raise CaptureError(f"listings[{n}] is not a Reddit thread response ([post_listing, comment_listing]).")
        more = obj.get("more_children") or []
        if not isinstance(more, list):
            raise CaptureError("'more_children' must be a list.")
        post = _post_of(listings[0])
        bundle = dict(obj)
        bundle.setdefault("post_id", post.get("id"))
        bundle["more_children"] = more
        bundle.setdefault("unexpanded", [])
        bundle.setdefault("stats", {})
        bundle.setdefault("client", {})
        bundle.setdefault("source", source)
        if not bundle.get("post_id"):
            raise CaptureError("The capture does not say which post it is (missing post_id).")
        if str(bundle["post_id"]) != str(post.get("id")):
            raise CaptureError("The capture's post_id does not match the post in its first listing.")
        return bundle
    if isinstance(obj, dict) and obj.get("format"):
        raise CaptureError(f"Unsupported capture format {obj.get('format')!r}.")
    if _is_listing(obj):
        raise CaptureError(
            "This looks like a single Reddit listing, not a thread. Save the JSON from "
            "reddit.com/comments/<id>.json, which contains both the post and its comments."
        )
    raise CaptureError(
        "Not a Reddit thread file. Use the capture extension, or open reddit.com/comments/<id>.json "
        "in your logged-in browser and save the page."
    )


def load_bundle_bytes(data: bytes, *, source: str = "file_import") -> dict[str, Any]:
    return coerce_bundle(parse_bytes(data), source=source)

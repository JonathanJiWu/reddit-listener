"""JSON views of digests, episodes, captures, jobs and devices for the apps (API v1).

The web pages and these payloads render through the same `DigestView`, so a sentence, a
citation number or a "who said it" label reads the same on a phone as in the browser. The
Android app parses these shapes; tests/test_api.py writes example payloads to
android/app/src/test/resources/contract/ so both sides are checked against the same files.
"""

from __future__ import annotations

from typing import Any

from listener.config import Settings
from listener.pipeline.options import LENGTH_MINUTES, DigestOptions
from listener.schemas import DigestDoc, Point, Script, Section, Sentence
from listener.store import Store
from listener.web.common import DigestView, job_payload, kind_label, relation_label, transcript, voice_label

API_VERSION = 1

# The preflight choices, with the labels both apps show.
OPTION_CHOICES: dict[str, list[dict[str, str]]] = {
    "length": [{"value": key, "label": label, "hint": f"about {LENGTH_MINUTES[key]} min"}
               for key, label in (("quick", "Quick"), ("standard", "Standard"), ("deep", "Deep dive"))],
    "style": [{"value": "narrator", "label": "One narrator", "hint": ""},
              {"value": "two_hosts", "label": "Two hosts", "hint": "a conversation"}],
    "names": [{"value": "main", "label": "Main participants", "hint": "others by role"},
              {"value": "roles", "label": "Never", "hint": "“a nurse”, “one commenter”"},
              {"value": "always", "label": "Always", "hint": ""}],
    "coverage": [{"value": "top", "label": "Top-scoring", "hint": ""},
                 {"value": "all", "label": "All captured", "hint": ""}],
    "review_gate": [{"value": "auto_hold", "label": "Make the audio right away, unless a check fails", "hint": ""},
                    {"value": "always_review", "label": "Let me review the digest first", "hint": ""}],
}
SPEAKER_LABELS = {"narrator": "", "host_a": "Host A", "host_b": "Host B"}


# ================================================================== digests
def sentence_payload(v: DigestView, s: Sentence, *, spoken: bool = False) -> dict[str, Any]:
    """One sentence: `text` is what to show (names filled in), `raw` is what to edit."""
    return {
        "id": s.id,
        "text": v.spoken(s) if spoken else v.plain(s),
        "raw": s.text,
        "cites": [{"source_id": cid, "n": n} for cid, n in v.cites(s)],
        "flags": [{"code": f.code, "severity": f.severity, "message": f.message, "source": f.source}
                  for f in s.flags],
        "severity": v.worst(s),
        "edited": s.edited,
        "generated": s.generated,
        "signpost": s.signpost,
        "verdict": s.verdict,
    }


def _quote_payload(v: DigestView, point: Point) -> dict[str, Any] | None:
    src = v.point_quote(point)
    if src is None:
        return None
    return {"source_id": src.id, "n": v.numbers.get(src.id), "text": src.quote, "who": v.who(src.author_key),
            "url": src.url, "score": src.score}


def point_payload(v: DigestView, point: Point) -> dict[str, Any]:
    position = v.doc.positions.get(point.position_id) if point.position_id else None
    show_relation = point.relation not in ("main", "answer")
    return {
        "id": point.id,
        "kind": point.kind,
        "kind_label": kind_label(point.kind),
        "relation": point.relation,
        "relation_label": relation_label(point.relation) if show_relation else "",
        "position": ({"id": position.id, "label": position.label, "count_phrase": position.count_phrase,
                      "authors": position.authors, "minority": position.minority} if position else None),
        "sentences": [sentence_payload(v, s) for s in point.sentences],
        "quote": _quote_payload(v, point),
        "sub_points": [point_payload(v, sp) for sp in point.sub_points],
    }


def section_payload(v: DigestView, section: Section) -> dict[str, Any]:
    return {
        "id": section.id,
        "kind": section.kind,
        "title": section.title,
        "intro": [sentence_payload(v, s) for s in section.intro],
        "points": [point_payload(v, p) for p in section.points],
        "stats_line": section.stats_line,
        "confidence": section.confidence,
        "locked": section.locked,
        "hidden": section.hidden,
    }


def script_payload(v: DigestView, script: Script | None) -> dict[str, Any] | None:
    if script is None:
        return None
    return {
        "style": script.style,
        "stale": script.stale,
        "word_count": script.word_count,
        "target_words": script.target_words,
        "minutes": round((script.word_count or 0) / 150),
        "chapters": [{
            "id": ch.id, "title": ch.title, "section_ids": ch.section_ids, "generated": ch.generated,
            "segments": [{"id": seg.id, "speaker": seg.speaker, "speaker_label": SPEAKER_LABELS.get(seg.speaker, ""),
                          "sentences": [sentence_payload(v, s, spoken=True) for s in seg.sentences]}
                         for seg in ch.segments],
        } for ch in script.chapters],
    }


def source_payload(v: DigestView, n: int, src: Any) -> dict[str, Any]:
    return {
        "n": n, "id": src.id, "comment_id": src.comment_id, "who": v.who(src.author_key),
        "author_key": src.author_key, "is_op": src.is_op, "kind": src.kind, "kind_label": kind_label(src.kind),
        "summary": src.summary, "quote": src.quote, "excerpt": src.excerpt, "score": src.score, "url": src.url,
        "created_utc": src.created_utc, "depth": src.depth, "expertise": src.expertise, "evidence": src.evidence,
    }


def checks_payload(v: DigestView) -> dict[str, Any] | None:
    ver = v.doc.verification
    if ver is None:
        return None
    return {
        "summary": ver.summary, "judge": ver.judge, "sentences_checked": ver.sentences_checked,
        "errors": ver.errors, "warnings": ver.warnings, "unsupported": ver.unsupported, "revised": ver.revised,
        "dropped": ver.dropped, "hold_audio": ver.hold_audio,
        "whole_digest": [{"code": f.code, "severity": f.severity, "message": f.message} for f in ver.whole_digest],
        "flagged": [{"location": loc, "location_label": v.location_label(loc), "in_script": loc.startswith("script:"),
                     "sentence_id": s.id, "severity": v.worst(s), "text": v.plain(s),
                     "messages": [f.message for f in s.flags]} for loc, s in v.flagged],
    }


def thread_payload(doc: DigestDoc) -> dict[str, Any]:
    t = doc.thread
    return {"post_id": t.post_id, "title": t.title, "subreddit": t.subreddit, "url": t.url, "author": t.author,
            "created_utc": t.created_utc, "captured_at": t.captured_at, "num_comments": t.num_comments,
            "flair": t.flair, "nsfw": t.nsfw, "locked": t.locked, "archived": t.archived}


def digest_payload(store: Store, meta: dict[str, Any], doc: DigestDoc) -> dict[str, Any]:
    """Everything the review screen needs, for one version of a digest."""
    v = DigestView(doc)
    latest = store.latest_episode(meta["id"])
    active = store.find_active_job(digest_id=meta["id"])
    snapshot = store.get_snapshot(doc.snapshot_id)
    newer = None
    if snapshot:
        newer = next((s for s in store.list_snapshots(snapshot["thread_id"])
                      if s["captured_at"] > snapshot["captured_at"]), None)
    read_only = meta["version"] != meta["current_version"]
    return {
        "id": meta["id"],
        "title": meta["title"],
        "status": meta["status"],
        "version": meta["version"],
        "current_version": meta["current_version"],
        "read_only": read_only,
        "created_at": meta["created_at"],
        "updated_at": meta["updated_at"],
        "snapshot_id": doc.snapshot_id,
        "thread": thread_payload(doc),
        "engine": doc.engine,
        "ai_written": doc.engine != "heuristic",
        "thread_type": doc.thread_type,
        "question": doc.question,
        "coverage_note": doc.coverage_note,
        "content_notes": list(doc.content_notes),
        "options": doc.options,
        "tldr": [sentence_payload(v, s) for s in doc.tldr],
        "tally": v.tally or None,
        "sections": [section_payload(v, s) for s in doc.sections],
        "script": script_payload(v, doc.script),
        "sources": [source_payload(v, n, src) for n, src in v.sources],
        "checks": checks_payload(v),
        "cost_usd": round(doc.cost.usd, 4),
        "new_contributions": len(doc.new_contribution_ids),
        "episode": episode_summary(store, latest) if latest else None,
        "episode_stale": bool(latest and latest["digest_version"] != meta["current_version"]),
        "active_job": job_payload(store, active) if active else None,
        "newer_snapshot": ({"id": newer["id"], "captured_at": newer["captured_at"],
                            "comment_count": newer["comment_count"]} if newer else None),
        "web_path": f"/digests/{meta['id']}",
    }


def version_payload(row: dict[str, Any], current: int) -> dict[str, Any]:
    return {"version": row["version"], "edited_by": row["edited_by"], "note": row.get("note"),
            "created_at": row["created_at"], "current": row["version"] == current}


# ================================================================= episodes
def episode_summary(store: Store, ep: dict[str, Any]) -> dict[str, Any]:
    playback = store.get_playback(ep["id"])
    return {
        "id": ep["id"],
        "digest_id": ep["digest_id"],
        "digest_version": ep["digest_version"],
        "title": ep["title"],
        "duration_s": ep["duration_s"],
        "size_bytes": ep["size_bytes"],
        "mime": ep["mime"] or "audio/mpeg",
        "created_at": ep["created_at"],
        "in_feed": bool(ep.get("in_feed")),
        "audio_path": f"/api/v1/episodes/{ep['id']}/audio",
        "position_s": float(playback["position_s"]) if playback else 0.0,
        "finished": bool(playback["finished"]) if playback else False,
    }


def episode_transcript(store: Store, ep: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(chapters with timed paragraphs, sources) for an episode, with each sentence's citations.

    Citations come from the digest version the episode was made from, so they match what was said.
    """
    chapters = transcript(ep)
    found = store.get_digest(ep["digest_id"], ep["digest_version"])
    if not found:
        return chapters, []
    doc = DigestDoc.model_validate(found[1])
    v = DigestView(doc)
    cites = {s.id: v.cites(s) for _, s in doc.all_sentences()}
    used: dict[str, int] = {}
    for chapter in chapters:
        for paragraph in chapter["paragraphs"]:
            paragraph["speaker_label"] = SPEAKER_LABELS.get(paragraph.get("speaker") or "", "")
            for sentence in paragraph["sentences"]:
                pairs = cites.get(sentence.get("id"), [])
                sentence["cites"] = [{"source_id": cid, "n": n} for cid, n in pairs]
                used.update(pairs)
    sources = [source_payload(v, n, doc.sources[cid]) for cid, n in sorted(used.items(), key=lambda kv: kv[1])]
    return chapters, sources


def episode_payload(store: Store, ep: dict[str, Any], current_version: int | None = None) -> dict[str, Any]:
    chapters, sources = episode_transcript(store, ep)
    voices = ep.get("voices") or {}
    data = episode_summary(store, ep)
    data.update({
        "description": ep.get("description") or "",
        "engine": ep.get("engine"),
        "voices": [{"speaker": k, "voice": val, "label": voice_label(val)} for k, val in voices.items()],
        "loudness_lufs": ep.get("loudness_lufs"),
        "stale": current_version is not None and ep["digest_version"] != current_version,
        "chapters": [{"id": c.get("id"), "title": c.get("title") or "", "start": c.get("start", 0.0),
                      "end": c.get("end")} for c in chapters],
        "transcript": chapters,
        "sources": sources,
        "vtt_path": f"/media/{ep['id']}.vtt" if ep.get("vtt_path") else None,
    })
    return data


# ================================================================== library
def library_item(store: Store, row: dict[str, Any]) -> dict[str, Any]:
    latest = store.latest_episode(row["id"])
    return {
        "id": row["id"],
        "title": row["title"],
        "subreddit": row.get("subreddit"),
        "status": row["status"],
        "thread_id": row["thread_id"],
        "thread_url": row.get("thread_url"),
        "snapshot_id": row["snapshot_id"],
        "captured_at": row.get("captured_at"),
        "comment_count": row.get("comment_count"),
        "current_version": row["current_version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "episode": episode_summary(store, latest) if latest else None,
    }


# ================================================================ snapshots
def snapshot_payload(store: Store, meta: dict[str, Any], snapshot: Any, options: DigestOptions,
                     estimate: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """The preflight screen: what was captured, how complete it is, and the options to pick."""
    post, cov = snapshot.post, snapshot.coverage
    previous = store.previous_snapshot(meta["id"])
    digests = [d for d in store.list_digests(thread_id=meta["thread_id"]) if d["snapshot_id"] == meta["id"]]
    notes: list[str] = []
    if cov.mode == "visible":
        notes.append("This capture has only the comments that were visible on the page.")
    if cov.unexpanded_comments:
        notes.append(f"About {cov.unexpanded_comments:,} replies were not loaded (Reddit stopped returning them).")
    if cov.partial and not cov.unexpanded_comments:
        notes.append("The capture is incomplete.")
    notes.extend(snapshot.warnings[:5])
    return {
        "id": meta["id"],
        "thread_id": meta["thread_id"],
        "url": snapshot.url,
        "captured_at": snapshot.captured_at,
        "source": snapshot.source,
        "post": {"id": post.id, "title": post.title, "subreddit": post.subreddit, "author": post.author,
                 "created_utc": post.created_utc, "score": post.score, "num_comments": post.num_comments,
                 "flair": post.flair, "is_self": post.is_self, "domain": post.domain, "nsfw": post.nsfw,
                 "locked": post.locked, "archived": post.archived, "text": (post.text or "")[:2000]},
        "coverage": {"captured": cov.captured, "reported": cov.reported, "with_content": cov.with_content,
                     "deleted": cov.deleted, "removed": cov.removed, "unexpanded_comments": cov.unexpanded_comments,
                     "mode": cov.mode, "partial": cov.partial, "focus_comment_id": cov.focus_comment_id},
        "notes": notes,
        "previous": ({"id": previous["id"], "captured_at": previous["captured_at"],
                      "comment_count": previous["comment_count"]} if previous else None),
        "digests": [{"id": d["id"], "created_at": d["created_at"], "status": d["status"]} for d in digests],
        "options": options.model_dump(mode="json"),
        "choices": OPTION_CHOICES,
        "engine": settings.engine_name(),
        "max_cost_usd": settings.max_cost_usd,
        "estimate": estimate,
        "web_path": f"/snapshots/{meta['id']}",
    }


def capture_result_payload(result: Any) -> dict[str, Any]:
    return {"snapshot_id": result.snapshot_id, "thread_id": result.thread_id, "title": result.title,
            "subreddit": result.subreddit, "comment_count": result.comment_count,
            "reported_count": result.reported_count, "duplicate": result.duplicate,
            "warnings": list(result.warnings)}


# ================================================================== devices
def device_payload(row: dict[str, Any], current_id: str | None = None) -> dict[str, Any]:
    return {"id": row["id"], "name": row["name"], "platform": row["platform"], "created_at": row.get("created_at"),
            "last_seen_at": row.get("last_seen_at"), "current": row["id"] == current_id}

"""ID3v2.4 tags for episodes: title, artist, album, comment, date and chapters (CTOC + CHAP)."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from mutagen.id3 import CHAP, COMM, CTOC, ID3, TALB, TDRC, TIT2, TLEN, TPE1, TSSE, CTOCFlags, Encoding

from listener.audio.types import ChapterMark

TOC_ID = "toc"
_NO_OFFSET = 0xFFFFFFFF  # "use the times, not byte offsets"


class _OrderedID3(ID3):
    """An ID3 tag that writes its frames in the order they were added.

    mutagen sorts frames by size when saving, which scrambles CHAP frames for players
    that read chapters in file order instead of following the CTOC (ffmpeg is one).
    """

    def _write(self, config):
        try:
            from mutagen.id3._tags import save_frame
        except ImportError:  # a future mutagen without the helper: keep its default order
            return super()._write(config)
        return bytearray().join(save_frame(frame, config=config) for frame in self.values())


def chapter_element_ids(chapters: list[ChapterMark]) -> list[str]:
    """Unique, ASCII element ids for CHAP frames, based on the chapter ids."""
    used = {TOC_ID}
    ids = []
    for i, chapter in enumerate(chapters):
        base = re.sub(r"[^A-Za-z0-9_.-]", "", chapter.id or "")[:60] or f"chp{i}"
        element_id, n = base, 2
        while element_id in used:
            element_id = f"{base}-{n}"
            n += 1
        used.add(element_id)
        ids.append(element_id)
    return ids


def write_id3(path: Path, *, title: str, artist: str, album: str, comment: str,
              chapters: list[ChapterMark], duration_s: float,
              recorded: date | datetime | str | None = None, encoder: str | None = None) -> None:
    """Replace the file's ID3 tag with episode metadata and chapter frames (in time order)."""
    tags = _OrderedID3()
    utf8 = Encoding.UTF8
    tags.add(TIT2(encoding=utf8, text=[title]))
    tags.add(TPE1(encoding=utf8, text=[artist]))
    tags.add(TALB(encoding=utf8, text=[album]))
    if comment:
        tags.add(COMM(encoding=utf8, lang="eng", desc="", text=[comment]))
    if recorded is None:
        recorded = date.today()
    stamp = recorded if isinstance(recorded, str) else recorded.strftime("%Y-%m-%d")
    tags.add(TDRC(encoding=utf8, text=[stamp]))
    tags.add(TLEN(encoding=utf8, text=[str(int(round(duration_s * 1000)))]))
    if encoder:
        tags.add(TSSE(encoding=utf8, text=[encoder]))
    if chapters:
        ids = chapter_element_ids(chapters)
        tags.add(CTOC(element_id=TOC_ID, flags=CTOCFlags.TOP_LEVEL | CTOCFlags.ORDERED,
                      child_element_ids=ids, sub_frames=[TIT2(encoding=utf8, text=["Chapters"])]))
        total_ms = int(round(duration_s * 1000))
        for element_id, chapter in zip(ids, chapters):
            start = max(0, int(round(chapter.start * 1000)))
            end = min(total_ms, max(start, int(round(chapter.end * 1000))))
            tags.add(CHAP(element_id=element_id, start_time=start, end_time=end,
                          start_offset=_NO_OFFSET, end_offset=_NO_OFFSET,
                          sub_frames=[TIT2(encoding=utf8, text=[chapter.title])]))
    tags.save(str(path), v2_version=4)

"""Episode rendering with the tone engine: timing, chapters, tags, transcript, loudness, cache."""

from __future__ import annotations

import json
import re
import shutil
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from listener.audio import assemble  # noqa: E402
from listener.audio.assemble import SynthesisCache, render_episode  # noqa: E402
from listener.audio.chime import CHIME_KINDS, chime  # noqa: E402
from listener.audio.ffmpeg import measure_loudness  # noqa: E402
from listener.audio.tags import chapter_element_ids  # noqa: E402
from listener.audio.transcript import build_chapters_json, build_vtt, vtt_timestamp  # noqa: E402
from listener.audio.types import (  # noqa: E402
    ChapterMark,
    EpisodeSpec,
    SentenceTiming,
    SpokenChapter,
    SpokenSegment,
    SpokenSentence,
)
from listener.tts import ToneEngine, TTSError  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")

LONG = (
    "The thread split into two camps, and the first camp argued at considerable length that a "
    "guaranteed four percent return is nothing to sneeze at, because paying off the loan removes a "
    "monthly bill, frees up cash flow and lets you sleep better at night; the second camp, which was "
    "larger and louder, pointed out that broad index funds have historically averaged more than that "
    "over long periods, although several careful commenters stressed that past returns are not a "
    "promise and that five years is a short horizon for the stock market."
)


def _s(sid: str, text: str, speak: str | None = None) -> SpokenSentence:
    return SpokenSentence(sid, text, text if speak is None else speak)


def _spec(**overrides) -> EpisodeSpec:
    chapters = [
        SpokenChapter("intro", "Welcome", [
            SpokenSegment("g1", "narrator", [
                _s("s1", "Welcome to Reddit Listener."),
                _s("s2", "Today: should you pay off a 4% car loan early, or invest?"),
            ]),
            SpokenSegment("g2", "host_a", [
                _s("s3", "u/index_ian says invest it.", "Index Ian says invest it."),
            ]),
        ]),
        SpokenChapter("empty", "Nothing here", [SpokenSegment("g3", "narrator", [])]),
        SpokenChapter("debate", "The debate", [
            SpokenSegment("g4", "host_b", [
                _s("s4", "Others said: pay it off — a guaranteed <return> & peace of mind."),
                _s("s5", "😂👍", "😂👍"),  # nothing speakable: no audio and no cue
                _s("s6", "Ünïcödé wörks: café, naïve, Zoë, 東京."),
            ]),
            SpokenSegment("g5", "narrator", []),
            SpokenSegment("g6", "narrator", [_s("s7", LONG)]),
        ]),
        SpokenChapter("outro", "Wrapping up", [
            SpokenSegment("g7", "narrator", [_s("s8", "Thanks for listening.")]),
        ]),
    ]
    values = dict(title="Pay off the car loan or invest? ☕", description="What r/personalfinance said.",
                  chapters=chapters, comment="https://www.reddit.com/r/personalfinance/comments/pf1/")
    values.update(overrides)
    return EpisodeSpec(**values)


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    base = tmp_path_factory.mktemp("episode")
    calls: list[tuple[int, int, str]] = []
    result = render_episode(_spec(), base / "out", engine=ToneEngine(), cache_dir=base / "cache",
                            progress=lambda done, total, msg: calls.append((done, total, msg)))
    return result, calls, base


def _by_id(result):
    return {s.id: s for s in result.sentences}


# --- The main render -------------------------------------------------------------------------

def test_result_and_files(rendered):
    result, _, base = rendered
    out = base / "out"
    assert result.audio_path == out / "episode.mp3"
    assert result.vtt_path == out / "episode.vtt"
    assert result.chapters_json_path == out / "episode.chapters.json"
    assert result.size_bytes == result.audio_path.stat().st_size > 10_000
    assert result.mime == "audio/mpeg" and result.engine == "tone"
    assert result.voices == {"narrator": "tone-mid", "host_a": "tone-high", "host_b": "tone-low"}
    assert sorted(p.name for p in out.iterdir()) == ["episode.chapters.json", "episode.mp3", "episode.vtt"]
    for path in (result.audio_path, result.vtt_path, result.chapters_json_path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_sentence_timings_follow_the_layout(rendered):
    result, _, _ = rendered
    s = _by_id(result)
    assert [t.id for t in result.sentences] == ["s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8"]
    approx = lambda x: pytest.approx(x, abs=1e-3)  # noqa: E731
    lead_in = assemble.LEAD_IN_S + len(chime(24000, "intro")) / 24000 + assemble.AFTER_INTRO_CHIME_S
    assert s["s1"].start == approx(lead_in)
    assert s["s2"].start - s["s1"].end == approx(assemble.SENTENCE_PAUSE_S)
    assert s["s3"].start - s["s2"].end == approx(assemble.SEGMENT_PAUSE_S)  # new speaker
    chapter_gap = assemble.CHAPTER_PAUSE_S + len(chime(24000, "chapter")) / 24000
    assert s["s4"].start - s["s3"].end == approx(chapter_gap)
    assert s["s5"].start == s["s5"].end == s["s4"].end  # nothing to say: zero length, no pause
    assert s["s6"].start - s["s4"].end == approx(assemble.SENTENCE_PAUSE_S)
    assert s["s7"].start - s["s6"].end == approx(assemble.SEGMENT_PAUSE_S)  # the empty segment adds nothing
    tail = assemble.BEFORE_OUTRO_CHIME_S + len(chime(24000, "outro")) / 24000 + assemble.LEAD_OUT_S
    assert result.duration_s - s["s8"].end == approx(tail)
    for t in result.sentences:
        assert t.end >= t.start
        assert t.chapter_id in {"intro", "debate", "outro"}
    assert (s["s4"].speaker, s["s4"].segment_id, s["s4"].chapter_id) == ("host_b", "g4", "debate")
    assert s["s4"].text.startswith("Others said: pay it off")  # transcript text, not the spoken form


def test_sentence_durations_match_the_words(rendered):
    result, _, _ = rendered
    s = _by_id(result)
    slot = 60.0 / ToneEngine.WORDS_PER_MINUTE
    for sid, words in (("s1", 4), ("s8", 3), ("s6", 5)):  # s6 loses the CJK word it cannot read
        duration = s[sid].end - s[sid].start
        assert (words - 0.5) * slot < duration <= words * slot + 0.05, sid
    long_words = ToneEngine.word_count(LONG)
    long_duration = s["s7"].end - s["s7"].start
    # A long sentence is voiced in pieces (see the cache test), joined by short pauses.
    assert (long_words - 1) * slot < long_duration < long_words * slot + 2.0
    total_words = sum(ToneEngine.word_count(t.text) for t in result.sentences if t.id != "s5")
    assert total_words * slot * 0.95 < result.duration_s < total_words * slot + 15


def test_chapters(rendered):
    result, _, _ = rendered
    marks = result.chapters
    assert [(c.id, c.title) for c in marks] == [("intro", "Welcome"), ("debate", "The debate"),
                                                ("outro", "Wrapping up")]  # the empty one is skipped
    assert marks[0].start == 0.0
    for a, b in zip(marks, marks[1:]):
        assert a.end == b.start and a.start < a.end
    assert marks[-1].end == pytest.approx(result.duration_s)
    s = _by_id(result)
    # A chapter starts with its chime, before its first sentence and after the previous one.
    assert s["s3"].end < marks[1].start < s["s4"].start
    assert s["s7"].end < marks[2].start < s["s8"].start
    for t in result.sentences:
        mark = next(c for c in marks if c.id == t.chapter_id)
        assert mark.start <= t.start <= t.end <= mark.end


def test_progress(rendered):
    _, calls, _ = rendered
    assert calls[-1] == (8, 8, "Normalizing loudness and encoding MP3")
    per_sentence = calls[:-1]
    assert [done for done, _, _ in per_sentence] == list(range(1, 9))
    assert all(total == 8 for _, total, _ in calls)
    assert per_sentence[0][2].startswith("Voicing sentence 1 of 8")


def test_mp3_stream(rendered):
    from mutagen.mp3 import MP3

    result, _, _ = rendered
    info = MP3(result.audio_path).info
    assert info.sample_rate == 44100
    assert info.channels == 1
    assert info.bitrate == pytest.approx(96000, rel=0.01)  # constant bitrate
    assert abs(info.length - result.duration_s) < 0.1


def test_id3_tags_and_chapters(rendered):
    from mutagen.id3 import ID3, CTOCFlags

    result, _, _ = rendered
    tags = ID3(result.audio_path)
    assert tags.version[:2] == (2, 4)
    assert tags["TIT2"].text == ["Pay off the car loan or invest? ☕"]
    assert tags["TPE1"].text == ["Reddit Listener"]
    assert tags["TALB"].text == ["Reddit Listener"]
    comments = tags.getall("COMM")
    assert len(comments) == 1 and comments[0].text == ["https://www.reddit.com/r/personalfinance/comments/pf1/"]
    assert str(tags["TDRC"].text[0]) == date.today().isoformat()

    (toc,) = tags.getall("CTOC")
    assert toc.flags & CTOCFlags.TOP_LEVEL and toc.flags & CTOCFlags.ORDERED
    assert list(toc.child_element_ids) == ["intro", "debate", "outro"]
    chaps = tags.getall("CHAP")
    assert [c.element_id for c in chaps] == ["intro", "debate", "outro"]  # stored in time order
    for chap, mark in zip(chaps, result.chapters):
        assert chap.start_time == round(mark.start * 1000)
        assert chap.end_time == round(mark.end * 1000)
        assert chap.sub_frames["TIT2"].text == [mark.title]


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="ffprobe is not installed")
def test_ffprobe_sees_the_chapters(rendered):
    result, _, _ = rendered
    out = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", str(result.audio_path)],
                         capture_output=True, text=True, check=True).stdout
    chapters = json.loads(out)["chapters"]
    assert [c["tags"]["title"] for c in chapters] == ["Welcome", "The debate", "Wrapping up"]
    assert [float(c["start_time"]) for c in chapters] == pytest.approx([c.start for c in result.chapters],
                                                                       abs=0.002)


def _parse_vtt(text: str) -> list[tuple[str, float, float, str]]:
    assert text.startswith("WEBVTT\n\n")
    stamp = r"(\d{2}):(\d{2}):(\d{2})\.(\d{3})"

    def seconds(h, m, s, ms):
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    cues = []
    for block in text.split("\n\n")[1:]:
        if not block.strip():
            continue
        cue_id, timing, payload = block.split("\n", 2)
        match = re.fullmatch(stamp + " --> " + stamp, timing)
        assert match, timing
        start, end = seconds(*match.groups()[:4]), seconds(*match.groups()[4:])
        assert "-->" not in cue_id and "\n\n" not in payload
        cues.append((cue_id, start, end, payload))
    return cues


def test_vtt(rendered):
    result, _, _ = rendered
    cues = _parse_vtt(result.vtt_path.read_text(encoding="utf-8"))
    assert [c[0] for c in cues] == ["s1", "s2", "s3", "s4", "s6", "s7", "s8"]  # s5 has no audio
    s = _by_id(result)
    for cue_id, start, end, _ in cues:
        assert start == pytest.approx(s[cue_id].start, abs=0.0006)
        assert end == pytest.approx(s[cue_id].end, abs=0.0006)
    for a, b in zip(cues, cues[1:]):
        assert a[1] < a[2] <= b[1]
    payload = dict((c[0], c[3]) for c in cues)
    assert payload["s1"] == "<v Narrator>Welcome to Reddit Listener."
    assert payload["s3"] == "<v Host A>u/index_ian says invest it."
    assert payload["s4"] == "<v Host B>Others said: pay it off — a guaranteed &lt;return&gt; &amp; peace of mind."
    assert payload["s6"] == "<v Host B>Ünïcödé wörks: café, naïve, Zoë, 東京."


def test_chapters_json(rendered):
    result, _, _ = rendered
    doc = json.loads(result.chapters_json_path.read_text(encoding="utf-8"))
    assert doc["version"] == "1.2.0"
    assert doc["title"] == "Pay off the car loan or invest? ☕"
    assert doc["fileName"] == "episode.mp3"
    chapters = doc["chapters"]
    assert [c["title"] for c in chapters] == ["Welcome", "The debate", "Wrapping up"]
    assert chapters[0]["startTime"] == 0
    starts = [c["startTime"] for c in chapters]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert chapters[-1]["endTime"] == pytest.approx(result.duration_s, abs=0.001)
    for c, mark in zip(chapters, result.chapters):
        assert c["startTime"] == pytest.approx(mark.start, abs=0.001)


def test_loudness(rendered):
    result, _, _ = rendered
    measured = measure_loudness(result.audio_path)
    assert abs(measured.integrated - (-16.0)) <= 1.0
    assert measured.true_peak <= -1.0
    assert result.loudness_lufs == pytest.approx(measured.integrated, abs=0.1)
    assert result.true_peak_db == pytest.approx(measured.true_peak, abs=0.1)


def test_second_render_comes_from_the_cache(rendered):
    first, _, base = rendered
    assert first.cache_hits == 0 and first.cache_misses >= 8  # the long sentence is several pieces
    again = render_episode(_spec(), base / "again", engine=ToneEngine(), cache_dir=base / "cache")
    assert again.cache_misses == 0
    assert again.cache_hits == first.cache_misses
    assert [(t.id, t.start, t.end) for t in again.sentences] == [(t.id, t.start, t.end) for t in first.sentences]
    assert again.vtt_path.read_text() == first.vtt_path.read_text()
    cached = list((base / "cache").rglob("*.wav"))
    assert len(cached) == first.cache_misses


# --- Variations ------------------------------------------------------------------------------

def _short_spec(**overrides) -> EpisodeSpec:
    chapters = [SpokenChapter("c1", "Only chapter", [
        SpokenSegment("g1", "narrator", [_s("a", "One two three four."), _s("b", "Five six seven.")]),
        SpokenSegment("g2", "host_b", [_s("c", "NTA, obviously.")]),
    ])]
    values = dict(title="Short", description="", chapters=chapters)
    values.update(overrides)
    return EpisodeSpec(**values)


def test_speed_no_chime_lexicon_basename_and_bitrate(tmp_path):
    from mutagen.id3 import ID3
    from mutagen.mp3 import MP3

    spec = _short_spec(speed=2.0, chime=False, voices={"narrator": "tone-low"},
                       lexicon={"NTA": "not the A-hole at all, my friend"})
    result = render_episode(spec, tmp_path, engine=ToneEngine(), cache_dir=tmp_path / "cache",
                            bitrate="64k", basename="my-episode")
    assert result.audio_path.name == "my-episode.mp3"
    assert result.vtt_path.name == "my-episode.vtt"
    assert result.chapters_json_path.name == "my-episode.chapters.json"
    assert MP3(result.audio_path).info.bitrate == pytest.approx(64000, rel=0.01)
    assert result.voices == {"narrator": "tone-low", "host_b": "tone-low"}
    s = _by_id(result)
    approx = lambda x: pytest.approx(x, abs=1e-3)  # noqa: E731
    assert s["a"].start == approx(assemble.LEAD_IN_S)  # no intro chime
    assert s["b"].start - s["a"].end == approx(assemble.SENTENCE_PAUSE_S / 2)  # pauses scale with speed
    assert s["c"].start - s["b"].end == approx(assemble.SEGMENT_PAUSE_S / 2)
    assert result.duration_s - s["c"].end == approx(assemble.LEAD_OUT_S)
    slot = 60.0 / ToneEngine.WORDS_PER_MINUTE / 2.0
    assert s["a"].end - s["a"].start == pytest.approx(4 * slot, abs=slot / 2)
    # The caller's lexicon expands NTA into 8 words.
    assert s["c"].end - s["c"].start == pytest.approx(9 * slot, abs=slot / 2)
    assert [c.id for c in result.chapters] == ["c1"]
    assert ID3(result.audio_path).getall("COMM") == []  # no comment and no description
    assert abs(result.loudness_lufs + 16) <= 1.0


def test_the_soxr_check_agrees_with_how_ffmpeg_was_built():
    from listener.audio import ffmpeg

    binary = ffmpeg.ffmpeg_binary()
    version = subprocess.run([binary, "-hide_banner", "-version"], capture_output=True, text=True, check=True).stdout
    assert ffmpeg._has_soxr(binary) == ("--enable-libsoxr" in version)


def test_rendering_works_with_an_ffmpeg_without_libsoxr(tmp_path, monkeypatch):
    from listener.audio import ffmpeg

    monkeypatch.setattr(ffmpeg, "_has_soxr", lambda binary: False)  # like Homebrew's build
    commands: list[list[str]] = []
    run = ffmpeg.run_ffmpeg
    monkeypatch.setattr(ffmpeg, "run_ffmpeg", lambda args, **kw: commands.append(args) or run(args, **kw))
    result = render_episode(_short_spec(), tmp_path, engine=ToneEngine(), cache_dir=tmp_path / "cache")
    filters = [args[args.index("-af") + 1] for args in commands if "-af" in args]
    assert any("aresample=96000" in f for f in filters) and not any("soxr" in f for f in filters)
    assert abs(result.loudness_lufs + 16) <= 1.0
    assert result.true_peak_db <= -1.0


def test_unknown_voice_fails_before_synthesis(tmp_path):
    with pytest.raises(TTSError, match="Unknown tone voice"):
        render_episode(_short_spec(voices={"host_b": "af_heart"}), tmp_path / "out", engine=ToneEngine(),
                       cache_dir=tmp_path / "cache")
    assert not (tmp_path / "cache").exists()


def test_nothing_to_say(tmp_path):
    spec = EpisodeSpec(title="Empty", description="", chapters=[
        SpokenChapter("c1", "Nothing", [SpokenSegment("g1", "narrator", [_s("a", "😂", "😂"), _s("b", "", "")])]),
        SpokenChapter("c2", "Less", []),
    ])
    with pytest.raises(ValueError, match="nothing to say"):
        render_episode(spec, tmp_path, engine=ToneEngine(), cache_dir=tmp_path / "cache")
    with pytest.raises(ValueError, match="nothing to say"):
        render_episode(EpisodeSpec(title="None", description="", chapters=[]), tmp_path,
                       engine=ToneEngine(), cache_dir=tmp_path / "cache")


@pytest.mark.parametrize("basename", ["", ".", "..", "a/b", "../escape", "a\\b"])
def test_bad_basename(tmp_path, basename):
    with pytest.raises(ValueError, match="basename"):
        render_episode(_short_spec(), tmp_path, engine=ToneEngine(), cache_dir=tmp_path / "cache",
                       basename=basename)


def test_bad_bitrate(tmp_path):
    with pytest.raises(ValueError, match="bitrate"):
        render_episode(_short_spec(), tmp_path, engine=ToneEngine(), cache_dir=tmp_path / "cache",
                       bitrate="loud")
    assert not list(tmp_path.glob(".*render*"))  # temp files are cleaned up


# --- Building blocks -------------------------------------------------------------------------

@pytest.mark.parametrize("kind", CHIME_KINDS)
@pytest.mark.parametrize("rate", [24000, 44100])
def test_chime(kind, rate):
    tone = chime(rate, kind)
    assert tone.dtype == np.float32
    assert 0.3 * rate < len(tone) <= 1.2 * rate
    peak_db = 20 * np.log10(np.max(np.abs(tone)))
    assert peak_db == pytest.approx(-18.0, abs=0.05)
    assert abs(tone[0]) < 1e-3 and abs(tone[-1]) < 1e-4  # no clicks
    assert np.array_equal(tone, chime(rate, kind))
    spectrum = np.abs(np.fft.rfft(tone))
    dominant = np.fft.rfftfreq(len(tone), 1 / rate)[np.argmax(spectrum)]
    assert 400 < dominant < 1200  # a pleasant register, not a beep or a rumble


def test_chime_kinds_differ_and_unknown_kind():
    assert len({len(chime(24000, k)) for k in CHIME_KINDS}) == 3
    with pytest.raises(ValueError):
        chime(24000, "fanfare")


def test_synthesis_cache(tmp_path):
    engine = ToneEngine()
    cache = SynthesisCache(tmp_path, engine)
    key = cache.key("Hello there.", "tone-mid", 1.0)
    assert key == SynthesisCache(tmp_path, ToneEngine()).key("Hello there.", "tone-mid", 1.0)
    assert len({key, cache.key("Hello there!", "tone-mid", 1.0), cache.key("Hello there.", "tone-low", 1.0),
                cache.key("Hello there.", "tone-mid", 1.1), SynthesisCache(tmp_path, ToneEngine(16000))
                .key("Hello there.", "tone-mid", 1.0)}) == 5
    first = cache.get("Hello there.", "tone-mid", 1.0)
    second = cache.get("Hello there.", "tone-mid", 1.0)
    assert (cache.hits, cache.misses) == (1, 1)
    assert np.array_equal(first, second)  # fresh audio is quantized like the cached copy
    cache.path(key).write_bytes(b"not a wav")  # a damaged entry is synthesized again
    assert np.array_equal(cache.get("Hello there.", "tone-mid", 1.0), first)
    assert (cache.hits, cache.misses) == (1, 2)


def test_vtt_helpers():
    assert vtt_timestamp(0) == "00:00:00.000"
    assert vtt_timestamp(3661.5) == "01:01:01.500"
    assert vtt_timestamp(59.9996) == "00:01:00.000"
    assert vtt_timestamp(-1) == "00:00:00.000"
    timings = [SentenceTiming("x", "c", "g", "narrator", 0.0, 1.0, "A <b> & c"),
               SentenceTiming("x", "c", "g", "narrator", 1.0, 2.0, "Same\nid"),
               SentenceTiming("y", "c", "g", "narrator", 2.0, 2.0, "Zero length"),
               SentenceTiming("a --> b", "c", "g", "narrator", 2.0, 3.0, "   ")]
    vtt = build_vtt(timings)
    assert vtt == ("WEBVTT\n\nx\n00:00:00.000 --> 00:00:01.000\nA &lt;b&gt; &amp; c\n\n"
                   "x-2\n00:00:01.000 --> 00:00:02.000\nSame id\n")
    assert "<v Narrator>" in build_vtt(timings, voice_tags=True)


def test_chapter_helpers():
    marks = [ChapterMark("ch 1!", "One", 0, 1), ChapterMark("ch1", "Two", 1, 2), ChapterMark("", "Three", 2, 3),
             ChapterMark("toc", "Four", 3, 4)]
    assert chapter_element_ids(marks) == ["ch1", "ch1-2", "chp2", "toc-2"]
    doc = build_chapters_json(marks, title="T")
    assert doc["version"] == "1.2.0" and doc["title"] == "T" and "author" not in doc
    assert doc["chapters"][1] == {"startTime": 1, "endTime": 2, "title": "Two"}

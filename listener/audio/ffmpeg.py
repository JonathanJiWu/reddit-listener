"""ffmpeg helpers: two-pass loudness normalization, MP3 encoding and EBU R128 metering.

Normalization uses ffmpeg's loudnorm filter in linear mode: the first pass measures,
the second applies one fixed gain, so dynamics and timing are untouched. Raw speech
usually has peaks too high for a pure gain to reach -16 LUFS without passing the
true-peak ceiling. In that case (and only then) a look-ahead limiter shaves the peaks
first, so linear mode stays possible. The limiter compensates its own delay.

Both passes run on audio upsampled to 96 kHz: loudnorm reports the sample peak of what
it is given, and a limiter at 24 kHz leaves inter-sample peaks up to 2 dB above its
ceiling. The encoded MP3 is measured, and encoded again with more headroom if the
codec pushed its true peak over the ceiling.

Resampling uses libsoxr when ffmpeg has it. Some builds leave it out (Homebrew's, for
one), and those use ffmpeg's own resampler.
"""

from __future__ import annotations

import functools
import json
import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

TARGET_I = -16.0     # LUFS, integrated
TARGET_TP = -1.5     # dBTP, true peak ceiling
TARGET_LRA = 11.0    # LU, loudness range
OVERSAMPLE_RATE = 96000  # measure and limit at this rate, so inter-sample peaks count
LIMITER_MARGIN_DB = 0.3  # true peaks still land a little above the limiter's ceiling
CODEC_HEADROOM_DB = 0.5  # resampling to 44.1 kHz and MP3 encoding can raise the true peak


class AudioError(RuntimeError):
    """ffmpeg is missing or failed."""


@dataclass
class Loudness:
    integrated: float | None  # LUFS
    true_peak: float | None   # dBTP
    lra: float | None         # LU
    threshold: float | None = None


def ffmpeg_binary() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise AudioError("ffmpeg is not installed or not on PATH. Install it (e.g. `apt install ffmpeg` "
                         "or `brew install ffmpeg`) to render audio.")
    return path


def run_ffmpeg(args: list[str], *, timeout: float = 1800.0) -> str:
    """Run ffmpeg with `args`; return its stderr (where it reports measurements)."""
    cmd = [ffmpeg_binary(), "-hide_banner", "-nostdin", "-nostats", *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"ffmpeg timed out after {timeout:.0f} s") from exc
    stderr = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        tail = "\n".join(stderr.strip().splitlines()[-8:])
        raise AudioError(f"ffmpeg failed (exit {proc.returncode}): {tail}")
    return stderr


def _number(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _loudnorm_json(stderr: str) -> dict:
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr)
    if not blocks:
        raise AudioError("ffmpeg loudnorm printed no measurement")
    return json.loads(blocks[-1])


def _loudnorm_args(target_i: float, target_tp: float, target_lra: float) -> str:
    return f"loudnorm=I={target_i:g}:TP={target_tp:g}:LRA={target_lra:g}"


def loudnorm_measure(path: Path, *, prefilter: str = "", target_i: float = TARGET_I,
                     target_tp: float = TARGET_TP, target_lra: float = TARGET_LRA) -> dict:
    """First loudnorm pass: input_i, input_tp, input_lra, input_thresh, target_offset."""
    chain = prefilter + _loudnorm_args(target_i, target_tp, target_lra) + ":print_format=json"
    stderr = run_ffmpeg(["-i", str(path), "-af", chain, "-f", "null", "-"])
    return _loudnorm_json(stderr)


def measure_loudness(path: Path) -> Loudness:
    """Integrated loudness, true peak and loudness range of a file (ebur128 filter)."""
    stderr = run_ffmpeg(["-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"])
    summary = stderr[stderr.rfind("Summary:"):] if "Summary:" in stderr else stderr

    def grab(pattern: str) -> float | None:
        found = re.search(pattern, summary)
        return _number(found.group(1)) if found else None

    return Loudness(
        integrated=grab(r"I:\s+(-?[\d.]+|-inf)\s+LUFS"),
        true_peak=grab(r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS"),
        lra=grab(r"LRA:\s+(-?[\d.]+)\s+LU"),
        threshold=grab(r"Threshold:\s+(-?[\d.]+)\s+LUFS"),
    )


@functools.lru_cache(maxsize=None)
def _has_soxr(binary: str) -> bool:
    """Whether this ffmpeg can resample with libsoxr: try it on a moment of silence."""
    cmd = [binary, "-hide_banner", "-nostdin", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "0.05",
           "-af", "aresample=48000:resampler=soxr", "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=60, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _resample(rate: int) -> str:
    """The aresample filter for `rate`, with libsoxr when this ffmpeg has it."""
    return f"aresample={rate}" + (":resampler=soxr" if _has_soxr(ffmpeg_binary()) else "")


def _upsample() -> str:
    return _resample(OVERSAMPLE_RATE) + ","


def _limiter(ceiling_db: float) -> str:
    """A look-ahead limiter with its ceiling in dBFS (run on the upsampled audio)."""
    limit = min(1.0, max(0.0625, 10 ** (ceiling_db / 20)))
    return f"alimiter=limit={limit:.6f}:attack=5:release=50:level=0:latency=1,"


def _fit_peaks(wav: Path, measured: dict, aim_tp: float, *, target_i: float, target_tp: float,
               target_lra: float) -> tuple[str, dict, float | None]:
    """Make sure the true peak stays at or under `aim_tp` once the gain is applied.

    Returns (the filters to put before loudnorm, the measurement to use, the limiter
    ceiling or None). The ceiling is lowered until the limited audio, measured again,
    fits (limiting lowers the loudness a little, which raises the gain).
    """
    prefilter = _upsample()
    gain = target_i - float(measured["input_i"])
    if float(measured["input_tp"]) + gain <= aim_tp:
        return prefilter, measured, None
    ceiling = aim_tp - LIMITER_MARGIN_DB - gain
    for _ in range(4):
        prefilter = _upsample() + _limiter(ceiling)
        measured = loudnorm_measure(wav, prefilter=prefilter, target_i=target_i, target_tp=target_tp,
                                    target_lra=target_lra)
        gain = target_i - float(measured["input_i"])
        overshoot = float(measured["input_tp"]) + gain - aim_tp
        if overshoot <= 0:
            break
        ceiling -= overshoot + 0.1
    return prefilter, measured, ceiling


def normalize_and_encode(wav: Path, mp3: Path, *, bitrate: str = "96k", sample_rate: int = 44100,
                         target_i: float = TARGET_I, target_tp: float = TARGET_TP,
                         target_lra: float = TARGET_LRA) -> dict:
    """Loudness-normalize `wav` (two-pass loudnorm, linear) and encode a mono MP3.

    MP3 encoding itself adds a little to the true peak, so the peaks are fitted under
    `target_tp - CODEC_HEADROOM_DB` first, the encoded file is measured, and if it still
    passes `target_tp` the ceiling is lowered and the file encoded again.

    Returns a report: the first-pass measurement, the limiter ceiling if one was needed
    (dBFS, before the gain), loudnorm's account of the second pass, "mode" ("linear";
    "volume" if loudnorm refused linear mode and a plain gain was applied instead; "none"
    for silence) and "final", the Loudness of the encoded MP3.
    """
    if not re.fullmatch(r"\d{2,3}k", bitrate):
        raise ValueError(f"bitrate should look like '96k', got {bitrate!r}")
    first = loudnorm_measure(wav, prefilter=_upsample(), target_i=target_i, target_tp=target_tp,
                             target_lra=target_lra)
    report: dict = {"first_pass": first, "limiter_ceiling_db": None, "mode": "none", "encodes": 0}
    input_i, input_tp = _number(first.get("input_i")), _number(first.get("input_tp"))

    def encode(chain: str) -> str:
        report["encodes"] += 1
        return run_ffmpeg(["-y", "-i", str(wav), "-af", f"{chain},{_resample(sample_rate)}",
                           "-ac", "1", "-ar", str(sample_rate), "-c:a", "libmp3lame", "-b:a", bitrate,
                           "-map_metadata", "-1", "-id3v2_version", "0", "-write_xing", "1",
                           "-f", "mp3", str(mp3)])

    if input_i is None or input_tp is None or input_i <= -70:
        encode("anull")  # silence: nothing to normalize
        report["final"] = measure_loudness(mp3)
        return report

    aim = target_tp - CODEC_HEADROOM_DB
    for _ in range(3):
        prefilter, measured, ceiling = _fit_peaks(wav, first, aim, target_i=target_i, target_tp=target_tp,
                                                  target_lra=target_lra)
        gain = target_i - float(measured["input_i"])
        # loudnorm stays linear only if the measured LRA is within its LRA target. A fixed
        # gain does not change the LRA, so widen the target for this pass instead of letting
        # it switch to dynamic compression (short episodes with pauses and chimes can
        # measure above 11 LU).
        measured_lra = _number(measured.get("input_lra")) or 0.0
        lra = target_lra if measured_lra <= target_lra else min(50.0, math.ceil(measured_lra * 10 + 1) / 10)
        stderr = encode(prefilter + _loudnorm_args(target_i, target_tp, lra)
                        + f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
                        + f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
                        + f":offset={measured['target_offset']}:linear=true:print_format=json")
        try:
            second = _loudnorm_json(stderr)
        except (AudioError, ValueError):
            second = {}
        mode = second.get("normalization_type", "unknown")
        if mode != "linear":
            # loudnorm fell back to dynamic mode anyway: apply the same fixed gain directly.
            encode(f"{prefilter}volume={gain:.2f}dB")
            mode = "volume"
        final = measure_loudness(mp3)
        report.update(limiter_ceiling_db=None if ceiling is None else round(ceiling, 2), lra_target=lra,
                      second_pass=second, mode=mode, final=final, gain_db=round(gain, 2))
        if ceiling is not None:
            report["limited_pass"] = measured
        if final.true_peak is None or final.true_peak <= target_tp + 0.05:
            break
        aim -= final.true_peak - target_tp + 0.1  # the encoder overshot: leave more room
    return report

"""Small WAV helpers: tolerant parsing, 16-bit writing and float/int conversion.

`parse_wav_bytes()` accepts streamed WAV output (espeak-ng writes a header with a bogus
or maximal size when it writes to a pipe), 8/16/24/32-bit PCM, float and
WAVE_FORMAT_EXTENSIBLE, and downmixes to mono.
"""

from __future__ import annotations

import os
import struct
import tempfile
import wave
from pathlib import Path

import numpy as np

_PCM = 1
_FLOAT = 3
_EXTENSIBLE = 0xFFFE


def parse_wav_bytes(data: bytes) -> tuple[np.ndarray, int]:
    """Decode a WAV file in memory into (mono float32 samples, sample rate)."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a RIFF/WAVE file")
    pos = 12
    fmt: tuple[int, int, int, int] | None = None  # format, channels, rate, bits
    payload: bytes | None = None
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        body = pos + 8
        if chunk_id == b"fmt ":
            if size < 16 or body + 16 > len(data):
                raise ValueError("truncated fmt chunk")
            audio_format, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", data, body)
            if audio_format == _EXTENSIBLE and size >= 40:
                audio_format = struct.unpack_from("<H", data, body + 24)[0]
            fmt = (audio_format, channels, rate, bits)
        elif chunk_id == b"data":
            # A streamed WAV has no real size in its header: take everything that follows.
            end = body + size if 0 < size <= len(data) - body else len(data)
            payload = data[body:end]
            break
        pos = body + size + (size & 1)
    if fmt is None:
        raise ValueError("WAV has no fmt chunk")
    if payload is None:
        payload = b""
    audio_format, channels, rate, bits = fmt
    channels = max(1, channels)
    width = bits // 8
    if width <= 0:
        raise ValueError(f"unsupported bit depth {bits}")
    usable = len(payload) // (width * channels) * (width * channels)
    raw = payload[:usable]
    if audio_format == _FLOAT and bits == 32:
        samples = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    elif audio_format == _FLOAT and bits == 64:
        samples = np.frombuffer(raw, dtype="<f8").astype(np.float32)
    elif audio_format == _PCM and bits == 8:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif audio_format == _PCM and bits == 16:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif audio_format == _PCM and bits == 24:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        ints = np.where(ints >= 1 << 23, ints - (1 << 24), ints)
        samples = ints.astype(np.float32) / float(1 << 23)
    elif audio_format == _PCM and bits == 32:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float32) / float(1 << 31)
    else:
        raise ValueError(f"unsupported WAV format {audio_format} with {bits} bits")
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return np.clip(samples, -1.0, 1.0).astype(np.float32, copy=False), int(rate)


def read_wav(path: str | os.PathLike[str]) -> tuple[np.ndarray, int]:
    return parse_wav_bytes(Path(path).read_bytes())


def float_to_int16(samples: np.ndarray) -> np.ndarray:
    return np.round(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")


def int16_to_float(samples: np.ndarray) -> np.ndarray:
    return (samples.astype(np.float32) / 32768.0).astype(np.float32, copy=False)


def quantize(samples: np.ndarray) -> np.ndarray:
    """Round float samples to what a 16-bit WAV stores, so cached and fresh audio match."""
    return int16_to_float(float_to_int16(samples))


def wav_bytes(samples: np.ndarray, sample_rate: int) -> bytes:
    """Encode mono float samples as a 16-bit PCM WAV file."""
    import io

    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(sample_rate))
        out.writeframes(float_to_int16(samples).tobytes())
    return buf.getvalue()


def write_wav(path: str | os.PathLike[str], samples: np.ndarray, sample_rate: int) -> None:
    """Write mono float samples as a 16-bit PCM WAV, atomically (temp file + rename)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".wav", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            with wave.open(fh, "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(int(sample_rate))
                step = 1 << 20  # write in slices to keep the int16 copy small
                for start in range(0, len(samples), step):
                    out.writeframes(float_to_int16(samples[start:start + step]).tobytes())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def resample_linear(samples: np.ndarray, rate_in: int, rate_out: int) -> np.ndarray:
    """Plain linear-interpolation resampling (good enough for speech from a fallback engine)."""
    if rate_in == rate_out or len(samples) == 0:
        return samples.astype(np.float32, copy=False)
    n_out = max(1, int(round(len(samples) * rate_out / rate_in)))
    x_out = np.arange(n_out, dtype=np.float64) * (rate_in / rate_out)
    return np.interp(x_out, np.arange(len(samples), dtype=np.float64), samples).astype(np.float32)

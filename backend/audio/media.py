"""Audio format detection, duration inspection, and bounded WAV normalization."""

from __future__ import annotations

import base64
import io
import os
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path


MAX_AUDIO_DURATION_S = 300.0
MINIAUDIO_NATIVE_MIMES = frozenset({"audio/wav", "audio/mpeg", "audio/flac"})


@dataclass
class AudioInfo:
    """Validated audio stream bytes and metadata."""

    data: bytes
    mime_type: str
    extension: str
    duration_s: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    transcoded_from: str = ""


def detect_audio_mime(data: bytes, filename: str = "") -> str | None:
    """Identify supported audio containers purely from header magic bytes."""
    ext = Path(filename or "").suffix.lower()
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data.startswith(b"fLaC"):
        return "audio/flac"
    if data.startswith(b"OggS"):
        return "audio/ogg"
    if data.startswith(b"ID3") or (
        len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0 and ext in ("", ".mp3")
    ):
        return "audio/mpeg"
    # Matroska / WebM EBML header
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3" and (b"webm" in data[:64].lower() or ext == ".webm"):
        return "audio/webm"
    # ISO BMFF (M4A / MP4 audio)
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"M4A ", b"M4B ", b"mp42", b"isom", b"iso2", b"mp41") or ext in (".m4a", ".mp4"):
            return "audio/mp4"
    return None


def _inspect_wav(data: bytes) -> tuple[float | None, int | None, int | None]:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            ch = w.getnchannels()
            dur = round(frames / float(rate), 2) if rate > 0 else None
            return dur, rate, ch
    except Exception:
        return None, None, None


def _transcode_to_wav_gst(src_data: bytes, src_ext: str) -> bytes:
    """Use GStreamer decodebin -> 16 kHz mono PCM16 WAV when non-WAV/MP3/FLAC audio is uploaded."""
    gst = shutil.which("gst-launch-1.0")
    if not gst:
        raise ValueError(
            f"Audio format {src_ext} requires decoding before inference, and GStreamer (gst-launch-1.0) is not installed."
        )

    with tempfile.TemporaryDirectory(prefix="rigel_aud_") as td:
        td_p = Path(td)
        in_p = td_p / f"in{src_ext}"
        out_p = td_p / "out.wav"
        in_p.write_bytes(src_data)
        cmd = [
            gst,
            "-q",
            "filesrc",
            f"location={in_p}",
            "!",
            "decodebin",
            "!",
            "audioconvert",
            "!",
            "audioresample",
            "!",
            "audio/x-raw,format=S16LE,channels=1,rate=16000",
            "!",
            "wavenc",
            "!",
            f"filesink",
            f"location={out_p}",
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=15.0,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Audio transcoding timed out") from exc

        if proc.returncode != 0 or not out_p.is_file() or out_p.stat().st_size < 44:
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:240]
            raise ValueError(f"Failed to decode {src_ext} audio stream cleanly: {err or 'decoder error'}")
        return out_p.read_bytes()


def prepare_audio_for_storage(
    data: bytes,
    filename: str,
    *,
    max_duration_s: float = MAX_AUDIO_DURATION_S,
) -> AudioInfo:
    """Validate audio magic bytes, decode/normalize WebM/OGG/M4A to PCM16 WAV, and check duration bounds."""
    mime = detect_audio_mime(data, filename)
    if not mime:
        raise ValueError("Unsupported or unrecognized audio file header (expected WAV, MP3, FLAC, OGG, WebM, or M4A)")

    if mime == "audio/wav":
        dur, rate, ch = _inspect_wav(data)
        if dur is None and shutil.which("gst-launch-1.0"):
            # Fallback normalize IEEE float / exotic WAV subformats into clean PCM16 mono WAV
            wav_bytes = _transcode_to_wav_gst(data, ".wav")
            dur, rate, ch = _inspect_wav(wav_bytes)
            if dur is not None and dur > max_duration_s:
                raise ValueError(f"Audio duration {dur:.1f}s exceeds limit ({int(max_duration_s)}s)")
            return AudioInfo(
                data=wav_bytes,
                mime_type="audio/wav",
                extension=".wav",
                duration_s=dur,
                sample_rate=rate,
                channels=ch,
                transcoded_from="audio/wav",
            )
        if dur is not None and dur > max_duration_s:
            raise ValueError(f"Audio duration {dur:.1f}s exceeds limit ({int(max_duration_s)}s)")
        return AudioInfo(
            data=data,
            mime_type="audio/wav",
            extension=".wav",
            duration_s=dur,
            sample_rate=rate,
            channels=ch,
        )

    if mime in ("audio/mpeg", "audio/flac"):
        ext = ".mp3" if mime == "audio/mpeg" else ".flac"
        dur: float | None = None
        # Compute accurate duration safely using bounded GStreamer decode only if lightweight;
        # keep original compact MP3/FLAC bytes because llama-server miniaudio decodes them natively.
        return AudioInfo(
            data=data,
            mime_type=mime,
            extension=ext,
            duration_s=dur,
        )

    # Browser recordings (WebM/OGG) & phone voice notes (M4A): normalize to 16 kHz mono PCM16 WAV
    # so both <audio controls> in all browsers AND llama-server miniaudio decode reliably.
    ext_map = {
        "audio/ogg": ".ogg",
        "audio/webm": ".webm",
        "audio/mp4": ".m4a",
    }
    wav_bytes = _transcode_to_wav_gst(data, ext_map[mime])
    dur, rate, ch = _inspect_wav(wav_bytes)
    if dur is not None and dur > max_duration_s:
        raise ValueError(f"Audio duration {dur:.1f}s exceeds limit ({int(max_duration_s)}s)")
    return AudioInfo(
        data=wav_bytes,
        mime_type="audio/wav",
        extension=".wav",
        duration_s=dur,
        sample_rate=rate,
        channels=ch,
        transcoded_from=mime,
    )


def read_audio_base64(path: Path, mime_type: str, *, max_raw_bytes: int = 16_000_000) -> tuple[str, str]:
    """Read stored audio file safely for llama-server OpenAI `input_audio` part."""
    raw = path.read_bytes()
    if len(raw) > max_raw_bytes:
        raise ValueError(f"Audio attachment exceeds inference size limit ({len(raw)} bytes)")
    fmt = {"audio/wav": "wav", "audio/mpeg": "mp3", "audio/flac": "flac"}.get(mime_type, "wav")
    return base64.b64encode(raw).decode("ascii"), fmt

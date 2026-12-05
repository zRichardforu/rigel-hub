"""Content-based validation and storage for uploaded images and documents."""

from __future__ import annotations

import hashlib
import io
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from PIL import Image

from backend.audio.media import detect_audio_mime, prepare_audio_for_storage
from backend.files.formats import DOCUMENTS, EXACT_TEXT_NAMES, validate_archive, validate_file


class UploadValidationError(ValueError):
    """Raised when an uploaded file fails magic-byte, type, or size checks."""


IMAGE_MIMES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}

TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".c",
    ".cpp",
    ".cc",
    ".h",
    ".hpp",
    ".rs",
    ".go",
    ".java",
    ".kt",
    ".swift",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".sh",
    ".sql",
    ".csv",
    ".css",
    ".html",
    ".log",
    ".ini",
    ".xml",
    ".tsv",
    ".cmake",
}


@dataclass
class StoredUpload:
    """Validated upload metadata and disk path."""

    kind: str  # "image" | "document" | "audio" | "archive" | "video"
    filename: str
    mime_type: str
    byte_size: int
    sha256: str
    storage_path: Path
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    sample_rate: int | None = None
    channels: int | None = None


def _detect_video_mime(data: bytes, filename: str) -> str | None:
    ext = Path(filename or "").suffix.lower()
    if len(data) >= 12 and data[4:8] == b"ftyp" and ext in (".mp4", ".mov", ".m4v"):
        return "video/quicktime" if ext == ".mov" else "video/mp4"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"AVI ":
        return "video/x-msvideo"
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        hdr = data[:4096]
        if ext == ".mkv" or b"matroska" in hdr.lower():
            return "video/x-matroska"
        if ext == ".webm" and (b"V_VP" in hdr or b"V_AV" in hdr):
            return "video/webm"
    return None


def _detect_magic(data: bytes, filename: str) -> tuple[str, str]:
    """Inspect magic bytes / content rather than trusting filename extension."""
    low = (filename or "").lower()
    base = Path(filename or "upload").name
    ext = Path(filename or "").suffix.lower()

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp"
    if data.startswith(b"%PDF-"):
        return "document", "application/pdf"

    video_mime = _detect_video_mime(data, filename)
    if video_mime:
        return "video", video_mime

    # OOXML / ODF / ZIP packages all begin with PK zip magic
    if data.startswith(b"PK\x03\x04") or (ext == ".zip" and data.startswith(b"PK\x05\x06")):
        if ext in DOCUMENTS and ext != ".pdf":
            try:
                mime = validate_file(data, base)
            except Exception as exc:
                raise UploadValidationError(f"Invalid {ext} document: {exc}") from exc
            return "document", mime
        if ext == ".zip" or ext not in DOCUMENTS:
            try:
                validate_archive(data, ".zip")
            except Exception as exc:
                raise UploadValidationError(f"Invalid ZIP archive: {exc}") from exc
            return "archive", "application/zip"

    if data.startswith(b"\x1f\x8b") and low.endswith((".tar.gz", ".tgz")):
        norm_name = base[:-4] + ".tar.gz" if low.endswith(".tgz") else base
        try:
            validate_archive(data, ".tar.gz")
        except Exception as exc:
            raise UploadValidationError(f"Invalid TAR.GZ archive: {exc}") from exc
        return "archive", "application/gzip"

    audio_mime = detect_audio_mime(data, filename)
    if audio_mime:
        return "audio", audio_mime

    # For text / markdown / source code: reject binary null bytes and verify valid UTF-8
    if b"\x00" in data[:8192]:
        raise UploadValidationError("Unsupported binary file type")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UploadValidationError("Unsupported file encoding (expected UTF-8 text, PDF, Office/ODF, archive, media, or image)") from exc

    if ext in (".md", ".markdown"):
        return "document", "text/markdown"
    if base in EXACT_TEXT_NAMES:
        return "document", "text/plain"
    if ext and ext not in TEXT_EXTENSIONS:
        raise UploadValidationError(f"Unsupported text extension: {ext}")
    return "document", "text/plain"


def validate_and_store_upload(
    data: bytes,
    filename: str,
    uploads_dir: Path,
    *,
    max_bytes: int = 12_000_000,
    max_image_pixels: int = 25_000_000,
) -> StoredUpload:
    """Validate uploaded bytes and persist safely under uploads_dir."""
    if not data:
        raise UploadValidationError("Empty upload")
    if len(data) > max_bytes:
        raise UploadValidationError(f"Upload exceeds limit ({len(data)} > {max_bytes} bytes)")

    safe_name = Path(filename or "upload").name.strip() or "upload"
    kind, mime = _detect_magic(data, safe_name)

    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    sample_rate: int | None = None
    channels: int | None = None
    store_bytes = data
    ext_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "application/pdf": ".pdf",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
        "application/vnd.oasis.opendocument.text": ".odt",
        "application/vnd.oasis.opendocument.spreadsheet": ".ods",
        "application/zip": ".zip",
        "application/gzip": ".tar.gz",
        "video/mp4": ".mp4",
        "video/quicktime": ".mov",
        "video/x-matroska": ".mkv",
        "video/webm": ".webm",
        "video/x-msvideo": ".avi",
        "text/markdown": ".md",
        "text/plain": ".txt",
        "audio/wav": ".wav",
        "audio/mpeg": ".mp3",
        "audio/flac": ".flac",
    }

    if kind == "audio":
        try:
            ainfo = prepare_audio_for_storage(data, safe_name)
        except ValueError as exc:
            raise UploadValidationError(str(exc)) from exc
        store_bytes = ainfo.data
        mime = ainfo.mime_type
        duration_s = ainfo.duration_s
        sample_rate = ainfo.sample_rate
        channels = ainfo.channels

    if kind == "image":
        try:
            with Image.open(io.BytesIO(data)) as img:
                fmt = (img.format or "").upper()
                if fmt not in IMAGE_MIMES:
                    raise UploadValidationError(f"Unsupported image format: {fmt}")
                mime = IMAGE_MIMES[fmt]
                img.verify()
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
        except UploadValidationError:
            raise
        except Exception as exc:
            raise UploadValidationError(f"Corrupt or invalid image file: {exc}") from exc

        if width * height > max_image_pixels:
            raise UploadValidationError(f"Image resolution {width}x{height} exceeds pixel limit")

    sha256 = hashlib.sha256(store_bytes).hexdigest()
    out_name = f"{secrets.token_hex(16)}{ext_map.get(mime, '.bin')}"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    out_path = (uploads_dir / out_name).resolve()
    if uploads_dir.resolve() not in out_path.parents:
        raise UploadValidationError("Invalid upload destination")

    out_path.write_bytes(store_bytes)
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass

    return StoredUpload(
        kind=kind,
        filename=safe_name,
        mime_type=mime,
        byte_size=len(store_bytes),
        sha256=sha256,
        storage_path=out_path,
        width=width,
        height=height,
        duration_s=duration_s,
        sample_rate=sample_rate,
        channels=channels,
    )

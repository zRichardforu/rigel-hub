"""Validated text, document and archive adapters; optional libraries load on demand."""
from __future__ import annotations

import importlib.util
import io
import json
import math
import stat
import tarfile
import tomllib
import zipfile
from pathlib import PurePosixPath
from xml.etree import ElementTree

TEXT_MIMES = {ext: "text/plain" for ext in (
    ".txt", ".log", ".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx",
    ".py", ".js", ".ts", ".html", ".css",
    ".yaml", ".yml", ".toml", ".ini", ".xml", ".sh", ".sql", ".tsv", ".cmake")}
TEXT_MIMES.update({".md": "text/markdown", ".json": "application/json", ".csv": "text/csv"})
EXACT_TEXT_NAMES = {"Makefile", "Dockerfile", "Jenkinsfile", "CMakeLists.txt", "README", "LICENSE"}
DOCUMENTS = {
    ".xlsx": ("openpyxl", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ".docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".pdf": ("reportlab", "application/pdf"),
    ".pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".odt": ("odf", "application/vnd.oasis.opendocument.text"),
    ".ods": ("odf", "application/vnd.oasis.opendocument.spreadsheet"),
}
MAX_FILE_BYTES = 4_000_000
MAX_TEXT_BYTES = 512_000
MAX_ARCHIVE_ENTRIES = 64
MAX_EXPANDED_BYTES = 16_000_000


def safe_relative_name(name: str, *, allow_hidden: bool = False) -> str:
    if not name or len(name.encode("utf-8")) > 240 or "\\" in name or ":" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("Invalid filename")
    parts = name.split("/")
    if len(parts) > 5 or any(p in {"", ".", ".."} or (p.startswith(".") and not allow_hidden) for p in parts) or PurePosixPath(name).is_absolute():
        raise ValueError("Use a safe relative filename with no hidden or parent path components")
    return name


def extension(name: str) -> str:
    low = name.lower()
    if low.endswith(".tar.gz"):
        return ".tar.gz"
    base = PurePosixPath(name).name
    if base in EXACT_TEXT_NAMES:
        return ".txt"
    return PurePosixPath(name).suffix.lower()


def available_formats() -> dict:
    return {"text": sorted(TEXT_MIMES), "archives": [".zip", ".tar.gz"],
            "documents": {ext: {"available": importlib.util.find_spec(module) is not None, "dependency": module}
                          for ext, (module, _) in DOCUMENTS.items()},
            "max_file_bytes": MAX_FILE_BYTES, "max_text_bytes": MAX_TEXT_BYTES,
            "max_archive_entries": MAX_ARCHIVE_ENTRIES}


def validate_archive(raw: bytes, ext: str) -> None:
    total = 0
    seen = set()
    def check(name, size, special=False):
        nonlocal total
        safe_relative_name(name.rstrip("/"))
        if name in seen or special:
            raise ValueError("Archive contains duplicate names or special/link entries")
        seen.add(name)
        total += size
        if len(seen) > MAX_ARCHIVE_ENTRIES or total > MAX_EXPANDED_BYTES:
            raise ValueError("Archive exceeds expanded file/count limits")
    if ext == ".zip":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for entry in archive.infolist():
                check(entry.filename, entry.file_size, stat.S_ISLNK(entry.external_attr >> 16) or bool(entry.flag_bits & 1))
                if entry.file_size > max(1, entry.compress_size) * 200:
                    raise ValueError("Archive compression ratio exceeds limit")
            if archive.testzip() is not None:
                raise ValueError("Archive checksum mismatch")
    else:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
            for entry in archive:
                check(entry.name, entry.size, not (entry.isfile() or entry.isdir()))
            if total > max(1, len(raw)) * 200:
                raise ValueError("Archive compression ratio exceeds limit")


def validate_file(raw: bytes, name: str) -> str:
    try:
        return _validate_file(raw, name)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Invalid file contents: {exc}") from exc


def _validate_file(raw: bytes, name: str) -> str:
    safe_relative_name(name)
    ext = extension(name)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("File exceeds byte limit")
    if ext in TEXT_MIMES:
        if len(raw) > MAX_TEXT_BYTES:
            raise ValueError("Text file exceeds byte limit")
        text = raw.decode("utf-8")
        if "\0" in text:
            raise ValueError("Text files cannot contain NUL bytes")
        if ext == ".json":
            json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"Invalid JSON constant: {value}")))
        elif ext == ".toml":
            tomllib.loads(text)
        elif ext == ".xml":
            if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
                raise ValueError("XML entities and DTDs are disabled")
            ElementTree.fromstring(text)
        return TEXT_MIMES[ext]
    if ext in {".zip", ".tar.gz"}:
        validate_archive(raw, ext)
        return "application/zip" if ext == ".zip" else "application/gzip"
    if ext not in DOCUMENTS:
        raise ValueError(f"Unsupported generated format: {ext}")
    module, mime = DOCUMENTS[ext]
    if importlib.util.find_spec(module) is None:
        raise ValueError(f"{ext} requires optional document dependency {module}; no file was registered")
    if ext in {".xlsx", ".docx", ".pptx", ".odt", ".ods"}:
        # OOXML / ODF archives must stay bounded and free of traversal/symlinks/encryption.
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if len(z.infolist()) > 512 or sum(i.file_size for i in z.infolist()) > MAX_EXPANDED_BYTES:
                raise ValueError("Document expands beyond configured limits")
            for item in z.infolist():
                safe_relative_name(item.filename.rstrip("/"), allow_hidden=True)
                if item.flag_bits & 1 or stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError("Encrypted or linked document entries are unsupported")
            if z.testzip():
                raise ValueError("Corrupt document ZIP")
        if ext == ".xlsx":
            import openpyxl
            book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False)
            try:
                for sheet in book:
                    if sheet.max_row > 10_000 or sheet.max_column > 100:
                        raise ValueError("Spreadsheet dimensions exceed limits")
                    for row in sheet.iter_rows():
                        for cell in row:
                            if cell.data_type == "f":
                                raise ValueError("Generated spreadsheet formulas are disabled")
            finally:
                book.close()
        elif ext == ".docx":
            from docx import Document
            doc = Document(io.BytesIO(raw))
            _ = len(doc.paragraphs)
        elif ext == ".pptx":
            from pptx import Presentation
            prs = Presentation(io.BytesIO(raw))
            if len(prs.slides) < 1:
                raise ValueError("Presentation must contain at least 1 slide")
        elif ext in {".odt", ".ods"}:
            from odf.opendocument import load as odf_load
            odf_doc = odf_load(io.BytesIO(raw))
            if odf_doc.body is None:
                raise ValueError("Corrupt OpenDocument structure")
    else:
        from pypdf import PdfReader
        book = PdfReader(io.BytesIO(raw), strict=True)
        if not book.pages or len(book.pages) > 100:
            raise ValueError("PDF must contain between 1 and 100 pages")
        for page in book.pages:
            page.extract_text()
    return mime


def _parse_spreadsheet_rows(content: str, fmt_name: str) -> list[list[Any]]:
    try:
        rows = json.loads(content)
    except json.JSONDecodeError:
        # Accept CSV fallback cleanly if lines look like comma-separated rows
        import csv
        rows = list(csv.reader(io.StringIO(content)))
    if not isinstance(rows, list) or not rows or len(rows) > 10_000:
        raise ValueError(f"{fmt_name} content must be a nonempty array of at most 10000 rows")
    for row in rows:
        if not isinstance(row, list) or len(row) > 100:
            raise ValueError("Each spreadsheet row must contain at most 100 cells")
        for value in row:
            if value is not None and (not isinstance(value, (str, bool, int, float)) or isinstance(value, float) and not math.isfinite(value)):
                raise ValueError("Invalid spreadsheet cell")
    return rows


def generate_file(name: str, content: str) -> tuple[bytes, str]:
    safe_relative_name(name)
    ext = extension(name)
    if len(content.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError("Input content exceeds byte limit")
    if ext in TEXT_MIMES:
        raw = content.encode("utf-8")
    elif ext in DOCUMENTS:
        module, _ = DOCUMENTS[ext]
        if importlib.util.find_spec(module) is None:
            raise ValueError(f"{ext} requires optional dependency {module}; install requirements-documents.txt")
        buf = io.BytesIO()
        if ext == ".xlsx":
            import openpyxl
            rows = _parse_spreadsheet_rows(content, "XLSX")
            book = openpyxl.Workbook()
            for row in rows:
                book.active.append(row)
                for cell in book.active[book.active.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"  # Never interpret source strings as formulas.
            book.save(buf)
            book.close()
        elif ext == ".ods":
            from odf.opendocument import OpenDocumentSpreadsheet
            from odf.table import Table, TableCell, TableRow
            from odf.text import P
            rows = _parse_spreadsheet_rows(content, "ODS")
            doc = OpenDocumentSpreadsheet()
            table = Table(name="Sheet1")
            for row in rows:
                tr = TableRow()
                for val in row:
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        tc = TableCell(valuetype="float", value=str(val))
                        tc.addElement(P(text=str(val)))
                    elif isinstance(val, bool):
                        tc = TableCell(valuetype="boolean", booleanvalue="true" if val else "false")
                        tc.addElement(P(text="TRUE" if val else "FALSE"))
                    else:
                        s_val = "" if val is None else str(val)
                        tc = TableCell(valuetype="string")
                        tc.addElement(P(text=s_val))
                    tr.addElement(tc)
                table.addElement(tr)
            doc.spreadsheet.addElement(table)
            doc.save(buf)
        elif ext == ".docx":
            from docx import Document
            doc = Document()
            for paragraph in content.splitlines():
                doc.add_paragraph(paragraph)
            doc.save(buf)
        elif ext == ".odt":
            from odf.opendocument import OpenDocumentText
            from odf.text import H, P
            doc = OpenDocumentText()
            for line in content.splitlines():
                if line.startswith("# "):
                    doc.text.addElement(H(outlinelevel=1, text=line[2:].strip()))
                elif line.startswith("## "):
                    doc.text.addElement(H(outlinelevel=2, text=line[3:].strip()))
                else:
                    doc.text.addElement(P(text=line))
            doc.save(buf)
        elif ext == ".pptx":
            from pptx import Presentation
            prs = Presentation()
            slides_spec: list[dict[str, Any]] = []
            stripped = content.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                    if isinstance(parsed, dict) and isinstance(parsed.get("slides"), list):
                        slides_spec = [s for s in parsed["slides"] if isinstance(s, dict)]
                    elif isinstance(parsed, list):
                        slides_spec = [s for s in parsed if isinstance(s, dict)]
                except Exception:
                    slides_spec = []
            if not slides_spec:
                sections = [s.strip() for s in content.split("\n---\n") if s.strip()] or [content]
                for idx, sec in enumerate(sections, 1):
                    lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
                    title = lines[0].lstrip("#").strip() if lines else f"Slide {idx}"
                    bullets = [ln.lstrip("-* ").strip() for ln in lines[1:]] if len(lines) > 1 else []
                    slides_spec.append({"title": title, "bullets": bullets})
            for idx, s in enumerate(slides_spec[:50]):
                layout = prs.slide_layouts[0] if idx == 0 and not s.get("bullets") else prs.slide_layouts[1]
                slide = prs.slides.add_slide(layout)
                if slide.shapes.title:
                    slide.shapes.title.text = str(s.get("title") or f"Slide {idx + 1}")[:200]
                bullets = [str(b) for b in (s.get("bullets") or []) if b]
                body_text = str(s.get("body") or s.get("content") or "").strip()
                if body_text and not bullets:
                    bullets = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
                if len(slide.placeholders) > 1 and bullets:
                    tf = slide.placeholders[1].text_frame
                    tf.text = bullets[0]
                    for b in bullets[1:20]:
                        tf.add_paragraph().text = b
            prs.save(buf)
        else:
            import textwrap
            from reportlab.pdfgen.canvas import Canvas
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from pathlib import Path
            font_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
            if not font_path.is_file():
                raise ValueError("Unicode PDF font DejaVuSans is unavailable")
            if "RigelUnicode" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("RigelUnicode", str(font_path)))
            canvas = Canvas(buf)
            y = 800
            for raw_line in content.splitlines() or [""]:
                wrapped = textwrap.wrap(raw_line, width=86, replace_whitespace=False) or [""]
                for line in wrapped:
                    if y < 50:
                        canvas.showPage()
                        y = 800
                    canvas.setFont("RigelUnicode", 11)
                    canvas.drawString(40, y, line)
                    y -= 16
            canvas.save()
        raw = buf.getvalue()
    else:
        raise ValueError("Use export_files to create ZIP/TAR.GZ from verified artifact IDs")
    return raw, validate_file(raw, name)


def match_fenced_source_files(text: str, missing_filenames: list[str]) -> list[tuple[str, str]]:
    """Strictly match unambiguous fenced code blocks to requested text/source filenames.

    Never guesses binary documents or ambiguous multi-block pairings.
    """
    import re

    targets = [
        fn for fn in (missing_filenames or [])
        if extension(fn) in TEXT_MIMES or PurePosixPath(fn).name in EXACT_TEXT_NAMES
    ]
    if not targets or not text:
        return []

    fence_re = re.compile(r"```([A-Za-z0-9_+.#-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)
    blocks: list[dict[str, str]] = []
    for m in fence_re.finditer(text):
        start = m.start()
        pre_slice = text[max(0, start - 260) : start]
        pre_lines = [ln.strip() for ln in pre_slice.splitlines() if ln.strip()][-3:]
        code_body = m.group(2)
        if not code_body.strip():
            continue
        blocks.append(
            {
                "lang": (m.group(1) or "").strip().lower(),
                "pre": "\n".join(pre_lines),
                "code": code_body,
                "head": "\n".join(code_body.splitlines()[:4]),
            }
        )
    if not blocks:
        return []

    used_blocks: set[int] = set()
    matched: dict[str, str] = {}

    def _name_variants(fname: str) -> list[str]:
        base = PurePosixPath(fname).name
        vars_list = [fname.lower()]
        if base.lower() not in vars_list:
            vars_list.append(base.lower())
        return vars_list

    # Pass 1: explicit filename cue in preceding header/text or top comment lines inside block
    for fn in targets:
        variants = _name_variants(fn)
        hits: list[int] = []
        for idx, blk in enumerate(blocks):
            if idx in used_blocks:
                continue
            hay = (blk["pre"] + "\n" + blk["head"]).lower()
            if any(
                re.search(rf"(?:^|[^A-Za-z0-9_.-]){re.escape(v)}(?:[^A-Za-z0-9_.-]|$)", hay)
                for v in variants
            ):
                hits.append(idx)
        if len(hits) == 1:
            used_blocks.add(hits[0])
            matched[fn] = blocks[hits[0]]["code"]

    # Pass 2: unique header/implementation heuristic for remaining C/C++/Python/Web files
    remaining_fn = [fn for fn in targets if fn not in matched]
    remaining_idx = [idx for idx in range(len(blocks)) if idx not in used_blocks]
    if remaining_fn and len(remaining_idx) == len(remaining_fn):
        headers = [fn for fn in remaining_fn if extension(fn) in (".h", ".hh", ".hpp", ".hxx")]
        sources = [fn for fn in remaining_fn if extension(fn) in (".c", ".cc", ".cpp", ".cxx")]
        if len(headers) == 1 and len(sources) == 1 and len(remaining_fn) == 2:
            h_fn, s_fn = headers[0], sources[0]
            h_base = PurePosixPath(h_fn).name.lower()
            b0, b1 = blocks[remaining_idx[0]], blocks[remaining_idx[1]]
            def _looks_header(blk: dict[str, str]) -> bool:
                c_low = blk["code"].lower()
                return ("#pragma once" in c_low or "#ifndef" in c_low) and f'#include "{h_base}"' not in c_low
            def _looks_source(blk: dict[str, str]) -> bool:
                c_low = blk["code"].lower()
                return f'#include "{h_base}"' in c_low or "int main(" in c_low or "::" in blk["code"]
            if _looks_header(b0) and _looks_source(b1):
                matched[h_fn] = b0["code"]
                matched[s_fn] = b1["code"]
            elif _looks_header(b1) and _looks_source(b0):
                matched[h_fn] = b1["code"]
                matched[s_fn] = b0["code"]
        elif len(remaining_fn) == 1 and len(remaining_idx) == 1:
            fn = remaining_fn[0]
            blk = blocks[remaining_idx[0]]
            ext = extension(fn)
            lang = blk["lang"]
            ext_langs = {
                ".py": {"python", "py"},
                ".c": {"c", "cpp", "c++"},
                ".cc": {"cpp", "c++", "c"},
                ".cpp": {"cpp", "c++", "c"},
                ".cxx": {"cpp", "c++", "c"},
                ".h": {"c", "h", "cpp", "c++", "hpp"},
                ".hpp": {"cpp", "c++", "hpp", "h"},
                ".js": {"js", "javascript"},
                ".ts": {"ts", "typescript"},
                ".html": {"html"},
                ".css": {"css"},
                ".json": {"json"},
                ".yaml": {"yaml", "yml"},
                ".yml": {"yaml", "yml"},
                ".toml": {"toml"},
                ".sh": {"sh", "bash", "shell"},
                ".sql": {"sql"},
                ".cmake": {"cmake"},
                ".txt": {"", "text", "plaintext", "cmake", "txt"},
                ".md": {"md", "markdown"},
            }
            if not lang or lang in ext_langs.get(ext, set()):
                matched[fn] = blk["code"]

    return [(fn, matched[fn]) for fn in targets if fn in matched]

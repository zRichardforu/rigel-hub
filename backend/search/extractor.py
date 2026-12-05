"""SSRF-safe webpage HTML and PDF text extraction with prompt-injection framing."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

import httpx
import trafilatura
from bs4 import BeautifulSoup
from pypdf import PdfReader

from backend.security.ssrf import safe_fetch


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e]")


@dataclass
class ExtractedContent:
    """Extracted untrusted external document content."""

    url: str
    title: str
    content_type: str
    text: str
    truncated: bool
    page_count: int | None = None

    def as_untrusted_block(self) -> str:
        """Frame content explicitly as untrusted external data."""
        return (
            f'<untrusted_external_content url="{self.url}" title="{self.title}">\n'
            f"{self.text}\n"
            "</untrusted_external_content>"
        )


def _clean_text(text: str, max_chars: int) -> tuple[str, bool]:
    cleaned = _CTRL_RE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > max_chars:
        return cleaned[:max_chars] + "\n...[truncated]", True
    return cleaned, False


def extract_html_text(raw_html: str, *, max_chars: int = 16_000) -> tuple[str, str, bool]:
    """Extract page title and readable main body using Trafilatura with BeautifulSoup fallback."""
    title = ""
    soup = BeautifulSoup(raw_html, "lxml")
    if soup.title and soup.title.string:
        title = soup.title.string.strip()[:250]

    extracted = trafilatura.extract(
        raw_html,
        include_comments=False,
        include_tables=True,
        no_fallback=False,
        output_format="txt",
    )
    if not extracted or len(extracted.strip()) < 40:
        for tag in soup(["script", "style", "noscript", "template", "svg", "iframe"]):
            tag.decompose()
        extracted = soup.get_text("\n", strip=True)

    text, truncated = _clean_text(extracted or "", max_chars)
    return title, text, truncated


def extract_pdf_bytes(
    data: bytes,
    *,
    max_pages: int = 20,
    max_chars: int = 16_000,
) -> tuple[str, int, bool]:
    """Extract PDF text cleanly within strict page and character budgets."""
    reader = PdfReader(io.BytesIO(data))
    total_pages = len(reader.pages)
    limit_pages = min(total_pages, max_pages)
    parts: list[str] = []
    acc = 0
    for idx in range(limit_pages):
        page_txt = (reader.pages[idx].extract_text() or "").strip()
        if page_txt:
            parts.append(f"[Page {idx + 1}]\n{page_txt}")
            acc += len(page_txt)
            if acc >= max_chars:
                break
    text, truncated = _clean_text("\n\n".join(parts), max_chars)
    return text, total_pages, truncated or (total_pages > max_pages)


async def fetch_and_extract(
    url: str,
    *,
    timeout_s: float = 12.0,
    max_page_bytes: int = 1_500_000,
    max_pdf_bytes: int = 4_000_000,
    max_pdf_pages: int = 20,
    max_chars: int = 16_000,
    resolve_dns: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ExtractedContent:
    """Safely fetch a public URL and extract bounded HTML, PDF, or plain text."""
    res = await safe_fetch(
        url,
        timeout_s=timeout_s,
        max_bytes=max(max_page_bytes, max_pdf_bytes),
        resolve_dns=resolve_dns,
        transport=transport,
    )
    ct = res.content_type
    if "application/pdf" in ct or res.body.startswith(b"%PDF-"):
        if len(res.body) > max_pdf_bytes:
            body = res.body[:max_pdf_bytes]
            pdf_trunc = True
        else:
            body = res.body
            pdf_trunc = res.truncated
        text, pages, text_trunc = extract_pdf_bytes(
            body, max_pages=max_pdf_pages, max_chars=max_chars
        )
        return ExtractedContent(
            url=res.final_url,
            title=res.final_url.rsplit("/", 1)[-1] or "PDF Document",
            content_type="application/pdf",
            text=text,
            truncated=pdf_trunc or text_trunc,
            page_count=pages,
        )

    if "html" in ct or "xml" in ct or res.body.lstrip().startswith((b"<!", b"<html", b"<HTML")):
        raw_html = res.body[:max_page_bytes].decode("utf-8", errors="replace")
        title, text, text_trunc = extract_html_text(raw_html, max_chars=max_chars)
        return ExtractedContent(
            url=res.final_url,
            title=title or res.final_url,
            content_type="text/html",
            text=text,
            truncated=res.truncated or text_trunc,
        )

    if ct.startswith("text/") or "json" in ct:
        raw_txt = res.body[:max_page_bytes].decode("utf-8", errors="replace")
        text, text_trunc = _clean_text(raw_txt, max_chars)
        return ExtractedContent(
            url=res.final_url,
            title=res.final_url,
            content_type=ct or "text/plain",
            text=text,
            truncated=res.truncated or text_trunc,
        )

    raise ValueError(f"Unsupported remote content type: {ct or 'unknown'}")


def find_in_text(text: str, query: str, *, max_matches: int = 6, window: int = 320) -> list[str]:
    """Locate contextual snippets around keyword or phrase occurrences inside extracted text."""
    q = query.strip()
    if not q or not text:
        return []
    pattern = re.compile(re.escape(q), re.IGNORECASE)
    excerpts: list[str] = []
    last_end = -1
    for m in pattern.finditer(text):
        if m.start() < last_end:
            continue
        start = max(0, m.start() - window // 2)
        end = min(len(text), m.end() + window // 2)
        snippet = text[start:end].strip()
        if start > 0:
            snippet = "..." + snippet
        if end < len(text):
            snippet = snippet + "..."
        excerpts.append(snippet)
        last_end = end
        if len(excerpts) >= max_matches:
            break
    if not excerpts:
        # Fallback: match individual words if exact phrase didn't match
        words = [w for w in re.findall(r"\w{3,}", q)][:4]
        if words:
            w_pat = re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE)
            for m in w_pat.finditer(text):
                if m.start() < last_end:
                    continue
                start = max(0, m.start() - window // 2)
                end = min(len(text), m.end() + window // 2)
                excerpts.append(text[start:end].strip())
                last_end = end
                if len(excerpts) >= max_matches:
                    break
    return excerpts

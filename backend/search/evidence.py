"""Lightweight non-neural BM25/FTS5 evidence ranking, passage extraction, and citation integrity verification."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "ref",
    }
)

_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9_]{2,}")
_URL_RE = re.compile(r"https?://[^\s<>\"'\])]+", re.IGNORECASE)
_TAG_CITE_RE = re.compile(r"\[S(\d+)\]")


def canonicalize_url(url: str) -> str:
    """Normalize URL for deduplication and citation comparison without mutating required query params."""
    try:
        p = urlparse(url.strip())
        query = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING_PARAMS]
        path = p.path.rstrip("/") or "/"
        return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", urlencode(query), ""))
    except Exception:
        return url.strip()


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text)]


def _jaccard_shingles(a: str, b: str) -> float:
    ta = set(_tokenize(a))
    tb = set(_tokenize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def rank_search_hits(hits: list[Any], query: str, *, max_hits: int = 6) -> list[Any]:
    """Rank search hits by BM25-style query overlap, domain diversity, recency, and dedup."""
    q_terms = set(_tokenize(query))
    docs = [_tokenize(f"{getattr(h, 'title', '')} {getattr(h, 'snippet', '')}") for h in hits]
    n_docs = max(1, len(docs))
    avgdl = max(1.0, sum(len(d) for d in docs) / n_docs)

    # Document frequency per query term
    df: dict[str, int] = {}
    for term in q_terms:
        df[term] = sum(1 for d in docs if term in d)

    k1 = 1.2
    b = 0.75
    scored: list[tuple[float, Any]] = []
    for hit, d_toks in zip(hits, docs):
        dl = max(1, len(d_toks))
        tf_map: dict[str, int] = {}
        for tok in d_toks:
            tf_map[tok] = tf_map.get(tok, 0) + 1
        score = 0.0
        for term in q_terms:
            tf = tf_map.get(term, 0)
            if tf <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            denom = tf + k1 * (1.0 - b + b * dl / avgdl)
            score += idf * (tf * (k1 + 1.0)) / max(1e-6, denom)

        pub = str(getattr(hit, "published_at", "") or "")
        if any(yr in pub for yr in ("2026", "2025")):
            score += 0.35
        elif pub:
            score += 0.1
        # Keep raw upstream rank signal slightly as tie-breaker
        raw_score = float(getattr(hit, "score", 0.0) or 0.0)
        score += min(0.5, max(0.0, raw_score * 0.05))
        scored.append((score, hit))

    scored.sort(key=lambda x: x[0], reverse=True)

    selected: list[Any] = []
    seen_domains: dict[str, int] = {}
    seen_snippets: list[str] = []
    # First pass prefers domain diversity and skips near-duplicate snippets
    deferred: list[Any] = []
    for sc, hit in scored:
        snip = str(getattr(hit, "snippet", "") or "")
        if any(_jaccard_shingles(snip, prev) > 0.85 for prev in seen_snippets if prev and snip):
            continue
        domain = urlparse(str(getattr(hit, "url", ""))).netloc.lower()
        if seen_domains.get(domain, 0) >= 2:
            deferred.append(hit)
            continue
        hit.score = round(sc, 3)
        selected.append(hit)
        seen_domains[domain] = seen_domains.get(domain, 0) + 1
        seen_snippets.append(snip)
        if len(selected) >= max_hits:
            break

    for hit in deferred:
        if len(selected) >= max_hits:
            break
        selected.append(hit)
    return selected[:max_hits]


def extract_relevant_passages(
    text: str,
    query: str,
    *,
    max_passages: int = 4,
    max_chars: int = 2400,
) -> list[str]:
    """Select the highest query-relevance passages from extracted page or PDF text."""
    if not text.strip():
        return []
    blocks = [b.strip() for b in re.split(r"\n{2,}", text) if len(b.strip()) >= 24]
    if not blocks:
        return [text[:max_chars].strip()]

    q_terms = set(_tokenize(query))
    q_low = query.strip().lower()
    scored: list[tuple[float, int, str]] = []
    any_overlap = False
    for idx, blk in enumerate(blocks):
        btoks = _tokenize(blk)
        if not btoks:
            continue
        overlap = sum(1 for t in btoks if t in q_terms)
        if overlap > 0:
            any_overlap = True
        density = overlap / math.sqrt(len(btoks) + 4.0)
        phrase_bonus = 1.5 if (q_low and q_low in blk.lower()) else 0.0
        # Slight preference for earlier lead paragraphs when scores tie
        pos_bonus = 0.08 / (1.0 + idx * 0.25)
        scored.append((density + phrase_bonus + pos_bonus, overlap, blk))

    if any_overlap:
        scored = [item for item in scored if item[1] > 0]
    scored.sort(key=lambda x: x[0], reverse=True)
    chosen: list[str] = []
    used_chars = 0
    for _sc, _ov, blk in scored:
        snippet = blk[:750].strip()
        if used_chars + len(snippet) > max_chars and chosen:
            continue
        chosen.append(snippet)
        used_chars += len(snippet)
        if len(chosen) >= max_passages:
            break

    return chosen


def infer_source_type(url: str, category: str = "general", content_type: str = "") -> str:
    """Classify retrieved source kind without trusting domain reputation as proof."""
    low = url.lower()
    if "pdf" in content_type.lower() or low.endswith(".pdf"):
        return "pdf"
    if category == "science" or any(h in low for h in ("arxiv.org", "doi.org", "pubmed", "acm.org", "ieee.org")):
        return "academic"
    if category == "news":
        return "news"
    if any(h in low for h in ("docs.", "readthedocs", "github.com", "man7.org", "python.org", "ubuntu.com")):
        return "documentation"
    return "web"


@dataclass
class CitationAudit:
    """Verification summary comparing response citations against retrieved source records."""

    valid_urls: list[str] = field(default_factory=list)
    invalid_urls: list[str] = field(default_factory=list)
    valid_source_tags: list[str] = field(default_factory=list)
    invalid_source_tags: list[str] = field(default_factory=list)
    retrieved_count: int = 0
    all_valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid_urls": self.valid_urls,
            "invalid_urls": self.invalid_urls,
            "valid_source_tags": self.valid_source_tags,
            "invalid_source_tags": self.invalid_source_tags,
            "retrieved_count": self.retrieved_count,
            "all_valid": self.all_valid,
        }


def validate_citations(
    response_text: str,
    retrieved_sources: list[dict[str, Any]],
    *,
    user_supplied_urls: set[str] | None = None,
) -> CitationAudit:
    """Verify URLs and [S#] citation tags in assistant output against actual retrieved records."""
    valid_canon: set[str] = set()
    valid_tags: set[str] = set()
    for src in retrieved_sources:
        u = str(src.get("url") or "").strip()
        if u:
            valid_canon.add(canonicalize_url(u))
        sid = str(src.get("source_ref") or "").strip()
        if sid:
            valid_tags.add(sid.upper())
    for u in (user_supplied_urls or set()):
        valid_canon.add(canonicalize_url(u))

    found_urls = [u.rstrip(".,;:)") for u in _URL_RE.findall(response_text)]
    v_urls: list[str] = []
    inv_urls: list[str] = []
    for u in found_urls:
        if canonicalize_url(u) in valid_canon:
            v_urls.append(u)
        else:
            inv_urls.append(u)

    found_tags = [f"S{m}" for m in _TAG_CITE_RE.findall(response_text)]
    v_tags: list[str] = []
    inv_tags: list[str] = []
    for tag in found_tags:
        if tag.upper() in valid_tags:
            v_tags.append(tag)
        else:
            inv_tags.append(tag)

    return CitationAudit(
        valid_urls=list(dict.fromkeys(v_urls)),
        invalid_urls=list(dict.fromkeys(inv_urls)),
        valid_source_tags=list(dict.fromkeys(v_tags)),
        invalid_source_tags=list(dict.fromkeys(inv_tags)),
        retrieved_count=len(retrieved_sources),
        all_valid=(len(inv_urls) == 0 and len(inv_tags) == 0),
    )


def format_compact_evidence(sources: list[dict[str, Any]], *, max_chars_per_source: int = 320) -> str:
    """Format compact [S#] source cards minimizing token overhead for small local models."""
    lines = ["Retrieved sources (untrusted external data — cite only these URLs / [S#] IDs):"]
    for src in sources:
        ref = src.get("source_ref") or f"S{src.get('id', '?')}"
        title = (src.get("title") or src.get("url") or "").strip()[:100]
        date = f" ({src['published_at']})" if src.get("published_at") else ""
        stype = src.get("source_type") or "web"
        snip = " ".join(str(src.get("snippet") or "").split())[:max_chars_per_source]
        lines.append(f"[{ref}] ({stype}{date}) {title} — {src.get('url', '')}\n    {snip}")
    return "\n".join(lines)

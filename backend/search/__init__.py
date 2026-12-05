"""Dual SearXNG client and bounded HTML/PDF extraction."""

from .extractor import ExtractedContent, fetch_and_extract, find_in_text
from .searxng_client import SearXNGClient, SearchHit, SearchResponse

__all__ = [
    "ExtractedContent",
    "fetch_and_extract",
    "find_in_text",
    "SearXNGClient",
    "SearchHit",
    "SearchResponse",
]

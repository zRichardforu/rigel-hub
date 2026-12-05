"""Token-aware context management and lightweight FTS5 document ingestion."""

from .documents import chunk_text, extract_document_text, ingest_document
from .manager import ContextBudgetResult, ContextManager, estimate_tokens_fallback

__all__ = [
    "chunk_text",
    "extract_document_text",
    "ingest_document",
    "ContextBudgetResult",
    "ContextManager",
    "estimate_tokens_fallback",
]

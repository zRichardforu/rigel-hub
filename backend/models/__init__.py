"""GGUF inspection, model catalog, hardware memory estimation, and routing."""

from .catalog import CatalogEntry, ModelCatalog
from .gguf_meta import GGUFMetadata, SUPPORTED_ARCHITECTURES, inspect_gguf
from .memory import MemoryEstimate, estimate_memory, probe_system_memory
from .router import route_model

__all__ = [
    "CatalogEntry",
    "ModelCatalog",
    "GGUFMetadata",
    "SUPPORTED_ARCHITECTURES",
    "inspect_gguf",
    "MemoryEstimate",
    "estimate_memory",
    "probe_system_memory",
    "route_model",
]

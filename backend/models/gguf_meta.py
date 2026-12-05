"""Lightweight pure-Python GGUF metadata reader and architecture table."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# Exact architecture keys registered in rigel.cpp_copy/src/llama-arch.cpp
SUPPORTED_ARCHITECTURES: frozenset[str] = frozenset(
    {
        "clip",
        "llama",
        "llama4",
        "deci",
        "falcon",
        "grok",
        "gpt2",
        "gptj",
        "gptneox",
        "mpt",
        "baichuan",
        "starcoder",
        "refact",
        "bert",
        "modern-bert",
        "nomic-bert",
        "nomic-bert-moe",
        "neo-bert",
        "jina-bert-v2",
        "jina-bert-v3",
        "eurobert",
        "bloom",
        "stablelm",
        "qwen",
        "qwen2",
        "qwen2moe",
        "qwen2vl",
        "sensenova_u1",
        "qwen3",
        "flint",
        "qwen3moe",
        "clover_moe",
        "qwen3next",
        "qwen3vl",
        "qwen3vlmoe",
        "qwen35",
        "qwen35moe",
        "clef",
        "vllm-decision2",
        "qwen4exp",
        "phi2",
        "phi3",
        "phimoe",
        "plamo",
        "plamo2",
        "plamo3",
        "codeshell",
        "orion",
        "internlm2",
        "minicpm",
        "minicpm3",
        "gemma",
        "gemma2",
        "gemma3",
        "gemma3n",
        "gemma4",
        "gemma4-assistant",
        "gemma-embedding",
        "gemma-embedding2",
        "starcoder2",
        "mamba",
        "mamba2",
        "maple",
        "jamba",
        "falcon-h1",
        "xverse",
        "command-r",
        "cohere2",
        "cohere2moe",
        "dbrx",
        "olmo",
        "olmo2",
        "olmoe",
        "muse-glimmer",
        "muse-spark",
        "openelm",
        "arctic",
        "deepseek",
        "deepseek2",
        "deepseek2-ocr",
        "deepseek32",
        "deepseek4",
        "deepseek41",
        "xing4_0",
        "chatglm",
        "glm4",
        "glm4moe",
        "glm-dsa",
        "bitnet",
        "t5",
        "t5encoder",
        "jais",
        "jais2",
        "nemotron",
        "nemotron_h",
        "nemotron_h_moe",
        "metis16",
        "exaone",
        "exaone4",
        "exaone-moe",
        "rwkv6",
        "rwkv6qwen2",
        "rwkv7",
        "arwkv7",
        "granite",
        "granitemoe",
        "granitehybrid",
        "graniteswitch",
        "granite_swa",
        "chameleon",
        "wavtokenizer-dec",
        "plm",
        "bailingmoe",
        "bailingmoe2",
        "bailingmoe3",
        "dots1",
        "dots3note",
        "arcee",
        "afmoe",
        "minicpm5_moe",
        "laguna",
        "ernie4_5",
        "ernie4_5-moe",
        "hunyuan-moe",
        "hunyuan-dense",
        "hunyuan_vl",
        "hy_v3",
        "hy_v4",
        "hy_v4_flash",
        "smollm3",
        "gpt-oss",
        "lfm2",
        "lfm2moe",
        "lfm3",
        "zaya1",
        "dream",
        "smallthinker",
        "llada",
        "llada-moe",
        "seed_oss",
        "grovemoe",
        "apertus",
        "minimax-01",
        "hrm_text",
        "limite",
        "minimax-m2",
        "minimax-m3",
        "cogvlm",
        "rnd1",
        "pangu-embedded",
        "mistral3",
        "eagle3",
        "dflash",
        "mistral4",
        "mistral-large4",
        "paddleocr",
        "mimo2",
        "step35",
        "spark2_5",
        "llama-embed",
        "maincoder",
        "beam",
        "domynedge",
        "glm5-next",
        "inkling2",
        "inkling2_loop",
        "k2-horizon",
        "kimi-k3",
        "kimi-k31",
        "kimi-linear",
        "kokoro",
        "kolibri1",
        "maion-coder",
        "mellum",
        "moshi",
        "nanbeige",
        "pockettts",
        "qwen3tts",
        "raon1",
        "ricursive",
        "talkie",
        "tiny-voca",
        "zonos3",
    }
)

FILE_TYPE_MAP: dict[int, str] = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
    19: "IQ2_XXS",
    20: "IQ2_XS",
    21: "Q2_K_S",
    22: "IQ3_XS",
    23: "IQ3_XXS",
    24: "IQ1_S",
    25: "IQ4_NL",
    26: "IQ3_S",
    27: "IQ3_M",
    28: "IQ2_S",
    29: "IQ2_M",
    30: "IQ4_XS",
    31: "IQ1_M",
    32: "BF16",
    36: "TQ1_0",
    37: "TQ2_0",
    38: "MXFP4_MOE",
    39: "NVFP4",
    40: "Q1_0",
    41: "Q2_0",
    42: "F8_E4M3",
}

_SCALAR_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_SCALAR_FMTS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


def _read_exact(f, n: int) -> bytes:
    buf = f.read(n)
    if len(buf) != n:
        raise EOFError("Unexpected EOF reading GGUF header")
    return buf


def _read_str(f, endian: str) -> str:
    length = struct.unpack(endian + "Q", _read_exact(f, 8))[0]
    if length > 16_000_000:
        raise ValueError(f"Implausible GGUF string length: {length}")
    if length > 32768:
        f.seek(length, 1)
        return f"<string:{length}>"
    return _read_exact(f, length).decode("utf-8", errors="replace")


def _skip_value(f, vtype: int, endian: str) -> Any:
    if vtype == 8:
        return _read_str(f, endian)
    if vtype == 9:
        etype, count = struct.unpack(endian + "IQ", _read_exact(f, 12))
        if count > 32:
            if etype in _SCALAR_SIZES:
                f.seek(count * _SCALAR_SIZES[etype], 1)
                return f"<array:{count}>"
            for _ in range(count):
                _skip_value(f, etype, endian)
            return f"<array:{count}>"
        return [_skip_value(f, etype, endian) for _ in range(count)]
    if vtype not in _SCALAR_SIZES:
        raise ValueError(f"Unknown GGUF value type: {vtype}")
    return struct.unpack(endian + _SCALAR_FMTS[vtype], _read_exact(f, _SCALAR_SIZES[vtype]))[0]


def _guess_quant_from_name(name: str) -> str:
    m = re.search(
        r"[-._]((?:IQ|TQ|Q|MXFP|NVFP|BF|F)[0-9][A-Za-z0-9_]*)(?=[-._]|$)",
        name,
        re.IGNORECASE,
    )
    return m.group(1).upper() if m else "UNKNOWN"


@dataclass
class GGUFMetadata:
    """Extracted metadata from a GGUF file header."""

    path: Path
    valid: bool = False
    version: int = 0
    tensor_count: int = 0
    architecture: str = "unknown"
    architecture_supported: bool = False
    general_type: str = "model"
    name: str = ""
    size_label: str = ""
    file_type: int | None = None
    quantization: str = "UNKNOWN"
    context_length: int | None = None
    embedding_length: int | None = None
    block_count: int | None = None
    head_count_kv: int | list[int] | None = None
    key_length: int | list[int] | None = None
    value_length: int | list[int] | None = None
    expert_count: int | None = None
    expert_used_count: int | None = None
    nextn_predict_layers: int = 0
    nextn_tensor_count: int = 0
    nextn_routed_bytes: int = 0
    nextn_other_bytes: int = 0
    nextn_inventory_complete: bool = False
    split_no: int = 0
    split_count: int = 1
    has_chat_template: bool = False
    chat_template: str = ""
    bos_token_id: int | None = None
    eos_token_id: int | None = None
    eot_token_id: int | None = None
    general_basename: str = ""
    general_finetune: str = ""
    clip_projector_type: str = ""
    is_projector: bool = False
    has_vision_encoder: bool = False
    has_audio_encoder: bool = False
    audio_projector_type: str = ""
    error: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def inspect_gguf(path: Path) -> GGUFMetadata:
    """Parse a GGUF header and KV metadata without loading tensor data."""
    meta = GGUFMetadata(path=path)
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
            if magic != b"GGUF":
                meta.error = "Invalid GGUF magic header"
                return meta
            ver_raw = _read_exact(f, 4)
            ver_le = struct.unpack("<I", ver_raw)[0]
            endian = "<" if ver_le <= 16 else ">"
            version = struct.unpack(endian + "I", ver_raw)[0]
            if version not in (2, 3):
                meta.error = f"Unsupported GGUF version {version}"
                return meta
            tensor_count, kv_count = struct.unpack(endian + "QQ", _read_exact(f, 16))
            meta.version = version
            meta.tensor_count = tensor_count

            kv: dict[str, Any] = {}
            keep_prefixes = (
                "general.",
                "split.",
                "clip.",
                "tokenizer.chat_template",
                "tokenizer.ggml.bos_token_id",
                "tokenizer.ggml.eos_token_id",
                "tokenizer.ggml.eot_token_id",
                "tokenizer.ggml.pre",
                "tokenizer.ggml.model",
            )
            for _ in range(min(kv_count, 50_000)):
                key = _read_str(f, endian)
                vtype = struct.unpack(endian + "I", _read_exact(f, 4))[0]
                val = _skip_value(f, vtype, endian)
                if key.startswith(keep_prefixes) or any(
                    key.endswith(suf)
                    for suf in (
                        ".context_length",
                        ".embedding_length",
                        ".block_count",
                        ".attention.head_count",
                        ".attention.head_count_kv",
                        ".attention.key_length",
                        ".attention.value_length",
                        ".expert_count",
                        ".expert_used_count",
                        ".nextn_predict_layers",
                    )
                ):
                    kv[key] = val

            arch = str(kv.get("general.architecture") or "unknown").lower()
            gtype = str(kv.get("general.type") or "model").lower()
            ftype = kv.get("general.file_type")
            ftype_int = int(ftype) if isinstance(ftype, int) else None
            quant = FILE_TYPE_MAP.get(ftype_int, "") if ftype_int is not None else ""
            if not quant:
                quant = _guess_quant_from_name(path.name)

            is_proj = (
                gtype == "mmproj"
                or arch == "clip"
                or "mmproj" in path.name.lower()
                or bool(kv.get("clip.projector_type"))
            )

            meta.valid = True
            meta.architecture = arch
            meta.architecture_supported = arch in SUPPORTED_ARCHITECTURES
            meta.general_type = "mmproj" if is_proj else gtype
            meta.is_projector = is_proj
            meta.name = str(kv.get("general.name") or path.stem)
            meta.size_label = str(kv.get("general.size_label") or "")
            meta.file_type = ftype_int
            meta.quantization = quant
            meta.context_length = kv.get(f"{arch}.context_length")
            meta.embedding_length = kv.get(f"{arch}.embedding_length")
            meta.block_count = kv.get(f"{arch}.block_count")
            meta.head_count_kv = kv.get(f"{arch}.attention.head_count_kv") or kv.get(
                f"{arch}.attention.head_count"
            )
            meta.key_length = kv.get(f"{arch}.attention.key_length")
            meta.value_length = kv.get(f"{arch}.attention.value_length")
            meta.expert_count = kv.get(f"{arch}.expert_count")
            meta.expert_used_count = kv.get(f"{arch}.expert_used_count")
            meta.nextn_predict_layers = int(kv.get(f"{arch}.nextn_predict_layers") or 0)
            if 0 < meta.nextn_predict_layers <= int(meta.block_count or 0) and tensor_count <= 1_000_000:
                # Read only tensor descriptors, never weight payloads. Unknown types fail MTP admission.
                sizes = {0: (1, 4), 1: (1, 2), 8: (32, 34), 12: (256, 144), 13: (256, 176), 14: (256, 210), 15: (256, 292), 30: (1, 2)}
                first = int(meta.block_count) - meta.nextn_predict_layers
                complete = True
                for _ in range(tensor_count):
                    name = _read_str(f, endian)
                    nd = struct.unpack(endian + "I", _read_exact(f, 4))[0]
                    if nd < 1 or nd > 4:
                        complete = False
                        break
                    dims = struct.unpack(endian + "Q" * nd, _read_exact(f, 8 * nd))
                    typ, _offset = struct.unpack(endian + "IQ", _read_exact(f, 12))
                    layer = re.match(r"blk\.(\d+)\.", name)
                    if not layer or not first <= int(layer[1]) < int(meta.block_count):
                        continue
                    meta.nextn_tensor_count += 1
                    if typ not in sizes or any(d <= 0 or d > 2**40 for d in dims):
                        complete = False
                        continue
                    block, packed = sizes[typ]
                    if dims[0] % block:
                        complete = False
                        continue
                    count = 1
                    for dim in dims:
                        count *= dim
                    nbytes = count // block * packed
                    if "_exps." in name:
                        meta.nextn_routed_bytes += nbytes
                    else:
                        meta.nextn_other_bytes += nbytes
                meta.nextn_inventory_complete = complete and meta.nextn_tensor_count > 0 and int(kv.get("split.count") or 1) == 1
            meta.split_no = int(kv.get("split.no") or 0)
            meta.split_count = int(kv.get("split.count") or 1)
            tmpl_val = kv.get("tokenizer.chat_template")
            meta.has_chat_template = bool(tmpl_val)
            meta.chat_template = (
                tmpl_val if isinstance(tmpl_val, str) and not tmpl_val.startswith("<string:") else ""
            )
            meta.bos_token_id = kv.get("tokenizer.ggml.bos_token_id")
            meta.eos_token_id = kv.get("tokenizer.ggml.eos_token_id")
            meta.eot_token_id = kv.get("tokenizer.ggml.eot_token_id")
            meta.general_basename = str(kv.get("general.basename") or "")
            meta.general_finetune = str(kv.get("general.finetune") or "")
            meta.clip_projector_type = str(
                kv.get("clip.vision.projector_type")
                or kv.get("clip.projector_type")
                or ""
            )
            meta.has_vision_encoder = bool(kv.get("clip.has_vision_encoder")) or (
                is_proj and not bool(kv.get("clip.has_audio_encoder"))
            )
            meta.has_audio_encoder = bool(kv.get("clip.has_audio_encoder"))
            meta.audio_projector_type = str(kv.get("clip.audio.projector_type") or "")
            return meta
    except Exception as exc:
        meta.error = str(exc)
        return meta

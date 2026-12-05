"""Pydantic configuration models for Rigel AI Hub."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class LibraryConfig(BaseModel):
    max_batch_bytes: int = Field(default=1024**3, ge=65536)
    max_file_bytes: int = Field(default=100*1024**2, ge=65536, le=10*1024**3)
    max_total_bytes: int = Field(default=10*1024**3, ge=65536)


class ServerConfig(BaseModel):
    """Web server and transport configuration."""

    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    private_lan_host: str = "10.77.0.1"
    cors_origins: list[str] = Field(default_factory=list)
    https_cert: str = ""
    https_key: str = ""
    trust_proxy_headers: bool = False
    request_rate_limit_rpm: int = Field(default=180, ge=10, le=10000)
    max_upload_bytes: int = Field(default=12_000_000, ge=65536, le=100_000_000)


class InferenceConfig(BaseModel):
    """Inference subprocess and hardware budget defaults."""

    binary_path: str = ""
    source_dir: str = ""
    inspect_binary_path: str = ""
    host: str = "127.0.0.1"
    port: int = Field(default=18081, ge=1, le=65535)
    startup_timeout_s: int = Field(default=180, ge=5, le=1200)
    request_timeout_s: int = Field(default=600, ge=10, le=3600)
    idle_unload_s: int = Field(default=0, ge=0, le=86400)
    default_context: int = Field(default=4096, ge=256, le=262144)
    default_max_tokens: int = Field(default=2048, ge=16, le=65536)
    default_gpu_layers: int = Field(default=99, ge=0, le=999)
    default_threads: int = Field(default=6, ge=1, le=256)
    default_batch_size: int = Field(default=512, ge=32, le=8192)
    default_ubatch_size: int = Field(default=256, ge=32, le=4096)
    default_flash_attn: Literal["on", "off", "auto"] = "on"
    default_cache_type_k: str = "q8_0"
    default_cache_type_v: str = "q8_0"
    vram_budget_mib: int = Field(default=3840, ge=0, le=524288)
    ram_budget_mib: int = Field(default=12288, ge=512, le=2097152)
    safety_margin_mib: int = Field(default=512, ge=64, le=16384)


class SpeculationConfig(BaseModel):
    """Startup-only native same-model MTP controls; no arbitrary flags or environment."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["off", "fixed", "adaptive"] = "off"
    max_draft_length: int = Field(default=2, ge=1, le=2)
    min_draft_length: int = Field(default=0, ge=0, le=2)
    confidence_threshold: float = Field(default=0.0, ge=0.0, le=1.0)
    draft_sampling: Literal["greedy", "probabilistic"] = "greedy"
    mtp_cache_mib: int = Field(default=0, ge=0, le=65536)

    @model_validator(mode="after")
    def check_lengths(self):
        if self.min_draft_length > self.max_draft_length:
            raise ValueError("Minimum draft length exceeds maximum draft length")
        if self.mode == "adaptive" and (
            self.min_draft_length != 0 or self.confidence_threshold != 0 or self.draft_sampling != "greedy"
        ):
            raise ValueError("Experimental adaptive MTP requires greedy drafts, minimum length 0 and confidence threshold 0")
        return self


class ModelProfileConfig(BaseModel):
    """Configurable per-model inference parameters."""

    label: str | None = None
    speculation: SpeculationConfig | None = None
    purpose: str | None = None
    context: int | None = Field(default=None, ge=256, le=262144)
    max_tokens: int | None = Field(default=None, ge=16, le=65536)
    temperature: float | None = Field(default=None, ge=0.0, le=5.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=0, le=1000)
    min_p: float | None = Field(default=None, ge=0.0, le=1.0)
    repetition_penalty: float | None = Field(default=None, ge=0.5, le=3.0)
    threads: int | None = Field(default=None, ge=1, le=256)
    gpu_layers: int | None = Field(default=None, ge=0, le=999)
    batch_size: int | None = Field(default=None, ge=32, le=8192)
    ubatch_size: int | None = Field(default=None, ge=32, le=4096)
    kv_cache_type_k: str | None = None
    kv_cache_type_v: str | None = None
    flash_attention: Literal["on", "off", "auto"] | None = None
    projector: str | None = None
    chat_template: str | None = None
    reasoning: Literal["on", "off", "auto"] | None = None
    reasoning_format: str | None = None
    reasoning_budget: int | None = None
    cpu_moe: bool = False
    n_cpu_moe: int | None = Field(default=None, ge=0, le=512)
    moe_cache_mib: int | None = Field(default=None, ge=0, le=262144)
    moe_cache_cpu_share: float | None = Field(default=None, ge=0.0, le=1.0)
    device: str | None = None
    split_mode: Literal["none", "layer", "row", "tensor"] | None = None
    fit: Literal["on", "off"] | None = None
    no_repack: bool = False
    load_mode: str | None = None
    no_warmup: bool = False
    parallel: int | None = Field(default=None, ge=-1, le=64)
    expert_source: Literal["off", "read"] | None = None
    expert_cache_mib: int | None = Field(default=None, ge=0, le=65536)
    expert_workers: int | None = Field(default=None, ge=1, le=32)
    expert_queue: int | None = Field(default=None, ge=1, le=128)
    expert_inflight_mib: int | None = Field(default=None, ge=16, le=4096)
    expert_streaming: bool | None = None
    expert_direct: bool | None = None
    expert_cache_reuse: bool | None = None
    expert_cache_index: bool | None = None
    expert_hybrid: bool | None = None
    mmap_prefetch: bool | None = None
    rigel_memory_mode: Literal["off", "advisory", "enforced"] | None = None
    rigel_host_mib: int | None = Field(default=None, ge=512, le=2097152)
    rigel_vram_mib: int | None = Field(default=None, ge=256, le=524288)
    stop_sequences: list[str] = Field(default_factory=list)
    allow_over_budget: bool = False
    native_tool_reliability: Literal["high", "medium", "low", "none"] | None = None
    fallback_tool_reliability: Literal["high", "medium", "low", "none"] | None = None
    max_tool_schema_tokens: int | None = Field(default=None, ge=0, le=8192)
    preferred_verification: Literal["hybrid_native", "sandbox_self_check", "deterministic_precall"] | None = None
    max_tool_iterations: int | None = Field(default=None, ge=1, le=20)
    max_research_budget: int | None = Field(default=None, ge=0, le=20)
    enable_adaptive_reasoning: bool = True
    extra_args: list[str] = Field(default_factory=list)


class ModelsConfig(BaseModel):
    """Model discovery and routing configuration."""

    directories: list[str] = Field(
        default_factory=lambda: ["~/models", "~/Desktop/New Folder", "~/Downloads"]
    )
    auto_routing: bool = False
    profiles: dict[str, ModelProfileConfig] = Field(default_factory=dict)


class SearchConfig(BaseModel):
    """Dual SearXNG and bounded research configuration."""

    personal_url: str = "http://10.77.0.1:8081"
    agent_url: str = "http://127.0.0.1:8082"
    enabled: bool = True
    request_timeout_s: float = Field(default=12.0, ge=1.0, le=120.0)
    max_results: int = Field(default=6, ge=1, le=20)
    cache_ttl_s: int = Field(default=900, ge=0, le=86400)
    rate_limit_rpm: int = Field(default=30, ge=1, le=600)
    default_language: str = "all"
    max_page_bytes: int = Field(default=1_500_000, ge=10_000, le=20_000_000)
    max_pdf_bytes: int = Field(default=4_000_000, ge=50_000, le=50_000_000)
    max_pdf_pages: int = Field(default=20, ge=1, le=200)
    max_extracted_chars: int = Field(default=16_000, ge=500, le=100_000)
    max_search_calls: int = Field(default=4, ge=1, le=20)
    max_tool_iterations: int = Field(default=6, ge=1, le=20)
    default_research_depth: Literal["auto", "quick", "standard", "deep"] = "auto"
    allow_browser_fallback: bool = False


class ToolsConfig(BaseModel):
    """Tool execution permissions and sandbox limits."""

    mode: Literal["disabled", "manual", "auto"] = "auto"
    max_iterations: int = Field(default=6, ge=1, le=20)
    self_correction_retries: int = Field(default=2, ge=0, le=5)
    max_output_chars: int = Field(default=12_000, ge=500, le=100_000)
    sandbox_backend: Literal["auto", "docker", "bwrap"] = "auto"
    docker_image: str = "rigel-math"
    sandbox_timeout_s: int = Field(default=20, ge=1, le=120)
    sandbox_memory_mb: int = Field(default=384, ge=64, le=4096)
    sandbox_cpus: int = Field(default=1, ge=1, le=16)
    sandbox_pids_limit: int = Field(default=32, ge=8, le=256)
    session_ttl_s: int = Field(default=3600, ge=60, le=86400)


class ContextConfig(BaseModel):
    """Token-aware conversation memory configuration."""

    reserve_output_tokens: int = Field(default=1024, ge=128, le=32768)
    recent_messages_keep: int = Field(default=6, ge=2, le=100)
    enable_auto_summary: bool = True
    persistent_memory_enabled: bool = True
    summary_trigger_ratio: float = Field(default=0.78, ge=0.3, le=0.95)
    fts_retrieval_limit: int = Field(default=4, ge=0, le=20)


class AuthConfig(BaseModel):
    """Session-based authentication configuration."""

    enabled: bool = True
    username: str = "rigel"
    session_ttl_hours: int = Field(default=72, ge=1, le=720)
    login_max_attempts: int = Field(default=8, ge=1, le=100)
    login_window_s: int = Field(default=300, ge=10, le=3600)
    cookie_secure: Literal["auto", "true", "false"] = "auto"
    secrets_file: str = "data/auth.json"


class NetworkingConfig(BaseModel):
    """Optional private AP, Gateway LAN, and AdGuard Home DNS settings."""

    ap_ssid: str = "Rigel-Local"
    ap_subnet: str = "10.77.0.0/24"
    ap_gateway: str = "10.77.0.1"
    ap_interface: str = "uap0"
    ap_channel: int = Field(default=0, ge=0, le=196)
    ap_passphrase_env: str = "RIGEL_AP_PSK"
    tun_interface: str = "happ-xray"
    gateway_kill_switch: bool = False
    adguard_enabled: bool = True
    adguard_bind_host: str = "127.0.0.1"
    adguard_dns_port: int = Field(default=5354, ge=1024, le=65535)
    adguard_web_port: int = Field(default=3000, ge=1024, le=65535)
    adguard_upstreams: list[str] = Field(
        default_factory=lambda: [
            "https://dns.quad9.net/dns-query",
            "https://dns.adguard-dns.com/dns-query",
        ]
    )
    adguard_bootstrap_dns: list[str] = Field(
        default_factory=lambda: ["9.9.9.9", "149.112.112.112"]
    )


class StorageConfig(BaseModel):
    """Persistent storage directories."""

    data_dir: str = "data"
    db_path: str = "data/rigel_hub.sqlite3"
    artifacts_dir: str = "data/artifacts"
    uploads_dir: str = "data/uploads"
    sessions_dir: str = "data/python_sessions"
    logs_dir: str = "data/logs"


class ResourcesConfig(BaseModel):
    """Global resource manager and Work<->Chat scheduling configuration."""

    grace_period_s: float = Field(default=12.0, ge=0.0, le=300.0)
    work_yield_timeout_s: float = Field(default=15.0, ge=1.0, le=120.0)
    prefer_instant_for_chat_during_work: bool = True
    external_openai_backends: list[dict[str, Any]] = Field(default_factory=list)


class WorkConfig(BaseModel):
    """Isolated Podman Work computer, limits, and autonomous loop defaults."""

    container_image: str = "rigel-work-ubuntu:24.04"
    network_mode: Literal["none", "vpn_egress"] = "none"
    cpus: float = Field(default=2.0, ge=0.5, le=8.0)
    memory_mb: int = Field(default=2048, ge=256, le=8192)
    pids_limit: int = Field(default=256, ge=32, le=1024)
    command_timeout_s: float = Field(default=60.0, ge=2.0, le=600.0)
    max_project_mb: int = Field(default=2048, ge=16, le=16384)
    max_files: int = Field(default=20000, ge=100, le=100000)
    max_file_mb: int = Field(default=128, ge=1, le=1024)
    max_output_bytes: int = Field(default=120_000, ge=4096, le=2_000_000)


class AppConfig(BaseModel):
    library: LibraryConfig = Field(default_factory=LibraryConfig)
    """Root Rigel AI Hub configuration."""

    server: ServerConfig = Field(default_factory=ServerConfig)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    networking: NetworkingConfig = Field(default_factory=NetworkingConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    resources: ResourcesConfig = Field(default_factory=ResourcesConfig)
    work: WorkConfig = Field(default_factory=WorkConfig)

    @field_validator("models", mode="before")
    @classmethod
    def _coerce_models(cls, value):
        return value or {}

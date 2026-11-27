from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def enforce_loopback_host(host: str | None) -> str:
    """Force PaperFlow backend to bind strictly on local loopback (no LAN/intranet exposure)."""
    cleaned = (host or "").strip().lower()
    if not cleaned:
        return "127.0.0.1"
    if cleaned in LOOPBACK_HOSTS:
        return cleaned
    logger.warning(
        "Non-loopback PAPERFLOW_HOST=%r is disabled in local-only mode; binding strictly to 127.0.0.1.",
        host,
    )
    return "127.0.0.1"


class StorageConfig(BaseModel):
    data_dir: str = "./data"
    sqlite_path: str = "./data/paperflow.db"
    lancedb_dir: str = "./data/lancedb"
    archive_dir: str = "./data/archive"


class LLMConfig(BaseModel):
    tier1_model: str = "gemini-4-hydrogen"
    tier2_model: str = "gemini-4-neon"
    deep_reasoning_model: str = "gemini-4-carbon"
    agy_tier1_model: str = "gemini-4-hydrogen"
    agy_tier2_model: str = "gemini-4-neon"
    openai_tier1_model: str = "gpt-4.1-mini"
    openai_tier2_model: str = "gpt-4.1"
    openai_deep_model: str = "o4-mini"
    anthropic_tier1_model: str = "claude-haiku-4-5-20251001"
    anthropic_tier2_model: str = "claude-sonnet-4-5-20250929"
    anthropic_deep_model: str = "claude-opus-4-1-20250805"
    gemini_api_tier1_model: str = "gemini-2.5-flash"
    gemini_api_tier2_model: str = "gemini-2.5-pro"
    gemini_api_deep_model: str = "gemini-2.5-pro"
    codex_model: str = ""  # Empty = use Codex CLI's logged-in default model
    claude_code_model: str = ""  # Empty = use Claude Code's logged-in default model
    claude_code_deep_model: str = "opus"
    gemini_cli_model: str = ""  # Empty = use Gemini CLI's logged-in default model
    compatible_model: str = ""  # User-specified model for Ollama/vLLM/OpenRouter/DeepSeek
    embedding_model: str = "gemini-embedding-001"
    local_embedding_model: str = "BAAI/bge-small-en-v1.5"
    auto_deep_read_score: float = 8.5
    max_auto_deep_reads_per_run: int = 3


class DiagramConfig(BaseModel):
    enabled: bool = True
    default_style: str = "paper-figure"  # paper-figure | sketchnote
    auto_generate_on_ingest: bool = False  # Handled asynchronously by DeepReadWorker Stage 2
    auto_generate_on_deep_read: bool = False  # Handled by DeepReadWorker Stage 2 to avoid duplicates
    skills_dir: str = "./skills/external/paper-craft-skills"


class DeepReadQueueConfigModel(BaseModel):
    enabled: bool = True
    concurrency: int = 1
    auto_enqueue_new: bool = False
    min_score: float = 0.0
    catch_up_on_start: bool = False
    catch_up_include_failed: bool = False
    catch_up_include_missing_diagrams: bool = True
    startup_delay_sec: float = 8.0
    pacing_delay_sec: float = 12.0
    max_per_hour: int = 36
    max_retries: int = 3
    retry_base_delay_sec: float = 60.0
    retry_max_delay_sec: float = 1800.0
    rate_limit_backoff_sec: float = 180.0
    idle_poll_sec: float = 5.0
    auto_diagram: bool = True
    persist_pause_state: bool = True
    skip_pacing_for_manual: bool = True


class WatchlistConfig(BaseModel):
    enabled: bool = True
    seed_path: str = "./WATCHLIST_SEED.yaml"
    evolve_cron: str = "0 9 * * 0"  # Weekly Sunday 09:00 Asia/Shanghai
    social_enabled: bool = True
    max_blog_sources_per_run: int = 35


class TopicDiscoveryConfig(BaseModel):
    enabled: bool = True
    cron: str = "30 9 * * 1"  # Weekly Monday 09:30 Asia/Shanghai
    max_proposals_per_run: int = 5
    lookback_days: int = 14
    min_hours_between_runs: int = 24
    scan_live_arxiv: bool = True
    scan_live_hf: bool = True


class SemanticFilterConfig(BaseModel):
    enabled: bool = True
    filter_social: bool = True
    filter_blogs: bool = True
    filter_off_domain_papers: bool = True  # Screens non-cs.RO arXiv/HF papers while keeping cs.RO high recall
    batch_size: int = 10
    min_confidence_to_reject: float = 0.65


class ScheduleConfig(BaseModel):
    enabled: bool = True
    daily_cron: str = "0 8 * * *"
    timezone: str = "Asia/Shanghai"
    catch_up_on_start: bool = True


class ProfileConfig(BaseModel):
    research_interests: str = ""
    anti_interests: str = ""


class ArxivSourceConfig(BaseModel):
    enabled: bool = True
    categories: list[str] = Field(default_factory=lambda: ["cs.RO", "cs.AI", "cs.CV", "cs.LG"])
    max_results_per_category: int = 25
    lookback_days: int = 3


class HuggingFaceSourceConfig(BaseModel):
    enabled: bool = True
    daily_papers_url: str = "https://huggingface.co/api/daily_papers"
    max_items: int = 40


class BlogFeedConfig(BaseModel):
    id: str
    name: str
    kind: str = "rss"  # rss | web_index
    url: str
    fallback_urls: list[str] = Field(default_factory=list)
    link_pattern: str | None = None
    max_items: int = 10


class BlogsSourceConfig(BaseModel):
    enabled: bool = True
    feeds: list[BlogFeedConfig] = Field(default_factory=list)


class SourcesConfig(BaseModel):
    arxiv: ArxivSourceConfig = Field(default_factory=ArxivSourceConfig)
    huggingface: HuggingFaceSourceConfig = Field(default_factory=HuggingFaceSourceConfig)
    blogs: BlogsSourceConfig = Field(default_factory=BlogsSourceConfig)


class AppConfig(BaseModel):
    storage: StorageConfig = Field(default_factory=StorageConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    diagram: DiagramConfig = Field(default_factory=DiagramConfig)
    deep_read_queue: DeepReadQueueConfigModel = Field(default_factory=DeepReadQueueConfigModel)
    watchlist: WatchlistConfig = Field(default_factory=WatchlistConfig)
    topic_discovery: TopicDiscoveryConfig = Field(default_factory=TopicDiscoveryConfig)
    semantic_filter: SemanticFilterConfig = Field(default_factory=SemanticFilterConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    profile: ProfileConfig = Field(default_factory=ProfileConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)


class EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Multi-provider LLM configuration:
    # auto | codex_cli | claude_code | gemini_cli | agy_cli |
    # openai_api | anthropic_api | gemini_api | openai_compatible | heuristic
    paperflow_llm_provider: str = "auto"
    openai_api_key: str = ""
    openai_base_url: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    codex_bin: str = ""
    claude_bin: str = ""
    gemini_cli_bin: str = ""
    agy_bin: str = ""
    paperflow_tier1_model: str = ""
    paperflow_tier2_model: str = ""
    paperflow_deep_model: str = ""

    paperflow_embedding_provider: str = "local"  # local | gemini_api

    # Optional sanctioned X / RSSHub social backends
    x_bearer_token: str = ""
    rsshub_base_url: str = ""

    notion_api_key: str = ""
    notion_database_id: str = ""

    obsidian_vault_path: str = "~/Obsidian Vault"
    obsidian_subfolder: str = "PaperFlow"
    obsidian_rest_api_url: str = ""
    obsidian_rest_api_key: str = ""

    # Optional Google Drive backup via rclone (empty = local-only storage)
    gdrive_rclone_remote: str = ""

    # Strictly local loopback host (multi-device / LAN port hosting is disabled)
    paperflow_host: str = "127.0.0.1"
    paperflow_port: int = 8765
    paperflow_root: str = ""


class Settings:
    """Combined project paths, YAML config, and environment secrets."""

    def __init__(self, root_dir: Path | None = None) -> None:
        if root_dir is not None:
            self.root_dir = root_dir.resolve()
            env_file = self.root_dir / ".env"
            self.env = EnvSettings(_env_file=env_file if env_file.is_file() else None)
        else:
            default_root = Path(__file__).resolve().parent.parent
            probe_env = default_root / ".env"
            self.env = EnvSettings(_env_file=probe_env if probe_env.is_file() else ".env")
            if self.env.paperflow_root:
                self.root_dir = Path(self.env.paperflow_root).resolve()
                alt_env = self.root_dir / ".env"
                if alt_env.is_file() and alt_env.resolve() != probe_env.resolve():
                    self.env = EnvSettings(_env_file=alt_env)
            else:
                self.root_dir = default_root

        self.config_path = self.root_dir / "config.yaml"
        self.skill_path = self.root_dir / "skills" / "paper-summarizer" / "SKILL.md"
        self.scoring_skill_path = self.root_dir / "skills" / "paper-scoring" / "SKILL.md"
        self.radar_skill_path = self.root_dir / "skills" / "research-radar" / "SKILL.md"
        self.topic_radar_skill_path = self.root_dir / "skills" / "topic-radar" / "SKILL.md"
        self.config = self._load_yaml(self.config_path)
        self._ensure_dirs()

    @property
    def paper_craft_dir(self) -> Path:
        return self.resolve_path(self.config.diagram.skills_dir)

    @property
    def watchlist_seed_path(self) -> Path:
        return self.resolve_path(self.config.watchlist.seed_path)

    @staticmethod
    def _load_yaml(path: Path) -> AppConfig:
        if not path.exists():
            return AppConfig()
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return AppConfig.model_validate(raw)

    def resolve_path(self, rel_or_abs: str) -> Path:
        p = Path(rel_or_abs).expanduser()
        return p if p.is_absolute() else (self.root_dir / p).resolve()

    @property
    def data_dir(self) -> Path:
        return self.resolve_path(self.config.storage.data_dir)

    @property
    def sqlite_path(self) -> Path:
        return self.resolve_path(self.config.storage.sqlite_path)

    @property
    def lancedb_dir(self) -> Path:
        return self.resolve_path(self.config.storage.lancedb_dir)

    @property
    def archive_dir(self) -> Path:
        return self.resolve_path(self.config.storage.archive_dir)

    def _ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lancedb_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)


def load_settings(root_dir: Path | None = None) -> Settings:
    return Settings(root_dir=root_dir)

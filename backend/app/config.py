"""Application configuration loaded strictly from environment variables."""

from functools import lru_cache
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized settings for the PS21 backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "PS21 Smart Exam Paper Generation & Difficulty Analysis API"
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    # Supabase PostgreSQL pooler connection string
    database_url: str = Field(..., alias="DATABASE_URL")

    # CORS: single allowed frontend origin (empty means no cross-origin access allowed)
    frontend_origin: str = Field(default="", alias="FRONTEND_ORIGIN")

    # Authentication & Security (Phase 2)
    jwt_secret: str = Field(default="", alias="JWT_SECRET")
    admin_registration_code: str = Field(default="", alias="ADMIN_REGISTRATION_CODE")
    super_admin_registration_code: str = Field(default="", alias="SUPER_ADMIN_REGISTRATION_CODE")

    # Security alert SMTP delivery (Phase 2, optional)
    smtp_host: str = Field(default="", alias="SMTP_HOST")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    smtp_user: str = Field(default="", alias="SMTP_USER")
    smtp_password: str = Field(default="", alias="SMTP_PASSWORD")
    alert_email_to: str = Field(default="", alias="ALERT_EMAIL_TO")

    # Ingestion, Multilingual NLP, PDR, and RAG (Phase 3)
    upload_max_mb: int = Field(default=10, alias="UPLOAD_MAX_MB")
    llm_provider: str = Field(default="groq", alias="LLM_PROVIDER")
    llm_api_key_primary: str = Field(default="", alias="LLM_API_KEY_PRIMARY")
    llm_api_key_secondary: str = Field(default="", alias="LLM_API_KEY_SECONDARY")
    # Backward-compatible aliases for PRIMARY/SECONDARY keys
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    groq_api_key_backup: str = Field(default="", alias="GROQ_API_KEY_BACKUP")
    llm_model: str = Field(default="", alias="LLM_MODEL")
    chunking_mode: str = Field(default="structure", alias="CHUNKING_MODE")
    top_n_chunks: int = Field(default=20, alias="TOP_N_CHUNKS")
    context_budget_ratio: float = Field(default=0.6, alias="CONTEXT_BUDGET_RATIO")
    max_context_tokens: int = Field(default=8000, alias="MAX_CONTEXT_TOKENS")
    map_reduce_enabled: bool = Field(default=True, alias="MAP_REDUCE_ENABLED")

    # Paper Generation, HMAC Integrity & Solver (Phase 4)
    paper_hmac_key: str = Field(default="", alias="PAPER_HMAC_KEY")
    solver_timeout_seconds: int = Field(default=10, alias="SOLVER_TIMEOUT_SECONDS")

    @property
    def primary_llm_api_key(self) -> str:
        """Return the primary LLM API key (with LLM_API_KEY / GROQ_API_KEY alias fallback)."""
        return (
            self.llm_api_key_primary.strip()
            or self.llm_api_key.strip()
            or self.groq_api_key.strip()
        )

    @property
    def secondary_llm_api_key(self) -> str:
        """Return the secondary LLM API key (with GROQ_API_KEY_BACKUP alias fallback)."""
        return self.llm_api_key_secondary.strip() or self.groq_api_key_backup.strip()

    # Server-only Supabase credentials (never exposed to clients)
    supabase_url: str = Field(default="", alias="SUPABASE_URL")
    supabase_service_role_key: str = Field(default="", alias="SUPABASE_SERVICE_ROLE_KEY")

    # Small SQLAlchemy pool suitable for external connection poolers (PgBouncer / Supavisor)
    db_pool_size: int = Field(default=5, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=5, alias="DB_MAX_OVERFLOW")
    db_pool_timeout: int = Field(default=30, alias="DB_POOL_TIMEOUT")

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        """Fail fast if DATABASE_URL is empty or whitespace."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("DATABASE_URL environment variable is required and must not be empty.")
        return cleaned


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings loaded from environment variables."""
    return Settings()

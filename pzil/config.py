"""Typed runtime settings loaded from environment / .env."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Database ---
    postgres_host: str = Field(default="127.0.0.1", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5433, alias="POSTGRES_PORT")
    postgres_db: str = Field(default="pzil", alias="POSTGRES_DB")
    postgres_user: str = Field(default="pzil_admin", alias="POSTGRES_USER")
    postgres_password: str = Field(default="", alias="POSTGRES_PASSWORD")
    app_db_user: str = Field(default="pzil_app", alias="PZIL_APP_DB_USER")
    app_db_password: str = Field(default="", alias="PZIL_APP_DB_PASSWORD")
    etl_db_user: str = Field(default="pzil_etl", alias="PZIL_ETL_DB_USER")
    etl_db_password: str = Field(default="", alias="PZIL_ETL_DB_PASSWORD")

    # --- Local NVMe Storage & DuckDB Caps ---
    data_dir: Path = Field(default=Path("/data"), alias="PZIL_DATA_DIR")
    tiles_dir: Path = Field(default=Path("/tiles"), alias="PZIL_TILES_DIR")
    duckdb_memory_limit: str = Field(default="14GB", alias="DUCKDB_MEMORY_LIMIT")
    duckdb_threads: int = Field(default=6, alias="DUCKDB_THREADS")

    # --- Active States (default NC=37; optional SC=45, TN=47, VA=51) ---
    active_states_raw: str = Field(default="37", alias="PZIL_ACTIVE_STATES")

    # --- Polite Government-Access Policy ---
    user_agent: str = Field(
        default="propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
        alias="PZIL_USER_AGENT",
    )
    contact_email: str = Field(default="user@example.com", alias="PZIL_CONTACT_EMAIL")

    # --- Web & Optional OAuth Auth ---
    public_domain: str = Field(default="localhost", alias="PZIL_PUBLIC_DOMAIN")
    public_base_url: str = Field(default="http://localhost:8090", alias="PZIL_PUBLIC_BASE_URL")
    google_client_id: str = Field(default="", alias="GOOGLE_CLIENT_ID")
    google_client_secret: str = Field(default="", alias="GOOGLE_CLIENT_SECRET")
    session_secret: str = Field(default="", alias="PZIL_SESSION_SECRET")
    allowed_emails_raw: str = Field(default="", alias="PZIL_ALLOWED_EMAILS")
    web_token: str = Field(default="", alias="PZIL_WEB_TOKEN")
    dev_no_auth: bool = Field(default=False, alias="PZIL_DEV_NO_AUTH")
    public_showcase: bool = Field(default=False, alias="PZIL_PUBLIC_SHOWCASE")
    github_repo_url: str = Field(default="https://github.com/jdw2111/propzilla", alias="PZIL_GITHUB_REPO_URL")

    # --- Optional API Keys ---
    census_api_key: str = Field(default="", alias="CENSUS_API_KEY")
    socrata_app_token: str = Field(default="", alias="SOCRATA_APP_TOKEN")
    rentcast_api_key: str = Field(default="", alias="RENTCAST_API_KEY")
    apify_api_token: str = Field(default="", alias="APIFY_API_TOKEN")
    reso_api_url: str = Field(default="", alias="RESO_API_URL")
    reso_api_token: str = Field(default="", alias="RESO_API_TOKEN")

    # --- Autonomous Dual-Graph AI (Tri-Lab LLM Routing & Telegram Alerts) ---
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openrouter_fast_model: str = Field(default="openai/gpt-4o-mini", alias="PZIL_OPENROUTER_FAST_MODEL")
    openrouter_reasoning_model: str = Field(default="anthropic/claude-sonnet-5.5", alias="PZIL_OPENROUTER_REASONING_MODEL")
    anthropic_reasoning_model: str = Field(default="claude-sonnet-4-20250514", alias="PZIL_ANTHROPIC_MODEL")
    gemini_fast_model: str = Field(default="gemini-2.5-flash", alias="PZIL_GEMINI_MODEL")
    openai_fallback_model: str = Field(default="gpt-4o-mini", alias="PZIL_OPENAI_MODEL")
    ai_daily_exploration_cap: int = Field(default=12, alias="PZIL_AI_DAILY_CAP")
    telegram_bot_token: str = Field(default="", alias="PZIL_TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = Field(default="", alias="PZIL_TELEGRAM_CHAT_ID")

    @property
    def active_states(self) -> list[str]:
        return [s.strip().zfill(2) for s in self.active_states_raw.split(",") if s.strip()]

    @property
    def allowed_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.allowed_emails_raw.split(",") if e.strip()}

    def _dsn(self, user: str, password: str) -> str:
        return f"postgresql://{user}:{password}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def admin_dsn(self) -> str:
        return self._dsn(self.postgres_user, self.postgres_password)

    @property
    def app_dsn(self) -> str:
        user = self.app_db_user or self.postgres_user
        pwd = self.app_db_password or self.postgres_password
        return self._dsn(user, pwd)

    @property
    def etl_dsn(self) -> str:
        user = self.etl_db_user or self.postgres_user
        pwd = self.etl_db_password or self.postgres_password
        return self._dsn(user, pwd)


def load_settings() -> Settings:
    return Settings()

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram userbot (Telethon — strictly read-only)
    tg_api_id: int | None = None
    tg_api_hash: str = ""
    tg_session_name: str = "tg_userbot"
    tg_folder_name: str = "jobs 21"

    # Telegram notifier bot (aiogram 3)
    bot_token: str = ""
    my_chat_id: int | None = None

    # hh.uz / api.hh.ru
    hh_user_agent: str = "JobRadar/1.0 (personal-job-assistant; contact@example.com)"
    hh_poll_interval_minutes: int = Field(default=15, ge=1)
    hh_area_id: int = 2759  # Tashkent
    hh_state_path: str = "hh_state.json"
    hh_resume_title: str = ""
    hh_playwright_headless: bool = True

    # LLM settings
    llm_provider: Literal["gemini", "openai", "none"] = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    # Paths & logging
    db_path: str = "job_radar.db"
    profile_path: str = "profile.md"
    filters_path: str = "filters.yaml"
    log_level: str = "INFO"

    @field_validator("tg_api_id", "my_chat_id", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if not normalized:
                return "none"
            return normalized
        return value

    def _resolve_path(self, raw_path: str) -> Path:
        path = Path(raw_path).expanduser()
        if path.is_absolute():
            return path
        return PROJECT_ROOT / path

    @property
    def resolved_db_path(self) -> Path:
        return self._resolve_path(self.db_path)

    @property
    def resolved_profile_path(self) -> Path:
        return self._resolve_path(self.profile_path)

    @property
    def resolved_filters_path(self) -> Path:
        return self._resolve_path(self.filters_path)

    @property
    def resolved_tg_session_path(self) -> Path:
        return self._resolve_path(self.tg_session_name)

    @property
    def tg_enabled(self) -> bool:
        return bool(self.tg_api_id and self.tg_api_hash.strip())

    @property
    def resolved_hh_state_path(self) -> Path:
        return self._resolve_path(self.hh_state_path)

    @property
    def hh_state_exists(self) -> bool:
        return self.resolved_hh_state_path.is_file()


def load_settings() -> Settings:
    return Settings()

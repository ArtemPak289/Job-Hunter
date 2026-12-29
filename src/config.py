from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_mode: Literal["discover", "assist", "approved_apply", "auto_apply"] = "assist"
    dry_run: bool = True
    auto_apply_enabled: bool = False
    auto_apply_min_score: int = Field(90, ge=0, le=100)
    max_applications_per_day: int = Field(5, ge=1)
    vacancy_max_age_hours: int = Field(72, ge=1)
    app_timezone: str = "Asia/Tashkent"
    candidate_countries: list[str] = ["Uzbekistan", "Узбекистан", "Узбекистана"]
    allow_relocation: bool = False
    translate_uz_with_llm: bool = False
    candidate_cities: list[str] = ["Tashkent", "Ташкент"]
    llm_daily_budget_usd: Decimal = Field(
        default=Decimal(0), ge=0, decimal_places=8, max_digits=16
    )
    llm_request_cost_cap_usd: Decimal = Field(
        default=Decimal(0), ge=0, decimal_places=8, max_digits=16
    )
    weights: tuple[int, int, int, int, int] = (35, 25, 20, 10, 10)
    resume_ref: str = ""
    tg_channels: list[int] = []
    tg_backfill: int = Field(20, ge=0, le=200)
    hh_enabled: bool = False
    hh_token: str = Field(default="", repr=False)
    hh_pages: int = Field(2, ge=1, le=20)
    alert_dir: str = ""
    apple_mail_enabled: bool = False
    icloud_enabled: bool = False
    icloud_user: str = Field(default="", repr=False)
    icloud_app_password: str = Field(default="", repr=False)
    llm_daily_requests: int = Field(20, ge=0)
    letter_max_words: int = Field(150, ge=80, le=200)
    request_timeout: int = Field(25, ge=1, le=90)

    @field_validator("gemini_model", "openai_model")
    @classmethod
    def model_name(cls, value: str) -> str:
        import re

        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,150}", value):
            raise ValueError("Invalid model identifier")
        return value

    @property
    def request_limit(self) -> int:
        if not self.llm_request_cost_cap_usd:
            return self.llm_daily_requests
        return min(
            self.llm_daily_requests,
            int(self.llm_daily_budget_usd // self.llm_request_cost_cap_usd),
        )

    @model_validator(mode="after")
    def validate_policy(self):
        try:
            ZoneInfo(self.app_timezone)
        except ZoneInfoNotFoundError as e:
            raise ValueError("Invalid timezone") from e
        if sum(self.weights) != 100 or min(self.weights) < 0:
            raise ValueError("Weights must sum to 100")
        if self.auto_apply_enabled or self.app_mode == "auto_apply":
            raise ValueError("No approved automatic connector")
        if bool(self.bot_token) != bool(self.my_chat_id) or (self.my_chat_id or 1) < 1:
            raise ValueError("Set bot token and private user ID together")
        if bool(self.tg_api_id) != bool(self.tg_api_hash):
            raise ValueError("Incomplete reader credentials")
        if self.icloud_enabled:
            import re

            if self.apple_mail_enabled:
                raise ValueError("Choose either iCloud or Apple Mail")
            if not re.fullmatch(
                r"[A-Za-z0-9._+-]+(?:@[A-Za-z0-9.-]+)?", self.icloud_user
            ) or not re.fullmatch(r"[A-Za-z0-9-]+", self.icloud_app_password):
                raise ValueError(
                    "Set your iCloud IMAP username and app-specific password"
                )
        if self.hh_enabled and not self.hh_user_agent.strip():
            raise ValueError("Set HH_USER_AGENT")
        if bool(self.llm_request_cost_cap_usd) != bool(self.llm_daily_budget_usd):
            raise ValueError("Set both daily budget and per-request ceiling")
        if (
            not self.candidate_countries
            or not self.candidate_cities
            or any(
                not x.strip() for x in self.candidate_countries + self.candidate_cities
            )
        ):
            raise ValueError("Empty geography")
        url = urlsplit(self.openai_base_url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.port == 0
            or any(x.isspace() for x in self.openai_base_url)
        ):
            raise ValueError("HTTPS required")
        if self.my_chat_id is not None and self.my_chat_id <= 0:
            raise ValueError("Invalid owner ID")
        if self.tg_api_id is not None and (
            self.tg_api_id <= 0 or not self.tg_api_hash.strip()
        ):
            raise ValueError("Invalid reader configuration")
        if self.bot_token:
            from aiogram.utils.token import TokenValidationError, validate_token

            try:
                validate_token(self.bot_token)
            except TokenValidationError:
                raise ValueError("Invalid bot token format") from None
        return self

    # Telegram userbot (Telethon — strictly read-only)
    tg_api_id: int | None = None
    tg_api_hash: str = Field(default="", repr=False)
    tg_session_name: str = "tg_userbot"
    tg_folder_name: str = "jobs 21"

    # Telegram notifier bot (aiogram 3)
    bot_token: str = Field(default="", repr=False)
    my_chat_id: int | None = None

    # hh.uz / api.hh.ru
    hh_user_agent: str = ""
    hh_poll_interval_minutes: int = Field(default=15, ge=1)
    hh_area_id: int = 2759  # Tashkent
    hh_state_path: str = "hh_state.json"
    hh_resume_title: str = ""
    hh_playwright_headless: bool = True

    # LLM settings
    llm_provider: Literal["gemini", "openai", "none"] = "none"
    gemini_api_key: str = Field(default="", repr=False)
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: str = Field(default="", repr=False)
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    # Paths & logging
    db_path: str = "job_radar.db"
    profile_path: str = "profile.md"
    filters_path: str = "filters.yaml"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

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

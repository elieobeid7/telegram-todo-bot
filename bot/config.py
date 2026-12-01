"""Settings, read once from environment variables (see .env.example)."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


log = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    pass


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _get(name)
    if not raw:
        return default
    if not raw.isdigit():
        raise ConfigError(f"{name} must be a number, got {raw!r}")
    return int(raw)


def _int_set(raw: str) -> frozenset[int]:
    ids = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if not part.lstrip("-").isdigit():
            raise ConfigError(f"ALLOWED_USER_IDS contains a non-numeric value: {part!r}")
        ids.add(int(part))
    return frozenset(ids)


@dataclass(frozen=True)
class Config:
    telegram_token: str
    allowed_user_ids: frozenset[int]
    access_password: str
    llm_provider: str  # "anthropic" | "openai" | "none"
    anthropic_api_key: str
    anthropic_model: str
    anthropic_effort: str
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    transcribe_api_key: str
    transcribe_base_url: str
    transcribe_model: str
    default_timezone: str
    default_digest_time: str
    default_remind_time: str
    database_path: str
    webhook_url: str
    webhook_secret: str
    webhook_port: int
    history_turns: int = 8

    @property
    def ai_enabled(self) -> bool:
        return self.llm_provider != "none"

    @property
    def voice_enabled(self) -> bool:
        return bool(self.transcribe_api_key)


def load_config() -> Config:
    token = _get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ConfigError("TELEGRAM_BOT_TOKEN is required")

    anthropic_key = _get("ANTHROPIC_API_KEY")
    openai_key = _get("OPENAI_API_KEY")

    # LLM_PROVIDER is optional: pick whichever key is present. With no key at
    # all the bot still runs, using the built-in rule-based parser.
    provider = _get("LLM_PROVIDER", "auto").lower()
    if provider not in ("auto", "anthropic", "openai", "none"):
        raise ConfigError("LLM_PROVIDER must be auto, anthropic, openai or none")
    if provider == "auto":
        provider = "anthropic" if anthropic_key else "openai" if openai_key else "none"
    elif provider == "anthropic" and not anthropic_key:
        log.warning("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is empty: running without AI")
        provider = "none"
    elif provider == "openai" and not openai_key:
        log.warning("LLM_PROVIDER=openai but OPENAI_API_KEY is empty: running without AI")
        provider = "none"

    tz = _get("DEFAULT_TIMEZONE", "UTC")
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("DEFAULT_TIMEZONE %r is not a valid IANA timezone, using UTC", tz)
        tz = "UTC"
    for name in ("DEFAULT_DIGEST_TIME", "DEFAULT_REMIND_TIME"):
        val = _get(name)
        if val and not _HHMM.match(val):
            raise ConfigError(f"{name} must be HH:MM, got {val!r}")

    webhook_url = _get("WEBHOOK_URL").rstrip("/")
    webhook_secret = _get("WEBHOOK_SECRET")
    if webhook_url and not webhook_secret:
        raise ConfigError("WEBHOOK_URL is set, so WEBHOOK_SECRET is required too")

    password = _get("ACCESS_PASSWORD")
    if password and len(password) < 8:
        log.warning("ACCESS_PASSWORD is shorter than 8 characters; use a longer one")

    openai_base = _get("OPENAI_BASE_URL")
    return Config(
        telegram_token=token,
        allowed_user_ids=_int_set(_get("ALLOWED_USER_IDS")),
        access_password=os.environ.get("ACCESS_PASSWORD", "").strip(),
        llm_provider=provider,
        anthropic_api_key=anthropic_key,
        anthropic_model=_get("ANTHROPIC_MODEL", "claude-opus-5-5"),
        anthropic_effort=_get("ANTHROPIC_EFFORT", "low"),
        openai_api_key=openai_key,
        openai_base_url=openai_base,
        openai_model=_get("OPENAI_MODEL", "gpt-5-mini"),
        # Voice falls back to the OpenAI key; set TRANSCRIBE_* to use any
        # OpenAI-compatible speech-to-text service instead (e.g. Groq).
        transcribe_api_key=_get("TRANSCRIBE_API_KEY") or openai_key,
        transcribe_base_url=_get("TRANSCRIBE_BASE_URL") or openai_base,
        transcribe_model=_get("TRANSCRIBE_MODEL", "gpt-4o-transcribe"),
        default_timezone=tz,
        default_digest_time=_get("DEFAULT_DIGEST_TIME", "08:00"),
        default_remind_time=_get("DEFAULT_REMIND_TIME", "09:00"),
        database_path=_get("DATABASE_PATH", "data/todo.db"),
        webhook_url=webhook_url,
        webhook_secret=webhook_secret,
        webhook_port=_int("WEBHOOK_PORT", 8080),
        history_turns=_int("HISTORY_TURNS", 8),
    )

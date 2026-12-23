"""Настройки «Рандомчика»: чтение и проверка переменных окружения."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple

from vision import FALLBACK_MODELS

try:  # python-dotenv ставится вместе с зависимостями
    from dotenv import load_dotenv
except Exception:  # pragma: no cover - на случай отсутствия пакета
    load_dotenv = None  # type: ignore[assignment]

#: токен бота: 123456789:AA...(не меньше 25 символов после двоеточия)
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{25,}$")

TOKEN_HELP = (
    "Токен не найден или выглядит неправильно.\n\n"
    "Что делать:\n"
    "1. Откройте файл .env в папке бота (любым блокнотом).\n"
    "2. Впишите строку: BOT_TOKEN=ваш_токен_от_@BotFather\n"
    "3. Сохраните файл и запустите бота снова (run.bat).\n\n"
    "Токен выглядит примерно так: 123456789:AAF... (цифры, двоеточие, длинный набор букв).\n"
    "Где взять: Telegram -> @BotFather -> /mybots -> ваш бот -> API Token.\n"
    "Если бот на хостинге — добавьте переменную окружения BOT_TOKEN в настройках сервиса."
)


class ConfigError(RuntimeError):
    """Неверная или отсутствующая настройка."""


@dataclass
class Config:
    """Все настройки бота."""

    token: str
    giphy_key: Optional[str] = None
    giphy_rating: str = "pg"
    gemini_key: Optional[str] = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallbacks: Tuple[str, ...] = field(default=FALLBACK_MODELS)
    gemini_timeout: float = 20.0
    webhook_url: Optional[str] = None
    webhook_secret: Optional[str] = None
    port: int = 8080
    self_ping: bool = True

    @property
    def webhook_path(self) -> str:
        return f"/webhook/{self.webhook_secret}"

    @property
    def use_webhook(self) -> bool:
        return bool(self.webhook_url)


def _get(env: Mapping[str, str], name: str) -> str:
    return str(env.get(name) or "").strip()


def _strip_url(url: str) -> str:
    return url.rstrip("/")


def make_secret(token: str) -> str:
    """Детерминированный секрет вебхука из токена (sha256, hex)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def looks_like_placeholder(token: str) -> bool:
    lowered = token.lower()
    markers = (
        "your", "paste", "token_here", "вставь", "вставьте", "укажи", "example",
        "замени", "changeme", "here",
    )
    return any(marker in lowered for marker in markers)


def load_config(env: Optional[Mapping[str, str]] = None, *, load_env_file: bool = True) -> Config:
    """Собирает настройки. При некорректном токене бросает ConfigError."""
    if env is None:
        if load_env_file and load_dotenv is not None:
            load_dotenv()
        env = os.environ

    token = _get(env, "BOT_TOKEN")
    if not token or looks_like_placeholder(token) or not TOKEN_RE.match(token):
        raise ConfigError(TOKEN_HELP)

    giphy_key = _get(env, "GIPHY_KEY") or None
    if giphy_key and looks_like_placeholder(giphy_key):
        giphy_key = None

    rating = _get(env, "GIPHY_RATING").lower() or "pg"

    gemini_key = _get(env, "GEMINI_API_KEY") or None
    if gemini_key and looks_like_placeholder(gemini_key):
        gemini_key = None
    gemini_model = _get(env, "GEMINI_MODEL") or "gemini-3.5-flash-lite"
    fallbacks_raw = _get(env, "GEMINI_FALLBACK_MODELS")
    if fallbacks_raw:
        gemini_fallbacks: Tuple[str, ...] = tuple(
            part.strip() for part in fallbacks_raw.split(",") if part.strip()
        )
    else:
        gemini_fallbacks = FALLBACK_MODELS
    if not gemini_fallbacks:
        gemini_fallbacks = FALLBACK_MODELS
    timeout_raw = _get(env, "GEMINI_TIMEOUT")
    try:
        gemini_timeout = float(timeout_raw) if timeout_raw else 20.0
    except ValueError:
        gemini_timeout = 20.0
    if not (5.0 <= gemini_timeout <= 120.0):
        gemini_timeout = 20.0

    webhook_url = _strip_url(_get(env, "WEBHOOK_URL") or _get(env, "RENDER_EXTERNAL_URL"))
    if not webhook_url:
        # Hugging Face Spaces сам сообщает публичный адрес в SPACE_HOST
        space_host = _get(env, "SPACE_HOST").strip("/")
        if space_host:
            webhook_url = "https://" + space_host
    if webhook_url and not webhook_url.startswith(("http://", "https://")):
        webhook_url = "https://" + webhook_url

    secret = _get(env, "WEBHOOK_SECRET") or make_secret(token)

    port_raw = _get(env, "PORT")
    try:
        port = int(port_raw) if port_raw else 8080
    except ValueError:
        port = 8080
    if not (1 <= port <= 65535):
        port = 8080

    self_ping = _get(env, "SELF_PING") != "0"

    return Config(
        token=token,
        giphy_key=giphy_key,
        giphy_rating=rating,
        gemini_key=gemini_key,
        gemini_model=gemini_model,
        gemini_fallbacks=gemini_fallbacks,
        gemini_timeout=gemini_timeout,
        webhook_url=webhook_url or None,
        webhook_secret=secret,
        port=port,
        self_ping=self_ping,
    )

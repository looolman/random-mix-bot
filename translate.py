"""Бесплатный автоперевод русских запросов на английский.

Используется для свободного текста (Giphy/Tenor и поиск по именам паков),
платного поиска по описанию, инлайн-режима и кнопки «Ещё».
Провайдеры опрашиваются без ключей и без новых зависимостей:

1. ``translate.googleapis.com`` (``/translate_a/single``) — основной;
2. ``clients5.google.com`` (``/translate_a/t``, ``sl=ru``) — запасной Google;
3. ``api.mymemory.translated.net`` — резерв + альтернативные варианты имён
   (например, «холодное сердце» → ``cold heart`` и ``Frozen``).

Результаты кэшируются в памяти: удачный перевод ~24 часа, пустой ~60 секунд.
При ошибке/429 провайдер временно уходит в кулдаун, чтобы не тормозить поиск.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import aiohttp

log = logging.getLogger("randomix.translate")

_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_LATIN_RE = re.compile(r"[a-z]", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_TRIM_CHARS = " \t\r\n\u00a0\"'«»„“”()[]{}<>.,;:!?…-–—"
_MAX_CANDIDATES = 6
_MAX_CANDIDATE_LEN = 100

PROVIDER_GAPI = "gapi"
PROVIDER_CLIENTS5 = "clients5"
PROVIDER_MYMEMORY = "mymemory"
PROVIDER_GEMINI = "gemini"

GAPI_URL = "https://translate.googleapis.com/translate_a/single"
CLIENTS5_URL = "https://clients5.google.com/translate_a/t"
MYMEMORY_URL = "https://api.mymemory.translated.net/get"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

#: промпт резервного перевода через Gemini (когда бесплатные API режут дата-центр)
GEMINI_TRANSLATE_PROMPT = (
    "Translate the Russian text below into natural English. "
    "If it is a meme, movie, game, character, fandom or sticker-pack name, "
    "use its common English name (e.g. «холодное сердце» → Frozen, "
    "«звёздные войны» → Star Wars). "
    "Reply with only the English translation, without quotes or explanation.\n"
    "Text: {text}"
)


def parse_gemini_text(data: Any) -> str:
    """Текст ответа Gemini generateContent (склеивает части, без thought)."""
    if not isinstance(data, dict):
        return ""
    candidates = data.get("candidates")
    if not isinstance(candidates, (list, tuple)) or not candidates:
        return ""
    first = candidates[0]
    if not isinstance(first, dict):
        return ""
    content = first.get("content")
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if not isinstance(parts, (list, tuple)):
        return ""
    texts: List[str] = []
    for part in parts:
        if not isinstance(part, dict) or part.get("thought"):
            continue
        value = part.get("text")
        if isinstance(value, str) and value.strip():
            texts.append(value.strip())
    joined = " ".join(texts).strip()
    # только первая содержательная строка, без кавычек вокруг перевода
    for line in joined.splitlines():
        cleaned = line.strip().strip("\"'«»“”„").strip()
        if cleaned:
            return cleaned
    return ""


def clean_candidate(value: Any) -> str:
    """Нормализует перевод-кандидат; пустая строка — мусор/не латиница."""
    text = html.unescape(str(value or ""))
    text = text.replace("\u00a0", " ")
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    text = _WS_RE.sub(" ", text).strip()
    text = text.strip(_TRIM_CHARS).strip()
    text = _WS_RE.sub(" ", text)
    if not text or len(text) > _MAX_CANDIDATE_LEN:
        return ""
    lowered = text.lower()
    if _CYRILLIC_RE.search(lowered):
        return ""
    if not _LATIN_RE.search(lowered):
        return ""
    if text.endswith(":"):
        return ""
    return text


def dedupe_candidates(values: Iterable[Any]) -> List[str]:
    """Латинские кандидаты без дублей (регистр не важен), не больше 6."""
    result: List[str] = []
    seen: set = set()
    for item in values or ():
        cleaned = clean_candidate(item)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= _MAX_CANDIDATES:
            break
    return result


def parse_gapi(data: Any) -> List[str]:
    """Ответ ``translate_a/single``: ``data[0]`` — куски перевода."""
    if not isinstance(data, (list, tuple)) or not data:
        return []
    chunks = data[0]
    if not isinstance(chunks, (list, tuple)):
        return []
    parts: List[str] = []
    for chunk in chunks:
        if isinstance(chunk, str):
            parts.append(chunk)
        elif isinstance(chunk, (list, tuple)) and chunk and isinstance(chunk[0], str):
            parts.append(chunk[0])
    joined = "".join(parts)
    return dedupe_candidates([joined])


def parse_clients5(data: Any) -> List[str]:
    """Ответ ``translate_a/t``: плоский список или вложенные пары."""
    parts: List[str] = []
    if isinstance(data, str):
        parts.append(data)
    elif isinstance(data, (list, tuple)):
        if data and all(isinstance(item, str) for item in data):
            parts.append(" ".join(data))
        else:
            for item in data:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, (list, tuple)) and item:
                    if isinstance(item[0], str):
                        parts.append(item[0])
                elif isinstance(item, dict):
                    value = item.get("translation") or item.get("trans")
                    if isinstance(value, str):
                        parts.append(value)
    elif isinstance(data, dict):
        value = data.get("translation") or data.get("trans")
        if isinstance(value, str):
            parts.append(value)
    return dedupe_candidates([" ".join(parts)] if parts else [])


def parse_mymemory(data: Any) -> List[str]:
    """Ответ MyMemory: основной перевод + латинские альтернативы."""
    if not isinstance(data, dict):
        return []
    values: List[Any] = []
    response_data = data.get("responseData")
    if isinstance(response_data, dict):
        primary = response_data.get("translatedText")
        if isinstance(primary, str):
            values.append(primary)
    matches = data.get("matches")
    if isinstance(matches, (list, tuple)):
        for match in matches:
            if not isinstance(match, dict):
                continue
            try:
                quality = float(match.get("match") or 0.0)
            except (TypeError, ValueError):
                quality = 0.0
            if quality < 0.8:
                continue
            translation = match.get("translation")
            if isinstance(translation, str):
                values.append(translation)
    return dedupe_candidates(values)


class TranslationClient:
    """Автоперевод RU→EN с кэшем, фолбэками и кулдауном провайдеров."""

    def __init__(
        self,
        session: Any,
        *,
        timeout: float = 2.5,
        cache_ttl: float = 24 * 60 * 60,
        negative_ttl: float = 60.0,
        cache_limit: int = 512,
        provider_cooldown: float = 120.0,
        gemini_key: str = "",
        gemini_model: str = "",
        gemini_timeout: float = 8.0,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.session = session
        self.timeout = float(timeout)
        self.cache_ttl = float(cache_ttl)
        self.negative_ttl = float(negative_ttl)
        self.cache_limit = max(16, int(cache_limit))
        self.provider_cooldown = float(provider_cooldown)
        self.gemini_key = str(gemini_key or "").strip()
        self.gemini_model = str(gemini_model or "").strip()
        self.gemini_timeout = float(gemini_timeout)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._cache: "OrderedDict[str, Tuple[float, Tuple[str, ...]]]" = OrderedDict()
        self._cooldowns: Dict[str, float] = {}

    @property
    def gemini_enabled(self) -> bool:
        return bool(self.enabled and self.gemini_key and self.gemini_model)

    @property
    def enabled(self) -> bool:
        session = self.session
        if session is None:
            return False
        if callable(getattr(session, "get", None)) is False:
            return False
        return not bool(getattr(session, "closed", False))

    # --- кэш ---------------------------------------------------------------
    def _cache_get(self, key: str) -> Optional[Tuple[str, ...]]:
        item = self._cache.get(key)
        if item is None:
            return None
        expires_at, values = item
        if self._clock() >= expires_at:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return values

    def _cache_put(self, key: str, values: Sequence[str], ttl: float) -> None:
        if key in self._cache:
            self._cache.pop(key, None)
        elif len(self._cache) >= self.cache_limit:
            self._cache.popitem(last=False)
        self._cache[key] = (
            self._clock() + max(1.0, float(ttl)),
            tuple(values),
        )
        self._cache.move_to_end(key)

    # --- провайдеры ---------------------------------------------------------
    def _provider_available(self, name: str) -> bool:
        return self._clock() >= self._cooldowns.get(name, 0.0)

    async def _call_provider(
        self,
        name: str,
        fetch: Callable[[str], Any],
        text: str,
        timeout: Optional[float] = None,
    ) -> List[str]:
        if not self._provider_available(name):
            return []
        try:
            raw = await asyncio.wait_for(fetch(text), timeout=timeout or self.timeout)
        except Exception as exc:  # noqa: BLE001
            self._cooldowns[name] = self._clock() + self.provider_cooldown
            log.debug(
                "Автоперевод %s: ошибка (%s) — кулдаун %.0f с",
                name,
                type(exc).__name__,
                self.provider_cooldown,
            )
            return []
        values = dedupe_candidates(raw if isinstance(raw, (list, tuple)) else [raw])
        if values:
            self._cooldowns.pop(name, None)
        return values

    async def _request_json(
        self, url: str, params: Dict[str, str]
    ) -> Any:
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with self.session.get(url, params=params, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            return await resp.json(content_type=None)

    async def _fetch_gapi(self, text: str) -> List[str]:
        data = await self._request_json(
            GAPI_URL,
            {
                "client": "gtx",
                "sl": "ru",
                "tl": "en",
                "dt": "t",
                "q": text,
            },
        )
        return parse_gapi(data)

    async def _fetch_clients5(self, text: str) -> List[str]:
        data = await self._request_json(
            CLIENTS5_URL,
            {
                "client": "dict-chrome-ex",
                "sl": "ru",
                "tl": "en",
                "q": text,
            },
        )
        return parse_clients5(data)

    async def _fetch_mymemory(self, text: str) -> List[str]:
        data = await self._request_json(
            MYMEMORY_URL,
            {"q": text, "langpair": "ru|en"},
        )
        return parse_mymemory(data)

    async def _fetch_gemini(self, text: str) -> List[str]:
        if not (self.gemini_key and self.gemini_model):
            return []
        url = GEMINI_URL.format(model=self.gemini_model)
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": GEMINI_TRANSLATE_PROMPT.format(text=str(text or "").strip())
                        }
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 64},
        }
        timeout = aiohttp.ClientTimeout(
            total=self.gemini_timeout, connect=min(3.0, self.gemini_timeout)
        )
        async with self.session.post(
            url, params={"key": self.gemini_key}, json=payload, timeout=timeout
        ) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            data = await resp.json(content_type=None)
        candidate = parse_gemini_text(data)
        if not candidate:
            return []
        return dedupe_candidates([candidate])

    async def _fetch_all(self, text: str) -> List[str]:
        # gapi и MyMemory параллельно: MyMemory даёт альтернативные имена
        # (Frozen для «холодное сердце», Home Alone для «один дома» и т.п.).
        use_gapi = self._provider_available(PROVIDER_GAPI)
        if use_gapi:
            primary = self._call_provider(PROVIDER_GAPI, self._fetch_gapi, text)
        else:
            primary = self._call_provider(PROVIDER_CLIENTS5, self._fetch_clients5, text)
        backup = self._call_provider(PROVIDER_MYMEMORY, self._fetch_mymemory, text)
        primary_values, backup_values = await asyncio.gather(primary, backup)
        candidates: List[str] = list(primary_values)
        if not candidates and use_gapi:
            candidates.extend(
                await self._call_provider(
                    PROVIDER_CLIENTS5, self._fetch_clients5, text
                )
            )
        candidates.extend(backup_values)
        # Резерв для дата-центров: бесплатные gapi/clients5/MyMemory отдают 429
        # с общих IP облака (Render), а Gemini с тем же ключом ИИ отвечает.
        if not candidates and self.gemini_enabled:
            candidates.extend(
                await self._call_provider(
                    PROVIDER_GEMINI,
                    self._fetch_gemini,
                    text,
                    timeout=self.gemini_timeout,
                )
            )
        return dedupe_candidates(candidates)

    # --- публичный API ------------------------------------------------------
    async def translate(self, text: str) -> List[str]:
        """Переводит русский текст на английский; [] — если не вышло."""
        source = _WS_RE.sub(" ", str(text or "")).strip()
        if not source or not _CYRILLIC_RE.search(source.lower()):
            return []
        key = source.lower()
        cached = self._cache_get(key)
        if cached is not None:
            return list(cached)
        if not self.enabled:
            return []
        values = await self._fetch_all(source)
        if values:
            self._cache_put(key, values, self.cache_ttl)
        else:
            self._cache_put(key, (), self.negative_ttl)
        return list(values)

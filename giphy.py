"""Клиент Giphy: случайная гифка и поиск по запросу (нужен необязательный ключ)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from typing import Any, List, Optional, Sequence, Tuple

import aiohttp

import content

log = logging.getLogger(__name__)

API_BASE = "https://api.giphy.com/v1/gifs"

#: база для стикеров: тот же API, другой раздел
STICKER_BASE = "https://api.giphy.com/v1/stickers"

#: Giphy плохо переносит длинные запросы (414 URI Too Long на длинном q)
MAX_QUERY_LEN = 50

#: нормальные отказы API: не «Giphy недоступен», а просто нет результата
NORMAL_REJECTS = frozenset({400, 404, 414, 429})

#: пауза перед одним повтором запроса при таймауте/сбое сети
RETRY_PAUSE = 0.4

#: кэш ответов поиска: сколько живёт запись и сколько их храним (LRU)
CACHE_TTL = 900.0
CACHE_MAX = 300

#: бесплатный лимит Giphy мал: после 429 минуту не ходим в сеть
RATE_LIMIT_COOLDOWN = 60.0

_QUOTES = "\"'`«»„“”‚‘’"
#: всё, что не буква/цифра/пробел/дефис: эмодзи, знаки, пунктуация
_QUERY_JUNK = re.compile(r"[^\w\s-]", re.UNICODE)
_SPACES = re.compile(r"\s+", re.UNICODE)


_WORD_RE = re.compile(r"[a-z0-9]+")


def _query_words(query: str) -> List[str]:
    """Значимые слова запроса для проверки релевантности выдачи Giphy."""
    return [
        word
        for word in _WORD_RE.findall(str(query or "").lower())
        if len(word) >= 3 or word.isdigit()
    ]


def _item_relevance(raw: Any, words: Sequence[str]) -> int:
    """Насколько метаданные гифки (title/slug/tags) совпадают с запросом."""
    if not isinstance(raw, dict) or not words:
        return 0
    title_text = " ".join(
        str(raw.get(key) or "") for key in ("title", "slug")
    ).lower().replace("-", " ")
    tags_raw = raw.get("tags")
    if isinstance(tags_raw, (list, tuple)):
        tags_text = " ".join(str(tag) for tag in tags_raw).lower()
    else:
        tags_text = str(tags_raw or "").lower()
    title_words = set(_WORD_RE.findall(title_text))
    tag_words = set(_WORD_RE.findall(tags_text))
    score = 0
    for word in words:
        if word in title_words or any(
            len(item) >= 4 and (item.startswith(word) or word.startswith(item))
            for item in title_words
        ):
            score += 3
        elif word in tag_words:
            score += 1
    return score


def _clean_query(query: Any, limit: int = MAX_QUERY_LEN) -> str:
    """Короткий безопасный запрос: без кавычек, эмодзи и повторов слов.

    Giphy отвечает 414 на слишком длинный ``q``, поэтому обрезаем до ``limit``
    символов по границе слова. Если после чистки ничего не осталось — "".
    """
    text = str(query or "")
    if not text:
        return ""
    for quote in _QUOTES:
        text = text.replace(quote, " ")
    text = text.replace("_", " ")
    text = _QUERY_JUNK.sub(" ", text)

    words: List[str] = []
    seen = set()
    for raw in _SPACES.split(text.strip()):
        word = raw.strip("-")
        if not word:
            continue
        key = word.lower()
        if key in seen:  # схлопываем повторы слов
            continue
        seen.add(key)
        words.append(word)
    if not words:
        return ""

    result = ""
    for word in words:
        candidate = f"{result} {word}".strip()
        if len(candidate) <= limit:
            result = candidate
            continue
        if not result:  # одно слово длиннее лимита — режем как есть
            result = word[:limit]
        break
    return result


def _extract_url(payload: Any) -> Optional[str]:
    """Достаёт ссылку на гифку, выбирая вариант безопасного размера.

    Порядок: downsized_medium -> fixed_height -> downsized -> original.
    original идёт последним: такие файлы часто больше лимита Telegram (50 МБ).
    """
    try:
        data = payload["data"]
    except (KeyError, TypeError):
        return None
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return None
    images = data.get("images") or {}
    for key in ("downsized_medium", "fixed_height", "downsized", "original"):
        item = images.get(key) or {}
        url = item.get("url")
        if not url and key in ("fixed_height", "downsized"):
            url = item.get("mp4")
        if url:
            return str(url)
    return None


def _pick(images: dict, keys: tuple, field: str = "url") -> Optional[str]:
    """Первое непустое поле `field` из перечисленных вариантов Giphy."""
    for key in keys:
        item = images.get(key) or {}
        value = item.get(field)
        if value:
            return str(value)
    return None


def _media_item(item: Any) -> Optional[dict]:
    """Гифка из выдачи Giphy: gif/mp4 + thumbnail безопасного размера."""
    if not isinstance(item, dict):
        return None
    images = item.get("images") or {}
    if not isinstance(images, dict):
        return None
    gif = _pick(images, ("downsized_medium", "fixed_height", "downsized", "original"))
    mp4 = _pick(images, ("fixed_height", "downsized", "original"), field="mp4")
    thumb = _pick(images, ("fixed_height_small", "fixed_height", "downsized_medium", "downsized"))
    if not gif and not mp4:
        return None
    return {"gif": gif, "mp4": mp4, "thumb": thumb or gif}


def _sticker_item(item: Any) -> Optional[dict]:
    """Стикер из выдачи Giphy: webp/mp4 + thumbnail."""
    media = _media_item(item)
    if media is None:
        return None
    images = item.get("images") or {}
    webp = _pick(images, ("original", "downsized", "fixed_height"), field="webp")
    if webp:
        media["webp"] = webp
    return media


class GiphyClient:
    """Тонкая асинхронная обёртка над Giphy. Любая ошибка -> None."""

    def __init__(
        self,
        session: Optional[aiohttp.ClientSession],
        api_key: Optional[str],
        rating: str = "pg",
        timeout: float = 20.0,
    ) -> None:
        self.session = session
        self.api_key = api_key
        self.rating = rating or "pg"
        self.timeout = timeout
        #: кэш поиска: (base, path, q, limit, offset) -> (время, ответ)
        self._cache: "OrderedDict[Tuple[Any, ...], Tuple[float, Any]]" = OrderedDict()
        #: до какого времени (monotonic) Giphy в кулдауне после 429
        self._cooldown_until: float = 0.0
        self._cooldown_logged: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.session)

    @property
    def rate_limited(self) -> bool:
        """True — недавно получили 429 и пока не ходим в сеть."""
        return time.monotonic() < self._cooldown_until

    @staticmethod
    def _cache_key(base: str, path: str, params: dict) -> Tuple[Any, ...]:
        return (
            base,
            path,
            str(params.get("q") or ""),
            params.get("limit"),
            params.get("offset"),
        )

    def _cache_get(self, key: Tuple[Any, ...]) -> Optional[Any]:
        item = self._cache.get(key)
        if item is None:
            return None
        stored_at, payload = item
        if time.monotonic() - stored_at > CACHE_TTL:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return payload

    def _cache_put(self, key: Tuple[Any, ...], payload: Any) -> None:
        if payload is None:
            return
        self._cache[key] = (time.monotonic(), payload)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)

    async def _request(
        self, path: str, params: dict, base: str = API_BASE
    ) -> Optional[Any]:
        """Один запрос к API с повтором при таймауте/сбое сети.

        429 и прочие отказы статусом не повторяем: это не сбой сети.
        """
        if not self.enabled:
            return None
        params = dict(params)
        params["api_key"] = self.api_key
        params["rating"] = self.rating

        now = time.monotonic()
        if now < self._cooldown_until:
            if not self._cooldown_logged:
                self._cooldown_logged = True
                log.info(
                    "Giphy: лимит запросов (429), поиск на паузе ещё %d с",
                    int(self._cooldown_until - now),
                )
            return None
        if self._cooldown_until:
            # кулдаун истёк — снова пробуем сеть
            self._cooldown_until = 0.0
            self._cooldown_logged = False

        # кэш поиска: повторный запрос тех же данных не тратит квоту
        cacheable = bool(params.get("q"))
        key = self._cache_key(base, path, params) if cacheable else None
        if key is not None:
            cached = self._cache_get(key)
            if cached is not None:
                return cached

        for attempt in (0, 1):
            try:
                timeout = aiohttp.ClientTimeout(total=self.timeout)
                async with self.session.get(  # type: ignore[union-attr]
                    f"{base}/{path}", params=params, timeout=timeout
                ) as response:
                    if response.status != 200:
                        if response.status == 429:
                            # бесплатный лимит: минуту не тратим запросы зря
                            self._cooldown_until = time.monotonic() + RATE_LIMIT_COOLDOWN
                            if not self._cooldown_logged:
                                self._cooldown_logged = True
                                log.info(
                                    "Giphy: лимит запросов (429), поиск на паузе %d с",
                                    int(RATE_LIMIT_COOLDOWN),
                                )
                        elif response.status in NORMAL_REJECTS:
                            # 400/414 — обычный отказ поиска, не поломка сервиса
                            log.info(
                                "Giphy отклонил запрос (статус %s) — пробую иначе",
                                response.status,
                            )
                        else:
                            log.warning("Giphy ответил статусом %s", response.status)
                        return None
                    payload = await response.json(content_type=None)
                    if key is not None:
                        self._cache_put(key, payload)
                    return payload
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                if attempt == 0:
                    log.info(
                        "Giphy не ответил за %g с, пробую ещё раз", self.timeout
                    )
                    await asyncio.sleep(RETRY_PAUSE)
                    continue
                log.info(
                    "Giphy не ответил за %g с — беру запасное", self.timeout
                )
                return None
            except aiohttp.ClientError as exc:
                if attempt == 0:
                    log.info(
                        "Giphy: сбой сети (%s), пробую ещё раз", type(exc).__name__
                    )
                    await asyncio.sleep(RETRY_PAUSE)
                    continue
                log.info(
                    "Giphy: сбой сети (%s) — беру запасное", type(exc).__name__
                )
                return None
            except Exception as exc:  # битый JSON и т.п.
                log.warning("Giphy недоступен (%s)", type(exc).__name__)
                return None
        return None

    async def random_gif(self, tag: Optional[str] = None) -> Optional[str]:
        """Случайная гифка; tag=None — совсем любая."""
        params = {"tag": tag} if tag else {}
        return _extract_url(await self._request("random", params))

    async def search_gif(
        self, query: str, limit: int = 25, offset: int = 0, exclude: tuple = ()
    ) -> Optional[str]:
        """Поиск по теме: случайная из выдачи, кроме исключённых ссылок."""
        query = _clean_query(query)
        if not query:
            return None
        payload = await self._request(
            "search", {"q": query, "limit": limit, "offset": offset}
        )
        try:
            data = payload["data"]  # type: ignore[index]
        except (KeyError, TypeError):
            return None
        if not isinstance(data, list) or not data:
            return None
        banned = {str(url) for url in exclude if url}
        urls: List[str] = []
        for item in data:
            url = _extract_url({"data": item})
            if url and url not in banned:
                urls.append(url)
        if not urls:
            return None
        import random as _random

        return _random.choice(urls)

    async def gif_for(
        self,
        tokens: tuple = (),
        category: Optional[str] = None,
    ) -> Optional[str]:
        """Гифка по теме запроса/категории или случайная."""
        if tokens:
            query = content.giphy_query_for_tokens(tokens)
            return await self.search_gif(query)
        return await self.random_gif(content.giphy_tag(category))

    async def search_many(
        self, query: str, limit: int = 25, offset: int = 0
    ) -> List[dict]:
        """Несколько результатов поиска (gif/mp4 + thumbnail) с пагинацией."""
        query = _clean_query(query)
        if not query:
            return []
        payload = await self._request(
            "search", {"q": query, "limit": limit, "offset": offset}
        )
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if not isinstance(data, list):
            return []
        words = _query_words(query)
        scored = []
        for index, raw in enumerate(data):
            item = _media_item(raw)
            if item:
                scored.append((_item_relevance(raw, words), index, item))
        # гифки, где слова запроса реально есть в названии/тегах, — первыми;
        # при равенстве сохраняется порядок выдачи Giphy
        scored.sort(key=lambda entry: (-entry[0], entry[1]))
        return [item for _score, _index, item in scored]

    async def search_stickers(
        self, query: str, limit: int = 25, offset: int = 0, exclude: tuple = ()
    ) -> List[dict]:
        """Настоящие стикеры Giphy по запросу: webp/mp4 + thumbnail.

        Ищем в разделе /stickers — там картинки с прозрачным фоном и без подписей.
        Ошибки и 429 -> пустой список (вызывающий код уходит на локальные паки).
        """
        query = _clean_query(query)
        if not query:
            return []
        payload = await self._request(
            "search", {"q": query, "limit": limit, "offset": offset}, base=STICKER_BASE
        )
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if not isinstance(data, list):
            return []
        banned = {str(url) for url in exclude if url}
        items = []
        for raw in data:
            item = _sticker_item(raw)
            if not item:
                continue
            urls = {
                str(item.get(key))
                for key in ("webp", "gif", "mp4", "thumb")
                if item.get(key)
            }
            if urls & banned:
                continue
            items.append(item)
        return items

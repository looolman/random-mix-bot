"""Tenor без ключа: бесплатный второй источник гифок.

Разбираем публичную страницу поиска `https://tenor.com/search/<slug>-gifs`:
в HTML лежат прямые ссылки на media.tenor.com. Ключ не нужен, лимита почти нет.

Разметка страницы может меняться — тогда просто возвращаем пустой список,
бот уходит на локальную подборку. Только stdlib + aiohttp.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import aiohttp

log = logging.getLogger(__name__)

SEARCH_BASE = "https://tenor.com/search/{slug}-gifs"

#: обычный браузерный UA: без него Tenor может ответить заглушкой
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

#: прямые ссылки на гифки в HTML
GIF_RE = re.compile(r"https://media\d?\.tenor\.com/[^\"\\ ]+?\.gif")

#: id и размер: <ID>AAAAM — средний (лёгкий), <ID>AAAAC — полный
ID_RE = re.compile(r"/([A-Za-z0-9_-]+?)(AAAA[CM]|AAA[CM])(?=[/.])")

#: карточка результата: ссылка на страницу гифки
CARD_RE = re.compile(r'href="/view/([a-z0-9-]+?-\d+)"')

#: сколько символов после карточки искать её media-ссылку
CARD_WINDOW = 4000

#: сколько карточек разбираем до сортировки/обрезки
CARD_LIMIT = 40

#: служебные слова запроса: по ним не ранжируем
STOP_WORDS = frozenset({
    "the", "and", "for", "with", "meme", "memes", "gif", "gifs", "funny",
    "video", "tiktok",
})

#: слово для сравнения со slug
_WORD_RE = re.compile(r"[0-9a-zа-яё]+")

#: кэш ответов: сколько живёт запись и сколько их храним (LRU)
CACHE_TTL = 900.0
CACHE_MAX = 200

#: 429/403 — пауза, чтобы не злить Tenor
RATE_LIMIT_COOLDOWN = 120.0


def slugify(query: str) -> str:
    """Запрос -> часть URL: пробелы в дефисы, кириллица в %-кодировке."""
    text = " ".join(str(query or "").split())
    return quote(text.replace(" ", "-").strip("-"), safe="-")


def meaningful_words(query: str) -> List[str]:
    """Значимые слова запроса (≥3 букв, без служебных вроде meme/gif/funny)."""
    words: List[str] = []
    for word in _WORD_RE.findall(str(query or "").lower()):
        if len(word) >= 3 and word not in STOP_WORDS and word not in words:
            words.append(word)
    return words


def strict_match_words(query: str) -> List[str]:
    """Слова для точного совпадения slug.

    Если запрос многословный («funny cat», «cat meme»), но после выкидывания
    служебных слов осталось одно общее слово — точным совпадением это не
    считаем: иначе любая гифка с котом перебивает более точный Giphy.
    """
    words = meaningful_words(query)
    if not words:
        return []
    raw_words = _WORD_RE.findall(str(query or "").lower())
    if len(raw_words) > 1 and len(words) < 2:
        return []
    return words


def strong_match(item: Any, words: List[str]) -> bool:
    """Есть ли в slug элемента ВСЕ значимые слова запроса.

    Одного совпадения мало: для «cat dancing glasses» slug с одним «cat»
    — это уже другая гифка, и её нельзя принимать за точное совпадение.
    """
    if not words or not isinstance(item, dict):
        return False
    parts = set(_WORD_RE.findall(str(item.get("slug") or "").lower()))
    return all(word in parts for word in words)


def sort_by_slug(
    items: List[Dict[str, Optional[str]]], words: List[str]
) -> List[Dict[str, Optional[str]]]:
    """Стабильно: сначала элементы, где слов запроса в slug больше (0, 1, 2+)."""
    if not words or not items:
        return list(items or [])

    def hits(item: Dict[str, Optional[str]]) -> int:
        parts = set(_WORD_RE.findall(str(item.get("slug") or "").lower()))
        return min(len(parts & set(words)), 2)

    return sorted(items, key=lambda item: -hits(item))


def _media_in(window: str) -> Optional[str]:
    """Media-ссылка карточки: предпочитаем средний вариант AAAAM."""
    fallback: Optional[str] = None
    for match in GIF_RE.finditer(window or ""):
        url = match.group(0)
        if "AAAAM" in url:
            return url
        if fallback is None:
            fallback = url
    return fallback


def _parse_cards(html: Any, limit: int = CARD_LIMIT) -> List[Dict[str, Optional[str]]]:
    """Гифки по карточкам /view/...: порядок страницы = порядок результатов."""
    text = str(html or "")
    found: "OrderedDict[str, Dict[str, Optional[str]]]" = OrderedDict()
    for anchor in CARD_RE.finditer(text):
        slug = anchor.group(1)
        window = text[anchor.end() : anchor.end() + CARD_WINDOW]
        gif = _media_in(window)
        if not gif:
            continue  # карточку не разобрали — не ломаем остальные
        ident = ID_RE.search(gif)
        if not ident:
            continue
        media_id = ident.group(1)
        if media_id in found:
            continue
        found[media_id] = {"id": media_id, "slug": slug, "gif": gif, "thumb": gif}
        if len(found) >= max(1, limit):
            break
    return list(found.values())


def _parse_gifs(html: Any, limit: int = 20) -> List[Dict[str, Optional[str]]]:
    """Запасной разбор: все media-ссылки подряд (slug неизвестен)."""
    found: "OrderedDict[str, Dict[str, Optional[str]]]" = OrderedDict()
    for match in GIF_RE.finditer(str(html or "")):
        url = match.group(0)
        ident = ID_RE.search(url)
        if not ident:
            continue
        gif_id = ident.group(1)
        size = ident.group(2)[-1]
        existing = found.get(gif_id)
        if existing is None:
            found[gif_id] = {"id": gif_id, "slug": None, "gif": url, "thumb": url}
            continue
        # средний вариант важнее полного: он лёгкий и точно пройдёт в Telegram
        if size == "M" and "AAAAM" not in str(existing.get("gif") or ""):
            existing["gif"] = url
            existing["thumb"] = url
    items = list(found.values())
    if len(items) > 1:
        random.shuffle(items)
    return items[: max(1, limit)]


class TenorClient:
    """Поиск гифок на Tenor без API-ключа. Любая ошибка -> []."""

    def __init__(
        self, session: Optional[aiohttp.ClientSession], timeout: float = 15.0
    ) -> None:
        self.session = session
        self.timeout = timeout
        #: кэш: нормализованный запрос -> (время, элементы)
        self._cache: "OrderedDict[str, Tuple[float, List[Dict[str, Optional[str]]]]]" = (
            OrderedDict()
        )
        self._cooldown_until: float = 0.0
        self._cooldown_logged: bool = False

    @property
    def enabled(self) -> bool:
        return self.session is not None

    @property
    def rate_limited(self) -> bool:
        """True — Tenor недавно ответил 429/403, пока не ходим в сеть."""
        return time.monotonic() < self._cooldown_until

    def _cache_get(self, key: str) -> Optional[List[Dict[str, Optional[str]]]]:
        item = self._cache.get(key)
        if item is None:
            return None
        stored_at, values = item
        if time.monotonic() - stored_at > CACHE_TTL:
            self._cache.pop(key, None)
            return None
        self._cache.move_to_end(key)
        return values

    def _cache_put(self, key: str, values: List[Dict[str, Optional[str]]]) -> None:
        self._cache[key] = (time.monotonic(), values)
        self._cache.move_to_end(key)
        while len(self._cache) > CACHE_MAX:
            self._cache.popitem(last=False)

    async def search(self, query: str, limit: int = 20) -> List[Dict[str, Optional[str]]]:
        """Гифки по запросу: [{"id", "slug", "gif", "thumb"}, ...]."""
        key = " ".join(str(query or "").lower().split())
        if not key:
            return []

        cached = self._cache_get(key)
        if cached is not None:
            return [dict(item) for item in cached[:limit]]

        if not self.enabled:
            return []

        now = time.monotonic()
        if now < self._cooldown_until:
            if not self._cooldown_logged:
                self._cooldown_logged = True
                log.info(
                    "Tenor: лимит запросов, поиск на паузе ещё %d с",
                    int(self._cooldown_until - now),
                )
            return []
        if self._cooldown_until:
            self._cooldown_until = 0.0
            self._cooldown_logged = False

        url = SEARCH_BASE.format(slug=slugify(key))
        try:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            async with self.session.get(  # type: ignore[union-attr]
                url, headers={"User-Agent": USER_AGENT}, timeout=timeout
            ) as response:
                status = response.status
                if status in (429, 403):
                    self._cooldown_until = time.monotonic() + RATE_LIMIT_COOLDOWN
                    if not self._cooldown_logged:
                        self._cooldown_logged = True
                        log.info(
                            "Tenor: лимит запросов (статус %s), поиск на паузе %d с",
                            status,
                            int(RATE_LIMIT_COOLDOWN),
                        )
                    return []
                if status != 200:
                    log.info("Tenor: страница ответила статусом %s", status)
                    return []
                html = await response.text()
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            log.info("Tenor: не ответил за %g с", self.timeout)
            return []
        except Exception as exc:  # сеть, кодировка, обрыв
            log.info("Tenor недоступен (%s)", type(exc).__name__)
            return []

        items = _parse_cards(html)
        if not items:
            items = _parse_gifs(html)  # последний шанс: без карточек, slug неизвестен
        words = meaningful_words(key)
        items = sort_by_slug(items, words)[: max(1, limit)]
        self._cache_put(key, items)
        log.info(
            "Tenor: %d гифок по запросу %r (slug-совпадение: %s)",
            len(items),
            key,
            bool(items) and strong_match(items[0], words),
        )
        return [dict(item) for item in items]

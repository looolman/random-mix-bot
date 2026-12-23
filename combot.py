"""Живой поиск стикер-паков на Combot (https://combot.org/telegram/stickers).

Используется как дополнительный источник кандидатов для поиска стикеров
по описанию и по кадру, когда локальной базы недостаточно. Любая сетевая
ошибка или таймаут тихо возвращают пустой список.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
from collections import OrderedDict
from typing import Any, List, Optional, Sequence, Tuple

import aiohttp

log = logging.getLogger("randomix.combot")

SEARCH_URL = "https://combot.org/telegram/stickers?q={query}"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_LD_JSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_PACK_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,64}$")

CACHE_TTL = 600.0
CACHE_MAX = 200
_CACHE: "OrderedDict[str, Tuple[float, List[str]]]" = OrderedDict()


def parse_pack_names(html: str) -> List[str]:
    """Достаёт имена Telegram-паков из HTML-страницы поиска Combot."""
    if not html:
        return []
    out: List[str] = []
    seen = set()
    for match in _LD_JSON_RE.finditer(html):
        try:
            data = json.loads(match.group(1))
        except (ValueError, TypeError):
            continue
        stack: List[Any] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                elements = item.get("itemListElement")
                if isinstance(elements, list):
                    for el in elements:
                        if not isinstance(el, dict):
                            continue
                        url = str(el.get("url") or "")
                        if "/stickers/" not in url:
                            continue
                        name = url.rsplit("/stickers/", 1)[-1].split("?", 1)[0].strip("/")
                        if _PACK_NAME_RE.fullmatch(name) and name not in seen:
                            seen.add(name)
                            out.append(name)
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return out


async def fetch_query(
    session: aiohttp.ClientSession,
    query: str,
    timeout: float = 5.0,
) -> List[str]:
    """Один запрос к Combot с кэшированием в памяти."""
    cleaned = " ".join(str(query or "").split()).strip()
    if not cleaned:
        return []
    key = cleaned.lower()
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached is not None:
        ts, packs = cached
        if now - ts < CACHE_TTL:
            _CACHE.move_to_end(key)
            return list(packs)
        _CACHE.pop(key, None)

    url = SEARCH_URL.format(query=urllib.parse.quote(cleaned))
    try:
        async with session.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            if resp.status != 200:
                log.debug("Combot: статус %s для %r", resp.status, cleaned)
                return []
            html = await resp.text(errors="replace")
    except Exception as exc:
        log.debug("Combot: не ответил для %r (%s)", cleaned, type(exc).__name__)
        return []

    packs = parse_pack_names(html)
    _CACHE[key] = (now, packs)
    while len(_CACHE) > CACHE_MAX:
        _CACHE.popitem(last=False)
    return list(packs)


async def search_packs(
    session: Optional[aiohttp.ClientSession],
    queries: Sequence[str],
    limit: int = 12,
    timeout: float = 5.0,
) -> List[str]:
    """Ищет паки на Combot по нескольким коротким запросам."""
    if session is None or not queries or limit <= 0:
        return []
    unique_queries: List[str] = []
    seen_q = set()
    for q in queries:
        cleaned = " ".join(str(q or "").split()).strip()
        if cleaned and cleaned.lower() not in seen_q:
            seen_q.add(cleaned.lower())
            unique_queries.append(cleaned)
        # 8 запросов: оригинал, короткие имена/алиасы, транслит и фразы AI.
        # Раньше лимит 3/5 обрезал «jojo»/«squid» после бесполезной фразы.
        if len(unique_queries) >= 8:
            break

    out: List[str] = []
    seen_p = set()
    for q in unique_queries:
        for pack in await fetch_query(session, q, timeout=timeout):
            if pack not in seen_p:
                seen_p.add(pack)
                out.append(pack)
                if len(out) >= limit:
                    return out
    return out

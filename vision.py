"""AI-описание картинки через Google Gemini (необязательный ключ).

Модуль ничего не хранит на диске: байты картинки уходят в Gemini и живут только
в памяти. Ключ никогда не печатается в логи — только тип/статус ошибки.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence

import aiohttp

log = logging.getLogger(__name__)

API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

DEFAULT_MODEL = "gemini-2.5-flash"

#: запасные модели: перебираются по порядку, если основная не ответила
FALLBACK_MODELS = ("gemini-3.1-flash-lite", "gemini-3.5-flash")

#: паузы перед повторами одной и той же модели (0.6 с, затем 1.5 с)
RETRY_DELAYS = (0.6, 1.5)

#: временные сбои сервиса: повторяем тот же запрос
RETRY_STATUSES = frozenset({500, 502, 503, 504})

#: статусы, при которых ключ считается невалидным (перебор моделей бессмыслен)
BAD_KEY_STATUSES = frozenset({401, 403})

PROMPT = (
    "Опиши, что происходит на изображении, чтобы по описанию можно было найти "
    "похожие гифки и стикеры. Ответь строго JSON без markdown и без пояснений:\n"
    '{"ru": "1–2 предложения по-русски", '
    '"en": "лучший короткий поисковый запрос для Giphy на английском, 2–4 слова: '
    'кто/что + действие или эмоция, например anime girl pouting", '
    '"queries": ["4–6 коротких английских поисковых запросов по 2–4 слова, '
    'от самого точного к более общим: что видно — объект, действие, эмоция, '
    'обстановка, название известного мема, если узнал; без длинных фраз, '
    'предлогов и артиклей"], '
    '"character": "имя персонажа на английском, если ты точно его узнал '
    '(например Natsuki, Akebi, Naruto); иначе пустая строка", '
    '"franchise": "название серии/игры/фильма этого персонажа на английском '
    '(например Doki Doki Literature Club, Naruto, Genshin Impact); '
    'иначе пустая строка", '
    '"tags": ["4–8 русских ключевых слов для поиска паков стикеров: '
    'кто/что, действие, эмоция"], '
    '"tags_en": ["3–8 английских ключевых слов для поиска паков стикеров"], '
    '"emoji": ["1–4 эмодзи, точнее всего передающих эмоцию или сцену, например 😤, 😒, 💢"], '
    '"categories": ["1–3 ключа из списка: funny, cats, dogs, anime, dance, love, cute, '
    'food, animals, reactions, sport, sleep, holiday, memes, movies"]}\n'
    "В queries и en пиши не абстракцию и не длинное предложение, а короткие "
    "фразы, которые реально встречаются в названиях и тегах гифок: "
    "pouting, arms crossed, sleeping, dancing, crying, angry cat, confused meme. "
    "Сначала самый точный вариант (с именем персонажа/франшизы или названием мема), "
    "потом более общие (действие + эмоция, объект + действие). "
    "Название франшизы пиши каноническим английским именем и не подменяй его "
    "похожим по звучанию другим человеком или сериалом. "
    "character заполняй только при уверенном узнавании — не угадывай: "
    "если сомневаешься, оставь пустую строку. "
    "franchise — только если уверен, из какой это серии/игры; "
    "не выдумывай название, при сомнении оставь пустую строку. "
    "В tags — простые слова в начальной форме (кот, спит, злится, аниме), "
    "которые могут встретиться в названии набора стикеров. "
    "Пиши только то, что видно: объекты, действие, эмоцию, обстановку. "
    "Без NSFW, без оценок личности, без имён реальных людей."
)

UNDERSTAND_PROMPT = (
    'Пользователь ищет гифку/стикер: "{text}". Верни JSON: '
    "search — короткий английский поисковый запрос из 1–4 слов, который лучше "
    "всего найдёт нужную гифку: персонаж/франшиза/мем (например "
    "rick and morty, fortnite balls, cat watermelon). Без кавычек и знаков "
    "препинания, не копируй цитату целиком, не выдумывай — только то, что есть "
    "в запросе; "
    "en — короткий английский поисковый запрос; "
    "tags — 3–8 русских ключевых слов; "
    "tags_en — 3–8 английских ключевых слов; "
    "queries — 3–5 коротких английских поисковых запросов по 2–4 слова, "
    "от самого точного к более общим (что видно: персонаж, объект, действие, "
    "эмоция, название мема); "
    "emoji — 1–5 подходящих эмодзи, сначала главный персонаж/объект, "
    "потом детали (одежда, очки, действие, эмоция); "
    "categories — 1–3 ключа из списка "
    "(funny, cats, dogs, anime, dance, love, cute, food, animals, "
    "reactions, sport, sleep, holiday, memes, movies); "
    "character — имя персонажа на английском, только если уверен, иначе пустая "
    "строка; "
    "franchise — название серии/игры/фильма этого персонажа на английском, "
    "только если уверен, иначе пустая строка. "
    "Жёсткие правила: не подменяй название похожим по звучанию другим человеком, "
    "сериалом или фильмом — «Джо джо» это jojo bizarre adventure, а не "
    "joey tribbiani; «Фортнайт» это fortnite, а не «форт». Если не уверен — "
    "оставь короткий перевод слов пользователя, но не придумывай другое имя. "
    "В search и en — каноническое английское название франшизы. "
    'Примеры: "Джо джо" -> search "jojo bizarre adventure"; '
    '"Рик и морти" -> "rick and morty"; "Наруто" -> "naruto"; '
    '"Фортнайт мячики" -> "fortnite balls"; "Гарри Поттер" -> "harry potter"; '
    '"кот на арбузе" -> "cat watermelon". '
    "Без NSFW, без пояснений."
)

#: допустимые категории из ответа understand
UNDERSTAND_CATEGORIES = frozenset({
    "funny", "cats", "dogs", "anime", "dance", "love", "cute", "food",
    "animals", "reactions", "sport", "sleep", "holiday", "memes", "movies",
})

#: кэш понимания запросов в памяти, секунд
UNDERSTAND_CACHE_TTL = 600.0

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _parse_json_object(raw: Any) -> Optional[Dict[str, Any]]:
    """Достаёт JSON-объект из ответа модели (снимает markdown)."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    text = _FENCE_RE.sub("", text).strip()
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _parse_match_choice(raw: Any) -> Optional[int]:
    """Разбор ответа pick_sticker: {"match": N} -> N (0 — ничего не подошло)."""
    data = _parse_json_object(raw)
    if not isinstance(data, dict) or "match" not in data:
        return None
    try:
        return int(data["match"])
    except (TypeError, ValueError):
        return None


def _parse_match_result(raw: Any) -> Optional[tuple]:
    """Разбор ответа пикера: ``{"match": N, "label": "..."}`` -> (N, label).

    ``label`` необязателен (старые ответы/тесты без него дают пустую строку):
    это короткое описание реального содержимого выбранного стикера, которое
    сохраняется в контент-индекс, чтобы следующие запросы находили его без AI.
    """
    data = _parse_json_object(raw)
    if not isinstance(data, dict) or "match" not in data:
        return None
    try:
        choice = int(data["match"])
    except (TypeError, ValueError):
        return None
    label = " ".join(
        str(data.get("label") or data.get("caption") or "").split()
    )[:180]
    return choice, label


def _str_list(raw: Any, limit: int, lower: bool = False) -> List[str]:
    """Список строк из ответа модели без пустых и повторов."""
    out: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            value = str(item or "").strip()
            if lower:
                value = value.lower()
            if value and value not in out:
                out.append(value)
    return out[:limit]


def parse_understanding(raw: Any) -> Optional[Dict[str, Any]]:
    """Разбор ответа understand: базовые поля + необязательные подсказки AI.

    Базовые поля (search/en/tags/emoji/categories) возвращаются всегда, чтобы
    старые ответы и тесты оставались совместимыми. queries/tags_en/character/
    franchise добавляются только при наличии — они расширяют поиск по контенту.
    """
    data = _parse_json_object(raw)
    if data is None:
        return None

    search = str(data.get("search") or "").strip()[:60]
    en = str(data.get("en") or "").strip()
    tags = _str_list(data.get("tags"), 8, lower=True)
    emoji = _str_list(data.get("emoji"), 5)
    categories_raw = _str_list(data.get("categories"), 8, lower=True)
    categories = [c for c in categories_raw if c in UNDERSTAND_CATEGORIES][:3]
    tags_en = _str_list(data.get("tags_en"), 8, lower=True)
    character = str(data.get("character") or "").strip()[:60]
    franchise = str(data.get("franchise") or "").strip()[:80]
    queries: List[str] = []
    for item in _str_list(data.get("queries"), 8):
        value = item.strip()[:60]
        if value and value not in queries:
            queries.append(value)
    queries = queries[:6]

    if (
        not en
        and not tags
        and not emoji
        and not categories
        and not search
        and not tags_en
        and not character
        and not franchise
        and not queries
    ):
        return None
    result = {
        "search": search,
        "en": en,
        "tags": tags,
        "emoji": emoji,
        "categories": categories,
    }
    if tags_en:
        result["tags_en"] = tags_en
    if character:
        result["character"] = character
    if franchise:
        result["franchise"] = franchise
    if queries:
        result["queries"] = queries
    return result


def parse_description(raw: Any) -> Optional[Dict[str, Any]]:
    """Достаёт из ответа модели JSON с описанием. None — если не получилось."""
    data = _parse_json_object(raw)
    if data is None:
        return None

    ru = str(data.get("ru") or "").strip()
    en = str(data.get("en") or "").strip()
    tags_raw = data.get("tags")
    tags: List[str] = []
    if isinstance(tags_raw, list):
        for item in tags_raw:
            value = str(item or "").strip().lower()
            if value and value not in tags:
                tags.append(value)
    tags = tags[:8]
    # необязательные поля: модель могла их не вернуть — просто пустые списки
    emoji = _str_list(data.get("emoji"), 4)
    categories_raw = _str_list(data.get("categories"), 8, lower=True)
    categories = [c for c in categories_raw if c in UNDERSTAND_CATEGORIES][:3]
    # имя персонажа и франшиза: пустая строка, если модель не уверена
    character = str(data.get("character") or "").strip()[:60]
    franchise = str(data.get("franchise") or "").strip()[:80]
    # короткие поисковые фразы для Giphy/Tenor (новый формат; старые ответы без них)
    queries: List[str] = []
    for item in _str_list(data.get("queries"), 8):
        value = item.strip()[:60]
        if value and value not in queries:
            queries.append(value)
    queries = queries[:6]
    tags_en = _str_list(data.get("tags_en"), 8, lower=True)

    if (
        not ru
        and not en
        and not tags
        and not emoji
        and not categories
        and not character
        and not franchise
        and not queries
        and not tags_en
    ):
        return None
    result = {
        "ru": ru,
        "en": en,
        "character": character,
        "franchise": franchise,
        "tags": tags,
        "emoji": emoji,
        "categories": categories,
    }
    if queries:
        result["queries"] = queries
    if tags_en:
        result["tags_en"] = tags_en
    return result


def _clean_models(models: Optional[Sequence[str]]) -> tuple:
    """Имена моделей без пустых строк и повторов, порядок сохраняется."""
    ordered: List[str] = []
    for name in models or ():
        value = str(name or "").strip()
        if value and value not in ordered:
            ordered.append(value)
    return tuple(ordered)


class VisionClient:
    """Тонкая обёртка над Gemini generateContent. Любая ошибка -> None.

    Временные сбои (500/502/503/504, таймаут, сеть) повторяются до len(RETRY_DELAYS)
    раз, затем пробуется следующая модель из ``fallbacks``. 429 (квота) — одна
    попытка на модель, 401/403 — сразу отказ, 404 — подсказка про GEMINI_MODEL.
    """

    def __init__(
        self,
        session: Optional[aiohttp.ClientSession],
        api_key: Optional[str],
        model: str = DEFAULT_MODEL,
        timeout: float = 20.0,
        fallbacks: Optional[Sequence[str]] = None,
    ) -> None:
        self.session = session
        self.api_key = api_key
        self.model = model or DEFAULT_MODEL
        self.timeout = timeout
        self.fallbacks = _clean_models(fallbacks)
        self.bad_key = False
        self.quota_reported = False
        #: кэш understand: нормализованный текст -> (время, результат)
        self.understand_cache: Dict[str, tuple] = {}
        #: короткое описание стикера, который выбрал последний pick_sticker/pick_similar
        self.last_pick_label: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.session)

    @property
    def models(self) -> tuple:
        """Порядок перебора: сначала self.model, затем запасные, без дублей."""
        return _clean_models((self.model, *self.fallbacks))

    def _url(self, model: Optional[str] = None) -> str:
        return f"{API_BASE}/{model or self.model}:generateContent"

    async def describe(
        self, image_bytes: bytes, mime_type: str = "image/jpeg"
    ) -> Optional[Dict[str, Any]]:
        """Описание картинки: {"ru", "en", "character", "franchise", "tags", ...}.

        character, franchise, emoji и categories необязательны: если модель их не
        вернула —
        пустая строка и пустые списки.
        """
        if not self.enabled or not image_bytes:
            return None
        if self.bad_key:
            log.info("Gemini: ключ уже признан невалидным, запросы пропускаются")
            return None

        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": PROMPT},
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(image_bytes).decode("ascii"),
                            }
                        },
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        models = self.models
        for model in models:
            result, stop = await self._describe_with_model(model, payload, headers)
            if result is not None:
                return result
            if stop:
                return None

        log.warning("vision: все модели недоступны (%s)", ", ".join(models))
        return None

    async def pick_sticker(
        self,
        query: str,
        images: Sequence[tuple],
    ) -> Optional[int]:
        """Выбирает индекс (0..N-1) стикера, который реально соответствует запросу.

        Возвращает ``-1``, если ни один стикер не подходит, и ``None`` при ошибке
        или отключённом клиенте.
        """
        self.last_pick_label = ""
        text_query = str(query or "").strip()
        valid = [
            (bytes(data), str(mime or "image/webp"))
            for data, mime in (images or ())
            if data
        ][:4]
        if not self.enabled or not text_query or not valid or self.bad_key:
            return None

        prompt = (
            f'Пользователь ищет стикер по описанию: "{text_query}".\n'
            f"Ниже {len(valid)} картинок-стикеров по порядку (с 1 по {len(valid)}).\n"
            "Внимательно посмотри, что на них нарисовано и какой текст написан.\n"
            "Выбери номер стикера (1..N), который лучше всего подходит под "
            "описание: на нём должны быть нужный персонаж/объект и указанные "
            "в описании детали (одежда, очки, предмет, действие, эмоция, надпись). "
            "Если подходят несколько — выбери самый точный, где совпадает больше "
            "всего деталей.\n"
            "Если в этой партии есть только общий персонаж без важной детали или "
            "действия из описания — верни 0: не выбирай неподходящий стикер только "
            "из-за общего сходства.\n"
            "Верни 0, если ни на одном стикере нет ничего из описания.\n"
            'Ответь строго JSON без пояснений: {"match": 0, "label": ""}\n'
            "label — если выбрал стикер (match>0), коротко по-русски 2–6 слов "
            "опиши, что на нём реально нарисовано или написано; иначе пустая строка."
        )
        parts: List[Dict[str, Any]] = [{"text": prompt}]
        for data, mime in valid:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime,
                        "data": base64.b64encode(data).decode("ascii"),
                    }
                }
            )
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        for model in self.models:
            parsed, stop = await self._generate_with_model(
                model, payload, headers, _parse_match_result
            )
            if parsed is not None:
                choice, label = parsed
                if choice == 0:
                    return -1
                if 1 <= choice <= len(valid):
                    self.last_pick_label = label
                    return choice - 1
                return None
            if stop:
                return None
        return None

    async def pick_similar(
        self,
        reference: bytes,
        reference_mime: str,
        query: str,
        images: Sequence[tuple],
    ) -> Optional[int]:
        """Выбирает стикер, визуально похожий на присланный кадр/фото.

        ``reference`` — байты фото/кадра пользователя, ``images`` — кандидаты
        ``[(bytes, mime), ...]``. Возвращает индекс ``0..N-1``, ``-1`` — ни один
        кандидат реально не похож, ``None`` — ошибка или клиент выключен.
        """
        self.last_pick_label = ""
        valid = [
            (bytes(data), str(mime or "image/webp"))
            for data, mime in (images or ())
            if data
        ][:4]
        if not self.enabled or not reference or not valid or self.bad_key:
            return None

        text_query = " ".join(str(query or "").split())
        prompt = (
            "Первая картинка — то, что прислал пользователь: фото, кадр или стикер.\n"
            f'Описание/запрос: "{text_query}".\n'
            f"Далее {len(valid)} стикеров-кандидатов по порядку (с 1 по {len(valid)}).\n"
            "Сравни реальную картинку каждого кандидата с первой картинкой: "
            "тот же персонаж/животное/объект, похожая поза, эмоция, стиль или надпись.\n"
            "Выбери номер кандидата (1..N) ТОЛЬКО если это тот же самый стикер, "
            "его точный аналог или очень близкий визуальный двойник. "
            "НЕ выбирай просто другое животное или случайный стикер той же эмоции "
            "(например, лису вместо кролика или другого персонажа). "
            "Если ни один кандидат реально не похож — верни 0.\n"
            'Ответь строго JSON без пояснений: {"match": 0, "label": ""}\n'
            "label — если выбрал стикер (match>0), коротко по-русски 2–6 слов "
            "опиши, что на нём нарисовано; иначе пустая строка."
        )
        parts: List[Dict[str, Any]] = [
            {"text": prompt},
            {
                "inline_data": {
                    "mime_type": str(reference_mime or "image/jpeg"),
                    "data": base64.b64encode(bytes(reference)).decode("ascii"),
                }
            },
        ]
        for data, mime in valid:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime,
                        "data": base64.b64encode(data).decode("ascii"),
                    }
                }
            )
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        for model in self.models:
            parsed, stop = await self._generate_with_model(
                model, payload, headers, _parse_match_result
            )
            if parsed is not None:
                choice, label = parsed
                if choice == 0:
                    return -1
                if 1 <= choice <= len(valid):
                    self.last_pick_label = label
                    return choice - 1
                return None
            if stop:
                return None
        return None

    @staticmethod
    def _normalize_query(text: str) -> str:
        return " ".join((text or "").lower().replace("ё", "е").split())

    async def understand(self, text: str) -> Optional[Dict[str, Any]]:
        """Понимание запроса: {"search", "en", "tags", "emoji", "categories"}."""
        key = self._normalize_query(text)
        if not key:
            return None
        cached = self.understand_cache.get(key)
        if cached is not None:
            timestamp, value = cached
            if time.monotonic() - timestamp < UNDERSTAND_CACHE_TTL:
                result = {
                    "search": value.get("search", ""),
                    "en": value.get("en", ""),
                    "tags": list(value.get("tags", [])),
                    "emoji": list(value.get("emoji", [])),
                    "categories": list(value.get("categories", [])),
                }
                for field in ("queries", "tags_en"):
                    items = value.get(field)
                    if isinstance(items, (list, tuple)) and items:
                        result[field] = list(items)
                for field in ("character", "franchise"):
                    text = str(value.get(field) or "")
                    if text:
                        result[field] = text
                return result
            self.understand_cache.pop(key, None)

        if not self.enabled:
            return None
        if self.bad_key:
            log.info("Gemini: ключ уже признан невалидным, запросы пропускаются")
            return None

        prompt = UNDERSTAND_PROMPT.format(text=key)
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        models = self.models
        result: Optional[Dict[str, Any]] = None
        for model in models:
            result, stop = await self._understand_with_model(model, payload, headers)
            if result is not None:
                break
            if stop:
                result = None
                break
        else:
            log.warning("vision: все модели недоступны (%s)", ", ".join(models))

        if result is not None:
            self.understand_cache[key] = (time.monotonic(), result)
        return result

    async def _describe_with_model(
        self, model: str, payload: Dict[str, Any], headers: Dict[str, str]
    ) -> tuple:
        """Запрос к одной модели с повторами. -> (описание|None, стоп?)"""
        return await self._generate_with_model(model, payload, headers, parse_description)

    async def _understand_with_model(
        self, model: str, payload: Dict[str, Any], headers: Dict[str, str]
    ) -> tuple:
        """Запрос понимания текста к одной модели. -> (результат|None, стоп?)"""
        return await self._generate_with_model(model, payload, headers, parse_understanding)

    async def _generate_with_model(
        self,
        model: str,
        payload: Dict[str, Any],
        headers: Dict[str, str],
        parser: Any,
    ) -> tuple:
        """Запрос к одной модели с повторами. -> (результат|None, стоп?)"""
        attempt = 0
        while True:
            attempt += 1
            _status, body, retry, stop = await self._request(model, payload, headers, attempt)
            if body is not None:
                return parser(_extract_text(body)), False
            if stop or not retry:
                return None, stop
            if attempt > len(RETRY_DELAYS):
                return None, False
            await asyncio.sleep(RETRY_DELAYS[attempt - 1])

    async def _request(
        self,
        model: str,
        payload: Dict[str, Any],
        headers: Dict[str, str],
        attempt: int,
    ) -> tuple:
        """Один HTTP-запрос. -> (статус, тело|None, повтор?, стоп?)."""
        body: Any = None
        try:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            async with self.session.post(  # type: ignore[union-attr]
                self._url(model), json=payload, headers=headers, timeout=timeout
            ) as response:
                status = response.status
                if status == 200:
                    try:
                        body = await response.json(content_type=None)
                    except Exception:  # битый JSON: считаем попытку неудачной
                        body = None
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            log.debug("vision: модель %s, статус %s, попытка %d", model, "timeout", attempt)
            return "timeout", None, True, False
        except Exception as exc:  # сеть, DNS, обрыв
            log.debug(
                "vision: модель %s, статус %s, попытка %d", model, type(exc).__name__, attempt
            )
            return type(exc).__name__, None, True, False

        log.debug("vision: модель %s, статус %s, попытка %d", model, status, attempt)

        if status == 200:
            return status, body, False, False
        if status == 429:
            if not self.quota_reported:
                self.quota_reported = True
                log.warning("Gemini: превышена квота (429), AI-поиск временно недоступен")
            return status, None, False, False
        if status in BAD_KEY_STATUSES:
            self.bad_key = True
            log.warning("Gemini: ключ не принят (статус %s). Проверьте GEMINI_API_KEY", status)
            return status, None, False, True
        if status == 400:
            # формат/модель могли не подойти — пробуем запасную модель
            return status, None, False, False
        if status == 404:
            log.warning(
                "Gemini: модель %s недоступна, укажите GEMINI_MODEL "
                "(например gemini-3.5-flash-lite)",
                model,
            )
            return status, None, False, True
        if status in RETRY_STATUSES:
            return status, None, True, False
        return status, None, False, False


def _extract_text(body: Any) -> str:
    """Текст первого ответа модели из структуры generateContent."""
    try:
        candidates = body["candidates"]
        first = candidates[0]
        parts = first["content"]["parts"]
        texts = [str(part.get("text") or "") for part in parts if isinstance(part, dict)]
    except (KeyError, IndexError, TypeError):
        return ""
    return "\n".join(text for text in texts if text)

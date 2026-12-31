"""Контент «Рандомчика»: категории, база гифок и публичные наборы стикеров.

Гифки: прямые публичные URL media.giphy.com (без API-ключа). База собрана из
открытых страниц Giphy, каждый URL проверен HTTP (200 + image/gif).
Сами гифки принадлежат их авторам (Giphy) — подборку легко заменить.

Стикеры: публичные наборы Telegram. Существование каждого подтверждено по
странице https://t.me/addstickers/<имя>, а file_id бот получает через Bot API.
"""

from __future__ import annotations

import bisect
import math
import random
import re
import sys
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import sticker_flags
from content_data import GIFS_BY_CATEGORY, MEDIA_IDS
from gif_extra import GIFS_EXTRA, MP4_EXTRA
from sticker_extra import PACK_TITLES as _EXTRA_PACK_TITLES, PACKS_EXTRA

try:  # сгенерированный каталог: до 1000 паков в каждой категории
    from sticker_catalog import CATALOG_PACKS, CATALOG_TITLES
except ImportError:  # без каталога работаем на старой подборке
    CATALOG_PACKS = {}  # type: ignore[assignment]
    CATALOG_TITLES = {}  # type: ignore[assignment]

try:  # волна расширения 30.12.2026: новые проверенные паки (дополняют категории)
    from sticker_expand import (
        EXPAND_MODERN,
        EXPAND_PACKS,
        EXPAND_TITLES,
    )
except ImportError:  # без волны расширения работаем на прежнем каталоге
    EXPAND_PACKS = {}  # type: ignore[assignment]
    EXPAND_TITLES = {}  # type: ignore[assignment]
    EXPAND_MODERN = frozenset()  # type: ignore[assignment]

try:  # небольшая opt-in подборка «Аниме 18+» (не входит в общие пулы)
    import sticker_nsfw as _sticker_nsfw
except ImportError:
    _sticker_nsfw = None  # type: ignore[assignment]

#: человеческие названия паков: старые подборки + каталог + волна расширения
#: (старые приоритетнее)
PACK_TITLES: Dict[str, str] = dict(_EXTRA_PACK_TITLES)
for _catalog_pack, _catalog_title in CATALOG_TITLES.items():
    PACK_TITLES.setdefault(str(_catalog_pack), str(_catalog_title))
for _expand_pack, _expand_title in (EXPAND_TITLES or {}).items():
    PACK_TITLES.setdefault(str(_expand_pack), str(_expand_title))

try:  # свежие гифки 2025–2026 (модуль появляется отдельно)
    import gif_recent
except ImportError:  # нет данных — работаем только на старой базе
    gif_recent = None  # type: ignore[assignment]

try:  # массовая подборка обычных гифок Giphy 2025–2026 (тоже опциональна)
    import gif_bulk
except Exception:  # файла может не быть или он битый — не падаем
    gif_bulk = None  # type: ignore[assignment]

try:  # свежие гифки по фильмам и сериалам (модуль может появиться позже)
    import gif_movies
except Exception:  # файла может не быть или он битый — не падаем
    gif_movies = None  # type: ignore[assignment]

try:  # гифки 2026 года по трендам/темам (модуль может появиться позже)
    import gif_2026
except Exception:  # файла может не быть или он битый — не падаем
    gif_2026 = None  # type: ignore[assignment]

try:  # волна расширения 30.12.2026: +20k свежих гифок 2025–2026
    import gif_wave2
except Exception:  # файла может не быть или он битый — не падаем
    gif_wave2 = None  # type: ignore[assignment]

try:  # fresh sticker packs (optional local file)
    import sticker_fresh as _sticker_fresh
except ImportError:  # local cache is optional
    _sticker_fresh = None  # type: ignore[assignment]

#: доля выдачи, которую отдаём свежим гифкам (для стикеров свежесть не приоритет)
FRESH_SHARE = 0.85
#: категории, которые не подмешиваются в случайный стикер без темы
#: (мемы из TikTok, фандомы, аниме — просьба пользователя 29.12.2026)
RANDOM_SKIP_CATEGORIES: frozenset = frozenset({"memes", "anime", "movies"})

#: opt-in категория «Аниме 18+»: НЕ входит в CATEGORIES/STICKER_PACKS/all_packs,
#: поэтому не попадает в обычные категории, поиск и инлайн. Доступна только после
#: явного подтверждения 18+ в личке.
NSFW_ANIME_CATEGORY = "anime_nsfw"
NSFW_ANIME_TITLE = "🔞 Аниме 18+ (чуть-чуть)"
ANIME_NSFW_PACKS: Tuple[str, ...] = tuple(
    str(pack)
    for pack in (getattr(_sticker_nsfw, "PACKS", None) or ())
    if str(pack)
)
ANIME_NSFW_TITLES: Dict[str, str] = {
    str(pack): str(title)
    for pack, title in (getattr(_sticker_nsfw, "TITLES", None) or {}).items()
}
ANIME_NSFW_NOTE: str = str(
    getattr(_sticker_nsfw, "NOTE", None)
    or "Небольшая подборка слабо-откровенных аниме-стикеров для взрослых (18+)."
)
#: проверенные вручную file_id opt-in подборки: ((file_id, пак), ...)
ANIME_NSFW_STICKERS: Tuple[Tuple[str, str], ...] = tuple(
    (str(fid), str(pack))
    for fid, pack in (getattr(_sticker_nsfw, "STICKERS", None) or ())
    if str(fid) and str(pack)
)
#: быстрый поиск пака по file_id и множество всех 18+ file_id (для защиты избранного)
ANIME_NSFW_PACK_BY_ID: Dict[str, str] = {
    fid: pack for fid, pack in ANIME_NSFW_STICKERS
}
ANIME_NSFW_IDS: frozenset = frozenset(ANIME_NSFW_PACK_BY_ID)
#: паки-источники 18+ подборки и все отклонённые NSFW-кандидаты: не должны
#: попадать в обычные категории, поиск по именам и инлайн (в т.ч. через PACK_EMOJIS)
NSFW_BLOCKED_PACKS: frozenset = frozenset({
    "tabernaaraa7w7", "sekushiwaifus", "vtuberfx", "sullyoonwaifupack",
    "waifusquad1", "llamawaifupack2", "llamawaifupack4", "llamawaifupack5",
    "hutaowaifu", "hanniwaifupack", "awful_queen2", "aveactress",
    "waifugo", "stablewaifuelaina", "sireiii", "aidenbunny",
    "animalsdkennen", "line_man_maid_notbutler_eng", "pixelanimegirls2",
    "cucknadianmaid", "chinoismywaifu",
    "animecosplaybest", "wocstickers", "merusuccubus",
    "haremwaifus", "ecchiwaifus",
    # Явный/рекламный NSFW, который раньше просочился в чистые категории,
    # случайный стикер, поиск и инлайн (в основном паки-рекламники @hentstick
    # и @stikerytg18, а также adult-lewd наборы).
    "hentcristmas", "hornymanga1881_by_fstikbot", "nezukokamadohentstick",
    "scoobydoohent", "sakuratraining", "animekisslol", "hugpackanime",
    "lovelyhearthent", "demonslayerhent", "medvedhentstick", "fornite18",
    "darkwillowdota", "frieren_c3d76_by_tgemodzibot",
    "stikilubov_by_fstikbot", "loveestikery", "ahegaofaces", "kinglewd",
    "kinglewdanimated", "oppaihearts", "lewdbluebird", "hornyandcutebydoc",
    "stickerhubtg_pack1", "daddyfuckmepleasee", "sexgaylife", "flippyhawk",
    "animesus_by_fstikbot", "vtuber_ahh_by_fstikbot", "chibianime18",
    "hansnaziwaifus", "poppyplaytime18", "sekspaket", "sekstopia",
    "bapaksayang", "hhhhhhhh703",
    # Взрослые/пошлые паки из библиотеки (PACK_EMOJIS) и чистых категорий:
    # не показываем в поиске по именам, инлайне и случайных пулах.
    "aheadlewdcaber_by_fstikbot", "adamcock", "akirathesnepshota",
    "annaraped_by_fstikbot", "baboob_by_fstikbot", "boobibs_day_by_cocopry",
    "heartshapeboob", "horny_han", "hornyshsjsh_by_fstikbot",
    "kerionlewdyshark_by_sozdaistickeribot", "loliconpack",
    "makhentee_by_fstikbot", "maybebabyqyupyloli_by_fstikbot",
    "meaddstickershornyy_by_fstikbot", "miraseks_by_fstikbot",
    "natitties3_by_demybot", "partofhomoseks", "pleaseecchime",
    "pussyautistic", "rapearshamminaii", "rezero_ecchi",
    "sekstickerghost_by_stickersthiefbot", "sonicsslut", "superpedomoon",
    "tittit_by_fstikbot", "trump_pedophile_pig_by_fstikbot",
    "unwilling_purple_booby_by_fstikbot", "wheretocum",
    "whoremembersunghoonpckhehe_by_favorite_stickers_bot",
    "wolfkibakloli", "frogandcockforeveryday", "lynxcummingtons",
}) | frozenset(ANIME_NSFW_PACKS)
#: заблокированные паки не должны светиться и в справочниках: иначе поиск по
#: названию/эмодзи или бонус «современности» могли бы вернуть их в выдачу.
for _blocked in NSFW_BLOCKED_PACKS:
    PACK_TITLES.pop(_blocked, None)
#: смежные категории, которыми расширяем маленький пул, когда все «свои»
#: паки категории уже показаны недавно (чтобы не крутить одни и те же 6-12 паков)
CATEGORY_RELATED: Dict[str, Tuple[str, ...]] = {
    "dance": ("holiday",),
    "cute": ("cats", "dogs", "animals"),
    "sleep": ("cats", "dogs", "animals"),
    "movies": ("anime",),
}
#: слова-запросы про фандомы вообще (не конкретный фандом): отдаём подборку
#: аниме/кино-паков вместо одного случайного пака fandomhex
FANDOM_TOPIC_WORDS: frozenset = frozenset({
    "фандом", "фандомы", "фандомов", "фандома", "фандомам", "фандомах",
    "fandom", "fandoms",
})
#: бонус к счёту пака за «свежесть»/«современность» при равной релевантности
MODERN_BONUS = 0.5

#: свежие наборы стикеров: категория -> имена (пусто, если модуля нет)
PACKS_FRESH: Dict[str, List[str]] = {
    str(category): [str(pack) for pack in packs]
    for category, packs in (getattr(_sticker_fresh, "PACKS_FRESH", None) or {}).items()
}
#: имена всех свежих наборов
_FRESH_NAMES: frozenset = frozenset(
    pack for packs in PACKS_FRESH.values() for pack in packs
)
#: человеческие названия свежих наборов
FRESH_TITLES: Dict[str, str] = {
    str(pack): str(title)
    for pack, title in (getattr(_sticker_fresh, "FRESH_TITLES", None) or {}).items()
    if str(pack) not in NSFW_BLOCKED_PACKS
}
#: свежие наборы с анимированными/видео стикерами
FRESH_MODERN: frozenset = frozenset(
    str(pack) for pack in (getattr(_sticker_fresh, "FRESH_MODERN", None) or ())
)


# --------------------------------------------------------------------------- #
# Категории
# --------------------------------------------------------------------------- #

#: ключ -> название, англ. запрос для Giphy и русские/английские ключевые слова
CATEGORIES: Dict[str, Dict[str, object]] = {
    "funny": {
        "title": "😂 Смешное",
        "en": "funny",
        "keywords": [
            "смешное", "смешно", "смешной", "смешная", "ржач", "ржака", "угар", "юмор",
            "прикол", "приколы", "лол", "фейл", "funny", "lol", "humor", "fail", "laugh",
            "клоун", "клоуны", "клоуна", "клоунский", "цирк", "цирковой", "шут", "шуты",
            "шутка", "шутки",
        ],
    },
    "cats": {
        "title": "🐱 Котики",
        "en": "cats",
        "keywords": [
            "котики", "котик", "кот", "коты", "котэ", "кошка", "кошки", "кошак", "кис",
            "киса", "кисуля", "котенок", "котята", "мурлыка", "мурчать",
            "cat", "cats", "kitten", "kittens", "kitty", "meow",
        ],
    },
    "dogs": {
        "title": "🐶 Собачки",
        "en": "dogs",
        "keywords": [
            "собачки", "собачка", "собака", "собаки", "пес", "псы", "щенок", "щенки",
            "собакен", "корги", "хаски", "dog", "dogs", "puppy", "doggy", "woof", "corgi",
        ],
    },
    "anime": {
        "title": "😎 Аниме",
        "en": "anime",
        "keywords": [
            "аниме", "анимешное", "анимешка", "анимешный", "манга", "тян", "чиби",
            "anime", "manga", "chibi", "otaku",
        ],
    },
    "dance": {
        "title": "💃 Танцы",
        "en": "dance",
        "keywords": [
            "танцы", "танец", "танцевать", "танцую", "пляска", "пляски", "дискотека",
            "dance", "dancing", "disco", "breakdance",
        ],
    },
    "love": {
        "title": "💖 Любовь",
        "en": "love",
        "keywords": [
            "любовь", "любви", "сердечки", "сердечко", "сердце", "влюбленность", "романтика",
            "поцелуй", "обнимашки", "обнять", "love", "heart", "hearts", "kiss", "hug", "romance",
        ],
    },
    "cute": {
        "title": "🥰 Милота",
        "en": "cute",
        "keywords": [
            "милота", "мило", "милый", "милая", "милые", "няшное", "няшно", "няшка", "кавай",
            "умиление", "cute", "kawaii", "sweet", "adorable",
        ],
    },
    "food": {
        "title": "🍕 Еда",
        "en": "food",
        "keywords": [
            "еда", "еды", "еду", "пицца", "кофе", "бургер", "суши", "торт", "десерт",
            "вкусное", "вкусно", "печенье", "шоколад", "мороженое", "чай",
            "food", "pizza", "coffee", "burger", "sushi", "cake", "dessert", "icecream",
        ],
    },
    "animals": {
        "title": "🦊 Животные",
        "en": "animals",
        "keywords": [
            "животные", "животное", "звери", "зверь", "птицы", "птица", "лиса", "лисы",
            "сова", "совы", "медведь", "пингвин", "пингвины", "белка", "енот", "слон",
            "жираф", "кролик", "заяц", "animals", "wild", "birds", "fox", "owl", "bear",
            "penguin", "squirrel", "raccoon",
        ],
    },
    "reactions": {
        "title": "🙌 Реакции",
        "en": "reaction",
        "keywords": [
            "реакции", "реакция", "вау", "воу", "ого", "офигеть", "шок", "удивление",
            "реагирую", "reaction", "wow", "omg", "shock", "mindblown",
            "секрет", "секретик", "секреты", "тайна", "тайны", "таинственно",
        ],
    },
    "sport": {
        "title": "⚽ Спорт",
        "en": "sport",
        "keywords": [
            "спорт", "спортивное", "футбол", "баскетбол", "мяч", "тренировка", "гимнастика",
            "sport", "sports", "football", "soccer", "basketball", "gym",
        ],
    },
    "sleep": {
        "title": "😴 Сон и отдых",
        "en": "sleep",
        "keywords": [
            "сон", "сны", "сонный", "спать", "устал", "устала", "уставший", "отдых",
            "ночь", "лень", "лениво", "sleep", "sleeping", "sleepy", "tired", "rest",
            "night", "lazy",
        ],
    },
    "holiday": {
        "title": "🎉 Праздник",
        "en": "holiday",
        "keywords": [
            "праздник", "праздничное", "новыйгод", "рождество", "деньрождения",
            "вечеринка", "торжество", "holiday", "newyear", "christmas", "xmas",
            "birthday", "party",
        ],
    },
    "memes": {
        "title": "😜 Мемы",
        "en": "memes",
        "keywords": [
            "мемы", "мем", "мемчик", "мемасик", "мемас", "мемно", "meme", "memes", "dank",
            "клоун", "клоуны", "клоуна", "клоунский", "цирк", "цирковой", "шут", "шуты",
            "шутка", "шутки", "прикол", "приколы", "ржака", "ржач", "юмор",
            "текст", "тексты", "надпись", "надписи",
        ],
    },
    "movies": {
        "title": "🎬 Фильмы и сериалы",
        "en": "movies",
        "keywords": [
            "фильм", "фильмы", "фильмов", "фильме", "кино", "киношка", "киношное",
            "сериал", "сериалы", "сериалов", "мультфильм", "мультфильмы", "мультик",
            "мультики", "movie", "movies", "film", "films", "series", "cartoon",
            "cinema", "tvshow", "tv", "герои фильмов", "персонажи фильмов",
        ],
    },
}

#: порядок категорий в меню
CATEGORY_KEYS: List[str] = list(CATEGORIES.keys())

#: «Любое» — без фильтра по категории
ANY_CATEGORY = "any"


class ContentError(RuntimeError):
    """Не удалось подобрать контент."""


@lru_cache(maxsize=None)
def _gif_url(gif_id: str) -> str:
    return f"https://media.giphy.com/media/{gif_id}/giphy.gif"


def _tag_words(tag: str) -> frozenset:
    """Уникальные слова тега (строки интернируются, чтобы не дублировать память)."""
    return frozenset(
        sys.intern(w) for w in str(tag or "").lower().split() if len(w) > 1
    )


def _recent_gif_items() -> Dict[str, List[Tuple[str, str]]]:
    """GIFS_RECENT из gif_recent (пусто, если модуля нет или данные битые)."""
    if gif_recent is None:
        return {}
    data = getattr(gif_recent, "GIFS_RECENT", None) or {}
    recent: Dict[str, List[Tuple[str, str]]] = {}
    for category, items in data.items():
        bucket = recent.setdefault(str(category), [])
        for entry in items or ():
            try:
                gif_id_, tag = entry
            except (TypeError, ValueError):
                continue
            if gif_id_:
                bucket.append((str(gif_id_), str(tag or "")))
    return recent


def _bulk_gif_items() -> Dict[str, List[Tuple[str, str]]]:
    """GIFS_BULK из gif_bulk (пусто, если модуля нет или данные битые)."""
    if gif_bulk is None:
        return {}
    data = getattr(gif_bulk, "GIFS_BULK", None) or {}
    bulk: Dict[str, List[Tuple[str, str]]] = {}
    for category, items in data.items():
        bucket = bulk.setdefault(str(category), [])
        for entry in items or ():
            try:
                gif_id_, tag = entry
            except (TypeError, ValueError):
                continue
            if gif_id_:
                bucket.append((str(gif_id_), str(tag or "")))
    return bulk


def _movie_gif_items() -> Dict[str, List[Tuple[str, str]]]:
    """GIFS_MOVIES из gif_movies (пусто, если модуля нет или данные битые)."""
    if gif_movies is None:
        return {}
    data = getattr(gif_movies, "GIFS_MOVIES", None) or {}
    movies: Dict[str, List[Tuple[str, str]]] = {}
    for category, items in data.items():
        bucket = movies.setdefault(str(category), [])
        for entry in items or ():
            try:
                gif_id_, tag = entry
            except (TypeError, ValueError):
                continue
            if gif_id_:
                bucket.append((str(gif_id_), str(tag or "")))
    return movies


def _movie_ids() -> frozenset:
    """MOVIE_IDS из gif_movies: свежие гифки по фильмам/сериалам."""
    if gif_movies is None:
        return frozenset()
    return frozenset(str(item) for item in (getattr(gif_movies, "MOVIE_IDS", None) or ()))


def _y2026_gif_items() -> Dict[str, List[Tuple[str, str]]]:
    """GIFS_2026 из gif_2026 (пусто, если модуля нет или данные битые)."""
    if gif_2026 is None:
        return {}
    data = getattr(gif_2026, "GIFS_2026", None) or {}
    fresh: Dict[str, List[Tuple[str, str]]] = {}
    for category, items in data.items():
        bucket = fresh.setdefault(str(category), [])
        for entry in items or ():
            try:
                gif_id_, tag = entry
            except (TypeError, ValueError):
                continue
            if gif_id_:
                bucket.append((str(gif_id_), str(tag or "")))
    return fresh


def _y2026_ids() -> frozenset:
    """IDS_2026 из gif_2026: гифки 2026 года."""
    if gif_2026 is None:
        return frozenset()
    return frozenset(str(item) for item in (getattr(gif_2026, "IDS_2026", None) or ()))


def _wave2_gif_items() -> Dict[str, List[Tuple[str, str]]]:
    """GIFS_WAVE2 из gif_wave2 (пусто, если модуля нет или данные битые)."""
    if gif_wave2 is None:
        return {}
    data = getattr(gif_wave2, "GIFS_WAVE2", None) or {}
    wave: Dict[str, List[Tuple[str, str]]] = {}
    for category, items in data.items():
        bucket = wave.setdefault(str(category), [])
        for entry in items or ():
            try:
                gif_id_, tag = entry
            except (TypeError, ValueError):
                continue
            if gif_id_:
                bucket.append((str(gif_id_), str(tag or "")))
    return wave


def _wave2_ids() -> frozenset:
    """IDS_WAVE2 из gif_wave2: свежие гифки волны расширения."""
    if gif_wave2 is None:
        return frozenset()
    return frozenset(
        str(item) for item in (getattr(gif_wave2, "WAVE2_IDS", None) or ())
    )


def _bulk_ids() -> frozenset:
    """BULK_IDS из gif_bulk: массовая подборка (пусто, если модуля нет)."""
    if gif_bulk is None:
        return frozenset()
    return frozenset(str(item) for item in (getattr(gif_bulk, "BULK_IDS", None) or ()))


def _recent_ids() -> frozenset:
    """Свежие id: gif_recent + gif_bulk + gif_movies + gif_2026 + gif_wave2."""
    ids: Set[str] = set()
    if gif_recent is not None:
        ids |= {
            str(item) for item in (getattr(gif_recent, "RECENT_IDS", None) or ())
        }
    ids |= _bulk_ids()
    ids |= _movie_ids()
    ids |= _y2026_ids()
    ids |= _wave2_ids()
    return frozenset(ids)


def _recent_media_ids() -> frozenset:
    """MP4_RECENT из gif_recent: свежие гифки с проверенным mp4 (пусто без модуля)."""
    if gif_recent is None:
        return frozenset()
    return frozenset(
        str(item) for item in (getattr(gif_recent, "MP4_RECENT", None) or ())
    )


def _merge_gif_base() -> Dict[str, List[Tuple[str, str]]]:
    """Свежие гифки + content_data.GIFS_BY_CATEGORY + gif_extra + gif_bulk.

    Свежие идут первыми в своей категории, дубли по id отбрасываются. Старая база
    после них сохраняет свой порядок и все свои гифки. ``gif_bulk`` — массовая
    подборка обычных гифок 2025–2026, подмешивается последней.
    """
    merged: Dict[str, List[Tuple[str, str]]] = {
        category: [] for category in GIFS_BY_CATEGORY
    }
    seen: Set[str] = set()
    for base in (
        _wave2_gif_items(),
        _y2026_gif_items(),
        _recent_gif_items(),
        _movie_gif_items(),
        GIFS_BY_CATEGORY,
        GIFS_EXTRA,
        _bulk_gif_items(),
    ):
        for category, items in base.items():
            bucket = merged.setdefault(category, [])
            for gif_id_, tag in items:
                if gif_id_ in seen:
                    continue
                seen.add(gif_id_)
                bucket.append((gif_id_, tag))
    return merged


#: полная база гифок: id + теги (старая подборка + gif_extra + gif_bulk)
GIF_BASE: Dict[str, List[Tuple[str, str]]] = _merge_gif_base()

#: id гифок, для которых проверены mp4/thumbnail
ALL_MEDIA_IDS: frozenset = (
    frozenset(MEDIA_IDS)
    | frozenset(MP4_EXTRA)
    | _recent_media_ids()
    | _bulk_ids()
    | _movie_ids()
    | _y2026_ids()
    | _wave2_ids()
)

#: Категория -> список прямых URL гифок
GIFS: Dict[str, List[str]] = {
    category: [_gif_url(gif_id) for gif_id, _tag in items]
    for category, items in GIF_BASE.items()
}

#: URL -> категория
GIF_CATEGORY: Dict[str, str] = {
    _gif_url(gif_id): category
    for category, items in GIF_BASE.items()
    for gif_id, _tag in items
}

#: слова-теги гифок, по которым гифка считается «киношной» (для категории movies)
MOVIE_TAG_KEYWORDS = frozenset({
    "movie", "movies", "film", "films", "series", "cinema", "cartoon", "cartoons",
    "harry", "potter", "hogwarts", "hermione", "dumbledore", "voldemort",
    "marvel", "avengers", "avenger", "spiderman", "spidey", "spider", "batman",
    "superman", "disney", "pixar", "simpsons", "simpson", "rick", "morty",
    "stranger", "wednesday", "squid", "thrones", "breaking", "star", "wars",
    "trek", "hobbit", "gandalf", "yoda", "vader", "skywalker", "jedi", "sith",
    "matrix", "terminator", "jurassic", "titanic", "pirates", "pirate", "shrek",
    "minions", "minion", "joker", "deadpool", "wolverine", "ironman", "hulk",
    "thor", "loki", "aquaman", "flash", "godzilla", "sonic", "mario", "pokemon",
    "naruto", "goku", "frozen", "elsa", "moana", "mermaid", "aladdin", "tarzan",
    "hercules", "mulan", "zootopia", "encanto", "coco", "ratatouille", "dumbo",
    "bambi", "pinocchio", "rapunzel", "tangled", "toystory", "nemo", "dory",
    "simba", "mickey", "minnie", "donald", "goofy", "winnie", "pooh", "tigger",
    "olaf", "mandalorian", "venom", "transformers", "optimus", "bumblebee",
    "barbie", "oppenheimer", "avatar", "dune", "walking", "sherlock", "witcher",
    "twilight", "hunger",
})

_MOVIE_WORD_RE = re.compile(r"[a-z0-9]+")


def _is_movie_tag(tag: str) -> bool:
    """Есть ли в теге гифки кино-слово (movie/film/франшиза и т.п.)."""
    words = _MOVIE_WORD_RE.findall(str(tag or "").lower())
    return any(word in MOVIE_TAG_KEYWORDS for word in words)


def _movie_gif_urls() -> List[str]:
    """Гифки категории movies: gif_movies + киношные гифки из других категорий."""
    known: Set[str] = set(GIFS.get("movies", []))
    out: List[str] = list(GIFS.get("movies", []))
    for category, items in GIF_BASE.items():
        if category == "movies":
            continue
        for gif_id_, tag in items:
            if not _is_movie_tag(tag):
                continue
            url = _gif_url(gif_id_)
            if url in known:
                continue
            known.add(url)
            out.append(url)
    return out


if "movies" in CATEGORIES:
    # категория movies собирает и киношные гифки из остальных категорий
    GIFS["movies"] = _movie_gif_urls()


class _RecentTags(Mapping):
    """Ленивый словарь URL -> слова тега для свежих гифок.

    В рантайме бота RECENT_TAGS не используется (только тесты/совместимость),
    поэтому не выделяем десятки мегабайт на frozenset для каждой свежей гифки
    при старте — словарь строится по первому обращению.
    """

    def __init__(self, urls: frozenset) -> None:
        self._urls = urls
        self._data: Optional[Dict[str, frozenset]] = None

    def _build(self) -> Dict[str, frozenset]:
        if self._data is None:
            data: Dict[str, frozenset] = {}
            if self._urls:
                for items in GIF_BASE.values():
                    for gif_id_, tag in items:
                        url = _gif_url(gif_id_)
                        if url in self._urls:
                            data[url] = _tag_words(tag)
            self._data = data
        return self._data

    def __getitem__(self, key: str) -> frozenset:
        return self._build()[key]

    def __iter__(self):
        return iter(self._build())

    def __len__(self) -> int:
        return len(self._build())

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return dict(self.items()) == dict(other.items())
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]


def _fresh_views() -> Tuple[frozenset, Dict[str, List[str]], Mapping]:
    """FRESH_GIFS, RECENT_CATEGORIES и (ленивый) RECENT_TAGS."""
    ids = _recent_ids()
    urls: set = set()
    categories: Dict[str, List[str]] = {}
    if not ids:
        return frozenset(), categories, _RecentTags(frozenset())
    for category, items in GIF_BASE.items():
        bucket: List[str] = []
        for gif_id_, _tag in items:
            if gif_id_ not in ids:
                continue
            url = _gif_url(gif_id_)
            bucket.append(url)
            urls.add(url)
        if bucket:
            categories[category] = bucket
    movies = GIFS.get("movies") or []
    if movies:
        # в свежие movies попадают и свежие киношные гифки других категорий
        movie_fresh = [url for url in movies if url in urls]
        if movie_fresh:
            categories["movies"] = movie_fresh
    fresh_urls = frozenset(urls)
    return fresh_urls, categories, _RecentTags(fresh_urls)


#: URL свежих гифок (2025–2026): gif_recent + gif_bulk. Пусто, если обоих нет.
FRESH_GIFS: frozenset
FRESH_GIFS, RECENT_CATEGORIES, RECENT_TAGS = _fresh_views()


def __getattr__(name: str):
    """Ленивые тяжёлые справочники (GIF_TAGS) — только для тестов/совместимости."""
    if name == "GIF_TAGS":
        value = {
            _gif_url(gif_id): _tag_words(tag)
            for items in GIF_BASE.values()
            for gif_id, tag in items
        }
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

#: современные наборы стикеров (анимированные/видео, 2019+) — старая база, свежие и волна
MODERN_PACKS: frozenset = (
    sticker_flags.MODERN_PACKS | FRESH_MODERN | EXPAND_MODERN
) - NSFW_BLOCKED_PACKS


# --------------------------------------------------------------------------- #
# Стикеры (публичные наборы Telegram)
# --------------------------------------------------------------------------- #

#: Категория -> имена паков (короткие имена из t.me/addstickers/<имя>)
_PACKS_BASE: Dict[str, List[str]] = {
    "cats": ["CatLovers", "CatsPack", "CatStickers", "CuteCats", "MeowPack", "CatCute",
             "CatFun", "CuteKittens"],
    "dogs": ["DogsPack", "PuppyPack", "Corgi", "Shiba", "DogPack", "CuteDogs", "PuppyLove",
             "DoggoPack"],
    "funny": ["FunnyAnimals", "Memes", "MemePack", "LolPack", "HumorPack", "FailPack",
              "FunnyMoments"],
    "memes": ["MemeStickers", "FunnyMeme", "RoflPack", "MemePack"],
    "anime": ["AnimePack", "AnimeLove", "MangaPack", "ChibiPack", "AnimeStickers",
              "AnimeKawaii", "OtakuPack", "AnimeFun"],
    "dance": ["Dance", "DiscoPack", "DancingPack", "Breakdance"],
    "love": ["Hearts", "Kisses", "LovePack", "LoveStickers", "SweetPack", "HeartPack",
             "HugsPack", "HugPack"],
    "cute": ["KawaiiPack", "CuteStickers", "FluffyPack"],
    "food": ["FoodPack", "CoffeePack", "BurgerPack", "IceCream", "SushiPack", "DonutPack",
             "TeaPack", "CakePack"],
    "animals": ["AnimalsPack", "Animals", "FoxesPack", "PenguinPack", "BearPack", "OwlPack",
                "SlothPack", "SealPack", "RaccoonPack", "SquirrelPack", "DuckPack"],
    "reactions": ["ReactionsPack", "WowPack", "ThanksPack", "ByePack", "HiPack"],
    "sport": ["FootballPack", "SoccerPack", "SportStickers", "Sport"],
    "sleep": ["SleepPack", "SleepyPack", "Sleep"],
    "holiday": ["NewYearPack", "ChristmasPack", "BirthdayPack", "PartyPack", "XmasPack"],
}


#: подслова/франшизы, по которым набор стикеров попадает в категорию movies
MOVIE_PACK_SUBSTRINGS = (
    "harry", "potter", "hogwarts", "marvel", "avenger", "spider", "batman",
    "superman", "disney", "pixar", "simpson", "rickandmorty", "morty",
    "stranger", "wednesday", "squidgame", "thrones", "breakingbad", "starwars",
    "hobbit", "gandalf", "yoda", "vader", "matrix", "terminator", "jurassic",
    "titanic", "pirate", "shrek", "minion", "joker", "witcher", "twilight",
    "hunger", "naruto", "deadpool", "wolverine", "ironman", "hulk", "thor",
    "loki", "aquaman", "godzilla", "sonic", "mario", "pokemon", "zelda",
    "mandalorian", "venom", "transformer", "optimus", "bumblebee", "barbie",
    "oppenheimer", "avatar", "dune", "sherlock", "fellowship", "middleearth",
    "lotr", "walkingdead", "gameofthrones", "suicide", "justiceleague", "xmen",
    "fantastic", "ghostbuster", "indiana", "jamesbond", "rocky", "rambo",
    "robocop", "alien", "predator", "backtothe", "karate", "toy", "story",
)
#: короткие кино-слова: ищем только целым словом, чтобы не ловить «прикол»
MOVIE_PACK_SHORT_RE = re.compile(r"(?<![a-z0-9])(got|hp)(?![a-z0-9])", re.IGNORECASE)
#: русские кино-слова в названиях наборов (подстроки)
MOVIE_PACK_RU = (
    "гарри", "поттер", "марвел", "мстител", "человек-паук", "человек паук",
    "человекпаук", "бэтмен", "бетмен", "супермен", "дисней", "пиксар",
    "симпсон", "ведьмак", "джокер", "матриц", "терминатор", "титаник",
    "пират", "шрек", "миньон", "звездн", "фильм", "кино", "сериал",
    "мультфильм", "мультик", "сумерк", "голодн", "морти", "наруто",
)
_MOVIE_PACK_RE = re.compile(
    "|".join(re.escape(key) for key in (*MOVIE_PACK_SUBSTRINGS, *MOVIE_PACK_RU)),
    re.IGNORECASE,
)


def _is_movie_pack(pack: str) -> bool:
    """Набор про фильм/сериал: по имени пака или его человеческому названию."""
    titles = [PACK_TITLES.get(pack, ""), FRESH_TITLES.get(pack, "")]
    haystack = " ".join([str(pack or ""), *(str(title or "") for title in titles)])
    if _MOVIE_PACK_RE.search(haystack):
        return True
    return bool(MOVIE_PACK_SHORT_RE.search(haystack))


def _merge_sticker_packs() -> Dict[str, List[str]]:
    """STICKER_PACKS-база + sticker_extra.PACKS_EXTRA + свежие PACKS_FRESH.

    Старые наборы идут первыми (их порядок сохраняется), свежие добавляются
    в конец категории; дубли по имени внутри категории отбрасываются.
    В категорию movies попадают ещё и киношные наборы из остальных категорий.
    """
    merged: Dict[str, List[str]] = {
        category: [
            pack for pack in packs if str(pack) not in NSFW_BLOCKED_PACKS
        ]
        for category, packs in _PACKS_BASE.items()
    }
    for base in (PACKS_EXTRA, PACKS_FRESH, CATALOG_PACKS, EXPAND_PACKS):
        for category, packs in base.items():
            bucket = merged.setdefault(category, [])
            known: Set[str] = set(bucket)
            for pack in packs:
                if str(pack) in NSFW_BLOCKED_PACKS:
                    continue
                if pack in known:
                    continue
                known.add(pack)
                bucket.append(pack)
    if "movies" in CATEGORIES and len(merged.get("movies", ())) < 1000:
        movie_bucket = merged.setdefault("movies", [])
        known_movies: Set[str] = set(movie_bucket)
        for category in CATEGORY_KEYS:
            if category == "movies" or len(movie_bucket) >= 1000:
                continue
            for pack in merged.get(category, []):
                if len(movie_bucket) >= 1000:
                    break
                if pack in known_movies:
                    continue
                if not _is_movie_pack(pack):
                    continue
                known_movies.add(pack)
                movie_bucket.append(pack)
    return merged


#: полный список паков: старая подборка + проверенные наборы из sticker_extra
#: и свежие наборы из sticker_fresh
STICKER_PACKS: Dict[str, List[str]] = _merge_sticker_packs()


# --------------------------------------------------------------------------- #
# Вспомогательные функции
# --------------------------------------------------------------------------- #


def normalize_category(category: Optional[str]) -> Optional[str]:
    """Ключ категории или None, если выбрано «любое»/неизвестное."""
    if not category or category == ANY_CATEGORY:
        return None
    return category if category in CATEGORIES else None


def category_title(category: Optional[str]) -> str:
    if category == NSFW_ANIME_CATEGORY:
        return NSFW_ANIME_TITLE
    key = normalize_category(category)
    if key is None:
        return "🎲 Любое"
    return str(CATEGORIES[key]["title"])


def giphy_tag(category: Optional[str]) -> Optional[str]:
    """Английский тег для Giphy Random API (None — совсем случайная гифка)."""
    key = normalize_category(category)
    if key is None:
        return None
    return str(CATEGORIES[key]["en"])


def all_gifs() -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for key in CATEGORY_KEYS:
        for url in GIFS.get(key, []):
            if url in seen:
                continue
            seen.add(url)
            out.append(url)
    return out


def gifs_for(category: Optional[str]) -> List[str]:
    """Гифки категории; если пусто — весь список (тихий фолбэк)."""
    key = normalize_category(category)
    urls = list(GIFS.get(key, [])) if key else []
    if not urls:
        urls = all_gifs()
    return urls


def fresh_urls(category: Optional[str] = None) -> List[str]:
    """URL свежих гифок: по категории или все (пусто, если свежих нет)."""
    key = normalize_category(category)
    if key is not None:
        return list(RECENT_CATEGORIES.get(key, []))
    out: List[str] = []
    for category_key in CATEGORY_KEYS:
        out.extend(RECENT_CATEGORIES.get(category_key, []))
    for category_key, urls in RECENT_CATEGORIES.items():
        if category_key not in CATEGORIES:
            out.extend(urls)
    return out


def _fresh_in(urls: Iterable[str]) -> List[str]:
    """Только свежие гифки из списка (порядок сохраняется)."""
    if not FRESH_GIFS:
        return []
    return [url for url in urls if url in FRESH_GIFS]


def all_packs() -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for key in CATEGORY_KEYS:
        for pack in STICKER_PACKS.get(key, []):
            if pack in seen:
                continue
            seen.add(pack)
            out.append(pack)
    return out


#: исходная функция all_packs: если её подменили (тесты/кастом), поиск по
#: именам не подмешивает остальную библиотеку PACK_EMOJIS — уважает подмену.
_ORIGINAL_ALL_PACKS = all_packs

#: кэш «вселенной» поисковых паков: подборка + ключи PACK_EMOJIS
_SEARCHABLE_SIG: Any = None
_SEARCHABLE_TUPLE: Tuple[str, ...] = ()
_SEARCHABLE_FOLDED: Tuple[Tuple[str, str], ...] = ()


def _searchable_cached() -> Tuple[Tuple[str, ...], Tuple[Tuple[str, str], ...]]:
    """(паки, [(пак, имя в нижнем регистре), ...]) — кэш по источникам."""
    global _SEARCHABLE_SIG, _SEARCHABLE_TUPLE, _SEARCHABLE_FOLDED
    curated = tuple(all_packs())
    emojis = PACK_EMOJIS
    use_library = all_packs is _ORIGINAL_ALL_PACKS
    sig = (curated, (id(emojis), len(emojis)) if use_library else None)
    if sig == _SEARCHABLE_SIG:
        return _SEARCHABLE_TUPLE, _SEARCHABLE_FOLDED
    items = list(dict.fromkeys(curated))
    if use_library:
        seen = set(items)
        for pack in emojis.keys():
            if isinstance(pack, str) and pack and pack not in seen:
                seen.add(pack)
                items.append(pack)
    _SEARCHABLE_SIG = sig
    _SEARCHABLE_TUPLE = tuple(items)
    _SEARCHABLE_FOLDED = tuple((pack, _fold_text(pack)) for pack in items)
    return _SEARCHABLE_TUPLE, _SEARCHABLE_FOLDED


def searchable_packs() -> List[str]:
    """Все паки для поиска по имени: подборка + библиотека PACK_EMOJIS.

    ``PACK_EMOJIS`` содержит 20+ тысяч реальных публичных наборов; фандомные,
    игровые и мемные паки часто есть только там (например FNAF). Если
    ``all_packs`` подменён в тестах/кастомно — используем только его.
    """
    return list(_searchable_cached()[0])


def modern_packs() -> Tuple[str, ...]:
    """Современные (анимированные/видео) наборы, которые реально есть в базе."""
    return tuple(pack for pack in all_packs() if pack in MODERN_PACKS)


def is_modern_pack(name: str) -> bool:
    """Современный ли набор стикеров."""
    return name in MODERN_PACKS


def is_fresh_pack(name: str) -> bool:
    """Свежий ли набор (из sticker_fresh: собран в Telegram-каналах 2025–2026)."""
    return bool(_FRESH_NAMES) and (name in FRESH_MODERN or name in _FRESH_NAMES)


def fresh_packs() -> Tuple[str, ...]:
    """Свежие наборы, которые реально есть в базе (свежие-современные первыми).

    Если FRESH_MODERN пуст — берём все наборы из PACKS_FRESH, что есть в базе.
    """
    known = all_packs()
    modern_fresh = tuple(pack for pack in known if pack in FRESH_MODERN)
    if modern_fresh:
        return modern_fresh
    return tuple(pack for pack in known if pack in _FRESH_NAMES)


def is_random_friendly(pack: str) -> bool:
    """Годится ли набор для случайного стикера (без темы).

    Случайная выдача не должна состоять из свежих «мемных» наборов из
    TikTok/фандомов/аниме и автоподборок стикер-ботов (``*_by_*``): их много,
    они однотипные и надоедают. Для поиска по теме и явно выбранной категории
    такие наборы по-прежнему доступны.
    """
    name = str(pack or "")
    if not name:
        return False
    if name in FRESH_MODERN or name in _FRESH_NAMES or is_fresh_pack(name):
        return False
    if "_by_" in name.lower():
        return False
    if any(
        category in RANDOM_SKIP_CATEGORIES
        for category in _pack_categories_index().get(name, ())
    ):
        return False
    return True


def random_packs() -> List[str]:
    """Чистый пул наборов для случайного стикера: разные категории, без мем-харвеста."""
    pool = [pack for pack in all_packs() if is_random_friendly(pack)]
    if pool:
        return pool
    return all_packs()


def random_pack_pool(rng: Optional[random.Random] = None) -> List[str]:
    """Паки для случайного выбора: проверенная база без «мем-харвеста».

    Раньше приоритет отдавался свежим наборам (FRESH_PACK_SHARE) и современным
    (MODERN_PACK_SHARE), из-за чего случайный стикер почти всегда был из
    однотипных свежих TikTok/фандомных паков. Теперь пул — все «чистые» наборы
    (см. ``is_random_friendly``): свежие харвест-паки, категории мемов/аниме/
    фандомов и автопаки ``*_by_*`` в случайную выдачу не попадают.
    """
    return random_packs()


def packs_for(category: Optional[str]) -> List[str]:
    # opt-in 18+ отдаётся только курированными file_id (ANIME_NSFW_STICKERS),
    # целиком паки-источники через общие функции категорий не выдаём.
    if category == NSFW_ANIME_CATEGORY:
        return []
    key = normalize_category(category)
    if key is None:
        return []
    return list(STICKER_PACKS.get(key, []))


def category_random_pool(category: Optional[str], extended: bool = False) -> List[str]:
    """Паки для случайного стикера в выбранной категории.

    Без ``extended`` — «свои» паки категории; для обычных категорий только
    чистые (без свежих мем-харвестов и ``*_by_*``), а для мемов/аниме/кино —
    вся категория. С ``extended`` добавляем не-чистые паки этой же категории
    и смежные категории (см. ``CATEGORY_RELATED``): это спасает маленькие
    категории вроде «Танцев»/«Милоты»/«Сна»/«Фильмов» от повтора одних и тех
    же 6-12 паков. Для opt-in ``anime_nsfw`` — только его небольшой пул.
    """
    if category == NSFW_ANIME_CATEGORY:
        return []
    key = normalize_category(category)
    if key is None:
        return []
    own = list(packs_for(key))
    if key in RANDOM_SKIP_CATEGORIES:
        base = list(own)
    else:
        base = [pack for pack in own if is_random_friendly(pack)]
        if not base:
            base = list(own)
    if not extended:
        return base
    pool = list(dict.fromkeys(base))
    for pack in own:
        if pack not in pool:
            pool.append(pack)
    for related in CATEGORY_RELATED.get(key, ()):
        for pack in category_random_pool(related):
            if pack not in pool:
                pool.append(pack)
    return pool


def category_for_topic_tokens(tokens: Sequence[str]) -> Optional[str]:
    """Ключ категории, если запрос — одно слово-категория («фильмы», «котики»).

    Нужно, чтобы «стикер фильмы» отдавал всю категорию фильмов и ротировал
    паки, а не 8 паков с ``movie`` в названии; для нескольких слов или
    описания («кот в очках») возвращает None.
    """
    cleaned = [
        str(token or "").strip().lower().replace("ё", "е")
        for token in tokens or ()
        if str(token or "").strip()
    ]
    if len(cleaned) != 1:
        return None
    hits = categories_for_tokens(cleaned)
    if len(hits) == 1:
        return hits[0]
    return None


def is_fandom_query(tokens: Sequence[str]) -> bool:
    """Запрос про фандомы вообще («фандомы», «fandoms»), не про конкретный."""
    cleaned = [
        str(token or "").strip().lower().replace("ё", "е")
        for token in tokens or ()
        if str(token or "").strip()
    ]
    return len(cleaned) == 1 and cleaned[0] in FANDOM_TOPIC_WORDS


def fandom_packs() -> List[str]:
    """Пул для запроса «фандомы»: аниме и кино/сериалы, без повторов."""
    pool: List[str] = []
    for key in ("anime", "movies"):
        for pack in packs_for(key):
            if pack not in pool:
                pool.append(pack)
    return pool


_CATEGORY_INDEX_SIG: Tuple[int, ...] = ()
_CATEGORY_INDEX: Dict[str, Tuple[str, ...]] = {}


def _pack_categories_index() -> Dict[str, Tuple[str, ...]]:
    """pack -> все категории, где он есть (для честного clean-пула)."""
    global _CATEGORY_INDEX_SIG, _CATEGORY_INDEX
    signature = tuple(
        len(STICKER_PACKS.get(key, ())) for key in CATEGORY_KEYS
    )
    if signature == _CATEGORY_INDEX_SIG and _CATEGORY_INDEX:
        return _CATEGORY_INDEX
    mapping: Dict[str, List[str]] = {}
    for key in CATEGORY_KEYS:
        for pack in STICKER_PACKS.get(key, []):
            bucket = mapping.get(pack)
            if bucket is None:
                mapping[pack] = [key]
            elif key not in bucket:
                bucket.append(key)
    _CATEGORY_INDEX_SIG = signature
    _CATEGORY_INDEX = {pack: tuple(cats) for pack, cats in mapping.items()}
    return _CATEGORY_INDEX


_CATEGORY_MAP_SIG: Tuple[int, ...] = ()
_CATEGORY_MAP: Dict[str, str] = {}


def _pack_categories_map() -> Dict[str, str]:
    """pack -> category; пересобирается, если категории подменили (тесты)."""
    global _CATEGORY_MAP_SIG, _CATEGORY_MAP
    signature = tuple(
        len(STICKER_PACKS.get(key, ())) for key in CATEGORY_KEYS
    )
    if signature == _CATEGORY_MAP_SIG and _CATEGORY_MAP:
        return _CATEGORY_MAP
    mapping: Dict[str, str] = {}
    for key in CATEGORY_KEYS:
        for pack in STICKER_PACKS.get(key, []):
            mapping.setdefault(pack, key)
    _CATEGORY_MAP_SIG = signature
    _CATEGORY_MAP = mapping
    return mapping


def pack_category(pack: str) -> Optional[str]:
    return _pack_categories_map().get(pack)


def _words(text: str) -> List[str]:
    """Слова текста через search.tokenize (импорт ленивый — нет цикла)."""
    from search import tokenize

    return tokenize(text)


@lru_cache(maxsize=None)
def _pack_words_for(
    pack: str, pack_title: str = "", fresh_title: str = ""
) -> frozenset:
    """Слова имени пака + слова человеческого названия (кэш по названиям)."""
    words = {w for w in _words(pack) if len(w) > 1}
    for title in (pack_title, fresh_title):
        if title:
            words |= {w for w in _words(title) if len(w) > 1}
    return frozenset(words)


def _pack_words_cached(pack: str) -> frozenset:
    return _pack_words_for(
        pack,
        str(PACK_TITLES.get(pack, "") or ""),
        str(FRESH_TITLES.get(pack, "") or ""),
    )


def pack_words(pack: str) -> Set[str]:
    """Набор слов для поиска: имя пака + название из PACK_TITLES/FRESH_TITLES."""
    return set(_pack_words_cached(pack))


def pack_keywords(pack: str) -> Set[str]:
    """Ключевые слова пака: имя, человеческое название и слова категории."""
    words = pack_words(pack)
    category = pack_category(pack)
    if category:
        words |= set(CATEGORIES[category]["keywords"])  # type: ignore[arg-type]
    return words


def pack_order(category: Optional[str], rng: Optional[random.Random] = None) -> List[str]:
    """Порядок опроса паков: сначала категория, затем все остальные."""
    rng = rng or random
    primary = packs_for(category)
    rest = [p for p in all_packs() if p not in primary]
    rng.shuffle(primary)
    rng.shuffle(rest)
    return primary + rest


def pick_gif(
    category: Optional[str] = None,
    last: Optional[str] = None,
    rng: Optional[random.Random] = None,
    exclude: Iterable[str] = (),
) -> str:
    """Случайная гифка с учётом категории, без последней и недавних.

    Если в пуле есть свежие гифки, с вероятностью FRESH_SHARE берём из них —
    старое остаётся запасом (и используется, когда свежих нет или они в exclude).
    """
    rng = rng or random
    pool = gifs_for(category)
    if not pool:
        raise ContentError("Нет доступных гифок")
    banned = {url for url in exclude if url}
    if last:
        banned.add(last)
    fresh = [url for url in pool if url not in banned]
    if not fresh:
        # история исчерпала пул — начинаем заново
        fresh = [url for url in pool if url != last] or list(pool)
    fresh_only = _fresh_in(fresh)
    if fresh_only and rng.random() < FRESH_SHARE:
        return rng.choice(fresh_only)
    return rng.choice(fresh)


def pick_from(
    items: Iterable[str],
    last: Optional[str] = None,
    rng: Optional[random.Random] = None,
) -> str:
    """Случайный элемент без повтора последнего (если вариантов больше одного)."""
    rng = rng or random
    pool = list(items)
    if not pool:
        raise ContentError("Пустой список вариантов")
    if last and len(pool) > 1:
        pool = [item for item in pool if item != last] or pool
    return rng.choice(pool)


# --------------------------------------------------------------------------- #
# Медиа-варианты гифки (для инлайн-режима)
# --------------------------------------------------------------------------- #

_GIPHY_MEDIA_BASE = "https://media.giphy.com/media/"


def gif_id(url: str) -> str:
    """ID гифки из ссылки media.giphy.com/media/<id>/giphy.gif."""
    parts = str(url).rstrip("/").split("/")
    return parts[-2] if len(parts) >= 2 else ""


def media_for(url: str) -> Dict[str, Optional[str]]:
    """Варианты медиа для гифки.

    Возвращает: gif, mp4, thumb_gif (200w.gif), thumb_mp4 (200w.mp4) и thumb —
    лучший thumbnail для GIF-результата. mp4/thumbnail отдаются только для id,
    у которых они реально проверены (content_data.MEDIA_IDS); иначе — только GIF.
    """
    identifier = gif_id(url)
    base = f"{_GIPHY_MEDIA_BASE}{identifier}"
    ready = identifier in ALL_MEDIA_IDS
    thumb_gif = f"{base}/200w.gif" if ready else None
    return {
        "gif": url,
        "mp4": f"{base}/giphy.mp4" if ready else None,
        "thumb_gif": thumb_gif,
        "thumb_mp4": f"{base}/200w.mp4" if ready else None,
        "thumb": thumb_gif or url,
    }


# --------------------------------------------------------------------------- #
# Поиск по локальной базе (для свободного текста)
# --------------------------------------------------------------------------- #


_SUFFIXES = (
    "ами", "ями", "иями", "ов", "ев", "ей", "ой", "ый", "ая", "ые", "ие", "ах", "ях",
    "ам", "ям", "ом", "ем", "ий", "ую", "юю", "ов", "ешь", "ишь", "ать", "ять", "ить",
    "ться", "тся", "ing", "ies", "es", "s", "а", "я", "ы", "и", "е", "о", "у", "ю", "ь",
)
#: суффиксы, сгруппированные по последней букве: word.endswith проверяется
#: только для подходящего ведра, а не по всему списку (ускоряет стемминг в 6 раз).
_SUFFIXES_BY_LAST: Dict[str, Tuple[str, ...]] = {}
for _suffix in _SUFFIXES:
    _SUFFIXES_BY_LAST[_suffix[-1]] = (
        *_SUFFIXES_BY_LAST.get(_suffix[-1], ()),
        _suffix,
    )


@lru_cache(maxsize=None)
def stem(word: str) -> str:
    """Грубый стеммер: отрезает частые окончания (ru/en)."""
    word = (word or "").lower().replace("ё", "е")
    for _ in range(3):
        if not word:
            break
        for suffix in _SUFFIXES_BY_LAST.get(word[-1], ()):
            if len(word) - len(suffix) >= 3 and word.endswith(suffix):
                word = word[: -len(suffix)]
                break
        else:
            break
    return word


def _stems_match(a: str, b: str) -> bool:
    """Совпадают ли готовые стемы (общая логика matches)."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((len(a), len(b)))
    if short < 3 or long_ - short > 3:
        return False
    return a.startswith(b) or b.startswith(a)


@lru_cache(maxsize=None)
def _tag_match(stem_key: Tuple[str, ...], tag: str) -> bool:
    """Есть ли совпадение слова запроса с тегом гифки (кэш для скорости)."""
    return any(_stems_match(s, tag) for s in stem_key)


#: тег (стем) -> URL гифок с этим тегом. Инвертированный индекс строится
#: лениво при первом поиске по гифкам: на старте бота он не нужен и экономит
#: заметную часть памяти (и время запуска на медленном CPU).
_GIF_TAG_INDEX: Optional[Dict[str, Tuple[str, ...]]] = None
#: отсортированные стемы тегов для поиска по префиксу через bisect
_GIF_TAG_STEMS: Tuple[str, ...] = ()


def _ensure_gif_index() -> Dict[str, Tuple[str, ...]]:
    """Строит инвертированный индекс стем тега -> URL гифок (один раз)."""
    global _GIF_TAG_INDEX, _GIF_TAG_STEMS
    if _GIF_TAG_INDEX is not None:
        return _GIF_TAG_INDEX
    index_lists: Dict[str, List[str]] = {}
    for items in GIF_BASE.values():
        for gif_id_, tag in items:
            url = _gif_url(gif_id_)
            # Дубликат слова/стема внутри одного тега безвреден: результаты
            # поиска собираются в set/frozenset. Отдельный set на каждый тег
            # (26 тыс. штук) только замедлял сборку индекса.
            for word in tag.lower().split():
                if len(word) <= 1:
                    continue
                tag_stem = stem(word)
                bucket = index_lists.get(tag_stem)
                if bucket is None:
                    index_lists[tag_stem] = [url]
                else:
                    bucket.append(url)
    _GIF_TAG_INDEX = {
        tag_stem: tuple(urls) for tag_stem, urls in index_lists.items()
    }
    _GIF_TAG_STEMS = tuple(sorted(_GIF_TAG_INDEX))
    # кэш stem() на все слова базы больше не нужен — освобождаем память
    stem.cache_clear()
    return _GIF_TAG_INDEX


def _gif_tag_matches(stem_value: str) -> List[str]:
    """Теги, совпадающие со стемом запроса по правилам ``_stems_match``.

    Раньше это был полный перебор ~30 тыс. тегов на каждый стем (главный
    тормоз поиска гифок на медленном CPU). Теперь: равные и более длинные
    теги-префиксы через bisect по отсортированным стемам, а более короткие
    префиксы самого запроса — точным словарём (длина отличается не больше 3).
    """
    if not stem_value:
        return []
    index = _ensure_gif_index()
    matched: List[str] = []
    if len(stem_value) < 3:
        if stem_value in index:
            matched.append(stem_value)
        return matched
    stems = _GIF_TAG_STEMS
    max_len = len(stem_value) + 3
    pos = bisect.bisect_left(stems, stem_value)
    total = len(stems)
    while pos < total:
        tag = stems[pos]
        if not tag.startswith(stem_value):
            break
        if len(tag) <= max_len:
            matched.append(tag)
        pos += 1
    start_len = max(3, len(stem_value) - 3)
    for length in range(start_len, len(stem_value)):
        prefix = stem_value[:length]
        if prefix in index:
            matched.append(prefix)
    return matched


@lru_cache(maxsize=256)
def _gif_urls_for_single_stem(stem_value: str) -> frozenset:
    """URL гифок, у которых есть тег, совпадающий с одним стемом запроса."""
    if not stem_value:
        return frozenset()
    index = _ensure_gif_index()
    hits: set = set()
    for tag in _gif_tag_matches(stem_value):
        urls = index.get(tag)
        if urls:
            hits.update(urls)
    return frozenset(hits)


@lru_cache(maxsize=256)
def _gif_urls_for_stems(stem_key: Tuple[str, ...]) -> frozenset:
    """URL гифок, у которых есть тег, совпадающий со стемами запроса.

    Кэш ограничен: значения — большие наборы URL, а запросов от пользователей
    может быть много.
    """
    hits: set = set()
    for stem_value in stem_key:
        hits.update(_gif_urls_for_single_stem(stem_value))
    return frozenset(hits)


def matches(token: str, word: str) -> bool:
    """Похожи ли слова: совпадение стемов или общий префикс с близкой длиной."""
    return _stems_match(stem(token), stem(word))


@lru_cache(maxsize=None)
def _category_keyword_stems(category: str) -> Tuple[str, ...]:
    """Стемы ключевых слов категории (считаются один раз)."""
    return tuple(stem(keyword) for keyword in CATEGORIES[category]["keywords"])  # type: ignore[arg-type]


def categories_for_tokens(tokens: Sequence[str]) -> List[str]:
    """Категории, чьи ключевые слова встречаются в запросе."""
    hits: List[str] = []
    for key in CATEGORY_KEYS:
        keywords: Iterable[str] = CATEGORIES[key]["keywords"]  # type: ignore[assignment]
        if any(matches(token, keyword) for token in tokens for keyword in keywords):
            hits.append(key)
    return hits


@lru_cache(maxsize=4096)
def _token_forms_single(token: str) -> Tuple[str, ...]:
    variants: List[str] = [token]
    for key in CATEGORY_KEYS:
        keywords: Iterable[str] = CATEGORIES[key]["keywords"]  # type: ignore[assignment]
        if any(matches(token, keyword) for keyword in keywords):
            variants.append(str(CATEGORIES[key]["en"]))
    return tuple(variants)


def _token_forms(tokens: Sequence[str]) -> List[List[str]]:
    """Для каждого токена: он сам + англ. слово категорий, к которым он относится."""
    return [list(_token_forms_single(token)) for token in tokens]


#: категория -> URL'ы гифок для быстрого ранжирования (кэш по объекту GIF_CATEGORY)
_GIF_CATEGORY_URLS_SRC: Any = None
_GIF_CATEGORY_URLS: Dict[str, Tuple[str, ...]] = {}


def _gif_category_urls() -> Dict[str, Tuple[str, ...]]:
    global _GIF_CATEGORY_URLS_SRC, _GIF_CATEGORY_URLS
    if _GIF_CATEGORY_URLS_SRC is GIF_CATEGORY:
        return _GIF_CATEGORY_URLS
    grouped: Dict[str, List[str]] = {}
    for url, category in GIF_CATEGORY.items():
        if category:
            grouped.setdefault(category, []).append(url)
    _GIF_CATEGORY_URLS = {key: tuple(urls) for key, urls in grouped.items()}
    _GIF_CATEGORY_URLS_SRC = GIF_CATEGORY
    return _GIF_CATEGORY_URLS


def rank_gifs(
    tokens: Sequence[str], rng: Optional[random.Random] = None
) -> List[tuple]:
    """Гифки под запрос, отсортированные по релевантности: [(url, score), ...].

    Счёт складывается из совпадений по каждому слову запроса:
    +2 — слово указывает на категорию гифки, +3 — слово (или его английский
    эквивалент) встречается в тегах самой гифки. Запрос из 2–3 слов не сводится
    к одной категории: гифки, где совпало больше слов, идут выше, остальные —
    тоже в списке. При равном счёте порядок случайный.
    """
    rng = rng or random
    token_list = [t for t in tokens if t]
    if not token_list:
        return []

    forms = _token_forms(token_list)
    form_stems = [[stem(variant) for variant in variants] for variants in forms]

    # Совпадение слова с ключевыми словами категории — одинаково для всех гифок
    # этой категории, поэтому считаем один раз, а не для каждой гифки.
    category_bonus: List[Dict[str, int]] = []
    for stems in form_stems:
        bonus: Dict[str, int] = {}
        for key in CATEGORY_KEYS:
            keywords = _category_keyword_stems(key)
            if any(_stems_match(s, word) for s in stems for word in keywords):
                bonus[key] = 3
        category_bonus.append(bonus)

    # совпадения по тегам ищем один раз на слово через инвертированный индекс
    tag_hits = [_gif_urls_for_stems(tuple(stems)) for stems in form_stems]

    # Раньше перебирались все 26 тыс. гифок на каждый запрос (по словам внутри).
    # Теперь набираем счёт только по затронутым категориям и тегам, а порядок
    # обхода GIF_CATEGORY сохраняем для стабильности seeded-rng.
    scores: Dict[str, int] = {}
    category_urls: Optional[Dict[str, Tuple[str, ...]]] = None
    for bonus in category_bonus:
        if not bonus:
            continue
        if category_urls is None:
            category_urls = _gif_category_urls()
        for category, value in bonus.items():
            urls = category_urls.get(category)
            if not urls:
                continue
            for url in urls:
                scores[url] = scores.get(url, 0) + value
    for hits in tag_hits:
        if not hits:
            continue
        for url in hits:
            if url in GIF_CATEGORY:
                scores[url] = scores.get(url, 0) + 2
    if not scores:
        return []
    scored: List[tuple] = [
        (url, scores[url]) for url in GIF_CATEGORY if url in scores
    ]
    rng.shuffle(scored)  # при равном счёте порядок случайный
    scored.sort(key=lambda pair: -pair[1])

    # При равном счёте чередуем категории, чтобы одна категория не заняла
    # весь верх выдачи (иначе запрос из двух слов вроде «смешное еду» мог
    # целиком свестись к одной категории из-за случайной перетасовки).
    # Порядок категорий и порядок внутри категории остаются случайными.
    diversified: List[tuple] = []
    start = 0
    total = len(scored)
    while start < total:
        end = start + 1
        score = scored[start][1]
        while end < total and scored[end][1] == score:
            end += 1
        if end - start == 1:
            diversified.append(scored[start])
        else:
            buckets: Dict[str, List[tuple]] = {}
            order: List[str] = []
            for pair in scored[start:end]:
                category = GIF_CATEGORY.get(pair[0]) or ""
                bucket = buckets.get(category)
                if bucket is None:
                    bucket = []
                    buckets[category] = bucket
                    order.append(category)
                bucket.append(pair)
            remaining = end - start
            index = 0
            while remaining:
                for category in order:
                    bucket = buckets[category]
                    if index < len(bucket):
                        diversified.append(bucket[index])
                        remaining -= 1
                        if not remaining:
                            break
                index += 1
        start = end
    return diversified


def search_gifs(tokens: Sequence[str]) -> List[str]:
    """Гифки под запрос в порядке релевантности (см. rank_gifs)."""
    return [url for url, _score in rank_gifs(tokens)]


def pick_gif_for(
    tokens: Sequence[str],
    rng: Optional[random.Random] = None,
    exclude: Iterable[str] = (),
) -> Optional[str]:
    """Гифка под запрос: случайная из самых релевантных, без недавних.

    Берём верхний уровень по счёту (если он совсем маленький — добираем
    следующие), исключаем недавние, при исчерпании — сбрасываем историю.
    None — если по теме ничего не нашлось (вызывающий делает фолбэк).
    """
    rng = rng or random
    ranked = rank_gifs(tokens, rng)
    if not ranked:
        return None

    best = ranked[0][1]
    tier = [url for url, score in ranked if score == best]
    if len(tier) < 3:
        for url, _score in ranked:
            if url not in tier:
                tier.append(url)
            if len(tier) >= 3:
                break

    banned = {url for url in exclude if url}
    candidates = [url for url in tier if url not in banned]
    if not candidates:
        # расширяем до всей релевантной выдачи, прежде чем сбрасывать историю
        candidates = [url for url, _score in ranked if url not in banned]
    if not candidates:
        candidates = [url for url, _score in ranked]

    # при равной релевантности предпочитаем свежие гифки, старое — запас
    freshest = _fresh_in(candidates)
    if freshest and rng.random() < FRESH_SHARE:
        return rng.choice(freshest)
    return rng.choice(candidates)


def _prepend_unique(first: Sequence[str], rest: Sequence[str]) -> List[str]:
    """first в начале, затем rest, без повторов."""
    out: List[str] = []
    for pack in list(first) + list(rest):
        if pack and pack not in out:
            out.append(pack)
    return out


#: простая транслитерация: имя персонажа от AI приходит латиницей
_TRANSLIT: Dict[str, str] = {
    "a": "а", "b": "б", "v": "в", "g": "г", "d": "д", "e": "е", "z": "з",
    "i": "и", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п",
    "r": "р", "s": "с", "t": "т", "u": "у", "f": "ф", "h": "х", "c": "к",
    "y": "й", "j": "дж", "w": "в", "q": "к", "x": "кс",
}


def _fold_text(text: str) -> str:
    """Нижний регистр без различий ё/е и э/е (для поиска по названиям)."""
    return (text or "").lower().replace("ё", "е").replace("э", "е")


def _latin_to_ru(word: str) -> str:
    return _fold_text("".join(_TRANSLIT.get(ch, ch) for ch in word or ""))


#: обратная (русской письмо -> латиница): «морти» -> morti, «рики» -> riki
_RU_TRANSLIT: Dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_CYRILLIC_RE = re.compile("[а-я]")


def _ru_to_latin(word: str) -> str:
    return _fold_text("".join(_RU_TRANSLIT.get(ch, ch) for ch in word or ""))


def _script(word: str) -> str:
    return "cyr" if _CYRILLIC_RE.search(word or "") else "lat"


def _one_edit_apart(a: str, b: str) -> bool:
    """Разница в одну букву (замена/вставка/удаление): morti ↔ morty.

    Для слов равной длины допускаем только различие в последней букве
    (типичная транслитерация i/y): иначе транслит «акэби» цепляет «akemi».
    """
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return a[:-1] == b[:-1]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    for index in range(len(long_)):
        if long_[:index] + long_[index + 1:] == short:
            return True
    return False


def _cross_script_match(a: str, b: str) -> bool:
    """Совпадение слов из разных алфавитов: «морти» → morty, «рик» → rick."""
    if not a or not b or _script(a) == _script(b):
        return False
    if _script(a) == "cyr":
        latin, other = _ru_to_latin(a), b
    else:
        latin, other = a, _ru_to_latin(b)
    if len(latin) < 3 or not other:
        return False
    short, long_ = sorted((latin, other), key=len)
    if len(short) >= 3 and len(long_) - len(short) <= 3 and long_.startswith(short):
        return True
    return len(short) >= 3 and _one_edit_apart(latin, other)


def _match_name_features(
    needle: Tuple[str, str, bool, str],
    word: Tuple[str, str, bool, str],
) -> bool:
    """Быстрый эквивалент _word_matches (без стемминга, только префикс)."""
    a = needle[0]
    b = word[0]
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 3 and len(long_) - len(short) <= 3 and long_.startswith(short):
        return True
    if needle[2] != word[2]:
        if needle[2]:
            latin, other = needle[3], b
        else:
            latin, other = a, word[3]
        if len(latin) >= 3 and other:
            short, long_ = (
                (latin, other) if len(latin) <= len(other) else (other, latin)
            )
            if (
                len(short) >= 3
                and len(long_) - len(short) <= 3
                and long_.startswith(short)
            ):
                return True
            if len(short) >= 3 and _one_edit_apart(latin, other):
                return True
    return False


def _word_matches(token: str, word: str) -> bool:
    """Строгое совпадение слов: равно или одно — начало другого (≥3 букв).

    Середина слова не считается: «прикол» не матчит «рик», «trickyfox» не
    матчит «rick». Префикс сохраняет морфологию: «котик» → «кот», «рика» → «рик».
    Слова из разных алфавитов сравниваем через транслитерацию: «морти» → morty.
    """
    a = _fold_text(str(token or "").strip())
    b = _fold_text(str(word or "").strip())
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 3 and len(long_) - len(short) <= 3 and long_.startswith(short):
        return True
    return _cross_script_match(a, b)


_LATIN_LETTER_RE = re.compile(r"[a-z]")


def _spelling_variants(latin: str) -> List[str]:
    """Простые варианты латинского транслита: i/y, k/c/ck, v/w, c/ts, ya/ia.

    Русские имена часто транслитерируются не так, как в имени пака:
    «морти» → morty, «соник» → sonic, «бравл» → brawl, «нацуки» → natsuki,
    «рик» → rick. Даём дешёвые варианты, а проверяет их строгий матчер.
    """
    base = _fold_text(str(latin or "").strip())
    if len(base) < 3 or not _LATIN_LETTER_RE.search(base):
        return []
    found: List[str] = []

    def add(value: str) -> None:
        if len(value) >= 3 and value not in found:
            found.append(value)

    seeds = [base]
    if base.endswith("i"):
        seeds.append(base[:-1] + "y")
    if base.endswith("y"):
        seeds.append(base[:-1] + "i")
    if base.endswith("ki"):
        seeds.append(base[:-2] + "cky")
    if base.endswith("kk"):
        seeds.append(base[:-2] + "ck")
    for value in seeds:
        add(value)
        if value.endswith("k"):
            add(value[:-1] + "ck")
            add(value[:-1] + "c")
        if "k" in value[1:]:
            add(value.replace("k", "ck"))
            add(value.replace("k", "c"))
        if "v" in value:
            add(value.replace("v", "w"))
        if "w" in value:
            add(value.replace("w", "v"))
        if "c" in value:
            add(value.replace("c", "ts"))
        if "ya" in value:
            add(value.replace("ya", "ia"))
        if "yu" in value:
            add(value.replace("yu", "iu"))
    # хвост i/y и конечная k/ck для уже полученных замен (riki → ricki → ricky)
    for value in list(found):
        if value.endswith("i"):
            add(value[:-1] + "y")
        elif value.endswith("y"):
            add(value[:-1] + "i")
        if value.endswith("k"):
            add(value[:-1] + "ck")
            add(value[:-1] + "c")
    return found


@lru_cache(maxsize=262144)
def _name_word_score(
    needle: Tuple[str, str, bool, str],
    word: Tuple[str, str, bool, str],
) -> int:
    """Оценка совпадения слова запроса со словом пака (0 — не совпало).

    Мягче старого ``_word_matches``: разрешает длинный хвост у составных
    названий (fnaf → fnafearth928b, rick → rickandmorty), суффикс/середину
    для длинных слов (morty → rickandmorty, freddy → fivenightsatfreddys),
    опечатку в одну букву и разницу алфавитов. Короткие слова (<4) — строго
    префикс/стем, чтобы «рик» не цеплял «прикол».
    """
    a, a_stem, a_cyr, a_lat = needle
    b, b_stem, b_cyr, b_lat = word
    if not a or not b:
        return 0
    if a == b:
        return 120
    if a_stem and b_stem and len(a_stem) >= 3 and a_stem == b_stem:
        return 110
    best = 0
    for x, y, top in ((a, b, 100), (a_stem, b_stem, 95)):
        if not x or not y or len(x) < 3 or len(y) < 3:
            continue
        if len(y) >= len(x) and y.startswith(x):
            extra = len(y) - len(x)
            if len(x) >= 4 or extra <= 3:
                penalty = min(extra, 25)
                # Длинный отличительный префикс («adventuretime» в
                # «adventuretimefreetiosticker») — сильное совпадение,
                # даже если у пака длинный хвост.
                if len(x) >= 8:
                    penalty = min(penalty, 8)
                best = max(best, top - penalty)
        if len(x) > len(y) and x.startswith(y) and len(x) - len(y) <= 3:
            best = max(best, top - 15 - (len(x) - len(y)))
        if len(x) >= 5 and len(y) > len(x) and y.endswith(x):
            best = max(best, top - 15 - min(len(y) - len(x), 20))
        if len(x) >= 6 and x in y and not y.startswith(x) and not y.endswith(x):
            best = max(best, top - 30 - min(len(y) - len(x), 20))
    if a_cyr != b_cyr:
        latin, other = (a_lat, b) if a_cyr else (a, b_lat)
        if len(latin) >= 3 and other:
            if other.startswith(latin):
                extra = len(other) - len(latin)
                if len(latin) >= 4 or extra <= 3:
                    best = max(best, 90 - min(extra, 25))
            if len(latin) >= 5 and other.endswith(latin):
                best = max(best, 78)
            if len(latin) >= 4 and _one_edit_apart(latin, other):
                best = max(best, 64)
            if len(latin) >= 6 and latin in other:
                best = max(best, 58)
    if len(a) >= 4 and len(b) >= 4 and _one_edit_apart(a, b):
        best = max(best, 60)
    if (
        len(a_stem) >= 4
        and len(b_stem) >= 4
        and _one_edit_apart(a_stem, b_stem)
    ):
        best = max(best, 55)
    return best


def _name_prefilter_strings(
    groups: Sequence[Sequence[Tuple[str, str, bool, str]]],
) -> Tuple[str, ...]:
    """Строки для быстрого отсева паков подстрокой по имени (без ложных выводов)."""
    needles: List[str] = []
    seen: set = set()
    for group in groups or ():
        for feat in group:
            for value in (feat[0], feat[1], feat[3]):
                if value and len(value) >= 3 and value not in seen:
                    seen.add(value)
                    needles.append(value)
    return tuple(needles)


#: индекс биграмм слов curated-паков: биграмма → паки (для быстрого отсева).
#: Любое совпадение в ``_name_word_score`` (равенство, стем, префикс, суффикс,
#: подстрока, транслит, опечатка в одну букву) подразумевает общую биграмму,
#: поэтому отсев не меняет результаты, но режет перебор 867 паков в разы.
_CURATED_BIGRAM_SIG: Any = None
_CURATED_BIGRAM_INDEX: Dict[str, frozenset] = {}


def _feature_bigrams(feature: Tuple[str, str, bool, str]) -> set:
    grams: set = set()
    for value in (feature[0], feature[1], feature[3]):
        if value and len(value) >= 2:
            for index in range(len(value) - 1):
                grams.add(value[index : index + 2])
    return grams


def _curated_bigram_candidates(
    groups: Sequence[Sequence[Tuple[str, str, bool, str]]]
) -> frozenset:
    """Паки из подборки, у которых есть общая биграмма со словами запроса."""
    global _CURATED_BIGRAM_SIG, _CURATED_BIGRAM_INDEX
    curated = tuple(dict.fromkeys(pack for pack in all_packs() if pack))
    sig = (
        curated,
        len(PACK_TITLES),
        hash(tuple(PACK_TITLES.items())),
        len(FRESH_TITLES),
        hash(tuple(FRESH_TITLES.items())),
    )
    if sig != _CURATED_BIGRAM_SIG:
        raw_index: Dict[str, set] = {}
        for pack in curated:
            for word_features in _pack_match_features(pack):
                for gram in _feature_bigrams(word_features):
                    bucket = raw_index.get(gram)
                    if bucket is None:
                        raw_index[gram] = {pack}
                    else:
                        bucket.add(pack)
        _CURATED_BIGRAM_INDEX = {
            gram: frozenset(packs) for gram, packs in raw_index.items()
        }
        _CURATED_BIGRAM_SIG = sig
    selected: set = set()
    for group in groups or ():
        for needle in group:
            for gram in _feature_bigrams(needle):
                bucket = _CURATED_BIGRAM_INDEX.get(gram)
                if bucket:
                    selected.update(bucket)
    return frozenset(selected)


#: индекс триграмм всех имён поисковой библиотеки: триграмма -> номера паков
#: в ``_SEARCHABLE_FOLDED``. Заменяет перебор 21+ тыс. имён на каждый запрос.
_NAME_TRIGRAM_SIG: Any = None
_NAME_TRIGRAM_READY = False
_NAME_TRIGRAM_INDEX: Dict[str, Tuple[int, ...]] = {}


def _name_trigram_index() -> Tuple[Dict[str, Tuple[int, ...]], Tuple[Tuple[str, str], ...]]:
    global _NAME_TRIGRAM_SIG, _NAME_TRIGRAM_READY, _NAME_TRIGRAM_INDEX
    _packs, folded = _searchable_cached()
    if _NAME_TRIGRAM_READY and _SEARCHABLE_SIG == _NAME_TRIGRAM_SIG:
        return _NAME_TRIGRAM_INDEX, folded
    raw: Dict[str, List[int]] = {}
    for idx, (_pack, lower) in enumerate(folded):
        seen: set = set()
        for pos in range(len(lower) - 2):
            gram = lower[pos : pos + 3]
            if gram in seen:
                continue
            seen.add(gram)
            bucket = raw.get(gram)
            if bucket is None:
                raw[gram] = [idx]
            else:
                bucket.append(idx)
    _NAME_TRIGRAM_INDEX = {gram: tuple(items) for gram, items in raw.items()}
    _NAME_TRIGRAM_SIG = _SEARCHABLE_SIG
    _NAME_TRIGRAM_READY = True
    return _NAME_TRIGRAM_INDEX, folded


def _substring_candidate_indices(
    needles: Sequence[str],
) -> Tuple[set, Tuple[Tuple[str, str], ...]]:
    """Номера паков, в имени которых есть хотя бы одна подстрока из needles."""
    index, folded = _name_trigram_index()
    selected: set = set()
    for needle in needles:
        if len(needle) < 3:
            continue
        buckets: List[Tuple[int, ...]] = []
        complete = True
        for pos in range(len(needle) - 2):
            bucket = index.get(needle[pos : pos + 3])
            if not bucket:
                complete = False
                break
            buckets.append(bucket)
        if not complete or not buckets:
            continue
        smallest = min(buckets, key=len)
        for idx in smallest:
            if needle in folded[idx][1]:
                selected.add(idx)
    return selected, folded


def _name_candidate_packs(
    groups: Sequence[Sequence[Tuple[str, str, bool, str]]],
    require_all: bool = False,
) -> List[str]:
    """Паки-кандидаты по словам запроса: быстрый отсев по имени + вся подборка.

    Подборка (curated) добавляется целиком: у её паков есть человеческие
    названия в PACK_TITLES/FRESH_TITLES, которых нет в ключе пака. Остальная
    библиотека PACK_EMOJIS проверяется быстрым ``in`` по кэшу имён.
    При ``require_all`` кандидаты пересекаются по каждому слову запроса:
    пак, не подходящий хотя бы под одно слово, всё равно был бы отброшен.
    """
    needles = _name_prefilter_strings(groups)
    if not needles:
        return []
    if all_packs is not _ORIGINAL_ALL_PACKS:
        return [pack for pack in dict.fromkeys(all_packs()) if pack]
    sub_indices, folded = _substring_candidate_indices(needles)
    indexed = _curated_bigram_candidates(groups)
    valid: Optional[set] = None
    if require_all and len(groups) > 1:
        valid = set()
        for group_idx, group in enumerate(groups):
            group_needles = _name_prefilter_strings([group])
            group_indices, _folded = _substring_candidate_indices(group_needles)
            possible = {folded[idx][0] for idx in group_indices}
            possible.update(_curated_bigram_candidates([group]))
            if group_idx == 0:
                valid.update(possible)
            else:
                valid &= possible
            if not valid:
                return []
    candidates: List[str] = []
    seen: set = set()
    for idx, (pack, _lower) in enumerate(folded):
        if idx not in sub_indices or pack in seen:
            continue
        if valid is not None and pack not in valid:
            continue
        seen.add(pack)
        candidates.append(pack)
    for pack in all_packs():
        if not pack or pack in seen or pack not in indexed:
            continue
        if valid is not None and pack not in valid:
            continue
        seen.add(pack)
        candidates.append(pack)
    return candidates


#: служебные слова внутри названий-фраз («пять ночей С фредди»)
_PHRASE_STOP_WORDS = frozenset({
    "а", "и", "в", "во", "на", "с", "со", "про", "по", "у", "о", "об",
    "для", "из", "к", "от", "до", "за", "под", "над", "при", "без",
    "the", "a", "an", "of", "and", "for", "to", "with", "in", "on",
})


def _split_name_words(words: Sequence[str]) -> List[str]:
    """Слова запроса без пунктуации/дефисов: «человек-паук» → 2 слова."""
    result: List[str] = []
    for raw in words or ():
        value = _fold_text(str(raw or "").strip())
        for part in re.split(r"[\s_\-]+", value):
            part = re.sub(r"[^0-9a-zа-я]+", "", part)
            if part:
                result.append(part)
    return result


def _phrase_key(words: Sequence[str]) -> str:
    """Нормализованный ключ фразы: стемы без предлогов/союзов."""
    key: List[str] = []
    for word in _split_name_words(words):
        if len(word) < 2 or word in _PHRASE_STOP_WORDS:
            continue
        key.append(stem(word))
    return " ".join(key)


#: русские описания/фан-названия, которые в паках записаны иначе.
#: Значения — канонические слова из QUERY_ALIASES (или сами имена паков).
_QUERY_PHRASE_RAW: Dict[str, Tuple[str, ...]] = {
    "пять ночей с фредди": ("фнаф",),
    "пять ночей с фреди": ("фнаф",),
    "пять ночей у фредди": ("фнаф",),
    "игра в кальмара": ("скуидгейм",),
    "игра кальмара": ("скуидгейм",),
    "сквид гейм": ("скуидгейм",),
    "человек паук": ("человекпаук",),
    "человек-паук": ("человекпаук",),
    "хеллоу кити": ("хеллоукити",),
    "хеллоу китти": ("хеллоукити",),
    "поппи плей тайм": ("поппиплейтайм",),
    "поппи плейтайм": ("поппиплейтайм",),
    "попи плейтайм": ("поппиплейтайм",),
    "хагги вагги": ("хаггивагги",),
    "кисси мисси": ("киссимисси",),
    "время приключений": ("времяприключений",),
    "черепашки ниндзя": ("черепашкининдзя",),
    "черепашки-ниндзя": ("черепашкининдзя",),
    "маша и медведь": ("машаимедведь",),
    "маша медведь": ("машаимедведь",),
    "синий трактор": ("синийтрактор",),
}

#: ключ в виде стемов → канонические слова (см. ``_phrase_key``)
QUERY_PHRASES: Dict[str, Tuple[str, ...]] = {
    _phrase_key([raw]): aliases for raw, aliases in _QUERY_PHRASE_RAW.items()
}


def _apply_query_phrases(words: Sequence[str]) -> List[str]:
    """Заменить целые фан-фразы каноническими названиями паков.

    «пять ночей с фредди» → ``фнаф``, «игра в кальмара» → ``скуидгейм``,
    «человек-паук» → ``человекпаук``. Длинные совпадения приоритетнее.
    """
    parts = _split_name_words(words)
    if not parts:
        return []
    result: List[str] = []
    index = 0
    while index < len(parts):
        match_end = 0
        match_values: Tuple[str, ...] = ()
        limit = min(len(parts), index + 6)
        for end in range(limit, index, -1):
            key = _phrase_key(parts[index:end])
            if key and key in QUERY_PHRASES:
                match_end = end
                match_values = QUERY_PHRASES[key]
                break
        if match_end:
            result.extend(match_values)
            index = match_end
        else:
            result.append(parts[index])
            index += 1
    return result


def _packs_universe_sig() -> tuple:
    """Сигнатура «вселенной» поиска по именам: смена паков/названий сбрасывает кэш."""
    curated = tuple(all_packs())
    return (
        curated,
        all_packs is _ORIGINAL_ALL_PACKS,
        id(PACK_EMOJIS),
        len(PACK_EMOJIS),
        len(PACK_TITLES),
        hash(tuple(PACK_TITLES.items())),
        len(FRESH_TITLES),
        hash(tuple(FRESH_TITLES.items())),
    )


def packs_by_name(
    words: Sequence[str],
    limit: int = 20,
    require_all: bool = False,
    min_score: int = 0,
) -> List[str]:
    """Паки, в имени или названии которых есть слово запроса (с кэшем)."""
    words_key = tuple(str(word or "") for word in words or ())
    if all_packs is _ORIGINAL_ALL_PACKS and PACK_EMOJIS:
        return list(
            _packs_by_name_cached(
                words_key,
                int(limit),
                bool(require_all),
                int(min_score),
                _packs_universe_sig(),
            )
        )
    return _packs_by_name_impl(words_key, limit, require_all, min_score)


@lru_cache(maxsize=512)
def _packs_by_name_cached(
    words_key: Tuple[str, ...],
    limit: int,
    require_all: bool,
    min_score: int,
    universe_sig: Any,
) -> Tuple[str, ...]:
    return tuple(_packs_by_name_impl(words_key, limit, require_all, min_score))


def _packs_by_name_impl(
    words: Sequence[str],
    limit: int = 20,
    require_all: bool = False,
    min_score: int = 0,
) -> List[str]:
    """Паки, в имени или названии которых есть слово запроса (имя/фандом).

    Ищет по всей библиотеке (подборка + PACK_EMOJIS), а не только по 867
    curated-пакам: FNAF, Poppy Playtime, Dandy's World и другие фандомы
    часто есть только в PACK_EMOJIS. Сравнение — по словам/префиксам, а не
    произвольной подстроке; для явных русских названий добавляются транслит,
    алиасы и простые варианты написания. Результат ранжируется: точное слово
    пака важнее длинного составного, совпадение нескольких слов — выше.
    ``require_all`` — нужны совпадения всех слов запроса.
    """
    group_count, records = _packs_by_name_records(
        tuple(words), _packs_universe_sig()
    )
    if require_all and group_count > 1:
        records = [item for item in records if item[2] >= group_count]
    if min_score:
        records = [item for item in records if item[1] >= min_score]
    return [pack for pack, _total, _matched in records[:limit]]


@lru_cache(maxsize=1024)
def _packs_by_name_records(
    words_key: Tuple[str, ...],
    universe_sig: Any,
) -> Tuple[int, Tuple[Tuple[str, float, int], ...]]:
    """Полный ранжированный список (пак, счёт, число совпавших слов запроса)."""
    weighted_groups: List[
        Tuple[Tuple[Tuple[Tuple[str, str, bool, str], float], ...], ...]
    ] = []
    plain_groups: List[Tuple[Tuple[str, str, bool, str], ...]] = []
    seen_groups: set = set()
    phrase_words = _apply_query_phrases(words_key)
    for word in phrase_words:
        value = _fold_text(str(word or "").strip())
        if len(value) < 3 or value in COMMON_NAME_WORDS or value in seen_groups:
            continue
        seen_groups.add(value)
        variants = _needle_variant_weights(value)
        group = tuple(
            (_word_match_features(candidate), float(weight))
            for candidate, weight in variants
            if (
                len(candidate) >= 3
                and candidate not in COMMON_NAME_WORDS
                and weight > 0
            )
        )
        if group:
            weighted_groups.append(group)
            plain_groups.append(tuple(features for features, _weight in group))
    if not weighted_groups:
        return 0, ()
    candidates = _name_candidate_packs(plain_groups)
    if not candidates:
        return 0, ()
    pending: List[Tuple[float, int, str, int, List[float]]] = []
    group_df = [0] * len(weighted_groups)
    for order, pack in enumerate(candidates):
        features = _pack_match_features(pack)
        if not features:
            continue
        group_scores: List[float] = []
        matched_groups = 0
        for group in weighted_groups:
            word_best: Dict[str, float] = {}
            for needle, weight in group:
                for word_features in features:
                    score = _name_word_score(needle, word_features)
                    if not score:
                        continue
                    weighted_score = score * weight
                    word_key = word_features[0]
                    if weighted_score > word_best.get(word_key, 0.0):
                        word_best[word_key] = weighted_score
            best = 0.0
            if word_best:
                ordered_scores = sorted(word_best.values(), reverse=True)
                best = ordered_scores[0]
                if (
                    len(ordered_scores) > 1
                    and ordered_scores[1] >= 0.9 * best
                ):
                    # Два comparably сильных слова пака по одному слову
                    # запроса — сильный признак: hello + kitty для
                    # «хеллоукити». Слабый довесок вроде mortydecoy не в счёт.
                    best += min(ordered_scores[1] * 0.25, 25.0)
            if best > 0:
                matched_groups += 1
            group_scores.append(best)
        if matched_groups == 0:
            continue
        total = sum(group_scores) + 35 * (matched_groups - 1)
        if total <= 0:
            continue
        for group_index, best in enumerate(group_scores):
            if best > 0:
                group_df[group_index] += 1
        pending.append((total, order, pack, matched_groups, group_scores))
    # При равном счёте редкое слово запроса важнее частого: «зебростикер»
    # (один пак) должен стоять выше «кот» (десятки паков), иначе большая
    # библиотека каталога вытесняет точное совпадение из топа.
    candidate_count = max(1, len(candidates))
    scored: List[Tuple[float, float, int, str, int]] = []
    for total, order, pack, matched_groups, group_scores in pending:
        rarity = 0.0
        for group_index, best in enumerate(group_scores):
            if best > 0:
                rarity += math.log(
                    (candidate_count + 1) / (group_df[group_index] + 1)
                )
        scored.append((-total, -rarity, order, pack, matched_groups))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return len(weighted_groups), tuple(
        (pack, -neg_total, matched_groups)
        for neg_total, _neg_rarity, _order, pack, matched_groups in scored
    )


def _load_pack_emojis() -> Dict[str, Sequence[str]]:
    """Эмодзи по пакам из необязательного модуля pack_emojis.

    Паки из NSFW-кандидатов и opt-in 18+ подборки сразу отбрасываются, чтобы
    не попадать в поиск по именам, инлайн и обычные пулы.
    """
    try:
        from pack_emojis import PACK_EMOJIS as data  # type: ignore
    except Exception:  # модуля может не быть — ранжирование без эмодзи
        return {}
    return {
        str(pack): emojis
        for pack, emojis in dict(data or {}).items()
        if str(pack) not in NSFW_BLOCKED_PACKS
    }


PACK_EMOJIS: Dict[str, Sequence[str]] = _load_pack_emojis()

#: общие слова: сами по себе не делают пак «паком этого персонажа»
COMMON_NAME_WORDS = frozenset({
    "club", "the", "and", "anime", "girl", "boy", "character", "meme", "memes",
    "pack", "stickers", "sticker", "fan", "art", "cute", "love", "funny",
    "official", "channel", "bot", "by", "of",
})


# Canonical aliases for common game/franchise/name queries.
QUERY_ALIASES: Dict[str, Tuple[str, ...]] = {
    "maynkraft": ("minecraft",),
    "mainkraft": ("minecraft",),
    "minkraft": ("minecraft",),
    "maykraft": ("minecraft",),
    "majnkraft": ("minecraft",),
    "minecraft": ("minecraft",),
    "bravl": ("brawl",),
    "brawl": ("brawl",),
    "stars": ("stars",),
    "star": ("stars",),
    "brawlstars": ("brawl", "stars", "brawlstars"),
    "genshin": ("genshin",),
    "gensin": ("genshin",),
    "gensh": ("genshin",),
    "fortnite": ("fortnite",),
    "fortnait": ("fortnite",),
    "roblox": ("roblox",),
    "robloks": ("roblox",),
    "roblok": ("roblox",),
    "amogus": ("among", "amongus"),
    "amongus": ("among", "amongus"),
    "among": ("among", "amongus"),
    "fandom": ("fandom",),
    "fendom": ("fandom",),
    "fondom": ("fandom",),
    "fandome": ("fandom",),
    "fandomu": ("fandom",),
    "phandom": ("fandom",),
    "fandam": ("fandom",),
    "fand": ("fandom",),
    "naruto": ("naruto",),
    "narutu": ("naruto",),
    "onepiece": ("onepiece",),
    "vanpis": ("onepiece",),
    "bleach": ("bleach",),
    "blitch": ("bleach",),
    "dota": ("dota",),
    "doka": ("dota",),
    "terraria": ("terraria",),
    "teraria": ("terraria",),
    "terrariya": ("terraria",),
    "standoff": ("standoff",),
    "stendoff": ("standoff",),
    "clash": ("clash",),
    "klesh": ("clash",),
    # популярные игры/фандомы: русское написание → каноническое английское
    "фнаф": ("fnaf",),
    "fnaf": ("fnaf", "fivenightsatfreddys"),
    "файвнайтс": ("fivenightsatfreddys", "fnaf"),
    "мисайд": ("miside",),
    "miside": ("miside",),
    "форсакен": ("forsaken",),
    "forsaken": ("forsaken",),
    "данди": ("dandy", "dandysworld"),
    "дандис": ("dandysworld", "dandy"),
    "dandysworld": ("dandysworld", "dandy"),
    "поппи": ("poppy", "poppyplaytime"),
    "поппиплейтайм": ("poppyplaytime", "poppy", "playtime"),
    "poppyplaytime": ("poppyplaytime", "poppy", "playtime"),
    "хагги": ("huggy",),
    "бравлстарс": ("brawlstars", "brawl", "stars"),
    "brawlstars": ("brawlstars", "brawl", "stars"),
    "геншининпакт": ("genshin", "impact"),
    "genshinimpact": ("genshin", "impact"),
    "скуид": ("squid", "squidgame"),
    "скуидгейм": ("squidgame", "squid"),
    "squidgame": ("squidgame", "squid"),
    "амунгус": ("amongus", "among"),
    "amongus": ("amongus", "among"),
    "срединас": ("amongus", "among"),
    "джоджо": ("jojo", "bizarre"),
    "jojo": ("jojo", "bizarre"),
    "человекпаук": ("spiderman", "spider"),
    "spiderman": ("spiderman", "spider"),
    "гаррипоттер": ("harrypotter", "harry", "potter"),
    "harrypotter": ("harrypotter", "harry", "potter"),
    "хеллоукити": ("hellokitty", "hello", "kitty"),
    "хеллоукитти": ("hellokitty", "hello", "kitty"),
    "hellokitty": ("hellokitty", "hello", "kitty"),
    "хеллоу": ("hello",),
    "китти": ("kitty",),
    "гейм": ("game",),
    "ворлд": ("world",),
    "паук": ("spider", "spiderman"),
    "гарри": ("harry",),
    "поттер": ("potter",),
    "курони": ("kuromi",),
    "kuromi": ("kuromi",),
    "маймелоди": ("mymelody", "melody"),
    "mymelody": ("mymelody", "melody"),
    "гэмбол": ("gumball",),
    "gumball": ("gumball",),
    "регуляршоу": ("regular", "show"),
    "regularshow": ("regular", "show"),
    "времяприключений": ("adventuretime",),
    "adventuretime": ("adventuretime",),
    "синийтрактор": ("tractor",),
    "машаимедведь": ("masha", "medved"),
    "майнкрафт": ("minecraft",),
    "маенкрафт": ("minecraft",),
    "маинкрафт": ("minecraft",),
    "роблакс": ("roblox",),
    "смешарики": ("smeshariki",),
    "фиксики": ("fixiki",),
    "плейтайм": ("playtime",),
    "плей": ("play",),
    # частые русские написания имён/фандомов → английские корни паков
    "фортнайт": ("fortnite",),
    "андертейл": ("undertale",),
    "джиншин": ("genshin",),
    "попи": ("poppy", "poppyplaytime"),
    "фреди": ("freddy", "fnaf"),
    "сквид": ("squid", "squidgame"),
    "сквидгейм": ("squidgame", "squid"),
    "вагги": ("wuggy", "huggywuggy"),
    "хаггивагги": ("huggywuggy", "huggy", "wuggy"),
    "маша": ("masha",),
    "медведь": ("medved", "bear"),
    "соник": ("sonic",),
    "микки": ("mickey",),
    "маус": ("mouse",),
    "луиджи": ("luigi",),
    "фазбер": ("fazbear", "fnaf", "freddy"),
    "фредди": ("freddy", "fnaf"),
    "бонни": ("bonnie",),
    "чику": ("chica",),
    "черепашки": ("tmnt", "turtles", "turtle", "ninja"),
    "черепашкининдзя": ("tmnt", "turtles", "ninja"),
    "ниндзя": ("ninja",),
    "титан": ("titan",),
    "титаны": ("titan", "titans"),
    "титанов": ("titan", "titans"),
    "атака": ("attack",),
    "спанчбоб": ("spongebob",),
    "патрик": ("patrick",),
    "сэнди": ("sandy",),
    "мстители": ("avengers",),
    "симпсоны": ("simpsons",),
    "футурама": ("futurama",),
    "южный": ("south",),
    "тяжкие": ("breaking",),
    "звёздные": ("star",),
    "звездные": ("star",),
    "войны": ("wars",),
    "властелин": ("lord",),
    "колец": ("rings",),
    "хоббит": ("hobbit",),
    "гарри": ("harry",),
    "поттер": ("potter",),
    "марио": ("mario",),
    "покемон": ("pokemon",),
    "покемоны": ("pokemon",),
    "диглет": ("diglett",),
}


#: общие части составных алиасов: по ним можно найти пак, но они не должны
#: перебивать совпадение с полным названием («game» из squidgame).
_GENERIC_ALIAS_WORDS = frozenset({
    "game", "world", "play", "show", "time", "adventure", "playtime",
    "music", "love", "funny", "cute", "art", "club", "pack", "meme", "memes",
})

#: короткие/составные части бренда («hello»/«kitty» из hellokitty,
#: «spider» из spiderman): полезны, но слабее полного названия.
_COMPONENT_ALIAS_WORDS = frozenset({
    "hello", "kitty", "spider", "harry", "potter", "among", "bear", "mouse",
    "melody", "bizarre",
})


def _needle_variant_weights(word: str) -> List[Tuple[str, float]]:
    """Варианты написания слова с весом (1.0 — сам запрос/транслит).

    Алиасы раскрываются транзитивно (фнаф → fnaf → fivenights…), но их вес
    падает: полное имя/фандом всегда впереди общих составных частей вроде
    «game» из «squidgame» или «hello» из «hellokitty».
    """
    value = _fold_text(str(word or "").strip())
    if len(value) < 3 or value in COMMON_NAME_WORDS:
        return []
    weighted: List[Tuple[str, float]] = []
    index_by_value: Dict[str, int] = {}

    def add(candidate: str, weight: float) -> None:
        text = _fold_text(str(candidate or "").strip())
        if len(text) < 3 or text in COMMON_NAME_WORDS:
            return
        weight = round(max(0.0, min(1.0, float(weight))), 3)
        pos = index_by_value.get(text)
        if pos is None:
            index_by_value[text] = len(weighted)
            weighted.append((text, weight))
        elif weight > weighted[pos][1]:
            weighted[pos] = (text, weight)

    add(value, 1.0)
    add(_latin_to_ru(value), 1.0)
    cyrillic = bool(_CYRILLIC_RE.search(value))
    latin = _ru_to_latin(value) if cyrillic else value
    add(latin, 1.0)
    if latin:
        for spelling in _spelling_variants(latin):
            add(spelling, 1.0)
    # Canonical alias expansion (unambiguous game/franchise/name aliases only).
    index = 0
    while index < len(weighted) and len(weighted) < 48:
        base, base_weight = weighted[index]
        index += 1
        for position, alias in enumerate(QUERY_ALIASES.get(base, ())):
            alias_value = _fold_text(str(alias or "").strip())
            if len(alias_value) < 3 or alias_value in COMMON_NAME_WORDS:
                continue
            # Общие части вторичных алиасов (game из squidgame для запроса
            # «скуид», adventure/time из adventuretime) не добавляем: иначе
            # случайные game/time-паки лезут в выдачу и тормозят поиск.
            if alias_value in _GENERIC_ALIAS_WORDS and (
                position > 0 or base_weight < 0.99
            ):
                continue
            if position == 0:
                factor = 0.98
            elif alias_value in _GENERIC_ALIAS_WORDS:
                factor = 0.60
            elif alias_value in _COMPONENT_ALIAS_WORDS:
                factor = 0.75
            else:
                factor = 0.95
            alias_weight = base_weight * factor
            add(alias_value, alias_weight)
            alias_latin = (
                _ru_to_latin(alias_value)
                if _CYRILLIC_RE.search(alias_value)
                else alias_value
            )
            add(alias_latin, alias_weight)
            for spelling in _spelling_variants(alias_latin):
                add(spelling, alias_weight * 0.97)
    return weighted


def _needle_variants(word: str) -> List[str]:
    """Варианты написания слова-персонажа: как есть + транслит + алиасы.

    Для русского названия даём латиницу и простые варианты транслита
    (i/y, k/c/ck, v/w, c/ts): «морти» → morty, «соник» → sonic, «нацуки» →
    natsuki. Алиасы раскрываются транзитивно (фнаф → fnaf → fivenights…).
    """
    return [candidate for candidate, _weight in _needle_variant_weights(word)]


def character_needles(words: Sequence[str]) -> List[str]:
    """Отличительные слова персонажа: без общих и коротких (<3) слов.

    Имя приходит от AI латиницей, поэтому добавляем простую транслитерацию.
    """
    needles: List[str] = []
    for word in words or ():
        for candidate in _needle_variants(word):
            if candidate not in needles:
                needles.append(candidate)
    return needles


def query_variants(words: Sequence[str]) -> List[str]:
    """Варианты запроса для внешнего поиска: оригинал + транслит + алиасы.

    Например «фнаф» → ``фнаф``, ``fnaf``; «мисайд» → ``мисайд``, ``miside``.
    Нужен, когда AI-понимание недоступно: Combot и Giphy лучше ищут по
    каноническому английскому названию, а не по русскому написанию.
    """
    variants: List[str] = []
    for word in words or ():
        value = _fold_text(str(word or "").strip())
        if not value:
            continue
        for candidate in (value, *_needle_variants(value)):
            if len(candidate) >= 2 and candidate not in variants:
                variants.append(candidate)
    return variants


@lru_cache(maxsize=None)
def _variant_pack_frequency_cached(candidate: str, source: Any) -> int:
    """Сколько паков содержат кандидат в имени/названии (кэш по источнику)."""
    _packs, folded = _searchable_cached()
    return sum(1 for _pack, lower in folded if candidate in lower)


def _variant_pack_frequency(candidate: str) -> int:
    if all_packs is not _ORIGINAL_ALL_PACKS:
        return 0
    signal = (id(PACK_EMOJIS), len(PACK_EMOJIS))
    return _variant_pack_frequency_cached(candidate, signal)


def _ordered_latin_name_candidates(word: str) -> List[str]:
    """Латинские варианты слова: сначала явные алиасы, потом частые в паках.

    Для «рик» / «морти» выбирается rick / morty (встречаются в названиях
    паков), а не сырой транслит rik / morti; для «мисайд» — miside, а не
    misayd; для «фнаф» — fnaf. Это делает внешний поиск GIF точнее.
    """
    value = _fold_text(str(word or "").strip())
    if not value:
        return []
    aliases: List[str] = []
    for alias in QUERY_ALIASES.get(value, ()):
        text = _fold_text(str(alias or "").strip())
        if (
            len(text) >= 3
            and _LATIN_LETTER_RE.search(text)
            and text not in _GENERIC_ALIAS_WORDS
            and text not in _COMPONENT_ALIAS_WORDS
            and text not in aliases
        ):
            aliases.append(text)
    # Если явного «брендового» алиаса нет, берём и компонентные (например,
    # у «человекпаук» spiderman уже первый, spider — запасной).
    if not aliases:
        for alias in QUERY_ALIASES.get(value, ()):
            text = _fold_text(str(alias or "").strip())
            if len(text) >= 3 and _LATIN_LETTER_RE.search(text) and text not in aliases:
                aliases.append(text)
    translit_candidates: List[str] = []
    for candidate, _weight in _needle_variant_weights(value):
        text = _fold_text(str(candidate or "").strip())
        if len(text) >= 3 and _LATIN_LETTER_RE.search(text) and text not in aliases:
            if text not in translit_candidates:
                translit_candidates.append(text)
    translit_candidates = [
        item
        for _pos, item in sorted(
            enumerate(translit_candidates),
            key=lambda pair: (-_variant_pack_frequency(pair[1]), pair[0]),
        )
    ]
    ordered: List[str] = []
    for candidate in [*aliases, *translit_candidates]:
        if candidate not in ordered:
            ordered.append(candidate)
    return ordered


def latin_search_variants(words: Sequence[str]) -> List[str]:
    """Короткие латинские запросы для Giphy/Tenor по фан-имени из запроса.

    «мисайд» → ``['miside', 'misayd', ...]``, «пять ночей с фредди» →
    ``['fnaf', ...]``, «рик и морти» → ``['rick morty', 'rik morti', ...]``.
    В отличие от сырого транслита, сначала идут канонические алиасы и
    написания, которые реально встречаются в названиях паков.
    """
    raw_words = _split_name_words(words)
    if not raw_words:
        return []
    # Повторы коротких слов склеиваем как в транслите: «джо джо» → «джоджо»
    # (алиас jojo), а не отдельные «dzho dzho».
    merged_words: List[str] = []
    pos = 0
    while pos < len(raw_words):
        word = raw_words[pos]
        while (
            pos + 1 < len(raw_words)
            and raw_words[pos + 1] == word
            and len(word) <= 4
        ):
            word += raw_words[pos + 1]
            pos += 1
        merged_words.append(word)
        pos += 1
    expanded = _apply_query_phrases(merged_words)
    per_word: List[List[str]] = []
    for word in expanded:
        candidates = _ordered_latin_name_candidates(word)
        if candidates:
            per_word.append(candidates)
    if not per_word:
        return []

    variants: List[str] = []

    def add(value: str) -> None:
        cleaned = " ".join(str(value or "").split()).strip().lower()
        if cleaned and cleaned not in variants:
            variants.append(cleaned)

    primary = " ".join(candidates[0] for candidates in per_word)
    add(primary)
    if len(per_word) == 1:
        for candidate in per_word[0][:4]:
            add(candidate)
    else:
        joined = "".join(candidates[0] for candidates in per_word)
        if len(joined) >= 4:
            add(joined)
        for alt in range(1, 3):
            if any(alt < len(candidates) for candidates in per_word):
                add(
                    " ".join(
                        candidates[alt] if alt < len(candidates) else candidates[0]
                        for candidates in per_word
                    )
                )
    return variants[:6]


_WORD_RE = re.compile(r"[0-9a-zа-я]+")


def _name_words(value: Any) -> List[str]:
    """Строка или список слов -> слова в нижнем регистре (ё/э → е)."""
    if isinstance(value, str):
        return _WORD_RE.findall(_fold_text(value))
    if isinstance(value, (list, tuple, set, frozenset)):
        return [
            _fold_text(str(item or "").strip())
            for item in value
            if str(item or "").strip()
        ]
    return []


def _pack_emoji_bonus(pack: str, emojis: Sequence[str]) -> int:
    """+1, если у пака есть общие эмодзи с описанием кадра."""
    return 1 if emoji_matches(pack, emojis) else 0


@lru_cache(maxsize=8192)
def _normalize_emoji_cached(text: str) -> str:
    return text.replace("\ufe0f", "").replace("\ufe0e", "").strip()


def normalize_emoji(value: Any) -> str:
    """Эмодзи без вариационного селектора: «❤️» и «❤» считаются одинаковыми."""
    return _normalize_emoji_cached(str(value or ""))


#: источник, под который построены быстрые эмодзи-индексы (PACK_EMOJIS могут
#: подменять в тестах — при смене словаря индексы пересобираются)
_EMOJI_INDEX_SOURCE: Any = None
_PACK_EMOJI_SETS: Dict[str, frozenset] = {}
_EMOJI_PACK_INDEX: Dict[str, Tuple[str, ...]] = {}
_EMOJI_PACK_ORDER: Dict[str, int] = {}


@lru_cache(maxsize=32768)
def _normalized_emoji_tuple(raw: Tuple[Any, ...]) -> frozenset:
    """Нормализованный набор эмодзи одного пака (кэш по сырому кортежу)."""
    items: List[str] = []
    seen: set = set()
    for value in raw:
        key = normalize_emoji(value)
        if key and key not in seen:
            seen.add(key)
            items.append(key)
    return frozenset(items)


def _pack_emoji_set(pack: str) -> frozenset:
    """Эмодзи одного пака: ленивая нормализация без сборки глобального индекса."""
    raw = PACK_EMOJIS.get(pack)
    if not raw:
        return frozenset()
    try:
        key = raw if isinstance(raw, tuple) else tuple(raw)
        return _normalized_emoji_tuple(key)
    except TypeError:
        # экзотический нехешируемый контейнер — считаем без кэша
        return frozenset(
            filter(None, (normalize_emoji(value) for value in raw))
        )


def _emoji_indexes() -> Tuple[Dict[str, frozenset], Dict[str, Tuple[str, ...]]]:
    """Быстрые индексы по PACK_EMOJIS: пак -> эмодзи и эмодзи -> паки.

    Строятся один раз на текущий словарь PACK_EMOJIS при первом обращении
    к обратному индексу (packs_by_emoji / packs_by_core_emojis / частота).
    Обычный поиск и проверка одного пака обходятся без сборки всех 500+ тыс.
    пар «пак-эмодзи»: ``_pack_emoji_set`` нормализует только нужные паки.
    """
    global _EMOJI_INDEX_SOURCE, _PACK_EMOJI_SETS, _EMOJI_PACK_INDEX, _EMOJI_PACK_ORDER
    source = PACK_EMOJIS
    if _EMOJI_INDEX_SOURCE is source:
        return _PACK_EMOJI_SETS, _EMOJI_PACK_INDEX
    sets: Dict[str, frozenset] = {}
    index: Dict[str, List[str]] = {}
    for pack in (source or {}):
        if not pack:
            continue
        items = _pack_emoji_set(pack)
        if not items:
            continue
        sets[pack] = items
        for key in items:
            bucket = index.get(key)
            if bucket is None:
                index[key] = [pack]
            else:
                bucket.append(pack)
    _EMOJI_INDEX_SOURCE = source
    _PACK_EMOJI_SETS = sets
    _EMOJI_PACK_INDEX = {key: tuple(packs) for key, packs in index.items()}
    _EMOJI_PACK_ORDER = {pack: pos for pos, pack in enumerate(all_packs())}
    return _PACK_EMOJI_SETS, _EMOJI_PACK_INDEX


def emoji_matches(pack: str, emojis: Sequence[str]) -> int:
    """Сколько эмодзи из списка реально есть в паке (по pack_emojis)."""
    wanted = {normalize_emoji(item) for item in emojis or () if item}
    wanted.discard("")
    if not wanted:
        return 0
    have = _pack_emoji_set(pack)
    if not have:
        return 0
    return len(wanted & have)


def packs_with_emoji(
    emojis: Sequence[str], packs: Optional[Sequence[str]] = None
) -> List[str]:
    """Паки, где есть хотя бы один из эмодзи (среди ``packs`` или всех)."""
    wanted = {normalize_emoji(item) for item in emojis or () if item}
    wanted.discard("")
    if not wanted:
        return []
    source = list(all_packs() if packs is None else packs)
    if not source:
        return []
    # Не собираем глобальный обратный индекс ради короткого пула: проверяем
    # эмодзи только у нужных паков (ленивый кэш на пак).
    return [pack for pack in source if _pack_emoji_set(pack) & wanted]


def rank_packs_by_emoji(packs: Sequence[str], emojis: Sequence[str]) -> List[str]:
    """Стабильно сортирует паки по числу совпавших эмодзи (при равенстве — порядок)."""
    return sorted(packs or (), key=lambda pack: -emoji_matches(pack, emojis))


def packs_by_emoji(
    emojis: Sequence[str],
    packs: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
) -> List[str]:
    """Паки, где реально есть нужные эмодзи, по редкости и числу совпадений.

    Это первый фильтр «из 20+ тысяч паков»: редкий эмодзи (😴, 🕵) весит
    больше частого (😂), несколько совпавших эмодзи суммируются. Возвращаются
    только паки с хотя бы одним совпадением — остальные отсеиваются сразу.
    При равном весе сохраняется порядок ``packs`` (или библиотеки).
    """
    wanted = [normalize_emoji(item) for item in emojis or () if item]
    wanted = [item for item in dict.fromkeys(wanted) if item]
    if not wanted:
        return []
    sets, index = _emoji_indexes()
    if not sets:
        return []
    present = [emoji for emoji in wanted if index.get(emoji)]
    if not present:
        return []
    total = max(1, len(sets))
    weights = {
        emoji: 1.0 + math.log(total / max(1, len(index[emoji]))) for emoji in present
    }
    scores: Dict[str, float] = {}
    for emoji in present:
        weight = weights[emoji]
        for pack in index[emoji]:
            scores[pack] = scores.get(pack, 0.0) + weight
    source = all_packs() if packs is None else list(dict.fromkeys(packs))
    hits = [pack for pack in source if pack in scores]
    hits.sort(key=lambda pack: -scores[pack])  # устойчиво: равные — в порядке source
    return hits if limit is None else hits[:limit]


def _emoji_family(emoji: str) -> frozenset:
    """Смысловая группа эмодзи по EMOJI_TOPICS: 🐶 и 🐕 — одна семья.

    Нужна, чтобы «собака в очках» (🐶, 🐕, 👓, 🕶) не считала пару 🐶+🐕
    полноценным «предмет + деталь»: очки обязаны быть отдельной деталью.
    """
    norm = normalize_emoji(emoji)
    if not norm:
        return frozenset()
    families = {
        topic
        for topic, values in EMOJI_TOPICS.items()
        if any(normalize_emoji(value) == norm for value in values or ())
    }
    return frozenset(families) if families else frozenset({norm})


def emoji_frequency(emoji: str) -> int:
    """В скольких паках есть эмодзи: чем меньше, тем реже и ценнее деталь."""
    _sets, index = _emoji_indexes()
    return len(index.get(normalize_emoji(emoji), ()))


def packs_by_core_emojis(
    emojis: Sequence[str], limit: Optional[int] = None
) -> List[str]:
    """Паки, где есть главная эмодзи описания И отдельная деталь.

    Для «кот в очках» (🐱 + 🕶) сначала идут паки, где есть и кот, и очки,
    а не любые паки с одним популярным эмодзи. Синонимы вроде 🐶/🐕 не
    считаются деталью. Внутри группы — сначала паки с первой (главной)
    деталью и без лишних эмодзи, затем более «шумные»; порядок стабильный.
    """
    wanted = [normalize_emoji(item) for item in emojis or () if item]
    wanted = [item for item in dict.fromkeys(wanted) if item]
    if len(wanted) < 2:
        return []
    sets, index = _emoji_indexes()
    if not sets:
        return []
    present = [emoji for emoji in wanted if index.get(emoji)]
    if len(present) < 2:
        return []
    subject = present[0]
    subject_family = _emoji_family(subject)
    details = [
        emoji
        for emoji in present[1:]
        if not (_emoji_family(emoji) & subject_family)
    ]
    if not details:
        return []
    first_detail = details[0]
    detail_set = set(details)
    total = max(1, len(sets))
    weights = {
        emoji: 1.0 + math.log(total / max(1, len(index[emoji]))) for emoji in present
    }
    matched: Dict[str, Set[str]] = {}
    for emoji in present:
        for pack in index[emoji]:
            matched.setdefault(pack, set()).add(emoji)
    rare_cut = max(250, int(total * 0.05))
    scored: List[Tuple[Tuple[int, int, int, float], str]] = []
    for pack, hits in matched.items():
        if subject not in hits:
            continue
        detail_hits = hits & detail_set
        if not detail_hits:
            continue
        first_hit = 1 if first_detail in hits else 0
        extra = len(detail_hits) - first_hit
        rare_hits = sum(
            1 for emoji in detail_hits if len(index[emoji]) <= rare_cut
        )
        weight = sum(weights[emoji] for emoji in detail_hits)
        key = (-first_hit, extra, -rare_hits, -weight)
        scored.append((key, pack))
    if not scored:
        return []
    scored.sort(key=lambda pair: pair[0])
    packs = [pack for _key, pack in scored]
    return packs if limit is None else packs[:limit]


def _character_word_match(
    needle: Tuple[str, str, bool, str],
    word: Tuple[str, str, bool, str],
) -> bool:
    """Имя персонажа/франшизы совпадает со словом пака.

    Сравниваем с началом слова («natsuki» → «natsukisubaru»), а не подстрокой:
    иначе «rick» цепляет «patrick», «brick», «cricket». Длинный хвост
    («morty» → «rickandmorty») разрешён только для слов от 5 букв.
    Транслитерацию («акэби» ↔ «akebi») сравниваем по латинской форме.
    """
    a, b = needle[0], word[0]
    if len(a) < 3 or not b:
        return False
    if a == b or b.startswith(a):
        return True
    if len(a) >= 5 and len(b) > len(a) and b.endswith(a):
        return True
    if needle[2] != word[2]:
        latin_a, latin_b = needle[3], word[3]
        if len(latin_a) >= 3 and latin_b.startswith(latin_a):
            return True
        # «морти» → morty: различается только последняя буква транслита
        if (
            len(latin_a) >= 4
            and len(latin_a) == len(latin_b)
            and latin_a[:-1] == latin_b[:-1]
        ):
            return True
    return False


def _needle_groups(raw: Any) -> List[List[Tuple[str, str, bool, str]]]:
    """Слова персонажа/франшизы: на слово — варианты (как есть + транслит).

    Транслит не должен считаться отдельным словом франшизы: иначе «Naruto» +
    «наруто» превращаются в два требования и совпадение с «Naruto» не проходит.
    """
    groups: List[List[Tuple[str, str, bool, str]]] = []
    seen: set = set()
    for word in _name_words(raw):
        key = _fold_text(str(word or "").strip())
        if not key or key in seen:
            continue
        seen.add(key)
        variants = _needle_variants(key)
        if variants:
            groups.append([_word_match_features(v) for v in variants])
    return groups


def packs_for_character(
    character: Any = "",
    franchise: Any = "",
    emojis: Sequence[str] = (),
    limit: int = 10,
) -> List[str]:
    """Паки персонажа по отличительным словам, по релевантности.

    Счёт: +3 — отличительное слово франшизы («doki», «ddlc»), +2 — имя
    персонажа («natsuki»), +1 — общие эмодзи пака с описанием. Общие слова
    вроде «club»/«anime» не считаются (см. ``COMMON_NAME_WORDS``).

    Если франшиза названа, а пака с ней нет, персонаж считается ненайденным:
    иначе «Natsuki» цепляет пак «Natsuki Subaru» из чужой серии.
    """
    char_groups = _needle_groups(character)
    fran_groups = _needle_groups(franchise)
    if not char_groups and not fran_groups:
        return []

    scored: List[Tuple[int, str]] = []
    franchise_found = False
    candidates = _name_candidate_packs([*char_groups, *fran_groups])
    for pack in candidates:
        words = _pack_match_features(pack)
        fran_flags = [
            any(
                _character_word_match(needle, word)
                for needle in group
                for word in words
            )
            for group in fran_groups
        ]
        matched_franchise = sum(1 for flag in fran_flags if flag)
        if len(fran_flags) <= 1:
            in_franchise = matched_franchise == 1
            franchise_side_hit = in_franchise
        else:
            # слова франшизы, которых нет в имени персонажа: «sailor»/«uniform»
            # у Akebi, «morty» у Rick — именно они доказывают нужную серию
            franchise_side_hit = bool(matched_franchise) and any(
                flag
                and not any(
                    _character_word_match(needle, char)
                    or _character_word_match(char, needle)
                    for needle in group
                    for char_group in char_groups
                    for char in char_group
                )
                for group, flag in zip(fran_groups, fran_flags)
            )
            required = (len(fran_groups) + 1) // 2
            in_franchise = (
                matched_franchise >= required and franchise_side_hit
            )
        # частичное совпадение по «своему» слову франшизы (Sailor Moon при
        # Akebi's Sailor Uniform) — чужая серия, не подставляем
        partial_franchise = (
            matched_franchise > 0 and not in_franchise and franchise_side_hit
        )
        in_character = any(
            _character_word_match(needle, word)
            for group in char_groups
            for needle in group
            for word in words
        )
        if not (in_franchise or in_character):
            continue
        if partial_franchise:
            continue
        score = (3 if in_franchise else 0) + (2 if in_character else 0)
        score += _pack_emoji_bonus(pack, emojis)
        franchise_found = franchise_found or in_franchise
        scored.append((score, pack))

    if not scored:
        return []
    if fran_groups and not franchise_found:
        return []  # франшиза известна, но её пака нет — чужого не подставляем
    scored.sort(key=lambda item: -item[0])
    return [pack for _score, pack in scored[:limit]]


def pack_title(pack: str) -> str:
    """Человеческое название набора (имя пака, если названия нет)."""
    return str(
        ANIME_NSFW_TITLES.get(pack)
        or FRESH_TITLES.get(pack)
        or PACK_TITLES.get(pack)
        or pack
    )


def _pack_word_match(token: str, word: str) -> bool:
    """Совпадение токена со словом пака: короткие токены — только точное.

    «рик» не должен цеплять «чика рика» (это другой персонаж), а «котик» →
    «кот» остаётся: префикс разрешён для слов от 4 букв. Слова из разных
    алфавитов сравниваем через транслитерацию: «морти» → morty.
    """
    a = _fold_text(str(token or "").strip())
    b = _fold_text(str(word or "").strip())
    if not a or not b:
        return False
    if len(a) < 4:
        return a == b
    return matches(token, word) or _cross_script_match(a, b)


#: служебные слова: в подборе паков не участвуют (нет темы — нет совпадения)
SEARCH_STOP_WORDS = frozenset({
    "от", "не", "это", "этого", "эта", "этот", "как", "что", "где", "для",
    "или", "мне", "мой", "моя", "тебе", "тебя", "был", "была", "они", "она",
    "оно", "всё", "все", "уже", "еще", "ещё", "and", "the", "for", "with",
    "you", "your", "this", "that", "not", "are", "was", "from",
})


@lru_cache(maxsize=None)
def _pack_category_cached(pack: str) -> Optional[str]:
    return pack_category(pack)


@lru_cache(maxsize=None)
def _word_match_features(word: str) -> Tuple[str, str, bool, str]:
    """(слово, стем, кириллица?, транслит) — считается один раз на слово."""
    folded = _fold_text(str(word or "").strip())
    return (
        folded,
        stem(folded),
        bool(_CYRILLIC_RE.search(folded)),
        _ru_to_latin(folded),
    )


@lru_cache(maxsize=None)
def _pack_features_for(
    pack: str, words: frozenset
) -> Tuple[Tuple[str, str, bool, str], ...]:
    return tuple(_word_match_features(word) for word in words)


def _pack_match_features(pack: str) -> Tuple[Tuple[str, str, bool, str], ...]:
    return _pack_features_for(pack, _pack_words_cached(pack))


@lru_cache(maxsize=None)
def _token_search_profile(
    token: str,
) -> Tuple[Tuple[str, str, bool, str], frozenset]:
    """Признаки токена и категории, чьи ключевые слова с ним совпадают."""
    raw = str(token or "")
    folded = _fold_text(raw.strip())
    features = (
        folded,
        stem(folded),
        bool(_CYRILLIC_RE.search(folded)),
        _ru_to_latin(folded),
    )
    categories = frozenset(
        key
        for key in CATEGORY_KEYS
        if any(
            matches(raw, keyword)
            for keyword in CATEGORIES[key]["keywords"]  # type: ignore[union-attr]
        )
    )
    return features, categories


def _match_features(
    token: Tuple[str, str, bool, str],
    word: Tuple[str, str, bool, str],
) -> bool:
    """Быстрый эквивалент _pack_word_match по заранее посчитанным признакам."""
    a, a_stem, a_cyr, a_translit = token
    b, b_stem, b_cyr, b_translit = word
    if not a or not b:
        return False
    if len(a) < 4:
        return a == b
    # matches(token, word): стемы равны или один — префикс другого
    if a_stem and b_stem:
        if a_stem == b_stem:
            return True
        short, long_ = (
            (a_stem, b_stem) if len(a_stem) <= len(b_stem) else (b_stem, a_stem)
        )
        if (
            len(short) >= 3
            and len(long_) - len(short) <= 3
            and long_.startswith(short)
        ):
            return True
    # _cross_script_match: разные алфавиты сравниваем через транслит
    if a_cyr != b_cyr:
        if a_cyr:
            latin, other = a_translit, b
        else:
            latin, other = a, b_translit
        if len(latin) >= 3 and other:
            short, long_ = (
                (latin, other) if len(latin) <= len(other) else (other, latin)
            )
            if (
                len(short) >= 3
                and len(long_) - len(short) <= 3
                and long_.startswith(short)
            ):
                return True
            if len(short) >= 3 and _one_edit_apart(latin, other):
                return True
    return False


def _token_pack_factor(token: str, pack: str) -> float:
    """Насколько токен относится к паку: 2.0 — имя/название, 0.35 — тема, 0 — нет."""
    features, categories = _token_search_profile(str(token or ""))
    for word_features in _pack_match_features(pack):
        if _match_features(features, word_features):
            return 2.0
    category = _pack_category_cached(pack)
    if not category:
        return 0.0
    return 0.35 if category in categories else 0.0


#: быстрый индекс для search_packs: биграмма слова пака -> паки. Любое
#: совпадение _match_features (равенство, стем, префикс, транслит, опечатка)
#: подразумевает общую биграмму, поэтому отсев кандидатов не меняет результат.
_PACK_WORD_INDEX_SIG: Any = None
_PACK_WORD_BIGRAMS: Dict[str, Tuple[str, ...]] = {}
_PACK_WORD_CATEGORIES: Dict[str, frozenset] = {}


def _pack_word_indexes(
    sig: Any,
) -> Tuple[Dict[str, Tuple[str, ...]], Dict[str, frozenset]]:
    global _PACK_WORD_INDEX_SIG, _PACK_WORD_BIGRAMS, _PACK_WORD_CATEGORIES
    if sig == _PACK_WORD_INDEX_SIG and _PACK_WORD_BIGRAMS:
        return _PACK_WORD_BIGRAMS, _PACK_WORD_CATEGORIES
    raw: Dict[str, List[str]] = {}
    packs = all_packs()
    for pack in packs:
        grams: set = set()
        for feat in _pack_match_features(pack):
            for value in (feat[0], feat[1], feat[3]):
                if len(value) >= 2:
                    for pos in range(len(value) - 1):
                        grams.add(value[pos : pos + 2])
        for gram in grams:
            raw.setdefault(gram, []).append(pack)
    _PACK_WORD_BIGRAMS = {gram: tuple(items) for gram, items in raw.items()}
    categories: Dict[str, frozenset] = {}
    for key in CATEGORY_KEYS:
        items = STICKER_PACKS.get(key, ())
        if items:
            categories[key] = frozenset(items)
    _PACK_WORD_CATEGORIES = categories
    _PACK_WORD_INDEX_SIG = sig
    return _PACK_WORD_BIGRAMS, _PACK_WORD_CATEGORIES


@lru_cache(maxsize=4096)
def _token_pack_hits_cached(
    token: str, hits_sig: Any
) -> Tuple[Tuple[str, float], ...]:
    """Все паки подбора, где токен дал ненулевой множитель (кэш по вселенной)."""
    bigrams, category_packs = _pack_word_indexes(hits_sig)
    features, categories = _token_search_profile(token)
    candidates: set = set()
    for value in (features[0], features[1], features[3]):
        if len(value) >= 2:
            for pos in range(len(value) - 1):
                bucket = bigrams.get(value[pos : pos + 2])
                if bucket:
                    candidates.update(bucket)
    for key in categories:
        bucket_cats = category_packs.get(key)
        if bucket_cats:
            candidates.update(bucket_cats)
    if not candidates:
        return ()
    hits: List[Tuple[str, float]] = []
    for pack in all_packs():
        if pack not in candidates:
            continue
        factor = _token_pack_factor(token, pack)
        if factor:
            hits.append((pack, factor))
    return tuple(hits)


def _token_pack_hits(token: str, hits_sig: Any) -> Tuple[Tuple[str, float], ...]:
    return _token_pack_hits_cached(str(token or ""), hits_sig)


def token_weight(token: str, total: int, hits: int) -> float:
    """Вес токена по редкости: редкое слово важнее частого (мем/смешное)."""
    if total <= 0:
        return 1.0
    frequency = max(1, min(hits, total))
    return 1.0 + math.log(total / frequency)


def search_packs(tokens: Sequence[str], emojis: Sequence[str] = ()) -> List[str]:
    """Паки стикеров под запрос, по релевантности (вес токенов + эмодзи).

    Счёт пака — сумма весов совпавших токенов; вес = редкость слова
    (``1 + log(N / df)``), поэтому «морти» весит десятки «мем»/«смешное».
    Свежие и современные наборы (FRESH_MODERN/PACKS_FRESH, MODERN_PACKS)
    получают один небольшой бонус: при равном счёте они идут первыми.
    Пак, в котором реально есть нужные эмодзи (pack_emojis), получает
    +0.5 за каждый совпавший эмодзи (максимум +1.5).
    Если не подошёл ни один пак, но тема запроса узнаётся по эмодзи
    (например, «клоун» → 🤡), возвращаются паки связанных категорий.
    """
    token_list: List[str] = []
    for raw in tokens or ():
        value = _fold_text(str(raw or "").strip())
        if len(value) >= 3 and value not in SEARCH_STOP_WORDS and value not in token_list:
            token_list.append(value)
    if not token_list:
        return []
    # Целая фан-фраза («пять ночей с фредди») заменяется каноническим
    # названием пака («фнаф»), чтобы имя находилось и по описанию.
    token_list = _apply_query_phrases(token_list)

    wanted_emojis = [str(item) for item in emojis or () if item]
    if not wanted_emojis:
        wanted_emojis = list(emoji_for_tokens(token_list))

    # незнакомые слова (имя персонажа/франшизы) ищем прямо в названиях паков:
    # для нескольких слов требуем совпадения всех (иначе «прикол» ловится «риком»)
    unknown = [t for t in token_list if not known_token(t)]
    name_hits = packs_by_name(unknown, require_all=len(unknown) > 1)

    packs_all = all_packs()
    total = len(packs_all)
    scores: Dict[str, float] = {}
    # Один и тот же токен («funny», «cats», «sad») встречается в запросах
    # постоянно: кэшируем список паков с множителями на текущую вселенную.
    hits_sig = (
        len(packs_all),
        hash(tuple(packs_all)),
        len(PACK_TITLES),
        hash(tuple(PACK_TITLES.items())),
        len(FRESH_TITLES),
        hash(tuple(FRESH_TITLES.items())),
        id(PACK_EMOJIS),
        len(PACK_EMOJIS),
        tuple(len(STICKER_PACKS.get(key, ())) for key in CATEGORY_KEYS),
    )
    for token in token_list:
        hits = _token_pack_hits(token, hits_sig)
        weight = token_weight(token, total, len(hits))
        for pack, factor in hits:
            scores[pack] = scores.get(pack, 0.0) + weight * factor

    if scores:
        # современность и эмодзи — небольшие бонусы, слово-совпадение важнее
        wanted_norm = frozenset(
            filter(None, (normalize_emoji(item) for item in wanted_emojis))
        )
        emoji_counts: Dict[str, int] = {}
        if wanted_norm:
            for pack in scores:
                have = _pack_emoji_set(pack)
                if have:
                    count = len(wanted_norm & have)
                    if count:
                        emoji_counts[pack] = count
        ranked = [
            (
                pack,
                score
                + (
                    MODERN_BONUS
                    if (pack in MODERN_PACKS or is_fresh_pack(pack))
                    else 0.0
                )
                + min(1.5, 0.5 * emoji_counts.get(pack, 0)),
            )
            for pack, score in scores.items()
        ]
        # стабильная сортировка: при равном счёте остаётся прежний порядок
        ranked.sort(key=lambda pair: -pair[1])
        return _prepend_unique(name_hits, [pack for pack, _score in ranked])

    if name_hits:
        return name_hits

    # фолбэк по эмодзи-темам: «клоун» → 🤡 → funny/memes
    emojis = emoji_for_tokens(token_list)
    if not emojis:
        return []
    fallback_categories: Set[str] = set()
    for emoji in emojis:
        for category in EMOJI_CATEGORIES.get(emoji, ()):
            if category in STICKER_PACKS:
                fallback_categories.add(category)
    hits: List[str] = []
    for category in CATEGORY_KEYS:
        if category in fallback_categories:
            for pack in STICKER_PACKS.get(category, []):
                if pack not in hits:
                    hits.append(pack)
    return hits


#: исходная функция search_packs: бот видит, что её подменили в тесте, и не
#: подмешивает свои name-хиты поверх подставленной выдачи.
_ORIGINAL_SEARCH_PACKS = search_packs


#: Темы стикеров -> подходящие эмодзи (каждый стикер в наборе помечен эмодзи).
EMOJI_TOPICS: Dict[str, List[str]] = {
    # эмоции
    "смех": ["😂", "😆", "😅", "😹", "🤣", "😄"],
    "смешное": ["😂", "😆", "😅", "😹", "🤣"],
    "funny": ["😂", "😆", "😅", "😹"],
    "радость": ["😊", "😄", "🥳", "😁"],
    "любовь": ["❤️", "😍", "😘", "🥰", "💕", "💖"],
    "love": ["❤️", "😍", "😘", "🥰"],
    "грусть": ["😢", "😭", "😔", "🥲"],
    "sad": ["😢", "😭", "😔"],
    "злость": ["😡", "🤬", "😠", "👿"],
    "angry": ["😡", "🤬", "😠"],
    "привет": ["👋", "🙋", "😊", "🤗"],
    "hello": ["👋", "🙋", "😊"],
    "пока": ["👋", "🙋", "😢"],
    "спасибо": ["🙏", "😊", "❤️"],
    "thanks": ["🙏", "😊"],
    "реакции": ["😲", "🤯", "😱", "👍", "🔥"],
    "шок": ["😲", "🤯", "😱"],
    "милота": ["🥰", "😍", "🌸", "🐻"],
    "сон": ["😴", "💤", "🥱"],
    "sleep": ["😴", "💤"],
    # звери
    "кот": ["🐱", "🐈", "😺", "😸", "😻"],
    "котики": ["🐱", "🐈", "😺", "😸", "😻"],
    "cat": ["🐱", "🐈", "😺", "😸"],
    "собака": ["🐶", "🐕", "🐩"],
    "собаки": ["🐶", "🐕", "🐩"],
    "dog": ["🐶", "🐕", "🐩"],
    "животные": ["🐻", "🦊", "🐧", "🦉", "🐰"],
    # прочее
    "еда": ["🍕", "🍔", "🍟", "🍰", "🍩", "☕"],
    "food": ["🍕", "🍔", "🍟", "🍰"],
    "танец": ["💃", "🕺", "🎉"],
    "танцы": ["💃", "🕺", "🎉"],
    "dance": ["💃", "🕺"],
    "праздник": ["🎉", "🎊", "🎂", "🎁", "🎄"],
    "спорт": ["⚽", "🏀", "💪", "🏆"],
    "аниме": ["😺", "✨", "💖", "🌸"],
    "мемы": ["😂", "🤣", "😹", "🗿"],
    # расширенные темы и синонимы
    "мем": ["😂", "🤣", "😹", "🗿"],
    "клоун": ["🤡", "🎪"],
    "цирк": ["🤡", "🎪"],
    "шут": ["😂", "🤡"],
    "шутка": ["😂", "🤣"],
    "прикол": ["😂", "🤣"],
    "секрет": ["🤫", "🙊"],
    "тайна": ["🤫", "🕵️"],
    "текст": ["📝", "✍️"],
    "надпись": ["📝"],
    "школа": ["🏫", "📚"],
    "учеба": ["🏫", "📚"],
    "работа": ["💼"],
    "деньги": ["💰", "💸"],
    "игры": ["🎮", "🕹️"],
    "игра": ["🎮"],
    "музыка": ["🎵", "🎶", "🎧"],
    "кофе": ["☕"],
    "пиво": ["🍺", "🍻"],
    "курить": ["🚬"],
    "злой": ["😡", "😠", "🤬"],
    "бесит": ["😡", "🤬"],
    "пофиг": ["🤷"],
    "плевать": ["🤷"],
    "спит": ["😴", "💤"],
    "ест": ["😋", "🍽️"],
    "плачет": ["😭", "😢"],
    "танцует": ["💃", "🕺"],
    "думает": ["🤔", "🧐"],
}

#: эмодзи -> категории стикеров, к которым относится тема (для фолбэка поиска)
EMOJI_CATEGORIES: Dict[str, List[str]] = {
    "🤡": ["funny", "memes"],
    "🎪": ["funny", "memes"],
    "😂": ["funny", "memes"],
    "🤣": ["funny", "memes"],
    "😆": ["funny"],
    "😅": ["funny"],
    "😄": ["funny"],
    "😹": ["funny", "memes", "cats"],
    "🗿": ["memes", "funny"],
    "🤫": ["reactions"],
    "🙊": ["reactions"],
    "🕵️": ["reactions"],
    "📝": ["memes"],
    "✍️": ["memes"],
    "🏫": ["memes", "funny"],
    "📚": ["memes", "funny"],
    "💼": ["memes", "funny"],
    "💰": ["memes", "funny"],
    "💸": ["memes", "funny"],
    "🎮": ["memes", "funny"],
    "🕹️": ["memes", "funny"],
    "🎵": ["dance"],
    "🎶": ["dance"],
    "🎧": ["dance"],
    "☕": ["food"],
    "🍺": ["food", "holiday"],
    "🍻": ["food", "holiday"],
    "🚬": ["memes", "funny"],
    "😡": ["reactions"],
    "😠": ["reactions"],
    "🤬": ["reactions"],
    "🤷": ["reactions"],
    "😴": ["sleep"],
    "💤": ["sleep"],
    "😋": ["food"],
    "🍽️": ["food"],
    "😭": ["reactions"],
    "😢": ["reactions"],
    "💃": ["dance"],
    "🕺": ["dance"],
    "🤔": ["reactions", "memes"],
    "🧐": ["reactions", "memes"],
}


def emoji_for_tokens(tokens: Sequence[str]) -> Set[str]:
    """Набор эмодзи, подходящих теме запроса (пусто — тема не про эмоции)."""
    found: Set[str] = set()
    token_list = [t for t in tokens if t]
    for topic, emojis in EMOJI_TOPICS.items():
        if any(matches(token, topic) for token in token_list):
            found.update(emojis)
    return found


def ordered_emoji_for_tokens(tokens: Sequence[str]) -> List[str]:
    """Эмодзи по словам запроса с сохранением порядка (объект — первым).

    В отличие от ``emoji_for_tokens`` (множество) не перемешивает эмодзи:
    «кот в очках танцует» без AI даёт сначала эмодзи кота, потом танец —
    это нужно для ``packs_by_core_emojis`` (первый эмодзи = главный объект).
    """
    found: List[str] = []
    for token in tokens or ():
        if not token:
            continue
        for topic, emojis in EMOJI_TOPICS.items():
            if not matches(token, topic):
                continue
            for emoji in emojis:
                value = normalize_emoji(emoji)
                if value and value not in found:
                    found.append(value)
    return found


#: дополнительные переводы русских слов для Giphy (вне категорий)
GIPHY_EXTRA: Dict[str, str] = {
    "привет": "hello", "приветик": "hello", "здравствуй": "hello",
    "пока": "bye", "спасибо": "thank you", "благодарю": "thank you",
    "грустно": "sad", "грусть": "sad", "плачу": "crying",
    "злой": "angry", "злость": "angry", "устал": "tired", "устала": "tired",
    "радость": "happy", "счастье": "happy", "круто": "cool",
    "дождь": "rain", "снег": "snow", "город": "city", "море": "sea",
    "машина": "car", "музыка": "music", "игра": "game", "работа": "work",
    "школа": "school", "дом": "home", "время": "time", "деньги": "money",
}


def known_token(token: str) -> bool:
    """Есть ли слово в словарях тем (категории, эмодзи-темы, переводы)."""
    if not token:
        return False
    for key in CATEGORY_KEYS:
        keywords: Iterable[str] = CATEGORIES[key]["keywords"]  # type: ignore[assignment]
        if any(matches(token, keyword) for keyword in keywords):
            return True
    if any(matches(token, topic) for topic in EMOJI_TOPICS):
        return True
    return token in GIPHY_EXTRA


def unknown_tokens(tokens: Sequence[str]) -> List[str]:
    """Слова запроса, которых нет ни в одном словаре тем."""
    return [token for token in tokens if token and not known_token(token)]


def related_categories(tokens: Sequence[str]) -> List[str]:
    """Близкие категории: прямое совпадение, иначе через эмодзи-темы."""
    token_list = [t for t in tokens if t]
    if not token_list:
        return []
    direct = categories_for_tokens(token_list)
    if direct:
        return direct
    linked: List[str] = []
    for topic, emojis in EMOJI_TOPICS.items():
        if not any(matches(token, topic) for token in token_list):
            continue
        for emoji in emojis:
            for category in EMOJI_CATEGORIES.get(emoji, ()):
                if category in CATEGORIES and category not in linked:
                    linked.append(category)
    return linked


def close_category(tokens: Sequence[str]) -> Optional[str]:
    """Первая близкая категория для запроса или None."""
    related = related_categories(tokens)
    return related[0] if related else None


def giphy_query_for_tokens(tokens: Sequence[str]) -> str:
    """Перевод русского запроса в английский запрос для Giphy."""
    for category in categories_for_tokens(tokens):
        return str(CATEGORIES[category]["en"])

    translated = [GIPHY_EXTRA[t] for t in tokens if t in GIPHY_EXTRA]
    if translated:
        return " ".join(translated)
    return " ".join(tokens)

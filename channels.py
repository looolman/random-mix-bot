"""Каталог проверенных Telegram-каналов реальных людей для фичи «Рандомный канал».

Исключены: казино, ставки, крипто-скам, чернуха, насилие, 18+ и наркотики.
Только авторские блоги, творчество, юмор, путешествия, технологии и жизнь.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from typing import Any, Dict, List, Optional, Sequence

log = logging.getLogger("randomix.channels")

CATALOG_FILE = "channels.json"  # bundled catalog (shipped with deploy)
STATE_FILE = "channels_state.json"  # per-user history (remote-synced)
# Backward-compat name used by older code/imports.
CHANNELS_FILE = CATALOG_FILE

#: Стоп-слова/фразы для модерации каналов (на случай добавления пользователями)
STOP_PHRASES = (
    "1win", "казино", "casino", "вавада", "vavada", "слот", "фриспин",
    "ставк на спорт", "букмекер", "беттинг", "1xbet", "melbet", "мелбет",
    "прогноз на матч", "договорняк", "договорной матч",
    "18+", "порно", "porn", "секс", "sex", "эротик", "onlyfans", "онлифанс",
    "наркот", "мефедрон", "меф ", "бошк", "закладк", "hydra", "даркнет", "darknet",
    "крипта сигнал", "криптосигнал", "crypto signal",
    "раскрутка", "схема заработка", "быстрый заработок", "заработок без влож",
    "пассивный доход", "инвестиции гарант", "гарантированн", "пирамида",
    "обнал", "скам", "scam", "фишинг", "phishing",
    "убийств", "расчленен", "кровав", "трэш-контент", "жесть 18",
)

STOP_RE = re.compile(
    r"(?iu)(?:" + "|".join(re.escape(x) for x in STOP_PHRASES) + r")"
    r"|(?<![A-Za-zА-Яа-я0-9_])(?:bet)(?![A-Za-zА-Яа-я0-9_])"
    r"|(?<![A-Za-zА-Яа-я0-9_])(?:клад|заклад)(?![A-Za-zА-Яа-я0-9_])"
    r"|(?<![A-Za-zА-Яа-я0-9_])(?:слив)(?![A-Za-zА-Яа-я0-9_])"
)

#: Проверенная начальная база интересных каналов реальных авторов
DEFAULT_CHANNELS: List[Dict[str, Any]] = [
    {
        "id": "chem_zanyatsya",
        "username": "chem_zanyatsya",
        "link": "https://t.me/chem_zanyatsya",
        "title": "Чем заняться?",
        "desc": "Интересные занятия, сайты, игры и идеи, как провести время с пользой и удовольствием.",
        "category": "🎉 Хобби и отдых",
    },
    {
        "id": "kinopoisk",
        "username": "kinopoisk",
        "link": "https://t.me/kinopoisk",
        "title": "Кинопоиск",
        "desc": "Новости кино, классные сериалы, подборки фильмов на вечер и мемные разборы.",
        "category": "🎬 Кино и сериалы",
    },
    {
        "id": "doyouknowthat",
        "username": "doyouknowthat",
        "link": "https://t.me/doyouknowthat",
        "title": "Факты каждый день",
        "desc": "Невероятные факты обо всем на свете: наука, космос, природа и история простых вещей.",
        "category": "💡 Наука и факты",
    },
    {
        "id": "techno_life",
        "username": "techno_life",
        "link": "https://t.me/techno_life",
        "title": "Мир IT и гаджетов",
        "desc": "Простыми словами о новых технологиях, полезных нейросетях и крутых приложениях.",
        "category": "💻 Технологии",
    },
    {
        "id": "pro_memes",
        "username": "pro_memes",
        "link": "https://t.me/pro_memes",
        "title": "Клуб добрых мемов",
        "desc": "Уютные, добрые и смешные мемы на каждый день без негатива и токсичности.",
        "category": "😜 Юмор и мемы",
    },
    {
        "id": "knigi_audit",
        "username": "knigi_audit",
        "link": "https://t.me/knigi_audit",
        "title": "Книжная полка",
        "desc": "Честные короткие отзывы о книгах, которые читаются на одном дыхании за пару вечеров.",
        "category": "📚 Книги и мысли",
    },
    {
        "id": "animal_cute",
        "username": "animal_cute",
        "link": "https://t.me/animal_cute",
        "title": "Животный мир",
        "desc": "Милые животные, забавные повадки питомцев и удивительные уголки дикой природы.",
        "category": "🦊 Животные",
    },
    {
        "id": "travel_secret",
        "username": "travel_secret",
        "link": "https://t.me/travel_secret",
        "title": "Заметки путешественника",
        "desc": "Красивейшие места планеты, бюджетные маршруты и советы тем, кто мечтает о поездках.",
        "category": "🌍 Путешествия",
    },
    {
        "id": "music_vibes",
        "username": "music_vibes",
        "link": "https://t.me/music_vibes",
        "title": "Музыка на вечер",
        "desc": "Атмосферные треки, инди-находки и плейлисты под любое настроение.",
        "category": "🎵 Музыка",
    },
    {
        "id": "cook_easy",
        "username": "cook_easy",
        "link": "https://t.me/cook_easy",
        "title": "Простые рецепты",
        "desc": "Вкусные блюда из обычных продуктов за 15-20 минут, когда лень долго готовить.",
        "category": "🍕 Еда и рецепты",
    },
]


def _bundled_catalog_path() -> str:
    # ??????? ???????????? ?????? ? ????? (deploy). ??? ?? runtime-state.
    here = os.path.dirname(__file__)
    candidate = os.path.join(here, CATALOG_FILE)
    if os.path.exists(candidate):
        return candidate
    return CATALOG_FILE


def _load_catalog_file(path: str) -> List[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            items = data.get("channels")
        elif isinstance(data, list):
            items = data
        else:
            items = None
        if isinstance(items, list):
            out: List[Dict[str, Any]] = []
            seen: set[str] = set()
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                username = str(raw.get("username") or "").strip().lstrip("@")
                if not username:
                    continue
                low = username.lower()
                if low in seen:
                    continue
                seen.add(low)
                out.append(
                    {
                        "id": str(raw.get("id") or low),
                        "username": username,
                        "link": str(raw.get("link") or f"https://t.me/{username}"),
                        "title": str(raw.get("title") or username),
                        "desc": str(raw.get("desc") or f"Telegram-????? @{username}"),
                        "category": str(raw.get("category") or "?? ?????"),
                    }
                )
            return out
    except Exception as exc:
        log.warning("??????: ?????? ???????? ???????? (%s)", type(exc).__name__)
    return []


class ChannelStore:
    """????????? ??????? ? ??????? ??????? ?????????????.

    ??????? ??????? ? ??????? bundled-?????? (channels.json), ???????????? ? ???????.
    ??????? ??????? ? ????????? runtime-state (channels_state.json), ????????? ????? remote_state.
    """

    def __init__(self, path: Optional[str] = None, catalog_path: Optional[str] = None) -> None:
        # `path` ?????? ??????? ??????? (state). ??? ???????? ????????????? ?? ???????
        # ??????? {channels, history} ???? ?????? history/channels.
        self.path = path
        self.catalog_path = catalog_path or _bundled_catalog_path()
        self.channels: List[Dict[str, Any]] = list(DEFAULT_CHANNELS)
        #: user_id -> ?????? id ????????????? ??????? (?? 200 ??)
        self.history: Dict[int, List[str]] = {}
        self._load_catalog()
        if path:
            self._load_state()

    def _load_catalog(self) -> None:
        catalog = _load_catalog_file(self.catalog_path)
        if catalog:
            self.channels = catalog

    def _load_state(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                # Backward compat: ?????? channels.json ??? ????????? ? ???????, ? ???????.
                hist = data.get("history")
                if isinstance(hist, dict):
                    self.history = {
                        int(k): [str(x) for x in v if str(x)]
                        for k, v in hist.items()
                        if str(k).isdigit() and isinstance(v, list)
                    }
                custom = data.get("channels")
                if isinstance(custom, list) and len(custom) > len(self.channels):
                    # ???? ? state ???????? ????? ?????? ??????? (????????, ?????? remote-????),
                    # ?????????? ??? ??? ????????.
                    parsed = []
                    seen: set[str] = set()
                    for raw in custom:
                        if not isinstance(raw, dict):
                            continue
                        username = str(raw.get("username") or "").strip().lstrip("@")
                        low = username.lower()
                        if not low or low in seen:
                            continue
                        seen.add(low)
                        parsed.append(
                            {
                                "id": str(raw.get("id") or low),
                                "username": username,
                                "link": str(raw.get("link") or f"https://t.me/{username}"),
                                "title": str(raw.get("title") or username),
                                "desc": str(raw.get("desc") or f"Telegram-????? @{username}"),
                                "category": str(raw.get("category") or "?? ?????"),
                            }
                        )
                    if len(parsed) > len(self.channels):
                        self.channels = parsed
            elif isinstance(data, list):
                # ????????????? legacy-??????.
                pass
        except Exception as exc:
            log.warning("??????: ?????? ???????? state (%s)", type(exc).__name__)

    def save(self) -> None:
        if not self.path:
            return
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "history": {str(k): v[-200:] for k, v in self.history.items()},
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            os.replace(tmp, self.path)
            try:
                import remote_state
                remote_state.notify(self.path)
            except Exception:
                pass
        except Exception as exc:
            log.warning("??????: ?????? ?????????? (%s)", type(exc).__name__)
            try:
                os.remove(tmp)
            except OSError:
                pass

    @staticmethod
    def is_safe(channel: Dict[str, Any]) -> bool:
        text = " ".join(
            str(channel.get(k) or "") for k in ("title", "desc", "username", "link", "category")
        )
        return STOP_RE.search(text) is None

    def pick(self, user_id: int, rng: Optional[random.Random] = None) -> Optional[Dict[str, Any]]:
        """??????? ????????? ?????????? ????? ??? ???????? ??? ????????????."""
        rng = rng or random
        safe_channels = [c for c in self.channels if self.is_safe(c)]
        if not safe_channels:
            return None
        seen = set(self.history.get(user_id, []))
        available = [c for c in safe_channels if str(c.get("id") or "") not in seen]
        if not available:
            # ??? ??????????? ? ???????? ???? ??????.
            self.history[user_id] = []
            available = list(safe_channels)

        chosen = rng.choice(available)
        cid = str(chosen.get("id") or "")
        if cid:
            user_hist = self.history.setdefault(user_id, [])
            user_hist.append(cid)
            if len(user_hist) > 200:
                del user_hist[:-200]
            self.save()
        return chosen

    def report(self, channel_id: str) -> None:
        """Пожаловаться на канал: если жалоб много, канал скрывается."""
        for c in self.channels:
            if c.get("id") == channel_id:
                c["reports"] = c.get("reports", 0) + 1
                if c["reports"] >= 3:
                    self.channels.remove(c)
                self.save()
                break

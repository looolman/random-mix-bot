"""Рост «Рандомчика»: рефералы, приглашения и статистика владельца.

Хранилище — JSON-файл (по умолчанию ``growth.json`` рядом с ботом):

    {
      "users": {
        "<id>": {
          "invited_by": 123 | null, "rewarded": false,
          "invited_count": 0, "earned": 0,
          "first_seen": "2026-01-01T12:00:00", "last_seen": "2026-01-01T12:00:00"
        }
      },
      "stats": {
        "started_total": 0, "searches_total": 0, "searches_today": 0,
        "day": "2026-01-01", "premium_total": 0, "credits_spent": 0,
        "credits_bought": 0, "credits_purchases": 0, "stars_total": 0
      }
    }

Запись атомарная (временный файл + ``os.replace``), операции под
``asyncio.Lock``. Битый или отсутствующий файл не роняет бота: стартуем с
пустого состояния, а файл не трогаем до первой реальной записи.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

import remote_state

log = logging.getLogger("randomix.growth")

#: бонус пригласившему, когда друг сделал первый платный поиск
REF_BONUS_INVITER = 25
#: бонус приглашённому за тот же первый поиск
REF_BONUS_INVITEE = 25
#: шаблон персональной ссылки (вместо <id> подставляется id пользователя)
REF_LINK = "https://t.me/Random_gifsbot?start=ref_"


def _clean_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _empty_stats() -> Dict[str, Any]:
    return {
        "started_total": 0,
        "searches_total": 0,
        "searches_today": 0,
        "day": _today(),
        "premium_total": 0,
        "credits_spent": 0,
        "credits_bought": 0,
        "credits_purchases": 0,
        "stars_total": 0,
    }


def _default_user() -> Dict[str, Any]:
    return {
        "invited_by": None,
        "rewarded": False,
        "invited_count": 0,
        "earned": 0,
        "first_seen": None,
        "last_seen": None,
    }


class GrowthStore:
    """Рефералы и счётчики роста в JSON-файле (или в памяти при path=None)."""

    def __init__(self, path: Optional[str] = "growth.json") -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._users: Dict[str, Dict[str, Any]] = {}
        self._stats: Dict[str, Any] = _empty_stats()
        self._load()

    # --- загрузка и сохранение ---------------------------------------------

    def _load(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return
        except Exception as exc:
            # битый JSON: стартуем с пустого, файл не удаляем
            log.warning(
                "Файл роста %s не читается (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            log.warning("Файл роста %s странного формата — стартуем с пустого", self.path)
            return
        try:
            users = data.get("users")
            if isinstance(users, dict):
                for key, record in users.items():
                    if not isinstance(record, dict):
                        continue
                    uid = str(_clean_int(key, -1))
                    if uid == "-1":
                        continue
                    inviter_raw = record.get("invited_by")
                    inviter: Optional[int] = None
                    if inviter_raw is not None:
                        parsed = _clean_int(inviter_raw, -1)
                        inviter = parsed if parsed > 0 else None
                    self._users[uid] = {
                        "invited_by": inviter,
                        "rewarded": bool(record.get("rewarded")),
                        "invited_count": max(0, _clean_int(record.get("invited_count"))),
                        "earned": max(0, _clean_int(record.get("earned"))),
                        "first_seen": record.get("first_seen") or None,
                        "last_seen": record.get("last_seen") or None,
                    }
            stats = data.get("stats")
            if isinstance(stats, dict):
                merged = _empty_stats()
                for field in (
                    "started_total",
                    "searches_total",
                    "searches_today",
                    "premium_total",
                    "credits_spent",
                    "credits_bought",
                    "credits_purchases",
                    "stars_total",
                ):
                    merged[field] = max(0, _clean_int(stats.get(field)))
                day = stats.get("day")
                if isinstance(day, str) and day:
                    merged["day"] = day
                self._stats = merged
        except Exception as exc:
            log.warning(
                "Файл роста %s не разобрался (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            self._users = {}
            self._stats = _empty_stats()

    def _save(self) -> None:
        if not self.path:
            return
        data = {"users": self._users, "stats": self._stats}
        tmp = f"{self.path}.tmp"
        try:
            directory = os.path.dirname(os.path.abspath(self.path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception as exc:
            log.warning("Не удалось сохранить рост (%s)", type(exc).__name__)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        remote_state.notify(self.path)

    def _record(self, user_id: int) -> Dict[str, Any]:
        key = str(_clean_int(user_id))
        record = self._users.get(key)
        if record is None:
            record = _default_user()
            self._users[key] = record
        return record

    def _roll_day(self) -> bool:
        today = _today()
        if self._stats.get("day") != today:
            self._stats["day"] = today
            self._stats["searches_today"] = 0
            return True
        return False

    # --- пользователи и рефералы -------------------------------------------

    async def remember_user(self, user_id: int) -> bool:
        """Запомнить пользователя; True — если он новый (первый раз видим)."""
        async with self._lock:
            key = str(_clean_int(user_id))
            now_iso = _now_iso()
            record = self._users.get(key)
            is_new = record is None
            if is_new:
                record = _default_user()
                record["first_seen"] = now_iso
                self._users[key] = record
                self._roll_day()
                self._stats["started_total"] = (
                    int(self._stats.get("started_total") or 0) + 1
                )
            record["last_seen"] = now_iso
            self._save()
            return is_new

    async def set_inviter(self, user_id: int, inviter_id: int) -> bool:
        """Запомнить, кто пригласил; нельзя себя, повторно и после награды."""
        uid = _clean_int(user_id)
        inviter = _clean_int(inviter_id)
        if inviter <= 0 or inviter == uid:
            return False
        async with self._lock:
            record = self._record(uid)
            if record.get("invited_by") is not None or record.get("rewarded"):
                return False
            record["invited_by"] = inviter
            self._save()
            return True

    async def pending_referral(self, user_id: int) -> Optional[int]:
        """Кто пригласил пользователя, если бонус ещё не начислен."""
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record or record.get("rewarded"):
                return None
            inviter = record.get("invited_by")
            return int(inviter) if inviter else None

    async def mark_rewarded(self, user_id: int) -> Optional[int]:
        """Отметить реферала награждённым; вернуть пригласившего (один раз)."""
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record or record.get("rewarded"):
                return None
            inviter = record.get("invited_by")
            if not inviter:
                return None
            record["rewarded"] = True
            self._save()
            return int(inviter)

    async def add_invited(self, inviter_id: int, credits: int) -> None:
        """Учесть приглашённого друга и заработанные на нём кредиты."""
        async with self._lock:
            record = self._record(inviter_id)
            record["invited_count"] = int(record.get("invited_count") or 0) + 1
            record["earned"] = int(record.get("earned") or 0) + max(0, _clean_int(credits))
            self._save()

    async def user_info(self, user_id: int) -> Dict[str, Any]:
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record:
                return _default_user()
            return dict(record)

    # --- счётчики статистики -----------------------------------------------

    async def record_search(self) -> None:
        async with self._lock:
            self._roll_day()
            self._stats["searches_total"] = int(self._stats.get("searches_total") or 0) + 1
            self._stats["searches_today"] = int(self._stats.get("searches_today") or 0) + 1
            self._save()

    async def record_payment(self, kind: str, stars: int) -> None:
        """Учесть платёж звёздами: kind — "credits" или "premium"."""
        async with self._lock:
            value = str(kind or "").strip().lower()
            if value == "premium":
                self._stats["premium_total"] = int(self._stats.get("premium_total") or 0) + 1
            else:
                self._stats["credits_purchases"] = (
                    int(self._stats.get("credits_purchases") or 0) + 1
                )
            self._stats["stars_total"] = int(self._stats.get("stars_total") or 0) + max(
                0, _clean_int(stars)
            )
            self._save()

    async def record_credits_spent(self, amount: int) -> None:
        async with self._lock:
            current = int(self._stats.get("credits_spent") or 0) + _clean_int(amount)
            self._stats["credits_spent"] = max(0, current)
            self._save()

    async def record_credits_bought(self, amount: int) -> None:
        async with self._lock:
            self._stats["credits_bought"] = int(
                self._stats.get("credits_bought") or 0
            ) + max(0, _clean_int(amount))
            self._save()

    async def stats(self) -> Dict[str, Any]:
        """Сводка для владельца: счётчики, пользователи, новые за сегодня."""
        async with self._lock:
            if self._roll_day():
                self._save()
            today = str(self._stats.get("day") or "")
            out: Dict[str, Any] = dict(self._stats)
            out["users"] = len(self._users)
            out["new_today"] = sum(
                1
                for record in self._users.values()
                if today and str(record.get("first_seen") or "").startswith(today)
            )
            out["invited_total"] = sum(
                int(record.get("invited_count") or 0)
                for record in self._users.values()
            )
            return out

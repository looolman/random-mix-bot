"""Premium «Рандомчика»: подписка за звёзды и лимиты рандома.

Хранилище — JSON-файл (по умолчанию ``premium.json`` рядом с ботом):

    {
      "users": {
        "<id>": {
          "premium_until": 1730000000 | null,
          "random": {
            "gif": {"start": 1729000000, "count": 0},
            "sticker": {"start": 1729000000, "count": 0}
          }
        }
      },
      "payments": ["<telegram_payment_charge_id>", ...]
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
import time
from typing import Any, Dict, List, Optional, Tuple

import remote_state

log = logging.getLogger("randomix.premium")

#: цена и длительность Premium в звёздах Telegram
PREMIUM_PRICE_STARS = 50
PREMIUM_DAYS = 30
#: сколько случайных гифок/стикеров бесплатный пользователь получает за окно
RANDOM_LIMIT = 1000
#: длина окна (72 часа); стартует с первого нажатия
RANDOM_WINDOW_SECONDS = 72 * 3600
#: категории, закрытые для бесплатных пользователей
LOCKED_CATEGORIES = frozenset({"anime", "memes", "movies"})
#: сколько id платежей помним для защиты от повторного начисления
PAYMENTS_LIMIT = 1000
#: типы случайного контента, у которых свои счётчики
RANDOM_KINDS = ("gif", "sticker")


def _clean_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _kind(kind: Any) -> str:
    value = str(kind or "").strip().lower()
    return value if value in RANDOM_KINDS else "gif"


def _empty_random() -> Dict[str, Dict[str, Any]]:
    return {kind: {"start": 0, "count": 0} for kind in RANDOM_KINDS}


class PremiumStore:
    """Premium-подписки и лимиты рандома в JSON-файле (или в памяти при path=None)."""

    def __init__(self, path: Optional[str] = "premium.json") -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._users: Dict[str, Dict[str, Any]] = {}
        self._payments: List[str] = []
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
                "Файл Premium %s не читается (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            log.warning("Файл Premium %s странного формата — стартуем с пустого", self.path)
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
                    until_raw = record.get("premium_until")
                    until: Optional[int] = None
                    if until_raw is not None:
                        parsed = _clean_int(until_raw, -1)
                        if parsed > 0:
                            until = parsed
                    random = _empty_random()
                    raw_random = record.get("random")
                    if isinstance(raw_random, dict):
                        for kind in RANDOM_KINDS:
                            entry = raw_random.get(kind)
                            if not isinstance(entry, dict):
                                continue
                            start = max(0, _clean_int(entry.get("start"), 0))
                            count = _clean_int(entry.get("count"), 0)
                            count = max(0, min(RANDOM_LIMIT, count))
                            random[kind] = {"start": start, "count": count}
                    self._users[uid] = {"premium_until": until, "random": random}
            payments = data.get("payments")
            if isinstance(payments, list):
                self._payments = [str(item) for item in payments if item][-PAYMENTS_LIMIT:]
        except Exception as exc:
            log.warning(
                "Файл Premium %s не разобрался (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            self._users = {}
            self._payments = []

    def _save(self) -> None:
        if not self.path:
            return
        data = {"users": self._users, "payments": self._payments}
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
            log.warning("Не удалось сохранить Premium (%s)", type(exc).__name__)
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
            record = {"premium_until": None, "random": _empty_random()}
            self._users[key] = record
        return record

    # --- Premium ------------------------------------------------------------

    async def premium_until(self, user_id: int) -> Optional[int]:
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record:
                return None
            until = record.get("premium_until")
            return int(until) if until is not None else None

    async def is_premium(self, user_id: int, now: Optional[float] = None) -> bool:
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record:
                return False
            until = record.get("premium_until")
            if until is None:
                return False
            now_ts = time.time() if now is None else float(now)
            return float(until) > now_ts

    async def grant_days(
        self, user_id: int, days: int = PREMIUM_DAYS, now: Optional[float] = None
    ) -> int:
        """Продлить Premium на дни: повторная покупка добавляет к текущему сроку."""
        async with self._lock:
            record = self._record(user_id)
            now_ts = time.time() if now is None else float(now)
            current = record.get("premium_until")
            base = max(now_ts, float(current) if current is not None else 0.0)
            until = int(base + max(0, int(days)) * 86400)
            record["premium_until"] = until
            self._save()
            log.info(
                "Premium: +%d дней user=%d до %d",
                int(days),
                _clean_int(user_id),
                until,
            )
            return until

    # --- платежи ------------------------------------------------------------

    async def add_payment(self, charge_id: str) -> bool:
        """Запомнить платёж: True — новый, False — уже был (повторно не начисляем)."""
        key = str(charge_id or "")
        if not key:
            return True
        async with self._lock:
            if key in self._payments:
                return False
            self._payments.append(key)
            if len(self._payments) > PAYMENTS_LIMIT:
                self._payments = self._payments[-PAYMENTS_LIMIT:]
            self._save()
            return True

    async def has_payment(self, charge_id: str) -> bool:
        key = str(charge_id or "")
        if not key:
            return False
        async with self._lock:
            return key in self._payments

    # --- лимиты рандома -----------------------------------------------------

    async def use_random(
        self, user_id: int, kind: str, now: Optional[float] = None
    ) -> Tuple[bool, int, int]:
        """Списать одно случайное нажатие.

        Возвращает ``(allowed, remaining, reset_in_seconds)``. Окно 72 часа
        стартует с первого нажатия; после него счётчик сбрасывается. Если
        лимит исчерпан — ``allowed=False``, счётчик не растёт.
        """
        kind = _kind(kind)
        now_ts = time.time() if now is None else float(now)
        async with self._lock:
            record = self._record(user_id)
            entry = record["random"][kind]
            start = float(entry.get("start") or 0)
            count = int(entry.get("count") or 0)
            if start <= 0 or now_ts - start >= RANDOM_WINDOW_SECONDS:
                start = now_ts
                count = 0
            reset_in = max(0, int(round(start + RANDOM_WINDOW_SECONDS - now_ts)))
            if count >= RANDOM_LIMIT:
                log.info("Random: лимит user=%d kind=%s", _clean_int(user_id), kind)
                return False, 0, reset_in
            count += 1
            entry["start"] = start
            entry["count"] = count
            self._save()
            return True, max(0, RANDOM_LIMIT - count), reset_in

    async def refund_random(self, user_id: int, kind: str) -> None:
        """Вернуть одно нажатие, если контент не отправился (не ниже нуля)."""
        kind = _kind(kind)
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record:
                return
            entry = record["random"].get(kind)
            if not isinstance(entry, dict):
                return
            count = int(entry.get("count") or 0)
            if count <= 0:
                return
            entry["count"] = count - 1
            self._save()

    async def random_status(
        self, user_id: int, kind: str, now: Optional[float] = None
    ) -> Tuple[int, int, int]:
        """Сколько использовано/осталось и через сколько секунд сброс (без списания)."""
        kind = _kind(kind)
        now_ts = time.time() if now is None else float(now)
        async with self._lock:
            record = self._users.get(str(_clean_int(user_id)))
            if not record:
                return 0, RANDOM_LIMIT, 0
            entry = record["random"].get(kind)
            if not isinstance(entry, dict):
                return 0, RANDOM_LIMIT, 0
            start = float(entry.get("start") or 0)
            count = int(entry.get("count") or 0)
            if start <= 0 or now_ts - start >= RANDOM_WINDOW_SECONDS:
                return 0, RANDOM_LIMIT, 0
            used = max(0, min(RANDOM_LIMIT, count))
            reset_in = max(0, int(round(start + RANDOM_WINDOW_SECONDS - now_ts)))
            return used, max(0, RANDOM_LIMIT - used), reset_in

    async def active_count(self, now: Optional[float] = None) -> int:
        """Сколько пользователей с активным Premium на момент now."""
        now_ts = time.time() if now is None else float(now)
        async with self._lock:
            return sum(
                1
                for record in self._users.values()
                if record.get("premium_until") is not None
                and float(record["premium_until"]) > now_ts
            )

    async def stats(self) -> Dict[str, Any]:
        async with self._lock:
            return {"users": len(self._users), "payments": len(self._payments)}

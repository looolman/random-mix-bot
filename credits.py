"""Кредиты «Рандомчика»: баланс, пробный бонус, покупки и платежи Stars.

Хранилище — JSON-файл (по умолчанию ``credits.json`` рядом с ботом):

    {
      "users": {"<id>": {"balance": int, "trial": bool, "spent": int, "bought": int}},
      "payments": ["<telegram_payment_charge_id>", ...],
      "owner_id": int | null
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
from typing import Any, Dict, List, Optional

import remote_state

log = logging.getLogger("randomix.credits")

#: стоимость одного поиска по описанию или по кадру (гифка или стикер)
SEARCH_COST = 25
#: пробный бонус новому пользователю (ровно три поиска)
TRIAL_CREDITS = 75
#: еженедельный бесплатный запас: до этого уровня пополняем раз в 7 дней
WEEKLY_FREE_CREDITS = 75
WEEK_SECONDS = 7 * 24 * 60 * 60
#: пакеты: сколько кредитов -> сколько звёзд
PACKS: Dict[int, int] = {100: 50, 300: 130}
#: Имя владельца (безлимитного), сравнивается без учёта @ и регистра
OWNER_USERNAME = "L_olkek"
#: ID владельца (безлимит) — запасной идентификатор, если username недоступен
OWNER_ID = 8225450329
#: Сколько id платежей храним для защиты от повторного начисления
PAYMENTS_LIMIT = 1000


def _clean_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class CreditsStore:
    """Баланс кредитов пользователей в JSON-файле (или в памяти при path=None)."""

    def __init__(self, path: Optional[str] = "credits.json") -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._users: Dict[str, Dict[str, Any]] = {}
        self._payments: List[str] = []
        self._owner_id: Optional[int] = None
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
                "Файл кредитов %s не читается (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            log.warning("Файл кредитов %s странного формата — стартуем с пустого", self.path)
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
                    self._users[uid] = {
                        "balance": max(0, _clean_int(record.get("balance"))),
                        "trial": bool(record.get("trial")),
                        "spent": max(0, _clean_int(record.get("spent"))),
                        "bought": max(0, _clean_int(record.get("bought"))),
                        "weekly_next": max(0, _clean_int(record.get("weekly_next"))),
                    }
            payments = data.get("payments")
            if isinstance(payments, list):
                self._payments = [str(item) for item in payments if item][-PAYMENTS_LIMIT:]
            owner = data.get("owner_id")
            if owner is not None:
                parsed = _clean_int(owner, -1)
                self._owner_id = parsed if parsed > 0 else None
        except Exception as exc:
            log.warning(
                "Файл кредитов %s не разобрался (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            self._users = {}
            self._payments = []
            self._owner_id = None

    def _save(self) -> None:
        if not self.path:
            return
        data = {
            "users": self._users,
            "payments": self._payments,
            "owner_id": self._owner_id,
        }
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
            log.warning("Не удалось сохранить кредиты (%s)", type(exc).__name__)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        remote_state.notify(self.path)

    # --- пользователи -------------------------------------------------------

    def _record(self, user_id: int) -> Dict[str, Any]:
        key = str(_clean_int(user_id))
        record = self._users.get(key)
        if record is None:
            record = {
                "balance": 0,
                "trial": False,
                "spent": 0,
                "bought": 0,
                "weekly_next": 0,
            }
            self._users[key] = record
        # migrate old records
        if "weekly_next" not in record:
            record["weekly_next"] = 0
        return record

    def _apply_weekly(self, record: Dict[str, Any], now: Optional[int] = None) -> bool:
        """Top up free credits to WEEKLY_FREE_CREDITS once per week.

        Rules (per product request):
        - if balance already >= 75: keep as is
        - if balance < 75: add only the missing amount up to 75
        - runs at most once per 7 days
        """
        now = int(time.time() if now is None else now)
        nxt = max(0, _clean_int(record.get("weekly_next")))

        # Legacy record (no schedule yet): if user already received trial earlier,
        # do one immediate top-up now and schedule next refill in a week.
        if nxt <= 0:
            if record.get("trial"):
                bal = max(0, _clean_int(record.get("balance")))
                if bal < WEEKLY_FREE_CREDITS:
                    record["balance"] = WEEKLY_FREE_CREDITS
                record["weekly_next"] = now + WEEK_SECONDS
                return True
            # Fresh record before trial: grant_trial() handles first grant.
            return False

        if now < nxt:
            return False

        bal = max(0, _clean_int(record.get("balance")))
        if bal < WEEKLY_FREE_CREDITS:
            record["balance"] = WEEKLY_FREE_CREDITS
        # advance schedule (catch up if bot was offline for long)
        steps = ((now - nxt) // WEEK_SECONDS) + 1
        record["weekly_next"] = int(nxt + steps * WEEK_SECONDS)
        return True

    async def balance(self, user_id: int) -> int:
        async with self._lock:
            record = self._record(user_id)
            changed = self._apply_weekly(record)
            if changed:
                self._save()
            return int(record["balance"])

    async def user_info(self, user_id: int) -> Dict[str, Any]:
        async with self._lock:
            record = self._record(user_id)
            changed = self._apply_weekly(record)
            if changed:
                self._save()
            return dict(record)

    async def grant_trial(self, user_id: int) -> bool:
        """Начислить пробные 75 кредитов; True — если начислили сейчас.

        Также применяет еженедельное бесплатное пополнение до 75.
        """
        async with self._lock:
            record = self._record(user_id)
            granted = False
            if not record["trial"]:
                record["trial"] = True
                record["balance"] = max(0, _clean_int(record.get("balance"))) + TRIAL_CREDITS
                record["weekly_next"] = int(time.time()) + WEEK_SECONDS
                self._save()
                return True
            changed = self._apply_weekly(record)
            if changed:
                self._save()
            return False

    async def can_spend(self, user_id: int, cost: int = SEARCH_COST) -> bool:
        async with self._lock:
            record = self._record(user_id)
            changed = self._apply_weekly(record)
            if changed:
                self._save()
            return int(record["balance"]) >= int(cost)

    async def spend(self, user_id: int, cost: int = SEARCH_COST) -> bool:
        """Списать кредиты; False — если не хватает (баланс не меняется)."""
        async with self._lock:
            record = self._record(user_id)
            self._apply_weekly(record)
            cost = int(cost)
            if cost <= 0:
                # still persist weekly schedule migration
                self._save()
                return True
            if record["balance"] < cost:
                self._save()
                return False
            record["balance"] -= cost
            record["spent"] += cost
            self._save()
            return True

    async def refund(self, user_id: int, cost: int = SEARCH_COST) -> None:
        """Вернуть кредиты за неудачный поиск."""
        async with self._lock:
            record = self._record(user_id)
            cost = int(cost)
            if cost <= 0:
                return
            record["balance"] += cost
            record["spent"] = max(0, record["spent"] - cost)
            self._save()

    async def add(self, user_id: int, amount: int) -> int:
        """Начислить кредиты (покупка/бонус), вернуть новый баланс."""
        async with self._lock:
            record = self._record(user_id)
            amount = int(amount)
            if amount > 0:
                record["balance"] += amount
                record["bought"] += amount
                self._save()
            return int(record["balance"])

    # --- платежи ------------------------------------------------------------

    async def has_payment(self, charge_id: str) -> bool:
        key = str(charge_id or "")
        if not key:
            return False
        async with self._lock:
            return key in self._payments

    async def apply_payment(self, charge_id: str, user_id: int, amount: int) -> bool:
        """Начислить покупку один раз: True — начислено, False — уже было."""
        async with self._lock:
            key = str(charge_id or "")
            if key and key in self._payments:
                return False
            record = self._record(user_id)
            amount = int(amount)
            if amount > 0:
                record["balance"] += amount
                record["bought"] += amount
            if key:
                self._payments.append(key)
                if len(self._payments) > PAYMENTS_LIMIT:
                    self._payments = self._payments[-PAYMENTS_LIMIT:]
            self._save()
            return True

    # --- владелец (безлимит) ------------------------------------------------

    async def remember_owner(self, user_id: int) -> None:
        async with self._lock:
            target = int(user_id)
            if self._owner_id == target:
                return
            self._owner_id = target
            self._save()

    async def owner_id(self) -> Optional[int]:
        async with self._lock:
            return self._owner_id

    async def is_unlimited(self, user_id: int, username: str = "") -> bool:
        """Безлимит по сохранённому id, по OWNER_ID или по нику @L_olkek."""
        target = int(user_id)
        uname = str(username or "").strip().lstrip("@").lower()
        owner_name = OWNER_USERNAME.strip().lstrip("@").lower()
        by_name = bool(uname) and uname == owner_name
        by_id = target == int(OWNER_ID)
        async with self._lock:
            if (by_name or by_id) and self._owner_id != target:
                # Запоминаем id: публичный бот отвечает, даже если чат сменил
                self._owner_id = target
                self._save()
            return self._owner_id == target or by_name or by_id

    async def stats(self) -> Dict[str, Any]:
        async with self._lock:
            return {
                "users": len(self._users),
                "payments": len(self._payments),
                "owner_id": self._owner_id,
            }

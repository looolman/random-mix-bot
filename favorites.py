"""Избранное пользователей «Рандомчика»: стикеры, гифки и каналы.

Хранилище — JSON-файл (по умолчанию ``favorites.json`` рядом с ботом):

    {
      "users": {
        "<id>": [
          {"kind": "sticker", "id": "<file_id>", "title": "...", "added": 123},
          {"kind": "gif", "id": "<url>", "title": "Гифка", "added": 124},
          {"kind": "channel", "id": "<link>", "title": "...", "extra": {...}, "added": 125}
        ]
      }
    }

Запись атомарная (временный файл + ``os.replace``), операции под
``asyncio.Lock``. Битый или отсутствующий файл не роняет бота: стартуем с
пустого состояния.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

import remote_state

log = logging.getLogger("randomix.favorites")

#: сколько элементов храним в избранном у одного пользователя
MAX_PER_USER = 100
#: допустимые типы элементов
VALID_KINDS = ("sticker", "gif", "channel")


def _clean_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class FavoritesStore:
    """Избранное пользователей в JSON-файле (или в памяти при path=None)."""

    def __init__(self, path: Optional[str] = "favorites.json") -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._users: Dict[str, List[Dict[str, Any]]] = {}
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
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "Файл избранного %s не читается (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            return
        users = data.get("users")
        if not isinstance(users, dict):
            return
        for key, records in users.items():
            uid = _clean_int(key, -1)
            if uid <= 0 or not isinstance(records, list):
                continue
            items: List[Dict[str, Any]] = []
            for record in records:
                if not isinstance(record, dict):
                    continue
                kind = str(record.get("kind") or "").strip().lower()
                item_id = str(record.get("id") or "").strip()
                if kind not in VALID_KINDS or not item_id:
                    continue
                item: Dict[str, Any] = {
                    "kind": kind,
                    "id": item_id,
                    "title": str(record.get("title") or "")[:120],
                    "added": max(0, _clean_int(record.get("added"))),
                }
                extra = record.get("extra")
                if isinstance(extra, dict) and extra:
                    item["extra"] = extra
                items.append(item)
            if items:
                self._users[str(uid)] = items[-MAX_PER_USER:]

    def _save(self) -> None:
        if not self.path:
            return
        data = {"users": self._users}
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
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось сохранить избранное (%s)", type(exc).__name__)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        try:
            remote_state.notify(self.path)
        except Exception:  # noqa: BLE001
            pass

    # --- операции -----------------------------------------------------------

    async def add(
        self,
        user_id: int,
        kind: str,
        item_id: str,
        title: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Добавляет элемент. True — добавлен, False — уже был или невалиден."""
        kind = str(kind or "").strip().lower()
        item_id = str(item_id or "").strip()
        uid = _clean_int(user_id, 0)
        if uid <= 0 or kind not in VALID_KINDS or not item_id:
            return False
        async with self._lock:
            items = self._users.setdefault(str(uid), [])
            for item in items:
                if item.get("kind") == kind and item.get("id") == item_id:
                    return False
            record: Dict[str, Any] = {
                "kind": kind,
                "id": item_id,
                "title": str(title or "").strip()[:120],
                "added": int(time.time()),
            }
            if isinstance(extra, dict) and extra:
                record["extra"] = dict(extra)
            items.append(record)
            if len(items) > MAX_PER_USER:
                del items[: len(items) - MAX_PER_USER]
            self._save()
            return True

    async def remove(self, user_id: int, kind: str, item_id: str) -> bool:
        kind = str(kind or "").strip().lower()
        item_id = str(item_id or "").strip()
        uid = _clean_int(user_id, 0)
        if uid <= 0 or kind not in VALID_KINDS or not item_id:
            return False
        async with self._lock:
            items = self._users.get(str(uid)) or []
            for index, item in enumerate(items):
                if item.get("kind") == kind and item.get("id") == item_id:
                    del items[index]
                    if not items:
                        self._users.pop(str(uid), None)
                    self._save()
                    return True
            return False

    async def list(self, user_id: int) -> List[Dict[str, Any]]:
        uid = _clean_int(user_id, 0)
        if uid <= 0:
            return []
        async with self._lock:
            return [dict(item) for item in self._users.get(str(uid), ())]

    async def count(self, user_id: int) -> int:
        uid = _clean_int(user_id, 0)
        if uid <= 0:
            return 0
        async with self._lock:
            return len(self._users.get(str(uid), ()))

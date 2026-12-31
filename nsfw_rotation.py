"""Ротация 18+ подборки «Рандомчика» без повторов до полного круга.

На пользователя храним только seed и позицию в детерминированной перестановке
всех 500 курированных стикеров (JSON-файл ``nsfw_state.json``). Перестановка
строится так, чтобы соседние 18+ стикеры были из разных паков-источников, а
новый круг не начинался со стикера, которым закончился прошлый. Состояние
небольшое и синхронизируется через ``remote_state``, поэтому перезапуск
Render-сервиса не сбрасывает историю показов.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import secrets
from typing import Any, Dict, List, Optional, Sequence, Tuple

import remote_state

log = logging.getLogger("randomix.nsfw_rotation")

#: сколько пользователей максимум храним в файле (старые вытесняются)
MAX_USERS = 5000
#: кэш построенных перестановок в памяти (seed -> order)
ORDER_CACHE_LIMIT = 128


def _build_rotation(
    stickers: Sequence[Tuple[str, str]], seed: int
) -> List[Tuple[str, str]]:
    """Детерминированная перестановка стикеров с чередованием паков."""
    rng = random.Random(int(seed))
    by_pack: Dict[str, List[str]] = {}
    for file_id, pack in stickers:
        fid = str(file_id or "")
        if fid:
            by_pack.setdefault(str(pack or ""), []).append(fid)
    pack_order = list(by_pack)
    rng.shuffle(pack_order)
    for pack in pack_order:
        rng.shuffle(by_pack[pack])
    rank = {pack: index for index, pack in enumerate(pack_order)}
    remaining = {pack: len(by_pack[pack]) for pack in pack_order}
    cursor = {pack: 0 for pack in pack_order}
    total = sum(remaining.values())
    order: List[Tuple[str, str]] = []
    last_pack: Optional[str] = None
    while len(order) < total:
        candidates = [
            pack
            for pack in pack_order
            if remaining[pack] > 0 and pack != last_pack
        ]
        if not candidates:
            candidates = [pack for pack in pack_order if remaining[pack] > 0]
        # самый большой оставшийся пак — так его стикеры равномерно
        # размазываются по кругу и не идут подряд
        pack = max(candidates, key=lambda p: (remaining[p], rank[p]))
        index = cursor[pack]
        cursor[pack] = index + 1
        remaining[pack] -= 1
        order.append((by_pack[pack][index], pack))
        last_pack = pack
    return order


class NsfwRotationStore:
    """Состояние ротации 18+ по пользователям (JSON или память)."""

    def __init__(self, path: Optional[str] = "nsfw_state.json") -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._users: Dict[str, Dict[str, Any]] = {}
        self._order_cache: Dict[int, List[Tuple[str, str]]] = {}
        self._load()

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
                "Файл ротации 18+ %s не читается (%s) — стартуем с пустого",
                self.path,
                type(exc).__name__,
            )
            return
        if not isinstance(data, dict):
            return
        users = data.get("users")
        if not isinstance(users, dict):
            return
        for key, record in users.items():
            try:
                uid = int(key)
            except (TypeError, ValueError):
                continue
            if uid <= 0 or not isinstance(record, dict):
                continue
            try:
                seed = int(record.get("seed") or 0)
                pos = int(record.get("pos") or 0)
            except (TypeError, ValueError):
                continue
            if seed <= 0 or pos < 0:
                continue
            self._users[str(uid)] = {
                "seed": seed,
                "pos": pos,
                "last": str(record.get("last") or ""),
            }

    def _save(self) -> None:
        if not self.path:
            return
        if len(self._users) > MAX_USERS:
            excess = len(self._users) - MAX_USERS
            for key in list(self._users.keys())[:excess]:
                self._users.pop(key, None)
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
            log.warning("Не удалось сохранить ротацию 18+ (%s)", type(exc).__name__)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        try:
            remote_state.notify(self.path)
        except Exception:  # noqa: BLE001
            pass

    def _order(self, seed: int, stickers: Sequence[Tuple[str, str]]) -> List[Tuple[str, str]]:
        order = self._order_cache.get(seed)
        if order is None:
            order = _build_rotation(stickers, seed)
            if len(self._order_cache) >= ORDER_CACHE_LIMIT:
                self._order_cache.pop(next(iter(self._order_cache)), None)
            self._order_cache[seed] = order
        return order

    async def pick(
        self,
        user_id: int,
        stickers: Sequence[Tuple[str, str]],
        last: str = "",
    ) -> Optional[Tuple[str, str]]:
        """Следующий (file_id, pack) без повторов до полного круга."""
        items = [(str(fid), str(pack)) for fid, pack in stickers if str(fid)]
        if not items:
            return None
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return None
        if uid <= 0:
            return None
        async with self._lock:
            key = str(uid)
            record = self._users.get(key) or {}
            try:
                seed = int(record.get("seed") or 0)
                pos = int(record.get("pos") or 0)
            except (TypeError, ValueError):
                seed, pos = 0, 0
            last_saved = str(record.get("last") or last or "")
            if seed <= 0 or pos >= len(items):
                seed = secrets.randbits(31) or 1
                pos = 0
            order = self._order(seed, items)
            if pos == 0 and last_saved and len(order) > 1 and order[0][0] == last_saved:
                order = list(order)
                order[0], order[1] = order[1], order[0]
                self._order_cache[seed] = order
            file_id, pack = order[pos]
            self._users[key] = {
                "seed": seed,
                "pos": pos + 1,
                "last": file_id,
            }
            self._save()
            return file_id, pack

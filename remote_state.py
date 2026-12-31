"""Облачное хранение состояния бота (кредиты, Premium, рост) в Hugging Face или GitHub.

Зачем: на бесплатном хостинге (Render, Hugging Face Spaces и т.п.) локальный
диск эфемерный — после перезапуска контейнера JSON-файлы бы потерялись. Модуль
синхронизирует ``credits.json``, ``premium.json``, ``growth.json``, индекс
стикеров и состояние каналов с приватным облачным репозиторием.

Поддерживаются два бэкенда (первый найденный по переменным окружения):
    HF_STATE_REPO = "username/randomix-state"  # приватный датасет-репозиторий
    HF_TOKEN      = "hf_..."                    # токен с правом записи
    GH_STATE_REPO = "owner/randomix-state"     # приватный GitHub-репозиторий
    GH_STATE_TOKEN = "github_pat_..."          # токен с правом Contents: read/write

Если переменные не заданы — модуль ничего не делает: бот работает с локальными
файлами, как раньше (удобно для запуска на ноутбуке и в тестах).

Алгоритм:
* на старте ``pull_all()`` скачивает файлы из датасета (если они там есть);
  файлы, которых в датасете ещё нет, но которые есть локально, наоборот
  загружаются в датасет (первый перенос состояния на хостинг);
* после каждой локальной записи стор вызывает ``notify(path)`` — файл фоново
  (с дебаунсом) выгружается в датасет;
* при ошибке сети выгрузка повторяется чуть позже, локальные файлы не страдают.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Dict, Iterable, Optional, Set, Tuple

log = logging.getLogger("randomix.remote")

#: сколько ждём после записи, чтобы объединить несколько сохранений в одну выгрузку
DEBOUNCE_SECONDS = 0.5
#: пауза перед повтором неудачной выгрузки
RETRY_SECONDS = 20.0


def _hf_config() -> Optional[Tuple[str, str]]:
    repo = str(os.getenv("HF_STATE_REPO") or "").strip().strip("/")
    token = str(os.getenv("HF_TOKEN") or "").strip()
    if not repo or not token:
        return None
    return repo, token


def _gh_config() -> Optional[Tuple[str, str]]:
    repo = str(os.getenv("GH_STATE_REPO") or "").strip().strip("/")
    token = str(os.getenv("GH_STATE_TOKEN") or "").strip()
    if not repo or not token:
        return None
    return repo, token


def _config() -> Optional[Tuple[str, str]]:
    """Настройки Hugging Face (оставлено для совместимости)."""
    return _hf_config()


def _backend() -> Optional[Tuple[str, str, str]]:
    """Возвращает (kind, repo, token) первого настроенного бэкенда."""
    hf = _hf_config()
    if hf:
        return "hf", hf[0], hf[1]
    gh = _gh_config()
    if gh:
        return "gh", gh[0], gh[1]
    return None


def enabled() -> bool:
    """Включена ли облачная синхронизация."""
    return _backend() is not None


def _raw_url(repo: str, name: str) -> str:
    return f"https://huggingface.co/datasets/{repo}/raw/main/{name}"


def _commit_url(repo: str) -> str:
    return f"https://huggingface.co/api/datasets/{repo}/commit/main"


def _commit_body(name: str, text: str) -> bytes:
    header = {
        "key": "header",
        "value": {"summary": f"state: {name}", "description": "auto-sync randomix"},
    }
    file_line = {
        "key": "file",
        "value": {
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "path": name,
            "encoding": "base64",
        },
    }
    return (
        json.dumps(header, ensure_ascii=False) + "\n"
        + json.dumps(file_line, ensure_ascii=False) + "\n"
    ).encode("utf-8")


async def _upload(session, repo: str, token: str, name: str, text: str) -> bool:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/x-ndjson",
    }
    try:
        async with session.post(
            _commit_url(repo), data=_commit_body(name, text), headers=headers
        ) as resp:
            if resp.status in (200, 201):
                return True
            body = (await resp.text())[:200]
            log.warning("HF-состояние: выгрузка %s не удалась (%s): %s", name, resp.status, body)
    except Exception as exc:  # noqa: BLE001
        log.warning("HF-состояние: выгрузка %s: %s", name, type(exc).__name__)
    return False


# --------------------------------------------------------------------------- #
# GitHub Contents API бэкенд (приватный репозиторий состояния)
# --------------------------------------------------------------------------- #

def _gh_headers(token: str, *, raw: bool = False) -> dict:
    accept = "application/vnd.github.raw+json" if raw else "application/vnd.github+json"
    return {
        "Authorization": f"Bearer {token}",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "randomix-bot",
    }


def _gh_contents_url(repo: str, name: str) -> str:
    return f"https://api.github.com/repos/{repo}/contents/{name}"


async def _gh_download(session, repo: str, token: str, name: str) -> Tuple[int, str]:
    """Скачивает файл из GitHub. Возвращает (status, text); 0 — сетевая ошибка.

    Используем ``Accept: application/vnd.github.raw+json``, чтобы получать
    содержимое любых файлов (включая большие >1 МБ) без ограничений base64.
    """
    try:
        async with session.get(
            _gh_contents_url(repo, name), headers=_gh_headers(token, raw=True)
        ) as resp:
            if resp.status == 200:
                return 200, await resp.text()
            if resp.status != 404:
                body = (await resp.text())[:200]
                log.warning(
                    "GH-состояние: %s скачался с кодом %s: %s", name, resp.status, body
                )
            else:
                log.debug("GH-состояние: %s ещё нет в облаке", name)
            return int(resp.status), ""
    except Exception as exc:  # noqa: BLE001
        log.warning("GH-состояние: не скачался %s (%s)", name, type(exc).__name__)
        return 0, ""


async def _gh_upload(session, repo: str, token: str, name: str, text: str) -> bool:
    """Создаёт или обновляет файл в GitHub-репозитории состояния."""
    url = _gh_contents_url(repo, name)
    headers = _gh_headers(token)
    content_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    for attempt in range(2):
        try:
            sha: Optional[str] = None
            async with session.get(url, headers=headers) as resp:
                if resp.status == 200:
                    info = await resp.json()
                    sha = str(info.get("sha") or "") or None
                elif resp.status != 404:
                    body = (await resp.text())[:200]
                    log.warning(
                        "GH-состояние: проверка %s не удалась (%s): %s",
                        name, resp.status, body,
                    )
                    return False
            payload = {"message": f"state: {name}", "content": content_b64}
            if sha:
                payload["sha"] = sha
            async with session.put(url, json=payload, headers=headers) as resp:
                if resp.status in (200, 201):
                    return True
                body = (await resp.text())[:200]
                if resp.status == 409 and attempt == 0:
                    # файл успели изменить между GET и PUT — повторяем со свежим sha
                    continue
                log.warning(
                    "GH-состояние: выгрузка %s не удалась (%s): %s", name, resp.status, body
                )
                return False
        except Exception as exc:  # noqa: BLE001
            log.warning("GH-состояние: выгрузка %s: %s", name, type(exc).__name__)
            return False
    return False


async def pull_all(files: Iterable[str]) -> None:
    """Загружает состояние из облака перед стартом бота.

    Если файла в облаке ещё нет — переносит локальный файл в облако.
    Ошибки сети не роняют запуск: бот просто останется на локальных файлах.
    """
    backend = _backend()
    if not backend:
        return
    kind, repo, token = backend
    label = "HF" if kind == "hf" else "GH"
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for path in files:
            name = os.path.basename(str(path))
            if not name:
                continue
            if kind == "hf":
                try:
                    async with session.get(
                        _raw_url(repo, name), headers={"Authorization": f"Bearer {token}"}
                    ) as resp:
                        status = resp.status
                        text = await resp.text() if status == 200 else ""
                except Exception as exc:  # noqa: BLE001
                    log.warning("HF-состояние: не скачался %s (%s)", name, type(exc).__name__)
                    continue
            else:
                status, text = await _gh_download(session, repo, token, name)
                if status == 0:
                    continue
            if status == 200:
                try:
                    json.loads(text)
                except Exception:  # noqa: BLE001
                    log.warning("%s-состояние: в облаке битый JSON %s — оставляю локальный", label, name)
                    continue
                tmp = f"{path}.remote.tmp"
                try:
                    with open(tmp, "w", encoding="utf-8") as fh:
                        fh.write(text)
                    os.replace(tmp, path)
                    log.info("%s-состояние загружено из облака: %s", label, name)
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s-состояние: не записался %s (%s)", label, name, type(exc).__name__)
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
            elif status == 404:
                # первый запуск: переносим текущее локальное состояние в облако
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        local_text = fh.read()
                except FileNotFoundError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    log.warning("%s-состояние: не прочитался %s (%s)", label, name, type(exc).__name__)
                    continue
                for attempt in range(2):
                    if kind == "hf":
                        ok = await _upload(session, repo, token, name, local_text)
                    else:
                        ok = await _gh_upload(session, repo, token, name, local_text)
                    if ok:
                        log.info("%s-состояние перенесено в облако: %s", label, name)
                        break
                    await asyncio.sleep(2.0)
            elif kind == "hf":
                log.warning("%s-состояние: %s скачался с кодом %s", label, name, status)


# --------------------------------------------------------------------------- #
# Фоновая выгрузка после локальных сохранений
# --------------------------------------------------------------------------- #

_dirty: Set[str] = set()
_paths: Dict[str, str] = {}
_event: Optional[asyncio.Event] = None
_worker: Optional[asyncio.Task] = None
_loop_obj: Optional[asyncio.AbstractEventLoop] = None


def notify(path: Optional[str]) -> None:
    """Сообщает, что файл состояния изменился (вызов после локальной записи)."""
    global _event, _worker, _loop_obj
    if not path or not enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    name = os.path.basename(str(path))
    _paths[name] = str(path)
    _dirty.add(name)
    if _event is None or _loop_obj is not loop:
        _loop_obj = loop
        _event = asyncio.Event()
        _worker = None
    _event.set()
    if _worker is None or _worker.done():
        _worker = loop.create_task(_sync_loop())


def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("HF-состояние: не прочитался %s (%s)", os.path.basename(path), type(exc).__name__)
        return None


async def _sync_loop() -> None:
    import aiohttp

    backend = _backend()
    if not backend:
        return
    kind, repo, token = backend
    upload_fn = _upload if kind == "hf" else _gh_upload
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            event = _event
            if event is None:
                return
            await event.wait()
            await asyncio.sleep(DEBOUNCE_SECONDS)
            event.clear()
            names = sorted(_dirty)
            _dirty.clear()
            failed: Set[str] = set()
            for name in names:
                text = _read(_paths.get(name, name))
                if text is None:
                    continue
                if not await upload_fn(session, repo, token, name, text):
                    failed.add(name)
            if failed:
                _dirty.update(failed)
                await asyncio.sleep(RETRY_SECONDS)
                event.set()

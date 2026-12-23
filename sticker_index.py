"""Контентный индекс стикеров: AI-метки картинок, кэш наборов и поиск по ним.

Зачем это нужно
---------------
Название стикер-пака часто случайное («spiderko_by_...», «webp_15») и ничего
не говорит о том, что нарисовано на стикерах. Поэтому поиск по описанию
не должен опираться только на имя набора:

1. локальные индексы (слова в названиях + эмодзи самих стикеров) сужают
   библиотеку из 20+ тысяч паков до небольшого списка кандидатов;
2. AI смотрит на реальные картинки кандидатов и выбирает подходящий стикер;
3. то, что AI увидел, сохраняется здесь как короткие метки содержимого —
   следующий похожий запрос находит стикер по меткам без повторного
   просмотра картинок (и постепенно контент-индекс растёт сам).

Хранилище — обычный JSON рядом с ботом (атомарная запись). Если путь не
задан (например, в тестах), индекс живёт только в памяти.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import content
import search

log = logging.getLogger("randomix.sticker_index")

#: сколько стикеров с AI-метками помним (старые вытесняются)
MAX_LABELS = 15000
#: сколько наборов с их стикерами кэшируем на диске
MAX_PACKS = 1500
#: максимум токенов в одной AI-метке
MAX_LABEL_TOKENS = 28
#: кэш списка стикеров набора живёт неделю, потом обновляется из Telegram
PACK_TTL_SECONDS = 7 * 24 * 3600
#: не чаще этого интервала пишем файл на диск (если не force)
SAVE_GAP_SECONDS = 2.0
#: версия формата файла
INDEX_VERSION = 1

#: общие слова описания/запроса, которые не несут смысла для меток
GENERIC_WORDS = frozenset({
    "стикер", "стикеры", "стикеров", "стикерс", "sticker", "stickers",
    "гифка", "гифку", "гифки", "гифок", "гиф", "gif", "gifs",
    "картинка", "картинке", "картинку", "картинки", "фото", "фотка", "фотку",
    "изображение", "изображения", "картиночка", "нарисован", "нарисовано",
    "нарисована", "изображен", "изображено", "показан", "показано",
    "найди", "найти", "покажи", "показать", "нужен", "нужна", "нужно",
    "нужны", "хочу", "хочется", "пожалуйста", "такой", "такая", "такое",
    "такие", "этот", "эта", "это", "эти", "который", "которая", "которое",
    "которые", "где", "там", "тут", "просто", "очень", "самый", "самая",
    "самое", "самые", "какой", "какая", "какое", "какие", "есть", "быть",
    "будет", "может", "можно", "надо", "типа", "короче", "вообще", "плиз",
    "image", "picture", "photo", "find", "search", "show", "need", "want",
    "with", "that", "this", "these", "those", "which", "where", "there",
    "very", "just", "some", "from", "have", "has", "the", "and", "for",
    "are", "was", "were", "will", "your", "you", "like", "look", "looks",
})


def _fold(text: Any) -> str:
    return str(text or "").strip().lower().replace("ё", "е")


def _clean_label(text: Any) -> str:
    return " ".join(str(text or "").split())[:180]


def label_tokens(text: Any) -> List[str]:
    """Токены AI-метки/описания без служебных слов (рус + англ)."""
    out: List[str] = []
    for raw in search.tokenize(str(text or "")):
        value = raw.strip("-").lower().replace("ё", "е")
        if (
            len(value) < 3
            or value in search.STOP_WORDS
            or value in content.SEARCH_STOP_WORDS
            or value in GENERIC_WORDS
            or value in out
        ):
            continue
        out.append(value)
        if len(out) >= MAX_LABEL_TOKENS:
            break
    return out


def query_tokens(words: Iterable[Any]) -> List[str]:
    """Значимые токены запроса (можно передавать и фразы, и отдельные слова)."""
    out: List[str] = []
    for item in words or ():
        for raw in search.tokenize(str(item or "")):
            value = raw.strip("-").lower().replace("ё", "е")
            if (
                len(value) < 3
                or value in search.STOP_WORDS
                or value in content.SEARCH_STOP_WORDS
                or value in GENERIC_WORDS
                or value in out
            ):
                continue
            out.append(value)
            if len(out) >= 14:
                return out
    return out


class StickerIndex:
    """AI-метки реального содержимого стикеров + кэш паков (JSON-файл)."""

    def __init__(self, path: Optional[str] = None) -> None:
        self.path: Optional[str] = None
        self.labels: Dict[str, Dict[str, Any]] = {}
        self.packs: Dict[str, Dict[str, Any]] = {}
        self._vocab: Dict[str, Set[str]] = {}
        self._vocab_features: Dict[str, tuple] = {}
        self._vocab_version = 0
        self._match_cache: Dict[Tuple[int, str], Tuple[str, ...]] = {}
        self._dirty = False
        self._saved_at = 0.0
        if path:
            self.enable_path(path)

    # --- загрузка / сохранение ------------------------------------------------
    def enable_path(self, path: Optional[str]) -> None:
        """Включает постоянное хранение в файле ``path`` и загружает его."""
        value = str(path or "").strip()
        if not value or value == self.path:
            return
        self.path = value
        self._reset()
        self.load()

    def _reset(self) -> None:
        self.labels = {}
        self.packs = {}
        self._vocab = {}
        self._vocab_features = {}
        self._vocab_version += 1
        self._match_cache.clear()
        self._dirty = False
        self._saved_at = 0.0

    def load(self) -> bool:
        """Читает файл индекса; битый/отсутствующий файл не роняет бота."""
        path = self.path
        if not path:
            return False
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except FileNotFoundError:
            return False
        except Exception as exc:  # noqa: BLE001
            log.info("Индекс стикеров не прочитался (%s) — начну с пустого", type(exc).__name__)
            return False
        if not isinstance(raw, dict):
            return False

        labels: Dict[str, Dict[str, Any]] = {}
        raw_labels = raw.get("labels")
        if isinstance(raw_labels, dict):
            for file_id, item in raw_labels.items():
                if not isinstance(item, dict):
                    continue
                fid = str(file_id or "").strip()
                if not fid:
                    continue
                text = _clean_label(item.get("t"))
                tokens = item.get("k")
                if not isinstance(tokens, list) or not tokens:
                    tokens = label_tokens(text)
                clean_tokens = []
                for token in tokens:
                    value = _fold(token)
                    if value and value not in clean_tokens:
                        clean_tokens.append(value)
                if not clean_tokens:
                    continue
                labels[fid] = {
                    "p": str(item.get("p") or ""),
                    "e": str(item.get("e") or ""),
                    "t": text,
                    "k": clean_tokens[:MAX_LABEL_TOKENS],
                    "ts": int(item.get("ts") or 0),
                }

        packs: Dict[str, Dict[str, Any]] = {}
        raw_packs = raw.get("packs")
        if isinstance(raw_packs, dict):
            for pack, item in raw_packs.items():
                if not isinstance(item, dict):
                    continue
                name = str(pack or "").strip()
                items = item.get("i")
                if not name or not isinstance(items, list):
                    continue
                clean_items: List[Tuple[str, str, str]] = []
                for entry in items:
                    if isinstance(entry, (list, tuple)) and entry:
                        file_id = str(entry[0] or "")
                        if not file_id:
                            continue
                        emoji = str(entry[1] or "") if len(entry) > 1 else ""
                        unique = str(entry[2] or "") if len(entry) > 2 else ""
                        clean_items.append((file_id, emoji, unique))
                if not clean_items:
                    continue
                packs[name] = {
                    "i": clean_items,
                    "ts": int(item.get("ts") or 0),
                }

        self.labels = labels
        self.packs = packs
        self._vocab = {}
        self._vocab_features = {}
        self._match_cache.clear()
        for file_id, rec in self.labels.items():
            for token in rec["k"]:
                if token not in self._vocab_features:
                    self._vocab_features[token] = content._word_match_features(token)
                self._vocab.setdefault(token, set()).add(file_id)
        self._vocab_version += 1
        self._dirty = False
        self._saved_at = 0.0
        log.info(
            "Индекс стикеров загружен: меток %d, паков %d",
            len(self.labels),
            len(self.packs),
        )
        return True

    def save(self, force: bool = False) -> bool:
        """Атомарно пишет индекс на диск (с троттлингом, если не force)."""
        path = self.path
        if not path or not self._dirty:
            return False
        now = time.monotonic()
        if not force and now - self._saved_at < SAVE_GAP_SECONDS:
            return False
        payload = {
            "version": INDEX_VERSION,
            "labels": {
                file_id: {
                    "p": rec.get("p", ""),
                    "e": rec.get("e", ""),
                    "t": rec.get("t", ""),
                    "k": list(rec.get("k", [])),
                    "ts": int(rec.get("ts", 0)),
                }
                for file_id, rec in self.labels.items()
            },
            "packs": {
                pack: {
                    "i": [list(entry) for entry in rec.get("i", [])],
                    "ts": int(rec.get("ts", 0)),
                }
                for pack, rec in self.packs.items()
            },
        }
        tmp_path = f"{path}.tmp"
        try:
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp_path, path)
            self._saved_at = now
            self._dirty = False
            try:  # на хостинге индекс синхронизируется с облаком (если включено)
                import remote_state

                remote_state.notify(path)
            except Exception:  # noqa: BLE001
                pass
            return True
        except Exception as exc:  # noqa: BLE001
            log.info("Не удалось сохранить индекс стикеров (%s)", type(exc).__name__)
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return False

    # --- AI-метки стикеров ----------------------------------------------------
    def _drop_label(self, file_id: str) -> None:
        old = self.labels.pop(file_id, None)
        if not old:
            return
        for token in old.get("k", []):
            postings = self._vocab.get(token)
            if postings is None:
                continue
            postings.discard(file_id)
            if not postings:
                self._vocab.pop(token, None)
                self._vocab_features.pop(token, None)
                self._vocab_version += 1

    def _evict_labels(self) -> None:
        while len(self.labels) > MAX_LABELS:
            oldest = min(
                self.labels.items(), key=lambda pair: int(pair[1].get("ts") or 0)
            )[0]
            self._drop_label(oldest)

    def remember_label(
        self, file_id: str, pack: str, emoji: str, text: Any
    ) -> None:
        """Запоминает AI-метку реального содержимого стикера."""
        fid = str(file_id or "").strip()
        label = _clean_label(text)
        if not fid or not label:
            return
        tokens = label_tokens(label)
        if not tokens:
            return
        old = self.labels.get(fid)
        if old and old.get("t") == label and old.get("k") == tokens:
            # метка не изменилась — только обновим время и, если нужно,
            # допишем отложенные изменения на диск
            old["ts"] = int(time.time())
            self.save()
            return
        if old:
            self._drop_label(fid)
        for token in tokens:
            if token not in self._vocab_features:
                self._vocab_features[token] = content._word_match_features(token)
                self._vocab_version += 1
            self._vocab.setdefault(token, set()).add(fid)
        self.labels[fid] = {
            "p": str(pack or ""),
            "e": str(emoji or ""),
            "t": label,
            "k": tokens,
            "ts": int(time.time()),
        }
        self._evict_labels()
        self._dirty = True
        self.save()

    def _matching_vocab(self, token: str) -> Tuple[str, ...]:
        key = (self._vocab_version, token)
        cached = self._match_cache.get(key)
        if cached is not None:
            return cached
        query_feat = content._word_match_features(token)
        hits = tuple(
            vocab_token
            for vocab_token, feature in self._vocab_features.items()
            if content._match_features(query_feat, feature)
        )
        if len(self._match_cache) > 2048:
            self._match_cache.clear()
        self._match_cache[key] = hits
        return hits

    def search_labels(
        self, words: Iterable[Any], limit: int = 4
    ) -> List[Dict[str, Any]]:
        """Ищет стикеры, чьи AI-метки содержимого подходят под запрос.

        Возвращает список словарей (``file_id``, ``pack``, ``score``,
        ``matched``, ``strong``, ``text``, ``ts``), лучшие первыми.

        ``strong=True`` — метка реально покрывает запрос (можно отправлять без
        повторной проверки картинки); слабые совпадения (``strong=False``) стоит
        показать AI как приоритетных кандидатов.
        """
        tokens = query_tokens(words)
        if not tokens or not self.labels:
            return []
        total = len(self.labels)
        scores: Dict[str, float] = {}
        matched_map: Dict[str, Set[str]] = {}
        token_df: Dict[str, int] = {}
        for token in tokens:
            postings: Set[str] = set()
            for vocab_token in self._matching_vocab(token):
                postings.update(self._vocab.get(vocab_token, ()))
            postings = {fid for fid in postings if fid in self.labels}
            if not postings:
                continue
            token_df[token] = len(postings)
            weight = 1.0 + math.log(1.0 + total / max(1, len(postings)))
            for file_id in postings:
                scores[file_id] = scores.get(file_id, 0.0) + weight
                matched_map.setdefault(file_id, set()).add(token)
        if not scores:
            return []

        results: List[Dict[str, Any]] = []
        for file_id, score in scores.items():
            rec = self.labels.get(file_id)
            if not rec:
                continue
            matched = matched_map.get(file_id, set())
            strong = False
            if len(matched) >= 2:
                strong = True
            elif len(matched) == 1:
                token = next(iter(matched))
                df = token_df.get(token, total)
                if len(tokens) <= 2 and df <= max(5, total // 10):
                    strong = True
            results.append(
                {
                    "file_id": file_id,
                    "pack": str(rec.get("p") or ""),
                    "score": round(score, 4),
                    "matched": len(matched),
                    "strong": strong,
                    "text": str(rec.get("t") or ""),
                    "ts": int(rec.get("ts") or 0),
                }
            )
        results.sort(
            key=lambda item: (
                not item["strong"],
                -item["score"],
                -item["matched"],
                -item["ts"],
            )
        )
        return results[: max(0, limit)]

    # --- кэш списков стикеров набора -----------------------------------------
    def remember_pack(
        self, pack: str, items: Sequence[Sequence[Any]]
    ) -> None:
        """Кэширует [(file_id, emoji, unique_id), ...] набора."""
        name = str(pack or "").strip()
        if not name or not items:
            return
        clean: List[Tuple[str, str, str]] = []
        seen: Set[str] = set()
        for entry in items:
            if isinstance(entry, (list, tuple)) and entry:
                file_id = str(entry[0] or "")
                if not file_id or file_id in seen:
                    continue
                seen.add(file_id)
                emoji = str(entry[1] or "") if len(entry) > 1 else ""
                unique = str(entry[2] or "") if len(entry) > 2 else ""
                clean.append((file_id, emoji, unique))
        if not clean:
            return
        self.packs[name] = {"i": clean, "ts": int(time.time())}
        while len(self.packs) > MAX_PACKS:
            oldest = min(
                self.packs.items(), key=lambda pair: int(pair[1].get("ts") or 0)
            )[0]
            self.packs.pop(oldest, None)
        self._dirty = True
        self.save()

    def pack_entries(self, pack: str) -> Optional[List[Tuple[str, str, str]]]:
        """Стикеры набора из кэша или None (нет/устарел)."""
        rec = self.packs.get(pack)
        if not rec:
            return None
        if time.time() - int(rec.get("ts") or 0) > PACK_TTL_SECONDS:
            self.packs.pop(pack, None)
            self._dirty = True
            return None
        return [tuple(entry) for entry in rec.get("i", [])]

    def stats(self) -> Dict[str, int]:
        return {"labels": len(self.labels), "packs": len(self.packs)}

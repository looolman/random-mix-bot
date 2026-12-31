"""Разбор свободного текста пользователя: что просят — гифку, стикер или микс.

Работает без интернета и без ключей: только словари.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import content

#: служебные слова, которые не несут темы
STOP_WORDS = {
    "хочу", "хотел", "хотела", "хотелось", "хочется", "дай", "дайте", "давай", "давайте",
    "мне", "пожалуйста", "плиз", "плизз", "пришли", "пришлите", "покажи", "покажите",
    "скинь", "скиньте", "кинь", "киньте", "найди", "найдите", "можно", "нужно",
    "гифку", "гифка", "гифки", "гифку", "гифок", "гиф", "гифы", "жифку", "gif", "gifs",
    "стикер", "стикеры", "стикеров", "стикерс", "sticker", "stickers",
    "микс", "mix", "пж", "пожалуйста", "please",
    "и", "а", "в", "во", "на", "с", "со", "про", "по", "у", "о", "об", "для", "из", "к",
    "the", "a", "an", "of", "for", "to", "with", "some", "any",
    "ещё", "еще", "ещe", "просто", "немного", "какую-нибудь", "какую", "какой",
    # мусорные слова разговорной речи (не несут темы запроса)
    "там", "тут", "короче", "вообще", "типа", "значит", "это", "этот", "эта", "эти",
    "вот", "знаю", "знаешь", "помнишь", "кажется", "вроде", "твой", "твоя", "твое",
    "твои", "плиз", "просто",
}

#: слова-маркеры «полный рандом»
RANDOM_WORDS = {
    "рандом", "рандома", "рандомную", "рандомный", "рандомное", "рандома",
    "случайную", "случайный", "случайное", "случайные", "случайно",
    "любую", "любой", "любое", "любые",
    "что-нибудь", "чтонибудь", "что-то", "чтото", "что", "нибудь",
    "полный", "полную", "полное", "полностью", "абсолютный",
    "всеравно", "безразницы", "без", "разницы",
    "random", "anything", "any",
    "давай", "давайте",
}

#: маркеры типа контента
STICKER_MARKERS = {"стикер", "стикеры", "стикеров", "стикерс", "sticker", "stickers"}
MIX_MARKERS = {"микс", "mix", "смешанное", "mixrandom"}

#: отрицание в начале запроса: «не лол», «no lol», «без кота»
NEGATION_MARKERS = {
    "не", "без", "no", "not", "without", "кроме", "except",
}

#: служебные слова между отрицанием и темой: «не хочу лол», «не показывай кота»
NEGATION_FILLERS = STOP_WORDS | {
    "надо", "нужно", "люблю", "нравится", "показывай", "покажи", "ищи",
    "искать", "присылай", "кидай", "желаю", "show", "send", "want", "more",
}

_WORD_RE = re.compile(r"[a-zа-яё0-9\-]+")


@dataclass(frozen=True)
class Query:
    """Разобранный запрос пользователя."""

    kind: str                 # "gif" | "sticker" | "mix"
    tokens: Tuple[str, ...]   # значимые слова темы (может быть пусто)
    is_random: bool           # True — просят «просто что-нибудь»
    excluded: Tuple[str, ...] = ()  # что просят НЕ показывать («не лол»)

    @property
    def topic(self) -> str:
        return " ".join(self.tokens)


def normalize_text(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    text = text.replace("_", " ")
    return text


def tokenize(text: str) -> List[str]:
    return [t for t in _WORD_RE.findall(normalize_text(text)) if len(t) > 0]


def parse(text: str) -> Query:
    """Понимает, что просят: гифку/стикер/микс и по какой теме.

    Отрицание в начале («не лол», «no lol», «без кота») не становится темой:
    слово попадает в ``excluded``, а не в поиск, чтобы бот не присылал ровно
    то, что просили не показывать. Внутри фразы («Рики от этого не
    отказываются») «не» остаётся обычным словом описания.
    """
    raw_tokens = tokenize(text)
    token_set = set(raw_tokens)

    if token_set & STICKER_MARKERS:
        kind = "sticker"
    elif token_set & MIX_MARKERS:
        kind = "mix"
    else:
        kind = "gif"

    topic_tokens: List[str] = []
    excluded: List[str] = []
    negate_next = False
    saw_positive = False
    for token in raw_tokens:
        if token in NEGATION_MARKERS and not saw_positive:
            negate_next = True
            continue
        if negate_next:
            if (
                token in NEGATION_MARKERS
                or token in NEGATION_FILLERS
                or token in STICKER_MARKERS
                or token in MIX_MARKERS
            ):
                continue
            if token in RANDOM_WORDS:
                # «без разницы» — это просьба случайного контента, не отрицание
                negate_next = False
                continue
            if len(token) <= 1:
                continue
            if token not in excluded:
                excluded.append(token)
            negate_next = False
            continue
        if token in STOP_WORDS or token in STICKER_MARKERS or token in MIX_MARKERS:
            continue
        if token in RANDOM_WORDS:
            continue
        if len(token) <= 1:
            continue
        if token not in topic_tokens:
            topic_tokens.append(token)
        saw_positive = True

    if excluded:
        topic_tokens = [token for token in topic_tokens if token not in excluded]
    is_random = not topic_tokens and not excluded
    return Query(
        kind=kind,
        tokens=tuple(topic_tokens),
        is_random=is_random,
        excluded=tuple(excluded),
    )


def looks_like_wish(text: str) -> bool:
    """Похоже ли сообщение на запрос контента (а не на «привет»)."""
    if not (text or "").strip():
        return False
    query = parse(text)
    if query.tokens or query.excluded or query.is_random:
        return True
    return bool(set(tokenize(text)) & (STICKER_MARKERS | MIX_MARKERS))

"""Рандомчик 🎲 — Telegram-бот со случайными гифками и стикерами.

Запуск:  python bot.py
Настройки: файл .env (см. .env.example) или переменные окружения.
"""

from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import logging.handlers
import math
import os
import random
import re
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramNetworkError, TelegramServerError
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ChatMemberUpdated,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultCachedSticker,
    InlineQueryResultGif,
    InlineQueryResultMpeg4Gif,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)

import combot
import channels
import content
import credits
import favorites
import growth
import nsfw_rotation
import premium
import remote_state
import search
import sticker_index
import translate
from config import Config, ConfigError, load_config
from giphy import GiphyClient, _clean_query
from tenor import TenorClient, strict_match_words, strong_match
from vision import VisionClient

log = logging.getLogger("randomix")

# --------------------------------------------------------------------------- #
# Тексты и кнопки
# --------------------------------------------------------------------------- #

BTN_GIF = "🎲 Случайная гифка"
BTN_STICKER = "🎭 Случайный стикер"
BTN_MIX = "🎯 Микс: гиф/стик/канал"
BTN_CATS = "🗂 Категории"
BTN_SEARCH = "🔎 Поиск"
# Старые кнопки: оставлены рабочими — у пользователей в чате может висеть
# прежняя клавиатура, поэтому хендлеры для них сохранены.
BTN_FIND_GIF = "🔎 Гифка по описанию"
BTN_FIND_STICKER = "🔎 Стикер по описанию"
BTN_FRAME_GIF = "🖼 Гифка по кадру"
BTN_FRAME_STICKER = "🖼 Стикер по кадру"
BTN_CLEAN = "🧹 Очистить мусор"
BTN_HELP = "ℹ️ Помощь"
BTN_PROFILE = "👤 Профиль"
BTN_SHOP = "🛍 Магазин"

# Кастомные Telegram emoji-иконки для inline-кнопок (icon_custom_emoji_id).
# Это НЕ обычные эмодзи, а ID кастомных эмодзи из Telegram-паков.
# Оставь None или впиши реальные ID — тогда на кнопках появятся свои иконки.
BTN_ICONS = {
    "gif": None,
    "sticker": None,
    "mix": None,
    "cats": None,
    "search": None,
    "channel": None,
    "profile": None,
    "clean": None,
    "help": None,
    "back": None,
    "cancel": None,
    "more": None,
    "buy": None,
    "share": None,
    "invite": None,
    "shop": None,
}

# Цвета inline-кнопок (Bot API style): primary=синяя, success=зелёная, danger=красная.
BTN_STYLES = {
    "gif": "primary",
    "sticker": "primary",
    "mix": "success",
    "cats": "primary",
    "search": "success",
    "channel": "primary",
    "profile": "primary",
    "clean": "danger",
    "help": "primary",
    "back": None,
    "cancel": "danger",
    "more": "primary",
    "buy": "success",
    "share": "primary",
    "invite": "success",
    "shop": "success",
    "fav": "success",
}

# Картинки-экраны для разделов (показываются сверху, если файл существует).
# Положи картинки в random-mix-bot/assets/ с такими именами (или поменяй пути).
SCREEN_IMAGES = {
    "search": "assets/screen_search.jpg",
    "profile": "assets/screen_profile.jpg",
    "categories": "assets/screen_categories.jpg",
    "shop": "assets/screen_shop.jpg",
    "menu": "assets/screen_menu.jpg",
}


def _btn_style(key: str) -> Optional[str]:
    return BTN_STYLES.get(key)


def _btn_icon(key: str) -> Optional[str]:
    return BTN_ICONS.get(key)


def ikb(
    text: str,
    callback_data: Optional[str] = None,
    *,
    url: Optional[str] = None,
    key: Optional[str] = None,
    style: Optional[str] = None,
    icon_custom_emoji_id: Optional[str] = None,
) -> InlineKeyboardButton:
    """InlineKeyboardButton с опциональным цветом/иконкой по ключу."""
    resolved_style = style if style is not None else (_btn_style(key) if key else None)
    resolved_icon = (
        icon_custom_emoji_id
        if icon_custom_emoji_id is not None
        else (_btn_icon(key) if key else None)
    )
    kwargs: Dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if resolved_style:
        kwargs["style"] = resolved_style
    if resolved_icon:
        kwargs["icon_custom_emoji_id"] = resolved_icon
    return InlineKeyboardButton(**kwargs)

#: файл с балансами кредитов (рядом с ботом)
CREDITS_FILE = "credits.json"
FAVORITES_FILE = "favorites.json"
NSFW_STATE_FILE = "nsfw_state.json"
#: файл с Premium-подписками и лимитами рандома (рядом с ботом)
PREMIUM_FILE = "premium.json"
#: файл с рефералами и статистикой роста (рядом с ботом)
GROWTH_FILE = "growth.json"
#: файл с AI-метками реального содержимого стикеров и кэшем паков (рядом с ботом)
STICKER_INDEX_FILE = "sticker_index.json"
#: файл с базой проверенных каналов (рядом с ботом)
CHANNELS_FILE = "channels.json"  # bundled catalog
CHANNELS_STATE_FILE = "channels_state.json"

BTN_CHANNEL = "📢 Рандомный канал"

NEED_CREDITS = (
    "Кредитов не хватает 🪙 Нужно {need}, у тебя {balance}.\n"
    "Пополнить можно в профиле — кнопка «{button}»."
)

PREMIUM_BUTTON = "✨ Взять Premium — 50 ⭐"
PREMIUM_EXTEND_BUTTON = "✨ Продлить Premium — 50 ⭐"
PREMIUM_PACK_BUTTON = "✨ Premium — 50 ⭐"
PREMIUM_TITLE = "Рандомчик ✨ Premium"
PREMIUM_DESCRIPTION = (
    "30 дней: безлимитные рандомные стикеры и гифки, все категории открыты"
)
PREMIUM_ACTIVATED = (
    "✨ Premium активирован на 30 дней! Действует до {date}.\n"
    "Рандомные стикеры и гифки — без ограничений, все категории открыты.\n"
    "Поиск по описанию и фото — за кредиты 🪙"
)
PREMIUM_LIMIT_TEXT = (
    "🎲 На сегодня лимит рандомных {kind} закончился ({limit} за 3 дня). "
    "Сброс через {hours} ч.\n"
    "✨ Premium за {price} ⭐ снимает лимиты и открывает все категории."
)
PREMIUM_CATEGORY_TEXT = (
    "🔒 Категория «{title}» доступна в Premium ✨\n"
    "{price} ⭐ за {days} дней: безлимитные рандомные стикеры и гифки, "
    "все категории открыты.\n"
    "Поиск по описанию и фото — за кредиты 🪙"
)
PREMIUM_GROUP_INVOICE = "Оплата Premium доступна в личном чате с ботом ✨"

#: категории, закрытые для бесплатных пользователей (см. premium.py)
LOCKED_CATEGORIES = premium.LOCKED_CATEGORIES

#: кнопки и тексты приглашений и статистики
BTN_INVITE = "🔗 Пригласить друга"
BTN_SHARE = "📤 Поделиться ботом"
INVITE_TEXT = (
    "🔗 Пригласи друга — и получи {bonus} 🪙, когда он сделает первый поиск.\n"
    "Друг тоже получит {bonus} 🪙.\n\n"
    "Твоя ссылка:\n`{link}`"
)
REFERRAL_REWARDED = "🎉 Твой друг начал пользоваться Рандомчиком — +25 кредитов!"
STATS_FORBIDDEN = "Недоступно"
SHARE_TEXT = "Рандомчик 🎲 — случайные гифки и стикеры в Telegram!"
#: общая ссылка «поделиться ботом» (для приветствия)
SHARE_BOT_LINK = (
    "https://t.me/share/url?url="
    + quote("https://t.me/Random_gifsbot", safe="")
    + "&text="
    + quote(SHARE_TEXT, safe="")
)

PROFILE_HEADER = "👤 Профиль"
CREDITS_HINT = (
    "Поиск по описанию и кадру — 25 кредитов.\n"
    "Случайные гифки и стикеры — до 1000 за 3 дня, часть категорий — в Premium ✨"
)
INVOICE_TITLE = "Кредиты Рандомчика"
INVOICE_DESCRIPTION = (
    "{amount} кредитов для поиска гифок и стикеров по описанию и кадру. "
    "Это 25 кредитов за каждый поиск."
)

WELCOME = (
    "Привет! Я «Рандомчик» 🎲\n"
    "Присылаю случайные гифки и стикеры.\n\n"
    "Жми кнопку — или просто напиши, что хочешь:\n"
    "«котики», «хочу стикер с собаками», «смешное про еду», «полный рандом».\n\n"
    "Меня можно звать и в любом другом чате: набери @Random_gifsbot и тему.\n"
    "Или просто отправь @Random_gifsbot без текста — сразу пришлю случайную гифку или стикер.\n"
    "За каждого друга, который сделает первый поиск, — +25 кредитов тебе и ему 🪙\n\n"
    "Понравился? Поделись ботом с друзьями 👉 t.me/Random_gifsbot"
)

QUICK = "Быстрые кнопки 👇"

#: нижнюю клавиатуру возвращаем отдельным сообщением: на одном сообщении нельзя
#: отправить и reply-клавиатуру, и инлайн-кнопки («Отмена», список категорий)
KB_BACK = "Кнопки внизу 👇"

SEARCH_MENU_TEXT = "🔍 Что будем искать и как?"
CHANNEL_TEXT = (
    "{category}\n"
    "<b>{title}</b>\n"
    "{desc}\n\n"
    "{link}"
)
CHANNEL_EMPTY = "Подходящих каналов сейчас нет. Попробуй ещё раз позже."
CHANNEL_BTN_MORE = "📢 Ещё канал"
HELP_TEXT = (
    "ℹ️ Как пользоваться\n\n"
    "Команды:\n"
    "/gif — случайная гифка\n"
    "/sticker — случайный стикер\n"
    "/mix — гифка или стикер (как повезёт)\n"
    "/categories — выбрать категорию\n"
    "/menu — меню\n"
    "/profile — профиль и кредиты\n\n"
    "Можно писать словами:\n"
    "• «котики», «аниме», «еда» — гифка по теме\n"
    "• «стикер с собаками» — стикер по теме\n"
    "• «полный рандом» — что угодно\n\n"
    "«🔍 Поиск» — гифка/стикер по описанию или по кадру.\n"
    "«📢 Рандомный канал» — случайный TG-канал.\n"
    "Стикеры ищутся по темам, а не по тексту на картинке.\n"
    "«🧹 Очистить мусор» удаляет мои сообщения в этом чате.\n\n"
    "Поиск по описанию/кадру и рандомный канал — 25 🪙. Новому игроку — 75 🪙 "
    "на пробу. Случайные гифки/стикеры — до 1000 за 3 дня; категории "
    "«Аниме», «Мемы» и «Фильмы и сериалы», безлимит — в Premium за 50 ⭐. "
    "Баланс и Premium — «👤 Профиль».\n\n"
    "В любом чате: @Random_gifsbot и тема — например @Random_gifsbot котики.\n"
    "Просто @Random_gifsbot без текста — сразу случайная гифка или стикер."
)

NOT_FOUND = (
    "В подборке такого нет 😔 Вот случайная гифка.\n"
    "Подсказка: категории — кнопка «🎭 Категории»."
)

NOT_FOUND_WITH_KEY_HINT = (
    "В подборке такого нет 😔 Вот случайная гифка.\n"
    "Подсказка: категории — кнопка «🎭 Категории»."
)

STICKER_NOT_FOUND = (
    "В подборке такого нет 😔 Точного стикера не нашлось.\n"
    "Попробуй описать иначе: кто на стикере, что он делает или какая надпись.\n"
    "Подсказка: категории — кнопка «🎭 Категории»."
)

STICKER_CLOSE = "Точного стикера нет, вот из близкой темы «{title}»."

#: запрошена гифка по имени/фандому, гифок нет, но есть подходящий стикер-пак
GIF_TO_STICKER = (
    "Гифки с этим названием не нашлось 😔 "
    "Зато есть стикер из набора «{title}»."
)

#: кадр-стикер: точного совпадения нет — честно говорим, что это близкая тема
FRAME_STICKER_CLOSE = "Похожего по кадру не нашлось 😔 Вот из близкой темы «{title}»."
FRAME_STICKER_MISS = "Стикера по этому кадру в базе нет 😔 Попробуй найти по описанию."
#: кадр-стикер: AI визуально сравнил присланный кадр с кандидатами и выбрал стикер
FRAME_STICKER_VISUAL = "Нашёл стикер, похожий на твой кадр, в наборе «{title}»."

#: кадр был фото, а не стикером — подсказываем, как найти набор
FRAME_PHOTO_HINT = "Подсказка: пришли сам стикер — найду другие из его набора."

#: Giphy включён, но ничего не дал — честно говорим, что это близкая тема
GIPHY_FALLBACK = "Giphy сейчас не отвечает — вот из близкой темы «{title}»."

#: Giphy упёрся в лимит запросов (429) — прямо говорим, что подождём минуту
GIPHY_LIMIT = (
    "Giphy временно ограничил поиск 😔 Попробуй через минуту — "
    "или вот из темы «{title}»."
)

FAIL_TEXT = "😔 Не получилось отправить контент… Попробуй ещё раз"

#: временные сообщения-статусы: поиск идёт 2–10 секунд, надо показать, что живы
SEARCHING_GIF = "🔍 Ищу гифку…"
SEARCHING_STICKER = "🔍 Ищу стикер…"
SEARCHING_FRAME = "🔍 Смотрю кадр…"
SEARCHING_FRAME_STICKER = "🔍 Ищу стикер по кадру…"

#: повторы при временных сетевых сбоях Telegram/прокси (на PythonAnywhere бывает 503)
TG_RETRY_ATTEMPTS = 3
TG_RETRY_DELAY = 0.6
#: повторы скачивания картинки (у Bot.download свой поток, не через make_request)
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_RETRY_DELAY = 0.5

#: сколько паков с точным совпадением по словам пробуем, прежде чем идти в категории
MATCHED_PACK_LIMIT = 30

#: AI-проверка стикеров по описанию: картинок за один запрос и всего
VISION_STICKER_BATCH = 4
VISION_STICKER_CANDIDATES = 12
#: максимум AI-запросов по картинкам за один поиск (защита от перегрева)
VISION_STICKER_BATCHES = 3
#: сколько паков максимум проверяем через AI за один поиск (после сужения из 20к+)
VISION_PACK_LIMIT = 40
#: сколько паков-кандидатов даёт emoji-recall по всей библиотеке
VISION_EMOJI_PACKS = 16
#: сколько уже проверенных AI стикеров помним для «Ещё» в одном поиске
VISION_CHECKED_LIMIT = 120

FAST_CALLBACK = "⏳ Секунду, не так быстро!"
FAST_TEXT = "⏳ Секунду, не так быстро!"

FIND_HINTS = {
    "gif": (
        "🔍 Напиши, что должно быть на гифке — например:\n"
        "• кот танцует\n"
        "• аниме\n"
        "• смешное про еду\n\n"
        "Режим поиска по описанию остаётся активным, пока не нажмёшь «Отмена» "
        "или кнопку меню."
    ),
    "sticker": (
        "🔍 Напиши, что должно быть на стикере — например:\n"
        "• кот в очках\n"
        "• мем с собакой\n"
        "• аниме\n\n"
        "Стикеры ищутся по описанию и по тому, что реально изображено на стикере.\n"
        "Режим поиска по описанию остаётся активным, пока не нажмёшь «Отмена» "
        "или кнопку меню."
    ),
}

FIND_AGAIN = {
    "gif": "Пока не понял тему 🙂 Напиши иначе — например «кот танцует» или «аниме».",
    "sticker": "Пока не понял тему 🙂 Напиши иначе — например «кот в очках» или «мем».",
}

NEGATION_ONLY_TEXT = (
    "🙃 Понял: «{word}» показывать не нужно.\n"
    "Напиши, что показать вместо него — например, «смешной кот» или «аниме»."
)
NEGATION_MIXED_TEXT = (
    "🙃 Пока не умею искать с отрицанием — напиши, что нужно показать, "
    "без «не». Например: «кот в очках» или «смешной кот»."
)

CLEAN_START = "🧹 Убираю за собой…"
CLEAN_DONE = "Готово ✨ Чат чистый"

VISION_DISABLED = (
    "🖼 AI-поиск по кадру сейчас недоступен.\n\n"
    "Пока можно искать словами: «🔍 Гифка по описанию» или просто написать тему."
)

VISION_CONSENT = (
    "🖼 AI-поиск по кадру\n\n"
    "Пришли фото или стикер — я посмотрю, что на картинке, и подберу похожую гифку "
    "или стикер.\n\n"
    "Картинка нужна только для подбора похожего. "
    "Я не сохраняю её на диск и не пересылаю куда-либо ещё."
)

VISION_ASK = (
    "📷 Пришли фото или стикер — посмотрю, что на них, и подберу похожее."
)
VISION_ASK_STICKER = (
    "🖼 Пришли фото или стикер — посмотрю, что на них, "
    "и найду похожий стикер из наборов."
)
VISION_ASK_GIF = (
    "📷 Пришли фото или стикер — посмотрю, что на них, и найду похожую гифку."
)

VISION_FAIL = (
    "😔 Не получилось посмотреть картинку… Попробуй позже или поищи словами."
)

VISION_WRONG_TYPE = (
    "Такой файл я не разберу 🙂 Пришли обычное фото или стикер."
)

VISION_EMPTY = "Картинка не открылась 😔 Попробуй другое фото или стикер."

FRAME_PREFIX = "Вижу: "
FRAME_SAME_PACK = "Вот ещё из того же набора 🔁"
FRAME_SAME_CHARACTER = "Похожий персонаж: {name} 🔁"

COOLDOWN_SECONDS = 1.0
WARN_GAP_SECONDS = 2.5
SEARCH_TTL_SECONDS = 600.0
FRAME_TTL_SECONDS = 600.0
SENT_LIMIT = 500
#: сколько служебных текстовых экранов помним на чат (до следующего действия)
BOT_SCREENS_LIMIT = 20
#: файл с id своих сообщений — чтобы «Очистить мусор» работал после перезапуска
MESSAGES_FILE = "chat_messages.json"
#: не чаще этого интервала пишем историю на диск (pop_messages сохраняет сразу)
MESSAGES_SAVE_GAP = 2.0
CLEAN_DELAY = 2.5
RECENT_GIFS_LIMIT = 60
FAVORITES_PAGE_SIZE = 6
#: история стикеров и наборов должна быть больше самого большого пула категории
#: (после волны расширения 30.12.2026 — до ~1600 паков на категорию), иначе
#: старые паки возвращаются раньше, чем покажутся все новые, и видно повторы
RECENT_STICKERS_LIMIT = 600
RECENT_PACKS_LIMIT = 2000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
FRAME_EMOJI_PACKS = 5
GIPHY_PAGE = 25
#: страницы поиска: обычный запрос не должен занимать десятки секунд
GIPHY_OFFSETS = (0, 25, 50, 75, 100, 125, 150, 175)
GIPHY_MAX_PAGES = 3
#: вариантов запроса на один поиск: квота Giphy маленькая, но 1-й запрос часто пустой
GIPHY_MAX_VARIANTS = 8
#: из выдачи Giphy берём случайную гифку только из первых N свежих результатов
GIPHY_TOP_RESULTS = 10
#: сколько гифок просим у Tenor за раз
TENOR_LIMIT = 20
#: из скольких верхних результатов Tenor выбираем в нестрогом резерве
TENOR_TOP_RESULTS = 5

MENU_BUTTONS: Dict[str, str] = {
    BTN_GIF: "gif",
    BTN_STICKER: "sticker",
    BTN_MIX: "mix",
}


def _reply_button_key(text: str) -> str:
    """Ключ подписи кнопки: без эмодзи, регистра и лишних пробелов.

    Telegram Desktop долго хранит старую reply-клавиатуру в чате, пока бот
    не пришлёт новую. Поэтому старые подписи («🎭 Категории», «🎯 Микс»,
    «😁 Случайный стикер» и т.п.) должны нажиматься так же, как новые.
    """
    cleaned = (text or "").lower().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", cleaned))


#: действия reply-кнопок: ключи текущих и старых подписей -> действие
REPLY_ACTION_BY_KEY: Dict[str, str] = {}


def _register_reply_action(action: str, *labels: str) -> None:
    for label in labels:
        key = _reply_button_key(label)
        if key:
            REPLY_ACTION_BY_KEY[key] = action


_register_reply_action("gif", BTN_GIF, "🎲 Случайная гифка", "Случайная гифка")
_register_reply_action(
    "sticker", BTN_STICKER, "😄 Случайный стикер", "😁 Случайный стикер", "Случайный стикер"
)
_register_reply_action("mix", BTN_MIX, "🎯 Микс", "Микс")
_register_reply_action("cats", BTN_CATS, "🎭 Категории", "🗂 Категории", "Категории")
_register_reply_action("search", BTN_SEARCH, "🔍 Поиск", "🔎 Поиск", "Поиск")
_register_reply_action("channel", BTN_CHANNEL, "Рандомный канал")
_register_reply_action("clean", BTN_CLEAN, "Очистить мусор")
_register_reply_action("help", BTN_HELP, "Помощь")
_register_reply_action("profile", BTN_PROFILE, "Профиль")
_register_reply_action("shop", BTN_SHOP, "Магазин")
_register_reply_action("find:gif", BTN_FIND_GIF, "🔍 Гифка по описанию")
_register_reply_action("find:sticker", BTN_FIND_STICKER, "🔍 Стикер по описанию")
_register_reply_action("frame:gif", BTN_FRAME_GIF)
_register_reply_action("frame:sticker", BTN_FRAME_STICKER)

#: точные подписи текущей reply-клавиатуры (в группах её нет)
CURRENT_REPLY_LABELS = frozenset(
    {
        BTN_GIF,
        BTN_STICKER,
        BTN_MIX,
        BTN_CATS,
        BTN_SEARCH,
        BTN_CHANNEL,
        BTN_CLEAN,
        BTN_HELP,
        BTN_PROFILE,
        BTN_SHOP,
        BTN_FIND_GIF,
        BTN_FIND_STICKER,
        BTN_FRAME_GIF,
        BTN_FRAME_STICKER,
    }
)


def reply_action_for_text(text: Optional[str]) -> Optional[str]:
    """Действие для подписи reply-кнопки (текущей или старой) или None."""
    key = _reply_button_key(text or "")
    if not key:
        return None
    return REPLY_ACTION_BY_KEY.get(key)

COMMANDS = [
    BotCommand(command="start", description="Запустить бота и показать меню"),
    BotCommand(command="gif", description="Случайная гифка"),
    BotCommand(command="sticker", description="Случайный стикер"),
    BotCommand(command="mix", description="Гифка или стикер — как повезёт"),
    BotCommand(command="categories", description="Выбрать категорию"),
    BotCommand(command="profile", description="Профиль и кредиты"),
    BotCommand(command="shop", description="Магазин: кредиты и Premium"),
    BotCommand(command="menu", description="Меню с кнопками"),
    BotCommand(command="help", description="Как пользоваться ботом"),
    BotCommand(command="stats", description="Статистика (владелец)"),
]

_TOKEN_FOR_MASK = ""


def safe_text(text: object, token: Optional[str] = None) -> str:
    """Убирает токен бота из строки, чтобы он не попал в логи."""
    value = str(text)
    secret = token or _TOKEN_FOR_MASK
    if secret and len(secret) > 8:
        value = value.replace(secret, "***")
    return value


class RetryAiohttpSession(AiohttpSession):
    """AiohttpSession с короткими повторами при временных сетевых сбоях.

    На бесплатном PythonAnywhere запросы к Telegram идут через прокси, который
    иногда отвечает 503/обрывает соединение на доли секунды. Без повтора
    статус «Ищу…», скачивание фото или ответ пользователю просто пропадали бы.
    """

    retry_attempts = TG_RETRY_ATTEMPTS
    retry_delay = TG_RETRY_DELAY

    async def make_request(self, bot, method, timeout=None):  # type: ignore[override]
        attempt = 0
        while True:
            attempt += 1
            try:
                return await super().make_request(bot, method, timeout)
            except (TelegramNetworkError, TelegramServerError) as exc:
                if attempt >= max(1, int(self.retry_attempts)):
                    raise
                log.info(
                    "Telegram API: временный сбой (%s), повтор %d/%d",
                    safe_text(exc),
                    attempt + 1,
                    self.retry_attempts,
                )
                await asyncio.sleep(self.retry_delay * attempt)


# --------------------------------------------------------------------------- #
# Состояние (в памяти процесса)
# --------------------------------------------------------------------------- #


@dataclass
class AppState:
    """Всё состояние бота: категории, последние элементы, кулдауны."""

    category: Dict[int, str] = field(default_factory=dict)
    last_gif: Dict[int, str] = field(default_factory=dict)
    last_sticker: Dict[int, str] = field(default_factory=dict)
    #: набор последнего выданного стикера (чтобы не повторять пак подряд)
    last_pack: Dict[int, str] = field(default_factory=dict)
    last_query: Dict[int, Tuple[str, Tuple[str, ...]]] = field(default_factory=dict)
    #: полный контекст последнего текстового поиска (understanding, raw, query)
    #: для кнопки «Ещё»: чтобы продолжать тот же смысл, а не только токены
    last_search: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    cooldown: Dict[int, float] = field(default_factory=dict)
    warned: Dict[int, float] = field(default_factory=dict)
    pending_search: Dict[int, Tuple[str, float]] = field(default_factory=dict)
    #: выбранный режим «по описанию» (gif/sticker): остаётся активным после
    #: первого запроса, чтобы следующие описания искались в том же типе
    find_mode: Dict[int, Tuple[str, float]] = field(default_factory=dict)
    sent: Dict[int, Deque[int]] = field(default_factory=dict)
    recent_gifs: Dict[int, Deque[str]] = field(default_factory=dict)
    recent_stickers: Dict[int, Deque[str]] = field(default_factory=dict)
    #: недавние наборы стикеров — чтобы случайный стикер не повторял пак
    recent_packs: Dict[int, Deque[str]] = field(default_factory=dict)
    #: последний отправленный канал (для избранного и фолбэка кнопки)
    last_channel: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    #: короткие токены кнопки «В избранное»: user_id -> {token: item}
    fav_tokens: Dict[int, Dict[str, Dict[str, Any]]] = field(default_factory=dict)
    fav_seq: Dict[int, int] = field(default_factory=dict)
    pending_frame: Dict[int, Tuple[str, float]] = field(default_factory=dict)
    frame_consent: set = field(default_factory=set)
    #: подтвердившие 18+ в профиле (для NSFW-микса в категории «Аниме»)
    adult_ok: set = field(default_factory=set)
    #: id служебных текстовых «экранов» бота по chat_id (только личный чат):
    #: удаляются при следующем действии пользователя. Медиа сюда не попадает.
    bot_screens: Dict[int, List[int]] = field(default_factory=dict)
    last_frame: Dict[int, Tuple[str, Tuple[str, ...]]] = field(default_factory=dict)
    last_frame_understanding: Dict[int, Dict[str, Any]] = field(default_factory=dict)
    last_frame_file_id: Dict[int, str] = field(default_factory=dict)
    # origin стикера для поиска "тот же стикер из другого пака" (pack, unique_id, file_id)
    last_frame_origin: Dict[int, Tuple[str, str, str]] = field(default_factory=dict)
    #: путь к файлу истории сообщений (None — живём только в памяти)
    messages_path: Optional[str] = None
    #: когда последний раз писали файл (monotonic)
    _saved_at: float = field(default=0.0, repr=False)
    #: были изменения, которые пока отложены троттлингом
    _save_pending: bool = field(default=False, repr=False)

    def selected_category(self, user_id: int) -> Optional[str]:
        return self.category.get(user_id)

    def set_category(self, user_id: int, category: Optional[str]) -> None:
        if category:
            self.category[user_id] = category
        else:
            self.category.pop(user_id, None)

    def take_slot(self, user_id: int, now: Optional[float] = None) -> bool:
        """True — можно отправлять контент, False — слишком часто."""
        now = time.monotonic() if now is None else now
        last = self.cooldown.get(user_id)
        if last is not None and now - last < COOLDOWN_SECONDS:
            return False
        self.cooldown[user_id] = now
        return True

    def should_warn(self, user_id: int, now: Optional[float] = None) -> bool:
        """Предупреждение о спешке — не чаще раза в пару секунд."""
        now = time.monotonic() if now is None else now
        last = self.warned.get(user_id)
        if last is not None and now - last < WARN_GAP_SECONDS:
            return False
        self.warned[user_id] = now
        return True

    # --- ожидание поиска по описанию ---------------------------------------
    def set_pending_search(
        self, user_id: int, kind: str, ttl: float = SEARCH_TTL_SECONDS
    ) -> None:
        self.pending_search[user_id] = (kind, time.monotonic() + ttl)

    def pending_search_kind(self, user_id: int) -> Optional[str]:
        """Тип поиска, если пользователь всё ещё ждёт приглашение."""
        item = self.pending_search.get(user_id)
        if not item:
            return None
        kind, deadline = item
        if time.monotonic() > deadline:
            self.pending_search.pop(user_id, None)
            return None
        return kind

    def clear_pending_search(self, user_id: int) -> None:
        self.pending_search.pop(user_id, None)

    def set_find_mode(
        self, user_id: int, kind: str, ttl: float = SEARCH_TTL_SECONDS
    ) -> None:
        self.find_mode[user_id] = (kind, time.monotonic() + ttl)

    def find_mode_kind(self, user_id: int) -> Optional[str]:
        """Тип поиска по описанию, если режим ещё активен."""
        item = self.find_mode.get(user_id)
        if not item:
            return None
        kind, deadline = item
        if time.monotonic() > deadline:
            self.find_mode.pop(user_id, None)
            return None
        return kind

    def clear_find_mode(self, user_id: int) -> None:
        self.find_mode.pop(user_id, None)

    # --- недавние результаты (чтобы «Ещё» давало новое) ---------------------
    def recent_gif_list(self, user_id: int) -> Tuple[str, ...]:
        return tuple(self.recent_gifs.get(user_id, ()))

    def remember_gif(self, user_id: int, url: str) -> None:
        if not url:
            return
        queue = self.recent_gifs.get(user_id)
        if queue is None:
            queue = deque(maxlen=RECENT_GIFS_LIMIT)
            self.recent_gifs[user_id] = queue
        if url in queue:
            queue.remove(url)
        queue.append(url)

    def recent_sticker_list(self, user_id: int) -> Tuple[str, ...]:
        return tuple(self.recent_stickers.get(user_id, ()))

    def remember_sticker(self, user_id: int, file_id: str) -> None:
        if not file_id:
            return
        queue = self.recent_stickers.get(user_id)
        if queue is None:
            queue = deque(maxlen=RECENT_STICKERS_LIMIT)
            self.recent_stickers[user_id] = queue
        if file_id in queue:
            queue.remove(file_id)
        queue.append(file_id)

    def recent_pack_list(self, user_id: int) -> Tuple[str, ...]:
        return tuple(self.recent_packs.get(user_id, ()))

    def remember_pack(self, user_id: int, pack: str) -> None:
        if not pack:
            return
        queue = self.recent_packs.get(user_id)
        if queue is None:
            queue = deque(maxlen=RECENT_PACKS_LIMIT)
            self.recent_packs[user_id] = queue
        if pack in queue:
            queue.remove(pack)
        queue.append(pack)

    def remember_fav_item(
        self, user_id: int, item: Dict[str, Any], prefix: str = "i"
    ) -> str:
        """Запоминает элемент под коротким токеном для callback «В избранное»."""
        seq = self.fav_seq.get(user_id, 0) + 1
        self.fav_seq[user_id] = seq
        token = f"{prefix}{seq}"
        bucket = self.fav_tokens.setdefault(user_id, {})
        bucket[token] = dict(item)
        if len(bucket) > 40:
            for key in list(bucket.keys())[:-40]:
                bucket.pop(key, None)
        return token

    def fav_item_by_token(
        self, user_id: int, token: str
    ) -> Optional[Dict[str, Any]]:
        item = (self.fav_tokens.get(user_id) or {}).get(str(token or ""))
        return dict(item) if isinstance(item, dict) else None

    # --- ожидание кадра (AI-поиск) ------------------------------------------
    def set_pending_frame(
        self, user_id: int, kind: str, ttl: float = FRAME_TTL_SECONDS
    ) -> None:
        self.pending_frame[user_id] = (kind, time.monotonic() + ttl)

    def pending_frame_kind(self, user_id: int) -> Optional[str]:
        item = self.pending_frame.get(user_id)
        if not item:
            return None
        kind, deadline = item
        if time.monotonic() > deadline:
            self.pending_frame.pop(user_id, None)
            return None
        return kind

    def clear_pending_frame(self, user_id: int) -> None:
        self.pending_frame.pop(user_id, None)

    def has_frame_consent(self, user_id: int) -> bool:
        return user_id in self.frame_consent

    def give_frame_consent(self, user_id: int) -> None:
        self.frame_consent.add(user_id)

    def is_adult(self, user_id: int) -> bool:
        return user_id in self.adult_ok

    def set_adult(self, user_id: int, ok: bool = True) -> None:
        if ok:
            self.adult_ok.add(user_id)
        else:
            self.adult_ok.discard(user_id)

    # --- учёт своих сообщений (для «Очистить мусор») ------------------------
    def enable_message_store(self, path: Optional[str]) -> None:
        """Включает файл истории сообщений и загружает его (ошибки не роняют бота)."""
        self.messages_path = path or None
        self._saved_at = 0.0
        self._save_pending = False
        if self.messages_path:
            self._load_messages()

    def _load_messages(self) -> None:
        """Читает {"chat_id": [message_id, ...]} и игнорирует мусор."""
        path = self.messages_path
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except FileNotFoundError:
            return
        except Exception as exc:
            log.info(
                "История сообщений не прочиталась (%s) — начинаю с чистого листа",
                type(exc).__name__,
            )
            return
        if not isinstance(raw, dict):
            return
        loaded = 0
        for chat_key, ids in raw.items():
            try:
                chat_id = int(chat_key)
            except (TypeError, ValueError):
                continue
            if not isinstance(ids, list):
                continue
            queue: Deque[int] = deque(maxlen=SENT_LIMIT)
            for item in ids:
                if isinstance(item, bool) or not isinstance(item, int):
                    continue
                if item > 0:
                    queue.append(int(item))
            if queue:
                self.sent[chat_id] = queue
                loaded += 1
        if loaded:
            log.info("История сообщений загружена: чатов %d", loaded)

    def _save_messages(self, force: bool = False) -> None:
        """Пишет историю атомарно (временный файл + os.replace), без частых записей."""
        path = self.messages_path
        if not path:
            return
        now = time.monotonic()
        if not force and now - self._saved_at < MESSAGES_SAVE_GAP:
            self._save_pending = True
            return
        payload: Dict[str, List[int]] = {}
        for chat_id, queue in self.sent.items():
            if not queue:
                continue
            payload[str(chat_id)] = list(queue)[-SENT_LIMIT:]
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
            os.replace(tmp_path, path)
            self._saved_at = now
            self._save_pending = False
        except Exception as exc:
            log.info(
                "Не удалось сохранить историю сообщений (%s)",
                type(exc).__name__,
            )
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    def remember_message(self, chat_id: int, message_id: Optional[int]) -> None:
        if not message_id:
            return
        queue = self.sent.get(chat_id)
        if queue is None:
            queue = deque(maxlen=SENT_LIMIT)
            self.sent[chat_id] = queue
        queue.append(int(message_id))
        self._save_messages()

    def pop_messages(self, chat_id: int) -> List[int]:
        queue = self.sent.pop(chat_id, None)
        ids = list(queue) if queue else []
        # очистку фиксируем сразу: иначе после рестарта id «воскреснут»
        self._save_messages(force=True)
        # «экраны» уже среди удаляемых сообщений — второй раз их не трогаем
        try:
            self.bot_screens.pop(int(chat_id), None)
        except (TypeError, ValueError):
            pass
        return ids

    # --- служебные «экраны» бота (автоочистка в личном чате) ----------------
    def remember_screen(self, chat_id: int, message_id: Any) -> None:
        """Запомнить id текстового экрана бота (удаляется при следующем действии)."""
        try:
            mid = int(message_id)
            cid = int(chat_id)
        except (TypeError, ValueError):
            return
        if mid <= 0:
            return
        items = self.bot_screens.setdefault(cid, [])
        if mid not in items:
            items.append(mid)
        if len(items) > BOT_SCREENS_LIMIT:
            del items[:-BOT_SCREENS_LIMIT]

    def pop_screens(self, chat_id: int) -> List[int]:
        """Забрать накопленные id экранов (список очищается)."""
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return []
        return list(self.bot_screens.pop(cid, ()) or ())


# --------------------------------------------------------------------------- #
# Стикеры: кэш file_id по наборам
# --------------------------------------------------------------------------- #

StickerFetch = Callable[[str], object]


class StickerSource:
    """Достаёт стикеры (file_id + emoji) из публичных наборов и кэширует их."""

    def __init__(self) -> None:
        self.cache: Dict[str, List[Tuple[str, str]]] = {}
        #: сырой ответ fetch: там может быть file_unique_id (третий элемент)
        self.raw: Dict[str, List[tuple]] = {}
        #: статичный превью-файл для AI: у анимированных стикеров это thumbnail
        self.previews: Dict[str, Dict[str, str]] = {}
        self.failed: set = set()
        #: необязательный StickerIndex: постоянный кэш списков паков на диске
        self.cache_store: Any = None

    async def entries(
        self, pack: str, fetch: StickerFetch
    ) -> Optional[List[Tuple[str, str]]]:
        """[(file_id, emoji), ...] набора; None — набор недоступен."""
        if pack in self.cache:
            return self.cache[pack]
        if pack in self.failed:
            return None
        store = self.cache_store
        if store is not None:
            try:
                cached = store.pack_entries(pack)
            except Exception:
                cached = None
            if cached:
                items = [(file_id, emoji) for file_id, emoji, _unique in cached]
                self.cache[pack] = items
                self.raw[pack] = list(cached)
                self.previews[pack] = {
                    file_id: file_id for file_id, _emoji, _unique in cached
                }
                return items
        try:
            raw = await fetch(pack)
        except Exception as exc:
            log.warning("Набор стикеров %s недоступен (%s)", pack, safe_text(exc))
            self.failed.add(pack)
            return None

        raw_items: List[tuple] = []
        items: List[Tuple[str, str]] = []
        previews: Dict[str, str] = {}
        for item in raw or []:
            if isinstance(item, (tuple, list)) and item:
                file_id = str(item[0] or "")
                emoji = str(item[1] or "") if len(item) > 1 else ""
                unique = str(item[2] or "") if len(item) > 2 else ""
                preview = str(item[3] or "") if len(item) > 3 else ""
            else:
                file_id, emoji, unique, preview = str(item or ""), "", "", ""
            if file_id:
                items.append((file_id, emoji))
                raw_items.append((file_id, emoji, unique))
                previews[file_id] = preview or file_id

        if not items:
            log.warning("Набор стикеров %s пуст или недоступен", pack)
            self.failed.add(pack)
            return None
        self.cache[pack] = items
        self.raw[pack] = raw_items
        self.previews[pack] = previews
        store = self.cache_store
        if store is not None:
            try:
                store.remember_pack(pack, raw_items)
            except Exception:
                pass
        return items

    async def pick_from_pack(
        self,
        pack: str,
        fetch: StickerFetch,
        rng: Optional[random.Random] = None,
        exclude: Sequence[str] = (),
        exclude_unique: Sequence[str] = (),
        emojis: Sequence[str] = (),
    ) -> Optional[str]:
        """Стикер из конкретного набора, кроме присланного пользователем.

        Присланный стикер отсекается по ``file_unique_id`` (надёжно между ботами)
        и, на всякий случай, по ``file_id``. Если есть эмодзи из AI-описания,
        сначала ищутся стикеры с таким же эмодзи. None — другого стикера нет.
        """
        entries = await self.entries(pack, fetch)
        if not entries:
            return None
        rng = rng or random
        unique_by_file = {file_id: unique for file_id, _e, unique in self.raw.get(pack, [])}
        banned = {str(item) for item in exclude if item}
        banned_unique = {str(item) for item in exclude_unique if item}

        candidates: List[Tuple[str, str]] = []
        for file_id, emoji in entries:
            if file_id in banned:
                continue
            unique = unique_by_file.get(file_id) or ""
            if unique and unique in banned_unique:
                continue
            candidates.append((file_id, emoji))
        if not candidates:
            return None

        emoji_set = {content.normalize_emoji(item) for item in emojis if item}
        emoji_set.discard("")
        if emoji_set:
            matching = [
                file_id
                for file_id, emoji in candidates
                if content.normalize_emoji(emoji) in emoji_set
            ]
            if matching:
                return rng.choice(matching)
        return rng.choice([file_id for file_id, _emoji in candidates])

    def preview_id(self, pack: str, file_id: str) -> str:
        """Файл для AI: статичный thumbnail анимированного стикера или он сам."""
        return self.previews.get(str(pack or ""), {}).get(str(file_id or ""), "") or str(
            file_id or ""
        )

    async def file_ids(self, pack: str, fetch: StickerFetch) -> Optional[List[str]]:
        entries = await self.entries(pack, fetch)
        if not entries:
            return None
        return [file_id for file_id, _emoji in entries]

    async def pick(
        self,
        packs: Sequence[str],
        fetch: StickerFetch,
        last: Optional[str] = None,
        rng: Optional[random.Random] = None,
        exclude: Sequence[str] = (),
        emojis: Sequence[str] = (),
        emoji_packs: int = 5,
        want_pack: bool = False,
    ) -> str | Tuple[str, str]:
        """Стикер из первого доступного пака; павшие паки пропускаются.

        Сначала (по первым `emoji_packs` пакам) ищутся стикеры с подходящим
        эмодзи, затем — любой стикер. Недавние (`exclude`) не повторяются,
        но если весь пул исчерпан, история сбрасывается. ``want_pack=True`` —
        вернуть ещё и имя набора: ``(file_id, pack)``.
        """
        rng = rng or random
        banned = {str(item) for item in exclude if item}
        if last:
            banned.add(str(last))
        emoji_set = {content.normalize_emoji(item) for item in emojis if item}
        emoji_set.discard("")

        def chosen(file_id: str, pack: str) -> str | Tuple[str, str]:
            return (file_id, pack) if want_pack else file_id

        async def collect(pack: str) -> List[Tuple[str, str]]:
            return await self.entries(pack, fetch) or []

        if emoji_set:
            for pack in list(packs)[:emoji_packs]:
                entries = await collect(pack)
                matching = [
                    file_id for file_id, emoji in entries
                    if emoji
                    and content.normalize_emoji(emoji) in emoji_set
                    and file_id not in banned
                ]
                if matching:
                    return chosen(rng.choice(matching), pack)

        exhausted: Optional[Tuple[str, List[str]]] = None
        for pack in packs:
            entries = await collect(pack)
            if not entries:
                continue
            ids = [file_id for file_id, _emoji in entries]
            fresh = [file_id for file_id in ids if file_id not in banned]
            if fresh:
                return chosen(rng.choice(fresh), pack)
            # Все стикеры пака уже в истории: запомним как запасной вариант,
            # но сначала поищем свежий стикер в следующих name-паках.
            if exhausted is None:
                exhausted = (pack, ids)
        if exhausted is not None:
            pack, ids = exhausted
            return chosen(rng.choice(ids), pack)  # вся история — начинаем заново
        raise content.ContentError("Ни один набор стикеров не доступен")


# --------------------------------------------------------------------------- #
# Зависимости
# --------------------------------------------------------------------------- #


@dataclass
class Deps:
    """Всё, что нужно хендлерам (удобно подменять в тестах)."""

    bot: Bot
    cfg: Config
    state: AppState = field(default_factory=AppState)
    stickers: StickerSource = field(default_factory=StickerSource)
    giphy: Optional[GiphyClient] = None
    tenor: Optional[Any] = None
    vision: Optional[Any] = None
    #: автоперевод RU→EN (Giphy/Tenor, имена паков, инлайн, «Ещё»)
    translator: Optional[Any] = None
    rng: random.Random = field(default_factory=random.Random)
    #: кредиты и платежи; в рабочем запуске — с файлом, в тестах — в памяти
    credits: credits.CreditsStore = field(
        default_factory=lambda: credits.CreditsStore(path=None)
    )
    #: Premium-подписки и лимиты рандома; в рабочем запуске — с файлом
    premium: premium.PremiumStore = field(
        default_factory=lambda: premium.PremiumStore(path=None)
    )
    #: рефералы и статистика роста; в рабочем запуске — с файлом
    growth: growth.GrowthStore = field(
        default_factory=lambda: growth.GrowthStore(path=None)
    )
    #: AI-метки реального содержимого стикеров и кэш паков (JSON рядом с ботом)
    content_index: sticker_index.StickerIndex = field(
        default_factory=lambda: sticker_index.StickerIndex(path=None)
    )
    #: избранное пользователей (стикеры, гифки, каналы)
    favorites: favorites.FavoritesStore = field(
        default_factory=lambda: favorites.FavoritesStore(path=None)
    )
    #: персональная ротация 18+ подборки (без повторов, переживает рестарт)
    nsfw_rotation: nsfw_rotation.NsfwRotationStore = field(
        default_factory=lambda: nsfw_rotation.NsfwRotationStore(path=None)
    )

    #: ??????? ????????? TG-??????? (??? ???????? ?? ????????????)
    channels: channels.ChannelStore = field(
        default_factory=lambda: channels.ChannelStore(path=None)
    )
    def __post_init__(self) -> None:
        if self.stickers.cache_store is None:
            self.stickers.cache_store = self.content_index


# --------------------------------------------------------------------------- #
# Клавиатуры
# --------------------------------------------------------------------------- #


def main_reply_kb() -> ReplyKeyboardMarkup:
    """Основная клавиатура: 4 ряда."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_GIF), KeyboardButton(text=BTN_STICKER)],
            [KeyboardButton(text=BTN_CHANNEL), KeyboardButton(text=BTN_MIX)],
            [KeyboardButton(text=BTN_SEARCH), KeyboardButton(text=BTN_CATS)],
            [KeyboardButton(text=BTN_PROFILE), KeyboardButton(text=BTN_SHOP)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Гифка, стикер, поиск, микс или канал",
    )


def reply_kb_for(chat_id: int) -> Optional[ReplyKeyboardMarkup]:
    """Reply-клавиатура только в личных чатах: в группах её не показываем."""
    try:
        private = int(chat_id) > 0
    except (TypeError, ValueError):
        return None
    return main_reply_kb() if private else None


def main_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                ikb(BTN_GIF, "act:gif", key="gif"),
                ikb(BTN_STICKER, "act:sticker", key="sticker"),
            ],
            [
                ikb(BTN_CHANNEL, "act:channel", key="channel"),
                ikb(BTN_MIX, "act:mix", key="mix"),
            ],
            [
                ikb(BTN_SEARCH, "search:menu", key="search"),
                ikb(BTN_CATS, "cat:list", key="cats"),
            ],
            [
                ikb(BTN_PROFILE, "profile", key="profile"),
                ikb(BTN_SHOP, "shop:open", key="shop"),
            ],
        ]
    )


def ref_link(user_id: int) -> str:
    """Персональная ссылка-приглашение."""
    return f"{growth.REF_LINK}{int(user_id)}"


def share_url(user_id: Optional[int] = None) -> str:
    """Ссылка «Поделиться» в Telegram (личная, если известен id)."""
    link = ref_link(user_id) if user_id else "https://t.me/Random_gifsbot"
    return (
        f"https://t.me/share/url?url={quote(link, safe='')}"
        f"&text={quote(SHARE_TEXT, safe='')}"
    )


def invite_kb(user_id: int) -> InlineKeyboardMarkup:
    """Экран приглашения: поделиться ссылкой и вернуться в профиль."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=BTN_SHARE, url=share_url(user_id))],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="profile")],
        ]
    )


def shop_kb(is_owner: bool = False, premium_active: bool = False) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if is_owner:
        label = "💎 Premium (у вас безлимит)"
    else:
        label = PREMIUM_EXTEND_BUTTON if premium_active else PREMIUM_PACK_BUTTON
    rows.append([ikb(label, "buy:premium", key="buy")])
    for amount, stars in credits.PACKS.items():
        rows.append([ikb(f"{amount} кредитов — {stars} ⭐", f"buy:{amount}", key="buy")])
    rows.append([ikb("🧹 Очистить мусор", "clean", key="clean")])
    rows.append([ikb("⬅️ Назад", "profile:back", key="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_kb(
    is_owner: bool = False,
    premium_active: bool = False,
    user_id: Optional[int] = None,
    adult_ok: bool = False,
    is_private: bool = True,
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [ikb(BTN_INVITE, "invite", key="invite")]
    ]
    if user_id:
        rows[0].append(ikb(BTN_SHARE, url=share_url(user_id), key="share"))
    rows.append([ikb("🛍 Магазин (кредиты и Premium)", "shop:open", key="shop")])
    if is_private:
        rows.append([ikb("⭐ Избранное", "fav:list", key="fav")])
    if is_private and (is_owner or premium_active):
        # В профиле просто подтверждение возраста — без рекламы NSFW-доступа;
        # сам NSFW-микс в «Аниме» включается молча после подтверждения.
        if adult_ok:
            rows.append(
                [ikb("✅ 18 лет подтверждено", "adult:off", key="adult")]
            )
        else:
            rows.append(
                [ikb("🔞 Подтвердить, что тебе 18 лет", "adult:yes", key="adult")]
            )
    rows.append([ikb("⬅️ Назад", "profile:back", key="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _fav_short_title(text: str, limit: int = 26) -> str:
    value = " ".join(str(text or "").split())
    if not value:
        return "Без названия"
    return value if len(value) <= limit else value[: limit - 1] + "…"


def favorites_page_kb(
    items: Sequence[Dict[str, Any]], page: int, pages: int
) -> InlineKeyboardMarkup:
    """Клавиатура экрана «Избранное»: отправить/удалить + страницы + назад."""
    rows: List[List[InlineKeyboardButton]] = []
    icons = {"sticker": "🎭", "gif": "🎬", "channel": "📢"}
    for offset, item in enumerate(items):
        index = page * FAVORITES_PAGE_SIZE + offset
        kind = str(item.get("kind") or "")
        icon = icons.get(kind, "⭐")
        title = _fav_short_title(str(item.get("title") or ""))
        rows.append(
            [
                ikb(f"▶️ {icon} {title}", f"fav:send:{index}", key="more"),
                ikb("❌", f"fav:del:{index}", key="cancel"),
            ]
        )
    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(ikb("◀️", f"fav:page:{page - 1}", key="back"))
    if pages > 1:
        nav.append(ikb(f"{page + 1}/{pages}", "fav:list", key="back"))
    if page + 1 < pages:
        nav.append(ikb("▶️", f"fav:page:{page + 1}", key="back"))
    if nav:
        rows.append(nav)
    rows.append([ikb("⬅️ Назад", "profile", key="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def premium_offer_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [ikb(PREMIUM_BUTTON, "buy:premium", key="buy")],
            [ikb(BTN_PROFILE, "profile", key="profile")],
        ]
    )


def premium_category_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [ikb(PREMIUM_BUTTON, "buy:premium", key="buy")],
            [ikb("⬅️ Назад", "cat:list", key="back")],
        ]
    )


def profile_only_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[ikb(BTN_PROFILE, "profile", key="profile")]]
    )


def search_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                ikb(BTN_FIND_GIF, "find:gif", key="search"),
                ikb(BTN_FIND_STICKER, "find:sticker", key="search"),
            ],
            [
                ikb(BTN_FRAME_GIF, "frame:gif", key="gif"),
                ikb(BTN_FRAME_STICKER, "frame:sticker", key="sticker"),
            ],
            [ikb("Отмена", "find:cancel", key="cancel")],
        ]
    )


def cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[ikb("Отмена", "find:cancel", key="cancel")]]
    )


def consent_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [ikb("✅ Согласен", "frame:yes", key="buy")],
            [ikb("Отмена", "frame:cancel", key="cancel")],
        ]
    )


def result_kb(
    repeat: str = "gif", fav_token: Optional[str] = None
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [
            ikb("🎲 Ещё", f"more:{repeat}", key="more"),
            ikb(BTN_CATS, "cat:list", key="cats"),
        ]
    ]
    if fav_token:
        rows.append(
            [ikb("⭐ В избранное", f"fav:add:{fav_token}", key="fav")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def retry_kb(repeat: str = "gif") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                ikb("🔁 Попробовать снова", f"more:{repeat}", key="more"),
                ikb(BTN_CATS, "cat:list", key="cats"),
            ]
        ]
    )


def channel_kb(fav_token: Optional[str] = None) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = [
        [ikb(CHANNEL_BTN_MORE, "channel:more", key="channel")]
    ]
    if fav_token:
        rows.append([ikb("⭐ В избранное", f"fav:add:{fav_token}", key="fav")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _md_link_to_text(value: str) -> str:
    """[title](url) -> title (url), чтобы markdown-ссылки не ломали HTML."""
    def repl(m: re.Match[str]) -> str:
        label = (m.group(1) or "").strip()
        url = (m.group(2) or "").strip()
        if not label:
            return url
        if not url or url in label:
            return label
        return f"{label} ({url})"
    return re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", repl, value)


def render_channel_text(channel: Dict[str, Any]) -> str:
    title = html.escape(_md_link_to_text(str(channel.get("title") or "Канал")).strip() or "Канал")
    desc = html.escape(_md_link_to_text(str(channel.get("desc") or "Интересный канал")).strip() or "Интересный канал")
    category = html.escape(str(channel.get("category") or "📢 Канал").strip() or "📢 Канал")
    link = str(channel.get("link") or "").strip()
    username = str(channel.get("username") or "").strip().lstrip("@")
    if not link and username:
        link = f"https://t.me/{username}"
    link = html.escape(link)
    return CHANNEL_TEXT.format(category=category, title=title, desc=desc, link=link)


def _fav_sticker_pack(deps: Deps, user_id: int, file_id: str) -> str:
    pack = content.ANIME_NSFW_PACK_BY_ID.get(str(file_id or ""))
    if pack:
        return pack
    return str(deps.state.last_pack.get(user_id) or "")


def register_sticker_fav(deps: Deps, user_id: int, file_id: str) -> str:
    """Запоминает стикер под токеном и возвращает его для кнопки «В избранное»."""
    pack = _fav_sticker_pack(deps, user_id, file_id)
    title = content.pack_title(pack) if pack else "Стикер"
    item = {"kind": "sticker", "id": str(file_id), "title": title}
    return deps.state.remember_fav_item(user_id, item, "s")


def register_gif_fav(deps: Deps, user_id: int, url: str) -> str:
    item = {"kind": "gif", "id": str(url), "title": "Гифка"}
    return deps.state.remember_fav_item(user_id, item, "g")


def register_channel_fav(
    deps: Deps, user_id: int, channel: Dict[str, Any]
) -> str:
    """Запоминает канал под токеном (и как последний канал пользователя)."""
    payload = dict(channel or {})
    deps.state.last_channel[user_id] = payload
    link = str(payload.get("link") or "").strip()
    username = str(payload.get("username") or "").strip().lstrip("@")
    item_id = link or (f"@{username}" if username else str(payload.get("title") or ""))
    title = str(payload.get("title") or "Канал")
    item = {
        "kind": "channel",
        "id": item_id,
        "title": title,
        "extra": payload,
    }
    return deps.state.remember_fav_item(user_id, item, "c")


def favorite_item_from_token(
    deps: Deps, user_id: int, token: str
) -> Optional[Dict[str, Any]]:
    """Достаёт элемент по токену; для старых кнопок — последний контент."""
    item = deps.state.fav_item_by_token(user_id, token)
    if item:
        return item
    token = str(token or "")
    prefix = token[:1]
    if prefix == "s":
        file_id = deps.state.last_sticker.get(user_id)
        if file_id:
            pack = _fav_sticker_pack(deps, user_id, file_id)
            return {
                "kind": "sticker",
                "id": str(file_id),
                "title": content.pack_title(pack) if pack else "Стикер",
            }
    elif prefix == "g":
        url = deps.state.last_gif.get(user_id)
        if url:
            return {"kind": "gif", "id": str(url), "title": "Гифка"}
    elif prefix == "c":
        channel = deps.state.last_channel.get(user_id)
        if channel:
            link = str(channel.get("link") or "").strip()
            username = str(channel.get("username") or "").strip().lstrip("@")
            item_id = link or (
                f"@{username}" if username else str(channel.get("title") or "")
            )
            return {
                "kind": "channel",
                "id": item_id,
                "title": str(channel.get("title") or "Канал"),
                "extra": dict(channel),
            }
    return None


async def send_random_channel(
    deps: Deps,
    chat_id: int,
    user_id: int,
    username: str = "",
) -> bool:
    # Send random TG channel (25 credits). Returns True if sent.
    state = deps.state
    if not state.take_slot(user_id):
        if state.should_warn(user_id):
            await send_text(deps, chat_id, FAST_TEXT)
        return False
    charged = await charge_search(deps, chat_id, user_id, username)
    if charged is None:
        return False
    try:
        channel = deps.channels.pick(user_id, rng=deps.rng)
    except Exception as exc:
        log.warning("Channel pick failed: %s", safe_text(exc))
        channel = None
    if not channel:
        if charged:
            await refund_search(deps, user_id)
        await send_text(deps, chat_id, CHANNEL_EMPTY)
        return False
    try:
        fav_token = register_channel_fav(deps, user_id, channel)
        await send_text(
            deps,
            chat_id,
            render_channel_text(channel),
            channel_kb(fav_token),
            parse_mode="HTML",
        )
    except Exception as exc:
        log.warning("Channel send failed: %s", safe_text(exc))
        if charged:
            await refund_search(deps, user_id)
        try:
            await send_text(deps, chat_id, FAIL_TEXT)
        except Exception:
            pass
        return False
    await finish_paid_search(deps, user_id, charged, True)
    return True


def categories_kb(
    current: Optional[str] = None, premium: bool = True
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    row: List[InlineKeyboardButton] = []
    for key in content.CATEGORY_KEYS:
        title = str(content.CATEGORIES[key]["title"])
        if not premium and key in LOCKED_CATEGORIES:
            title = f"🔒 {title}"
        if key == current:
            title = f"✅ {title}"
        row.append(ikb(title, f"cat:{key}", key="cats"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    any_title = "✅ 🎲 Любое" if current is None else "🎲 Любое"
    rows.append([ikb(any_title, f"cat:{content.ANY_CATEGORY}", key="mix")])
    rows.append([ikb("⬅️ Назад", "profile:back", key="back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --------------------------------------------------------------------------- #
# Контент
# --------------------------------------------------------------------------- #


async def fetch_pack_stickers(
    bot: Bot, pack: str
) -> List[Tuple[str, str, str, str]]:
    """[(file_id, emoji, file_unique_id, preview_file_id), ...] из Bot API.

    ``preview_file_id`` — статичный thumbnail для анимированных/видео
    стикеров; для обычных совпадает с ``file_id``. AI не умеет смотреть
    .tgs/.webm, поэтому проверяет превью, а отправляет исходный стикер.
    """
    sticker_set = await bot.get_sticker_set(name=pack)
    items: List[Tuple[str, str, str, str]] = []
    for sticker in getattr(sticker_set, "stickers", []) or []:
        file_id = getattr(sticker, "file_id", None)
        if not file_id:
            continue
        emoji = getattr(sticker, "emoji", "") or ""
        unique = getattr(sticker, "file_unique_id", "") or ""
        thumb = getattr(sticker, "thumbnail", None) or getattr(sticker, "thumb", None)
        preview = str(getattr(thumb, "file_id", "") or "") if thumb else ""
        items.append((str(file_id), str(emoji), str(unique), preview))
    return items


async def fetch_pack_ids(bot: Bot, pack: str) -> List[str]:
    """file_id всех стикеров набора (совместимость)."""
    return [item[0] for item in await fetch_pack_stickers(bot, pack)]


def pack_fetch(deps: "Deps") -> StickerFetch:
    return lambda pack: fetch_pack_stickers(deps.bot, pack)


async def giphy_search_fresh(
    deps: "Deps",
    query: str,
    exclude: Sequence[str] = (),
    pages: int = GIPHY_MAX_PAGES,
    start_page: int = 0,
) -> Optional[str]:
    """Гифка из Giphy, не повторяя недавние: перебираем страницы, потом сброс.

    ``pages`` ограничивает число запросов: один поиск не должен длиться вечно.
    ``start_page`` — с какой страницы выдачи начинать (по умолчанию с первой:
    недавние гифки и так исключаются через ``exclude``).
    """
    if deps.giphy is None or not deps.giphy.enabled:
        return None
    banned = {str(url) for url in exclude if url}
    fallback: List[str] = []
    for offset in GIPHY_OFFSETS[start_page : start_page + max(1, pages)]:
        try:
            items = await deps.giphy.search_many(query, limit=GIPHY_PAGE, offset=offset)
        except Exception as exc:
            log.warning("Giphy недоступен (%s)", safe_text(exc))
            break
        urls = [
            str(item.get("gif") or item.get("mp4"))
            for item in items
            if item.get("gif") or item.get("mp4")
        ]
        if not urls:
            break
        if not fallback:
            fallback = urls
        fresh = [url for url in urls if url not in banned]
        if fresh:
            # первые результаты Giphy релевантнее: не разбрасываемся по всей странице
            return deps.rng.choice(fresh[:GIPHY_TOP_RESULTS])
    if fallback:
        log.info("Giphy: недавние кончились, начинаю историю заново")
        return deps.rng.choice(fallback[:GIPHY_TOP_RESULTS])
    return None


#: категория AI -> короткое английское слово для запроса Giphy
CATEGORY_EN: Dict[str, str] = {
    "anime": "anime",
    "cats": "cat",
    "dogs": "dog",
    "funny": "funny",
    "love": "love",
    "food": "food",
    "dance": "dance",
    "cute": "cute",
    "animals": "animal",
    "reactions": "reaction",
    "sport": "sport",
    "sleep": "sleep",
    "holiday": "holiday",
    "memes": "meme",
    "movies": "movies",
}

#: английские служебные слова — в короткий запрос их не берём
EN_STOPWORDS = frozenset(
    "a an the and or of in on at to with for from by is are was were "
    "his her their its this that very some".split()
)

#: эмоция для запроса «категория + эмоция»: (английское слово, подсказки)
EMOTION_WORDS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("angry", ("angry", "anger", "mad", "обид", "зл", "серди", "раздраж")),
    ("sad", ("sad", "cry", "crying", "груст", "плач", "печал", "тоск")),
    ("funny", ("funny", "laugh", "lol", "смеш", "смех", "ржу", "шут")),
    ("love", ("love", "heart", "люб", "сердеч")),
    ("happy", ("happy", "joy", "smile", "радост", "весел", "улыб")),
    ("shy", ("shy", "blush", "смущ", "стесн")),
    ("surprised", ("surpris", "shock", "удив", "шок")),
    ("tired", ("tired", "sleepy", "устал", "сонн")),
)

DEFAULT_EMOTION = "reaction"


def _emotion_word(en: str, tokens: Sequence[str] = ()) -> str:
    """Эмоция кадра английским словом — для пары «категория + эмоция»."""
    haystacks = [str(en or "").lower()] + [str(t or "").lower() for t in tokens or ()]
    for english, hints in EMOTION_WORDS:
        for hint in hints:
            if any(hint in value for value in haystacks):
                return english
    return DEFAULT_EMOTION


#: простая транслитерация ru -> lat для резервного запроса в Giphy/Tenor
_RU_LAT: Dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit_word(word: str) -> str:
    """Русское слово латиницей: «джо» → jo, «наруто» → naruto."""
    value = str(word or "").lower().replace("ё", "yo").replace("э", "e")
    out: List[str] = []
    index = 0
    while index < len(value):
        if value.startswith("дж", index):
            out.append("j")
            index += 2
            continue
        char = value[index]
        out.append(_RU_LAT.get(char, char))
        index += 1
    return "".join(out)


def _latin_source_words(tokens: Sequence[str] = (), raw: str = "") -> List[str]:
    """Значимые слова пользователя для латинских вариантов запроса."""
    if raw:
        return [
            word
            for word in search.tokenize(raw)
            if len(word) > 1
            and word not in search.STOP_WORDS
            and word not in search.STICKER_MARKERS
            and word not in search.MIX_MARKERS
            and word not in search.RANDOM_WORDS
        ]
    return [str(token) for token in tokens or () if str(token or "").strip()]


def latin_variant(tokens: Sequence[str] = (), raw: str = "") -> str:
    """Резервный запрос из слов пользователя латиницей: «джо джо» → jojo.

    Нужен, если AI-понимание подменило название похожим по звучанию именем:
    «Джо джо» → jojo ищется в Giphy/Tenor последним вариантом. ``raw`` —
    исходный текст: в ``tokens`` повторы уже схлопнуты, а «джо джо» важно.
    """
    words = _latin_source_words(tokens, raw)

    parts = [translit_word(word) for word in words]
    parts = [part for part in parts if part]
    merged: List[str] = []
    index = 0
    while index < len(parts):
        word = parts[index]
        # повторяющиеся короткие слова склеиваем: «джо джо» → jojo
        while (
            index + 1 < len(parts)
            and parts[index + 1] == parts[index]
            and len(parts[index]) <= 4
        ):
            word += parts[index + 1]
            index += 1
        merged.append(word)
        index += 1
    return _clean_query(" ".join(merged[:4]))


def query_variants(
    en: str,
    categories: Sequence[str] = (),
    tokens: Sequence[str] = (),
    character: str = "",
    search: str = "",
    latin: str = "",
    queries: Sequence[str] = (),
    extra_latin: Sequence[str] = (),
    translations: Sequence[str] = (),
) -> List[str]:
    """Короткие запросы для Giphy/Tenor по убыванию точности.

    0) ``search`` от AI — короткий мем-запрос («rick and morty»), если он есть;
    1) ``queries`` — 2–4-словные фразы от Gemini по кадру (самые точные первыми,
       но не больше двух до имени персонажа, чтобы имя не вытеснялось);
    2) имя персонажа (``akebi angry``, затем просто ``akebi``), если AI уверен;
    3) остальные фразы ``queries``;
    4) английский запрос, обрезанный до безопасной длины (см. ``_clean_query``);
    5) первые 3–4 значимых слова из него;
    6) транслит слов пользователя (``jojo``) — подстраховка, если AI ошибся;
    7) 1–2 категории от AI + эмоция (``anime angry``, ``anime reaction``).

    Пустые и повторяющиеся варианты выбрасываются: 414 у Giphy — это как раз
    про слишком длинный ``q``.
    """
    variants: List[str] = []

    def add(value: str) -> None:
        cleaned = _clean_query(value)
        if cleaned and cleaned not in variants:
            variants.append(cleaned)

    # короткий мем-запрос от AI ищет лучше дословного перевода фразы
    add(search)

    # короткие фразы Gemini по кадру: именно они дают точную выдачу Giphy
    query_list = [str(item or "") for item in (queries or ())]
    for item in query_list[:2]:
        add(item)

    emotion = _emotion_word(en, tokens)
    name = _clean_query(character)
    if name:
        # персонаж — самый точный ориентир для поиска
        add(f"{name} {emotion}")
        add(name)

    for item in query_list[2:]:
        add(item)

    add(en)

    words = [
        word
        for word in _clean_query(en).split()
        if word.lower().strip(".,!?") not in EN_STOPWORDS
    ]
    if len(words) > 1:
        add(" ".join(words[:4]))

    # автоперевод: после канонических полей AI, но до сырого транслита
    for item in translations or ():
        add(str(item or ""))

    # слова пользователя латиницей — до категорийных фолбэков
    add(latin)
    for item in extra_latin or ():
        add(str(item or ""))

    category_words: List[str] = []
    for key in categories or ():
        word = CATEGORY_EN.get(str(key or "").strip().lower())
        if word and word not in category_words:
            category_words.append(word)

    for word in category_words[:2]:
        add(f"{word} {emotion}")
    for word in category_words[:1]:
        add(word)

    return variants


# --------------------------------------------------------------------------- #
# Отправка сообщений с учётом id (нужно для «Очистить мусор»)
# --------------------------------------------------------------------------- #


def recall_message(state: AppState, chat_id: int, message: Any) -> None:
    """Запоминает id отправленного ботом сообщения."""
    state.remember_message(chat_id, getattr(message, "message_id", None))


async def send_text(
    deps: Deps,
    chat_id: int,
    text: str,
    reply_markup: Optional[Any] = None,
    track: bool = True,
    screen: bool = True,
    parse_mode: Optional[str] = None,
    disable_web_page_preview: Optional[bool] = None,
) -> Any:
    kwargs: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": reply_markup,
        "parse_mode": parse_mode,
    }
    if disable_web_page_preview is not None:
        kwargs["disable_web_page_preview"] = disable_web_page_preview
    message = await deps.bot.send_message(**kwargs)
    if track:
        recall_message(deps.state, chat_id, message)
    if screen and _is_private_chat_id(chat_id):
        deps.state.remember_screen(chat_id, getattr(message, "message_id", None))
    return message


def _screen_path(key: str) -> Optional[Path]:
    rel = SCREEN_IMAGES.get(key)
    if not rel:
        return None
    p = Path(__file__).resolve().parent / rel
    return p if p.exists() else None


async def send_screen(
    deps: Deps,
    chat_id: int,
    key: str,
    text: str,
    reply_markup: Optional[Any] = None,
    parse_mode: Optional[str] = None,
    *,
    track: bool = True,
    screen: bool = True,
) -> Any:
    # Send a section screen with banner image when available.
    photo = _screen_path(key)
    if photo is not None:
        try:
            message = await deps.bot.send_photo(
                chat_id=chat_id,
                photo=FSInputFile(str(photo)),
                caption=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
            if track:
                recall_message(deps.state, chat_id, message)
            if screen and _is_private_chat_id(chat_id):
                deps.state.remember_screen(chat_id, getattr(message, "message_id", None))
            return message
        except Exception as exc:
            log.warning("Screen photo failed for %s: %s", key, safe_text(exc))
    return await send_text(
        deps,
        chat_id,
        text,
        reply_markup,
        parse_mode=parse_mode,
        track=track,
        screen=screen,
    )

def _is_private_chat_id(chat_id: Any) -> bool:
    """Личный чат Telegram: его id положительный (id пользователя)."""
    try:
        return int(chat_id) > 0
    except (TypeError, ValueError):
        return False


async def clear_bot_screens(deps: Deps, chat_id: Any) -> int:
    """Удалить старые служебные экраны бота в личном чате (best-effort).

    В группах/супергруппах ничего не делает. Ошибки Telegram (уже удалено,
    старше 48 ч, нет прав) глотаются на debug-уровне и обработку не ломают.
    """
    if not _is_private_chat_id(chat_id):
        return 0
    message_ids = deps.state.pop_screens(int(chat_id))
    removed = 0
    for message_id in message_ids:
        try:
            await deps.bot.delete_message(chat_id=int(chat_id), message_id=message_id)
            removed += 1
        except Exception as exc:
            log.debug("Экран %s не удалён: %s", message_id, safe_text(exc))
    return removed


def searching_text(kind: str) -> str:
    """Текст статуса по типу поиска."""
    return SEARCHING_STICKER if kind == "sticker" else SEARCHING_GIF


def searching_frame_text(kind: str) -> str:
    """Текст статуса поиска по кадру (что именно ищем)."""
    return SEARCHING_FRAME_STICKER if kind == "sticker" else SEARCHING_FRAME


def vision_ask_text(kind: str) -> str:
    """Что попросить прислать для поиска по кадру."""
    return VISION_ASK_STICKER if kind == "sticker" else VISION_ASK_GIF


# --------------------------------------------------------------------------- #
# Кредиты: списание, возврат, профиль
# --------------------------------------------------------------------------- #


def _username_of(user: Any) -> str:
    return str(getattr(user, "username", "") or "")


async def _bot_username(deps: Deps) -> str:
    """Ник бота без @ (getMe кэшируется aiogram)."""
    try:
        me = await deps.bot.me()
    except Exception as exc:
        log.debug("Не удалось узнать username бота (%s)", safe_text(exc))
        return ""
    return str(getattr(me, "username", "") or "").lstrip("@")


def _strip_bot_mention(text: str, username: str) -> Tuple[str, bool]:
    """Убирает из текста @упоминание бота. -> (очищенный текст, было ли оно)."""
    raw = str(text or "")
    handle = str(username or "").lstrip("@").strip()
    if not handle or "@" not in raw:
        return raw, False
    pattern = re.compile(rf"(?<![\w])@{re.escape(handle)}(?![\w])", re.IGNORECASE)
    if not pattern.search(raw):
        return raw, False
    cleaned = " ".join(pattern.sub(" ", raw).split())
    return cleaned, True


async def _clean_bot_mention(deps: Deps, text: str) -> Tuple[str, bool]:
    """Как ``_strip_bot_mention``, но getMe вызывается только если есть @."""
    raw = str(text or "")
    if "@" not in raw:
        return raw, False
    return _strip_bot_mention(raw, await _bot_username(deps))


def _mention_only(text: str) -> bool:
    """После удаления упоминания не осталось слов (только пробелы/пунктуация)."""
    return not str(text or "").strip(" \t\r\n.,!?;:…—-()[]{}\"'«»")


async def charge_search(
    deps: Deps, chat_id: int, user_id: int, username: str = ""
) -> Optional[bool]:
    """Списать 25 кредитов перед платным поиском.

    Возвращает True — списано, False — владелец (безлимит), None — не хватает
    (сообщение с кнопкой профиля уже отправлено, поиск запускать нельзя).
    """
    store = deps.credits
    await store.grant_trial(user_id)
    if await store.is_unlimited(user_id, username):
        return False
    if not await store.spend(user_id, credits.SEARCH_COST):
        balance = await store.balance(user_id)
        log.info(
            "Кредиты: не хватает user=%d (нужно %d, есть %d)",
            user_id,
            credits.SEARCH_COST,
            balance,
        )
        await send_text(
            deps,
            chat_id,
            NEED_CREDITS.format(
                need=credits.SEARCH_COST,
                balance=balance,
                button=BTN_PROFILE,
            ),
            profile_only_kb(),
        )
        return None
    log.info(
        "Кредиты: -%d user=%d (осталось %d)",
        credits.SEARCH_COST,
        user_id,
        await store.balance(user_id),
    )
    try:
        await deps.growth.record_credits_spent(credits.SEARCH_COST)
    except Exception as exc:
        log.debug("Рост: не учли списание (%s)", safe_text(exc))
    return True


async def refund_search(deps: Deps, user_id: int) -> None:
    """Вернуть 25 кредитов, если поиск не дал пользователю контента."""
    store = deps.credits
    await store.refund(user_id, credits.SEARCH_COST)
    log.info(
        "Кредиты: возврат %d user=%d (осталось %d)",
        credits.SEARCH_COST,
        user_id,
        await store.balance(user_id),
    )
    try:
        await deps.growth.record_credits_spent(-credits.SEARCH_COST)
    except Exception as exc:
        log.debug("Рост: не учли возврат (%s)", safe_text(exc))


def parse_ref_payload(text: Optional[str]) -> Optional[int]:
    """Достать id пригласившего из ``/start ref_<id>`` или ``ref_<id>``."""
    raw = str(text or "").strip()
    if not raw:
        return None
    parts = raw.split()
    payload = ""
    for index, part in enumerate(parts):
        if part.startswith("/start"):
            if "@" in part and index == 0 and len(parts) > 1:
                payload = parts[1]
            elif index + 1 < len(parts):
                payload = parts[index + 1]
            break
        if part.startswith("ref_"):
            payload = part
            break
    if not payload.startswith("ref_"):
        return None
    try:
        inviter = int(payload[4:])
    except (TypeError, ValueError):
        return None
    return inviter if inviter > 0 else None


async def reward_referral(deps: Deps, user_id: int) -> None:
    """Начислить бонусы за приглашённого после его первого платного поиска."""
    try:
        inviter = await deps.growth.pending_referral(user_id)
        if not inviter or inviter == user_id:
            return
        marked = await deps.growth.mark_rewarded(user_id)
        if not marked:
            return
        await deps.credits.add(marked, growth.REF_BONUS_INVITER)
        await deps.credits.add(user_id, growth.REF_BONUS_INVITEE)
        await deps.growth.add_invited(marked, growth.REF_BONUS_INVITER)
        log.info(
            "Реферал: user=%d пригласил=%d (+%d/+%d)",
            user_id,
            marked,
            growth.REF_BONUS_INVITER,
            growth.REF_BONUS_INVITEE,
        )
    except Exception as exc:
        log.warning("Реферал: не начислили (%s)", safe_text(exc))
        return
    try:
        await deps.bot.send_message(chat_id=int(marked), text=REFERRAL_REWARDED)
    except Exception as exc:
        log.debug("Реферал: пригласившему не написали (%s)", safe_text(exc))


async def finish_paid_search(
    deps: Deps, user_id: int, charged: Any, delivered: bool
) -> None:
    """Итог платного поиска: вернуть кредиты при промахе или наградить реферала."""
    if not delivered:
        if charged:
            await refund_search(deps, user_id)
        return
    try:
        await deps.growth.record_search()
    except Exception as exc:
        log.debug("Рост: не учли поиск (%s)", safe_text(exc))
    if charged:
        await reward_referral(deps, user_id)


async def stats_text(deps: Deps) -> str:
    """Текст /stats для владельца."""
    st = await deps.growth.stats()
    active_premium = await deps.premium.active_count()
    return "\n".join(
        [
            "📊 Статистика Рандомчика",
            f"👥 Пользователей: {st.get('users', 0)} (новых сегодня: {st.get('new_today', 0)})",
            f"🔍 Поисков: {st.get('searches_total', 0)} (сегодня: {st.get('searches_today', 0)})",
            f"✨ Активный Premium: {active_premium} (куплено всего: {st.get('premium_total', 0)})",
            f"🪙 Покупок кредитов: {st.get('credits_purchases', 0)}",
            f"⭐ Звёзд всего: {st.get('stars_total', 0)}",
            f"🪙 Кредитов потрачено: {st.get('credits_spent', 0)}, куплено: {st.get('credits_bought', 0)}",
            f"👥 Приглашений всего: {st.get('invited_total', 0)}",
        ]
    )


def parse_credits_payload(payload: str) -> Optional[Tuple[int, int, int]]:
    """Разобрать payload счёта ``credits:<кредиты>:<user_id>``.

    Возвращает ``(кредиты, user_id, звёзды)`` или None, если payload чужой.
    """
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "credits":
        return None
    try:
        amount = int(parts[1])
        user_id = int(parts[2])
    except (TypeError, ValueError):
        return None
    stars = credits.PACKS.get(amount)
    if stars is None:
        return None
    return amount, user_id, stars


def parse_premium_payload(payload: str) -> Optional[Tuple[int, int]]:
    """Разобрать payload счёта ``premium:<дней>:<user_id>``.

    Возвращает ``(дней, user_id)`` или None, если payload чужой/неверный.
    """
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "premium":
        return None
    try:
        days = int(parts[1])
        user_id = int(parts[2])
    except (TypeError, ValueError):
        return None
    if days != premium.PREMIUM_DAYS:
        return None
    return days, user_id


async def has_premium(deps: Deps, user_id: int, username: str = "") -> bool:
    """Владелец (безлимит) или активный Premium."""
    if await deps.credits.is_unlimited(user_id, username):
        return True
    return await deps.premium.is_premium(user_id)


def _format_until(epoch: Optional[int]) -> str:
    """Дата окончания Premium в виде ДД.ММ.ГГГГ."""
    if not epoch:
        return "—"
    try:
        return datetime.fromtimestamp(int(epoch)).strftime("%d.%m.%Y")
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _hours_ceil(seconds: int) -> int:
    return max(1, int(math.ceil(max(0, int(seconds)) / 3600)))


def premium_limit_text(kind: str, reset_in_seconds: int) -> str:
    """Текст экрана, когда у free-пользователя закончился лимит рандома."""
    kind_word = "гифок" if kind == "gif" else "стикеров"
    return PREMIUM_LIMIT_TEXT.format(
        kind=kind_word,
        limit=premium.RANDOM_LIMIT,
        hours=_hours_ceil(reset_in_seconds),
        price=premium.PREMIUM_PRICE_STARS,
    )


def premium_category_text(key: str) -> str:
    """Текст экрана закрытой категории для free-пользователя."""
    return PREMIUM_CATEGORY_TEXT.format(
        title=content.category_title(key),
        price=premium.PREMIUM_PRICE_STARS,
        days=premium.PREMIUM_DAYS,
    )


async def profile_text(
    deps: Deps, user: Any, user_id: int, is_private: bool = True
) -> str:
    """Текст профиля: имя, id, баланс, статус, потрачено/куплено.

    В личном чате владельцу показываем ещё баланс звёзд бота (``⭐ Звёзды
    бота``); остальным и в группах — нет.
    """
    store = deps.credits
    await store.grant_trial(user_id)
    uname = _username_of(user)
    unlimited = await store.is_unlimited(user_id, uname)
    info = await store.user_info(user_id)
    premium_active = False if unlimited else await deps.premium.is_premium(user_id)
    name = str(getattr(user, "first_name", "") or "").strip() or "друг"
    who = f"{name} (@{uname})" if uname else name
    extra: List[str] = []
    if unlimited:
        money = "🪙 Кредиты: ♾ безлимит"
        status = "Статус: ♾ Безлимит"
    else:
        money = f"🪙 Кредиты: {info['balance']}"
        if premium_active:
            until = await deps.premium.premium_until(user_id)
            status = f"Статус: ✨ Premium до {_format_until(until)}"
        else:
            status = "Статус: ✨ Premium: нет"
            if info.get("trial") and not info.get("bought"):
                status += f" · Пробные {credits.TRIAL_CREDITS} кредитов"
            _used_s, left_s, reset_s = await deps.premium.random_status(
                user_id, "sticker"
            )
            _used_g, left_g, reset_g = await deps.premium.random_status(
                user_id, "gif"
            )
            random_line = (
                f"🎲 Рандом: стикеры осталось {left_s}/{premium.RANDOM_LIMIT}, "
                f"гифки осталось {left_g}/{premium.RANDOM_LIMIT}"
            )
            reset_in = max(reset_s, reset_g)
            if reset_in > 0:
                random_line += f" (сброс через {_hours_ceil(reset_in)} ч)"
            extra.append(random_line)
    g_info = await deps.growth.user_info(user_id)
    ref_line = (
        f"👥 Приглашено: {int(g_info.get('invited_count') or 0)} · "
        f"Заработано: {int(g_info.get('earned') or 0)} 🪙"
    )
    lines = [
        PROFILE_HEADER,
        who,
        "🔗 t.me/Random_gifsbot",
        f"ID: {user_id}",
        money,
        status,
        *extra,
        ref_line,
    ]
    if unlimited and is_private:
        # баланс звёзд бота — только владельцу и только в личном чате
        try:
            star = await deps.bot.get_my_star_balance()
            amount = int(getattr(star, "amount", 0) or 0)
        except Exception as exc:
            log.debug("Баланс звёзд бота недоступен: %s", safe_text(exc))
        else:
            lines.append(f"⭐ Звёзды бота: {amount}")
    lines += [
        f"Потрачено: {info['spent']} · Куплено: {info['bought']}",
        "",
        CREDITS_HINT,
    ]
    return "\n".join(lines)


class SearchStatus:
    """Временное сообщение «Ищу…»: удаляется ровно один раз, ошибки глотаем."""

    def __init__(self, deps: "Deps", chat_id: int, message: Any = None) -> None:
        self.deps = deps
        self.chat_id = chat_id
        self.message = message
        self.finished = False

    async def done(self) -> None:
        """Убрать статус (повторный вызов ничего не делает)."""
        if self.finished:
            return
        self.finished = True
        message, self.message = self.message, None
        if message is None:
            return
        try:
            await self.deps.bot.delete_message(
                chat_id=self.chat_id,
                message_id=getattr(message, "message_id", 0),
            )
        except Exception as exc:
            # уже удалено, старше 48 часов, нет прав, сеть — не повод падать
            log.info("Статус поиска не удалился (%s)", safe_text(exc))


@asynccontextmanager
async def searching(deps: "Deps", chat_id: int, text: str):
    """Показывает «Ищу…» и убирает его, когда результат уже отправлен.

    Сообщение не попадает в историю «Очистить мусор»: оно живёт секунды.
    """
    message = None
    try:
        message = await deps.bot.send_message(chat_id=chat_id, text=text)
    except Exception as exc:
        log.info("Статус поиска не отправился (%s)", safe_text(exc))
    status = SearchStatus(deps, chat_id, message)
    try:
        yield status
    finally:
        await status.done()


async def send_animation(
    deps: Deps, chat_id: int, url: str, reply_markup: Optional[Any] = None
) -> None:
    message = await deps.bot.send_animation(
        chat_id=chat_id, animation=url, reply_markup=reply_markup
    )
    recall_message(deps.state, chat_id, message)


async def send_sticker(
    deps: Deps, chat_id: int, file_id: str, reply_markup: Optional[Any] = None
) -> None:
    message = await deps.bot.send_sticker(
        chat_id=chat_id, sticker=file_id, reply_markup=reply_markup
    )
    recall_message(deps.state, chat_id, message)


async def giphy_random_fresh(
    deps: "Deps", tag: Optional[str], exclude: Sequence[str] = (), attempts: int = 3
) -> Optional[str]:
    """Случайная гифка Giphy, по возможности не из недавних."""
    if deps.giphy is None or not deps.giphy.enabled:
        return None
    banned = {str(url) for url in exclude if url}
    candidate: Optional[str] = None
    for _ in range(max(1, attempts)):
        try:
            url = await deps.giphy.random_gif(tag)
        except Exception as exc:
            log.warning("Giphy недоступен (%s)", safe_text(exc))
            return None
        if not url:
            break
        candidate = url
        if url not in banned:
            return url
    return candidate


async def giphy_sticker_fresh(
    deps: "Deps",
    query: str,
    exclude: Sequence[str] = (),
    pages: int = GIPHY_MAX_PAGES,
    start_page: int = 0,
) -> Optional[dict]:
    """Настоящий стикер Giphy по запросу, по возможности не из недавних.

    Перебираем страницы выдачи (не больше ``pages``), чтобы не повторять
    недавние; если всё исчерпано — начинаем историю заново. Любая ошибка ->
    None (вызывающий уходит на паки).
    """
    if deps.giphy is None or not getattr(deps.giphy, "enabled", False) or not query:
        return None
    search = getattr(deps.giphy, "search_stickers", None)
    if not callable(search):
        return None
    banned = {str(url) for url in exclude if url}
    fallback: List[dict] = []
    for offset in GIPHY_OFFSETS[start_page : start_page + max(1, pages)]:
        try:
            items = await search(query, limit=GIPHY_PAGE, offset=offset)
        except Exception as exc:
            log.warning("Giphy (стикеры) недоступен (%s)", safe_text(exc))
            break
        items = [item for item in items or [] if isinstance(item, dict)]
        if not items:
            break
        if not fallback:
            fallback = items
        fresh = [item for item in items if not (_sticker_urls(item) & banned)]
        if fresh:
            return deps.rng.choice(fresh[:GIPHY_TOP_RESULTS])
    if fallback:
        log.info("Giphy: недавние стикеры кончились, начинаю историю заново")
        return deps.rng.choice(fallback[:GIPHY_TOP_RESULTS])
    return None


def _sticker_urls(item: dict) -> set:
    """Все ссылки стикера Giphy — для сравнения с недавними."""
    return {
        str(item.get(key))
        for key in ("webp", "gif", "mp4")
        if item.get(key)
    }


async def send_frame_sticker(
    deps: "Deps", chat_id: int, item: dict, reply_markup: Optional[Any] = None
) -> bool:
    """Giphy-«стикер» отправляем анимацией: mp4, иначе gif.

    Webp из Giphy как стикер не отправляем: у Telegram лимит 512 КБ, а
    анимированный ``giphy.webp`` часто весит ~1 МБ и превращается в документ
    с бейджем «WEBP» вместо стикера. Поэтому сразу идёт анимация.

    Возвращает False, если анимации нет вообще — вызывающий уходит на паки.
    """
    mp4 = str(item.get("mp4") or "")
    gif = str(item.get("gif") or "")
    animation = mp4 or gif
    if not animation:
        log.info("Giphy: у стикера нет mp4/gif — беру локальные паки")
        return False
    await send_animation(deps, chat_id, animation, reply_markup)
    log.info("Стикер Giphy отправлен анимацией: %s", "mp4" if mp4 else "gif")
    return True


def _merge_tokens(
    tokens: Sequence[str], understanding: Optional[Dict[str, Any]] = None
) -> Tuple[str, ...]:
    """Токены запроса + русские теги и английские слова из AI-понимания."""
    merged: List[str] = []
    for token in tokens or ():
        value = str(token or "").strip().lower()
        if value and value not in merged:
            merged.append(value)
    if isinstance(understanding, dict):
        tags = understanding.get("tags") or []
        for tag in tags:
            for token in search.tokenize(str(tag or "")):
                if len(token) > 1 and token not in merged:
                    merged.append(token)
        # английские слова от AI: «rick and morty» находит RickMortyVid...,
        # которых русскими токенами не найти
        extra: List[Any] = [understanding.get("search")]
        for key in ("queries", "tags_en"):
            values = understanding.get(key)
            if isinstance(values, (list, tuple)):
                extra.extend(values)
        extra.append(understanding.get("en"))
        extra.append(understanding.get("character"))
        extra.append(understanding.get("franchise"))
        if isinstance(tags, list):
            extra.extend(tags)
        for item in extra:
            for token in search.tokenize(str(item or "")):
                value_token = token.strip("-").lower()
                if len(value_token) >= 3 and value_token not in merged:
                    merged.append(value_token)
        # английские кандидаты автоперевода — для локального поиска паков
        for item in _translation_values(understanding):
            for token in search.tokenize(str(item or "")):
                value_token = token.strip("-").lower()
                if len(value_token) >= 2 and value_token not in merged:
                    merged.append(value_token)
    return tuple(merged)


def _topic_tokens_from_text(text: str, limit: int = 12) -> List[str]:
    """Значимые слова из сырого текста: без «стикер/гифку/найди/просто»."""
    result: List[str] = []
    for token in search.tokenize(str(text or "")):
        value = token.strip().lower()
        if len(value) < 2:
            continue
        if (
            value in search.STOP_WORDS
            or value in search.STICKER_MARKERS
            or value in search.MIX_MARKERS
            or value in search.RANDOM_WORDS
        ):
            continue
        if value not in result:
            result.append(value)
        if len(result) >= limit:
            break
    return result


def _normalize_understanding(raw: Any) -> Optional[Dict[str, Any]]:
    """Приводит ответ understand к безопасному виду; None — если пусто."""
    if not isinstance(raw, dict):
        return None
    en = str(raw.get("en") or "").strip()
    tags: List[str] = []
    for item in raw.get("tags") or []:
        value = str(item or "").strip()
        if value and value not in tags:
            tags.append(value)
    emoji: List[str] = []
    for item in raw.get("emoji") or []:
        value = str(item or "").strip()
        if value and value not in emoji:
            emoji.append(value)
    categories: List[str] = []
    for item in raw.get("categories") or []:
        value = str(item or "").strip().lower()
        if value in content.CATEGORIES and value not in categories:
            categories.append(value)
    character = str(raw.get("character") or "").strip()
    franchise = str(raw.get("franchise") or "").strip()
    search = str(raw.get("search") or "").strip()
    tags_en: List[str] = []
    for item in raw.get("tags_en") or []:
        value = str(item or "").strip().lower()
        if value and value not in tags_en:
            tags_en.append(value)
    queries: List[str] = []
    for item in raw.get("queries") or []:
        value = str(item or "").strip()[:60]
        if value and value not in queries:
            queries.append(value)
    if (
        not en
        and not tags
        and not emoji
        and not categories
        and not character
        and not franchise
        and not search
        and not tags_en
        and not queries
    ):
        return None
    return {
        "search": search,
        "en": en,
        "character": character,
        "franchise": franchise,
        "tags": tags[:8],
        "tags_en": tags_en[:8],
        "queries": queries[:6],
        "emoji": emoji[:5],
        "categories": categories[:3],
    }


#: предлоги/союзы, которые полезно оставить в описании для AI
_DESCRIPTION_KEEP = frozenset({
    "и", "а", "в", "во", "на", "с", "со", "про", "по", "у", "о", "об",
    "для", "из", "к", "the", "a", "an", "of", "for", "to", "with",
})


def _clean_description(text: str) -> str:
    """Текст описания для AI: без «найди/стикер/пожалуйста», но с предлогами.

    «стикер кот в очках танцует» -> «кот в очках танцует»: так модель лучше
    понимает сцену, чем по набору обрезанных токенов.
    """
    words: List[str] = []
    for token in search.tokenize(text):
        value = token.strip().lower()
        if not value:
            continue
        if value in search.STICKER_MARKERS or value in search.MIX_MARKERS:
            continue
        if value in search.RANDOM_WORDS:
            continue
        if value in search.STOP_WORDS and value not in _DESCRIPTION_KEEP:
            continue
        if len(value) < 2 and value not in _DESCRIPTION_KEEP:
            continue
        words.append(value)
        if len(words) >= 16:
            break
    return " ".join(words)


def _clean_topic_tokens(tokens: Sequence[str]) -> List[str]:
    """Значимые слова запроса (нижний регистр, без служебных/маркеров)."""
    result: List[str] = []
    for token in tokens or ():
        value = content._fold_text(str(token or "").strip())
        if len(value) < 2:
            continue
        if (
            value in search.STOP_WORDS
            or value in search.STICKER_MARKERS
            or value in search.MIX_MARKERS
            or value in search.RANDOM_WORDS
            or value in content.SEARCH_STOP_WORDS
        ):
            continue
        if value not in result:
            result.append(value)
    return result


def _raw_topic_matches(tokens: Sequence[str], raw: str) -> bool:
    """Совпадает ли исходный текст запроса с токенами (без «стикер/найди»).

    Пустой raw считаем совпадением (вызывающий уже передал готовые токены).
    Нужно, чтобы «зебростикер» с raw «кот в очках» не считался явным именем.
    """
    base = _clean_topic_tokens(tokens)
    if not base:
        return False
    raw_text = str(raw or "").strip()
    if not raw_text:
        return True
    raw_tokens = _clean_topic_tokens(_topic_tokens_from_text(raw_text))
    return bool(raw_tokens) and tuple(raw_tokens) == tuple(base)


def _strong_explicit_name_hits(
    tokens: Sequence[str], raw: str = "", limit: int = 80
) -> List[str]:
    """Сильные локальные паки по явному имени/фандому из запроса пользователя.

    Ищем только по исходным токенам пользователя (без AI-расширения), чтобы
    «фнаф» находил FNAF-паки даже без Combot/AI. ``min_score`` отсекает
    случайные одноредактированные совпадения. Для многословного названия
    пробуем «все слова», а если оба слова незнакомы — лучшие частичные
    совпадения (например, «поппи плейтайм»).
    """
    base = _clean_topic_tokens(tokens)
    if not base or not _raw_topic_matches(base, raw):
        return []
    try:
        hits = content.packs_by_name(
            base, limit=limit, require_all=len(base) > 1, min_score=85
        )
        if len(base) > 1:
            # «squid game» / «хеллоу кити» / «дандис ворлд»: слитное название
            # тоже проверяем, чтобы найти паки с составным именем (squidgame).
            joined = "".join(base)
            if len(joined) >= 4:
                joined_hits = content.packs_by_name(
                    [joined], limit=limit, min_score=85
                )
                if joined_hits:
                    # Точные совпадения по всем словам важнее слитных,
                    # слитные лишь дополняют пул (squidgame после squid_game).
                    hits = content._prepend_unique(hits, joined_hits)
        if not hits and len(base) > 1 and len(content.unknown_tokens(base)) == len(base):
            hits = content.packs_by_name(
                base, limit=limit, require_all=False, min_score=100
            )
        return hits
    except Exception:  # noqa: BLE001
        return []


# --------------------------------------------------------------------------- #
# Автоперевод русских запросов и проверка имён по пакам
# --------------------------------------------------------------------------- #

_CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_TRANSLATION_WORD_RE = re.compile(r"[a-z0-9]+")
_STRICT_NAME_STOP_WORDS = frozenset(
    set(content.SEARCH_STOP_WORDS)
    | {
        "of", "the", "and", "a", "an", "to", "in", "on", "for", "with",
        "at", "by", "from", "is", "are", "was", "were", "be", "or", "as", "it",
    }
)


def _translator_available(deps: Deps) -> bool:
    """Есть ли рабочий клиент автоперевода."""
    translator = getattr(deps, "translator", None)
    if translator is None:
        return False
    if getattr(translator, "enabled", True) is False:
        return False
    return callable(getattr(translator, "translate", None))


def _has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(str(text or "")))


def _translation_source(
    tokens: Sequence[str] = (), query: Optional[str] = None, raw: str = ""
) -> str:
    """Текст для переводчика: описание без «найди/стикер/пожалуйста»."""
    text = str(query or "").strip()
    if not text and raw:
        text = _clean_description(str(raw))
    if not text:
        text = " ".join(
            str(token or "").strip() for token in tokens or () if str(token or "").strip()
        )
    return " ".join(text.split())


def _clean_translation_candidate(value: Any) -> str:
    try:
        cleaned = translate.clean_candidate(value)
    except Exception:
        cleaned = " ".join(str(value or "").split()).strip()
    cleaned = " ".join(str(cleaned or "").split()).strip()
    if not cleaned or _has_cyrillic(cleaned):
        return ""
    if not re.search(r"[a-z]", cleaned, re.IGNORECASE):
        return ""
    return cleaned[:120]


def _normalize_translation_candidates(raw: Any) -> List[str]:
    """Приводит ответ переводчика (str/list/dict) к списку латинских фраз."""
    values: List[str] = []
    seen: set = set()

    def add(item: Any) -> None:
        cleaned = _clean_translation_candidate(item)
        if not cleaned:
            return
        key = cleaned.lower()
        if key in seen:
            return
        seen.add(key)
        values.append(cleaned)

    def collect(item: Any, depth: int = 0) -> None:
        if item is None or depth > 3:
            return
        if isinstance(item, str):
            add(item)
            return
        if isinstance(item, dict):
            for key in ("translations", "translation", "text", "translatedText", "en"):
                if key in item:
                    collect(item.get(key), depth + 1)
            return
        try:
            items = list(item)
        except TypeError:
            return
        for sub in items:
            collect(sub, depth + 1)

    collect(raw)
    return values[:6]


def _translation_values(understanding: Any) -> List[str]:
    """Кандидаты перевода из understanding в исходном порядке."""
    if not isinstance(understanding, dict):
        return []
    raw: List[Any] = []
    items = understanding.get("translations")
    if isinstance(items, (list, tuple)):
        raw.extend(items)
    elif isinstance(items, str):
        raw.append(items)
    single = understanding.get("translation")
    if isinstance(single, str) and single:
        raw.insert(0, single)
    return _normalize_translation_candidates(raw)


def _translation_checked(understanding: Any) -> bool:
    return isinstance(understanding, dict) and bool(
        understanding.get("translation_checked")
        or "translations" in understanding
        or "translation" in understanding
    )


def _empty_understanding() -> Dict[str, Any]:
    return {
        "search": "",
        "en": "",
        "character": "",
        "franchise": "",
        "tags": [],
        "tags_en": [],
        "queries": [],
        "emoji": [],
        "categories": [],
    }


def _prioritize_translation_candidates(values: Sequence[str]) -> List[str]:
    """Поднимает первый кандидат, который даёт точные name-паки.

    «холодное сердце»: gapi даёт literal «cold heart» (паков нет), MyMemory —
    «Frozen» (есть frozen_*). Для Giphy/Tenor и имени паков ставим «Frozen»
    первым, чтобы не искать гифки по неверному literal-переводу.
    """
    items = list(values or ())
    if len(items) < 2:
        return items
    for index in range(len(items)):
        if _strict_name_hits_for_text(items[index], limit=1):
            if index:
                return [items[index], *items[:index], *items[index + 1:]]
            return items
    return items


def _merge_translation_into_understanding(
    understanding: Optional[Dict[str, Any]],
    translations: Sequence[str],
    checked: bool = True,
) -> Optional[Dict[str, Any]]:
    """Добавляет перевод в understanding, не затирая канонические поля AI."""
    values = _prioritize_translation_candidates(
        _normalize_translation_candidates(list(translations or ()))
    )
    if understanding is None and not values and not checked:
        return None
    result = dict(understanding) if isinstance(understanding, dict) else _empty_understanding()
    if checked:
        result["translation_checked"] = True
    if values:
        result["translations"] = list(values)
        result["translation"] = values[0]
        existing_en = str(result.get("en") or "").strip()
        had_canonical = bool(
            existing_en
            or str(result.get("search") or "").strip()
            or str(result.get("character") or "").strip()
            or str(result.get("franchise") or "").strip()
            or result.get("queries")
        )
        if not existing_en:
            result["en"] = values[0]
            if not had_canonical:
                existing_queries = result.get("queries")
                queries = (
                    [str(item) for item in existing_queries if str(item or "").strip()]
                    if isinstance(existing_queries, (list, tuple))
                    else []
                )
                for item in values:
                    if item not in queries:
                        queries.append(item)
                result["queries"] = queries
    else:
        result.setdefault("translations", [])
        result.setdefault("translation", "")
    return result


async def _translate_source(deps: Deps, source: str) -> List[str]:
    if not _translator_available(deps):
        return []
    translator = getattr(deps, "translator")
    try:
        result = translator.translate(source)
        if hasattr(result, "__await__"):
            result = await result
    except Exception as exc:  # noqa: BLE001
        log.warning("Автоперевод: ошибка (%s)", safe_text(exc))
        return []
    return _normalize_translation_candidates(result)


def _strict_word_strength(query_word: str, pack: str) -> float:
    try:
        variants = content._needle_variant_weights(query_word)
        if not variants:
            return 0.0
        features = content._pack_match_features(pack)
        best = 0.0
        for candidate, weight in variants:
            needle_features = content._word_match_features(candidate)
            for word_features in features:
                score = content._name_word_score(needle_features, word_features)
                if score:
                    best = max(best, score * weight)
        return best
    except Exception:  # noqa: BLE001
        return 0.0


def _strict_name_hits_for_text(candidate: str, limit: int = 120) -> List[str]:
    """Проверенные name-паки по английскому названию (без ложных совпадений).

    Для фразы требуем совпадения всех значимых слов с силой >= 85, плюс
    проверяем слитное написание (starwars / gameofthrones / squidgame).
    """
    try:
        folded = content._fold_text(str(candidate or ""))
        words = _TRANSLATION_WORD_RE.findall(folded)
        compact = "".join(words)
        significant = [
            word
            for word in words
            if len(word) >= 2
            and word not in _STRICT_NAME_STOP_WORDS
            and word not in content.COMMON_NAME_WORDS
        ]
        if not significant:
            significant = [word for word in words if len(word) >= 2]
        if not significant:
            return []
        hits: List[str] = []
        if len(significant) >= 2:
            raw_hits = content.packs_by_name(
                significant, limit=limit * 2, require_all=True, min_score=85
            )
            for pack in raw_hits:
                if all(
                    _strict_word_strength(word, pack) >= 85
                    for word in significant
                ):
                    if pack not in hits:
                        hits.append(pack)
        needles: List[str] = []
        if len(significant) == 1:
            needles.append(significant[0])
        if len(significant) >= 2 and 4 <= len(compact) <= 40:
            needles.append(compact)
        for needle in needles:
            for pack in content.packs_by_name([needle], limit=limit, min_score=85):
                if pack not in hits:
                    hits.append(pack)
        return hits[:limit]
    except Exception:  # noqa: BLE001
        return []


def _strict_name_hits_from_values(
    values: Sequence[Any], limit: int = MATCHED_PACK_LIMIT
) -> List[str]:
    """Хиты строгого matcher'а по первому кандидату, который что-то нашёл.

    Так альтернативный перевод-шум («Artist» у MyMemory) не подмешивает
    чужие паки, если основной канонический вариант уже дал точные паки;
    при этом «холодное сердце» (cold heart → [], Frozen → frozen_*) и
    «пять ночей с фредди» продолжают перебирать альтернативы до первого хита.
    """
    for value in values or ():
        text = str(value or "").strip()
        if not text:
            continue
        hits = _strict_name_hits_for_text(text, limit=limit)
        if hits:
            return hits[:limit]
    return []


def _canonical_local_strict_hits(base: Sequence[str]) -> List[str]:
    try:
        variants = content.latin_search_variants(list(base or ()))
    except Exception:  # noqa: BLE001
        return []
    hits: List[str] = []
    for candidate in variants[:4]:
        for pack in _strict_name_hits_for_text(str(candidate), limit=20):
            if pack not in hits:
                hits.append(pack)
    return hits


#: Слова вроде «игра», чьи эмодзи 🎮/🕹 сами по себе не делают запрос
#: описанием: «игра престолов» — это имя фандома, а не сцена.
_DESCRIPTION_IGNORE_EMOJI_TOKENS = frozenset(
    {
        "игра", "игры", "игру", "игре", "игрой", "играть", "играю",
        "играет", "играем", "играете", "играют", "поиграть", "поиграем",
        "гейм", "геймплей", "game", "games", "play", "playing",
    }
)


def _description_emoji_tokens(base: Sequence[str]) -> List[str]:
    """Токены для эмодзи-подсказки; «игра» не красит имя фандома в описание."""
    tokens = [str(token or "").strip() for token in base or () if str(token or "").strip()]
    filtered = [
        token
        for token in tokens
        if token.lower() not in _DESCRIPTION_IGNORE_EMOJI_TOKENS
    ]
    return filtered if filtered else tokens


def _is_description_query_tokens(base: Sequence[str]) -> bool:
    if not base:
        return False
    tokens = _description_emoji_tokens(base)
    try:
        if content.emoji_for_tokens(tokens):
            return True
        if content.ordered_emoji_for_tokens(tokens):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _reliable_local_name(base: Sequence[str], source: str) -> bool:
    """Известный локальный алиас/фандом, которому перевод не обязателен."""
    if not base:
        return False
    expanded = list(content._apply_query_phrases(list(base)) or [])
    changed = bool(expanded) and expanded != list(base)
    source_words = [word for word in search.tokenize(str(source or "")) if word]
    if not changed:
        if len(base) != 1 or len(source_words) > 1:
            return False
    target = expanded if changed else list(base)
    variants = content.latin_search_variants(target)
    if not variants and changed:
        variants = content.latin_search_variants(list(base))
    for candidate in variants[:3]:
        if _strict_name_hits_for_text(str(candidate), limit=5):
            return True
    return False


def _should_auto_translate(deps: Deps, tokens: Sequence[str], source: str) -> bool:
    if not _translator_available(deps):
        return False
    text = str(source or "").strip()
    if not text or not _has_cyrillic(text):
        return False
    base = _clean_topic_tokens(tokens or ())
    if not base:
        base = _clean_topic_tokens(_topic_tokens_from_text(text))
    if not base:
        return False
    # простая известная категория («котики», «собаки») не требует перевода
    if (
        len(base) == 1
        and not content.unknown_tokens(base)
        and content.categories_for_tokens(base)
    ):
        return False
    if _reliable_local_name(base, text):
        return False
    return True


async def _ensure_translation(
    deps: Deps,
    tokens: Sequence[str],
    understanding: Optional[Dict[str, Any]] = None,
    query: Optional[str] = None,
    raw: str = "",
) -> Optional[Dict[str, Any]]:
    """Достаёт перевод (если ещё не пробовали) и кладёт его в understanding."""
    if _translation_checked(understanding):
        return understanding
    source = _translation_source(tokens, query=query, raw=raw)
    if not _should_auto_translate(deps, tokens, source):
        return understanding
    translations = await _translate_source(deps, source)
    if translations:
        log.info("Автоперевод: %r → %s", source[:80], translations[:3])
    return _merge_translation_into_understanding(understanding, translations, True)


def _ai_name_values(understanding: Any) -> List[str]:
    values: List[str] = []
    if not isinstance(understanding, dict):
        return values
    for key in ("search", "en", "character", "franchise"):
        value = str(understanding.get(key) or "").strip()
        if value and value not in values:
            values.append(value)
    for key in ("queries", "tags_en"):
        items = understanding.get(key)
        if isinstance(items, (list, tuple)):
            for item in items:
                value = str(item or "").strip()
                if value and value not in values:
                    values.append(value)
    return values


def _matching_name_hits(
    tokens: Sequence[str],
    understanding: Optional[Dict[str, Any]],
    raw: str = "",
    require_strict_local: bool = False,
) -> List[str]:
    """Проверенные name-паки по переводу/AI, иначе — по локальному имени."""
    base = _clean_topic_tokens(tokens or ())
    if not base:
        return []
    search_original = (
        getattr(content, "_ORIGINAL_SEARCH_PACKS", None) is content.search_packs
    )
    description_like = _is_description_query_tokens(base)
    if search_original:
        translations = _translation_values(understanding)
        if translations and not description_like:
            return _strict_name_hits_from_values(translations)
        if require_strict_local and not description_like:
            ai_values = _ai_name_values(understanding)
            if ai_values:
                ai_hits = _strict_name_hits_from_values(ai_values)
                if ai_hits:
                    return ai_hits
    local_hits = _strong_explicit_name_hits(list(base), raw or "")
    if (
        local_hits
        and search_original
        and require_strict_local
        and not description_like
        and not _canonical_local_strict_hits(base)
    ):
        return []
    return local_hits


async def maybe_understand(
    deps: Deps,
    tokens: Sequence[str],
    query: Optional[str] = None,
    repeat: Optional[str] = None,
    raw: str = "",
) -> Optional[Dict[str, Any]]:
    """AI-понимание текста запроса + автоперевод RU→EN (параллельно)."""
    token_list = [t for t in tokens or () if t]
    raw_text = str(query or "").strip()
    if not raw_text and raw:
        # Чистим описание от «найди/стикер», но сохраняем предлоги и все
        # смысловые слова, а не только схлопнутые токены поиска.
        raw_text = _clean_description(raw)
    topic_tokens = [t for t in search.tokenize(raw_text) if t] or token_list
    text = raw_text or " ".join(token_list)
    if not text or repeat == "frame":
        return None

    translate_needed = _should_auto_translate(deps, token_list, text)
    understand = None
    if vision_enabled(deps):
        candidate = getattr(deps.vision, "understand", None)
        if callable(candidate):
            understand = candidate
    ai_needed = False
    if understand is not None:
        # Описание из 2+ значимых слов (даже если каждое слово локально
        # известно) — это сцена/деталь, а не просто тема: пусть AI
        # нормализует её в английские queries/теги/эмодзи.
        descriptive = len(token_list) >= 2 or len(topic_tokens) >= 2
        # Явное имя/фандом («фнаф», «поppy playtime») с сильным локальным
        # совпадением не гоняем через медленный AI: он не должен задерживать
        # или запрещать точный name-пак.
        explicit_hits = (
            _strong_explicit_name_hits(token_list, text) if token_list else []
        )
        skip_ai = False
        if explicit_hits:
            base_clean = _clean_topic_tokens(token_list)
            reliable_local = bool(base_clean) and _reliable_local_name(
                base_clean, text
            )
            # Пропускаем AI только для проверенного локального имени:
            # ложные совпадения («звёздные войны» → SuperStar) и длинные
            # фразы, случайно совпавшие с названиями паков каталога
            # («Рики от этого не отказываются»), не должны глушить AI.
            if reliable_local or _canonical_local_strict_hits(base_clean):
                skip_ai = True
        if skip_ai:
            log.info(
                "AI-понимание текста: пропущено, сильное локальное имя %r → %d паков",
                text,
                len(explicit_hits),
            )
        elif descriptive:
            ai_needed = True
        else:
            # Для описательных запросов результат локального поиска ниже не
            # используется — не тратим время на его построение до решения об AI.
            local_packs = content.search_packs(token_list)
            unknown = content.unknown_tokens(token_list)
            if local_packs and not unknown:
                pass
            else:
                ai_needed = True

    if not translate_needed and not ai_needed:
        return None

    async def safe_understand() -> Any:
        assert understand is not None
        try:
            return await understand(text)
        except Exception as exc:  # noqa: BLE001
            log.warning("AI-понимание текста: ошибка (%s)", type(exc).__name__)
            return None

    translations: List[str] = []
    raw_ai: Any = None
    if translate_needed and ai_needed:
        translations, raw_ai = await asyncio.gather(
            _translate_source(deps, text), safe_understand()
        )
    elif translate_needed:
        translations = await _translate_source(deps, text)
    else:
        raw_ai = await safe_understand()

    result = _normalize_understanding(raw_ai)
    if result is not None:
        log.info(
            "AI-понимание текста: категории=%s, теги=%d, эмодзи=%d, en=%s q=%r",
            result["categories"], len(result["tags"]), len(result["emoji"]),
            bool(result["en"]), text,
        )
    if translate_needed:
        if translations:
            log.info("Автоперевод: %r → %s", text[:80], translations[:3])
        result = _merge_translation_into_understanding(result, translations, True)
    return result

def local_exact_match(tokens: Sequence[str]) -> bool:
    """Точное локальное совпадение: все слова темы известны и есть категория."""
    token_list = [str(token) for token in tokens or () if token]
    if not token_list:
        return False
    if content.unknown_tokens(token_list):
        return False
    return bool(content.categories_for_tokens(token_list))


def _giphy_limited(deps: Deps) -> bool:
    """Giphy упёрся в лимит запросов (429) и пока в кулдауне?"""
    giphy = deps.giphy
    return bool(giphy is not None and getattr(giphy, "rate_limited", False))


def _fallback_text(deps: Deps) -> str:
    """Честное примечание: лимит Giphy или просто «ничего не нашлось»."""
    return GIPHY_LIMIT if _giphy_limited(deps) else GIPHY_FALLBACK


def giphy_fallback_notice(
    tokens: Sequence[str], limited: bool = False
) -> Optional[str]:
    """Честное примечание, когда источники ничего не дали, а совпадение не точное."""
    if local_exact_match(tokens):
        return None
    close = content.close_category(tokens)
    if not close:
        return None
    text = GIPHY_LIMIT if limited else GIPHY_FALLBACK
    return text.format(title=content.category_title(close))


async def tenor_search_fresh(
    deps: Deps,
    queries: Sequence[str],
    exclude: Sequence[str] = (),
    limit: int = TENOR_LIMIT,
    strict: bool = False,
) -> Optional[dict]:
    """Гифка из Tenor (без ключа), по возможности не из недавних.

    ``strict`` — берём только если первый результат Tenor совпал со словом
    запроса в slug (``strong_match``): тогда это точно тот мем, что искали.
    """
    tenor = getattr(deps, "tenor", None)
    if tenor is None or not getattr(tenor, "enabled", False):
        return None
    banned = {str(url) for url in exclude if url}
    for query in queries or ():
        if not query:
            continue
        try:
            items = await tenor.search(query, limit=limit)
        except Exception as exc:
            log.info("Tenor: поиск не удался (%s)", safe_text(exc))
            continue
        fresh = [
            item
            for item in items or []
            if isinstance(item, dict)
            and item.get("gif")
            and str(item["gif"]) not in banned
        ]
        if not fresh:
            continue
        if strict:
            words = strict_match_words(query)
            strong = [item for item in fresh if strong_match(item, words)]
            if strong:
                log.info(
                    "Tenor: точное совпадение %r (slug=%s)",
                    strong[0].get("gif"),
                    strong[0].get("slug"),
                )
                return strong[0]
            continue  # нет точного совпадения — пусть решает Giphy
        # Нестрогий резерв: берём из верхушки выдачи Tenor (там самые
        # релевантные карточки), а точные совпадения — в первую очередь.
        words = strict_match_words(query)
        strong = [item for item in fresh if strong_match(item, words)]
        pool = strong[:TENOR_TOP_RESULTS] if strong else fresh[:TENOR_TOP_RESULTS]
        log.info("Tenor: %d свежих гифок по запросу %r", len(fresh), query)
        return deps.rng.choice(pool)
    return None


async def resolve_gif(
    deps: Deps,
    user_id: int,
    tokens: Tuple[str, ...] = (),
    query: Optional[str] = None,
    understanding: Optional[Dict[str, Any]] = None,
    more: bool = False,
    raw: str = "",
) -> Tuple[str, Optional[str]]:
    """(url гифки, примечание): Giphy -> Tenor -> локальная база.

    ``more`` — нажали «Ещё»: ту же тему ищем со следующей страницы выдачи.
    """
    state = deps.state
    category = state.selected_category(user_id)
    if category == content.NSFW_ANIME_CATEGORY:
        # opt-in 18+ раздел — только стикеры; гифки остаются обычным аниме
        category = "anime"
    recent = state.recent_gif_list(user_id)
    giphy_enabled = bool(deps.giphy is not None and deps.giphy.enabled)
    if not _translation_checked(understanding):
        understanding = await _ensure_translation(
            deps, tokens, understanding, query=query, raw=raw
        )
    effective = _merge_tokens(tokens, understanding)
    translations = _translation_values(understanding)
    ai_en = ""
    if isinstance(understanding, dict):
        ai_en = str(understanding.get("en") or "").strip()
    has_topic = bool(effective) or bool(query)

    if has_topic:
        # Канонические латинские варианты фандома/имени: «мисайд» → miside,
        # «пять ночей с фредди» → fnaf, «хагги вагги» → huggywuggy. Сырой
        # транслит (misayd) остаётся запасным, но не тратит первый запрос.
        raw_latin_words = _latin_source_words(tokens, raw)
        canonical_latins = content.latin_search_variants(raw_latin_words)
        naive_latin = latin_variant(tokens, raw)
        latin_terms: List[str] = []
        for candidate in [*canonical_latins, naive_latin]:
            cleaned = str(candidate or "").strip()
            if len(cleaned) >= 2 and cleaned not in latin_terms:
                latin_terms.append(cleaned)
        latin = latin_terms[0] if latin_terms else ""
        extra_latin = latin_terms[1:]

        fallback_gq = content.giphy_query_for_tokens(effective)
        base_tokens_clean = _clean_topic_tokens(tokens or ())
        expanded_tokens = content._apply_query_phrases(base_tokens_clean)
        explicit_name_alias = any(
            word in content.QUERY_ALIASES for word in expanded_tokens
        )
        if (
            not (query or "").strip()
            and not ai_en
            and not translations
            and latin
            and (
                explicit_name_alias
                or expanded_tokens != base_tokens_clean
                or not content.categories_for_tokens(effective)
            )
        ):
            # Без AI явное имя/фандом («мисайд», «фнаф», «пять ночей с
            # фредди») ищем сразу каноническим латинским именем: русское слово
            # Giphy/Tenor не знают, а случайная категория вроде sleep/time
            # (из «ночей»/«время») даст чужую гифку. Обычные темы («котики»,
            # «аниме») по-прежнему идут через английскую категорию.
            gq = latin
        else:
            gq = (
                (query or "").strip()
                or ai_en
                or (translations[0] if translations else "")
                or fallback_gq
            )

        ai_categories: List[str] = []
        ai_character = ""
        ai_search = ""
        ai_queries: List[str] = []
        if isinstance(understanding, dict):
            ai_categories = [
                str(item or "").strip().lower()
                for item in understanding.get("categories") or []
            ]
            ai_character = str(understanding.get("character") or "").strip()
            ai_search = str(understanding.get("search") or "").strip()
            raw_queries = understanding.get("queries") or []
            if isinstance(raw_queries, (list, tuple)):
                ai_queries = [
                    str(item or "").strip()
                    for item in raw_queries
                    if str(item or "").strip()
                ]
        # вариантов немного: квота Giphy крошечная, транслит вытесняет хвост
        all_variants = query_variants(
            gq, ai_categories, effective, ai_character, ai_search, latin,
            queries=ai_queries,
            extra_latin=extra_latin,
            translations=translations,
        )
        # Варианты уже упорядочены: сначала AI-запрос (search/en), потом
        # персонаж, транслит и категории. Исходный русский текст не ставим
        # вперёд — Giphy/Tenor по нему не ищут, а квота тратится.
        variants = all_variants[:GIPHY_MAX_VARIANTS]
        if latin and latin in all_variants and latin not in variants:
            variants = variants[: GIPHY_MAX_VARIANTS - 1] + [latin]
        if ai_search:
            log.info("Поиск: AI-запрос %r (было %r)", ai_search, gq)
        if latin in variants and variants[0] != latin:
            log.info("Поиск: транслит-вариант %r", latin)

        # 1) Tenor с точным совпадением по slug: бесплатно и точно по теме
        #    (strong_match требует ВСЕ значимые слова, иначе уходим в Giphy)
        strict_item = await tenor_search_fresh(deps, variants, recent, strict=True)
        if strict_item:
            return str(strict_item["gif"]), None

        # 2) Giphy - основной внешний поиск (несколько вариантов).
        # На «Ещё» тоже идём с первой страницы: недавние гифки уже отсеяны
        # через recent, поэтому свежие результаты остаются максимально
        # релевантными, а не уезжают сразу на вторую страницу выдачи.
        if giphy_enabled:
            for variant in variants:
                url = await giphy_search_fresh(
                    deps,
                    variant,
                    recent,
                    pages=GIPHY_MAX_PAGES,
                    start_page=0,
                )
                if url:
                    return url, None
            log.info(
                "Giphy не дал результатов для %s - пробую Tenor без строгого "
                "совпадения",
                variants or [gq],
            )

        # 3) Tenor как понятный текстовый резерв (пробуем и англ., и исходный текст)
        tenor_queries = list(dict.fromkeys([*variants, gq, (query or "").strip(), raw.strip()]))
        tenor_item = await tenor_search_fresh(deps, tenor_queries, recent)
        if tenor_item:
            log.info(
                "Tenor: найден %r (slug=%s)",
                tenor_item.get("gif"),
                tenor_item.get("slug"),
            )
            return str(tenor_item["gif"]), None

        url = content.pick_gif_for(effective, deps.rng, recent) if effective else None
        if url:
            if giphy_enabled or deps.tenor is not None:
                # ни один источник не дал — не выдаём близкую тему за найденное
                notice = giphy_fallback_notice(effective, _giphy_limited(deps))
                if notice:
                    return url, notice
            return url, None
        if not effective:
            # была только английская тема, локально искать нечего
            notice = None
            if (giphy_enabled or deps.tenor is not None) and category:
                notice = _fallback_text(deps).format(
                    title=content.category_title(category)
                )
            return content.pick_gif(category, None, deps.rng, recent), notice

        notice = NOT_FOUND_WITH_KEY_HINT if giphy_enabled else NOT_FOUND
        return content.pick_gif(category, None, deps.rng, recent), notice

    if giphy_enabled:
        url = await giphy_random_fresh(deps, content.giphy_tag(category), recent)
        if url:
            return url, None

    # темы нет (просто «гифку»): Tenor ищем по названию категории
    if category:
        tenor_item = await tenor_search_fresh(
            deps, [content.category_title(category)], recent
        )
        if tenor_item:
            return str(tenor_item["gif"]), None

    return content.pick_gif(category, None, deps.rng, recent), None


def _sticker_image_mime(data: bytes) -> Optional[str]:
    """MIME статичной картинки стикера (webp/png/jpg/gif); иначе None.

    Анимированные .tgs (gzip) и .webm — не картинки, AI их не покажешь.
    """
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    return None


def _http_session(deps: "Deps") -> Optional[aiohttp.ClientSession]:
    """Общая aiohttp-сессия для внешних запросов (Combot и т.д.)."""
    for client in (deps.vision, deps.tenor, deps.giphy):
        session = getattr(client, "session", None)
        if isinstance(session, aiohttp.ClientSession) and not session.closed:
            return session
    return None


#: общие слова, бесполезные как самостоятельный запрос к Combot
_LIVE_QUERY_SKIP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "you", "your",
    "are", "was", "game", "games", "world", "worlds", "amazing", "adventure",
    "adventures", "show", "series", "cartoon", "cartoons", "character",
    "characters", "cute", "official", "channel", "pack", "packs", "sticker",
    "stickers", "fan", "fans", "community", "meme", "memes", "roblox",
    "anime", "video", "videos", "movie", "movies", "story", "stories",
    "funny", "love", "my", "sanrio",
})


def _is_latin_term(value: str) -> bool:
    return bool(value) and not any("а" <= ch <= "я" for ch in value.lower())


def _live_query_candidates(
    tokens: Sequence[str],
    understanding: Optional[Dict[str, Any]],
    raw_topic: str,
) -> List[str]:
    """Короткие запросы для Combot: сначала английские имена/алиасы.

    Combot хорошо ищет по одному слову («jojo», «gumball», «squid») и по
    слитному имени («hellokitty»), но плохо по длинной фразе
    («jojo bizarre adventure» → паки про приключения). Поэтому порядок:
    слитные алиасы, латинские слова/алиасы запроса, английские слова от AI,
    русские варианты, фразы AI — в конце.
    """
    latin_terms: List[str] = []
    cyr_terms: List[str] = []

    def add(bucket: List[str], term: str) -> None:
        cleaned = " ".join(str(term or "").split()).strip().lower()
        if len(cleaned) < 3 or cleaned in _LIVE_QUERY_SKIP:
            return
        if cleaned not in bucket:
            bucket.append(cleaned)

    raw_words = [w for w in search.tokenize(raw_topic or "") if len(w) >= 2]
    if not raw_words:
        raw_words = [str(t) for t in tokens or () if str(t or "").strip()]
    joined_pieces: List[str] = []
    for word in raw_words[:4]:
        folded = content._fold_text(word)
        aliases = [
            str(a).strip().lower()
            for a in content.QUERY_ALIASES.get(folded, ())
            if str(a or "").strip()
        ]
        translit = content._ru_to_latin(word)
        for candidate in [*aliases, folded, translit]:
            if not candidate or candidate in _LIVE_QUERY_SKIP:
                continue
            if _is_latin_term(candidate):
                add(latin_terms, candidate)
            else:
                add(cyr_terms, candidate)
        # Для слитного имени берём только явный алиас или уже латинское слово
        # (не выдуманный транслит): hello+kitty → hellokitty, squid+game →
        # squidgame, dandy+world → dandyworld.
        piece = ""
        for candidate in [*aliases, folded if _is_latin_term(folded) else ""]:
            if candidate and _is_latin_term(candidate) and len(candidate) >= 2:
                piece = candidate
                break
        if piece:
            joined_pieces.append(piece)
    joined_terms: List[str] = []
    if len(joined_pieces) >= 2 and len(joined_pieces) == len(raw_words):
        joined = "".join(joined_pieces)
        if 3 <= len(joined) <= 32:
            joined_terms.append(joined)

    ai_words_latin: List[str] = []
    ai_words_other: List[str] = []
    phrases: List[str] = []
    if isinstance(understanding, dict):
        texts: List[str] = []
        for key in ("character", "search", "en", "franchise"):
            value = str(understanding.get(key) or "").strip()
            if value:
                texts.append(value)
        for q in (understanding.get("queries") or [])[:4]:
            value = str(q or "").strip()
            if value:
                texts.append(value)
        for text in texts:
            words = [
                w
                for w in search.tokenize(text)
                if len(w) >= 3
                and w not in _LIVE_QUERY_SKIP
                and w not in content.SEARCH_STOP_WORDS
            ]
            for w in words:
                bucket = ai_words_latin if _is_latin_term(w) else ai_words_other
                if w not in bucket:
                    bucket.append(w)
            if 2 <= len(words) <= 4:
                phrase = " ".join(words)
                if phrase not in phrases:
                    phrases.append(phrase)

    ordered: List[str] = []
    for term in (
        *joined_terms,
        *latin_terms,
        *ai_words_latin,
        *cyr_terms,
        *ai_words_other,
        *phrases,
    ):
        if term and term not in ordered:
            ordered.append(term)
    return ordered[:8]


def _rank_live_packs(
    live_packs: Sequence[str], queries: Sequence[str]
) -> List[str]:
    """Паки, чьё имя совпадает с запросом, — вперёд (порядок Combot как tie-break)."""
    if not live_packs:
        return []
    terms: List[str] = []
    for query in queries or ():
        for word in search.tokenize(str(query or "")):
            value = content._fold_text(word)
            if (
                len(value) >= 3
                and value not in _LIVE_QUERY_SKIP
                and value not in terms
            ):
                terms.append(value)
    if not terms:
        return list(live_packs)
    scored: List[Tuple[float, int, str]] = []
    for index, pack in enumerate(live_packs):
        lower = content._fold_text(str(pack or ""))
        compact = lower.replace("_", "")
        score = 0.0
        for term in terms:
            if term in lower or term in compact:
                score += 2.0 if compact.startswith(term) else 1.0
        scored.append((-score, index, pack))
    scored.sort()
    return [pack for _score, _index, pack in scored]


async def combot_recall(
    deps: "Deps", queries: Sequence[str], limit: int = 10
) -> List[str]:
    """Живой поиск стикер-паков на Combot (вне локальной базы)."""
    session = _http_session(deps)
    if session is None or not queries:
        return []
    try:
        return await combot.search_packs(session, queries, limit=limit)
    except Exception as exc:  # noqa: BLE001
        log.debug("Combot: ошибка поиска (%s)", type(exc).__name__)
        return []


async def _vision_sticker_candidates(
    deps: "Deps",
    packs: Sequence[str],
    exclude: Sequence[str],
    emojis: Sequence[str],
    limit: int = VISION_STICKER_CANDIDATES,
    priority_packs: Sequence[str] = (),
) -> List[Tuple[str, str]]:
    """Кандидаты-стикеры [(file_id, pack), ...] из паков для проверки AI.

    Качает не картинки, а только списки стикеров паков (с постоянным кэшем
    ``StickerIndex``). Из приоритетных паков (точное имя игры/фандома) берём
    несколько стикеров, а не один: иначе AI часто не видит нужную картинку и
    выбирает случайный стикер из правильного пака либо ошибается с паком.
    """
    if limit <= 0:
        return []
    rng = deps.rng
    fetch = pack_fetch(deps)
    banned = {str(item) for item in exclude if item}
    wanted_emojis = [
        content.normalize_emoji(item) for item in emojis or () if item
    ]
    wanted_emojis = [item for item in dict.fromkeys(wanted_emojis) if item]
    # Редкие детали (очки, маска, микрофон) важнее частых эмодзи: в паке
    # про котов стикер с 🕶 скорее всего и есть «кот в очках».
    emoji_rank = {
        emoji: pos
        for pos, emoji in enumerate(
            sorted(
                wanted_emojis,
                key=lambda item: (
                    content.emoji_frequency(item),
                    -wanted_emojis.index(item),
                ),
            )
        )
    }

    priority = {str(pack) for pack in priority_packs if pack}
    pools: List[Tuple[str, List[str]]] = []
    seen_packs: set = set()
    for pack in packs:
        if len(pools) >= limit and priority <= seen_packs:
            break
        seen_packs.add(pack)
        entries = await deps.stickers.entries(pack, fetch) or []
        fresh = [
            (file_id, emoji)
            for file_id, emoji in entries
            if file_id and file_id not in banned
        ]
        if not fresh:
            continue
        matching = [
            (emoji_rank[content.normalize_emoji(emoji)], index, file_id)
            for index, (file_id, emoji) in enumerate(fresh)
            if emoji and content.normalize_emoji(emoji) in emoji_rank
        ]
        if matching:
            matching.sort(key=lambda item: (item[0], item[1]))
            matched_ids = [file_id for _rank, _index, file_id in matching]
            matched_set = set(matched_ids)
            # После совпавших по эмодзи показываем соседние стикеры пака:
            # у приоритетного пака («Ещё» из того же набора) подходящая
            # картинка часто стоит рядом с найденной, а не в начале набора.
            anchor = matching[0][1]
            rest = [
                (index, file_id)
                for index, (file_id, _emoji) in enumerate(fresh)
                if file_id not in matched_set
            ]
            rest.sort(key=lambda item: (abs(item[0] - anchor), item[0]))
            pool = [*matched_ids, *(file_id for _index, file_id in rest)]
        else:
            pool = [file_id for file_id, _emoji in fresh]
            if pack not in priority:
                rng.shuffle(pool)
        pool = list(dict.fromkeys(pool))
        if pool:
            pools.append((pack, pool))
    if not pools:
        return []

    # приоритетные паки — первыми, чтобы их стикеры точно попали в проверку
    pools.sort(key=lambda pair: 0 if pair[0] in priority else 1)

    seen: set = set()
    candidates: List[Tuple[str, str]] = []

    def take(pack: str, pool: Sequence[str], count: int) -> None:
        taken = 0
        for file_id in pool:
            if len(candidates) >= limit or taken >= count:
                return
            if file_id in seen:
                continue
            seen.add(file_id)
            candidates.append((file_id, pack))
            taken += 1

    # 1) приоритетные паки: если их несколько, берём по 2 стикера, чтобы
    #    осталось место для широкого обзора других паков (иначе 3 пака
    #    занимают все 12 кандидатов, и удачный стикер из 4-го пака не виден).
    deep_per_pack = max(2, min(4, limit // 2)) if len(priority) <= 1 else 2
    for pack, pool in pools:
        if pack in priority:
            take(pack, pool, deep_per_pack)
    # 2) по одному стикеру из остальных паков — шире охват библиотеки
    for pack, pool in pools:
        if pack not in priority:
            take(pack, pool, 1)
    # 3) добираем остаток из любых паков
    for pack, pool in pools:
        if len(candidates) >= limit:
            break
        take(pack, pool, limit)
    return candidates


async def _download_vision_batch(
    deps: "Deps", batch: Sequence[Tuple[str, str]]
) -> Tuple[List[Tuple[bytes, str]], List[Tuple[str, str]]]:
    """Скачивает статичные картинки партии стикеров для AI."""
    images: List[Tuple[bytes, str]] = []
    meta: List[Tuple[str, str]] = []
    for file_id, pack in batch:
        try:
            download_id = deps.stickers.preview_id(pack, file_id)
            data = await download_bytes(deps, download_id)
        except Exception as exc:
            log.debug("Стикер для AI не скачан (%s)", safe_text(exc))
            data = None
        if not data:
            continue
        mime = _sticker_image_mime(data)
        if not mime:
            continue  # анимированный .tgs/.webm — AI не покажешь
        images.append((data, mime))
        meta.append((file_id, pack))
    return images, meta


def _remember_sticker_label(
    deps: "Deps", file_id: str, pack: str, text: str
) -> None:
    """Сохраняет AI-проверенную метку содержимого стикера в контент-индекс."""
    index = getattr(deps, "content_index", None)
    if index is None or not file_id or not text:
        return
    emoji = ""
    try:
        for entry in deps.stickers.raw.get(pack) or ():
            if entry and str(entry[0]) == str(file_id):
                emoji = str(entry[1]) if len(entry) > 1 else ""
                break
    except Exception:
        emoji = ""
    try:
        index.remember_label(file_id, pack, emoji, text)
    except Exception as exc:  # noqa: BLE001
        log.debug("Метка стикера не сохранена (%s)", type(exc).__name__)


async def vision_pick_sticker(
    deps: "Deps",
    query: str,
    packs: Sequence[str],
    exclude: Sequence[str] = (),
    emojis: Sequence[str] = (),
    priority_packs: Sequence[str] = (),
    checked_out: Optional[List[str]] = None,
) -> Tuple[str, Optional[Tuple[str, str]]]:
    """Ищет стикер по описанию среди кандидатов из паков через Gemini.

    Скачивает картинки кандидатов (не больше ``VISION_STICKER_CANDIDATES``),
    показывает их AI и просит выбрать реально подходящий. Возвращает:

    * ``("picked", (file_id, pack))`` — AI выбрал стикер;
    * ``("none", None)`` — AI посмотрел картинки, но ничего не подошло;
    * ``("unavailable", None)`` — AI недоступен/не смог — работает обычный поиск.
    """
    picker = getattr(getattr(deps, "vision", None), "pick_sticker", None)
    if not callable(picker) or not vision_enabled(deps):
        return "unavailable", None
    text = " ".join(str(query or "").split())
    if not text or not packs:
        return "unavailable", None

    candidates = await _vision_sticker_candidates(
        deps, packs, exclude, emojis, priority_packs=priority_packs
    )
    if not candidates:
        return "unavailable", None

    saw_any = False
    batch_limit = VISION_STICKER_BATCH * VISION_STICKER_BATCHES
    for offset in range(0, min(len(candidates), batch_limit), VISION_STICKER_BATCH):
        batch = candidates[offset : offset + VISION_STICKER_BATCH]
        images, meta = await _download_vision_batch(deps, batch)
        if not images:
            continue
        if checked_out is not None:
            checked_out.extend(file_id for file_id, _pack in meta)
        saw_any = True
        try:
            choice = await picker(text, images)
        except Exception as exc:
            log.warning("AI-проверка стикера: ошибка (%s)", safe_text(exc))
            return "unavailable", None
        if choice is None:
            return "unavailable", None
        try:
            index = int(choice)
        except (TypeError, ValueError):
            return "unavailable", None
        if index == -1:
            continue  # эта партия не подошла — смотрим следующую
        if 0 <= index < len(meta):
            return "picked", meta[index]
        return "unavailable", None
    if saw_any:
        return "none", None
    return "unavailable", None


async def vision_pick_similar(
    deps: "Deps",
    reference: bytes,
    reference_mime: str,
    query: str,
    packs: Sequence[str],
    exclude: Sequence[str] = (),
    emojis: Sequence[str] = (),
    priority_packs: Sequence[str] = (),
) -> Tuple[str, Optional[Tuple[str, str]]]:
    """Ищет стикер, визуально похожий на присланный кадр/фото, через Gemini.

    Возвращает те же статусы, что ``vision_pick_sticker``: ``picked``,
    ``none`` (AI посмотрел и не нашёл похожего) или ``unavailable``.
    """
    picker = getattr(getattr(deps, "vision", None), "pick_similar", None)
    if not callable(picker) or not vision_enabled(deps):
        return "unavailable", None
    if not reference or not packs:
        return "unavailable", None
    text = " ".join(str(query or "").split())
    candidates = await _vision_sticker_candidates(
        deps, packs, exclude, emojis, priority_packs=priority_packs
    )
    if not candidates:
        return "unavailable", None

    saw_any = False
    batch_limit = VISION_STICKER_BATCH * VISION_STICKER_BATCHES
    for offset in range(0, min(len(candidates), batch_limit), VISION_STICKER_BATCH):
        batch = candidates[offset : offset + VISION_STICKER_BATCH]
        images, meta = await _download_vision_batch(deps, batch)
        if not images:
            continue
        saw_any = True
        try:
            choice = await picker(
                bytes(reference),
                str(reference_mime or "image/jpeg"),
                text,
                images,
            )
        except Exception as exc:
            log.warning("AI-сравнение кадра: ошибка (%s)", safe_text(exc))
            return "unavailable", None
        if choice is None:
            return "unavailable", None
        try:
            index = int(choice)
        except (TypeError, ValueError):
            return "unavailable", None
        if index == -1:
            continue
        if 0 <= index < len(meta):
            return "picked", meta[index]
        return "unavailable", None
    if saw_any:
        return "none", None
    return "unavailable", None


#: доля NSFW-стикеров в случайной выдаче категории «Аниме» (при подтверждённых 18+)
ANIME_NSFW_MIX_CHANCE = 0.4


async def _pick_curated_nsfw(deps: Deps, user_id: int) -> Optional[str]:
    """Случайный curated NSFW-стикер без повторов до полного круга подборки.

    Ротация детерминированная (seed + позиция) и хранится в
    ``deps.nsfw_rotation`` с синхронизацией в облако: переживает рестарт
    Render, соседние 18+ стикеры берутся из разных паков, а новый круг не
    начинается со стикера, которым закончился прошлый. Общий LRU стикеров
    не участвует — чистые стикеры его не вытесняют.
    """
    state = deps.state
    picked = await deps.nsfw_rotation.pick(
        user_id,
        content.ANIME_NSFW_STICKERS,
        last=str(state.last_sticker.get(user_id) or ""),
    )
    if not picked:
        return None
    file_id, pack = picked
    state.last_pack[user_id] = pack
    state.remember_pack(user_id, pack)
    return file_id


async def resolve_sticker(
    deps: Deps,
    user_id: int,
    tokens: Tuple[str, ...] = (),
    understanding: Optional[Dict[str, Any]] = None,
    raw: str = "",
    vision_check: bool = True,
    frame: bool = False,
    nsfw_ok: bool = True,
) -> Tuple[str, Optional[str]]:
    """(file_id стикера, примечание) — тема -> категория -> любой пак."""
    state = deps.state
    base_tokens = tuple(_clean_topic_tokens(tokens or ()))
    search_original = (
        getattr(content, "_ORIGINAL_SEARCH_PACKS", None) is content.search_packs
    )
    generic_category = (
        content.category_for_topic_tokens(base_tokens)
        if search_original and base_tokens
        else None
    )
    generic_fandom = bool(
        search_original and base_tokens and content.is_fandom_query(base_tokens)
    )
    generic_topic_tokens = (
        tuple(base_tokens) if (generic_category or generic_fandom) else ()
    )
    if generic_category or generic_fandom:
        # Одно слово-категория («фильмы», «котики», «фандомы») — это не имя
        # конкретного пака/франшизы: берём весь пул категории/фандомов и
        # ротируем паки. Иначе AI-перевод «movies» цеплял 8 паков с movie
        # в названии, а «фандомы» крутили один fandomhex на все запросы.
        tokens = ()
        raw = ""
        understanding = None
    if not (generic_category or generic_fandom) and not _translation_checked(
        understanding
    ):
        understanding = await _ensure_translation(
            deps, tokens, understanding, raw=raw
        )
    effective = _merge_tokens(tokens, understanding)
    base_tokens = tuple(_clean_topic_tokens(tokens or ()))
    description_query = _is_description_query_tokens(base_tokens)
    cyrillic_query = _has_cyrillic(raw or "") or _has_cyrillic(
        " ".join(base_tokens)
    )
    require_strict_local = bool(
        _translation_checked(understanding)
        or (_translator_available(deps) and cyrillic_query)
    )
    local_name_hits = _strong_explicit_name_hits(list(base_tokens), raw or "")
    strict_name_hits: List[str] = []
    translations = _translation_values(understanding)
    if search_original:
        if translations and not description_query:
            strict_name_hits = _strict_name_hits_from_values(translations)
            if strict_name_hits:
                local_name_hits = list(strict_name_hits)
            else:
                log.info(
                    "Стикеры: перевод %r не дал точного пака — честный промах",
                    translations[:3],
                )
                return None, STICKER_NOT_FOUND
        elif require_strict_local and not description_query:
            ai_values = _ai_name_values(understanding)
            if ai_values:
                ai_hits = _strict_name_hits_from_values(ai_values)
                if ai_hits:
                    strict_name_hits = list(ai_hits)
                    local_name_hits = list(ai_hits)
        if (
            local_name_hits
            and not description_query
            and not strict_name_hits
            and require_strict_local
            and not _canonical_local_strict_hits(base_tokens)
        ):
            local_name_hits = []
    strong_explicit_name = bool(local_name_hits)
    explicit_name_query = bool(base_tokens) and _raw_topic_matches(
        base_tokens, raw or ""
    )

    ai_categories: List[str] = []
    ai_emoji_order: List[str] = []
    ai_emojis: set = set()
    ai_search = ""
    ai_en = ""
    ai_character = ""
    ai_franchise = ""
    ai_queries: List[str] = []
    if isinstance(understanding, dict):
        ai_search = str(understanding.get("search") or "").strip()
        ai_en = str(understanding.get("en") or "").strip()
        ai_character = str(understanding.get("character") or "").strip()
        ai_franchise = str(understanding.get("franchise") or "").strip()
        raw_q = understanding.get("queries") or []
        if isinstance(raw_q, (list, tuple)):
            ai_queries = [str(x).strip() for x in raw_q if str(x).strip()]
        for item in understanding.get("categories") or []:
            key = str(item or "").strip().lower()
            if key in content.CATEGORIES and key not in ai_categories:
                ai_categories.append(key)
        for item in understanding.get("emoji") or []:
            value = str(item or "").strip()
            if value:
                ai_emojis.add(value)
                if value not in ai_emoji_order:
                    ai_emoji_order.append(value)

    ai_packs: List[str] = []
    for key in ai_categories:
        for pack in content.packs_for(key):
            if pack not in ai_packs:
                ai_packs.append(pack)

    # Build a richer token/name pool for game/franchise/meme names.
    # Служебные слова («стикер», «гифку», «найди») не добавляем: иначе любое
    # слово цепляет паки с «стикер» в названии и ломает честный промах.
    extra_tokens: List[str] = list(effective)
    for source in (ai_search, ai_character, ai_franchise, raw):
        for v in _topic_tokens_from_text(str(source or "")):
            if len(v) >= 3 and v not in extra_tokens:
                extra_tokens.append(v)
    for q in ai_queries[:4]:
        for v in _topic_tokens_from_text(str(q or "")):
            if len(v) >= 3 and v not in extra_tokens:
                extra_tokens.append(v)
    effective = tuple(extra_tokens)

    # Эмодзи-подсказки (от AI и из слов запроса) — нужны и для ранжирования
    # паков по словам, чтобы точное имя не перебивалось случайной эмодзи.
    # Порядок от AI сохраняем: первый эмодзи — главный объект, дальше детали.
    # Если AI уже дал 2+ эмодзи (объект + детали), эмодзи из словаря слов
    # не подмешиваем: они шумные (все лайки/коты) и размывают редкую деталь
    # вроде очков 🕶. Без AI или при одном эмодзи — добираем из слов запроса.
    token_emojis = content.ordered_emoji_for_tokens(effective)
    if generic_topic_tokens:
        # Слово-категория («смешное», «котики») не идёт в AI/поиск, но эмодзи
        # из самого слова сохраняем: «смешное» всё ещё предпочитает 😂.
        generic_emojis = content.ordered_emoji_for_tokens(generic_topic_tokens)
        if generic_emojis:
            token_emojis = list(dict.fromkeys([*generic_emojis, *token_emojis]))
    if len(ai_emoji_order) >= 2:
        wanted = list(dict.fromkeys(ai_emoji_order))
        # Для ранжирования ядра берём объект + 3 главные детали: хвостовые
        # эмодзи (настроение вроде 🔥/😂/✨) слишком часто есть в случайных
        # паках и сдвигают точные паки «кот в очках» вниз.
        core_wanted = wanted[:4]
    else:
        wanted = list(dict.fromkeys([*ai_emoji_order, *token_emojis]))
        core_wanted = wanted
    emojis = set(token_emojis) | ai_emojis

    matched: List[str] = (
        content.search_packs(effective, emojis=wanted) if effective else []
    )
    if local_name_hits and not search_original:
        # search_packs подменён (тесты/кастом): уважаем переданную выдачу и
        # не навязываем поверх неё реальные паки из библиотеки.
        local_name_hits = []
        strong_explicit_name = False
    # Direct name/title hits (important for exact game/franchise names).
    # Берём исходные слова пользователя и канонические поля AI; поисковые
    # фразы queries не добавляем — «squid game series» притянуло бы «series»,
    # «game» и чужие паки вроде all_for_the_game.
    name_needles: List[str] = []
    for word in [*base_tokens, *_clean_topic_tokens(tokens or ())]:
        if len(word) >= 3 and word not in name_needles:
            name_needles.append(word)
    for source in (raw, ai_search, ai_character, ai_franchise):
        for v in _topic_tokens_from_text(str(source or "")):
            if len(v) >= 3 and v not in name_needles:
                name_needles.append(v)
    specific_needles = [
        needle
        for needle in name_needles
        if needle not in _LIVE_QUERY_SKIP
        and needle not in content.COMMON_NAME_WORDS
        and needle not in content.SEARCH_STOP_WORDS
    ]
    by_name: List[str] = []
    if name_needles and search_original:
        # Не требуем все слова сразу: AI часто добавляет к «фнаф» длинную
        # фразу «five nights at freddy's», и all-or-nothing убивает точный
        # короткий хит. Ранжирование уже поднимает паки с большим числом
        # совпавших слов; точные исходные name-хиты идут первыми.
        by_name = content.packs_by_name(
            specific_needles or name_needles, limit=120, require_all=False
        )
        if strong_explicit_name:
            by_name = content._prepend_unique(local_name_hits, by_name)
        if by_name:
            matched = content._prepend_unique(by_name, matched)
    if local_name_hits:
        matched = content._prepend_unique(local_name_hits, matched)

    # Описание из 2+ слов без явного имени/франшизы — это сцена/детали
    # («кот в очках танцует»), а не название пака: Combot по именам паков
    # тут даёт только шумных «котов», поэтому идём через emoji-recall.
    description_mode = (
        bool(wanted)
        and len(tokens or ()) >= 2
        and not (strong_explicit_name or ai_character or ai_franchise)
    )

    # если персонаж/франшиза названы, паки чужого персонажа с похожим именем
    # («Natsuki Subaru» при Natsuki из Doki Doki) не подставляем
    foreign: set = set()
    if isinstance(understanding, dict):
        char_name = str(understanding.get("character") or "").strip()
        char_franchise = str(understanding.get("franchise") or "").strip()
        if char_name or char_franchise:
            allowed = set(
                content.packs_for_character(
                    char_name, char_franchise, ai_emojis, limit=50
                )
            )
            franchise_hits: set = set()
            if char_franchise:
                franchise_needles = content.character_needles(
                    search.tokenize(char_franchise)
                )
                if franchise_needles:
                    franchise_hits = set(
                        content.packs_by_name(franchise_needles, limit=10000)
                    )
                    if allowed:
                        only_franchise = [
                            pack for pack in allowed if pack in franchise_hits
                        ]
                        if only_franchise:
                            allowed = set(only_franchise)
            needles = content.character_needles(
                [*search.tokenize(char_name), *search.tokenize(char_franchise)]
            )
            foreign = (
                set(content.packs_by_name(needles, limit=10000))
                - allowed
                - franchise_hits
            )
            if foreign:
                matched = [pack for pack in matched if pack not in foreign]

    category = generic_category or state.selected_category(user_id)
    # 18+ доступ: подтверждение в профиле (или владелец бота без проверки),
    # только в личке; в группах nsfw_ok=False — всегда чистое аниме.
    premium_access = await has_premium(deps, user_id)
    nsfw_access = bool(
        nsfw_ok
        and premium_access
        and (
            state.is_adult(user_id)
            or await deps.credits.is_unlimited(user_id)
        )
    )
    if category == content.NSFW_ANIME_CATEGORY:
        # легаси-состояние внутренней категории: как «Аниме» с приоритетом NSFW
        category = "anime"
        if nsfw_access and not base_tokens and not (raw or "").strip():
            picked = await _pick_curated_nsfw(deps, user_id)
            if picked:
                return picked, None
    elif (
        category == "anime"
        and nsfw_access
        and not base_tokens
        and not (raw or "").strip()
        and deps.rng.random() < ANIME_NSFW_MIX_CHANCE
    ):
        # «чуть-чуть NSFW в аниме»: только курированные file_id, без открытия
        # паков-источников; при неудаче/выключенном 18+ — обычное чистое аниме
        picked = await _pick_curated_nsfw(deps, user_id)
        if picked:
            return picked, None
    exact_categories = content.categories_for_tokens(effective) if effective else []

    category_packs: List[str] = list(ai_packs)
    if category:
        category_packs.extend(content.packs_for(category))
    for key in exact_categories:
        category_packs.extend(content.packs_for(key))
    if foreign:
        category_packs = [pack for pack in category_packs if pack not in foreign]

    context = state.last_search.get(user_id) or {}
    same_context = (
        isinstance(context, dict)
        and bool(tokens or raw)
        and tuple(context.get("tokens") or ()) == tuple(tokens or ())
        and str(context.get("raw") or "").strip() == str(raw or "").strip()
    )
    checked_previous = (
        [str(item) for item in context.get("checked") or () if item]
        if same_context
        else []
    )
    exclude = tuple(
        dict.fromkeys([*state.recent_sticker_list(user_id), *checked_previous])
    )

    def ranked(packs: Sequence[str]) -> List[str]:
        """Эмодзи-ранжирование только внутри этого пула (не по сотням паков)."""
        pool = [pack for pack in dict.fromkeys(packs) if pack]
        hits = content.packs_with_emoji(wanted, pool)
        if not hits:
            return pool
        best = content.rank_packs_by_emoji(hits, wanted)
        return best + [pack for pack in pool if pack not in best]

    async def try_pick(packs: Sequence[str]) -> Optional[Tuple[str, str]]:
        """(file_id, набор) из первого доступного пака пула."""
        if not packs:
            return None
        try:
            result = await deps.stickers.pick(
                list(packs),
                pack_fetch(deps),
                rng=deps.rng,
                exclude=exclude,
                emojis=emojis,
                want_pack=True,
            )
        except content.ContentError:
            return None
        if isinstance(result, str):  # страховка от старых реализаций
            return result, ""
        return result

    previous_pack = state.last_pack.get(user_id)

    def shuffled(packs: Sequence[str]) -> List[str]:
        """Перемешать пул; свежие наборы вперёд, недавние — по давности показа.

        Свежие (ещё не показанные / давно не попадавшие в историю) идут первыми
        в случайном порядке. Недавние — следом, от самого старого к самому
        новому (LRU): когда пул пройден целиком, следующим будет пак, который
        не показывали дольше всех, а не случайный повтор. Прошлый пак — в конец.
        """
        pool = [pack for pack in dict.fromkeys(packs) if pack]
        deps.rng.shuffle(pool)
        recent_order = list(state.recent_pack_list(user_id))
        recent_rank = {pack: index for index, pack in enumerate(recent_order)}
        if previous_pack:
            recent_rank.setdefault(previous_pack, len(recent_rank))
        if len(pool) > 1 and recent_rank:
            fresh = [pack for pack in pool if pack not in recent_rank]
            recent = [pack for pack in pool if pack in recent_rank]
            recent.sort(key=lambda pack: recent_rank[pack])
            if fresh:
                pool = fresh + recent
            else:
                pool = recent
        if previous_pack and previous_pack in pool and len(pool) > 1:
            pool.remove(previous_pack)
            pool.append(previous_pack)
        return pool

    has_topic = bool(effective)
    picked: Optional[Tuple[str, str]] = None
    picked_by_vision = False
    picked_from_label = False
    picked_label = ""
    vision_none = False
    # Для AI-проверки картинок даём и исходный текст, и нормализованное имя от
    # AI: «гэмбол» → «the amazing world of gumball | Gumball Watterson», иначе
    # Gemini не узнаёт русский транслит и говорит «ничего не подошло».
    vision_bits: List[str] = []
    for item in (
        " ".join((raw or "").split()) or " ".join(tokens),
        ai_search,
        ai_en,
        ai_character,
        ai_franchise,
    ):
        cleaned_item = " ".join(str(item or "").split())
        if cleaned_item and cleaned_item.lower() not in {
            bit.lower() for bit in vision_bits
        }:
            vision_bits.append(cleaned_item)
    vision_query = " | ".join(vision_bits)

    # 1) Накопленный контент-индекс: AI уже видел реальные картинки стикеров.
    #    Сильное совпадение метки отдаём сразу, без скачивания и без AI.
    label_packs: List[str] = []
    if has_topic:
        try:
            label_hits = deps.content_index.search_labels(effective, limit=6)
        except Exception as exc:  # noqa: BLE001
            log.debug("Контент-индекс недоступен (%s)", type(exc).__name__)
            label_hits = []
        for hit in label_hits:
            pack = str(hit.get("pack") or "")
            if pack and pack not in label_packs:
                label_packs.append(pack)
        for hit in label_hits:
            fid = str(hit.get("file_id") or "")
            if not fid or fid in exclude:
                continue
            if hit.get("strong"):
                picked = (fid, str(hit.get("pack") or ""))
                picked_by_vision = True
                picked_from_label = True
                log.info("Описание: стикер найден по AI-метке (%s)", fid)
                break

    # 2) Name/franchise/meme-first mode: use exact local names + Combot live packs
    #    before broad category fallback. This helps game/fandom/meme title queries.
    live_packs: List[str] = []
    if has_topic and not description_mode and not strong_explicit_name:
        # Служебные слова («стикер», «гифку») в Combot не отправляем.
        raw_topic = " ".join(_topic_tokens_from_text(raw or "", limit=6))
        live_queries = _live_query_candidates(tokens, understanding, raw_topic)
        # Добавляем канонические фразы AI и алиасы, если helper не всё покрыл.
        extras: List[str] = []
        if isinstance(understanding, dict):
            for q in (
                understanding.get("search"),
                understanding.get("character"),
                understanding.get("franchise"),
                understanding.get("en"),
                *(understanding.get("queries") or ())[:4],
            ):
                if q and str(q).strip():
                    extras.append(str(q).strip())
        if raw_topic:
            extras.append(raw_topic)
        extras.extend(content.query_variants([*tokens[:6], raw_topic]))
        seen_q = {q.lower() for q in live_queries}
        for q in extras:
            qn = " ".join(str(q).split()).strip()
            if qn and qn.lower() not in seen_q:
                seen_q.add(qn.lower())
                live_queries.append(qn)
            if len(live_queries) >= 8:
                break
        live_queries = live_queries[:8]
        if live_queries:
            live_packs = await combot_recall(deps, live_queries, limit=40)
            if live_packs:
                rank_terms = [
                    *live_queries,
                    ai_search,
                    ai_character,
                    ai_franchise,
                    raw_topic,
                ]
                live_packs = _rank_live_packs(live_packs, rank_terms)
            if foreign:
                live_packs = [p for p in live_packs if p not in foreign]
            if live_packs:
                # High-signal for explicit names/games/fandoms/memes.
                matched = content._prepend_unique(live_packs[:30], matched)
                log.info(
                    "Стикеры: name-first Combot кандидаты=%d для %r",
                    len(live_packs),
                    live_queries[:5],
                )

    # 3) AI visual picker over candidate packs (name matches + labels + emoji + categories).
    # Для сильного явного имени/фандома локальные name-паки важнее AI:
    # пропускаем медленную проверку картинок, чтобы AI не мог заветировать
    # точное совпадение «фнаф» → FNAF-паки.
    if picked is None and has_topic and vision_check and not strong_explicit_name:
        picker = getattr(getattr(deps, "vision", None), "pick_sticker", None)
        can_vision = callable(picker) and vision_enabled(deps)
        if can_vision and vision_query:
            emoji_recall: List[str] = []
            if wanted:
                core_recall: List[str] = []
                if len(core_wanted) >= 2:
                    try:
                        core_recall = content.packs_by_core_emojis(
                            core_wanted, limit=VISION_EMOJI_PACKS
                        )
                    except Exception:  # noqa: BLE001
                        core_recall = []
                try:
                    more_recall = content.packs_by_emoji(
                        wanted, limit=VISION_EMOJI_PACKS * 2
                    )
                except Exception:  # noqa: BLE001
                    more_recall = []
                emoji_recall = list(
                    dict.fromkeys([*core_recall, *more_recall])
                )
            if foreign:
                emoji_recall = [p for p in emoji_recall if p not in foreign]
            emoji_recall = emoji_recall[:VISION_EMOJI_PACKS]

            # Описание («кот в очках танцует», «собака в очках») — это не имя
            # пака, а набор деталей: сначала смотрим паки, где реально есть
            # и главный объект, и редкие детали (очки/действие), а не любые
            # паки с популярным «кот». Явные имена/фандомы идут name-first.
            prev_pack = state.last_pack.get(user_id) or ""
            topic_candidates = {
                *emoji_recall,
                *label_packs,
                *matched,
                *live_packs,
            }
            if description_mode:
                # Сначала паки с реальными эмодзи-деталями, и только потом
                # слабые AI-метки (они могут быть про другой запрос: «собака
                # в очках» по слову «очках» не должна заслонять котов в очках).
                # На «Ещё» прошлый удачный пак проверяем глубже (несколько
                # стикеров), чтобы найти в нём свежую подходящую картинку.
                priority_packs: List[str] = (
                    [prev_pack]
                    if prev_pack and prev_pack in topic_candidates
                    else []
                )
                vision_packs = list(
                    dict.fromkeys(
                        (
                            *priority_packs,
                            *emoji_recall,
                            *label_packs,
                            *matched[:MATCHED_PACK_LIMIT],
                            *live_packs,
                            *category_packs,
                        )
                    )
                )[:VISION_PACK_LIMIT]
            else:
                # Точные name-паки проверяем глубже: из них берётся несколько
                # стикеров, а не один случайный.
                priority_packs = list(
                    dict.fromkeys((*by_name[:3], *live_packs[:3]))
                )[:3]
                if (
                    prev_pack
                    and prev_pack in topic_candidates
                    and prev_pack not in priority_packs
                ):
                    priority_packs = [prev_pack, *priority_packs][:3]
                vision_packs = list(
                    dict.fromkeys(
                        (
                            *priority_packs,
                            *label_packs,
                            *live_packs,
                            *matched[:MATCHED_PACK_LIMIT],
                            *emoji_recall,
                            *category_packs,
                        )
                    )
                )[:VISION_PACK_LIMIT]
            if vision_packs:
                checked_now: List[str] = []
                status, vision_pick = await vision_pick_sticker(
                    deps,
                    vision_query,
                    vision_packs,
                    exclude,
                    wanted,
                    priority_packs=priority_packs,
                    checked_out=checked_now,
                )
                if same_context and checked_now:
                    context["checked"] = list(
                        dict.fromkeys([*checked_previous, *checked_now])
                    )[-VISION_CHECKED_LIMIT:]
                    state.last_search[user_id] = context
                if status == "picked" and vision_pick:
                    picked = vision_pick
                    picked_by_vision = True
                    picked_label = str(
                        getattr(deps.vision, "last_pick_label", "") or ""
                    ).strip()
                    log.info("Визуалка: AI выбрал стикер из пака %s", vision_pick[1])
                elif status == "none":
                    vision_none = True
                    log.info("Визуалка: AI не нашёл подходящий стикер (%r)", vision_query)
    if (
        picked is not None
        and picked_by_vision
        and not picked_from_label
        and vision_query
    ):
        _remember_sticker_label(
            deps, picked[0], picked[1], picked_label or vision_query
        )

    ai_hints = bool(ai_categories or ai_emojis)
    explicit_name = (
        bool(ai_search or ai_character or ai_franchise)
        or (bool(content.unknown_tokens(tokens)) and not ai_hints)
        or strong_explicit_name
    )
    # Кадр с распознанным персонажем — отдельный сценарий: если его пака нет,
    # допустим близкую категорию (чужие паки уже отсечены через foreign).
    name_query = explicit_name and not frame
    name_pool = [
        pack
        for pack in dict.fromkeys([*local_name_hits, *by_name])
        if pack not in foreign
    ]
    name_match_explicit = bool(local_name_hits) or (
        explicit_name_query and bool(by_name)
    )

    if picked is None and has_topic and matched and (not vision_none or name_match_explicit):
        # Точное/сильное совпадение по словам названия/категорий.
        if strong_explicit_name and name_pool:
            # Точные совпадения имени (local_name_hits) важнее прочих by_name:
            # раньше первый точный пак с 100+ стикерами выбирался каждый раз
            # («аниме»), поэтому теперь перемешиваем и уводим недавние паки
            # в конец внутри точных совпадений, а к слабым by_name переходим
            # только если точные не сработали.
            exact_set = set(local_name_hits)
            exact_pool = [pack for pack in name_pool if pack in exact_set]
            other_pool = [pack for pack in name_pool if pack not in exact_set]
            picked = await try_pick(shuffled(exact_pool))
            if picked is None and other_pool:
                picked = await try_pick(
                    shuffled(other_pool)[:MATCHED_PACK_LIMIT]
                )
            if picked:
                log.info(
                    "Стикеры: сильное имя %r → name-пак %s (совпадений %d)",
                    " ".join(base_tokens),
                    picked[1] or name_pool[0],
                    len(name_pool),
                )
        else:
            top = list(dict.fromkeys(matched[:MATCHED_PACK_LIMIT]))
            picked = await try_pick(shuffled(top))
            if picked:
                log.info(
                    "Стикеры: пак %s (совпадений %d, vision_none=%s)",
                    picked[1] or top[0],
                    len(matched),
                    vision_none,
                )
    if picked is None and has_topic and (not vision_none or strong_explicit_name):
        # Для явного имени/фандома/игры/мема не подставляем случайную категорию.
        if name_query:
            if matched and not strong_explicit_name:
                # Порядок уже по релевантности слов; не даём эмодзи переставить
                # точное имя персонажа/игры назад.
                picked = await try_pick(
                    shuffled(list(dict.fromkeys(matched[:MATCHED_PACK_LIMIT])))
                )
                if picked:
                    log.info("Стикеры: name-query fallback по name-match паку %s", picked[1])
            if picked is None:
                # Последний шанс: прямые name-pack'и по исходному запросу.
                raw_name_packs = (
                    content.packs_by_name(
                        [t for t in _topic_tokens_from_text(raw or "") if len(t) >= 3],
                        limit=30,
                    )
                    if (raw or "").strip()
                    else []
                )
                if not raw_name_packs and local_name_hits:
                    raw_name_packs = list(local_name_hits)
                if foreign:
                    raw_name_packs = [p for p in raw_name_packs if p not in foreign]
                if raw_name_packs:
                    picked = await try_pick(shuffled(ranked(raw_name_packs)))
                    if picked:
                        log.info("Стикеры: name-query fallback по raw-name паку %s", picked[1])
        else:
            # Если совпадений нет (или паки не подгрузились) — берём категории;
            # только перемешиваем, чтобы не выпадал один и тот же пак подряд
            picked = await try_pick(shuffled(ranked(category_packs)))
            if picked:
                log.info("Стикеры: имён совпадений нет, беру категорию")
                log.info("Стикер: выбран %s (категория %s)", picked[1], category or "любая")

    if picked is None and has_topic:
        # По слову, но ничего релевантного не подтвердилось — не подсовываем рандом.
        log.info("Стикеры: пака по теме %r нет", effective)
        return None, STICKER_NOT_FOUND

    if picked is None:
        # темы нет совсем ("дай стикер"): категория/фандомы, потом любой пак
        if generic_fandom:
            preferred = content.fandom_packs()
        elif category:
            preferred = content.category_random_pool(category)
            recent_now = set(state.recent_pack_list(user_id))
            if previous_pack:
                recent_now.add(previous_pack)
            # Если «свои» паки категории почти все показаны недавно — расширяем
            # пул смежными/не-чистыми паками, чтобы не гонять одни и те же.
            # Допуск в 2 пака: мёртвые/недоступные паки не попадают в историю
            # и иначе навсегда блокировали бы расширение (было с «Танцами»).
            available = sum(1 for pack in preferred if pack not in recent_now)
            if preferred and available <= 2:
                preferred = content.category_random_pool(category, extended=True)
        else:
            preferred = ranked(category_packs)
        picked = await try_pick(shuffled(preferred))
        if picked:
            log.info("Стикер: выбран %s (категория %s)", picked[1], category or "любая")
        if picked is None:
            rest = [
                pack
                for pack in content.random_pack_pool(deps.rng)
                if pack not in preferred
            ]
            picked = await try_pick(shuffled(rest))

    if picked is None:
        raise content.ContentError("Ни один набор стикеров не доступен")

    file_id, pack = picked
    if pack:
        state.last_pack[user_id] = pack
        state.remember_pack(user_id, pack)

    notice: Optional[str] = None
    if tokens and not picked_by_vision:
        if not exact_categories and not ai_categories and matched:
            close = content.close_category(effective)
            if close:
                notice = STICKER_CLOSE.format(title=content.category_title(close))
        elif not matched and not ai_packs:
            notice = STICKER_NOT_FOUND
    if strict_name_hits and pack and pack in strict_name_hits:
        notice = None
    return file_id, notice


async def respond(
    deps: Deps,
    chat_id: int,
    user_id: int,
    kind: str,
    tokens: Tuple[str, ...] = (),
    query: Optional[str] = None,
    repeat: Optional[str] = None,
    understanding: Optional[Dict[str, Any]] = None,
    understanding_ready: bool = False,
    force_notice: Optional[str] = None,
    more: bool = False,
    raw: str = "",
    vision_check: bool = True,
    username: str = "",
    paid: bool = False,
) -> bool:
    """Отправляет случайный контент. Ошибки не роняют бота.

    Возвращает True, если контент (гифка/стикер) реально отправлен; False —
    если контента нет или он не отправился (тогда платный поиск вернёт кредиты).

    ``understanding`` — готовое понимание (например, из AI-описания кадра);
    если не передано, оно запрашивается у Gemini по тексту запроса.
    ``force_notice`` — примечание, которое важнее автоматического (кадр-стикер).
    ``more`` — «Ещё»: ту же тему ищем со следующей страницы выдачи.
    ``raw`` — исходный текст пользователя (для транслит-фолбэка «джо джо»).
    """
    state = deps.state
    # закрытая категория, оставшаяся в памяти с Premium, бесплатному не отдаётся
    selected = state.selected_category(user_id)
    if selected in LOCKED_CATEGORIES and not await has_premium(deps, user_id):
        state.set_category(user_id, None)
    actual = kind
    if kind == "mix":
        actual = deps.rng.choice(["gif", "sticker", "channel"])
    if repeat is None:
        if kind == "mix" and not tokens and not query:
            repeat = "mix"
        else:
            repeat = "query" if (tokens or query) else (
                "sticker" if actual == "sticker" else "gif"
            )

    random_kind: Optional[str] = None

    async def refund_random_use() -> None:
        """Вернуть списанное нажатие рандома, если контент не отправился."""
        nonlocal random_kind
        if not random_kind:
            return
        kind_to_refund, random_kind = random_kind, None
        try:
            await deps.premium.refund_random(user_id, kind_to_refund)
        except Exception as exc:
            log.debug("Random: не удалось вернуть нажатие (%s)", safe_text(exc))

    # рандом (без темы) для free-пользователя ограничен; поиск/кадр — нет
    is_random = (
        not tokens
        and not query
        and actual in ("gif", "sticker")
        and repeat in ("gif", "sticker", "mix")
    )
    if is_random and not await has_premium(deps, user_id):
        allowed, _remaining, reset_in = await deps.premium.use_random(
            user_id, actual
        )
        if not allowed:
            await send_text(
                deps,
                chat_id,
                premium_limit_text(actual, reset_in),
                premium_offer_kb(),
            )
            return False
        random_kind = actual

    if understanding is None and not understanding_ready:
        understanding = await maybe_understand(
            deps, tokens, query, repeat, raw=raw
        )
    if repeat != "frame" and not _translation_checked(understanding):
        understanding = await _ensure_translation(
            deps, tokens, understanding, query=query, raw=raw
        )

    # Запоминаем тему последнего поиска для кнопки «Ещё». last_query
    # оставляем для совместимости (kind, tokens), а в last_search кладём
    # полный контекст: understanding/query/raw, чтобы «Ещё» продолжало
    # тот же смысл запроса, а не искало заново по обрывкам слов.
    if repeat == "query" and (tokens or query):
        if tokens:
            state.last_query[user_id] = (kind, tokens)
        previous = state.last_search.get(user_id) or {}
        search_raw = raw or query or ""
        checked_previous: List[str] = []
        if (
            isinstance(previous, dict)
            and tuple(previous.get("tokens") or ()) == tuple(tokens or ())
            and str(previous.get("raw") or "").strip()
            == str(search_raw).strip()
        ):
            checked_previous = list(previous.get("checked") or ())
        state.last_search[user_id] = {
            "kind": kind,
            "tokens": tuple(tokens or ()),
            "query": query,
            "raw": search_raw,
            "understanding": understanding,
            "checked": checked_previous,
        }

    try:
        if actual == "channel":
            charged_ch = await charge_search(deps, chat_id, user_id, username)
            if charged_ch is None:
                await refund_random_use()
                return False
            try:
                channel = deps.channels.pick(user_id, rng=deps.rng)
            except Exception as exc:
                log.warning("Channel pick failed: %s", safe_text(exc))
                channel = None
            if not channel:
                if charged_ch:
                    await refund_search(deps, user_id)
                await send_text(deps, chat_id, CHANNEL_EMPTY, result_kb(repeat))
                await refund_random_use()
                return False
            try:
                fav_token = register_channel_fav(deps, user_id, channel)
                await send_text(
                    deps,
                    chat_id,
                    render_channel_text(channel),
                    channel_kb(fav_token),
                    parse_mode="HTML",
                )
            except Exception:
                if charged_ch:
                    await refund_search(deps, user_id)
                raise
            await finish_paid_search(deps, user_id, charged_ch, True)
        elif actual == "sticker":
            file_id, notice = await resolve_sticker(
                deps,
                user_id,
                tokens,
                understanding=understanding,
                raw=raw or query or "",
                vision_check=vision_check,
                frame=(repeat == "frame"),
                nsfw_ok=bool(chat_id > 0),
            )
            notice_text = force_notice or notice
            if not file_id:
                await send_text(
                    deps, chat_id, notice_text or FAIL_TEXT, result_kb(repeat)
                )
                await refund_random_use()
                return False
            if notice_text:
                await send_text(deps, chat_id, notice_text)
            fav_token = register_sticker_fav(deps, user_id, file_id)
            await send_sticker(
                deps,
                chat_id,
                file_id,
                reply_markup=result_kb(repeat, fav_token),
            )
            state.last_sticker[user_id] = file_id
            state.remember_sticker(user_id, file_id)
        else:
            url, notice = await resolve_gif(
                deps, user_id, tokens, query, understanding=understanding,
                more=more, raw=raw,
            )
            if notice:
                # Явное имя/фандом («мисайд», «пять ночей с фредди»): гифок
                # может не быть, но если есть настоящий стикер-пак — отдаём
                # его, а не случайную гифку с «В подборке такого нет».
                name_hits = _matching_name_hits(
                    tokens,
                    understanding,
                    raw or query or "",
                    require_strict_local=bool(
                        _translator_available(deps)
                        or _translation_checked(understanding)
                    ),
                )
                if name_hits:
                    sticker_file, sticker_notice = await resolve_sticker(
                        deps,
                        user_id,
                        tokens,
                        understanding=understanding,
                        raw=raw or query or "",
                        vision_check=False,
                        nsfw_ok=bool(chat_id > 0),
                    )
                    if sticker_file:
                        pack = state.last_pack.get(user_id) or name_hits[0]
                        await send_text(
                            deps,
                            chat_id,
                            GIF_TO_STICKER.format(
                                title=content.pack_title(pack)
                            ),
                        )
                        fav_token = register_sticker_fav(
                            deps, user_id, sticker_file
                        )
                        await send_sticker(
                            deps,
                            chat_id,
                            sticker_file,
                            reply_markup=result_kb(repeat, fav_token),
                        )
                        state.last_sticker[user_id] = sticker_file
                        state.remember_sticker(user_id, sticker_file)
                        return True
                await send_text(deps, chat_id, notice)
            fav_token = register_gif_fav(deps, user_id, url)
            await send_animation(
                deps, chat_id, url, reply_markup=result_kb(repeat, fav_token)
            )
            state.last_gif[user_id] = url
            state.remember_gif(user_id, url)
    except Exception as exc:
        log.warning("Не удалось отправить контент: %s", safe_text(exc))
        try:
            await send_text(deps, chat_id, FAIL_TEXT, retry_kb(repeat))
        except Exception as inner:
            log.warning("Не удалось отправить сообщение об ошибке: %s", safe_text(inner))
        await refund_random_use()
        return False

    return True


async def send_bare_random(
    deps: "Deps", chat_id: int, user_id: int, username: str = ""
) -> bool:
    """Случайная гифка или стикер без текста — ответ на @бот / добавление в чат."""
    kind = deps.rng.choice(("gif", "sticker"))
    if not deps.state.take_slot(user_id):
        return False
    log.info("Обращение без текста: случайный %s", kind)
    return await respond(deps, chat_id, user_id, kind, username=username)


# --------------------------------------------------------------------------- #
# Инлайн-режим: @бот + запрос
# --------------------------------------------------------------------------- #

INLINE_GIF_TITLE = "🎲 Случайная гифка"
INLINE_STICKER_TITLE = "😄 Случайный стикер"
INLINE_MISS_TITLE = "🎲 В подборке нет — вот случайная"

# Больше вариантов в подсказках инлайна (@бот): 12 гифок + 8 стикеров.
INLINE_MAX_GIFS = 12
INLINE_MAX_STICKERS = 8
INLINE_STICKER_PACKS = 6


def _topic_label(tokens: Sequence[str], limit: int = 30) -> str:
    label = " ".join(tokens)
    return label if len(label) <= limit else label[: limit - 1] + "…"


def inline_gif_result(index: int, url: str, title: str) -> Any:
    """Результат инлайна для гифки из локальной базы (mp4, если проверен)."""
    media = content.media_for(url)
    result_id = f"g{index}"
    if media.get("mp4") and media.get("thumb_mp4"):
        return InlineQueryResultMpeg4Gif(
            id=result_id,
            mpeg4_url=media["mp4"],
            thumbnail_url=media["thumb_mp4"],
            title=title,
        )
    return InlineQueryResultGif(
        id=result_id,
        gif_url=url,
        thumbnail_url=media.get("thumb") or url,
        title=title,
    )


def inline_giphy_result(index: int, item: dict, title: str) -> Optional[Any]:
    """Результат инлайна для гифки, найденной через Giphy API."""
    result_id = f"gi{index}"
    thumb = item.get("thumb")
    if item.get("mp4") and thumb:
        return InlineQueryResultMpeg4Gif(
            id=result_id, mpeg4_url=item["mp4"], thumbnail_url=thumb, title=title
        )
    if item.get("gif"):
        return InlineQueryResultGif(
            id=result_id,
            gif_url=item["gif"],
            thumbnail_url=thumb or item["gif"],
            title=title,
        )
    return None


def inline_sticker_result(index: int, file_id: str, title: str) -> InlineQueryResultCachedSticker:
    return InlineQueryResultCachedSticker(
        id=f"s{index}", sticker_file_id=file_id, title=title
    )


def random_gif_urls(deps: Deps, count: int, exclude: Sequence[str] = ()) -> List[str]:
    pool = content.all_gifs()
    if not pool:
        return []
    banned = {str(url) for url in exclude if url}
    fresh = [url for url in pool if url not in banned]
    if len(fresh) < count:
        fresh = pool  # история исчерпана — показываем всё
    return deps.rng.sample(fresh, min(count, len(fresh)))


async def inline_sticker_ids(
    deps: Deps,
    tokens: Sequence[str] = (),
    limit: int = INLINE_MAX_STICKERS,
    user_id: int = 0,
    understanding: Optional[Dict[str, Any]] = None,
    raw: str = "",
) -> List[str]:
    """Несколько file_id для инлайна: из 1–2 подходящих паков, павшие пропускаем."""
    if not _translation_checked(understanding):
        understanding = await _ensure_translation(
            deps, tokens, understanding, raw=raw
        )
    effective = _merge_tokens(tokens, understanding)
    base_tokens = _clean_topic_tokens(tokens or ())
    search_original = (
        getattr(content, "_ORIGINAL_SEARCH_PACKS", None) is content.search_packs
    )
    translations = _translation_values(understanding)
    cyrillic_query = _has_cyrillic(raw or "") or _has_cyrillic(
        " ".join(base_tokens)
    )
    require_strict_local = bool(
        _translation_checked(understanding)
        or (_translator_available(deps) and cyrillic_query)
    )
    name_hits: List[str] = []
    description_query = _is_description_query_tokens(base_tokens)
    if search_original:
        if translations and not description_query:
            name_hits = _strict_name_hits_from_values(translations)
            if not name_hits:
                return []  # имя не нашлось — не подсовываем случайные стикеры
        elif require_strict_local and not description_query:
            ai_values = _ai_name_values(understanding)
            if ai_values:
                name_hits = _strict_name_hits_from_values(ai_values)
    ai_emojis: set = set()
    ai_packs: List[str] = []
    if isinstance(understanding, dict):
        for key in understanding.get("categories") or []:
            if key in content.CATEGORIES:
                for pack in content.packs_for(key):
                    if pack not in ai_packs:
                        ai_packs.append(pack)
        for item in understanding.get("emoji") or []:
            value = str(item or "").strip()
            if value:
                ai_emojis.add(value)

    if effective:
        packs: List[str] = []
        for pack in [*name_hits, *ai_packs, *content.search_packs(effective)]:
            if pack not in packs:
                packs.append(pack)
        if not packs:
            return []  # тема не про стикеры — не подсовываем случайные
    else:
        packs = list(content.random_pack_pool(deps.rng))
        deps.rng.shuffle(packs)
        # Пустой инлайн должен отвечать мгновенно: сначала уже кэшированные паки,
        # чтобы не ждать getStickerSet по сети.
        cached: set = set(deps.stickers.cache)
        store = deps.stickers.cache_store
        if store is not None:
            try:
                cached.update(getattr(store, "packs", {}).keys())
            except Exception:
                pass
        preferred = [pack for pack in packs if pack in cached]
        if len(preferred) >= INLINE_STICKER_PACKS:
            packs = preferred

    emojis = set(content.emoji_for_tokens(effective)) | ai_emojis
    recent = set(deps.state.recent_sticker_list(user_id)) if user_id else set()

    chosen: List[str] = []
    for pack in packs[:INLINE_STICKER_PACKS]:
        try:
            entries = await deps.stickers.entries(pack, pack_fetch(deps))
        except Exception as exc:
            log.warning("Инлайн: пак %s пропущен (%s)", pack, safe_text(exc))
            continue
        if not entries:
            continue

        matching = [fid for fid, emoji in entries if emoji and emoji in emojis]
        ids = matching or [fid for fid, _emoji in entries]
        fresh = [fid for fid in ids if fid not in recent] or ids
        take = fresh if len(fresh) <= 2 else deps.rng.sample(fresh, 2)
        for file_id in take:
            if file_id not in chosen:
                chosen.append(file_id)
        if len(chosen) >= limit:
            break
    return chosen[:limit]


async def build_inline_results(
    deps: Deps, raw_text: str, user_id: int = 0
) -> List[Any]:
    """Собирает результаты инлайн-ответа: гифки и/или стикеры."""
    text = (raw_text or "").strip()
    lowered = text.lower()
    wants_sticker = "стикер" in lowered or "sticker" in lowered
    wants_gif = "гифк" in lowered or "гиф" in lowered or "gif" in lowered

    parsed = search.parse(text) if text else None
    if parsed is not None and parsed.excluded:
        log.info("Инлайн: запрос с отрицанием excluded=%s — без выдачи", parsed.excluded)
        return []

    tokens: Tuple[str, ...] = parsed.tokens if parsed is not None else ()
    recent = set(deps.state.recent_gif_list(user_id)) if user_id else set()
    giphy_items: List[dict] = []
    gif_urls: List[str] = []
    sticker_ids: List[str] = []
    miss = False

    if not tokens:
        gif_urls = random_gif_urls(deps, INLINE_MAX_GIFS, recent)
        sticker_ids = await inline_sticker_ids(
            deps, (), INLINE_MAX_STICKERS, user_id
        )
        gif_title = INLINE_GIF_TITLE
        sticker_title = INLINE_STICKER_TITLE
    else:
        understanding = await maybe_understand(deps, tokens, raw=text)
        if not _translation_checked(understanding):
            understanding = await _ensure_translation(
                deps, tokens, understanding, raw=text
            )
        effective = _merge_tokens(tokens, understanding)
        translations = _translation_values(understanding)
        if deps.giphy is not None and deps.giphy.enabled:
            ai_en = ""
            if isinstance(understanding, dict):
                ai_en = str(understanding.get("en") or "").strip()
            query = (
                ai_en
                or (translations[0] if translations else "")
                or content.giphy_query_for_tokens(effective)
            )
            try:
                giphy_items = await deps.giphy.search_many(query, limit=GIPHY_PAGE)
                if not giphy_items and translations:
                    for candidate in translations:
                        if candidate.lower() == query.lower():
                            continue
                        giphy_items = await deps.giphy.search_many(
                            candidate, limit=GIPHY_PAGE
                        )
                        if giphy_items:
                            break
            except Exception as exc:
                log.warning("Инлайн: Giphy недоступен (%s)", safe_text(exc))
                giphy_items = []
            giphy_items = [
                item
                for item in giphy_items
                if str(item.get("gif") or item.get("mp4") or "") not in recent
            ]
        gif_urls = [url for url in content.search_gifs(effective) if url not in recent]
        sticker_ids = await inline_sticker_ids(
            deps, tokens, INLINE_MAX_STICKERS, user_id, understanding, raw=text
        )

        if not giphy_items and not gif_urls and not sticker_ids:
            miss = True
            gif_urls = random_gif_urls(deps, INLINE_MAX_GIFS, recent)

        label = _topic_label(effective)
        gif_title = INLINE_MISS_TITLE if miss else f"🎲 {label}"
        sticker_title = f"😄 {label}"

    gif_results: List[Any] = []
    for item in giphy_items:
        if len(gif_results) >= INLINE_MAX_GIFS:
            break
        result = inline_giphy_result(len(gif_results), item, gif_title)
        if result is not None:
            gif_results.append(result)
    for url in gif_urls:
        if len(gif_results) >= INLINE_MAX_GIFS:
            break
        gif_results.append(inline_gif_result(len(gif_results), url, gif_title))

    sticker_results = [
        inline_sticker_result(index, file_id, sticker_title)
        for index, file_id in enumerate(sticker_ids[:INLINE_MAX_STICKERS])
    ]

    if wants_sticker and not wants_gif:
        return sticker_results + gif_results
    return gif_results + sticker_results


# --------------------------------------------------------------------------- #
# AI-поиск по кадру (Gemini)
# --------------------------------------------------------------------------- #


def vision_enabled(deps: Deps) -> bool:
    """Настроен ли AI-поиск (клиент есть, ключ есть)."""
    return bool(deps.vision is not None and getattr(deps.vision, "enabled", False))


def short_text(text: str, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def extract_frame(message: Message) -> Tuple[Optional[str], str]:
    """(file_id, mime по умолчанию) картинки из фото или стикера."""
    photos = getattr(message, "photo", None)
    if photos:
        return photos[-1].file_id, "image/jpeg"

    sticker = getattr(message, "sticker", None)
    if sticker is not None:
        animated = bool(
            getattr(sticker, "is_animated", False) or getattr(sticker, "is_video", False)
        )
        if animated:
            thumb = getattr(sticker, "thumbnail", None)
            file_id = getattr(thumb, "file_id", None)
            return (str(file_id), "image/jpeg") if file_id else (None, "")
        file_id = getattr(sticker, "file_id", None)
        return (str(file_id), "image/webp") if file_id else (None, "")
    return None, ""


def frame_sticker_origin(message: Message) -> Tuple[Optional[str], str, str]:
    """(набор, file_unique_id, file_id) присланного стикера — пусто для фото."""
    sticker = getattr(message, "sticker", None)
    if sticker is None:
        return None, "", ""
    set_name = str(getattr(sticker, "set_name", "") or "")
    unique = str(getattr(sticker, "file_unique_id", "") or "")
    file_id = str(getattr(sticker, "file_id", "") or "")
    return (set_name or None), unique, file_id


def guess_mime(data: bytes, default: str = "image/jpeg") -> str:
    """Тип картинки по первым байтам (Gemini сам определит, но так честнее)."""
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    return default


async def download_bytes(
    deps: Deps, file_id: str, limit: int = MAX_IMAGE_BYTES
) -> Optional[bytes]:
    """Скачивает файл в память. На диск ничего не пишется.

    При временном сетевом сбое (например 503 прокси) пробует ещё раз:
    без этого поиск по кадру молча отвечал «картинка не открылась».
    """
    data = b""
    for attempt in range(1, max(1, int(DOWNLOAD_ATTEMPTS)) + 1):
        buffer = io.BytesIO()
        try:
            await deps.bot.download(file_id, destination=buffer)
        except Exception as exc:
            log.warning(
                "Не удалось скачать картинку (%s), попытка %d/%d",
                type(exc).__name__,
                attempt,
                DOWNLOAD_ATTEMPTS,
            )
            if attempt < DOWNLOAD_ATTEMPTS:
                await asyncio.sleep(DOWNLOAD_RETRY_DELAY * attempt)
                continue
            return None
        data = buffer.getvalue()
        if data:
            break
        if attempt < DOWNLOAD_ATTEMPTS:
            await asyncio.sleep(DOWNLOAD_RETRY_DELAY * attempt)
    if not data:
        return None
    if len(data) > limit:
        log.info("Картинка больше лимита (%d байт) — пропускаю", len(data))
        return None
    return data


def frame_tokens(tags: Sequence[str], ru: str = "", limit: int = 12) -> Tuple[str, ...]:
    """Токены темы из описания Gemini (tags + русское описание)."""
    text = " ".join(list(tags) + [ru])
    parsed = search.parse(text)
    return tuple(parsed.tokens[:limit])


async def start_frame(deps: Deps, chat_id: int, user_id: int, kind: str) -> None:
    """Кнопка «по кадру»: проверяет настройки и согласие, просит картинку."""
    state = deps.state
    state.clear_pending_search(user_id)
    state.clear_find_mode(user_id)

    if not vision_enabled(deps):
        await send_text(deps, chat_id, VISION_DISABLED)
        return

    state.set_pending_frame(user_id, kind)
    if state.has_frame_consent(user_id):
        await send_text(deps, chat_id, vision_ask_text(kind))
    else:
        await send_text(deps, chat_id, VISION_CONSENT, consent_kb())



async def _frame_sticker_search(
    deps: Deps,
    *,
    chat_id: int,
    user_id: int,
    kind: str,
    tokens: Tuple[str, ...],
    query: Optional[str],
    understanding: Dict[str, Any],
    ru_text: str,
    emoji: List[str],
    categories: List[str],
    character: str,
    franchise: str,
    pack_tokens: Tuple[str, ...],
    pack_name: str,
    sticker_id: str,
    data: bytes,
    mime: str,
    en: str = "",
    queries: Optional[List[str]] = None,
) -> bool:
    """Поиск стикера по кадру/стикеру. Возвращает True, если стикер отправлен."""
    state = deps.state
    if queries is None:
        queries = [str(x).strip() for x in ((understanding or {}).get("queries") or []) if str(x).strip()]
    if not en:
        en = str((understanding or {}).get("en") or "")
    frame_notice: Optional[str] = None
    if kind == "sticker":
        # «стикер по кадру» — только настоящие стикеры из паков:
        # гифки и анимации (Giphy/Tenor) здесь запрещены, иначе вместо
        # стикера уходит gif.

        # пак с тем же персонажем важнее «близкой темы»:
        # только по отличительным словам имени/франшизы (не «club»/«anime»)
        character_packs = (
            content.packs_for_character(character, franchise, emoji, limit=50)
            if (character or franchise)
            else []
        )
        franchise_hits: set = set()
        if franchise:
            franchise_needles = content.character_needles(search.tokenize(franchise))
            if franchise_needles:
                franchise_hits = set(
                    content.packs_by_name(franchise_needles, limit=10000)
                )
                if character_packs:
                    only_franchise = [
                        pack for pack in character_packs if pack in franchise_hits
                    ]
                    if only_franchise:
                        character_packs = only_franchise

        # слова из описания кадра (русские теги + английские ключевые слова):
        # сначала паки с совпадением по словам, потом — эмодзи и категория.
        # Если персонаж/франшиза распознаны, но их пака нет, слова действия и
        # эмоции всё равно используем, исключая лишь паки однофамильцев из
        # другой франшизы.
        allowed = set(character_packs)
        guard_words: List[str] = []
        if character or franchise:
            guard_words = content.character_needles(
                [*search.tokenize(character), *search.tokenize(franchise)]
            )
        foreign = (
            set(content.packs_by_name(guard_words, limit=10000))
            - allowed
            - franchise_hits
            if guard_words
            else set()
        )
        # Пользователь прислал стикер из пака — ищем такой же в ДРУГИХ паках.
        if pack_name:
            foreign.add(pack_name)
            allowed.discard(pack_name)
        wanted = list(
            dict.fromkeys(
                [*emoji, *sorted(content.emoji_for_tokens(pack_tokens))]
            )
        )
        frame_matched = (
            content.search_packs(pack_tokens)[: MATCHED_PACK_LIMIT * 2]
            if pack_tokens
            else []
        )
        if foreign:
            frame_matched = [pack for pack in frame_matched if pack not in foreign]
        frame_matched = frame_matched[:MATCHED_PACK_LIMIT]
        if frame_matched:
            hits = content.packs_with_emoji(wanted, frame_matched)
            frame_packs = (
                content.rank_packs_by_emoji(hits, wanted) + [
                    pack for pack in frame_matched if pack not in hits
                ]
                if hits
                else frame_matched
            )
        else:
            frame_packs = []

        close = content.close_category(pack_tokens)
        if not close:
            known = [key for key in categories if key in content.CATEGORIES]
            close = known[0] if known else None
        if close:
            log.info("Кадр: точных совпадений нет, беру категорию %s", close)

        # пак по эмоции: где реально есть эмодзи из описания (например 😴)
        category_packs = content.packs_for(close) if close else []
        if foreign:
            category_packs = [pack for pack in category_packs if pack not in foreign]
            character_packs = [pack for pack in character_packs if pack not in foreign]
        emoji_packs = content.packs_with_emoji(wanted, category_packs)
        if not emoji_packs:
            emoji_packs = content.packs_with_emoji(wanted)
        if foreign:
            emoji_packs = [pack for pack in emoji_packs if pack not in foreign]
        emoji_packs = content.rank_packs_by_emoji(emoji_packs, wanted)[:FRAME_EMOJI_PACKS]

        # AI-сравнение присланного фото/кадра с реальными картинками стикеров:
        # сначала сужаем библиотеку (персонаж/слова/живой Combot/эмодзи/категория),
        # затем Gemini выбирает визуально совпадающий стикер из паков.
        visual_query = en or ru_text or " ".join(pack_tokens)
        visual_none = False
        picker_similar = getattr(getattr(deps, "vision", None), "pick_similar", None)
        if (
            callable(picker_similar)
            and vision_enabled(deps)
            and visual_query
        ):
            emoji_recall = (
                content.packs_by_emoji(wanted, limit=FRAME_EMOJI_PACKS * 2)
                if wanted
                else []
            )
            if foreign:
                emoji_recall = [pack for pack in emoji_recall if pack not in foreign]
            emoji_recall = emoji_recall[:FRAME_EMOJI_PACKS]
            live_queries = [q for q in (character, en, *queries[:2]) if q]
            live_packs = await combot_recall(deps, live_queries, limit=25)
            if foreign:
                live_packs = [pack for pack in live_packs if pack not in foreign]
            frame_priority = list(
                dict.fromkeys((*character_packs[:3], *live_packs[:3]))
            )[:3]
            visual_pool = list(
                dict.fromkeys(
                    (
                        *frame_priority,
                        *character_packs[:MATCHED_PACK_LIMIT],
                        *live_packs,
                        *frame_packs[:MATCHED_PACK_LIMIT],
                        *emoji_recall,
                        *emoji_packs,
                        *category_packs[:MATCHED_PACK_LIMIT],
                    )
                )
            )[:VISION_PACK_LIMIT]
            if visual_pool:
                ref_mime = _sticker_image_mime(data) or mime
                frame_exclude = list(state.recent_sticker_list(user_id))
                if sticker_id:
                    frame_exclude.append(sticker_id)
                status, similar_pick = await vision_pick_similar(
                    deps,
                    data,
                    ref_mime,
                    visual_query,
                    visual_pool,
                    exclude=frame_exclude,
                    emojis=wanted,
                    priority_packs=frame_priority,
                )
                if status == "picked" and similar_pick:
                    similar_id, similar_pack = similar_pick
                    log.info(
                        "Кадр: AI нашёл визуально похожий стикер в паке %s",
                        similar_pack,
                    )
                    await send_text(
                        deps,
                        chat_id,
                        FRAME_STICKER_VISUAL.format(
                            title=content.pack_title(similar_pack)
                        ),
                    )
                    fav_token = register_sticker_fav(deps, user_id, similar_id)
                    await send_sticker(
                        deps,
                        chat_id,
                        similar_id,
                        result_kb("frame", fav_token),
                    )
                    state.last_sticker[user_id] = similar_id
                    state.remember_sticker(user_id, similar_id)
                    label = str(
                        getattr(deps.vision, "last_pick_label", "") or ""
                    ).strip()
                    _remember_sticker_label(
                        deps,
                        similar_id,
                        similar_pack,
                        label or ru_text or visual_query,
                    )
                    return True
                if status == "none":
                    visual_none = True
                log.info(
                    "Кадр: визуальное сравнение AI: %s (кандидатов %d)",
                    status,
                    len(visual_pool),
                )

        # Присланный стикер: нужен тот же/очень похожий стикер из ДРУГОГО пака.
        # Любой случайный "похожий по теме/персонажу" — неверный ответ.
        if pack_name:
            await send_text(deps, chat_id, FRAME_STICKER_MISS, retry_kb("frame"))
            log.info(
                "AI-поиск по кадру: точного совпадения стикера в других паках не нашли (vision=%s)",
                "none" if visual_none else "unavailable",
            )
            return False

        for pack in character_packs[:MATCHED_PACK_LIMIT]:
            try:
                same_character = await deps.stickers.pick_from_pack(
                    pack,
                    pack_fetch(deps),
                    rng=deps.rng,
                    exclude=state.recent_sticker_list(user_id),
                    emojis=emoji,
                )
            except Exception as exc:
                log.warning("Набор %s не открылся (%s)", pack, safe_text(exc))
                same_character = None
            if same_character:
                # пометка про персонажа — только когда стикер реально из его пака
                log.info(
                    "Кадр: персонаж=%r франшиза=%r -> пак %s",
                    character,
                    franchise,
                    pack,
                )
                await send_text(
                    deps,
                    chat_id,
                    FRAME_SAME_CHARACTER.format(name=content.pack_title(pack)),
                )
                fav_token = register_sticker_fav(deps, user_id, same_character)
                await send_sticker(
                    deps,
                    chat_id,
                    same_character,
                    result_kb("frame", fav_token),
                )
                state.last_sticker[user_id] = same_character
                state.remember_sticker(user_id, same_character)
                return True
        if character or franchise:
            log.info(
                "Кадр: персонаж %r не найден, фолбэк", character or franchise
            )

        if visual_none:
            # AI посмотрел на реальные картинки кандидатов и ни одна не подошла:
            # не подсовываем случайный стикер «из близкой темы» (вроде лиса вместо кролика)
            await send_text(deps, chat_id, FRAME_STICKER_MISS, retry_kb("frame"))
            log.info("AI-поиск по кадру: AI не нашёл похожего стикера — сказал честно")
            return False

        for pack in frame_packs:
            try:
                by_words = await deps.stickers.pick_from_pack(
                    pack,
                    pack_fetch(deps),
                    rng=deps.rng,
                    exclude=state.recent_sticker_list(user_id),
                    emojis=wanted,
                )
            except Exception as exc:
                log.warning("Набор %s не открылся (%s)", pack, safe_text(exc))
                by_words = None
            if by_words:
                log.info("Кадр: пак %s (совпадений %d)", pack, len(frame_matched))
                await send_text(
                    deps,
                    chat_id,
                    FRAME_STICKER_CLOSE.format(title=content.pack_title(pack)),
                )
                fav_token = register_sticker_fav(deps, user_id, by_words)
                await send_sticker(
                    deps, chat_id, by_words, result_kb("frame", fav_token)
                )
                state.last_sticker[user_id] = by_words
                state.remember_sticker(user_id, by_words)
                return True
        for pack in emoji_packs:
            try:
                by_emoji = await deps.stickers.pick_from_pack(
                    pack,
                    pack_fetch(deps),
                    rng=deps.rng,
                    exclude=state.recent_sticker_list(user_id),
                    emojis=wanted,
                )
            except Exception as exc:
                log.warning("Набор %s не открылся (%s)", pack, safe_text(exc))
                by_emoji = None
            if by_emoji:
                log.info("Кадр: пак по эмодзи %s (%s)", pack, " ".join(wanted))
                await send_text(
                    deps,
                    chat_id,
                    FRAME_STICKER_CLOSE.format(title=content.pack_title(pack)),
                )
                fav_token = register_sticker_fav(deps, user_id, by_emoji)
                await send_sticker(
                    deps, chat_id, by_emoji, result_kb("frame", fav_token)
                )
                state.last_sticker[user_id] = by_emoji
                state.remember_sticker(user_id, by_emoji)
                return True

        if close:
            frame_notice = FRAME_STICKER_CLOSE.format(
                title=content.category_title(close)
            )
        elif not pack_tokens:
            # подходящих тем нет совсем: честно говорим, что стикера нет,
            # и НЕ отправляем случайную гифку
            await send_text(deps, chat_id, FRAME_STICKER_MISS)
            log.info("AI-поиск по кадру: стикера нет — сказал честно")
            return False

    delivered = await respond(
        deps,
        chat_id,
        user_id,
        kind,
        tokens,
        query=query,
        repeat="frame",
        understanding=understanding,
        force_notice=frame_notice,
        vision_check=False,
    )
    log.info(
        "AI-поиск по кадру: kind=%s tokens=%s emoji=%s categories=%s",
        kind,
        list(tokens),
        emoji,
        categories,
    )
    return delivered


async def _repeat_frame_search(
    deps: Deps,
    chat_id: int,
    user_id: int,
    kind: str,
    tokens: Tuple[str, ...],
    frame_query: str,
) -> bool:
    state = deps.state
    understanding = state.last_frame_understanding.get(user_id) or {}

    if kind == "sticker":
        file_id = state.last_frame_file_id.get(user_id)
        origin = state.last_frame_origin.get(user_id) or ("", "", "")
        pack_name, _unique_id, sticker_id = origin
        if not file_id:
            if pack_name:
                await send_text(deps, chat_id, FRAME_STICKER_MISS, retry_kb("frame"))
                return False
            return await respond(
                deps,
                chat_id,
                user_id,
                kind,
                tokens,
                query=frame_query or None,
                repeat="frame",
                understanding=understanding,
                more=True,
            )

        data = await download_bytes(deps, file_id)
        if not data:
            if pack_name:
                await send_text(deps, chat_id, FRAME_STICKER_MISS, retry_kb("frame"))
                return False
            return await respond(
                deps,
                chat_id,
                user_id,
                kind,
                tokens,
                query=frame_query or None,
                repeat="frame",
                understanding=understanding,
                more=True,
            )

        mime = guess_mime(data, "image/webp")

        ru_text = str(understanding.get("ru") or "")
        en = str(understanding.get("en") or "")
        emoji = [str(x).strip() for x in (understanding.get("emoji") or []) if str(x).strip()]
        categories = [
            str(x).strip().lower()
            for x in (understanding.get("categories") or [])
            if str(x).strip()
        ]
        character = str(understanding.get("character") or "").strip()
        franchise = str(understanding.get("franchise") or "").strip()
        queries = [str(x).strip() for x in (understanding.get("queries") or []) if str(x).strip()]
        tags_en = [str(x).strip() for x in (understanding.get("tags_en") or []) if str(x).strip()]

        tag_tokens = frame_tokens(understanding.get("tags") or [], "")
        ru_tokens = frame_tokens([], ru_text) if ru_text else ()
        name_tokens: Tuple[str, ...] = ()
        name_common: set[str] = set()
        if character or franchise:
            raw_name = search.tokenize(f"{character} {franchise}")
            name_common = {w for w in raw_name if w in content.COMMON_NAME_WORDS}
            name_tokens = tuple(
                dict.fromkeys(
                    word
                    for word in raw_name
                    if len(word) >= 3
                    and word not in content.COMMON_NAME_WORDS
                    and word not in content.SEARCH_STOP_WORDS
                )
            )

        english_parts: List[str] = [*tags_en, *queries]
        if not queries and not tags_en and en:
            english_parts.extend(_clean_query(en).split()[:4])
        english_keywords: List[str] = []
        for part in english_parts:
            for word in search.tokenize(str(part or "")):
                if (
                    len(word) >= 3
                    and word not in search.STOP_WORDS
                    and word not in english_keywords
                ):
                    english_keywords.append(word)
        pack_tokens = tuple(
            word
            for word in dict.fromkeys(
                (*name_tokens, *tag_tokens, *english_keywords, *ru_tokens)
            )
            if word not in name_common
        )[:14]

        return await _frame_sticker_search(
            deps,
            chat_id=chat_id,
            user_id=user_id,
            kind=kind,
            tokens=tokens,
            query=frame_query or None,
            understanding=understanding,
            ru_text=ru_text,
            emoji=emoji,
            categories=categories,
            character=character,
            franchise=franchise,
            pack_tokens=pack_tokens,
            pack_name=pack_name,
            sticker_id=sticker_id,
            data=data,
            mime=mime,
            en=en,
            queries=queries,
        )

    return await respond(
        deps,
        chat_id,
        user_id,
        kind,
        tokens,
        query=frame_query or None,
        repeat="frame",
        understanding=understanding,
        more=True,
    )


async def handle_frame(deps: Deps, message: Message, kind: str) -> bool:
    """Скачивает картинку, спрашивает Gemini и подбирает похожее.

    True — контент по кадру отправлен, False — нет (платный поиск вернёт кредиты).
    """
    user_id = message.from_user.id
    chat_id = message.chat.id
    state = deps.state

    file_id, default_mime = extract_frame(message)
    state.clear_pending_frame(user_id)
    if not file_id:
        await send_text(deps, chat_id, VISION_WRONG_TYPE)
        return False
    state.last_frame_file_id[user_id] = file_id

    data = await download_bytes(deps, file_id)
    if not data:
        await send_text(deps, chat_id, VISION_EMPTY)
        return False

    mime = guess_mime(data, default_mime)
    try:
        description = await deps.vision.describe(data, mime)  # type: ignore[union-attr]
    except Exception as exc:  # клиент не должен падать, но на всякий случай
        log.warning("AI-поиск по кадру: ошибка (%s)", type(exc).__name__)
        description = None

    if not description:
        await send_text(deps, chat_id, VISION_FAIL)
        return False

    ru = short_text(description.get("ru") or "")
    en = str(description.get("en") or "").strip()
    queries = [
        str(item).strip()
        for item in (description.get("queries") or [])
        if str(item).strip()
    ][:6]
    tags_en = [
        str(item).strip()
        for item in (description.get("tags_en") or [])
        if str(item).strip()
    ][:8]
    character = str(description.get("character") or "").strip()
    franchise = str(description.get("franchise") or "").strip()
    tags = description.get("tags") or []
    emoji = [str(item).strip() for item in (description.get("emoji") or []) if str(item).strip()]
    categories = [
        str(item).strip().lower()
        for item in (description.get("categories") or [])
        if str(item).strip()
    ]

    # набор присланного стикера: пусто, если это фото
    pack_name, unique_id, sticker_id = frame_sticker_origin(message)
    if pack_name and kind == "sticker":
        state.last_frame_origin[user_id] = (pack_name, unique_id, sticker_id)
    else:
        state.last_frame_origin.pop(user_id, None)
    # фото вместо стикера — подсказываем, как искать «тот самый» набор
    hint = FRAME_PHOTO_HINT if (kind == "sticker" and not pack_name) else None
    if ru:
        text = FRAME_PREFIX + ru
        if hint:
            text = f"{text}\n\n{hint}"
        await send_text(deps, chat_id, text)
    elif hint:
        await send_text(deps, chat_id, hint)

    tag_tokens = frame_tokens(tags, "")
    ru_text = str(description.get("ru") or "")
    ru_tokens = frame_tokens([], ru_text) if ru_text else ()
    # исходные токены (как раньше: теги, потом описание) + имя/франшиза
    tokens = tuple(dict.fromkeys((*tag_tokens, *ru_tokens)))[:12]
    name_tokens: Tuple[str, ...] = ()
    name_common: set[str] = set()
    if character or franchise:
        # имя персонажа и франшиза — тоже тема (без общих слов вроде «club»)
        raw_name = search.tokenize(f"{character} {franchise}")
        name_common = {w for w in raw_name if w in content.COMMON_NAME_WORDS}
        name_tokens = tuple(
            dict.fromkeys(
                word
                for word in raw_name
                if len(word) >= 3
                and word not in content.COMMON_NAME_WORDS
                and word not in content.SEARCH_STOP_WORDS
            )
        )
        tokens = tuple(dict.fromkeys((*name_tokens, *tokens)))

    # английские слова для поиска по локальным пакам: названия паков бывают
    # на английском, а старые модели не возвращают queries/tags_en
    english_parts: List[str] = [*tags_en, *queries]
    if not queries and not tags_en:
        english_parts.extend(_clean_query(en).split()[:4])
    english_keywords: List[str] = []
    for part in english_parts:
        for word in search.tokenize(str(part or "")):
            if (
                len(word) >= 3
                and word not in search.STOP_WORDS
                and word not in english_keywords
            ):
                english_keywords.append(word)
    # приоритет: имя/франшиза, русские теги, английские теги/запросы, описание;
    # иначе длинное русское описание вытесняло бы английские слова
    pack_tokens = tuple(
        word
        for word in dict.fromkeys(
            (*name_tokens, *tag_tokens, *english_keywords, *ru_tokens)
        )
        if word not in name_common
    )[:14]

    query = en or None
    state.last_frame[user_id] = (kind, tokens, query or "")
    understanding = {
        "en": en,
        "character": character,
        "franchise": franchise,
        "tags": list(tags) if isinstance(tags, list) else [],
        "tags_en": tags_en,
        "queries": queries,
        "emoji": emoji,
        "categories": categories,
    }
    state.last_frame_understanding[user_id] = understanding

    if kind == "sticker" and pack_name:
        # Пользователь прислал стикер: ищем такой же/похожий в ДРУГИХ наборах,
        # а не случайный соседний стикер из того же пака.
        log.info("Кадр: исходный стикер из пака %s, ищу похожие в других наборах", pack_name)

    if kind == "sticker":
        return await _frame_sticker_search(
            deps,
            chat_id=chat_id,
            user_id=user_id,
            kind=kind,
            tokens=tokens,
            query=query,
            understanding=understanding or {},
            ru_text=ru_text,
            emoji=emoji,
            categories=categories,
            character=character,
            franchise=franchise,
            pack_tokens=pack_tokens,
            pack_name=pack_name or "",
            sticker_id=sticker_id,
            data=data,
            mime=mime,
            en=en,
            queries=queries,
        )

    delivered = await respond(
        deps,
        chat_id,
        user_id,
        kind,
        tokens,
        query=query,
        repeat="frame",
        understanding=understanding,
        force_notice=None,
        vision_check=False,
    )
    log.info(
        "AI-поиск по кадру: kind=%s tokens=%s emoji=%s categories=%s",
        kind,
        list(tokens),
        emoji,
        categories,
    )
    return delivered


# --------------------------------------------------------------------------- #
# «Очистить мусор»
# --------------------------------------------------------------------------- #


async def delete_incoming_message(deps: Deps, message: Message) -> bool:
    """Удалить входящее сообщение пользователя в личном чате (best-effort).

    В группах/каналах ничего не трогаем; чек об оплате Stars
    (``successful_payment``) тоже остаётся в чате. Любые ошибки Telegram
    глотаем: удаление не должно ломать ответ пользователю.
    """
    chat = getattr(message, "chat", None)
    if chat is None or getattr(chat, "type", None) != ChatType.PRIVATE:
        return False
    if getattr(message, "successful_payment", None) is not None:
        return False
    sender = getattr(message, "from_user", None)
    if sender is not None and getattr(sender, "is_bot", False):
        return False
    message_id = getattr(message, "message_id", None)
    if not message_id:
        return False
    try:
        await deps.bot.delete_message(chat_id=chat.id, message_id=message_id)
        return True
    except Exception as exc:
        log.debug("Входящее сообщение не удалено: %s", safe_text(exc))
        return False


async def clean_chat(deps: Deps, chat_id: int) -> int:
    """Удаляет свои сообщения в чате. Ошибки удаления игнорируются."""
    state = deps.state
    message_ids = state.pop_messages(chat_id)

    # статус уборки — временный, в экраны автоочистки не пишем
    status = await send_text(deps, chat_id, CLEAN_START, track=False, screen=False)

    deleted = 0
    for message_id in message_ids:
        try:
            await deps.bot.delete_message(chat_id=chat_id, message_id=message_id)
            deleted += 1
        except Exception:
            continue

    await asyncio.sleep(CLEAN_DELAY)

    status_id = getattr(status, "message_id", None)
    if status_id:
        try:
            await deps.bot.delete_message(chat_id=chat_id, message_id=status_id)
        except Exception:
            pass

    await send_text(deps, chat_id, CLEAN_DONE, reply_markup=main_inline_kb())
    log.info("Очистка чата %s: запрошено %d, удалено %d", chat_id, len(message_ids), deleted)
    return deleted


# --------------------------------------------------------------------------- #
# Хендлеры
# --------------------------------------------------------------------------- #


def build_router() -> Router:
    """Создаёт роутер со всеми хендлерами (новый экземпляр на каждый диспетчер)."""
    router = Router(name="randomix")

    @router.message.outer_middleware()
    async def auto_delete_private_incoming(handler, event: Message, data):
        """Обслуживание входящих в личном чате.

        Сначала убираем старые служебные «экраны» бота (до хендлера, чтобы
        пользователь видел только новый ответ), затем обрабатываем сообщение,
        а в finally удаляем само входящее сообщение пользователя. В группах и
        для чеков Stars ``delete_incoming_message`` ничего не трогает.
        """
        deps_obj = data.get("deps")
        from_user = getattr(event, "from_user", None)
        if deps_obj is not None and from_user is not None:
            # владелец по нику запоминается по id с первого же действия
            await deps_obj.credits.is_unlimited(
                from_user.id, _username_of(from_user)
            )
        chat = getattr(event, "chat", None)
        if deps_obj is not None and getattr(chat, "type", None) == ChatType.PRIVATE:
            await clear_bot_screens(deps_obj, chat.id)
        try:
            return await handler(event, data)
        finally:
            if deps_obj is not None:
                await delete_incoming_message(deps_obj, event)

    @router.callback_query.outer_middleware()
    async def clear_screens_before_callback(handler, event: CallbackQuery, data):
        """Перед обработкой инлайн-кнопки убираем старые экраны в личном чате."""
        deps_obj = data.get("deps")
        from_user = getattr(event, "from_user", None)
        if deps_obj is not None and from_user is not None:
            await deps_obj.credits.is_unlimited(
                from_user.id, _username_of(from_user)
            )
        message = getattr(event, "message", None)
        chat = getattr(message, "chat", None) if message is not None else None
        if deps_obj is not None and getattr(chat, "type", None) == ChatType.PRIVATE:
            await clear_bot_screens(deps_obj, chat.id)
        return await handler(event, data)

    async def text_request(
        deps: Deps,
        message: Message,
        kind: str,
        tokens: Tuple[str, ...] = (),
        raw_text: Optional[str] = None,
    ) -> None:
        user_id = message.from_user.id
        state = deps.state
        if not state.take_slot(user_id):
            if state.should_warn(user_id):
                await send_text(deps, message.chat.id, FAST_TEXT)
            return
        async with searching(deps, message.chat.id, searching_text(kind)):
            await respond(
                deps,
                message.chat.id,
                user_id,
                kind,
                tokens,
                raw=(message.text or "") if raw_text is None else raw_text,
                username=_username_of(message.from_user),
            )

    async def text_request_paid(
        deps: Deps,
        message: Message,
        kind: str,
        tokens: Tuple[str, ...] = (),
        raw_text: Optional[str] = None,
    ) -> None:
        """Поиск по описанию: 25 кредитов (владельцу — бесплатно).

        Если поиск не дал контента (честный промах/сбой) — кредиты вернутся.
        """
        user_id = message.from_user.id
        state = deps.state
        if not state.take_slot(user_id):
            if state.should_warn(user_id):
                await send_text(deps, message.chat.id, FAST_TEXT)
            return
        charged = await charge_search(
            deps, message.chat.id, user_id, _username_of(message.from_user)
        )
        if charged is None:
            return  # не хватает кредитов — сообщение уже отправлено
        delivered = False
        try:
            async with searching(deps, message.chat.id, searching_text(kind)):
                delivered = await respond(
                    deps,
                    message.chat.id,
                    user_id,
                    kind,
                    tokens,
                    repeat="query",
                    raw=(message.text or "") if raw_text is None else raw_text,
                )
        except Exception as exc:
            log.warning("Поиск по описанию: сбой (%s)", safe_text(exc))
            try:
                await send_text(deps, message.chat.id, FAIL_TEXT, retry_kb("query"))
            except Exception as inner:
                log.warning(
                    "Поиск по описанию: ошибка не отправлена (%s)",
                    safe_text(inner),
                )
        finally:
            await finish_paid_search(deps, user_id, charged, delivered)

    async def send_profile(
        deps: Deps,
        chat_id: int,
        user: Any,
        user_id: int,
        is_private: Optional[bool] = None,
    ) -> None:
        if is_private is None:
            try:
                is_private = int(chat_id) > 0
            except (TypeError, ValueError):
                is_private = False
        text = await profile_text(deps, user, user_id, is_private=is_private)
        owner = await deps.credits.is_unlimited(user_id, _username_of(user))
        premium_active = False if owner else await deps.premium.is_premium(user_id)
        await send_screen(
            deps,
            chat_id,
            "profile",
            text,
            profile_kb(
                is_owner=owner,
                premium_active=premium_active,
                user_id=user_id,
                adult_ok=deps.state.is_adult(user_id),
                is_private=bool(is_private),
            ),
        )

    def private_kb(message: Message):
        return main_reply_kb() if message.chat.type == ChatType.PRIVATE else None

    async def send_help(deps: Deps, message: Message, reply_markup=None) -> None:
        await send_text(deps, message.chat.id, HELP_TEXT, reply_markup)

    async def restore_keyboard(deps: Deps, chat_id: int) -> None:
        """Возвращает нижнюю клавиатуру отдельным сообщением (если она пропала)."""
        kb = reply_kb_for(chat_id)
        if kb is None:
            return
        try:
            await send_text(deps, chat_id, KB_BACK, kb)
        except Exception as exc:
            log.info("Не удалось вернуть клавиатуру: %s", safe_text(exc))

    async def send_categories(
        chat_id: int, deps: Deps, user_id: int, username: str = ""
    ) -> None:
        premium_active = await has_premium(deps, user_id, username)
        current = deps.state.selected_category(user_id)
        if current in LOCKED_CATEGORIES and not premium_active:
            # Premium expired but locked category remained in state.
            deps.state.set_category(user_id, None)
            current = None
        await restore_keyboard(deps, chat_id)
        await send_screen(
            deps,
            chat_id,
            "categories",
            f"🗂 Категория: {content.category_title(current)}\nВыбери новую:",
            categories_kb(current, premium=premium_active),
        )

    async def ask_for_search(deps: Deps, chat_id: int, kind: str) -> None:
        """Сохраняет ожидание поиска и присылает подсказку с «Отмена»."""
        await restore_keyboard(deps, chat_id)
        await send_text(deps, chat_id, FIND_HINTS[kind], cancel_kb())

    async def start_search(deps: Deps, chat_id: int, user_id: int, kind: str) -> None:
        """Кнопка «по описанию» (reply или inline): ждём тему и подсказываем."""
        deps.state.set_pending_search(user_id, kind)
        deps.state.set_find_mode(user_id, kind)
        log.info("Поиск по описанию: старт kind=%s", kind)
        await ask_for_search(deps, chat_id, kind)

    def reset_pending(deps: Deps, user_id: int) -> None:
        deps.state.clear_pending_search(user_id)
        deps.state.clear_pending_frame(user_id)
        deps.state.clear_find_mode(user_id)

    async def run_reply_action(
        deps: Deps, message: Message, action: str, *, legacy: bool = False
    ) -> None:
        """Выполняет действие reply-кнопки (включая старые подписи с ПК).

        ``legacy`` — подпись не из текущей клавиатуры (например, старая
        «🎭 Категории»): перед ответом возвращаем актуальную нижнюю
        клавиатуру, чтобы Telegram Desktop заменил залипшую старую раскладку.
        """
        user_id = message.from_user.id
        chat_id = message.chat.id
        is_private = message.chat.type == ChatType.PRIVATE
        reset_pending(deps, user_id)

        if legacy and action in (
            "gif",
            "sticker",
            "mix",
            "channel",
            "profile",
            "shop",
            "search",
            "frame:gif",
            "frame:sticker",
        ):
            await restore_keyboard(deps, chat_id)

        if action in ("gif", "sticker", "mix"):
            await text_request(deps, message, action, raw_text="")
            return
        if action == "cats":
            await send_categories(chat_id, deps, user_id, _username_of(message.from_user))
            return
        if action == "channel":
            await send_random_channel(
                deps, chat_id, user_id, _username_of(message.from_user)
            )
            return
        if action == "help":
            await send_help(deps, message, private_kb(message))
            return
        if action == "profile":
            await send_profile(
                deps,
                chat_id,
                message.from_user,
                user_id,
                is_private=is_private,
            )
            return
        if action == "shop":
            owner = await deps.credits.is_unlimited(
                user_id, _username_of(message.from_user)
            )
            premium_active = False if owner else await deps.premium.is_premium(user_id)
            await send_screen(
                deps,
                chat_id,
                "shop",
                "🛍 Магазин Рандомчика\n\nТут можно купить кредиты и Premium.",
                shop_kb(is_owner=owner, premium_active=premium_active),
            )
            return
        if action == "search":
            await send_screen(
                deps,
                chat_id,
                "search",
                SEARCH_MENU_TEXT,
                search_kb(),
            )
            return
        if action == "find:gif":
            await start_search(deps, chat_id, user_id, "gif")
            return
        if action == "find:sticker":
            await start_search(deps, chat_id, user_id, "sticker")
            return
        if action == "frame:gif":
            await start_frame(deps, chat_id, user_id, "gif")
            return
        if action == "frame:sticker":
            await start_frame(deps, chat_id, user_id, "sticker")
            return
        if action == "clean":
            await clean_chat(deps, chat_id)
            if legacy:
                await restore_keyboard(deps, chat_id)
            return

    # --- старт и меню -------------------------------------------------------
    @router.message(CommandStart())
    async def cmd_start(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        user_id = message.from_user.id
        try:
            await deps.growth.remember_user(user_id)
            inviter = parse_ref_payload(message.text)
            if inviter:
                await deps.growth.set_inviter(user_id, inviter)
        except Exception as exc:
            log.debug("Рост: не запомнили старт (%s)", safe_text(exc))
        # новому пользователю — пробные 75 кредитов (один раз)
        await deps.credits.grant_trial(user_id)
        chat_id = message.chat.id
        if message.chat.type == ChatType.PRIVATE:
            await send_text(deps, chat_id, WELCOME, main_reply_kb())
            await send_text(deps, chat_id, QUICK, main_inline_kb())
        else:
            await send_text(deps, chat_id, WELCOME, main_inline_kb())

    @router.message(Command("menu"))
    async def cmd_menu(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        chat_id = message.chat.id
        if message.chat.type == ChatType.PRIVATE:
            await send_text(deps, chat_id, QUICK, main_reply_kb())
        else:
            await send_text(deps, chat_id, QUICK, main_inline_kb())

    @router.message(Command("help"))
    async def cmd_help(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_help(deps, message, private_kb(message))

    @router.message(Command("categories"))
    async def cmd_categories(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_categories(
            message.chat.id,
            deps,
            message.from_user.id,
            _username_of(message.from_user),
        )

    @router.message(Command("profile"))
    async def cmd_profile(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_profile(
            deps,
            message.chat.id,
            message.from_user,
            message.from_user.id,
            is_private=(message.chat.type == ChatType.PRIVATE),
        )

    @router.message(Command("stats"))
    async def cmd_stats(message: Message, deps: Deps) -> None:
        """Статистика роста — только владельцу и только в личном чате."""
        reset_pending(deps, message.from_user.id)
        user_id = message.from_user.id
        is_owner = await deps.credits.is_unlimited(
            user_id, _username_of(message.from_user)
        )
        if not is_owner or message.chat.type != ChatType.PRIVATE:
            await send_text(deps, message.chat.id, STATS_FORBIDDEN)
            return
        await send_text(deps, message.chat.id, await stats_text(deps))

    # --- кнопки-действия ----------------------------------------------------
    @router.message(Command("gif"))
    async def cmd_gif(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await text_request(deps, message, "gif", raw_text="")

    @router.message(Command("sticker"))
    async def cmd_sticker(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await text_request(deps, message, "sticker", raw_text="")

    @router.message(Command("mix"))
    async def cmd_mix(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await text_request(deps, message, "mix", raw_text="")

    @router.message(F.text.in_(tuple(MENU_BUTTONS)))
    async def on_menu_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        # Текст кнопки («🎲 Случайная гифка») — не тема поиска: иначе AI
        # понимал «случайная» как запрос «random» и присылал мемы из TikTok
        # вместо настоящей случайной гифки/стикера.
        await text_request(deps, message, MENU_BUTTONS[message.text], raw_text="")

    @router.message(F.text == BTN_CATS)
    async def on_cats_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_categories(
            message.chat.id,
            deps,
            message.from_user.id,
            _username_of(message.from_user),
        )

    @router.message(F.text == BTN_CHANNEL)
    async def on_channel_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_random_channel(
            deps, message.chat.id, message.from_user.id, _username_of(message.from_user)
        )

    @router.callback_query(F.data == "channel:more")
    async def on_channel_more(cb: CallbackQuery, deps: Deps) -> None:
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        deps.state.clear_pending_search(cb.from_user.id)
        deps.state.clear_pending_frame(cb.from_user.id)
        deps.state.clear_find_mode(cb.from_user.id)
        await cb.answer()
        await send_random_channel(
            deps, chat_id, cb.from_user.id, _username_of(cb.from_user)
        )

    @router.message(F.text == BTN_HELP)
    async def on_help_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_help(deps, message, private_kb(message))

    @router.message(F.text == BTN_PROFILE)
    async def on_profile_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        # обновляем нижнюю клавиатуру: у части пользователей (ПК) могла
        # остаться старая раскладка кнопок с прежними подписями
        await restore_keyboard(deps, message.chat.id)
        await send_profile(
            deps,
            message.chat.id,
            message.from_user,
            message.from_user.id,
            is_private=(message.chat.type == ChatType.PRIVATE),
        )

    @router.message(Command("shop"))
    @router.message(F.text == BTN_SHOP)
    async def on_shop_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        user_id = message.from_user.id
        owner = await deps.credits.is_unlimited(user_id, _username_of(message.from_user))
        premium_active = False if owner else await deps.premium.is_premium(user_id)
        await send_screen(
            deps,
            message.chat.id,
            "shop",
            "🛍 Магазин Рандомчика\n\nТут можно купить кредиты и Premium.",
            shop_kb(is_owner=owner, premium_active=premium_active),
        )

    # --- подменю «🔍 Поиск» -------------------------------------------------
    @router.message(F.text == BTN_SEARCH)
    async def on_search_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await send_screen(
            deps,
            message.chat.id,
            "search",
            SEARCH_MENU_TEXT,
            search_kb(),
        )

    @router.callback_query(F.data == "search:menu")
    async def on_search_menu(cb: CallbackQuery, deps: Deps) -> None:
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        await cb.answer()
        await send_screen(deps, chat_id, "search", SEARCH_MENU_TEXT, search_kb())

    # --- поиск по описанию --------------------------------------------------
    @router.message(F.text == BTN_FIND_GIF)
    async def on_find_gif(message: Message, deps: Deps) -> None:
        await start_search(deps, message.chat.id, message.from_user.id, "gif")

    @router.message(F.text == BTN_FIND_STICKER)
    async def on_find_sticker(message: Message, deps: Deps) -> None:
        await start_search(deps, message.chat.id, message.from_user.id, "sticker")

    @router.callback_query(F.data.in_(("find:gif", "find:sticker")))
    async def on_find_menu(cb: CallbackQuery, deps: Deps) -> None:
        kind = (cb.data or "").split(":", 1)[-1]
        chat_id = cb.message.chat.id if cb.message is not None else cb.from_user.id
        await cb.answer()
        await start_search(deps, chat_id, cb.from_user.id, kind)

    @router.callback_query(F.data == "find:cancel")
    async def on_find_cancel(cb: CallbackQuery, deps: Deps) -> None:
        deps.state.clear_pending_search(cb.from_user.id)
        deps.state.clear_find_mode(cb.from_user.id)
        await cb.answer("Поиск отменён")
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        if cb.message is not None:
            try:
                await cb.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        kb = reply_kb_for(chat_id)
        if kb is not None:
            await send_text(deps, chat_id, "Отменено 👌", kb)

    # --- AI-поиск по кадру --------------------------------------------------
    @router.message(F.text == BTN_FRAME_GIF)
    async def on_frame_gif_button(message: Message, deps: Deps) -> None:
        await start_frame(deps, message.chat.id, message.from_user.id, "gif")

    @router.message(F.text == BTN_FRAME_STICKER)
    async def on_frame_sticker_button(message: Message, deps: Deps) -> None:
        await start_frame(deps, message.chat.id, message.from_user.id, "sticker")

    @router.callback_query(F.data.in_(("frame:gif", "frame:sticker")))
    async def on_frame_menu(cb: CallbackQuery, deps: Deps) -> None:
        kind = (cb.data or "").split(":", 1)[-1]
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        await cb.answer()
        await start_frame(deps, chat_id, cb.from_user.id, kind)

    @router.callback_query(F.data == "frame:yes")
    async def on_frame_consent(cb: CallbackQuery, deps: Deps) -> None:
        user_id = cb.from_user.id
        state = deps.state
        state.give_frame_consent(user_id)
        kind = state.pending_frame_kind(user_id) or "gif"
        state.set_pending_frame(user_id, kind)
        chat_id = cb.message.chat.id if cb.message else user_id
        await cb.answer("Спасибо!")
        if cb.message is not None:
            try:
                await cb.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        await send_text(deps, chat_id, vision_ask_text(kind))

    @router.callback_query(F.data == "frame:cancel")
    async def on_frame_cancel(cb: CallbackQuery, deps: Deps) -> None:
        deps.state.clear_pending_frame(cb.from_user.id)
        await cb.answer("Отменено")
        if cb.message is not None:
            try:
                await cb.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass

    @router.message(F.photo | F.sticker)
    async def on_frame_media(message: Message, deps: Deps) -> None:
        user_id = message.from_user.id
        state = deps.state
        pending = state.pending_frame_kind(user_id)

        # Стикер без режима "по кадру" — ищем такой же стикер из другого пака.
        # Только в личке, чтобы не спамить в группах на каждый стикер.
        if pending is None:
            if message.sticker is None or message.chat.type != ChatType.PRIVATE:
                return
            reset_pending(deps, user_id)
            pending = "sticker"
            state.set_pending_frame(user_id, pending)

        kind = pending
        if not vision_enabled(deps):
            state.clear_pending_frame(user_id)
            await send_text(deps, message.chat.id, VISION_DISABLED)
            return

        if not state.has_frame_consent(user_id):
            state.set_pending_frame(user_id, kind)
            await send_text(deps, message.chat.id, VISION_CONSENT, consent_kb())
            return

        if not state.take_slot(user_id):
            if state.should_warn(user_id):
                await send_text(deps, message.chat.id, FAST_TEXT)
            return

        charged = await charge_search(
            deps, message.chat.id, user_id, _username_of(message.from_user)
        )
        if charged is None:
            return  # не хватает кредитов — поиск по кадру не запускаем
        delivered = False
        try:
            async with searching(deps, message.chat.id, searching_frame_text(kind)):
                delivered = await handle_frame(deps, message, kind)
        except Exception as exc:
            # сеть/Telegram могли отвалиться посреди поиска: не оставляем
            # пользователя без ответа и обязательно возвращаем кредиты
            log.warning("Кадр: поиск не удался (%s)", safe_text(exc))
            try:
                retry_markup = (
                    retry_kb("frame") if user_id in state.last_frame else None
                )
                await send_text(deps, message.chat.id, FAIL_TEXT, retry_markup)
            except Exception as inner:
                log.warning(
                    "Кадр: сообщение об ошибке не отправилось (%s)",
                    safe_text(inner),
                )
        finally:
            await finish_paid_search(deps, user_id, charged, delivered)

    @router.message(
        F.document | F.video | F.animation | F.audio | F.voice | F.video_note
    )
    async def on_frame_unsupported(message: Message, deps: Deps) -> None:
        if deps.state.pending_frame_kind(message.from_user.id) is None:
            return
        deps.state.clear_pending_frame(message.from_user.id)
        await send_text(deps, message.chat.id, VISION_WRONG_TYPE)

    # --- очистка своих сообщений --------------------------------------------
    @router.message(F.text == BTN_CLEAN)
    async def on_clean_button(message: Message, deps: Deps) -> None:
        reset_pending(deps, message.from_user.id)
        await clean_chat(deps, message.chat.id)
        await restore_keyboard(deps, message.chat.id)

    @router.callback_query(F.data == "clean")
    async def on_clean_callback(cb: CallbackQuery, deps: Deps) -> None:
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        deps.state.clear_pending_search(cb.from_user.id)
        deps.state.clear_find_mode(cb.from_user.id)
        await cb.answer()
        await clean_chat(deps, chat_id)

    # --- свободный текст ----------------------------------------------------
    @router.message(F.text & ~F.text.startswith("/"))
    async def on_free_text(message: Message, deps: Deps) -> None:
        """Свободный текст: «котики», «хочу стикер с котами», «полный рандом»."""
        user_id = message.from_user.id
        text = message.text or ""
        # Старые reply-кнопки (и подписи с другим эмодзи/пробелами) не должны
        # уходить в текстовый поиск: «🎭 Категории» с ПК раньше искало гифку.
        action = reply_action_for_text(text)
        if action is not None:
            await run_reply_action(
                deps,
                message,
                action,
                legacy=text not in CURRENT_REPLY_LABELS,
            )
            return
        try:
            await deps.growth.remember_user(user_id)
        except Exception as exc:
            log.debug("Рост: не запомнили пользователя (%s)", safe_text(exc))
        state = deps.state
        pending = state.pending_search_kind(user_id) or state.find_mode_kind(user_id)

        cleaned_text, mentioned = await _clean_bot_mention(deps, text)
        if mentioned and _mention_only(cleaned_text):
            # Просто @Random_gifsbot без текста — сразу случайная гифка/стикер.
            await send_bare_random(
                deps,
                message.chat.id,
                user_id,
                _username_of(message.from_user),
            )
            return

        query = search.parse(cleaned_text)

        if query.excluded:
            word = query.excluded[0]
            if not query.tokens:
                reply = NEGATION_ONLY_TEXT.format(word=word)
            else:
                reply = NEGATION_MIXED_TEXT
            log.info(
                "Запрос с отрицанием: kind=%s excluded=%s tokens=%s",
                pending or query.kind,
                query.excluded,
                query.tokens,
            )
            markup = cancel_kb() if pending else private_kb(message)
            await send_text(deps, message.chat.id, reply, markup)
            return

        if pending:
            if not query.tokens:
                # пустой/бессмысленный текст — просим описать ещё раз
                await ask_for_search(deps, message.chat.id, pending)
                return
            if state.find_mode_kind(user_id) == pending:
                # продлеваем режим «по описанию» после каждого запроса
                state.set_find_mode(user_id, pending)
            state.clear_pending_search(user_id)
            state.clear_pending_frame(user_id)
            log.info("Поиск по описанию: kind=%s tokens=%s", pending, query.tokens)
            # поиск по описанию — платный (25 кредитов)
            await text_request_paid(
                deps, message, pending, query.tokens, raw_text=cleaned_text
            )
            return

        log.info("Запрос текстом: kind=%s tokens=%s", query.kind, query.tokens)
        await text_request(
            deps, message, query.kind, query.tokens, raw_text=cleaned_text
        )

    @router.channel_post(F.text)
    async def on_channel_post(message: Message, deps: Deps) -> None:
        """@бот без текста в канале (если бот админ) — случайный контент."""
        cleaned, mentioned = await _clean_bot_mention(deps, message.text or "")
        if not mentioned or not _mention_only(cleaned):
            return
        chat_id = message.chat.id
        await send_bare_random(deps, chat_id, chat_id)

    @router.my_chat_member()
    async def on_my_chat_member(event: ChatMemberUpdated, deps: Deps) -> None:
        """Бота добавили в чат/группу/канал — сразу случайная гифка или стикер."""
        old_status = str(
            getattr(getattr(event, "old_chat_member", None), "status", "") or ""
        )
        new_status = str(
            getattr(getattr(event, "new_chat_member", None), "status", "") or ""
        )
        if new_status not in ("member", "administrator"):
            return
        if old_status in ("member", "administrator"):
            return
        chat = getattr(event, "chat", None)
        if getattr(chat, "type", None) not in (
            ChatType.GROUP,
            ChatType.SUPERGROUP,
            ChatType.CHANNEL,
        ):
            return
        adder = getattr(event, "from_user", None)
        user_id = int(getattr(adder, "id", 0) or getattr(chat, "id", 0) or 0)
        if not user_id:
            return
        await send_bare_random(
            deps,
            int(chat.id),
            user_id,
            _username_of(adder),
        )

    # --- инлайн-режим -------------------------------------------------------
    @router.inline_query()
    async def on_inline_query(query: InlineQuery, deps: Deps) -> None:
        started = time.perf_counter()
        try:
            results = await build_inline_results(
                deps, query.query or "", query.from_user.id
            )
        except Exception as exc:
            log.warning("Инлайн-запрос не удался: %s", safe_text(exc))
            results = []
        elapsed_ms = (time.perf_counter() - started) * 1000
        log.info(
            "Инлайн-запрос: длина=%d, результатов=%d, %.0f мс",
            len(query.query or ""),
            len(results),
            elapsed_ms,
        )
        try:
            await deps.bot.answer_inline_query(
                inline_query_id=query.id,
                results=results[:50],
                cache_time=0,
                is_personal=True,
            )
        except Exception as exc:
            log.warning("Не удалось ответить на инлайн-запрос: %s", safe_text(exc))

    # --- inline-кнопки ------------------------------------------------------
    @router.callback_query(F.data.startswith("act:"))
    async def on_action(cb: CallbackQuery, deps: Deps) -> None:
        action = (cb.data or "").split(":", 1)[-1]
        user_id = cb.from_user.id
        state = deps.state
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        state.clear_pending_search(user_id)
        state.clear_pending_frame(user_id)
        state.clear_find_mode(user_id)

        if action in ("help", "menu", "cats"):
            await cb.answer()
            if action == "help":
                await send_text(deps, chat_id, HELP_TEXT)
            else:
                await send_categories(
                    chat_id, deps, user_id, _username_of(cb.from_user)
                )
            return

        if action == "channel":
            reset_pending(deps, user_id)
            await cb.answer()
            await send_random_channel(deps, chat_id, user_id, _username_of(cb.from_user))
            return

        if not state.take_slot(user_id):
            await cb.answer(FAST_CALLBACK, show_alert=False)
            return

        await cb.answer()
        await respond(deps, chat_id, user_id, action, username=_username_of(cb.from_user))

    @router.callback_query(F.data.startswith("more:"))
    async def on_more(cb: CallbackQuery, deps: Deps) -> None:
        target = (cb.data or "").split(":", 1)[-1]
        user_id = cb.from_user.id
        state = deps.state
        state.clear_pending_search(user_id)
        state.clear_pending_frame(user_id)

        if not state.take_slot(user_id):
            await cb.answer(FAST_CALLBACK, show_alert=False)
            return

        if target == "frame" and user_id in state.last_frame:
            kind, tokens, frame_query = state.last_frame[user_id]
            await cb.answer()
            chat_id = cb.message.chat.id if cb.message else cb.from_user.id
            # «Ещё» в поиске — новый платный запрос (25 кредитов)
            charged = await charge_search(
                deps, chat_id, user_id, _username_of(cb.from_user)
            )
            if charged is None:
                return
            async with searching(deps, chat_id, searching_text(kind)):
                delivered = await _repeat_frame_search(
                    deps, chat_id, user_id, kind, tokens, frame_query
                )
            await finish_paid_search(deps, user_id, charged, delivered)
            return

        query: Optional[str] = None
        raw = ""
        understanding: Optional[Dict[str, Any]] = None
        understanding_ready = False
        if target == "query" and user_id in state.last_query:
            kind, tokens = state.last_query[user_id]
            context = state.last_search.get(user_id) or {}
            if (
                context.get("kind") == kind
                and tuple(context.get("tokens") or ()) == tuple(tokens)
            ):
                query = context.get("query")
                raw = str(context.get("raw") or "")
                understanding = context.get("understanding")
                understanding_ready = True
            paid = True
        else:
            kind = target if target in ("gif", "sticker", "mix", "channel") else "gif"
            tokens = ()
            paid = False
            if kind == "channel":
                # Random channel is a paid action (25 credits) like the channel button.
                await cb.answer()
                chat_id = cb.message.chat.id if cb.message else cb.from_user.id
                await send_random_channel(deps, chat_id, user_id, _username_of(cb.from_user))
                return

        await cb.answer()
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        charged = False
        if paid:
            result = await charge_search(
                deps, chat_id, user_id, _username_of(cb.from_user)
            )
            if result is None:
                return
            charged = result
        async with searching(deps, chat_id, searching_text(kind)):
            delivered = await respond(
                deps,
                chat_id,
                user_id,
                kind,
                tokens,
                query=query,
                repeat=target,
                understanding=understanding,
                understanding_ready=understanding_ready,
                more=True,
                raw=raw,
                username=_username_of(cb.from_user),
            )
        if paid:
            await finish_paid_search(deps, user_id, charged, delivered)

    @router.callback_query(F.data.startswith("cat:"))
    async def on_category(cb: CallbackQuery, deps: Deps) -> None:
        key = (cb.data or "").split(":", 1)[-1]
        user_id = cb.from_user.id
        username = _username_of(cb.from_user)
        state = deps.state
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        state.clear_pending_search(user_id)
        state.clear_pending_frame(user_id)
        state.clear_find_mode(user_id)
        premium_active = await has_premium(deps, user_id, username)

        if key == "list":
            await cb.answer()
            await send_categories(chat_id, deps, user_id, username)
            return

        if (
            key in LOCKED_CATEGORIES
            and key in content.CATEGORIES
            and not premium_active
        ):
            # закрытая категория: не выбираем и контент не шлём — зовём в Premium
            await cb.answer("🔒 Доступно в Premium", show_alert=False)
            await send_text(
                deps, chat_id, premium_category_text(key), premium_category_kb()
            )
            return

        if key == content.ANY_CATEGORY:
            state.set_category(user_id, None)
        elif key in content.CATEGORIES:
            state.set_category(user_id, key)
        else:
            await cb.answer("Неизвестная категория", show_alert=False)
            return

        current = state.selected_category(user_id)
        await cb.answer(f"Категория: {content.category_title(current)}")
        if cb.message is not None:
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=categories_kb(current, premium=premium_active)
                )
            except Exception:
                pass

    @router.callback_query(F.data.in_({"adult:yes", "adult:off"}))
    async def on_adult_confirm(cb: CallbackQuery, deps: Deps) -> None:
        """Подтверждение 18+ в профиле (только личка): включает NSFW-микс в «Аниме»."""
        user_id = cb.from_user.id
        username = _username_of(cb.from_user)
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        is_private = (
            cb.message.chat.type == ChatType.PRIVATE if cb.message else True
        )
        if chat_id < 0 or not is_private:
            await cb.answer("Только в личке с ботом", show_alert=True)
            return
        owner = await deps.credits.is_unlimited(user_id, username)
        premium_active = False if owner else await deps.premium.is_premium(user_id)
        if not (owner or premium_active):
            await cb.answer("🔞 Подтверждение доступно только с Premium", show_alert=True)
            return
        enable = (cb.data or "") == "adult:yes"
        deps.state.set_adult(user_id, enable)
        await cb.answer(
            "✅ 18 лет подтверждено" if enable else "Подтверждение снято"
        )
        if cb.message is not None:
            try:
                await cb.message.edit_reply_markup(
                    reply_markup=profile_kb(
                        is_owner=owner,
                        premium_active=premium_active,
                        user_id=user_id,
                        adult_ok=deps.state.is_adult(user_id),
                        is_private=True,
                    )
                )
            except Exception:
                pass

    # --- профиль и кредиты ---------------------------------------------------
    @router.callback_query(F.data == "profile")
    async def on_profile_callback(cb: CallbackQuery, deps: Deps) -> None:
        reset_pending(deps, cb.from_user.id)
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        is_private = (
            cb.message.chat.type == ChatType.PRIVATE if cb.message else True
        )
        await cb.answer()
        await send_profile(
            deps, chat_id, cb.from_user, cb.from_user.id, is_private=is_private
        )

    @router.callback_query(F.data == "shop:open")
    async def on_shop_open(cb: CallbackQuery, deps: Deps) -> None:
        reset_pending(deps, cb.from_user.id)
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        user_id = cb.from_user.id
        owner = await deps.credits.is_unlimited(user_id, _username_of(cb.from_user))
        premium_active = False if owner else await deps.premium.is_premium(user_id)
        await cb.answer()
        await send_screen(
            deps,
            chat_id,
            "shop",
            "🛍 Магазин Рандомчика\n\nТут можно купить кредиты и Premium.\nКредиты тратятся на поиск по описанию, поиск по кадру и рандомный канал.",
            shop_kb(is_owner=owner, premium_active=premium_active),
        )

    @router.callback_query(F.data == "invite")
    async def on_invite(cb: CallbackQuery, deps: Deps) -> None:
        """Экран «Пригласить друга»: личная ссылка и кнопка «Поделиться»."""
        user_id = cb.from_user.id
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        await cb.answer()
        text = INVITE_TEXT.format(
            bonus=growth.REF_BONUS_INVITER, link=ref_link(user_id)
        )
        await send_text(deps, chat_id, text, invite_kb(user_id), parse_mode="Markdown")

    @router.callback_query(F.data == "profile:back")
    async def on_profile_back(cb: CallbackQuery, deps: Deps) -> None:
        reset_pending(deps, cb.from_user.id)
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        await cb.answer()
        await restore_keyboard(deps, chat_id)
        await send_text(deps, chat_id, QUICK, main_inline_kb())

    # --- избранное: стикеры, гифки, каналы ----------------------------------

    def _fav_chat_is_private(cb: CallbackQuery) -> bool:
        try:
            return (
                cb.message.chat.type == ChatType.PRIVATE
                if cb.message is not None
                else True
            )
        except Exception:
            return True

    async def _fav_can_use_item(
        deps: Deps, cb: CallbackQuery, item: Dict[str, Any]
    ) -> bool:
        """18+ стикеры из избранного — только в личке с подтверждённым доступом."""
        if str(item.get("kind") or "") != "sticker":
            return True
        if str(item.get("id") or "") not in content.ANIME_NSFW_IDS:
            return True
        if not _fav_chat_is_private(cb):
            await cb.answer("🔞 Только в личке с ботом", show_alert=True)
            return False
        user_id = cb.from_user.id
        username = _username_of(cb.from_user)
        owner = await deps.credits.is_unlimited(user_id, username)
        premium_ok = owner or await deps.premium.is_premium(user_id)
        if not premium_ok or not (deps.state.is_adult(user_id) or owner):
            await cb.answer("🔞 Недоступно", show_alert=True)
            return False
        return True

    async def send_favorites_screen(
        deps: Deps, chat_id: int, user_id: int, page: int = 0
    ) -> None:
        items = await deps.favorites.list(user_id)
        pages = max(1, (len(items) + FAVORITES_PAGE_SIZE - 1) // FAVORITES_PAGE_SIZE)
        page = max(0, min(int(page), pages - 1))
        chunk = items[
            page * FAVORITES_PAGE_SIZE : (page + 1) * FAVORITES_PAGE_SIZE
        ]
        if not items:
            text = (
                "⭐ Избранное\n\n"
                "Пока пусто. Нажми «⭐ В избранное» под стикером, гифкой или каналом — "
                "и он появится тут."
            )
        else:
            text = (
                "⭐ Избранное\n\n"
                "Тут стикеры, гифки и каналы, которые ты добавил в избранное.\n"
                "Нажми ▶️ — пришлю снова, ❌ — уберу из избранного.\n\n"
                f"Страница {page + 1}/{pages} · всего {len(items)}"
            )
        await send_text(deps, chat_id, text, favorites_page_kb(chunk, page, pages))

    @router.callback_query(F.data == "fav:list")
    async def on_fav_list(cb: CallbackQuery, deps: Deps) -> None:
        if not _fav_chat_is_private(cb):
            await cb.answer("⭐ Открой избранное в личке с ботом", show_alert=True)
            return
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        reset_pending(deps, cb.from_user.id)
        await cb.answer()
        await send_favorites_screen(deps, chat_id, cb.from_user.id, 0)

    @router.callback_query(F.data.startswith("fav:page:"))
    async def on_fav_page(cb: CallbackQuery, deps: Deps) -> None:
        if not _fav_chat_is_private(cb):
            await cb.answer("⭐ Открой избранное в личке с ботом", show_alert=True)
            return
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        reset_pending(deps, cb.from_user.id)
        try:
            page = int((cb.data or "").split(":", 2)[-1])
        except (TypeError, ValueError):
            page = 0
        await cb.answer()
        await send_favorites_screen(deps, chat_id, cb.from_user.id, page)

    @router.callback_query(F.data.startswith("fav:add:"))
    async def on_fav_add(cb: CallbackQuery, deps: Deps) -> None:
        if not _fav_chat_is_private(cb):
            await cb.answer("⭐ Избранное доступно в личке с ботом", show_alert=True)
            return
        user_id = cb.from_user.id
        token = (cb.data or "").split(":", 2)[-1]
        item = favorite_item_from_token(deps, user_id, token)
        if not item:
            await cb.answer("Кнопка устарела — пришли контент заново", show_alert=True)
            return
        if not await _fav_can_use_item(deps, cb, item):
            return
        added = await deps.favorites.add(
            user_id,
            str(item.get("kind") or ""),
            str(item.get("id") or ""),
            str(item.get("title") or ""),
            item.get("extra") if isinstance(item.get("extra"), dict) else None,
        )
        await cb.answer(
            "⭐ Добавлено в избранное" if added else "Уже в избранном ⭐"
        )

    @router.callback_query(F.data.startswith("fav:send:"))
    async def on_fav_send(cb: CallbackQuery, deps: Deps) -> None:
        if not _fav_chat_is_private(cb):
            await cb.answer("⭐ Открой избранное в личке с ботом", show_alert=True)
            return
        user_id = cb.from_user.id
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        try:
            index = int((cb.data or "").split(":", 2)[-1])
        except (TypeError, ValueError):
            index = -1
        items = await deps.favorites.list(user_id)
        if index < 0 or index >= len(items):
            await cb.answer("Элемент не найден", show_alert=True)
            return
        item = items[index]
        if not await _fav_can_use_item(deps, cb, item):
            return
        await cb.answer()
        kind = str(item.get("kind") or "")
        item_id = str(item.get("id") or "")
        state = deps.state
        if kind == "sticker":
            state.last_sticker[user_id] = item_id
            state.remember_sticker(user_id, item_id)
            fav_token = register_sticker_fav(deps, user_id, item_id)
            await send_sticker(
                deps, chat_id, item_id, result_kb("sticker", fav_token)
            )
        elif kind == "gif":
            state.last_gif[user_id] = item_id
            state.remember_gif(user_id, item_id)
            fav_token = register_gif_fav(deps, user_id, item_id)
            await send_animation(
                deps, chat_id, item_id, result_kb("gif", fav_token)
            )
        elif kind == "channel":
            extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
            channel = (
                dict(extra)
                if extra
                else {
                    "title": str(item.get("title") or "Канал"),
                    "link": item_id,
                }
            )
            fav_token = register_channel_fav(deps, user_id, channel)
            await send_text(
                deps,
                chat_id,
                render_channel_text(channel),
                channel_kb(fav_token),
                parse_mode="HTML",
            )

    @router.callback_query(F.data.startswith("fav:del:"))
    async def on_fav_del(cb: CallbackQuery, deps: Deps) -> None:
        if not _fav_chat_is_private(cb):
            await cb.answer("⭐ Открой избранное в личке с ботом", show_alert=True)
            return
        user_id = cb.from_user.id
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        try:
            index = int((cb.data or "").split(":", 2)[-1])
        except (TypeError, ValueError):
            index = -1
        items = await deps.favorites.list(user_id)
        if index < 0 or index >= len(items):
            await cb.answer("Элемент не найден", show_alert=True)
            return
        item = items[index]
        removed = await deps.favorites.remove(
            user_id, str(item.get("kind") or ""), str(item.get("id") or "")
        )
        await cb.answer("Удалено из избранного" if removed else "Уже удалено")
        await send_favorites_screen(
            deps, chat_id, user_id, index // FAVORITES_PAGE_SIZE
        )

    @router.callback_query(F.data.startswith("buy:"))
    async def on_buy(cb: CallbackQuery, deps: Deps) -> None:
        raw = (cb.data or "").split(":", 1)[-1]
        chat_id = cb.message.chat.id if cb.message else cb.from_user.id
        user_id = cb.from_user.id
        if raw == "premium":
            owner = await deps.credits.is_unlimited(user_id, _username_of(cb.from_user))
            if owner:
                await cb.answer("У тебя уже безлимитный доступ 👑", show_alert=True)
                return
            in_group = (
                cb.message is not None
                and cb.message.chat.type != ChatType.PRIVATE
            )
            if in_group:
                await cb.answer(PREMIUM_GROUP_INVOICE, show_alert=True)
                return
            await cb.answer()
            await deps.bot.send_invoice(
                chat_id=chat_id,
                title=PREMIUM_TITLE,
                description=PREMIUM_DESCRIPTION,
                payload=f"premium:{premium.PREMIUM_DAYS}:{user_id}",
                provider_token="",
                currency="XTR",
                prices=[
                    LabeledPrice(
                        label=f"Premium на {premium.PREMIUM_DAYS} дней",
                        amount=premium.PREMIUM_PRICE_STARS,
                    )
                ],
            )
            log.info("Premium: счёт user=%d", user_id)
            return
        try:
            amount = int(raw)
        except (TypeError, ValueError):
            amount = 0
        stars = credits.PACKS.get(amount)
        if stars is None:
            await cb.answer("Такого пакета нет", show_alert=False)
            return
        await deps.credits.grant_trial(user_id)
        await cb.answer()
        # счёт в Telegram Stars: валюта XTR, provider_token пустой, amount — звёзды
        await deps.bot.send_invoice(
            chat_id=chat_id,
            title=INVOICE_TITLE,
            description=INVOICE_DESCRIPTION.format(amount=amount),
            payload=f"credits:{amount}:{user_id}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label=f"{amount} кредитов", amount=stars)],
        )
        log.info("Кредиты: счёт на %d за %d ⭐ user=%d", amount, stars, user_id)

    @router.pre_checkout_query()
    async def on_pre_checkout(query: PreCheckoutQuery, deps: Deps) -> None:
        user_id = query.from_user.id
        premium_parsed = parse_premium_payload(query.invoice_payload)
        if premium_parsed is not None:
            days, owner_id = premium_parsed
            if owner_id != user_id:
                await query.answer(
                    ok=False,
                    error_message="Этот счёт выставлен другому пользователю",
                )
                return
            if query.currency != "XTR":
                await query.answer(
                    ok=False,
                    error_message="Оплата возможна только звёздами Telegram",
                )
                return
            if int(query.total_amount) != premium.PREMIUM_PRICE_STARS:
                await query.answer(
                    ok=False, error_message="Сумма не совпадает с ценой Premium"
                )
                return
            await query.answer(ok=True)
            return
        parsed = parse_credits_payload(query.invoice_payload)
        if parsed is None:
            await query.answer(ok=False, error_message="Неизвестный пакет кредитов")
            return
        amount, owner_id, stars = parsed
        if owner_id != user_id:
            await query.answer(
                ok=False, error_message="Этот счёт выставлен другому пользователю"
            )
            return
        if query.currency != "XTR":
            await query.answer(
                ok=False, error_message="Оплата возможна только звёздами Telegram"
            )
            return
        if int(query.total_amount) != stars:
            await query.answer(
                ok=False, error_message="Сумма не совпадает с ценой пакета"
            )
            return
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def on_successful_payment(message: Message, deps: Deps) -> None:
        payment = message.successful_payment
        if payment is None:
            return
        user_id = message.from_user.id
        premium_parsed = parse_premium_payload(payment.invoice_payload)
        if premium_parsed is not None:
            days, owner_id = premium_parsed
            if owner_id != user_id:
                log.warning(
                    "Premium: платёж с чужим payload %r", payment.invoice_payload
                )
                return
            if (
                payment.currency != "XTR"
                or int(payment.total_amount) != premium.PREMIUM_PRICE_STARS
            ):
                log.warning(
                    "Premium: платёж не совпал по сумме/валюте (%s, %s)",
                    payment.currency,
                    payment.total_amount,
                )
                return
            charge_id = str(payment.telegram_payment_charge_id or "")
            if not await deps.premium.add_payment(charge_id):
                log.info("Premium: платёж %s уже учтён", charge_id)
                return
            until = await deps.premium.grant_days(user_id, days)
            log.info("Premium: +%d дней user=%d до %d", days, user_id, until)
            try:
                await deps.growth.record_payment("premium", premium.PREMIUM_PRICE_STARS)
            except Exception as exc:
                log.debug("Рост: не учли платёж Premium (%s)", safe_text(exc))
            # подтверждение оплаты не автоудаляем: пусть остаётся как чек
            await send_text(
                deps,
                message.chat.id,
                PREMIUM_ACTIVATED.format(date=_format_until(until)),
                screen=False,
            )
            return
        parsed = parse_credits_payload(payment.invoice_payload)
        if parsed is None or parsed[1] != user_id:
            log.warning("Кредиты: платёж с чужим payload %r", payment.invoice_payload)
            return
        amount, _owner_id, stars = parsed
        if payment.currency != "XTR" or int(payment.total_amount) != stars:
            log.warning(
                "Кредиты: платёж не совпал по сумме/валюте (%s, %s)",
                payment.currency,
                payment.total_amount,
            )
            return
        charge_id = str(payment.telegram_payment_charge_id or "")
        if charge_id and await deps.credits.has_payment(charge_id):
            log.info("Кредиты: платёж %s уже учтён", charge_id)
            return
        if not await deps.credits.apply_payment(charge_id, user_id, amount):
            log.info("Кредиты: платёж %s уже учтён", charge_id)
            return
        balance = await deps.credits.balance(user_id)
        log.info("Кредиты: +%d user=%d (осталось %d)", amount, user_id, balance)
        try:
            await deps.growth.record_payment("credits", stars)
            await deps.growth.record_credits_bought(amount)
        except Exception as exc:
            log.debug("Рост: не учли платёж кредитов (%s)", safe_text(exc))
        # подтверждение оплаты не автоудаляем: пусть остаётся как чек
        await send_text(
            deps,
            message.chat.id,
            f"+{amount} кредитов 🪙 Баланс: {balance}",
            screen=False,
        )

    return router


def register_error_handler(dp: Dispatcher) -> None:
    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        log.error("Ошибка при обработке обновления: %s", safe_text(event.exception))
        return True


def create_dispatcher(deps: Deps) -> Dispatcher:
    """Собирает диспетчер; зависимости доступны хендлерам как `deps`."""
    dp = Dispatcher()
    dp["deps"] = deps
    dp.include_router(build_router())
    register_error_handler(dp)
    return dp


# --------------------------------------------------------------------------- #
# Запуск: polling и webhook
# --------------------------------------------------------------------------- #


async def delete_webhook_quietly(bot: Bot) -> bool:
    """Снять вебхук перед polling.

    Не удаляем прод-вебхук (PythonAnywhere) без явного разрешения, иначе
    локальный запуск run.bat «убивает» бота в Telegram. Для локального
    polling задайте ALLOW_LOCAL_POLLING=1.
    """
    allow = os.environ.get("ALLOW_LOCAL_POLLING", "").strip().lower() in ("1", "true", "yes")
    if not allow:
        try:
            info = await bot.get_webhook_info()
            url = str(getattr(info, "url", "") or "")
        except Exception as exc:  # noqa: BLE001
            log.warning("Не удалось проверить вебхук (%s)", type(exc).__name__)
            url = ""
        if url:
            log.warning(
                "Вебхук уже установлен (%s) — локальный polling остановлен, "
                "чтобы не ломать прод. Для локального запуска: ALLOW_LOCAL_POLLING=1",
                url,
            )
            return False
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        log.info("Вебхук удалён (polling)")
    except Exception as exc:
        log.warning(
            "Не удалось удалить вебхук (%s) - пробуем polling", type(exc).__name__
        )
    return True


async def set_commands_quietly(bot: Bot) -> bool:
    try:
        await bot.set_my_commands(COMMANDS)
        log.info("Список команд зарегистрирован")
        return True
    except Exception as exc:
        log.warning("Не удалось зарегистрировать команды (%s)", type(exc).__name__)
        return False


async def register_webhook(
    bot: Bot,
    dp: Dispatcher,
    cfg: Config,
    retry_delay: float = 15.0,
    drop_pending: bool = True,
) -> None:
    """Ставит вебхук; при неудаче повторяет в фоне каждые ~15 секунд."""
    url = f"{str(cfg.webhook_url).rstrip('/')}{cfg.webhook_path}"
    attempt = 0
    while True:
        attempt += 1
        try:
            await bot.set_webhook(
                url=url,
                secret_token=cfg.webhook_secret,
                allowed_updates=dp.resolve_used_update_types(),
                drop_pending_updates=drop_pending,
            )
            log.info("Вебхук установлен (попытка %d)", attempt)
            return
        except Exception as exc:
            log.warning(
                "setWebhook не удался (%s), повтор через %.0f с",
                type(exc).__name__,
                retry_delay,
            )
            await asyncio.sleep(retry_delay)


async def self_ping_loop(url: str, interval: float = 600.0) -> None:
    """Пингует свой адрес, чтобы бесплатный хостинг не усыплял сервис."""
    target = f"{url.rstrip('/')}/"
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                async with session.get(
                    target, timeout=aiohttp.ClientTimeout(total=20)
                ) as resp:
                    await resp.read()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.debug("self-ping: %s", type(exc).__name__)
            await asyncio.sleep(interval)


def _deploy_version_text() -> str:
    """Краткий маркер версии/контента для проверки деплоя (без секретов)."""
    try:
        channel_count = len(
            channels._load_catalog_file(channels._bundled_catalog_path())
        )
    except Exception:
        channel_count = 0
    return (
        "ok deploy=wave2-2026-12-30 "
        "profile18=1 "
        "replykb=1 "
        "agebtn=1 "
        "fav=1 "
        "nsfwrot=2 "
        f"packs={len(content.all_packs())} "
        f"gifs={sum(len(v) for v in content.GIFS.values())} "
        f"fresh={len(content.FRESH_GIFS)} "
        f"channels={channel_count} "
        f"nsfw={len(content.ANIME_NSFW_STICKERS)} "
        f"nsfwchance={int(round(ANIME_NSFW_MIX_CHANCE * 100))}"
    )


def build_web_app(bot: Bot, dp: Dispatcher, cfg: Config):
    """aiohttp-приложение: health-check + версия + приём вебхука."""
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
    from aiohttp import web

    app = web.Application()
    version_text = _deploy_version_text()

    async def health(request):
        return web.Response(text="ok")

    async def version(request):
        return web.Response(text=version_text)

    app.router.add_get("/", health)
    app.router.add_get("/version", version)

    SimpleRequestHandler(
        dispatcher=dp, bot=bot, secret_token=cfg.webhook_secret
    ).register(app, path=cfg.webhook_path)
    setup_application(app, dp, bot=bot)
    return app


async def log_inline_status(bot: Bot) -> None:
    """Пишет в лог, включён ли инлайн-режим (не падает, если узнать не вышло)."""
    try:
        me = await bot.me()
    except Exception as exc:
        log.info("Не удалось получить данные бота (getMe): %s", safe_text(exc))
        return
    username = getattr(me, "username", "") or "бот"
    if getattr(me, "supports_inline_queries", False):
        log.info("Инлайн-режим включён: в любом чате наберите @%s и тему", username)
    else:
        log.info(
            "Инлайн-режим выключен. Включить: @BotFather -> /setinline -> выбрать бота -> "
            "плейсхолдер «Гифка или стикер по теме…»"
        )


async def run_polling(bot: Bot, dp: Dispatcher, cfg: Config) -> None:
    if not await delete_webhook_quietly(bot):
        return
    await set_commands_quietly(bot)
    await log_inline_status(bot)
    log.info("Переключились в режим polling")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


def _warm_local_indexes_sync() -> float:
    """Строит основные ленивые локальные индексы, чтобы первый запрос был быстрым."""
    started = time.perf_counter()
    content.search_gifs(["котики"])
    content.search_packs(["котики"])
    content.packs_by_name(["котики"], limit=10)
    return (time.perf_counter() - started) * 1000


async def warm_local_indexes() -> None:
    """Фоновый прогрев индексов на хостинге: не задерживает старт веб-сервера."""
    await asyncio.sleep(1.5)
    try:
        elapsed = await asyncio.to_thread(_warm_local_indexes_sync)
        log.info("Локальные индексы прогреты за %.0f мс", elapsed)
    except Exception as exc:  # noqa: BLE001
        log.debug("Прогрев локальных индексов не удался (%s)", safe_text(exc))


async def run_webhook(bot: Bot, dp: Dispatcher, cfg: Config) -> None:
    from aiohttp import web

    app = build_web_app(bot, dp, cfg)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", cfg.port)
    await site.start()
    log.info("Вебхук-сервер слушает 0.0.0.0:%s, путь %s", cfg.port, cfg.webhook_path)

    background = [
        asyncio.create_task(set_commands_quietly(bot)),
        asyncio.create_task(log_inline_status(bot)),
        asyncio.create_task(register_webhook(bot, dp, cfg)),
        asyncio.create_task(warm_local_indexes()),
    ]
    public_url = str(cfg.webhook_url or "").strip()
    if cfg.self_ping and public_url:
        background.append(asyncio.create_task(self_ping_loop(public_url)))
        log.info("Self-ping включён: %s", public_url)

    try:
        await asyncio.Event().wait()
    finally:
        for task in background:
            task.cancel()
        await runner.cleanup()


async def run(cfg: Config) -> None:
    global _TOKEN_FOR_MASK
    _TOKEN_FOR_MASK = cfg.token

    bot = Bot(cfg.token, session=RetryAiohttpSession())
    async with aiohttp.ClientSession() as session:
        giphy_client = GiphyClient(
            session if cfg.giphy_key else None, cfg.giphy_key, cfg.giphy_rating
        )
        vision_client = VisionClient(
            session if cfg.gemini_key else None,
            cfg.gemini_key,
            cfg.gemini_model,
            cfg.gemini_timeout,
            fallbacks=cfg.gemini_fallbacks,
        )
        deps = Deps(
            bot=bot,
            cfg=cfg,
            giphy=giphy_client,
            tenor=TenorClient(session),
            vision=vision_client,
            translator=translate.TranslationClient(
                session,
                gemini_key=cfg.gemini_key or "",
                gemini_model=cfg.gemini_model or "",
            ),
        )
        base_dir = os.path.dirname(os.path.abspath(__file__))
        deps.state.enable_message_store(os.path.join(base_dir, MESSAGES_FILE))
        # на хостинге состояние (кредиты/Premium/рост/индекс) тянем из облака
        state_files = [
            os.path.join(base_dir, CREDITS_FILE),
            os.path.join(base_dir, PREMIUM_FILE),
            os.path.join(base_dir, GROWTH_FILE),
            os.path.join(base_dir, STICKER_INDEX_FILE),
            os.path.join(base_dir, CHANNELS_STATE_FILE),
            os.path.join(base_dir, FAVORITES_FILE),
            os.path.join(base_dir, NSFW_STATE_FILE),
        ]
        await remote_state.pull_all(state_files)
        deps.credits = credits.CreditsStore(state_files[0])
        deps.premium = premium.PremiumStore(state_files[1])
        deps.growth = growth.GrowthStore(state_files[2])
        deps.content_index.enable_path(state_files[3])
        deps.channels = channels.ChannelStore(state_files[4])
        deps.favorites = favorites.FavoritesStore(state_files[5])
        deps.nsfw_rotation = nsfw_rotation.NsfwRotationStore(state_files[6])
        dp = create_dispatcher(deps)
        if vision_client.enabled:
            log.info("AI-поиск по кадру включён (модель %s)", cfg.gemini_model)
        else:
            log.info("AI-поиск по кадру выключен: нет GEMINI_API_KEY")
        try:
            if cfg.use_webhook:
                log.info("Режим: webhook (%s)", cfg.webhook_url)
                await run_webhook(bot, dp, cfg)
            else:
                log.info("Режим: polling")
                await run_polling(bot, dp, cfg)
        finally:
            await bot.session.close()


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_FILE = "bot.log"


def setup_file_logging(log_path: Optional[str] = None) -> bool:
    """Добавляет файловый лог рядом с ботом. True — если файл открылся.

    Если файл недоступен (например, read-only на хостинге) — просто молчим:
    консольный лог при этом остаётся работать.
    """
    root = logging.getLogger()
    path = log_path or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), LOG_FILE
    )
    try:
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(handler)
        return True
    except Exception:
        return False


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format=LOG_FORMAT,
        stream=sys.stdout,
    )
    setup_file_logging()
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if cfg.giphy_key:
        log.info("Ключ Giphy найден: поиск по любым запросам включён")
    else:
        log.info("Ключ Giphy не задан: ищу по встроенной подборке")

    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        log.info("Остановлено пользователем")
    except Exception as exc:
        log.error("Критическая ошибка: %s", safe_text(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

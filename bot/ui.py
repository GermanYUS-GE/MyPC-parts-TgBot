"""Кнопки, иконки и отправка сообщений."""
import json
import logging
import math
import re

from aiogram import F
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.catalog import CATEGORIES, GROUPS
from bot.config import CLIENTS_PAGE
from bot.database import TEST_DB, delete_setting, get_setting_text, set_setting
from bot.texts import esc


# --- иконки категорий: свои эмодзи хранятся в settings как icon:<категория> ---
_ICON_CACHE = {}


def icon_info(key):
    """(эмодзи-текст, id своего эмодзи или None) для категории или группы."""
    cached = (TEST_DB.get(), key)  # у тестовой копии свои иконки
    if cached not in _ICON_CACHE:
        default = CATEGORIES[key]["icon"] if key in CATEGORIES else GROUPS[key]["icon"]
        emoji, custom_id = default, None
        raw = get_setting_text(f"icon:{key}")
        if raw:
            try:
                saved = json.loads(raw)
                emoji, custom_id = saved.get("e") or default, saved.get("id")
            except (ValueError, AttributeError):
                pass
        _ICON_CACHE[cached] = (emoji, custom_id)
    return _ICON_CACHE[cached]


def set_icon(key, emoji, custom_id):
    """emoji=None: вернуть стандартную иконку."""
    if emoji is None:
        delete_setting(f"icon:{key}")
    else:
        set_setting(f"icon:{key}", json.dumps({"e": emoji, "id": custom_id}, ensure_ascii=False))
    _ICON_CACHE.pop((TEST_DB.get(), key), None)


def ic(key):
    """Иконка для текста сообщения (HTML). Свой эмодзи виден, если у владельца бота Premium."""
    emoji, custom_id = icon_info(key)
    if custom_id:
        return f'<tg-emoji emoji-id="{esc(custom_id)}">{esc(emoji)}</tg-emoji>'
    return emoji


def icon_btn(key, label, data):
    """Кнопка с иконкой категории: свой эмодзи ставится отдельным полем кнопки."""
    emoji, custom_id = icon_info(key)
    if custom_id:
        return InlineKeyboardButton(text=label, callback_data=data, icon_custom_emoji_id=custom_id)
    return btn(f"{emoji} {label}", data)


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


TG_EMOJI_RE = re.compile(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', re.S)


def without_custom_emoji(text, markup):
    """Тот же текст и кнопки, но без своих эмодзи (если Telegram их не принял)."""
    text = TG_EMOJI_RE.sub(r"\1", text)
    if markup is not None:
        rows = [[b.model_copy(update={"icon_custom_emoji_id": None}) for b in row]
                for row in markup.inline_keyboard]
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
    return text, markup


def has_custom_emoji(text, markup):
    if "<tg-emoji" in text:
        return True
    return bool(markup) and any(b.icon_custom_emoji_id for row in markup.inline_keyboard for b in row)


async def _send(message, text, markup, edit):
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                raise
        return message
    return await message.answer(text, reply_markup=markup)


async def show(message, text, markup, edit):
    """edit=True: заменить текст у сообщения бота, иначе отправить новое.
    Возвращает сообщение, в котором теперь этот текст."""
    try:
        return await _send(message, text, markup, edit)
    except TelegramBadRequest:
        if not has_custom_emoji(text, markup):
            raise
        logging.warning("Свои эмодзи не приняты Telegram (нужен Premium у владельца бота), показываю без них")
        text, markup = without_custom_emoji(text, markup)
        return await _send(message, text, markup, edit)


async def remove_keyboard(bot, chat_id, message_id):
    if not message_id:
        return
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
    except TelegramBadRequest:
        pass


def page_rows(items, page, prefix):
    """Кусок списка для страницы и кнопки ◀ ▶."""
    pages = max(1, math.ceil(len(items) / CLIENTS_PAGE))
    page = min(max(page, 0), pages - 1)
    nav = []
    if page > 0:
        nav.append(btn("◀", f"{prefix}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("▶", f"{prefix}:{page + 1}"))
    return items[page * CLIENTS_PAGE:(page + 1) * CLIENTS_PAGE], ([nav] if nav else [])


# --- кнопки ---
def client_cb(action, args=""):
    """Фильтр кнопки раздела: k:<action> и точный вид остального. Чужое уйдёт в «Кнопка устарела»."""
    return F.data.regexp(rf"^k:{action}{args}$")


SALE_ARG = r":[pb]:\d+"

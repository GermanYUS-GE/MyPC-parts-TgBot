"""Тестовый режим /test: весь чат работает с временной копией базы."""
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import config
from bot.database import TEST_DB, init_db
from bot.ui import _ICON_CACHE, remove_keyboard
from bot.screens import menu

router = Router()


# /test делает копию базы, и весь чат работает с ней, пока из режима не выйдут. При выходе копия удаляется.
# Режим включён, пока есть файл копии, поэтому он переживает перезапуск бота.
TEST_MARK = "T~"  # начало callback_data у кнопок из тестового режима: в обычном они не сработают
NO_BACKUP_IN_TEST = "В тестовом режиме копии базы отключены. Сначала выйди из него: /test"
TEST_HEADER = "🧪 <b>ТЕСТ</b> · <i>основная база не меняется</i>\n\n"


def test_db_path(chat_id):
    return config.DATA_DIR / f"test_mode_{chat_id}.db"


def start_test(chat_id):
    """Копирует основную базу. Файл появляется под своим именем только целиком."""
    path = test_db_path(chat_id)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(config.DB_PATH)) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
    tmp.replace(path)
    return path


def drop_test(chat_id):
    path = test_db_path(chat_id)
    for name in (path, Path(f"{path}-journal"), path.with_suffix(".tmp")):
        name.unlink(missing_ok=True)
    for key in [k for k in _ICON_CACHE if k[0] == path]:
        del _ICON_CACHE[key]


def upgrade_test_copies():
    """После обновления бота: добавляет в оставшиеся тестовые копии новые таблицы и колонки."""
    for path in config.DATA_DIR.glob("test_mode_*.db"):
        token = TEST_DB.set(path)
        try:
            init_db()
        except sqlite3.DatabaseError:
            logging.exception("Тестовая копия %s испорчена, удаляю", path.name)
            path.unlink(missing_ok=True)
        finally:
            TEST_DB.reset(token)


class TestModeMiddleware(BaseMiddleware):
    """Выбирает базу для каждого сообщения и кнопки: тестовую копию чата или основную."""
    async def __call__(self, handler, event, data):
        chat = data.get("event_chat")
        path = test_db_path(chat.id) if chat else None
        token = TEST_DB.set(path if path and path.exists() else None)
        try:
            return await handler(event, data)
        finally:
            TEST_DB.reset(token)


class TestButtonsMiddleware(BaseMiddleware):
    """Кнопки из теста не работают на основной базе, а обычные — в тесте: номера деталей там разные."""
    async def __call__(self, handler, event, data):
        marked, testing = (event.data or "").startswith(TEST_MARK), TEST_DB.get() is not None
        if marked and not testing:
            await event.answer("Эта кнопка из тестового режима, он уже закончен. Нажми «📋 Меню» внизу",
                               show_alert=True)
            return None
        if testing and not marked:
            await event.answer("Эта кнопка из обычного режима, а сейчас включён тест. "
                               "Нажми «📋 Меню» внизу или выйди: /test", show_alert=True)
            return None
        if marked:
            event = event.model_copy(update={"data": event.data[len(TEST_MARK):]})
        return await handler(event, data)


class TestLabelMiddleware(BaseRequestMiddleware):
    """В тесте добавляет к каждому сообщению бота заголовок «ТЕСТ» и помечает кнопки."""
    async def __call__(self, make_request, bot, method):
        if TEST_DB.get() is not None:
            changes = {}
            if isinstance(method, (SendMessage, EditMessageText)) and method.text:
                changes["text"] = TEST_HEADER + method.text
            markup = getattr(method, "reply_markup", None)
            if isinstance(markup, InlineKeyboardMarkup):
                changes["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
                    [b.model_copy(update={"callback_data": TEST_MARK + b.callback_data}) if b.callback_data else b
                     for b in row] for row in markup.inline_keyboard])
            if changes:
                method = method.model_copy(update=changes)
        return await make_request(bot, method)


async def finish_test(message, state):
    await state.clear()
    drop_test(message.chat.id)
    TEST_DB.set(None)  # дальше в этом же ответе — уже основная база
    await message.answer("✅ Тестовый режим закончен. Всё, что ты в нём сделал, удалено. "
                         "Основная база осталась такой, какой была.")
    await message.answer(menu.home_text(), reply_markup=menu.main_menu())


@router.message(Command("test"))
async def cmd_test(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await finish_test(message, state)
        return
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    TEST_DB.set(start_test(message.chat.id))
    await message.answer(
        "Тестовый режим включён. Это копия твоей базы: добавляй, продавай и удаляй что угодно.\n\n"
        "• Каждое сообщение теста начинается со слова ТЕСТ.\n"
        "• <b>Настоящие покупки и продажи сюда не записывай:</b> при выходе всё удалится.\n"
        "• Выйти: /test ещё раз или кнопка «🚪 Выйти из теста» в главном меню.")
    await message.answer(menu.home_text(), reply_markup=menu.main_menu())


@router.callback_query(F.data == "testoff")
async def cb_test_off(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is None:
        await cb.answer("Тестовый режим уже выключен")
        return
    await cb.answer()
    await finish_test(cb.message, state)

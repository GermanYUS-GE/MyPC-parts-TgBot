"""Запуск бота: диспетчер, порядок обработчиков, ошибки, фоновые задачи."""
import asyncio
import logging
import socket
import sys
from collections import defaultdict

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, ErrorEvent

from bot import config
from bot.config import ALLOWED_IDS, LOCK_PORT, TOKEN
from bot.database import init_db
from bot.screens import (backups, batches, build_expenses, builds, capital, clients, corrections, debts, desk, forms,
                         history, menu, plans, purchases, quick_input, sales, search, sellers, stats, stock, testmode)


class OneAtATime(BaseMiddleware):
    """Действия одного пользователя обрабатываются строго по очереди,
    даже если нажать две кнопки подряд очень быстро."""
    def __init__(self):
        self.locks = defaultdict(asyncio.Lock)

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)
        async with self.locks[user.id]:
            return await handler(event, data)


fallback = Router()


# Последний обработчик: ловит старые кнопки, которые уже ничего не делают
@fallback.callback_query()
async def cb_unknown(cb: CallbackQuery):
    await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)


dp = Dispatcher()
dp.update.outer_middleware(OneAtATime())
dp.update.outer_middleware(testmode.TestModeMiddleware())
dp.callback_query.outer_middleware(testmode.TestButtonsMiddleware())

if ALLOWED_IDS:  # действует и на все экраны, подключённые ниже
    dp.message.filter(F.from_user.id.in_(ALLOWED_IDS))
    dp.callback_query.filter(F.from_user.id.in_(ALLOWED_IDS))

# Порядок важен: menu первым («📋 Меню» прерывает любой вопрос), quick_input ловит текст, который не ждал никто,
# fallback — кнопки, которые не узнал никто
for screen in (menu, testmode, stock, builds, sales, history, build_expenses, stats, forms, batches, purchases,
               capital, backups, clients, debts, plans, desk, corrections, sellers, search, quick_input):
    dp.include_router(screen.router)
dp.include_router(fallback)

ERROR_TEXT = "⚠️ Что-то сломалось, действие могло не выполниться. Проверь через «📋 Меню» внизу и попробуй ещё раз."
# Ответы Telegram, из-за которых человека беспокоить незачем: экран уже такой или кнопка нажата слишком давно
HARMLESS = ("message is not modified", "query is too old")


@dp.errors()
async def on_error(event: ErrorEvent):
    """Ошибка в любом обработчике: подробности в лог, человеку короткий ответ вместо молчания."""
    error, update = event.exception, event.update
    if isinstance(error, TelegramBadRequest) and any(text in str(error) for text in HARMLESS):
        logging.warning("Telegram: %s", error)
        return
    logging.error("Ошибка в обработчике", exc_info=error)
    try:
        if update.callback_query:
            await update.callback_query.answer(ERROR_TEXT, show_alert=True)
        elif update.message:
            await update.message.answer(ERROR_TEXT)
    except Exception as failed:  # нет связи с Telegram: ответить нечем, запись в логе уже есть
        logging.warning("Не получилось сообщить об ошибке: %s", failed)


def ensure_single_instance():
    """Занимает локальный порт. Если он занят, значит бот уже запущен в другом окне."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        raise SystemExit(
            "Бот уже запущен в другом окне консоли! Две копии бота мешают друг другу.\n"
            "Закрой все окна с ботом (или завершите python.exe в диспетчере задач) "
            "и запусти заново."
        )
    return sock


async def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN. Открой файл .env рядом с main.py и впиши токен после BOT_TOKEN=")
    # Логи в обычный вывод: Railway красит всё из потока ошибок в красный, даже INFO
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if len(ALLOWED_IDS) > 1:
        print(f"Доступ: {len(ALLOWED_IDS)} человек, владелец — первый id в OWNER_ID")
    lock = ensure_single_instance()  # переменную не удалять: порт держится, пока она жива
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    testmode.upgrade_test_copies()
    if not config.OWNER_ID:
        print("ВНИМАНИЕ: OWNER_ID не задан, бот отвечает всем, кто его найдёт.")
    print(f"База: {config.DB_PATH}")
    bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(testmode.TestLabelMiddleware())
    try:
        await bot.set_my_commands(menu.BOT_COMMANDS)  # список команд в меню Telegram (кнопка «/»)
    except Exception:
        logging.exception("Не получилось задать команды бота")
    await menu.announce_update(bot)
    backup_task = asyncio.create_task(backups.daily_backup(bot))
    reminder_task = asyncio.create_task(plans.reminder_loop(bot))
    print("Бот запущен. Остановить: Ctrl+C")
    try:
        await dp.start_polling(bot)
    finally:
        backup_task.cancel()
        reminder_task.cancel()
        lock.close()

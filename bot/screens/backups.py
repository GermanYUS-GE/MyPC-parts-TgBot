"""Резервная копия: закреплённый файл в чате, /backup, /restore, копии по дням."""
import asyncio
import logging
import sqlite3
from contextlib import closing

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InputMediaDocument, Message

from bot import config, dates
from bot.config import ALLOWED_IDS, BACKUP_HOUR
from bot.copies import (COPY_EVERY, COPY_KEEP, COPY_LIMITS, COPY_RE, auto_copy, base_summary, copies_every,
                        copies_keep, copies_on, copy_path, copy_text, db_snapshot, every_text, is_owner,
                        list_copies, swap_base)
from bot.database import TEST_DB, get_setting_text, set_setting
from bot.finance import ensure_snapshot
from bot.texts import plural
from bot.ui import btn, kb, page_rows, show
from bot.screens import debts, menu, testmode

router = Router()


def backup_key(chat_id):
    """В settings: id закреплённого сообщения с копией базы в этом чате (у каждого своё)."""
    return f"backup_msg:{chat_id}"


async def update_pinned_backup(bot, chat_id):
    """Тихий режим (с 0.8): свежий файл базы заменяет файл в закреплённом сообщении.
    Новых сообщений нет. Если сообщение удалили — присылает и закрепляет новое,
    если открепили — закрепляет снова. Ошибки Telegram пробрасывает наверх."""
    stamp = dates.now_dt()
    name = f"warehouse_{stamp.strftime('%Y-%m-%d_%H-%M')}.db"
    caption = (f"💾 <b>База на {stamp.strftime('%d.%m.%Y %H:%M')}</b>\n"
               f"Обновляется сама каждый день в {BACKUP_HOUR}:00.\n"
               "Восстановить: пришли этот файл боту с подписью /restore")
    file = BufferedInputFile(db_snapshot(), filename=name)
    saved = get_setting_text(backup_key(chat_id))
    if saved and saved.isdigit():
        edited = False
        try:
            await bot.edit_message_media(
                chat_id=chat_id, message_id=int(saved),
                media=InputMediaDocument(media=file, caption=caption))
            edited = True
        except TelegramBadRequest as e:
            # Сообщение удалили (или его уже нельзя менять) — делаем новое
            logging.info("Закреплённая копия в чате %s недоступна (%s), создаю новую", chat_id, e)
        if edited:
            try:
                chat = await bot.get_chat(chat_id)
                pinned = getattr(chat, "pinned_message", None)
                if pinned is None or pinned.message_id != int(saved):  # открепили — закрепляем снова
                    await bot.pin_chat_message(chat_id, int(saved), disable_notification=True)
            except TelegramBadRequest:
                logging.warning("Не получилось проверить закрепление копии в чате %s", chat_id)
            return
    sent = await bot.send_document(chat_id, file, caption=caption, disable_notification=True)
    set_setting(backup_key(chat_id), sent.message_id)
    await bot.pin_chat_message(chat_id, sent.message_id, disable_notification=True)
    # Telegram добавляет строку «бот закрепил сообщение» — это следующее сообщение, убираем его
    try:
        await bot.delete_message(chat_id, sent.message_id + 1)
    except TelegramBadRequest:
        pass


BACKUP_TEXT = (
    "💾 <b>Резервная копия</b>\n\n"
    "Вся база (детали, сборки, история, настройки) — один файл.\n"
    "Он лежит в <b>закреплённом сообщении</b> вверху чата 📌 и каждый день в "
    f"{BACKUP_HOUR}:00 тихо заменяется свежим — без новых сообщений.\n\n"
    "<b>Восстановить:</b> пришли сюда файл <code>.db</code> из копии, а в подписи к файлу "
    "напиши <code>/restore</code>. Текущая база перед заменой сохранится.\n\n"
    "<b>Копии по дням</b> хранятся на сервере: к любой можно вернуться кнопкой ниже (только владелец)."
)


@router.callback_query(F.data == "bk")
async def cb_backup_menu(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is not None:
        await cb.answer(testmode.NO_BACKUP_IN_TEST, show_alert=True)
        return
    await state.clear()
    await show(cb.message, BACKUP_TEXT,
               backup_menu(cb.message.chat.id), True)
    await cb.answer()


@router.callback_query(F.data == "bksend")
async def cb_backup_send(cb: CallbackQuery, bot: Bot):
    if TEST_DB.get() is not None:
        await cb.answer(testmode.NO_BACKUP_IN_TEST, show_alert=True)
        return
    try:
        await update_pinned_backup(bot, cb.message.chat.id)
    except Exception:
        logging.exception("Не получилось обновить копию базы")
        await cb.answer("❌ Не получилось обновить копию. Попробуй ещё раз чуть позже.", show_alert=True)
        return
    await cb.answer("✅ Копия обновлена — она в закреплённом сообщении 📌")


@router.message(Command("backup"))
async def cmd_backup(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await message.answer(testmode.NO_BACKUP_IN_TEST)
        return
    await state.clear()
    try:
        await update_pinned_backup(bot, message.chat.id)
        text = "✅ Копия базы обновлена — она в закреплённом сообщении 📌"
    except Exception:
        logging.exception("Не получилось обновить копию базы")
        text = "❌ Не получилось обновить копию базы. Попробуй ещё раз чуть позже."
    await message.answer(text + "\n\n" + menu.home_text(), reply_markup=menu.main_menu())


@router.message(F.document, F.caption, F.caption.startswith("/restore"))
async def on_restore(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await message.answer(testmode.NO_BACKUP_IN_TEST)
        return
    await state.clear()
    if not is_owner(message.from_user.id):
        await message.answer("Восстановить базу может только владелец бота (первый id в OWNER_ID).")
        return
    if message.document.file_size and message.document.file_size > 50 * 1024 * 1024:
        await message.answer("Файл слишком большой для базы склада.")
        return
    incoming = config.DATA_DIR / "warehouse.incoming.db"
    await bot.download(message.document, destination=incoming)
    try:
        with closing(sqlite3.connect(incoming)) as test:
            tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            parts = test.execute("SELECT COUNT(*) FROM parts").fetchone()[0] if "parts" in tables else None
    except sqlite3.DatabaseError:
        tables, parts = set(), None
    if parts is None or "builds" not in tables:
        incoming.unlink(missing_ok=True)
        await message.answer("Это не похоже на базу склада 🤔 Пришли файл .db из резервной копии.")
        return
    keep = swap_base(incoming)
    incoming.unlink(missing_ok=True)
    await message.answer(f"✅ База восстановлена: деталей в ней {parts}.\n"
                         f"Прежняя база сохранена: «💾 Резервная копия» → «🕓 Вернуться к дате», {copy_text(keep)}.")
    await message.answer(menu.home_text(), reply_markup=menu.main_menu())


async def daily_backup_once(bot):
    """Обновляет закреплённую копию у каждого пользователя. Если у кого-то не вышло,
    пишет ему обычное сообщение (если и это не выходит — только в лог)."""
    for chat_id in ALLOWED_IDS:
        try:
            await update_pinned_backup(bot, chat_id)
        except Exception:
            logging.exception("Не получилось обновить ежедневную копию в чате %s", chat_id)
            try:
                await bot.send_message(
                    chat_id, "⚠️ Не получилось обновить ежедневную копию базы. "
                             "Нажми «💾 Резервная копия» → «🔄 Обновить копию сейчас».")
            except Exception:
                logging.exception("Не получилось и предупредить чат %s", chat_id)


async def daily_backup(bot):
    """Раз в день в BACKUP_HOUR обновляет закреплённые копии. Не дублирует после перезапуска."""
    while True:
        try:
            ensure_snapshot()  # в начале месяца запомнить капитал
        except Exception:
            logging.exception("Не получилось запомнить капитал за месяц")
        try:
            auto_copy()
        except Exception:
            logging.exception("Не получилось сделать копию базы на сервере")
        try:
            now = dates.now_dt()
            today = now.date().isoformat()
            if ALLOWED_IDS and now.hour >= BACKUP_HOUR and get_setting_text("last_backup") != today:
                set_setting("last_backup", today)  # сразу: при ошибке не повторять каждые 10 минут
                await daily_backup_once(bot)
        except Exception:
            logging.exception("Ошибка ежедневной копии")
        await asyncio.sleep(600)


def backup_menu(user_id):
    rows = [[btn("🔄 Обновить копию сейчас", "bksend")]]
    if is_owner(user_id):
        rows.append([btn(f"🕓 Вернуться к дате ({len(list_copies())})", "bc:list:0")])
        rows.append([btn("⚙️ Настройки копий по дням", "bc:set")])
    return kb(rows + [[btn("⬅️ Назад", "home")]])


async def show_copy_settings(message, edit):
    on, every, keep, names = copies_on(), copies_every(), copies_keep(), [n for n in list_copies() if n.startswith("auto_")]
    lines = ["⚙️ <b>Копии по дням</b>", "",
             f"Сейчас: <b>{'включены ✅' if on else 'выключены ⛔️'}</b>",
             f"🔁 Делать: <b>{every_text(every)}</b> в {BACKUP_HOUR}:00",
             f"🗄 Хранить: <b>{plural(keep, 'день', 'дня', 'дней')}</b>",
             f"Последняя: {copy_text(names[0]) if names else 'ещё не было'} · всего {len(names)}", "",
             "<i>Копии лежат на сервере. Лишние удаляются, когда сделана новая. Если выключить, "
             "уже сделанные останутся. Закреплённый файл в чате работает отдельно.</i>"]

    def mark(n, current, text):
        return ("✅ " if n == current else "") + text

    rows = [[btn("⛔️ Выключить" if on else "✅ Включить", f"bc:on:{0 if on else 1}")],
            [btn(mark(n, every, "Каждый день" if n == 1 else f"Раз в {n} дн."), f"bc:every:{n}") for n in COPY_EVERY[:2]],
            [btn(mark(n, every, f"Раз в {n} дн."), f"bc:every:{n}") for n in COPY_EVERY[2:]],
            [btn(mark(n, keep, f"{n} дн."), f"bc:keep:{n}") for n in COPY_KEEP],
            [btn("✏️ Своё: как часто", "bc:own:every"), btn("✏️ Своё: хранить", "bc:own:keep")],
            [btn("⬅️ Назад", "bk")]]
    await show(message, "\n".join(lines), kb(rows), edit)


@router.callback_query(F.data.regexp(r"^bc:(set|on:[01]|list:\d+|(every|keep):\d{1,3}|own:(every|keep)|(ask|ok):(auto|before)_[\d_-]+)$"))
async def cb_copies(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is not None:
        await cb.answer(testmode.NO_BACKUP_IN_TEST, show_alert=True)
        return
    if not is_owner(cb.from_user.id):
        await cb.answer("Копиями базы управляет только владелец бота", show_alert=True)
        return
    _, action, *rest = cb.data.split(":")
    value = rest[0] if rest else ""
    if action == "own":
        text = ("Раз в сколько дней делать копию? Напиши число от 1 до 30." if value == "every"
                else "Сколько дней хранить копии? Напиши число от 1 до 365.")
        await debts.desk_ask(cb.message, state, "copies", f"⚙️ {text}", [[btn("❌ Отмена", "bc:set")]], True, what=value)
        await cb.answer()
        return
    await state.clear()
    if action in ("set", "on", "every", "keep"):
        if action != "set":
            if action != "on" and not 1 <= int(value) <= COPY_LIMITS[action]:
                await cb.answer("Кнопка устарела", show_alert=True)
                return
            set_setting(f"copies_{action}", int(value))
        await show_copy_settings(cb.message, True)
        await cb.answer(None if action == "set" else "Сохранено")
    elif action == "list":
        names = list_copies()
        part, nav = page_rows(names, int(value), "bc:list")
        text = "Выбери, к какой копии вернуться. Перед возвратом бот ещё раз спросит." if names else \
            "Копий пока нет: первая появится в течение 10 минут." if copies_on() else "Копий нет, они выключены в настройках."
        await show(cb.message, f"🕓 <b>Вернуться к дате</b>\n\n<i>{text}</i>",
                   kb([[btn(copy_text(n), f"bc:ask:{n}")] for n in part] + nav + [[btn("⬅️ Назад", "bk")]]), True)
        await cb.answer()
    else:
        found = COPY_RE.fullmatch(value) and copy_path(value).exists()
        inside = base_summary(copy_path(value)) if found else None
        if inside is None:
            await cb.answer("Этот файл испорчен, вернуться к нему нельзя" if found else "Этой копии уже нет", show_alert=True)
        elif action == "ask":
            await show(cb.message, f"🕓 <b>Вернуться к {copy_text(value)}?</b>\n\nВ копии: {inside}\n"
                       f"Сейчас: {base_summary(config.DB_PATH)}\n\n⚠️ Всё, что записано после этой копии, из базы пропадёт. "
                       "Текущая база сохранится и появится в этом же списке: к ней тоже можно вернуться.",
                       kb([[btn("✅ Да, вернуться", f"bc:ok:{value}")], [btn("❌ Отмена", "bc:list:0")]]), True)
            await cb.answer()
        else:
            keep = swap_base(copy_path(value))
            await show(cb.message, f"✅ База возвращена к {copy_text(value)}.\nВ ней: {inside}\n\n"
                       f"Прежняя база сохранена: {copy_text(keep)}.",
                       kb([[btn("🏠 Главное меню", "home")], [btn("🕓 К списку копий", "bc:list:0")]]), True)
            await cb.answer("Готово")

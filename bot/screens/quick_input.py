"""Обычное сообщение без вопроса бота: сумма денег или поиск."""
import re

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.finance import capital, list_money, money_started, record_money
from bot.parsing import parse_money, parse_note_money
from bot.texts import esc, money_text
from bot.ui import btn, kb, show
from bot.screens.capital import money_line
from bot.screens.search import FIX_PREFIX, found_count, search_all, show_found, suggest

router = Router()


# --- обычное сообщение: поиск или деньги (деньги с 0.9.2, поиск с 0.95) ---
# Срабатывает, только если бот сейчас ничего не спрашивает: ответы на вопросы ловят обработчики выше.
# Есть сумма («456», «456 бензин», «такси 20») -> бот спрашивает, что это. Суммы нет -> сразу поиск.
@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def on_free_text(message: Message, state: FSMContext):
    parsed, found = parse_money(message.text) or parse_note_money(message.text), search_all(message.text)
    if len(re.sub(r"\D", "", message.text)) >= 9 and re.fullmatch(r"\+?[\d\s()\-]+", message.text.strip()):
        parsed = None  # столько цифр — это номер телефона, а не деньги
        if not found_count(found):
            await show_found(message, message.text, found, edit=False)
            return
    if parsed is None or parsed[0] <= 0:
        if re.fullmatch(r"[\d.,\s]+", message.text):
            await message.answer("Не понял сумму 🤔 Чтобы записать деньги, напиши число, "
                                 "можно с пометкой: 456 или такси 20.")
            return
        await show_found(message, message.text, found, edit=False)
        return
    count = found_count(found)
    if not money_started():
        if count:
            await show_found(message, message.text, found, edit=False)
            return
        await message.answer("В базе такого нет. А чтобы записывать расходы и вложения, "
                             "сначала введи, сколько денег на руках сейчас.",
                             reply_markup=kb([[btn("▶️ Ввести деньги на руках", "capm:start")]]))
        return
    amount, note = parsed
    rows = [[btn("🧾 Расход бизнеса", "qm:biz"), btn("🔧 Доход за работу", "qm:srv")],
            [btn("➖ Личная трата", "qm:out"), btn("➕ Вложение", "qm:in")]]
    if count:
        rows.append([btn(f"🔍 Найти в базе ({count})", "qm:find")])
    elif note or (amount >= 1000 and amount % 50):  # «ртх 3600», «5060»: похоже на модель с ошибкой, а не на деньги
        rows += [[btn(f"🔍 Возможно, это {text}", FIX_PREFIX + text)] for text in suggest(message.text, 1)]
    rows.append([btn("❌ Отмена", "qm:no")])
    sent = await message.answer(
        f"💵 <b>{money_text(amount)}</b>" + (f" · {esc(note)}" if note else "") + "\n\nЧто это?",
        reply_markup=kb(rows))
    quick = dict((await state.get_data()).get("quick") or {})
    quick[sent.message_id] = (amount, note, message.text)  # у каждого вопроса своя сумма: можно несколько подряд
    await state.update_data(quick=quick)


@router.callback_query(F.data.startswith("qm:"))
async def cb_quick_money(cb: CallbackQuery, state: FSMContext):
    kind = cb.data.split(":")[1]
    quick = dict((await state.get_data()).get("quick") or {})
    parsed = quick.pop(cb.message.message_id, None)
    if kind == "no":
        await state.update_data(quick=quick)
        await show(cb.message, "Отменено, ничего не записано.", kb([[btn("🏠 Главное меню", "home")]]), True)
        await cb.answer()
        return
    if parsed is None or kind not in ("in", "out", "biz", "srv", "find"):
        await cb.answer("Вопрос устарел. Напиши ещё раз.", show_alert=True)
        return
    amount, note, text = parsed
    if kind == "find":
        await state.update_data(quick=quick)
        await show_found(cb.message, text, search_all(text), edit=True)
        await cb.answer()
        return
    error = record_money(kind, amount, note)
    if error:
        await cb.answer(error, show_alert=True)
        return
    await state.update_data(quick=quick)
    move, cap = list_money()[0], capital()
    await show(cb.message,
               f"✅ Записал\n{esc(money_line(move))}\n\n💵 Наличка: <b>{money_text(cap['cash'])}</b>\n"
               f"💰 Капитал: <b>{money_text(cap['total'])}</b>",
               kb([[btn("↩️ Удалить эту запись", f"capd:{move['id']}")],
                   [btn("💰 Капитал", "cap"), btn("🏠 Главное меню", "home")]]), True)
    await cb.answer("Записано")

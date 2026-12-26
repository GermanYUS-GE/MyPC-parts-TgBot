"""Ответы текстом для долгов, гарантии, планов и правки записанного."""
import re

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot import dates
from bot.copies import COPY_LIMITS, is_owner
from bot.database import TEST_DB, set_setting
from bot.debt_records import add_debt, get_debt, pay_debt, sale_day, sale_debt, set_warranty
from bot.finance import edit_move, get_move
from bot.parsing import parse_clock, parse_money, parse_note_money, parse_past_day, parse_term, parse_when
from bot.people import get_client, get_sale
from bot.plan_records import edit_plan, get_reminder
from bot.states import DeskForm
from bot.texts import cut, esc, money_text
from bot.ui import btn, remove_keyboard
from bot.screens.backups import show_copy_settings
from bot.screens.corrections import edit_sale_day, edit_sale_price, show_move
from bot.screens.debts import desk_ask, show_debt, show_sale
from bot.screens.plans import ask_plan_day, save_plan_day, show_plan

router = Router()


@router.message(DeskForm.waiting, F.text, ~F.text.startswith("/"))
async def on_desk_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step, key, client_id = data["step"], data.get("sale"), data.get("client_id")
    text = " ".join(message.text.split())
    sale = get_sale(key) if key else None
    debt = get_debt(data["debt_id"]) if "debt_id" in data else None
    move = get_move(data["move_id"]) if "move_id" in data else None
    plan = get_reminder(data["plan_id"]) if "plan_id" in data else None
    if (key and sale is None) or (client_id is not None and get_client(client_id) is None) or ("debt_id" in data and debt is None) \
            or ("move_id" in data and move is None) or ("plan_id" in data and plan is None):
        await state.clear()
        await message.answer("Этой записи уже нет. Открой раздел заново.")
        return
    parsed = parse_money(text) if step in ("paid", "debt", "back", "sprice", "move") else None
    if step == "move":
        parsed = parsed or parse_note_money(text)
    error, day, clock = None, None, None
    if step == "whose":
        error = "Выбери кнопкой выше, чьи это деньги."
    elif step in ("paid", "debt", "back", "sprice", "move") and parsed is None:
        error = "Не понял сумму 🤔 Напиши число, например 100."
    elif step in ("debt", "back", "move") and parsed[0] <= 0:
        error = "Сумма должна быть больше нуля."
    elif step == "paid" and parsed[0] > sale["price"]:
        error = f"Это больше цены продажи ({money_text(sale['price'])}). Напиши, сколько заплатили сразу."
    elif step == "back" and parsed[0] > debt["left"]:
        error = f"Осталось только {money_text(debt['left'])}. Напиши сумму поменьше."
    elif step == "warr":
        day = parse_term(text, sale_day(sale))
        if day is None:
            error = "Не понял срок 🤔 Напиши число дней, например 10, или дату позже дня продажи."
    elif step == "pday":
        when = parse_when(text)
        error = await save_plan_day(message, state, data, message.chat.id, when, edit=False) if when else \
            "Не понял день 🤔 Напиши не раньше сегодняшнего, например: завтра, 28.12 15:00 или до 29.12."
        if error is None:
            await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
            return
    elif step == "ptime":
        clock = parse_clock(text)
        if clock is None:
            error = "Не понял время 🤔 Напиши, например, 15:30."
        elif f"{plan['day']} {clock}" <= dates.now_dt().strftime("%Y-%m-%d %H:%M"):
            error = "Это время уже прошло. Напиши другое или сначала поменяй день."
    elif step == "sday":
        day = parse_past_day(text)
        error = edit_sale_day(key, day) if day else "Не понял дату 🤔 Напиши день не позже сегодняшнего, например 23.12."
    elif step == "sprice":
        error = edit_sale_price(key, parsed[0])
    elif step == "move":
        error = edit_move(move, *parsed)
    elif step == "copies":
        limit = COPY_LIMITS[data["what"]]
        if not is_owner(message.from_user.id) or TEST_DB.get() is not None:
            error = "Копиями базы управляет только владелец бота и не в тестовом режиме."
        elif not re.fullmatch(r"\d{1,3}", text) or not 1 <= int(text) <= limit:
            error = f"Напиши число от 1 до {limit}."
    elif step in ("ptext", "pedit") and len(text) > 500:
        error = "Слишком длинно: можно до 500 символов."
    if error:
        await message.answer(error)
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if step == "debt":
        amount, note = parsed
        await desk_ask(message, state, "whose", f"💳 {esc(get_client(client_id)['name'])} · <b>{money_text(amount)}</b>\n\nЧьи это деньги?",
                       [[btn("🤝 Мои личные: капитал не меняется", f"dt:own:{client_id}")],
                        [btn("💼 Бизнеса: из налички в «Мне должны»", f"dt:biz:{client_id}")],
                        [btn("❌ Отмена", f"k:card:{client_id}")]], False, client_id=client_id, amount=amount, note=note)
        return
    if step == "ptext":
        await ask_plan_day(message, state, False, text, todo=text, client_id=client_id)
        return
    await state.clear()
    if step == "paid":
        left = round(sale["price"] - parsed[0], 2)
        if left > 0 and get_client(sale["client_id"]) and sale_debt(key) is None:
            add_debt(sale["client_id"], "sale", left, cut(sale["title"], 60), key)
        await show_sale(message, key, edit=False)
    elif step in ("sday", "sprice"):  # уже записано при проверке выше
        await show_sale(message, key, edit=False)
    elif step == "move":
        await show_move(message, get_move(move["id"]), edit=False)
    elif step == "copies":
        set_setting(f"copies_{data['what']}", int(text))
        await show_copy_settings(message, edit=False)
    elif step == "warr":
        set_warranty(key, day.isoformat())
        await show_sale(message, key, edit=False)
    elif step == "back":
        pay_debt(debt["id"], parsed[0])
        await show_debt(message, debt["id"], edit=False)
    elif step in ("ptime", "pedit"):
        if step == "ptime":
            edit_plan(plan["id"], time=clock, deadline=0)
        else:
            edit_plan(plan["id"], text=text)
        await show_plan(message, plan["id"], edit=False)

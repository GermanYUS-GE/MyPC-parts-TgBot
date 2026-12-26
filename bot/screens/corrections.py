"""Правка цены и даты продажи и движений денег за прошлые месяцы."""
from contextlib import closing
from datetime import date, timedelta

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot import dates
from bot.database import db
from bot.dates import day_text
from bot.debt_records import WARRANTY_TERMS, delete_debt, sale_debt, set_warranty, warranty_end
from bot.finance import ensure_snapshot, get_move, is_past_move, shift_snapshots, start_moment
from bot.people import get_sale
from bot.texts import esc, money_text
from bot.ui import btn, kb, show
from bot.screens.capital import money_line, show_money_moves
from bot.screens.clients import sale_exists
from bot.screens.debts import desk_ask, show_sale

router = Router()


def set_sale_field(key, column, value):
    kind, item_id = key.split(":")
    if column not in ("sold_price", "sold_at"):
        raise ValueError(column)
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE {'parts' if kind == 'p' else 'builds'} SET {column} = ? WHERE id = ?", (value, int(item_id)))


def edit_sale_price(key, price):
    """Новая цена записанной продажи. Если есть долг, заплаченное не меняется, меняется долг.
    Возвращает текст ошибки или None."""
    sale, debt = get_sale(key), sale_debt(key)
    diff = round(price - sale["price"], 2)
    if not diff:
        return None
    is_open = debt is not None and debt["left"] > 0
    if is_open and debt["left"] + diff < 0:
        return (f"Клиент уже заплатил {money_text(sale['price'] - debt['left'] - debt['lost'])}, "
                f"цена не может быть меньше {money_text(sale['price'] - debt['left'])}.")
    ensure_snapshot()
    set_sale_field(key, "sold_price", round(price, 2))
    if is_open:
        amount = round(debt["amount"] + diff, 2)
        if amount <= 0:
            delete_debt(debt["id"])
        else:
            with closing(db()) as conn, conn:
                conn.execute("UPDATE debts SET amount = ? WHERE id = ?", (amount, debt["id"]))
    start = start_moment()
    if start and str(sale["at"]) < start:
        # Продано до начала учёта: деньги на руках тогда пересчитали вживую, они верные. Меняется только долг
        if is_open:
            shift_snapshots(diff, "day >=", "")
        else:
            with closing(db()) as conn, conn:
                conn.execute("UPDATE money SET delta = ROUND(delta - ?, 2) WHERE kind = 'start'", (diff,))
    else:
        shift_snapshots(diff, "day >", str(sale["at"])[:10])
    return None


def edit_sale_day(key, day):
    """Новая дата записанной продажи: прибыль переходит в другой месяц. Возвращает текст ошибки или None."""
    sale, start = get_sale(key), start_moment()
    old, new, clock = str(sale["at"])[:10], day.isoformat(), str(sale["at"])[11:16] or "12:00"
    if day > dates.now_dt().date():
        return "Эта дата ещё не наступила."
    if start:
        early = str(sale["at"]) < start
        if early and new > start[:10]:
            return f"Деньги бот считает с {day_text(start)}, а эта продажа была раньше. Поставить дату позже нельзя."
        if not early and new < start[:10]:
            return f"Деньги бот считает с {day_text(start)}. Более раннюю дату этой продаже поставить нельзя."
        if new == start[:10]:  # продажа должна остаться по ту же сторону от начала учёта
            clock = ("00:00" if clock >= start[11:] else clock) if early else max(clock, start[11:])
    ensure_snapshot()
    set_sale_field(key, "sold_at", f"{new} {clock}")
    profit = round(sale["price"] - sale["cost"], 2)
    if start and str(sale["at"]) < start:
        pass  # продажа до начала учёта есть в каждом снимке, её прибыль никуда не переходит
    elif new < old:
        shift_snapshots(profit, "day > ? AND day <=".replace("?", f"'{new}'"), old)
    elif new > old:
        shift_snapshots(-profit, "day > ? AND day <=".replace("?", f"'{old}'"), new)
    if sale["warranty"]:  # обычный срок считается со дня продажи; свою дату окончания не трогаем
        was = date.fromisoformat(old)
        for term in WARRANTY_TERMS:
            if sale["warranty"] == warranty_end(was, term).isoformat():
                set_warranty(key, warranty_end(day, term).isoformat())
                break
    return None


@router.callback_query(F.data.regexp(r"^se:(price|day):[pb]:\d+$") | F.data.regexp(r"^se:set:[pb]:\d+:[012]$"))
async def cb_sale_edit(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    action, key = bits[1], ":".join(bits[2:4])
    if not await sale_exists(cb, key):
        return
    sale = get_sale(key)
    cancel = [btn("❌ Отмена", f"k:sale:{key}")]
    if action == "price":
        await desk_ask(cb.message, state, "sprice",
                       f"💵 <b>{esc(sale['title'])}</b>\nСейчас продано за {money_text(sale['price'])}\n\n"
                       "За сколько продал на самом деле? Напиши цену.", [cancel], True, sale=key)
    elif action == "day":
        await desk_ask(cb.message, state, "sday",
                       f"📅 <b>{esc(sale['title'])}</b>\nСейчас дата продажи: {day_text(sale['at'])}\n\n"
                       "Когда продал? Нажми кнопку или напиши дату, например 23.12.",
                       [[btn("Сегодня", f"se:set:{key}:0"), btn("Вчера", f"se:set:{key}:1"),
                         btn("Позавчера", f"se:set:{key}:2")], cancel], True, sale=key)
    else:
        error = edit_sale_day(key, dates.now_dt().date() - timedelta(days=int(bits[4])))
        if error:
            await cb.answer(error, show_alert=True)
            return
        await state.clear()
        await show_sale(cb.message, key, edit=True)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^mv:(list|card|edit):\d+$"))
async def cb_move(cb: CallbackQuery, state: FSMContext):
    _, action, number = cb.data.split(":")
    if action == "list":
        await state.clear()
        await show_money_moves(cb.message, True, int(number))
        await cb.answer()
        return
    move = get_move(int(number))
    if move is None or (action == "edit" and move["kind"] == "fix"):
        await cb.answer("Этого движения уже нет", show_alert=True)
        return
    if action == "edit":
        await desk_ask(cb.message, state, "move",
                       f"{esc(money_line(move))}\n\nКакая сумма правильная? Можно с новой пометкой, например: 25 такси.",
                       [[btn("❌ Отмена", f"mv:card:{move['id']}")]], True, move_id=move["id"])
    else:
        await state.clear()
        await show_move(cb.message, move, True)
    await cb.answer()


async def show_move(message, move, edit):
    lines = ["📒 <b>Движение денег</b>", "", esc(money_line(move)), f"📅 {day_text(move['created_at'])}"]
    if is_past_move(move):
        lines += ["", "<i>Это прошлый месяц. После правки рост того месяца и капитал следующих пересчитаются.</i>"]
    row = [btn("🗑 Удалить", f"capd:{move['id']}")]
    if move["kind"] != "fix":
        row.insert(0, btn("✏️ Изменить", f"mv:edit:{move['id']}"))
    await show(message, "\n".join(lines), kb([row, [btn("⬅️ К движениям", "capl")]]), edit)

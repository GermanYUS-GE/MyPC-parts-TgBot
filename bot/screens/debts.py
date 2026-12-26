"""Долги, гарантия и итог продажи.

Кнопки: dt: — долги, wr: — гарантия, k:sale: — итог продажи, hc: — отменённые продажи."""
from contextlib import closing

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.database import db
from bot.dates import day_text
from bot.debt_records import (DEBT_KINDS, WARRANTY_TERMS, add_debt, cancel_text, debt_client, delete_debt,
                              get_debt, list_cancels, list_debts, pay_debt, sale_day, sale_debt, set_warranty,
                              warranty_end, warranty_line, write_off_debt)
from bot.finance import capital, owed
from bot.people import get_client, get_sale
from bot.states import DeskForm
from bot.texts import cut, esc, money_text, profit_text
from bot.ui import SALE_ARG, btn, client_cb, kb, page_rows, show
from bot.screens import clients

router = Router()


REMIND_DAYS = [(1, "Завтра"), (3, "3 дня"), (7, "Неделя"), (14, "2 недели"), (30, "Месяц")]


def erase_note(key):
    debt = sale_debt(key)
    return (f"\n<i>Долг {money_text(debt['left'])} останется за клиентом: {esc(debt_client(debt))}.</i>"
            if debt and debt["left"] > 0 else "")


def sale_extra_lines(sale):
    """Долг и гарантия в карточке продажи (пусто, если всё обычно)."""
    lines, debt = [], sale_debt(sale["key"])
    if debt and debt["left"] > 0:
        paid = sale["price"] - debt["left"] - debt["lost"]
        lines.append(f"💳 Долг: <b>{money_text(debt['left'])}</b> (заплачено {money_text(paid)})")
    elif debt and debt["lost"]:
        lines.append(f"💥 Долг списан: {money_text(debt['lost'])}")
    elif debt:
        lines.append(f"💳 Долг {money_text(debt['amount'])} возвращён")
    if sale["warranty"]:
        lines.append(warranty_line(sale["warranty"]))
    return lines


def sale_extra_rows(sale):
    debt, row = sale_debt(sale["key"]), []
    if debt:
        row.append(btn("✅ Долг вернули", f"dt:pay:{debt['id']}") if debt["left"] > 0
                   else btn("💳 Долг", f"dt:card:{debt['id']}"))
    elif get_client(sale["client_id"]) and sale["price"] > 0:
        row.append(btn("💳 Заплатили не всё", f"dt:sale:{sale['key']}"))
    return [row + [btn("🛡 Гарантия", f"wr:ask:{sale['key']}")],
            [btn("✏️ Изменить цену", f"se:price:{sale['key']}"), btn("📅 Другая дата", f"se:day:{sale['key']}")]]


async def show_sale(message, key, edit):
    """Итог продажи после вопроса «Кому?»."""
    sale = get_sale(key)
    extra = sale_extra_lines(sale)
    kind, item_id = key.split(":")
    row = [btn("💵 Открыть продажу", ("view:" if kind == "p" else "bld:") + item_id)]
    if get_client(sale["client_id"]):
        row.insert(0, btn("👤 К клиенту", f"k:card:{sale['client_id']}"))
    else:
        row.insert(0, btn("🔗 Указать покупателя", f"k:who:{key}"))
    await show(message, "\n".join(
        [f"✅ Продано: <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}",
         f"📅 {day_text(sale['at'])} · прибыль {profit_text(sale['price'] - sale['cost']) or '0'}",
         clients.buyer_line(sale["client_id"]), ""]
        + (extra or ["Заплатили всё, гарантии нет."])), kb(sale_extra_rows(sale) + [row]), edit)


async def desk_ask(message, state, step, text, rows, edit, **data):
    await clients.client_ask(message, state, step, text, rows, edit, **data)
    await state.set_state(DeskForm.waiting)


@router.callback_query(client_cb("sale", SALE_ARG))
async def cb_sale(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if await clients.sale_exists(cb, key):
        await state.clear()
        await show_sale(cb.message, key, edit=True)
        await cb.answer()


# --- гарантия ---
@router.callback_query(F.data.regexp(r"^wr:(ask|own|14d|1m|3m|no):[pb]:\d+$"))
async def cb_warranty(cb: CallbackQuery, state: FSMContext):
    _, action, key = cb.data.split(":", 2)
    if not await clients.sale_exists(cb, key):
        return
    sale = get_sale(key)
    back = [btn("⬅️ Назад", f"k:sale:{key}")]
    if action == "ask":
        await state.clear()
        rows = [[btn(title, f"wr:{term}:{key}") for term, title in WARRANTY_TERMS.items()],
                [btn("✏️ Свой срок", f"wr:own:{key}"), btn("Нет", f"wr:no:{key}")], back]
        now = warranty_line(sale["warranty"]) if sale["warranty"] else "🛡 Сейчас гарантии нет."
        await show(cb.message, f"💵 <b>{esc(sale['title'])}</b>\n{now}\n\nКакую гарантию даёшь? "
                               "<i>Срок считается со дня продажи.</i>", kb(rows), True)
    elif action == "own":
        await desk_ask(cb.message, state, "warr",
                       "🛡 Напиши срок гарантии: число дней, «2 месяца» или дату окончания, например 15.03.2027.",
                       [back], True, sale=key)
    else:
        await state.clear()
        start = sale_day(sale)
        end = warranty_end(start, action) if action in WARRANTY_TERMS else None
        set_warranty(key, end.isoformat() if end else None)
        await show_sale(cb.message, key, edit=True)
    await cb.answer()


# --- долги ---
def debt_line(d):
    note = f" · {d['note']}" if d["note"] else ""
    return f"{DEBT_KINDS[d['kind']]}: {money_text(d['left'])}{note}"


async def show_debt(message, debt_id, edit):
    d = get_debt(debt_id)
    lines = [f"💳 <b>Долг</b> · {esc(debt_client(d))}", "", DEBT_KINDS[d["kind"]] + (f" · {esc(d['note'])}" if d["note"] else ""),
             f"Было: {money_text(d['amount'])}  ({day_text(d['created_at'])})", f"Осталось: <b>{money_text(d['left'])}</b>"]
    if d["lost"]:
        lines.append(f"💥 Списано: {money_text(d['lost'])}")
    if d["kind"] == "own":
        lines.append("<i>В капитал бизнеса не входит.</i>")
    with closing(db()) as conn:
        pays = conn.execute("SELECT * FROM debt_pays WHERE debt_id = ? AND lost = 0 ORDER BY id DESC", (debt_id,)).fetchall()
    if pays:
        lines += ["", "Вернули:"] + [f"{day_text(p['created_at'])} · {money_text(p['amount'])}" for p in pays[:10]]
    rows = []
    if d["left"] > 0:
        rows += [[btn("✅ Долг вернули", f"dt:pay:{debt_id}")], [btn("💥 Не вернут, списать", f"dt:lost:{debt_id}")]]
    if pays and not d["lost"]:
        rows.append([btn("↩️ Убрать последний возврат", f"dt:undo:{debt_id}:{pays[0]['id']}")])
    if not d["lost"]:
        rows.append([btn("🗑 Записал по ошибке", f"dt:del:{debt_id}")])
    if get_client(d["client_id"]):
        rows.append([btn("⬅️ К клиенту", f"k:card:{d['client_id']}")])
    elif d["sale_key"]:
        rows.append([btn("⬅️ К продаже", f"k:sale:{d['sale_key']}")])
    await show(message, "\n".join(lines), kb(rows), edit)


@router.callback_query(F.data == "dt:list")
async def cb_debts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    debts = [d for d in list_debts() if d["left"] > 0]
    business, own = owed()
    lines = ["💳 <b>Кто должен</b>"]
    if debts:
        lines += ["", f"Бизнесу: <b>{money_text(business)}</b> <i>(входит в капитал)</i>",
                  f"Лично тебе: <b>{money_text(own)}</b> <i>(в капитал не входит)</i>"]
    else:
        lines += ["", "Никто ничего не должен 👍"]
    rows = [[btn(cut(f"{'🤝' if d['kind'] == 'own' else '💳'} {debt_client(d)} · {money_text(d['left'])}"
                     + (f" · {d['note']}" if d["note"] else ""), 100), f"dt:card:{d['id']}")] for d in debts[:50]]
    rows.append([btn("💰 Капитал", "cap"), btn("👥 Клиенты", "k:list:0")])
    await show(cb.message, "\n".join(lines), kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^dt:sale:[pb]:\d+$"))
async def cb_debt_sale(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if not await clients.sale_exists(cb, key):
        return
    sale = get_sale(key)
    client = get_client(sale["client_id"])
    if client is None or sale_debt(key):
        await cb.answer("Сначала укажи покупателя" if client is None else "Долг у этой продажи уже записан", show_alert=True)
        return
    await desk_ask(cb.message, state, "paid",
                   f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n👤 {esc(client['name'])}\n\n"
                   "Сколько заплатили сразу? Напиши сумму, 0 тоже можно. Остаток станет долгом.",
                   [[btn("❌ Отмена", f"k:sale:{key}")]], True, sale=key)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^dt:(new|cl):\d+$"))
async def cb_debt_client(cb: CallbackQuery, state: FSMContext):
    _, action, client_id = cb.data.split(":")
    client_id = int(client_id)
    if not await clients.client_exists(cb, client_id):
        return
    client = get_client(client_id)
    if action == "new":
        await desk_ask(cb.message, state, "debt",
                       f"💳 <b>{esc(client['name'])}</b>\n\nКакой долг записать? Напиши сумму, можно с пометкой.\n"
                       "<i>Например: 100 за ремонт</i>", [[btn("❌ Отмена", f"k:card:{client_id}")]], True, client_id=client_id)
        await cb.answer()
        return
    debts = [d for d in list_debts("d.client_id = ?", client_id) if d["left"] > 0]
    if not debts:
        await cb.answer("Долгов уже нет", show_alert=True)
    elif len(debts) == 1:
        await ask_debt_back(cb.message, state, debts[0])
        await cb.answer()
    else:
        await state.clear()
        await show(cb.message, f"💳 <b>{esc(client['name'])}</b>\n\nКакой долг вернули?",
                   kb([[btn(cut(debt_line(d), 100), f"dt:pay:{d['id']}")] for d in debts[:50]]
                      + [[btn("⬅️ К клиенту", f"k:card:{client_id}")]]), True)
        await cb.answer()


async def ask_debt_back(message, state, debt):
    await desk_ask(message, state, "back",
                   f"💳 <b>{esc(debt_client(debt))}</b>\n{esc(debt_line(debt))}\n\n"
                   f"Осталось {money_text(debt['left'])}. Сколько вернули? Нажми кнопку или напиши сумму.",
                   [[btn(f"Всё: {money_text(debt['left'])}", f"dt:all:{debt['id']}")],
                    [btn("❌ Отмена", f"dt:card:{debt['id']}")]], True, debt_id=debt["id"])


@router.callback_query(F.data.regexp(r"^dt:(own|biz):\d+$"))
async def cb_debt_whose(cb: CallbackQuery, state: FSMContext):
    _, kind, client_id = cb.data.split(":")
    client_id, data = int(client_id), await state.get_data()
    if data.get("step") != "whose" or data.get("client_id") != client_id:  # второе нажатие не создаст второй долг
        await cb.answer("Кнопка устарела. Открой клиента заново", show_alert=True)
        return
    if not await clients.client_exists(cb, client_id):
        return
    if kind == "biz":
        cap = capital()
        if cap is None or data["amount"] > cap["cash"]:
            await cb.answer("Сначала введи деньги на руках в «💰 Капитал»." if cap is None else
                            f"В наличке только {money_text(cap['cash'])}.", show_alert=True)
            return
    await state.clear()
    add_debt(client_id, kind, data["amount"], data["note"])
    await clients.show_client(cb.message, client_id, edit=True)
    await cb.answer("Долг записан")


@router.callback_query(F.data.regexp(r"^dt:(card|pay|all|lost|lostok|del|delok):\d+$") | F.data.regexp(r"^dt:undo:\d+:\d+$"))
async def cb_debt(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    action, debt_id = bits[1], int(bits[2])
    d = get_debt(debt_id)
    if d is None or (action in ("pay", "all", "lost", "lostok") and d["left"] <= 0):
        await cb.answer("Этого долга уже нет" if d is None else "Этот долг уже закрыт", show_alert=True)
        return
    if action == "pay":
        await ask_debt_back(cb.message, state, d)
        await cb.answer()
        return
    await state.clear()
    note = None
    if action == "all":
        pay_debt(debt_id, d["left"])
        note = "Долг закрыт"
    elif action == "undo":
        with closing(db()) as conn, conn:
            conn.execute("DELETE FROM debt_pays WHERE id = ? AND debt_id = ? AND lost = 0", (int(bits[3]), debt_id))
        note = "Возврат убран"
    elif action == "lostok":
        write_off_debt(d)
        note = "Долг списан"
    elif action in ("lost", "del"):
        own = d["kind"] == "own"
        if action == "lost":
            text = f"Списать долг {money_text(d['left'])}? Это нельзя отменить.\n" + (
                "Капитал бизнеса не изменится." if own else "Капитал уменьшится на эту сумму, наличка останется прежней.")
        else:
            text = "Удалить запись о долге?\n" + (
                "Капитал бизнеса не изменится." if own else "Бот будет считать, что эти деньги у тебя на руках.")
        await show(cb.message, f"💳 {esc(debt_client(d))}\n\n{text}",
                   kb([[btn("✅ Да", f"dt:{action}ok:{debt_id}"), btn("Отмена", f"dt:card:{debt_id}")]]), True)
        await cb.answer()
        return
    elif action == "delok":
        if d["lost"]:
            await cb.answer("Этот долг уже списан", show_alert=True)
            return
        delete_debt(debt_id)
        if get_client(d["client_id"]):
            await clients.show_client(cb.message, d["client_id"], edit=True)
        else:
            await clients.show_clients(cb.message, True)
        await cb.answer("Запись удалена")
        return
    await show_debt(cb.message, debt_id, edit=True)
    await cb.answer(note)


# --- отменённые продажи ---
@router.callback_query(F.data.regexp(r"^hc:\d+$"))
async def cb_cancels(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    items = list_cancels()
    part, nav = page_rows(items, int(cb.data.split(":")[1]), "hc")
    lines = ["↩️ <b>Отменённые продажи</b>", f"Всего: {len(items)}"]
    for c in part:
        client = get_client(c["client_id"])
        lines += ["", f"{day_text(c['created_at'])} {esc(cancel_text(c))}",
                  f"<i>Продано {day_text(c['sold_at'])}" + (f" · 👤 {esc(client['name'])}" if client else "") + "</i>"]
    await show(cb.message, "\n".join(lines), kb(nav + [[btn("⬅️ Назад", "hist")]]), True)
    await cb.answer()

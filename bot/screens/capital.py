"""Экран капитала, движения денег, рост по месяцам, залежавшееся."""
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.catalog import CATEGORIES
from bot.config import HISTORY_LIMIT, STALE_CHOICES
from bot.database import set_setting
from bot.dates import MONTHS, date_text, day_text
from bot.finance import (MONEY_KINDS, MONEY_REMOVABLE, add_money, assets, capital, capital_months,
                         delete_move, ensure_snapshot, get_move, is_past_move, list_money, money_started,
                         owed, record_money, start_money)
from bot.parsing import parse_money, parse_note_money, parse_value
from bot.pricing import build_days, part_days, pct, stale_days, target_margin
from bot.states import MARGIN_FIELD, MoneyForm
from bot.storage import build_costs, build_parts, list_builds, list_parts
from bot.texts import cut, esc, money_text, part_label, part_price, profit_text
from bot.ui import btn, icon_btn, kb, page_rows, remove_keyboard, show

router = Router()


def month_title(month):
    year, number = month.split("-")
    return f"{MONTHS[int(number) - 1].capitalize()} {year}"


def growth_text(row):
    text = profit_text(row["growth"]) or "0"
    if row["start"] > 0:
        text += f" ({pct(row['growth'] / row['start'] * 100, sign=True)})"
    return text


def outside_text(row):
    bits = []
    if row["in"]:
        bits.append(f"вложено {money_text(row['in'])}")
    if row["out"]:
        bits.append(f"ушло {money_text(-row['out'])}")
    if row["fix"]:
        bits.append(f"поправки {profit_text(row['fix'])}")
    return " · ".join(bits)


async def show_capital(message, edit):
    ensure_snapshot()
    cap = capital()
    a = cap or assets()
    stock = f"🧩 Склад по закупке: {money_text(a['stock'])} ({a['stock_count']} шт.)"
    builds = f"🛠 Сборки, детали и расходы: {money_text(a['builds'])} ({a['builds_count']} шт.)"
    if cap is None:
        lines = ["💰 <b>Капитал</b>", "", stock, builds, "",
                 "Чтобы считать капитал, один раз введи, сколько денег у бизнеса на руках сейчас. "
                 "Дальше бот сам вычтет новые покупки и расходы и прибавит продажи."]
        rows = [[btn("▶️ Ввести деньги на руках", "capm:start")]]
    else:
        lines = [f"💰 <b>Капитал: {money_text(cap['total'])}</b>", "",
                 f"💵 Деньги на руках: <b>{money_text(cap['cash'])}</b>"]
        if cap["owed"]:
            lines.append(f"💳 Мне должны: <b>{money_text(cap['owed'])}</b>")
        lines += [stock, builds]
        if cap["cash"] < 0:
            lines.append("⚠️ Денег меньше нуля: пересчитай и нажми «✏️ Поправить сумму» "
                         "или запиши вложение.")
        month = capital_months()[-1]
        lines += ["", f"📈 {month_title(month['month'])}, рост с {day_text(month['day'])}: "
                      f"<b>{growth_text(month)}</b>"]
        if outside_text(month):
            lines.append(f"<i>Отдельно от роста: {outside_text(month)}</i>")
        if month["biz"]:
            lines.append(f"🧾 Расходы бизнеса: {money_text(month['biz'])} <i>(в росте уже вычтены)</i>")
        if month["srv"]:
            lines.append(f"🔧 Доход за работу: {money_text(month['srv'])} <i>(в росте уже учтён)</i>")
        rows = [
            [btn("🧾 Расход бизнеса", "capm:biz")],
            [btn("➖ Личная трата", "capm:out"), btn("➕ Вложение", "capm:in")],
            [btn("✏️ Поправить сумму", "capm:fix")],
            [btn("📒 Движения денег", "capl"), btn("📆 По месяцам", "caph")],
        ]
    business, own = owed()
    if own:
        lines += ["", f"🤝 Лично мне должны: {money_text(own)} <i>(не в капитале)</i>"]
    if business or own:
        rows.append([btn("💳 Кто должен", "dt:list")])
    if a["no_price"]:
        lines.append(f"<i>Записей без цены закупки: {a['no_price']}, считаются за 0</i>")
    rows.append([btn(f"🐌 Залежалось (от {stale_days()} дн.)", "stale")])
    rows.append([btn(f"🎯 Целевая маржа: {pct(target_margin())}", "capm:margin")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, "\n".join(lines), kb(rows), edit)


@router.message(Command("capital"))
async def cmd_capital(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_capital(message, edit=False)


@router.callback_query(F.data == "cap")
async def cb_capital(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_capital(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("capm:"))
async def cb_money_ask(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    kind = cb.data.split(":")[1]
    cap = capital()
    if kind != "margin" and (kind == "start") != (cap is None):
        await cb.answer("Кнопка устарела", show_alert=True)
        await show_capital(cb.message, edit=True)
        return
    cash = f"Сейчас на руках: {money_text(cap['cash'])}\n\n" if cap else ""
    note = "Можно сразу с пометкой.\n<i>Например: 200 на ремонт машины</i>"
    text = {
        "start": "🏁 <b>Деньги на руках</b>\n\nСколько денег у бизнеса сейчас, без стоимости деталей? "
                 "Напиши число (0 тоже можно).\n<i>Например: 1200</i>",
        "biz": f"🧾 <b>Расход бизнеса</b>\n{cash}Такси, доставка, инструменты: уменьшает рост капитала.\n"
               "Сколько потратил? Можно сразу с пометкой.\n<i>Например: такси 20</i>",
        "out": f"➖ <b>Личная трата</b>\n{cash}Сколько денег ушло? {note}",
        "in": f"➕ <b>Вложение</b>\n{cash}Сколько денег пришло? {note}",
        "fix": f"✏️ <b>Поправить сумму</b>\n{cash}Сколько денег на руках на самом деле? "
               "Разницу бот запишет как поправку.\n<i>Например, если добавил деталь, "
               "которую купил ещё до начала учёта денег.</i>",
        "margin": f"🎯 <b>Целевая маржа</b>\nСейчас: {pct(target_margin())}\n\n"
                  "Под неё бот подсказывает цену продажи. Маржа — доля прибыли в цене: "
                  "купил за 50, продал за 75, маржа 33%.\nНапиши процент от 1 до 90.",
    }.get(kind)
    if text is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.set_state(MoneyForm.waiting)
    await state.update_data(kind=kind, prompt_id=cb.message.message_id)
    await show(cb.message, text, kb([[btn("❌ Отмена", "cap")]]), True)
    await cb.answer()


@router.message(MoneyForm.waiting, F.text, ~F.text.startswith("/"))
async def on_money(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    kind = data["kind"]
    if kind == "margin":
        value = parse_value(MARGIN_FIELD, "number", message.text.replace("%", ""))
        if value is None:
            await message.answer("Напиши процент от 1 до 90, например 25.")
            return
        set_setting("target_margin", value)
    else:
        parsed = parse_money(message.text) or parse_note_money(message.text)
        if parsed is None or (kind in ("in", "out", "biz") and parsed[0] <= 0):
            await message.answer("Не понял сумму 🤔 Напиши число, например 200.")
            return
        amount, note = parsed
        cap = capital()
        if kind == "start":
            start_money(amount)
        elif kind in ("in", "out", "biz"):
            error = record_money(kind, amount, note)
            if error:
                await message.answer(error)
                return
        elif cap is not None and round(amount - cap["cash"], 2):
            ensure_snapshot()
            add_money("fix", amount - cap["cash"], note)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_capital(message, edit=False)


def money_line(move):
    amount = money_text(move["amount"]) if move["kind"] == "start" else profit_text(move["amount"])
    return f"{MONEY_KINDS[move['kind']]}: {amount}" + (f" · {move['note']}" if move["note"] else "")


async def show_money_moves(message, edit, page=0):
    ensure_snapshot()
    moves = [m for m in list_money() if m["kind"] in MONEY_KINDS]
    part, nav = page_rows(moves, page, "mv:list")
    lines = ["📒 <b>Движения денег</b>", "<i>Покупки и продажи бот учитывает сам, здесь их нет.</i>", ""]
    lines += [f"{date_text(m['created_at'])} · {esc(money_line(m))}" for m in part]
    rows = [[btn(cut(f"✏️ {day_text(m['created_at'])[:5]} {money_line(m)}", 100), f"mv:card:{m['id']}")]
            for m in part if m["kind"] in MONEY_REMOVABLE]
    if rows:
        lines += ["", "Ошибка? Нажми на движение, чтобы изменить или удалить его."]
    await show(message, "\n".join(lines), kb(rows + nav + [[btn("⬅️ Назад", "cap")]]), edit)


@router.callback_query(F.data == "capl")
async def cb_money_moves(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_money_moves(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("capd:") | F.data.startswith("capdok:"))
async def cb_money_delete(cb: CallbackQuery):
    action, move_id = cb.data.split(":")
    move = get_move(int(move_id))
    if move is None:
        await cb.answer("Этого движения уже нет", show_alert=True)
        return
    if action == "capd":
        await show(cb.message, f"Удалить движение?\n{esc(money_line(move))}\n\nДеньги на руках пересчитаются."
                   + (" Рост того месяца и капитал следующих тоже." if is_past_move(move) else ""),
                   kb([[btn("🗑 Да, удалить", f"capdok:{move_id}"), btn("Отмена", f"mv:card:{move_id}")]]), True)
        await cb.answer()
        return
    delete_move(move)
    await cb.answer("Удалено")
    await show_money_moves(cb.message, edit=True)


@router.callback_query(F.data == "caph")
async def cb_capital_months(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    ensure_snapshot()
    months = capital_months() if money_started() else []
    lines = ["📆 <b>Капитал по месяцам</b>",
             "<i>Рост без вложений, взятых денег и поправок.</i>"]
    for row in reversed(months[-12:]):
        lines += ["", f"<b>{month_title(row['month'])}</b>: {growth_text(row)}",
                  f"{money_text(row['start'])} → {money_text(row['end'])}"]
        if row["biz"]:
            lines.append(f"🧾 расходы бизнеса {money_text(row['biz'])}")
        if row["srv"]:
            lines.append(f"🔧 доход за работу {money_text(row['srv'])}")
        if outside_text(row):
            lines.append(outside_text(row))
    if not months:
        lines += ["", "Пока пусто: сначала введи деньги на руках."]
    await show(cb.message, "\n".join(lines), kb([[btn("⬅️ Назад", "cap")]]), True)
    await cb.answer()


# --- залежавшееся ---
def stale_items():
    """(дней, сумма, подпись, кнопка) для деталей и сборок старше порога, самые старые первыми,
    и сколько записей на складе без даты поступления."""
    limit, items, undated = stale_days(), [], 0
    for cat_key in CATEGORIES:
        for p in list_parts(cat_key):
            days = part_days(p)
            if days is None:
                undated += 1
            elif days >= limit:
                items.append((days, part_price(p) or 0, part_label(p), cat_key, f"view:{p['id']}"))
    for b in list_builds():
        parts = build_parts(b["id"])
        days = build_days(b, parts)
        if days is not None and days >= limit:
            costs = build_costs(b["id"], parts)
            items.append((days, costs["parts"] + costs["expenses"], b["name"], None, f"bld:{b['id']}"))
    return sorted(items, key=lambda i: -i[0]), undated


async def show_stale(message, edit):
    items, undated = stale_items()
    lines = [f"🐌 <b>Залежалось: {stale_days()} дн. и больше</b>", ""]
    if items:
        lines += [f"Позиций: {len(items)}", f"В них денег: <b>{money_text(sum(i[1] for i in items))}</b>"]
        if len(items) > HISTORY_LIMIT:
            lines.append(f"<i>Показаны {HISTORY_LIMIT} самых старых.</i>")
    else:
        lines.append("Ничего не залежалось 👍")
    if undated:
        lines.append(f"<i>Без даты поступления: {undated}, их срок неизвестен.</i>")
    rows = []
    for days, cost, label, cat_key, data in items[:HISTORY_LIMIT]:
        text = f"{days} дн. · {label} · {money_text(cost)}"
        rows.append([icon_btn(cat_key, text, data) if cat_key else btn(f"🛠 {text}", data)])
    rows.append([btn(f"• {n} дн." if n == stale_days() else f"{n} дн.", f"staleset:{n}")
                 for n in STALE_CHOICES])
    rows.append([btn("⬅️ Назад", "cap")])
    await show(message, "\n".join(lines), kb(rows), edit)


@router.callback_query(F.data == "stale")
async def cb_stale(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_stale(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("staleset:"))
async def cb_stale_set(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    days = int(cb.data.split(":")[1])
    if days in STALE_CHOICES:
        set_setting("stale_days", days)
    await show_stale(cb.message, edit=True)
    await cb.answer()

"""История продаж."""
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.catalog import CATEGORIES
from bot.config import HISTORY_LIMIT
from bot.debt_records import detach_sale_debt, list_cancels
from bot.finance import delete_keeping_cash
from bot.pricing import margin_text, pct
from bot.storage import (build_parts, delete_part, delete_sold_build, get_build, get_part, list_sold_builds,
                         list_sold_parts)
from bot.texts import esc, money_text, part_price, profit_text, title_in_build
from bot.ui import btn, icon_btn, kb, show
from bot.screens.debts import erase_note

router = Router()


def history_menu():
    return kb([
        [btn("🧩 История комплектующих", "hp")],
        [btn("🛠 История сборок", "hb")],
        [btn("🛒 Покупки целиком", "lots")],
        [btn("📊 Статистика", "st")],
    ] + ([[btn("↩️ Отменённые продажи", "hc:0")]] if list_cancels() else []) + [
        [btn("⬅️ Назад", "home")],
    ])


def history_summary(items):
    """items: список (себестоимость, цена продажи)."""
    cost = sum(c for c, _ in items)
    revenue = sum(s for _, s in items)
    return [
        f"Продано: {len(items)}",
        f"Себестоимость: {money_text(cost)}",
        f"Выручка: {money_text(revenue)}",
        f"Прибыль: <b>{profit_text(revenue - cost)}</b>",
        margin_text(cost, revenue),
    ]


def history_label(name, cost, sold_price):
    margin = f" · {pct((sold_price - cost) / sold_price * 100)}" if sold_price > 0 else ""
    return f"{name} · {money_text(cost)} → {money_text(sold_price)} ({profit_text(sold_price - cost)}{margin})"


async def show_history_parts(message, edit):
    parts = list_sold_parts()
    items = [(part_price(p) or 0, p["sold_price"]) for p in parts]
    text = "🧩 <b>История комплектующих</b>\n\n" + "\n".join(history_summary(items))
    text += "\n\n<i>Кнопка: название · себестоимость → цена продажи (прибыль · маржа)</i>"
    if not parts:
        text = "🧩 <b>История комплектующих</b>\n\nПока ничего не продано."
    elif len(parts) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(parts)}. В итогах учтены все.</i>"
    rows = []
    for p in parts[:HISTORY_LIMIT]:
        cat = CATEGORIES.get(p["cat"], {"icon": "•"})
        label = history_label(title_in_build(p), part_price(p) or 0, p["sold_price"])
        rows.append([icon_btn(p["cat"], label, f"view:{p['id']}") if p["cat"] in CATEGORIES
                     else btn(label, f"view:{p['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, text, kb(rows), edit)


async def show_history_builds(message, edit):
    builds = list_sold_builds()
    items = [((b["cost"] or 0), (b["sold_price"] or 0)) for b in builds]
    text = "🛠 <b>История сборок</b>\n\n" + "\n".join(history_summary(items))
    text += "\n\n<i>Кнопка: название · себестоимость → цена продажи (прибыль · маржа)</i>"
    if not builds:
        text = "🛠 <b>История сборок</b>\n\nПока ни одна сборка не продана."
    elif len(builds) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(builds)}. В итогах учтены все.</i>"
    rows = []
    for b in builds[:HISTORY_LIMIT]:
        label = history_label(b["name"], b["cost"] or 0, b["sold_price"] or 0)
        rows.append([btn(label, f"bld:{b['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, text, kb(rows), edit)


# --- история ---
@router.callback_query(F.data == "hist")
async def cb_history(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, "📜 <b>История и статистика</b>\n\nЧто показать?", history_menu(), True)
    await cb.answer()


@router.callback_query(F.data == "hp")
async def cb_history_parts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_history_parts(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data == "hb")
async def cb_history_builds(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_history_builds(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("hdel:"))
async def cb_history_delete(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    name = esc(str(part["data"].get("name", "—")))
    await show(
        cb.message,
        f"Стереть «{name}» из истории?\nДеталь исчезнет совсем, и из итогов тоже. Это нельзя отменить."
        "\n<i>Деньги на руках не изменятся. Если продажи не было, сначала отмени её.</i>"
        + erase_note(f"p:{part_id}"),
        kb([[btn("🗑 Да, стереть", f"hdelok:{part_id}"), btn("Отмена", f"view:{part_id}")]]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("hdelok:"))
async def cb_history_delete_ok(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    detach_sale_debt(f"p:{part_id}")
    delete_keeping_cash(lambda: delete_part(part_id), "hist", "")
    await cb.answer("Стёрто")
    await show_history_parts(cb.message, edit=True)


@router.callback_query(F.data.startswith("bhdel:"))
async def cb_history_build_delete(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Не найдено", show_alert=True)
        return
    count = len(build_parts(build_id))
    await show(
        cb.message,
        f"Стереть «{esc(build['name'])}» из истории?\n"
        f"Сборка и все её детали ({count} шт.) исчезнут совсем, и из итогов тоже. "
        "Это нельзя отменить."
        "\n<i>Деньги на руках не изменятся. Если продажи не было, сначала отмени её.</i>"
        + erase_note(f"b:{build_id}"),
        kb([[btn("🗑 Да, стереть", f"bhdelok:{build_id}"), btn("Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("bhdelok:"))
async def cb_history_build_delete_ok(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Не найдено", show_alert=True)
        return
    detach_sale_debt(f"b:{build_id}")
    delete_keeping_cash(lambda: delete_sold_build(build_id), "hist", "")
    await cb.answer("Стёрто")
    await show_history_builds(cb.message, edit=True)

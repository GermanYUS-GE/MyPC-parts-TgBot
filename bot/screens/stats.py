"""Статистика по периодам."""
import json
from contextlib import closing
from datetime import date, timedelta

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.database import db
from bot.dates import MONTHS, MONTHS_GEN, month_bounds, today_local, week_bounds
from bot.pricing import build_days, margin_text, part_days
from bot.storage import build_parts, list_sold_builds, list_sold_parts
from bot.texts import money_text, profit_text
from bot.ui import btn, kb, show

router = Router()


def sales_in(start, end):
    """Продажи за период (включительно): сборки и отдельные детали."""
    a, b = start.isoformat(), end.isoformat()
    with closing(db()) as conn:
        builds = conn.execute(
            "SELECT cost, sold_price FROM builds WHERE status = 'sold' "
            "AND substr(sold_at, 1, 10) BETWEEN ? AND ?", (a, b)).fetchall()
        parts = conn.execute(
            "SELECT data, sold_price FROM parts WHERE sold_price IS NOT NULL AND build_id IS NULL "
            "AND substr(sold_at, 1, 10) BETWEEN ? AND ?", (a, b)).fetchall()
    b_items = [((r["cost"] or 0.0), (r["sold_price"] or 0.0)) for r in builds]
    p_items = []
    for r in parts:
        price = json.loads(r["data"]).get("price")
        p_items.append((price if isinstance(price, (int, float)) else 0.0, r["sold_price"] or 0.0))
    return b_items, p_items


def money_in(kind, start, end):
    """Сумма движений одного вида за период. start=None: с самого начала."""
    with closing(db()) as conn:
        total = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM money WHERE kind = ? "
            "AND substr(created_at, 1, 10) BETWEEN ? AND ?",
            (kind, start.isoformat() if start else "", end.isoformat())).fetchone()[0]
    return round(total, 2)


def sale_days_in(start, end):
    """Сроки продаж за период в днях (только где известна дата поступления)."""
    a, b = start.isoformat(), end.isoformat()
    days = [part_days(p) for p in list_sold_parts() if a <= str(p["sold_at"])[:10] <= b]
    days += [build_days(x, build_parts(x["id"])) for x in list_sold_builds()
             if a <= str(x["sold_at"])[:10] <= b]
    return [d for d in days if d is not None]


def first_sale_day():
    with closing(db()) as conn:
        r1 = conn.execute("SELECT MIN(substr(sold_at, 1, 10)) FROM builds WHERE status = 'sold'").fetchone()[0]
        r2 = conn.execute("SELECT MIN(substr(sold_at, 1, 10)) FROM parts "
                          "WHERE sold_price IS NOT NULL AND build_id IS NULL").fetchone()[0]
    days = [d for d in (r1, r2) if d]
    return date.fromisoformat(min(days)) if days else None


def stat_block(title, items):
    cost = sum(c for c, _ in items)
    revenue = sum(s for _, s in items)
    return [
        f"{title}: продано {len(items)}",
        f"   Выручка {money_text(revenue)} · себестоимость {money_text(cost)} · "
        f"прибыль <b>{profit_text(revenue - cost)}</b>",
    ] + ([f"   {margin_text(cost, revenue)}"] if items else [])


def period_title(mode, start, end):
    if mode == "m":
        return f"{MONTHS[start.month - 1].capitalize()} {start.year}"
    if mode == "w":
        if start.month == end.month:
            return f"{start.day}–{end.day} {MONTHS_GEN[end.month - 1]} {end.year}"
        return f"{start.day} {MONTHS_GEN[start.month - 1]} – {end.day} {MONTHS_GEN[end.month - 1]} {end.year}"
    return "всё время"


async def show_stats(message, mode, anchor, edit):
    """mode: m (месяц), w (неделя), a (всё время). anchor: дата внутри периода."""
    first = first_sale_day()
    today = today_local()
    if mode == "m":
        start, end = month_bounds(anchor.year, anchor.month)
    elif mode == "w":
        start, end = week_bounds(anchor - timedelta(days=anchor.weekday()))
    else:
        start, end = (first or today), today
    b_items, p_items = sales_in(start, end)
    all_items = b_items + p_items

    lines = [f"📊 <b>Статистика · {period_title(mode, start, end)}</b>", ""]
    if first is None:
        lines.append("Продаж пока нет. Как только продашь деталь или сборку, они появятся здесь.")
    elif not all_items:
        lines.append("За этот период продаж нет.")
    else:
        lines += stat_block("🛠 Сборки", b_items)
        lines += stat_block("🧩 Комплектующие по отдельности", p_items)
        lines.append("")
        cost = sum(c for c, _ in all_items)
        revenue = sum(s for _, s in all_items)
        lines += [
            "<b>Итого</b>",
            f"Выручка: {money_text(revenue)}",
            f"Себестоимость: {money_text(cost)}",
            f"Прибыль: <b>{profit_text(revenue - cost)}</b>",
            margin_text(cost, revenue),
        ]
        days = sale_days_in(start, end)
        if days:
            lines.append(f"⏱ Средний срок продажи: {round(sum(days) / len(days))} дн.")
    since = None if mode == "a" else start
    spent, service = -money_in("biz", since, end), money_in("srv", since, end)
    if spent or service:
        lines.append("")
        if service:
            lines.append(f"🔧 Услуги: +{money_text(service)}")
        if spent:
            lines.append(f"🧾 Расходы бизнеса: {money_text(spent)}")
        total = sum(s - c for c, s in all_items) + service - spent
        lines.append(f"Прибыль с их учётом: <b>{profit_text(total) or '0'}</b>")

    rows = []
    if mode in ("m", "w"):
        nav = []
        if mode == "m":
            prev_anchor = (start - timedelta(days=1))
            next_anchor = end + timedelta(days=1)
        else:
            prev_anchor = start - timedelta(days=7)
            next_anchor = start + timedelta(days=7)
        if first and start > first:
            nav.append(btn("◀", f"st:{mode}:{prev_anchor.isoformat()}"))
        if next_anchor <= today:
            nav.append(btn("▶", f"st:{mode}:{next_anchor.isoformat()}"))
        if nav:
            rows.append(nav)
    switches = []
    if mode != "m":
        switches.append(btn("📅 Месяц", f"st:m:{today.isoformat()}"))
    if mode != "w":
        switches.append(btn("🗓 Неделя", f"st:w:{today.isoformat()}"))
    if mode != "a":
        switches.append(btn("∞ Всё время", f"st:a:{today.isoformat()}"))
    rows.append(switches)
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, "\n".join(lines), kb(rows), edit)


@router.callback_query(F.data == "st")
async def cb_stats_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_stats(cb.message, "m", today_local(), edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("st:"))
async def cb_stats(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        _, mode, anchor = cb.data.split(":")
        anchor = date.fromisoformat(anchor)
        if mode not in ("m", "w", "a"):
            raise ValueError
    except ValueError:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await show_stats(cb.message, mode, anchor, edit=True)
    await cb.answer()

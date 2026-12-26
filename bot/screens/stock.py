"""Склад: список категории, карточка детали, папка, удаление, отделение, дата поступления."""
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import dates
from bot.cards import folder_label, folder_parts, group_folders, render_card, seller_btn
from bot.catalog import BUILD_ORDER, CATEGORIES
from bot.dates import day_text, parse_day
from bot.finance import delete_keeping_cash, money_started
from bot.people import get_sale
from bot.pricing import part_days, price_hint, sale_lines, speed_lines, stale_days
from bot.states import DateForm
from bot.storage import (count_in_builds, delete_part, get_build, get_part, list_parts, set_added_at,
                         split_part)
from bot.texts import back_target, esc, money_text, part_count, part_label, part_price
from bot.ui import btn, chunk, ic, kb, remove_keyboard, show
from bot.screens import builds, clients, debts, menu, sales

router = Router()


async def show_category(message, cat_key, edit):
    cat = CATEGORIES[cat_key]
    parts = list_parts(cat_key)
    groups = group_folders(parts)
    text = f"{ic(cat_key)} <b>{cat['plural']}</b>\nВ списке: {len(groups)}"
    in_builds = count_in_builds(cat_key)
    if in_builds:
        text += f"\nВ сборках: {in_builds}"
    if not parts:
        text += "\n\nПока ничего нет."
    rows = [[btn("➕ " + cat["add"], f"add:{cat_key}")]]
    for group in groups:
        if len(group) == 1:
            rows.append([btn(part_label(group[0]), f"view:{group[0]['id']}")])
        else:
            rows.append([btn(folder_label(group), f"fold:{group[0]['id']}")])
    rows.append([btn("⬅️ Назад", back_target(cat_key))])
    await show(message, text, kb(rows), edit)


async def show_card(message, part_id, edit):
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await show(message, "Эта деталь не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К категориям", "parts")]]), edit)
        return
    if part["sold_price"] is not None:  # проданная деталь: только просмотр
        cost = part_price(part) or 0
        text = render_card(part) + "\n\n" + "\n".join(
            sale_lines(cost, part["sold_price"], part["sold_at"])
            + speed_lines(cost, part["sold_price"], part_days(part)))
        if part_price(part) is None:
            text += "\n<i>Цена закупки не была указана, считается 0</i>"
        sale = get_sale(f"p:{part_id}")
        text += "\n" + "\n".join([clients.buyer_line(part["client_id"])] + debts.sale_extra_lines(sale))
        markup = kb(clients.buyer_rows(f"p:{part_id}", part["client_id"]) + debts.sale_extra_rows(sale) + [
            [seller_btn("p", part_id, part["seller_id"])],
            [btn("↩️ Отменить продажу", f"unsell:{part_id}")],
            [btn("🗑 Удалить из истории", f"hdel:{part_id}")],
            [btn("⬅️ К истории", "hp")],
        ])
        await show(message, text, markup, edit)
        return
    if part["build_id"]:
        build = get_build(part["build_id"])
        name = esc(build["name"]) if build else "?"
        sold_build = bool(build and build["status"] == "sold")
        text = render_card(part) + f"\n\n📦 В сборке: <b>{name}</b>"
        if sold_build:
            text += "\nСборка продана, менять её нельзя."
            rows = [[btn("⬅️ К сборке", f"bld:{part['build_id']}")]]
        else:
            text += "\nПока деталь в сборке, менять её нельзя."
            rows = [
                [seller_btn("p", part_id, part["seller_id"])],
                [btn("↩️ Убрать из сборки", f"unbuild:{part_id}")],
                [btn("⬅️ К сборке", f"bld:{part['build_id']}")],
            ]
        await show(message, text, kb(rows), edit)
        return
    rows = []
    if part["cat"] in BUILD_ORDER:  # «Прочее» в сборки не идёт
        rows.append([btn("🛠 Начать сборку с этой детали", f"build:{part_id}")])
    rows.append([btn("✏️ Изменить", f"edit:{part_id}"), btn("📅 Дата поступления", f"adate:{part_id}")])
    rows.append([seller_btn("p", part_id, part["seller_id"])])
    if part_count(part) > 1:
        rows.append([btn("💵 Продать", f"sell:{part_id}"), btn("✂️ Отделить", f"split:{part_id}")])
        rows.append([btn("🔀 Штуки отличаются", f"diff:{part_id}")])
        rows.append([btn("🗑 Удалить", f"del:{part_id}")])
    else:
        rows.append([btn("💵 Продать", f"sell:{part_id}"), btn("🗑 Удалить", f"del:{part_id}")])
    if len(folder_parts(part)) > 1:
        rows.append([btn("⬅️ К папке", f"fold:{part_id}")])
    else:
        rows.append([btn("⬅️ К списку", f"cat:{part['cat']}")])
    text = render_card(part)
    days = part_days(part)
    if days is not None:
        text += f"\n{'🐌' if days >= stale_days() else '⏱'} На складе: {days} дн."
    hint = price_hint(part_price(part), part_count(part))
    if hint:
        text += "\n\n" + hint
    await show(message, text, kb(rows), edit)


async def part_in_build_alert(cb, part):
    """True (и сообщение), если деталь в сборке или продана и менять её нельзя."""
    if part and part["sold_price"] is not None:
        await cb.answer("Деталь продана. Сначала отмени продажу в истории.", show_alert=True)
        return True
    if part and part["build_id"]:
        await cb.answer("Деталь в сборке. Сначала убери её из сборки.", show_alert=True)
        return True
    return False


async def build_sold_alert(cb, build):
    """True (и сообщение), если сборка продана и менять её нельзя."""
    if build and build["status"] == "sold":
        await cb.answer("Сборка продана. Сначала отмени продажу в истории.", show_alert=True)
        return True
    return False


# --- отделить часть позиции ---
@router.callback_query(F.data.startswith("split:"))
async def cb_split(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sales.sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if count < 2:
        await cb.answer("Здесь всего 1 шт., отделять нечего", show_alert=True)
        return
    buttons = [btn(str(n), f"splitq:{part_id}:{n}") for n in range(1, min(count - 1, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"✂️ <b>Отделить: {esc(str(part['data'].get('name', '—')))}</b>\nНа складе: {count} шт.\n\n"
               "Сколько штук вынести в отдельную запись?\n"
               "<i>Цена поделится по штукам. Пригодится, например, если у одной штуки "
               "другое состояние или заметки.</i>",
               kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("splitq:"))
async def cb_split_quantity(cb: CallbackQuery):
    _, part_id, take = cb.data.split(":")
    part = await sales.sellable_part(cb, int(part_id))
    if part is None:
        return
    new_id = split_part(int(part_id), int(take))
    if new_id is None:
        await cb.answer("Не получилось отделить: количество изменилось", show_alert=True)
        return
    await cb.answer(f"Отделено {take} шт. Это новая запись")
    await show_card(cb.message, new_id, edit=True)


# --- дата поступления ---
@router.callback_query(F.data.startswith("adate:"))
async def cb_added_date(cb: CallbackQuery, state: FSMContext):
    part_id = int(cb.data.split(":")[1])
    part = await sales.sellable_part(cb, part_id)
    if part is None:
        return
    today = dates.now_dt().date()
    current = day_text(part["added_at"]) if part["added_at"] else "не указана"
    await state.set_state(DateForm.waiting)
    await state.update_data(part_id=part_id, prompt_id=cb.message.message_id)
    await show(
        cb.message,
        f"📅 <b>Дата поступления</b> · {esc(str(part['data'].get('name', '—')))}\n"
        f"Сейчас: {current}\n\n"
        "Выбери кнопкой или напиши дату, например <b>25.11.2026</b> или <b>25.11</b>.",
        kb([
            [btn("Сегодня", f"adset:{part_id}:{today.isoformat()}"),
             btn("Вчера", f"adset:{part_id}:{(today - timedelta(days=1)).isoformat()}")],
            [btn("🧹 Не указывать", f"adset:{part_id}:none")],
            [btn("⬅️ Назад", f"view:{part_id}")],
        ]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("adset:"))
async def cb_added_date_set(cb: CallbackQuery, state: FSMContext):
    _, part_id, day = cb.data.split(":")
    part = await sales.sellable_part(cb, int(part_id))
    if part is None:
        return
    await state.clear()
    set_added_at(int(part_id), None if day == "none" else day)
    await cb.answer("Сохранено")
    await show_card(cb.message, int(part_id), edit=True)


@router.message(DateForm.waiting, F.text, ~F.text.startswith("/"))
async def on_added_date(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    day = parse_day(message.text)
    if day is None or day.year < 2000:
        await message.answer("Не понял дату 🤔 Напиши так: 25.11.2026 или 25.11")
        return
    if day > dates.now_dt().date():
        await message.answer("Эта дата ещё не наступила. Напиши другую.")
        return
    part = get_part(data["part_id"])
    if part is None or part["build_id"] or part["sold_price"] is not None:
        await state.clear()
        await message.answer("Деталь уже в сборке, продана или удалена.")
        return
    set_added_at(data["part_id"], day.isoformat())
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_card(message, data["part_id"], edit=False)


@router.callback_query(F.data.startswith("cat:"))
async def cb_category(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await show_category(cb.message, cat_key, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("view:"))
async def cb_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_card(cb.message, int(cb.data.split(":")[1]), edit=True)
    await cb.answer()


# --- удаление ---
@router.callback_query(F.data.startswith("del:"))
async def cb_delete(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await part_in_build_alert(cb, part):
        return
    name = esc(str(part["data"].get("name", "—")))
    price = part_price(part)
    if price and money_started():  # от причины зависит, вернутся ли деньги
        await show(
            cb.message,
            f"Удалить «{name}»? Это действие нельзя отменить.\n\n"
            f"Закупка: {money_text(price)}. Что с деньгами?\n"
            "• <b>Записал по ошибке</b>: покупки не было, деньги вернутся на руки.\n"
            "• <b>Сломалась или потерялась</b>: деньги потрачены, капитал уменьшится.",
            kb([[btn("↩️ Записал по ошибке", f"delok:{part_id}")],
                [btn("💥 Сломалась или потерялась", f"delloss:{part_id}")],
                [btn("Отмена", f"view:{part_id}")]]),
            True,
        )
        await cb.answer()
        return
    await show(
        cb.message,
        f"Удалить «{name}»?\nЭто действие нельзя отменить.",
        kb([[btn("🗑 Да, убрать", f"delok:{part_id}"), btn("Отмена", f"view:{part_id}")]]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("delok:") | F.data.startswith("delloss:"))
async def cb_delete_ok(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if await part_in_build_alert(cb, part):
        return
    if part and cb.data.startswith("delloss:"):
        delete_keeping_cash(lambda: delete_part(part_id), "loss", str(part["data"].get("name", "—")))
    else:
        delete_part(part_id)
    await cb.answer("Удалено")
    if part and part["cat"] in CATEGORIES:
        await show_category(cb.message, part["cat"], edit=True)
    else:
        await show(cb.message, menu.PARTS_TEXT, menu.parts_menu(), True)


@router.callback_query(F.data.startswith("fold:"))
async def cb_folder(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await builds.show_folder(cb.message, int(cb.data.split(":")[1]))
    await cb.answer()


@router.callback_query(F.data.startswith("bfold:"))
async def cb_build_folder(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, build_id, part_id = cb.data.split(":")
    build_id = int(build_id)
    if build_id:
        build = get_build(build_id)
        if build is None:
            await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
            return
        if await build_sold_alert(cb, build):
            return
    await builds.show_folder(cb.message, int(part_id), build_id)
    await cb.answer()

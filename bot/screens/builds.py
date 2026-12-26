"""Сборки: список, карточка, подбор деталей, название, удаление."""
from collections import defaultdict

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.cards import diff_label, folder_label, folder_parts, group_folders
from bot.catalog import BUILD_ORDER, CATEGORIES, SINGLE_SLOTS, short_title
from bot.compatibility import build_warnings, incompatibility, m2_slot_info, max_take, ram_slot_info
from bot.database import get_setting_number
from bot.finance import delete_keeping_cash
from bot.people import get_sale
from bot.pricing import build_days, price_hint, sale_lines, speed_lines
from bot.states import BuildName
from bot.storage import (assign_part, build_costs, build_parts, create_build, delete_build, get_build,
                         get_part, list_builds, list_expenses, list_parts, merge_in_build,
                         release_motherboard, release_part, rename_build, split_part)
from bot.texts import esc, money_text, part_count, part_label, part_price, title_in_build
from bot.ui import btn, chunk, ic, icon_btn, kb, remove_keyboard, show
from bot.screens import clients, debts, stock

router = Router()


async def show_builds(message, edit):
    builds = list_builds()
    text = f"🛠 <b>Сборки</b>\nВсего: {len(builds)}"
    if not builds:
        text += "\n\nПока нет ни одной сборки."
    rows = [[btn("➕ Новая сборка", "bnew")]]
    for b in builds:
        total = build_costs(b["id"])["total"]
        rows.append([btn(f"🛠 {b['name']} · {money_text(total)}", f"bld:{b['id']}")])
    overhead = get_setting_number("overhead", 0.0)
    rows.append([btn(f"⚙️ Авто-расходы на сборку: {money_text(overhead)}", "bover")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, text, kb(rows), edit)


async def show_build(message, build_id, edit):
    build = get_build(build_id)
    if build is None:
        await show(message, "Сборка не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К сборкам", "builds")]]), edit)
        return
    parts = build_parts(build_id)
    sold = build["status"] == "sold"
    lines = [f"🛠 <b>{esc(build['name'])}</b>"]
    if sold:
        lines.append("💵 Продана")
    lines.append("")
    if not parts:
        lines.append("В сборке пока нет деталей.")
    by = defaultdict(list)
    for p in parts:
        by[p["cat"]].append(p)

    no_price = 0
    for cat_key in BUILD_ORDER:
        cat = CATEGORIES[cat_key]
        for p in by[cat_key]:
            price = part_price(p)
            if price is None:
                no_price += 1
                price_text = "цена не указана"
            else:
                price_text = money_text(price)
            lines.append(f"{ic(cat_key)} {esc(title_in_build(p))} — {price_text}")

    if by["ram"]:  # сколько памяти уже набрано и сколько слотов занято
        gb = sum(int(p["data"].get("count") or 1) * (p["data"].get("size") or 0) for p in by["ram"])
        slots, used = ram_slot_info(parts)
        gb_text = int(gb) if gb == int(gb) else gb
        slot_text = f"{used} из {slots}" if slots else f"{used}"
        lines.append(f"🧮 <b>Память: {gb_text} ГБ</b> · слотов занято {slot_text}")

    if not sold and parts:  # только для справки: продать можно и неполную сборку
        missing = []
        for cat_key in ("mb", "cpu", "cooler", "ram", "storage", "gpu", "psu", "case"):
            if cat_key == "storage":
                if not by["ssd"] and not by["hdd"]:
                    missing.append("накопитель")
            elif not by[cat_key]:
                missing.append(short_title(cat_key).lower())
        if missing:
            lines.append(f"<i>Нет в сборке: {', '.join(missing)}</i>")

    costs = build_costs(build_id, parts)
    if sold:
        total = build["cost"] if build["cost"] is not None else costs["total"]
        overhead = round(max(0.0, total - costs["parts"] - costs["expenses"]), 2)
    else:
        total, overhead = costs["total"], costs["overhead"]
    if costs["expenses"] > 0 or overhead > 0:
        lines.append("")
        if costs["expenses"] > 0:
            lines.append(f"💸 Прочие расходы — {money_text(costs['expenses'])}")
        if overhead > 0:
            lines.append(f"🧴 Авто-расходы (термопаста, хомуты и т.п.) — {money_text(overhead)}")

    lines.append("")
    if sold:
        lines += sale_lines(total, build["sold_price"] or 0, build["sold_at"])
        lines += speed_lines(total, build["sold_price"] or 0, build_days(build, parts), average=True)
        sale = get_sale(f"b:{build_id}")
        lines += [clients.buyer_line(build["client_id"])] + debts.sale_extra_lines(sale)
    else:
        lines.append(f"💰 <b>Себестоимость: {money_text(total)}</b>")
        if price_hint(total):
            lines.append(price_hint(total))
    if no_price:
        lines.append(f"<i>У деталей без цены ({no_price} шт.) считается 0</i>")
    if not sold:
        for warn in build_warnings(parts):
            lines.append(f"⚠️ {warn}")

    rows = []
    for p in parts:
        cat = CATEGORIES[p["cat"]]
        rows.append([icon_btn(p["cat"], title_in_build(p), f"view:{p['id']}")])
    if sold:
        rows += clients.buyer_rows(f"b:{build_id}", build["client_id"]) + debts.sale_extra_rows(sale)
        rows.append([btn("↩️ Отменить продажу", f"bunsell:{build_id}")])
        rows.append([btn("🗑 Удалить из истории", f"bhdel:{build_id}")])
        rows.append([btn("⬅️ К истории сборок", "hb")])
        await show(message, "\n".join(lines), kb(rows), edit)
        return
    add_buttons = []
    for cat_key in BUILD_ORDER:
        if cat_key in SINGLE_SLOTS and by[cat_key]:
            continue
        add_buttons.append(btn(f"➕ {short_title(cat_key)}", f"bpick:{build_id}:{cat_key}"))
    rows += chunk(add_buttons, 2)
    rows.append([btn("💸 Прочие расходы", f"bexp:{build_id}")])
    rows.append([btn("✏️ Название сборки", f"bname:{build_id}")])
    if parts:
        rows.append([btn("💵 Продать сборку", f"bsell:{build_id}")])
    rows.append([btn("🧩 Разобрать сборку" if parts else "🗑 Удалить сборку", f"bdel:{build_id}")])
    rows.append([btn("⬅️ К сборкам", "builds")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_new_build(message, edit):
    """Новая сборка: с какой категории начать (любая деталь, как в конструкторе)."""
    text = ("🛠 <b>Новая сборка</b>\nС какой детали начнём?\n\n"
            "<i>Дальше бот покажет только то, что подходит: плату под выбранную память и процессор, "
            "процессор и память под выбранную плату. Остальное подходит ко всему.</i>")
    buttons = []
    for cat_key in BUILD_ORDER:
        cat = CATEGORIES[cat_key]
        buttons.append(icon_btn(cat_key, f"{short_title(cat_key)} ({len(list_parts(cat_key))})",
                           f"bpick:0:{cat_key}"))
    rows = chunk(buttons, 2)
    rows.append([btn("⬅️ Назад", "builds")])
    await show(message, text, kb(rows), edit)


async def show_pick(message, cat_key, build_id=0):
    """Список свободных деталей категории, подходящих к сборке. build_id=0: новая сборка."""
    cat = CATEGORIES[cat_key]
    free = list_parts(cat_key)
    if not build_id:
        parts = []
        text = f"🛠 <b>Новая сборка · {cat['plural']}</b>\nВыбери деталь, с неё начнётся сборка:"
        prefix, back = "bsel:0:", "bnew"
    else:
        build = get_build(build_id)
        parts = build_parts(build_id)
        text = f"{ic(cat_key)} <b>{cat['plural']}</b>\nВыбери деталь в сборку «{esc(build['name'])}»:"
        prefix, back = f"bsel:{build_id}:", f"bld:{build_id}"
        if cat_key == "ram":
            slots, used = ram_slot_info(parts)
            if slots:
                text += f"\n<i>Слотов памяти занято {used} из {slots}</i>"
        if cat_key == "ssd":
            slots, used = m2_slot_info(parts)
            if slots is not None:
                text += f"\n<i>Слотов M.2 для NVMe занято {used} из {slots}</i>"
    fit = [p for p in free if incompatibility(p, parts) is None]
    hidden = len(free) - len(fit)
    if hidden:
        text += f"\n<i>Не подходят к этой сборке и скрыты: {hidden}</i>"
    if not free:
        text += "\n\nСвободных деталей этой категории нет. Добавь их в разделе комплектующих."
    elif not fit:
        text += "\n\nПодходящих деталей нет."
    rows = []
    for group in group_folders(fit):
        if len(group) == 1:
            rows.append([btn(part_label(group[0], with_price=True), f"{prefix}{group[0]['id']}")])
        else:
            rows.append([btn(folder_label(group), f"bfold:{build_id}:{group[0]['id']}")])
    rows.append([btn("⬅️ Назад", back)])
    await show(message, text, kb(rows), True)


async def show_folder(message, part_id, build_id=None, edit=True):
    """Папка: все записи одной модели. build_id=None — со склада, иначе выбор в сборку
    (0 — новая сборка); в сборку показываются только подходящие записи."""
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await show(message, "Эта деталь не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К категориям", "parts")]]), edit)
        return
    cat_key = part["cat"]
    if build_id is None:
        group = folder_parts(part)
        prefix, back = "view:", f"cat:{cat_key}"
        ask_text = "Выбери строку:"
    else:
        parts = build_parts(build_id) if build_id else []
        group = [p for p in folder_parts(part) if incompatibility(p, parts) is None]
        prefix, back = f"bsel:{build_id}:", f"bpick:{build_id}:{cat_key}"
        ask_text = "Выбери строку для сборки:"
    name = esc(str(part["data"].get("name", "—")))
    if not group:
        await show(message, f"📂 <b>{name}</b>\n\nСвободных штук этой модели не осталось.",
                   kb([[btn("⬅️ Назад", back)]]), edit)
        return
    total = sum(part_count(p) for p in group)
    text = (f"📂 <b>{name}</b>\n<i>{CATEGORIES[cat_key]['plural']}</i>\n"
            f"Всего: {total} шт., строк: {len(group)}\n\n{ask_text}\n"
            "<i>В строке видно только то, чем штуки отличаются, и цену строки.</i>")
    rows = [[btn(diff_label(p, group), f"{prefix}{p['id']}")] for p in group]
    rows.append([btn("⬅️ Назад", back)])
    await show(message, text, kb(rows), edit)


async def show_quantity(message, build_id, part, limit):
    """Сколько штук из записи (комплекта) взять в сборку. build_id=0: новая сборка."""
    count = part_count(part)
    cat = part["cat"]
    note = f"\nМожно взять: до {limit} шт." if limit < count else ""
    where = f"в сборку «{esc(get_build(build_id)['name'])}»" if build_id else "в новую сборку"
    text = (f"{ic(cat)} <b>{esc(str(part['data'].get('name', '—')))}</b>\n"
            f"На складе: {count} шт.{note}\n\n"
            f"Сколько взять {where}?\n"
            "<i>Остальное останется на складе.</i>")
    buttons = [btn(str(n), f"bqty:{build_id}:{part['id']}:{n}") for n in range(1, min(limit, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"bpick:{build_id}:{cat}")])
    await show(message, text, kb(rows), True)


# --- сборки ---
@router.callback_query(F.data == "builds")
async def cb_builds(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_builds(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data == "bnew")
async def cb_build_new(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_new_build(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("build:"))
async def cb_build_from_card(cb: CallbackQuery):
    """«Начать сборку с этой детали» из карточки: сборка 0 = новая."""
    await add_to_build(cb, 0, int(cb.data.split(":")[1]))


@router.callback_query(F.data.startswith("bld:"))
async def cb_build_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_build(cb.message, int(cb.data.split(":")[1]), edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("bpick:"))
async def cb_build_pick(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, build_id, cat_key = cb.data.split(":")
    build_id = int(build_id)
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    if build_id:  # 0 = новая сборка, её ещё нет в базе
        build = get_build(build_id)
        if build is None:
            await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
            return
        if await stock.build_sold_alert(cb, build):
            return
    await show_pick(cb.message, cat_key, build_id)
    await cb.answer()


async def add_to_build(cb, build_id, part_id, take=None):
    """Кладёт деталь в сборку. build_id=0: новая сборка (создаётся, только когда деталь
    действительно кладётся). take: сколько штук взять из комплекта (None: спросить)."""
    part = get_part(part_id)
    build = get_build(build_id) if build_id else None
    if part is None or part["cat"] not in CATEGORIES or (build_id and build is None):
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.build_sold_alert(cb, build):
        return
    if part["build_id"] or part["sold_price"] is not None:
        await cb.answer("Эта деталь уже в сборке или продана", show_alert=True)
        return
    parts = build_parts(build_id) if build_id else []
    cat = part["cat"]
    if cat not in BUILD_ORDER:
        await cb.answer(f"«{CATEGORIES[cat]['title']}» в сборки не добавляется", show_alert=True)
        return
    if cat in SINGLE_SLOTS and any(p["cat"] == cat for p in parts):
        await cb.answer(f"В сборке уже есть: {CATEGORIES[cat]['title'].lower()}", show_alert=True)
        return
    reason = incompatibility(part, parts)
    if reason:
        await cb.answer(f"Не подходит: {reason}", show_alert=True)
        return
    limit, reason = max_take(part, parts)
    if limit <= 0:
        await cb.answer(reason, show_alert=True)
        return
    count = part_count(part)
    if take is None:
        if limit > 1:
            await show_quantity(cb.message, build_id, part, limit)
            await cb.answer()
            return
        take = 1
    if not (1 <= take <= limit):
        await cb.answer(f"Можно взять не больше {limit} шт.", show_alert=True)
        return
    if take < count:
        new_id = split_part(part_id, take)
        if new_id is None:
            await cb.answer("Не получилось разделить комплект", show_alert=True)
            return
        part_id = new_id
    created = False
    if not build_id:
        build_id = create_build()
        created = True
    if not assign_part(part_id, build_id):
        if created:
            delete_build(build_id)
        await cb.answer("Не получилось добавить: деталь уже занята", show_alert=True)
        return
    merge_in_build(build_id, part_id)
    await show_build(cb.message, build_id, edit=True)
    await cb.answer("Сборка создана" if created else "Добавлено")


@router.callback_query(F.data.startswith("bsel:"))
async def cb_build_select(cb: CallbackQuery):
    _, build_id, part_id = cb.data.split(":")
    await add_to_build(cb, int(build_id), int(part_id))


@router.callback_query(F.data.startswith("bqty:"))
async def cb_build_quantity(cb: CallbackQuery):
    _, build_id, part_id, take = cb.data.split(":")
    await add_to_build(cb, int(build_id), int(part_id), take=int(take))


async def remove_from_build(cb, part_id):
    part = get_part(part_id)
    build_id = part["build_id"]
    if part["cat"] == "mb":
        release_motherboard(build_id, part_id)
        await cb.answer("Плата, процессор и память вернулись на склад")
        await show_pick(cb.message, "mb", build_id)  # пустой слот: выбор новой платы
        return
    release_part(part_id)
    await show_build(cb.message, build_id, edit=True)
    await cb.answer("Деталь вернулась в комплектующие")


@router.callback_query(F.data.startswith("unbuild:"))
async def cb_unbuild(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or not part["build_id"]:
        await cb.answer("Деталь уже не в сборке", show_alert=True)
        return
    build_id = part["build_id"]
    if await stock.build_sold_alert(cb, get_build(build_id)):
        return
    if part["cat"] == "mb":
        dependents = [p for p in build_parts(build_id) if p["cat"] in ("cpu", "ram")]
        if dependents:  # вместе с платой уйдут процессор и память: спрашиваем один раз
            names = "\n".join(f"• {esc(title_in_build(p))}" for p in dependents)
            await show(
                cb.message,
                f"Убрать материнскую плату «{esc(str(part['data'].get('name', '—')))}» из сборки?\n\n"
                f"Вместе с ней вернутся на склад:\n{names}",
                kb([[btn("↩️ Да, убрать", f"unbmb:{part_id}"), btn("Отмена", f"bld:{build_id}")]]),
                True,
            )
            await cb.answer()
            return
    await remove_from_build(cb, part_id)


@router.callback_query(F.data.startswith("unbmb:"))
async def cb_unbuild_mb(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or not part["build_id"] or part["cat"] != "mb":
        await cb.answer("Плата уже не в сборке", show_alert=True)
        return
    if await stock.build_sold_alert(cb, get_build(part["build_id"])):
        return
    await remove_from_build(cb, part_id)


@router.callback_query(F.data.startswith("bdel:"))
async def cb_build_delete(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.build_sold_alert(cb, build):
        return
    count = len(build_parts(build_id))
    spent = sum(e["amount"] for e in list_expenses(build_id))
    await show(
        cb.message,
        f"{'Разобрать' if count else 'Удалить'} сборку «{esc(build['name'])}»?\n"
        f"Деталей в ней: {count}." + (" Они вернутся на склад, сборка исчезнет." if count else "")
        + (f"\nПрочие расходы ({money_text(spent)}) спишутся: эти деньги уже потрачены." if spent else ""),
        kb([[btn("🧩 Да, разобрать" if count else "🗑 Да, удалить", f"bdelok:{build_id}"), btn("Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("bdelok:"))
async def cb_build_delete_ok(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.build_sold_alert(cb, build):
        return
    delete_keeping_cash(lambda: delete_build(build_id), "loss", f"расходы сборки «{build['name']}»")
    await cb.answer("Готово, детали на складе")
    await show_builds(cb.message, edit=True)


@router.callback_query(F.data.startswith("bname:"))
async def cb_build_name(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.build_sold_alert(cb, build):
        return
    await state.set_state(BuildName.waiting)
    await state.update_data(build_id=build_id, prompt_id=cb.message.message_id)
    await show(
        cb.message,
        f"✏️ <b>Название сборки</b>\nСейчас: {esc(build['name'])}\n\n"
        "Напиши новое название: любые буквы, цифры и символы.\n"
        "<i>Например: Ультрабюджетный игровой, Офисник i3</i>",
        kb([[btn("❌ Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@router.message(BuildName.waiting, F.text, ~F.text.startswith("/"))
async def on_build_name(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    name = message.text.strip()[:100]
    if not name:
        await message.answer("Название пустое, напиши ещё раз.")
        return
    rename_build(data["build_id"], name)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_build(message, data["build_id"], edit=False)

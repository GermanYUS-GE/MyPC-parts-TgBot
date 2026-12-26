"""Пошаговое добавление и изменение детали.

Одно состояние Form на добавление, правку поля, покупку целиком и «Штуки отличаются»:
что именно происходит, записано в данных диалога (поле mode)."""
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.catalog import CATEGORIES
from bot.drafts import load_draft, save_draft
from bot.parsing import fld_options, multi_choices, multi_value, parse_value
from bot.states import DiffPrice, Form
from bot.storage import add_part, get_part, update_part
from bot.texts import apply_defaults, esc, field_active, fmt, get_field, plain, unit_of
from bot.ui import btn, chunk, ic, kb, remove_keyboard, show
from bot.screens import batches, menu, purchases, stock

router = Router()


async def ask(message, state, edit):
    """Задаёт вопрос про текущее поле."""
    data = await state.get_data()
    cat = CATEGORIES[data["cat"]]
    fld = cat["fields"][data["idx"]]
    key = fld["key"]
    single = data.get("single", False)
    other = data.get("other", False)

    mode = data.get("mode")
    if mode == "diff":
        head = (f"🔀 <b>Штуки отличаются:</b> {fld['label']}\n"
                f"Для {data['diff_take']} шт. из {data['diff_count']}")
        current = data["values"].get(key)
        head += f"\nУ остальных: {fmt(fld, current, data['values'])}"
    elif single:
        head = f"✏️ <b>Изменение:</b> {fld['label']}"
        current = data["values"].get(key)
        if current not in (None, ""):
            head += f"\nСейчас: {fmt(fld, current, data['values'])}"
    elif mode == "lot":  # в покупке целиком цену у детали не спрашиваем
        steps = [f for f in cat["fields"] if f["key"] != "price"]
        step = sum(1 for f in cat["fields"][:data["idx"] + 1] if f["key"] != "price")
        head = f"🛒 <b>Покупка целиком</b> · {ic(data['cat'])} {cat['title']}\nШаг {step} из {len(steps)}"
    else:
        head = f"{ic(data['cat'])} <b>{cat['add']}</b>\nШаг {data['idx'] + 1} из {len(cat['fields'])}"

    rows = []
    if fld["kind"] == "multi" and not other:
        selected = data.get("multi_sel") or []
        body = f"Отметь всё подходящее: <b>{fld['label']}</b>\nПотом нажми «✔️ Готово»."
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if selected:
            body += f"\n\nВыбрано: <b>{esc(' + '.join(multi_value(fld, data['values'], selected)))}</b>"
        buttons = [btn(("✅ " if option in selected else "▫️ ") + option, f"mopt:{key}:{i}")
                   for i, option in enumerate(multi_choices(fld, data["values"], selected))]
        rows += chunk(buttons, 2)
        if fld["allow_other"]:
            rows.append([btn("✏️ Другое", f"opt:{key}:other")])
        rows.append([btn("✔️ Готово", f"mdone:{key}")])
        if fld["optional"]:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    elif fld["kind"] == "choice" and not other:
        body = f"Выбери: <b>{fld['label']}</b>"
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if fld["hint_fn"]:
            extra = fld["hint_fn"](data["values"])
            if extra:
                body += f"\n<i>{esc(extra)}</i>"
        buttons = []
        unit = unit_of(fld, data["values"])
        for i, option in enumerate(fld_options(fld, data["values"])):
            label = option + (" " + unit if unit else "")
            # В кнопке зашито и имя поля: так старая кнопка не попадёт в чужое поле
            buttons.append(btn(label, f"opt:{key}:{i}"))
        rows += chunk(buttons, 3)
        if fld["allow_other"]:
            rows.append([btn("✏️ Другое", f"opt:{key}:other")])
        if fld["optional"]:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    else:
        body = f"Введи: <b>{fld['label']}</b>"
        if other:
            body = f"Введи свой вариант: <b>{fld['label']}</b>"
        unit = unit_of(fld, data["values"])
        if fld["kind"] in ("number", "int") or (fld["kind"] == "choice" and fld["numeric"]):
            body += f" (числом{', ' + unit if unit else ''})"
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if fld["hint_fn"]:
            extra = fld["hint_fn"](data["values"])
            if extra:
                body += f"\n<i>{esc(extra)}</i>"
        if fld["optional"] and not other:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    rows.append([btn("❌ Отмена", "cancel")])

    text = head + "\n\n" + body
    sent = await show(message, text, kb(rows), edit)
    await state.update_data(prompt_id=sent.message_id)


def persist_single(chat_id, data, cat_key, values):
    """Сохраняет изменённое поле: в деталь на складе или в деталь недописанной покупки."""
    if data.get("mode") == "lotedit":
        draft = load_draft(chat_id)
        if draft and 0 <= data["lot_idx"] < len(draft["items"]):
            draft["items"][data["lot_idx"]]["data"] = apply_defaults(cat_key, values)
            save_draft(chat_id, draft)
    else:
        update_part(data["part_id"], apply_defaults(cat_key, values))


async def accept_value(message, state, value, via_callback):
    """Запоминает ответ и переходит к следующему полю или сохраняет всё."""
    data = await state.get_data()
    cat_key = data["cat"]
    fields = CATEGORIES[cat_key]["fields"]
    values = dict(data["values"])
    fld = fields[data["idx"]]
    key = fld["key"]

    if value is None:
        values.pop(key, None)
    else:
        values[key] = value

    mode = data.get("mode")
    if mode == "diff":
        if value == data["values"].get(key):
            await message.answer("Такое значение уже у всей партии. Выбери или введи другое.")
            await ask(message, state, edit=False)
            return
        await state.set_state(DiffPrice.waiting)
        await state.update_data(diff_value=value)
        await batches.show_diff_price(message, state, edit=via_callback)
        return

    if data.get("single"):
        # Если изменили поле, от которого зависят другие (ядра -> потоки, подсветка -> её тип),
        # зависимое поле убираем (если оно больше не нужно) или спрашиваем заново
        for dep_key in fld["then"]:
            dep = get_field(cat_key, dep_key)
            if not field_active(dep, values):
                values.pop(dep_key, None)
                continue
            current = values.get(dep_key)
            broken = current is not None and dep["check"] and dep["check"](current, values)
            if broken or (dep["reask"] and value is not None):
                values.pop(dep_key, None)
                persist_single(message.chat.id, data, cat_key, values)
                dep_idx = [f["key"] for f in fields].index(dep_key)
                await state.update_data(values=values, idx=dep_idx, other=False)
                await ask(message, state, edit=via_callback)
                return
        persist_single(message.chat.id, data, cat_key, values)
        await state.clear()
        if mode == "lotedit":
            await purchases.show_lot_item(message, message.chat.id, data["lot_idx"], edit=via_callback)
        else:
            await stock.show_card(message, data["part_id"], edit=via_callback)
        return

    next_idx = data["idx"] + 1
    while next_idx < len(fields) and (not field_active(fields[next_idx], values)
                                      or (mode == "lot" and fields[next_idx]["key"] == "price")):
        values.pop(fields[next_idx]["key"], None)  # вопрос не нужен (например, нет подсветки)
        next_idx += 1
    if next_idx >= len(fields):
        if mode == "lot":
            item = apply_defaults(cat_key, values)
            draft = load_draft(message.chat.id)
            await state.clear()
            if draft is None:
                await message.answer("Покупка уже сохранена или удалена. Открой «🛒 Покупка целиком» заново.")
                return
            draft["items"].append({"cat": cat_key, "data": item, "fixed": None})
            save_draft(message.chat.id, draft)
            await purchases.show_lot_added(message, draft, item, edit=via_callback)
            return
        part_id = add_part(cat_key, apply_defaults(cat_key, values))
        await state.clear()
        await stock.show_card(message, part_id, edit=via_callback)
        return

    await state.update_data(values=values, idx=next_idx, other=False,
                            multi_sel=list(values.get(fields[next_idx]["key"]) or [])
                            if fields[next_idx]["kind"] == "multi" else [])
    await ask(message, state, edit=via_callback)


# --- добавление и изменение ---
@router.callback_query(F.data.startswith("add:"))
async def cb_add(cb: CallbackQuery, state: FSMContext):
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await state.set_state(Form.waiting)
    await state.update_data(cat=cat_key, idx=0, values={}, single=False, part_id=None, other=False)
    await ask(cb.message, state, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("edit:"))
async def cb_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.part_in_build_alert(cb, part):
        return
    rows = []
    for i, fld in enumerate(CATEGORIES[part["cat"]]["fields"]):
        if not field_active(fld, part["data"]):
            continue
        value = plain(fld, part["data"].get(fld["key"]), part["data"])
        rows.append([btn(f"{fld['label']}: {value}", f"ef:{part_id}:{i}")])
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message, "✏️ <b>Что изменить?</b>", kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("ef:"))
async def cb_edit_field(cb: CallbackQuery, state: FSMContext):
    _, part_id, idx = cb.data.split(":")
    part = get_part(int(part_id))
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.part_in_build_alert(cb, part):
        return
    await state.set_state(Form.waiting)
    fld = CATEGORIES[part["cat"]]["fields"][int(idx)]
    current = part["data"].get(fld["key"])
    await state.update_data(
        cat=part["cat"], idx=int(idx), values=dict(part["data"]),
        single=True, part_id=int(part_id), other=False,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await ask(cb.message, state, edit=True)
    await cb.answer()


# --- ответы внутри диалога ---
@router.callback_query(Form.waiting, F.data.startswith("opt:"))
async def cb_option(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    _, key, arg = cb.data.split(":")
    # Кнопка должна относиться к текущему вопросу, иначе она устарела
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    if arg == "other":
        await state.update_data(other=True)
        await ask(cb.message, state, edit=True)
        await cb.answer()
        return
    value = fld_options(fld, data["values"])[int(arg)]
    if fld["numeric"]:
        value = float(value)
        value = int(value) if value == int(value) else value
    await cb.answer()
    await accept_value(cb.message, state, value, via_callback=True)


@router.callback_query(Form.waiting, F.data.startswith("mopt:"))
async def cb_multi_toggle(cb: CallbackQuery, state: FSMContext):
    """Поставить или снять галочку у варианта."""
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    _, key, arg = cb.data.split(":")
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id") or fld["kind"] != "multi":
        await cb.answer("Эта кнопка устарела")
        return
    selected = list(data.get("multi_sel") or [])
    choices = multi_choices(fld, data["values"], selected)
    if not arg.isdigit() or int(arg) >= len(choices):
        await cb.answer("Эта кнопка устарела")
        return
    option = choices[int(arg)]
    if option in selected:
        selected.remove(option)
    else:
        selected.append(option)
    await state.update_data(multi_sel=selected)
    await cb.answer()
    await ask(cb.message, state, edit=True)


@router.callback_query(Form.waiting, F.data.startswith("mdone:"))
async def cb_multi_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    key = cb.data.split(":")[1]
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id") or fld["kind"] != "multi":
        await cb.answer("Эта кнопка устарела")
        return
    value = multi_value(fld, data["values"], data.get("multi_sel") or [])
    if value is None and not fld["optional"]:
        await cb.answer("Отметь хотя бы один вариант", show_alert=True)
        return
    await cb.answer()
    await accept_value(cb.message, state, value, via_callback=True)


@router.callback_query(Form.waiting, F.data.startswith("skip:"))
async def cb_skip(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    key = cb.data.split(":")[1]
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer()
    await accept_value(cb.message, state, None, via_callback=True)


@router.message(Form.waiting, F.text, ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    kind = fld["kind"]
    if kind == "multi":
        if not data.get("other"):
            await message.answer("Отметь варианты кнопками в сообщении выше 👆 и нажми «✔️ Готово»")
            return
        value = parse_value(fld, "text", message.text)
        if value is None:
            await message.answer("Не понял значение 🤔 Попробуй ещё раз.")
            return
        value = value[:40].replace(" + ", ", ")
        selected = list(data.get("multi_sel") or [])
        if value not in selected:
            selected.append(value)
        # Свой вариант добавлен к галочкам, возвращаемся к выбору новым сообщением
        await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
        await state.update_data(multi_sel=selected, other=False)
        await ask(message, state, edit=False)
        return
    if kind == "choice":
        if not data.get("other"):
            await message.answer("Выбери вариант кнопкой в сообщении выше 👆")
            return
        if fld["numeric"]:
            kind = "int" if fld["integer"] else "number"
        else:
            kind = "text"

    value = parse_value(fld, kind, message.text)
    if value is None:
        await message.answer("Не понял значение 🤔 Попробуй ещё раз.")
        return
    if fld["check"]:
        error = fld["check"](value, data["values"])
        if error:
            await message.answer(error + " Попробуй ещё раз.")
            return

    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await accept_value(message, state, value, via_callback=False)


@router.callback_query(F.data == "cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    await cb.answer("Отменено")
    if data.get("mode") in ("lot", "lotedit"):
        await purchases.show_lot(cb.message, cb.message.chat.id, edit=True)
    elif data.get("part_id"):
        await stock.show_card(cb.message, data["part_id"], edit=True)
    elif data.get("cat"):
        await stock.show_category(cb.message, data["cat"], edit=True)
    else:
        await show(cb.message, menu.home_text(), menu.main_menu(), True)

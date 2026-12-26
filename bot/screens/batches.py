"""«Штуки отличаются»: часть партии получает другое значение поля и свою цену."""
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.catalog import CATEGORIES
from bot.parsing import parse_value
from bot.states import DiffPrice, Form, LOT_PRICE_FIELD
from bot.storage import get_part, split_different
from bot.texts import esc, field_active, money_text, part_count, part_price, plain
from bot.ui import btn, chunk, kb, remove_keyboard, show
from bot.screens import forms, sales, stock

router = Router()


# Часть штук партии получает другое значение поля
# и становится отдельной записью (в той же папке). Цену можно поправить только здесь.
def diff_fields(part):
    """[(номер поля, поле)], которые могут отличаться у штук одной партии."""
    out = []
    for i, fld in enumerate(CATEGORIES[part["cat"]]["fields"]):
        if fld["key"] in ("name", "count", "price") or fld["hidden"] or fld["then"]:
            continue
        if not field_active(fld, part["data"]):
            continue
        out.append((i, fld))
    return out


@router.callback_query(F.data.startswith("diff:"))
async def cb_diff(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sales.sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if count < 2:
        await cb.answer("Здесь всего 1 шт., отличаться нечему", show_alert=True)
        return
    rows = [[btn(f"{fld['label']}: {plain(fld, part['data'].get(fld['key']), part['data'])}",
                 f"difff:{part_id}:{i}")] for i, fld in diff_fields(part)]
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
               f"На складе: {count} шт.\n\nЧем отличаются? Выбери характеристику.\n"
               "<i>Отличающиеся штуки станут отдельной строкой в папке этой модели.</i>",
               kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("difff:"))
async def cb_diff_field(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, part_id, idx = cb.data.split(":")
    part_id, idx = int(part_id), int(idx)
    part = await sales.sellable_part(cb, part_id)
    if part is None:
        return
    if idx not in [i for i, _ in diff_fields(part)] or part_count(part) < 2:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    count = part_count(part)
    fld = CATEGORIES[part["cat"]]["fields"][idx]
    buttons = [btn(str(n), f"diffq:{part_id}:{idx}:{n}") for n in range(1, min(count - 1, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"diff:{part_id}")])
    await show(cb.message,
               f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
               f"Характеристика: {fld['label']}\nНа складе: {count} шт.\n\n"
               "Сколько штук отличаются?",
               kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("diffq:"))
async def cb_diff_quantity(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, part_id, idx, take = cb.data.split(":")
    part_id, idx, take = int(part_id), int(idx), int(take)
    part = await sales.sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if idx not in [i for i, _ in diff_fields(part)] or not (1 <= take < count):
        await cb.answer("Кнопка устарела: количество изменилось", show_alert=True)
        return
    fld = CATEGORIES[part["cat"]]["fields"][idx]
    current = part["data"].get(fld["key"])
    await state.set_state(Form.waiting)
    await state.update_data(
        cat=part["cat"], idx=idx, values=dict(part["data"]), single=True, part_id=part_id,
        other=False, mode="diff", diff_take=take, diff_count=count,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await forms.ask(cb.message, state, edit=True)
    await cb.answer()


async def show_diff_price(message, state, edit):
    """Последний шаг: цена отличающихся штук (поровну или своя)."""
    data = await state.get_data()
    part = get_part(data["part_id"])
    if part is None or part["build_id"] or part["sold_price"] is not None:
        await state.clear()
        await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
        return
    total = part_price(part)
    if not total:  # цены нет или 0: делить нечего
        await finish_diff(message, state, None, edit)
        return
    take, count = data["diff_take"], part_count(part)
    fld = CATEGORIES[part["cat"]]["fields"][data["idx"]]
    equal = round(total * take / count, 2)
    together = "" if take == 1 else " вместе"
    text = (f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
            f"Партия: {count} шт. за {money_text(total)}\n"
            f"Поровну — примерно {money_text(total / count)} за штуку\n\n"
            f"Отличается: {take} шт. ({esc(fld['short'].lower())} "
            f"{esc(plain(fld, data.get('diff_value'), data['values']))}) — {money_text(equal)}\n"
            f"Остальные: {count - take} шт. — {money_text(round(total - equal, 2))}\n\n"
            f"Можно оставить поровну или написать свою цену {take} шт.{together} "
            f"(больше 0 и меньше {money_text(total)}). Остальные подешевеют или подорожают "
            "на разницу, сумма партии не изменится.\n"
            "<i>Это себестоимость, а не рыночная цена.</i>")
    sent = await show(message, text, kb([
        [btn("✅ Оставить поровну", "diffeq")],
        [btn("❌ Отмена", "cancel")],
    ]), edit)
    await state.update_data(prompt_id=sent.message_id)


async def finish_diff(message, state, price, edit):
    data = await state.get_data()
    await state.clear()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    new_id = split_different(data["part_id"], data["diff_take"], fld["key"], data.get("diff_value"), price)
    if new_id is None:
        await message.answer("Не получилось: количество или цена партии уже изменились. Попробуй ещё раз.")
        await stock.show_card(message, data["part_id"], edit=False)
        return
    await stock.show_card(message, new_id, edit=edit)


@router.callback_query(DiffPrice.waiting, F.data == "diffeq")
async def cb_diff_equal(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer("Готово")
    await finish_diff(cb.message, state, None, edit=True)


@router.message(DiffPrice.waiting, F.text, ~F.text.startswith("/"))
async def on_diff_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    part = get_part(data["part_id"])
    total = part_price(part) if part else None
    price = parse_value(LOT_PRICE_FIELD, "number", message.text)
    if price is None or not total or price >= total:
        limit = f" и меньше {money_text(total)}" if total else ""
        await message.answer(f"Не понял цену 🤔 Напиши число больше 0{limit}.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await finish_diff(message, state, price, edit=False)

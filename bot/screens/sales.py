"""Продажа детали или сборки и отмена продажи."""
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.catalog import CATEGORIES
from bot.debt_records import cancel_sale
from bot.finance import ensure_snapshot
from bot.parsing import parse_value
from bot.pricing import price_hint
from bot.states import SALE_FIELD, Sale
from bot.storage import (build_costs, build_parts, get_build, get_part, release_part, sell_build, sell_part,
                         split_part, unsell_build, unsell_part)
from bot.texts import esc, money_text, part_cost, part_count
from bot.ui import btn, chunk, kb, remove_keyboard, show
from bot.screens import builds, clients, stock

router = Router()


async def ask_sale_price(cb, state, kind, item_id, name, cost, back, take=None):
    await state.set_state(Sale.waiting)
    await state.update_data(kind=kind, item_id=item_id, take=take, cost=cost, back=back,
                            prompt_id=cb.message.message_id)
    hint = price_hint(cost, take or 1)
    hint = f"\n{hint}" if hint else ""
    if take and take > 1:
        text = (f"💵 <b>Продажа: {esc(name)} ×{take}</b>\n"
                f"Себестоимость {take} шт.: {money_text(cost)}{hint}\n\n"
                f"За сколько продал все {take} шт. вместе? Напиши общую сумму.\n<i>Например: 250</i>")
    else:
        text = (f"💵 <b>Продажа: {esc(name)}</b>\n"
                f"Себестоимость: {money_text(cost)}{hint}\n\n"
                "За сколько продал? Напиши число.\n<i>Например: 250</i>")
    await show(cb.message, text, kb([[btn("❌ Отмена", back)]]), True)
    await cb.answer()


async def sellable_part(cb, part_id):
    """Свободная деталь для продажи или отделения; иначе сообщение и None."""
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return None
    if await stock.part_in_build_alert(cb, part):
        return None
    return part


@router.callback_query(F.data.startswith("sell:"))
async def cb_sell_part(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    name = str(part["data"].get("name", "—"))
    if count == 1:
        await ask_sale_price(cb, state, "part", part_id, name, part_cost(part, 1), f"view:{part_id}", 1)
        return
    buttons = [btn(str(n), f"sellq:{part_id}:{n}") for n in range(1, min(count, 12) + 1)]
    rows = chunk(buttons, 4)
    if count > 12:
        rows.append([btn(f"Все {count} шт.", f"sellq:{part_id}:{count}")])
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"💵 <b>Продажа: {esc(name)}</b>\nНа складе: {count} шт.\n\nСколько штук продаёшь?\n"
               "<i>Остальное останется на складе по прежней цене за штуку.</i>",
               kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("sellq:"))
async def cb_sell_quantity(cb: CallbackQuery, state: FSMContext):
    _, part_id, take = cb.data.split(":")
    part_id, take = int(part_id), int(take)
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    if not (1 <= take <= part_count(part)):
        await cb.answer("Столько на складе нет", show_alert=True)
        return
    await ask_sale_price(cb, state, "part", part_id, str(part["data"].get("name", "—")),
                         part_cost(part, take), f"view:{part_id}", take)


@router.callback_query(F.data.startswith("bsell:"))
async def cb_sell_build(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await stock.build_sold_alert(cb, build):
        return
    parts = build_parts(build_id)
    if not parts:
        await cb.answer("В сборке нет деталей", show_alert=True)
        return
    await ask_sale_price(cb, state, "build", build_id, build["name"],
                         build_costs(build_id, parts)["total"], f"bld:{build_id}")


async def finish_sale(message, data, price, edit):
    """Записывает продажу. Для части позиции сначала отделяет проданные штуки."""
    ensure_snapshot()  # если начался новый месяц, запомнить капитал до продажи
    if data["kind"] == "part":
        part = get_part(data["item_id"])
        if part is None or part["build_id"] or part["sold_price"] is not None:
            await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
            return
        count = part_count(part)
        take = data.get("take") or count
        if take > count:
            await message.answer("Не получилось: на складе уже меньше штук, чем ты продаёшь.")
            return
        target = data["item_id"]
        if take < count:
            target = split_part(target, take)
            if target is None:
                await message.answer("Не получилось отделить проданные штуки.")
                return
        if not sell_part(target, price):
            await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
            return
        await stock.show_card(message, target, edit=edit)
        await clients.ask_buyer(message, f"p:{target}")
    else:
        build = get_build(data["item_id"])
        if build is None or build["status"] == "sold":
            await message.answer("Не получилось: сборка уже продана или удалена.")
            return
        sell_build(data["item_id"], price, build_costs(data["item_id"])["total"])
        await builds.show_build(message, data["item_id"], edit=edit)
        await clients.ask_buyer(message, f"b:{data['item_id']}")


@router.message(Sale.waiting, F.text, ~F.text.startswith("/"))
async def on_sale_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    price = parse_value(SALE_FIELD, "number", message.text)
    if price is None:
        await message.answer("Не понял цену 🤔 Напиши число, например 250 (0 тоже можно).")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    cost = data.get("cost") or 0
    if price < cost:  # продажа в минус: сначала предупреждаем
        sent = await message.answer(
            "⚠️ <b>Продажа в минус</b>\n"
            f"Себестоимость: {money_text(cost)}\n"
            f"Цена продажи: {money_text(price)}\n"
            f"Убыток: <b>{money_text(cost - price)}</b>\n\n"
            "Продать всё равно? Или напиши другую цену.",
            reply_markup=kb([[btn("✅ Да, продать", "saleok")], [btn("❌ Отмена", data["back"])]]),
        )
        await state.update_data(pending=price, prompt_id=sent.message_id)
        return
    await state.clear()
    await finish_sale(message, data, price, edit=False)


@router.callback_query(Sale.waiting, F.data == "saleok")
async def cb_sale_confirm(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if data.get("pending") is None or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await state.clear()
    await cb.answer()
    await finish_sale(cb.message, data, data["pending"], edit=True)


def refund_note(paid):
    return f".\n\nДолг убран. Клиент уже заплатил {money_text(paid)}: верни ему эти деньги." if paid else ""


@router.callback_query(F.data.startswith("unsell:"))
async def cb_unsell_part(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Деталь не в истории", show_alert=True)
        return
    paid = cancel_sale(f"p:{part_id}")
    unsell_part(part_id)
    part_id = release_part(part_id)  # вернулась на склад: сливается с такими же
    await cb.answer("Продажа отменена, деталь вернулась в склад" + refund_note(paid), show_alert=bool(paid))
    await stock.show_card(cb.message, part_id, edit=True)


@router.callback_query(F.data.startswith("bunsell:"))
async def cb_unsell_build(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Сборка не в истории", show_alert=True)
        return
    paid = cancel_sale(f"b:{build_id}")
    unsell_build(build_id)
    await cb.answer("Продажа отменена, сборка снова в разделе сборок" + refund_note(paid), show_alert=bool(paid))
    await builds.show_build(cb.message, build_id, edit=True)

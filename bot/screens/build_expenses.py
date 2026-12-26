"""Прочие расходы сборки и авто-расход на каждую сборку."""
from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.catalog import EXPENSE_PRESETS
from bot.database import get_setting_number, set_setting
from bot.parsing import parse_value
from bot.states import EXPENSE_FIELD, ExpenseForm, OVERHEAD_FIELD, OverheadForm
from bot.storage import add_expense, delete_expense, get_build, get_expense, list_expenses, set_expense_amount
from bot.texts import esc, money_text
from bot.ui import btn, kb, remove_keyboard, show
from bot.screens.builds import show_builds
from bot.screens.stock import build_sold_alert

router = Router()


async def show_expenses(message, build_id, edit):
    build = get_build(build_id)
    if build is None:
        await show(message, "Сборка не найдена.", kb([[btn("⬅️ К сборкам", "builds")]]), edit)
        return
    items = list_expenses(build_id)
    total = sum(e["amount"] for e in items)
    text = f"💸 <b>Прочие расходы</b> · {esc(build['name'])}\nВсего: {money_text(total)}"
    if not items:
        text += "\n\nПока ничего не добавлено."
    text += "\n\n<i>Сумма прибавляется к себестоимости сборки.</i>"
    rows = [[btn(f"{e['label']} — {money_text(e['amount'])}", f"bexpitem:{e['id']}")] for e in items]
    for i, label in enumerate(EXPENSE_PRESETS):
        rows.append([btn(f"➕ {label}", f"bexpadd:{build_id}:{i}")])
    rows.append([btn("➕ Другое (своё название)", f"bexpoth:{build_id}")])
    rows.append([btn("⬅️ К сборке", f"bld:{build_id}")])
    await show(message, text, kb(rows), edit)


# --- прочие расходы сборки ---
async def expense_prompt(message, state, build_id, text, edit):
    """Задаёт вопрос про расход; запоминает id сообщения, чтобы потом убрать у него кнопки."""
    markup = kb([[btn("❌ Отмена", f"bexp:{build_id}")]])
    if edit:
        await show(message, text, markup, True)
        prompt_id = message.message_id
    else:
        sent = await message.answer(text, reply_markup=markup)
        prompt_id = sent.message_id
    await state.update_data(prompt_id=prompt_id)


async def open_expense_build(cb, build_id):
    """Сборка должна существовать и не быть проданной, иначе False."""
    build = get_build(build_id)
    if build is None:
        await cb.answer("Сборка не найдена", show_alert=True)
        return False
    if await build_sold_alert(cb, build):
        return False
    return True


@router.callback_query(F.data.startswith("bexp:"))
async def cb_expenses(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    build_id = int(cb.data.split(":")[1])
    if not await open_expense_build(cb, build_id):
        return
    await show_expenses(cb.message, build_id, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("bexpadd:"))
async def cb_expense_add_preset(cb: CallbackQuery, state: FSMContext):
    _, build_id, idx = cb.data.split(":")
    build_id, idx = int(build_id), int(idx)
    if idx >= len(EXPENSE_PRESETS) or not await open_expense_build(cb, build_id):
        return
    label = EXPENSE_PRESETS[idx]
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="preset", build_id=build_id, label=label)
    await expense_prompt(
        cb.message, state, build_id,
        f"💸 <b>{esc(label)}</b>\nНапиши сумму числом. Она прибавится к тому, что уже записано.\n"
        "<i>Например: 10</i>", edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("bexpoth:"))
async def cb_expense_add_other(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    if not await open_expense_build(cb, build_id):
        return
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="other_name", build_id=build_id)
    await expense_prompt(cb.message, state, build_id,
                         "💸 <b>Другой расход</b>\nНапиши название.\n<i>Например: переходник, пыльники</i>",
                         edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("bexpitem:"))
async def cb_expense_item(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    await show(
        cb.message,
        f"💸 <b>{esc(exp['label'])}</b>\nСумма: {money_text(exp['amount'])}",
        kb([
            [btn("✏️ Изменить сумму", f"bexped:{exp['id']}")],
            [btn("🗑 Удалить", f"bexpdel:{exp['id']}")],
            [btn("⬅️ Назад", f"bexp:{exp['build_id']}")],
        ]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("bexped:"))
async def cb_expense_edit(cb: CallbackQuery, state: FSMContext):
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="edit", build_id=exp["build_id"], exp_id=exp["id"])
    await expense_prompt(
        cb.message, state, exp["build_id"],
        f"✏️ <b>{esc(exp['label'])}</b>\nСейчас: {money_text(exp['amount'])}\n"
        "Напиши новую сумму (она заменит старую).", edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("bexpdel:"))
async def cb_expense_delete(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    delete_expense(exp["id"])
    await cb.answer("Удалено")
    await show_expenses(cb.message, exp["build_id"], edit=True)


@router.message(ExpenseForm.waiting, F.text, ~F.text.startswith("/"))
async def on_expense_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    build = get_build(data["build_id"])
    if build is None or build["status"] == "sold":
        await state.clear()
        await message.answer("Сборка уже недоступна для изменений.")
        return
    mode = data["mode"]
    if mode == "other_name":
        label = message.text.strip()[:60]
        if not label:
            await message.answer("Название пустое, напиши ещё раз.")
            return
        await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
        await state.update_data(mode="other_amount", label=label)
        await expense_prompt(message, state, data["build_id"],
                             f"💸 <b>{esc(label)}</b>\nТеперь сумма числом.\n<i>Например: 15</i>", edit=False)
        return
    amount = parse_value(EXPENSE_FIELD, "number", message.text)
    if amount is None:
        await message.answer("Не понял сумму 🤔 Напиши число больше нуля, например 10.")
        return
    if mode == "preset":
        add_expense(data["build_id"], data["label"], amount, accumulate=True)
    elif mode == "other_amount":
        add_expense(data["build_id"], data["label"], amount, accumulate=False)
    elif mode == "edit":
        if get_expense(data["exp_id"]) is None:
            await state.clear()
            await message.answer("Эта запись уже удалена.")
            return
        set_expense_amount(data["exp_id"], amount)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_expenses(message, data["build_id"], edit=False)


# --- авто-расходы на каждую сборку ---
@router.callback_query(F.data == "bover")
async def cb_overhead(cb: CallbackQuery, state: FSMContext):
    await state.set_state(OverheadForm.waiting)
    await state.update_data(prompt_id=cb.message.message_id)
    await show(
        cb.message,
        "⚙️ <b>Авто-расходы на сборку</b>\n"
        f"Сейчас: {money_text(get_setting_number('overhead', 0.0))}\n\n"
        "Эта сумма автоматически прибавляется к себестоимости каждой сборки: термопаста, хомуты "
        "и прочие мелочи, которые не хочется записывать каждый раз.\n"
        "Напиши сумму числом. <b>0</b> отключает авто-расходы.\n"
        "<i>В уже проданных сборках сумма не меняется.</i>",
        kb([[btn("❌ Отмена", "builds")]]),
        True,
    )
    await cb.answer()


@router.message(OverheadForm.waiting, F.text, ~F.text.startswith("/"))
async def on_overhead(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    value = parse_value(OVERHEAD_FIELD, "number", message.text)
    if value is None:
        await message.answer("Не понял сумму 🤔 Напиши число (0 тоже можно).")
        return
    set_setting("overhead", value)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_builds(message, edit=False)

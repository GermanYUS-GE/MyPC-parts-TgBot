"""Покупка целиком: общая цена и детали без цены. Прибыль по таким покупкам."""
from datetime import timedelta

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import dates
from bot.cards import render_card, seller_btn
from bot.catalog import CATEGORIES, short_title
from bot.config import HISTORY_LIMIT
from bot.dates import day_text, parse_day
from bot.drafts import LOT_CATS, _num, drop_draft, load_draft, lot_fit, lot_shares, save_draft
from bot.parsing import parse_value
from bot.people import get_client, seller_line
from bot.pricing import margin_text
from bot.states import Form, LOT_FIX_FIELD, LOT_PRICE_FIELD, LotForm
from bot.storage import get_lot, list_lots, lot_result, save_lot
from bot.texts import esc, field_active, money_text, plain, profit_text
from bot.ui import btn, chunk, ic, icon_btn, kb, remove_keyboard, show
from bot.screens import forms, menu

router = Router()


LOT_NOTE = "<i>Это себестоимость, а не рыночная цена.</i>"


def lot_item_title(item):
    data = item["data"]
    text = str(data.get("name", "—"))
    count = data.get("count")
    if isinstance(count, (int, float)) and count > 1:
        text += f" ×{int(count)}"
    return text


def lot_head(draft):
    return (f"🛒 <b>Покупка целиком</b> · {money_text(draft['price'])} · "
            f"{day_text(draft.get('day')) if draft.get('day') else 'без даты'}")


async def show_lot(message, chat_id, edit):
    """Экран долей: детали покупки и сколько из цены приходится на каждую."""
    draft = load_draft(chat_id)
    if draft is None:
        await show(message, "🛒 Недописанной покупки нет.",
                   kb([[btn("🛒 Новая покупка целиком", "lotnew")], [btn("⬅️ Назад", "parts")]]), edit)
        return
    items = draft["items"]
    shares, problem = lot_shares(draft["price"], items)
    lines = [lot_head(draft), f"Деталей: {len(items)}"]
    seller = get_client(draft.get("seller"))
    lines += ([seller_line(seller["id"])] if seller else []) + [""]
    if not items:
        lines.append("Пока нет ни одной детали. Нажми «➕ Деталь».")
    rows = []
    for i, (item, share) in enumerate(zip(items, shares)):
        pin = "📌 " if item.get("fixed") is not None else ""
        line = f"{i + 1}. {pin}{lot_item_title(item)} — {money_text(share)}"
        lines.append(f"{ic(item['cat'])} {esc(line)}")
        rows.append([btn(line, f"lotit:{i}")])
    if items:
        lines += ["", "Цена поделена по характеристикам. Нажми на деталь, чтобы вписать свою цену (📌): "
                      "остаток бот поделит между остальными.", LOT_NOTE]
    if problem:
        lines += ["", f"⚠️ {esc(problem)}"]
    rows.append([btn("➕ Деталь", "lotadd")])
    if problem and all(it.get("fixed") is not None for it in items) and items:
        rows.append([btn("⚖️ Подогнать пропорционально", "lotfit")])
    rows.append([btn(f"💰 Цена покупки: {money_text(draft['price'])}", "lotp"),
                 btn("📅 Дата", "lotd")])
    rows.append([seller_btn("d", 0, draft.get("seller"))])
    if items:
        rows.append([btn("✅ Сохранить на склад", "lotsave")])
    rows.append([btn("🗑 Удалить черновик", "lotdel")])
    rows.append([btn("⬅️ К категориям", "parts")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_lot_added(message, draft, item, edit):
    text = (f"{lot_head(draft)}\n\n✅ Добавлено: <b>{esc(lot_item_title({'data': item}))}</b>\n"
            f"Деталей в покупке: {len(draft['items'])}")
    await show(message, text, kb([
        [btn("➕ Ещё деталь", "lotadd")],
        [btn("✅ К распределению цены", "lotv")],
    ]), edit)


async def show_lot_item(message, chat_id, idx, edit):
    draft = load_draft(chat_id)
    if draft is None or not (0 <= idx < len(draft["items"])):
        await show_lot(message, chat_id, edit)
        return
    item = draft["items"][idx]
    shares, _ = lot_shares(draft["price"], draft["items"])
    fake = {"cat": item["cat"], "data": dict(item["data"], price=shares[idx]),
            "added_at": draft.get("day"), "lot_id": None}
    fixed = item.get("fixed") is not None
    text = (render_card(fake) + "\n\n"
            + ("📌 Цена вписана вручную" if fixed else "⚖️ Цена посчитана по характеристикам")
            + "\n" + LOT_NOTE)
    rows = [[btn("📌 Вписать цену", f"lotfix:{idx}")]]
    if fixed:
        rows.append([btn("🧹 Снять вписанную цену", f"lotunfix:{idx}")])
    rows.append([btn("✏️ Изменить характеристики", f"lotedit:{idx}")])
    rows.append([btn("🗑 Убрать из покупки", f"lotrm:{idx}")])
    rows.append([btn("⬅️ К покупке", "lotv")])
    await show(message, text, kb(rows), edit)


async def ask_lot_price(message, state, edit, editing):
    await state.set_state(LotForm.price)
    text = ("🛒 <b>Покупка целиком</b>\n\nСколько заплатил за всю покупку? Напиши число.\n"
            "<i>Например: 400</i>")
    back = "lotv" if editing else "parts"
    sent = await show(message, text, kb([[btn("❌ Отмена", back)]]), edit)
    await state.update_data(prompt_id=sent.message_id, lot_editing=editing)


async def ask_lot_day(message, state, edit):
    await state.set_state(LotForm.day)
    today = dates.now_dt().date()
    data = await state.get_data()
    sent = await show(message,
                      "🛒 <b>Покупка целиком</b>\n\n📅 Когда купил? Выбери кнопкой или напиши дату, "
                      "например <b>25.11.2026</b> или <b>25.11</b>.",
                      kb([[btn("Сегодня", f"lotday:{today.isoformat()}"),
                           btn("Вчера", f"lotday:{(today - timedelta(days=1)).isoformat()}")],
                          [btn("❌ Отмена", "lotv" if data.get("lot_editing") else "parts")]]),
                      edit)
    await state.update_data(prompt_id=sent.message_id)


async def show_lot_categories(message, edit):
    buttons = [icon_btn(c, short_title(c), f"lotcat:{c}") for c in LOT_CATS]
    rows = chunk(buttons, 2)
    rows.append([btn("⬅️ К покупке", "lotv")])
    await show(message, "🛒 <b>Покупка целиком</b>\n\nКакую деталь добавить?\n"
                        "<i>Шаги обычные, только цену бот не спрашивает: она посчитается из общей.</i>",
               kb(rows), edit)


@router.callback_query(F.data == "lot")
async def cb_lot(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    draft = load_draft(cb.message.chat.id)
    if draft is None:
        await ask_lot_price(cb.message, state, edit=True, editing=False)
    else:
        await show(cb.message,
                   f"{lot_head(draft)}\nДеталей: {len(draft['items'])}\n\n"
                   "Есть недописанная покупка. Продолжить её или начать заново?",
                   kb([[btn("▶️ Продолжить", "lotv")],
                       [btn("🆕 Начать заново", "lotnew")],
                       [btn("⬅️ Назад", "parts")]]), True)
    await cb.answer()


@router.callback_query(F.data == "lotnew")
async def cb_lot_new(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    drop_draft(cb.message.chat.id)
    await ask_lot_price(cb.message, state, edit=True, editing=False)
    await cb.answer()


@router.callback_query(F.data == "lotv")
async def cb_lot_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_lot(cb.message, cb.message.chat.id, edit=True)
    await cb.answer()


@router.callback_query(F.data == "lotp")
async def cb_lot_price_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await ask_lot_price(cb.message, state, edit=True, editing=True)
    await cb.answer()


@router.callback_query(F.data == "lotd")
async def cb_lot_day_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await state.update_data(lot_editing=True)
        await ask_lot_day(cb.message, state, edit=True)
    await cb.answer()


@router.message(LotForm.price, F.text, ~F.text.startswith("/"))
async def on_lot_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    price = parse_value(LOT_PRICE_FIELD, "number", message.text)
    if price is None:
        await message.answer("Не понял цену 🤔 Напиши число больше 0, например 400.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if data.get("lot_editing"):
        draft = load_draft(message.chat.id)
        await state.clear()
        if draft is not None:
            draft["price"] = price
            save_draft(message.chat.id, draft)
        await show_lot(message, message.chat.id, edit=False)
        return
    await state.update_data(lot_price=price)
    await ask_lot_day(message, state, edit=False)


async def finish_lot_day(message, state, day, edit):
    data = await state.get_data()
    await state.clear()
    chat_id = message.chat.id
    if data.get("lot_editing"):
        draft = load_draft(chat_id)
        if draft is not None:
            draft["day"] = day
            save_draft(chat_id, draft)
        await show_lot(message, chat_id, edit)
        return
    if data.get("lot_price") is None:
        await show_lot(message, chat_id, edit)
        return
    save_draft(chat_id, {"price": data["lot_price"], "day": day, "items": []})
    await show_lot_categories(message, edit)


@router.callback_query(LotForm.day, F.data.startswith("lotday:"))
async def cb_lot_day(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer()
    await finish_lot_day(cb.message, state, cb.data.split(":")[1], edit=True)


@router.message(LotForm.day, F.text, ~F.text.startswith("/"))
async def on_lot_day(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    day = parse_day(message.text)
    if day is None or day.year < 2000:
        await message.answer("Не понял дату 🤔 Напиши так: 25.11.2026 или 25.11")
        return
    if day > dates.now_dt().date():
        await message.answer("Эта дата ещё не наступила. Напиши другую.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await finish_lot_day(message, state, day.isoformat(), edit=False)


@router.callback_query(F.data == "lotadd")
async def cb_lot_add(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await show_lot_categories(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("lotcat:"))
async def cb_lot_category(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES or load_draft(cb.message.chat.id) is None:
        await cb.answer("Кнопка устарела. Открой «🛒 Покупка целиком» заново", show_alert=True)
        return
    await state.set_state(Form.waiting)
    await state.update_data(cat=cat_key, idx=0, values={}, single=False, part_id=None, other=False,
                            mode="lot")
    await forms.ask(cb.message, state, edit=True)
    await cb.answer()


def lot_index(cb):
    """Номер детали из кнопки и черновик; (None, None), если кнопка устарела."""
    draft = load_draft(cb.message.chat.id)
    idx = int(cb.data.split(":")[1])
    if draft is None or not (0 <= idx < len(draft["items"])):
        return None, None
    return idx, draft


@router.callback_query(F.data.startswith("lotit:"))
async def cb_lot_item(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        await show_lot(cb.message, cb.message.chat.id, edit=True)
        return
    await show_lot_item(cb.message, cb.message.chat.id, idx, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("lotfix:"))
async def cb_lot_fix(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    shares, _ = lot_shares(draft["price"], draft["items"])
    count = int(_num(item["data"].get("count"), 1))
    whole = f" (все {count} шт. вместе)" if count > 1 else ""
    await state.set_state(LotForm.fix)
    sent = await show(cb.message,
                      f"📌 <b>Цена: {esc(lot_item_title(item))}</b>\n"
                      f"Сейчас: {money_text(shares[idx])}\n"
                      f"Заплачено за покупку: {money_text(draft['price'])}\n\n"
                      f"Сколько стоит эта позиция{whole}? Напиши число.\n"
                      "Остаток бот поделит между деталями без вписанной цены. Если впишешь цены "
                      "всем деталям, их можно будет подогнать под сумму покупки пропорционально.\n"
                      + LOT_NOTE,
                      kb([[btn("⬅️ Назад", f"lotit:{idx}")]]), True)
    await state.update_data(lot_idx=idx, prompt_id=sent.message_id)
    await cb.answer()


@router.message(LotForm.fix, F.text, ~F.text.startswith("/"))
async def on_lot_fix(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    value = parse_value(LOT_FIX_FIELD, "number", message.text)
    if value is None:
        await message.answer("Не понял цену 🤔 Напиши число, например 150.")
        return
    draft = load_draft(message.chat.id)
    idx = data.get("lot_idx")
    if draft is None or idx is None or not (0 <= idx < len(draft["items"])):
        await state.clear()
        await show_lot(message, message.chat.id, edit=False)
        return
    # Сумма может и не сойтись (например, оценил все детали в 500 при покупке за 400):
    # экран долей покажет разницу, а сохранить можно будет, только когда она уйдёт
    draft["items"][idx]["fixed"] = value
    save_draft(message.chat.id, draft)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_lot(message, message.chat.id, edit=False)


@router.callback_query(F.data.startswith("lotunfix:"))
async def cb_lot_unfix(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    draft["items"][idx]["fixed"] = None
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Цена снова считается по характеристикам")
    await show_lot_item(cb.message, cb.message.chat.id, idx, edit=True)


@router.callback_query(F.data.startswith("lotedit:"))
async def cb_lot_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    rows = []
    for i, fld in enumerate(CATEGORIES[item["cat"]]["fields"]):
        if fld["key"] == "price" or not field_active(fld, item["data"]):
            continue
        value = plain(fld, item["data"].get(fld["key"]), item["data"])
        rows.append([btn(f"{fld['label']}: {value}", f"lotef:{idx}:{i}")])
    rows.append([btn("⬅️ Назад", f"lotit:{idx}")])
    await show(cb.message, "✏️ <b>Что изменить?</b>", kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("lotef:"))
async def cb_lot_edit_field(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    fields = CATEGORIES[item["cat"]]["fields"]
    fidx = int(cb.data.split(":")[2])
    if not (0 <= fidx < len(fields)) or fields[fidx]["key"] == "price":
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    fld = fields[fidx]
    current = item["data"].get(fld["key"])
    await state.set_state(Form.waiting)
    await state.update_data(
        cat=item["cat"], idx=fidx, values=dict(item["data"]), single=True, part_id=None,
        other=False, mode="lotedit", lot_idx=idx,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await forms.ask(cb.message, state, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("lotrm:"))
async def cb_lot_remove(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    draft["items"].pop(idx)
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Убрано из покупки")
    await show_lot(cb.message, cb.message.chat.id, edit=True)


@router.callback_query(F.data == "lotfit")
async def cb_lot_fit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    draft = load_draft(cb.message.chat.id)
    if draft is None or not lot_fit(draft):
        await cb.answer("Подогнать нечего", show_alert=True)
        await show_lot(cb.message, cb.message.chat.id, edit=True)
        return
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Цены подогнаны под сумму покупки")
    await show_lot(cb.message, cb.message.chat.id, edit=True)


@router.callback_query(F.data == "lotsave")
async def cb_lot_save(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    chat_id = cb.message.chat.id
    draft = load_draft(chat_id)
    if draft is None or not draft["items"]:
        await cb.answer("В покупке нет деталей", show_alert=True)
        return
    shares, problem = lot_shares(draft["price"], draft["items"])
    if problem:
        await cb.answer(problem, show_alert=True)
        return
    items = [(it["cat"], dict(it["data"], price=share)) for it, share in zip(draft["items"], shares)]
    seller = get_client(draft.get("seller"))
    save_lot(draft["price"], draft.get("day"), items, seller["id"] if seller else None)
    drop_draft(chat_id)
    lines = ["✅ <b>Покупка сохранена на склад</b>",
             f"{money_text(draft['price'])} · "
             f"{day_text(draft.get('day')) if draft.get('day') else 'без даты'} · деталей: {len(items)}"] + ([seller_line(seller["id"])] if seller else []) + [""]
    for (cat_key, data), it in zip(items, draft["items"]):
        lines.append(f"{ic(cat_key)} {esc(lot_item_title(it))} — {money_text(data['price'])}")
    await cb.answer("Сохранено")
    await show(cb.message, "\n".join(lines),
               kb([[btn("🧩 К категориям", "parts")], [btn("🏠 Главное меню", "home")]]), True)


@router.callback_query(F.data == "lotdel")
async def cb_lot_delete(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, "Удалить недописанную покупку? На склад ничего не попадёт.",
               kb([[btn("🗑 Да, удалить", "lotdelok"), btn("Отмена", "lotv")]]), True)
    await cb.answer()


@router.callback_query(F.data == "lotdelok")
async def cb_lot_delete_ok(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    drop_draft(cb.message.chat.id)
    await cb.answer("Черновик удалён")
    await show(cb.message, menu.PARTS_TEXT, menu.parts_menu(), True)


# --- прибыль по покупкам целиком ---
@router.callback_query(F.data == "lots")
async def cb_lots(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    lots = list_lots()
    text = "🛒 <b>Покупки целиком</b>\n\n"
    text += "<i>Кнопка: дата · цена покупки → сколько уже вернулось</i>" if lots else "Пока ни одной."
    if len(lots) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(lots)}.</i>"
    rows = []
    for lot in lots[:HISTORY_LIMIT]:
        day = day_text(lot["day"]) if lot["day"] else "без даты"
        rows.append([btn(f"{day} · {money_text(lot['price'])} → {money_text(lot_result(lot['id'])['revenue'])}",
                         f"lotinfo:{lot['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(cb.message, text, kb(rows), True)
    await cb.answer()


@router.callback_query(F.data.startswith("lotinfo:"))
async def cb_lot_info(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    lot_id = int(cb.data.split(":")[1])
    if get_lot(lot_id) is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    await show_lot_info(cb.message, lot_id, True)
    await cb.answer()


async def show_lot_info(message, lot_id, edit):
    lot = get_lot(lot_id)
    r = lot_result(lot["id"])
    lines = [f"🛒 <b>Покупка {day_text(lot['day']) if lot['day'] else 'без даты'} "
             f"за {money_text(lot['price'])}</b>", "",
             f"💵 Вернулось с продаж: {money_text(r['revenue'])} ({r['sold_count']:.0f} шт.)",
             f"📦 Ещё не продано по закупке: {money_text(r['left'])} ({r['left_count']:.0f} шт.)"]
    gone = round(lot["price"] - r["left"] - r["sold_cost"], 2)
    if gone > 0:
        lines.append(f"🗑 Удалено или цена изменена: {money_text(gone)}")
    lines.append("")
    if r["sold_count"]:
        lines += [f"📈 Прибыль по проданному: <b>{profit_text(r['revenue'] - r['sold_cost']) or '0'}</b>",
                  margin_text(r["sold_cost"], r["revenue"])]
    rest = round(lot["price"] - r["revenue"], 2)
    lines.append(f"До окупаемости осталось: {money_text(rest)}" if rest > 0
                 else f"✅ Покупка окупилась, сверху {money_text(-rest)}")
    lines.append("<i>У деталей в проданных сборках выручка — их доля в цене сборки.</i>")
    if get_client(lot["seller_id"]):
        lines.insert(1, seller_line(lot["seller_id"]))
    await show(message, "\n".join(lines), kb([[seller_btn("l", lot_id, lot["seller_id"])], [btn("⬅️ К покупкам", "lots")]]), edit)

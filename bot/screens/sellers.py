"""Продавцы: у кого куплены детали и покупки целиком."""
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.client_book import client_stats
from bot.dates import day_text
from bot.people import buys_text, current_seller, get_client, seller_line, set_seller
from bot.storage import get_part
from bot.texts import cut, esc, money_text, title_in_build
from bot.ui import btn, kb, page_rows, remove_keyboard, show
from bot.screens import clients, purchases, stock

router = Router()


def seller_button(s, data):
    label = s["client"]["name"] + (f" · {buys_text(s)}" if s["buys"] else "")
    return btn(f"{'🏪' if s['is_seller'] else '👤'} {label}", data)


def sellers_first(stats):
    """Для выбора продавца: сначала продавцы (у кого покупал недавно), потом клиенты."""
    return sorted(stats.values(), key=lambda s: (s["is_seller"], s["buys"][0]["day"] if s["buys"] else "", s["last"]), reverse=True)


async def show_sellers(message, edit, page=0):
    stats = [s for s in sellers_first(client_stats()) if s["is_seller"]]
    lines = ["🏪 <b>Продавцы</b>"]
    if stats:
        lines += [f"Всего: {len(stats)}", "", "<i>Лавки и люди, у которых ты покупаешь. Продавца можно указать в карточке детали "
                  "или у покупки целиком.</i>"]
    else:
        lines += ["", "Пока никого нет. Добавь лавку или человека, у которого покупаешь, или укажи продавца в карточке детали."]
    part, nav = page_rows(stats, page, "sl:list")
    rows = [[btn("➕ Новый продавец", "sl:new")]] + [[seller_button(s, f"k:card:{s['client']['id']}")] for s in part] + nav
    await show(message, "\n".join(lines), kb(rows + [[btn("⬅️ Назад", "home")]]), edit)


async def show_seller_target(message, target, item_id, edit):
    if target == "p":
        await stock.show_card(message, item_id, edit)
    elif target == "l":
        await purchases.show_lot_info(message, item_id, edit)
    else:
        await purchases.show_lot(message, message.chat.id, edit)


@router.message(Command("sellers"))
async def cmd_sellers(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_sellers(message, edit=False)


@router.callback_query(F.data.regexp(r"^sl:list:\d+$"))
async def cb_sellers(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_sellers(cb.message, True, int(cb.data.split(":")[2]))
    await cb.answer()


@router.callback_query(F.data == "sl:new")
async def cb_seller_new(cb: CallbackQuery, state: FSMContext):
    await clients.ask_client_name(cb.message, state, edit=True, seller="new")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^sl:buys:\d+:\d+$"))
async def cb_seller_buys(cb: CallbackQuery, state: FSMContext):
    seller_id, page = map(int, cb.data.split(":")[2:])
    if not await clients.client_exists(cb, seller_id):
        return
    await state.clear()
    s = client_stats()[seller_id]
    part, nav = page_rows(s["buys"], page, f"sl:buys:{seller_id}")
    rows = [[btn(cut((f"{day_text(x['day'])} " if x["day"] else "") + x["title"]
                     + (f" · {money_text(x['price'])}" if x["price"] is not None else ""), 100), x["data"])] for x in part]
    await show(cb.message, f"🛒 <b>Куплено у: {esc(s['client']['name'])}</b>\n{buys_text(s)}\n\n"
               "<i>📦 на складе · 🛠 в сборке · 💵 продано</i>",
               kb(rows + nav + [[btn("⬅️ Назад", f"k:card:{seller_id}")]]), True)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^sl:(who|set|newfor|back):[pld]:\d+(:\d+)?$"))
async def cb_seller_pick(cb: CallbackQuery, state: FSMContext):
    _, action, target, item_id, *rest = cb.data.split(":")
    item_id, number, chat_id = int(item_id), int(rest[0]) if rest else 0, cb.message.chat.id
    exists, seller_id = current_seller(target, item_id, chat_id)
    if not exists:
        await cb.answer("Этой детали или покупки уже нет", show_alert=True)
        return
    if action == "newfor":
        await clients.ask_client_name(cb.message, state, edit=True, seller=f"{target}:{item_id}")
        await cb.answer()
        return
    if action == "set" and number and not await clients.client_exists(cb, number):
        return
    await state.clear()
    if action != "who":
        if action == "set":
            set_seller(target, item_id, number or None, chat_id)
        await show_seller_target(cb.message, target, item_id, True)
        await cb.answer("Сохранено" if action == "set" else None)
        return
    part, nav = page_rows(sellers_first(client_stats()), number, f"sl:who:{target}:{item_id}")
    rows = [[seller_button(s, f"sl:set:{target}:{item_id}:{s['client']['id']}")] for s in part] + nav
    rows.append([btn("➕ Новый продавец", f"sl:newfor:{target}:{item_id}")])
    if get_client(seller_id):
        rows.append([btn("👁 Открыть карточку", f"k:card:{seller_id}"), btn("🚫 Убрать", f"sl:set:{target}:{item_id}:0")])
    item = get_part(item_id) if target == "p" else None
    what = f"🧩 <b>{esc(title_in_build(item))}</b>" if item else "🛒 <b>Покупка целиком</b>"
    if item and item["lot_id"]:
        what += "\n<i>Деталь из покупки целиком: продавец запишется всей покупке.</i>"
    await show(cb.message, f"{what}\n{seller_line(seller_id)}\n\nУ кого куплено?",
               kb(rows + [[btn("⬅️ Назад", f"sl:back:{target}:{item_id}")]]), True)
    await cb.answer()

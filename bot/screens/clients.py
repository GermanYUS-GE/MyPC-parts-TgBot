"""Клиенты: карточки, контакты, обращения, покупатель у продажи, источники."""
import json
import re
from collections import defaultdict
from contextlib import closing

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import dates
from bot.client_book import client_stats, delete_client, merge_clients
from bot.database import db, set_setting
from bot.dates import day_text
from bot.debt_records import cancel_text, sale_debt
from bot.finance import get_move, is_past_move, list_money, money_started, record_money
from bot.parsing import parse_money
from bot.people import (APPEAL_REASONS, CLIENT_SOURCES, CONTACT_KINDS, add_appeal, add_client, all_clients,
                        buys_text, contact_key, contact_text, current_seller, custom_sources, delete_appeal,
                        get_appeal, get_client, get_sale, guess_contact, is_only_seller, list_sales,
                        set_buyer, set_seller, text_key, update_appeal, update_client)
from bot.plan_records import list_reminders, plan_when
from bot.states import ClientForm
from bot.texts import cut, esc, money_text, plural, profit_text
from bot.ui import SALE_ARG, btn, chunk, client_cb, kb, page_rows, remove_keyboard, show
from bot.screens import debts, sellers

router = Router()


def client_button(s, data):
    label = s["client"]["name"]
    if s["sales"]:
        label += " · " + plural(len(s["sales"]), "покупка", "покупки", "покупок")
    if s["owed"] + s["own"] > 0:
        label += f" · 💳 {money_text(s['owed'] + s['own'])}"
    return btn(f"{'🏪' if is_only_seller(s) else '👤'} {label} · {day_text(s['last'])}", data)


async def show_clients(message, edit, page=0):
    stats = sorted((s for s in client_stats().values() if s["is_client"]), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    lines = ["👥 <b>Клиенты</b>"]
    if stats:
        lines += [f"Всего: {len(stats)} · купили повторно: {sum(s['days'] > 1 for s in stats)}", "",
                  "<i>Сверху те, с кем общался последними. Найти клиента можно и сообщением: "
                  "имя или часть номера.</i>"]
    else:
        lines += ["", "Пока никого нет. Добавь первого клиента или укажи покупателя при продаже."]
    part, nav = page_rows(stats, page, "k:list")
    rows = [[btn("➕ Новый клиент", "k:new")]]
    extra = [btn("💳 Кто должен", "dt:list")] if any(s["owed"] or s["own"] for s in stats) else []
    rows += ([extra] if extra else []) + [[client_button(s, f"k:card:{s['client']['id']}")] for s in part] + nav
    if stats:
        rows.append([btn("📊 Откуда приходят", "k:stat")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, "\n".join(lines), kb(rows), edit)


def client_events(s):
    """Покупки и обращения одной лентой: (когда, строка, данные кнопки)."""
    out = [(str(x["at"]), f"💵 {x['title']} → {money_text(x['price'])}",
            ("f:view:" if x["key"][0] == "p" else "f:bld:") + x["key"][2:]) for x in s["sales"]]
    for a in s["appeals"]:
        text = a["reason"] + (f": {a['note']}" if a["note"] else "")
        out.append((a["created_at"], text + (f" (+{money_text(a['paid'])})" if a["paid"] else ""), f"k:app:{a['id']}"))
    for d in s["debts"]:
        note = f": {d['note']}" if d["note"] else ""
        own = "личный долг" if d["kind"] == "own" else "долг"
        out.append((d["created_at"], f"💳 Записан {own} {money_text(d['amount'])}{note}", f"dt:card:{d['id']}"))
    with closing(db()) as conn:
        pays = [dict(r) for r in conn.execute("SELECT p.* FROM debt_pays p JOIN debts d ON d.id = p.debt_id "
                                              "WHERE d.client_id = ? ORDER BY p.id DESC", (s["client"]["id"],))]
    out += [(p["created_at"], f"💥 Долг списан: {money_text(p['amount'])}" if p["lost"] else
             f"✅ Вернули долг: {money_text(p['amount'])}", f"dt:card:{p['debt_id']}") for p in pays]
    out += [(c["created_at"], cancel_text(c), "hc:0") for c in s["cancels"]]
    return sorted(out, key=lambda e: e[0], reverse=True)


async def show_client(message, client_id, edit):
    s = client_stats().get(client_id)
    if s is None:
        await show(message, "Клиент не найден (возможно, уже удалён).", kb([[btn("⬅️ К клиентам", "k:list:0")]]), edit)
        return
    c, only_seller = s["client"], is_only_seller(s)
    lines = [f"{'🏪' if only_seller else '👤'} <b>{esc(c['name'])}</b>"] + [esc(contact_text(x)) for x in c["contacts"]]
    if c["source"]:
        lines.append(f"📍 Откуда: {esc(c['source'])}")
    if c["note"]:
        lines.append(f"📝 {esc(c['note'])}")
    if s["owed"]:
        lines.append(f"💳 Долг бизнесу: <b>{money_text(s['owed'])}</b>")
    if s["own"]:
        lines.append(f"🤝 Долг лично тебе: <b>{money_text(s['own'])}</b> <i>(в капитал не входит)</i>")
    reminders = list_reminders("r.status != 'done' AND r.client_id = ?", client_id)
    lines += [f"📅 {plan_when(r)}: {esc(cut(r['text'], 80))}" for r in reminders[:3]]
    if s["is_seller"]:
        lines += ["", f"🛒 Куплено у него: {buys_text(s)}" if s["buys"] else
                  "🛒 Пока ничего не куплено. Продавца можно указать в карточке детали или у покупки целиком."]
    if only_seller:
        rows = [[btn(f"🛒 Что куплено ({len(s['buys'])})", f"sl:buys:{client_id}:0")]] if s["buys"] else []
        rows.append([btn("📅 Запланировать", f"rm:new:{client_id}")]
                    + ([btn("🔀 Объединить", f"k:merge:{client_id}:0")] if len(all_clients()) > 1 else []))
        if reminders:
            rows.append([btn(f"📅 Планы ({len(reminders)})", f"rm:list:{client_id}")])
        rows.append([btn("✏️ Изменить", f"k:edit:{client_id}"), btn("⬅️ К продавцам", "sl:list:0")])
        await show(message, "\n".join(lines), kb(rows), edit)
        return
    lines += ["", f"💵 Покупок: {len(s['sales'])}" + (f" · на {money_text(s['bought'])}" if s["sales"] else "")]
    counts = defaultdict(int)
    for a in s["appeals"]:
        counts[a["reason"]] += 1
    top = sorted(counts.items(), key=lambda x: -x[1])[:5]
    lines.append(f"💬 Обращений: {len(s['appeals'])}"
                 + (" (" + ", ".join(f"{esc(r)} {n}" for r, n in top) + ")" if top else ""))
    if s["sales"] or s["paid"]:
        lines.append(f"📈 Заработал: <b>{profit_text(s['earned']) or '0'}</b>"
                     + (f", из них за работу {money_text(s['paid'])}" if s["paid"] else ""))
    events = client_events(s)
    if events:
        lines += ["", "🕓 <b>История</b>"]
        lines += [f"{day_text(at)} {esc(cut(text, 120))}" for at, text, _ in events[:8]]
    rows = []
    today = dates.now_dt().date().isoformat()
    for x in s["sales"][:1]:  # только что продал: отсюда можно отметить долг и гарантию
        if str(x["at"])[:10] == today:
            rows.append([btn(cut(f"💵 {x['title']} за {money_text(x['price'])}: оплата, гарантия", 60), f"k:sale:{x['key']}")])
    debt_row = [btn("✅ Долг вернули", f"dt:cl:{client_id}")] if s["owed"] or s["own"] else []
    rows.append(debt_row + [btn("💳 Записать долг", f"dt:new:{client_id}")])
    rows.append([btn("📅 Запланировать", f"rm:new:{client_id}"), btn("➕ Обращение", f"k:ask:{client_id}")])
    if reminders:
        rows.append([btn(f"📅 Планы ({len(reminders)})", f"rm:list:{client_id}")])
    link = [btn("🔗 Привязать продажу", f"k:sales:{client_id}:0")]
    if len(all_clients()) > 1:
        link.append(btn("🔀 Объединить", f"k:merge:{client_id}:0"))
    rows.append(link)
    if s["buys"]:
        rows.append([btn(f"🛒 Что куплено у него ({len(s['buys'])})", f"sl:buys:{client_id}:0")])
    if events:
        rows.append([btn(f"🕓 Открыть историю ({len(events)})", f"k:hist:{client_id}:0")])
    rows.append([btn("✏️ Изменить", f"k:edit:{client_id}"), btn("⬅️ К клиентам", "k:list:0")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def client_ask(message, state, step, text, rows, edit, **data):
    """Задаёт вопрос и ждёт ответ текстом. Прежний недописанный вопрос забывается."""
    await state.clear()
    sent = await show(message, text, kb(rows), edit)
    await state.set_state(ClientForm.waiting)
    await state.update_data(step=step, prompt_id=sent.message_id, **data)


async def ask_client_name(message, state, edit, sale="", seller=""):
    """sale: чья это покупка. seller: «new» — просто продавец, «p:12» — сразу указать его у детали или покупки."""
    if seller:
        back = "sl:list:0" if seller == "new" else f"sl:who:{seller}:0"
        text = "🏪 <b>Новый продавец</b>\n\nКак называется лавка или как зовут человека?"
    else:
        back, text = f"k:who:{sale}" if sale else "k:list:0", "👤 <b>Новый клиент</b>\n\nКак зовут?"
    await client_ask(message, state, "name", text, [[btn("❌ Отмена", back)]], edit, sale=sale, seller=seller)


async def ask_contacts(message, state, client_id, new, edit):
    """new=1: шаг добавления нового клиента, 0: правка из карточки."""
    c = get_client(client_id)
    lines = [f"👤 <b>{esc(c['name'])}</b>", ""] + [esc(contact_text(x)) for x in c["contacts"]]
    lines.append("Добавить ещё контакт?" if c["contacts"] else "Как связаться?")
    lines.append("<i>Выбери кнопкой или сразу напиши: номер, @ник, имя в Facebook.</i>")
    rows = chunk([btn(f"{icon} {title}", f"k:ckind:{client_id}:{new}:{kind}")
                  for kind, (icon, title) in CONTACT_KINDS.items()], 2)
    rows += [[btn(f"🗑 {cut(contact_text(x), 40)}", f"k:cdel:{client_id}:{new}:{contact_key(x)}")] for x in c["contacts"]]
    if new and c["kind"] == "seller":  # откуда пришёл, у продавца не спрашиваем
        rows.append([btn("✅ Готово" if c["contacts"] else "Пропустить", f"k:card:{client_id}")])
    elif new:
        rows.append([btn("➡️ Дальше" if c["contacts"] else "Пропустить", f"k:src:{client_id}")])
    else:
        rows.append([btn("✅ Готово", f"k:card:{client_id}")])
    await client_ask(message, state, "contact", "\n".join(lines), rows, edit, client_id=client_id, new=new, kind=None)


async def ask_source(message, state, client_id, edit):
    rows = chunk([btn(x, f"k:srcset:{client_id}:{text_key(x)}") for x in CLIENT_SOURCES + custom_sources()], 2)
    rows.append([btn("Пропустить", f"k:card:{client_id}")])
    await client_ask(message, state, "source",
                     f"👤 <b>{esc(get_client(client_id)['name'])}</b>\n\nОткуда пришёл в первый раз?\n"
                     "<i>Нет в списке? Напиши свой вариант, он запомнится и станет кнопкой.</i>",
                     rows, edit, client_id=client_id)


def appeal_head(appeal):
    client = get_client(appeal["client_id"])
    return f"💬 <b>{esc(client['name'] if client else '—')}</b> · {esc(appeal['reason'])}"


async def ask_appeal_note(message, state, appeal_id, edit):
    await client_ask(message, state, "anote",
                     f"{appeal_head(get_appeal(appeal_id))}\n\nЧто случилось или что спросил? Напиши коротко.",
                     [[btn("Пропустить", f"k:amoney:{appeal_id}")], [btn("❌ Не записывать", f"k:adelok:{appeal_id}")]],
                     edit, appeal_id=appeal_id)


async def ask_appeal_money(message, state, appeal_id, edit):
    appeal = get_appeal(appeal_id)
    if not money_started() or appeal["paid"]:  # записать доход некуда или он уже записан
        await state.clear()
        await show_client(message, appeal["client_id"], edit)
        return
    await client_ask(message, state, "amoney",
                     f"{appeal_head(appeal)}\n\nВзял деньги за работу? Напиши сумму, например 50.",
                     [[btn("Нет, бесплатно", f"k:card:{appeal['client_id']}")]], edit, appeal_id=appeal_id)


async def ask_buyer(message, key):
    """Вопрос после продажи. Продажа уже записана, поэтому отвечать не обязательно."""
    sale = get_sale(key)
    rows = [[btn("👤 Выбрать клиента", f"k:pick:{key}:0")]] if all_clients() else []
    rows += [[btn("➕ Новый клиент", f"k:newfor:{key}")], [btn("🚶 Неизвестный", f"k:buyer:{key}:0")],
             [btn("📅 Продал не сегодня", f"se:day:{key}")]]
    await show(message, f"✅ Продано: <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n\nКому?", kb(rows), False)


def buyer_line(client_id):
    client = get_client(client_id)
    return f"👤 Покупатель: {esc(client['name']) if client else 'неизвестен'}"


def buyer_rows(key, client_id):
    """Кнопки покупателя в карточке продажи."""
    client = get_client(client_id)
    if client is None:
        return [[btn("🔗 Указать покупателя", f"k:who:{key}")]]
    return [[btn(f"👤 {cut(client['name'], 30)}", f"k:card:{client['id']}"), btn("🔄 Сменить покупателя", f"k:who:{key}")]]


GONE = "Уже удалено. Открой раздел заново"


async def client_exists(cb, client_id):
    if get_client(client_id) is None:
        await cb.answer(GONE, show_alert=True)
        return False
    return True


async def sale_exists(cb, key):
    if get_sale(key) is None:
        await cb.answer("Этой продажи уже нет: её отменили или стёрли", show_alert=True)
        return False
    return True


@router.message(Command("clients"))
async def cmd_clients(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_clients(message, edit=False)


@router.callback_query(client_cb("list", r":\d+"))
async def cb_clients(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_clients(cb.message, True, int(cb.data.split(":")[2]))
    await cb.answer()


@router.callback_query(client_cb("card", r":\d+"))
async def cb_client(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_client(cb.message, int(cb.data.split(":")[2]), edit=True)
    await cb.answer()


@router.callback_query(client_cb("new"))
async def cb_client_new(cb: CallbackQuery, state: FSMContext):
    await ask_client_name(cb.message, state, edit=True)
    await cb.answer()


@router.callback_query(client_cb("newfor", SALE_ARG))
async def cb_client_new_for(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if await sale_exists(cb, key):
        await ask_client_name(cb.message, state, edit=True, sale=key)
        await cb.answer()


@router.callback_query(client_cb("ckind", r":\d+:[01]:\w+"))
async def cb_contact_kind(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, new, kind = cb.data.split(":")
    if not await client_exists(cb, int(client_id)):
        return
    text = {"phone": "📞 Напиши номер телефона.", "tg": "✈️ Напиши ник в Telegram, например @giorgi.",
            "fb": "📘 Напиши имя в Facebook или пришли ссылку."}.get(kind, "💬 Напиши, как связаться.")
    await client_ask(cb.message, state, "contact", text, [[btn("⬅️ Назад", f"k:cont:{client_id}:{new}")]], True,
                     client_id=int(client_id), new=int(new), kind=kind)
    await cb.answer()


@router.callback_query(client_cb("cont", r":\d+:[01]"))
async def cb_contacts(cb: CallbackQuery, state: FSMContext):
    client_id, new = map(int, cb.data.split(":")[2:])
    if await client_exists(cb, client_id):
        await ask_contacts(cb.message, state, client_id, new, edit=True)
        await cb.answer()


@router.callback_query(client_cb("cdel", r":\d+:[01]:\w+"))
async def cb_contact_delete(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, new, key = cb.data.split(":")
    client_id = int(client_id)
    if not await client_exists(cb, client_id):
        return
    contacts = get_client(client_id)["contacts"]
    update_client(client_id, "contacts", [x for x in contacts if contact_key(x) != key])
    await ask_contacts(cb.message, state, client_id, int(new), edit=True)
    await cb.answer("Контакт удалён")


@router.callback_query(client_cb("src", r":\d+"))
async def cb_source(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if await client_exists(cb, client_id):
        await ask_source(cb.message, state, client_id, edit=True)
        await cb.answer()


@router.callback_query(client_cb("srcset", r":\d+:\w+"))
async def cb_source_set(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, key = cb.data.split(":")
    source = next((x for x in CLIENT_SOURCES + custom_sources() if text_key(x) == key), None)
    if not await client_exists(cb, int(client_id)):
        return
    if source is None:
        await cb.answer("Этого варианта уже нет в списке", show_alert=True)
        return
    await state.clear()
    update_client(int(client_id), "source", source)
    await show_client(cb.message, int(client_id), edit=True)
    await cb.answer("Сохранено")


@router.callback_query(client_cb("edit", r":\d+"))
async def cb_client_edit(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    seller = is_only_seller(client_stats()[client_id])
    await show(cb.message, f"✏️ <b>{esc(get_client(client_id)['name'])}</b>\n\nЧто изменить?", kb([
        [btn("👤 Имя", f"k:name:{client_id}"), btn("📞 Контакты", f"k:cont:{client_id}:0")],
        ([] if seller else [btn("📍 Откуда пришёл", f"k:src:{client_id}")]) + [btn("📝 Заметка", f"k:note:{client_id}")],
        [btn("🗑 Удалить продавца" if seller else "🗑 Удалить клиента", f"k:del:{client_id}")],
        [btn("⬅️ Назад", f"k:card:{client_id}")]]), True)
    await cb.answer()


@router.callback_query(client_cb("(?:name|note)", r":\d+"))
async def cb_client_text(cb: CallbackQuery, state: FSMContext):
    _, step, client_id = cb.data.split(":")
    if not await client_exists(cb, int(client_id)):
        return
    c = get_client(int(client_id))
    text = (f"👤 Сейчас: <b>{esc(c['name'])}</b>\n\nНапиши новое имя." if step == "name" else
            f"📝 Заметка: {esc(c['note']) or 'пусто'}\n\nНапиши новую. Чтобы стереть, отправь минус: -")
    await client_ask(cb.message, state, step, text, [[btn("❌ Отмена", f"k:card:{client_id}")]], True,
                     client_id=int(client_id))
    await cb.answer()


@router.callback_query(client_cb("(?:del|delok)", r":\d+"))
async def cb_client_delete(cb: CallbackQuery, state: FSMContext):
    _, action, client_id = cb.data.split(":")
    client_id = int(client_id)
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    s = client_stats()[client_id]
    if action == "delok":
        delete_client(client_id)
        await (sellers.show_sellers if is_only_seller(s) else show_clients)(cb.message, True)
        await cb.answer("Продавец удалён" if is_only_seller(s) else "Клиент удалён")
        return
    waiting = list_reminders("r.status != 'done' AND r.client_id = ?", client_id)
    await show(cb.message, f"Удалить {'продавца' if is_only_seller(s) else 'клиента'} «{esc(s['client']['name'])}»? Это нельзя отменить.\n\n"
               + ("" if is_only_seller(s) else f"• Обращения удалятся: {len(s['appeals'])}.\n"
                  f"• Продажи останутся ({len(s['sales'])}), покупатель станет неизвестным.\n")
               + (f"• Купленные у него детали останутся ({buys_text(s)}), но продавец у них сотрётся.\n" if s["buys"] else "")
               + (f"• ⚠️ <b>Долг бизнесу {money_text(s['owed'])} не возвращён.</b> Он спишется, капитал уменьшится. "
                  "Если деньги вернули, сначала отметь это.\n" if s["owed"] else "")
               + (f"• ⚠️ <b>Личный долг {money_text(s['own'])} не возвращён.</b> Запись о нём пропадёт.\n" if s["own"] else "")
               + (f"• Планы с ним удалятся: {len(waiting)}.\n" if waiting else "")
               + "• Наличка не изменится.",
               kb([[btn("🗑 Да, удалить", f"k:delok:{client_id}"), btn("Отмена", f"k:card:{client_id}")]]), True)
    await cb.answer()


@router.callback_query(client_cb("hist", r":\d+:\d+"))
async def cb_client_history(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    s = client_stats()[client_id]
    part, nav = page_rows(client_events(s), page, f"k:hist:{client_id}")
    rows = [[btn(cut(f"{day_text(at)} {text}", 100), data)] for at, text, data in part] + nav
    rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}")])
    await show(cb.message, f"🕓 <b>История</b> · {esc(s['client']['name'])}\n\n"
               "<i>Нажми на строку, чтобы открыть продажу или обращение.</i>", kb(rows), True)
    await cb.answer()


# --- обращения ---
@router.callback_query(client_cb("ask", r":\d+"))
async def cb_appeal_new(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if not await client_exists(cb, client_id):
        return
    rows = chunk([btn(r, f"k:why:{client_id}:{i}") for i, r in enumerate(APPEAL_REASONS)], 2)
    rows.append([btn("❌ Отмена", f"k:card:{client_id}")])
    await client_ask(cb.message, state, "reason",
                     f"💬 <b>{esc(get_client(client_id)['name'])}</b>\n\nС чем обратился?\n"
                     "<i>Нет в списке? Напиши причину своими словами.</i>", rows, True, client_id=client_id)
    await cb.answer()


@router.callback_query(client_cb("why", r":\d+:\d"))
async def cb_appeal_reason(cb: CallbackQuery, state: FSMContext):
    client_id, index = map(int, cb.data.split(":")[2:])
    data = await state.get_data()
    # Обращение создаётся здесь, поэтому второе нажатие той же кнопки не должно создать ещё одно
    if data.get("step") != "reason" or data.get("client_id") != client_id or index >= len(APPEAL_REASONS):
        await cb.answer("Кнопка устарела. Открой клиента и нажми «➕ Обращение»", show_alert=True)
        return
    if await client_exists(cb, client_id):
        await ask_appeal_note(cb.message, state, add_appeal(client_id, APPEAL_REASONS[index]), edit=True)
        await cb.answer()


@router.callback_query(client_cb("(?:app|amoney|adel|adelok)", r":\d+"))
async def cb_appeal(cb: CallbackQuery, state: FSMContext):
    _, action, appeal_id = cb.data.split(":")
    appeal = get_appeal(int(appeal_id))
    if appeal is None:
        await cb.answer(GONE, show_alert=True)
        return
    if action == "amoney":
        await ask_appeal_money(cb.message, state, appeal["id"], edit=True)
        await cb.answer()
        return
    await state.clear()
    back = btn("⬅️ К клиенту", f"k:card:{appeal['client_id']}")
    if action == "adelok":
        delete_appeal(appeal)
        await show_client(cb.message, appeal["client_id"], edit=True)
        await cb.answer("Обращение удалено")
    elif action == "adel":
        paid = ""
        if appeal["paid"]:
            move = get_move(appeal["money_id"])
            paid = "\nДоход за работу тоже удалится" + (
                ", рост прошлого месяца пересчитается." if move and is_past_move(move) else ".")
        await show(cb.message, f"Удалить обращение?\n{appeal_head(appeal)}{paid}",
                   kb([[btn("🗑 Да, удалить", f"k:adelok:{appeal['id']}"), btn("Отмена", f"k:app:{appeal['id']}")]]), True)
        await cb.answer()
    else:
        lines = [appeal_head(appeal), day_text(appeal["created_at"])]
        lines += [""] + ([esc(appeal["note"])] if appeal["note"] else ["<i>Без заметки</i>"])
        rows = []
        if appeal["paid"]:
            lines.append(f"\n🔧 За работу: <b>{money_text(appeal['paid'])}</b>")
        elif money_started():
            rows.append([btn("🔧 Записать деньги за работу", f"k:amoney:{appeal['id']}")])
        await show(cb.message, "\n".join(lines),
                   kb(rows + [[btn("🗑 Удалить обращение", f"k:adel:{appeal['id']}")], [back]]), True)
        await cb.answer()


# --- покупатель у продажи ---
@router.callback_query(client_cb("who", SALE_ARG))
@router.callback_query(client_cb("pick", SALE_ARG + r":\d+"))
async def cb_pick_buyer(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    key, page = ":".join(bits[2:4]), int(bits[4]) if len(bits) > 4 else 0
    if not await sale_exists(cb, key):
        return
    await state.clear()
    sale = get_sale(key)
    stats = sorted(client_stats().values(), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    part, nav = page_rows(stats, page, f"k:pick:{key}")
    rows = [[client_button(s, f"k:buyer:{key}:{s['client']['id']}")] for s in part] + nav
    rows += [[btn("➕ Новый клиент", f"k:newfor:{key}")], [btn("🚶 Неизвестный", f"k:buyer:{key}:0")]]
    await show(cb.message, f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n\nКто купил?", kb(rows), True)
    await cb.answer()


@router.callback_query(client_cb("buyer", SALE_ARG + r":\d+"))
async def cb_set_buyer(cb: CallbackQuery, state: FSMContext):
    _, _, kind, item_id, client_id = cb.data.split(":")
    key, client_id = f"{kind}:{item_id}", int(client_id)
    if not await sale_exists(cb, key) or (client_id and not await client_exists(cb, client_id)):
        return
    debt = sale_debt(key)
    if not client_id and debt and debt["left"] > 0:
        await cb.answer("У продажи есть долг, его нельзя записать на неизвестного. Сначала закрой долг.", show_alert=True)
        return
    await state.clear()
    set_buyer(key, client_id or None)
    if client_id:
        await debts.show_sale(cb.message, key, edit=True)
        await cb.answer("Продажа привязана")
        return
    sale = get_sale(key)
    await show(cb.message, f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n🚶 Покупатель неизвестен.\n\n"
               "<i>Указать его можно в любой момент в карточке продажи.</i>",
               kb([[btn("💵 Открыть продажу", ("view:" if kind == "p" else "bld:") + item_id)],
                   [btn("🏠 Главное меню", "home")]]), True)
    await cb.answer()


@router.callback_query(client_cb("sales", r":\d+:\d+"))
async def cb_client_sales(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    sales = [s for s in list_sales() if s["client_id"] is None]
    part, nav = page_rows(sales, page, f"k:sales:{client_id}")
    rows = [[btn(cut(f"{day_text(s['at'])} {s['title']} → {money_text(s['price'])}", 100),
                 f"k:buyer:{s['key']}:{client_id}")] for s in part] + nav
    rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}")])
    text = "Выбери продажу. Здесь только те, где покупатель неизвестен." if sales else \
        "Продаж без покупателя нет."
    await show(cb.message, f"🔗 <b>{esc(get_client(client_id)['name'])}</b>\n\n{text}", kb(rows), True)
    await cb.answer()


# --- откуда приходят ---
async def show_sources(message):
    groups = defaultdict(lambda: {"count": 0, "bought": 0.0, "earned": 0.0})
    for s in client_stats().values():
        if not s["is_client"]:
            continue
        g = groups[s["client"]["source"] or "Не указано"]
        g["count"] += 1
        g["bought"] += s["bought"]
        g["earned"] += s["earned"]
    lines = ["📊 <b>Откуда приходят</b>"]
    for name, g in sorted(groups.items(), key=lambda x: (-x[1]["earned"], -x[1]["count"])):
        lines += ["", f"<b>{esc(name)}</b>: {plural(g['count'], 'клиент', 'клиента', 'клиентов')}",
                  f"Купили на {money_text(g['bought'])} · заработал {profit_text(g['earned']) or '0'}"]
    own = custom_sources()
    if own:
        lines += ["", "<i>Кнопкой 🗑 можно убрать свой вариант из списка. У клиентов он останется.</i>"]
    rows = [[btn(f"🗑 {x}", f"k:srcdel:{text_key(x)}")] for x in own] + [[btn("⬅️ К клиентам", "k:list:0")]]
    await show(message, "\n".join(lines), kb(rows), True)


@router.callback_query(client_cb("stat"))
@router.callback_query(client_cb("srcdel", r":\w+"))
async def cb_sources(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if cb.data != "k:stat":
        key = cb.data.split(":")[2]
        set_setting("client_sources", json.dumps([x for x in custom_sources() if text_key(x) != key], ensure_ascii=False))
    await show_sources(cb.message)
    await cb.answer()


# --- ответы текстом ---
@router.message(ClientForm.waiting, F.text, ~F.text.startswith("/"))
async def on_client_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step, client_id, text = data["step"], data.get("client_id"), " ".join(message.text.split())
    if data.get("seller", "") not in ("", "new"):
        target, item_id = data["seller"].split(":")
        if not current_seller(target, int(item_id), message.chat.id)[0]:
            await state.clear()
            await message.answer("Этой детали или покупки уже нет.")
            return
    limit = {"name": 60, "contact": 100, "source": 40, "reason": 40}.get(step, 500)
    if not text or len(text) > limit:
        await message.answer(f"Слишком длинно: можно до {limit} символов. Напиши короче.")
        return
    appeal = get_appeal(data["appeal_id"]) if "appeal_id" in data else None
    gone = appeal is None if step in ("anote", "amoney") else client_id is not None and get_client(client_id) is None
    if gone:
        await state.clear()
        await message.answer(GONE)
        return
    money_id = None
    if step == "amoney":  # сначала проверяем ответ, чтобы при ошибке вопрос остался
        parsed = parse_money(text)
        if parsed is None:
            await message.answer("Не понял сумму 🤔 Напиши число, например 50, или нажми «Нет, бесплатно».")
            return
        if parsed[0] > 0:
            client = get_client(appeal["client_id"])
            error = record_money("srv", parsed[0], cut(f"{client['name']}, {appeal['reason']}", 80))
            if error:
                await message.answer(error)
                return
            money_id = list_money()[0]["id"]
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if step == "name" and client_id is None:
        same = any(c["name"].lower() == text.lower() for c in all_clients())
        seller = data.get("seller", "")
        client_id = add_client(text, "seller" if seller else "client")
        if data.get("sale") and get_sale(data["sale"]):
            set_buyer(data["sale"], client_id)
        if same:
            await message.answer("Такое имя уже есть. Добавил ещё одного: если это тот же человек, "
                                 "нажми «🔀 Объединить» в его карточке.")
        if ":" in seller:  # продавца добавляли прямо у детали: возвращаемся к ней
            await state.clear()
            set_seller(target, int(item_id), client_id, message.chat.id)
            await message.answer(f"🏪 Добавил продавца: {esc(text)}. Контакты и заметку можно вписать в «🏪 Продавцы».")
            await sellers.show_seller_target(message, target, int(item_id), edit=False)
            return
        await ask_contacts(message, state, client_id, 1, edit=False)
    elif step == "contact":
        contacts, new = get_client(client_id)["contacts"], [data.get("kind") or guess_contact(text), text]
        if new not in contacts:
            update_client(client_id, "contacts", contacts + [new])
        await ask_contacts(message, state, client_id, data["new"], edit=False)
    elif step == "reason":
        await ask_appeal_note(message, state, add_appeal(client_id, text), edit=False)
    elif step == "anote":
        update_appeal(appeal["id"], "note", text)
        await ask_appeal_money(message, state, appeal["id"], edit=False)
    else:
        if step == "amoney":
            client_id = appeal["client_id"]
            if money_id:
                update_appeal(appeal["id"], "money_id", money_id)
        elif step == "source":
            known = next((x for x in CLIENT_SOURCES + custom_sources() if x.lower() == text.lower()), None)
            if known is None:
                set_setting("client_sources", json.dumps(custom_sources() + [text], ensure_ascii=False))
            update_client(client_id, "source", known or text)
        else:
            update_client(client_id, step, "" if step == "note" and text == "-" else text)
        await state.clear()
        await show_client(message, client_id, edit=False)


@router.callback_query(client_cb("merge", r":\d+:\d+"))
async def cb_merge_pick(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    stats = client_stats()
    name = stats.pop(client_id)["client"]["name"]
    words = set(re.findall(r"\w+", name.lower()))
    others = sorted(stats.values(), key=lambda s: s["last"], reverse=True)
    others.sort(key=lambda s: -len(words & set(re.findall(r"\w+", s["client"]["name"].lower()))))  # похожие имена сверху
    part, nav = page_rows(others, page, f"k:merge:{client_id}")
    rows = [[client_button(s, f"k:mask:{client_id}:{s['client']['id']}")] for s in part] + nav
    await show(cb.message, f"🔀 <b>{esc(name)}</b>\n\nКакая карточка — тот же человек? Сверху похожие имена.",
               kb(rows + [[btn("⬅️ К клиенту", f"k:card:{client_id}")]]), True)
    await cb.answer()


@router.callback_query(client_cb("(?:mask|mok)", r":\d+:\d+"))
async def cb_merge(cb: CallbackQuery, state: FSMContext):
    _, action, keep_id, gone_id = cb.data.split(":")
    keep_id, gone_id = int(keep_id), int(gone_id)
    if keep_id == gone_id or not (await client_exists(cb, keep_id) and await client_exists(cb, gone_id)):
        return
    await state.clear()
    if action == "mok":
        merge_clients(keep_id, gone_id)
        await show_client(cb.message, keep_id, edit=True)
        await cb.answer("Карточки объединены")
        return
    s, name = client_stats()[gone_id], esc(get_client(keep_id)["name"])
    waiting = len(list_reminders("r.status != 'done' AND r.client_id = ?", gone_id))
    await show(cb.message, f"🔀 Останется: <b>{name}</b>\nУдалится: <b>{esc(s['client']['name'])}</b>\n\n"
               f"К «{name}» перейдут: покупок {len(s['sales'])}, обращений {len(s['appeals'])}, долгов {len(s['debts'])}, "
               f"купленного у него {len(s['buys'])}, "
               f"планов {waiting}, контактов {len(s['client']['contacts'])}.\nДеньги не изменятся. Отменить это нельзя.",
               kb([[btn("✅ Объединить", f"k:mok:{keep_id}:{gone_id}")],
                   [btn("🔄 Оставить другую", f"k:mask:{gone_id}:{keep_id}")],
                   [btn("❌ Отмена", f"k:card:{keep_id}")]]), True)
    await cb.answer()

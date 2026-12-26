"""Планы: список, карточка, рассылка напоминаний."""
import asyncio
import logging
from contextlib import closing
from datetime import date, timedelta

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import dates
from bot.client_book import client_stats
from bot.config import ALLOWED_IDS
from bot.database import TEST_DB, db
from bot.dates import day_short, day_text
from bot.debt_records import list_debts
from bot.parsing import parse_clock
from bot.people import contact_text, get_client
from bot.plan_records import (REMIND_AT, REMIND_RETRY, add_reminder, delete_plan, edit_plan, get_reminder,
                              list_reminders, plan_icon, plan_when, set_plan_status)
from bot.texts import cut, esc, money_text
from bot.ui import btn, chunk, kb, page_rows, remove_keyboard, show
from bot.screens import clients, debts

router = Router()


def reminder_text(r, head="⏰ <b>Напоминание</b>"):
    client = get_client(r["client_id"])
    lines = [head, "", f"{plan_icon(r['text'])} {esc(r['text'])}"]
    if client:
        left = sum(d["left"] for d in list_debts("d.client_id = ?", client["id"]))
        lines += ["", f"👤 {esc(client['name'])}"] + [esc(contact_text(x)) for x in client["contacts"]]
        lines += [f"💳 Долг: {money_text(left)}"] if left > 0 else []
    return "\n".join(lines + ["", f"{'⏳ Сделать' if r['deadline'] else '📅'} {plan_when(r)}"])


def reminder_rows(r):
    """Кнопки под присланным напоминанием."""
    last = [btn("📅 Планы", "rm:list:0")]
    if r["name"]:
        last.insert(0, btn("👤 К клиенту", f"f:cl:{r['client_id']}"))
    return [[btn("✅ Сделано", f"rm:done:{r['id']}"), btn("🕓 Отложить", f"rm:later:{r['id']}")], last]


def plans_title():
    """Надпись кнопки в главном меню: сколько дел на сегодня и сколько просрочено."""
    today = dates.now_dt().date().isoformat()
    days = [r["day"] for r in list_reminders()]
    late, now = sum(d < today for d in days), days.count(today)
    return "📅 Планы" + (f" · сегодня {now}" if now else "") + (f" · ❗️{late}" if late else "")


async def show_plans(message, edit, client_id=0, page=0):
    items = list_reminders("r.status != 'done' AND r.client_id = ?", client_id) if client_id else list_reminders()
    client, today = get_client(client_id), dates.now_dt().date().isoformat()
    part, nav = page_rows(items, page, f"rm:list:{client_id}")
    lines, head, rows = ["📅 <b>Планы</b>" + (f" · {esc(client['name'])}" if client else "")], None, []
    for r in part:
        late = r["day"] < today
        new = "❗️ Просрочено" if late else ("До " if r["deadline"] else "") + day_short(r["day"]) + \
            (" · сегодня" if r["day"] == today else "")
        if new != head:
            lines += ["", f"<b>{new}</b>"]
            head = new
        clock = f"{r['time'] or REMIND_AT} · "
        # ⏰ — напоминание ещё придёт; у срока оно приходит дважды, об этом сказано в карточке
        when = f"{plan_when(r)} · " if late else f"⏰ {clock}" if r["status"] == "wait" else clock if r["time"] else ""
        who = f" · 👤 {esc(r['name'])}" if r["name"] and not client_id else ""
        lines.append(f"{when}{plan_icon(r['text'])} {esc(cut(r['text'], 150))}{who}")
        rows.append([btn(f"{'❗️' if late else plan_icon(r['text'])} {cut(r['text'], 60)}", f"rm:card:{r['id']}")])
    lines += ["", "<i>⏰ — в этот день и час бот сам пришлёт сообщение. Нажми на план, чтобы открыть, изменить "
              "или отметить сделанным.</i>" if items else
              "Пока пусто. Запиши, что нужно сделать, и бот напомнит в нужный день."]
    rows += nav + [[btn("➕ Новый план", f"rm:new:{client_id}")]]
    if client_id:
        rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}"), btn("📅 Все планы", "rm:list:0")])
    else:
        rows += [[btn("✅ Сделанные", "rm:old:0")], [btn("🏠 Главное меню", "home")]]
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_plan(message, reminder_id, edit, head="📅 <b>План</b>"):
    r = get_reminder(reminder_id)
    pid, client = r["id"], get_client(r["client_id"])
    if r["status"] == "done":
        rows = [[btn("↩️ Вернуть в планы", f"rm:undo:{pid}"), btn("🗑 Удалить", f"rm:del:{pid}")],
                [btn("⬅️ К сделанным", "rm:old:0")]]
        await show(message, reminder_text(r, "✅ <b>Сделано</b>" + (f" {day_text(r['done_at'])}" if r["done_at"] else "")),
                   kb(rows), edit)
        return
    now, day = dates.now_dt(), date.fromisoformat(r["day"])
    bits = []
    if r["deadline"] and not r["early"]:
        bits.append(f"{day_short((day - timedelta(days=1)).isoformat())} в {REMIND_AT}")
    if r["status"] == "wait":
        bits.append(f"{day_short(r['day'])} в {r['time'] or REMIND_AT}")
    note = "⏰ Напомню: " + " и ".join(bits) if bits else \
        "❗️ Просрочено" if day < now.date() else "⏰ Сегодня напоминать уже не буду: время прошло"
    if TEST_DB.get():
        note += "\n<i>В тестовом режиме напоминания не приходят.</i>"
    when = [btn("📅 День", f"rm:day:{pid}")] + ([] if r["deadline"] else [btn("🕐 Время", f"rm:time:{pid}")])
    rows = [[btn("✅ Сделано", f"rm:done:{pid}"), btn("🕓 Отложить", f"rm:later:{pid}")], when,
            [btn("📌 Не срок, а точный день" if r["deadline"] else "⏳ Это срок: сделать до этого дня", f"rm:term:{pid}")],
            [btn("👤 Сменить клиента" if client else "👤 Указать клиента", f"rm:who:{pid}:0"), btn("✏️ Текст", f"rm:text:{pid}")]]
    if client:
        rows.append([btn(f"👤 Открыть: {cut(client['name'], 30)}", f"k:card:{client['id']}")])
    rows.append([btn("🗑 Удалить", f"rm:del:{pid}"), btn("⬅️ К планам", "rm:list:0")])
    await show(message, reminder_text(r, head) + f"\n{note}", kb(rows), edit)


async def ask_plan_day(message, state, edit, head, **data):
    """data: todo и client_id у нового плана или plan_id у записанного."""
    rows = chunk([btn(title, f"rm:pick:{n}") for n, title in [(0, "Сегодня")] + debts.REMIND_DAYS], 3)
    back = f"rm:back:{data['plan_id']}" if "plan_id" in data else "rm:list:0"
    await debts.desk_ask(message, state, "pday", f"📅 {esc(cut(head, 200))}\n\nНа какой день?\n"
                   "<i>Можно написать: 28.12 15:00, завтра в 15, в пятницу. Если это срок, напиши «до 29.12».</i>",
                   rows + [[btn("❌ Отмена", back)]], edit, **data)


async def save_plan_day(message, state, data, chat_id, when, edit):
    """Последний шаг нового плана или новый день записанного. Возвращает текст ошибки или None."""
    day, clock, deadline = when
    if clock and f"{day} {clock}" <= dates.now_dt().strftime("%Y-%m-%d %H:%M"):
        return "Это время сегодня уже прошло. Напиши другое."
    await state.clear()
    if "plan_id" in data:
        r = get_reminder(data["plan_id"])
        deadline = deadline or (r["deadline"] and not clock)
        edit_plan(r["id"], day=day, time=None if deadline else clock or r["time"], deadline=int(deadline))
        await show_plan(message, r["id"], edit)
    else:
        plan_id = add_reminder(data.get("client_id"), chat_id, day, data["todo"], clock, deadline)
        await show_plan(message, plan_id, edit, "✅ <b>План записан</b>")
    return None


# --- рассылка ---
async def send_reminders(bot):
    """Присылает наступившие напоминания тому, кто их поставил. Если бот не работал, пришлёт позже."""
    now = dates.now_dt()
    today, clock = now.date().isoformat(), now.strftime("%H:%M")
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    for r in list_reminders("r.status = 'wait' AND r.day <= ?", tomorrow):
        eve = r["day"] == tomorrow
        if clock < (r["time"] or REMIND_AT) and (not r["time"] or r["day"] == today):
            continue  # без времени и ночью после простоя не будим
        if eve and (not r["deadline"] or r["early"]):
            continue
        if (ALLOWED_IDS and r["chat_id"] not in ALLOWED_IDS) or REMIND_RETRY.get(r["id"], now) > now:
            continue
        head = "⏳ <b>Завтра срок</b>" if eve else "⏳ <b>Сегодня срок</b>" if r["deadline"] and r["day"] == today \
            else "⏰ <b>Напоминание</b>"
        try:
            await bot.send_message(r["chat_id"], reminder_text(r, head), reply_markup=kb(reminder_rows(r)))
            with closing(db()) as conn, conn:
                conn.execute("UPDATE reminders SET early = 1, status = ? WHERE id = ?", ("wait" if eve else "sent", r["id"]))
            REMIND_RETRY.pop(r["id"], None)
        except Exception:
            REMIND_RETRY[r["id"]] = now + timedelta(minutes=30)
            logging.exception("Не получилось прислать напоминание %s", r["id"])


async def reminder_loop(bot):
    while True:
        try:
            await send_reminders(bot)
        except Exception:
            logging.exception("Ошибка напоминаний")
        await asyncio.sleep(60)


# --- кнопки ---
@router.message(Command("plans"))
async def cmd_plans(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_plans(message, edit=False)


@router.callback_query(F.data.regexp(r"^rm:list:\d+(:\d+)?$"))
async def cb_plans(cb: CallbackQuery, state: FSMContext):
    """rm:list:0 — все, иначе одного клиента."""
    await state.clear()
    client_id, page = (list(map(int, cb.data.split(":")[2:])) + [0])[:2]
    if client_id and not await clients.client_exists(cb, client_id):
        return
    await show_plans(cb.message, True, client_id, page)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^rm:old:\d+$"))
async def cb_plans_done(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    items = sorted(list_reminders("r.status = 'done'"), key=lambda r: (r["done_at"] or r["day"], r["id"]), reverse=True)
    part, nav = page_rows(items, int(cb.data.split(":")[2]), "rm:old")
    rows = [[btn(cut(f"{day_text(r['done_at'] or r['day'])} {plan_icon(r['text'])} {r['text']}", 100), f"rm:card:{r['id']}")]
            for r in part]
    await show(cb.message, f"✅ <b>Сделанные планы</b>\nВсего: {len(items)}",
               kb(rows + nav + [[btn("⬅️ К планам", "rm:list:0")]]), True)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^rm:new:\d+$"))
async def cb_plan_new(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if client_id and not await clients.client_exists(cb, client_id):
        return
    who = f" · 👤 {esc(get_client(client_id)['name'])}" if client_id else ""
    await debts.desk_ask(cb.message, state, "ptext", f"📅 <b>Новый план</b>{who}\n\nЧто нужно сделать? Напиши.\n"
                   "<i>Например: позвонить и спросить, всё ли хорошо.</i>",
                   [[btn("❌ Отмена", f"k:card:{client_id}" if client_id else "rm:list:0")]], True, client_id=client_id or None)
    await cb.answer()


@router.callback_query(F.data.regexp(r"^rm:pick:\d{1,2}$"))
async def cb_plan_pick_day(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    # План создаётся здесь, поэтому второе нажатие не должно создать ещё один
    if data.get("step") != "pday" or data.get("prompt_id") != cb.message.message_id \
            or ("plan_id" in data and get_reminder(data["plan_id"]) is None):
        await cb.answer("Кнопка устарела. Открой «📅 Планы» заново", show_alert=True)
        return
    day = (dates.now_dt().date() + timedelta(days=int(cb.data.split(":")[2]))).isoformat()
    await save_plan_day(cb.message, state, data, cb.message.chat.id, (day, None, False), edit=True)
    await cb.answer("Записано")


@router.callback_query(F.data.regexp(r"^rm:(card|back|done|undo|later|del|delok|term|hour|day|time|notime|text):\d+$")
                   | F.data.regexp(r"^rm:to:\d+:\d{1,2}$") | F.data.regexp(r"^rm:at:\d+:\d{4}$"))
async def cb_plan(cb: CallbackQuery, state: FSMContext):
    # Напоминание приходит в любой момент, поэтому «Сделано» и «Отложить» не сбрасывают начатый в чате ввод
    bits = cb.data.split(":")
    action, pid, now = bits[1], int(bits[2]), dates.now_dt()
    r = get_reminder(pid)
    if r is None or (r["status"] == "done" and action not in ("card", "undo", "del", "delok")):
        await cb.answer("Этот план уже закрыт", show_alert=True)
        return
    note, cancel = None, [btn("❌ Отмена", f"rm:back:{pid}")]
    if action in ("back", "notime", "at"):
        await state.clear()
    if action == "done":
        set_plan_status(pid, "done")
        rows = [[btn("↩️ Вернуть", f"rm:undo:{pid}"), btn("📅 Планы", "rm:list:0")]]
        if r["name"]:
            rows.insert(0, [btn("👤 К клиенту", f"f:cl:{r['client_id']}"), btn("➕ Обращение", f"k:ask:{r['client_id']}")])
        await show(cb.message, reminder_text(r, "✅ <b>Сделано</b>"), kb(rows), True)
        await cb.answer("Сделано")
        return
    if action == "del":
        await show(cb.message, reminder_text(r, "🗑 <b>Удалить план?</b>"),
                   kb([[btn("🗑 Да, удалить", f"rm:delok:{pid}"), btn("Отмена", f"rm:card:{pid}")]]), True)
        await cb.answer()
        return
    if action == "delok":
        delete_plan(pid)
        await show_plans(cb.message, True)
        await cb.answer("План удалён")
        return
    if action == "later":
        rows = [[btn(title, f"rm:to:{pid}:{n}") for n, title in debts.REMIND_DAYS[:3]], [btn("⬅️ Назад", f"rm:card:{pid}")]]
        if not r["deadline"]:
            rows.insert(0, [btn("Напомнить через час", f"rm:hour:{pid}")])
        await show(cb.message, reminder_text(r) + "\n\n🕓 " + (
            "На сколько перенести срок?" if r["deadline"] else "На сколько отложить?"), kb(rows), True)
        await cb.answer()
        return
    if action == "day":
        await ask_plan_day(cb.message, state, True, r["text"], plan_id=pid)
        await cb.answer()
        return
    if action == "time":
        rows = chunk([btn(x, f"rm:at:{pid}:{x.replace(':', '')}") for x in ("10:00", "12:00", "14:00", "16:00", "18:00", "20:00")], 3)
        await debts.desk_ask(cb.message, state, "ptime", f"🕐 {esc(cut(r['text'], 200))}\n{day_short(r['day'])}\n\n"
                       "Во сколько? Нажми или напиши, например 15:30.",
                       rows + [[btn(f"Без времени (напомню в {REMIND_AT})", f"rm:notime:{pid}")], cancel], True, plan_id=pid)
        await cb.answer()
        return
    if action == "text":
        await debts.desk_ask(cb.message, state, "pedit", f"✏️ Сейчас: {esc(r['text'])}\n\nНапиши новый текст.", [cancel], True, plan_id=pid)
        await cb.answer()
        return
    if action == "undo":
        if r["status"] == "done":
            set_plan_status(pid, "wait")
            edit_plan(pid, day=r["day"])
            note = "Снова в планах"
    elif action == "term":
        edit_plan(pid, deadline=int(not r["deadline"]), time=None)
    elif action == "notime":
        edit_plan(pid, time=None)
    elif action == "at":
        clock = parse_clock(bits[3])
        if clock is None or f"{r['day']} {clock}" <= now.strftime("%Y-%m-%d %H:%M"):
            await show_plan(cb.message, pid, True)
            await cb.answer("Это время уже прошло. Сначала поменяй день.", show_alert=True)
            return
        edit_plan(pid, time=clock, deadline=0)
    elif action in ("to", "hour"):
        if action == "hour":
            moment = now + timedelta(hours=1)
            edit_plan(pid, day=moment.date().isoformat(), time=moment.strftime("%H:%M"), deadline=0)
        else:
            # Срок переносится от него самого, остальное откладывается от сегодняшнего дня
            start = max(now.date(), date.fromisoformat(r["day"])) if r["deadline"] else now.date()
            edit_plan(pid, day=(start + timedelta(days=int(bits[3]))).isoformat())
        r = get_reminder(pid)
        await show(cb.message, reminder_text(r, f"🕓 <b>Отложено: {plan_when(r)}</b>"),
                   kb([[btn("📅 Планы", "rm:list:0")]]), True)
        await cb.answer()
        return
    await show_plan(cb.message, pid, True)
    await cb.answer(note)


@router.callback_query(F.data.regexp(r"^rm:(who|set):\d+:\d+$"))
async def cb_plan_client(cb: CallbackQuery, state: FSMContext):
    _, action, pid, number = cb.data.split(":")
    pid, number = int(pid), int(number)
    r = get_reminder(pid)
    if r is None or r["status"] == "done":
        await cb.answer("Этот план уже закрыт", show_alert=True)
        return
    if action == "set":
        if number and not await clients.client_exists(cb, number):
            return
        edit_plan(pid, client_id=number)
        await show_plan(cb.message, pid, True)
        await cb.answer("Сохранено")
        return
    await state.clear()
    people = sorted(client_stats().values(), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    part, nav = page_rows(people, number, f"rm:who:{pid}")
    rows = [[clients.client_button(s, f"rm:set:{pid}:{s['client']['id']}")] for s in part] + nav
    if r["name"]:
        rows.append([btn("🚶 Без клиента", f"rm:set:{pid}:0")])
    await show(cb.message, f"📅 {esc(cut(r['text'], 200))}\n\n" + ("С кем связан план?" if people else
               "Клиентов пока нет. Добавить можно в «👥 Клиенты»."), kb(rows + [[btn("⬅️ Назад", f"rm:card:{pid}")]]), True)
    await cb.answer()

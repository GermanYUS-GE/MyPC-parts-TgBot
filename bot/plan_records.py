"""Планы в базе и правила, когда о них напоминать."""
import re
from contextlib import closing
from datetime import date, timedelta

from bot import dates
from bot.config import REMIND_HOUR
from bot.database import db
from bot.dates import day_short, now_text


REMIND_RETRY = {}  # id плана -> когда пробовать снова, если Telegram не принял

# --- планы и напоминания (планы с 0.99) ---
# План — строка в reminders. client_id 0 — без клиента; time пусто — напомнить в REMIND_HOUR;
# deadline=1 — «сделать до этого дня»: напоминание приходит накануне и в сам день, early=1 — накануне уже не нужно.
# status: wait — ждёт дня, sent — прислано (или напоминать было уже поздно), done — сделано.
REMIND_AT = f"{REMIND_HOUR:02d}:00"
PLAN_ICONS = [("📞", r"звон|набрать|уточн|написать|спросить|связаться"), ("🔧", r"ремонт|почин|чистк|почист|диагност"),
              ("🛠", r"собрать|собери|сборк"), ("🛒", r"купить|забрать|заказать"), ("💵", r"продать|выложить|объявлен")]
PLAN_COLS = ("client_id", "day", "text", "time", "deadline")


def list_reminders(where="r.status != 'done'", *args):
    """Невыполненные планы, ближайшие первыми. name — имя клиента или None."""
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT r.*, c.name FROM reminders r LEFT JOIN clients c ON c.id = r.client_id WHERE {where} "
            "ORDER BY r.day, r.deadline, COALESCE(r.time, ''), r.id", args)]


def get_reminder(reminder_id):
    return next(iter(list_reminders("r.id = ?", reminder_id)), None)


def plan_state(day, clock, deadline):
    """(status, early): то, о чём напоминать уже поздно, присылаться не будет."""
    now = dates.now_dt().strftime("%Y-%m-%d %H:%M")
    eve = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    return "sent" if f"{day} {clock or REMIND_AT}" <= now else "wait", int(not deadline or f"{eve} {REMIND_AT}" <= now)


def add_reminder(client_id, chat_id, day, text, clock=None, deadline=0):
    with closing(db()) as conn, conn:
        return conn.execute("INSERT INTO reminders (client_id, chat_id, day, text, time, deadline, status, early, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (client_id or 0, chat_id, day, text, clock, int(deadline), *plan_state(day, clock, deadline),
                             now_text())).lastrowid


def edit_plan(reminder_id, **changes):
    """Меняет план. Если он ещё не сделан, заново решает, когда о нём напоминать."""
    r = get_reminder(reminder_id)
    new = {k: changes.get(k, r[k]) for k in PLAN_COLS}
    status, early = r["status"], r["early"]
    if {"day", "time", "deadline"} & set(changes):
        status, early = plan_state(new["day"], new["time"], new["deadline"])
    with closing(db()) as conn, conn:
        conn.execute("UPDATE reminders SET client_id = ?, day = ?, text = ?, time = ?, deadline = ?, status = ?, early = ? "
                     "WHERE id = ?", (*new.values(), status, early, reminder_id))


def set_plan_status(reminder_id, status):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE reminders SET status = ?, done_at = ? WHERE id = ?",
                     (status, now_text() if status == "done" else None, reminder_id))


def delete_plan(reminder_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))


def plan_when(r):
    if r["deadline"]:
        return f"до {day_short(r['day'])}"
    return day_short(r["day"]) + (f" в {r['time']}" if r["time"] else "")


def plan_icon(text):
    return next((icon for icon, words in PLAN_ICONS if re.search(words, text.lower())), "📌")

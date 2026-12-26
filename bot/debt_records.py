"""Долги, гарантия и отменённые продажи в базе."""
from contextlib import closing
from datetime import date, timedelta

from bot import dates, finance, people
from bot.database import db
from bot.dates import add_months, day_text, now_text
from bot.texts import cut, money_text


# Долг — строка в debts, возвраты — в debt_pays (lost=1: списан, не вернут). kind долга:
#   sale — заплатили не всё за продажу (sale_key), biz — дал из денег бизнеса: оба входят в капитал («Мне должны»);
#   own — личные деньги владельца: виден, но капитал, наличку и рост не меняет.
DEBT_KINDS = {"sale": "💵 За продажу", "biz": "💼 Деньги бизнеса", "own": "🤝 Личные деньги"}
WARRANTY_TERMS = {"14d": "14 дней", "1m": "Месяц", "3m": "3 месяца"}

DEBT_SQL = ("SELECT d.*, COALESCE((SELECT SUM(amount) FROM debt_pays p WHERE p.debt_id = d.id AND p.lost = 0), 0) AS back, "
            "COALESCE((SELECT SUM(amount) FROM debt_pays p WHERE p.debt_id = d.id AND p.lost = 1), 0) AS lost FROM debts d ")


def list_debts(where="1", *args):
    with closing(db()) as conn:
        rows = [dict(r) for r in conn.execute(DEBT_SQL + f"WHERE {where} ORDER BY d.id DESC", args)]
    for d in rows:
        d["left"] = round(d["amount"] - d["back"] - d["lost"], 2)
    return rows


def get_debt(debt_id):
    return next(iter(list_debts("d.id = ?", debt_id)), None)


def sale_debt(key):
    return next(iter(list_debts("d.sale_key = ?", key)), None)


def add_debt(client_id, kind, amount, note="", sale_key=None):
    with closing(db()) as conn, conn:
        return conn.execute(
            "INSERT INTO debts (client_id, kind, amount, note, sale_key, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (client_id, kind, round(amount, 2), note, sale_key, now_text())).lastrowid


def pay_debt(debt_id, amount, lost=0):
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO debt_pays (debt_id, amount, lost, created_at) VALUES (?, ?, ?, ?)",
                     (debt_id, round(amount, 2), lost, now_text()))


def write_off_debt(debt):
    """Долг не вернут: наличка та же, капитал меньше. Личный долг капитала не касается."""
    if debt["left"] <= 0:
        return
    if debt["kind"] != "own" and finance.money_started():
        finance.ensure_snapshot()
        finance.add_money("loss", -debt["left"], cut(f"долг не вернули: {debt_client(debt)}", 80))
    pay_debt(debt["id"], debt["left"], lost=1)


def delete_debt(debt_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM debt_pays WHERE debt_id = ?", (debt_id,))
        conn.execute("DELETE FROM debts WHERE id = ?", (debt_id,))


def debt_client(debt):
    client = people.get_client(debt["client_id"])
    return client["name"] if client else "неизвестный"


def cancel_sale(key):
    """Вызывается перед отменой продажи: убирает её долг и оставляет строку в истории.
    Возвращает, сколько клиент уже заплатил, если был долг, иначе None."""
    sale, debt = people.get_sale(key), sale_debt(key)
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO cancels (client_id, title, price, sold_at, debt, warranty, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sale["client_id"], sale["title"], sale["price"], sale["at"], debt["left"] if debt else 0,
             sale["warranty"], now_text()))
    if debt is None:
        return None
    if debt["lost"] and finance.money_started():  # списанное раньше: продажи нет, значит и потери нет
        finance.ensure_snapshot()
        finance.add_money("loss", debt["lost"], "списанный долг: продажа отменена")
    delete_debt(debt["id"])
    return round(sale["price"] - debt["left"] - debt["lost"], 2)


def detach_sale_debt(key):
    """Продажу стёрли из истории, а деньги клиент всё ещё должен."""
    with closing(db()) as conn, conn:
        conn.execute("UPDATE debts SET kind = 'biz', sale_key = NULL WHERE sale_key = ?", (key,))


def list_cancels():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM cancels ORDER BY id DESC")]


def cancel_text(c):
    bits = ([f"был долг {money_text(c['debt'])}"] if c["debt"] else []) \
        + ([f"гарантия до {day_text(c['warranty'])}"] if c["warranty"] else [])
    return f"↩️ Продажа отменена: {c['title']} за {money_text(c['price'])}" + (f" ({', '.join(bits)})" if bits else "")


def warranty_end(start, term):
    return start + timedelta(days=14) if term == "14d" else add_months(start, int(term[0]))


def set_warranty(key, day):
    kind, item_id = key.split(":")
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE {'parts' if kind == 'p' else 'builds'} SET warranty = ? WHERE id = ?", (day, int(item_id)))


def warranty_line(day):
    left = (date.fromisoformat(day) - dates.now_dt().date()).days
    if left < 0:
        return f"🛡 Гарантия закончилась {day_text(day)}"
    return f"🛡 Гарантия до {day_text(day)}, " + (f"ещё {left} дн." if left else "сегодня последний день")


def sale_day(sale):
    try:
        return date.fromisoformat(str(sale["at"])[:10])
    except ValueError:
        return dates.now_dt().date()

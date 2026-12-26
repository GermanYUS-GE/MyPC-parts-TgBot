"""Деньги и капитал: движения, снимки по месяцам, рост."""
from contextlib import closing

from bot import dates, debt_records
from bot.database import PART_COLS, db
from bot.dates import now_text
from bot.storage import BUILD_COLS, _row_to_part
from bot.texts import money_text, part_count, part_price


# --- деньги и капитал (с 0.9) ---
# Деньги на руках не хранятся одним числом, а считаются: движения из таблицы money (стартовая сумма,
# вложил, взял, поправил) + итог торговли по самой базе (trade_balance). Поэтому покупка, правка цены,
# продажа и её отмена меняют деньги сами, отдельно ничего записывать не нужно.
MONEY_OUTSIDE = ("in", "out", "fix")  # деньги пришли или ушли мимо торговли: в рост капитала не входят

# Расход бизнеса (kind "biz", с 0.95: такси, доставка, инструменты) сюда не входит, поэтому уменьшает рост
# Доход за работу (kind "srv", с 0.96: ремонт, настройка) тоже не входит: он рост увеличивает
MONEY_REMOVABLE = MONEY_OUTSIDE + ("biz", "srv")


def assets():
    """Что куплено и ещё не продано, по закупке, и итог всех продаж."""
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in conn.execute(f"SELECT {PART_COLS} FROM parts")]
        builds = {r["id"]: r for r in conn.execute(f"SELECT {BUILD_COLS} FROM builds")}
        expenses = conn.execute("SELECT build_id, amount FROM expenses").fetchall()
    out = {"stock": 0.0, "stock_count": 0, "builds": 0.0, "sold_profit": 0.0, "no_price": 0,
           "builds_count": sum(b["status"] != "sold" for b in builds.values())}
    for b in builds.values():
        if b["status"] == "sold":
            out["sold_profit"] += (b["sold_price"] or 0) - (b["cost"] or 0)
    for p in parts:
        price = part_price(p) or 0
        build = builds.get(p["build_id"]) if p["build_id"] else None
        if build is not None and build["status"] == "sold":
            continue  # уже учтена в себестоимости проданной сборки
        if p["sold_price"] is not None:
            out["sold_profit"] += p["sold_price"] - price
            continue
        if part_price(p) is None:
            out["no_price"] += 1
        if p["build_id"]:
            out["builds"] += price
        else:
            out["stock"] += price
            out["stock_count"] += part_count(p)
    for e in expenses:
        build = builds.get(e["build_id"])
        if build is not None and build["status"] != "sold":
            out["builds"] += e["amount"]
    return out


def trade_balance(a=None):
    """Выручка минус всё потраченное на детали и сборки, за всё время."""
    a = a or assets()
    return round(a["sold_profit"] - a["stock"] - a["builds"], 2)


def money_started():
    with closing(db()) as conn:
        return conn.execute("SELECT 1 FROM money WHERE kind = 'start'").fetchone() is not None


def capital():
    """Капитал сейчас: деньги + долги бизнесу + склад + сборки. None, если стартовая сумма ещё не введена."""
    if not money_started():
        return None
    a = assets()
    with closing(db()) as conn:
        moves = conn.execute("SELECT COALESCE(SUM(delta), 0) FROM money").fetchone()[0]
    a["owed"], a["own"] = owed()  # пока долг не вернули, этих денег на руках нет, но они часть капитала
    a["cash"] = round(moves + trade_balance(a) - a["owed"], 2)
    a["total"] = round(a["cash"] + a["owed"] + a["stock"] + a["builds"], 2)
    return a


def add_money(kind, amount, note="", delta=None):
    """amount показывается в списке движений, delta реально меняет деньги (обычно это одно и то же)."""
    with closing(db()) as conn, conn:
        cur = conn.execute("INSERT INTO money (kind, amount, delta, note, created_at) VALUES (?, ?, ?, ?, ?)",
                           (kind, round(amount, 2), round(amount if delta is None else delta, 2), note, now_text()))
        return cur.lastrowid


def start_money(cash):
    """Стартовая сумма: всё купленное и проданное до этого момента в ней уже учтено."""
    if money_started():
        return False
    add_money("start", cash, delta=cash - trade_balance() + owed()[0])
    ensure_snapshot()
    return True


def delete_keeping_cash(action, kind, note):
    """Удаляет запись так, чтобы деньги на руках не изменились: они уже потрачены или получены.
    kind: loss (деталь или расход пропали: капитал уменьшается) или hist (стёрли строку истории)."""
    before = trade_balance()
    action()
    diff = round(before - trade_balance(), 2)
    if diff and money_started():
        add_money(kind, diff, note)


def list_money(after=0, upto=None):
    sql, args = "SELECT * FROM money WHERE id > ?", [after]
    if upto is not None:
        sql, args = sql + " AND id <= ?", args + [upto]
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def list_snapshots():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM capital_snaps ORDER BY month")]


def ensure_snapshot():
    """Раз в месяц запоминает капитал: от него считается рост. Повторный вызов ничего не делает."""
    month = dates.now_dt().strftime("%Y-%m")
    snaps = list_snapshots()
    if snaps and snaps[-1]["month"] >= month:
        return
    cap = capital()
    if cap is None:
        return
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT OR IGNORE INTO capital_snaps (month, day, total, cash, stock, builds, money_id) "
            "VALUES (?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(id), 0) FROM money))",
            (month, dates.now_dt().date().isoformat(), cap["total"], cap["cash"],
             round(cap["stock"], 2), round(cap["builds"], 2)))


def capital_months():
    """По месяцам: капитал в начале и в конце, вложено, взято, поправки, чистый рост
    и расходы бизнеса и доход за работу (biz и srv, в росте уже учтены)."""
    snaps, cap = list_snapshots(), capital()
    out = []
    for i, snap in enumerate(snaps):
        nxt = snaps[i + 1] if i + 1 < len(snaps) else None
        end = nxt["total"] if nxt else cap["total"]
        moves = list_money(snap["money_id"], nxt["money_id"] if nxt else None)
        sums = {k: round(sum(m["amount"] for m in moves if m["kind"] == k), 2) for k in MONEY_OUTSIDE}
        out.append({"month": snap["month"], "day": snap["day"], "start": snap["total"], "end": end, **sums,
                    "biz": round(-sum(m["amount"] for m in moves if m["kind"] == "biz"), 2),
                    "srv": round(sum(m["amount"] for m in moves if m["kind"] == "srv"), 2),
                    "growth": round(end - snap["total"] - sum(sums.values()), 2)})
    return out


MONEY_KINDS = {"start": "🏁 Стартовая сумма", "in": "➕ Вложение", "out": "➖ Личная трата",
               "biz": "🧾 Расход бизнеса", "srv": "🔧 Доход за работу", "fix": "✏️ Поправка", "loss": "💥 Списано"}


def record_money(kind, amount, note):
    """Записывает личную трату (out), расход бизнеса (biz), вложение (in)
    или доход за работу (srv). Возвращает текст ошибки или None."""
    cap = capital()
    if cap is None:
        return "Сначала введи деньги на руках в разделе «💰 Капитал»."
    if kind in ("out", "biz") and amount > cap["cash"]:
        return (f"На руках только {money_text(cap['cash'])}. Напиши сумму поменьше "
                "или сначала поправь деньги на руках.")
    ensure_snapshot()  # если начался новый месяц, запомнить капитал до этого движения
    add_money(kind, amount if kind in ("in", "srv") else -amount, note)
    return None


def removable_moves():
    """Движения, которые можно изменить или удалить. С 0.98 и за прошлые месяцы: капитал пересчитается."""
    return [m for m in list_money() if m["kind"] in MONEY_REMOVABLE]


def owed():
    """(должны бизнесу, должны лично владельцу)."""
    debts = debt_records.list_debts()
    return (round(sum(d["left"] for d in debts if d["kind"] != "own"), 2),
            round(sum(d["left"] for d in debts if d["kind"] == "own"), 2))


# --- исправление записанного (с 0.98) ---
# Рост месяца = капитал в начале следующего месяца минус в начале этого. Поэтому правка прошлого сдвигает
# запомненный капитал (capital_snaps) всех месяцев, в которых исправленная запись уже была учтена.
# cash сдвигается вместе с total: раскладка снимка по частям нигде не показывается.
def shift_snapshots(diff, where, value):
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE capital_snaps SET total = ROUND(total + ?, 2), cash = ROUND(cash + ?, 2) WHERE {where} ?",
                     (diff, diff, value))


def get_move(move_id):
    """Движение, которое можно изменить или удалить. Прошлые месяцы тоже."""
    return next((m for m in removable_moves() if m["id"] == move_id), None)


def is_past_move(move):
    snaps = list_snapshots()
    return len(snaps) > 1 and move["id"] <= snaps[-1]["money_id"]


def delete_move(move):
    ensure_snapshot()
    with closing(db()) as conn, conn:
        gone = conn.execute("DELETE FROM money WHERE id = ?", (move["id"],)).rowcount
    if gone:
        shift_snapshots(-move["delta"], "money_id >=", move["id"])


def edit_move(move, amount, note):
    """amount без знака. Возвращает текст ошибки или None."""
    ensure_snapshot()
    signed = -amount if move["kind"] in ("out", "biz") else amount
    diff, cash = round(signed - move["amount"], 2), capital()["cash"]
    if diff < 0 and move["kind"] in ("out", "biz") and -diff > cash:
        return f"На руках только {money_text(cash)}, на столько больше записать нельзя. Напиши сумму поменьше."
    with closing(db()) as conn, conn:
        conn.execute("UPDATE money SET amount = ROUND(amount + ?, 2), delta = ROUND(delta + ?, 2), note = ? WHERE id = ?",
                     (diff, diff, note or move["note"], move["id"]))
    shift_snapshots(diff, "money_id >=", move["id"])
    return None


def start_moment():
    """Когда введена стартовая сумма («YYYY-MM-DD HH:MM»). None, если учёт денег не начат."""
    with closing(db()) as conn:
        row = conn.execute("SELECT created_at FROM money WHERE kind = 'start'").fetchone()
    return row["created_at"] if row else None

"""Склад в базе: детали, сборки, покупки целиком, расходы сборок."""
import json
from contextlib import closing

from bot import dates
from bot.catalog import BUILD_ORDER
from bot.database import PART_COLS, db, get_setting_number
from bot.dates import now_text
from bot.texts import apply_defaults, part_count, part_price


def add_part(category, data):
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO parts (category, data, added_at) VALUES (?, ?, ?)",
            (category, json.dumps(data, ensure_ascii=False), dates.now_dt().date().isoformat()),
        )
        return cur.lastrowid


def set_added_at(part_id, day):
    """day: 'YYYY-MM-DD' или None (не указана)."""
    with closing(db()) as conn, conn:
        conn.execute("UPDATE parts SET added_at = ? WHERE id = ?", (day, part_id))


def _row_to_part(row):
    return {"id": row["id"], "cat": row["category"], "data": json.loads(row["data"]),
            "build_id": row["build_id"], "sold_price": row["sold_price"], "sold_at": row["sold_at"],
            "added_at": row["added_at"], "lot_id": row["lot_id"],
            "client_id": row["client_id"], "warranty": row["warranty"], "seller_id": row["seller_id"]}


def get_part(part_id):
    with closing(db()) as conn:
        row = conn.execute(f"SELECT {PART_COLS} FROM parts WHERE id = ?", (part_id,)).fetchone()
    return _row_to_part(row) if row else None


def list_parts(category, free_only=True):
    sql = f"SELECT {PART_COLS} FROM parts WHERE category = ?"
    if free_only:
        sql += " AND build_id IS NULL AND sold_price IS NULL"
    with closing(db()) as conn:
        rows = conn.execute(sql, (category,)).fetchall()
    parts = [_row_to_part(r) for r in rows]
    parts.sort(key=lambda p: str(p["data"].get("name", "")).lower())
    return parts


def count_in_builds(category):
    with closing(db()) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM parts WHERE category = ? AND build_id IS NOT NULL "
            "AND (SELECT status FROM builds WHERE builds.id = parts.build_id) != 'sold'", (category,)
        ).fetchone()[0]


def update_part(part_id, data):
    with closing(db()) as conn, conn:
        conn.execute(
            "UPDATE parts SET data = ? WHERE id = ?",
            (json.dumps(data, ensure_ascii=False), part_id),
        )


def delete_part(part_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM parts WHERE id = ?", (part_id,))


# --- сборки ---
def create_build():
    with closing(db()) as conn, conn:
        cur = conn.execute("INSERT INTO builds (name, status) VALUES ('', 'open')")
        build_id = cur.lastrowid
        conn.execute("UPDATE builds SET name = ? WHERE id = ?", (f"Сборка №{build_id}", build_id))
        return build_id


BUILD_COLS = "id, name, status, sold_price, sold_at, cost, client_id, warranty"


def get_build(build_id):
    with closing(db()) as conn:
        row = conn.execute(f"SELECT {BUILD_COLS} FROM builds WHERE id = ?", (build_id,)).fetchone()
    return dict(row) if row else None


def list_builds():
    """Сборки в работе (проданные живут в истории)."""
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT {BUILD_COLS} FROM builds WHERE status != 'sold' ORDER BY id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def list_sold_builds():
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT {BUILD_COLS} FROM builds WHERE status = 'sold' ORDER BY sold_at DESC, id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def list_sold_parts():
    """Детали, проданные по отдельности (детали из проданных сборок сюда не попадают)."""
    with closing(db()) as conn:
        rows = conn.execute(
            f"SELECT {PART_COLS} FROM parts WHERE sold_price IS NOT NULL AND build_id IS NULL "
            "ORDER BY sold_at DESC, id DESC"
        ).fetchall()
    return [_row_to_part(r) for r in rows]


def sell_part(part_id, price):
    """Продаёт свободную деталь. False, если она в сборке, уже продана или удалена."""
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE parts SET sold_price = ?, sold_at = ? "
            "WHERE id = ? AND build_id IS NULL AND sold_price IS NULL",
            (price, now_text(), part_id),
        )
        return cur.rowcount == 1


def unsell_part(part_id):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE parts SET sold_price = NULL, sold_at = NULL, client_id = NULL, warranty = NULL WHERE id = ?",
                     (part_id,))


def sell_build(build_id, price, cost):
    """Продаёт сборку и запоминает её себестоимость на момент продажи."""
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE builds SET status = 'sold', sold_price = ?, sold_at = ?, cost = ? "
            "WHERE id = ? AND status != 'sold'",
            (price, now_text(), cost, build_id),
        )
        return cur.rowcount == 1


def unsell_build(build_id):
    with closing(db()) as conn, conn:
        conn.execute(
            "UPDATE builds SET status = 'open', sold_price = NULL, sold_at = NULL, cost = NULL, client_id = NULL, "
            "warranty = NULL WHERE id = ?", (build_id,)
        )


def delete_sold_build(build_id):
    """Стирает проданную сборку из истории вместе с её деталями и расходами."""
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM parts WHERE build_id = ?", (build_id,))
        conn.execute("DELETE FROM expenses WHERE build_id = ?", (build_id,))
        conn.execute("DELETE FROM builds WHERE id = ?", (build_id,))


def rename_build(build_id, name):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE builds SET name = ? WHERE id = ?", (name, build_id))


def build_parts(build_id):
    with closing(db()) as conn:
        rows = conn.execute(f"SELECT {PART_COLS} FROM parts WHERE build_id = ?", (build_id,)).fetchall()
    parts = [_row_to_part(r) for r in rows]
    order = {c: i for i, c in enumerate(BUILD_ORDER)}
    parts.sort(key=lambda p: (order.get(p["cat"], 99), str(p["data"].get("name", "")).lower()))
    return parts


def assign_part(part_id, build_id):
    """Кладёт свободную деталь в сборку. False, если деталь уже занята или удалена."""
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "UPDATE parts SET build_id = ? WHERE id = ? AND build_id IS NULL AND sold_price IS NULL",
            (build_id, part_id)
        )
        return cur.rowcount == 1


def identity(data):
    """Что делает две записи «одной и той же деталью»: всё, кроме количества и цены.
    Дата поступления тоже должна совпадать (это проверяется отдельно, она в своей колонке)."""
    return {k: v for k, v in data.items() if k not in ("count", "price")}


def release_part(part_id):
    """Возвращает деталь на склад. Если на складе уже есть такая же (и с той же датой
    поступления), они сливаются в одну запись (количество и цена складываются).
    Возвращает id записи, где теперь лежит деталь."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT id, category, data, added_at, lot_id, seller_id FROM parts WHERE id = ?",
                           (part_id,)).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE parts SET build_id = NULL WHERE id = ?", (part_id,))
        data = json.loads(row["data"])
        if not isinstance(data.get("count"), (int, float)):
            return part_id
        ident = identity(data)
        others = conn.execute(
            "SELECT id, data FROM parts WHERE category = ? AND id != ? "
            "AND build_id IS NULL AND sold_price IS NULL AND added_at IS ? AND lot_id IS ? AND seller_id IS ?",
            (row["category"], part_id, row["added_at"], row["lot_id"], row["seller_id"]),
        ).fetchall()
        for other in others:
            odata = json.loads(other["data"])
            if not isinstance(odata.get("count"), (int, float)) or identity(odata) != ident:
                continue
            odata["count"] = int(odata["count"]) + int(data["count"])
            p1, p2 = odata.get("price"), data.get("price")
            if p1 is not None or p2 is not None:
                odata["price"] = round((p1 or 0) + (p2 or 0), 2)
            conn.execute("UPDATE parts SET data = ? WHERE id = ?",
                         (json.dumps(odata, ensure_ascii=False), other["id"]))
            conn.execute("DELETE FROM parts WHERE id = ?", (part_id,))
            return other["id"]
        return part_id


def merge_in_build(build_id, part_id):
    """Одинаковые детали внутри одной сборки сливаются в одну строку (×N)."""
    with closing(db()) as conn, conn:
        row = conn.execute("SELECT id, category, data, added_at, lot_id, seller_id FROM parts WHERE id = ?",
                           (part_id,)).fetchone()
        if row is None:
            return part_id
        data = json.loads(row["data"])
        if not isinstance(data.get("count"), (int, float)):
            return part_id
        ident = identity(data)
        others = conn.execute(
            "SELECT id, data FROM parts WHERE category = ? AND build_id = ? AND id != ? "
            "AND added_at IS ? AND lot_id IS ? AND seller_id IS ?",
            (row["category"], build_id, part_id, row["added_at"], row["lot_id"], row["seller_id"]),
        ).fetchall()
        for other in others:
            odata = json.loads(other["data"])
            if not isinstance(odata.get("count"), (int, float)) or identity(odata) != ident:
                continue
            odata["count"] = int(odata["count"]) + int(data["count"])
            p1, p2 = odata.get("price"), data.get("price")
            if p1 is not None or p2 is not None:
                odata["price"] = round((p1 or 0) + (p2 or 0), 2)
            conn.execute("UPDATE parts SET data = ? WHERE id = ?",
                         (json.dumps(odata, ensure_ascii=False), other["id"]))
            conn.execute("DELETE FROM parts WHERE id = ?", (part_id,))
            return other["id"]
        return part_id


def release_motherboard(build_id, mb_id):
    """Убирает плату из сборки. Процессор и память уходят вместе с ней."""
    for p in build_parts(build_id):
        if p["cat"] in ("cpu", "ram"):
            release_part(p["id"])
    release_part(mb_id)


def split_part(part_id, take):
    """Отделяет от записи `take` штук в новую запись (цена делится по штукам).
    Возвращает id новой записи или None."""
    with closing(db()) as conn, conn:
        row = conn.execute(
            "SELECT category, data, added_at, lot_id, seller_id FROM parts "
            "WHERE id = ? AND build_id IS NULL AND sold_price IS NULL",
            (part_id,),
        ).fetchone()
        if row is None:
            return None
        data = json.loads(row["data"])
        count = data.get("count")
        if not isinstance(count, (int, float)) or not (0 < take < count):
            return None
        count, take = int(count), int(take)
        new = dict(data)
        new["count"] = take
        price = data.get("price")
        if price is not None:
            new_price = round(price * take / count, 2)
            new["price"] = new_price
            data["price"] = round(price - new_price, 2)
        data["count"] = count - take
        conn.execute("UPDATE parts SET data = ? WHERE id = ?",
                     (json.dumps(data, ensure_ascii=False), part_id))
        cur = conn.execute("INSERT INTO parts (category, data, added_at, lot_id, seller_id) VALUES (?, ?, ?, ?, ?)",
                           (row["category"], json.dumps(new, ensure_ascii=False), row["added_at"],
                            row["lot_id"], row["seller_id"]))
        return cur.lastrowid


def split_different(part_id, take, key, value, price=None):
    """«Штуки отличаются» (с 0.8.5): `take` штук из записи получают другое значение поля `key`
    и становятся отдельной записью. price: цена этих штук вместе (None — поровну по штукам);
    остальные штуки дешевеют или дорожают на разницу, сумма партии не меняется.
    Возвращает id записи с отличающимися штуками или None."""
    part = get_part(part_id)
    if part is None or part["build_id"] or part["sold_price"] is not None:
        return None
    total = part_price(part)
    if price is not None and (total is None or not (0 < price < total)):
        return None
    new_id = split_part(part_id, take)
    if new_id is None:
        return None
    data = dict(get_part(new_id)["data"])
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    data = apply_defaults(part["cat"], data)
    if price is not None:
        data["price"] = round(price, 2)
        rest = dict(get_part(part_id)["data"])
        rest["price"] = round(total - price, 2)
        update_part(part_id, rest)
    update_part(new_id, data)
    return release_part(new_id)  # если такая запись уже есть (та же партия), сольются


# --- покупки целиком (с 0.8.5) ---
def get_lot(lot_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT id, price, day, created_at, seller_id FROM lots WHERE id = ?", (lot_id,)).fetchone()
    return dict(row) if row else None


def save_lot(price, day, items, seller_id=None):
    """Записывает покупку и все её детали одной операцией. items: [(категория, data с ценой)].
    Возвращает id покупки."""
    with closing(db()) as conn, conn:
        cur = conn.execute("INSERT INTO lots (price, day, created_at, seller_id) VALUES (?, ?, ?, ?)",
                           (price, day, now_text(), seller_id))
        lot_id = cur.lastrowid
        for cat_key, data in items:
            conn.execute("INSERT INTO parts (category, data, added_at, lot_id, seller_id) VALUES (?, ?, ?, ?, ?)",
                         (cat_key, json.dumps(data, ensure_ascii=False), day, lot_id, seller_id))
        return lot_id


def delete_build(build_id):
    """Удаляет сборку, а все её детали возвращаются на склад (одинаковые сливаются)."""
    for p in build_parts(build_id):
        release_part(p["id"])
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM expenses WHERE build_id = ?", (build_id,))
        conn.execute("DELETE FROM builds WHERE id = ?", (build_id,))


# --- прочие расходы сборки и настройки ---
def list_expenses(build_id):
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT id, build_id, label, amount FROM expenses WHERE build_id = ? ORDER BY id",
            (build_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_expense(expense_id):
    with closing(db()) as conn:
        row = conn.execute(
            "SELECT id, build_id, label, amount FROM expenses WHERE id = ?", (expense_id,)
        ).fetchone()
    return dict(row) if row else None


def add_expense(build_id, label, amount, accumulate):
    """accumulate=True: если пункт с таким названием уже есть, сумма прибавляется к нему."""
    with closing(db()) as conn, conn:
        if accumulate:
            row = conn.execute(
                "SELECT id, amount FROM expenses WHERE build_id = ? AND label = ?", (build_id, label)
            ).fetchone()
            if row:
                conn.execute("UPDATE expenses SET amount = ? WHERE id = ?",
                             (round(row["amount"] + amount, 2), row["id"]))
                return row["id"]
        cur = conn.execute("INSERT INTO expenses (build_id, label, amount) VALUES (?, ?, ?)",
                           (build_id, label, round(amount, 2)))
        return cur.lastrowid


def set_expense_amount(expense_id, amount):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE expenses SET amount = ? WHERE id = ?", (round(amount, 2), expense_id))


def delete_expense(expense_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))


def lot_result(lot_id):
    """Что стало с покупкой целиком: сколько вернулось, сколько ещё лежит.
    У детали из проданной сборки выручка — её доля в цене сборки (по себестоимости)."""
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in
                 conn.execute(f"SELECT {PART_COLS} FROM parts WHERE lot_id = ?", (lot_id,))]
    out = {"revenue": 0.0, "sold_cost": 0.0, "left": 0.0, "left_count": 0, "sold_count": 0}
    for p in parts:
        price, build = part_price(p) or 0, get_build(p["build_id"]) if p["build_id"] else None
        if build and build["status"] == "sold":
            revenue = (build["sold_price"] or 0) * price / build["cost"] if build["cost"] else 0
        elif p["sold_price"] is not None:
            revenue = p["sold_price"]
        else:
            out["left"] += price
            out["left_count"] += part_count(p)
            continue
        out["revenue"] += revenue
        out["sold_cost"] += price
        out["sold_count"] += part_count(p)
    return {k: round(v, 2) for k, v in out.items()}


def list_lots():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT id, price, day FROM lots ORDER BY id DESC")]


def build_cost(parts):
    return sum(part_price(p) or 0 for p in parts)


def build_costs(build_id, parts=None):
    """Из чего складывается себестоимость сборки."""
    parts = build_parts(build_id) if parts is None else parts
    parts_total = build_cost(parts)
    expenses_total = sum(e["amount"] for e in list_expenses(build_id))
    overhead = get_setting_number("overhead", 0.0) if parts else 0.0
    return {
        "parts": round(parts_total, 2),
        "expenses": round(expenses_total, 2),
        "overhead": round(overhead, 2),
        "total": round(parts_total + expenses_total + overhead, 2),
    }

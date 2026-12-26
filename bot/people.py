"""Клиенты и продавцы в базе: карточки, контакты, обращения, чьи покупки и продажи."""
import json
import re
import zlib
from collections import defaultdict
from contextlib import closing

from bot import finance
from bot.database import PART_COLS, db, get_setting_text
from bot.dates import now_text
from bot.drafts import load_draft, save_draft
from bot.storage import _row_to_part, get_build, get_lot, get_part, list_sold_builds, list_sold_parts
from bot.texts import esc, money_text, part_count, part_price, plural, title_in_build


# Покупка — продажа с client_id (parts или builds). Обращение — строка в appeals, у него может быть
# доход за работу (money, kind "srv"). Все кнопки раздела начинаются с «k:».
CONTACT_KINDS = {"phone": ("📞", "Телефон"), "tg": ("✈️", "Telegram"), "fb": ("📘", "Facebook"), "other": ("💬", "Другое")}
CLIENT_SOURCES = ["Facebook Marketplace", "MyMarket.ge", "Unlim.ge", "Знакомые", "Telegram-барахолка"]
APPEAL_REASONS = ["❓ Вопрос", "🔧 Ремонт", "⬆️ Апгрейд", "🛡 Гарантия"]


def _row_to_client(row):
    return {"id": row["id"], "name": row["name"], "contacts": json.loads(row["contacts"]),
            "source": row["source"], "note": row["note"], "created_at": row["created_at"], "kind": row["kind"]}


def get_client(client_id):
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id or 0,)).fetchone()
    return _row_to_client(row) if row else None


def all_clients():
    with closing(db()) as conn:
        return [_row_to_client(r) for r in conn.execute("SELECT * FROM clients ORDER BY id DESC")]


def add_client(name, kind="client"):
    with closing(db()) as conn, conn:
        return conn.execute("INSERT INTO clients (name, created_at, kind) VALUES (?, ?, ?)", (name, now_text(), kind)).lastrowid


def update_client(client_id, key, value):
    if key not in ("name", "contacts", "source", "note"):
        raise ValueError(key)
    if key == "contacts":
        value = json.dumps(value, ensure_ascii=False)
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE clients SET {key} = ? WHERE id = ?", (value, client_id))


def list_sales():
    """Все продажи (p — деталь, b — сборка), новые первыми."""
    out = [{"key": f"p:{p['id']}", "at": p["sold_at"], "title": title_in_build(p), "cost": part_price(p) or 0,
            "price": p["sold_price"], "client_id": p["client_id"]} for p in list_sold_parts()]
    out += [{"key": f"b:{b['id']}", "at": b["sold_at"], "title": b["name"], "cost": b["cost"] or 0,
             "price": b["sold_price"] or 0, "client_id": b["client_id"]} for b in list_sold_builds()]
    return sorted(out, key=lambda s: str(s["at"]), reverse=True)


def get_sale(key):
    """Продажа по ключу «p:12» или «b:3». None, если её нет или она отменена."""
    kind, item_id = key.split(":")
    if kind == "p":
        p = get_part(int(item_id))
        if p is None or p["sold_price"] is None:
            return None
        return {"key": key, "title": title_in_build(p), "price": p["sold_price"], "client_id": p["client_id"],
                "at": p["sold_at"], "warranty": p["warranty"], "cost": part_price(p) or 0}
    b = get_build(int(item_id))
    if b is None or b["status"] != "sold":
        return None
    return {"key": key, "title": b["name"], "price": b["sold_price"] or 0, "client_id": b["client_id"],
            "at": b["sold_at"], "warranty": b["warranty"], "cost": b["cost"] or 0}


def set_buyer(key, client_id):
    kind, item_id = key.split(":")
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE {'parts' if kind == 'p' else 'builds'} SET client_id = ? WHERE id = ?",
                     (client_id, int(item_id)))
        conn.execute("UPDATE debts SET client_id = ? WHERE sale_key = ?", (client_id, key))  # долг идёт за покупателем


APPEAL_SQL = ("SELECT a.id, a.client_id, a.reason, a.note, a.created_at, a.money_id, m.amount AS paid "
              "FROM appeals a LEFT JOIN money m ON m.id = a.money_id AND m.kind = 'srv' ")


def list_appeals():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(APPEAL_SQL + "ORDER BY a.created_at DESC, a.id DESC")]


def get_appeal(appeal_id):
    with closing(db()) as conn:
        row = conn.execute(APPEAL_SQL + "WHERE a.id = ?", (appeal_id,)).fetchone()
    return dict(row) if row else None


def add_appeal(client_id, reason):
    with closing(db()) as conn, conn:
        return conn.execute("INSERT INTO appeals (client_id, reason, created_at) VALUES (?, ?, ?)",
                            (client_id, reason, now_text())).lastrowid


def update_appeal(appeal_id, key, value):
    if key not in ("note", "money_id"):
        raise ValueError(key)
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE appeals SET {key} = ? WHERE id = ?", (value, appeal_id))


def delete_appeal(appeal):
    """Удаляет обращение и его доход за работу (и за прошлый месяц: рост пересчитается)."""
    move = finance.get_move(appeal["money_id"]) if appeal["money_id"] else None
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM appeals WHERE id = ?", (appeal["id"],))
    if move:
        finance.delete_move(move)


def custom_sources():
    try:
        return [str(x) for x in json.loads(get_setting_text("client_sources") or "[]")]
    except ValueError:
        return []


def text_key(text):
    """Короткая метка текста для кнопки: в отличие от номера в списке не съезжает, если список изменился."""
    return f"{zlib.crc32(text.encode()):08x}"


def contact_key(contact):
    return text_key(":".join(contact))


def contact_text(contact):
    kind, value = contact
    icon, title = CONTACT_KINDS.get(kind, CONTACT_KINDS["other"])
    return f"{icon} {title}: {value}" if kind == "fb" else f"{icon} {value}"


def guess_contact(text):
    if text.startswith("@") or "t.me/" in text.lower():
        return "tg"
    if "facebook.com" in text.lower() or "fb.com" in text.lower():
        return "fb"
    if re.fullmatch(r"\+?[\d\s()\-]{5,}", text):
        return "phone"
    return "other"


# --- продавцы (с 0.99) ---
# Продавец — та же карточка в clients: kind «seller», а кто и покупает, и продаёт, виден в обоих списках.
# Кто продал деталь, лежит в parts.seller_id. У покупки целиком продавец один на все детали, он же в lots.seller_id.
# Куда выбираем продавца: p:<деталь>, l:<покупка целиком>, d:0 — недописанная покупка этого чата.
def set_seller(target, item_id, seller_id, chat_id):
    part = get_part(item_id) if target == "p" else None
    if target == "d":
        draft = load_draft(chat_id)
        draft["seller"] = seller_id
        save_draft(chat_id, draft)
        return
    lot_id = item_id if target == "l" else part["lot_id"]
    with closing(db()) as conn, conn:
        if lot_id:
            conn.execute("UPDATE lots SET seller_id = ? WHERE id = ?", (seller_id, lot_id))
            conn.execute("UPDATE parts SET seller_id = ? WHERE lot_id = ?", (seller_id, lot_id))
        else:
            conn.execute("UPDATE parts SET seller_id = ? WHERE id = ?", (seller_id, item_id))


def current_seller(target, item_id, chat_id):
    """(есть ли ещё такая деталь или покупка, id её продавца)."""
    item = {"p": get_part, "l": get_lot, "d": lambda _: load_draft(chat_id)}[target](item_id)
    return item is not None, item and item.get("seller" if target == "d" else "seller_id")


def seller_line(seller_id):
    seller = get_client(seller_id)
    return f"🏪 Куплено у: {esc(seller['name'])}" if seller else ""


def all_purchases():
    """{id продавца: [покупки]}: детали по одной, покупка целиком — одной строкой. Новые первыми."""
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in conn.execute(f"SELECT {PART_COLS} FROM parts WHERE seller_id IS NOT NULL")]
        lots = [dict(r) for r in conn.execute("SELECT * FROM lots WHERE seller_id IS NOT NULL")]
        sold = {r["id"] for r in conn.execute("SELECT id FROM builds WHERE status = 'sold'")}
    out = defaultdict(list)
    for p in parts:
        if not p["lot_id"]:
            icon = "💵" if p["sold_price"] is not None or p["build_id"] in sold else "🛠" if p["build_id"] else "📦"
            out[p["seller_id"]].append({"day": p["added_at"] or "", "title": f"{icon} {title_in_build(p)}", "price": part_price(p),
                                        "data": f"f:view:{p['id']}"})
    for lot in lots:
        count = sum(part_count(p) for p in parts if p["lot_id"] == lot["id"])
        out[lot["seller_id"]].append({"day": lot["day"] or "", "title": f"🛒 Покупка целиком, {count} шт.",
                                      "price": lot["price"], "data": f"lotinfo:{lot['id']}"})
    for items in out.values():
        items.sort(key=lambda x: x["day"], reverse=True)
    return out


def buys_text(s):
    return plural(len(s["buys"]), "покупка", "покупки", "покупок") + f" на {money_text(s['spent'])}"


def is_only_seller(s):
    return s["is_seller"] and not s["is_client"]

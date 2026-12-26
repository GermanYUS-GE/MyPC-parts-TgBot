"""Клиент целиком: итоги, поиск, объединение и удаление со всеми связями."""
import json
import re
from contextlib import closing

from bot.database import db
from bot.debt_records import delete_debt, list_cancels, list_debts, write_off_debt
from bot.parsing import search_word_re
from bot.people import all_clients, all_purchases, get_client, list_appeals, list_sales


def delete_client(client_id):
    """Продажи и деньги остаются, покупатель становится неизвестным. Невозвращённый долг списывается."""
    for debt in list_debts("d.client_id = ?", client_id):
        write_off_debt(debt)
        if not debt["sale_key"]:
            delete_debt(debt["id"])
    with closing(db()) as conn, conn:
        # Долг у продажи остаётся с ней: он нужен, если её потом отменят
        conn.execute("UPDATE debts SET client_id = NULL WHERE client_id = ?", (client_id,))
        conn.execute("UPDATE cancels SET client_id = NULL WHERE client_id = ?", (client_id,))
        conn.execute("DELETE FROM reminders WHERE client_id = ?", (client_id,))
        conn.execute("UPDATE parts SET client_id = NULL WHERE client_id = ?", (client_id,))
        conn.execute("UPDATE builds SET client_id = NULL WHERE client_id = ?", (client_id,))
        conn.execute("UPDATE parts SET seller_id = NULL WHERE seller_id = ?", (client_id,))
        conn.execute("UPDATE lots SET seller_id = NULL WHERE seller_id = ?", (client_id,))
        conn.execute("DELETE FROM appeals WHERE client_id = ?", (client_id,))
        conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))


def client_stats():
    """{id: продажи ему, обращения, покупки у него (buys) и итоги}. Есть у каждого клиента и продавца."""
    purchases = all_purchases()
    out = {c["id"]: {"client": c, "sales": [], "appeals": [], "debts": [], "cancels": []} for c in all_clients()}
    for sale in list_sales():
        if sale["client_id"] in out:
            out[sale["client_id"]]["sales"].append(sale)
    for appeal in list_appeals():
        if appeal["client_id"] in out:
            out[appeal["client_id"]]["appeals"].append(appeal)
    for name, items in (("debts", list_debts()), ("cancels", list_cancels())):
        for item in items:
            if item["client_id"] in out:
                out[item["client_id"]][name].append(item)
    for s in out.values():
        kind, s["buys"] = s["client"]["kind"], purchases.get(s["client"]["id"], [])
        s["spent"] = round(sum(x["price"] or 0 for x in s["buys"]), 2)
        s["is_seller"] = kind != "client" or bool(s["buys"])
        s["is_client"] = kind != "seller" or bool(s["sales"] or s["appeals"] or s["debts"])
        s["owed"] = round(sum(d["left"] for d in s["debts"] if d["kind"] != "own"), 2)
        s["own"] = round(sum(d["left"] for d in s["debts"] if d["kind"] == "own"), 2)
        s["bought"] = round(sum(x["price"] for x in s["sales"]), 2)
        s["paid"] = round(sum(a["paid"] or 0 for a in s["appeals"]), 2)
        s["earned"] = round(sum(x["price"] - x["cost"] for x in s["sales"]) + s["paid"]
                            - sum(d["lost"] for d in s["debts"] if d["kind"] == "sale"), 2)
        s["days"] = len({str(x["at"])[:10] for x in s["sales"]})  # две покупки в один день — один визит
        s["last"] = max([str(x["at"]) for x in s["sales"]] + [a["created_at"] for a in s["appeals"] + s["debts"] + s["cancels"]]
                        + [s["client"]["created_at"]])
    return out


def search_clients(query):
    """По имени и контактам. Номер телефона можно писать частью и с любыми пробелами."""
    low = query.lower().replace("ё", "е")
    words = [w for w in map(search_word_re, low.split()) if w]
    digits = re.sub(r"\D", "", query) if re.fullmatch(r"\+?[\d\s()\-]+", query.strip()) else ""
    if not words or len(re.sub(r"[\W_]", "", low)) < 2:
        return []
    out = []
    for c in all_clients():
        text = "\n".join([c["name"]] + [v for _, v in c["contacts"]]).lower().replace("ё", "е")
        phones = [re.sub(r"\D", "", v) for k, v in c["contacts"] if k == "phone"]
        if all(w.search(text) for w in words) or (len(digits) >= 4 and any(digits in p for p in phones)):
            out.append(c)
    return out


# --- объединение клиентов (с 0.98) ---
def merge_clients(keep_id, gone_id):
    """Всё от второй карточки переходит к первой, вторая удаляется."""
    keep, gone = get_client(keep_id), get_client(gone_id)
    contacts = keep["contacts"] + [x for x in gone["contacts"] if x not in keep["contacts"]]
    note = "; ".join(x for x in dict.fromkeys((keep["note"], gone["note"])) if x)
    with closing(db()) as conn, conn:
        for table in ("parts", "builds", "appeals", "debts", "cancels", "reminders"):
            conn.execute(f"UPDATE {table} SET client_id = ? WHERE client_id = ?", (keep_id, gone_id))
        for table in ("parts", "lots"):
            conn.execute(f"UPDATE {table} SET seller_id = ? WHERE seller_id = ?", (keep_id, gone_id))
        if keep["kind"] != gone["kind"]:
            conn.execute("UPDATE clients SET kind = 'both' WHERE id = ?", (keep_id,))
        conn.execute("UPDATE clients SET contacts = ?, source = ?, note = ?, created_at = ? WHERE id = ?",
                     (json.dumps(contacts, ensure_ascii=False), keep["source"] or gone["source"], note,
                      min(keep["created_at"], gone["created_at"]), keep_id))
        conn.execute("DELETE FROM clients WHERE id = ?", (gone_id,))

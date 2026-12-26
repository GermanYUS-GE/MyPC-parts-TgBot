"""Карточка детали и папки одной модели."""
import json

from bot.catalog import CATEGORIES, TOTAL_CATS
from bot.dates import day_text
from bot.people import get_client, seller_line
from bot.storage import get_lot, list_parts
from bot.texts import cut, esc, field_active, fmt, money_text, part_count, part_price, plain
from bot.ui import btn, ic


# --- папки (с 0.8.5): записи одной модели (категория + название) в списке одной строкой ---
def folder_key(part):
    return part["cat"], str(part["data"].get("name", "")).strip().lower()


def group_folders(parts):
    """Записи, сгруппированные по модели, в прежнем порядке списка."""
    groups = {}
    for p in parts:
        groups.setdefault(folder_key(p), []).append(p)
    return list(groups.values())


def folder_parts(part, parts=None):
    """Свободные записи той же модели, что и эта деталь (её папка)."""
    parts = list_parts(part["cat"]) if parts is None else parts
    key = folder_key(part)
    return [p for p in parts if folder_key(p) == key]


def folder_label(group):
    total = sum(part_count(p) for p in group)
    return f"📂 {group[0]['data'].get('name', '—')} ×{total}"


def diff_label(part, group, with_price=True):
    """Строка внутри папки: количество и только то, чем записи отличаются друг от друга."""
    bits = [f"×{part_count(part)}"]
    for fld in CATEGORIES[part["cat"]]["fields"]:
        key = fld["key"]
        if key in ("name", "count", "price") or fld["hidden"]:
            continue
        seen = {json.dumps(p["data"].get(key), ensure_ascii=False, sort_keys=True) for p in group}
        if len(seen) > 1:
            bits.append(f"{fld['short']} {plain(fld, part['data'].get(key), part['data'])}")
    if len({p.get("added_at") for p in group}) > 1:
        bits.append(day_text(part["added_at"]) if part.get("added_at") else "без даты")
    if with_price and part_price(part) is not None:
        bits.append(money_text(part_price(part)))
    return " · ".join(bits)


def render_card(part):
    cat = CATEGORIES[part["cat"]]
    data = part["data"]
    lines = [f"{ic(part['cat'])} <b>{esc(str(data.get('name', '—')))}</b>", f"<i>{cat['title']}</i>", ""]
    count = part_count(part)
    for fld in cat["fields"][1:]:  # первое поле (название) уже в заголовке
        if fld["hidden"] or not field_active(fld, data):
            continue
        line = f"{fld['label']}: {fmt(fld, data.get(fld['key']), data)}"
        price = data.get(fld["key"])
        if fld["key"] == "price" and count > 1 and isinstance(price, (int, float)):
            line += f" (за штуку: {money_text(price / count)})"
        lines.append(line)
    size = data.get("size")
    if part["cat"] in TOTAL_CATS and data.get("count") and size:
        total = count * size
        total = int(total) if total == int(total) else total
        lines.append(f"Всего: {total} ГБ ({count} × {size} ГБ)")
    added = part.get("added_at")
    lines.append(f"📅 Поступила: {day_text(added)}" if added else "📅 Дата поступления не указана")
    lot = get_lot(part["lot_id"]) if part.get("lot_id") else None
    if lot:
        lines.append(f"🛒 Из покупки {day_text(lot['day'])} за {money_text(lot['price'])}")
    if part.get("seller_id"):
        lines.append(seller_line(part["seller_id"]))
    return "\n".join(lines)


def seller_btn(target, item_id, seller_id):
    seller = get_client(seller_id)
    return btn(f"🏪 Продавец: {cut(seller['name'], 30)}" if seller else "🏪 У кого куплено?", f"sl:who:{target}:{item_id}:0")

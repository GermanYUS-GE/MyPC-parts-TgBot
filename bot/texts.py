"""Оформление значений для сообщений: деньги, количество, названия."""
import html

from bot.catalog import CATEGORIES
from bot.config import CURRENCY, PSU_CERTS

esc = html.escape


def unit_of(fld, values=None):
    if fld["unit_fn"]:
        return fld["unit_fn"](values or {})
    return fld["unit"]


def plain(fld, value, values=None):
    """Значение для показа без HTML: '3.4 ГГц', 'DDR4' или '—'."""
    if value is None or value == "" or value == []:
        return "—"
    text = " + ".join(map(str, value)) if isinstance(value, list) else str(value)
    unit = unit_of(fld, values)
    if unit:
        text += " " + unit
    return text


def fmt(fld, value, values=None):
    return esc(plain(fld, value, values))


def field_active(fld, values):
    """Нужно ли это поле при таких значениях (поле с when может быть «выключено»)."""
    return fld["when"] is None or fld["when"](values)


def apply_defaults(cat_key, values):
    """Подставляет значения по умолчанию в пропущенные поля и убирает выключенные поля."""
    out = dict(values)
    for fld in CATEGORIES[cat_key]["fields"]:
        if not field_active(fld, out):
            out.pop(fld["key"], None)
            continue
        if fld["default"] is not None and out.get(fld["key"]) in (None, ""):
            out[fld["key"]] = fld["default"](out) if callable(fld["default"]) else fld["default"]
    return out


def part_count(part):
    count = part["data"].get("count")
    return int(count) if isinstance(count, (int, float)) and count >= 1 else 1


def part_cost(part, take):
    """Себестоимость `take` штук из позиции: пропорциональная доля (так же делит split_part)."""
    price = part_price(part) or 0
    count = part_count(part)
    return price if take >= count else round(price * take / count, 2)


def get_field(cat_key, key):
    for fld in CATEGORIES[cat_key]["fields"]:
        if fld["key"] == key:
            return fld
    return None


def back_target(cat_key):
    """Куда ведёт кнопка «Назад» из списка категории."""
    parent = CATEGORIES[cat_key].get("parent")
    return f"grp:{parent}" if parent else "parts"


def money(x):
    x = round(x, 2)
    return str(int(x)) if x == int(x) else f"{x:.2f}".rstrip("0")


def money_text(x):
    return (money(x) + " " + CURRENCY).strip()


def profit_text(profit):
    """+30 или -20 (с валютой)."""
    sign = "+" if profit > 0 else ("-" if profit < 0 else "")
    return sign + money_text(abs(profit))


def part_price(part):
    value = part["data"].get("price")
    return value if isinstance(value, (int, float)) else None


def part_label(part, with_price=False):
    """Подпись кнопки в списке: название + пара главных характеристик."""
    cat = CATEGORIES[part["cat"]]
    bits = []
    for key in cat["list_hint"]:
        value = part["data"].get(key)
        if value not in (None, ""):
            text = plain(get_field(part["cat"], key), value, part["data"])
            if key == "lighting":  # «Есть» в списке непонятно, пишем словами
                text = "с подсветкой" if value == "Есть" else "без подсветки"
            if key == "cert" and value == PSU_CERTS[0]:  # «Без сертификата» в списке не нужен
                continue
            bits.append(text)
    count = part["data"].get("count")
    if isinstance(count, (int, float)) and count > 1:
        bits.append(f"×{int(count)}")
    if with_price and part_price(part) is not None:
        bits.append(money_text(part_price(part)))
    name = str(part["data"].get("name", "—"))
    return name + (" · " + " · ".join(bits) if bits else "")


def title_in_build(p):
    """Название детали для строки сборки: имя, объём планки, ×количество."""
    data = p["data"]
    text = str(data.get("name", "—"))
    if p["cat"] == "ram" and data.get("size"):
        text += f" · {data['size']} ГБ"
    count = data.get("count")
    if isinstance(count, (int, float)) and count > 1:
        text += f" ×{int(count)}"
    return text


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    return f"{n} {few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many}"


def cut(text, size):
    return text if len(text) <= size else text[:size - 1] + "…"

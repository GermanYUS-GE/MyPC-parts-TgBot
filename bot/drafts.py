"""Покупка целиком: черновик и деление общей цены по деталям."""
import json
import re

from bot.catalog import BUILD_ORDER
from bot.database import delete_setting, get_setting_text, set_setting
from bot.texts import money_text


# Общая цена + детали без цены (с 0.8.5); цена делится по весам
# характеристик, часть цен можно вписать вручную (📌). Пока не нажато «Сохранить»,
# покупка — черновик в settings (lot_draft:<chat_id>): переживает перезапуск бота.
LOT_CATS = BUILD_ORDER + ["other"]


def draft_key(chat_id):
    return f"lot_draft:{chat_id}"


def load_draft(chat_id):
    raw = get_setting_text(draft_key(chat_id))
    if not raw:
        return None
    try:
        draft = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(draft, dict) or not isinstance(draft.get("items"), list):
        return None
    return draft


def save_draft(chat_id, draft):
    set_setting(draft_key(chat_id), json.dumps(draft, ensure_ascii=False))


def drop_draft(chat_id):
    delete_setting(draft_key(chat_id))


def _num(value, default):
    return value if isinstance(value, (int, float)) and value > 0 else default


def auto_weight(cat_key, data):
    """Примерная «ценность» позиции для деления цены покупки (не цена, только пропорция)."""
    count = int(_num(data.get("count"), 1))
    name = str(data.get("name", "")).lower()
    if cat_key == "gpu":
        vram_type = str(data.get("vram_type", "")).upper()
        type_k = {"GDDR7": 1.4, "GDDR6X": 1.4, "GDDR6": 1.2, "GDDR5X": 1.0, "HBM2": 1.0,
                  "GDDR5": 0.85}.get(vram_type, 0.4)
        name_k = 1.3 if "rtx" in name else (0.6 if re.search(r"\bgt\s?\d", name) else 1.0)
        weight = (40 + _num(data.get("vram"), 2) * 15) * type_k * name_k
    elif cat_key == "cpu":
        weight = (_num(data.get("cores"), 2) * 8 + _num(data.get("threads"), 2) * 3
                  + _num(data.get("freq"), 3) * 10)
        socket_ = str(data.get("socket", "")).upper()
        if socket_ in ("AM5", "LGA1700", "LGA1851"):
            weight *= 1.6
        elif socket_ in ("AM4", "LGA1200", "LGA1151", "LGA2066", "LGA2011-3"):
            weight *= 1.2
        elif socket_ in ("LGA775", "LGA1156", "LGA1155", "AM3", "AM3+"):
            weight *= 0.5
    elif cat_key == "mb":
        ram_k = {"DDR5": 1.6, "DDR4": 1.2, "DDR3": 0.7, "DDR2": 0.4}.get(str(data.get("ram_type", "")), 1.0)
        weight = 40 * ram_k + 5 * _num(data.get("m2"), 0)
    elif cat_key == "ram":
        per_gb = {"DDR5": 5, "DDR4": 3, "DDR3": 1.5, "DDR2": 0.7}.get(str(data.get("ram_type", "")), 2)
        weight = _num(data.get("size"), 4) * per_gb + 3
    elif cat_key == "ssd":
        tb = _num(data.get("size"), 256) / 1000
        nvme = str(data.get("interface", "")).strip().lower() == "nvme"
        weight = (15 + tb * 30) if nvme else (10 + tb * 20)
        health = data.get("health")
        if isinstance(health, (int, float)):
            weight *= max(0.3, health / 100)
    elif cat_key == "hdd":
        weight = 5 + _num(data.get("size"), 500) / 1000 * 8
        state_ = str(data.get("state", ""))
        if state_.startswith("Плохо"):
            weight *= 0.3
        elif state_.startswith("Тревога"):
            weight *= 0.6
    elif cat_key == "psu":
        cert = str(data.get("cert", ""))
        weight = _num(data.get("power"), 400) / 10
        if any(x in cert for x in ("Gold", "Platinum", "Titanium")):
            weight *= 1.3
    elif cat_key == "cooler":
        weight = 15 + 3 * _num(data.get("heatpipes"), 0) if data.get("ctype") == "Башенный" else 5
    elif cat_key == "case":
        weight = 20
    elif cat_key == "fan":
        weight = 3
    else:  # «Прочее» и всё новое: небольшой одинаковый вес
        weight = 5
    return weight * count


def lot_shares(price, items):
    """(доли цены по позициям, текст проблемы или None). Вписанные (📌) цены не трогаются,
    остаток делится по весам; доли целые, остаток от округления — самой дорогой."""
    shares = [it["fixed"] if it.get("fixed") is not None else 0 for it in items]
    fixed_sum = round(sum(shares), 2)
    free = [i for i, it in enumerate(items) if it.get("fixed") is None]
    rest = round(price - fixed_sum, 2)
    if not free:
        if items and abs(rest) > 0.001:
            return shares, (f"Цены вписаны у всех деталей: вместе {money_text(fixed_sum)}, "
                            f"а заплачено {money_text(price)} (разница {money_text(abs(rest))}). "
                            "Поправь цены или подгони их пропорционально.")
        return shares, None
    if rest < 0:
        return shares, (f"Вписанные цены вместе {money_text(fixed_sum)} — это больше, "
                        f"чем заплачено за покупку ({money_text(price)}). Поправь их "
                        "или впиши цены всем деталям и подгони пропорционально.")
    weights = [auto_weight(items[i]["cat"], items[i]["data"]) for i in free]
    total_w = sum(weights)
    raw = [rest * w / total_w for w in weights] if total_w > 0 else [rest / len(free)] * len(free)
    rounded = [round(x) for x in raw]
    big = max(range(len(free)), key=lambda j: raw[j])
    rounded[big] = round(rounded[big] + rest - sum(rounded), 2)
    if rounded[big] < 0:  # очень маленький остаток: без округления до целых
        rounded = [round(x, 2) for x in raw]
        rounded[big] = round(rounded[big] + rest - sum(rounded), 2)
    for j, i in enumerate(free):
        shares[i] = rounded[j]
    return shares, None


def lot_fit(draft):
    """«Подогнать пропорционально»: все вписанные цены × (цена покупки / их сумма)."""
    items = draft["items"]
    total = sum(it["fixed"] for it in items if it.get("fixed") is not None)
    if total <= 0 or any(it.get("fixed") is None for it in items):
        return False
    price = draft["price"]
    raw = [it["fixed"] * price / total for it in items]
    rounded = [round(x) for x in raw]
    big = max(range(len(items)), key=lambda j: raw[j])
    rounded[big] = round(rounded[big] + price - sum(rounded), 2)
    if rounded[big] < 0:
        rounded = [round(x, 2) for x in raw]
        rounded[big] = round(rounded[big] + price - sum(rounded), 2)
    for it, value in zip(items, rounded):
        it["fixed"] = value
    return True

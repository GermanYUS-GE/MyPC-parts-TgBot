"""Проценты, сроки и подсказка цены."""
import math

from bot import dates
from bot.config import STALE_DAYS, TARGET_MARGIN
from bot.database import get_setting_number
from bot.dates import date_text, days_between
from bot.texts import money_text, part_price, profit_text


# --- проценты и сроки (с 0.9) ---
def pct(x, sign=False):
    """33%, 3.8%, +12% (знак по желанию)."""
    text = f"{x:.0f}" if abs(x) >= 10 else f"{x:.1f}".rstrip("0").rstrip(".")
    if text in ("0", "-0"):
        return "0%"
    return ("+" if sign and x > 0 else "") + text + "%"


def margin_text(cost, revenue):
    """'Маржа 33% · наценка 50%'. На ноль не делим: вместо процента прочерк."""
    margin = pct((revenue - cost) / revenue * 100) if revenue > 0 else "—"
    markup = pct((revenue - cost) / cost * 100) if cost > 0 else "—"
    return f"Маржа <b>{margin}</b> · наценка {markup}"


def target_margin():
    return get_setting_number("target_margin", TARGET_MARGIN)


def target_price(cost):
    """Цена под целевую маржу, целая, с округлением вверх."""
    return math.ceil(round(cost / (1 - target_margin() / 100), 4))


def price_hint(cost, count=1):
    """Подсказка цены: минимум без убытка и цена под целевую маржу. Пусто, если закупка неизвестна."""
    if not cost or cost <= 0:
        return ""
    goal = target_price(cost)
    text = f"🎯 Без убытка: от {money_text(cost)} · при марже {pct(target_margin())}: <b>{money_text(goal)}</b>"
    if count > 1:
        text += f"\n     за штуку: от {money_text(cost / count)} · {money_text(goal / count)}"
    return text


def stale_days():
    return int(get_setting_number("stale_days", STALE_DAYS))


def part_days(part):
    """Сколько дней деталь лежит (или пролежала до продажи)."""
    return days_between(part.get("added_at"), part.get("sold_at") or dates.now_dt().date().isoformat())


def build_days(build, parts):
    """Средний срок по деталям сборки: дорогие детали весят больше. None, если дат нет."""
    end = build["sold_at"] or dates.now_dt().date().isoformat()
    known = [(days_between(p["added_at"], end), part_price(p) or 0) for p in parts]
    known = [(d, w) for d, w in known if d is not None]
    if not known:
        return None
    weight = sum(w for _, w in known)
    if not weight:
        return round(sum(d for d, _ in known) / len(known))
    return round(sum(d * w for d, w in known) / weight)


def speed_lines(cost, sold_price, days, average=False):
    """Срок продажи, прибыль в день и доходность в месяц."""
    if days is None:
        return []
    if days == 0:
        return ["⏱ Срок продажи: в тот же день"]
    profit = sold_price - cost
    lines = [f"⏱ Срок продажи: {days} дн." + (" (в среднем по деталям)" if average else "")]
    speed = f"⚡ Прибыль в день: {profit_text(profit / days)}"
    if cost > 0:
        speed += f" · доходность {pct(profit / cost * 30 / days * 100, sign=True)} в месяц"
    return lines + [speed]


def sale_lines(cost, sold_price, sold_at):
    """Себестоимость, цена продажи, прибыль, маржа с наценкой."""
    return [
        f"💰 Себестоимость: {money_text(cost)}",
        f"💵 Продано за: {money_text(sold_price)}  ({date_text(sold_at)})",
        f"📈 Прибыль: <b>{profit_text(sold_price - cost)}</b>",
        f"📊 {margin_text(cost, sold_price)}",
    ]

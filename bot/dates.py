"""Даты и время по часовому поясу владельца. Текущее время брать только через now_dt()."""
from datetime import date, datetime, timedelta, timezone

from bot.config import TZ_HOURS


def now_dt():
    return datetime.now(timezone(timedelta(hours=TZ_HOURS)))


def now_text():
    return now_dt().strftime("%Y-%m-%d %H:%M")


def date_text(stamp):
    """'2026-11-21 11:30' -> '21.11.2026'"""
    try:
        return datetime.strptime(stamp, "%Y-%m-%d %H:%M").strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return "—"


def day_text(stamp):
    """'2026-11-21' или '2026-11-21 11:30' -> '21.11.2026'"""
    try:
        return date.fromisoformat(str(stamp)[:10]).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return "—"


def parse_day(text):
    """'25.11.2026', '25.11.26', '25.11' или '25/11/2026' -> date. None, если не подошло."""
    text = text.strip().replace("/", ".").replace("-", ".").replace(",", ".")
    today = now_dt().date()
    for pattern in ("%d.%m.%Y", "%d.%m.%y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    try:
        return datetime.strptime(f"{text}.{today.year}", "%d.%m.%Y").date()
    except ValueError:
        return None


def days_between(start, end):
    """Полных дней между датами ('YYYY-MM-DD' или со временем). None, если даты нет."""
    try:
        return max(0, (date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days)
    except ValueError:
        return None


MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август",
          "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
              "сентября", "октября", "ноября", "декабря"]


def today_local():
    return now_dt().date()


def month_bounds(year, month):
    start = date(year, month, 1)
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return start, nxt - timedelta(days=1)


def week_bounds(monday):
    return monday, monday + timedelta(days=6)


def add_months(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")


def day_short(day):
    """'2026-12-28' -> '28.12, пн'. Год виден, только если он не текущий."""
    d = date.fromisoformat(day)
    return d.strftime("%d.%m" if d.year == now_dt().year else "%d.%m.%Y") + f", {WEEKDAYS[d.weekday()]}"

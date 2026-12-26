"""Разбор того, что пишет человек: числа, суммы, сроки, даты, русское написание моделей."""
import re
from datetime import date, timedelta

from bot import dates
from bot.dates import add_months, parse_day


def fld_options(fld, values):
    return fld["options_fn"](values) if fld["options_fn"] else fld["options"]


def parse_value(fld, kind, text):
    """Превращает введённый текст в значение. None, если не подошло."""
    text = text.strip()
    if not text:
        return None
    if kind in ("number", "int"):
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            return None
        low, high = fld.get("min"), fld.get("max")
        if low is None:
            if number <= 0:
                return None
        elif number < low:
            return None
        if high is not None and number > high:
            return None
        if kind == "int" and number != int(number):
            return None
        return int(number) if number == int(number) else number
    return text[:500]


def multi_choices(fld, values, selected):
    """Кнопки поля с галочками: готовые варианты + свои, введённые через «Другое»."""
    base = list(fld_options(fld, values))
    return base + [x for x in selected if x not in base]


def multi_value(fld, values, selected):
    """Выбранное в постоянном порядке (как в списке вариантов): так одинаковые детали
    с одним и тем же набором разъёмов считаются одинаковыми. Пусто -> None."""
    ordered = [x for x in multi_choices(fld, values, selected) if x in selected]
    return ordered or None


MONEY_RE = re.compile(r"(\d{1,3}(?: \d{3})+|\d+)([.,]\d{1,2})?(?:\s+(.*))?", re.S)


def parse_money(text):
    """'200', '1 500' или '200 на ремонт' -> (сумма, заметка). None, если не подошло."""
    match = MONEY_RE.fullmatch(text.strip().replace("\u00a0", " "))
    if not match:
        return None
    whole, cents, note = match.groups()
    amount = float(whole.replace(" ", "") + (cents or "").replace(",", "."))
    return amount, " ".join((note or "").split())[:60]


# «такси 20», «доставка 1 500 лари»: сумма в конце
NOTE_MONEY_RE = re.compile(r"(\S.*?)\s+(\d{1,3}(?: \d{3})+|\d+)([.,]\d{1,2})?\s*(?:лари|лар|gel|₾)?\.?", re.S | re.I)


def parse_note_money(text):
    """'такси 20' -> (20, 'такси'). None, если текст не заканчивается суммой."""
    match = NOTE_MONEY_RE.fullmatch(text.strip().replace("\u00a0", " "))
    if not match:
        return None
    note, whole, cents = match.groups()
    return float(whole.replace(" ", "") + (cents or "").replace(",", ".")), " ".join(note.split())[:60]


TERM_RE = re.compile(r"(?:через\s+)?(\d{1,4})?\s*(д|дн\w*|день|нед\w*|мес\w*|год\w*|лет)?\.?")


def parse_term(text, start):
    """«10», «2 недели», «месяц», «завтра» или дата -> день после start. None, если не подошло."""
    text = text.strip().lower()
    try:
        match = TERM_RE.fullmatch(text)
        if text == "завтра":
            end = start + timedelta(days=1)
        elif text and match:
            number, unit = int(match[1] or 1), match[2] or "д"
            if unit.startswith("нед"):
                end = start + timedelta(days=7 * number)
            elif unit.startswith("д"):
                end = start + timedelta(days=number)
            else:
                end = add_months(start, number * (1 if unit.startswith("мес") else 12))
        else:
            end = parse_day(text)
            if end and end <= start and len(re.findall(r"\d+", text)) == 2:  # «10.01» в декабре — это уже следующий год
                end = end.replace(year=end.year + 1)
    except (ValueError, OverflowError):
        return None
    return end if end and start < end <= start + timedelta(days=3660) else None


WEEKDAY_WORDS = ("понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресен")
MONTH_STEMS = ("янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def parse_clock(text):
    """«15», «в 15:30», «15.30», «1530» -> '15:30'. None, если не подошло."""
    match = re.fullmatch(r"(?:в\s+)?(\d{1,2})(?:[:.\s]?(\d\d))?(?:\s*(?:ч|час\w*))?", text.strip().lower())
    if not match or int(match[1]) > 23 or int(match[2] or 0) > 59:
        return None
    return f"{int(match[1]):02d}:{match[2] or '00'}"


def parse_plan_day(text):
    """«завтра», «28.12», «28 декабря», «27 числа», «в пятницу», «через 3 дня» -> день не раньше сегодняшнего или None."""
    today, text = dates.now_dt().date(), re.sub(r"^во?\s+", "", text.strip().lower())
    words = {"": 0, "сегодня": 0, "завтра": 1, "послезавтра": 2}
    if text in words:
        return today + timedelta(days=words[text])
    for i, stem in enumerate(WEEKDAY_WORDS):
        if re.fullmatch(stem + r"\w{0,2}", text):
            return today + timedelta(days=(i - today.weekday()) % 7 or 7)
    match = re.fullmatch(r"(\d{1,2})(?:-?го)?\s+числ\w*", text)
    if match:
        for month in range(today.month, today.month + 12):  # ближайший месяц, где такое число ещё впереди
            try:
                day = date(today.year + (month - 1) // 12, (month - 1) % 12 + 1, int(match[1]))
            except ValueError:
                continue
            if day >= today:
                return day
        return None
    match = re.fullmatch(r"(\d{1,2})(?:-?го)?\s+([а-я]{3,})(?:\s+(\d{4}))?", text)
    month = next((i + 1 for i, stem in enumerate(MONTH_STEMS) if match and match[2].startswith(stem)), None)
    if month:
        text = f"{match[1]}.{month}" + (f".{match[3]}" if match[3] else "")
    if parse_day(text) == today:
        return today
    day = parse_term(text, today)
    if day and len(re.findall(r"\d+", text)) == 2 and (day - today).days > 270:
        return None  # «20.12» в конце декабря — скорее ошибка, чем планы на год вперёд
    return day


def parse_when(text):
    """«28.12 15:00», «завтра в 15», «до 29.12» -> (день, время или None, срок ли это). None, если не подошло."""
    text = " ".join(text.lower().split())
    deadline = text.startswith("до ")
    text, clock = text[3:] if deadline else text, None
    match = re.search(r"(?:^|\s)(в\s+\d{1,2}(?:[:.]\d\d)?(?:\s*(?:ч|час\w*))?|\d{1,2}:\d\d)$", text)
    if match:
        clock = parse_clock(match[1])
        if clock is None:
            return None
        text = text[:match.start()].strip()
    day = parse_plan_day(text) if text or clock else None
    return (day.isoformat(), clock, deadline and not clock) if day else None


def parse_past_day(text):
    """«вчера», «23.12» или «23.12.2026» -> день не позже сегодняшнего. None, если не подошло."""
    today, words = dates.now_dt().date(), {"сегодня": 0, "вчера": 1, "позавчера": 2}
    text = text.strip().lower()
    if text in words:
        return today - timedelta(days=words[text])
    day = parse_day(text)
    if day and day > today and len(re.findall(r"\d+", text)) == 2:  # «30.12» в январе — это прошлый год
        try:
            day = day.replace(year=day.year - 1)
        except ValueError:
            return None
    return day if day and date(2000, 1, 1) <= day <= today else None


# Русское написание -> как в названиях деталей (голосовой ввод часто пишет по-русски)
SEARCH_ALIASES = {
    "райзен": "ryzen", "интел": "intel", "амд": "amd", "ртх": "rtx", "гтх": "gtx", "радеон": "radeon",
    "рх": "rx", "ай": "i", "ддр": "ddr", "ссд": "ssd", "нвме": "nvme", "кингстон": "kingston", "самсунг": "samsung", "асус": "asus",
    "гигабайт": "gigabyte", "мси": "msi", "зеон": "xeon", "gb": "гб", "tb": "тб",
}

# Русские буквы вместо латинских: по звучанию («и5» — i5, «б450» — B450) и по виду («х99» — X99, «н61» — H61)
LATIN = str.maketrans(dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                               "a b v g d e e zh z i i k l m n o p r s t u f h c ch sh sh  y  e yu ya".split(" "))))
LOOKALIKE = str.maketrans("авекмнорстух", "abekmhopctyx")


def spellings(run):
    """Как ещё могли записать это слово в названии: «и» -> и, i; «ртх» -> ртх, rtx."""
    out = [run, SEARCH_ALIASES.get(run), run.translate(LATIN), run.translate(LOOKALIKE) if len(run) < 4 else None]
    return list(dict.fromkeys(x for x in out if x))


def search_word_re(word):
    """«i5-12400» и «и5 12400» найдут «i5 12400F», «5600» найдёт «5600X», но «60» не найдёт «3060»."""
    runs = re.findall(r"[^\W\d_]+|\d+", word)
    if not runs:
        return None
    alts = ["(?:" + "|".join(spellings(r)) + ")" for r in runs]
    start = r"(?<!\d)" if runs[0].isdigit() else r"(?<![^\W\d_])"
    return re.compile(start + r"[^\w\n]*".join(alts) + (r"(?!\d)" if runs[-1].isdigit() else ""))

"""Категории комплектующих и их характеристики.

Новая характеристика — одна строка field(...) в нужной категории, новый сокет — строка в SOCKETS."""
from bot.config import CORES, COUNTS, CURRENCY, FAN_CONNECTORS, PSU_CERTS, RAM_TYPES, SOCKETS, THREAD_VALUES


# Чтобы добавить новую характеристику, достаточно дописать field(...) в нужную категорию.
# kind: "text" (вводится вручную), "number" (дробное число), "int" (целое),
#       "choice" (выбор кнопками, внизу всегда есть "Другое"),
#       "multi" (несколько вариантов галочками + «Готово»; хранится списком, с 0.8).
# numeric=True у choice: варианты и «Другое» это числа.
# minimum / maximum: допустимые границы для чисел.
def field(key, label, kind="text", options=None, unit="", optional=False, hint="",
          numeric=False, minimum=None, maximum=None, integer=False,
          options_fn=None, check=None, hint_fn=None, then=None,
          when=None, unit_fn=None, default=None, hidden=False, reask=False, allow_other=True,
          short=None):
    """options_fn(values) -> список вариантов, зависящий от уже введённого.
    check(value, values) -> текст ошибки или None. then: зависимые поля,
    которые нужно перепроверить, если это поле изменили.
    when(values) -> спрашивать ли это поле вообще (например, тип подсветки — только если она есть).
    unit_fn(values) -> единица, зависящая от других полей (Вт или А у линии 12V).
    default: значение (или функция от values), если поле пропустили.
    hidden: не показывать строкой в карточке. reask: спросить заново, если изменили поле,
    от которого это зависит. allow_other=False: у выбора нет кнопки «Другое».
    short: короткое название поля для строк внутри папки (с 0.8.5)."""
    return {
        "key": key, "label": label, "kind": kind, "options": options or [],
        "unit": unit, "optional": optional, "hint": hint, "numeric": numeric,
        "min": minimum, "max": maximum, "integer": integer,
        "options_fn": options_fn, "check": check, "hint_fn": hint_fn, "then": then or [],
        "when": when, "unit_fn": unit_fn, "default": default, "hidden": hidden,
        "reask": reask, "allow_other": allow_other,
        "short": short or label.split(" (")[0].split(",")[0],
    }


def price_field(optional=False):
    return field("price", "Цена", "number", unit=CURRENCY, minimum=0, optional=optional,
                 hint="Сколько стоила эта позиция целиком, все штуки вместе (если ничего, напиши 0)")


def count_field(label="Количество", options=None, optional=False):
    return field("count", label, "choice", options or COUNTS, unit="шт", numeric=True, integer=True,
                 optional=optional, default=1 if optional else None)


def v12_unit(values):
    return "Вт" if str(values.get("v12_unit", "")).startswith("В ваттах") else "А"


def threads_for(values):
    """Потоков не меньше, чем ядер, и не больше, чем вдвое."""
    cores = values.get("cores")
    if not cores:
        return [str(t) for t in THREAD_VALUES]
    cands = sorted(set(THREAD_VALUES) | {cores, cores * 2})
    return [str(t) for t in cands if cores <= t <= cores * 2]


def threads_check(value, values):
    cores = values.get("cores")
    if cores and not (cores <= value <= cores * 2):
        return f"При {cores} ядрах потоков может быть от {cores} до {cores * 2}."
    return None


CATEGORIES = {
    "mb": {
        "icon": "🔌",
        "title": "Материнская плата",
        "plural": "Материнские платы",
        "add": "Добавить материнскую плату",
        "list_hint": ["socket", "ram_type"],
        "fields": [
            field("name", "Название", hint="Например: ASUS Prime B450M-A"),
            field("socket", "Сокет", "choice", SOCKETS),
            field("ram_slots", "Слотов ОЗУ", "choice", ["1", "2", "4", "6", "8"], unit="шт", numeric=True, integer=True),
            field("ram_type", "Тип ОЗУ", "choice", RAM_TYPES),
            field("m2", "Слотов M.2", "choice", ["0", "1", "2", "3", "4"], unit="шт",
                  numeric=True, integer=True, optional=True,
                  hint="Разъёмы для NVMe-накопителей. Если не знаешь, пропусти"),
            count_field(),
            price_field(),
            field("notes", "Особенности", optional=True,
                  hint="Любые заметки о работе этой платы"),
        ],
    },
    "cpu": {
        "icon": "🧠",
        "title": "Процессор",
        "plural": "Процессоры",
        "add": "Добавить процессор",
        "list_hint": ["socket", "freq"],
        "fields": [
            field("name", "Название", hint="Например: Core i5-4590 или Ryzen 5 3600"),
            field("line", "Линейка", optional=True, hint="Например: Core i5, Ryzen 5, Xeon"),
            field("socket", "Сокет", "choice", SOCKETS),
            field("freq", "Частота", "number", unit="ГГц", hint="Например: 3.4"),
            field("cores", "Ядер", "choice", CORES, numeric=True, integer=True, then=["threads"]),
            field("threads", "Потоков", "choice", numeric=True, integer=True,
                  options_fn=threads_for, check=threads_check,
                  hint_fn=lambda v: f"Ядер: {v['cores']}. Показаны только подходящие варианты." if v.get("cores") else ""),
            count_field(),
            price_field(),
        ],
    },
    "ram": {
        "icon": "💾",
        "title": "Оперативная память",
        "plural": "Оперативная память",
        "add": "Добавить оперативную память",
        "list_hint": ["ram_type", "size"],
        "fields": [
            field("name", "Название", hint="Например: Kingston Fury Beast"),
            field("ram_type", "Тип", "choice", RAM_TYPES),
            field("count", "Количество планок", "choice", ["1", "2", "3", "4", "6", "8"], unit="шт", numeric=True, integer=True),
            field("size", "Объём одной планки", "choice", ["1", "2", "4", "8", "16", "32", "64"], unit="ГБ", numeric=True),
            field("freq", "Частота", "int", unit="МГц", hint="Например: 3200"),
            field("kind", "Назначение", "choice", ["Пользовательская", "Серверная"]),
            price_field(),
        ],
    },
    "ssd": {
        "icon": "⚡",
        "parent": "storage",
        "title": "SSD",
        "plural": "SSD-накопители",
        "add": "Добавить SSD",
        "list_hint": ["size", "interface"],
        "fields": [
            field("name", "Название", hint="Например: Kingston A400"),
            field("size", "Объём", "choice",
                  ["60", "120", "128", "240", "256", "480", "500", "512", "960", "1000", "2000"],
                  unit="ГБ", numeric=True),
            field("interface", "Подключение", "choice", ["SATA", "NVMe"]),
            field("count", "Количество", "choice", COUNTS, unit="шт", numeric=True, integer=True),
            field("health", "Состояние (здоровье)", "number", unit="%", optional=True,
                  minimum=0, maximum=100, hint="Число от 0 до 100, например 87", short="Здоровье"),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Например: есть битые сектора"),
        ],
    },
    "hdd": {
        "icon": "💿",
        "parent": "storage",
        "title": "HDD",
        "plural": "HDD-накопители",
        "add": "Добавить HDD",
        "list_hint": ["size", "state"],
        "fields": [
            field("name", "Название", hint="Например: WD Blue 1TB"),
            field("size", "Объём", "choice",
                  ["80", "160", "250", "320", "500", "640", "750", "1000", "2000", "3000", "4000"],
                  unit="ГБ", numeric=True),
            field("count", "Количество", "choice", COUNTS, unit="шт", numeric=True, integer=True),
            field("state", "Состояние (как в CrystalDiskInfo)", "choice",
                  ["Хорошо (Good)", "Тревога (Caution)", "Плохо (Bad)", "Неизвестно (Unknown)"],
                  short="Состояние"),
            field("health", "Здоровье, %", "number", unit="%", optional=True,
                  minimum=0, maximum=100,
                  hint="Если CrystalDiskInfo показывает процент, например 100"),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Например: щелчки при работе"),
        ],
    },
    "case": {
        "icon": "🗃",
        "title": "Корпус",
        "plural": "Корпуса",
        "add": "Добавить корпус",
        "list_hint": [],
        "fields": [
            field("name", "Название", hint="Например: игровой, со стеклом, Zalman S2 (тип пиши прямо в названии)"),
            count_field(),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Любые заметки"),
        ],
    },
    "fan": {
        "icon": "🌀",
        "title": "Вентилятор",
        "plural": "Вентиляторы",
        "add": "Добавить вентилятор",
        "list_hint": ["size", "count"],
        "fields": [
            field("name", "Название", hint="Например: Deepcool RF120"),
            field("size", "Размер", "choice", ["40", "60", "80", "90", "92", "120", "140", "200"],
                  unit="мм", numeric=True, integer=True),
            field("connector", "Подключение", "multi", FAN_CONNECTORS, optional=True,
                  hint="Отметь все разъёмы: бывают двойные, например Molex + 3-pin"),
            field("count", "Количество", "choice", COUNTS, unit="шт", numeric=True, integer=True),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Любые заметки"),
        ],
    },
    "gpu": {
        "icon": "🎮",
        "title": "Видеокарта",
        "plural": "Видеокарты",
        "add": "Добавить видеокарту",
        "list_hint": ["vram", "vram_type"],
        "fields": [
            field("name", "Название", hint="Например: GTX 1660 Super"),
            field("vram", "Объём видеопамяти", "choice",
                  ["1", "2", "3", "4", "6", "8", "10", "11", "12", "16", "24"],
                  unit="ГБ", numeric=True),
            field("vram_type", "Тип видеопамяти", "choice",
                  ["DDR2", "DDR3", "DDR4", "GDDR3", "GDDR5", "GDDR5X", "GDDR6", "GDDR6X", "GDDR7", "HBM2"]),
            count_field(),
            price_field(),
            field("notes", "Особенности работы", optional=True,
                  hint="Например: перегрев, нужно заменить термопасту"),
        ],
    },
    "psu": {
        "icon": "🔋",
        "title": "Блок питания",
        "plural": "Блоки питания",
        "add": "Добавить блок питания",
        "list_hint": ["power", "cert"],
        "fields": [
            field("name", "Название", hint="Например: Chieftec GPE-500S"),
            field("power", "Мощность", "choice",
                  ["300", "350", "400", "450", "500", "550", "600", "650", "700", "750", "850", "1000", "1200"],
                  unit="Вт", numeric=True, integer=True),
            field("cert", "Сертификат", "choice", PSU_CERTS, optional=True, allow_other=False,
                  hint="Значок 80 PLUS на наклейке или коробке. Если не знаешь, пропусти"),
            field("v12_unit", "Линия 12V: как указать", "choice", ["В ваттах (Вт)", "В амперах (А)"],
                  optional=True, hidden=True, allow_other=False, then=["v12"],
                  hint="Смотри на наклейке блока строку +12V. Можно пропустить"),
            field("v12", "Линия 12V", "number", unit_fn=v12_unit, reask=True,
                  when=lambda v: bool(v.get("v12_unit")),
                  hint_fn=lambda v: "Например: 480" if v12_unit(v) == "Вт" else "Например: 40"),
            count_field(),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Любые заметки"),
        ],
    },
    "cooler": {
        "icon": "❄️",
        "title": "Кулер для процессора",
        "short": "Кулер",
        "plural": "Кулеры для процессора",
        "add": "Добавить кулер",
        "list_hint": ["ctype", "lighting"],
        "fields": [
            field("name", "Название", optional=True,
                  default=lambda v: f"{v.get('ctype', '')} кулер".strip().capitalize(),
                  hint="Например: Deepcool AK400. Можно пропустить: тогда он назовётся по типу, "
                       "например «Башенный кулер»"),
            field("ctype", "Тип", "choice", ["Башенный", "Боксовый"], allow_other=False),
            field("heatpipes", "Медных трубок", "choice", ["0", "1", "2", "3", "4", "5", "6", "8"],
                  unit="шт", numeric=True, integer=True, optional=True),
            field("lighting", "Подсветка", "choice", ["Есть", "Нет"], optional=True,
                  allow_other=False, then=["light_type"]),
            field("light_type", "Тип подсветки", "choice", ["Регулируемая", "Автоматическая"],
                  optional=True, allow_other=False, reask=True,
                  when=lambda v: v.get("lighting") == "Есть"),
            count_field(optional=True),
            price_field(optional=True),
            field("notes", "Особенности", optional=True, hint="Любые заметки"),
        ],
    },
    "other": {
        "icon": "🧰",
        "title": "Прочее",
        "plural": "Прочее",
        "add": "Добавить прочее",
        "list_hint": [],
        "fields": [
            field("name", "Название", hint="Например: Wi-Fi адаптер TP-Link, мышь, кабель HDMI"),
            count_field(optional=True),
            price_field(),
            field("notes", "Особенности", optional=True, hint="Любые заметки"),
        ],
    },
}

# Группы: категория с "parent" показывается не в общем меню, а внутри группы
GROUPS = {
    "storage": {"icon": "🗄", "title": "Накопители", "items": ["ssd", "hdd"]},
}

# Порядок кнопок в меню комплектующих ("group:..." открывает подменю)
MENU = ["mb", "cpu", "cooler", "ram", "group:storage", "gpu", "psu", "case", "fan", "other"]

# Категории, у которых в карточке считается общий объём (количество × объём)
TOTAL_CATS = ("ram", "ssd", "hdd")

# Готовые пункты «Прочих расходов» в сборке: суммы по одному пункту складываются.
# Пункт «Другое» (своё название) добавляется отдельной строкой каждый раз.
# Кулер и блок питания с 0.7 — комплектующие, а не расходы.
EXPENSE_PRESETS = ["Провода"]

# Сборки: порядок деталей. Этих категорий в сборке только по одной штуке.
# «Прочее» (other) в сборках не участвует: только склад и отдельная продажа.
BUILD_ORDER = ["mb", "cpu", "cooler", "ram", "ssd", "hdd", "gpu", "psu", "case", "fan"]
SINGLE_SLOTS = ("mb", "cpu", "cooler", "psu", "case")


def short_title(cat_key):
    cat = CATEGORIES[cat_key]
    return cat.get("short", cat["title"])

"""Telegram-бот: склад компьютерных комплектующих.

Список изменений по версиям: CHANGELOG.md

Запуск:
    1. Один раз впиши BOT_TOKEN и OWNER_ID в файл .env рядом с main.py.
    2. python main.py
Переменные, заданные через set BOT_TOKEN=..., важнее файла .env.
"""
import asyncio
import difflib
import html
import itertools
import json
import logging
import math
import os
import re
import shutil
import socket
import sqlite3
import sys
import zlib
from collections import defaultdict
from contextlib import closing
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import (BotCommand, BufferedInputFile, CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, InputMediaDocument, KeyboardButton, Message,
                           ReplyKeyboardMarkup)

# ---------------------------------------------------------------------------
# НАСТРОЙКИ
# ---------------------------------------------------------------------------
def load_env(path):
    """Читает строки вида КЛЮЧ=значение из файла .env рядом с main.py.
    Переменные, уже заданные в окружении (например через set), важнее файла."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env(Path(__file__).with_name(".env"))

TOKEN = os.getenv("BOT_TOKEN")
# Если задать OWNER_ID, бот будет отвечать только тебе (иначе любой, кто найдёт бота,
# сможет менять твой склад). Свой id можно узнать у бота @userinfobot.
# Несколько человек с общей базой: id через запятую, например 111111111,222222222.
# Первый в списке — владелец: только он может /restore. Копия базы с 0.8 — у каждого своя.
_owners = [x for x in re.split(r"[,;\s]+", os.getenv("OWNER_ID") or "") if x]
if not all(x.isdigit() for x in _owners):
    raise SystemExit("OWNER_ID: только цифры, несколько id — через запятую, например 111111111,222222222.")
ALLOWED_IDS = [int(x) for x in _owners]
OWNER_ID = ALLOWED_IDS[0] if ALLOWED_IDS else 0

# База данных лежит рядом с main.py. На сервере (Railway) задай DATA_DIR=/data —
# папку постоянного диска (Volume), иначе база пропадёт при каждом обновлении.
DATA_DIR = Path(os.getenv("DATA_DIR") or Path(__file__).parent)
DB_PATH = DATA_DIR / "warehouse.db"

# Автобэкап: раз в день в это время (по TZ_HOURS) бот тихо обновляет закреплённый файл базы
BACKUP_HOUR = 23
# Планы без указанного времени (с 0.97) напоминают о себе в этот час нужного дня
REMIND_HOUR = 11

VERSION = "0.99.1"

# Часовой пояс для дат продаж и статистики: сдвиг от UTC в часах.
# Тбилиси = 4. Нужен, чтобы на сервере (где часы обычно по UTC) даты не уезжали.
TZ_HOURS = 4

# Валюта для цен. Например "$", "₾" или "" (тогда просто число).
CURRENCY = ""

# Порт-«замок»: не даёт запустить две копии бота одновременно
LOCK_PORT = 47653

# Деньги и скорость (с 0.9): значения по умолчанию, меняются кнопками в «💰 Капитал»
TARGET_MARGIN = 20   # целевая маржа в процентах для подсказки цены
STALE_DAYS = 30      # через сколько дней деталь считается залежавшейся
STALE_CHOICES = (14, 30, 60, 90)

# Списки вариантов. Чтобы добавить сокет или тип памяти, просто допиши строку.
SOCKETS = [
    "LGA775", "LGA1156", "LGA1155", "LGA1150", "LGA1151", "LGA1200",
    "LGA1700", "LGA1851", "LGA2011", "LGA2011-3", "LGA2066",
    "AM3", "AM3+", "AM4", "AM5",
]
RAM_TYPES = ["DDR2", "DDR3", "DDR4", "DDR5"]
COUNTS = ["1", "2", "3", "4", "5", "6", "8", "10"]
CORES = ["1", "2", "3", "4", "6", "8", "10", "12", "14", "16", "20", "24", "32"]
# Допустимые значения потоков: из них бот выбирает только подходящие под число ядер
THREAD_VALUES = [1, 2, 3, 4, 6, 8, 10, 12, 14, 16, 20, 24, 28, 32, 36, 40, 48, 56, 64]
FAN_CONNECTORS = ["3-pin", "4-pin PWM", "Molex", "SATA", "2-pin"]
PSU_CERTS = ["Без сертификата", "80+ White", "80+ Bronze", "80+ Silver", "80+ Gold",
             "80+ Platinum", "80+ Titanium"]


# ---------------------------------------------------------------------------
# ОПИСАНИЕ КАТЕГОРИЙ И ИХ ХАРАКТЕРИСТИК
# Чтобы добавить новую характеристику, достаточно дописать field(...) в нужную категорию.
# kind: "text" (вводится вручную), "number" (дробное число), "int" (целое),
#       "choice" (выбор кнопками, внизу всегда есть "Другое"),
#       "multi" (несколько вариантов галочками + «Готово»; хранится списком, с 0.8).
# numeric=True у choice: варианты и «Другое» это числа.
# minimum / maximum: допустимые границы для чисел.
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# БАЗА ДАННЫХ (SQLite). Одна таблица: у каждой детали есть id, категория
# и JSON с её характеристиками. Новые поля можно добавлять без переделки базы.
# ---------------------------------------------------------------------------
# Тестовый режим (с 0.9.1): путь к временной копии базы для того, чьё сообщение сейчас обрабатывается.
# None — обычная работа с основной базой. Ставит TestModeMiddleware, у каждого чата режим свой.
TEST_DB = ContextVar("test_db", default=None)


def db():
    conn = sqlite3.connect(TEST_DB.get() or DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


PART_COLS = "id, category, data, build_id, sold_price, sold_at, added_at, lot_id, client_id, warranty, seller_id"


def init_db():
    with closing(db()) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS parts ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "category TEXT NOT NULL, "
            "data TEXT NOT NULL)"
        )
        # build_id: если не пусто, деталь лежит в сборке и в складе её не видно
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(parts)")]
        if "build_id" not in cols:
            conn.execute("ALTER TABLE parts ADD COLUMN build_id INTEGER")
        # sold_price: если не пусто, деталь продана и лежит только в истории
        if "sold_price" not in cols:
            conn.execute("ALTER TABLE parts ADD COLUMN sold_price REAL")
        if "sold_at" not in cols:
            conn.execute("ALTER TABLE parts ADD COLUMN sold_at TEXT")
        # added_at: дата поступления на склад "YYYY-MM-DD" (с 0.7; у старых деталей пусто)
        if "added_at" not in cols:
            conn.execute("ALTER TABLE parts ADD COLUMN added_at TEXT")
        # lot_id: из какой «покупки целиком» деталь (с 0.8.5; у остальных пусто)
        if "lot_id" not in cols:
            conn.execute("ALTER TABLE parts ADD COLUMN lot_id INTEGER")
        # С 0.7 количество есть у всех категорий: старым записям без него ставим 1
        for row in conn.execute("SELECT id, category, data FROM parts").fetchall():
            cat = CATEGORIES.get(row["category"])
            if not cat or not any(f["key"] == "count" for f in cat["fields"]):
                continue
            data = json.loads(row["data"])
            if not isinstance(data.get("count"), (int, float)):
                data["count"] = 1
                conn.execute("UPDATE parts SET data = ? WHERE id = ?",
                             (json.dumps(data, ensure_ascii=False), row["id"]))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS builds ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT 'draft')"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS expenses ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "build_id INTEGER NOT NULL, "
            "label TEXT NOT NULL, "
            "amount REAL NOT NULL)"
        )
        # Покупки целиком (с 0.8.5): общая цена и дата, детали ссылаются через parts.lot_id
        conn.execute(
            "CREATE TABLE IF NOT EXISTS lots ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "price REAL NOT NULL, "
            "day TEXT, "
            "created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS settings ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL)"
        )
        # Деньги (с 0.9): движения мимо торговли и капитал на начало каждого месяца
        conn.execute(
            "CREATE TABLE IF NOT EXISTS money ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "kind TEXT NOT NULL, "
            "amount REAL NOT NULL, "
            "delta REAL NOT NULL, "
            "note TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS capital_snaps ("
            "month TEXT PRIMARY KEY, "
            "day TEXT NOT NULL, "
            "total REAL NOT NULL, "
            "cash REAL NOT NULL, "
            "stock REAL NOT NULL, "
            "builds REAL NOT NULL, "
            "money_id INTEGER NOT NULL)"
        )
        bcols = [r["name"] for r in conn.execute("PRAGMA table_info(builds)")]
        for col, kind in (("sold_price", "REAL"), ("sold_at", "TEXT"), ("cost", "REAL")):
            if col not in bcols:
                conn.execute(f"ALTER TABLE builds ADD COLUMN {col} {kind}")
        # Клиенты (с 0.96): покупатель хранится у продажи (client_id), обращения отдельно.
        # contacts — JSON [[вид, значение], ...]; money_id — доход за работу по обращению
        conn.execute(
            "CREATE TABLE IF NOT EXISTS clients ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, "
            "contacts TEXT NOT NULL DEFAULT '[]', "
            "source TEXT NOT NULL DEFAULT '', "
            "note TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS appeals ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "client_id INTEGER NOT NULL, "
            "reason TEXT NOT NULL, "
            "note TEXT NOT NULL DEFAULT '', "
            "money_id INTEGER, "
            "created_at TEXT NOT NULL)"
        )
        for table in ("parts", "builds"):
            if "client_id" not in [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN client_id INTEGER")
            # warranty: последний день гарантии у проданного "YYYY-MM-DD" (с 0.97)
            if "warranty" not in [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN warranty TEXT")
        # Продавцы (с 0.99): у кого куплено; kind карточки — client, seller или both
        for table, name, kind in (("parts", "seller_id", "INTEGER"), ("lots", "seller_id", "INTEGER"),
                                  ("clients", "kind", "TEXT NOT NULL DEFAULT 'client'")):
            if name not in [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        # Долги, их возвраты, отменённые продажи и напоминания (с 0.97), подробнее в разделе «ДОЛГИ»
        conn.execute(
            "CREATE TABLE IF NOT EXISTS debts ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "client_id INTEGER, "
            "kind TEXT NOT NULL, "
            "amount REAL NOT NULL, "
            "note TEXT NOT NULL DEFAULT '', "
            "sale_key TEXT, "
            "created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS debt_pays ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "debt_id INTEGER NOT NULL, "
            "amount REAL NOT NULL, "
            "lost INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cancels ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "client_id INTEGER, "
            "title TEXT NOT NULL, "
            "price REAL NOT NULL, "
            "sold_at TEXT, "
            "debt REAL NOT NULL DEFAULT 0, "
            "warranty TEXT, "
            "created_at TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS reminders ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "client_id INTEGER NOT NULL, "
            "chat_id INTEGER NOT NULL, "
            "day TEXT NOT NULL, "
            "text TEXT NOT NULL, "
            "status TEXT NOT NULL DEFAULT 'wait', "
            "created_at TEXT NOT NULL)"
        )
        # Планы (с 0.99): время, срок «до дня», прислано ли накануне, когда сделано. client_id = 0 — без клиента
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(reminders)")]
        for name, kind in (("time", "TEXT"), ("deadline", "INTEGER NOT NULL DEFAULT 0"),
                           ("early", "INTEGER NOT NULL DEFAULT 0"), ("done_at", "TEXT")):
            if name not in cols:
                conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {kind}")
        # С 0.7 статусов «готова/черновик» нет: все непроданные сборки просто «open»
        conn.execute("UPDATE builds SET status = 'open' WHERE status != 'sold'")


def add_part(category, data):
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO parts (category, data, added_at) VALUES (?, ?, ?)",
            (category, json.dumps(data, ensure_ascii=False), now_dt().date().isoformat()),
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


def get_setting_number(key, default=0.0):
    with closing(db()) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    try:
        return float(row["value"]) if row else default
    except (TypeError, ValueError):
        return default


def get_setting_text(key):
    with closing(db()) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key, value):
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value))
        )


def delete_setting(key):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))


# --- деньги и капитал (с 0.9) ---
# Деньги на руках не хранятся одним числом, а считаются: движения из таблицы money (стартовая сумма,
# вложил, взял, поправил) + итог торговли по самой базе (trade_balance). Поэтому покупка, правка цены,
# продажа и её отмена меняют деньги сами, отдельно ничего записывать не нужно.
MONEY_OUTSIDE = ("in", "out", "fix")  # деньги пришли или ушли мимо торговли: в рост капитала не входят
# Расход бизнеса (kind "biz", с 0.95: такси, доставка, инструменты) сюда не входит, поэтому уменьшает рост
# Доход за работу (kind "srv", с 0.96: ремонт, настройка) тоже не входит: он рост увеличивает
MONEY_REMOVABLE = MONEY_OUTSIDE + ("biz", "srv")


def assets():
    """Что куплено и ещё не продано, по закупке, и итог всех продаж."""
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in conn.execute(f"SELECT {PART_COLS} FROM parts")]
        builds = {r["id"]: r for r in conn.execute(f"SELECT {BUILD_COLS} FROM builds")}
        expenses = conn.execute("SELECT build_id, amount FROM expenses").fetchall()
    out = {"stock": 0.0, "stock_count": 0, "builds": 0.0, "sold_profit": 0.0, "no_price": 0,
           "builds_count": sum(b["status"] != "sold" for b in builds.values())}
    for b in builds.values():
        if b["status"] == "sold":
            out["sold_profit"] += (b["sold_price"] or 0) - (b["cost"] or 0)
    for p in parts:
        price = part_price(p) or 0
        build = builds.get(p["build_id"]) if p["build_id"] else None
        if build is not None and build["status"] == "sold":
            continue  # уже учтена в себестоимости проданной сборки
        if p["sold_price"] is not None:
            out["sold_profit"] += p["sold_price"] - price
            continue
        if part_price(p) is None:
            out["no_price"] += 1
        if p["build_id"]:
            out["builds"] += price
        else:
            out["stock"] += price
            out["stock_count"] += part_count(p)
    for e in expenses:
        build = builds.get(e["build_id"])
        if build is not None and build["status"] != "sold":
            out["builds"] += e["amount"]
    return out


def trade_balance(a=None):
    """Выручка минус всё потраченное на детали и сборки, за всё время."""
    a = a or assets()
    return round(a["sold_profit"] - a["stock"] - a["builds"], 2)


def money_started():
    with closing(db()) as conn:
        return conn.execute("SELECT 1 FROM money WHERE kind = 'start'").fetchone() is not None


def capital():
    """Капитал сейчас: деньги + долги бизнесу + склад + сборки. None, если стартовая сумма ещё не введена."""
    if not money_started():
        return None
    a = assets()
    with closing(db()) as conn:
        moves = conn.execute("SELECT COALESCE(SUM(delta), 0) FROM money").fetchone()[0]
    a["owed"], a["own"] = owed()  # пока долг не вернули, этих денег на руках нет, но они часть капитала
    a["cash"] = round(moves + trade_balance(a) - a["owed"], 2)
    a["total"] = round(a["cash"] + a["owed"] + a["stock"] + a["builds"], 2)
    return a


def add_money(kind, amount, note="", delta=None):
    """amount показывается в списке движений, delta реально меняет деньги (обычно это одно и то же)."""
    with closing(db()) as conn, conn:
        cur = conn.execute("INSERT INTO money (kind, amount, delta, note, created_at) VALUES (?, ?, ?, ?, ?)",
                           (kind, round(amount, 2), round(amount if delta is None else delta, 2), note, now_text()))
        return cur.lastrowid


def start_money(cash):
    """Стартовая сумма: всё купленное и проданное до этого момента в ней уже учтено."""
    if money_started():
        return False
    add_money("start", cash, delta=cash - trade_balance() + owed()[0])
    ensure_snapshot()
    return True


def delete_keeping_cash(action, kind, note):
    """Удаляет запись так, чтобы деньги на руках не изменились: они уже потрачены или получены.
    kind: loss (деталь или расход пропали: капитал уменьшается) или hist (стёрли строку истории)."""
    before = trade_balance()
    action()
    diff = round(before - trade_balance(), 2)
    if diff and money_started():
        add_money(kind, diff, note)


def list_money(after=0, upto=None):
    sql, args = "SELECT * FROM money WHERE id > ?", [after]
    if upto is not None:
        sql, args = sql + " AND id <= ?", args + [upto]
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]


def list_snapshots():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM capital_snaps ORDER BY month")]


def ensure_snapshot():
    """Раз в месяц запоминает капитал: от него считается рост. Повторный вызов ничего не делает."""
    month = now_dt().strftime("%Y-%m")
    snaps = list_snapshots()
    if snaps and snaps[-1]["month"] >= month:
        return
    cap = capital()
    if cap is None:
        return
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT OR IGNORE INTO capital_snaps (month, day, total, cash, stock, builds, money_id) "
            "VALUES (?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(id), 0) FROM money))",
            (month, now_dt().date().isoformat(), cap["total"], cap["cash"],
             round(cap["stock"], 2), round(cap["builds"], 2)))


def capital_months():
    """По месяцам: капитал в начале и в конце, вложено, взято, поправки, чистый рост
    и расходы бизнеса и доход за работу (biz и srv, в росте уже учтены)."""
    snaps, cap = list_snapshots(), capital()
    out = []
    for i, snap in enumerate(snaps):
        nxt = snaps[i + 1] if i + 1 < len(snaps) else None
        end = nxt["total"] if nxt else cap["total"]
        moves = list_money(snap["money_id"], nxt["money_id"] if nxt else None)
        sums = {k: round(sum(m["amount"] for m in moves if m["kind"] == k), 2) for k in MONEY_OUTSIDE}
        out.append({"month": snap["month"], "day": snap["day"], "start": snap["total"], "end": end, **sums,
                    "biz": round(-sum(m["amount"] for m in moves if m["kind"] == "biz"), 2),
                    "srv": round(sum(m["amount"] for m in moves if m["kind"] == "srv"), 2),
                    "growth": round(end - snap["total"] - sum(sums.values()), 2)})
    return out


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


# --- иконки категорий: свои эмодзи хранятся в settings как icon:<категория> ---
_ICON_CACHE = {}


def icon_info(key):
    """(эмодзи-текст, id своего эмодзи или None) для категории или группы."""
    cached = (TEST_DB.get(), key)  # у тестовой копии свои иконки
    if cached not in _ICON_CACHE:
        default = CATEGORIES[key]["icon"] if key in CATEGORIES else GROUPS[key]["icon"]
        emoji, custom_id = default, None
        raw = get_setting_text(f"icon:{key}")
        if raw:
            try:
                saved = json.loads(raw)
                emoji, custom_id = saved.get("e") or default, saved.get("id")
            except (ValueError, AttributeError):
                pass
        _ICON_CACHE[cached] = (emoji, custom_id)
    return _ICON_CACHE[cached]


def set_icon(key, emoji, custom_id):
    """emoji=None: вернуть стандартную иконку."""
    if emoji is None:
        delete_setting(f"icon:{key}")
    else:
        set_setting(f"icon:{key}", json.dumps({"e": emoji, "id": custom_id}, ensure_ascii=False))
    _ICON_CACHE.pop((TEST_DB.get(), key), None)


def ic(key):
    """Иконка для текста сообщения (HTML). Свой эмодзи виден, если у владельца бота Premium."""
    emoji, custom_id = icon_info(key)
    if custom_id:
        return f'<tg-emoji emoji-id="{esc(custom_id)}">{esc(emoji)}</tg-emoji>'
    return emoji


def icon_btn(key, label, data):
    """Кнопка с иконкой категории: свой эмодзи ставится отдельным полем кнопки."""
    emoji, custom_id = icon_info(key)
    if custom_id:
        return InlineKeyboardButton(text=label, callback_data=data, icon_custom_emoji_id=custom_id)
    return btn(f"{emoji} {label}", data)


# ---------------------------------------------------------------------------
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ---------------------------------------------------------------------------
esc = html.escape


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chunk(items, size):
    return [items[i:i + size] for i in range(0, len(items), size)]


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


def days_between(start, end):
    """Полных дней между датами ('YYYY-MM-DD' или со временем). None, если даты нет."""
    try:
        return max(0, (date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days)
    except ValueError:
        return None


def part_days(part):
    """Сколько дней деталь лежит (или пролежала до продажи)."""
    return days_between(part.get("added_at"), part.get("sold_at") or now_dt().date().isoformat())


def build_days(build, parts):
    """Средний срок по деталям сборки: дорогие детали весят больше. None, если дат нет."""
    end = build["sold_at"] or now_dt().date().isoformat()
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


TG_EMOJI_RE = re.compile(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', re.S)


def without_custom_emoji(text, markup):
    """Тот же текст и кнопки, но без своих эмодзи (если Telegram их не принял)."""
    text = TG_EMOJI_RE.sub(r"\1", text)
    if markup is not None:
        rows = [[b.model_copy(update={"icon_custom_emoji_id": None}) for b in row]
                for row in markup.inline_keyboard]
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
    return text, markup


def has_custom_emoji(text, markup):
    if "<tg-emoji" in text:
        return True
    return bool(markup) and any(b.icon_custom_emoji_id for row in markup.inline_keyboard for b in row)


async def _send(message, text, markup, edit):
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                raise
        return message
    return await message.answer(text, reply_markup=markup)


async def show(message, text, markup, edit):
    """edit=True: заменить текст у сообщения бота, иначе отправить новое.
    Возвращает сообщение, в котором теперь этот текст."""
    try:
        return await _send(message, text, markup, edit)
    except TelegramBadRequest:
        if not has_custom_emoji(text, markup):
            raise
        logging.warning("Свои эмодзи не приняты Telegram (нужен Premium у владельца бота), показываю без них")
        text, markup = without_custom_emoji(text, markup)
        return await _send(message, text, markup, edit)


async def remove_keyboard(bot, chat_id, message_id):
    if not message_id:
        return
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
    except TelegramBadRequest:
        pass


# ---------------------------------------------------------------------------
# ЭКРАНЫ (меню)
# ---------------------------------------------------------------------------
PARTS_TEXT = "🧩 <b>Комплектующие</b>\n\nВыбери категорию:"


def home_text():
    """Главный экран: капитал, наличка и остальное видны сразу. /capital в тексте нажимается."""
    cap = capital()
    if cap is None:
        a = assets()
        cash = "💰 Деньги на руках ещё не введены · /capital"
        goods = a["stock"] + a["builds"]
    else:
        cash = (f"💰 Капитал: <b>{money_text(cap['total'])}</b> · /capital\n"
                f"💵 Наличка: <b>{money_text(cap['cash'])}</b>")
        if cap["owed"]:
            cash += f"\n💳 Мне должны: <b>{money_text(cap['owed'])}</b>"
        goods = cap["stock"] + cap["builds"]
    return (f"🖥 <b>Склад комплектующих</b>  <i>v{VERSION}</i>\n\n{cash}\n"
            f"📦 В деталях и сборках: <b>{money_text(goods)}</b>\n\n"
            "<i>Напиши название детали или имя клиента, чтобы найти, или «такси 20», чтобы записать расход.</i>")


def main_menu():
    cap = capital()
    return kb(([[btn("🚪 Выйти из теста", "testoff")]] if TEST_DB.get() else []) + [
        [btn("💰 Капитал" + (f": {money_text(cap['total'])}" if cap else ""), "cap")],
        [btn(plans_title(), "rm:list:0")],
        [btn("🧩 Комплектующие", "parts")],
        [btn("🛠 Сборки", "builds")],
        [btn("👥 Клиенты", "k:list:0"), btn("🏪 Продавцы", "sl:list:0")],
        [btn("📜 История и статистика", "hist")],
        [btn("💾 Резервная копия", "bk")],
    ])


def parts_menu():
    rows = [[btn("🛒 Покупка целиком", "lot")]]
    for item in MENU:
        if item.startswith("group:"):
            key = item.split(":")[1]
            group = GROUPS[key]
            rows.append([icon_btn(key, group['title'], f"grp:{key}")])
        else:
            cat = CATEGORIES[item]
            rows.append([icon_btn(item, cat['title'], f"cat:{item}")])
    rows.append([btn("🎨 Иконки категорий", "icons")])
    rows.append([btn("⬅️ Назад", "home")])
    return kb(rows)


ICON_KEYS = ["mb", "cpu", "cooler", "ram", "storage", "ssd", "hdd", "gpu", "psu", "case", "fan", "other"]


def icon_title(key):
    return CATEGORIES[key]["title"] if key in CATEGORIES else GROUPS[key]["title"]


async def show_icons(message, edit):
    text = ("🎨 <b>Иконки категорий</b>\n\n"
            "Нажми на категорию и пришли эмодзи: обычный с клавиатуры или свой из набора "
            "(свои эмодзи видны, если у владельца бота есть Telegram Premium).")
    rows = [[icon_btn(k, icon_title(k), f"icset:{k}")] for k in ICON_KEYS]
    rows.append([btn("⬅️ Назад", "parts")])
    await show(message, text, kb(rows), edit)


def group_menu(group_key):
    group = GROUPS[group_key]
    rows = []
    for cat_key in group["items"]:
        cat = CATEGORIES[cat_key]
        rows.append([icon_btn(cat_key, cat['title'], f"cat:{cat_key}")])
    rows.append([btn("⬅️ Назад", "parts")])
    return kb(rows)


async def show_category(message, cat_key, edit):
    cat = CATEGORIES[cat_key]
    parts = list_parts(cat_key)
    groups = group_folders(parts)
    text = f"{ic(cat_key)} <b>{cat['plural']}</b>\nВ списке: {len(groups)}"
    in_builds = count_in_builds(cat_key)
    if in_builds:
        text += f"\nВ сборках: {in_builds}"
    if not parts:
        text += "\n\nПока ничего нет."
    rows = [[btn("➕ " + cat["add"], f"add:{cat_key}")]]
    for group in groups:
        if len(group) == 1:
            rows.append([btn(part_label(group[0]), f"view:{group[0]['id']}")])
        else:
            rows.append([btn(folder_label(group), f"fold:{group[0]['id']}")])
    rows.append([btn("⬅️ Назад", back_target(cat_key))])
    await show(message, text, kb(rows), edit)


async def show_card(message, part_id, edit):
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await show(message, "Эта деталь не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К категориям", "parts")]]), edit)
        return
    if part["sold_price"] is not None:  # проданная деталь: только просмотр
        cost = part_price(part) or 0
        text = render_card(part) + "\n\n" + "\n".join(
            sale_lines(cost, part["sold_price"], part["sold_at"])
            + speed_lines(cost, part["sold_price"], part_days(part)))
        if part_price(part) is None:
            text += "\n<i>Цена закупки не была указана, считается 0</i>"
        sale = get_sale(f"p:{part_id}")
        text += "\n" + "\n".join([buyer_line(part["client_id"])] + sale_extra_lines(sale))
        markup = kb(buyer_rows(f"p:{part_id}", part["client_id"]) + sale_extra_rows(sale) + [
            [seller_btn("p", part_id, part["seller_id"])],
            [btn("↩️ Отменить продажу", f"unsell:{part_id}")],
            [btn("🗑 Удалить из истории", f"hdel:{part_id}")],
            [btn("⬅️ К истории", "hp")],
        ])
        await show(message, text, markup, edit)
        return
    if part["build_id"]:
        build = get_build(part["build_id"])
        name = esc(build["name"]) if build else "?"
        sold_build = bool(build and build["status"] == "sold")
        text = render_card(part) + f"\n\n📦 В сборке: <b>{name}</b>"
        if sold_build:
            text += "\nСборка продана, менять её нельзя."
            rows = [[btn("⬅️ К сборке", f"bld:{part['build_id']}")]]
        else:
            text += "\nПока деталь в сборке, менять её нельзя."
            rows = [
                [seller_btn("p", part_id, part["seller_id"])],
                [btn("↩️ Убрать из сборки", f"unbuild:{part_id}")],
                [btn("⬅️ К сборке", f"bld:{part['build_id']}")],
            ]
        await show(message, text, kb(rows), edit)
        return
    rows = []
    if part["cat"] in BUILD_ORDER:  # «Прочее» в сборки не идёт
        rows.append([btn("🛠 Начать сборку с этой детали", f"build:{part_id}")])
    rows.append([btn("✏️ Изменить", f"edit:{part_id}"), btn("📅 Дата поступления", f"adate:{part_id}")])
    rows.append([seller_btn("p", part_id, part["seller_id"])])
    if part_count(part) > 1:
        rows.append([btn("💵 Продать", f"sell:{part_id}"), btn("✂️ Отделить", f"split:{part_id}")])
        rows.append([btn("🔀 Штуки отличаются", f"diff:{part_id}")])
        rows.append([btn("🗑 Удалить", f"del:{part_id}")])
    else:
        rows.append([btn("💵 Продать", f"sell:{part_id}"), btn("🗑 Удалить", f"del:{part_id}")])
    if len(folder_parts(part)) > 1:
        rows.append([btn("⬅️ К папке", f"fold:{part_id}")])
    else:
        rows.append([btn("⬅️ К списку", f"cat:{part['cat']}")])
    text = render_card(part)
    days = part_days(part)
    if days is not None:
        text += f"\n{'🐌' if days >= stale_days() else '⏱'} На складе: {days} дн."
    hint = price_hint(part_price(part), part_count(part))
    if hint:
        text += "\n\n" + hint
    await show(message, text, kb(rows), edit)


# ---------------------------------------------------------------------------
# СБОРКИ
# ---------------------------------------------------------------------------
def build_warnings(parts):
    """Мягкие предупреждения о совместимости. Не запрещают, только подсказывают."""
    by = defaultdict(list)
    for p in parts:
        by[p["cat"]].append(p)
    warns = []
    mb = by["mb"][0] if by["mb"] else None
    cpu = by["cpu"][0] if by["cpu"] else None
    if mb and cpu:
        s_mb, s_cpu = mb["data"].get("socket"), cpu["data"].get("socket")
        if s_mb and s_cpu and s_mb != s_cpu:
            warns.append(f"Сокет процессора ({esc(s_cpu)}) не совпадает с платой ({esc(s_mb)})")
    if mb:
        mb_type = mb["data"].get("ram_type")
        slots = mb["data"].get("ram_slots")
        sticks = 0
        for r in by["ram"]:
            r_type = r["data"].get("ram_type")
            if mb_type and r_type and r_type != mb_type:
                text = f"Тип памяти {esc(r_type)} не совпадает с платой ({esc(mb_type)})"
                if text not in warns:
                    warns.append(text)
            sticks += r["data"].get("count") or 0
        if slots and sticks > slots:
            warns.append(f"Планок памяти {sticks}, а слотов на плате {slots}")
        m2, nvme = m2_slot_info(parts)
        if m2 is not None and nvme > m2:
            warns.append(f"NVMe-накопителей {nvme}, а слотов M.2 на плате {m2}")
    return warns


def ram_slot_info(parts):
    """(слотов на плате или None, занято планок)."""
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    slots = mb["data"].get("ram_slots") if mb else None
    used = sum(int(p["data"].get("count") or 1) for p in parts if p["cat"] == "ram")
    return (int(slots) if isinstance(slots, (int, float)) else None), used


def is_nvme(part):
    return part["cat"] == "ssd" and str(part["data"].get("interface", "")).strip().lower() == "nvme"


def m2_slot_info(parts):
    """(слотов M.2 на плате или None, сколько NVMe уже стоит)."""
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    slots = mb["data"].get("m2") if mb else None
    used = sum(part_count(p) for p in parts if is_nvme(p))
    return (int(slots) if isinstance(slots, (int, float)) else None), used


def _differ(a, b):
    """Оба значения указаны и не совпадают (без учёта регистра и пробелов)."""
    if a in (None, "") or b in (None, ""):
        return False
    return str(a).strip().lower() != str(b).strip().lower()


def incompatibility(part, parts):
    """Почему деталь не подходит к сборке (текст) или None, если подходит.
    Зависимости только у платы: с процессором (сокет), с памятью (тип DDR, число планок)
    и с NVMe-накопителями (слоты M.2). Всё остальное подходит к чему угодно."""
    d = part["data"]
    if part["cat"] == "mb":
        for p in parts:
            pd = p["data"]
            if p["cat"] == "cpu" and _differ(d.get("socket"), pd.get("socket")):
                return f"Сокет платы {d.get('socket')} не подходит к процессору {pd.get('socket')}"
            if p["cat"] == "ram" and _differ(d.get("ram_type"), pd.get("ram_type")):
                return f"Плата под {d.get('ram_type')}, а в сборке память {pd.get('ram_type')}"
        _, sticks = ram_slot_info(parts)
        slots = d.get("ram_slots")
        if isinstance(slots, (int, float)) and sticks > slots:
            return f"В сборке {sticks} планок памяти, а у платы слотов {int(slots)}"
        m2 = d.get("m2")
        _, nvme = m2_slot_info(parts)
        if isinstance(m2, (int, float)) and nvme > m2:
            return f"В сборке NVMe-накопителей {nvme}, а у платы слотов M.2 {int(m2)}"
        return None
    mb = next((p for p in parts if p["cat"] == "mb"), None)
    if mb is None:
        return None
    md = mb["data"]
    if part["cat"] == "cpu" and _differ(d.get("socket"), md.get("socket")):
        return f"Сокет процессора {d.get('socket')}, а у платы {md.get('socket')}"
    if part["cat"] == "ram" and _differ(d.get("ram_type"), md.get("ram_type")):
        return f"Память {d.get('ram_type')}, а плата под {md.get('ram_type')}"
    return None


def max_take(part, parts):
    """(сколько штук этой позиции можно положить в сборку, причина если 0)."""
    count = part_count(part)
    if part["cat"] in SINGLE_SLOTS:
        return 1, None
    if part["cat"] == "ram":
        slots, used = ram_slot_info(parts)
        if slots:
            if used >= slots:
                return 0, f"Свободных слотов памяти нет: занято {used} из {slots}"
            return min(count, slots - used), None
    if is_nvme(part):
        slots, used = m2_slot_info(parts)
        if slots is not None:
            if used >= slots:
                return 0, f"Свободных слотов M.2 нет: занято {used} из {slots}"
            return min(count, slots - used), None
    return count, None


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


async def show_builds(message, edit):
    builds = list_builds()
    text = f"🛠 <b>Сборки</b>\nВсего: {len(builds)}"
    if not builds:
        text += "\n\nПока нет ни одной сборки."
    rows = [[btn("➕ Новая сборка", "bnew")]]
    for b in builds:
        total = build_costs(b["id"])["total"]
        rows.append([btn(f"🛠 {b['name']} · {money_text(total)}", f"bld:{b['id']}")])
    overhead = get_setting_number("overhead", 0.0)
    rows.append([btn(f"⚙️ Авто-расходы на сборку: {money_text(overhead)}", "bover")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, text, kb(rows), edit)


async def show_build(message, build_id, edit):
    build = get_build(build_id)
    if build is None:
        await show(message, "Сборка не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К сборкам", "builds")]]), edit)
        return
    parts = build_parts(build_id)
    sold = build["status"] == "sold"
    lines = [f"🛠 <b>{esc(build['name'])}</b>"]
    if sold:
        lines.append("💵 Продана")
    lines.append("")
    if not parts:
        lines.append("В сборке пока нет деталей.")
    by = defaultdict(list)
    for p in parts:
        by[p["cat"]].append(p)

    no_price = 0
    for cat_key in BUILD_ORDER:
        cat = CATEGORIES[cat_key]
        for p in by[cat_key]:
            price = part_price(p)
            if price is None:
                no_price += 1
                price_text = "цена не указана"
            else:
                price_text = money_text(price)
            lines.append(f"{ic(cat_key)} {esc(title_in_build(p))} — {price_text}")

    if by["ram"]:  # сколько памяти уже набрано и сколько слотов занято
        gb = sum(int(p["data"].get("count") or 1) * (p["data"].get("size") or 0) for p in by["ram"])
        slots, used = ram_slot_info(parts)
        gb_text = int(gb) if gb == int(gb) else gb
        slot_text = f"{used} из {slots}" if slots else f"{used}"
        lines.append(f"🧮 <b>Память: {gb_text} ГБ</b> · слотов занято {slot_text}")

    if not sold and parts:  # только для справки: продать можно и неполную сборку
        missing = []
        for cat_key in ("mb", "cpu", "cooler", "ram", "storage", "gpu", "psu", "case"):
            if cat_key == "storage":
                if not by["ssd"] and not by["hdd"]:
                    missing.append("накопитель")
            elif not by[cat_key]:
                missing.append(short_title(cat_key).lower())
        if missing:
            lines.append(f"<i>Нет в сборке: {', '.join(missing)}</i>")

    costs = build_costs(build_id, parts)
    if sold:
        total = build["cost"] if build["cost"] is not None else costs["total"]
        overhead = round(max(0.0, total - costs["parts"] - costs["expenses"]), 2)
    else:
        total, overhead = costs["total"], costs["overhead"]
    if costs["expenses"] > 0 or overhead > 0:
        lines.append("")
        if costs["expenses"] > 0:
            lines.append(f"💸 Прочие расходы — {money_text(costs['expenses'])}")
        if overhead > 0:
            lines.append(f"🧴 Авто-расходы (термопаста, хомуты и т.п.) — {money_text(overhead)}")

    lines.append("")
    if sold:
        lines += sale_lines(total, build["sold_price"] or 0, build["sold_at"])
        lines += speed_lines(total, build["sold_price"] or 0, build_days(build, parts), average=True)
        sale = get_sale(f"b:{build_id}")
        lines += [buyer_line(build["client_id"])] + sale_extra_lines(sale)
    else:
        lines.append(f"💰 <b>Себестоимость: {money_text(total)}</b>")
        if price_hint(total):
            lines.append(price_hint(total))
    if no_price:
        lines.append(f"<i>У деталей без цены ({no_price} шт.) считается 0</i>")
    if not sold:
        for warn in build_warnings(parts):
            lines.append(f"⚠️ {warn}")

    rows = []
    for p in parts:
        cat = CATEGORIES[p["cat"]]
        rows.append([icon_btn(p["cat"], title_in_build(p), f"view:{p['id']}")])
    if sold:
        rows += buyer_rows(f"b:{build_id}", build["client_id"]) + sale_extra_rows(sale)
        rows.append([btn("↩️ Отменить продажу", f"bunsell:{build_id}")])
        rows.append([btn("🗑 Удалить из истории", f"bhdel:{build_id}")])
        rows.append([btn("⬅️ К истории сборок", "hb")])
        await show(message, "\n".join(lines), kb(rows), edit)
        return
    add_buttons = []
    for cat_key in BUILD_ORDER:
        if cat_key in SINGLE_SLOTS and by[cat_key]:
            continue
        add_buttons.append(btn(f"➕ {short_title(cat_key)}", f"bpick:{build_id}:{cat_key}"))
    rows += chunk(add_buttons, 2)
    rows.append([btn("💸 Прочие расходы", f"bexp:{build_id}")])
    rows.append([btn("✏️ Название сборки", f"bname:{build_id}")])
    if parts:
        rows.append([btn("💵 Продать сборку", f"bsell:{build_id}")])
    rows.append([btn("🧩 Разобрать сборку" if parts else "🗑 Удалить сборку", f"bdel:{build_id}")])
    rows.append([btn("⬅️ К сборкам", "builds")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_expenses(message, build_id, edit):
    build = get_build(build_id)
    if build is None:
        await show(message, "Сборка не найдена.", kb([[btn("⬅️ К сборкам", "builds")]]), edit)
        return
    items = list_expenses(build_id)
    total = sum(e["amount"] for e in items)
    text = f"💸 <b>Прочие расходы</b> · {esc(build['name'])}\nВсего: {money_text(total)}"
    if not items:
        text += "\n\nПока ничего не добавлено."
    text += "\n\n<i>Сумма прибавляется к себестоимости сборки.</i>"
    rows = [[btn(f"{e['label']} — {money_text(e['amount'])}", f"bexpitem:{e['id']}")] for e in items]
    for i, label in enumerate(EXPENSE_PRESETS):
        rows.append([btn(f"➕ {label}", f"bexpadd:{build_id}:{i}")])
    rows.append([btn("➕ Другое (своё название)", f"bexpoth:{build_id}")])
    rows.append([btn("⬅️ К сборке", f"bld:{build_id}")])
    await show(message, text, kb(rows), edit)


async def show_new_build(message, edit):
    """Новая сборка: с какой категории начать (любая деталь, как в конструкторе)."""
    text = ("🛠 <b>Новая сборка</b>\nС какой детали начнём?\n\n"
            "<i>Дальше бот покажет только то, что подходит: плату под выбранную память и процессор, "
            "процессор и память под выбранную плату. Остальное подходит ко всему.</i>")
    buttons = []
    for cat_key in BUILD_ORDER:
        cat = CATEGORIES[cat_key]
        buttons.append(icon_btn(cat_key, f"{short_title(cat_key)} ({len(list_parts(cat_key))})",
                           f"bpick:0:{cat_key}"))
    rows = chunk(buttons, 2)
    rows.append([btn("⬅️ Назад", "builds")])
    await show(message, text, kb(rows), edit)


async def show_pick(message, cat_key, build_id=0):
    """Список свободных деталей категории, подходящих к сборке. build_id=0: новая сборка."""
    cat = CATEGORIES[cat_key]
    free = list_parts(cat_key)
    if not build_id:
        parts = []
        text = f"🛠 <b>Новая сборка · {cat['plural']}</b>\nВыбери деталь, с неё начнётся сборка:"
        prefix, back = "bsel:0:", "bnew"
    else:
        build = get_build(build_id)
        parts = build_parts(build_id)
        text = f"{ic(cat_key)} <b>{cat['plural']}</b>\nВыбери деталь в сборку «{esc(build['name'])}»:"
        prefix, back = f"bsel:{build_id}:", f"bld:{build_id}"
        if cat_key == "ram":
            slots, used = ram_slot_info(parts)
            if slots:
                text += f"\n<i>Слотов памяти занято {used} из {slots}</i>"
        if cat_key == "ssd":
            slots, used = m2_slot_info(parts)
            if slots is not None:
                text += f"\n<i>Слотов M.2 для NVMe занято {used} из {slots}</i>"
    fit = [p for p in free if incompatibility(p, parts) is None]
    hidden = len(free) - len(fit)
    if hidden:
        text += f"\n<i>Не подходят к этой сборке и скрыты: {hidden}</i>"
    if not free:
        text += "\n\nСвободных деталей этой категории нет. Добавь их в разделе комплектующих."
    elif not fit:
        text += "\n\nПодходящих деталей нет."
    rows = []
    for group in group_folders(fit):
        if len(group) == 1:
            rows.append([btn(part_label(group[0], with_price=True), f"{prefix}{group[0]['id']}")])
        else:
            rows.append([btn(folder_label(group), f"bfold:{build_id}:{group[0]['id']}")])
    rows.append([btn("⬅️ Назад", back)])
    await show(message, text, kb(rows), True)


async def show_folder(message, part_id, build_id=None, edit=True):
    """Папка: все записи одной модели. build_id=None — со склада, иначе выбор в сборку
    (0 — новая сборка); в сборку показываются только подходящие записи."""
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await show(message, "Эта деталь не найдена (возможно, уже удалена).",
                   kb([[btn("⬅️ К категориям", "parts")]]), edit)
        return
    cat_key = part["cat"]
    if build_id is None:
        group = folder_parts(part)
        prefix, back = "view:", f"cat:{cat_key}"
        ask_text = "Выбери строку:"
    else:
        parts = build_parts(build_id) if build_id else []
        group = [p for p in folder_parts(part) if incompatibility(p, parts) is None]
        prefix, back = f"bsel:{build_id}:", f"bpick:{build_id}:{cat_key}"
        ask_text = "Выбери строку для сборки:"
    name = esc(str(part["data"].get("name", "—")))
    if not group:
        await show(message, f"📂 <b>{name}</b>\n\nСвободных штук этой модели не осталось.",
                   kb([[btn("⬅️ Назад", back)]]), edit)
        return
    total = sum(part_count(p) for p in group)
    text = (f"📂 <b>{name}</b>\n<i>{CATEGORIES[cat_key]['plural']}</i>\n"
            f"Всего: {total} шт., строк: {len(group)}\n\n{ask_text}\n"
            "<i>В строке видно только то, чем штуки отличаются, и цену строки.</i>")
    rows = [[btn(diff_label(p, group), f"{prefix}{p['id']}")] for p in group]
    rows.append([btn("⬅️ Назад", back)])
    await show(message, text, kb(rows), edit)


async def show_quantity(message, build_id, part, limit):
    """Сколько штук из записи (комплекта) взять в сборку. build_id=0: новая сборка."""
    count = part_count(part)
    cat = part["cat"]
    note = f"\nМожно взять: до {limit} шт." if limit < count else ""
    where = f"в сборку «{esc(get_build(build_id)['name'])}»" if build_id else "в новую сборку"
    text = (f"{ic(cat)} <b>{esc(str(part['data'].get('name', '—')))}</b>\n"
            f"На складе: {count} шт.{note}\n\n"
            f"Сколько взять {where}?\n"
            "<i>Остальное останется на складе.</i>")
    buttons = [btn(str(n), f"bqty:{build_id}:{part['id']}:{n}") for n in range(1, min(limit, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"bpick:{build_id}:{cat}")])
    await show(message, text, kb(rows), True)


# ---------------------------------------------------------------------------
# ИСТОРИЯ ПРОДАЖ
# ---------------------------------------------------------------------------
HISTORY_LIMIT = 30  # сколько последних продаж показывать кнопками


def history_menu():
    return kb([
        [btn("🧩 История комплектующих", "hp")],
        [btn("🛠 История сборок", "hb")],
        [btn("🛒 Покупки целиком", "lots")],
        [btn("📊 Статистика", "st")],
    ] + ([[btn("↩️ Отменённые продажи", "hc:0")]] if list_cancels() else []) + [
        [btn("⬅️ Назад", "home")],
    ])


def history_summary(items):
    """items: список (себестоимость, цена продажи)."""
    cost = sum(c for c, _ in items)
    revenue = sum(s for _, s in items)
    return [
        f"Продано: {len(items)}",
        f"Себестоимость: {money_text(cost)}",
        f"Выручка: {money_text(revenue)}",
        f"Прибыль: <b>{profit_text(revenue - cost)}</b>",
        margin_text(cost, revenue),
    ]


def history_label(name, cost, sold_price):
    margin = f" · {pct((sold_price - cost) / sold_price * 100)}" if sold_price > 0 else ""
    return f"{name} · {money_text(cost)} → {money_text(sold_price)} ({profit_text(sold_price - cost)}{margin})"


async def show_history_parts(message, edit):
    parts = list_sold_parts()
    items = [(part_price(p) or 0, p["sold_price"]) for p in parts]
    text = "🧩 <b>История комплектующих</b>\n\n" + "\n".join(history_summary(items))
    text += "\n\n<i>Кнопка: название · себестоимость → цена продажи (прибыль · маржа)</i>"
    if not parts:
        text = "🧩 <b>История комплектующих</b>\n\nПока ничего не продано."
    elif len(parts) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(parts)}. В итогах учтены все.</i>"
    rows = []
    for p in parts[:HISTORY_LIMIT]:
        cat = CATEGORIES.get(p["cat"], {"icon": "•"})
        label = history_label(title_in_build(p), part_price(p) or 0, p["sold_price"])
        rows.append([icon_btn(p["cat"], label, f"view:{p['id']}") if p["cat"] in CATEGORIES
                     else btn(label, f"view:{p['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, text, kb(rows), edit)


async def show_history_builds(message, edit):
    builds = list_sold_builds()
    items = [((b["cost"] or 0), (b["sold_price"] or 0)) for b in builds]
    text = "🛠 <b>История сборок</b>\n\n" + "\n".join(history_summary(items))
    text += "\n\n<i>Кнопка: название · себестоимость → цена продажи (прибыль · маржа)</i>"
    if not builds:
        text = "🛠 <b>История сборок</b>\n\nПока ни одна сборка не продана."
    elif len(builds) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(builds)}. В итогах учтены все.</i>"
    rows = []
    for b in builds[:HISTORY_LIMIT]:
        label = history_label(b["name"], b["cost"] or 0, b["sold_price"] or 0)
        rows.append([btn(label, f"bld:{b['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, text, kb(rows), edit)


# ---------------------------------------------------------------------------
# ПОШАГОВЫЙ ВВОД (FSM). Одно и то же состояние используется и для добавления,
# и для изменения одного поля. Вся «память» диалога лежит в state.get_data():
#   cat, idx (какое поле сейчас), values (уже введённое), single (меняем одно поле?),
#   part_id, other (ввод своего варианта), prompt_id (id сообщения с вопросом)
# ---------------------------------------------------------------------------
class Form(StatesGroup):
    waiting = State()


class BuildName(StatesGroup):
    waiting = State()


class Sale(StatesGroup):
    waiting = State()


class ExpenseForm(StatesGroup):
    waiting = State()


class OverheadForm(StatesGroup):
    waiting = State()


class DateForm(StatesGroup):
    waiting = State()


class IconForm(StatesGroup):
    waiting = State()


class DiffPrice(StatesGroup):
    waiting = State()


class MoneyForm(StatesGroup):
    waiting = State()


class LotForm(StatesGroup):
    price = State()
    day = State()
    fix = State()


SALE_FIELD = field("sale", "Цена продажи", "number", minimum=0)
EXPENSE_FIELD = field("expense", "Сумма", "number")          # строго больше нуля
OVERHEAD_FIELD = field("overhead", "Авто-расходы", "number", minimum=0)
LOT_PRICE_FIELD = field("lot_price", "Цена покупки", "number")   # строго больше нуля
LOT_FIX_FIELD = field("lot_fix", "Цена детали", "number", minimum=0)


def multi_choices(fld, values, selected):
    """Кнопки поля с галочками: готовые варианты + свои, введённые через «Другое»."""
    base = list(fld_options(fld, values))
    return base + [x for x in selected if x not in base]


def multi_value(fld, values, selected):
    """Выбранное в постоянном порядке (как в списке вариантов): так одинаковые детали
    с одним и тем же набором разъёмов считаются одинаковыми. Пусто -> None."""
    ordered = [x for x in multi_choices(fld, values, selected) if x in selected]
    return ordered or None


async def ask(message, state, edit):
    """Задаёт вопрос про текущее поле."""
    data = await state.get_data()
    cat = CATEGORIES[data["cat"]]
    fld = cat["fields"][data["idx"]]
    key = fld["key"]
    single = data.get("single", False)
    other = data.get("other", False)

    mode = data.get("mode")
    if mode == "diff":
        head = (f"🔀 <b>Штуки отличаются:</b> {fld['label']}\n"
                f"Для {data['diff_take']} шт. из {data['diff_count']}")
        current = data["values"].get(key)
        head += f"\nУ остальных: {fmt(fld, current, data['values'])}"
    elif single:
        head = f"✏️ <b>Изменение:</b> {fld['label']}"
        current = data["values"].get(key)
        if current not in (None, ""):
            head += f"\nСейчас: {fmt(fld, current, data['values'])}"
    elif mode == "lot":  # в покупке целиком цену у детали не спрашиваем
        steps = [f for f in cat["fields"] if f["key"] != "price"]
        step = sum(1 for f in cat["fields"][:data["idx"] + 1] if f["key"] != "price")
        head = f"🛒 <b>Покупка целиком</b> · {ic(data['cat'])} {cat['title']}\nШаг {step} из {len(steps)}"
    else:
        head = f"{ic(data['cat'])} <b>{cat['add']}</b>\nШаг {data['idx'] + 1} из {len(cat['fields'])}"

    rows = []
    if fld["kind"] == "multi" and not other:
        selected = data.get("multi_sel") or []
        body = f"Отметь всё подходящее: <b>{fld['label']}</b>\nПотом нажми «✔️ Готово»."
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if selected:
            body += f"\n\nВыбрано: <b>{esc(' + '.join(multi_value(fld, data['values'], selected)))}</b>"
        buttons = [btn(("✅ " if option in selected else "▫️ ") + option, f"mopt:{key}:{i}")
                   for i, option in enumerate(multi_choices(fld, data["values"], selected))]
        rows += chunk(buttons, 2)
        if fld["allow_other"]:
            rows.append([btn("✏️ Другое", f"opt:{key}:other")])
        rows.append([btn("✔️ Готово", f"mdone:{key}")])
        if fld["optional"]:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    elif fld["kind"] == "choice" and not other:
        body = f"Выбери: <b>{fld['label']}</b>"
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if fld["hint_fn"]:
            extra = fld["hint_fn"](data["values"])
            if extra:
                body += f"\n<i>{esc(extra)}</i>"
        buttons = []
        unit = unit_of(fld, data["values"])
        for i, option in enumerate(fld_options(fld, data["values"])):
            label = option + (" " + unit if unit else "")
            # В кнопке зашито и имя поля: так старая кнопка не попадёт в чужое поле
            buttons.append(btn(label, f"opt:{key}:{i}"))
        rows += chunk(buttons, 3)
        if fld["allow_other"]:
            rows.append([btn("✏️ Другое", f"opt:{key}:other")])
        if fld["optional"]:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    else:
        body = f"Введи: <b>{fld['label']}</b>"
        if other:
            body = f"Введи свой вариант: <b>{fld['label']}</b>"
        unit = unit_of(fld, data["values"])
        if fld["kind"] in ("number", "int") or (fld["kind"] == "choice" and fld["numeric"]):
            body += f" (числом{', ' + unit if unit else ''})"
        if fld["hint"]:
            body += f"\n<i>{esc(fld['hint'])}</i>"
        if fld["hint_fn"]:
            extra = fld["hint_fn"](data["values"])
            if extra:
                body += f"\n<i>{esc(extra)}</i>"
        if fld["optional"] and not other:
            rows.append([btn("🧹 Очистить" if single else "⏭ Пропустить", f"skip:{key}")])
    rows.append([btn("❌ Отмена", "cancel")])

    text = head + "\n\n" + body
    sent = await show(message, text, kb(rows), edit)
    await state.update_data(prompt_id=sent.message_id)


def persist_single(chat_id, data, cat_key, values):
    """Сохраняет изменённое поле: в деталь на складе или в деталь недописанной покупки."""
    if data.get("mode") == "lotedit":
        draft = load_draft(chat_id)
        if draft and 0 <= data["lot_idx"] < len(draft["items"]):
            draft["items"][data["lot_idx"]]["data"] = apply_defaults(cat_key, values)
            save_draft(chat_id, draft)
    else:
        update_part(data["part_id"], apply_defaults(cat_key, values))


async def accept_value(message, state, value, via_callback):
    """Запоминает ответ и переходит к следующему полю или сохраняет всё."""
    data = await state.get_data()
    cat_key = data["cat"]
    fields = CATEGORIES[cat_key]["fields"]
    values = dict(data["values"])
    fld = fields[data["idx"]]
    key = fld["key"]

    if value is None:
        values.pop(key, None)
    else:
        values[key] = value

    mode = data.get("mode")
    if mode == "diff":
        if value == data["values"].get(key):
            await message.answer("Такое значение уже у всей партии. Выбери или введи другое.")
            await ask(message, state, edit=False)
            return
        await state.set_state(DiffPrice.waiting)
        await state.update_data(diff_value=value)
        await show_diff_price(message, state, edit=via_callback)
        return

    if data.get("single"):
        # Если изменили поле, от которого зависят другие (ядра -> потоки, подсветка -> её тип),
        # зависимое поле убираем (если оно больше не нужно) или спрашиваем заново
        for dep_key in fld["then"]:
            dep = get_field(cat_key, dep_key)
            if not field_active(dep, values):
                values.pop(dep_key, None)
                continue
            current = values.get(dep_key)
            broken = current is not None and dep["check"] and dep["check"](current, values)
            if broken or (dep["reask"] and value is not None):
                values.pop(dep_key, None)
                persist_single(message.chat.id, data, cat_key, values)
                dep_idx = [f["key"] for f in fields].index(dep_key)
                await state.update_data(values=values, idx=dep_idx, other=False)
                await ask(message, state, edit=via_callback)
                return
        persist_single(message.chat.id, data, cat_key, values)
        await state.clear()
        if mode == "lotedit":
            await show_lot_item(message, message.chat.id, data["lot_idx"], edit=via_callback)
        else:
            await show_card(message, data["part_id"], edit=via_callback)
        return

    next_idx = data["idx"] + 1
    while next_idx < len(fields) and (not field_active(fields[next_idx], values)
                                      or (mode == "lot" and fields[next_idx]["key"] == "price")):
        values.pop(fields[next_idx]["key"], None)  # вопрос не нужен (например, нет подсветки)
        next_idx += 1
    if next_idx >= len(fields):
        if mode == "lot":
            item = apply_defaults(cat_key, values)
            draft = load_draft(message.chat.id)
            await state.clear()
            if draft is None:
                await message.answer("Покупка уже сохранена или удалена. Открой «🛒 Покупка целиком» заново.")
                return
            draft["items"].append({"cat": cat_key, "data": item, "fixed": None})
            save_draft(message.chat.id, draft)
            await show_lot_added(message, draft, item, edit=via_callback)
            return
        part_id = add_part(cat_key, apply_defaults(cat_key, values))
        await state.clear()
        await show_card(message, part_id, edit=via_callback)
        return

    await state.update_data(values=values, idx=next_idx, other=False,
                            multi_sel=list(values.get(fields[next_idx]["key"]) or [])
                            if fields[next_idx]["kind"] == "multi" else [])
    await ask(message, state, edit=via_callback)


# ---------------------------------------------------------------------------
# ЗАЩИТА ОТ ГОНКИ: действия одного пользователя обрабатываются строго по очереди,
# даже если нажать две кнопки подряд очень быстро.
# ---------------------------------------------------------------------------
class OneAtATime(BaseMiddleware):
    def __init__(self):
        self.locks = defaultdict(asyncio.Lock)

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)
        async with self.locks[user.id]:
            return await handler(event, data)


# ---------------------------------------------------------------------------
# ОБРАБОТЧИКИ
# ---------------------------------------------------------------------------
dp = Dispatcher()
dp.update.outer_middleware(OneAtATime())


# --- тестовый режим (с 0.9.1) ------------------------------------------------
# /test делает копию базы, и весь чат работает с ней, пока из режима не выйдут. При выходе копия удаляется.
# Режим включён, пока есть файл копии, поэтому он переживает перезапуск бота.
TEST_MARK = "T~"  # начало callback_data у кнопок из тестового режима: в обычном они не сработают
TEST_HEADER = "🧪 <b>ТЕСТ</b> · <i>основная база не меняется</i>\n\n"


def test_db_path(chat_id):
    return DATA_DIR / f"test_mode_{chat_id}.db"


def start_test(chat_id):
    """Копирует основную базу. Файл появляется под своим именем только целиком."""
    path = test_db_path(chat_id)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
    tmp.replace(path)
    return path


def drop_test(chat_id):
    path = test_db_path(chat_id)
    for name in (path, Path(f"{path}-journal"), path.with_suffix(".tmp")):
        name.unlink(missing_ok=True)
    for key in [k for k in _ICON_CACHE if k[0] == path]:
        del _ICON_CACHE[key]


def upgrade_test_copies():
    """После обновления бота: добавляет в оставшиеся тестовые копии новые таблицы и колонки."""
    for path in DATA_DIR.glob("test_mode_*.db"):
        token = TEST_DB.set(path)
        try:
            init_db()
        except sqlite3.DatabaseError:
            logging.exception("Тестовая копия %s испорчена, удаляю", path.name)
            path.unlink(missing_ok=True)
        finally:
            TEST_DB.reset(token)


class TestModeMiddleware(BaseMiddleware):
    """Выбирает базу для каждого сообщения и кнопки: тестовую копию чата или основную."""
    async def __call__(self, handler, event, data):
        chat = data.get("event_chat")
        path = test_db_path(chat.id) if chat else None
        token = TEST_DB.set(path if path and path.exists() else None)
        try:
            return await handler(event, data)
        finally:
            TEST_DB.reset(token)


class TestButtonsMiddleware(BaseMiddleware):
    """Кнопки из теста не работают на основной базе, а обычные — в тесте: номера деталей там разные."""
    async def __call__(self, handler, event, data):
        marked, testing = (event.data or "").startswith(TEST_MARK), TEST_DB.get() is not None
        if marked and not testing:
            await event.answer("Эта кнопка из тестового режима, он уже закончен. Нажми «📋 Меню» внизу",
                               show_alert=True)
            return None
        if testing and not marked:
            await event.answer("Эта кнопка из обычного режима, а сейчас включён тест. "
                               "Нажми «📋 Меню» внизу или выйди: /test", show_alert=True)
            return None
        if marked:
            event = event.model_copy(update={"data": event.data[len(TEST_MARK):]})
        return await handler(event, data)


class TestLabelMiddleware(BaseRequestMiddleware):
    """В тесте добавляет к каждому сообщению бота заголовок «ТЕСТ» и помечает кнопки."""
    async def __call__(self, make_request, bot, method):
        if TEST_DB.get() is not None:
            changes = {}
            if isinstance(method, (SendMessage, EditMessageText)) and method.text:
                changes["text"] = TEST_HEADER + method.text
            markup = getattr(method, "reply_markup", None)
            if isinstance(markup, InlineKeyboardMarkup):
                changes["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
                    [b.model_copy(update={"callback_data": TEST_MARK + b.callback_data}) if b.callback_data else b
                     for b in row] for row in markup.inline_keyboard])
            if changes:
                method = method.model_copy(update=changes)
        return await make_request(bot, method)


dp.update.outer_middleware(TestModeMiddleware())
dp.callback_query.outer_middleware(TestButtonsMiddleware())

if ALLOWED_IDS:
    dp.message.filter(F.from_user.id.in_(ALLOWED_IDS))
    dp.callback_query.filter(F.from_user.id.in_(ALLOWED_IDS))


# --- навигация -------------------------------------------------------------
MENU_BUTTON = "📋 Меню"
# Постоянная кнопка внизу экрана (вместо клавиатуры): открывает главное меню новым сообщением
REPLY_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=MENU_BUTTON)]],
                               resize_keyboard=True, is_persistent=True)
MENU_BUTTON_TEXT = f"Кнопка «{MENU_BUTTON}» внизу всегда открывает главное меню 👇"
BOT_COMMANDS = [
    BotCommand(command="menu", description="Главное меню"),
    BotCommand(command="capital", description="Капитал и деньги на руках"),
    BotCommand(command="plans", description="Планы и напоминания"),
    BotCommand(command="clients", description="Клиенты"),
    BotCommand(command="sellers", description="Продавцы: у кого куплено"),
    BotCommand(command="backup", description="Обновить копию базы"),
    BotCommand(command="test", description="Тестовый режим: включить или выйти"),
    BotCommand(command="start", description="Перезапуск и кнопка «Меню»"),
]


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(MENU_BUTTON_TEXT, reply_markup=REPLY_KB)
    await message.answer(home_text(), reply_markup=main_menu())


@dp.message(Command("menu"))
@dp.message(F.text == MENU_BUTTON)
async def cmd_menu(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await message.answer(home_text(), reply_markup=main_menu())


async def finish_test(message, state):
    await state.clear()
    drop_test(message.chat.id)
    TEST_DB.set(None)  # дальше в этом же ответе — уже основная база
    await message.answer("✅ Тестовый режим закончен. Всё, что ты в нём сделал, удалено. "
                         "Основная база осталась такой, какой была.")
    await message.answer(home_text(), reply_markup=main_menu())


@dp.message(Command("test"))
async def cmd_test(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await finish_test(message, state)
        return
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    TEST_DB.set(start_test(message.chat.id))
    await message.answer(
        "Тестовый режим включён. Это копия твоей базы: добавляй, продавай и удаляй что угодно.\n\n"
        "• Каждое сообщение теста начинается со слова ТЕСТ.\n"
        "• <b>Настоящие покупки и продажи сюда не записывай:</b> при выходе всё удалится.\n"
        "• Выйти: /test ещё раз или кнопка «🚪 Выйти из теста» в главном меню.")
    await message.answer(home_text(), reply_markup=main_menu())


@dp.callback_query(F.data == "testoff")
async def cb_test_off(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is None:
        await cb.answer("Тестовый режим уже выключен")
        return
    await cb.answer()
    await finish_test(cb.message, state)


NO_BACKUP_IN_TEST = "В тестовом режиме копии базы отключены. Сначала выйди из него: /test"


async def announce_update(bot):
    """Один раз после выхода 0.8: каждому пользователю — кнопка «Меню» и главное меню."""
    for chat_id in ALLOWED_IDS:
        key = f"menu_button:{chat_id}"
        if get_setting_text(key):
            continue
        try:
            await bot.send_message(chat_id, f"🆕 Бот обновлён до v{VERSION}.\n\n{MENU_BUTTON_TEXT}",
                                   reply_markup=REPLY_KB)
            await bot.send_message(chat_id, home_text(), reply_markup=main_menu())
            set_setting(key, VERSION)
        except Exception:
            logging.exception("Не получилось показать кнопку «Меню» в чате %s", chat_id)


@dp.callback_query(F.data == "home")
async def cb_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, home_text(), main_menu(), True)
    await cb.answer()


@dp.callback_query(F.data == "parts")
async def cb_parts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, PARTS_TEXT, parts_menu(), True)
    await cb.answer()


@dp.callback_query(F.data == "icons")
async def cb_icons(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_icons(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("icset:"))
async def cb_icon_set(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[1]
    if key not in ICON_KEYS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.set_state(IconForm.waiting)
    await state.update_data(icon_key=key, prompt_id=cb.message.message_id)
    default = CATEGORIES[key]["icon"] if key in CATEGORIES else GROUPS[key]["icon"]
    await show(
        cb.message,
        f"🎨 <b>{esc(icon_title(key))}</b>\nСейчас: {ic(key)}\n\n"
        "Пришли одним сообщением один эмодзи для этой категории.",
        kb([[btn(f"↩️ Стандартная ({default})", f"icdef:{key}")], [btn("⬅️ Назад", "icons")]]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("icdef:"))
async def cb_icon_default(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[1]
    if key not in ICON_KEYS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.clear()
    set_icon(key, None, None)
    await cb.answer("Вернул стандартную")
    await show_icons(cb.message, edit=True)


@dp.message(IconForm.waiting, F.text, ~F.text.startswith("/"))
async def on_icon(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    custom = next((e for e in (message.entities or []) if e.type == "custom_emoji"), None)
    if custom is not None:
        emoji, custom_id = custom.extract_from(message.text), custom.custom_emoji_id
    else:
        emoji, custom_id = message.text.strip(), None
        if not emoji or len(emoji) > 8 or any(ch.isalnum() for ch in emoji):
            await message.answer("Пришли только эмодзи, без букв и цифр 🙂")
            return
    set_icon(data["icon_key"], emoji, custom_id)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_icons(message, edit=False)


@dp.callback_query(F.data.startswith("grp:"))
async def cb_group(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    group_key = cb.data.split(":")[1]
    if group_key not in GROUPS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    group = GROUPS[group_key]
    await show(cb.message, f"{ic(group_key)} <b>{group['title']}</b>\n\nВыбери тип:",
               group_menu(group_key), True)
    await cb.answer()


async def part_in_build_alert(cb, part):
    """True (и сообщение), если деталь в сборке или продана и менять её нельзя."""
    if part and part["sold_price"] is not None:
        await cb.answer("Деталь продана. Сначала отмени продажу в истории.", show_alert=True)
        return True
    if part and part["build_id"]:
        await cb.answer("Деталь в сборке. Сначала убери её из сборки.", show_alert=True)
        return True
    return False


async def build_sold_alert(cb, build):
    """True (и сообщение), если сборка продана и менять её нельзя."""
    if build and build["status"] == "sold":
        await cb.answer("Сборка продана. Сначала отмени продажу в истории.", show_alert=True)
        return True
    return False


# --- сборки ----------------------------------------------------------------
@dp.callback_query(F.data == "builds")
async def cb_builds(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_builds(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data == "bnew")
async def cb_build_new(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_new_build(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("build:"))
async def cb_build_from_card(cb: CallbackQuery):
    """«Начать сборку с этой детали» из карточки: сборка 0 = новая."""
    await add_to_build(cb, 0, int(cb.data.split(":")[1]))


@dp.callback_query(F.data.startswith("bld:"))
async def cb_build_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_build(cb.message, int(cb.data.split(":")[1]), edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("bpick:"))
async def cb_build_pick(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, build_id, cat_key = cb.data.split(":")
    build_id = int(build_id)
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    if build_id:  # 0 = новая сборка, её ещё нет в базе
        build = get_build(build_id)
        if build is None:
            await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
            return
        if await build_sold_alert(cb, build):
            return
    await show_pick(cb.message, cat_key, build_id)
    await cb.answer()


async def add_to_build(cb, build_id, part_id, take=None):
    """Кладёт деталь в сборку. build_id=0: новая сборка (создаётся, только когда деталь
    действительно кладётся). take: сколько штук взять из комплекта (None: спросить)."""
    part = get_part(part_id)
    build = get_build(build_id) if build_id else None
    if part is None or part["cat"] not in CATEGORIES or (build_id and build is None):
        await cb.answer("Не найдено", show_alert=True)
        return
    if await build_sold_alert(cb, build):
        return
    if part["build_id"] or part["sold_price"] is not None:
        await cb.answer("Эта деталь уже в сборке или продана", show_alert=True)
        return
    parts = build_parts(build_id) if build_id else []
    cat = part["cat"]
    if cat not in BUILD_ORDER:
        await cb.answer(f"«{CATEGORIES[cat]['title']}» в сборки не добавляется", show_alert=True)
        return
    if cat in SINGLE_SLOTS and any(p["cat"] == cat for p in parts):
        await cb.answer(f"В сборке уже есть: {CATEGORIES[cat]['title'].lower()}", show_alert=True)
        return
    reason = incompatibility(part, parts)
    if reason:
        await cb.answer(f"Не подходит: {reason}", show_alert=True)
        return
    limit, reason = max_take(part, parts)
    if limit <= 0:
        await cb.answer(reason, show_alert=True)
        return
    count = part_count(part)
    if take is None:
        if limit > 1:
            await show_quantity(cb.message, build_id, part, limit)
            await cb.answer()
            return
        take = 1
    if not (1 <= take <= limit):
        await cb.answer(f"Можно взять не больше {limit} шт.", show_alert=True)
        return
    if take < count:
        new_id = split_part(part_id, take)
        if new_id is None:
            await cb.answer("Не получилось разделить комплект", show_alert=True)
            return
        part_id = new_id
    created = False
    if not build_id:
        build_id = create_build()
        created = True
    if not assign_part(part_id, build_id):
        if created:
            delete_build(build_id)
        await cb.answer("Не получилось добавить: деталь уже занята", show_alert=True)
        return
    merge_in_build(build_id, part_id)
    await show_build(cb.message, build_id, edit=True)
    await cb.answer("Сборка создана" if created else "Добавлено")


@dp.callback_query(F.data.startswith("bsel:"))
async def cb_build_select(cb: CallbackQuery):
    _, build_id, part_id = cb.data.split(":")
    await add_to_build(cb, int(build_id), int(part_id))


@dp.callback_query(F.data.startswith("bqty:"))
async def cb_build_quantity(cb: CallbackQuery):
    _, build_id, part_id, take = cb.data.split(":")
    await add_to_build(cb, int(build_id), int(part_id), take=int(take))


async def remove_from_build(cb, part_id):
    part = get_part(part_id)
    build_id = part["build_id"]
    if part["cat"] == "mb":
        release_motherboard(build_id, part_id)
        await cb.answer("Плата, процессор и память вернулись на склад")
        await show_pick(cb.message, "mb", build_id)  # пустой слот: выбор новой платы
        return
    release_part(part_id)
    await show_build(cb.message, build_id, edit=True)
    await cb.answer("Деталь вернулась в комплектующие")


@dp.callback_query(F.data.startswith("unbuild:"))
async def cb_unbuild(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or not part["build_id"]:
        await cb.answer("Деталь уже не в сборке", show_alert=True)
        return
    build_id = part["build_id"]
    if await build_sold_alert(cb, get_build(build_id)):
        return
    if part["cat"] == "mb":
        dependents = [p for p in build_parts(build_id) if p["cat"] in ("cpu", "ram")]
        if dependents:  # вместе с платой уйдут процессор и память: спрашиваем один раз
            names = "\n".join(f"• {esc(title_in_build(p))}" for p in dependents)
            await show(
                cb.message,
                f"Убрать материнскую плату «{esc(str(part['data'].get('name', '—')))}» из сборки?\n\n"
                f"Вместе с ней вернутся на склад:\n{names}",
                kb([[btn("↩️ Да, убрать", f"unbmb:{part_id}"), btn("Отмена", f"bld:{build_id}")]]),
                True,
            )
            await cb.answer()
            return
    await remove_from_build(cb, part_id)


@dp.callback_query(F.data.startswith("unbmb:"))
async def cb_unbuild_mb(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or not part["build_id"] or part["cat"] != "mb":
        await cb.answer("Плата уже не в сборке", show_alert=True)
        return
    if await build_sold_alert(cb, get_build(part["build_id"])):
        return
    await remove_from_build(cb, part_id)


@dp.callback_query(F.data.startswith("bdel:"))
async def cb_build_delete(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await build_sold_alert(cb, build):
        return
    count = len(build_parts(build_id))
    spent = sum(e["amount"] for e in list_expenses(build_id))
    await show(
        cb.message,
        f"{'Разобрать' if count else 'Удалить'} сборку «{esc(build['name'])}»?\n"
        f"Деталей в ней: {count}." + (" Они вернутся на склад, сборка исчезнет." if count else "")
        + (f"\nПрочие расходы ({money_text(spent)}) спишутся: эти деньги уже потрачены." if spent else ""),
        kb([[btn("🧩 Да, разобрать" if count else "🗑 Да, удалить", f"bdelok:{build_id}"), btn("Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("bdelok:"))
async def cb_build_delete_ok(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await build_sold_alert(cb, build):
        return
    delete_keeping_cash(lambda: delete_build(build_id), "loss", f"расходы сборки «{build['name']}»")
    await cb.answer("Готово, детали на складе")
    await show_builds(cb.message, edit=True)


@dp.callback_query(F.data.startswith("bname:"))
async def cb_build_name(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await build_sold_alert(cb, build):
        return
    await state.set_state(BuildName.waiting)
    await state.update_data(build_id=build_id, prompt_id=cb.message.message_id)
    await show(
        cb.message,
        f"✏️ <b>Название сборки</b>\nСейчас: {esc(build['name'])}\n\n"
        "Напиши новое название: любые буквы, цифры и символы.\n"
        "<i>Например: Ультрабюджетный игровой, Офисник i3</i>",
        kb([[btn("❌ Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@dp.message(BuildName.waiting, F.text, ~F.text.startswith("/"))
async def on_build_name(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    name = message.text.strip()[:100]
    if not name:
        await message.answer("Название пустое, напиши ещё раз.")
        return
    rename_build(data["build_id"], name)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_build(message, data["build_id"], edit=False)


# --- продажа ---------------------------------------------------------------
async def ask_sale_price(cb, state, kind, item_id, name, cost, back, take=None):
    await state.set_state(Sale.waiting)
    await state.update_data(kind=kind, item_id=item_id, take=take, cost=cost, back=back,
                            prompt_id=cb.message.message_id)
    hint = price_hint(cost, take or 1)
    hint = f"\n{hint}" if hint else ""
    if take and take > 1:
        text = (f"💵 <b>Продажа: {esc(name)} ×{take}</b>\n"
                f"Себестоимость {take} шт.: {money_text(cost)}{hint}\n\n"
                f"За сколько продал все {take} шт. вместе? Напиши общую сумму.\n<i>Например: 250</i>")
    else:
        text = (f"💵 <b>Продажа: {esc(name)}</b>\n"
                f"Себестоимость: {money_text(cost)}{hint}\n\n"
                "За сколько продал? Напиши число.\n<i>Например: 250</i>")
    await show(cb.message, text, kb([[btn("❌ Отмена", back)]]), True)
    await cb.answer()


async def sellable_part(cb, part_id):
    """Свободная деталь для продажи или отделения; иначе сообщение и None."""
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return None
    if await part_in_build_alert(cb, part):
        return None
    return part


@dp.callback_query(F.data.startswith("sell:"))
async def cb_sell_part(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    name = str(part["data"].get("name", "—"))
    if count == 1:
        await ask_sale_price(cb, state, "part", part_id, name, part_cost(part, 1), f"view:{part_id}", 1)
        return
    buttons = [btn(str(n), f"sellq:{part_id}:{n}") for n in range(1, min(count, 12) + 1)]
    rows = chunk(buttons, 4)
    if count > 12:
        rows.append([btn(f"Все {count} шт.", f"sellq:{part_id}:{count}")])
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"💵 <b>Продажа: {esc(name)}</b>\nНа складе: {count} шт.\n\nСколько штук продаёшь?\n"
               "<i>Остальное останется на складе по прежней цене за штуку.</i>",
               kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("sellq:"))
async def cb_sell_quantity(cb: CallbackQuery, state: FSMContext):
    _, part_id, take = cb.data.split(":")
    part_id, take = int(part_id), int(take)
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    if not (1 <= take <= part_count(part)):
        await cb.answer("Столько на складе нет", show_alert=True)
        return
    await ask_sale_price(cb, state, "part", part_id, str(part["data"].get("name", "—")),
                         part_cost(part, take), f"view:{part_id}", take)


@dp.callback_query(F.data.startswith("bsell:"))
async def cb_sell_build(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await build_sold_alert(cb, build):
        return
    parts = build_parts(build_id)
    if not parts:
        await cb.answer("В сборке нет деталей", show_alert=True)
        return
    await ask_sale_price(cb, state, "build", build_id, build["name"],
                         build_costs(build_id, parts)["total"], f"bld:{build_id}")


async def finish_sale(message, data, price, edit):
    """Записывает продажу. Для части позиции сначала отделяет проданные штуки."""
    ensure_snapshot()  # если начался новый месяц, запомнить капитал до продажи
    if data["kind"] == "part":
        part = get_part(data["item_id"])
        if part is None or part["build_id"] or part["sold_price"] is not None:
            await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
            return
        count = part_count(part)
        take = data.get("take") or count
        if take > count:
            await message.answer("Не получилось: на складе уже меньше штук, чем ты продаёшь.")
            return
        target = data["item_id"]
        if take < count:
            target = split_part(target, take)
            if target is None:
                await message.answer("Не получилось отделить проданные штуки.")
                return
        if not sell_part(target, price):
            await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
            return
        await show_card(message, target, edit=edit)
        await ask_buyer(message, f"p:{target}")
    else:
        build = get_build(data["item_id"])
        if build is None or build["status"] == "sold":
            await message.answer("Не получилось: сборка уже продана или удалена.")
            return
        sell_build(data["item_id"], price, build_costs(data["item_id"])["total"])
        await show_build(message, data["item_id"], edit=edit)
        await ask_buyer(message, f"b:{data['item_id']}")


@dp.message(Sale.waiting, F.text, ~F.text.startswith("/"))
async def on_sale_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    price = parse_value(SALE_FIELD, "number", message.text)
    if price is None:
        await message.answer("Не понял цену 🤔 Напиши число, например 250 (0 тоже можно).")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    cost = data.get("cost") or 0
    if price < cost:  # продажа в минус: сначала предупреждаем
        sent = await message.answer(
            "⚠️ <b>Продажа в минус</b>\n"
            f"Себестоимость: {money_text(cost)}\n"
            f"Цена продажи: {money_text(price)}\n"
            f"Убыток: <b>{money_text(cost - price)}</b>\n\n"
            "Продать всё равно? Или напиши другую цену.",
            reply_markup=kb([[btn("✅ Да, продать", "saleok")], [btn("❌ Отмена", data["back"])]]),
        )
        await state.update_data(pending=price, prompt_id=sent.message_id)
        return
    await state.clear()
    await finish_sale(message, data, price, edit=False)


@dp.callback_query(Sale.waiting, F.data == "saleok")
async def cb_sale_confirm(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if data.get("pending") is None or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await state.clear()
    await cb.answer()
    await finish_sale(cb.message, data, data["pending"], edit=True)


def refund_note(paid):
    return f".\n\nДолг убран. Клиент уже заплатил {money_text(paid)}: верни ему эти деньги." if paid else ""


@dp.callback_query(F.data.startswith("unsell:"))
async def cb_unsell_part(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Деталь не в истории", show_alert=True)
        return
    paid = cancel_sale(f"p:{part_id}")
    unsell_part(part_id)
    part_id = release_part(part_id)  # вернулась на склад: сливается с такими же
    await cb.answer("Продажа отменена, деталь вернулась в склад" + refund_note(paid), show_alert=bool(paid))
    await show_card(cb.message, part_id, edit=True)


# --- отделить часть позиции -------------------------------------------------------
@dp.callback_query(F.data.startswith("split:"))
async def cb_split(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if count < 2:
        await cb.answer("Здесь всего 1 шт., отделять нечего", show_alert=True)
        return
    buttons = [btn(str(n), f"splitq:{part_id}:{n}") for n in range(1, min(count - 1, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"✂️ <b>Отделить: {esc(str(part['data'].get('name', '—')))}</b>\nНа складе: {count} шт.\n\n"
               "Сколько штук вынести в отдельную запись?\n"
               "<i>Цена поделится по штукам. Пригодится, например, если у одной штуки "
               "другое состояние или заметки.</i>",
               kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("splitq:"))
async def cb_split_quantity(cb: CallbackQuery):
    _, part_id, take = cb.data.split(":")
    part = await sellable_part(cb, int(part_id))
    if part is None:
        return
    new_id = split_part(int(part_id), int(take))
    if new_id is None:
        await cb.answer("Не получилось отделить: количество изменилось", show_alert=True)
        return
    await cb.answer(f"Отделено {take} шт. Это новая запись")
    await show_card(cb.message, new_id, edit=True)


# --- дата поступления -------------------------------------------------------------
@dp.callback_query(F.data.startswith("adate:"))
async def cb_added_date(cb: CallbackQuery, state: FSMContext):
    part_id = int(cb.data.split(":")[1])
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    today = now_dt().date()
    current = day_text(part["added_at"]) if part["added_at"] else "не указана"
    await state.set_state(DateForm.waiting)
    await state.update_data(part_id=part_id, prompt_id=cb.message.message_id)
    await show(
        cb.message,
        f"📅 <b>Дата поступления</b> · {esc(str(part['data'].get('name', '—')))}\n"
        f"Сейчас: {current}\n\n"
        "Выбери кнопкой или напиши дату, например <b>25.11.2026</b> или <b>25.11</b>.",
        kb([
            [btn("Сегодня", f"adset:{part_id}:{today.isoformat()}"),
             btn("Вчера", f"adset:{part_id}:{(today - timedelta(days=1)).isoformat()}")],
            [btn("🧹 Не указывать", f"adset:{part_id}:none")],
            [btn("⬅️ Назад", f"view:{part_id}")],
        ]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("adset:"))
async def cb_added_date_set(cb: CallbackQuery, state: FSMContext):
    _, part_id, day = cb.data.split(":")
    part = await sellable_part(cb, int(part_id))
    if part is None:
        return
    await state.clear()
    set_added_at(int(part_id), None if day == "none" else day)
    await cb.answer("Сохранено")
    await show_card(cb.message, int(part_id), edit=True)


@dp.message(DateForm.waiting, F.text, ~F.text.startswith("/"))
async def on_added_date(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    day = parse_day(message.text)
    if day is None or day.year < 2000:
        await message.answer("Не понял дату 🤔 Напиши так: 25.11.2026 или 25.11")
        return
    if day > now_dt().date():
        await message.answer("Эта дата ещё не наступила. Напиши другую.")
        return
    part = get_part(data["part_id"])
    if part is None or part["build_id"] or part["sold_price"] is not None:
        await state.clear()
        await message.answer("Деталь уже в сборке, продана или удалена.")
        return
    set_added_at(data["part_id"], day.isoformat())
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_card(message, data["part_id"], edit=False)


@dp.callback_query(F.data.startswith("bunsell:"))
async def cb_unsell_build(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Сборка не в истории", show_alert=True)
        return
    paid = cancel_sale(f"b:{build_id}")
    unsell_build(build_id)
    await cb.answer("Продажа отменена, сборка снова в разделе сборок" + refund_note(paid), show_alert=bool(paid))
    await show_build(cb.message, build_id, edit=True)


# --- история -----------------------------------------------------------------
@dp.callback_query(F.data == "hist")
async def cb_history(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, "📜 <b>История и статистика</b>\n\nЧто показать?", history_menu(), True)
    await cb.answer()


@dp.callback_query(F.data == "hp")
async def cb_history_parts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_history_parts(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data == "hb")
async def cb_history_builds(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_history_builds(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("hdel:"))
async def cb_history_delete(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    name = esc(str(part["data"].get("name", "—")))
    await show(
        cb.message,
        f"Стереть «{name}» из истории?\nДеталь исчезнет совсем, и из итогов тоже. Это нельзя отменить."
        "\n<i>Деньги на руках не изменятся. Если продажи не было, сначала отмени её.</i>"
        + erase_note(f"p:{part_id}"),
        kb([[btn("🗑 Да, стереть", f"hdelok:{part_id}"), btn("Отмена", f"view:{part_id}")]]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("hdelok:"))
async def cb_history_delete_ok(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["sold_price"] is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    detach_sale_debt(f"p:{part_id}")
    delete_keeping_cash(lambda: delete_part(part_id), "hist", "")
    await cb.answer("Стёрто")
    await show_history_parts(cb.message, edit=True)


@dp.callback_query(F.data.startswith("bhdel:"))
async def cb_history_build_delete(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Не найдено", show_alert=True)
        return
    count = len(build_parts(build_id))
    await show(
        cb.message,
        f"Стереть «{esc(build['name'])}» из истории?\n"
        f"Сборка и все её детали ({count} шт.) исчезнут совсем, и из итогов тоже. "
        "Это нельзя отменить."
        "\n<i>Деньги на руках не изменятся. Если продажи не было, сначала отмени её.</i>"
        + erase_note(f"b:{build_id}"),
        kb([[btn("🗑 Да, стереть", f"bhdelok:{build_id}"), btn("Отмена", f"bld:{build_id}")]]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("bhdelok:"))
async def cb_history_build_delete_ok(cb: CallbackQuery):
    build_id = int(cb.data.split(":")[1])
    build = get_build(build_id)
    if build is None or build["status"] != "sold":
        await cb.answer("Не найдено", show_alert=True)
        return
    detach_sale_debt(f"b:{build_id}")
    delete_keeping_cash(lambda: delete_sold_build(build_id), "hist", "")
    await cb.answer("Стёрто")
    await show_history_builds(cb.message, edit=True)


# --- прочие расходы сборки ---------------------------------------------------
async def expense_prompt(message, state, build_id, text, edit):
    """Задаёт вопрос про расход; запоминает id сообщения, чтобы потом убрать у него кнопки."""
    markup = kb([[btn("❌ Отмена", f"bexp:{build_id}")]])
    if edit:
        await show(message, text, markup, True)
        prompt_id = message.message_id
    else:
        sent = await message.answer(text, reply_markup=markup)
        prompt_id = sent.message_id
    await state.update_data(prompt_id=prompt_id)


async def open_expense_build(cb, build_id):
    """Сборка должна существовать и не быть проданной, иначе False."""
    build = get_build(build_id)
    if build is None:
        await cb.answer("Сборка не найдена", show_alert=True)
        return False
    if await build_sold_alert(cb, build):
        return False
    return True


@dp.callback_query(F.data.startswith("bexp:"))
async def cb_expenses(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    build_id = int(cb.data.split(":")[1])
    if not await open_expense_build(cb, build_id):
        return
    await show_expenses(cb.message, build_id, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("bexpadd:"))
async def cb_expense_add_preset(cb: CallbackQuery, state: FSMContext):
    _, build_id, idx = cb.data.split(":")
    build_id, idx = int(build_id), int(idx)
    if idx >= len(EXPENSE_PRESETS) or not await open_expense_build(cb, build_id):
        return
    label = EXPENSE_PRESETS[idx]
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="preset", build_id=build_id, label=label)
    await expense_prompt(
        cb.message, state, build_id,
        f"💸 <b>{esc(label)}</b>\nНапиши сумму числом. Она прибавится к тому, что уже записано.\n"
        "<i>Например: 10</i>", edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("bexpoth:"))
async def cb_expense_add_other(cb: CallbackQuery, state: FSMContext):
    build_id = int(cb.data.split(":")[1])
    if not await open_expense_build(cb, build_id):
        return
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="other_name", build_id=build_id)
    await expense_prompt(cb.message, state, build_id,
                         "💸 <b>Другой расход</b>\nНапиши название.\n<i>Например: переходник, пыльники</i>",
                         edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("bexpitem:"))
async def cb_expense_item(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    await show(
        cb.message,
        f"💸 <b>{esc(exp['label'])}</b>\nСумма: {money_text(exp['amount'])}",
        kb([
            [btn("✏️ Изменить сумму", f"bexped:{exp['id']}")],
            [btn("🗑 Удалить", f"bexpdel:{exp['id']}")],
            [btn("⬅️ Назад", f"bexp:{exp['build_id']}")],
        ]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("bexped:"))
async def cb_expense_edit(cb: CallbackQuery, state: FSMContext):
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    await state.set_state(ExpenseForm.waiting)
    await state.update_data(mode="edit", build_id=exp["build_id"], exp_id=exp["id"])
    await expense_prompt(
        cb.message, state, exp["build_id"],
        f"✏️ <b>{esc(exp['label'])}</b>\nСейчас: {money_text(exp['amount'])}\n"
        "Напиши новую сумму (она заменит старую).", edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("bexpdel:"))
async def cb_expense_delete(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    exp = get_expense(int(cb.data.split(":")[1]))
    if exp is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if not await open_expense_build(cb, exp["build_id"]):
        return
    delete_expense(exp["id"])
    await cb.answer("Удалено")
    await show_expenses(cb.message, exp["build_id"], edit=True)


@dp.message(ExpenseForm.waiting, F.text, ~F.text.startswith("/"))
async def on_expense_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    build = get_build(data["build_id"])
    if build is None or build["status"] == "sold":
        await state.clear()
        await message.answer("Сборка уже недоступна для изменений.")
        return
    mode = data["mode"]
    if mode == "other_name":
        label = message.text.strip()[:60]
        if not label:
            await message.answer("Название пустое, напиши ещё раз.")
            return
        await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
        await state.update_data(mode="other_amount", label=label)
        await expense_prompt(message, state, data["build_id"],
                             f"💸 <b>{esc(label)}</b>\nТеперь сумма числом.\n<i>Например: 15</i>", edit=False)
        return
    amount = parse_value(EXPENSE_FIELD, "number", message.text)
    if amount is None:
        await message.answer("Не понял сумму 🤔 Напиши число больше нуля, например 10.")
        return
    if mode == "preset":
        add_expense(data["build_id"], data["label"], amount, accumulate=True)
    elif mode == "other_amount":
        add_expense(data["build_id"], data["label"], amount, accumulate=False)
    elif mode == "edit":
        if get_expense(data["exp_id"]) is None:
            await state.clear()
            await message.answer("Эта запись уже удалена.")
            return
        set_expense_amount(data["exp_id"], amount)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_expenses(message, data["build_id"], edit=False)


# --- авто-расходы на каждую сборку --------------------------------------------
@dp.callback_query(F.data == "bover")
async def cb_overhead(cb: CallbackQuery, state: FSMContext):
    await state.set_state(OverheadForm.waiting)
    await state.update_data(prompt_id=cb.message.message_id)
    await show(
        cb.message,
        "⚙️ <b>Авто-расходы на сборку</b>\n"
        f"Сейчас: {money_text(get_setting_number('overhead', 0.0))}\n\n"
        "Эта сумма автоматически прибавляется к себестоимости каждой сборки: термопаста, хомуты "
        "и прочие мелочи, которые не хочется записывать каждый раз.\n"
        "Напиши сумму числом. <b>0</b> отключает авто-расходы.\n"
        "<i>В уже проданных сборках сумма не меняется.</i>",
        kb([[btn("❌ Отмена", "builds")]]),
        True,
    )
    await cb.answer()


@dp.message(OverheadForm.waiting, F.text, ~F.text.startswith("/"))
async def on_overhead(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    value = parse_value(OVERHEAD_FIELD, "number", message.text)
    if value is None:
        await message.answer("Не понял сумму 🤔 Напиши число (0 тоже можно).")
        return
    set_setting("overhead", value)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_builds(message, edit=False)


# --- статистика ----------------------------------------------------------------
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


def sales_in(start, end):
    """Продажи за период (включительно): сборки и отдельные детали."""
    a, b = start.isoformat(), end.isoformat()
    with closing(db()) as conn:
        builds = conn.execute(
            "SELECT cost, sold_price FROM builds WHERE status = 'sold' "
            "AND substr(sold_at, 1, 10) BETWEEN ? AND ?", (a, b)).fetchall()
        parts = conn.execute(
            "SELECT data, sold_price FROM parts WHERE sold_price IS NOT NULL AND build_id IS NULL "
            "AND substr(sold_at, 1, 10) BETWEEN ? AND ?", (a, b)).fetchall()
    b_items = [((r["cost"] or 0.0), (r["sold_price"] or 0.0)) for r in builds]
    p_items = []
    for r in parts:
        price = json.loads(r["data"]).get("price")
        p_items.append((price if isinstance(price, (int, float)) else 0.0, r["sold_price"] or 0.0))
    return b_items, p_items


def money_in(kind, start, end):
    """Сумма движений одного вида за период. start=None: с самого начала."""
    with closing(db()) as conn:
        total = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM money WHERE kind = ? "
            "AND substr(created_at, 1, 10) BETWEEN ? AND ?",
            (kind, start.isoformat() if start else "", end.isoformat())).fetchone()[0]
    return round(total, 2)


def sale_days_in(start, end):
    """Сроки продаж за период в днях (только где известна дата поступления)."""
    a, b = start.isoformat(), end.isoformat()
    days = [part_days(p) for p in list_sold_parts() if a <= str(p["sold_at"])[:10] <= b]
    days += [build_days(x, build_parts(x["id"])) for x in list_sold_builds()
             if a <= str(x["sold_at"])[:10] <= b]
    return [d for d in days if d is not None]


def first_sale_day():
    with closing(db()) as conn:
        r1 = conn.execute("SELECT MIN(substr(sold_at, 1, 10)) FROM builds WHERE status = 'sold'").fetchone()[0]
        r2 = conn.execute("SELECT MIN(substr(sold_at, 1, 10)) FROM parts "
                          "WHERE sold_price IS NOT NULL AND build_id IS NULL").fetchone()[0]
    days = [d for d in (r1, r2) if d]
    return date.fromisoformat(min(days)) if days else None


def stat_block(title, items):
    cost = sum(c for c, _ in items)
    revenue = sum(s for _, s in items)
    return [
        f"{title}: продано {len(items)}",
        f"   Выручка {money_text(revenue)} · себестоимость {money_text(cost)} · "
        f"прибыль <b>{profit_text(revenue - cost)}</b>",
    ] + ([f"   {margin_text(cost, revenue)}"] if items else [])


def period_title(mode, start, end):
    if mode == "m":
        return f"{MONTHS[start.month - 1].capitalize()} {start.year}"
    if mode == "w":
        if start.month == end.month:
            return f"{start.day}–{end.day} {MONTHS_GEN[end.month - 1]} {end.year}"
        return f"{start.day} {MONTHS_GEN[start.month - 1]} – {end.day} {MONTHS_GEN[end.month - 1]} {end.year}"
    return "всё время"


async def show_stats(message, mode, anchor, edit):
    """mode: m (месяц), w (неделя), a (всё время). anchor: дата внутри периода."""
    first = first_sale_day()
    today = today_local()
    if mode == "m":
        start, end = month_bounds(anchor.year, anchor.month)
    elif mode == "w":
        start, end = week_bounds(anchor - timedelta(days=anchor.weekday()))
    else:
        start, end = (first or today), today
    b_items, p_items = sales_in(start, end)
    all_items = b_items + p_items

    lines = [f"📊 <b>Статистика · {period_title(mode, start, end)}</b>", ""]
    if first is None:
        lines.append("Продаж пока нет. Как только продашь деталь или сборку, они появятся здесь.")
    elif not all_items:
        lines.append("За этот период продаж нет.")
    else:
        lines += stat_block("🛠 Сборки", b_items)
        lines += stat_block("🧩 Комплектующие по отдельности", p_items)
        lines.append("")
        cost = sum(c for c, _ in all_items)
        revenue = sum(s for _, s in all_items)
        lines += [
            "<b>Итого</b>",
            f"Выручка: {money_text(revenue)}",
            f"Себестоимость: {money_text(cost)}",
            f"Прибыль: <b>{profit_text(revenue - cost)}</b>",
            margin_text(cost, revenue),
        ]
        days = sale_days_in(start, end)
        if days:
            lines.append(f"⏱ Средний срок продажи: {round(sum(days) / len(days))} дн.")
    since = None if mode == "a" else start
    spent, service = -money_in("biz", since, end), money_in("srv", since, end)
    if spent or service:
        lines.append("")
        if service:
            lines.append(f"🔧 Услуги: +{money_text(service)}")
        if spent:
            lines.append(f"🧾 Расходы бизнеса: {money_text(spent)}")
        total = sum(s - c for c, s in all_items) + service - spent
        lines.append(f"Прибыль с их учётом: <b>{profit_text(total) or '0'}</b>")

    rows = []
    if mode in ("m", "w"):
        nav = []
        if mode == "m":
            prev_anchor = (start - timedelta(days=1))
            next_anchor = end + timedelta(days=1)
        else:
            prev_anchor = start - timedelta(days=7)
            next_anchor = start + timedelta(days=7)
        if first and start > first:
            nav.append(btn("◀", f"st:{mode}:{prev_anchor.isoformat()}"))
        if next_anchor <= today:
            nav.append(btn("▶", f"st:{mode}:{next_anchor.isoformat()}"))
        if nav:
            rows.append(nav)
    switches = []
    if mode != "m":
        switches.append(btn("📅 Месяц", f"st:m:{today.isoformat()}"))
    if mode != "w":
        switches.append(btn("🗓 Неделя", f"st:w:{today.isoformat()}"))
    if mode != "a":
        switches.append(btn("∞ Всё время", f"st:a:{today.isoformat()}"))
    rows.append(switches)
    rows.append([btn("⬅️ Назад", "hist")])
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.callback_query(F.data == "st")
async def cb_stats_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_stats(cb.message, "m", today_local(), edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("st:"))
async def cb_stats(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        _, mode, anchor = cb.data.split(":")
        anchor = date.fromisoformat(anchor)
        if mode not in ("m", "w", "a"):
            raise ValueError
    except ValueError:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await show_stats(cb.message, mode, anchor, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("cat:"))
async def cb_category(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await show_category(cb.message, cat_key, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("view:"))
async def cb_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_card(cb.message, int(cb.data.split(":")[1]), edit=True)
    await cb.answer()


# --- удаление --------------------------------------------------------------
@dp.callback_query(F.data.startswith("del:"))
async def cb_delete(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await part_in_build_alert(cb, part):
        return
    name = esc(str(part["data"].get("name", "—")))
    price = part_price(part)
    if price and money_started():  # от причины зависит, вернутся ли деньги
        await show(
            cb.message,
            f"Удалить «{name}»? Это действие нельзя отменить.\n\n"
            f"Закупка: {money_text(price)}. Что с деньгами?\n"
            "• <b>Записал по ошибке</b>: покупки не было, деньги вернутся на руки.\n"
            "• <b>Сломалась или потерялась</b>: деньги потрачены, капитал уменьшится.",
            kb([[btn("↩️ Записал по ошибке", f"delok:{part_id}")],
                [btn("💥 Сломалась или потерялась", f"delloss:{part_id}")],
                [btn("Отмена", f"view:{part_id}")]]),
            True,
        )
        await cb.answer()
        return
    await show(
        cb.message,
        f"Удалить «{name}»?\nЭто действие нельзя отменить.",
        kb([[btn("🗑 Да, убрать", f"delok:{part_id}"), btn("Отмена", f"view:{part_id}")]]),
        True,
    )
    await cb.answer()


@dp.callback_query(F.data.startswith("delok:") | F.data.startswith("delloss:"))
async def cb_delete_ok(cb: CallbackQuery):
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if await part_in_build_alert(cb, part):
        return
    if part and cb.data.startswith("delloss:"):
        delete_keeping_cash(lambda: delete_part(part_id), "loss", str(part["data"].get("name", "—")))
    else:
        delete_part(part_id)
    await cb.answer("Удалено")
    if part and part["cat"] in CATEGORIES:
        await show_category(cb.message, part["cat"], edit=True)
    else:
        await show(cb.message, PARTS_TEXT, parts_menu(), True)


# --- добавление и изменение ---------------------------------------------------
@dp.callback_query(F.data.startswith("add:"))
async def cb_add(cb: CallbackQuery, state: FSMContext):
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES:
        await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
        return
    await state.set_state(Form.waiting)
    await state.update_data(cat=cat_key, idx=0, values={}, single=False, part_id=None, other=False)
    await ask(cb.message, state, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("edit:"))
async def cb_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = get_part(part_id)
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await part_in_build_alert(cb, part):
        return
    rows = []
    for i, fld in enumerate(CATEGORIES[part["cat"]]["fields"]):
        if not field_active(fld, part["data"]):
            continue
        value = plain(fld, part["data"].get(fld["key"]), part["data"])
        rows.append([btn(f"{fld['label']}: {value}", f"ef:{part_id}:{i}")])
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message, "✏️ <b>Что изменить?</b>", kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("ef:"))
async def cb_edit_field(cb: CallbackQuery, state: FSMContext):
    _, part_id, idx = cb.data.split(":")
    part = get_part(int(part_id))
    if part is None or part["cat"] not in CATEGORIES:
        await cb.answer("Не найдено", show_alert=True)
        return
    if await part_in_build_alert(cb, part):
        return
    await state.set_state(Form.waiting)
    fld = CATEGORIES[part["cat"]]["fields"][int(idx)]
    current = part["data"].get(fld["key"])
    await state.update_data(
        cat=part["cat"], idx=int(idx), values=dict(part["data"]),
        single=True, part_id=int(part_id), other=False,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await ask(cb.message, state, edit=True)
    await cb.answer()


# --- ответы внутри диалога ----------------------------------------------------
@dp.callback_query(Form.waiting, F.data.startswith("opt:"))
async def cb_option(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    _, key, arg = cb.data.split(":")
    # Кнопка должна относиться к текущему вопросу, иначе она устарела
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    if arg == "other":
        await state.update_data(other=True)
        await ask(cb.message, state, edit=True)
        await cb.answer()
        return
    value = fld_options(fld, data["values"])[int(arg)]
    if fld["numeric"]:
        value = float(value)
        value = int(value) if value == int(value) else value
    await cb.answer()
    await accept_value(cb.message, state, value, via_callback=True)


@dp.callback_query(Form.waiting, F.data.startswith("mopt:"))
async def cb_multi_toggle(cb: CallbackQuery, state: FSMContext):
    """Поставить или снять галочку у варианта."""
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    _, key, arg = cb.data.split(":")
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id") or fld["kind"] != "multi":
        await cb.answer("Эта кнопка устарела")
        return
    selected = list(data.get("multi_sel") or [])
    choices = multi_choices(fld, data["values"], selected)
    if not arg.isdigit() or int(arg) >= len(choices):
        await cb.answer("Эта кнопка устарела")
        return
    option = choices[int(arg)]
    if option in selected:
        selected.remove(option)
    else:
        selected.append(option)
    await state.update_data(multi_sel=selected)
    await cb.answer()
    await ask(cb.message, state, edit=True)


@dp.callback_query(Form.waiting, F.data.startswith("mdone:"))
async def cb_multi_done(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    key = cb.data.split(":")[1]
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id") or fld["kind"] != "multi":
        await cb.answer("Эта кнопка устарела")
        return
    value = multi_value(fld, data["values"], data.get("multi_sel") or [])
    if value is None and not fld["optional"]:
        await cb.answer("Отметь хотя бы один вариант", show_alert=True)
        return
    await cb.answer()
    await accept_value(cb.message, state, value, via_callback=True)


@dp.callback_query(Form.waiting, F.data.startswith("skip:"))
async def cb_skip(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    key = cb.data.split(":")[1]
    if key != fld["key"] or cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer()
    await accept_value(cb.message, state, None, via_callback=True)


@dp.message(Form.waiting, F.text, ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    kind = fld["kind"]
    if kind == "multi":
        if not data.get("other"):
            await message.answer("Отметь варианты кнопками в сообщении выше 👆 и нажми «✔️ Готово»")
            return
        value = parse_value(fld, "text", message.text)
        if value is None:
            await message.answer("Не понял значение 🤔 Попробуй ещё раз.")
            return
        value = value[:40].replace(" + ", ", ")
        selected = list(data.get("multi_sel") or [])
        if value not in selected:
            selected.append(value)
        # Свой вариант добавлен к галочкам, возвращаемся к выбору новым сообщением
        await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
        await state.update_data(multi_sel=selected, other=False)
        await ask(message, state, edit=False)
        return
    if kind == "choice":
        if not data.get("other"):
            await message.answer("Выбери вариант кнопкой в сообщении выше 👆")
            return
        if fld["numeric"]:
            kind = "int" if fld["integer"] else "number"
        else:
            kind = "text"

    value = parse_value(fld, kind, message.text)
    if value is None:
        await message.answer("Не понял значение 🤔 Попробуй ещё раз.")
        return
    if fld["check"]:
        error = fld["check"](value, data["values"])
        if error:
            await message.answer(error + " Попробуй ещё раз.")
            return

    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await accept_value(message, state, value, via_callback=False)


@dp.callback_query(F.data == "cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.clear()
    await cb.answer("Отменено")
    if data.get("mode") in ("lot", "lotedit"):
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    elif data.get("part_id"):
        await show_card(cb.message, data["part_id"], edit=True)
    elif data.get("cat"):
        await show_category(cb.message, data["cat"], edit=True)
    else:
        await show(cb.message, home_text(), main_menu(), True)


# ---------------------------------------------------------------------------
# ПАПКИ (с 0.8.5): все записи одной модели. Открываются из списка склада и из выбора в сборку
# ---------------------------------------------------------------------------
@dp.callback_query(F.data.startswith("fold:"))
async def cb_folder(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_folder(cb.message, int(cb.data.split(":")[1]))
    await cb.answer()


@dp.callback_query(F.data.startswith("bfold:"))
async def cb_build_folder(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, build_id, part_id = cb.data.split(":")
    build_id = int(build_id)
    if build_id:
        build = get_build(build_id)
        if build is None:
            await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)
            return
        if await build_sold_alert(cb, build):
            return
    await show_folder(cb.message, int(part_id), build_id)
    await cb.answer()


# ---------------------------------------------------------------------------
# ШТУКИ ОТЛИЧАЮТСЯ (с 0.8.5): часть штук партии получает другое значение поля
# и становится отдельной записью (в той же папке). Цену можно поправить только здесь.
# ---------------------------------------------------------------------------
def diff_fields(part):
    """[(номер поля, поле)], которые могут отличаться у штук одной партии."""
    out = []
    for i, fld in enumerate(CATEGORIES[part["cat"]]["fields"]):
        if fld["key"] in ("name", "count", "price") or fld["hidden"] or fld["then"]:
            continue
        if not field_active(fld, part["data"]):
            continue
        out.append((i, fld))
    return out


@dp.callback_query(F.data.startswith("diff:"))
async def cb_diff(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    part_id = int(cb.data.split(":")[1])
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if count < 2:
        await cb.answer("Здесь всего 1 шт., отличаться нечему", show_alert=True)
        return
    rows = [[btn(f"{fld['label']}: {plain(fld, part['data'].get(fld['key']), part['data'])}",
                 f"difff:{part_id}:{i}")] for i, fld in diff_fields(part)]
    rows.append([btn("⬅️ Назад", f"view:{part_id}")])
    await show(cb.message,
               f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
               f"На складе: {count} шт.\n\nЧем отличаются? Выбери характеристику.\n"
               "<i>Отличающиеся штуки станут отдельной строкой в папке этой модели.</i>",
               kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("difff:"))
async def cb_diff_field(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, part_id, idx = cb.data.split(":")
    part_id, idx = int(part_id), int(idx)
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    if idx not in [i for i, _ in diff_fields(part)] or part_count(part) < 2:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    count = part_count(part)
    fld = CATEGORIES[part["cat"]]["fields"][idx]
    buttons = [btn(str(n), f"diffq:{part_id}:{idx}:{n}") for n in range(1, min(count - 1, 12) + 1)]
    rows = chunk(buttons, 4)
    rows.append([btn("⬅️ Назад", f"diff:{part_id}")])
    await show(cb.message,
               f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
               f"Характеристика: {fld['label']}\nНа складе: {count} шт.\n\n"
               "Сколько штук отличаются?",
               kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("diffq:"))
async def cb_diff_quantity(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    _, part_id, idx, take = cb.data.split(":")
    part_id, idx, take = int(part_id), int(idx), int(take)
    part = await sellable_part(cb, part_id)
    if part is None:
        return
    count = part_count(part)
    if idx not in [i for i, _ in diff_fields(part)] or not (1 <= take < count):
        await cb.answer("Кнопка устарела: количество изменилось", show_alert=True)
        return
    fld = CATEGORIES[part["cat"]]["fields"][idx]
    current = part["data"].get(fld["key"])
    await state.set_state(Form.waiting)
    await state.update_data(
        cat=part["cat"], idx=idx, values=dict(part["data"]), single=True, part_id=part_id,
        other=False, mode="diff", diff_take=take, diff_count=count,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await ask(cb.message, state, edit=True)
    await cb.answer()


async def show_diff_price(message, state, edit):
    """Последний шаг: цена отличающихся штук (поровну или своя)."""
    data = await state.get_data()
    part = get_part(data["part_id"])
    if part is None or part["build_id"] or part["sold_price"] is not None:
        await state.clear()
        await message.answer("Не получилось: деталь уже в сборке, продана или удалена.")
        return
    total = part_price(part)
    if not total:  # цены нет или 0: делить нечего
        await finish_diff(message, state, None, edit)
        return
    take, count = data["diff_take"], part_count(part)
    fld = CATEGORIES[part["cat"]]["fields"][data["idx"]]
    equal = round(total * take / count, 2)
    together = "" if take == 1 else " вместе"
    text = (f"🔀 <b>Штуки отличаются: {esc(str(part['data'].get('name', '—')))}</b>\n"
            f"Партия: {count} шт. за {money_text(total)}\n"
            f"Поровну — примерно {money_text(total / count)} за штуку\n\n"
            f"Отличается: {take} шт. ({esc(fld['short'].lower())} "
            f"{esc(plain(fld, data.get('diff_value'), data['values']))}) — {money_text(equal)}\n"
            f"Остальные: {count - take} шт. — {money_text(round(total - equal, 2))}\n\n"
            f"Можно оставить поровну или написать свою цену {take} шт.{together} "
            f"(больше 0 и меньше {money_text(total)}). Остальные подешевеют или подорожают "
            "на разницу, сумма партии не изменится.\n"
            "<i>Это себестоимость, а не рыночная цена.</i>")
    sent = await show(message, text, kb([
        [btn("✅ Оставить поровну", "diffeq")],
        [btn("❌ Отмена", "cancel")],
    ]), edit)
    await state.update_data(prompt_id=sent.message_id)


async def finish_diff(message, state, price, edit):
    data = await state.get_data()
    await state.clear()
    fld = CATEGORIES[data["cat"]]["fields"][data["idx"]]
    new_id = split_different(data["part_id"], data["diff_take"], fld["key"], data.get("diff_value"), price)
    if new_id is None:
        await message.answer("Не получилось: количество или цена партии уже изменились. Попробуй ещё раз.")
        await show_card(message, data["part_id"], edit=False)
        return
    await show_card(message, new_id, edit=edit)


@dp.callback_query(DiffPrice.waiting, F.data == "diffeq")
async def cb_diff_equal(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer("Готово")
    await finish_diff(cb.message, state, None, edit=True)


@dp.message(DiffPrice.waiting, F.text, ~F.text.startswith("/"))
async def on_diff_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    part = get_part(data["part_id"])
    total = part_price(part) if part else None
    price = parse_value(LOT_PRICE_FIELD, "number", message.text)
    if price is None or not total or price >= total:
        limit = f" и меньше {money_text(total)}" if total else ""
        await message.answer(f"Не понял цену 🤔 Напиши число больше 0{limit}.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await finish_diff(message, state, price, edit=False)


# ---------------------------------------------------------------------------
# ПОКУПКА ЦЕЛИКОМ (с 0.8.5): общая цена + детали без цены; цена делится по весам
# характеристик, часть цен можно вписать вручную (📌). Пока не нажато «Сохранить»,
# покупка — черновик в settings (lot_draft:<chat_id>): переживает перезапуск бота.
# ---------------------------------------------------------------------------
LOT_CATS = BUILD_ORDER + ["other"]
LOT_NOTE = "<i>Это себестоимость, а не рыночная цена.</i>"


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


def lot_item_title(item):
    data = item["data"]
    text = str(data.get("name", "—"))
    count = data.get("count")
    if isinstance(count, (int, float)) and count > 1:
        text += f" ×{int(count)}"
    return text


def lot_head(draft):
    return (f"🛒 <b>Покупка целиком</b> · {money_text(draft['price'])} · "
            f"{day_text(draft.get('day')) if draft.get('day') else 'без даты'}")


async def show_lot(message, chat_id, edit):
    """Экран долей: детали покупки и сколько из цены приходится на каждую."""
    draft = load_draft(chat_id)
    if draft is None:
        await show(message, "🛒 Недописанной покупки нет.",
                   kb([[btn("🛒 Новая покупка целиком", "lotnew")], [btn("⬅️ Назад", "parts")]]), edit)
        return
    items = draft["items"]
    shares, problem = lot_shares(draft["price"], items)
    lines = [lot_head(draft), f"Деталей: {len(items)}"]
    seller = get_client(draft.get("seller"))
    lines += ([seller_line(seller["id"])] if seller else []) + [""]
    if not items:
        lines.append("Пока нет ни одной детали. Нажми «➕ Деталь».")
    rows = []
    for i, (item, share) in enumerate(zip(items, shares)):
        pin = "📌 " if item.get("fixed") is not None else ""
        line = f"{i + 1}. {pin}{lot_item_title(item)} — {money_text(share)}"
        lines.append(f"{ic(item['cat'])} {esc(line)}")
        rows.append([btn(line, f"lotit:{i}")])
    if items:
        lines += ["", "Цена поделена по характеристикам. Нажми на деталь, чтобы вписать свою цену (📌): "
                      "остаток бот поделит между остальными.", LOT_NOTE]
    if problem:
        lines += ["", f"⚠️ {esc(problem)}"]
    rows.append([btn("➕ Деталь", "lotadd")])
    if problem and all(it.get("fixed") is not None for it in items) and items:
        rows.append([btn("⚖️ Подогнать пропорционально", "lotfit")])
    rows.append([btn(f"💰 Цена покупки: {money_text(draft['price'])}", "lotp"),
                 btn("📅 Дата", "lotd")])
    rows.append([seller_btn("d", 0, draft.get("seller"))])
    if items:
        rows.append([btn("✅ Сохранить на склад", "lotsave")])
    rows.append([btn("🗑 Удалить черновик", "lotdel")])
    rows.append([btn("⬅️ К категориям", "parts")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_lot_added(message, draft, item, edit):
    text = (f"{lot_head(draft)}\n\n✅ Добавлено: <b>{esc(lot_item_title({'data': item}))}</b>\n"
            f"Деталей в покупке: {len(draft['items'])}")
    await show(message, text, kb([
        [btn("➕ Ещё деталь", "lotadd")],
        [btn("✅ К распределению цены", "lotv")],
    ]), edit)


async def show_lot_item(message, chat_id, idx, edit):
    draft = load_draft(chat_id)
    if draft is None or not (0 <= idx < len(draft["items"])):
        await show_lot(message, chat_id, edit)
        return
    item = draft["items"][idx]
    shares, _ = lot_shares(draft["price"], draft["items"])
    fake = {"cat": item["cat"], "data": dict(item["data"], price=shares[idx]),
            "added_at": draft.get("day"), "lot_id": None}
    fixed = item.get("fixed") is not None
    text = (render_card(fake) + "\n\n"
            + ("📌 Цена вписана вручную" if fixed else "⚖️ Цена посчитана по характеристикам")
            + "\n" + LOT_NOTE)
    rows = [[btn("📌 Вписать цену", f"lotfix:{idx}")]]
    if fixed:
        rows.append([btn("🧹 Снять вписанную цену", f"lotunfix:{idx}")])
    rows.append([btn("✏️ Изменить характеристики", f"lotedit:{idx}")])
    rows.append([btn("🗑 Убрать из покупки", f"lotrm:{idx}")])
    rows.append([btn("⬅️ К покупке", "lotv")])
    await show(message, text, kb(rows), edit)


async def ask_lot_price(message, state, edit, editing):
    await state.set_state(LotForm.price)
    text = ("🛒 <b>Покупка целиком</b>\n\nСколько заплатил за всю покупку? Напиши число.\n"
            "<i>Например: 400</i>")
    back = "lotv" if editing else "parts"
    sent = await show(message, text, kb([[btn("❌ Отмена", back)]]), edit)
    await state.update_data(prompt_id=sent.message_id, lot_editing=editing)


async def ask_lot_day(message, state, edit):
    await state.set_state(LotForm.day)
    today = now_dt().date()
    data = await state.get_data()
    sent = await show(message,
                      "🛒 <b>Покупка целиком</b>\n\n📅 Когда купил? Выбери кнопкой или напиши дату, "
                      "например <b>25.11.2026</b> или <b>25.11</b>.",
                      kb([[btn("Сегодня", f"lotday:{today.isoformat()}"),
                           btn("Вчера", f"lotday:{(today - timedelta(days=1)).isoformat()}")],
                          [btn("❌ Отмена", "lotv" if data.get("lot_editing") else "parts")]]),
                      edit)
    await state.update_data(prompt_id=sent.message_id)


async def show_lot_categories(message, edit):
    buttons = [icon_btn(c, short_title(c), f"lotcat:{c}") for c in LOT_CATS]
    rows = chunk(buttons, 2)
    rows.append([btn("⬅️ К покупке", "lotv")])
    await show(message, "🛒 <b>Покупка целиком</b>\n\nКакую деталь добавить?\n"
                        "<i>Шаги обычные, только цену бот не спрашивает: она посчитается из общей.</i>",
               kb(rows), edit)


@dp.callback_query(F.data == "lot")
async def cb_lot(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    draft = load_draft(cb.message.chat.id)
    if draft is None:
        await ask_lot_price(cb.message, state, edit=True, editing=False)
    else:
        await show(cb.message,
                   f"{lot_head(draft)}\nДеталей: {len(draft['items'])}\n\n"
                   "Есть недописанная покупка. Продолжить её или начать заново?",
                   kb([[btn("▶️ Продолжить", "lotv")],
                       [btn("🆕 Начать заново", "lotnew")],
                       [btn("⬅️ Назад", "parts")]]), True)
    await cb.answer()


@dp.callback_query(F.data == "lotnew")
async def cb_lot_new(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    drop_draft(cb.message.chat.id)
    await ask_lot_price(cb.message, state, edit=True, editing=False)
    await cb.answer()


@dp.callback_query(F.data == "lotv")
async def cb_lot_view(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_lot(cb.message, cb.message.chat.id, edit=True)
    await cb.answer()


@dp.callback_query(F.data == "lotp")
async def cb_lot_price_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await ask_lot_price(cb.message, state, edit=True, editing=True)
    await cb.answer()


@dp.callback_query(F.data == "lotd")
async def cb_lot_day_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await state.update_data(lot_editing=True)
        await ask_lot_day(cb.message, state, edit=True)
    await cb.answer()


@dp.message(LotForm.price, F.text, ~F.text.startswith("/"))
async def on_lot_price(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    price = parse_value(LOT_PRICE_FIELD, "number", message.text)
    if price is None:
        await message.answer("Не понял цену 🤔 Напиши число больше 0, например 400.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if data.get("lot_editing"):
        draft = load_draft(message.chat.id)
        await state.clear()
        if draft is not None:
            draft["price"] = price
            save_draft(message.chat.id, draft)
        await show_lot(message, message.chat.id, edit=False)
        return
    await state.update_data(lot_price=price)
    await ask_lot_day(message, state, edit=False)


async def finish_lot_day(message, state, day, edit):
    data = await state.get_data()
    await state.clear()
    chat_id = message.chat.id
    if data.get("lot_editing"):
        draft = load_draft(chat_id)
        if draft is not None:
            draft["day"] = day
            save_draft(chat_id, draft)
        await show_lot(message, chat_id, edit)
        return
    if data.get("lot_price") is None:
        await show_lot(message, chat_id, edit)
        return
    save_draft(chat_id, {"price": data["lot_price"], "day": day, "items": []})
    await show_lot_categories(message, edit)


@dp.callback_query(LotForm.day, F.data.startswith("lotday:"))
async def cb_lot_day(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if cb.message.message_id != data.get("prompt_id"):
        await cb.answer("Эта кнопка устарела")
        return
    await cb.answer()
    await finish_lot_day(cb.message, state, cb.data.split(":")[1], edit=True)


@dp.message(LotForm.day, F.text, ~F.text.startswith("/"))
async def on_lot_day(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    day = parse_day(message.text)
    if day is None or day.year < 2000:
        await message.answer("Не понял дату 🤔 Напиши так: 25.11.2026 или 25.11")
        return
    if day > now_dt().date():
        await message.answer("Эта дата ещё не наступила. Напиши другую.")
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await finish_lot_day(message, state, day.isoformat(), edit=False)


@dp.callback_query(F.data == "lotadd")
async def cb_lot_add(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if load_draft(cb.message.chat.id) is None:
        await show_lot(cb.message, cb.message.chat.id, edit=True)
    else:
        await show_lot_categories(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("lotcat:"))
async def cb_lot_category(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    cat_key = cb.data.split(":")[1]
    if cat_key not in CATEGORIES or load_draft(cb.message.chat.id) is None:
        await cb.answer("Кнопка устарела. Открой «🛒 Покупка целиком» заново", show_alert=True)
        return
    await state.set_state(Form.waiting)
    await state.update_data(cat=cat_key, idx=0, values={}, single=False, part_id=None, other=False,
                            mode="lot")
    await ask(cb.message, state, edit=True)
    await cb.answer()


def lot_index(cb):
    """Номер детали из кнопки и черновик; (None, None), если кнопка устарела."""
    draft = load_draft(cb.message.chat.id)
    idx = int(cb.data.split(":")[1])
    if draft is None or not (0 <= idx < len(draft["items"])):
        return None, None
    return idx, draft


@dp.callback_query(F.data.startswith("lotit:"))
async def cb_lot_item(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        await show_lot(cb.message, cb.message.chat.id, edit=True)
        return
    await show_lot_item(cb.message, cb.message.chat.id, idx, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("lotfix:"))
async def cb_lot_fix(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    shares, _ = lot_shares(draft["price"], draft["items"])
    count = int(_num(item["data"].get("count"), 1))
    whole = f" (все {count} шт. вместе)" if count > 1 else ""
    await state.set_state(LotForm.fix)
    sent = await show(cb.message,
                      f"📌 <b>Цена: {esc(lot_item_title(item))}</b>\n"
                      f"Сейчас: {money_text(shares[idx])}\n"
                      f"Заплачено за покупку: {money_text(draft['price'])}\n\n"
                      f"Сколько стоит эта позиция{whole}? Напиши число.\n"
                      "Остаток бот поделит между деталями без вписанной цены. Если впишешь цены "
                      "всем деталям, их можно будет подогнать под сумму покупки пропорционально.\n"
                      + LOT_NOTE,
                      kb([[btn("⬅️ Назад", f"lotit:{idx}")]]), True)
    await state.update_data(lot_idx=idx, prompt_id=sent.message_id)
    await cb.answer()


@dp.message(LotForm.fix, F.text, ~F.text.startswith("/"))
async def on_lot_fix(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    value = parse_value(LOT_FIX_FIELD, "number", message.text)
    if value is None:
        await message.answer("Не понял цену 🤔 Напиши число, например 150.")
        return
    draft = load_draft(message.chat.id)
    idx = data.get("lot_idx")
    if draft is None or idx is None or not (0 <= idx < len(draft["items"])):
        await state.clear()
        await show_lot(message, message.chat.id, edit=False)
        return
    # Сумма может и не сойтись (например, оценил все детали в 500 при покупке за 400):
    # экран долей покажет разницу, а сохранить можно будет, только когда она уйдёт
    draft["items"][idx]["fixed"] = value
    save_draft(message.chat.id, draft)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_lot(message, message.chat.id, edit=False)


@dp.callback_query(F.data.startswith("lotunfix:"))
async def cb_lot_unfix(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    draft["items"][idx]["fixed"] = None
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Цена снова считается по характеристикам")
    await show_lot_item(cb.message, cb.message.chat.id, idx, edit=True)


@dp.callback_query(F.data.startswith("lotedit:"))
async def cb_lot_edit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    rows = []
    for i, fld in enumerate(CATEGORIES[item["cat"]]["fields"]):
        if fld["key"] == "price" or not field_active(fld, item["data"]):
            continue
        value = plain(fld, item["data"].get(fld["key"]), item["data"])
        rows.append([btn(f"{fld['label']}: {value}", f"lotef:{idx}:{i}")])
    rows.append([btn("⬅️ Назад", f"lotit:{idx}")])
    await show(cb.message, "✏️ <b>Что изменить?</b>", kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("lotef:"))
async def cb_lot_edit_field(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    item = draft["items"][idx]
    fields = CATEGORIES[item["cat"]]["fields"]
    fidx = int(cb.data.split(":")[2])
    if not (0 <= fidx < len(fields)) or fields[fidx]["key"] == "price":
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    fld = fields[fidx]
    current = item["data"].get(fld["key"])
    await state.set_state(Form.waiting)
    await state.update_data(
        cat=item["cat"], idx=fidx, values=dict(item["data"]), single=True, part_id=None,
        other=False, mode="lotedit", lot_idx=idx,
        multi_sel=list(current) if fld["kind"] == "multi" and isinstance(current, list) else [],
    )
    await ask(cb.message, state, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("lotrm:"))
async def cb_lot_remove(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    idx, draft = lot_index(cb)
    if draft is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    draft["items"].pop(idx)
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Убрано из покупки")
    await show_lot(cb.message, cb.message.chat.id, edit=True)


@dp.callback_query(F.data == "lotfit")
async def cb_lot_fit(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    draft = load_draft(cb.message.chat.id)
    if draft is None or not lot_fit(draft):
        await cb.answer("Подогнать нечего", show_alert=True)
        await show_lot(cb.message, cb.message.chat.id, edit=True)
        return
    save_draft(cb.message.chat.id, draft)
    await cb.answer("Цены подогнаны под сумму покупки")
    await show_lot(cb.message, cb.message.chat.id, edit=True)


@dp.callback_query(F.data == "lotsave")
async def cb_lot_save(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    chat_id = cb.message.chat.id
    draft = load_draft(chat_id)
    if draft is None or not draft["items"]:
        await cb.answer("В покупке нет деталей", show_alert=True)
        return
    shares, problem = lot_shares(draft["price"], draft["items"])
    if problem:
        await cb.answer(problem, show_alert=True)
        return
    items = [(it["cat"], dict(it["data"], price=share)) for it, share in zip(draft["items"], shares)]
    seller = get_client(draft.get("seller"))
    save_lot(draft["price"], draft.get("day"), items, seller["id"] if seller else None)
    drop_draft(chat_id)
    lines = ["✅ <b>Покупка сохранена на склад</b>",
             f"{money_text(draft['price'])} · "
             f"{day_text(draft.get('day')) if draft.get('day') else 'без даты'} · деталей: {len(items)}"] + ([seller_line(seller["id"])] if seller else []) + [""]
    for (cat_key, data), it in zip(items, draft["items"]):
        lines.append(f"{ic(cat_key)} {esc(lot_item_title(it))} — {money_text(data['price'])}")
    await cb.answer("Сохранено")
    await show(cb.message, "\n".join(lines),
               kb([[btn("🧩 К категориям", "parts")], [btn("🏠 Главное меню", "home")]]), True)


@dp.callback_query(F.data == "lotdel")
async def cb_lot_delete(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, "Удалить недописанную покупку? На склад ничего не попадёт.",
               kb([[btn("🗑 Да, удалить", "lotdelok"), btn("Отмена", "lotv")]]), True)
    await cb.answer()


@dp.callback_query(F.data == "lotdelok")
async def cb_lot_delete_ok(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    drop_draft(cb.message.chat.id)
    await cb.answer("Черновик удалён")
    await show(cb.message, PARTS_TEXT, parts_menu(), True)


# ---------------------------------------------------------------------------
# КАПИТАЛ (с 0.9): деньги, склад, сборки, рост по месяцам, залежавшееся, целевая маржа
# ---------------------------------------------------------------------------
MONEY_FIELD = field("money", "Сумма", "number", minimum=0)
MARGIN_FIELD = field("margin", "Целевая маржа", "number", minimum=1, maximum=90)
MONEY_KINDS = {"start": "🏁 Стартовая сумма", "in": "➕ Вложение", "out": "➖ Личная трата",
               "biz": "🧾 Расход бизнеса", "srv": "🔧 Доход за работу", "fix": "✏️ Поправка", "loss": "💥 Списано"}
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


def month_title(month):
    year, number = month.split("-")
    return f"{MONTHS[int(number) - 1].capitalize()} {year}"


def growth_text(row):
    text = profit_text(row["growth"]) or "0"
    if row["start"] > 0:
        text += f" ({pct(row['growth'] / row['start'] * 100, sign=True)})"
    return text


def outside_text(row):
    bits = []
    if row["in"]:
        bits.append(f"вложено {money_text(row['in'])}")
    if row["out"]:
        bits.append(f"ушло {money_text(-row['out'])}")
    if row["fix"]:
        bits.append(f"поправки {profit_text(row['fix'])}")
    return " · ".join(bits)


async def show_capital(message, edit):
    ensure_snapshot()
    cap = capital()
    a = cap or assets()
    stock = f"🧩 Склад по закупке: {money_text(a['stock'])} ({a['stock_count']} шт.)"
    builds = f"🛠 Сборки, детали и расходы: {money_text(a['builds'])} ({a['builds_count']} шт.)"
    if cap is None:
        lines = ["💰 <b>Капитал</b>", "", stock, builds, "",
                 "Чтобы считать капитал, один раз введи, сколько денег у бизнеса на руках сейчас. "
                 "Дальше бот сам вычтет новые покупки и расходы и прибавит продажи."]
        rows = [[btn("▶️ Ввести деньги на руках", "capm:start")]]
    else:
        lines = [f"💰 <b>Капитал: {money_text(cap['total'])}</b>", "",
                 f"💵 Деньги на руках: <b>{money_text(cap['cash'])}</b>"]
        if cap["owed"]:
            lines.append(f"💳 Мне должны: <b>{money_text(cap['owed'])}</b>")
        lines += [stock, builds]
        if cap["cash"] < 0:
            lines.append("⚠️ Денег меньше нуля: пересчитай и нажми «✏️ Поправить сумму» "
                         "или запиши вложение.")
        month = capital_months()[-1]
        lines += ["", f"📈 {month_title(month['month'])}, рост с {day_text(month['day'])}: "
                      f"<b>{growth_text(month)}</b>"]
        if outside_text(month):
            lines.append(f"<i>Отдельно от роста: {outside_text(month)}</i>")
        if month["biz"]:
            lines.append(f"🧾 Расходы бизнеса: {money_text(month['biz'])} <i>(в росте уже вычтены)</i>")
        if month["srv"]:
            lines.append(f"🔧 Доход за работу: {money_text(month['srv'])} <i>(в росте уже учтён)</i>")
        rows = [
            [btn("🧾 Расход бизнеса", "capm:biz")],
            [btn("➖ Личная трата", "capm:out"), btn("➕ Вложение", "capm:in")],
            [btn("✏️ Поправить сумму", "capm:fix")],
            [btn("📒 Движения денег", "capl"), btn("📆 По месяцам", "caph")],
        ]
    business, own = owed()
    if own:
        lines += ["", f"🤝 Лично мне должны: {money_text(own)} <i>(не в капитале)</i>"]
    if business or own:
        rows.append([btn("💳 Кто должен", "dt:list")])
    if a["no_price"]:
        lines.append(f"<i>Записей без цены закупки: {a['no_price']}, считаются за 0</i>")
    rows.append([btn(f"🐌 Залежалось (от {stale_days()} дн.)", "stale")])
    rows.append([btn(f"🎯 Целевая маржа: {pct(target_margin())}", "capm:margin")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.message(Command("capital"))
async def cmd_capital(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_capital(message, edit=False)


@dp.callback_query(F.data == "cap")
async def cb_capital(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_capital(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("capm:"))
async def cb_money_ask(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    kind = cb.data.split(":")[1]
    cap = capital()
    if kind != "margin" and (kind == "start") != (cap is None):
        await cb.answer("Кнопка устарела", show_alert=True)
        await show_capital(cb.message, edit=True)
        return
    cash = f"Сейчас на руках: {money_text(cap['cash'])}\n\n" if cap else ""
    note = "Можно сразу с пометкой.\n<i>Например: 200 на ремонт машины</i>"
    text = {
        "start": "🏁 <b>Деньги на руках</b>\n\nСколько денег у бизнеса сейчас, без стоимости деталей? "
                 "Напиши число (0 тоже можно).\n<i>Например: 1200</i>",
        "biz": f"🧾 <b>Расход бизнеса</b>\n{cash}Такси, доставка, инструменты: уменьшает рост капитала.\n"
               "Сколько потратил? Можно сразу с пометкой.\n<i>Например: такси 20</i>",
        "out": f"➖ <b>Личная трата</b>\n{cash}Сколько денег ушло? {note}",
        "in": f"➕ <b>Вложение</b>\n{cash}Сколько денег пришло? {note}",
        "fix": f"✏️ <b>Поправить сумму</b>\n{cash}Сколько денег на руках на самом деле? "
               "Разницу бот запишет как поправку.\n<i>Например, если добавил деталь, "
               "которую купил ещё до начала учёта денег.</i>",
        "margin": f"🎯 <b>Целевая маржа</b>\nСейчас: {pct(target_margin())}\n\n"
                  "Под неё бот подсказывает цену продажи. Маржа — доля прибыли в цене: "
                  "купил за 50, продал за 75, маржа 33%.\nНапиши процент от 1 до 90.",
    }.get(kind)
    if text is None:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.set_state(MoneyForm.waiting)
    await state.update_data(kind=kind, prompt_id=cb.message.message_id)
    await show(cb.message, text, kb([[btn("❌ Отмена", "cap")]]), True)
    await cb.answer()


def record_money(kind, amount, note):
    """Записывает личную трату (out), расход бизнеса (biz), вложение (in)
    или доход за работу (srv). Возвращает текст ошибки или None."""
    cap = capital()
    if cap is None:
        return "Сначала введи деньги на руках в разделе «💰 Капитал»."
    if kind in ("out", "biz") and amount > cap["cash"]:
        return (f"На руках только {money_text(cap['cash'])}. Напиши сумму поменьше "
                "или сначала поправь деньги на руках.")
    ensure_snapshot()  # если начался новый месяц, запомнить капитал до этого движения
    add_money(kind, amount if kind in ("in", "srv") else -amount, note)
    return None


@dp.message(MoneyForm.waiting, F.text, ~F.text.startswith("/"))
async def on_money(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    kind = data["kind"]
    if kind == "margin":
        value = parse_value(MARGIN_FIELD, "number", message.text.replace("%", ""))
        if value is None:
            await message.answer("Напиши процент от 1 до 90, например 25.")
            return
        set_setting("target_margin", value)
    else:
        parsed = parse_money(message.text) or parse_note_money(message.text)
        if parsed is None or (kind in ("in", "out", "biz") and parsed[0] <= 0):
            await message.answer("Не понял сумму 🤔 Напиши число, например 200.")
            return
        amount, note = parsed
        cap = capital()
        if kind == "start":
            start_money(amount)
        elif kind in ("in", "out", "biz"):
            error = record_money(kind, amount, note)
            if error:
                await message.answer(error)
                return
        elif cap is not None and round(amount - cap["cash"], 2):
            ensure_snapshot()
            add_money("fix", amount - cap["cash"], note)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_capital(message, edit=False)


def money_line(move):
    amount = money_text(move["amount"]) if move["kind"] == "start" else profit_text(move["amount"])
    return f"{MONEY_KINDS[move['kind']]}: {amount}" + (f" · {move['note']}" if move["note"] else "")


def removable_moves():
    """Движения, которые можно изменить или удалить. С 0.98 и за прошлые месяцы: капитал пересчитается."""
    return [m for m in list_money() if m["kind"] in MONEY_REMOVABLE]


async def show_money_moves(message, edit, page=0):
    ensure_snapshot()
    moves = [m for m in list_money() if m["kind"] in MONEY_KINDS]
    part, nav = page_rows(moves, page, "mv:list")
    lines = ["📒 <b>Движения денег</b>", "<i>Покупки и продажи бот учитывает сам, здесь их нет.</i>", ""]
    lines += [f"{date_text(m['created_at'])} · {esc(money_line(m))}" for m in part]
    rows = [[btn(cut(f"✏️ {day_text(m['created_at'])[:5]} {money_line(m)}", 100), f"mv:card:{m['id']}")]
            for m in part if m["kind"] in MONEY_REMOVABLE]
    if rows:
        lines += ["", "Ошибка? Нажми на движение, чтобы изменить или удалить его."]
    await show(message, "\n".join(lines), kb(rows + nav + [[btn("⬅️ Назад", "cap")]]), edit)


@dp.callback_query(F.data == "capl")
async def cb_money_moves(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_money_moves(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("capd:") | F.data.startswith("capdok:"))
async def cb_money_delete(cb: CallbackQuery):
    action, move_id = cb.data.split(":")
    move = get_move(int(move_id))
    if move is None:
        await cb.answer("Этого движения уже нет", show_alert=True)
        return
    if action == "capd":
        await show(cb.message, f"Удалить движение?\n{esc(money_line(move))}\n\nДеньги на руках пересчитаются."
                   + (" Рост того месяца и капитал следующих тоже." if is_past_move(move) else ""),
                   kb([[btn("🗑 Да, удалить", f"capdok:{move_id}"), btn("Отмена", f"mv:card:{move_id}")]]), True)
        await cb.answer()
        return
    delete_move(move)
    await cb.answer("Удалено")
    await show_money_moves(cb.message, edit=True)


@dp.callback_query(F.data == "caph")
async def cb_capital_months(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    ensure_snapshot()
    months = capital_months() if money_started() else []
    lines = ["📆 <b>Капитал по месяцам</b>",
             "<i>Рост без вложений, взятых денег и поправок.</i>"]
    for row in reversed(months[-12:]):
        lines += ["", f"<b>{month_title(row['month'])}</b>: {growth_text(row)}",
                  f"{money_text(row['start'])} → {money_text(row['end'])}"]
        if row["biz"]:
            lines.append(f"🧾 расходы бизнеса {money_text(row['biz'])}")
        if row["srv"]:
            lines.append(f"🔧 доход за работу {money_text(row['srv'])}")
        if outside_text(row):
            lines.append(outside_text(row))
    if not months:
        lines += ["", "Пока пусто: сначала введи деньги на руках."]
    await show(cb.message, "\n".join(lines), kb([[btn("⬅️ Назад", "cap")]]), True)
    await cb.answer()


# --- залежавшееся -------------------------------------------------------------
def stale_items():
    """(дней, сумма, подпись, кнопка) для деталей и сборок старше порога, самые старые первыми,
    и сколько записей на складе без даты поступления."""
    limit, items, undated = stale_days(), [], 0
    for cat_key in CATEGORIES:
        for p in list_parts(cat_key):
            days = part_days(p)
            if days is None:
                undated += 1
            elif days >= limit:
                items.append((days, part_price(p) or 0, part_label(p), cat_key, f"view:{p['id']}"))
    for b in list_builds():
        parts = build_parts(b["id"])
        days = build_days(b, parts)
        if days is not None and days >= limit:
            costs = build_costs(b["id"], parts)
            items.append((days, costs["parts"] + costs["expenses"], b["name"], None, f"bld:{b['id']}"))
    return sorted(items, key=lambda i: -i[0]), undated


async def show_stale(message, edit):
    items, undated = stale_items()
    lines = [f"🐌 <b>Залежалось: {stale_days()} дн. и больше</b>", ""]
    if items:
        lines += [f"Позиций: {len(items)}", f"В них денег: <b>{money_text(sum(i[1] for i in items))}</b>"]
        if len(items) > HISTORY_LIMIT:
            lines.append(f"<i>Показаны {HISTORY_LIMIT} самых старых.</i>")
    else:
        lines.append("Ничего не залежалось 👍")
    if undated:
        lines.append(f"<i>Без даты поступления: {undated}, их срок неизвестен.</i>")
    rows = []
    for days, cost, label, cat_key, data in items[:HISTORY_LIMIT]:
        text = f"{days} дн. · {label} · {money_text(cost)}"
        rows.append([icon_btn(cat_key, text, data) if cat_key else btn(f"🛠 {text}", data)])
    rows.append([btn(f"• {n} дн." if n == stale_days() else f"{n} дн.", f"staleset:{n}")
                 for n in STALE_CHOICES])
    rows.append([btn("⬅️ Назад", "cap")])
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.callback_query(F.data == "stale")
async def cb_stale(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_stale(cb.message, edit=True)
    await cb.answer()


@dp.callback_query(F.data.startswith("staleset:"))
async def cb_stale_set(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    days = int(cb.data.split(":")[1])
    if days in STALE_CHOICES:
        set_setting("stale_days", days)
    await show_stale(cb.message, edit=True)
    await cb.answer()


# --- прибыль по покупкам целиком ------------------------------------------------
@dp.callback_query(F.data == "lots")
async def cb_lots(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    lots = list_lots()
    text = "🛒 <b>Покупки целиком</b>\n\n"
    text += "<i>Кнопка: дата · цена покупки → сколько уже вернулось</i>" if lots else "Пока ни одной."
    if len(lots) > HISTORY_LIMIT:
        text += f"\n<i>Показаны последние {HISTORY_LIMIT} из {len(lots)}.</i>"
    rows = []
    for lot in lots[:HISTORY_LIMIT]:
        day = day_text(lot["day"]) if lot["day"] else "без даты"
        rows.append([btn(f"{day} · {money_text(lot['price'])} → {money_text(lot_result(lot['id'])['revenue'])}",
                         f"lotinfo:{lot['id']}")])
    rows.append([btn("⬅️ Назад", "hist")])
    await show(cb.message, text, kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.startswith("lotinfo:"))
async def cb_lot_info(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    lot_id = int(cb.data.split(":")[1])
    if get_lot(lot_id) is None:
        await cb.answer("Не найдено", show_alert=True)
        return
    await show_lot_info(cb.message, lot_id, True)
    await cb.answer()


async def show_lot_info(message, lot_id, edit):
    lot = get_lot(lot_id)
    r = lot_result(lot["id"])
    lines = [f"🛒 <b>Покупка {day_text(lot['day']) if lot['day'] else 'без даты'} "
             f"за {money_text(lot['price'])}</b>", "",
             f"💵 Вернулось с продаж: {money_text(r['revenue'])} ({r['sold_count']:.0f} шт.)",
             f"📦 Ещё не продано по закупке: {money_text(r['left'])} ({r['left_count']:.0f} шт.)"]
    gone = round(lot["price"] - r["left"] - r["sold_cost"], 2)
    if gone > 0:
        lines.append(f"🗑 Удалено или цена изменена: {money_text(gone)}")
    lines.append("")
    if r["sold_count"]:
        lines += [f"📈 Прибыль по проданному: <b>{profit_text(r['revenue'] - r['sold_cost']) or '0'}</b>",
                  margin_text(r["sold_cost"], r["revenue"])]
    rest = round(lot["price"] - r["revenue"], 2)
    lines.append(f"До окупаемости осталось: {money_text(rest)}" if rest > 0
                 else f"✅ Покупка окупилась, сверху {money_text(-rest)}")
    lines.append("<i>У деталей в проданных сборках выручка — их доля в цене сборки.</i>")
    if get_client(lot["seller_id"]):
        lines.insert(1, seller_line(lot["seller_id"]))
    await show(message, "\n".join(lines), kb([[seller_btn("l", lot_id, lot["seller_id"])], [btn("⬅️ К покупкам", "lots")]]), edit)


# ---------------------------------------------------------------------------
# РЕЗЕРВНАЯ КОПИЯ: файл базы присылается в Telegram и восстанавливается из него
# ---------------------------------------------------------------------------
def db_snapshot():
    """Целостная копия базы (даже если в неё сейчас пишут) в виде байтов."""
    tmp = DATA_DIR / "warehouse.snapshot.db"
    with closing(db()) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
    data = tmp.read_bytes()
    tmp.unlink(missing_ok=True)
    return data


def backup_key(chat_id):
    """В settings: id закреплённого сообщения с копией базы в этом чате (у каждого своё)."""
    return f"backup_msg:{chat_id}"


async def update_pinned_backup(bot, chat_id):
    """Тихий режим (с 0.8): свежий файл базы заменяет файл в закреплённом сообщении.
    Новых сообщений нет. Если сообщение удалили — присылает и закрепляет новое,
    если открепили — закрепляет снова. Ошибки Telegram пробрасывает наверх."""
    stamp = now_dt()
    name = f"warehouse_{stamp.strftime('%Y-%m-%d_%H-%M')}.db"
    caption = (f"💾 <b>База на {stamp.strftime('%d.%m.%Y %H:%M')}</b>\n"
               f"Обновляется сама каждый день в {BACKUP_HOUR}:00.\n"
               "Восстановить: пришли этот файл боту с подписью /restore")
    file = BufferedInputFile(db_snapshot(), filename=name)
    saved = get_setting_text(backup_key(chat_id))
    if saved and saved.isdigit():
        edited = False
        try:
            await bot.edit_message_media(
                chat_id=chat_id, message_id=int(saved),
                media=InputMediaDocument(media=file, caption=caption))
            edited = True
        except TelegramBadRequest as e:
            # Сообщение удалили (или его уже нельзя менять) — делаем новое
            logging.info("Закреплённая копия в чате %s недоступна (%s), создаю новую", chat_id, e)
        if edited:
            try:
                chat = await bot.get_chat(chat_id)
                pinned = getattr(chat, "pinned_message", None)
                if pinned is None or pinned.message_id != int(saved):  # открепили — закрепляем снова
                    await bot.pin_chat_message(chat_id, int(saved), disable_notification=True)
            except TelegramBadRequest:
                logging.warning("Не получилось проверить закрепление копии в чате %s", chat_id)
            return
    sent = await bot.send_document(chat_id, file, caption=caption, disable_notification=True)
    set_setting(backup_key(chat_id), sent.message_id)
    await bot.pin_chat_message(chat_id, sent.message_id, disable_notification=True)
    # Telegram добавляет строку «бот закрепил сообщение» — это следующее сообщение, убираем его
    try:
        await bot.delete_message(chat_id, sent.message_id + 1)
    except TelegramBadRequest:
        pass


BACKUP_TEXT = (
    "💾 <b>Резервная копия</b>\n\n"
    "Вся база (детали, сборки, история, настройки) — один файл.\n"
    "Он лежит в <b>закреплённом сообщении</b> вверху чата 📌 и каждый день в "
    f"{BACKUP_HOUR}:00 тихо заменяется свежим — без новых сообщений.\n\n"
    "<b>Восстановить:</b> пришли сюда файл <code>.db</code> из копии, а в подписи к файлу "
    "напиши <code>/restore</code>. Текущая база перед заменой сохранится.\n\n"
    "<b>Копии по дням</b> хранятся на сервере: к любой можно вернуться кнопкой ниже (только владелец)."
)


@dp.callback_query(F.data == "bk")
async def cb_backup_menu(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is not None:
        await cb.answer(NO_BACKUP_IN_TEST, show_alert=True)
        return
    await state.clear()
    await show(cb.message, BACKUP_TEXT,
               backup_menu(cb.message.chat.id), True)
    await cb.answer()


@dp.callback_query(F.data == "bksend")
async def cb_backup_send(cb: CallbackQuery, bot: Bot):
    if TEST_DB.get() is not None:
        await cb.answer(NO_BACKUP_IN_TEST, show_alert=True)
        return
    try:
        await update_pinned_backup(bot, cb.message.chat.id)
    except Exception:
        logging.exception("Не получилось обновить копию базы")
        await cb.answer("❌ Не получилось обновить копию. Попробуй ещё раз чуть позже.", show_alert=True)
        return
    await cb.answer("✅ Копия обновлена — она в закреплённом сообщении 📌")


@dp.message(Command("backup"))
async def cmd_backup(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await message.answer(NO_BACKUP_IN_TEST)
        return
    await state.clear()
    try:
        await update_pinned_backup(bot, message.chat.id)
        text = "✅ Копия базы обновлена — она в закреплённом сообщении 📌"
    except Exception:
        logging.exception("Не получилось обновить копию базы")
        text = "❌ Не получилось обновить копию базы. Попробуй ещё раз чуть позже."
    await message.answer(text + "\n\n" + home_text(), reply_markup=main_menu())


@dp.message(F.document, F.caption, F.caption.startswith("/restore"))
async def on_restore(message: Message, state: FSMContext, bot: Bot):
    if TEST_DB.get() is not None:
        await message.answer(NO_BACKUP_IN_TEST)
        return
    await state.clear()
    if not is_owner(message.from_user.id):
        await message.answer("Восстановить базу может только владелец бота (первый id в OWNER_ID).")
        return
    if message.document.file_size and message.document.file_size > 50 * 1024 * 1024:
        await message.answer("Файл слишком большой для базы склада.")
        return
    incoming = DATA_DIR / "warehouse.incoming.db"
    await bot.download(message.document, destination=incoming)
    try:
        with closing(sqlite3.connect(incoming)) as test:
            tables = {r[0] for r in test.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            parts = test.execute("SELECT COUNT(*) FROM parts").fetchone()[0] if "parts" in tables else None
    except sqlite3.DatabaseError:
        tables, parts = set(), None
    if parts is None or "builds" not in tables:
        incoming.unlink(missing_ok=True)
        await message.answer("Это не похоже на базу склада 🤔 Пришли файл .db из резервной копии.")
        return
    keep = swap_base(incoming)
    incoming.unlink(missing_ok=True)
    await message.answer(f"✅ База восстановлена: деталей в ней {parts}.\n"
                         f"Прежняя база сохранена: «💾 Резервная копия» → «🕓 Вернуться к дате», {copy_text(keep)}.")
    await message.answer(home_text(), reply_markup=main_menu())


async def daily_backup_once(bot):
    """Обновляет закреплённую копию у каждого пользователя. Если у кого-то не вышло,
    пишет ему обычное сообщение (если и это не выходит — только в лог)."""
    for chat_id in ALLOWED_IDS:
        try:
            await update_pinned_backup(bot, chat_id)
        except Exception:
            logging.exception("Не получилось обновить ежедневную копию в чате %s", chat_id)
            try:
                await bot.send_message(
                    chat_id, "⚠️ Не получилось обновить ежедневную копию базы. "
                             "Нажми «💾 Резервная копия» → «🔄 Обновить копию сейчас».")
            except Exception:
                logging.exception("Не получилось и предупредить чат %s", chat_id)


async def daily_backup(bot):
    """Раз в день в BACKUP_HOUR обновляет закреплённые копии. Не дублирует после перезапуска."""
    while True:
        try:
            ensure_snapshot()  # в начале месяца запомнить капитал
        except Exception:
            logging.exception("Не получилось запомнить капитал за месяц")
        try:
            auto_copy()
        except Exception:
            logging.exception("Не получилось сделать копию базы на сервере")
        try:
            now = now_dt()
            today = now.date().isoformat()
            if ALLOWED_IDS and now.hour >= BACKUP_HOUR and get_setting_text("last_backup") != today:
                set_setting("last_backup", today)  # сразу: при ошибке не повторять каждые 10 минут
                await daily_backup_once(bot)
        except Exception:
            logging.exception("Ошибка ежедневной копии")
        await asyncio.sleep(600)


# ---------------------------------------------------------------------------
# КЛИЕНТЫ (с 0.96): кто купил, как связаться, откуда пришёл, с чем обращался
# Покупка — продажа с client_id (parts или builds). Обращение — строка в appeals, у него может быть
# доход за работу (money, kind "srv"). Все кнопки раздела начинаются с «k:».
# ---------------------------------------------------------------------------
CONTACT_KINDS = {"phone": ("📞", "Телефон"), "tg": ("✈️", "Telegram"), "fb": ("📘", "Facebook"), "other": ("💬", "Другое")}
CLIENT_SOURCES = ["Facebook Marketplace", "MyMarket.ge", "Unlim.ge", "Знакомые", "Telegram-барахолка"]
APPEAL_REASONS = ["❓ Вопрос", "🔧 Ремонт", "⬆️ Апгрейд", "🛡 Гарантия"]
CLIENTS_PAGE = 10


class ClientForm(StatesGroup):
    waiting = State()  # какой ответ ждём, лежит в step: name/contact/source/note/reason/anote/amoney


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
    move = get_move(appeal["money_id"]) if appeal["money_id"] else None
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM appeals WHERE id = ?", (appeal["id"],))
    if move:
        delete_move(move)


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


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} {one}"
    return f"{n} {few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many}"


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


# --- экраны ---
def client_button(s, data):
    label = s["client"]["name"]
    if s["sales"]:
        label += " · " + plural(len(s["sales"]), "покупка", "покупки", "покупок")
    if s["owed"] + s["own"] > 0:
        label += f" · 💳 {money_text(s['owed'] + s['own'])}"
    return btn(f"{'🏪' if is_only_seller(s) else '👤'} {label} · {day_text(s['last'])}", data)


def page_rows(items, page, prefix):
    """Кусок списка для страницы и кнопки ◀ ▶."""
    pages = max(1, math.ceil(len(items) / CLIENTS_PAGE))
    page = min(max(page, 0), pages - 1)
    nav = []
    if page > 0:
        nav.append(btn("◀", f"{prefix}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("▶", f"{prefix}:{page + 1}"))
    return items[page * CLIENTS_PAGE:(page + 1) * CLIENTS_PAGE], ([nav] if nav else [])


async def show_clients(message, edit, page=0):
    stats = sorted((s for s in client_stats().values() if s["is_client"]), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    lines = ["👥 <b>Клиенты</b>"]
    if stats:
        lines += [f"Всего: {len(stats)} · купили повторно: {sum(s['days'] > 1 for s in stats)}", "",
                  "<i>Сверху те, с кем общался последними. Найти клиента можно и сообщением: "
                  "имя или часть номера.</i>"]
    else:
        lines += ["", "Пока никого нет. Добавь первого клиента или укажи покупателя при продаже."]
    part, nav = page_rows(stats, page, "k:list")
    rows = [[btn("➕ Новый клиент", "k:new")]]
    extra = [btn("💳 Кто должен", "dt:list")] if any(s["owed"] or s["own"] for s in stats) else []
    rows += ([extra] if extra else []) + [[client_button(s, f"k:card:{s['client']['id']}")] for s in part] + nav
    if stats:
        rows.append([btn("📊 Откуда приходят", "k:stat")])
    rows.append([btn("⬅️ Назад", "home")])
    await show(message, "\n".join(lines), kb(rows), edit)


def client_events(s):
    """Покупки и обращения одной лентой: (когда, строка, данные кнопки)."""
    out = [(str(x["at"]), f"💵 {x['title']} → {money_text(x['price'])}",
            ("f:view:" if x["key"][0] == "p" else "f:bld:") + x["key"][2:]) for x in s["sales"]]
    for a in s["appeals"]:
        text = a["reason"] + (f": {a['note']}" if a["note"] else "")
        out.append((a["created_at"], text + (f" (+{money_text(a['paid'])})" if a["paid"] else ""), f"k:app:{a['id']}"))
    for d in s["debts"]:
        note = f": {d['note']}" if d["note"] else ""
        own = "личный долг" if d["kind"] == "own" else "долг"
        out.append((d["created_at"], f"💳 Записан {own} {money_text(d['amount'])}{note}", f"dt:card:{d['id']}"))
    with closing(db()) as conn:
        pays = [dict(r) for r in conn.execute("SELECT p.* FROM debt_pays p JOIN debts d ON d.id = p.debt_id "
                                              "WHERE d.client_id = ? ORDER BY p.id DESC", (s["client"]["id"],))]
    out += [(p["created_at"], f"💥 Долг списан: {money_text(p['amount'])}" if p["lost"] else
             f"✅ Вернули долг: {money_text(p['amount'])}", f"dt:card:{p['debt_id']}") for p in pays]
    out += [(c["created_at"], cancel_text(c), "hc:0") for c in s["cancels"]]
    return sorted(out, key=lambda e: e[0], reverse=True)


def cut(text, size):
    return text if len(text) <= size else text[:size - 1] + "…"


async def show_client(message, client_id, edit):
    s = client_stats().get(client_id)
    if s is None:
        await show(message, "Клиент не найден (возможно, уже удалён).", kb([[btn("⬅️ К клиентам", "k:list:0")]]), edit)
        return
    c, only_seller = s["client"], is_only_seller(s)
    lines = [f"{'🏪' if only_seller else '👤'} <b>{esc(c['name'])}</b>"] + [esc(contact_text(x)) for x in c["contacts"]]
    if c["source"]:
        lines.append(f"📍 Откуда: {esc(c['source'])}")
    if c["note"]:
        lines.append(f"📝 {esc(c['note'])}")
    if s["owed"]:
        lines.append(f"💳 Долг бизнесу: <b>{money_text(s['owed'])}</b>")
    if s["own"]:
        lines.append(f"🤝 Долг лично тебе: <b>{money_text(s['own'])}</b> <i>(в капитал не входит)</i>")
    reminders = list_reminders("r.status != 'done' AND r.client_id = ?", client_id)
    lines += [f"📅 {plan_when(r)}: {esc(cut(r['text'], 80))}" for r in reminders[:3]]
    if s["is_seller"]:
        lines += ["", f"🛒 Куплено у него: {buys_text(s)}" if s["buys"] else
                  "🛒 Пока ничего не куплено. Продавца можно указать в карточке детали или у покупки целиком."]
    if only_seller:
        rows = [[btn(f"🛒 Что куплено ({len(s['buys'])})", f"sl:buys:{client_id}:0")]] if s["buys"] else []
        rows.append([btn("📅 Запланировать", f"rm:new:{client_id}")]
                    + ([btn("🔀 Объединить", f"k:merge:{client_id}:0")] if len(all_clients()) > 1 else []))
        if reminders:
            rows.append([btn(f"📅 Планы ({len(reminders)})", f"rm:list:{client_id}")])
        rows.append([btn("✏️ Изменить", f"k:edit:{client_id}"), btn("⬅️ К продавцам", "sl:list:0")])
        await show(message, "\n".join(lines), kb(rows), edit)
        return
    lines += ["", f"💵 Покупок: {len(s['sales'])}" + (f" · на {money_text(s['bought'])}" if s["sales"] else "")]
    counts = defaultdict(int)
    for a in s["appeals"]:
        counts[a["reason"]] += 1
    top = sorted(counts.items(), key=lambda x: -x[1])[:5]
    lines.append(f"💬 Обращений: {len(s['appeals'])}"
                 + (" (" + ", ".join(f"{esc(r)} {n}" for r, n in top) + ")" if top else ""))
    if s["sales"] or s["paid"]:
        lines.append(f"📈 Заработал: <b>{profit_text(s['earned']) or '0'}</b>"
                     + (f", из них за работу {money_text(s['paid'])}" if s["paid"] else ""))
    events = client_events(s)
    if events:
        lines += ["", "🕓 <b>История</b>"]
        lines += [f"{day_text(at)} {esc(cut(text, 120))}" for at, text, _ in events[:8]]
    rows = []
    today = now_dt().date().isoformat()
    for x in s["sales"][:1]:  # только что продал: отсюда можно отметить долг и гарантию
        if str(x["at"])[:10] == today:
            rows.append([btn(cut(f"💵 {x['title']} за {money_text(x['price'])}: оплата, гарантия", 60), f"k:sale:{x['key']}")])
    debt_row = [btn("✅ Долг вернули", f"dt:cl:{client_id}")] if s["owed"] or s["own"] else []
    rows.append(debt_row + [btn("💳 Записать долг", f"dt:new:{client_id}")])
    rows.append([btn("📅 Запланировать", f"rm:new:{client_id}"), btn("➕ Обращение", f"k:ask:{client_id}")])
    if reminders:
        rows.append([btn(f"📅 Планы ({len(reminders)})", f"rm:list:{client_id}")])
    link = [btn("🔗 Привязать продажу", f"k:sales:{client_id}:0")]
    if len(all_clients()) > 1:
        link.append(btn("🔀 Объединить", f"k:merge:{client_id}:0"))
    rows.append(link)
    if s["buys"]:
        rows.append([btn(f"🛒 Что куплено у него ({len(s['buys'])})", f"sl:buys:{client_id}:0")])
    if events:
        rows.append([btn(f"🕓 Открыть историю ({len(events)})", f"k:hist:{client_id}:0")])
    rows.append([btn("✏️ Изменить", f"k:edit:{client_id}"), btn("⬅️ К клиентам", "k:list:0")])
    await show(message, "\n".join(lines), kb(rows), edit)


async def client_ask(message, state, step, text, rows, edit, **data):
    """Задаёт вопрос и ждёт ответ текстом. Прежний недописанный вопрос забывается."""
    await state.clear()
    sent = await show(message, text, kb(rows), edit)
    await state.set_state(ClientForm.waiting)
    await state.update_data(step=step, prompt_id=sent.message_id, **data)


async def ask_client_name(message, state, edit, sale="", seller=""):
    """sale: чья это покупка. seller: «new» — просто продавец, «p:12» — сразу указать его у детали или покупки."""
    if seller:
        back = "sl:list:0" if seller == "new" else f"sl:who:{seller}:0"
        text = "🏪 <b>Новый продавец</b>\n\nКак называется лавка или как зовут человека?"
    else:
        back, text = f"k:who:{sale}" if sale else "k:list:0", "👤 <b>Новый клиент</b>\n\nКак зовут?"
    await client_ask(message, state, "name", text, [[btn("❌ Отмена", back)]], edit, sale=sale, seller=seller)


async def ask_contacts(message, state, client_id, new, edit):
    """new=1: шаг добавления нового клиента, 0: правка из карточки."""
    c = get_client(client_id)
    lines = [f"👤 <b>{esc(c['name'])}</b>", ""] + [esc(contact_text(x)) for x in c["contacts"]]
    lines.append("Добавить ещё контакт?" if c["contacts"] else "Как связаться?")
    lines.append("<i>Выбери кнопкой или сразу напиши: номер, @ник, имя в Facebook.</i>")
    rows = chunk([btn(f"{icon} {title}", f"k:ckind:{client_id}:{new}:{kind}")
                  for kind, (icon, title) in CONTACT_KINDS.items()], 2)
    rows += [[btn(f"🗑 {cut(contact_text(x), 40)}", f"k:cdel:{client_id}:{new}:{contact_key(x)}")] for x in c["contacts"]]
    if new and c["kind"] == "seller":  # откуда пришёл, у продавца не спрашиваем
        rows.append([btn("✅ Готово" if c["contacts"] else "Пропустить", f"k:card:{client_id}")])
    elif new:
        rows.append([btn("➡️ Дальше" if c["contacts"] else "Пропустить", f"k:src:{client_id}")])
    else:
        rows.append([btn("✅ Готово", f"k:card:{client_id}")])
    await client_ask(message, state, "contact", "\n".join(lines), rows, edit, client_id=client_id, new=new, kind=None)


async def ask_source(message, state, client_id, edit):
    rows = chunk([btn(x, f"k:srcset:{client_id}:{text_key(x)}") for x in CLIENT_SOURCES + custom_sources()], 2)
    rows.append([btn("Пропустить", f"k:card:{client_id}")])
    await client_ask(message, state, "source",
                     f"👤 <b>{esc(get_client(client_id)['name'])}</b>\n\nОткуда пришёл в первый раз?\n"
                     "<i>Нет в списке? Напиши свой вариант, он запомнится и станет кнопкой.</i>",
                     rows, edit, client_id=client_id)


def appeal_head(appeal):
    client = get_client(appeal["client_id"])
    return f"💬 <b>{esc(client['name'] if client else '—')}</b> · {esc(appeal['reason'])}"


async def ask_appeal_note(message, state, appeal_id, edit):
    await client_ask(message, state, "anote",
                     f"{appeal_head(get_appeal(appeal_id))}\n\nЧто случилось или что спросил? Напиши коротко.",
                     [[btn("Пропустить", f"k:amoney:{appeal_id}")], [btn("❌ Не записывать", f"k:adelok:{appeal_id}")]],
                     edit, appeal_id=appeal_id)


async def ask_appeal_money(message, state, appeal_id, edit):
    appeal = get_appeal(appeal_id)
    if not money_started() or appeal["paid"]:  # записать доход некуда или он уже записан
        await state.clear()
        await show_client(message, appeal["client_id"], edit)
        return
    await client_ask(message, state, "amoney",
                     f"{appeal_head(appeal)}\n\nВзял деньги за работу? Напиши сумму, например 50.",
                     [[btn("Нет, бесплатно", f"k:card:{appeal['client_id']}")]], edit, appeal_id=appeal_id)


async def ask_buyer(message, key):
    """Вопрос после продажи. Продажа уже записана, поэтому отвечать не обязательно."""
    sale = get_sale(key)
    rows = [[btn("👤 Выбрать клиента", f"k:pick:{key}:0")]] if all_clients() else []
    rows += [[btn("➕ Новый клиент", f"k:newfor:{key}")], [btn("🚶 Неизвестный", f"k:buyer:{key}:0")],
             [btn("📅 Продал не сегодня", f"se:day:{key}")]]
    await show(message, f"✅ Продано: <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n\nКому?", kb(rows), False)


def buyer_line(client_id):
    client = get_client(client_id)
    return f"👤 Покупатель: {esc(client['name']) if client else 'неизвестен'}"


def buyer_rows(key, client_id):
    """Кнопки покупателя в карточке продажи."""
    client = get_client(client_id)
    if client is None:
        return [[btn("🔗 Указать покупателя", f"k:who:{key}")]]
    return [[btn(f"👤 {cut(client['name'], 30)}", f"k:card:{client['id']}"), btn("🔄 Сменить покупателя", f"k:who:{key}")]]


# --- кнопки ---
def client_cb(action, args=""):
    """Фильтр кнопки раздела: k:<action> и точный вид остального. Чужое уйдёт в «Кнопка устарела»."""
    return F.data.regexp(rf"^k:{action}{args}$")


SALE_ARG = r":[pb]:\d+"
GONE = "Уже удалено. Открой раздел заново"


async def client_exists(cb, client_id):
    if get_client(client_id) is None:
        await cb.answer(GONE, show_alert=True)
        return False
    return True


async def sale_exists(cb, key):
    if get_sale(key) is None:
        await cb.answer("Этой продажи уже нет: её отменили или стёрли", show_alert=True)
        return False
    return True


@dp.message(Command("clients"))
async def cmd_clients(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_clients(message, edit=False)


@dp.callback_query(client_cb("list", r":\d+"))
async def cb_clients(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_clients(cb.message, True, int(cb.data.split(":")[2]))
    await cb.answer()


@dp.callback_query(client_cb("card", r":\d+"))
async def cb_client(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_client(cb.message, int(cb.data.split(":")[2]), edit=True)
    await cb.answer()


@dp.callback_query(client_cb("new"))
async def cb_client_new(cb: CallbackQuery, state: FSMContext):
    await ask_client_name(cb.message, state, edit=True)
    await cb.answer()


@dp.callback_query(client_cb("newfor", SALE_ARG))
async def cb_client_new_for(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if await sale_exists(cb, key):
        await ask_client_name(cb.message, state, edit=True, sale=key)
        await cb.answer()


@dp.callback_query(client_cb("ckind", r":\d+:[01]:\w+"))
async def cb_contact_kind(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, new, kind = cb.data.split(":")
    if not await client_exists(cb, int(client_id)):
        return
    text = {"phone": "📞 Напиши номер телефона.", "tg": "✈️ Напиши ник в Telegram, например @giorgi.",
            "fb": "📘 Напиши имя в Facebook или пришли ссылку."}.get(kind, "💬 Напиши, как связаться.")
    await client_ask(cb.message, state, "contact", text, [[btn("⬅️ Назад", f"k:cont:{client_id}:{new}")]], True,
                     client_id=int(client_id), new=int(new), kind=kind)
    await cb.answer()


@dp.callback_query(client_cb("cont", r":\d+:[01]"))
async def cb_contacts(cb: CallbackQuery, state: FSMContext):
    client_id, new = map(int, cb.data.split(":")[2:])
    if await client_exists(cb, client_id):
        await ask_contacts(cb.message, state, client_id, new, edit=True)
        await cb.answer()


@dp.callback_query(client_cb("cdel", r":\d+:[01]:\w+"))
async def cb_contact_delete(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, new, key = cb.data.split(":")
    client_id = int(client_id)
    if not await client_exists(cb, client_id):
        return
    contacts = get_client(client_id)["contacts"]
    update_client(client_id, "contacts", [x for x in contacts if contact_key(x) != key])
    await ask_contacts(cb.message, state, client_id, int(new), edit=True)
    await cb.answer("Контакт удалён")


@dp.callback_query(client_cb("src", r":\d+"))
async def cb_source(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if await client_exists(cb, client_id):
        await ask_source(cb.message, state, client_id, edit=True)
        await cb.answer()


@dp.callback_query(client_cb("srcset", r":\d+:\w+"))
async def cb_source_set(cb: CallbackQuery, state: FSMContext):
    _, _, client_id, key = cb.data.split(":")
    source = next((x for x in CLIENT_SOURCES + custom_sources() if text_key(x) == key), None)
    if not await client_exists(cb, int(client_id)):
        return
    if source is None:
        await cb.answer("Этого варианта уже нет в списке", show_alert=True)
        return
    await state.clear()
    update_client(int(client_id), "source", source)
    await show_client(cb.message, int(client_id), edit=True)
    await cb.answer("Сохранено")


@dp.callback_query(client_cb("edit", r":\d+"))
async def cb_client_edit(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    seller = is_only_seller(client_stats()[client_id])
    await show(cb.message, f"✏️ <b>{esc(get_client(client_id)['name'])}</b>\n\nЧто изменить?", kb([
        [btn("👤 Имя", f"k:name:{client_id}"), btn("📞 Контакты", f"k:cont:{client_id}:0")],
        ([] if seller else [btn("📍 Откуда пришёл", f"k:src:{client_id}")]) + [btn("📝 Заметка", f"k:note:{client_id}")],
        [btn("🗑 Удалить продавца" if seller else "🗑 Удалить клиента", f"k:del:{client_id}")],
        [btn("⬅️ Назад", f"k:card:{client_id}")]]), True)
    await cb.answer()


@dp.callback_query(client_cb("(?:name|note)", r":\d+"))
async def cb_client_text(cb: CallbackQuery, state: FSMContext):
    _, step, client_id = cb.data.split(":")
    if not await client_exists(cb, int(client_id)):
        return
    c = get_client(int(client_id))
    text = (f"👤 Сейчас: <b>{esc(c['name'])}</b>\n\nНапиши новое имя." if step == "name" else
            f"📝 Заметка: {esc(c['note']) or 'пусто'}\n\nНапиши новую. Чтобы стереть, отправь минус: -")
    await client_ask(cb.message, state, step, text, [[btn("❌ Отмена", f"k:card:{client_id}")]], True,
                     client_id=int(client_id))
    await cb.answer()


@dp.callback_query(client_cb("(?:del|delok)", r":\d+"))
async def cb_client_delete(cb: CallbackQuery, state: FSMContext):
    _, action, client_id = cb.data.split(":")
    client_id = int(client_id)
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    s = client_stats()[client_id]
    if action == "delok":
        delete_client(client_id)
        await (show_sellers if is_only_seller(s) else show_clients)(cb.message, True)
        await cb.answer("Продавец удалён" if is_only_seller(s) else "Клиент удалён")
        return
    waiting = list_reminders("r.status != 'done' AND r.client_id = ?", client_id)
    await show(cb.message, f"Удалить {'продавца' if is_only_seller(s) else 'клиента'} «{esc(s['client']['name'])}»? Это нельзя отменить.\n\n"
               + ("" if is_only_seller(s) else f"• Обращения удалятся: {len(s['appeals'])}.\n"
                  f"• Продажи останутся ({len(s['sales'])}), покупатель станет неизвестным.\n")
               + (f"• Купленные у него детали останутся ({buys_text(s)}), но продавец у них сотрётся.\n" if s["buys"] else "")
               + (f"• ⚠️ <b>Долг бизнесу {money_text(s['owed'])} не возвращён.</b> Он спишется, капитал уменьшится. "
                  "Если деньги вернули, сначала отметь это.\n" if s["owed"] else "")
               + (f"• ⚠️ <b>Личный долг {money_text(s['own'])} не возвращён.</b> Запись о нём пропадёт.\n" if s["own"] else "")
               + (f"• Планы с ним удалятся: {len(waiting)}.\n" if waiting else "")
               + "• Наличка не изменится.",
               kb([[btn("🗑 Да, удалить", f"k:delok:{client_id}"), btn("Отмена", f"k:card:{client_id}")]]), True)
    await cb.answer()


@dp.callback_query(client_cb("hist", r":\d+:\d+"))
async def cb_client_history(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    s = client_stats()[client_id]
    part, nav = page_rows(client_events(s), page, f"k:hist:{client_id}")
    rows = [[btn(cut(f"{day_text(at)} {text}", 100), data)] for at, text, data in part] + nav
    rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}")])
    await show(cb.message, f"🕓 <b>История</b> · {esc(s['client']['name'])}\n\n"
               "<i>Нажми на строку, чтобы открыть продажу или обращение.</i>", kb(rows), True)
    await cb.answer()


# --- обращения ---
@dp.callback_query(client_cb("ask", r":\d+"))
async def cb_appeal_new(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if not await client_exists(cb, client_id):
        return
    rows = chunk([btn(r, f"k:why:{client_id}:{i}") for i, r in enumerate(APPEAL_REASONS)], 2)
    rows.append([btn("❌ Отмена", f"k:card:{client_id}")])
    await client_ask(cb.message, state, "reason",
                     f"💬 <b>{esc(get_client(client_id)['name'])}</b>\n\nС чем обратился?\n"
                     "<i>Нет в списке? Напиши причину своими словами.</i>", rows, True, client_id=client_id)
    await cb.answer()


@dp.callback_query(client_cb("why", r":\d+:\d"))
async def cb_appeal_reason(cb: CallbackQuery, state: FSMContext):
    client_id, index = map(int, cb.data.split(":")[2:])
    data = await state.get_data()
    # Обращение создаётся здесь, поэтому второе нажатие той же кнопки не должно создать ещё одно
    if data.get("step") != "reason" or data.get("client_id") != client_id or index >= len(APPEAL_REASONS):
        await cb.answer("Кнопка устарела. Открой клиента и нажми «➕ Обращение»", show_alert=True)
        return
    if await client_exists(cb, client_id):
        await ask_appeal_note(cb.message, state, add_appeal(client_id, APPEAL_REASONS[index]), edit=True)
        await cb.answer()


@dp.callback_query(client_cb("(?:app|amoney|adel|adelok)", r":\d+"))
async def cb_appeal(cb: CallbackQuery, state: FSMContext):
    _, action, appeal_id = cb.data.split(":")
    appeal = get_appeal(int(appeal_id))
    if appeal is None:
        await cb.answer(GONE, show_alert=True)
        return
    if action == "amoney":
        await ask_appeal_money(cb.message, state, appeal["id"], edit=True)
        await cb.answer()
        return
    await state.clear()
    back = btn("⬅️ К клиенту", f"k:card:{appeal['client_id']}")
    if action == "adelok":
        delete_appeal(appeal)
        await show_client(cb.message, appeal["client_id"], edit=True)
        await cb.answer("Обращение удалено")
    elif action == "adel":
        paid = ""
        if appeal["paid"]:
            move = get_move(appeal["money_id"])
            paid = "\nДоход за работу тоже удалится" + (
                ", рост прошлого месяца пересчитается." if move and is_past_move(move) else ".")
        await show(cb.message, f"Удалить обращение?\n{appeal_head(appeal)}{paid}",
                   kb([[btn("🗑 Да, удалить", f"k:adelok:{appeal['id']}"), btn("Отмена", f"k:app:{appeal['id']}")]]), True)
        await cb.answer()
    else:
        lines = [appeal_head(appeal), day_text(appeal["created_at"])]
        lines += [""] + ([esc(appeal["note"])] if appeal["note"] else ["<i>Без заметки</i>"])
        rows = []
        if appeal["paid"]:
            lines.append(f"\n🔧 За работу: <b>{money_text(appeal['paid'])}</b>")
        elif money_started():
            rows.append([btn("🔧 Записать деньги за работу", f"k:amoney:{appeal['id']}")])
        await show(cb.message, "\n".join(lines),
                   kb(rows + [[btn("🗑 Удалить обращение", f"k:adel:{appeal['id']}")], [back]]), True)
        await cb.answer()


# --- покупатель у продажи ---
@dp.callback_query(client_cb("who", SALE_ARG))
@dp.callback_query(client_cb("pick", SALE_ARG + r":\d+"))
async def cb_pick_buyer(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    key, page = ":".join(bits[2:4]), int(bits[4]) if len(bits) > 4 else 0
    if not await sale_exists(cb, key):
        return
    await state.clear()
    sale = get_sale(key)
    stats = sorted(client_stats().values(), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    part, nav = page_rows(stats, page, f"k:pick:{key}")
    rows = [[client_button(s, f"k:buyer:{key}:{s['client']['id']}")] for s in part] + nav
    rows += [[btn("➕ Новый клиент", f"k:newfor:{key}")], [btn("🚶 Неизвестный", f"k:buyer:{key}:0")]]
    await show(cb.message, f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n\nКто купил?", kb(rows), True)
    await cb.answer()


@dp.callback_query(client_cb("buyer", SALE_ARG + r":\d+"))
async def cb_set_buyer(cb: CallbackQuery, state: FSMContext):
    _, _, kind, item_id, client_id = cb.data.split(":")
    key, client_id = f"{kind}:{item_id}", int(client_id)
    if not await sale_exists(cb, key) or (client_id and not await client_exists(cb, client_id)):
        return
    debt = sale_debt(key)
    if not client_id and debt and debt["left"] > 0:
        await cb.answer("У продажи есть долг, его нельзя записать на неизвестного. Сначала закрой долг.", show_alert=True)
        return
    await state.clear()
    set_buyer(key, client_id or None)
    if client_id:
        await show_sale(cb.message, key, edit=True)
        await cb.answer("Продажа привязана")
        return
    sale = get_sale(key)
    await show(cb.message, f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n🚶 Покупатель неизвестен.\n\n"
               "<i>Указать его можно в любой момент в карточке продажи.</i>",
               kb([[btn("💵 Открыть продажу", ("view:" if kind == "p" else "bld:") + item_id)],
                   [btn("🏠 Главное меню", "home")]]), True)
    await cb.answer()


@dp.callback_query(client_cb("sales", r":\d+:\d+"))
async def cb_client_sales(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    sales = [s for s in list_sales() if s["client_id"] is None]
    part, nav = page_rows(sales, page, f"k:sales:{client_id}")
    rows = [[btn(cut(f"{day_text(s['at'])} {s['title']} → {money_text(s['price'])}", 100),
                 f"k:buyer:{s['key']}:{client_id}")] for s in part] + nav
    rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}")])
    text = "Выбери продажу. Здесь только те, где покупатель неизвестен." if sales else \
        "Продаж без покупателя нет."
    await show(cb.message, f"🔗 <b>{esc(get_client(client_id)['name'])}</b>\n\n{text}", kb(rows), True)
    await cb.answer()


# --- откуда приходят ---
async def show_sources(message):
    groups = defaultdict(lambda: {"count": 0, "bought": 0.0, "earned": 0.0})
    for s in client_stats().values():
        if not s["is_client"]:
            continue
        g = groups[s["client"]["source"] or "Не указано"]
        g["count"] += 1
        g["bought"] += s["bought"]
        g["earned"] += s["earned"]
    lines = ["📊 <b>Откуда приходят</b>"]
    for name, g in sorted(groups.items(), key=lambda x: (-x[1]["earned"], -x[1]["count"])):
        lines += ["", f"<b>{esc(name)}</b>: {plural(g['count'], 'клиент', 'клиента', 'клиентов')}",
                  f"Купили на {money_text(g['bought'])} · заработал {profit_text(g['earned']) or '0'}"]
    own = custom_sources()
    if own:
        lines += ["", "<i>Кнопкой 🗑 можно убрать свой вариант из списка. У клиентов он останется.</i>"]
    rows = [[btn(f"🗑 {x}", f"k:srcdel:{text_key(x)}")] for x in own] + [[btn("⬅️ К клиентам", "k:list:0")]]
    await show(message, "\n".join(lines), kb(rows), True)


@dp.callback_query(client_cb("stat"))
@dp.callback_query(client_cb("srcdel", r":\w+"))
async def cb_sources(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if cb.data != "k:stat":
        key = cb.data.split(":")[2]
        set_setting("client_sources", json.dumps([x for x in custom_sources() if text_key(x) != key], ensure_ascii=False))
    await show_sources(cb.message)
    await cb.answer()


# --- ответы текстом ---
@dp.message(ClientForm.waiting, F.text, ~F.text.startswith("/"))
async def on_client_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step, client_id, text = data["step"], data.get("client_id"), " ".join(message.text.split())
    if data.get("seller", "") not in ("", "new"):
        target, item_id = data["seller"].split(":")
        if not current_seller(target, int(item_id), message.chat.id)[0]:
            await state.clear()
            await message.answer("Этой детали или покупки уже нет.")
            return
    limit = {"name": 60, "contact": 100, "source": 40, "reason": 40}.get(step, 500)
    if not text or len(text) > limit:
        await message.answer(f"Слишком длинно: можно до {limit} символов. Напиши короче.")
        return
    appeal = get_appeal(data["appeal_id"]) if "appeal_id" in data else None
    gone = appeal is None if step in ("anote", "amoney") else client_id is not None and get_client(client_id) is None
    if gone:
        await state.clear()
        await message.answer(GONE)
        return
    money_id = None
    if step == "amoney":  # сначала проверяем ответ, чтобы при ошибке вопрос остался
        parsed = parse_money(text)
        if parsed is None:
            await message.answer("Не понял сумму 🤔 Напиши число, например 50, или нажми «Нет, бесплатно».")
            return
        if parsed[0] > 0:
            client = get_client(appeal["client_id"])
            error = record_money("srv", parsed[0], cut(f"{client['name']}, {appeal['reason']}", 80))
            if error:
                await message.answer(error)
                return
            money_id = list_money()[0]["id"]
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if step == "name" and client_id is None:
        same = any(c["name"].lower() == text.lower() for c in all_clients())
        seller = data.get("seller", "")
        client_id = add_client(text, "seller" if seller else "client")
        if data.get("sale") and get_sale(data["sale"]):
            set_buyer(data["sale"], client_id)
        if same:
            await message.answer("Такое имя уже есть. Добавил ещё одного: если это тот же человек, "
                                 "нажми «🔀 Объединить» в его карточке.")
        if ":" in seller:  # продавца добавляли прямо у детали: возвращаемся к ней
            await state.clear()
            set_seller(target, int(item_id), client_id, message.chat.id)
            await message.answer(f"🏪 Добавил продавца: {esc(text)}. Контакты и заметку можно вписать в «🏪 Продавцы».")
            await show_seller_target(message, target, int(item_id), edit=False)
            return
        await ask_contacts(message, state, client_id, 1, edit=False)
    elif step == "contact":
        contacts, new = get_client(client_id)["contacts"], [data.get("kind") or guess_contact(text), text]
        if new not in contacts:
            update_client(client_id, "contacts", contacts + [new])
        await ask_contacts(message, state, client_id, data["new"], edit=False)
    elif step == "reason":
        await ask_appeal_note(message, state, add_appeal(client_id, text), edit=False)
    elif step == "anote":
        update_appeal(appeal["id"], "note", text)
        await ask_appeal_money(message, state, appeal["id"], edit=False)
    else:
        if step == "amoney":
            client_id = appeal["client_id"]
            if money_id:
                update_appeal(appeal["id"], "money_id", money_id)
        elif step == "source":
            known = next((x for x in CLIENT_SOURCES + custom_sources() if x.lower() == text.lower()), None)
            if known is None:
                set_setting("client_sources", json.dumps(custom_sources() + [text], ensure_ascii=False))
            update_client(client_id, "source", known or text)
        else:
            update_client(client_id, step, "" if step == "note" and text == "-" else text)
        await state.clear()
        await show_client(message, client_id, edit=False)


# ---------------------------------------------------------------------------
# ДОЛГИ, ГАРАНТИЯ (с 0.97), ПЛАНЫ (с 0.99)
# Долг — строка в debts, возвраты — в debt_pays (lost=1: списан, не вернут). kind долга:
#   sale — заплатили не всё за продажу (sale_key), biz — дал из денег бизнеса: оба входят в капитал («Мне должны»);
#   own — личные деньги владельца: виден, но капитал, наличку и рост не меняет.
# Кнопки: dt: — долги, wr: — гарантия, rm: — планы, k:sale: — итог продажи.
# ---------------------------------------------------------------------------
DEBT_KINDS = {"sale": "💵 За продажу", "biz": "💼 Деньги бизнеса", "own": "🤝 Личные деньги"}
WARRANTY_TERMS = {"14d": "14 дней", "1m": "Месяц", "3m": "3 месяца"}
REMIND_DAYS = [(1, "Завтра"), (3, "3 дня"), (7, "Неделя"), (14, "2 недели"), (30, "Месяц")]
REMIND_RETRY = {}  # id плана -> когда пробовать снова, если Telegram не принял


class DeskForm(StatesGroup):
    waiting = State()  # step: paid/debt/whose/back/warr/ptext/pday/ptime/pedit/sprice/sday/move/copies


DEBT_SQL = ("SELECT d.*, COALESCE((SELECT SUM(amount) FROM debt_pays p WHERE p.debt_id = d.id AND p.lost = 0), 0) AS back, "
            "COALESCE((SELECT SUM(amount) FROM debt_pays p WHERE p.debt_id = d.id AND p.lost = 1), 0) AS lost FROM debts d ")


def list_debts(where="1", *args):
    with closing(db()) as conn:
        rows = [dict(r) for r in conn.execute(DEBT_SQL + f"WHERE {where} ORDER BY d.id DESC", args)]
    for d in rows:
        d["left"] = round(d["amount"] - d["back"] - d["lost"], 2)
    return rows


def get_debt(debt_id):
    return next(iter(list_debts("d.id = ?", debt_id)), None)


def sale_debt(key):
    return next(iter(list_debts("d.sale_key = ?", key)), None)


def owed():
    """(должны бизнесу, должны лично владельцу)."""
    debts = list_debts()
    return (round(sum(d["left"] for d in debts if d["kind"] != "own"), 2),
            round(sum(d["left"] for d in debts if d["kind"] == "own"), 2))


def add_debt(client_id, kind, amount, note="", sale_key=None):
    with closing(db()) as conn, conn:
        return conn.execute(
            "INSERT INTO debts (client_id, kind, amount, note, sale_key, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (client_id, kind, round(amount, 2), note, sale_key, now_text())).lastrowid


def pay_debt(debt_id, amount, lost=0):
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO debt_pays (debt_id, amount, lost, created_at) VALUES (?, ?, ?, ?)",
                     (debt_id, round(amount, 2), lost, now_text()))


def write_off_debt(debt):
    """Долг не вернут: наличка та же, капитал меньше. Личный долг капитала не касается."""
    if debt["left"] <= 0:
        return
    if debt["kind"] != "own" and money_started():
        ensure_snapshot()
        add_money("loss", -debt["left"], cut(f"долг не вернули: {debt_client(debt)}", 80))
    pay_debt(debt["id"], debt["left"], lost=1)


def delete_debt(debt_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM debt_pays WHERE debt_id = ?", (debt_id,))
        conn.execute("DELETE FROM debts WHERE id = ?", (debt_id,))


def debt_client(debt):
    client = get_client(debt["client_id"])
    return client["name"] if client else "неизвестный"


def cancel_sale(key):
    """Вызывается перед отменой продажи: убирает её долг и оставляет строку в истории.
    Возвращает, сколько клиент уже заплатил, если был долг, иначе None."""
    sale, debt = get_sale(key), sale_debt(key)
    with closing(db()) as conn, conn:
        conn.execute(
            "INSERT INTO cancels (client_id, title, price, sold_at, debt, warranty, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sale["client_id"], sale["title"], sale["price"], sale["at"], debt["left"] if debt else 0,
             sale["warranty"], now_text()))
    if debt is None:
        return None
    if debt["lost"] and money_started():  # списанное раньше: продажи нет, значит и потери нет
        ensure_snapshot()
        add_money("loss", debt["lost"], "списанный долг: продажа отменена")
    delete_debt(debt["id"])
    return round(sale["price"] - debt["left"] - debt["lost"], 2)


def detach_sale_debt(key):
    """Продажу стёрли из истории, а деньги клиент всё ещё должен."""
    with closing(db()) as conn, conn:
        conn.execute("UPDATE debts SET kind = 'biz', sale_key = NULL WHERE sale_key = ?", (key,))


def erase_note(key):
    debt = sale_debt(key)
    return (f"\n<i>Долг {money_text(debt['left'])} останется за клиентом: {esc(debt_client(debt))}.</i>"
            if debt and debt["left"] > 0 else "")


def list_cancels():
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM cancels ORDER BY id DESC")]


def cancel_text(c):
    bits = ([f"был долг {money_text(c['debt'])}"] if c["debt"] else []) \
        + ([f"гарантия до {day_text(c['warranty'])}"] if c["warranty"] else [])
    return f"↩️ Продажа отменена: {c['title']} за {money_text(c['price'])}" + (f" ({', '.join(bits)})" if bits else "")


# --- сроки ---
def add_months(day, months):
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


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


def warranty_end(start, term):
    return start + timedelta(days=14) if term == "14d" else add_months(start, int(term[0]))


def set_warranty(key, day):
    kind, item_id = key.split(":")
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE {'parts' if kind == 'p' else 'builds'} SET warranty = ? WHERE id = ?", (day, int(item_id)))


def warranty_line(day):
    left = (date.fromisoformat(day) - now_dt().date()).days
    if left < 0:
        return f"🛡 Гарантия закончилась {day_text(day)}"
    return f"🛡 Гарантия до {day_text(day)}, " + (f"ещё {left} дн." if left else "сегодня последний день")


def sale_extra_lines(sale):
    """Долг и гарантия в карточке продажи (пусто, если всё обычно)."""
    lines, debt = [], sale_debt(sale["key"])
    if debt and debt["left"] > 0:
        paid = sale["price"] - debt["left"] - debt["lost"]
        lines.append(f"💳 Долг: <b>{money_text(debt['left'])}</b> (заплачено {money_text(paid)})")
    elif debt and debt["lost"]:
        lines.append(f"💥 Долг списан: {money_text(debt['lost'])}")
    elif debt:
        lines.append(f"💳 Долг {money_text(debt['amount'])} возвращён")
    if sale["warranty"]:
        lines.append(warranty_line(sale["warranty"]))
    return lines


def sale_extra_rows(sale):
    debt, row = sale_debt(sale["key"]), []
    if debt:
        row.append(btn("✅ Долг вернули", f"dt:pay:{debt['id']}") if debt["left"] > 0
                   else btn("💳 Долг", f"dt:card:{debt['id']}"))
    elif get_client(sale["client_id"]) and sale["price"] > 0:
        row.append(btn("💳 Заплатили не всё", f"dt:sale:{sale['key']}"))
    return [row + [btn("🛡 Гарантия", f"wr:ask:{sale['key']}")],
            [btn("✏️ Изменить цену", f"se:price:{sale['key']}"), btn("📅 Другая дата", f"se:day:{sale['key']}")]]


async def show_sale(message, key, edit):
    """Итог продажи после вопроса «Кому?»."""
    sale = get_sale(key)
    extra = sale_extra_lines(sale)
    kind, item_id = key.split(":")
    row = [btn("💵 Открыть продажу", ("view:" if kind == "p" else "bld:") + item_id)]
    if get_client(sale["client_id"]):
        row.insert(0, btn("👤 К клиенту", f"k:card:{sale['client_id']}"))
    else:
        row.insert(0, btn("🔗 Указать покупателя", f"k:who:{key}"))
    await show(message, "\n".join(
        [f"✅ Продано: <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}",
         f"📅 {day_text(sale['at'])} · прибыль {profit_text(sale['price'] - sale['cost']) or '0'}",
         buyer_line(sale["client_id"]), ""]
        + (extra or ["Заплатили всё, гарантии нет."])), kb(sale_extra_rows(sale) + [row]), edit)


async def desk_ask(message, state, step, text, rows, edit, **data):
    await client_ask(message, state, step, text, rows, edit, **data)
    await state.set_state(DeskForm.waiting)


@dp.callback_query(client_cb("sale", SALE_ARG))
async def cb_sale(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if await sale_exists(cb, key):
        await state.clear()
        await show_sale(cb.message, key, edit=True)
        await cb.answer()


# --- гарантия ---
@dp.callback_query(F.data.regexp(r"^wr:(ask|own|14d|1m|3m|no):[pb]:\d+$"))
async def cb_warranty(cb: CallbackQuery, state: FSMContext):
    _, action, key = cb.data.split(":", 2)
    if not await sale_exists(cb, key):
        return
    sale = get_sale(key)
    back = [btn("⬅️ Назад", f"k:sale:{key}")]
    if action == "ask":
        await state.clear()
        rows = [[btn(title, f"wr:{term}:{key}") for term, title in WARRANTY_TERMS.items()],
                [btn("✏️ Свой срок", f"wr:own:{key}"), btn("Нет", f"wr:no:{key}")], back]
        now = warranty_line(sale["warranty"]) if sale["warranty"] else "🛡 Сейчас гарантии нет."
        await show(cb.message, f"💵 <b>{esc(sale['title'])}</b>\n{now}\n\nКакую гарантию даёшь? "
                               "<i>Срок считается со дня продажи.</i>", kb(rows), True)
    elif action == "own":
        await desk_ask(cb.message, state, "warr",
                       "🛡 Напиши срок гарантии: число дней, «2 месяца» или дату окончания, например 15.03.2027.",
                       [back], True, sale=key)
    else:
        await state.clear()
        start = sale_day(sale)
        end = warranty_end(start, action) if action in WARRANTY_TERMS else None
        set_warranty(key, end.isoformat() if end else None)
        await show_sale(cb.message, key, edit=True)
    await cb.answer()


def sale_day(sale):
    try:
        return date.fromisoformat(str(sale["at"])[:10])
    except ValueError:
        return now_dt().date()


# --- долги ---
def debt_line(d):
    note = f" · {d['note']}" if d["note"] else ""
    return f"{DEBT_KINDS[d['kind']]}: {money_text(d['left'])}{note}"


async def show_debt(message, debt_id, edit):
    d = get_debt(debt_id)
    lines = [f"💳 <b>Долг</b> · {esc(debt_client(d))}", "", DEBT_KINDS[d["kind"]] + (f" · {esc(d['note'])}" if d["note"] else ""),
             f"Было: {money_text(d['amount'])}  ({day_text(d['created_at'])})", f"Осталось: <b>{money_text(d['left'])}</b>"]
    if d["lost"]:
        lines.append(f"💥 Списано: {money_text(d['lost'])}")
    if d["kind"] == "own":
        lines.append("<i>В капитал бизнеса не входит.</i>")
    with closing(db()) as conn:
        pays = conn.execute("SELECT * FROM debt_pays WHERE debt_id = ? AND lost = 0 ORDER BY id DESC", (debt_id,)).fetchall()
    if pays:
        lines += ["", "Вернули:"] + [f"{day_text(p['created_at'])} · {money_text(p['amount'])}" for p in pays[:10]]
    rows = []
    if d["left"] > 0:
        rows += [[btn("✅ Долг вернули", f"dt:pay:{debt_id}")], [btn("💥 Не вернут, списать", f"dt:lost:{debt_id}")]]
    if pays and not d["lost"]:
        rows.append([btn("↩️ Убрать последний возврат", f"dt:undo:{debt_id}:{pays[0]['id']}")])
    if not d["lost"]:
        rows.append([btn("🗑 Записал по ошибке", f"dt:del:{debt_id}")])
    if get_client(d["client_id"]):
        rows.append([btn("⬅️ К клиенту", f"k:card:{d['client_id']}")])
    elif d["sale_key"]:
        rows.append([btn("⬅️ К продаже", f"k:sale:{d['sale_key']}")])
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.callback_query(F.data == "dt:list")
async def cb_debts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    debts = [d for d in list_debts() if d["left"] > 0]
    business, own = owed()
    lines = ["💳 <b>Кто должен</b>"]
    if debts:
        lines += ["", f"Бизнесу: <b>{money_text(business)}</b> <i>(входит в капитал)</i>",
                  f"Лично тебе: <b>{money_text(own)}</b> <i>(в капитал не входит)</i>"]
    else:
        lines += ["", "Никто ничего не должен 👍"]
    rows = [[btn(cut(f"{'🤝' if d['kind'] == 'own' else '💳'} {debt_client(d)} · {money_text(d['left'])}"
                     + (f" · {d['note']}" if d["note"] else ""), 100), f"dt:card:{d['id']}")] for d in debts[:50]]
    rows.append([btn("💰 Капитал", "cap"), btn("👥 Клиенты", "k:list:0")])
    await show(cb.message, "\n".join(lines), kb(rows), True)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^dt:sale:[pb]:\d+$"))
async def cb_debt_sale(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 2)[2]
    if not await sale_exists(cb, key):
        return
    sale = get_sale(key)
    client = get_client(sale["client_id"])
    if client is None or sale_debt(key):
        await cb.answer("Сначала укажи покупателя" if client is None else "Долг у этой продажи уже записан", show_alert=True)
        return
    await desk_ask(cb.message, state, "paid",
                   f"💵 <b>{esc(sale['title'])}</b> за {money_text(sale['price'])}\n👤 {esc(client['name'])}\n\n"
                   "Сколько заплатили сразу? Напиши сумму, 0 тоже можно. Остаток станет долгом.",
                   [[btn("❌ Отмена", f"k:sale:{key}")]], True, sale=key)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^dt:(new|cl):\d+$"))
async def cb_debt_client(cb: CallbackQuery, state: FSMContext):
    _, action, client_id = cb.data.split(":")
    client_id = int(client_id)
    if not await client_exists(cb, client_id):
        return
    client = get_client(client_id)
    if action == "new":
        await desk_ask(cb.message, state, "debt",
                       f"💳 <b>{esc(client['name'])}</b>\n\nКакой долг записать? Напиши сумму, можно с пометкой.\n"
                       "<i>Например: 100 за ремонт</i>", [[btn("❌ Отмена", f"k:card:{client_id}")]], True, client_id=client_id)
        await cb.answer()
        return
    debts = [d for d in list_debts("d.client_id = ?", client_id) if d["left"] > 0]
    if not debts:
        await cb.answer("Долгов уже нет", show_alert=True)
    elif len(debts) == 1:
        await ask_debt_back(cb.message, state, debts[0])
        await cb.answer()
    else:
        await state.clear()
        await show(cb.message, f"💳 <b>{esc(client['name'])}</b>\n\nКакой долг вернули?",
                   kb([[btn(cut(debt_line(d), 100), f"dt:pay:{d['id']}")] for d in debts[:50]]
                      + [[btn("⬅️ К клиенту", f"k:card:{client_id}")]]), True)
        await cb.answer()


async def ask_debt_back(message, state, debt):
    await desk_ask(message, state, "back",
                   f"💳 <b>{esc(debt_client(debt))}</b>\n{esc(debt_line(debt))}\n\n"
                   f"Осталось {money_text(debt['left'])}. Сколько вернули? Нажми кнопку или напиши сумму.",
                   [[btn(f"Всё: {money_text(debt['left'])}", f"dt:all:{debt['id']}")],
                    [btn("❌ Отмена", f"dt:card:{debt['id']}")]], True, debt_id=debt["id"])


@dp.callback_query(F.data.regexp(r"^dt:(own|biz):\d+$"))
async def cb_debt_whose(cb: CallbackQuery, state: FSMContext):
    _, kind, client_id = cb.data.split(":")
    client_id, data = int(client_id), await state.get_data()
    if data.get("step") != "whose" or data.get("client_id") != client_id:  # второе нажатие не создаст второй долг
        await cb.answer("Кнопка устарела. Открой клиента заново", show_alert=True)
        return
    if not await client_exists(cb, client_id):
        return
    if kind == "biz":
        cap = capital()
        if cap is None or data["amount"] > cap["cash"]:
            await cb.answer("Сначала введи деньги на руках в «💰 Капитал»." if cap is None else
                            f"В наличке только {money_text(cap['cash'])}.", show_alert=True)
            return
    await state.clear()
    add_debt(client_id, kind, data["amount"], data["note"])
    await show_client(cb.message, client_id, edit=True)
    await cb.answer("Долг записан")


@dp.callback_query(F.data.regexp(r"^dt:(card|pay|all|lost|lostok|del|delok):\d+$") | F.data.regexp(r"^dt:undo:\d+:\d+$"))
async def cb_debt(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    action, debt_id = bits[1], int(bits[2])
    d = get_debt(debt_id)
    if d is None or (action in ("pay", "all", "lost", "lostok") and d["left"] <= 0):
        await cb.answer("Этого долга уже нет" if d is None else "Этот долг уже закрыт", show_alert=True)
        return
    if action == "pay":
        await ask_debt_back(cb.message, state, d)
        await cb.answer()
        return
    await state.clear()
    note = None
    if action == "all":
        pay_debt(debt_id, d["left"])
        note = "Долг закрыт"
    elif action == "undo":
        with closing(db()) as conn, conn:
            conn.execute("DELETE FROM debt_pays WHERE id = ? AND debt_id = ? AND lost = 0", (int(bits[3]), debt_id))
        note = "Возврат убран"
    elif action == "lostok":
        write_off_debt(d)
        note = "Долг списан"
    elif action in ("lost", "del"):
        own = d["kind"] == "own"
        if action == "lost":
            text = f"Списать долг {money_text(d['left'])}? Это нельзя отменить.\n" + (
                "Капитал бизнеса не изменится." if own else "Капитал уменьшится на эту сумму, наличка останется прежней.")
        else:
            text = "Удалить запись о долге?\n" + (
                "Капитал бизнеса не изменится." if own else "Бот будет считать, что эти деньги у тебя на руках.")
        await show(cb.message, f"💳 {esc(debt_client(d))}\n\n{text}",
                   kb([[btn("✅ Да", f"dt:{action}ok:{debt_id}"), btn("Отмена", f"dt:card:{debt_id}")]]), True)
        await cb.answer()
        return
    elif action == "delok":
        if d["lost"]:
            await cb.answer("Этот долг уже списан", show_alert=True)
            return
        delete_debt(debt_id)
        if get_client(d["client_id"]):
            await show_client(cb.message, d["client_id"], edit=True)
        else:
            await show_clients(cb.message, True)
        await cb.answer("Запись удалена")
        return
    await show_debt(cb.message, debt_id, edit=True)
    await cb.answer(note)


# --- отменённые продажи ---
@dp.callback_query(F.data.regexp(r"^hc:\d+$"))
async def cb_cancels(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    items = list_cancels()
    part, nav = page_rows(items, int(cb.data.split(":")[1]), "hc")
    lines = ["↩️ <b>Отменённые продажи</b>", f"Всего: {len(items)}"]
    for c in part:
        client = get_client(c["client_id"])
        lines += ["", f"{day_text(c['created_at'])} {esc(cancel_text(c))}",
                  f"<i>Продано {day_text(c['sold_at'])}" + (f" · 👤 {esc(client['name'])}" if client else "") + "</i>"]
    await show(cb.message, "\n".join(lines), kb(nav + [[btn("⬅️ Назад", "hist")]]), True)
    await cb.answer()


# --- планы и напоминания (планы с 0.99) ---
# План — строка в reminders. client_id 0 — без клиента; time пусто — напомнить в REMIND_HOUR;
# deadline=1 — «сделать до этого дня»: напоминание приходит накануне и в сам день, early=1 — накануне уже не нужно.
# status: wait — ждёт дня, sent — прислано (или напоминать было уже поздно), done — сделано.
REMIND_AT = f"{REMIND_HOUR:02d}:00"
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEKDAY_WORDS = ("понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресен")
MONTH_STEMS = ("янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
PLAN_ICONS = [("📞", r"звон|набрать|уточн|написать|спросить|связаться"), ("🔧", r"ремонт|почин|чистк|почист|диагност"),
              ("🛠", r"собрать|собери|сборк"), ("🛒", r"купить|забрать|заказать"), ("💵", r"продать|выложить|объявлен")]
PLAN_COLS = ("client_id", "day", "text", "time", "deadline")


def list_reminders(where="r.status != 'done'", *args):
    """Невыполненные планы, ближайшие первыми. name — имя клиента или None."""
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT r.*, c.name FROM reminders r LEFT JOIN clients c ON c.id = r.client_id WHERE {where} "
            "ORDER BY r.day, r.deadline, COALESCE(r.time, ''), r.id", args)]


def get_reminder(reminder_id):
    return next(iter(list_reminders("r.id = ?", reminder_id)), None)


def plan_state(day, clock, deadline):
    """(status, early): то, о чём напоминать уже поздно, присылаться не будет."""
    now = now_dt().strftime("%Y-%m-%d %H:%M")
    eve = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    return "sent" if f"{day} {clock or REMIND_AT}" <= now else "wait", int(not deadline or f"{eve} {REMIND_AT}" <= now)


def add_reminder(client_id, chat_id, day, text, clock=None, deadline=0):
    with closing(db()) as conn, conn:
        return conn.execute("INSERT INTO reminders (client_id, chat_id, day, text, time, deadline, status, early, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (client_id or 0, chat_id, day, text, clock, int(deadline), *plan_state(day, clock, deadline),
                             now_text())).lastrowid


def edit_plan(reminder_id, **changes):
    """Меняет план. Если он ещё не сделан, заново решает, когда о нём напоминать."""
    r = get_reminder(reminder_id)
    new = {k: changes.get(k, r[k]) for k in PLAN_COLS}
    status, early = r["status"], r["early"]
    if {"day", "time", "deadline"} & set(changes):
        status, early = plan_state(new["day"], new["time"], new["deadline"])
    with closing(db()) as conn, conn:
        conn.execute("UPDATE reminders SET client_id = ?, day = ?, text = ?, time = ?, deadline = ?, status = ?, early = ? "
                     "WHERE id = ?", (*new.values(), status, early, reminder_id))


def set_plan_status(reminder_id, status):
    with closing(db()) as conn, conn:
        conn.execute("UPDATE reminders SET status = ?, done_at = ? WHERE id = ?",
                     (status, now_text() if status == "done" else None, reminder_id))


def delete_plan(reminder_id):
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))


def day_short(day):
    """'2026-12-28' -> '28.12, пн'. Год виден, только если он не текущий."""
    d = date.fromisoformat(day)
    return d.strftime("%d.%m" if d.year == now_dt().year else "%d.%m.%Y") + f", {WEEKDAYS[d.weekday()]}"


def plan_when(r):
    if r["deadline"]:
        return f"до {day_short(r['day'])}"
    return day_short(r["day"]) + (f" в {r['time']}" if r["time"] else "")


def plan_icon(text):
    return next((icon for icon, words in PLAN_ICONS if re.search(words, text.lower())), "📌")


def parse_clock(text):
    """«15», «в 15:30», «15.30», «1530» -> '15:30'. None, если не подошло."""
    match = re.fullmatch(r"(?:в\s+)?(\d{1,2})(?:[:.\s]?(\d\d))?(?:\s*(?:ч|час\w*))?", text.strip().lower())
    if not match or int(match[1]) > 23 or int(match[2] or 0) > 59:
        return None
    return f"{int(match[1]):02d}:{match[2] or '00'}"


def parse_plan_day(text):
    """«завтра», «28.12», «28 декабря», «27 числа», «в пятницу», «через 3 дня» -> день не раньше сегодняшнего или None."""
    today, text = now_dt().date(), re.sub(r"^во?\s+", "", text.strip().lower())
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


# --- экраны ---
def reminder_text(r, head="⏰ <b>Напоминание</b>"):
    client = get_client(r["client_id"])
    lines = [head, "", f"{plan_icon(r['text'])} {esc(r['text'])}"]
    if client:
        left = sum(d["left"] for d in list_debts("d.client_id = ?", client["id"]))
        lines += ["", f"👤 {esc(client['name'])}"] + [esc(contact_text(x)) for x in client["contacts"]]
        lines += [f"💳 Долг: {money_text(left)}"] if left > 0 else []
    return "\n".join(lines + ["", f"{'⏳ Сделать' if r['deadline'] else '📅'} {plan_when(r)}"])


def reminder_rows(r):
    """Кнопки под присланным напоминанием."""
    last = [btn("📅 Планы", "rm:list:0")]
    if r["name"]:
        last.insert(0, btn("👤 К клиенту", f"f:cl:{r['client_id']}"))
    return [[btn("✅ Сделано", f"rm:done:{r['id']}"), btn("🕓 Отложить", f"rm:later:{r['id']}")], last]


def plans_title():
    """Надпись кнопки в главном меню: сколько дел на сегодня и сколько просрочено."""
    today = now_dt().date().isoformat()
    days = [r["day"] for r in list_reminders()]
    late, now = sum(d < today for d in days), days.count(today)
    return "📅 Планы" + (f" · сегодня {now}" if now else "") + (f" · ❗️{late}" if late else "")


async def show_plans(message, edit, client_id=0, page=0):
    items = list_reminders("r.status != 'done' AND r.client_id = ?", client_id) if client_id else list_reminders()
    client, today = get_client(client_id), now_dt().date().isoformat()
    part, nav = page_rows(items, page, f"rm:list:{client_id}")
    lines, head, rows = ["📅 <b>Планы</b>" + (f" · {esc(client['name'])}" if client else "")], None, []
    for r in part:
        late = r["day"] < today
        new = "❗️ Просрочено" if late else ("До " if r["deadline"] else "") + day_short(r["day"]) + \
            (" · сегодня" if r["day"] == today else "")
        if new != head:
            lines += ["", f"<b>{new}</b>"]
            head = new
        clock = f"{r['time'] or REMIND_AT} · "
        # ⏰ — напоминание ещё придёт; у срока оно приходит дважды, об этом сказано в карточке
        when = f"{plan_when(r)} · " if late else f"⏰ {clock}" if r["status"] == "wait" else clock if r["time"] else ""
        who = f" · 👤 {esc(r['name'])}" if r["name"] and not client_id else ""
        lines.append(f"{when}{plan_icon(r['text'])} {esc(cut(r['text'], 150))}{who}")
        rows.append([btn(f"{'❗️' if late else plan_icon(r['text'])} {cut(r['text'], 60)}", f"rm:card:{r['id']}")])
    lines += ["", "<i>⏰ — в этот день и час бот сам пришлёт сообщение. Нажми на план, чтобы открыть, изменить "
              "или отметить сделанным.</i>" if items else
              "Пока пусто. Запиши, что нужно сделать, и бот напомнит в нужный день."]
    rows += nav + [[btn("➕ Новый план", f"rm:new:{client_id}")]]
    if client_id:
        rows.append([btn("⬅️ К клиенту", f"k:card:{client_id}"), btn("📅 Все планы", "rm:list:0")])
    else:
        rows += [[btn("✅ Сделанные", "rm:old:0")], [btn("🏠 Главное меню", "home")]]
    await show(message, "\n".join(lines), kb(rows), edit)


async def show_plan(message, reminder_id, edit, head="📅 <b>План</b>"):
    r = get_reminder(reminder_id)
    pid, client = r["id"], get_client(r["client_id"])
    if r["status"] == "done":
        rows = [[btn("↩️ Вернуть в планы", f"rm:undo:{pid}"), btn("🗑 Удалить", f"rm:del:{pid}")],
                [btn("⬅️ К сделанным", "rm:old:0")]]
        await show(message, reminder_text(r, "✅ <b>Сделано</b>" + (f" {day_text(r['done_at'])}" if r["done_at"] else "")),
                   kb(rows), edit)
        return
    now, day = now_dt(), date.fromisoformat(r["day"])
    bits = []
    if r["deadline"] and not r["early"]:
        bits.append(f"{day_short((day - timedelta(days=1)).isoformat())} в {REMIND_AT}")
    if r["status"] == "wait":
        bits.append(f"{day_short(r['day'])} в {r['time'] or REMIND_AT}")
    note = "⏰ Напомню: " + " и ".join(bits) if bits else \
        "❗️ Просрочено" if day < now.date() else "⏰ Сегодня напоминать уже не буду: время прошло"
    if TEST_DB.get():
        note += "\n<i>В тестовом режиме напоминания не приходят.</i>"
    when = [btn("📅 День", f"rm:day:{pid}")] + ([] if r["deadline"] else [btn("🕐 Время", f"rm:time:{pid}")])
    rows = [[btn("✅ Сделано", f"rm:done:{pid}"), btn("🕓 Отложить", f"rm:later:{pid}")], when,
            [btn("📌 Не срок, а точный день" if r["deadline"] else "⏳ Это срок: сделать до этого дня", f"rm:term:{pid}")],
            [btn("👤 Сменить клиента" if client else "👤 Указать клиента", f"rm:who:{pid}:0"), btn("✏️ Текст", f"rm:text:{pid}")]]
    if client:
        rows.append([btn(f"👤 Открыть: {cut(client['name'], 30)}", f"k:card:{client['id']}")])
    rows.append([btn("🗑 Удалить", f"rm:del:{pid}"), btn("⬅️ К планам", "rm:list:0")])
    await show(message, reminder_text(r, head) + f"\n{note}", kb(rows), edit)


async def ask_plan_day(message, state, edit, head, **data):
    """data: todo и client_id у нового плана или plan_id у записанного."""
    rows = chunk([btn(title, f"rm:pick:{n}") for n, title in [(0, "Сегодня")] + REMIND_DAYS], 3)
    back = f"rm:back:{data['plan_id']}" if "plan_id" in data else "rm:list:0"
    await desk_ask(message, state, "pday", f"📅 {esc(cut(head, 200))}\n\nНа какой день?\n"
                   "<i>Можно написать: 28.12 15:00, завтра в 15, в пятницу. Если это срок, напиши «до 29.12».</i>",
                   rows + [[btn("❌ Отмена", back)]], edit, **data)


async def save_plan_day(message, state, data, chat_id, when, edit):
    """Последний шаг нового плана или новый день записанного. Возвращает текст ошибки или None."""
    day, clock, deadline = when
    if clock and f"{day} {clock}" <= now_dt().strftime("%Y-%m-%d %H:%M"):
        return "Это время сегодня уже прошло. Напиши другое."
    await state.clear()
    if "plan_id" in data:
        r = get_reminder(data["plan_id"])
        deadline = deadline or (r["deadline"] and not clock)
        edit_plan(r["id"], day=day, time=None if deadline else clock or r["time"], deadline=int(deadline))
        await show_plan(message, r["id"], edit)
    else:
        plan_id = add_reminder(data.get("client_id"), chat_id, day, data["todo"], clock, deadline)
        await show_plan(message, plan_id, edit, "✅ <b>План записан</b>")
    return None


# --- рассылка ---
async def send_reminders(bot):
    """Присылает наступившие напоминания тому, кто их поставил. Если бот не работал, пришлёт позже."""
    now = now_dt()
    today, clock = now.date().isoformat(), now.strftime("%H:%M")
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    for r in list_reminders("r.status = 'wait' AND r.day <= ?", tomorrow):
        eve = r["day"] == tomorrow
        if clock < (r["time"] or REMIND_AT) and (not r["time"] or r["day"] == today):
            continue  # без времени и ночью после простоя не будим
        if eve and (not r["deadline"] or r["early"]):
            continue
        if (ALLOWED_IDS and r["chat_id"] not in ALLOWED_IDS) or REMIND_RETRY.get(r["id"], now) > now:
            continue
        head = "⏳ <b>Завтра срок</b>" if eve else "⏳ <b>Сегодня срок</b>" if r["deadline"] and r["day"] == today \
            else "⏰ <b>Напоминание</b>"
        try:
            await bot.send_message(r["chat_id"], reminder_text(r, head), reply_markup=kb(reminder_rows(r)))
            with closing(db()) as conn, conn:
                conn.execute("UPDATE reminders SET early = 1, status = ? WHERE id = ?", ("wait" if eve else "sent", r["id"]))
            REMIND_RETRY.pop(r["id"], None)
        except Exception:
            REMIND_RETRY[r["id"]] = now + timedelta(minutes=30)
            logging.exception("Не получилось прислать напоминание %s", r["id"])


async def reminder_loop(bot):
    while True:
        try:
            await send_reminders(bot)
        except Exception:
            logging.exception("Ошибка напоминаний")
        await asyncio.sleep(60)


# --- кнопки ---
@dp.message(Command("plans"))
async def cmd_plans(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_plans(message, edit=False)


@dp.callback_query(F.data.regexp(r"^rm:list:\d+(:\d+)?$"))
async def cb_plans(cb: CallbackQuery, state: FSMContext):
    """rm:list:0 — все, иначе одного клиента."""
    await state.clear()
    client_id, page = (list(map(int, cb.data.split(":")[2:])) + [0])[:2]
    if client_id and not await client_exists(cb, client_id):
        return
    await show_plans(cb.message, True, client_id, page)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^rm:old:\d+$"))
async def cb_plans_done(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    items = sorted(list_reminders("r.status = 'done'"), key=lambda r: (r["done_at"] or r["day"], r["id"]), reverse=True)
    part, nav = page_rows(items, int(cb.data.split(":")[2]), "rm:old")
    rows = [[btn(cut(f"{day_text(r['done_at'] or r['day'])} {plan_icon(r['text'])} {r['text']}", 100), f"rm:card:{r['id']}")]
            for r in part]
    await show(cb.message, f"✅ <b>Сделанные планы</b>\nВсего: {len(items)}",
               kb(rows + nav + [[btn("⬅️ К планам", "rm:list:0")]]), True)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^rm:new:\d+$"))
async def cb_plan_new(cb: CallbackQuery, state: FSMContext):
    client_id = int(cb.data.split(":")[2])
    if client_id and not await client_exists(cb, client_id):
        return
    who = f" · 👤 {esc(get_client(client_id)['name'])}" if client_id else ""
    await desk_ask(cb.message, state, "ptext", f"📅 <b>Новый план</b>{who}\n\nЧто нужно сделать? Напиши.\n"
                   "<i>Например: позвонить и спросить, всё ли хорошо.</i>",
                   [[btn("❌ Отмена", f"k:card:{client_id}" if client_id else "rm:list:0")]], True, client_id=client_id or None)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^rm:pick:\d{1,2}$"))
async def cb_plan_pick_day(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    # План создаётся здесь, поэтому второе нажатие не должно создать ещё один
    if data.get("step") != "pday" or data.get("prompt_id") != cb.message.message_id \
            or ("plan_id" in data and get_reminder(data["plan_id"]) is None):
        await cb.answer("Кнопка устарела. Открой «📅 Планы» заново", show_alert=True)
        return
    day = (now_dt().date() + timedelta(days=int(cb.data.split(":")[2]))).isoformat()
    await save_plan_day(cb.message, state, data, cb.message.chat.id, (day, None, False), edit=True)
    await cb.answer("Записано")


@dp.callback_query(F.data.regexp(r"^rm:(card|back|done|undo|later|del|delok|term|hour|day|time|notime|text):\d+$")
                   | F.data.regexp(r"^rm:to:\d+:\d{1,2}$") | F.data.regexp(r"^rm:at:\d+:\d{4}$"))
async def cb_plan(cb: CallbackQuery, state: FSMContext):
    # Напоминание приходит в любой момент, поэтому «Сделано» и «Отложить» не сбрасывают начатый в чате ввод
    bits = cb.data.split(":")
    action, pid, now = bits[1], int(bits[2]), now_dt()
    r = get_reminder(pid)
    if r is None or (r["status"] == "done" and action not in ("card", "undo", "del", "delok")):
        await cb.answer("Этот план уже закрыт", show_alert=True)
        return
    note, cancel = None, [btn("❌ Отмена", f"rm:back:{pid}")]
    if action in ("back", "notime", "at"):
        await state.clear()
    if action == "done":
        set_plan_status(pid, "done")
        rows = [[btn("↩️ Вернуть", f"rm:undo:{pid}"), btn("📅 Планы", "rm:list:0")]]
        if r["name"]:
            rows.insert(0, [btn("👤 К клиенту", f"f:cl:{r['client_id']}"), btn("➕ Обращение", f"k:ask:{r['client_id']}")])
        await show(cb.message, reminder_text(r, "✅ <b>Сделано</b>"), kb(rows), True)
        await cb.answer("Сделано")
        return
    if action == "del":
        await show(cb.message, reminder_text(r, "🗑 <b>Удалить план?</b>"),
                   kb([[btn("🗑 Да, удалить", f"rm:delok:{pid}"), btn("Отмена", f"rm:card:{pid}")]]), True)
        await cb.answer()
        return
    if action == "delok":
        delete_plan(pid)
        await show_plans(cb.message, True)
        await cb.answer("План удалён")
        return
    if action == "later":
        rows = [[btn(title, f"rm:to:{pid}:{n}") for n, title in REMIND_DAYS[:3]], [btn("⬅️ Назад", f"rm:card:{pid}")]]
        if not r["deadline"]:
            rows.insert(0, [btn("Напомнить через час", f"rm:hour:{pid}")])
        await show(cb.message, reminder_text(r) + "\n\n🕓 " + (
            "На сколько перенести срок?" if r["deadline"] else "На сколько отложить?"), kb(rows), True)
        await cb.answer()
        return
    if action == "day":
        await ask_plan_day(cb.message, state, True, r["text"], plan_id=pid)
        await cb.answer()
        return
    if action == "time":
        rows = chunk([btn(x, f"rm:at:{pid}:{x.replace(':', '')}") for x in ("10:00", "12:00", "14:00", "16:00", "18:00", "20:00")], 3)
        await desk_ask(cb.message, state, "ptime", f"🕐 {esc(cut(r['text'], 200))}\n{day_short(r['day'])}\n\n"
                       "Во сколько? Нажми или напиши, например 15:30.",
                       rows + [[btn(f"Без времени (напомню в {REMIND_AT})", f"rm:notime:{pid}")], cancel], True, plan_id=pid)
        await cb.answer()
        return
    if action == "text":
        await desk_ask(cb.message, state, "pedit", f"✏️ Сейчас: {esc(r['text'])}\n\nНапиши новый текст.", [cancel], True, plan_id=pid)
        await cb.answer()
        return
    if action == "undo":
        if r["status"] == "done":
            set_plan_status(pid, "wait")
            edit_plan(pid, day=r["day"])
            note = "Снова в планах"
    elif action == "term":
        edit_plan(pid, deadline=int(not r["deadline"]), time=None)
    elif action == "notime":
        edit_plan(pid, time=None)
    elif action == "at":
        clock = parse_clock(bits[3])
        if clock is None or f"{r['day']} {clock}" <= now.strftime("%Y-%m-%d %H:%M"):
            await show_plan(cb.message, pid, True)
            await cb.answer("Это время уже прошло. Сначала поменяй день.", show_alert=True)
            return
        edit_plan(pid, time=clock, deadline=0)
    elif action in ("to", "hour"):
        if action == "hour":
            moment = now + timedelta(hours=1)
            edit_plan(pid, day=moment.date().isoformat(), time=moment.strftime("%H:%M"), deadline=0)
        else:
            # Срок переносится от него самого, остальное откладывается от сегодняшнего дня
            start = max(now.date(), date.fromisoformat(r["day"])) if r["deadline"] else now.date()
            edit_plan(pid, day=(start + timedelta(days=int(bits[3]))).isoformat())
        r = get_reminder(pid)
        await show(cb.message, reminder_text(r, f"🕓 <b>Отложено: {plan_when(r)}</b>"),
                   kb([[btn("📅 Планы", "rm:list:0")]]), True)
        await cb.answer()
        return
    await show_plan(cb.message, pid, True)
    await cb.answer(note)


@dp.callback_query(F.data.regexp(r"^rm:(who|set):\d+:\d+$"))
async def cb_plan_client(cb: CallbackQuery, state: FSMContext):
    _, action, pid, number = cb.data.split(":")
    pid, number = int(pid), int(number)
    r = get_reminder(pid)
    if r is None or r["status"] == "done":
        await cb.answer("Этот план уже закрыт", show_alert=True)
        return
    if action == "set":
        if number and not await client_exists(cb, number):
            return
        edit_plan(pid, client_id=number)
        await show_plan(cb.message, pid, True)
        await cb.answer("Сохранено")
        return
    await state.clear()
    people = sorted(client_stats().values(), key=lambda s: (s["last"], s["client"]["id"]), reverse=True)
    part, nav = page_rows(people, number, f"rm:who:{pid}")
    rows = [[client_button(s, f"rm:set:{pid}:{s['client']['id']}")] for s in part] + nav
    if r["name"]:
        rows.append([btn("🚶 Без клиента", f"rm:set:{pid}:0")])
    await show(cb.message, f"📅 {esc(cut(r['text'], 200))}\n\n" + ("С кем связан план?" if people else
               "Клиентов пока нет. Добавить можно в «👥 Клиенты»."), kb(rows + [[btn("⬅️ Назад", f"rm:card:{pid}")]]), True)
    await cb.answer()


# --- ответы текстом ---
@dp.message(DeskForm.waiting, F.text, ~F.text.startswith("/"))
async def on_desk_text(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    step, key, client_id = data["step"], data.get("sale"), data.get("client_id")
    text = " ".join(message.text.split())
    sale = get_sale(key) if key else None
    debt = get_debt(data["debt_id"]) if "debt_id" in data else None
    move = get_move(data["move_id"]) if "move_id" in data else None
    plan = get_reminder(data["plan_id"]) if "plan_id" in data else None
    if (key and sale is None) or (client_id is not None and get_client(client_id) is None) or ("debt_id" in data and debt is None) \
            or ("move_id" in data and move is None) or ("plan_id" in data and plan is None):
        await state.clear()
        await message.answer("Этой записи уже нет. Открой раздел заново.")
        return
    parsed = parse_money(text) if step in ("paid", "debt", "back", "sprice", "move") else None
    if step == "move":
        parsed = parsed or parse_note_money(text)
    error, day, clock = None, None, None
    if step == "whose":
        error = "Выбери кнопкой выше, чьи это деньги."
    elif step in ("paid", "debt", "back", "sprice", "move") and parsed is None:
        error = "Не понял сумму 🤔 Напиши число, например 100."
    elif step in ("debt", "back", "move") and parsed[0] <= 0:
        error = "Сумма должна быть больше нуля."
    elif step == "paid" and parsed[0] > sale["price"]:
        error = f"Это больше цены продажи ({money_text(sale['price'])}). Напиши, сколько заплатили сразу."
    elif step == "back" and parsed[0] > debt["left"]:
        error = f"Осталось только {money_text(debt['left'])}. Напиши сумму поменьше."
    elif step == "warr":
        day = parse_term(text, sale_day(sale))
        if day is None:
            error = "Не понял срок 🤔 Напиши число дней, например 10, или дату позже дня продажи."
    elif step == "pday":
        when = parse_when(text)
        error = await save_plan_day(message, state, data, message.chat.id, when, edit=False) if when else \
            "Не понял день 🤔 Напиши не раньше сегодняшнего, например: завтра, 28.12 15:00 или до 29.12."
        if error is None:
            await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
            return
    elif step == "ptime":
        clock = parse_clock(text)
        if clock is None:
            error = "Не понял время 🤔 Напиши, например, 15:30."
        elif f"{plan['day']} {clock}" <= now_dt().strftime("%Y-%m-%d %H:%M"):
            error = "Это время уже прошло. Напиши другое или сначала поменяй день."
    elif step == "sday":
        day = parse_past_day(text)
        error = edit_sale_day(key, day) if day else "Не понял дату 🤔 Напиши день не позже сегодняшнего, например 23.12."
    elif step == "sprice":
        error = edit_sale_price(key, parsed[0])
    elif step == "move":
        error = edit_move(move, *parsed)
    elif step == "copies":
        limit = COPY_LIMITS[data["what"]]
        if not is_owner(message.from_user.id) or TEST_DB.get() is not None:
            error = "Копиями базы управляет только владелец бота и не в тестовом режиме."
        elif not re.fullmatch(r"\d{1,3}", text) or not 1 <= int(text) <= limit:
            error = f"Напиши число от 1 до {limit}."
    elif step in ("ptext", "pedit") and len(text) > 500:
        error = "Слишком длинно: можно до 500 символов."
    if error:
        await message.answer(error)
        return
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    if step == "debt":
        amount, note = parsed
        await desk_ask(message, state, "whose", f"💳 {esc(get_client(client_id)['name'])} · <b>{money_text(amount)}</b>\n\nЧьи это деньги?",
                       [[btn("🤝 Мои личные: капитал не меняется", f"dt:own:{client_id}")],
                        [btn("💼 Бизнеса: из налички в «Мне должны»", f"dt:biz:{client_id}")],
                        [btn("❌ Отмена", f"k:card:{client_id}")]], False, client_id=client_id, amount=amount, note=note)
        return
    if step == "ptext":
        await ask_plan_day(message, state, False, text, todo=text, client_id=client_id)
        return
    await state.clear()
    if step == "paid":
        left = round(sale["price"] - parsed[0], 2)
        if left > 0 and get_client(sale["client_id"]) and sale_debt(key) is None:
            add_debt(sale["client_id"], "sale", left, cut(sale["title"], 60), key)
        await show_sale(message, key, edit=False)
    elif step in ("sday", "sprice"):  # уже записано при проверке выше
        await show_sale(message, key, edit=False)
    elif step == "move":
        await show_move(message, get_move(move["id"]), edit=False)
    elif step == "copies":
        set_setting(f"copies_{data['what']}", int(text))
        await show_copy_settings(message, edit=False)
    elif step == "warr":
        set_warranty(key, day.isoformat())
        await show_sale(message, key, edit=False)
    elif step == "back":
        pay_debt(debt["id"], parsed[0])
        await show_debt(message, debt["id"], edit=False)
    elif step in ("ptime", "pedit"):
        if step == "ptime":
            edit_plan(plan["id"], time=clock, deadline=0)
        else:
            edit_plan(plan["id"], text=text)
        await show_plan(message, plan["id"], edit=False)


# --- исправление записанного (с 0.98) ---
# Рост месяца = капитал в начале следующего месяца минус в начале этого. Поэтому правка прошлого сдвигает
# запомненный капитал (capital_snaps) всех месяцев, в которых исправленная запись уже была учтена.
# cash сдвигается вместе с total: раскладка снимка по частям нигде не показывается.
def shift_snapshots(diff, where, value):
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE capital_snaps SET total = ROUND(total + ?, 2), cash = ROUND(cash + ?, 2) WHERE {where} ?",
                     (diff, diff, value))


def get_move(move_id):
    """Движение, которое можно изменить или удалить. Прошлые месяцы тоже."""
    return next((m for m in removable_moves() if m["id"] == move_id), None)


def is_past_move(move):
    snaps = list_snapshots()
    return len(snaps) > 1 and move["id"] <= snaps[-1]["money_id"]


def delete_move(move):
    ensure_snapshot()
    with closing(db()) as conn, conn:
        gone = conn.execute("DELETE FROM money WHERE id = ?", (move["id"],)).rowcount
    if gone:
        shift_snapshots(-move["delta"], "money_id >=", move["id"])


def edit_move(move, amount, note):
    """amount без знака. Возвращает текст ошибки или None."""
    ensure_snapshot()
    signed = -amount if move["kind"] in ("out", "biz") else amount
    diff, cash = round(signed - move["amount"], 2), capital()["cash"]
    if diff < 0 and move["kind"] in ("out", "biz") and -diff > cash:
        return f"На руках только {money_text(cash)}, на столько больше записать нельзя. Напиши сумму поменьше."
    with closing(db()) as conn, conn:
        conn.execute("UPDATE money SET amount = ROUND(amount + ?, 2), delta = ROUND(delta + ?, 2), note = ? WHERE id = ?",
                     (diff, diff, note or move["note"], move["id"]))
    shift_snapshots(diff, "money_id >=", move["id"])
    return None


def start_moment():
    """Когда введена стартовая сумма («YYYY-MM-DD HH:MM»). None, если учёт денег не начат."""
    with closing(db()) as conn:
        row = conn.execute("SELECT created_at FROM money WHERE kind = 'start'").fetchone()
    return row["created_at"] if row else None


def set_sale_field(key, column, value):
    kind, item_id = key.split(":")
    if column not in ("sold_price", "sold_at"):
        raise ValueError(column)
    with closing(db()) as conn, conn:
        conn.execute(f"UPDATE {'parts' if kind == 'p' else 'builds'} SET {column} = ? WHERE id = ?", (value, int(item_id)))


def edit_sale_price(key, price):
    """Новая цена записанной продажи. Если есть долг, заплаченное не меняется, меняется долг.
    Возвращает текст ошибки или None."""
    sale, debt = get_sale(key), sale_debt(key)
    diff = round(price - sale["price"], 2)
    if not diff:
        return None
    is_open = debt is not None and debt["left"] > 0
    if is_open and debt["left"] + diff < 0:
        return (f"Клиент уже заплатил {money_text(sale['price'] - debt['left'] - debt['lost'])}, "
                f"цена не может быть меньше {money_text(sale['price'] - debt['left'])}.")
    ensure_snapshot()
    set_sale_field(key, "sold_price", round(price, 2))
    if is_open:
        amount = round(debt["amount"] + diff, 2)
        if amount <= 0:
            delete_debt(debt["id"])
        else:
            with closing(db()) as conn, conn:
                conn.execute("UPDATE debts SET amount = ? WHERE id = ?", (amount, debt["id"]))
    start = start_moment()
    if start and str(sale["at"]) < start:
        # Продано до начала учёта: деньги на руках тогда пересчитали вживую, они верные. Меняется только долг
        if is_open:
            shift_snapshots(diff, "day >=", "")
        else:
            with closing(db()) as conn, conn:
                conn.execute("UPDATE money SET delta = ROUND(delta - ?, 2) WHERE kind = 'start'", (diff,))
    else:
        shift_snapshots(diff, "day >", str(sale["at"])[:10])
    return None


def edit_sale_day(key, day):
    """Новая дата записанной продажи: прибыль переходит в другой месяц. Возвращает текст ошибки или None."""
    sale, start = get_sale(key), start_moment()
    old, new, clock = str(sale["at"])[:10], day.isoformat(), str(sale["at"])[11:16] or "12:00"
    if day > now_dt().date():
        return "Эта дата ещё не наступила."
    if start:
        early = str(sale["at"]) < start
        if early and new > start[:10]:
            return f"Деньги бот считает с {day_text(start)}, а эта продажа была раньше. Поставить дату позже нельзя."
        if not early and new < start[:10]:
            return f"Деньги бот считает с {day_text(start)}. Более раннюю дату этой продаже поставить нельзя."
        if new == start[:10]:  # продажа должна остаться по ту же сторону от начала учёта
            clock = ("00:00" if clock >= start[11:] else clock) if early else max(clock, start[11:])
    ensure_snapshot()
    set_sale_field(key, "sold_at", f"{new} {clock}")
    profit = round(sale["price"] - sale["cost"], 2)
    if start and str(sale["at"]) < start:
        pass  # продажа до начала учёта есть в каждом снимке, её прибыль никуда не переходит
    elif new < old:
        shift_snapshots(profit, "day > ? AND day <=".replace("?", f"'{new}'"), old)
    elif new > old:
        shift_snapshots(-profit, "day > ? AND day <=".replace("?", f"'{old}'"), new)
    if sale["warranty"]:  # обычный срок считается со дня продажи; свою дату окончания не трогаем
        was = date.fromisoformat(old)
        for term in WARRANTY_TERMS:
            if sale["warranty"] == warranty_end(was, term).isoformat():
                set_warranty(key, warranty_end(day, term).isoformat())
                break
    return None


def parse_past_day(text):
    """«вчера», «23.12» или «23.12.2026» -> день не позже сегодняшнего. None, если не подошло."""
    today, words = now_dt().date(), {"сегодня": 0, "вчера": 1, "позавчера": 2}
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


@dp.callback_query(F.data.regexp(r"^se:(price|day):[pb]:\d+$") | F.data.regexp(r"^se:set:[pb]:\d+:[012]$"))
async def cb_sale_edit(cb: CallbackQuery, state: FSMContext):
    bits = cb.data.split(":")
    action, key = bits[1], ":".join(bits[2:4])
    if not await sale_exists(cb, key):
        return
    sale = get_sale(key)
    cancel = [btn("❌ Отмена", f"k:sale:{key}")]
    if action == "price":
        await desk_ask(cb.message, state, "sprice",
                       f"💵 <b>{esc(sale['title'])}</b>\nСейчас продано за {money_text(sale['price'])}\n\n"
                       "За сколько продал на самом деле? Напиши цену.", [cancel], True, sale=key)
    elif action == "day":
        await desk_ask(cb.message, state, "sday",
                       f"📅 <b>{esc(sale['title'])}</b>\nСейчас дата продажи: {day_text(sale['at'])}\n\n"
                       "Когда продал? Нажми кнопку или напиши дату, например 23.12.",
                       [[btn("Сегодня", f"se:set:{key}:0"), btn("Вчера", f"se:set:{key}:1"),
                         btn("Позавчера", f"se:set:{key}:2")], cancel], True, sale=key)
    else:
        error = edit_sale_day(key, now_dt().date() - timedelta(days=int(bits[4])))
        if error:
            await cb.answer(error, show_alert=True)
            return
        await state.clear()
        await show_sale(cb.message, key, edit=True)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^mv:(list|card|edit):\d+$"))
async def cb_move(cb: CallbackQuery, state: FSMContext):
    _, action, number = cb.data.split(":")
    if action == "list":
        await state.clear()
        await show_money_moves(cb.message, True, int(number))
        await cb.answer()
        return
    move = get_move(int(number))
    if move is None or (action == "edit" and move["kind"] == "fix"):
        await cb.answer("Этого движения уже нет", show_alert=True)
        return
    if action == "edit":
        await desk_ask(cb.message, state, "move",
                       f"{esc(money_line(move))}\n\nКакая сумма правильная? Можно с новой пометкой, например: 25 такси.",
                       [[btn("❌ Отмена", f"mv:card:{move['id']}")]], True, move_id=move["id"])
    else:
        await state.clear()
        await show_move(cb.message, move, True)
    await cb.answer()


async def show_move(message, move, edit):
    lines = ["📒 <b>Движение денег</b>", "", esc(money_line(move)), f"📅 {day_text(move['created_at'])}"]
    if is_past_move(move):
        lines += ["", "<i>Это прошлый месяц. После правки рост того месяца и капитал следующих пересчитаются.</i>"]
    row = [btn("🗑 Удалить", f"capd:{move['id']}")]
    if move["kind"] != "fix":
        row.insert(0, btn("✏️ Изменить", f"mv:edit:{move['id']}"))
    await show(message, "\n".join(lines), kb([row, [btn("⬅️ К движениям", "capl")]]), edit)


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


@dp.callback_query(client_cb("merge", r":\d+:\d+"))
async def cb_merge_pick(cb: CallbackQuery, state: FSMContext):
    client_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, client_id):
        return
    await state.clear()
    stats = client_stats()
    name = stats.pop(client_id)["client"]["name"]
    words = set(re.findall(r"\w+", name.lower()))
    others = sorted(stats.values(), key=lambda s: s["last"], reverse=True)
    others.sort(key=lambda s: -len(words & set(re.findall(r"\w+", s["client"]["name"].lower()))))  # похожие имена сверху
    part, nav = page_rows(others, page, f"k:merge:{client_id}")
    rows = [[client_button(s, f"k:mask:{client_id}:{s['client']['id']}")] for s in part] + nav
    await show(cb.message, f"🔀 <b>{esc(name)}</b>\n\nКакая карточка — тот же человек? Сверху похожие имена.",
               kb(rows + [[btn("⬅️ К клиенту", f"k:card:{client_id}")]]), True)
    await cb.answer()


@dp.callback_query(client_cb("(?:mask|mok)", r":\d+:\d+"))
async def cb_merge(cb: CallbackQuery, state: FSMContext):
    _, action, keep_id, gone_id = cb.data.split(":")
    keep_id, gone_id = int(keep_id), int(gone_id)
    if keep_id == gone_id or not (await client_exists(cb, keep_id) and await client_exists(cb, gone_id)):
        return
    await state.clear()
    if action == "mok":
        merge_clients(keep_id, gone_id)
        await show_client(cb.message, keep_id, edit=True)
        await cb.answer("Карточки объединены")
        return
    s, name = client_stats()[gone_id], esc(get_client(keep_id)["name"])
    waiting = len(list_reminders("r.status != 'done' AND r.client_id = ?", gone_id))
    await show(cb.message, f"🔀 Останется: <b>{name}</b>\nУдалится: <b>{esc(s['client']['name'])}</b>\n\n"
               f"К «{name}» перейдут: покупок {len(s['sales'])}, обращений {len(s['appeals'])}, долгов {len(s['debts'])}, "
               f"купленного у него {len(s['buys'])}, "
               f"планов {waiting}, контактов {len(s['client']['contacts'])}.\nДеньги не изменятся. Отменить это нельзя.",
               kb([[btn("✅ Объединить", f"k:mok:{keep_id}:{gone_id}")],
                   [btn("🔄 Оставить другую", f"k:mask:{gone_id}:{keep_id}")],
                   [btn("❌ Отмена", f"k:card:{keep_id}")]]), True)
    await cb.answer()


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


def seller_btn(target, item_id, seller_id):
    seller = get_client(seller_id)
    return btn(f"🏪 Продавец: {cut(seller['name'], 30)}" if seller else "🏪 У кого куплено?", f"sl:who:{target}:{item_id}:0")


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


def seller_button(s, data):
    label = s["client"]["name"] + (f" · {buys_text(s)}" if s["buys"] else "")
    return btn(f"{'🏪' if s['is_seller'] else '👤'} {label}", data)


def sellers_first(stats):
    """Для выбора продавца: сначала продавцы (у кого покупал недавно), потом клиенты."""
    return sorted(stats.values(), key=lambda s: (s["is_seller"], s["buys"][0]["day"] if s["buys"] else "", s["last"]), reverse=True)


async def show_sellers(message, edit, page=0):
    stats = [s for s in sellers_first(client_stats()) if s["is_seller"]]
    lines = ["🏪 <b>Продавцы</b>"]
    if stats:
        lines += [f"Всего: {len(stats)}", "", "<i>Лавки и люди, у которых ты покупаешь. Продавца можно указать в карточке детали "
                  "или у покупки целиком.</i>"]
    else:
        lines += ["", "Пока никого нет. Добавь лавку или человека, у которого покупаешь, или укажи продавца в карточке детали."]
    part, nav = page_rows(stats, page, "sl:list")
    rows = [[btn("➕ Новый продавец", "sl:new")]] + [[seller_button(s, f"k:card:{s['client']['id']}")] for s in part] + nav
    await show(message, "\n".join(lines), kb(rows + [[btn("⬅️ Назад", "home")]]), edit)


async def show_seller_target(message, target, item_id, edit):
    if target == "p":
        await show_card(message, item_id, edit)
    elif target == "l":
        await show_lot_info(message, item_id, edit)
    else:
        await show_lot(message, message.chat.id, edit)


@dp.message(Command("sellers"))
async def cmd_sellers(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await show_sellers(message, edit=False)


@dp.callback_query(F.data.regexp(r"^sl:list:\d+$"))
async def cb_sellers(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_sellers(cb.message, True, int(cb.data.split(":")[2]))
    await cb.answer()


@dp.callback_query(F.data == "sl:new")
async def cb_seller_new(cb: CallbackQuery, state: FSMContext):
    await ask_client_name(cb.message, state, edit=True, seller="new")
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^sl:buys:\d+:\d+$"))
async def cb_seller_buys(cb: CallbackQuery, state: FSMContext):
    seller_id, page = map(int, cb.data.split(":")[2:])
    if not await client_exists(cb, seller_id):
        return
    await state.clear()
    s = client_stats()[seller_id]
    part, nav = page_rows(s["buys"], page, f"sl:buys:{seller_id}")
    rows = [[btn(cut((f"{day_text(x['day'])} " if x["day"] else "") + x["title"]
                     + (f" · {money_text(x['price'])}" if x["price"] is not None else ""), 100), x["data"])] for x in part]
    await show(cb.message, f"🛒 <b>Куплено у: {esc(s['client']['name'])}</b>\n{buys_text(s)}\n\n"
               "<i>📦 на складе · 🛠 в сборке · 💵 продано</i>",
               kb(rows + nav + [[btn("⬅️ Назад", f"k:card:{seller_id}")]]), True)
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^sl:(who|set|newfor|back):[pld]:\d+(:\d+)?$"))
async def cb_seller_pick(cb: CallbackQuery, state: FSMContext):
    _, action, target, item_id, *rest = cb.data.split(":")
    item_id, number, chat_id = int(item_id), int(rest[0]) if rest else 0, cb.message.chat.id
    exists, seller_id = current_seller(target, item_id, chat_id)
    if not exists:
        await cb.answer("Этой детали или покупки уже нет", show_alert=True)
        return
    if action == "newfor":
        await ask_client_name(cb.message, state, edit=True, seller=f"{target}:{item_id}")
        await cb.answer()
        return
    if action == "set" and number and not await client_exists(cb, number):
        return
    await state.clear()
    if action != "who":
        if action == "set":
            set_seller(target, item_id, number or None, chat_id)
        await show_seller_target(cb.message, target, item_id, True)
        await cb.answer("Сохранено" if action == "set" else None)
        return
    part, nav = page_rows(sellers_first(client_stats()), number, f"sl:who:{target}:{item_id}")
    rows = [[seller_button(s, f"sl:set:{target}:{item_id}:{s['client']['id']}")] for s in part] + nav
    rows.append([btn("➕ Новый продавец", f"sl:newfor:{target}:{item_id}")])
    if get_client(seller_id):
        rows.append([btn("👁 Открыть карточку", f"k:card:{seller_id}"), btn("🚫 Убрать", f"sl:set:{target}:{item_id}:0")])
    item = get_part(item_id) if target == "p" else None
    what = f"🧩 <b>{esc(title_in_build(item))}</b>" if item else "🛒 <b>Покупка целиком</b>"
    if item and item["lot_id"]:
        what += "\n<i>Деталь из покупки целиком: продавец запишется всей покупке.</i>"
    await show(cb.message, f"{what}\n{seller_line(seller_id)}\n\nУ кого куплено?",
               kb(rows + [[btn("⬅️ Назад", f"sl:back:{target}:{item_id}")]]), True)
    await cb.answer()


# --- копии базы на сервере (с 0.98) ---
# Папка copies рядом с базой. auto_… — по расписанию, before_… — база перед возвратом или /restore.
COPY_RE = re.compile(r"(auto|before)_(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(\d\d)")
COPY_EVERY, COPY_KEEP = (1, 2, 3, 7), (7, 14, 30, 60)
COPY_LIMITS = {"every": 30, "keep": 365}


def is_owner(user_id):
    return bool(OWNER_ID) and user_id == OWNER_ID


def copies_on():
    return get_setting_text("copies_on") != "0"


def copies_every():
    return max(1, int(get_setting_number("copies_every", 1)))


def copies_keep():
    return max(1, int(get_setting_number("copies_keep", 14)))


def every_text(n):
    return "каждый день" if n == 1 else f"раз в {plural(n, 'день', 'дня', 'дней')}"


def list_copies():
    """Имена копий без .db, новые первыми."""
    folder = DATA_DIR / "copies"
    names = [p.stem for p in folder.glob("*.db") if COPY_RE.fullmatch(p.stem)] if folder.exists() else []
    return sorted(names, key=lambda n: n.split("_", 1)[1], reverse=True)


def copy_path(name):
    return DATA_DIR / "copies" / f"{name}.db"


def copy_day(name):
    return date.fromisoformat(COPY_RE.fullmatch(name)[2])


def copy_text(name):
    kind, day, hour, minute, _ = COPY_RE.fullmatch(name).groups()
    return f"{day_text(day)} {hour}:{minute}" + (" · перед возвратом" if kind == "before" else "")


def make_copy(kind):
    """Копия текущей базы. Файл получает своё имя, только когда записан целиком и проверен."""
    folder = DATA_DIR / "copies"
    folder.mkdir(parents=True, exist_ok=True)
    name, tmp = f"{kind}_{now_dt().strftime('%Y-%m-%d_%H%M%S')}", folder / "new.tmp"
    tmp.unlink(missing_ok=True)
    with closing(db()) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("копия базы не прошла проверку")
    tmp.replace(copy_path(name))
    return name


def auto_copy():
    """Копия по расписанию: в BACKUP_HOUR раз в copies_every() дней. Самая первая — сразу.
    Лишние удаляются только после новой копии. Возвращает имя новой копии или None."""
    if not copies_on():
        return None
    now, old = now_dt(), [n for n in list_copies() if n.startswith("auto_")]
    evening = now.hour >= BACKUP_HOUR
    if old:
        passed = (now.date() - copy_day(old[0])).days
        morning = passed == 0 and evening and int(COPY_RE.fullmatch(old[0])[3]) < BACKUP_HOUR  # днём сделана первая копия
        if not (morning or (passed >= copies_every() and evening) or passed > copies_every()):
            return None
    name = make_copy("auto")
    limit = now.date() - timedelta(days=copies_keep())
    for other in list_copies():
        if other != name and (copy_day(other) <= limit or (other.startswith("auto_") and copy_day(other) == now.date())):
            copy_path(other).unlink(missing_ok=True)
    return name


def base_summary(path):
    """Что внутри файла базы, одной строкой. None, если это не база склада."""
    try:
        with closing(sqlite3.connect(path)) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"parts", "builds"} <= tables or conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return None
            parts = conn.execute("SELECT COUNT(*) FROM parts").fetchone()[0]
            builds = conn.execute("SELECT COUNT(*) FROM builds").fetchone()[0]
            clients = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] if "clients" in tables else 0
    except sqlite3.DatabaseError:
        return None
    return f"деталей {parts}, сборок {builds}, клиентов {clients}"


CHAT_MARKS = ("key LIKE 'backup_msg:%' OR key LIKE 'menu_button:%' OR key LIKE 'lot_draft:%' "
              "OR key LIKE 'copies!_%' ESCAPE '!' OR key = 'last_backup'")


def swap_base(path):
    """Заменяет основную базу файлом path, прежнюю сохраняет в copies. Возвращает имя её копии.
    Служебные отметки этого бота (закреплённая копия, кнопка «Меню», черновик покупки, настройки копий)
    относятся к чатам, а не к складу: они переносятся в новую базу."""
    keep = make_copy("before")
    with closing(db()) as conn:
        marks = [(r["key"], r["value"]) for r in conn.execute(f"SELECT key, value FROM settings WHERE {CHAT_MARKS}")]
    with closing(sqlite3.connect(path)) as src, closing(db()) as dst:
        src.backup(dst)
    init_db()  # если копия старой версии, добавит новые колонки
    with closing(db()) as conn, conn:
        conn.execute(f"DELETE FROM settings WHERE {CHAT_MARKS}")
    for key, value in marks:
        set_setting(key, value)
    _ICON_CACHE.clear()
    REMIND_RETRY.clear()
    return keep


def backup_menu(user_id):
    rows = [[btn("🔄 Обновить копию сейчас", "bksend")]]
    if is_owner(user_id):
        rows.append([btn(f"🕓 Вернуться к дате ({len(list_copies())})", "bc:list:0")])
        rows.append([btn("⚙️ Настройки копий по дням", "bc:set")])
    return kb(rows + [[btn("⬅️ Назад", "home")]])


async def show_copy_settings(message, edit):
    on, every, keep, names = copies_on(), copies_every(), copies_keep(), [n for n in list_copies() if n.startswith("auto_")]
    lines = ["⚙️ <b>Копии по дням</b>", "",
             f"Сейчас: <b>{'включены ✅' if on else 'выключены ⛔️'}</b>",
             f"🔁 Делать: <b>{every_text(every)}</b> в {BACKUP_HOUR}:00",
             f"🗄 Хранить: <b>{plural(keep, 'день', 'дня', 'дней')}</b>",
             f"Последняя: {copy_text(names[0]) if names else 'ещё не было'} · всего {len(names)}", "",
             "<i>Копии лежат на сервере. Лишние удаляются, когда сделана новая. Если выключить, "
             "уже сделанные останутся. Закреплённый файл в чате работает отдельно.</i>"]

    def mark(n, current, text):
        return ("✅ " if n == current else "") + text

    rows = [[btn("⛔️ Выключить" if on else "✅ Включить", f"bc:on:{0 if on else 1}")],
            [btn(mark(n, every, "Каждый день" if n == 1 else f"Раз в {n} дн."), f"bc:every:{n}") for n in COPY_EVERY[:2]],
            [btn(mark(n, every, f"Раз в {n} дн."), f"bc:every:{n}") for n in COPY_EVERY[2:]],
            [btn(mark(n, keep, f"{n} дн."), f"bc:keep:{n}") for n in COPY_KEEP],
            [btn("✏️ Своё: как часто", "bc:own:every"), btn("✏️ Своё: хранить", "bc:own:keep")],
            [btn("⬅️ Назад", "bk")]]
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.callback_query(F.data.regexp(r"^bc:(set|on:[01]|list:\d+|(every|keep):\d{1,3}|own:(every|keep)|(ask|ok):(auto|before)_[\d_-]+)$"))
async def cb_copies(cb: CallbackQuery, state: FSMContext):
    if TEST_DB.get() is not None:
        await cb.answer(NO_BACKUP_IN_TEST, show_alert=True)
        return
    if not is_owner(cb.from_user.id):
        await cb.answer("Копиями базы управляет только владелец бота", show_alert=True)
        return
    _, action, *rest = cb.data.split(":")
    value = rest[0] if rest else ""
    if action == "own":
        text = ("Раз в сколько дней делать копию? Напиши число от 1 до 30." if value == "every"
                else "Сколько дней хранить копии? Напиши число от 1 до 365.")
        await desk_ask(cb.message, state, "copies", f"⚙️ {text}", [[btn("❌ Отмена", "bc:set")]], True, what=value)
        await cb.answer()
        return
    await state.clear()
    if action in ("set", "on", "every", "keep"):
        if action != "set":
            if action != "on" and not 1 <= int(value) <= COPY_LIMITS[action]:
                await cb.answer("Кнопка устарела", show_alert=True)
                return
            set_setting(f"copies_{action}", int(value))
        await show_copy_settings(cb.message, True)
        await cb.answer(None if action == "set" else "Сохранено")
    elif action == "list":
        names = list_copies()
        part, nav = page_rows(names, int(value), "bc:list")
        text = "Выбери, к какой копии вернуться. Перед возвратом бот ещё раз спросит." if names else \
            "Копий пока нет: первая появится в течение 10 минут." if copies_on() else "Копий нет, они выключены в настройках."
        await show(cb.message, f"🕓 <b>Вернуться к дате</b>\n\n<i>{text}</i>",
                   kb([[btn(copy_text(n), f"bc:ask:{n}")] for n in part] + nav + [[btn("⬅️ Назад", "bk")]]), True)
        await cb.answer()
    else:
        found = COPY_RE.fullmatch(value) and copy_path(value).exists()
        inside = base_summary(copy_path(value)) if found else None
        if inside is None:
            await cb.answer("Этот файл испорчен, вернуться к нему нельзя" if found else "Этой копии уже нет", show_alert=True)
        elif action == "ask":
            await show(cb.message, f"🕓 <b>Вернуться к {copy_text(value)}?</b>\n\nВ копии: {inside}\n"
                       f"Сейчас: {base_summary(DB_PATH)}\n\n⚠️ Всё, что записано после этой копии, из базы пропадёт. "
                       "Текущая база сохранится и появится в этом же списке: к ней тоже можно вернуться.",
                       kb([[btn("✅ Да, вернуться", f"bc:ok:{value}")], [btn("❌ Отмена", "bc:list:0")]]), True)
            await cb.answer()
        else:
            keep = swap_base(copy_path(value))
            await show(cb.message, f"✅ База возвращена к {copy_text(value)}.\nВ ней: {inside}\n\n"
                       f"Прежняя база сохранена: {copy_text(keep)}.",
                       kb([[btn("🏠 Главное меню", "home")], [btn("🕓 К списку копий", "bc:list:0")]]), True)
            await cb.answer("Готово")


# --- поиск комплектующих (с 0.95) ------------------------------------------------------------------
# Как ещё называют категорию: «видеокарта 8 гб», «озу ddr4»
SEARCH_WORDS = {
    "mb": "материнская плата материнка мать материнские платы материнки", "cpu": "процессор процессоры проц",
    "ram": "оперативная память оперативка озу", "ssd": "ссд накопитель накопители диск диски",
    "hdd": "хдд жесткий диск жесткие диски накопитель накопители винчестер", "case": "корпус корпуса",
    "fan": "вентилятор вентиляторы", "gpu": "видеокарта видеокарты видяха видяхи", "psu": "блок питания бп блоки питания",
    "cooler": "кулер кулеры", "other": "прочее",
}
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
SEARCH_LIMIT = 10  # кнопок в каждом разделе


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


def search_text(part):
    """Всё, по чему ищется деталь: название, категория, характеристики, заметки (без цены и количества)."""
    data, lines = part["data"], [str(part["data"].get("name", "")), SEARCH_WORDS.get(part["cat"], "")]
    for fld in CATEGORIES[part["cat"]]["fields"]:
        value = data.get(fld["key"])
        if fld["key"] in ("name", "count", "price", "health", "v12_unit") or value in (None, "", [], "Есть", "Нет"):
            continue
        lines.append(("сокет " if fld["key"] == "socket" else "") + plain(fld, value, data))
        if fld["key"] == "size" and part["cat"] in ("ssd", "hdd") and isinstance(value, (int, float)) \
                and value >= 1000 and value % 1000 == 0:
            lines.append(f"{int(value // 1000)} тб")
    return "\n".join(lines).lower().replace("ё", "е")


def search_parts(query):
    """{"stock": группы одной модели, "open": [(сборка, детали)], "sold": детали и (сборка, детали)}.
    Подходит деталь, в которой есть все слова запроса. Только цифры ищутся лишь в названии."""
    query = query.lower().replace("ё", "е")
    words = [w for w in map(search_word_re, query.split()) if w]
    out = {"stock": [], "open": [], "sold": []}
    if not words or len(re.sub(r"[\W_]", "", query)) < 2:
        return out
    name_only = not re.search(r"[^\W\d_]", query)
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in conn.execute(f"SELECT {PART_COLS} FROM parts ORDER BY id DESC")]
        builds = {r["id"]: dict(r) for r in conn.execute(f"SELECT {BUILD_COLS} FROM builds ORDER BY id DESC")}
    free, inside, sold = [], {}, []
    for p in parts:
        if p["cat"] not in CATEGORIES:
            continue
        text = str(p["data"].get("name", "")).lower().replace("ё", "е") if name_only else search_text(p)
        if not all(w.search(text) for w in words):
            continue
        if p["build_id"] in builds:
            inside.setdefault(p["build_id"], []).append(p)
        elif p["sold_price"] is not None:
            sold.append((str(p["sold_at"]), p, None))
        else:
            free.append(p)
    order = list(CATEGORIES)
    free.sort(key=lambda p: (order.index(p["cat"]), str(p["data"].get("name", "")).lower()))
    out["stock"] = group_folders(free)
    for build_id, build in builds.items():
        found = inside.get(build_id, [])
        if not found and not all(w.search(build["name"].lower().replace("ё", "е")) for w in words):
            continue
        if build["status"] == "sold":
            sold.append((str(build["sold_at"]), build, found))
        else:
            out["open"].append((build, found))
    out["sold"] = [(item, found) for _, item, found in sorted(sold, key=lambda x: x[0], reverse=True)]
    return out


def search_all(query):
    return {"clients": search_clients(query), **search_parts(query)}


def found_count(found):
    return sum(map(len, found.values()))


# Опечатки (с 0.99): слова сравниваются в латинице, поэтому «райзн», «rysen» и «Ryzen» — почти одно и то же
FIX_PREFIX = "fx:"


def base_words():
    """({слово из базы в латинице: как показать}, {числа из базы})."""
    with closing(db()) as conn:
        parts = [_row_to_part(r) for r in conn.execute(f"SELECT {PART_COLS} FROM parts")]
        names = [r["name"] for r in conn.execute("SELECT name FROM builds UNION ALL SELECT name FROM clients")]
    parts = [p for p in parts if p["cat"] in CATEGORIES]
    texts = [str(p["data"].get("name", "")) for p in parts] + names + list({search_text(p) for p in parts})
    words, numbers = {}, set()
    for run in re.findall(r"[^\W\d_]+|\d+", "\n".join(texts)):
        if run.isdigit():
            numbers.add(run)
        elif len(run) > 2:
            words.setdefault(run.lower().translate(LATIN), run)
    for ru, en in SEARCH_ALIASES.items():  # «райзен» звучит не как ryzen, поэтому сравниваем и с русским написанием
        if en in words:
            words.setdefault(ru.translate(LATIN), words[en])
    return words, numbers


def near_number(a, b):
    """Одна ошибка в числе: не та цифра, лишняя, пропущенная или две соседние местами."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def suggest(query, limit=3):
    """Похожие запросы, по которым в базе точно что-то есть. Сам бот ничего не заменяет, выбирает человек."""
    query = " ".join(query.split())
    runs = re.findall(r"[^\W\d_]+|\d+", query)
    if not runs or len(runs) > 6:
        return []
    words, numbers = base_words()
    variants = []
    for run in runs:
        near = []
        if run.isdigit() and len(run) > 2:
            near = [(0.2 if len(n) == len(run) else 0.3, n) for n in sorted(numbers) if near_number(run, n)]
        elif not run.isdigit() and len(run) > 2:
            latin = run.lower().translate(LATIN)
            near = [(1 - ratio, words[w]) for w in words
                    if words[w].lower() != run.lower() and (ratio := difflib.SequenceMatcher(None, latin, w).ratio()) >= 0.75]
        variants.append([(0, run)] + sorted(near)[:4])
    out, seen = [], {query.lower()}
    for combo in sorted(itertools.product(*variants), key=lambda c: sum(x[0] for x in c))[:60]:
        fixed = iter(x[1] for x in combo)
        text = re.sub(r"[^\W\d_]+|\d+", lambda _: next(fixed), query)
        if text.lower() in seen or len((TEST_MARK + FIX_PREFIX + text).encode()) > 64:
            continue
        seen.add(text.lower())
        if found_count(search_all(text)):
            out.append(text)
            if len(out) == limit:
                break
    return out


@dp.callback_query(F.data.startswith(FIX_PREFIX))
async def cb_fixed_query(cb: CallbackQuery):
    query = cb.data[len(FIX_PREFIX):]
    await show_found(cb.message, query, search_all(query), edit=True)
    await cb.answer()


def found_build_label(build, parts):
    names = ", ".join(title_in_build(p) for p in parts[:2]) + ("…" if len(parts) > 2 else "")
    return build["name"] + (f" · {names}" if parts else "")


async def show_found(message, query, found, edit):
    """Находки: склад, сборки, проданное. Кнопки открывают карточку новым сообщением, список остаётся."""
    query = " ".join(query.split())
    query = query if len(query) <= 60 else query[:59] + "…"
    if not found_count(found):
        fixes = [[btn(f"🔍 {text}", FIX_PREFIX + text)] for text in suggest(query)]
        await show(message, f"🔍 <b>{esc(query)}</b>\n\nНичего не нашёл ни на складе, ни в сборках, ни в проданном, ни среди "
                   "клиентов и продавцов." + ("\n\nВозможно, вы имели в виду:" if fixes else ""),
                   kb(fixes + [[btn("🧩 Комплектующие", "parts"), btn("🏠 Главное меню", "home")]]), edit)
        return
    lines, rows = [f"🔍 <b>{esc(query)}</b>", ""], []
    if found["clients"]:
        lines.append(f"👥 Клиенты и продавцы: {len(found['clients'])}")
        rows += [[btn(f"👤 {c['name']}", f"f:cl:{c['id']}")] for c in found["clients"][:SEARCH_LIMIT]]
    if found["stock"]:
        lines.append(f"📦 На складе: <b>{sum(part_count(p) for g in found['stock'] for p in g)} шт.</b>")
        for group in found["stock"][:SEARCH_LIMIT]:
            first = group[0]
            if len(group) > 1:
                rows.append([btn(folder_label(group), f"f:fold:{first['id']}")])
            else:
                rows.append([icon_btn(first["cat"], part_label(first, with_price=True), f"f:view:{first['id']}")])
    elif found["open"] or found["sold"]:
        lines.append("📦 На складе: нет")
    if found["open"]:
        lines.append(f"🛠 В сборках: {len(found['open'])}")
        for build, parts in found["open"][:SEARCH_LIMIT]:
            rows.append([btn(f"🛠 {found_build_label(build, parts)}", f"f:bld:{build['id']}")])
    if found["sold"]:
        lines.append(f"💵 Продано: {len(found['sold'])}")
        for item, parts in found["sold"][:SEARCH_LIMIT]:
            if parts is None:
                label, target = title_in_build(item), "view"
            else:
                label, target = f"🛠 {found_build_label(item, parts)}", "bld"
            rows.append([btn(f"💵 {day_text(item['sold_at'])} · {label} → {money_text(item['sold_price'] or 0)}",
                             f"f:{target}:{item['id']}")])
    if any(len(items) > SEARCH_LIMIT for items in found.values()):
        lines.append(f"\n<i>В каждом разделе показаны первые {SEARCH_LIMIT}. Добавь слово, чтобы уточнить.</i>")
    rows.append([btn("🏠 Главное меню", "home")])
    await show(message, "\n".join(lines), kb(rows), edit)


@dp.callback_query(F.data.regexp(r"^f:(view|fold|bld|cl):\d+$"))
async def cb_found(cb: CallbackQuery):
    _, target, item_id = cb.data.split(":")
    screen = {"view": show_card, "bld": show_build, "fold": show_folder, "cl": show_client}[target]
    await screen(cb.message, int(item_id), edit=False)
    await cb.answer()


# --- обычное сообщение: поиск или деньги (деньги с 0.9.2, поиск с 0.95) ------------------------------
# Срабатывает, только если бот сейчас ничего не спрашивает: ответы на вопросы ловят обработчики выше.
# Есть сумма («456», «456 бензин», «такси 20») -> бот спрашивает, что это. Суммы нет -> сразу поиск.
@dp.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def on_free_text(message: Message, state: FSMContext):
    parsed, found = parse_money(message.text) or parse_note_money(message.text), search_all(message.text)
    if len(re.sub(r"\D", "", message.text)) >= 9 and re.fullmatch(r"\+?[\d\s()\-]+", message.text.strip()):
        parsed = None  # столько цифр — это номер телефона, а не деньги
        if not found_count(found):
            await show_found(message, message.text, found, edit=False)
            return
    if parsed is None or parsed[0] <= 0:
        if re.fullmatch(r"[\d.,\s]+", message.text):
            await message.answer("Не понял сумму 🤔 Чтобы записать деньги, напиши число, "
                                 "можно с пометкой: 456 или такси 20.")
            return
        await show_found(message, message.text, found, edit=False)
        return
    count = found_count(found)
    if not money_started():
        if count:
            await show_found(message, message.text, found, edit=False)
            return
        await message.answer("В базе такого нет. А чтобы записывать расходы и вложения, "
                             "сначала введи, сколько денег на руках сейчас.",
                             reply_markup=kb([[btn("▶️ Ввести деньги на руках", "capm:start")]]))
        return
    amount, note = parsed
    rows = [[btn("🧾 Расход бизнеса", "qm:biz"), btn("🔧 Доход за работу", "qm:srv")],
            [btn("➖ Личная трата", "qm:out"), btn("➕ Вложение", "qm:in")]]
    if count:
        rows.append([btn(f"🔍 Найти в базе ({count})", "qm:find")])
    elif note or (amount >= 1000 and amount % 50):  # «ртх 3600», «5060»: похоже на модель с ошибкой, а не на деньги
        rows += [[btn(f"🔍 Возможно, это {text}", FIX_PREFIX + text)] for text in suggest(message.text, 1)]
    rows.append([btn("❌ Отмена", "qm:no")])
    sent = await message.answer(
        f"💵 <b>{money_text(amount)}</b>" + (f" · {esc(note)}" if note else "") + "\n\nЧто это?",
        reply_markup=kb(rows))
    quick = dict((await state.get_data()).get("quick") or {})
    quick[sent.message_id] = (amount, note, message.text)  # у каждого вопроса своя сумма: можно несколько подряд
    await state.update_data(quick=quick)


@dp.callback_query(F.data.startswith("qm:"))
async def cb_quick_money(cb: CallbackQuery, state: FSMContext):
    kind = cb.data.split(":")[1]
    quick = dict((await state.get_data()).get("quick") or {})
    parsed = quick.pop(cb.message.message_id, None)
    if kind == "no":
        await state.update_data(quick=quick)
        await show(cb.message, "Отменено, ничего не записано.", kb([[btn("🏠 Главное меню", "home")]]), True)
        await cb.answer()
        return
    if parsed is None or kind not in ("in", "out", "biz", "srv", "find"):
        await cb.answer("Вопрос устарел. Напиши ещё раз.", show_alert=True)
        return
    amount, note, text = parsed
    if kind == "find":
        await state.update_data(quick=quick)
        await show_found(cb.message, text, search_all(text), edit=True)
        await cb.answer()
        return
    error = record_money(kind, amount, note)
    if error:
        await cb.answer(error, show_alert=True)
        return
    await state.update_data(quick=quick)
    move, cap = list_money()[0], capital()
    await show(cb.message,
               f"✅ Записал\n{esc(money_line(move))}\n\n💵 Наличка: <b>{money_text(cap['cash'])}</b>\n"
               f"💰 Капитал: <b>{money_text(cap['total'])}</b>",
               kb([[btn("↩️ Удалить эту запись", f"capd:{move['id']}")],
                   [btn("💰 Капитал", "cap"), btn("🏠 Главное меню", "home")]]), True)
    await cb.answer("Записано")


# Последний обработчик: ловит старые кнопки, которые уже ничего не делают
@dp.callback_query()
async def cb_unknown(cb: CallbackQuery):
    await cb.answer("Кнопка устарела. Нажми «📋 Меню» внизу", show_alert=True)


# ---------------------------------------------------------------------------
def ensure_single_instance():
    """Занимает локальный порт. Если он занят, значит бот уже запущен в другом окне."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        raise SystemExit(
            "Бот уже запущен в другом окне консоли! Две копии бота мешают друг другу.\n"
            "Закрой все окна с ботом (или завершите python.exe в диспетчере задач) "
            "и запусти заново."
        )
    return sock


async def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN. Открой файл .env рядом с main.py и впиши токен после BOT_TOKEN=")
    # Логи в обычный вывод: Railway красит всё из потока ошибок в красный, даже INFO
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if len(ALLOWED_IDS) > 1:
        print(f"Доступ: {len(ALLOWED_IDS)} человек, владелец — первый id в OWNER_ID")
    lock = ensure_single_instance()  # переменную не удалять: порт держится, пока она жива
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    upgrade_test_copies()
    if not OWNER_ID:
        print("ВНИМАНИЕ: OWNER_ID не задан, бот отвечает всем, кто его найдёт.")
    print(f"База: {DB_PATH}")
    bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(TestLabelMiddleware())
    try:
        await bot.set_my_commands(BOT_COMMANDS)  # список команд в меню Telegram (кнопка «/»)
    except Exception:
        logging.exception("Не получилось задать команды бота")
    await announce_update(bot)
    backup_task = asyncio.create_task(daily_backup(bot))
    reminder_task = asyncio.create_task(reminder_loop(bot))
    print("Бот запущен. Остановить: Ctrl+C")
    try:
        await dp.start_polling(bot)
    finally:
        backup_task.cancel()
        reminder_task.cancel()
        lock.close()


if __name__ == "__main__":
    asyncio.run(main())

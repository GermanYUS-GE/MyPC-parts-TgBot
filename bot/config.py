"""Настройки бота: файл .env, папка с базой, часы копий и напоминаний, значения по умолчанию."""
import os
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent  # папка проекта, где лежит main.py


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


load_env(ROOT / ".env")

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
DATA_DIR = Path(os.getenv("DATA_DIR") or ROOT)
DB_PATH = DATA_DIR / "warehouse.db"

# Автобэкап: раз в день в это время (по TZ_HOURS) бот тихо обновляет закреплённый файл базы
BACKUP_HOUR = 23

# Планы без указанного времени (с 0.97) напоминают о себе в этот час нужного дня
REMIND_HOUR = 11

VERSION = "1.0"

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

HISTORY_LIMIT = 30  # сколько последних продаж показывать кнопками
CLIENTS_PAGE = 10    # сколько клиентов, продавцов и планов на одной странице

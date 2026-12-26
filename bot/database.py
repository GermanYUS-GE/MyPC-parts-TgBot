"""База SQLite: подключение, создание таблиц и простые настройки (таблица settings)."""
import json
import sqlite3
from contextlib import closing
from contextvars import ContextVar

from bot import config
from bot.catalog import CATEGORIES


# Таблица parts: у каждой детали есть id, категория
# и JSON с её характеристиками. Новые поля можно добавлять без переделки базы.

# Тестовый режим (с 0.9.1): путь к временной копии базы для того, чьё сообщение сейчас обрабатывается.
# None — обычная работа с основной базой. Ставит TestModeMiddleware, у каждого чата режим свой.
TEST_DB = ContextVar("test_db", default=None)


def db():
    conn = sqlite3.connect(TEST_DB.get() or config.DB_PATH)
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

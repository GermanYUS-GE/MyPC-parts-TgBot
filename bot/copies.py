"""Копии базы на сервере: создание по дням, хранение, возврат."""
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta

from bot import config, dates
from bot.config import BACKUP_HOUR
from bot.database import db, get_setting_number, get_setting_text, init_db, set_setting
from bot.dates import day_text
from bot.plan_records import REMIND_RETRY
from bot.texts import plural
from bot.ui import _ICON_CACHE


def db_snapshot():
    """Целостная копия базы (даже если в неё сейчас пишут) в виде байтов."""
    tmp = config.DATA_DIR / "warehouse.snapshot.db"
    with closing(db()) as src, closing(sqlite3.connect(tmp)) as dst:
        src.backup(dst)
    data = tmp.read_bytes()
    tmp.unlink(missing_ok=True)
    return data


# --- копии базы на сервере (с 0.98) ---
# Папка copies рядом с базой. auto_… — по расписанию, before_… — база перед возвратом или /restore.
COPY_RE = re.compile(r"(auto|before)_(\d{4}-\d\d-\d\d)_(\d\d)(\d\d)(\d\d)")
COPY_EVERY, COPY_KEEP = (1, 2, 3, 7), (7, 14, 30, 60)
COPY_LIMITS = {"every": 30, "keep": 365}


def is_owner(user_id):
    return bool(config.OWNER_ID) and user_id == config.OWNER_ID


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
    folder = config.DATA_DIR / "copies"
    names = [p.stem for p in folder.glob("*.db") if COPY_RE.fullmatch(p.stem)] if folder.exists() else []
    return sorted(names, key=lambda n: n.split("_", 1)[1], reverse=True)


def copy_path(name):
    return config.DATA_DIR / "copies" / f"{name}.db"


def copy_day(name):
    return date.fromisoformat(COPY_RE.fullmatch(name)[2])


def copy_text(name):
    kind, day, hour, minute, _ = COPY_RE.fullmatch(name).groups()
    return f"{day_text(day)} {hour}:{minute}" + (" · перед возвратом" if kind == "before" else "")


def make_copy(kind):
    """Копия текущей базы. Файл получает своё имя, только когда записан целиком и проверен."""
    folder = config.DATA_DIR / "copies"
    folder.mkdir(parents=True, exist_ok=True)
    name, tmp = f"{kind}_{dates.now_dt().strftime('%Y-%m-%d_%H%M%S')}", folder / "new.tmp"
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
    now, old = dates.now_dt(), [n for n in list_copies() if n.startswith("auto_")]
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

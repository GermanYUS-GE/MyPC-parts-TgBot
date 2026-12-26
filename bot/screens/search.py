"""Поиск по складу, сборкам, проданному и клиентам, подсказки при опечатках."""
import difflib
import itertools
import re
from contextlib import closing

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.cards import folder_label, group_folders
from bot.catalog import CATEGORIES
from bot.client_book import search_clients
from bot.database import PART_COLS, db
from bot.dates import day_text
from bot.parsing import LATIN, SEARCH_ALIASES, search_word_re
from bot.storage import BUILD_COLS, _row_to_part
from bot.texts import esc, money_text, part_count, part_label, plain, title_in_build
from bot.ui import btn, icon_btn, kb, show
from bot.screens.builds import show_build, show_folder
from bot.screens.clients import show_client
from bot.screens.stock import show_card
from bot.screens.testmode import TEST_MARK

router = Router()


# --- поиск комплектующих (с 0.95) ---
# Как ещё называют категорию: «видеокарта 8 гб», «озу ddr4»
SEARCH_WORDS = {
    "mb": "материнская плата материнка мать материнские платы материнки", "cpu": "процессор процессоры проц",
    "ram": "оперативная память оперативка озу", "ssd": "ссд накопитель накопители диск диски",
    "hdd": "хдд жесткий диск жесткие диски накопитель накопители винчестер", "case": "корпус корпуса",
    "fan": "вентилятор вентиляторы", "gpu": "видеокарта видеокарты видяха видяхи", "psu": "блок питания бп блоки питания",
    "cooler": "кулер кулеры", "other": "прочее",
}
SEARCH_LIMIT = 10  # кнопок в каждом разделе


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


@router.callback_query(F.data.startswith(FIX_PREFIX))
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


@router.callback_query(F.data.regexp(r"^f:(view|fold|bld|cl):\d+$"))
async def cb_found(cb: CallbackQuery):
    _, target, item_id = cb.data.split(":")
    screen = {"view": show_card, "bld": show_build, "fold": show_folder, "cl": show_client}[target]
    await screen(cb.message, int(item_id), edit=False)
    await cb.answer()

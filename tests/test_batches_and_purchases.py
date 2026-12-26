"""Проверка 0.8.5 без Telegram: «Прочее», папки, «Штуки отличаются», покупка целиком."""
import asyncio
import inspect

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from tests.helpers import m

LOG = []


class Msg:
    message_id = 1

    class chat:
        id = 1

    class from_user:
        id = 1

    def __init__(self, text=None):
        self.text = text

    async def edit_text(self, text, reply_markup=None):
        LOG.append(("edit", text, reply_markup))

    async def answer(self, text, reply_markup=None):
        LOG.append(("send", text, reply_markup))
        return self


class CB:
    def __init__(self, data):
        self.data, self.message, self.alert, self.show_alert = data, Msg(), None, False

    async def answer(self, text=None, show_alert=False):
        self.alert, self.show_alert = text, show_alert


class FakeBot:
    async def edit_message_reply_markup(self, **kw):
        pass


BOT = FakeBot()


def buttons():
    markup = LOG[-1][2]
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def button_texts():
    markup = LOG[-1][2]
    return [b.text for row in markup.inline_keyboard for b in row] if markup else []


def last_text():
    return LOG[-1][1]


STATE = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))


async def click(handler, data):
    cb = CB(data)
    if len(inspect.signature(handler).parameters) == 1:
        await handler(cb)
    else:
        await handler(cb, STATE)
    return cb


async def type_text(handler, text):
    await handler(Msg(text), STATE, BOT)


async def pick(data):
    """Нажать кнопку вопроса пошагового ввода (opt:/skip:/mdone:)."""
    if data.startswith("opt:"):
        await m.cb_option(CB(data), STATE)
    elif data.startswith("skip:"):
        await m.cb_skip(CB(data), STATE)
    elif data.startswith("mdone:"):
        await m.cb_multi_done(CB(data), STATE)


def free(cat):
    return m.list_parts(cat)


async def run():
    m.init_db()
    with m.closing(m.db()) as conn:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(parts)")]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "lot_id" in cols and "lots" in tables, "в базе появились parts.lot_id и таблица lots"
    m.init_db()  # повторно — без ошибок
    assert m.VERSION >= "0.8.5", "версия не старее 0.8.5"

    # ---------- 1. Категория «Прочее» ----------
    texts = [b.text for row in m.parts_menu().inline_keyboard for b in row]
    datas = [b.callback_data for row in m.parts_menu().inline_keyboard for b in row]
    assert datas[0] == "lot" and "Покупка целиком" in texts[0], (
        "«🛒 Покупка целиком» — первая кнопка в Комплектующих")
    assert "cat:other" in datas and datas.index("cat:other") == datas.index("cat:fan") + 1, (
        "«Прочее» — последняя категория, после вентиляторов")
    assert "other" in m.ICON_KEYS, "у «Прочего» можно поменять иконку"
    await click(m.cb_add, "add:other")
    await type_text(m.on_text, "Wi-Fi адаптер TP-Link")
    await pick("skip:count")
    await type_text(m.on_text, "25")
    await pick("skip:notes")
    other = [p for p in free("other") if p["data"]["name"] == "Wi-Fi адаптер TP-Link"]
    assert len(other) == 1 and other[0]["data"]["count"] == 1 and other[0]["data"]["price"] == 25, (
        "«Прочее» добавлено: количество по умолчанию 1, цена 25")
    oid = other[0]["id"]
    await click(m.cb_view, f"view:{oid}")
    assert f"build:{oid}" not in buttons(), "у «Прочего» нет «Начать сборку с этой детали»"
    cb = await click(m.cb_build_from_card, f"build:{oid}")
    assert cb.show_alert and "не добавляется" in (cb.alert or ""), "«Прочее» в сборку не кладётся"
    await m.show_new_build(Msg(), edit=True)
    assert "bpick:0:other" not in buttons(), "в новой сборке нет кнопки «Прочее»"

    # ---------- 2. Папки ----------
    ssd = m.add_part("ssd", {"name": "Samsung 870", "size": 500, "interface": "SATA",
                             "count": 5, "health": 100, "price": 250})
    await click(m.cb_category, "cat:ssd")
    labels = button_texts()
    assert any(t.startswith("Samsung 870") for t in labels), "одна запись модели — обычная строка, без папки"

    # ---------- 3. Штуки отличаются ----------
    await click(m.cb_view, f"view:{ssd}")
    assert f"diff:{ssd}" in buttons(), "в карточке партии есть «🔀 Штуки отличаются»"
    await click(m.cb_diff, f"diff:{ssd}")
    fields = buttons()
    hidx = [f["key"] for f in m.CATEGORIES["ssd"]["fields"]].index("health")
    assert f"difff:{ssd}:{hidx}" in fields, "можно выбрать «Здоровье»"
    keys = [m.CATEGORIES["ssd"]["fields"][int(d.split(":")[2])]["key"] for d in fields if d.startswith("difff:")]
    assert not {"name", "count", "price"} & set(keys), "нельзя выбрать название, количество и цену"
    await click(m.cb_diff_field, f"difff:{ssd}:{hidx}")
    assert f"diffq:{ssd}:{hidx}:4" in buttons() and f"diffq:{ssd}:{hidx}:5" not in buttons(), (
        "сколько штук отличаются: от 1 до 4 из 5")
    await click(m.cb_diff_quantity, f"diffq:{ssd}:{hidx}:1")
    assert "Штуки отличаются" in last_text() and "У остальных: 100 %" in last_text(), "вопрос про новое значение"
    await type_text(m.on_text, "100")
    assert "уже у всей партии" in LOG[-2][1], "такое же значение не принимается"
    await type_text(m.on_text, "87")
    assert ("Поровну — примерно 50" in last_text() and "Отличается: 1 шт." in last_text()
          and "себестоимость, а не рыночная" in last_text()), "экран цены: примерно 50 за штуку"
    await type_text(m.on_diff_price, "250")
    assert "Не понял цену" in last_text(), "цена не может быть равна цене всей партии"
    await type_text(m.on_diff_price, "0")
    assert "Не понял цену" in last_text(), "цена не может быть 0"
    await type_text(m.on_diff_price, "55")
    rows = [p for p in free("ssd") if p["data"]["name"] == "Samsung 870"]
    by_health = {p["data"]["health"]: p for p in rows}
    assert (len(rows) == 2 and by_health[87]["data"]["count"] == 1 and by_health[87]["data"]["price"] == 55
          and by_health[100]["data"]["count"] == 4 and by_health[100]["data"]["price"] == 195), "1 шт. 87% за 55, остальные 4 шт. 100% за 195 — сумма 250"

    # ещё одна штука 87% «поровну»: сливается с уже отделённой строкой
    await click(m.cb_diff_field, f"difff:{ssd}:{hidx}")
    await click(m.cb_diff_quantity, f"diffq:{ssd}:{hidx}:1")
    await type_text(m.on_text, "87")
    await click(m.cb_diff_equal, "diffeq")
    rows = [p for p in free("ssd") if p["data"]["name"] == "Samsung 870"]
    by_health = {p["data"]["health"]: p for p in rows}
    assert (len(rows) == 2 and by_health[87]["data"]["count"] == 2 and by_health[87]["data"]["price"] == 103.75
          and by_health[100]["data"]["count"] == 3 and by_health[100]["data"]["price"] == 146.25), f"вторая такая же штука поровну слилась: 2 шт. 87% и 3 шт. 100% {[p['data'] for p in rows]}"

    # папка в списке
    await click(m.cb_category, "cat:ssd")
    folder = [(t, d) for t, d in zip(button_texts(), buttons()) if d.startswith("fold:")]
    assert any(t == "📂 Samsung 870 ×5" for t, _ in folder), f"в списке папка «📂 Samsung 870 ×5» {folder}"
    await click(m.cb_folder, folder[0][1])
    inside = button_texts()
    assert (any(t.startswith("×3 · Здоровье 100 %") for t in inside)
          and any(t.startswith("×2 · Здоровье 87 %") for t in inside)), f"внутри папки видно только отличие: здоровье {inside}"
    assert not any("SATA" in t or "500" in t.split("·")[1] for t in inside if "·" in t), (
        "одинаковые характеристики внутри папки не повторяются")
    card_id = int(buttons()[0].split(":")[1])
    await click(m.cb_view, f"view:{card_id}")
    assert "fold:" in " ".join(buttons()), "из карточки — назад в папку"

    # папка при выборе в сборку
    await m.show_pick(Msg(), "ssd", 0)
    assert any(d.startswith("bfold:0:") for d in buttons()), "в выборе для сборки — тоже папка"
    fd = [d for d in buttons() if d.startswith("bfold:0:")][0]
    await click(m.cb_build_folder, fd)
    assert all(d.startswith("bsel:0:") or d.startswith("bpick:") for d in buttons()), (
        "внутри папки для сборки — выбор строки")

    # ---------- 4. Деление цены покупки ----------
    items = [
        {"cat": "gpu", "data": {"name": "RTX 3060", "vram": 12, "vram_type": "GDDR6", "count": 1}, "fixed": None},
        {"cat": "cpu", "data": {"name": "Ryzen 5 3600", "socket": "AM4", "freq": 3.6, "cores": 6,
                                "threads": 12, "count": 1}, "fixed": None},
        {"cat": "case", "data": {"name": "Корпус", "count": 1}, "fixed": None},
        {"cat": "other", "data": {"name": "Мышь", "count": 1}, "fixed": None},
    ]
    shares, problem = m.lot_shares(400, items)
    assert problem is None and sum(shares) == 400, f"доли в сумме ровно 400 {shares}"
    assert all(s == int(s) for s in shares), "доли целые"
    assert shares[0] > shares[1] > shares[2] > shares[3], "видеокарта > процессор > корпус > мышь"
    items[0]["fixed"] = 200
    shares, problem = m.lot_shares(400, items)
    assert shares[0] == 200 and sum(shares) == 400 and problem is None, (
        f"вписано 200 у видеокарты, остаток 200 по весам {shares}")
    for it, v in zip(items, (200, 150, 100, 50)):
        it["fixed"] = v
    shares, problem = m.lot_shares(400, items)
    assert problem and "разница 100" in problem, "цены у всех, сумма 500 ≠ 400 — бот показывает разницу"
    draft = {"price": 400, "items": items}
    assert m.lot_fit(draft) and [it["fixed"] for it in items] == [160, 120, 80, 40], (
        f"подогнать пропорционально: × 0,8 {[it['fixed'] for it in items]}")
    items[0]["fixed"], items[1]["fixed"] = 300, 200
    shares, problem = m.lot_shares(400, items)
    assert bool(problem), "вписанные не сходятся с ценой покупки — сохранить нельзя"
    odd = [{"cat": "fan", "data": {"name": "f", "count": 1}, "fixed": None} for _ in range(3)]
    shares, _ = m.lot_shares(100, odd)
    assert sum(shares) == 100 and sorted(shares) == [33, 33, 34], f"остаток от округления — одной детали {shares}"

    # ---------- 5. Покупка целиком через кнопки ----------
    m.drop_draft(1)
    await click(m.cb_lot, "lot")
    assert "Сколько заплатил" in last_text(), "покупка: сначала общая цена"
    await type_text(m.on_lot_price, "0")
    assert "Не понял цену" in last_text(), "цена покупки 0 не принимается"
    await type_text(m.on_lot_price, "400")
    assert "Когда купил" in last_text(), "потом дата"
    await type_text(m.on_lot_day, "05.12.2026")
    assert m.load_draft(1) == {"price": 400, "day": "2026-12-05", "items": []}, "черновик покупки сохранён в базе"
    assert "lotcat:gpu" in buttons() and "lotcat:other" in buttons(), "выбор категории детали"
    await click(m.cb_lot_category, "lotcat:gpu")
    assert "Покупка целиком" in last_text() and "Шаг 1 из 5" in last_text(), "шаги без цены (5 вместо 6)"
    await type_text(m.on_text, "RTX 3060")
    vram = m.CATEGORIES["gpu"]["fields"][1]["options"].index("12")
    await pick(f"opt:vram:{vram}")
    vt = m.CATEGORIES["gpu"]["fields"][2]["options"].index("GDDR6")
    await pick(f"opt:vram_type:{vt}")
    await pick("opt:count:0")
    assert "Особенности" in last_text(), "после количества — сразу заметки, цену не спрашивает"
    await pick("skip:notes")
    assert "Добавлено" in last_text() and buttons() == ["lotadd", "lotv"], (
        "после детали: «Ещё деталь» / «К распределению цены»")
    await click(m.cb_lot_add, "lotadd")
    await click(m.cb_lot_category, "lotcat:case")
    await type_text(m.on_text, "Zalman S2")
    await pick("opt:count:0")
    await pick("skip:notes")
    await click(m.cb_lot_add, "lotadd")
    await click(m.cb_lot_category, "lotcat:ram")
    await type_text(m.on_text, "Kingston Fury")
    await pick("opt:ram_type:2")       # DDR4
    await pick("opt:count:1")          # 2 планки
    await pick("opt:size:3")           # 8 ГБ
    await type_text(m.on_text, "3200")
    await pick("opt:kind:0")
    d = m.load_draft(1)
    assert len(d["items"]) == 3 and all("price" not in it["data"] for it in d["items"]), (
        "в черновике 3 детали без цены")

    # «бросил на полпути»: «📋 Меню» и снова «Покупка целиком» — предлагает продолжить
    await STATE.clear()
    await click(m.cb_lot, "lot")
    assert buttons()[:2] == ["lotv", "lotnew"] and "недописанная" in last_text(), "продолжить или начать заново"
    await click(m.cb_lot_view, "lotv")
    text = last_text()
    assert ("RTX 3060" in text and "Zalman S2" in text and "Kingston Fury ×2" in text
          and "себестоимость, а не рыночная" in text), "экран долей с подписью про себестоимость"
    assert "lotsave" in buttons() and "lotfit" not in buttons(), "можно сохранить; «подогнать» не нужно"

    # вписать цену корпусу
    await click(m.cb_lot_fix, "lotfix:1")
    await type_text(m.on_lot_fix, "500")
    assert "больше" in last_text() and "lotsave" in buttons(), "вписанная цена больше покупки — предупреждение"
    cb = await click(m.cb_lot_save, "lotsave")
    assert cb.show_alert and m.load_draft(1) is not None, "и сохранить нельзя, пока не поправишь"
    await click(m.cb_lot_fix, "lotfix:1")
    await type_text(m.on_lot_fix, "30")
    d = m.load_draft(1)
    shares, _ = m.lot_shares(d["price"], d["items"])
    assert d["items"][1]["fixed"] == 30 and shares[1] == 30 and sum(shares) == 400, (
        f"корпус 📌 30, сумма 400 {shares}")
    assert "📌" in last_text(), "закреплённая цена помечена 📌"
    await click(m.cb_lot_unfix, "lotunfix:1")
    assert m.load_draft(1)["items"][1]["fixed"] is None, "закрепление можно снять"
    await click(m.cb_lot_fix, "lotfix:1")
    await type_text(m.on_lot_fix, "30")

    # исправить характеристику детали в черновике
    await click(m.cb_lot_edit, "lotedit:0")
    assert not any(d.endswith(":4") and d.startswith("lotef:0:") for d in buttons()), (
        "цену в черновике не правят через «Изменить»")
    await click(m.cb_lot_edit_field, "lotef:0:0")
    await type_text(m.on_text, "RTX 3060 Ti")
    assert m.load_draft(1)["items"][0]["data"]["name"] == "RTX 3060 Ti", "название детали в черновике исправлено"

    # убрать и вернуть
    await click(m.cb_lot_add, "lotadd")
    await click(m.cb_lot_category, "lotcat:other")
    await type_text(m.on_text, "Мышь")
    await pick("skip:count")
    await pick("skip:notes")
    await click(m.cb_lot_remove, "lotrm:3")
    assert len(m.load_draft(1)["items"]) == 3, "деталь убрана из покупки"

    # сохранить
    before = {c: len(free(c)) for c in ("gpu", "case", "ram")}
    d = m.load_draft(1)
    shares, _ = m.lot_shares(d["price"], d["items"])
    await click(m.cb_lot_save, "lotsave")
    assert "сохранена" in last_text() and m.load_draft(1) is None, "покупка сохранена, черновик удалён"
    with m.closing(m.db()) as conn:
        lot = dict(conn.execute("SELECT * FROM lots ORDER BY id DESC LIMIT 1").fetchone())
        saved = [m._row_to_part(r) for r in conn.execute(
            f"SELECT {m.PART_COLS} FROM parts WHERE lot_id = ? ORDER BY id", (lot["id"],))]
    assert lot["price"] == 400 and lot["day"] == "2026-12-05", "покупка: 400, 05.12.2026"
    assert len(saved) == 3 and sum(p["data"]["price"] for p in saved) == 400, "3 детали, сумма цен ровно 400"
    assert [p["data"]["price"] for p in saved] == shares, "цены как на экране долей"
    assert all(p["added_at"] == "2026-12-05" for p in saved), "у всех общая дата поступления"
    assert all(len(free(c)) == before[c] + 1 for c in before), "детали на складе"
    await click(m.cb_view, f"view:{saved[0]['id']}")
    assert "🛒 Из покупки 05.12.2026 за 400" in last_text(), "в карточке: «Из покупки 05.12.2026 за 400»"

    # деталь из покупки: отделение и возврат сохраняют связь с покупкой
    ram = [p for p in saved if p["cat"] == "ram"][0]
    new_id = m.split_part(ram["id"], 1)
    assert m.get_part(new_id)["lot_id"] == lot["id"], "отделённая штука помнит покупку"
    bid = m.create_build()
    m.assign_part(new_id, bid)
    back_id = m.release_part(new_id)
    assert back_id == ram["id"] and m.get_part(ram["id"])["data"]["count"] == 2, (
        "вернулась из сборки — слилась со своей покупкой")
    m.delete_build(bid)
    # такая же модель не из покупки — не сливается с ней
    plain_ram = m.add_part("ram", dict(ram["data"], count=1, price=30))
    m.set_added_at(plain_ram, "2026-12-05")
    bid = m.create_build()
    m.assign_part(plain_ram, bid)
    assert m.release_part(plain_ram) == plain_ram, "такая же деталь не из покупки не сливается с ней"
    m.delete_build(bid)
    await click(m.cb_category, "cat:ram")
    assert any(t.startswith("📂 Kingston Fury") for t in button_texts()), "а в списке лежит в той же папке"

    # пустая покупка не сохраняется
    m.save_draft(1, {"price": 100, "day": None, "items": []})
    cb = await click(m.cb_lot_save, "lotsave")
    assert cb.show_alert, "пустую покупку сохранить нельзя"
    await click(m.cb_lot_delete_ok, "lotdelok")
    assert m.load_draft(1) is None, "черновик можно удалить"

    # черновик у каждого пользователя свой
    m.save_draft(2, {"price": 50, "day": None, "items": []})
    assert m.load_draft(1) is None and m.load_draft(2)["price"] == 50, "черновик у каждого свой"
    m.drop_draft(2)


def test_batches_and_purchases():
    m.ALLOWED_IDS[:] = [1, 2]
    m.OWNER_ID = 1
    asyncio.run(run())

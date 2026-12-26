"""Проверка 0.95: поиск обычным сообщением и расходы бизнеса текстом («такси 20»)."""
import asyncio

from aiogram.methods import EditMessageText, SendMessage

from tests.helpers import A, OUT, alert, datas, labels, last_id, m, main_dump, press, say, texts


def ids(query):
    f = m.search_parts(query)
    return {p["id"] for g in f["stock"] for p in g}


async def run():
    m.init_db()
    with m.closing(m.db()) as c, c:
        for t in ("parts", "builds", "expenses", "money", "capital_snaps", "lots"):
            c.execute(f"DELETE FROM {t}")
    add = m.add_part
    gpu = add("gpu", {"name": "MSI RTX 3060 Ventus", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": 200})
    cpu = add("cpu", {"name": "Ryzen 5 5600X", "socket": "AM4", "freq": 3.7, "cores": 6, "threads": 12, "count": 1, "price": 90})
    i5 = add("cpu", {"name": "Core i5-12400F", "socket": "LGA1700", "freq": 2.5, "cores": 6, "threads": 12, "count": 1, "price": 100})
    ram = add("ram", {"name": "Kingston Fury", "ram_type": "DDR4", "count": 2, "size": 16, "freq": 3200, "price": 60})
    ram5 = add("ram", {"name": "Kingston Fury", "ram_type": "DDR5", "count": 1, "size": 16, "freq": 5600, "price": 70})
    hdd = add("hdd", {"name": "WD Blue", "size": 1000, "count": 1, "state": "Хорошо (Good)", "price": 20})
    cool = add("cooler", {"name": "Башенный кулер", "ctype": "Башенный", "count": 1, "price": 10, "notes": "жёлтый <b>"})
    dual = add("gpu", {"name": "RTX 3060 Dual", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": 190})
    gone = add("gpu", {"name": "RTX 3060 Gaming", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": 180})
    b_open = m.create_build()
    m.assign_part(dual, b_open)
    m.rename_build(b_open, "Офисный ПК")
    b_sold = m.create_build()
    m.assign_part(gone, b_sold)
    m.sell_build(b_sold, 250, 180)
    m.sell_part(ram5, 95)

    for query, want in [("ryzen", {cpu}), ("райзен 5600", {cpu}), ("RTX3060", {gpu}), ("rtx 3060", {gpu}), ("3060", {gpu}),
                        ("60", set()), ("i5 12400", {i5}), ("12400f", {i5}), ("видеокарта 12 гб", {gpu}),
                        ("озу ddr4", {ram}), ("ддр4 16", {ram}), ("жесткий 1 тб", {hdd}), ("1TB", {hdd}), ("16", set()),
                        ("процессор", {cpu, i5}), ("желтый", {cool}), ("такси", set()), ("такси 20", set()),
                        ("a", set()), ("???", set()), ("(.*", set()), ("ryzen intel", set())]:
        got = ids(query)
        assert got == want, f"поиск «{query}» {got if got != want else ''}"

    await say(A, "kingston")
    assert "На складе: <b>2 шт.</b>" in texts()[0] and "Продано: 1" in texts()[0], (
        "до ввода денег поиск работает, проданное видно")
    await say(A, "rtx")
    d = datas()
    assert d[:3] == [f"f:view:{gpu}", f"f:bld:{b_open}", f"f:bld:{b_sold}"], "порядок: склад, сборка, проданное"
    assert "Офисный ПК" in labels()[1] and "250" in labels()[2], "видно сборку и цену продажи"
    for data in d[:3]:
        await press(A, data)
        assert len(OUT) == 2 and isinstance(OUT[0], SendMessage), f"{data}: карточка новым сообщением, список остался"
    await press(A, "f:view:99999")
    assert "не найдена" in texts()[0], "удалённая деталь: понятный ответ"
    await say(A, "офисный")
    assert datas()[0] == f"f:bld:{b_open}", "сборка находится и по своему названию"
    await say(A, "rtx 3060")
    assert "f:view:" in datas()[0], "до ввода денег «rtx 3060» сразу ищет"
    await say(A, "такси 20")
    assert "capm:start" in datas(), "«такси 20» до ввода денег: предлагает ввести деньги"
    # папка
    add("cpu", {"name": "ryzen 5 5600x", "socket": "AM4", "freq": 3.7, "cores": 6, "threads": 12, "count": 1, "price": 80})
    await say(A, "ryzen")
    assert datas()[0].startswith("f:fold:"), "две записи одной модели — папка"
    await press(A, datas()[0])
    assert isinstance(OUT[0], SendMessage) and len(datas()) == 3, "папка открылась новым сообщением"

    m.start_money(1000)
    total = m.capital()["total"]
    await say(A, "такси 20")
    q = last_id()
    assert "20</b> · такси" in texts()[0] and datas() == ["qm:biz", "qm:srv", "qm:out", "qm:in", "qm:no"], (
        "«такси 20»: вопрос, расход первым")
    assert m.capital()["cash"] == 1000, "до ответа ничего не записано"
    await press(A, "qm:biz", q)
    assert m.capital()["cash"] == 980 and "Расход бизнеса: -20 · такси" in texts()[0], "расход записан"
    await press(A, "qm:biz", q)
    assert alert() and m.capital()["cash"] == 980, "двойное нажатие не записывает дважды"
    row = m.capital_months()[-1]
    assert row["growth"] == -20 and row["biz"] == 20, "расход бизнеса уменьшает рост"
    await say(A, "50 бензин")
    await press(A, "qm:out", last_id())
    row = m.capital_months()[-1]
    assert row["growth"] == -20 and row["out"] == -50 and m.capital()["total"] == total - 70, (
        "личная трата рост не меняет")
    await say(A, "доставка 1 500,5 лари")
    assert "1500.5" in texts()[0] and "доставка" in texts()[0], "пробел в тысячах, копейки и «лари»"
    await press(A, "qm:biz", last_id())
    assert "На руках только" in (alert() or ""), "расход больше налички не проходит"

    await say(A, "rtx 3060")
    q = last_id()
    assert "qm:find" in datas() and "qm:biz" in datas(), "«rtx 3060»: выбор деньги или деталь"
    await press(A, "qm:find", q)
    assert isinstance(OUT[0], EditMessageText) and datas()[0] == f"f:view:{gpu}", "«Найти» показывает детали"
    await say(A, "3060")
    assert "qm:find" in datas(), "просто «3060»: тоже есть «Найти»"
    assert m.capital()["cash"] == 930, "поиск деньги не трогает"
    await say(A, "ddr4 16gb")
    assert datas()[0] == f"f:view:{ram}", "цифры без суммы: сразу поиск"
    await say(A, "нет <b>такого")
    assert "Ничего не нашёл" in texts()[0] and "&lt;b&gt;" in texts()[0], "не нашёл: понятно и безопасно"
    await say(A, "слово " * 300)
    assert len(texts()[0]) < 300, "длинный текст обрезается"

    # кнопка в капитале, удаление, экраны
    await press(A, "capm:biz")
    await say(A, "отвёртка 30")
    assert m.capital()["cash"] == 900 and "Расходы бизнеса: 50" in texts()[0], "расход через кнопку в капитале"
    await press(A, "caph")
    assert "расходы бизнеса 50" in texts()[0], "расходы видны по месяцам"
    await press(A, "st")
    assert "Расходы бизнеса: 50" in texts()[0] and "Прибыль с их учётом: <b>+45</b>" in texts()[0], (
        "статистика за месяц: 70+25-50")
    await press(A, f"st:a:{m.today_local().isoformat()}")
    assert "Прибыль с их учётом: <b>+45</b>" in texts()[0], "статистика за всё время"
    await press(A, "capl")
    await press(A, [x for x in datas() if x.startswith("mv:card:")][0])  # с 0.98 удаление внутри движения
    rm = [x for x in datas() if x.startswith("capd:")][0]
    await press(A, rm)
    await press(A, rm.replace("capd", "capdok"))
    assert m.capital()["cash"] == 930, "расход можно удалить"

    # ответы на вопросы бота — не поиск
    await press(A, f"sell:{hdd}")
    await say(A, "35")
    assert m.get_part(hdd)["sold_price"] == 35, "цена продажи не принята за расход"
    # меню и много находок
    await say(A, "📋 Меню")
    assert "Склад комплектующих" in texts()[0], "кнопка «Меню» не ушла в поиск"
    for i in range(15):
        add("fan", {"name": f"Fan {i}", "size": 120, "count": 1, "price": 5})
    await say(A, "fan")
    assert len(datas()) == 11 and "первые 10" in texts()[0], "много находок: первые 10 и подсказка"

    before = main_dump()
    await say(A, "/test")
    await say(A, "fan")
    assert datas()[0].startswith("T~f:"), "поиск работает в тесте"
    await press(A, datas()[0])
    assert "Fan" in texts()[0], "карточка в тесте открывается"
    await say(A, "такси 5")
    await press(A, "T~qm:biz", last_id())
    assert "Записал" in texts()[0], "расход в тесте записался"
    await say(A, "/test")
    assert main_dump() == before, "основная база после теста прежняя"
    await say(987654321, "rtx")
    assert not OUT, "чужому бот не отвечает"


def test_search_and_expenses():
    asyncio.run(run())

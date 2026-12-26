"""Проверка 0.96: клиенты, обращения, доход за работу, покупатель у продажи."""
import asyncio

from aiogram.methods import SendMessage

from tests.helpers import A, OUT, alert, datas, find, labels, last_id, m, main_dump, press, say, texts


async def tap(prefix):
    data = find(prefix)
    await press(A, data)
    return data


def one(sql, *args):
    with m.closing(m.db()) as c:
        return c.execute(sql, args).fetchone()[0]


async def run():
    m.init_db()
    m.init_db()  # повторный запуск на той же базе
    with m.closing(m.db()) as c, c:
        for t in ("parts", "builds", "expenses", "money", "capital_snaps", "lots"):
            c.execute(f"DELETE FROM {t}")
    ssd = m.add_part("ssd", {"name": "Kingston A400", "size": 480, "interface": "SATA", "count": 3, "price": 60})
    gpu = m.add_part("gpu", {"name": "RTX 3060", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": 200})
    cpu = m.add_part("cpu", {"name": "Ryzen 5 5600", "socket": "AM4", "freq": 3.5, "cores": 6, "threads": 12, "count": 1, "price": 90})
    m.set_setting("overhead", 0)
    m.start_money(1000)

    await say(A, "/menu")
    assert "k:list:0" in datas(), "кнопка «Клиенты» в главном меню"
    await tap("k:list")
    assert "Пока никого нет" in texts()[0], "пустой список"
    # новый клиент: имя, два контакта, откуда
    await tap("k:new")
    await say(A, "Гиорги <b>")
    assert "Как связаться" in texts()[0] and "&lt;b&gt;" in texts()[0], "имя принято, опасные символы безопасны"
    await tap("k:ckind:1:1:phone")
    await say(A, "+995 555 12 34 56")
    await say(A, "@giorgi")
    g = m.get_client(1)
    assert g["contacts"] == [["phone", "+995 555 12 34 56"], ["tg", "@giorgi"]], (
        f"контакты кнопкой и текстом {g['contacts']}")
    await tap("k:src:")
    await say(A, "Авито Тбилиси")
    assert m.get_client(1)["source"] == "Авито Тбилиси" and "📍 Откуда: Авито" in texts()[0], (
        "свой источник, открылась карточка")
    # второй клиент: свой источник стал кнопкой
    await press(A, "k:new")
    await say(A, "Нино")
    await tap("k:src:")
    assert f"k:srcset:2:{m.text_key('Авито Тбилиси')}" in datas() and "Unlim.ge" in labels(), (
        "свой вариант стал кнопкой")
    await press(A, f"k:srcset:2:{m.text_key('Unlim.ge')}")
    assert m.get_client(2)["source"] == "Unlim.ge", "источник кнопкой"

    # продажа части позиции и вопрос «Кому?»
    await press(A, f"sellq:{ssd}:1")
    await say(A, "35")
    assert len(texts()) == 2 and "Кому?" in texts()[1] and "Покупатель: неизвестен" in texts()[0], (
        "после продажи вопрос «Кому?»")
    sold = one("SELECT id FROM parts WHERE sold_price = 35")
    OUT.pop(0)
    await tap(f"k:pick:p:{sold}")
    await tap(f"k:buyer:p:{sold}:1")
    await tap("k:card:1")  # с 0.97 сначала итог продажи
    assert "Покупок: 1 · на 35" in texts()[0] and "Заработал: <b>+15" in texts()[0], "продажа в карточке клиента"
    assert m.capital()["cash"] == 1035, "привязка деньги не меняет"
    await press(A, f"view:{sold}")
    assert "Покупатель: Гиорги" in texts()[0] and "k:card:1" in datas(), "покупатель в карточке продажи"

    # сборка: новый клиент прямо из продажи
    b = m.create_build()
    m.assign_part(gpu, b)
    m.rename_build(b, "Игровой ПК")
    await press(A, f"bsell:{b}")
    await say(A, "300")
    OUT.pop(0)
    await tap(f"k:newfor:b:{b}")
    await say(A, "Лука")
    assert m.get_build(b)["client_id"] == 3 and "Как связаться" in texts()[0], (
        "новый покупатель сразу привязан к сборке")
    # неизвестный
    await press(A, f"sell:{cpu}")
    await say(A, "80")  # в минус: подтверждение
    await press(A, "saleok", last_id())
    assert "Кому?" in texts()[-1], "вопрос есть и после продажи в минус"
    await press(A, f"k:buyer:p:{cpu}:0")
    assert "Покупатель неизвестен" in texts()[0] and m.get_part(cpu)["client_id"] is None, "неизвестный покупатель"
    # привязать старую продажу из карточки клиента
    await press(A, "k:sales:2:0")
    assert [d for d in datas() if "buyer" in d] == [f"k:buyer:p:{cpu}:2"], "в списке только продажи без покупателя"
    await tap("k:buyer")
    await tap("k:card:2")
    assert "Покупок: 1 · на 80" in texts()[0] and "Заработал: <b>-10" in texts()[0], (
        "старая продажа привязана, минус виден")

    # обращения
    await press(A, "k:ask:1")
    await press(A, "k:why:1:0")
    await press(A, "k:why:1:0")
    assert alert() and one("SELECT COUNT(*) FROM appeals") == 1, "двойное нажатие не создаёт второе обращение"
    await press(A, "k:amoney:1")
    await tap("k:card:1")
    assert "Обращений: 1 (❓ Вопрос 1)" in texts()[0] and m.capital()["cash"] == 1415, (
        "бесплатный вопрос записан, деньги прежние")
    await press(A, "k:ask:1")
    await say(A, "установка Windows")
    await say(A, "медленно работает")
    assert "Взял деньги" in texts()[0], "своя причина, заметка, вопрос о деньгах"
    await say(A, "много")
    assert "Не понял сумму" in texts()[0], "непонятная сумма: вопрос остаётся"
    await say(A, "50")
    assert m.capital()["cash"] == 1465 and "за работу 50" in texts()[0] and "Заработал: <b>+65" in texts()[0], (
        "50 за работу: наличка и заработок")
    row = m.capital_months()[-1]
    assert row["srv"] == 50 and row["growth"] == 155, f"доход за работу входит в рост: {row['growth']}"
    await press(A, "k:amoney:2")
    assert "Гиорги" in texts()[0] and m.capital()["cash"] == 1465, "повторно деньги за то же обращение не спросит"
    await press(A, "cap")
    assert "Доход за работу: 50" in texts()[0], "доход виден в капитале"
    await press(A, "caph")
    assert "доход за работу 50" in texts()[0], "и по месяцам"
    await say(A, "такси 20")
    await press(A, "qm:biz", last_id())
    await press(A, "st")
    assert "Услуги: +50" in texts()[0] and "с их учётом: <b>+135</b>" in texts()[0], "статистика: 105 + 50 - 20"
    await say(A, "ремонт 30")
    await press(A, "qm:srv", last_id())
    assert m.capital()["cash"] == 1475 and "Доход за работу: +30 · ремонт" in texts()[0], (
        "доход за работу без клиента — сообщением")
    # история и удаление обращения с деньгами
    await press(A, "k:hist:1:0")
    assert len([d for d in datas() if d.startswith("k:app:")]) == 2 and f"f:view:{sold}" in datas(), (
        "история кнопками")
    await press(A, "k:app:2")
    await tap("k:adel:")
    assert "Доход за работу тоже" in texts()[0], "предупреждает про деньги"
    await tap("k:adelok:")
    assert m.capital()["cash"] == 1425 and one("SELECT COUNT(*) FROM appeals") == 1, "обращение и его доход удалены"
    # доход прошлого месяца
    aid = m.add_appeal(1, "🔧 Ремонт")
    m.record_money("srv", 40, "x")
    m.update_appeal(aid, "money_id", m.list_money()[0]["id"])
    with m.closing(m.db()) as c, c:
        c.execute("UPDATE capital_snaps SET money_id = 9999")
    await press(A, f"k:adel:{aid}")
    assert "Доход за работу тоже удалится" in texts()[0], "доход прошлого месяца: предупреждает"
    await tap("k:adelok:")
    assert m.capital()["cash"] == 1425, "с 0.98 доход прошлого месяца тоже удаляется"
    m.record_money("srv", 40, "x")
    # движение денег удалили отдельно: обращение живёт
    with m.closing(m.db()) as c, c:
        c.execute("UPDATE capital_snaps SET money_id = 0")
    aid = m.add_appeal(1, "🔧 Ремонт")
    m.record_money("srv", 5, "x")
    mid = m.list_money()[0]["id"]
    m.update_appeal(aid, "money_id", mid)
    await press(A, f"capdok:{mid}")
    assert m.get_appeal(aid)["paid"] is None and m.capital()["cash"] == 1465, (
        "удалили движение: обращение стало бесплатным")

    # поиск
    for q, want in [("гиорги", {1}), ("555 12 34", {1}), ("123456", {1}), ("+995555123456", {1}), ("@giorgi", {1}), ("нино", {2}), ("99", set()), ("такси 20", set())]:
        got = {c["id"] for c in m.search_clients(q)}
        assert got == want, f"поиск клиента «{q}» {got}"
    await say(A, "Гиорги")
    assert datas()[0] == "f:cl:1" and "На складе" not in texts()[0], "имя сообщением"
    await tap("f:cl:1")
    assert isinstance(OUT[0], SendMessage) and "Покупок" in texts()[0], "карточка новым сообщением"
    await say(A, "+995 555 12 34 56")
    assert datas()[0] == "f:cl:1", "полный номер — поиск, а не деньги"
    await say(A, "599 11 22 33")
    assert "Ничего не нашёл" in texts()[0], "незнакомый номер — не деньги"
    await say(A, "123456")
    assert "qm:find" in datas(), "часть номера: можно найти"
    await press(A, "qm:find", last_id())
    assert "f:cl:1" in datas(), "«Найти» показывает клиента"

    # правка
    await press(A, "k:name:1")
    await say(A, "Гиорги К.")
    await press(A, "k:note:1")
    await say(A, "нужен тихий ПК")
    assert "📝 нужен тихий ПК" in texts()[0] and "Гиорги К." in texts()[0], "имя и заметка изменены"
    await press(A, "k:note:1")
    await say(A, "-")
    assert "📝" not in texts()[0], "заметка стёрта"
    await press(A, "k:cont:1:0")
    await tap("k:cdel:1:0:" + m.contact_key(["tg", "@giorgi"]))
    assert len(m.get_client(1)["contacts"]) == 1, "контакт удалён"
    await press(A, "k:cdel:1:0:" + m.contact_key(["tg", "@giorgi"]))
    assert len(m.get_client(1)["contacts"]) == 1, "повторное нажатие не удаляет другой контакт"
    await press(A, "k:name:1")
    await say(A, "я" * 61)
    assert "Слишком длинно" in texts()[0], "слишком длинное имя"
    await say(A, "📋 Меню")
    assert "Склад комплектующих" in texts()[0] and m.get_client(1)["name"] == "Гиорги К.", "«Меню» прерывает вопрос"

    # откуда приходят
    await press(A, "k:stat")
    assert "Unlim.ge" in texts()[0] and "Не указано" in texts()[0], "статистика по площадкам"
    await tap("k:srcdel:")
    assert m.custom_sources() == [] and m.get_client(1)["source"] == "Авито Тбилиси", (
        "свой вариант убран, у клиента остался")

    # отмена продажи, старые кнопки, удаление клиента
    cash = m.capital()["cash"]
    await press(A, f"unsell:{sold}")
    assert one("SELECT COUNT(*) FROM parts WHERE client_id = 1") == 0, "отмена продажи отвязывает клиента"
    await press(A, f"k:buyer:p:{sold}:1")
    assert "уже нет" in (alert() or ""), "старая кнопка отменённой продажи"
    await press(A, f"bunsell:{b}")
    assert m.get_build(b)["client_id"] is None, "отмена продажи сборки тоже"
    m.sell_build(b, 300, 200)
    m.set_buyer(f"b:{b}", 1)
    cash = m.capital()["cash"]
    await press(A, "k:del:1")
    assert "Продажи останутся (1)" in texts()[0], "удаление: предупреждение"
    await tap("k:delok:1")
    assert m.get_client(1) is None and m.get_build(b)["client_id"] is None and m.capital()["cash"] == cash, (
        "клиент удалён, продажа и деньги остались")
    for d in ("k:card:1", "k:edit:1", "k:ask:1", "k:sales:1:0", "k:app:77", "k:hist:1:0", "k:cont:1:1", "k:zzz", "k:card:abc"):
        await press(A, d)
        assert alert() or "не найден" in "".join(texts()), f"старая кнопка {d}"

    # повторные покупки и страницы
    m.set_buyer(f"b:{b}", 3)
    with m.closing(m.db()) as c, c:
        c.execute("UPDATE builds SET sold_at = '2026-11-01 10:00' WHERE id = ?", (b,))
    m.set_buyer(f"p:{cpu}", 3)
    for i in range(12):
        m.add_client(f"Клиент {i}")
    await press(A, "k:list:0")
    assert "Всего: 14 · купили повторно: 1" in texts()[0] and "k:list:1" in datas(), (
        "повторные покупатели и страницы")
    await press(A, "k:list:1")
    assert "k:list:0" in datas(), "вторая страница"
    assert all(len(("T~" + d).encode()) <= 64 for d in ("k:ckind:999999:1:phone", "k:buyer:b:999999:999999", "k:pick:b:999999:999")), (
        "длина кнопок")
    await say(A, "/clients")
    assert "Клиенты" in texts()[0], "/clients"

    before = main_dump()
    await say(A, "/test")
    await press(A, "T~k:new")
    await say(A, "Тестовый")
    assert "ТЕСТ" in texts()[0], "клиент в тестовом режиме"
    await say(A, "/test")
    assert main_dump() == before, "основная база прежняя"


def test_clients():
    asyncio.run(run())

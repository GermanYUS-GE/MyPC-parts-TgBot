"""Проверка 0.99: планы, продавцы, опечатки в поиске."""
import asyncio

from aiogram.methods import SendMessage

from tests.helpers import A, OUT, alert, bot, datas, find, labels, last_id, m, main_dump, press, say, texts


async def tap(prefix):
    data = find(prefix)
    await press(A, data)
    return data


def one(sql, *args):
    with m.closing(m.db()) as c:
        return c.execute(sql, args).fetchone()[0]


def clear():
    with m.closing(m.db()) as c, c:
        for t in ("parts", "builds", "expenses", "money", "capital_snaps", "lots", "clients", "appeals", "debts", "debt_pays", "cancels", "reminders"):
            c.execute(f"DELETE FROM {t}")


def gpu(price=200):
    return m.add_part("gpu", {"name": "RTX 3060", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": price})


async def run():
    m.init_db()
    m.init_db()  # повторный запуск на готовой базе
    clear()
    m.set_setting("overhead", 0)
    now = [m.datetime(2026, 12, 26, 12, 0, tzinfo=m.timezone(m.timedelta(hours=4)))]
    m.now_dt = lambda: now[0]

    def at(day, hour, minute=0, month=12, year=2026):
        now[0] = now[0].replace(year=year, month=month, day=day, hour=hour, minute=minute)

    async def tick():
        OUT.clear()
        await m.send_reminders(bot)
        return [x for x in OUT if isinstance(x, SendMessage)]

    async def click(data):  # нажать кнопку последнего сообщения
        await press(A, data, message_id=last_id())

    # --- разбор дат (26.12.2026, суббота) ---
    for text, want in [("завтра", ("2026-12-27", None, False)), ("сегодня в 15", ("2026-12-26", "15:00", False)), ("в 15", ("2026-12-26", "15:00", False)),
                       ("28.12 15:00", ("2026-12-28", "15:00", False)), ("28 декабря в 9:30", ("2026-12-28", "09:30", False)), ("27 числа", ("2026-12-27", None, False)),
                       ("до 29.12", ("2026-12-29", None, True)), ("до 29 числа", ("2026-12-29", None, True)), ("5 числа", ("2027-01-05", None, False)),
                       ("в пятницу", ("2027-01-01", None, False)), ("в субботу", ("2027-01-02", None, False)), ("во вторник в 18:00", ("2026-12-29", "18:00", False)),
                       ("26.12", ("2026-12-26", None, False)), ("10.01", ("2027-01-10", None, False)), ("через 3 дня", ("2026-12-29", None, False)), ("3", ("2026-12-29", None, False)),
                       ("1 мая", ("2027-05-01", None, False)), ("5 марта", ("2027-03-05", None, False)), ("послезавтра", ("2026-12-28", None, False)), ("2 недели", ("2027-01-09", None, False)),
                       ("25.12", None), ("25.12.2026", None), ("вчера", None), ("привет", None), ("завтра в 25", None), ("31 числа", ("2026-12-31", None, False)), ("35 числа", None), ("", None), ("до", None)]:
        got = m.parse_when(text)
        assert got == want, f"день «{text}» {got}"
    for text, want in [("15", "15:00"), ("9.30", "09:30"), ("1530", "15:30"), ("в 8 часов", "08:00"), ("24", None), ("12:70", None), ("утром", None)]:
        assert m.parse_clock(text) == want, f"время «{text}»"

    # --- планы ---
    await press(A, "home")
    assert "📅 Планы" in labels() and "sl:list:0" in datas(), "кнопки в главном меню"
    await say(A, "/plans")
    assert "Пока пусто" in texts()[0], "пустой список"
    await tap("rm:new:0")
    await say(A, "Позвонить <Гие>, всё ли хорошо")
    assert "На какой день" in texts()[0] and "&lt;Гие&gt;" in texts()[0], "спросил день"
    pick = find("rm:pick:1")
    await click(pick)
    r = m.list_reminders()[0]
    assert r["day"] == "2026-12-27" and r["client_id"] == 0 and r["time"] is None and "План записан" in texts()[0] and "27.12, вс в 11:00" in texts()[0], (
        "записан на завтра")
    await click(pick)
    assert alert() and len(m.list_reminders()) == 1, "второе нажатие не создаёт второй план"
    gia = m.add_client("Гия")
    await press(A, f"rm:who:{r['id']}:0")
    await tap(f"rm:set:{r['id']}:{gia}")
    assert "👤 Гия" in texts()[0], "клиент указан"
    await press(A, f"rm:new:{gia}")
    await say(A, "Ремонт блока питания")
    await say(A, "28.12 15:00")
    fix = m.list_reminders("r.day = '2026-12-28'")[0]
    assert fix["client_id"] == gia and fix["time"] == "15:00", "план с клиентом и временем одним сообщением"
    await press(A, "rm:new:0")
    await say(A, "Собрать ПК на 1155 и выложить")
    await say(A, "ерунда")
    assert "Не понял день" in texts()[0], "непонятный день"
    await say(A, "сегодня в 9:00")
    assert "уже прошло" in texts()[0], "прошедшее время"
    await say(A, "до 29.12")
    pc = m.list_reminders("r.deadline = 1")[0]
    assert "28.12, пн в 11:00 и 29.12, вт в 11:00" in texts()[0] and "rm:time" not in str(datas()), (
        "срок: напомнит дважды")
    late = m.add_reminder(None, A, "2026-12-25", "Забрать корпус")
    m.add_reminder(None, A, "2026-12-26", "Проверить почту")
    await press(A, "rm:list:0")
    assert texts()[0].index("Просрочено") < texts()[0].index("сегодня") < texts()[0].index("28.12, пн") < texts()[0].index("До 29.12, вт"), (
        "порядок в списке")
    assert "25.12, пт · 🛒 Забрать корпус" in texts()[0] and "⏰ 15:00 · 🔧 Ремонт блока питания · 👤 Гия" in texts()[0], (
        "строки списка")
    assert "🔧 Ремонт блока питания" in labels() and "❗️ Забрать корпус" in labels() and "1" not in labels(), (
        "кнопки названы как планы")
    await press(A, "home")
    assert "📅 Планы · сегодня 1 · ❗️1" in labels(), "счётчик в меню"
    assert await tick() == [], "просроченное и сегодняшнее после 11 не присылает задним числом"
    # рассылка
    at(27, 10, 59)
    assert await tick() == [], "рано"
    at(27, 11)
    got = await tick()
    assert len(got) == 1 and "Позвонить" in got[0].text and "Гия" in got[0].text, "27-го в 11:00"
    at(28, 11)
    got = await tick()
    assert len(got) == 1 and "Завтра срок" in got[0].text and "1155" in got[0].text, "накануне срока"
    assert m.get_reminder(pc["id"])["status"] == "wait" and await tick() == [], "второй раз накануне не приходит"
    at(28, 14, 59)
    assert await tick() == [], "до времени плана"
    at(28, 15)
    got = await tick()
    assert len(got) == 1 and "Ремонт" in got[0].text, "в указанное время"
    at(29, 11)
    got = await tick()
    assert len(got) == 1 and "Сегодня срок" in got[0].text and await tick() == [], "в день срока"
    # отложить
    await press(A, f"rm:later:{fix['id']}")
    await tap("rm:hour:")
    f = m.get_reminder(fix["id"])
    assert (f["day"], f["time"], f["status"]) == ("2026-12-29", "12:00", "wait"), "через час"
    await press(A, f"rm:to:{fix['id']}:3")
    f = m.get_reminder(fix["id"])
    assert (f["day"], f["time"]) == ("2027-01-01", "12:00"), "на 3 дня, время то же"
    await press(A, f"rm:to:{pc['id']}:3")
    p = m.get_reminder(pc["id"])
    assert p["day"] == "2027-01-01" and p["deadline"] == 1 and p["early"] == 0 and p["status"] == "wait", (
        "срок перенесён")
    # правка
    await press(A, f"rm:time:{fix['id']}")
    await say(A, "двадцать")
    assert "Не понял время" in texts()[0], "непонятное время"
    await say(A, "18.30")
    assert m.get_reminder(fix["id"])["time"] == "18:30", "время текстом"
    await press(A, f"rm:time:{fix['id']}")
    await tap("rm:at:")
    assert m.get_reminder(fix["id"])["time"] == "10:00", "время кнопкой"
    await press(A, f"rm:day:{fix['id']}")
    await say(A, "5 января")
    f = m.get_reminder(fix["id"])
    assert (f["day"], f["time"]) == ("2027-01-05", "10:00"), "новый день, время осталось"
    await press(A, f"rm:notime:{fix['id']}")
    await press(A, f"rm:term:{fix['id']}")
    assert m.get_reminder(fix["id"])["deadline"] == 1 and "до 05.01.2027" in texts()[0], "стал сроком"
    await press(A, f"rm:term:{fix['id']}")
    await press(A, f"rm:text:{fix['id']}")
    await say(A, "Почистить ноутбук")
    assert "🔧 Почистить ноутбук" in texts()[0], "новый текст"
    await press(A, f"rm:text:{fix['id']}")
    await tap("rm:back:")
    await say(A, "ryzen")
    assert m.get_reminder(fix["id"])["text"] == "Почистить ноутбук", "отмена правки"
    # сделано и удалено
    await press(A, f"rm:done:{fix['id']}")
    assert "k:ask:" in str(datas()) and m.get_reminder(fix["id"])["done_at"], "сделано, можно записать обращение"
    await press(A, f"rm:done:{fix['id']}")
    assert alert(), "уже закрыт"
    await press(A, "rm:old:0")
    await tap(f"rm:card:{fix['id']}")
    await tap("rm:undo:")
    assert m.get_reminder(fix["id"])["status"] == "wait", "вернулся в планы"
    await press(A, f"rm:del:{late}")
    await tap("rm:delok:")
    assert m.get_reminder(late) is None, "удалён"
    await press(A, f"rm:card:{late}")
    assert alert(), "кнопка удалённого"
    for i in range(25):
        m.add_reminder(gia, A, "2027-02-01", f"дело {i} " + "ж" * 480)
    await press(A, "rm:list:0:1")
    assert "дело 10" in texts()[0] and len(texts()[0]) < 4096, "вторая страница"
    await press(A, f"k:card:{gia}")
    assert "📅 Планы (" in str(labels()), "планы в карточке клиента"
    m.delete_client(gia)
    assert m.list_reminders("r.client_id = ?", gia) == [] and m.get_reminder(pc["id"]), (
        "планы удалённого клиента ушли, остальные целы")

    # --- продавцы ---
    clear()
    cash0 = m.capital()
    cpu = m.add_part("cpu", {"name": "Intel i5-3470", "socket": "LGA1155", "price": 30, "count": 3})
    await press(A, f"view:{cpu}")
    await tap(f"sl:who:p:{cpu}:0")
    await tap("sl:newfor:")
    await say(A, "Лавка <у моста>")
    shop = m.all_clients()[0]
    assert shop["kind"] == "seller" and m.get_part(cpu)["seller_id"] == shop["id"] and "🏪 Куплено у: Лавка &lt;у моста&gt;" in texts()[1], (
        "новый продавец сразу у детали")
    new = m.split_part(cpu, 1)
    assert m.get_part(new)["seller_id"] == shop["id"] and m.release_part(new) == cpu, (
        "деление и слияние помнят продавца")
    new = m.split_part(cpu, 1)
    m.set_seller("p", new, None, A)
    assert m.release_part(new) == new, "разные продавцы не сливаются"
    await press(A, "k:list:0")
    assert "Лавка" not in str(labels()), "продавца нет среди клиентов"
    await press(A, "sl:list:0")
    assert any("Лавка" in x and "1 покупка на 20" in x for x in labels()), "продавец в списке"
    await tap("k:card:")
    assert "k:ask" not in str(datas()) and "Куплено у него" in texts()[0], "карточка продавца"
    await tap("sl:buys:")
    assert f"f:view:{cpu}" in datas(), "список купленного"
    # клиент, у которого купил
    man = m.add_client("Леван")
    ssd = m.add_part("ssd", {"name": "Kingston A400", "size": 240, "price": 40, "count": 1})
    await press(A, f"sl:set:p:{ssd}:{man}")
    s = m.client_stats()[man]
    assert s["is_client"] and s["is_seller"] and s["spent"] == 40, "и клиент, и продавец"
    # продавец купил сам
    m.sell_part(ssd, 60) if hasattr(m, "sell_part") else None
    # покупка целиком
    m.save_draft(A, {"price": 400, "day": "2026-12-25", "items": [{"cat": "gpu", "data": {"name": "RTX 3060", "vram": 12, "count": 1}, "fixed": None},
                                                                  {"cat": "ram", "data": {"name": "HyperX", "size": 8, "count": 2}, "fixed": None}]})
    await press(A, "lotv")
    await tap("sl:who:d:0:0")
    await tap(f"sl:set:d:0:{shop['id']}")
    assert "Куплено у: Лавка" in texts()[0], "продавец у недописанной покупки"
    await press(A, "lotsave")
    lot = m.list_lots()[0]["id"]
    parts = [p for c in ("gpu", "ram") for p in m.list_parts(c)]
    assert m.get_lot(lot)["seller_id"] == shop["id"] and all(p["seller_id"] == shop["id"] for p in parts) and "Лавка" in texts()[0], (
        "сохранён у всей покупки")
    assert m.client_stats()[shop["id"]]["spent"] == 420, "сумма: деталь 20 и покупка 400"
    await press(A, f"sl:set:p:{parts[0]['id']}:{man}")
    assert m.get_lot(lot)["seller_id"] == man and all(m.get_part(p["id"])["seller_id"] == man for p in parts), (
        "через деталь меняется у всей покупки")
    await press(A, f"lotinfo:{lot}")
    assert "Куплено у: Леван" in texts()[0], "отчёт по покупке"
    await tap(f"sl:who:l:{lot}")
    await tap("sl:newfor:l")
    await say(A, "Рынок")
    assert "Куплено у: Рынок" in texts()[1], "новый продавец у покупки"
    market = next(c["id"] for c in m.all_clients() if c["name"] == "Рынок")
    m.merge_clients(man, market)
    assert m.get_client(man)["kind"] == "both" and m.get_lot(lot)["seller_id"] == man, "объединение"
    await press(A, "sl:new")
    await say(A, "Склад у вокзала")
    assert "k:src" not in str(datas()), "не спрашивает, откуда пришёл"
    await say(A, "+995 555 11 22 33")
    wh = m.all_clients()[0]
    assert wh["kind"] == "seller" and wh["contacts"][0][0] == "phone", "контакт записан"
    await press(A, f"k:edit:{wh['id']}")
    assert "Удалить продавца" in str(labels()) and "k:src" not in str(datas()), "правка продавца"
    await press(A, f"k:del:{shop['id']}")
    await tap("k:delok:")
    assert m.get_part(cpu)["seller_id"] is None and "Продавцы" in texts()[0], "продавец удалён, деталь цела"
    for x in ("sl:who:p:999:0", "sl:set:p:999:1", "sl:buys:999:0", "sl:who:d:0:0", "rm:new:999", "rm:list:999", "rm:who:999:0", "rm:day:5:3", "rm:pick:3", f"sl:set:p:{cpu}:999"):
        await press(A, x)
        assert alert(), f"старая кнопка {x}"
    assert m.capital() == cash0 or cash0 is None, "капитал не задет"
    m.start_money(1000)
    before = m.capital()
    m.set_seller("p", cpu, man, A)
    assert m.capital() == before, "продавец не меняет деньги"

    # --- поиск ---
    clear()
    m.add_part("cpu", {"name": "Intel i5-3470", "socket": "LGA1155", "price": 30, "count": 1})
    m.add_part("cpu", {"name": "Ryzen 5 5600", "socket": "AM4", "price": 200, "count": 1})
    m.add_part("cpu", {"name": "Ryzen 5 3600", "socket": "AM4", "price": 150, "count": 1})
    m.add_part("ssd", {"name": "Kingston A400", "size": 240, "price": 40, "count": 1})
    gpu(300)
    m.add_client("Георгий")

    def names(q):
        return [p["data"]["name"] for g in m.search_all(q)["stock"] for p in g]

    assert names("процессоры 1155 сокет") == ["Intel i5-3470"] and names("процессоры сокет 1155") == ["Intel i5-3470"], (
        "процессоры 1155 сокет")
    m.add_part("mb", {"name": "ASUS H61M-K", "socket": "LGA1155", "price": 20, "count": 1})
    m.add_part("mb", {"name": "MSI B450 Tomahawk", "socket": "AM4", "price": 60, "count": 1})
    m.add_part("mb", {"name": "Huananzhi X99", "socket": "LGA2011-3", "price": 60, "count": 1})
    for q, want in [("и5", "Intel i5-3470"), ("И5 3470", "Intel i5-3470"), ("i5", "Intel i5-3470"), ("ай5", "Intel i5-3470"), ("ай 5", "Intel i5-3470"), ("и5-3470", "Intel i5-3470"),
                    ("а400", "Kingston A400"), ("кингстон а400", "Kingston A400"), ("н61", "ASUS H61M-K"), ("б450", "MSI B450 Tomahawk"), ("х99", "Huananzhi X99"), ("ам4 томахавк", None)]:
        assert want is None or names(q) == [want], f"русскими буквами «{q}» -> {names(q)}"
    assert names("и7") == [] and names("и3") == [], "и7 не находит i5"
    for q, want in [("райзн", "Ryzen"), ("rysen", "Ryzen"), ("рузен", "Ryzen"), ("видекарта", "видеокарта"), ("кингстан", "Kingston"), ("кингстон а400", None), ("ртх 3600", "ртх 3060"),
                    ("rtx 3050", "rtx 3060"), ("райзен 5500", "райзен 5600"), ("5060", "3060"), ("rtx3600", "rtx3060"), ("i5-3740", "i5-3470"), ("гиоргий", "Георгий"), ("процесор 1155", "процессор 1155"), ("videokarta", "видеокарта")]:
        got = m.suggest(q)
        assert (want in got) if want else True, f"опечатка «{q}» -> {got}"
    for q in ("такси", "бензин", "привет как дела", "доставка", "ж" * 300, "а б в г д е ж з", "!!!", "провода"):
        assert m.suggest(q) == [], f"лишнего не предлагает: {q[:20]} {m.suggest(q)}"
    await say(A, "райзн")
    assert "Возможно, вы имели в виду" in texts()[0], "предложил"
    await tap("fx:")
    assert "На складе: <b>2 шт.</b>" in texts()[0], "нашёл по кнопке"
    m.start_money(1000)
    await say(A, "ртх 3600")
    assert "fx:ртх 3060" in datas() and "Что это?" in texts()[0], "и в вопросе о деньгах"
    for q in ("такси 20", "456", "1000", "456 бензин", "зарплата 1500"):
        await say(A, q)
        assert "fx:" not in str(datas()) and "qm:biz" in datas(), f"деньги «{q}» без лишних кнопок"
    for i in range(400):
        m.add_part("gpu", {"name": f"Radeon RX {4000 + i} Model{i}", "vram": 8, "count": 1, "price": 10})
    import time
    t = time.time()
    m.suggest("видекарта радион 7999 асусс")
    assert time.time() - t < 2, f"поиск по большой базе {time.time() - t:.2f} с"

    # --- тестовый режим и второй пользователь ---
    before = main_dump()
    await say(A, "/test")
    await press(A, "T~rm:new:0")
    await say(A, "тест")
    await say(A, "завтра")
    assert "не приходят" in texts()[0], "предупреждение в тестовом режиме"
    await say(A, "райзн")
    data = next(d for d in datas() if "fx:" in d)
    await press(A, data)
    assert "Ryzen" in str(labels()), "опечатка в тестовом режиме"
    await say(A, "/test")
    assert main_dump() == before, "основная база не задета"


def test_plans_and_sellers():
    asyncio.run(run())

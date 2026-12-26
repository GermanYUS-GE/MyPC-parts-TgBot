"""Проверка 0.97: долги, гарантия, отмена продажи, напоминания."""
import asyncio

from aiogram.methods import SendMessage

from tests.helpers import A, B, OUT, alert, bot, datas, find, m, main_dump, press, say, texts


async def tap(prefix):
    data = find(prefix)
    await press(A, data)
    return data


def one(sql, *args):
    with m.closing(m.db()) as c:
        return c.execute(sql, args).fetchone()[0]


async def run():
    m.init_db()
    m.init_db()
    with m.closing(m.db()) as c, c:
        for t in ("parts", "builds", "expenses", "money", "capital_snaps", "lots", "clients", "appeals"):
            c.execute(f"DELETE FROM {t}")
    m.set_setting("overhead", 0)
    gpu = m.add_part("gpu", {"name": "RTX 3060", "vram": 12, "vram_type": "GDDR6", "count": 1, "price": 200})
    ssd = m.add_part("ssd", {"name": "A400 <x>", "size": 480, "interface": "SATA", "count": 3, "price": 60})
    m.start_money(1000)
    mil, gio = m.add_client("Милена"), m.add_client("Гио <b>")
    m.update_client(gio, "contacts", [["phone", "+995 555 11 22 33"]])

    def cash():
        return m.capital()["cash"]

    def total():
        return m.capital()["total"]

    def growth():
        return m.capital_months()[-1]["growth"]

    # 1. личный долг Милены: капитал, наличка и рост не меняются
    await press(A, f"k:card:{mil}")
    assert "dt:cl" not in "".join(datas()), "долга нет: кнопки «Долг вернули» нет"
    await tap("dt:new")
    await say(A, "сто")
    assert "Не понял сумму" in texts()[0], "непонятная сумма"
    await say(A, "100 из бюджета")
    assert "Чьи это деньги" in texts()[0], "спрашивает, чьи деньги"
    await say(A, "мои")
    assert "Выбери кнопкой" in texts()[0], "текст вместо кнопки"
    await press(A, f"dt:own:{mil}")
    assert "Долг лично тебе: <b>100" in texts()[0], "личный долг в карточке"
    await press(A, f"dt:own:{mil}")
    assert alert() and one("SELECT COUNT(*) FROM debts") == 1, "двойное нажатие не создаёт второй долг"
    assert (cash(), total(), growth()) == (1000, 1260, 0), f"капитал не просел {cash()} {total()} {growth()}"
    await press(A, "cap")
    assert "Лично мне должны: 100" in texts()[0] and "💳 Мне должны" not in texts()[0] and "dt:list" in datas(), (
        "личный долг в капитале отдельной строкой")
    await tap("dt:list")
    assert "Лично тебе: <b>100" in texts()[0] and "Бизнесу: <b>0" in texts()[0], "кто должен"
    await press(A, f"dt:cl:{mil}")
    await say(A, "150")
    assert "Осталось только 100" in texts()[0], "вернуть больше долга нельзя"
    await say(A, "30")
    assert "Осталось: <b>70" in texts()[0] and (cash(), total()) == (1000, 1260), (
        "вернули часть, деньги бизнеса прежние")
    await tap("dt:undo")
    assert m.get_debt(1)["left"] == 100, "возврат убран"
    await press(A, "dt:pay:1")
    await tap("dt:all")
    assert m.get_debt(1)["left"] == 0 and (cash(), total(), growth()) == (1000, 1260, 0), (
        "личный долг закрыт, капитал тот же")
    await press(A, "dt:all:1")
    assert alert() and m.get_debt(1)["back"] == 100, "второе нажатие не вернёт долг дважды"

    # 2. продажа в долг
    await press(A, f"sell:{gpu}")
    await say(A, "300")
    OUT.pop(0)
    await press(A, f"k:buyer:p:{gpu}:{gio}")
    assert "Заплатили всё, гарантии нет" in texts()[0], "итог продажи"
    assert (cash(), total()) == (1300, 1360), "до долга"
    await tap("dt:sale")
    await say(A, "400")
    assert "больше цены" in texts()[0], "заплатили больше цены: не принимает"
    await say(A, "200")
    assert "Долг: <b>100</b> (заплачено 200)" in texts()[0], "остаток стал долгом"
    assert (cash(), total(), growth(), m.capital()["owed"]) == (1200, 1360, 100, 100), (
        "наличка меньше, капитал и рост те же")
    await press(A, f"dt:sale:p:{gpu}")
    assert alert(), "второй долг на ту же продажу нельзя"
    await press(A, "home")
    assert "Мне должны: <b>100" in texts()[0], "долг на главном экране"
    await press(A, "cap")
    assert "💳 Мне должны: <b>100" in texts()[0], "строка в капитале"
    await press(A, f"k:buyer:p:{gpu}:0")
    assert alert() and m.get_part(gpu)["client_id"] == gio, "долг нельзя повесить на неизвестного"
    await press(A, f"k:buyer:p:{gpu}:{mil}")
    assert m.sale_debt(f"p:{gpu}")["client_id"] == mil, "долг идёт за покупателем"
    await press(A, f"k:buyer:p:{gpu}:{gio}")
    # гарантия
    await press(A, f"wr:ask:p:{gpu}")
    await tap("wr:14d")
    day = m.now_dt().date() + m.timedelta(days=14)
    assert m.get_part(gpu)["warranty"] == day.isoformat() and "ещё 14 дн." in texts()[0], "гарантия 14 дней"
    await press(A, f"wr:own:p:{gpu}")
    await say(A, "абв")
    assert "Не понял срок" in texts()[0], "непонятный срок"
    await say(A, "2 месяца")
    assert m.get_part(gpu)["warranty"] == m.add_months(m.now_dt().date(), 2).isoformat(), "свой срок"
    await press(A, f"view:{gpu}")
    assert "Гарантия до" in texts()[0] and "Долг: <b>100" in texts()[0], "карточка продажи"
    await press(A, f"k:card:{gio}")
    assert "Долг бизнесу: <b>100" in texts()[0] and f"k:sale:p:{gpu}" in datas(), "карточка клиента"
    # часть вернули, потом отмена продажи
    await press(A, f"dt:cl:{gio}")
    await say(A, "40")
    assert (cash(), total()) == (1240, 1360), "вернули 40: наличка выросла, капитал тот же"
    await press(A, f"unsell:{gpu}")
    assert "заплатил 240" in (alert() or ""), "отмена: напоминает вернуть 240"
    assert (cash(), total(), m.capital()["owed"]) == (1000, 1260, 0), "после отмены как до продажи"
    assert m.get_part(gpu)["warranty"] is None and m.sale_debt(f"p:{gpu}") is None, "долг и гарантия убраны"
    await press(A, f"k:card:{gio}")
    assert "Продажа отменена: RTX 3060 за 300 (был долг 60, гарантия до" in texts()[0], "отмена в истории клиента"
    await press(A, "hist")
    await tap("hc:0")
    assert "был долг 60" in texts()[0] and "Гио &lt;b&gt;" in texts()[0], "отмена в общей истории"
    # отмена без клиента
    await press(A, f"sellq:{ssd}:1")
    await say(A, "35")
    one_ssd = one("SELECT id FROM parts WHERE sold_price = 35")
    await press(A, f"unsell:{one_ssd}")
    assert alert() is None and len(m.list_cancels()) == 2 and cash() == 1000, (
        "обычная отмена без предупреждения, но в истории")
    await press(A, "hc:0")
    assert "A400 &lt;x&gt;" in texts()[0], "название безопасно"

    # 3. деньги бизнеса в долг и списание
    await press(A, f"dt:new:{gio}")
    await say(A, "5000")
    await press(A, f"dt:biz:{gio}")
    assert "только 1000" in (alert() or ""), "больше налички дать нельзя"
    await press(A, f"dt:new:{gio}")
    await say(A, "80")
    await press(A, f"dt:biz:{gio}")
    assert (cash(), total(), growth()) == (920, 1260, 0), "долг из бизнеса: капитал тот же"
    d = m.list_debts()[0]["id"]
    await press(A, f"dt:lost:{d}")
    await tap("dt:lostok")
    assert (cash(), total(), growth()) == (920, 1180, -80), (
        f"списание уменьшает капитал и рост {cash()} {total()} {growth()}")
    await press(A, f"dt:delok:{d}")
    assert alert() and m.get_debt(d), "списанный долг не удалить"
    # ошибочный долг
    d = m.add_debt(gio, "biz", 50)
    await press(A, f"dt:del:{d}")
    await tap("dt:delok")
    assert cash() == 920, "ошибочная запись удалена, деньги вернулись"

    # 4. списанный долг продажи, потом отмена; сборка
    b = m.create_build()
    m.assign_part(gpu, b)
    before = (cash(), total())
    await press(A, f"bsell:{b}")
    await say(A, "300")
    m.set_buyer(f"b:{b}", gio)
    await press(A, f"dt:sale:b:{b}")
    await say(A, "0")
    assert cash() == before[0], "заплатили 0: наличка не выросла"
    m.write_off_debt(m.sale_debt(f"b:{b}"))
    assert (cash(), total()) == (before[0], before[1] - 200), "не вернут 300: потеряна себестоимость"
    await press(A, f"bld:{b}")
    assert "Долг списан: 300" in texts()[0], "списание в карточке сборки"
    await press(A, f"bunsell:{b}")
    assert (cash(), total()) == before, "отмена возвращает и списанное"
    # стереть продажу из истории: долг остаётся
    await press(A, f"bsell:{b}")
    await say(A, "300")
    m.set_buyer(f"b:{b}", gio)
    m.add_debt(gio, "sale", 100, "Сборка", f"b:{b}")
    c0 = cash()
    await press(A, f"bhdel:{b}")
    assert "останется за клиентом" in texts()[0], "предупреждает о долге"
    await tap("bhdelok")
    assert cash() == c0 and m.capital()["owed"] == 100, "стёрли продажу: деньги и долг прежние"

    # 5. удаление клиента с долгом
    m.add_debt(gio, "own", 7)
    t0 = total()
    await press(A, f"rm:new:{gio}")
    await say(A, "Спросить <про> видеокарту")
    await say(A, "3")
    assert "Напомню" in texts()[0] and "&lt;про&gt;" in texts()[0], "напоминание записано"
    await press(A, f"k:del:{gio}")
    assert "Долг бизнесу 100 не возвращён" in texts()[0] and "Личный долг 7" in texts()[0] and "Планы с ним удалятся: 1" in texts()[0], (
        "предупреждение")
    await tap("k:delok")
    assert (cash(), total()) == (c0, t0 - 100) and m.list_reminders() == [] and m.owed() == (0, 0), (
        "долг списан, наличка прежняя")

    # 6. напоминания
    real = m.now_dt
    now = [real().replace(year=2027, month=1, day=10, hour=9, minute=0)]
    m.now_dt = lambda: now[0]
    await press(B, f"rm:new:{mil}")
    await say(B, "Написать про долг")
    await say(B, "0")
    assert "Не понял день" in texts()[0], "ноль дней не понимает"
    await say(B, "2")
    r = m.list_reminders()[0]
    assert r["day"] == "2027-01-12" and r["chat_id"] == B, "через 2 дня, тому, кто поставил"

    async def tick():
        OUT.clear()
        await m.send_reminders(bot)
        return [x for x in OUT if isinstance(x, SendMessage)]

    assert await tick() == [], "рано"
    now[0] = now[0].replace(day=12, hour=10, minute=59)
    assert await tick() == [], "10:59 ещё рано"
    now[0] = now[0].replace(hour=11, minute=0)
    got = await tick()
    assert len(got) == 1 and got[0].chat_id == B and "Написать про долг" in got[0].text, "11:00 пришло"
    assert await tick() == [], "второй раз не приходит"
    await press(B, "home")
    await tap_b("rm:list:0")
    assert "Написать про долг" in texts()[0], "не отмеченное видно в списке"
    # отложить, не сбивая начатый ввод
    await press(B, "k:new")
    await press(B, f"rm:later:{r['id']}")
    await tap_b(f"rm:to:{r['id']}:3")
    assert "Отложено: 15.01, пт" in texts()[0], "отложено"
    await say(B, "Новый")
    assert any(c["name"] == "Новый" for c in m.all_clients()), "начатый ввод не сбился"
    now[0] = now[0].replace(day=16, hour=3)
    assert await tick() == [], "бот был выключен: ночью не будит"
    now[0] = now[0].replace(hour=12)
    # Telegram не принял: повтор позже
    send = bot.session.make_request

    async def broken(*a, **k):
        raise RuntimeError("нет связи")

    bot.session.make_request = broken
    await m.send_reminders(bot)
    bot.session.make_request = send
    assert await tick() == [] and m.get_reminder(r["id"])["status"] == "wait", "ошибка отправки: ждёт"
    now[0] = now[0].replace(minute=59)
    assert len(await tick()) == 1, "и приходит при следующей попытке"
    await press(B, f"rm:done:{r['id']}")
    assert "Сделано" in texts()[0] and m.list_reminders() == [], "сделано"
    await press(B, f"rm:done:{r['id']}")
    assert alert(), "повторное нажатие"
    m.now_dt = real

    # сроки
    s = m.date(2026, 12, 24)
    for text, want in [("14", "2027-01-07"), ("неделя", "2026-12-31"), ("2 недели", "2027-01-07"), ("месяц", "2027-01-24"), ("завтра", "2026-12-25"),
                       ("через 3 дня", "2026-12-27"), ("год", "2027-12-24"), ("15.03.2027", "2027-03-15"), ("24.12.2026", None), ("0", None), ("", None), ("привет", None)]:
        got = m.parse_term(text, s)
        assert (got.isoformat() if got else None) == want, f"срок «{text}» {got}"
    assert m.add_months(m.date(2026, 11, 30), 3) == m.date(2027, 2, 28), "конец месяца"

    # стартовая сумма при уже записанных долгах
    m.add_debt(mil, "sale", 25)
    with m.closing(m.db()) as c, c:
        c.execute("DELETE FROM money")
        c.execute("DELETE FROM capital_snaps")
    m.start_money(500)
    assert cash() == 500 and m.capital()["owed"] == 25, "стартовая сумма с долгами"
    for x in ("dt:card:999", "dt:sale:p:999", "wr:ask:p:999", "rm:card:999", "dt:cl:999", "rm:new:999", "k:sale:p:999", "dt:zzz"):
        await press(A, x)
        assert alert(), f"старая кнопка {x}"

    # тестовый режим: основная база и напоминания не задеты
    before = main_dump()
    await say(A, "/test")
    await press(A, f"T~rm:new:{mil}")
    await say(A, "тест")
    await say(A, "1")
    assert "не приходят" in "".join(texts()), "в тесте предупреждает"
    await say(A, "/test")
    assert main_dump() == before, "основная база прежняя"


async def tap_b(prefix):
    await press(B, find(prefix))


def test_debts_and_warranty():
    asyncio.run(run())

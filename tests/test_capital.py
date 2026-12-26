"""Проверка 0.9 без Telegram: капитал, движения денег, снимки по месяцам, маржа, сроки, залежавшееся,
подсказка цены, прибыль по покупке целиком."""
import asyncio
import inspect

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from tests.helpers import handlers, m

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


def prev_text():
    return LOG[-2][1]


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


NOW = [m.now_dt()]


def at(day):
    NOW[0] = m.datetime.fromisoformat(day + "T12:00:00+04:00")


def cash():
    return m.capital()["cash"]


def total():
    return m.capital()["total"]


async def move(kind, text):
    await click(m.cb_money_ask, f"capm:{kind}")
    await type_text(m.on_money, text)


async def sell(pid, price, take=None):
    if take:
        await click(m.cb_sell_quantity, f"sellq:{pid}:{take}")
    else:
        await click(m.cb_sell_part, f"sell:{pid}")
    await type_text(m.on_sale_price, str(price))


def ssd(price, count=1, name="Тест SSD"):
    return m.add_part("ssd", {"name": name, "size": 500, "type": "NVMe", "count": count, "health": 100,
                              "price": price})


async def run():
    at("2026-12-23")
    m.init_db()
    m.init_db()
    assert m.VERSION >= "0.9", "версия не старее 0.9"

    # ---------- проценты и ввод сумм ----------
    assert m.margin_text(50, 75) == "Маржа <b>33%</b> · наценка 50%", "пример из ROADMAP: маржа 33, наценка 50"
    assert m.margin_text(0, 75) == "Маржа <b>100%</b> · наценка —" and "—" in m.margin_text(50, 0), (
        "деления на ноль нет")
    assert m.target_price(50) == 63 and m.target_price(80) == 100, "цена под маржу 20%: 50 → 63, 80 → 100"
    assert m.price_hint(0) == "" and m.price_hint(None) == "", "без закупки подсказки нет"
    assert (m.parse_money("1 500 на ремонт") == (1500.0, "на ремонт") and m.parse_money("200,5") == (200.5, "")
          and m.parse_money("200\u00a0такси") == (200.0, "такси")), "сумма с пробелом, копейками и пометкой"
    assert all(m.parse_money(t) is None for t in ("", "abc", "-5", "1.500", "12abc")), (
        "непонятные суммы отклоняются")
    line = m.speed_lines(50, 75, 10)
    assert "2.5" in line[1] and "+150%" in line[1], "25 за 10 дней: 2.5 в день, 150% в месяц"
    assert len(m.speed_lines(50, 75, 0)) == 1 and m.speed_lines(50, 75, None) == [], (
        "продажа в тот же день и без даты")

    # ---------- старт ----------
    await click(m.cb_capital, "cap")
    assert "capm:start" in buttons() and "capm:out" not in buttons(), "до старта — только ввод суммы"
    cb = await click(m.cb_money_ask, "capm:out")
    assert cb.show_alert, "взять деньги до старта нельзя"
    old_sold = ssd(10, name="Старая")
    await sell(old_sold, 30)
    await move("start", "1 000")
    assert cash() == 1000, "стартовая сумма не зависит от прошлых покупок и продаж"
    assert "Капитал:" in last_text() and "Деньги на руках: <b>1000</b>" in last_text(), "экран капитала"
    assert not m.start_money(5), "второй раз стартовую сумму не ввести"
    assert len(m.list_snapshots()) == 1, "капитал месяца запомнен"
    c0 = total()

    # ---------- покупка, правка цены, продажа ----------
    a = ssd(200, 4)
    assert cash() == 800 and total() == c0, "покупка: деньги −200, капитал тот же"
    p = m.get_part(a)
    m.update_part(a, dict(p["data"], price=240))
    assert cash() == 760, "правка цены закупки пересчитала деньги"
    await click(m.cb_view, f"view:{a}")
    assert "300" in last_text() and "за штуку: от 60 · 75" in last_text(), "подсказка цены в карточке партии"
    assert "На складе: 0 дн." in last_text(), "дни на складе в карточке"
    at("2026-12-28")
    await click(m.cb_sell_quantity, f"sellq:{a}:1")
    assert "🎯 Без убытка: от 60" in last_text(), "подсказка при продаже"
    await type_text(m.on_sale_price, "90")
    assert cash() == 850 and total() == c0 + 30, "продал 1 шт. за 90: деньги +90, капитал +30"
    assert ("Маржа <b>33%</b> · наценка 50%" in prev_text() and "Срок продажи: 5 дн." in prev_text()
          and "в день: +6" in prev_text() and "Кому?" in last_text()), "карточка продажи: маржа, срок, прибыль в день"
    sold = m.list_sold_parts()[0]["id"]
    await click(m.cb_unsell_part, f"unsell:{sold}")
    assert cash() == 760 and total() == c0, "отмена продажи вернула всё"
    await sell(a, 90, 1)

    # ---------- взял, вложил, поправил ----------
    await move("out", "100 на ремонт")
    assert cash() == 750, "взял из бизнеса 100"
    assert "ушло 100" in last_text() and "+30" in last_text(), "взятые деньги отдельно от роста"
    await move("out", "5000")
    assert cash() == 750 and "только 750" in last_text(), "нельзя взять больше, чем есть"
    await move("in", "50")
    await move("fix", "790")
    assert cash() == 790, "вложил 50 и поправил до 790"
    assert m.capital_months()[-1]["growth"] == 30, "рост только от торговли: 30"
    n = len(m.list_money())
    await move("fix", "790")
    assert len(m.list_money()) == n, "поправка без разницы не записывается"
    await click(m.cb_money_moves, "capl")
    assert "на ремонт" in last_text() and "Стартовая" in last_text(), "список движений с пометкой"
    out_id = [x for x in m.list_money() if x["kind"] == "out"][0]["id"]
    await click(m.cb_money_delete, f"capd:{out_id}")
    assert cash() == 790, "без подтверждения не удаляет"
    await click(m.cb_money_delete, f"capdok:{out_id}")
    assert cash() == 890, "ошибочное движение удалено"
    start_id = [x for x in m.list_money() if x["kind"] == "start"][0]["id"]
    cb = await click(m.cb_money_delete, f"capdok:{start_id}")
    assert cb.show_alert and cash() == 890, "стартовую сумму удалить нельзя"

    # ---------- удаления ----------
    c1 = total()
    b = ssd(40, name="Ошибка")
    await click(m.cb_delete, f"del:{b}")
    assert f"delok:{b}" in buttons() and f"delloss:{b}" in buttons(), "удаление спрашивает про деньги"
    await click(m.cb_delete_ok, f"delok:{b}")
    assert cash() == 890 and total() == c1, "записал по ошибке: деньги вернулись"
    b = ssd(40, name="Сломалась")
    await click(m.cb_delete_ok, f"delloss:{b}")
    assert cash() == 850 and total() == c1 - 40, "сломалась: капитал −40"
    assert m.get_part(b) is None and m.capital_months()[-1]["growth"] == -10, "потеря уменьшает рост"
    before = cash(), total()
    await click(m.cb_history_delete_ok, f"hdelok:{m.list_sold_parts()[0]['id']}")
    assert (cash(), total()) == before, "стёр продажу из истории: капитал не изменился"

    # ---------- сборка ----------
    m.set_setting("overhead", 5)
    x, y = ssd(100, name="A"), ssd(300, name="B")
    m.set_added_at(x, "2026-12-08")
    m.set_added_at(y, "2026-12-24")
    bid = m.create_build()
    m.assign_part(x, bid)
    m.assign_part(y, bid)
    m.add_expense(bid, "Провода", 15, True)
    c2, k2 = total(), cash()
    assert k2 == before[0] - 415, "детали и расходы сборки вычтены"
    await click(m.cb_sell_build, f"bsell:{bid}")
    await type_text(m.on_sale_price, "600")
    assert cash() == k2 + 595 and total() == c2 + 180, "сборка за 600: авто-расход 5 тоже вычтен"
    assert "Маржа <b>30%</b>" in prev_text() and "Срок продажи: 8 дн. (в среднем" in prev_text(), (
        "в карточке сборки маржа и срок (100×20 + 300×4)/400 = 8")
    before = cash(), total()
    await click(m.cb_unsell_build, f"bunsell:{bid}")
    assert (cash(), total()) == (k2, c2), "отмена продажи сборки"
    await click(m.cb_build_delete, f"bdel:{bid}")
    assert "спишутся" in last_text(), "удаление сборки предупреждает о расходах"
    await click(m.cb_build_delete_ok, f"bdelok:{bid}")
    assert cash() == k2 and total() == c2 - 15, "удалил сборку: расходы 15 потрачены, детали на складе"
    bid = m.create_build()
    m.assign_part(x, bid)
    await click(m.cb_sell_build, f"bsell:{bid}")
    await type_text(m.on_sale_price, "150")
    before = cash(), total()
    await click(m.cb_history_build_delete_ok, f"bhdelok:{bid}")
    assert (cash(), total()) == before, "стёр сборку из истории: капитал не изменился"

    # ---------- новый месяц ----------
    end_dec = total()
    at("2027-01-01")
    m.ensure_snapshot()
    m.ensure_snapshot()
    assert [s["month"] for s in m.list_snapshots()] == ["2026-12", "2027-01"], "снимок раз в месяц"
    dec = m.capital_months()[0]
    assert dec["end"] == end_dec, "декабрь закрыт капиталом на конец"
    await move("out", "100")
    await sell(y, 360)
    jan = m.capital_months()[1]
    assert jan["growth"] == 60 and jan["out"] == -100, "январь: рост 60, взято 100"
    assert m.capital_months()[0] == dec, "декабрь от январских движений не меняется"
    in_id = [x for x in m.list_money() if x["kind"] == "in"][0]["id"]
    cb = await click(m.cb_money_delete, f"capdok:{in_id}")
    fixed = m.capital_months()
    assert (not cb.show_alert and fixed[0]["growth"] == dec["growth"] and fixed[0]["end"] < dec["end"]
          and fixed[1]["growth"] == 60), "вложение прошлого месяца удалено (0.98): капитал пересчитан, рост прежний"
    await click(m.cb_capital_months, "caph")
    assert "Январь 2027" in last_text() and "Декабрь 2026" in last_text(), "экран по месяцам"

    # ---------- статистика и история ----------
    await click(m.cb_stats_home, "st")
    assert "Маржа" in last_text() and "Средний срок продажи: 8 дн." in last_text(), "статистика: маржа и срок"
    await click(m.cb_history_parts, "hp")
    assert any("300 → 360 (+60 · 17%)" in t for t in button_texts()), "маржа в кнопке истории"

    # ---------- залежавшееся ----------
    old = ssd(70, name="Древний")
    m.set_added_at(old, "2026-11-01")
    nodate = ssd(70, name="Без даты")
    m.set_added_at(nodate, None)
    await click(m.cb_stale, "stale")
    assert f"view:{old}" in buttons() and f"view:{nodate}" not in buttons(), "старое в списке, без даты нет"
    assert button_texts()[0].count("дн.") == 1 and "Без даты поступления" in last_text(), "подпись и пометка"
    await click(m.cb_stale_set, "staleset:90")
    assert m.stale_days() == 90 and f"view:{old}" not in buttons(), "порог меняется"
    await click(m.cb_stale_set, "staleset:30")
    await click(m.cb_view, f"view:{old}")
    assert "🐌 На складе: 61 дн." in last_text(), "значок в карточке"

    # ---------- целевая маржа ----------
    await move("margin", "50%")
    assert m.target_price(50) == 100, "целевая маржа 50%"
    await click(m.cb_money_ask, "capm:margin")
    await type_text(m.on_money, "100")
    assert m.target_margin() == 50, "100% ввести нельзя"
    await STATE.clear()

    # ---------- покупка целиком ----------
    k = cash()
    lot = m.save_lot(400, "2027-01-01", [
        ("gpu", {"name": "RTX", "count": 1, "price": 300}), ("case", {"name": "Корпус", "count": 1, "price": 40}),
        ("other", {"name": "Мышь", "count": 2, "price": 60})])
    assert cash() == k - 400, "покупка целиком вычтена из денег"
    ids = {p["cat"]: p["id"] for c in ("gpu", "case", "other") for p in m.list_parts(c) if p["lot_id"] == lot}
    await sell(ids["other"], 50, 1)
    bid = m.create_build()
    m.assign_part(ids["gpu"], bid)
    extra = ssd(95, name="Не из покупки")
    m.assign_part(extra, bid)
    await click(m.cb_sell_build, f"bsell:{bid}")
    await type_text(m.on_sale_price, "800")
    r = m.lot_result(lot)
    assert r["revenue"] == 650 and r["left"] == 70 and r["sold_cost"] == 330, "покупка: 50 + 3/4 от 800 = 650"
    await click(m.cb_lots, "lots")
    assert f"lotinfo:{lot}" in buttons(), "список покупок"
    await click(m.cb_lot_info, f"lotinfo:{lot}")
    assert "окупилась, сверху 250" in last_text() and "+320" in last_text(), "экран покупки"

    # ---------- все кнопки новых экранов имеют обработчик, длина в пределах Telegram ----------
    assert "cap" in [b.callback_data for r in m.main_menu().inline_keyboard for b in r], "капитал в главном меню"
    assert all(len(e[1]) < 4096 for e in LOG), "сообщения не длиннее 4096"
    assert (all(len(b.callback_data.encode()) <= 64 for e in LOG if hasattr(e[2], "inline_keyboard")
              for row in e[2].inline_keyboard for b in row)), "данные кнопок не длиннее 64 байт"

    # ---------- настоящая маршрутизация aiogram: кто ловит каждую новую кнопку ----------
    from aiogram.types import CallbackQuery, User
    names = {"cap": "cb_capital", "capm:out": "cb_money_ask", "capl": "cb_money_moves", "caph": "cb_capital_months",
             "capd:1": "cb_money_delete", "capdok:1": "cb_money_delete", "stale": "cb_stale",
             "staleset:30": "cb_stale_set", "lots": "cb_lots", "lotinfo:1": "cb_lot_info", "lot": "cb_lot",
             "delok:1": "cb_delete_ok", "delloss:1": "cb_delete_ok", "del:1": "cb_delete"}
    for data, want in names.items():
        event = CallbackQuery(id="1", from_user=User(id=1, is_bot=False, first_name="t"), chat_instance="1", data=data)
        got = None
        for h in handlers("callback_query"):
            if (await h.check(event, state=STATE, raw_state=None))[0]:
                got = h.callback.__name__
                break
        assert got == want, f"кнопка {data} → {got}"


def test_capital():
    m.ALLOWED_IDS[:] = [1, 2]
    m.OWNER_ID = 1
    m.now_dt = lambda: NOW[0]
    asyncio.run(run())

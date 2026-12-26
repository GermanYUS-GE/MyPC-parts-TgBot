"""Проверка 0.98: копии по дням, правка продаж и прошлых месяцев, объединение клиентов."""
import asyncio

from tests.helpers import A, B, alert, datas, find, labels, m, main_dump, press, say, texts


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
    clear()
    m.set_setting("overhead", 0)
    now = [m.datetime(2026, 10, 10, 12, 0, tzinfo=m.timezone(m.timedelta(hours=4)))]
    m.now_dt = lambda: now[0]

    def at(month, day, hour=12, year=2026):
        now[0] = now[0].replace(year=year, month=month, day=day, hour=hour)

    def cap():
        c = m.capital()
        return c["cash"], c["total"]

    def grow():
        return [r["growth"] for r in m.capital_months()]

    def linked():
        rows = m.capital_months()
        return all(a["end"] == b["start"] for a, b in zip(rows, rows[1:])) and rows[-1]["end"] == m.capital()["total"]

    # --- прошлые месяцы ---
    old, early, a, b = gpu(), gpu(100), gpu(), gpu()
    m.sell_part(old, 250)  # продано до начала учёта
    at(10, 10, 15)
    m.start_money(1000)
    at(10, 20)
    m.sell_part(a, 300)  # +100
    m.record_money("biz", 20, "такси")
    m.record_money("in", 50, "")
    taxi = [x for x in m.list_money() if x["kind"] == "biz"][0]["id"]
    at(11, 1)
    m.ensure_snapshot()
    at(11, 15)
    m.sell_part(b, 260)  # +60
    at(12, 1)
    m.ensure_snapshot()
    at(12, 5)
    assert grow() == [80, 60, 0] and linked(), f"исходно {grow()}"
    c0 = cap()
    # движение прошлого месяца
    await press(A, "capl")
    assert f"mv:card:{taxi}" in datas(), "старое движение есть в списке"
    await tap(f"mv:card:{taxi}")
    assert "прошлый месяц" in texts()[0], "предупреждает о пересчёте"
    await tap("mv:edit")
    await say(A, "ой")
    assert "Не понял сумму" in texts()[0], "непонятная сумма"
    await say(A, "25 такси туда")
    assert grow() == [75, 60, 0] and linked() and cap() == (c0[0] - 5, c0[1] - 5), (
        f"расход октября 20 → 25 {grow()}")
    assert "такси туда" in texts()[0], "пометка новая"
    await tap("mv:edit")
    await say(A, "99999")
    assert "На руках только" in texts()[0] and grow() == [75, 60, 0], "больше налички записать нельзя"
    await press(A, f"capdok:{taxi}")
    assert grow() == [100, 60, 0] and linked() and cap()[1] == c0[1] + 20, f"расход удалён {grow()}"
    await press(A, f"capdok:{taxi}")
    assert alert() and grow() == [100, 60, 0], "второе нажатие ничего не меняет"
    invest = [x for x in m.list_money() if x["kind"] == "in"][0]
    assert m.edit_move(invest, 80, "") is None and grow() == [100, 60, 0] and linked(), "вложение на рост не влияет"
    # цена продажи прошлого месяца
    c1 = cap()
    await press(A, f"view:{a}")
    await tap("se:price")
    await say(A, "310")
    assert grow() == [110, 60, 0] and linked() and cap() == (c1[0] + 10, c1[1] + 10), (
        f"цена октября 300 → 310 {grow()}")
    assert "310" in texts()[0] and "прибыль +110" in texts()[0], "итог продажи"
    # дата: из ноября в октябрь и обратно
    await press(A, f"se:day:p:{b}")
    await say(A, "31.12.2026")
    assert "Не понял дату" in texts()[0], "будущая дата не принимается"
    await say(A, "01.10.2026")
    assert "считает с 10.10.2026" in texts()[0], "раньше начала учёта нельзя"
    c2 = cap()
    await say(A, "25.10")
    assert grow() == [170, 0, 0] and linked() and cap() == c2, f"продажа перенесена в октябрь {grow()}"
    await press(A, f"se:day:p:{b}")
    await say(A, "02.12.2026")
    assert grow() == [110, 0, 60] and linked() and cap() == c2, f"и в декабрь {grow()}"
    await press(A, f"se:set:p:{b}:1")
    assert m.get_part(b)["sold_at"][:10] == "2026-12-04" and grow() == [110, 0, 60], "«Вчера»"
    assert m.edit_sale_day(f"p:{b}", m.date(2026, 10, 10)) is None and grow() == [170, 0, 0] and linked(), (
        "в день начала учёта")
    assert m.edit_sale_price(f"p:{b}", 270) is None and grow() == [180, 0, 0] and cap()[0] == c2[0] + 10, (
        "и цена после этого верна")
    # продано до начала учёта: деньги на руках были посчитаны вживую
    c3, g3 = cap(), grow()
    assert m.edit_sale_price(f"p:{old}", 280) is None and cap() == c3 and grow() == g3, (
        "продажа до учёта: наличка прежняя")
    assert (m.edit_sale_day(f"p:{old}", m.date(2026, 11, 1)) and m.edit_sale_day(f"p:{old}", m.date(2026, 9, 1)) is None
          and cap() == c3 and grow() == g3), "её дату можно только раньше учёта"

    # --- цена и долг, дата и гарантия ---
    one_, two = m.add_client("Ираклий"), m.add_client("Ираклий (маркет)")
    sale = gpu()
    await press(A, f"sell:{sale}")
    await say(A, "300")
    assert f"se:day:p:{sale}" in datas(), "«Продал не сегодня» сразу после продажи"
    m.set_buyer(f"p:{sale}", one_)
    m.add_debt(one_, "sale", 100, "RTX", f"p:{sale}")
    c4 = cap()
    await press(A, f"se:price:p:{sale}")
    await say(A, "150")
    assert "заплатил 200" in texts()[0] and "меньше 200" in texts()[0], "цена не меньше заплаченного"
    await say(A, "340")
    assert m.sale_debt(f"p:{sale}")["left"] == 140 and cap() == (c4[0], c4[1] + 40), "долг вырос, наличка прежняя"
    assert m.edit_sale_price(f"p:{sale}", 200) is None and m.sale_debt(f"p:{sale}") is None and cap()[0] == c4[0], (
        "цена = заплаченному: долга нет")
    await press(A, f"wr:1m:p:{sale}")
    await press(A, f"se:set:p:{sale}:2")
    assert m.get_part(sale)["warranty"] == "2027-01-03", "обычная гарантия сдвинулась с датой"
    m.set_warranty(f"p:{sale}", "2027-05-05")
    await press(A, f"se:set:p:{sale}:0")
    assert m.get_part(sale)["warranty"] == "2027-05-05", "своя дата гарантии не меняется"
    # сборка
    bid = m.create_build()
    m.assign_part(early, bid)
    await press(A, f"bld:{bid}")
    assert "🧩 Разобрать сборку" in labels(), "кнопка «Разобрать»"
    m.sell_build(bid, 160, 100)
    g = grow()
    assert m.edit_sale_day(f"b:{bid}", m.date(2026, 11, 20)) is None and m.edit_sale_price(f"b:{bid}", 170) is None, (
        "сборка правится")
    assert grow() == [g[0], g[1] + 70, g[2] - 60] and linked(), f"прибыль сборки ушла в ноябрь {grow()}"
    m.unsell_build(bid)
    await press(A, f"bdel:{bid}")
    assert "Разобрать сборку" in texts()[0], "вопрос"
    await tap("bdelok")
    assert m.get_part(early)["build_id"] is None and m.get_build(bid) is None, "детали на складе"
    for text, want in [("вчера", "2026-12-04"), ("сегодня", "2026-12-05"), ("30.12", "2025-12-30"), ("30.12.2026", None), ("абв", None), ("1.1.1999", None)]:
        got = m.parse_past_day(text)
        assert (got.isoformat() if got else None) == want, f"день «{text}» {got}"

    # --- объединение ---
    m.update_client(one_, "contacts", [["phone", "555"]])
    m.update_client(two, "contacts", [["phone", "555"], ["tg", "@ira"]])
    m.update_client(two, "source", "MyMarket.ge")
    m.update_client(two, "note", "торгуется")
    m.add_client("Нино")
    m.set_buyer(f"p:{a}", two)
    m.add_appeal(two, "❓ Вопрос")
    m.add_debt(two, "own", 7)
    m.add_reminder(two, A, "2026-12-20", "позвонить")
    c5 = cap()
    await press(A, f"k:card:{one_}")
    await tap("k:merge")
    assert [d for d in datas() if "mask" in d][0] == f"k:mask:{one_}:{two}", "похожее имя первым"
    await tap("k:mask")
    await tap("k:mok")
    s = m.client_stats()[one_]
    assert m.get_client(two) is None and len(s["sales"]) == 2 and len(s["appeals"]) == 1 and s["own"] == 7 and len(m.list_reminders()) == 1, (
        "всё перешло")
    c = m.get_client(one_)
    assert c["contacts"] == [["phone", "555"], ["tg", "@ira"]] and c["source"] == "MyMarket.ge" and c["note"] == "торгуется" and cap() == c5, (
        "контакты без повторов, деньги те же")
    await press(A, f"k:mok:{one_}:{two}")
    assert alert(), "второе нажатие"

    # --- копии ---
    at(12, 5, 12)
    assert m.auto_copy() and m.auto_copy() is None, "первая копия сразу, вторая нет"
    at(12, 5, 23)
    assert m.auto_copy() and len(m.list_copies()) == 1, "вечером дневная заменяется"
    for day in range(6, 26):
        at(12, day, 22)
        if day == 6:
            assert m.auto_copy() is None, "раньше часа копий новой копии нет"
        at(12, day, 23)
        m.auto_copy()
    names = m.list_copies()
    assert len(names) == 14 and names[0].startswith("auto_2026-12-25") and names[-1].startswith("auto_2026-12-12"), (
        f"14 последних дней {len(names)}")
    # настройки
    await press(A, "bk")
    assert "bc:set" in datas() and "bc:list:0" in datas(), "кнопки копий у владельца"
    await press(B, "bk")
    assert "bc:set" not in datas(), "у второго их нет"
    for d in ("bc:set", "bc:on:0", "bc:list:0", f"bc:ok:{names[0]}"):
        await press(B, d)
        assert "только владелец" in (alert() or ""), f"второму нельзя {d}"
    await press(A, "bc:every:3")
    at(12, 26, 23)
    assert m.auto_copy() is None, "раз в 3 дня: рано"
    at(12, 28, 23)
    assert m.auto_copy(), "раз в 3 дня: пора"
    await press(A, "bc:own:keep")
    await say(A, "0")
    assert "от 1 до 365" in texts()[0], "границы"
    await say(A, "5")
    assert "Хранить: <b>5 дней" in texts()[0], "свой срок хранения"
    at(12, 31, 23)
    m.auto_copy()
    assert [n[5:15] for n in m.list_copies()] == ["2026-12-31", "2026-12-28"], f"старые удалены {m.list_copies()}"
    await press(A, "bc:on:0")
    at(1, 20, 23, 2027)
    assert m.auto_copy() is None and len(m.list_copies()) == 2, "выключено: новых нет, старые целы"
    await press(A, "bc:on:1")
    at(1, 21, 10, 2027)
    assert m.auto_copy(), "бот был выключен: пропущенная делается утром"
    # возврат
    m.set_setting(m.backup_key(A), 777)
    name = m.make_copy("auto")
    extra = gpu()
    m.set_setting("copies_keep", 9)
    m.set_setting(m.backup_key(A), 888)
    now[0] = now[0].replace(minute=5)
    await press(A, f"bc:ask:{name}")
    await tap("bc:ok")
    assert m.get_part(extra) is None and m.copies_keep() == 9 and m.get_setting_text(m.backup_key(A)) == "888", (
        "база вернулась, настройки чата прежние")
    before = [n for n in m.list_copies() if n.startswith("before_")]
    assert len(before) == 1 and "перед возвратом" in m.copy_text(before[0]), "прежняя база в списке"
    now[0] = now[0].replace(minute=9)
    await press(A, f"bc:ok:{before[0]}")
    assert m.get_part(extra) is not None, "к ней можно вернуться"
    # испорченный файл и чужие имена
    m.copy_path("auto_2027-01-01_230000").write_bytes(b"not a database, just bytes" * 100)
    await press(A, "bc:ok:auto_2027-01-01_230000")
    assert "испорчен" in (alert() or "") and m.get_part(extra), "испорченная копия базу не заменит"
    for d in ("bc:ok:auto_2020-01-01_230000", "bc:ok:../warehouse", "bc:every:999", "bc:zzz", "se:price:p:99999", "mv:card:99999", "k:merge:999:0"):
        await press(A, d)
        assert alert(), f"старая или чужая кнопка {d}"
    # тестовый режим
    dump = main_dump()
    await say(A, "/test")
    await press(A, "T~bc:list:0")
    assert "тестовом" in (alert() or "").lower(), "в тесте копии отключены"
    await press(A, f"T~se:set:p:{a}:0")
    await say(A, "/test")
    assert main_dump() == dump, "основная база прежняя"


def test_copies_and_corrections():
    asyncio.run(run())

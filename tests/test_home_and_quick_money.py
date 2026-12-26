"""Проверка 0.9.2: капитал на главном экране, /capital, сумма свободным текстом. Через настоящий
диспетчер aiogram с поддельной сессией."""
import asyncio

from tests.helpers import A, OUT, alert, datas, last_id, m, main_dump, press, say, texts


async def run():
    m.init_db()
    a = m.assets()
    goods = m.money_text(a["stock"] + a["builds"])
    await say(A, "/menu")
    assert "ещё не введены" in texts()[0] and f"В деталях и сборках: <b>{goods}</b>" in texts()[0], (
        "меню до ввода денег")
    await say(A, "456")
    assert any("capm:start" in d for d in datas()), "сумма до старта: предлагает ввести деньги на руках"
    m.start_money(1000)
    total = m.money_text(m.capital()["total"])
    await say(A, "/menu")
    assert (f"Капитал: <b>{total}</b> · /capital" in texts()[0] and "Наличка: <b>1000</b>" in texts()[0]
          and f"сборках: <b>{goods}</b>" in texts()[0]), "капитал, наличка и остальное на первом экране"
    kb = OUT[-1].reply_markup.inline_keyboard
    assert kb[0][0].callback_data == "cap" and total in kb[0][0].text, "первая кнопка — капитал с суммой"
    await press(A, "home")
    assert "Наличка" in texts()[0], "кнопка «Главное меню» тоже показывает деньги"
    await say(A, "/capital")
    assert "Капитал:" in texts()[0] and "capm:out" in datas(), "/capital открывает капитал"

    await say(A, "456")
    q = last_id()
    assert "Что это?" in texts()[0] and datas() == ["qm:biz", "qm:srv", "qm:out", "qm:in", "qm:no"], (
        "456 → вопрос с кнопками")
    assert m.capital()["cash"] == 1000, "до ответа ничего не записано"
    await press(A, "qm:out", q)
    assert m.capital()["cash"] == 544 and "Наличка: <b>544</b>" in texts()[0], "трата 456: осталось 544"
    await press(A, "qm:out", q)
    assert alert() and m.capital()["cash"] == 544, "двойное нажатие не записывает второй раз"

    # два вопроса подряд, ответы вперемешку, пометка с опасными символами
    await say(A, "100 бензин <b>")
    q1 = last_id()
    await say(A, "1 500 от брата")
    q2 = last_id()
    await press(A, "qm:in", q2)
    assert m.capital()["cash"] == 2044, "вложение 1500 по второму вопросу"
    await press(A, "qm:out", q1)
    assert m.capital()["cash"] == 1944 and "бензин &lt;b&gt;" in texts()[0], (
        "трата 100 по первому, пометка безопасна")
    rm = [d for d in datas() if d.startswith("capd:")][0]
    await press(A, rm)
    await press(A, rm.replace("capd", "capdok"))
    assert m.capital()["cash"] == 2044, "ошибочную запись можно удалить"
    assert m.capital_months()[-1]["growth"] == 0, "траты и вложения не считаются ростом"

    await say(A, "99999")
    await press(A, "qm:out", last_id())
    assert "только 2044" in (alert() or ""), "трата больше налички не проходит"
    await say(A, "50")
    q = last_id()
    await press(A, "qm:no", q)
    await press(A, "qm:in", q)
    assert m.capital()["cash"] == 2044, "отмена: ничего не записано"
    await say(A, "1.500")
    assert "Не понял сумму" in texts()[0], "непонятная сумма — подсказка"
    await say(A, "привет")
    assert "Ничего не нашёл" in texts()[0], "обычный текст — это поиск (с 0.95)"

    # число в ответ на вопрос бота — это ответ, а не трата
    pid = m.add_part("ssd", {"name": "Х", "size": 500, "type": "NVMe", "count": 1, "health": 100, "price": 50})
    await press(A, f"sell:{pid}")
    await say(A, "80")
    assert m.get_part(pid)["sold_price"] == 80 and "трата" not in texts()[0], "цена продажи не принята за трату"

    # в тестовом режиме
    before = main_dump()
    await say(A, "/test")
    assert "/capital" in texts()[1], "главный экран в тесте тоже с деньгами"
    await say(A, "10")
    await press(A, "T~qm:out", last_id())
    assert "Записал" in texts()[0], "трата в тесте записалась"
    await say(A, "/test")
    assert main_dump() == before, "после выхода основная база прежняя"
    await say(987654321, "456")
    assert not OUT, "чужому человеку бот не отвечает"


def test_home_and_quick_money():
    asyncio.run(run())

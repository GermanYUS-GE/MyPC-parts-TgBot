"""Проверка 0.9.1 без Telegram: тестовый режим /test. Обновления идут через настоящий диспетчер aiogram
(middleware, фильтры, кнопки), вместо Telegram — поддельная сессия."""
import asyncio

from aiogram.methods import EditMessageText

from tests.helpers import A, B, OUT, alert, datas, m, main_dump, press, say, texts


async def run():
    m.init_db()
    pid = m.add_part("ssd", {"name": "Реальный", "size": 500, "type": "NVMe", "count": 1, "health": 100, "price": 50})
    before = main_dump()
    copy = m.test_db_path(A)

    await press(A, f"view:{pid}")
    assert "Реальный" in texts()[0] and "ТЕСТ" not in texts()[0] and f"del:{pid}" in datas(), (
        "обычный режим как раньше")

    # недописанный обычный вопрос сбрасывается при входе
    await press(A, f"sell:{pid}")
    await say(A, "/test")
    assert copy.exists() and len(texts()) == 2, "/test включил режим, копия создана"
    assert all(t.startswith("🧪 <b>ТЕСТ</b>") for t in texts()), "каждое сообщение с пометкой ТЕСТ"
    assert all(d.startswith("T~") for d in datas()) and "T~testoff" in datas(), (
        "кнопки помечены, есть «Выйти из теста»")
    await say(A, "77")
    assert main_dump() == before, "цена из прошлого вопроса никуда не записалась"

    # старая обычная кнопка в тесте
    await press(A, f"delok:{pid}")
    assert alert() and m.get_part(pid) is not None, "обычная кнопка в тесте не срабатывает"

    # работа в тесте
    await press(A, f"T~delok:{pid}")
    assert any("SSD" in t for t in texts()), "в тесте деталь удалена, список показан"
    await press(A, f"T~view:{pid}")
    assert "не найдена" in texts()[0], "в копии её больше нет"
    await press(A, "T~capm:start")
    await say(A, "1000")
    assert "Капитал:" in texts()[0] and "1000" in texts()[0], "капитал в тесте вводится"
    await press(A, "T~add:other")
    await say(A, "Пробная")
    assert m.TEST_DB.get() is None and main_dump() == before, "основная база не изменилась ни на байт"

    # иконки: замена в тесте не видна в обычном режиме
    token = m.TEST_DB.set(copy)
    m.set_icon("ssd", "🧨", None)
    assert m.icon_info("ssd")[0] == "🧨", "иконка в тесте поменялась"
    m.TEST_DB.reset(token)
    assert m.icon_info("ssd")[0] != "🧨", "в основной базе иконка прежняя"

    # второй пользователь работает в обычном режиме одновременно
    await press(B, f"view:{pid}")
    assert "Реальный" in texts()[0] and "ТЕСТ" not in texts()[0], "второй пользователь не в тесте и видит деталь"
    await asyncio.gather(press(A, "T~cap"), press(B, "cap"))
    marks = {x.chat_id: x.text.startswith("🧪") for x in OUT if isinstance(x, EditMessageText)}
    assert marks == {A: True, B: False}, "одновременная работа не путает базы"

    # копии и восстановление отключены
    await say(A, "/backup")
    assert "отключены" in texts()[0] and len(OUT) == 1, "/backup в тесте не трогает закреплённую копию"
    await press(A, "T~bk")
    assert "отключены" in (alert() or ""), "кнопка копии в тесте отключена"
    await press(A, "T~bksend")
    assert "отключены" in (alert() or "") and len(OUT) == 1, "обновление копии в тесте отключено"

    # перезапуск бота: режим сохраняется, старая копия обновляется
    with m.closing(m.sqlite3.connect(copy)) as c, c:
        c.execute("DROP TABLE capital_snaps")
    m.upgrade_test_copies()
    await press(A, "T~cap")
    assert "ТЕСТ" in texts()[0], "после перезапуска всё ещё в тесте"
    (m.DATA_DIR / "test_mode_999.db").write_bytes(b"not a database at all, just text" * 40)
    m.upgrade_test_copies()
    assert not (m.DATA_DIR / "test_mode_999.db").exists() and copy.exists(), "испорченная копия удалена, рабочая цела"

    # выход кнопкой посреди вопроса
    await press(A, "T~capm:out")
    await press(A, "T~testoff")
    assert not copy.exists() and list(m.DATA_DIR.glob("test_mode_*")) == [], "выход: файлы копии удалены"
    assert len(texts()) == 2 and not any("🧪" in t for t in texts()) and "testoff" not in datas(), (
        "после выхода обычное меню")
    await say(A, "500")
    assert main_dump() == before, "число после выхода никуда не записалось"
    await press(A, f"T~delok:{pid}")
    assert "тестового режима" in (alert() or "") and m.get_part(pid) is not None and main_dump() == before, (
        "старая тестовая «Удалить» не трогает основную базу")
    await press(A, f"view:{pid}")
    assert "Реальный" in texts()[0], "настоящая деталь на месте"

    # повторный вход — чистая копия, выход командой
    await say(A, "/test")
    await press(A, f"T~view:{pid}")
    assert "Реальный" in texts()[0], "новый тест начинается с чистой копии"
    await say(A, "/test")
    assert not copy.exists() and main_dump() == before, "выход командой /test, база прежняя"
    await say(A, "/menu")
    assert not texts()[0].startswith("🧪"), "/menu в обычном режиме"
    await say(987654321, "/test")
    assert not OUT and not m.test_db_path(987654321).exists(), "чужой человек режим не включит"

    longest = max(len(b.encode()) for b in ["T~lotinfo:9999999", "T~bfold:999999:999999", "T~diffq:999999:connection:9999",
                                            "T~st:m:2026-12-23"])
    assert longest <= 64, "данные кнопок с пометкой влезают в 64 байта"


def test_test_mode():
    asyncio.run(run())

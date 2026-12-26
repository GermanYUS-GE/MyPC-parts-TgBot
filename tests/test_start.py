"""Запуск бота целиком: main.py от пустой папки до опроса Telegram, без сети."""
import asyncio

import main as start_file
from tests.helpers import FakeSession, OUT, m, texts


def test_start(monkeypatch, tmp_path):
    app = m._home("ensure_single_instance")
    polled = []

    async def polling(bot):
        await asyncio.sleep(0.1)  # дать фоновым задачам сделать первый круг
        polled.append(bot)

    real_bot = app.Bot
    monkeypatch.setattr(m._home("DB_PATH"), "DB_PATH", tmp_path / "new" / "warehouse.db")
    monkeypatch.setattr(m._home("DATA_DIR"), "DATA_DIR", tmp_path / "new")
    monkeypatch.setattr(app, "Bot", lambda **kw: real_bot(session=FakeSession(), **kw))
    monkeypatch.setattr(app, "LOCK_PORT", 0)  # 0 — любой свободный порт: не спорить с запущенным ботом
    monkeypatch.setattr(app.dp, "start_polling", polling)
    asyncio.run(start_file.main())
    assert polled and (tmp_path / "new" / "warehouse.db").exists()
    assert any(type(x).__name__ == "SetMyCommands" for x in OUT), "команды заданы"
    assert any("Склад комплектующих" in t for t in texts()), "после обновления пришло меню"

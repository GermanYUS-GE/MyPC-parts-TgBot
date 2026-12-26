"""Обработка ошибок и устройство кода."""
import asyncio
import subprocess
import sys
from pathlib import Path

from aiogram.exceptions import TelegramBadRequest

from tests.helpers import A, OUT, alert, handlers, m, press, say, texts

ROOT = Path(__file__).resolve().parent.parent
MODULES = [".".join(p.relative_to(ROOT).with_suffix("").parts)
           for p in sorted((ROOT / "bot").rglob("*.py")) if p.name != "__init__.py"]


def broken(error):
    def fail(*args, **kwargs):
        raise error
    return fail


def test_user_is_told_about_error(monkeypatch, caplog):
    async def run():
        m.init_db()
        monkeypatch.setattr(m._home("list_sold_parts"), "db", broken(RuntimeError("диск полон")))
        await press(A, "hp")
        assert alert() == m.ERROR_TEXT, "на кнопку — всплывающее окно"
        monkeypatch.setattr(m._home("on_free_text"), "search_all", broken(RuntimeError("диск полон")))
        await say(A, "rtx")
        assert texts() == [m.ERROR_TEXT], "на сообщение — ответ"
        assert "диск полон" in caplog.text, "подробности в логе"
    asyncio.run(run())


def test_bot_works_after_error(monkeypatch):
    async def run():
        m.init_db()
        with monkeypatch.context() as patch:
            patch.setattr(m._home("home_text"), "home_text", broken(ValueError("x")))
            await press(A, "home")
            assert alert() == m.ERROR_TEXT
        await press(A, "home")
        assert "Склад комплектующих" in texts()[0]
    asyncio.run(run())


def test_harmless_telegram_errors_are_silent(monkeypatch):
    async def run():
        m.init_db()
        old = TelegramBadRequest(method=None, message="Bad Request: query is too old and response timeout expired")
        monkeypatch.setattr(m._home("home_text"), "home_text", broken(old))
        await press(A, "home")
        assert not OUT
    asyncio.run(run())


def test_unknown_button_is_last():
    names = [h.callback.__name__ for h in handlers("callback_query")]
    assert names[-1] == "cb_unknown"
    assert [h.callback.__name__ for h in handlers("message")][-1] == "on_free_text"


def test_every_module_imports_alone():
    """Модули ссылаются друг на друга по кругу: каждый должен загружаться первым."""
    code = ("import sys\n"
            "for name in sys.argv[1:]:\n"
            "    for key in [k for k in sys.modules if k.split('.')[0] == 'bot']:\n"
            "        del sys.modules[key]\n"
            "    __import__(name)\n")
    runs = [subprocess.Popen([sys.executable, "-X", "utf8", "-c", code, *MODULES[part::4]], cwd=ROOT,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8") for part in range(4)]
    for run in runs:
        errors = run.communicate()[1]
        assert run.returncode == 0, errors


def test_data_layer_does_not_know_screens():
    for path in (ROOT / "bot").glob("*.py"):
        if path.name != "app.py":
            assert "bot.screens" not in path.read_text(encoding="utf-8"), path.name

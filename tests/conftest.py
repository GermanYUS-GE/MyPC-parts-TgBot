"""Каждый тест получает свою базу во временной папке и чистое состояние бота."""
import os

os.environ["OWNER_ID"] = "11,22"  # до импорта бота: фильтр доступа собирается при запуске
os.environ["BOT_TOKEN"] = "1:x"   # настоящий токен из .env тестам не нужен

import pytest  # noqa: E402

from tests.helpers import N, OUT, m, make_base  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_bot(tmp_path, monkeypatch):
    config, dates = m._home("DB_PATH"), m._home("now_dt")
    make_base(tmp_path / "warehouse.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "warehouse.db")
    monkeypatch.setattr(config, "OWNER_ID", config.OWNER_ID)  # вернуть, если тест их поменяет
    monkeypatch.setattr(dates, "now_dt", dates.now_dt)
    allowed = list(m.ALLOWED_IDS)
    OUT.clear()
    N[0] = 100
    m._ICON_CACHE.clear()
    m.REMIND_RETRY.clear()
    m.dp.storage.storage.clear()
    yield
    m.ALLOWED_IDS[:] = allowed

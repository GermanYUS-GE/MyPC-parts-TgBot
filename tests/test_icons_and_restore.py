"""Иконки категорий, /backup и /restore."""
import asyncio
import sqlite3
from contextlib import closing

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import MessageEntity

from tests.helpers import m, make_base

LOG = []


class Msg:
    message_id = 1

    class chat:
        id = 1

    class from_user:  # с 0.7.1 /restore проверяет, кто прислал
        id = 1

    def __init__(self, text=None, entities=None, document=None, caption=None):
        self.text, self.entities, self.document, self.caption = text, entities, document, caption

    async def edit_text(self, text, reply_markup=None):
        LOG.append((text, reply_markup))

    async def answer(self, text, reply_markup=None):
        LOG.append((text, reply_markup))
        return self


class CB:
    def __init__(self, data):
        self.data, self.message, self.alert = data, Msg(), None

    async def answer(self, text=None, show_alert=False):
        self.alert = text


class Doc:
    file_size = 1000


class FakeBot:
    sent = []

    async def edit_message_reply_markup(self, **kw):
        pass

    async def send_document(self, chat_id, file, caption=None, disable_notification=None):
        self.sent.append((chat_id, file, caption))

        class S:
            message_id = 10
        return S()

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        pass

    async def delete_message(self, chat_id, message_id):
        pass

    async def download(self, document, destination):
        make_base(destination)
        with closing(sqlite3.connect(destination)) as conn, conn:  # другой склад: 8 деталей, одна видеокарта
            conn.execute("DELETE FROM parts WHERE id > 8")  # «присланная» копия


async def run():
    m.init_db()
    st = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    bot = FakeBot()
    # обычный эмодзи
    await m.cb_icon_set(CB("icset:mb"), st)
    await m.on_icon(Msg("🟩"), st, bot)
    assert m.ic("mb") == "🟩", "обычный эмодзи для платы сохранён"
    # свой эмодзи
    await m.cb_icon_set(CB("icset:cpu"), st)
    ent = MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="5368324170671202286")
    await m.on_icon(Msg("👍", entities=[ent]), st, bot)
    assert 'emoji-id="5368324170671202286"' in m.ic("cpu"), "свой эмодзи для процессора сохранён"
    b = m.icon_btn("cpu", "Процессор", "cat:cpu")
    assert b.icon_custom_emoji_id == "5368324170671202286" and b.text == "Процессор", "кнопка со своим эмодзи"
    t, mk = m.without_custom_emoji(m.ic("cpu") + " x", m.kb([[b]]))
    assert "tg-emoji" not in t and mk.inline_keyboard[0][0].icon_custom_emoji_id is None, (
        "запасной вариант без своих эмодзи")
    await m.cb_icon_set(CB("icset:ram"), st)
    await m.on_icon(Msg("abc"), st, bot)
    assert "только эмодзи" in LOG[-1][0], "буквы вместо эмодзи не принимаются"
    await st.clear()
    await m.cb_icon_default(CB("icdef:mb"), st)
    assert m.ic("mb") == m.CATEGORIES["mb"]["icon"], "стандартная иконка возвращается"
    menu = [x.callback_data for r in m.parts_menu().inline_keyboard for x in r]
    assert "icons" in menu, "в меню комплектующих есть «Иконки категорий»"

    # бэкап
    await m.cmd_backup(Msg("/backup"), st, bot)  # с 0.8: файл в закреплённом сообщении
    f = bot.sent[-1][1]
    assert f.filename.endswith(".db") and f.data[:15] == b"SQLite format 3", "бэкап: присылается файл SQLite"
    # восстановление
    before = len(m.list_parts("gpu", free_only=False))
    await m.on_restore(Msg(document=Doc(), caption="/restore"), st, bot)
    assert "База восстановлена: деталей в ней 8" in LOG[-2][0], f"восстановление: {LOG[-2][0][:60]}"
    assert len(list((m.DATA_DIR / "copies").glob("before_*.db"))) == 1, "прежняя база сохранена рядом"
    assert len(m.list_parts("gpu", free_only=False)) == 1 and before > 1, "после восстановления база другая"
    assert m.ic("cpu") == m.CATEGORIES["cpu"]["icon"], "иконки после восстановления берутся из новой базы"


def test_icons_and_restore():
    m.OWNER_ID = 1
    asyncio.run(run())

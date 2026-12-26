"""Общее для тестов: доступ к функциям бота, база для теста и поддельный Telegram."""
import hashlib
import importlib
import pkgutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User

import bot as package
from bot.screens.testmode import TestLabelMiddleware

SEED = Path(__file__).with_name("seed.sql").read_text(encoding="utf-8")


class BotCode:
    """Весь код бота под одним именем: m.add_part, m.show_card. В каком файле лежит функция, тесту знать
    не нужно. Присваивание (m.now_dt = ...) меняет её там, где она живёт, то есть сразу для всего бота."""
    def __init__(self):
        names = [x.name for x in pkgutil.walk_packages(package.__path__, "bot.") if not x.ispkg]
        first = ["bot.config", "bot.dates"]
        names = first + sorted((n for n in names if n not in first), key=lambda n: (n.count("."), n == "bot.app", n))
        self.__dict__["modules"] = [importlib.import_module(n) for n in names]

    def _home(self, name):
        for module in self.modules:
            if name in vars(module):  # функция могла быть сюда импортирована: нужен файл, где она написана
                return sys.modules.get(getattr(vars(module)[name], "__module__", None) or "", module) \
                    if callable(vars(module)[name]) else module
        raise AttributeError(f"В коде бота нет «{name}»")

    def __getattr__(self, name):
        return getattr(self._home(name), name)

    def __setattr__(self, name, value):
        setattr(self._home(name), name, value)


m = BotCode()


def make_base(path):
    """Создаёт файл базы с выдуманным складом (tests/seed.sql)."""
    Path(path).unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(SEED)


def main_dump():
    """Отпечаток основной базы: одинаковый — значит, в ней ничего не изменилось."""
    with closing(sqlite3.connect(m.DB_PATH)) as conn:
        return hashlib.md5("\n".join(conn.iterdump()).encode()).hexdigest()


def handlers(kind):
    """Обработчики в том порядке, в котором их проверяет бот. kind: "message" или "callback_query"."""
    return [h for router in m.dp.chain_tail for h in router.observers[kind].handlers]


def new_state(user=1):
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=user, user_id=user))


# --- Telegram целиком: обновления идут через настоящий диспетчер, наружу ничего не отправляется ---
A, B = 11, 22  # владелец и второй пользователь (OWNER_ID задан в conftest.py)
OUT = []       # что бот отправил в ответ на последнее действие
N = [100]      # счётчик id сообщений


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        OUT.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            N[0] += 1
            return Message(message_id=N[0], date=datetime.now(), chat=Chat(id=method.chat_id, type="private"),
                           text=method.text).as_(bot)
        return True


bot = Bot("1:x", session=FakeSession(), default=DefaultBotProperties(parse_mode="HTML"))
bot.session.middleware(TestLabelMiddleware())


def base(uid):
    return dict(date=datetime.now(), chat=Chat(id=uid, type="private"))


async def say(uid, text):
    """Написать боту сообщение."""
    OUT.clear()
    N[0] += 1
    await m.dp.feed_update(bot, Update(update_id=N[0], message=Message(
        message_id=N[0], from_user=User(id=uid, is_bot=False, first_name="u"), text=text, **base(uid))))


async def press(uid, data, message_id=5):
    """Нажать кнопку."""
    OUT.clear()
    N[0] += 1
    await m.dp.feed_update(bot, Update(update_id=N[0], callback_query=CallbackQuery(
        id="1", from_user=User(id=uid, is_bot=False, first_name="u"), chat_instance="1", data=data,
        message=Message(message_id=message_id, text="x", **base(uid)))))


def texts():
    return [x.text for x in OUT if isinstance(x, (SendMessage, EditMessageText))]


def alert():
    return next((x.text for x in OUT if isinstance(x, AnswerCallbackQuery) and x.show_alert), None)


def sent_buttons():
    return [b for x in OUT if isinstance(getattr(x, "reply_markup", None), InlineKeyboardMarkup)
            for row in x.reply_markup.inline_keyboard for b in row]


def datas():
    return [b.callback_data for b in sent_buttons()]


def labels():
    return [b.text for b in sent_buttons()]


def last_id():
    return N[0]


def find(prefix):
    """Кнопка последнего сообщения, начинающаяся с prefix."""
    got = [d for d in datas() if d.startswith(prefix)]
    assert got, (prefix, datas(), texts())
    return got[0]

"""Состояния диалогов (FSM) и поля для разовых вопросов."""
from aiogram.fsm.state import State, StatesGroup

from bot.catalog import field


# Одно и то же состояние используется и для добавления,
# и для изменения одного поля. Вся «память» диалога лежит в state.get_data():
#   cat, idx (какое поле сейчас), values (уже введённое), single (меняем одно поле?),
#   part_id, other (ввод своего варианта), prompt_id (id сообщения с вопросом)
class Form(StatesGroup):
    waiting = State()


class BuildName(StatesGroup):
    waiting = State()


class Sale(StatesGroup):
    waiting = State()


class ExpenseForm(StatesGroup):
    waiting = State()


class OverheadForm(StatesGroup):
    waiting = State()


class DateForm(StatesGroup):
    waiting = State()


class IconForm(StatesGroup):
    waiting = State()


class DiffPrice(StatesGroup):
    waiting = State()


class MoneyForm(StatesGroup):
    waiting = State()


class LotForm(StatesGroup):
    price = State()
    day = State()
    fix = State()


SALE_FIELD = field("sale", "Цена продажи", "number", minimum=0)
EXPENSE_FIELD = field("expense", "Сумма", "number")          # строго больше нуля
OVERHEAD_FIELD = field("overhead", "Авто-расходы", "number", minimum=0)
LOT_PRICE_FIELD = field("lot_price", "Цена покупки", "number")   # строго больше нуля
LOT_FIX_FIELD = field("lot_fix", "Цена детали", "number", minimum=0)

MONEY_FIELD = field("money", "Сумма", "number", minimum=0)
MARGIN_FIELD = field("margin", "Целевая маржа", "number", minimum=1, maximum=90)


class ClientForm(StatesGroup):
    waiting = State()  # какой ответ ждём, лежит в step: name/contact/source/note/reason/anote/amoney


class DeskForm(StatesGroup):
    waiting = State()  # step: paid/debt/whose/back/warr/ptext/pday/ptime/pedit/sprice/sday/move/copies

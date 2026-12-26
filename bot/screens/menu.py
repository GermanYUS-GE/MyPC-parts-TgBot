"""Главное меню, команды /start и /menu, иконки категорий."""
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup

from bot.catalog import CATEGORIES, GROUPS, MENU
from bot.config import ALLOWED_IDS, VERSION
from bot.database import TEST_DB, get_setting_text, set_setting
from bot.finance import assets, capital
from bot.states import IconForm
from bot.texts import esc, money_text
from bot.ui import btn, ic, icon_btn, kb, remove_keyboard, set_icon, show
from bot.screens import plans

router = Router()


PARTS_TEXT = "🧩 <b>Комплектующие</b>\n\nВыбери категорию:"


def home_text():
    """Главный экран: капитал, наличка и остальное видны сразу. /capital в тексте нажимается."""
    cap = capital()
    if cap is None:
        a = assets()
        cash = "💰 Деньги на руках ещё не введены · /capital"
        goods = a["stock"] + a["builds"]
    else:
        cash = (f"💰 Капитал: <b>{money_text(cap['total'])}</b> · /capital\n"
                f"💵 Наличка: <b>{money_text(cap['cash'])}</b>")
        if cap["owed"]:
            cash += f"\n💳 Мне должны: <b>{money_text(cap['owed'])}</b>"
        goods = cap["stock"] + cap["builds"]
    return (f"🖥 <b>Склад комплектующих</b>  <i>v{VERSION}</i>\n\n{cash}\n"
            f"📦 В деталях и сборках: <b>{money_text(goods)}</b>\n\n"
            "<i>Напиши название детали или имя клиента, чтобы найти, или «такси 20», чтобы записать расход.</i>")


def main_menu():
    cap = capital()
    return kb(([[btn("🚪 Выйти из теста", "testoff")]] if TEST_DB.get() else []) + [
        [btn("💰 Капитал" + (f": {money_text(cap['total'])}" if cap else ""), "cap")],
        [btn(plans.plans_title(), "rm:list:0")],
        [btn("🧩 Комплектующие", "parts")],
        [btn("🛠 Сборки", "builds")],
        [btn("👥 Клиенты", "k:list:0"), btn("🏪 Продавцы", "sl:list:0")],
        [btn("📜 История и статистика", "hist")],
        [btn("💾 Резервная копия", "bk")],
    ])


def parts_menu():
    rows = [[btn("🛒 Покупка целиком", "lot")]]
    for item in MENU:
        if item.startswith("group:"):
            key = item.split(":")[1]
            group = GROUPS[key]
            rows.append([icon_btn(key, group['title'], f"grp:{key}")])
        else:
            cat = CATEGORIES[item]
            rows.append([icon_btn(item, cat['title'], f"cat:{item}")])
    rows.append([btn("🎨 Иконки категорий", "icons")])
    rows.append([btn("⬅️ Назад", "home")])
    return kb(rows)


ICON_KEYS = ["mb", "cpu", "cooler", "ram", "storage", "ssd", "hdd", "gpu", "psu", "case", "fan", "other"]


def icon_title(key):
    return CATEGORIES[key]["title"] if key in CATEGORIES else GROUPS[key]["title"]


async def show_icons(message, edit):
    text = ("🎨 <b>Иконки категорий</b>\n\n"
            "Нажми на категорию и пришли эмодзи: обычный с клавиатуры или свой из набора "
            "(свои эмодзи видны, если у владельца бота есть Telegram Premium).")
    rows = [[icon_btn(k, icon_title(k), f"icset:{k}")] for k in ICON_KEYS]
    rows.append([btn("⬅️ Назад", "parts")])
    await show(message, text, kb(rows), edit)


def group_menu(group_key):
    group = GROUPS[group_key]
    rows = []
    for cat_key in group["items"]:
        cat = CATEGORIES[cat_key]
        rows.append([icon_btn(cat_key, cat['title'], f"cat:{cat_key}")])
    rows.append([btn("⬅️ Назад", "parts")])
    return kb(rows)


# --- навигация ---
MENU_BUTTON = "📋 Меню"

# Постоянная кнопка внизу экрана (вместо клавиатуры): открывает главное меню новым сообщением
REPLY_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=MENU_BUTTON)]],
                               resize_keyboard=True, is_persistent=True)
MENU_BUTTON_TEXT = f"Кнопка «{MENU_BUTTON}» внизу всегда открывает главное меню 👇"
BOT_COMMANDS = [
    BotCommand(command="menu", description="Главное меню"),
    BotCommand(command="capital", description="Капитал и деньги на руках"),
    BotCommand(command="plans", description="Планы и напоминания"),
    BotCommand(command="clients", description="Клиенты"),
    BotCommand(command="sellers", description="Продавцы: у кого куплено"),
    BotCommand(command="backup", description="Обновить копию базы"),
    BotCommand(command="test", description="Тестовый режим: включить или выйти"),
    BotCommand(command="start", description="Перезапуск и кнопка «Меню»"),
]


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(MENU_BUTTON_TEXT, reply_markup=REPLY_KB)
    await message.answer(home_text(), reply_markup=main_menu())


@router.message(Command("menu"))
@router.message(F.text == MENU_BUTTON)
async def cmd_menu(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))  # недописанный вопрос
    await message.answer(home_text(), reply_markup=main_menu())


async def announce_update(bot):
    """Один раз после выхода 0.8: каждому пользователю — кнопка «Меню» и главное меню."""
    for chat_id in ALLOWED_IDS:
        key = f"menu_button:{chat_id}"
        if get_setting_text(key):
            continue
        try:
            await bot.send_message(chat_id, f"🆕 Бот обновлён до v{VERSION}.\n\n{MENU_BUTTON_TEXT}",
                                   reply_markup=REPLY_KB)
            await bot.send_message(chat_id, home_text(), reply_markup=main_menu())
            set_setting(key, VERSION)
        except Exception:
            logging.exception("Не получилось показать кнопку «Меню» в чате %s", chat_id)


@router.callback_query(F.data == "home")
async def cb_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, home_text(), main_menu(), True)
    await cb.answer()


@router.callback_query(F.data == "parts")
async def cb_parts(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show(cb.message, PARTS_TEXT, parts_menu(), True)
    await cb.answer()


@router.callback_query(F.data == "icons")
async def cb_icons(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_icons(cb.message, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("icset:"))
async def cb_icon_set(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[1]
    if key not in ICON_KEYS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.set_state(IconForm.waiting)
    await state.update_data(icon_key=key, prompt_id=cb.message.message_id)
    default = CATEGORIES[key]["icon"] if key in CATEGORIES else GROUPS[key]["icon"]
    await show(
        cb.message,
        f"🎨 <b>{esc(icon_title(key))}</b>\nСейчас: {ic(key)}\n\n"
        "Пришли одним сообщением один эмодзи для этой категории.",
        kb([[btn(f"↩️ Стандартная ({default})", f"icdef:{key}")], [btn("⬅️ Назад", "icons")]]),
        True,
    )
    await cb.answer()


@router.callback_query(F.data.startswith("icdef:"))
async def cb_icon_default(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":")[1]
    if key not in ICON_KEYS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    await state.clear()
    set_icon(key, None, None)
    await cb.answer("Вернул стандартную")
    await show_icons(cb.message, edit=True)


@router.message(IconForm.waiting, F.text, ~F.text.startswith("/"))
async def on_icon(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    custom = next((e for e in (message.entities or []) if e.type == "custom_emoji"), None)
    if custom is not None:
        emoji, custom_id = custom.extract_from(message.text), custom.custom_emoji_id
    else:
        emoji, custom_id = message.text.strip(), None
        if not emoji or len(emoji) > 8 or any(ch.isalnum() for ch in emoji):
            await message.answer("Пришли только эмодзи, без букв и цифр 🙂")
            return
    set_icon(data["icon_key"], emoji, custom_id)
    await remove_keyboard(bot, message.chat.id, data.get("prompt_id"))
    await state.clear()
    await show_icons(message, edit=False)


@router.callback_query(F.data.startswith("grp:"))
async def cb_group(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    group_key = cb.data.split(":")[1]
    if group_key not in GROUPS:
        await cb.answer("Кнопка устарела", show_alert=True)
        return
    group = GROUPS[group_key]
    await show(cb.message, f"{ic(group_key)} <b>{group['title']}</b>\n\nВыбери тип:",
               group_menu(group_key), True)
    await cb.answer()

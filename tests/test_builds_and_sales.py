"""Проверка логики 0.7 без Telegram: сборка и совместимость, продажа, отделение, даты поступления."""
import asyncio

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from tests.helpers import m

LOG = []


class Msg:
    message_id = 1

    class chat:
        id = 1

    async def edit_text(self, text, reply_markup=None):
        LOG.append(("edit", text, reply_markup))

    async def answer(self, text, reply_markup=None):
        LOG.append(("send", text, reply_markup))
        return self


class CB:
    def __init__(self, data):
        self.data = data
        self.message = Msg()
        self.alert = None

    async def answer(self, text=None, show_alert=False):
        self.alert = text


class TMsg(Msg):
    def __init__(self, text):
        self.text = text


class FakeBot:
    async def edit_message_reply_markup(self, **kw):
        pass


def buttons():
    markup = LOG[-1][2]
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def last_text():
    return LOG[-1][1]


async def press(handler, data, state=None):
    cb = CB(data)
    if state is None:
        await handler(cb)
    else:
        await handler(cb, state)
    return cb


async def run():
    m.init_db()
    with m.closing(m.db()) as c:
        st = [r[0] for r in c.execute("select status from builds")]
    assert "ready" not in st and "draft" not in st, f"статусы сборок после миграции: {st}"
    assert m.get_part(17)["data"]["count"] == 1, "у платы появилось количество 1"
    assert m.get_part(17)["added_at"] is None, "у старой детали дата поступления пустая"

    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))

    # плата DDR4 для проверки фильтра
    ddr4 = m.add_part("mb", {"name": "Test B450", "socket": "AM4", "ram_slots": 2, "ram_type": "DDR4",
                            "m2": 1, "count": 1, "price": 80})
    assert m.get_part(ddr4)["added_at"] == m.now_dt().date().isoformat(), "новой детали ставится сегодняшняя дата"

    # --- Лего: сборка с памяти
    await press(m.cb_build_new, "bnew", state)
    assert "bpick:0:ram" in buttons() and "bpick:0:psu" in buttons(), "новая сборка: выбор любой категории"
    await press(m.cb_build_pick, "bpick:0:ram", state)
    assert "bsel:0:19" in buttons(), "в списке памяти есть RAM DDR3 ×2"
    builds_before = len(m.list_builds())
    await press(m.cb_build_select, "bsel:0:19")
    assert any(b.startswith("bqty:0:19:") for b in buttons()), "спрашивает, сколько планок взять"
    assert len(m.list_builds()) == builds_before, "сборка ещё не создана, пока не выбрано количество"
    cb = await press(m.cb_build_quantity, "bqty:0:19:2")
    assert cb.alert == "Сборка создана", "сборка создана с памяти"
    bid = max(b["id"] for b in m.list_builds())
    await press(m.cb_build_pick, f"bpick:{bid}:mb", state)
    assert f"bsel:{bid}:{ddr4}" not in buttons() and f"bsel:{bid}:17" in buttons(), (
        "платы: DDR4 скрыта, Z77 (DDR3) видна")
    assert "скрыты: 1" in last_text(), "бот пишет, сколько скрыто"
    cb = await press(m.cb_build_select, f"bsel:{bid}:{ddr4}")
    assert cb.alert and "Не подходит" in cb.alert, "старая кнопка с DDR4-платой не срабатывает"
    # процессор до платы: показываются все
    await press(m.cb_build_pick, f"bpick:{bid}:cpu", state)
    assert f"bsel:{bid}:18" in buttons(), "процессор без платы: любые"
    await press(m.cb_build_select, f"bsel:{bid}:18")  # i7-3770 LGA1155
    await press(m.cb_build_pick, f"bpick:{bid}:mb", state)
    assert f"bsel:{bid}:17" in buttons(), "после процессора LGA1155 видна Z77 (LGA1155)"
    await press(m.cb_build_select, f"bsel:{bid}:17")
    names = [p["cat"] for p in m.build_parts(bid)]
    assert sorted(names) == ["cpu", "mb", "ram"], f"в сборке плата, процессор, память: {names}"
    # корпус, кулер, блок питания добавляются к чему угодно
    psu = m.add_part("psu", {"name": "Chieftec 500", "power": 500, "count": 1, "price": 40})
    await press(m.cb_build_select, f"bsel:{bid}:{psu}")
    assert any(p["id"] == psu for p in m.build_parts(bid)), "блок питания добавлен в сборку"
    assert "bsell:" + str(bid) in buttons(), "продать сборку можно без видеокарты и корпуса"
    assert not any(b.startswith("bready") for b in buttons()), "кнопки «Сборка готова» нет"

    # --- M.2: плата с 0 слотами не принимает NVMe
    b2 = m.create_build()
    mb0 = m.add_part("mb", {"name": "NoM2", "socket": "AM4", "ram_slots": 2, "ram_type": "DDR4",
                           "m2": 0, "count": 1, "price": 10})
    nv = m.add_part("ssd", {"name": "NV", "size": 256, "interface": "NVMe", "count": 1, "price": 30})
    await press(m.cb_build_select, f"bsel:{b2}:{mb0}")
    cb = await press(m.cb_build_select, f"bsel:{b2}:{nv}")
    assert cb.alert and "M.2" in cb.alert, f"NVMe в плату без M.2 не ставится: {cb.alert}"

    # --- частичная продажа: SSD 240 ×2 за 180
    await press(m.cb_sell_part, "sell:11", state)
    assert "sellq:11:2" in buttons(), "спрашивает, сколько штук продать"
    await press(m.cb_sell_quantity, "sellq:11:1", state)
    assert "Себестоимость: 90" in last_text(), "себестоимость 1 шт. = 90"
    await m.on_sale_price(TMsg("50"), state, FakeBot())
    assert "Продажа в минус" in last_text() and "Убыток: <b>40" in last_text(), "предупреждение об убытке 40"
    assert m.get_part(11)["data"]["count"] == 2, "до подтверждения ничего не продано"
    await press(m.cb_sale_confirm, "saleok", state)
    rest = m.get_part(11)
    assert rest["data"]["count"] == 1 and rest["data"]["price"] == 90 and rest["sold_price"] is None, (
        f"остаток 1 шт. по 90: {rest['data']}")
    sold = [p for p in m.list_sold_parts() if p["data"].get("name") == "ssd 240"]
    assert len(sold) == 1 and sold[0]["sold_price"] == 50 and sold[0]["data"]["price"] == 90, (
        "в истории: 1 шт., себестоимость 90, продано за 50")
    # отмена продажи сливает обратно
    await press(m.cb_unsell_part, f"unsell:{sold[0]['id']}")
    back = m.get_part(11)
    assert back["data"]["count"] == 2 and back["data"]["price"] == 180, "отмена продажи: снова ×2 за 180"

    # продажа без убытка проходит сразу
    await press(m.cb_sell_part, "sell:11", state)
    await press(m.cb_sell_quantity, "sellq:11:2", state)
    await m.on_sale_price(TMsg("200"), state, FakeBot())
    assert m.get_part(11)["sold_price"] == 200, "продажа всех 2 шт. за 200 без предупреждения"

    # --- отделить
    r = m.add_part("ram", {"name": "Split", "ram_type": "DDR4", "count": 4, "size": 8, "freq": 3200,
                          "kind": "Пользовательская", "price": 100})
    await press(m.cb_split, f"split:{r}", state)
    assert f"splitq:{r}:3" in buttons() and f"splitq:{r}:4" not in buttons(), "отделить можно 1..3 из 4"
    await press(m.cb_split_quantity, f"splitq:{r}:1")
    assert m.get_part(r)["data"]["count"] == 3 and m.get_part(r)["data"]["price"] == 75, "осталось 3 шт. за 75"

    # --- кулер: всё пропускаем, кроме типа
    await press(m.cb_add, "add:cooler", state)
    await press(m.cb_skip, "skip:name", state)
    await press(m.cb_option, "opt:ctype:0", state)          # Башенный
    await press(m.cb_skip, "skip:heatpipes", state)
    await press(m.cb_option, "opt:lighting:0", state)       # Есть
    assert "Тип подсветки" in last_text(), "после «Подсветка: есть» спрашивает тип подсветки"
    await press(m.cb_option, "opt:light_type:0", state)
    await press(m.cb_skip, "skip:count", state)
    await press(m.cb_skip, "skip:price", state)
    await press(m.cb_skip, "skip:notes", state)
    cooler = m.list_parts("cooler")[-1]
    assert (cooler["data"].get("name") == "Башенный кулер" and cooler["data"].get("count") == 1
          and cooler["data"].get("light_type") == "Регулируемая"), f"кулер сохранён: {cooler['data']}"

    await press(m.cb_add, "add:cooler", state)
    await press(m.cb_skip, "skip:name", state)
    assert "opt:ctype:other" not in buttons() and "skip:ctype" not in buttons(), "тип кулера пропустить нельзя"
    await press(m.cb_option, "opt:ctype:1", state)          # Боксовый
    await press(m.cb_skip, "skip:heatpipes", state)
    await press(m.cb_option, "opt:lighting:1", state)       # Нет
    assert "Количество" in last_text(), "без подсветки тип подсветки не спрашивается"
    await state.clear()

    # --- блок питания: 12V в амперах / пропуск
    await press(m.cb_add, "add:psu", state)
    await m.on_text(TMsg("Test PSU"), state, FakeBot())
    await press(m.cb_option, "opt:power:4", state)          # 500
    await press(m.cb_skip, "skip:cert", state)              # с 0.8: сертификат 80+
    await press(m.cb_option, "opt:v12_unit:1", state)       # амперы
    assert "Линия 12V" in last_text() and "А" in last_text(), "спрашивает 12V в амперах"
    await m.on_text(TMsg("40"), state, FakeBot())
    await press(m.cb_option, "opt:count:0", state)
    await m.on_text(TMsg("35"), state, FakeBot())
    await press(m.cb_skip, "skip:notes", state)
    p = [x for x in m.list_parts("psu") if x["data"]["name"] == "Test PSU"][0]
    assert p["data"].get("v12") == 40 and "Линия 12V: 40 А" in m.render_card(p), "карточка: Линия 12V: 40 А"
    assert "как указать" not in m.render_card(p), "служебное поле единиц в карточке не показывается"

    await press(m.cb_add, "add:psu", state)
    await m.on_text(TMsg("PSU2"), state, FakeBot())
    await press(m.cb_option, "opt:power:4", state)
    await press(m.cb_skip, "skip:cert", state)              # с 0.8: сертификат 80+
    await press(m.cb_skip, "skip:v12_unit", state)
    assert "Количество" in last_text(), "12V пропущена: сразу к количеству"
    await state.clear()

    # --- дата поступления
    await press(m.cb_added_date, "adate:20", state)
    await m.on_added_date(TMsg("25.11.2026"), state, FakeBot())
    assert m.get_part(20)["added_at"] == "2026-11-25", "дата поступления 25.11.2026 сохранена"
    assert "Поступила: 25.11.2026" in m.render_card(m.get_part(20)), "карточка показывает дату"
    assert m.parse_day("31.02.2026") is None, "кривая дата не принимается"

    # --- меню
    rows = [b.callback_data for row in m.main_menu().inline_keyboard for b in row]
    assert rows == ["cap", "rm:list:0", "parts", "builds", "k:list:0", "sl:list:0", "hist", "bk"], (
        f"главное меню: {rows}")
    assert m.EXPENSE_PRESETS == ["Провода"], "кулера и блока питания нет в прочих расходах"


def test_builds_and_sales():
    asyncio.run(run())

"""Проверка 0.8 без Telegram: закреплённая копия, кнопка «Меню», галочки, сертификат 80+."""
import asyncio

from aiogram.exceptions import TelegramBadRequest

from tests.helpers import m, make_base, new_state

LOG = []


class Msg:
    message_id = 1

    class chat:
        id = 1

    class from_user:
        id = 1

    def __init__(self, text=None):
        self.text = text

    async def edit_text(self, text, reply_markup=None):
        LOG.append(("edit", text, reply_markup))

    async def answer(self, text, reply_markup=None):
        LOG.append(("send", text, reply_markup))
        return self


class CB:
    def __init__(self, data):
        self.data, self.message, self.alert, self.show_alert = data, Msg(), None, False

    async def answer(self, text=None, show_alert=False):
        self.alert, self.show_alert = text, show_alert


class Sent:
    def __init__(self, message_id):
        self.message_id = message_id


class Chat:
    def __init__(self, pinned_id):
        self.pinned_message = Sent(pinned_id) if pinned_id else None


def bad(text):
    return TelegramBadRequest(method=None, message=text)


class FakeBot:
    def __init__(self):
        self.calls, self.next_id, self.pinned = [], 100, {}
        self.deleted_msgs, self.fail_chats = set(), set()

    def names(self):
        return [c[0] for c in self.calls]

    async def send_document(self, chat_id, file, caption=None, disable_notification=None):
        if chat_id in self.fail_chats:
            raise bad("chat not found")
        self.next_id += 2  # +1 — строка «бот закрепил сообщение»
        self.calls.append(("send_document", chat_id, self.next_id, caption, disable_notification))
        return Sent(self.next_id)

    async def edit_message_media(self, chat_id, message_id, media):
        if chat_id in self.fail_chats:
            raise bad("chat not found")
        if (chat_id, message_id) in self.deleted_msgs:
            raise bad("message to edit not found")
        self.calls.append(("edit_media", chat_id, message_id, media.caption))

    async def get_chat(self, chat_id):
        return Chat(self.pinned.get(chat_id))

    async def pin_chat_message(self, chat_id, message_id, disable_notification=None):
        self.pinned[chat_id] = message_id
        self.calls.append(("pin", chat_id, message_id, disable_notification))

    async def delete_message(self, chat_id, message_id):
        self.calls.append(("delete", chat_id, message_id))

    async def send_message(self, chat_id, text, reply_markup=None):
        self.calls.append(("send_message", chat_id, text, reply_markup))

    async def edit_message_reply_markup(self, **kw):
        pass


def buttons():
    markup = LOG[-1][2]
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def button_texts():
    markup = LOG[-1][2]
    return [b.text for row in markup.inline_keyboard for b in row] if markup else []


def last_text():
    return LOG[-1][1]


async def run():
    m.init_db()

    # ---------- 1. Закреплённая копия ----------
    bot = FakeBot()
    await m.update_pinned_backup(bot, 1)
    assert bot.names() == ["send_document", "pin", "delete"], (
        f"первая копия: файл, закрепить, убрать строку о закреплении {bot.names()}")
    first = bot.calls[0][2]
    assert bot.calls[0][4] is True and bot.calls[1][3] is True, "файл и закрепление — без звука"
    assert bot.calls[2][2] == first + 1, "удаляется именно строка «бот закрепил» (следующее сообщение)"
    assert m.get_setting_text("backup_msg:1") == str(first), "id закреплённого сообщения сохранён"
    assert "База на" in bot.calls[0][3] and "/restore" in bot.calls[0][3], "в подписи дата и как восстановить"

    bot.calls.clear()
    await m.update_pinned_backup(bot, 1)
    assert bot.names() == ["edit_media"] and bot.calls[0][2] == first, (
        f"вторая копия: только замена файла {bot.names()}")

    bot.calls.clear()
    bot.pinned[1] = 555  # пользователь открепил (закреплено другое)
    await m.update_pinned_backup(bot, 1)
    assert bot.names() == ["edit_media", "pin"] and bot.calls[1][2] == first, (
        f"открепили — закрепляем то же сообщение снова {bot.names()}")

    bot.calls.clear()
    bot.deleted_msgs.add((1, first))  # сообщение удалили
    await m.update_pinned_backup(bot, 1)
    assert bot.names() == ["send_document", "pin", "delete"], (
        f"удалили — новое сообщение и закрепление {bot.names()}")
    second = bot.calls[0][2]
    assert m.get_setting_text("backup_msg:1") == str(second) and second != first, "сохранён id нового сообщения"

    # у каждого пользователя своя копия
    bot.calls.clear()
    await m.update_pinned_backup(bot, 2)
    assert m.get_setting_text("backup_msg:2") == str(bot.calls[0][2]), (
        "у второго пользователя своя закреплённая копия")
    assert m.get_setting_text("backup_msg:1") == str(second), "копия первого не задета"

    # ---------- 2. Ежедневная копия ----------
    bot.calls.clear()
    await m.daily_backup_once(bot)
    assert bot.names() == ["edit_media", "edit_media"], f"ежедневная: у обоих тихая замена файла {bot.names()}"
    assert {c[1] for c in bot.calls} == {1, 2}, "ежедневная копия у обоих пользователей"

    bot.calls.clear()
    bot.fail_chats.add(2)
    await m.daily_backup_once(bot)
    assert bot.names() == ["edit_media", "send_message"] and bot.calls[1][1] == 2, (
        f"ошибка у второго — ему обычное сообщение, первому тихо {bot.names()}")
    bot.fail_chats.clear()

    # ---------- 3. Кнопка и /backup ----------
    bot.calls.clear()
    cb = CB("bksend")
    await m.cb_backup_send(cb, bot)
    assert bot.names() == ["edit_media"] and "обновлена" in (cb.alert or ""), (
        f"кнопка «Обновить копию»: без сообщений, всплывашка «{cb.alert}»")

    bot.calls.clear()
    bot.fail_chats.add(1)
    cb = CB("bksend")
    await m.cb_backup_send(cb, bot)
    assert cb.show_alert and "Не получилось" in cb.alert, "кнопка при ошибке — окно с ошибкой"
    bot.fail_chats.clear()

    LOG.clear()
    st = new_state()
    await m.cmd_backup(Msg("/backup"), st, bot)
    assert len(LOG) == 1 and "обновлена" in last_text() and m.home_text() in last_text(), (
        "/backup: одно сообщение «обновлена» + меню")
    assert "parts" in buttons(), "/backup: под ним главное меню"

    LOG.clear()
    await m.cb_backup_menu(CB("bk"), st)
    assert "закреплённом" in last_text() and "bksend" in buttons(), (
        "экран «Резервная копия» рассказывает о закреплённом сообщении")

    # ---------- 4. Меню ----------
    LOG.clear()
    await m.cmd_start(Msg("/start"), st)
    assert len(LOG) == 2 and LOG[0][2] is m.REPLY_KB and LOG[1][1] == m.home_text(), (
        "/start: кнопка «Меню» внизу + главное меню")
    assert m.REPLY_KB.is_persistent and m.REPLY_KB.keyboard[0][0].text == "📋 Меню", (
        "внизу одна постоянная кнопка «📋 Меню»")

    await st.set_state(m.Form.waiting)
    await st.update_data(cat="fan", idx=0, values={}, single=False, part_id=None, other=False, prompt_id=1)
    LOG.clear()
    await m.cmd_menu(Msg("📋 Меню"), st, bot)
    assert await st.get_state() is None and last_text() == m.home_text(), (
        "«📋 Меню» посреди добавления: диалог сброшен, меню открыто")

    names = [c.command for c in m.BOT_COMMANDS]
    assert set(names) == {"start", "menu", "backup", "test", "capital", "clients", "plans", "sellers"}, (
        f"команды Telegram: {names}")

    bot.calls.clear()
    await m.announce_update(bot)
    assert [c[0] for c in bot.calls] == ["send_message"] * 4, (
        f"после обновления каждому: кнопка + меню {bot.names()}")
    assert bot.calls[0][3] is m.REPLY_KB, "в первом сообщении постоянная кнопка"
    bot.calls.clear()
    await m.announce_update(bot)
    assert bot.calls == [], "при перезапуске второй раз не присылается"

    # ---------- 5. Вентилятор: подключение галочками ----------
    st = new_state()
    LOG.clear()
    await m.cb_add(CB("add:fan"), st)
    await m.on_text(Msg("Arctic P12"), st, bot)
    await m.cb_option(CB("opt:size:5"), st)  # 120 мм
    assert "Отметь всё подходящее" in last_text() and "mdone:connector" in buttons(), (
        "после размера — выбор подключения галочками")
    assert "skip:connector" in buttons(), "подключение можно пропустить"
    await m.cb_multi_toggle(CB("mopt:connector:2"), st)  # Molex
    assert "✅ Molex" in button_texts() and "Выбрано: <b>Molex</b>" in last_text(), "галочка у Molex"
    await m.cb_multi_toggle(CB("mopt:connector:0"), st)  # 3-pin
    assert "3-pin + Molex" in last_text(), "выбрано два разъёма"
    await m.cb_multi_toggle(CB("mopt:connector:2"), st)
    await m.cb_multi_toggle(CB("mopt:connector:2"), st)  # снять и снова поставить
    await m.cb_option(CB("opt:connector:other"), st)
    assert "свой вариант" in last_text(), "«Другое» спрашивает свой вариант"
    await m.on_text(Msg("USB"), st, bot)
    assert "✅ USB" in button_texts() and "3-pin + Molex + USB" in last_text(), "свой вариант добавлен галочкой"
    await m.cb_multi_toggle(CB("mopt:connector:5"), st)  # снять USB
    assert "USB" not in " ".join(button_texts()), "свой вариант можно снять"
    await m.cb_multi_done(CB("mdone:connector"), st)
    assert "Количество" in last_text(), "после «Готово» следующий вопрос — количество"
    await m.cb_option(CB("opt:count:1"), st)  # 2 шт
    await m.on_text(Msg("10"), st, bot)
    await m.cb_skip(CB("skip:notes"), st)
    fans = m.list_parts("fan")
    fan = [p for p in fans if p["data"].get("name") == "Arctic P12"][0]
    assert fan["data"].get("connector") == ["3-pin", "Molex"], f"в базе: {fan['data'].get('connector')}"
    assert "Подключение: 3-pin + Molex" in m.render_card(fan), "в карточке «3-pin + Molex»"

    # пропуск
    st = new_state()
    await m.cb_add(CB("add:fan"), st)
    await m.on_text(Msg("Noname"), st, bot)
    await m.cb_option(CB("opt:size:5"), st)
    await m.cb_skip(CB("skip:connector"), st)
    assert "Количество" in last_text(), "пропуск подключения"
    await m.cb_option(CB("opt:count:0"), st)
    await m.on_text(Msg("3"), st, bot)
    await m.cb_skip(CB("skip:notes"), st)
    noname = [p for p in m.list_parts("fan") if p["data"].get("name") == "Noname"][0]
    assert "connector" not in noname["data"] and "Подключение: —" in m.render_card(noname), (
        "без подключения — в карточке «—»")

    # «Готово» без галочек у необязательного поля = пропуск
    st = new_state()
    await m.cb_add(CB("add:fan"), st)
    await m.on_text(Msg("Empty"), st, bot)
    await m.cb_option(CB("opt:size:5"), st)
    await m.cb_multi_done(CB("mdone:connector"), st)
    assert "Количество" in last_text(), "«Готово» без галочек — как пропуск"
    await m.cb_cancel(CB("cancel"), st)

    # изменение: галочки уже стоят
    idx = [f["key"] for f in m.CATEGORIES["fan"]["fields"]].index("connector")
    st = new_state()
    await m.cb_edit_field(CB(f"ef:{fan['id']}:{idx}"), st)
    assert "✅ 3-pin" in button_texts() and "✅ Molex" in button_texts(), "при изменении текущие разъёмы отмечены"
    assert "skip:connector" in buttons() and "Очистить" in " ".join(button_texts()), "при изменении есть «Очистить»"
    await m.cb_multi_toggle(CB("mopt:connector:0"), st)  # снять 3-pin
    await m.cb_multi_done(CB("mdone:connector"), st)
    assert m.get_part(fan["id"])["data"]["connector"] == ["Molex"], "изменение сохранено"
    assert "Подключение: Molex" in last_text(), "после изменения показана карточка"

    # старая кнопка
    # (без состояния Form.waiting aiogram эту кнопку сюда не передаст; проверяем защиту по prompt_id)
    st = new_state()
    await m.cb_edit_field(CB(f"ef:{fan['id']}:{idx}"), st)
    await st.update_data(prompt_id=999)
    cb = CB("mopt:connector:0")
    await m.cb_multi_toggle(cb, st)
    assert cb.alert == "Эта кнопка устарела", "кнопка из старого сообщения не срабатывает"
    await st.clear()

    # отделение и одинаковость с набором разъёмов
    m.split_part(fan["id"], 1)
    same = [p for p in m.list_parts("fan") if p["data"].get("name") == "Arctic P12"]
    assert len(same) == 2 and all(p["data"]["connector"] == ["Molex"] for p in same), (
        "при отделении подключение копируется")

    # ---------- 6. Блок питания: сертификат ----------
    psu_fields = [f["key"] for f in m.CATEGORIES["psu"]["fields"]]
    assert psu_fields.index("cert") == psu_fields.index("power") + 1, "сертификат спрашивается сразу после мощности"
    st = new_state()
    await m.cb_add(CB("add:psu"), st)
    await m.on_text(Msg("Chieftec"), st, bot)
    await m.cb_option(CB("opt:power:4"), st)  # 500
    assert "Сертификат" in last_text() and "skip:cert" in buttons(), "вопрос о сертификате с кнопкой «Пропустить»"
    assert "opt:cert:other" not in buttons(), "у сертификата нет «Другое»"
    assert any("80+ Gold" in t for t in button_texts()), "есть вариант 80+ Gold"
    await m.cb_option(CB("opt:cert:4"), st)  # Gold
    await m.cb_skip(CB("skip:v12_unit"), st)
    await m.cb_option(CB("opt:count:0"), st)
    await m.on_text(Msg("60"), st, bot)
    await m.cb_skip(CB("skip:notes"), st)
    psu = [p for p in m.list_parts("psu") if p["data"].get("name") == "Chieftec"][0]
    assert psu["data"].get("cert") == "80+ Gold", "сертификат сохранён"
    assert "Сертификат: 80+ Gold" in m.render_card(psu), "в карточке «Сертификат: 80+ Gold»"
    assert "80+ Gold" in m.part_label(psu), f"в списке: {m.part_label(psu)}"

    st = new_state()
    await m.cb_add(CB("add:psu"), st)
    await m.on_text(Msg("NoCert"), st, bot)
    await m.cb_option(CB("opt:power:4"), st)
    await m.cb_skip(CB("skip:cert"), st)
    assert "Линия 12V" in last_text(), "пропуск сертификата -> следующий вопрос"
    await m.cb_skip(CB("skip:v12_unit"), st)
    await m.cb_option(CB("opt:count:0"), st)
    await m.on_text(Msg("20"), st, bot)
    await m.cb_skip(CB("skip:notes"), st)
    nc = [p for p in m.list_parts("psu") if p["data"].get("name") == "NoCert"][0]
    assert "cert" not in nc["data"] and "Сертификат: —" in m.render_card(nc), "без сертификата — «—»"
    m.update_part(nc["id"], dict(nc["data"], cert="Без сертификата"))
    assert "Без сертификата" not in m.part_label(m.get_part(nc["id"])), "«Без сертификата» в списке не пишется"

    # ---------- 7. /restore сохраняет отметки чатов ----------
    marks_before = m.get_setting_text("backup_msg:1"), m.get_setting_text("menu_button:1")

    class Doc:
        file_size = 1000

    class RBot(FakeBot):
        async def download(self, document, destination):
            make_base(destination)  # база без отметок

    rmsg = Msg()
    rmsg.document, rmsg.caption = Doc(), "/restore"
    LOG.clear()
    await m.on_restore(rmsg, new_state(), RBot())
    assert "восстановлена" in LOG[0][1], "база восстановлена"
    assert (m.get_setting_text("backup_msg:1"), m.get_setting_text("menu_button:1")) == marks_before, (
        "после /restore закреплённая копия и кнопка «Меню» не «забыты»")
    assert not [p for p in m.list_parts("fan") if p["data"].get("name") == "Arctic P12"], (
        "данные склада — из восстановленной копии")


def test_pinned_copy_and_menu():
    m.ALLOWED_IDS[:] = [1, 2]
    m.OWNER_ID = 1
    asyncio.run(run())

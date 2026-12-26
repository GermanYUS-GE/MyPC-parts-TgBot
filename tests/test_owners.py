"""Несколько человек в OWNER_ID: кого бот пускает и кто может /restore."""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers import A, B, OUT, m, make_base, new_state, press, say

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("value, answer", [
    ("111", "[111] 111"),
    ("111,222", "[111, 222] 111"),
    (" 111 , 222 ", "[111, 222] 111"),
    ("111,abc", "только цифры"),
])
def test_owner_id_format(value, answer):
    code = "from bot.config import ALLOWED_IDS, OWNER_ID; print(ALLOWED_IDS, OWNER_ID)"
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", env=dict(os.environ, OWNER_ID=value))
    assert answer in r.stdout + r.stderr


def test_strangers_are_ignored():
    async def run():
        m.init_db()
        for uid, allowed in [(A, True), (B, True), (333, False)]:
            await say(uid, "/menu")
            assert bool(OUT) == allowed, f"сообщение от {uid}"
            await press(uid, "home")
            assert bool(OUT) == allowed, f"кнопка от {uid}"
    asyncio.run(run())


class Msg:
    message_id = 1
    caption = "/restore"

    class chat:
        id = 1

    class document:
        file_size = 1000

    def __init__(self, uid):
        self.from_user, self.out = type("User", (), {"id": uid}), []

    async def answer(self, text, reply_markup=None):
        self.out.append(text)


class FakeBot:
    async def download(self, document, destination):
        make_base(destination)


def test_only_owner_restores():
    async def run():
        m.init_db()
        second, owner = Msg(B), Msg(A)
        await m.on_restore(second, new_state(), FakeBot())
        assert "только владелец" in second.out[0]
        await m.on_restore(owner, new_state(), FakeBot())
        assert "База восстановлена" in owner.out[0]
    asyncio.run(run())

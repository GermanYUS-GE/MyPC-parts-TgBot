"""Telegram-бот: склад компьютерных комплектующих. Файл запуска, весь код — в папке bot.

Список изменений по версиям: CHANGELOG.md

Запуск:
    1. Один раз впиши BOT_TOKEN и OWNER_ID в файл .env рядом с main.py.
    2. python main.py
Переменные, заданные через set BOT_TOKEN=..., важнее файла .env.
"""
import asyncio

from bot.app import main

if __name__ == "__main__":
    asyncio.run(main())

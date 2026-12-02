import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (BotCommand, BotCommandScopeAllChatAdministrators, BotCommandScopeAllGroupChats,
                           BotCommandScopeAllPrivateChats)

from .config import load_config
from .db import Database
from .handlers import routers

COMMANDS = [
    BotCommand(command="card", description="Карточка игрока"),
    BotCommand(command="top", description="Рейтинг по КВ"),
    BotCommand(command="help", description="Все команды"),
]

ADMIN_COMMANDS = [BotCommand(command="menu", description="Админ-панель (в личке с ботом)")] + COMMANDS + [
    BotCommand(command="kv", description="Записать очки КВ: Ник 1234"),
    BotCommand(command="kv_status", description="Кто записан в текущей КВ"),
    BotCommand(command="kv_end", description="Завершить КВ"),
    BotCommand(command="add", description="Добавить игрока: Ник | Имя | @username"),
    BotCommand(command="screen", description="Скрин профиля: фото с подписью /screen Ник"),
    BotCommand(command="players", description="Список состава"),
]


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    db = Database(cfg.db_path)

    bot = Bot(
        token=cfg.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    dp = Dispatcher(db=db, cfg=cfg)
    dp.include_routers(*routers)

    await bot.set_my_commands(COMMANDS, scope=BotCommandScopeAllGroupChats())
    await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeAllChatAdministrators())

    logging.info("Бот запущен")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats

from .config import load_config
from .db import Database
from .handlers import routers

COMMANDS = [
    BotCommand(command="reg", description="Привязать Telegram к нику в игре"),
    BotCommand(command="me", description="Моя карточка"),
    BotCommand(command="profile", description="Карточка игрока"),
    BotCommand(command="top", description="Рейтинг по клановым войнам"),
    BotCommand(command="refresh", description="Обновить мою аватарку и имя"),
    BotCommand(command="help", description="Все команды"),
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

    for scope in (BotCommandScopeAllPrivateChats(), BotCommandScopeAllGroupChats()):
        await bot.set_my_commands(COMMANDS, scope=scope)

    logging.info("Бот запущен")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())

"""Фоновое отслеживание: если игрок сменил имя или @username — обновляем карточку."""
from aiogram import Bot, Router
from aiogram.types import Message

from ..cards import publish_card
from ..config import Config
from ..db import Database
from .common import full_name

router = Router(name="tracker")


@router.message()
async def track_names(message: Message, bot: Bot, db: Database, cfg: Config):
    u = message.from_user
    if not u or u.is_bot or message.chat.id != db.group_id:
        return
    player = db.find_by_tg(u.id)
    if not player:
        return
    name = full_name(u)
    if player.tg_name != name or player.tg_username != u.username:
        db.update_tg_info(player.id, name, u.username)
        await publish_card(bot, db, cfg, player.id)

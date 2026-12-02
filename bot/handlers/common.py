import re

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message, User

from ..config import Config
from ..db import Database, Player

ADMIN_STATUSES = {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}
LEFT_STATUSES = {ChatMemberStatus.LEFT, ChatMemberStatus.KICKED}

# «Ник 1234», «Ник - 1234», «Ник: 1234» → (ник, очки). Число — последнее в строке.
LINE_RE = re.compile(r"^(?P<nick>.+?)(?:\s*[:=—–-]\s*|\s+)(?P<pts>\d+)$")


async def is_admin(bot: Bot, db: Database, cfg: Config, user_id: int) -> bool:
    if user_id in cfg.admin_ids:
        return True
    if not db.group_id:
        return False
    try:
        member = await bot.get_chat_member(db.group_id, user_id)
    except TelegramBadRequest:
        return False
    return member.status in ADMIN_STATUSES


async def is_group_member(bot: Bot, db: Database, user_id: int) -> bool:
    if not db.group_id:
        return False
    try:
        member = await bot.get_chat_member(db.group_id, user_id)
    except TelegramBadRequest:
        return False
    return member.status not in LEFT_STATUSES


def replied_user(message: Message) -> User | None:
    """Пользователь, на чьё сообщение ответили. В темах форума Telegram подставляет
    служебное «тема создана» как reply — его игнорируем."""
    r = message.reply_to_message
    if not r or r.forum_topic_created or not r.from_user or r.from_user.is_bot:
        return None
    return r.from_user


def full_name(u: User) -> str:
    return u.full_name or (u.username or str(u.id))


def parse_points_line(line: str) -> tuple[str, int] | None:
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    nick = m.group("nick").strip(" :=-—–")
    if not nick:
        return None
    return nick, int(m.group("pts"))


def resolve_player(db: Database, message: Message, arg: str | None) -> Player | None:
    """Игрок по ответу на сообщение, @username или нику; без аргумента — автор сообщения."""
    arg = (arg or "").strip()
    if arg:
        if arg.startswith("@"):
            return db.find_by_username(arg)
        return db.find_by_nick(arg)
    target = replied_user(message) or message.from_user
    return db.find_by_tg(target.id) if target else None

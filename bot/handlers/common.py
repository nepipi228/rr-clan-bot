import re
from dataclasses import dataclass

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message, User

from ..config import Config
from ..db import Database, Player

ADMIN_STATUSES = {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}

# «Ник 1234», «Ник - 1234», «Ник: 1234» → (ник, очки). Число — последнее в строке.
LINE_RE = re.compile(r"^(?P<nick>.+?)(?:\s*[:=—–-]\s*|\s+)(?P<pts>\d+)$")
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


def is_owner(cfg: Config, user_id: int) -> bool:
    """Главные админы — из ADMIN_IDS в .env. Только они назначают помощников."""
    return user_id in cfg.admin_ids


async def is_admin(bot: Bot, db: Database, cfg: Config, user_id: int) -> bool:
    if user_id in cfg.admin_ids or db.is_bot_admin(user_id):
        return True
    if not db.group_id:
        return False
    try:
        member = await bot.get_chat_member(db.group_id, user_id)
    except TelegramBadRequest:
        return False
    return member.status in ADMIN_STATUSES


def full_name(u: User) -> str:
    return u.full_name or u.username or str(u.id)


def clean_nick(text: str) -> str:
    return " ".join(text.split())


def normalize_username(text: str) -> str | None:
    """'@pashka', 'pashka', 't.me/pashka', 'https://t.me/pashka' → 'pashka'. None, если не похоже на username."""
    u = text.strip()
    for prefix in ("https://", "http://"):
        u = u.removeprefix(prefix)
    for prefix in ("t.me/", "telegram.me/", "@"):
        u = u.removeprefix(prefix)
    return u if USERNAME_RE.match(u) else None


def looks_like_username(part: str) -> bool:
    p = part.strip()
    return p.startswith("@") or "t.me/" in p


@dataclass
class AddLine:
    nick: str
    name: str | None = None
    username: str | None = None
    error: str | None = None


def parse_add_line(line: str) -> AddLine:
    """«Ник | Имя | @username» — имя и username необязательны, порядок после ника любой."""
    parts = [p.strip() for p in line.split("|")]
    nick = clean_nick(parts[0].strip(" •\t"))
    item = AddLine(nick=nick)
    if not nick:
        item.error = "пустой ник"
        return item
    for part in parts[1:]:
        if not part:
            continue
        if looks_like_username(part):
            u = normalize_username(part)
            if not u:
                item.error = f"странный username «{part}»"
                return item
            item.username = u
        else:
            item.name = " ".join(part.split())[:64]
    return item


def parse_points_line(line: str) -> tuple[str, int] | None:
    m = LINE_RE.match(line.strip())
    if not m:
        return None
    nick = m.group("nick").strip(" :=-—–")
    if not nick:
        return None
    return nick, int(m.group("pts"))


def split_pair(args: str | None) -> tuple[str, str] | None:
    """«Ник | значение» → (ник, значение)."""
    parts = [p.strip() for p in (args or "").split("|", 1)]
    if len(parts) != 2 or not parts[0]:
        return None
    return clean_nick(parts[0]), parts[1]


def find_player(db: Database, arg: str | None) -> Player | None:
    """Игрок по нику или @username."""
    arg = (arg or "").strip()
    if not arg:
        return None
    if looks_like_username(arg):
        u = normalize_username(arg)
        return db.find_by_username(u) if u else None
    return db.find_by_nick(arg)


def photo_from(message: Message) -> str | None:
    """file_id фото из самого сообщения или из сообщения, на которое ответили."""
    for m in (message, message.reply_to_message):
        if m and m.photo:
            return m.photo[-1].file_id
    return None

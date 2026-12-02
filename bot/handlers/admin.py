"""Админ-команды: настройка ветки и управление составом."""
import logging
from html import escape

from aiogram import Bot, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..cards import delete_card, publish_card, publish_many
from ..config import Config
from ..db import Database
from .common import ADMIN_STATUSES, is_admin

log = logging.getLogger(__name__)
router = Router(name="admin")

ADMIN_COMMANDS = ("setup", "addplayers", "rename", "unlink", "remove", "refresh", "players")


@router.message(Command(*ADMIN_COMMANDS))
async def admin_gate(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    """Единая точка входа: проверяем права и раздаём по обработчикам."""
    if command.command == "setup":
        # до /setup группа неизвестна — проверяем админство в текущем чате
        if message.chat.type == ChatType.PRIVATE:
            await message.answer("Команду /setup нужно отправить в группе клана.")
            return
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status not in ADMIN_STATUSES and message.from_user.id not in cfg.admin_ids:
            await message.answer("Только для админов группы.")
            return
        await setup(message, command, bot, db, cfg)
        return

    if not await is_admin(bot, db, cfg, message.from_user.id):
        await message.answer("Эта команда только для админов.")
        return
    handler = {
        "addplayers": add_players, "rename": rename, "unlink": unlink,
        "remove": remove, "refresh": refresh, "players": players,
    }[command.command]
    await handler(message, command, bot, db, cfg)


async def setup(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    chat = message.chat
    if not chat.is_forum:
        await message.answer(
            "В группе не включены темы. Включите их: Настройки группы → Темы, "
            "затем повторите /setup."
        )
        return

    if (command.args or "").strip().lower() == "here":
        if not message.message_thread_id:
            await message.answer("Отправьте /setup here внутри нужной ветки.")
            return
        thread_id = message.message_thread_id
    else:
        try:
            topic = await bot.create_forum_topic(chat.id, name=cfg.topic_name)
        except TelegramBadRequest as e:
            await message.answer(
                f"Не получилось создать ветку: <code>{escape(str(e))}</code>\n"
                "Сделайте бота админом с правом «Управление темами»."
            )
            return
        thread_id = topic.message_thread_id

    old_group = db.group_id
    db.set_setting("group_id", chat.id)
    db.set_setting("thread_id", thread_id)

    await bot.send_message(
        chat.id,
        "📋 <b>Состав клана</b>\n\nЗдесь у каждого игрока своя карточка: Telegram, ник в игре и "
        "история клановых войн. Карточки обновляются автоматически.\n\n"
        "Зарегистрироваться: напиши боту <code>/reg ТвойНик</code> в любой ветке группы.",
        message_thread_id=thread_id,
    )
    # закрываем ветку, чтобы писать в неё мог только бот и админы
    try:
        await bot.close_forum_topic(chat.id, thread_id)
    except TelegramBadRequest as e:
        log.info("Не удалось закрыть ветку: %s", e)

    players = db.list_players()
    if old_group != chat.id:
        for p in players:  # старые карточки остались в другой группе
            db.set_message(p.id, None, False)
    else:
        for p in players:  # переезд в новую ветку — убираем старые карточки
            await delete_card(bot, db, p)

    await message.answer(f"✅ Ветка настроена. Игроков в базе: {len(players)}.")
    if players:
        await publish_many(bot, db, cfg, [p.id for p in players], refresh_photo=True)


async def add_players(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    raw = [l.strip(" •-—–\t") for l in (command.args or "").splitlines()]
    nicks = [" ".join(n.split()) for n in raw if n.strip()]
    if not nicks:
        await message.answer(
            "Пришлите ники по одному на строку:\n<code>/addplayers\nНик1\nНик2\nНик3</code>"
        )
        return
    created, existed = [], []
    for nick in nicks:
        p, is_new = db.add_player(nick)
        (created if is_new else existed).append(p)

    text = f"➕ Добавлено: {len(created)}"
    if existed:
        text += f"\nУже были в базе: {', '.join(escape(p.nick) for p in existed)}"
    if not db.thread_id:
        text += "\n\n⚠️ Ветка ещё не создана — карточки появятся после /setup."
    await message.answer(text)
    if created and db.thread_id:
        await publish_many(bot, db, cfg, [p.id for p in created])


async def rename(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    parts = [p.strip() for p in (command.args or "").split("|")]
    if len(parts) != 2 or not all(parts):
        await message.answer("Формат: <code>/rename Старый ник | Новый ник</code>")
        return
    player = db.find_by_nick(parts[0])
    if not player:
        await message.answer("Игрок не найден.")
        return
    if not db.rename(player.id, parts[1]):
        await message.answer("Такой ник уже занят.")
        return
    await publish_card(bot, db, cfg, player.id)
    await message.answer(f"✏️ {escape(parts[0])} → <b>{escape(parts[1])}</b>")


async def unlink(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    player = db.find_by_nick(command.args or "")
    if not player:
        await message.answer("Формат: <code>/unlink Ник</code> — игрок не найден.")
        return
    db.unlink_tg(player.id)
    await publish_card(bot, db, cfg, player.id)
    await message.answer(f"🔓 Telegram отвязан от <b>{escape(player.nick)}</b>.")


async def remove(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    player = db.find_by_nick(command.args or "")
    if not player:
        await message.answer("Формат: <code>/remove Ник</code> — игрок не найден.")
        return
    await delete_card(bot, db, player)
    db.deactivate(player.id)
    await message.answer(
        f"🚪 <b>{escape(player.nick)}</b> убран из клана. История сохранена — "
        f"если вернётся, добавьте через /addplayers."
    )


async def refresh(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    arg = (command.args or "").strip()
    if arg.lower() == "all":
        players = db.list_players()
        await message.answer(f"🔄 Обновляю {len(players)} карточек, это займёт ~{len(players) * 2} с…")
        n = await publish_many(bot, db, cfg, [p.id for p in players], refresh_photo=True)
        await message.answer(f"✅ Обновлено карточек: {n}")
        return
    player = db.find_by_nick(arg) or (db.find_by_username(arg) if arg.startswith("@") else None)
    if not player:
        await message.answer("Игрок не найден. <code>/refresh Ник</code> или <code>/refresh all</code>")
        return
    await publish_card(bot, db, cfg, player.id, refresh_photo=True)
    await message.answer(f"🔄 Карточка <b>{escape(player.nick)}</b> обновлена.")


async def players(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    plist = db.list_players()
    if not plist:
        await message.answer("В базе пока нет игроков. Добавьте: /addplayers")
        return
    lines = [f"👥 <b>Игроков: {len(plist)}</b>", ""]
    for i, p in enumerate(plist, 1):
        tg = f"@{escape(p.tg_username)}" if p.tg_username else (escape(p.tg_name) if p.tg_id else "— не привязан")
        lines.append(f"{i}. {escape(p.nick)} · {tg}")
    await message.answer("\n".join(lines))

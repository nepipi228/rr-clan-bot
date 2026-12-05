"""Админ-команды: настройка ветки и ведение состава."""
import logging
from html import escape

from aiogram import Bot, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..cards import delete_card, publish_card, publish_many, safe_publish_warnings
from ..config import Config
from ..db import Database
from .common import (ADMIN_STATUSES, clean_nick, is_admin, normalize_username, parse_add_line,
                     photo_from, split_pair)

log = logging.getLogger(__name__)
router = Router(name="admin")

ADMIN_COMMANDS = ("setup", "add", "name", "tg", "nick", "screen", "remove", "players", "refresh")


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
        "add": add, "name": set_name, "tg": set_tg, "nick": set_nick, "screen": screen,
        "remove": remove, "players": players, "refresh": refresh,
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
    db.set_setting("warn_msg_id", "")

    await bot.send_message(
        chat.id,
        "📋 <b>Состав клана</b>\n\nЗдесь у каждого игрока своя карточка: Telegram, ник в игре, "
        "скрин профиля и история клановых войн. Карточки обновляются автоматически.",
        message_thread_id=thread_id,
    )
    try:  # закрываем ветку, чтобы писать в неё мог только бот и админы
        await bot.close_forum_topic(chat.id, thread_id)
    except TelegramBadRequest as e:
        log.info("Не удалось закрыть ветку: %s", e)

    plist = db.list_players()
    for p in plist:
        if old_group == chat.id:
            await delete_card(bot, db, p)  # переезд в новую ветку — убираем старые карточки
        else:
            db.set_message(p.id, None, False)

    await message.answer(f"✅ Ветка настроена. Игроков в базе: {len(plist)}.")
    if plist:
        await publish_many(bot, db, cfg, [p.id for p in plist])
    await safe_publish_warnings(bot, db, cfg)


async def add(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    lines = [l for l in (command.args or "").splitlines() if l.strip()]
    if not lines:
        await message.answer(
            "Формат: <code>/add Ник | Имя | @username</code>\n"
            "Имя и @username можно не писать. Списком — каждый игрок с новой строки:\n"
            "<code>/add\nShaman | Паша | @pashka\nDragonSlayer | @dima\nНик3</code>"
        )
        return

    created, updated, errors = [], [], []
    for line in lines:
        item = parse_add_line(line)
        if item.error:
            errors.append(f"{escape(line.strip())} — {item.error}")
            continue
        if len(item.nick) > 40:
            errors.append(f"{escape(item.nick)} — слишком длинный ник")
            continue
        p, is_new = db.add_player(item.nick)
        if item.name is not None or item.username is not None:
            db.update_tg_info(
                p.id,
                item.name if item.name is not None else p.tg_name,
                item.username if item.username is not None else p.tg_username,
            )
            if not is_new:
                updated.append(p)
        if is_new:
            created.append(p)

    parts = []
    if created:
        parts.append(f"➕ Добавлено: {len(created)}")
    if updated:
        parts.append("✏️ Обновлены данные: " + ", ".join(escape(p.nick) for p in updated))
    if errors:
        parts.append("⚠️ Не добавлены:\n" + "\n".join(errors))
    if not parts:
        parts.append("Все эти игроки уже есть в базе.")
    if not db.thread_id:
        parts.append("Ветка ещё не создана — карточки появятся после /setup.")
    await message.answer("\n".join(parts))

    if db.thread_id:
        await publish_many(bot, db, cfg, [p.id for p in created + updated])


async def _player_or_reply(message: Message, db: Database, nick: str):
    player = db.find_by_nick(nick)
    if not player:
        await message.answer(f"Игрок «{escape(nick)}» не найден. Список: /players")
    return player


async def set_name(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    pair = split_pair(command.args)
    if not pair:
        await message.answer("Формат: <code>/name Ник | Имя</code> (пустое имя — убрать)")
        return
    player = await _player_or_reply(message, db, pair[0])
    if not player:
        return
    name = " ".join(pair[1].split())[:64] or None
    db.update_tg_info(player.id, name, player.tg_username)
    await publish_card(bot, db, cfg, player.id)
    await message.answer(f"✏️ {escape(player.nick)}: имя — {escape(name) if name else 'убрано'}")


async def set_tg(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    pair = split_pair(command.args)
    if not pair:
        await message.answer("Формат: <code>/tg Ник | @username</code> (пусто — убрать)")
        return
    player = await _player_or_reply(message, db, pair[0])
    if not player:
        return
    username = None
    if pair[1]:
        username = normalize_username(pair[1])
        if not username:
            await message.answer("Это не похоже на username Telegram. Пример: <code>@pashka</code>")
            return
    db.update_tg_info(player.id, player.tg_name, username)
    await publish_card(bot, db, cfg, player.id)
    await message.answer(f"✏️ {escape(player.nick)}: Telegram — {'@' + escape(username) if username else 'убран'}")


async def set_nick(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    pair = split_pair(command.args)
    if not pair or not pair[1].strip():
        await message.answer("Формат: <code>/nick Старый ник | Новый ник</code>")
        return
    player = await _player_or_reply(message, db, pair[0])
    if not player:
        return
    new_nick = clean_nick(pair[1])
    if not db.rename(player.id, new_nick):
        await message.answer("Такой ник уже занят другим игроком.")
        return
    await publish_card(bot, db, cfg, player.id)
    await message.answer(f"✏️ {escape(player.nick)} → <b>{escape(new_nick)}</b>")


async def screen(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    nick = clean_nick(command.args or "")
    usage = ("Отправь скрин профиля как <b>фото</b> с подписью <code>/screen Ник</code> "
             "или ответь этой командой на сообщение со скрином.\n"
             "Убрать скрин: <code>/screen Ник | -</code>")
    if not nick:
        await message.answer(usage)
        return

    remove_it = False
    if "|" in nick:
        nick, flag = (s.strip() for s in nick.split("|", 1))
        remove_it = flag in ("-", "удалить", "убрать")

    player = await _player_or_reply(message, db, nick)
    if not player:
        return

    if remove_it:
        db.set_photo(player.id, None)
        await publish_card(bot, db, cfg, player.id)
        await message.answer(f"🗑 Скрин {escape(player.nick)} убран.")
        return

    file_id = photo_from(message)
    if not file_id:
        doc = message.document or (message.reply_to_message.document if message.reply_to_message else None)
        if doc:
            await message.answer("Скрин пришёл файлом. Отправь его как обычное фото (со сжатием).")
        else:
            await message.answer(usage)
        return

    db.set_photo(player.id, file_id)
    await publish_card(bot, db, cfg, player.id, media_changed=True)
    await message.answer(f"🖼 Скрин профиля {escape(player.nick)} добавлен в карточку.")


async def remove(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    nick = clean_nick(command.args or "")
    if not nick:
        await message.answer("Формат: <code>/remove Ник</code>")
        return
    player = await _player_or_reply(message, db, nick)
    if not player:
        return
    await delete_card(bot, db, player)
    db.deactivate(player.id)
    await message.answer(
        f"🚪 <b>{escape(player.nick)}</b> убран из клана. История КВ сохранена — "
        f"если вернётся, добавь снова через /add."
    )


async def players(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    plist = db.list_players()
    if not plist:
        await message.answer("В базе пока нет игроков. Добавь: /add")
        return
    lines = [f"👥 <b>Игроков: {len(plist)}</b>", ""]
    for i, p in enumerate(plist, 1):
        tg = " · ".join(x for x in (escape(p.tg_name or ""), f"@{escape(p.tg_username)}" if p.tg_username else "") if x)
        shot = " 🖼" if p.photo_id else ""
        lines.append(f"{i}. {escape(p.nick)}{shot}" + (f" — {tg}" if tg else ""))
    await message.answer("\n".join(lines))


async def refresh(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    plist = db.list_players()
    await message.answer(f"🔄 Обновляю {len(plist)} карточек, это займёт ~{len(plist) * 2} с…")
    n = await publish_many(bot, db, cfg, [p.id for p in plist])
    await safe_publish_warnings(bot, db, cfg)
    await message.answer(f"✅ Обновлено карточек: {n}")

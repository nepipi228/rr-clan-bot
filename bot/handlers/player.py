"""Команды для всех участников клана."""
from html import escape

from aiogram import Bot, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from ..cards import build_card, card_link, fmt, publish_card
from ..config import Config
from ..db import Database
from .common import full_name, is_admin, is_group_member, replied_user, resolve_player

router = Router(name="player")

HELP = """<b>Бот учёта клана Rush Royale</b>

<b>Для всех:</b>
/reg Ник — привязать свой Telegram к нику в игре
/me — моя карточка
/profile Ник | @username — карточка игрока (или ответом на сообщение)
/top — рейтинг клана по клановым войнам
/refresh — обновить мою аватарку и имя в карточке

<b>Для админов:</b>
/setup — создать ветку «Состав клана» (в группе с темами)
/setup here — использовать текущую ветку
/addplayers — добавить игроков (по нику на строку)
/reg Ник — ответом на сообщение: привязать этого человека
/rename Старый | Новый — сменить ник
/unlink Ник — отвязать Telegram от ника
/remove Ник — убрать игрока из клана (история сохранится)
/refresh all — обновить все карточки и аватарки
/players — список игроков

<b>Клановые войны (админы):</b>
/war_new [название] — начать войну
/war Ник 1234 — записать очки игрока
/war_bulk — записать очки списком (строки «Ник 1234»)
/war_status — текущие результаты
/war_end — завершить войну (кто без очков — «не участвовал»)
/war_edit №войны Ник 1234 — исправить прошлую войну
/wars — список войн"""


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("reg"))
async def cmd_reg(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    if not db.group_id or not db.thread_id:
        await message.answer("Бот ещё не настроен: админ должен выполнить /setup в группе клана.")
        return

    if message.chat.type != ChatType.PRIVATE and message.chat.id != db.group_id:
        return  # чужая группа

    author = message.from_user
    target = replied_user(message) or author
    by_admin = target.id != author.id
    if by_admin and not await is_admin(bot, db, cfg, author.id):
        await message.answer("Регистрировать других может только админ.")
        return

    nick = " ".join((command.args or "").split())
    if not nick:
        await message.answer("Напиши свой ник в игре: <code>/reg Ник</code>")
        return
    if len(nick) > 40:
        await message.answer("Слишком длинный ник.")
        return

    if not await is_group_member(bot, db, target.id):
        await message.answer("Этот человек не состоит в группе клана.")
        return

    current = db.find_by_tg(target.id)
    by_nick = db.find_by_nick(nick)

    if current and by_nick and current.id == by_nick.id:
        player = current  # уже привязан — просто обновим карточку
    elif current:
        await message.answer(
            f"{escape(full_name(target))} уже привязан к нику <b>{escape(current.nick)}</b>.\n"
            f"Сменить ник может админ: <code>/rename {escape(current.nick)} | {escape(nick)}</code>"
        )
        return
    elif by_nick and by_nick.tg_id and by_nick.tg_id != target.id:
        await message.answer(
            f"Ник <b>{escape(by_nick.nick)}</b> уже привязан к другому участнику. Обратись к админу."
        )
        return
    else:
        player = by_nick or db.add_player(nick)[0]

    db.link_tg(player.id, target.id, full_name(target), target.username)
    await publish_card(bot, db, cfg, player.id, refresh_photo=True)

    player = db.get_player(player.id)
    link = card_link(db, player.message_id)
    who = "Игрок" if by_admin else "Ты"
    text = f"✅ {who} зарегистрирован как <b>{escape(player.nick)}</b>."
    if link:
        text += f'\n<a href="{link}">Открыть карточку</a>'
    await message.answer(text)


@router.message(Command("me", "profile"))
async def cmd_profile(message: Message, command: CommandObject, db: Database, cfg: Config):
    if command.command == "me":
        arg, player = None, db.find_by_tg(message.from_user.id)
    else:
        arg = command.args
        player = resolve_player(db, message, arg)
    if not player:
        if not arg:
            await message.answer("Ты ещё не зарегистрирован. Напиши <code>/reg Ник</code>.")
        else:
            await message.answer("Игрок не найден.")
        return
    text = build_card(db, cfg, player, 4000)
    link = card_link(db, player.message_id)
    if link:
        text += f'\n\n<a href="{link}">Карточка в ветке</a>'
    await message.answer(text)


@router.message(Command("top"))
async def cmd_top(message: Message, db: Database, cfg: Config):
    rows = db.leaderboard(30)
    if not rows or all(pts == 0 for _, pts, _ in rows):
        await message.answer("Пока нет завершённых клановых войн.")
        return
    lines = [f"🏆 <b>Рейтинг клана</b> (сумма за все войны, {escape(cfg.points_label)})", ""]
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for i, (p, pts, part) in enumerate(rows, 1):
        lines.append(f"{medals.get(i, f'{i}.')} {escape(p.nick)} — {fmt(pts)} (войн: {part})")

    last = db.last_finished_war()
    if last:
        res = [(p, pts) for p, pts in db.war_results(last.id) if pts > 0][:5]
        if res:
            lines += ["", f"⚔️ <b>Последняя: {escape(last.title)}</b>"]
            lines += [f"{i}. {escape(p.nick)} — {fmt(pts)}" for i, (p, pts) in enumerate(res, 1)]
    await message.answer("\n".join(lines))


@router.message(Command("refresh"), lambda m: not (m.text or "").split(maxsplit=1)[1:])
async def cmd_refresh_self(message: Message, bot: Bot, db: Database, cfg: Config):
    player = db.find_by_tg(message.from_user.id)
    if not player:
        await message.answer("Ты ещё не зарегистрирован. Напиши <code>/reg Ник</code>.")
        return
    u = message.from_user
    db.update_tg_info(player.id, full_name(u), u.username)
    await publish_card(bot, db, cfg, player.id, refresh_photo=True)
    await message.answer("🔄 Карточка обновлена.")

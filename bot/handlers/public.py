"""Команды, доступные всем: справка, карточка, рейтинг."""
from html import escape

from aiogram import Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from ..cards import build_card, card_link, fmt
from ..config import Config
from ..db import Database
from .common import find_player

router = Router(name="public")

HELP = """<b>Бот учёта клана Rush Royale</b>

<b>Админам:</b> /menu в личке с ботом — панель с кнопками: состав, профили, КВ, предупреждения.

<b>Для всех:</b>
/card Ник — карточка игрока
/top — рейтинг клана по КВ

<b>Текстовые команды (админы):</b>
/add Ник | Имя | @username — добавить игрока
  можно списком, каждый игрок с новой строки;
  имя и @username необязательны
/name Ник | Имя — имя в Telegram
/tg Ник | @username — юз в Telegram
/nick Старый | Новый — сменить игровой ник
/screen Ник — скрин профиля из игры
  (отправь фото с этой подписью или ответь ей на фото)
/remove Ник — убрать из клана (история сохранится)
/players — список состава
/refresh — пересобрать все карточки
/setup — создать ветку «Состав клана»

<b>Клановые войны (админы):</b>
/kv Ник 1234 — записать очки (можно списком)
  если КВ не начата — бот начнёт новую сам
/kv_new [название] — начать новую КВ вручную
/kv_status — кто уже записан, кого нет
/kv_end — завершить КВ
/kv_list — все КВ
/kv_fix №КВ Ник 1234 — исправить прошлую КВ"""


@router.message(CommandStart())
@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("card"))
async def cmd_card(message: Message, command: CommandObject, db: Database, cfg: Config):
    if not command.args:
        await message.answer("Напиши ник: <code>/card Ник</code>")
        return
    player = find_player(db, command.args)
    if not player:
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
    lines = [f"🏆 <b>Рейтинг клана</b> (сумма за все КВ, {escape(cfg.points_label)})", ""]
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for i, (p, pts, part) in enumerate(rows, 1):
        lines.append(f"{medals.get(i, f'{i}.')} {escape(p.nick)} — {fmt(pts)} (КВ: {part})")

    last = db.last_finished_war()
    if last:
        res = [(p, pts) for p, pts in db.war_results(last.id) if pts > 0][:5]
        if res:
            lines += ["", f"⚔️ <b>Последняя: {escape(last.title)}</b>"]
            lines += [f"{i}. {escape(p.nick)} — {fmt(pts)}" for i, (p, pts) in enumerate(res, 1)]
    await message.answer("\n".join(lines))

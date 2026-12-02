"""Карточки игроков: текст, аватарка, публикация и обновление в ветке."""
import asyncio
import logging
from datetime import datetime
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InputMediaPhoto

from .config import Config
from .db import Database, HistoryItem, Player, WarStats

log = logging.getLogger(__name__)

CAPTION_LIMIT = 1024  # лимит подписи к фото в Telegram
BULK_DELAY = 1.5      # пауза между правками при массовом обновлении (лимиты Telegram)


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def fmt_date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y")
    except ValueError:
        return iso


def render_card(p: Player, stats: WarStats, history: list[HistoryItem], cfg: Config) -> str:
    lines = [f"🎮 <b>{escape(p.nick)}</b>", ""]

    if p.tg_id:
        name = escape(p.tg_name or "без имени")
        tg = f'👤 <a href="tg://user?id={p.tg_id}">{name}</a>'
        if p.tg_username:
            tg += f" · @{escape(p.tg_username)}"
        lines.append(tg)
    else:
        lines.append(f"👤 Telegram не привязан\n<i>(игрок может написать /reg {escape(p.nick)})</i>")
    lines.append(f"📅 В клане с {fmt_date(p.joined_at)}")
    lines.append("")
    lines.append(f"⚔️ <b>Клановые войны</b> · {escape(cfg.points_label)}")

    if stats.wars_total == 0 and not history:
        lines.append("Пока нет данных")
    else:
        if stats.wars_total:
            lines.append(f"Участие: {stats.participated} из {stats.wars_total} ({stats.pct}%)")
            lines.append(f"Всего: {fmt(stats.total_points)} · в среднем {fmt(stats.avg)}")
            if stats.best_title:
                lines.append(f"Лучшая: {fmt(stats.best_points)} — {escape(stats.best_title)}")
        if history:
            lines.append("")
            lines.append("<b>Последние войны:</b>")
            for h in history:
                if not h.finished:
                    icon = "⏳"
                elif h.points > 0:
                    icon = "✅"
                else:
                    icon = "❌"
                value = fmt(h.points) if h.points > 0 else ("—" if not h.finished else "не участвовал")
                lines.append(f"{icon} {escape(h.title)}: {value}")

    return "\n".join(lines)


def build_card(db: Database, cfg: Config, p: Player, limit: int = 1024) -> str:
    """Собирает текст карточки; при необходимости укорачивает историю под лимит подписи."""
    stats = db.player_stats(p.id)
    size = cfg.history_size
    while True:
        text = render_card(p, stats, db.player_history(p.id, size), cfg)
        if len(text) <= limit or size == 0:
            return text[:limit]
        size -= 1


async def tg_call(factory, attempts: int = 4):
    """Вызов Telegram API с ожиданием при флуд-лимите."""
    for _ in range(attempts - 1):
        try:
            return await factory()
        except TelegramRetryAfter as e:
            log.warning("Флуд-лимит, жду %s с", e.retry_after)
            await asyncio.sleep(e.retry_after + 1)
    return await factory()


async def fetch_avatar(bot: Bot, tg_id: int) -> str | None:
    """file_id текущей аватарки пользователя или None, если её нет/скрыта настройками приватности."""
    try:
        photos = await tg_call(lambda: bot.get_user_profile_photos(tg_id, limit=1))
    except TelegramBadRequest as e:
        log.info("Не удалось получить аватар %s: %s", tg_id, e)
        return None
    if photos.total_count == 0 or not photos.photos:
        return None
    return photos.photos[0][-1].file_id  # самый большой размер


def card_link(db: Database, message_id: int | None) -> str | None:
    gid, tid = db.group_id, db.thread_id
    if not (gid and tid and message_id):
        return None
    internal = str(gid).removeprefix("-100")
    return f"https://t.me/c/{internal}/{tid}/{message_id}"


async def publish_card(bot: Bot, db: Database, cfg: Config, player_id: int,
                       refresh_photo: bool = False) -> bool:
    """Создаёт карточку игрока в ветке или обновляет существующую."""
    chat_id, thread_id = db.group_id, db.thread_id
    if not (chat_id and thread_id):
        return False

    p = db.get_player(player_id)
    if not p or not p.active:
        return False

    if refresh_photo and p.tg_id:
        new_photo = await fetch_avatar(bot, p.tg_id)
        photo_changed = new_photo != p.photo_id
        db.set_photo(p.id, new_photo)
        p.photo_id = new_photo
    else:
        photo_changed = False

    want_photo = bool(p.photo_id)
    text = build_card(db, cfg, p, CAPTION_LIMIT if want_photo else 4096)

    # 1) пробуем отредактировать существующую карточку
    if p.message_id:
        try:
            if p.has_photo and want_photo:
                if photo_changed:
                    await tg_call(lambda: bot.edit_message_media(
                        chat_id=chat_id, message_id=p.message_id,
                        media=InputMediaPhoto(media=p.photo_id, caption=text),
                    ))
                else:
                    await tg_call(lambda: bot.edit_message_caption(
                        chat_id=chat_id, message_id=p.message_id, caption=text,
                    ))
                return True
            if not p.has_photo and not want_photo:
                await tg_call(lambda: bot.edit_message_text(
                    text=text, chat_id=chat_id, message_id=p.message_id,
                ))
                return True
            # тип карточки изменился (появилась/пропала аватарка) — пересоздаём
            await delete_card(bot, db, p)
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return True
            log.warning("Карточку %s не удалось отредактировать (%s), отправляю заново", p.nick, e)
            db.set_message(p.id, None, False)

    # 2) отправляем новую карточку
    if want_photo:
        msg = await tg_call(lambda: bot.send_photo(
            chat_id=chat_id, message_thread_id=thread_id, photo=p.photo_id, caption=text,
        ))
    else:
        msg = await tg_call(lambda: bot.send_message(
            chat_id=chat_id, message_thread_id=thread_id, text=text,
        ))
    db.set_message(p.id, msg.message_id, want_photo)
    return True


async def delete_card(bot: Bot, db: Database, p: Player) -> None:
    if p.message_id and db.group_id:
        try:
            await tg_call(lambda: bot.delete_message(db.group_id, p.message_id))
        except TelegramBadRequest as e:
            log.info("Не удалось удалить карточку %s: %s", p.nick, e)
    db.set_message(p.id, None, False)


async def publish_many(bot: Bot, db: Database, cfg: Config, player_ids, refresh_photo=False) -> int:
    """Массовое обновление с паузами, чтобы не упереться в лимиты Telegram."""
    done = 0
    for i, pid in enumerate(player_ids):
        if i:
            await asyncio.sleep(BULK_DELAY)
        try:
            if await publish_card(bot, db, cfg, pid, refresh_photo=refresh_photo):
                done += 1
        except Exception:  # одна сломанная карточка не должна останавливать остальные
            log.exception("Ошибка при обновлении карточки %s", pid)
    return done

"""Карточки игроков: текст, скриншот, публикация и обновление в ветке."""
import asyncio
import logging
import re
from datetime import datetime
from html import escape, unescape

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InputMediaPhoto

from .config import Config
from .db import Database, HistoryItem, Player, Warning, WarStats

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


DEFAULT_TEMPLATE = """🎮 <b>{ник}</b>

👤 {телеграм}
📅 В клане с {в_клане_с}
{предупреждения_блок}

⚔️ <b>Клановые войны</b>
{кв_сводка}

<b>Последние КВ:</b>
{кв_история}"""

DEFAULT_ICONS = ("✅", "❌", "⏳")  # участвовал / не участвовал / КВ идёт

# Описание меток для подсказки в панели
PLACEHOLDERS = {
    "ник": "игровой ник",
    "имя": "имя в Telegram",
    "юз": "@username в Telegram",
    "телеграм": "имя и юз одной строкой (или «Telegram не указан»)",
    "в_клане_с": "дата добавления",
    "предупреждения": "число, например 1/3",
    "предупреждения_список": "причины предупреждений, каждая с новой строки",
    "предупреждения_блок": "готовый блок: «🟢 нет» или «⚠️ 1/3» + причины",
    "кв_участие": "например 5 из 6 (83%)",
    "кв_всего": "сумма очков за все КВ",
    "кв_среднее": "среднее за КВ",
    "кв_лучшая": "лучший результат и название КВ",
    "кв_сводка": "готовый блок: участие, всего, лучшая",
    "кв_история": "последние КВ, каждая с новой строки",
}

PLACEHOLDER_RE = re.compile(r"\{([^{}\n]{1,40})\}")
TAG_RE = re.compile(r"<[^>]+>")


def visible_len(html_text: str) -> int:
    """Длина текста так, как её считает Telegram (без HTML-тегов)."""
    return len(unescape(TAG_RE.sub("", html_text)))


def card_values(p: Player, stats: WarStats, history: list[HistoryItem], cfg: Config,
                warnings: list[Warning], icons: tuple[str, str, str]) -> dict[str, str]:
    name = escape(p.tg_name) if p.tg_name else ""
    user = f"@{escape(p.tg_username)}" if p.tg_username else ""
    telegram = " · ".join(x for x in (name, user) if x) or "Telegram не указан"

    warn_lines = [f"• {fmt_date(w.created_at)[:5]} — {escape(w.reason)}" for w in warnings]
    if warnings:
        icon = "🔴" if len(warnings) >= cfg.warn_limit else "⚠️"
        warn_block = f"{icon} Предупреждения: {len(warnings)}/{cfg.warn_limit}\n" + "\n".join(
            "   " + l for l in warn_lines[-cfg.warn_limit:])
    else:
        warn_block = "🟢 Предупреждений нет"

    played_icon, missed_icon, live_icon = icons
    hist_lines = []
    for h in history:
        if not h.finished:
            icon, value = live_icon, (fmt(h.points) if h.points > 0 else "—")
        elif h.points > 0:
            icon, value = played_icon, fmt(h.points)
        else:
            icon, value = missed_icon, "не участвовал"
        hist_lines.append(f"{icon} {escape(h.title)}: {value}")

    participation = f"{stats.participated} из {stats.wars_total} ({stats.pct}%)" if stats.wars_total else "—"
    best = f"{fmt(stats.best_points)} — {escape(stats.best_title)}" if stats.best_title else "—"
    if stats.wars_total:
        summary = [f"Участие: {participation}",
                   f"Всего: {fmt(stats.total_points)} · в среднем {fmt(stats.avg)}"]
        if stats.best_title:
            summary.append(f"Лучшая: {best}")
        summary_block = "\n".join(summary)
    else:
        summary_block = "Пока нет данных"

    return {
        "ник": escape(p.nick),
        "имя": name or "—",
        "юз": user or "—",
        "телеграм": telegram,
        "в_клане_с": fmt_date(p.joined_at),
        "предупреждения": f"{len(warnings)}/{cfg.warn_limit}",
        "предупреждения_список": "\n".join(warn_lines) or "нет",
        "предупреждения_блок": warn_block,
        "кв_участие": participation,
        "кв_всего": fmt(stats.total_points),
        "кв_среднее": fmt(stats.avg),
        "кв_лучшая": best,
        "кв_сводка": summary_block,
        "кв_история": "\n".join(hist_lines) or "—",
    }


def fill_template(template: str, values: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        key = m.group(1).strip().lower().replace(" ", "_")
        return values.get(key, m.group(0))
    return PLACEHOLDER_RE.sub(repl, template)


def render_card(p: Player, stats: WarStats, history: list[HistoryItem], cfg: Config,
                warnings: list[Warning] | None = None, template: str | None = None,
                icons: tuple[str, str, str] = DEFAULT_ICONS) -> str:
    values = card_values(p, stats, history, cfg, warnings or [], icons)
    return fill_template(template or DEFAULT_TEMPLATE, values)


def get_template(db: Database) -> str:
    return db.get_setting("card_template") or DEFAULT_TEMPLATE


def get_icons(db: Database) -> tuple[str, str, str]:
    raw = db.get_setting("kv_icons")
    parts = raw.split("\n") if raw else []
    return tuple(parts) if len(parts) == 3 else DEFAULT_ICONS


def build_card(db: Database, cfg: Config, p: Player, limit: int = 1024) -> str:
    """Собирает текст карточки; при необходимости укорачивает историю под лимит подписи."""
    stats = db.player_stats(p.id)
    warnings = db.list_warnings(p.id)
    template, icons = get_template(db), get_icons(db)
    size = cfg.history_size
    while True:
        text = render_card(p, stats, db.player_history(p.id, size), cfg, warnings, template, icons)
        if visible_len(text) <= limit or size == 0:
            return text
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


def card_link(db: Database, message_id: int | None) -> str | None:
    gid, tid = db.group_id, db.thread_id
    if not (gid and tid and message_id):
        return None
    internal = str(gid).removeprefix("-100")
    return f"https://t.me/c/{internal}/{tid}/{message_id}"


async def publish_card(bot: Bot, db: Database, cfg: Config, player_id: int,
                       media_changed: bool = False) -> bool:
    ok = await _publish_card(bot, db, cfg, player_id, media_changed)
    if ok:
        db.set_dirty(player_id, False)
    return ok


async def _publish_card(bot: Bot, db: Database, cfg: Config, player_id: int,
                        media_changed: bool) -> bool:
    """Создаёт карточку игрока в ветке или обновляет существующую.
    media_changed=True — сменился скриншот, картинку надо заменить."""
    chat_id, thread_id = db.group_id, db.thread_id
    if not (chat_id and thread_id):
        return False

    p = db.get_player(player_id)
    if not p or not p.active:
        return False

    want_photo = bool(p.photo_id)
    text = build_card(db, cfg, p, CAPTION_LIMIT if want_photo else 4096)

    # 1) пробуем отредактировать существующую карточку
    if p.message_id:
        try:
            if p.has_photo and want_photo:
                if media_changed:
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
            # тип карточки изменился (появился/убран скриншот) — пересоздаём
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


async def publish_many(bot: Bot, db: Database, cfg: Config, player_ids) -> int:
    """Массовое обновление с паузами, чтобы не упереться в лимиты Telegram."""
    done = 0
    for i, pid in enumerate(player_ids):
        if i:
            await asyncio.sleep(BULK_DELAY)
        try:
            if await publish_card(bot, db, cfg, pid):
                done += 1
        except Exception:  # одна сломанная карточка не должна останавливать остальные
            log.exception("Ошибка при обновлении карточки %s", pid)
    return done

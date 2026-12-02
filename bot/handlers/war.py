"""Учёт клановых войн (только админы)."""
from datetime import datetime
from html import escape

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from ..cards import fmt, publish_card, publish_many
from ..config import Config
from ..db import Database
from .common import is_admin, parse_points_line

router = Router(name="war")

WAR_COMMANDS = ("kv_new", "kv", "kv_status", "kv_end", "kv_fix", "kv_list")


@router.message(Command(*WAR_COMMANDS))
async def war_gate(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    if not await is_admin(bot, db, cfg, message.from_user.id):
        await message.answer("Учёт КВ ведут админы.")
        return
    handler = {
        "kv_new": war_new, "kv": war_add, "kv_status": war_status,
        "kv_end": war_end, "kv_fix": war_edit, "kv_list": wars_list,
    }[command.command]
    await handler(message, command, bot, db, cfg)


def default_title(db: Database) -> str:
    return f"КВ #{db.next_war_number()} ({datetime.now():%d.%m})"


async def war_new(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    cur = db.current_war()
    if cur:
        await message.answer(f"Уже идёт <b>{escape(cur.title)}</b>. Сначала заверши её: /kv_end")
        return
    title = " ".join((command.args or "").split()) or default_title(db)
    war = db.create_war(title[:60])
    await message.answer(
        f"⚔️ Начата <b>{escape(war.title)}</b>.\n\n"
        f"Записывай очки: <code>/kv Ник 1234</code> (можно списком, каждый с новой строки).\n"
        f"В конце — /kv_end."
    )


async def apply_lines(db: Database, war_id: int, lines: list[str]) -> tuple[list[int], list[str], list[str]]:
    """Записывает строки «Ник очки». Возвращает (id обновлённых игроков, не найденные, нераспознанные)."""
    updated, unknown, bad = [], [], []
    for line in lines:
        if not line.strip():
            continue
        parsed = parse_points_line(line)
        if not parsed:
            bad.append(line.strip())
            continue
        nick, pts = parsed
        player = db.find_by_nick(nick)
        if not player:
            unknown.append(nick)
            continue
        db.set_result(war_id, player.id, pts)
        if player.id not in updated:
            updated.append(player.id)
    return updated, unknown, bad


def report(n: int, unknown: list[str], bad: list[str]) -> str:
    text = f"✅ Записано: {n}"
    if unknown:
        text += "\n❓ Не найдены в базе: " + ", ".join(escape(u) for u in unknown) + \
                "\n(проверь ник или добавь игрока через /add)"
    if bad:
        text += "\n⚠️ Не понял строки: " + "; ".join(escape(b) for b in bad[:10])
    return text


async def war_add(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    lines = (command.args or "").splitlines()
    if not any(l.strip() for l in lines):
        await message.answer(
            "Формат: <code>/kv Ник 1234</code>\nСписком:\n"
            "<code>/kv\nShaman 2100\nDragonSlayer 1850\nНик3 0</code>"
        )
        return
    war = db.current_war()
    started = ""
    if not war:
        war = db.create_war(default_title(db))
        started = f"⚔️ Начата новая КВ: <b>{escape(war.title)}</b>\n"
    updated, unknown, bad = await apply_lines(db, war.id, lines)
    tail = "\n🔄 Обновляю карточки…" if len(updated) > 1 else ""
    await message.answer(started + f"{escape(war.title)}: " + report(len(updated), unknown, bad) + tail)
    await publish_many(bot, db, cfg, updated)


def status_text(db: Database, war) -> str:
    results = db.war_results(war.id)
    status = "идёт" if war.ended_at is None else "завершена"
    lines = [f"⚔️ <b>{escape(war.title)}</b> — {status}", ""]
    total = 0
    for i, (p, pts) in enumerate(results, 1):
        mark = "" if pts > 0 else " ❌"
        lines.append(f"{i}. {escape(p.nick)} — {fmt(pts)}{mark}")
        total += pts
    if not results:
        lines.append("Пока никто не записан.")
    if war.ended_at is None:
        recorded = {p.id for p, _ in results}
        missing = [p.nick for p in db.list_players() if p.id not in recorded]
        if missing:
            lines += ["", f"⏳ Нет данных ({len(missing)}): " + ", ".join(escape(n) for n in missing)]
    lines += ["", f"Итого: {fmt(total)}"]
    return "\n".join(lines)


def end_war_and_summarize(db: Database, war) -> tuple[str, list[int]]:
    """Закрывает КВ. Возвращает (текст итогов, id игроков, чьи карточки обновить)."""
    db.end_war(war.id)
    results = db.war_results(war.id)
    played = [(p, pts) for p, pts in results if pts > 0]
    skipped = [p for p, pts in results if pts == 0]
    lines = [f"🏁 <b>{escape(war.title)}</b> завершена", "",
             f"Участвовали: {len(played)} из {len(results)}",
             f"Всего набрано: {fmt(sum(pts for _, pts in played))}"]
    if played:
        lines += ["", "<b>Лучшие:</b>"]
        medals = ["🥇", "🥈", "🥉"]
        for i, (p, pts) in enumerate(played[:5]):
            lines.append(f"{medals[i] if i < 3 else f'{i + 1}.'} {escape(p.nick)} — {fmt(pts)}")
    if skipped:
        lines += ["", "❌ Не участвовали: " + ", ".join(escape(p.nick) for p in skipped)]
    return "\n".join(lines), [p.id for p, _ in results if p.active]


def history_text(db: Database) -> str:
    wars = db.list_wars(20)
    if not wars:
        return "КВ ещё не было."
    lines = ["📜 <b>Клановые войны</b>", ""]
    for w in wars:
        res = db.war_results(w.id)
        played = sum(1 for _, pts in res if pts > 0)
        total = sum(pts for _, pts in res)
        state = "⏳ идёт" if w.ended_at is None else f"{played} уч. · {fmt(total)}"
        lines.append(f"№{w.id} · {escape(w.title)} · {state}")
    lines += ["", "Исправить прошлую КВ: <code>/kv_fix №КВ Ник очки</code>"]
    return "\n".join(lines)


async def war_status(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war() or db.last_finished_war()
    if not war:
        await message.answer("КВ ещё не было. Начни: /kv Ник очки или /kv_new")
        return
    await message.answer(status_text(db, war))


async def war_end(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war()
    if not war:
        await message.answer("Сейчас нет активной КВ.")
        return
    text, ids = end_war_and_summarize(db, war)
    await message.answer(text)
    await publish_many(bot, db, cfg, ids)


async def war_edit(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[0].lstrip("#").isdigit():
        await message.answer("Формат: <code>/kv_fix 3 Ник 1234</code> (номер КВ — из /kv_list)")
        return
    war = db.get_war(int(parts[0].lstrip("#")))
    if not war:
        await message.answer("КВ с таким номером не найдена. Список: /kv_list")
        return
    updated, unknown, bad = await apply_lines(db, war.id, [parts[1]])
    for pid in updated:
        await publish_card(bot, db, cfg, pid)
    await message.answer(f"{escape(war.title)}: " + report(len(updated), unknown, bad))


async def wars_list(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    await message.answer(history_text(db))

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

WAR_COMMANDS = ("war_new", "war", "war_bulk", "war_status", "war_end", "war_edit", "wars")


@router.message(Command(*WAR_COMMANDS))
async def war_gate(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    if not await is_admin(bot, db, cfg, message.from_user.id):
        await message.answer("Учёт клановых войн ведут админы.")
        return
    handler = {
        "war_new": war_new, "war": war_one, "war_bulk": war_bulk, "war_status": war_status,
        "war_end": war_end, "war_edit": war_edit, "wars": wars_list,
    }[command.command]
    await handler(message, command, bot, db, cfg)


async def war_new(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    cur = db.current_war()
    if cur:
        await message.answer(
            f"Уже идёт <b>{escape(cur.title)}</b>. Сначала завершите её: /war_end"
        )
        return
    title = " ".join((command.args or "").split()) or \
        f"КВ #{db.next_war_number()} ({datetime.now():%d.%m})"
    war = db.create_war(title[:60])
    await message.answer(
        f"⚔️ Начата <b>{escape(war.title)}</b>.\n\n"
        f"Записывайте результаты: <code>/war Ник 1234</code> или списком через /war_bulk.\n"
        f"В конце — /war_end."
    )


async def _apply(db: Database, war_id: int, lines: list[str]) -> tuple[list[int], list[str], list[str]]:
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


def _report(n: int, unknown: list[str], bad: list[str]) -> str:
    text = f"✅ Записано: {n}"
    if unknown:
        text += "\n❓ Не найдены в базе: " + ", ".join(escape(u) for u in unknown) + \
                "\n(проверьте ник или добавьте через /addplayers)"
    if bad:
        text += "\n⚠️ Не понял строки: " + "; ".join(escape(b) for b in bad[:10])
    return text


async def war_one(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war()
    if not war:
        await message.answer("Нет активной войны. Начните: /war_new")
        return
    args = (command.args or "").strip()
    if not args:
        await message.answer("Формат: <code>/war Ник 1234</code>")
        return
    updated, unknown, bad = await _apply(db, war.id, [args])
    for pid in updated:
        await publish_card(bot, db, cfg, pid)
    await message.answer(_report(len(updated), unknown, bad))


async def war_bulk(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war()
    if not war:
        await message.answer("Нет активной войны. Начните: /war_new")
        return
    lines = (command.args or "").splitlines()
    if not lines:
        await message.answer(
            "Пришлите результаты по одному игроку на строку:\n"
            "<code>/war_bulk\nНик1 2100\nНик2 1850\nНик3 0</code>"
        )
        return
    updated, unknown, bad = await _apply(db, war.id, lines)
    await message.answer(_report(len(updated), unknown, bad) + "\n🔄 Обновляю карточки…")
    await publish_many(bot, db, cfg, updated)


async def war_status(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war() or db.last_finished_war()
    if not war:
        await message.answer("Войн ещё не было. Начните: /war_new")
        return
    results = db.war_results(war.id)
    status = "идёт" if war.ended_at is None else "завершена"
    lines = [f"⚔️ <b>{escape(war.title)}</b> — {status}", ""]
    total = 0
    for i, (p, pts) in enumerate(results, 1):
        mark = "" if pts > 0 else " ❌"
        lines.append(f"{i}. {escape(p.nick)} — {fmt(pts)}{mark}")
        total += pts
    if war.ended_at is None:
        recorded = {p.id for p, _ in results}
        missing = [p.nick for p in db.list_players() if p.id not in recorded]
        if missing:
            lines += ["", f"⏳ Нет данных ({len(missing)}): " + ", ".join(escape(n) for n in missing)]
    lines += ["", f"Итого: {fmt(total)}"]
    await message.answer("\n".join(lines))


async def war_end(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    war = db.current_war()
    if not war:
        await message.answer("Нет активной войны.")
        return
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
    await message.answer("\n".join(lines))
    await publish_many(bot, db, cfg, [p.id for p, _ in results if p.active])


async def war_edit(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[0].lstrip("#").isdigit():
        await message.answer("Формат: <code>/war_edit 3 Ник 1234</code> (номер войны — из /wars)")
        return
    war = db.get_war(int(parts[0].lstrip("#")))
    if not war:
        await message.answer("Война с таким номером не найдена. Список: /wars")
        return
    updated, unknown, bad = await _apply(db, war.id, [parts[1]])
    for pid in updated:
        await publish_card(bot, db, cfg, pid)
    await message.answer(f"{escape(war.title)}: " + _report(len(updated), unknown, bad))


async def wars_list(message: Message, command: CommandObject, bot: Bot, db: Database, cfg: Config):
    wars = db.list_wars(15)
    if not wars:
        await message.answer("Войн ещё не было. Начните: /war_new")
        return
    lines = ["📜 <b>Клановые войны</b>", ""]
    for w in wars:
        state = "⏳ идёт" if w.ended_at is None else "🏁"
        lines.append(f"№{w.id} · {escape(w.title)} · {state}")
    await message.answer("\n".join(lines))

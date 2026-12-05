"""Админ-панель на кнопках в личке с ботом.

/start (или /menu) → список игроков кнопками → профиль игрока с предпросмотром карточки
→ правка полей → «Опубликовать в ветке».
"""
import asyncio
import logging
import math
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..cards import (CAPTION_LIMIT, DEFAULT_ICONS, DEFAULT_TEMPLATE, PLACEHOLDERS, build_card, delete_card, fmt,
                     fmt_date, get_icons, get_template, publish_card, publish_many, render_warnings_summary,
                     safe_publish_warnings, visible_len)
from ..config import Config
from ..db import Database
from . import war as kv
from .common import clean_nick, full_name, is_admin, is_owner, normalize_username, parse_add_line
from .public import HELP

log = logging.getLogger(__name__)

router = Router(name="panel")
router.message.filter(F.chat.type == ChatType.PRIVATE)
router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

PAGE_SIZE = 20
SEPARATOR = "\n━━━━━━━━━━━━━━\n"


class Cb(CallbackData, prefix="m"):
    a: str       # действие
    p: int = 0   # id игрока
    n: int = 0   # страница списка


class Input(StatesGroup):
    waiting = State()


def btn(text: str, a: str, p: int = 0, n: int = 0) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=Cb(a=a, p=p, n=n).pack())


def kb(*rows: list[InlineKeyboardButton]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


async def show(bot: Bot, chat_id: int, old: Message | None, text: str,
               markup: InlineKeyboardMarkup, photo: str | None = None) -> int:
    """Показывает экран панели. Текстовый экран правит на месте, остальные пересоздаёт.
    Возвращает id сообщения с экраном."""
    if old and not photo and getattr(old, "text", None) is not None:
        try:
            await old.edit_text(text, reply_markup=markup)
            return old.message_id
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return old.message_id
    if old:
        try:
            await bot.delete_message(chat_id, old.message_id)
        except TelegramBadRequest:
            pass
    if photo:
        msg = await bot.send_photo(chat_id, photo, caption=text, reply_markup=markup)
    else:
        msg = await bot.send_message(chat_id, text, reply_markup=markup)
    return msg.message_id


# ---------------------------------------------------------------- экраны

def main_screen(db: Database, page: int, owner: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    players = db.list_players()
    war = db.current_war()
    recorded = {p.id for p, _ in db.war_results(war.id)} if war else set()
    dirty = [p for p in players if p.dirty]

    lines = [f"👥 <b>Состав клана</b> — {len(players)}"]
    if war:
        done = sum(1 for p in players if p.id in recorded)
        lines.append(f"⚔️ {escape(war.title)}: записано {done} из {len(players)}")
    else:
        lines.append("⚔️ КВ сейчас не идёт")
    if dirty:
        lines.append(f"📝 Не опубликовано в ветке: {len(dirty)}")
    if not db.thread_id:
        lines.append("\n⚠️ Ветка не настроена — напиши /setup в группе клана.")
    if players:
        lines.append("\nНажми на игрока, чтобы открыть профиль.\n✅ — очки текущей КВ записаны · 📝 — черновик")
    else:
        lines.append("\nИгроков пока нет. Нажми «➕ Добавить игроков».")

    pages = max(1, math.ceil(len(players) / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    b = InlineKeyboardBuilder()
    for p in players[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        mark = ("✅" if p.id in recorded else "") + ("📝" if p.dirty else "")
        b.button(text=f"{mark} {p.nick}".strip(), callback_data=Cb(a="pl", p=p.id, n=page))
    b.adjust(2)
    if pages > 1:
        b.row(
            btn("◀️", "home", n=page - 1) if page > 0 else btn("·", "noop", n=page),
            btn(f"{page + 1}/{pages}", "noop", n=page),
            btn("▶️", "home", n=page + 1) if page < pages - 1 else btn("·", "noop", n=page),
        )
    b.row(btn("➕ Добавить игроков", "q_add", n=page), btn("⚔️ КВ", "kv", n=page))
    b.row(btn("⚠️ Сводка предупреждений", "wsum", n=page), btn("🎨 Оформление", "tpl", n=page))
    if owner:
        b.row(btn("👮 Админы бота", "adm", n=page))
    if dirty:
        b.row(btn(f"📤 Опубликовать все черновики ({len(dirty)})", "pub_all", n=page))
    return "\n".join(lines), b.as_markup()


def player_screen(db: Database, cfg: Config, pid: int, page: int,
                  note: str = "") -> tuple[str, InlineKeyboardMarkup, str | None] | None:
    p = db.get_player(pid)
    if not p or not p.active:
        return None
    war = db.current_war()

    head = []
    if note:
        head.append(note)
    if p.dirty or not p.message_id:
        head.append("📝 <b>Черновик</b> — в ветке ещё не опубликовано" if p.message_id
                    else "📝 <b>Черновик</b> — карточки в ветке ещё нет")
    else:
        head.append("✅ Опубликовано в ветке")
    if war:
        r = db.get_result(war.id, p.id)
        head.append(f"⚔️ {escape(war.title)}: " + (f"<b>{fmt(r)}</b>" if r is not None else "очки не записаны"))
    head.append("Ниже — карточка, как она будет выглядеть в ветке:")
    header = "\n".join(head) + SEPARATOR

    limit = (CAPTION_LIMIT if p.photo_id else 4096) - visible_len(header)
    text = header + build_card(db, cfg, p, limit)

    warn_n = len(db.list_warnings(p.id))
    rows = [
        [btn("⚔️ Очки КВ", "q_kv", pid, page), btn(f"⚠️ Предупреждения ({warn_n})", "warn", pid, page)],
        [btn("👤 Имя ТГ", "q_name", pid, page), btn("🔗 Юз ТГ", "q_tg", pid, page)],
        [btn("🖼 Картинка", "q_pic", pid, page), btn("✏️ Ник", "q_nick", pid, page)],
    ]
    if p.dirty or not p.message_id:
        rows.append([btn("📤 Опубликовать в ветке", "pub", pid, page)])
    if war and next_missing(db, war.id, pid) is not None:
        rows.append([btn("⏭ Следующий без очков КВ", "next", pid, page)])
    rows.append([btn("🗑 Удалить", "del", pid, page), btn("⬅️ К списку", "home", n=page)])
    return text, kb(*rows), p.photo_id


def next_missing(db: Database, war_id: int, after_pid: int) -> int | None:
    """Следующий по списку игрок без очков в КВ (по кругу)."""
    players = db.list_players()
    recorded = {p.id for p, _ in db.war_results(war_id)}
    ids = [p.id for p in players if p.id not in recorded and p.id != after_pid]
    if not ids:
        return None
    later = [i for i in ids if i > after_pid]
    return (later or ids)[0]


def warn_screen(db: Database, cfg: Config, pid: int, page: int):
    p = db.get_player(pid)
    warns = db.list_warnings(pid)
    lines = [f"⚠️ <b>Предупреждения — {escape(p.nick)}</b>: {len(warns)}/{cfg.warn_limit}", ""]
    if warns:
        for i, w in enumerate(warns, 1):
            lines.append(f"{i}. {fmt_date(w.created_at)} — {escape(w.reason)}")
        if len(warns) >= cfg.warn_limit:
            lines += ["", "🔴 Достигнут лимит предупреждений."]
    else:
        lines.append("Предупреждений нет.")
    rows = [[btn("➕ Выдать предупреждение", "q_warn", pid, page)]]
    if warns:
        rows.append([btn("♻️ Снять последнее", "unwarn", pid, page)])
    rows.append([btn("⬅️ К профилю", "pl", pid, page)])
    return "\n".join(lines), kb(*rows)


def kv_screen(db: Database, page: int):
    war = db.current_war()
    if war:
        text = kv.status_text(db, war)
        rows = [
            [btn("📝 Ввести очки списком", "q_bulk", n=page)],
            [btn("🏁 Завершить КВ", "kv_end", n=page)],
        ]
    else:
        text = ("⚔️ КВ сейчас не идёт.\n\nНачни новую кнопкой ниже — или просто введи очки "
                "любому игроку, КВ начнётся сама.")
        rows = [[btn("▶️ Начать новую КВ", "kv_new", n=page)]]
    rows.append([btn("📜 История КВ", "kv_hist", n=page), btn("⬅️ Назад", "home", n=page)])
    return text, kb(*rows)


def admins_screen(db: Database, cfg: Config, page: int):
    helpers = db.list_bot_admins()
    lines = ["👮 <b>Админы бота</b>", "",
             "Админы могут добавлять игроков, заполнять профили, вести КВ и публиковать карточки.",
             "Админы группы клана тоже считаются админами бота автоматически.", "",
             "Свой ID человек может узнать, написав этому боту /start (или у @userinfobot).", ""]
    lines.append(f"👑 Главные (из настроек сервера): {len(cfg.admin_ids)}")
    if helpers:
        lines.append("\n<b>Помощники:</b>")
        for h in helpers:
            u = f" · @{escape(h['username'])}" if h["username"] else ""
            name = escape(h["name"]) if h["name"] else "ещё не заходил в бота"
            lines.append(f"• <code>{h['user_id']}</code> — {name}{u}")
    else:
        lines.append("\nПомощников пока нет.")
    rows = [[btn("➕ Добавить по ID", "q_adm", n=page)]]
    for h in helpers:
        rows.append([btn(f"❌ Убрать {h['name'] or h['user_id']}", "adm_del", h["user_id"], page)])
    rows.append([btn("⬅️ Назад", "home", n=page)])
    return "\n".join(lines), kb(*rows)


TOKEN_RE = re.compile(r"<tg-emoji[^>]*>.*?</tg-emoji>|\S+", re.S)


def tpl_screen(db: Database, page: int):
    custom = bool(db.get_setting("card_template"))
    icons = get_icons(db)
    labels = "\n".join(f"<code>{{{k}}}</code> — {v}" for k, v in PLACEHOLDERS.items())
    text = (
        "🎨 <b>Оформление карточки</b>\n\n"
        f"Сейчас: <b>{'свой шаблон' if custom else 'стандартный шаблон'}</b>\n"
        "\n"
        "<b>Как сделать своё оформление:</b>\n"
        "1. Нажми «📄 Текущий шаблон» — бот пришлёт его, скопируй.\n"
        "2. Нажми «✏️ Задать шаблон» и отправь свою версию: любые эмодзи (и премиум), "
        "<b>жирный</b>, <i>курсив</i>, цитаты.\n"
        "3. Вместо данных игрока пиши метки в фигурных скобках:\n\n"
        f"{labels}"
    )
    rows = [
        [btn("✏️ Задать шаблон", "q_tpl", n=page), btn("📄 Текущий шаблон", "tpl_show", n=page)],
        [btn("👁 Предпросмотр", "tpl_prev", n=page)],
    ]
    if custom or db.get_setting("kv_icons"):
        rows.append([btn("♻️ Вернуть стандартное оформление", "tpl_reset", n=page)])
    rows.append([btn("⬅️ Назад", "home", n=page)])
    return text, kb(*rows)


PROMPTS = {
    "q_kv": "⚔️ Введи очки <b>{nick}</b> {war} — одним числом.\n0 — не участвовал.",
    "q_name": "👤 Отправь имя в Telegram для <b>{nick}</b>.\n«-» — убрать имя.",
    "q_tg": "🔗 Отправь юз в Telegram для <b>{nick}</b>, например <code>@pashka</code>.\n«-» — убрать.",
    "q_pic": "🖼 Отправь картинку для карточки <b>{nick}</b> — скрин профиля из игры, <b>как фото</b>.\n«-» — убрать картинку.",
    "q_nick": "✏️ Отправь новый игровой ник для <b>{nick}</b>.",
    "q_warn": "⚠️ Напиши причину предупреждения для <b>{nick}</b>.",
    "q_add": ("➕ Отправь ники игроков, каждый с новой строки.\n"
              "Можно сразу с именем и юзом:\n<code>Shaman | Паша | @pashka\nDragonSlayer\nМага Огня | Маша</code>\n\n"
              "Карточки появятся как черновики — проверишь и опубликуешь."),
    "q_tpl": ("✏️ Отправь шаблон карточки <b>одним сообщением</b> — так, как карточка должна выглядеть.\n\n"
              "Вместо данных — метки: <code>{ник}</code>, <code>{телеграм}</code>, <code>{кв_история}</code> и т.д. "
              "(список — на экране оформления).\n\n"
              "Карточки не изменятся в ветке, пока не нажмёшь «📤 Опубликовать все черновики»."),
    "q_icons": ("🎯 Отправь <b>3 эмодзи через пробел</b> для истории КВ:\n"
                "участвовал · не участвовал · КВ идёт.\n\nНапример: ✅ ❌ ⏳ (премиум-эмодзи тоже можно)"),
    "q_adm": ("👮 Отправь Telegram ID будущего админа — число, например <code>512345678</code>.\n"
              "Можно сразу несколько, каждый с новой строки, и подписать имя:\n"
              "<code>512345678 Дима\n698765432 Саша</code>\n\n"
              "Свой ID человек узнает, написав этому боту /start."),
    "q_bulk": ("📝 Отправь очки КВ списком, каждый игрок с новой строки:\n"
               "<code>Shaman 2100\nDragonSlayer 1850\nМага Огня 0</code>"),
}


# ---------------------------------------------------------------- вход в панель

@router.message(CommandStart())
@router.message(Command("menu", "cancel"))
async def open_panel(message: Message, command: CommandObject, state: FSMContext,
                     bot: Bot, db: Database, cfg: Config):
    await state.clear()
    user = message.from_user
    if db.is_bot_admin(user.id):  # обновим имя помощника в списке
        db.add_bot_admin(user.id, full_name(user), user.username)
    if not await is_admin(bot, db, cfg, user.id):
        await message.answer(HELP)
        await message.answer(f"Твой Telegram ID: <code>{user.id}</code>")
        return
    text, markup = main_screen(db, 0, is_owner(cfg, user.id))
    await message.answer(text, reply_markup=markup)


# ---------------------------------------------------------------- кнопки

@router.callback_query(Cb.filter())
async def on_button(cb: CallbackQuery, callback_data: Cb, state: FSMContext,
                    bot: Bot, db: Database, cfg: Config):
    try:
        await handle_button(cb, callback_data, state, bot, db, cfg)
    except Exception:
        log.exception("Ошибка кнопки %s", callback_data)
        await state.clear()
        try:
            await cb.answer("⚠️ Что-то пошло не так. Открой /menu заново.", show_alert=True)
        except Exception:
            pass


async def handle_button(cb: CallbackQuery, callback_data: Cb, state: FSMContext,
                        bot: Bot, db: Database, cfg: Config):
    if not await is_admin(bot, db, cfg, cb.from_user.id):
        await cb.answer("Только для админов клана.", show_alert=True)
        return

    a, pid, page = callback_data.a, callback_data.p, callback_data.n
    chat_id = cb.message.chat.id
    toast = None

    if a == "noop":
        await cb.answer()
        return

    if not a.startswith("q_"):
        await state.clear()  # любая навигация отменяет незаконченный ввод

    owner = is_owner(cfg, cb.from_user.id)
    if (a.startswith("adm") or a == "q_adm") and not owner:
        await cb.answer("Управлять админами может только главный админ.", show_alert=True)
        return

    if a == "home":
        text, markup = main_screen(db, page, owner)
        await show(bot, chat_id, cb.message, text, markup)

    elif a in ("pl", "next"):
        if a == "next":
            war = db.current_war()
            nxt = next_missing(db, war.id, pid) if war else None
            if nxt is None:
                await cb.answer("Все игроки уже записаны 👍", show_alert=True)
                return
            pid = nxt
        await open_player(bot, chat_id, cb.message, db, cfg, pid, page)

    elif a.startswith("q_"):
        await ask(cb, state, bot, db, a, pid, page)

    elif a == "pub":
        if not db.thread_id:
            await cb.answer("Ветка не настроена: напиши /setup в группе клана.", show_alert=True)
            return
        ok = await publish_card(bot, db, cfg, pid, media_changed=True)
        await safe_publish_warnings(bot, db, cfg)
        toast = "📤 Опубликовано в ветке" if ok else "Не получилось опубликовать"
        await open_player(bot, chat_id, cb.message, db, cfg, pid, page,
                          note="📤 <b>Опубликовано!</b>" if ok else "")

    elif a == "pub_all":
        if not db.thread_id:
            await cb.answer("Ветка не настроена: напиши /setup в группе клана.", show_alert=True)
            return
        ids = [p.id for p in db.list_players() if p.dirty]
        toast = f"Публикую {len(ids)}…"
        asyncio.create_task(publish_bg(bot, db, cfg, chat_id, ids))

    elif a == "warn":
        text, markup = warn_screen(db, cfg, pid, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "unwarn":
        if db.remove_last_warning(pid):
            db.set_dirty(pid)
            toast = "Последнее предупреждение снято"
        text, markup = warn_screen(db, cfg, pid, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "del":
        p = db.get_player(pid)
        text = (f"🗑 Удалить <b>{escape(p.nick)}</b> из клана?\n\n"
                f"Карточка исчезнет из ветки. История КВ сохранится — "
                f"если игрок вернётся, добавь его снова с тем же ником.")
        markup = kb([btn("✅ Да, удалить", "del_ok", pid, page), btn("Отмена", "pl", pid, page)])
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "del_ok":
        p = db.get_player(pid)
        if p:
            await delete_card(bot, db, p)
            db.deactivate(pid)
            await safe_publish_warnings(bot, db, cfg)
            toast = f"{p.nick} удалён"
        text, markup = main_screen(db, page, owner)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "adm":
        text, markup = admins_screen(db, cfg, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "adm_del":
        db.remove_bot_admin(pid)
        toast = "Админ убран"
        text, markup = admins_screen(db, cfg, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "kv":
        text, markup = kv_screen(db, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "kv_new":
        if not db.current_war():
            war = db.create_war(kv.default_title(db))
            toast = f"Начата {war.title}"
        text, markup = kv_screen(db, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "kv_end":
        war = db.current_war()
        if not war:
            await cb.answer("КВ уже завершена.", show_alert=True)
            return
        text = (f"🏁 Завершить <b>{escape(war.title)}</b>?\n\n"
                f"Кто без очков — получит «❌ не участвовал». "
                f"Карточки всех игроков в ветке сразу обновятся.")
        markup = kb([btn("✅ Да, завершить", "kv_end_ok", n=page), btn("Отмена", "kv", n=page)])
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "kv_end_ok":
        war = db.current_war()
        if war:
            text, ids = kv.end_war_and_summarize(db, war)
            asyncio.create_task(publish_bg(bot, db, cfg, chat_id, ids, quiet=True))
        else:
            text = "КВ уже завершена."
        await show(bot, chat_id, cb.message, text, kb([btn("⬅️ В меню", "home", n=page)]))

    elif a == "wsum":
        text = ("👁 Так сводка выглядит (она закреплена в ветке и обновляется при каждой публикации):"
                + SEPARATOR + render_warnings_summary(db, cfg))
        markup = kb([btn("📤 Обновить в ветке сейчас", "wsum_pub", n=page)], [btn("⬅️ Назад", "home", n=page)])
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "wsum_pub":
        if not db.thread_id:
            await cb.answer("Ветка не настроена: напиши /setup в группе клана.", show_alert=True)
            return
        await safe_publish_warnings(bot, db, cfg)
        toast = "📤 Сводка обновлена в ветке"

    elif a == "tpl":
        text, markup = tpl_screen(db, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "tpl_show":
        icons = get_icons(db)
        await bot.send_message(chat_id, get_template(db))
        toast = "Шаблон отправлен ниже — скопируй и поправь"
        text, markup = tpl_screen(db, page)
        await show(bot, chat_id, None, text, markup)

    elif a == "tpl_prev":
        players = db.list_players()
        if not players:
            await cb.answer("Сначала добавь хотя бы одного игрока.", show_alert=True)
            return
        await show_preview(bot, chat_id, cb.message, db, cfg, players[0].id, page)

    elif a == "tpl_reset":
        db.set_setting("card_template", "")
        db.set_setting("kv_icons", "")
        db.mark_all_dirty()
        toast = "Стандартное оформление возвращено"
        text, markup = tpl_screen(db, page)
        await show(bot, chat_id, cb.message, text, markup)

    elif a == "kv_hist":
        await show(bot, chat_id, cb.message, kv.history_text(db), kb([btn("⬅️ Назад", "kv", n=page)]))

    await cb.answer(toast)


async def open_player(bot: Bot, chat_id: int, old: Message | None, db: Database, cfg: Config,
                      pid: int, page: int, note: str = "") -> None:
    screen = player_screen(db, cfg, pid, page, note)
    if not screen:
        text, markup = main_screen(db, page)
        await show(bot, chat_id, old, "Игрок не найден.\n\n" + text, markup)
        return
    text, markup, photo = screen
    await show(bot, chat_id, old, text, markup, photo)


async def show_preview(bot: Bot, chat_id: int, old: Message | None, db: Database, cfg: Config,
                       pid: int, page: int, note: str = "") -> None:
    p = db.get_player(pid)
    header = (note + "\n" if note else "") + f"👁 Так будет выглядеть карточка ({escape(p.nick)}):" + SEPARATOR
    limit = (CAPTION_LIMIT if p.photo_id else 4096) - visible_len(header)
    text = header + build_card(db, cfg, p, limit)
    rows = []
    if any(x.dirty for x in db.list_players()):
        rows.append([btn("📤 Опубликовать все черновики", "pub_all", n=page)])
    rows.append([btn("🎨 К оформлению", "tpl", n=page), btn("⬅️ В меню", "home", n=page)])
    try:
        await show(bot, chat_id, old, text, kb(*rows), p.photo_id)
    except TelegramBadRequest as e:
        await show(bot, chat_id, old,
                   f"⚠️ Telegram не принял карточку: <code>{escape(str(e))}</code>\n"
                   "Проверь шаблон или верни стандартное оформление.",
                   kb([btn("🎨 К оформлению", "tpl", n=page)]))


async def publish_bg(bot: Bot, db: Database, cfg: Config, chat_id: int, ids: list[int],
                     quiet: bool = False) -> None:
    n = await publish_many(bot, db, cfg, ids)
    await safe_publish_warnings(bot, db, cfg)
    if not quiet:
        await bot.send_message(chat_id, f"📤 Опубликовано карточек: {n}",
                               reply_markup=kb([btn("⬅️ В меню", "home")]))


async def ask(cb: CallbackQuery, state: FSMContext, bot: Bot, db: Database,
              field: str, pid: int, page: int) -> None:
    nick = war_title = ""
    if pid:
        p = db.get_player(pid)
        if not p:
            await cb.answer("Игрок не найден", show_alert=True)
            return
        nick = escape(p.nick)
    if field == "q_kv":
        war = db.current_war()
        war_title = (f"в КВ «{escape(war.title)}»" if war
                     else f"(КВ сейчас не идёт — начнётся новая «{escape(kv.default_title(db))}»)")
    # replace, а не format: в подсказках есть примеры меток в фигурных скобках
    text = PROMPTS[field].replace("{nick}", nick).replace("{war}", war_title)
    if field in ("q_tpl", "q_icons"):
        back = btn("✖️ Отмена", "tpl", n=page)
    elif field == "q_adm":
        back = btn("✖️ Отмена", "adm", n=page)
    elif pid:
        back = btn("✖️ Отмена", "pl", pid, page)
    else:
        back = btn("✖️ Отмена", "home", n=page)
    msg_id = await show(bot, cb.message.chat.id, cb.message, text, kb([back]))
    await state.set_state(Input.waiting)
    await state.update_data(f=field, p=pid, n=page, prompt=msg_id)


# ---------------------------------------------------------------- ввод данных

@router.message(Input.waiting, lambda m: not (m.text or "").startswith("/"))
async def on_input(message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config):
    try:
        await handle_input(message, state, bot, db, cfg)
    except Exception:
        log.exception("Ошибка при вводе")
        await state.clear()
        await message.answer("⚠️ Что-то пошло не так, ввод отменён. Открой /menu заново.")


async def handle_input(message: Message, state: FSMContext, bot: Bot, db: Database, cfg: Config):
    if not await is_admin(bot, db, cfg, message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    field, pid, page = data.get("f"), data.get("p", 0), data.get("n", 0)
    text = (message.text or "").strip()
    chat_id = message.chat.id

    async def done(screen_text_note: str | None = None, to_main: bool = False, extra: str = ""):
        await state.clear()
        try:
            await bot.delete_message(chat_id, data.get("prompt"))
        except (TelegramBadRequest, TypeError):
            pass
        if to_main:
            t, m = main_screen(db, page, is_owner(cfg, message.from_user.id))
            await show(bot, chat_id, None, (extra + "\n\n" if extra else "") + t, m)
        else:
            await open_player(bot, chat_id, None, db, cfg, pid, page, note=screen_text_note or "")

    # --- массовые действия ---
    if field == "q_add":
        lines = [l for l in text.splitlines() if l.strip()]
        if not lines:
            await message.answer("Пришли ники текстом, каждый с новой строки.")
            return
        created, errors = 0, []
        for line in lines:
            item = parse_add_line(line)
            if item.error or len(item.nick) > 40:
                errors.append(escape(line.strip()))
                continue
            p, is_new = db.add_player(item.nick)
            if item.name is not None or item.username is not None:
                db.update_tg_info(p.id, item.name if item.name is not None else p.tg_name,
                                  item.username if item.username is not None else p.tg_username)
            db.set_dirty(p.id)
            created += is_new
        extra = f"➕ Добавлено новых: {created}"
        if errors:
            extra += "\n⚠️ Не понял строки: " + "; ".join(errors)
        await done(to_main=True, extra=extra)
        return

    if field == "q_bulk":
        lines = text.splitlines()
        war = db.current_war() or db.create_war(kv.default_title(db))
        updated, unknown, bad = await kv.apply_lines(db, war.id, lines)
        for i in updated:
            db.set_dirty(i)
        extra = f"{escape(war.title)}: " + kv.report(len(updated), unknown, bad)
        if updated:
            extra += "\n📝 Карточки обновлены как черновики — опубликуй их кнопкой ниже."
        await done(to_main=True, extra=extra)
        return

    # --- админы ---
    if field == "q_adm":
        if not is_owner(cfg, message.from_user.id):
            await state.clear()
            return
        added, bad = [], []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            uid, _, name = line.partition(" ")
            if not uid.isdigit() or not (5 <= len(uid) <= 15):
                bad.append(escape(line))
                continue
            name = " ".join(name.split())[:64] or None
            db.add_bot_admin(int(uid), name, None)
            added.append((int(uid), name))
        if not added:
            await message.answer("Не нашёл ни одного ID. Пришли число, например <code>512345678</code>.")
            return
        notes = []
        for uid, name in added:
            try:  # получится, только если человек уже писал боту
                await bot.send_message(uid, "👮 Тебе выдали права админа бота клана. Напиши /menu, чтобы открыть панель.")
                notes.append(f"✅ <code>{uid}</code> {escape(name or '')} — уведомлён")
            except Exception:
                notes.append(f"✅ <code>{uid}</code> {escape(name or '')} — добавлен; пусть напишет боту /menu")
        if bad:
            notes.append("⚠️ Не понял строки: " + "; ".join(bad))
        await state.clear()
        try:
            await bot.delete_message(chat_id, data.get("prompt"))
        except (TelegramBadRequest, TypeError):
            pass
        t, m = admins_screen(db, cfg, page)
        await show(bot, chat_id, None, "\n".join(notes) + "\n\n" + t, m)
        return

    # --- оформление ---
    if field == "q_tpl":
        if not (message.text or message.caption):
            await message.answer("Пришли шаблон текстом (без картинки).")
            return
        template = message.html_text
        if visible_len(template) > 800:
            await message.answer("Шаблон слишком длинный: подпись к фото в Telegram — максимум 1024 символа, "
                                 "а ещё нужно место для данных. Сократи до ~800 символов.")
            return
        unknown = sorted({m.strip().lower() for m in re.findall(r"\{([^{}\n]{1,40})\}", template)}
                         - set(PLACEHOLDERS))
        db.set_setting("card_template", template)
        db.mark_all_dirty()
        note = "🎨 <b>Шаблон сохранён.</b> В ветке карточки обновятся после «📤 Опубликовать все черновики»."
        if unknown:
            note += "\n⚠️ Неизвестные метки (останутся как есть): " + ", ".join(escape(u) for u in unknown)
        if "{ник}" not in template.lower():
            note += "\n⚠️ В шаблоне нет метки {ник}."
        await state.clear()
        players = db.list_players()
        if players:
            await show_preview(bot, chat_id, None, db, cfg, players[0].id, page, note)
        else:
            t, m = tpl_screen(db, page)
            await show(bot, chat_id, None, note + "\n\n" + t, m)
        return

    if field == "q_icons":
        tokens = TOKEN_RE.findall(message.html_text or "")
        if len(tokens) != 3:
            await message.answer("Нужно ровно 3 эмодзи через пробел, например: ✅ ❌ ⏳")
            return
        db.set_setting("kv_icons", "\n".join(tokens))
        db.mark_all_dirty()
        await state.clear()
        t, m = tpl_screen(db, page)
        await show(bot, chat_id, None, "🎯 Значки сохранены.\n\n" + t, m)
        return

    # --- поля конкретного игрока ---
    p = db.get_player(pid)
    if not p:
        await state.clear()
        await message.answer("Игрок не найден. /menu")
        return

    note = "✅ Сохранено"
    if field == "q_kv":
        digits = text.replace(" ", "")
        if not digits.isdigit():
            await message.answer("Нужно число, например <code>2100</code>. Или нажми «Отмена».")
            return
        war = db.current_war()
        if not war:
            war = db.create_war(kv.default_title(db))
            note = f"⚔️ Начата {escape(war.title)}\n✅ Очки записаны"
        db.set_result(war.id, p.id, int(digits))

    elif field == "q_name":
        db.update_tg_info(p.id, None if text == "-" else " ".join(text.split())[:64] or None, p.tg_username)

    elif field == "q_tg":
        if text == "-":
            username = None
        else:
            username = normalize_username(text)
            if not username:
                await message.answer("Это не похоже на юз Telegram. Пример: <code>@pashka</code>")
                return
        db.update_tg_info(p.id, p.tg_name, username)

    elif field == "q_pic":
        if message.photo:
            db.set_photo(p.id, message.photo[-1].file_id)
        elif text == "-":
            db.set_photo(p.id, None)
        elif message.document:
            await message.answer("Картинка пришла файлом. Отправь её как обычное фото (со сжатием).")
            return
        else:
            await message.answer("Отправь картинку как фото или «-», чтобы убрать.")
            return

    elif field == "q_nick":
        new_nick = clean_nick(text)
        if not new_nick or len(new_nick) > 40:
            await message.answer("Пришли ник текстом (до 40 символов).")
            return
        if not db.rename(p.id, new_nick):
            await message.answer("Такой ник уже есть у другого игрока. Пришли другой.")
            return

    elif field == "q_warn":
        if not text:
            await message.answer("Напиши причину текстом.")
            return
        db.add_warning(p.id, text[:200])
        n = len(db.list_warnings(p.id))
        note = f"⚠️ Предупреждение выдано ({n}/{cfg.warn_limit})"
        if n >= cfg.warn_limit:
            note += "\n🔴 Достигнут лимит предупреждений"

    else:
        await state.clear()
        return

    db.set_dirty(p.id)
    await done(note)

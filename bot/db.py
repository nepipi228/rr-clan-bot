"""Хранилище на SQLite: игроки, клановые войны, настройки."""
import os
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS players (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nick        TEXT NOT NULL,
    nick_key    TEXT NOT NULL UNIQUE,      -- ник в нижнем регистре, для поиска
    tg_id       INTEGER UNIQUE,
    tg_name     TEXT,
    tg_username TEXT,
    photo_id    TEXT,                      -- file_id аватарки
    message_id  INTEGER,                   -- id карточки в ветке
    has_photo   INTEGER NOT NULL DEFAULT 0,-- карточка отправлена как фото
    joined_at   TEXT NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS wars (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at   TEXT
);

CREATE TABLE IF NOT EXISTS war_results (
    war_id    INTEGER NOT NULL REFERENCES wars(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    points    INTEGER NOT NULL,
    PRIMARY KEY (war_id, player_id)
);

CREATE TABLE IF NOT EXISTS warnings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    player_id  INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_admins (
    user_id   INTEGER PRIMARY KEY,
    name      TEXT,
    username  TEXT,
    added_at  TEXT NOT NULL
);

-- задел под отзывы (этап 2)
CREATE TABLE IF NOT EXISTS reviews (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    author_id  INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    target_id  INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


# стилизованные «маленькие заглавные» → обычные буквы (ǫ генераторы ставят вместо q)
_SMALL_CAPS = dict(zip(
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫǪʀꜱᴛᴜᴠᴡʏᴢ",
    "abcdefghijklmnopqqrstuvwyz",
))


def nick_key(nick: str) -> str:
    """Ключ для поиска ника: без стилизации, диакритики (Č→c, Ó→o, ё→е) и регистра.
    Поэтому «cg kqcher» находит «Čɢ ᴋǫᴄʜᴇʀ», а «серегазабивная» — «Серёгазабивная»."""
    text = "".join(_SMALL_CAPS.get(ch, ch) for ch in nick)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.split()).casefold()


@dataclass
class Player:
    id: int
    nick: str
    tg_id: int | None
    tg_name: str | None
    tg_username: str | None
    photo_id: str | None
    message_id: int | None
    has_photo: bool
    joined_at: str
    active: bool
    dirty: bool = False   # есть изменения, не опубликованные в ветке

    @classmethod
    def from_row(cls, r: sqlite3.Row) -> "Player":
        return cls(
            id=r["id"], nick=r["nick"], tg_id=r["tg_id"], tg_name=r["tg_name"],
            tg_username=r["tg_username"], photo_id=r["photo_id"], message_id=r["message_id"],
            has_photo=bool(r["has_photo"]), joined_at=r["joined_at"], active=bool(r["active"]),
            dirty=bool(r["dirty"]),
        )


@dataclass
class War:
    id: int
    title: str
    started_at: str
    ended_at: str | None


@dataclass
class Warning:
    id: int
    reason: str
    created_at: str


@dataclass
class HistoryItem:
    war_id: int
    title: str
    points: int
    finished: bool


@dataclass
class WarStats:
    wars_total: int      # сколько завершённых войн застал игрок
    participated: int    # в скольких набрал > 0
    total_points: int
    best_points: int
    best_title: str | None

    @property
    def avg(self) -> int:
        return round(self.total_points / self.participated) if self.participated else 0

    @property
    def pct(self) -> int:
        return round(100 * self.participated / self.wars_total) if self.wars_total else 0


class Database:
    def __init__(self, path: str):
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(players)")}
        if "dirty" not in cols:
            self.conn.execute("ALTER TABLE players ADD COLUMN dirty INTEGER NOT NULL DEFAULT 0")
        # пересчёт ключей поиска (если правило нормализации ников поменялось)
        for r in self.conn.execute("SELECT id, nick, nick_key FROM players").fetchall():
            key = nick_key(r["nick"])
            if key != r["nick_key"]:
                try:
                    self.conn.execute("UPDATE players SET nick_key = ? WHERE id = ?", (key, r["id"]))
                except sqlite3.IntegrityError:
                    pass

    # ---------- настройки ----------
    def get_setting(self, key: str) -> str | None:
        r = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else None

    def set_setting(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        self.conn.commit()

    @property
    def group_id(self) -> int | None:
        v = self.get_setting("group_id")
        return int(v) if v else None

    @property
    def thread_id(self) -> int | None:
        v = self.get_setting("thread_id")
        return int(v) if v else None

    # ---------- игроки ----------
    def _one(self, sql: str, args=()) -> Player | None:
        r = self.conn.execute(sql, args).fetchone()
        return Player.from_row(r) if r else None

    def get_player(self, player_id: int) -> Player | None:
        return self._one("SELECT * FROM players WHERE id = ?", (player_id,))

    def find_by_nick(self, nick: str, include_inactive: bool = False) -> Player | None:
        sql = "SELECT * FROM players WHERE nick_key = ?"
        if not include_inactive:
            sql += " AND active = 1"
        return self._one(sql, (nick_key(nick),))

    def find_by_tg(self, tg_id: int) -> Player | None:
        return self._one("SELECT * FROM players WHERE tg_id = ? AND active = 1", (tg_id,))

    def find_by_username(self, username: str) -> Player | None:
        return self._one(
            "SELECT * FROM players WHERE lower(tg_username) = lower(?) AND active = 1",
            (username.lstrip("@"),),
        )

    def list_players(self) -> list[Player]:
        rows = self.conn.execute("SELECT * FROM players WHERE active = 1 ORDER BY id").fetchall()
        return [Player.from_row(r) for r in rows]

    def add_player(self, nick: str) -> tuple[Player, bool]:
        """Возвращает (игрок, создан_ли_новый). Удалённого ранее игрока возвращает в клан."""
        nick = " ".join(nick.split())
        existing = self.find_by_nick(nick, include_inactive=True)
        if existing:
            if existing.active:
                return existing, False
            self.conn.execute(
                "UPDATE players SET active = 1, joined_at = ?, message_id = NULL WHERE id = ?",
                (now_iso(), existing.id),
            )
            self.conn.commit()
            return self.get_player(existing.id), True
        cur = self.conn.execute(
            "INSERT INTO players(nick, nick_key, joined_at) VALUES(?, ?, ?)",
            (nick, nick_key(nick), now_iso()),
        )
        self.conn.commit()
        return self.get_player(cur.lastrowid), True

    def link_tg(self, player_id: int, tg_id: int, name: str, username: str | None) -> None:
        # если этот tg был привязан к удалённому игроку — отвязываем
        self.conn.execute("UPDATE players SET tg_id = NULL WHERE tg_id = ? AND id != ?", (tg_id, player_id))
        self.conn.execute(
            "UPDATE players SET tg_id = ?, tg_name = ?, tg_username = ? WHERE id = ?",
            (tg_id, name, username, player_id),
        )
        self.conn.commit()

    def unlink_tg(self, player_id: int) -> None:
        self.conn.execute(
            "UPDATE players SET tg_id = NULL, tg_name = NULL, tg_username = NULL, photo_id = NULL "
            "WHERE id = ?", (player_id,),
        )
        self.conn.commit()

    def update_tg_info(self, player_id: int, name: str, username: str | None) -> None:
        self.conn.execute(
            "UPDATE players SET tg_name = ?, tg_username = ? WHERE id = ?", (name, username, player_id)
        )
        self.conn.commit()

    def set_photo(self, player_id: int, photo_id: str | None) -> None:
        self.conn.execute("UPDATE players SET photo_id = ? WHERE id = ?", (photo_id, player_id))
        self.conn.commit()

    def set_message(self, player_id: int, message_id: int | None, has_photo: bool) -> None:
        self.conn.execute(
            "UPDATE players SET message_id = ?, has_photo = ? WHERE id = ?",
            (message_id, int(has_photo), player_id),
        )
        self.conn.commit()

    def set_dirty(self, player_id: int, dirty: bool = True) -> None:
        self.conn.execute("UPDATE players SET dirty = ? WHERE id = ?", (int(dirty), player_id))
        self.conn.commit()

    def mark_all_dirty(self) -> None:
        self.conn.execute("UPDATE players SET dirty = 1 WHERE active = 1")
        self.conn.commit()

    # ---------- помощники-админы ----------
    def add_bot_admin(self, user_id: int, name: str, username: str | None) -> None:
        self.conn.execute(
            "INSERT INTO bot_admins(user_id, name, username, added_at) VALUES(?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET name = COALESCE(excluded.name, name), "
            "username = COALESCE(excluded.username, username)",
            (user_id, name, username, now_iso()),
        )
        self.conn.commit()

    def remove_bot_admin(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM bot_admins WHERE user_id = ?", (user_id,))
        self.conn.commit()

    def list_bot_admins(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM bot_admins ORDER BY added_at").fetchall()

    def is_bot_admin(self, user_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM bot_admins WHERE user_id = ?", (user_id,)).fetchone() is not None

    # ---------- предупреждения ----------
    def add_warning(self, player_id: int, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO warnings(player_id, reason, created_at) VALUES(?, ?, ?)",
            (player_id, reason, now_iso()),
        )
        self.conn.commit()

    def list_warnings(self, player_id: int) -> list[Warning]:
        rows = self.conn.execute(
            "SELECT * FROM warnings WHERE player_id = ? ORDER BY id", (player_id,)
        ).fetchall()
        return [Warning(r["id"], r["reason"], r["created_at"]) for r in rows]

    def remove_last_warning(self, player_id: int) -> bool:
        r = self.conn.execute(
            "SELECT id FROM warnings WHERE player_id = ? ORDER BY id DESC LIMIT 1", (player_id,)
        ).fetchone()
        if not r:
            return False
        self.conn.execute("DELETE FROM warnings WHERE id = ?", (r["id"],))
        self.conn.commit()
        return True

    def rename(self, player_id: int, new_nick: str) -> bool:
        new_nick = " ".join(new_nick.split())
        other = self.find_by_nick(new_nick, include_inactive=True)
        if other and other.id != player_id:
            return False
        self.conn.execute(
            "UPDATE players SET nick = ?, nick_key = ? WHERE id = ?",
            (new_nick, nick_key(new_nick), player_id),
        )
        self.conn.commit()
        return True

    def deactivate(self, player_id: int) -> None:
        self.conn.execute(
            "UPDATE players SET active = 0, message_id = NULL WHERE id = ?", (player_id,)
        )
        self.conn.commit()

    # ---------- клановые войны ----------
    @staticmethod
    def _war(r) -> War | None:
        return War(r["id"], r["title"], r["started_at"], r["ended_at"]) if r else None

    def current_war(self) -> War | None:
        return self._war(self.conn.execute(
            "SELECT * FROM wars WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone())

    def last_finished_war(self) -> War | None:
        return self._war(self.conn.execute(
            "SELECT * FROM wars WHERE ended_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone())

    def get_war(self, war_id: int) -> War | None:
        return self._war(self.conn.execute("SELECT * FROM wars WHERE id = ?", (war_id,)).fetchone())

    def list_wars(self, limit: int = 10) -> list[War]:
        rows = self.conn.execute("SELECT * FROM wars ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._war(r) for r in rows]

    def next_war_number(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS c FROM wars").fetchone()["c"] + 1

    def create_war(self, title: str) -> War:
        cur = self.conn.execute(
            "INSERT INTO wars(title, started_at) VALUES(?, ?)", (title, now_iso())
        )
        self.conn.commit()
        return self.get_war(cur.lastrowid)

    def end_war(self, war_id: int) -> None:
        """Закрывает войну; активным игрокам без результата ставит 0 (не участвовал)."""
        self.conn.execute(
            "INSERT OR IGNORE INTO war_results(war_id, player_id, points) "
            "SELECT ?, id, 0 FROM players WHERE active = 1",
            (war_id,),
        )
        self.conn.execute("UPDATE wars SET ended_at = ? WHERE id = ?", (now_iso(), war_id))
        self.conn.commit()

    def set_result(self, war_id: int, player_id: int, points: int) -> None:
        self.conn.execute(
            "INSERT INTO war_results(war_id, player_id, points) VALUES(?, ?, ?) "
            "ON CONFLICT(war_id, player_id) DO UPDATE SET points = excluded.points",
            (war_id, player_id, points),
        )
        self.conn.commit()

    def get_result(self, war_id: int, player_id: int) -> int | None:
        r = self.conn.execute(
            "SELECT points FROM war_results WHERE war_id = ? AND player_id = ?", (war_id, player_id)
        ).fetchone()
        return r["points"] if r else None

    def war_results(self, war_id: int) -> list[tuple[Player, int]]:
        rows = self.conn.execute(
            "SELECT p.*, r.points AS pts FROM war_results r JOIN players p ON p.id = r.player_id "
            "WHERE r.war_id = ? ORDER BY r.points DESC, p.nick_key",
            (war_id,),
        ).fetchall()
        return [(Player.from_row(r), r["pts"]) for r in rows]

    def player_history(self, player_id: int, limit: int) -> list[HistoryItem]:
        rows = self.conn.execute(
            "SELECT w.id, w.title, w.ended_at, r.points FROM war_results r "
            "JOIN wars w ON w.id = r.war_id WHERE r.player_id = ? ORDER BY w.id DESC LIMIT ?",
            (player_id, limit),
        ).fetchall()
        return [HistoryItem(r["id"], r["title"], r["points"], r["ended_at"] is not None) for r in rows]

    def player_stats(self, player_id: int) -> WarStats:
        r = self.conn.execute(
            "SELECT COUNT(*) AS total, "
            "       SUM(CASE WHEN r.points > 0 THEN 1 ELSE 0 END) AS part, "
            "       COALESCE(SUM(r.points), 0) AS pts "
            "FROM war_results r JOIN wars w ON w.id = r.war_id "
            "WHERE r.player_id = ? AND w.ended_at IS NOT NULL",
            (player_id,),
        ).fetchone()
        best = self.conn.execute(
            "SELECT r.points, w.title FROM war_results r JOIN wars w ON w.id = r.war_id "
            "WHERE r.player_id = ? AND r.points > 0 ORDER BY r.points DESC, w.id DESC LIMIT 1",
            (player_id,),
        ).fetchone()
        return WarStats(
            wars_total=r["total"] or 0,
            participated=r["part"] or 0,
            total_points=r["pts"] or 0,
            best_points=best["points"] if best else 0,
            best_title=best["title"] if best else None,
        )

    def leaderboard(self, limit: int = 15) -> list[tuple[Player, int, int]]:
        """(игрок, сумма очков, число участий) по всем завершённым войнам."""
        rows = self.conn.execute(
            "SELECT p.*, COALESCE(s.pts, 0) AS pts, COALESCE(s.part, 0) AS part "
            "FROM players p LEFT JOIN ("
            "    SELECT r.player_id, SUM(r.points) AS pts, "
            "           SUM(CASE WHEN r.points > 0 THEN 1 ELSE 0 END) AS part "
            "    FROM war_results r JOIN wars w ON w.id = r.war_id "
            "    WHERE w.ended_at IS NOT NULL GROUP BY r.player_id"
            ") s ON s.player_id = p.id "
            "WHERE p.active = 1 ORDER BY pts DESC, p.nick_key LIMIT ?",
            (limit,),
        ).fetchall()
        return [(Player.from_row(r), r["pts"], r["part"] or 0) for r in rows]

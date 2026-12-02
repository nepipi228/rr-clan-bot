import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    db_path: str
    topic_name: str
    history_size: int
    points_label: str
    warn_limit: int


def load_config() -> Config:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN не задан. Скопируйте .env.example в .env и впишите токен от @BotFather.")

    admin_ids = frozenset(
        int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip()
    )

    return Config(
        bot_token=token,
        admin_ids=admin_ids,
        db_path=os.getenv("DB_PATH", "data/clan.db"),
        topic_name=os.getenv("TOPIC_NAME", "👥 Состав клана"),
        history_size=int(os.getenv("HISTORY_SIZE", "8")),
        points_label=os.getenv("POINTS_LABEL", "очки"),
        warn_limit=int(os.getenv("WARN_LIMIT", "3")),
    )

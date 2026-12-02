#!/usr/bin/env bash
# Первичная установка бота на чистый Ubuntu/Debian сервер. Запускать от root:
#   bash install.sh https://github.com/<you>/rr-clan-bot.git
set -euo pipefail

REPO="${1:?Укажите адрес репозитория: bash install.sh https://github.com/<you>/rr-clan-bot.git}"
APP=/home/bot/rr-clan-bot

apt-get update
apt-get install -y git python3 python3-venv

id bot &>/dev/null || useradd -m -s /bin/bash bot

if [ ! -d "$APP" ]; then
  sudo -u bot git clone "$REPO" "$APP"
fi

cd "$APP"
sudo -u bot python3 -m venv .venv
sudo -u bot .venv/bin/pip install -r requirements.txt

if [ ! -f .env ]; then
  sudo -u bot cp .env.example .env
  echo
  echo ">>> Впишите BOT_TOKEN и ADMIN_IDS в $APP/.env, затем выполните:"
  echo "    systemctl restart rr-clan-bot"
fi

cp deploy/rr-clan-bot.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now rr-clan-bot

# разрешаем пользователю bot перезапускать сервис без пароля (нужно для автодеплоя)
echo "bot ALL=(root) NOPASSWD: /usr/bin/systemctl restart rr-clan-bot" > /etc/sudoers.d/rr-clan-bot
chmod 440 /etc/sudoers.d/rr-clan-bot

echo "Готово. Логи: journalctl -u rr-clan-bot -f"

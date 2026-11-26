#!/usr/bin/env bash
# Mane Developers - self-host deploy on a fresh Ubuntu/Debian VPS.
# Run as root (or with sudo) from the repo root:  sudo bash deploy/setup.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/mane}"
DOMAIN="${DOMAIN:-}"          # e.g. desk.manedevelopers.com (optional, for nginx server_name)
PY_BIN="${PY_BIN:-python3}"

echo "==> Installing system packages"
apt-get update -y
apt-get install -y "$PY_BIN"-venv nginx curl

echo "==> Preparing $APP_DIR"
mkdir -p "$APP_DIR"
# copy repo (excluding VCS) into place if you are not already running from there
if [ "$(pwd)" != "$APP_DIR" ]; then
  rsync -a --exclude '.git' ./ "$APP_DIR"/
fi
cd "$APP_DIR"

echo "==> Python venv + dependencies"
"$PY_BIN" -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

echo "==> Runtime directory (persistent data lives here)"
mkdir -p static/uploads
touch properties.db

echo "==> Environment file"
if [ ! -f .env ]; then
  cp deploy/env.example .env
  echo "  NOTE: edit $APP_DIR/.env and set ADMIN_EMAIL, ADMIN_PASSWORD, GOOGLE_CLIENT_ID"
fi

# systemd + nginx
cp deploy/mane.service /etc/systemd/system/mane.service
if [ -n "$DOMAIN" ]; then
  sed "s/example.com/$DOMAIN/g" deploy/nginx.conf > /etc/nginx/sites-available/mane
else
  cp deploy/nginx.conf /etc/nginx/sites-available/mane
fi
ln -sf /etc/nginx/sites-available/mane /etc/nginx/sites-enabled/mane

echo "==> Enabling services"
systemctl daemon-reload
systemctl enable --now mane
nginx -t && systemctl reload nginx

echo
echo "Done. App is served by gunicorn (127.0.0.1:8000) behind nginx."
echo "  - Logs:   systemctl status mane  |  journalctl -u mane -f"
echo "  - Restart: systemctl restart mane"
echo "  - Update: git pull && ./venv/bin/pip install -r requirements.txt && systemctl restart mane"

#!/usr/bin/env bash
# Mane Developers - self-host deploy on a fresh Ubuntu/Debian server.
#
# Written for the Oracle Always Free ARM image (Ubuntu 24.04 aarch64) but it
# does the same thing on any small VPS. Run from the repo root:
#
#     sudo bash deploy/setup.sh
#
# It is safe to run twice: everything here either checks first or overwrites
# the file it manages.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/mane}"
DOMAIN="${DOMAIN:-}"          # e.g. desk.manedevelopers.com (optional)
RUN_USER="${RUN_USER:-www-data}"
PY_BIN="${PY_BIN:-python3}"
BACKUP_DIR="$APP_DIR/backups"

echo "==> Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y "$PY_BIN"-venv nginx curl rsync cron

echo "==> Preparing $APP_DIR"
mkdir -p "$APP_DIR"
# copy repo (excluding VCS) into place if you are not already running from there
if [ "$(pwd)" != "$APP_DIR" ]; then
  rsync -a --exclude '.git' --exclude 'venv' --exclude '__pycache__' ./ "$APP_DIR"/
fi
cd "$APP_DIR"

echo "==> Python venv + dependencies"
"$PY_BIN" -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

echo "==> Runtime directories - this disk is where the data now really lives"
mkdir -p static/uploads "$BACKUP_DIR"
[ -f properties.db ] || touch properties.db

echo "==> Environment file"
if [ ! -f .env ]; then
  cp deploy/env.example .env
  echo "  EDIT THIS NOW: $APP_DIR/.env"
  echo "    ADMIN_EMAIL, ADMIN_PASSWORD, and GH_TOKEN (the off-machine copy)"
fi

# The service runs as $RUN_USER, so that user has to be able to write the
# database and the uploads - a root-owned /opt/mane is the usual reason a
# self-hosted Flask app comes up "working" and then loses every save.
chown -R "$RUN_USER":"$RUN_USER" "$APP_DIR"
# the token and the password are in .env: readable by root and the app only
chown root:"$RUN_USER" .env
chmod 640 .env

echo "==> systemd service"
cp deploy/mane.service /etc/systemd/system/mane.service

echo "==> nginx site"
if [ -n "$DOMAIN" ]; then
  sed "s/example.com/$DOMAIN/g" deploy/nginx.conf > /etc/nginx/sites-available/mane
else
  # No domain yet, so the site is reached by IP - and a block naming
  # "example.com" never matches an IP request. Ubuntu's own default site does,
  # so this one has to become the default and that one has to go.
  sed -e 's/server_name example.com;/server_name _;/' \
      -e 's/listen 80;/listen 80 default_server;/' deploy/nginx.conf \
      > /etc/nginx/sites-available/mane
  rm -f /etc/nginx/sites-enabled/default
fi
ln -sf /etc/nginx/sites-available/mane /etc/nginx/sites-enabled/mane
nginx -t

echo "==> Opening port 80 and 443 on the machine"
# Oracle's Ubuntu images ship iptables rules that accept SSH and drop the rest,
# so the cloud security list is not the only door - both have to be open, and
# this is the step that most often leaves a fresh Oracle box "unreachable".
if command -v iptables >/dev/null 2>&1; then
  for port in 80 443; do
    iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null \
      || iptables -I INPUT -p tcp --dport "$port" -j ACCEPT
  done
  apt-get install -y iptables-persistent >/dev/null 2>&1 || true
  command -v netfilter-persistent >/dev/null 2>&1 && netfilter-persistent save || true
fi
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi active; then
  ufw allow 80/tcp >/dev/null
  ufw allow 443/tcp >/dev/null
fi

echo "==> Nightly backup at 02:30, last 14 kept in $BACKUP_DIR"
CRON_LINE="30 2 * * * cd $APP_DIR && $APP_DIR/venv/bin/python deploy/nightly_backup.py >> $BACKUP_DIR/backup.log 2>&1"
( crontab -l 2>/dev/null | grep -v nightly_backup; echo "$CRON_LINE" ) | crontab -

echo "==> Starting services"
systemctl daemon-reload
systemctl enable --now mane
systemctl enable --now cron 2>/dev/null || systemctl enable --now crond 2>/dev/null || true
systemctl reload nginx

IP=$(curl -s --max-time 8 https://api.ipify.org || echo "your server's public IP")
echo
echo "Done. The desk is served by gunicorn (127.0.0.1:8000) behind nginx."
echo "  Open it:   http://$IP"
echo "  If that hangs, the cloud firewall is still shut: in Oracle, Networking"
echo "  -> VCN -> Security List -> add ingress rules for TCP 80 and TCP 443."
echo "  Logs:      journalctl -u mane -f"
echo "  Restart:   systemctl restart mane"
echo "  Update:    cd $APP_DIR && git pull && ./venv/bin/pip install -r requirements.txt"
echo "             && sudo systemctl restart mane"
echo "  Backup:    sudo $APP_DIR/venv/bin/python deploy/nightly_backup.py"

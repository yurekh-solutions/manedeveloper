#!/usr/bin/env bash
# Mane Developers on PythonAnywhere (Beginner / free account).
#
# In a Bash console on pythonanywhere.com, two commands:
#
#     cd ~ && git clone https://github.com/yurekh-solutions/manedeveloper.git mane
#     bash ~/mane/deploy/pythonanywhere.sh
#
# Then the Web tab, exactly as printed at the end. Safe to run again after a
# `git pull`: it reinstalls packages and never touches .env or the data.
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/mane}"
cd "$APP_DIR"

echo "==> Python in this console"
python3 --version

echo "==> virtualenv"
[ -d venv ] || python3 -m venv venv
./venv/bin/pip install --upgrade pip >/dev/null
./venv/bin/pip install -r requirements.txt

echo "==> data folders"
mkdir -p static/uploads
[ -f properties.db ] || touch properties.db

echo "==> .env"
if [ ! -f .env ]; then
  cp deploy/env.example .env
  # the whole Beginner account has 512 MB of disk, so a file upload has to stay
  # small here. A video is a pasted link, never an uploaded file - that is what
  # the link handling is for.
  printf '\n# the Beginner account has 512 MB of disk in total\nMAX_UPLOAD_MB=32\n' >> .env
  echo "  created .env - put your real login in it now:"
  echo "      nano .env      -> ADMIN_EMAIL, ADMIN_PASSWORD, GH_TOKEN"
fi

USER_NAME="$(whoami)"

cat <<INFO

==============================================================
 Web tab -> Add a new web app -> Manual configuration
            -> choose the SAME Python version shown above
==============================================================
  Source code:   $APP_DIR
  Virtualenv:    $APP_DIR/venv
  Static files:  URL  /static/     Directory  $APP_DIR/static

  WSGI file - click the link to it, delete everything inside,
  paste this instead, then Save:
--------------------------------------------------------------
INFO

cat <<'WSGI'
import os
import sys

HOME = os.path.expanduser("~")
APP = os.path.join(HOME, "mane")
if APP not in sys.path:
    sys.path.insert(0, APP)
os.chdir(APP)

from app import app as application
WSGI

cat <<INFO
--------------------------------------------------------------
  Then press the green Reload button and open:

      https://${USER_NAME}.pythonanywhere.com

  Blank page or a 500: open the error log link on the same Web tab
  and send me the last few lines.
INFO

# -*- coding: utf-8 -*-
"""One zip a night, kept on the server's own disk.

Cron installs this (see deploy/setup.sh), and you can run it any time:

    /opt/mane/venv/bin/python deploy/nightly_backup.py

A self-hosted disk is not thrown away the way Render threw its disk away, but
a dead volume, a bad `rm`, or an instance Oracle took back still ends the whole
desk. So every night the listings, the enquiries, the business details and the
photo files go into one zip in the exact format the /backup page restores, and
the last 14 are kept.

The zip is a second copy. The first one is the GitHub branch the app writes
continuously when GH_TOKEN is set - that one survives the machine itself.
"""
import datetime
import glob
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
KEEP = 14

sys.path.insert(0, ROOT)
os.chdir(ROOT)          # a backup stores files by their path under static/

import app             # noqa: E402  (needs the two lines above done first)


def main():
    folder = os.path.join(ROOT, "backups")
    os.makedirs(folder, exist_ok=True)
    day = datetime.date.today().strftime("%Y%m%d")
    path = os.path.join(folder, "mane-%s.zip" % day)

    # read-only: a backup must never be the thing that writes to the database
    db = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(app.DB), uri=True)
    db.row_factory = sqlite3.Row
    try:
        props, enqs, files = app.write_backup(path, db)
    finally:
        db.close()

    # readable by the app user as well, so the /backup page can restore it
    os.chmod(path, 0o644)
    size = os.path.getsize(path)

    old = sorted(glob.glob(os.path.join(folder, "mane-*.zip")))[:-KEEP]
    for stale in old:
        try:
            os.remove(stale)
        except OSError as exc:
            print("could not prune %s: %s" % (stale, exc))

    print("%s: %d listings, %d enquiries, %d files, %.1f MB -> %s"
          % (day, props, enqs, files, size / 1e6, path))
    kept = len(glob.glob(os.path.join(folder, "mane-*.zip")))
    print("backups on disk: %d (keeping the last %d)" % (kept, KEEP))


if __name__ == "__main__":
    main()

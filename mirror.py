# -*- coding: utf-8 -*-
"""Keep the desk's data in GitHub, where a restart cannot reach it.

A host without a mounted disk throws the whole filesystem away when it
restarts. The database goes with it — and a link that is already sitting in
a buyer's WhatsApp then lands on "This page is closed". The link did not
expire; the project behind it was erased.

Nothing inside the app can stop that wipe, so the app keeps a second copy
somewhere the wipe cannot reach: a branch of its own repository. That branch
holds data only — never a build, never a deploy — so writing to it costs
nothing and changes nothing on the live site:

    desk.json        every listing, every enquiry, the business details
    photos/<name>    the photos those listings use

On boot the copy is put back whenever the database comes up empty, which
brings back the exact same slugs — so the old share links work again. A few
seconds after any change the new copy is written up again.

It stays completely out of the way when it is not set up: give it a token
(GH_TOKEN with write access to the repository) and it runs; leave the token
out and every function here does nothing at all.
"""
import base64
import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SITE = "Mane Developers"

# shared between the boot restore and the background saver
STATE = {
    "ready": False,     # the saved copy has been read, so writing over it is safe
    "last": "",         # hash of the last snapshot written up
    "names": set(),     # photo names already in the branch
    "saved": "",        # when the last write went through
    "error": "",
}
LOCK = threading.Lock()


class MirrorError(Exception):
    """A GitHub call that did not go through, with the reason kept readable."""

    def __init__(self, status, detail):
        self.status = status
        self.detail = detail
        Exception.__init__(self, "HTTP %s %s" % (status, detail))


# ---------------------------------------------------------------- settings --

def _cfg():
    token = os.environ.get("GH_TOKEN", "").strip()
    repo = (os.environ.get("GH_REPO", "").strip() or "yurekh-solutions/manedeveloper")
    branch = os.environ.get("GH_BRANCH", "").strip() or "desk-data"
    api = (os.environ.get("GH_API", "").strip() or "https://api.github.com").rstrip("/")
    return token, repo.strip("/"), branch, api


def on():
    """Whether a token is set at all — without one this module is silent."""
    token, repo, _, _ = _cfg()
    return bool(token and repo.count("/") == 1)


def poll_seconds():
    """How often a change is looked for. Short: a wipe can follow a save."""
    try:
        return max(5.0, float(os.environ.get("GH_POLL", "15")))
    except ValueError:
        return 15.0


def max_mb():
    """GitHub refuses a file over 100 MB; a very large video stays on the disk.

    Photos are already shrunk to under 1 MB before they are stored, so they
    always fit. A 5 GB site video cannot go into git — it is reported instead
    of silently dropped.
    """
    try:
        return float(os.environ.get("GH_MAX_MB", "20"))
    except ValueError:
        return 20.0


# -------------------------------------------------------------------- http --

def _call(method, path, payload=None):
    token, repo, _, api = _cfg()
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(api + path, data=body, method=method)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "mane-desk-mirror")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:400].decode("utf-8", "replace") if exc.fp else ""
        raise MirrorError(exc.code, detail)
    except Exception as exc:                       # network, DNS, timeout
        raise MirrorError(0, str(exc))
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise MirrorError(0, "the answer was not json")


def _remote_file(path):
    """One file from the data branch, or None when it has never been written."""
    _, repo, branch, _ = _cfg()
    try:
        data = _call("GET", "/repos/%s/contents/%s?ref=%s"
                     % (repo, urllib.parse.quote(path), branch))
    except MirrorError as exc:
        if exc.status == 404:
            return None
        raise
    if isinstance(data, list):                     # a folder, not a file
        return None
    try:
        return base64.b64decode(data.get("content") or "")
    except (ValueError, TypeError):
        return None


def _remote_photo_names():
    _, repo, branch, _ = _cfg()
    try:
        data = _call("GET", "/repos/%s/contents/photos?ref=%s" % (repo, branch))
    except MirrorError as exc:
        if exc.status == 404:
            return []
        raise
    return [f.get("name") for f in data if f.get("name")] if isinstance(data, list) else []


# ---------------------------------------------------------------- snapshot --

def _count(db_path):
    if not os.path.exists(db_path):
        return 0
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            return conn.execute("SELECT COUNT(*) FROM properties").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def _rows(conn, table):
    cur = conn.execute("SELECT * FROM %s ORDER BY id" % table)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _media_paths(row):
    try:
        value = row.get("media") or "[]"
        return json.loads(value) if isinstance(value, str) else list(value)
    except (TypeError, ValueError):
        return []


def photos_of(snap):
    """The photo file names a snapshot needs, brand logo included."""
    names = []
    for row in snap.get("properties") or []:
        for item in _media_paths(row):
            rel = (item or {}).get("path") or ""
            if rel.startswith("uploads/") and rel[8:] not in names:
                names.append(rel[8:])
    logo = (snap.get("brand") or {}).get("logo") or ""
    if logo.startswith("uploads/") and logo[8:] not in names:
        names.append(logo[8:])
    return names


def snapshot(db_path, brand_file):
    """Everything the desk cannot afford to lose, in one json document."""
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        props = _rows(conn, "properties")
        enqs = _rows(conn, "enquiries")
    finally:
        conn.close()
    brand = {}
    if os.path.exists(brand_file):
        try:
            brand = json.load(open(brand_file, encoding="utf-8"))
        except (ValueError, OSError):
            brand = {}
    return {
        "app": SITE,
        "format": 1,
        "properties": props,
        "enquiries": enqs,
        "brand": brand,
    }


# ------------------------------------------------------------------- write --

def _commit(files, message):
    """One commit with every changed file, built on the branch as it is now."""
    token, repo, branch, _ = _cfg()
    try:
        head = _call("GET", "/repos/%s/git/ref/heads/%s" % (repo, branch))["object"]["sha"]
    except MirrorError as exc:
        if exc.status != 404:
            raise
        base = _call("GET", "/repos/%s" % repo)["default_branch"]
        start = _call("GET", "/repos/%s/git/ref/heads/%s" % (repo, base))["object"]["sha"]
        _call("POST", "/repos/%s/git/refs" % repo,
              {"ref": "refs/heads/" + branch, "sha": start})
        head = start

    base_tree = _call("GET", "/repos/%s/git/commits/%s" % (repo, head))["tree"]["sha"]
    entries = []
    for path, data in files.items():
        blob = _call("POST", "/repos/%s/git/blobs" % repo,
                     {"content": base64.b64encode(data).decode("ascii"),
                      "encoding": "base64"})["sha"]
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob})
    tree = _call("POST", "/repos/%s/git/trees" % repo,
                 {"base_tree": base_tree, "tree": entries})["sha"]
    commit = _call("POST", "/repos/%s/git/commits" % repo,
                   {"message": message, "tree": tree, "parents": [head]})["sha"]
    _call("PATCH", "/repos/%s/git/refs/heads/%s" % (repo, branch), {"sha": commit})
    return commit


def save_now(db_path, upload_dir, brand_file):
    """Write the desk up once. Returns how much went, and what was too big."""
    if not on():
        return {"written": 0, "skipped": []}
    snap = snapshot(db_path, brand_file)
    # the time of day is left out of the fingerprint: only a real change
    # counts, otherwise every look would look like news
    bare = json.dumps(snap, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha1(bare).hexdigest()

    files = {"desk.json": b""}
    skipped = []
    for name in photos_of(snap):
        if name in STATE["names"]:
            continue
        path = os.path.join(upload_dir, name)
        if not os.path.isfile(path):
            continue
        if os.path.getsize(path) > max_mb() * 1024 * 1024:
            skipped.append(name)
            continue
        with open(path, "rb") as fh:
            files["photos/" + name] = fh.read()

    if digest == STATE["last"] and len(files) == 1:
        return {"written": 0, "skipped": skipped}

    snap["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    files["desk.json"] = json.dumps(snap, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")

    _commit(files, "Desk: %d project(s), %d enquir%s"
            % (len(snap["properties"]), len(snap["enquiries"]),
               "y" if len(snap["enquiries"]) == 1 else "ies"))
    STATE["last"] = digest
    STATE["names"] |= {p[len("photos/"):] for p in files if p.startswith("photos/")}
    STATE["saved"] = snap["saved_at"]
    STATE["error"] = ""
    return {"written": len(files), "skipped": skipped}


# ----------------------------------------------------------------- restore --

def _put_rows(conn, table, rows):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
    for row in rows:
        data = {k: v for k, v in row.items() if k in cols}
        if not data:
            continue
        keys = list(data)
        conn.execute("INSERT OR REPLACE INTO %s (%s) VALUES (%s)"
                     % (table, ",".join(keys), ",".join("?" * len(keys))),
                     [data[k] for k in keys])


def pull_photos(names, upload_dir):
    """Fetch the photos that this disk does not have yet."""
    os.makedirs(upload_dir, exist_ok=True)
    got = 0
    for name in names:
        dest = os.path.join(upload_dir, name)
        if os.path.exists(dest):
            continue
        try:
            data = _remote_file("photos/" + name)
        except MirrorError:
            continue
        if not data:
            continue
        with open(dest, "wb") as fh:
            fh.write(data)
        got += 1
    return got


def restore(db_path, upload_dir, brand_file, force=False, wait_photos=False):
    """Put the saved copy back into the database this host just handed us.

    `force` is for the retry after a failed first attempt: it will only apply
    a copy that holds more projects than the database, so work done in the
    meantime is never thrown away.
    """
    if not on():
        return None
    raw = None
    try:
        raw = _remote_file("desk.json")
    except MirrorError as exc:
        STATE["error"] = "cannot read the saved copy (%s)" % exc
        print("Mirror: cannot read the saved copy:", exc)
        return None
    if raw is None:                    # nothing written up yet
        STATE["ready"] = True
        return {"projects": 0, "enquiries": 0, "photos": 0}
    try:
        snap = json.loads(raw.decode("utf-8"))
    except ValueError:
        STATE["error"] = "the saved copy is not readable"
        print("Mirror: the saved copy is not readable")
        return None

    props = snap.get("properties") or []
    local = _count(db_path)
    if local and not force:
        # this database already has the office's work in it — leave it alone
        try:
            STATE["names"] = set(_remote_photo_names())
        except MirrorError:
            pass
        STATE["ready"] = True
        STATE["saved"] = snap.get("saved_at", "")
        return {"skipped": True, "projects": local}
    if force and len(props) <= local:
        STATE["ready"] = True
        return {"skipped": True, "projects": local}

    conn = sqlite3.connect(db_path, timeout=15)
    try:
        with conn:
            _put_rows(conn, "properties", props)
            _put_rows(conn, "enquiries", snap.get("enquiries") or [])
    finally:
        conn.close()

    brand = snap.get("brand") or {}
    if brand:
        try:
            json.dump(brand, open(brand_file, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
        except OSError as exc:
            print("Mirror: business details could not be written:", exc)

    names = photos_of(snap)
    STATE["names"] = set(names)
    STATE["ready"] = True
    STATE["saved"] = snap.get("saved_at", "")
    print("Mirror: put back %d project(s) and %d enquir%s from GitHub"
          % (len(props), len(snap.get("enquiries") or []),
             "y" if len(snap.get("enquiries") or []) == 1 else "ies"))
    if wait_photos:
        pull_photos(names, upload_dir)
    elif names:
        threading.Thread(target=pull_photos, args=(names, upload_dir),
                         name="desk-mirror-photos", daemon=True).start()
    return {"projects": len(props),
            "enquiries": len(snap.get("enquiries") or []),
            "photos": len(names)}


# ------------------------------------------------------------------- watch --

def _loop(db_path, upload_dir, brand_file):
    # the boot already read the saved copy, so this thread only has to look
    # for changes — starting with a pause keeps the first page quick
    time.sleep(poll_seconds())
    while True:
        try:
            if not STATE["ready"]:
                restore(db_path, upload_dir, brand_file, force=True)
            if STATE["ready"] and LOCK.acquire(False):
                try:
                    save_now(db_path, upload_dir, brand_file)
                finally:
                    LOCK.release()
        except MirrorError as exc:
            STATE["error"] = str(exc)
            print("Mirror: save did not go through:", exc)
        except Exception as exc:                   # a saver must never take the site down
            STATE["error"] = str(exc)
            print("Mirror: save did not go through:", exc)
        time.sleep(poll_seconds())


def watch(db_path, upload_dir, brand_file):
    """Start the saver. One thread, silent when no token is set."""
    if not on():
        return None
    thread = threading.Thread(target=_loop, args=(db_path, upload_dir, brand_file),
                              name="desk-mirror", daemon=True)
    thread.start()
    return thread


def status():
    """A word for /health, so the setting can be checked from outside."""
    if not on():
        return "off"
    if not STATE["ready"]:
        return "waiting"
    if STATE["error"]:
        return "error"
    return "on"

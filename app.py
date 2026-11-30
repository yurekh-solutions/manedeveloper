# -*- coding: utf-8 -*-
"""
Mane Developers — property listing platform (local Python + Flask).

Owner logs in with email+password → adds a
listing (paste text, the parser fills the fields) → uploads photos / video →
reviews → publishes → a public listing page gets a shareable link → buyers
open the link and send enquiries → owner sees enquiries under My Properties.
Keyword search ranks every listing.

Run:  python app.py   →  http://127.0.0.1:5000
"""
import difflib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, flash, g, jsonify, redirect, render_template,
                   request, Response, send_file, session, url_for,
                   after_this_request)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import mirror
import notify
import videolink

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXT = {".mp4", ".webm", ".mov"}
SITE_NAME = "Mane Developers"

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.permanent_session_lifetime = timedelta(days=30)
# the sign-in cookie lives for a month and slides forward on every visit, so
# being on the desk every few days never asks for the password again
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_REFRESH_EACH_REQUEST"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True


def _secret():
    """The key that signs the sign-in cookie.

    It must be the same key after a restart, otherwise a refresh — or a deploy
    — quietly signs the owner out. So it comes from, in order: the SECRET_KEY
    variable, the sign-in details themselves (already needed, and the same on
    every start even when the host throws its disk away), and only then a
    random key kept in a file.
    """
    fixed = os.environ.get("SECRET_KEY", "").strip()
    if fixed:
        return fixed.encode()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if password:
        seed = "%s|%s|mane-desk" % (os.environ.get("ADMIN_EMAIL", "").strip().lower(),
                                     password)
        return hashlib.sha256(seed.encode()).digest()
    path = _stored(".secret_key")
    try:
        if os.path.exists(path):
            key = open(path, "rb").read()
            if len(key) >= 16:
                return key
    except OSError:
        pass
    key = secrets.token_bytes(32)
    try:
        open(path, "wb").write(key)
    except OSError:            # a read-only disk still gets a working session key
        pass
    return key


def load_dotenv(path=".env"):
    """Tiny .env reader — KEY=value lines into os.environ.

    So the settings survive a plain `python app.py` instead of having to be
    re-exported in every shell. A real environment variable always wins.
    """
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


load_dotenv()

# --------------------------------------------------------------- storage ---
# Everything this app writes — the database, the photos, the videos, the
# password hash, your business details — sits next to the app by default. A
# host with a throwaway disk (Render) wipes that on every deploy, so set
# DATA_DIR to the mounted disk: the files land there and /static/uploads/ is
# pointed at it, which keeps every link, the PDF brochure and the reels working.
DATA_DIR = os.environ.get("DATA_DIR", "").strip()
DATA_DIR = os.path.abspath(DATA_DIR) if DATA_DIR else ""

# Render mounts its disk at /var/data. If it is there, use it even when the
# DATA_DIR variable was forgotten: a missing setting should not cost the data.
if not DATA_DIR and os.path.isdir("/var/data") and os.access("/var/data", os.W_OK):
    DATA_DIR = "/var/data"
    print("Storage: using the mounted disk at /var/data")


def _stored(name):
    """A file the app reads and writes: on the disk when one is mounted."""
    return os.path.join(DATA_DIR, name) if DATA_DIR else name


DB = _stored("properties.db")
UPLOAD_DIR = _stored("uploads") if DATA_DIR else os.path.join("static", "uploads")
BRAND_FILE = _stored("brand.json")

if DATA_DIR:
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except OSError as exc:
        print("WARNING: DATA_DIR could not be created:", DATA_DIR, exc)

# Photos are shrunk to under 1 MB before they are stored, so the page and the PDF
# stay quick. A video may be up to 5 GB — but it has to fit on the disk twice for
# a moment (the upload lands in a temp file first), so a 5 GB clip needs ~10 GB.
PHOTO_LIMIT = 1000 * 1000
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "5120") or 5120)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

app.secret_key = _secret()

# ------------------------------------------------------------------- auth ---
# One way in: email + password. The address that owns the desk is set without
# touching code — env ADMIN_EMAIL, else admin_email.txt, else the default.
DEFAULT_ADMIN_EMAIL = "admin@manedevelopers.com"
ADMIN_EMAIL_FILE = _stored("admin_email.txt")


def admin_email():
    """The admin login address for this desk.

    Configurable without touching code: env ADMIN_EMAIL, else admin_email.txt,
    else the default.
    """
    mail = os.environ.get("ADMIN_EMAIL", "").strip()
    if not mail and os.path.exists(ADMIN_EMAIL_FILE):
        mail = open(ADMIN_EMAIL_FILE, encoding="utf-8").read().strip()
    # a placeholder or a typo here would silently break both sign-in doors
    if "@" not in mail or "REPLACE" in mail.upper() or " " in mail:
        mail = ""
    return (mail or DEFAULT_ADMIN_EMAIL).lower()


DEFAULT_PASSWORD = "Mane@2026"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", DEFAULT_PASSWORD)
PASSWORD_FILE = _stored(".admin_password")  # set your own on the /password page

# OPEN_DESK=1 turns the sign-in off completely: every visitor is the owner, so
# the desk opens straight away. The password door stays in the code; delete the
# line from .env to ask for it again.
OPEN_DESK = os.environ.get("OPEN_DESK", "").strip().lower() in ("1", "true", "yes", "on")


def stored_password_hash():
    if os.path.exists(PASSWORD_FILE):
        return open(PASSWORD_FILE, encoding="utf-8").read().strip()
    return ""


def password_is_custom():
    return bool(stored_password_hash())


def admin_creds_ok(email, password):
    if email != admin_email() or not password:
        return False
    stored = stored_password_hash()
    # until the owner sets their own, fall back to the env/default password
    return check_password_hash(stored, password) if stored else password == ADMIN_PASSWORD


def safe_next(raw):
    """Only same-site relative paths — blocks open-redirect via ?next=//evil.com."""
    raw = (raw or "").strip()
    if raw.startswith("/") and not raw.startswith("//") and "://" not in raw:
        return raw
    return url_for("dashboard")


# crude brute-force throttle: 6 misses per email+IP → 5-minute cool-off
_FAILS, LOCK_SECONDS = {}, 300

def locked_out(key):
    count, until = _FAILS.get(key, (0, 0))
    if until and time.time() < until:
        return int(until - time.time())
    if until and time.time() >= until:
        _FAILS.pop(key, None)
    return 0


def authed():
    return bool(session.get("owner"))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not authed():
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


@app.before_request
def stay_signed_in():
    """Only the Log out link ends a session.

    A cookie made by an older build counts as permanent too, so neither a
    refresh nor a restart nor a deploy asks for the password again. When the
    desk is open nobody signs in, so the owner is filled in here instead.
    """
    if OPEN_DESK:
        if not session.get("owner"):
            session.permanent = True
            session["owner"] = {"email": admin_email(), "method": "open"}
    elif session.get("owner") and not session.permanent:
        session.permanent = True


@app.route("/login")
def login():
    if authed():
        return redirect(url_for("dashboard"))
    return render_template("login.html", error=request.args.get("error", ""),
                           admin_email=admin_email(),
                           using_default=not password_is_custom(),
                           # the owner asked to see the working password on the card;
                           # setting one on the /password page removes this note
                           starter_password=ADMIN_PASSWORD)


@app.route("/login", methods=["POST"])
def login_password():
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    key = f"{email}@{request.remote_addr}"
    left = locked_out(key)
    if left:
        return redirect(url_for("login", error=f"Too many attempts. Try again in {left // 60 + 1} min."))
    if admin_creds_ok(email, password):
        _FAILS.pop(key, None)
        session.permanent = True
        session["owner"] = {"email": email, "method": "password"}
        return redirect(safe_next(request.form.get("next")))
    count = _FAILS.get(key, (0, 0))[0] + 1
    _FAILS[key] = (count, time.time() + LOCK_SECONDS if count >= 6 else 0)
    return redirect(url_for("login", error="Invalid email or password."))


@app.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        cur = request.form.get("current") or ""
        new = request.form.get("new") or ""
        again = request.form.get("confirm") or ""
        if not admin_creds_ok(session["owner"]["email"], cur):
            flash("Current password is not correct.")
        elif len(new) < 8:
            flash("Use at least 8 characters — mix letters, digits and a symbol.")
        elif new != again:
            flash("The two new passwords do not match.")
        else:
            open(PASSWORD_FILE, "w", encoding="utf-8").write(generate_password_hash(new))
            _FAILS.clear()
            flash("Password updated. Use it on your next sign-in.")
            return redirect(url_for("dashboard"))
    return render_template("password.html", is_custom=password_is_custom(),
                           admin_email=admin_email())


@app.route("/team")
def team():
    """Old bookmark — there is no access list to manage any more."""
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    # on an open desk there is nowhere to go back to, so land on the listings
    return redirect(url_for("dashboard") if OPEN_DESK else url_for("login"))

# ---------------------------------------------------------------- storage ---

TEXT_FIELDS = [
    "name", "developer", "property_type", "locality", "address", "city",
    "rera", "configs", "highlights", "interiors", "connectivity", "tags", "notes",
]

# keyword-rank weights — where a matched word counts the most
WEIGHTS = {
    "name": 8, "locality": 6, "tags": 6, "developer": 5, "configs": 5,
    "city": 4, "rera": 4, "property_type": 3, "address": 3,
    "connectivity": 2, "highlights": 2, "interiors": 2, "notes": 1,
}

LABELS = {
    "name": "Project", "locality": "Locality", "tags": "Tags", "developer": "Developer",
    "configs": "Sizes", "city": "City", "rera": "RERA", "property_type": "Type",
    "address": "Address", "connectivity": "Connectivity", "highlights": "Highlights",
    "interiors": "Interiors", "notes": "Notes",
}

# enquiry stage — plain words an agent can read without training
ENQ_STAGES = ["New", "Called", "Meeting booked", "Interested", "Closed", "Not interested"]
# where the buyer came from; "link" is set by the browser, the rest by the owner
ENQ_SOURCES = {
    "link": "Share link",
    "qr": "QR code",
    "whatsapp": "WhatsApp",
    "brochure": "PDF brochure",
    "portal": "Property portal",
    "walkin": "Walk-in / phone",
    "other": "Other",
}
ENQ_DEFAULT_SOURCE = "link"


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _same_dir(a, b):
    try:
        return os.path.isdir(a) and os.path.samefile(a, b)
    except OSError:
        return False


def prepare_storage():
    """Make the mounted disk the real home of the uploads folder.

    A link at static/uploads means the image tags, the PDF brochure and the
    reel builder keep reading "uploads/<file>" without knowing about the disk.
    Without DATA_DIR this does nothing at all.
    """
    if not DATA_DIR:
        return
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    link = os.path.join("static", "uploads")
    if _same_dir(link, UPLOAD_DIR):
        return
    if os.path.exists(link):
        # a real folder left by an earlier run: move its files to the disk first
        for name in os.listdir(link):
            src, dst = os.path.join(link, name), os.path.join(UPLOAD_DIR, name)
            if os.path.isfile(src) and not os.path.exists(dst):
                shutil.move(src, dst)
        shutil.rmtree(link, ignore_errors=True)
    for make in (lambda: os.symlink(UPLOAD_DIR, link),
                 # windows without developer mode: a junction needs no rights
                 lambda: subprocess.run(["cmd", "/c", "mklink", "/J", link, UPLOAD_DIR],
                                        capture_output=True, check=False)):
        try:
            make()
        except OSError:
            continue
        if _same_dir(link, UPLOAD_DIR):
            return
    print("WARNING: DATA_DIR is set but static/uploads could not be linked to it")


def init_db():
    prepare_storage()
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute("""CREATE TABLE IF NOT EXISTS enquiries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        property_id INTEGER, name TEXT, phone TEXT, message TEXT, created_at TEXT,
        stage TEXT DEFAULT 'New', source TEXT DEFAULT 'link', follow_up TEXT DEFAULT '',
        note TEXT DEFAULT '')""")
    # an older enquiries table has no CRM columns yet — add what is missing
    ecol = {r[1] for r in db.execute("PRAGMA table_info(enquiries)")}
    for col, decl in (("stage", "TEXT DEFAULT 'New'"), ("source", "TEXT DEFAULT 'link'"),
                      ("follow_up", "TEXT DEFAULT ''"), ("note", "TEXT DEFAULT ''")):
        if col not in ecol:
            db.execute(f"ALTER TABLE enquiries ADD COLUMN {col} {decl}")
    db.execute("""CREATE TABLE IF NOT EXISTS properties (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id INTEGER DEFAULT 1,
        name TEXT NOT NULL, developer TEXT DEFAULT '', property_type TEXT DEFAULT 'Residential',
        locality TEXT DEFAULT '', address TEXT DEFAULT '', city TEXT DEFAULT '',
        rera TEXT DEFAULT '', configs TEXT DEFAULT '[]', highlights TEXT DEFAULT '',
        interiors TEXT DEFAULT '', connectivity TEXT DEFAULT '', tags TEXT DEFAULT '',
        notes TEXT DEFAULT '', media TEXT DEFAULT '[]', slug TEXT DEFAULT '',
        published INTEGER DEFAULT 0, created_at TEXT DEFAULT '')""")
    # migrate an older properties table
    cols = {r[1] for r in db.execute("PRAGMA table_info(properties)")}
    for col, decl in (("media", "TEXT DEFAULT '[]'"), ("slug", "TEXT DEFAULT ''"),
                      ("published", "INTEGER DEFAULT 0"), ("owner_id", "INTEGER DEFAULT 1")):
        if col not in cols:
            db.execute(f"ALTER TABLE properties ADD COLUMN {col} {decl}")
    if db.execute("SELECT COUNT(*) FROM properties").fetchone()[0] == 0:
        # the host's disk was thrown away: put the saved copy back before
        # seeding anything, so the links already with buyers work again
        db.commit()
        db.close()
        mirror.restore(DB, UPLOAD_DIR, BRAND_FILE)
        db = sqlite3.connect(DB)
        db.row_factory = sqlite3.Row
    if db.execute("SELECT COUNT(*) FROM properties").fetchone()[0] == 0:
        seed(db)
    # every existing listing gets a share link too, drafts included
    for r in db.execute("SELECT id, name FROM properties WHERE slug=''").fetchall():
        db.execute("UPDATE properties SET slug=? WHERE id=?",
                   (make_slug((r[1] or "listing").strip() or "listing"), r[0]))
    db.commit()
    db.close()


def seed(db):
    db.execute(
        """INSERT INTO properties (owner_id, name, developer, property_type, locality,
           address, city, rera, configs, highlights, interiors, connectivity, tags,
           notes, media, slug, published, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            1,
            "Surya Heritage (A)",
            "Arun Arunction Co.",
            "Premium Residential & Commercial",
            "Mira Road (E)",
            "Behind Ostwal Heights, Kanakia Road, Mira Road (E), Thane – 401107",
            "Thane (Mira Road)",
            "MahaRERA Registered – 51700051908",
            json.dumps([
                {"label": "1 BHK", "carpet": "455 sq.ft. carpet", "price": "₹70 Lakhs"},
                {"label": "2 BHK", "carpet": "655 sq.ft. carpet", "price": "₹98 Lakhs"},
            ], ensure_ascii=False),
            "Vaastu-Compliant Layouts\nEarthquake-Resistant RCC Structure\n"
            "Automatic High-Speed Elevators\nSolar Water Heater, Fire Fighting System & Security Cabin\n"
            "Elevated Parking & CCTV Surveillance",
            "False Ceiling with LED Lights\nVitrified Tile Flooring in All Rooms\n"
            "Modular Kitchen with Granite Platform & Designer Tiles\n"
            "Full-Height Tiles in Bathrooms with Branded CP Fittings\n"
            "Concealed Fireproof Copper Wiring\nProvision for A/C, Cable TV, Data\n"
            "Aluminium Sliding Windows with Mosquito Nets\nM.S. Balcony Railings & Premium Paints",
            "Close to Western Express Highway, Mira Road Station, Renowned Schools, Hospitals, Malls & More.",
            "surya heritage, mira road, 1 bhk, 2 bhk, kanakia road, ostwal heights, thane, rera, elevator, parking, cctv, vaastu",
            "All Inclusive pricing",
            "[]", "", 0, datetime.now().isoformat(timespec="seconds"),
        ),
    )


# ----------------------------------------------------------------- search ---

def flatten(row):
    """All searchable text of a property, per field."""
    d = dict(row)
    for key in ("configs", "media"):
        try:
            d[key + "_list"] = json.loads(d.get(key) or "[]")
        except json.JSONDecodeError:
            d[key + "_list"] = []
    photos = [m for m in d["media_list"] if m.get("kind") == "photo" and m.get("path")]
    d["cover"] = photos[0]["path"] if photos else ""
    d["configs"] = " ".join(
        f'{c.get("label", "")} {c.get("carpet", "")} {c.get("price", "")}'
        for c in d["configs_list"]
    )
    for k in ("highlights", "interiors"):
        d[k] = (d[k] or "").replace("\n", " ")
    return d


def rank_properties(query, rows):
    """Score every property against the keyword query. Ranked results."""
    tokens = [t for t in re.findall(r"[a-z0-9₹]+", query.lower()) if len(t) >= 2]
    if not tokens:
        return []
    q = query.lower().strip()
    out = []
    for row in rows:
        d = flatten(row)
        score, matched = 0, set()
        for field, weight in WEIGHTS.items():
            text = (d.get(field) or "").lower()
            if not text:
                continue
            for tok in tokens:
                if tok in text:
                    score += weight
                    matched.add(field)
            if len(tokens) > 1 and q in text and field in ("name", "locality", "tags"):
                score += weight * 2
                matched.add(field)
        if score > 0:
            d["score"] = score
            d["matched"] = [LABELS.get(m, m).lower() for m in sorted(matched)]
            out.append(d)
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def owner_rows():
    return get_db().execute(
        "SELECT * FROM properties ORDER BY id DESC").fetchall()


def enquiry_count(pid):
    return get_db().execute(
        "SELECT COUNT(*) c FROM enquiries WHERE property_id=?", (pid,)
    ).fetchone()["c"]


def _stage(value, default="New"):
    """Keep only stages we know about — a bad value never lands in the DB."""
    value = (value or "").strip()
    return value if value in ENQ_STAGES else default


def _source(value, default=ENQ_DEFAULT_SOURCE):
    value = (value or "").strip().lower()
    return value if value in ENQ_SOURCES else default


def _date(value):
    """Accept 2026-02-14 only; anything else clears the follow-up date."""
    value = (value or "").strip()
    return value if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


# pasted portal / WhatsApp text is usually shot through with ✅ 📍 🏆 markers.
# Our own pages put an icon in front of every line, so two markers on one line
# looks untidy — this drops the leading ones and keeps the words.
_LEAD_MARKS = re.compile(
    r"^[\s\u2022\u2190-\u21FF\u2600-\u27BF\u2B00-\u2B5F\U0001F000-\U0001FAFF\uFE0F]+")


@app.template_filter("neat")
def neat(text):
    """✅ Vaastu-Compliant Layouts -> Vaastu-Compliant Layouts"""
    return _LEAD_MARKS.sub("", text or "").strip()


# some phones show an emoji as an empty box or nothing at all in chat text,
# so anything headed for WhatsApp is cleaned down to plain words
_EMOJI = re.compile(
    "[\u2190-\u21FF\u2600-\u27BF\u2B00-\u2B5F\U0001F000-\U0001FAFF\uFE0F\u200D\u20E3]")


@app.template_filter("plain")
def plain(text):
    """Drop emoji so chat apps never render a blank gap in the message."""
    out = _EMOJI.sub("", text or "")
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def wa_text(d):
    """Client-shareable formatted card (WhatsApp-style rich text, no emoji)."""
    ln = [f"*{plain(d['name'])}*" + (f"  —  {plain(d['locality'])}" if d.get("locality") else "")]
    if d.get("developer"):
        ln.append(f"_By {plain(d['developer'])}_")
    if d.get("property_type"):
        ln.append(plain(d["property_type"]))
    if d.get("address"):
        ln.append(f"Address: {plain(d['address'])}")
    if d.get("rera"):
        ln.append(f"RERA: {plain(d['rera'])}")
    if d.get("configs_list"):
        ln.append("\n*Sizes & Prices:*")
        for c in d["configs_list"]:
            ln.append(f"• {plain(c['label'])} – {plain(c['carpet'])} – *{plain(c['price'])}*")
    if d.get("highlights"):
        ln.append("\n*What makes it special:*")
        for h in d["highlights"].splitlines():
            if plain(h):
                ln.append(f"• {plain(neat(h))}")
    if d.get("interiors"):
        ln.append("\n*Inside the home:*")
        for h in d["interiors"].splitlines():
            if plain(h):
                ln.append(f"• {plain(h)}")
    if d.get("connectivity"):
        ln.append(f"\n*Nearby places and travel:* {plain(d['connectivity'])}")
    if d.get("notes"):
        ln.append(f"Note: {plain(d['notes'])}")
    return "\n".join(ln)


# ------------------------------------------------------------ brand setup ---

DEFAULT_BRAND = {
    "agency": SITE_NAME,
    "tagline": "Premium residential & commercial projects",
    "phone": "", "whatsapp": "", "email": "",
    "address": "", "cta": "Enquire now", "logo": "logo.png",
}


def load_brand():
    """Agency identity used across public pages, share cards and SEO."""
    b = dict(DEFAULT_BRAND)
    if os.path.exists(BRAND_FILE):
        try:
            b.update({k: v for k, v in json.load(open(BRAND_FILE, encoding="utf-8")).items()
                      if k in DEFAULT_BRAND})
        except (json.JSONDecodeError, OSError):
            pass
    return b


def save_brand(data):
    b = {k: (data.get(k) or "").strip() if isinstance(data.get(k), str) else ""
         for k in DEFAULT_BRAND}
    b = {k: (v or DEFAULT_BRAND[k]) for k, v in b.items() if k != "logo"}
    b["logo"] = data.get("logo") or DEFAULT_BRAND["logo"]
    json.dump(b, open(BRAND_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return b


# ------------------------------------------------- marketing / SEO copy ----

def _first_price(d):
    for c in d.get("configs_list") or []:
        if c.get("price"):
            return c["price"].strip()
    return ""


def marketing_copy(d, brand=None):
    """Turn a listing into ready-to-use marketing + SEO text (no external AI)."""
    brand = brand or load_brand()
    name = d.get("name", "").strip() or "New project"
    loc = d.get("locality", "").strip()
    city = d.get("city", "").strip()
    dev = d.get("developer", "").strip()
    ptype = d.get("property_type", "").strip() or "Residential project"
    place = ", ".join([p for p in (loc, city) if p])
    price = _first_price(d)
    configs = d.get("configs_list") or []
    bhk = " / ".join(c["label"].strip() for c in configs if c.get("label"))
    # pasted portal text comes with its own ✅ markers — one clean line each
    highs = [neat(h) for h in (d.get("highlights") or "").splitlines() if h.strip()]

    where = f" in {place}" if place else ""
    seo_title = f"{name}{where} — {ptype}" + (f" | {brand['agency']}" if brand.get("agency") else "")
    meta = (f"{name}{where}. {bhk or ptype}" + (f", starting {price}" if price else "") + "."
            + (f" {highs[0]}." if highs else "")
            + " Enquire for the latest price and a site visit.")
    meta = meta[:158]

    portal = [f"{name} is a {ptype.lower()} project" + (f" located in {place}" if place else "") +
              (f" by {dev}" if dev else "") + "."]
    if bhk:
        portal.append(f"Sizes available: {bhk}" + (f", from {price}." if price else "."))
    if highs:
        portal.append("What makes it special: " + "; ".join(highs[:6]) + ".")
    if d.get("connectivity"):
        near = neat(d["connectivity"])
        if near and near[-1] not in ".!":
            near += "."
        portal.append(f"Nearby places and travel: {near}")
    if d.get("rera"):
        portal.append(d["rera"].strip() + ".")
    portal.append(f"Contact {brand['agency']} to schedule a visit." if brand.get("agency")
                  else "Contact us to schedule a visit.")
    portal_desc = " ".join(portal)

    caps = [f"🏠 {name}" + (f" — {place}" if place else "")]
    if bhk:
        caps.append(f"✨ {bhk}" + (f" | from {price}" if price else ""))
    caps += [f"✔️ {h}" for h in highs[:4]]
    if d.get("rera"):
        caps.append(f"✅ {d['rera'].strip()}")
    caps.append(brand.get("cta") or "Enquire now")
    if brand.get("whatsapp"):
        caps.append(f"📞 WhatsApp {brand['whatsapp']}")
    elif brand.get("phone"):
        caps.append(f"📞 {brand['phone']}")
    tags = " ".join("#" + re.sub(r"[^a-z0-9]+", "", w.lower())
                    for w in re.findall(r"[A-Za-z0-9]+", (name + " " + (place or "") + " " + (d.get("tags") or "")))
                    if not w.isdigit())
    insta_caption = "\n".join(caps) + "\n\n" + " ".join(dict.fromkeys(tags.split()))[:200]

    return {
        "seo_title": seo_title.strip(),
        "meta_description": meta.strip(),
        "portal_description": portal_desc.strip(),
        "instagram_caption": insta_caption.strip(),
        "cta": brand.get("cta") or "Enquire now",
    }


# --------------------------------------------------------- paste importer ---

CFG_RE = re.compile(
    r"^\s*(\d+\s*BHK[^–—-]*)[–—-]\s*([^–—-]+?)\s*[–—-]\s*(₹?\s*[\d.,]+\s*(?:Lakh|Lac|Cr|Crore|₹)?.*)$",
    re.I,
)

# --- the loose shape of a forwarded launch message --------------------------
# an emoji in front of a line is how these messages mark a selling point
_BULLET_RE = re.compile(
    r"^\s*(?:[•·▪►]\s*|[\u2190-\u21FF\u2600-\u27BF\u2B00-\u2B5F"
    r"\U0001F000-\U0001FAFF\uFE0F]\s*)")
_LAUNCH_WORDS = re.compile(
    r"^\s*(?:introducing|presenting|launching|announcing|new launch)\b\s*", re.I)
_PHONE_RE = re.compile(r"(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}\b")
_PRICE_RE = re.compile(
    r"(?:₹|rs\.?\s*|inr\s*)?([\d][\d.,]*)\s*(lakhs?|lacs?|crores?|cr)\b", re.I)
_CARPET_RANGE_RE = re.compile(
    r"([\d][\d,]*)\s*(?:-|–|to)\s*([\d][\d,]*)\s*(?:sq\.?\s*ft|sqft|sq\.?\s*feet)", re.I)
_CARPET_ONE_RE = re.compile(r"([\d][\d,]*)\s*(?:sq\.?\s*ft|sqft|sq\.?\s*feet)", re.I)
_TYPE_HINTS = [("office", "Commercial Office"), ("showroom", "Showroom"),
               ("shop", "Retail Shop"), ("retail", "Retail Shop"),
               ("warehouse", "Warehouse"), ("plot", "Plot"), ("villa", "Villa"),
               ("commercial", "Commercial"), ("residential", "Residential"),
               ("apartment", "Apartment"), ("flat", "Apartment"),
               ("homes", "Residential"), ("tenament", "Residential")]

# a size row starts with the use and a number: 2 BHK, 1 RK, Studio, Office…
_CFG_LABEL_RE = re.compile(
    r"^(?:(\d+)\s*(bhk|rk|bed(?:room)?s?)|(studio|office\s+space|office|shop|showroom|plot|unit))\b",
    re.I)
# a line that talks about how close things are belongs with travel, not highlights
_NEAR_RE = re.compile(
    r"connectivity|expressway|\bWEH\b|\bmetro\b|\bstation\b|\bmall\b|\bairport\b"
    r"|\bwalk(?:ing)?\s+(?:distance|away)\b|\bmin(?:ute)?s?\s+from\b", re.I)


def _config_line(line):
    """One size row, whatever separators the sender used.

    '1 BHK – 455 sq.ft. carpet – ₹70 Lakhs' and '1 BHK | 450 Sq. Ft. | ₹62 Lakhs'
    and '🛏 2 BHK: 680 sq ft @ ₹89 Lakhs' all read the same way.
    """
    clean = _LEAD_MARKS.sub("", line).strip().strip("•-–* ").strip()
    m = _CFG_LABEL_RE.match(clean)
    if not m:
        return None
    if m.group(1):
        unit = m.group(2).lower()
        if unit.startswith("bed"):
            label = f"{m.group(1)} Bedroom"
        elif unit == "rk":
            label = f"{m.group(1)} RK"
        else:
            label = f"{m.group(1)} BHK"
    else:
        label = "Office space" if m.group(3).lower().startswith("office") \
            else m.group(3).capitalize()
    rest = clean[m.end():]
    carpet, price = _carpet_text(rest), _price_text(rest)
    if not carpet and not price:
        return None
    return {"label": label, "carpet": carpet, "price": price}


def _clean_name(line):
    """'✨ *INTRODUCING VIHANG VENTURA-TOWER 2* ✨' -> 'Vihang Ventura-Tower 2'"""
    name = _EMOJI.sub(" ", line).strip(" *_-–|:")
    name = _LAUNCH_WORDS.sub("", name).strip(" *_-–|:")
    name = re.sub(r"\s{2,}", " ", name).strip(" -–|:*")
    if name and name.isupper():
        name = name.title()
    return name


def _price_text(line):
    """'Launch Price: ₹87.66 Lakhs Onwards' -> '₹87.66 Lakhs onwards'"""
    m = _PRICE_RE.search(line)
    if not m:
        return ""
    unit = "Cr" if m.group(2).lower().startswith("cr") else "Lakhs"
    return f"₹{m.group(1).rstrip('.,')} {unit}" + (
        " onwards" if "onward" in line.lower() else "")


def _carpet_text(line):
    """'350-560 Sq. Ft. Carpet' -> '350-560 sq.ft. carpet'"""
    m = _CARPET_RANGE_RE.search(line)
    if m:
        return f"{m.group(1)}-{m.group(2)} sq.ft. carpet"
    m = _CARPET_ONE_RE.search(line)
    return f"{m.group(1)} sq.ft. carpet" if m else ""


def _layout_name(blob):
    """A launch message has no BHK line, so name the layout after the use."""
    low = (blob or "").lower()
    if "office" in low:
        return "Office space"
    if "shop" in low or "retail" in low:
        return "Shop"
    if "showroom" in low:
        return "Showroom"
    return "Carpet area"


def _fill_from_blurb(d, text):
    """Fill the gaps a forwarded launch message leaves, and leave tidy portal
    copy exactly as the headed pass read it."""
    rows = []
    for raw in text.splitlines():
        clean = _LEAD_MARKS.sub("", raw).strip().strip("*").strip()
        if clean:
            rows.append((raw.strip(), clean))
    if not rows:
        return
    body = "\n".join(c for _, c in rows)

    if not d["configs"]:
        price = carpet = ""
        for _, line in rows:
            price = price or _price_text(line)
            carpet = carpet or _carpet_text(line)
        if price or carpet:
            d["configs"] = [{"label": _layout_name(body), "carpet": carpet, "price": price}]

    if not d["property_type"]:
        low = body.lower()
        for word, label in _TYPE_HINTS:
            if word in low:
                d["property_type"] = label
                break
        if not d["property_type"] and any(
                c["label"].endswith(("BHK", "RK", "Bedroom")) for c in d["configs"]):
            d["property_type"] = "Residential"

    if not d["locality"]:
        for pat in (r"heart of\s+([A-Z][^,.\n]{2,28})",
                    r"(?:located|situated)\s+(?:at|in)\s+([A-Z][^,.\n]{2,28})",
                    r"\bat\s+([A-Z][^,.\n]{2,28}?)"
                    r"(?=[,.]|\s+(?:on|off|near|behind|close)\b)"):
            m = re.search(pat, body)
            if m:
                d["locality"] = m.group(1).strip(" -–")
                break

    if not d["address"]:
        m = re.search(r"\bAt\s+([A-Z][^,.\n]{2,40}?(?:Station|Road|Circle|Chowk|Junction))",
                      body)
        if m:
            d["address"] = m.group(1).strip()

    if not d["highlights"]:
        keep = []
        for raw, line in rows:
            if not _BULLET_RE.match(raw) or len(line) > 95 or line.endswith(":"):
                continue
            if line == d["name"] or line.isupper():  # ALL-CAPS lines are slogans
                continue
            if re.match(r"^(?:maha)?rera\b", line, re.I):  # the RERA line is not a highlight
                continue
            if _PHONE_RE.search(line) or _PRICE_RE.search(line) or _CARPET_RANGE_RE.search(line):
                continue
            if _NEAR_RE.search(line):
                continue
            keep.append(line)
        d["highlights"] = "\n".join(dict.fromkeys(keep))

    near = [re.sub(r"^At\s+", "", line) for raw, line in rows
            if _BULLET_RE.match(raw) and _NEAR_RE.search(line)
            and not line.endswith(":") and not _PRICE_RE.search(line)]
    for line in dict.fromkeys(near):
        if line.lower() not in (d["connectivity"] or "").lower():
            d["connectivity"] = f"{d['connectivity']}, {line}".strip(", ")

    for i, (_, line) in enumerate(rows):
        m = _PHONE_RE.search(line)
        if not m:
            continue
        before = rows[i - 1][1] if i else ""
        who = before if re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}", before or "") else ""
        if not who:  # "Contact Mr. Rahul 98670 12345" / "Call: Rohit Sharma …"
            m2 = re.search(r"(?:mr\.?|ms\.?|mrs\.?|shri)\s+([A-Z][a-z]+(?: [A-Z][a-z]+)?)",
                           line, re.I)
            if not m2:
                m2 = re.search(r"(?:call|contact|sales)\s*[:\-]?\s*"
                               r"([A-Z][a-z]+(?: [A-Z][a-z]+)?)", line, re.I)
            who = m2.group(1).strip() if m2 else ""
        note = f"Site contact: {who} {m.group(0).strip()}".strip()
        if note not in (d["notes"] or ""):
            d["notes"] = (d["notes"] + "\n" + note).strip()
        break


def parse_listing(text):
    """Read the pasted description and fill structured fields from it.

    Two shapes arrive here: tidy portal copy with headings, and the launch
    message people forward on WhatsApp — an ALL-CAPS title, emoji bullets, one
    price for the whole project and a phone number at the bottom. That second
    shape has no headings at all, so whatever the headed pass leaves empty is
    filled from its bullets afterwards.
    """
    d = {k: "" for k in TEXT_FIELDS}
    d["configs"] = []
    section = "head"
    for raw in text.splitlines():
        line = raw.strip().strip("*").strip()
        if not line:
            continue
        low = line.lower()
        # an emoji bullet is an item, not a heading — otherwise one line saying
        # "Excellent WEH Connectivity" would swallow the rest of the message
        heading = line.endswith(":") or not _BULLET_RE.match(raw.strip())
        cfg = _config_line(line)
        if cfg:
            d["configs"].append(cfg)
            continue
        m = CFG_RE.match(line)
        if m:
            d["configs"].append({"label": m.group(1).strip(),
                                 "carpet": m.group(2).strip(),
                                 "price": m.group(3).strip()})
            continue
        if heading and ("configuration" in low or "pricing" in low or "prices" in low
                        or low.startswith("sizes") or low.startswith("size and")):
            section = "configs"
            continue
        if heading and ("highlight" in low or "makes it special" in low):
            section = "highlights"
            continue
        if heading and ("interior" in low or "utilities" in low):
            section = "interiors"
            continue
        if heading and ("connectivity" in low or "connected" in low or "nearby" in low
                        or "near by" in low or "how close" in low):
            section = "connectivity"
            continue
        if line.startswith("📍") and "loc" in low:
            d["address"] = re.sub(r"^📍\s*(Location)?\s*:?\s*", "", line, flags=re.I)
            continue
        if line.startswith("✅") or ("rera" in low and len(line) < 70):
            d["rera"] = line.lstrip("✅ ").strip()
            continue
        if section == "head":
            if not d["name"]:
                d["name"], d["locality"] = _split_name(line)
                continue
            mb = re.search(r"\bby\s+(.+?)\.?\s*$", line, re.I)
            named = ("project" in low or "residential" in low or "commercial" in low)
            if mb and (named or len(line) <= 40):
                d["developer"] = mb.group(1).strip().rstrip(".")
                if named:
                    d["property_type"] = re.split(r"\s+Project\b", line, flags=re.I)[0].strip()
            elif not d["notes"]:
                d["notes"] = line
        elif section == "highlights":
            d["highlights"] += line.lstrip("•✔️ ").strip() + "\n"
        elif section == "interiors":
            d["interiors"] += line.lstrip("•🔹 ").strip() + "\n"
        elif section == "connectivity":
            d["connectivity"] = (d["connectivity"] + " " + _LEAD_MARKS.sub("", line)).strip()
    _fill_from_blurb(d, text)
    d["tags"] = _make_tags(d, text)
    return d


def _split_name(line):
    """'Surya Heritage (B), Mira Road (E)' -> name and locality."""
    clean = _clean_name(line)
    parts = [p.strip() for p in re.split(r"[,|]", clean) if p.strip()]
    name = parts[0] if parts else clean
    if name.isupper():  # 'GREEN VALLEY' -> 'Green Valley'
        name = name.title()
    locality = parts[-1] if len(parts) > 1 and len(parts[-1]) <= 40 else ""
    return name, locality


def _make_tags(d, text):
    blob = " ".join([d["name"], d["locality"], d["developer"], d["address"], d["connectivity"]])
    words = [w for w in re.findall(r"[A-Za-z]{4,}", blob) if w.lower() not in
             ("project", "premium", "residential", "commercial", "registered", "close")]
    bhks = sorted({c["label"].lower() for c in d["configs"] if c["label"]})
    extra = [k for k in ("vaastu", "elevator", "cctv", "parking", "solar", "earthquake")
             if k in text.lower()]
    return ", ".join(dict.fromkeys(
        ([d["locality"].lower()] if d["locality"] else []) + bhks
        + [w.lower() for w in words[:8]] + extra))


@app.route("/api/parse", methods=["POST"])
@login_required
def api_parse():
    text = (request.get_json(silent=True) or {}).get("text", "")
    d = parse_listing(text)
    d["counts"] = {
        "configs": len(d["configs"]),
        "highlights": d["highlights"].count("\n"),
        "interiors": d["interiors"].count("\n"),
        "tags": len([t for t in d["tags"].split(",") if t.strip()]),
    }
    return jsonify(d)


# ------------------------------------------------------------------ media ---

def shrink_photo(path, name, limit=PHOTO_LIMIT):
    """Keep every stored photo under 1 MB.

    The browser already shrinks them, but a photo that arrives another way (an
    old page, a phone that skipped the script) is shrunk here too, so a listing
    with ten photos never turns into a slow page or a heavy PDF. Returns the
    file name to record — a PNG that had to be re-encoded becomes a .jpg.
    """
    try:
        if os.path.getsize(path) <= limit:
            return name
        from PIL import Image
        img = Image.open(path).convert("RGB")
        for edge in (1800, 1500, 1200, 1000, 800):
            frame = img.copy()
            frame.thumbnail((edge, edge), Image.LANCZOS)
            for quality in (86, 78, 70, 62, 54):
                buf = io.BytesIO()
                frame.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
                if buf.tell() <= limit:
                    new = os.path.splitext(name)[0] + ".jpg"
                    with open(os.path.join(UPLOAD_DIR, new), "wb") as fh:
                        fh.write(buf.getvalue())
                    if new != name and os.path.isfile(path):
                        os.remove(path)
                    return new
    except Exception:
        return name       # an unreadable file must not cost the whole save
    return name


def save_files(pid, files, kind):
    allowed = PHOTO_EXT if kind == "photo" else VIDEO_EXT
    out = []
    for f in files:
        if not f or not f.filename:
            continue
        ext = os.path.splitext(secure_filename(f.filename))[1].lower()
        if ext not in allowed:
            continue
        name = f"{pid}-{secrets.token_hex(4)}{ext}"
        f.save(os.path.join(UPLOAD_DIR, name))
        if kind == "photo":
            name = shrink_photo(os.path.join(UPLOAD_DIR, name), name)
        out.append({"kind": kind, "path": "uploads/" + name})
    return out


def remove_media(paths):
    for p in paths:
        fp = os.path.join("static", p)
        if p and os.path.isfile(fp):
            try:
                os.remove(fp)
            except OSError:
                pass


def make_slug(name):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return f"{base}-{secrets.token_hex(2)}"


# --------------------------------------------------------- excel importer ---

FIELD_MAP = {
    "name": ("project name", "project", "name", "property name", "property",
             "scheme", "building", "site"),
    "developer": ("builder", "developer", "company", "builder name",
                  "developer name"),
    "locality": ("locality", "location", "area", "place"),
    "address": ("address", "property address", "site address"),
    "city": ("city", "district"),
    "rera": ("rera", "maharera", "rera number", "rera no"),
    "highlights": ("highlights", "amenities", "features"),
    "interiors": ("interiors", "specifications", "finish"),
    "connectivity": ("connectivity",),
    "tags": ("tags", "keywords"),
    "notes": ("notes", "remarks", "description", "details", "comment"),
    "price": ("price", "cost", "expected price", "selling price", "amount",
              "rate", "total price", "all inclusive price"),
    "carpet": ("size", "area", "carpet area", "built up area", "sqft", "sq ft",
               "super area", "carpet"),
    "config": ("configuration", "type", "config", "bhk"),
}
BHK_RE = re.compile(r"^(\d+)\s*bhk\b(.*)$")


def _cell(v):
    """Any sheet cell → clean string."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _norm(h):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(h).lower())).strip()


def read_sheet(stream, filename):
    """xlsx / csv upload → list of rows (list of raw cells)."""
    name = filename.lower()
    if name.endswith((".csv", ".txt")):
        import csv
        import io
        raw = stream.read()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        return [row for row in csv.reader(io.StringIO(text))
                if any(str(x).strip() for x in row)]
    if name.endswith((".xlsx", ".xlsm")):
        import io
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(stream.read()), read_only=True, data_only=True)
        rows = [[c.value for c in row] for row in wb.active.iter_rows()]
        wb.close()
        return [r for r in rows if any(_cell(v) for v in r)]
    return None  # unsupported (.xls etc.)


def auto_tags(d):
    """Search keywords from the core fields, like the paste parser does."""
    blob = " ".join([d["name"], d["locality"], d["developer"], d["address"],
                     d["connectivity"], d["highlights"], d["interiors"]])
    words = [w for w in re.findall(r"[A-Za-z]{4,}", blob) if w.lower() not in
             ("project", "premium", "residential", "commercial", "registered",
              "lakh", "lac", "crore")]
    bhks = sorted({c["label"].lower() for c in d["configs"]})
    parts = [t.strip().lower() for t in (d.get("tags") or "").split(",") if t.strip()]
    d["tags"] = ", ".join(dict.fromkeys(
        [d["locality"].lower()] + bhks + parts + [w.lower() for w in words[:10]]))
    return d


def map_sheet(rows):
    """Sheet rows → list of property dicts (first non-empty row = headers)."""
    header = [_norm(c) for c in rows[0]]
    col_field, col_bhk = {}, {}          # index → field name / (bhk, kind)
    for i, h in enumerate(header):
        if not h:
            continue
        m = BHK_RE.match(h)
        if m:
            kind = "price" if any(k in m.group(2) for k in ("price", "cost", "rate", "amount", "₹")) else "carpet"
            col_bhk[i] = (m.group(1) + " BHK", kind)
            continue
        for field, keys in FIELD_MAP.items():
            if h in keys:
                col_field[i] = field
                break
        else:
            for field, keys in FIELD_MAP.items():      # loose contains-match
                if any(k in h or h in k for k in keys):
                    col_field[i] = field
                    break
    # headerless sheet? fall back to the paste parser on every line
    if not col_field and not col_bhk:
        out = []
        for r in rows:
            d = parse_listing("\n".join(_cell(v) for v in r if _cell(v)))
            if d["name"]:
                d = auto_tags(d)
                out.append(d)
        return out

    props = []
    for r in rows[1:]:
        r = list(r) + [""] * (len(header) - len(r))
        d = {k: "" for k in TEXT_FIELDS}
        d["configs"] = []
        by_bhk = {}
        for i, field in col_field.items():
            v = _cell(r[i] if i < len(r) else "")
            if not v:
                continue
            if field in ("highlights", "interiors"):
                d[field] = (d[field] + "\n" if d[field] else "") + \
                    "\n".join(x.strip() for x in re.split(r"[;\n]", v) if x.strip())
            elif field in ("price", "carpet", "config"):
                by_bhk.setdefault("_plain", {})[field] = v
            else:
                d[field] = v
        for i, (label, kind) in col_bhk.items():
            v = _cell(r[i] if i < len(r) else "")
            if v:
                by_bhk.setdefault(label, {})[kind] = v
        for label, vals in by_bhk.items():
            if label == "_plain":
                label = vals.get("config", "") or "Unit"
            price = vals.get("price", "")
            if price and not price.startswith(("₹", "Rs")):
                price = "₹" + price
            carpet = vals.get("carpet", "")
            if carpet and "bhk" in carpet.lower():
                carpet = ""
            if price or carpet:
                d["configs"].append({"label": label, "carpet": carpet,
                                     "price": price or "On request"})
        # a long description cell may hold the full card → parse it
        if len(d["notes"]) > 80 and ("\n" in d["notes"] or "BHK" in d["notes"]):
            p = parse_listing(d["notes"])
            for k in TEXT_FIELDS:
                if k != "configs" and not d[k] and p.get(k):
                    d[k] = p[k]
            if not d["configs"] and p["configs"]:
                d["configs"] = p["configs"]
        if d["name"]:
            props.append(auto_tags(d))
    return props


@app.route("/import-excel", methods=["GET", "POST"])
@login_required
def import_excel():
    if request.method == "POST":
        if request.form.get("confirm") == "1":
            items = json.loads(request.form["payload"])
            db = get_db()
            for d in items:
                configs = d.pop("configs", [])
                db.execute(
                    """INSERT INTO properties (name, developer, property_type, locality,
                       address, city, rera, configs, highlights, interiors, connectivity,
                       tags, notes, media, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (d.get("name", "Untitled"), d.get("developer", ""),
                     d.get("property_type", ""), d.get("locality", ""),
                     d.get("address", ""), d.get("city", ""), d.get("rera", ""),
                     json.dumps(configs, ensure_ascii=False), d.get("highlights", ""),
                     d.get("interiors", ""), d.get("connectivity", ""), d.get("tags", ""),
                     d.get("notes", ""), "[]",
                     datetime.now().isoformat(timespec="seconds")),
                )
            db.commit()
            flash(f"{len(items)} listing{'s' if len(items) != 1 else ''} imported — saved as drafts.")
            return redirect(url_for("dashboard"))
        f = request.files.get("sheet")
        if not f or not f.filename:
            flash("Choose an Excel (.xlsx) or CSV file first.")
            return redirect(url_for("import_excel"))
        rows = read_sheet(f.stream, f.filename)
        if rows is None:
            flash("Old .xls format is not supported — open the file in Excel and "
                  "save it as .xlsx or .csv, then upload again.")
            return redirect(url_for("import_excel"))
        if not rows:
            flash("The file looks empty — no rows to import.")
            return redirect(url_for("import_excel"))
        items = map_sheet(rows)
        if not items:
            flash("No property rows detected. Make sure the first row has headers "
                  "like Project, Location, Price.")
            return redirect(url_for("import_excel"))
        return render_template("import_excel.html", items=items,
                               payload=json.dumps(items, ensure_ascii=False),
                               skipped=max(0, len(rows) - 1 - len(items)))
    return render_template("import_excel.html", items=None, payload=None, skipped=0)


def stale_watch(items, db):
    """Things that are going quiet: old drafts, dead listings, missed calls.

    Shown as one strip on the desk so nothing sits forgotten by accident.
    """
    now = datetime.now()
    drafts, quiet = [], []
    for d in items:
        try:
            age = (now - datetime.fromisoformat(d["created_at"])).days
        except (TypeError, ValueError):
            age = 0
        row = {"id": d["id"], "name": d["name"], "age": age, "enq": d["enq"]}
        if not d["published"] and age >= 7:
            drafts.append(row)
        elif d["published"] and age >= 14 and not d["enq"]:
            quiet.append(row)
    today = now.date().isoformat()
    soon = (now - timedelta(days=3)).isoformat()
    overdue = db.execute(
        "SELECT e.*, p.name AS pname FROM enquiries e"
        " LEFT JOIN properties p ON p.id=e.property_id"
        " WHERE e.follow_up<>'' AND e.follow_up<=? AND e.stage NOT IN ('Closed','Not interested')"
        " ORDER BY e.follow_up LIMIT 6", (today,)).fetchall()
    waiting = db.execute(
        "SELECT e.*, p.name AS pname FROM enquiries e"
        " LEFT JOIN properties p ON p.id=e.property_id"
        " WHERE e.stage='New' AND e.created_at<=?"
        " ORDER BY e.id ASC LIMIT 6", (soon,)).fetchall()
    drafts.sort(key=lambda x: -x["age"])
    quiet.sort(key=lambda x: -x["age"])
    return {"drafts": drafts[:5], "quiet": quiet[:5], "overdue": overdue,
            "waiting": waiting, "count": len(drafts) + len(quiet) + len(overdue) + len(waiting)}


def desk_flow(items, db):
    """The five steps of the desk, with today's numbers under each one.

    So a single glance answers "what is going on": what was added, what is
    live, which way buyers came in, what is waiting to be called, and whether
    the phone alert and the saved copy are switched on at all.
    """
    live = sum(1 for d in items if d.get("published"))
    by_source = {}
    for source, count in db.execute("SELECT source, COUNT(*) FROM enquiries GROUP BY source"):
        by_source[source or ENQ_DEFAULT_SOURCE] = count
    # where the buyers actually came from, biggest channel first; a walk-in
    # did not come through a link, so it is not listed here
    channels = [(ENQ_SOURCES.get(k, "Other"), n) for k, n in
                sorted(by_source.items(), key=lambda kv: -kv[1]) if k in ENQ_SOURCES
                and k != "walkin"]
    return {
        "projects": len(items),
        "live": live,
        "drafts": len(items) - live,
        "channels": " · ".join("%s %d" % (label, n) for label, n in channels[:3]),
        "enquiries": db.execute("SELECT COUNT(*) FROM enquiries").fetchone()[0],
        "new": db.execute("SELECT COUNT(*) FROM enquiries WHERE stage='New'").fetchone()[0],
        "alerts": notify.on(),
        "copies": mirror.on(),
    }


# ------------------------------------------------------------------ routes --

@app.route("/")
@login_required
def dashboard():
    rows = owner_rows()
    query = request.args.get("q", "").strip()
    results = rank_properties(query, rows) if query else []
    all_items = [flatten(r) for r in rows]
    for item in all_items:
        item["enq"] = enquiry_count(item["id"])
    return render_template("index.html", query=query, results=results,
                           all=all_items, total=len(rows))


@app.route("/paste", methods=["POST"])
@login_required
def paste_listing():
    """One box, one press: read the pasted details, save them, hand back a link.

    This is the whole point of the desk — somebody arrives with the text they
    already have (a WhatsApp forward, a brochure, an Excel row) and leaves
    with a link. Photos can ride along with the paste; the live switch and
    the video link wait on the next page, so nothing else is asked here.
    """
    text = (request.form.get("text") or "").strip()
    if len(text) < 8:
        flash("Paste the project details first — two lines are enough.")
        return redirect(url_for("dashboard"))
    d = parse_listing(text)
    name = (d.get("name") or "").strip()
    if not name:
        # nothing that reads as a name; the text goes back with them so the
        # paste is not lost and the form can fill the rest
        flash("Could not pick out a project name from that — type it in the form below.")
        return redirect(url_for("new_listing", text=text))
    db = get_db()
    same = db.execute("SELECT id, name FROM properties WHERE lower(name)=?",
                      (name.lower(),)).fetchone()
    if same:
        # the same project pasted twice would mean two links for one project
        flash("“%s” is already here — opened it." % same["name"])
        return redirect(url_for("property_detail", pid=same["id"]))
    cur = db.execute(
        """INSERT INTO properties (name, developer, property_type, locality,
           address, city, rera, configs, highlights, interiors, connectivity, tags,
           notes, media, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (name, d["developer"], d["property_type"], d["locality"], d["address"], d["city"],
         d["rera"], json.dumps(d["configs"], ensure_ascii=False), d["highlights"],
         d["interiors"], d["connectivity"], d["tags"], d["notes"], "[]",
         datetime.now().isoformat(timespec="seconds")),
    )
    pid = cur.lastrowid
    db.execute("UPDATE properties SET slug=? WHERE id=?", (make_slug(name), pid))
    media = save_files(pid, request.files.getlist("photos"), "photo")
    if media:
        db.execute("UPDATE properties SET media=? WHERE id=?",
                   (json.dumps(media, ensure_ascii=False), pid))
    db.commit()
    flash("Link ready — photos are on it. Make it live when you want." if media
          else "Link ready. Add photos if you have them, then make it live.")
    return redirect(url_for("property_detail", pid=pid))


@app.route("/api/suggest")
@login_required
def api_suggest():
    q = request.args.get("q", "").lower().strip()
    if not q:
        return jsonify([])
    seen, out = set(), []
    for row in owner_rows():
        d = flatten(row)
        words = [d["name"], d["locality"], d["developer"], d["city"]]
        words += [t.strip() for t in (d["tags"] or "").split(",") if t.strip()]
        words += [c["label"] for c in d["configs_list"]]
        for w in words:
            wl = w.lower()
            if q in wl and wl not in seen:
                seen.add(wl)
                out.append(w)
    return jsonify(out[:8])


def form_to_row(f, configs):
    g_ = lambda k: (f.get(k) or "").strip()
    return (g_("name"), g_("developer"), g_("property_type"), g_("locality"),
            g_("address"), g_("city"), g_("rera"), json.dumps(configs, ensure_ascii=False),
            g_("highlights"), g_("interiors"), g_("connectivity"), g_("tags"), g_("notes"))


def read_configs(f):
    configs = []
    for label, carpet, price in zip(f.getlist("cfg_label"), f.getlist("cfg_carpet"),
                                    f.getlist("cfg_price")):
        if label.strip():
            configs.append({"label": label.strip(), "carpet": carpet.strip(),
                            "price": price.strip()})
    return configs


@app.route("/new", methods=["GET", "POST"])
@login_required
def new_listing():
    if request.method == "POST":
        f = request.form
        if not (f.get("name") or "").strip():
            flash("Project name is required.")
            return redirect(url_for("new_listing"))
        db = get_db()
        cur = db.execute(
            """INSERT INTO properties (name, developer, property_type, locality,
               address, city, rera, configs, highlights, interiors, connectivity, tags,
               notes, media, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            form_to_row(f, read_configs(f)) + ("[]",
             datetime.now().isoformat(timespec="seconds")),
        )
        pid = cur.lastrowid
        media = save_files(pid, request.files.getlist("photos"), "photo")
        media += save_files(pid, [request.files.get("video_file")], "video")
        if f.get("video_url", "").strip():
            # a pasted link is cleaned up into the address a player accepts,
            # so a YouTube or Drive link actually plays instead of blanking out
            media.append({"kind": "video", **videolink.playable(f["video_url"])})
        db.execute("UPDATE properties SET media=? WHERE id=?",
                   (json.dumps(media, ensure_ascii=False), pid))
        if f.get("action") == "publish":
            db.execute("UPDATE properties SET published=1 WHERE id=?", (pid,))
        # every listing gets its share link the moment it is saved,
        # not only after publish — a draft link works as a private preview
        db.execute("UPDATE properties SET slug=? WHERE id=? AND slug=''",
                   (make_slug((f.get("name") or "listing").strip() or "listing"), pid))
        db.commit()
        flash("Saved — share link is ready." + (" Listing is live." if f.get("action") == "publish" else ""))
        return redirect(url_for("property_detail", pid=pid))
    return render_template("form.html", d=None, prefill=request.args.get("text", ""))


@app.route("/edit/<int:pid>", methods=["GET", "POST"])
@login_required
def edit_listing(pid):
    db = get_db()
    row = db.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        f = request.form
        media = json.loads(row["media"] or "[]")
        deleted = f.getlist("media_del")
        remove_media(deleted)
        # a photo or an uploaded video has a path; a pasted link only has its
        # address, so both are matched by whichever one the item carries
        media = [m for m in media if (m.get("path") or m.get("url")) not in deleted]
        # the one link box replaces the link it already had, so saving twice
        # does not pile two copies of the same walkthrough onto the listing
        media = [m for m in media if m.get("path") or not m.get("url")]
        media += save_files(pid, request.files.getlist("photos"), "photo")
        media += save_files(pid, [request.files.get("video_file")], "video")
        if f.get("video_url", "").strip():
            media.append({"kind": "video", **videolink.playable(f["video_url"])})
        db.execute(
            """UPDATE properties SET name=?, developer=?, property_type=?, locality=?,
               address=?, city=?, rera=?, configs=?, highlights=?, interiors=?,
               connectivity=?, tags=?, notes=?, media=? WHERE id=?""",
            form_to_row(f, read_configs(f)) + (json.dumps(media, ensure_ascii=False), pid),
        )
        if f.get("action") == "publish":
            db.execute("UPDATE properties SET published=1 WHERE id=?", (pid,))
        db.execute("UPDATE properties SET slug=? WHERE id=? AND slug=''",
                   (make_slug((f.get("name") or row["name"] or "listing").strip() or "listing"), pid))
        db.commit()
        flash("Changes saved — share link is ready.")
        return redirect(url_for("property_detail", pid=pid))
    d = dict(row)
    d["configs_list"] = json.loads(d.get("configs") or "[]")
    d["media_list"] = json.loads(d.get("media") or "[]")
    d["highlights"] = d["highlights"] or ""
    d["interiors"] = d["interiors"] or ""
    return render_template("form.html", d=d)


@app.route("/publish/<int:pid>", methods=["POST"])
@login_required
def publish(pid):
    db = get_db()
    row = db.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row:
        slug = row["slug"] or make_slug(row["name"])
        db.execute("UPDATE properties SET published=1, slug=? WHERE id=?", (slug, pid))
        db.commit()
        flash("Listing is live.")
    return redirect(url_for("property_detail", pid=pid))


@app.route("/unpublish/<int:pid>", methods=["POST"])
@login_required
def unpublish(pid):
    get_db().execute("UPDATE properties SET published=0 WHERE id=?", (pid,))
    get_db().commit()
    flash("Listing set to draft.")
    return redirect(url_for("property_detail", pid=pid))


@app.route("/property/<int:pid>")
@login_required
def property_detail(pid):
    row = get_db().execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    d = flatten(row)
    d["highlights"] = row["highlights"] or ""
    d["interiors"] = row["interiors"] or ""
    enqs = get_db().execute(
        "SELECT * FROM enquiries WHERE property_id=? ORDER BY id DESC", (pid,)).fetchall()
    return render_template("property.html", d=d, wa=wa_text(d), enqs=enqs,
                           copy=marketing_copy(d), reel=_reels().get(str(pid), ""),
                           stages=ENQ_STAGES, sources=ENQ_SOURCES)


@app.route("/property/<int:pid>/photo-order", methods=["POST"])
@login_required
def photo_order(pid):
    """The first photo is the cover — it is what buyers see in search and in a
    WhatsApp preview. Arrows move a photo, the star makes it the cover."""
    db = get_db()
    row = db.execute("SELECT media FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    media = json.loads(row["media"] or "[]")
    path = request.form.get("path", "")
    move = request.form.get("move", "")
    slots = [i for i, m in enumerate(media) if m.get("kind") == "photo" and m.get("path")]
    mine = next((i for i in slots if media[i]["path"] == path), None)
    if mine is None:
        flash("That photo is not on this project any more.")
        return redirect(url_for("property_detail", pid=pid))
    where = slots.index(mine)
    if move == "cover" and where:
        media.insert(slots[0], media.pop(mine))
        flash("That photo is now the cover — buyers see it first everywhere.")
    elif move in ("left", "right"):
        target = where + (-1 if move == "left" else 1)
        if not 0 <= target < len(slots):
            return redirect(url_for("property_detail", pid=pid))
        other = slots[target]
        media[mine], media[other] = media[other], media[mine]
        flash("Photo order saved.")
    else:
        return redirect(url_for("property_detail", pid=pid))
    db.execute("UPDATE properties SET media=? WHERE id=?",
               (json.dumps(media, ensure_ascii=False), pid))
    db.commit()
    return redirect(url_for("property_detail", pid=pid))


@app.route("/send/<int:pid>")
@login_required
def send_many(pid):
    """One message, a list of buyers.

    WhatsApp opens one chat at a time, so this page does the tedious part:
    it cleans up the numbers, lines them up with the message ready, and keeps
    a tick against each one so half-sent lists do not get a second copy.
    """
    row = get_db().execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    d = flatten(row)
    link = (url_for("public_listing", slug=d["slug"], src="whatsapp", _external=True)
            if d.get("slug") else "")
    message = wa_text(d) + (("\n\n" + link) if link else "")
    return render_template("send_many.html", d=d, message=message, link=link)


@app.route("/duplicate/<int:pid>", methods=["POST"])
@login_required
def duplicate_property(pid):
    """Same sizes and text for the next tower or phase. Photos start empty,
    because those are almost never the new ones."""
    db = get_db()
    row = db.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    copy = dict(row)
    copy["name"] = (row["name"] or "Project") + " (copy)"
    copy["slug"] = make_slug(copy["name"])
    copy["media"] = "[]"
    copy["published"] = 0
    copy["created_at"] = datetime.now().isoformat(timespec="seconds")
    new_id = _insert_row(db, "properties", copy)
    db.commit()
    flash("Copied as a draft — rename it, add this phase's photos, then make it live.")
    return redirect(url_for("edit_listing", pid=new_id))


@app.route("/delete/<int:pid>", methods=["POST"])
@login_required
def delete_property(pid):
    db = get_db()
    row = db.execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row:
        for m in json.loads(row["media"] or "[]"):
            if m.get("path"):
                remove_media([m["path"]])
        db.execute("DELETE FROM properties WHERE id=?", (pid,))
        db.execute("DELETE FROM enquiries WHERE property_id=?", (pid,))
        db.commit()
        flash("“%s” was deleted, along with its enquiries." % (row["name"] or "That project"))
    else:
        flash("That project was already gone.")
    return redirect(url_for("dashboard"))


# ------------------------------------------------------- public listing ----

@app.route("/l/<slug>")
def public_listing(slug):
    # the unguessable slug is the access rule: published pages are listed
    # in sitemap/robots, draft slugs stay out of search and act as previews
    row = get_db().execute(
        "SELECT * FROM properties WHERE slug=?", (slug,)).fetchone()
    if row is None:
        return render_template("notfound.html"), 404
    d = flatten(row)
    d["highlights"] = row["highlights"] or ""
    d["interiors"] = row["interiors"] or ""
    mc = marketing_copy(d)
    seo = {
        "title": mc["seo_title"], "description": mc["meta_description"],
        "image": (url_for("static", filename=d["cover"], _external=True) if d.get("cover") else ""),
        "url": url_for("public_listing", slug=slug, _external=True), "type": "website",
    }
    jsonld = {
        "@context": "https://schema.org", "@type": "Residence" if d.get("property_type") else "Product",
        "name": d["name"], "description": mc["meta_description"],
        "address": {"@type": "PostalAddress",
                    "addressLocality": d.get("locality", ""), "addressRegion": d.get("city", "")},
        "image": seo["image"], "url": seo["url"],
        "offers": {"@type": "Offer", "priceCurrency": "INR",
                   "availability": "https://schema.org/InStock"},
    }
    # ?src=qr / ?src=whatsapp … carried into the enquiry so the owner sees
    # which channel actually brought the buyer in
    src = _source(request.args.get("src"))
    return render_template("listing.html", d=d, seo=seo, jsonld=jsonld, copy=mc, src=src)


@app.route("/l/<slug>/enquiry", methods=["POST"])
def public_enquiry(slug):
    row = get_db().execute(
        "SELECT * FROM properties WHERE slug=?", (slug,)).fetchone()
    if row is None:
        return redirect(url_for("public_listing", slug=slug))
    f = request.form
    name, phone = f.get("name", "").strip(), re.sub(r"\D", "", f.get("phone", ""))[-10:]
    if not name or len(phone) != 10:
        flash("Please enter your name and a valid 10-digit mobile number.")
        return redirect(url_for("public_listing", slug=slug))
    get_db().execute(
        "INSERT INTO enquiries (property_id, name, phone, message, created_at, stage, source)"
        " VALUES (?,?,?,?,?,?,?)",
        (row["id"], name, phone, f.get("message", "").strip(),
         datetime.now().isoformat(timespec="seconds"), "New",
         _source(f.get("source"))),
    )
    get_db().commit()
    # the lead is safe on disk now; the phone alert follows in the background
    notify.alert(row["name"] or "a project", name, phone, f.get("message", "").strip(),
                 url_for("public_listing", slug=slug, _external=True))
    flash("Enquiry sent — the owner will contact you shortly.")
    return redirect(url_for("public_listing", slug=slug))


# ------------------------------------------------------- brand settings ----

@app.route("/brand", methods=["GET", "POST"])
@login_required
def brand_settings():
    b = load_brand()
    if request.method == "POST":
        logo = b["logo"]
        f = request.files.get("logo_file")
        if f and f.filename:
            ext = os.path.splitext(secure_filename(f.filename))[1].lower()
            if ext in PHOTO_EXT:
                name = "brand-logo-" + secrets.token_hex(4) + ext
                f.save(os.path.join(UPLOAD_DIR, name))
                logo = "uploads/" + name
        data = {k: request.form.get(k, "") for k in DEFAULT_BRAND if k != "logo"}
        data["logo"] = logo
        save_brand(data)
        flash("Brand details saved — they now appear on every public page and share card.")
        return redirect(url_for("brand_settings"))
    return render_template("brand.html", b=b)


# --------------------------------------------------------------- tools -----
# QR code + PDF brochure are made here on the machine. If the two libraries
# are missing the rest of the desk still works — the pages just say so.
try:
    from brochure import build as build_brochure
    from qrcodes import qr_png, qr_svg
    SHARE_TOOLS = True
except Exception:
    SHARE_TOOLS = False


def share_url(slug, src="qr", external=True):
    """The public link with the channel tag already on it."""
    return url_for("public_listing", slug=slug, src=src, _external=external)


@app.route("/l/<slug>/qr.svg")
def listing_qr_svg(slug):
    row = get_db().execute(
        "SELECT slug FROM properties WHERE slug=? AND slug<>''", (slug,)).fetchone()
    if row is None or not SHARE_TOOLS:
        return render_template("notfound.html"), 404
    size = max(120, min(900, int(request.args.get("size", 260))))
    res = Response(qr_svg(share_url(slug), size=size), mimetype="image/svg+xml")
    res.headers["Cache-Control"] = "public, max-age=3600"
    return res


@app.route("/l/<slug>/qr.png")
def listing_qr_png(slug):
    row = get_db().execute(
        "SELECT slug FROM properties WHERE slug=? AND slug<>''", (slug,)).fetchone()
    if row is None or not SHARE_TOOLS:
        return render_template("notfound.html"), 404
    png = qr_png(share_url(slug), scale=max(3, int(request.args.get("scale", 8))))
    if png is None:
        return redirect(url_for("listing_qr_svg", slug=slug))
    res = Response(png, mimetype="image/png")
    res.headers["Cache-Control"] = "public, max-age=3600"
    return res


@app.route("/property/<int:pid>/brochure.pdf")
@login_required
def property_brochure(pid):
    row = get_db().execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    if not SHARE_TOOLS:
        flash("PDF brochure needs the qrcode and reportlab packages. "
              "Run: pip install -r requirements.txt")
        return redirect(url_for("property_detail", pid=pid))
    d = flatten(row)
    d["highlights"] = row["highlights"] or ""
    d["interiors"] = row["interiors"] or ""
    pdf = build_brochure(d, load_brand(), share_url(row["slug"] or ""))
    safe = re.sub(r"[^a-z0-9]+", "-", (row["name"] or "brochure").lower()).strip("-")[:48]
    res = Response(pdf, mimetype="application/pdf")
    res.headers["Content-Disposition"] = f'attachment; filename="{safe or "brochure"}.pdf"'
    return res


# ------------------------------------------------------ public portfolio ---

@app.route("/portfolio")
def portfolio():
    """One public page with every live project — what a buyer browses."""
    rows = get_db().execute(
        "SELECT * FROM properties WHERE published=1 AND slug<>'' ORDER BY id DESC"
    ).fetchall()
    items = [flatten(r) for r in rows]
    brand = load_brand()
    seo = {
        "title": f"Our Projects — {brand['agency']}" if brand.get("agency")
                 else "Our Projects",
        "description": (f"See every {brand['agency']} project in one place — "
                        f"{len(items)} live listing{'s' if len(items) != 1 else ''} "
                        "with sizes, prices, photos and a direct enquiry line.")[:158],
        "image": "", "url": url_for("portfolio", _external=True), "type": "website",
    }
    jsonld = {
        "@context": "https://schema.org", "@type": "ItemList",
        "name": seo["title"],
        "itemListElement": [{"@type": "ListItem", "position": i + 1,
                             "name": it["name"], "url": seo["url"].rstrip("/") + f"/l/{it['slug']}"}
                            for i, it in enumerate(items[:60])],
    }
    return render_template("portfolio.html", items=items, seo=seo, jsonld=jsonld)


# ------------------------------------------------------------- mini CRM ----

@app.route("/enquiries")
@login_required
def enquiries():
    """Every buyer enquiry in one list, with the stage and channel you set."""
    db = get_db()
    stage = request.args.get("stage", "").strip()
    source = request.args.get("source", "").strip()
    pid = request.args.get("property", "").strip()
    q = request.args.get("q", "").strip()
    sql = ("SELECT e.*, p.name AS pname, p.slug AS pslug, p.published AS ppub "
           "FROM enquiries e LEFT JOIN properties p ON p.id = e.property_id WHERE 1=1")
    args = []
    if stage in ENQ_STAGES:
        sql += " AND e.stage=?"
        args.append(stage)
    if source in ENQ_SOURCES:
        sql += " AND e.source=?"
        args.append(source)
    if pid.isdigit():
        sql += " AND e.property_id=?"
        args.append(int(pid))
    if q:
        sql += " AND (e.name LIKE ? OR e.phone LIKE ? OR p.name LIKE ?)"
        args += [f"%{q}%"] * 3
    sql += " ORDER BY (e.stage='New') DESC, e.id DESC LIMIT 400"
    rows = db.execute(sql, args).fetchall()
    listings = db.execute(
        "SELECT id, name FROM properties ORDER BY id DESC").fetchall()
    counts = {r["stage"]: r["c"] for r in db.execute(
        "SELECT stage, COUNT(*) c FROM enquiries GROUP BY stage")}
    return render_template("enquiries.html", rows=rows, listings=listings,
                           stages=ENQ_STAGES, sources=ENQ_SOURCES,
                           stage=stage, source=source, pid=pid, q=q, counts=counts,
                           total=db.execute("SELECT COUNT(*) c FROM enquiries").fetchone()["c"])


@app.route("/enquiry/<int:eid>/update", methods=["POST"])
@login_required
def enquiry_update(eid):
    db = get_db()
    row = db.execute("SELECT * FROM enquiries WHERE id=?", (eid,)).fetchone()
    if row is None:
        return redirect(url_for("enquiries"))
    f = request.form
    stage = _stage(f.get("stage"), row["stage"])
    source = _source(f.get("source"), row["source"])
    db.execute("UPDATE enquiries SET stage=?, source=?, follow_up=?, note=? WHERE id=?",
               (stage, source, _date(f.get("follow_up")),
                (f.get("note") or "").strip()[:400], eid))
    db.commit()
    flash(f"Saved — {row['name']} is now “{stage}”.")
    return redirect(safe_next(f.get("next")))


# --------------------------------------------------------- bulk actions ----

@app.route("/bulk", methods=["POST"])
@login_required
def bulk():
    """Do one thing to several ticked listings: publish, or make the files."""
    db = get_db()
    ids = [int(x) for x in request.form.getlist("ids") if str(x).isdigit()]
    action = request.form.get("do", "")
    if not ids:
        flash("Tick at least one listing first.")
        return redirect(url_for("dashboard"))
    marks = ",".join("?" * len(ids))
    rows = db.execute(f"SELECT * FROM properties WHERE id IN ({marks})", ids).fetchall()
    brand = load_brand()

    if action in ("publish", "unpublish"):
        flag = 1 if action == "publish" else 0
        for r in rows:
            slug = r["slug"] or make_slug((r["name"] or "listing").strip() or "listing")
            db.execute("UPDATE properties SET published=?, slug=? WHERE id=?",
                       (flag, slug, r["id"]))
        db.commit()
        flash(f"{len(rows)} listing{'s' if len(rows) != 1 else ''} "
              + ("are now live." if flag else "are now drafts."))
        return redirect(url_for("dashboard"))

    if action == "reels":
        made, skipped = 0, []
        for r in rows[:8]:
            d = flatten(r)
            res = build_reel(d, brand, f"reel-{r['id']}-{secrets.token_hex(3)}.mp4")
            if res.get("error"):
                skipped.append(f"{r['name']}: {res['error']}")
            else:
                made += 1
        extra = "" if len(rows) <= 8 else f" ({len(rows) - 8} left for the next run)"
        flash(f"{made} reel{'s' if made != 1 else ''} ready{extra}."
              + (" " + skipped[0] if skipped else "")
              + " Open each listing to download it.")
        return redirect(url_for("dashboard"))

    if action == "brochures":
        if not SHARE_TOOLS:
            flash("PDF brochures need the qrcode and reportlab packages. "
                  "Run: pip install -r requirements.txt")
            return redirect(url_for("dashboard"))
        buf = io.BytesIO()
        used = set()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for r in rows:
                d = flatten(r)
                d["highlights"] = r["highlights"] or ""
                d["interiors"] = r["interiors"] or ""
                safe = re.sub(r"[^a-z0-9]+", "-",
                              (r["name"] or "brochure").lower()).strip("-")[:48] or "brochure"
                while safe in used:
                    safe += "-x"
                used.add(safe)
                z.writestr(f"{safe}.pdf",
                           build_brochure(d, brand, share_url(r["slug"] or "")))
        res = Response(buf.getvalue(), mimetype="application/zip")
        res.headers["Content-Disposition"] = 'attachment; filename="brochures.zip"'
        return res

    flash("Choose what to do with the ticked listings.")
    return redirect(url_for("dashboard"))


# ------------------------------------------------------ duplicate guard ----

def _norm_name(s):
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).replace("  ", " ").strip()


@app.route("/api/duplicate")
@login_required
def api_duplicate():
    """Has this project already been added? Called while the name is typed."""
    name = _norm_name(request.args.get("name", ""))
    skip = (request.args.get("exclude", "") or "").strip()
    if len(name) < 3:
        return jsonify([])
    out = []
    for row in owner_rows():
        d = flatten(row)
        if skip.isdigit() and d["id"] == int(skip):
            continue
        other = _norm_name(d["name"])
        ratio = difflib.SequenceMatcher(None, name, other).ratio()
        here = _norm_name(d.get("locality", ""))
        same_place = bool(here) and (here in name or name in here)
        if ratio >= 0.62 or (ratio >= 0.45 and same_place):
            out.append({"id": d["id"], "name": d["name"], "locality": d["locality"],
                        "published": bool(d["published"]), "similar": round(ratio * 100)})
    out.sort(key=lambda x: -x["similar"])
    return jsonify(out[:4])


# ------------------------------------------------------------ analytics ----

@app.route("/analytics")
@login_required
def analytics():
    """Where enquiries come from and whether the listings are pulling their weight."""
    db = get_db()
    raw = (request.args.get("days", "30") or "30").strip()
    days = max(7, min(120, int(raw) if raw.isdigit() else 30))
    enqs = db.execute("SELECT * FROM enquiries").fetchall()
    props = [flatten(r) for r in owner_rows()]
    for p in props:
        p["enq"] = 0
    by_id = {p["id"]: p for p in props}
    today = datetime.now().date()

    trend = {((today - timedelta(days=i)).isoformat()): 0 for i in range(days - 1, -1, -1)}
    by_source = {k: 0 for k in ENQ_SOURCES}
    by_stage = {s: 0 for s in ENQ_STAGES}
    for e in enqs:
        day = (e["created_at"] or "")[:10]
        if day in trend:
            trend[day] += 1
        by_source[_source(e["source"])] += 1
        by_stage[_stage(e["stage"])] += 1
        p = by_id.get(e["property_id"])
        if p:
            p["enq"] += 1
    top = sorted(props, key=lambda x: (-x["enq"], x["name"].lower()))[:8]
    week = sum(1 for e in enqs if (e["created_at"] or "")[:10] >= (today - timedelta(days=6)).isoformat())
    prev_week = sum(1 for e in enqs
                    if (today - timedelta(days=13)).isoformat() <= (e["created_at"] or "")[:10]
                    < (today - timedelta(days=6)).isoformat())
    live = [p for p in props if p["published"]]
    src_rows = [(k, ENQ_SOURCES[k], v) for k, v in
                sorted(by_source.items(), key=lambda x: -x[1])]
    stage_rows = [(s, by_stage[s]) for s in ENQ_STAGES]
    return render_template(
        "analytics.html", days=days, total=len(enqs), week=week, prev_week=prev_week,
        trend=list(trend.items()), peak=max(trend.values()) if trend else 1,
        by_source=src_rows, src_max=max([r[2] for r in src_rows] or [0]),
        by_stage=stage_rows, stage_max=max([r[1] for r in stage_rows] or [0]),
        top=top, live=len(live), drafts=len(props) - len(live),
        photos=sum(1 for p in props for m in p["media_list"] if m.get("kind") == "photo"),
        quiet=[p for p in live if not p["enq"]],
        # the desk's own reading of itself lives here now, one click from the
        # front door, so the page where a link is made stays a single box
        flow=desk_flow(props, db), stale=stale_watch(props, db))


# --------------------------------------------------------------- SEO -------

@app.route("/robots.txt")
def robots():
    base = request.url_root.rstrip("/")
    body = ("User-agent: *\nAllow: /l/\nAllow: /portfolio\n"
            "Disallow: /property\nDisallow: /new\nDisallow: /edit\n"
            "Disallow: /import-excel\nDisallow: /team\nDisallow: /password\n"
            "Disallow: /enquiries\nDisallow: /analytics\nDisallow: /bulk\n"
            "Disallow: /brand\nDisallow: /login\n" f"Sitemap: {base}/sitemap.xml\n")
    return Response(body, mimetype="text/plain")


@app.route("/health")
def health():
    # cheap liveness ping so an external keep-alive can wake a sleeping
    # instance without touching the database or auth. It also says where the
    # data lives, so the disk can be checked from outside: "disk" means the
    # projects and photos survive a restart, "temporary" means they do not.
    return Response("ok; storage=" + ("disk" if DATA_DIR else "temporary")
                    + "; mirror=" + mirror.status()
                    + "; alerts=" + notify.status(),
                    mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    base = request.url_root.rstrip("/")
    rows = get_db().execute(
        "SELECT slug FROM properties WHERE published=1 AND slug<>''").fetchall()
    urls = f"<url><loc>{base}/portfolio</loc><changefreq>weekly</changefreq></url>"
    urls += "".join(f"<url><loc>{base}/l/{r['slug']}</loc></url>" for r in rows)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           + urls + "</urlset>")
    return Response(xml, mimetype="application/xml")


# ------------------------------------------------------ reel generator -----

REELS_FILE = _stored("reels.json")


def _ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def _font_file():
    for fp in (r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\arial.ttf",
               r"C:\Windows\Fonts\segoeui.ttf",
               "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.isfile(fp):
            return fp.replace("\\", "/")
    return None


def _reels():
    try:
        return json.load(open(REELS_FILE, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _remember_reel(pid, path):
    r = _reels()
    r[str(pid)] = path
    json.dump(r, open(REELS_FILE, "w", encoding="utf-8"), indent=2)


def build_reel(d, brand, out_name, seg=2.6, max_imgs=8):
    """Make a 1080x1920 vertical reel mp4 from the listing's photos + text."""
    photos = [os.path.join("static", m["path"])
              for m in (d.get("media_list") or [])
              if m.get("kind") == "photo" and m.get("path")
              and os.path.isfile(os.path.join("static", m["path"]))]
    if not photos:
        return {"error": "Add at least one photo before making a reel."}
    exe = _ffmpeg_exe()
    if not exe:
        return {"error": "ffmpeg is not available on this machine."}
    photos = photos[:max_imgs]
    font = _font_file()
    ff = font.replace("\\", "/").replace(":", "\\:") if font else ""
    bhk = " / ".join(c["label"].strip() for c in (d.get("configs_list") or []) if c.get("label"))
    price = _first_price(d)
    place = ", ".join([p for p in (d.get("locality", ""), d.get("city", "")) if p])
    lines = {
        "title": d.get("name", "")[:60],
        "place": place[:60],
        "price": (bhk[:40] + ("  ·  from " + price if price else ""))[:70],
        "cta": (brand.get("cta") or "Enquire now")[:40],
    }
    tmp = []
    for k, v in lines.items():
        p = os.path.join(UPLOAD_DIR, f"_reel_{k}_{secrets.token_hex(3)}.txt")
        open(p, "w", encoding="utf-8").write(v)
        tmp.append(p)

    def dt(tf, y, size, color="white", box=True):
        if not ff:
            return ""
        boxpart = ":box=1:boxcolor=0x013052@0.72:boxborderw=22" if box else ""
        tt = tf.replace("\\", "/")
        return (f",drawtext=fontfile='{ff}':textfile='{tt}'"
                f":x=(w-text_w)/2:y={y}:fontsize={size}:fontcolor={color}{boxpart}")

    inputs, filt = [], []
    for i, p in enumerate(photos):
        inputs += ["-loop", "1", "-framerate", "30", "-t", str(seg), "-i", p]
        # Ken Burns: oversample to 2160x3840 then slow zoom/pan down to 1080x1920
        chain = (f"[{i}:v]scale=2160:3840:force_original_aspect_ratio=increase,"
                 f"crop=2160:3840,setsar=1,"
                 f"zoompan=z='min(zoom+0.0009,1.12)':d=1:x='iw/2-(iw/zoom/2)':"
                 f"y='ih/2-(ih/zoom/2)':s=1080x1920:fps=30,format=yuv420p")
        chain += dt(tmp[0], 200, 66) + dt(tmp[1], 320, 44) + dt(tmp[2], 1450, 50)
        chain += dt(tmp[3], 1620, 56, color="0xC9A227") + f"[v{i}]"
        filt.append(chain)
    concat = "".join(f"[v{i}]" for i in range(len(photos))) + f"concat=n={len(photos)}:v=1:a=0[outv]"
    filt.append(concat)
    out_path = os.path.join(UPLOAD_DIR, out_name)
    cmd = [exe, "-y"] + inputs + ["-filter_complex", ";".join(filt), "-map", "[outv]",
           "-t", str(len(photos) * seg), "-c:v", "libx264",
           "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return {"error": "Reel took too long — try fewer photos."}
    finally:
        for p in tmp:
            try:
                os.remove(p)
            except OSError:
                pass
    if r.returncode != 0 or not os.path.isfile(out_path):
        tail = (r.stderr or "").strip().splitlines()[-3:]
        return {"error": "ffmpeg failed: " + " | ".join(tail)}
    _remember_reel(d["id"], "uploads/" + out_name)
    return {"path": "uploads/" + out_name}


@app.route("/property/<int:pid>/reel", methods=["POST"])
@login_required
def make_reel(pid):
    row = get_db().execute("SELECT * FROM properties WHERE id=?", (pid,)).fetchone()
    if row is None:
        return redirect(url_for("dashboard"))
    d = flatten(row)
    res = build_reel(d, load_brand(), f"reel-{pid}-{secrets.token_hex(3)}.mp4")
    flash(res.get("error") or "Reel is ready — download it below.")
    return redirect(url_for("property_detail", pid=pid))


# ---------------------------------------------------------------- backup ---

def media_of(row):
    """The media list of a row, whatever shape it was stored in."""
    try:
        value = row["media"] or "[]"
        return json.loads(value) if isinstance(value, str) else list(value)
    except (KeyError, TypeError, ValueError):
        return []


def _table_rows(db, table):
    cur = db.execute(f"SELECT * FROM {table} ORDER BY id")
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def backup_contents(db):
    """What a backup holds: every listing, every enquiry, your details, the files."""
    props = _table_rows(db, "properties")
    files, size = [], 0
    for row in props:
        for m in media_of(row):
            rel = m.get("path") or ""
            if not rel.startswith("uploads/") or rel in files:
                continue
            fp = os.path.join("static", rel)
            if os.path.isfile(fp):
                files.append(rel)
                size += os.path.getsize(fp)
    logo = load_brand().get("logo") or ""
    if logo.startswith("uploads/") and logo not in files and os.path.isfile(os.path.join("static", logo)):
        files.append(logo)
        size += os.path.getsize(os.path.join("static", logo))
    return props, _table_rows(db, "enquiries"), files, size


def write_backup(path, db):
    """Listings + enquiries + business details + the photo files, in one zip."""
    props, enqs, files, _ = backup_contents(db)
    payload = {"app": SITE_NAME, "format": 1,
               "exported_at": datetime.now().isoformat(timespec="seconds"),
               "properties": props, "enquiries": enqs, "brand": load_brand()}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("listings.json", json.dumps(payload, ensure_ascii=False, indent=1))
        for rel in files:
            z.write(os.path.join("static", rel), rel)
    return len(props), len(enqs), len(files)


@app.route("/backup")
@login_required
def backup_page():
    props, enqs, files, size = backup_contents(get_db())
    return render_template("backup.html", props=len(props), enqs=len(enqs),
                           files=len(files), size=size)


@app.route("/backup/download")
@login_required
def backup_download():
    handle, path = tempfile.mkstemp(prefix="mane-backup-", suffix=".zip")
    os.close(handle)
    write_backup(path, get_db())

    @after_this_request
    def _drop_file(response):
        try:
            os.remove(path)
        except OSError:
            pass
        return response

    name = "mane-backup-" + datetime.now().strftime("%Y-%m-%d-%H%M") + ".zip"
    return send_file(path, as_attachment=True, download_name=name,
                     mimetype="application/zip")


def _insert_row(db, table, row, keep_id=False):
    cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    data = {k: v for k, v in row.items() if k in cols and (keep_id or k != "id")}
    keys = list(data)
    sql = (f"INSERT INTO {table} ({','.join(keys)}) VALUES "
           f"({','.join('?' for _ in keys)})")
    return db.execute(sql, [data[k] for k in keys]).lastrowid


@app.route("/backup/restore", methods=["POST"])
@login_required
def backup_restore():
    upload = request.files.get("file")
    mode = request.form.get("mode", "merge")
    if not upload or not upload.filename:
        flash("Choose the backup file first.")
        return redirect(url_for("backup_page"))
    handle, tmp = tempfile.mkstemp(prefix="mane-restore-", suffix=".zip")
    os.close(handle)
    upload.save(tmp)
    try:
        with zipfile.ZipFile(tmp) as z:
            names = z.namelist()
            if "listings.json" not in names:
                flash("That file is not a backup of this desk.")
                return redirect(url_for("backup_page"))
            data = json.loads(z.read("listings.json").decode("utf-8"))
            props = data.get("properties") or []
            enqs = data.get("enquiries") or []

            # the files first, so no page ever points at a missing photo
            kept = 0
            for name in names:
                if not name.startswith("uploads/"):
                    continue
                leaf = os.path.basename(name)
                if not leaf or leaf != name[len("uploads/"):] or ".." in leaf:
                    continue
                dest = os.path.join(UPLOAD_DIR, leaf)
                if os.path.exists(dest):
                    continue
                with z.open(name) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                kept += 1
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

    db = get_db()
    if mode == "replace":
        for row in db.execute("SELECT media FROM properties").fetchall():
            remove_media([m.get("path") for m in media_of(row) if m.get("path")])
        db.execute("DELETE FROM properties")
        db.execute("DELETE FROM enquiries")

    have = {}
    for r in db.execute("SELECT id, name, locality FROM properties"):
        have[(r["name"] or "").lower() + "|" + (r["locality"] or "").lower()] = r["id"]
    slugs = {r[0] for r in db.execute("SELECT slug FROM properties WHERE slug<>''")}
    id_map, added, skipped = {}, 0, 0
    for row in props:
        key = (row.get("name") or "").lower() + "|" + (row.get("locality") or "").lower()
        if mode != "replace" and key in have:
            id_map[row.get("id")] = have[key]      # its enquiries come along too
            skipped += 1
            continue
        row = dict(row)
        if not row.get("slug") or row["slug"] in slugs:
            row["slug"] = make_slug(row.get("name") or "listing")
        slugs.add(row["slug"])
        new_id = _insert_row(db, "properties", row)
        id_map[row.get("id")] = new_id
        have[key] = new_id
        added += 1

    now = datetime.now().isoformat(timespec="seconds")
    seen = {(r["name"], r["phone"], r["created_at"])
            for r in db.execute("SELECT name, phone, created_at FROM enquiries")}
    kept_enq = 0
    for row in enqs:
        mark = (row.get("name"), row.get("phone"), row.get("created_at"))
        if mark in seen:
            continue
        row = dict(row)
        old_pid = row.get("property_id")
        row["property_id"] = id_map.get(old_pid, 0 if mode != "replace" else (old_pid or 0))
        row.setdefault("created_at", now)
        _insert_row(db, "enquiries", row)
        seen.add(mark)
        kept_enq += 1
    db.commit()

    flash(f"Restored {added} project(s), {kept_enq} enquiry change(s) and {kept} photo(s)"
          + (f" — {skipped} already here were left alone." if skipped else "."))
    return redirect(url_for("dashboard"))


@app.context_processor
def inject_brand():
    b = load_brand()
    return {"brand": b, "site_name": SITE_NAME, "open_desk": OPEN_DESK,
            "max_upload_mb": MAX_UPLOAD_MB, "photo_limit_mb": 1,
            "seo": {"title": SITE_NAME + " · Property Desk",
                    "description": b.get("tagline", ""),
                    "image": "", "url": "", "type": "website"}}


@app.errorhandler(413)
def too_large(_):
    """A save bigger than the ceiling gets a page that says what to do."""
    return render_template("toolarge.html", limit=MAX_UPLOAD_MB), 413


init_db()
# a background saver keeps the GitHub copy a few seconds behind the desk
mirror.watch(DB, UPLOAD_DIR, BRAND_FILE)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=True)

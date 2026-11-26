# -*- coding: utf-8 -*-
"""
Mane Developers — property listing platform (local Python + Flask).

Owner logs in (Google "Sign in with Gmail" and/or email+password) → adds a
listing (paste text, the parser fills the fields) → uploads photos / video →
reviews → publishes → a public listing page gets a shareable link → buyers
open the link and send enquiries → owner sees enquiries under My Properties.
Keyword search ranks every listing.

Run:  python app.py   →  http://127.0.0.1:5000
"""
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, flash, g, jsonify, redirect, render_template,
                   request, Response, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

DB = "properties.db"
UPLOAD_DIR = os.path.join("static", "uploads")
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXT = {".mp4", ".webm", ".mov"}
BRAND_FILE = "brand.json"
SITE_NAME = "Mane Developers"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.permanent_session_lifetime = timedelta(days=30)


def _secret():
    path = ".secret_key"
    if os.path.exists(path):
        return open(path, "rb").read()
    key = secrets.token_bytes(32)
    open(path, "wb").write(key)
    return key


app.secret_key = _secret()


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

# ------------------------------------------------------------------- auth ---
# Email+password is the main path. Google "Sign in with Gmail" switches itself on
# the moment a real OAuth Web-app client ID is pasted into google_client_id.txt
# (or the GOOGLE_CLIENT_ID env var) — no code change, no restart needed.
def google_client_id():
    """Return a usable client ID, else '' so the login page stays password-only."""
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    if not cid and os.path.exists("google_client_id.txt"):
        cid = open("google_client_id.txt", encoding="utf-8").read().strip()
    # a placeholder or a half-pasted value would render a button that always errors
    if cid.endswith(".apps.googleusercontent.com") and " " not in cid and "REPLACE" not in cid.upper():
        return cid
    return ""


ALLOWED_GOOGLE_DOMAIN = os.environ.get("ALLOWED_GOOGLE_DOMAIN", "manedevelopers.com").strip()
DEFAULT_ADMIN_EMAIL = "admin@manedevelopers.com"
ADMIN_EMAIL_FILE = "admin_email.txt"


def admin_email():
    """The Google account (and admin login) for this desk.

    With an External consent screen the signer-in address is your real Gmail,
    not an @manedevelopers.com one — so it has to be configurable without
    touching code: env ADMIN_EMAIL, else admin_email.txt, else the default.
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
PASSWORD_FILE = ".admin_password"     # set your own on the /password page


ALLOWED_FILE = "allowed_emails.txt"
PENDING_FILE = "pending_logins.txt"


def allowed_google_emails():
    """Team Google accounts that may sign in — allowed_emails.txt, one per line."""
    if not os.path.exists(ALLOWED_FILE):
        return set()
    with open(ALLOWED_FILE, encoding="utf-8") as fh:
        return {ln.strip().lower() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")}


def save_allowed_emails(mails):
    mails = sorted({m.strip().lower() for m in mails if "@" in m and " " not in m.strip()})
    with open(ALLOWED_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join(mails) + ("\n" if mails else ""))
    return set(mails)


def pending_google_emails():
    """Google accounts that tried to sign in but were not allowed — newest first."""
    if not os.path.exists(PENDING_FILE):
        return []
    out = []
    with open(PENDING_FILE, encoding="utf-8") as fh:
        for ln in fh:
            e = ln.strip().lower()
            if e and e not in out and e != admin_email():
                out.append(e)
    return out[:20]


def remember_pending(email):
    if not email:
        return
    keep = [e for e in pending_google_emails() if e != email]
    with open(PENDING_FILE, "w", encoding="utf-8") as fh:
        fh.write("\n".join([email] + keep[:19]) + "\n")


def allow_any_google():
    """Open the desk to every Google account. Off unless ALLOW_ANY_GOOGLE=1."""
    return os.environ.get("ALLOW_ANY_GOOGLE", "").strip().lower() in ("1", "true", "yes", "on")


def google_allowed(email, host_domain):
    """Is this verified Google account allowed on the desk?

    Ways in: open-access is switched on, it is the admin account, it is on the
    team list, or it belongs to the company Workspace domain (the 'hd' claim —
    only sent for Workspace accounts).
    """
    if not email:
        return False
    email = email.lower()
    if allow_any_google():
        return True
    if email == admin_email() or email in allowed_google_emails():
        return True
    return bool(ALLOWED_GOOGLE_DOMAIN and (host_domain or "").lower() == ALLOWED_GOOGLE_DOMAIN)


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


@app.route("/login")
def login():
    if authed():
        return redirect(url_for("dashboard"))
    return render_template("login.html", error=request.args.get("error", ""),
                           google_client_id=google_client_id(),
                           admin_email=admin_email(),
                           using_default=not password_is_custom(),
                           # never print a password the owner chose via env vars
                           starter_password=DEFAULT_PASSWORD
                           if ADMIN_PASSWORD == DEFAULT_PASSWORD else "")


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


@app.route("/auth/google", methods=["POST"])
def auth_google():
    if not google_client_id():
        return redirect(url_for("login", error="Google sign-in is not set up yet."))
    credential = request.form.get("credential", "")
    if not credential:
        return redirect(url_for("login", error=(
            "Google returned no credential \u2014 the site origin may not be "
            "authorized yet (or the browser blocked the popup).")))
    email, host_domain = "", ""
    try:
        from google.oauth2 import id_token
        from google.auth.transport import requests as grequests
        info = id_token.verify_oauth2_token(credential, grequests.Request(), google_client_id())
        email = (info.get("email") or "").lower()
        host_domain = (info.get("hd") or "").lower()
    except Exception as e:
        app.logger.exception("Google token verification failed")
        return redirect(url_for("login", error=(
            f"Google sign-in failed. Try again. ({type(e).__name__})")))
    ok = google_allowed(email, host_domain)
    if not ok:
        # remember the address so the owner can approve it in one click on /team
        remember_pending(email)
        # naming the address makes the setup self-service — no guessing
        return redirect(url_for("login", error=(
            f"Google worked, but {email or 'this account'} is not allowed on the desk yet. "
            "Sign in with the admin password once, then approve it under Team — "
            "or put it in admin_email.txt (owner) / allowed_emails.txt (team).")))
    session.permanent = True
    session["owner"] = {"email": email, "method": "google"}
    return redirect(safe_next(request.form.get("next")))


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


@app.route("/team", methods=["GET", "POST"])
@login_required
def team():
    if request.method == "POST":
        act = request.form.get("action")
        mails = allowed_google_emails()
        if act in ("add", "approve"):
            new = (request.form.get("email") or "").strip().lower()
            if "@" not in new or " " in new:
                flash("That does not look like an email address.")
                return redirect(url_for("team"))
            if new == admin_email():
                flash("The owner is already allowed.")
                return redirect(url_for("team"))
            mails.add(new)
            save_allowed_emails(mails)
            pending = [e for e in pending_google_emails() if e != new]
            open(PENDING_FILE, "w", encoding="utf-8").write("\n".join(pending) + ("\n" if pending else ""))
            flash(f"{new} can now sign in with Google.")
        elif act == "remove":
            mails.discard((request.form.get("email") or "").strip().lower())
            save_allowed_emails(mails)
            flash("Team member removed.")
        return redirect(url_for("team"))
    return render_template("team.html", members=sorted(allowed_google_emails()),
                           pending=pending_google_emails(), owner=admin_email(),
                           open_access=allow_any_google())


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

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
    "configs": "Configuration", "city": "City", "rera": "RERA", "property_type": "Type",
    "address": "Address", "connectivity": "Connectivity", "highlights": "Highlights",
    "interiors": "Interiors", "notes": "Notes",
}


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


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    db = sqlite3.connect(DB)
    db.execute("""CREATE TABLE IF NOT EXISTS enquiries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        property_id INTEGER, name TEXT, phone TEXT, message TEXT, created_at TEXT)""")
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


def wa_text(d):
    """Client-shareable formatted card (WhatsApp-style rich text)."""
    ln = [f"*🏠 {d['name']}*  —  {d['locality']}", f"_By {d['developer']}_"]
    if d.get("property_type"):
        ln.append(f"🏗️ {d['property_type']}")
    if d.get("address"):
        ln.append(f"📍 {d['address']}")
    if d.get("rera"):
        ln.append(f"✅ {d['rera']}")
    if d.get("configs_list"):
        ln.append("\n🛏️ *Configuration & Pricing:*")
        for c in d["configs_list"]:
            ln.append(f"• {c['label']} – {c['carpet']} – *{c['price']}*")
    if d.get("highlights"):
        ln.append("\n🏆 *Project Highlights:*")
        for h in d["highlights"].splitlines():
            if h.strip():
                ln.append(f"✔️ {h.strip()}")
    if d.get("interiors"):
        ln.append("\n✨ *Premium Interiors & Utilities:*")
        for h in d["interiors"].splitlines():
            if h.strip():
                ln.append(f"🔹 {h.strip()}")
    if d.get("connectivity"):
        ln.append(f"\n📍 *Connectivity:* {d['connectivity']}")
    if d.get("notes"):
        ln.append(f"ℹ️ {d['notes']}")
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
    highs = [h.strip() for h in (d.get("highlights") or "").splitlines() if h.strip()]

    where = f" in {place}" if place else ""
    seo_title = f"{name}{where} — {ptype}" + (f" | {brand['agency']}" if brand.get("agency") else "")
    meta = (f"{name}{where}. {bhk or ptype}" + (f", starting {price}" if price else "") +
            (f". {highs[0]}" if highs else ".") + " Enquire for the latest price and a site visit.")
    meta = meta[:158]

    portal = [f"{name} is a {ptype.lower()} project" + (f" located in {place}" if place else "") +
              (f" by {dev}" if dev else "") + "."]
    if bhk:
        portal.append(f"Configurations available: {bhk}" + (f", from {price}." if price else "."))
    if highs:
        portal.append("Project highlights: " + "; ".join(highs[:6]) + ".")
    if d.get("connectivity"):
        portal.append(f"Connectivity: {d['connectivity'].strip()}")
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


def parse_listing(text):
    """Read the pasted description and fill structured fields from it."""
    d = {k: "" for k in TEXT_FIELDS}
    d["configs"] = []
    section = "head"
    head_done = False
    for raw in text.splitlines():
        line = raw.strip().strip("*").strip()
        if not line:
            continue
        low = line.lower()
        m = CFG_RE.match(line)
        if m:
            d["configs"].append({"label": m.group(1).strip(),
                                 "carpet": m.group(2).strip(),
                                 "price": m.group(3).strip()})
            continue
        if "configuration" in low or "pricing" in low:
            section = "configs"
            continue
        if "highlight" in low or line.startswith("🏆"):
            section = "highlights"
            head_done = True
            continue
        if "interior" in low or "utilities" in low or line.startswith("✨"):
            section = "interiors"
            continue
        if "connectivity" in low or "connected" in low:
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
                parts = [p.strip() for p in line.split(",") if p.strip()]
                d["name"] = parts[0]
                if len(parts) > 1:
                    d["locality"] = parts[-1]
                head_done = True
                continue
            mb = re.search(r"by\s+(.+?)\.?\s*$", line, re.I)
            if mb and ("project" in low or "residential" in low or "commercial" in low):
                d["developer"] = mb.group(1).strip().rstrip(".")
                d["property_type"] = re.split(r"\s+Project\b", line, flags=re.I)[0].strip()
            elif not d["notes"]:
                d["notes"] = line
        elif section == "highlights":
            d["highlights"] += line.lstrip("•✔️ ").strip() + "\n"
        elif section == "interiors":
            d["interiors"] += line.lstrip("•🔹 ").strip() + "\n"
        elif section == "connectivity":
            d["connectivity"] = (d["connectivity"] + " " + line).strip()
    blob = " ".join([d["name"], d["locality"], d["developer"], d["address"], d["connectivity"]])
    words = [w for w in re.findall(r"[A-Za-z]{4,}", blob) if w.lower() not in
             ("project", "premium", "residential", "commercial", "registered", "close")]
    bhks = sorted({c["label"].lower() for c in d["configs"]})
    extra = [k for k in ("vaastu", "elevator", "cctv", "parking", "solar", "earthquake")
             if k in text.lower()]
    d["tags"] = ", ".join(dict.fromkeys(
        [d["locality"].lower()] + bhks + [w.lower() for w in words[:8]] + extra))
    return d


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
            media.append({"kind": "video", "url": f["video_url"].strip()})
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
    return render_template("form.html", d=None)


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
        media = [m for m in media if m.get("path") not in deleted]
        media += save_files(pid, request.files.getlist("photos"), "photo")
        media += save_files(pid, [request.files.get("video_file")], "video")
        if f.get("video_url", "").strip():
            media.append({"kind": "video", "url": f["video_url"].strip()})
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
                           copy=marketing_copy(d), reel=_reels().get(str(pid), ""))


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
    return render_template("listing.html", d=d, seo=seo, jsonld=jsonld, copy=mc)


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
        "INSERT INTO enquiries (property_id, name, phone, message, created_at) VALUES (?,?,?,?,?)",
        (row["id"], name, phone, f.get("message", "").strip(),
         datetime.now().isoformat(timespec="seconds")),
    )
    get_db().commit()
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


# --------------------------------------------------------------- SEO -------

@app.route("/robots.txt")
def robots():
    base = request.url_root.rstrip("/")
    body = ("User-agent: *\nAllow: /l/\n"
            "Disallow: /property\nDisallow: /new\nDisallow: /edit\n"
            "Disallow: /import-excel\nDisallow: /team\nDisallow: /password\n"
            "Disallow: /brand\nDisallow: /login\n" f"Sitemap: {base}/sitemap.xml\n")
    return Response(body, mimetype="text/plain")


@app.route("/health")
def health():
    # cheap liveness ping so an external keep-alive can wake a sleeping
    # free-tier instance without touching the database or auth
    return Response("ok", mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    base = request.url_root.rstrip("/")
    rows = get_db().execute(
        "SELECT slug FROM properties WHERE published=1 AND slug<>''").fetchall()
    urls = "".join(f"<url><loc>{base}/l/{r['slug']}</loc></url>" for r in rows)
    xml = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           + urls + "</urlset>")
    return Response(xml, mimetype="application/xml")


# ------------------------------------------------------ reel generator -----

REELS_FILE = "reels.json"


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


@app.context_processor
def inject_brand():
    b = load_brand()
    return {"brand": b, "site_name": SITE_NAME,
            "seo": {"title": SITE_NAME + " · Property Desk",
                    "description": b.get("tagline", ""),
                    "image": "", "url": "", "type": "website"}}


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, use_reloader=True)

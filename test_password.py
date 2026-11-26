# -*- coding: utf-8 -*-
"""Admin login password: hashing, change-password page, lockout, safe redirects.
Run: python test_password.py
"""
import os

import app as A

# This test must never touch the owner's live setup (properties.db, .admin_password,
# admin_email.txt, allowed_emails.txt, .env) — every write goes to a test_ file.
A.DB = "test_auth.db"
A.PASSWORD_FILE = "test_admin_password"
A.ADMIN_EMAIL_FILE = "test_admin_email.txt"
A.ALLOWED_FILE = "test_allowed_emails.txt"
A.PENDING_FILE = "test_pending_logins.txt"
ENV_FILE = "test.env"
for _p in (A.DB, A.PASSWORD_FILE, A.ADMIN_EMAIL_FILE, A.ALLOWED_FILE,
           A.PENDING_FILE, ENV_FILE):
    if os.path.exists(_p):
        os.remove(_p)
os.environ.pop("ADMIN_EMAIL", None)
A.init_db()
c = A.app.test_client()

# 1. starter password works until the owner sets their own
r = c.post("/login", data={"email": A.admin_email(), "password": "wrong-one"})
assert "Invalid email or password" in c.get("/login?error=Invalid+email+or+password.").get_data(as_text=True)
assert r.status_code == 302
c.get("/logout")
assert c.post("/login", data={"email": A.admin_email(), "password": A.ADMIN_PASSWORD},
              follow_redirects=True).status_code == 200
print("1. starter password + wrong password rejected OK")

# 2. /password page renders and refuses a wrong current password
html = c.get("/password").get_data(as_text=True)
assert "Your password" in html and "Password you use today" in html
c.post("/password", data={"current": "nope", "new": "BrandNew#2026", "confirm": "BrandNew#2026"})
assert not os.path.exists(A.PASSWORD_FILE), "hash written without verifying current password!"
print("2. /password refuses a wrong current password OK")

# 3. short / mismatched new passwords are refused
c.post("/password", data={"current": A.ADMIN_PASSWORD, "new": "abc", "confirm": "abc"})
c.post("/password", data={"current": A.ADMIN_PASSWORD, "new": "LongEnough#1", "confirm": "LongEnough#2"})
assert not os.path.exists(A.PASSWORD_FILE)
print("3. weak + mismatched passwords refused OK")

# 4. real change: hash on disk, plaintext never stored, old password dies
c.post("/password", data={"current": A.ADMIN_PASSWORD, "new": "Brokers#2026!", "confirm": "Brokers#2026!"})
blob = open(A.PASSWORD_FILE, encoding="utf-8").read()
assert blob.startswith(("pbkdf2:", "scrypt:")) and "Brokers#2026!" not in blob
c.get("/logout")
assert "Invalid" in c.post("/login", data={"email": A.admin_email(), "password": A.ADMIN_PASSWORD},
                           follow_redirects=True).get_data(as_text=True)
c.get("/logout")
assert c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!"},
              follow_redirects=True).status_code == 200
print("4. password changed, stored hashed, old one rejected OK")

# 5. the starter hint disappears once a custom password exists
c.get("/logout")
html = c.get("/login").get_data(as_text=True)
assert "Mane@2026" not in html and "auth-hint" not in html
print("5. starter hint hidden after custom password OK")

# 6. open redirect via next= is blocked
c.get("/logout")
r = c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!",
                           "next": "//evil.com"})
assert r.headers["Location"] == "/", r.headers["Location"]
assert "evil.com" not in r.headers["Location"]
c.get("/logout")
r = c.post("/login", data={"email": A.admin_email(), "password": "http://evil.com/x",
                           "next": "https://evil.com/pw"})
assert r.status_code == 302 and "evil.com" not in r.headers["Location"]
assert "Invalid" in c.get(r.headers["Location"], follow_redirects=True).get_data(as_text=True)
c.get("/logout")
r = c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!", "next": "/new"})
assert r.headers["Location"].endswith("/new")
print("6. next=//evil.com blocked, next=/new honoured OK")

# 7. brute-force throttle: 6 misses then a correct password has to wait
c.get("/logout")
for _ in range(6):
    c.post("/login", data={"email": A.admin_email(), "password": "guess", "next": "/"})
c.get("/logout")
msg = c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!",
                             "next": "/"}, follow_redirects=True).get_data(as_text=True)
assert "Too many attempts" in msg, msg[:400]
A._FAILS.clear()
assert c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!"},
              follow_redirects=True).status_code == 200
print("7. 6 wrong tries lock the account for a cool-off, then clears OK")

# 8. Google authorisation rules (External consent screen = real Gmail addresses)
assert not A.google_allowed("someone@gmail.com", "")          # unknown gmail
assert A.google_allowed(A.admin_email(), "")                   # the admin account
assert A.google_allowed("staff@manedevelopers.com", "manedevelopers.com")  # Workspace
assert not A.google_allowed("x@evil.com", "evil.com")
assert not A.google_allowed("", "manedevelopers.com")          # no email at all

open(A.ADMIN_EMAIL_FILE, "w", encoding="utf-8").write("brokers.desk99@gmail.com\n")
assert A.admin_email() == "brokers.desk99@gmail.com"
assert A.google_allowed("brokers.desk99@gmail.com", "")        # consumer Gmail now works
os.remove(A.ADMIN_EMAIL_FILE)
assert A.admin_email() == A.DEFAULT_ADMIN_EMAIL

# a half-written or placeholder address must not hijack the login email
for junk in ["REPLACE-WITH-YOUR-GMAIL", "no-at-sign", "two words@gmail.com", ""]:
    open(A.ADMIN_EMAIL_FILE, "w", encoding="utf-8").write(junk)
    assert A.admin_email() == A.DEFAULT_ADMIN_EMAIL, junk
os.remove(A.ADMIN_EMAIL_FILE)
print("8b. bad admin_email.txt ignored, default kept OK")

open(A.ALLOWED_FILE, "w", encoding="utf-8").write(
    "# team members allowed on the desk\nSecond.Broker@gmail.com\n\n")
assert A.allowed_google_emails() == {"second.broker@gmail.com"}
assert A.google_allowed("second.broker@gmail.com", "")         # case-insensitive
assert not A.google_allowed("third.broker@gmail.com", "")
print("8. google allow rules: admin email file + team list + workspace domain OK")

# 9. .env is read at startup, and a real env var still beats it
open(ENV_FILE, "w", encoding="utf-8").write(
    "# comment line\n\nADMIN_EMAIL = 'desk.owner@gmail.com' \nIGNORED_NO_EQUALS\n")
A.load_dotenv(ENV_FILE)
assert os.environ["ADMIN_EMAIL"] == "desk.owner@gmail.com", os.environ.get("ADMIN_EMAIL")
assert A.admin_email() == "desk.owner@gmail.com"
os.environ["ADMIN_EMAIL"] = "real.winner@gmail.com"
A.load_dotenv(ENV_FILE)                            # must not overwrite the real one
assert A.admin_email() == "real.winner@gmail.com"
os.environ.pop("ADMIN_EMAIL", None)
os.remove(ENV_FILE)
assert A.admin_email() == A.DEFAULT_ADMIN_EMAIL
print("9. .env loading: quotes, comments, blanks, real-env priority OK")

# 10. Team access page: pending capture, one-click allow, remove, open switch
for _p in (A.ALLOWED_FILE, A.PENDING_FILE):        # start from a clean slate
    if os.path.exists(_p):
        os.remove(_p)
open(A.ADMIN_EMAIL_FILE, "w", encoding="utf-8").write("owner.sonia@gmail.com\n")
c.get("/logout")
c.post("/login", data={"email": "owner.sonia@gmail.com", "password": "Brokers#2026!"})
assert c.get("/team").status_code == 200

A.remember_pending("broker.one@gmail.com")                     # a rejected sign-in
assert A.pending_google_emails() == ["broker.one@gmail.com"]
html = c.get("/team").get_data(as_text=True)
assert "broker.one@gmail.com" in html and "Let them in" in html

r = c.post("/team", data={"action": "approve", "email": "broker.one@gmail.com"},
           follow_redirects=True).get_data(as_text=True)
assert "can now sign in with Google" in r
assert A.google_allowed("broker.one@gmail.com", "")
assert A.pending_google_emails() == []
assert A.allowed_google_emails() == {"broker.one@gmail.com"}

c.post("/team", data={"action": "add", "email": "Second.Broker@gmail.com"},
       follow_redirects=True)                             # drain the flash
assert A.allowed_google_emails() == {"broker.one@gmail.com", "second.broker@gmail.com"}
r = c.post("/team", data={"action": "add", "email": "not an email"},
           follow_redirects=True).get_data(as_text=True)
assert "does not look like" in r
r = c.post("/team", data={"action": "add", "email": "owner.sonia@gmail.com"},
           follow_redirects=True).get_data(as_text=True)
assert "already allowed" in r
assert A.allowed_google_emails() == {"broker.one@gmail.com", "second.broker@gmail.com"}

c.post("/team", data={"action": "remove", "email": "second.broker@gmail.com"},
       follow_redirects=True)
assert A.allowed_google_emails() == {"broker.one@gmail.com"}

assert not A.google_allowed("random.anyone@gmail.com", "")     # closed by default
os.environ["ALLOW_ANY_GOOGLE"] = "1"
assert A.google_allowed("random.anyone@gmail.com", "")
assert "Anyone with a Google account can get in" in c.get("/team").get_data(as_text=True)
os.environ.pop("ALLOW_ANY_GOOGLE", None)
assert not A.google_allowed("random.anyone@gmail.com", "")

c.get("/logout")
assert c.get("/team").status_code == 302                       # guests kept out
print("10. team page: pending list, approve, add/remove, open switch, login guard OK")

for _p in (A.ADMIN_EMAIL_FILE, A.ALLOWED_FILE, A.PENDING_FILE):
    if os.path.exists(_p):
        os.remove(_p)
os.remove(A.PASSWORD_FILE)
os.remove(A.DB)
print("\nADMIN PASSWORD TESTS PASSED")

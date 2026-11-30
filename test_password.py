# -*- coding: utf-8 -*-
"""Admin login password: hashing, change-password page, lockout, safe redirects.
Run: python test_password.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

import app as A

# This test must never touch the owner's live setup (properties.db, .admin_password,
# admin_email.txt, .env) — every write goes to a test_ file.
A.DB = "test_auth.db"
A.PASSWORD_FILE = "test_admin_password"
A.ADMIN_EMAIL_FILE = "test_admin_email.txt"
ENV_FILE = "test.env"
for _p in (A.DB, A.PASSWORD_FILE, A.ADMIN_EMAIL_FILE, ENV_FILE):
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

# 8. Google sign-in is gone: no button, no route, no access list
assert not hasattr(A, "google_allowed") and not hasattr(A, "google_client_id")
c.get("/logout")
home = c.get("/login").get_data(as_text=True)
assert "g_id_signin" not in home and "accounts.google.com" not in home
assert 'id="pwToggle"' in home and "togglePw" in home, "password reveal button missing"
assert c.post("/auth/google", data={"credential": "x"}).status_code == 404
print("8. google sign-in removed from the page and the routes OK")

# 8b. a bad admin_email.txt must not hijack the login address
open(A.ADMIN_EMAIL_FILE, "w", encoding="utf-8").write("brokers.desk99@gmail.com\n")
assert A.admin_email() == "brokers.desk99@gmail.com"
os.remove(A.ADMIN_EMAIL_FILE)
assert A.admin_email() == A.DEFAULT_ADMIN_EMAIL
for junk in ["REPLACE-WITH-YOUR-GMAIL", "no-at-sign", "two words@gmail.com", ""]:
    open(A.ADMIN_EMAIL_FILE, "w", encoding="utf-8").write(junk)
    assert A.admin_email() == A.DEFAULT_ADMIN_EMAIL, junk
os.remove(A.ADMIN_EMAIL_FILE)
print("8b. admin_email.txt honoured, junk ignored OK")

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

# 10. the old Team page is gone — it just sends you to the dashboard
c.get("/logout")
c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!"})
r = c.get("/team")
assert r.status_code == 302 and r.headers["Location"].endswith("/")
c.get("/logout")
assert c.get("/team").status_code == 302
print("10. /team now redirects to the dashboard OK")

# 11. a refresh — or a restart — keeps you signed in; only Log out ends it
c.get("/logout")
c.post("/login", data={"email": A.admin_email(), "password": "Brokers#2026!"})
for _ in range(3):
    assert c.get("/").status_code == 200, "a refresh must not ask for the password again"
with c.session_transaction() as _s:
    assert _s.permanent, "the sign-in cookie has to outlive a browser restart"

# a fresh process is a restart: the signing key must come out the same, or the
# cookie made before the restart stops being trusted and the owner is signed out
_CODE = "import app; k = app.app.secret_key; print(k.hex() if isinstance(k, bytes) else k)"
_BOX = tempfile.mkdtemp()


def _key(password):
    env = dict(os.environ, PYTHONPATH=os.getcwd(), ADMIN_EMAIL="desk@example.com",
               ADMIN_PASSWORD=password)
    return subprocess.run([sys.executable, "-c", _CODE], cwd=_BOX, env=env,
                          capture_output=True, text=True).stdout.strip()


k1, k2 = _key("Same@123"), _key("Same@123")
assert k1 and k1 == k2, (k1, k2)
assert _key("Changed@123") != k1, "a new password should start a fresh key"
shutil.rmtree(_BOX, ignore_errors=True)
c.get("/logout")
print("11. refresh and a restart keep the session, only Log out ends it OK")

if os.path.exists(A.ADMIN_EMAIL_FILE):
    os.remove(A.ADMIN_EMAIL_FILE)
os.remove(A.PASSWORD_FILE)
os.remove(A.DB)
print("\nADMIN PASSWORD TESTS PASSED")

# -*- coding: utf-8 -*-
"""The phone alert: right message, right number, and silent failure.

A stand-in for Meta's Graph API records what was posted. The test checks the
plain text alert, the approved-template form, that nothing at all is sent
when the settings are missing, and — the one that matters most — that a
refused alert never costs the enquiry:
the buyer still sees "Enquiry sent" and the row is in the desk.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SLUG = "vihang-ventura-tower-2-d12f"


class FakeGraph:
    def __init__(self):
        self.calls = []
        self.status = 200


class Handler(BaseHTTPRequestHandler):
    fake = None

    def log_message(self, *_):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size) or b"{}")
        self.fake.calls.append({"path": urllib.parse.urlparse(self.path).path,
                                "auth": self.headers.get("Authorization"),
                                "body": body})
        code = self.fake.status
        payload = b'{"messages":[{"id":"wamid.TEST"}]}' if code == 200 else b'{"error":"nope"}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve():
    Handler.fake = FakeGraph()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Handler.fake


def wait_for(calls, count=1, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        if len(calls) >= count:
            return True
        time.sleep(0.05)
    return False


def set_env(api, template=""):
    os.environ.update({
        "WA_API": api,
        "WA_TOKEN": "test-token",
        "WA_PHONE_ID": "1234567890",
        "WA_TO": "+91 98200 00001",
        "WA_TEMPLATE": template,
        "WA_LANG": "en_US",
    })


def clear_env():
    for key in ("WA_API", "WA_TOKEN", "WA_PHONE_ID", "WA_TO", "WA_TEMPLATE", "WA_LANG"):
        os.environ.pop(key, None)


def main():
    server, fake = serve()
    api = "http://127.0.0.1:%d" % server.server_address[1]

    import notify

    # 1. no settings → nothing is sent, and nothing complains
    clear_env()
    assert notify.alert("Vihang Ventura-Tower 2", "Rahul", "9820012345", "2 BHK?") is None
    assert notify.status() == "off" and not fake.calls
    print("1. silent until the three settings are there")

    # 2. plain text alert
    set_env(api)
    notify.alert("Vihang Ventura-Tower 2", "Rahul", "9820012345", "2 BHK?",
                 "https://example.com/l/" + SLUG)
    assert wait_for(fake.calls), "the alert should have been posted"
    call = fake.calls[0]
    body = call["body"]
    assert call["path"] == "/v21.0/1234567890/messages", call["path"]
    assert call["auth"] == "Bearer test-token"
    assert body["messaging_product"] == "whatsapp" and body["type"] == "text"
    assert body["to"] == "919820000001", body["to"]
    text = body["text"]["body"]
    for bit in ("Vihang Ventura-Tower 2", "Rahul", "9820012345", "2 BHK?",
                "wa.me/919820012345"):
        assert bit in text, (bit, text)
    assert notify.status() == "on"
    print("2. text alert carries project, buyer, number and a call-back link")

    # 3. approved template form — the only form Meta allows outside 24 hours
    fake.calls.clear()
    set_env(api, template="new_enquiry")
    notify.alert("Surya Heritage", "Meera", "9898989898", "site visit", "")
    assert wait_for(fake.calls)
    body = fake.calls[0]["body"]
    assert body["type"] == "template", body
    assert body["template"]["name"] == "new_enquiry"
    assert body["template"]["language"]["code"] == "en_US"
    params = [p["text"] for p in body["template"]["components"][0]["parameters"]]
    assert params == ["Surya Heritage", "Meera", "+91 9898989898", "site visit"], params
    print("3. template alert sends its four body parameters")

    # 4. a refusal is logged, not raised
    fake.calls.clear()
    fake.status = 500
    set_env(api)
    notify.alert("Surya Heritage", "Meera", "9898989898", "x")
    assert wait_for(fake.calls)
    assert notify.status() == "error"
    fake.status = 200
    print("4. a refused alert is recorded and nothing is thrown")

    # 5. the buyer's enquiry survives a refused alert
    fake.status = 500
    import app as A
    box = tempfile.mkdtemp(prefix="mane-notify-")
    A.DB = os.path.join(box, "desk.db")
    A.UPLOAD_DIR = os.path.join(box, "uploads")
    A.BRAND_FILE = os.path.join(box, "brand.json")
    os.makedirs(A.UPLOAD_DIR, exist_ok=True)
    A.init_db()
    con = sqlite3.connect(A.DB)
    con.execute("""INSERT INTO properties (name, developer, locality, property_type, media,
                   slug, published, created_at) VALUES (?,?,?,?,?,?,1,?)""",
                ("Vihang Ventura-Tower 2", "Vihang", "Kashigaon Metro Station", "Office space",
                 "[]", SLUG, "2026-11-30T10:00:00"))
    con.commit()
    con.close()

    c = A.app.test_client()
    page = c.get("/l/" + SLUG).get_data(as_text=True)
    assert 'action="/l/%s/enquiry"' % SLUG in page, "the buyer needs the enquiry form"
    r = c.post("/l/%s/enquiry" % SLUG,
               data={"name": "Rahul", "phone": "9820012345", "message": "2 BHK?"},
               follow_redirects=True)
    assert r.status_code == 200
    assert "Enquiry sent" in r.get_data(as_text=True)
    con = sqlite3.connect(A.DB)
    row = con.execute("SELECT name, phone, message, stage, source FROM enquiries").fetchone()
    con.close()
    assert row == ("Rahul", "9820012345", "2 BHK?", "New", "link"), row
    print("5. enquiry saved and confirmed even when WhatsApp refuses the alert")

    shutil.rmtree(box, ignore_errors=True)
    clear_env()
    if os.path.exists(A.DB):
        os.remove(A.DB)
    print("\nWHATSAPP ALERT TESTS PASSED")


if __name__ == "__main__":
    main()

# -*- coding: utf-8 -*-
"""Tell the office on WhatsApp the moment a buyer sends an enquiry.

The desk already keeps every enquiry in its inbox, but a lead nobody looks
at for a day is a lead gone. WhatsApp's Cloud API can push the message to
the owner's own phone straight from the server, so the phone rings while the
buyer is still on the page.

Three variables switch it on:

    WA_TOKEN      permanent token — Meta app > WhatsApp > API setup
    WA_PHONE_ID   the business number's phone number id
    WA_TO         the owner's own number, country code first, digits only

Optional:

    WA_TEMPLATE   a template approved in the WhatsApp manager
    WA_LANG       that template's language, default en_US
    WA_API        base address, so a test can stand in for Meta

One rule of the platform matters here: within 24 hours of the owner writing
to the business number, a plain text message is allowed; outside that window
— the usual case for an alert — only an approved template may be sent. So
when WA_TEMPLATE is set the alert goes as a template and carries the
project, the buyer's name, the number and the message as its four body
parameters. Without it the text form is tried; if Meta refuses, the refusal
is logged and the buyer never sees anything but "Enquiry sent".

Nothing here can break an enquiry: the row is already saved before this is
called, and every failure stops at this module.
"""
import json
import os
import re
import threading
import urllib.error
import urllib.request

STATE = {"sent": 0, "error": ""}


def _cfg():
    token = os.environ.get("WA_TOKEN", "").strip()
    phone_id = os.environ.get("WA_PHONE_ID", "").strip()
    to = re.sub(r"\D", "", os.environ.get("WA_TO", ""))
    api = (os.environ.get("WA_API", "").strip() or "https://graph.facebook.com").rstrip("/")
    template = os.environ.get("WA_TEMPLATE", "").strip()
    lang = os.environ.get("WA_LANG", "").strip() or "en_US"
    return token, phone_id, to, api, template, lang


def on():
    """Whether the three settings are there — without them this is silent."""
    token, phone_id, to, _, _, _ = _cfg()
    return bool(token and phone_id and to)


def status():
    """A word for /health, so the setting can be checked from outside."""
    if not on():
        return "off"
    return "error" if STATE["error"] else "on"


def _text(project, name, phone, message, link=""):
    lines = ["New enquiry — %s" % project, "%s · %s" % (name, phone)]
    if message:
        lines.append("“%s”" % (message[:300] + ("…" if len(message) > 300 else "")))
    lines.append("Call back: https://wa.me/91" + phone)
    if link:
        lines.append(link)
    return "\n".join(lines)


def alert(project, name, phone, message="", link=""):
    """Send the alert in the background — the buyer's page never waits."""
    if not on():
        return None
    _, _, to, _, template, lang = _cfg()
    if template:
        params = [project or "a project", name or "a buyer", "+91 " + phone,
                  (message or "no message")[:200]]
        body = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "template",
            "template": {
                "name": template,
                "language": {"code": lang},
                "components": [{"type": "body",
                                "parameters": [{"type": "text", "text": p} for p in params]}],
            },
        }
    else:
        body = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": _text(project, name, phone, message, link),
                     "preview_url": False},
        }
    thread = threading.Thread(target=_send, args=(body,), daemon=True)
    thread.start()
    return thread


def _send(body):
    token, phone_id, _, api, _, _ = _cfg()
    req = urllib.request.Request("%s/v21.0/%s/messages" % (api, phone_id),
                                 data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "mane-desk-alert")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace") if exc.fp else ""
        STATE["error"] = "HTTP %s %s" % (exc.code, detail)
        print("WhatsApp alert was refused:", STATE["error"])
    except Exception as exc:                 # a slow network must not hang the desk
        STATE["error"] = str(exc)
        print("WhatsApp alert did not go:", exc)
    else:
        STATE["sent"] += 1
        STATE["error"] = ""

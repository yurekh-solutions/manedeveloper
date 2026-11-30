# -*- coding: utf-8 -*-
"""Turn a pasted video link into something a browser can actually play.

The owner copies whatever the share button gave them. That is almost never
the address a frame accepts: YouTube only allows its own /embed/ form inside
a frame, Google Drive only its /preview form, and an Instagram reel cannot be
framed at all — it just shows an empty box.

So the link is cleaned up on the way in and the listing is told how to use
it: "iframe" for a site that frames, "direct" for a plain video file the
browser plays itself, and "link" for everything else, which becomes a quiet
"Watch the video" button instead of a broken frame.

Nothing is stored anywhere but the link, so a walkthrough of any length costs
the desk forty bytes and survives a restart with the rest of the listing.
"""
import re
from urllib.parse import parse_qs, urlparse

DIRECT = (".mp4", ".webm", ".mov", ".m4v", ".ogv")
YOUTUBE_HOSTS = ("youtube.com", "youtube-nocookie.com")
NAMED = {"instagram.com": "Instagram", "facebook.com": "Facebook", "fb.watch": "Facebook",
         "linkedin.com": "LinkedIn", "x.com": "X", "twitter.com": "X"}


def _host(url):
    """The site name without the www / m prefix, so one check covers all."""
    host = url.netloc.lower().split(":")[0]
    for lead in ("www.", "m."):
        if host.startswith(lead):
            host = host[len(lead):]
    return host


def _seconds(value):
    """'90', '90s', '1m30s' → 90, the only form the players take."""
    if not value:
        return ""
    value = value.strip()
    if value.isdigit():
        return value
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value)
    if not match:
        return ""
    hours, minutes, secs = (int(part or 0) for part in match.groups())
    total = hours * 3600 + minutes * 60 + secs
    return str(total) if total else ""


def _youtube(url):
    """The video id from any YouTube shape the share button can produce."""
    host = _host(url)
    path = url.path.strip("/")
    if host == "youtu.be":
        return path.split("/")[0]
    if host in YOUTUBE_HOSTS:
        if path.startswith("watch"):
            return (parse_qs(url.query).get("v") or [""])[0]
        for lead in ("shorts", "live", "embed", "v"):
            if path.startswith(lead + "/"):
                return path.split("/")[1]
    return ""


def _vimeo(url):
    if "vimeo.com" not in _host(url):
        return ""
    parts = [p for p in url.path.split("/") if p.isdigit()]
    return parts[-1] if parts else ""


def _drive(url):
    if "drive.google.com" not in url.netloc.lower():
        return ""
    match = re.search(r"/d/([A-Za-z0-9_-]{10,})", url.path)
    return match.group(1) if match else ""


def playable(link):
    """{'url': playable address, 'play': 'iframe'|'direct'|'link', 'site': name}."""
    link = (link or "").strip()
    if not link:
        return {"url": "", "play": "link", "site": ""}
    if not link.startswith(("http://", "https://")):
        link = "https://" + link
    url = urlparse(link)

    start = _seconds((parse_qs(url.query).get("t") or parse_qs(url.query).get("start")
                      or [""])[0])
    tail = ("?start=" + start) if start else ""

    video = _youtube(url)
    if video:
        return {"url": "https://www.youtube.com/embed/" + video + tail,
                "play": "iframe", "site": "YouTube"}

    video = _vimeo(url)
    if video:
        return {"url": "https://player.vimeo.com/video/" + video + tail,
                "play": "iframe", "site": "Vimeo"}

    video = _drive(url)
    if video:
        return {"url": "https://drive.google.com/file/d/%s/preview" % video,
                "play": "iframe", "site": "Google Drive"}

    if url.path.lower().endswith(DIRECT):
        return {"url": link, "play": "direct", "site": ""}

    # instagram, facebook, a property portal page: a frame would stay blank,
    # so the listing shows a button and lets the site play it itself
    host = _host(url)
    name = next((label for tail, label in NAMED.items() if host.endswith(tail)), "")
    return {"url": link, "play": "link", "site": name}

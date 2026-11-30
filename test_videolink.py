# -*- coding: utf-8 -*-
"""A pasted video link has to actually play on the public page.

YouTube only frames its /embed/ address, Drive only /preview, and a reel
cannot be framed at all — so the link is cleaned on the way in and the page
is told how to use it. Checked here: every shape the share button produces,
what the buyer's page ends up showing, and that a link can be removed again.
"""
import os
import sqlite3

import app as A
import videolink as V

A.DB = "test_video.db"
if os.path.exists(A.DB):
    os.remove(A.DB)

WATCH = "https://www.youtube.com/watch?v=abc123XYZ_-&t=90s"
EMBED = "https://www.youtube.com/embed/abc123XYZ_-?start=90"

CASES = [
    # what the share button gives                     playable address                                   how
    (WATCH, EMBED, "iframe", "YouTube"),
    ("https://youtu.be/abc123XYZ_-", "https://www.youtube.com/embed/abc123XYZ_-", "iframe", "YouTube"),
    ("https://www.youtube.com/shorts/abc123XYZ_-",
     "https://www.youtube.com/embed/abc123XYZ_-", "iframe", "YouTube"),
    ("https://m.youtube.com/watch?v=abc123XYZ_-&t=1m30s",
     EMBED, "iframe", "YouTube"),
    ("https://www.youtube.com/embed/abc123XYZ_-", "https://www.youtube.com/embed/abc123XYZ_-",
     "iframe", "YouTube"),
    ("youtube.com/watch?v=abc123XYZ_-", "https://www.youtube.com/embed/abc123XYZ_-",
     "iframe", "YouTube"),
    ("https://vimeo.com/912345678", "https://player.vimeo.com/video/912345678", "iframe", "Vimeo"),
    ("https://drive.google.com/file/d/1AbCdEfGhIjKlMn/view?usp=sharing",
     "https://drive.google.com/file/d/1AbCdEfGhIjKlMn/preview", "iframe", "Google Drive"),
    ("https://cdn.example.com/walkthrough.mp4", "https://cdn.example.com/walkthrough.mp4",
     "direct", ""),
    ("https://www.instagram.com/reel/Cxyz123abc/",
     "https://www.instagram.com/reel/Cxyz123abc/", "link", "Instagram"),
]


def main():
    # 1. every link shape resolves to something a browser can play
    for link, want_url, want_play, want_site in CASES:
        got = V.playable(link)
        assert got["url"] == want_url, (link, got)
        assert got["play"] == want_play, (link, got)
        assert got["site"] == want_site, (link, got)
    assert V.playable("")["url"] == "", "an empty box must not invent a link"
    print("1. watch, shorts, youtu.be, vimeo, drive, mp4 and reel links all resolve")

    A.init_db()
    con = sqlite3.connect(A.DB)
    con.execute("DELETE FROM properties")
    con.commit()
    con.close()

    A.app.config["TESTING"] = True
    c = A.app.test_client()
    assert c.post("/login", data={"email": A.admin_email(),
                                  "password": A.ADMIN_PASSWORD}).status_code == 302

    base = {"name": "Vihang Ventura", "developer": "Vihang", "property_type": "Residential",
            "locality": "Ghodbunder Road", "address": "", "rera": "", "highlights": "",
            "connectivity": "", "tags": "", "notes": "",
            "cfg_label": ["1 BHD"], "cfg_carpet": ["420 sq.ft."],
            "cfg_price": ["₹65 Lakhs"], "action": "publish"}

    # 2. the usual paste — a normal YouTube watch link — plays in the buyer's page
    r = c.post("/new", data=dict(base, video_url=WATCH))
    assert r.status_code == 302, r.status_code
    pid = int(r.headers["Location"].split("/property/")[1])
    con = sqlite3.connect(A.DB)
    slug = con.execute("SELECT slug FROM properties WHERE id=?", (pid,)).fetchone()[0]
    media = con.execute("SELECT media FROM properties WHERE id=?", (pid,)).fetchone()[0]
    con.close()
    assert EMBED in media, media
    assert "watch?v=" not in media, "the raw watch address would have stayed blank"

    page = c.get("/l/" + slug).get_data(as_text=True)
    assert EMBED in page, "the buyer's page must frame the playable address"
    assert "<iframe" in page and "allowfullscreen" in page
    assert "class=\"galLink\"" not in page, "a frame works here, no button needed"
    print("2. a pasted YouTube link plays inside the listing")

    # 3. a link that cannot be framed becomes a button, not a blank box
    r = c.post(f"/edit/{pid}", data=dict(base, video_url=CASES[-1][0]))
    assert r.status_code == 302, r.status_code
    page = c.get("/l/" + slug).get_data(as_text=True)
    assert "class=\"galLink\"" in page and "Watch the video" in page
    assert "instagram.com/reel/Cxyz123abc" in page
    assert "player.vimeo.com" not in page and "youtube.com/embed" not in page
    print("3. a reel link shows a Watch button instead of an empty frame")

    # 4. a plain video file is played by the browser itself
    c.post(f"/edit/{pid}", data=dict(base, video_url="https://cdn.example.com/site-visit.mp4"))
    page = c.get("/l/" + slug).get_data(as_text=True)
    assert "<video src=\"https://cdn.example.com/site-visit.mp4\"" in page, page
    assert "controls" in page and "playsinline" in page
    print("4. a direct mp4 link is played by the page itself")

    # 5. the owner can take a pasted video off again
    form = c.get(f"/edit/{pid}").get_data(as_text=True)
    assert "cdn.example.com/site-visit.mp4" in form, "the form must offer the link to remove"
    c.post(f"/edit/{pid}", data={"name": "Vihang Ventura", "developer": "Vihang",
                                 "property_type": "Residential", "locality": "Ghodbunder Road",
                                 "cfg_label": ["1 BHD"], "cfg_carpet": ["420 sq.ft."],
                                 "cfg_price": ["₹65 Lakhs"],
                                 "media_del": ["https://cdn.example.com/site-visit.mp4"],
                                 "action": "save"})
    con = sqlite3.connect(A.DB)
    left = con.execute("SELECT media FROM properties WHERE id=?", (pid,)).fetchone()[0]
    con.close()
    assert "site-visit.mp4" not in (left or ""), left
    print("5. a pasted video can be removed from the listing")

    print("\nVIDEO LINK TESTS PASSED")


if __name__ == "__main__":
    main()

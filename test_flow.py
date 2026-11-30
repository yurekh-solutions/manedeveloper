# -*- coding: utf-8 -*-
"""End-to-end walk of the flowchart: create → autofill → publish
→ public link → buyer enquiry → owner works the enquiry → reports.

Covers the whole desk, not just the old happy path: QR codes, the PDF
brochure, the public portfolio page, source tracking, the mini CRM,
bulk actions, the duplicate guard and the analytics page.
"""
import io
import os
import pathlib
import re
import sqlite3
import zipfile
import app as A

A.DB = "test_properties.db"
if os.path.exists(A.DB):
    os.remove(A.DB)

SAMPLE = """Surya Heritage (B), Mira Road (E)
Premium Residential Project by Sunrise Builders.
Location: Kanakia Road, Mira Road, Thane
MahaRERA Registered – 1234567890
Configuration & Pricing:
1 BHK – 420 sq.ft. carpet – ₹65 Lakhs
Project Highlights:
Vaastu-Compliant Layouts
Elevated Parking & CCTV Surveillance"""


def enquiry_id(slug):
    con = sqlite3.connect(A.DB)
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT id FROM enquiries ORDER BY id DESC LIMIT 1").fetchone()
    con.close()
    return row["id"] if row else None


def main():
    A.init_db()
    A.app.config["TESTING"] = True
    c = A.app.test_client()

    # 1. owner opens the site → pushed to login; guest cannot see dashboard
    r = c.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    r = c.post("/login", data={"email": A.admin_email(), "password": "wrong"},
               follow_redirects=True)
    assert "Invalid" in r.get_data(as_text=True)
    assert c.get("/").status_code == 302  # still not authenticated
    r = c.post("/login", data={"email": A.admin_email(), "password": A.ADMIN_PASSWORD})
    assert r.status_code == 302
    r = c.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Paste the details, get a link" in html, "the front door is the one box"
    assert "<svg" in html, "icons should be inline svg"

    # 2. create listing: paste text → autofill API fills fields
    r = c.post("/api/parse", json={"text": SAMPLE})
    d = r.get_json()
    assert d["name"] == "Surya Heritage (B)" and d["counts"]["configs"] == 1

    # 3. duplicate guard spots the seeded project with a very similar name
    r = c.get("/api/duplicate", query_string={"name": d["name"]})
    assert r.status_code == 200 and r.get_json(), "the seeded listing should be flagged"
    assert r.get_json()[0]["name"].startswith("Surya Heritage"), r.get_json()

    # 4. owner reviews and publishes
    r = c.post("/new", data={
        "name": d["name"], "developer": d["developer"], "property_type": d["property_type"],
        "locality": d["locality"], "address": d["address"], "rera": d["rera"],
        "highlights": d["highlights"], "connectivity": "", "tags": d["tags"], "notes": "",
        "cfg_label": [x["label"] for x in d["configs"]],
        "cfg_carpet": [x["carpet"] for x in d["configs"]],
        "cfg_price": [x["price"] for x in d["configs"]],
        "action": "publish",
    })
    assert r.status_code == 302, r.status_code
    pid = int(r.headers["Location"].split("/property/")[1])

    # 5. listing page went live → find slug from detail page
    r = c.get(f"/property/{pid}")
    html = r.get_data(as_text=True)
    assert "Live" in html
    slug = re.search(r"/l/([a-z0-9\-]+)", html).group(1)

    # 6. the duplicate guard still flags it, and excludes itself when editing
    dup = c.get("/api/duplicate", query_string={"name": "Surya Heritage B"}).get_json()
    assert dup and dup[0]["id"] == pid, dup
    rest = c.get("/api/duplicate", query_string={"name": "Surya Heritage B",
                                                  "exclude": pid}).get_json()
    assert all(x["id"] != pid for x in rest), f"exclude did not work: {rest}"

    # 7. QR code per listing
    r = c.get(f"/l/{slug}/qr.svg")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml"
    svg = r.get_data(as_text=True)
    assert svg.startswith("<svg") and "<rect" in svg, "QR should be vector rects"
    # png only when Pillow is present; otherwise it falls back to the svg
    assert c.get(f"/l/{slug}/qr.png").status_code in (200, 302)

    # 8. PDF brochure, made on this machine
    r = c.get(f"/property/{pid}/brochure.pdf")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    pdf = r.get_data()
    assert pdf[:5] == b"%PDF-" and len(pdf) > 1500, (pdf[:8], len(pdf))

    # 9. success state: public link opens without login
    c2 = A.app.test_client()  # fresh guest browser = buyer
    r = c2.get(f"/l/{slug}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Surya Heritage (B)" in html and "Send enquiry" in html
    assert 'name="source" value="link"' in html, "plain link should be tracked as a link"

    # 10. the public portfolio page is browsable by a guest
    r = c2.get("/portfolio")
    assert r.status_code == 200 and "Surya Heritage (B)" in r.get_data(as_text=True)
    assert f"/l/{slug}" in r.get_data(as_text=True)

    # 11. buyer arrives from the QR code and enquires → source sticks
    r = c2.get(f"/l/{slug}", query_string={"src": "qr"})
    assert 'name="source" value="qr"' in r.get_data(as_text=True), "?src= should reach the form"
    r = c2.post(f"/l/{slug}/enquiry", data={"name": "Ravi Kumar", "phone": "9998887776",
                                           "message": "Site visit Saturday?",
                                           "source": "qr"})
    assert r.status_code == 302

    # 12. owner sees the enquiry on the listing and on the desk
    r = c.get(f"/property/{pid}")
    html = r.get_data(as_text=True)
    assert "Ravi Kumar" in html and "9998887776" in html and "Site visit Saturday?" in html
    assert "QR code" in html, "source label should show on the listing"
    r = c.get("/")
    assert "1 buyer asked" in r.get_data(as_text=True), "plain English enquiry count"

    # 13. mini CRM: stage, channel and follow-up date save on their own
    eid = enquiry_id(slug)
    r = c.post(f"/enquiry/{eid}/update", data={
        "stage": "Meeting booked", "source": "walkin", "follow_up": "2026-12-05",
        "note": "call before lunch", "next": f"/property/{pid}"}, follow_redirects=True)
    assert r.status_code == 200
    row = sqlite3.connect(A.DB).execute(
        "SELECT stage, source, follow_up FROM enquiries WHERE id=?", (eid,)).fetchone()
    assert row == ("Meeting booked", "walkin", "2026-12-05"), row
    # junk is refused rather than written
    c.post(f"/enquiry/{eid}/update", data={"stage": "DONE", "source": "<script>"})
    row = sqlite3.connect(A.DB).execute(
        "SELECT stage, source FROM enquiries WHERE id=?", (eid,)).fetchone()
    assert row == ("Meeting booked", "walkin"), f"bad values leaked in: {row}"

    # 14. the enquiries list filters and shows the buyer
    r = c.get("/enquiries")
    html = r.get_data(as_text=True)
    assert "Ravi Kumar" in html and "Meeting booked" in html
    assert c.get("/enquiries", query_string={"stage": "New"}).get_data(as_text=True) \
        .count("Ravi Kumar") == 0, "stage filter should hide it"
    assert "Ravi Kumar" in c.get("/enquiries", query_string={"stage": "Meeting booked"}) \
        .get_data(as_text=True)

    # 15. reports page counts it
    r = c.get("/analytics")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Where buyers come from" in html and "Ravi Kumar" not in html, "no buyer names on reports"

    # 16. bulk actions: one ticked listing, brochures come back zipped
    r = c.post("/bulk", data={"ids": [pid], "do": "brochures"})
    assert r.status_code == 200 and r.mimetype == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.get_data()))
    assert z.namelist() and z.read(z.namelist()[0])[:5] == b"%PDF-", z.namelist()
    r = c.post("/bulk", data={"ids": [pid], "do": "unpublish"}, follow_redirects=True)
    assert "drafts" in r.get_data(as_text=True)
    # a draft drops out of the sitemap and tells anyone opening the link
    assert f"/l/{slug}" not in c.get("/sitemap.xml").get_data(as_text=True)
    page = c2.get(f"/l/{slug}").get_data(as_text=True)
    assert "preview link" in page, "draft should show the preview notice"
    c.post("/bulk", data={"ids": [pid], "do": "publish"})
    assert f"/l/{slug}" in c.get("/sitemap.xml").get_data(as_text=True)
    assert "preview link" not in c2.get(f"/l/{slug}").get_data(as_text=True)

    # 17. plain copy: no emoji in the page furniture, nothing that says the f-word
    emoji = re.compile("[\U0001F000-\U0001FAFF\u2190-\u21FF\u2600-\u27BF\u2B00-\u2B5F]")
    for f in pathlib.Path("templates").glob("*.html"):
        hits = emoji.findall(f.read_text(encoding="utf-8"))
        assert not hits, f"emoji still in {f.name}: {sorted(set(hits))}"
    assert A.neat("✅ Vaastu-Compliant Layouts") == "Vaastu-Compliant Layouts"
    assert A.neat("📍 Location: Kanakia Road") == "Location: Kanakia Road"
    for path in ("/", "/portfolio", f"/property/{pid}", f"/l/{slug}", "/enquiries",
                 "/analytics", "/new", f"/edit/{pid}", "/brand", "/password",
                 "/import-excel"):
        body = c.get(path).get_data(as_text=True)
        assert " free " not in " " + body.lower() + " ", f"'free' found on {path}"
    # the old Team page is gone
    assert c.get("/team").status_code == 302
    login_page = A.app.test_client().get("/login").get_data(as_text=True).lower()
    assert " free " not in " " + login_page + " "
    # the buyer's page shows the tick list without the pasted stickers on top
    guest = c2.get(f"/l/{slug}").get_data(as_text=True)
    assert "Vaastu-Compliant Layouts" in guest
    assert "\U0001F3C6" not in guest, "emoji should not reach the tick list"
    # the WhatsApp card carries the words only — some phones show emoji as a blank gap
    owner_page = c.get(f"/property/{pid}").get_data(as_text=True)
    wa_card = re.search(r'<pre id="wa">(.*?)</pre>', owner_page, re.S).group(1)
    assert not emoji.search(wa_card), f"emoji left in the WhatsApp card: {wa_card}"
    # the copyable message ends with the tracked link, so pasting it is enough
    assert f"/l/{slug}?src=whatsapp" in wa_card, "share card should carry the project link"

    # 18. keyword rank still works for owner
    r = c.get("/?q=vaastu")
    assert "Surya Heritage (B)" in r.get_data(as_text=True)

    # 19. the backup page hands out one file with the listings and the photos in it
    assert c.get("/backup").status_code == 200
    zres = c.get("/backup/download")
    assert zres.status_code == 200 and zres.data[:2] == b"PK", "a real zip should come back"
    import io as _io
    import json as _json
    import zipfile as _zip
    with _zip.ZipFile(_io.BytesIO(zres.data)) as _z:
        _names = _z.namelist()
        _data = _json.loads(_z.read("listings.json"))
    assert "listings.json" in _names
    assert any(row["name"] == "Surya Heritage (B)" for row in _data["properties"])
    # every photo that exists on disk inside a listing must be inside the zip too
    on_disk = 0
    for _row in _data["properties"]:
        for _m in _json.loads(_row.get("media") or "[]"):
            _rel = _m.get("path") or ""
            if _rel and os.path.isfile(os.path.join("static", _rel)):
                on_disk += 1
                assert _rel in _names, _rel
    print(f"  backup carries {on_disk} photo(s) on disk")

    # 20. photo order picks the cover, and duplicate starts a clean next phase
    if not any(_m.get("path") for _row in _data["properties"]
               if _row["id"] == pid for _m in _json.loads(_row.get("media") or "[]")):
        from PIL import Image as _Image

        def _shot(colour, name):
            _buf = _io.BytesIO()
            _Image.new("RGB", (700, 500), colour).save(_buf, "JPEG")
            _buf.seek(0)
            return (_buf, name)

        c.post(f"/edit/{pid}", data={
            "name": "Surya Heritage (B)", "developer": "Sunrise Builders",
            "property_type": "Residential", "locality": "Mira Road",
            "photos": [_shot((190, 40, 40), "a.jpg"), _shot((40, 90, 190), "b.jpg")],
            "cfg_label": ["1 BHK"], "cfg_carpet": ["420 sq.ft."], "cfg_price": ["₹65 Lakhs"],
            "action": "publish",
        }, content_type="multipart/form-data")
    _con = sqlite3.connect(A.DB)
    _paths = [_m["path"] for _m in _json.loads(
        _con.execute("SELECT media FROM properties WHERE id=?", (pid,)).fetchone()[0] or "[]")]
    _con.close()
    assert len(_paths) >= 2, _paths
    _page = c.get(f"/property/{pid}").get_data(as_text=True)
    assert "Photo order" in _page and "Duplicate" in _page
    c.post(f"/property/{pid}/photo-order", data={"path": _paths[-1], "move": "cover"})
    _con = sqlite3.connect(A.DB)
    _after = [_m["path"] for _m in _json.loads(
        _con.execute("SELECT media FROM properties WHERE id=?", (pid,)).fetchone()[0])]
    _con.close()
    assert _after[0] == _paths[-1], _after
    assert sorted(_after) == sorted(_paths), "no photo may be lost while reordering"

    r = c.post(f"/duplicate/{pid}", follow_redirects=True)
    assert "Copied as a draft" in r.get_data(as_text=True)
    _con = sqlite3.connect(A.DB)
    _con.row_factory = sqlite3.Row
    _copy = _con.execute("SELECT * FROM properties WHERE name=?",
                         ("Surya Heritage (B) (copy)",)).fetchone()
    _con.close()
    assert _copy is not None and _copy["published"] == 0 and _copy["media"] == "[]"
    assert _copy["configs"] and _copy["slug"], "sizes and a fresh link should come along"
    for _rel in _after:      # test photos must not litter the real uploads folder
        _fp = os.path.join("static", _rel)
        if os.path.isfile(_fp):
            os.remove(_fp)
    print("  photo order picks the cover, duplicate opens a clean next phase")

    # 21. a card on the dashboard can be deleted, and its photo and enquiries go with it
    _page = c.get("/").get_data(as_text=True)
    assert 'formaction="/delete/%d"' % _copy["id"] in _page, "every card needs a delete option"
    _tmp_rel = "uploads/_delete_me.jpg"
    with open(os.path.join("static", _tmp_rel), "wb") as _fh:
        _fh.write(b"\xff\xd8\xff\xd9")
    _con = sqlite3.connect(A.DB)
    _con.execute("UPDATE properties SET media=? WHERE id=?",
                 (_json.dumps([{"kind": "photo", "path": _tmp_rel}]), _copy["id"]))
    _con.execute("INSERT INTO enquiries (property_id, name, phone, created_at)"
                 " VALUES (?,?,?,?)",
                 (_copy["id"], "Test buyer", "9000000000", "2026-01-01T00:00:00"))
    _con.commit()
    _con.close()
    _r = c.post(f"/delete/{_copy['id']}", follow_redirects=True)
    assert "was deleted" in _r.get_data(as_text=True)
    assert not os.path.isfile(os.path.join("static", _tmp_rel)), "the photo should go with it"
    _con = sqlite3.connect(A.DB)
    assert _con.execute("SELECT COUNT(*) FROM properties WHERE id=?",
                        (_copy["id"],)).fetchone()[0] == 0
    assert _con.execute("SELECT COUNT(*) FROM enquiries WHERE property_id=?",
                        (_copy["id"],)).fetchone()[0] == 0
    _con.close()
    print("  a card can be deleted from the dashboard, with its photo and enquiries")

    # 22. one message, a whole list of buyers, with the project link inside it
    _page = c.get(f"/send/{pid}").get_data(as_text=True)
    assert "Send to many buyers" in _page
    assert "wa.me" in _page, "every row needs a ready-made chat link"
    assert "/l/" in _page, "the message has to carry the project link"
    assert A.app.test_client().get(f"/send/{pid}").status_code == 302, \
        "the buyer list is for the owner only"
    print("  one message lined up for many buyers, owner only")

    # 23. the numbers sit behind the front door, on the Reports page
    _page = c.get("/analytics").get_data(as_text=True)
    assert 'class="flow"' in _page, "the five-step strip belongs on Reports now"
    for _step in ("Add a project", "Make it live", "Send the link",
                  "The buyer enquires", "Your phone rings"):
        assert _step in _page, _step
    assert "in the inbox" in _page and "kept" in _page
    assert "not set up" in _page, "a switched-off step has to say so plainly"
    print("  the five steps live on Reports, with numbers and an off marker")

    # 24. the front door: paste the details, press once, a link comes back
    _page = c.get("/").get_data(as_text=True)
    assert 'class="startForm"' in _page and "Make the link" in _page
    assert 'class="flow"' not in _page, "the front door is one box, not a panel of numbers"
    assert 'id="q"' in _page, "the finder still has to be there"
    assert "Numbers" in _page and "/analytics" in _page

    _r = c.post("/paste", data={"text": "GREEN VALLEY, Bhiwandi\n2 BHK – 520 sq ft – ₹48 Lakhs\n"
                                         "MahaRERA P51700099887"})
    assert _r.status_code == 302, _r.status_code
    _loc = _r.headers["Location"]
    assert "/property/" in _loc, _loc
    _new = int(_loc.split("/property/")[1])
    _con = sqlite3.connect(A.DB)
    _row = _con.execute("SELECT name, slug, published, configs FROM properties WHERE id=?",
                        (_new,)).fetchone()
    _con.close()
    assert _row and _row[0].lower().startswith("green valley"), _row
    assert _row[1], "no link means the whole point was missed"
    assert not _row[2], "a paste lands as a draft — the owner makes it live"
    assert "48" in (_row[3] or "") or "520" in (_row[3] or ""), _row[3]
    _detail = c.get(_loc).get_data(as_text=True)
    assert "/l/" + _row[1] in _detail, "the page that follows carries the link"

    # pasting the same project again opens the one already there, not a twin
    _again = c.post("/paste", data={"text": "GREEN VALLEY, Bhiwandi\n2 BHK – 520 sq ft – ₹48 Lakhs"})
    assert _again.headers["Location"].endswith("/property/%d" % _new), _again.headers
    _con = sqlite3.connect(A.DB)
    assert _con.execute("SELECT COUNT(*) FROM properties WHERE lower(name)='green valley'"
                        ).fetchone()[0] == 1, "the paste made a duplicate link"
    _con.close()

    # an empty or unreadable paste goes back to the box without making anything
    _before = c.get("/").get_data(as_text=True).count('class="cardwrap"')
    c.post("/paste", data={"text": "   "}, follow_redirects=True)
    assert c.get("/").get_data(as_text=True).count('class="cardwrap"') == _before
    print("  paste once, get a link; the same paste twice does not make a twin")

    print("ALL FLOW STEPS PASSED")
    print("  login  create+autofill  publish  duplicate guard  QR  brochure")
    print("  public page  portfolio  buyer enquiry with source  CRM  filters")
    print("  reports  bulk unpublish/publish/brochures  copy rules  keyword rank")
    print("  backup zip with listings and photos")


if __name__ == "__main__":
    main()
    os.remove(A.DB)

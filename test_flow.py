# -*- coding: utf-8 -*-
"""End-to-end walk of the flowchart: create → autofill → publish
→ public link → buyer enquiry → owner sees enquiry in My Properties."""
import os
import re
import app as A

A.DB = "test_properties.db"
if os.path.exists(A.DB):
    os.remove(A.DB)

SAMPLE = """Surya Heritage (B), Mira Road (E)
Premium Residential Project by Sunrise Builders.
📍Location: Kanakia Road, Mira Road, Thane
✅ MahaRERA Registered – 1234567890
🛏️ Configuration & Pricing:
1 BHK – 420 sq.ft. carpet – ₹65 Lakhs
🏆 Project Highlights:
Vaastu-Compliant Layouts
Elevated Parking & CCTV Surveillance"""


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
    assert "My Properties" in r.get_data(as_text=True)

    # 3-6. create listing: paste text → autofill API fills fields
    r = c.post("/api/parse", json={"text": SAMPLE})
    d = r.get_json()
    assert d["name"] == "Surya Heritage (B)" and d["counts"]["configs"] == 1

    # 7-8. owner reviews and publishes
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

    # 9. listing page went live → find slug from detail page
    r = c.get(f"/property/{pid}")
    html = r.get_data(as_text=True)
    assert "Live" in html
    slug = re.search(r"/l/([a-z0-9\-]+)", html).group(1)

    # 10. success state: public link opens without login
    c2 = A.app.test_client()  # fresh guest browser = buyer
    r = c2.get(f"/l/{slug}")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Surya Heritage (B)" in html and "Send enquiry" in html

    # 11. buyer sends an enquiry
    r = c2.post(f"/l/{slug}/enquiry", data={"name": "Ravi Kumar", "phone": "9998887776",
                                            "message": "Site visit Saturday?"})
    assert r.status_code == 302

    # 12. owner sees enquiry in My Properties / listing page
    r = c.get(f"/property/{pid}")
    html = r.get_data(as_text=True)
    assert "Ravi Kumar" in html and "9998887776" in html and "Site visit Saturday?" in html
    r = c.get("/")
    assert "1 enquir" in r.get_data(as_text=True)

    # keyword rank still works for owner
    r = c.get("/?q=vaastu")
    assert "Surya Heritage (B)" in r.get_data(as_text=True)

    print("ALL FLOW STEPS PASSED ✔")
    print("  login ✔  create+autofill ✔  publish ✔  public page ✔")
    print("  buyer enquiry ✔  owner sees enquiry ✔  keyword rank ✔")


if __name__ == "__main__":
    main()
    os.remove(A.DB)

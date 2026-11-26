# -*- coding: utf-8 -*-
"""Excel/CSV importer test: builds a broker-style sheet, maps it, checks output."""
import io
import os
import app as A

A.DB = "test_properties.db"
if os.path.exists(A.DB):
    os.remove(A.DB)


def make_xlsx():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Project Name", "Builder", "Location", "City", "RERA No",
               "1 BHK Size", "1 BHK Price", "2 BHK Price", "Amenities", "Remarks"])
    ws.append(["Surya Heritage (A)", "Arun Arunction Co.", "Mira Road (E)", "Thane",
               "51700051908", "455 sq.ft.", 70.0, 98.0,
               "Vaastu-Compliant; High-Speed Elevators; CCTV", "All inclusive"])
    ws.append(["Lakeview Residency", "Shreeji Group", "Bhiwandi", "Thane",
               "", "", 60.5, "", "Parking, Solar Water Heater", ""])
    ws.append([None, None, None, None, None, None, None, None, None, None])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def make_csv():
    return io.BytesIO(
        "property,area,price\nGreen Heights,Kanakia Road,₹85 Lakhs\n".encode("utf-8-sig"))


def main():
    rows = A.read_sheet(make_xlsx(), "list.xlsx")
    items = A.map_sheet(rows)
    assert len(items) == 2, items
    s = items[0]
    assert s["name"] == "Surya Heritage (A)" and s["developer"] == "Arun Arunction Co."
    assert s["locality"] == "Mira Road (E)" and s["rera"] == "51700051908"
    labels = {c["label"]: c["price"] for c in s["configs"]}
    assert labels == {"1 BHK": "₹70", "2 BHK": "₹98"}, s["configs"]
    assert any(c["carpet"] == "455 sq.ft." for c in s["configs"])
    assert "Elevators" in s["highlights"] and "1 bhk" in s["tags"].lower()
    l = items[1]
    assert l["configs"][0]["price"] == "₹60.5", l["configs"]

    rows = A.read_sheet(make_csv(), "list.csv")
    items = A.map_sheet(rows)
    assert items[0]["name"] == "Green Heights" and items[0]["configs"][0]["price"] == "₹85 Lakhs"

    # full HTTP flow: upload → preview → add all → dashboard shows them
    A.init_db()
    A.app.config["TESTING"] = True
    c = A.app.test_client()
    c.post("/login", data={"email": A.admin_email(), "password": A.ADMIN_PASSWORD})
    data = {"sheet": (make_xlsx(), "brokers_list.xlsx")}
    r = c.post("/import-excel", data=data, content_type="multipart/form-data")
    html = r.get_data(as_text=True)
    assert "2 properties detected" in html, html[:400]
    import re
    payload = re.search(r'name="payload" value="([^"]+)"', html).group(1)
    import html as H
    r = c.post("/import-excel", data={"confirm": "1", "payload": H.unescape(payload)})
    assert r.status_code == 302
    html = c.get("/").get_data(as_text=True)
    assert "Surya Heritage (A)" in html and "Lakeview Residency" in html
    html = c.get("/?q=bhiwandi").get_data(as_text=True)
    assert "Lakeview Residency" in html
    print("EXCEL IMPORT TESTS PASSED ✔")
    print("  xlsx columns→fields ✔  BHK size/price→configs ✔  csv ✔  upload→preview→save ✔  rank ✔")


if __name__ == "__main__":
    main()
    os.remove(A.DB)

# -*- coding: utf-8 -*-
"""Quick self-test for the paste importer + keyword ranker."""
import sqlite3
import app as A

SAMPLE = """Surya Heritage (A), Mira Road (E)
Premium Residential & Commercial Project by Arun Arunction Co.

📍Location: Behind Ostwal Heights, Kanakia Road, Mira Road (E), Thane – 401107
✅ MahaRERA Registered – 51700051908

🛏️ Configuration & Pricing (All Inclusive):
1 BHK – 455 sq.ft. carpet – ₹70 Lakhs
2 BHK – 655 sq.ft. carpet – ₹98 Lakhs

🏆 Project Highlights:
Vaastu-Compliant Layouts
Earthquake-Resistant RCC Structure
Automatic High-Speed Elevators
Solar Water Heater, Fire Fighting System & Security Cabin
Elevated Parking & CCTV Surveillance

✨ Premium Interiors & Utilities:
False Ceiling with LED Lights
Vitrified Tile Flooring in All Rooms
Modular Kitchen with Granite Platform & Designer Tiles

📍 Excellent Connectivity:
Close to Western Express Highway, Mira Road Station, Renowned Schools, Hospitals, Malls & More."""

# The shape people actually forward on WhatsApp: no headings at all, emoji
# bullets, one price for the whole project and a number at the bottom.
LAUNCH = """✨ *INTRODUCING VIHANG VENTURA-TOWER 2* ✨
Your First Move in Business - A premium commercial address in the heart of Mira Road, designed for businesses that aspire to be ahead.

🏢 Premium Office Spaces | 350-560 Sq. Ft. Carpet
💰 Launch Price: ₹87.66 Lakhs Onwards*
🏨 Radisson Group of Hotels – 5-Star Hospitality
🚇 At Kashigaon Metro Station
🛣️ Excellent WEH Connectivity
✨ Vastu Compliant
🚗 8-Level Podium Parking
🌆 9th Floor E-Deck - 21,000 Sq. Ft. 15+ Amenities
🛍️ Dedicated Retail Ecosystem

One address. Multiple advantages. A business opportunity designed for the future.

🔥 MAKE YOUR FIRST MOVE IN BUSINESS.
MAKE IT VIHANG VENTURA.

📞 Exclusive Preview & Launch Details:
*Nimbesh Desai*
+91 9967370060"""


def main():
    launch = A.parse_listing(LAUNCH)
    assert launch["name"] == "Vihang Ventura-Tower 2", launch["name"]
    assert launch["property_type"] == "Commercial Office", launch["property_type"]
    assert launch["locality"] == "Mira Road", launch["locality"]
    assert launch["address"] == "Kashigaon Metro Station", launch["address"]
    assert launch["configs"] == [{"label": "Office space",
                                  "carpet": "350-560 sq.ft. carpet",
                                  "price": "₹87.66 Lakhs onwards"}], launch["configs"]
    assert "Radisson" in launch["highlights"] and "Vastu Compliant" in launch["highlights"]
    assert "Nimbesh" not in launch["highlights"], launch["highlights"]
    assert "Metro Station" in launch["connectivity"] and "WEH" in launch["connectivity"]
    assert "9967370060" in launch["notes"] and "Nimbesh Desai" in launch["notes"]
    print("LAUNCH MESSAGE PARSED", flush=True)

    # same facts, pipe separators and an emoji in front of every size row
    sunrise = A.parse_listing(
        "🏡 *LAUNCHING: SUNRISE PARK* 🏡\n"
        "Premium 1 and 2 BHK homes at Bhayandar West, near the station.\n\n"
        "🛏 1 BHK | 450 Sq. Ft. | ₹62 Lakhs\n"
        "🛏 2 BHK | 680 Sq. Ft. | ₹89 Lakhs\n"
        "✅ MahaRERA: P51700012345\n"
        "🏊 Clubhouse with swimming pool\n"
        "🚉 5 min from Bhayandar station\n"
        "📞 Call: Rohit Sharma 9820011223")
    assert sunrise["name"] == "Sunrise Park", sunrise["name"]
    assert sunrise["property_type"] == "Residential", sunrise["property_type"]
    assert sunrise["locality"] == "Bhayandar West", sunrise["locality"]
    assert [c["label"] for c in sunrise["configs"]] == ["1 BHK", "2 BHK"], sunrise["configs"]
    assert sunrise["highlights"] == "Clubhouse with swimming pool", sunrise["highlights"]
    assert "5 min from" in sunrise["connectivity"], sunrise["connectivity"]
    assert "Rohit Sharma" in sunrise["notes"], sunrise["notes"]

    # a shop message, one size in crore
    shop = A.parse_listing(
        "*NEW LAUNCH: KANAK ARCADE*\n"
        "Retail shops at Nalasopara East on the highway.\n\n"
        "🔹 Shop: 300 sq ft @ ₹45 Lakhs\n"
        "🔹 Shop: 650 sq ft @ ₹1.35 Cr\n"
        "🔹 24x7 water supply\n\n"
        "Contact Mr. Rahul 9867012345")
    assert shop["name"] == "Kanak Arcade", shop["name"]
    assert shop["property_type"] == "Retail Shop", shop["property_type"]
    assert shop["locality"] == "Nalasopara East", shop["locality"]
    assert len(shop["configs"]) == 2 and shop["configs"][1]["price"] == "₹1.35 Cr", shop["configs"]
    assert "Rahul" in shop["notes"], shop["notes"]
    print("OTHER MESSAGE SHAPES PARSED", flush=True)

    d = A.parse_listing(SAMPLE)
    for k in ("name", "locality", "developer", "property_type", "address", "rera"):
        print(f"{k:15}= {d[k]}")
    print("configs        =", d["configs"])
    print("highlights     =", d["highlights"].count("\n"), "lines")
    print("interiors      =", d["interiors"].count("\n"), "lines")
    print("connectivity   =", d["connectivity"])
    print("tags           =", d["tags"])

    # ranker smoke test on an in-memory DB
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE properties (id INTEGER PRIMARY KEY, name TEXT,
        developer TEXT, property_type TEXT, locality TEXT, address TEXT, city TEXT,
        rera TEXT, configs TEXT, highlights TEXT, interiors TEXT, connectivity TEXT,
        tags TEXT, notes TEXT, created_at TEXT)""")
    import json
    conn.execute(
        "INSERT INTO properties (name, developer, property_type, locality, address, city,"
        " rera, configs, highlights, interiors, connectivity, tags, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (d["name"], d["developer"], d["property_type"], d["locality"], d["address"],
         "Thane", d["rera"], json.dumps(d["configs"], ensure_ascii=False),
         d["highlights"], d["interiors"], d["connectivity"], d["tags"], ""),
    )
    conn.execute(
        "INSERT INTO properties (name, locality, tags, configs) VALUES (?,?,?,?)",
        ("Lakeview Residency", "Bhiwandi", "2 bhk, budget",
         json.dumps([{"label": "2 BHK", "carpet": "700 sq.ft.", "price": "₹60 Lakhs"}])),
    )
    rows = conn.execute("SELECT * FROM properties").fetchall()
    for q in ("1 bhk", "mira road", "vaastu", "51700051908", "2 bhk", "bhiwandi"):
        res = A.rank_properties(q, rows)
        top = res[0]["name"] if res else "NO MATCH"
        print(f"query {q!r:18} -> {top} (n={len(res)}, top_score={res[0]['score'] if res else 0})")


if __name__ == "__main__":
    main()

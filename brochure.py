# -*- coding: utf-8 -*-
"""Printable PDF brochure for a listing, generated on this machine.

Nothing is uploaded anywhere: reportlab lays out the page and the QR code is
drawn as vectors, so the file is small, sharp and safe to email or print.

Look and feel follows the site — navy #013052 band, gold accent, white body,
one photo up top, sizes and prices, then the plain-English detail blocks.
"""
import io
import os
import re

from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as _canvas

from qrcodes import draw_qr

PAGE_W, PAGE_H = A4
M = 42                      # page margin
NAVY = "#013052"
NIGHT = "#012238"
GOLD = "#b8892b"
INK = "#1b1f24"
MUTED = "#5f6874"
LINE = "#dfe6ee"
TINT = "#eef3f9"

# ₹ needs a real TrueType font — Helvetica has no rupee glyph
_TTF = [
    ("arial", r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
    ("segoe", r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
    ("dejavu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("liberation", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
]
HAS_RUPEE = False


def _fonts():
    """Register a nice font once. Returns (regular, bold) names."""
    global HAS_RUPEE
    if "Body" in pdfmetrics.getRegisteredFontNames():
        return "Body", "Body-Bold"
    for _tag, reg, bold in _TTF:
        if os.path.isfile(reg) and os.path.isfile(bold):
            try:
                pdfmetrics.registerFont(TTFont("Body", reg))
                pdfmetrics.registerFont(TTFont("Body-Bold", bold))
                HAS_RUPEE = True
                return "Body", "Body-Bold"
            except Exception:
                continue
    return "Helvetica", "Helvetica-Bold"


REG, BOLD = _fonts()


# A printed page carries words, not chat stickers. Pasted descriptions often
# arrive with ✅ 📍 🏆 and the fonts have no picture for them, so they are dropped.
_STICKERS = re.compile(
    "[\u2022\u2190-\u21FF\u2600-\u27BF\u2B00-\u2B5F\U0001F000-\U0001FAFF\uFE0F\u200D]")


def _txt(s):
    """Keep the rupee sign only when the font can draw it."""
    s = re.sub(r"\s{2,}", " ", _STICKERS.sub("", s or "")).strip()
    return s if HAS_RUPEE else s.replace("₹", "Rs. ")


def _wrap(canv, text, font, size, width):
    """Greedy word wrap → list of lines. Breaks long words that cannot fit."""
    out, line = [], ""
    for word in (text or "").split():
        trial = (line + " " + word).strip()
        if canv.stringWidth(trial, font, size) <= width:
            line = trial
        else:
            if line:
                out.append(line)
            while canv.stringWidth(word, font, size) > width:
                cut = len(word)
                while cut > 1 and canv.stringWidth(word[:cut], font, size) > width:
                    cut -= 1
                out.append(word[:cut])
                word = word[cut:]
            line = word
    if line:
        out.append(line)
    return out or [""]


def _photo(path):
    """Uploaded photo → a reportlab image, converting webp when Pillow is there."""
    full = os.path.join("static", path) if not os.path.isabs(path) else path
    if not os.path.isfile(full):
        return None
    low = full.lower()
    try:
        if low.endswith((".jpg", ".jpeg", ".png")):
            return ImageReader(full)
        from PIL import Image
        with Image.open(full) as im:
            return ImageReader(im.convert("RGB"))
    except Exception:
        return None


def fill_image(canv, img, x, y, w, h):
    """Draw an image into the box, cropping the edges instead of leaving gaps."""
    try:
        iw, ih = img.getSize()
        scale = max(w / float(iw), h / float(ih))
        dw, dh = iw * scale, ih * scale
        canv.saveState()
        p = canv.beginPath()
        p.rect(x, y, w, h)
        canv.clipPath(p, stroke=0)
        canv.drawImage(img, x - (dw - w) / 2.0, y - (dh - h) / 2.0, dw, dh, mask="auto")
        canv.restoreState()
    except Exception:
        try:
            canv.restoreState()
        except Exception:
            pass


class Brochure:
    """Cursor-driven page writer: everything flows down, new page when full."""

    def __init__(self, buf, brand, url, title):
        self.c = _canvas.Canvas(buf, pagesize=A4)
        self.c.setTitle(_txt(f"{title} — {brand.get('agency', '')}").strip(" —"))
        self.c.setAuthor(_txt(brand.get("agency") or "Mane Developers"))
        self.c.setSubject(_txt(brand.get("tagline") or "Property brochure"))
        self.brand, self.url = brand, url
        self.y = PAGE_H - M
        self.pages = 0

    # ------------------------------------------------------------- basics --
    def space(self, n):
        self.y -= n

    def need(self, n):
        """Start a fresh page if fewer than n points are left (footer band = 60)."""
        if self.y - n < 78:
            self.new_page()
            return True
        return False

    def new_page(self):
        self.c.showPage()
        self.pages += 1
        self.y = PAGE_H - M

    def text(self, s, size=10, font=None, color=INK, width=None, x=None, gap=4,
             align="left"):
        font = font or REG
        width = width or (PAGE_W - 2 * M)
        x = M if x is None else x
        for ln in _wrap(self.c, _txt(s), font, size, width):
            self.need(size + gap)
            self.c.setFont(font, size)
            self.c.setFillColor(color)
            if align == "center":
                self.c.drawCentredString(PAGE_W / 2.0, self.y, ln)
            else:
                self.c.drawString(x, self.y, ln)
            self.y -= size + gap
        return self.y

    def heading(self, s, size=13):
        self.need(size + 20)
        # the short navy bar sits beside the capitals, not under the baseline
        self.c.setFillColor(NAVY)
        self.c.rect(M, self.y - 1.5, 3, size + 1.5, stroke=0, fill=1)
        self.c.setFont(BOLD, size)
        self.c.setFillColor(NAVY)
        self.c.drawString(M + 10, self.y, _txt(s))
        self.y -= size + 8

    def bullets(self, items, size=9.6, color=INK):
        width = PAGE_W - 2 * M - 12
        for it in items:
            lines = _wrap(self.c, _txt(it), REG, size, width)
            self.need(len(lines) * (size + 3) + 3)
            self.c.setFillColor(GOLD)
            self.c.circle(M + 3, self.y + size * 0.35, 1.7, stroke=0, fill=1)
            self.c.setFont(REG, size)
            self.c.setFillColor(color)
            for i, ln in enumerate(lines):
                self.c.drawString(M + 12, self.y, ln)
                self.y -= size + 3
            self.y -= 1

    def chip_row(self, chips, size=8.6):
        """Rounded pills, wrapping onto extra lines as needed."""
        x, y0 = M, self.y
        for label, sub in chips:
            w = max(self.c.stringWidth(label, BOLD, size),
                    self.c.stringWidth(sub, REG, size)) + 20
            if x + w > PAGE_W - M:
                x = M
                y0 -= 38
            self.need(44)
            self.c.setFillColor(TINT)
            self.c.roundRect(x, y0 - 32, w, 32, 7, stroke=0, fill=1)
            self.c.setFillColor(NAVY)
            self.c.setFont(BOLD, size)
            self.c.drawString(x + 9, y0 - 14, _txt(label))
            self.c.setFillColor(MUTED)
            self.c.setFont(REG, size - 0.6)
            self.c.drawString(x + 9, y0 - 25, _txt(sub))
            x += w + 8
        self.y = y0 - 52

    def rule(self, color=LINE):
        self.need(12)
        self.c.setStrokeColor(color)
        self.c.setLineWidth(0.7)
        self.c.line(M, self.y, PAGE_W - M, self.y)
        self.y -= 10

    # ------------------------------------------------------------ closing --
    def finish(self, opening=False):
        """Footer band with contact details + the scan-me QR on every page."""
        c, b = self.c, self.brand
        top = 60
        c.setFillColor(NAVY)
        c.rect(0, 0, PAGE_W, top, stroke=0, fill=1)
        c.setFillColor(GOLD)
        c.rect(0, top - 2.5, PAGE_W, 2.5, stroke=0, fill=1)
        left = []
        if b.get("phone"):
            left.append("Call " + b["phone"])
        if b.get("whatsapp"):
            left.append("WhatsApp " + b["whatsapp"])
        if b.get("email"):
            left.append(b["email"])
        c.setFont(BOLD, 10)
        c.setFillColor("#ffffff")
        c.drawString(M, top - 22, _txt(b.get("agency") or "Mane Developers"))
        c.setFont(REG, 8.4)
        c.setFillColor("#c9dbe9")
        y = top - 36
        for ln in left:
            c.drawString(M, y, _txt(ln))
            y -= 11
        if b.get("address"):
            for ln in _wrap(c, _txt(b["address"]), REG, 8.4, PAGE_W / 2 - M)[:2]:
                c.drawString(M, y, ln)
                y -= 11
        if opening and self.url:
            c.setFillColor("#ffffff")
            c.roundRect(PAGE_W - M - 46, 12, 46, 46, 4, stroke=0, fill=1)
            draw_qr(c, self.url, PAGE_W - M - 44, 14, 42)
            c.setFont(REG, 7.2)
            c.setFillColor("#c9dbe9")
            c.drawRightString(PAGE_W - M - 52, top - 22, "Scan for photos & latest price")
        c.setFillColor("#8fb0cb")
        c.setFont(REG, 7.2)
        c.drawRightString(PAGE_W - M, 6, "Prices and availability change — please confirm before you decide.")


def build(d, brand, url):
    """listing dict (as the templates see it) + brand + public link → PDF bytes."""
    buf = io.BytesIO()
    doc = Brochure(buf, brand, url, d.get("name") or "Property")
    c = doc.c
    MARGIN_TOP = PAGE_H - M

    # ---- cover band -------------------------------------------------------
    photos = [m for m in (d.get("media_list") or [])
              if m.get("kind") == "photo" and m.get("path")]
    cover = _photo(photos[0]["path"]) if photos else None
    band_h = 218 if cover else 126
    doc.need(band_h + 40)
    y0 = doc.y - band_h
    c.setFillColor(NIGHT)
    c.rect(0, y0, PAGE_W, band_h, stroke=0, fill=1)
    if cover:
        c.saveState()
        p = c.beginPath()
        p.rect(0, y0, PAGE_W, band_h)
        c.clipPath(p, stroke=0)
        fill_image(c, cover, 0, y0, PAGE_W, band_h)
        # soft scrim so the words stay readable over any photo
        c.setFillAlpha(0.72)
        c.setFillColor(NIGHT)
        c.rect(0, y0, PAGE_W, 84, stroke=0, fill=1)
        c.setFillAlpha(1)
        c.restoreState()
    # text is placed from the bottom of the band up, so lines never collide
    lines = []
    for txt, font, size, col in (
            (d.get("name") or "New project", BOLD, 21, "#ffffff"),
            (" · ".join([x for x in (d.get("property_type"), d.get("locality"),
                                    d.get("city")) if x]), REG, 10, "#c9dbe9"),
            (("By " + d["developer"]) if d.get("developer") else "", REG, 9, "#9dbdd6")):
        if (txt or "").strip():
            wrapped = _wrap(c, _txt(txt.strip()), font, size, PAGE_W - 2 * M)[:2]
            lines.append((wrapped, font, size, col))
    cursor = y0 + 8
    for wrapped, font, size, col in reversed(lines):
        c.setFont(font, size)
        c.setFillColor(col)
        for ln in reversed(wrapped):
            c.drawString(M, cursor, ln)
            cursor += size + 4
    doc.y = y0 - 22

    # ---- extra photos as a strip ------------------------------------------
    strip = [_photo(m["path"]) for m in photos[1:4]]
    strip = [s for s in strip if s]
    if strip:
        doc.need(78)
        gap = 8
        sw = (PAGE_W - 2 * M - gap * (len(strip) - 1)) / float(len(strip))
        for i, im in enumerate(strip):
            fill_image(c, im, M + i * (sw + gap), doc.y - 66, sw, 66)
        doc.space(78)

    # ---- quick facts ------------------------------------------------------
    if d.get("rera"):
        doc.need(34)
        c.setFillColor(TINT)
        c.roundRect(M, doc.y - 20, PAGE_W - 2 * M, 20, 5, stroke=0, fill=1)
        c.setFont(BOLD, 8.6)
        c.setFillColor(NAVY)
        c.drawString(M + 9, doc.y - 14, _txt(d["rera"].strip()))
        doc.space(34)

    configs = d.get("configs_list") or []
    if configs:
        doc.heading("Sizes and prices")
        chips = []
        for cfg in configs[:8]:
            chips.append((cfg.get("label") or "Unit",
                          " · ".join([x for x in (cfg.get("carpet"), cfg.get("price")) if x])))
        doc.chip_row(chips)

    # where it stands and how to reach it comes before the long lists,
    # so a two-page brochure breaks on details rather than on the basics
    if d.get("address") or d.get("locality"):
        doc.heading("Where it is", size=11)
        doc.text(d.get("address") or d.get("locality"), size=9.4, color=MUTED)

    if d.get("connectivity"):
        doc.heading("Nearby places and travel")
        doc.text(d["connectivity"], size=9.8, color=MUTED)
        doc.space(6)

    highs = [h.strip(" •✔️") for h in (d.get("highlights") or "").splitlines() if h.strip()]
    if highs:
        doc.heading("What makes it special")
        doc.bullets(highs[:12])
        doc.space(6)

    inters = [h.strip(" •🔹") for h in (d.get("interiors") or "").splitlines() if h.strip()]
    if inters:
        doc.heading("Inside the home")
        doc.bullets(inters[:12])
        doc.space(6)

    if d.get("notes"):
        doc.need(34)
        doc.rule()
        doc.text(d["notes"], size=9.4, color=INK)

    doc.finish(opening=True)
    c.save()
    return buf.getvalue()

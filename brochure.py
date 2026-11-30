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
COVER_TOP = 24              # white air above the cover band, so it never
                            # sits flush against the paper's top edge
COVER_H = 300               # cover photo box: the whole picture, only smaller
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


def fit_size(img, w, h):
    """Full picture inside the box: never cropped, never stretched."""
    iw, ih = img.getSize()
    scale = min(w / float(iw or 1), h / float(ih or 1))
    return iw * scale, ih * scale


def _shorten(canv, text, font, size, maxw):
    """Clip a label that would run past its pill, instead of touching the edge."""
    text = text or ""
    if canv.stringWidth(text, font, size) <= maxw:
        return text
    while text and canv.stringWidth(text + "…", font, size) > maxw:
        text = text[:-1]
    return (text + "…") if text else ""


def footer_height(brand):
    """The band grows with the number of contact lines, so nothing is cut off."""
    lines = 0
    if brand.get("phone") or brand.get("whatsapp"):
        lines += 1
    if brand.get("email"):
        lines += 1
    if brand.get("address"):
        lines += 2                    # worst case, the address wraps to two lines
    return max(62, 46 + 10.5 * max(0, lines - 1))


class Brochure:
    """Cursor-driven page writer: everything flows down, new page when full."""

    def __init__(self, buf, brand, url, title):
        self.c = _canvas.Canvas(buf, pagesize=A4)
        self.c.setTitle(_txt(f"{title} — {brand.get('agency', '')}").strip(" —"))
        self.c.setAuthor(_txt(brand.get("agency") or "Mane Developers"))
        self.c.setSubject(_txt(brand.get("tagline") or "Property brochure"))
        self.brand, self.url = brand, url
        self.foot = footer_height(brand)
        self.y = PAGE_H - M
        self.pages = 0

    # ------------------------------------------------------------- basics --
    def space(self, n):
        self.y -= n

    def need(self, n):
        """Start a fresh page if fewer than n points are left above the footer."""
        if self.y - n < self.foot + 18:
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

    def heading(self, s, size=12, gap_top=13, gap_bottom=9, keep=26):
        """A heading always starts a little clear of what came before it."""
        self.need(size + gap_top + gap_bottom + keep)
        if self.y < PAGE_H - M - 1:      # no extra air right under the top margin
            self.space(gap_top)
        # the short navy bar sits beside the capitals, not under the baseline
        self.c.setFillColor(NAVY)
        self.c.rect(M, self.y - 1.5, 3, size + 1.5, stroke=0, fill=1)
        self.c.setFont(BOLD, size)
        self.c.setFillColor(NAVY)
        self.c.drawString(M + 10, self.y, _txt(s))
        self.y -= size + gap_bottom

    def bullets(self, items, size=9.6, color=INK, heading=None):
        """Bullets, with their heading kept on the same page as the first ones."""
        width = PAGE_W - 2 * M - 12
        tall = sum(len(_wrap(self.c, _txt(it), REG, size, width)) * (size + 3) + 1
                   for it in items)
        # a short list stays together — one lonely bullet on the next page reads as a mistake
        if len(items) <= 8:
            self.need(tall + 6 + (size + 40 if heading else 0))
        if heading:
            self.heading(heading)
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
        room = PAGE_W - 2 * M
        x, y0 = M, self.y
        for label, sub in chips:
            label, sub = _txt(label), _txt(sub)
            w = max(self.c.stringWidth(label, BOLD, size),
                    self.c.stringWidth(sub, REG, size - 0.4)) + 26
            w = min(w, room)
            if x + w > PAGE_W - M:
                x = M
                y0 -= 40
            self.need(48)
            self.c.setFillColor(TINT)
            self.c.roundRect(x, y0 - 34, w, 34, 7, stroke=0, fill=1)
            self.c.setFillColor(NAVY)
            self.c.setFont(BOLD, size)
            self.c.drawString(x + 11, y0 - 15, _shorten(self.c, label, BOLD, size, w - 22))
            self.c.setFillColor(MUTED)
            self.c.setFont(REG, size - 0.4)
            self.c.drawString(x + 11, y0 - 26,
                              _shorten(self.c, sub, REG, size - 0.4, w - 22))
            x += w + 9
        self.y = y0 - 54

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
        top = self.foot
        c.setFillColor(NAVY)
        c.rect(0, 0, PAGE_W, top, stroke=0, fill=1)
        c.setFillColor(GOLD)
        c.rect(0, top - 2.5, PAGE_W, 2.5, stroke=0, fill=1)
        left = []
        if b.get("phone") and b.get("whatsapp"):
            left.append("Call " + b["phone"] + "  ·  WhatsApp " + b["whatsapp"])
        elif b.get("phone"):
            left.append("Call " + b["phone"])
        elif b.get("whatsapp"):
            left.append("WhatsApp " + b["whatsapp"])
        if b.get("email"):
            left.append(b["email"])
        c.setFont(BOLD, 10)
        c.setFillColor("#ffffff")
        c.drawString(M, top - 21, _txt(b.get("agency") or "Mane Developers"))
        c.setFont(REG, 8.4)
        c.setFillColor("#c9dbe9")
        y = top - 34
        for ln in left:
            c.drawString(M, y, _txt(ln))
            y -= 10.5
        if b.get("address"):
            for ln in _wrap(c, _txt(b["address"]), REG, 8.4, PAGE_W / 2 - M)[:2]:
                c.drawString(M, y, ln)
                y -= 10.5
        if opening and self.url:
            c.setFillColor("#ffffff")
            c.roundRect(PAGE_W - M - 46, 12, 46, 46, 4, stroke=0, fill=1)
            draw_qr(c, self.url, PAGE_W - M - 44, 14, 42)
            c.setFont(REG, 7.2)
            c.setFillColor("#c9dbe9")
            c.drawRightString(PAGE_W - M - 52, top - 21, "Scan for photos & latest price")
        c.setFillColor("#8fb0cb")
        c.setFont(REG, 7.2)
        c.drawRightString(PAGE_W - M, 6, "Prices and availability change — please confirm before you decide.")


def build(d, brand, url):
    """listing dict (as the templates see it) + brand + public link → PDF bytes."""
    buf = io.BytesIO()
    doc = Brochure(buf, brand, url, d.get("name") or "Property")
    c = doc.c

    # ---- cover: the whole photo, then the name on its own navy band --------
    photos = [m for m in (d.get("media_list") or [])
              if m.get("kind") == "photo" and m.get("path")]
    cover = _photo(photos[0]["path"]) if photos else None
    photo_w, photo_h = fit_size(cover, PAGE_W, COVER_H) if cover else (0, 0)
    # a tall photo would leave two empty wings, so the name moves beside it
    beside = bool(cover) and photo_w < (PAGE_W - 2 * M) * 0.62

    title_x, title_w = M, PAGE_W - 2 * M
    if beside:
        title_x = M + photo_w + 26
        title_w = PAGE_W - M - title_x

    title = []
    for txt, font, size, col in (
            (d.get("name") or "New project", BOLD, 21, "#ffffff"),
            (" · ".join([x for x in (d.get("property_type"), d.get("locality"),
                                    d.get("city")) if x]), REG, 10.5, "#c9dbe9"),
            (("By " + d["developer"]) if d.get("developer") else "", REG, 9, "#9dbdd6")):
        txt = (txt or "").strip()
        if txt:
            title.append((_wrap(c, _txt(txt), font, size, title_w)[:2], font, size, col))

    used = sum(len(ls) * (s + 5) for ls, _, s, _ in title)
    text_h = used + 34          # air above the name and under the last line
    if not cover:
        band_h, band_top = text_h, PAGE_H - M - text_h
    elif beside:
        band_h = max(photo_h, text_h)
        band_top = PAGE_H - COVER_TOP - band_h
    else:
        band_h = photo_h + text_h
        band_top = PAGE_H - COVER_TOP - band_h
    doc.need(band_h + 30)

    c.setFillColor(NIGHT)
    c.rect(0, band_top, PAGE_W, band_h, stroke=0, fill=1)
    if cover and beside:
        c.drawImage(cover, M, band_top + (band_h - photo_h) / 2.0,
                    photo_w, photo_h, mask="auto")
        line_y = band_top + (band_h + used) / 2.0 - title[0][2] + 2 if title else band_top
    elif cover:
        c.drawImage(cover, (PAGE_W - photo_w) / 2.0, band_top + text_h,
                    photo_w, photo_h, mask="auto")
        line_y = band_top + text_h - 22
    else:
        line_y = PAGE_H - M - 22

    for wrapped, font, size, col in title:
        c.setFont(font, size)
        c.setFillColor(col)
        for ln in wrapped:
            c.drawString(title_x, line_y, ln)
            line_y -= size + 5
    doc.y = band_top - 22

    # ---- extra photos as a strip ------------------------------------------
    strip = [_photo(m["path"]) for m in photos[1:4]]
    strip = [s for s in strip if s]
    if strip:
        doc.need(104)
        gap, h = 8, 84
        shapes = [im.getSize()[0] / float(im.getSize()[1] or 1) for im in strip]
        room = PAGE_W - 2 * M - gap * (len(shapes) - 1)
        while h > 30 and sum(h * a for a in shapes) > room:
            h -= 2                     # keep every photo whole, just smaller
        x = M + max(0.0, (room - sum(h * a for a in shapes)) / 2.0)
        for im, a in zip(strip, shapes):
            w = h * a
            c.drawImage(im, x, doc.y - h, w, h, mask="auto")
            x += w + gap
        doc.space(h + 16)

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
        doc.heading("Sizes and prices", keep=56)
        chips = []
        for cfg in configs[:8]:
            chips.append((cfg.get("label") or "Unit",
                          " · ".join([x for x in (cfg.get("carpet"), cfg.get("price")) if x])))
        doc.chip_row(chips)

    # where it stands and how to reach it comes before the long lists,
    # so a two-page brochure breaks on details rather than on the basics
    if d.get("address") or d.get("locality"):
        doc.heading("Where it is")
        doc.text(d.get("address") or d.get("locality"), size=9.4, color=MUTED)

    if d.get("connectivity"):
        doc.heading("Nearby places and travel")
        doc.text(d["connectivity"], size=9.8, color=MUTED)

    highs = [h.strip(" •✔️") for h in (d.get("highlights") or "").splitlines() if h.strip()]
    if highs:
        doc.bullets(highs[:12], heading="What makes it special")

    inters = [h.strip(" •🔹") for h in (d.get("interiors") or "").splitlines() if h.strip()]
    if inters:
        doc.bullets(inters[:12], heading="Inside the home")

    if d.get("notes"):
        doc.need(34)
        doc.rule()
        doc.text(d["notes"], size=9.4, color=INK)

    doc.finish(opening=True)
    c.save()
    return buf.getvalue()

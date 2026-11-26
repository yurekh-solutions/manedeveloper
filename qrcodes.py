# -*- coding: utf-8 -*-
"""QR codes for listing share links — made locally, no external service.

Three shapes of the same code:
  qr_svg()   crisp SVG for the screen and for printing on a hoarding
  qr_png()   PNG bytes when a raster file is wanted (needs Pillow)
  draw_qr()  draws straight onto a reportlab canvas (vector, no Pillow)

Only the qrcode package is needed to get the black/white grid; every output
is built from that grid, so nothing here depends on an image library.
"""
import io

import qrcode

BRAND = "#013052"


def grid(text, border=2, error="M"):
    """Return (rows, pixel_module_count) — the QR as a boolean matrix."""
    err = getattr(qrcode.constants, "ERROR_CORRECT_" + error)
    qr = qrcode.QRCode(box_size=1, border=border, error_correction=err)
    qr.add_data(text)
    qr.make(fit=True)
    return [list(row) for row in qr.get_matrix()]


def qr_svg(text, size=220, dark=BRAND, light="#ffffff"):
    """SVG markup for a QR code. Scales to any size without going blurry."""
    rows = grid(text)
    n = len(rows)
    unit = size / float(n)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 {size} {size}" role="img" aria-label="QR code">',
        f'<rect width="{size}" height="{size}" fill="{light}"/>',
    ]
    # one rect per horizontal run of dark modules keeps the file small
    for y, row in enumerate(rows):
        x = 0
        while x < n:
            if not row[x]:
                x += 1
                continue
            run = x
            while run < n and row[run]:
                run += 1
            parts.append(
                f'<rect x="{x * unit:.3f}" y="{y * unit:.3f}" '
                f'width="{(run - x) * unit:.3f}" height="{unit:.3f}" fill="{dark}"/>'
            )
            x = run
    parts.append("</svg>")
    return "".join(parts)


def qr_png(text, scale=10, dark=BRAND, light="#ffffff"):
    """PNG bytes, or None when Pillow is not installed."""
    try:
        import qrcode.image.pil  # noqa: F401  (needs Pillow)
    except Exception:
        return None
    err = qrcode.constants.ERROR_CORRECT_M
    qr = qrcode.QRCode(box_size=scale, border=2, error_correction=err)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color=dark, back_color=light)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def draw_qr(canv, text, x, y, size, dark=BRAND):
    """Paint a vector QR onto a reportlab canvas at (x, y) growing `size` points."""
    rows = grid(text)
    n = len(rows)
    unit = size / float(n)
    canv.setFillColor(dark)
    for ry, row in enumerate(rows):
        cx = 0
        while cx < n:
            if not row[cx]:
                cx += 1
                continue
            run = cx
            while run < n and row[run]:
                run += 1
            # reportlab counts y upwards, so flip the row
            canv.rect(x + cx * unit, y + size - (ry + 1) * unit,
                      unit * (run - cx), unit, stroke=0, fill=1)
            cx = run

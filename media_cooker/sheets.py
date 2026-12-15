"""Contact sheets: one labelled grid image per review, so the director judges by eye on a single picture."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .compat import fonts

FONTS = fonts()


def _font(size):
    for font in FONTS:
        try:
            return ImageFont.truetype(font, size)
        except OSError:
            continue
    return ImageFont.load_default()


def grid(rows, out, title="", cell_w=640, max_cols=None):
    """rows: [(row label, [(image path, caption), ...]), ...]. Each row is one unit; cells keep their aspect.
    max_cols wraps long rows into multiple visual rows so sheets stay readable instead of wide postage stamps."""
    pad, head, cap = 12, 44 if title else 0, 26
    f_title, f_row, f_cap = _font(26), _font(20), _font(16)
    wrapped = []
    for label, cells in rows:
        if max_cols and len(cells) > max_cols:
            for i in range(0, len(cells), max_cols):
                wrapped.append((label if i == 0 else "", cells[i:i + max_cols]))
        else:
            wrapped.append((label, cells))
    loaded = [(label, [(Image.open(p).convert("RGB"), c) for p, c in cells]) for label, cells in wrapped]
    cell_h = max(round(cell_w * im.height / im.width) for _, cells in loaded for im, _ in cells)
    cols = max(len(cells) for _, cells in loaded)
    row_h = 30 + cell_h + cap
    W = pad + cols * (cell_w + pad)
    H = head + pad + len(loaded) * (row_h + pad)
    sheet = Image.new("RGB", (W, H), (24, 24, 24))
    d = ImageDraw.Draw(sheet)
    if title:
        d.text((pad, 10), title, font=f_title, fill=(235, 235, 235))
    y = head + pad
    for label, cells in loaded:
        if label:
            d.text((pad, y + 4), label, font=f_row, fill=(250, 210, 120))
        x = pad
        for im, c in cells:
            sheet.paste(im.resize((cell_w, round(cell_w * im.height / im.width)), Image.LANCZOS), (x, y + 30))
            d.text((x, y + 30 + cell_h + 4), c, font=f_cap, fill=(200, 200, 200))
            x += cell_w + pad
        y += row_h + pad
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return out

"""Media Cooker brand suite — black & white across white, black, and transparent backgrounds.

Built directly from the user's reworked paths in media_cooker_sketch.svg (with the radiating
concentric-ripple 4th burner) and the em-dash tagline treatment.
Run: python3 brand/make_media_cooker_logo.py
"""
import subprocess
from pathlib import Path

OUT = Path(__file__).resolve().parent
BLACK = "#000000"
WHITE = "#ffffff"


def stove_icon_inner(fg=BLACK):
    """Exact 4-burner stovetop paths from media_cooker_sketch.svg (3 solid burners + radiating 4th burner)."""
    return f'''    <rect x="10" y="10" width="220" height="220" rx="42" ry="42"
          fill="none" stroke="{fg}" stroke-width="20" stroke-linejoin="round"/>
    <circle cx="76" cy="76" r="24" fill="{fg}"/>
    <circle cx="164" cy="76" r="24" fill="{fg}"/>
    <circle cx="76" cy="164" r="24" fill="{fg}"/>
    <!-- Radiating concentric 4th burner from media_cooker_sketch.svg -->
    <circle cx="164" cy="164" r="8.8738" fill="{fg}"/>
    <circle cx="164" cy="164" r="21.0" fill="none" stroke="{fg}" stroke-width="2.034"/>
    <circle cx="164" cy="164" r="24.2347" fill="none" stroke="{fg}" stroke-width="1.2946"/>
    <circle cx="164" cy="164" r="27.3119" fill="none" stroke="{fg}" stroke-width="0.6051"/>
    <circle cx="164" cy="164" r="30.389" fill="none" stroke="{fg}" stroke-width="0.3559"/>
    <circle cx="164" cy="164" r="33.4982" fill="none" stroke="{fg}" stroke-width="0.2542"/>
    <circle cx="164" cy="164" r="37.4628" fill="none" stroke="{fg}" stroke-width="0.1525"/>
    <circle cx="164" cy="164" r="43.0759" fill="none" stroke="{fg}" stroke-width="0.1017"/>'''


def core_mark(fg=BLACK, ox=28, oy=38):
    """Exact user-reworked icon + Media + COOKER paths normalized cleanly."""
    tx = ox - 2130.3137
    ty = oy - 7.6084539
    return f'''<g id="media-cooker-mark" transform="translate({tx:.4f},{ty:.4f})">
  <g id="stove-icon" transform="matrix(0.9833,0,0,0.9833,2130.3137,7.6084539)">
{stove_icon_inner(fg=fg)}
  </g>
  <g id="word-cooker" transform="matrix(0.73529412,0,0,0.73529412,2402.3137,125.60845)">
    <path fill="{fg}" fill-rule="evenodd"
          d="M 0,16.32 H 56 v 26 H 10 c -4,0 -6,2 -6,6 v 54 c 0,4 2,6 6,6 H 56 v 26 H 0 C -14,134.32 -22,126.32 -22,112.32 v -74 c 0,-14 8,-22 22,-22 z"/>
    <path fill="{fg}" fill-rule="evenodd"
          d="M 94,16.32 H 142 c 14,0 22,8 22,22 v 74 c 0,14 -8,22 -22,22 H 94 c -14,0 -22,-8 -22,-22 v -74 c 0,-14 8,-22 22,-22 z M 102,42.32 c -3,0 -4,2 -4,5 v 56 c 0,3 1,5 4,5 h 32 c 3,0 4,-2 4,-5 v -56 c 0,-3 -1,-5 -4,-5 z"/>
    <path fill="{fg}" fill-rule="evenodd"
          d="m 202,16.32 h 48 c 14,0 22,8 22,22 v 74 c 0,14 -8,22 -22,22 h -48 c -14,0 -22,-8 -22,-22 v -74 c 0,-14 8,-22 22,-22 z m 8,26 c -3,0 -4,2 -4,5 v 56 c 0,3 1,5 4,5 h 32 c 3,0 4,-2 4,-5 v -56 c 0,-3 -1,-5 -4,-5 z"/>
    <path fill="{fg}"
          d="m 290,16.32 h 27 v 48 l 39,-48 h 31 l -46,56 49,62 h -33 l -36,-48 -4,5 v 43 h -27 z"/>
    <path fill="{fg}"
          d="m 404,16.32 h 78 v 25 h -51 v 21 h 43 v 25 h -43 v 22 h 53 v 25 h -80 z"/>
    <path fill="{fg}" fill-rule="evenodd"
          d="m 500,16.32 h 62 c 18,0 28,10 28,28 v 16 c 0,15 -8,25 -22,28 l 6.82585,15.16284 15.05542,30.83716 h -32.94686 l -16.93442,-44 h -13 v 44 h -27 z m 27,24 v 26 h 29 c 5,0 7,-3 7,-8 v -10 c 0,-5 -2,-8 -7,-8 z"/>
  </g>
  <g id="word-media">
    <path d="m 2382.9561,135.22474 c 14.4,-30.24 44.1221,-90.82892 57.0821,-103.78892 2.88,20.16 9.2305,31.914749 10.6705,49.194749 14.4,-23.04 33.9695,-39.114749 48.3695,-50.634749 -5.76,28.8 -11.2368,50.658954 -11.2368,72.25895"
          fill="none" stroke="{fg}" stroke-width="10.8" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="m 2506.2782,86.15582 c 17.28,-2.88 36,-12.96 38.88,-23.04 2.16,-8.64 -10.08,-11.52 -20.16,-5.76 -12.96,7.2 -17.28,25.92 -12.96,38.88 4.32,11.52 21.6,14.4 38.88,4.32"
          fill="none" stroke="{fg}" stroke-width="10.8" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="m 2595.5582,61.67582 c -10.08,-7.2 -25.92,-1.44 -31.68,12.96 -5.76,14.4 -1.44,30.24 10.08,33.12 10.08,2.88 20.16,-7.2 25.92,-21.6 m 12.96,-56.16 c -7.2,27.36 -14.4,56.16 -14.4,73.44 0,5.76 7.2,5.76 14.4,0"
          fill="none" stroke="{fg}" stroke-width="10.8" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="m 2636.7398,67.460024 c -7.2121,15.55079 -8.3569,25.317375 -5.1816,37.415796 0.72,4.32 7.2,4.32 12.96,-1.44"
          fill="none" stroke="{fg}" stroke-width="10.8" stroke-linecap="round" stroke-linejoin="round"/>
    <ellipse fill="{fg}" ry="15.136869" rx="11.166615" cy="-1007.2562" cx="2445.5098"
             transform="rotate(23.253986)"/>
    <path d="m 2696.3582,64.55582 c -10.08,-8.64 -27.36,-4.32 -34.56,10.08 -7.2,14.4 -2.88,30.24 10.08,33.12 11.52,2.88 21.6,-7.2 27.36,-23.04 m 2.88,-21.6 c -2.88,17.28 -4.32,31.68 -1.44,41.76 2.16,4.32 10.08,4.32 17.28,-1.44"
          fill="none" stroke="{fg}" stroke-width="10.8" stroke-linecap="round" stroke-linejoin="round"/>
  </g>
</g>'''


def lockup_svg(fg=BLACK, bg=None, tagline=False):
    W = 768
    H = 320 if tagline else 292
    oy = 38 if tagline else 28
    bg_rect = f'  <rect width="{W}" height="{H}" fill="{bg}"/>\n' if bg else ""
    tag = ""
    if tagline:
        tag = (
            f'  <path d="M 290.3287,281.9781 H 331.7378" fill="none" stroke="{fg}" '
            f'stroke-width="3" stroke-linecap="square" stroke-linejoin="round"/>\n'
            f'  <text x="338.1402" y="288.8628" fill="{fg}" '
            f'font-family="DejaVu Sans, Noto Sans, sans-serif" font-size="18.5" '
            f'font-weight="600" letter-spacing="4.6">THE GENERATIVE MEDIA KIT</text>\n'
        )
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="{W}" height="{H}" viewBox="0 0 {W} {H}">
{bg_rect}  {core_mark(fg=fg, ox=28, oy=oy)}
{tag}</svg>
'''


def standalone_icon_svg(fg=BLACK, bg=None):
    W = H = 320 if bg else 260
    pad = 40 if bg else 10
    bg_rect = f'  <rect width="{W}" height="{H}" fill="{bg}"/>\n' if bg else ""
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg"
     xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
     width="{W}" height="{H}" viewBox="0 0 {W} {H}">
{bg_rect}  <g id="stove-icon" transform="translate({pad},{pad})">
{stove_icon_inner(fg=fg)}
  </g>
</svg>
'''


def export_png(svg_path: Path, png_path: Path, width: int):
    subprocess.run(
        ["inkscape", str(svg_path), f"--export-filename={png_path}", f"--export-width={width}"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main():
    svg_dir = OUT / "svg"
    png_dir = OUT / "png"
    svg_dir.mkdir(exist_ok=True)
    png_dir.mkdir(exist_ok=True)

    variants = {
        "media_cooker_on_white": (lockup_svg(fg=BLACK, bg=WHITE, tagline=False), 1200),
        "media_cooker_on_white_tagline": (lockup_svg(fg=BLACK, bg=WHITE, tagline=True), 1200),
        "media_cooker_icon_on_white": (standalone_icon_svg(fg=BLACK, bg=WHITE), 512),
        "media_cooker_on_black": (lockup_svg(fg=WHITE, bg=BLACK, tagline=False), 1200),
        "media_cooker_on_black_tagline": (lockup_svg(fg=WHITE, bg=BLACK, tagline=True), 1200),
        "media_cooker_icon_on_black": (standalone_icon_svg(fg=WHITE, bg=BLACK), 512),
        "media_cooker_black_transparent": (lockup_svg(fg=BLACK, bg=None, tagline=False), 1200),
        "media_cooker_black_transparent_tagline": (lockup_svg(fg=BLACK, bg=None, tagline=True), 1200),
        "media_cooker_icon_black_transparent": (standalone_icon_svg(fg=BLACK, bg=None), 512),
        "media_cooker_white_transparent": (lockup_svg(fg=WHITE, bg=None, tagline=False), 1200),
        "media_cooker_white_transparent_tagline": (lockup_svg(fg=WHITE, bg=None, tagline=True), 1200),
        "media_cooker_icon_white_transparent": (standalone_icon_svg(fg=WHITE, bg=None), 512),
    }

    for name, (src, w) in variants.items():
        sp = svg_dir / f"{name}.svg"
        pp = png_dir / f"{name}.png"
        sp.write_text(src)
        export_png(sp, pp, w)
        print(f"wrote {sp.name} -> {pp.name}")

    from PIL import Image, ImageDraw
    w_tag = Image.open(png_dir / "media_cooker_on_white_tagline.png").convert("RGB")
    b_tag = Image.open(png_dir / "media_cooker_on_black_tagline.png").convert("RGB")
    tr_b = Image.open(png_dir / "media_cooker_black_transparent.png").convert("RGBA")
    ic_w = Image.open(png_dir / "media_cooker_icon_on_white.png").convert("RGB").resize((240, 240), Image.LANCZOS)
    ic_b = Image.open(png_dir / "media_cooker_icon_on_black.png").convert("RGB").resize((240, 240), Image.LANCZOS)

    chk = Image.new("RGBA", tr_b.size, (240, 240, 240, 255))
    d = ImageDraw.Draw(chk)
    cs = 24
    for yy in range(0, tr_b.height, cs):
        for xx in range(0, tr_b.width, cs):
            if ((xx // cs) + (yy // cs)) % 2 == 1:
                d.rectangle((xx, yy, xx + cs - 1, yy + cs - 1), fill=(222, 222, 222, 255))
    chk.alpha_composite(tr_b)
    chk_rgb = chk.convert("RGB")

    gap = 24
    W = max(w_tag.width, b_tag.width, chk_rgb.width) + 2 * gap
    H = w_tag.height + b_tag.height + chk_rgb.height + 240 + gap * 5
    sheet = Image.new("RGB", (W, H), (205, 205, 205))
    y = gap
    for p in (w_tag, b_tag, chk_rgb):
        sheet.paste(p, ((W - p.width) // 2, y))
        y += p.height + gap
    ix0 = (W - (240 * 2 + gap)) // 2
    sheet.paste(ic_w, (ix0, y))
    sheet.paste(ic_b, (ix0 + 240 + gap, y))
    sheet.save(png_dir / "media_cooker_preview.png")
    print("wrote media_cooker_preview.png")


if __name__ == "__main__":
    main()

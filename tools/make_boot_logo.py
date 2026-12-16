"""
Draw the boot logo that the Pi shows while Linux starts (before the screen
app is ready), so the start-up looks the same from power-on to the main screen.

    python tools/make_boot_logo.py deploy/plymouth/hamish/logo.png
    python tools/make_boot_logo.py logo.png --text "HAMISH" --sub "the Highlander"

The image is white thin letters with a soft blue beam, on transparent
background (Plymouth puts it on black).
"""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Thin fonts to try, in order (first one found is used)
FONTS = [
    "/usr/share/fonts/opentype/inter/Inter-ExtraLight.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-ExtraLight.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def font(size: int) -> ImageFont.ImageFont:
    for path in FONTS:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def spaced(draw, xy, text, fnt, spacing, fill):
    """Draw text with extra space between letters (Pillow has no letter-spacing option)."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + spacing
    return x


def text_width(draw, text, fnt, spacing):
    return sum(draw.textlength(ch, font=fnt) for ch in text) + spacing * (len(text) - 1)


def make(text: str, sub: str, width=1200, height=360) -> Image.Image:
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))

    # The beam: a thin bright line with a blurred blue glow around it
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.rectangle([width * 0.05, height / 2 - 6, width * 0.95, height / 2 + 6], fill=(62, 139, 255, 110))
    glow = glow.filter(ImageFilter.GaussianBlur(10))
    img.alpha_composite(glow)
    d = ImageDraw.Draw(img)
    d.rectangle([width * 0.2, height / 2 - 1, width * 0.8, height / 2], fill=(255, 255, 255, 120))

    big, small = font(120), font(26)
    w = text_width(d, text, big, 36)
    spaced(d, ((width - w) / 2, height / 2 - 150), text, big, 36, (242, 243, 245, 255))
    w = text_width(d, sub.upper(), small, 16)
    spaced(d, ((width - w) / 2, height / 2 + 40), sub.upper(), small, 16, (139, 144, 153, 255))
    return img


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--text", default="HAMISH")
    ap.add_argument("--sub", default="the Highlander")
    args = ap.parse_args()
    make(args.text, args.sub).save(args.out)
    print("Wrote", args.out)

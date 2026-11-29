"""Builds icon.ico for build.ps1.

With a skin in ./skins the icon is that skin's logo badge. Without one (e.g. release builds,
which ship no third-party artwork) an original RetroAmp icon is drawn instead.
"""
import os
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import retroamp as r  # noqa: E402

SIZES = (256, 64, 48, 32, 24, 16)


def original_icon(size):
    """Retro gold equaliser bars on a dark bevelled tile, drawn 4x and scaled down."""
    k = 4
    S = size * k
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = S * 0.06
    d.rounded_rectangle([pad, pad, S - pad, S - pad], radius=S * 0.18,
                        fill=(44, 44, 70), outline=(120, 120, 150), width=max(1, int(S * 0.035)))
    heights = (0.45, 0.75, 0.95, 0.6, 0.8)
    n = len(heights)
    x0, x1 = S * 0.2, S * 0.8
    base, top = S * 0.78, S * 0.22
    gap = (x1 - x0) * 0.08
    bw = ((x1 - x0) - gap * (n - 1)) / n
    for i, h in enumerate(heights):
        x = x0 + i * (bw + gap)
        y = base - (base - top) * h
        d.rounded_rectangle([x, y, x + bw, base], radius=bw * 0.25,
                            fill=(236, 206, 122), outline=(150, 128, 70), width=max(1, int(S * 0.012)))
    d.line([S * 0.17, base + S * 0.05, S * 0.83, base + S * 0.05], fill=(90, 220, 90), width=max(1, int(S * 0.03)))
    return im.resize((size, size), Image.LANCZOS)


imgs = None
skins = r.list_skins()
if skins:
    skin = r.Skin(skins[0])
    imgs = [r.logo_image(skin, n) for n in SIZES]
    if imgs[0] is None:
        imgs = None
    else:
        print(f"icon.ico made from {os.path.basename(skins[0])}")
if imgs is None:
    imgs = [original_icon(n) for n in SIZES]
    print("icon.ico made from the built-in RetroAmp design (no skin found)")
imgs[0].save("icon.ico", sizes=[(n, n) for n in SIZES], append_images=imgs[1:])

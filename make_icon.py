"""Builds icon.ico from the logo badge of the first skin in ./skins (used by build.ps1)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import retroamp as r  # noqa: E402

skins = r.list_skins()
if not skins:
    print("No skins in ./skins - building without a custom icon.")
    sys.exit(0)

skin = r.Skin(skins[0])
sizes = (256, 64, 48, 32, 24, 16)
imgs = [r.logo_image(skin, n) for n in sizes]
if imgs[0] is None:
    print("Skin has no logo badge - building without a custom icon.")
    sys.exit(0)
imgs[0].save("icon.ico", sizes=[(n, n) for n in sizes], append_images=imgs[1:])
print(f"icon.ico made from {os.path.basename(skins[0])}")

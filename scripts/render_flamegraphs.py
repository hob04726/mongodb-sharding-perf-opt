#!/usr/bin/env python3
"""
Render interactive perf FlameGraph SVGs into crisp, high-resolution PNG screenshots
for embedding directly into the formal LaTeX PDF report.
"""

import os
import re
import subprocess
from PIL import Image

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES_DIR = os.path.join(BASE_DIR, "results")
FIG_DIR = os.path.join(RES_DIR, "figures")
os.makedirs(FIG_DIR, exist_ok=True)

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def render_svg(svg_name: str, out_name: str, crop_bottom_px: int = 860):
    svg_path = os.path.join(RES_DIR, svg_name)
    with open(svg_path, "r", encoding="utf-8", errors="ignore") as f:
        head = f.read(3000)

    mw = re.search(r'width="(\d+)"', head)
    mh = re.search(r'height="(\d+)"', head)
    w = int(mw.group(1)) if mw else 1400
    h = int(mh.group(1)) if mh else 1000
    print(f"[Render] {svg_name}: native SVG size = {w} x {h}")

    # Render full SVG height (with scale=1.5 for crisp text) directly via Chrome headless
    scale = 1.5
    raw_png = os.path.join(FIG_DIR, f"_raw_{out_name}")
    out_png = os.path.join(FIG_DIR, out_name)

    # For very tall flamegraphs (> 1000px), build a clean HTML wrapper that places the
    # SVG directly, or render full height and then cleanly stitch the title bar + bottom
    # active layers (where 99% of the wide flat-top stacks sit, avoiding tall empty needle space).
    url = "file:///" + svg_path.replace("\\", "/")
    cmd = [
        CHROME,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        f"--window-size={w},{h}",
        f"--force-device-scale-factor={scale}",
        f"--screenshot={raw_png}",
        url,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    im = Image.open(raw_png).convert("RGB")
    iw, ih = im.size
    print(f"  Captured full raster: {iw} x {ih}")

    # If the image is excessively tall due to a few narrow 60-deep needles at the top,
    # stitch the top title banner (first 52*scale px) with the bottom main mountain (crop_bottom_px*scale px)
    max_display_h = int(crop_bottom_px * scale)
    title_h = int(56 * scale)
    if ih > max_display_h + title_h + 60:
        top_banner = im.crop((0, 0, iw, title_h))
        bottom_body = im.crop((0, ih - max_display_h, iw, ih))
        combined = Image.new("RGB", (iw, title_h + max_display_h), (255, 255, 255))
        combined.paste(top_banner, (0, 0))
        combined.paste(bottom_body, (0, title_h))
        combined.save(out_png, quality=95)
        print(f"  Saved compact high-DPI FlameGraph: {combined.size} -> {out_png}")
    else:
        im.save(out_png, quality=95)
        print(f"  Saved full high-DPI FlameGraph: {im.size} -> {out_png}")

    os.remove(raw_png)


if __name__ == "__main__":
    render_svg("flame_baseline_active.svg", "fig_flame_before.png", crop_bottom_px=680)
    render_svg("flame_opt_batch_active.svg", "fig_flame_after.png", crop_bottom_px=680)
    print("DONE RENDERING FLAMEGRAPHS!")

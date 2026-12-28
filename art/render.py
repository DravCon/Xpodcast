"""Renders the show covers: python art/render.py  (needs playwright + Chrome, and the DM Sans and Anton fonts)."""
import pathlib
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).parent
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    page = b.new_page(viewport={"width": 1000, "height": 1000}, device_scale_factor=3)
    for name in ("kotwals", "breaking"):
        page.goto((HERE / f"{name}.html").as_uri())
        page.evaluate("document.fonts.ready")
        page.screenshot(path=str(HERE / f"{name}-cover.png"))
    b.close()

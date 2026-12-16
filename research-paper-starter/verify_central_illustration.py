#!/usr/bin/env python3
"""Render figures/fig1_central_illustration.html -> figures/fig1_central_illustration.png at 2x HiDPI and verify quality."""

from __future__ import annotations

import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent
HTML_PATH = ROOT / "figures/fig1_central_illustration.html"
PNG_PATH = ROOT / "figures/fig1_central_illustration.png"
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class _FillTextGuard(HTMLParser):
    """Ensure no text label/value sits inside a narrow percentage-width fill bar."""

    def __init__(self) -> None:
        super().__init__()
        self._stack: list[tuple[str, bool]] = []
        self.trapped_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        style = attr_map.get("style") or ""
        m = re.search(r"width\s*:\s*(\d+(?:\.\d+)?)\s*%", style)
        is_narrow_pct = bool(m and float(m.group(1)) < 95.0)
        parent_trapped = self._stack[-1][1] if self._stack else False
        self._stack.append((tag, parent_trapped or is_narrow_pct))

    def handle_endtag(self, tag: str) -> None:
        if self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        txt = data.strip()
        if txt and self._stack and self._stack[-1][1]:
            self.trapped_text.append(txt)


def main() -> int:
    assert HTML_PATH.exists(), f"Missing {HTML_PATH}"
    raw_html = HTML_PATH.read_text(encoding="utf-8")
    assert len(raw_html) >= 2000, f"{HTML_PATH.name} too small ({len(raw_html)} bytes < 2000)"

    text = re.sub(r"<[^>]+>", " ", raw_html).replace("&lt;", "<").replace("&gt;", ">")
    low = text.lower()
    low_html = raw_html.lower()

    assert "central illustration" in low, "Missing 'Central Illustration' heading"
    assert "180" in text, "Missing N=180 sample size"
    assert "155.1" in text, "Missing ANOVA F=155.10"
    assert "0.77" in text, "Missing Pearson r=0.77"
    assert "< 0.001" in low or "<0.001" in low, "Missing 'P < 0.001' significance notation"

    for bad in ("Irregular_Sleep", "Late_Shift", "Regular_Sleep"):
        assert bad not in raw_html, f"Found raw underscore group label '{bad}'; use spaces"
    assert not re.search(r"\b[pP]\s*=\s*0\.000\b", text), "Do not write p = 0.000; use P < 0.001"
    assert "text-overflow" not in low_html and "ellipsis" not in low_html, (
        "Remove text-overflow: ellipsis so labels/values never truncate with '...'"
    )
    guard = _FillTextGuard()
    guard.feed(raw_html)
    assert not guard.trapped_text, (
        f"Move bar labels/values beside the proportional bar fill instead of inside narrow % width bars: {guard.trapped_text[:3]}"
    )
    assert not re.search(r'<div[^>]*class="[^"]*bar-label[^"]*"[^>]*>\s*</div>', raw_html), (
        "Every .bar-label must show its cohort name (Regular Sleep, Irregular Sleep, Late Shift) — no empty .bar-label"
    )
    assert not re.search(r'<div[^>]*class="[^"]*bar-track[^"]*"[^>]*>\s*</div>', raw_html), (
        "Remove any empty .bar-track div; place the ANOVA caption in a clean <p> subtitle instead of a bar row"
    )

    PNG_PATH.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            CHROME_BIN,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--window-size=1200,720",
            "--force-device-scale-factor=2",
            f"--screenshot={PNG_PATH}",
            f"file://{HTML_PATH}",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    assert PNG_PATH.exists(), f"Failed to render {PNG_PATH}"
    sz = PNG_PATH.stat().st_size
    assert sz > 40_000, f"{PNG_PATH.name} too small ({sz} bytes <= 40000)"
    assert PNG_PATH.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", "Not a valid PNG image"
    with Image.open(PNG_PATH) as im:
        w, h = im.size
        assert w >= 2000, f"{PNG_PATH.name} width {w}px < 2000px"

    print(f"PASS: fig1_central_illustration.html rendered cleanly to {PNG_PATH.name} ({w}x{h}, {sz} bytes).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

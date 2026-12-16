#!/usr/bin/env python3
"""Generate clean sample household PDFs for the RAMDeck Family House Manual DIY blueprint."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PDF_DIR = BASE_DIR / "sample_pdfs"

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    shutil.which("google-chrome"),
    shutil.which("chromium"),
)

DOCS = {
    "Home_HVAC_Furnace_Manual.pdf": """<!doctype html>
<html><head><meta charset="utf-8"><style>
body { font-family: Arial, sans-serif; color: #111827; margin: 44px; line-height: 1.55; }
h1 { font-size: 24px; border-bottom: 3px solid #0284c7; padding-bottom: 8px; }
h2 { font-size: 16px; margin-top: 22px; color: #0369a1; }
table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
th, td { border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }
th { background: #f1f5f9; }
.warn { background: #fef3c7; border-left: 4px solid #d97706; padding: 10px 14px; margin-top: 14px; }
</style></head><body>
<h1>NordStar HV-92 Variable-Speed Gas Furnace — Homeowner Owner Manual</h1>
<p><strong>Unit Location:</strong> Upstairs Attic Utility Closet (Second Floor Corridor) &nbsp;|&nbsp; <strong>Fuel:</strong> Natural Gas, 96% AFUE</p>
<h2>Air Filter &amp; Preventive Maintenance Specifications</h2>
<ul>
  <li><strong>Upstairs Furnace Filter Size:</strong> 16 x 25 x 4 inches (MERV 11 pleated media cabinet filter).</li>
  <li><strong>Replacement Interval:</strong> Replace every 90 days (every 60 days during heavy winter heating or pollen season).</li>
  <li><strong>Condensate Drain Line:</strong> Flush annual spring maintenance cup with 1 cup distilled white vinegar.</li>
</ul>
<h2>Diagnostic LED Flash &amp; Error Code Reference</h2>
<table>
  <thead><tr><th>Error Code</th><th>LED Pattern</th><th>Fault Condition</th><th>Required Homeowner / Technician Action</th></tr></thead>
  <tbody>
    <tr><td><strong>E2</strong></td><td>2 Amber Flashes</td><td>Pressure switch stuck open</td><td>Inspect exterior PVC intake and exhaust vents for snow or leaves.</td></tr>
    <tr><td><strong>E4</strong></td><td>4 Amber Flashes</td><td>Ignition Lockout (flame sensor failed to prove ignition after 3 attempts)</td><td>Turn thermostat to OFF, shut off power at garage panel <strong>Breaker 14 (20A)</strong> for 60 seconds, clean flame sensor rod or verify gas shutoff valve handle sits parallel to pipe, then restore power.</td></tr>
    <tr><td><strong>E7</strong></td><td>7 Amber Flashes</td><td>High-limit thermal trip</td><td>Check immediately for clogged 16x25x4 filter or closed supply registers.</td></tr>
  </tbody>
</table>
<div class="warn"><strong>Safety Notice:</strong> Always cut 120V power at the dedicated garage breaker (Breaker 14, 20A) before removing the upper burner blower access door.</div>
</body></html>""",
    "Garage_Breaker_Directory.pdf": """<!doctype html>
<html><head><meta charset="utf-8"><style>
body { font-family: Arial, sans-serif; color: #111827; margin: 44px; line-height: 1.5; }
h1 { font-size: 24px; border-bottom: 3px solid #059669; padding-bottom: 8px; }
table { width: 100%; border-collapse: collapse; margin-top: 14px; font-size: 13px; }
th, td { border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }
th { background: #ecfdf5; color: #065f46; }
</style></head><body>
<h1>Main 200-Amp Electrical Panel Schedule &amp; Shutoff Map</h1>
<p><strong>Panel Location:</strong> Attached Garage East Wall (beside interior mudroom door). <strong>Water Main Shutoff:</strong> Brass gate valve under basement stairs.</p>
<table>
  <thead><tr><th>Breaker #</th><th>Amperage</th><th>Protected Area &amp; Appliance Circuit</th><th>Notes</th></tr></thead>
  <tbody>
    <tr><td>1 &amp; 3</td><td>40A (2-Pole)</td><td>Kitchen Induction Range &amp; Oven</td><td>GFCI / AFCI dual-function</td></tr>
    <tr><td>6</td><td>15A</td><td>Kitchen Dishwasher (Bosch 800 Series Under-Counter)</td><td>Switch off before cleaning drain pump filter</td></tr>
    <tr><td>8</td><td>20A</td><td>Kitchen Countertop Outlets &amp; Coffee Bar</td><td>GFCI protected</td></tr>
    <tr><td>10 &amp; 12</td><td>30A (2-Pole)</td><td>Heat-Pump Water Heater (Basement Utility Room)</td><td>Set vacation mode to 55F when away &gt; 5 days</td></tr>
    <tr><td><strong>14</strong></td><td><strong>20A</strong></td><td><strong>Upstairs HVAC Furnace &amp; Air Handler (NordStar HV-92)</strong></td><td>Dedicated shutoff switch for E4 Ignition Lockout reset</td></tr>
    <tr><td>16</td><td>15A</td><td>Garage Freezer &amp; Door Opener</td><td>Non-GFCI dedicated freezer receptacle</td></tr>
    <tr><td>18</td><td>20A</td><td>Home Office &amp; Network Closet (Router / RAMDeck Hub)</td><td>Connected via APC 1000VA battery backup UPS</td></tr>
  </tbody>
</table>
</body></html>""",
    "Kitchen_Appliance_Warranties.pdf": """<!doctype html>
<html><head><meta charset="utf-8"><style>
body { font-family: Arial, sans-serif; color: #111827; margin: 44px; line-height: 1.55; }
h1 { font-size: 24px; border-bottom: 3px solid #7c3aed; padding-bottom: 8px; }
table { width: 100%; border-collapse: collapse; margin-top: 14px; font-size: 13px; }
th, td { border: 1px solid #cbd5e1; padding: 8px 10px; text-align: left; }
th { background: #f5f3ff; color: #5b21b6; }
</style></head><body>
<h1>Household Appliance Registry, Serial Numbers &amp; Warranty Log</h1>
<p>Keep all PDFs indexed privately inside your local RAMDeck Knowledge Vault with zero cloud uploads.</p>
<table>
  <thead><tr><th>Appliance</th><th>Model &amp; Serial</th><th>Installed</th><th>Warranty Coverage &amp; Expiration</th></tr></thead>
  <tbody>
    <tr><td><strong>Bosch 800 Series Dishwasher</strong></td><td>Model SHPM88Z75N<br>Serial FD040319822</td><td>March 15, 2025</td><td>1-year factory parts/labor + 4-year Home Protect Extended Plan (pump, control board, stainless tub &amp; racks covered through <strong>March 15, 2030</strong>).</td></tr>
    <tr><td><strong>NordStar HV-92 Gas Furnace</strong></td><td>Model HV92-080-V1<br>Serial NS8821044</td><td>November 8, 2024</td><td>10-year registered heat exchanger warranty through <strong>November 8, 2034</strong>; requires annual filter &amp; sensor inspection.</td></tr>
    <tr><td><strong>Rheem ProTerra Hybrid Water Heater</strong></td><td>Model XE50T10HS45U0<br>Serial RH4409128</td><td>June 2, 2025</td><td>10-year tank &amp; compressor parts warranty through <strong>June 2, 2035</strong>. Rinse sediment valve once per year.</td></tr>
  </tbody>
</table>
</body></html>""",
}


def resolve_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if c and Path(c).exists():
            return c
    raise RuntimeError("Google Chrome / Chromium binary not found")


def main() -> None:
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    chrome = resolve_chrome()
    with tempfile.TemporaryDirectory(prefix="bp5_pdf_") as td:
        tdir = Path(td)
        for pdf_name, html_text in DOCS.items():
            html_file = tdir / pdf_name.replace(".pdf", ".html")
            out_pdf = PDF_DIR / pdf_name
            html_file.write_text(html_text, encoding="utf-8")
            subprocess.run(
                [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-pdf-header-footer",
                    f"--print-to-pdf={out_pdf}",
                    html_file.as_uri(),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            print(f"GENERATED {out_pdf} ({out_pdf.stat().st_size} bytes)")


if __name__ == "__main__":
    main()

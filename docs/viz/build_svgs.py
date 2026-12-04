#!/usr/bin/env python3
"""Render each diagram in docs/viz/diagrams.json to docs/viz/svg/<NN>-<slug>.svg.

Requires: node + npx. On first use mermaid-cli downloads chrome-headless-shell;
if that fails to launch, point MERMAID_EXECUTABLE at a system Chrome/Edge.

Usage (repo root):  python docs/viz/build_svgs.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VIZ = ROOT / "docs" / "viz"
SVG_DIR = VIZ / "svg"

MERMAID_CONFIG = {
    "theme": "base",
    "themeVariables": {
        "fontFamily": '"Segoe UI", system-ui, sans-serif',
        "fontSize": "14px",
        "primaryColor": "#f1f5f9",
        "primaryTextColor": "#111827",
        "primaryBorderColor": "#94a3b8",
        "lineColor": "#64748b",
        "secondaryColor": "#eef2ff",
        "tertiaryColor": "#f8fafc",
        "clusterBkg": "#f1f5f9",
        "clusterBorder": "#cbd5e1",
        "edgeLabelBackground": "#ffffff",
        "titleColor": "#111827",
    },
    "flowchart": {
        "curve": "basis",
        "padding": 16,
        "nodeSpacing": 42,
        "rankSpacing": 52,
        "htmlLabels": True,
    },
}

# Must match the legend colors in diagrams.json / DIAGRAMS.md
LEGEND_SWATCHES = {
    "legend-impl":    '<rect x="2" y="2" width="20" height="20" rx="4" fill="#2f9e5f" stroke="#2f9e5f" stroke-width="2"/>',
    "legend-planned": '<rect x="2" y="2" width="20" height="20" rx="4" fill="#7da7ea" stroke="#4a7fd4" stroke-width="2"/>',
    "legend-future":  '<rect x="2" y="2" width="20" height="20" rx="4" fill="#f4d488" stroke="#c99a35" stroke-width="2" stroke-dasharray="5 4"/>',
    "legend-ext":     '<rect x="2" y="2" width="20" height="20" rx="4" fill="#e4e7ec" stroke="#aab2bf" stroke-width="2"/>',
}


def slugify(title: str) -> str:
    t = title.lower()
    t = re.sub(r"^process:\s*", "", t)
    t = re.sub(r"\s*\([^)]*\)", "", t)
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return t


def main() -> None:
    data = json.loads((VIZ / "diagrams.json").read_text(encoding="utf-8"))
    SVG_DIR.mkdir(exist_ok=True)

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(MERMAID_CONFIG, f, indent=2)
        cfg = f.name

    argv = ["npx", "--yes", "@mermaid-js/mermaid-cli", "-b", "white", "-c", cfg]
    exe = os.environ.get("MERMAID_EXECUTABLE")
    if exe:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"executablePath": exe}, f)
            pptr = f.name
        argv += ["-p", pptr]

    failed = []
    for i, d in enumerate(data["diagrams"], 1):
        name = f"{i:02d}-{slugify(d['title'])}.svg"
        out = SVG_DIR / name
        with tempfile.NamedTemporaryFile("w", suffix=".mmd", delete=False, encoding="utf-8") as f:
            f.write(d["code"])
            mmd = f.name
        r = subprocess.run(argv + ["-i", mmd, "-o", str(out)],
                           capture_output=True, text=True,
                           shell=(sys.platform == "win32"))
        if r.returncode != 0:
            failed.append(name)
            print(f"FAIL {name}")
            print((r.stderr or r.stdout)[-800:].encode("ascii", "replace").decode("ascii"))
        else:
            print(f"OK   {name} {out.stat().st_size} bytes")

    # keep legend swatches in sync (committed, tiny, deterministic)
    for name, body in LEGEND_SWATCHES.items():
        (SVG_DIR / f"{name}.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="24" height="24">'
            + body + "</svg>\n", encoding="utf-8")
        print(f"OK   {name}.svg")

    if failed:
        sys.exit(1)
    print("ALL RENDERED")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Generate docs/viz/diagrams.html (and docs/index.html) from docs/viz/diagrams.json.

diagrams.json is the source of truth; diagrams.html is a build artifact
(gitignored). Run from repo root:  python docs/viz/build_html.py
No third-party dependencies - stdlib only.
"""
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # docs/viz/build_html.py -> repo root
VIZ = ROOT / "docs" / "viz"
OUT_HTML = VIZ / "diagrams.html"
OUT_INDEX = ROOT / "docs" / "index.html"

KICKERS = {
    "scope": ("SCOPE MAP", "linear-gradient(135deg,#10b981,#059669)"),
    "architecture": ("ARCHITECTURE", "linear-gradient(135deg,#6366f1,#8b5cf6)"),
    "process": ("PROCESS", "linear-gradient(135deg,#3b82f6,#2563eb)"),
}

CSS = """  :root{
    --bg:#eef1f6; --fg:#111827; --muted:#6b7280; --card:#ffffff; --border:#e3e7ee;
    --accent:#4f6df5;
  }
  @media (prefers-color-scheme: dark){
    :root{ --bg:#101319; --fg:#e7eaf1; --muted:#9aa1b0; --card:#181c26; --border:#2b3040; }
  }
  *{box-sizing:border-box}
  html{scroll-behavior:smooth}
  body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 "Segoe UI",system-ui,sans-serif}

  .wrap{max-width:1500px;margin:0 auto;padding:34px 40px 60px}
  header.top{margin-bottom:26px}
  .top h1{font-size:26px;margin:0 0 6px;letter-spacing:-.01em}
  .top .sub{color:var(--muted);font-size:13.5px}
  .rule{height:3px;border-radius:99px;background:linear-gradient(90deg,#6366f1,#3b82f6 40%,#10b981 75%,#f59e0b);margin-top:16px}

  .legend{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 26px}
  .lg{display:inline-flex;align-items:center;gap:7px;background:var(--card);border:1px solid var(--border);border-radius:99px;padding:4px 12px 4px 8px;font-size:12.5px;color:var(--fg)}
  .dot{width:11px;height:11px;border-radius:4px;display:inline-block}
  .dot-impl{background:#2f9e5f;border:1.5px solid #2f9e5f}
  .dot-planned{background:#7da7ea;border:1.5px solid #4a7fd4}
  .dot-future{background:#f4d488;border:1.5px dashed #c99a35}
  .dot-ext{background:#e4e7ec;border:1.5px solid #aab2bf}
  .dot-neutral{background:transparent;border:1.5px solid var(--muted)}

  .layout{display:grid;grid-template-columns:230px 1fr;gap:30px;align-items:start}
  nav.toc{position:sticky;top:24px;background:var(--card);border:1px solid var(--border);border-radius:14px;padding:14px 10px}
  .toc-h{font-size:10.5px;letter-spacing:.1em;color:var(--muted);padding:2px 12px 8px}
  .toc-item{display:flex;align-items:center;gap:9px;color:var(--fg);text-decoration:none;font-size:12.8px;padding:6px 8px;border-radius:8px;line-height:1.3}
  .toc-item:hover{background:color-mix(in srgb,var(--accent) 10%,transparent)}
  .toc-num{min-width:19px;height:19px;border-radius:6px;background:var(--bg);border:1px solid var(--border);color:var(--muted);font-size:10.5px;font-weight:700;display:inline-flex;align-items:center;justify-content:center}
  @media (max-width:980px){.layout{grid-template-columns:1fr}nav.toc{position:static;display:flex;flex-wrap:wrap;gap:2px}.toc-h{display:none}}

  section.sec{background:var(--card);border:1px solid var(--border);border-radius:16px;overflow:hidden;box-shadow:0 1px 3px rgba(15,23,42,.06);margin-bottom:34px;scroll-margin-top:20px}
  .sec-h{display:flex;align-items:center;gap:13px;padding:15px 22px;border-bottom:1px solid var(--border)}
  .num{min-width:30px;height:30px;border-radius:9px;background:linear-gradient(135deg,#4f6df5,#7c5cf0);color:#fff;font-size:14px;font-weight:700;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 6px rgba(79,109,245,.35)}
  .sec-t{display:flex;align-items:center;gap:11px;flex-wrap:wrap}
  .kicker{font-size:9.5px;font-weight:700;letter-spacing:.11em;color:#fff;border-radius:99px;padding:3px 9px}
  .sec-t h2{font-size:16.5px;margin:0;font-weight:600;letter-spacing:-.01em}
  .note{margin-left:auto;font-size:11.5px;color:var(--muted);background:var(--bg);border:1px solid var(--border);border-radius:99px;padding:3px 11px}

  .canvas{background:#fdfefe;background-image:radial-gradient(circle,#dde3ec 1px,transparent 1px);background-size:20px 20px;padding:30px 22px 24px}
  .mermaid{display:flex;justify-content:center}
  .mermaid svg{max-width:100%!important;height:auto!important}

  /* Gliffy-ish node treatment: soft shadows + crisp strokes on the sheet */
  .mermaid .node rect,.mermaid .node polygon,.mermaid .node circle,.mermaid .node path,.mermaid .node .basic{filter:drop-shadow(0 1.5px 2.5px rgba(15,23,42,.13))}
  .mermaid .edgeLabel{background-color:#fff!important}
  .mermaid .edgeLabel p{background-color:#fff!important}
  .mermaid .cluster rect{filter:drop-shadow(0 1px 2px rgba(15,23,42,.07))}
  .mermaid .flowchart-link{stroke-width:1.6px}
  .mermaid .marker{fill:#64748b}

  .footer{color:var(--muted);font-size:11px;margin-top:10px}"""

MERMAID_INIT = """  mermaid.initialize({
    startOnLoad: true,
    theme: "base",
    // FIXED light "sheet" theme - diagrams are theme-independent, contrast is guaranteed
    themeVariables: {
      fontFamily: '"Segoe UI", system-ui, sans-serif',
      fontSize: "14px",
      primaryColor: "#f1f5f9",
      primaryTextColor: "#111827",
      primaryBorderColor: "#94a3b8",
      lineColor: "#64748b",
      secondaryColor: "#eef2ff",
      tertiaryColor: "#f8fafc",
      clusterBkg: "#f1f5f9",
      clusterBorder: "#cbd5e1",
      edgeLabelBackground: "#ffffff",
      titleColor: "#111827"
    },
    flowchart: { curve: "basis", padding: 16, nodeSpacing: 42, rankSpacing: 52, htmlLabels: true }
  });"""


def esc(t: str) -> str:
    return html.escape(t, quote=False)


def main() -> None:
    data = json.loads((VIZ / "diagrams.json").read_text(encoding="utf-8"))

    legend = "".join(
        f'<span class="lg"><i class="dot dot-{esc(item["cls"])}"></i>{esc(item["label"])}</span>'
        for item in data["legend"]
    )

    toc = "".join(
        f'<a class="toc-item" href="#d{i}"><span class="toc-num">{i + 1}</span>{esc(d["title"])}</a>'
        for i, d in enumerate(data["diagrams"])
    )

    sections = []
    for i, d in enumerate(data["diagrams"]):
        label, grad = KICKERS.get(d["kind"], ("DIAGRAM", "linear-gradient(135deg,#64748b,#475569)"))
        note = f'<span class="note">{esc(d["note"])}</span>' if d.get("note") else ""
        sections.append(
            f'<section class="sec" id="d{i}">\n'
            f'  <div class="sec-h">\n'
            f'    <span class="num">{i + 1}</span>\n'
            f'    <div class="sec-t"><span class="kicker" style="background:{grad}">{label}</span>'
            f'<h2>{esc(d["title"])}</h2></div>\n'
            f'    {note}\n'
            f'  </div>\n'
            f'  <div class="canvas"><pre class="mermaid">{esc(d["code"])}</pre></div>\n'
            f'</section>'
        )

    doc = (
        "<!DOCTYPE html>\n"
        '<html>\n<head>\n<meta charset="utf-8">\n'
        f"<title>{esc(data['title'])}</title>\n"
        '<script src="https://cdn.jsdelivr.net/npm/mermaid@11.4.1/dist/mermaid.min.js"></script>\n'
        f"<style>\n{CSS}\n</style>\n</head>\n<body>\n"
        '<div class="wrap">\n'
        '<header class="top">\n'
        f"  <h1>{esc(data['title'])}</h1>\n"
        f"  <div class=\"sub\">{esc(data['subtitle'])}</div>\n"
        '  <div class="rule"></div>\n'
        "</header>\n\n"
        f'<div class="legend">{legend}</div>\n\n'
        '<div class="layout">\n'
        f'<nav class="toc"><div class="toc-h">CONTENTS</div>{toc}</nav>\n'
        f"<main>{''.join(sections)}</main>\n"
        "</div>\n\n"
        '<div class="footer">generated from diagrams.json by docs/viz/build_html.py — do not edit</div>\n'
        "</div>\n"
        "<script>\n"
        f"{MERMAID_INIT}\n"
        "</script>\n</body>\n</html>\n"
    )

    OUT_HTML.write_text(doc, encoding="utf-8")
    print(f"wrote {OUT_HTML.relative_to(ROOT)} ({len(doc)} bytes)")

    index = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">\n'
        "<title>NetVisor docs</title>\n"
        '<meta http-equiv="refresh" content="0; url=viz/diagrams.html">\n'
        '<style>body{font:14px/1.6 "Segoe UI",system-ui,sans-serif;max-width:640px;'
        'margin:60px auto;padding:0 20px}a{color:#4f6df5}</style></head>\n'
        "<body>\n<h1>NetVisor — documentation</h1>\n"
        "<p><a href=\"viz/diagrams.html\">Architecture &amp; flow diagrams</a> "
        "(interactive, generated from <code>docs/viz/diagrams.json</code>).</p>\n"
        "<p>In-repo (rendered on GitHub): "
        "<a href=\"https://github.com/Byku98/Netvisor/blob/main/docs/viz/DIAGRAMS.md\">docs/viz/DIAGRAMS.md</a>.</p>\n"
        "</body></html>\n"
    )
    OUT_INDEX.write_text(index, encoding="utf-8")
    print(f"wrote {OUT_INDEX.relative_to(ROOT)} ({len(index)} bytes)")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24.0",
# ]
# ///
"""Lightweight, fast PDF text + table + figure-legend extractor for scholar-deep-dive.

Extracts full text with explicit page markers, structured tables, and a lightweight
`paper_manifest.json` indexing detected Figure/Table page locations—WITHOUT rendering
heavy full-page or 300 PPI figure PNGs. Use `extract_figure.py` on demand when visual
inspection of a specific figure is needed.

Usage:
  uv run scripts/parse_pdf_text.py --input-file /path/to/paper.pdf --output-dir /path/to/out
  uv run scripts/parse_pdf_text.py --input-dir /path/to/publications --output-root /path/to/analysis/processed
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import fitz  # PyMuPDF


FIG_PATTERN = re.compile(r"\b(?:Fig(?:ure)?\.?|Extended Data Fig\.?|Supplementary Fig(?:ure)?\.?)\s*\d+[a-zA-Z]?", re.IGNORECASE)
TABLE_PATTERN = re.compile(r"\b(?:Table|Supplementary Table|Extended Data Table)\s*\d+[a-zA-Z]?", re.IGNORECASE)


def is_valid_pdf(pdf_path: Path) -> bool:
    try:
        with pdf_path.open("rb") as f:
            header = f.read(5)
        return header == b"%PDF-"
    except OSError:
        return False


def format_table_markdown(rows: list[list[str | None]]) -> str:
    if not rows:
        return ""
    cleaned = [[(cell or "").replace("\n", " ").strip() for cell in row] for row in rows]
    max_cols = max(len(r) for r in cleaned)
    cleaned = [r + [""] * (max_cols - len(r)) for r in cleaned]
    header = "| " + " | ".join(cleaned[0]) + " |"
    sep = "| " + " | ".join(["---"] * max_cols) + " |"
    body = ["| " + " | ".join(r) + " |" for r in cleaned[1:]]
    return "\n".join([header, sep, *body])


def parse_single_pdf(pdf_path: Path, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = pdf_path.stem

    if not is_valid_pdf(pdf_path):
        manifest = {
            "slug": slug,
            "pdf_path": str(pdf_path.resolve()),
            "mode": "text_only",
            "error": "Invalid PDF header (missing %PDF-); file may be HTML paywall or corrupted.",
        }
        (output_dir / "paper_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return manifest

    doc = fitz.open(pdf_path)
    txt_chunks: list[str] = []
    figures_index: dict[str, list[int]] = {}
    tables_index: list[dict] = []

    for page_idx in range(len(doc)):
        page_num = page_idx + 1
        page = doc[page_idx]
        text = page.get_text("text") or ""

        # Index figure mentions by page for fast on-demand figure extraction
        for m in set(FIG_PATTERN.findall(text)):
            key = re.sub(r"\s+", " ", m.strip())
            figures_index.setdefault(key, []).append(page_num)

        # Extract structured tables if present
        page_tables_md: list[str] = []
        try:
            tabs = page.find_tables()
            for t_idx, tab in enumerate(tabs.tables, 1):
                rows = tab.extract()
                md = format_table_markdown(rows)
                if md:
                    bbox = [round(c, 2) for c in tab.bbox]
                    table_id = f"PAGE_{page_num}_TABLE_{t_idx}"
                    tables_index.append(
                        {"id": table_id, "page": page_num, "bbox": bbox, "rows": len(rows)}
                    )
                    page_tables_md.append(
                        f'<TABLE id="{table_id}" page="{page_num}" bbox="{bbox}">\n{md}\n</TABLE>'
                    )
        except Exception:
            # Table detection is best-effort; never fail text extraction on complex layouts
            pass

        block = [f"--- PAGE {page_num} START ---", text.strip()]
        if page_tables_md:
            block.append("\n".join(page_tables_md))
        block.append(f"--- PAGE {page_num} END ---")
        txt_chunks.append("\n".join(block))

    page_count = len(doc)
    doc.close()

    txt_path = output_dir / f"{slug}.txt"
    txt_path.write_text("\n\n".join(txt_chunks) + "\n", encoding="utf-8")

    # Sort figure page lists
    figures_index = {k: sorted(set(v)) for k, v in sorted(figures_index.items())}

    manifest = {
        "slug": slug,
        "pdf_path": str(pdf_path.resolve()),
        "txt_path": str(txt_path.resolve()),
        "mode": "text_only",
        "page_count": page_count,
        "tables": tables_index,
        "figure_mentions_by_page": figures_index,
        "figures_extracted": False,
        "on_demand_figure_hint": (
            f"uv run scripts/extract_figure.py --pdf '{pdf_path.resolve()}' "
            f"--pages <PAGE_NUM> --dpi 300 --out-dir '{output_dir.resolve()}'"
        ),
    }
    (output_dir / "paper_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fast PDF text + table + figure-legend extractor (no PNG rendering)."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--input-file", type=Path, help="Path to a single PDF file.")
    group.add_argument("--input-dir", type=Path, help="Directory containing PDF files.")
    parser.add_argument("--output-dir", type=Path, help="Output directory (for --input-file).")
    parser.add_argument(
        "--output-root",
        type=Path,
        help="Output root directory where <slug>/ subdirs are created (for --input-dir).",
    )
    args = parser.parse_args()

    if args.input_file:
        out_dir = args.output_dir or args.input_file.parent / "processed" / args.input_file.stem
        res = parse_single_pdf(args.input_file, out_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if "error" not in res else 1

    pdfs = sorted(args.input_dir.glob("*.pdf"))
    out_root = args.output_root or (args.input_dir.parent / "analysis" / "processed")
    results = []
    for pdf in pdfs:
        res = parse_single_pdf(pdf, out_root / pdf.stem)
        results.append(res)
    summary = {
        "total": len(results),
        "succeeded": sum(1 for r in results if "error" not in r),
        "failed": sum(1 for r in results if "error" in r),
        "items": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

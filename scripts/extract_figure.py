#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24.0",
# ]
# ///
"""On-demand high-resolution PDF page/figure renderer for scholar-deep-dive.

Renders only the requested page(s) of a PDF to PNG (default 300 PPI) when the user
or an agent needs visual inspection of a specific figure (e.g., "Fig. 3b").

Usage:
  uv run scripts/extract_figure.py --pdf /path/to/paper.pdf --pages 4,5 --dpi 300 --out-dir /path/to/out
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import fitz  # PyMuPDF


def parse_pages(pages_str: str, total_pages: int) -> list[int]:
    pages: set[int] = set()
    for part in pages_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start, end = int(start_s), int(end_s)
            for p in range(start, end + 1):
                if 1 <= p <= total_pages:
                    pages.add(p)
        else:
            p = int(part)
            if 1 <= p <= total_pages:
                pages.add(p)
    return sorted(pages)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render specific PDF pages to high-resolution PNG on demand."
    )
    parser.add_argument("--pdf", type=Path, required=True, help="Path to the PDF file.")
    parser.add_argument(
        "--pages",
        type=str,
        required=True,
        help="1-based page numbers or ranges, e.g. '4' or '3,5-6'.",
    )
    parser.add_argument("--dpi", type=int, default=300, help="Render DPI (default: 300).")
    parser.add_argument("--out-dir", type=Path, required=True, help="Directory to save PNGs.")
    args = parser.parse_args()

    if not args.pdf.exists():
        print(json.dumps({"error": f"PDF not found: {args.pdf}"}), file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(args.pdf)
    target_pages = parse_pages(args.pages, len(doc))
    if not target_pages:
        doc.close()
        print(
            json.dumps({"error": f"No valid pages in '{args.pages}' for {len(doc)}-page PDF."}),
            file=sys.stderr,
        )
        return 1

    rendered: list[dict] = []
    zoom = args.dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    slug = args.pdf.stem

    for p in target_pages:
        page = doc[p - 1]
        pix = page.get_pixmap(matrix=mat, alpha=False)
        out_path = args.out_dir / f"{slug}_page{p}_{args.dpi}dpi.png"
        pix.save(str(out_path))
        rendered.append({"page": p, "dpi": args.dpi, "png_path": str(out_path.resolve())})

    doc.close()
    print(json.dumps({"pdf": str(args.pdf.resolve()), "rendered": rendered}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

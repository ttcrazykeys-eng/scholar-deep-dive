#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "pymupdf>=1.24.0",
# ]
# ///
"""Lightweight, fast PDF text + table + section splitter for scholar-deep-dive.

Extracts deduplicated article text (removing table text overlap and references),
keeps Methods/Results/appendices in one clean article file, and writes separate
`_methods.txt`, `_tables.txt`, `_references.txt`, and `_appendix.txt` files.
`_main.txt` is a deprecated compatibility output and must not be used as the
primary reading input.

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

try:
    import fitz  # PyMuPDF
except ImportError:  # allow text-splitting unit tests without the optional dependency
    fitz = None

PARSER_VERSION = "2026-12-16-sectioned-v2"


FIG_PATTERN = re.compile(
    r"\b(?:Fig(?:ure)?\.?|Extended Data Fig\.?|Supplementary Fig(?:ure)?\.?)\s*\d+[a-zA-Z]?",
    re.IGNORECASE,
)
TABLE_PATTERN = re.compile(
    r"\b(?:Table|Supplementary Table|Extended Data Table)\s*\d+[a-zA-Z]?",
    re.IGNORECASE,
)

# Section heading regexes (matched at start of line, optionally preceded by numbering)
REF_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:References(?:\s+and\s+Notes)?|Bibliography|Literature Cited)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
METHODS_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:Materials\s*(?:and|&)\s*Methods|Methods\s+and\s+Materials|Methods|STAR\s+Methods|Experimental\s+Procedures|Online\s+Methods)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
APPENDIX_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:Appendix|Appendices|Supplementary(?:\s+(?:Information|Materials|Methods|Data|Figures|Tables))?|Supporting\s+Information|Supplemental\s+(?:Information|Materials)|Extended\s+Data)\b.*$",
    re.IGNORECASE | re.MULTILINE,
)
DATA_CODE_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:Data\s+and\s+Code\s+Availability|Data\s+Availability|Code\s+Availability|Accession\s+Numbers?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
METHODS_END_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:Results(?:\s+and\s+Discussion)?|Discussion(?:\s+and\s+Conclusions?)?|Conclusions?|References|Acknowledgements?|Acknowledgments?|Author\s+Contributions?|Competing\s+Interests?|Declaration\s+of\s+Interests?|Funding|Supplementary(?:\s+(?:Information|Materials|Methods|Data|Figures|Tables))?|Supporting\s+Information|Extended\s+Data|Appendix|Appendices)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# Computational / bioinformatics methods detection keywords
COMP_KEYWORDS_RE = re.compile(
    r"\b(?:"
    r"github\.com|gitlab\.com|zenodo\.org|figshare|dryad|bioconductor|cran\.r-project|"
    r"RNA-seq|scRNA-seq|ChIP-seq|ATAC-seq|Hi-C|BS-seq|WGBS|DAP-seq|CUT&Tag|CUT&RUN|"
    r"DESeq2|edgeR|Seurat|Scanpy|STAR|HISAT2|Bowtie2|BWA|Minimap2|SAMtools|BCFtools|GATK|"
    r"MACS2|MACS3|HOMER|MEME|deepTools|IGV|Snakemake|Nextflow|"
    r"AlphaFold|ColabFold|PyMOL|ChimeraX|GROMACS|Rosetta|"
    r"PyTorch|TensorFlow|scikit-learn|scikit|NumPy|SciPy|pandas|JAX|"
    r"MATLAB|SAS|SPSS|Stata|Fortran|Julia|C/C\+\+|C\+\+|Docker|Singularity|Jupyter|"
    r"Galaxy|Cytoscape|BLAST|Salmon|kallisto|Cellranger|Cell\s+Ranger|"
    r"Python\s*\d|R\s+version\s*\d|R\s+package|RMarkdown|custom\s+(?:Python|R|Perl|bash)?\s*scripts?"
    r")\b",
    re.IGNORECASE,
)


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


def bbox_overlap_ratio(b1: tuple[float, float, float, float], b2: tuple[float, float, float, float]) -> float:
    """Return fraction of b1 area covered by b2."""
    x0 = max(b1[0], b2[0])
    y0 = max(b1[1], b2[1])
    x1 = min(b1[2], b2[2])
    y1 = min(b1[3], b2[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    area1 = max((b1[2] - b1[0]) * (b1[3] - b1[1]), 1e-6)
    return inter / area1


def extract_page_text_dedup(page: fitz.Page, table_bboxes: list[tuple[float, float, float, float]]) -> str:
    """Extract page text while skipping text blocks heavily overlapping detected tables."""
    if not table_bboxes:
        return (page.get_text("text") or "").strip()
    blocks = page.get_text("blocks") or []
    kept: list[str] = []
    for blk in blocks:
        # blk = (x0, y0, x1, y1, text, block_no, block_type)
        if len(blk) < 5 or blk[6] != 0:  # text blocks only
            continue
        b_rect = (blk[0], blk[1], blk[2], blk[3])
        if any(bbox_overlap_ratio(b_rect, tb) > 0.6 for tb in table_bboxes):
            continue
        txt = (blk[4] or "").strip()
        if txt:
            kept.append(txt)
    return "\n".join(kept).strip()


def extract_methods_section(article_text: str) -> dict[str, str | bool | int | None]:
    """Extract Methods plus Data/Code Availability without assuming section order."""
    methods_matches = list(METHODS_HEADING_RE.finditer(article_text))
    methods_heading = None
    for m in methods_matches:
        if m.start() > len(article_text) * 0.10:
            methods_heading = m
            break
    if methods_heading is None and methods_matches:
        methods_heading = methods_matches[0]

    methods_text = ""
    methods_start: int | None = None
    availability_found = False
    if methods_heading is not None:
        methods_start = methods_heading.start()
        end_match = METHODS_END_HEADING_RE.search(article_text, methods_start + 100)
        methods_end = end_match.start() if end_match else len(article_text)
        methods_text = article_text[methods_start:methods_end].strip()

    # Data/Code Availability may be a separate section. Include the most recent one
    # without duplicating it when it is already inside the Methods section.
    dc_matches = list(DATA_CODE_HEADING_RE.finditer(article_text))
    if dc_matches:
        dc_start = dc_matches[-1].start()
        dc_snippet = article_text[dc_start : dc_start + 3000].strip()
        if dc_snippet:
            availability_found = len(dc_snippet) >= 40
            if dc_snippet[:80] not in methods_text:
                methods_text = (methods_text + "\n\n" + dc_snippet).strip() if methods_text else dc_snippet

    has_methods_section = len(methods_text) >= 200
    if has_methods_section:
        methods_scope = "section"
    elif availability_found:
        methods_scope = "availability_only"
    else:
        methods_scope = "fallback"

    return {
        "methods": methods_text,
        "methods_start": methods_start,
        "has_methods_section": has_methods_section,
        "methods_scope": methods_scope,
        "availability_found": availability_found,
    }


def split_sections(full_text: str) -> dict[str, str | bool | int | None]:
    """Split text without assuming Methods always precedes Results.

    `article` is the canonical reading input: it keeps Methods, Results and any
    appendices, and removes only the reference block. The legacy `main` output is
    the text before the first Methods heading; it is retained only for backwards
    compatibility and is not used by the reading workflow.
    """
    ref_start = None
    for m in reversed(list(REF_HEADING_RE.finditer(full_text))):
        if m.start() > len(full_text) * 0.45:
            ref_start = m.start()
            break

    appendix_text = ""
    if ref_start is not None:
        appendix_match = APPENDIX_HEADING_RE.search(full_text, ref_start)
        if appendix_match is not None:
            ref_end = appendix_match.start()
            appendix_text = full_text[ref_end:].strip()
        else:
            ref_end = len(full_text)
        references_text = full_text[ref_start:ref_end].strip()
        article_text = full_text[:ref_start].strip()
        if appendix_text:
            article_text = (article_text + "\n\n" + appendix_text).strip()
    else:
        references_text = ""
        article_text = full_text.strip()

    methods_info = extract_methods_section(article_text)
    methods_text = str(methods_info["methods"])
    methods_start = methods_info["methods_start"]
    has_methods = bool(methods_info["has_methods_section"])
    methods_scope = str(methods_info["methods_scope"])
    if methods_start is not None:
        main_text = article_text[: int(methods_start)].strip()
    else:
        main_text = article_text

    return {
        "article": article_text,
        "clean_no_refs": article_text,
        "main": main_text,
        "methods": methods_text,
        "appendix": appendix_text,
        "references": references_text,
        "has_methods_section": has_methods,
        "methods_scope": methods_scope,
        "availability_found": bool(methods_info["availability_found"]),
        "section_split_fallback": not has_methods,
        "article_scope": "article_without_references_including_appendices",
    }


def detect_computational_methods(methods_text: str, full_clean_text: str) -> tuple[bool, list[str]]:
    """Broad heuristic check for computational methods."""
    target = methods_text if len(methods_text) >= 200 else full_clean_text
    hits = sorted({m.group(0) for m in COMP_KEYWORDS_RE.finditer(target)})
    repo_hit = any(
        token in h.lower()
        for h in hits
        for token in ("github", "gitlab", "zenodo", "figshare", "dryad")
    )
    return (repo_hit or len(hits) >= 2), hits[:20]


def write_manifest_merged(output_dir: Path, manifest: dict) -> dict:
    """Merge parser fields into an existing paper_manifest without losing figure data."""
    manifest_path = output_dir / "paper_manifest.json"
    existing: dict = {}
    if manifest_path.exists():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    merged = {**existing, **manifest}
    if existing.get("figures_extracted"):
        merged["figures_extracted"] = True
    manifest_path.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return merged


def parse_single_pdf(pdf_path: Path, output_dir: Path) -> dict:
    if fitz is None:
        raise RuntimeError("PyMuPDF is required for PDF parsing; run via `uv run`.")
    output_dir.mkdir(parents=True, exist_ok=True)
    slug = pdf_path.stem
    manifest_path = output_dir / "paper_manifest.json"
    existing_manifest: dict = {}
    if manifest_path.exists():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing_manifest = {}

    if not is_valid_pdf(pdf_path):
        manifest = {
            "slug": slug,
            "pdf_path": str(pdf_path.resolve()),
            "mode": "text_only",
            "error": "Invalid PDF header (missing %PDF-); file may be HTML paywall or corrupted.",
        }
        return write_manifest_merged(output_dir, manifest)

    doc = fitz.open(pdf_path)
    raw_char_count = 0
    txt_chunks: list[str] = []
    all_tables_md: list[str] = []
    figures_index: dict[str, list[int]] = {}
    tables_index: list[dict] = []

    for page_idx in range(len(doc)):
        page_num = page_idx + 1
        page = doc[page_idx]
        raw_text = page.get_text("text") or ""
        raw_char_count += len(raw_text)

        # Index figure mentions by page for fast on-demand figure extraction
        for m in set(FIG_PATTERN.findall(raw_text)):
            key = re.sub(r"\s+", " ", m.strip())
            figures_index.setdefault(key, []).append(page_num)

        # Extract valid structured tables (>=2 rows, >=2 cols) and record their bboxes
        page_tables_md: list[str] = []
        valid_table_bboxes: list[tuple[float, float, float, float]] = []
        try:
            tabs = page.find_tables()
            for t_idx, tab in enumerate(tabs.tables, 1):
                rows = tab.extract()
                if not rows or len(rows) < 2 or max(len(r) for r in rows) < 2:
                    continue
                md = format_table_markdown(rows)
                if md:
                    bbox = tuple(round(c, 2) for c in tab.bbox)
                    valid_table_bboxes.append(bbox)
                    table_id = f"PAGE_{page_num}_TABLE_{t_idx}"
                    tables_index.append(
                        {"id": table_id, "page": page_num, "bbox": list(bbox), "rows": len(rows)}
                    )
                    table_block = f'<TABLE id="{table_id}" page="{page_num}" bbox="{list(bbox)}">\n{md}\n</TABLE>'
                    page_tables_md.append(table_block)
                    all_tables_md.append(table_block)
        except Exception:
            pass

        # Deduplicated text (skips blocks overlapping detected tables)
        dedup_text = extract_page_text_dedup(page, valid_table_bboxes)
        block = [f"--- PAGE {page_num} START ---", dedup_text]
        block.append(f"--- PAGE {page_num} END ---")
        txt_chunks.append("\n".join(block))

    page_count = len(doc)
    doc.close()

    full_dedup_text = "\n\n".join(txt_chunks) + "\n"
    sections = split_sections(full_dedup_text)
    has_comp, comp_hits = detect_computational_methods(
        str(sections["methods"]), str(sections["clean_no_refs"])
    )
    methods_scope = str(sections["methods_scope"])
    if not sections["has_methods_section"] and not sections["availability_found"]:
        methods_scope = "fallback" if has_comp else "none"

    # Write sectioned files
    txt_path = output_dir / f"{slug}.txt"
    main_path = output_dir / f"{slug}_main.txt"
    methods_path = output_dir / f"{slug}_methods.txt"
    tables_path = output_dir / f"{slug}_tables.txt"
    refs_path = output_dir / f"{slug}_references.txt"
    appendix_path = output_dir / f"{slug}_appendix.txt"

    txt_path.write_text(str(sections["clean_no_refs"]) + "\n", encoding="utf-8")
    main_path.write_text(str(sections["main"]) + "\n", encoding="utf-8")
    methods_path.write_text(str(sections["methods"]) + "\n", encoding="utf-8")
    tables_text = "\n\n".join(all_tables_md) + ("\n" if all_tables_md else "")
    tables_path.write_text(tables_text, encoding="utf-8")
    if sections["references"]:
        refs_path.write_text(str(sections["references"]) + "\n", encoding="utf-8")
    if sections["appendix"]:
        appendix_path.write_text(str(sections["appendix"]) + "\n", encoding="utf-8")

    figures_index = {k: sorted(set(v)) for k, v in sorted(figures_index.items())}

    manifest = {
        "slug": slug,
        "pdf_path": str(pdf_path.resolve()),
        "parser_version": PARSER_VERSION,
        "txt_path": str(txt_path.resolve()),
        "article_txt_path": str(txt_path.resolve()),
        "article_scope": str(sections["article_scope"]),
        "main_txt_path": str(main_path.resolve()),
        "methods_txt_path": str(methods_path.resolve()),
        "tables_txt_path": str(tables_path.resolve()),
        "references_txt_path": str(refs_path.resolve()) if sections["references"] else None,
        "appendix_txt_path": str(appendix_path.resolve()) if sections["appendix"] else None,
        "mode": "text_only_sectioned",
        "page_count": page_count,
        "has_methods_section": bool(sections["has_methods_section"]),
        "methods_scope": methods_scope,
        "availability_found": bool(sections["availability_found"]),
        "section_split_fallback": bool(sections["section_split_fallback"]),
        "has_computational_methods_hint": has_comp,
        "computational_keywords_detected": comp_hits,
        "char_counts": {
            "raw_pdf_text": raw_char_count,
            "clean_no_refs": len(str(sections["clean_no_refs"])),
            "main": len(str(sections["main"])),
            "methods": len(str(sections["methods"])),
            "tables": len(tables_text),
            "references": len(str(sections["references"])),
            "appendix": len(str(sections["appendix"])),
        },
        "tables": tables_index,
        "figure_mentions_by_page": figures_index,
        "figures_extracted": bool(existing_manifest.get("figures_extracted", False)),
        "on_demand_figure_hint": (
            f"uv run scripts/extract_figure.py --pdf '{pdf_path.resolve()}' "
            f"--pages <PAGE_NUM> --dpi 300 --out-dir '{output_dir.resolve()}'"
        ),
    }
    return write_manifest_merged(output_dir, manifest)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fast PDF text + deduplicated table + section splitter (no PNG rendering)."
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
        "computational_detected": sum(
            1 for r in results if r.get("has_computational_methods_hint")
        ),
        "items": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

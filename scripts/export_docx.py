#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "python-docx>=1.1.0",
# ]
# ///
"""Deterministic, publication-grade Markdown-to-Word (.docx) exporter for scholar-deep-dive.

Converts Markdown files (headings, bold, italic, inline math/LaTeX, tables,
blockquotes, lists, code blocks, horizontal rules) into clean, human-readable
Word documents with native Word tables, smart column widths, and Chinese/English
academic typography.

Usage:
  uv run export_docx.py /path/to/file.md
  uv run export_docx.py /path/to/dir --recursive
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import List, Tuple

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor


# ---------------------------------------------------------------------------
# Typography & XML Helpers
# ---------------------------------------------------------------------------

FONT_LATIN = "Calibri"
FONT_CJK = "Microsoft YaHei"
FONT_MONO = "Consolas"

COLOR_PRIMARY = RGBColor(0x1F, 0x4E, 0x79)   # Deep academic blue
COLOR_HEADING2 = RGBColor(0x2E, 0x5B, 0x88)
COLOR_HEADING3 = RGBColor(0x33, 0x33, 0x33)
COLOR_TEXT = RGBColor(0x22, 0x22, 0x22)
COLOR_MUTED = RGBColor(0x55, 0x55, 0x55)
COLOR_WHITE = RGBColor(0xFF, 0xFF, 0xFF)


def set_run_font(run, latin: str = FONT_LATIN, cjk: str = FONT_CJK, size_pt: float | None = None, color: RGBColor | None = None):
    run.font.name = latin
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), latin)
    rFonts.set(qn("w:hAnsi"), latin)
    rFonts.set(qn("w:eastAsia"), cjk)
    rFonts.set(qn("w:cs"), latin)
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if color is not None:
        run.font.color.rgb = color


def set_cell_shading(cell, fill_hex: str):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def set_table_borders(table, color: str = "D0D7DE"):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="single" w:sz="8" w:space="0" w:color="1F4E79"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:left w:val="none"/>'
        f'  <w:right w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def set_row_cant_split(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def set_row_header(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))


def set_paragraph_bottom_border(paragraph, color: str = "CCCCCC", sz: str = "6"):
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:bottom w:val="single" w:sz="{sz}" w:space="1" w:color="{color}"/>'
        f'</w:pBdr>'
    )
    pPr.append(pBdr)


def style_blockquote_paragraph(paragraph):
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:left w:val="single" w:sz="18" w:space="8" w:color="2E75B6"/>'
        f'</w:pBdr>'
    )
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F4F7FA"/>')
    pPr.append(pBdr)
    pPr.append(shd)
    paragraph.paragraph_format.left_indent = Cm(0.5)
    paragraph.paragraph_format.right_indent = Cm(0.3)
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(6)


def style_code_paragraph(paragraph):
    pPr = paragraph._p.get_or_add_pPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F6F8FA"/>')
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:left w:val="single" w:sz="6" w:space="6" w:color="D0D7DE"/>'
        f'</w:pBdr>'
    )
    pPr.append(shd)
    pPr.append(pBdr)
    paragraph.paragraph_format.left_indent = Cm(0.4)
    paragraph.paragraph_format.space_before = Pt(2)
    paragraph.paragraph_format.space_after = Pt(2)
    paragraph.paragraph_format.line_spacing = 1.05


# ---------------------------------------------------------------------------
# LaTeX / Inline Markdown Parser
# ---------------------------------------------------------------------------

LATEX_COMMANDS = {
    r"\times": "×",
    r"\approx": "≈",
    r"\pm": "±",
    r"\leq": "≤",
    r"\le": "≤",
    r"\geq": "≥",
    r"\ge": "≥",
    r"\neq": "≠",
    r"\ne": "≠",
    r"\rightarrow": "→",
    r"\to": "→",
    r"\leftarrow": "←",
    r"\leftrightarrow": "↔",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\epsilon": "ε",
    r"\lambda": "λ",
    r"\mu": "μ",
    r"\sigma": "σ",
    r"\omega": "ω",
    r"\Omega": "Ω",
    r"\Delta": "Δ",
    r"\sim": "~",
    r"\cdot": "·",
    r"\infty": "∞",
    r"\degree": "°",
    r"\circ": "°",
}


def normalize_latex_expr(expr: str) -> str:
    """Convert inline LaTeX expression to clean text with ^{...} / _{...} markers."""
    s = expr.strip()
    # Unwrap \text{...}, \mathrm{...}, \mathbf{...}, \textit{...}
    s = re.sub(r"\\(?:text|mathrm|mathbf|textit|operatorname)\{([^}]*)\}", r"\1", s)
    # Replace known commands (longest first to avoid prefix collision)
    for cmd in sorted(LATEX_COMMANDS.keys(), key=len, reverse=True):
        s = s.replace(cmd, LATEX_COMMANDS[cmd])
    # Clean leftover spacing commands like \, \; \! \quad
    s = re.sub(r"\\[,;!]", " ", s)
    s = s.replace(r"\quad", " ")
    # Collapse multiple spaces
    s = re.sub(r"\s+", " ", s).strip()
    return s


# Token pattern for inline formatting:
# 1. Inline LaTeX: $...$
# 2. Markdown link: [text](url)
# 3. Bold+Italic: ***text***
# 4. Bold: **text**
# 5. Italic: *text* (allows intraword like L*er* or normal *Arabidopsis*)
# 6. Inline code: `text`
# 7. Escaped asterisk: \*
# 8. Explicit superscript/subscript markers: ^{...} or _{...} or ^x (single digit/sign)
INLINE_TOKEN_RE = re.compile(
    r"(?P<math>\$(?!\s)([^$\n]+?)(?<!\s)\$)"
    r"|(?P<link>\[([^\]]+)\]\(([^)]+)\))"
    r"|(?P<bolditalic>\*\*\*(.+?)\*\*\*)"
    r"|(?P<bold>\*\*(.+?)\*\*)"
    r"|(?P<code_span>`([^`\n]+)`)"
    r"|(?P<esc_star>\\\*)"
    r"|(?P<italic>(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*))"
)

SCRIPT_TOKEN_RE = re.compile(
    r"(?P<sup_brace>\^\{([^}]+)\})"
    r"|(?P<sub_brace>_\{([^}]+)\})"
    r"|(?P<sup_char>\^([0-9+\-αβγδ*]+))"
    r"|(?P<sub_char>_([0-9+\-αβγδ]+))"
)


def _emit_with_scripts(
    paragraph,
    text: str,
    bold: bool = False,
    italic: bool = False,
    size_pt: float | None = None,
    color: RGBColor | None = None,
    allow_scripts: bool = False,
):
    """Emit text to paragraph, optionally converting ^{...}/_{...} to Word sup/sub."""
    if not text:
        return
    if not allow_scripts:
        run = paragraph.add_run(text)
        run.bold = bold
        run.italic = italic
        set_run_font(run, size_pt=size_pt, color=color)
        return

    pos = 0
    for m in SCRIPT_TOKEN_RE.finditer(text):
        if m.start() > pos:
            run = paragraph.add_run(text[pos : m.start()])
            run.bold = bold
            run.italic = italic
            set_run_font(run, size_pt=size_pt, color=color)
        if m.group("sup_brace") is not None:
            r = paragraph.add_run(m.group(2))
            r.bold = bold
            r.italic = italic
            r.font.superscript = True
            set_run_font(r, size_pt=size_pt, color=color)
        elif m.group("sub_brace") is not None:
            r = paragraph.add_run(m.group(4))
            r.bold = bold
            r.italic = italic
            r.font.subscript = True
            set_run_font(r, size_pt=size_pt, color=color)
        elif m.group("sup_char") is not None:
            r = paragraph.add_run(m.group(6))
            r.bold = bold
            r.italic = italic
            r.font.superscript = True
            set_run_font(r, size_pt=size_pt, color=color)
        elif m.group("sub_char") is not None:
            r = paragraph.add_run(m.group(8))
            r.bold = bold
            r.italic = italic
            r.font.subscript = True
            set_run_font(r, size_pt=size_pt, color=color)
        pos = m.end()

    if pos < len(text):
        run = paragraph.add_run(text[pos:])
        run.bold = bold
        run.italic = italic
        set_run_font(run, size_pt=size_pt, color=color)


def add_inline_markdown(
    paragraph,
    text: str,
    base_bold: bool = False,
    base_italic: bool = False,
    size_pt: float | None = None,
    color: RGBColor | None = None,
):
    """Parse inline Markdown and LaTeX into native Word runs."""
    # Pre-handle common superscript notations outside math like APC/C^CDC20
    pos = 0
    for m in INLINE_TOKEN_RE.finditer(text):
        if m.start() > pos:
            plain = text[pos : m.start()]
            _emit_with_scripts(
                paragraph,
                plain,
                bold=base_bold,
                italic=base_italic,
                size_pt=size_pt,
                color=color,
                allow_scripts=False,
            )

        if m.group("math") is not None:
            expr = normalize_latex_expr(m.group(2))
            _emit_with_scripts(
                paragraph,
                expr,
                bold=base_bold,
                italic=base_italic,
                size_pt=size_pt,
                color=color,
                allow_scripts=True,
            )
        elif m.group("link") is not None:
            link_text = m.group(4)
            # Recursively render formatting inside link text
            add_inline_markdown(
                paragraph,
                link_text,
                base_bold=base_bold,
                base_italic=base_italic,
                size_pt=size_pt,
                color=color,
            )
        elif m.group("bolditalic") is not None:
            add_inline_markdown(
                paragraph,
                m.group(7),
                base_bold=True,
                base_italic=True,
                size_pt=size_pt,
                color=color,
            )
        elif m.group("bold") is not None:
            add_inline_markdown(
                paragraph,
                m.group(9),
                base_bold=True,
                base_italic=base_italic,
                size_pt=size_pt,
                color=color,
            )
        elif m.group("code_span") is not None:
            # Strip backticks cleanly for human-readable prose
            code_text = m.group(11)
            _emit_with_scripts(
                paragraph,
                code_text,
                bold=base_bold,
                italic=base_italic,
                size_pt=size_pt,
                color=color,
                allow_scripts=False,
            )
        elif m.group("esc_star") is not None:
            _emit_with_scripts(
                paragraph,
                "*",
                bold=base_bold,
                italic=base_italic,
                size_pt=size_pt,
                color=color,
                allow_scripts=False,
            )
        elif m.group("italic") is not None:
            add_inline_markdown(
                paragraph,
                m.group(14),
                base_bold=base_bold,
                base_italic=True,
                size_pt=size_pt,
                color=color,
            )
        pos = m.end()

    if pos < len(text):
        _emit_with_scripts(
            paragraph,
            text[pos:],
            bold=base_bold,
            italic=base_italic,
            size_pt=size_pt,
            color=color,
            allow_scripts=False,
        )


# ---------------------------------------------------------------------------
# Table Parsing & Rendering
# ---------------------------------------------------------------------------

TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def split_table_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def strip_md_for_length(text: str) -> str:
    s = re.sub(r"\*\*|\*|`|\$", "", text)
    return s.strip()


def compute_column_widths(rows: List[List[str]], total_width_cm: float) -> List[float]:
    num_cols = len(rows[0])
    # Measure weighted visual length per column (CJK chars count as ~1.7x Latin)
    weights = []
    for c in range(num_cols):
        lengths = []
        for r_idx, row in enumerate(rows):
            cell_txt = strip_md_for_length(row[c]) if c < len(row) else ""
            vis_len = sum(1.7 if ord(ch) > 127 else 1.0 for ch in cell_txt)
            # Header gets slightly less weight than body so long body columns win space
            lengths.append(vis_len if r_idx > 0 else vis_len * 0.8)
        avg_len = sum(lengths) / max(len(lengths), 1)
        # Use square-root damping so very long columns don't crush short columns completely
        weights.append(max(avg_len ** 0.7, 2.5))

    total_w = sum(weights)
    widths = [total_width_cm * (w / total_w) for w in weights]

    # Enforce minimum column width (1.5 cm) and re-normalize
    min_w = 1.5
    widths = [max(w, min_w) for w in widths]
    scale = total_width_cm / sum(widths)
    return [w * scale for w in widths]


def add_markdown_table(doc: Document, table_lines: List[str], usable_width_cm: float):
    header = split_table_row(table_lines[0])
    num_cols = len(header)
    body_rows = []
    for line in table_lines[2:]:
        cells = split_table_row(line)
        # Pad or trim to match header column count
        if len(cells) < num_cols:
            cells.extend([""] * (num_cols - len(cells)))
        elif len(cells) > num_cols:
            cells = cells[: num_cols - 1] + [" | ".join(cells[num_cols - 1 :])]
        body_rows.append(cells)

    all_rows = [header] + body_rows
    col_widths = compute_column_widths(all_rows, usable_width_cm)
    font_size = 8.5 if num_cols >= 5 else 9.5

    table = doc.add_table(rows=len(all_rows), cols=num_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders(table)

    # Set tblLayout fixed so Word respects our calculated column widths
    tblPr = table._tbl.tblPr
    tblLayout = parse_xml(f'<w:tblLayout {nsdecls("w")} w:type="fixed"/>')
    tblPr.append(tblLayout)

    for r_idx, row_data in enumerate(all_rows):
        row = table.rows[r_idx]
        set_row_cant_split(row)
        is_header = r_idx == 0
        if is_header:
            set_row_header(row)

        for c_idx, cell_text in enumerate(row_data):
            cell = row.cells[c_idx]
            cell.width = Cm(col_widths[c_idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            set_cell_margins(cell, top=70, bottom=70, left=100, right=100)

            if is_header:
                set_cell_shading(cell, "1F4E79")
            elif r_idx % 2 == 0:
                set_cell_shading(cell, "F5F8FB")

            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(1)
            p.paragraph_format.line_spacing = 1.15
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT

            add_inline_markdown(
                p,
                cell_text,
                base_bold=is_header,
                size_pt=font_size,
                color=COLOR_WHITE if is_header else COLOR_TEXT,
            )

    # Add small spacing after table
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)


# ---------------------------------------------------------------------------
# Main Document Conversion
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
OL_RE = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")
HR_RE = re.compile(r"^\s*(?:---+|___+|\*\*\*+)\s*$")


def convert_markdown_to_docx(md_path: Path, docx_path: Path | None = None) -> Path:
    if docx_path is None:
        docx_path = md_path.with_suffix(".docx")

    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    doc = Document()

    # Page setup: A4 with comfortable 1.8 cm margins (usable width = 17.4 cm)
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(1.8)
    section.right_margin = Cm(1.8)
    usable_width_cm = 21.0 - 1.8 - 1.8

    # Configure Normal style
    normal = doc.styles["Normal"]
    normal.font.name = FONT_LATIN
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = COLOR_TEXT
    normal.paragraph_format.line_spacing = 1.25
    normal.paragraph_format.space_after = Pt(4)
    rPr = normal.element.get_or_add_rPr()
    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), FONT_LATIN)
    rFonts.set(qn("w:hAnsi"), FONT_LATIN)
    rFonts.set(qn("w:eastAsia"), FONT_CJK)
    rPr.insert(0, rFonts)

    i = 0
    n = len(lines)
    in_code_block = False

    while i < n:
        line = lines[i]

        # 1. Fenced code blocks
        if line.strip().startswith("```"):
            in_code_block = not in_code_block
            i += 1
            continue

        if in_code_block:
            p = doc.add_paragraph()
            style_code_paragraph(p)
            r = p.add_run(line)
            set_run_font(r, latin=FONT_MONO, cjk=FONT_CJK, size_pt=9.0, color=COLOR_TEXT)
            i += 1
            continue

        # 2. Blank lines
        if not line.strip():
            i += 1
            continue

        # 3. Horizontal rule
        if HR_RE.match(line):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(6)
            set_paragraph_bottom_border(p)
            i += 1
            continue

        # 4. Markdown pipe table
        if (
            "|" in line
            and i + 1 < n
            and TABLE_SEP_RE.match(lines[i + 1])
        ):
            table_lines = [line, lines[i + 1]]
            i += 2
            while i < n and "|" in lines[i] and lines[i].strip():
                table_lines.append(lines[i])
                i += 1
            add_markdown_table(doc, table_lines, usable_width_cm)
            continue

        # 5. Headings
        hm = HEADING_RE.match(line)
        if hm:
            level = len(hm.group(1))
            content = hm.group(2).strip()
            p = doc.add_heading("", level=min(level, 4))
            p.paragraph_format.space_before = Pt(12 if level == 1 else 9 if level == 2 else 6)
            p.paragraph_format.space_after = Pt(4)
            h_size = {1: 16.0, 2: 13.5, 3: 11.5, 4: 10.5}.get(level, 10.5)
            h_color = {1: COLOR_PRIMARY, 2: COLOR_HEADING2, 3: COLOR_HEADING3, 4: COLOR_HEADING3}.get(level, COLOR_TEXT)
            add_inline_markdown(p, content, base_bold=True, size_pt=h_size, color=h_color)
            if level == 1:
                set_paragraph_bottom_border(p, color="1F4E79", sz="12")
            i += 1
            continue

        # 6. Blockquotes
        if line.lstrip().startswith(">"):
            quote_lines = []
            while i < n and lines[i].lstrip().startswith(">"):
                quote_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            p = doc.add_paragraph()
            style_blockquote_paragraph(p)
            add_inline_markdown(p, " ".join(quote_lines), size_pt=10.0, color=COLOR_MUTED)
            continue

        # 7. Unordered list
        um = UL_RE.match(line)
        if um:
            indent_spaces = len(um.group(1))
            level = min(indent_spaces // 2, 2)
            content = um.group(2).strip()
            bullet = "• " if level == 0 else "◦ " if level == 1 else "▪ "
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6 + level * 0.5)
            p.paragraph_format.first_line_indent = Cm(-0.35)
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(3)
            b_run = p.add_run(bullet)
            set_run_font(b_run, size_pt=10.5, color=COLOR_PRIMARY)
            add_inline_markdown(p, content, size_pt=10.5, color=COLOR_TEXT)
            i += 1
            continue

        # 8. Ordered list
        om = OL_RE.match(line)
        if om:
            indent_spaces = len(om.group(1))
            level = min(indent_spaces // 2, 2)
            num_str = om.group(2)
            content = om.group(3).strip()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.6 + level * 0.5)
            p.paragraph_format.first_line_indent = Cm(-0.45)
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(3)
            n_run = p.add_run(f"{num_str}. ")
            n_run.bold = True
            set_run_font(n_run, size_pt=10.5, color=COLOR_PRIMARY)
            add_inline_markdown(p, content, size_pt=10.5, color=COLOR_TEXT)
            i += 1
            continue

        # 9. Regular paragraph
        p = doc.add_paragraph()
        add_inline_markdown(p, line.strip(), size_pt=10.5, color=COLOR_TEXT)
        i += 1

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(docx_path))
    return docx_path


def main():
    parser = argparse.ArgumentParser(description="Convert Markdown files to publication-grade Word (.docx).")
    parser.add_argument("inputs", nargs="+", help="Markdown file(s) or directory(ies) to convert.")
    parser.add_argument("--recursive", "-r", action="store_true", help="Recursively convert .md files in directories.")
    parser.add_argument("--exclude", nargs="*", default=["INDEX.md"], help="Filenames to skip in directory mode.")
    args = parser.parse_args()

    md_files: List[Path] = []
    exclude_set = set(args.exclude)
    for raw in args.inputs:
        p = Path(raw).expanduser().resolve()
        if p.is_file() and p.suffix.lower() == ".md":
            md_files.append(p)
        elif p.is_dir():
            pattern = "**/*.md" if args.recursive else "*.md"
            for f in sorted(p.glob(pattern)):
                if f.name not in exclude_set:
                    md_files.append(f)

    if not md_files:
        print("No Markdown files found.", file=sys.stderr)
        sys.exit(1)

    for md_file in md_files:
        out = convert_markdown_to_docx(md_file)
        print(f"Exported: {out}")

    print(f"Done. Exported {len(md_files)} Word document(s).")


if __name__ == "__main__":
    main()

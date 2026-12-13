---
name: scholar-deep-dive
description: >
  End-to-end multi-agent workflow to retrieve a scholar's corresponding-author
  publications via OpenAlex, download open-access PDFs with unified naming,
  parse PDFs into text/tables/legends (with on-demand figure PNG extraction),
  build a local scholar-rag-mcp KB, run decoupled parallel Reader & Methods-Coder
  subagents, optionally map global collaborators and competitors, synthesize
  research trajectories, and export reports to Markdown and Word (.docx). Use
  when the user asks to systematically analyze a researcher's publications,
  research trajectory, experimental protocols, methods code, and academic landscape.
---

# Scholar Deep-Dive Workflow Skill

A standardized, modular 6-phase multi-agent pipeline for exhaustive scholarly analysis of any Principal Investigator (PI) over a specified time window.

## Orchestration & Model Tiering Architecture

- **Main Agent (Pure Orchestrator)**: Only confirms user inputs, invokes `run_workflow` with `templates/reading_workflow.py`, verifies outputs, and reports to the user. Does **not** run heavy Phase 1–3/5/6b commands directly in the main context.
- **Tiered Subagents** (all launched via `run_workflow` with `type_name="self"`, granting full independent access to MCPs, plugins, and skills; subagents never communicate directly with each other):
  - **Lightweight Subagents (`light_model="flash_lite"`, default)**: Phase 1 (Discovery/Download/Naming), Phase 2 (PDF Parsing), Phase 3 (RAG KB Build), Phase 5 (Optional Network), and Phase 6b (`INDEX.md` + Word Export).
  - **Strong Subagents (`model="inherit"`, inheriting the main model)**:
    - **Phase 4a `Reader Agent`**: Academic deep reading (`papers/<slug>_reading.md`).
    - **Phase 4b `Coder Agent`**: Methods-to-code reconstruction (`methods_code/<slug>_methods.md`).
    - **Phase 6a `Research Synthesizer`**: Cross-paper research trajectory synthesis (`reports/<scholar_slug>_<year_range>_research_synthesis.md`).

## Inputs & Optional Flags to Confirm with User
1. **Target Scholar**: Name, affiliation (for OpenAlex disambiguation), domain, and authorship filter (default: `corresponding author`).
2. **Time Window**: e.g., `2021-2026`.
3. **Output Root Directory**: e.g., `~/<scholar_slug>/` with `publications/` (raw PDFs) and `analysis/` (`processed/`, `papers/`, `methods_code/`, `network/`, `reports/`).
4. **Optional Feature Flags** (both default to `false` for speed and cost efficiency):
   - `extract_figures` (`false` by default): When `false`, Phase 2 extracts **pure text + tables + figure legends** only via `scripts/parse_pdf_text.py` (no PNG rendering). Set to `true` only if full upfront PNG extraction via `paper-processing` is requested.
   - `include_network` (`false` by default): When `false`, Phase 5 (Global Collaborator & Competitor Network) is skipped. Set to `true` only when the user explicitly requests collaborator/competitor landscape analysis.
5. **Execution Mode**: Run **full batch parallel processing** directly by default via `run_workflow(ScriptPath=".../templates/reading_workflow.py", Args={...})`.

## Modular 6-Phase Pipeline
- **Phase 1 (Discovery, Download & Unified Naming — `flash_lite`)**: `literature-search-openalex` + `paper-finder`. PDFs are named `<YEAR>_<JournalShort>_<CleanSlug>.pdf` immediately at download time and indexed in `analysis/manifest.json`.
- **Phase 2 (PDF Parsing — `flash_lite`)**:
  - Default (`extract_figures=false`): `uv run scripts/parse_pdf_text.py` (PyMuPDF text + tables + figure-page index, zero PNGs).
  - Full-figure mode (`extract_figures=true`): `paper-processing` (`process_paper.py`).
  - Never read raw `.pdf` files directly with `read_file`.
- **Phase 3 (Local RAG Knowledge Base — `flash_lite`)**: `scholar-rag-mcp` (`create_kb` / `add_document` under `<scholar_slug>`).
- **Phase 4 (Decoupled Parallel Reading & Code — `inherit`, batches of 6)**:
  - **4a `Reader Agent`**: Reads full `<slug>.txt` directly via `read_file` (never via RAG) and writes `analysis/papers/<slug>_reading.md`.
  - **4b `Coder Agent`**: Reads `<slug>.txt` directly via `read_file` and writes `analysis/methods_code/<slug>_methods.md`.
- **Phase 5 (On-Demand Author Network — `flash_lite`, only if `include_network=true`)**: `literature-search-openalex` + `scripts/build_network.py`.
- **Phase 6 (Synthesis & Single-Point Export)**:
  - **6a `Research Synthesizer` (`inherit`)**: Synthesizes all `papers/*_reading.md` (plus network report if present, and optional `scholar-rag-mcp` cross-paper checks) into `analysis/reports/<scholar_slug>_<year_range>_research_synthesis.md`.
  - **6b `Exporter` (`flash_lite`)**: Single-point writes `analysis/INDEX.md` and exports publication-grade `.docx` via `uv run scripts/export_docx.py` (native Word tables, bold/italic/superscripts, Chinese+English typography, zero raw Markdown/LaTeX leakage).

## On-Demand Figure Inspection & `scholar-rag-mcp` Usage Rules
1. **On-Demand Figure Extraction**:
   - During deep reading or follow-up Q&A, if the user asks about a specific figure (e.g., *"帮我看看 Fig. 3b 怎么回事"*), check `paper_manifest.json` for the figure's page number, render only that page at 300 PPI:
     ```bash
     uv run ~/.gemini/config/skills/scholar-deep-dive/scripts/extract_figure.py \
       --pdf /path/to/<slug>.pdf --pages <PAGE_NUM> --dpi 300 --out-dir /path/to/analysis/processed/<slug>
     ```
     Then inspect the rendered PNG with `read_file`.
2. **When to Use `scholar-rag-mcp` vs. `.txt`**:
   - **Single-paper deep reading (Phase 4)**: Always `read_file` on the full `<slug>.txt` for 100% lossless coverage; do **not** use RAG.
   - **Cross-paper synthesis (Phase 6a)**: Read `papers/*_reading.md` as primary input; optionally call `scholar-rag-mcp` (`search_chunks`) to cross-verify specific parameters or terminology across papers.
   - **Cross-paper Follow-up Q&A (New Conversation)**: Recommend opening a new conversation pointed at `~/<scholar_slug>/`. For questions spanning multiple papers (e.g., *"Which papers in 2021–2026 used scRNA-seq and how did parameters evolve?"*), call `list_kbs` → `search_chunks` / `search_documents` on `<scholar_slug>`, then `read_file` on specific `.txt` or on-demand Figure PNGs if deeper detail is needed.

## Strict Conventions
1. **Unified Naming from Phase 1**: `<YEAR>_<JournalShort>_<CleanSlug>` across PDFs, `processed/<slug>/`, `papers/<slug>_reading.md(.docx)`, and `methods_code/<slug>_methods.md`.
2. **Concurrency Safety**: Concurrent subagents (`Reader` / `Coder`) write strictly to their own `<slug>` file paths and never append to shared files. Aggregated files (`manifest.json`, `INDEX.md`, synthesis report) are always written by a single designated agent.
3. **Zero Fabrication**: Every quantitative metric, sample size, software version, and parameter must come verbatim from `.txt` or verified Figure PNGs. Mark verbatim parameters with `# from paper` and user inputs with `# placeholder`.

## Bundled Assets
- `scripts/parse_pdf_text.py`: Fast PEP 723 PyMuPDF script for text + tables + figure-page indexing (no PNG rendering).
- `scripts/extract_figure.py`: On-demand PEP 723 script to render specific PDF pages to 300 PPI PNGs.
- `scripts/build_network.py`: Parameterized script to build collaborator/competitor tables and interactive HTML network from OpenAlex JSON exports.
- `scripts/export_docx.py`: Deterministic PEP 723 `python-docx` exporter that converts Markdown reports into publication-grade `.docx` with native Word tables, smart column widths, inline bold/italic/math formatting, and zero raw Markdown/LaTeX leakage.
- `templates/reading_workflow.py`: Parameterized full-pipeline `run_workflow` script with tiered models, decoupled Phase 4 Reader/Coder agents, and optional Phase 2 figures / Phase 5 network.

---
name: scholar-deep-dive
description: >
  End-to-end multi-agent workflow to retrieve a scholar's papers via OpenAlex,
  download open-access PDFs with unified naming, parse clean article/methods/
  tables/references sections, run a digest-first pipeline with optional Top-K
  deep reading, conditional methods-to-code reconstruction, optional RAG and
  author-network analysis, and synthesize research trajectories into Markdown
  and Word (.docx). Use when the user asks to systematically analyze a
  researcher's publications, research trajectory, experimental protocols,
  methods code, or academic landscape.
---

# Scholar Deep-Dive Workflow Skill

A standardized, modular 6-phase pipeline for scholarly analysis of a Principal Investigator (PI) over a specified time window. It supports a default **standard** mode for lower strong-model cost and an opt-in **deep** mode for exhaustive reading.

## Orchestration & Model Tiering

- **Main Agent (Pure Orchestrator)**: Confirms inputs, optionally defines a minimal Phase 4 worker, invokes `run_workflow` with `templates/reading_workflow.py`, verifies outputs, and reports results. It does not run heavy Phase 1–3/5/6b commands in the main context.
- **Subagents** are launched by `run_workflow`. `type_name="self"` is the default. For Phase 4/6a, define a minimal worker before calling `run_workflow`:

  ```text
  define_subagent(Name="scholar_paper_worker",
                  EnableMCPTools=False,
                  EnableSubagentTools=False,
                  EnableWriteTools=True)
  ```

  Then pass `phase4_agent_type="scholar_paper_worker"`. This only reduces injected tool/skill overhead; it does not change model context.
- **Lightweight subagents (`flash_lite`)**: Phase 1 (Discovery), Phase 2 (Parsing), Phase 3 (optional RAG build), Phase 4a (Digest), Phase 5 (optional Network), Phase 6b (Export), and optional synthesis map steps.
- **Strong subagents (`inherit`)**: Phase 4b Reader, Phase 4c Coder, and Phase 6a Synthesizer.

## Inputs & Flags to Confirm

1. **Target Scholar**: Name, affiliation, domain, authorship filter (default: corresponding author).
2. **Time Window**: e.g. `2021-2026`.
3. **Output Root Directory**: e.g. `~/<scholar_slug>/`.
4. **Mode**: `standard` (default) or `deep`.
   - `standard`: all papers get a lightweight digest; only Top-K papers get strong-model deep reading; Coder runs conditionally on selected computational papers.
   - `deep`: all papers get strong-model deep reading using the full article (Methods + Results + appendices), with complete figure/table coverage. This is the exhaustive mode and is intentionally more expensive.
   - Report depth: `standard` targets 1,800–2,500 Chinese characters per reading; `deep` targets 4,000–8,000 characters and restores the full experimental/figure/table requirements.
5. **Top-K**: `top_k_deep` (default 5) and/or explicit `deep_slugs`. The default is a year-diverse selection; confirm this with the user because it changes which papers get full treatment.
6. **Coder**: `enable_coder` = `auto` (default), `always`, or `never`. `auto` requires a parser Methods hint or a digest indication, AND a reliable Methods/availability section. If Methods extraction is uncertain, Coder is skipped unless the user forces it.
7. **RAG**: `enable_rag=false` by default. Enable only for later cross-paper Q&A; Phase 4 deep reading never uses RAG.
8. **Figures**: `extract_figures=false` by default. When true, `paper-processing` runs first and the section parser runs afterward to merge and retain figure metadata.
9. **Network**: `include_network=false` by default. When true, Phase 5 generates the network report and Phase 6a includes a collaborator/competitor section.
10. **Synthesis**: `synthesis_mode=auto` (default), `single`, or `hierarchical`; `synthesis_group_size=10`; `synthesis_budget_tokens=80000`. Auto uses grouped summaries only when input exceeds the budget. It uses all selected deep-reading reports.
11. **Resume**: `force_rerun=false` by default. State is stored per artifact with input hashes, prompt versions, and model names. Existing outputs with matching state are reused; stale/invalid outputs are not silently accepted.

Note: `usage_stats.json` records **estimates** from prompt text and input files. It does not include runtime system prompts, tool/skill catalogs, schemas, or reasoning tokens. Do not present it as billing truth or as a guaranteed percentage saving.

## Modular 6-Phase Pipeline

- **Phase 1 (Discovery, Download & Naming — `flash_lite`)**: OpenAlex + `paper-finder`. Writes `analysis/discovery.json`; the workflow merges discovery with existing `manifest.json` by slug while preserving artifact state. PDFs are named `<YEAR>_<JournalShort>_<CleanSlug>.pdf`.
- **Phase 2 (PDF Parsing — `flash_lite`)**:
  - Default (`extract_figures=false`): `uv run scripts/parse_pdf_text.py`.
  - Full-figure mode: `paper-processing` followed by `parse_pdf_text.py` so section files and the computational hint are still available.
  - Outputs: `<slug>.txt` (clean article containing Methods, Results, and appendices; references removed), `_methods.txt`, `_tables.txt`, `_references.txt`, `_appendix.txt`, and `paper_manifest.json`. `_main.txt` is deprecated and is not the primary reading input.
  - Never read raw `.pdf` files directly with `read_file`.
- **Phase 3 (Local RAG KB — opt-in)**: `scholar-rag-mcp` build only when requested.
- **Phase 4 (Digest-first Reading & Conditional Code)**:
  - **4a Digest (all papers — light model)**: reads the clean article, optionally checks tables for quantitative evidence, and writes `<slug>_digest.json`.
  - **4b Reader (strong model)**: reads the full clean article **and tables**, including Methods. `standard` runs Top-K; `deep` runs all papers. Both write `papers/<slug>_reading.md`. Detailed experimental design, figures/tables, and conclusions are required.
  - **4c Coder (strong model, conditional)**: reads only `_methods.txt` (and Methods-related tables) and writes `methods_code/<slug>_methods.md`. Coder does not read the full article unless the user forces `enable_coder=always` after a failed Methods split.
- **Phase 5 (On-Demand Author Network — `flash_lite`)**: OpenAlex + `scripts/build_network.py`.
- **Phase 6 (Synthesis & Export)**:
  - **6a Synthesizer (`inherit`)**: digest-first synthesis. Reads all digests plus **all selected** deep reports. If input exceeds the budget and `synthesis_mode=auto`, it first builds chronological group summaries, then synthesizes from those. If `include_network=true` and the report exists, it includes a network section.
  - **6b Exporter (`flash_lite`)**: writes `INDEX.md` and runs `scripts/export_docx.py` for publication-ready `.docx` files.

## On-Demand Figures & RAG Rules

1. **Figure extraction**: During reading or follow-up Q&A, check `paper_manifest.json` for the figure page and render only that page at 300 PPI with `scripts/extract_figure.py`, then inspect the PNG.
2. **RAG vs article text**:
   - **Single-paper deep reading (Phase 4)**: read `<slug>.txt`; do not use RAG.
   - **Synthesis (Phase 6a)**: digests + selected reading reports are primary. RAG cross-checks are optional.
   - **Follow-up Q&A**: recommend a new conversation pointed at `~/<scholar_slug>/`; use `list_kbs` → `search_chunks` / `search_documents`, then read specific files or on-demand figures.

## Strict Conventions

1. **Unified naming**: `<YEAR>_<JournalShort>_<CleanSlug>` across PDFs, processed directories, readings, digests, and method reports.
2. **Reading scope**: `<slug>.txt` is the canonical article. Never drop Methods, Results, or appendices from the reading input; appendices after References must remain available.
3. **Zero fabrication**: quantitative metrics, sample sizes, software versions, and parameters must come verbatim from article text, tables, or verified figure images. Mark paper parameters with `# from paper` and user inputs with `# placeholder`.
4. **Concurrency safety**: concurrent agents write only their own per-paper output paths; aggregated files are written by a single agent.
5. **State honesty**: only mark an artifact done after schema/structure validation and input hashing. Do not claim token savings without measurement.

## Bundled Assets

- `scripts/parse_pdf_text.py`: text/table extraction, section splitting, reference stripping, appendix retention, and computational-method hints.
- `scripts/workflow_helpers.py`: pure helpers for Top-K selection, hashing, state migration, validation, and synthesis grouping.
- `scripts/extract_figure.py`: on-demand page rendering.
- `scripts/build_network.py`: collaborator/competitor tables and HTML network.
- `scripts/export_docx.py`: deterministic Markdown → Word exporter.
- `templates/reading_workflow.py`: workflow orchestration with standard/deep modes, digest-first synthesis, resumable state, and telemetry.
- `tests/`: unit tests for section splitting, selection, state, and validation.

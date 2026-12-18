"""Digest-first parameterized pipeline template for scholar-deep-dive.

Expected `args` keys:
- scholar_name, affiliation, domain, year_range, root_dir (required)
- mode: "standard" (default) or "deep"
- top_k_deep (default 5), deep_slugs (list), enable_coder: auto|always|never
- enable_rag (default false), extract_figures (default false), include_network (default false)
- synthesis_mode: auto|single|hierarchical, synthesis_group_size (default 10),
  synthesis_budget_tokens (default 80000), synthesis_map_model
- force_rerun (default false), batch_size (default 4)
- phase4_agent_type (default "self"); define a minimal worker before calling if desired
- light_model, digest_model, reader_model, coder_model, synth_model, skip_phases, skill_dir

The canonical reading input is `<slug>.txt` (Methods + Results + appendices, references
removed). `_main.txt` is retained only for backward compatibility. Per-artifact state is
stored in `manifest.json` and includes input hashes, prompt versions, and models.
"""

import json
import sys
import time
from pathlib import Path

SCHOLAR_NAME = args["scholar_name"]
AFFILIATION = args.get("affiliation", "")
DOMAIN = args.get("domain", "the target scientific discipline")
YEAR_RANGE = args.get("year_range", "")
ROOT = Path(args["root_dir"]).expanduser().resolve()
PUB_DIR = ROOT / "publications"
BASE = ROOT / "analysis"
MANIFEST_PATH = BASE / "manifest.json"
USAGE_PATH = BASE / "usage_stats.json"

AUTHORSHIP_FILTER = args.get("authorship_filter", "corresponding author")
MODE = args.get("mode", "standard").lower()  # "standard" | "deep"
TOP_K_DEEP = int(args.get("top_k_deep", 5))
_raw_deep_slugs = args.get("deep_slugs", [])
DEEP_SLUGS = {_raw_deep_slugs} if isinstance(_raw_deep_slugs, str) else set(_raw_deep_slugs)
EXTRACT_FIGURES = bool(args.get("extract_figures", False))
INCLUDE_NETWORK = bool(args.get("include_network", False))
ENABLE_RAG = bool(args.get("enable_rag", False))
ENABLE_CODER = args.get("enable_coder", "auto").lower()  # "auto" | "always" | "never"
FORCE_RERUN = bool(args.get("force_rerun", False))
BATCH_SIZE = int(args.get("batch_size", 4))

LIGHT_MODEL = args.get("light_model", "flash_lite")
DIGEST_MODEL = args.get("digest_model", "flash_lite")
READER_MODEL = args.get("reader_model", "inherit")
CODER_MODEL = args.get("coder_model", "inherit")
SYNTH_MODEL = args.get("synth_model", "inherit")
SYNTHESIS_MODE = str(args.get("synthesis_mode", "auto")).lower()  # auto | single | hierarchical
SYNTHESIS_GROUP_SIZE = int(args.get("synthesis_group_size", 10))
SYNTHESIS_MAP_MODEL = args.get("synthesis_map_model", LIGHT_MODEL)
SYNTHESIS_BUDGET_TOKENS = int(args.get("synthesis_budget_tokens", 80000))
PHASE4_AGENT_TYPE = args.get("phase4_agent_type", "self")
SKIP_PHASES = set(args.get("skip_phases", []))

SKILL_DIR = Path(
    args.get("skill_dir", "~/.gemini/config/skills/scholar-deep-dive")
).expanduser().resolve()

sys.path.insert(0, str(SKILL_DIR / "scripts"))
from workflow_helpers import (  # noqa: E402
    CODER_PROMPT_VERSION,
    DIGEST_PROMPT_VERSION,
    READER_PROMPT_VERSION,
    REPORT_SECTIONS,
    artifact_is_fresh,
    backup_existing_output,
    estimate_file_tokens,
    estimate_text_tokens,
    group_for_synthesis,
    hash_files,
    mark_artifact,
    merge_discovery,
    migrate_artifact_state,
    normalize_digest,
    read_json_file,
    select_deep_slugs as select_deep_targets,
    validate_digest,
    validate_markdown_report,
    write_json,
)

SCHOLAR_SLUG = "".join(c if c.isalnum() else "_" for c in SCHOLAR_NAME.lower()).strip("_")

for sub in (PUB_DIR, BASE / "processed", BASE / "papers", BASE / "methods_code", BASE / "network", BASE / "reports"):
    sub.mkdir(parents=True, exist_ok=True)


USAGE = {
    "scholar": SCHOLAR_NAME,
    "mode": MODE,
    "top_k_deep": TOP_K_DEEP,
    "enable_rag": ENABLE_RAG,
    "enable_coder": ENABLE_CODER,
    "synthesis_mode": SYNTHESIS_MODE,
    "phase4_agent_type": PHASE4_AGENT_TYPE,
    "run_id": time.strftime("%Y%m%dT%H%M%S"),
    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    "events": [],
    "skipped": {"digest": 0, "reader": 0, "coder": 0},
    "measurement_scope": (
        "estimated from prompt text plus input files; not runtime billing usage. "
        "System prompts, tool definitions, schema, reasoning tokens and subagent "
        "catalog overhead are not included."
    ),
}


def record_usage(
    phase_name: str,
    role: str,
    model: str,
    slug: str,
    prompt_text: str,
    input_files: list[Path | str | None],
    output_path: Path | str | None,
    elapsed_s: float,
    agent_type: str,
):
    USAGE["events"].append(
        {
            "phase": phase_name,
            "role": role,
            "model": model,
            "slug": slug,
            "agent_type": agent_type,
            "est_input_file_tokens": sum(estimate_file_tokens(p) for p in input_files),
            "est_prompt_tokens": estimate_text_tokens(prompt_text),
            "est_output_tokens": estimate_file_tokens(output_path),
            "input_measurement": "estimated_files_plus_prompt",
            "elapsed_s": round(elapsed_s, 2),
        }
    )


def save_usage(final: bool = False):
    USAGE["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    USAGE["totals"] = {
        "est_input_file_tokens": sum(e["est_input_file_tokens"] for e in USAGE["events"]),
        "est_prompt_tokens": sum(e["est_prompt_tokens"] for e in USAGE["events"]),
        "est_output_tokens": sum(e["est_output_tokens"] for e in USAGE["events"]),
        "agent_calls": len(USAGE["events"]),
    }
    USAGE_PATH.write_text(json.dumps(USAGE, ensure_ascii=False, indent=2), encoding="utf-8")
    if final:
        with (BASE / "usage_stats.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(USAGE, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Phase 1: Discovery, Download & Unified Naming (Lightweight Subagent)
# ---------------------------------------------------------------------------
EXISTING_ITEMS: list[dict] = []
if MANIFEST_PATH.exists():
    try:
        loaded = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            EXISTING_ITEMS = loaded
    except Exception:
        EXISTING_ITEMS = []

DISCOVERY_PATH = BASE / "discovery.json"

if 1 not in SKIP_PHASES:
    phase(f"Phase 1: Discovery, Download & Unified Naming ({SCHOLAR_NAME})")
    t0 = time.time()
    p1_prompt = f"""你是文献检索与下载执行助手。请独立调用 `literature-search-openalex` 和 `paper-finder` skill 完成以下任务：

- 目标学者：{SCHOLAR_NAME} ({AFFILIATION})
- 署名过滤：{AUTHORSHIP_FILTER}
- 时间窗口：{YEAR_RANGE}
- PDF 输出目录：{PUB_DIR}
- 发现结果输出路径：{DISCOVERY_PATH}

### 工作要求
1. 通过 OpenAlex 消歧定位目标学者并拉取时间窗口内符合署名条件的全部论文元数据，将原始 JSON 保存到 `{BASE / 'network' / 'author_works.json'}`。
2. 使用 `paper-finder` 下载开放获取 PDF，并在**下载落盘阶段直接统一命名**为：
   `{PUB_DIR}/<YEAR>_<JournalShort>_<CleanSlug>.pdf`
3. 将发现结果写入 `{DISCOVERY_PATH}`（JSON 数组），每篇论文包含字段：
   `slug`（不含 `.pdf` 后缀的统一文件名）、`title`、`year`、`journal`、`doi`、`pdf_path`、`out_dir`（固定为 `{BASE / 'processed'}/<slug>`）。
4. 不要覆盖现有 `{MANIFEST_PATH}`；工作流会把发现结果与已有论文状态合并。

完成后调用 `finish` 返回已下载论文数量与发现结果路径摘要。
"""
    p1_res = await agent(
        p1_prompt,
        schema={"type": "string"},
        role="Phase 1: Discovery & Download",
        type_name="self",
        model=LIGHT_MODEL,
    )
    record_usage(
        "phase1", "discovery", LIGHT_MODEL, "*", p1_prompt, [], None,
        time.time() - t0, "self",
    )
    if DISCOVERY_PATH.exists():
        discovered = json.loads(DISCOVERY_PATH.read_text(encoding="utf-8"))
    elif MANIFEST_PATH.exists():
        discovered = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    else:
        raise FileNotFoundError(
            f"Phase 1 did not write {DISCOVERY_PATH} or {MANIFEST_PATH}"
        )
    if not isinstance(discovered, list):
        raise ValueError(f"{DISCOVERY_PATH} must contain a JSON array")
    ITEMS = merge_discovery(EXISTING_ITEMS, discovered)
    write_json(MANIFEST_PATH, ITEMS)
    log("Phase 1 completed:", p1_res)


# ---------------------------------------------------------------------------
# Phase 2: PDF Parsing (Sectioned Text + Deduplicated Tables, No PNGs by default)
# ---------------------------------------------------------------------------
if 2 not in SKIP_PHASES:
    mode_label = "Full PNG + Text (paper-processing)" if EXTRACT_FIGURES else "Sectioned Text + Deduplicated Tables (PyMuPDF)"
    phase(f"Phase 2: PDF Parsing [{mode_label}]")
    t0 = time.time()
    if EXTRACT_FIGURES:
        p2_cmd_hint = (
            f"请先对 `{MANIFEST_PATH}` 中的每篇 PDF 调用 `paper-processing` skill 的 `process_paper.py`，"
            f"将结果输出到各自的 `out_dir`（包含 `.txt`、`paper_manifest.json` 与高清 Figure PNG）；"
            f"然后再执行\n"
            f"`uv run {SKILL_DIR / 'scripts' / 'parse_pdf_text.py'} --input-dir {PUB_DIR} --output-root {BASE / 'processed'}`，"
            f"由解析器补齐 `_methods.txt`、计算 Methods 提示并合并 manifest，保留已提取的 Figure 信息。"
        )
    else:
        p2_cmd_hint = (
            f"请执行轻量分节解析脚本（保留完整正文、剥离参考文献、单独输出 Methods 和表格）：\n"
            f"`uv run {SKILL_DIR / 'scripts' / 'parse_pdf_text.py'} --input-dir {PUB_DIR} --output-root {BASE / 'processed'}`\n"
            f"解析完成后确认每篇论文的 `paper_manifest.json`、`<slug>.txt` 和 `<slug>_methods.txt` 均已生成。"
        )
    p2_prompt = f"""你是 PDF 解析执行助手。请完成 Phase 2 文献解析任务：

{p2_cmd_hint}

注意：切勿直接用 read_file 打开原始 `.pdf` 文件。完成后调用 `finish` 返回解析成功/失败篇数摘要。
"""
    p2_res = await agent(
        p2_prompt,
        schema={"type": "string"},
        role="Phase 2: PDF Parser",
        type_name="self",
        model=LIGHT_MODEL,
    )
    record_usage(
        "phase2", "parser", LIGHT_MODEL, "*", p2_prompt, [], None,
        time.time() - t0, "self",
    )
    log("Phase 2 completed:", p2_res)


# ---------------------------------------------------------------------------
# Phase 3: Local RAG Knowledge Base (Opt-in: enable_rag=True)
# ---------------------------------------------------------------------------
if ENABLE_RAG and 3 not in SKIP_PHASES:
    phase(f"Phase 3: Build scholar-rag-mcp KB ({SCHOLAR_SLUG})")
    t0 = time.time()
    p3_prompt = f"""你是知识库构建助手。请独立调用 `scholar-rag-mcp` 工具完成以下任务：

- 知识库名称：`{SCHOLAR_SLUG}`
- 待入库文献目录：`{PUB_DIR}`
- 文献清单：`{MANIFEST_PATH}`

### 工作要求
1. 调用 `list_kbs` 检查 `{SCHOLAR_SLUG}` 是否已存在；若不存在则调用 `create_kb` 创建。
2. 调用 `add_document` 将 `{MANIFEST_PATH}` 中成功下载的文献逐篇入库，保留统一的 `<slug>` 标识。
3. 完成后调用 `finish` 返回知识库名称与入库文档总数。
"""
    p3_res = await agent(
        p3_prompt,
        schema={"type": "string"},
        role="Phase 3: RAG KB Builder",
        type_name="self",
        model=LIGHT_MODEL,
    )
    record_usage(
        "phase3", "rag_builder", LIGHT_MODEL, "*", p3_prompt, [], None,
        time.time() - t0, "self",
    )
    log("Phase 3 completed:", p3_res)


# ---------------------------------------------------------------------------
# Load manifest and migrate legacy per-paper statuses
# ---------------------------------------------------------------------------
if "ITEMS" not in globals():
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        ITEMS = json.load(f)


def save_manifest():
    MANIFEST_PATH.write_text(json.dumps(ITEMS, ensure_ascii=False, indent=2), encoding="utf-8")


def load_paper_manifest(item: dict) -> dict:
    pm_path = Path(item["out_dir"]) / "paper_manifest.json"
    if pm_path.exists():
        try:
            return json.loads(pm_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


for item in ITEMS:
    migrate_artifact_state(item)

save_manifest()


def resolve_paper_paths(item: dict) -> dict:
    slug = item["slug"]
    out_dir = Path(item["out_dir"])
    pm = load_paper_manifest(item)
    article_txt = (
        Path(pm["article_txt_path"]) if pm.get("article_txt_path")
        else Path(pm["txt_path"]) if pm.get("txt_path")
        else out_dir / f"{slug}.txt"
    )
    if not article_txt.exists():
        legacy_txt = (
            Path(pm["txt_path"]) if pm.get("txt_path") else out_dir / f"{slug}.txt"
        )
        if legacy_txt.exists():
            article_txt = legacy_txt
    methods_txt = Path(pm["methods_txt_path"]) if pm.get("methods_txt_path") else out_dir / f"{slug}_methods.txt"
    tables_txt = Path(pm["tables_txt_path"]) if pm.get("tables_txt_path") else out_dir / f"{slug}_tables.txt"
    return {
        "article_txt": str(article_txt),
        "methods_txt": str(methods_txt) if methods_txt.exists() and methods_txt.stat().st_size > 50 else "",
        "tables_txt": str(tables_txt) if tables_txt.exists() and tables_txt.stat().st_size > 20 else "",
        "appendix_txt": pm.get("appendix_txt_path") or "",
        "paper_manifest": str(out_dir / "paper_manifest.json"),
        "digest_path": str(BASE / "papers" / f"{slug}_digest.json"),
        "reading_path": str(BASE / "papers" / f"{slug}_reading.md"),
        "methods_path": str(BASE / "methods_code" / f"{slug}_methods.md"),
        "has_comp_hint": bool(pm.get("has_computational_methods_hint", False)),
        "methods_scope": str(pm.get("methods_scope", "none")),
    }


DIGEST_SCHEMA = {
    "type": "object",
    "properties": {
        "slug": {"type": "string"},
        "one_line_breakthrough": {"type": "string"},
        "key_methods_or_models": {"type": "array", "items": {"type": "string"}},
        "study_system_or_dataset": {"type": "string"},
        "key_quantitative_results": {"type": "string"},
        "is_review": {"type": "boolean"},
        "has_computational_methods": {"type": "boolean"},
        "code_or_data_available": {"type": "string"},
    },
    "required": [
        "slug",
        "one_line_breakthrough",
        "key_methods_or_models",
        "study_system_or_dataset",
        "key_quantitative_results",
        "is_review",
        "has_computational_methods",
    ],
}

READER_SCHEMA = {
    "type": "object",
    "properties": {
        "slug": {"type": "string"},
        "reading_path": {"type": "string"},
        "one_line_summary": {"type": "string"},
    },
    "required": ["slug", "reading_path", "one_line_summary"],
}

CODER_SCHEMA = {
    "type": "object",
    "properties": {
        "slug": {"type": "string"},
        "methods_path": {"type": "string"},
        "has_computational_methods": {"type": "boolean"},
    },
    "required": ["slug", "methods_path", "has_computational_methods"],
}


def build_digest_prompt(item: dict, paths: dict, retry_note: str = "") -> str:
    tables_clause = (
        f"- 表格文件（必要时核对定量结果）：{paths['tables_txt']}\n"
        if paths["tables_txt"] else ""
    )
    return f"""你是 {DOMAIN} 领域的文献速读专家。请阅读论文全文并生成精简结构化摘要（严格控制在 200–400 tokens，绝不编造数据）：

- 学者：{SCHOLAR_NAME} ({AFFILIATION})
- 标题：{item['title']}（{item.get('year', '')}, {item.get('journal', '')}）
- 完整正文路径：{paths['article_txt']}（已剔除参考文献，仍包含 Methods、Results 和附录）
{tables_clause}- 仅写入输出路径：{paths['digest_path']}

### 要求
1. 用 `read_file` 完整阅读 `{paths['article_txt']}`；如果正文提到关键定量结果但表格数据不在正文中，再读取表格文件。
2. 将严格符合 schema 的 JSON 写入 `{paths['digest_path']}`，同时通过 `finish` 返回该 JSON。
3. 所有研究对象、方法名、样本量、定量指标必须来自原文，严禁编造；无法确认时在字段中明确写“原文未说明”。
4. `has_computational_methods` 只判断是否存在计算方法、统计建模、脚本/代码/数据库分析或公开代码链接，不因湿实验使用仪器软件而自动设为 true。
{retry_note}
"""


def build_reader_prompt(item: dict, paths: dict, retry_note: str = "") -> str:
    tables_clause = (
        f"- 表格文件：{paths['tables_txt']}（必须读取并核对关键定量结果）"
        if paths["tables_txt"]
        else "- 表格文件：无独立表格"
    )
    if MODE == "deep":
        depth = """### 输出要求（deep：完整深读）
2. 报告写 4,000–8,000 中文字，不要压缩成摘要。必须覆盖：
   - `# 标题与元信息`（期刊、年份、DOI、核心科学问题、一句话突破）
   - `## 1. 研究背景与核心思路`
   - `## 2. 完整实验方案与分步骤拆解`（材料、样本、实验/测序/表征、对照、关键参数和样本量）
   - `## 3. Figures 逐图深度解读`（主图及所有主要 Panel；只依据正文、图注和表格，不伪造图片细节）
   - `## 4. Tables 逐表解读`（覆盖主要表格；无独立表格则汇总关键定量数据）
   - `## 5. 核心结论、局限性与启发`
3. 明确区分论文直接证据、作者主张和你的推断；关键定量结论至少给出图表或章节定位。"""
    else:
        depth = """### 输出要求（standard：精炼深读）
2. 报告写 1,800–2,500 中文字（硬上限 3,000 字），提炼核心机制与关键定量证据，不要逐 Panel 写流水账。必须包含：
   - `# 标题与元信息`（期刊、年份、DOI、核心科学问题、一句话突破）
   - `## 1. 研究背景与核心思路`
   - `## 2. 关键实验设计与核心发现`（整合 Methods、主要 Figures & Tables 的核心定量证据）
   - `## 3. 核心结论、局限性与启发`
3. 明确区分论文直接证据、作者主张和你的推断；关键定量结论给出图表或章节定位。"""

    return f"""你是 {DOMAIN} 领域的资深学术精读专家。请对以下论文进行{MODE}模式深度精读（只写精读报告，不写 Methods 代码）：

- 通讯作者：{SCHOLAR_NAME} ({AFFILIATION})
- 论文标题：{item['title']}（{item.get('year', '')}, {item.get('journal', '')}）
- 完整正文（含 Methods、Results 和附录）：{paths['article_txt']}
{tables_clause}
- 输出路径（仅写此文件）：{paths['reading_path']}

### 工作要求
1. 使用 `read_file` 读取完整正文和（若有）表格文件，绝不编造原文不存在的数据；不要跳过 Methods。
{depth}
4. **学术排版规范**：基因/拉丁学名斜体、蛋白名正体；中文正文不要对基因/蛋白/软件名滥用反引号；简单统计值用规范 Unicode（如 P < 0.01、t₁/₂ ≈ 0.7 s）。
{retry_note}

完成后调用 `finish` 返回 JSON。
"""


def build_coder_prompt(item: dict, paths: dict, retry_note: str = "") -> str:
    warning = (
        "\n注意：当前 Methods 识别不够确定，只能依据下列片段；如果无法确认参数，请明确写“无法确认”，不要补造。\n"
        if paths["methods_scope"] == "fallback" else ""
    )
    return f"""你是 {DOMAIN} 领域的计算方法与代码还原专家。请仅针对 Methods 片段还原计算流程：

- 论文标题：{item['title']}
- Methods 片段路径：{paths['methods_txt']}
- 表格文件：{paths['tables_txt'] or '无'}
- 输出路径（仅写此文件）：{paths['methods_path']}
{warning}

### 工作要求
1. 优先仅用 `read_file` 读取 `{paths['methods_txt']}` 和 Methods 相关表格，不主动读取全文；绝不编造软件版本或参数。
2. 将还原结果写入 `{paths['methods_path']}`（≤ 2,500 字）：
   - `# Methods 计算与分析流程还原`
   - `## 1. 代码与数据可用性`（GitHub/Zenodo/Accession）
   - `## 2. 软件、版本与关键参数表`
   - `## 3. 核心分析流水线骨架`（原文参数注 `# from paper`，用户输入注 `# placeholder`）
3. 原文没有明确说明的版本、参数或步骤必须标为“原文未说明”，不得杜撰。
{retry_note}

完成后调用 `finish` 返回 JSON。
"""


# ---------------------------------------------------------------------------
# Phase 4a: Lightweight Structured Digest (All papers, resumable)
# ---------------------------------------------------------------------------
TARGET_DEEP_SLUGS: set[str] | None = None
if 4 not in SKIP_PHASES:
    pending_digest = []
    for it in ITEMS:
        paths = resolve_paper_paths(it)
        input_hash = hash_files([paths["article_txt"], paths["tables_txt"]])
        fresh = artifact_is_fresh(
            it,
            "digest",
            input_hash=input_hash,
            prompt_version=DIGEST_PROMPT_VERSION,
            model=DIGEST_MODEL,
            output_path=paths["digest_path"],
        )
        if FORCE_RERUN or not fresh:
            pending_digest.append(it)

    USAGE["skipped"]["digest"] = len(ITEMS) - len(pending_digest)
    if pending_digest:
        batches = [pending_digest[i : i + BATCH_SIZE] for i in range(0, len(pending_digest), BATCH_SIZE)]
        for b_idx, batch in enumerate(batches, 1):
            phase(f"Phase 4a Digest Batch {b_idx}/{len(batches)} ({len(batch)} papers, {DIGEST_MODEL})")

            async def run_digest(it):
                paths = resolve_paper_paths(it)
                input_hash = hash_files([paths["article_txt"], paths["tables_txt"]])
                dp = Path(paths["digest_path"])
                backup_existing_output(dp)
                last_errors: list[str] = []
                for attempt in range(2):
                    retry_note = "" if attempt == 0 else (
                        "\n上一次输出未通过校验：" + "; ".join(last_errors) +
                        "。请只输出符合 schema 的完整 JSON，并严格控制在 200–400 tokens。\n"
                    )
                    prompt = build_digest_prompt(it, paths, retry_note)
                    call_t0 = time.time()
                    res = await agent(
                        prompt,
                        schema=DIGEST_SCHEMA,
                        role=f"Digest: {it['slug'][:20]}",
                        type_name=PHASE4_AGENT_TYPE,
                        model=DIGEST_MODEL,
                    )
                    data = None
                    if dp.exists():
                        try:
                            data = json.loads(dp.read_text(encoding="utf-8"))
                        except Exception:
                            data = None
                    if data is None and isinstance(res, dict):
                        data = res
                    if not isinstance(data, dict):
                        last_errors = ["digest output is not a JSON object"]
                    else:
                        data = normalize_digest(data)
                        last_errors = validate_digest(data)
                        if not last_errors and estimate_text_tokens(json.dumps(data, ensure_ascii=False)) > 800:
                            last_errors = ["digest exceeds 800 estimated tokens"]
                    if not last_errors:
                        write_json(dp, data)
                        mark_artifact(
                            it, "digest", status="done", input_hash=input_hash,
                            prompt_version=DIGEST_PROMPT_VERSION, model=DIGEST_MODEL,
                            output_path=dp,
                        )
                        record_usage(
                            "phase4a_digest", "digest", DIGEST_MODEL, it["slug"],
                            prompt, [paths["article_txt"], paths["tables_txt"]], dp,
                            time.time() - call_t0, PHASE4_AGENT_TYPE,
                        )
                        return True
                    record_usage(
                        "phase4a_digest", "digest", DIGEST_MODEL, it["slug"],
                        prompt, [paths["article_txt"], paths["tables_txt"]],
                        dp if dp.exists() else None, time.time() - call_t0, PHASE4_AGENT_TYPE,
                    )
                    if attempt == 0:
                        dp.unlink(missing_ok=True)
                mark_artifact(
                    it, "digest", status="failed", input_hash=input_hash,
                    prompt_version=DIGEST_PROMPT_VERSION, model=DIGEST_MODEL,
                    output_path=None, extra={"errors": last_errors},
                )
                return False

            await parallel(batch, run_digest)
            save_manifest()
            save_usage()

    TARGET_DEEP_SLUGS = select_deep_targets(
        ITEMS,
        mode=MODE,
        top_k=TOP_K_DEEP,
        deep_slugs=DEEP_SLUGS,
    )

    # -----------------------------------------------------------------------
    # Phase 4b: Deep Reader (Top-K in standard mode, all in deep mode)
    # -----------------------------------------------------------------------
    reader_prompt_version = f"{READER_PROMPT_VERSION}:{MODE}"
    pending_reader = []
    for it in ITEMS:
        if it["slug"] not in TARGET_DEEP_SLUGS:
            continue
        paths = resolve_paper_paths(it)
        input_hash = hash_files([paths["article_txt"], paths["tables_txt"]])
        fresh = artifact_is_fresh(
            it,
            "reading",
            input_hash=input_hash,
            prompt_version=reader_prompt_version,
            model=READER_MODEL,
            output_path=paths["reading_path"],
        )
        if FORCE_RERUN or not fresh:
            pending_reader.append(it)
    USAGE["skipped"]["reader"] = len(TARGET_DEEP_SLUGS) - len(pending_reader)

    if pending_reader:
        batches = [pending_reader[i : i + BATCH_SIZE] for i in range(0, len(pending_reader), BATCH_SIZE)]
        for b_idx, batch in enumerate(batches, 1):
            phase(f"Phase 4b Deep Reader Batch {b_idx}/{len(batches)} ({len(batch)} papers, {READER_MODEL})")

            async def run_reader(it):
                paths = resolve_paper_paths(it)
                input_hash = hash_files([paths["article_txt"], paths["tables_txt"]])
                backup_existing_output(paths["reading_path"])
                last_errors: list[str] = []
                for attempt in range(2):
                    retry_note = "" if attempt == 0 else (
                        "\n上一次输出未通过校验：" + "; ".join(last_errors) +
                        "。请补齐必需章节，standard 模式压到 2,500 字以内，deep 模式保持完整深读。\n"
                    )
                    prompt = build_reader_prompt(it, paths, retry_note)
                    call_t0 = time.time()
                    res = await agent(
                        prompt,
                        schema=READER_SCHEMA,
                        role=f"Reader: {it['slug'][:20]}",
                        type_name=PHASE4_AGENT_TYPE,
                        model=READER_MODEL,
                    )
                    last_errors = validate_markdown_report(
                        paths["reading_path"],
                        required_sections=REPORT_SECTIONS["reader_deep" if MODE == "deep" else "reader_standard"],
                        min_chars=2000 if MODE == "deep" else 600,
                        max_chars=None if MODE == "deep" else 3000,
                    )
                    record_usage(
                        "phase4b_reader", "reader", READER_MODEL, it["slug"],
                        prompt, [paths["article_txt"], paths["tables_txt"]],
                        paths["reading_path"] if Path(paths["reading_path"]).exists() else None,
                        time.time() - call_t0, PHASE4_AGENT_TYPE,
                    )
                    if not last_errors:
                        mark_artifact(
                            it, "reading", status="done", input_hash=input_hash,
                            prompt_version=reader_prompt_version, model=READER_MODEL,
                            output_path=paths["reading_path"], extra={"mode": MODE},
                        )
                        return True
                mark_artifact(
                    it, "reading", status="failed", input_hash=input_hash,
                    prompt_version=reader_prompt_version, model=READER_MODEL,
                    output_path=None, extra={"errors": last_errors, "mode": MODE},
                )
                return False

            await parallel(batch, run_reader)
            save_manifest()
            save_usage()

    # Conditional Coder: use parser hint OR digest judgement.
    pending_coder = []
    coder_prompt_version = CODER_PROMPT_VERSION
    for it in ITEMS:
        if ENABLE_CODER == "never":
            continue
        if MODE == "standard" and it["slug"] not in TARGET_DEEP_SLUGS:
            USAGE["skipped"]["coder"] += 1
            continue
        paths = resolve_paper_paths(it)
        digest = normalize_digest(read_json_file(paths["digest_path"]))
        digest_comp = bool(digest.get("has_computational_methods"))
        if ENABLE_CODER == "always":
            if not paths["methods_txt"]:
                paths["methods_txt"] = paths["article_txt"]
                paths["methods_scope"] = "fallback"
            should_code = True
        else:
            methods_ready = bool(paths["methods_txt"]) and paths["methods_scope"] in {
                "section", "availability_only"
            }
            should_code = methods_ready and (paths["has_comp_hint"] or digest_comp)
        input_hash = hash_files([paths["methods_txt"], paths["tables_txt"]])
        if not should_code:
            mark_artifact(
                it, "methods", status="skipped", input_hash=input_hash,
                prompt_version=coder_prompt_version, model=CODER_MODEL,
                output_path=None, extra={"reason": "no_confident_computational_methods"},
            )
            USAGE["skipped"]["coder"] += 1
            continue
        fresh = artifact_is_fresh(
            it,
            "methods",
            input_hash=input_hash,
            prompt_version=coder_prompt_version,
            model=CODER_MODEL,
            output_path=paths["methods_path"],
        )
        if FORCE_RERUN or not fresh:
            pending_coder.append(it)
        else:
            USAGE["skipped"]["coder"] += 1
    save_manifest()

    if pending_coder:
        batches = [pending_coder[i : i + BATCH_SIZE] for i in range(0, len(pending_coder), BATCH_SIZE)]
        for b_idx, batch in enumerate(batches, 1):
            phase(f"Phase 4c Conditional Coder Batch {b_idx}/{len(batches)} ({len(batch)} papers, {CODER_MODEL})")

            async def run_coder(it):
                paths = resolve_paper_paths(it)
                if ENABLE_CODER == "always" and not paths["methods_txt"]:
                    paths["methods_txt"] = paths["article_txt"]
                    paths["methods_scope"] = "fallback"
                input_hash = hash_files([paths["methods_txt"], paths["tables_txt"]])
                backup_existing_output(paths["methods_path"])
                last_errors: list[str] = []
                for attempt in range(2):
                    retry_note = "" if attempt == 0 else (
                        "\n上一次输出未通过校验：" + "; ".join(last_errors) +
                        "。请补齐必需章节并控制在 2,500 字以内。\n"
                    )
                    prompt = build_coder_prompt(it, paths, retry_note)
                    call_t0 = time.time()
                    res = await agent(
                        prompt,
                        schema=CODER_SCHEMA,
                        role=f"Coder: {it['slug'][:20]}",
                        type_name=PHASE4_AGENT_TYPE,
                        model=CODER_MODEL,
                    )
                    last_errors = validate_markdown_report(
                        paths["methods_path"],
                        required_sections=REPORT_SECTIONS["coder"],
                        min_chars=150,
                        max_chars=2500,
                    )
                    record_usage(
                        "phase4c_coder", "coder", CODER_MODEL, it["slug"],
                        prompt, [paths["methods_txt"], paths["tables_txt"]],
                        paths["methods_path"] if Path(paths["methods_path"]).exists() else None,
                        time.time() - call_t0, PHASE4_AGENT_TYPE,
                    )
                    if not last_errors:
                        mark_artifact(
                            it, "methods", status="done", input_hash=input_hash,
                            prompt_version=coder_prompt_version, model=CODER_MODEL,
                            output_path=paths["methods_path"],
                        )
                        return True
                mark_artifact(
                    it, "methods", status="failed", input_hash=input_hash,
                    prompt_version=coder_prompt_version, model=CODER_MODEL,
                    output_path=None, extra={"errors": last_errors},
                )
                return False

            await parallel(batch, run_coder)
            save_manifest()
            save_usage()


if TARGET_DEEP_SLUGS is None:
    TARGET_DEEP_SLUGS = select_deep_targets(
        ITEMS,
        mode=MODE,
        top_k=TOP_K_DEEP,
        deep_slugs=DEEP_SLUGS,
    )


# ---------------------------------------------------------------------------
# Phase 5: Global Collaborator & Competitor Network (On-Demand)
# ---------------------------------------------------------------------------
network_report_path = BASE / "network" / "collaborators_and_competitors_report.md"
if INCLUDE_NETWORK and 5 not in SKIP_PHASES:
    phase(f"Phase 5: Collaborator & Competitor Network ({SCHOLAR_NAME})")
    t0 = time.time()
    p5_prompt = f"""你是学术网络分析助手。请使用 `literature-search-openalex` 拉取领域对比数据，并运行 `{SKILL_DIR / 'scripts' / 'build_network.py'}` 生成合作者与竞争者分析报告及交互式 HTML 网络图：

- 目标学者：{SCHOLAR_NAME} ({AFFILIATION})
- 学者论文元数据：`{BASE / 'network' / 'author_works.json'}`
- 输出目录：`{BASE / 'network'}`
- 目标报告路径：`{network_report_path}`

完成后调用 `finish` 返回生成的报告与 HTML 文件路径。
"""
    p5_res = await agent(
        p5_prompt,
        schema={"type": "string"},
        role="Phase 5: Author Network",
        type_name="self",
        model=LIGHT_MODEL,
    )
    record_usage(
        "phase5", "network", LIGHT_MODEL, "*", p5_prompt, [], None,
        time.time() - t0, "self",
    )
    log("Phase 5 completed:", p5_res)


# ---------------------------------------------------------------------------
# Phase 6a: Digest-first Research Trajectory Synthesis
# ---------------------------------------------------------------------------
synth_path = str(BASE / "reports" / f"{SCHOLAR_SLUG}_{YEAR_RANGE.replace('-', '_')}_research_synthesis.md")
synth_res = synth_path


def build_synthesis_prompt(
    input_paths: list[str],
    input_label: str,
    has_network: bool,
    n_papers: int,
    hierarchical: bool,
) -> str:
    inputs = "\n".join(f"- {p}" for p in input_paths)
    network_input = (
        f"- 学术网络报告：{network_report_path}\n" if has_network else ""
    )
    network_section = (
        "5. `## 4. 全球学术版图：主要合作者与竞争团队格局`（结合网络报告深度解读）\n"
        "6. `## 5. 开放科学问题与未来 3–5 年突破方向预判`"
        if has_network
        else "5. `## 4. 开放科学问题与未来 3–5 年突破方向预判`"
    )
    mode_note = (
        "当前输入是已按时间段/主题分批生成的分层阶段摘要；不得声称读取了未提供的精读报告。"
        if hierarchical
        else "当前输入包含全量 digest 以及全部选中的深读报告；请充分利用深读报告中的机制与证据细节。"
    )
    return f"""你是 {DOMAIN} 领域的资深研究员。
请撰写《{SCHOLAR_NAME} ({AFFILIATION}) {YEAR_RANGE} 研究思路与学术脉络总报告》，写入 `{synth_path}`。

### 输入
主输入（{input_label}，共 {n_papers} 篇论文）：
{inputs}
{network_input}
{mode_note}

### 报告必须包含
1. `# {SCHOLAR_NAME} ({AFFILIATION}) {YEAR_RANGE} 研究思路与学术脉络总报告`
2. `## 1. 核心研究主线与演进脉络（{YEAR_RANGE}）`（归纳主线 + 按年份时间线表）
3. `## 2. 实验与技术范式演进`
4. `## 3. 全部核心文献全景速查表`（年份 | 期刊 | 标题 | 核心突破 | 关键方法/体系 | 定量/数据亮点）
{network_section}

**规则**
- 所有论文结论必须来自提供的 digest、深读报告或网络报告；不得编造。
- 网络分析只有在上方提供了报告时才写对应章节。
- 基因/学名斜体、蛋白正体；中文正文不滥用反引号；简单统计值用 Unicode。
- 完成后调用 `finish` 返回文件路径。
"""


if 6 not in SKIP_PHASES:
    phase(f"Phase 6a: Digest-first Synthesis ({SCHOLAR_NAME} {YEAR_RANGE})")
    t0 = time.time()
    # Compile a compact all_digests.json so the Synthesizer reads one overview file.
    all_digests = []
    digest_by_slug: dict[str, dict] = {}
    for it in ITEMS:
        dp = BASE / "papers" / f"{it['slug']}_digest.json"
        if dp.exists():
            try:
                d = normalize_digest(json.loads(dp.read_text(encoding="utf-8")))
                if validate_digest(d):
                    continue
                d.setdefault("year", it.get("year"))
                d.setdefault("journal", it.get("journal"))
                d.setdefault("title", it.get("title"))
                d.setdefault("slug", it["slug"])
                all_digests.append(d)
                digest_by_slug[it["slug"]] = d
            except Exception:
                pass
    compiled_digests_path = BASE / "reports" / "_all_digests.json"
    write_json(compiled_digests_path, all_digests)

    deep_reports = [
        str(BASE / "papers" / f"{it['slug']}_reading.md")
        for it in ITEMS
        if it["slug"] in TARGET_DEEP_SLUGS
        and it.get("artifacts", {}).get("reading", {}).get("status") != "failed"
        and (BASE / "papers" / f"{it['slug']}_reading.md").exists()
    ]

    has_network = bool(INCLUDE_NETWORK and network_report_path.exists())
    input_estimate = estimate_file_tokens(compiled_digests_path) + sum(
        estimate_file_tokens(p) for p in deep_reports
    )
    use_hierarchical = SYNTHESIS_MODE == "hierarchical" or (
        SYNTHESIS_MODE == "auto"
        and (input_estimate > SYNTHESIS_BUDGET_TOKENS or len(ITEMS) > 40)
    )
    synth_inputs = [str(compiled_digests_path)] + deep_reports
    input_label = "全量 digest + 全部选中深读报告"

    if use_hierarchical:
        group_dir = BASE / "reports" / "_synth_groups"
        group_dir.mkdir(parents=True, exist_ok=True)
        groups = group_for_synthesis(
            [it for it in ITEMS if it["slug"] in digest_by_slug],
            SYNTHESIS_GROUP_SIZE,
        )
        group_specs: list[tuple[int, dict, Path]] = []
        for idx, group in enumerate(groups, 1):
            group_payload = {"items": []}
            for it in group:
                deep_path = BASE / "papers" / f"{it['slug']}_reading.md"
                group_payload["items"].append(
                    {
                        "slug": it["slug"],
                        "year": it.get("year"),
                        "journal": it.get("journal"),
                        "title": it.get("title"),
                        "digest": digest_by_slug.get(it["slug"], {}),
                        "deep_reading_path": str(deep_path) if deep_path.exists() else None,
                    }
                )
            group_json = group_dir / f"group_{idx:02d}.json"
            write_json(group_json, group_payload)
            group_specs.append(
                (idx, group_payload, group_dir / f"group_{idx:02d}_summary.md")
            )

        async def run_group(idx, payload, out_path: Path):
            prompt = f"""你是 {DOMAIN} 领域的研究综述助手。请读取以下时间段/主题组的结构化摘要：

- 分组输入：{group_dir / f'group_{idx:02d}.json'}
- 输出路径：{out_path}

如果其中 `deep_reading_path` 存在，请用 `read_file` 阅读代表论文报告补充机制细节；不要读取未列出的文件。
请写 500–900 中文字的阶段性综述，包含：本组核心问题、方法/技术演进、关键定量证据、局限与转折，并保留论文 slug 以便最终引用。不得编造。
完成后调用 `finish`。
"""
            out_path.unlink(missing_ok=True)
            for attempt in range(2):
                t = time.time()
                attempt_prompt = prompt + (
                    "" if attempt == 0
                    else "\n上次输出为空或过短，请重写为完整的 500–900 字综述。\n"
                )
                await agent(
                    attempt_prompt,
                    schema={"type": "string"},
                    role=f"SynthMap {idx}",
                    type_name=PHASE4_AGENT_TYPE,
                    model=SYNTHESIS_MAP_MODEL,
                )
                ok = out_path.exists() and out_path.stat().st_size > 200
                record_usage(
                    "phase6a_synth_map", "synth_map", SYNTHESIS_MAP_MODEL, f"group_{idx:02d}",
                    attempt_prompt, [group_dir / f"group_{idx:02d}.json"], out_path if ok else None,
                    time.time() - t, PHASE4_AGENT_TYPE,
                )
                if ok:
                    return True
            return False

        map_results = await parallel(
            group_specs,
            lambda spec: run_group(*spec),
        )
        if all(map_results) and group_specs:
            synth_inputs = [str(out_path) for _, _, out_path in group_specs]
            input_label = "分层阶段摘要"
        else:
            use_hierarchical = False
            synth_inputs = [str(compiled_digests_path)] + deep_reports
            input_label = "全量 digest + 全部选中深读报告"
            log("Hierarchical synthesis failed; falling back to single-pass synthesis.")

    synth_prompt = build_synthesis_prompt(
        synth_inputs,
        input_label,
        has_network,
        len(all_digests),
        use_hierarchical,
    )
    last_synth_errors: list[str] = []
    backup_existing_output(synth_path)
    for attempt in range(2):
        retry_note = "" if attempt == 0 else (
            "\n上一次总报告未通过结构校验：" + "; ".join(last_synth_errors) +
            "。请补齐全部必需章节并确保文件写入成功。\n"
        )
        call_t0 = time.time()
        synth_res = await agent(
            synth_prompt + retry_note,
            schema={"type": "string"},
            role="Phase 6a: Research Synthesizer",
            type_name=PHASE4_AGENT_TYPE,
            model=SYNTH_MODEL,
        )
        last_synth_errors = validate_markdown_report(
            synth_path,
            required_sections=5 if has_network else 4,
            min_chars=500,
        )
        record_usage(
            "phase6a_synth", "synthesizer", SYNTH_MODEL, "*", synth_prompt + retry_note,
            synth_inputs + ([str(network_report_path)] if has_network else []),
            synth_path if Path(synth_path).exists() else None,
            time.time() - call_t0, PHASE4_AGENT_TYPE,
        )
        if not last_synth_errors:
            break
    if last_synth_errors:
        log("Phase 6a warning: synthesis validation failed:", last_synth_errors)
    log("Phase 6a completed:", synth_res)

    # -----------------------------------------------------------------------
    # Phase 6b: Single-Point INDEX.md Generation & Word (.docx) Export
    # -----------------------------------------------------------------------
    phase("Phase 6b: INDEX.md & Word (.docx) Export")
    t0 = time.time()
    p6b_prompt = f"""你是文档汇总与导出助手。请单点完成以下收尾工作：

- 分析根目录：`{BASE}`
- 文献清单：`{MANIFEST_PATH}`
- 精读报告目录：`{BASE / 'papers'}`
- Methods 代码目录：`{BASE / 'methods_code'}`
- 总报告路径：`{synth_path}`

### 工作要求
1. 单点生成 `{BASE / 'INDEX.md'}`，以表格形式链接全部论文的 `_digest.json`、`_reading.md`（若有）、`_methods.md`（若有）以及总报告。
2. 调用确定性学术 Word 导出脚本批量导出 `.docx`：
   ```bash
   uv run {SKILL_DIR / 'scripts' / 'export_docx.py'} "{BASE / 'papers'}" "{BASE / 'methods_code'}" "{BASE / 'reports'}"
   ```
3. 完成后调用 `finish` 返回 `INDEX.md` 路径与导出 `.docx` 数量。
"""
    p6b_res = await agent(
        p6b_prompt,
        schema={"type": "string"},
        role="Phase 6b: Index & Word Exporter",
        type_name="self",
        model=LIGHT_MODEL,
    )
    record_usage(
        "phase6b_export", "exporter", LIGHT_MODEL, "*", p6b_prompt, [], None,
        time.time() - t0, "self",
    )
    log("Phase 6b completed:", p6b_res)

    import shutil
    temp_dl = BASE / "temp_downloads"
    if temp_dl.exists() and temp_dl.is_dir():
        shutil.rmtree(temp_dl, ignore_errors=True)
    for f in BASE.iterdir():
        if f.is_file() and (
            f.suffix == ".py"
            or (
                f.suffix == ".json"
                and f.name not in ("manifest.json", "usage_stats.json", "discovery.json")
            )
        ):
            f.unlink(missing_ok=True)

save_usage(final=True)

print(
    json.dumps(
        {
            "scholar": SCHOLAR_NAME,
            "mode": MODE,
            "total_papers": len(ITEMS),
            "digests_done": sum(
                1 for it in ITEMS
                if it.get("artifacts", {}).get("digest", {}).get("status") == "done"
            ),
            "deep_readings_done": sum(
                1 for it in ITEMS
                if it.get("artifacts", {}).get("reading", {}).get("status") == "done"
            ),
            "methods_done": sum(
                1 for it in ITEMS
                if it.get("artifacts", {}).get("methods", {}).get("status") == "done"
            ),
            "artifact_failures": [
                {
                    "slug": it.get("slug"),
                    "artifact": name,
                    "errors": state.get("errors", []),
                }
                for it in ITEMS
                for name, state in it.get("artifacts", {}).items()
                if state.get("status") == "failed"
            ],
            "deep_slugs": sorted(TARGET_DEEP_SLUGS),
            "skipped": USAGE["skipped"],
            "usage_totals": USAGE.get("totals", {}),
            "synthesis": synth_res,
            "usage_stats_path": str(USAGE_PATH),
        },
        ensure_ascii=False,
        indent=2,
    )
)

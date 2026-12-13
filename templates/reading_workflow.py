"""Parameterized full-pipeline run_workflow template for scholar-deep-dive.

Orchestrates Phases 1-6 with model tiering, on-demand figure extraction,
optional Phase 5 collaborator/competitor network analysis, and decoupled
Phase 4 Reader + Coder subagents.

Expected `args` dict passed via `run_workflow(..., Args={...})`:
- scholar_name (str): Target scholar display name, e.g. "Jane Doe"
- affiliation (str): Target scholar institution, e.g. "MIT"
- domain (str): Research domain / discipline, e.g. "structural biology and cryo-EM"
- year_range (str): Publication window, e.g. "2021-2026"
- root_dir (str): Scholar root directory containing publications/ and analysis/
- authorship_filter (str, optional): e.g. "corresponding author" (default)
- extract_figures (bool, optional): Render high-res PNGs in Phase 2 (default: False)
- include_network (bool, optional): Run Phase 5 collaborator/competitor network (default: False)
- batch_size (int, optional): Papers per parallel batch in Phase 4 (default: 6)
- light_model (str, optional): Model tier for Phase 1/2/3/5/6b (default: "flash_lite")
- reader_model (str, optional): Model tier for Phase 4a Reader (default: "inherit")
- coder_model (str, optional): Model tier for Phase 4b Coder (default: "inherit")
- synth_model (str, optional): Model tier for Phase 6a Synthesizer (default: "inherit")
- skip_phases (list[int], optional): Phase numbers to skip when resuming, e.g. [1, 2, 3]
- skill_dir (str, optional): Path to scholar-deep-dive skill dir
"""

import json
from pathlib import Path

SCHOLAR_NAME = args["scholar_name"]
AFFILIATION = args.get("affiliation", "")
DOMAIN = args.get("domain", "the target scientific discipline")
YEAR_RANGE = args.get("year_range", "")
ROOT = Path(args["root_dir"]).expanduser().resolve()
PUB_DIR = ROOT / "publications"
BASE = ROOT / "analysis"
MANIFEST_PATH = BASE / "manifest.json"

AUTHORSHIP_FILTER = args.get("authorship_filter", "corresponding author")
EXTRACT_FIGURES = bool(args.get("extract_figures", False))
INCLUDE_NETWORK = bool(args.get("include_network", False))
BATCH_SIZE = int(args.get("batch_size", 6))

LIGHT_MODEL = args.get("light_model", "flash_lite")
READER_MODEL = args.get("reader_model", "inherit")
CODER_MODEL = args.get("coder_model", "inherit")
SYNTH_MODEL = args.get("synth_model", "inherit")
SKIP_PHASES = set(args.get("skip_phases", []))

SKILL_DIR = Path(
    args.get("skill_dir", "~/.gemini/config/skills/scholar-deep-dive")
).expanduser().resolve()

SCHOLAR_SLUG = "".join(c if c.isalnum() else "_" for c in SCHOLAR_NAME.lower()).strip("_")

for sub in (PUB_DIR, BASE / "processed", BASE / "papers", BASE / "methods_code", BASE / "network", BASE / "reports"):
    sub.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Phase 1: Discovery, Download & Unified Naming (Lightweight Subagent)
# ---------------------------------------------------------------------------
if 1 not in SKIP_PHASES:
    phase(f"Phase 1: Discovery, Download & Unified Naming ({SCHOLAR_NAME})")
    p1_prompt = f"""你是文献检索与下载执行助手。请独立调用 `literature-search-openalex` 和 `paper-finder` skill 完成以下任务：

- 目标学者：{SCHOLAR_NAME} ({AFFILIATION})
- 署名过滤：{AUTHORSHIP_FILTER}
- 时间窗口：{YEAR_RANGE}
- PDF 输出目录：{PUB_DIR}
- 清单输出路径：{MANIFEST_PATH}

### 工作要求
1. 通过 OpenAlex 消歧定位目标学者并拉取时间窗口内符合署名条件的全部论文元数据，将原始 JSON 保存到 `{BASE / 'network' / 'author_works.json'}`。
2. 使用 `paper-finder` 下载开放获取 PDF，并在**下载落盘阶段直接统一命名**为：
   `{PUB_DIR}/<YEAR>_<JournalShort>_<CleanSlug>.pdf`
3. 单点写入 `{MANIFEST_PATH}`（JSON 数组），每篇论文包含字段：
   `slug`（不含 `.pdf` 后缀的统一文件名）、`title`、`year`、`journal`、`doi`、`pdf_path`、`out_dir`（固定为 `{BASE / 'processed'}/<slug>`）。

完成后调用 `finish` 返回已下载论文数量与清单路径摘要。
"""
    p1_res = await agent(
        p1_prompt,
        schema={"type": "string"},
        role="Phase 1: Discovery & Download",
        type_name="self",
        model=LIGHT_MODEL,
    )
    log("Phase 1 completed:", p1_res)


# ---------------------------------------------------------------------------
# Phase 2: PDF Parsing (Default: Text+Tables+Legends; On-Demand: Figures)
# ---------------------------------------------------------------------------
if 2 not in SKIP_PHASES:
    mode_label = "Full PNG + Text (paper-processing)" if EXTRACT_FIGURES else "Fast Text + Tables + Legends (PyMuPDF)"
    phase(f"Phase 2: PDF Parsing [{mode_label}]")
    if EXTRACT_FIGURES:
        p2_cmd_hint = (
            f"请对 `{MANIFEST_PATH}` 中的每篇 PDF 调用 `paper-processing` skill 的 `process_paper.py`，"
            f"将结果输出到各自的 `out_dir`（包含 `.txt`、`paper_manifest.json` 与高清 Figure PNG）。"
        )
    else:
        p2_cmd_hint = (
            f"请执行轻量解析脚本（仅提取纯文本、表格与图注，不渲染 PNG）：\n"
            f"`uv run {SKILL_DIR / 'scripts' / 'parse_pdf_text.py'} --input-dir {PUB_DIR} --output-root {BASE / 'processed'}`\n"
            f"解析完成后确认 `{BASE / 'processed'}/<slug>/<slug>.txt` 与 `paper_manifest.json` 均已生成。"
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
    log("Phase 2 completed:", p2_res)


# ---------------------------------------------------------------------------
# Phase 3: Local RAG Knowledge Base (Lightweight Subagent)
# ---------------------------------------------------------------------------
if 3 not in SKIP_PHASES:
    phase(f"Phase 3: Build scholar-rag-mcp KB ({SCHOLAR_SLUG})")
    p3_prompt = f"""你是知识库构建助手。请独立调用 `scholar-rag-mcp` 工具完成以下任务：

- 知识库名称：`{SCHOLAR_SLUG}`
- 待入库文献目录：`{PUB_DIR}`（或已解析的 `{BASE / 'processed'}` 文本文件，以 `scholar-rag-mcp` 支持格式为准）
- 文献清单：`{MANIFEST_PATH}`

### 工作要求
1. 调用 `list_kbs` 检查 `{SCHOLAR_SLUG}` 是否已存在；若不存在则调用 `create_kb` 创建。
2. 调用 `add_document` 将 `{MANIFEST_PATH}` 中成功下载的文献逐篇入库，保留统一的 `<slug>` 标识，供后续跨文献检索问答使用。
3. 完成后调用 `finish` 返回知识库名称与入库文档总数。
"""
    p3_res = await agent(
        p3_prompt,
        schema={"type": "string"},
        role="Phase 3: RAG KB Builder",
        type_name="self",
        model=LIGHT_MODEL,
    )
    log("Phase 3 completed:", p3_res)


# ---------------------------------------------------------------------------
# Phase 4: Batched Parallel Deep Reading (4a Reader) & Methods Code (4b Coder)
# ---------------------------------------------------------------------------
with open(MANIFEST_PATH, encoding="utf-8") as f:
    ITEMS = json.load(f)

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


def resolve_paper_paths(item: dict) -> tuple[str, str, str, str, str]:
    slug = item["slug"]
    title = item["title"]
    out_dir = Path(item["out_dir"])
    txt_files = list(out_dir.glob("*.txt"))
    txt_path = str(txt_files[0]) if txt_files else str(out_dir / f"{slug}.txt")
    paper_manifest = str(out_dir / "paper_manifest.json")
    reading_path = str(BASE / "papers" / f"{slug}_reading.md")
    methods_path = str(BASE / "methods_code" / f"{slug}_methods.md")
    return txt_path, paper_manifest, str(out_dir), reading_path, methods_path


def build_reader_prompt(item: dict) -> str:
    txt_path, paper_manifest, out_dir, reading_path, _ = resolve_paper_paths(item)
    fig_rule = (
        "2. 结合 `paper_manifest.json`，必要时用 `read_file` 查看已提取的关键 Figure PNG 核对 Panel 细节。"
        if EXTRACT_FIGURES
        else "2. 当前为纯文本+表格+图注快速模式（默认不读图）：请完整依据正文、表格和 Figure Legends 进行逐图解读，**不要**额外渲染 PNG。"
    )
    return f"""你是一位 {DOMAIN} 领域的资深学术精读专家。请对以下论文进行深度精读（你只负责精读报告，不负责 Methods 代码还原）：

- 通讯作者/目标学者：{SCHOLAR_NAME} ({AFFILIATION})
- 论文标题：{item['title']}
- 解析后的全文 TXT：{txt_path}
- Manifest 文件：{paper_manifest}
- 输出路径（仅写此文件）：{reading_path}

### 工作要求
1. 使用 `read_file` 分块完整读取上述 `.txt` 文件（直接读全文，不要调用 RAG），绝不编造原文不存在的数据。
{fig_rule}
3. 将深度精读报告写入 `{reading_path}`（中文撰写，专业术语保留英文），包含：
   - `# 标题与元信息`（期刊、年份、DOI、核心科学问题、一句话核心突破）
   - `## 1. 研究背景与核心思路`（在 {SCHOLAR_NAME} 研究主线中的位置）
   - `## 2. 完整实验方案与分步骤拆解`（若为综述/短评则梳理核心论证框架与证据体系；若为研究论文则逐步拆解材料、实验、测序/表征与分析步骤及关键参数/样本量）
   - `## 3. Figures 逐图深度解读`（覆盖所有主图 Fig. 1–N 及各 Panel）
   - `## 4. Tables 逐表解读`（覆盖所有 Tables；若无独立 Table 则注明并汇总关键定量数据）
   - `## 5. 核心结论、局限性与启发`
4. **学术排版与人类可读性规范（严格遵守）**：
   - **禁止滥用反引号**：中文正文中不要用反引号（`` ` ``）包裹基因名、蛋白名、位点编号、生态型、软件名或常规术语（例如直接写 CENH3、At5g02520、KNL2，不要写成 `` `CENH3` ``、`` `At5g02520` ``）。反引号仅用于真实代码片段、命令行或文件路径。
   - **规范生物学命名**：蛋白名正体（如 CENH3、αKNL2），基因/突变体/拉丁学名使用标准斜体（如 *Arabidopsis thaliana*、*knl2*、*At5g02520*）；生态型直接写 `Landsberg erecta (Ler)`，禁止使用 `L*er*` 等词内星号写法。
   - **人类可读数学符号**：简单统计值、科学计数法与不等式直接使用规范 Unicode（如 P = 3.518 × 10⁻⁵、BEB > 0.95、t₁/₂ ≈ 0.7 s、ω > 1），避免在正文中堆砌原始 LaTeX（`$...$`）。

完成后调用 `finish` 返回 JSON。
"""


def build_coder_prompt(item: dict) -> str:
    txt_path, _, _, _, methods_path = resolve_paper_paths(item)
    return f"""你是一位 {DOMAIN} 领域的生物信息/计算方法与代码重构专家。请针对以下论文完成 Methods 计算与分析流程还原（你只负责代码与参数还原，不负责精读报告）：

- 通讯作者/目标学者：{SCHOLAR_NAME} ({AFFILIATION})
- 论文标题：{item['title']}
- 解析后的全文 TXT：{txt_path}
- 输出路径（仅写此文件）：{methods_path}

### 工作要求
1. 使用 `read_file` 分块读取上述 `.txt` 文件（重点精读 Methods、Data/Code Availability 及相关参数段落），绝不编造原文未出现的软件版本或参数。
2. 将 Methods 代码核心步骤还原写入 `{methods_path}`，包含：
   - `# Methods 计算与分析流程还原`
   - `## 1. 原文代码与数据可用性`（提取原文 GitHub/Zenodo/数据库链接与 accession）
   - `## 2. 软件、版本与关键参数清单`（Markdown 表格；若为综述/短评或纯湿实验无计算 Methods，请明确注明）
   - `## 3. 核心分析流水线代码骨架`（分步骤带注释的可复现 Bash/Python/R 骨架；来自原文的参数注明 `# from paper`，用户输入注明 `# placeholder`，严禁捏造未在原文出现的参数）

完成后调用 `finish` 返回 JSON。
"""


reader_results = []
coder_results = []

if 4 not in SKIP_PHASES:
    batches = [ITEMS[i : i + BATCH_SIZE] for i in range(0, len(ITEMS), BATCH_SIZE)]
    for b_idx, batch in enumerate(batches, 1):
        phase(f"Phase 4 Batch {b_idx}/{len(batches)}: Parallel Reader + Coder ({len(batch)} papers)")
        log(f"Starting batch {b_idx} ({len(batch)} papers, 2 subagents/paper)...")

        # Each paper runs Reader and Coder independently; each writes its own unique file.
        async def process_paper(item):
            r_res, c_res = await parallel(
                [0, 1],
                lambda idx: (
                    agent(
                        build_reader_prompt(item),
                        schema=READER_SCHEMA,
                        role=f"Reader: {item['slug'][:20]}",
                        type_name="self",
                        model=READER_MODEL,
                    )
                    if idx == 0
                    else agent(
                        build_coder_prompt(item),
                        schema=CODER_SCHEMA,
                        role=f"Coder: {item['slug'][:20]}",
                        type_name="self",
                        model=CODER_MODEL,
                    )
                ),
            )
            return r_res, c_res

        batch_pairs = await parallel(batch, process_paper)
        for r_res, c_res in batch_pairs:
            reader_results.append(r_res)
            coder_results.append(c_res)
        log(f"Phase 4 batch {b_idx} completed.")


# ---------------------------------------------------------------------------
# Phase 5: Global Collaborator & Competitor Network (On-Demand)
# ---------------------------------------------------------------------------
network_report_path = BASE / "network" / "collaborators_and_competitors_report.md"
if INCLUDE_NETWORK and 5 not in SKIP_PHASES:
    phase(f"Phase 5: Collaborator & Competitor Network ({SCHOLAR_NAME})")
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
    log("Phase 5 completed:", p5_res)


# ---------------------------------------------------------------------------
# Phase 6a: Research Trajectory Synthesis (Strong Model)
# ---------------------------------------------------------------------------
synth_path = str(BASE / "reports" / f"{SCHOLAR_SLUG}_{YEAR_RANGE.replace('-', '_')}_research_synthesis.md")
synth_res = synth_path

if 6 not in SKIP_PHASES:
    phase(f"Phase 6a: Synthesis Report ({SCHOLAR_NAME} {YEAR_RANGE})")
    has_network = network_report_path.exists()
    network_clause = (
        f"以及 `{network_report_path}`，"
        if has_network
        else "（本次未启用 Phase 5 学术网络分析，无需强行编写合作者/竞争者章节），"
    )
    network_section = (
        "5. `## 4. 全球学术版图：主要合作者与竞争团队格局`（结合 OpenAlex 统计结果深度解读）\n"
        "6. `## 5. 开放科学问题与未来 3–5 年突破方向预判`"
        if has_network
        else "5. `## 4. 开放科学问题与未来 3–5 年突破方向预判`"
    )

    synth_prompt = f"""你是 {DOMAIN} 领域的资深研究员。
请读取 `{BASE / 'papers'}` 目录下的全部精读报告（`*_reading.md`）{network_clause}撰写一份系统、深入的《{SCHOLAR_NAME} ({AFFILIATION}) {YEAR_RANGE} 研究思路与学术版图总报告》，写入 `{synth_path}`。

提示：若需跨多篇论文核对某个具体实验参数或术语演变，可按需调用 `scholar-rag-mcp` 的 `search_chunks`（知识库 `{SCHOLAR_SLUG}`）做交叉验证。

报告必须包含：
1. `# {SCHOLAR_NAME} ({AFFILIATION}) {YEAR_RANGE} 研究思路与学术版图总报告`
2. `## 1. 核心研究主线与演进脉络（{YEAR_RANGE}）`（归纳核心研究主线，并附按年份排列的时间线演进表）
3. `## 2. 实验与技术范式演进`（总结实验体系、仪器/测序平台、计算与建模方法的迭代演进）
4. `## 3. 全部核心文献全景速查表`（年份 | 期刊 | 标题 | 核心突破 | 关键方法/技术 | 代码/数据资源）
{network_section}

**学术排版与人类可读性规范**：
- 正文中不要对基因名、蛋白名、位点编号、生态型或软件名使用反引号（`` ` ``）；生态型统一写作 `Landsberg erecta (Ler)`，避免词内星号。
- 简单统计值与科学计数法直接使用规范 Unicode（如 P = 3.518 × 10⁻⁵、BEB > 0.95、t₁/₂ ≈ 0.7 s），避免原始 LaTeX（`$...$`）。

完成后调用 `finish` 返回文件路径。
"""
    synth_res = await agent(
        synth_prompt,
        schema={"type": "string"},
        role="Phase 6a: Research Synthesizer",
        type_name="self",
        model=SYNTH_MODEL,
    )
    log("Phase 6a completed:", synth_res)

    # -----------------------------------------------------------------------
    # Phase 6b: Single-Point INDEX.md Generation & Word (.docx) Export
    # -----------------------------------------------------------------------
    phase("Phase 6b: INDEX.md & Word (.docx) Export")
    p6b_prompt = f"""你是文档汇总与导出助手。请单点完成以下收尾工作（避免并发写冲突）：

- 分析根目录：`{BASE}`
- 文献清单：`{MANIFEST_PATH}`
- 精读报告目录：`{BASE / 'papers'}`
- Methods 代码目录：`{BASE / 'methods_code'}`
- 总报告路径：`{synth_path}`

### 工作要求
1. 单点生成 `{BASE / 'INDEX.md'}`，以表格形式链接全部论文的 `_reading.md`、`_reading.docx`、`_methods.md` 以及总报告（若有 Phase 5 网络图也一并链接）。
2. 调用内置的确定性学术 Word 导出脚本批量导出 `.docx`（禁止临时手写简陋 `python-docx` 脚本）：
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
    log("Phase 6b completed:", p6b_res)

    # Automatic cleanup of temporary download folders and scratch scripts in analysis/
    import shutil
    temp_dl = BASE / "temp_downloads"
    if temp_dl.exists() and temp_dl.is_dir():
        shutil.rmtree(temp_dl, ignore_errors=True)
    for f in BASE.iterdir():
        if f.is_file() and (
            f.suffix == ".py"
            or (f.suffix == ".json" and f.name != "manifest.json")
        ):
            f.unlink(missing_ok=True)
    log("Temporary files cleaned up under", str(BASE))

print(
    json.dumps(
        {
            "scholar": SCHOLAR_NAME,
            "papers_read": len(reader_results),
            "methods_reconstructed": len(coder_results),
            "extract_figures": EXTRACT_FIGURES,
            "include_network": INCLUDE_NETWORK,
            "synthesis": synth_res,
        },
        ensure_ascii=False,
        indent=2,
    )
)

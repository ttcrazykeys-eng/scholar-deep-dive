# Scholar Deep-Dive

> 一个用于 [Google Antigravity](https://antigravity.google) 的 Agent Skill：对任意学者（PI）在指定时间窗口内的论文进行端到端、多智能体的系统化分析。默认使用 **digest-first / Top-K** 模式控制强模型成本，也可以切换到 **deep** 模式做全量完整深读。

## ✨ 功能概览

- 🔍 **文献检索与下载**：通过 OpenAlex 检索目标学者论文，下载开放获取（OA）PDF，统一命名 `<YEAR>_<JournalShort>_<CleanSlug>.pdf`
- 📄 **PDF 解析**：提取完整正文、Methods、表格、参考文献和附录；默认去除参考文献和表格正文重复，不预先渲染图片
- 🧾 **全量轻量 Digest**：每篇论文生成结构化 digest，保留研究对象、方法、定量结果和计算 Methods 判断
- 📚 **Top-K 深度精读**：默认只对 Top-K 论文运行强模型 Reader；`deep` 模式对全部论文运行，保留完整实验设计与图表要求
- 🧪 **条件 Methods-to-code**：仅对检测为计算类且 Methods 提取可靠的论文运行 Coder，并只读取 Methods 片段和表格
- 🌐 **合作者 / 竞争者网络（可选）**：生成表格与交互式 HTML 网络图，并可纳入总报告
- 📝 **研究轨迹综述与导出**：digest-first 合成研究脉络；在输入过大时自动使用分层摘要；导出 Markdown 与出版级 Word（`.docx`）
- ♻️ **可恢复状态**：按论文、按 artifact 记录输入 hash、模型和 prompt 版本
- 📊 **透明度统计**：输出 `usage_stats.json/jsonl`，明确区分估算来源，不把估算当计费事实

## 🏗️ 流水线

```mermaid
flowchart LR
    P1["Phase 1<br/>检索·下载·命名"] --> P2["Phase 2<br/>解析正文/方法/表格"]
    P2 --> P3["Phase 3（可选）<br/>RAG 知识库"]
    P2 --> P4a["Phase 4a<br/>全量 Digest"]
    P4a --> P4b["Phase 4b<br/>Top-K / 全量 Reader"]
    P4b --> P4c["Phase 4c<br/>条件 Coder"]
    P4a --> P6a["Phase 6a<br/>Digest-first 综述"]
    P4b --> P6a
    P4c --> P6a
    P5["Phase 5（可选）<br/>作者网络"] -.-> P6a
    P6a --> P6b["Phase 6b<br/>INDEX + Word 导出"]
```

| 阶段 | 内容 | 默认模型 |
|---|---|---|
| 1 | OpenAlex 检索、下载、统一命名 | 轻量（`flash_lite`） |
| 2 | 正文 / Methods / 表格 / References / 附录解析 | 轻量 |
| 3 | RAG 知识库（默认关闭） | 轻量 |
| 4a | 全量结构化 Digest | 轻量 |
| 4b | 标准：Top-K Reader；`deep`：全量 Reader | 强模型（`inherit`） |
| 4c | 条件 Methods-to-code（默认只对计算类论文） | 强模型 |
| 5 | 合作者 / 竞争者网络（可选） | 轻量 |
| 6a | Digest-first 研究轨迹综述（可选分层） | 强模型（分层 map 使用轻量模型） |
| 6b | INDEX 与 Word 导出 | 轻量 |

## 📦 安装

```bash
git clone git@github.com:ttcrazykeys-eng/scholar-deep-dive.git ~/.gemini/config/skills/scholar-deep-dive
```

Antigravity 会自动发现 `~/.gemini/config/skills/` 下的 skill。

### 依赖

- [Antigravity](https://antigravity.google)，并安装以下 skill / MCP：
  - `literature-search-openalex`、`paper-finder`（Scientific Literature 插件）
  - `scholar-rag-mcp`（可选，默认不建库）
  - 可选：`paper-processing`（完整图片提取模式）
- [`uv`](https://github.com/astral-sh/uv)：脚本采用 PEP 723 内联依赖，`uv run` 会自动安装 `pymupdf`、`python-docx` 等依赖
- 单元测试只需要 Python 标准库；PDF 解析测试/运行需要 `pymupdf`

## 🚀 使用

在 Antigravity 中用自然语言发起，例如：

> 帮我系统分析 XX 大学 XXX 教授 2021–2026 年作为通讯作者发表的论文，包括研究脉络和实验方法。

Agent 会确认以下输入：

| 参数 | 说明 | 默认值 |
|---|---|---|
| 目标学者 | 姓名、单位（OpenAlex 消歧）、领域 | — |
| 时间窗口 | 如 `2021-2026` | — |
| 输出目录 | 如 `~/<scholar_slug>/` | — |
| `mode` | `standard` 或 `deep` | `standard` |
| `top_k_deep` | standard 模式深读论文数 | `5` |
| `deep_slugs` | 明确指定深读论文 | 空 |
| `enable_coder` | `auto` / `always` / `never` | `auto` |
| `enable_rag` | 是否构建 RAG 知识库 | `false` |
| `extract_figures` | 是否预先提取图片 PNG | `false` |
| `include_network` | 是否进行合作者 / 竞争者分析 | `false` |
| `synthesis_mode` | `auto` / `single` / `hierarchical` | `auto` |
| `synthesis_group_size` | 分层合成的分组大小 | `10` |
| `synthesis_budget_tokens` | 触发分层的估算 token 预算 | `80000` |
| `synthesis_map_model` | 分层 map 阶段使用的模型 | `light_model` |
| `force_rerun` | 忽略已有 artifact 状态重跑 | `false` |

### 两种主要模式

**standard（默认）**

- 所有论文做轻量 digest
- 只对 Top-K 或 `deep_slugs` 指定论文做强模型深读
- Coder 默认只在计算类且 Methods 可信的 Top-K 论文上运行
- 适合批量调研、成本敏感的场景

**deep**

- 全部论文都做强模型深读
- Reader 读取完整正文（含 Methods、Results、附录）与表格
- 恢复完整实验设计、主要 Figures 和 Tables 覆盖
- 适合少量到中等数量论文的完整精读；论文很多时成本会显著上升

不要在未经测量的情况下声称固定 token 节省比例。`usage_stats` 是估算，不包含系统提示、工具定义、schema 和推理 token。

### 输出结构

```text
~/<scholar_slug>/
├── publications/                  # 原始 PDF
└── analysis/
    ├── manifest.json              # 论文索引 + artifact 状态
    ├── discovery.json             # Phase 1 发现结果
    ├── usage_stats.json/jsonl     # 估算统计
    ├── processed/<slug>/
    │   ├── <slug>.txt             # 干净完整正文（Methods + Results + 附录）
    │   ├── <slug>_methods.txt
    │   ├── <slug>_tables.txt
    │   ├── <slug>_references.txt
    │   ├── <slug>_appendix.txt
    │   └── paper_manifest.json
    ├── papers/<slug>_digest.json
    ├── papers/<slug>_reading.md
    ├── methods_code/<slug>_methods.md
    ├── network/                   # 作者网络（可选）
    ├── reports/                   # 研究轨迹综述（.md / .docx）
    └── INDEX.md
```

`_main.txt` 仍可能由解析器写出以兼容旧版本，但它不是主要阅读输入；Reader/Digest 使用 `<slug>.txt`。

## 🧰 文件说明

| 文件 | 作用 |
|---|---|
| `SKILL.md` | Skill 定义、模式和安全规则 |
| `templates/reading_workflow.py` | 完整流水线的 `run_workflow` 编排脚本 |
| `scripts/parse_pdf_text.py` | PDF 文本/表格/章节提取，参考文献剥离，附录保留 |
| `scripts/workflow_helpers.py` | Top-K 选择、artifact 状态、哈希、校验和分层分组 |
| `scripts/extract_figure.py` | 按需将指定页面渲染为 300 PPI PNG |
| `scripts/build_network.py` | 从 OpenAlex JSON 构建作者网络 |
| `scripts/export_docx.py` | Markdown → Word 导出器 |
| `tests/` | 解析器和辅助逻辑单元测试 |

## 🧪 测试

```bash
python3 -m unittest discover -s tests -v
```

## 📐 设计原则

1. **统一命名**：从下载起所有材料使用同一个 `<slug>`
2. **读取宁多勿少**：Reader 看到完整正文、Methods、Results 和附录；不能因为章节顺序丢内容
3. **Coder 宁少勿滥**：只有 Methods 可信且判断为计算类时才自动运行
4. **并发安全**：并行子智能体只写各自的文件，汇总文件由单一 Agent 写
5. **零捏造**：所有数值、样本量、软件版本与参数必须来自原文或已核实的图片
6. **可解释的成本**：不把估算当实际 billing usage，不默认假装固定节省百分比

## ⚠️ 说明

- 仅下载开放获取（OA）论文；非 OA 论文需自行获取并放入 `publications/`
- 解析器的章节标题识别基于文本规则；无法确定时会采用保守回退，并记录 `section_split_fallback`/`methods_scope`
- 旧版没有 input hash / prompt version 的 `_reading.md` 会被标记为 legacy 而不是直接当作新流程完成品；升级后应重新运行所选深读论文
- 分析结果由 AI 生成，引用前请核对原文

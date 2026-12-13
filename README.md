# Scholar Deep-Dive

> 一个用于 [Google Antigravity](https://antigravity.google) 的 Agent Skill：对任意学者（PI）在指定时间窗口内的通讯作者论文进行**端到端、多智能体**的系统化深度分析。
>
> An Antigravity agent skill for exhaustive, multi-agent analysis of a scholar's corresponding-author publications — from paper discovery to a Word-ready research synthesis report.

## ✨ 功能概览

- 🔍 **文献检索与下载**：通过 OpenAlex 检索学者的通讯作者论文，自动下载开放获取（OA）PDF，并统一命名为 `<YEAR>_<JournalShort>_<CleanSlug>.pdf`
- 📄 **PDF 解析**：基于 PyMuPDF 快速提取全文、表格与图注；图片按需以 300 PPI 渲染，不浪费算力
- 🧠 **本地 RAG 知识库**：使用 `scholar-rag-mcp` 构建学者专属知识库，支持跨论文问答
- 📚 **并行精读 + 方法复现**：Reader Agent 逐篇学术精读，Coder Agent 将 Methods 重构为可执行代码框架，二者解耦并行
- 🌐 **合作者 / 竞争者网络（可选）**：生成合作者与同领域竞争者表格及交互式 HTML 网络图
- 📝 **研究轨迹综述与导出**：跨论文综合分析研究脉络，导出 Markdown 与出版级 Word（`.docx`，原生表格、中英文排版）

## 🏗️ 六阶段流水线

```mermaid
flowchart LR
    P1["Phase 1<br/>检索·下载·命名"] --> P2["Phase 2<br/>PDF 解析"]
    P2 --> P3["Phase 3<br/>RAG 知识库"]
    P3 --> P4a["Phase 4a<br/>Reader 精读"]
    P3 --> P4b["Phase 4b<br/>Coder 方法代码"]
    P4a --> P6a["Phase 6a<br/>研究综述"]
    P4b --> P6a
    P5["Phase 5（可选）<br/>作者网络"] -.-> P6a
    P6a --> P6b["Phase 6b<br/>INDEX + Word 导出"]
```

| 阶段 | 内容 | 模型层级 |
|---|---|---|
| 1 | OpenAlex 检索 + PDF 下载 + 统一命名 | 轻量（`flash_lite`） |
| 2 | PDF 文本 / 表格 / 图注提取 | 轻量 |
| 3 | 构建本地 RAG 知识库 | 轻量 |
| 4a / 4b | 逐篇精读 / 方法到代码重构（每批 6 篇并行） | 强模型（继承主模型） |
| 5 | 合作者与竞争者网络（可选） | 轻量 |
| 6a / 6b | 研究轨迹综述 / 索引与 Word 导出 | 强模型 / 轻量 |

## 📦 安装

```bash
git clone git@github.com:ttcrazykeys-eng/scholar-deep-dive.git ~/.gemini/config/skills/scholar-deep-dive
```

Antigravity 会自动发现 `~/.gemini/config/skills/` 下的 skill。

### 依赖

- [Antigravity](https://antigravity.google)，并安装以下 skill / MCP：
  - `literature-search-openalex`、`paper-finder`（Scientific Literature 插件）
  - `scholar-rag-mcp`（本地 RAG 知识库）
  - 可选：`paper-processing`（完整图片提取模式）
- [`uv`](https://github.com/astral-sh/uv)：脚本均采用 PEP 723 内联依赖，`uv run` 会自动安装 `pymupdf`、`python-docx` 等依赖

## 🚀 使用

在 Antigravity 中直接用自然语言发起，例如：

> 帮我系统分析 XX 大学 XXX 教授 2021–2026 年作为通讯作者发表的论文，包括研究脉络和实验方法。

Agent 会确认以下输入后自动运行完整流水线：

| 参数 | 说明 | 默认值 |
|---|---|---|
| 目标学者 | 姓名、单位（用于 OpenAlex 消歧）、领域 | — |
| 时间窗口 | 如 `2021-2026` | — |
| 输出目录 | 如 `~/<scholar_slug>/` | — |
| `extract_figures` | 是否预先提取全部图片 PNG | `false` |
| `include_network` | 是否进行合作者 / 竞争者网络分析 | `false` |

### 输出结构

```
~/<scholar_slug>/
├── publications/                 # 原始 PDF
└── analysis/
    ├── manifest.json             # 论文索引
    ├── processed/<slug>/         # 解析后的文本、表格、图注
    ├── papers/<slug>_reading.md  # 逐篇精读报告
    ├── methods_code/<slug>_methods.md  # 方法复现代码
    ├── network/                  # 作者网络（可选）
    ├── reports/                  # 研究轨迹综述（.md / .docx）
    └── INDEX.md                  # 总索引
```

## 🧰 文件说明

| 文件 | 作用 |
|---|---|
| `SKILL.md` | Skill 定义与 Agent 执行规范 |
| `templates/reading_workflow.py` | 完整流水线的 `run_workflow` 编排脚本 |
| `scripts/parse_pdf_text.py` | 快速提取 PDF 文本 + 表格 + 图页索引 |
| `scripts/extract_figure.py` | 按需将指定页面渲染为 300 PPI PNG |
| `scripts/build_network.py` | 从 OpenAlex JSON 构建合作者 / 竞争者表格与交互式网络图 |
| `scripts/export_docx.py` | Markdown → 出版级 Word 导出器 |

### 单独使用脚本

```bash
# 提取 PDF 文本、表格与图注
uv run scripts/parse_pdf_text.py --help

# 按需渲染某一页图片
uv run scripts/extract_figure.py --pdf paper.pdf --pages 5 --dpi 300 --out-dir out/

# Markdown 导出为 Word
uv run scripts/export_docx.py --help
```

## 📐 设计原则

1. **统一命名**：从下载起，所有中间与最终文件均使用同一 `<slug>`
2. **并发安全**：并行子智能体只写各自的文件，汇总文件由单一 Agent 写入
3. **零捏造**：所有数值、样本量、软件版本与参数必须逐字来自原文或已核实的图片

## ⚠️ 说明

- 仅下载开放获取（OA）论文；非 OA 论文需自行获取并放入 `publications/`
- 分析结果由 AI 生成，引用前请核对原文

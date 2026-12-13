#!/usr/bin/env python3
"""Build global collaborator & competitor tables and interactive vis-network HTML from OpenAlex JSONs."""

import argparse
import json
import pathlib
from collections import Counter


def parse_args():
    p = argparse.ArgumentParser(description="Build interactive author network & collaborator/competitor report.")
    p.add_argument("--scholar-id", required=True, help="OpenAlex Author ID (e.g. A5041375911)")
    p.add_argument("--scholar-name", required=True, help="Target scholar display name")
    p.add_argument("--affiliation", default="", help="Target scholar primary institution")
    p.add_argument("--internal-keywords", default="", help="Comma-separated lowercase substrings identifying internal institutions")
    p.add_argument("--works-json", required=True, help="Path to target scholar OpenAlex works JSON")
    p.add_argument("--field-json", action="append", default=[], help="Domain=Path pairs for competitor field JSONs (repeatable)")
    p.add_argument("--output-dir", required=True, help="Output directory for HTML, JSON summary, and Markdown report")
    return p.parse_args()


def main():
    args = parse_args()
    net_dir = pathlib.Path(args.output_dir)
    net_dir.mkdir(parents=True, exist_ok=True)

    target_id = args.scholar_id
    if not target_id.startswith("https://openalex.org/"):
        target_id = f"https://openalex.org/{target_id}"
    short_id = target_id.split("/")[-1]

    internal_kws = [k.strip().lower() for k in args.internal_keywords.split(",") if k.strip()]
    if not internal_kws and args.affiliation:
        internal_kws = [args.affiliation.lower()]

    with open(args.works_json, encoding="utf-8") as f:
        m_works = json.load(f).get("results", [])

    coauthors = {}
    all_coauthor_ids = {target_id}

    for w in m_works:
        yr = w.get("publication_year", 0) or 0
        for a in w.get("authorships", []):
            au = a.get("author") or {}
            aid = au.get("id")
            if not aid or aid == target_id:
                continue
            all_coauthor_ids.add(aid)
            if aid not in coauthors:
                coauthors[aid] = {
                    "id": aid.split("/")[-1],
                    "name": au.get("display_name", "Unknown"),
                    "count": 0,
                    "last_year": yr,
                    "insts": Counter(),
                    "countries": Counter(),
                }
            coauthors[aid]["count"] += 1
            if yr > coauthors[aid]["last_year"]:
                coauthors[aid]["last_year"] = yr
            for inst in a.get("institutions", []):
                if inst.get("display_name"):
                    coauthors[aid]["insts"][inst["display_name"]] += 1
                if inst.get("country_code"):
                    coauthors[aid]["countries"][inst["country_code"]] += 1

    internal, external = [], []
    for aid, info in sorted(coauthors.items(), key=lambda x: (-x[1]["count"], -x[1]["last_year"])):
        top_inst = info["insts"].most_common(1)[0][0] if info["insts"] else "Unknown"
        top_country = info["countries"].most_common(1)[0][0] if info["countries"] else "?"
        rec = {
            "id": info["id"],
            "name": info["name"],
            "count": info["count"],
            "last_year": info["last_year"],
            "top_inst": top_inst,
            "top_country": top_country,
        }
        inst_l = top_inst.lower()
        if any(k in inst_l for k in internal_kws):
            internal.append(rec)
        else:
            external.append(rec)

    comp_map = {}
    for spec in args.field_json:
        if "=" in spec:
            domain, fpath = spec.split("=", 1)
        else:
            domain, fpath = "Same Field", spec
        with open(fpath, encoding="utf-8") as f:
            works = json.load(f).get("results", [])
        for w in works:
            cids = set(w.get("corresponding_author_ids") or [])
            auths = w.get("authorships", [])
            if not cids and auths:
                last_id = (auths[-1].get("author") or {}).get("id")
                if last_id:
                    cids.add(last_id)
            for a in auths:
                au = a.get("author") or {}
                aid = au.get("id")
                if not aid or aid in all_coauthor_ids:
                    continue
                if aid not in cids and not a.get("is_corresponding"):
                    continue
                if aid not in comp_map:
                    comp_map[aid] = {
                        "id": aid.split("/")[-1],
                        "name": au.get("display_name", "Unknown"),
                        "papers": 0,
                        "citations": 0,
                        "domains": set(),
                        "insts": Counter(),
                        "countries": Counter(),
                        "top_paper": (0, ""),
                    }
                c = comp_map[aid]
                c["papers"] += 1
                cit = w.get("cited_by_count", 0) or 0
                c["citations"] += cit
                c["domains"].add(domain)
                title = w.get("display_name", "")
                yr = w.get("publication_year", "")
                if cit >= c["top_paper"][0]:
                    c["top_paper"] = (cit, f"{title} ({yr})")
                for inst in a.get("institutions", []):
                    if inst.get("display_name"):
                        c["insts"][inst["display_name"]] += 1
                    if inst.get("country_code"):
                        c["countries"][inst["country_code"]] += 1

    competitors = []
    for aid, c in sorted(comp_map.items(), key=lambda x: (-x[1]["papers"], -x[1]["citations"]))[:25]:
        top_inst = c["insts"].most_common(1)[0][0] if c["insts"] else "Unknown"
        top_country = c["countries"].most_common(1)[0][0] if c["countries"] else "?"
        competitors.append({
            "id": c["id"],
            "name": c["name"],
            "papers": c["papers"],
            "citations": c["citations"],
            "domains": sorted(list(c["domains"])),
            "top_inst": top_inst,
            "top_country": top_country,
            "top_paper": c["top_paper"][1],
        })

    summary = {
        "scholar": {"name": args.scholar_name, "id": short_id, "affiliation": args.affiliation},
        "internal_top15": internal[:15],
        "external_top20": external[:20],
        "competitors_top20": competitors[:20],
    }
    with open(net_dir / "network_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    nodes = [{
        "id": "CORE_PI",
        "label": f"{args.scholar_name}\n({args.affiliation})" if args.affiliation else args.scholar_name,
        "group": "core",
        "value": 40,
        "title": f"{args.scholar_name} ({short_id}) - {args.affiliation}",
    }]
    edges = []

    for r in internal[:15]:
        nid = r["id"]
        nodes.append({
            "id": nid, "label": r["name"], "group": "internal", "value": 10 + r["count"] * 2,
            "title": f"{r['name']} ({nid})<br>机构: {r['top_inst']} ({r['top_country']})<br>合作论文数: {r['count']} (最近: {r['last_year']})",
        })
        edges.append({"from": "CORE_PI", "to": nid, "value": r["count"], "title": f"Co-authored: {r['count']} papers"})

    for r in external[:18]:
        nid = r["id"]
        nodes.append({
            "id": nid, "label": r["name"], "group": "external", "value": 10 + r["count"] * 2,
            "title": f"{r['name']} ({nid})<br>机构: {r['top_inst']} ({r['top_country']})<br>合作论文数: {r['count']} (最近: {r['last_year']})",
        })
        edges.append({"from": "CORE_PI", "to": nid, "value": r["count"], "title": f"External collaborator: {r['count']} papers"})

    for r in competitors[:15]:
        nid = r["id"]
        doms = ", ".join(r["domains"])
        nodes.append({
            "id": nid, "label": r["name"], "group": "competitor", "value": 12 + r["papers"] * 3,
            "title": f"{r['name']} ({nid})<br>机构: {r['top_inst']} ({r['top_country']})<br>方向: {doms}<br>高引论文: {r['papers']} 篇 (总被引 {r['citations']})<br>代表作: {r['top_paper']}",
        })
        edges.append({"from": "CORE_PI", "to": nid, "dashes": True, "color": {"color": "#e74c3c", "opacity": 0.45}, "value": 1, "title": f"Same-field competitor ({doms})"})

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>{args.scholar_name} 全球合作者与竞争者关系图谱 (OpenAlex)</title>
<script src="https://unpkg.com/vis-network/standalone/umd/vis-network.min.js"></script>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #0f172a; color: #f8fafc; }}
  #header {{ padding: 14px 24px; background: #1e293b; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }}
  #legend {{ display: flex; gap: 18px; font-size: 13px; }}
  .dot {{ display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin-right: 6px; vertical-align: middle; }}
  #mynetwork {{ width: 100vw; height: calc(100vh - 60px); }}
</style>
</head>
<body>
<div id="header">
  <div><strong>{args.scholar_name} ({args.affiliation}) 全球学术关系图谱</strong> &nbsp;|&nbsp; 数据来源：OpenAlex</div>
  <div id="legend">
    <span><span class="dot" style="background:#f59e0b"></span>核心 PI</span>
    <span><span class="dot" style="background:#38bdf8"></span>内部团队</span>
    <span><span class="dot" style="background:#34d399"></span>外部主要合作者</span>
    <span><span class="dot" style="background:#f87171"></span>全球同领域主要竞争者/独立团队 (虚线)</span>
  </div>
</div>
<div id="mynetwork"></div>
<script>
const nodes = new vis.DataSet({json.dumps(nodes, ensure_ascii=False)});
const edges = new vis.DataSet({json.dumps(edges, ensure_ascii=False)});
const container = document.getElementById("mynetwork");
const options = {{
  nodes: {{ shape: "dot", font: {{ color: "#f8fafc", size: 13 }} }},
  edges: {{ smooth: {{ type: "continuous" }} }},
  groups: {{
    core: {{ color: {{ background: "#f59e0b", border: "#fef3c7" }}, borderWidth: 3 }},
    internal: {{ color: {{ background: "#38bdf8", border: "#bae6fd" }} }},
    external: {{ color: {{ background: "#34d399", border: "#a7f3d0" }} }},
    competitor: {{ color: {{ background: "#f87171", border: "#fecaca" }} }}
  }},
  physics: {{ stabilization: true, barnesHut: {{ gravitationalConstant: -4500, springLength: 160 }} }},
  interaction: {{ hover: true, tooltipDelay: 100 }}
}};
new vis.Network(container, {{ nodes, edges }}, options);
</script>
</body>
</html>"""

    with open(net_dir / "author_network.html", "w", encoding="utf-8") as f:
        f.write(html)

    lines = [
        f"# {args.scholar_name} ({args.affiliation}) 全球主要合作者与竞争者分析报告",
        "",
        f"> **数据来源**：OpenAlex API（`literature-search-openalex`），基于 {args.scholar_name}（`{short_id}`）发文及同领域高引文献客观统计。",
        "> **交互式作者关系图**：`author_network.html`（用浏览器打开可缩放、拖拽并悬停查看每位学者的机构、论文数与代表作）。",
        "",
        "## 1. 内部核心团队",
        "",
        "| 学者 | OpenAlex ID | 机构 | 国家 | 合作发文数 | 最近合作年份 |",
        "| :--- | :--- | :--- | :---: | :---: | :---: |",
    ]
    for r in internal[:15]:
        lines.append(f"| {r['name']} | `{r['id']}` | {r['top_inst']} | {r['top_country']} | {r['count']} | {r['last_year']} |")

    lines += [
        "",
        "## 2. 全球外部主要合作者（External Collaborators）",
        "",
        "| 学者 | OpenAlex ID | 机构 | 国家 | 合作发文数 | 最近合作年份 |",
        "| :--- | :--- | :--- | :---: | :---: | :---: |",
    ]
    for r in external[:20]:
        lines.append(f"| {r['name']} | `{r['id']}` | {r['top_inst']} | {r['top_country']} | {r['count']} | {r['last_year']} |")

    lines += [
        "",
        "## 3. 全球同领域主要竞争者与独立核心团队（Competitors & Key Field Leaders）",
        "",
        f"> 筛选逻辑：同领域高产/高引通讯作者，且与 {args.scholar_name} 无直接合著关系。",
        "",
        "| 学者 | OpenAlex ID | 机构 | 国家 | 重点方向 | 高引论文数 | 总被引 | 代表作 |",
        "| :--- | :--- | :--- | :---: | :--- | :---: | :---: | :--- |",
    ]
    for r in competitors[:20]:
        doms = ", ".join(r["domains"])
        lines.append(f"| {r['name']} | `{r['id']}` | {r['top_inst']} | {r['top_country']} | {doms} | {r['papers']} | {r['citations']} | {r['top_paper']} |")

    with open(net_dir / "collaborators_and_competitors_report.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"Done! Internal={len(internal)}, External={len(external)}, Competitors={len(competitors)}")


if __name__ == "__main__":
    main()

# Graph Report - idea-map  (2026-10-29)

## Corpus Check
- 4 files · ~3,856 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 75 nodes · 129 edges · 9 communities (7 shown, 2 thin omitted)
- Extraction: 91% EXTRACTED · 9% INFERRED · 0% AMBIGUOUS · INFERRED: 11 edges (avg confidence: 0.85)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- 工作流
- T 类：变换型（d +1）
- load
- cmd_render_svg
- 跑通的完整例子
- idea_map.py
- cmd_annotate
- cmd_d2
- cmd_frontier

## God Nodes (most connected - your core abstractions)
1. `load()` - 13 edges
2. `main()` - 13 edges
3. `cmd_frontier()` - 9 edges
4. `cmd_add()` - 8 edges
5. `cmd_render_svg()` - 8 edges
6. `工作流` - 8 edges
7. `cmd_sweep()` - 7 edges
8. `_layout()` - 7 edges
9. `cmd_annotate()` - 7 edges
10. `T 类：变换型（d +1）` - 7 edges

## Surprising Connections (you probably didn't know these)
- `main()` --indirect_call--> `cmd_init()`  [INFERRED]
  scripts/idea_map.py → scripts/idea_map.py  _Bridges community 6 → community 2_
- `main()` --indirect_call--> `cmd_frontier()`  [INFERRED]
  scripts/idea_map.py → scripts/idea_map.py  _Bridges community 8 → community 2_
- `main()` --indirect_call--> `cmd_harvest()`  [INFERRED]
  scripts/idea_map.py → scripts/idea_map.py  _Bridges community 5 → community 2_
- `main()` --indirect_call--> `cmd_render_svg()`  [INFERRED]
  scripts/idea_map.py → scripts/idea_map.py  _Bridges community 3 → community 2_
- `main()` --indirect_call--> `cmd_d2()`  [INFERRED]
  scripts/idea_map.py → scripts/idea_map.py  _Bridges community 7 → community 2_

## Import Cycles
- None detected.

## Communities (9 total, 2 thin omitted)

### Community 0 - "工作流"
Cohesion: 0.14
Nodes (13): Phase 0｜钉住起点, Phase 1｜铺开广度（相似型，故意平庸）, Phase 2｜换边（第一次真正开始）, Phase 3｜让工具来引导（这是"不断引导"的部分）, Phase 4｜收割候选, Phase 5｜外部查重（不能省）, Phase 6｜交付：**先出图，少写话**, 参考资料 (+5 more)

### Community 1 - "T 类：变换型（d +1）"
Cohesion: 0.17
Nodes (11): S 类：相似型（d 不增加）, T 类：变换型（d +1）, 使用纪律, 前提类, 反打磨类, 度量类, 时间 / 因果类, 算子表：图上的边 (+3 more)

### Community 2 - "load"
Cohesion: 0.36
Nodes (8): children_of(), cmd_add(), cmd_show(), cmd_stats(), cmd_sweep(), fmt_node(), load(), main()

### Community 3 - "cmd_render_svg"
Cohesion: 0.22
Nodes (6): cmd_drawio(), esc(), cmd_render_svg(), _layout(), walk(), trunc()

### Community 4 - "跑通的完整例子"
Cohesion: 0.22
Nodes (8): N16　不度量新颖度，度量"废弃方案复活成功率", N17　借生态演替的"土壤种子库"机制, N18　否定意见写成"可执行的刽子手测试套件", 收割区三个候选（d=3）, 框架图, 结果概览, 跑通的完整例子, 这个例子教了什么

### Community 5 - "idea_map.py"
Cohesion: 0.32
Nodes (3): cmd_harvest(), family_root(), path_to()

### Community 6 - "cmd_annotate"
Cohesion: 0.33
Nodes (4): by_id(), cmd_annotate(), cmd_init(), save()

## Knowledge Gaps
- **2 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `_layout()` connect `cmd_render_svg` to `load`, `idea_map.py`, `cmd_d2`?**
  _High betweenness centrality (0.031) - this node is a cross-community bridge._
- **Are the 11 inferred relationships involving `main()` (e.g. with `cmd_add()` and `cmd_annotate()`) actually correct?**
  _`main()` has 11 INFERRED edges - model-reasoned connections that need verification._
- **Should `工作流` be split into smaller, more focused modules?**
  _Cohesion score 0.14285714285714285 - nodes in this community are weakly interconnected._
- **Why does `cmd_d2()` connect `cmd_d2` to `load`, `cmd_render_svg`, `idea_map.py`?**
  _High betweenness centrality (0.028) - this node is a cross-community bridge._
- **Why does `cmd_render_svg()` connect `cmd_render_svg` to `load`, `idea_map.py`?**
  _High betweenness centrality (0.024) - this node is a cross-community bridge._
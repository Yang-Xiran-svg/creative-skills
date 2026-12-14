#!/usr/bin/env python3
"""
idea_map.py — 想法图的记账员与向导

给"思维导图式创新"提供可计算的东西：
  1) 距离 d（新颖度的代理量）——只由变换型算子累加
  2) 引导（frontier）——决定下一轮该扩张哪里、用什么算子与机制类别，含探索率 ε
  3) 查重（dedup）——多源外部检索，失败即明确降级，不留"假装查过"
  4) 评测（eval）——把"比裸跑好"变成可量的数（词面相似度代理，非 embedding）

只依赖标准库。图的存储是一个 JSON 文件。

用法速查：
  init     建图
  add      加节点（T12 必须给 --domain；建议给 --mech）
  sweep    Phase 1.5 铺边：给每条没被推过的枝配一个变换算子
  frontier 向导：本轮该往哪长（ε 锚在机制类别/借域上，不随算子用尽而失效）
  harvest  收割候选（距离够 + 可行够），附完整路径
  dedup    外部查重（arXiv / OpenAlex / Semantic Scholar，带无代理回退）
  eval     度量：候选到显然解集的距离、候选间多样性、查重命中率
  annotate 回写查重结论 / 改状态（promote 有硬门禁）
  show     表格视图
  svg      分层框架图（--collapse-similar 折叠已封存的相似型枝）
  d2       D2 文本源码
  drawio   draw.io 原生可编辑文件
  stats    统计
"""

import argparse
import json
import random
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

SIM_OPS = {"S1", "S2", "S3"}
TRANSFORM_OPS = {f"T{i}" for i in range(1, 17)}
ALL_OPS = SIM_OPS | TRANSFORM_OPS

OP_NAMES = {
    "S1": "换例子", "S2": "具体化", "S3": "相加",
    "T1": "反转", "T2": "删前提", "T3": "极端约束", "T4": "换主体",
    "T5": "换受益者", "T6": "换时间尺度", "T7": "换失效", "T8": "换度量",
    "T9": "换载体", "T10": "外部性转移", "T11": "逆因果", "T12": "借机制",
    "T13": "限信息", "T14": "借失败", "T15": "换层级", "T16": "换对象",
    "SEED": "起点",
}

OP_QUESTIONS = {
    "T1": "做相反的事会怎样？",
    "T2": "哪个大家都默认成立的前提可以删掉？",
    "T3": "0 预算 / 1 小时 / 绝不许出错，会怎么做？",
    "T4": "换一个角色来做、或来读？",
    "T5": "真正为谁做？换一个受益者。",
    "T6": "一次 / 永久 / 十年后回看？",
    "T7": "如果它故意失败会怎样？能不能把 bug 变 feature？",
    "T8": "不优化 A，改优化它的导数、方差或尾部？",
    "T9": "从文档换成动作 / 环境 / 合约 / 数据结构？",
    "T10": "把成本或收益挪给别人、挪到别处？",
    "T11": "从期望结果倒推：必须成立什么？只看那个必要条件。",
    "T12": "从一个完全不相干的学科借一个具体机制。",
    "T13": "让做决定的人只知道 10% 的信息？",
    "T14": "那个学科里最著名的失败案例是什么？照它的反面做。",
    "T15": "太细往上抽一层，太粗往下扎一层。",
    "T16": "把主语换掉：换团队 / 换产品 / 换人群。",
}

DEAD_STATUS = {"dead", "archived", "rejected"}

# T12 的学科池：与 references/operators.md 保持一致。
# 规则"每条枝不得重复借同一个学科"以前只写在文档里、靠自觉；现在由 --domain 强制并可校验。
BORROW_DOMAINS = [
    "免疫系统", "编译器优化", "民事诉讼程序", "生态演替", "电路板调试",
    "流行病学溯源", "形式化证明", "供应链库存", "航空事故调查", "林火管理",
    "央行货币政策", "戏剧排练", "珊瑚礁共生",
]

# 注意说明词：promote 门禁与 stats 会扫这些词，出现即视为"新颖性未落地"
UNVERIFIED_MARKS = ("未查重", "未验证", "查重失败", "待判读", "待补")


def norm(s):
    return " ".join((s or "").strip().lower().split())


def mech_of(n):
    """机制类别：模型自填，缺失时退化为算子名（保证 old maps 仍可算）。"""
    return norm(n.get("mech")) or f"op:{n.get('op')}"


def branch_domains(node_id, index, data):
    """该节点所在根分支里已经借过的学科集合。"""
    root = family_root(node_id, index)
    ids = {root}
    changed = True
    while changed:  # 沿 parent 链收集分支成员
        changed = False
        for n in data["nodes"]:
            if n.get("parent") in ids and n["id"] not in ids:
                ids.add(n["id"])
                changed = True
    return {norm(n.get("domain")) for n in data["nodes"]
            if n["id"] in ids and n.get("domain")}, ids


# ---------------------------------------------------------------- io helpers
def load(path):
    p = Path(path)
    if not p.exists():
        sys.exit(f"找不到图文件：{path}\n先跑 init。")
    return json.loads(p.read_text(encoding="utf-8"))


def save(path, data):
    Path(path).write_text(
        json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def by_id(data):
    return {n["id"]: n for n in data["nodes"]}


def children_of(data):
    kids = defaultdict(list)
    for n in data["nodes"]:
        if n.get("parent"):
            kids[n["parent"]].append(n)
    return kids


def path_to(node_id, index):
    chain, cur = [], index.get(node_id)
    while cur is not None:
        chain.append(cur)
        cur = index.get(cur.get("parent"))
    return list(reversed(chain))


def fmt_node(n, width=None):
    idea = n["idea"]
    if width and len(idea) > width:
        idea = idea[: width - 1] + "…"
    return f"{n['id']}(d={n['depth']},f={n['feas']}) {idea}"


# ---------------------------------------------------------------- commands
def cmd_init(args):
    if Path(args.map).exists() and not args.force:
        sys.exit(f"{args.map} 已存在。加 --force 覆盖。")
    data = {
        "problem": args.problem,
        "criteria": args.criteria or "",
        "created": args.map,
        "round": 0,
        "nodes": [
            {
                "id": "N0", "parent": None, "op": "SEED", "idea": args.problem,
                "depth": 0, "feas": 5, "status": "open", "note": "",
            }
        ],
    }
    save(args.map, data)
    print(f"建图完成：{args.map}")
    print(f"  起点 N0：{args.problem}")
    if args.criteria:
        print(f"  判据：{args.criteria}")
    print("\n下一步：Phase 1 用 S1/S2/S3 铺 15-25 个邻居节点，把平庸答案全部封存。")


def cmd_add(args):
    data = load(args.map)
    index = by_id(data)
    parent = index.get(args.parent)
    if parent is None:
        sys.exit(f"没有这个父节点：{args.parent}")
    op = args.op.strip().upper()
    if op not in ALL_OPS:
        sys.exit(f"未知算子 {op}。可用：{sorted(ALL_OPS)}（含名称见 references/operators.md）")

    if op in TRANSFORM_OPS:
        clash = [c for c in children_of(data).get(args.parent, []) if c["op"] == op]
        if clash:
            sys.exit(
                f"反打磨规则：同一个父节点下不能重复使用 {op}（{OP_NAMES.get(op)}）。\n"
                f"  已存在：{clash[0]['id']} {clash[0]['idea']}\n"
                f"  换个算子，或换个父节点。"
            )

    # ── 借域校验：T12/T14 的"学科池不得重复"以前只是文档里的一句话 ──
    domain = (args.domain or "").strip()
    if op == "T12" and not domain:
        sys.exit(
            "T12（借机制）必须用 --domain 写清借的是哪个学科。\n"
            f"  可用学科池：{'、'.join(BORROW_DOMAINS)}\n"
            "  为什么强制：不记来源的跨域类比，最后讲不出新颖性故事，也没法验证是否重复借域。"
        )
    if domain:
        used_dom, ids = branch_domains(args.parent, index, data)
        if norm(domain) in used_dom:
            sys.exit(
                f"反重复借域：这条枝已经借过「{domain}」了。\n"
                f"  分支成员：{', '.join(sorted(ids))}\n"
                "  同一个学科在同一枝上借两次，产出的是同族想法，不是新方向。换个学科。"
            )

    # ── 机制类别校验：同一枝内机制类别不得重复（报告里的"机制类别互斥"落地）──
    mech = (args.mech or "").strip()
    if mech:
        same = [n for n in data["nodes"] if mech_of(n) == norm(mech)]
        if same:
            print(
                f"⚠ 机制类别「{mech}」图里已经出现过（{same[0]['id']} "
                f"{same[0]['idea'][:24]}）。收敛时要求候选机制类别互不相同，这里会算重复。"
            )

    nid = f"N{len(data['nodes'])}"
    inc = 0 if op in SIM_OPS else 1
    node = {
        "id": nid, "parent": args.parent, "op": op, "idea": args.idea,
        "depth": parent["depth"] + inc, "feas": args.feas,
        "status": args.status, "note": args.note,
        "mech": (args.mech or "").strip(), "domain": (args.domain or "").strip(),
    }
    data["nodes"].append(node)
    save(args.map, data)

    tag = "" if op in TRANSFORM_OPS else "  (相似型，距离不增)"
    extra = []
    if node["mech"]:
        extra.append(f'机制类别={node["mech"]}')
    if node["domain"]:
        extra.append(f'借域={node["domain"]}')
    print(f"+ {fmt_node(node)}  [{op} {OP_NAMES.get(op,'')}]{tag}"
          + ("  " + "，".join(extra) if extra else ""))
    if node["depth"] >= 3 and node["feas"] >= 3:
        print(f"  ↑ 已进入收割区。记得跑 dedup 做外部查重，再 annotate 回写。")


def family_root(node_id, index):
    """该节点所属的根分支：N0 之下第一层祖先（自己就是第一层时返回自己）。"""
    chain = path_to(node_id, index)
    if len(chain) >= 2:
        return chain[1]["id"]
    return chain[0]["id"] if chain else node_id


def cmd_frontier(args):
    data = load(args.map)
    kids = children_of(data)
    index = by_id(data)
    rnd = random.Random(args.seed)

    round_no = data.get("round", 0) + 1
    data["round"] = round_no

    live = [n for n in data["nodes"] if n["status"] not in DEAD_STATUS]
    leaves = [n for n in live if not kids.get(n["id"])]
    if not leaves:
        print("没有待扩张的叶节点了。要么图已经长完，要么都标成了 dead。")
        save(args.map, data)
        return

    max_depth = max(n["depth"] for n in leaves)
    deep = [n for n in leaves if n["depth"] == max_depth]
    rest = [n for n in leaves if n["depth"] < max_depth]
    rest.sort(key=lambda n: (-n["depth"], -n["feas"]))

    chosen = deep[: args.branch]
    for n in rest:
        if len(chosen) >= args.branch:
            break
        chosen.append(n)

    # ── 孤儿配额 ────────────────────────────────────────────────
    # 按深度选枝会让"底部没人碰过的枝"永远排不进候选：富者愈富。
    # 每 orphan_every 轮强制把一个从未被建议过的叶节点拉进来。
    fam_of = {n["id"]: family_root(n["id"], index) for n in live}
    fam_size = Counter(fam_of.values())
    # 哪些分支从来没有被推过一步（整条枝里一个 T 节点都没有）
    fam_has_t = {r: False for r in fam_size}
    for n in live:
        if n["op"] in TRANSFORM_OPS:
            fam_has_t[fam_of[n["id"]]] = True

    orphan = None
    if not args.no_orphan and round_no % max(1, args.orphan_every) == 0:
        starved = [n for n in leaves if n.get("suggested", 0) == 0]
        if starved:
            # 优先级：整条枝没被推过 > 分支最小 > 可行性最高 > 最浅
            starved.sort(key=lambda n: (
                0 if not fam_has_t.get(fam_of[n["id"]], True) else 1,
                fam_size[fam_of[n["id"]]],
                -n["feas"],
                n["depth"],
            ))
            cand = starved[0]
            if cand["id"] not in {n["id"] for n in chosen}:
                chosen.append(cand)
                orphan = cand

    used_global = Counter(n["op"] for n in data["nodes"] if n["op"] in TRANSFORM_OPS)

    # ── ε 的锚点：机制类别 / 借域，而不是算子身份 ──────────────────
    # 旧实现把探索条件写成"全局没用过的算子"，只有 16 个算子 → 用满即永久失效，
    # 且 ε 退化后仍打印"沿用可行方向"，看起来像在探索。现在改成两级：
    #   1) 机制类别：图里没出现过的类别才算新路（模型自己写的 mech）
    #   2) 借域：学科池里还没被任何枝借过的学科
    # 只要还有新类别或新借域，ε 就永远能触发，与算子是否用尽无关。
    used_mechs = {mech_of(n) for n in data["nodes"]} - {"op:SEED"}
    used_doms = {norm(n.get("domain")) for n in data["nodes"] if n.get("domain")}
    fresh_doms = [d for d in BORROW_DOMAINS if norm(d) not in used_doms]

    def fresh_hint(node):
        """给这个节点挑一个"整张图还没借过的学科"，作为 T12 的强制落点。"""
        bdom, _ = branch_domains(node["id"], index, data)
        ok = [d for d in (fresh_doms or BORROW_DOMAINS) if norm(d) not in bdom]
        return ok[0] if ok else None

    print(f"问题：{data['problem']}")
    extra = "（含 1 个孤儿配额）" if orphan else ""
    print(f"第 {round_no} 轮  ε={args.epsilon}  最深分支 d={max_depth}  "
          f"本轮扩张 {len(chosen)} 个{extra}")
    print(f"已用机制类别 {len(used_mechs)} 个，未借学科 {len(fresh_doms)}/{len(BORROW_DOMAINS)} 个\n")

    for n in chosen:
        used_here = {c["op"] for c in kids.get(n["id"], [])}
        pool = sorted(TRANSFORM_OPS - used_here)
        marks = []
        if n["depth"] == max_depth:
            marks.append("★最深分支，必须扩张")
        if orphan is not None and n["id"] == orphan["id"]:
            unpushed = not fam_has_t.get(fam_of[n["id"]], True)
            marks.append(
                f"☆孤儿配额：这条枝{'从未被推过一步' if unpushed else '长期没被碰'}"
                f"（{fam_size[fam_of[n['id']]]} 个节点），救它别饿死"
            )
        mark = ("  " + "  ".join(marks)) if marks else ""

        if not pool:
            # 先把计数打上再跳过：否则该叶节点会永远被当成"从未被建议过"反复召回。
            n["suggested"] = n.get("suggested", 0) + 1
            print(f"  {fmt_node(n, 46)}{mark}\n     → 这个父节点 T 算子用尽了，换一个父节点。\n")
            continue

        untouched = [op for op in pool if used_global.get(op, 0) == 0]
        explore = rnd.random() < args.epsilon
        if orphan is not None and n["id"] == orphan["id"]:
            pick = rnd.sample(untouched or pool, min(args.suggest, len(untouched or pool)))
            why = "孤儿配额：优先全局未用过的算子，最大化与主枝的差异"
        elif explore:
            src = untouched or pool
            pick = rnd.sample(src, min(args.suggest, len(src)))
            why = ("ε 强制探索：全局未用过的算子"
                   if untouched else "ε 强制探索：算子已用满，改由机制类别/借域换路")
        else:
            pick = rnd.sample(pool, min(args.suggest, len(pool)))
            why = "沿用可行方向"
        names = "、".join(f"{op}({OP_NAMES[op]})" for op in pick)
        print(f"  {fmt_node(n, 46)}{mark}")
        print(f"     → 建议算子：{names}")
        print(f"       理由：{why}")
        if explore:
            hint = fresh_hint(n)
            print("       ε 附加硬条件（本轮新节点必须满足其一，否则不算换了路）：")
            print("         · 机制类别必须是图里没有的（用 --mech 写清，别复用旧类别）")
            if hint:
                print(f"         · 若要借机制，只许借「{hint}」（这条枝还没借过）")
        print()
        n["suggested"] = n.get("suggested", 0) + 1

    # 距离分布提示
    depths = Counter(n["depth"] for n in live)
    dist = "  ".join(f"d={d}:{c}" for d, c in sorted(depths.items()))
    print(f"当前分布  {dist}")
    starved_n = sum(1 for n in leaves if n.get("suggested", 0) == 0)
    if starved_n:
        print(f"孤儿叶节点 {starved_n} 个（从未被建议过；每 {args.orphan_every} 轮强制救一个）")
    if depths.get(max_depth, 0) <= 1 and max_depth < 3:
        print("提示：最深分支若长期只有 1 个节点，说明探索不足，调高 --epsilon。")

    save(args.map, data)


def cmd_harvest(args):
    data = load(args.map)
    index = by_id(data)
    cands = [
        n for n in data["nodes"]
        if n["status"] not in DEAD_STATUS
        and n["depth"] >= args.min_depth
        and n["feas"] >= args.min_feas
    ]
    cands.sort(key=lambda n: (-n["depth"], -n["feas"]))

    if not cands:
        print(f"没有同时满足 d≥{args.min_depth} 且 f≥{args.min_feas} 的节点。")
        print("继续跑 frontier 循环，或者放宽 --min-depth。")
        return

    print(f"候选 {len(cands)} 个（d≥{args.min_depth}, f≥{args.min_feas}）\n")
    for n in cands[: args.top]:
        print("─" * 72)
        print(f"{n['id']}  距离 d={n['depth']}  可行性 f={n['feas']}")
        print(f"想法：{n['idea']}")
        if n.get("mech"):
            print(f"机制类别：{n['mech']}")
        if n.get("domain"):
            print(f"借域：{n['domain']}")
        print("路径：")
        for step in path_to(n["id"], index):
            if step["op"] == "SEED":
                print(f"   起点：{step['idea']}")
            else:
                print(f"   →[{step['op']} {OP_NAMES.get(step['op'],'')}] {step['idea']}")
        note = n.get("note") or "未查重"
        print(f"查重：{note}")
        if not n.get("note"):
            print("      ⚠ 未查重的新颖性声明不可采信，Phase 5 必须跑 dedup 并 annotate。")
            print(f"         python3 scripts/idea_map.py dedup {args.map} --id {n['id']} --query \"关键词\"")
    if len(cands) > args.top:
        print(f"\n（还有 {len(cands) - args.top} 个，用 --top 调大）")

    # 机制类别互斥检查：候选之间同类别 = 假多样性
    shown = cands[: args.top]
    mechs = Counter(mech_of(n) for n in shown)
    if len(shown) > 1:
        dup = {m: c for m, c in mechs.items() if c > 1}
        if dup:
            print("\n⚠ 机制类别重复（收敛时要求互不相同，否则是同一个想法换了说法）：")
            for m, c in dup.items():
                ids = "、".join(n["id"] for n in shown if mech_of(n) == m)
                print(f"   {m} × {c}  ← {ids}")
            print("   补法：对重复的候选补 --mech 重新审一遍，或换一个 T 算子重长一条。")
        else:
            print(f"\n机制类别互斥检查通过：{len(shown)} 个候选落在 {len(mechs)} 个不同类别。")

    # 祖孙关系检查：同一条链上的两个节点不是两个方案，后者只是前者的细化。
    # 报成"两个候选"会让人以为有三个独立机制，实际只有一个。
    flags = []
    for a in shown:
        chain = {x["id"] for x in path_to(a["id"], index)}
        for b in shown:
            if b["id"] in chain and b["id"] != a["id"]:
                flags.append((b["id"], a["id"]))
    if flags:
        print("\n⚠ 候选之间存在上下游关系（后者是前者的细化，不是独立方案）：")
        for up, down in flags:
            print(f"   {down} 在 {up} 的下游 → 收敛时只留下游那个，别当成两个机制")
        print("   想做真正的多方案，得从不同父节点各长一条。")


def cmd_sweep(args):
    """Phase 1.5 铺边：给每条还没被推过一步的枝，配一个变换算子。

    治的就是"19 个 d=0 节点直接进深度优先"这个结构病：
    广度铺完之后必须先横着推一刀，否则大半条枝永远停在 d=0。
    """
    data = load(args.map)
    index = by_id(data)
    root_id = data["nodes"][0]["id"]
    live = [n for n in data["nodes"] if n["status"] not in DEAD_STATUS]

    fam_of = {n["id"]: family_root(n["id"], index) for n in live}
    fam_has_t = defaultdict(bool)
    for n in live:
        if n["op"] in TRANSFORM_OPS:
            fam_has_t[fam_of[n["id"]]] = True

    targets = [
        n for n in live
        if n["parent"] == root_id and not fam_has_t.get(n["id"], False)
    ]
    targets.sort(key=lambda n: (-n["feas"], n["depth"], n["id"]))

    if not targets:
        print("每条枝都已经被推过至少一步了，可以直接进 Phase 3 深度扩张。")
        return

    used = Counter(n["op"] for n in data["nodes"] if n["op"] in TRANSFORM_OPS)
    pool = [op for op in sorted(TRANSFORM_OPS, key=lambda o: (used.get(o, 0), o))]
    rotate = args.rotate

    print(f"还有 {len(targets)} 条枝停在起点没被推过。建议一次推完：\n")
    for i, n in enumerate(targets):
        if rotate:
            # 轮转分配，逼着每条枝走不同方向
            op = pool[i % len(pool)]
        else:
            op = pool[0]
        print(f"  {fmt_node(n, 42)}")
        print(f"     → {op}({OP_NAMES[op]})：{OP_QUESTIONS[op]}")
    print(f"\n一次推完这 {len(targets)} 条枝只需要 {len(targets)} 个节点，"
          f"但能保证没有一条枝饿死。")
    print("推完之后再跑 frontier，它会转成深度扩张。")
    if rotate:
        print("（本次是按全局使用次数轮转分配的算子，对每条枝方向不同。）")


def trunc(s, n):
    out, w = [], 0
    for c in s:
        cw = 2 if ord(c) > 127 else 1
        if w + cw > n:
            return "".join(out) + "…"
        out.append(c)
        w += cw
    return s


_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-/.]+|\s+|.")


def wrap_text(text, width, max_lines=3):
    """按显示宽度折行（中文 2 格、ASCII 1 格），最多 max_lines 行，超了加省略号。

    两个细节，都是渲染出来才发现的：
      · 按 char 折会把 `hunk` 劈成 `hun` + `k`，所以要按 token（英文词整体）折；
      · 一行 32 字会把 d≥3 的收割候选截成「根…」，等于没交付，所以给 3 行。
    """
    lines, cur, cur_w = [], "", 0
    for tok in _TOKEN_RE.findall(text):
        tw = sum(2 if ord(c) > 127 else 1 for c in tok)
        if cur and cur_w + tw > width:
            lines.append(cur.rstrip())
            cur, cur_w = "", 0
            if len(lines) >= max_lines:
                break
        if not cur and tok.isspace():
            continue
        cur += tok
        cur_w += tw
    else:
        if cur.strip():
            lines.append(cur.strip())
    if len(lines) > max_lines:
        lines = lines[:max_lines]
    # 原文没放完 → 末行补省略号
    consumed = sum(len(x) for x in lines)
    if consumed < len(text.strip()) and lines:
        lines[-1] = lines[-1][:-1] + "…" if len(lines[-1]) > 1 else lines[-1] + "…"
    return lines or [""]


def _collapsed_nodes(data, enabled=True):
    """折叠"从未被扩张过"的相似型 d=0 叶节点，返回 (节点列表, 折叠数量)。

    d=0 那一列通常是 15-20 个"任何人都会想到"的节点：它把画布撑高，
    也让 d=1 的扇形边糊成一片。这些节点在编辑器里几乎不可能是你要点的那个，
    所以默认折成一个封存框——它们仍在 JSON 里（否决档案），只是不占版面。
    """
    nodes = list(data["nodes"])
    if not enabled:
        return nodes, 0
    kids_all = children_of(data)
    hidden = [n for n in nodes
              if n["depth"] == 0 and n["op"] in SIM_OPS
              and not kids_all.get(n["id"])
              and n["status"] not in DEAD_STATUS]
    if not hidden:
        return nodes, 0
    hid = {n["id"] for n in hidden}
    nodes = [n for n in nodes if n["id"] not in hid]
    nodes.append({
        "id": "__SEALED__", "parent": None, "op": "S1",
        "idea": f"已封存 {len(hidden)} 条相似型想法（未展开；完整内容见 map.json / show）",
        "depth": 0, "feas": 3, "status": "open", "note": "",
        "head": "封存",
    })
    return nodes, len(hidden)


def _layout(data, nodes=None):
    """分层列布局：深度=列，同层竖向排列。svg 和 drawio 共用。

    nodes 可传入过滤后的节点列表（svg --collapse-similar 用它折叠已封存的枝）。
    """
    nodes = list(data["nodes"] if nodes is None else nodes)
    kids = defaultdict(list)
    for n in nodes:
        if n.get("parent"):
            kids[n["parent"]].append(n)
    ordered = []

    def walk(n):
        ordered.append(n)
        for c in kids.get(n["id"], []):
            walk(c)

    walk(nodes[0])
    seen = {n["id"] for n in ordered}
    ordered += [n for n in nodes if n["id"] not in seen]  # 兜住孤立节点

    cols = defaultdict(list)
    for n in ordered:
        cols[n["depth"]].append(n)
    ncol = max(cols) + 1
    max_rows = max(len(v) for v in cols.values())
    for d, col in cols.items():
        for i, n in enumerate(col):
            n["_c"], n["_r"] = d, i
            n["_off"] = (max_rows - len(col)) / 2.0   # 每列垂直居中
    return ordered, kids, ncol, max_rows


def cmd_render_svg(args):
    """画成分层框架图（SVG）：深度=列，同层节点竖向排列。

    不用横向扇形树——叶子一多宽度就爆掉，缩放后谁也看不清。
    分层列布局宽度只跟层数有关，跟节点数无关，永远可读。
    """
    data = load(args.map)
    nodes, sealed = _collapsed_nodes(data, getattr(args, "collapse_similar", False))
    ordered, kids, ncol, max_rows = _layout(data, nodes)

    COLW, ROWH, BW, BH = 268, 100, 230, 80
    mx, my = 26, 26
    width = int(mx * 2 + ncol * COLW - (COLW - BW))
    height = int(my * 2 + max_rows * ROWH + 30)

    px = lambda n: mx + n["_c"] * COLW
    py = lambda n: my + (n["_r"] + n["_off"]) * ROWH
    esc = lambda t: t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    fill = {0: "#eef1f4", 1: "#dfeaf5", 2: "#cbe0f2", 3: "#b3d2ec", 4: "#9bc3e5"}
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" style="max-width:{width}px;height:auto" '
        f'preserveAspectRatio="xMidYMid meet" '
        f'font-family="-apple-system,Segoe UI,Helvetica,Arial,Noto Sans CJK SC,sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]

    # 列标题
    for d in range(ncol):
        out.append(
            f'<text x="{mx + d * COLW + 4}" y="16" font-size="10" fill="#9aa7b4">'
            f'd={d}　{"起点/相似型" if d == 0 else "变换 ×" + str(d)}</text>'
        )

    # 先画边
    # 根部到 d=1 列往往是十几路扇形，逐条画会把整列糊死 → 走一条干线加短枝
    root = data["nodes"][0]
    bus = kids.get(root["id"], [])
    skip = set()
    if len(bus) > 3:
        bx = px(root) + BW + 34
        ys = [py(c) + BH / 2 for c in bus]
        out.append(
            f'<path d="M{px(root) + BW:.1f},{py(root) + BH / 2:.1f} H{bx:.1f}" '
            f'fill="none" stroke="#b6bfc9" stroke-width="1.2"/>'
        )
        out.append(
            f'<path d="M{bx:.1f},{min(ys):.1f} V{max(ys):.1f}" '
            f'fill="none" stroke="#b6bfc9" stroke-width="1.2"/>'
        )
        for c, y in zip(bus, ys):
            out.append(
                f'<path d="M{bx:.1f},{y:.1f} H{px(c) + BW:.1f}" '
                f'fill="none" stroke="#b6bfc9" stroke-width="1.2"/>'
            )
        skip = {c["id"] for c in bus}

    for n in ordered:
        for c in kids.get(n["id"], []):
            if c["id"] in skip:
                continue
            x1, y1 = px(n) + BW, py(n) + BH / 2
            x2, y2 = px(c), py(c) + BH / 2
            mid = (x1 + x2) / 2
            hot = c["depth"] >= 3 and c["feas"] >= 3
            col = "#2e8b57" if hot else "#b6bfc9"
            out.append(
                f'<path d="M{x1:.1f},{y1:.1f} C{mid:.1f},{y1:.1f} {mid:.1f},{y2:.1f} '
                f'{x2:.1f},{y2:.1f}" fill="none" stroke="{col}" stroke-width="1.2"/>'
            )
            out.append(
                f'<text x="{mid:.1f}" y="{(y1 + y2) / 2 - 3:.1f}" font-size="9" '
                f'fill="#7a8794" text-anchor="middle">{c["op"]}</text>'
            )

    # 再画节点
    for n in ordered:
        dead = n.get("status") in DEAD_STATUS
        hot = n["depth"] >= 3 and n["feas"] >= 3 and not dead
        bfill = "#f2f2f2" if dead else fill.get(n["_c"], "#86b7e0")
        stroke = "#2e8b57" if hot else ("#c8c8c8" if dead else "#8fa4b8")
        out.append(
            f'<rect x="{px(n):.1f}" y="{py(n):.1f}" width="{BW}" height="{BH}" rx="7" '
            f'fill="{bfill}" stroke="{stroke}" stroke-width="{2.4 if hot else 1.0}"/>'
        )
        head = n.get("head") or ("起点" if n["op"] == "SEED"
                                 else f'{n["id"]} · {OP_NAMES.get(n["op"], "")}')
        out.append(
            f'<text x="{px(n) + 9:.1f}" y="{py(n) + 16:.1f}" font-size="9" '
            f'fill="#68757f">{esc(head)}　d{n["depth"]}·f{n["feas"]}</text>'
        )
        lines = wrap_text(n["idea"], 21, max_lines=3)
        for li, line in enumerate(lines):
            out.append(
                f'<text x="{px(n) + 9:.1f}" y="{py(n) + 33 + li * 14:.1f}" '
                f'font-size="11" fill="#1d2733">{esc(line)}</text>'
            )

    out.append(
        f'<text x="{mx}" y="{height - 9}" font-size="9.5" fill="#8b98a5">'
        f'{len(data["nodes"])} nodes · round {data.get("round", 0)} · '
        f'绿框 = 收割候选 (d≥3, f≥3) · 每列 = 距起点几次变换</text>'
    )
    out.append("</svg>")
    svg = "\n".join(out)

    target = args.output or str(Path(args.map).with_suffix(".svg"))
    Path(target).write_text(svg, encoding="utf-8")
    print(f"预览图（SVG）：{target}")
    print("  SVG 只适合看；要给别人改就交付 drawio（默认交付格式）。"
          "贴文档/PPT 才加 --png。")
    print(f"  {len(data['nodes'])} 个节点，{ncol} 列，最深 d={ncol - 1}，{width}×{height}px")

    if args.png:
        png_path = Path(target).with_suffix(".png")
        png = str(png_path)
        try:
            proc = subprocess.run(
                ["chromium", "--headless", "--disable-gpu", "--no-sandbox",
                 "--hide-scrollbars", f"--screenshot={png}",
                 f"--window-size={width},{height}",
                 f"--force-device-scale-factor={args.scale}",
                 str(Path(target).resolve())],
                check=True, capture_output=True, timeout=180, text=True,
            )
            # chromium 加载失败时仍然退出 0 —— 必须自己验文件，
            # 否则会打印"PNG：…"却什么都没产出（snap 版读不到 /tmp 就是这种坑）。
            if png_path.exists() and png_path.stat().st_size > 0:
                print(f"  PNG：{png}")
            else:
                log = (proc.stderr or "").strip().splitlines()
                hint = log[-1][:120] if log else "无 stderr 输出"
                print(f"  ⚠ PNG 没生成（chromium 退出 0 但没写出文件）：{hint}")
                print("     常见原因：snap 版 chromium 读不到 /tmp 下的文件，"
                      "把图输出到 $HOME 下再试。SVG 不受影响。")
        except Exception as e:
            print(f"  ⚠ PNG 导出失败（{e.__class__.__name__}），SVG 可正常使用")


# ---------------------------------------------------------------- 外部检索
def _fetch(url, timeout=25, retries=2):
    """先按环境代理取，失败再强制直连取。两次都失败才抛。

    这台机器上真踩过：shell 里留着失效的 http_proxy=127.0.0.1:7897，
    urllib 默认尊重环境变量 → 所有查重请求 ConnectionRefused，
    而旧版 SKILL.md 只给了一段裸 urllib 脚本，失败后查重被静默跳过。
    """
    errs = []
    openers = [
        ("env-proxy", urllib.request.build_opener()),
        ("direct", urllib.request.build_opener(urllib.request.ProxyHandler({}))),
    ]
    for label, op in openers:
        for attempt in range(retries):
            try:
                req = urllib.request.Request(
                    url, headers={"User-Agent": "idea-map/2.1 (+dedup)"}
                )
                with op.open(req, timeout=timeout) as r:
                    return r.read(), label
            except Exception as e:
                errs.append(f"{label}#{attempt + 1}:{type(e).__name__}")
                time.sleep(0.3 * (attempt + 1))
    raise RuntimeError(", ".join(errs))


def _src_arxiv(q, limit, timeout):
    url = ("https://export.arxiv.org/api/query?search_query="
           + urllib.parse.quote(f"all:{q}")
           + f"&max_results={limit}&sortBy=relevance")
    raw, how = _fetch(url, timeout)
    NS = "{http://www.w3.org/2005/Atom}"
    root = ET.fromstring(raw)
    hits = []
    for e in root.findall(NS + "entry"):
        aid = (e.findtext(NS + "id") or "").split("/abs/")[-1]
        hits.append({
            "source": "arXiv", "id": aid,
            "title": " ".join((e.findtext(NS + "title") or "").split()),
            "year": (e.findtext(NS + "published") or "")[:4],
            "url": f"https://arxiv.org/abs/{aid}",
        })
    return hits, how


def _src_openalex(q, limit, timeout):
    url = ("https://api.openalex.org/works?search=" + urllib.parse.quote(q)
           + f"&per-page={limit}&mailto=idea-map@localhost")
    raw, how = _fetch(url, timeout)
    payload = json.loads(raw)
    hits = []
    for w in (payload.get("results") or [])[:limit]:
        hits.append({
            "source": "OpenAlex",
            "id": (w.get("doi") or w.get("id") or "").replace("https://doi.org/", "doi:"),
            "title": w.get("title") or "",
            "year": str(w.get("publication_year") or ""),
            "url": w.get("doi") or w.get("id") or "",
        })
    return hits, how


def _src_s2(q, limit, timeout):
    url = ("https://api.semanticscholar.org/graph/v1/paper/search?query="
           + urllib.parse.quote(q)
           + f"&limit={limit}&fields=title,year,venue,externalIds")
    raw, how = _fetch(url, timeout)
    payload = json.loads(raw)
    hits = []
    for w in (payload.get("data") or [])[:limit]:
        hits.append({
            "source": "S2", "id": (w.get("externalIds") or {}).get("DOI") or "",
            "title": w.get("title") or "", "year": str(w.get("year") or ""),
            "url": "https://www.semanticscholar.org/paper/" + (w.get("paperId") or ""),
        })
    return hits, how


SOURCES = {"arxiv": _src_arxiv, "openalex": _src_openalex, "s2": _src_s2}


def _tokens(s):
    """词面比较用的 token：拉丁词 + 中文单字 + 中文二元组。

    用 Counter 而不是 set：Jaccard 在"两句中文几乎不共享二元组"时会一律归零，
    指标饱和到 1.0 就失去分辨力；余弦在有部分重叠时能给梯度。
    """
    s = norm(s)
    toks = Counter(re.findall(r"[a-z][a-z0-9\-]{2,}", s))
    cjk = re.findall(r"[\u4e00-\u9fff]", s)
    toks.update(cjk)
    toks.update("".join(p) for p in zip(cjk, cjk[1:]))
    return toks


def sim(a, b):
    """词面余弦相似度 0~1。跨语言时为 0，属预期（会单独警告）。"""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    dot = sum(v * tb[k] for k, v in ta.items() if k in tb)
    na = sum(v * v for v in ta.values()) ** 0.5
    nb = sum(v * v for v in tb.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def judge(max_sim):
    """机器判读（仅提示）：命中面太宽就是"已存在"，中间带是"同族"。"""
    if max_sim >= 0.42:
        return "已存在（机器判读，需人工复核）"
    if max_sim >= 0.18:
        return "同族已有（机器判读，需人工复核）"
    return "未命中（弱证据，关键词检索天然漏检）"


def cmd_dedup(args):
    """Phase 5：外部查重。可以失败，但不许假装成功。"""
    data = load(args.map)
    index = by_id(data)
    kids = children_of(data)

    if args.id:
        nodes = [index[n] for n in args.id if n in index]
        missing = [n for n in args.id if n not in index]
        if missing:
            sys.exit(f"没有这些节点：{', '.join(missing)}")
    else:
        nodes = [n for n in data["nodes"]
                 if n["status"] not in DEAD_STATUS
                 and n["depth"] >= args.min_depth and n["feas"] >= args.min_feas]
    if not nodes:
        print("没有需要查重的节点。先跑 harvest 看收割区。")
        return

    srcs = [x.strip() for x in args.sources.split(",") if x.strip()]
    bad = [x for x in srcs if x not in SOURCES]
    if bad or not srcs:
        sys.exit(f"未知检索源 {bad}。可用：{', '.join(SOURCES)}")
    args.sources = srcs

    queries = args.query or []
    if not queries and not args.id:
        sys.exit("跑查重要给 --query（建议 3-5 个英文关键词，用空格分隔）。"
                 "中文长句在多数学术源上命中率极低。")
    if args.dry_run:
        for n in nodes:
            print(f"{n['id']} 待查：{n['idea'][:60]}")
            print(f"   query={queries or ['<idea 原文>']}  sources={args.sources}")
        return

    stamp = time.strftime("%Y-%m-%d %H:%M")
    all_failed = 0
    for n in nodes:
        qs = queries or [n["idea"]]
        hits, ok, failed, used = [], [], [], set()
        for q in qs:
            for key in args.sources:
                fn = SOURCES[key]
                try:
                    got, how = fn(q, args.limit, args.timeout)
                except Exception as e:
                    failed.append(f"{key}:{type(e).__name__}")
                    print(f"  ⚠ {key} 源不可用（{e}）")
                    continue
                ok.append(f"{key}/{how}")
                for h in got:
                    if h["title"] and h["title"] not in used:
                        used.add(h["title"])
                        h["query"] = q
                        s_idea = sim(n["idea"][:400], h["title"])
                        s_query = sim(q, h["title"])
                        h["sim"] = round(max(s_idea, s_query), 2)
                        h["baseline"] = "query" if s_query >= s_idea else "idea"
                        hits.append(h)
        hits.sort(key=lambda h: -h["sim"])
        cjk_idea = bool(re.search(r"[\u4e00-\u9fff]", n["idea"]))
        ascii_top = bool(hits) and not re.search(r"[\u4e00-\u9fff]", hits[0]["title"])
        if not hits:
            verdict = "未命中（无任何源返回结果）"
        elif cjk_idea and ascii_top:
            # 中文想法 vs 英文标题：词面相似度不可用，硬判"已存在"会造出假阳性
            verdict = "待人工判读（跨语言，词面相似度不可用）"
        else:
            verdict = judge(hits[0]["sim"])

        print("─" * 72)
        print(f"{n['id']}（d={n['depth']} f={n['feas']}）{n['idea'][:70]}")
        print(f"  query：{' | '.join(qs)}")
        print(f"  可用源：{', '.join(ok) or '无'}"
              + (f"   失败源：{', '.join(sorted(set(failed)))}" if failed else ""))
        for h in hits[: args.limit]:
            print(f"   [{h['sim']:.2f}] {h['source']:<8} {h['year']:<5} "
                  f"{h['title'][:78]}  {h['id']}")
        if not hits:
            print("   无命中。注意：0 命中 ≠ 首创，尤其中文想法在英文库里几乎搜不到。")
        elif hits[0]["sim"] == 0 and re.search(r"[\u4e00-\u9fff]", n["idea"]):
            print("   ⚠ 词面相似度全为 0：中文想法 vs 英文标题，Jaccard 天然失效。"
                  "这批结果只能当候选清单人工读，不许当「未命中」的证据。")
        print(f"  机器判读：{verdict}")
        print("  ↑ 机器判读只做提示。note 必须由人或 agent 复核后写入，"
              "judge 通过不了 promote 门禁。")

        n["dedup"] = {
            "time": stamp, "queries": qs, "sources_ok": ok,
            "sources_failed": sorted(set(failed)),
            "hits": [{k: h[k] for k in ("source", "id", "title", "year", "url", "sim")}
                     for h in hits[: args.limit]],
            "verdict_suggestion": verdict,
        }
        if not ok:
            all_failed += 1
            n["dedup"]["failed"] = True
            print("  ✗ 本次查重完全没跑成（所有源不可达）。"
                  "该节点必须保持 note 为空或写「查重失败」，不许 promote。")

        if args.apply:
            if not ok:
                n["note"] = f"查重失败：所有源不可达（{stamp}，未验证）"
            elif hits:
                top = hits[0]
                n["note"] = (f"待判读：命中 {len(hits)} 条，最相近 {top['source']} "
                             f"{top['id']}「{top['title'][:40]}」sim={top['sim']}（{stamp}）")
            else:
                n["note"] = f"待判读：0 命中（{stamp}，关键词检索为弱证据，需人工复核）"
            print(f"  已预填 note（刻意写得过不了 promote 门禁，等人工判读后改写）：{n['note']}")

    save(args.map, data)
    print()
    if all_failed:
        print(f"✗ {all_failed}/{len(nodes)} 个节点查重没跑成。"
              "别把这一步当已完成——新颖性声明此时等于未验证。")
    else:
        print(f"完成 {len(nodes)} 个节点的查重。下一步："
              f"annotate --id <N> --status promoted --note \"未命中（arXiv 2026-12-14 人工复核）\"")


# ---------------------------------------------------------------- 度量
def cmd_eval(args):
    """把"比裸跑好"变成可量的数（词面代理，非 embedding；够用来发现自己没变好）。"""
    def metrics(path, label):
        data = load(path)
        live = [n for n in data["nodes"] if n["status"] not in DEAD_STATUS]
        obvious = [n for n in live if n["depth"] == 0 and n["op"] not in ("SEED",)]
        cands = [n for n in live if n["depth"] >= args.min_depth
                 and n["feas"] >= args.min_feas]
        to_obv = []
        for c in cands:
            if not obvious:
                continue
            # 关键口径：与"最近的那个显然解"有多像。只要有一个显然解离得近，
            # 这个候选就不是新的——取 min 会把它算成新的，是自欺。
            to_obv.append(max(sim(c["idea"], o["idea"]) for o in obvious))
        pair = [sim(a["idea"], b["idea"])
                for i, a in enumerate(cands) for b in cands[i + 1:]]
        notes = Counter()
        for c in cands:
            note = c.get("note") or ""
            if not note:
                notes["未验证"] += 1
            elif any(k in note for k in UNVERIFIED_MARKS):
                notes["未验证"] += 1
            elif "已存在" in note:
                notes["已存在"] += 1
            elif "同族" in note or "新组合" in note:
                notes["同族/新组合"] += 1
            else:
                notes["未命中"] += 1
        return {
            "label": label, "nodes": len(data["nodes"]), "obvious": len(obvious),
            "cands": len(cands),
            "mean_f": round(sum(c["feas"] for c in cands) / len(cands), 2) if cands else 0,
            "max_d": max((c["depth"] for c in cands), default=0),
            # 到显然解集的距离（1 - 最近邻相似）：越大 = 越不在"任何人都会想到"的邻域里
            "dist_to_obvious": round(1 - (sum(to_obv) / len(to_obv)), 3) if to_obv else None,
            "nearest_obvious_sim": round(sum(to_obv) / len(to_obv), 3) if to_obv else None,
            # 候选间平均相似度：越低 = 越不自我重复
            "pair_sim": round(sum(pair) / len(pair), 3) if pair else None,
            "mech_classes": len({mech_of(c) for c in cands}),
            "dedup": dict(notes),
        }

    base = metrics(args.map, "本图")
    rows = ["节点数", "显然解集", "候选数", "候选平均 f", "最深 d",
            "到显然集距离↑", "候选间相似↓", "机制类别数",
            "查重未验证", "查重未命中", "查重同族"]
    other = metrics(args.vs, "对照组") if args.vs else None

    def get(m, key):
        if key == "节点数":
            return m["nodes"]
        if key == "显然解集":
            return m["obvious"]
        if key == "候选数":
            return m["cands"]
        if key == "候选平均 f":
            return m["mean_f"]
        if key == "最深 d":
            return m["max_d"]
        if key == "到显然集距离↑":
            return "-" if m["dist_to_obvious"] is None else m["dist_to_obvious"]
        if key == "候选间相似↓":
            return "-" if m["pair_sim"] is None else m["pair_sim"]
        if key == "机制类别数":
            return m["mech_classes"]
        if key == "查重未验证":
            return m["dedup"].get("未验证", 0)
        if key == "查重同族":
            return m["dedup"].get("同族/新组合", 0)
        return m["dedup"].get("未命中", 0)

    def pad(text, width):
        """按显示宽度补空格（中文算 2 格），否则表格会歪。"""
        text = str(text)
        wsum = sum(2 if ord(c) > 127 else 1 for c in text)
        return text + " " * max(0, width - wsum)

    w = max(sum(2 if ord(c) > 127 else 1 for c in r) for r in rows) + 3
    print(pad("指标", w) + pad(base["label"], 14)
          + (pad(other["label"], 14) if other else ""))
    print("-" * (w + 14 * (2 if other else 1)))
    for r in rows:
        line = pad(r, w) + pad(get(base, r), 14)
        if other:
            line += pad(get(other, r), 14)
        print(line)
    print("\n说明：距离/相似度是词面 token 余弦代理，不是语义 embedding。"
          "它抓得住「同一句话换皮」，抓不住同义改写的深层相似 → "
          "结论只当趋势，最终判断仍需人工盲评。")


def cmd_annotate(args):
    """回写查重结论 / 修改状态。Phase 5 专用。

    promote 有硬门禁：note 必须存在、且不能含"未查重/未验证/查重失败/待判读/待补"。
    理由来自 01 报告自己的结论——模型没有内在的新颖性信号，
    所以"已提升为候选独特想法"这个状态不允许在查重缺席时被自己给出。
    """
    data = load(args.map)
    index = by_id(data)
    node = index.get(args.id)
    if node is None:
        sys.exit(f"没有这个节点：{args.id}")

    if args.status == "promoted":
        note = args.note if args.note is not None else (node.get("note") or "")
        bad = [k for k in UNVERIFIED_MARKS if k in note]
        if not note.strip():
            sys.exit(
                "promote 被拒：note 为空 = 没查重。\n"
                f"  先跑：python3 scripts/idea_map.py dedup <map> --id {args.id} "
                "--query \"3-5 个英文关键词\" --apply\n"
                "  再人工复核，用 --note \"未命中（源 + 日期 + 人工复核）\" 重写。"
            )
        if bad:
            sys.exit(
                f"promote 被拒：note 里还有未落地的标记 {bad}。\n"
                f"  当前 note：{note}\n"
                "  查重没跑成就是没跑成，不许用「未验证」冒充「未命中」。"
            )
        if not node.get("dedup"):
            print("⚠ 该节点没有 dedup 检索记录（可能是手工填的 note）。"
                  "建议补跑一次 dedup 留证。")
        if "弱证据" in note:
            print("⚠ note 自述「弱证据」：允许 promote，但对外表述必须带上这个限定。")

    if args.note is not None:
        node["note"] = args.note
    if args.status is not None:
        node["status"] = args.status
    if args.feas is not None:
        node["feas"] = args.feas
    save(args.map, data)
    print(f"已更新 {args.id}  状态={node['status']}  f={node['feas']}  查重={node['note'] or '未查重'}")


def cmd_show(args):
    data = load(args.map)
    kids = children_of(data)
    print(f"问题：{data['problem']}")
    if data.get("criteria"):
        print(f"判据：{data['criteria']}")
    print()
    print(f"{'节点':<6}{'d':>3}{'f':>3}  {'算子':<6}{'状态':<9} 想法")
    print("-" * 96)
    for n in data["nodes"]:
        mark = " " if kids.get(n["id"]) else "*"
        print(
            f"{n['id']:<6}{n['depth']:>3}{n['feas']:>3}  "
            f"{n['op']:<6}{n['status']:<9}{mark} {n['idea']}"
        )
    print("-" * 96)
    print("* = 尚未扩张的叶节点")


def cmd_drawio(args):
    """**默认交付格式**：draw.io / diagrams.net 原生文件。

    为什么它是默认：
      · 方框就是方框、连线连在方框上，拖着改不会散；
      · 双击就能改字，不用回到 JSON 里改；
      · 桌面版双击直接打开，网页版 app.diagrams.net 拖进去即可，不依赖本机装什么；
      · 可以存成带页面的 .drawio 交付给别人继续改。

    SVG 的问题：多数编辑器打开就是一堆不可再编辑的路径。
    默认折叠"从未展开的相似型节点"（d=0 那一列），否则十几个平庸节点会把画布撑得没法用；
    想看全部就加 --keep-similar。
    """
    data = load(args.map)
    nodes, sealed = _collapsed_nodes(data, not args.keep_similar)
    ordered, kids, ncol, max_rows = _layout(data, nodes)

    COLW, ROWH, BW, BH = 268, 104, 230, 84
    mx, my = 40, 92

    lvl_fill = {0: "#eef1f4", 1: "#dfeaf5", 2: "#cbe0f2", 3: "#b3d2ec", 4: "#9bc3e5"}

    def esc(t):
        return (t.replace("&", "&amp;").replace("<", "&lt;")
                 .replace(">", "&gt;").replace('"', "&quot;"))

    cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']

    # 标题条：打开文件不用问人这是什么图，问题/判据/图例都写在纸上。
    title = (f'问题：{data["problem"]}')
    if data.get("criteria"):
        title += f'　｜　判据：{data["criteria"]}'
    title += (f'　｜　{len(data["nodes"])} 节点'
              f'　｜　绿框=收割候选(d≥3,f≥3)'
              + (f'　｜　已折叠 {sealed} 条相似型(未展开)' if sealed else ''))
    cells.append(
        f'<mxCell id="title" value="{esc(title)}" '
        f'style="text;html=0;align=left;verticalAlign=middle;fontSize=13;'
        f'fontStyle=1;fontColor=#1d2733;fillColor=none;strokeColor=none;'
        f'whiteSpace=wrap;overflow=visible;" vertex="1" parent="1">'
        f'<mxGeometry x="{mx}" y="6" width="{max(600, ncol * COLW)}" height="48" '
        f'as="geometry"/></mxCell>'
    )

    for d in range(ncol):
        cells.append(
            f'<mxCell id="hdr{d}" value="d={d}　'
            f'{"起点 / 相似型（距离不增）" if d == 0 else "变换 ×" + str(d)}" '
            f'style="text;html=1;align=left;verticalAlign=middle;fontSize=12;'
            f'fontColor=#9aa7b4;fillColor=none;strokeColor=none;" vertex="1" parent="1">'
            f'<mxGeometry x="{mx + d * COLW}" y="52" width="240" height="24" as="geometry"/>'
            f'</mxCell>'
        )

    for n in ordered:
        dead = n.get("status") in DEAD_STATUS
        hot = n["depth"] >= 3 and n["feas"] >= 3 and not dead
        fill = "#f2f2f2" if dead else lvl_fill.get(n["_c"], "#86b7e0")
        stroke = "#2e8b57" if hot else ("#c8c8c8" if dead else "#8fa4b8")
        sw = 3 if hot else 1
        head = n.get("head") or ("起点" if n["op"] == "SEED"
                                 else f'{n["id"]} · {OP_NAMES.get(n["op"], "")}')
        # 纯文本两行：用户双击框看到的就是普通文字，不是 HTML
        # drawio 是可编辑交付物：标签里放**完整**文本，不截断。
        # 盒子放不下时 draw.io 会裁显示，但双击能改、拖大盒子就全露出来——
        # 宁可视觉上挤，也不能让交付物丢内容（SVG 预览才允许截断）。
        body = esc(n["idea"].replace('"', "'"))
        label = f'{esc(head)}　d{n["depth"]}·f{n["feas"]}' + "&#10;" + body
        x = mx + n["_c"] * COLW
        y = my + (n["_r"] + n["_off"]) * ROWH
        cells.append(
            f'<mxCell id="{n["id"]}" value="{label}" '
            f'style="rounded=1;whiteSpace=wrap;html=0;fontSize=11;align=left;'
            f'spacing=6;verticalAlign=middle;fillColor={fill};strokeColor={stroke};'
            f'strokeWidth={sw};" vertex="1" parent="1">'
            f'<mxGeometry x="{x:.0f}" y="{y:.0f}" width="{BW}" height="{BH}" as="geometry"/>'
            f'</mxCell>'
        )

    for n in ordered:
        for c in kids.get(n["id"], []):
            hot = c["depth"] >= 3 and c["feas"] >= 3
            col = "#2e8b57" if hot else "#b6bfc9"
            cells.append(
                f'<mxCell id="e_{n["id"]}_{c["id"]}" value="{c["op"]}" '
                f'style="edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;fontSize=9;'
                f'fontColor=#7a8794;strokeColor={col};endArrow=block;endSize=6;'
                f'exitX=1;exitY=0.5;entryX=0;entryY=0.5;" edge="1" parent="1" '
                f'source="{n["id"]}" target="{c["id"]}">'
                f'<mxGeometry relative="1" as="geometry"/></mxCell>'
            )

    w = int(mx * 2 + ncol * COLW)
    h = int(my + max_rows * ROWH + 60)
    page = (f'<mxGraphModel dx="1200" dy="900" grid="0" gridSize="10" guides="1" '
            f'tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" '
            f'pageWidth="{w}" pageHeight="{h}" math="0" shadow="0">')
    xml = (
        '<mxfile host="app.diagrams.net" type="device">'
        f'<diagram name="{esc(data["problem"][:40])}" id="idea-map">'
        + page + "<root>" + "".join(cells) + "</root></mxGraphModel></diagram></mxfile>"
    )

    target = args.output or str(Path(args.map).with_suffix(".drawio"))
    Path(target).write_text(xml, encoding="utf-8")
    print(f"画布文件（默认交付）：{target}")
    print(f"  {len(ordered)} 个方框 · {sum(len(v) for v in kids.values())} 条连线"
          + (f" · 已折叠 {sealed} 条相似型叶节点" if sealed else ""))
    print("  打开：本地 draw.io 桌面版直接双击；或 app.diagrams.net 把文件拖进窗口")
    print("  编辑：双击方框改字、拖方框连线会跟着走；"
          "文字超出方框时拉大盒子即可（标签里是全文，不截断）")
    print("  要看全部节点加 --keep-similar 重新导出")


def cmd_d2(args):
    """导出 D2 源码（d2lang/d2，MPL-2.0）。

    D2 是"文本→图"的开源工具：一个 Go 单文件二进制，自带布局引擎，
    要改图就改这几行文本，不用拖鼠标。改完 `d2 --watch` 自动重绘。
    """
    data = load(args.map)
    ordered, kids, ncol, _ = _layout(data)

    lvl = {0: "#eef1f4", 1: "#dfeaf5", 2: "#cbe0f2", 3: "#b3d2ec", 4: "#9bc3e5"}

    def q(t):
        return t.replace('\\', '\\\\').replace('"', '\\"')

    out = ["direction: right", "", "classes: {"]
    for d in range(ncol):
        fill = lvl.get(d, "#86b7e0")
        out.append(
            f'  lv{d}: {{ style: {{ fill: "{fill}"; stroke: "#8fa4b8"; '
            f'font-size: 12; border-radius: 8 }} }}'
        )
        out.append(
            f'  hot{d}: {{ style: {{ fill: "{fill}"; stroke: "#2e8b57"; '
            f'stroke-width: 3; font-size: 12; border-radius: 8 }} }}'
        )
    out.append('  dead: { style: { fill: "#f2f2f2"; stroke: "#c8c8c8" } }')
    out.append("}")
    out.append("")

    for n in ordered:
        if n["op"] == "SEED":
            head = "起点"
        else:
            head = (f'{n["id"]} · {OP_NAMES.get(n["op"], "")}'
                    f'  d{n["depth"]}·f{n["feas"]}')
        out.append(f'{n["id"]}: "{q(head)}\\n{q(n["idea"])}"')

    out.append("")
    for n in ordered:
        dead = n.get("status") in DEAD_STATUS
        hot = n["depth"] >= 3 and n["feas"] >= 3 and not dead
        cls = "dead" if dead else (f'hot{n["_c"]}' if hot else f'lv{n["_c"]}')
        out.append(f'{n["id"]}.class: {cls}')

    out.append("")
    for n in ordered:
        for c in kids.get(n["id"], []):
            out.append(f'{n["id"]} -> {c["id"]}: {c["op"]}')

    target = args.output or str(Path(args.map).with_suffix(".d2"))
    Path(target).write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"D2 源码：{target}")
    print("  仅在需要「改图」时才渲染（会再产出一个 svg）：")
    print(f"    d2 {target} {Path(target).with_suffix('.svg').name}")
    print("    边改边看：d2 --watch " + target + " out.svg")
    print("  只想看图的话用 svg 命令，一张就够。")


def cmd_stats(args):
    data = load(args.map)
    nodes = data["nodes"]
    kids = children_of(data)
    live = [n for n in nodes if n["status"] not in DEAD_STATUS]
    depths = Counter(n["depth"] for n in live)
    ops = Counter(n["op"] for n in nodes)
    print(f"总节点 {len(nodes)}，有效 {len(live)}，死掉 {len(nodes) - len(live)}"
          f"，已跑 {data.get('round', 0)} 轮 frontier")
    print("距离分布：" + "  ".join(f"d={d}:{c}" for d, c in sorted(depths.items())))
    print("算子使用：" + "  ".join(f"{o}:{c}" for o, c in sorted(ops.items())))
    sim = sum(c for o, c in ops.items() if o in SIM_OPS)
    trans = sum(c for o, c in ops.items() if o in TRANSFORM_OPS)
    if sim and trans and sim > 3 * trans:
        print("⚠ 相似型算子占比过高——广度够了但没往远处走，下一轮全用 T 类。")
    unused = sorted(TRANSFORM_OPS - set(ops))
    if unused:
        print("从未使用的 T 算子：" + "、".join(f"{o}({OP_NAMES[o]})" for o in unused))
    deep = [n for n in live if n["depth"] >= 3 and n["feas"] >= 3]
    unchecked = [n for n in deep if not n.get("note")]
    if deep:
        print(f"收割区节点 {len(deep)} 个，其中未查重 {len(unchecked)} 个")
    leaves = [n for n in live if not kids.get(n["id"])]
    starved = [n for n in leaves if n.get("suggested", 0) == 0]
    if starved:
        print(f"⚠ 饿死的分支：{len(starved)} 个叶节点从未被 frontier 建议过")
        for n in starved[:8]:
            print(f"     {fmt_node(n, 44)}")
        if len(starved) > 8:
            print(f"     …还有 {len(starved) - 8} 个")
        print("   → 下一轮 frontier 会按孤儿配额救其中一个；也可手动指定父节点扩张。")


# ---------------------------------------------------------------- cli
def main():
    ap = argparse.ArgumentParser(description="想法图：思维导图式创新")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="建图")
    p.add_argument("map")
    p.add_argument("--problem", required=True)
    p.add_argument("--criteria", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add", help="加节点")
    p.add_argument("map")
    p.add_argument("--parent", required=True)
    p.add_argument("--op", required=True)
    p.add_argument("--idea", required=True)
    p.add_argument("--feas", type=int, default=3, choices=[1, 2, 3, 4, 5])
    p.add_argument("--status", default="open")
    p.add_argument("--note", default="")
    p.add_argument("--mech", default="",
                   help="机制类别（自填短语）。同一类别算重复，harvest 会检查互斥")
    p.add_argument("--domain", default="",
                   help="借的学科（T12 必填）。同一枝不得重复借同一个学科")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("sweep", help="Phase 1.5 铺边：给每条没被推过的枝配算子")
    p.add_argument("map")
    p.add_argument("--rotate", action="store_true", default=True,
                   help="按全局使用次数轮转分配算子（默认开）")
    p.add_argument("--no-rotate", dest="rotate", action="store_false")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("frontier", help="向导：本轮该往哪长")
    p.add_argument("map")
    p.add_argument("--epsilon", type=float, default=0.4)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--branch", type=int, default=3, help="本轮扩张几个节点")
    p.add_argument("--suggest", type=int, default=2, help="每个节点建议几个算子")
    p.add_argument("--orphan-every", type=int, default=2,
                   help="每几轮强制救一个从未被建议过的孤儿叶节点（默认 2）")
    p.add_argument("--no-orphan", action="store_true", help="关闭孤儿配额")
    p.set_defaults(func=cmd_frontier)

    p = sub.add_parser("harvest", help="收割候选")
    p.add_argument("map")
    p.add_argument("--min-depth", type=int, default=3)
    p.add_argument("--min-feas", type=int, default=3)
    p.add_argument("--top", type=int, default=5)
    p.set_defaults(func=cmd_harvest)

    p = sub.add_parser("dedup", help="外部查重（arXiv / OpenAlex / Semantic Scholar）")
    p.add_argument("map")
    p.add_argument("--id", action="append", default=None,
                   help="指定节点（可重复）。不给则自动扫收割区")
    p.add_argument("--query", action="append", default=None,
                   help="检索式（可重复，建议 3-5 个英文关键词）")
    p.add_argument("--sources", default="arxiv,openalex,s2",
                   help="逗号分隔：arxiv,openalex,s2")
    p.add_argument("--limit", type=int, default=5, help="每个源取前几条")
    p.add_argument("--timeout", type=int, default=25)
    p.add_argument("--min-depth", type=int, default=3)
    p.add_argument("--min-feas", type=int, default=3)
    p.add_argument("--apply", action="store_true",
                   help="把检索结果预填进 note（刻意写「待判读」，过不了 promote 门禁，等人工改写）")
    p.add_argument("--dry-run", action="store_true", help="只打印将检索什么，不发请求")
    p.set_defaults(func=cmd_dedup)

    p = sub.add_parser("eval", help="度量：到显然解集的距离 / 候选间多样性 / 查重命中")
    p.add_argument("map")
    p.add_argument("--vs", default=None, help="对照组 map（如裸跑组 baseline.json），输出并排对比")
    p.add_argument("--min-depth", type=int, default=3)
    p.add_argument("--min-feas", type=int, default=3)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("show", help="表格视图")
    p.add_argument("map")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("svg", help="画成框架图（SVG）")
    p.add_argument("map")
    p.add_argument("-o", "--output", default=None)
    p.add_argument("--png", action="store_true", help="同时用 chromium 导出 PNG")
    p.add_argument("--scale", type=int, default=2, help="PNG 缩放倍数（默认 2，字更清楚）")
    p.add_argument("--collapse-similar", action="store_true",
                   help="折叠从未扩张过的相似型 d=0 叶节点（封存框代替，版面不被撑爆）")
    p.set_defaults(func=cmd_render_svg)

    p = sub.add_parser("d2", help="导出 D2 源码（文本改图，开源工具渲染）")
    p.add_argument("map")
    p.add_argument("-o", "--output", default=None)
    p.set_defaults(func=cmd_d2)

    p = sub.add_parser("drawio", help="默认交付：draw.io 画布（可编辑方框与连线）")
    p.add_argument("map")
    p.add_argument("-o", "--output", default=None)
    p.add_argument("--keep-similar", action="store_true",
                   help="不折叠从未展开的相似型 d=0 叶节点（默认折叠，画布更好用）")
    p.set_defaults(func=cmd_drawio)

    p = sub.add_parser("annotate", help="回写查重结论或改状态")
    p.add_argument("map")
    p.add_argument("--id", required=True)
    p.add_argument("--note", default=None)
    p.add_argument("--status", default=None,
                   choices=["open", "dead", "archived", "rejected", "promoted"])
    p.add_argument("--feas", type=int, default=None, choices=[1, 2, 3, 4, 5])
    p.set_defaults(func=cmd_annotate)

    p = sub.add_parser("stats", help="统计")
    p.add_argument("map")
    p.set_defaults(func=cmd_stats)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

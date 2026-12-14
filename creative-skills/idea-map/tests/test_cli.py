#!/usr/bin/env python3
"""idea-map 的回归测试（stdlib unittest，无依赖）。

跑法：
    cd idea-map && python3 -m unittest discover -s tests -v

这些测试盯的是"文档说了但代码没做到"的那一类问题——上一次翻车就是
SKILL.md 写着 `render` 而脚本里早没了，agent 照着跑直接崩。
"""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "idea_map.py"
SKILL = ROOT / "SKILL.md"


def run(*args, check=False):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True, text=True, timeout=120,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"命令失败：{args}\n{proc.stdout}\n{proc.stderr}")
    return proc


class IdeaMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.map = str(Path(self.tmp.name) / "m.json")
        run("init", self.map, "--problem", "测试题", "--criteria", "判据", check=True)

    def tearDown(self):
        self.tmp.cleanup()

    # ── 1. 文档与代码不许再漂移 ────────────────────────────────
    def test_skill_md_commands_match_cli(self):
        documented = set(re.findall(r"^\|\s*`([a-z0-9]+)`", SKILL.read_text(encoding="utf-8"),
                                    re.MULTILINE))
        self.assertTrue(documented, "SKILL.md 里没解析到命令表，检查表格格式")
        help_out = run("--help").stdout
        match = re.search(r"\{([a-z0-9,\-]+)\}", help_out)
        self.assertIsNotNone(match, "--help 里没找到子命令列表")
        actual = set(match.group(1).split(","))
        self.assertEqual(
            documented - actual, set(),
            f"SKILL.md 写了但代码里没有的命令：{documented - actual}",
        )
        self.assertEqual(
            actual - documented, set(),
            f"代码里实现了但 SKILL.md 没写的命令：{actual - documented}",
        )

    # ── 2. 借域可校验 ──────────────────────────────────────────
    def test_t12_requires_domain(self):
        proc = run("add", self.map, "--parent", "N0", "--op", "T12", "--idea", "借个机制")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--domain", proc.stderr)

    def test_domain_cannot_repeat_within_branch(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "枝", check=True)
        run("add", self.map, "--parent", "N1", "--op", "T12", "--idea", "借生态",
            "--domain", "生态演替", check=True)
        proc = run("add", self.map, "--parent", "N2", "--op", "T12", "--idea", "再借生态",
                   "--domain", "生态演替")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("反重复借域", proc.stderr)

    # ── 3. 反打磨仍然有效 ─────────────────────────────────────
    def test_same_transform_op_twice_under_one_parent_rejected(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "x", check=True)
        run("add", self.map, "--parent", "N1", "--op", "T1", "--idea", "反转", check=True)
        proc = run("add", self.map, "--parent", "N1", "--op", "T1", "--idea", "又反转")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("反打磨规则", proc.stderr)

    # ── 4. ε 不许因为算子用满而静默失效 ────────────────────────
    def test_epsilon_still_explores_after_all_ops_used(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "a", check=True)
        run("add", self.map, "--parent", "N0", "--op", "S2", "--idea", "b", check=True)
        for i in range(1, 17):
            parent = "N1" if i <= 8 else "N2"
            extra = ["--domain", "免疫系统"] if i == 12 else []
            run("add", self.map, "--parent", parent, "--op", f"T{i}",
                "--idea", f"idea{i}", "--mech", f"mech{i}", *extra, check=True)
        data = json.loads(Path(self.map).read_text(encoding="utf-8"))
        used = {n["op"] for n in data["nodes"] if n["op"].startswith("T")}
        self.assertEqual(len(used), 16, "测试前提：16 个 T 算子应当已全部用过")

        out = run("frontier", self.map, "--epsilon", "1.0", "--seed", "1",
                  "--no-orphan").stdout
        self.assertIn("机制类别必须是图里没有的", out,
                      "ε=1.0 且算子用满时仍必须给出换机制类别的硬条件")
        self.assertNotIn("沿用可行方向", out,
                         "ε=1.0 时不该出现纯利用建议")

    # ── 5. promote 门禁 ───────────────────────────────────────
    def _candidate(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "枝", check=True)
        run("add", self.map, "--parent", "N1", "--op", "T12", "--idea", "候选",
            "--feas", "4", "--domain", "免疫系统", check=True)
        run("add", self.map, "--parent", "N2", "--op", "T6", "--idea", "候选2",
            "--feas", "4", check=True)
        run("add", self.map, "--parent", "N3", "--op", "T8", "--idea", "候选3",
            "--feas", "4", check=True)
        return "N4"

    def test_promote_rejected_without_note(self):
        nid = self._candidate()
        proc = run("annotate", self.map, "--id", nid, "--status", "promoted")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("promote 被拒", proc.stderr)

    def test_promote_rejected_with_unverified_note(self):
        nid = self._candidate()
        proc = run("annotate", self.map, "--id", nid, "--status", "promoted",
                   "--note", "查重失败：所有源不可达（未验证）")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("promote 被拒", proc.stderr)

    def test_promote_allowed_with_grounded_note(self):
        nid = self._candidate()
        proc = run("annotate", self.map, "--id", nid, "--status", "promoted",
                   "--note", "未命中（arXiv+OpenAlex 2026-12-14 人工复核）")
        self.assertEqual(proc.returncode, 0, proc.stderr)

    # ── 6. 查重不许假成功 ────────────────────────────────────
    def test_dedup_dry_run_makes_no_request(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "候选",
            "--feas", "4", check=True)
        proc = run("dedup", self.map, "--id", "N1", "--query", "novelty search",
                   "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("待查", proc.stdout)

    def test_dedup_rejects_unknown_source(self):
        proc = run("dedup", self.map, "--id", "N0", "--query", "x", "--sources", "nope")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("未知检索源", proc.stderr)

    # ── 7. 图能出、能折叠 ────────────────────────────────────
    def test_svg_collapse_similar_shrinks_canvas(self):
        for i in range(8):
            run("add", self.map, "--parent", "N0", "--op", "S2",
                "--idea", f"平庸想法{i}", check=True)
        full = Path(self.tmp.name) / "full.svg"
        sealed = Path(self.tmp.name) / "sealed.svg"
        run("svg", self.map, "-o", full, check=True)
        run("svg", self.map, "-o", sealed, "--collapse-similar", check=True)

        def height(p):
            m = re.search(r'viewBox="0 0 [\d.]+ ([\d.]+)"', p.read_text(encoding="utf-8"))
            return float(m.group(1))

        self.assertLess(height(sealed), height(full))
        self.assertIn("已封存", sealed.read_text(encoding="utf-8"))

    # ── 7b. 默认交付物是 drawio，且开箱可用 ──────────────────
    def test_drawio_is_default_deliverable_and_valid(self):
        for i in range(6):
            run("add", self.map, "--parent", "N0", "--op", "S2",
                "--idea", f"平庸{i}", check=True)
        run("add", self.map, "--parent", "N1", "--op", "T2", "--idea", "删前提A",
            "--feas", "4", check=True)
        run("add", self.map, "--parent", "N2", "--op", "T6", "--idea", "换十年尺度",
            "--feas", "4", check=True)
        run("add", self.map, "--parent", "N3", "--op", "T8", "--idea", "换度量口径",
            "--feas", "4", check=True)

        proc = run("drawio", self.map, check=True)
        out = Path(self.map).with_suffix(".drawio")
        self.assertTrue(out.exists(), "默认应当写出与 map 同名的 .drawio")
        self.assertIn("默认交付", proc.stdout)
        xml = out.read_text(encoding="utf-8")

        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml)  # 必须是合法 XML，否则 draw.io 打不开
        cells = root.findall(".//mxCell")
        values = [c.get("value") or "" for c in cells]
        self.assertTrue(any("封存" in v for v in values), "默认应折叠相似型节点")
        self.assertTrue(any(v.startswith("问题：") for v in values), "应带标题栏")

        # 方框不许重叠——重叠了就谈不上"方便查看"
        boxes = []
        for c in cells:
            if c.get("vertex") != "1" or c.get("id") in (None, "title"):
                continue
            if (c.get("id") or "").startswith("hdr"):
                continue
            g = c.find("mxGeometry")
            boxes.append(tuple(float(g.get(k)) for k in ("x", "y", "width", "height")))
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                overlap = (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
                           and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
                self.assertFalse(overlap, f"方框重叠：{a} vs {b}")

    def test_drawio_keep_similar_expands_all(self):
        for i in range(6):
            run("add", self.map, "--parent", "N0", "--op", "S2",
                "--idea", f"平庸{i}", check=True)
        collapsed = Path(self.tmp.name) / "a.drawio"
        full = Path(self.tmp.name) / "b.drawio"
        run("drawio", self.map, "-o", collapsed, check=True)
        run("drawio", self.map, "-o", full, "--keep-similar", check=True)

        def n_vertices(p):
            import xml.etree.ElementTree as ET
            return sum(1 for c in ET.fromstring(p.read_text(encoding="utf-8"))
                       .findall(".//mxCell") if c.get("vertex") == "1")

        self.assertLess(n_vertices(collapsed), n_vertices(full))

    # ── 8. eval 能出指标 ─────────────────────────────────────
    def test_eval_reports_metrics(self):
        run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", "平庸解", check=True)
        run("add", self.map, "--parent", "N1", "--op", "T2", "--idea", "删掉前提A",
            "--feas", "4", check=True)
        run("add", self.map, "--parent", "N2", "--op", "T6", "--idea", "换十年尺度",
            "--feas", "4", check=True)
        run("add", self.map, "--parent", "N3", "--op", "T8", "--idea", "换度量口径",
            "--feas", "4", check=True)
        out = run("eval", self.map).stdout
        self.assertIn("到显然集距离", out)
        self.assertIn("候选间相似", out)
        self.assertIn("词面 token 余弦代理", out)

    # ── 9. sweep 必须真存在（它是 Phase 1.5 的救星） ────────────
    def test_sweep_suggests_ops_for_unpushed_branches(self):
        for i in range(3):
            run("add", self.map, "--parent", "N0", "--op", "S1", "--idea", f"b{i}", check=True)
        out = run("sweep", self.map).stdout
        self.assertIn("停在起点没被推过", out)


if __name__ == "__main__":
    unittest.main()

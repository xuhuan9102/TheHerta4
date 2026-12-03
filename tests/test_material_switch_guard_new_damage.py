# -*- coding: utf-8 -*-
"""R3 判据修订：只判「本节点把结构改坏」+ 可见性 WARN + 备份生命周期。

覆盖主脑追加的四条（缺一不算过）：

* a) 改前已坏、改后不更差 → 不抛，stdout 有 ``[WARN] 输入自身不配平``；
* b) 改前已坏、改后更差 → 抛 ``MaterialSwitchMarkerError``；
* c) 改前好、改后坏 → 抛；
* d) 真实语料 ``丽娜.ini`` 整段跑一遍 → 不抛，stdout 的 WARN 里同时出现
     ``TextureOverride_LOD0.2825da1e_44646_0`` 与 ``CustomShaderTransparencyCloth``，
    并带 ``+1`` / ``-1`` 方向。

另加备份生命周期：成功写盘后 ``<ini>.matswitch-bak`` 不存在；失败回滚后存在且内容 == 改前。
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path

from tests.test_node_postprocess_material_htmi import (  # noqa: E402
    _fake_bpy,
    node_postprocess_material,
)

REPO = Path(__file__).resolve().parents[1]
# 语料与复现脚本不进 git（.dbg/ 与 任务-*/ 都不入库），在 worktree 里跑时要回到主仓。
_MAIN_REPO = Path(r"E:\代码\TheHerta4")
_CORPUS_REL = Path(".dbg") / "drag-collision-recovered-20261106" / "丽娜.ini"
_REPRO_REL = Path("任务-20261202-1655") / "子体-复现" / "repro"


def _resolve_evidence_root():
    for candidate in (REPO, _MAIN_REPO):
        if (candidate / _CORPUS_REL).is_file() and (candidate / _REPRO_REL).is_dir():
            return candidate
    return REPO


EVIDENCE_ROOT = _resolve_evidence_root()
REPRO_DIR = EVIDENCE_ROOT / _REPRO_REL
CORPUS = EVIDENCE_ROOT / _CORPUS_REL


def _make_node(name="MaterialNode"):
    node = node_postprocess_material.SSMTNode_PostProcess_Material()
    node.name = name
    node.material_to_resource_override = False
    node.material_switch_var = "$swapkey150"
    return node


def _section(name, if_count, endif_count, gates=1):
    """造一个 if/endif 数量可控的段（留出可比较的门控行）。"""
    body = [f"hash = 12345678"]
    for index in range(gates):
        body.append(f"if $swapkey{150 + index} == 0")
    for index in range(if_count - gates):
        body.append(f"if $other{index} == 0")
    body.append("ps-t0 = Resource-old")
    for _ in range(endif_count):
        body.append("endif")
    return f"[{name}]", body


def _content(*sections):
    lines = []
    for name, body in sections:
        lines.append(name)
        lines.extend(body)
        lines.append("")
    return "\n".join(lines)


def _run_guard(node, before, after):
    """跑自校验 + 可见性上报，返回 (是否抛错, stdout, 错误)。"""
    with tempfile.TemporaryDirectory() as temp_dir:
        ini_path = os.path.join(temp_dir, "Mod.ini")
        Path(ini_path).write_text(before, encoding="utf-8")
        buffer = io.StringIO()
        error = None
        with contextlib.redirect_stdout(buffer):
            try:
                result = node._guard_material_switch_rewrite(ini_path, before, after)
                if isinstance(result, tuple):
                    unbalanced, relocated = result
                else:
                    unbalanced, relocated = result, []
                node._warn_unbalanced_input_sections(ini_path, unbalanced, relocated)
            except node_postprocess_material.MaterialSwitchMarkerError as exc:
                error = exc
        return error, buffer.getvalue(), Path(ini_path).read_text(encoding="utf-8")


class _ReportSpy:
    """假 report：确认 WARN 也被送到 bpy 报告通道。"""

    def __init__(self):
        self.calls = []

    def __call__(self, level, message):
        self.calls.append((tuple(level), str(message)))


class R3NewDamageOnlyTests(unittest.TestCase):
    def setUp(self):
        _fake_bpy.data.objects.clear()

    # ── a) 改前已坏、改后不更差 → 不抛 + WARN ────────────────────────
    def test_a_broken_input_unchanged_is_tolerated_and_warned(self):
        before = _content(_section("Broken", 3, 2))
        after = _content(_section("Broken", 3, 2))
        error, stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNone(error, f"不该抛错：{error}")
        self.assertIn("[MaterialToResource][WARN] 输入自身不配平", stdout)
        self.assertIn("Broken", stdout)
        self.assertIn("if=3", stdout)
        self.assertIn("endif=2", stdout)
        self.assertIn("+1", stdout)
        self.assertIn("本节点已跳过该校验", stdout)
        self.assertIn("共 1 段", stdout)

    def test_a_broken_input_within_same_magnitude_is_tolerated(self):
        """3/2 → 4/3：差值仍是 +1，不更差 → 不抛。"""
        before = _content(_section("Broken", 3, 2))
        after = _content(_section("Broken", 4, 3))
        error, stdout, _rolled = _run_guard(_make_node(), before, after)
        self.assertIsNone(error, f"不该抛错：{error}")
        self.assertIn("输入自身不配平", stdout)

    # ── b) 改前已坏、改后更差 → 抛 ───────────────────────────────────
    def test_b_broken_input_getting_worse_raises(self):
        before = _content(_section("Broken", 3, 2))     # 差 +1
        after = _content(_section("Broken", 4, 1))      # 差 +3
        error, _stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNotNone(error, "更差必须抛错")
        self.assertIn("Broken", str(error))
        self.assertIn("+3", str(error))
        self.assertEqual(rolled, before, "回滚后文件内容必须等于改前")

    # ── c) 改前好、改后坏 → 抛 ───────────────────────────────────────
    def test_c_good_input_going_bad_raises(self):
        before = _content(_section("Good", 3, 3))
        after = _content(_section("Good", 3, 2))
        error, _stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNotNone(error, "本节点改坏结构必须抛错")
        self.assertIn("Good", str(error))
        self.assertEqual(rolled, before)

    def test_c_good_input_losing_gate_line_raises(self):
        """门控行变少也判死（改前配平的段才比门控）。"""
        before = _content(_section("Good", 3, 3, gates=2))
        after = _content(_section("Good", 3, 3, gates=1))
        error, _stdout, rolled = _run_guard(_make_node(), before, after)
        self.assertIsNotNone(error)
        self.assertIn("门控", str(error))
        self.assertEqual(rolled, before)

    def test_new_owned_gate_does_not_mask_a_lost_foreign_gate(self):
        node = _make_node()
        namespace = node_postprocess_material._matswitch_marker_identity(node)
        before = _content(_section("Good", 1, 1, gates=1))
        after = _content(("[Good]", [
            f"; @@MATSWITCH:{namespace}:$swapkey200:begin",
            "if $swapkey200 == 0",
            "ps-t0 = Resource-new",
            "endif",
            f"; @@MATSWITCH:{namespace}:$swapkey200:end",
        ]))

        error, _stdout, rolled = _run_guard(node, before, after)

        self.assertIsNotNone(error)
        self.assertIn("门控", str(error))
        self.assertEqual(rolled, before)

    def test_c_net_drift_raises(self):
        """真结构损失：丢一个 endif、别处没有任何补偿 → 全文件净差 −1 → 必须抛。"""
        before = _content(_section("Good", 3, 3), _section("Other", 2, 2))
        # Good 少一个 endif；Other 原样 → 全文件净差 0 → -1，没有任何段补偿
        after = _content(_section("Good", 3, 2), _section("Other", 2, 2))
        error, _stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNotNone(error, "丢了 endif 且无补偿时必须抛错")
        self.assertEqual(rolled, before, "回滚后文件内容必须等于改前")

    def test_c_net_drift_without_moved_sections_raises(self):
        """只有全文件净差能抓到的形态：所有不配平段在改前就坏（kind=input），
        但符号整体翻转使 |净差| 变大 —— 段级「不更差」全过，只有净差门能拦。

        m7（净差判定恒真通过）必须让本用例 FAIL。
        """
        # 改前：A 差 +1、B 差 -1 → 全文件净差 0
        before = _content(_section("A", 4, 3), _section("B", 2, 3), _section("Good", 3, 3))
        # 改后：A 仍 +1（不更差）、B 翻成 +1（|+1| 不更差）→ 全文件净差 +2
        after = _content(_section("A", 4, 3), _section("B", 3, 2), _section("Good", 3, 3))
        error, _stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNotNone(error, "全文件净差变大时必须抛错（段级判据拦不住）")
        self.assertIn("净差", str(error))
        self.assertEqual(rolled, before, "回滚后文件内容必须等于改前")

    def test_c_moved_sections_cancelling_are_tolerated(self):
        """对照：+1 与 −1 都落在透明段 → 不抛，只打 WARN（不升级 HIGH）。"""
        before = _content(
            _section("CustomShaderTransparencyClothA", 3, 3),
            _section("CustomShaderTransparencyClothB", 2, 2),
        )
        after = _content(
            _section("CustomShaderTransparencyClothA", 3, 2),
            _section("CustomShaderTransparencyClothB", 2, 3),
        )
        error, stdout, _rolled = _run_guard(_make_node(), before, after)
        self.assertIsNone(error, f"净和抵消时不该抛：{error}")
        self.assertIn("透明段重建", stdout)
        self.assertNotIn("WARN-HIGH", stdout, "透明段不应升级成 WARN-HIGH")
        self.assertNotIn("输入自身", stdout, "moved 类不许归因为输入")

    # ── B: 非透明段净增加 → WARN-HIGH（仍不判死）────────────────────
    def test_b_non_transparency_net_increase_raises_high_warning(self):
        """非透明段出现净增加 → WARN-HIGH + 汇总行，但不抛错、不回滚。"""
        before = _content(_section("TextureOverride_LOD0", 3, 3), _section("Other", 3, 3))
        # LOD0 丢 endif（+1）；Other 丢 if（-1）→ 净和 0，两边都不是透明段
        after = _content(_section("TextureOverride_LOD0", 3, 2), _section("Other", 2, 3))
        error, stdout, rolled = _run_guard(_make_node(), before, after)

        self.assertIsNone(error, "WARN-HIGH 不许阻断导出")
        self.assertIn("[MaterialToResource][WARN-HIGH] 非透明段出现 if/endif 净增加", stdout)
        self.assertIn("段=[TextureOverride_LOD0]", stdout)
        self.assertIn("差+1", stdout)
        self.assertIn("本次导出出现 2 处非透明段 if/endif 异常形态（WARN-HIGH）", stdout)
        self.assertNotIn("透明段重建导致段级", stdout, "非透明批不该打透明段汇总")
        self.assertEqual(rolled, before, "放过时不应改写文件")

    def test_b_transparency_batch_keeps_plain_warning(self):
        """一批里只要有一个落进透明段，整批都按透明搬移 WARN，不升级 HIGH。"""
        before = _content(
            _section("TextureOverride_LOD0", 3, 3),
            _section("CustomShaderTransparencyClothX", 2, 2),
        )
        after = _content(
            _section("TextureOverride_LOD0", 3, 2),
            _section("CustomShaderTransparencyClothX", 2, 3),
        )
        error, stdout, _rolled = _run_guard(_make_node(), before, after)
        self.assertIsNone(error)
        self.assertIn("透明段重建导致段级 if/endif 搬移", stdout)
        self.assertNotIn("WARN-HIGH", stdout, "透明批不该升级 HIGH")

    def test_b_mixed_batch_grades_per_row_by_symbol_pairing(self):
        """一真一假混合：透明段 −1 只能吸收等量正差，剩下的正差与非透明负差各自 WARN-HIGH。

        形态：A +1、C +2、透明段 −2、D −1（净差 0，能过净差门）。
        透明段负差 2 → A(+1) 被吸收、C(+2) 吸收不掉 → HIGH；D 是非透明负差 → HIGH。
        「全批 any() 降级」会把这 2 条也压成普通 WARN，故本条能锁住符号配对。

        注：主脑举例的「+1 / −1 / +1」净差是 +1，会在净差门就被判死（比 WARN-HIGH 更强），
        所以这里用净差 0 的等价形态。
        """
        before = _content(
            _section("TextureOverride_LOD0", 3, 3),
            _section("CustomShaderTransparencyCloth1", 4, 4),
            _section("OtherC", 4, 4),
            _section("OtherD", 3, 3),
        )
        after = _content(
            _section("TextureOverride_LOD0", 3, 2),          # +1
            _section("CustomShaderTransparencyCloth1", 4, 6),  # −2
            _section("OtherC", 5, 3),                        # +2
            _section("OtherD", 2, 3),                        # −1
        )
        error, stdout, _rolled = _run_guard(_make_node(), before, after)

        self.assertIsNone(error, f"净差 0 不该判死：{error}")
        highs = [line for line in stdout.splitlines()
                 if line.startswith("[MaterialToResource][WARN-HIGH]")]
        self.assertEqual(len(highs), 2, stdout)
        self.assertTrue(any("OtherC" in line for line in highs), highs)
        self.assertTrue(any("OtherD" in line for line in highs), highs)
        self.assertIn("本次导出出现 2 处非透明段 if/endif 异常形态（WARN-HIGH）", stdout)

    def test_b_high_warning_counted_in_report(self):
        """WARN-HIGH 的汇总句也要走 report 通道。"""
        node = _make_node()
        spy = _ReportSpy()
        node.report = spy
        before = _content(_section("TextureOverride_LOD0", 3, 3), _section("Other", 3, 3))
        after = _content(_section("TextureOverride_LOD0", 3, 2), _section("Other", 2, 3))
        error, _stdout, _rolled = _run_guard(node, before, after)
        self.assertIsNone(error)
        messages = [message for _level, message in spy.calls]
        self.assertTrue(
            any("WARN-HIGH" in message and "本次导出出现 2 处" in message for message in messages),
            messages,
        )

    # ── 可见性：report 也要收到 WARN ─────────────────────────────────
    def test_warn_is_also_sent_to_report_when_available(self):
        node = _make_node()
        spy = _ReportSpy()
        node.report = spy
        before = _content(_section("Broken", 3, 2))
        error, stdout, _rolled = _run_guard(node, before, before)
        self.assertIsNone(error)
        self.assertTrue(spy.calls, "有 report 时必须调用")
        self.assertTrue(any("输入自身不配平" in message for _level, message in spy.calls))
        self.assertIn("输入自身不配平", stdout)

    def test_warn_does_not_require_report(self):
        """节点没有 report 时只 print，不炸。"""
        node = _make_node()
        self.assertFalse(callable(getattr(node, "report", None)))
        before = _content(_section("Broken", 3, 2))
        error, stdout, _rolled = _run_guard(node, before, before)
        self.assertIsNone(error)
        self.assertIn("输入自身不配平", stdout)

    # ── 备份生命周期 ────────────────────────────────────────────────
    def test_backup_exists_after_rollback_and_equals_before(self):
        node = _make_node()
        before = _content(_section("Good", 3, 3))
        after = _content(_section("Good", 3, 2))
        with tempfile.TemporaryDirectory() as temp_dir:
            ini_path = os.path.join(temp_dir, "Mod.ini")
            Path(ini_path).write_text(before, encoding="utf-8")
            backup = ini_path + ".matswitch-bak"
            with self.assertRaises(node_postprocess_material.MaterialSwitchMarkerError):
                node._guard_material_switch_rewrite(ini_path, before, after)
            self.assertTrue(os.path.exists(backup), "失败回滚路径必须保留备份")
            self.assertEqual(Path(backup).read_text(encoding="utf-8"), before)
            self.assertEqual(Path(ini_path).read_text(encoding="utf-8"), before)

    def test_backup_is_removed_after_successful_write(self):
        node = _make_node()
        before = _content(_section("Good", 3, 3))
        after = _content(_section("Good", 3, 3))
        with tempfile.TemporaryDirectory() as temp_dir:
            ini_path = os.path.join(temp_dir, "Mod.ini")
            Path(ini_path).write_text(before, encoding="utf-8")
            backup = ini_path + ".matswitch-bak"
            node._guard_material_switch_rewrite(ini_path, before, after)
            self.assertTrue(os.path.exists(backup), "自校验阶段会先写备份")
            with open(ini_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(after)
            node._discard_matswitch_backup(ini_path)
            self.assertFalse(os.path.exists(backup), "成功写盘后必须删掉备份")


class R3DuplicateNamespaceTests(unittest.TestCase):
    """A：同名节点共用 <ns> → 导出期 WARN，不阻断、不抛错。

    t-1 同一对象连导两次 → 0 条；t-2 两个同名不同对象 → 1 条含 ×2；
    t-3 同名两对象里一个改名 → 0 条；t-4 真重复连导两次 → 两次各 1 条。
    """

    def setUp(self):
        node_postprocess_material.SSMTNode_PostProcess_MaterialBase._matswitch_export_sessions.clear()

    @staticmethod
    def _register(name, tree, instance_key, seen, warned, round_instances):
        node = _make_node(name)
        node.id_data = type("_Tree", (), {"name": tree})()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            node_postprocess_material._register_matswitch_namespaces(
                seen, warned,
                {node_postprocess_material._matswitch_marker_identity(node)},
                name, instance_key, round_instances=round_instances,
            )
        return buffer.getvalue()

    def test_t1_same_instance_twice_in_a_row_does_not_warn(self):
        """t-1：同一对象连导两次同一目录 → 第二次 0 条同名告警。"""
        seen, warned, round_instances = {}, {}, set()
        first = self._register("MaterialNode", "TreeA", 1001, seen, warned, round_instances)
        second = self._register("MaterialNode", "TreeA", 1001, seen, warned, round_instances)

        self.assertNotIn("同名节点共用命名空间", first)
        self.assertNotIn("同名节点共用命名空间", second, "同一节点再导一次不该告警")

    def test_t2_two_instances_same_name_warn_once_with_count(self):
        """t-2：两个同名不同对象 → 1 条告警且带 ×2。"""
        seen, warned, round_instances = {}, {}, set()
        first = self._register("MaterialNode", "TreeA", 1001, seen, warned, round_instances)
        second = self._register("MaterialNode", "TreeA", 1002, seen, warned, round_instances)

        self.assertNotIn("同名节点共用命名空间", first, "第一个节点不该告警")
        self.assertEqual(second.count("[MaterialToResource][WARN] 同名节点共用命名空间"), 1, second)
        self.assertIn("MaterialNode ×2", second)
        self.assertIn("导出会互相覆盖块", second)

    def test_t3_renamed_instance_does_not_warn(self):
        """t-3：两个同名对象里一个改名后再导 → 0 条。"""
        seen, warned, round_instances = {}, {}, set()
        self._register("MaterialNode", "TreeA", 1001, seen, warned, round_instances)
        # 第二个对象改名为 NodeB：ns 变了，不再撞
        out = self._register("NodeB", "TreeA", 1002, seen, warned, round_instances)
        self.assertNotIn("同名节点共用命名空间", out)

    def test_t4_true_duplicate_warns_each_export_round(self):
        """t-4：真重复（两个同名对象）连导两次 → 两次各 1 条。"""
        seen, warned, round_instances = {}, {}, set()

        def one_round():
            first = self._register("MaterialNode", "TreeA", 1001, seen, warned, round_instances)
            second = self._register("MaterialNode", "TreeA", 1002, seen, warned, round_instances)
            return first.count("同名节点共用命名空间") + second.count("同名节点共用命名空间")

        self.assertEqual(one_round(), 1, "第 1 轮应恰好 1 条")
        self.assertEqual(one_round(), 1, "第 2 轮仍应 1 条（warned 不许跨导出永久生效）")

    def test_duplicate_warning_is_reported_and_not_blocking(self):
        """告警走 report 通道，且不抛错。"""
        node = _make_node("MaterialNode")
        node.id_data = type("_Tree", (), {"name": "TreeA"})()
        spy = _ReportSpy()
        node.report = spy
        ns = node_postprocess_material._matswitch_marker_identity(node)
        seen = {ns: {999: "MaterialNode"}}
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            node_postprocess_material._register_matswitch_namespaces(
                seen, {}, {ns}, "MaterialNode", 1001, report=spy
            )
        self.assertIn("同名节点共用命名空间", buffer.getvalue())
        self.assertTrue(any("同名节点共用命名空间" in m for _l, m in spy.calls), spy.calls)


class MatswitchIdentityTests(unittest.TestCase):
    """`_matswitch_marker_identity` 的稳定性（审查2「未覆盖 1」）。"""

    @staticmethod
    def _node(name, tree):
        node = node_postprocess_material.SSMTNode_PostProcess_Material()
        node.name = name
        node.id_data = type("_Tree", (), {"name": tree})()
        return node

    def test_identity_is_stable_and_name_sensitive(self):
        identity = node_postprocess_material._matswitch_marker_identity
        first = identity(self._node("MaterialNode", "TreeA"))
        second = identity(self._node("MaterialNode", "TreeA"))
        self.assertEqual(first, second, "同树同名两次调用必须一致（不能是地址/随机数）")

        renamed = identity(self._node("MaterialNode2", "TreeA"))
        self.assertNotEqual(first, renamed, "节点改名必须换 ns")

        other_tree = identity(self._node("MaterialNode", "TreeB"))
        self.assertNotEqual(first, other_tree, "换蓝图树必须换 ns")

    def test_identity_has_no_address_like_segment(self):
        """防止有人改成 `id(node)` / `as_pointer()`（每次会话都变）。"""
        ns = node_postprocess_material._matswitch_marker_identity(
            self._node("MaterialNode", "TreeA")
        )
        self.assertNotIn("0x", ns.lower(), ns)
        self.assertNotRegex(ns, r"\b\d{6,}\b", f"ns 里出现长数字段，疑似地址：{ns}")
        self.assertRegex(ns, r"^[0-9A-Za-z_]+$", ns)


class R3CorpusEvidenceTests(unittest.TestCase):
    """d) 真实语料整段跑一遍（复用复现子体的 harness 思路，不改它的脚本）。"""

    def test_d_corpus_run_keeps_balanced_net_and_warns_about_moved_sections(self):
        if not CORPUS.is_file():
            self.fail(f"缺少语料文件：{CORPUS}（本用例是任务证据，不允许跳过）")
        if str(REPRO_DIR) not in sys.path:
            sys.path.insert(0, str(REPRO_DIR))
        import repro_corpus  # noqa: E402
        import repro_ttl_switch as harness  # noqa: E402

        # 被测代码必须来自当前仓库（可能是 worktree），语料只从主仓取（不入库）。
        modules = harness.load_modules(REPO)
        with tempfile.TemporaryDirectory() as temp_dir:
            mod_dir = Path(temp_dir) / "mod"
            mod_dir.mkdir()
            text, (_start, _end), _total = repro_corpus.slice_corpus()
            before = "\n".join(text) + "\n"
            ini_path = mod_dir / "mod.ini"
            ini_path.write_text(before, encoding="utf-8", newline="\n")
            repro_corpus.build(mod_dir)

            node = modules["custom"].SSMTNode_PostProcess_CustomMaterialAssign()
            node.name = "MaterialNode"
            node.use_global_assign = True
            node.target_items = []
            node.global_switch_groups = []
            node.material_switch_var = "$swapkey150"
            node.material_to_resource_override = False
            node.export_textures_as_dds = False
            node.debug_disable_fx_ttl = False
            node._create_cumulative_backup = lambda *_a, **_k: None

            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                node.execute_postprocess(str(mod_dir))   # 不抛 == exit 0
            stdout = buffer.getvalue()

            self.assertIn("TextureOverride_LOD0.2825da1e_44646_0", stdout, stdout[-2000:])
            self.assertIn("CustomShaderTransparencyCloth", stdout, stdout[-2000:])
            self.assertIn("+1", stdout, stdout[-2000:])
            self.assertIn("-1", stdout, stdout[-2000:])
            # 成功路径不残留取证备份
            self.assertFalse(
                os.path.exists(str(ini_path) + ".matswitch-bak"),
                "成功导出后不该留下 .matswitch-bak",
            )


if __name__ == "__main__":
    unittest.main()

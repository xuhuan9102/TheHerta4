# -*- coding: utf-8 -*-
"""材质切换块归属：只认成对标记（t1）、深度配对（t2）、幂等（t3）、落盘自校验（R3）。

t1 手写 ``if $swapkey150 == 0``（块内有 ``; [mesh:]`` 锚点）必须原样保留，
   不留孤儿 endif；t2 嵌套 if 要么整块不动、要么整块删净；t3 同一输入连跑
   两次 if/endif 与 ``$swapkey`` 门控数必须完全一致。

测试复用 tests/test_node_postprocess_material_htmi.py 的 fake-bpy 装载范式与
夹具（同一 PKG 桩、同一批模块对象），不重复造桩。
"""

import os
import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path

from tests.test_node_postprocess_material_htmi import (  # noqa: E402
    _FakeObject,
    _fake_bpy,
    _write_png,
    node_postprocess_custom_material_assign,
    node_postprocess_material,
)


def _swapkey_gate_count(lines):
    return sum(
        1 for line in lines
        if str(line).strip().casefold().startswith("if ")
        and "$swapkey" in str(line).casefold()
    )


def _if_balance(lines):
    """返回 (if 数, endif 数, 最深负深度)。最深负深度 < 0 即出现孤儿 endif。"""
    depth = 0
    worst = 0
    if_count = endif_count = 0
    for line in lines:
        stripped = str(line).strip().casefold()
        if stripped.startswith("if ") or stripped.startswith("if("):
            if_count += 1
            depth += 1
        elif stripped == "endif":
            endif_count += 1
            depth -= 1
            worst = min(worst, depth)
    return if_count, endif_count, worst


def _make_node(name="MaterialNode", switch_var="$swapkey150"):
    node = node_postprocess_material.SSMTNode_PostProcess_Material()
    node.name = name
    node.material_to_resource_override = False
    node.material_switch_var = switch_var
    return node


def _add_object(temp_dir, name, material_names=None, mesh_slots=None):
    material_names = material_names or ["DiffuseMap_Body"]
    texture = _write_png(temp_dir, f"{name}.png")
    obj = _FakeObject(
        name,
        mesh_slots or {"ps-t0": {"mark_name": "DiffuseMap", "mark_type": "Slot", "mark_slot": "ps-t0"}},
        [(material_name, texture) for material_name in material_names],
    )
    _fake_bpy.data.objects[obj.name] = obj
    return obj


def _run(node, sections, section_name, prefix="$swapkey", start=150):
    node.process_texture_override_section(
        section_name,
        sections,
        material_group_to_swapkey={},
        swap_key_prefix=prefix,
        next_swap_key_num=start,
        used_swap_keys=set(),
        transparency_sections_to_add=OrderedDict(),
    )


class MaterialSwitchMarkerOwnershipTests(unittest.TestCase):
    def setUp(self):
        _fake_bpy.data.objects.clear()

    # ── t1: 手写块原样保留 ────────────────────────────────────────────
    def test_t1_handwritten_swapkey_block_survives_with_mesh_anchor_inside(self):
        r"""t1：手写 ``if $swapkey150 == 0``（块内有 mesh 锚点）→ 整块原样保留，无孤儿 endif。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body")
            _add_object(temp_dir, "Eye")
            section_name = "[TextureOverride_Test]"
            handwritten = [
                "if $swapkey150 == 0",
                "  ; [mesh:Eye] [vertex_count:3]",
                "  ps-t0 = Resource-HandWrittenEye",
                "  drawindexed = 3,0,0",
                "endif",
            ]
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "ps-t0 = Resource-old-Body",
                    "drawindexed = 3,0,0",
                    *handwritten,
                ]),
                ("_config_path", temp_dir),
            ])

            _run(_make_node(), sections, section_name)
            lines = sections[section_name]

            self.assertEqual(
                sum(1 for line in lines if line.strip() == "if $swapkey150 == 0"), 1,
                "手写的 if 行被当成旧产物删掉了：\n" + "\n".join(map(str, lines)),
            )
            self.assertEqual(
                sum(1 for line in lines if line.strip() == "endif"), 1,
                "手写块留下了多余/丢失的 endif：\n" + "\n".join(map(str, lines)),
            )
            if_count, endif_count, worst = _if_balance(lines)
            self.assertEqual(if_count, endif_count, "\n".join(map(str, lines)))
            self.assertEqual(worst, 0, "出现孤儿 endif：\n" + "\n".join(map(str, lines)))
            self.assertIn("  ; [mesh:Eye] [vertex_count:3]", lines)

    # ── t2a: 块内有 mesh 锚点 → 不出现孤儿 endif ──────────────────────
    def test_t2a_block_with_mesh_anchor_never_leaves_orphan_endif(self):
        """t2(a)：号段内的 if 块里有 mesh 锚点 → 要么整块不动，要么整块删净。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body")
            _add_object(temp_dir, "Hand")
            section_name = "[TextureOverride_Test]"
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "drawindexed = 3,0,0",
                    "if $swapkey150 == 0",
                    "  ; [mesh:Hand] [vertex_count:3]",
                    "  drawindexed = 3,0,0",
                    "endif",
                    "if $swapkey151 == 1",
                    "  ; [mesh:Hand] [vertex_count:3]",
                    "  drawindexed = 6,0,0",
                    "endif",
                ]),
                ("_config_path", temp_dir),
            ])

            _run(_make_node(), sections, section_name)
            lines = sections[section_name]

            if_count, endif_count, worst = _if_balance(lines)
            self.assertEqual(if_count, endif_count, "\n".join(map(str, lines)))
            self.assertEqual(worst, 0, "出现孤儿 endif：\n" + "\n".join(map(str, lines)))
            # 两段手写门控要么都在，要么都不在；不允许只删 if 留 endif。
            gates = {line.strip() for line in lines if line.strip().startswith("if $swapkey15")}
            self.assertIn(gates, ({"if $swapkey150 == 0", "if $swapkey151 == 1"}, set()),
                          "\n".join(map(str, lines)))

    # ── t2b: 块内嵌套 if → 深度配对 ───────────────────────────────────
    def test_t2b_nested_if_inside_block_is_depth_paired(self):
        """t2(b)：手写块里嵌套 if → 结构完整，绝不出现游离 endif。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body")
            _add_object(temp_dir, "Hand")
            section_name = "[TextureOverride_Test]"
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "drawindexed = 3,0,0",
                    "if $swapkey150 == 0",
                    "  ; [mesh:Hand] [vertex_count:3]",
                    "  if $swapkey1 == 0",
                    "    drawindexed = 3,0,0",
                    "  endif",
                    "  drawindexed = 6,0,0",
                    "endif",
                ]),
                ("_config_path", temp_dir),
            ])

            _run(_make_node(), sections, section_name)
            lines = sections[section_name]

            if_count, endif_count, worst = _if_balance(lines)
            self.assertEqual(if_count, endif_count, "\n".join(map(str, lines)))
            self.assertEqual(worst, 0, "嵌套块被拆坏、留下游离 endif：\n" + "\n".join(map(str, lines)))
            self.assertEqual(
                sum(1 for line in lines if line.strip() == "if $swapkey150 == 0"), 1,
                "\n".join(map(str, lines)),
            )

    # ── t2b: 本节点标记块内含嵌套 if → 深度配对整块删净 ───────────────
    def test_t2b_own_marked_block_with_nested_if_is_deleted_wholly(self):
        """t2(b)：本节点标记块里嵌了 if → 重导出整块删净，不留游离 endif。

        生成侧只写单层 if，但块体可能被别的步骤（例如 pro 的目标块拆分）插入
        嵌套条件。删除必须按深度配对走到配对 end，而不是"删到第一个 endif"。
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body")
            section_name = "[TextureOverride_Test]"
            node = _make_node()
            namespace = node_postprocess_material._matswitch_marker_identity(node)
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "ps-t0 = Resource-old-Body",
                    "drawindexed = 3,0,0",
                    f"; @@MATSWITCH:{namespace}:$swapkey150:begin",
                    "if $swapkey150 == 0",
                    "  ; [mesh:Body] [vertex_count:3]",
                    "  if $swapkey1 == 0",
                    "    ps-t0 = Resource-StaleA",
                    "  endif",
                    "  ps-t0 = Resource-StaleB",
                    "  drawindexed = 6,0,0",
                    "endif",
                    f"; @@MATSWITCH:{namespace}:$swapkey150:end",
                ]),
                ("_config_path", temp_dir),
            ])

            _run(node, sections, section_name)
            lines = sections[section_name]

            if_count, endif_count, worst = _if_balance(lines)
            self.assertEqual(if_count, endif_count, "\n".join(map(str, lines)))
            self.assertEqual(worst, 0, "留下游离 endif：\n" + "\n".join(map(str, lines)))
            self.assertEqual(
                [line for line in lines if "Resource-Stale" in str(line)], [],
                "旧的标记块没有被整块删净：\n" + "\n".join(map(str, lines)),
            )
            self.assertEqual(
                [line for line in lines if "@@MATSWITCH" in str(line)
                 and namespace in str(line)], [],
                "旧标记残留：\n" + "\n".join(map(str, lines)),
            )

    # ── t2d: 别的节点实例的标记块 → 原样保留（归属只认自己的 ns）────────
    def test_t2d_foreign_namespace_block_is_kept_whole(self):
        r"""t2(d)：``@@MATSWITCH:<别的 ns>`` 包住的块整块保留，只删自己 ns 的块。

        旧实现的 bug 是按「变量名 + 编号」猜归属，会误删作者手写/别的节点写的同号段
        块。归属改成命名空间后，这条「不碰别人的块」是核心安全属性：把
        ``material.py:2733`` 的分支改成恒真（``if False``）本用例必须 FAIL。
        """
        node = _make_node()
        own = node_postprocess_material._matswitch_marker_identity(node)
        foreign = "OtherNode_deadbeef"
        lines = [
            "hash = 12345678",
            "; [mesh:Body] [vertex_count:3]",
            "drawindexed = 3,0,0",
            # 别的节点写的块：必须原样保留（含 mesh 锚点与 drawindexed）
            f"; @@MATSWITCH:{foreign}:$swapkey150:begin",
            "if $swapkey150 == 0",
            "  ; [mesh:Eye] [vertex_count:3]",
            "  ps-t0 = Resource-Foreign",
            "  drawindexed = 9,0,0",
            "endif",
            f"; @@MATSWITCH:{foreign}:$swapkey150:end",
            # 本节点上次写的块：必须删净
            f"; @@MATSWITCH:{own}:$swapkey151:begin",
            "if $swapkey151 == 0",
            "  ps-t0 = Resource-Stale",
            "endif",
            f"; @@MATSWITCH:{own}:$swapkey151:end",
            "drawindexed = 6,0,0",
        ]
        out = node._strip_generated_material_lines(
            list(lines), section_name="[TextureOverride_Test]", ini_path="Mod.ini"
        )

        self.assertIn(
            "  ps-t0 = Resource-Foreign", out,
            "别的节点的资源行被删了：\n" + "\n".join(map(str, out)),
        )
        # 反向约束：外来块里的非 ps-t 内容（mesh 锚点、drawindexed）也不许被削。
        self.assertIn(
            "  ; [mesh:Eye] [vertex_count:3]", out,
            "外来块里的 mesh 锚点被删了：\n" + "\n".join(map(str, out)),
        )
        self.assertIn(
            "  drawindexed = 9,0,0", out,
            "外来块里的绘制行被删了：\n" + "\n".join(map(str, out)),
        )
        self.assertEqual(
            sum(1 for line in out if f"@@MATSWITCH:{foreign}:" in str(line)), 2,
            "别的节点的标记被删了：\n" + "\n".join(map(str, out)),
        )
        self.assertNotIn(
            "Resource-Stale", "\n".join(map(str, out)),
            "本节点自己的旧块没删净：\n" + "\n".join(map(str, out)),
        )
        self.assertEqual(
            sum(1 for line in out if f"@@MATSWITCH:{own}:" in str(line)), 0,
            "本节点自己的旧标记没删净：\n" + "\n".join(map(str, out)),
        )
        if_count, endif_count, worst = _if_balance(out)
        self.assertEqual(if_count, endif_count, "\n".join(map(str, out)))
        self.assertEqual(worst, 0, "\n".join(map(str, out)))

    # ── t2c: 标记块未配平 → 抛错不删半截 ─────────────────────────────
    def test_t2c_unpaired_marked_block_raises_instead_of_half_deleting(self):
        """t2(c)：标记块扫到段尾仍不配平 → 抛错（点名段/变量），不删半截。"""
        node = _make_node()
        namespace = node_postprocess_material._matswitch_marker_identity(node)
        lines = [
            "hash = 12345678",
            "; [mesh:Body] [vertex_count:3]",
            f"; @@MATSWITCH:{namespace}:$swapkey150:begin",
            "if $swapkey150 == 0",
            "  drawindexed = 3,0,0",
        ]
        with self.assertRaises(node_postprocess_material.MaterialSwitchMarkerError) as ctx:
            node._strip_generated_material_lines(
                list(lines), section_name="[TextureOverride_Test]", ini_path="Mod.ini"
            )
        message = str(ctx.exception)
        self.assertIn("[TextureOverride_Test]", message)
        self.assertIn("$swapkey150", message)

    # ── 非 swapkey 形状的无标记条件块：if/endif 边界原样保留 ────────────
    def test_unmarked_foreign_if_boundaries_are_preserved(self):
        """消融/其它节点写的 ``if ((...))`` / ``if $ssmt_dissolve_… > 0`` 边界原样保留。

        注意块体内的 ``ps-t119`` 绑定行仍会被既有的 ``_is_generated_material_line``
        （裸 ``ps-t`` 前缀）删掉——这是本次授权外的已知交叉，见 FIX.md
        「已知交叉 · 不在本次授权范围」；这里只锁 if/endif 边界不被归属逻辑动到。
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body")
            section_name = "[TextureOverride_Test]"
            foreign_ifs = [
                "if (( $ssmt_dissolve_1_p0 > 0 ))",
                "if $ssmt_dissolve_1_p1 > 0",
            ]
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "drawindexed = 3,0,0",
                    foreign_ifs[0],
                    "  ps-t119 = ref Resource-DissolveMask",
                    "endif",
                    foreign_ifs[1],
                    "  ps-t119 = ref Resource-DissolveMask2",
                    "endif",
                ]),
                ("_config_path", temp_dir),
            ])

            _run(_make_node(), sections, section_name)
            lines = sections[section_name]

            self.assertEqual(
                [str(line).strip() for line in lines if str(line).strip().startswith("if ")],
                foreign_ifs,
                "无标记的第三方 if 被归属逻辑动了：\n" + "\n".join(map(str, lines)),
            )
            if_count, endif_count, worst = _if_balance(lines)
            self.assertEqual(if_count, endif_count, "\n".join(map(str, lines)))
            self.assertEqual(worst, 0, "\n".join(map(str, lines)))
            # 已知交叉（授权外）：块体内的 ps-t119 绑定行仍被旧 ps-t 前缀规则删掉。
            self.assertEqual(
                [line for line in lines if "ps-t119" in str(line)], [],
                "ps-t 前缀规则的行为变了，请同步 FIX.md 的已知交叉一节：\n"
                + "\n".join(map(str, lines)),
            )

    # ── t3: 幂等 ─────────────────────────────────────────────────────
    def test_t3_repeated_runs_keep_if_and_swapkey_counts(self):
        """t3：同一输入连跑两次，if/endif 数与 $swapkey 门控数完全一致。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            _add_object(temp_dir, "Body", ["DiffuseMap_A", "DiffuseMap_B"])
            section_name = "[TextureOverride_Test]"
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    "; [mesh:Body] [vertex_count:3]",
                    "ps-t0 = Resource-old-Body",
                    "drawindexed = 3,0,0",
                    "if $swapkey150 == 0",
                    "  ; [mesh:Body] [vertex_count:3]",
                    "  drawindexed = 6,0,0",
                    "endif",
                ]),
                ("_config_path", temp_dir),
            ])
            node = _make_node()

            _run(node, sections, section_name)
            first = list(sections[section_name])
            first_stats = (_if_balance(first), _swapkey_gate_count(first))

            _run(node, sections, section_name)
            second = list(sections[section_name])
            second_stats = (_if_balance(second), _swapkey_gate_count(second))

            self.assertEqual(
                first_stats, second_stats,
                "两次导出结构不一致（不幂等）：\n第一次：" + "\n".join(map(str, first))
                + "\n第二次：" + "\n".join(map(str, second)),
            )
            self.assertGreaterEqual(first_stats[1], 1, "本次导出没生成任何 $swapkey 门控")

    # ── R3: 落盘前自校验与回滚 ────────────────────────────────────────
    def test_r3_guard_rolls_back_when_foreign_gate_disappears(self):
        """R3：输出少了别人的 $swapkey 门控 → 抛错且文件回滚到改前内容。"""
        node = _make_node()
        before = "\n".join([
            "[TextureOverride_Test]",
            "if $swapkey150 == 0",
            "drawindexed = 3,0,0",
            "endif",
            "",
        ])
        after = "\n".join([
            "[TextureOverride_Test]",
            "drawindexed = 3,0,0",
            "",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            ini_path = os.path.join(temp_dir, "Mod.ini")
            Path(ini_path).write_text(before, encoding="utf-8")

            with self.assertRaises(node_postprocess_material.MaterialSwitchMarkerError) as ctx:
                node._guard_material_switch_rewrite(ini_path, before, after)

            self.assertIn("$swapkey", str(ctx.exception))
            self.assertEqual(Path(ini_path).read_text(encoding="utf-8"), before)

    def test_r3_guard_rejects_unbalanced_if(self):
        """R3：if/endif 配不平 → 抛错且文件回滚。"""
        node = _make_node()
        before = "\n".join(["[TextureOverride_Test]", "drawindexed = 3,0,0", ""])
        after = "\n".join([
            "[TextureOverride_Test]",
            "if $swapkey150 == 0",
            "drawindexed = 3,0,0",
            "",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            ini_path = os.path.join(temp_dir, "Mod.ini")
            Path(ini_path).write_text(before, encoding="utf-8")

            with self.assertRaises(node_postprocess_material.MaterialSwitchMarkerError):
                node._guard_material_switch_rewrite(ini_path, before, after)
            self.assertEqual(Path(ini_path).read_text(encoding="utf-8"), before)


BEGIN = "; @@MATSWITCH:"
END = "; @@MATSWITCH:"


def _marker(kind, var="$swapkey150", ns="nsx"):
    return f"; @@MATSWITCH:{ns}:{var}:{kind}"


def _mesh(name):
    return f"; [mesh:{name}] [vertex_count:3]"


class _SplitProbe(node_postprocess_custom_material_assign.SSMTNode_PostProcess_CustomMaterialAssign):
    """只装拆块所需的判定：B 是目标，A/D 不是。"""

    def __init__(self, targets):
        self.name = "MaterialNode"
        self._targets = set(targets)

    def _mesh_in_section_ib_scope(self, mesh_name):
        return True

    def _is_custom_target(self, obj):
        return obj in self._targets

    def find_object_by_mesh_name(self, mesh_name, object_filter=None):
        if object_filter is None or mesh_name not in self._targets:
            return None
        return mesh_name if object_filter(mesh_name) else None


def _pairs(lines):
    """返回 [(begin 行号, end 行号)]；不成对的位置单独列出。"""
    stack = {}
    pairs = []
    dangling = []
    for index, line in enumerate(lines):
        text = str(line).strip()
        if not text.startswith("; @@MATSWITCH:"):
            continue
        kind = text.rsplit(":", 1)[-1]
        if kind == "begin":
            stack.setdefault(text, []).append(index)
        elif kind == "end":
            begin_text = text[: -len("end")] + "begin"
            if stack.get(begin_text):
                pairs.append((stack[begin_text].pop(), index))
            else:
                dangling.append(index)
    for leftover in stack.values():
        dangling.extend(leftover)
    return pairs, dangling


class MaterialSwitchMarkerSplitTests(unittest.TestCase):
    def setUp(self):
        _fake_bpy.data.objects.clear()

    def test_t2c_markers_crossing_units_block_the_split(self):
        """标记跨 mesh 单元 → 不拆块，标记仍是一对一。"""
        lines = [
            "if $swapkey150 == 0",
            _marker("begin"),
            _mesh("A"), "ps-t0 = ARes", "drawindexed = 1,0,0",
            _mesh("B"), "ps-t0 = BRes", "drawindexed = 2,0,0",
            "endif",
            _marker("end"),
            ";MARK: tail",
        ]
        node = _SplitProbe({"B"})
        snapshot = list(lines)
        node._split_mixed_target_if_blocks(lines)

        self.assertEqual(lines, snapshot, "跨单元的标记块不该被拆：\n" + "\n".join(lines))
        pairs, dangling = _pairs(lines)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(dangling, [])

    def test_t2c_markers_inside_one_unit_split_keeps_pairing(self):
        """标记完整落在目标单元内 → 允许拆分，两块各自配对。"""
        lines = [
            "if $swapkey150 == 0",
            _mesh("A"), "ps-t0 = ARes", "drawindexed = 1,0,0",
            _mesh("B"),
            _marker("begin"),
            "if $swapkey151 == 0",
            "ps-t0 = BRes",
            "endif",
            _marker("end"),
            "drawindexed = 2,0,0",
            "endif",
            ";MARK: tail",
        ]
        node = _SplitProbe({"B"})
        node._split_mixed_target_if_blocks(lines)

        self.assertEqual(
            sum(1 for line in lines if line.strip() == "if $swapkey150 == 0"), 2,
            "混排块应拆成两个同条件块：\n" + "\n".join(lines),
        )
        pairs, dangling = _pairs(lines)
        self.assertEqual(dangling, [], "拆出半对标记：\n" + "\n".join(lines))
        # 输入里只有目标单元内那一对标记：拆完仍是一对，且完整落在目标块里。
        self.assertEqual(len(pairs), 1, "\n".join(lines))
        begin_index, end_index = pairs[0]
        self.assertLess(lines.index(_mesh("B")), begin_index)
        self.assertLess(begin_index, end_index)
        self.assertGreater(end_index, lines.index("if $swapkey151 == 0"))

    def test_t2c_reexport_after_split_does_not_accumulate_markers(self):
        """拆块后重导出：标记数与门控数不增长（不产生重复块）。"""
        with __import__("tempfile").TemporaryDirectory() as temp_dir:
            texture = _write_png(temp_dir, "body.png")
            obj = _FakeObject(
                "B",
                {"ps-t0": {"mark_name": "DiffuseMap", "mark_type": "Slot", "mark_slot": "ps-t0"}},
                [("DiffuseMap_A", texture), ("DiffuseMap_B", texture)],
            )
            _fake_bpy.data.objects[obj.name] = obj
            section_name = "[TextureOverride_Test]"
            sections = OrderedDict([
                (section_name, [
                    "hash = 12345678",
                    _mesh("B"),
                    "ps-t0 = Resource-old-B",
                    "drawindexed = 3,0,0",
                    _marker("begin"),
                    "if $swapkey150 == 0",
                    _mesh("B"),
                    "ps-t0 = Resource-old-B0",
                    "drawindexed = 3,0,0",
                    "endif",
                    _marker("end"),
                ]),
                ("_config_path", temp_dir),
            ])
            node = node_postprocess_material.SSMTNode_PostProcess_Material()
            node.name = "MaterialNode"
            node.material_to_resource_override = False
            node.material_switch_var = "$swapkey150"

            def run_once():
                node.process_texture_override_section(
                    section_name, sections,
                    material_group_to_swapkey={},
                    swap_key_prefix="$swapkey",
                    next_swap_key_num=150,
                    used_swap_keys=set(),
                    transparency_sections_to_add=OrderedDict(),
                )

            run_once()
            first = list(sections[section_name])
            first_pairs, first_dangling = _pairs(first)
            run_once()
            second = list(sections[section_name])
            second_pairs, second_dangling = _pairs(second)

            self.assertEqual(first_dangling, [])
            self.assertEqual(second_dangling, [], "\n".join(second))
            self.assertEqual(
                len(first_pairs), len(second_pairs),
                "重导出后标记数变了（重复块）：\n第一次 " + str(len(first_pairs))
                + " 对，第二次 " + str(len(second_pairs)) + " 对\n" + "\n".join(second),
            )
            self.assertEqual(
                sum(1 for line in first if line.strip().startswith("if $swapkey")),
                sum(1 for line in second if line.strip().startswith("if $swapkey")),
            )

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock


def _install_module(name, **attrs):
    """安装 Fake 模块到 sys.modules"""
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


PKG = "_node_vg_process_exact_match_test_pkg"
for package_name in (PKG, f"{PKG}.blueprint", f"{PKG}.common"):
    package = _install_module(package_name)
    package.__path__ = []


_fake_bpy = types.SimpleNamespace(
    types=types.SimpleNamespace(Node=object, Object=object),
    props=types.SimpleNamespace(
        StringProperty=lambda **_kwargs: None,
        BoolProperty=lambda **_kwargs: None,
    ),
    data=types.SimpleNamespace(texts={}),
)
_install_module("bpy", **_fake_bpy.__dict__)
_install_module(f"{PKG}.common.object_prefix_helper", ObjectPrefixHelper=types.SimpleNamespace(
    extract_prefix_info=lambda name: (name.split(".", 1)[0], ".") if "." in str(name) else None,
    normalize_prefix=lambda value: str(value or "").strip(),
    split_lod_prefix=lambda name: (name.split(".", 1)[0], name.split(".", 1)[1]) if "." in str(name) else ("", str(name or "").strip()),
    parse_prefix_parts=lambda prefix: {"bare_unique_str": str(prefix or "").strip().split(".", 1)[-1]},
))
_install_module(f"{PKG}.blueprint.node_base", SSMTNodeBase=object)


module_path = Path(__file__).resolve().parents[1] / "blueprint" / "node_vertex_group_process.py"
spec = importlib.util.spec_from_file_location(f"{PKG}.blueprint.node_vertex_group_process", module_path)
node_vertex_group_process = importlib.util.module_from_spec(spec)
sys.modules[f"{PKG}.blueprint.node_vertex_group_process"] = node_vertex_group_process
spec.loader.exec_module(node_vertex_group_process)


class _FakeMatchNode:
    def __init__(self, name, mapping, target_hash, exact_hash_match):
        self.name = name
        self.mapping_text_name = ""
        self.target_object = ""
        self.target_hash = target_hash
        self.exact_hash_match = exact_hash_match
        self._mapping = dict(mapping)

    def get_mapping_dict(self):
        return dict(self._mapping)


class _Groups(list):
    def __init__(self, *names):
        super().__init__()
        for name in names:
            self.new(name)

    def new(self, name):
        group = Mock(index=len(self))
        group.name = name
        self.append(group)
        return group

    def __contains__(self, name):
        return any(group.name == name for group in self)


class VertexGroupCleanupTests(unittest.TestCase):
    def test_unmapped_mixed_names_are_removed_before_gap_filling(self):
        node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        groups = _Groups("0", "0000esfsf", "0mask", "12.001extra", "12.01")
        obj = types.SimpleNamespace(vertex_groups=groups, data=types.SimpleNamespace(vertices=[]))

        self.assertEqual(node._merge_vertex_groups_by_prefix(obj), 0)
        self.assertEqual(node._remove_non_numeric_vertex_groups(obj), 4)
        self.assertEqual([g.name for g in groups], ["0"])

    def test_only_blender_duplicate_contributes_to_existing_numeric_weight(self):
        node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        groups = _Groups("12", "12.001", "12mask")
        assignments = [types.SimpleNamespace(group=i, weight=w)
                       for i, w in enumerate((.25, .125, .5))]
        vertex = types.SimpleNamespace(index=0, groups=assignments)
        obj = types.SimpleNamespace(vertex_groups=groups, data=types.SimpleNamespace(vertices=[vertex]))

        self.assertEqual(node._merge_vertex_groups_by_prefix(obj), 1)
        groups[0].add.assert_called_once_with([0], .375, 'REPLACE')
        self.assertEqual([g.name for g in groups], ["12", "12mask"])


class ExactMatchPriorityTests(unittest.TestCase):
    """测试精确匹配顶点组处理的优先级逻辑"""

    def test_target_hash_with_dot_suffix_is_not_collapsed_into_parent_hash(self):
        """测试带点后缀的目标哈希不会被折叠为父级哈希"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()

        self.assertTrue(
            process_node._matches_target_hash(
                "LOD0.ae1ab184-71202-29187.00裙子_copy",
                "LOD0.ae1ab184-71202-29187.00",
            )
        )
        self.assertFalse(
            process_node._matches_target_hash(
                "LOD0.ae1ab184-71202-29187.00裙子_copy",
                "LOD0.ae1ab184-71202-29187",
            )
        )
        self.assertTrue(
            process_node._matches_target_hash(
                "LOD0.ae1ab184-71202-29187.袜子_copy",
                "LOD0.ae1ab184-71202-29187",
            )
        )

    def test_comma_separated_target_hash_matches_multiple_prefixes(self):
        """逗号分隔的多个目标哈希应同时匹配多个前缀的物体"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        target_hash = "LOD0.789ae812-11451-16590,LOD0.789ae812-16590-0"

        # 两个前缀各自的物体都命中
        self.assertTrue(
            process_node._matches_target_hash("LOD0.789ae812-11451-16590.body", target_hash)
        )
        self.assertTrue(
            process_node._matches_target_hash("LOD0.789ae812-16590-0.hair", target_hash)
        )
        # 名称完全等于某个值时也命中
        self.assertTrue(
            process_node._matches_target_hash("LOD0.789ae812-11451-16590", target_hash)
        )
        # 其他前缀不命中
        self.assertFalse(
            process_node._matches_target_hash("LOD0.789ae812-99999-0.skirt", target_hash)
        )
        self.assertFalse(
            process_node._matches_target_hash("LOD1.789ae812-11451-16590.body", target_hash)
        )

    def test_comma_separated_target_hash_tolerates_spaces_and_empty_segments(self):
        """逗号分隔值容忍空格和空段"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        target_hash = " LOD0.789ae812-11451-16590 , , LOD0.789ae812-16590-0 ,"

        self.assertTrue(
            process_node._matches_target_hash("LOD0.789ae812-11451-16590.body", target_hash)
        )
        self.assertTrue(
            process_node._matches_target_hash("LOD0.789ae812-16590-0.hair", target_hash)
        )

    def test_comma_separated_target_hash_applies_mapping_to_both_objects(self):
        """逗号分隔的目标哈希应给两个前缀的物体都应用映射表"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        match_node = _FakeMatchNode(
            "Multi",
            {"DEF-A": "1"},
            "LOD0.789ae812-11451-16590,LOD0.789ae812-16590-0",
            False,
        )
        mapping_nodes = [
            {"node": match_node, "target_hash": match_node.target_hash, "index": 1, "type": "input"},
        ]

        merged_a = process_node.get_merged_mapping_for_object(
            "LOD0.789ae812-11451-16590.body", mapping_nodes
        )
        merged_b = process_node.get_merged_mapping_for_object(
            "LOD0.789ae812-16590-0.hair", mapping_nodes
        )
        merged_other = process_node.get_merged_mapping_for_object(
            "LOD0.789ae812-99999-0.skirt", mapping_nodes
        )

        self.assertEqual(merged_a, {"DEF-A": "1"})
        self.assertEqual(merged_b, {"DEF-A": "1"})
        self.assertEqual(merged_other, {})

    def test_exact_match_stops_further_merging(self):
        """测试精确匹配节点阻止后续映射的合并"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        exact_node = _FakeMatchNode(
            "Exact",
            {"DEF-A": "1", "DEF-B": "2"},
            "LOD0.ae1ab184-71202-29187",
            True,
        )
        later_exact_node = _FakeMatchNode(
            "ExactLater",
            {"DEF-A": "9"},
            "LOD0.ae1ab184-71202-29187",
            True,
        )
        normal_node = _FakeMatchNode(
            "Normal",
            {"DEF-C": "3"},
            "LOD0.ae1ab184-71202-29187",
            False,
        )
        mapping_nodes = [
            {"node": exact_node, "target_hash": exact_node.target_hash, "index": 1, "type": "input"},
            {"node": later_exact_node, "target_hash": later_exact_node.target_hash, "index": 2, "type": "input"},
            {"node": normal_node, "target_hash": normal_node.target_hash, "index": 3, "type": "input"},
        ]

        merged = process_node.get_merged_mapping_for_object(
            "LOD0.ae1ab184-71202-29187.袜子_copy",
            mapping_nodes,
        )

        self.assertEqual(merged, {"DEF-A": "1", "DEF-B": "2"})

    def test_threadsafe_exact_match_stops_further_merging(self):
        """测试线程安全的精确匹配也阻止后续映射合并"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        prepared_data = {
            "nodes": [
                {
                    "target_hash": "LOD0.ae1ab184-71202-29187",
                    "index": 1,
                    "type": "input",
                    "exact_match": True,
                    "mapping": {"DEF-A": "1"},
                },
                {
                    "target_hash": "LOD0.ae1ab184-71202-29187",
                    "index": 2,
                    "type": "input",
                    "exact_match": False,
                    "mapping": {"DEF-B": "2"},
                },
            ],
            "global_mappings": {},
        }

        merged = process_node.compute_mapping_for_object_threadsafe(
            "LOD0.ae1ab184-71202-29187.袜子_copy",
            prepared_data,
            text_cache={},
        )

        self.assertEqual(merged, {"DEF-A": "1"})

    def test_exact_hash_match_can_isolate_more_specific_hash(self):
        """测试精确哈希匹配能隔离更具体的哈希"""
        process_node = node_vertex_group_process.SSMTNode_VertexGroupProcess()
        specific_node = _FakeMatchNode(
            "Specific",
            {"DEF-Skirt": "75"},
            "LOD0.ae1ab184-71202-29187.00",
            True,
        )
        generic_node = _FakeMatchNode(
            "Generic",
            {"DEF-Skirt": "146"},
            "LOD0.ae1ab184-71202-29187",
            False,
        )
        mapping_nodes = [
            {"node": generic_node, "target_hash": generic_node.target_hash, "index": 1, "type": "input"},
            {"node": specific_node, "target_hash": specific_node.target_hash, "index": 2, "type": "input"},
        ]

        merged = process_node.get_merged_mapping_for_object(
            "LOD0.ae1ab184-71202-29187.00裙子_copy",
            mapping_nodes,
        )

        self.assertEqual(merged, {"DEF-Skirt": "75"})


if __name__ == "__main__":
    unittest.main()

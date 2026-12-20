"""Blender --background --factory-startup --python-exit-code 1 --python this_file.py."""

from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from unittest.mock import patch


ctx = run_path(str(Path(__file__).with_name("blender_regression_bone_matrix_numbering.py")))
bpy, base, matrix = ctx["bpy"], ctx["base"], ctx["matrix"]


def fields(node):
    layout = ctx["RecordedLayout"]()
    node.draw_buttons(bpy.context, layout)
    return {name for owner, name in layout.fields if owner == node}


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    base.register()
    matrix.register()
    tree = bpy.data.node_groups.new("SnapshotSwitch", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    assert not node.cb1_enabled and not node.cb1_use_pool
    options = {"cb1_variable", "cb1_key", "cb1_use_pool"}
    assert "cb1_enabled" in fields(node) and not options.intersection(fields(node))
    with TemporaryDirectory() as folder, \
            patch.object(matrix.GlobalConfig, "logic_name", matrix.LogicName.ZZMI), \
            patch.object(matrix.GlobalConfig, "get_generate_mod_name", return_value="test"), \
            patch.object(matrix.GlobalConfig, "_get_output_blueprint_tree", return_value=tree):
        target = Path(folder) / "test.ini"
        original = (
            "[Constants]\nglobal $zz_ms_seen_01 = 1\n[Present]\n$zz_ms_seen_01 = 0\n"
            "[TextureOverride_Deform]\n$zz_ms_occ_0 = 1\nif $zz_ms_occ_0 == 1\n"
            "    ResourceZZPalette_95de0d39_s1 = copy vs-t0 unless_null\nendif\n"
            "vs-t0 = ResourceZZMergedSkeleton_G0_s1\n"
            "[TextureOverride_Draw]\nhash = 95de0d39\nmatch_first_index = 0\nmatch_index_count = 3\n"
            "ib = ResourceTriangles\ndrawindexed = 3, 0, 0\n"
            "[ResourceZZMergedSkeleton_G0_s1]\narray = 15\n"
            "[ResourceSSMTBoneMatrixBindPosition_95de0d39]\ntype = StructuredBuffer\narray = 3\n"
            "[ResourceSSMTBoneMatrixBindBlend_95de0d39]\ntype = StructuredBuffer\narray = 3\n"
        )
        target.write_bytes(original.encode())
        node.cb1_variable = "$invalid name"
        node.execute_postprocess(folder)
        assert target.read_bytes() == original.encode()
        node.cb1_enabled = True
        assert options <= fields(node)
        try:
            node.validate_export_configuration()
        except ValueError:
            pass
        else:
            raise AssertionError("Enabled snapshot must validate its variable")
        node.cb1_variable = "$pose_lock"
        for use_pool in (False, True):
            node.cb1_use_pool = use_pool
            node.execute_postprocess(folder)
            result = target.read_text(encoding="utf-8")
            assert "[KeySSMTBoneMatrixCB1Snapshot]" in result
            assert ("[PoolSSMTBoneMatrixCB1Buffer]" in result) == use_pool
        node.cb1_enabled = False
        node.execute_postprocess(folder)
        assert target.read_text(encoding="utf-8").strip() == original.strip()
        rig = ctx["make_rig"]("TestPose", ("0", "2"))
        node.armature = rig
        node.frame_start = node.frame_end = 1
        node.cb1_variable = node.play_variable
        node.cb1_key = "not+a+valid+key!"
        node.execute_postprocess(folder)
        result = target.read_text(encoding="utf-8")
        assert "CommandListSSMTBoneMatrixSkin0" in result and "CB1" not in result
        node.armature = None
        item = node.rigs.add()
        item.armature = rig
        item.play_variable = "$pose_lock"
        node.cb1_variable = "$pose_lock"
        assert node._physics_reserved_variables().count("$pose_lock") == 1
        node.execute_postprocess(folder)
        result = target.read_text(encoding="utf-8")
        assert "CommandListSSMTBoneMatrixUpdateLayers" in result and "CB1" not in result
        node.cb1_enabled = True
        node.cb1_key = "Ctrl+B"
        node.cb1_variable = "$separate_lock"
        node.execute_postprocess(folder)
        assert "[PoolSSMTBoneMatrixCB1Buffer]" in target.read_text(encoding="utf-8")
        node.cb1_enabled = False
        node.execute_postprocess(folder)
        result = target.read_text(encoding="utf-8")
        assert "$separate_lock" not in result and "CB1" not in result
        assert "CommandListSSMTBoneMatrixSkin0" in result
    print("PASS: optional CB1 in snapshot-only, single-rig and layered Blender exports")


if __name__ == "__main__":
    main()

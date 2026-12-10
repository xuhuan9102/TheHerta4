"""Run with Blender --background --factory-startup --python-exit-code 1 --python this_file.py."""

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import bpy
from bpy_extras.anim_utils import action_get_channelbag_for_slot

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
base = importlib.import_module(f"{ROOT.name}.blueprint.node_base")
matrix = importlib.import_module(f"{ROOT.name}.blueprint.node_postprocess_bone_matrix")


def activate(obj):
    if bpy.context.object and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def make_rig(name, names):
    armature = bpy.data.armatures.new(name)
    obj = bpy.data.objects.new(name, armature)
    bpy.context.scene.collection.objects.link(obj)
    activate(obj)
    bpy.ops.object.mode_set(mode="EDIT")
    for index, name in enumerate(names):
        bone = armature.edit_bones.new(name)
        bone.head = (index, 0, 0)
        bone.tail = (index, 1, 0)
    bpy.ops.object.mode_set(mode="OBJECT")
    return obj


def select_edit(obj, names):
    for bone in obj.data.edit_bones:
        bone.select = bone.select_head = bone.select_tail = bone.name in names


def select_pose(obj, names):
    for pose in obj.pose.bones:
        if hasattr(pose, "select"):
            pose.select = pose.name in names
        else:
            pose.bone.select = pose.name in names


class RecordedLayout:
    def __init__(self):
        self.fields = []
        self.operators = []
        self.node = None

    def box(self, **kwargs):
        return self

    row = column = box

    def context_pointer_set(self, name, value):
        assert name == "node"
        self.node = value

    def label(self, **kwargs):
        pass

    def template_list(self, *args, **kwargs):
        pass

    def prop(self, owner, field, **kwargs):
        self.fields.append((owner, field))

    def operator(self, name, **kwargs):
        self.operators.append(name)
        return SimpleNamespace()


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    base.register()
    matrix.register()
    rig = make_rig("NumberingRig", ("ExtraA", "271", "ExtraB", "0273", "ExtraC", "Unselected", "LastA", "LastB"))
    other = make_rig("OtherRig", ("ExtraA", "ExtraB"))
    mesh = bpy.data.meshes.new("Mesh")
    mesh.from_pydata([(0, 0, 0)], [], [])
    skinned = bpy.data.objects.new("Skinned", mesh)
    bpy.context.scene.collection.objects.link(skinned)
    mod = skinned.modifiers.new("Deform", "ARMATURE")
    mod.object = rig
    skinned.vertex_groups.new(name="ExtraA").add([0], 0.75, "REPLACE")
    skinned.vertex_groups.new(name="ExtraC").add([0], 0.25, "REPLACE")
    skinned.vertex_groups.new(name="275").add([0], 1.0, "REPLACE")
    skinned.vertex_groups.new(name="LastB").add([0], 0.5, "REPLACE")
    other_mesh = bpy.data.objects.new("UnrelatedMesh", mesh.copy())
    bpy.context.scene.collection.objects.link(other_mesh)
    other_mesh.vertex_groups.new(name="276").add([0], 1.0, "REPLACE")
    constraint = other.pose.bones["ExtraA"].constraints.new("COPY_LOCATION")
    constraint.target, constraint.subtarget = rig, "ExtraA"
    rig.pose.bones["ExtraC"].keyframe_insert("location", frame=1)
    tree = bpy.data.node_groups.new("NumberingTest", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    layout = RecordedLayout()
    node.draw_buttons(bpy.context, layout)
    assert layout.node == node and (node, "bone_number_start") in layout.fields
    assert matrix.SSMT_OT_BoneMatrixNumberBones.bl_idname in layout.operators
    assert node.bl_rna.properties["bone_number_start"].name == "起始编号"
    assert "UNDO" in matrix.SSMT_OT_BoneMatrixNumberBones.bl_options
    node.rigs.add().armature = other
    node.rigs.add().armature = rig
    node.rig_index = 1

    activate(rig)
    node.bone_number_start = 270
    op = bpy.ops.ssmt4.bone_matrix_number_bones
    with bpy.context.temp_override(node=node):
        assert not op.poll(), "Object Mode must not act on stored selection"
        bpy.ops.object.mode_set(mode="EDIT")
        select_edit(rig, {"ExtraA", "ExtraB", "271", "0273"})
        node.rig_index = 0
        assert not op.poll(), "active armature and selected node entry must match"
        node.rig_index = 1
        assert op.poll() and op() == {"FINISHED"}
        assert set(rig.data.edit_bones.keys()) == {"270", "271", "272", "0273", "ExtraC", "Unselected", "LastA", "LastB"}
        assert node.bone_number_start == 270
        assert op() == {"CANCELLED"}, "already numeric bones should be unchanged"
        bpy.ops.object.mode_set(mode="POSE")
        select_pose(rig, {"ExtraC", "Unselected", "0273"})
        hidden = rig.pose.bones["Unselected"]
        if hasattr(hidden, "hide"):
            hidden.hide = True
        else:
            hidden.bone.hide = True
        node.bone_number_start = 273
        assert op.poll() and op() == {"FINISHED"}
        assert "274" in rig.pose.bones and "0273" in rig.pose.bones and "Unselected" in rig.pose.bones
        assert node.bone_number_start == 273
        select_pose(rig, {"LastA", "LastB"})
        node.bone_number_start = 65535
        assert op() == {"CANCELLED"} and "65535" not in rig.pose.bones
        assert "LastA" in rig.pose.bones and "LastB" in rig.pose.bones

        legacy = tree.nodes.new(matrix.NODE_IDNAME)
        legacy.armature = rig
        legacy.bone_number_start = 65535
        select_pose(rig, {"LastA"})
        with bpy.context.temp_override(node=legacy):
            assert op.poll() and op() == {"FINISHED"}
        assert "65535" in rig.pose.bones and "LastB" in rig.pose.bones

        duplicate = bpy.data.objects.new("SharedData", rig.data)
        bpy.context.scene.collection.objects.link(duplicate)
        select_pose(rig, {"LastB"})
        node.bone_number_start = 300
        assert op() == {"CANCELLED"} and "LastB" in rig.pose.bones and "300" not in duplicate.pose.bones
        bpy.data.objects.remove(duplicate, do_unlink=True)
        node.bone_number_start = 275
        assert op() == {"FINISHED"} and "276" in rig.pose.bones and "275" not in rig.pose.bones
        assert abs(skinned.vertex_groups["276"].weight(0) - 0.5) < 1e-6
        assert abs(skinned.vertex_groups["275"].weight(0) - 1.0) < 1e-6

    assert list(other.pose.bones.keys()) == ["ExtraA", "ExtraB"]
    assert constraint.subtarget == "270"
    assert abs(skinned.vertex_groups["270"].weight(0) - 0.75) < 1e-6
    assert abs(skinned.vertex_groups["274"].weight(0) - 0.25) < 1e-6
    animation = rig.animation_data
    bag = action_get_channelbag_for_slot(animation.action, animation.action_slot)
    assert any(curve.data_path == 'pose.bones["274"].location' for curve in bag.fcurves)
    print("PASS: bone matrix numbering UI, Edit/Pose operators, collision avoidance, rig isolation and bone references")



def test_bone_data_drivers():
    # Blender 5.0.1 keeps stale FCurve and variable paths for Armature Bone
    # paths when bones are renamed. A cached original value is not evidence.
    knob = 'Knob "A" \\ [x]'
    rig = make_rig("DriverRig", ("Owner", knob, "OtherChannel"))
    other = make_rig("UnchangedDriverRig", ("Owner", knob))

    def drive(curve, target, knob_path):
        variable = curve.driver.variables.new()
        variable.name = "control"
        variable.type = "SINGLE_PROP"
        source = variable.targets[0]
        source.id_type = "ARMATURE"
        source.id = target
        source.data_path = knob_path
        curve.driver.type = "AVERAGE"
        return source

    def evaluated(obj):
        return obj.evaluated_get(bpy.context.evaluated_depsgraph_get())

    local_knob = rig.data.bones[knob]
    local_knob["level"] = 5.0
    old_knob_path = local_knob.path_from_id('["level"]')
    local_owner = rig.data.bones["Owner"]
    local_curve = local_owner.driver_add("bbone_segments")
    local_target = drive(local_curve, rig.data, old_knob_path)
    obj_curve = rig.driver_add("location", 0)
    obj_target = drive(obj_curve, rig.data, old_knob_path)
    invalid_curve = rig.driver_add("location", 2)
    broken_path = local_knob.path_from_id() + '["missing"]'
    invalid_target = drive(invalid_curve, rig.data, broken_path)

    other.data.bones[knob]["level"] = 9.0
    other_curve = other.data.bones["Owner"].driver_add("bbone_segments")
    other_target = drive(other_curve, other.data, old_knob_path)
    unchanged_curve = rig.data.bones["OtherChannel"].driver_add("bbone_segments")
    external_source = drive(unchanged_curve, other.data, old_knob_path)

    activate(rig)
    bpy.context.scene.frame_set(5)
    assert evaluated(rig).data.bones["Owner"].bbone_segments == 5
    assert not invalid_curve.driver.is_valid
    assert evaluated(other).data.bones["Owner"].bbone_segments == 9
    tree = bpy.data.node_groups.new("DriverNumberingTest", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    node.bone_number_start = 270

    bpy.ops.object.mode_set(mode="EDIT")
    select_edit(rig, {"Owner", knob})
    with bpy.context.temp_override(node=node):
        assert bpy.ops.ssmt4.bone_matrix_number_bones() == {"CANCELLED"}
    assert set(rig.data.edit_bones.keys()) == {"Owner", knob, "OtherChannel"}
    assert local_curve.data_path == 'bones["Owner"].bbone_segments'

    bpy.ops.object.mode_set(mode="POSE")
    select_pose(rig, {"Owner", knob})
    with bpy.context.temp_override(node=node):
        assert bpy.ops.ssmt4.bone_matrix_number_bones() == {"FINISHED"}

    assert local_curve.data_path == 'bones["270"].bbone_segments'
    assert local_target.data_path == obj_target.data_path == 'bones["271"]["level"]'
    assert rig.data.path_resolve(local_target.data_path) == 5
    assert rig.data.path_resolve(local_curve.data_path) == 5
    assert other_curve.data_path == 'bones["Owner"].bbone_segments'
    assert other_target.data_path == external_source.data_path == old_knob_path
    assert unchanged_curve.data_path == 'bones["OtherChannel"].bbone_segments'

    rig.data.bones["271"]["level"] = 7.0
    rig.data.update_tag()
    bpy.context.scene.frame_set(6)
    assert local_curve.driver.is_valid and obj_curve.driver.is_valid
    assert invalid_target.data_path == broken_path and not invalid_curve.driver.is_valid
    assert evaluated(rig).data.bones["270"].bbone_segments == 7
    assert evaluated(rig).location.x == 7
    assert evaluated(rig).data.bones["OtherChannel"].bbone_segments == 9
    assert evaluated(other).data.bones["Owner"].bbone_segments == 9
    print("PASS: exact driver paths and new evaluated value, other armature unchanged")


if __name__ == "__main__":
    main()
    test_bone_data_drivers()

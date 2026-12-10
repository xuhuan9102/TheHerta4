"""Run with Blender --background --factory-startup --python-exit-code 1 --python this_file.py.

Deleting a bone used to leave its Bone Matrix rows behind: a capsule with no
binding pose and a parent override whose child was gone, both of which the export
rejects. Check that the rows disappear, that an explicit threshold of zero drops
them at once, and that the row under the cursor is not deleted while its number
is being retyped.
"""

import importlib
import sys
from pathlib import Path

import bpy

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
if not hasattr(bpy.types, "SSMTBlueprintTree"):
    bpy.ops.preferences.addon_enable(module=ROOT.name)
base = importlib.import_module(f"{ROOT.name}.blueprint.node_base")
matrix = importlib.import_module(f"{ROOT.name}.blueprint.node_postprocess_bone_matrix")
prune = importlib.import_module(f"{ROOT.name}.blueprint.node_bone_physics_prune")
viewport = importlib.import_module(f"{ROOT.name}.blueprint.node_bone_physics_viewport")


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
    for index, bone_name in enumerate(names):
        bone = armature.edit_bones.new(bone_name)
        bone.head = (index, 0, 0)
        bone.tail = (index, 1, 0)
    bpy.ops.object.mode_set(mode="OBJECT")
    return obj


def drop_bone(rig, name):
    activate(rig)
    bpy.ops.object.mode_set(mode="EDIT")
    rig.data.edit_bones.remove(rig.data.edit_bones[name])
    bpy.ops.object.mode_set(mode="OBJECT")


def rows(node):
    return (
        [body.slot for body in node.physics_bodies],
        [(link.first, link.second) for link in node.physics_links],
        [(link.child_slot, link.parent_slot) for link in node.parent_links],
    )


def poll_until_changed(node, limit=prune._MISS_LIMIT + 1):
    for _ in range(limit):
        if prune.prune_node(node):
            return True
    return False


def main():
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    rig = make_rig("PruneRig", ("0", "1", "2"))
    tree = bpy.data.node_groups.new("PruneTest", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig

    for slot in (0, 1, 2):
        body = node.physics_bodies.add()
        body.slot = slot
        body.kind = "DYNAMIC" if slot else "COLLIDER"
    viewport.sync_capsules(node, bpy.context.scene)
    assert prune.prune_node(node) is False, "a fully resolved node changes nothing"
    assert rows(node)[0] == [0, 1, 2]
    assert [body.viewport_object.name for body in node.physics_bodies] == [
        "0 · 碰撞胶囊", "1 · 刚体胶囊", "2 · 刚体胶囊",
    ]

    node.physics_links.add()
    node.physics_links[0].first, node.physics_links[0].second = 1, 2
    for child, parent in ((1, 0), (2, 1)):
        link = node.parent_links.add()
        link.child_slot, link.parent_slot = child, parent
    assert prune.prune_node(node) is False
    _, links, parents = rows(node)
    assert links == [(1, 2)] and parents == [(1, 0), (2, 1)]

    # Retyping a number must not delete the row it is being typed into.
    node.physics_bodies[2].slot = 7
    assert prune.prune_node(node) is False
    assert 7 in rows(node)[0], "the row under the cursor must survive one poll"
    node.physics_bodies[2].slot = 2
    assert poll_until_changed(node) is False, "returning to a live bone resets the count"

    guide_name = node.physics_bodies[2].viewport_object.name
    drop_bone(rig, "2")
    assert 2 not in {int(bone.name) for bone in rig.data.bones if bone.name.isdigit()}
    assert poll_until_changed(node) is True
    bodies, links, parents = rows(node)
    assert bodies == [0, 1], bodies
    assert links == [] and parents == [(1, 0)], (links, parents)
    assert guide_name not in bpy.data.objects, "the capsule of a deleted bone must not linger"
    assert node.physics_link_index == 0

    # A row dropped on the spot: an explicit cleanup run does not wait for polls.
    node.physics_bodies.add().slot = 5
    node.physics_link_index = 0
    assert prune.prune_node(node, threshold=0) is True
    assert rows(node)[0] == [0, 1]

    # Edit Mode keeps a stale bone list, so nothing may be pruned from it.
    node.physics_links.add()
    node.physics_links[0].first, node.physics_links[0].second = 0, 1
    prune.prune_node(node, threshold=0)
    activate(rig)
    bpy.ops.object.mode_set(mode="EDIT")
    rig.data.edit_bones.remove(rig.data.edit_bones["1"])
    assert "1" not in rig.data.edit_bones, "the edit bones are already gone"
    assert "1" in rig.data.bones, "Edit Mode keeps the old bone list"
    assert prune.prune_node(node, threshold=0) is False
    assert rows(node)[0] == [0, 1]
    bpy.ops.object.mode_set(mode="OBJECT")
    assert prune.prune_node(node, threshold=0) is True
    assert rows(node)[0] == [0] and rows(node)[1] == []

    # Deleting the armature object kills its rig entry, which export rejects.
    node.rigs.add().armature = make_rig("SpareRig", ("0",))
    node.rigs.add().armature = rig
    assert prune.prune_node(node, threshold=0) is False
    assert [entry.armature.name for entry in node.rigs] == ["SpareRig", "PruneRig"]
    bpy.data.objects.remove(rig, do_unlink=True)
    assert prune.prune_node(node, threshold=0) is True
    assert [entry.armature.name for entry in node.rigs] == ["SpareRig"]
    assert node.rig_index == 0
    # SpareRig still owns bone 0, so its capsule survives while the rows that
    # only PruneRig resolved are gone.
    assert rows(node)[0] == [0], rows(node)[0]

    assert prune.prune_all(threshold=0) == 0
    print("PASS: rows for deleted bones and armatures are pruned, retyped numbers are not")


if __name__ == "__main__":
    main()

"""Run with Blender --background --factory-startup --python-exit-code 1 --python this_file.py.

Covers the 物体消融 target list: the list is a scrolling UIList keyed by
``target_index``, and the edit operator adds, removes the highlighted row and
clears every row. Clearing must empty the collection without touching objects.
"""

import importlib
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parents[1]
if not hasattr(bpy.types, "SSMTBlueprintTree"):
    bpy.ops.preferences.addon_enable(module=ROOT.name)

dissolve = importlib.import_module(f"{ROOT.name}.blueprint.node_postprocess_dissolve")


def fresh_node(targets=0):
    tree = bpy.data.node_groups.new("消融列表测试", "SSMTBlueprintTreeType")
    node = tree.nodes.new(dissolve.SSMTNode_PostProcess_Dissolve.bl_idname)
    objects = []
    for index in range(targets):
        mesh = bpy.data.meshes.new(f"m{index}")
        obj = bpy.data.objects.new(f"目标物体{index:02d}", mesh)
        bpy.context.scene.collection.objects.link(obj)
        node.targets.add().object = obj
        objects.append(obj)
    return tree, node, objects


def call(node, index, selected=()):
    with bpy.context.temp_override(node=node, selected_objects=list(selected)):
        assert bpy.ops.ssmt.dissolve_edit_target(index=index) == {"FINISHED"}, index


def names(node):
    return [item.object.name for item in node.targets]


def main():
    # The list scrolls, so it needs an active-row property to key the UIList.
    _tree, node, _objects = fresh_node(3)
    assert hasattr(node, "target_index")
    node.target_index = 2
    assert node.target_index == 2

    # Removing drops the highlighted row, not the first one.
    _tree, node, objects = fresh_node(12)
    node.target_index = 5
    call(node, -2)
    assert len(names(node)) == 11, names(node)
    assert objects[5].name not in names(node)
    assert node.target_index == 5

    # Removing the last row pulls the highlight back onto the new last row.
    _tree, node, _objects = fresh_node(3)
    node.target_index = 2
    call(node, -2)
    assert len(node.targets) == 2
    assert node.target_index == 1

    # Adding skips objects that are already listed.
    _tree, node, objects = fresh_node(2)
    node.target_index = 0
    call(node, -1, selected=[objects[0]])
    assert len(node.targets) == 2
    assert node.target_index == 0, "an already-listed object must not move the highlight"

    # A new object lands on the last row, which is what the user sees next.
    node.target_index = 0
    call(node, -1, selected=[objects[1]])
    assert len(node.targets) == 2
    assert node.target_index == 0

    # Clearing every row is the point of the button: a long list goes away at
    # once, and the meshes it pointed at survive because only rows are removed.
    _tree, node, objects = fresh_node(83)
    node.target_index = 40
    call(node, -3)
    assert len(node.targets) == 0
    assert node.target_index == 0
    assert all(obj.name in bpy.data.objects for obj in objects)

    # Pressing clear on an empty list is not an error.
    _tree, node, _objects = fresh_node(0)
    call(node, -3)
    assert len(node.targets) == 0

    print("PASS: dissolve targets scroll, and remove/clear act on the highlighted rows")


if __name__ == "__main__":
    main()

"""Blender integration test: real Node Editor property changes use the viewport selection."""

from pathlib import Path
from runpy import run_path
from math import cos, isclose, sin, tau

from mathutils import Vector

fixtures = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_compound.py")))
bpy, base, matrix = fixtures["bpy"], fixtures["base"], fixtures["matrix"]
physics, view, ctx = fixtures["physics"], fixtures["view"], fixtures["ctx"]


def close(values, expected):
    return len(values) == len(expected) and all(isclose(a, b, abs_tol=1e-6) for a, b in zip(values, expected))


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    base.register()
    matrix.register()
    rig = ctx["make_rig"]("BatchRig", tuple(str(i) for i in range(12)))
    foreign = ctx["make_rig"]("OtherBatchRig", ("0",))
    scene = bpy.context.scene
    tree = bpy.data.node_groups.new("BatchBlueprint", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    other = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature, other.armature = rig, foreign
    for i in range(12):
        body = node.physics_bodies.add()
        body.slot = i
        body.body_id = f"local-{i}"
        body.kind = "DYNAMIC" if i < 10 else "COLLIDER"
        body.offset = (.002 * i, .003 * i, -.004 * i)
        body.static_friction = .25 + .01 * i
        body.mass = 1 + i
        body.box_size = (.15 + .002 * i, .21 + .003 * i, .14 + .004 * i)
    foreign_body = other.physics_bodies.add()
    foreign_body.kind = "DYNAMIC"
    foreign_body.body_id = "foreign"
    view.sync_capsules(node, scene)
    view.sync_capsules(other, scene)
    shapes = tuple(body.viewport_object for body in node.physics_bodies)
    foreign_shape = foreign_body.viewport_object
    original_mesh = shapes[0].data
    original_mesh.vertices[0].co.x += .017
    original_mesh.update()
    original_coords = tuple(tuple(vert.co) for vert in original_mesh.vertices)
    assert view.edited_guide(node.physics_bodies[0])

    area = next(a for a in bpy.context.screen.areas if a.type in {"NODE_EDITOR", "PROPERTIES"})
    area.type = "NODE_EDITOR"
    area.ui_type = base.SSMTBlueprintTree.bl_idname
    node.physics_index = 11  # Deliberately unrelated to the ten viewport choices.

    def select(*objects):
        for obj in bpy.context.view_layer.objects:
            obj.select_set(obj in objects)
        bpy.context.view_layer.objects.active = objects[0] if objects else None

    def enum(name, value):
        assert bpy.ops.wm.context_set_enum(data_path=f"node.physics_batch_settings.{name}", value=value) == {"FINISHED"}

    def num(name, value):
        assert bpy.ops.wm.context_set_float(data_path=f"node.physics_batch_settings.{name}", value=value) == {"FINISHED"}

    def snapshots():
        return tuple((body.slot, body.body_id, body.viewport_object, body.viewport_object.parent,
                      body.viewport_object.parent_bone, tuple(body.offset), body.mass, body.static_friction)
                     for body in node.physics_bodies)

    with bpy.context.temp_override(node=node, area=area):
        before = snapshots()
        select(*shapes[:10], foreign_shape)
        assert node.physics_batch_settings.shape == "CAPSULE" and snapshots() == before
        original_sync = view._sync_one
        refreshed = []

        def count_refresh(owner, scene, body, sources, *, create):
            if owner == node:
                refreshed.append(body.slot)
            return original_sync(owner, scene, body, sources, create=create)

        view._sync_one = count_refresh
        try:
            enum("shape", "BOX")
        finally:
            view._sync_one = original_sync
        assert refreshed == list(range(10)), refreshed
        assert node.physics_index == 11 and snapshots() == before
        assert [body.shape for body in node.physics_bodies] == ["BOX"] * 10 + ["CAPSULE"] * 2
        assert foreign_body.shape == "CAPSULE" and foreign_body.body_id == "foreign"
        assert shapes[0].data != original_mesh
        assert node.physics_bodies[0].saved_capsule_mesh == original_mesh
        assert tuple(tuple(vert.co) for vert in original_mesh.vertices) == original_coords

        select(shapes[0], shapes[1])
        assert node.physics_batch_settings.allow_deep_overlap
        assert not node.physics_batch_settings.allow_self_deep_overlap
        node.physics_bodies[1].allow_self_deep_overlap = True
        assert node.physics_batch_settings.allow_self_deep_overlap_mixed == "MIXED"
        enum("allow_self_deep_overlap_mixed", "ON")
        enum("allow_deep_overlap_mixed", "OFF")
        assert all(b.allow_self_deep_overlap and not b.allow_deep_overlap for b in node.physics_bodies[:2])
        assert not node.physics_bodies[2].allow_self_deep_overlap and node.physics_bodies[2].allow_deep_overlap
        node.physics_bodies[1].limit_twist = True
        assert node.physics_batch_settings.limit_twist_mixed == "MIXED"
        enum("limit_twist_mixed", "ON")
        assert all(body.limit_twist for body in node.physics_bodies[:2])
        assert not node.physics_bodies[2].limit_twist
        num("twist_angle", .27)
        assert all(isclose(body.twist_angle, .27, abs_tol=1e-7) for body in node.physics_bodies[:2])
        prior = tuple(tuple(body.box_size) for body in node.physics_bodies[:2])
        num("box_size_y", .38)
        for i, body in enumerate(node.physics_bodies[:2]):
            assert close(body.box_size, (prior[i][0], .38, prior[i][2]))

        shapes[0].location += Vector((.018, .02, -.026))
        shapes[1].location += Vector((-.023, .017, .037))
        offsets = tuple(tuple(view.shape_offset(body)) for body in node.physics_bodies[:2])
        num("offset_x", .11)
        for i, body in enumerate(node.physics_bodies[:2]):
            assert close(view.shape_offset(body), (.11, offsets[i][1], offsets[i][2]))
        num("scale_z", -.50)
        assert all(isclose(obj.scale.z, -.50) for obj in shapes[:2])
        assert shapes[2].scale.z == 1.0
        # Applying the same command uses each object's own transform and offset.
        packed = tuple(tuple(view.shape_offset(body)) for body in node.physics_bodies[:2])
        assert bpy.ops.ssmt4.bone_physics_body_edit(action="APPLY_SCALE") == {"FINISHED"}
        for i, body in enumerate(node.physics_bodies[:2]):
            assert close(body.viewport_object.scale, (1, 1, 1)) and close(body.offset, packed[i])

        select(shapes[0])
        enum("shape", "CAPSULE")
        assert shapes[0].data == original_mesh and view.edited_guide(node.physics_bodies[0])
        assert tuple(tuple(vert.co) for vert in shapes[0].data.vertices) == original_coords

        # The same control works for external colliders and mixed roles.
        select(shapes[10], shapes[11])
        enum("shape", "BOX")
        assert all(body.shape == "BOX" for body in node.physics_bodies[10:])
        solid = bpy.data.collections.new("BatchPieceTest")
        scene.collection.children.link(solid)
        enum("shape", "COMPOUND")
        enum("compound_collection", f"COLLECTION_{solid.session_uid}")
        assert all(body.compound_collection == solid for body in node.physics_bodies[10:])
        enum("shape", "BOX")
        select(shapes[0], shapes[11], foreign_shape)
        assert node.physics_batch_settings.kind == "MIXED"
        assert node.physics_batch_settings.shape == "MIXED"
        assert node.physics_batch_settings.pin_translation is False
        num("static_friction", .67)
        num("mass", 2.25)
        local, collider = node.physics_bodies[0], node.physics_bodies[11]
        assert close((local.static_friction, collider.static_friction, local.mass, collider.mass), (.67, .67, 2.25, 12))
        assert close((foreign_body.static_friction, foreign_body.mass), (.35, .1))
        enum("shape", "BOX")
        assert local.shape == collider.shape == "BOX" and foreign_body.shape == "CAPSULE"

        select(foreign_shape)
        enum("shape", "CAPSULE")
        assert all(body.shape == "BOX" for body in node.physics_bodies)
        assert foreign_body.shape == "CAPSULE"

        edit_links = bpy.ops.ssmt4.bone_physics_link_edit
        def pairs():
            return {tuple(sorted((link.first, link.second))) for link in node.physics_links}

        assert edit_links(selection="CHAIN") == {"CANCELLED"}
        select(shapes[5], shapes[3], shapes[6], shapes[4], shapes[10], foreign_shape)
        assert edit_links(selection="CHAIN") == {"FINISHED"}
        assert pairs() == {(3, 4), (4, 5), (5, 6)}
        assert edit_links(selection="RING") == {"CANCELLED"}  # Collinear.
        assert len(node.physics_links) == 3

        # The rest ring is tilted and its slots are deliberately scrambled.
        node.physics_links.clear()
        ring = [4, 9, 2, 5, 1, 7, 3, 8, 6]
        for i, slot in enumerate(ring):
            t = tau * i / len(ring)
            node.physics_bodies[slot].offset = (cos(t) - slot, .3 * sin(t) - .5, sin(t))
        view.sync_capsules(node, scene)
        select(*shapes[1:], foreign_shape)
        existing = node.physics_links.add()
        existing.first, existing.second, existing.stiffness = 9, 4, 777.
        assert edit_links(selection="RING") == {"FINISHED"}
        expected = {tuple(sorted(pair)) for pair in zip(ring, ring[1:] + ring[:1])}
        assert pairs() == expected and len(node.physics_links) == len(ring)
        assert node.physics_links[0].stiffness == 777.
        assert edit_links(selection="RING") == {"CANCELLED"}
        assert node.physics_link_index == len(ring) - 1
        assert edit_links(remove=True) == {"FINISHED"}
        assert edit_links(selection="RING") == {"FINISHED"} and pairs() == expected
        node.physics_links.clear()
        for _ in range(125):
            node.physics_links.add()
        assert edit_links(selection="RING") == {"CANCELLED"}
        assert len(node.physics_links) == 125
        node.physics_links.clear()
        assert edit_links() == {"FINISHED"} and len(node.physics_links) == 1
    print("PASS: spatial chains and rings, reversed duplicates, partial repair, capacity, manual edits")
    print("PASS: Node Editor property edits batch ten rigid bodies, colliders and mixed roles; guides, IDs and meshes preserved")


if __name__ == "__main__":
    main()

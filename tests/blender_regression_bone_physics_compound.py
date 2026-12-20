"""Blender test for editable collision geometry and rigid-body proxy transforms."""

from pathlib import Path
from runpy import run_path

import bmesh
import numpy as np
from mathutils import Vector

ctx = run_path(str(Path(__file__).with_name("blender_regression_bone_matrix_numbering.py")))
bpy, base, matrix = ctx["bpy"], ctx["base"], ctx["matrix"]
physics = __import__(f"{ctx['ROOT'].name}.blueprint.node_bone_physics", fromlist=["build_bone_physics"])
view = matrix.physics_viewport
packing = __import__(f"{ctx['ROOT'].name}.common.zzmi_bone_physics", fromlist=["solver_shader_source"])


def proxy_cube(collection, name, center, extents):
    mesh = bpy.data.meshes.new(name)
    vertices = [
        (x * extents[0], y * extents[1], z * extents[2])
        for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)
    ]
    mesh.from_pydata(vertices, [], [(0, 4, 6, 2), (1, 3, 7, 5), (0, 1, 5, 4),
                                    (2, 6, 7, 3), (0, 2, 3, 1), (4, 5, 7, 6)])
    obj = bpy.data.objects.new(name, mesh)
    collection.objects.link(obj)
    obj.location = center
    return obj


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    base.register()
    matrix.register()
    rig = ctx["make_rig"]("ColliderTest", ("0", "1"))
    ctx["activate"](rig)
    bpy.ops.object.mode_set(mode="EDIT")
    rig.data.edit_bones["1"].tail = (2.0, 0.0, 0.0)
    bpy.ops.object.mode_set(mode="OBJECT")
    tree = bpy.data.node_groups.new("ColliderBlueprint", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    scene = bpy.context.scene
    node.physics_edit_capsules = True
    for slot, mode in ((0, "COLLIDER"), (1, "DYNAMIC")):
        body = node.physics_bodies.add()
        body.slot = slot
        body.kind = mode
        body.shape = "BOX" if slot == 0 else "CAPSULE"
    view.sync_capsules(node, scene)

    def config():
        return physics.build_bone_physics(node, scene, node._rig_configuration(scene), 2,
                                          lambda _rig: False, node._physics_reserved_variables())

    preview_signature = view._LivePreview.__new__(view._LivePreview)
    preview_signature.node = node
    assert node.physics_solver == "SPRING"
    spring = config()
    assert spring.spring_bones and spring.solver_params[2] == 1
    assert b"SSMT_PHYSICS_SPRING" in packing.solver_shader_source(b"original", spring.assets())
    spring_signature = preview_signature._settings()
    # Simulate a saved node from a .blend without this property.
    node.property_unset("physics_solver")
    assert node.physics_solver == "RIGID"
    start = config()
    assert not start.spring_bones
    before = preview_signature._settings()
    assert spring_signature != before
    guide = node.physics_bodies[0].viewport_object
    assert not view.edited_guide(node.physics_bodies[0])
    # A manually touched legacy wire from older files is deliberately retained.
    editable_mesh = guide.data
    legacy = bpy.data.meshes.new("Legacy Wire")
    guide.data = legacy
    tags = {name: guide[name] for name in (view._GUIDE_SEED, view._GUIDE_KIND)}
    tags[view._GUIDE_SIZE] = tuple(guide[view._GUIDE_SIZE])
    for name in tags:
        del guide[name]
    view._wire_box(legacy, node.physics_bodies[0].box_size, node.physics_bodies[0].box_corner)
    view.sync_capsules(node, scene)
    assert len(guide.data.polygons) > 0 and guide.get(view._GUIDE_SEED)
    view._wire_box(legacy, node.physics_bodies[0].box_size, node.physics_bodies[0].box_corner)
    for name in tags:
        del guide[name]
    legacy.vertices[0].co.x += .25
    legacy.update()
    view.sync_capsules(node, scene)
    assert len(legacy.polygons) == 0
    assert preview_signature._settings() == before and config().assets() == start.assets()
    guide.data = editable_mesh
    for name, value in tags.items():
        guide[name] = value
    guide.scale = (2., 1., .5)
    assert preview_signature._settings() != before
    rounded_scaled = config().capsules[0].compound
    assert rounded_scaled is not None
    assert np.allclose(np.ptp(rounded_scaled.pieces[0].vertices, axis=0), (.32, .24, .095), atol=1e-6)
    guide.scale = (1., 1., 1.)
    assert preview_signature._settings() == before
    offset = Vector((.03, -.02, .05))
    for item, original in zip(node.physics_bodies, start.capsules):
        guide = item.viewport_object
        assert not any(guide.lock_location)
        guide.location += offset
        expected = (rig.matrix_world @ rig.data.bones[str(item.slot)].matrix_local).to_3x3() @ offset
        view.sync_capsules(node, scene)
        modified = config().capsules[item.slot]
        assert np.allclose(np.asarray(modified.center) - original.center, expected, atol=1e-6)
        assert modified.head == original.head
        view.apply_shape_transform(item)
        assert np.allclose(item.offset, offset)
        assert np.allclose(config().capsules[item.slot].center, modified.center, atol=1e-6)
        assert (guide.location - Vector(guide[view._GUIDE_ORIGIN])).length < 1e-6
    assert not config().has_compounds
    assert packing.solver_shader_source(b"original", config().assets()) == b"original"
    assert np.array_equal(np.frombuffer(dict(config().assets())["SSMTBonePhysicsJointOptions.buf"], "<f4")[:4],
                          (2, 0, 6, 0)), "legacy packed header must be unchanged"

    collection = bpy.data.collections.new("Hull")
    scene.collection.children.link(collection)
    left = proxy_cube(collection, "Hull", (0., .50, 0.), (.10, .07, .05))
    bpy.context.view_layer.update()
    for index, item in enumerate(node.physics_bodies):
        item.compound_collection = collection
        item.shape = "COMPOUND"
        shape = config().capsules[index].compound
        assert len(shape.pieces) == 1
        assert np.allclose(shape.center, (0., .5, 0.), atol=1e-6)
        assert np.allclose(shape.pieces[0].center, (0., 0., 0.), atol=1e-6)
        assert len(shape.pieces[0].vertices) == 8
        expected_inertia = np.array([(.07 ** 2 + .05 ** 2) / 3.,
                                     (.10 ** 2 + .05 ** 2) / 3.,
                                     (.10 ** 2 + .07 ** 2) / 3.])
        assert np.allclose(np.diagonal(shape.inverse_inertia), 1.0 / expected_inertia, rtol=1e-5)
        assert len(item.viewport_object.data.edges) > 0
        assert all(item.viewport_object.lock_scale)
    packed = np.frombuffer(dict(config().assets())["SSMTBonePhysicsJointOptions.buf"], "<f4").reshape(-1, 4)
    assert packing.solver_shader_source(b"original", config().assets()).startswith(
        b"#define SSMT_PHYSICS_COMPOUND 1\n"
    )
    table = int(packed[0, 3])
    assert table == 10 and int(packed[table, 1]) == int(packed[table + 3, 1]) == 1
    assert np.isfinite(packed).all()
    shape_module = __import__(f"{ctx['ROOT'].name}.blueprint.bone_physics_compound_source",
                              fromlist=["source_signature"])
    signature = shape_module.source_signature(collection)
    ctx["activate"](left)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(left.data)
    for vert in bm.verts:
        if vert.co.x > 0.0:
            vert.co.x += .02
    bmesh.update_edit_mesh(left.data)
    assert shape_module.source_signature(collection) != signature
    during = config().capsules[0].compound
    bpy.ops.object.mode_set(mode="OBJECT")
    later = config().capsules[0].compound
    assert np.allclose(during.center, later.center)
    assert abs(later.center[0]) > .005
    for item in node.physics_bodies:
        item.compound_collection = None
        try:
            config()
        except ValueError as exc:
            assert "网格集合" in str(exc)
        else:
            raise AssertionError("an unassigned collection must not silently use a sphere")
        item.compound_collection = collection

    extra = bpy.data.collections.new("TwoPieces")
    scene.collection.children.link(extra)
    proxy_cube(extra, "First", (-.10, .50, 0.), (.03, .07, .05))
    proxy_cube(extra, "Second", (.10, .50, 0.), (.03, .07, .05))
    for item in node.physics_bodies:
        item.compound_collection = extra
        try:
            config()
        except ValueError as exc:
            assert "只能有" in str(exc)
        else:
            raise AssertionError("a second mesh must not be merged into one body")
        item.compound_collection = collection

    flat = bpy.data.collections.new("Degenerate")
    scene.collection.children.link(flat)
    proxy_cube(flat, "Planar points", (0., 0., 0.), (.03, .07, 0.))
    for item in node.physics_bodies:
        item.compound_collection = flat
        try:
            config()
        except ValueError as exc:
            assert "凸壳" in str(exc) or "体积" in str(exc) or "退化" in str(exc)
        else:
            raise AssertionError("coplanar geometry must not silently use a sphere")
        item.compound_collection = collection

    print("PASS: bone-local offsets both roles with rotation, old ABI, editable convex pieces and packed GPU data")




def test_direct_mesh_editing():
    rig = ctx["make_rig"]("EditableColliderRig", ("0", "1"))
    rig.rotation_euler = (.13, .26, -.31)
    rig.scale = (1.7, .65, 1.25)
    bpy.context.view_layer.update()
    tree = bpy.data.node_groups.new("EditableColliderTree", base.SSMTBlueprintTree.bl_idname)
    tree.use_fake_user = True
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    scene = bpy.context.scene
    for slot, mode in ((0, "COLLIDER"), (1, "DYNAMIC")):
        item = node.physics_bodies.add()
        item.slot, item.kind = slot, mode
        item.shape = "BOX" if slot == 0 else "CAPSULE"
        item.offset = (.025, -.04, .015)
    view.sync_capsules(node, scene)

    def shape_config():
        return physics.build_bone_physics(node, scene, node._rig_configuration(scene), 2,
                                          lambda _rig: False, node._physics_reserved_variables())

    assert not shape_config().has_compounds
    for index, item in enumerate(node.physics_bodies):
        guide = item.viewport_object
        assert len(guide.data.polygons) > 0 and not guide.hide_select
        assert not view.edited_guide(item)
        original = max(v.co.y for v in guide.data.vertices)
        if index == 0:
            item.box_size[1] *= 1.5
        else:
            item.length *= 1.5
        assert max(v.co.y for v in guide.data.vertices) > original
        guide.scale = (1.2, .95, .78)
        guide.location += Vector((.014, -.02, -.011))
        assert not view.edited_guide(item)

    assert shape_config().has_compounds  # Anisotropy uses the actual geometry without marking it hand-edited.
    for index, item in enumerate(node.physics_bodies):
        obj = item.viewport_object
        ctx["activate"](obj)
        bpy.ops.object.mode_set(mode="EDIT")
        editable = bmesh.from_edit_mesh(obj.data)
        for vert in editable.verts:
            vert.co.x += .035
        bmesh.update_edit_mesh(obj.data)
        assert view.edited_guide(item)
        animated_bind = rig.matrix_world @ rig.data.bones[str(index)].matrix_local
        target = view.shape_offset(item) + Vector((.035 * obj.scale.x, rig.data.bones[str(index)].length / 2, 0))
        assert np.allclose(shape_config().capsules[index].center, animated_bind @ target, atol=1e-6)
        bpy.ops.object.mode_set(mode="OBJECT")
        shape = shape_config().capsules[index].compound
        before = tuple(tuple(vert.co) for vert in obj.data.vertices)
        view.sync_capsules(node, scene)
        assert tuple(tuple(vert.co) for vert in obj.data.vertices) == before
        assert view.edited_guide(item) and item.compound_collection is None
        view.apply_shape_transform(item)
        frozen = shape_config().capsules[index].compound
        assert np.allclose(frozen.center, shape.center, atol=1e-6)
        assert np.allclose(frozen.radius, shape.radius, atol=1e-6)

    body = node.physics_bodies[1]
    ctx["activate"](body.viewport_object)
    bpy.ops.object.mode_set(mode="EDIT")
    mesh = bmesh.from_edit_mesh(body.viewport_object.data)
    new_geometry = bmesh.ops.duplicate(mesh, geom=list(mesh.verts) + list(mesh.edges) + list(mesh.faces))["geom"]
    for elem in new_geometry:
        if isinstance(elem, bmesh.types.BMVert):
            elem.co.x += .25
    bmesh.update_edit_mesh(body.viewport_object.data)
    try:
        shape_config()
    except ValueError as exc:
        assert "凸包" in str(exc)
    else:
        raise AssertionError("a second island must not be merged into one body")
    bmesh.ops.delete(mesh, geom=new_geometry, context="VERTS")
    bmesh.update_edit_mesh(body.viewport_object.data)
    bpy.ops.object.mode_set(mode="OBJECT")
    assert len(shape_config().capsules[1].compound.pieces) == 1

    if "--persistence" in __import__("sys").argv:
        from tempfile import TemporaryDirectory

        wanted = shape_config().capsules[1].compound
        with TemporaryDirectory(prefix="herta_edited_proxy_", dir=Path(__file__).parent) as directory:
            filepath = str(Path(directory) / "compound_reopen.blend")
            bpy.ops.wm.save_as_mainfile(filepath=filepath)
            bpy.ops.wm.open_mainfile(filepath=filepath)
            node = bpy.data.node_groups["EditableColliderTree"].nodes[0]
            scene = bpy.context.scene
            assert view.edited_guide(node.physics_bodies[1])
            view.sync_capsules(node, scene)
            assert wanted == shape_config().capsules[1].compound
    print("PASS: both automatically generated meshes editable, pose/scale correct, edits survive sync, one hull per body")




def test_self_collision_list():
    rig = ctx["make_rig"]("SelfPickerRig", ("0", "1", "2", "3", "4"))
    other_rig = ctx["make_rig"]("OtherPickerRig", ("0",))
    tree = bpy.data.node_groups.new("SelfPickerTree", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    other = tree.nodes.new(matrix.NODE_IDNAME)
    other.armature = other_rig
    foreign_body = other.physics_bodies.add()
    foreign_body.kind = "DYNAMIC"
    for slot in range(4):
        item = node.physics_bodies.add()
        item.slot = slot
        item.kind = "COLLIDER" if slot == 3 else "DYNAMIC"
    scene = bpy.context.scene
    view.sync_capsules(node, scene)
    view.sync_capsules(other, scene)
    guides = tuple(item.viewport_object for item in node.physics_bodies)
    foreign = foreign_body.viewport_object

    def select(*objects):
        for obj in bpy.context.view_layer.objects:
            obj.select_set(obj in objects)
        bpy.context.view_layer.objects.active = objects[0] if objects else None
        assert set(bpy.context.selected_objects) == set(objects)

    area = next(a for a in bpy.context.screen.areas if a.type == "NODE_EDITOR" or a.type == "PROPERTIES")
    area.type = "NODE_EDITOR"
    area.ui_type = base.SSMTBlueprintTree.bl_idname
    with bpy.context.temp_override(node=node, area=area):
        op = bpy.ops.ssmt4.bone_physics_self_edit
        node.physics_index = 2  # Different from either selected target below.
        select()
        assert op() == {"CANCELLED"} and not node.physics_self_colliders
        select(foreign)
        assert op() == {"CANCELLED"} and not foreign_body.body_id
        select(guides[3])
        assert op() == {"CANCELLED"} and not node.physics_bodies[3].body_id
        guides[0].parent = other_rig
        guides[0].parent_bone = "0"
        select(guides[0])
        assert op() == {"CANCELLED"} and not node.physics_bodies[0].body_id
        view.sync_capsules(node, scene)

        select(guides[0], guides[1], guides[3], foreign, other_rig)
        assert op() == {"FINISHED"}
        assert node.physics_index == 2 and not node.physics_bodies[2].body_id
        assert not node.physics_bodies[3].body_id and not foreign_body.body_id
        ids = {node.physics_bodies[0].body_id, node.physics_bodies[1].body_id}
        assert len(ids) == 2 and {entry.body_id for entry in node.physics_self_colliders} == ids
        assert set(bpy.context.selected_objects) == {guides[0], guides[1], guides[3], foreign, other_rig}
        select(guides[1])
        assert op() == {"CANCELLED"} and len(node.physics_self_colliders) == 2

        saved_id = node.physics_bodies[1].body_id
        node.physics_bodies[1].slot = 4
        assert node.physics_bodies[1].body_id == saved_id
        cfg = physics.build_bone_physics(node, scene, node._rig_configuration(scene), 5,
                                        lambda _rig: False, node._physics_reserved_variables())
        assert cfg.self_collision_slots == (0, 4)
        assert cfg.self_collision_pairs == ((0, 3),)
        shader = packing.solver_shader_source(b"example", cfg.assets())
        assert b"SSMT_PHYSICS_SELF_COLLISION" in shader
        assert b"SSMT_PHYSICS_COMPOUND" not in shader

        # The self pair owns its deep-contact policy. Only the third lane changes,
        # so a live edit needs a new input buffer but the same shader variant.
        preview = view._LivePreview.__new__(view._LivePreview)
        preview.node, preview.scene = node, scene
        before = preview._settings()
        payload = np.frombuffer(cfg.assets()[-1][1], "<f4").reshape(-1, 4)
        np.testing.assert_array_equal(payload[-2], (0., 3., 0., 0.))
        for index in (0, 1):
            node.physics_bodies[index].allow_self_deep_overlap = True
            assert preview._settings() != before
            before = preview._settings()
            edited = physics.build_bone_physics(node, scene, node._rig_configuration(scene), 5,
                                                lambda _rig: False, node._physics_reserved_variables())
            rows = np.frombuffer(edited.assets()[-1][1], "<f4").reshape(-1, 4)
            np.testing.assert_array_equal(rows[:-2], payload[:-2])
            np.testing.assert_array_equal(rows[-2], (0., 3., float(index), 0.))
            assert packing.solver_shader_source(b"example", edited.assets()) == shader

        node.physics_self_index = next(i for i, row in enumerate(node.physics_self_colliders)
                                       if row.body_id == saved_id)
        select()  # Removal still uses the selected list entry, not the viewport.
        assert op(remove=True) == {"FINISHED"}
        cfg = physics.build_bone_physics(node, scene, node._rig_configuration(scene), 5,
                                        lambda _rig: False, node._physics_reserved_variables())
        assert cfg.self_collision_slots == (0,)
        assert cfg.self_collision_pairs == ()
        assert packing.solver_shader_source(b"example", cfg.assets()) == (
            b"#define SSMT_PHYSICS_CAPSULES_ONLY 1\n#define SSMT_PHYSICS_SPRING 1\nexample"
        )
    print("PASS: node-editor add consumes viewport rigid selection, never upper row; ownership and lists correct")




def test_nonuniform_capsule_axes():
    rig = ctx["make_rig"]("AnisotropicRig", ("0", "1"))
    rig.rotation_euler = (.17, -.23, .42)
    rig.scale = (1.3, 1.3, 1.3)
    bpy.context.view_layer.update()
    tree = bpy.data.node_groups.new("AnisotropicProxyTree", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    scene = bpy.context.scene
    for slot, kind in ((0, "COLLIDER"), (1, "DYNAMIC")):
        body = node.physics_bodies.add()
        body.slot, body.kind = slot, kind
        body.radius, body.length = .05, .18
        body.offset = (.013, -.017, .021)
    view.sync_capsules(node, scene)

    def build():
        return physics.build_bone_physics(node, scene, node._rig_configuration(scene), 2,
                                          lambda _rig: False, node._physics_reserved_variables())

    assert not build().has_compounds
    for body in node.physics_bodies:
        body.viewport_object.scale = (-1.5, 1.5, -1.5)
    assert not build().has_compounds, "uniform negative mirrors keep the stock analytic capsule"

    for body in node.physics_bodies:
        body.viewport_object.scale = (1., .65, 1.)
    assert build().has_compounds, "the independent Y scale must flatten the caps too"

    for item in node.physics_bodies:
        guide = item.viewport_object
        guide.scale = (-1.75, .65, .40)
        guide.location += Vector((.021, .012, -.014))
        assert not view.edited_guide(item)
        assert view.scaled_guide_requires_convex(item)
        settings = build()
        shape = settings.capsules[item.slot].compound
        packed = np.frombuffer(dict(settings.assets())["SSMTBonePhysicsJointOptions.buf"], "<f4").reshape(-1, 4)
        piece_row = int(packed[int(packed[0, 3]) + 3 * item.slot, 0])
        count = int(packed[piece_row + 1, 0])
        assert np.allclose(packed[piece_row + 2:piece_row + 2 + count, :3], shape.pieces[0].vertices, atol=1e-7)
        axes = np.array((rig.matrix_world @ rig.data.bones[str(item.slot)].matrix_local).to_3x3()).T
        bind = rig.matrix_world @ rig.data.bones[str(item.slot)].matrix_local
        expected_center = bind @ (view.shape_offset(item) + Vector((0., .5, 0.)))
        points = np.asarray(shape.pieces[0].vertices) @ (axes / np.linalg.norm(axes, axis=1)[:, None]).T
        assert np.allclose(np.ptp(points, axis=0), np.array((.10 * 1.75, .18 * .65, .10 * .40)) * 1.3, atol=1e-6)
        assert np.allclose(shape.center, expected_center, atol=1e-6)
        settings = view._LivePreview.__new__(view._LivePreview)
        settings.node = node
        previous = settings._settings()
        guide.scale.z = .75  # same maximum, but the preview must notice the squeezed axis.
        assert settings._settings() != previous
        guide.scale.z = .40
        view.apply_shape_transform(item)
        baked = build().capsules[item.slot].compound
        assert tuple(guide.scale) == (1., 1., 1.) and view.edited_guide(item)
        assert np.allclose(baked.center, shape.center, atol=1e-6)
        assert np.allclose(sorted(baked.pieces[0].vertices), sorted(shape.pieces[0].vertices), atol=1e-6)

    node.physics_bodies.remove(1)
    body = node.physics_bodies[0]
    body.shape = "BOX"
    # Make the fixture's second box template from a new body, rather than
    # overwriting the user's customised mesh on the first body.
    other = node.physics_bodies.add()
    other.slot = 1
    other.shape = "BOX"
    other.box_corner = 0.0
    view.sync_capsules(node, scene)
    other.viewport_object.scale = (2.0, .65, .4)
    assert not view.scaled_guide_requires_convex(other), "an unrounded rectangular box is exact on its analytic path"
    assert build().capsules[1].compound is None
    print("PASS: per-axis authored shape, both roles, signed/rotated axes, applied scale/offset unchanged")

if __name__ == "__main__":
    main()
    test_direct_mesh_editing()
    test_self_collision_list()
    test_nonuniform_capsule_axes()

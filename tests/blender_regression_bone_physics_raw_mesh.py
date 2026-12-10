"""Exact dense convex authoring through a real Blender mesh and the live-preview input path."""

from pathlib import Path
from runpy import run_path
from importlib import import_module
from math import cos, sin, sqrt, tau

import bmesh
import numpy as np

fixture = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_compound.py")))
bpy, base, matrix = fixture["bpy"], fixture["base"], fixture["matrix"]
physics, view, ctx = fixture["physics"], fixture["view"], fixture["ctx"]
source = import_module(f"{ctx['ROOT'].name}.blueprint.bone_physics_compound_source")
packing = import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_physics")
raw = import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_compound")


def closed_surface_fixture(count):
    """Generate an authored convex test model; production never runs this on edit meshes."""
    points = []
    for i in range(count):
        z = 1. - 2. * (i + .5) / count
        rad = sqrt(1. - z*z)
        a = i * tau / ((1 + sqrt(5)) / 2)
        points.append((.035 * rad * cos(a), .055 * rad * sin(a), .08 * z))
    return source._hull(points)


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    base.register()
    matrix.register()
    rig = ctx["make_rig"]("DenseActualMesh", ("0",))
    tree = bpy.data.node_groups.new("DenseActualMesh", base.SSMTBlueprintTree.bl_idname)
    node = tree.nodes.new(matrix.NODE_IDNAME)
    node.armature = rig
    body = node.physics_bodies.add()
    body.kind = "COLLIDER"
    scene = bpy.context.scene
    view.sync_capsules(node, scene)
    obj = body.viewport_object
    original, _ = source.mesh_snapshot(obj)
    directions = np.concatenate((np.eye(3), -np.eye(3), np.random.default_rng(250).normal(size=(200, 3))))
    ctx["activate"](obj)

    def config():
        return physics.build_bone_physics(node, scene, node._rig_configuration(scene), 1,
                                          lambda _rig: False, node._physics_reserved_variables())

    assert len(original) == 24 and not config().has_compounds
    bpy.ops.object.mode_set(mode="EDIT")
    for stage, scale in ((1, np.ones(3)), (2, np.array((-1.7, .52, .35)))):
        obj.scale = tuple(scale)
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.subdivide(number_cuts=1, smoothness=0.0)
        if stage == 2:
            edit = bmesh.from_edit_mesh(obj.data)
            bmesh.ops.reverse_faces(edit, faces=tuple(edit.faces))
            bmesh.update_edit_mesh(obj.data)
        pre_points, pre_edges, pre_faces = source.mesh_surface(obj)
        compiled = config()
        piece, = compiled.capsules[0].compound.pieces
        expected_n = (90, 354)[stage - 1]
        assert len(pre_points) == len(piece.vertices) == expected_n
        assert len(pre_edges) == len(piece.edges)
        expected = np.asarray(pre_points) * scale + np.array((0., .5, 0.))
        points = np.asarray(piece.vertices) + np.asarray(compiled.capsules[0].center)
        assert np.allclose(points, expected, atol=2e-8)
        # Every support plane still sees the same undistorted original surface.
        baseline_points = np.asarray(original) * scale + np.array((0., .5, 0.))
        assert np.allclose((points @ directions.T).max(axis=0),
                           (baseline_points @ directions.T).max(axis=0), atol=3e-8)
        joint = np.frombuffer(dict(compiled.assets())["SSMTBonePhysicsJointOptions.buf"], "<f4").reshape(-1, 4)
        row = int(joint[0, 3])
        piece_row = int(joint[row, 0])
        assert int(joint[piece_row + 1, 0]) == expected_n
        assert int(joint[row, 3]) == compiled.preview_vertices_per_body == max(378, 2 * len(pre_edges))
        assert source.mesh_surface(obj) == (pre_points, pre_edges, pre_faces)
        print(f"PASS: Edit Mode subdivisions={stage}: {expected_n} raw vertices, {len(pre_edges)} edges, signed-scale/support unchanged")
    bpy.ops.object.mode_set(mode="OBJECT")

    for count in (104, 512, 513):
        if count == 104:
            verts, faces = closed_surface_fixture(count)
        else:
            # A prism has provably convex caps and sides. Insert the last
            # vertex on a cap for the over-budget case: it still counts raw.
            sides = 256
            verts = [(cos(i * tau / sides) * .035, y, sin(i * tau / sides) * .08)
                     for y in (-.055, .055) for i in range(sides)]
            faces = [(i, (i + 1) % sides, sides + (i + 1) % sides, sides + i) for i in range(sides)]
            faces.extend((tuple(range(sides)), tuple(range(sides, 2 * sides))))
            if count == 513:
                verts.append((0., .055, 0.))
                faces.pop()
                faces.extend((sides + i, sides + (i + 1) % sides, 512) for i in range(sides))
        assert len(verts) == count
        authored = bpy.data.meshes.new(f"Authored {count}")
        authored.from_pydata(verts, [], faces)
        authored.update()
        obj.data = authored
        if count <= raw.MAX_MESH_SOURCE_VERTICES:
            piece, = config().capsules[0].compound.pieces
            assert len(piece.vertices) == count
            assert np.array_equal(np.asarray(tuple(tuple(v.co) for v in authored.vertices), dtype="<f4"),
                                  np.asarray(verts, dtype="<f4"))
        else:
            try:
                config()
            except ValueError as error:
                assert str(count) in str(error) and str(raw.MAX_MESH_SOURCE_VERTICES) in str(error)
            else:
                raise AssertionError("an over-budget authored shape must report exact count, not reduce geometry")

    points, tri = source.box_seed((.20, .20, .20), 0.)
    concave = np.asarray(points).copy()
    concave[0] *= .18
    malformed = bpy.data.meshes.new("Concave authored surface")
    malformed.from_pydata(concave, [], tri)
    malformed.update()
    obj.data = malformed
    try:
        config()
    except ValueError as error:
        assert "凹面" in str(error)
    else:
        raise AssertionError("concave authored points must not be filled by a convex hull")
    edge_tuple = tuple(tuple(edge.vertices) for edge in malformed.edges)
    opened = bpy.data.meshes.new("Open authored surface")
    opened.from_pydata(points, edge_tuple, tri[:-1])
    opened.update()
    obj.data = opened
    try:
        config()
    except ValueError as error:
        assert "闭合" in str(error)
    else:
        raise AssertionError("missing faces must not synthesize a closed hull")
    print("PASS: genuine 104/512-vertex convex inputs retained, 513/concave/open inputs explicitly rejected")


if __name__ == "__main__":
    main()

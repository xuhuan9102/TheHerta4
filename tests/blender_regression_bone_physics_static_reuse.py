"""Run exact geometry/cache invalidation and DX11 immutable upload reuse in Blender.

The tiny copy shader isolates preparation from FXC. It does not test solver math.
"""

from importlib import import_module
from pathlib import Path
from runpy import run_path
from statistics import median
from time import perf_counter, sleep
import json

import numpy as np

env = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_raw_mesh.py")))
ctx, bpy, base, matrix, physics, viewport = (env[k] for k in ("ctx", "bpy", "base", "matrix", "physics", "view"))
package = ctx["ROOT"].name
geometry = import_module(f"{package}.blueprint.bone_physics_preview_geometry")
native = import_module(f"{package}.common.zzmi_bone_physics_preview_dx11")

bpy.ops.wm.read_factory_settings(use_empty=True)
base.register()
matrix.register()
rig = ctx["make_rig"]("PreviewExactReuse", tuple(str(i) for i in range(8)))
tree = bpy.data.node_groups.new("Preview Exact Reuse", base.SSMTBlueprintTree.bl_idname)
node = tree.nodes.new(matrix.NODE_IDNAME)
node.armature = rig
for i in range(8):
    body = node.physics_bodies.add()
    body.slot, body.kind = i, "DYNAMIC" if i == 7 else "COLLIDER"
    body.radius, body.length, body.mass = .04, .13, .5
viewport.sync_capsules(node, bpy.context.scene)
guide = node.physics_bodies[0].viewport_object
ctx["activate"](guide)
bpy.ops.object.mode_set(mode="EDIT")
for _ in range(2):
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.subdivide(number_cuts=1, smoothness=0.0)
bpy.ops.object.mode_set(mode="OBJECT")
assert len(guide.data.vertices) == 354
original_fingerprint = env["source"].geometry_fingerprint(*env["source"].mesh_snapshot(guide))
assert geometry.seed_fingerprint(geometry.mesh_signature(guide)[0]) == original_fingerprint
for body in list(node.physics_bodies)[1:-1]:
    body.viewport_object.data = guide.data.copy()
scene = bpy.context.scene
cache = viewport._preview_geometry
calls = []
original_bake = geometry.bake_guide_shape

def count_bake(obj, *args, **kw):
    calls.append(obj.name)
    return original_bake(obj, *args, **kw)

geometry.bake_guide_shape = count_bake

def build(with_cache):
    return physics.build_bone_physics(
        node, scene, node._rig_configuration(scene), 8, lambda _rig: False,
        node._physics_reserved_variables(),
        preview_geometry=cache if with_cache else None,
    )

def timed_build(with_cache):
    start = perf_counter()
    configuration = build(with_cache)
    baked = perf_counter() - start
    start = perf_counter()
    assets = configuration.assets()
    return configuration, assets, baked, perf_counter() - start

_, uncached_assets, no_cache, pack_seconds = timed_build(False)
original, before, first_build, _ = timed_build(True)
assert before == uncached_assets
assert len(calls) == 7, calls
repeats = []
for _ in range(3):
    cached, after, wall, _ = timed_build(True)
    repeats.append(wall)
    assert before == after and all(c.compound is o.compound for c, o in zip(cached.capsules, original.capsules))
assert len(calls) == 7

native._cache_directory = lambda: None
native._shader_source = lambda _assets: b"""
Buffer<float4> Bodies : register(t97);
Buffer<float4> JointOptions : register(t108);
RWBuffer<float> Palette : register(u7);
[numthreads(1,1,1)] void main() {
    Palette[3] = Bodies[1].x;
    Palette[4] = JointOptions[0].x;
}
"""

def toggle():
    with bpy.context.temp_override(node=node):
        assert bpy.ops.ssmt4.bone_physics_viewport_preview() == {"FINISHED"}

def tick():
    start = perf_counter()
    while not viewport._session.tick():
        assert perf_counter() - start < 20
        sleep(.005)
    return viewport._session.driver

def value(driver):
    bind = np.repeat(np.eye(4, dtype="<f4")[None,:3], driver.capacity, axis=0)
    return float(driver.step(bind, 0., 0, 0, 0., 0.)[0,0,3])

try:
    begin = perf_counter()
    toggle()
    first = tick()
    first_wall = perf_counter() - begin
    before_pose = value(first)
    first_inputs, first_joint = list(first.inputs), first.joint_input[0]
    assert len(calls) == 7

    begin = perf_counter()
    toggle()
    toggle()
    second = tick()
    repeat_wall = perf_counter() - begin
    assert len(calls) == 7 and list(second.inputs) == first_inputs and second.joint_input[0] == first_joint
    assert value(second) == before_pose
    # A live parallel driver always has different writable buffers while
    # referencing the same private backend and same immutable inputs.
    bytecode = native._compile(native._shader_source(before))
    with second._backend.lock:
        other = native.PreviewSolver(original, bytecode=bytecode, assets=before, backend=second._backend)
        assert other.state.value != second.state.value
        assert other.palette.value != second.palette.value
        assert other.texture.value != second.texture.value
        assert list(other.inputs) == first_inputs and other.joint_input[0] == first_joint
        other.close()

    changed_at = perf_counter()
    for vertex in guide.data.vertices:
        vertex.co.x += .03125  # Exact authored edit, unchanged topology.
    guide.data.update()
    third = tick()
    edit_wall = perf_counter() - changed_at
    assert third is not second, "an edited mesh did not trigger rebuild"
    assert len(calls) == 8, calls
    assert third.inputs[0] == first_inputs[0] and third.inputs[2:] == first_inputs[2:]
    assert third.inputs[1] != first_inputs[1] and third.joint_input[0] != first_joint
    assert abs(value(third) - before_pose - .03125) < 5e-6
    new, packed, _, repack = timed_build(True)
    assert packed == build(False).assets()
    assert len(calls) == 8

    # Changing selection alone must not invalidate, but edit-mode ordered faces
    # and coordinates must be checked even if the underlying datablock persists.
    ctx["activate"](guide)
    bpy.ops.object.mode_set(mode="EDIT")
    edit = tick()
    assert geometry.seed_fingerprint(geometry.mesh_signature(guide)[0]) == env["source"].geometry_fingerprint(
        *env["source"].mesh_snapshot(guide))
    assert edit is not third and len(calls) == 9
    bpy.ops.mesh.select_all(action="DESELECT")
    assert tick() is edit and len(calls) == 9
    bpy.ops.object.mode_set(mode="OBJECT")
    again = tick()
    assert again is not edit and len(calls) == 9
    assert len(again._backend.static_inputs) == 7
    warm_ticks = []
    for _ in range(25):
        start = perf_counter()
        assert viewport._session.tick() and viewport._session.driver is again
        warm_ticks.append(perf_counter() - start)
finally:
    viewport.stop_preview()

print("STATIC_PREP_BENCH", json.dumps(dict(
    edited_actors=7, vertices_each=354, old_build_ms=no_cache*1000, new_build_cold_ms=first_build*1000,
    reuse_build_ms=median(repeats)*1000, asset_pack_ms=pack_seconds*1000, asset_repack_ms=repack*1000,
    first_fixture_s=first_wall, restart_fixture_s=repeat_wall, shape_edit_fixture_s=edit_wall,
    warm_viewport_tick_ms=median(warm_ticks)*1000, rebakes=len(calls), solver_compile="synthetic preparation-only"
)), flush=True)

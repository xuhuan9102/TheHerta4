"""Acceptance: real 354-point Blender operator, exact formal persistent DXBC.

Run in two separate background Blender processes. Does not compile on a miss.
"""
from importlib import import_module
from pathlib import Path
from runpy import run_path
from statistics import median
from time import perf_counter, sleep
from tempfile import TemporaryDirectory
import ctypes as ct
import hashlib
import json
import os
import sys

import numpy as np

env = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_raw_mesh.py")))
ctx, bpy, base, matrix, physics, view = (env[k] for k in ("ctx", "bpy", "base", "matrix", "physics", "view"))
root = ctx["ROOT"]
native = import_module(f"{root.name}.common.zzmi_bone_physics_preview_dx11")
packing = env["packing"]
export = import_module(f"{root.name}.common.zzmi_bone_matrix_playback")
phase = sys.argv[sys.argv.index("--")+1] if "--" in sys.argv else "fresh"
bpy.ops.wm.read_factory_settings(use_empty=True)
base.register()
matrix.register()
rig = ctx["make_rig"]("FormalDensePreview", ("0", "1"))
ctx["activate"](rig)
bpy.ops.object.mode_set(mode="EDIT")
rig.data.edit_bones["1"].head.x = .057
rig.data.edit_bones["1"].tail.x = .057
bpy.ops.object.mode_set(mode="OBJECT")
tree = bpy.data.node_groups.new("Formal Dense Preview", base.SSMTBlueprintTree.bl_idname)
node = tree.nodes.new(matrix.NODE_IDNAME)
node.armature = rig
node.physics_gravity = 0.
node.physics_force = 8.
scene = bpy.context.scene
for mode, radius, length in (("COLLIDER", .04, .13), ("DYNAMIC", .025, .05)):
    body = node.physics_bodies.add()
    body.slot = len(node.physics_bodies) - 1
    body.kind, body.radius, body.length, body.damping = mode, radius, length, 0.
view.sync_capsules(node, scene)
guide = node.physics_bodies[0].viewport_object
ctx["activate"](guide)
bpy.ops.object.mode_set(mode="EDIT")
for _ in range(2):
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.subdivide(number_cuts=1, smoothness=0.)
bpy.ops.object.mode_set(mode="OBJECT")
assert len(guide.data.vertices) == 354 and len(guide.data.edges) == 1056

def build():
    return physics.build_bone_physics(node, scene, node._rig_configuration(scene), 2,
                                      lambda _armature: False, node._physics_reserved_variables())

cfg = build()
piece, = cfg.capsules[0].compound.pieces
assert len(piece.vertices) == 354 and len(piece.edges) == 1056
assert cfg.has_compounds and not cfg.self_collision_pairs
assets = cfg.assets()
source = native._shader_source(assets)
template = (root / "Toolset" / packing.SHADER).read_bytes()
export_source = packing.solver_shader_source(template, assets)
assert source == export_source == b"#define SSMT_PHYSICS_COMPOUND 1\n" + template
assert native._FLAGS == 0 and native._audited_legacy_preview_source(source, assets) is None
fingerprint = native._compiler_digest()
key = native._cache_key(source, fingerprint)
disk_cache = native._cache_directory() / (key.hex() + ".dxbc")
if phase == "shape-only":
    print("FORMAL_DENSE_INPUT", json.dumps(dict(
        blender=bpy.app.version_string, vertices=len(piece.vertices), edges=len(piece.edges),
        compiler_sha256=fingerprint.hex(), cache_key=key.hex(),
        source_sha256=hashlib.sha256(source).hexdigest(), shared_export_source=True,
        cached=native._read_bytecode(disk_cache, key) is not None,
    )), flush=True)
    raise SystemExit(0)
assert native._read_bytecode(disk_cache, key) is not None, ("formal cache miss, did not start FXC", key.hex())
compile_calls, cache_reads = [], []
raw_read = native._read_bytecode

def forbid_compile(source):
    compile_calls.append(source)
    raise AssertionError("Formal cached preview tried to compile")

def tracked_read(path, requested):
    code = raw_read(path, requested)
    cache_reads.append((path, requested, code))
    return code

native._compile, native._read_bytecode = forbid_compile, tracked_read
def toggle():
    with bpy.context.temp_override(node=node):
        assert bpy.ops.ssmt4.bone_physics_viewport_preview() == {"FINISHED"}

def finish(max_seconds=20.):
    begin = perf_counter()
    while not view._session.tick():
        assert perf_counter()-begin < max_seconds, "formal first frame did not succeed"
        sleep(.005)
    return view._session.driver

try:
    begin = perf_counter()
    toggle()
    driver = finish()
    first = perf_counter()-begin
    exact_hit, = [code for path, recorded, code in cache_reads if path == disk_cache and recorded == key]
    assert exact_hit is not None and native._valid_dxbc(exact_hit)
    assert len(cache_reads) == 1 and not compile_calls
    motions, tick_ms = [], []
    for _ in range(32):
        sleep(.012)
        begin = perf_counter()
        assert view._session.tick()
        tick_ms.append((perf_counter()-begin)*1000.)
        position = view._session.clones[rig].pose.bones["1"].matrix.translation.x
        motions.append(float(position))
    assert np.isfinite(motions).all() and max(motions) > .0571, motions

    # Check the same formal bytes can be resolved by the export preparation
    # helper, without writing any game or mod files.
    formal_future = native.prepare_preview_shader(cfg, assets=assets)
    assert formal_future.result(timeout=10.) == exact_hit
    with TemporaryDirectory(prefix="ssmt-formal-export-fixture-") as folder:
        ini = f"[CustomShaderSSMTBonePhysics0]\ncs = res/{packing.SHADER}\n"
        rewritten, shader, binpath, code = export._compound_shader_assets(ini, source, Path(folder), cfg)
        assert "flags = optimization_level1" in rewritten
        assert binpath.name.endswith(".cs_5_0.0.bin") and code == exact_hit
        assert not shader.exists() and not binpath.exists()

    # Stop/start reuses device and exact DXBC, never pose state.
    before_device = driver.device.value
    inputs = list(driver.inputs)
    joint = driver.joint_input[0]
    begin = perf_counter()
    toggle()
    assert not view.is_running(node)
    toggle()
    replacement = finish()
    restart = perf_counter()-begin
    assert replacement is not driver and replacement.device.value == before_device
    assert list(replacement.inputs) == inputs and replacement.joint_input[0] == joint

    # An offset edit changes solver bytes where needed, not the compiled variant.
    begin = perf_counter()
    node.physics_bodies[0].offset[0] += .0078125
    edited = finish()
    edit = perf_counter()-begin
    assert edited is not replacement and edited.device.value == before_device
    assert list(edited.inputs)[2:] == inputs[2:] and edited.inputs[1] != inputs[1]
    edited_assets = build().assets()
    assert (edited.joint_input[0] == joint) == (edited_assets[-1][1] == assets[-1][1])
    assert native._shader_source(edited_assets) == source
    assert len(cache_reads) == 1 and not compile_calls
finally:
    view.stop_preview()

print("FORMAL_DENSE_PREVIEW_ACCEPTANCE", json.dumps(dict(
    phase=phase, pid=os.getpid(), blender=bpy.app.version_string, vertices=len(piece.vertices), edges=len(piece.edges),
    compiler_sha256=fingerprint.hex(), source_sha256=hashlib.sha256(source).hexdigest(), cache_key=key.hex(),
    dxbc_sha256=hashlib.sha256(exact_hit).hexdigest(), bytes=len(exact_hit), compile_calls=len(compile_calls),
    exact_disk_reads=len(cache_reads), byte_identical_export=True, first_frame_s=round(first,6),
    same_process_restart_s=round(restart,6), same_variant_offset_edit_s=round(edit,6),
    median_actual_viewport_tick_ms=round(median(tick_ms),6), dynamic_peak_x=round(max(motions),9)
)), flush=True)

'''Preview shader cache and stop/restart regression in an isolated Blender process.

blender --background --factory-startup --python-exit-code 1 --python this.py -- DIR seed
blender --background --factory-startup --python-exit-code 1 --python this.py -- DIR reuse

Add --full to both runs to exercise the production solver with a four-body
fixture capacity. The default tiny compute shader isolates cache/driver behavior.
'''

from pathlib import Path
from runpy import run_path
from threading import Event, Thread
from time import perf_counter, sleep
import hashlib
import importlib
import json
import sys

import numpy as np

ctx = run_path(str(Path(__file__).with_name("blender_regression_bone_matrix_numbering.py")))
bpy, base, matrix = ctx["bpy"], ctx["base"], ctx["matrix"]
view = matrix.physics_viewport
native = importlib.import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_physics_preview_dx11")
arguments = sys.argv[sys.argv.index("--") + 1:]
folder = Path(arguments[0])
phase = arguments[1]
assert phase in ("seed", "reuse")
full = "--full" in arguments
peer_test = "--peer-test" in arguments
assert not (full and peer_test)
native._cache_directory = lambda: folder
actual_source = native._shader_source
fixture = b"""
RWBuffer<float> Palette : register(u7);
Buffer<float4> Bodies : register(t97);
Buffer<float4> JointOptions : register(t108);
[numthreads(1, 1, 1)]
void main(uint3 thread : SV_DispatchThreadID)
{
    // State-independent fixture: verify every new configuration reaches the GPU.
    Palette[15] = Bodies[1].x;
    uint jointStride = (uint)JointOptions[0].z;
    Palette[16] = JointOptions[2u + jointStride].x;
}
"""
def shader_source(assets):
    source = actual_source(assets)
    prefix = b"#define SSMT_PHYSICS_BODIES 4\n#define SSMT_PHYSICS_LINKS 4\n"
    return prefix + source if full else fixture

native._shader_source = shader_source
compile_times, device_times = [], []
original_compile = native._compile
original_create_device = native._create_device

def compile_counted(source):
    assert phase == "seed", "a fresh Blender process recompiled despite a valid cache"
    start = perf_counter()
    try:
        if peer_test:
            (folder / "seed-holds-compile").touch()
            until = perf_counter() + 20.
            while not (folder / "peer-waits").exists():
                assert perf_counter() < until, "second process did not reach peer wait"
                sleep(.02)
        return original_compile(source)
    finally:
        compile_times.append(perf_counter() - start)

def device_counted():
    start = perf_counter()
    try:
        return original_create_device()
    finally:
        device_times.append(perf_counter() - start)

native._compile, native._create_device = compile_counted, device_counted
bpy.ops.wm.read_factory_settings(use_empty=True)
base.register()
matrix.register()
rig = ctx["make_rig"]("PreviewCacheRig", ("0", "1"))
ctx["activate"](rig)
bpy.ops.object.mode_set(mode="EDIT")
rig.data.edit_bones["1"].head.x = 0.015
rig.data.edit_bones["1"].tail.x = 0.015
bpy.ops.object.mode_set(mode="OBJECT")
tree = bpy.data.node_groups.new("Preview Cache Regression", base.SSMTBlueprintTree.bl_idname)
node = tree.nodes.new(matrix.NODE_IDNAME)
node.armature = rig
for index, mode in enumerate(("COLLIDER", "DYNAMIC")):
    item = node.physics_bodies.add()
    item.slot = index
    item.kind = mode
    item.radius = .05
    item.length = .20
    item.mass = .1
node.physics_gravity = 0.0

def toggle():
    with bpy.context.temp_override(node=node):
        assert bpy.ops.ssmt4.bone_physics_viewport_preview() == {"FINISHED"}

def active_tick():
    start = perf_counter()
    while not view._session.tick():
        assert perf_counter() - start < 280
        if peer_test and phase == "reuse" and "另一窗口" in view.preview_button_label(node):
            (folder / "peer-waits").touch()
        sleep(.005)

def device_id():
    assert view._session.driver is not None
    return view._session.driver.device.value

def solve_value():
    session = view._session
    driver = session.driver
    bind = np.repeat(np.eye(4, dtype="<f4")[None, :3], driver.capacity, axis=0)
    return tuple(float(n) for n in driver.step(bind, 0., 0, -1, 0., 0.).flatten())

try:
    start = perf_counter()
    toggle()
    active_tick()
    first = perf_counter() - start
    initial_device = device_id()
    initial_value = solve_value()

    start = perf_counter()
    toggle()
    assert not view.is_running(node)
    toggle()
    active_tick()
    repeat = perf_counter() - start
    assert device_id() == initial_device and solve_value() == initial_value

    start = perf_counter()
    node.physics_bodies[0].offset[0] += .03125
    active_tick()
    offset_edit = perf_counter() - start
    assert device_id() == initial_device
    updated_value = solve_value()
    if not full:
        assert abs(updated_value[15] - initial_value[15] - .03125) < 1e-6
    assert all(np.isfinite(updated_value))
    if not full:
        assert initial_value[16] == -1.0
        # The shader stays the same while the dynamic body's joint data changes.
        node.physics_bodies[1].twist_angle = .25
        node.physics_bodies[1].limit_twist = True
        active_tick()
        assert solve_value()[16] == .25
        node.physics_bodies[1].limit_twist = False
        active_tick()
        assert solve_value()[16] == -1.0

    # On unmodified frames the real preview stays attached. Output can vary
    # as physics progresses, but no new driver or Prepare phase is warranted.
    stable_driver = view._session.driver
    warm_ticks = []
    for _ in range(20):
        start = perf_counter()
        assert view._session.tick() and view._session.driver is stable_driver
        warm_ticks.append(perf_counter() - start)

    # Simulate another worker holding the immediate context during warm-up.
    acquired, release, released = Event(), Event(), Event()
    def occupy_context():
        with stable_driver._backend.lock:
            acquired.set()
            release.wait(2)
        released.set()
    blocker = Thread(target=occupy_context, daemon=True)
    blocker.start()
    assert acquired.wait(2)
    try:
        toggle()
        assert not released.is_set(), "stop waited on an unrelated warm-up"
    finally:
        release.set()
        blocker.join(2)
    end = perf_counter() + 2
    while stable_driver.context:
        assert perf_counter() < end, "deferred COM resources were not disposed"
        sleep(.005)
finally:
    view.stop_preview()

if peer_test:
    assert (folder / "peer-waits").exists()

stage = native._PreparationFuture("warmup")
stage.stage = ("warmup", perf_counter() - 91)
label, expired = native.preview_preparation_status(stage)
assert "预热" in label and expired
stage.stage = ("compiling", perf_counter() - 500)
label, expired = native.preview_preparation_status(stage)
assert "编译" in label and not expired

if not full:
    # Drive the real timer into the timeout with a fixture Future; do not
    # manufacture a native GPU hang or touch the user's Blender process.
    toggle()
    old_work, *settings = view._session.pending
    native.discard_preview_solver(old_work)
    stage.stage = ("warmup", perf_counter() - 91)
    view._session.pending = (stage, *settings)
    assert view._preview_timer() is None and not view.is_running(node)
    assert stage.cancelled() and "90 秒" in view.preview_error(node)
    toggle()
    active_tick()
    assert view.preview_error(node) is None
    toggle()

assert len(device_times) == 1
assert len(compile_times) == (1 if phase == "seed" else 0)
cache_entries = list(folder.glob("*.dxbc"))
assert len(cache_entries) == 1
key = bytes.fromhex(cache_entries[0].stem)
compiled = native._read_bytecode(cache_entries[0], key)
assert compiled is not None
if phase == "seed":
    # Rejected file data are never passed to D3D. Restore the original afterward.
    good = cache_entries[0].read_bytes()
    bad = folder / "not-a-cache-entry.bin"
    for payload in (good[:-1], good + b"x", good[:80] + bytes([good[80] ^ 1]) + good[81:]):
        bad.write_bytes(payload)
        assert native._read_bytecode(bad, key) is None
    bad.unlink()
    assert native._read_bytecode(cache_entries[0], b"x" * 32) is None
    digest = native._compiler_digest()
    assert digest is not None
    assert native._cache_key(b"source", digest) != native._cache_key(b"other", digest)
    assert native._cache_key(b"source", digest) != native._cache_key(b"source", b"y" * 32)

print("PREVIEW_BENCH", json.dumps(dict(
    phase=phase, full=full, first_s=first, repeat_s=repeat, offset_edit_s=offset_edit,
    compile_s=compile_times, device_s=device_times,
    settled_tick_ms=round(1000 * float(np.median(warm_ticks)), 3),
    dxbc_sha256=hashlib.sha256(compiled).hexdigest(),
)), flush=True)

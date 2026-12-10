"""Byte-for-byte 240-frame pose and State comparison with/without static SRV reuse.

Runs offline. --old-compound-self optionally checks the previous audited
compound/self variant only when its bytecode has already been locally cached.
"""
from importlib import import_module
from pathlib import Path
from runpy import run_path
from statistics import median
from time import perf_counter
import ctypes as ct
import json
import sys

import numpy as np

env = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_raw_mesh.py")))
root = env["ctx"]["ROOT"]
d = import_module(f"{root.name}.common.zzmi_bone_physics_preview_dx11")
p = env["packing"]
geo = env["raw"]
old = "--old-compound-self" in sys.argv
shape = geo.build_compound((env["closed_surface_fixture"](24),)) if old else None
actors = tuple(
    p.Capsule(i, -1 if i != 3 else 1, 1 if i == 0 else 2,
              (.04 * i if i else 0., .2, 0.), (0., 1., 0.), (.04 * i, .18, 0.),
              shape.radius if i == 0 and shape is not None else .044,
              0. if i == 0 and shape is not None else .04, .2, .15, .5, .3, 1.0,
              compound=shape if i == 0 else None)
    for i in range(4)
)
config = p.BonePhysics(
    actors, tuple(range(len(actors))), "$p", "$d", "", "", "",
    True, False, .21, 3.,
    self_collision_slots=(1, 2, 3) if old else (), soft_links=(p.SoftLink(1, 2, 12., .2),)
)
assets = config.assets()
source = d._shader_source(assets)
start = perf_counter()
if old:
    legacy = d._audited_legacy_preview_source(source, assets)
    assert legacy is not None
    key = d._cache_key(legacy, d._compiler_digest())
    bytecode = d._read_bytecode(d._cache_directory() / (key.hex() + ".dxbc"), key)
    assert bytecode is not None, "known previous cache is required, never compile on this option"
else:
    # Current shared shader/template with a small capacity; no source arithmetic
    # or compile flags are changed. Dedicated private process, no add-on cache use.
    source = b"#define SSMT_PHYSICS_BODIES 4\n#define SSMT_PHYSICS_LINKS 4\n" + source
    bytecode = d._compile(source)
compile_seconds = perf_counter() - start
backend = d._preview_backend()
before = d.PreviewSolver(config, bytecode=bytecode, assets=assets)
primed = d.PreviewSolver(config, bytecode=bytecode, assets=assets, backend=backend)
after = d.PreviewSolver(config, bytecode=bytecode, assets=assets, backend=backend)
assert list(primed.inputs) == list(after.inputs)
assert primed.joint_input[0] == after.joint_input[0]
assert after.state.value != primed.state.value
primed.close()
state_size = config.state_rows * 16
stages = [drv._buffer(None, size=state_size, usage=3, access=0x20000) for drv in (before, after)]

def state(drv, staging):
    P, U = d.P, d.U
    d._call(drv.context, 47, None, (P, P), staging, drv.state)
    mapped = d.Mapping()
    d._check(d._call(drv.context, 14, d.HR, (P, U, U, U, P), staging, 0, 1, 0, ct.byref(mapped)))
    try:
        return ct.string_at(mapped.pointer, state_size)
    finally:
        d._call(drv.context, 15, None, (P, U), staging, 0)

base = np.repeat(np.eye(4, dtype="<f4")[None, :3], len(actors), axis=0)
pose_ms = []
motions = []
try:
    for frame in range(240):
        simtime = frame / 60. + (.21 if frame >= 160 else 0.)
        token = frame - 1 if 119 <= frame < 125 else frame
        paused = 119 <= frame < 125
        reset = 1 if frame >= 90 else 0
        matrix = base.copy()
        matrix[0,0,3] = .015 * np.sin(frame * .13)
        matrix[0,2,3] = .008 * np.cos(frame * .07)
        matrix[1:,1,3] = .005 * np.sin(frame * .11)
        both = []
        for drv in before, after:
            drv.controls[47,2] = -1. if paused else 0.
            start = perf_counter()
            both.append(drv.step(matrix, simtime, token, reset, .21, 3.))
            if drv is after and frame > 16:
                pose_ms.append((perf_counter() - start) * 1000.)
        assert both[0].tobytes() == both[1].tobytes(), ("palette", frame)
        assert state(before, stages[0]) == state(after, stages[1]), ("simulation state", frame)
        motions.append(float(both[0][1,0,3]))
finally:
    before.close()
    after.close()

assert np.isfinite(motions).all() and max(motions)-min(motions) > .0001
print("EXACT_SRV_PARITY", json.dumps(dict(
    kernel="previous audited flags0 compound+self" if old else "current source flags0 native solver",
    compile_or_lookup_s=compile_seconds, frames=240, state_and_pose_bytes=True,
    median_shared_step_ms=median(pose_ms), dynamic_motion=max(motions)-min(motions)
)), flush=True)

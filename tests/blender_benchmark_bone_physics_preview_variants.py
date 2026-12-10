'''Offline FXC/WARP timings and deterministic palette contact fixture.

Run in Blender background. Extra args: body count, flag bits (0/4/16384),
output .npz, optional --compound, --self, --reuse-existing-cache.
'''
from itertools import product
from pathlib import Path
from runpy import run_path
from statistics import median
from time import perf_counter
import hashlib
import importlib
import json
import sys

import numpy as np

ctx = run_path(str(Path(__file__).with_name("blender_regression_bone_matrix_numbering.py")))
package = ctx['ROOT'].name
native = importlib.import_module(f"{package}.common.zzmi_bone_physics_preview_dx11")
physics = importlib.import_module(f"{package}.common.zzmi_bone_physics")
geom = importlib.import_module(f"{package}.common.zzmi_bone_compound")
proxy = importlib.import_module(f"{package}.blueprint.bone_physics_compound_source")
args = sys.argv[sys.argv.index("--") + 1:]
body_count, compiler_flags = map(int, args[:2])
out = Path(args[2])
want_compound, want_self = "--compound" in args, "--self" in args
assert 4 <= body_count <= 64 and body_count % 2 == 0
native._FLAGS = compiler_flags

def actor(slot):
    external = slot % 2 == 0
    pair = slot // 2
    # External and dynamic intersect in each pair; most unrelated pairs
    # should be rejected by the coarse bounds, with some nearby dynamic pairs.
    x = (pair % 8) * .15 + (.065 if not external else 0.)
    y = .5 + (pair // 8) * .35
    z = 0.02 * (pair % 2)
    center = (x, y, z)
    radius, axis = .061, (0., 1., 0.)
    compound = None
    if want_compound and pair % 4 == 0:
        hull = proxy._hull(tuple(
            tuple(c + sign * extent for c, sign, extent in zip(center, signs, (.049, .072, .041)))
            for signs in product((-1, 1), repeat=3)
        ))
        compound = geom.build_compound((hull,))
        center, radius = compound.center, compound.radius
    return physics.Capsule(slot, -1, 1 if external else 2, center, axis, center,
                           radius, .041, 0.2 if external else .15 + slot * .005, .02, .5, .3, 1.,
                           compound=compound, allow_deep_overlap=False)

config = physics.BonePhysics(
    tuple(actor(i) for i in range(body_count)),
    tuple(-1 if i % 2 == 0 else i for i in range(body_count)), "$p", "$d", "", "", "",
    True, False, .51, 2.7, self_collision_slots=tuple(range(1, min(32, body_count), 2)) if want_self else (),
)
assets = tuple(config.assets())
source = native._shader_source(assets)
print("PREVIEW_VARIANT", json.dumps(dict(bodies=body_count, flags=compiler_flags,
      compound=want_compound, collision_pairs=len(config.self_collision_pairs),
      source_sha256=hashlib.sha256(source).hexdigest())), flush=True)
compile_s = None
if "--reuse-existing-cache" in args:
    assert compiler_flags == 0
    key = native._cache_key(source, native._compiler_digest())
    code = native._read_bytecode(native._cache_directory() / (key.hex() + ".dxbc"), key)
    if code is None:
        raise SystemExit("No matching pre-existing cache")
    print("CACHE_HIT", len(code), flush=True)
else:
    begin = perf_counter()
    code = native._compile(source)
    compile_s = perf_counter() - begin
    print("FXC_DONE", compile_s, len(code), flush=True)

begin = perf_counter()
solver = native.PreviewSolver(config, bytecode=code, assets=assets)
setup_s = perf_counter() - begin
print("WARP_RESOURCES_DONE", setup_s, flush=True)
poses, time_ms = [], []
try:
    base = np.repeat(np.eye(4, dtype="<f4")[None,:3], body_count, axis=0)
    begin = perf_counter()
    solver.step(base, 0., 0, -1, .51, 2.7)
    solver.step(base, 1. / 30., 1, -1, .51, 2.7)
    warm_s = perf_counter() - begin
    print("WARP_WARMUP_DONE", warm_s, flush=True)
    for frame in range(72):
        mats = base.copy()
        mats[::2,0,3] = np.sin(frame * .12) * .019
        mats[::4,2,3] = np.cos(frame * .40) * .007
        begin = perf_counter()
        pose = solver.step(mats, frame / 60., frame, 0, .51, 2.7)
        time_ms.append((perf_counter() - begin) * 1000.)
        poses.append(pose.copy())
finally:
    solver.close()
metrics = dict(
    compile_s=compile_s, setup_s=setup_s, warm_s=warm_s, byte_size=len(code),
    steady_p50_ms=median(time_ms[12:]), steady_p95_ms=float(np.percentile(time_ms[12:], 95)),
    max_motion=float(np.max(np.abs(np.array(poses[-1]) - np.array(poses[0])))),
)
assert np.isfinite(poses).all() and metrics["max_motion"] > 1e-4
np.savez(out, poses=np.array(poses), time_ms=time_ms)
print("PREVIEW_VARIANT_BENCH", json.dumps(metrics), flush=True)

"""The compound variant must still simulate the bodies that carry a primitive shape.

One hull body enables the compound macro for the whole dispatch, so every other
body reaches the compound validation with an empty mesh record. Treating that as
invalid aborted `main` before the first step and left the preview visibly inert.
"""
from importlib import import_module
from pathlib import Path
from runpy import run_path
from time import perf_counter

import numpy as np

env = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_raw_mesh.py")))
root = env["ctx"]["ROOT"]
d = import_module(f"{root.name}.common.zzmi_bone_physics_preview_dx11")
p = env["packing"]
geo = env["raw"]
shape = geo.build_compound((env["closed_surface_fixture"](24),))

actors = tuple(
    p.Capsule(i, -1 if i != 3 else 1, 1 if i == 0 else 2,
              (.04 * i if i else 0., .2, 0.), (0., 1., 0.), (.04 * i, .18, 0.),
              shape.radius if i == 0 else .044,
              0. if i == 0 else .04, .2, .15, .5, .3, 1.0,
              compound=shape if i == 0 else None)
    for i in range(4)
)
config = p.BonePhysics(
    actors, tuple(range(len(actors))), "$p", "$d", "", "", "",
    True, False, .21, 3., soft_links=(p.SoftLink(1, 2, 12., .2),),
)
assets = config.assets()
started = perf_counter()
source = b"#define SSMT_PHYSICS_BODIES 4\n#define SSMT_PHYSICS_LINKS 4\n" + d._shader_source(assets)
bytecode = d._compile(source)
compile_seconds = perf_counter() - started
assert b"#define SSMT_PHYSICS_COMPOUND 1" in source, "the hull body must enable the compound variant"

driver = d.PreviewSolver(config, bytecode=bytecode, assets=assets)
base = np.repeat(np.eye(4, dtype="<f4")[None, :3], len(actors), axis=0)
motions = []
try:
    for frame in range(120):
        matrix = base.copy()
        matrix[0, 0, 3] = .015 * np.sin(frame * .13)
        matrix[0, 2, 3] = .008 * np.cos(frame * .07)
        matrix[1:, 1, 3] = .005 * np.sin(frame * .11)
        motions.append(float(driver.step(matrix, frame / 60., frame, 0, .21, 3.)[1, 0, 3]))
finally:
    driver.close()

travel = max(motions) - min(motions)
assert np.isfinite(motions).all()
assert travel > .0001, f"primitive bodies stopped simulating beside a hull body (travel {travel:.6f})"
print(f"PASS: mixed hull and capsule bodies keep simulating (travel {travel:.4f}, "
      f"compile {compile_seconds:.1f}s)", flush=True)

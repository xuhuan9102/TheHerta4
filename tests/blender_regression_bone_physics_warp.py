"""Compile and run the production compound contact functions on DX11 WARP.

Run with Blender in --background --factory-startup --python-exit-code 1.
This fixture drives contact only, not the complete palette/constraint solver.
"""

from pathlib import Path
from runpy import run_path
import sys
from dataclasses import replace
from functools import lru_cache
from time import monotonic
import ctypes as ct
import importlib
ROOT = Path(__file__).resolve().parents[1]
ctx = run_path(str(Path(__file__).with_name("blender_regression_bone_matrix_numbering.py")))
render=importlib.import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_physics_preview_dx11")
@lru_cache(maxsize=2)
def compile_fast(source):
    P, U, HR = render.P, render.U, render.HR
    compiler = ct.WinDLL("d3dcompiler_47").D3DCompile
    compiler.argtypes = [P, ct.c_size_t, ct.c_char_p, P, P, ct.c_char_p, ct.c_char_p, U, U, ct.POINTER(P), ct.POINTER(P)]
    compiler.restype = HR
    output, errors = P(), P()
    try:
        print("COMPILING", len(source), flush=True)
        start=monotonic()
        result=compiler(source,len(source),render.SHADER.encode(),None,None,b"main",b"cs_5_0",4,0,ct.byref(output),ct.byref(errors))
        if result < 0 and errors:
            raise RuntimeError(render._blob(errors).decode(errors="replace").rstrip("\0"))
        render._check(result)
        code=render._blob(output)
        print("COMPILED",len(code),monotonic()-start,flush=True)
        return code
    finally:
        render._release(output);render._release(errors)


import itertools
import numpy as np
Physics = importlib.import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_physics")
source = importlib.import_module(f"{ctx['ROOT'].name}.blueprint.bone_physics_compound_source")
geom = importlib.import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_compound")
template = (ROOT / "Toolset" / "zzmi_bone_physics.hlsl").read_text(encoding="utf-8")
prefix = template[:template.index("float3 joint_response(Body child")]
probe = """\n
[numthreads(1,1,1)]
void main(uint3 id: SV_DispatchThreadID)
{
    Body a = (Body)0, b = (Body)0;
    a.position = Capsules[1].xyz; b.position = Capsules[6].xyz;
    a.radius = Capsules[1].w; b.radius = Capsules[6].w;
    a.halfSegment = Capsules[2].w; b.halfSegment = Capsules[7].w;
    a.rotation = float4(0,0,0,1); b.rotation = float4(0,0,0,1);
    a.localAxis = normalize(Capsules[2].xyz); b.localAxis = normalize(Capsules[7].xyz);
    a.mode = (uint)Capsules[0].z; b.mode = (uint)Capsules[5].z;
    a.inverseMass = a.mode == 2 ? 1.0 : 0.0; b.inverseMass = b.mode == 2 ? 1.0 : 0.0;
    a.inverseInertia = 1.0; b.inverseInertia = 1.0;
    a.groupLayers = 1u; b.groupLayers = 1u;
    a.collisionLayers = 0xFFFFu; b.collisionLayers = 0xFFFFu;
    uint opts;
    JointOptions.GetDimensions(opts);
    uint table = opts > 0u ? (uint)JointOptions[0].w : 0u;
    if (table > 0u)
    {
        a.meshFirst = (uint)JointOptions[table].x; a.meshCount = (uint)JointOptions[table].y;
        b.meshFirst = (uint)JointOptions[table+3u].x; b.meshCount = (uint)JointOptions[table+3u].y;
    }
    a.meshScale = 1.0; b.meshScale = 1.0;
    float depth = apply_contact(a,b,8.0,1.0/60.0,false);
    Palette[0]=depth;
    Palette[1]=a.velocity.x; Palette[2]=a.velocity.y; Palette[3]=a.velocity.z;
    Palette[4]=b.velocity.x; Palette[5]=b.velocity.y; Palette[6]=b.velocity.z;
    Palette[7]=b.angular.x; Palette[8]=b.angular.y; Palette[9]=b.angular.z;
}
"""
bytecode=compile_fast(("#define SSMT_PHYSICS_COMPOUND 1\n#define SSMT_PHYSICS_BODIES 4\n" + prefix + probe).encode())
def box(center,extents):
    return source._hull(tuple([c + f*s for c,f,s in zip(center,extents,signs)] for signs in itertools.product((-1,1),repeat=3)))
shape=geom.build_compound((box((0.,.5,0.),(.06,.07,.05)),))
def actor(slot, mode, position, radius, compound=None):
    return Physics.Capsule(slot,-1,mode,position,(0.,1.,0.),position,radius,0.,1.,0.,0.,0.,1.,compound=compound,allow_deep_overlap=False)
def hit(name, configuration, expected):
    solver=render.PreviewSolver(configuration,bytecode=bytecode)
    try:
        palette=np.repeat(np.eye(4,dtype="<f4")[None,:3],2,axis=0)
        result=solver.step(palette,0.,0,0,0.,8.).flatten()
        print(name, result[:7],flush=True)
        assert np.isfinite(result).all()
        assert expected(result)
    finally:
        solver.close()
for mode in (1,2):
    for x in (-.145,-.075):
        a=actor(0,mode,shape.center,shape.radius,shape)
        b=actor(1,3-mode,(x,.5,0.),.025)
        k=Physics.BonePhysics((a,b),(-1,1),"$p","$d","","","",True,False,0.,8.)
        hit((mode,x),k,lambda result: result[0] == 0 if x==-.145 else result[0]>0 and (result[4]<0 if mode==1 else result[1]>0))
part=geom.build_compound((box((-.08,.5,0.),(.024,.025,.02)),))
a=actor(0,1,shape.center,shape.radius,shape)
b=actor(1,2,part.center,part.radius,part)
k=Physics.BonePhysics((a,b),(-1,1),"$p","$d","","","",True,False,0.,8.)
hit("hull-v-hull",k,lambda result: result[0]>0 and result[4]<0)

# With unit inverse mass and inertia, angular Z / linear X measures the
# torque arm. A near-parallel capsule should load the face near its center.
for tilt in (-.001, .001):
    tilted = replace(actor(1, 2, (.081, .5, 0.), .025), axis=(tilt, 1., 0.), half_segment=.035)
    config = replace(k, capsules=(a, tilted))
    hit(("near-parallel hull contact", tilt), config,
        lambda result: result[4] > 0. and 0. < result[9] * np.sign(tilt) < .001 * result[4])

if "--cache-io" in sys.argv:
    # Follows ProjectBunny's exact on-disk cache convention. Uses the fixture's
    # real CS bytecode to test the container/write gate, not to export a mod.
    import os
    from concurrent.futures import Future, TimeoutError as FutureTimeout
    from tempfile import TemporaryDirectory

    exporter = importlib.import_module(f"{ctx['ROOT'].name}.common.zzmi_bone_matrix_playback")
    original_prepare = render.prepare_preview_shader
    original_wait = exporter._SHADER_WAIT_S
    prepared = Future()
    attempts = []
    render.prepare_preview_shader = lambda settings: (attempts.append(settings), prepared)[1]
    text = f"[CustomShaderSSMTBonePhysics7]\ncs = res/{Physics.SHADER}\n"
    with TemporaryDirectory(prefix="herta_compound_cache_", dir=ROOT / "tests") as directory:
        try:
            # An unfinished test Future never completes. Exercise the export
            # timeout immediately, then verify a completed Future can publish.
            exporter._SHADER_WAIT_S = 0
            path = Path(directory)
            try:
                exporter._compound_shader_assets(text, prefix.encode(), path, k)
            except ValueError as exc:
                assert isinstance(exc.__cause__, FutureTimeout) and not any(path.iterdir())
            else:
                raise AssertionError("unready shader must not publish game assets")
            assert attempts == [k]
            prepared.set_result(bytecode)
            ini, shader, cache, binary = exporter._compound_shader_assets(text, prefix.encode(), path, k)
            assert "flags = optimization_level1\n" in ini and shader.name in ini
            assert cache.name == f"{shader.stem}.cs_5_0.0.bin"
            assert binary == bytecode and exporter._compute_bytecode(binary)
            shader.write_bytes(prefix.encode())
            exporter._sync_compound_cache(shader, cache, binary)
            assert cache.stat().st_mtime_ns == shader.stat().st_mtime_ns
            _, _, _, binary = exporter._compound_shader_assets(text, prefix.encode(), path, k)
            assert binary is None and attempts == [k, k], "a matching warm cache must avoid recompiling"
            stamp = cache.stat().st_mtime_ns + 2_000_000_000
            os.utime(cache, ns=(stamp, stamp))
            prepared = Future()
            try:
                exporter._compound_shader_assets(text, prefix.encode(), path, k)
            except ValueError as exc:
                assert isinstance(exc.__cause__, FutureTimeout)
            else:
                raise AssertionError("a timestamp-mismatched cache must not publish")
        finally:
            exporter._SHADER_WAIT_S = original_wait
            render.prepare_preview_shader = original_prepare
    print("PASS: cold export denied, DXBC validates, cache uses exact Windows timestamp, stale copy rejected")

self_probe = """
[numthreads(1,1,1)]
void main(uint3 id: SV_DispatchThreadID)
{
    Body actor[4];
    uint opts;
    JointOptions.GetDimensions(opts);
    uint table = opts > 0u ? (uint)JointOptions[0].w : 0u;
    [loop] for (uint i = 0u; i < 4u; ++i)
    {
        Body body = (Body)0;
        float4 spec = Capsules[i * 5u];
        body.mode = (uint)spec.z; body.position = Capsules[i * 5u + 1u].xyz;
        body.radius = Capsules[i * 5u + 1u].w;
        body.halfSegment = Capsules[i * 5u + 2u].w;
        body.rotation = float4(0,0,0,1); body.localAxis = float3(0,1,0);
        body.inverseMass = body.mode == 2u ? rcp(spec.w) : 0.0;
        body.inverseInertia = body.inverseMass;
        body.meshScale = 1.0;
        body.groupLayers = 1u; body.collisionLayers = 0xFFFFu;
        if (table > 0u)
        {
            float4 geometry = JointOptions[table + 3u * i];
            body.meshFirst = (uint)geometry.x; body.meshCount = (uint)geometry.y;
        }
        actor[i] = body;
    }
    // The production shader runs the existing external branch before the extra self list.
    Body c = actor[2], d = actor[3];
    float external = apply_contact(c, d, 8.0, 1.0/60.0, false);
    actor[2] = c;
    if (opts > 1u)
    {
        float4 descriptor = JointOptions[opts - 1u];
        if (descriptor.x == 27161.0 && descriptor.w == 37161.0)
        {
            [loop] for (uint i = 0u; i < (uint)descriptor.z; ++i)
            {
                uint a, b;
                float4 pair = JointOptions[(uint)descriptor.y + i];
                if (!read_self_pair(pair, 4u, a, b))
                    continue;
                Body first = actor[a], second = actor[b];
                if (self_can_contact(first, second))
                {
                    apply_contact(first, second, 8.0, 1.0/60.0, pair.z != 1.0);
                    actor[a] = first;
                    actor[b] = second;
                }
            }
        }
    }
    Palette[0] = actor[0].velocity.x; Palette[1] = actor[1].velocity.x;
    Palette[2] = actor[2].velocity.x; Palette[3] = external;
}
"""
self_bytecode = compile_fast(("#define SSMT_PHYSICS_COMPOUND 1\n#define SSMT_PHYSICS_SELF_COLLISION 1\n"
                              "#define SSMT_PHYSICS_BODIES 4\n" + prefix + self_probe).encode())
def run_pair(first, second, picks):
    outside = actor(2, 2, (1.085, .5, 0.), .05)
    wall = actor(3, 1, (1., .5, 0.), .05)
    session = render.PreviewSolver(
        Physics.BonePhysics((first, second, outside, wall), (-1, 1, 2, -1), "$p", "$d", "", "", "",
                           True, False, 0., 8., self_collision_slots=picks),
        bytecode=self_bytecode,
    )
    try:
        palette = np.repeat(np.eye(4, dtype="<f4")[None,:3], 4, axis=0)
        return session.step(palette, 0., 0, 0, 0., 8.).flatten()[:4]
    finally:
        session.close()

first = actor(0, 2, (0., .5, 0.), .05)
second = replace(actor(1, 2, (.085, .5, 0.), .05), mass=4.)
no_pair = run_pair(first, second, ())
one = run_pair(first, second, (0,))
wall_not_in_list = run_pair(first, second, (0, 3))
both = run_pair(first, second, (0, 1))
assert np.array_equal(no_pair, one) and np.array_equal(one, wall_not_in_list)
assert both[0] < -1e-5 and both[1] > 1e-5 and np.isclose(-both[0] / both[1], 4.0)
assert np.array_equal(no_pair[2:], both[2:]) and both[2] > 0.0
deep = replace(second, center=(.06, .5, 0.))
allow_first = replace(first, allow_self_deep_overlap=True)
allow_second = replace(deep, allow_self_deep_overlap=True)
for a, b in ((first, deep), (allow_first, deep), (first, allow_second)):
    held = run_pair(a, b, (0, 1))
    assert held[0] < 0. and held[1] > 0.
    np.testing.assert_array_equal(held[2:], both[2:])
np.testing.assert_array_equal(run_pair(allow_first, allow_second, (0, 1)), no_pair)
print("PASS: rigid-only self pairs, symmetry/mass, listed vs unlisted, unchanged external field")


# Physical contact regression for diagonal affine scale (X=2, Y=1, Z=.5)
# versus the old max(abs(X), abs(Z)) capsule reduction.
scaled_vertices, scaled_faces = source.capsule_seed(.05, .10)
anisotropic = geom.build_compound((
    (np.asarray(scaled_vertices) * np.array((-2., 1., .5)), scaled_faces),
))
old_max_capsule = actor(0, 1, (0., 0., 0.), .10)
scaled_capsule = actor(0, 1, anisotropic.center, anisotropic.radius, anisotropic)

def contact_config(collider, position):
    probe_body = actor(1, 2, position, .020)
    return Physics.BonePhysics((collider, probe_body), (-1, 1), "$p", "$d", "", "", "",
                               True, False, 0., 8.)

hit("old max alone would collide along Z", contact_config(old_max_capsule, (0., 0., .08)),
    lambda result: result[0] > .01 and result[6] > 0)
hit("squeezed Z truly clears", contact_config(scaled_capsule, (0., 0., .08)),
    lambda result: np.array_equal(result[:7], np.zeros(7)))
hit("wide X still contacts", contact_config(scaled_capsule, (.108, 0., 0.)),
    lambda result: result[0] > .01 and result[4] > 0)

with_squeezed_rigid = actor(0, 2, anisotropic.center, anisotropic.radius, anisotropic)

def rigid_config(position):
    static_test = actor(1, 1, position, .02)
    return Physics.BonePhysics((with_squeezed_rigid, static_test), (0, -1), "$p", "$d", "", "", "",
                               True, False, 0., 8.)

hit("squeezed dynamic rigid clears along Z", rigid_config((0., 0., .08)),
    lambda result: np.array_equal(result[:7], np.zeros(7)))
hit("wide dynamic rigid physically repels along X", rigid_config((.115, 0., 0.)),
    lambda result: result[0] > .01 and result[1] < 0)


if "--dense-bench" in sys.argv:
    from math import cos, sin, tau
    from statistics import median
    from time import perf_counter, sleep

    # Above 64 actors the exporter selects 128 slots. Both layouts must stay
    # within cs_5_0's 32 KiB groupshared limit, including box and joint data.
    for spring in (False, True):
        defines = "#define SSMT_PHYSICS_BODIES 128\n#define SSMT_PHYSICS_LINKS 128\n"
        if spring:
            defines += "#define SSMT_PHYSICS_SPRING 1\n"
        assert compile_fast((defines + template).encode())
    print("PASS: 128-actor rigid and spring solver variants compile")

    dense_probe = """
    [numthreads(32,1,1)]
    void main(uint3 id: SV_DispatchThreadID)
    {
        uint rows;
        JointOptions.GetDimensions(rows);
        uint table = (uint)JointOptions[0].w;
        uint piece = (uint)JointOptions[table].x;
        if (!valid_compound(piece, 1u, table + 3u, rows))
        {
            Palette[id.x] = -1000.0;
            return;
        }
        Body body = (Body)0;
        body.meshScale = 1.0;
        body.rotation = float4(0,0,0,1);
        float3 dir = normalize(float3(cos(id.x * .67), .19 + .023 * id.x, sin(id.x * .67)));
        Palette[id.x] = dot(piece_support(body, piece, dir), dir);
    }
    """
    support_program = compile_fast(("#define SSMT_PHYSICS_COMPOUND 1\n#define SSMT_PHYSICS_BODIES 4\n"
                                    + prefix + dense_probe).encode())

    def exact_prism(pts):
        n = pts // 2
        shape_points = tuple(
            (.07 * cos(i * tau / n), side * .05, .04 * sin(i * tau / n))
            for side in (-1, 1) for i in range(n)
        )
        faces = [(0, i, i+1) for i in range(1, n-1)] + [(n, n+i, n+i+1) for i in range(1, n-1)]
        for i in range(n):
            k = (i+1) % n
            faces.extend(((i, k, n+k), (i, n+k, n+i)))
        edges = tuple(sorted({tuple(sorted((a, b))) for i,j,k in faces for a,b in ((i,j),(j,k),(k,i))}))
        return geom.build_compound((geom.validate_convex_piece(shape_points, faces, edges),))

    class DisjointData(ct.Structure):
        _fields_ = [("freq", ct.c_uint64), ("disjoint", ct.c_int)]

    def dense_timing(driver):
        P, U = render.P, render.U
        c = driver.context
        desc = (U * 2)(3, 0)
        disjoint = driver._create(24, (P,), ct.byref(desc))
        desc[0] = 2
        first = driver._create(24, (P,), ct.byref(desc))
        last = driver._create(24, (P,), ct.byref(desc))
        render._call(c, 27, None, (P,), disjoint)
        render._call(c, 28, None, (P,), first)
        render._call(c, 68, None, (U, U, P, P), 6, 2, driver.uavs, None)
        for i in range(512):
            render._call(c, 41, None, (U, U, U), 1, 1, 1)
        render._call(c, 28, None, (P,), last)
        render._call(c, 28, None, (P,), disjoint)
        render._call(c, 68, None, (U, U, P, P), 6, 2, (P * 2)(), None)
        data, begin, end = DisjointData(), ct.c_uint64(), ct.c_uint64()
        for query, result in ((disjoint, data), (first, begin), (last, end)):
            deadline = perf_counter() + 10.
            while True:
                rc = render._call(c, 29, render.HR, (P, P, U, U), query, ct.byref(result), ct.sizeof(result), 0)
                render._check(rc)
                if rc == 0:
                    break
                if perf_counter() >= deadline:
                    raise RuntimeError("D3D11 WARP timestamp query timed out")
                sleep(.001)
        if data.disjoint or not data.freq:
            return None
        return 1e6 * (end.value - begin.value) / data.freq / 512.

    for n in (24, 100, 512):
        exact = exact_prism(n)
        assert len(exact.pieces[0].vertices) == n
        shape_body = actor(0, 1, (0., 0., 0.), exact.radius, exact)
        settings = Physics.BonePhysics((shape_body,), (-1,) * 32, "$p", "$d", "", "", "",
                                       True, False, 0., 8.)
        with_solver = render.PreviewSolver(settings, bytecode=support_program)
        try:
            inputs = np.repeat(np.eye(4, dtype="<f4")[None, :3], 32, axis=0)
            clock = perf_counter()
            result = with_solver.step(inputs, 0., 0, 0, 0., 1.).reshape(-1)[:32]
            first_ms = 1000 * (perf_counter() - clock)
            angles = .67 * np.arange(32)
            dirs = np.stack((np.cos(angles), .19 + .023*np.arange(32), np.sin(angles)), axis=1)
            dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
            expected = (np.asarray(exact.pieces[0].vertices) @ dirs.T).max(axis=0)
            assert np.allclose(result, expected, atol=5e-7), (n, result, expected)
            values = [timing for _ in range(3) if (timing := dense_timing(with_solver)) is not None]
            report = round(median(values), 3) if values else "timestamp unavailable"
            print("DENSE_SUPPORT", n, "first dispatch/readback ms", round(first_ms, 3),
                  "32-query WARP timestamp µs", report, flush=True)
        finally:
            with_solver.close()

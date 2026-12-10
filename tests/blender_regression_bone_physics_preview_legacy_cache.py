'''Guard the compatibility alias without compiling the minutes-long solver.'''
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from runpy import run_path
from struct import pack_into
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
raw_mesh = run_path(str(Path(__file__).with_name("blender_regression_bone_physics_raw_mesh.py")))
geo, config_type = raw_mesh["raw"], raw_mesh["packing"]
native = import_module(f"{ROOT.name}.common.zzmi_bone_physics_preview_dx11")
assert native._FLAGS == 0

def settings(n):
    compound = geo.build_compound((raw_mesh["closed_surface_fixture"](n),))
    piece, = compound.pieces
    assert len(piece.vertices) == n and len(piece.edges) == 3 * n - 6
    body = config_type.Capsule(0, -1, 1, compound.center, (0., 1., 0.), compound.center,
                               compound.radius, 0.0, 1., 0., 0., 0., 1., compound=compound)
    return config_type.BonePhysics((body,), (-1,), "$p", "$d", "", "", "", True, False, 0., 8.)

low, high = settings(24), settings(25)
safe, dense = low.assets(), high.assets()
assert native._legacy_compound_limits_sufficient(safe)
assert not native._legacy_compound_limits_sufficient(dense)
assert not native._legacy_compound_limits_sufficient(settings(354).assets())

# Edge budget is independent, including malformed packed offsets.
name, joint = safe[-1]
broken = bytearray(joint)
table = int(native.struct.unpack_from("<4f", joint, 0)[3])
part = int(native.struct.unpack_from("<4f", joint, table * 16)[0])
vertices, following, edges, edge_start = native.struct.unpack_from("<4f", joint, (part + 1) * 16)
assert vertices == 24 and edges == 66
broken.extend(bytes(16))
pack_into("<4f", broken, (part + 1) * 16, vertices, following + 1., edges + 1., edge_start)
assert not native._legacy_compound_limits_sufficient((*safe[:-1], (name, bytes(broken))))
broken = bytearray(joint)
pack_into("<4f", broken, (part + 1) * 16, vertices, following, edges, edge_start + 1.)
assert not native._legacy_compound_limits_sufficient((*safe[:-1], (name, bytes(broken))))

# Fewer/more points alone don't change the formal compile key.
current = native._shader_source(safe)
assert current == native._shader_source(dense)
size, known_source, known_old = native._RAW_SOLVER_LINEAGE
former = native._audited_legacy_preview_source(current, safe)
assert native._audited_legacy_preview_source(current, dense) is None
assert native._audited_legacy_preview_source(current[:-1] + b" ", safe) is None
native._FLAGS = 4
try:
    assert native._audited_legacy_preview_source(current, safe) is None
finally:
    native._FLAGS = 0
if sha256(current[-size:]).hexdigest() != known_source:
    assert former is None
    print("PASS: new source lineage cannot use an unaudited alias")
else:
    prefix_size = len(current) - size
    assert former is not None and sha256(former[prefix_size:]).hexdigest() == known_old
    assert former[:prefix_size] == current[:prefix_size]

    # Valid compiled marker bytecode tests scheduler/keys, not solver physics.
    marker = native._compile(b"[numthreads(1,1,1)] void main(){}")
    compiler = native._compiler_digest()
    assert compiler
    old_key, current_key = native._cache_key(former, compiler), native._cache_key(current, compiler)
    assert old_key != current_key
    markers = []
    def refuses_formal_compile(shader_source):
        markers.append(shader_source)
        raise RuntimeError("FORMAL_SOURCE_REQUIRES_OWN_BYTECODE")
    native._compile = refuses_formal_compile
    with TemporaryDirectory(prefix="preview_legacy_cache_", dir=ROOT/"_tmp") as directory:
        cache = Path(directory)
        native._cache_directory = lambda: cache
        native._store_bytecode(cache/(old_key.hex()+".dxbc"), old_key, marker)
        assert native._prepare_shader_source(current, compatible_source=former).result(timeout=3.) == marker
        assert not markers and not (cache/(current_key.hex()+".dxbc")).exists()
        # Export receives neither the older on-disk bytes nor the preview Future.
        # Dense preview is on the exact same no-alias path as formal export.
        for work in (native.prepare_preview_shader(low),
                     native._prepare_shader_source(current, compatible_source=native._audited_legacy_preview_source(current,dense))):
            try:
                work.result(timeout=3.)
            except RuntimeError as error:
                assert str(error) == "FORMAL_SOURCE_REQUIRES_OWN_BYTECODE"
            else:
                raise AssertionError("older bytecode leaked into formal/dense shader")
        assert markers and all(source == current for source in markers)
    print("PASS: 24 vertices/66 edges, one-over and 354, exact lineage, cold export/dense isolated")

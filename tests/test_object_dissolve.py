import importlib
from pathlib import Path
import re
import sys
import types

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "_ssmt_object_dissolve_test"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)
blueprint_package = types.ModuleType(f"{PACKAGE}.blueprint")
blueprint_package.__path__ = [str(ROOT / "blueprint")]
sys.modules.setdefault(blueprint_package.__name__, blueprint_package)
effects = importlib.import_module(f"{PACKAGE}.blueprint.dissolve_effects")
ini = importlib.import_module(f"{PACKAGE}.blueprint.dissolve_ini")

BURN = {
    "resolution": 256, "noise_scale": 12, "octaves": 4, "edge_width": 0.065,
    "softness": 0.012, "edge_color": (1, 0.24, 0.04), "edge_strength": 1,
}
PEEL = {
    "direction": (1, 0, 0), "duration": 0.8, "fall_time": 0.65,
    "shrink_time": 0.6, "fade_time": 0.65, "speed": 0.35, "gravity": 3, "spin": 4.5,
}

KEY = """[KeySwap_1]
key = VK_F3
condition = $active0 == 1
type = cycle
$swapkey1 = 0,1
"""
STANDARD = KEY + r"""
[Constants]
global persist $swapkey1 = 0
[Present]
post $active0 = 0
[TextureOverride_LOD0.abcde123_9_0]
hash = abcde123
$active0 = 1
ib = ResourceIB
if $swapkey1 == 0
  ; [mesh:Target]
  Resource\ZZMI\Diffuse = ref ResourceTarget
  drawindexed = 6, 3, 0
  ; [mesh:Sibling]
  drawindexed = 3, 0, 0
endif
"""
TTL = KEY + r"""
[TextureOverride_LOD0.abcde123_9_0]
ib = ResourceIB
; [mesh:Target]
Resource\TTL\TransparencyTex = ref ResourcePattern
if $swapkey1 == 0 && $swapkey2 == 1
  $\TTL\_1 = 6
  $\TTL\_2 = 3
  $\TTL\_3 = 0
  run = CommandListSSMTTTLDraw_abcde123
  run = CommandListGlowFXRun
endif
[CommandListSSMTTTLDraw_abcde123]
run = CommandList\TTL\Draw
"""


def _rewrite(tmp_path, source, mode, settings, targets=None, **kwargs):
    effect = effects.DrawEffect(tmp_path, "fixture", mode, settings)
    result = ini.rewrite_ini(source, targets or {"target": "Target"}, "fixture", effect, 1.45, 0.8, **kwargs)
    return *result, effect


def test_burn_preserves_key_and_does_not_extend_sibling_visibility(tmp_path):
    result, applied, skipped, effect = _rewrite(tmp_path, STANDARD, "DISSOLVE", BURN)
    assert applied == {"Target"} and not skipped
    assert KEY in result
    assert "$active0 = 1" in result
    assert "post $active0 = 0" in result
    sibling = result.index("; [mesh:Sibling]")
    assert result[:sibling].rstrip().endswith("if $swapkey1 == 0")
    assert "drawindexed = 6, 3, 0" in result
    assert "global $ssmt_dissolve_fixture_p0 = -1" in result
    assert "$ssmt_dissolve_fixture_p0 = $ssmt_dissolve_fixture_p0 - $ssmt_dissolve_fixture_dt / 0.80000000" in result
    assert "res/object_dissolve/fixture/burn.hlsl" in effect.assets
    assert {"mips = 1", "array = 1", "msaa = 1", "msaa_quality = 0"} <= set(
        effect.sections["ResourceSSMTDissolve_fixture_0Mask"]
    )
    assert _rewrite(tmp_path, result, "DISSOLVE", BURN)[0] == result


@pytest.mark.parametrize("register", [0, 1])
def test_burn_reads_texcoord0_from_the_native_pixel_shader_signature(tmp_path, register):
    _, _, _, effect = _rewrite(tmp_path, STANDARD, "DISSOLVE", BURN)
    name = "ShaderRegexSSMTDissolve_fixture.Pattern"
    pattern, = effect.sections[name]
    pattern = pattern.replace("(?<", "(?P<").replace(r"\k<uv>", "(?P=uv)")
    asm = (
        "// Input signature:\n"
        f"// TEXCOORD                 0   xyzw        {register}     NONE   float   xyzw\n"
        "ps_5_0\n"
        f"dcl_input_ps linear v{register}.xyzw\nret\n"
    )
    match = re.search(pattern, asm)
    assert match and match["uv"] == str(register)
    assert any("v${uv}.xyxx" in line for line in effect.sections[name + ".Replace"])


def test_ttl_uses_existing_wrapper_and_preserves_glow_pass(tmp_path):
    result, applied, skipped, _ = _rewrite(tmp_path, TTL, "DISSOLVE", BURN)
    assert applied == {"Target"} and not skipped
    begin = result.index("; [mesh:Target]")
    draw = result.index("run = CommandListSSMTTTLDraw_abcde123", begin)
    glow = result.index("run = CommandListGlowFXRun", draw)
    assert "Resource\\TTL\\TransparencyTex = ref ResourcePattern" in result[begin:draw]
    assert "Resource\\TTL\\TransparencyTex = ref ResourceSSMTDissolve_fixture_0TTLMask" in result[begin:draw]
    assert "ps-t119 = ref ResourceSSMTDissolve_fixture_0GlowMask" in result[draw:glow]
    assert result.count(r"run = CommandList\TTL\Draw") == 1
    assert "if $swapkey1 == 0 && $swapkey2 == 1" in result


def test_unbound_target_leaves_original_commands_byte_identical(tmp_path):
    source = STANDARD.replace("if $swapkey1 == 0", "if $other_effect == 1")
    result, applied, skipped, effect = _rewrite(tmp_path, source, "DISSOLVE", BURN)
    assert result == source
    assert not applied and not skipped
    assert effect.unbound == {"Target"}
    assert not effect.assets


def test_merged_redirect_uses_the_carrier_and_the_live_base_vertex(tmp_path):
    source = STANDARD.replace("ib = ResourceIB", "ib = Resource_LOD0.decaf123_9_0_Index")
    source = source.replace("drawindexed = 6, 3, 0", "drawindexed = 6, 3, 9")
    source = source.replace("$swapkey1", "$clothing")
    source += """
[ResourceZZMergedSkeleton_G0_s1]
type = Buffer
[Resource_LOD0.decaf123_9_0_Index]
type = Buffer
format = DXGI_FORMAT_R32_UINT
filename = merged.ib
[Resourcedecaf123Position]
type = Buffer
stride = 12
filename = carrier.buf
[Resourcedecaf123Texcoord]
type = Buffer
stride = 8
[Resourcedecaf123Blend]
type = Buffer
stride = 32
"""
    np.array([0, 1, 2, 3, 4, 5, 0, 1, 2], dtype="<u4").tofile(tmp_path / "merged.ib")
    np.array([[-2, 0, 0], [-2, 1, 0], [-2, 0, 1],
              [2, 0, 0], [2, 1, 0], [2, 0, 1]], dtype="<f4").tofile(tmp_path / "carrier.buf")
    output, applied, skipped, effect = _rewrite(
        tmp_path, source, "PEEL", PEEL, switch_variables={"$clothing"},
    )
    assert applied == {"Target"} and not skipped
    assert "drawindexed = 6, 3, 9" in output
    assert "array = 15" in output
    assert "copy vb2" not in output
    assert "ResourceSSMTDissolve_fixture_0Input0 = copy vb0" in output
    assets = effect.assets
    faces = np.frombuffer(assets["res/object_dissolve/fixture/SSMTDissolve_fixture_0_faces.buf"], dtype="<u4")
    np.testing.assert_array_equal(faces.reshape(-1, 4), [[12, 13, 14, 1], [9, 10, 11, 0]])
    assert b"#define OUTPUT_BASE 9" in assets["res/object_dissolve/fixture/SSMTDissolve_fixture_0.hlsl"]


def test_peel_direction_controls_face_order_and_preserves_original_range(tmp_path):
    resources = """
[ResourceIB]
type = Buffer
format = R32_UINT
filename = mesh.ib
[Resourceabcde123Position]
type = Buffer
stride = 12
filename = positions.buf
[Resourceabcde123Texcoord]
type = Buffer
stride = 8
"""
    np.array([0, 1, 2, 3, 4, 5, 0, 1, 2], dtype="<u4").tofile(tmp_path / "mesh.ib")
    np.array([[-2, 0, 0], [-2, 1, 0], [-2, 0, 1],
              [2, 0, 0], [2, 1, 0], [2, 0, 1]], dtype="<f4").tofile(tmp_path / "positions.buf")
    source = STANDARD + resources
    forward, applied, skipped, effect = _rewrite(tmp_path, source, "PEEL", PEEL)
    reverse, _, _, reverse_effect = _rewrite(tmp_path, source, "PEEL", {**PEEL, "direction": (-1, 0, 0)})
    assert applied == {"Target"} and not skipped
    assert KEY in forward
    assert "drawindexed = 6, 3, 0" in forward
    assert "ib = ref ResourceSSMTDissolve_fixture_0SavedIB" in forward
    assert "vb0 = ref ResourceSSMTDissolve_fixture_0SavedVB0" in forward
    assert "z508 = $ssmt_dissolve_fixture_r0" in reverse
    face_file = "res/object_dissolve/fixture/SSMTDissolve_fixture_0_faces.buf"
    np.testing.assert_array_equal(np.frombuffer(effect.assets[face_file], dtype="<u4")[3::4], [1, 0])
    np.testing.assert_array_equal(np.frombuffer(reverse_effect.assets[face_file], dtype="<u4")[3::4], [0, 1])


@pytest.fixture
def warp():
    if sys.platform != "win32":
        pytest.skip("D3D11 WARP needs Windows")
    spec = importlib.util.spec_from_file_location("dissolve_warp", ROOT / "tools/check_drag_cloth.py")
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    gpu = driver.GPU()
    try:
        yield gpu
    finally:
        gpu.release()


def _params(gpu, progress, reverse):
    params = np.zeros((509, 4), dtype=np.float32)
    params[508] = (0, progress, reverse, 0)
    _, view = gpu.ini(params)
    gpu.bind(120, view)


def test_burn_shader_clips_the_same_regions_in_ttl_and_opaque_passes(tmp_path, warp):
    _, _, _, effect = _rewrite(tmp_path, TTL, "DISSOLVE", BURN)
    shader_file = tmp_path / "burn.hlsl"
    shader_file.write_bytes(b"#define COMPUTE_SHADER\n" + effect.assets["res/object_dissolve/fixture/burn.hlsl"])
    shader = warp.shader(shader_file)
    size = 64
    masks = [warp.texture2d(size, size, 2) for _ in range(2)]
    views = [warp.texture_view(mask, writable=True) for mask in masks]
    for progress in (0.0, 0.5, 1.0):
        _params(warp, progress, 0)
        for slot, view in enumerate(views):
            warp.bind(slot, view, True)
        warp.dispatch(shader, size // 8, size // 8)
        for slot in range(2):
            warp.bind(slot, None, True)
        coverage, ttl = [
            warp.read_texture(mask, size, size, 2, 16).view(np.float32).reshape(size, size, 4)
            for mask in masks
        ]
        np.testing.assert_allclose(1 - ttl[:, :, 0], coverage[:, :, 0], atol=1e-6)
        alive = np.count_nonzero(coverage[:, :, 0] >= 0.5)
        if progress == 0.5:
            assert 0 < alive < size * size
            assert np.count_nonzero(coverage[:, :, 1]) > 0
        else:
            assert alive == (size * size if progress == 0 else 0)


@pytest.mark.parametrize("base_vertex, rotated", [(0, False), (9, True)])
def test_peel_shader_drops_early_faces_and_grows_late_faces_on_original_positions(tmp_path, warp, base_vertex, rotated):
    shader_file = tmp_path / "peel.hlsl"
    defines = (
        "#define POSITION_WORDS 3\n#define TEXCOORD_WORDS 2\n#define BLEND_WORDS 0\n"
        f"#define FACE_COUNT 2\n#define OUTPUT_BASE {base_vertex}\n"
        "#define DURATION 0.8\n#define FALL_TIME 0.65\n"
        "#define SHRINK_TIME 0.6\n#define FADE_TIME 0.65\n#define SPEED 0.35\n"
        "#define GRAVITY 3.0\n#define SPIN 4.5\n#define PEEL_DIRECTION float3(1,0,0)\n"
    )
    shader_file.write_text(defines + (effects.SHADER_FOLDER / "peel.hlsl").read_text())
    shader = warp.shader(shader_file)
    xyz = np.array([[-2, 0, 0], [-2, 1, 0], [-2, 0, 1],
                    [2, 0, 0], [2, 1, 0], [2, 0, 1]], dtype=np.float32)
    uv = np.arange(12, dtype=np.uint32)
    faces = np.array([[0, 1, 2, 0], [3, 4, 5, 1]], dtype=np.uint32)
    faces[:, :3] += base_vertex
    xyz_buffer = np.pad(xyz, ((base_vertex, 0), (0, 0)), constant_values=-100)
    uv_buffer = np.pad(uv, (base_vertex * 2, 0), constant_values=99)
    for slot, data, stride in ((108, faces, 16), (109, xyz_buffer, 0), (110, uv_buffer, 0)):
        source = warp.buffer(data, structured=stride)
        warp.bind(slot, warp.view(source, len(data) if stride else data.size, 0 if stride else 42))
    if rotated:
        columns = np.array([[0, -1, 0, 0], [1, 0, 0, 0], [0, 0, 1, 0]], dtype=np.float32)
        source = warp.buffer(columns)
        warp.bind(112, warp.view(source, len(columns), 2))
    vertices = warp.buffer(np.zeros_like(xyz_buffer), writable=True)
    texcoords = warp.buffer(np.zeros_like(uv_buffer), writable=True)
    vertex_view = warp.view(vertices, xyz_buffer.size, 42, writable=True)
    uv_view = warp.view(texcoords, uv_buffer.size, 42, writable=True)

    def run(progress, reverse):
        _params(warp, progress, reverse)
        warp.bind(0, vertex_view, True)
        warp.bind(1, uv_view, True)
        warp.dispatch(shader, 1)
        warp.bind(0, None, True)
        warp.bind(1, None, True)
        positions = warp.read_bytes(vertices, xyz_buffer.nbytes).view(np.float32).reshape(xyz_buffer.shape)
        coords = warp.read_bytes(texcoords, uv_buffer.nbytes).view(np.uint32)
        assert not positions[:base_vertex].any()
        assert not coords[:base_vertex * 2].any()
        np.testing.assert_array_equal(coords[base_vertex * 2:], uv)
        return positions[base_vertex:]

    falling = run(0.35, 0)
    displacement = falling[:3].mean(axis=0) - xyz[:3].mean(axis=0)
    assert (-displacement[0] if rotated else displacement[2]) < 0
    np.testing.assert_allclose(falling[3:], xyz[3:], atol=1e-6)
    growing = run(0.55, 1)
    np.testing.assert_allclose(growing[:3], np.repeat(xyz[:3].mean(axis=0)[None, :], 3, axis=0))
    np.testing.assert_allclose(growing[3:].mean(axis=0), xyz[3:].mean(axis=0), atol=1e-6)
    assert np.linalg.norm(growing[4] - growing[3]) > 0
    np.testing.assert_allclose(run(0, 1), xyz, atol=1e-6)

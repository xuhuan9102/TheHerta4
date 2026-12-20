from collections import Counter, defaultdict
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
PEEL_RESOURCES = """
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


def _rewrite(tmp_path, source, mode, settings, targets=None, *, tag="fixture", **kwargs):
    effect = effects.DrawEffect(tmp_path, tag, mode, settings)
    result, [(applied, skipped)] = ini.rewrite_effects(
        source, [(effect, targets or {"target": "Target"}, 1.45, 0.8)], **kwargs,
    )
    return result, applied, skipped, effect


def test_burn_preserves_key_and_does_not_extend_sibling_visibility(tmp_path):
    result, applied, skipped, effect = _rewrite(tmp_path, STANDARD, "DISSOLVE", BURN)
    assert applied == {"Target"} and not skipped
    assert KEY in result
    assert "$active0 = 1" in result
    assert "post $active0 = 0" in result
    sibling = result.index("; [mesh:Sibling]")
    sibling_gate = result[:sibling].rstrip().splitlines()[-1]
    assert sibling_gate.startswith("if ") and "$ssmt_dissolve_shown_swapkey1" in sibling_gate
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
    assert "ps-t119 = ref ResourceSSMTDissolve_fixture_0Mask" in result[draw:glow]
    assert result.count(r"run = CommandList\TTL\Draw") == 1
    assert "if ($swapkey1 == 0 && $swapkey2 == 1)" in result


TEAR_TTL = KEY + r"""
[TextureOverride_LOD0.abcde123_9_0]
hash = abcde123
ib = ResourceIB
if $swapkey1 == 0
  ; [mesh:Target]
  Resource\TTL\TransparencyTex = ref ResourcePattern
  $\TTL\_1 = 6
  $\TTL\_2 = 3
  $\TTL\_3 = 0
  ; --- SSMT TEAR BEGIN ---
  if $ssmtdragtear_ready_A == 1
  run = CommandListDragTearTTLBind_A
  endif
  ; --- SSMT TEAR END ---
  run = CommandList\TTL\Draw
  run = CommandListGlowFXRun
  ; --- SSMT TEAR BEGIN ---
  if $ssmtdragtear_ready_A == 1
  run = CommandListDragTearTTLRestore_A
  endif
  ; --- SSMT TEAR END ---
  ; [mesh:Sibling]
  drawindexed = 3, 0, 0
endif
"""


def test_dissolve_keeps_tear_restore_inside_the_visible_branch(tmp_path):
    result, applied, skipped, _ = _rewrite(tmp_path, TEAR_TTL, "DISSOLVE", BURN)
    assert applied == {"Target"} and not skipped
    assert result.count(r"run = CommandList\TTL\Draw") == 1
    assert result.count("run = CommandListDragTearTTLRestore_A") == 1
    # The sibling's re-opened gate lands before its mesh anchor, never inside a tear wrapper.
    sibling = result.index("; [mesh:Sibling]")
    sibling_gate = result[:sibling].rstrip().splitlines()[-1]
    assert sibling_gate.startswith("if ") and "$ssmt_dissolve_shown_swapkey1" in sibling_gate
    lines = result.splitlines()
    begins = [index for index, line in enumerate(lines) if line.strip() == "; --- SSMT TEAR BEGIN ---"]
    ends = [index for index, line in enumerate(lines) if line.strip() == "; --- SSMT TEAR END ---"]
    assert len(begins) == len(ends) == 2
    for start, end in zip(begins, ends):
        block = [line.strip() for line in lines[start + 1:end]]
        assert block[-1] == "endif"
        assert sum(line.startswith("if ") for line in block) == 1
        assert sum(line == "endif" for line in block) == 1
        assert all("$ssmt_dissolve" not in line for line in block)
    # Both the bind side (before TTL Draw) and the restore side survive the rewrite.
    changed = result.replace("  run = CommandListGlowFXRun\n", "")
    assert changed.index("run = CommandListDragTearTTLBind_A") < changed.index(r"run = CommandList\TTL\Draw")


def test_burn_targets_with_one_switch_share_one_coverage_dispatch(tmp_path):
    result, applied, skipped, effect = _rewrite(
        tmp_path, STANDARD, "DISSOLVE", BURN, {"target": "Target", "sibling": "Sibling"},
    )

    assert applied == {"Target", "Sibling"} and not skipped
    generators = [name for name in effect.sections if name.endswith("Generate")]
    generator, = generators
    present = result.split("[Present]\n", 1)[1].split("[", 1)[0]
    assert f"run = {generator}" in present
    assert result.count(f"run = {generator}\n") == 1
    masks = re.findall(r"ps-t119 = ref (ResourceSSMTDissolve_\w+Mask)", result)
    assert len(masks) == 2 and len(set(masks)) == 1


def test_two_burn_effects_use_distinct_transitions_and_one_pixel_hook(tmp_path):
    one = effects.DrawEffect(tmp_path, "one", "DISSOLVE", BURN)
    two = effects.DrawEffect(tmp_path, "two", "DISSOLVE", {**BURN, "noise_scale": 24})
    result, applied = ini.rewrite_effects(STANDARD, [
        (one, {"target": "Target"}, 1, 1),
        (two, {"sibling": "Sibling"}, 2, 2),
    ])
    assert applied == [({"Target"}, set()), ({"Sibling"}, set())]
    assert "global $ssmt_dissolve_one_p0 = -1" in result
    assert "global $ssmt_dissolve_two_p0 = -1" in result
    assert result.count("shader_model = ps_5_0") == 1
    assert one.assets.keys().isdisjoint(two.assets)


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
    np.array([0, 1, 2, 3, 4, 5, 0, 1, 2], dtype="<u4").tofile(tmp_path / "mesh.ib")
    np.array([[-2, 0, 0], [-2, 1, 0], [-2, 0, 1],
              [2, 0, 0], [2, 1, 0], [2, 0, 1]], dtype="<f4").tofile(tmp_path / "positions.buf")
    source = STANDARD + PEEL_RESOURCES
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


@pytest.mark.parametrize("options", [(1, 0), (2, 0), (1, 1)])
def test_peel_ranks_faces_across_drawibs_that_share_a_switch(tmp_path, options):
    source = ""
    for index, (name, ib, depths) in enumerate((
        ("Front", "aa123456", (1, 3)), ("Back", "bb123456", (0, 2)),
    )):
        switch, choice = options if index else (1, 0)
        source += f"""
[TextureOverride_LOD0.{ib}_6_0]
hash = {ib}
ib = Resource_LOD0.{ib}_6_0_Index
if $swapkey{switch} == {choice}
    ; [mesh:{name}]
    drawindexed = 6, 0, {index}
endif
[Resource_LOD0.{ib}_6_0_Index]
format = R32_UINT
filename = {ib}.ib
[Resource{ib}Position]
stride = 12
filename = {ib}.buf
[Resource{ib}Texcoord]
stride = 8
"""
        np.arange(6, dtype="<u4").tofile(tmp_path / f"{ib}.ib")
        np.array([(depth, y, z) for depth in depths for y, z in ((0, 0), (0, 1), (1, 0))],
                 dtype="<f4").tofile(tmp_path / f"{ib}.buf")

    result, applied, skipped, effect = _rewrite(
        tmp_path, source, "PEEL", PEEL, {"front": "Front", "back": "Back"},
    )
    assert applied == {"Front", "Back"} and not skipped
    faces = [np.frombuffer(data, dtype="<u4").reshape(-1, 4)
             for name, data in effect.assets.items() if name.endswith("_faces.buf")]
    expected = [(0, [0, 1]), (1, [0, 1])] if options[0] == 2 else [(0, [1, 3]), (1, [0, 2])]
    assert sorted((data[0, 0], data[:, 3].tolist()) for data in faces) == expected
    shaders = [shader for name, shader in effect.assets.items() if name.endswith(".hlsl")]
    windows = sorted(tuple(map(int, re.findall(rb"#define (?:FIRST_RANK|RANK_SPAN) (\d+)", shader)))
                     for shader in shaders)
    expected_windows = {(1, 0): [(0, 4)] * 2, (2, 0): [(0, 2)] * 2, (1, 1): [(0, 3), (1, 3)]}
    assert windows == expected_windows[options]
    assert result.count("drawindexed = 6, 0, 0") == 1
    assert result.count("drawindexed = 6, 0, 1") == 1


def _execute_fixture(lines, values):
    def evaluate(expr):
        expr = ini.SWITCH_VARIABLE.sub(lambda m: f"values.get({m[0]!r}, 0)", expr)
        expr = re.sub(r"@[\w\\]+", "1", expr)
        expr = re.sub(r"Resource\w+->size", "100000", expr)
        expr = re.sub(r"!(?!=)", " not ", expr.replace("&&", " and ").replace("||", " or "))
        params = dict.fromkeys(("x508", "y508", "z508", "w508"), 0)
        return eval(expr.strip(), {"__builtins__": {}}, {"values": values, "time": values.get("time", 0), **params})

    active = [True]
    draws = []
    for raw in lines:
        line = raw.strip()
        if line.startswith("if "):
            active.append(active[-1] and bool(evaluate(line[3:])))
        elif line == "else":
            active[-1] = active[-2] and not active[-1]
        elif line == "endif":
            active.pop()
        elif active[-1]:
            assignment = re.fullmatch(r"(?:(?:global(?: persist)?|local) )?(\$\w+) = (.+)", line)
            if assignment:
                values[assignment[1]] = evaluate(assignment[2])
            if line.startswith("drawindexed = "):
                draws.append(line)
    assert active == [True]
    return draws


@pytest.mark.parametrize("mode, animate_b, parallel", [
    ("DISSOLVE", False, False), ("DISSOLVE", True, False),
    ("PEEL", False, False), ("PEEL", True, False), ("PEEL", True, True),
])
def test_swap_handoff_in_both_directions(tmp_path, mode, animate_b, parallel):
    source = STANDARD.replace("  ; [mesh:Sibling]", "endif\nif $swapkey1 == 1\n  ; [mesh:Sibling]")
    np.arange(9, dtype="<u4").tofile(tmp_path / "mesh.ib")
    np.array([(x, y, z) for x in (0, 1, 2) for y, z in ((0, 0), (0, 1), (1, 0))],
             dtype="<f4").tofile(tmp_path / "positions.buf")
    a_settings = {**PEEL, "duration": 0.5, "fall_time": 0.5} if mode == "PEEL" else BURN
    b_settings = {**PEEL, "duration": 0.25, "fall_time": 0.25} if mode == "PEEL" else BURN
    a = effects.DrawEffect(tmp_path, "a", mode, a_settings, parallel=parallel)
    b = effects.DrawEffect(tmp_path, "b", mode, b_settings)
    requests = [(a, {"target": "Target"}, 1, 0.5)]
    if animate_b:
        requests.append((b, {"sibling": "Sibling"}, 0.5, 1))
    result, applied = ini.rewrite_effects(source + PEEL_RESOURCES, requests)
    assert applied == [({"Target"}, set())] + ([({"Sibling"}, set())] if animate_b else [])
    lines = result.splitlines()
    sections = {name: lines[start:end] for name, _, start, end in ini.ini_scope.find_sections(lines)}
    values = {}
    _execute_fixture(sections["Constants"], values)
    time = 0.0

    def frame(switch):
        nonlocal time
        values.update({"time": time, "$swapkey1": switch})
        time += 0.25
        _execute_fixture(sections["Present"], values)
        draws = _execute_fixture(sections["TextureOverride_LOD0.abcde123_9_0"], values)
        return {"A" if draw == "drawindexed = 6, 3, 0" else "B" for draw in draws}

    assert frame(0) == {"A"}
    forward = [frame(1) for _ in range(9)]
    backward = [frame(0) for _ in range(6)]
    if parallel:
        assert forward[0] == backward[0] == {"A", "B"}
    elif mode == "PEEL":
        assert forward[:4] == [{"A"}, {"A", "B"}, {"A", "B"}, {"B"}]
        assert backward[0] == ({"A", "B"} if animate_b else {"A"})
        assert backward[1:] == [{"A"}] * 5
    else:
        assert forward[:3] == [{"A"}] * 3
        assert forward[3] == {"B"}
        assert backward[0] == ({"B"} if animate_b else {"A"})
        assert backward[1] == {"A"}
        assert all(len(draws) <= 1 for draws in (*forward, *backward))
    assert forward[-1] == {"B"} and backward[-1] == {"A"}


@pytest.mark.parametrize("choices", [
    [(1, 2, 3, 4, 5), (1, 2, 3), (1, 2), (1,)],
    [(1, 2, 3), (1, 2), (1, 3), (3,)],
    [(1,), (2,), (3,)],
])
@pytest.mark.parametrize("parallel", [False, True])
def test_switch_animates_only_the_difference_between_choices(tmp_path, choices, parallel):
    objects = sorted(set().union(*map(set, choices)))
    np.arange(3 * len(objects), dtype="<u4").tofile(tmp_path / "mesh.ib")
    np.array([(x, y, z) for x in objects for y, z in ((0, 0), (0, 1), (1, 0))],
             dtype="<f4").tofile(tmp_path / "positions.buf")
    source = "[TextureOverride_LOD0.abcde123_9_0]\nib = ResourceIB\n"
    for index, choice in enumerate(choices):
        source += f"if $swapkey1 == {index}\n"
        for obj in choice:
            source += f"  ; [mesh:Object{obj}]\n  drawindexed = 3,{3 * (obj - 1)},0\n"
        source += "endif\n"
    settings = {**PEEL, "duration": 0.5, "fall_time": 0.5}
    effect = effects.DrawEffect(tmp_path, "fixture", "PEEL", settings, parallel=parallel)
    targets = {f"object{obj}": f"Object{obj}" for obj in objects}
    result, [(applied, skipped)] = ini.rewrite_effects(source + PEEL_RESOURCES, [(effect, targets, 1, 0.5)])
    assert applied == set(targets.values()) and not skipped
    lines = result.splitlines()
    sections = {name: lines[start:end] for name, _, start, end in ini.ini_scope.find_sections(lines)}
    render = sections["TextureOverride_LOD0.abcde123_9_0"]
    progress = defaultdict(set)
    for line in render:
        if match := re.search(r"; \[mesh:Object(\d+)\]", line):
            current_mesh = int(match[1])
        if match := re.search(r"y508 = (\$ssmt_dissolve_fixture_p\d+)", line):
            progress[current_mesh].add(match[1])

    values = {}
    _execute_fixture(sections["Constants"], values)
    time = 0.0

    def frame(choice):
        nonlocal time
        values.update({"time": time, "$swapkey1": choice})
        time += 0.25
        _execute_fixture(sections["Present"], values)
        return Counter(int(draw.split(",")[1]) // 3 + 1 for draw in _execute_fixture(render, values))

    assert frame(0) == Counter(choices[0])
    for index in [*range(1, len(choices)), 0]:
        previous, upcoming = set(choices[index - 1]), set(choices[index])
        common, removed, added = previous & upcoming, previous - upcoming, upcoming - previous
        first = frame(index)
        assert set(first) == (previous | upcoming if parallel else previous if removed else upcoming)
        assert all(any(values[var] > 0 for var in progress[obj]) for obj in removed)
        for step in range(5):
            if step == int(bool(removed) and not parallel):
                for obj in added:
                    assert first[obj] == 1 and all(0 < values[var] < 1 for var in progress[obj])
            for obj in common:
                assert first[obj] == 1 and all(values[var] == 0 for var in progress[obj])
            assert not (first.keys() - (previous | upcoming))
            assert all(count == 1 for count in first.values())
            first = frame(index)
        assert first == Counter(upcoming)


def test_combined_switch_conditions_keep_one_matching_draw_for_a_shared_object(tmp_path):
    source = """[TextureOverride_LOD0.abcde123_9_0]
ib = ResourceIB
if ($swapkey1 == 0) || ($swapkey2 == 0)
  ; [mesh:Target]
  drawindexed = 3,0,0
endif
if $swapkey1 == 1
  ; [mesh:Target]
  drawindexed = 3,0,0
endif
"""
    result, applied, skipped, _ = _rewrite(tmp_path, source, "DISSOLVE", BURN)
    assert applied == {"Target"} and not skipped
    lines = result.splitlines()
    sections = {name: lines[start:end] for name, _, start, end in ini.ini_scope.find_sections(lines)}
    values = {"$swapkey1": 0, "$swapkey2": 0, "time": 0}
    _execute_fixture(sections["Constants"], values)
    for frame, (first, second) in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
        values.update({"time": frame * 0.25, "$swapkey1": first, "$swapkey2": second})
        _execute_fixture(sections["Present"], values)
        assert values["$ssmt_dissolve_fixture_p0"] == 0
        assert _execute_fixture(sections["TextureOverride_LOD0.abcde123_9_0"], values) == ["drawindexed = 3,0,0"]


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
    ttl_file = tmp_path / "burn_ttl.hlsl"
    ttl_file.write_bytes(b"#define COMPUTE_SHADER\n" + effect.assets["res/object_dissolve/fixture/burn_ttl.hlsl"])
    ttl_shader = warp.shader(ttl_file)
    size = 64
    masks = [warp.texture2d(size, size, 2) for _ in range(2)]
    coverage_view = warp.texture_view(masks[0], writable=False)
    coverage_uav, ttl_uav = [warp.texture_view(mask, writable=True) for mask in masks]
    for progress in (0.0, 0.5, 1.0):
        _params(warp, progress, 0)
        warp.bind(0, coverage_uav, True)
        warp.dispatch(shader, size // 8, size // 8)
        warp.bind(0, None, True)
        warp.bind(118, coverage_view)
        warp.bind(0, ttl_uav, True)
        warp.dispatch(ttl_shader, size // 8, size // 8)
        warp.bind(0, None, True)
        warp.bind(118, None)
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


@pytest.mark.parametrize("base_vertex, rotated, first_rank, rank_span", [(0, False, 0, 2), (9, True, 0, 2), (0, False, 1, 3)])
def test_peel_shader_drops_early_faces_and_grows_late_faces_on_original_positions(
    tmp_path, warp, base_vertex, rotated, first_rank, rank_span,
):
    shader_file = tmp_path / "peel.hlsl"
    defines = (
        "#define POSITION_WORDS 3\n#define TEXCOORD_WORDS 2\n#define BLEND_WORDS 0\n"
        f"#define FACE_COUNT 2\n#define FIRST_RANK {first_rank}\n#define RANK_SPAN {rank_span}\n#define OUTPUT_BASE {base_vertex}\n"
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
    faces[:, 3] = (first_rank, first_rank + rank_span - 1)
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
    starting = run(0.99, 1)
    assert np.linalg.norm(starting[4] - starting[3]) > 0
    np.testing.assert_allclose(run(0, 1), xyz, atol=1e-6)

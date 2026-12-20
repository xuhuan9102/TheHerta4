import importlib
import json
import struct
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType

import pytest
import numpy as np

package = ModuleType("_zzmi_bone_playback_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
playback = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_playback")
layered = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_layers")
draw_calls = importlib.import_module(package.__name__ + ".common.zzmi_draw_calls")
physics = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics")

PALETTE = "ResourceZZMergedSkeleton_G0_s1"
INI = f"""[Constants]
global $zz_ms_seen_01 = 0
[Present]
$zz_ms_seen_01 = 0

[TextureOverride_Deform]
$zz_ms_occ_0 = 1
if $zz_ms_occ_0 == 1
    ResourceZZPalette_95de0d39_s1 = copy vs-t0 unless_null
endif
vs-t0 = {PALETTE}

[TextureOverride_Render]
hash = 95de0d39
match_first_index = 48399
match_index_count = 15021
ib = ResourceTriangles
drawindexed = 3, 0, 0

[TextureOverride_OtherCostume]
hash = e35322ac
match_first_index = 48399
match_index_count = 15021
ib = ResourceOtherTriangles
drawindexed = 3, 0, 0

[{PALETTE}]
array = 15
[ResourceSSMTBoneMatrixBindPosition_95de0d39]
type = StructuredBuffer
array = 3
[ResourceSSMTBoneMatrixBindBlend_95de0d39]
type = StructuredBuffer
array = 3
"""


def clip():
    return playback.BoneMatrixClip((0, 2), 0, 5, 26, bytes(26 * 2 * 48))


def test_sparse_clip_is_private_to_the_exact_render_ib(tmp_path):
    ini = tmp_path / "test.ini"
    ini.write_text(INI, encoding="utf-8")
    playback.export_clip(ini, "$switch", "$pose_frame", clip())
    result = ini.read_text(encoding="utf-8")

    deform = result.split("[TextureOverride_Deform]", 1)[1].split("[TextureOverride_Render]", 1)[0]
    assert "ResourceSSMTBoneMatrixRender0SO = ref so0" in deform
    assert f"vs-t0 = {PALETTE}" in deform
    assert "run = CustomShaderSSMT" not in deform
    assert "vs-t0 = ref ResourceSSMT" not in result

    render = result.split("[TextureOverride_Render]", 1)[1].split("[TextureOverride_OtherCostume]", 1)[0]
    assert "if $switch != 0 && @vb0 != 0" in render
    assert "$zz_ms_seen_01 > 0 && @vb0 === @ResourceSSMTBoneMatrixRender0SO" in render
    assert "vb0 = ref ResourceSSMTBoneMatrixRender0Output" in render
    assert len([line for line in render.splitlines() if line.strip().startswith("drawindexed =")]) == 1
    assert "handling = skip" in render
    assert "vb0 = ref ResourceSSMTBoneMatrixRenderOriginalVB" in render

    other = result.split("[TextureOverride_OtherCostume]", 1)[1].split(f"[{PALETTE}]", 1)[0]
    assert "ResourceSSMTBoneMatrix" not in other
    assert "vs-cb1 =" not in result
    assert "x41 = $pose_frame - (5)" in result
    assets = tmp_path / "res"
    invalid = 0xFFFFFFFF
    assert struct.unpack("<5I", (assets / "SSMTBoneMatrixSlots.buf").read_bytes()) == (
        0, invalid, 1, invalid, invalid,
    )
    assert (assets / "SSMTBoneMatrixFrames.buf").read_bytes() == clip().matrices
    playback.export_clip(ini, "$switch", "$pose_frame", clip())
    assert ini.read_text(encoding="utf-8") == result


def test_private_skinning_follows_own_ib_merged_skin_output():
    skin_output = "ResourceZZSkinOut_95de0d39_s1"
    source = INI.replace(
        "ib = ResourceTriangles",
        "ib = ResourceTriangles\n"
        "if @vb0 != 0 && @vb0 == @ResourceZZRedirectSO_G0_s1\n"
        f"    vb0 = ref {skin_output}\nendif",
    ) + f"\n[{skin_output}]\narray = 3\n"
    result, _ = playback._configuration_text(source, "$switch", "$frame", clip())

    render = result.split("[TextureOverride_Render]", 1)[1].split("[TextureOverride_OtherCostume]", 1)[0]
    assert f"if $zz_ms_seen_01 > 0 && @vb0 === @{skin_output}" in render
    assert render.index(f"vb0 = ref {skin_output}") < render.index("run = CommandListSSMTBoneMatrixSkin0")
    assert render.splitlines().count("drawindexed = 3, 0, 0") == 1
    assert "vb0 = ref ResourceSSMTBoneMatrixRenderOriginalVB" in render


@pytest.mark.parametrize("lod", ["", "_LOD1"])
def test_split_native_capture_uses_own_replay_palette_for_both_slots(lod):
    draw_ib = "95de0d39"
    own = f"ResourceZZPaletteConv_C0_s1{lod}"
    other = f"ResourceZZPaletteConv_C1_s1{lod}"
    section = f"TextureOverride_VB_{draw_ib}_{draw_ib}_Position"
    occurrence = "$lod1_zz_ms_occ_0" if lod else "$zz_ms_occ_0"
    seen = "$lod1_zz_ms_seen_0" if lod else "$zz_ms_seen_0"
    position = f"Resource{draw_ib}Position{lod}"
    _, _, render = INI.partition("[TextureOverride_Render]")
    source = f"""[{section}_NativePalette{lod}]
hash = 01234567
match_priority = -100
if so0 !== null && vs-t0 !== null
    {occurrence} = {occurrence} + 1
    if {occurrence} == 1
        ResourceZZPalette_{draw_ib}_s1{lod} = copy vs-t0 unless_null
    else
        ResourceZZPalette_{draw_ib}_s2{lod} = copy vs-t0 unless_null
    endif
endif

[TextureOverride_Unrelated{lod}]
hash = 01234567
vs-t0 = {other}

[{section}{lod}]
hash = 01234567
vb0 = {position}
vs-t0 = {own}
handling = skip
if {occurrence} == 2
    vs-t0 = ResourceZZPaletteConv_C0_s2{lod}
    draw = 3, 0
endif
if {seen}1 > 0
    vs-t0 = {other}
    draw = 9, 0
endif
if {seen}2 > 0
    vs-t0 = ResourceZZPaletteConv_C1_s2{lod}
    draw = 9, 0
endif

[ResourceZZPaletteConv_C0_s2{lod}]
array = 15
[{other}]
array = 15
[ResourceZZPaletteConv_C1_s2{lod}]
array = 15
[CustomShaderAuthoredShape{lod}]
{position} = ref cs-u5

[TextureOverride_Render{lod}]{render.replace(PALETTE, own)}"""
    for kind in ("Position", "Blend"):
        source = source.replace(f"Bind{kind}_{draw_ib}]", f"Bind{kind}_{draw_ib}{lod}]")

    result, _ = playback._configuration_text(
        source, "$switch", "$frame", clip(), extra_draws={(draw_ib, lod.removeprefix("_").lower()): {0}},
    )

    capture = result.split(f"[{section}_NativePalette{lod}]")[1].split("[", 1)[0]
    replay = result.split(f"[{section}{lod}]")[1].split("[", 1)[0]
    render = result.split(f"[TextureOverride_Render{lod}]")[1].split("[", 1)[0]
    for slot in (1, 2):
        resource = f"ResourceSSMTBoneMatrixRender{slot - 1}"
        assert f"        {resource}SO = ref so0" in capture
        assert f"        {resource}MorphedPosition = copy {position}" in capture
        assert render.count("local $ssmt_bm_draw_vb_0 = @vb0") == 1
        assert f"{seen}{slot} > 0 && $ssmt_bm_draw_vb_0 === @{resource}SO" in render
        assert f"$ssmt_bm_draw_vb_0 !== @{resource}SO" in render
        assert f"vb0 = ref {resource}Output" in render
        assert f"cs-t92 = ref ResourceZZPaletteConv_C0_s{slot}{lod}" in result
    assert "ResourceSSMTBoneMatrix" not in replay
    assert "cs-t92 = ref ResourceZZPaletteConv_C1_" not in result


def test_playback_defaults_share_names_with_an_animation_driver():
    content = playback._configuration_text(INI, "$switch", "$pose_frame", clip())[0]
    driver_block = "[Constants]\nglobal persist $pose_frame = 1\n"
    combined = playback.reconcile_bone_matrix_defaults(driver_block + content)
    assert "\n; SSMT bone matrix default\n; global $pose_frame = 5" in combined
    assert "\n; SSMT bone matrix default\nglobal $switch = 0" in combined
    assert playback.reconcile_bone_matrix_defaults(combined.removeprefix(driver_block)) == content
    legacy = "global $pose_frame = 5 ; SSMT bone matrix default\n"
    assert playback.reconcile_bone_matrix_defaults(legacy) == "; SSMT bone matrix default\nglobal $pose_frame = 5\n"


def test_playback_can_start_enabled_at_frame_zero():
    text, _ = playback._configuration_text(
        INI, "$switch", "$pose_frame", clip(), play_on_load=True, initial_frame=0,
    )
    assert "; SSMT bone matrix default\nglobal $switch = 1" in text
    assert "; SSMT bone matrix default\nglobal $pose_frame = 0" in text


def test_unscoped_render_override_is_rejected():
    with pytest.raises(ValueError, match="按 IB、起始索引和索引数隔离"):
        playback._configuration_text(INI.replace("match_index_count = 15021\n", ""), "$switch", "$pose_frame", clip())


def test_full_calibration_reads_current_cb1_without_writing_it(tmp_path):
    ini = tmp_path / "character.ini"
    ini.write_text(INI, encoding="utf-8")
    full = playback.BoneMatrixClip((0, 1, 2, 3, 4), 0, 29, 2, bytes(480), (0.0, 0.02, 0.95))
    playback.export_clip(ini, "$switch", "$pose_frame", full)
    result = ini.read_text(encoding="utf-8")
    assert "ResourceSSMTBoneMatrixRender0ObjectCB = copy vs-cb1" in result
    assert "cs-u7 = ref ResourceSSMTBoneMatrixRender0World" in result
    assert "cs-t96 = ref ResourceSSMTBoneMatrixRender0ObjectCB" in result
    assert "cs-t97 = ref ResourceSSMTBoneMatrixRender0World" in result
    assert "vs-cb1 =" not in result
    assert "CommandListSSMTBoneMatrixSkin0" in result
    playback.export_clip(ini, "$switch", "$pose_frame", full)
    assert ini.read_text(encoding="utf-8") == result

    playback.export_clip(ini, "$switch", "$pose_frame", clip())
    result = ini.read_text(encoding="utf-8")
    assert "CustomShaderSSMTBoneMatrixCalibrate" not in result
    assert "vs-cb1 =" not in result


def test_full_clip_exports_weighted_ground_support(tmp_path):
    ini = tmp_path / "character.ini"
    ini.write_text(INI.replace(
        "[ResourceSSMTBoneMatrixBindPosition_95de0d39]",
        "[ResourceSSMTBoneMatrixBindPosition_95de0d39]\nfilename = position.buf",
    ).replace(
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]",
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]\nfilename = blend.buf",
    ), encoding="utf-8")
    (tmp_path / "position.buf").write_bytes(b"".join(
        struct.pack("<10f", x, 0, z, *([0] * 7))
        for x, z in ((-0.1, 0), (0.1, 0.005), (0, 1.5))
    ))
    (tmp_path / "blend.buf").write_bytes(struct.pack("<4f4I", 1, 0, 0, 0, 2, 0, 0, 0) * 3)
    full = playback.BoneMatrixClip((0, 1, 2, 3, 4), 2, 0, 1, bytes(240), (0, 0, 0.95))
    playback.export_clip(ini, "$switch", "$pose_frame", full)
    rows = list(struct.iter_unpack("<8f4I", (tmp_path / "res/SSMTBoneMatrixGroundSupport.buf").read_bytes()))
    assert len(rows) == 2
    assert all(row[4:8] == (1, 0, 0, 0) and row[8] == 2 for row in rows)
    assert "cs-t94 = ref ResourceSSMTBoneMatrixRenderSupport" in ini.read_text(encoding="utf-8")


def test_sparse_chain_attaches_to_nearest_unreplaced_parent(tmp_path):
    # 3 and 4 are authored. Their shared first original ancestor is 2.
    selected = (3, 4)
    parents = playback.attachment_slots(selected, {3: 2, 4: 3, 2: 0}, 0)
    assert parents == (2, 2)
    ini = tmp_path / "arm.ini"
    ini.write_text(INI, encoding="utf-8")
    partial = playback.BoneMatrixClip(selected, 0, 0, 1, bytes(96), parents=parents)
    playback.export_clip(ini, "$switch", "$pose_frame", partial)
    assert struct.unpack("<2I", (tmp_path / "res/SSMTBoneMatrixParents.buf").read_bytes()) == parents
    assert "cs-t98 = ref ResourceSSMTBoneMatrixParents" in ini.read_text(encoding="utf-8")


def test_expression_input_and_exported_uv_follow_the_private_draw():
    source = INI.replace(
        "[TextureOverride_Deform]\n",
        "[TextureOverride_Deform]\nrun = CustomShaderZZMINativeExpression_95de0d39\n",
    ) + "\n[Resource95de0d39Texcoord]\n"
    text, _ = playback._configuration_text(source, "$switch", "$pose_frame", clip())
    assert "ResourceSSMTBoneMatrixRender0MorphedPosition = copy vb0" in text
    assert "cs-t90 = ref ResourceSSMTBoneMatrixRender0MorphedPosition" in text
    assert "vb1 = ref Resource95de0d39Texcoord" in text
    assert "vb1 = ref ResourceSSMTBoneMatrixRenderOriginalUV" in text


def test_authored_shape_and_ttl_draw_share_the_private_skinning_pass():
    draw = r"run = CommandList\TTL\Draw"
    source = INI.replace(
        "$zz_ms_occ_0 = 1", "vb0 = Resource95de0d39Position\n$zz_ms_occ_0 = 1",
    ).replace(
        "drawindexed = 3, 0, 0",
        "\n".join((r"$\TTL\_1 = 3", r"$\TTL\_2 = 0", r"$\TTL\_3 = 0", draw)),
        1,
    )
    source += "\n[CustomShader_95de0d39_Anim]\nResource95de0d39Position = ref cs-u5\n"
    result, _ = playback._configuration_text(source, "$switch", "$frame", clip())
    assert "ResourceSSMTBoneMatrixRender0MorphedPosition = copy vb0" in result
    assert "cs-t90 = ref ResourceSSMTBoneMatrixRender0MorphedPosition" in result
    assert f"; SSMT bone matrix before draw\n{draw}\n" in result
    assert result.count("\n" + draw + "\n") == 1
    assert (3, 0, 0) in draw_calls.indexed_draw_ranges(result.splitlines()).values()


def test_native_expression_capture_uses_blend_with_a_deform_guard(tmp_path):
    source = INI.replace(
        "[TextureOverride_Deform]",
        "[TextureOverride_VB_95de0d39_95de0d39_Position]\nhash = 972e4b6d\n"
        "run = CustomShaderZZMINativeExpression_95de0d39",
    ).replace(
        "[TextureOverride_Render]",
        "[TextureOverride_VB_95de0d39_95de0d39_Blend]\nhash = 4466e7ea\n\n"
        "[TextureOverride_VB_95de0d39_95de0d39_Texcoord]\nhash = 02426764\n\n"
        "[TextureOverride_Render]",
    )
    destination = tmp_path / "face.ini"
    destination.write_text(source, encoding="utf-8")
    playback.export_clip(destination, "$switch", "$frame", clip())
    result = destination.read_text(encoding="utf-8")
    position_section = result.split("[TextureOverride_VB_95de0d39_95de0d39_Position]")[1].split("[", 1)[0]
    assert "\nhash = 4466e7ea\n" in position_section
    assert "&& vb1 ==" in position_section and "filter_index = " in result
    assert position_section.index("if DRAW_TYPE == 1 && @so0 != 0") < position_section.index(
        "run = CustomShaderZZMINativeExpression"
    )
    assert position_section.index("MorphedPosition = copy vb0") < position_section.rindex("endif")
    playback.export_clip(destination, "$switch", "$frame", clip())
    assert destination.read_text(encoding="utf-8") == result
    playback.export_cb1_snapshot(destination, playback.snapshot_settings("freeze", "B"))
    restored = destination.read_text(encoding="utf-8")
    assert "[TextureOverride_VB_95de0d39_95de0d39_Position]\nhash = 972e4b6d" in restored
    assert "[TextureOverride_VB_95de0d39_95de0d39_Blend]\nhash = 4466e7ea" in restored


def test_draw_ranges_survive_material_and_tear_wrappers():
    source = r"""
[TextureOverride_Example]
run = CustomShaderTransparencyClothA
if $\TTL\enabled
    run = CommandListDragTearNativeTTL0_test
else
    drawindexed = 6, 15, 2
endif
[CustomShaderTransparencyClothA]
; --- Start of Overridden Mesh Content ---
drawindexed = 3, 12, 2
[CommandListDragTearNativeTTL0_test]
; SSMT draw range 6, 15, 2
run = CommandList\TTL\Draw
""".strip().splitlines()
    result = draw_calls.indexed_draw_ranges(source)
    assert result[1] == (3, 12, 2)
    assert result[3] == result[5] == (6, 15, 2)


def test_snapshot_key_and_variable_wrap_only_the_matching_draw(tmp_path):
    ini = tmp_path / "model.ini"
    ini.write_text(INI, encoding="utf-8")
    settings = playback.snapshot_settings("pose_freeze", "Ctrl+Alt+B", "$switch", "$pose_frame")
    playback.export_clip(ini, "$switch", "$pose_frame", clip(), cb1=settings)
    result = ini.read_text(encoding="utf-8")
    assert "global $pose_freeze = 0" in result
    assert "[KeySSMTBoneMatrixCB1Snapshot]\nkey = Ctrl Alt B\ntype = cycle\n$pose_freeze = 0,1" in result
    render = result.split("[TextureOverride_Render]", 1)[1].split("[TextureOverride_OtherCostume]", 1)[0]
    assert "if ($switch != 0 || $pose_freeze != 0) && @vb0 != 0" in render
    assert render.index("@vb0 === @ResourceSSMTBoneMatrixRender0SO") < render.index("run = CommandListSSMTBoneMatrixCB1")
    assert render.index("drawindexed = 3, 0, 0\nif") < render.index("vs-cb1 = ref ResourceSSMTBoneMatrixOriginalCB1")
    assert "copy vs-cb1" in result and "vs-cb1->offset" in result
    other = result.split("[TextureOverride_OtherCostume]", 1)[1].split(f"[{PALETTE}]", 1)[0]
    assert "CB1" not in other
    playback.export_clip(ini, "$switch", "$pose_frame", clip(), cb1=settings)
    assert ini.read_text(encoding="utf-8") == result
    playback.export_clip(ini, "$switch", "$pose_frame", clip())
    assert "CB1Snapshot" not in ini.read_text(encoding="utf-8")


def test_snapshot_key_allows_variable_only_control_and_rejects_ini_injection():
    assert playback.snapshot_settings("$freeze", "", "$switch", "$frame").key == ""
    with pytest.raises(ValueError, match="不同"):
        playback.snapshot_settings("Switch", "Ctrl+B", "$switch", "$frame")
    with pytest.raises(ValueError, match="单行"):
        playback.snapshot_settings("$freeze", "B\n[Present]", "$switch", "$frame")


def test_snapshot_only_export_uses_so_association_without_skin_assets(tmp_path):
    ini = tmp_path / "model.ini"
    init = INI.split("[ResourceSSMTBoneMatrixBindPosition_95de0d39]")[0]
    ini.write_text(init, encoding="utf-8")
    settings = playback.snapshot_settings("pose_freeze", "B")
    playback.export_cb1_snapshot(ini, settings)
    result = ini.read_text(encoding="utf-8")
    assert "ResourceSSMTBoneMatrixRender0SO = ref so0" in result
    assert result.index("if $pose_freeze != 0") < result.index("local $ssmt_bm_snapshot_vb = @vb0")
    assert "$ssmt_bm_snapshot_vb === @ResourceSSMTBoneMatrixRender0SO" in result
    assert "global $pose_freeze = 0" in result
    assert "vs-cb1 = ref ResourceSSMTBoneMatrixOriginalCB1" in result
    assert "CommandListSSMTBoneMatrixSkin" not in result and "SSMTBoneMatrixFrames.buf" not in result
    assert not (tmp_path / "res").exists()
    other = result.split("[TextureOverride_OtherCostume]", 1)[1].split(f"[{PALETTE}]", 1)[0]
    assert "CB1" not in other
    playback.export_cb1_snapshot(ini, settings)
    assert ini.read_text(encoding="utf-8") == result


def test_snapshot_only_export_scopes_unmerged_draws_by_vertex_buffer(tmp_path):
    ini = tmp_path / "unmerged.ini"
    ini.write_text(
        "[TextureOverride_ForFreeze]\nhash = 95de0d39\nmatch_first_index = 0\n"
        "match_index_count = 3\nib = ResourceTriangles\ndrawindexed = 3, 0, 0\n"
        "[TextureOverride_Unscoped]\nhash = 95de0d39\ndrawindexed = 9, 0, 0\n",
        encoding="utf-8",
    )
    playback.export_cb1_snapshot(ini, playback.snapshot_settings("pose_freeze", "B"))
    result = ini.read_text(encoding="utf-8")
    assert "$ssmt_bm_cb1_vb_0_0_1 = @vb0" in result
    assert "$ssmt_bm_cb1_vb_0_0_1 === @vb0" in result
    assert "Render0SO" not in result
    end = result.split("[TextureOverride_Unscoped]", 1)[1].split("[Present]", 1)[0]
    assert end.lstrip().startswith("hash = 95de0d39\ndrawindexed = 9, 0, 0")


def _translated_clip(slots, moves):
    frames = np.repeat(np.eye(4, dtype="<f4")[None, :3], len(slots), axis=0)
    frames[:, :, 3] = moves
    return playback.BoneMatrixClip(tuple(slots), 0, 0, 1, frames.tobytes())


def test_multiple_rigs_and_separate_chains_share_global_parent_slots():
    left = _translated_clip([3, 4, 5], [(1, 0, 0), (1, 2, 0), (0, 0, 1)])
    right = _translated_clip([9], [(0, 3, 0)])
    # Chain 4's authored parent was 3. It now follows 9 from the other rig.
    # Unrelated chain 5 keeps its independently configured native shoulder.
    merged = playback.merge_pose_clips(
        [left, right], {3: 21, 4: 9, 5: 23, 9: 27}, {4: 3}, (21, 23, 27),
    )
    poses = np.frombuffer(merged.matrices, "<f4").reshape(4, 3, 4)
    assert merged.slots == (3, 4, 5, 9)
    assert merged.parents == (21, 27, 23, 27)
    np.testing.assert_array_equal(poses[:, :, 3], ((1, 0, 0), (0, 5, 0), (0, 0, 1), (0, 3, 0)))


def test_multi_rig_rejects_duplicate_slots_and_manual_parent_cycles():
    clip_1 = _translated_clip([3], [(0, 0, 0)])
    clip_2 = _translated_clip([4], [(0, 0, 0)])
    with pytest.raises(ValueError, match="同一个全局"):
        playback.merge_pose_clips([clip_1, clip_1], {}, {})
    with pytest.raises(ValueError, match="循环"):
        playback.merge_pose_clips([clip_1, clip_2], {3: 4, 4: 3}, {})


def test_resting_chain_keeps_the_game_matrix_and_poses_only_its_own_chain():
    # 2 rests above a resting 1, so both keep the game's motion. 4 lifts 3, so neither
    # 3 nor its resting child 5 may be handed back: a native 5 would follow the game's 3.
    hierarchy = {1: 0, 2: 1, 3: 0, 4: 3, 5: 4}
    native = playback.static_chain_slots((1, 2, 3, 4, 5), {1, 2, 5}, hierarchy)
    assert native == frozenset({1, 2})
    parents = playback.attachment_slots((1, 2, 3, 4, 5), hierarchy, 0, native)
    # The three posed bones hang back on the authored root, not on a native slot.
    assert parents[2:] == (0, 0, 0)


def test_silent_slot_anchors_children_instead_of_being_replaced():
    # Slot 1 keeps the game's matrix, so 3 must hang off it rather than off nothing.
    parents = playback.attachment_slots((3, 4), {3: 2, 4: 3, 2: 1, 1: 0}, 0, frozenset({2}))
    assert parents == (2, 2)


def _rotation(degrees):
    angle = np.deg2rad(degrees)
    c, s = np.cos(angle), np.sin(angle)
    return np.array([[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0]], dtype="<f4")


def test_layer_priority_and_parent_are_exported_per_candidate(tmp_path):
    # In Blender A's 0 already contains its parent's 20 degrees. The packed
    # local delta must be 20 degrees, so a winning B track replaces only that delta.
    clip_a = playback.BoneMatrixClip((0, 1), 1, 0, 1, np.stack([_rotation(40), _rotation(20)]).tobytes())
    clip_b = playback.BoneMatrixClip((0,), 1, 0, 1, _rotation(-20).tobytes())
    a = layered.BoneMatrixLayer(clip_a, {0: 1}, {0: 1}, "$play_a", "$frame_a", True, 0, "K")
    b = layered.BoneMatrixLayer(clip_b, {0: 1}, {}, "$play_b", "$frame_b", False, 0)
    packed = dict(layered.pack_layers((a, b), 5, clip_a).assets)
    assert np.frombuffer(packed["SSMTBoneMatrixLayerCandidates.buf"], "<u4").tolist() == [2, 0, 1]
    tracks = np.frombuffer(packed["SSMTBoneMatrixLayerTracks.buf"], "<u4").reshape(-1, 2)
    assert tracks[[0, 2], 1].tolist() == [1, 1]
    sample = np.frombuffer(packed["SSMTBoneMatrixFrames.buf"], "<f4").reshape(-1, 3, 4)
    np.testing.assert_allclose(sample[0], _rotation(20), atol=1e-6)
    np.testing.assert_allclose(sample[2], _rotation(-20), atol=1e-6)
    np.testing.assert_allclose(sample[1, :, :3] @ sample[2, :, :3], np.eye(3), atol=1e-6)
    assert np.frombuffer(packed["SSMTBoneMatrixLayerControl.buf"], "<f4").size == 8

    ini = tmp_path / "model.ini"
    ini.write_text(INI, encoding="utf-8")
    playback.export_clip(ini, None, None, clip_a, rig_layers=(a, b))
    result = ini.read_text(encoding="utf-8")
    assert "global $play_a = 1" in result and "global $play_b = 0" in result
    assert "z43 = $frame_a - (0)" in result
    assert "z43 = $frame_b - (0)" in result
    assert "[KeySSMTBoneMatrixLayer0]\nkey = K\ntype = cycle\n$play_a = 0,1" in result
    assert "CommandListSSMTBoneMatrixUpdateLayers" in result
    playback.export_clip(ini, None, None, clip_a, rig_layers=(a, b))
    assert ini.read_text(encoding="utf-8") == result


@pytest.mark.parametrize("palette_rows", [15, 30])
def test_extended_slots_expand_only_private_palette_and_keep_native_fallback(tmp_path, palette_rows):
    asset = INI.replace("array = 15", f"array = {palette_rows}").replace(
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]",
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]\nfilename = Meshes/private.buf",
    )
    layout = {"stride": 32, "elements": [
        {"semantic": "BLENDWEIGHT", "index": 0, "format": "R32G32B32A32_FLOAT", "byte_width": 16, "offset": 0},
        {"semantic": "BLENDINDICES", "index": 0, "format": "R32G32B32A32_UINT", "byte_width": 16, "offset": 16},
    ]}
    asset = asset.replace("filename = Meshes/private.buf", "filename = Meshes/private.buf\n"
                          "; SSMT private blend layout " + json.dumps(layout))
    if palette_rows > 15:
        asset = asset.replace("; SSMT private blend layout", "; SSMT native bone slot count = 5\n; SSMT private blend layout")
    asset += "\n[Resource95de0d39Blend]\nfilename = Meshes/native.buf\n"
    asset += "\n[ResourceZZSkinBlend_95de0d39]\nfilename = ./Meshes/native.buf\n"
    (tmp_path / "Meshes").mkdir()
    data = struct.pack("<4f4I", 0.25, 0.75, 0.0, 0.0, 4, 6, 0, 0) * 3
    for fname in ("native", "private"):
        (tmp_path / "Meshes" / f"{fname}.buf").write_bytes(data)
    ini = tmp_path / "extended.ini"
    ini.write_text(asset, encoding="utf-8")
    extended = _translated_clip([5, 6], [(0, 0, 1), (0, 1, 0)])
    layer = layered.BoneMatrixLayer(extended, {5: 3, 6: 5}, {}, "$active", "$frame", False, 0)
    playback.export_clip(ini, None, None, extended, rig_layers=(layer,))
    written = ini.read_text(encoding="utf-8")
    native = written.split(f"[{PALETTE}]", 1)[1].split("[", 1)[0]
    resolved = written.split("[ResourceSSMTBoneMatrixRender0ResolvedPalette]", 1)[1].split("[", 1)[0]
    assert f"array = {palette_rows}" in native and "array = 21" in resolved
    assert "data = 2 1 0 5" in written and "cs-t104 = ref ResourceSSMTBoneMatrixLayerFallback" in written
    assert written.count("\nfilename = res/SSMTBoneMatrixNativeBlend_95de0d39.buf\n") == 2
    for part in ("native", "private"):
        assert (tmp_path / "Meshes" / f"{part}.buf").read_bytes() == data
    native_blend = (tmp_path / "res/SSMTBoneMatrixNativeBlend_95de0d39.buf").read_bytes()
    assert native_blend == struct.pack("<4f4I", 0.25, 0.75, 0.0, 0.0, 4, 3, 0, 0) * 3
    np.testing.assert_array_equal(
        np.fromfile(tmp_path / "res/SSMTBoneMatrixLayerFallback.buf", "<u4"), [3, 3],
    )
    playback.export_clip(ini, None, None, extended, rig_layers=(layer,))
    assert ini.read_text(encoding="utf-8") == written

    smaller_pool = tmp_path / "smaller-pool.ini"
    smaller_pool.write_text(
        asset.replace(f"array = {palette_rows}", "array = 9") + "\n[ResourceZZMergedSkeleton_G1_s1]\narray = 15\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="此绘制骨骼池之外"):
        playback.export_clip(smaller_pool, None, None, extended, rig_layers=(layer,))

    with pytest.raises(ValueError, match="缺少已挂接的新增骨骼"):
        playback.export_cb1_snapshot(ini, playback.snapshot_settings("freeze", "B"))
    assert ini.read_text(encoding="utf-8") == written
    for part in ("native", "private"):
        (tmp_path / "Meshes" / f"{part}.buf").write_bytes(native_blend)
    playback.export_cb1_snapshot(ini, playback.snapshot_settings("freeze", "B"))
    snapshot = ini.read_text(encoding="utf-8")
    assert "\nfilename = Meshes/native.buf\n" in snapshot
    assert "\nfilename = ./Meshes/native.buf\n" in snapshot


def test_extension_coverage_ignores_gaps_above_original_range_and_validates_parent():
    clip = playback.BoneMatrixClip((0, 1, 4), 0, 0, 1, bytes(3 * 48), (0, 0, 1))
    layer = layered.BoneMatrixLayer(clip, {4: 1}, {}, "$active", "$frame", True, 0)
    packed = layered.pack_layers((layer,), 2, clip)
    assert packed.capacity == 5 and packed.coverage == ((0,),)
    assert packed.custom_fallback == (0xffffffff, 0xffffffff, 1)
    invalid = layered.BoneMatrixLayer(clip, {4: 3}, {}, "$active", "$frame", True, 0)
    with pytest.raises(ValueError, match="没有定义的骨骼 3"):
        layered.pack_layers((invalid,), 2, clip)
    unattached = layered.BoneMatrixLayer(clip, {}, {}, "$active", "$frame", True, 0)
    with pytest.raises(ValueError, match="新增骨骼 4 需要通过父骨链挂接"):
        layered.pack_layers((unattached,), 2, clip)


def test_native_slot_keeps_the_game_matrix_and_still_anchors_children():
    clip = playback.BoneMatrixClip((0, 1, 4), 0, 0, 1, bytes(3 * 48), (0, 0, 1),
                                   native_slots=frozenset({1}))
    layer = layered.BoneMatrixLayer(clip, {4: 1}, {}, "$active", "$frame", True, 0)
    packed = layered.pack_layers((layer,), 2, clip)
    candidates = dict(packed.assets)["SSMTBoneMatrixLayerCandidates.buf"]
    # Slot 1 stays on the game's own matrix, so it contributes no candidate track;
    # slot 4 is still packed and may anchor on that untouched parent.
    assert np.frombuffer(candidates, "<u4").tolist() == [0, 1]
    ranges = np.frombuffer(dict(packed.assets)["SSMTBoneMatrixLayerRanges.buf"], "<u4").reshape(-1, 2)
    assert ranges[1].tolist() == [1, 0] and ranges[4].tolist() == [1, 1]


def test_physics_runs_after_pose_resolution_and_before_private_skinning(tmp_path):
    def capsule(slot, parent, mode):
        return physics.Capsule(slot, parent, mode, (0, 0, 0), (0, 1, 0), (0, 0, 0),
                               .05, .1, 1., 7., 28., .35, 1.0)

    layer = layered.BoneMatrixLayer(clip(), {2: 0}, {}, "$play", "$frame", False, 5)
    bodies = capsule(0, -1, 1), capsule(2, 0, 2)
    followers = physics.build_followers(bodies, {1: 2, 2: 0}, 5)
    assert followers == (-1, 1, 1, -1, -1)
    settings = physics.BonePhysics(bodies, followers, "$physics", "$debug", "Ctrl Alt P",
                                  "Ctrl Alt O", "Ctrl Alt I", True, True, 1., 8.,
                                  step_hz=180, max_substeps=10, joint_iterations=5)
    path = tmp_path / "physics.ini"
    path.write_text(INI, encoding="utf-8")
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=settings)
    rules = path.read_text(encoding="utf-8")
    shader = rules.split("[CommandListSSMTBoneMatrixSkin0]", 1)[1].split("[", 1)[0]
    assert "$physics != 0 || $debug != 0" in shader
    assert shader.index("ResolveLayers0") < shader.index("run = CustomShaderSSMTBonePhysics0")
    assert shader.index("run = CustomShaderSSMTBonePhysics0") < shader.index("run = CustomShaderSSMTBoneMatrixSkin0")
    render = rules.split("[TextureOverride_Render]", 1)[1].split("[", 1)[0]
    assert render.index("\ndrawindexed =") < render.index("run = CommandListSSMTBonePhysicsPreview0")
    present = rules.split("[Present]", 1)[1].split("[", 1)[0]
    assert "BonePhysicsPreview" not in present
    overlay = rules.split("[CustomShaderSSMTBonePhysicsPreview0]", 1)[1].split("\n[", 1)[0]
    assert "o0 = " not in overlay
    assert "mask[1] = 0" in overlay
    assert "y47 = ($physics != 0)" in rules
    assert "z47 = 0" in rules
    assert "x48 = 180" in rules and "y48 = 10" in rules and "z48 = 5" in rules
    assert "w48 = 27148" in rules and "w48 = $ssmt_bm_physics_w48" in rules
    assert (tmp_path / "res/SSMTBonePhysicsStateInit.buf").stat().st_size == settings.state_rows * 16
    assert "cs-t99 = ref ResourceSSMTBonePhysicsAirDrag" in rules
    assert "cs-t99 = ref ResourceSSMTBoneMatrixRenderSavedt99" in rules
    assert "w47 = 27149" in rules
    air_drag = np.fromfile(tmp_path / "res/SSMTBonePhysicsAirDrag.buf", "<f4")
    np.testing.assert_allclose(air_drag, [body.air_drag for body in bodies])
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=settings)
    assert path.read_text(encoding="utf-8") == rules
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,),
                         physics=replace(settings, use_substeps=False, frame_steps=2))
    fixed_frame = path.read_text(encoding="utf-8")
    assert "x48 = 0" in fixed_frame and "y48 = -2" in fixed_frame
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=replace(
        settings, use_substeps=False, frame_steps=5, joint_iterations=1, joints_per_frame=True,
    ))
    frame_joints = path.read_text(encoding="utf-8")
    assert "y48 = -5" in frame_joints and "z48 = -1" in frame_joints
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=replace(settings, adaptive_substeps=True))
    assert "x48 = -180" in path.read_text(encoding="utf-8")
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,))
    assert "CommandListSSMTBonePhysics" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("weight, expect_physics", [(0., False), (.5, True), (None, True)])
def test_physics_skips_draws_with_verified_unaffected_weights(tmp_path, weight, expect_physics):
    source = INI.replace(
        "[ResourceSSMTBoneMatrixBindPosition_95de0d39]\ntype = StructuredBuffer\narray = 3",
        "[ResourceSSMTBoneMatrixBindPosition_95de0d39]\ntype = StructuredBuffer\narray = 4",
    ).replace(
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]\ntype = StructuredBuffer\narray = 3",
        "[ResourceSSMTBoneMatrixBindBlend_95de0d39]\ntype = StructuredBuffer\narray = 4\nfilename = reference-blend.buf",
    ) + f"""
[TextureOverride_DeformOther]
$zz_ms_occ_1 = 1
if $zz_ms_occ_1 == 1
    ResourceZZPalette_e35322ac_s1 = copy vs-t0 unless_null
endif
vs-t0 = {PALETTE}

[ResourceSSMTBoneMatrixBindPosition_e35322ac]
type = StructuredBuffer
array = 3
[ResourceSSMTBoneMatrixBindBlend_e35322ac]
type = StructuredBuffer
array = 3
"""
    (tmp_path / "reference-blend.buf").write_bytes(struct.pack("<4f4I", 1., 0., 0., 0., 0, 2, 0, 0) * 4)
    if weight is not None:
        source += "filename = other-blend.buf\n"
        (tmp_path / "other-blend.buf").write_bytes(
            struct.pack("<4f4I", 1. - weight, weight, 0., 0., 0, 1, 2, 0) * 3,
        )
    settings = physics.BonePhysics(
        (physics.Capsule(2, -1, 2, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                         .05, .1, 1., 7., 28., .35, 1.),),
        (-1, 0, 0, -1, -1), "$physics", "$debug", "", "", "", True, True, 1., 8.,
    )
    layer = layered.BoneMatrixLayer(clip(), {2: 0}, {}, "$play", "$frame", True, 5)
    path = tmp_path / "model.ini"
    path.write_text(source, encoding="utf-8")
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=settings)
    rules = path.read_text(encoding="utf-8")
    assert "[CustomShaderSSMTBonePhysics0]" in rules
    assert "[CommandListSSMTBonePhysicsPreview0]" in rules
    assert ("[CustomShaderSSMTBonePhysics1]" in rules) == expect_physics
    assert "[CustomShaderSSMTBoneMatrixSkin1]" in rules
    other = rules.split("[TextureOverride_OtherCostume]", 1)[1].split(f"[{PALETTE}]", 1)[0]
    assert "$physics != 0" in other
    assert ("ResourceSSMTBoneMatrixRender1ObjectCB = copy vs-cb1" in other) == expect_physics


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_substep_budget_can_cover_slow_render_frames():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    body = physics.Capsule(0, -1, 2, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                           .04, .1, .4, 3., 0., .3, 1.)

    def fall(render_hz, max_substeps):
        settings = physics.BonePhysics((body,), (0,), "$physics", "$debug", "", "", "",
                                       True, False, 1., 0., max_substeps=max_substeps)
        solver = renderer.PreviewSolver(settings)
        source = np.eye(4, dtype="<f4")[None, :3].copy()
        try:
            for frame in range(render_hz // 5 + 1):
                result = solver.step(source, frame / render_hz, frame, 0, 1., 0.)
            return float(result[0, 2, 3])
        finally:
            solver.close()

    regular = fall(60, 8)
    slow_with_budget = fall(20, 8)
    slow_with_legacy_limit = fall(20, 4)
    assert regular < -.1
    assert abs(regular - slow_with_budget) < 2e-5
    assert abs(regular - slow_with_legacy_limit) > .04


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("frame_steps", (1, 2))
def test_fixed_frame_steps_integrate_the_actual_frame_duration(frame_steps):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    body = physics.Capsule(0, -1, 2, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                           .04, .1, .4, 0., 0., .3, 1.)
    settings = physics.BonePhysics((body,), (0,), "$physics", "$debug", "", "", "",
                                    True, False, 1., 0., use_substeps=False, frame_steps=frame_steps)
    source = np.eye(4, dtype="<f4")[None, :3].copy()
    solver = renderer.PreviewSolver(settings)
    try:
        solver.step(source, 0., 0, 0, 1., 0.)
        elapsed = .035
        result = solver.step(source, elapsed, 1, 0, 1., 0.)
        expected = -9.81 * elapsed ** 2 * (frame_steps + 1) / (2 * frame_steps)
        np.testing.assert_allclose(result[0, 2, 3], expected, atol=2e-6)
        repeated = solver.step(source, elapsed, 1, 0, 1., 0.)
        np.testing.assert_array_equal(repeated, result)
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_adaptive_substeps_keep_one_step_until_the_attachment_settles():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    arm = physics.Capsule(1, 0, 2, (.2, 0., 0.), (1., 0., 0.), (0., 0., 0.),
                          .04, .14, .3, 3., 8., .3, 1.2, pin_translation=True)
    settings = physics.BonePhysics((anchor, arm), (-1, 1), "$physics", "$debug", "", "", "",
                                    True, False, .8, 0., adaptive_substeps=True)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    size = settings.state_rows * 16
    staging = solver._buffer(None, size=size, usage=3, access=0x20000)

    def sample(frame):
        solver.step(source, frame / 60, frame, 0, .8, 0.)
        renderer._call(solver.context, 47, None, (renderer.P, renderer.P), staging, solver.state)
        mapped = renderer.Mapping()
        renderer._check(renderer._call(
            solver.context, 14, renderer.HR,
            (renderer.P, renderer.U, renderer.U, renderer.U, renderer.P),
            staging, 0, 1, 0, renderer.ct.byref(mapped),
        ))
        try:
            state = np.frombuffer(renderer.ct.string_at(mapped.pointer, size), "<f4").reshape(-1, 4)
        finally:
            renderer._call(solver.context, 15, None, (renderer.P, renderer.U), staging, 0)
        reset, _, _, steps = state[2 + 6 * len(settings.capsules)]
        assert reset == float(frame == 0)
        return int(steps), int(state[-2, 0])

    try:
        sample(0)
        assert sample(1) == (2, 0)
        for frame in range(2, 8):
            source[:, 0, 3] += .025
            assert sample(frame) == (1, 1)
        for frame in range(8, 16):
            assert sample(frame) == (1, 1)
        for frame in range(16, 25):
            result = sample(frame)
        assert result == (2, 0)
        angle = .12
        source[:, :, :3] = ((np.cos(angle), -np.sin(angle), 0.),
                           (np.sin(angle), np.cos(angle), 0.), (0., 0., 1.))
        assert sample(25) == (1, 1)
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("joints_per_frame, expected_passes", ((True, 1), (False, 5)))
def test_joint_schedule_counts_passes_across_five_collision_steps(joints_per_frame, expected_passes):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    arm = physics.Capsule(1, 0, 2, (.2, 0., 0.), (1., 0., 0.), (0., 0., 0.),
                          .04, .14, .3, 3., 8., .3, 1.2, pin_translation=True)
    settings = physics.BonePhysics(
        (anchor, arm), (-1, 1), "$physics", "$debug", "", "", "", True, False, .8, 0.,
        joint_iterations=1, use_substeps=False, frame_steps=5, joints_per_frame=joints_per_frame,
    )
    solver = renderer.PreviewSolver(settings)
    try:
        source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
        solver.step(source, 0., 0, 0, .8, 0.)
        source[:, 0, 3] = .12
        result = solver.step(source, 1. / 30, 1, 0, .8, 0.)
        np.testing.assert_allclose(result[1, :, 3], source[0, :, 3], atol=2e-6)
        size = settings.state_rows * 16
        staging = solver._buffer(None, size=size, usage=3, access=0x20000)
        renderer._call(solver.context, 47, None, (renderer.P, renderer.P), staging, solver.state)
        mapped = renderer.Mapping()
        renderer._check(renderer._call(
            solver.context, 14, renderer.HR,
            (renderer.P, renderer.U, renderer.U, renderer.U, renderer.P),
            staging, 0, 1, 0, renderer.ct.byref(mapped),
        ))
        try:
            state = np.frombuffer(renderer.ct.string_at(mapped.pointer, size), "<f4").reshape(-1, 4)
        finally:
            renderer._call(solver.context, 15, None, (renderer.P, renderer.U), staging, 0)
        assert state[2 + 6 * len(settings.capsules), 3] == 5
        assert state[-1, 0] == expected_passes
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_three_layer_field_fades_between_rigid_and_collision_capsules():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")

    def capsule(slot, mode):
        return physics.Capsule(slot, -1, mode, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                               .1, .08, .4, 4., 0., .3, 1.2)

    capsules = capsule(0, 1), capsule(1, 2)
    settings = physics.BonePhysics(capsules, physics.build_followers(capsules, {}, 2),
                                   "$physics", "$debug", "", "", "", True, False, 0., 8.)

    def separation_change(distance):
        source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
        source[0, 0, 3] = -distance
        solver = renderer.PreviewSolver(settings)
        try:
            solver.step(source, 0., 0, 0, 0., 8.)
            posed = solver.step(source, 1. / 60, 1, 0, 0., 8.)
            return float(posed[1, 0, 3] - posed[0, 0, 3] - distance)
        finally:
            solver.close()

    assert abs(separation_change(.205)) < 2e-6
    edge = separation_change(.197)
    middle = separation_change(.175)
    assert middle > edge * 3 > 0.0
    assert abs(separation_change(.14)) < 2e-6


@pytest.fixture(scope="module")
def contact_solver():
    if sys.platform != "win32":
        pytest.skip("Uses the DX11 WARP preview solver")
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    # Share the compiled shader and device across cases, keeping simulation state private.
    backend = renderer._PreviewBackend()
    return lambda settings: renderer.PreviewSolver(settings, backend=backend)


@pytest.mark.parametrize("shape, fps, substeps, mass", [
    ("box", 120, True, .1), ("box", 60, False, .1), ("capsule", 60, False, .01),
])
def test_resting_capsule_settles_and_releases_when_support_moves_away(contact_solver, shape, fps, substeps, mass):
    support = physics.Capsule(0, -1, 1, (0., 0., -.1), (0., 1., 0.), (0., 0., 0.),
                              .1, .06, 1., 0., 0., .35, 1.)
    body = physics.Capsule(1, -1, 2, (0., 0., .024), (0., 1., 0.), (0., 0., .024),
                           .025, .035, mass, 7., 28., .35, 1.)
    if shape == "box":
        # A tiny tilt used to alternate the torque between the two ends every step.
        surface = physics.RoundedBox((.2, .1, .2), (1., 0., 0.), .01)
        support = replace(support, box=surface, radius=.2, half_segment=0., axis=(0., 0., 1.))
        body = replace(body, axis=(0., np.cos(.06), np.sin(.06)), center=(0., 0., .026), head=(0., 0., .026))
    settings = physics.BonePhysics((support, body), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 1., 8., use_substeps=substeps)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = contact_solver(settings)
    try:
        def pose(frame):
            return solver.step(source, frame / fps, frame, 0, 1., 8.)[1]

        poses = np.array([pose(i) for i in range(3 * fps)])
        assert np.isfinite(poses).all()
        # Sample each physics step, since two alternating poses can alias at half rate.
        tail = poses[-fps:]
        centers = tail @ np.r_[body.center, 1.]
        assert .01 < centers[:, 2].min() and centers[:, 2].max() < .026
        assert np.ptp(tail[:, :, :3], axis=0).max() < 1e-3
        assert np.ptp(centers, axis=0).max() < 1e-4
        source[0, 2, 3] = -.2
        for frame in range(3 * fps, 3 * fps + fps // 10):
            released = pose(frame) @ np.r_[body.center, 1.]
        assert released[2] < centers[-1, 2] - .02
    finally:
        solver.close()


def test_static_friction_matches_moving_surface_at_contact_point(contact_solver):
    surface = physics.RoundedBox((.05, .05, .05), (1., 0., 0.), .005)
    floor = physics.Capsule(0, -1, 1, (0., 0., -.05), (0., 0., 1.), (0., 0., 0.),
                            .05, 0., 1., 0., 0., 1., 1., box=surface)
    ball = physics.Capsule(1, -1, 2, (0., 0., .02), (0., 1., 0.), (0., 0., .02),
                           .025, 0., .1, 0., 0., 1., 1.)
    settings = physics.BonePhysics((floor, ball), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 8.)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = contact_solver(settings)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        source[0, 0, 3] = .0002
        posed = solver.step(source, 1 / 120, 1, 0, 0., 8.)
        # The impulse acts halfway between the two overlapping surfaces.
        contact = np.array([0., 0., (.02 - ball.radius) / 2, 1.])
        np.testing.assert_allclose(posed[1, 0] @ contact, source[0, 0, 3], atol=1e-6)
    finally:
        solver.close()


def test_restitution_only_changes_fast_impacts(contact_solver):
    bodies = tuple(physics.Capsule(slot, -1, mode, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                                   .025, 0., .1, 0., 0., 0., 1.) for slot, mode in ((0, 1), (1, 2)))
    speeds = []
    for bounce in (0., .8):
        pair = tuple(replace(body, restitution=bounce) for body in bodies)
        settings = physics.BonePhysics(pair, (-1, 1), "$physics", "$debug", "", "", "", True, False, 0., 8.)
        solver = contact_solver(settings)
        source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
        try:
            for reset, approach in enumerate((.1, 1.)):
                source[0, 0, 3] = -.049 - approach / 120
                solver.step(source, 0., 0, reset, 0., 8.)
                source[0, 0, 3] = -.049
                speeds.append(solver.step(source, 1 / 120, 1, reset, 0., 8.)[1, 0, 3] * 120)
        finally:
            solver.close()
    slow, fast, slow_elastic, fast_elastic = speeds
    assert slow > 0. and slow_elastic == pytest.approx(slow, abs=1e-6)
    np.testing.assert_allclose([fast, fast_elastic], [1., 1.8], atol=1e-5)


def test_resting_contact_sleeps_and_wakes_on_any_input_change(contact_solver):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    # A flat support keeps the body from rolling off between wake-up checks.
    surface = physics.RoundedBox((.2, .1, .2), (1., 0., 0.), .01)
    support = physics.Capsule(0, -1, 1, (0., 0., -.1), (0., 0., 1.), (0., 0., 0.),
                              .2, 0., 1., 0., 0., .35, 1., box=surface)
    body = physics.Capsule(1, -1, 2, (0., 0., .024), (0., 1., 0.), (0., 0., .024),
                           .025, .035, .1, 7., 28., .35, 1.)
    settings = physics.BonePhysics((support, body), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 1., 8.)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = contact_solver(settings)
    size = settings.state_rows * 16
    staging = solver._buffer(None, size=size, usage=3, access=0x20000)

    def steps():
        renderer._call(solver.context, 47, None, (renderer.P, renderer.P), staging, solver.state)
        mapped = renderer.Mapping()
        renderer._check(renderer._call(solver.context, 14, renderer.HR,
                                       (renderer.P, renderer.U, renderer.U, renderer.U, renderer.P),
                                       staging, 0, 1, 0, renderer.ct.byref(mapped)))
        try:
            state = np.frombuffer(renderer.ct.string_at(mapped.pointer, size), "<f4").reshape(-1, 4)
            return state[2 + 6 * len(settings.capsules), 3]
        finally:
            renderer._call(solver.context, 15, None, (renderer.P, renderer.U), staging, 0)

    try:
        frame = 0
        gravity, force = 1., 8.
        for change in ("rotation", "gravity", "strength", "translation"):
            for _ in range(180):
                settled = solver.step(source, frame / 60, frame, 0, gravity, force)
                frame += 1
            assert steps() == 0, change
            if change == "rotation":
                source[1] = _rotation(.1)  # The motion reference itself stays fixed.
            elif change == "gravity":
                gravity = .8
            elif change == "strength":
                force = 6.
            else:
                source[0, 2, 3] = -.2
            awake = solver.step(source, frame / 60, frame, 0, gravity, force)
            frame += 1
            assert steps() == 2, change
        assert awake[1, 2, 3] < settled[1, 2, 3] - .001
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_overlapping_rigid_capsules_do_not_repel_each_other():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    bodies = tuple(physics.Capsule(slot, -1, 2, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                                   .1, .08, .4, 4., 0., .3, 1.2) for slot in range(2))
    settings = physics.BonePhysics(bodies, (0, 1), "$physics", "$debug", "", "", "", True, False, 0., 8.)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    source[0, 0, 3] = -.175
    solver = renderer.PreviewSolver(settings)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        np.testing.assert_allclose(solver.step(source, 1 / 60, 1, 0, 0., 8.), source, atol=2e-6)
    finally:
        solver.close()


@pytest.mark.parametrize("ordinary, self_flags, repel_self", [
    (True, None, True),
    (False, (True, True), False),
    (True, (True, False), True),
    (True, (False, True), True),
    (True, (True, True), False),
])
def test_deep_self_contact_is_independent_of_external_contact(contact_solver, ordinary, self_flags, repel_self):
    # The middle dynamic body touches a fixed collider on X and a listed
    # dynamic partner on Y. Both contacts start inside the deep zone.
    fixed = physics.Capsule(0, -1, 1, (-.06, 0., 0.), (0., 0., 1.), (0., 0., 0.),
                            .05, 0., 1., 0., 0., 0., 1.)
    middle = replace(fixed, slot=1, mode=2, center=(0., 0., 0.), allow_deep_overlap=ordinary)
    other = replace(middle, slot=2, center=(0., .06, 0.), collision_layers=1, group_layers=2)
    middle = replace(middle, collision_layers=3)
    fixed = replace(fixed, collision_layers=1)
    if self_flags is not None:
        middle = replace(middle, allow_self_deep_overlap=self_flags[0])
        other = replace(other, allow_self_deep_overlap=self_flags[1])
    settings = physics.BonePhysics((fixed, middle, other), (-1, 1, 2), "$physics", "$debug", "", "", "",
                                   True, False, 0., 8., self_collision_slots=(1, 2))
    solver = contact_solver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 3, axis=0)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        posed = solver.step(source, 1 / 120, 1, 0, 0., 8.)
        assert (posed[1, 0, 3] > 1e-5) == (not ordinary)
        assert (posed[1, 1, 3] < -1e-5) == repel_self
        assert (posed[2, 1, 3] > 1e-5) == repel_self
    finally:
        solver.close()


def test_spring_export_visits_parents_first_without_renumbering_bodies(tmp_path):
    base = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., -1.), (0., 0., 0.),
                           0., 0., 0., 0., 0., 0., 0.)
    parent = replace(base, slot=2, parent=0, mode=2, center=(0., 0., -.05), radius=.02, mass=.1)
    child = replace(parent, slot=1, parent=2, center=(0., 0., -.15), head=(0., 0., -.1))
    settings = physics.BonePhysics(
        (child, parent, base), (-1, 0, 1, -1, -1), "$physics", "$debug", "", "", "", True, False, 1., 8.,
        joint_iterations=12, joints_per_frame=True, adaptive_substeps=True, spring_bones=True,
        soft_links=(physics.SoftLink(1, 2, 140., 7.),),
    )
    assert settings.solver_params == (120, 8, 1, physics.SOLVER_PARAMS_TAG)
    layer = layered.BoneMatrixLayer(clip(), {2: 0}, {}, "$play", "$frame", False, 5)
    path = tmp_path / "physics.ini"
    path.write_text(INI, encoding="utf-8")
    playback.export_clip(path, None, None, clip(), rig_layers=(layer,), physics=settings)
    assert "cs-t108 = ref ResourceSSMTBonePhysicsJointOptions" in path.read_text(encoding="utf-8")
    res = tmp_path / "res"
    rows = np.fromfile(res / "SSMTBonePhysicsJointOptions.buf", "<f4").reshape(-1, 4)
    np.testing.assert_array_equal(rows[4:14:4, 3], (2, 1, 0))
    np.testing.assert_array_equal(rows[14, :2], (0, 1))
    np.testing.assert_array_equal(np.fromfile(res / "SSMTBonePhysicsFollowers.buf", "<i4"), settings.followers)
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    shader = (res / physics.SHADER).read_bytes()
    assert shader == renderer._shader_source(settings.assets())
    assert b"#define SSMT_PHYSICS_SPRING 1" in shader
    assert b"#define SSMT_PHYSICS_CAPSULES_ONLY 1" in shader
    box = physics.RoundedBox((.1, .1, .1), (1., 0., 0.), .01)
    mixed = replace(settings, capsules=(child, replace(parent, box=box), base))
    assert b"#define SSMT_PHYSICS_CAPSULES_ONLY" not in renderer._shader_source(mixed.assets())
    with pytest.raises(ValueError, match="循环"):
        replace(settings, capsules=(child, replace(parent, parent=1), base)).assets()


def test_spring_chain_tracks_animation_above_solver_frequency(contact_solver):
    root = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., -1.), (0., 0., 0.),
                           0., 0., 0., 0., 0., 0., 0.)
    bodies = tuple(physics.Capsule(
        i, i-1, 2, (0., 0., -.12 * (i-.5)), root.axis, (0., 0., -.12 * (i-1)),
        .025, .035, .1, 7., 28., .35, np.pi / 3,
    ) for i in range(5, 0, -1)) + (root,)
    cfg = physics.BonePhysics(bodies, physics.build_followers(bodies, {}, 6), "$p", "$d", "", "", "",
                              True, False, 1., 8., spring_bones=True)
    solver = contact_solver(cfg)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 6, axis=0)
    heads = np.array([(*body.head, 1.) for body in reversed(bodies[:-1])])
    sequence = []
    try:
        for frame in range(433):
            source[:, 0, 3] = 1.5 * frame / 144
            sequence.append(solver.step(source, frame / 144, frame, 0, 1., 8.))
        repeated = solver.step(source, 3., 432, 0, 1., 8.)
        np.testing.assert_array_equal(repeated, sequence[-1])
        reset = solver.step(source, 3., 433, 1, 1., 8.)
        np.testing.assert_allclose(reset, source, atol=1e-6)
    finally:
        solver.close()
    matrices = np.stack(sequence)
    gap = (matrices[:, 1:] - matrices[:, :-1]) @ heads[..., None]
    assert np.max(np.abs(gap)) < 3e-6
    tip = (matrices[:, 5] - matrices[:, 0]) @ (0., 0., -.6, 1.)
    assert np.max(np.abs(tip[:72, 0])) > .03
    assert np.ptp(tip[-144:, 0]) < .002


@pytest.mark.parametrize("motion, max_length_error, max_overlap", [
    ("walk", .026, .003),
    ("high_step", .075, .013),
    ("turn", .060, .016),
    ("stop", .098, .016),
])
def test_spring_skirt_keeps_closed_rings_clear_of_walking_legs(contact_solver, motion, max_length_error, max_overlap):
    # 12 chains, four levels, a link across every seam including the last.
    count, levels = 12, 4
    waist = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., -1.), (0., 0., 0.),
                            0., 0., .1, 7., 28., .35, np.pi / 3, allow_deep_overlap=False)
    actors = [waist]
    for center, radius, half in (
        ((0., 0., -.055), .142, .032), ((0., 0., .15), .13, .08),
        ((-.082, 0., -.255), .087, .18), ((.082, 0., -.255), .087, .18),
    ):
        actors.append(replace(waist, slot=len(actors), mode=1, center=center, head=center,
                              radius=radius, half_segment=half))
    links = []
    for chain in range(count):
        theta = 2 * np.pi * chain / count
        radial = np.array([np.cos(theta), np.sin(theta), 0.])
        axis = .12 * radial - (0., 0., np.sqrt(1. - .12 ** 2))
        for level in range(levels):
            slot = len(actors)
            head = .184 * radial + .105 * level * axis
            actors.append(replace(waist, slot=slot, mode=2, axis=tuple(axis), head=tuple(head),
                                  center=tuple(head + .0525 * axis), radius=.024, half_segment=.0285,
                                  parent=slot - 1 if level else 0))
            neighbor = 5 + (chain + 1) % count * levels + level
            links.append(physics.SoftLink(slot, neighbor, 140., 7.))
    cfg = physics.BonePhysics(tuple(actors), physics.build_followers(actors, {}, len(actors)),
                              "$p", "$d", "", "", "", True, False, 1., 8.,
                              soft_links=tuple(links), spring_bones=True)
    options = np.frombuffer(cfg.assets()[-1][1], "<f4").reshape(-1, 4)
    link_start = 2 + 4 * len(actors)
    np.testing.assert_array_equal(options[link_start + 1, 1:3], (0, 0))
    np.testing.assert_array_equal(options[link_start + 3, 1:3], (6, 10))
    solver = contact_solver(cfg)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], len(actors), axis=0)
    sequence = []
    try:
        for frame in range(241 if motion == "walk" else 121):
            t = frame / 60.
            phase = t * {"walk": 1., "high_step": 1., "turn": 1.6, "stop": 1.75}[motion]
            swing = .62 * np.sin(2 * np.pi * phase) * min(5 * phase, 1.) if phase < 2. else 0.
            angles = swing, -swing
            if motion == "high_step":
                # Raise one thigh by 66 degrees, hold briefly, then lower it.
                lift = np.clip(min(t / .27, (.66 - t) / .22), 0., 1.)
                swing = 1.15 * (.5 - .5 * np.cos(np.pi * lift))
                angles = swing, -.25 * swing
            for slot, angle in zip((3, 4), angles):
                c, s = np.cos(angle), np.sin(angle)
                hip = np.array([actors[slot].center[0], 0., -.075])
                rotation = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
                source[slot, :, :3] = rotation
                source[slot, :, 3] = hip - rotation @ hip
            if motion == "turn":
                yaw = np.pi * np.clip((t - .15) / .34, 0., 1.)
                c, s = np.cos(yaw), np.sin(yaw)
                transform = np.array(((c, -s, 0.), (s, c, 0.), (0., 0., 1.)))
                inputs = transform @ source
            else:
                inputs = source
                if motion == "stop":
                    inputs = source.copy()
                    inputs[:, 1, 3] += min(.77, t) * 2.75
            sequence.append(solver.step(inputs, t, frame, 0, 1., 8.))
    finally:
        solver.close()
    poses = np.stack(sequence)
    assert np.isfinite(poses).all()
    centers = np.array([(*body.center, 1.) for body in actors])
    world = (poses @ centers[..., None])[..., 0]
    cloth = world[:, 5:].reshape(len(sequence), count, levels, 3)
    assert np.max(np.abs(cloth[:120] - cloth[0])) > .04
    if motion == "walk":
        assert np.max(np.ptp(cloth[-60:], axis=0)) < .003
    lengths = np.linalg.norm(cloth - np.roll(cloth, 1, axis=1), axis=-1)
    assert np.max(np.abs(lengths - lengths[0])) < max_length_error

    # Project samples on each skirt segment onto the inner capsule axes.
    spans = np.array([np.array(body.axis) * body.half_segment for body in actors])
    edges = (poses[..., :3] @ spans[..., None])[..., 0]
    inner = edges[:, None, 1:5]
    radii = np.array([body.radius for body in actors[1:5]]) + .024
    for fraction in np.linspace(-1., 1., 9):
        sample = world[:, 5:] + fraction * edges[:, 5:]
        offset = sample[:, :, None] - world[:, None, 1:5]
        along = np.sum(offset * inner, axis=-1) / np.sum(inner ** 2, axis=-1)
        gap = offset - inner * np.clip(along, -1., 1.)[..., None]
        assert np.max(radii - np.linalg.norm(gap, axis=-1)) < max_overlap


def test_selected_soft_links_follow_spatial_order():
    ids = [0, 7, 5, 1, 6, 9, 3]
    points = {slot: (np.cos(t), .8 * np.sin(t), 1.5 * np.sin(t) + .01 * np.cos(3 * t))
              for slot, t in zip(ids, np.linspace(0., 2 * np.pi, len(ids), endpoint=False))}
    expected = set(zip(ids, ids[1:] + ids[:1]))
    ring = physics.soft_link_path(points, closed=True)
    assert {frozenset(edge) for edge in ring} == {frozenset(edge) for edge in expected}
    assert physics.soft_link_path(dict(reversed(points.items())), closed=True) == ring
    row = {slot: (1., 0., float(i)) for i, slot in enumerate(ids)}
    chain = physics.soft_link_path(row, closed=False)
    assert len(chain) == len(ids) - 1
    assert all(abs(ids.index(a) - ids.index(b)) == 1 for a, b in chain)
    with pytest.raises(ValueError, match="环绕"):
        physics.soft_link_path(row, closed=True)
    with pytest.raises(ValueError, match="重合"):
        physics.soft_link_path({**points, 11: points[5]}, closed=True)
    with pytest.raises(ValueError, match="3 个"):
        physics.soft_link_path({1: (0, 0, 0), 2: (1, 0, 0)}, closed=True)


def test_soft_link_buffer_uses_bind_length_and_rejects_duplicate_endpoints():
    first = physics.Capsule(3, -1, 2, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                            .04, .08, .1, 5., 0., .3, 1., twist_limit=.2)
    second = replace(first, slot=8, center=(.25, 0., 0.), twist_limit=None)
    link = physics.SoftLink(8, 3, 200., 8.)
    settings = physics.BonePhysics((first, second), (), "$physics", "$debug", "", "", "",
                                   True, False, 1., 0., soft_links=(link,))
    packed = dict(settings.assets())["SSMTBonePhysicsJointOptions.buf"]
    np.testing.assert_allclose(np.frombuffer(packed, "<f4").reshape(-1, 4), [
        (2, 1, 4, 0), (0, 0, 0, 0),
        (.2, 0, 0, 1), (.3, .3, 0, 65535), (0, 0, 0, 0), (0, 0, 0, 0),
        (-1, 0, 0, 1), (.3, .3, 0, 65535), (0, 0, 0, 0), (0, 0, 0, 0),
        (0, 1, .25, 200), (8, 0, 0, 0),
    ])
    with pytest.raises(ValueError, match="重复"):
        replace(settings, soft_links=(link, replace(link, first=3, second=8))).assets()


@pytest.mark.parametrize(("bodies", "links", "prefix"), [
    (30, 24, b""),
    (102, 96, b"#define SSMT_PHYSICS_BODIES 128\n#define SSMT_PHYSICS_LINKS 128\n"),
])
def test_bone_physics_shader_capacity_matches_packed_rig(bodies, links, prefix):
    assets = (
        ("Bodies", bytes(80 * bodies)), ("Followers", b""), ("State", b""), ("AirDrag", b""),
        ("JointOptions", struct.pack("<4f", bodies, links, 4, 0)),
    )
    assert physics.solver_shader_source(b"source", assets) == prefix + b"source"


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_soft_link_transfers_motion_between_separate_bone_chains():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    rigid = physics.Capsule(1, -1, 2, (.2, 0., 0.), (0., 0., 1.), (.2, 0., 0.),
                            .04, .08, .1, 5., 0., .3, 1.)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    settings = physics.BonePhysics((anchor, rigid), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 0., use_substeps=False, frame_steps=2,
                                   joint_iterations=3, joints_per_frame=True)
    for links in ((), (physics.SoftLink(0, 1, 160., 8.),)):
        solver = renderer.PreviewSolver(replace(settings, soft_links=links))
        try:
            source[0, 0, 3] = 0.
            solver.step(source, 0., 0, 0, 0., 0.)
            source[0, 0, 3] = -.12
            result = solver.step(source, 1 / 30, 1, 0, 0., 0.)
            if links:
                assert result[1, 0, 3] < -.01
            else:
                np.testing.assert_allclose(result[1, 0, 3], 0., atol=1e-6)
        finally:
            solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("allow_deep_overlap", [True, False])
def test_skirt_can_keep_contact_active_in_deep_overlap(allow_deep_overlap):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    thigh = physics.Capsule(0, -1, 1, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                            .1, .08, 1., 0., 0., 0., 1.)
    panel = physics.Capsule(1, -1, 2, (.08, 0., 0.), (0., 0., 1.), (.08, 0., 0.),
                            .025, 0., .08, 0., 0., 0., 1., air_drag=0.,
                            box=physics.RoundedBox((.05, .08, .025), (1., 0., 0.), .01),
                            allow_deep_overlap=allow_deep_overlap)
    settings = physics.BonePhysics((thigh, panel), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 6., use_substeps=False)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = renderer.PreviewSolver(settings)
    try:
        solver.step(source, 0., 0, 0, 0., 6.)
        posed = solver.step(source, 1 / 60, 1, 0, 0., 6.)
        shift = ((posed[1] - source[1]) @ np.r_[panel.center, 1.])[0]
        if allow_deep_overlap:
            assert abs(shift) < 1e-6
        else:
            assert .005 < shift < .08
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("offset_x, angle, repel", [(.172, 0, True), (.172, 90, False), (.035, 0, False)])
def test_rounded_box_has_oriented_coverage_and_yields_to_deep_overlap(offset_x, angle, repel):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    box = physics.RoundedBox((.16, .18, .14), (1., 0., 0.), .02)
    collider = physics.Capsule(0, -1, 1, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                               .14, 0., 1., 0., 0., 0., 1., box=box)
    skirt = physics.Capsule(1, -1, 2, (offset_x, .09, 0.), (0., 0., 1.), (offset_x, .09, 0.),
                            .026, .044, .1, 0., 0., 0., 1., air_drag=0.)
    settings = physics.BonePhysics((collider, skirt), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 8., use_substeps=False)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    source[0] = _rotation(angle)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        posed = solver.step(source, 1 / 60, 1, 0, 0., 8.)
        center = np.r_[skirt.center, 1.]
        separation = ((posed[1] - source[1]) @ center)[0]
        assert (separation > 1e-6) == repel
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("collider_box", [None, physics.RoundedBox((.086, .15, .085), (1., 0., 0.), .014)])
@pytest.mark.parametrize("offset, repels", [(.128, True), (.02, False)])
def test_dynamic_rounded_box_contacts_capsules_and_boxes(collider_box, offset, repels):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    collider = physics.Capsule(0, -1, 1, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                               .086, .06, 1., 0., 0., 0., 1., box=collider_box)
    panel = physics.RoundedBox((.05, .08, .024), (1., 0., 0.), .009)
    dynamic = physics.Capsule(1, -1, 2, (offset, .013, 0.), (0., 0., 1.), (offset, .013, 0.),
                              .024, 0., .1, 0., 0., 0., 1., air_drag=0., box=panel)
    settings = physics.BonePhysics((collider, dynamic), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 8., use_substeps=False)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        posed = solver.step(source, 1 / 60, 1, 0, 0., 8.)
        shift = ((posed[1] - source[1]) @ np.r_[dynamic.center, 1.])[0]
        assert np.isfinite(posed).all()
        assert (shift > 1e-6) == repels
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_axial_twist_is_limited_relative_to_the_animated_parent():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    rigid = physics.Capsule(1, 0, 2, (0., 0., -.12), (0., 0., 1.), (0., 0., 0.),
                            .04, .08, .1, 0., 0., .3, 1.5, twist_limit=.18)
    settings = physics.BonePhysics((anchor, rigid), (-1, 1), "$physics", "$debug", "", "", "",
                                   True, False, 0., 0., use_substeps=False)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    try:
        solver.step(source, 0., 0, 0, 0., 0.)
        source[:] = _rotation(60)
        result = solver.step(source, 1 / 60, 1, 0, 0., 0.)
        relative = result[0, :, :3].T @ result[1, :, :3]
        assert abs(np.arctan2(relative[1, 0], relative[0, 0])) <= .18001
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_three_layer_field_resumes_when_a_deep_contact_backs_out():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    bodies = tuple(physics.Capsule(slot, -1, mode, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                                   .1, .08, .4, 4., 0., .3, 1.2) for slot, mode in ((0, 1), (1, 2)))
    settings = physics.BonePhysics(bodies, (-1, 1), "$physics", "$debug", "", "", "", True, False, 0., 8.)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    try:
        solver.step(source, 0., 0, 0, 0., 8.)
        deep = solver.step(source, 1 / 60, 1, 0, 0., 8.)
        np.testing.assert_allclose(deep, source, atol=2e-6)
        source[0, 0, 3] = -.175
        shallow = solver.step(source, 2 / 60, 2, 0, 0., 8.)
        assert shallow[1, 0, 3] > 0.
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_rigid_joint_swings_on_acceleration_and_releases_at_running_speed():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    arm = physics.Capsule(1, 0, 2, (0., 0., -.22), (0., 0., 1.), (0., 0., 0.),
                          .035, .18, .25, 20., 80., .3, 1., air_drag=0.)
    settings = physics.BonePhysics(
        (anchor, arm), (-1, 1), "$physics", "$debug", "", "", "", True, False, 0., 0.,
        joint_iterations=3, use_substeps=False, frame_steps=2, joints_per_frame=True,
    )
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = renderer.PreviewSolver(settings)
    swing = []
    try:
        speed = 6.
        for frame in range(180):
            elapsed = frame / 60.
            source[:, 0, 3] = speed * (elapsed ** 2 if elapsed <= .5 else elapsed - .25)
            posed = solver.step(source, elapsed, frame, 0, 0., 0.)
            swing.append(abs(posed[1, 0, 2]))
        assert max(swing[:45]) > .4
        assert max(swing[-30:]) < .2
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_air_drag_lifts_a_hanging_capsule_at_higher_speed():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    ribbon = physics.Capsule(1, 0, 2, (0., 0., -.22), (0., 0., 1.), (0., 0., 0.),
                             .035, .18, .04, 10., 20., .3, 1.5, air_drag=.6)
    settings = physics.BonePhysics(
        (anchor, ribbon), (-1, 1), "$physics", "$debug", "", "", "", True, False, .45, 0.,
        joint_iterations=3, use_substeps=False, frame_steps=2, joints_per_frame=True,
    )

    def settled_center(speed):
        source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
        solver = renderer.PreviewSolver(settings)
        try:
            for frame in range(180):
                elapsed = frame / 60.
                source[:, 0, 3] = speed * (elapsed ** 2 if elapsed <= .5 else elapsed - .25)
                posed = solver.step(source, elapsed, frame, 0, .45, 0.)
            return (posed[1] - source[1]) @ (*ribbon.center, 1.)
        finally:
            solver.close()

    still, slow, fast = (settled_center(speed) for speed in (0., 1.8, 5.5))
    assert fast[0] < slow[0] < still[0]
    assert fast[2] > slow[2] > still[2]


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_one_joint_pass_corrects_an_off_axis_attachment_error():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    anchor = physics.Capsule(0, -1, 0, (0., 0., 0.), (1., 0., 0.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    arm = physics.Capsule(1, 0, 2, (.12, .04, .03), (1., 0., 0.), (0., 0., 0.),
                          .035, .12, .3, 10., 0., .3, 1.2)
    settings = physics.BonePhysics(
        (anchor, arm), (-1, 1), "$physics", "$debug", "", "", "", True, False, 0., 0.,
        joint_iterations=1, use_substeps=False, frame_steps=2, joints_per_frame=True,
    )
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    solver = renderer.PreviewSolver(settings)
    try:
        solver.step(source, 0., 0, 0, 0., 0.)
        source[:, :, 3] = (.008, .007, .006)
        posed = solver.step(source, 1 / 30, 1, 0, 0., 0.)
        assert np.linalg.norm(posed[1, :, 3] - posed[0, :, 3]) < 1e-4
    finally:
        solver.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
def test_pinned_shoulder_preserves_original_rigid_rotations():
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    parent = physics.Capsule(2, -1, 0, (0., 0., 0.), (0., 0., 1.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    shoulder = physics.Capsule(1, 2, 2, (.29, 0., 0.), (1., 0., 0.), (.16, 0., 0.),
                                .035, .12, .5, 3., 120., .3, 1.)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 3, axis=0)
    results = []
    for pin in (False, True):
        bodies = replace(shoulder, pin_translation=pin), parent
        settings = physics.BonePhysics(bodies, (-1, 0, -1), "$physics", "$debug", "", "", "",
                                        True, False, .45, 0., joint_iterations=1)
        solver = renderer.PreviewSolver(settings)
        try:
            sequence = []
            for frame in range(40):
                source[:, 1, 3] = .060 * min(frame, 30)
                sequence.append(solver.step(source, frame / 60, frame, 0, .45, 0.))
            results.append(np.stack(sequence))
        finally:
            solver.close()

    unpinned, pinned = results
    joint = (.16, 0., 0., 1.)
    assert np.max(np.linalg.norm((unpinned[:, 1] - unpinned[:, 2]) @ joint, axis=-1)) > 1e-4
    np.testing.assert_allclose(pinned[:, 1] @ joint, pinned[:, 2] @ joint, atol=2e-6)
    np.testing.assert_allclose(pinned[..., :3], unpinned[..., :3], atol=2e-6)


@pytest.mark.skipif(sys.platform != "win32", reason="Uses the DX11 WARP preview solver")
@pytest.mark.parametrize("delay", [1 / 60, .22])
def test_physics_keeps_the_pose_across_a_sudden_attachment_move(delay):
    renderer = importlib.import_module(package.__name__ + ".common.zzmi_bone_physics_preview_dx11")
    parent = physics.Capsule(0, -1, 0, (0., 0., 0.), (0., 1., 0.), (0., 0., 0.),
                             0., 0., 0., 0., 0., 0., 0.)
    arm = physics.Capsule(1, 0, 2, (.2, 0., 0.), (1., 0., 0.), (0., 0., 0.),
                          .04, .14, .3, 3., 8., .3, 1.2, pin_translation=True)
    settings = physics.BonePhysics((parent, arm), (-1, 1), "$physics", "$debug", "", "", "",
                                    True, False, .8, 0.)
    solver = renderer.PreviewSolver(settings)
    source = np.repeat(np.eye(4, dtype="<f4")[None, :3], 2, axis=0)
    try:
        for frame in range(40):
            posed = solver.step(source, frame / 60, frame, 0, .8, 0.)
        assert abs(posed[1, 2, 0]) > .1
        source[:, 1, 3] = .96
        moved = solver.step(source, frame / 60 + delay, frame + 1, 0, .8, 0.)
        assert abs(moved[1, 2, 0]) > .08
        np.testing.assert_allclose(moved[1, :, 3], source[0, :, 3], atol=3e-6)
        if delay > .15:
            np.testing.assert_allclose(moved[1, :, :3], posed[1, :, :3], atol=3e-6)
    finally:
        solver.close()

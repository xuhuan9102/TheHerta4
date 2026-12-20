"""CB1 export format, per-draw isolation and re-export compatibility."""

import importlib
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

package = ModuleType("_zzmi_cb1_export_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
snapshot = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_snapshot")
playback = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_playback")
render = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_render_calibration")


def source(draws):
    return (
        "[Constants]\nglobal $show = 1\n[Present]\n$show = 1\n"
        "[TextureOverride_Render]\nhash = 95de0d39\nmatch_first_index = 0\n"
        "match_index_count = 3000\nib = ResourceTriangles\nif $show\n"
        + "".join(f"    drawindexed = 3, {3*i}, 0\n" for i in range(draws))
        + "endif\n[ResourceTriangles]\nfilename = meshes/part.ib\n"
    )


@pytest.mark.parametrize("pooled", [False, True])
def test_snapshot_mode_is_idempotent_and_can_be_switched(tmp_path, pooled):
    ini = tmp_path / "test.ini"
    ini.write_text(source(4), encoding="utf-8")
    config = playback.snapshot_settings("lock", "Ctrl+B", use_pool=pooled)
    playback.export_cb1_snapshot(ini, config)
    first = ini.read_text(encoding="utf-8")
    assert first.count("drawindexed =") == 8  # original markers and live calls
    assert len(re.findall(r"(?m)^\s*drawindexed =", first)) == 4
    assert first.count("vs-cb1 = ref ResourceSSMTBoneMatrixOriginalCB1") == 4
    assert first.count("[KeySSMTBoneMatrixCB1Snapshot]") == 1
    assert first.count("if $ssmt_bm_cb1_capture_frame >= 0") == 1
    assert ("[PoolSSMTBoneMatrixCB1" in first) == pooled
    assert ("$ssmt_bm_cb1_vb_0_0_1 === @vb0" in first) != pooled
    if pooled:
        assert "pool_size = 32" in first
        assert "$PoolSSMTBoneMatrixCB1vb[$ssmt_bm_cb1_index] === @vb0" in first
    playback.export_cb1_snapshot(ini, config)
    assert ini.read_text(encoding="utf-8") == first
    playback.export_cb1_snapshot(ini, playback.snapshot_settings("lock", "Ctrl+B", use_pool=not pooled))
    other = ini.read_text(encoding="utf-8")
    assert ("[PoolSSMTBoneMatrixCB1" in other) != pooled
    assert ("[ResourceSSMTBoneMatrixCB1_0_0_1]" in other) == pooled
    playback.export_cb1_snapshot(ini, config)
    assert ini.read_text(encoding="utf-8") == first


def test_pool_index_is_disjoint_per_site_instance_and_does_not_wrap():
    groups = snapshot.SnapshotSections(playback.snapshot_settings("lock", "", use_pool=True))
    pairs = [(0, 2), (0, 3), (21, 2), (21, 3)]
    for expected, (site, instance) in enumerate(pairs):
        hook = groups.draw(site, instance)
        assert hook[0] == "if $lock != 0"
        assert hook[1].strip() == f"$ssmt_bm_cb1_group = {expected}"
    text = "\n".join(groups.definitions())
    assert "[PoolSSMTBoneMatrixCB1Pass]\npool_size = 4" in text
    assert "[PoolSSMTBoneMatrixCB1Buffer]\npool_size = 32" in text
    assert "if $ssmt_bm_cb1_pass < 8" in text
    assert text.index("if $ssmt_bm_cb1_pass < 8") < text.index(" = $ssmt_bm_cb1_group * 8 + $ssmt_bm_cb1_pass")
    assert text.count(" = copy vs-cb1") == 1
    assert "PoolSSMTBoneMatrixCB1vb" not in text
    for key, value in (("size", "vs-cb1->size"), ("offset", "vs-cb1->offset"),
                       ("type", "DRAW_TYPE"), ("vs", "vs"), ("ps", "ps")):
        target = f"$PoolSSMTBoneMatrixCB1{key}[$ssmt_bm_cb1_index]"
        assert f"{target} = {value}" in text and f"{target} === {value}" in text
    assert "    $PoolSSMTBoneMatrixCB1Pass[*] = 0" in groups.present


def test_default_snapshot_uses_legacy_commands_and_preserves_all_eight_passes():
    groups = snapshot.SnapshotSections(playback.snapshot_settings("lock", ""))
    groups.draw(5, 2)
    groups.draw(5, 3)
    text = "\n".join(groups.definitions())
    assert "Pool" not in text
    assert text.count(" = copy vs-cb1") == 16
    for instance in (2, 3):
        for occurrence in range(1, 9):
            name = f"ResourceSSMTBoneMatrixCB1_5_{instance}_{occurrence}"
            assert f"[{name}]" in text and f"vs-cb1 = ref {name}" in text
    assert groups.present[0] == "if $ssmt_bm_cb1_capture_frame >= 0"
    assert groups.present[-1] == "endif"
    assert sum("cb1_pass_" in line for line in groups.present) == 2


@pytest.mark.parametrize("pooled", [False, True])
def test_disable_snapshot_only_and_reenable(tmp_path, pooled):
    ini = tmp_path / "snapshot.ini"
    base = source(3)
    ini.write_bytes(base.encode("utf-8"))
    conf = playback.snapshot_settings("lock", "Ctrl+B", use_pool=pooled)
    playback.export_cb1_snapshot(ini, conf)
    enabled = ini.read_text(encoding="utf-8")
    playback.export_cb1_snapshot(ini, None)
    assert ini.read_text(encoding="utf-8").strip() == base.strip()
    before = ini.stat().st_mtime_ns
    playback.export_cb1_snapshot(ini, None)
    assert ini.stat().st_mtime_ns == before
    playback.export_cb1_snapshot(ini, conf)
    assert ini.read_text(encoding="utf-8") == enabled


def test_unconfigured_node_leaves_unrelated_ini_bytes_untouched(tmp_path):
    ini = tmp_path / "plain.ini"
    data = b"\xef\xbb\xbf[Present]\r\n; user content\r\n"
    ini.write_bytes(data)
    playback.export_cb1_snapshot(ini, None)
    assert ini.read_bytes() == data


def test_pool_export_scales_with_draws_without_replicating_capture_code(tmp_path):
    ini = tmp_path / "test.ini"
    ini.write_text(source(155), encoding="utf-8")
    playback.export_cb1_snapshot(ini, playback.snapshot_settings("lock", "B"))
    classic = ini.read_bytes()
    playback.export_cb1_snapshot(ini, playback.snapshot_settings("lock", "B", use_pool=True))
    compact = ini.read_bytes()
    assert len(compact) < len(classic) // 5
    assert compact.count(b" = copy vs-cb1") == 1
    assert compact.count(b"run = CommandListSSMTBoneMatrixCB1VB") == 155


@pytest.mark.parametrize("pooled", [False, True])
def test_calibration_and_physics_share_one_object_copy_without_skipping_restores(pooled):
    groups = snapshot.SnapshotSections(playback.snapshot_settings("lock", "", use_pool=pooled))
    bindings = [render.RenderBinding(i, "95de0d39", "", str(i+1), f"Palette{i}",
                                     f"$seen{i}", [], None) for i in range(2)]
    physics = SimpleNamespace(play="$physics", debug="$debug")
    lines = render._render_draw("drawindexed = 6, 3, 0", bindings, "$play", {bindings[0].group: bindings[0]},
                                None, groups, 3, True, physics, bindings, {0, 1}, {})
    text = "\n".join(lines)
    assert text.count(" = @vb0") == 1
    assert text.count("ObjectCB = copy vs-cb1") == 2
    assert "if $ssmt_bm_calibrate || ($play != 0 || $physics != 0 || $debug != 0)" in text
    assert "if $ssmt_bm_calibrate && ResourceSSMTBoneMatrixRender0ObjectCB->size >= 64" in text
    assert text.index("MatrixCalibrate0") < text.index("MatrixSkin0") < text.index("\ndrawindexed")
    assert text.index("\ndrawindexed") < text.index("if $debug != 0") < text.index("if @o0 != 0")
    assert text.index("PhysicsPreview1") < text.index("vb0 = ref ResourceSSMTBoneMatrixRenderOriginalVB")
    assert text.index("PhysicsPreview1") < text.index("vs-cb1 = ref ResourceSSMTBoneMatrixOriginalCB1")

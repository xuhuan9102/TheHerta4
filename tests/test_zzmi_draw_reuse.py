"""Exercise the DX11 draw reuse pass on generated and adversarial INI input."""
import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


package = ModuleType("_zzmi_reuse_tests")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
reuse = importlib.import_module(package.__name__ + ".common.zzmi_draw_reuse")
render = importlib.import_module(package.__name__ + ".common.zzmi_bone_matrix_render_calibration")
prefix = "local $ssmt_draw_reuse_"
header = "[TextureOverride_Draw]\nhash = 12345678\nmatch_first_index = 0\n; [mesh:test]\n"
maps = ("Diffuse", "NormalMap", "LightMap", "MaterialMap")
files = "".join(f"[Resource{name}]\nfilename = {name}.dds\n" for name in (*maps, "Other"))
bind = "".join(f"Resource\\ZZMI\\{name} = ref Resource{name}\n" for name in maps)
material = bind + "run = CommandList\\ZZMI\\SetTextures\n"
draw = "drawindexed = 3, 0, 0\n"


def test_first_visible_mesh_wins_and_interleaved_materials_get_separate_tags():
    source = files + header + "if $hidden\n" + material + draw + "endif\n" + material + draw
    source += material.replace("ref ResourceDiffuse", "ref ResourceOther") + draw + material + draw + material + draw
    result = reuse.optimize_draws(source)
    assert result.count(prefix + "material = 0") == 1
    assert result.count("if $ssmt_draw_reuse_material != ") == 2
    assert result.index(prefix) < result.index("if $hidden")
    assert result.count("$ssmt_draw_reuse_material = 1") == 2
    assert result.count("$ssmt_draw_reuse_material = 3") == 2
    assert result.count(draw) == 5
    assert result.count("ref ResourceOther") == 1
    assert reuse.optimize_draws(result) == result


@pytest.mark.parametrize("barrier", [
    "ps-t3 = ResourceOther", "ps-t[1] = null", "post ps-t3 = null",
    "run = CommandList\\TTL\\Draw", "run = CommandListUser", "pre run = CommandListUser",
    "run = CustomShaderUnrelated", "run = CommandList\\ZZMI\\SetTextures",
    "Resource\\ZZMI\\GlowMap = ref ResourceOther", "ResourceDiffuse = ref ResourceOther",
    "ResourceDiffuse=ref ResourceOther", "checktextureoverride = ps-t3",
    "run = CommandListDragBoneDraw_X", "Resource\\ZZMI\\NormalMap = ref ResourceOther",
])
def test_foreign_draw_or_partial_change_stops_reuse(barrier):
    source = files + header + material + draw + barrier + "\n" + material + draw
    source += "[CommandListDragBoneDraw_X]\nrun = CustomShaderDragProbe\n[CustomShaderDragProbe]\nps-t3 = null\n"
    assert reuse.optimize_draws(source) == source


def test_no_reuse_for_incomplete_sets_mutable_sources_or_another_section():
    for bundle in (material.replace(bind.splitlines(True)[1], ""),
                   material.replace("ref ResourceDiffuse", "ref ResourceDiffuse unless_null"),
                   material.replace("ref ResourceLightMap", "ref PoolLight[$index]")):
        source = files + header + (bundle + draw) * 2
        assert reuse.optimize_draws(source) == source
    source = files + header + material + draw + header.replace("_Draw", "_Other") + material + draw
    assert reuse.optimize_draws(source) == source
    source = files + header + (material + draw) * 2 + "[CommandListUser]\nResourceNormalMap = ref ps-t0\n"
    assert reuse.optimize_draws(source) == source


def layered_input():
    layer = SimpleNamespace(enabled="$play", coverage=False, capacity=2, custom_fallback=())
    binding = render.RenderBinding(4, "12345678", "", "1", "ResourceZZMergedSkeleton_G0_s1", "$seen", [], None)
    clip = SimpleNamespace(first_frame=0)
    assets = {(binding.ib, binding.lod): ("ResourcePosition", "ResourceBlend", 32)}
    definitions = render._resources([binding], assets, "$frame", clip, {}, None, None, layer,
                                    {binding.palette.casefold(): 2}, None, {}, set(), set())
    commands = render._render_draw(draw.strip(), [binding], "$play", {}, None, None, 0,
                                   layer, None, [], set(), {})
    update = ("[CommandListSSMTBoneMatrixUpdateLayers]\nif $ssmt_bm_layers_seen_frame != frame_number\n"
              "$ssmt_bm_layers_seen_frame = frame_number\nendif\n")
    return "\n".join(definitions) + "\n" + update, "\n".join(commands) + "\n"


def test_real_layered_skin_preserves_binding_restore_and_resets_per_native_call():
    defs, mesh = layered_input()
    source = defs + header + mesh * 2 + header.replace("_Draw", "_Other") + mesh * 2
    result = reuse.optimize_draws(source)
    assert result.count(prefix + "skin_4_") == 2
    assert result.count("if !$ssmt_draw_reuse_skin_4_") == 4
    assert result.count("ResourceSSMTBoneMatrixRenderOriginalVB = ref vb0") == 4
    assert result.count("vb0 = ref ResourceSSMTBoneMatrixRender4Output") == 4
    assert result.count("vb0 = ref ResourceSSMTBoneMatrixRenderOriginalVB") == 4
    assert result.count("\ndrawindexed =") == 4
    assert reuse.optimize_draws(result) == result


@pytest.mark.parametrize("change", [
    ("y41 = 2", "y41 = 2 + $ssmt_bm_layers_full"),
    ("y41 = 4", "y41 = 4\ncs-t96 = ref ResourceSSMTBoneMatrixRender4ObjectCB"),
    ("run = CustomShaderSSMTBoneMatrixSkin4", "run = CustomShaderSSMTBonePhysics4\nrun = CustomShaderSSMTBoneMatrixSkin4"),
    ("$ssmt_bm_layers_seen_frame != frame_number", "$dirty"),
])
def test_calibration_physics_and_changed_shader_inputs_stay_eager(change):
    defs, mesh = layered_input()
    assert change[0] in defs
    source = defs.replace(*change) + header + mesh * 2
    assert reuse.optimize_draws(source) == source


def test_skin_does_not_cross_a_callback_or_buffer_write():
    defs, mesh = layered_input()
    for boundary in ("run = CommandListArbitrary", "ResourcePosition = copy vb0",
                     "ResourceZZMergedSkeleton_G0_s1 = ref vs-t0", "vs-cb1 = null"):
        source = defs + header + mesh + boundary + "\n" + mesh
        assert reuse.optimize_draws(source) == source


@pytest.mark.parametrize("write", [
    "ResourcePosition = copy vb0",
    "ResourceBlend=ref ResourceOther",
    "ResourceSSMTBoneMatrixLayerControl = copy vb0",
    "cs-u3 = ref ResourcePosition",
])
def test_skin_does_not_cross_nested_callback_mutating_actual_shader_input(write):
    defs, mesh = layered_input()
    source = (defs + header + mesh + "run = CommandListDragBoneDraw_X\n" + mesh
              + "[CommandListDragBoneDraw_X]\nrun = CustomShaderDragBakeX\n"
              + "[CustomShaderDragBakeX]\n" + write + "\n")
    assert reuse.optimize_draws(source) == source


def test_existing_native_skin_guard_also_skips_only_the_once_per_frame_layer_sync():
    defs, mesh = layered_input()
    first = "run = CommandListSSMTBoneMatrixSkin4"
    guard = "if !$ssmt_native_batch_skin_4 || $bone_physics_debug != 0 || @vs-cb1 != $ssmt_native_batch_cb1"
    mesh = mesh.replace(first, "\n".join((
        guard, "            " + first,
        "            $ssmt_native_batch_skin_4 = (@vs-cb1 == $ssmt_native_batch_cb1)", "        endif",
    )))
    source = defs + header + "local $ssmt_native_batch_cb1 = @vs-cb1\nlocal $ssmt_native_batch_skin_4 = 0\n" + mesh * 3
    result = reuse.optimize_draws(source)
    assert result.count(guard + "\n            run = CommandListSSMTBoneMatrixUpdateLayers") == 3
    assert result.count("ResourceSSMTBoneMatrixRenderOriginalVB = ref vb0") == 3
    assert result.count("vb0 = ref ResourceSSMTBoneMatrixRender4Output") == 3
    assert prefix not in result and reuse.optimize_draws(result) == result
    altered = source.replace(guard, "if $other")
    assert reuse.optimize_draws(altered) == altered


def test_user_defined_material_variable_and_modified_drag_callbacks_are_barriers():
    for callback in ("run=CommandListExternal", "ps-t4=null", "post run = CommandListExternal",
                     "run = CommandListDragBoneDraw_Test", r"Resource\ZZMI\GlowMap = ref ResourceDiffuse"):
        source = files + header + material + "run = CommandListDragBoneDraw_Test\n" + draw + material + draw
        source += "[CommandListDragBoneDraw_Test]\n" + callback + "\n"
        assert reuse.optimize_draws(source) == source
    source = "[Constants]\nglobal $ssmt_draw_reuse_material = 1\n" + files + header + (material + draw) * 2
    assert reuse.optimize_draws(source) == source


def test_export_only_touches_current_zzmi_output(tmp_path, monkeypatch):
    config = SimpleNamespace(logic_name="ZZMIDX12", get_generate_mod_name=lambda: "current")
    monkeypatch.setitem(sys.modules, package.__name__ + ".common.global_config", SimpleNamespace(GlobalConfig=config))
    monkeypatch.setitem(sys.modules, package.__name__ + ".common.logic_name",
                        SimpleNamespace(LogicName=SimpleNamespace(ZZMI="ZZMI")))
    main = tmp_path / "current.ini"
    other = tmp_path / "other.ini"
    original = (files + header + (material + draw) * 2).replace("\n", "\r\n").encode("utf-8-sig")
    main.write_bytes(original)
    other.write_bytes(original)
    reuse.optimize_export(tmp_path)
    assert main.read_bytes() == original
    config.logic_name = "ZZMI"
    reuse.optimize_export(tmp_path)
    assert prefix in main.read_text(encoding="utf-8-sig")
    assert main.read_bytes().startswith(b"\xef\xbb\xbf") and b"\r\n" in main.read_bytes()
    assert other.read_bytes() == original
    ts = main.stat().st_mtime_ns
    reuse.optimize_export(tmp_path)
    assert main.stat().st_mtime_ns == ts

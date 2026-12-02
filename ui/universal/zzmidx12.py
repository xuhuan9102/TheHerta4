"""ZZMIDX12 导出器，保留原始 GPU 蒙皮并重映射替换索引。"""

from ...common.global_config import GlobalConfig
from ...common.global_key_count_helper import GlobalKeyCountHelper
from ...common.global_properties import GlobalProterties
from ...common.m_ini_builder import M_IniBuilder, M_IniSection, M_SectionType
from ...common.m_ini_helper import M_IniHelper
from ...common.m_ini_helper_gui import M_IniHelperGUI
from ...utils.timer_utils import TimerUtils
from .unity import ExportUnity
from .zzmidx12_native import prepare_native_draws
from contextlib import nullcontext

# 「条件判断」后处理节点需要按 draw_ib 反查 ini 段：导出期用 draw_ib 上下文包住
# 「构建该 draw_ib 的段」的代码，M_IniSection 构造时快照当前 draw_ib。
# 导入失败时导出照常，只是不登记段。
try:
    from ...common import export_section_registry as _section_registry
except Exception:  # pragma: no cover - 轻量 fake 宿主 / 旧插件环境
    _section_registry = None


def _section_registry_context(draw_ib):
    """返回 draw_ib 的段登记上下文；登记表不可用时退化为空上下文（不改变导出行为）。"""
    if _section_registry is None:
        return nullcontext()
    return _section_registry.draw_ib_context(draw_ib)


class ZZMIDX12TextureMarkName:
    """ZZMI DX12 模式下材质槽位标记常量。"""
    DiffuseMap = "DiffuseMap"
    NormalMap = "NormalMap"
    LightMap = "LightMap"
    MaterialMap = "MaterialMap"
    WengineFx = "WengineFx"
    WengineFX = "WengineFX"
    ZglowMap = "ZglowMap"


class ExportZZMIDX12(ExportUnity):
    """导出与游戏原始蒙皮结果兼容的 DrawIB 替换。"""

    SLOT_FIX_RESOURCE_NAME_DICT = {
        ZZMIDX12TextureMarkName.DiffuseMap: r"Resource\ZZMI\Diffuse",
        ZZMIDX12TextureMarkName.NormalMap: r"Resource\ZZMI\NormalMap",
        ZZMIDX12TextureMarkName.LightMap: r"Resource\ZZMI\LightMap",
        ZZMIDX12TextureMarkName.MaterialMap: r"Resource\ZZMI\MaterialMap",
        ZZMIDX12TextureMarkName.WengineFx: r"Resource\ZZMI\WengineFx",
        ZZMIDX12TextureMarkName.WengineFX: r"Resource\ZZMI\WengineFx",
        ZZMIDX12TextureMarkName.ZglowMap: r"Resource\ZZMI\GlowMap",
    }

    def generate_buffer_files(self, output_folder: str):
        models = prepare_native_draws(self.drawib_model_list, GlobalConfig.path_workspace_folder())
        super().generate_buffer_files(output_folder, models=models)

    def add_unity_vs_texture_override_ib_sections(self, ini_builder: M_IniBuilder, drawib_model):
        """生成 DX12 模式下的 IB TextureOverride 段。

        基本结构与 ZZMI D3D11 模式一致，但不处理跨 IB 复杂场景。
        """
        texture_override_ib_section = M_IniSection(M_SectionType.TextureOverrideIB)
        draw_ib = drawib_model.draw_ib

        texture_override_ib_section.append("[TextureOverride_IB_" + draw_ib + "]")
        texture_override_ib_section.append("hash = " + draw_ib)
        texture_override_ib_section.append("handling = skip")
        if self.blueprint_model.keyname_mkey_dict:
            texture_override_ib_section.append("$active" + str(GlobalKeyCountHelper.generated_mod_number) + " = 1")
            if GlobalProterties.generate_branch_mod_gui():
                texture_override_ib_section.append("$ActiveCharacter = 1")
        texture_override_ib_section.new_line()

        for submesh_model in drawib_model.submesh_model_list:
            texture_override_name_suffix = drawib_model.get_submesh_texture_override_suffix(submesh_model)
            ib_resource_name = drawib_model.get_submesh_ib_resource_name(submesh_model)

            texture_override_ib_section.append("[TextureOverride_" + texture_override_name_suffix + "]")
            texture_override_ib_section.append("hash = " + draw_ib)
            texture_override_ib_section.append("match_first_index = " + str(submesh_model.match_first_index))
            texture_override_ib_section.append("match_index_count = " + str(submesh_model.match_index_count))

            ib_buf = drawib_model.submesh_ib_dict.get(submesh_model.unique_str, None)
            if ib_buf is None or len(ib_buf) == 0:
                texture_override_ib_section.append("ib = null")
                texture_override_ib_section.new_line()
                continue

            texture_override_ib_section.append("ib = " + ib_resource_name)
            texture_override_ib_section.append("vb1 = Resource" + draw_ib + "Texcoord")

            texture_markup_info_list = drawib_model.get_submesh_texture_markup_info_list(submesh_model)
            if not GlobalProterties.forbid_auto_texture_ini() and texture_markup_info_list:
                slot_fix_enabled = GlobalProterties.zzz_use_slot_fix()
                uses_slot_fix = False

                for texture_markup_info in texture_markup_info_list:
                    if not M_IniHelper.is_slot_binding_mark_type(texture_markup_info.mark_type):
                        continue

                    slot_fix_resource_name = self.SLOT_FIX_RESOURCE_NAME_DICT.get(texture_markup_info.mark_name)
                    if slot_fix_enabled and slot_fix_resource_name is not None:
                        texture_override_ib_section.append(
                            slot_fix_resource_name + " = ref " + texture_markup_info.get_resource_name()
                        )
                        uses_slot_fix = True
                    else:
                        texture_override_ib_section.append(
                            texture_markup_info.mark_slot + " = " + texture_markup_info.get_resource_name()
                        )

                if uses_slot_fix:
                    texture_override_ib_section.append(r"run = CommandList\ZZMI\SetTextures")

            if texture_markup_info_list:
                texture_override_ib_section.append("run = CommandListSkinTexture")

            for drawindexed_str in M_IniHelper.get_drawindexed_str_list(
                submesh_model.drawcall_model_list,
                obj_name_draw_offset_dict=drawib_model.obj_name_draw_offset,
            ):
                texture_override_ib_section.append(drawindexed_str)

        ini_builder.append_section(texture_override_ib_section)

    def export(self):
        models = prepare_native_draws(self.drawib_model_list, GlobalConfig.path_workspace_folder())
        TimerUtils.start_stage("缓冲文件生成")
        super().generate_buffer_files(GlobalConfig.path_generatemod_buffer_folder(), models=models)
        TimerUtils.end_stage("缓冲文件生成")

        TimerUtils.start_stage("INI配置生成")
        ini_builder = M_IniBuilder()
        drawib_drawibmodel_dict = {drawib_model.draw_ib: drawib_model for drawib_model in self.drawib_model_list}

        M_IniHelper.generate_hash_style_texture_ini(ini_builder=ini_builder, drawib_drawibmodel_dict=drawib_drawibmodel_dict)
        M_IniHelper.generate_shared_slot_style_texture_ini(ini_builder=ini_builder, drawib_drawibmodel_dict=drawib_drawibmodel_dict)
        self._integrate_object_swap_ini_hook(ini_builder)

        for drawib_model in models:
            with _section_registry_context(drawib_model.draw_ib):
                self.add_unity_vs_texture_override_ib_sections(ini_builder=ini_builder, drawib_model=drawib_model)
                self.add_unity_vs_resource_vb_sections(ini_builder=ini_builder, drawib_model=drawib_model)
                self.add_resource_texture_sections(ini_builder=ini_builder, drawib_model=drawib_model)
            M_IniHelper.move_slot_style_textures(draw_ib_model=drawib_model)
            GlobalKeyCountHelper.generated_mod_number = GlobalKeyCountHelper.generated_mod_number + 1

        M_IniHelper.add_branch_key_sections(ini_builder=ini_builder, key_name_mkey_dict=self.blueprint_model.keyname_mkey_dict)
        M_IniHelperGUI.add_branch_mod_gui_section(ini_builder=ini_builder, key_name_mkey_dict=self.blueprint_model.keyname_mkey_dict)
        ini_builder.save_to_file(GlobalConfig.path_generate_mod_ini())
        TimerUtils.end_stage("INI配置生成")


ModModelZZMIDX12 = ExportZZMIDX12

import hashlib
import math
from pathlib import Path

import bpy

from ..common.global_config import GlobalConfig
from ..common.logic_name import LogicName
from ..common.safe_write import write_bytes_if_changed_atomic
from ..utils.log_utils import LOG
from .dissolve_effects import DrawEffect
from .dissolve_ini import object_key, rewrite_ini
from .node_postprocess_base import SSMTNode_PostProcess_Base


def _mesh(_self, obj):
    return obj.type == "MESH"


def _empty(_self, obj):
    return obj.type == "EMPTY"


class SSMT_DissolveTarget(bpy.types.PropertyGroup):
    object: bpy.props.PointerProperty(name="目标物体", type=bpy.types.Object, poll=_mesh)


class SSMTNode_PostProcess_Dissolve(SSMTNode_PostProcess_Base):
    bl_idname = "SSMTNode_PostProcess_Dissolve"
    bl_label = "物体消融"
    bl_description = "通过物体切换播放整个物体的溶解或网格破坏（ZZMI DX11）"
    bl_icon = "SHADERFX"

    mode: bpy.props.EnumProperty(
        name="模式", default="DISSOLVE",
        items=(("DISSOLVE", "溶解", "在原绘制上生成烧穿的边界"),
               ("PEEL", "网格破坏", "沿 Empty 的箭头方向剥离三角面片")),
    )
    targets: bpy.props.CollectionProperty(type=SSMT_DissolveTarget)
    dissolve_duration: bpy.props.FloatProperty(name="持续时间（秒）", default=1.0, min=0.05, soft_max=6.0)
    noise_scale: bpy.props.FloatProperty(name="噪声尺度", default=12.0, min=1.0, soft_max=64.0)
    octaves: bpy.props.IntProperty(name="噪声层数", default=4, min=1, max=7)
    softness: bpy.props.FloatProperty(name="边界柔度", default=0.012, min=0.001, max=0.25)
    edge_width: bpy.props.FloatProperty(name="灼烧边缘宽度", default=0.065, min=0.001, max=0.5)
    edge_strength: bpy.props.FloatProperty(name="灼烧边缘亮度", default=1.25, min=0.0, soft_max=8.0)
    edge_color: bpy.props.FloatVectorProperty(
        name="灼烧边缘颜色", subtype="COLOR", size=3, default=(1.0, 0.24, 0.04), min=0.0, max=1.0,
    )
    resolution: bpy.props.EnumProperty(
        name="遮罩分辨率", default="512",
        items=(("256", "256", ""), ("512", "512", ""), ("1024", "1024", "")),
    )

    direction_arrow: bpy.props.PointerProperty(
        name="方向 Empty", description="读取 Empty 的本地 +Z 箭头方向，改方向后重新导出",
        type=bpy.types.Object, poll=_empty,
    )
    peel_duration: bpy.props.FloatProperty(name="剥离时间（秒）", default=0.8, min=0.05, soft_max=6.0)
    fall_speed: bpy.props.FloatProperty(name="剥离初速度", default=0.35, min=0.0, soft_max=4.0)
    gravity: bpy.props.FloatProperty(name="重力", default=3.0, min=0.0, soft_max=20.0)
    spin: bpy.props.FloatProperty(name="旋转速度", default=4.5, min=0.0, soft_max=20.0)
    shrink_time: bpy.props.FloatProperty(name="缩小时间（秒）", default=0.6, min=0.05, soft_max=5.0)
    fade_time: bpy.props.FloatProperty(name="淡出时间（秒）", default=0.65, min=0.05, soft_max=5.0)

    def draw_buttons(self, context, layout):
        layout.label(text="ZZMI DX11 · 由物体切换触发", icon="INFO")
        layout.prop(self, "mode", expand=True)
        box = layout.box()
        box.label(text="目标物体")
        for index, item in enumerate(self.targets):
            row = box.row(align=True)
            row.prop(item, "object", text="")
            row.operator("ssmt.dissolve_edit_target", text="", icon="X").index = index
        box.operator("ssmt.dissolve_edit_target", text="添加目标物体", icon="ADD").index = -1

        if self.mode == "PEEL":
            row = layout.row(align=True)
            row.prop(self, "direction_arrow")
            row.operator("ssmt.dissolve_create_arrow", text="", icon="ADD")
            for name in ("peel_duration", "fall_speed", "gravity", "spin", "shrink_time", "fade_time"):
                layout.prop(self, name)
        else:
            for name in ("dissolve_duration", "noise_scale", "octaves", "softness",
                         "edge_width", "edge_strength", "edge_color", "resolution"):
                layout.prop(self, name)

    def validate_export_configuration(self):
        if GlobalConfig.logic_name != LogicName.ZZMI:
            raise ValueError("物体消融仅支持 ZZMI DX11 导出")
        if not any(item.object for item in self.targets):
            raise ValueError("请为物体消融添加至少一个目标物体")
        if self.mode == "PEEL" and self.direction_arrow is None:
            raise ValueError("请为网格破坏指定方向 Empty")

    def _settings(self):
        if self.mode == "PEEL":
            from mathutils import Vector

            direction = self.direction_arrow.matrix_world.to_quaternion() @ Vector((0, 0, 1))
            direction.normalize()
            fall_time = max(self.shrink_time, self.fade_time)
            return self.peel_duration + fall_time, self.peel_duration, {
                "direction": tuple(direction),
                "duration": self.peel_duration, "fall_time": fall_time, "speed": self.fall_speed,
                "gravity": self.gravity, "spin": self.spin, "shrink_time": self.shrink_time,
                "fade_time": self.fade_time,
            }
        return self.dissolve_duration, self.dissolve_duration, {
            "noise_scale": self.noise_scale, "octaves": self.octaves, "softness": self.softness,
            "edge_width": self.edge_width, "edge_strength": self.edge_strength,
            "edge_color": tuple(self.edge_color), "resolution": int(self.resolution),
        }

    def execute_postprocess(self, mod_export_path):
        from .export_helper import BlueprintExportHelper
        from .model import BluePrintModel
        from .node_swap_ini import SwapKeyINIGenerator
        from .variable_registry import get_node_variable_name

        self.validate_export_configuration()
        tree = bpy.data.node_groups.get(BlueprintExportHelper.runtime_blueprint_tree_name) or self.id_data
        switch_variables = {
            get_node_variable_name(node)
            for node in SwapKeyINIGenerator.collect_all_swap_nodes_from_blueprint(tree)
        }
        root = Path(mod_export_path)
        names = {item.object.name for item in self.targets if item.object}
        targets = {}
        for original in sorted(names):
            mapped = BluePrintModel.get_mapped_object_name(original)
            for name in {original, mapped} - {"", None}:
                targets[object_key(name)] = original
        hide, reveal, settings = self._settings()
        edits = []
        seen, unbound, unsupported = set(), set(), set()
        for ini in sorted(root.glob("*.ini")):
            tag = hashlib.sha256(ini.name.encode("utf-8")).hexdigest()[:12]
            effect = DrawEffect(root, tag, self.mode, settings)
            content = ini.read_bytes().decode("utf-8")
            driver, body = self.split_anim_driver_block_content(content)
            body, tail = self.split_auto_appended_tail_content(body)
            updated, applied, skipped = rewrite_ini(
                body, targets, tag, effect, hide, reveal, switch_variables=switch_variables,
            )
            seen.update(applied)
            unbound.update(effect.unbound)
            unsupported.update(skipped)
            if applied:
                newline = "\r\n" if "\r\n" in content else "\n"
                preamble = driver.rstrip("\r\n") + newline * 2 if driver else ""
                edits.append((ini, preamble + updated + tail, effect.assets))
        missing = (names - seen - unbound) | unsupported
        if missing:
            raise ValueError(
                f"物体消融无法绑定 {len(missing)} 个目标的物体切换及绘制："
                + "、".join(sorted(missing))
            )
        if unbound - seen:
            LOG.warning("物体消融跳过未接入物体切换的目标：" + "、".join(sorted(unbound - seen)))

        for ini, content, assets in edits:
            for relative, data in assets.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                write_bytes_if_changed_atomic(path, data)
            self._create_cumulative_backup(ini, root)
            write_bytes_if_changed_atomic(ini, content.encode("utf-8"))


class SSMT_OT_DissolveEditTarget(bpy.types.Operator):
    bl_idname = "ssmt.dissolve_edit_target"
    bl_label = "编辑消融目标"
    bl_options = {"UNDO", "INTERNAL"}

    index: bpy.props.IntProperty(default=-1)

    @classmethod
    def poll(cls, context):
        return getattr(getattr(context, "node", None), "bl_idname", None) == SSMTNode_PostProcess_Dissolve.bl_idname

    def execute(self, context):
        targets = context.node.targets
        if self.index >= 0:
            if self.index < len(targets):
                targets.remove(self.index)
        else:
            existing = {item.object for item in targets if item.object}
            selected = [obj for obj in context.selected_objects if obj.type == "MESH" and obj not in existing]
            for obj in selected:
                targets.add().object = obj
            if not selected:
                targets.add()
        return {"FINISHED"}


class SSMT_OT_DissolveCreateArrow(bpy.types.Operator):
    bl_idname = "ssmt.dissolve_create_arrow"
    bl_label = "创建消融方向箭头"
    bl_options = {"UNDO", "INTERNAL"}

    poll = classmethod(SSMT_OT_DissolveEditTarget.poll.__func__)

    def execute(self, context):
        arrow = bpy.data.objects.new("物体消融方向", None)
        arrow.empty_display_type = "SINGLE_ARROW"
        arrow.location = context.scene.cursor.location
        arrow.rotation_euler.x = math.pi
        context.collection.objects.link(arrow)
        context.node.direction_arrow = arrow
        return {"FINISHED"}


_CLASSES = (
    SSMT_DissolveTarget,
    SSMTNode_PostProcess_Dissolve,
    SSMT_OT_DissolveEditTarget,
    SSMT_OT_DissolveCreateArrow,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)

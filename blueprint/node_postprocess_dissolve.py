import hashlib
import math
from pathlib import Path

import bpy

from ..common.global_config import GlobalConfig
from ..common.logic_name import LogicName
from ..common.safe_write import write_bytes_if_changed_atomic
from ..utils.log_utils import LOG
from .dissolve_effects import DrawEffect
from .dissolve_ini import object_key, rewrite_effects
from .node_postprocess_base import SSMTNode_PostProcess_Base


def _mesh(_self, obj):
    return obj.type == "MESH"


def _empty(_self, obj):
    return obj.type == "EMPTY"


class SSMT_DissolveTarget(bpy.types.PropertyGroup):
    object: bpy.props.PointerProperty(name="目标物体", type=bpy.types.Object, poll=_mesh)


class SSMT_UL_DissolveTargets(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.prop(item, "object", text="", icon="MESH_DATA")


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
    target_index: bpy.props.IntProperty(default=0)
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
    parallel_playback: bpy.props.BoolProperty(
        name="同时播放", default=False,
        description="按下同一个物体切换快捷键时同时开始剥离和入场。关闭时等当前物体的面片全部脱离，再播放下一组入场",
    )
    peel_duration: bpy.props.FloatProperty(
        name="剥离时间（秒）", default=0.8, min=0.05, soft_max=6.0,
        description="面片沿箭头依次脱离所需的时间，也是恢复显示的时长。最后一片脱离后开始下一组入场，碎屑继续缩小和淡出",
    )
    fall_speed: bpy.props.FloatProperty(name="剥离初速度", default=0.35, min=0.0, soft_max=4.0)
    gravity: bpy.props.FloatProperty(name="重力", default=3.0, min=0.0, soft_max=20.0)
    spin: bpy.props.FloatProperty(name="旋转速度", default=4.5, min=0.0, soft_max=20.0)
    shrink_time: bpy.props.FloatProperty(name="缩小时间（秒）", default=0.6, min=0.05, soft_max=5.0)
    fade_time: bpy.props.FloatProperty(name="淡出时间（秒）", default=0.65, min=0.05, soft_max=5.0)

    def draw_buttons(self, context, layout):
        layout.context_pointer_set("node", self)
        layout.label(text="ZZMI DX11 · 由物体切换触发", icon="INFO")
        layout.prop(self, "mode", expand=True)
        box = layout.box()
        box.label(text="目标物体")
        row = box.row()
        row.template_list(SSMT_UL_DissolveTargets.__name__, "", self, "targets", self, "target_index", rows=4)
        tools = row.column(align=True)
        tools.operator(SSMT_OT_DissolveEditTarget.bl_idname, text="", icon="ADD").index = -1
        tools.operator(SSMT_OT_DissolveEditTarget.bl_idname, text="", icon="REMOVE").index = -2
        tools.operator(SSMT_OT_DissolveEditTarget.bl_idname, text="", icon="TRASH").index = -3
        if self.targets:
            clear = box.operator(SSMT_OT_DissolveEditTarget.bl_idname, text="清空全部目标物体", icon="TRASH")
            clear.index = -3
        else:
            box.label(text="先选中网格物体，再点 + 添加", icon="INFO")

        if self.mode == "PEEL":
            layout.prop(self, "parallel_playback")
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
            fall_time = min(self.shrink_time, self.fade_time)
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

        tree = bpy.data.node_groups.get(BlueprintExportHelper.runtime_blueprint_tree_name) or self.id_data
        nodes = [node for node in BlueprintExportHelper._collect_postprocess_nodes(tree)
                 if node.bl_idname == self.bl_idname]
        if self not in nodes:
            nodes = [self]
        if self != nodes[0]:
            return
        switch_variables = {
            get_node_variable_name(node)
            for node in SwapKeyINIGenerator.collect_all_swap_nodes_from_blueprint(tree)
        }
        root = Path(mod_export_path)
        configs = []
        for node in nodes:
            node.validate_export_configuration()
            names = {item.object.name for item in node.targets if item.object}
            targets = {}
            for original in sorted(names):
                mapped = BluePrintModel.get_mapped_object_name(original)
                for name in {original, mapped} - {"", None}:
                    targets[object_key(name)] = original
            configs.append((node, names, targets, *node._settings()))
        edits = []
        totals = [(set(), set(), set()) for _ in configs]
        for ini in sorted(root.glob("*.ini")):
            requests = []
            for node, _, targets, hide, reveal, settings in configs:
                identity = "\0".join((ini.name, node.id_data.name_full, node.name))
                tag = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
                effect = DrawEffect(root, tag, node.mode, settings, parallel=node.mode == "PEEL" and node.parallel_playback)
                requests.append((effect, targets, hide, reveal))
            content = ini.read_bytes().decode("utf-8")
            driver, body = self.split_anim_driver_block_content(content)
            body, tail = self.split_auto_appended_tail_content(body)
            updated, results = rewrite_effects(body, requests, switch_variables=switch_variables)
            assets = {}
            for (effect, _, _, _), (applied, skipped), (seen, unbound, unsupported) in zip(requests, results, totals):
                seen.update(applied)
                unbound.update(effect.unbound)
                unsupported.update(skipped)
                if applied:
                    assets.update(effect.assets)
            if updated != body:
                newline = "\r\n" if "\r\n" in content else "\n"
                preamble = driver.rstrip("\r\n") + newline * 2 if driver else ""
                edits.append((ini, preamble + updated + tail, assets))
        for (node, names, *_), (seen, unbound, unsupported) in zip(configs, totals):
            missing = (names - seen - unbound) | unsupported
            if missing:
                raise ValueError(f"{node.name} 无法绑定物体切换及绘制：" + "、".join(sorted(missing)))
            if unbound - seen:
                LOG.warning(f"{node.name} 跳过未接入物体切换的目标：" + "、".join(sorted(unbound - seen)))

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

    index: bpy.props.IntProperty(
        default=-1, description="-1 添加所选，-2 移除当前行，-3 清空全部",
    )

    @classmethod
    def poll(cls, context):
        return getattr(getattr(context, "node", None), "bl_idname", None) == SSMTNode_PostProcess_Dissolve.bl_idname

    def execute(self, context):
        node = context.node
        targets = node.targets
        if self.index == -3:
            count = len(targets)
            for row in reversed(range(len(targets))):
                targets.remove(row)
            node.target_index = 0
            self.report({"INFO"}, f"已清空 {count} 个目标物体")
            return {"FINISHED"}
        if self.index == -2:
            if targets:
                targets.remove(min(node.target_index, len(targets) - 1))
                node.target_index = min(node.target_index, max(0, len(targets) - 1))
            return {"FINISHED"}
        if self.index >= 0:
            if self.index < len(targets):
                targets.remove(self.index)
                node.target_index = min(node.target_index, max(0, len(targets) - 1))
        else:
            existing = {item.object for item in targets if item.object}
            meshes = [obj for obj in context.selected_objects if obj.type == "MESH"]
            fresh = [obj for obj in meshes if obj not in existing]
            for obj in fresh:
                targets.add().object = obj
            if not meshes:
                # Nothing selected: leave an empty row to fill in by hand.
                targets.add()
            elif not fresh:
                self.report({"INFO"}, f"所选 {len(meshes)} 个网格已在列表中")
                return {"FINISHED"}
            node.target_index = len(targets) - 1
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
    SSMT_UL_DissolveTargets,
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

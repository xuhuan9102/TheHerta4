"""Blender setup for capsule bodies on the ZZMI bone-matrix node."""

from collections import Counter
import math
import re
import uuid

import bpy
from mathutils import Vector

from ..common.zzmi_armature_reconstruction import WORKSPACE_IMPORT_RIG_MARKER
from ..common.zzmi_bone_matrix_playback import variable_name
from ..common.zzmi_bone_matrix_snapshot import hotkey_value
from ..common.zzmi_bone_physics import (
    MAX_SELF_BODIES, MAX_SOFT_LINKS, BonePhysics, Capsule, RoundedBox, SoftLink, build_followers, soft_link_path,
)
from . import node_bone_physics_viewport as viewport
from .bone_physics_compound_source import bake_guide_shape, bake_source
from .node_bone_physics_batch import (
    SSMT_BonePhysicsBatchSettings, configure_batch_controls, draw_body_controls, selected_bodies,
)


class SSMT_BonePhysicsBody(bpy.types.PropertyGroup):
    viewport_object: bpy.props.PointerProperty(type=bpy.types.Object, options={"HIDDEN"})
    # Set once a guide object was attached, so a later ``None`` means the user
    # deleted it rather than that the guide was never built yet.
    guide_attached: bpy.props.BoolProperty(options={"HIDDEN"})
    # ``slot_seen`` remembers the last number this row resolved against, so
    # typing a new one restarts ``slot_miss`` instead of counting toward removal.
    slot_seen: bpy.props.IntProperty(default=-1, options={"HIDDEN"})
    # Consecutive polls in which no bone matched ``slot``.
    slot_miss: bpy.props.IntProperty(options={"HIDDEN"})
    body_id: bpy.props.StringProperty(options={"HIDDEN"})
    saved_capsule_mesh: bpy.props.PointerProperty(type=bpy.types.Mesh, options={"HIDDEN"})
    saved_box_mesh: bpy.props.PointerProperty(type=bpy.types.Mesh, options={"HIDDEN"})
    saved_native_scale: bpy.props.FloatVectorProperty(size=3, default=(1., 1., 1.), options={"HIDDEN"})
    slot: bpy.props.IntProperty(name="骨骼编号", min=0, max=65535, update=viewport.update_capsule)
    kind: bpy.props.EnumProperty(name="类型", items=(
        ("COLLIDER", "碰撞胶囊", "跟随骨骼并对动态刚体施力"),
        ("DYNAMIC", "刚体胶囊", "实时计算关节旋转，写入骨骼矩阵"),
    ), update=viewport.update_capsule)
    shape: bpy.props.EnumProperty(name="碰撞形状", items=(
        ("CAPSULE", "胶囊", "圆柱和半球组成的碰撞体"),
        ("BOX", "圆角长方盒", "用宽度、沿骨长和前后厚度覆盖碰撞区域"),
        ("COMPOUND", "凸包", "长相奇怪的单个物体：用原始网格生成一个凸包"),
    ), default="CAPSULE", update=viewport.update_capsule)
    compound_collection: bpy.props.PointerProperty(
        name="凸包网格", type=bpy.types.Collection, update=viewport.update_capsule,
        description="静止姿势下摆放的一个网格。它的顶点会生成凸包",
    )
    box_size: bpy.props.FloatVectorProperty(
        name="方盒尺寸", size=3, default=(.16, .24, .19), min=.002, unit="LENGTH",
        description="骨骼局部 X 宽度、Y 沿骨长、Z 厚度", update=viewport.update_capsule,
    )
    box_corner: bpy.props.FloatProperty(
        name="圆角半径", default=.018, min=0.0, unit="LENGTH", update=viewport.update_capsule,
    )
    radius: bpy.props.FloatProperty(name="半径", min=0.001, default=0.025, unit="LENGTH", update=viewport.update_capsule)
    length: bpy.props.FloatProperty(name="总长", min=0.002, default=0.12, unit="LENGTH", update=viewport.update_capsule)
    offset: bpy.props.FloatVectorProperty(name="骨骼局部偏移", size=3, unit="LENGTH", update=viewport.update_capsule)
    mass: bpy.props.FloatProperty(name="质量", default=0.1, min=0.005, max=100.0)
    damping: bpy.props.FloatProperty(name="阻尼", default=7.0, min=0.0, max=80.0)
    air_drag: bpy.props.FloatProperty(
        name="迎风阻力", default=0.2, min=0.0, max=5.0,
        description="相对空气的水平阻力系数（1/米），阻力随相对速度的平方增加",
    )
    stiffness: bpy.props.FloatProperty(name="关节回正", default=28.0, min=0.0, max=400.0)
    static_friction: bpy.props.FloatProperty(
        name="静摩擦", default=0.35, min=0.0, max=1.0,
        description="静止接触时抵抗滑动的上限；超过它才开始按动摩擦滑动",
    )
    dynamic_friction: bpy.props.FloatProperty(
        name="动摩擦", default=0.35, min=0.0, max=1.0,
        description="已经滑动时的摩擦系数，通常低于静摩擦",
    )
    restitution: bpy.props.FloatProperty(
        name="弹性回弹", default=0.0, min=0.0, max=1.0,
        description="碰撞时返还的法向速度比例，零表示完全非弹性",
    )
    group_layers: bpy.props.IntProperty(
        name="所属碰撞层", default=0b1, min=1, max=0xFFFF,
        description="按位记录的碰撞层，与对方的碰撞掩码相与决定是否碰撞",
    )
    collision_layers: bpy.props.IntProperty(
        name="可碰撞层", default=0xFFFF, min=0, max=0xFFFF,
        description="按位记录的碰撞掩码，默认与所有层碰撞",
    )
    limit_linear: bpy.props.BoolProperty(
        name="限制线性位移", default=False,
        description="把挂点相对父锚点的位移限制在下方范围里",
    )
    linear_lower: bpy.props.FloatVectorProperty(
        name="线性下限", size=3, default=(-0.05, -0.05, -0.05), unit="LENGTH",
        description="骨骼局部三轴的最小位移",
    )
    linear_upper: bpy.props.FloatVectorProperty(
        name="线性上限", size=3, default=(0.05, 0.05, 0.05), unit="LENGTH",
        description="骨骼局部三轴的最大位移",
    )
    gravity_scale: bpy.props.FloatProperty(
        name="重力倍率", default=1.0, min=0.0, max=4.0, description="该刚体所受重力相对于全局重力的倍率",
    )
    angle: bpy.props.FloatProperty(name="最大关节摆角", subtype="ANGLE", default=math.pi / 3,
                                   min=0.0, max=math.pi)
    limit_twist: bpy.props.BoolProperty(name="限制轴向扭转", default=False)
    twist_angle: bpy.props.FloatProperty(name="最大扭转角", subtype="ANGLE", default=math.pi / 9,
                                         min=0.0, max=math.pi)
    recovery_gap: bpy.props.FloatProperty(
        name="挂点恢复距离", unit="LENGTH", default=0.0, min=0.0,
        description="超过此距离时局部拉回偏离的刚体，零表示关闭",
    )
    allow_deep_overlap: bpy.props.BoolProperty(
        name="普通碰撞允许深穿透", default=True,
        description="与跟随骨骼的碰撞体深度重叠时停止排斥。关闭后保持排斥并限幅修正穿入",
    )
    allow_self_deep_overlap: bpy.props.BoolProperty(
        name="自碰撞允许深穿透", default=False,
        description="仅影响自碰撞名单内的刚体。双方都勾选时，深度重叠才会停止排斥",
    )
    pin_translation: bpy.props.BoolProperty(
        name="锁定挂点平移", default=False, description="让接到动画父骨的刚体分支保持挂点相连，保留物理旋转",
    )


configure_batch_controls(SSMT_BonePhysicsBody)


class SSMT_BonePhysicsLink(bpy.types.PropertyGroup):
    first: bpy.props.IntProperty(name="骨骼 A", min=0, max=65535)
    second: bpy.props.IntProperty(name="骨骼 B", min=0, max=65535)
    stiffness: bpy.props.FloatProperty(name="刚度", default=140.0, min=0.001, max=10000.0)
    damping: bpy.props.FloatProperty(name="阻尼", default=7.0, min=0.0, max=80.0)
    # Set once both slots resolved, so a later miss means a bone was deleted.
    slots_miss: bpy.props.IntProperty(options={"HIDDEN"})


class SSMT_UL_BonePhysicsLinks(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active_data, _active_propname, _index):
        layout.label(text=f"{item.first} ↔ {item.second}")


_LINK_ACTIONS = (
    ("MANUAL", "手动", "手动设置软连接的两个端点"),
    ("CHAIN", "依次连接", "在 3D 视图多选刚体，按绑定姿势下的空间距离连成一条开放的链"),
    ("RING", "闭合成环", "在 3D 视图选中同一圈刚体，按环绕顺序连接并补上首尾连接"),
)


class SSMT_OT_BonePhysicsLinkEdit(bpy.types.Operator):
    bl_idname = "ssmt4.bone_physics_link_edit"
    bl_label = "编辑刚体软连接"
    bl_options = {"INTERNAL", "UNDO"}

    remove: bpy.props.BoolProperty(default=False)
    selection: bpy.props.EnumProperty(items=_LINK_ACTIONS, default="MANUAL")

    @classmethod
    def description(cls, context, properties):
        if properties.remove:
            return "移除当前软连接"
        return next(tip for action, _, tip in _LINK_ACTIONS if action == properties.selection)

    def execute(self, context):
        node = getattr(context, "node", None)
        if getattr(node, "bl_idname", "") != "SSMTNode_PostProcess_BoneMatrix":
            return {"CANCELLED"}
        if self.remove:
            if node.physics_links:
                node.physics_links.remove(min(node.physics_link_index, len(node.physics_links) - 1))
                node.physics_link_index = max(0, min(node.physics_link_index, len(node.physics_links) - 1))
        elif self.selection != "MANUAL":
            try:
                pairs = _selected_soft_links(node, context, closed=self.selection == "RING")
            except ValueError as exc:
                self.report({"WARNING"}, str(exc))
                return {"CANCELLED"}
            if not pairs:
                self.report({"INFO"}, "所选刚体之间的软连接已存在")
                return {"CANCELLED"}
            for first, second in pairs:
                link = node.physics_links.add()
                link.first, link.second = first, second
            node.physics_link_index = len(node.physics_links) - 1
            self.report({"INFO"}, f"已添加 {len(pairs)} 条软连接")
        else:
            node.physics_links.add()
            node.physics_link_index = len(node.physics_links) - 1
        return {"FINISHED"}


class SSMT_UL_BonePhysicsBodies(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active_data, _active_propname, _index):
        columns = layout.split(factor=0.17)
        columns.label(text=" ")
        role = "碰撞" if item.kind == "COLLIDER" else "刚体"
        shape = "凸形" if viewport.uses_compound(item) or viewport.edited_guide(item) else "方盒" if viewport.uses_box(item) else "胶囊"
        columns.label(text=f"{item.slot}    {role}{shape}",
                      icon="MESH_UVSPHERE" if item.kind == "COLLIDER" else "PHYSICS")


class SSMT_BonePhysicsSelfEntry(bpy.types.PropertyGroup):
    body_id: bpy.props.StringProperty(options={"HIDDEN"})


def _dynamic_by_id(node):
    return {item.body_id: item for item in node.physics_bodies if item.body_id and item.kind == "DYNAMIC"}


def self_collision_slots(node):
    targets = _dynamic_by_id(node)
    return tuple(sorted({targets[row.body_id].slot for row in node.physics_self_colliders if row.body_id in targets}))


class SSMT_UL_BonePhysicsSelf(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        body = _dynamic_by_id(data).get(item.body_id)
        layout.label(text=f"骨骼 {body.slot} · 刚体" if body else "不再是刚体", icon="PHYSICS" if body else "ERROR")


class SSMT_OT_BonePhysicsSelfEdit(bpy.types.Operator):
    bl_idname = "ssmt4.bone_physics_self_edit"
    bl_label = "编辑刚体自碰撞名单"
    bl_options = {"INTERNAL", "UNDO"}

    remove: bpy.props.BoolProperty(default=False)

    @classmethod
    def description(cls, context, properties):
        if properties.remove:
            return "移除名单中选中的刚体"
        return "将 3D 视图中选中的本节点生成刚体加入自碰撞名单，可多选"

    def execute(self, context):
        node = getattr(context, "node", None)
        if getattr(node, "bl_idname", "") != "SSMTNode_PostProcess_BoneMatrix":
            return {"CANCELLED"}
        entries = node.physics_self_colliders
        if self.remove:
            if not 0 <= node.physics_self_index < len(entries):
                return {"CANCELLED"}
            entries.remove(node.physics_self_index)
            node.physics_self_index = min(node.physics_self_index, max(0, len(entries) - 1))
            return {"FINISHED"}
        selected = tuple(getattr(context, "selected_objects", ()) or ())
        if not selected:
            self.report({"INFO"}, "请先在 3D 视图选中本节点生成的刚体，可多选")
            return {"CANCELLED"}
        sources = bone_sources(node, context.scene)
        guides = {body.viewport_object: body for body in node.physics_bodies if body.viewport_object}
        registered = {entry.body_id for entry in entries}
        pending = []
        skipped = {}
        for obj in selected:
            body = guides.get(obj)
            if body is None:
                reason = "其他节点或骨架的物理体" if viewport.is_physics_guide(obj) else "非物理物体"
            elif not viewport.guide_matches_source(obj, node, sources.get(body.slot)):
                reason = "未绑定当前骨架的物理体"
            elif body.kind != "DYNAMIC":
                reason = "外部碰撞体（自碰撞只允许刚体）"
            elif body.body_id and body.body_id in registered:
                reason = "已在名单"
            else:
                pending.append(body)
                if body.body_id:
                    registered.add(body.body_id)
                continue
            skipped[reason] = skipped.get(reason, 0) + 1
        details = "、".join(f"{reason} {count} 个" for reason, count in skipped.items())
        if not pending:
            self.report({"INFO"}, f"未添加：{details}")
            return {"CANCELLED"}
        if len(entries) + len(pending) > MAX_SELF_BODIES:
            self.report({"WARNING"}, f"自碰撞名单最多 {MAX_SELF_BODIES} 个刚体，请减少选中数量")
            return {"CANCELLED"}
        for body in pending:
            if not body.body_id:
                body.body_id = uuid.uuid4().hex
            entries.add().body_id = body.body_id
        node.physics_self_index = len(entries) - 1
        summary = f"已添加 {len(pending)} 个刚体"
        self.report({"INFO"}, f"{summary}，跳过：{details}" if details else summary)
        return {"FINISHED"}


class SSMT_OT_BonePhysicsBodyEdit(bpy.types.Operator):
    bl_idname = "ssmt4.bone_physics_body_edit"
    bl_label = "编辑骨骼物理胶囊"
    bl_options = {"INTERNAL", "UNDO"}

    action: bpy.props.EnumProperty(items=(
        ("DYNAMIC", "添加刚体胶囊", ""), ("COLLIDER", "添加碰撞胶囊", ""), ("REMOVE", "删除胶囊", ""),
        ("SYNC", "同步视图胶囊", ""),
        ("PRUNE", "清理失效引用", ""),
        ("APPLY_SCALE", "应用胶囊缩放", ""),
    ))

    def execute(self, context):
        node = getattr(context, "node", None)
        if getattr(node, "bl_idname", "") != "SSMTNode_PostProcess_BoneMatrix":
            return {"CANCELLED"}
        if self.action == "REMOVE":
            if node.physics_bodies:
                index = min(node.physics_index, len(node.physics_bodies) - 1)
                body = node.physics_bodies[index]
                slot = body.slot
                if body.body_id:
                    for i in reversed(range(len(node.physics_self_colliders))):
                        if node.physics_self_colliders[i].body_id == body.body_id:
                            node.physics_self_colliders.remove(i)
                    node.physics_self_index = min(node.physics_self_index, max(0, len(node.physics_self_colliders) - 1))
                viewport.remove_capsule(body)
                node.physics_bodies.remove(index)
                node.physics_index = max(0, index - 1)
                for i in reversed(range(len(node.physics_links))):
                    link = node.physics_links[i]
                    if slot in (link.first, link.second):
                        node.physics_links.remove(i)
                node.physics_link_index = min(node.physics_link_index, max(0, len(node.physics_links) - 1))
            return {"FINISHED"}
        if self.action == "SYNC":
            viewport.sync_capsules(node, context.scene)
            return {"FINISHED"}
        if self.action == "PRUNE":
            from . import node_bone_physics_prune as physics_prune

            before = (len(node.physics_bodies), len(node.physics_links),
                      len(node.physics_self_colliders), len(node.parent_links))
            physics_prune.prune_node(node, threshold=0)
            removed = [
                was - now for was, now in zip(before, (
                    len(node.physics_bodies), len(node.physics_links),
                    len(node.physics_self_colliders), len(node.parent_links),
                ))
            ]
            if any(removed):
                self.report({"INFO"}, "已移除 {} 个胶囊、{} 条软连接、{} 条自碰撞、{} 条父骨关联".format(*removed))
            else:
                self.report({"INFO"}, "没有失效的骨骼引用")
            return {"FINISHED"}
        if self.action == "APPLY_SCALE":
            capsules, from_view = selected_bodies(node, context, verify=True)
            if not from_view or not capsules:
                self.report({"WARNING"}, "先在物体模式选中要应用变换的碰撞体")
                return {"CANCELLED"}
            for body in capsules:
                if body.viewport_object.mode != "OBJECT":
                    self.report({"WARNING"}, "先退出网格编辑，再应用碰撞体变换")
                    return {"CANCELLED"}
                if viewport.scaled_guide_requires_convex(body) and not viewport.has_editable_guide(body):
                    self.report({"WARNING"}, "旧线框的各轴缩放已生效，但不能烘入旧线框，请保留物体缩放")
                    return {"CANCELLED"}
            with viewport.edit_guide_batch(node, context.scene, capsules):
                for body in capsules:
                    viewport.apply_shape_transform(body)
            return {"FINISHED"}
        rigs = [entry.armature for entry in node.rigs if entry.armature] or [node.armature]
        active = getattr(context, "active_object", None)
        armature = active if active and active.type == "ARMATURE" else next((rig for rig in rigs if rig), None)
        selected = getattr(context, "selected_pose_bones", None)
        if not selected and armature is not None:
            selected = [
                pose for pose in armature.pose.bones
                if getattr(pose, "select", getattr(pose.bone, "select", False))
            ]
        bones = [pose.bone for pose in (selected or ()) if re.fullmatch(r"[0-9]+", pose.name)]
        if not bones:
            self.report({"WARNING"}, "先在骨架的姿态模式中选择数字编号的骨骼")
            return {"CANCELLED"}
        known = {item.slot: i for i, item in enumerate(node.physics_bodies)}
        for bone in bones:
            slot = int(bone.name)
            if slot in known:
                index = known[slot]
                item = node.physics_bodies[index]
            else:
                index = len(node.physics_bodies)
                item = node.physics_bodies.add()
                item.slot = slot
                if node.physics_solver == "SPRING":
                    item.allow_deep_overlap = False
                item.length = max(float(bone.length), 0.012)
                item.radius = max(0.005, item.length * 0.23)
            item.kind = self.action
            node.physics_index = index
        viewport.sync_capsules(node, context.scene)
        return {"FINISHED"}


class SSMT_OT_BonePhysicsPreview(bpy.types.Operator):
    bl_idname = "ssmt4.bone_physics_preview"
    bl_label = "导出游戏物理预览"
    bl_description = "按当前蓝图导出并在模组载入时开启物理与胶囊显示"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        node = getattr(context, "node", None)
        if getattr(node, "bl_idname", "") != "SSMTNode_PostProcess_BoneMatrix" or not node.physics_bodies:
            return {"CANCELLED"}
        result = bpy.ops.ssmt.generate_mod_blueprint(
            "INVOKE_DEFAULT", blueprint_name=node.id_data.name, bone_physics_preview_node_name=node.name,
        )
        if "CANCELLED" in result:
            return {"CANCELLED"}
        self.report({"INFO"}, "预览随模组导出，完成后在游戏中按 F10 重载")
        return {"FINISHED"}


def draw_physics(node, layout, context=None):
    box = layout.box()
    box.label(text="实时骨骼物理", icon="PHYSICS")
    box.prop(node, "physics_solver")
    row = box.row(align=True)
    for kind, label in (("COLLIDER", "添加碰撞胶囊"), ("DYNAMIC", "添加刚体胶囊")):
        edit = row.operator(SSMT_OT_BonePhysicsBodyEdit.bl_idname, text=label, icon="ADD")
        edit.action = kind
    if not node.physics_bodies:
        return
    if node.physics_solver == "SPRING" and any(
        body.kind == "DYNAMIC" and body.allow_deep_overlap for body in node.physics_bodies
    ):
        box.label(text="裙摆防穿透请关闭「普通碰撞允许深穿透」", icon="INFO")
    row = box.row(align=True)
    row.prop(node, "physics_viewport_shapes")
    row.operator(SSMT_OT_BonePhysicsBodyEdit.bl_idname, text="同步胶囊", icon="FILE_REFRESH").action = "SYNC"
    row = box.row(align=True)
    row.prop(node, "physics_edit_capsules")
    row.operator(SSMT_OT_BonePhysicsBodyEdit.bl_idname, text="应用碰撞体变换").action = "APPLY_SCALE"
    row = box.row()
    row.template_list(SSMT_UL_BonePhysicsBodies.__name__, "", node, "physics_bodies", node, "physics_index", rows=3)
    row.operator(SSMT_OT_BonePhysicsBodyEdit.bl_idname, text="", icon="REMOVE").action = "REMOVE"
    draw_body_controls(node, box, context if context is not None else bpy.context)
    self_box = box.box()
    self_box.label(text="自碰撞（名单内刚体互撞）")
    self_box.label(text="在 3D 视图选中刚体，然后点 ＋")
    row = self_box.row()
    row.template_list(SSMT_UL_BonePhysicsSelf.__name__, "", node, "physics_self_colliders",
                      node, "physics_self_index", rows=2)
    controls = row.column(align=True)
    controls.operator(SSMT_OT_BonePhysicsSelfEdit.bl_idname, text="", icon="ADD").remove = False
    controls.operator(SSMT_OT_BonePhysicsSelfEdit.bl_idname, text="", icon="REMOVE").remove = True

    links = box.box()
    links.label(text=f"软连接（{len(node.physics_links)}/{MAX_SOFT_LINKS}）· 在 3D 视图多选刚体")
    row = links.row(align=True)
    row.operator(SSMT_OT_BonePhysicsLinkEdit.bl_idname, text="依次连接").selection = "CHAIN"
    row.operator(SSMT_OT_BonePhysicsLinkEdit.bl_idname, text="闭合成环").selection = "RING"
    row = links.row(align=True)
    row.template_list(SSMT_UL_BonePhysicsLinks.__name__, "", node, "physics_links",
                      node, "physics_link_index", rows=2)
    controls = row.column(align=True)
    controls.operator(SSMT_OT_BonePhysicsLinkEdit.bl_idname, text="", icon="ADD")
    controls.operator(SSMT_OT_BonePhysicsLinkEdit.bl_idname, text="", icon="REMOVE").remove = True
    if node.physics_links:
        link = node.physics_links[min(node.physics_link_index, len(node.physics_links) - 1)]
        row = links.row(align=True)
        row.prop(link, "first")
        row.prop(link, "second")
        row = links.row(align=True)
        row.prop(link, "stiffness")
        row.prop(link, "damping")
    row = box.row(align=True)
    row.prop(node, "physics_gravity")
    row.prop(node, "physics_force")
    box.prop(node, "physics_use_substeps")
    if node.physics_use_substeps:
        if node.physics_solver == "RIGID":
            box.prop(node, "physics_adaptive_substeps")
        row = box.row(align=True)
        row.prop(node, "physics_step_hz")
        row.prop(node, "physics_max_substeps")
    else:
        box.prop(node, "physics_frame_steps")
    if node.physics_solver == "RIGID":
        row = box.row(align=True)
        row.prop(node, "physics_joints_per_frame")
        row.prop(node, "physics_joint_iterations")
    row = box.row(align=True)
    row.prop(node, "physics_var")
    row.prop(node, "physics_key")
    row = box.row(align=True)
    row.prop(node, "physics_debug_var")
    row.prop(node, "physics_debug_key")
    row = box.row(align=True)
    row.prop(node, "physics_on_load")
    row.prop(node, "physics_debug_on_load")
    box.prop(node, "physics_reset_key")
    active = viewport.is_running(node)
    preparing = viewport.is_preparing(node)
    box.operator(viewport.SSMT_OT_BonePhysicsViewportPreview.bl_idname,
                 text=viewport.preview_button_label(node), icon="TIME" if preparing else "PAUSE" if active else "PLAY")
    if error := viewport.preview_error(node):
        box.label(text=error, icon="ERROR")
    box.operator(SSMT_OT_BonePhysicsPreview.bl_idname, icon="HIDE_OFF")


def physics_controls(node, reserved):
    play, debug = map(variable_name, (node.physics_var, node.physics_debug_var))
    names = {name.casefold() for name in reserved}
    if play.casefold() == debug.casefold() or any(
        name.casefold() in names or name.casefold().startswith("$ssmt_") for name in (play, debug)
    ):
        raise ValueError("物理开关、显示开关、动画和定身变量需要使用独立名称")
    try:
        keys = tuple(map(hotkey_value, (node.physics_key, node.physics_debug_key, node.physics_reset_key)))
    except ValueError as exc:
        raise ValueError("物理快捷键格式无效，请使用 Ctrl+Alt+P 或 VK_F7 等按键名称") from exc
    if len({key.casefold() for key in keys if key}) != sum(bool(key) for key in keys):
        raise ValueError("物理快捷键不能重复")
    return play, debug, *keys


def bone_sources(node, scene):
    linked = list(dict.fromkeys(item.armature for item in (node.rigs or (node,)) if item.armature))
    workspaces = {str(arm.get("Workspace", "")) for arm in linked}
    imports = [obj for obj in scene.objects if obj.type == "ARMATURE" and obj not in linked
               and obj.get(WORKSPACE_IMPORT_RIG_MARKER) and obj.get("Workspace", "") in workspaces]
    return {
        int(bone.name): (armature, bone)
        for armature in (*imports, *linked) for bone in armature.data.bones
        if re.fullmatch(r"[0-9]+", bone.name)
    }


def _selected_soft_links(node, context, *, closed):
    selected, from_view = selected_bodies(node, context)
    if not from_view or not selected:
        raise ValueError("请先在 3D 视图选中本节点的刚体")
    sources = bone_sources(node, context.scene)
    counts = Counter(body.slot for body in node.physics_bodies)
    centers = {}
    for body in selected:
        source = sources.get(body.slot)
        if body.kind != "DYNAMIC" or not viewport.guide_matches_source(body.viewport_object, node, source):
            continue
        if counts[body.slot] > 1:
            raise ValueError(f"骨骼 {body.slot} 配置了多个物理体，请先消除重复编号")
        armature, bone = source
        center, _ = _body_center(body, armature.matrix_world @ bone.matrix_local, bone, False)
        centers[body.slot] = tuple(center)
    existing = {tuple(sorted((link.first, link.second))) for link in node.physics_links}
    pending = [pair for pair in soft_link_path(centers, closed=closed) if tuple(sorted(pair)) not in existing]
    if len(node.physics_links) + len(pending) > MAX_SOFT_LINKS:
        raise ValueError(f"新增 {len(pending)} 条会超过 {MAX_SOFT_LINKS} 条软连接上限，本次未添加")
    return pending


def _body_center(item, bind, bone, mirror, preview_geometry=None):
    """Use the same rest centers for selection ordering and exported link lengths."""
    local_center = viewport.shape_offset(item) if item else Vector()
    if item and viewport.uses_compound(item):
        bake = bake_source if preview_geometry is None else preview_geometry.source
        compound = bake(item.compound_collection, mirror)
        offset = bind.to_3x3() @ local_center
        if mirror:
            offset.x = -offset.x
        return Vector(compound.center) + offset, compound
    if item:
        local_center.y += bone.length / 2
        if viewport.edited_guide(item) or viewport.scaled_guide_requires_convex(item):
            seed = None if viewport.has_editable_guide(item) else viewport.analytic_guide_seed(item)
            bake = bake_guide_shape if preview_geometry is None else preview_geometry.guide
            compound = bake(item.viewport_object, bind, local_center, mirror, seed=seed)
            return Vector(compound.center), compound
    center = bind @ local_center
    if mirror:
        center.x = -center.x
    return center, None


def build_bone_physics(node, scene, rigs, capacity, mirror_x, reserved, *, preview_geometry=None):
    transforms = {}
    parents = {}
    worlds = {}
    for slot, (armature, bone) in bone_sources(node, scene).items():
        if armature not in worlds:
            worlds[armature] = armature.matrix_world.copy(), mirror_x(armature)
        world, mirror = worlds[armature]
        transforms[slot] = (world, bone, mirror)
        authored_parent = bone.parent
        while authored_parent is not None and not re.fullmatch(r"[0-9]+", authored_parent.name):
            authored_parent = authored_parent.parent
        if authored_parent is not None:
            parents[slot] = int(authored_parent.name)
    for entry in rigs:
        parents.update(entry[1])

    settings = {}
    for item in node.physics_bodies:
        if item.slot in settings:
            raise ValueError(f"骨骼 {item.slot} 配置了多个胶囊")
        if item.shape == "CAPSULE" and not viewport.edited_guide(item) and item.length < 2 * item.radius:
            raise ValueError(f"骨骼 {item.slot} 的胶囊总长需要大于或等于直径")
        settings[item.slot] = item
    actors = {}
    for slot, item in settings.items():
        if item.kind == "DYNAMIC":
            parent = parents.get(slot, -1)
            if parent >= 0 and parent not in settings:
                actors.setdefault(parent, None)
        actors[slot] = item

    spring_bones = node.physics_solver == "SPRING"
    capsules = []
    for slot, item in sorted(actors.items()):
        if slot not in transforms:
            raise ValueError(f"骨骼物理找不到编号 {slot} 的绑定姿势")
        world, bone, mirror = transforms[slot]
        bind = world @ bone.matrix_local
        head = bind.translation.copy()
        axis = bind.to_3x3() @ Vector((0, 1, 0))
        scale = axis.length
        axis.normalize()
        center, compound = _body_center(item, bind, bone, mirror, preview_geometry)
        side = (bind.to_3x3() @ Vector((1, 0, 0))).normalized()
        if mirror:
            head.x, axis.x = -head.x, -axis.x
            side.x = -side.x
        radius, length = viewport.capsule_dimensions(item) if item else (0., 0.)
        collision_box = None
        if compound is not None:
            if not math.isfinite(scale) or scale <= 1e-8:
                raise ValueError(f"骨骼 {slot} 的绑定缩放无效，无法构建组合凸形")
            # Compound vertices are baked in bind world units already.
            radius, length = compound.radius / scale, 0.0
        elif item and viewport.uses_box(item):
            dimensions, corner = viewport.box_dimensions(item)
            collision_box = RoundedBox(tuple(size * scale * .5 for size in dimensions),
                                       tuple(side), corner * scale)
            radius = min(dimensions[0], dimensions[2]) * .5
            length = 2.0 * radius
        parent = parents.get(slot, -1)
        visited = {slot}
        while parent >= 0:
            if parent in visited:
                raise ValueError(f"骨骼物理的父骨链存在循环：{parent}")
            if parent in actors:
                break
            visited.add(parent)
            parent = parents.get(parent, -1)
        pin_translation = bool(not spring_bones and item and item.kind == "DYNAMIC" and item.pin_translation)
        parent_body = actors.get(parent)
        if pin_translation and parent_body and parent_body.kind == "DYNAMIC":
            raise ValueError(f"骨骼 {slot} 的锁定挂点需要连接到动画父骨")
        capsules.append(Capsule(
            slot, parent,
            (2 if item.kind == "DYNAMIC" else 1) if item else 0,
            tuple(center), tuple(axis), tuple(head),
            scale * radius, scale * max(0.0, length / 2 - radius),
            item.mass if item else 0, item.damping if item else 0, item.stiffness if item else 0,
            item.static_friction if item else 0, item.angle if item else 0,
            item.gravity_scale if item else 1,
            pin_translation=pin_translation,
            air_drag=item.air_drag if item and item.kind == "DYNAMIC" else 0.0,
            twist_limit=item.twist_angle if item and item.kind == "DYNAMIC" and item.limit_twist else None,
            recovery_gap=item.recovery_gap if not spring_bones and item and item.kind == "DYNAMIC" else 0.0,
            dynamic_friction=item.dynamic_friction if item else None,
            restitution=item.restitution if item else 0.0,
            group_layers=item.group_layers if item else 1,
            collision_layers=item.collision_layers if item else 0xFFFF,
            linear_limit=(tuple(item.linear_lower), tuple(item.linear_upper))
            if not spring_bones and item and item.kind == "DYNAMIC" and item.limit_linear else None,
            box=collision_box, compound=compound,
            allow_deep_overlap=item.allow_deep_overlap if item and item.kind == "DYNAMIC" else True,
            allow_self_deep_overlap=bool(item and item.kind == "DYNAMIC" and item.allow_self_deep_overlap),
        ))
    return BonePhysics(
        tuple(capsules), build_followers(capsules, parents, capacity), *physics_controls(node, reserved),
        node.physics_on_load, node.physics_debug_on_load, node.physics_gravity, node.physics_force,
        node.physics_step_hz, node.physics_max_substeps, node.physics_joint_iterations,
        use_substeps=node.physics_use_substeps,
        adaptive_substeps=node.physics_adaptive_substeps,
        frame_steps=node.physics_frame_steps,
        joints_per_frame=node.physics_joints_per_frame,
        soft_links=tuple(SoftLink(row.first, row.second, row.stiffness, row.damping)
                         for row in node.physics_links),
        self_collision_slots=self_collision_slots(node),
        spring_bones=spring_bones,
    )


CLASSES = (SSMT_BonePhysicsBody, SSMT_BonePhysicsBatchSettings, SSMT_BonePhysicsLink, SSMT_UL_BonePhysicsLinks, SSMT_OT_BonePhysicsLinkEdit,
           SSMT_UL_BonePhysicsBodies, SSMT_OT_BonePhysicsBodyEdit,
           SSMT_BonePhysicsSelfEntry, SSMT_UL_BonePhysicsSelf, SSMT_OT_BonePhysicsSelfEdit,
           SSMT_OT_BonePhysicsPreview, viewport.SSMT_OT_BonePhysicsViewportPreview)

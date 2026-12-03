import re

import bpy
from bpy.types import NodeTree, Node, NodeSocket
from bpy.props import StringProperty

from ..common.global_config import GlobalConfig
from ..common.object_prefix_helper import ObjectPrefixHelper

from .anim_driver_base import ANIM_DRIVER_INPUT_SOCKET_NAME, ANIM_DRIVER_OUTPUT_SOCKET_NAME
from .node_base import SSMTBlueprintTree, SSMTNodeBase, refresh_blueprint_node_colors


_RESULT_OUTPUT_NODE_TYPES = {
    'SSMTNode_Result_Output',
    'SSMTNode_Result_Output_NTMIModImp',
}


def _is_result_output_node(node):
    return getattr(node, "bl_idname", "") in _RESULT_OUTPUT_NODE_TYPES


def _is_dynamic_socket_node(node):
    return getattr(node, "bl_idname", "") in {
        'SSMTNode_Object_Group', 'SSMTNode_Transparency',
    } or _is_result_output_node(node)


def _get_active_blueprint_tree(context):
    """获取当前活动的蓝图节点树
    
    使用多种检测方式确定用户当前正在操作的蓝图：
    1. 检查当前窗口中是否有节点编辑器区域（优先）
    2. 检查所有窗口中有激活区域的节点编辑器
    3. 检查任何窗口中正在编辑的节点树
    4. 回退到 GlobalConfig 配置的默认蓝图
    
    Returns:
        NodeTree or None: 当前活动的蓝图节点树
    """
    def is_valid_blueprint(tree):
        return tree and tree.bl_idname == 'SSMTBlueprintTreeType'
    
    def get_tree_from_space(space):
        if space.type != 'NODE_EDITOR':
            return None
        tree = getattr(space, "edit_tree", None)
        if is_valid_blueprint(tree):
            return tree
        tree = getattr(space, "node_tree", None)
        if is_valid_blueprint(tree):
            return tree
        return None
    
    current_window = getattr(context, 'window', None)
    if current_window:
        for area in current_window.screen.areas:
            if area.type == 'NODE_EDITOR':
                for space in area.spaces:
                    tree = get_tree_from_space(space)
                    if tree:
                        return tree
    
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'NODE_EDITOR':
                for space in area.spaces:
                    tree = get_tree_from_space(space)
                    if tree:
                        return tree
    
    GlobalConfig.read_from_main_json_ssmt4()
    workspace_name = f"{GlobalConfig.workspacename}" if GlobalConfig.workspacename else "SSMT_Mod_Logic"
    fallback_tree = bpy.data.node_groups.get(workspace_name)
    if is_valid_blueprint(fallback_tree):
        return fallback_tree
    
    return None


def _sort_objects_by_trailing_number(objects):
    """根据物体名称中的数字进行排序

    优先按末尾 _数字 排序（如 _001, _002），
    若不匹配则提取名称中所有数字段作为元组排序，
    以支持 LOD0.xxx-55002-0.身体.004_010_透明0.75 这类复杂名称。

    Args:
        objects: bpy.types.Object 列表

    Returns:
        排序后的物体列表
    """
    def get_sort_key(obj):
        name = obj.name
        # 优先匹配末尾 _数字
        match = re.search(r'_([0-9]+)$', name)
        if match:
            return (0, (int(match.group(1)),))
        # 提取所有数字段作为元组排序
        numbers = re.findall(r'[0-9]+', name)
        if numbers:
            return (1, tuple(int(n) for n in numbers))
        return (2, (0,))

    return sorted(objects, key=get_sort_key)


def _add_node_entry(layout, text, icon, node_type):
    try:
        layout.operator("node.add_node", text=text, icon=icon).type = node_type
    except Exception:
        pass


def _get_or_create_blueprint_tree(context):
    node_tree = _get_active_blueprint_tree(context)
    if node_tree:
        return node_tree

    GlobalConfig.read_from_main_json_ssmt4()
    tree_name = GlobalConfig.workspacename or "SSMT_Mod_Logic"
    tree = bpy.data.node_groups.get(tree_name)
    if tree and tree.bl_idname == 'SSMTBlueprintTreeType':
        return tree

    tree = bpy.data.node_groups.new(name=tree_name, type='SSMTBlueprintTreeType')
    tree.use_fake_user = True
    return tree


def _get_new_node_location(node_tree, x_padding: float = 220.0, y_step: float = 180.0):
    if not node_tree.nodes:
        return (0.0, 0.0)

    max_x = max(node.location.x + getattr(node, "width", 200) for node in node_tree.nodes)
    min_y = min(node.location.y for node in node_tree.nodes)
    return (max_x + x_padding, min_y - y_step)


def _extract_target_hash_from_name(object_name: str) -> str:
    if not object_name:
        return ""

    prefix_info = ObjectPrefixHelper.extract_prefix_info(object_name)
    if prefix_info:
        return prefix_info[0]

    match = re.match(r'^([a-f0-9]{8}-[a-f0-9]+(?:-[a-f0-9]+)?)', object_name)
    if match:
        return match.group(1)

    match = re.match(r'^([a-f0-9]{8})', object_name)
    if match:
        return match.group(1)

    return ""


def _append_rename_rule(node, search_str: str, replace_str: str) -> bool:
    for rule in getattr(node, 'rename_rules', []):
        if getattr(rule, 'search_str', '') == search_str and getattr(rule, 'replace_str', '') == replace_str:
            return False

    rule = node.rename_rules.add()
    rule.name = f"Rule_{len(node.rename_rules):03d}"
    rule.search_str = search_str
    rule.replace_str = replace_str
    node.active_rule_index = len(node.rename_rules) - 1
    return True


def _get_unique_collection_name(base_name: str) -> str:
    if base_name not in bpy.data.collections:
        return base_name

    suffix = 1
    while True:
        collection_name = f"{base_name}_{suffix:03d}"
        if collection_name not in bpy.data.collections:
            return collection_name
        suffix += 1


def _create_source_collection_for_vg_match(context, source_objects, target_obj):
    valid_sources = [obj for obj in source_objects if obj and obj.type == 'MESH' and obj.data]
    if len(valid_sources) == 1:
        return None, False

    if not valid_sources:
        return None, False

    base_name = f"VGMatchSources_{target_obj.name}" if target_obj else "VGMatchSources"
    if len(base_name) > 56:
        base_name = base_name[:56]

    collection_name = _get_unique_collection_name(base_name)
    source_collection = bpy.data.collections.new(collection_name)
    context.scene.collection.children.link(source_collection)
    source_collection["ssmt_vg_match_source_count"] = len(valid_sources)

    for source_obj in valid_sources:
        if source_collection not in source_obj.users_collection:
            source_collection.objects.link(source_obj)

    return source_collection, True


def _get_socket_index(sockets, target_socket):
    for i, socket in enumerate(sockets):
        if socket == target_socket:
            return i
    return None


def _copy_scalar_and_collection_properties(source_node, target_node):
    property_blacklist = {
        'name', 'label', 'location', 'width', 'height', 'dimensions',
        'select', 'show_options', 'show_preview',
        'parent', 'use_custom_color', 'color', 'type', 'inputs', 'outputs',
        'internal_links', 'rna_type', 'bl_idname', 'id_data'
    }

    for prop_name in source_node.bl_rna.properties.keys():
        if prop_name in property_blacklist:
            continue

        prop = source_node.bl_rna.properties[prop_name]
        if prop.is_readonly:
            continue

        try:
            if prop.type in {'STRING', 'INT', 'FLOAT', 'BOOLEAN', 'ENUM'}:
                setattr(target_node, prop_name, getattr(source_node, prop_name))
            elif prop.type == 'COLLECTION':
                source_collection = getattr(source_node, prop_name, None)
                target_collection = getattr(target_node, prop_name, None)
                if source_collection is None or target_collection is None:
                    continue

                try:
                    while len(target_collection) > 0:
                        target_collection.remove(len(target_collection) - 1)
                except Exception:
                    pass

                for source_item in source_collection:
                    target_item = target_collection.add()
                    for item_prop_name in source_item.bl_rna.properties.keys():
                        item_prop = source_item.bl_rna.properties[item_prop_name]
                        if item_prop.is_readonly:
                            continue
                        if item_prop.type not in {'STRING', 'INT', 'FLOAT', 'BOOLEAN', 'ENUM'}:
                            continue
                        try:
                            setattr(target_item, item_prop_name, getattr(source_item, item_prop_name))
                        except Exception:
                            continue
        except Exception:
            continue


def _copy_custom_id_properties(source_node, target_node):
    try:
        property_keys = list(source_node.keys())
    except Exception:
        return

    for prop_name in property_keys:
        if prop_name == "_RNA_UI":
            continue
        try:
            target_node[prop_name] = source_node[prop_name]
        except Exception:
            continue


def _copy_node_location(location):
    copy_method = getattr(location, "copy", None)
    if callable(copy_method):
        try:
            return copy_method()
        except Exception:
            pass
    return location


def _copy_named_collection_items(source_collection, target_collection, field_names):
    if source_collection is None or target_collection is None:
        return

    try:
        while len(target_collection) > 0:
            target_collection.remove(len(target_collection) - 1)
    except Exception:
        pass

    for source_item in list(source_collection):
        try:
            target_item = target_collection.add()
        except Exception:
            break
        for field_name in field_names:
            if not hasattr(source_item, field_name) or not hasattr(target_item, field_name):
                continue
            try:
                setattr(target_item, field_name, getattr(source_item, field_name))
            except Exception:
                continue


def _sync_anim_driver_conversion_state(source_node, target_node):
    scalar_fields = (
        "auto_index",
        "frame_start",
        "frame_end",
        "play_total_duration",
        "default_paused",
        "custom_paused_var",
        "reverse_playback",
        "loop_playback",
        "hold_end_value",
        "use_float_interval",
        "use_continuous_shapekey_mode",
        "continuous_target_object",
        "continuous_shape_key_prefix_filter",
        "driven_variable",
        "driven_variable_list_active",
        "continuous_shape_key_items_active",
        "assigned_continuous_index_variable_name",
        "custom_continuous_index_variable_name",
        "continuous_index_var_initialized",
    )

    for field_name in scalar_fields:
        if not hasattr(source_node, field_name) or not hasattr(target_node, field_name):
            continue
        try:
            setattr(target_node, field_name, getattr(source_node, field_name))
        except Exception:
            continue

    _copy_named_collection_items(
        getattr(source_node, "driven_variable_list", None),
        getattr(target_node, "driven_variable_list", None),
        ("variable_name",),
    )
    _copy_named_collection_items(
        getattr(source_node, "continuous_shape_key_items", None),
        getattr(target_node, "continuous_shape_key_items", None),
        ("shape_key_name", "variable_name"),
    )


def _resolve_converted_node_label(source_node):
    source_label = str(getattr(source_node, "label", "") or "")
    source_default_label = str(getattr(source_node, "bl_label", "") or "")
    if not source_label:
        return ""
    if source_label == source_default_label:
        return ""
    return source_label


def _rename_converted_anim_driver_node(target_node):
    target_title = str(getattr(target_node, "bl_label", "") or "").strip()
    if not target_title:
        return

    try:
        target_node.name = target_title
    except Exception:
        pass

    try:
        target_node.label = target_title
    except Exception:
        pass


def _ensure_input_count(node, required_inputs: int):
    while len(node.inputs) < required_inputs:
        try:
            node.inputs.new('SSMTSocketObject', f"Input {len(node.inputs) + 1}")
        except Exception:
            break


def _create_nested_blueprint_name(parent_tree_name: str) -> str:
    base_name = f"{parent_tree_name}_嵌套蓝图"
    if base_name not in bpy.data.node_groups:
        return base_name

    index = 1
    while True:
        nested_name = f"{base_name}_{index:03d}"
        if nested_name not in bpy.data.node_groups:
            return nested_name
        index += 1


class SSMT_OT_CreateGroupFromSelection(bpy.types.Operator):
    bl_idname = "ssmt.create_group_from_selection"
    bl_label = "将所选物体新建到组节点"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected_objects = context.selected_objects
        if not selected_objects:
            self.report({'WARNING'}, "没有选择任何物体")
            return {'CANCELLED'}

        node_tree = _get_active_blueprint_tree(context)

        if not node_tree:
            self.report({'WARNING'}, "未找到当前活动的蓝图，请先在节点编辑器中打开蓝图")
            return {'CANCELLED'}

        base_x = 0
        base_y = 0
        if node_tree.nodes:
             pass

        for node in node_tree.nodes:
            node.select = False

        group_node = node_tree.nodes.new(type='SSMTNode_Object_Group')
        group_node.location = (base_x + 400, base_y)
        group_node.select = True

        for i, obj in enumerate(selected_objects):
            obj_node = node_tree.nodes.new(type='SSMTNode_Object_Info')
            obj_node.location = (base_x, base_y - i * 150)
            obj_node.select = True

            obj_node.object_name = obj.name

            target_socket = None
            if len(group_node.inputs) > 0:
                 target_socket = group_node.inputs[-1]

            if target_socket:
                node_tree.links.new(obj_node.outputs[0], target_socket)
                group_node.update()

        self.report({'INFO'}, f"已将 {len(selected_objects)} 个物体添加到蓝图 '{node_tree.name}'")
        return {'FINISHED'}


class SSMT_OT_CreateInternalSwitch(bpy.types.Operator):
    bl_idname = "ssmt.create_internal_switch"
    bl_label = "创建内部切换"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        selected_objects = context.selected_objects
        if not selected_objects:
            self.report({'WARNING'}, "没有选择任何物体")
            return {'CANCELLED'}

        node_tree = _get_active_blueprint_tree(context)

        if not node_tree:
            self.report({'WARNING'}, "未找到当前活动的蓝图，请先在节点编辑器中打开蓝图")
            return {'CANCELLED'}

        nodes = node_tree.nodes
        links = node_tree.links

        base_x = 0
        base_y = 0
        if nodes:
            max_x = max([node.location.x + node.width for node in nodes])
            base_x = max_x + 200

        for node in nodes:
            node.select = False

        sorted_objects = _sort_objects_by_trailing_number(selected_objects)

        swap_node = nodes.new(type='SSMTNode_ObjectSwap')
        swap_node.location = (base_x + 600, base_y)
        swap_node.input_slot_count = len(sorted_objects)

        obj_nodes = []
        for i, obj in enumerate(sorted_objects):
            obj_node = nodes.new(type='SSMTNode_Object_Info')
            obj_node.location = (base_x, base_y - i * 150)
            obj_node.object_name = obj.name
            obj_node.select = True
            obj_nodes.append(obj_node)

            if i < len(swap_node.inputs):
                links.new(obj_node.outputs[0], swap_node.inputs[i])

        swap_node.select = True

        self.report({'INFO'}, f"已在蓝图 '{node_tree.name}' 中创建 {len(obj_nodes)} 个物体节点并连接到切换节点")
        return {'FINISHED'}


class SSMT_OT_QuickAddRenameRule(bpy.types.Operator):
    bl_idname = "ssmt.quick_add_rename_rule"
    bl_label = "快速添加重命名规则"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        active_obj = getattr(context, 'active_object', None)
        if not active_obj:
            return False
        selected_objects = getattr(context, 'selected_objects', [])
        return len(selected_objects) == 2 and active_obj in selected_objects

    def execute(self, context):
        target_obj = context.active_object
        source_candidates = [obj for obj in context.selected_objects if obj != target_obj]
        if len(source_candidates) != 1:
            self.report({'ERROR'}, "请选择两个物体，且活动物体作为目标物体")
            return {'CANCELLED'}

        source_obj = source_candidates[0]
        source_prefix_info = ObjectPrefixHelper.extract_prefix_info(source_obj.name)
        target_prefix_info = ObjectPrefixHelper.extract_prefix_info(target_obj.name)

        if not source_prefix_info or not target_prefix_info:
            self.report({'ERROR'}, "无法从所选物体名称中提取前缀，请确认名称包含可识别前缀")
            return {'CANCELLED'}

        search_str = source_prefix_info[0]
        replace_str = target_prefix_info[0]
        if not search_str or not replace_str:
            self.report({'ERROR'}, "提取到的前缀为空，无法生成重命名规则")
            return {'CANCELLED'}

        node_tree = _get_or_create_blueprint_tree(context)
        rename_nodes = [node for node in node_tree.nodes if node.bl_idname == 'SSMTNode_Object_Rename']
        created_node = None
        if not rename_nodes:
            new_location = _get_new_node_location(node_tree)
            created_node = node_tree.nodes.new(type='SSMTNode_Object_Rename')
            created_node.location = new_location
            rename_nodes = [created_node]

        added_count = 0
        duplicate_count = 0
        for node in rename_nodes:
            if _append_rename_rule(node, search_str, replace_str):
                added_count += 1
            else:
                duplicate_count += 1

        for node in node_tree.nodes:
            node.select = False
        active_node = created_node or rename_nodes[0]
        active_node.select = True
        node_tree.nodes.active = active_node

        mapping_str = f"{search_str} >>> {replace_str}"
        if added_count == 0:
            self.report({'INFO'}, f"重命名规则已存在: {mapping_str}")
        else:
            extra = f"，跳过重复 {duplicate_count} 个节点" if duplicate_count else ""
            self.report({'INFO'}, f"已添加重命名规则: {mapping_str}，影响 {added_count} 个节点{extra}")
        return {'FINISHED'}


class SSMT_OT_QuickAddVertexGroupMatch(bpy.types.Operator):
    bl_idname = "ssmt.quick_add_vertex_group_match"
    bl_label = "快速添加顶点组匹配"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        active_obj = getattr(context, 'active_object', None)
        if not active_obj or active_obj.type != 'MESH':
            return False
        selected_objects = getattr(context, 'selected_objects', [])
        non_active = [obj for obj in selected_objects if obj != active_obj and obj.type == 'MESH']
        return len(non_active) >= 1

    def execute(self, context):
        target_obj = context.active_object
        source_objects = [obj for obj in context.selected_objects if obj != target_obj and obj.type == 'MESH']
        if not source_objects:
            self.report({'ERROR'}, "请至少选择一个非活动网格物体作为源物体")
            return {'CANCELLED'}

        source_collection, is_collection_mode = _create_source_collection_for_vg_match(context, source_objects, target_obj)

        node_tree = _get_or_create_blueprint_tree(context)
        new_location = _get_new_node_location(node_tree)
        match_node = node_tree.nodes.new(type='SSMTNode_VertexGroupMatch')
        match_node.location = new_location
        if is_collection_mode and source_collection:
            match_node.source_collection = source_collection.name
            match_node.source_object = ""
        else:
            match_node.source_object = source_objects[0].name
            match_node.source_collection = ""
        match_node.target_object = target_obj.name
        match_node.match_threshold = 0.06
        match_node.use_chamfer_matching = False
        match_node.use_shape_key = True
        match_node.create_debug_objects = True
        match_node.rename_format = True
        match_node.target_hash = _extract_target_hash_from_name(target_obj.name)

        for node in node_tree.nodes:
            node.select = False
        match_node.select = True
        node_tree.nodes.active = match_node

        rename_map, message = match_node.execute_match(context)
        if rename_map is None:
            self.report({'ERROR'}, message)
            return {'CANCELLED'}

        source_suffix = f"，已创建源合集: {source_collection.name}" if is_collection_mode and source_collection else ""
        hash_suffix = f"，目标哈希: {match_node.target_hash}" if match_node.target_hash else ""
        self.report({'INFO'}, f"{message}{source_suffix}{hash_suffix}")
        return {'FINISHED'}


class SSMT_OT_GroupNodesToNestedBlueprint(bpy.types.Operator):
    bl_idname = "ssmt.group_nodes_to_nested_blueprint"
    bl_label = "打组到嵌套蓝图"
    bl_options = {'REGISTER', 'UNDO'}

    blueprint_name: StringProperty(
        name="嵌套蓝图名称",
        description="新建嵌套蓝图的名称",
        default=""
    )

    @classmethod
    def poll(cls, context):
        space_data = getattr(context, 'space_data', None)
        if not space_data or space_data.type != 'NODE_EDITOR':
            return False

        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
            return False

        selected_nodes = [node for node in node_tree.nodes if node.select and node.bl_idname != 'NodeFrame']
        return len(selected_nodes) > 0

    def invoke(self, context, event):
        space_data = context.space_data
        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not self.blueprint_name:
            self.blueprint_name = _create_nested_blueprint_name(node_tree.name)
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "blueprint_name")
        layout.label(text="限制: 不支持外部输入，且外部输出需来自同一末端节点", icon='INFO')

    def execute(self, context):
        space_data = context.space_data
        parent_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not parent_tree or parent_tree.bl_idname != 'SSMTBlueprintTreeType':
            self.report({'ERROR'}, "当前不在 SSMT 蓝图编辑器中")
            return {'CANCELLED'}

        selected_nodes = [node for node in parent_tree.nodes if node.select and node.bl_idname != 'NodeFrame']
        if not selected_nodes:
            self.report({'WARNING'}, "请先选择要打组的节点")
            return {'CANCELLED'}

        selected_set = set(selected_nodes)

        unsupported_nodes = [
            node for node in selected_nodes
            if _is_result_output_node(node) or node.bl_idname.startswith('SSMTNode_PostProcess_')
        ]
        if unsupported_nodes:
            names = ', '.join(node.name for node in unsupported_nodes[:4])
            self.report({'ERROR'}, f"当前不支持将输出节点或后处理节点打入嵌套蓝图: {names}")
            return {'CANCELLED'}

        if not self.blueprint_name.strip():
            self.report({'ERROR'}, "请输入嵌套蓝图名称")
            return {'CANCELLED'}

        if self.blueprint_name in bpy.data.node_groups:
            self.report({'ERROR'}, f"蓝图 '{self.blueprint_name}' 已存在，请换一个名称")
            return {'CANCELLED'}

        external_input_links = []
        external_output_links = []
        internal_links = []

        for link in parent_tree.links:
            from_selected = link.from_node in selected_set
            to_selected = link.to_node in selected_set
            if from_selected and to_selected:
                internal_links.append(link)
            elif (not from_selected) and to_selected:
                external_input_links.append(link)
            elif from_selected and (not to_selected):
                external_output_links.append(link)

        if external_input_links:
            offending = ', '.join(f"{link.from_node.name}->{link.to_node.name}" for link in external_input_links[:4])
            self.report({'ERROR'}, f"选区存在外部输入，当前嵌套节点无法承接输入: {offending}")
            return {'CANCELLED'}

        if not external_output_links:
            self.report({'ERROR'}, "选区没有对外输出，无法在父蓝图中替换为嵌套节点")
            return {'CANCELLED'}

        exit_nodes = {link.from_node for link in external_output_links}
        if len(exit_nodes) != 1:
            names = ', '.join(node.name for node in list(exit_nodes)[:4])
            self.report({'ERROR'}, f"当前只支持单一出口节点的打组，检测到多个出口: {names}")
            return {'CANCELLED'}

        exit_node = next(iter(exit_nodes))
        exit_socket_indices = {_get_socket_index(exit_node.outputs, link.from_socket) for link in external_output_links}
        exit_socket_indices.discard(None)
        if len(exit_socket_indices) != 1:
            self.report({'ERROR'}, "当前只支持同一出口节点的同一输出口向外连接")
            return {'CANCELLED'}

        exit_socket_index = next(iter(exit_socket_indices))

        external_targets = []
        for link in external_output_links:
            to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
            if to_socket_index is None:
                continue
            external_targets.append((link.to_node, to_socket_index))

        nested_tree = bpy.data.node_groups.new(self.blueprint_name, 'SSMTBlueprintTreeType')
        nested_tree.use_fake_user = True

        min_x = min(node.location.x for node in selected_nodes)
        min_y = min(node.location.y for node in selected_nodes)
        created_nodes = {}

        dynamic_classes = set()
        for source_node in selected_nodes:
            if _is_dynamic_socket_node(source_node):
                dynamic_classes.add(type(source_node))

        saved_updates = {}
        for cls in dynamic_classes:
            if hasattr(cls, 'update'):
                saved_updates[cls] = cls.update
                cls.update = lambda self: None

        try:
            for index, source_node in enumerate(selected_nodes):
                new_node = nested_tree.nodes.new(type=source_node.bl_idname)
                new_node.location = (
                    source_node.location.x - min_x,
                    source_node.location.y - min_y,
                )
                new_node.width = source_node.width
                new_node.label = source_node.label

                try:
                    new_node.name = source_node.name
                except Exception:
                    pass

                _copy_scalar_and_collection_properties(source_node, new_node)
                created_nodes[source_node] = new_node

            required_input_counts = {}
            for link in internal_links:
                source_copy = created_nodes.get(link.from_node)
                target_copy = created_nodes.get(link.to_node)
                if not source_copy or not target_copy:
                    continue
                to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
                if to_socket_index is None:
                    continue
                required_input_counts[target_copy] = max(required_input_counts.get(target_copy, 0), to_socket_index + 1)

            for node, required_count in required_input_counts.items():
                _ensure_input_count(node, required_count)

            for link in internal_links:
                source_copy = created_nodes.get(link.from_node)
                target_copy = created_nodes.get(link.to_node)
                if not source_copy or not target_copy:
                    continue
                from_socket_index = _get_socket_index(link.from_node.outputs, link.from_socket)
                to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
                if from_socket_index is None or to_socket_index is None:
                    continue
                if from_socket_index >= len(source_copy.outputs) or to_socket_index >= len(target_copy.inputs):
                    continue
                nested_tree.links.new(source_copy.outputs[from_socket_index], target_copy.inputs[to_socket_index])
        finally:
            for cls, original_update in saved_updates.items():
                cls.update = original_update

            for node in created_nodes.values():
                if _is_dynamic_socket_node(node):
                    try:
                        node.update()
                    except Exception:
                        pass

        nested_output = nested_tree.nodes.new('SSMTNode_Result_Output')
        nested_output.label = "嵌套输出"

        exit_copy = created_nodes.get(exit_node)
        if not exit_copy or exit_socket_index >= len(exit_copy.outputs):
            bpy.data.node_groups.remove(nested_tree, do_unlink=True)
            self.report({'ERROR'}, "创建嵌套蓝图失败，未找到有效的出口节点拷贝")
            return {'CANCELLED'}

        _ensure_input_count(nested_output, 1)
        nested_tree.links.new(exit_copy.outputs[exit_socket_index], nested_output.inputs[0])

        max_x = max(node.location.x + getattr(node, 'width', 200) for node in created_nodes.values()) if created_nodes else 0
        avg_y = sum(node.location.y for node in created_nodes.values()) / len(created_nodes) if created_nodes else 0
        nested_output.location = (max_x + 260, avg_y)

        center_x = sum(node.location.x for node in selected_nodes) / len(selected_nodes)
        center_y = sum(node.location.y for node in selected_nodes) / len(selected_nodes)
        nest_node = parent_tree.nodes.new('SSMTNode_Blueprint_Nest')
        nest_node.location = (center_x, center_y)
        nest_node.blueprint_name = nested_tree.name
        nest_node.label = f"嵌套: {nested_tree.name}"

        for source_node in selected_nodes:
            parent_tree.nodes.remove(source_node)

        for target_node, socket_index in external_targets:
            if socket_index >= len(target_node.inputs):
                continue
            try:
                parent_tree.links.new(nest_node.outputs[0], target_node.inputs[socket_index])
            except Exception:
                continue

        for node in parent_tree.nodes:
            node.select = False
        nest_node.select = True
        parent_tree.nodes.active = nest_node

        self.report({'INFO'}, f"已将 {len(selected_nodes)} 个节点打组到嵌套蓝图 '{nested_tree.name}'")
        return {'FINISHED'}


class SSMT_OT_UngroupNestedBlueprint(bpy.types.Operator):
    bl_idname = "ssmt.ungroup_nested_blueprint"
    bl_label = "解组嵌套蓝图"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        space_data = getattr(context, 'space_data', None)
        if not space_data or space_data.type != 'NODE_EDITOR':
            return False

        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
            return False

        for node in node_tree.nodes:
            if node.select and node.bl_idname == 'SSMTNode_Blueprint_Nest':
                return True
        return False

    def execute(self, context):
        space_data = context.space_data
        parent_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not parent_tree or parent_tree.bl_idname != 'SSMTBlueprintTreeType':
            self.report({'ERROR'}, "当前不在 SSMT 蓝图编辑器中")
            return {'CANCELLED'}

        nest_nodes = [n for n in parent_tree.nodes if n.select and n.bl_idname == 'SSMTNode_Blueprint_Nest']
        if not nest_nodes:
            self.report({'WARNING'}, "请先选择一个嵌套蓝图节点")
            return {'CANCELLED'}

        if len(nest_nodes) > 1:
            self.report({'WARNING'}, "一次只能解组一个嵌套蓝图节点")
            return {'CANCELLED'}

        nest_node = nest_nodes[0]
        nested_tree_name = nest_node.blueprint_name
        if not nested_tree_name:
            self.report({'ERROR'}, "该嵌套节点未关联蓝图")
            return {'CANCELLED'}

        nested_tree = bpy.data.node_groups.get(nested_tree_name)
        if not nested_tree or nested_tree.bl_idname != 'SSMTBlueprintTreeType':
            self.report({'ERROR'}, f"关联的蓝图 '{nested_tree_name}' 不存在或不是SSMT蓝图")
            return {'CANCELLED'}

        output_nodes = [n for n in nested_tree.nodes if _is_result_output_node(n)]
        if not output_nodes:
            self.report({'ERROR'}, "嵌套蓝图中没有输出节点，无法解组")
            return {'CANCELLED'}

        if len(output_nodes) > 1:
            self.report({'ERROR'}, "嵌套蓝图中有多个输出节点，无法自动解组")
            return {'CANCELLED'}

        output_node = output_nodes[0]

        incoming_links = []
        for link in nested_tree.links:
            if link.to_node == output_node:
                from_socket_index = _get_socket_index(link.from_node.outputs, link.from_socket)
                to_socket_index = _get_socket_index(output_node.inputs, link.to_socket)
                if from_socket_index is not None and to_socket_index is not None:
                    incoming_links.append((link.from_node, from_socket_index, to_socket_index))

        if not incoming_links:
            self.report({'ERROR'}, "嵌套蓝图输出节点没有输入连接，无法确定出口")
            return {'CANCELLED'}

        if len(set(idx for _, _, idx in incoming_links)) > 1:
            self.report({'ERROR'}, "嵌套蓝图输出节点使用了多个输入口，无法自动解组")
            return {'CANCELLED'}

        exit_node_in_nested = incoming_links[0][0]
        exit_socket_index = incoming_links[0][1]

        external_output_links = []
        for link in parent_tree.links:
            if link.from_node == nest_node:
                to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
                if to_socket_index is not None:
                    external_output_links.append((link.to_node, to_socket_index))

        nodes_to_copy = [n for n in nested_tree.nodes if not _is_result_output_node(n) and n.bl_idname != 'NodeFrame']

        if not nodes_to_copy:
            self.report({'WARNING'}, "嵌套蓝图中没有可解组的节点")
            return {'CANCELLED'}

        dynamic_classes = set()
        for source_node in nodes_to_copy:
            if _is_dynamic_socket_node(source_node):
                dynamic_classes.add(type(source_node))

        saved_updates = {}
        for cls in dynamic_classes:
            if hasattr(cls, 'update'):
                saved_updates[cls] = cls.update
                cls.update = lambda self: None

        created_nodes = {}
        try:
            for source_node in nodes_to_copy:
                new_node = parent_tree.nodes.new(type=source_node.bl_idname)
                new_node.location = (
                    source_node.location.x + nest_node.location.x,
                    source_node.location.y + nest_node.location.y,
                )
                new_node.width = source_node.width
                new_node.label = source_node.label

                try:
                    new_node.name = source_node.name
                except Exception:
                    pass

                _copy_scalar_and_collection_properties(source_node, new_node)
                created_nodes[source_node] = new_node
        finally:
            for cls, original_update in saved_updates.items():
                cls.update = original_update

            for node in created_nodes.values():
                if _is_dynamic_socket_node(node):
                    try:
                        node.update()
                    except Exception:
                        pass

        required_input_counts = {}
        for link in nested_tree.links:
            if link.from_node not in created_nodes or link.to_node not in created_nodes:
                continue
            to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
            if to_socket_index is not None:
                target_copy = created_nodes[link.to_node]
                required_input_counts[target_copy] = max(required_input_counts.get(target_copy, 0), to_socket_index + 1)

        for node, required_count in required_input_counts.items():
            _ensure_input_count(node, required_count)

        for link in nested_tree.links:
            source_copy = created_nodes.get(link.from_node)
            target_copy = created_nodes.get(link.to_node)
            if not source_copy or not target_copy:
                continue
            from_socket_index = _get_socket_index(link.from_node.outputs, link.from_socket)
            to_socket_index = _get_socket_index(link.to_node.inputs, link.to_socket)
            if from_socket_index is None or to_socket_index is None:
                continue
            if from_socket_index >= len(source_copy.outputs) or to_socket_index >= len(target_copy.inputs):
                continue
            parent_tree.links.new(source_copy.outputs[from_socket_index], target_copy.inputs[to_socket_index])

        exit_copy = created_nodes.get(exit_node_in_nested)
        if exit_copy and exit_socket_index < len(exit_copy.outputs):
            for target_node, socket_index in external_output_links:
                if socket_index >= len(target_node.inputs):
                    continue
                try:
                    parent_tree.links.new(exit_copy.outputs[exit_socket_index], target_node.inputs[socket_index])
                except Exception:
                    continue

        parent_tree.nodes.remove(nest_node)

        nested_tree.use_fake_user = False
        if nested_tree.users == 0:
            bpy.data.node_groups.remove(nested_tree, do_unlink=True)

        for node in parent_tree.nodes:
            node.select = False
        for node in created_nodes.values():
            node.select = True

        self.report({'INFO'}, f"已解组嵌套蓝图 '{nested_tree_name}'，还原 {len(created_nodes)} 个节点")
        return {'FINISHED'}


_CHAIN_HIGHLIGHT_STATE = {}


class SSMT_OT_ViewChain(bpy.types.Operator):
    bl_idname = "ssmt.view_chain"
    bl_label = "查看链路"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        space_data = getattr(context, 'space_data', None)
        if not space_data or space_data.type != 'NODE_EDITOR':
            return False

        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
            return False

        return True

    def execute(self, context):
        space_data = context.space_data
        tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not tree or tree.bl_idname != 'SSMTBlueprintTreeType':
            return {'CANCELLED'}

        tree_id = tree.name

        if tree_id in _CHAIN_HIGHLIGHT_STATE:
            self._restore_highlight(tree, tree_id)
            return {'FINISHED'}

        selected_oi_nodes = [
            n for n in tree.nodes
            if n.select and n.bl_idname in {'SSMTNode_Object_Info', 'SSMTNode_Object_Info_Pro'}
        ]
        if not selected_oi_nodes:
            self.report({'WARNING'}, "请先选择一个物体信息节点")
            return {'CANCELLED'}

        start_node = selected_oi_nodes[0]

        chain_nodes, chain_links = self._trace_chain(tree, start_node)

        if not chain_nodes:
            self.report({'WARNING'}, f"节点 '{start_node.name}' 没有到输出节点的链路")
            return {'CANCELLED'}

        saved_state = {}
        for node in tree.nodes:
            saved_state[node.name] = {
                'select': node.select,
                'use_custom_color': node.use_custom_color,
                'color': tuple(node.color),
            }

        _CHAIN_HIGHLIGHT_STATE[tree_id] = saved_state

        for node in tree.nodes:
            node.select = False

        highlight_color = SSMTNodeBase.get_highlight_color()
        for node in chain_nodes:
            node.select = True
            node.use_custom_color = True
            node.color = highlight_color

        chain_count = len(chain_nodes) - 1
        self.report({'INFO'}, f"链路高亮: {start_node.name} → 输出 ({chain_count} 个中间节点)，再次点击恢复")
        return {'FINISHED'}

    def _trace_chain(self, tree, start_node):
        chain_nodes = set()
        chain_links = set()
        visited = set()
        output_found = False

        def trace_forward(node):
            nonlocal output_found

            if node in visited:
                return
            visited.add(node)
            chain_nodes.add(node)

            if _is_result_output_node(node):
                output_found = True
                return

            for output_socket in node.outputs:
                for link in output_socket.links:
                    chain_links.add(link)
                    trace_forward(link.to_node)

        trace_forward(start_node)

        if not output_found:
            return set(), set()

        return chain_nodes, chain_links

    def _restore_highlight(self, tree, tree_id):
        saved_state = _CHAIN_HIGHLIGHT_STATE.pop(tree_id, None)
        if not saved_state:
            return

        for node in tree.nodes:
            if node.name in saved_state:
                state = saved_state[node.name]
                node.select = state['select']
                node.use_custom_color = state['use_custom_color']
                node.color = state['color']

        refresh_blueprint_node_colors(tree)
        self.report({'INFO'}, "已恢复链路高亮")


def _get_selected_anim_driver_convertible_node(node_tree):
    """获取选中的可转换动画驱动节点（索引播放或往返播放）"""
    active_node = getattr(getattr(node_tree, "nodes", None), "active", None)
    if active_node and getattr(active_node, "select", False) and getattr(active_node, "bl_idname", "") in {
        'SSMTNode_AnimDriver_ForwardPlay',
        'SSMTNode_AnimDriver_PingPong',
    }:
        return active_node

    selected = [n for n in node_tree.nodes if n.select]
    if len(selected) != 1:
        return None
    node = selected[0]
    if node.bl_idname in {'SSMTNode_AnimDriver_ForwardPlay', 'SSMTNode_AnimDriver_PingPong'}:
        return node
    return None


class SSMT_OT_ConvertAnimDriverNode(bpy.types.Operator):
    """在索引播放和往返播放节点之间互相转换，保留所有参数和连接"""
    bl_idname = "ssmt.convert_anim_driver_node"
    bl_label = "转换动画驱动节点"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        space = getattr(context, 'space_data', None)
        if not space or space.type != 'NODE_EDITOR':
            return False
        tree = getattr(space, "edit_tree", None) or getattr(space, "node_tree", None)
        if not tree or tree.bl_idname != 'SSMTBlueprintTreeType':
            return False
        return _get_selected_anim_driver_convertible_node(tree) is not None

    def execute(self, context):
        space = context.space_data
        tree = getattr(space, "edit_tree", None) or getattr(space, "node_tree", None)
        if not tree:
            return {'CANCELLED'}

        source_node = _get_selected_anim_driver_convertible_node(tree)
        if source_node is None:
            return {'CANCELLED'}

        if source_node.bl_idname == 'SSMTNode_AnimDriver_ForwardPlay':
            target_type = 'SSMTNode_AnimDriver_PingPong'
        else:
            target_type = 'SSMTNode_AnimDriver_ForwardPlay'

        # 保存连接端点，按插槽位置迁移；源节点保留到全部新连接建立成功。
        input_links = []
        original_links = []
        for socket_index, sock in enumerate(source_node.inputs):
            if sock.is_linked:
                for link in list(sock.links):
                    input_links.append((socket_index, link.from_socket))
                    if link not in original_links:
                        original_links.append(link)

        output_links = []
        for socket_index, sock in enumerate(source_node.outputs):
            if sock.is_linked:
                for link in list(sock.links):
                    output_links.append((socket_index, link.to_socket))
                    if link not in original_links:
                        original_links.append(link)

        new_node = None
        try:
            new_node = tree.nodes.new(type=target_type)
            new_node.parent = getattr(source_node, "parent", None)
            new_node.location = _copy_node_location(source_node.location)
            new_node.width = source_node.width
            new_node.label = _resolve_converted_node_label(source_node)
            _copy_scalar_and_collection_properties(source_node, new_node)
            _sync_anim_driver_conversion_state(source_node, new_node)
            _copy_custom_id_properties(source_node, new_node)
        except Exception as exc:
            if new_node is not None:
                try:
                    tree.nodes.remove(new_node)
                except Exception:
                    pass
            self.report({'ERROR'}, f"创建目标动画驱动节点失败: {exc}")
            return {'CANCELLED'}

        # 目标节点为动态拓展插槽，初始只有 1 入 1 出，按需补齐到源节点连接的最大索引
        max_input_index = max((index for index, _socket in input_links), default=-1)
        max_output_index = max((index for index, _socket in output_links), default=-1)
        try:
            while len(new_node.inputs) <= max_input_index:
                new_node.inputs.new('SSMTSocketAnimDriver', ANIM_DRIVER_INPUT_SOCKET_NAME)
            while len(new_node.outputs) <= max_output_index:
                new_node.outputs.new('SSMTSocketAnimDriver', ANIM_DRIVER_OUTPUT_SOCKET_NAME)
        except Exception:
            pass

        missing_input = next((index for index, _socket in input_links if index >= len(new_node.inputs)), None)
        missing_output = next((index for index, _socket in output_links if index >= len(new_node.outputs)), None)
        if missing_input is not None or missing_output is not None:
            tree.nodes.remove(new_node)
            self.report({'ERROR'}, "目标节点插槽结构不兼容，转换已取消")
            return {'CANCELLED'}

        original_endpoints = [(link.from_socket, link.to_socket) for link in original_links]
        removed_original_endpoints = []
        created_links = []
        try:
            for link, endpoints in zip(original_links, original_endpoints):
                tree.links.remove(link)
                removed_original_endpoints.append(endpoints)

            for socket_index, from_sock in input_links:
                created_links.append(tree.links.new(from_sock, new_node.inputs[socket_index]))
            for socket_index, to_sock in output_links:
                created_links.append(tree.links.new(new_node.outputs[socket_index], to_sock))

            tree.nodes.remove(source_node)
        except Exception as exc:
            for link in reversed(created_links):
                try:
                    tree.links.remove(link)
                except Exception:
                    pass
            restore_failures = []
            for from_sock, to_sock in removed_original_endpoints:
                try:
                    tree.links.new(from_sock, to_sock)
                except Exception as restore_exc:
                    restore_failures.append(str(restore_exc))
            try:
                tree.nodes.remove(new_node)
            except Exception:
                pass
            detail = f"动画驱动节点连接迁移失败，已回滚: {exc}"
            if restore_failures:
                detail += f"；恢复连接失败: {'; '.join(restore_failures)}"
            self.report({'ERROR'}, detail)
            return {'CANCELLED'}

        # 选中新节点
        for n in tree.nodes:
            n.select = False
        new_node.select = True
        tree.nodes.active = new_node

        try:
            new_node.update()
        except Exception:
            pass

        _rename_converted_anim_driver_node(new_node)

        self.report({'INFO'}, f"已转换为 {new_node.bl_label}")
        return {'FINISHED'}


def draw_objects_context_menu_add(self, context):
    layout = self.layout
    layout.separator()
    layout.menu("SSMT_MT_ObjectContextMenuSub", text="SSMT蓝图架构", icon='NODETREE')

class SSMT_MT_ObjectContextMenuSub(bpy.types.Menu):
    bl_label = "SSMT蓝图架构"

    def draw(self, context):
        layout = self.layout
        layout.operator("ssmt.create_group_from_selection", text="将所选物体新建到组节点", icon='GROUP')
        layout.operator("ssmt.create_internal_switch", text="创建内部切换", icon='ARROW_LEFTRIGHT')
        layout.separator()
        layout.operator("ssmt.custom_material_assign_add_selected", text="将选中物体加入材质转资源", icon='MATERIAL')
        layout.separator()
        layout.operator("ssmt.quick_add_rename_rule", text="快速添加重命名规则", icon='FONT_DATA')
        layout.operator("ssmt.quick_add_vertex_group_match", text="快速添加顶点组匹配", icon='GROUP_VERTEX')

class SSMT_MT_NodeMenu_ModOutput(bpy.types.Menu):
    bl_label = "模组输出"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "Mod输出", 'EXPORT', "SSMTNode_Result_Output")
        _add_node_entry(layout, "NTMI ModImp输出", 'EXPORT', "SSMTNode_Result_Output_NTMIModImp")
        _add_node_entry(layout, "Velo Mod", 'EXPORT', "SSMTNode_VeloExportBridge")


class SSMT_MT_NodeMenu_ObjectBase(bpy.types.Menu):
    bl_label = "物体基础"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "物体信息", 'OBJECT_DATAMODE', "SSMTNode_Object_Info")
        _add_node_entry(layout, "物体信息Pro", 'OBJECT_DATAMODE', "SSMTNode_Object_Info_Pro")
        _add_node_entry(layout, "物体组", 'GROUP', "SSMTNode_Object_Group")
        _add_node_entry(layout, "物体切换", 'ARROW_LEFTRIGHT', "SSMTNode_ObjectSwap")


class SSMT_MT_NodeMenu_Legacy(bpy.types.Menu):
    bl_label = "旧版功能"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "形态键", 'SHAPEKEY_DATA', "SSMTNode_ShapeKey")
        _add_node_entry(layout, "形态键输出", 'FILE_SCRIPT', "SSMTNode_ShapeKey_Output")
        _add_node_entry(layout, "Mod面板", 'MENU_PANEL', "SSMTNode_ModPanel")


class SSMT_MT_NodeMenu_DataType(bpy.types.Menu):
    bl_label = "数据类型"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "数据类型替换", 'TEXT', "SSMTNode_DataType")


class SSMT_MT_NodeMenu_VertexGroup(bpy.types.Menu):
    bl_label = "顶点组"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "顶点组匹配", 'GROUP', "SSMTNode_VertexGroupMatch")
        _add_node_entry(layout, "顶点组处理", 'MESH_DATA', "SSMTNode_VertexGroupProcess")
        _add_node_entry(layout, "映射表输入", 'TEXT', "SSMTNode_VertexGroupMappingInput")
        _add_node_entry(layout, "重命名物体", 'FONT_DATA', "SSMTNode_Object_Rename")


class SSMT_MT_NodeMenu_Blueprint(bpy.types.Menu):
    bl_label = "蓝图"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "蓝图嵌套", 'NODETREE', "SSMTNode_Blueprint_Nest")
        _add_node_entry(layout, "跨IB节点", 'ARROW_LEFTRIGHT', "SSMTNode_CrossIB")
        _add_node_entry(layout, "着色器替换节点", 'SHADERFX', "SSMTNode_ShaderReplace")
        _add_node_entry(layout, "透明贴图", 'MATERIAL', "SSMTNode_Transparency")
        _add_node_entry(layout, "多文件导出", 'FILE', "SSMTNode_MultiFile_Export")


class SSMT_MT_NodeMenu_PostProcess(bpy.types.Menu):
    bl_label = "后处理"

    def draw(self, context):
        layout = self.layout
        layout.menu("SSMT_MT_NodeMenu_PostProcess_Dynamic", text="动态相关", icon='DRIVER')
        layout.menu("SSMT_MT_NodeMenu_PostProcess_Material", text="材质资源相关", icon='MATERIAL')
        layout.menu("SSMT_MT_NodeMenu_PostProcess_Panel", text="面板相关", icon='WINDOW')
        layout.menu("SSMT_MT_NodeMenu_PostProcess_AnimDriver", text="动画驱动相关", icon='ACTION')
        layout.menu("SSMT_MT_NodeMenu_PostProcess_Creative", text="创意", icon='LIGHT')
        # 接缝焊接是导出前的纯配置节点（不写 ini）：有节点才焊接，没有则保持原行为。
        layout.separator()
        _add_node_entry(layout, "接缝焊接", 'AUTOMERGE_ON', "SSMTNode_PostProcess_SeamWeld")
        # 文本追加与「创意」同级：它没有输出口，只能挂在链尾，单独成项更好找。
        layout.separator()
        _add_node_entry(layout, "文本追加", 'TEXT', "SSMTNode_PostProcess_TextAppend")
        # 跳过与文本追加同为「只改导出 ini」的收尾节点，放在同一处。
        _add_node_entry(layout, "跳过", 'HIDE_ON', "SSMTNode_PostProcess_Skip")
        # 条件判断同样是「只改导出 ini」的收尾节点（哈希出现才让代码生效）。
        _add_node_entry(layout, "条件判断", 'CON_TRANSLIKE', "SSMTNode_PostProcess_Condition")


class SSMT_MT_NodeMenu_PostProcess_Dynamic(bpy.types.Menu):
    bl_label = "动态相关"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "形态键配置", 'SHAPEKEY_DATA', "SSMTNode_PostProcess_ShapeKey")
        _add_node_entry(layout, "形态键扩展配置", 'ACTION', "SSMTNode_PostProcess_ShapeKeyExt")
        _add_node_entry(layout, "骨骼矩阵控制", 'ARMATURE_DATA', "SSMTNode_PostProcess_BoneMatrix")
        _add_node_entry(layout, "UV偏移", 'DRIVER', "SSMTNode_PostProcess_UVOffset")
        _add_node_entry(layout, "多文件配置", 'FILE_FOLDER', "SSMTNode_PostProcess_MultiFile")


class SSMT_MT_NodeMenu_PostProcess_Material(bpy.types.Menu):
    bl_label = "材质资源相关"

    def draw(self, context):
        layout = self.layout
        # 原版「材质转资源」已弃用：功能被「材质转资源pro」完全覆盖，旧蓝图会自动迁移。
        _add_node_entry(layout, "材质转资源pro", 'OBJECT_DATA', "SSMTNode_PostProcess_CustomMaterialAssign")
        _add_node_entry(layout, "Glow FX着色器", 'LIGHT', "SSMTNode_PostProcess_GlowFX")
        _add_node_entry(layout, "贴图资源去重", 'PACKAGE', "SSMTNode_PostProcess_ResourceMerge")
        _add_node_entry(layout, "缓冲区清理", 'TRASH', "SSMTNode_PostProcess_BufferCleanup")
        _add_node_entry(layout, "配置文件清理", 'TEXT', "SSMTNode_PostProcess_CommentCleanup")
        _add_node_entry(layout, "模型流光描边", 'LIGHT', "SSMTNode_PostProcess_FlowLight")


class SSMT_MT_NodeMenu_PostProcess_Panel(bpy.types.Menu):
    bl_label = "面板相关"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "UI面板注入", 'RESTRICT_VIEW_OFF', "SSMTNode_PostProcess_UIPanel")
        _add_node_entry(layout, "滑块面板", 'GRIP', "SSMTNode_PostProcess_SliderPanel")
        _add_node_entry(layout, "切换＆滑块面板", 'SHADERFX', "SSMTNode_PostProcess_CombinedPanel")


class SSMT_MT_NodeMenu_PostProcess_AnimDriver(bpy.types.Menu):
    bl_label = "动画驱动相关"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "拖拽交互", 'MOUSE_MOVE', "SSMTNode_PostProcess_DragInteraction")
        _add_node_entry(layout, "流体探针", 'MOD_FLUID', "SSMTNode_PostProcess_FluidProbe")
        _add_node_entry(layout, "动画驱动蓝图", 'ACTION', "SSMTNode_PostProcess_AnimDriver")
        _add_node_entry(layout, "血量检测", 'HEART', "SSMTNode_PostProcess_HealthDetection")


class SSMT_MT_NodeMenu_PostProcess_Creative(bpy.types.Menu):
    bl_label = "创意"

    def draw(self, context):
        layout = self.layout
        _add_node_entry(layout, "贴图切换 V5.1", 'TEXTURE', "SSMTNode_PostProcess_DiffuseSwitch")
        _add_node_entry(layout, "物体贴图替换与清理", 'TEXTURE', "SSMTNode_PostProcess_ObjectTextureAssign")
        # 原版「RabbitFX贴图后处理」已弃用：功能由「材质转资源pro → RabbitFX贴图后处理pro」链承担，且不会自动迁移。
        _add_node_entry(layout, "RabbitFX贴图后处理pro", 'LIGHT', "SSMTNode_PostProcess_RabbitFXPro")
        _add_node_entry(layout, "TTL 贴图后处理", 'LIGHT', "SSMTNode_PostProcess_TTL")
        _add_node_entry(layout, "物体消融", 'SHADERFX', "SSMTNode_PostProcess_Dissolve")
        _add_node_entry(layout, "PS绑定+IB限定", 'SHADERFX', "SSMTNode_PostProcess_PSBinding")


class SSMT_OT_AlignNodes(bpy.types.Operator):
    bl_idname = "ssmt.align_nodes"
    bl_label = "矩阵对齐节点"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        space_data = getattr(context, "space_data", None)
        if not space_data or space_data.type != 'NODE_EDITOR':
            self.report({'ERROR'}, "请在节点编辑器中使用此功能")
            return {'CANCELLED'}

        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not node_tree:
            self.report({'ERROR'}, "未找到节点树")
            return {'CANCELLED'}

        selected_nodes = [node for node in node_tree.nodes if node.select]
        if len(selected_nodes) < 2:
            self.report({'WARNING'}, "请至少选择2个节点")
            return {'CANCELLED'}

        columns = self.group_nodes_by_columns(selected_nodes)

        for column in columns:
            self.align_column_vertically(column)

        self.align_columns_horizontally(columns)

        self.adjust_node_order_by_connections(selected_nodes, node_tree)

        self.report({'INFO'}, f"已将 {len(selected_nodes)} 个节点结构化对齐，分为 {len(columns)} 列")
        return {'FINISHED'}

    def group_nodes_by_columns(self, nodes):
        if not nodes:
            return []

        avg_width = sum(node.width for node in nodes) / len(nodes)
        column_threshold = avg_width * 1.1

        sorted_nodes = sorted(nodes, key=lambda n: n.location.x)

        columns = []
        current_column = [sorted_nodes[0]]
        current_x = sorted_nodes[0].location.x

        for node in sorted_nodes[1:]:
            if abs(node.location.x - current_x) > column_threshold:
                columns.append(current_column)
                current_column = [node]
                current_x = node.location.x
            else:
                current_column.append(node)

        if current_column:
            columns.append(current_column)

        return columns

    def align_column_vertically(self, column):
        if len(column) <= 1:
            return

        column.sort(key=lambda n: -n.location.y)

        start_x = column[0].location.x
        start_y = column[0].location.y

        vertical_spacing = 80.0

        current_y = start_y
        for node in column:
            node.location = (start_x, current_y)
            current_y -= (node.height + vertical_spacing)

    def align_columns_horizontally(self, columns):
        if len(columns) <= 1:
            return

        all_nodes = [node for column in columns for node in column]
        avg_width = sum(node.width for node in all_nodes) / len(all_nodes)
        column_spacing = avg_width * 0.3

        column_bounds = []
        for i, column in enumerate(columns):
            if not column:
                continue

            x_min = min(node.location.x for node in column)
            x_max = max(node.location.x + node.width for node in column)

            center_x = (x_min + x_max) / 2

            width = x_max - x_min + 10

            column_bounds.append({
                'index': i,
                'column': column,
                'center_x': center_x,
                'width': width,
                'x_min': x_min,
                'x_max': x_max
            })

        column_bounds.sort(key=lambda b: b['center_x'])

        current_x = column_bounds[0]['x_min']
        for bound in column_bounds:
            offset_x = current_x - bound['x_min']
            for node in bound['column']:
                node.location.x += offset_x

            current_x += bound['width'] + column_spacing

    def adjust_node_order_by_connections(self, nodes, node_tree):
        if len(nodes) < 2:
            return

        connection_graph = {}
        for node in nodes:
            connection_graph[node] = {'inputs': [], 'outputs': []}

        for link in node_tree.links:
            from_node = link.from_node
            to_node = link.to_node

            if from_node in connection_graph and to_node in connection_graph:
                connection_graph[from_node]['outputs'].append(to_node)
                connection_graph[to_node]['inputs'].append(from_node)

        for column in self.group_nodes_by_columns(nodes):
            if len(column) <= 1:
                continue

            column.sort(key=lambda n: (
                len(connection_graph[n]['inputs']),
                -n.location.y
            ))


class SSMT_OT_BatchConnectNodes(bpy.types.Operator):
    bl_idname = "ssmt.batch_connect_nodes"
    bl_label = "批量连接节点"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        space_data = getattr(context, "space_data", None)
        if not space_data or space_data.type != 'NODE_EDITOR':
            self.report({'ERROR'}, "请在节点编辑器中使用此功能")
            return {'CANCELLED'}

        node_tree = getattr(space_data, "edit_tree", None) or getattr(space_data, "node_tree", None)
        if not node_tree:
            self.report({'ERROR'}, "未找到节点树")
            return {'CANCELLED'}

        selected_nodes = [node for node in node_tree.nodes if node.select]
        if len(selected_nodes) < 2:
            self.report({'WARNING'}, "请至少选择2个节点")
            return {'CANCELLED'}

        type_count_dict = {}
        for node in selected_nodes:
            node_type = node.bl_idname
            type_count_dict[node_type] = type_count_dict.get(node_type, 0) + 1

        if len(type_count_dict) > 2:
            self.report({'ERROR'}, f"所选节点类型过多（{len(type_count_dict)}种），请选择1-2种类型的节点")
            return {'CANCELLED'}

        if len(type_count_dict) == 1:
            self.report({'ERROR'}, "所选节点类型相同，无法连接")
            return {'CANCELLED'}
        else:
            type_items = list(type_count_dict.items())
            type_items.sort(key=lambda x: x[1], reverse=True)

            majority_type, majority_count = type_items[0]
            minority_type, minority_count = type_items[1]

            if majority_count == minority_count:
                return self.connect_one_to_one(selected_nodes, type_count_dict, node_tree)
            else:
                return self.connect_many_to_one(selected_nodes, type_count_dict, node_tree)

    def connect_one_to_one(self, selected_nodes, type_count_dict, node_tree):
        type_items = list(type_count_dict.items())
        type_a, count_a = type_items[0]
        type_b, count_b = type_items[1]

        nodes_a = [node for node in selected_nodes if node.bl_idname == type_a]
        nodes_b = [node for node in selected_nodes if node.bl_idname == type_b]

        a_has_output = len(nodes_a[0].outputs) > 0
        a_has_input = len(nodes_a[0].inputs) > 0
        b_has_output = len(nodes_b[0].outputs) > 0
        b_has_input = len(nodes_b[0].inputs) > 0

        if a_has_output and not a_has_input and b_has_input:
            source_nodes, target_nodes = nodes_a, nodes_b
        elif b_has_output and not b_has_input and a_has_input:
            source_nodes, target_nodes = nodes_b, nodes_a
        elif a_has_output and a_has_input and b_has_output and b_has_input:
            avg_x_a = sum(node.location.x for node in nodes_a) / len(nodes_a)
            avg_x_b = sum(node.location.x for node in nodes_b) / len(nodes_b)
            if avg_x_a < avg_x_b:
                source_nodes, target_nodes = nodes_a, nodes_b
            else:
                source_nodes, target_nodes = nodes_b, nodes_a
        elif a_has_output and not a_has_input and not b_has_output:
            source_nodes, target_nodes = nodes_a, nodes_b
        elif b_has_output and not b_has_input and not a_has_output:
            source_nodes, target_nodes = nodes_b, nodes_a
        elif a_has_output and not b_has_input:
            source_nodes, target_nodes = nodes_a, nodes_b
        elif b_has_output and not a_has_input:
            source_nodes, target_nodes = nodes_b, nodes_a
        else:
            self.report({'ERROR'}, "无法确定连接方向，请检查节点端口配置")
            return {'CANCELLED'}

        for node in target_nodes:
            if len(node.inputs) == 0:
                self.report({'ERROR'}, f"节点 '{node.name}' 没有输入端口")
                return {'CANCELLED'}

        for source_node in source_nodes:
            for output in source_node.outputs:
                for link in output.links:
                    if link.to_node in target_nodes:
                        node_tree.links.remove(link)

        source_nodes.sort(key=lambda n: (n.location.x, -n.location.y))
        target_nodes.sort(key=lambda n: (n.location.x, -n.location.y))

        connection_info = []
        for i in range(min(len(source_nodes), len(target_nodes))):
            source_node = source_nodes[i]
            target_node = target_nodes[i]

            available_input = None
            for input_socket in target_node.inputs:
                if not input_socket.is_linked:
                    available_input = input_socket
                    break

            if not available_input:
                try:
                    if hasattr(target_node, 'update'):
                        target_node.inputs.new('SSMTSocketObject', f"Input {len(target_node.inputs) + 1}")
                        available_input = target_node.inputs[-1]
                except:
                    self.report({'WARNING'}, f"节点 '{target_node.name}' 没有可用的输入端口")
                    continue

            if available_input and len(source_node.outputs) > 0:
                node_tree.links.new(source_node.outputs[0], available_input)
                connection_info.append(f"{source_node.name} -> {target_node.name}")

        for node in target_nodes:
            if hasattr(node, 'update'):
                node.update()

        total_connections = len(connection_info)
        self.report({'INFO'}, f"一对一连接：成功连接 {total_connections} 个节点对")
        print(f"一对一连接完成，共创建 {total_connections} 个连接:")
        for info in connection_info:
            print(f"  {info}")

        return {'FINISHED'}

    def connect_many_to_one(self, selected_nodes, type_count_dict, node_tree):
        type_items = list(type_count_dict.items())
        type_items.sort(key=lambda x: x[1], reverse=True)

        majority_type, majority_count = type_items[0]
        minority_type, minority_count = type_items[1]

        majority_nodes = [node for node in selected_nodes if node.bl_idname == majority_type]
        minority_nodes = [node for node in selected_nodes if node.bl_idname == minority_type]

        for node in majority_nodes:
            if len(node.outputs) == 0:
                self.report({'ERROR'}, f"多数节点 '{node.name}' 没有输出端口")
                return {'CANCELLED'}

        for node in minority_nodes:
            if len(node.inputs) == 0:
                self.report({'ERROR'}, f"少数节点 '{node.name}' 没有输入端口")
                return {'CANCELLED'}

        for node in majority_nodes:
            for output in node.outputs:
                for link in output.links:
                    if link.to_node in minority_nodes:
                        node_tree.links.remove(link)

        majority_nodes.sort(key=lambda n: -n.location.y)
        minority_nodes.sort(key=lambda n: -n.location.y)

        nodes_per_target = majority_count // minority_count
        remainder = majority_count % minority_count

        connection_info = []
        majority_index = 0

        for minority_index, minority_node in enumerate(minority_nodes):
            current_batch_size = nodes_per_target + (1 if minority_index < remainder else 0)

            for i in range(current_batch_size):
                if majority_index >= len(majority_nodes):
                    break

                majority_node = majority_nodes[majority_index]

                available_input = None
                for input_socket in minority_node.inputs:
                    if not input_socket.is_linked:
                        available_input = input_socket
                        break

                if not available_input:
                    try:
                        if hasattr(minority_node, 'update'):
                            minority_node.inputs.new('SSMTSocketObject', f"Input {len(minority_node.inputs) + 1}")
                            available_input = minority_node.inputs[-1]
                    except:
                        self.report({'WARNING'}, f"节点 '{minority_node.name}' 没有可用的输入端口")
                        majority_index += 1
                        continue

                if available_input and len(majority_node.outputs) > 0:
                    node_tree.links.new(majority_node.outputs[0], available_input)
                    connection_info.append(f"{majority_node.name} -> {minority_node.name}")

                majority_index += 1

        for node in minority_nodes:
            if hasattr(node, 'update'):
                node.update()

        total_connections = len(connection_info)
        self.report({'INFO'}, f"多对一连接：成功连接 {total_connections} 个节点对")
        print(f"多对一连接完成，共创建 {total_connections} 个连接:")
        for info in connection_info:
            print(f"  {info}")

        return {'FINISHED'}


def draw_node_add_menu(self, context):
    if not isinstance(context.space_data, bpy.types.SpaceNodeEditor):
        return

    node_tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
    if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
        return

    layout = self.layout
    if node_tree.get("is_animation_driver"):
        layout.operator("node.add_node", text="运行时间", icon='TIME').type = "SSMTNode_AnimDriver_Runtime"
        layout.operator("node.add_node", text="索引播放", icon='PLAY').type = "SSMTNode_AnimDriver_ForwardPlay"
        layout.operator("node.add_node", text="往返播放", icon='PLAY').type = "SSMTNode_AnimDriver_PingPong"
        layout.operator("node.add_node", text="计时触发", icon='TIME').type = "SSMTNode_AnimDriver_Trigger"
        layout.operator("node.add_node", text="累计触发", icon='SORTTIME').type = "SSMTNode_AnimDriver_AccumulativeTrigger"
        layout.operator("node.add_node", text="条件触发", icon='ORIENTATION_CURSOR').type = "SSMTNode_AnimDriver_ConditionalTrigger"
        layout.operator("node.add_node", text="随机驱动", icon='RNDCURVE').type = "SSMTNode_AnimDriver_Random"
        layout.operator("node.add_node", text="动画驱动开关", icon='KEYFRAME').type = "SSMTNode_AnimDriver_Toggle"
        layout.operator("node.add_node", text="形态键动画序列", icon='SHAPEKEY_DATA').type = "SSMTNode_AnimDriver_ShapeKeySequence"
        layout.operator("node.add_node", text="点击计数导出", icon='DRIVER').type = "SSMTNode_AnimDriver_ClickExport"
        return

    layout.menu("SSMT_MT_NodeMenu_ModOutput", text="模组输出", icon='EXPORT')
    layout.menu("SSMT_MT_NodeMenu_ObjectBase", text="物体基础", icon='OBJECT_DATAMODE')
    layout.menu("SSMT_MT_NodeMenu_Legacy", text="旧版功能", icon='SHAPEKEY_DATA')
    layout.menu("SSMT_MT_NodeMenu_DataType", text="数据类型", icon='FILE_FOLDER')
    layout.menu("SSMT_MT_NodeMenu_VertexGroup", text="顶点组", icon='GROUP_VERTEX')
    layout.menu("SSMT_MT_NodeMenu_Blueprint", text="蓝图", icon='NODETREE')
    layout.menu("SSMT_MT_NodeMenu_PostProcess", text="后处理", icon='MODIFIER')
    layout.separator()
    layout.menu("SSMT_MT_NodePresetMenu", text="添加预设", icon='PRESET')
    layout.separator()
    layout.operator("node.add_node", text="框架", icon='FILE_PARENT').type = "NodeFrame"
    layout.separator()


def _add_anim_driver_conversion_menu(layout, node_tree):
    """当选中索引播放或往返播放节点时，添加互相转换的菜单项"""
    node = _get_selected_anim_driver_convertible_node(node_tree)
    if node is None:
        return
    if node.bl_idname == 'SSMTNode_AnimDriver_ForwardPlay':
        layout.operator("ssmt.convert_anim_driver_node", text="转换为往返播放", icon='ARROW_LEFTRIGHT')
    else:
        layout.operator("ssmt.convert_anim_driver_node", text="转换为索引播放", icon='ARROW_LEFTRIGHT')


def draw_node_context_menu(self, context):
    if not isinstance(context.space_data, bpy.types.SpaceNodeEditor):
        return

    node_tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
    if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
        return

    layout = self.layout
    if node_tree.get("is_animation_driver"):
        layout.operator("node.add_node", text="运行时间", icon='TIME').type = "SSMTNode_AnimDriver_Runtime"
        layout.operator("node.add_node", text="索引播放", icon='PLAY').type = "SSMTNode_AnimDriver_ForwardPlay"
        layout.operator("node.add_node", text="往返播放", icon='PLAY').type = "SSMTNode_AnimDriver_PingPong"
        layout.operator("node.add_node", text="计时触发", icon='TIME').type = "SSMTNode_AnimDriver_Trigger"
        layout.operator("node.add_node", text="累计触发", icon='SORTTIME').type = "SSMTNode_AnimDriver_AccumulativeTrigger"
        layout.operator("node.add_node", text="条件触发", icon='ORIENTATION_CURSOR').type = "SSMTNode_AnimDriver_ConditionalTrigger"
        layout.operator("node.add_node", text="随机驱动", icon='RNDCURVE').type = "SSMTNode_AnimDriver_Random"
        layout.operator("node.add_node", text="动画驱动开关", icon='KEYFRAME').type = "SSMTNode_AnimDriver_Toggle"
        layout.operator("node.add_node", text="形态键动画序列", icon='SHAPEKEY_DATA').type = "SSMTNode_AnimDriver_ShapeKeySequence"
        layout.operator("node.add_node", text="点击计数导出", icon='DRIVER').type = "SSMTNode_AnimDriver_ClickExport"
        layout.separator()
        _add_anim_driver_conversion_menu(layout, node_tree)
        layout.separator()
        return

    layout.separator()
    layout.menu("SSMT_MT_NodeMenu_ModOutput", text="添加模组输出节点", icon='EXPORT')
    layout.menu("SSMT_MT_NodeMenu_ObjectBase", text="添加物体基础节点", icon='OBJECT_DATAMODE')
    layout.menu("SSMT_MT_NodeMenu_Legacy", text="添加旧版功能节点", icon='SHAPEKEY_DATA')
    layout.menu("SSMT_MT_NodeMenu_DataType", text="添加数据类型节点", icon='FILE_FOLDER')
    layout.menu("SSMT_MT_NodeMenu_VertexGroup", text="添加顶点组节点", icon='GROUP_VERTEX')
    layout.menu("SSMT_MT_NodeMenu_Blueprint", text="添加蓝图节点", icon='NODETREE')
    layout.menu("SSMT_MT_NodeMenu_PostProcess", text="添加后处理节点", icon='MODIFIER')
    layout.menu("SSMT_MT_NodePresetMenu", text="添加预设", icon='PRESET')
    layout.separator()
    layout.operator("ssmt.align_nodes", text="矩阵对齐节点", icon='GRID')
    layout.operator("ssmt.batch_connect_nodes", text="批量连接节点", icon='LINKED')
    layout.operator_context = 'INVOKE_DEFAULT'
    layout.operator("ssmt.group_nodes_to_nested_blueprint", text="打组到嵌套蓝图", icon='NODETREE')
    layout.operator("ssmt.ungroup_nested_blueprint", text="解组嵌套蓝图", icon='NODETREE')
    layout.operator_context = 'EXEC_DEFAULT'
    layout.separator()
    layout.operator_context = 'INVOKE_DEFAULT'
    layout.operator("ssmt.save_node_preset", text="保存预设", icon='PRESET')
    layout.operator_context = 'EXEC_DEFAULT'
    layout.separator()
    layout.operator("ssmt.update_all_node_references", text="更新所有节点引用", icon='FILE_REFRESH')
    layout.separator()
    _add_anim_driver_conversion_menu(layout, node_tree)
    layout.separator()
    layout.operator("ssmt.view_chain", text="查看链路", icon='HIDE_OFF')


_is_add_menu_hooked = False
_is_object_context_menu_hooked = False
_is_node_context_menu_hooked = False
_original_node_context_menu_draw = None


def _remove_legacy_node_context_keymaps():
    wm = getattr(bpy.context, 'window_manager', None)
    if not wm:
        return

    for keyconfig in (wm.keyconfigs.addon, wm.keyconfigs.user):
        if not keyconfig:
            continue

        for keymap in keyconfig.keymaps:
            stale_items = [item for item in keymap.keymap_items if item.idname == "ssmt.node_context_menu"]
            for item in stale_items:
                try:
                    keymap.keymap_items.remove(item)
                except Exception:
                    continue


def _custom_node_context_menu_draw(self, context):
    if not isinstance(context.space_data, bpy.types.SpaceNodeEditor):
        if _original_node_context_menu_draw:
            _original_node_context_menu_draw(self, context)
        return

    node_tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
    if not node_tree or node_tree.bl_idname != 'SSMTBlueprintTreeType':
        if _original_node_context_menu_draw:
            _original_node_context_menu_draw(self, context)
        return

    draw_node_context_menu(self, context)


def register():
    global _is_add_menu_hooked, _is_object_context_menu_hooked, _is_node_context_menu_hooked, _original_node_context_menu_draw

    bpy.utils.register_class(SSMT_OT_CreateGroupFromSelection)
    bpy.utils.register_class(SSMT_OT_CreateInternalSwitch)
    bpy.utils.register_class(SSMT_OT_QuickAddRenameRule)
    bpy.utils.register_class(SSMT_OT_QuickAddVertexGroupMatch)
    bpy.utils.register_class(SSMT_OT_GroupNodesToNestedBlueprint)
    bpy.utils.register_class(SSMT_OT_UngroupNestedBlueprint)
    bpy.utils.register_class(SSMT_OT_ViewChain)
    bpy.utils.register_class(SSMT_OT_ConvertAnimDriverNode)
    bpy.utils.register_class(SSMT_OT_AlignNodes)
    bpy.utils.register_class(SSMT_OT_BatchConnectNodes)
    bpy.utils.register_class(SSMT_MT_ObjectContextMenuSub)
    bpy.utils.register_class(SSMT_MT_NodeMenu_ModOutput)
    bpy.utils.register_class(SSMT_MT_NodeMenu_ObjectBase)
    bpy.utils.register_class(SSMT_MT_NodeMenu_Legacy)
    bpy.utils.register_class(SSMT_MT_NodeMenu_DataType)
    bpy.utils.register_class(SSMT_MT_NodeMenu_VertexGroup)
    bpy.utils.register_class(SSMT_MT_NodeMenu_Blueprint)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess_Dynamic)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess_Material)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess_Panel)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess_AnimDriver)
    bpy.utils.register_class(SSMT_MT_NodeMenu_PostProcess_Creative)

    if not _is_add_menu_hooked:
        bpy.types.NODE_MT_add.prepend(draw_node_add_menu)
        _is_add_menu_hooked = True

    if not _is_object_context_menu_hooked:
        bpy.types.VIEW3D_MT_object_context_menu.append(draw_objects_context_menu_add)
        _is_object_context_menu_hooked = True

    if not _is_node_context_menu_hooked:
        _original_node_context_menu_draw = bpy.types.NODE_MT_context_menu.draw
        bpy.types.NODE_MT_context_menu.draw = _custom_node_context_menu_draw
        _is_node_context_menu_hooked = True

    _remove_legacy_node_context_keymaps()


def unregister():
    global _is_add_menu_hooked, _is_object_context_menu_hooked, _is_node_context_menu_hooked, _original_node_context_menu_draw

    _remove_legacy_node_context_keymaps()

    if _is_node_context_menu_hooked and _original_node_context_menu_draw:
        bpy.types.NODE_MT_context_menu.draw = _original_node_context_menu_draw
        _original_node_context_menu_draw = None
        _is_node_context_menu_hooked = False

    if _is_add_menu_hooked:
        bpy.types.NODE_MT_add.remove(draw_node_add_menu)
        _is_add_menu_hooked = False

    if _is_object_context_menu_hooked:
        bpy.types.VIEW3D_MT_object_context_menu.remove(draw_objects_context_menu_add)
        _is_object_context_menu_hooked = False

    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess_Creative)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess_AnimDriver)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess_Panel)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess_Material)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess_Dynamic)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_PostProcess)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_Blueprint)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_VertexGroup)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_DataType)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_Legacy)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_ObjectBase)
    bpy.utils.unregister_class(SSMT_MT_NodeMenu_ModOutput)
    bpy.utils.unregister_class(SSMT_MT_ObjectContextMenuSub)
    bpy.utils.unregister_class(SSMT_OT_BatchConnectNodes)
    bpy.utils.unregister_class(SSMT_OT_AlignNodes)
    bpy.utils.unregister_class(SSMT_OT_GroupNodesToNestedBlueprint)
    bpy.utils.unregister_class(SSMT_OT_UngroupNestedBlueprint)
    bpy.utils.unregister_class(SSMT_OT_ViewChain)
    bpy.utils.unregister_class(SSMT_OT_ConvertAnimDriverNode)
    bpy.utils.unregister_class(SSMT_OT_QuickAddVertexGroupMatch)
    bpy.utils.unregister_class(SSMT_OT_QuickAddRenameRule)
    bpy.utils.unregister_class(SSMT_OT_CreateInternalSwitch)
    bpy.utils.unregister_class(SSMT_OT_CreateGroupFromSelection)

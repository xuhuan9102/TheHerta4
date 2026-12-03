try:
    from .node_base import SSMTBlueprintTree, SSMTNodeBase, SSMTSocketObject, SSMTSocketPostProcess, THEHERTA3_OT_OpenPersistentBlueprint
except ImportError:
    pass
try:
    from .node_obj import SSMTNode_Object_Info, SSMTNode_Object_Group, SSMTNode_Result_Output
except ImportError:
    pass
try:
    from .node_shapekey import SSMTNode_ShapeKey, SSMTNode_ShapeKey_Output
except ImportError:
    pass
try:
    from .node_panel import SSMTNode_ModPanel
except ImportError:
    pass
try:
    from .model import BluePrintModel
except ImportError:
    pass
try:
    from .preprocess_cache import PreProcessCache
except ImportError:
    pass
try:
    from .preprocess_parallel import ParallelPreprocessCoordinator
except ImportError:
    pass
try:
    from .export_parallel import ParallelExportCoordinator
except ImportError:
    pass
try:
    from .export_helper import BlueprintExportHelper
except ImportError:
    pass
try:
    from .sync import (
        SSMT_OT_ToggleSync,
        SSMT_OT_SyncSelectedNodeToObject,
        SSMT_OT_SyncSelectedObjectToNode,
        SSMT_OT_UpdateAllNodeReferences,
        SSMT_OT_SelectObjectFromNode,
        SSMT_OT_SelectNodeFromObject,
        SSMT_OT_SyncDebugStatus,
    )
except ImportError:
    pass

_MODULE_REGISTRY = [
    {"name": "node_base", "required": True},
    {"name": "node_obj", "required": True},
    {"name": "node_shapekey", "required": True},
    {"name": "node_panel", "required": True},
    {"name": "model", "required": True},
    {"name": "export_helper", "required": True},
    {"name": "preprocess_cache", "required": True},
    {"name": "preprocess_parallel", "required": True},
    {"name": "export_parallel", "required": True},
    {"name": "sync", "required": True},
    {"name": "shader_quick_connect", "required": False},
    {"name": "node_menu", "required": True},
    {"name": "node_preset", "required": True},
    {"name": "node_datatype", "required": False},
    {"name": "node_swap", "required": False},
    {"name": "node_rename", "required": False},
    {"name": "node_swap_ini", "required": False},
    {"name": "node_swap_processor", "required": False},
    {"name": "node_vertex_group_match", "required": False},
    {"name": "node_vertex_group_process", "required": False},
    {"name": "node_vertex_group_mapping_input", "required": False},
    {"name": "nest_navigate", "required": False},
    {"name": "node_nest", "required": False},
    {"name": "node_cross_ib", "required": False},
    {"name": "node_shader_replace", "required": False},
    {"name": "node_transparency", "required": False},
    {"name": "node_multifile_export", "required": False},
    {"name": "node_postprocess_base", "required": False},
    {"name": "node_postprocess_bone_matrix", "required": False},
    {"name": "node_postprocess_shapekey", "required": False},
    {"name": "node_postprocess_uv_offset", "required": False},
    {"name": "node_postprocess_flow_light", "required": False},
    {"name": "node_postprocess_material", "required": False},
    {"name": "node_postprocess_custom_material_assign", "required": False},
    {"name": "node_postprocess_health", "required": False},
    {"name": "node_postprocess_slider", "required": False},
    {"name": "node_postprocess_resource_merge", "required": False},
    {"name": "node_postprocess_ui_panel", "required": False},
    {"name": "node_postprocess_buffer_cleanup", "required": False},
    {"name": "node_postprocess_comment_cleanup", "required": False},
    {"name": "node_postprocess_seam_weld", "required": False},
    {"name": "node_result_ntmi_modimp", "required": False},
    # 直出模块保持为可选注册，避免旧环境缺少新节点时阻塞整个蓝图系统加载。
    {"name": "direct_export", "required": False},
    {"name": "node_postprocess_multifile", "required": False},
    {"name": "node_postprocess_draginteraction", "required": False},
    # ARCH-09：EFMI 拖拽交互独立分支（执行器/烘焙/预览库模块，无自己的 Blender
    # 类，register()/unregister() 为空钩子）。登记进清单只为让"模块清单/可选加载"
    # 语义完整、后续模块级审计不漏项；此前它只靠 node_postprocess_draginteraction
    # 的 6 处惰性 import 加载（功能一直可用）。required=False：缺失不阻塞加载。
    {"name": "node_postprocess_draginteraction_efmi", "required": False},
    {"name": "anim_driver_base", "required": False},
    {"name": "anim_driver_collector", "required": False},
    {"name": "anim_driver_runtime", "required": False},
    {"name": "anim_driver_forward_play", "required": False},
    {"name": "anim_driver_pingpong", "required": False},
    {"name": "anim_driver_trigger", "required": False},
    {"name": "anim_driver_accumulative_trigger", "required": False},
    {"name": "anim_driver_conditional_trigger", "required": False},
    {"name": "anim_driver_random", "required": False},
    {"name": "anim_driver_toggle", "required": False},
    {"name": "anim_driver_shapekey_seq", "required": False},
    {"name": "anim_driver_click_export", "required": False},
    {"name": "anim_driver_preview", "required": False},
    {"name": "node_postprocess_anim_driver", "required": False},
    # 原 TheHerta4NodeExtras 扩展插件的节点，已集成进主插件
    {"name": "node_postprocess_shapekey_ext", "required": False},
    {"name": "node_postprocess_rabbitfx", "required": False},
    {"name": "node_postprocess_rabbitfx_pro", "required": False},
    {"name": "node_postprocess_ttl", "required": False},
    {"name": "node_postprocess_glow_fx", "required": False},
    {"name": "node_postprocess_dissolve", "required": False},
    {"name": "node_postprocess_psbinding", "required": False},
    {"name": "node_postprocess_diffuse_switch", "required": False},
    {"name": "node_postprocess_object_texture", "required": False},
    {"name": "node_postprocess_swap_panel", "required": False},
    {"name": "node_postprocess_text_append", "required": False},
    {"name": "node_postprocess_skip", "required": False},
    # 条件判断：哈希出现时选定物体所属 IB 的整段 ini 代码才生效。
    {"name": "node_postprocess_condition", "required": False},
    # 流体探针：把 LiquidGravityProbe 的屏幕空间 PBF 流体注入导出 ini。
    {"name": "node_postprocess_fluid", "required": False},
]

_MODULE_AVAILABLE = {}
_registered_modules = []

for _entry in _MODULE_REGISTRY:
    _MODULE_AVAILABLE[_entry["name"]] = False

for _entry in _MODULE_REGISTRY:
    if not _entry["required"]:
        try:
            __import__(f"{__name__}.{_entry['name']}", fromlist=[_entry["name"]])
            _MODULE_AVAILABLE[_entry["name"]] = True
        except ImportError:
            pass

def register():
    global _registered_modules
    _registered_modules = []
    for entry in _MODULE_REGISTRY:
        mod_name = entry["name"]
        required = entry["required"]
        try:
            mod = __import__(f"{__name__}.{mod_name}", fromlist=[mod_name])
            mod.register()
            _registered_modules.append(mod_name)
        except ImportError:
            if required:
                raise
        except Exception as e:
            if required:
                raise
            print(f"Warning: optional module '{mod_name}' failed to register: {e}")

def unregister():
    for mod_name in reversed(_registered_modules):
        try:
            mod = __import__(f"{__name__}.{mod_name}", fromlist=[mod_name])
            mod.unregister()
        except Exception as e:
            print(f"Warning: module '{mod_name}' failed to unregister: {e}")

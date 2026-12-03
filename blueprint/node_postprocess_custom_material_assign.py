# -*- coding: utf-8 -*-
"""自定义材质指定：仅对用户在节点中指定的部件生成材质/贴图资源引用。

该节点复用“材质转资源”的完整生成逻辑，但处理前会先按目标物体白名单过滤：
未在列表中指定的 TextureOverride 段（即其它部件）不会被触碰，保持默认配置。

代码范围圈定采用「条件判断」节点的结构化口径（实现见 ``blueprint/ini_scope``）：
段（``[Section]``）→ if/endif 块（深度配对）→ 行分类 → 绘制单元（``; [mesh:...]``
起，到下一个兄弟 mesh / 所在块 endif / ``;MARK:`` 之前）。拆块 / 置顶 / 恢复块的
定位统一用这套单元结果，不再各自按 ``drawindexed`` / ``;MARK:`` 关键词猜边界；
单元是否“目标”按「属于指定部件 **且** 单元内确有材质转资源生成的材质行」判定，
读不到材质的目标部件按非目标处理（实机 worker.log 口径）。
"""
import bpy
import glob
import json
import os
import re
from collections import OrderedDict

from .node_postprocess_material import (
    MATERIAL_DETECT_PRESETS,
    SSMTNode_PostProcess_MaterialBase,
)
try:
    from .node_postprocess_material import resolve_keyswap_key
except ImportError:
    def resolve_keyswap_key(sections, section_name, requested_key, log_prefix=""):
        return requested_key
try:
    # 材质切换块的归属标记（定义在材质转资源里）。纯 Python 测试宿主装载的假模块
    # 没有这个属性，退化成同一正则，标记判定口径保持一致。
    from .node_postprocess_material import _MATSWITCH_MARKER_RE as MATSWITCH_MARKER_RE
except ImportError:  # pragma: no cover - 分支由测试装载方式决定
    MATSWITCH_MARKER_RE = re.compile(
        r"^;\s*@@MATSWITCH:(?P<ns>[0-9A-Za-z_]+):(?P<var>[^:\s]+):(?P<kind>begin|end)$"
    )
try:  # pragma: no cover - 纯文件装载的测试宿主可能没有 common 包
    from ..common.texture_export_plan import TextureExportPlan
except ImportError:  # pragma: no cover
    TextureExportPlan = None

#: 「段 → if/endif 块 → 行分类 → 绘制单元」的结构化圈定（纯函数，不依赖 bpy）。
#: 正常插件导入走相对导入；纯 Python 单测按文件路径装载本模块时包结构不完整
#: （``PKG.blueprint.__path__`` 为空），退化成按文件路径直接装载。
try:  # pragma: no cover - 分支由测试装载方式决定
    from . import ini_scope as ini_scope
except ImportError:  # pragma: no cover
    import importlib.util as _importlib_util

    _INI_SCOPE_PATH = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "ini_scope.py"
    )
    _ini_scope_spec = _importlib_util.spec_from_file_location(
        "ssmt_ini_scope_fallback", _INI_SCOPE_PATH
    )
    ini_scope = _importlib_util.module_from_spec(_ini_scope_spec)
    _ini_scope_spec.loader.exec_module(ini_scope)


NODE_IDNAME = "SSMTNode_PostProcess_CustomMaterialAssign"
RESTORE_MARKER_START = "; --- CustomMaterialAssign Restore Default ---"
RESTORE_MARKER_END = "; --- End CustomMaterialAssign Restore Default ---"

_switch_sync_guard = False

#: 角色激活标志候选。口径与 ``anim_driver_base._get_activation_flag``（NTEMI 用
#: ``$ntmi_active0``）、``node_swap_ini`` 与 ``m_ini_helper.add_branch_key_sections``
#: 的 ``$active0`` 一致。
ACTIVATION_FLAG_CANDIDATES = ("$active0", "$ntmi_active0")

#: 贴图槽位绑定行（``ps-tN = Resource_xxx`` / ``Resource\ZZMI\Xxx = ref Resource-yyy``）。
#: 与 ``node_postprocess_object_texture`` 的口径一致：只认这三种参数名。
_TEXTURE_BINDING_RE = re.compile(
    r"^\s*(?P<param>Resource\\[A-Za-z0-9_]+\\[A-Za-z0-9_]+|this|ps-t(?:\[[^\]]+\]|\d+))\s*=\s*"
    r"(?:ref\s+)?(?P<resource>[A-Za-z0-9_\-.]+)\s*(?:;.*)?$",
    re.IGNORECASE,
)

#: ``[Resource-...]``（基础导出 slot 风格）与 ``[Resource_...]``（材质转资源）定义段。
_RESOURCE_SECTION_RE = re.compile(r"^\[Resource[-_]", re.IGNORECASE)

#: ini 中的部件锚点注释 ``; [mesh:物体名]``（可带 ``[vertex_count:N]``）。
_MESH_COMMENT_RE = re.compile(r"\[mesh:([^\]]+)\]", re.IGNORECASE)

#: IB 键（``8位hex-数字-数字``，如 ``6ef3d666-888-0``）。
#: 导出 ini 的 mesh 注释常只带 IB 键（``LOD0.6ef3d666-888-0``），而 Blender
#: 物体名后面还挂着部件名（``LOD0.6ef3d666-888-0.武器翅膀花纹贴片``），精确
#: 名查找对不上，只能靠 IB 键把两者关联起来。前后边界避免把更长的 hex 串
#: 当成 IB 前缀截断匹配。
_IB_KEY_RE = re.compile(
    r"(?<![0-9a-fA-F])([0-9a-fA-F]{8})-(\d+)-(\d+)(?!\d)"
)

#: 探测「该部件读不读得到材质」时依次尝试的贴图类型。
#: 与材质转资源的前缀体系一致；只要有一种命中就认为材质可用。
_MATERIAL_PROBE_TYPES = (
    "DiffuseMap",
    "NormalMap",
    "LightMap",
    "MaterialMap",
    "Glowmap",
    "GlowMap",
    "FXMap",
    "TTLMap",
    "WengineFx",
)

#: 回退原理备忘（2026-10-06 实测结论，勿再引入 ``ps-tN = null``）：
#:
#: * 3DMigoto 的 TextureOverride 只在游戏 draw 之前**插入**指令。mod 不写
#:   ``ps-tN`` 赋值时，游戏自己绑定的那张纹理仍在槽位里 —— 这就是原生贴图。
#:   一旦 mod 写了 ``ps-tN = null`` 反而**显式解绑**，该部件会直接变成纯黑。
#: * 因此让“其他部件”用原生贴图的正确做法是：把它们的贴图引用置
#:   ``Resource\<ns>\Xxx = null``（ZZMI 的 SlotFix 用 ``unless_null`` 绑定，
#:   源为 null 时不会覆盖槽位），并且**保证它们的绘制点排在段内所有 MOD
#:   覆盖之前** —— 定义之前游戏原版贴图自然就在槽位上。
#: * 同 hash 段里的绘制顺序才是关键：非目标部件在前、目标部件在后。
#: * 由此得出**按参数类型分流**的回退规则（实现见 ``_is_slot_style_param``）：
#:   ``Resource\<ns>\Xxx`` 这类别名可以写 ``= null``（SlotFix 会放行）；
#:   而 ``ps-tN`` / ``this`` 直接指向槽位，只能**整行删除** —— 不写赋值就等于
#:   保留游戏原生贴图，写 ``= null`` 反而是显式解绑。

#: 资源定义段里的 ``filename = ...`` 行。
_FILENAME_LINE_RE = re.compile(
    r"^[ \t]*filename[ \t]*=[ \t]*(?P<value>.+?)[ \t]*$",
    re.IGNORECASE,
)

#: 只认这两种形态（行首 ``;`` 的注释行不算）：
#:   ``global $active0`` / ``global persist $active0 = 0`` —— 门控标志的声明；
#:   ``$active0 = 1``                                      —— 部件 TextureOverride 的置位。
#: 两者任一在位即认为导出器发射了整套门控机制（三件套同进同出，见 unity.py:66 /
#: zzmi.py:4099 / wwmi_export.py:444）。
#: **必须两种都认**：段字典按段名去重，实测产物（克拉蕾.ini）有 12 个 ``[Constants]``，
#: ``global $active0`` 所在的段会被后面的 ``[Constants]`` 顶掉 —— 只看声明会漏判，
#: 而置位行在唯一的 ``[TextureOverride_VB_*]`` 段里，字典里一定还在。
_ACTIVATION_FLAG_DECL_RE = re.compile(
    r"^[ \t]*global(?:[ \t]+persist)?[ \t]+(\$[A-Za-z_]\w*)",
    re.IGNORECASE,
)
_ACTIVATION_FLAG_SET_RE = re.compile(r"^[ \t]*(\$[A-Za-z_]\w*)[ \t]*=[ \t]*1[ \t]*$")


#: 「纯贴图模式」段：目标物体**不在导出链**（本次导出没有产出它的网格段）时，
#: 由本节点在主 INI 中生成，只修改贴图。
#: 段内写法按该贴图自己的贴图标记选：``Hash`` → ``[TextureOverride_<贴图hash>] …
#: this = …``，其余（Slot / SharedSlot / 没有标记）→ 本前缀的槽位段。
_MATERIAL_PURE_TEXTURE_SECTION_PREFIX = "TextureOverride_MaterialPureTexture_"
_MATERIAL_PURE_TEXTURE_SECTION_MARKER = "; mpure"
#: 纯贴图段登记进 ``common/export_section_registry`` 时使用的段类型。
#: 「条件判断」节点据此把这类凭空生成的段也纳入门控（正常导出段由 M_IniBuilder 登记）。
_MATERIAL_PURE_TEXTURE_SECTION_TYPE = "TextureOverrideMaterialPureTexture"
#: ZZMI / EFMI 贴图槽位映射（与基础导出口径一致）。
_MATERIAL_PURE_TEXTURE_SLOTS_ZZMI = OrderedDict(
    (
        ("DiffuseMap", r"Resource\ZZMI\Diffuse"),
        ("NormalMap", r"Resource\ZZMI\NormalMap"),
        ("LightMap", r"Resource\ZZMI\LightMap"),
        ("MaterialMap", r"Resource\ZZMI\MaterialMap"),
    )
)
_MATERIAL_PURE_TEXTURE_SET_TEXTURES_ZZMI = r"run = CommandList\ZZMI\SetTextures"
_MATERIAL_PURE_TEXTURE_SLOTS_EFMI = OrderedDict(
    (
        ("DiffuseMap", r"Resource\RabbitFx\Diffuse"),
        ("NormalMap", r"Resource\RabbitFx\NormalMap"),
        ("LightMap", r"Resource\RabbitFx\LightMap"),
    )
)
_MATERIAL_PURE_TEXTURE_SET_TEXTURES_EFMI = r"run = CommandList\RabbitFx\SetTextures"

#: 识别旧版生成的独立片段，用于重新导出时清理。
_MATERIAL_PURE_TEXTURE_FRAGMENT_RE = re.compile(
    r"^[0-9a-f]{8}(?:-\d+-\d+)?_PureTexture\.ini$", re.IGNORECASE
)

#: 物体名里的三段绘制信息 ``<hash>-<indexCount>-<firstIndex>``（与纯贴图节点同口径）。
_PART_DRAW_RE = re.compile(r"^([0-9a-fA-F]{8})-(\d+)-(\d+)(?:[._\-]|$)")
_PART_LOD_PREFIX_RE = re.compile(r"^LOD\d+[.]", re.IGNORECASE)
_PART_HASH_PREFIX_RE = re.compile(r"^[0-9a-fA-F]{8}")
_PART_HASH_FALLBACK_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{8})(?=[-_.]|$)")


def _parse_part_draw_name(name):
    """从物体名解析 ``(hash, indexCount, firstIndex)``；完全解析不出返回 ``None``。"""
    text = str(name or "").strip()
    if not text:
        return None
    short = _PART_LOD_PREFIX_RE.sub("", text)
    match = _PART_DRAW_RE.match(short) or _PART_DRAW_RE.search(text)
    if match:
        return (match.group(1).lower(), int(match.group(2)), int(match.group(3)))
    match = _PART_HASH_PREFIX_RE.match(short) or _PART_HASH_FALLBACK_RE.search(short)
    if match:
        return (match.group(0).lower(), None, None)
    return None


def _is_material_pure_texture_section(section_name) -> bool:
    """本节点「纯贴图模式」生成的段。"""
    return str(section_name or "").strip().startswith(
        f"[{_MATERIAL_PURE_TEXTURE_SECTION_PREFIX}"
    )


def _is_pure_texture_section_name(section_name) -> bool:
    """该段是否是纯贴图段：本节点的纯贴图模式段，或旧版纯贴图节点遗留的段。

    这类段只有贴图槽绑定、没有 ``; [mesh:...]`` 与任何网格修改。材质转资源pro 的
    生成逻辑会先 ``_strip_generated_material_lines`` 把 ``Resource\\<ns>\\Xxx = ref ...``
    剥离，对这类段会把绑定行整批删掉（全局模式下尤其明显）。所以这里在入口直接跳过：
    纯贴图段的匹配、切换、KeySwap 全部由生成它的节点自己负责。

    ``[TextureOverride_PureTexture_`` 前缀是已删除的「纯贴图替换」节点留下的旧产物，
    用户还没重新导出的 ini 里可能仍有这些段 —— 按前缀跳过，交给它自己，不要误伤。
    """
    if _is_material_pure_texture_section(section_name):
        return True
    return str(section_name or "").strip().startswith("[TextureOverride_PureTexture_")


def _is_slot_style_param(param) -> bool:
    r"""绑定行的参数是不是「直接指向游戏槽位」的形态（``ps-tN`` / ``this``）。

    这类参数回退时**只能整行删除**：写 ``ps-tN = null`` / ``this = null`` 等于
    显式解绑，会让该部件直接变纯黑（见上方回退原理备忘）。``Resource\<ns>\Xxx``
    这类别名则写 ``= null``，是否覆盖槽位交给 ZZMI 的 SlotFix（``unless_null``）。
    """
    text = str(param or "").strip().lower()
    return text == "this" or text.startswith("ps-t")


def _collect_conditional_block_indexes(lines) -> set:
    r"""返回落在 ``if`` … ``endif`` 条件块内的行号集合。

    条件块里的赋值是**运行期按条件择一**的，最典型的就是材质切换组：同一个参数
    （如 ``Resource\RabbitFX\Glowmap``）在 ``if $swapkey15151 == 0`` / ``== 1``
    各写一条。这类行绝不能按「该网格绘制点之前最后一次赋值生效」判成孤儿 ——
    一判就会把除末档以外的每一档都改写成 ``= null``，表现为切换档位「空白」。

    2026-10-12 实测（``SSMT BluePrint`` 产物）：档 0 的
    ``Resource\RabbitFX\Glowmap = ref Resource_GlowMap_Gmsktwcnsg`` 被置成
    ``= null``，只剩档 1 的 ``Resource_GlowMap_Gmsktwcnsg.001`` 生效。
    """
    inside = set()
    depth = 0
    for index, line in enumerate(lines):
        stripped = str(line).strip().lower()
        if stripped == "if" or stripped.startswith("if ") or stripped.startswith("if("):
            depth += 1
            continue
        if stripped.startswith("endif"):
            depth = max(0, depth - 1)
            continue
        if depth > 0:
            inside.add(index)
    return inside


def _iter_ini_lines(sections):
    """把 ``{段名: [行...]}`` 摊平成行序列（容忍非行列表的簿记键）。"""
    values = sections.values() if hasattr(sections, "values") else (sections or ())
    for lines in values:
        if isinstance(lines, str):
            yield lines
            continue
        for line in list(lines or []):
            yield line


def find_activation_flag_in_sections(sections):
    """返回待写回 ini 段里可用的角色激活标志，没有则返回空串。

    判据取「门控机制在位」而不是「猜游戏支不支持」：整套机制（``[Constants]
    global $active0`` + 各部件 ``$active0 = 1`` + 主 ``[Present] post $active0 = 0``）
    由导出器在「蓝图存在切换按键」时**整体**发射。没有这套机制时给热键加
    ``condition = $active0 == 1`` 会恒假（未声明变量按 0 读）——按键直接失效，
    比不加门控更糟，所以这里宁可不加（并告警）。
    """
    declared, assigned = set(), set()
    for line in _iter_ini_lines(sections):
        text = str(line or "")
        match = _ACTIVATION_FLAG_DECL_RE.match(text)
        if match and match.group(1) in ACTIVATION_FLAG_CANDIDATES:
            declared.add(match.group(1))
            continue
        match = _ACTIVATION_FLAG_SET_RE.match(text)
        if match and match.group(1) in ACTIVATION_FLAG_CANDIDATES:
            assigned.add(match.group(1))
    for candidate in ACTIVATION_FLAG_CANDIDATES:
        if candidate in declared or candidate in assigned:
            return candidate
    return ""


def _log_missing_activation_flag(section_name):
    """缺角色激活标志时告警（否则用户只会看到"热键对别的角色也生效"）。"""
    message = (
        f"[材质转资源] {section_name} 未做角色门控：本 ini 没有角色激活标志"
        "（global $active0 / $ntmi_active0），切换热键会同时作用于其它角色。"
        "要让该键只在角色被绘制时生效，请给本模组任意一个物体切换 / 形态键按键节点后"
        "重新导出（导出器会随之发射 $active0 门控三件套）。"
    )
    try:
        from ..utils.log_utils import LOG as _LOG

        _LOG.warning(message)
    except Exception:
        print(message)


def _sync_switch_variable_fields(group, context):
    """同一切换变量的启用状态、备注与按键保持完全一致（限定在所属蓝图内）。

    一个切换变量在 UI 上只有一套控件、在 INI 里也只有一段 ``[KeySwap_Diffuse_*]``，
    所以这三项必须同变量同值；否则生成侧会被"最后一个组"的值覆盖。
    """
    global _switch_sync_guard
    if _switch_sync_guard:
        return
    variable = str(getattr(group, "switch_variable", "") or "").strip()
    if not variable:
        return
    # 只同步触发变量所属的蓝图树，避免不同蓝图同名变量互相干扰。
    try:
        owner_tree = group.id_data.id_data
    except Exception:
        owner_tree = None
    _switch_sync_guard = True
    try:
        enabled = bool(getattr(group, "enabled", True))
        comment = str(getattr(group, "comment", "") or "")
        hotkey = str(getattr(group, "key", "") or "")
        trees = [owner_tree] if owner_tree is not None else list(bpy.data.node_groups)
        for tree in trees:
            for node in getattr(tree, "nodes", []) or []:
                if getattr(node, "bl_idname", "") != NODE_IDNAME:
                    continue
                collections = [getattr(node, "global_switch_groups", [])]
                collections.extend(
                    getattr(item, "switch_groups", [])
                    for item in getattr(node, "target_items", [])
                )
                for collection in collections:
                    for candidate in collection:
                        if str(getattr(candidate, "switch_variable", "") or "").strip() == variable:
                            if candidate is group:
                                continue
                            candidate.enabled = enabled
                            candidate.comment = comment
                            candidate.key = hotkey
    finally:
        _switch_sync_guard = False


def _pick_variable_control_group(groups):
    """同一变量下的"控制组"：第一个填了按键的组，都没填则取第一个组。

    与 UI 控件组（``_draw_global_switch_panel`` 取 ``entries[0]``）和贴图切换
    面板取其第一个非空 hotkey 的既有口径一致；用户在一个共享框里填的键必须
    落到整个变量上。
    """
    fallback = None
    for group in groups:
        if fallback is None:
            fallback = group
        if str(getattr(group, "key", "") or "").strip():
            return group
    return fallback


def _normalize_switch_variable_metadata(collections):
    """把同一变量的 备注/按键/启用 归一为该变量控制组的值。

    扫描重建后每个部件组各自带着旧值，同伴可能停在默认空值；归一后
    "看到的控件 = 实际生成的 KeySwap 段"，也不会在下一次导出时回退。
    返回每个变量的控制组，供调用方做一次显式跨节点同步。
    """
    ordered = []
    for collection in collections:
        ordered.extend(collection)
    by_variable = OrderedDict()
    for group in ordered:
        variable = str(getattr(group, "switch_variable", "") or "").strip()
        if variable:
            by_variable.setdefault(variable, []).append(group)
    controls = []
    for groups in by_variable.values():
        control = _pick_variable_control_group(groups)
        if control is None:
            continue
        key = str(getattr(control, "key", "") or "")
        comment = str(getattr(control, "comment", "") or "")
        enabled = bool(getattr(control, "enabled", True))
        for group in groups:
            group.key = key
            group.comment = comment
            group.enabled = enabled
        controls.append(control)
    return controls


def _mesh_object_poll(self, obj):
    return bool(getattr(obj, "type", "") == "MESH")


class SSMT_CustomMaterialAssignSwitchGroup(bpy.types.PropertyGroup):
    """某个目标部件的贴图切换控制组（由全局扫描创建）。"""

    object_name: bpy.props.StringProperty(
        name="部件",
        description="属于哪个部件的贴图切换组（全局模式使用）",
        default="",
        options={"HIDDEN"},
    )
    switch_variable: bpy.props.StringProperty(
        name="材质切换变量",
        description="生成到 INI 的控制变量，默认沿用材质转资源的 $swapkey 命名",
        default="",
    )
    key: bpy.props.StringProperty(
        name="切换按键",
        description="控制该部件多套贴图切换的按键；留空时不生成按键切换，同一切换变量下的部件共享此按键",
        default="",
        update=_sync_switch_variable_fields,
    )
    state_count: bpy.props.IntProperty(
        name="切换档数",
        default=2,
        min=2,
        max=64,
    )
    enabled: bpy.props.BoolProperty(
        name="启用切换",
        description="关闭后只使用第一套贴图，不写入按键切换",
        default=True,
        update=_sync_switch_variable_fields,
    )
    comment: bpy.props.StringProperty(
        name="备注",
        description="同一切换变量下的部件共享此备注，并写入 KeySwap 段",
        default="",
        update=_sync_switch_variable_fields,
    )
    bindings: bpy.props.StringProperty(
        name="材质绑定",
        description="内部使用：JSON 形式记录参与同一切换的各前缀材质组",
        default="",
        options={"HIDDEN"},
    )
    merge_group_id: bpy.props.StringProperty(
        name="合并组标识",
        default="",
        options={"HIDDEN"},
    )
    preview_state: bpy.props.IntProperty(
        name="预览档位",
        description="内部使用：该分组当前预览到第几套贴图（-1 = 未预览）",
        default=-1,
        options={"HIDDEN"},
    )


class SSMT_CustomMaterialAssignTargetItem(bpy.types.PropertyGroup):
    """目标部件：一个可拖入/选择的大纲视图网格物体。"""

    target_object: bpy.props.PointerProperty(
        name="目标部件",
        description="从大纲视图拖入，或点击右侧吸管在视口/大纲中选择",
        type=bpy.types.Object,
        poll=_mesh_object_poll,
    )
    switch_groups: bpy.props.CollectionProperty(
        type=SSMT_CustomMaterialAssignSwitchGroup
    )
    binding_mode: bpy.props.EnumProperty(
        name="贴图绑定方式",
        description=(
            "固定槽位：沿用旧的 ps-tN = Resource... 写法。"
            "按 dHash 匹配：写 ps-t[Filter_...] = ref ...，由 3Dmigoto 按贴图"
            "内容哈希匹配，槽位变化不影响绑定（需要全局开启 dHash 贴图）"
        ),
        items=[
            ("FIXED", "固定槽位", "沿用固定 ps-tN 槽位绑定"),
            ("DHASH", "按 dHash 匹配", "按贴图 dHash 生成 Filter 段并绑定"),
        ],
        default="FIXED",
    )


def _find_node(context, node_name):
    tree = getattr(context.space_data, "edit_tree", None) or getattr(
        context.space_data, "node_tree", None
    )
    if not tree:
        return None
    node = tree.nodes.get(node_name)
    if node and node.bl_idname == NODE_IDNAME:
        return node
    return None


def _find_material_assign_node_from_blueprint(context):
    trees = []
    window = getattr(context, "window", None)
    screens = [getattr(window, "screen", None)] if window else []
    for candidate_window in getattr(getattr(context, "window_manager", None), "windows", []) or []:
        screen = getattr(candidate_window, "screen", None)
        if screen and screen not in screens:
            screens.append(screen)
    for screen in screens:
        for area in getattr(screen, "areas", []) or []:
            if area.type != "NODE_EDITOR":
                continue
            for space in getattr(area, "spaces", []) or []:
                tree = getattr(space, "edit_tree", None) or getattr(space, "node_tree", None)
                if getattr(tree, "bl_idname", "") == "SSMTBlueprintTreeType" and tree not in trees:
                    trees.append(tree)
    for tree in bpy.data.node_groups:
        if getattr(tree, "bl_idname", "") == "SSMTBlueprintTreeType" and tree not in trees:
            trees.append(tree)
    for tree in trees:
        for node in getattr(tree, "nodes", []) or []:
            if getattr(node, "bl_idname", "") == NODE_IDNAME:
                return node
    return None


class SSMT_OT_CustomMaterialAssignAddSelected(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_assign_add_selected"
    bl_label = "将选中物体加入材质转资源"
    bl_description = "将当前选中的所有网格物体加入材质转资源 Pro 节点"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        # 面板按钮会传 node_name：直接定位到当前节点的编辑树；没有则回退到全蓝图查找
        # （旧入口 / 菜单调用仍可用）。
        node = (
            _find_node(context, self.node_name)
            if self.node_name
            else _find_material_assign_node_from_blueprint(context)
        )
        if node is None:
            self.report({"WARNING"}, "没有找到材质转资源节点")
            return {"CANCELLED"}
        # 全局模式下列表不再是白名单，而是「附加物体」：导出链外的部件靠它出纯贴图替换段，
        # 所以这里不再拒绝，行为与非全局一致。
        selected = [obj for obj in (getattr(context, "selected_objects", None) or []) if getattr(obj, "type", "") == "MESH"]
        if not selected:
            self.report({"WARNING"}, "未选中任何网格物体")
            return {"CANCELLED"}
        existing = {item.target_object for item in node.target_items if item.target_object}
        added = 0
        for obj in selected:
            if obj in existing:
                continue
            item = next((candidate for candidate in node.target_items if getattr(candidate, "target_object", None) is None), None)
            if item is None:
                item = node.target_items.add()
            item.target_object = obj
            existing.add(obj)
            added += 1
        if added:
            node.active_target_index = len(node.target_items) - 1
        self.report({"INFO"}, f"已加入 {added} 个部件" if added else "选中物体已在材质转资源中")
        return {"FINISHED"}


def _find_custom_node(node):
    """只接受材质转资源pro 节点（独立检测 operator 使用）。"""
    return bool(node is not None and getattr(node, "bl_idname", "") == NODE_IDNAME)


class SSMT_OT_CustomMaterialDetectAddPrefix(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_detect_add_prefix"
    bl_label = "添加前缀"
    bl_description = "按预设顺序添加下一个材质检测前缀（材质转资源pro 独立）"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {'CANCELLED'}

        existing = {item.prefix for item in node.material_detect_prefixes}
        for preset in MATERIAL_DETECT_PRESETS:
            if preset not in existing:
                new_item = node.material_detect_prefixes.add()
                new_item.prefix = preset
                return {'FINISHED'}

        self.report({'WARNING'}, "所有预设前缀已添加")
        return {'CANCELLED'}


class SSMT_OT_CustomMaterialDetectRemovePrefix(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_detect_remove_prefix"
    bl_label = "移除前缀"
    bl_description = "移除指定索引的材质检测前缀（材质转资源pro 独立）"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()
    item_index: bpy.props.IntProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if node:
            if 0 <= self.item_index < len(node.material_detect_prefixes):
                node.material_detect_prefixes.remove(self.item_index)
        return {'FINISHED'}


class SSMT_OT_CustomMaterialDetectAddCustomPrefix(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_detect_add_custom_prefix"
    bl_label = "添加自定义前缀"
    bl_description = "添加手动输入的材质检测前缀（材质转资源pro 独立）"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {'CANCELLED'}

        custom = node.temp_prefix_input.strip()
        if not custom:
            self.report({'WARNING'}, "请输入前缀")
            return {'CANCELLED'}

        existing = {item.prefix for item in node.material_detect_prefixes}
        if custom in existing:
            self.report({'WARNING'}, f"前缀 '{custom}' 已存在")
            return {'CANCELLED'}

        new_item = node.material_detect_prefixes.add()
        new_item.prefix = custom
        node.temp_prefix_input = ""
        return {'FINISHED'}


class SSMT_OT_CustomMaterialDetect(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_detect"
    bl_label = "Material Detect (Pro)"
    bl_description = "按材质转资源pro 的指定范围检测缺失前缀材质（含嵌套蓝图）"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def _collect_target_object_names(self, node):
        """返回本次检测的部件名列表：非全局=白名单部件，全局=蓝图链路部件。"""
        names = []
        seen = set()
        if bool(getattr(node, "use_global_assign", False)):
            tree = getattr(node, "id_data", None)
            for obj_name in _connected_blueprint_object_names(tree) if tree is not None else []:
                if obj_name in seen:
                    continue
                seen.add(obj_name)
                names.append(obj_name)
        else:
            for item in node.target_items:
                obj = getattr(item, "target_object", None)
                if obj is None or getattr(obj, "type", "") != "MESH":
                    continue
                if obj.name in seen:
                    continue
                seen.add(obj.name)
                names.append(obj.name)
        return names

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {'CANCELLED'}

        prefixes = [item.prefix.strip() for item in node.material_detect_prefixes if item.prefix.strip()]
        if not prefixes:
            self.report({'WARNING'}, 'Add at least one material prefix first')
            return {'CANCELLED'}

        unique_object_names = self._collect_target_object_names(node)
        if not unique_object_names:
            self.report({'WARNING'}, '未找到需要检测的部件（非全局模式请先在材质转资源pro节点中添加目标部件）')
            return {'CANCELLED'}

        node.detected_materials.clear()

        missing_count = 0
        for obj_name in unique_object_names:
            obj = bpy.data.objects.get(obj_name)
            if not obj:
                continue

            for prefix in prefixes:
                has_prefix_material = False
                for material_slot in obj.material_slots:
                    material = material_slot.material
                    if material and material.name.startswith(prefix):
                        has_prefix_material = True
                        break

                if has_prefix_material:
                    continue

                item = node.detected_materials.add()
                item.object_name = obj_name
                item.missing_prefix = prefix
                missing_count += 1

        node.detect_all_ok = (missing_count == 0)

        if missing_count > 0:
            self.report({'WARNING'}, f'Detection finished: {missing_count} missing entries across {len(unique_object_names)} objects')
        else:
            self.report({'INFO'}, f'Detection finished: all prefixes found across {len(unique_object_names)} objects')
        return {'FINISHED'}


class SSMT_OT_CustomMaterialDetectClear(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_detect_clear"
    bl_label = "清除结果"
    bl_description = "清除材质转资源pro 的检测结果"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if node:
            node.detected_materials.clear()
            node.detect_all_ok = False
        return {'FINISHED'}


#: 结果输出节点的全部 idname（各导出入口各一个），扫描时作为链路起点识别。
_RESULT_OUTPUT_IDNAMES = {
    "SSMTNode_Result_Output",
    "SSMTNode_Result_Output_NTMIModImp",
    "SSMTNode_VeloExportBridge",
}


def _node_visit_key(node):
    tree_name = getattr(getattr(node, "id_data", None), "name", "")
    return f"{tree_name}::{getattr(node, 'name', '')}"


def _find_connected_result_output(start_node):
    """从后处理节点沿输入链向上找结果输出节点；找不到返回 None。"""
    visited = set()

    def walk(node):
        if node is None:
            return None
        key = _node_visit_key(node)
        if key in visited:
            return None
        visited.add(key)

        if getattr(node, "bl_idname", "") in _RESULT_OUTPUT_IDNAMES:
            return node

        for socket in getattr(node, "inputs", []) or []:
            if getattr(socket, "bl_idname", "") != "SSMTSocketPostProcess" or not socket.is_linked:
                continue
            for link in socket.links:
                found = walk(link.from_node)
                if found is not None:
                    return found
        return None

    return walk(start_node)


def _find_tree_result_output(tree):
    """在当前蓝图树里找结果输出节点（节点还没接进链路时用）。"""
    for candidate in getattr(tree, "nodes", []) or []:
        if getattr(candidate, "bl_idname", "") in _RESULT_OUTPUT_IDNAMES:
            return candidate
    return None


def _collect_connected_object_names(start_node):
    """沿已连接的节点链收集物体信息节点引用的物体名（含嵌套蓝图）。

    从结果输出节点反向遍历输入链：物体信息节点取 ``object_name``，多文件导出
    节点取 ``object_list``；遇到嵌套蓝图则进入它的结果输出节点继续遍历。
    被静音（``mute``）的节点在 Blender 里等同于停用、不参与导出，因此不收集
    （与同文件的 ``_connected_blueprint_object_names`` 同口径）。
    返回按出现顺序去重的物体名列表。
    """
    visited_nodes = set()
    visited_trees = set()
    names = []
    seen_names = set()

    def add_name(raw_name):
        obj_name = str(raw_name or "").strip()
        if obj_name and obj_name not in seen_names:
            seen_names.add(obj_name)
            names.append(obj_name)

    def walk(node):
        if node is None:
            return
        key = _node_visit_key(node)
        if key in visited_nodes:
            return
        visited_nodes.add(key)

        node_type = getattr(node, "bl_idname", "")
        # 静音节点不收集名字（静音 = 停用、不参与导出）；但仍继续向上遍历，
        # 因为 Blender 里静音节点的连线依然存在，链路不会因此断开。
        if not getattr(node, "mute", False):
            if node_type == "SSMTNode_Object_Info":
                add_name(getattr(node, "object_name", ""))
            elif node_type == "SSMTNode_Object_Info_Pro":
                for item in getattr(node, "object_list", []) or []:
                    add_name(getattr(item, "object_name", ""))
            elif node_type == "SSMTNode_MultiFile_Export":
                for item in getattr(node, "object_list", []) or []:
                    add_name(getattr(item, "object_name", ""))
            elif node_type == "SSMTNode_Blueprint_Nest":
                tree_name = str(getattr(node, "blueprint_name", "") or "").strip()
                if tree_name and tree_name != "NONE" and tree_name not in visited_trees:
                    visited_trees.add(tree_name)
                    nested_tree = bpy.data.node_groups.get(tree_name)
                    if nested_tree and getattr(nested_tree, "bl_idname", "") == "SSMTBlueprintTreeType":
                        for nested_node in nested_tree.nodes:
                            if getattr(nested_node, "bl_idname", "") in _RESULT_OUTPUT_IDNAMES:
                                walk(nested_node)

        for socket in getattr(node, "inputs", []) or []:
            if not socket.is_linked:
                continue
            for link in socket.links:
                walk(link.from_node)

    walk(start_node)
    return names


class SSMT_OT_CustomMaterialAssignScanObjects(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_assign_scan_objects"
    bl_label = "扫描蓝图物体"
    bl_description = (
        "扫描当前蓝图节点树上已连接的物体信息节点（含嵌套蓝图），"
        "把它们引用的物体自动加入下方部件输入框；已在列表中的不会重复添加"
    )
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if node is None:
            self.report({"WARNING"}, "没有找到材质转资源pro 节点")
            return {"CANCELLED"}
        if bool(getattr(node, "use_global_assign", False)):
            self.report({"WARNING"}, "全局指定模式下不需要部件输入框")
            return {"CANCELLED"}

        result_output = _find_connected_result_output(node)
        if result_output is None:
            # 节点还没接进链路时（刚拖进来），退化为在当前蓝图树里找结果输出节点
            result_output = _find_tree_result_output(getattr(node, "id_data", None))
        if result_output is None:
            self.report({"WARNING"}, "当前蓝图里没有结果输出节点，无法扫描")
            return {"CANCELLED"}

        object_names = _collect_connected_object_names(result_output)
        if not object_names:
            self.report({"WARNING"}, "蓝图里没有已连接的物体信息节点")
            return {"CANCELLED"}

        existing = {item.target_object for item in node.target_items if item.target_object}
        added = 0
        missing = 0
        not_mesh = 0
        for obj_name in object_names:
            obj = bpy.data.objects.get(obj_name)
            if obj is None:
                missing += 1
                continue
            if getattr(obj, "type", "") != "MESH":
                not_mesh += 1
                continue
            if obj in existing:
                continue
            item = next(
                (candidate for candidate in node.target_items
                 if getattr(candidate, "target_object", None) is None),
                None,
            )
            if item is None:
                item = node.target_items.add()
            item.target_object = obj
            existing.add(obj)
            added += 1

        if added:
            node.active_target_index = len(node.target_items) - 1

        message = f"扫描到 {len(object_names)} 个物体，新增 {added} 个部件"
        skipped = []
        if missing:
            skipped.append(f"{missing} 个已不在场景中")
        if not_mesh:
            skipped.append(f"{not_mesh} 个不是网格")
        if skipped:
            message += "（" + "，".join(skipped) + "，跳过）"
        self.report({"INFO"} if added else {"WARNING"}, message)
        return {"FINISHED"}


class SSMT_OT_CustomMaterialAssignAddTarget(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_assign_add_target"
    bl_label = "添加目标部件"
    bl_description = "新增一个部件指定输入框"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {"CANCELLED"}
        item = node.target_items.add()
        node.active_target_index = len(node.target_items) - 1
        # 新输入框尽量默认为当前活动物体，减少手动操作。
        active = getattr(getattr(context, "view_layer", None), "objects", None)
        active_obj = getattr(active, "active", None)
        if active_obj and active_obj.type == "MESH":
            item.target_object = active_obj
        return {"FINISHED"}


class SSMT_OT_CustomMaterialAssignClearTargets(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_assign_clear_targets"
    bl_label = "清空部件"
    bl_description = "清空部件输入框，只保留 1 个空项"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {"CANCELLED"}
        removed = len(node.target_items)
        # 部件马上要被清掉，预览过的材质必须先还原：分组条目没了就没人再能写回原材质。
        _restore_all_preview(node)
        _restore_preview_material_shading(node, context)
        node.target_items.clear()
        node.target_items.add()
        node.active_target_index = 0
        self.report({"INFO"}, f"已清空部件输入框（原有 {removed} 项，保留 1 个空项）")
        return {"FINISHED"}


class SSMT_OT_CustomMaterialAssignRemoveTarget(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_assign_remove_target"
    bl_label = "移除目标部件"
    bl_description = "移除当前目标部件输入框（至少保留一个）"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()
    item_index: bpy.props.IntProperty(min=0)

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {"CANCELLED"}
        if len(node.target_items) <= 1:
            self.report({"WARNING"}, "至少保留一个目标部件输入框")
            return {"CANCELLED"}
        index = self.item_index
        if not 0 <= index < len(node.target_items):
            return {"CANCELLED"}
        # 共享组合并组内第一次点击叉号只解除合并，保留为独立部件窗口。
        item = node.target_items[index]
        if item.switch_groups:
            for group in list(item.switch_groups):
                variable = str(getattr(group, "switch_variable", "") or "").strip()
                merge_id = str(getattr(group, "merge_group_id", "") or "").strip()
                if not merge_id:
                    continue
                peers = []
                for other in node.target_items:
                    if other is item:
                        continue
                    peers.extend(
                        candidate for candidate in other.switch_groups
                        if str(getattr(candidate, "switch_variable", "") or "").strip() == variable
                        and str(getattr(candidate, "merge_group_id", "") or "").strip() == merge_id
                    )
                if peers:
                    group.enabled = peers[0].enabled
                    group.comment = peers[0].comment
                    group.key = peers[0].key
                    group.merge_group_id = ""
                    return {"FINISHED"}
        node.target_items.remove(index)
        node.active_target_index = min(
            max(0, self.item_index - 1),
            max(0, len(node.target_items) - 1),
        )
        return {"FINISHED"}


#: 明确不参与贴图切换的材质前缀。
#:
#: 渲染/预览用的自造材质首段不是贴图类型名（``IMGPV_<网格名>``，见
#: ``common/marked_texture_material.py`` 的 RENDER_MATERIAL_PREFIX），必须排除。
#:
#: 除此之外**不再限制类型**：原实现用 ``MATERIAL_DETECT_PRESETS`` 加几个硬编码
#: 类型做白名单，把 BodyMaskMap 这类真实贴图类型挡在外面 —— 它们即使在同一部件上
#: 有多套材质也成不了切换组。生成侧本来就不限类型
#: （``extract_texture_type_from_resource`` / ``find_matching_materials`` 都只是按
#: 前缀字符串匹配），所以白名单只会漏掉本该支持的贴图。
_SWITCH_PREFIX_EXCLUDE = {
    "imgpv",
}


def _parse_switch_var_base(node):
    value = str(getattr(node, "material_switch_var", "") or "").strip()
    if not value:
        value = "$swapkey150"
    match = re.match(r"^(\$\w+?)(\d+)$", value)
    if match:
        return match.group(1), int(match.group(2))
    return "$swapkey", 0


def _collect_switch_prefix_groups(obj):
    """按材质前缀收集同一部件的多套材质。

    不限贴图类型（只排除 ``_SWITCH_PREFIX_EXCLUDE`` 里的自造材质）：材质转资源的
    生成侧按前缀字符串匹配，任何前缀的多套材质都能生成切换行，所以这里也照此口径。
    """
    groups = OrderedDict()
    if obj is None or getattr(obj, "type", "") != "MESH":
        return groups
    for material_slot in getattr(obj, "material_slots", []) or []:
        material = material_slot.material
        if not material:
            continue
        name = str(getattr(material, "name", "") or "")
        parts = name.split("_", 1)
        if len(parts) < 2:
            continue
        prefix = parts[0].strip()
        if not prefix or prefix.casefold() in _SWITCH_PREFIX_EXCLUDE:
            continue
        names = groups.setdefault(prefix.casefold(), [])
        if name not in names:
            names.append(name)
    return OrderedDict(
        (prefix, names)
        for prefix, names in groups.items()
        if len(names) > 1
    )


def _connected_blueprint_object_names(tree):
    """仿照物体切换面板：只返回链接到 Mod 输出节点的 Object Info / MultiFile。"""
    OUTPUT_IDS = {
        "SSMTNode_Result_Output",
        "SSMTNode_Result_Output_NTMIModImp", "SSMTNode_VeloExportBridge",
    }
    SOURCE_IDS = {
        "SSMTNode_Object_Info",
        "SSMTNode_Object_Info_Pro",
        "SSMTNode_MultiFile_Export",
    }

    result_names = []
    seen_trees = set()
    seen_nodes = set()

    def collect_tree(current_tree):
        if current_tree is None or current_tree.name in seen_trees:
            return
        seen_trees.add(current_tree.name)

        output_node = None
        for candidate in current_tree.nodes:
            if candidate.bl_idname in OUTPUT_IDS:
                output_node = candidate
                break
        if output_node is None:
            return

        def is_connected(node):
            if node is None:
                return False
            check_visited = set()

            def check_reverse(current):
                if current is None:
                    return False
                current_key = (
                    getattr(current, "id_data", None).name if getattr(current, "id_data", None) else "",
                    current.name,
                )
                if current_key in check_visited:
                    return False
                check_visited.add(current_key)
                if current == node:
                    return True
                for input_socket in getattr(current, "inputs", []) or []:
                    if not input_socket.is_linked:
                        continue
                    for link in input_socket.links:
                        if check_reverse(link.from_node):
                            return True
                return False

            return check_reverse(output_node)

        for node in current_tree.nodes:
            if node.bl_idname not in SOURCE_IDS or node.mute:
                continue
            node_key = (current_tree.name, node.name)
            if node_key in seen_nodes:
                continue
            if not is_connected(node):
                continue
            seen_nodes.add(node_key)
            if node.bl_idname == "SSMTNode_Object_Info":
                object_name = str(getattr(node, "object_name", "") or "")
                if object_name:
                    result_names.append(object_name)
            elif node.bl_idname == "SSMTNode_Object_Info_Pro":
                for item in getattr(node, "object_list", []) or []:
                    object_name = str(getattr(item, "object_name", "") or "")
                    if object_name:
                        result_names.append(object_name)
            elif node.bl_idname == "SSMTNode_MultiFile_Export":
                for item in getattr(node, "object_list", []) or []:
                    object_name = str(getattr(item, "object_name", "") or "")
                    if object_name:
                        result_names.append(object_name)

        for node in current_tree.nodes:
            if node.bl_idname == "SSMTNode_Blueprint_Nest" and not node.mute:
                blueprint_name = str(getattr(node, "blueprint_name", "") or "")
                if blueprint_name and blueprint_name != "NONE":
                    nested = bpy.data.node_groups.get(blueprint_name)
                    if nested and getattr(nested, "bl_idname", "") == "SSMTBlueprintTreeType":
                        collect_tree(nested)

    collect_tree(tree)
    # 去重并保持顺序
    ordered = []
    seen = set()
    for name in result_names:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


class SSMT_OT_CustomMaterialScanSwitches(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_scan_switches"
    bl_label = "全局扫描贴图切换"
    bl_description = "扫描所有指定部件的同名前缀材质，为可切换部件创建贴图切换控制组"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    @staticmethod
    def _binding_signature(binding_lists):
        """切换身份 = 这一组材质名清单本身（与顺序无关）。

        对齐原版「材质转资源」的判定：它用 ``tuple(sorted(mat.name ...))`` 作
        ``material_group_to_swapkey`` 的 key，只有**同一套材质**才复用同一个
        ``$swapkeyN``，材质不同就各领新号。套数相同但贴图不同（例如脸部 2 套、
        身体 2 套）必须各自成组 —— 18ab9ba 曾把身份换成"套数形状"
        （``_group_shape``），导致不同贴图因档数相同被并成一组。
        """
        return tuple(sorted(tuple(sorted(names)) for names in binding_lists))

    @classmethod
    def _group_signature(cls, group):
        try:
            bindings = json.loads(str(getattr(group, "bindings", "") or "[]"))
        except Exception:
            bindings = []
        if not isinstance(bindings, list):
            bindings = []
        return cls._binding_signature(
            [names for names in bindings if isinstance(names, (list, tuple))]
        )

    @classmethod
    def _material_group_signature(cls, groups):
        return cls._binding_signature(list(groups.values()))

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {"CANCELLED"}

        # 预览改的是网格面材质索引；重新扫描会重建分组，先还原预览，
        # 否则"上一次预览停在第 N 套"的部件会被带进新分组。
        _restore_all_preview(node)
        _restore_preview_material_shading(node, context)

        prefix, next_number = _parse_switch_var_base(node)
        total_groups = 0
        total_parts = 0

        global_mode = bool(getattr(node, "use_global_assign", False))
        scan_objects = []
        if global_mode:
            try:
                current_tree = getattr(node, "id_data", None)
                scan_object_names = (
                    _connected_blueprint_object_names(current_tree)
                    if current_tree is not None
                    else []
                )
                seen_object_names = set()
                for obj_name in scan_object_names:
                    if obj_name in seen_object_names:
                        continue
                    seen_object_names.add(obj_name)
                    obj = bpy.data.objects.get(obj_name)
                    if obj is not None:
                        scan_objects.append(obj)
            except Exception:
                scan_objects = []
            if not scan_objects:
                self.report(
                    {"WARNING"},
                    "未在链接到 Mod 输出的蓝图链路中找到任何部件，已忽略未连接部件",
                )
                return {"CANCELLED"}
            # 必须先快照纯数据、再清空集合：PropertyGroup 项从集合里移除后，残留的
            # Python 引用不会抛 ReferenceError，而是静默读回属性默认值
            # （state_count→2、bindings/comment/object_name→""、key→"N"、
            # enabled→True；若随后 add 了新项，旧引用还会附身到新项内存上）。
            # 旧实现先 clear 再读字段，导致第二次扫描时每个旧组身份退化成空：
            # 同材质合并与旧变量沿用全部失效（分组结果与首次不同），用户设置的
            # 备注/按键/停用状态也被抹成默认值。
            old_global = {}
            for group in node.global_switch_groups:
                variable = str(getattr(group, "switch_variable", "") or "").strip()
                if not variable:
                    continue
                object_name = str(getattr(group, "object_name", "") or "")
                old_global[(object_name, variable)] = {
                    "variable": variable,
                    "signature": self._group_signature(group),
                    "comment": str(group.comment),
                    "key": str(group.key),
                    "enabled": bool(group.enabled),
                }
            node.global_switch_groups.clear()
        else:
            scan_objects = [
                item.target_object
                for item in node.target_items
            ]

        # 汇总旧组纯数据（全局分支已在清空前取好，非全局分支在上面的循环里取）。
        old_by_object = {}
        old_by_variable = {}
        if global_mode:
            for (object_name, variable), snapshot in old_global.items():
                old_by_object[object_name] = snapshot
                old_by_variable.setdefault(variable, snapshot)
        else:
            for item in node.target_items:
                for old_group in item.switch_groups:
                    if old_group.switch_variable:
                        snapshot = {
                            "variable": str(old_group.switch_variable), "signature": self._group_signature(old_group),
                            "comment": str(old_group.comment), "key": str(old_group.key), "enabled": bool(old_group.enabled),
                        }
                        old_by_object[item.target_object.name if item.target_object else ""] = snapshot
                        old_by_variable.setdefault(snapshot["variable"], snapshot)
            # 重新扫描后按当前材质套件重建，避免已不符合条件的部件残留在旧合并组。
            for item in node.target_items:
                item.switch_groups.clear()

        # signature -> variable：同材质集合的部件共用一个切换变量
        # variable -> signature：一个变量只归属一种材质集合（拆分历史误合并）
        signature_variables = {}
        variable_signatures = {}
        for variable, data in old_by_variable.items():
            signature_variables.setdefault(data["signature"], variable)

        # 旧变量会被沿用，新变量必须从“已占用的最大号 + 1”开始分配：否则链路里
        # 新增 / 改名 / 换贴图套数的部件会领到旧组已占用的号，被错并进同一个切换
        # 变量（KeySwap 段只有一份档数，两个部件会一起切且档数不符）。
        _used_numbers = [
            int(match.group(2))
            for match in (
                re.match(r"^\$?(\w+?)(\d+)$", str(variable))
                for variable in old_by_variable
            )
            if match and f"${match.group(1)}" == prefix
        ]
        if _used_numbers:
            next_number = max(next_number, max(_used_numbers) + 1)

        # 重建期间关掉同变量同步回调：批量重建时每个部件组都要先按自己的旧值落位，
        # 否则同伴默认值（空按键 / 空备注）会在写入瞬间通过 update 回调把用户的键顶掉。
        # 重建完成后由下面的归一 + 一次显式同步统一该变量。
        global _switch_sync_guard
        previous_guard = _switch_sync_guard
        _switch_sync_guard = True
        control_groups = []
        try:
            for obj in scan_objects:
                if obj is None or getattr(obj, "type", "") != "MESH":
                    continue
                groups = _collect_switch_prefix_groups(obj)
                if not groups:
                    continue

                signature = self._material_group_signature(groups)
                old_data = old_by_object.get(obj.name)
                variable = ""
                # 沿用旧变量：材质没变才沿用；且该变量不能被别的材质集合占用
                # （历史版本按"档数形状"合并过，会出现脸部和身体共用 $swapkey150）。
                if old_data is not None and old_data["signature"] == signature:
                    candidate = old_data["variable"]
                    if variable_signatures.get(candidate, signature) == signature:
                        variable = candidate
                if not variable:
                    variable = signature_variables.get(signature, "")
                if not variable:
                    variable = f"{prefix}{next_number}"
                    next_number += 1
                signature_variables.setdefault(signature, variable)
                variable_signatures.setdefault(variable, signature)

                if global_mode:
                    container = node.global_switch_groups
                else:
                    item = next(
                        (candidate for candidate in node.target_items if candidate.target_object == obj),
                        None,
                    )
                    if item is None:
                        continue
                    container = item.switch_groups

                total_parts += 1
                group = container.add()
                group.object_name = obj.name
                group.switch_variable = variable
                group.merge_group_id = variable
                group.state_count = max(len(names) for names in groups.values())
                group.bindings = json.dumps(
                    # ``_collect_switch_prefix_groups`` 按材质槽顺序收集；保留该顺序，
                    # 才能让同一类型材质的第 N 档对应物体槽位里的第 N 套。
                    [list(names) for names in groups.values()],
                    ensure_ascii=False,
                )
                metadata = old_data or old_by_variable.get(variable)
                if metadata is not None:
                    group.comment = metadata["comment"]
                    group.key = metadata["key"]
                    group.enabled = metadata["enabled"]
                else:
                    group.comment = ""
                    group.key = ""
                    group.enabled = True
                total_groups += 1

                counts = {len(names) for names in groups.values()}
                if len(counts) > 1:
                    self.report(
                        {"WARNING"},
                        f"{obj.name} 各前缀贴图档数不一致，按键可能无法完整切换所有贴图",
                    )

            # 同一变量的 备注/按键/启用 归一：一个变量在 UI 上只有一套控件、在 INI 里
            # 只有一段 KeySwap，同伴若停在默认空值，导出时会把用户填的键覆盖掉。
            if global_mode:
                control_groups = _normalize_switch_variable_metadata(
                    [node.global_switch_groups]
                )
            else:
                control_groups = _normalize_switch_variable_metadata(
                    [item.switch_groups for item in node.target_items]
                )
        finally:
            _switch_sync_guard = previous_guard

        # 归一结果同步给同变量的其它节点（本节点各组已直接写好）。
        for control in control_groups:
            _sync_switch_variable_fields(control, None)

        if total_groups:
            self.report(
                {"INFO"},
                f"扫描完成：{total_parts} 个部件需要切换，共 {total_groups} 个切换组",
            )
        else:
            self.report({"INFO"}, "扫描完成：未发现可切换的多套同前缀贴图")
        return {"FINISHED"}


class SSMT_OT_CustomMaterialClearSwitches(bpy.types.Operator):
    bl_idname = "ssmt.custom_material_clear_switches"
    bl_label = "清除贴图切换扫描"
    bl_description = "删除所有已创建的贴图切换控制组"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if not node:
            return {"CANCELLED"}
        # 分组马上要被清掉，预览的部件必须先还原（否则没人再能写回原材质）。
        _restore_all_preview(node)
        _restore_preview_material_shading(node, context)
        cleared = 0
        for item in node.target_items:
            cleared += len(item.switch_groups)
            item.switch_groups.clear()
        cleared += len(node.global_switch_groups)
        node.global_switch_groups.clear()
        self.report({"INFO"}, f"已清除 {cleared} 个贴图切换控制组")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# 贴图切换预览：点分组里的档位按钮，直接把对应部件的网格面切到那一套材质，
# 在视口里实时看到效果；「恢复」把面材质索引写回预览前的备份。
#
# 档位口径必须与生成侧一致：``generate_material_lines`` 写出
# ``if $swapkey == index`` 的 index 就是 ``find_matching_materials()`` 的序号，
# 而后者按**材质槽顺序**收集同前缀材质（并按材质签名去重）。所以预览也按材质槽
# 顺序取第 index 个材质，**不能按名称排序** —— 槽顺序是 [B, A] 时运行时的档位 0
# 是 B 而不是 A（扫描写下的 bindings 是排序后的名字，只用于标识分组身份）。
#
# 预览只改 ``polygon.material_index``（视口显示），不动材质槽、不动贴图、不参与
# 导出：材质转资源的 INI/资源生成读的是物体材质槽，与面材质索引无关。
# ---------------------------------------------------------------------------
PREVIEW_STATE_NONE = -1
PREVIEW_STATE_CYCLE = -2
PREVIEW_MAX_DIRECT_BUTTONS = 6
_MATERIAL_SHADING_TYPES = {"MATERIAL", "RENDERED"}

# 预览前的视口着色方式：{节点归属键: {视口键: 着色类型}}（会话级，不写进 .blend）
_preview_shading_backup = {}


def _group_preview_state(group):
    """该切换组当前预览到第几档（``PREVIEW_STATE_NONE`` = 未预览）。"""
    try:
        return int(getattr(group, "preview_state", PREVIEW_STATE_NONE))
    except Exception:
        return PREVIEW_STATE_NONE


def _set_group_preview_state(group, state):
    try:
        group.preview_state = int(state)
    except Exception:
        pass


def _has_active_preview(node):
    return any(
        _group_preview_state(group) != PREVIEW_STATE_NONE
        for group, _obj, _item in _iter_node_switch_groups(node)
    )


def _preview_prefix_set(group):
    """切换组覆盖的材质前缀（来自扫描写下的 bindings）。"""
    prefixes = set()
    try:
        bindings = json.loads(str(getattr(group, "bindings", "") or "") or "[]")
    except Exception:
        bindings = []
    if not isinstance(bindings, list):
        return prefixes
    for names in bindings:
        if not isinstance(names, (list, tuple)):
            continue
        for name in names:
            prefix = str(name or "").split("_", 1)[0].strip().casefold()
            if prefix:
                prefixes.add(prefix)
    return prefixes


def _material_signature_provider(node):
    """生成侧的去重口径 ``_build_material_signature``；取不到时退化为不去重。"""
    provider = getattr(node, "_build_material_signature", None)
    return provider if callable(provider) else None


def _slot_order_prefix_materials(obj, prefix, signature_of=None):
    """按材质槽顺序返回该前缀的全部材质名（同签名去重，与生成侧同序）。"""
    names = []
    seen = set()
    for slot in getattr(obj, "material_slots", []) or []:
        material = getattr(slot, "material", None)
        name = str(getattr(material, "name", "") or "")
        if not name or name.split("_", 1)[0].strip().casefold() != prefix:
            continue
        if signature_of is not None:
            try:
                signature = signature_of(material)
            except Exception:
                signature = ("__name__", name)
            if signature in seen:
                continue
            seen.add(signature)
        names.append(name)
    return names


def _read_material_indices(mesh):
    indices = [0] * len(mesh.polygons)
    mesh.polygons.foreach_get("material_index", indices)
    return indices


def _write_material_indices(mesh, indices):
    mesh.polygons.foreach_set("material_index", indices)
    mesh.update()


def _material_runs(indices):
    """材质索引 → 游程编码 ``[[档位, 连续面数], ...]``（备份要整串存进 RNA）。"""
    runs = []
    for value in indices:
        value = int(value)
        if runs and runs[-1][0] == value:
            runs[-1][1] += 1
        else:
            runs.append([value, 1])
    return runs


def _runs_to_indices(runs, expected_count):
    """游程解码；面数与备份不符（物体被改过）时返回 None，绝不写坏数据。"""
    if not isinstance(runs, (list, tuple)):
        return None
    indices = []
    for run in runs:
        if not isinstance(run, (list, tuple)) or len(run) != 2:
            return None
        try:
            slot = int(run[0])
            count = int(run[1])
        except Exception:
            return None
        if count <= 0:
            return None
        indices.extend([slot] * count)
    if len(indices) != int(expected_count):
        return None
    return indices


def _load_preview_backup(node):
    try:
        data = json.loads(str(getattr(node, "switch_preview_backup", "") or "") or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _store_preview_backup(node, backup):
    try:
        node.switch_preview_backup = (
            json.dumps(backup, ensure_ascii=False) if backup else ""
        )
    except Exception:
        pass


def _resolve_group_object(group, fallback_object=None):
    """切换组的目标物体：优先按扫描时写下的物体名找（重命名后自动失效）。"""
    name = str(getattr(group, "object_name", "") or "")
    if name:
        obj = bpy.data.objects.get(name)
        if obj is not None:
            return obj
    return fallback_object


def _iter_node_switch_groups(node):
    """遍历节点内全部切换组：``(group, 目标物体, 所属 target_item)``。"""
    for group in getattr(node, "global_switch_groups", []) or []:
        yield group, _resolve_group_object(group), None
    for item in getattr(node, "target_items", []) or []:
        fallback = getattr(item, "target_object", None)
        for group in getattr(item, "switch_groups", []) or []:
            yield group, _resolve_group_object(group, fallback), item


def _iter_variable_groups(node, variable):
    """同一材质切换变量的全部部件组（运行时的 KeySwap 也是整变量一起切）。"""
    normalized = str(variable or "").strip()
    if not normalized:
        return []
    return [
        entry
        for entry in _iter_node_switch_groups(node)
        if str(getattr(entry[0], "switch_variable", "") or "").strip() == normalized
    ]


def _preview_object_name(group, obj):
    name = str(getattr(obj, "name", "") or "")
    return name or str(getattr(group, "object_name", "") or "")


def _object_hidden_in_viewport(obj):
    for attr in ("hide_get", "hide_viewport"):
        try:
            value = getattr(obj, attr)
            value = value() if callable(value) else value
        except Exception:
            continue
        if bool(value):
            return True
    return False


def _apply_preview_state(obj, prefixes, state, signature_of=None):
    """把物体上属于这些前缀的面切到第 state 档材质；返回是否有改动。"""
    mesh = getattr(obj, "data", None)
    if mesh is None or not prefixes or not hasattr(mesh, "polygons"):
        return False
    prefix_materials = {}
    for prefix in prefixes:
        names = _slot_order_prefix_materials(obj, prefix, signature_of)
        if names:
            prefix_materials[prefix] = names
    if not prefix_materials:
        return False

    slot_index_by_name = {}
    slot_prefix = {}
    for index, slot in enumerate(getattr(obj, "material_slots", []) or []):
        material = getattr(slot, "material", None)
        name = str(getattr(material, "name", "") or "")
        if not name:
            continue
        slot_index_by_name.setdefault(name, index)
        prefix = name.split("_", 1)[0].strip().casefold()
        if prefix in prefix_materials:
            slot_prefix[index] = prefix
    if not slot_prefix:
        return False

    indices = _read_material_indices(mesh)
    changed = False
    for face, current in enumerate(indices):
        prefix = slot_prefix.get(current)
        if prefix is None:
            continue
        names = prefix_materials[prefix]
        target = state if 0 <= state < len(names) else len(names) - 1
        target_slot = slot_index_by_name.get(names[target])
        if target_slot is None or target_slot == current:
            continue
        indices[face] = target_slot
        changed = True
    if changed:
        _write_material_indices(mesh, indices)
    return changed


def _preview_switch_variable(node, variable, state, signature_of=None):
    """把某个切换变量下的全部部件切到第 state 档。

    首次预览某个物体前先记下它的原始面材质索引（游程编码存回节点），
    所以「恢复」写回的一定是**预览前**的样子，而不是上一档。
    返回 ``{"state", "changed", "missing", "hidden"}``；变量不存在时返回 None。
    """
    entries = _iter_variable_groups(node, variable)
    if not entries:
        return None
    backup = _load_preview_backup(node)
    backup_dirty = False
    changed = []
    missing = []
    hidden = []
    for group, obj, _item in entries:
        name = _preview_object_name(group, obj)
        if obj is None or getattr(obj, "type", "") != "MESH":
            missing.append(name)
            continue
        prefixes = _preview_prefix_set(group)
        if not prefixes:
            missing.append(name)
            continue
        if name and name not in backup:
            try:
                backup[name] = _material_runs(_read_material_indices(obj.data))
                backup_dirty = True
            except Exception:
                pass
        if _apply_preview_state(obj, prefixes, state, signature_of):
            changed.append(name)
        if _object_hidden_in_viewport(obj):
            hidden.append(name)
        _set_group_preview_state(group, state)
    if backup_dirty:
        _store_preview_backup(node, backup)
    return {
        "state": state,
        "changed": changed,
        "missing": missing,
        "hidden": hidden,
    }


def _restore_preview_objects(node, object_names):
    """把备份里的原始面材质索引写回这些物体；返回真正恢复的部件数。"""
    backup = _load_preview_backup(node)
    if not backup:
        return 0
    restored = 0
    for object_name in object_names:
        if object_name not in backup:
            continue
        runs = backup.pop(object_name)
        obj = bpy.data.objects.get(object_name)
        mesh = getattr(obj, "data", None) if obj is not None else None
        if mesh is None or not hasattr(mesh, "polygons"):
            continue
        indices = _runs_to_indices(runs, len(mesh.polygons))
        if indices is None:
            continue
        _write_material_indices(mesh, indices)
        restored += 1
    _store_preview_backup(node, backup)
    return restored


def _reset_preview_states(node):
    for group, _obj, _item in _iter_node_switch_groups(node):
        _set_group_preview_state(group, PREVIEW_STATE_NONE)


def _restore_preview_variable(node, variable):
    """退出某个分组的预览：还原它的部件并清掉该变量的预览档位。"""
    entries = _iter_variable_groups(node, variable)
    names = []
    for group, obj, _item in entries:
        name = _preview_object_name(group, obj)
        if name and name not in names:
            names.append(name)
        _set_group_preview_state(group, PREVIEW_STATE_NONE)
    return _restore_preview_objects(node, names)


def _restore_all_preview(node):
    """还原节点里全部预览过的部件（扫描/清除前也走这里收尾）。"""
    _reset_preview_states(node)
    backup = _load_preview_backup(node)
    return _restore_preview_objects(node, list(backup.keys()))


def _preview_owner_key(node):
    tree = getattr(node, "id_data", None)
    tree_name = str(getattr(tree, "name", "") or "")
    return f"{tree_name}::{str(getattr(node, 'name', '') or '')}"


def _iter_view3d_shading_spaces(context):
    """``((屏幕|区域|序号), 着色设置)``；无窗口/无 3D 视图时为空。"""
    window_manager = getattr(context, "window_manager", None)
    for window in getattr(window_manager, "windows", []) or []:
        screen = getattr(window, "screen", None)
        screen_name = str(getattr(screen, "name", "") or "")
        for area in getattr(screen, "areas", []) or []:
            if getattr(area, "type", "") != "VIEW_3D":
                continue
            area_name = str(getattr(area, "name", "") or "")
            for index, space in enumerate(getattr(area, "spaces", []) or []):
                shading = getattr(space, "shading", None)
                if shading is None:
                    continue
                yield f"{screen_name}|{area_name}|{index}", shading


def _ensure_preview_material_shading(node, context):
    """没有视口处于材质/渲染着色时临时切到材质预览，否则预览看不见贴图变化。

    已有材质预览视口就完全不动用户的着色设置；切换过的视口在退出预览时还原。
    """
    if not bool(getattr(node, "preview_material_shading", True)):
        return
    spaces = list(_iter_view3d_shading_spaces(context))
    if not spaces:
        return
    if any(
        str(getattr(shading, "type", "")) in _MATERIAL_SHADING_TYPES
        for _key, shading in spaces
    ):
        return
    backup = _preview_shading_backup.setdefault(_preview_owner_key(node), {})
    for key, shading in spaces:
        current = str(getattr(shading, "type", "") or "")
        if current in _MATERIAL_SHADING_TYPES:
            continue
        backup.setdefault(key, current)
        try:
            shading.type = "MATERIAL"
        except Exception:
            pass


def _restore_preview_material_shading(node, context):
    backup = _preview_shading_backup.pop(_preview_owner_key(node), None)
    if not backup:
        return
    spaces = dict(_iter_view3d_shading_spaces(context))
    for key, shading_type in backup.items():
        shading = spaces.get(key)
        if shading is None:
            continue
        try:
            shading.type = shading_type
        except Exception:
            pass


def _tag_redraw(context):
    area = getattr(context, "area", None)
    if area is None:
        return
    try:
        area.tag_redraw()
    except Exception:
        pass


class SSMT_OT_CustomMaterialPreviewSwitch(bpy.types.Operator):
    """把某个贴图切换分组的部件切到指定档位（视口实时预览）。"""

    bl_idname = "ssmt.custom_material_preview_switch"
    bl_label = "预览贴图切换"
    bl_description = (
        "把该分组对应部件的网格面切到指定档位的材质，直接在视口里看到贴图切换效果；"
        "点 ↺ 还原原始材质。只影响视口显示，不影响导出的 INI 与资源"
    )
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty(default="")
    switch_variable: bpy.props.StringProperty(default="")
    state: bpy.props.IntProperty(default=0)

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if node is None:
            self.report({"WARNING"}, "未找到材质转资源pro 节点")
            return {"CANCELLED"}
        variable = str(self.switch_variable or "").strip()
        if not variable:
            self.report({"WARNING"}, "该切换组没有材质切换变量，请重新扫描")
            return {"CANCELLED"}

        if int(self.state) == PREVIEW_STATE_NONE:
            restored = _restore_preview_variable(node, variable)
            if not _has_active_preview(node):
                _restore_preview_material_shading(node, context)
            _tag_redraw(context)
            self.report(
                {"INFO"},
                f"已恢复 {restored} 个部件的原始材质"
                if restored
                else "该分组当前没有预览中的部件",
            )
            return {"FINISHED"}

        specs = _iter_variable_groups(node, variable)
        if not specs:
            self.report({"WARNING"}, "该贴图切换分组已失效，请重新扫描")
            return {"CANCELLED"}
        state_count = max(
            2,
            max(int(getattr(group, "state_count", 2) or 2) for group, _obj, _item in specs),
        )
        target = int(self.state)
        if target == PREVIEW_STATE_CYCLE:
            current = _group_preview_state(specs[0][0])
            # 第一下先跳开默认档（档 0），让用户马上看到"换过"的差别；
            # 之后循环 1 → 2 → … → 0 回到默认。
            target = (current + 1) % state_count if current >= 0 else (1 % state_count)
        target = max(0, min(target, state_count - 1))

        result = _preview_switch_variable(
            node, variable, target, _material_signature_provider(node)
        )
        if result is None:
            self.report({"WARNING"}, "该贴图切换分组已失效，请重新扫描")
            return {"CANCELLED"}
        _ensure_preview_material_shading(node, context)
        _tag_redraw(context)

        message = (
            f"贴图预览 {target + 1}/{state_count}：{len(result['changed'])} 个部件已切换"
            if result["changed"]
            else f"贴图预览 {target + 1}/{state_count}：材质已是该档"
        )
        if result["missing"]:
            message += f"，{len(result['missing'])} 个部件未找到"
        if result["hidden"]:
            message += "（有部件在视口隐藏，看不到效果）"
        self.report({"INFO"}, message)
        return {"FINISHED"}


class SSMT_OT_CustomMaterialPreviewRestoreAll(bpy.types.Operator):
    """退出本节点全部贴图预览并还原原始材质。"""

    bl_idname = "ssmt.custom_material_preview_restore_all"
    bl_label = "退出贴图预览"
    bl_description = "把本节点预览过的全部部件材质还原为预览前的样子"
    bl_options = {"REGISTER", "UNDO", "INTERNAL"}

    node_name: bpy.props.StringProperty(default="")

    def execute(self, context):
        node = _find_node(context, self.node_name)
        if node is None:
            self.report({"WARNING"}, "未找到材质转资源pro 节点")
            return {"CANCELLED"}
        restored = _restore_all_preview(node)
        _restore_preview_material_shading(node, context)
        _tag_redraw(context)
        self.report(
            {"INFO"},
            f"已还原 {restored} 个部件的原始材质" if restored else "没有需要还原的预览",
        )
        return {"FINISHED"}


class SSMTNode_PostProcess_CustomMaterialAssign(SSMTNode_PostProcess_MaterialBase):
    bl_idname = NODE_IDNAME
    bl_label = "材质转资源pro"
    bl_description = (
        "仅对指定部件按材质名称生成贴图资源引用；"
        "未指定部件保持默认配置，不受影响"
    )
    bl_icon = "OBJECT_DATA"

    target_items: bpy.props.CollectionProperty(
        type=SSMT_CustomMaterialAssignTargetItem
    )
    active_target_index: bpy.props.IntProperty(name="当前部件", default=0, min=0)
    restore_default_textures_after_draw: bpy.props.BoolProperty(
        name="自动恢复后续部件默认贴图",
        description=(
            "目标部件之后若还有未指定部件，会在这些部件的 mesh 绘制前恢复"
            "该段开头的默认贴图，避免后续部件串用这张自定义贴图"
        ),
        default=True,
    )
    clear_non_target_textures: bpy.props.BoolProperty(
        name="清除未指定部件的游戏贴图",
        description=(
            "导出时让目标部件列表之外的其他部件回退游戏原生贴图："
            "把它们的 Resource 别名置空（不写 ps-t 解绑，否则会变纯黑），"
            "并回收不再被引用的 Resource 定义段与 Textures 下对应贴图文件。"
            "依赖同 hash 段内的绘制顺序——非目标部件必须排在目标部件之前，"
            "排在之后的会被保持原样并计数上报。"
            "目标部件里读不到材质的（未设材质/材质节点不正确）同样按非目标处理"
            "并逐个提示。仅对能按 ; [mesh:...] 注释判定归属的段生效"
        ),
        default=False,
    )
    export_textures_as_dds: bpy.props.BoolProperty(
        name="导出时把贴图转成DDS",
        description=(
            "导出 Mod 时，材质引用的贴图若还不是 .dds（例如编辑期用的无损 PNG），"
            "先用 texconv 按现有 DDS 转换规则转成 DDS 放进 Mod 的 Textures 目录，"
            "INI 里的 filename 也指向转出来的 DDS。源贴图文件保留不动。"
            "关闭时按原样复制源文件"
        ),
        default=True,
    )
    use_global_assign: bpy.props.BoolProperty(
        name="使用全局指定",
        description=(
            "开启后忽略下方指定部件列表，按材质转资源的原始逻辑扫描并"
            "单独处理所有部件"
        ),
        default=False,
    )
    global_switch_groups: bpy.props.CollectionProperty(
        type=SSMT_CustomMaterialAssignSwitchGroup
    )
    switch_preview_backup: bpy.props.StringProperty(
        name="预览备份",
        description=(
            "内部使用：预览贴图切换前的网格面材质索引备份（游程编码），"
            "「恢复」按钮用它把部件材质写回原样"
        ),
        default="",
        options={"HIDDEN"},
    )
    preview_material_shading: bpy.props.BoolProperty(
        name="预览时切换到材质预览着色",
        description=(
            "点预览按钮时，若没有任何视口处于材质预览/渲染着色，自动切到材质预览"
            "（否则视口里看不到贴图变化），退出预览时还原原着色方式"
        ),
        default=True,
    )

    def init(self, context):
        super().init(context)
        self.width = 440
        if len(self.target_items) == 0:
            self.target_items.add()

    def _target_object_set(self):
        names = set()
        for item in self.target_items:
            obj = item.target_object
            if obj is not None and getattr(obj, "type", "") == "MESH":
                names.add(obj.name)
        return names

    @staticmethod
    def _ib_key_from_name(name):
        """从名字里提取 IB 键（``8位hex-数字-数字``，小写）；提取不到返回 ``None``。

        允许名字带 ``LOD0.`` 前缀、``.部件名`` 后缀与 ``_copy`` 之类的尾巴：
        导出 ini 的 mesh 注释通常只有 IB 键，而 Blender 物体名还带着部件名，
        两边要靠这个键对齐。匹配不到时返回 ``None``（调用方按归属不明处理）。
        """
        match = _IB_KEY_RE.search(str(name or ""))
        if not match:
            return None
        return "{}-{}-{}".format(
            match.group(1), match.group(2), match.group(3)
        ).lower()

    def _target_ib_set(self):
        """目标部件物体名里的 IB 键集合（小写）。

        同一个 IB 可能带多个部件（只指定其中一部分），所以集合里出现的 IB
        在名字查不到物体时按「可能含目标部件」保守处理。
        """
        keys = set()
        for name in self._target_object_set():
            key = self._ib_key_from_name(name)
            if key:
                keys.add(key)
        return keys

    def _is_primary_switch_group(self, group, collection):
        variable = str(getattr(group, "switch_variable", "") or "").strip()
        if not variable:
            return True
        for candidate in collection:
            if candidate == group:
                return True
            if str(getattr(candidate, "switch_variable", "") or "").strip() == variable:
                return False
        return True

    def _is_custom_target(self, obj):
        return obj is not None and obj.name in self._target_object_set()

    def find_object_by_mesh_name(self, mesh_name, object_filter=None):
        """让段可以进入，但逐 mesh 时只允许本节点指定的部件匹配。

        材质转资源在一个 TextureOverride 段里会先取“第一条 mesh 注释”作为段对象；
        如果在这里直接按白名单过滤，像 testttt 这种排在 rei/jack 后面的目标部件，
        会因为第一条 mesh 不是目标而把整段跳过。因此无 object_filter 的“段入口
        查找”不限制，后面带材质过滤器的逐 mesh 查找才应用白名单。
        """
        if bool(getattr(self, "use_global_assign", False)):
            return super().find_object_by_mesh_name(mesh_name, object_filter)
        if object_filter is None:
            return super().find_object_by_mesh_name(mesh_name, None)

        if not self._target_object_set():
            return None

        original_filter = object_filter

        def combined_filter(candidate):
            if not self._is_custom_target(candidate):
                return False
            return bool(original_filter(candidate))

        object_filter = combined_filter
        return super().find_object_by_mesh_name(mesh_name, object_filter)

    def find_matching_materials(self, obj, texture_type):
        """TTL/FX 等按 mesh 扫描的入口也只允许指定的部件。"""
        if bool(getattr(self, "use_global_assign", False)):
            materials = super().find_matching_materials(obj, texture_type)
            return self._limit_disabled_switch_materials(materials)
        if obj is None or not self._is_custom_target(obj):
            return []
        materials = super().find_matching_materials(obj, texture_type)
        return self._limit_disabled_switch_materials(materials)

    def _disabled_switch_variables(self):
        """返回被关闭的切换变量；同变量任一组关闭即整体关闭。"""
        disabled = set()
        for spec in self._iter_switch_group_defs():
            if not spec["enabled"]:
                disabled.add(spec["variable"])
        return disabled

    def _limit_disabled_switch_materials(self, materials):
        """禁用切换时只保留材质槽顺序中的第一套材质。

        生成阶段某些纹理类型可能只返回完整切换绑定的一个子集（例如
        DiffuseMap 的三套材质中当前段只命中前两套）。旧逻辑要求名称集合
        与绑定集合完全相等，导致备用材质绕过过滤并被写入 INI。只要当前
        命中的多个材质全部属于同一个已禁用绑定，就应视为该切换组并禁用。
        """
        if not materials or len(materials) < 2:
            return materials
        names = tuple(sorted(str(getattr(material, "name", "") or "") for material in materials))
        name_set = set(names)
        disabled = self._disabled_switch_variables()
        if not disabled:
            return materials
        for spec in self._iter_switch_group_defs():
            if spec["variable"] in disabled and any(
                len(name_set) >= 2
                and name_set.issubset(set(str(name) for name in binding))
                for binding in spec["bindings"]
            ):
                return materials[:1]
        return materials

    def generate_material_lines(self, matching_materials, param_name, texture_type, obj,
                                texture_folder, all_sections,
                                object_to_diffuse_swapkey, material_group_to_swapkey,
                                swap_key_prefix, next_swap_key_num, used_swap_keys,
                                resource_name_provider=None, alpha_line_provider=None,
                                slot_info=None):
        """最终生成入口的防线：禁用切换组时绝不生成备用资源/INI 条件块。"""
        matching_materials = self._limit_disabled_switch_materials(matching_materials)
        # 每个物体的绑定方式只在本次生成期间生效；基类 create_resource_entry 从
        # ``_active_binding_mode`` 取当前目标部件的 FIXED/DHASH 决策。
        self._active_binding_mode = self._target_binding_mode_for(obj)
        try:
            return super().generate_material_lines(
                matching_materials, param_name, texture_type, obj,
                texture_folder, all_sections, object_to_diffuse_swapkey,
                material_group_to_swapkey, swap_key_prefix, next_swap_key_num,
                used_swap_keys, resource_name_provider=resource_name_provider,
                alpha_line_provider=alpha_line_provider,
                slot_info=slot_info,
            )
        finally:
            self._active_binding_mode = None

    def _target_binding_mode_for(self, obj):
        """按物体名找 target_item 的 binding_mode；找不到默认 FIXED。"""
        object_name = str(getattr(obj, "name", "") or "")
        if not object_name:
            return "FIXED"
        for item in getattr(self, "target_items", []) or []:
            target = getattr(item, "target_object", None)
            if target is None:
                continue
            if str(getattr(target, "name", "") or "") != object_name:
                continue
            mode = str(getattr(item, "binding_mode", "FIXED") or "FIXED").strip().upper()
            return "DHASH" if mode == "DHASH" else "FIXED"
        return "FIXED"

    def _find_workspace_slot_materials(self, obj, slot_info):
        materials = super()._find_workspace_slot_materials(obj, slot_info)
        return self._limit_disabled_switch_materials(materials)

    def _collect_ps_texture_slot_materials(self, obj):
        slots = super()._collect_ps_texture_slot_materials(obj)
        disabled = self._disabled_switch_variables()
        if not disabled:
            return slots
        for slot_info in slots.values():
            materials = list(slot_info.get("materials", {}).values())
            limited = self._limit_disabled_switch_materials(materials)
            if len(limited) < len(materials):
                slot_info["materials"] = OrderedDict(
                    (self._build_material_signature(material), material)
                    for material in limited
                )
        return slots

    def _iter_switch_group_defs(self):
        global_mode = bool(getattr(self, "use_global_assign", False))
        if global_mode:
            yield from self._iter_switch_specs(self.global_switch_groups)
            return
        for item in self.target_items:
            yield from self._iter_switch_specs(item.switch_groups)

    @staticmethod
    def _iter_switch_specs(collection):
        """把一个切换组集合展开成导出用的定义（``collection`` 可为空/None）。"""
        for group in collection or []:
            variable = str(getattr(group, "switch_variable", "") or "").strip()
            if not variable:
                continue
            try:
                bindings = json.loads(
                    str(getattr(group, "bindings", "") or "") or "[]"
                )
            except Exception:
                bindings = []
            if not isinstance(bindings, list):
                bindings = []
            yield {
                "item": None,
                "group": group,
                "enabled": bool(getattr(group, "enabled", True)),
                "variable": variable,
                "comment": str(getattr(group, "comment", "") or "").strip(),
                "key": str(getattr(group, "key", "") or "").strip(),
                "state_count": max(
                    2,
                    int(getattr(group, "state_count", 2) or 2),
                ),
                "bindings": [
                    tuple(names)
                    for names in bindings
                    if isinstance(names, (list, tuple))
                ],
            }

    def _iter_pure_texture_switch_specs(self):
        """纯贴图段可用的切换组：全局组的 + 各附加物体自己的组。

        全局模式下主路径只认 ``global_switch_groups``（它们来自导出链上的部件
        扫描），而纯贴图段覆盖的恰恰是导出链外的物体 —— 那些物体的切换组只存在
        ``target_items`` 自己身上。两处都收，交给下面的 ``used_swap_keys`` 过滤；
        变量名冲突时先到先得（全局组先出），不会把同一套材质写两遍。
        """
        yield from self._iter_switch_group_defs()
        if not bool(getattr(self, "use_global_assign", False)):
            return
        for item in getattr(self, "target_items", []) or []:
            yield from self._iter_switch_specs(
                getattr(item, "switch_groups", []) or []
            )

    def _merge_object_switch_groups(self, item, material_group_to_swapkey):
        """把该物体自己的切换组叠进本次纯贴图生成的映射表（已有键不覆盖）。

        ``generate_material_lines`` 用「材质名集合」在映射表里查切换变量，所以
        每个物体带自己的组进来，就不会和别的物体的变量串套；顺便把档位顺序记进
        ``_material_group_order``，否则第 N 档的材质会和面板上的第 N 档错开。
        """
        order = dict(getattr(self, "_material_group_order", None) or {})
        for spec in self._iter_switch_specs(
            getattr(item, "switch_groups", []) or []
        ):
            for binding in spec["bindings"]:
                if not binding:
                    continue
                key = tuple(binding)
                material_group_to_swapkey.setdefault(key, spec["variable"])
                order.setdefault(key, list(binding))
                order.setdefault(tuple(sorted(binding)), list(binding))
        self._material_group_order = order

    def _prepare_material_group_switch_map(self, material_group_to_swapkey):
        # 同时记录每个切换组的档位顺序（扫描时的 bindings 顺序）：导出生成 if 档位时
        # 要按用户配置的顺序排，否则「第 N 档」会和面板/热键的档位错开。
        self._material_group_order = {}
        for spec in self._iter_switch_group_defs():
            for binding in spec["bindings"]:
                if binding:
                    key = tuple(binding)
                    material_group_to_swapkey.setdefault(
                        key,
                        spec["variable"],
                    )
                    self._material_group_order.setdefault(key, list(binding))
                    self._material_group_order.setdefault(tuple(sorted(binding)), list(binding))

    def _max_ui_switch_number(self):
        prefix, _ = _parse_switch_var_base(self)
        max_number = -1
        for spec in self._iter_switch_group_defs():
            match = re.match(r"^\$?(\w+?)(\d+)$", spec["variable"])
            if not match:
                continue
            if f"${match.group(1)}" != prefix:
                continue
            max_number = max(max_number, int(match.group(2)))
        return max_number

    def _write_keyswap_section(self, sections, spec):
        variable = spec["variable"].lstrip("$")
        if not variable:
            return
        if not str(spec.get("key", "") or "").strip():
            return
        section_name = f"[KeySwap_Diffuse_{variable}]"
        state_count = spec["state_count"]
        values = ",".join(str(index) for index in range(state_count))
        condition = f"${variable} == 0 || ${variable} < {state_count}"
        # 角色门控：与同 ini 的 [KeySwap_*] 物体切换 / 动画驱动 KeyToggle 同口径 ——
        # 只有本部件当帧被绘制过（$active0 = 1）才响应热键。否则同一个键会把别的
        # 角色的贴图一起切走（实机产物 克拉蕾.ini：39 段 KeySwap 里只有
        # KeySwap_Diffuse_* 这两段没有门控）。
        activation_flag = find_activation_flag_in_sections(sections)
        if activation_flag:
            condition = f"{activation_flag} == 1 && ({condition})"
        else:
            _log_missing_activation_flag(section_name)
        lines = []
        if spec["comment"]:
            lines.append(f"; {spec['comment']}")
        # 多个切换组支持共用同一个键（支持同一个按键同时联动控制多个不同物体的切换组）。
        effective_key = resolve_keyswap_key(
            sections, section_name, spec["key"], log_prefix="材质转资源pro"
        )
        if not effective_key:
            return
        lines.extend(
            [
                f"condition = {condition}",
                f"key = {effective_key}",
                "type = cycle",
                f"${variable} = {values}",
            ]
        )
        sections[section_name] = lines

    def _strip_stale_keyswap_blocks(self, sections):
        """清理旧版本误写入的裸 KeySwap_Diffuse 段头及其内容。"""
        bare_header_re = re.compile(
            r"^KeySwap_Diffuse_[A-Za-z0-9_]+$",
            re.IGNORECASE,
        )
        continuation_re = re.compile(
            r"^(?:condition\s*=|key\s*=|type\s*=|\$[A-Za-z0-9_]+\s*=|\s*;)",
            re.IGNORECASE,
        )
        for section_key, section_lines in list(sections.items()):
            cleaned = []
            index = 0
            while index < len(section_lines):
                line = section_lines[index]
                stripped = str(line or "").strip()
                if bare_header_re.match(stripped):
                    index += 1
                    consumed = 0
                    while (
                        index < len(section_lines)
                        and consumed < 8
                    ):
                        candidate = str(section_lines[index] or "").strip()
                        if not candidate or candidate.startswith(";MARK:"):
                            break
                        if not continuation_re.match(candidate):
                            break
                        index += 1
                        consumed += 1
                    continue
                cleaned.append(line)
                index += 1
            sections[section_key] = cleaned

    def define_swapkeys_in_sections(self, sections, keys_to_define):
        """先声明全局变量，再为已扫描出的切换组写入 KeySwap 按键代码。"""
        self._strip_stale_keyswap_blocks(sections)
        super().define_swapkeys_in_sections(sections, keys_to_define)
        used_keys = set(keys_to_define or [])
        # 一个变量只写一段 [KeySwap_Diffuse_<var>]：同变量的每个部件组都会写出
        # 同名 section，后写覆盖先写，同伴停在默认空值时会把用户的按键顶掉。
        # 取该变量里第一个填过按键的组为准（与 UI 控件组/贴图面板口径一致）。
        chosen = OrderedDict()
        for spec in self._iter_switch_group_defs():
            if not spec["enabled"]:
                continue
            if spec["variable"] not in used_keys:
                continue
            if not spec["key"]:
                continue
            chosen.setdefault(spec["variable"], spec)
        for spec in chosen.values():
            self._write_keyswap_section(sections, spec)

    # ------------------------------------------------------------------ #
    # ini_scope 结构化圈定：段 → if/endif 块 → 行分类 → 绘制单元
    # ------------------------------------------------------------------ #

    def _begin_section_ib_scope(self, section_name, lines):
        """登记当前段的 IB 键作用域（段名 / ``hash =`` 行给出）。

        同一 ini 里不同 IB 可能带同名部件，只按名字判定会把别的 IB 的绘制单元
        也当成目标。取不到 IB 键（例如 VB 段的 ``hash`` 是缓冲 hash）时为
        ``None``，表示不做交叉校验、保持既有按名字 / 名称映射的判定。
        """
        self._section_ib_scope = ini_scope.section_ib_key(section_name, lines)

    def _end_section_ib_scope(self):
        """清掉当前段的 IB 键作用域，避免影响下一次处理。"""
        self._section_ib_scope = None

    def _mesh_in_section_ib_scope(self, mesh_name):
        """mesh 名的 IB 键是否与本段一致（任一侧取不到时按一致处理）。"""
        return ini_scope.ib_key_matches(
            getattr(self, "_section_ib_scope", None),
            ini_scope.mesh_ib_key(mesh_name),
        )

    def _unit_is_named_target(self, mesh_name):
        """单元 mesh 是否属于本节点指定部件（名字 / 映射判定 + 段 IB 交叉校验）。"""
        if not self._mesh_in_section_ib_scope(mesh_name):
            return False
        return self.find_object_by_mesh_name(
            mesh_name,
            object_filter=self._is_custom_target,
        ) is not None

    def _unit_has_generated_material(self, lines, unit):
        """单元内是否有材质转资源生成的材质行（``_is_generated_material_line``）。"""
        for index in range(unit["start"], unit["end"]):
            if self._is_generated_material_line(str(lines[index] or "").strip()):
                return True
        return False

    def _unit_is_material_target(self, lines, unit):
        """「实机上真的写到了材质」的目标单元。

        口径 = mesh 属于 target_items **且** 单元内存在材质转资源生成的材质行。
        实机日志里有「N 个目标部件读不到材质……已按非目标部件处理」的情况：
        这类单元没有任何资源引用行，必须按非目标处理（混排拆分时排到非目标块、
        保持游戏原生贴图），否则会把它们的绘制拖到自定义材质之后继承错贴图。
        """
        if not self._unit_is_named_target(unit["mesh"]):
            return False
        return self._unit_has_generated_material(lines, unit)

    def _iter_draw_units(self, lines, material_target=False):
        """用 ini_scope 圈定段内绘制单元；``material_target`` 时标注目标口径。"""
        if not material_target:
            return list(ini_scope.iter_draw_units(lines))

        def _is_material_target(unit):
            return self._unit_is_material_target(lines, unit)

        return list(ini_scope.iter_draw_units(lines, is_target=_is_material_target))

    def _section_custom_mesh_names(self, lines):
        """返回段内属于本节点指定部件的 mesh 注释名称。"""
        names = []
        seen = set()
        dropped = []
        for mesh_name in ini_scope.section_mesh_names(lines):
            if mesh_name in seen:
                continue
            if not self._mesh_in_section_ib_scope(mesh_name):
                # 段 IB 与 mesh 键不一致：按名字本可命中的部件也不再用（否则会把
                # 别的 IB 的同名绘制单元当成目标），但必须留下可见提示，
                # 否则整段静默不产出材质行，实机上看起来像节点没生效。
                if self.find_object_by_mesh_name(
                    mesh_name,
                    object_filter=self._is_custom_target,
                ) is not None:
                    dropped.append(mesh_name)
                continue
            obj = self.find_object_by_mesh_name(
                mesh_name,
                object_filter=self._is_custom_target,
            )
            if obj is None:
                continue
            seen.add(mesh_name)
            names.append(mesh_name)
        self._warn_ib_scope_skipped(dropped)
        return names

    def _warn_ib_scope_skipped(self, mesh_names):
        """段 IB 键与 mesh 键不一致而跳过的部件，各自提示一次。"""
        if not mesh_names:
            return
        warned = getattr(self, "_ib_scope_warned", None)
        if warned is None:
            warned = set()
            try:
                self._ib_scope_warned = warned
            except Exception:
                warned = set()
        scope = getattr(self, "_section_ib_scope", None)
        for mesh_name in mesh_names:
            if mesh_name in warned:
                continue
            warned.add(mesh_name)
            print(
                f"[材质转资源] 段 IB 键({scope}) 与 mesh 键"
                f"({ini_scope.mesh_ib_key(mesh_name)}) 不一致，已跳过 {mesh_name}"
                "（该部件保持游戏原生贴图）"
            )

    def _capture_section_default_resources(self, lines):
        """捕获第一条 mesh 注释之前作为默认值的 Resource/ps-t 赋值与 run。"""
        defaults = OrderedDict()
        run_lines = []
        for line in lines:
            if self.extract_mesh_name(line):
                break
            stripped = str(line or "").strip()
            if not stripped:
                continue
            # 只保留后续“重建时会被材质转资源再次识别并清理”的 run，
            # 否则像 CommandListSkinTexture 这类行会残留在 mesh 块中重复累积。
            if stripped.startswith("run = "):
                run_lines.append(stripped)
                continue
            match = re.match(
                r"^(Resource\\[^=\s]+|ps-t(?:\[[^\]]+\]|\d+))\s*=\s*(.+)$",
                stripped,
                re.IGNORECASE,
            )
            if match:
                defaults.setdefault(match.group(1).strip().casefold(), stripped)
        return defaults, run_lines

    def _insert_restore_blocks(self, lines):
        """在目标 mesh 后面的第一个非指定 mesh 绘制前恢复默认贴图资源。

        不在目标 draw 之后做恢复，是因为当前游戏纹理状态下“draw 后恢复”并不可靠；
        改为在后续默认部件自己的 mesh 注释后插入默认赋值，和材质转资源
        “mesh 前先赋值再 draw”的既有写法一致，也更可靠。

        圈定口径：绘制单元由 :func:`blueprint.ini_scope.iter_draw_units` 给出，
        插入点 = 非指定单元起点（``; [mesh:...]`` 行）之后。这里的“指定”只看
        部件归属（名字 / 名称映射 + 段 IB 交叉校验），不看单元里有没有生成材质行
        —— 「该不该补恢复块」取决于后面还有没有默认部件，和本轮材质生成结果无关。
        """
        if not bool(self.restore_default_textures_after_draw):
            return
        defaults, run_lines = self._capture_section_default_resources(lines)
        if not defaults:
            return

        default_block = [
            RESTORE_MARKER_START,
            *list(defaults.values()),
            *run_lines,
            RESTORE_MARKER_END,
        ]
        insert_positions = []
        seen_custom_target = False
        for unit in self._iter_draw_units(lines):
            if not self._unit_is_named_target(unit["mesh"]):
                if seen_custom_target:
                    insert_positions.append(min(unit["start"] + 1, len(lines)))
                continue
            seen_custom_target = True
        # 从后往前插，前面记录的行号不会被已插入的块顶偏。
        for position in reversed(insert_positions):
            lines[position:position] = list(default_block)
        restore_inserted = bool(insert_positions)
        # 指定部件位于段尾（例如被移动到段尾）时，段内没有后续默认部件可以
        # “顺路”恢复默认贴图，需要在段尾补一次恢复。
        # 仅对原神 GIMI ORFix 写法生效（ORFix 会在描边/夜魂通道按
        # ResourcePST1/PST2 抓取并写回槽位，残留的自定义贴图会污染未指定部件），
        # 其它游戏(ZZZ/崩铁/NTEMI…)保持原有行为，输出完全不变。
        from .node_postprocess_material import _load_gimi_orfix_adapter
        _orfix_adapter = _load_gimi_orfix_adapter()
        if (seen_custom_target and not restore_inserted
                and _orfix_adapter is not None
                and _orfix_adapter.uses_orfix(lines)):
            insert_at = len(lines)
            while insert_at > 0:
                stripped = str(lines[insert_at - 1]).strip()
                if (not stripped
                        or ini_scope.classify_line(stripped) == "mark"):
                    insert_at -= 1
                    continue
                break
            lines[insert_at:insert_at] = default_block

    def _strip_generated_material_lines(self, lines, preserved_ps_slots=None, *,
                                        section_name="", ini_path=""):
        """先移除上一轮写入的恢复块，再交给材质转资源清理常规生成行。"""
        cleaned = []
        skipping_restore_block = False
        for line in lines:
            stripped = str(line or "").strip()
            if stripped == RESTORE_MARKER_START:
                skipping_restore_block = True
                continue
            if stripped == RESTORE_MARKER_END:
                skipping_restore_block = False
                continue
            if not skipping_restore_block:
                cleaned.append(line)
        return super()._strip_generated_material_lines(
            cleaned,
            preserved_ps_slots=preserved_ps_slots,
            section_name=section_name,
            ini_path=ini_path,
        )

    def _move_top_level_targets_to_end(self, lines):
        """把顶层（不被 if 包裹）的目标 mesh 绘制单元移动到本段末尾。

        目标部件最后绘制时，后面不再有默认部件，就不会把自定义贴图状态带到其它
        部件。若目标位于 if/endif 内部，为保证条件块完整暂不移动，仍走默认恢复。

        圈定口径：单元与边界由 :func:`blueprint.ini_scope.iter_draw_units` 给出
        （``chain`` 为空 = 顶层；单元终点已排除下一个兄弟 mesh / ``;MARK:`` /
        目标绘制之后新开的同层 if），目标判定见 ``_unit_is_material_target``。
        """
        target_ranges = []
        for unit in self._iter_draw_units(lines, material_target=True):
            if unit["chain"] or not unit["is_target"]:
                continue
            if not unit["draw_lines"]:
                continue
            target_ranges.append((unit["start"], unit["end"]))

        if not target_ranges:
            return

        moved_segments = []
        for start, end in reversed(target_ranges):
            moved_segments.insert(0, lines[start:end])
            del lines[start:end]

        insert_at = len(lines)
        for index, line in enumerate(lines):
            if ini_scope.classify_line(str(line or "").strip()) == "mark":
                insert_at = index
                break
        for segment in moved_segments:
            lines[insert_at:insert_at] = segment
            insert_at += len(segment)

    def _reorder_units_non_target_first(self, lines):
        """段级稳定重排：所有非目标绘制单元集中在段首、目标单元集中在段尾。

        拆块只能保证「同一个 if 块内非目标在前」；但拆出的非目标块如果原来的位置
        就在若干目标之后（实机例：``左手`` 与 ``阴茎.002`` 同在 ``if $swapkey6 == 0``
        块，块本身排在 15 个目标之后），拆完 ``左手`` 块仍落在目标之后，违反
        「非目标部件的贴图引用与绘制命令必须在所有目标之前」。所以拆块之后再做一次
        段级稳定划分：

        - 把「顶层绘制单元」与「顶层 if 块（含其全部单元）」切成连续的 chunk；
          块的类别取块内全部单元的类别，混排块（拆块保守跳过的那种）直接放弃重排；
        - 非目标 chunk 按原相对顺序前移，目标 chunk 按原相对顺序后移到
          ``;MARK:`` 之前；不含绘制单元的中性块留在两类之间；
        - 段首的前导内容（``hash`` / ``match_first_index`` / 默认贴图绑定等）保持
          原位，``;MARK:`` 之后的内容不参与重排；
        - 已满足顺序时不做任何改动（保证幂等）；含 ``else`` 的块保守跳过整段重排。

        返回是否发生了改动。
        """
        units = [
            unit
            for unit in self._iter_draw_units(lines, material_target=True)
            if unit["is_target"] is not None
        ]
        if not units:
            return False

        tail_anchor = len(lines)
        for index, line in enumerate(lines):
            if ini_scope.classify_line(str(line or "").strip()) == "mark":
                tail_anchor = index
                break

        units = [unit for unit in units if unit["start"] < tail_anchor]
        if not units:
            return False

        blocks = ini_scope.find_if_blocks(lines)
        block_end_map = dict(blocks)
        top_unit_starts = {
            unit["start"] for unit in units if not unit["chain"]
        }
        region_start = min(
            unit["chain"][0][0] if unit["chain"] else unit["start"]
            for unit in units
        )
        if region_start >= tail_anchor:
            return False

        boundary_positions = {
            position
            for position in list(block_end_map) + list(top_unit_starts)
            if region_start <= position < tail_anchor
        }
        boundary_positions.add(tail_anchor)
        boundaries = sorted(boundary_positions)
        if boundaries[0] != region_start:
            return False

        depths = ini_scope.line_depths(lines)
        chunks = []
        for position, chunk_start in enumerate(boundaries[:-1]):
            chunk_end = boundaries[position + 1]
            if chunk_start in block_end_map:
                block_end = block_end_map[chunk_start]
                if block_end >= tail_anchor:
                    return False
                # ``else`` 分支：拆开 / 整体搬动都会改语义，整段保守跳过。
                block_depth = depths[chunk_start] + 1
                for index in range(chunk_start + 1, block_end):
                    if depths[index] == block_depth and ini_scope.is_else_line(lines[index]):
                        return False
                inside = [
                    unit for unit in units
                    if unit["chain"] and unit["chain"][0][0] == chunk_start
                ]
                if inside:
                    flags = [unit["is_target"] for unit in inside]
                    if all(flags):
                        category = "target"
                    elif not any(flags):
                        category = "non_target"
                    else:
                        # 混排块（拆块保守跳过的情形）无法安全整体搬动。
                        return False
                else:
                    category = "neutral"
            elif chunk_start in top_unit_starts:
                unit = next(
                    unit for unit in units
                    if unit["start"] == chunk_start and not unit["chain"]
                )
                category = "target" if unit["is_target"] else "non_target"
            else:
                return False
            if category == "neutral":
                # 无绘制单元的中性块里若藏有绘制命令，顺序无法保证，保守放弃。
                for index in range(chunk_start, chunk_end):
                    if ini_scope.classify_line(lines[index]) == "draw":
                        return False
            chunks.append((chunk_start, chunk_end, category))

        current_categories = [category for _start, _end, category in chunks]
        desired_chunks = (
            [chunk for chunk in chunks if chunk[2] == "non_target"]
            + [chunk for chunk in chunks if chunk[2] == "neutral"]
            + [chunk for chunk in chunks if chunk[2] == "target"]
        )
        if [chunk[2] for chunk in desired_chunks] == current_categories:
            return False

        rebuilt = []
        for chunk_start, chunk_end, _category in desired_chunks:
            rebuilt.extend(lines[chunk_start:chunk_end])
        lines[region_start:tail_anchor] = rebuilt
        return True

    def _find_flat_region_target_ranges(self, lines, region_start, region_end, units=None):
        """查找一段平铺 if 内容中的目标单元范围。

        只取直接挂在该 if 块下（``chain`` 最内层就是 ``region_start - 1`` 处那个
        ``if``）的绘制单元；嵌套 if 内部的 mesh 不参与平铺重排。单元终点由
        :func:`blueprint.ini_scope.iter_draw_units` 给出，并夹在本块 ``endif``
        之前。
        """
        block_start = region_start - 1
        if units is None:
            units = self._iter_draw_units(lines, material_target=True)
        ranges = []
        for unit in units:
            if not unit["chain"] or unit["chain"][-1][0] != block_start:
                continue
            if unit["start"] < region_start or unit["start"] >= region_end:
                continue
            if not unit["is_target"] or not unit["draw_lines"]:
                continue
            ranges.append((unit["start"], min(unit["end"], region_end)))
        return ranges

    def _move_targets_to_end_of_top_level_if_blocks(self, lines):
        """在每个顶层 if/endif 分支内，把目标 mesh 绘制单元移到该分支 endif 前。"""
        for block_start, block_end in ini_scope.find_if_blocks(lines):
            units = self._iter_draw_units(lines, material_target=True)
            # 嵌套游戏 if 内部的 mesh 不能安全按平铺块重排，跳过由默认保护处理。
            nested_mesh_found = any(
                unit["chain"]
                and unit["chain"][0][0] == block_start
                and len(unit["chain"]) > 1
                for unit in units
            )
            if nested_mesh_found:
                continue

            ranges = self._find_flat_region_target_ranges(
                lines,
                block_start + 1,
                block_end,
                units=units,
            )
            if not ranges:
                continue

            moved_segments = []
            removed_count = 0
            for start, end in reversed(ranges):
                moved_segments.insert(0, lines[start:end])
                del lines[start:end]
                removed_count += end - start
            insert_at = block_end - removed_count
            for segment in moved_segments:
                lines[insert_at:insert_at] = segment
                insert_at += len(segment)

    @staticmethod
    def _find_top_level_if_blocks(lines):
        """返回段内所有顶层 if 块的 (起, 止) 行号（含 if 与 endif）。

        解析口径与条件判断节点一致：``if`` / ``endif`` 深度配对，未闭合的块
        保守丢弃（不参与重排）。
        """
        return ini_scope.find_if_blocks(lines)

    @staticmethod
    def _flat_body_guard(body):
        """平铺 if 块体的保守检查：返回 ``None`` 表示可重排，否则返回跳过原因。

        - 顶层出现 ``else`` / ``elseif``：分支依赖同一个 if 结构，拆开会改变语义；
        - 顶层出现 ``;MARK:``：导出期段标记必须留在最外层，不能复制 / 搬动。

        判定用 ``ini_scope`` 的行分类与深度，不再按字符串前缀各自猜。
        """
        depths = ini_scope.line_depths(body)
        for offset, line in enumerate(body):
            if depths[offset] != 0:
                continue
            if ini_scope.classify_line(line) == "mark":
                return "if 块内出现 ;MARK: 段标记"
            if ini_scope.is_else_line(line):
                return "if 块内含 else/else if 分支"
        return None

    @staticmethod
    def _split_preamble_is_safe(preamble):
        """判断 if 块内第一个 mesh 单元之前的公共行能否复制到每个拆分块。

        只允许空行、注释和普通赋值；``run`` / 绘制命令 / 控制流复制后会产生
        重复副作用，遇到就保守放弃拆分。
        """
        for line in preamble:
            kind = ini_scope.classify_line(line)
            if kind in ("neutral", "comment"):
                continue
            if kind in ("run", "draw", "if", "endif", "mark"):
                return False
            if ini_scope.is_else_line(line):
                return False
        return True

    @staticmethod
    def _matswitch_markers_cross_slices(body, unit_starts):
        """成对标记是否被单元边界切开（切了就会拆出半对标记）。

        同时覆盖「一半标记在 preamble、一半在单元」的情况：preamble 会被复制到
        两个块里，标记随之成对翻倍，同样判定为不安全。
        """
        if not body:
            return False
        starts = sorted(set(int(start) for start in unit_starts))
        if not starts:
            return False

        def slice_of(index):
            position = 0
            for order, start in enumerate(starts):
                if index >= start:
                    position = order + 1
            return -1 if index < starts[0] else position

        open_slices = []
        for index, line in enumerate(body):
            marker = MATSWITCH_MARKER_RE.match(str(line or "").strip())
            if not marker:
                continue
            where = slice_of(index)
            if where < 0:
                # preamble 里的标记会被整段复制到每个拆分块：成对出现即不安全。
                return True
            if marker.group("kind") == "begin":
                open_slices.append((where, marker.group("ns"), marker.group("var")))
                continue
            for position, (begin_slice, begin_ns, begin_var) in enumerate(open_slices):
                if begin_ns == marker.group("ns") and begin_var == marker.group("var"):
                    if begin_slice != where:
                        return True
                    open_slices.pop(position)
                    break
        return bool(open_slices)

    def _split_if_block_lines(self, block_lines):
        """尝试把一个顶层 if 块拆成「非目标块 + 目标块」两段行。

        返回 ``(非目标块行, 目标块行)``；块内不混排、含 else/else if、或
        前置公共行不安全时返回 ``None``（保持原样，不产生任何改动）。

        目标口径：按 ``_unit_is_material_target`` —— mesh 属于指定部件**且**单元
        内存在材质转资源生成的材质行。读不到材质的目标部件（实机日志里会被按非
        目标处理）没有资源引用行，必须进非目标块、排在前面，否则会继承自定义
        材质而贴错图。
        """
        if len(block_lines) < 3:
            return None
        body = block_lines[1:-1]
        if self._flat_body_guard(body) is not None:
            return None

        # 只有块体顶层的 mesh 注释才是可重排的单元（嵌套 if 内部的 mesh 保守不动）。
        units = [
            unit
            for unit in ini_scope.iter_draw_units(body)
            if not unit["chain"]
        ]
        if len(units) < 2:
            return None

        target_flags = [
            self._unit_is_material_target(body, unit) for unit in units
        ]
        if all(target_flags) or not any(target_flags):
            return None

        unit_starts = [unit["start"] for unit in units]
        preamble = body[:unit_starts[0]]
        if not self._split_preamble_is_safe(preamble):
            self._warn_skip_if_split("if 块内 mesh 之前有不可安全复制的命令")
            return None

        # 材质切换块的成对标记必须落在同一个单元里：拆块是「复制 if 头 / endif」
        # 再按单元切片，标记被切到两边就会出现两个 begin 一个 end（或反之），
        # 下次重导出配对失败。跨切片的标记块一律放弃拆分（保持原结构）。
        if self._matswitch_markers_cross_slices(body, unit_starts):
            self._warn_skip_if_split("if 块内的材质切换标记跨 mesh 单元")
            return None

        # 单元区间必须首尾相接：``iter_draw_units`` 的第 5 条边界会让「单元内已经
        # 画过之后新开的同深度 if」成为新的范围起点，此时按「下一个单元起点」切片
        # 会把那个独立条件块（里面可能还有别的 mesh / 非目标绘制）并进前一个单元，
        # 拆完非目标绘制就落到目标之后了。遇到任何间隙一律放弃拆分。
        for position, unit in enumerate(units):
            limit = (
                unit_starts[position + 1]
                if position + 1 < len(unit_starts)
                else len(body)
            )
            if int(unit["end"]) < limit:
                self._warn_skip_if_split(
                    "mesh 单元之间还有独立条件块或游离命令"
                )
                return None

        non_target_block = [block_lines[0], *preamble]
        target_block = [block_lines[0], *preamble]
        for position, unit in enumerate(units):
            start = unit_starts[position]
            end = (
                unit_starts[position + 1]
                if position + 1 < len(unit_starts)
                else len(body)
            )
            if target_flags[position]:
                target_block.extend(body[start:end])
            else:
                non_target_block.extend(body[start:end])
        non_target_block.append(block_lines[-1])
        target_block.append(block_lines[-1])
        return non_target_block, target_block

    def _warn_skip_if_split(self, reason):
        """同一个原因只提示一次，避免逐段刷屏。"""
        warned = getattr(self, "_if_split_warned", None)
        if warned is None:
            warned = set()
            try:
                self._if_split_warned = warned
            except Exception:
                warned = set()
        if reason in warned:
            return
        warned.add(reason)
        print(f"[材质转资源] 跳过 if 块拆分：{reason}（保持原条件结构）")

    @staticmethod
    def _move_line_blocks_before_section_mark(lines, ranges):
        """把若干行区间整体移到段尾第一个 ``;MARK:`` 之前。"""
        moved_segments = []
        for start, end in reversed(ranges):
            moved_segments.insert(0, lines[start:end + 1])
            del lines[start:end + 1]
        insert_at = len(lines)
        for index, line in enumerate(lines):
            if ini_scope.classify_line(str(line or "").strip()) == "mark":
                insert_at = index
                break
        for segment in moved_segments:
            lines[insert_at:insert_at] = segment
            insert_at += len(segment)

    def _is_pure_target_if_block(self, block_lines):
        """判断顶层 if 块内的 mesh 单元是否全部是目标（纯目标块）。

        含 else/else if、块内出现 ``;MARK:``、或嵌套 if 内部还有 mesh 的块
        一律返回 False（保守处理，不整体移动）。

        这里的“是目标”只看部件归属（名字 / 名称映射 + 段 IB 交叉校验）：纯目标块
        是**整体原样搬动**、不改变块内绘制顺序，所以沿用既有按归属判定的口径；
        需要“单元里真的写了材质”才成立的判定只在混排拆块（``_split_if_block_lines``）
        里使用。
        """
        if len(block_lines) < 3:
            return False
        body = block_lines[1:-1]
        if self._flat_body_guard(body) is not None:
            return False

        units = []
        for unit in ini_scope.iter_draw_units(body):
            if unit["chain"]:
                # 嵌套 if 内部的 mesh 不参与平铺分类，保守放弃整体移动。
                return False
            units.append(unit)
        if not units:
            return False
        return all(self._unit_is_named_target(unit["mesh"]) for unit in units)

    def _block_has_generated_material(self, lines, block_start, block_end):
        """区间内是否有材质转资源生成的材质行。"""
        for index in range(block_start, block_end + 1):
            if self._is_generated_material_line(str(lines[index] or "").strip()):
                return True
        return False

    def _later_pure_target_block_exists(self, lines, after_index):
        """``after_index`` 之后是否还有纯目标 if 块（段尾已有目标块占位）。"""
        for block_start, block_end in ini_scope.find_if_blocks(lines):
            if block_start <= after_index:
                continue
            if self._is_pure_target_if_block(lines[block_start:block_end + 1]):
                return True
        return False

    def _target_block_needs_move(self, lines, block_end, block_start=None):
        """目标块之后还有非目标 mesh 绘制时才需要移动，否则保持原位。

        ``;MARK:`` 之前已经没有需要让位的非目标绘制时保持原位。

        额外保守项：块内**没有任何材质转资源生成的材质行**时（实机上这些部件按
        非目标处理），若段尾已经另有纯目标块占位，就不再搬动本块 —— 否则拆分后
        的无材质块会在重复处理时被反复搬到目标块前面，输出不再幂等。
        """
        material_block = (
            block_start is not None
            and self._block_has_generated_material(lines, block_start, block_end)
        )
        depths = ini_scope.line_depths(lines)
        cursor = block_end + 1
        for unit in self._iter_draw_units(lines):
            if unit["chain"] or unit["start"] <= block_end:
                continue
            for index in range(cursor, unit["start"]):
                if depths[index] == 0 and ini_scope.classify_line(lines[index]) == "mark":
                    return False
            if not self._unit_is_named_target(unit["mesh"]):
                if (block_start is not None
                        and not material_block
                        and self._later_pure_target_block_exists(lines, block_end)):
                    return False
                return True
            cursor = unit["end"]
        return False

    def _split_mixed_target_if_blocks(self, lines):
        """拆分混排 if 块，并把目标块（纯目标块 / 拆出的目标块）移到段尾。

        游戏 ini 常把多个部件包在同一个条件里（``if $switch == 1`` 下既有默认
        部件 A 又有指定部件 B）。整块既不能置顶（会把 A 连带置顶），也不能整体
        移到段尾（B 会被 A 拖住），所以先按类别拆成同条件、各自 endif 的多个块：
        非目标单元一块在前、目标单元一块在后，再把拆出的目标块移到段尾（第一个
        ``;MARK:`` 之前），随后仍走既有的目标重排与恢复块逻辑。

        另外，块内 mesh 单元全部是目标的“纯目标块”若后面还有非目标绘制，也整体
        移到段尾（内容不变），否则目标会排在非目标之前；本来就在所有非目标之后
        的纯目标块保持原位。

        圈定口径（:mod:`blueprint.ini_scope`）：``if`` / ``endif`` 块由深度配对
        给出；单元起点是 ``; [mesh:...]`` 注释行，终点是下一个兄弟 mesh / 本块
        ``endif`` 之前 / ``;MARK:`` 之前；单元内嵌套的材质切换 if 与 drawindexed
        整体跟随，不会被拆散。拆块时“目标”按 ``_unit_is_material_target`` 判定
        （属于指定部件**且**单元内确有生成材质行）；含 else/else if、块内出现
        ``;MARK:``、或 mesh 之前有不可复制的 ``run``/绘制命令时保守跳过。
        """
        blocks = self._find_top_level_if_blocks(lines)
        if not blocks:
            return
        block_end_map = dict(blocks)
        rebuilt = []
        target_block_ranges = []
        changed = False
        index = 0
        while index < len(lines):
            block_end = block_end_map.get(index)
            if block_end is None:
                rebuilt.append(lines[index])
                index += 1
                continue
            block_lines = lines[index:block_end + 1]
            split_blocks = self._split_if_block_lines(block_lines)
            if split_blocks is not None:
                changed = True
                non_target_block, target_block = split_blocks
                rebuilt.extend(non_target_block)
                target_start = len(rebuilt)
                rebuilt.extend(target_block)
                if self._target_block_needs_move(lines, block_end, block_start=index):
                    target_block_ranges.append((target_start, len(rebuilt) - 1))
            elif self._is_pure_target_if_block(block_lines):
                changed = True
                target_start = len(rebuilt)
                rebuilt.extend(block_lines)
                if self._target_block_needs_move(lines, block_end, block_start=index):
                    target_block_ranges.append((target_start, len(rebuilt) - 1))
            else:
                rebuilt.extend(block_lines)
            index = block_end + 1
        if not changed:
            return
        lines[:] = rebuilt
        if target_block_ranges:
            self._move_line_blocks_before_section_mark(lines, target_block_ranges)

    def process_texture_override_section(
        self,
        section_name,
        all_sections,
        material_group_to_swapkey,
        swap_key_prefix=None,
        next_swap_key_num=None,
        used_swap_keys=None,
        transparency_sections_to_add=None,
        *,
        preserved_tear_sections=(),
    ):
        """只进入包含指定部件的段，并在其绘制后恢复默认贴图。"""
        if used_swap_keys is None or used_swap_keys is Ellipsis:
            used_swap_keys = set()
        if transparency_sections_to_add is None or transparency_sections_to_add is Ellipsis:
            transparency_sections_to_add = OrderedDict()
        if material_group_to_swapkey is None or material_group_to_swapkey is Ellipsis:
            material_group_to_swapkey = {}
        if swap_key_prefix is None or swap_key_prefix is Ellipsis:
            swap_key_prefix = None
        if next_swap_key_num is None or next_swap_key_num is Ellipsis:
            next_swap_key_num = 0

        # 纯贴图替换节点生成的段：只有贴图绑定、没有 mesh 单元，本节点不处理。
        if _is_pure_texture_section_name(section_name):
            return next_swap_key_num

        if bool(getattr(self, "use_global_assign", False)):
            self._prepare_material_group_switch_map(material_group_to_swapkey)
            max_ui_number = self._max_ui_switch_number()
            if max_ui_number >= 0 and next_swap_key_num <= max_ui_number:
                next_swap_key_num = max_ui_number + 1
            return super().process_texture_override_section(
                section_name,
                all_sections,
                material_group_to_swapkey,
                swap_key_prefix=swap_key_prefix,
                next_swap_key_num=next_swap_key_num,
                used_swap_keys=used_swap_keys,
                transparency_sections_to_add=transparency_sections_to_add,
                preserved_tear_sections=preserved_tear_sections,
            )

        lines = all_sections.get(section_name, [])
        # 段级 IB 交叉校验作用域：段名 / hash 行给出的 IB 键与 mesh 名不一致时，
        # 该单元不算目标（避免同名部件跨 IB 误判）。
        self._begin_section_ib_scope(section_name, lines)
        try:
            if not self._section_custom_mesh_names(lines):
                return next_swap_key_num

            self._prepare_material_group_switch_map(material_group_to_swapkey)
            max_ui_number = self._max_ui_switch_number()
            if max_ui_number >= 0 and next_swap_key_num <= max_ui_number:
                next_swap_key_num = max_ui_number + 1

            result = super().process_texture_override_section(
                section_name,
                all_sections,
                material_group_to_swapkey,
                swap_key_prefix=swap_key_prefix,
                next_swap_key_num=next_swap_key_num,
                used_swap_keys=used_swap_keys,
                transparency_sections_to_add=transparency_sections_to_add,
                preserved_tear_sections=preserved_tear_sections,
            )
            self._split_mixed_target_if_blocks(lines)
            self._move_targets_to_end_of_top_level_if_blocks(lines)
            self._move_top_level_targets_to_end(lines)
            # 拆块只保证块内非目标在前；这里再做段级稳定划分，保证
            # 「所有非目标绘制单元 < 所有目标绘制单元」（含被移到段中的非目标块）。
            self._reorder_units_non_target_first(lines)
            self._insert_restore_blocks(lines)
            return result
        finally:
            self._end_section_ib_scope()

    def draw_material_detection_panel(self, context, layout):
        """材质检测窗口（可折叠），检测范围跟随“使用全局指定”开关。"""
        layout.separator()
        header_row = layout.row(align=True)
        header_row.prop(
            self,
            "show_detect_panel",
            icon="TRIA_DOWN" if self.show_detect_panel else "TRIA_RIGHT",
            text="材质检测",
            emboss=False,
        )
        if not self.show_detect_panel:
            return

        box = layout.box()
        prefix_row = box.row(align=True)
        prefix_row.label(text="检测前缀:", icon="FILTER")
        op = prefix_row.operator("ssmt.custom_material_detect_add_prefix", text="", icon="ADD")
        op.node_name = self.name

        for index, item in enumerate(self.material_detect_prefixes):
            row = box.row(align=True)
            row.label(text=item.prefix, icon="MATERIAL")
            remove = row.operator(
                "ssmt.custom_material_detect_remove_prefix",
                text="",
                icon="X",
            )
            remove.node_name = self.name
            remove.item_index = index

        input_row = box.row(align=True)
        input_row.prop(self, "temp_prefix_input", text="", icon="CONSOLE")
        add_custom = input_row.operator(
            "ssmt.custom_material_detect_add_custom_prefix",
            text="",
            icon="ADD",
        )
        add_custom.node_name = self.name

        btn_row = box.row(align=True)
        detect = btn_row.operator("ssmt.custom_material_detect", text="检测材质", icon="VIEWZOOM")
        detect.node_name = self.name
        clear = btn_row.operator("ssmt.custom_material_detect_clear", text="清除", icon="X")
        clear.node_name = self.name

        if self.detected_materials:
            result_box = box.box()
            result_box.label(
                text=f"缺失材质 ({len(self.detected_materials)} 个)",
                icon="ERROR",
            )
            for item in self.detected_materials:
                row = result_box.row(align=True)
                row.label(text=item.object_name, icon="OBJECT_DATA")
                row.label(text=f"缺少: {item.missing_prefix}", icon="ERROR")
        elif self.detect_all_ok:
            box.label(text="全部正确", icon="CHECKMARK")

    def _draw_switch_preview_row(self, layout, group):
        """一行贴图预览档位按钮：点一下就把该分组的部件切到那一档。

        档数少时每个档一个按钮（按下态 = 当前预览档），档数多时用一个循环按钮；
        预览中额外给一个「恢复」按钮（LOOP_BACK），点它写回预览前的材质。
        """
        variable = str(getattr(group, "switch_variable", "") or "").strip()
        if not variable:
            return
        state_count = max(2, int(getattr(group, "state_count", 2) or 2))
        current = _group_preview_state(group)

        row = layout.row(align=True)
        row.label(text="贴图预览", icon="HIDE_OFF")
        if state_count <= PREVIEW_MAX_DIRECT_BUTTONS:
            for index in range(state_count):
                button = row.operator(
                    "ssmt.custom_material_preview_switch",
                    text=str(index + 1),
                    depress=current == index,
                )
                button.node_name = self.name
                button.switch_variable = variable
                button.state = index
        else:
            button = row.operator(
                "ssmt.custom_material_preview_switch",
                text=f"{current + 1 if current >= 0 else 1}/{state_count}",
                depress=current >= 0,
            )
            button.node_name = self.name
            button.switch_variable = variable
            button.state = PREVIEW_STATE_CYCLE

        if current >= 0:
            restore = row.operator(
                "ssmt.custom_material_preview_switch", text="", icon="LOOP_BACK"
            )
            restore.node_name = self.name
            restore.switch_variable = variable
            restore.state = PREVIEW_STATE_NONE
            layout.label(
                text=(
                    f"预览中（第 {current + 1}/{state_count} 套贴图）"
                    "——只改视口显示，导出不受影响"
                ),
                icon="INFO",
            )

    def _draw_target_input_panel(self, context, layout, as_extra_objects=False):
        """目标部件输入框；全局模式下同一张表退化为「附加物体列表」。"""
        title = layout.box()
        if as_extra_objects:
            title.label(
                text="附加物体（只在导出链外时出手：生成独立贴图替换片段）",
                icon="OBJECT_DATA",
            )
            title.label(
                text="在导出链上的照常按全局逻辑处理；不在导出链的写成一个独立 ini 片段，"
                "按该贴图自己的贴图标记选写法（Hash / 插槽）",
                icon="INFO",
            )
        else:
            title.label(text="目标部件（仅这些部件会按材质生成）", icon="OBJECT_DATA")
            title.label(
                text="未在此列表中的部件保持默认配置，不会修改",
                icon="INFO",
            )

        rows = layout.box()
        header = rows.row(align=True)
        header.label(
            text=(
                f"附加物体（{len(self.target_items)} 个）"
                if as_extra_objects
                else f"部件输入框（{len(self.target_items)} 个）"
            )
        )
        if not as_extra_objects:
            scan = header.operator(
                "ssmt.custom_material_assign_scan_objects",
                text="扫描蓝图物体",
                icon="VIEWZOOM",
            )
            scan.node_name = self.name
        add = header.operator(
            "ssmt.custom_material_assign_add_selected",
            text="添加选中",
            icon="ADD",
        )
        add.node_name = self.name
        clear_targets = header.operator(
            "ssmt.custom_material_assign_clear_targets", text="清空", icon="TRASH"
        )
        clear_targets.node_name = self.name

        grouped = OrderedDict()
        for index, item in enumerate(self.target_items):
            for group in item.switch_groups:
                variable = str(getattr(group, "merge_group_id", "") or "").strip() or f"__single_{index}"
                if variable:
                    grouped.setdefault(variable, []).append((index, item, group))
        merged_groups = {variable: entries for variable, entries in grouped.items() if len(entries) > 1}
        primary_indices = {entries[0][0] for entries in merged_groups.values()}
        merged_member_indices = {entry[0] for entries in merged_groups.values() for entry in entries}

        def draw_target_row(parent, index, item, label):
            row = parent.row(align=True)
            # Object 指针字段自带吸管（Blender 4.x/5.x），不再额外画一个自绘吸管按钮。
            row.prop(item, "target_object", text=label)
            remove_row = row.row(align=True)
            remove_row.enabled = len(self.target_items) > 1
            remove = remove_row.operator("ssmt.custom_material_assign_remove_target", text="", icon="X")
            remove.node_name = self.name
            remove.item_index = index
            target = item.target_object
            if target is None:
                parent.label(text="未指定（点右侧吸管在视图中拾取，或从大纲拖入）", icon="INFO")
            elif target.type != "MESH":
                parent.label(text="仅支持网格物体", icon="ERROR")
            else:
                parent.label(text=f"物体: {target.name}", icon="MESH_DATA")
                parent.prop(item, "binding_mode", text="贴图绑定")

        def draw_switch_controls(parent, group, group_index=1):
            header = parent.row(align=True)
            header.prop(
                group,
                "enabled",
                text="",
                icon="CHECKBOX_HLT" if group.enabled else "CHECKBOX_DEHLT",
            )
            header.label(text=f"贴图切换 {group_index}（{group.state_count} 档）", icon="KEYFRAME_HLT")
            parent.prop(group, "switch_variable", text="材质切换变量")
            parent.prop(group, "comment", text="备注")
            self._draw_switch_key_control(parent, group)
            self._draw_switch_preview_row(parent, group)

        for index, item in enumerate(self.target_items):
            if index not in primary_indices:
                continue
            # 共享组主窗口：多个部件框在同一窗口内，控件只保留一套。
            matching = [entries for entries in merged_groups.values() if entries[0][0] == index]
            if matching:
                for entries in matching:
                    first_group = entries[0][2]
                    group_box = rows.box()
                    # 组头：明确写出「这一组有几个部件共用同一个切换变量」。
                    # 以前这里只写「部件指定组（N 档）」，成员行又和独立部件长得一样，
                    # 滚到中段就完全看不出它们是一组（数据其实早已合并成同一个 $swapkey）。
                    group_box.label(
                        text=f"贴图切换组（{len(entries)} 个部件共用同一个切换）",
                        icon="LINKED",
                    )
                    draw_switch_controls(group_box, first_group)
                    members_box = group_box.box()
                    members_box.label(
                        text=f"组内共用此切换的部件（{len(entries)} 个）",
                        icon="GROUP",
                    )
                    for member_index, member_item, _group in entries:
                        draw_target_row(members_box, member_index, member_item, f"部件 {member_index + 1}")
                continue
            box = rows.box()
            draw_target_row(box, index, item, f"部件 {index + 1}")
            for group_index, group in enumerate(item.switch_groups, 1):
                draw_switch_controls(box, group, group_index)

        # 未指定或未形成共享组的条目仍保持原有独立窗口。
        for index, item in enumerate(self.target_items):
            if index in merged_member_indices:
                continue
            box = rows.box()
            draw_target_row(box, index, item, f"部件 {index + 1}")
            for group_index, group in enumerate(item.switch_groups, 1):
                draw_switch_controls(box, group, group_index)

    def _switch_group_key_path(self, target_group):
        target_pointer = (
            target_group.as_pointer()
            if hasattr(target_group, "as_pointer")
            else id(target_group)
        )
        for item_index, item in enumerate(self.target_items):
            for group_index, group in enumerate(item.switch_groups):
                pointer = group.as_pointer() if hasattr(group, "as_pointer") else id(group)
                if pointer == target_pointer:
                    return f"target_items[{item_index}].switch_groups[{group_index}].key"
        for group_index, group in enumerate(self.global_switch_groups):
            pointer = group.as_pointer() if hasattr(group, "as_pointer") else id(group)
            if pointer == target_pointer:
                return f"global_switch_groups[{group_index}].key"
        return ""

    def _draw_switch_key_control(self, parent, group):
        row = parent.row(align=True)
        target_path = self._switch_group_key_path(group)
        row.prop(group, "key", text="切换按键")
        if target_path:
            op = row.operator("ssmt.key_picker", text="选键", icon='KEYINGSET')
            op.node_name = self.name
            op.node_tree_name = self.id_data.name
            op.target_prop = target_path

    def _draw_global_switch_panel(self, context, layout):
        """全局模式：显示全局贴图切换框。"""
        box = layout.box()
        header = box.row(align=True)
        header.label(
            text=f"贴图切换框（{len(self.global_switch_groups)} 个切换组）",
            icon="KEYFRAME_HLT",
        )
        if not self.global_switch_groups:
            box.label(
                text="尚未扫描：在全局模式下点击上方「全局扫描贴图切换」",
                icon="INFO",
            )

        grouped = OrderedDict()
        for group in self.global_switch_groups:
            variable = str(getattr(group, "merge_group_id", "") or "").strip() or f"__single_{getattr(group, 'object_name', '')}"
            if variable:
                grouped.setdefault(variable, []).append(group)
        for variable, entries in grouped.items():
            group_box = box.box()
            first_group = entries[0]
            if len(entries) > 1:
                group_box.label(text=f"共享切换组（{first_group.state_count} 档）", icon="LINKED")
            else:
                group_box.label(text=f"贴图切换（{first_group.state_count} 档）", icon="KEYFRAME_HLT")
            parts_box = group_box.column(align=True)
            for group in entries:
                row = parts_box.row(align=True)
                row.label(text=str(getattr(group, "object_name", "") or "(未命名部件)"), icon="OBJECT_DATA")
            header = group_box.row(align=True)
            header.prop(first_group, "enabled", text="", icon="CHECKBOX_HLT" if first_group.enabled else "CHECKBOX_DEHLT")
            header.label(text=f"贴图切换 1（{first_group.state_count} 档）", icon="KEYFRAME_HLT")
            group_box.prop(first_group, "switch_variable", text="材质切换变量")
            group_box.prop(first_group, "comment", text="备注")
            self._draw_switch_key_control(group_box, first_group)
            self._draw_switch_preview_row(group_box, first_group)

    def draw_buttons(self, context, layout):
        layout.prop(self, "use_global_assign", text="使用全局指定")
        if self.use_global_assign:
            layout.label(
                text="已开启：所有部件按材质转资源逻辑处理"
                "（附加物体里导出链外的写成独立贴图替换片段）",
                icon="INFO",
            )
        else:
            layout.label(
                text="仅处理下方列表中指定的部件",
                icon="INFO",
            )

        scan_row = layout.row(align=True)
        scan = scan_row.operator(
            "ssmt.custom_material_scan_switches",
            text="全局扫描贴图切换",
            icon="FILE_REFRESH",
        )
        scan.node_name = self.name
        clear = scan_row.operator(
            "ssmt.custom_material_clear_switches",
            text="清除",
            icon="X",
        )
        clear.node_name = self.name
        if _has_active_preview(self):
            restore_all = scan_row.operator(
                "ssmt.custom_material_preview_restore_all",
                text="退出预览",
                icon="LOOP_BACK",
            )
            restore_all.node_name = self.name
        layout.prop(self, "preview_material_shading")

        if self.use_global_assign:
            self._draw_global_switch_panel(context, layout)
            self._draw_target_input_panel(context, layout, as_extra_objects=True)
        else:
            self._draw_target_input_panel(context, layout)

        options = layout.box()
        options.label(text="材质转资源选项", icon="MATERIAL")
        options.prop(self, "material_to_resource_override")
        options.prop(self, "restore_default_textures_after_draw")
        if not self.use_global_assign:
            options.prop(self, "clear_non_target_textures")
        options.prop(self, "debug_disable_fx_ttl")
        options.prop(self, "export_textures_as_dds")

        layout.label(
            text="材质命名前缀沿用材质转资源规则（如 DiffuseMap_xxx）",
            icon="INFO",
        )
        if self.use_global_assign:
            layout.label(
                text="全局指定已开启：未处理单独目标移动/默认恢复逻辑",
                icon="INFO",
            )
        else:
            layout.label(
                text="顶层指定部件会自动移到本段末尾绘制，避免污染后续部件",
                icon="SORT_ASC",
            )
            layout.label(
                text="导出 Mod 时自动执行；未指定部件对应的 INI 段不会被修改",
                icon="TIME",
            )
            layout.label(
                text="列表里不在导出链的物体：生成独立贴图替换片段"
                "（按该贴图的贴图标记选 Hash / 插槽写法）",
                icon="TEXTURE",
            )
        self.draw_material_detection_panel(context, layout)

    # ------------------------------------------------------------------ #
    # 清除未指定部件的游戏贴图（勾选 clear_non_target_textures 时启用）
    # ------------------------------------------------------------------ #

    def _mesh_name_verdict(self, mesh_name, mesh_verdict_cache, target_ibs=None):
        """``[mesh:...]`` 名 -> ``target`` / ``non_target`` / ``unknown``。

        精确名找得到物体时按目标列表判定，和原来一致。**找不到物体时**改用
        IB 键回退：导出 ini 的 mesh 注释常只有 IB 键（``LOD0.6ef3d666-888-0``），
        而物体名后面带部件名（``LOD0.6ef3d666-888-0.武器翅膀花纹贴片``），精确
        查找必然落空——若不做回退，整段都会被当成「归属不明」保护起来，未指定
        部件的贴图永远清不掉。

        * IB 键在目标集合里 -> ``target``：同一个 IB 可能还有别的目标部件
          （名字没在这条注释里出现），保守按目标保留。
        * IB 键存在但不在集合里 -> ``non_target``：本段确实没有目标部件。
        * 连 IB 键都提取不到 -> ``unknown``：保持原来的保守语义，原样保留。

        ``target_ibs`` 可由调用方预算一次传进来（``_clear_non_target_textures``
        会传）；不传时内部用 ``_target_ib_set()`` 现算，方便测试直接调用。
        """
        verdict = mesh_verdict_cache.get(mesh_name)
        if verdict is None:
            obj = self.find_object_by_mesh_name(mesh_name, object_filter=None)
            if obj is not None:
                if self._is_custom_target(obj):
                    verdict = "target"
                else:
                    verdict = "non_target"
            else:
                if target_ibs is None:
                    target_ibs = self._target_ib_set()
                ib_key = self._ib_key_from_name(mesh_name)
                if ib_key is None:
                    verdict = "unknown"
                elif ib_key in target_ibs:
                    verdict = "target"
                else:
                    verdict = "non_target"
            mesh_verdict_cache[mesh_name] = verdict
        return verdict

    def _target_has_readable_material(self, obj, probe_cache):
        """目标部件是否读得到材质（没材质/材质节点不对都算读不到）。

        判据与材质转资源生成绑定用的是同一套 ``find_matching_materials``：
        它读不到材质时就不会给该部件写资源引用，该部件随后会继承同段里别的
        绑定——所以这里必须把这类部件按非目标处理，否则贴图是错的。
        """
        key = str(getattr(obj, "name", "") or "")
        cached = probe_cache.get(key)
        if cached is not None:
            return cached
        readable = False
        for texture_type in _MATERIAL_PROBE_TYPES:
            try:
                if self.find_matching_materials(obj, texture_type):
                    readable = True
                    break
            except Exception:  # noqa: BLE001 - 材质异常一律按“读不到”处理
                continue
        probe_cache[key] = readable
        return readable

    @staticmethod
    def _collect_mesh_binding_lines(lines):
        """按「绘制点」把贴图绑定行归给网格。

        返回 ``[(网格名, {参数: 行号}, 绘制行号)]``。3DMigoto 里槽位赋值对
        之后的绘制持续生效，所以一个网格实际用到的绑定 = 它这条
        ``drawindexed`` 之前最后一次设置的那批值。基础导出把绑定写在
        ``; [mesh:...]`` 之前，材质转资源重建后写在注释之后，按绘制点取可以让
        两种排布都归到正确的网格。
        """
        positions = []
        for index, line in enumerate(lines):
            mesh_name = _MESH_COMMENT_RE.search(str(line))
            if mesh_name:
                positions.append((index, mesh_name.group(1)))
        if not positions:
            return []

        collected = []
        latest = {}
        cursor = 0
        for order, (pos, name) in enumerate(positions):
            next_pos = (
                positions[order + 1][0] if order + 1 < len(positions) else len(lines)
            )
            draw_pos = next_pos
            for index in range(pos, next_pos):
                stripped = str(lines[index]).strip().lower()
                if stripped.startswith("drawindexed") or stripped.startswith("draw "):
                    draw_pos = index
                    break
            for index in range(cursor, draw_pos):
                match = _TEXTURE_BINDING_RE.match(str(lines[index]))
                if match:
                    latest[match.group("param")] = index
            collected.append((name, dict(latest), draw_pos))
            cursor = draw_pos
        return collected

    @staticmethod
    def _collect_filename_references(ini_files):
        """收集所有 INI 中 ``filename = ...`` 指向的相对路径（小写正斜杠）。"""
        referenced = set()
        for ini_file in ini_files:
            try:
                with open(ini_file, "r", encoding="utf-8") as handle:
                    content = handle.read()
            except OSError:
                continue
            for line in content.splitlines():
                match = _FILENAME_LINE_RE.match(line)
                if not match:
                    continue
                value = match.group("value").strip().replace("\\", "/")
                if value:
                    referenced.add(value.lower())
        return referenced

    @staticmethod
    def _resolve_mod_relative_path(mod_export_path, relative):
        """把 mod 根目录下的相对路径解析为绝对路径；越界返回 ``None``。"""
        root_abs = os.path.realpath(os.path.abspath(mod_export_path))
        candidate = os.path.realpath(
            os.path.abspath(os.path.join(root_abs, str(relative).replace("\\", os.sep).replace("/", os.sep)))
        )
        try:
            if os.path.commonpath((os.path.normcase(root_abs), os.path.normcase(candidate))) != os.path.normcase(root_abs):
                return None
        except ValueError:
            return None
        return candidate

    @staticmethod
    def _resource_still_referenced(sections, resource_name):
        """段集合中是否还有对 ``resource_name`` 的引用（段头行不算引用）。"""
        pattern = re.compile(
            r"(?<![\w\-.])" + re.escape(resource_name) + r"(?![\w\-])"
        )
        for lines in sections.values():
            for line in lines:
                if pattern.search(str(line)):
                    return True
        return False

    def _clear_non_target_textures(self, mod_export_path):
        """让目标部件列表之外的其他部件回退游戏原生贴图。

        做法是**利用同 hash 段内的绘制顺序**：依次把绑定行按 ``; [mesh:...]``
        注释与绘制点归到具体部件；只要某个网格排在段内所有 MOD 覆盖（也就是
        目标部件/归属不明部件的绘制点）**之前**，它绘制时槽位里还是游戏自己
        绑定的纹理，此时把它的 ``Resource\\ZZMI\\Xxx = ref ...`` 置成 ``= null``
        （ZZMI 的 SlotFix 用 ``unless_null``，源为 null 就不会覆盖槽位），
        它便停留在游戏原生贴图上。

        **绝不写 ``ps-tN = null``**：那是显式解绑，会让该部件直接变纯黑
        （2026-10-06 实测）。按参数类型分流（``_is_slot_style_param``）：
        ``Resource\\<ns>\\Xxx`` 这类别名置 ``= null``；``ps-tN`` / ``this``
        这类直接指向槽位的绑定**整行删除**（不写赋值 = 游戏原生贴图还在槽位里）。
        排在 MOD 覆盖之后的非目标网格不做处理并计数上报，因为那时槽位已被前面
        的块占住，回退同样拿不到原生贴图。

        随后回收因此失去全部引用的 ``[Resource-...]`` / ``[Resource_...]``
        定义段，最后删除这些定义段指向的、不再被任何 INI 引用的贴图文件。
        段内没有 ``; [mesh:...]`` 注释时无从判定归属，整段保持原样。

        另外，**目标部件列表里读不到材质的部件一律视作非目标**：没设材质或材质
        节点配置不正确时，材质转资源不会给它写资源引用，它只会继承同段别的
        绑定而显示错误贴图。这类部件同样会被置空回退原生，并在结束时逐个点名
        提示，方便回去补材质。
        """
        target_names = self._target_object_set()
        if not target_names:
            return 0
        # 名字查不到物体时的 IB 回退集合（每个文件/段共用一份，避免重复计算）。
        target_ibs = self._target_ib_set()

        ini_files = sorted(glob.glob(os.path.join(mod_export_path, "*.ini")))
        if not ini_files:
            return 0

        removed_bindings = 0
        removed_slot_lines = 0
        removed_sections = 0
        skipped_sections = 0
        skipped_meshes = 0
        no_material_meshes = []
        freed_filenames = set()
        mesh_verdict_cache = {}
        material_probe_cache = {}

        for ini_file in ini_files:
            try:
                with open(ini_file, "r", encoding="utf-8") as handle:
                    content = handle.read()
            except OSError as exc:
                print(f"[材质转资源pro] 清除未指定部件贴图失败 {ini_file}: {exc}")
                continue

            # 与材质转资源保持同一口径：驱动块与自动追加尾段整体剥出后原样拼回。
            preserved_driver_content, content = self.split_anim_driver_block_content(content)
            content, preserved_tail_content = self.split_auto_appended_tail_content(content)

            preamble_lines, sections = self._parse_ini_content(content)
            if not sections:
                continue

            freed_resources = set()
            changed = False
            for section_name in list(sections.keys()):
                if not str(section_name).startswith("[TextureOverride_"):
                    continue
                # 纯贴图替换节点的段：不参与「清除未指定部件贴图」（它本来就没有 mesh 单元）。
                if _is_pure_texture_section_name(section_name):
                    continue
                lines = sections[section_name]
                mesh_bindings = self._collect_mesh_binding_lines(lines)
                if not mesh_bindings:
                    if any(_TEXTURE_BINDING_RE.match(str(line)) for line in lines):
                        skipped_sections += 1
                    continue

                protected_lines = set()
                mesh_verdicts = []
                boundary = None
                for mesh_name, bindings, draw_pos in mesh_bindings:
                    verdict = self._mesh_name_verdict(
                        mesh_name, mesh_verdict_cache, target_ibs
                    )
                    if verdict == "target":
                        target_obj = self.find_object_by_mesh_name(mesh_name, object_filter=None)
                        if target_obj is not None and not self._target_has_readable_material(
                            target_obj, material_probe_cache
                        ):
                            # 目标部件但读不到材质：材质转资源根本不会给它写引用，
                            # 它只会继承同段里别的绑定（贴图是错的）。按非目标处理。
                            verdict = "missing_material"
                            if mesh_name not in no_material_meshes:
                                no_material_meshes.append(mesh_name)
                    mesh_verdicts.append((verdict, bindings, draw_pos))
                    if verdict not in ("non_target", "missing_material"):
                        # target：目标部件正在使用；unknown：名字对不上任何导出
                        # 物体、也提取不到 IB 键，归属不明。两者都必须原样保留，
                        # 并构成 MOD 覆盖的边界——只有排在它们之前的绘制才拿得到
                        # 游戏原生贴图。
                        protected_lines.update(bindings.values())
                        if boundary is None or draw_pos < boundary:
                            boundary = draw_pos

                foreign_bindings = {}
                for verdict, bindings, draw_pos in mesh_verdicts:
                    if verdict not in ("non_target", "missing_material"):
                        continue
                    if boundary is not None and draw_pos > boundary:
                        # 排在 MOD 覆盖之后，槽位已被前面的块占住，置 null 也
                        # 只是「不覆盖」，拿不到原生贴图。保持原样并上报。
                        skipped_meshes += 1
                        continue
                    for param, index in bindings.items():
                        foreign_bindings.setdefault(index, param)

                # 孤儿绑定行：被后续赋值覆盖、任何绘制点都用不到（典型是基础
                # 导出给第一个子网格写、而该段每个网格又都有自己的绑定时的那
                # 一份段级默认值）。置空它们不影响任何绘制，却能解除对
                # Resource 定义段的引用，让贴图真正可回收。
                # 例外：``if`` … ``endif`` 条件块内的赋值按运行期条件择一
                # （材质切换组同一参数在多个分支各写一条），不是孤儿，必须原样
                # 保留 —— 否则除末档以外的档位会被整批置成 ``= null``。
                used_indexes = {
                    index for _, bindings, _ in mesh_verdicts for index in bindings.values()
                }
                conditional_indexes = _collect_conditional_block_indexes(lines)
                for index, line in enumerate(lines):
                    if index in used_indexes or index in conditional_indexes:
                        continue
                    match = _TEXTURE_BINDING_RE.match(str(line))
                    if match:
                        foreign_bindings.setdefault(index, match.group("param"))

                if not foreign_bindings:
                    continue

                section_changed = False
                new_lines = []
                for index, line in enumerate(lines):
                    if index in foreign_bindings and index not in protected_lines:
                        match = _TEXTURE_BINDING_RE.match(str(line))
                        if match:
                            freed_resources.add(match.group("resource"))
                            removed_bindings += 1
                            if _is_slot_style_param(match.group("param")):
                                # ps-tN / this 直接指向游戏槽位：写 ``= null`` 是
                                # 显式解绑（部件纯黑），只能整行删除——不写赋值，
                                # 游戏自己绑定的那张纹理就还在槽位里。
                                removed_slot_lines += 1
                                section_changed = True
                                continue
                            new_lines.append(f"{foreign_bindings[index]} = null")
                            section_changed = True
                            continue
                    new_lines.append(line)
                if section_changed:
                    sections[section_name] = new_lines
                    changed = True

            if not changed:
                continue

            remaining_tokens = set()
            for lines in sections.values():
                for line in lines:
                    match = _TEXTURE_BINDING_RE.match(str(line))
                    if match:
                        remaining_tokens.add(match.group("resource"))

            for section_name in list(sections.keys()):
                if not _RESOURCE_SECTION_RE.match(str(section_name)):
                    continue
                resource_name = str(section_name).strip().strip("[]").strip()
                if resource_name not in freed_resources:
                    continue
                if resource_name in remaining_tokens:
                    continue
                if self._resource_still_referenced(sections, resource_name):
                    continue
                for line in sections[section_name]:
                    file_match = _FILENAME_LINE_RE.match(str(line))
                    if file_match:
                        freed_filenames.add(file_match.group("value").strip().replace("\\", "/"))
                del sections[section_name]
                removed_sections += 1

            new_content = self._serialize_ini_content(
                preamble_lines,
                sections,
                preserved_tail_content=preserved_tail_content,
                preserved_driver_content=preserved_driver_content,
            )
            with open(ini_file, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(new_content)

        removed_files = 0
        dropped_plans = 0
        if freed_filenames:
            still_referenced = self._collect_filename_references(ini_files)
            for relative in sorted(freed_filenames):
                if relative.lower() in still_referenced:
                    continue
                # 贴图计划（落盘前联合去重）：还没落盘的贴图直接取消计划项，
                # 不再「复制出来再删掉」；已落盘的（上次导出的旧文件）走下面的删除。
                if TextureExportPlan is not None:
                    dropped_plans += TextureExportPlan.drop_by_ini_filename(relative)
                target_path = self._resolve_mod_relative_path(mod_export_path, relative)
                if target_path is None or not os.path.isfile(target_path):
                    continue
                try:
                    os.remove(target_path)
                    removed_files += 1
                except OSError as exc:
                    print(f"[材质转资源pro] 删除贴图失败 {target_path}: {exc}")

        if removed_bindings or removed_sections or removed_files or dropped_plans:
            print(
                f"[材质转资源pro] 已清除未指定部件贴图：回退绑定行 {removed_bindings}"
                f"（删除槽位绑定 {removed_slot_lines} 行、别名置空 "
                f"{removed_bindings - removed_slot_lines} 行）、"
                f"资源定义段 {removed_sections}、贴图文件 {removed_files}"
                f"、取消未落盘计划 {dropped_plans}"
            )
        if skipped_sections:
            print(
                f"[材质转资源pro] 有 {skipped_sections} 个段含无法归属的网格，已保持原样"
            )
        if skipped_meshes:
            print(
                f"[材质转资源pro] 有 {skipped_meshes} 个非目标网格排在 MOD 覆盖之后"
                f"（同 hash 段内），置 null 拿不到原生贴图，已保持原样"
            )
        if no_material_meshes:
            # 提示语只用 ASCII 标点：Windows 上 stdout 可能是 GBK，emoji/特殊符号
            # 会直接抛 UnicodeEncodeError 把导出打断。
            print(
                f"[材质转资源pro] 警告：以下 {len(no_material_meshes)} 个目标部件读不到材质"
                "（未设置材质或材质节点配置不正确），已按非目标部件处理"
                "并回退游戏原生贴图："
            )
            for mesh_name in no_material_meshes:
                print(f"    - {mesh_name}")
        return removed_bindings + removed_sections + removed_files

    # ---- 纯贴图模式（目标物体不在导出链） ---------------------------------
    #
    # 物体列表里的物体**本次导出没有产出网格段**（不在导出链上）时，按纯贴图替换模式
    # 处理：只生成贴图绑定，不写任何 ib / vb0 / drawindexed；产物是一个独立 ini 片段
    # 文件，不碰主 ini。每个贴图按它自己的贴图标记选写法（Hash → 哈希段，Slot / 无标记
    # → 槽位段），槽位段带 ``Resource\<ns>\<槽> = null`` 兜底。切换组直接用本节点目标
    # 部件上的 switch_groups（变量/按键/档数/备注与常规路径共用同一套数据）。

    @staticmethod
    def _pure_texture_slot_layout():
        """当前游戏执行逻辑的贴图槽位映射；不支持时返回 ``(None, None)``。"""
        try:
            from ..common.global_config import GlobalConfig
            from ..common.logic_name import LogicName

            logic_name = getattr(GlobalConfig, "logic_name", "") or ""
        except Exception:
            return None, None
        if LogicName.is_zzmi_family(logic_name):
            return (
                _MATERIAL_PURE_TEXTURE_SLOTS_ZZMI,
                _MATERIAL_PURE_TEXTURE_SET_TEXTURES_ZZMI,
            )
        if logic_name == LogicName.EFMI:
            if SSMTNode_PostProcess_MaterialBase._efmi_texture_slot_namespace() == "EFMITTL":
                from .fx_namespace import EFMITTL_SET_TEXTURES, EFMITTL_TEXTURE_SLOTS

                return EFMITTL_TEXTURE_SLOTS, EFMITTL_SET_TEXTURES
            return (
                _MATERIAL_PURE_TEXTURE_SLOTS_EFMI,
                _MATERIAL_PURE_TEXTURE_SET_TEXTURES_EFMI,
            )
        return None, None

    @staticmethod
    def _pure_texture_main_ini(mod_export_path):
        """优先使用导出器登记的主配置表。"""
        from ..common import export_section_registry

        ini_files = sorted(
            path for path in glob.glob(os.path.join(mod_export_path, "*.ini"))
            if not _MATERIAL_PURE_TEXTURE_FRAGMENT_RE.fullmatch(os.path.basename(path))
        )
        if not ini_files:
            return ""
        registered = {
            os.path.normcase(os.path.abspath(path))
            for path in export_section_registry.get_ini_paths()
        }
        candidates = [
            path for path in ini_files
            if os.path.normcase(os.path.abspath(path)) in registered
        ]
        if len(candidates) == 1:
            return candidates[0]
        if candidates:
            ini_files = candidates
        best = ""
        best_score = -1
        for ini_file in ini_files:
            try:
                with open(ini_file, "r", encoding="utf-8") as handle:
                    content = handle.read()
            except OSError:
                continue
            score = content.count("[TextureOverride_") + (
                10 if "[Constants]" in content else 0
            )
            if score > best_score:
                best = ini_file
                best_score = score
        return best or ini_files[0]

    @staticmethod
    def _pure_texture_conflict_with_export(sections, ib_hash):
        """该 IB 是否在本次导出里产出了网格段（= 物体在导出链上）。"""
        try:
            from ..common import export_section_registry

            registered = (
                list(export_section_registry.get_sections_for_draw_ib(ib_hash) or [])
                + list(export_section_registry.get_sections_for_draw_ib(ib_hash.upper()) or [])
            )
            for entry in registered:
                name = str((entry or {}).get("name") or "").strip()
                # 本节点「纯贴图模式」自己登记的段不是网格段：否则同一进程里第二次
                # 生成时会把上一次的产物当成冲突，删完旧段后不再重新生成。
                if name.startswith(_MATERIAL_PURE_TEXTURE_SECTION_PREFIX):
                    continue
                if name:
                    return True
        except Exception:
            pass
        lowered = str(ib_hash or "").lower()
        if not lowered:
            return False
        patterns = (
            re.compile(
                rf"^\[TextureOverride_IB_{re.escape(lowered)}(?:\]|_)", re.IGNORECASE
            ),
            re.compile(
                rf"^\[TextureOverride_{re.escape(lowered)}_\d+_\d+\]$",
                re.IGNORECASE,
            ),
            re.compile(
                rf"^\[TextureOverride_VB_{re.escape(lowered)}(?:\]|_)", re.IGNORECASE
            ),
        )
        for section_name in sections:
            if _is_pure_texture_section_name(section_name):
                continue
            text = str(section_name or "").strip()
            if any(pattern.match(text) for pattern in patterns):
                return True
        return False

    @staticmethod
    def _register_pure_texture_section(section_label, draw_ib, ini_file):
        """把凭空生成的纯贴图段登记进导出期段登记表。

        「条件判断」节点只按导出期段登记反查「物体 → DrawIB → 段名」；这类段不是
        ``M_IniBuilder`` 写的，不登记就永远查不到、不会被门控。登记失败只忽略：
        它只是后处理附加信息，绝不能反过来让纯贴图段生成失败。
        """
        name = str(section_label or "").strip()
        if name.startswith("[") and name.endswith("]"):
            name = name[1:-1]
        if not name:
            return
        try:
            from ..common import export_section_registry
        except Exception:
            return
        try:
            export_section_registry.register_section(
                name,
                section_type=_MATERIAL_PURE_TEXTURE_SECTION_TYPE,
                draw_ib=str(draw_ib or ""),
                ini_path=ini_file,
            )
        except Exception:
            pass

    def _build_pure_texture_lines(
        self,
        obj,
        resource_sections,
        texture_folder,
        slot_map,
        material_group_to_swapkey,
        object_to_diffuse_swapkey,
        swap_key_prefix,
        next_swap_key_num,
        used_swap_keys,
        marks,
        warnings,
    ):
        """生成一个物体的贴图绑定；返回 ``(槽位行, 哈希段列表, next_swap_key_num, 类型列表)``。

        每个贴图按**它自己的贴图标记**选写法：``MarkType`` 为 ``Hash`` 的写
        ``[TextureOverride_<贴图hash>] … this = …``（与本仓库 ``M_IniHelper`` 及
        SSMT4「Hash 风格贴图 Mod 模板」同口径）；其余（``Slot`` / ``SharedSlot`` /
        没有标记）仍按材质名前缀走槽位写法。``resource_sections`` 暂存当前物体的贴图资源段。
        """
        lines = []
        hash_blocks = []
        matched_types = []
        for texture_type, param_name in slot_map.items():
            matching_materials = self.find_matching_materials(obj, texture_type)
            if not matching_materials:
                continue
            mark = marks.get(texture_type) if marks else None
            if mark is not None and str(getattr(mark, "mark_type", "") or "").strip().lower() == "hash":
                block = self._build_hash_style_texture_section(
                    obj,
                    mark,
                    matching_materials,
                    texture_folder,
                    resource_sections,
                    warnings,
                )
                if block is not None:
                    hash_blocks.append(block)
                    matched_types.append(texture_type)
                    continue
            generated, next_swap_key_num = self.generate_material_lines(
                matching_materials,
                param_name,
                texture_type,
                obj,
                texture_folder,
                resource_sections,
                object_to_diffuse_swapkey,
                material_group_to_swapkey,
                swap_key_prefix,
                next_swap_key_num,
                used_swap_keys,
            )
            if generated:
                lines.extend(generated)
                matched_types.append(texture_type)
        return lines, hash_blocks, next_swap_key_num, matched_types

    @staticmethod
    def _pure_texture_unique_str(obj_name):
        """物体名 → 工作空间身份 ``LOD0.<hash>-<indexCount>-<firstIndex>``。

        物体名是 ``LOD0.7fbbcf0d-7116-0.脸``：点号之后的显示名不参与工作空间匹配，
        只保留 ``LOD0.<身份>``；没有 LOD 前缀时原样交给 ``WorkSpaceHelper`` 的
        LOD0 兜底。解析不出返回空串（调用方直接跳过贴图标记）。
        """
        text = str(obj_name or "").strip()
        if not text:
            return ""
        match = _PART_DRAW_RE.search(text)
        if match is None:
            return ""
        identity = "{}-{}-{}".format(
            match.group(1).lower(), match.group(2), match.group(3)
        )
        lod = _PART_LOD_PREFIX_RE.match(text)
        return (lod.group(0) + identity) if lod else identity

    def _pure_texture_marks(self, obj_name, cache):
        """该物体所属 submesh 的贴图标记：``MarkName → TextureMarkUpInfo``。

        标记是 SSMT4 导入/标记阶段写进工作空间 SubmeshJson 的，带 ``MarkType``
        （``Hash`` / ``Slot`` / ``SharedSlot``）、``MarkHash``（**贴图自身**的 hash）、
        ``MarkSlot``、``MarkFileName``。读不到就返回空字典，调用方回退到按材质名
        前缀的槽位写法 —— 标记是可选信息，不能因为工作空间缺失就整段不生成。
        """
        unique_str = self._pure_texture_unique_str(obj_name)
        if not unique_str:
            return {}
        if unique_str in cache:
            return cache[unique_str]
        marks = {}
        try:
            from ..common.submesh_metadata import SubmeshMetadataResolver
            from ..common.texture_metadata_helper import TextureMetadataResolver

            metadata = SubmeshMetadataResolver.resolve(unique_str)
            if metadata is not None:
                raw_infos = getattr(metadata, "texture_markup_info_list", []) or []
                for info in TextureMetadataResolver.normalize_texture_markup_info_list(
                    raw_infos
                ):
                    mark_name = str(getattr(info, "mark_name", "") or "").strip()
                    if mark_name and mark_name not in marks:
                        marks[mark_name] = info
        except Exception as exc:
            print(
                "[材质转资源pro] 纯贴图模式：读取贴图标记失败（"
                + unique_str
                + "），按材质名前缀处理："
                + str(exc)
            )
        cache[unique_str] = marks
        return marks

    def _build_hash_style_texture_section(
        self, obj, mark, matching_materials, texture_folder, resource_sections, warnings
    ):
        """按哈希风格生成一条 ``[TextureOverride_<贴图hash>]``；返回 ``(hash, 行列表)``。

        形状与 ``M_IniHelper.generate_hash_style_texture_ini``（也是 SSMT4「生成 Hash
        风格贴图 Mod 模板」的产物）一致::

            [Resource_Texture_<贴图hash>]
            filename = Textures/<贴图文件>

            [TextureOverride_<贴图hash>]
            ; <原贴图文件名>
            hash = <贴图hash>
            match_priority = 0
            this = Resource_Texture_<贴图hash>

        贴图自身的 hash 才是 3Dmigoto 的 ``hash``（不是 DrawIB 的 hash），所以这条段
        和物体在不在导出链上无关，只要贴图出现就会被换掉。拿不到 ``MarkHash`` 时返回
        ``None``，调用方退回槽位写法。
        """
        texture_hash = str(getattr(mark, "mark_hash", "") or "").strip().lower()
        if not texture_hash:
            warnings.append(f"{obj.name}：贴图标记没有 MarkHash，改用插槽写法")
            return None
        if len(matching_materials) > 1:
            warnings.append(
                f"{obj.name}：贴图 {texture_hash} 有 {len(matching_materials)} 个切换档，"
                "哈希风格只取第一档（要多档请把该贴图的标记改成插槽）"
            )
        binding = self.create_resource_entry(
            matching_materials[0],
            "this",
            texture_folder,
            resource_sections,
            resource_name_override=f"Resource_Texture_{texture_hash}",
        )
        if not binding:
            return None
        lines = []
        mark_filename = str(getattr(mark, "mark_filename", "") or "").strip()
        if mark_filename:
            lines.append("; " + mark_filename)
        lines.append("hash = " + texture_hash)
        lines.append("match_priority = 0")
        lines.append(binding)
        return texture_hash, lines

    @staticmethod
    def _clear_pure_texture_fragments(mod_export_path):
        """删掉上一次生成的独立片段文件；返回删除数量。"""
        if not mod_export_path or not os.path.isdir(mod_export_path):
            return 0
        try:
            names = os.listdir(mod_export_path)
        except OSError:
            return 0
        removed = 0
        for name in names:
            if not _MATERIAL_PURE_TEXTURE_FRAGMENT_RE.match(name):
                continue
            path = os.path.join(mod_export_path, name)
            try:
                with open(path, "r", encoding="utf-8-sig") as handle:
                    content = handle.read()
                if not (
                    content.startswith("; --- 纯贴图替换片段：由「材质转资源pro」节点生成")
                    or f"[{_MATERIAL_PURE_TEXTURE_SECTION_PREFIX}" in content
                ):
                    continue
                os.remove(path)
                removed += 1
            except (OSError, UnicodeError):
                continue
        return removed

    @staticmethod
    def _collect_ini_section_names(mod_export_path, main_ini):
        """收集其他配置表中的段名，排除待清理的旧版片段。"""
        names = set()
        for ini_file in glob.glob(os.path.join(mod_export_path, "*.ini")):
            if ini_file == main_ini or _MATERIAL_PURE_TEXTURE_FRAGMENT_RE.fullmatch(os.path.basename(ini_file)):
                continue
            try:
                with open(ini_file, "r", encoding="utf-8") as handle:
                    for line in handle:
                        text = line.strip()
                        if text.startswith("[") and text.endswith("]"):
                            names.add(text[1:-1].strip().lower())
            except OSError:
                continue
        return names

    @staticmethod
    def _merge_pure_texture_resources(sections, overrides, resources, used_names):
        """复用同名同内容的资源，同名异内容的资源使用独立段名。"""
        names = {section.lower(): section for section in sections}
        aliases = {}
        for label, body in resources.items():
            candidate = label
            suffix = 2
            while candidate.strip("[]").lower() in used_names:
                existing = sections.get(names.get(candidate.lower()), ())
                if [line for line in existing if line != _MATERIAL_PURE_TEXTURE_SECTION_MARKER] == body:
                    break
                candidate = f"{label[:-1]}_{suffix}]"
                suffix += 1
            if candidate.strip("[]").lower() not in used_names:
                sections[candidate] = [_MATERIAL_PURE_TEXTURE_SECTION_MARKER, *body]
                used_names.add(candidate.strip("[]").lower())
                names[candidate.lower()] = candidate
            if candidate != label:
                aliases[label.strip("[]").lower()] = candidate.strip("[]")
        if aliases:
            binding = re.compile(r"^(\s*[^;=\s]+\s*=\s*(?:ref\s+)?)([^\s;]+)(\s*)$", re.IGNORECASE)
            for body in overrides.values():
                for index, line in enumerate(body):
                    match = binding.match(line)
                    if match and match[2].lower() in aliases:
                        body[index] = match[1] + aliases[match[2].lower()] + match[3]

    def _apply_pure_texture_sections(self, mod_export_path):
        """将导出链外物体的贴图绑定和资源合并到本次导出的主 INI。"""
        ini_file = self._pure_texture_main_ini(mod_export_path)
        if not ini_file:
            return 0

        with open(ini_file, "r", encoding="utf-8") as handle:
            content = handle.read()
        preserved_driver_content, content = self.split_anim_driver_block_content(content)
        # 透明段由常规材质路径生成，回写纯贴图的开关时应保留在主配置末尾。
        content, transparency_marker, transparency_tail = content.partition(
            self.TRANSPARENCY_SECTION_MARKER
        )
        content, preserved_tail_content = self.split_auto_appended_tail_content(content)
        preserved_tail_content += transparency_marker + transparency_tail
        preamble_lines, sections = self._parse_ini_content(content)

        removed = 0
        for section_name, body in list(sections.items()):
            if _is_material_pure_texture_section(section_name) or _MATERIAL_PURE_TEXTURE_SECTION_MARKER in body:
                del sections[section_name]
                removed += 1

        def _write_main_ini():
            new_content = self._serialize_ini_content(
                preamble_lines,
                sections,
                preserved_tail_content=preserved_tail_content,
                preserved_driver_content=preserved_driver_content,
            )
            with open(ini_file, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(new_content)

        items = [
            item
            for item in (getattr(self, "target_items", []) or [])
            if getattr(item, "target_object", None) is not None
        ]
        slot_map, set_textures_line = self._pure_texture_slot_layout()
        if items and slot_map is None:
            print(
                "[材质转资源pro] 纯贴图模式：当前游戏执行逻辑不支持"
                "（只支持 ZZMI 家族 / EFMI），已跳过"
            )
            items = []

        material_group_to_swapkey = {}
        self._prepare_material_group_switch_map(material_group_to_swapkey)
        swap_key_prefix, next_swap_key_num = _parse_switch_var_base(self)
        max_ui_number = self._max_ui_switch_number()
        if max_ui_number >= next_swap_key_num:
            next_swap_key_num = max_ui_number + 1
        used_swap_keys = set()
        object_to_diffuse_swapkey = {}
        texture_folder = os.path.join(mod_export_path, "Textures")
        registrations = []
        handled_names = []
        warnings = []
        mark_cache = {}
        used_section_names = self._collect_ini_section_names(mod_export_path, ini_file)
        used_section_names.update(name.strip("[]").lower() for name in sections)

        for item in items:
            obj = item.target_object
            ib = _parse_part_draw_name(obj.name)
            if ib is None:
                warning = f"{obj.name}：解析不出 DrawIB（应形如 LOD0.7fbbcf0d-7116-0.部件名）"
                warnings.append(warning)
                continue
            ib_hash = ib[0]
            if self._pure_texture_conflict_with_export(sections, ib_hash):
                # 该物体在导出链上：网格段由常规路径处理，这里不重复生成
                continue
            # 该物体自己的贴图切换组（全局模式下也是从它身上读）
            self._merge_object_switch_groups(item, material_group_to_swapkey)
            resource_sections = OrderedDict()
            marks = self._pure_texture_marks(obj.name, mark_cache)
            lines, hash_blocks, next_swap_key_num, matched_types = (
                self._build_pure_texture_lines(
                    obj,
                    resource_sections,
                    texture_folder,
                    slot_map,
                    material_group_to_swapkey,
                    object_to_diffuse_swapkey,
                    swap_key_prefix,
                    next_swap_key_num,
                    used_swap_keys,
                    marks,
                    warnings,
                )
            )
            if not lines and not hash_blocks:
                warning = (
                    f"{obj.name}：没有可用的贴图材质"
                    "（材质名前缀需为 DiffuseMap_/NormalMap_/LightMap_/MaterialMap_）"
                )
                warnings.append(warning)
                continue
            overrides = OrderedDict()
            emitted_names = []
            slot_section_name = None
            if lines:
                unique_name = f"[{_MATERIAL_PURE_TEXTURE_SECTION_PREFIX}{ib_hash}]"
                suffix = 2
                while unique_name.strip("[]").lower() in used_section_names:
                    unique_name = (
                        f"[{_MATERIAL_PURE_TEXTURE_SECTION_PREFIX}{ib_hash}_{suffix}]"
                    )
                    suffix += 1
                body = [
                    _MATERIAL_PURE_TEXTURE_SECTION_MARKER,
                    f"; 物体: {obj.name}",
                    f"hash = {ib_hash}",
                ]
                # 安全置空（条件判断门控的前提）：本段可能被「条件判断」节点整体门控
                # （条件不满足时跳过所有 ``= ref``）。先把实际绑定的槽位置顶层
                # ``= null``（SlotFix 用 unless_null，源为 null 不覆盖槽位 ⇒ 原生贴图），
                # 避免条件关闭时槽位残留同帧别的部件赋过的 mod 贴图。条件节点把
                # ``Resource\<ns>\Xxx = null`` 归为「必须留顶层」，只门控 ``= ref``。
                slot_null_lines = []
                seen_slots = set()
                for texture_type in matched_types:
                    param_name = slot_map.get(texture_type)
                    if not param_name or param_name in seen_slots:
                        continue
                    seen_slots.add(param_name)
                    slot_null_lines.append(f"{param_name} = null")
                body.extend(slot_null_lines)
                texture_lines = list(lines)
                while texture_lines and not str(texture_lines[-1]).strip():
                    texture_lines.pop()
                body.extend(texture_lines)
                if set_textures_line:
                    body.append(set_textures_line)
                overrides[unique_name] = body
                used_section_names.add(unique_name.strip("[]").lower())
                emitted_names.append(unique_name)
                slot_section_name = unique_name
            for texture_hash, block in hash_blocks:
                hash_section = f"[TextureOverride_{texture_hash}]"
                if hash_section.strip("[]").lower() in used_section_names:
                    warnings.append(
                        f"{obj.name}：{hash_section} 已存在于导出目录（同一张贴图已被"
                        "别的段覆盖），跳过这条哈希段"
                    )
                    continue
                overrides[hash_section] = [_MATERIAL_PURE_TEXTURE_SECTION_MARKER, *block]
                used_section_names.add(hash_section.strip("[]").lower())
                emitted_names.append(hash_section)
            if not emitted_names:
                continue
            self._merge_pure_texture_resources(sections, overrides, resource_sections, used_section_names)
            sections.update(overrides)
            # 只有槽位段按 DrawIB 命中。哈希写法按贴图自身的 hash 命中。
            if slot_section_name is not None:
                registrations.append((slot_section_name, ib_hash))
            handled_names.append(obj.name)
            print(
                f"[材质转资源pro] 纯贴图模式：{os.path.basename(ini_file)}"
                f"（{obj.name}，段 {', '.join(emitted_names)}，"
                f"贴图类型 {', '.join(matched_types)}）"
            )

        if handled_names and used_swap_keys:
            self.define_swapkeys_in_sections(sections, used_swap_keys)
            chosen = OrderedDict()
            for spec in self._iter_pure_texture_switch_specs():
                if not spec["enabled"] or not spec["key"]:
                    continue
                if spec["variable"] not in used_swap_keys:
                    continue
                if f"[KeySwap_Diffuse_{spec['variable'].lstrip('$')}]" in sections:
                    continue
                chosen.setdefault(spec["variable"], spec)
            for spec in chosen.values():
                self._write_keyswap_section(sections, spec)

        if handled_names or removed:
            _write_main_ini()
            for section_label, draw_ib in registrations:
                self._register_pure_texture_section(section_label, draw_ib, ini_file)

        removed_fragments = self._clear_pure_texture_fragments(mod_export_path)
        if not handled_names and not removed_fragments and not warnings:
            return 0

        summary = f"纯贴图模式：合并 {len(handled_names)} 个物体的贴图段到 {os.path.basename(ini_file)}"
        if removed:
            summary += f"；清掉主 ini 里上一次的 {removed} 段"
        if removed_fragments:
            summary += f"；清掉上一次的 {removed_fragments} 个片段"
        if warnings:
            summary += f"；{len(warnings)} 个跳过/告警"
        print(f"[材质转资源pro] {summary}")
        for warning in warnings:
            print(f"[材质转资源pro]     - {warning}")
        return len(handled_names)

    def execute_postprocess(self, mod_export_path, exporter=None):
        if not bool(getattr(self, "use_global_assign", False)) and not self._target_object_set():
            print("[材质转资源pro] 未指定任何目标部件，跳过")
            return
        result = super().execute_postprocess(mod_export_path, exporter=exporter)
        # 目标部件里不在导出链的那些：按纯贴图替换模式补段（只贴图、无网格修改）
        try:
            self._apply_pure_texture_sections(mod_export_path)
        except Exception as exc:
            print(f"[材质转资源pro] 纯贴图模式生成失败: {exc}")
        if bool(getattr(self, "clear_non_target_textures", False)) and not bool(
            getattr(self, "use_global_assign", False)
        ):
            self._clear_non_target_textures(mod_export_path)
        return result


LEGACY_MATERIAL_NODE_ID = 'SSMTNode_PostProcess_Material'


def _migrate_legacy_material_nodes():
    """把旧版「材质转资源」节点原位迁移为「材质转资源pro」（幂等）。

    旧类仅保留为注册壳（见 node_postprocess_material），目的是让旧蓝图文件
    能够正常加载、避免未知节点类型被 Blender 静默丢弃；迁移在此之后执行：
    复制全部共享属性、切换为全局指定模式（等价原版全场景行为），并重连
    同名 socket 的连线。迁移完成的壳节点随即删除。
    """
    migrated = 0
    for tree in bpy.data.node_groups:
        if getattr(tree, 'bl_idname', '') != 'SSMTBlueprintTreeType':
            continue
        for node in list(tree.nodes):
            if getattr(node, 'bl_idname', '') != LEGACY_MATERIAL_NODE_ID:
                continue
            try:
                _migrate_legacy_material_node(tree, node)
                migrated += 1
            except Exception as exc:
                print(f"[TheHerta4] 材质转资源节点迁移失败 {node.name}: {exc}")
    if migrated:
        print(f"[TheHerta4] 材质转资源节点迁移完成：{migrated} 个节点已转换为「材质转资源pro」。")
    return migrated


def _migrate_legacy_material_node(tree, node):
    new_node = tree.nodes.new(NODE_IDNAME)
    new_node.location = node.location
    if node.label:
        new_node.label = node.label
    # 原版按场景全部物体处理，等价于 pro 的「使用全局指定」模式。
    new_node.use_global_assign = True
    # 复制共享属性（属性均声明在未注册的 SSMTNode_PostProcess_MaterialBase）。
    for attr in ('material_to_resource_override', 'debug_disable_fx_ttl',
                 'material_switch_var', 'temp_prefix_input',
                 'show_detect_panel', 'detect_all_ok'):
        try:
            setattr(new_node, attr, getattr(node, attr))
        except Exception:
            pass
    for item in node.material_detect_prefixes:
        target = new_node.material_detect_prefixes.add()
        target.prefix = item.prefix
    for item in node.detected_materials:
        target = new_node.detected_materials.add()
        target.object_name = item.object_name
        target.missing_prefix = item.missing_prefix
    # 重连输入/输出 socket（两者的 socket 布局一致：PostProcess Input/Output）。
    for index, output in enumerate(node.outputs):
        for link in list(output.links):
            tree.links.new(new_node.outputs[index], link.to_socket)
    for index, socket_input in enumerate(node.inputs):
        for link in list(socket_input.links):
            tree.links.new(link.from_socket, new_node.inputs[index])
    tree.nodes.remove(node)


def _migrate_legacy_material_nodes_handler(*args):
    # Blender 调用 load_post 处理器时会传入参数（本机 5.2 实测为 2 个），
    # 而 register() 里也手动调用它（0 个参数）。所以必须收 *args，
    # 否则 handler 一触发就 TypeError——而且这个错误发生在进入函数体之前，下面的
    # try/except 兜不住，会在控制台刷 "Error in bpy.app.handlers.load_post[N]"。
    try:
        _migrate_legacy_material_nodes()
    except Exception as exc:
        print(f"[TheHerta4] 材质转资源节点迁移失败: {exc}")


def _run_initial_migration():
    _migrate_legacy_material_nodes_handler()
    return None  # 返回 None => 定时器只执行一次


def _schedule_initial_migration():
    """覆盖「addon 启用时文件已经打开」的场景。

    插件注册发生在 bpy.data 就绪之前，此时它是 _RestrictData，任何集合访问都会抛
    AttributeError（旧代码因此每次都打印迁移失败）。所以推迟到主循环第一帧再跑；
    headless 下没有事件循环，但 bpy.data 此时已就绪，直接同步执行。
    """
    if hasattr(bpy.data, "materials"):
        _run_initial_migration()
        return
    try:
        bpy.app.timers.register(_run_initial_migration, first_interval=0.0)
    except Exception:
        pass


classes = (
    SSMT_CustomMaterialAssignSwitchGroup,
    SSMT_CustomMaterialAssignTargetItem,
    SSMT_OT_CustomMaterialDetectAddPrefix,
    SSMT_OT_CustomMaterialDetectRemovePrefix,
    SSMT_OT_CustomMaterialDetectAddCustomPrefix,
    SSMT_OT_CustomMaterialDetect,
    SSMT_OT_CustomMaterialDetectClear,
    SSMT_OT_CustomMaterialAssignAddTarget,
    SSMT_OT_CustomMaterialAssignClearTargets,
    SSMT_OT_CustomMaterialAssignAddSelected,
    SSMT_OT_CustomMaterialAssignScanObjects,
    SSMT_OT_CustomMaterialAssignRemoveTarget,
    SSMT_OT_CustomMaterialScanSwitches,
    SSMT_OT_CustomMaterialClearSwitches,
    SSMT_OT_CustomMaterialPreviewSwitch,
    SSMT_OT_CustomMaterialPreviewRestoreAll,
    SSMTNode_PostProcess_CustomMaterialAssign,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    if _migrate_legacy_material_nodes_handler not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_migrate_legacy_material_nodes_handler)
    # 立即迁移一次：覆盖「addon 启用时文件已打开」的场景。
    _schedule_initial_migration()


def unregister():
    if _migrate_legacy_material_nodes_handler in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_migrate_legacy_material_nodes_handler)
    try:
        bpy.app.timers.unregister(_run_initial_migration)
    except Exception:
        pass
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

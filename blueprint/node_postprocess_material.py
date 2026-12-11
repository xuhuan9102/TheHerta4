import bpy
from contextvars import ContextVar
from functools import wraps

_material_lookup_cache = ContextVar('herta_material_lookup_cache', default=None)

def _material_lookup_scope(method):
    @wraps(method)
    def scoped(self, *args, **kwargs):
        token = _material_lookup_cache.set({})
        try:
            return method(self, *args, **kwargs)
        finally:
            _material_lookup_cache.reset(token)
    return scoped
import os
import glob
import hashlib
import re
from collections import OrderedDict

from ..common.global_config import GlobalConfig
from ..common.logic_name import LogicName
try:  # 纯文件装载的测试宿主 / 裁剪环境可能没有 common 包：退化为旧「立即复制」路径
    from ..common.texture_export_plan import TextureExportPlan
except ImportError:  # pragma: no cover
    TextureExportPlan = None
from ..toolkit.tt_dds_conversion import convert_texture_to_dds_cached, is_dds_file
from . import fx_namespace
from .node_postprocess_base import SSMTNode_PostProcess_Base

_name_mapping_cache = {}
_reverse_name_mapping_cache = {}
# 本次材质节点生成的 RabbitFX 位置，供后续 RabbitFX 节点读取。
_rabbitfx_outputs = {}
# 资源缓存按“材质内容签名”去重，避免同一套贴图被重复复制/重复生成 Resource。
_material_resource_cache = {}
_DHASH_SNAPSHOT_LINE = "run = SnapshotInitialTextures"
_DHASH_RESTORE_LINE = "run = RestoreInitialTextures"
_LEGACY_DHASH_SECTIONS = {
    "[snapshotinitialtextures]": "run = snapshotoriginaltextures",
    "[restoreinitialtextures]": "run = restoreoriginaltextures",
}

_DHASH_FILTER_BINDING_RE = re.compile(
    r"^(ps-t\[(Filter_[^\]]+)\])\s*=\s*(\S.*)$", re.IGNORECASE
)
_FIXED_PS_BINDING_RE = re.compile(r"^(ps-t\d+)\s*=", re.IGNORECASE)
_EFMI_COMPONENT_DRAW_SECTION_RE = re.compile(
    r"^\[(?:CommandList_Draw_|TextureOverride_)(?:LOD\d+[._])?"
    r"[0-9a-f]{8}[-_]\d+[-_]\d+\]$",
    re.IGNORECASE,
)
_EFMI_DEFAULT_TEXTURE_REF_RE = re.compile(r"^ref\s+Resource-", re.IGNORECASE)
_DHASH_OBJECT_NUMBER_RE = re.compile(r"^\d{3,}(?:_|$)")
_EXPORT_MESH_SUFFIX_RE = re.compile(
    r"_(?:vgtest(?:_unassigned)?_copy|copy(?:_temp)?|temp|chain\d+|dup\d+|bpe\d*)$",
    re.IGNORECASE,
)
# 旧版把 TTL 写成段尾一整组，靠这两个标记在重导出时整组摘掉。现在是就地替换，
# 标记只剩兼容用途：老工程文件里残留的组仍由 _strip_ttl_groups 摘走。
_TTL_GROUP_MARKER = "; [SSMT-TTL] {}"
_TTL_GROUP_END = "; [/SSMT-TTL]"
# ── 材质切换块的归属标记 ─────────────────────────────────────────────
# 本节点写出的每一个 ``if <切换变量> == N … endif`` 块都用自己的成对标记包起来：
# ``; @@MATSWITCH:<ns>:<var>:begin`` / ``; @@MATSWITCH:<ns>:<var>:end``。
# 重导出时只认成对标记（深度配对），不再按「变量名 + 编号 ≥ 起始号」猜归属——
# 那条启发式会把作者手写、或别的节点写的同号段块当成旧产物删掉。
_MATSWITCH_MARKER_RE = re.compile(
    r"^;\s*@@MATSWITCH:(?P<ns>[0-9A-Za-z_]+):(?P<var>[^:\s]+):(?P<kind>begin|end)$"
)
#: 透明段重建的接收段名前缀：只有落进这些段的不配平才算「透明段搬移」。
_TRANSPARENCY_SECTION_PREFIX = "customshadertransparencycloth"


def _is_transparency_section(section_name):
    """段名是不是透明段重建的接收端（``[CustomShaderTransparencyCloth…]``）。"""
    text = str(section_name or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return text.strip().casefold().startswith(_TRANSPARENCY_SECTION_PREFIX)


def _matswitch_marker_line(kind, namespace, variable):
    return f"; @@MATSWITCH:{namespace}:{variable}:{kind}"


def _matswitch_marker_identity(node):
    """节点实例的稳定命名空间：蓝图树名 + 节点名（同一节点重复导出必须不变）。

    不用内存地址/随机数：那两个每次导出都会变，标记就永远配不上上次写下的块。
    """
    tree_name = str(getattr(getattr(node, "id_data", None), "name", "") or "")
    node_name = str(getattr(node, "name", "") or "")
    raw = f"{tree_name}/{node_name}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    slug = re.sub(r"[^0-9A-Za-z_]", "_", raw).strip("_")[:32]
    return f"{slug}_{digest}" if slug else digest


class MaterialSwitchMarkerError(ValueError):
    """材质切换块的归属标记不配平 / 配对错位。点名文件、段名、变量后抛给导出器。"""

    def __init__(self, reason, ini_path="", section_name="", variable=""):
        self.reason = str(reason)
        self.ini_path = str(ini_path or "")
        self.section_name = str(section_name or "")
        self.variable = str(variable or "")
        super().__init__(
            f"材质切换块标记错误：{self.reason}｜文件={self.ini_path or '<未提供>'}"
            f"｜段={self.section_name or '<未提供>'}｜变量={self.variable or '<未提供>'}"
        )


def _register_matswitch_namespaces(seen, warned, namespaces, node_name, instance_key,
                                   report=None, round_instances=None):
    """登记本节点本轮要用的 ``<ns>``；同一 ns 已被**别的实例**用过就告警（不阻断）。

    ``seen``: ``{ns: {实例键: 节点名}}``，调用方按「导出会话」持有。
    ``warned``: ``{ns: {已告警过的实例键}}``，**只在本次导出内有效**（每轮清空）。
    ``instance_key``: 运行期实例标识（``id(node)``），**仅用于告警去重，永不写入 ini**。
    ``round_instances``: 本次导出已登记过的实例键集合；同一实例再次出现 = 新一轮导出，
    此时先清空 ``seen`` / ``warned``，保证上一轮的条目不会让本轮误报。

    检测范围限定在「同一导出会话内见到的材质节点」，不扫全树其它节点类型。
    """
    def emit(message):
        print(message)
        if callable(report):
            try:
                report({"WARNING"}, message)
            except Exception:
                pass

    def label_of(names):
        counts = OrderedDict()
        for name in names:
            counts[name] = counts.get(name, 0) + 1
        return " / ".join(
            name if count == 1 else f"{name} ×{count}" for name, count in counts.items()
        )

    if round_instances is not None:
        if instance_key in round_instances:
            # 同一实例又进来 = 上一次导出已结束，开新一轮：清掉上轮登记与告警记录。
            seen.clear()
            warned.clear()
            round_instances.clear()
        round_instances.add(instance_key)

    name = str(node_name)
    for namespace in sorted(namespaces):
        owners = seen.setdefault(namespace, {})
        reported = warned.setdefault(namespace, set())
        if owners and instance_key not in reported:
            reported.add(instance_key)
            emit(
                f"[MaterialToResource][WARN] 同名节点共用命名空间：{namespace}"
                f"（节点 {label_of(list(owners.values()) + [name])}），"
                f"导出会互相覆盖块"
            )
        owners[instance_key] = name


# 旧版注释掉的原绘制行：块里没有别的绘制行时，这一行的数字就是唯一来源。
_TTL_DRAW_TAKEN_PREFIX = "; [SSMT TTL 已接管] "
_TTL_DRAW_TAKEN_RE = re.compile(r"^;\s*\[SSMT TTL 已接管\]", re.IGNORECASE)
# 就地替换后块里出现的调用行：见到它就知道这个块已经换过，重导出别再来一遍。
_TTL_CALL_LINE = "run = CommandList{}TTL{}Draw".format(chr(92), chr(92))
_DRAG_TEAR_BEGIN = "; --- SSMT TEAR BEGIN ---"
_DRAG_TEAR_END = "; --- SSMT TEAR END ---"
_DRAG_TEAR_GUARD_RE = re.compile(r"if \$ssmtdragtear_ready_(\w+) == 1")
_DRAG_TEAR_MASK_RE = re.compile(r"ps-t116 = ref ResourceDragTearMask_(\w+)")
_DRAG_TEAR_TTL_SECTION_RE = re.compile(r"^[ \t]*(\[CommandListDragTearTTL(?:Bind|Restore)_\w+\])[ \t\r]*$", re.MULTILINE)
# TTL 合成亮度默认值（TTLib 的 $\TTL\V，即 HSV 的 Value）。
# 必须写在 if 条件块之外：TTLib 的 CommandListFrameReset 每帧把 $V 重置为 1.0，
# 只有绘制前重新赋值才生效；不需要提亮的段落手动删掉这一行即可。
_TTL_DEFAULT_BRIGHTNESS = "1.5"
# ── TTL 手动层级与层权重 ────────────────────────────────────────────
# 显式层号/权重通过物体名后缀指定，互不依赖、顺序无关（Body_TTL层1_TTL权重0.6 也合法）。
# 层号是绝对序号，合法范围 0..4（5 层）；没有后缀时不输出层号，由 TTLib 按深度处理。
# 层号非法/越界一律抛 ValueError（不夹到上限、不回退第 0 层，导出失败）；
# 权重非法/越界只告警并回退 1.0。
_TTL_LAYER_MAX_INDEX = 4
_TTL_LAYER_COUNT = _TTL_LAYER_MAX_INDEX + 1
_TTL_LAYER_SUFFIX_RE = re.compile(r'_TTL层([^\s_]*)', re.IGNORECASE)
_TTL_WEIGHT_SUFFIX_RE = re.compile(r'_TTL权重([^\s_]*)', re.IGNORECASE)
# ZZMI/TTLib 的遮罩方向：CaptureMask.hlsl 先按 invert 做 `1 - mask`，再用
# `coverage = 1 - mask` 算覆盖率；TTLMap 的 A 通道是不透明度（白 = 不透明），
# 所以必须写 1 才能抵消库里的那次取反。EFMITTL 的公式是直接乘通道值，方向
# 相反，用 _EFMITTL_MASK_INVERT（0），两套命名空间不能共用这个值。
# 例外：drag_tear 的撕裂遮罩会临时写 `$\TTL\mask_invert = 0` 再恢复
# （blueprint/drag_tear.py:294，配套 shader 先做了预反相），那是独立语义，
# 不要按这个常量去“统一”它。
_TTL_MASK_INVERT = 1
_TTL_MASK_INVERT_LINE = "$\\TTL\\mask_invert = {}".format(_TTL_MASK_INVERT)
# ── EFMI 半透明（EFMITTL）──────────────────────────────────────────────
# 末地 EFMI 没有 ZZMI/TTLib 那种「把这一笔改写成第二遍绘制」的 TTL；它的半透明由
# 一个共享库接管**这一次**绘制：调用方只交出场参数（索引数 / 起始索引，可选 alpha
# 与遮罩贴图），然后 run 库的命令列表，库按绘制通道（阴影 / 前向 / G-Buffer / 深度
# 预通道 / 描边）自己决定画、捕获还是跳过。
# 库自带启动声明：库文件是 Mods/EFMITTL/translucency.ini，命名空间 EFMITTL，
# 命令列表 CommandList\EFMITTL\Draw，公开的变量与资源别名就是下面这几条。
# 库在 Draw 结尾会把 alpha / mask_channel / mask_invert / Mask / count / first 全部
# 复位，所以本仓只负责调用前赋值，不写复位行。
_EFMITTL_KEY = "EFMITTL"
_EFMITTL_LIBRARY_FILE = os.path.join(_EFMITTL_KEY, "translucency.ini")
_EFMITTL_MASK_PARAM = "Resource\\EFMITTL\\Mask"
_EFMITTL_DRAW_LINE = "run = CommandList\\EFMITTL\\Draw"
# ── EFMI 发光（EFMITTL 0.57 原生接口）────────────────────────────────
_GLOW_BRIGHTNESS_RE = re.compile(r"^GlowMap_(\d+(?:\.\d+)?)_", re.IGNORECASE)
_EFMITTL_GLOW_PARAM = "Resource\\EFMITTL\\GlowMap"
_EFMITTL_GLOW_BRIGHTNESS = "$\\EFMITTL\\brightness"
_EFMITTL_GLOW_BEGIN = "; === EFMITTL Glow ==="
_EFMITTL_GLOW_END = "; === End EFMITTL Glow ==="
_EFMITTL_GLOW_PARAMS = (
    ("H", "0"),
    ("S", "0"),
    ("V", "0"),
    ("Interpolate", "1"),
    ("glow_mode", "0"),
)
_EFMITTL_SLOT_ROLES = {
    alias.casefold(): role for role, alias in fx_namespace.EFMITTL_TEXTURE_SLOTS.items()
}
# 遮罩默认读透明通道（3 = A）：库自己的默认是 0（R），我们不跟它，每次显式写 3。
# 提取工具的透明通道贴图四个通道同值，所以 3 读到的就是那张遮罩本身。
#
# 遮罩方向由两个库各自的取样公式决定，不能共用同一个值：
# * EFMITTL（shaders/opacity.hlsli:41,49）invert=0 时直接返回通道值，
#   `alpha *= saturate(mask)`；TTLMap 的 A 通道存的是不透明度（白 = 不透明），
#   所以 EFMI 必须写 0。写 1 会走 `1 - v`，把整块透明度反相。
# * TTLib（Shaders/CaptureMask.hlsl:18,32）先按 invert 做 `1 - mask`，再用
#   `coverage = (1 - mask)` 算覆盖率；同一张 A = 不透明度的 TTLMap 要抵消这次
#   取反，ZZMI 侧必须写 1（见 _TTL_MASK_INVERT）。
_EFMITTL_MASK_CHANNEL_LINE = "$\\EFMITTL\\mask_channel = 3"
_EFMITTL_MASK_INVERT = 0
_EFMITTL_MASK_INVERT_LINE = "$\\EFMITTL\\mask_invert = {}".format(_EFMITTL_MASK_INVERT)
_EFMITTL_DRAW_RE = re.compile(
    r'^(?P<indent>\s*)drawindexed(?:instanced)?\s*=\s*(?P<args>[^;]+?)\s*$',
    re.IGNORECASE,
)
# 库用 ``drawindexed = $count, $first, 0`` 出图：只画一个实例。EFMI 把实例绘制拆成
# 「每次一个实例」的回调（$draw_call_instance_id），所以 mod 里的实例数就是这两者之一。
_EFMITTL_SINGLE_INSTANCE_TOKENS = {"1", "instance_count"}
# 拖拽物体显隐 flag 行（注入在绘制分支内；TTL 块重建必须原样保留，否则隐藏判定失效）
_DRAG_OBJVIS_LINE_RE = re.compile(r'^\s*\$ssmtdrag_objvis_[\w]*\s*=\s*1\s*$')

# 各 FX 命名空间的资源前缀（小写，用于识别 ini 里已有的发光/裁切绑定）。
# 识别一律按「所有已知命名空间」做，而不是只看当前逻辑：作者可能在自己的配置表里
# 手写另一套命名空间的绑定，材质转资源应该照样把它指向新复制出来的贴图资源。
_FX_RESOURCE_PREFIXES = tuple(
    profile.resource_prefix for profile in fx_namespace.ALL_PROFILES
)
_FX_PROFILE_BY_PREFIX = {
    profile.resource_prefix.lower(): profile for profile in fx_namespace.ALL_PROFILES
}
# 绘制后复位块的引用行 / 亮度参数行（跨命名空间识别，避免透明度段重建时把复位行
# 当成用户内容搬走）。
_FX_RESET_REF_LINES = tuple(
    f"{profile.glow_ref} = ref null" for profile in fx_namespace.ALL_PROFILES
) + tuple(
    f"{profile.fxmap_ref} = ref null" for profile in fx_namespace.ALL_PROFILES
) + tuple(
    # TTLMap 只有声明了它的命名空间才有（HI3FX）；空字符串要跳过，否则会多出一条
    # 谁也匹配不上的 " = ref null"。
    f"{profile.ttlmap_ref} = ref null"
    for profile in fx_namespace.ALL_PROFILES
    if profile.ttlmap_ref
)
_FX_RESET_PARAM_LINES = tuple(
    f"{profile.param('brightness')} = 0" for profile in fx_namespace.ALL_PROFILES
)
_FX_RUN_LINES = tuple(profile.run_line for profile in fx_namespace.ALL_PROFILES)

#: 历史顺延候选按键（保留供外部兼容引用）。
KEYSWAP_FALLBACK_KEYS = ("M", "B", "V", "K", "L", "J", "H", "G", "T", "Y")


def used_keyswap_keys(sections, skip_section=""):
    """配置表里已被其它 KeySwap 段占用的按键（小写，不含 ``skip_section`` 自己）。"""
    used = set()
    for name, lines in (sections or {}).items():
        if skip_section and str(name) == str(skip_section):
            continue
        if not str(name).startswith("[KeySwap"):
            continue
        for line in lines or ():
            match = re.match(r"^\s*key\s*=\s*(.+?)\s*$", str(line), re.IGNORECASE)
            if match:
                used.add(match.group(1).strip().casefold())
                break
    return used


def resolve_keyswap_key(sections, section_name, requested_key, log_prefix=""):
    """解析 KeySwap 的快捷键。

    支持多个不同切换组共用同一个快捷键（例如同一个按键同时联动控制衣服、身体等多个不同部件的贴图切换）。
    保持用户在节点中配置的原始快捷键，不再自动强制顺延改写。
    """
    key = str(requested_key or "").strip()
    if not key:
        return key
    used = used_keyswap_keys(sections, skip_section=section_name)
    if key.casefold() in used:
        print(
            f"[{log_prefix or 'KeySwap'}] 多个切换组共用快捷键：{section_name} 与同表其它切换组共用 key={key}（支持单按键联动切换）"
        )
    return key


def _fx_profile_for_param(param_name):
    """参数名属于哪个 FX 命名空间；不属于任何一套时返回 None。"""
    lowered = str(param_name or "").lower()
    for prefix, profile in _FX_PROFILE_BY_PREFIX.items():
        if lowered.startswith(prefix):
            return profile
    return None


def _starts_with_fx_resource_prefix(param_name):
    return _fx_profile_for_param(param_name) is not None


def _load_gimi_orfix_adapter():
    """加载原神 ORFix 适配模块；模块缺失时返回 None，不影响其它游戏导出。"""
    try:
        from . import gimi_orfix_adapter
    except ImportError:
        return None
    return gimi_orfix_adapter


def clear_name_mapping_cache():
    global _name_mapping_cache, _reverse_name_mapping_cache, _material_resource_cache
    _name_mapping_cache.clear()
    _reverse_name_mapping_cache.clear()
    _material_resource_cache.clear()


class MaterialPrefixItem(bpy.types.PropertyGroup):
    prefix: bpy.props.StringProperty(
        name="前缀",
        description="材质名称前缀，用于筛选检测的材质",
        default=""
    )


class DetectedMaterialItem(bpy.types.PropertyGroup):
    object_name: bpy.props.StringProperty(name="物体名称", default="")
    missing_prefix: bpy.props.StringProperty(name="缺失前缀", default="")


MATERIAL_DETECT_PRESETS = [
    "DiffuseMap",
    "NormalMap",
    "LightMap",
    "MaterialMap",
    "RampMap",
    "HighLightMap",
    "WengineFX",
    "WengineFx",
    "ZglowMap",
]


class SSMT_OT_MaterialDetectAddPrefix(bpy.types.Operator):
    bl_idname = "ssmt.material_detect_add_prefix"
    bl_label = "添加前缀"
    bl_description = "按预设顺序添加下一个材质检测前缀"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
        if not tree:
            return {'CANCELLED'}
        node = tree.nodes.get(self.node_name)
        if not node or node.bl_idname != 'SSMTNode_PostProcess_Material':
            return {'CANCELLED'}

        existing = {item.prefix for item in node.material_detect_prefixes}
        for preset in MATERIAL_DETECT_PRESETS:
            if preset not in existing:
                new_item = node.material_detect_prefixes.add()
                new_item.prefix = preset
                return {'FINISHED'}

        self.report({'WARNING'}, "所有预设前缀已添加")
        return {'CANCELLED'}


class SSMT_OT_MaterialDetectRemovePrefix(bpy.types.Operator):
    bl_idname = "ssmt.material_detect_remove_prefix"
    bl_label = "移除前缀"
    bl_description = "移除指定索引的材质检测前缀"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()
    item_index: bpy.props.IntProperty()

    def execute(self, context):
        tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
        if not tree:
            return {'CANCELLED'}
        node = tree.nodes.get(self.node_name)
        if node and node.bl_idname == 'SSMTNode_PostProcess_Material':
            if 0 <= self.item_index < len(node.material_detect_prefixes):
                node.material_detect_prefixes.remove(self.item_index)
        return {'FINISHED'}


class SSMT_OT_MaterialDetectAddCustomPrefix(bpy.types.Operator):
    bl_idname = "ssmt.material_detect_add_custom_prefix"
    bl_label = "添加自定义前缀"
    bl_description = "添加手动输入的材质检测前缀"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
        if not tree:
            return {'CANCELLED'}
        node = tree.nodes.get(self.node_name)
        if not node or node.bl_idname != 'SSMTNode_PostProcess_Material':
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


class SSMT_OT_MaterialDetect(bpy.types.Operator):
    bl_idname = "ssmt.material_detect"
    bl_label = "Material Detect"
    bl_description = "Detect missing prefixed materials from connected objects, including nested blueprints"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    @staticmethod
    def _is_result_output_node(node) -> bool:
        return getattr(node, "bl_idname", "") in {
            "SSMTNode_Result_Output",
            "SSMTNode_Result_Output_NTMIModImp", "SSMTNode_VeloExportBridge",
        }

    def _find_result_output(self, node, visited=None):
        if visited is None:
            visited = set()
        tree_name = node.id_data.name if hasattr(node, 'id_data') and node.id_data else ""
        node_key = f"{tree_name}::{node.name}"
        if node_key in visited:
            return None
        visited.add(node_key)

        if self._is_result_output_node(node):
            return node

        for input_socket in node.inputs:
            if input_socket.bl_idname == 'SSMTSocketPostProcess' and input_socket.is_linked:
                for link in input_socket.links:
                    result = self._find_result_output(link.from_node, visited)
                    if result:
                        return result
        return None

    def _collect_object_info_nodes(self, node, visited=None, visited_trees=None):
        if visited is None:
            visited = set()
        if visited_trees is None:
            visited_trees = set()

        tree_name = node.id_data.name if hasattr(node, 'id_data') and node.id_data else ""
        node_key = f"{tree_name}::{node.name}"
        if node_key in visited:
            return []
        visited.add(node_key)

        detect_nodes = []
        if node.bl_idname in {'SSMTNode_Object_Info', 'SSMTNode_Object_Info_Pro', 'SSMTNode_MultiFile_Export'}:
            detect_nodes.append(node)

        if node.bl_idname == 'SSMTNode_Blueprint_Nest':
            nested_tree_name = str(getattr(node, 'blueprint_name', '') or '').strip()
            if nested_tree_name and nested_tree_name != 'NONE' and nested_tree_name not in visited_trees:
                nested_tree = bpy.data.node_groups.get(nested_tree_name)
                if nested_tree and getattr(nested_tree, 'bl_idname', '') == 'SSMTBlueprintTreeType':
                    visited_trees.add(nested_tree_name)
                    for nested_node in nested_tree.nodes:
                        if self._is_result_output_node(nested_node):
                            detect_nodes.extend(
                                self._collect_object_info_nodes(
                                    nested_node,
                                    visited=visited,
                                    visited_trees=visited_trees,
                                )
                            )

        for input_socket in node.inputs:
            if input_socket.is_linked:
                for link in input_socket.links:
                    detect_nodes.extend(
                        self._collect_object_info_nodes(
                            link.from_node,
                            visited=visited,
                            visited_trees=visited_trees,
                        )
                    )
        return detect_nodes

    def _iter_detect_object_names(self, detect_nodes):
        for detect_node in detect_nodes:
            node_type = getattr(detect_node, 'bl_idname', '')
            if node_type == 'SSMTNode_Object_Info':
                obj_name = getattr(detect_node, 'object_name', '')
                if obj_name:
                    yield obj_name
            elif node_type == 'SSMTNode_Object_Info_Pro':
                for item in getattr(detect_node, 'object_list', []):
                    obj_name = getattr(item, 'object_name', '')
                    if obj_name:
                        yield obj_name
            elif node_type == 'SSMTNode_MultiFile_Export':
                for item in getattr(detect_node, 'object_list', []):
                    obj_name = getattr(item, 'object_name', '')
                    if obj_name:
                        yield obj_name

    def execute(self, context):
        tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
        if not tree:
            self.report({'WARNING'}, 'No active blueprint tree')
            return {'CANCELLED'}

        node = tree.nodes.get(self.node_name)
        if not node or node.bl_idname != 'SSMTNode_PostProcess_Material':
            return {'CANCELLED'}

        prefixes = [item.prefix.strip() for item in node.material_detect_prefixes if item.prefix.strip()]
        if not prefixes:
            self.report({'WARNING'}, 'Add at least one material prefix first')
            return {'CANCELLED'}

        result_output = self._find_result_output(node)
        if not result_output:
            self.report({'WARNING'}, 'No connected Result_Output node found')
            return {'CANCELLED'}

        detect_nodes = self._collect_object_info_nodes(result_output)
        if not detect_nodes:
            self.report({'WARNING'}, 'No connected object nodes found')
            return {'CANCELLED'}

        node.detected_materials.clear()

        unique_object_names = []
        seen_object_names = set()
        for obj_name in self._iter_detect_object_names(detect_nodes):
            if obj_name in seen_object_names:
                continue
            seen_object_names.add(obj_name)
            unique_object_names.append(obj_name)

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


class SSMT_OT_MaterialDetectClear(bpy.types.Operator):
    bl_idname = "ssmt.material_detect_clear"
    bl_label = "清除结果"
    bl_description = "清除检测结果"
    bl_options = {'INTERNAL'}

    node_name: bpy.props.StringProperty()

    def execute(self, context):
        tree = getattr(context.space_data, "edit_tree", None) or getattr(context.space_data, "node_tree", None)
        if not tree:
            return {'CANCELLED'}
        node = tree.nodes.get(self.node_name)
        if node and node.bl_idname == 'SSMTNode_PostProcess_Material':
            node.detected_materials.clear()
            node.detect_all_ok = False
        return {'FINISHED'}


class SSMTNode_PostProcess_MaterialBase(SSMTNode_PostProcess_Base):
    """材质转资源节点的共享实现基类（未注册的纯 Python 基类）。

    注意：Blender 不允许注册「继承自已注册自定义节点」的子类——注册子类会
    破坏父节点类型（复现：注册 SSMTNode_PostProcess_CustomMaterialAssign 后，
    SSMTNode_PostProcess_Material 无法再创建，并报 unable to get Python class
    for RNA struct 警告）。因此具体节点类都继承本基类、各自独立注册。
    本基类由「材质转资源pro」（完整功能）与「材质转资源」弃用壳（旧文件兼容）
    共用；原版功能已由 pro 完全覆盖（逐方法对比见 docs/PR7审查修复记录.md）。
    """
    TRANSPARENCY_SECTION_MARKER = ";MARK:CustomShaderTransparency----------------------------------------------------------"

    #: 同名节点共用 <ns> 的检测容器：导出会话键 → {"seen": {ns: [节点名]}, "warned": {ns}}。
    #: 类级（跨节点实例共享）；键里带树名 + 导出目录，跨导出互不串味。
    _matswitch_export_sessions = {}

    @staticmethod
    def _parse_ini_content(content):
        preamble_lines = []
        sections = OrderedDict()
        current_section = None
        for line in str(content or "").splitlines():
            stripped = line.strip()
            if stripped.startswith('[') and stripped.endswith(']'):
                current_section = stripped
                sections.setdefault(current_section, [])
            elif current_section is None:
                preamble_lines.append(line)
            elif stripped:
                sections[current_section].append(line)
        return preamble_lines, sections

    @classmethod
    def _serialize_ini_content(
        cls,
        preamble_lines,
        sections,
        transparency_sections=None,
        preserved_tail_content="",
        preserved_driver_content="",
    ):
        new_content = []
        if preserved_driver_content:
            new_content.append(preserved_driver_content.rstrip())
            new_content.append('')
        new_content.extend(preamble_lines or [])
        if new_content and sections and new_content[-1].strip():
            new_content.append('')

        for section_name, lines in sections.items():
            new_content.append(section_name)
            new_content.extend(lines)
            new_content.append('')

        if transparency_sections:
            new_content.append(f'\n{cls.TRANSPARENCY_SECTION_MARKER}')
            for shader_name, lines in transparency_sections.items():
                new_content.append(f"[{shader_name}]")
                new_content.extend(lines)
                new_content.append('')

        if preserved_tail_content:
            new_content.append('')
            new_content.append(preserved_tail_content)

        return "\n".join(new_content)

    # ── 落盘前自校验（R3）───────────────────────────────────────────────
    @staticmethod
    def _scan_ini_if_balance(lines, own_namespace=""):
        """返回 (if 数, endif 数, 最深负深度, 自有标记块内的 $swapkey 门控数, 总门控数)。"""
        depth = 0
        worst = 0
        if_count = endif_count = 0
        gate_total = own_gate = 0
        own_depth = 0
        for raw in lines:
            stripped = str(raw).strip()
            marker = _MATSWITCH_MARKER_RE.match(stripped)
            if marker:
                if marker.group("ns") == own_namespace:
                    own_depth += 1 if marker.group("kind") == "begin" else -1
                continue
            lowered = stripped.casefold()
            if lowered.startswith("if ") or lowered.startswith("if("):
                if_count += 1
                depth += 1
                if "$swapkey" in lowered:
                    gate_total += 1
                    if own_depth > 0:
                        own_gate += 1
            elif lowered == "endif":
                endif_count += 1
                depth -= 1
                worst = min(worst, depth)
        return if_count, endif_count, worst, own_gate, gate_total

    @classmethod
    def _gate_stats_by_section(cls, content, own_namespace=""):
        """按段统计 if/endif 与 $swapkey 门控数；键为段名，``__preamble__`` 为段外。"""
        _preamble, sections = cls._parse_ini_content(content)
        stats = {}
        for name, lines in sections.items():
            stats[str(name)] = cls._scan_ini_if_balance(lines, own_namespace)
        return stats

    def _guard_material_switch_rewrite(self, ini_file, before_content, after_content):
        """落盘前自校验（R3）。

        **R3 不保证段级完整，只保证「全文件净结构不减」+「任何段级搬移必须报警」。**

        判据（只判新增/恶化）：

        1. **全文件净差**：``|Σ(if - endif)|`` 不得比改前大 —— 硬门；变大即判死回滚。
        2. **段级不配平**：
           * 改前就坏（``before_diff != 0``）→ 只要求 ``|after_diff| <= |before_diff|``；
           * 改前好、改后坏 → 只有「新增的不配平段**互相抵消**（净和 == 0）」才放过，
             否则判死回滚。互相抵消的现实来源是本节点的**透明段重建**（整块 mesh 连同
             ``if``/``endif`` 一起搬进 ``CustomShaderTransparencyCloth*`` 段），
             这一段级不配平必须打 WARN 让人看见，不许静默。
        3. **门控数**：只在改前配平的段上比；非自有标记块内的 ``$swapkey`` 门控行变少 → 判死回滚。

        失败时把改前内容写回文件、保留 ``<ini>.matswitch-bak`` 再抛错；
        成功路径由调用方删掉该备份。返回值是要打 WARN 的段：
        ``(unbalanced, relocated)``，``unbalanced`` 元素为
        ``(段名, if, endif, diff, kind)``，``kind`` 为 ``"input"``（改前就坏）或
        ``"moved"``（改前好、改后坏但净和抵消，根因在透明段重建）；
        ``relocated`` 元素为 ``(段名, 改后门控数, 改前门控数)``。
        """
        own_namespace = _matswitch_marker_identity(self)
        backup_path = f"{ini_file}.matswitch-bak"
        try:
            with open(backup_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(before_content)
        except OSError:
            pass

        before = self._gate_stats_by_section(before_content, own_namespace)
        after = self._gate_stats_by_section(after_content, own_namespace)

        def rollback(reason, section, variable):
            with open(ini_file, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(before_content)
            raise MaterialSwitchMarkerError(
                f"{reason}，已回滚到改前内容（备份 {os.path.basename(backup_path)}）",
                ini_file, section, variable,
            )

        def diff_of(stats):
            return stats[0] - stats[1]

        before_total = sum(diff_of(stats) for stats in before.values())
        after_total = sum(diff_of(stats) for stats in after.values())
        if abs(after_total) > abs(before_total):
            worst_section = max(
                after.items(),
                key=lambda item: abs(diff_of(item[1])),
                default=("", (0, 0, 0, 0, 0)),
            )[0]
            rollback(
                f"全文件 if/endif 净差从 {before_total:+d} 变成 {after_total:+d}",
                worst_section, self._first_swapkey_var(after_content, worst_section),
            )

        unbalanced = []
        relocated = []
        moved_net = 0
        for name, stats in after.items():
            after_diff = diff_of(stats)
            if after_diff == 0:
                continue
            before_stats = before.get(name)
            before_diff = 0 if before_stats is None else diff_of(before_stats)
            if before_diff != 0:
                # 输入自身不配平：只要求不比改前更差。
                if abs(after_diff) > abs(before_diff):
                    rollback(
                        f"段改前就不配平（if={before_stats[0]} endif={before_stats[1]} "
                        f"差{before_diff:+d}），本节点又改得更差"
                        f"（if={stats[0]} endif={stats[1]} 差{after_diff:+d}）",
                        name, self._first_swapkey_var(after_content, name),
                    )
                unbalanced.append((name, stats[0], stats[1], after_diff, "input"))
                continue
            moved_net += after_diff
            unbalanced.append((name, stats[0], stats[1], after_diff, "moved"))

        if moved_net != 0:
            name, if_count, endif_count, diff, _kind = next(
                row for row in unbalanced if row[4] == "moved"
            )
            rollback(
                f"本节点把结构改坏：新增不配平段净和 {moved_net:+d}（如 {name} "
                f"if={if_count} endif={endif_count} 差{diff:+d}）",
                name, self._first_swapkey_var(after_content, name),
            )

        # 门控数：先看全文件总量（透明段重建会把整块 if 连 mesh 一起搬进
        # CustomShaderTransparencyCloth 段，单段数会掉但总量不变——那不是删除）。
        gates_before = sum(stats[4] - stats[3] for stats in before.values())
        gates_after = sum(stats[4] - stats[3] for stats in after.values())
        gate_losses = []
        for name, stats in before.items():
            if diff_of(stats) != 0:
                # 改前就不配平的段：不用门控数判死（避免二次误伤）。
                continue
            count = stats[4] - stats[3]
            after_stats = after.get(name)
            current = 0 if after_stats is None else after_stats[4] - after_stats[3]
            if current < count:
                gate_losses.append((name, count, current))
        if gate_losses:
            if gates_after < gates_before:
                name, count, current = min(
                    gate_losses, key=lambda row: row[2] - row[1]
                )
                rollback(
                    f"非本节点标记块内的 $swapkey 门控行从 {count} 减到 {current}"
                    f"（全文件 {gates_before}→{gates_after}）",
                    name, self._first_swapkey_var(before_content, name),
                )
            # 全文件总量没少：门控被搬进别的段（含新建透明段），不是删除。
            for name, count, current in gate_losses:
                relocated.append((name, current, count))

        return unbalanced, relocated

    @classmethod
    def _first_swapkey_var(cls, content, section_name):
        for line in cls._parse_ini_content(content)[1].get(section_name, []):
            match = re.search(r"\$\w+", str(line))
            if match and "swapkey" in match.group(0).casefold():
                return match.group(0)
        return ""

    def _warn_unbalanced_input_sections(self, ini_file, unbalanced, relocated=None):
        """把「本节点跳过的校验」打到 stdout（进导出日志）+ report，责任方写清楚。

        * ``kind == "input"``：段在**改前就**不配平（真实语料几乎不触发；只有自造的
          不闭合样本会命中），只有这一支的文案才用「输入自身不配平」这个说法。
        * ``kind == "moved"``：改前配平、改后不配平但全文件净差抵消 —— 责任方是
          **本节点透明段重建**，文案点名透明路径，不得归因为输入。
        * ``relocated``：门控行被透明段重建搬进 ``CustomShaderTransparencyCloth*`` 段
          （全文件总量未变），同样点名透明路径。
        """
        relocated = list(relocated or [])
        if not unbalanced and not relocated:
            return
        file_name = os.path.basename(str(ini_file))
        report = getattr(self, "report", None)
        high_rows = []

        def emit(message):
            print(message)
            if callable(report):
                try:
                    report({"WARNING"}, message)
                except Exception:
                    pass

        # 分级用「符号配对」：透明段重建是同一次搬移的两端——主段少了 endif（正差）、
        # 透明段多了 endif（负差）。透明段的负差吸收等量的正差，被吸收的算普通 WARN；
        # 吸收不掉的正差、以及非透明段的负差，才是异常形态（WARN-HIGH）。
        # 不按行看段名：丽娜语料里主段那个 +1 正是透明段 −1 的另一端，按行会误报。
        moved_rows = [row for row in unbalanced if row[4] == "moved"]
        neg_rows = [row for row in moved_rows if row[3] < 0]
        pos_rows = [row for row in moved_rows if row[3] > 0]
        absorbed = sum(-row[3] for row in neg_rows if _is_transparency_section(row[0]))
        warn_moved = []
        high_moved = []
        for row in pos_rows:
            if row[3] <= absorbed:
                absorbed -= row[3]
                warn_moved.append(row)
            else:
                absorbed = 0
                high_moved.append(row)
        for row in neg_rows:
            if _is_transparency_section(row[0]):
                warn_moved.append(row)
            else:
                high_moved.append(row)

        for name, if_count, endif_count, diff, kind in unbalanced:
            if kind == "input":
                emit(
                    f"[MaterialToResource][WARN] 输入自身不配平：段={name} "
                    f"if={if_count} endif={endif_count} 差{diff:+d}；"
                    f"本节点已跳过该校验（文件 {file_name}）"
                )
                continue
            row = (name, if_count, endif_count, diff, kind)
            if row in warn_moved:
                emit(
                    f"[MaterialToResource][WARN] 本节点透明段重建导致跨段 if/endif 搬移："
                    f"段={name} if={if_count} endif={endif_count} 差{diff:+d}；"
                    f"全文件净差未变（非输入问题，根因在透明路径重建）（文件 {file_name}）"
                )
            else:
                high_rows.append((name, if_count, endif_count, diff))
                emit(
                    f"[MaterialToResource][WARN-HIGH] 非透明段出现 if/endif 净增加："
                    f"段={name} 差{diff:+d}（if={if_count} endif={endif_count}）；"
                    f"本节点未判死，但这是异常形态（文件 {file_name}）"
                )
        for name, current, original in relocated:
            emit(
                f"[MaterialToResource][WARN] 本节点透明段重建把 $swapkey 门控行搬进 "
                f"CustomShaderTransparencyCloth* 段：段={name} 门控 {original}→{current}；"
                f"全文件总量未变，不是删除（文件 {file_name}）"
            )
        input_rows = [row for row in unbalanced if row[4] == "input"]
        moved_rows = [row for row in unbalanced if row[4] == "moved"]
        if input_rows:
            print(
                f"【材质转资源】输入自身不配平：共 {len(input_rows)} 段"
                f"（文件 {file_name}），已跳过校验；"
                + "；".join(f"{row[0]} 差{row[3]:+d}" for row in input_rows)
            )
        if moved_rows and warn_moved:
            print(
                f"【材质转资源】透明段重建导致段级 if/endif 搬移：共 {len(warn_moved)} 段"
                f"（文件 {file_name}），全文件净差未变；"
                + "；".join(f"{row[0]} 差{row[3]:+d}" for row in warn_moved)
            )
        if relocated:
            print(
                f"【材质转资源】透明段重建搬移 $swapkey 门控行：共 {len(relocated)} 段"
                f"（文件 {file_name}），全文件总量未变"
            )
        if high_rows:
            summary = (
                f"【材质转资源】本次导出出现 {len(high_rows)} 处非透明段 if/endif "
                f"异常形态（WARN-HIGH），详见上方日志"
            )
            print(summary)
            if callable(report):
                try:
                    report({"WARNING"}, summary)
                except Exception:
                    pass

    @staticmethod
    def _discard_matswitch_backup(ini_file):
        """成功写盘后清掉取证备份；失败回滚路径不调用（备份要留着）。"""
        backup_path = f"{ini_file}.matswitch-bak"
        try:
            if os.path.exists(backup_path):
                os.remove(backup_path)
        except OSError:
            pass

    @classmethod
    def _strip_previous_transparency_sections(cls, content):
        content = str(content or "")
        marker_index = content.find(cls.TRANSPARENCY_SECTION_MARKER)
        if marker_index < 0:
            return content

        preserved_tail_index = None
        for marker in cls.AUTO_APPENDED_SECTION_MARKERS:
            candidate_index = content.find(marker, marker_index + len(cls.TRANSPARENCY_SECTION_MARKER))
            if candidate_index < 0:
                continue
            if preserved_tail_index is None or candidate_index < preserved_tail_index:
                preserved_tail_index = candidate_index

        generated_tail_end = preserved_tail_index if preserved_tail_index is not None else len(content)
        generated_tail = content[
            marker_index + len(cls.TRANSPARENCY_SECTION_MARKER):generated_tail_end
        ]
        transparency_bodies = {}
        current_section_name = ""
        current_section_lines = []

        def store_current_section():
            if not current_section_name.startswith("CustomShaderTransparencyCloth"):
                return
            body_start = next(
                (
                    index + 1
                    for index, line in enumerate(current_section_lines)
                    if line.strip() == "; --- Start of Overridden Mesh Content ---"
                ),
                None,
            )
            if body_start is not None:
                transparency_bodies[current_section_name.casefold()] = current_section_lines[body_start:]

        for line in generated_tail.splitlines():
            stripped = line.strip()
            if stripped.startswith('[') and stripped.endswith(']'):
                store_current_section()
                current_section_name = stripped[1:-1].strip()
                current_section_lines = []
            elif current_section_name:
                current_section_lines.append(line)
        store_current_section()

        restored_prefix_lines = []
        for line in content[:marker_index].rstrip().splitlines():
            run_match = re.match(r'^\s*run\s*=\s*([^;]+?)\s*$', line, re.IGNORECASE)
            run_target = run_match.group(1).strip().casefold() if run_match else ""
            body_lines = transparency_bodies.get(run_target)
            if body_lines is None:
                restored_prefix_lines.append(line)
            else:
                restored_prefix_lines.extend(body_lines)

        prefix = "\n".join(restored_prefix_lines).rstrip()
        if preserved_tail_index is None:
            return prefix
        return prefix + "\n\n" + content[preserved_tail_index:]

    @staticmethod
    def clear_cache():
        clear_name_mapping_cache()

    material_to_resource_override: bpy.props.BoolProperty(
        name="覆盖现有资源",
        description=(
            "给之前导出过旧版本 Mod 的情况用：允许本次导出的贴图覆盖 Mod 目录里上次留下的同名文件。"
            "开启「资源合并 → 落盘前联合去重」时按内容智能判定：与旧文件内容重复"
            "（MD5 / 像素级 / 相似度任一命中）就不覆盖、也不重新转 DDS；内容不一样才覆盖。"
            "未开启联合去重时保持旧行为：无条件覆盖并强制重新转换"
        ),
        default=False
    )
    debug_disable_fx_ttl: bpy.props.BoolProperty(
        name="禁用 FX/TTL (调试)",
        description="调试用：开启后暂时不生成 FX（FXMap→RabbitFX/NTEMIFX）与 TTL（TTLMap）段落",
        default=False
    )
    material_switch_var: bpy.props.StringProperty(
        name="材质切换变量",
        description="用于材质切换的起始变量名(会自动递增)",
        default="$swapkey150",
        update=lambda self, context: self.update_node_width([self.material_switch_var])
    )
    material_detect_prefixes: bpy.props.CollectionProperty(type=MaterialPrefixItem)
    temp_prefix_input: bpy.props.StringProperty(name="自定义前缀", default="")
    detected_materials: bpy.props.CollectionProperty(type=DetectedMaterialItem)
    detect_all_ok: bpy.props.BoolProperty(name="全部正确", default=False)
    show_detect_panel: bpy.props.BoolProperty(
        name="材质检测",
        description="展开/收起材质检测面板",
        default=False
    )

    _ntmi_modimp_extra_ps_t2_diffuse_map = False

    def apply_name_mapping(self, mapping):
        global _name_mapping_cache, _reverse_name_mapping_cache

        node_key = self.name
        _name_mapping_cache[node_key] = mapping.copy()
        _reverse_name_mapping_cache[node_key] = {}

        for original_name, new_name in mapping.items():
            _reverse_name_mapping_cache[node_key][new_name] = original_name

        print(f"[MaterialToResource] 已应用名称映射: {len(mapping)} 条规则")
        for original_name, new_name in mapping.items():
            print(f"  映射: '{original_name}' -> '{new_name}'")

    def _get_name_mapping(self):
        global _name_mapping_cache
        return _name_mapping_cache.get(self.name, {})

    def _get_reverse_name_mapping(self):
        global _reverse_name_mapping_cache
        return _reverse_name_mapping_cache.get(self.name, {})

    def draw_buttons(self, context, layout):
        layout.prop(self, "material_to_resource_override")
        layout.prop(self, "debug_disable_fx_ttl")
        layout.prop(self, "material_switch_var")

        name_mapping = self._get_name_mapping()
        if name_mapping:
            box = layout.box()
            box.label(text=f"已应用 {len(name_mapping)} 条名称映射", icon='INFO')

        layout.separator()
        header_row = layout.row(align=True)
        header_row.prop(self, "show_detect_panel", icon='TRIA_DOWN' if self.show_detect_panel else 'TRIA_RIGHT', text="材质检测", emboss=False)

        if self.show_detect_panel:
            box = layout.box()

            prefix_row = box.row(align=True)
            prefix_row.label(text="检测前缀:", icon='FILTER')
            op = prefix_row.operator("ssmt.material_detect_add_prefix", text="", icon='ADD')
            op.node_name = self.name

            for i, item in enumerate(self.material_detect_prefixes):
                row = box.row(align=True)
                row.label(text=item.prefix, icon='MATERIAL')
                op = row.operator("ssmt.material_detect_remove_prefix", text="", icon='X')
                op.node_name = self.name
                op.item_index = i

            input_row = box.row(align=True)
            input_row.prop(self, "temp_prefix_input", text="", icon='CONSOLE')
            op = input_row.operator("ssmt.material_detect_add_custom_prefix", text="", icon='ADD')
            op.node_name = self.name

            btn_row = box.row(align=True)
            op = btn_row.operator("ssmt.material_detect", text="检测材质", icon='VIEWZOOM')
            op.node_name = self.name
            op = btn_row.operator("ssmt.material_detect_clear", text="清除", icon='X')
            op.node_name = self.name

            if self.detected_materials:
                result_box = box.box()
                result_box.label(text=f"缺失材质 ({len(self.detected_materials)} 个)", icon='ERROR')
                for item in self.detected_materials:
                    row = result_box.row(align=True)
                    row.label(text=item.object_name, icon='OBJECT_DATA')
                    row.label(text=f"缺少: {item.missing_prefix}", icon='ERROR')
            elif self.detect_all_ok:
                result_box = box.box()
                result_box.label(text="全部正确", icon='CHECKMARK')

    def extract_mesh_name(self, line):
        match = re.search(r'\[mesh:([^\]]+)\]', line)
        return match.group(1) if match else None

    def _strip_all_suffixes(self, name):
        """逐层剥离导出后缀，保留物体名中的 .001 等编号。"""
        candidates = []
        while match := _EXPORT_MESH_SUFFIX_RE.search(name):
            name = name[:match.start()]
            if name:
                candidates.append(name)
        return candidates

    def find_object_by_mesh_name(self, mesh_name, object_filter=None):
        # Names/mappings and scene objects stay fixed during this INI pass.
        # Cache ordered candidates, not a filtered result: per-section material
        # filters and Pro's target whitelist still run on every call.
        cache = _material_lookup_cache.get()
        if cache is None:
            return self._find_object_by_mesh_name_uncached(mesh_name, object_filter)
        key = (id(self), mesh_name)
        if key not in cache:
            candidates = []
            def collect(candidate):
                candidates.append(candidate)
                return False
            self._find_object_by_mesh_name_uncached(mesh_name, collect)
            cache[key] = candidates
        return next((obj for obj in cache[key] if object_filter is None or object_filter(obj)), None)

    def _find_object_by_mesh_name_uncached(self, mesh_name, object_filter=None):
        from ..utils.log_utils import LOG as _LOG
        _LOG.debug(f"[find_object_by_mesh_name] 输入 mesh_name: '{mesh_name}'")
        
        reverse_mapping = self._get_reverse_name_mapping()
        name_mapping = self._get_name_mapping()
        _LOG.debug(f"  reverse_mapping 条目数: {len(reverse_mapping)}")
        _LOG.debug(f"  name_mapping 条目数: {len(name_mapping)}")

        potential_names = []

        all_stripped = self._strip_all_suffixes(mesh_name)
        for stripped in all_stripped:
            if stripped not in potential_names:
                potential_names.append(stripped)
                _LOG.debug(f"  移除后缀生成: '{stripped}'")

        potential_names.append(mesh_name)
        _LOG.debug(f"  初始 potential_names: {potential_names}")

        if reverse_mapping:
            for new_name, original_name in reverse_mapping.items():
                if new_name == mesh_name:
                    if original_name not in potential_names:
                        potential_names.append(original_name)
                        _LOG.debug(f"  反向映射精确匹配: '{new_name}' -> '{original_name}'")
                    for stripped in self._strip_all_suffixes(original_name):
                        if stripped not in potential_names:
                            potential_names.append(stripped)
                            _LOG.debug(f"  反向映射+后缀: '{original_name}' -> '{stripped}'")
                elif new_name in mesh_name:
                    original_mesh_name = mesh_name.replace(new_name, original_name)
                    if original_mesh_name not in potential_names:
                        potential_names.append(original_mesh_name)
                        _LOG.debug(f"  反向映射部分匹配: '{new_name}' in '{mesh_name}' -> '{original_mesh_name}'")
                    for stripped in self._strip_all_suffixes(original_mesh_name):
                        if stripped not in potential_names:
                            potential_names.append(stripped)
                            _LOG.debug(f"  反向映射部分+后缀: '{original_mesh_name}' -> '{stripped}'")

        if name_mapping:
            for original_name, new_name in name_mapping.items():
                if original_name in mesh_name:
                    renamed_mesh_name = mesh_name.replace(original_name, new_name)
                    if renamed_mesh_name not in potential_names:
                        potential_names.append(renamed_mesh_name)
                        _LOG.debug(f"  正向映射: '{original_name}' -> '{new_name}' in '{mesh_name}' -> '{renamed_mesh_name}'")

        _LOG.debug(f"  第一阶段 potential_names: {potential_names}")
        for name in potential_names:
            obj = bpy.data.objects.get(name)
            if obj:
                if object_filter is not None and not object_filter(obj):
                    _LOG.debug(f"  ⚠️ 找到物体但材质不匹配，继续查找: '{name}'")
                    continue
                _LOG.debug(f"  ✅ 找到物体: '{name}'")
                return obj
            else:
                _LOG.debug(f"  ❌ 未找到物体: '{name}'")

        clean_name = re.sub(r'^[a-f0-9]+-[\d]+-', '', mesh_name)
        _LOG.debug(f"  清理前缀后的名称: '{clean_name}' (原: '{mesh_name}')")
        if clean_name != mesh_name:
            potential_clean_names = []

            for stripped in self._strip_all_suffixes(clean_name):
                if stripped not in potential_clean_names:
                    potential_clean_names.append(stripped)
                    _LOG.debug(f"    清理后移除后缀生成: '{stripped}'")

            potential_clean_names.append(clean_name)
            _LOG.debug(f"    初始 potential_clean_names: {potential_clean_names}")

            if name_mapping:
                for original_name, new_name in name_mapping.items():
                    if original_name in clean_name:
                        renamed_clean_name = clean_name.replace(original_name, new_name)
                        if renamed_clean_name not in potential_clean_names:
                            potential_clean_names.append(renamed_clean_name)
                            _LOG.debug(f"    清理后正向映射: '{original_name}' -> '{new_name}' -> '{renamed_clean_name}'")
                        for stripped in self._strip_all_suffixes(renamed_clean_name):
                            if stripped not in potential_clean_names:
                                potential_clean_names.append(stripped)
                                _LOG.debug(f"    清理后正向映射+后缀: '{renamed_clean_name}' -> '{stripped}'")

            if reverse_mapping:
                for new_name, original_name in reverse_mapping.items():
                    original_clean = re.sub(r'^[a-f0-9]+-[\d]+-', '', original_name)
                    if original_clean and original_clean not in potential_clean_names:
                        potential_clean_names.append(original_clean)
                        _LOG.debug(f"    反向映射原始名清理前缀: '{original_name}' -> '{original_clean}'")
                        for stripped in self._strip_all_suffixes(original_clean):
                            if stripped not in potential_clean_names:
                                potential_clean_names.append(stripped)
                                _LOG.debug(f"    反向映射原始名清理+后缀: '{original_clean}' -> '{stripped}'")
                    if new_name in clean_name:
                        original_clean_name = clean_name.replace(new_name, original_name)
                        if original_clean_name not in potential_clean_names:
                            potential_clean_names.append(original_clean_name)
                            _LOG.debug(f"    清理后反向映射部分: '{new_name}' -> '{original_clean_name}'")
                    elif new_name == clean_name:
                        if original_name not in potential_clean_names:
                            potential_clean_names.append(original_name)
                            _LOG.debug(f"    清理后反向映射精确: '{new_name}' -> '{original_name}'")

            _LOG.debug(f"  第二阶段 potential_clean_names: {potential_clean_names}")
            for name in potential_clean_names:
                obj = bpy.data.objects.get(name)
                if obj:
                    if object_filter is not None and not object_filter(obj):
                        _LOG.debug(f"  ⚠️ 找到物体但材质不匹配，继续查找: '{name}'")
                        continue
                    _LOG.debug(f"  ✅ 找到物体: '{name}'")
                    return obj
                else:
                    _LOG.debug(f"  ❌ 未找到物体: '{name}'")

        _LOG.debug(f"  ⚠️ 最终未找到匹配物体: '{mesh_name}'")
        return None

    def extract_transparency_info_from_mesh_name(self, mesh_name):
        match = re.search(r'(.+)_透明(\d+(\.\d+)?)', mesh_name)
        if match:
            base_name = match.group(1)
            transparency_value = match.group(2)
            shader_name = f"CustomShaderTransparencyCloth{base_name.replace('-', '_').replace('.', '_')}_透明{transparency_value}"
            shader_name = SSMTNode_PostProcess_MaterialBase._replace_non_ascii_runs(shader_name)
            return shader_name, transparency_value
        return None, None

    def extract_texture_type_from_resource(self, resource_name):
        match = re.search(r'_Slot_([^_]+)$', resource_name)
        if match:
            return match.group(1)

        match = re.search(r'ResourceTexture_[^=]+_(T\d+)(?:_\d+)?$', resource_name, re.IGNORECASE)
        if match:
            return match.group(1)

        match = re.search(r'Resource-.*-([^_-]+)$', resource_name)
        if match:
            return match.group(1)

        return None

    @staticmethod
    def _parse_ps_texture_material_slot(material_name):
        clean_name = str(material_name or "").strip()
        if not clean_name:
            return None
        match = re.match(r'^(?:ps[-_ ]*)?t(\d+)(?:[_\-. ].*)?$', clean_name, re.IGNORECASE)
        if not match:
            return None

        slot_number = str(int(match.group(1)))
        return f"ps-t{slot_number}", f"T{slot_number}"

    @staticmethod
    def _resource_token(value):
        token = re.sub(r"[^0-9A-Za-z_]+", "_", str(value or "").strip())
        token = token.strip("_")
        return token or "part"

    @staticmethod
    def _resource_name_token(value):
        token = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(value or "").strip())
        token = token.strip("_.-")
        return token or "Texture"

    @staticmethod
    def _latin_token_for_text(text):
        # 非 ASCII 文本（如中文）映射为确定性的“随机”英文串：由内容哈希派生，
        # 同一文本永远得到同一串字母，引用行与资源定义段才能始终对应。
        digest = hashlib.md5(str(text).encode("utf-8")).digest()
        value = int.from_bytes(digest[:8], "big")
        letters = []
        for _ in range(10):
            letters.append(chr(ord("a") + (value % 26)))
            value //= 26
        return "".join(letters).capitalize()

    @staticmethod
    def _replace_non_ascii_runs(text):
        return re.sub(
            r"[^\x00-\x7f]+",
            lambda match: SSMTNode_PostProcess_MaterialBase._latin_token_for_text(match.group(0)),
            str(text or ""),
        )

    @staticmethod
    def _material_resource_stem(material):
        material_name = str(getattr(material, "name", "") or "").strip()
        if not material_name:
            material_name = "Texture"
        # TTLMap 材质名里的逐张透明度（TTLMap_0.75_衣服）只是参数，不是贴图身份：
        # 算 stem 前剥掉，导出文件名 / Resource 名与 TTLMap_衣服 完全一致，
        # 改数值不会多出一份贴图，也不会破坏按内容去重。
        material_name = SSMTNode_PostProcess_MaterialBase._ttl_strip_alpha_token_from_material_name(
            material_name
        )
        stem = re.sub(r'[\r\n\[\]=<>:"/\\|?*\s]+', "_", material_name).strip()
        stem = SSMTNode_PostProcess_MaterialBase._replace_non_ascii_runs(stem)
        return stem.strip("._") or "Texture"

    @staticmethod
    def _normalize_ps_texture_slot_label(value):
        clean_value = str(value or "").strip()
        if not clean_value:
            return None
        match = re.match(r'^(?:ps[-_ ]*)?t(\d+)$', clean_value, re.IGNORECASE)
        if not match:
            return None
        slot_number = str(int(match.group(1)))
        return f"ps-t{slot_number}", f"T{slot_number}"

    @classmethod
    def _infer_ps_texture_slot_label(cls, *values):
        for value in values:
            normalized_slot = cls._normalize_ps_texture_slot_label(value)
            if normalized_slot:
                return normalized_slot

            basename = os.path.basename(str(value or ""))
            match = re.search(r'(?:^|[-_])t(\d+)(?:[-_.]|$)', basename, re.IGNORECASE)
            if match:
                slot_number = str(int(match.group(1)))
                return f"ps-t{slot_number}", f"T{slot_number}"

        return None

    def _object_texture_resource_identity(self, obj):
        try:
            from ..common.object_prefix_helper import ObjectPrefixHelper
        except Exception:
            ObjectPrefixHelper = None

        candidate_names = []

        def append_candidate_name(name):
            name = str(name or "").strip()
            if name and name not in candidate_names:
                candidate_names.append(name)

        if obj:
            append_candidate_name(getattr(obj, "name", ""))
            append_candidate_name(getattr(obj, "original_object_name", ""))
            for stripped_name in self._strip_all_suffixes(getattr(obj, "name", "")):
                append_candidate_name(stripped_name)

            if ObjectPrefixHelper is not None:
                try:
                    append_candidate_name(ObjectPrefixHelper.resolve_source_object_name(obj.name))
                except Exception:
                    pass

        if ObjectPrefixHelper is not None:
            for name in candidate_names:
                try:
                    prefix_info = ObjectPrefixHelper.extract_prefix_info(name)
                except Exception:
                    prefix_info = None
                if not prefix_info:
                    continue
                prefix, _ = prefix_info
                parts = ObjectPrefixHelper.parse_prefix_parts(prefix)
                draw_ib = str(parts.get("draw_ib", "") or "").strip()
                index_count = str(parts.get("index_count", "") or "").strip()
                first_index = str(parts.get("first_index", "") or "").strip()
                if draw_ib and index_count and first_index:
                    return f"{draw_ib}-{index_count}-{first_index}"
                if draw_ib:
                    return draw_ib

        for name in candidate_names:
            clean_name = str(name or "").strip()
            if not clean_name:
                continue
            clean_name = re.sub(r"^LOD\d+\.", "", clean_name, flags=re.IGNORECASE)
            prefix_candidate = clean_name.split(".", 1)[0]
            match = re.match(r'^([A-Za-z0-9]{6,})[-_](\d+)[-_](\d+)', prefix_candidate)
            if match:
                return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
            match = re.match(r'^([A-Za-z0-9]{6,})', prefix_candidate)
            if match:
                return match.group(1)

        return self._resource_name_token(getattr(obj, "name", "") if obj else "")

    def _object_texture_resource_token(self, obj):
        return self._resource_token(self._object_texture_resource_identity(obj))

    def _ps_texture_resource_name(self, obj, slot_label):
        slot_token = str(slot_label or "").replace("ps-", "").replace("-", "_").upper()
        return f"ResourceTexture_{self._object_texture_resource_token(obj)}_{slot_token}"

    @staticmethod
    def _ps_texture_material_resource_name(material):
        return f"ResourceTexture_{SSMTNode_PostProcess_MaterialBase._material_resource_stem(material)}"

    def _collect_ntmi_cached_texture_slots_raw(self, obj):
        if obj is None:
            return ""
        try:
            from ..ui.ntmi_modimp.prefix_property_cache import get_prefix_record_props, has_prefix_record
        except Exception:
            return ""

        try:
            cached_props = get_prefix_record_props(getattr(obj, "name", ""))
            has_cached_record = has_prefix_record(getattr(obj, "name", ""))
        except Exception:
            return ""
        if not has_cached_record:
            return None
        if not isinstance(cached_props, dict):
            return ""

        workspace_unique_str = str(cached_props.get("modimp_workspace_unique_str", "") or "").strip()
        profile_id = str(cached_props.get("modimp_profile_id", "") or "").strip().lower()
        if not workspace_unique_str and profile_id not in {"yihuan", "ntemi"}:
            return ""

        return str(cached_props.get("modimp_texture_slots", "") or "").strip()

    def _collect_modimp_texture_slots(self, obj):
        import json as _json

        result = OrderedDict()
        raw = self._collect_ntmi_cached_texture_slots_raw(obj)
        if raw is None:
            raw = str(obj.get("modimp_texture_slots", "") or "").strip()
        if not raw:
            return result
        try:
            slots = _json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            return result
        if not isinstance(slots, dict):
            return result

        for slot_label, binding in slots.items():
            if not isinstance(binding, dict):
                continue
            mark_name = str(binding.get("mark_name", "") or "").strip()
            source_path = str(binding.get("source_path", "") or "").strip()
            normalized_slot = self._infer_ps_texture_slot_label(
                slot_label,
                binding.get("mark_slot", ""),
                binding.get("slot", ""),
                source_path,
                binding.get("mark_filename", ""),
            )
            if not normalized_slot:
                continue
            if not mark_name:
                continue
            param_name, slot_token = normalized_slot
            # 整个绑定字典原样保留（mark_filename / mark_slot / mark_hash /
            # source_path / source_dhash / source_format …）：dHash 过滤绑定需要的
            # 不只是 param_name，丢掉这些字段就没法写 match_dhash / match_format。
            slot_info = dict(binding)
            slot_info["param_name"] = param_name
            slot_info["slot_token"] = slot_token
            slot_info["mark_name"] = mark_name
            slot_info["source_path"] = source_path
            slot_info.setdefault("mark_filename", str(binding.get("mark_filename", "") or "").strip())
            slot_info.setdefault("mark_slot", str(binding.get("mark_slot", "") or "").strip())
            slot_info.setdefault("mark_hash", str(binding.get("mark_hash", "") or "").strip())
            result[param_name] = slot_info
        return result

    def _workspace_material_output_filename(self, material, source_path=None):
        source_path = str(source_path or "").strip()
        source_extension = os.path.splitext(source_path)[1] or ".dds"
        return f"{self._material_resource_stem(material)}{source_extension}"

    def _workspace_material_resource_name(self, material):
        return f"Resource-{self._material_resource_stem(material)}"

    @staticmethod
    def _clone_generated_param_lines(lines, source_param, target_param):
        if not lines:
            return []

        source_param = str(source_param or "").strip()
        target_param = str(target_param or "").strip()
        if not source_param or not target_param or source_param == target_param:
            return []

        assignment_re = re.compile(
            rf"^(?P<indent>\s*){re.escape(source_param)}\s*=\s*(?:(?P<ref>ref)\s+)?(?P<resource>.+?)\s*$",
            re.IGNORECASE,
        )
        alias_lines = []
        target_is_resource_ref = target_param.lower().startswith("resource\\")

        for line in lines:
            match = assignment_re.match(str(line or ""))
            if not match:
                continue

            indent = match.group("indent") or ""
            resource_name = str(match.group("resource") or "").strip()
            if target_is_resource_ref:
                alias_lines.append(f"{indent}{target_param} = ref {resource_name}")
            else:
                alias_lines.append(f"{indent}{target_param} = {resource_name}")

        return alias_lines

    @staticmethod
    def _find_first_slot_by_mark_name(slot_map, mark_name):
        target_mark_name = str(mark_name or "").strip().lower()
        if not target_mark_name:
            return ""

        for param_name, slot_info in (slot_map or {}).items():
            current_mark_name = str(getattr(slot_info, "get", lambda *_args, **_kwargs: "")("mark_name", "") or "").strip().lower()
            if current_mark_name == target_mark_name:
                return str(param_name or "").strip().lower()
        return ""

    @staticmethod
    def _ensure_alias_assignment_in_lines(lines, source_param, target_param):
        source_param = str(source_param or "").strip()
        target_param = str(target_param or "").strip()
        if not source_param or not target_param or source_param == target_param:
            return False

        source_re = re.compile(
            rf"^(?P<indent>\s*){re.escape(source_param)}\s*=\s*(?:(?P<ref>ref)\s+)?(?P<resource>.+?)\s*$",
            re.IGNORECASE,
        )
        target_re = re.compile(
            rf"^\s*{re.escape(target_param)}\s*=",
            re.IGNORECASE,
        )

        if any(target_re.match(str(line or "")) for line in lines):
            return False

        for index, line in enumerate(lines):
            match = source_re.match(str(line or ""))
            if not match:
                continue
            indent = match.group("indent") or ""
            resource_name = str(match.group("resource") or "").strip()
            lines.insert(index, f"{indent}{target_param} = {resource_name}")
            return True

        return False

    def _find_workspace_slot_materials(self, obj, slot_info):
        mark_name = str(slot_info.get("mark_name", "") or "").strip()
        if not mark_name:
            return []

        texture_type_lower = mark_name.lower()
        
        def find_materials_in_object(target_obj):
            matching_materials = OrderedDict()
            for material_slot in getattr(target_obj, "material_slots", []):
                material = material_slot.material
                if not material:
                    continue
                material_name = str(getattr(material, "name", "") or "")
                if texture_type_lower == "fxmap" and not material_name.lower().startswith("fxmap_"):
                    continue
                if not material_name.lower().startswith(texture_type_lower):
                    continue
                material_first_word = material_name.split('_')[0].lower()
                if material_first_word != texture_type_lower:
                    continue
                signature = self._build_material_signature(material)
                if signature not in matching_materials:
                    matching_materials[signature] = material
            return list(matching_materials.values())
        
        if obj:
            obj_materials = find_materials_in_object(obj)
            if obj_materials:
                return obj_materials

        return []

    def _create_workspace_texture_resource_entry(self, obj, slot_info, texture_folder, all_sections, texture_ini_folder="Textures"):
        material = next(iter(self._find_workspace_slot_materials(obj, slot_info)), None)
        if not material:
            return None, None
        texture_image = self.get_texture_from_material(material)
        if not texture_image:
            return None, None
        source_path = bpy.path.abspath(getattr(texture_image, "filepath", "") or "")
        if not source_path or not os.path.exists(source_path):
            return None, None

        os.makedirs(texture_folder, exist_ok=True)
        output_filename = self._workspace_material_output_filename(material, source_path=source_path)
        target_path = os.path.join(texture_folder, output_filename)

        # 贴图计划（落盘前联合去重）：这条路径不转 DDS（spec=copy），与基础导出同规格，
        # 内容重复时复用代表文件；未启用时保持原来的立即复制。
        if TextureExportPlan is not None and TextureExportPlan.enabled():
            planned_filename = TextureExportPlan.register(
                source_path,
                texture_folder,
                output_filename,
                owner=TextureExportPlan.OWNER_MATERIAL,
                owner_label=str(getattr(self, "name", "") or ""),
                spec=("copy",),
                overwrite_policy=(
                    "overwrite" if self.material_to_resource_override else "skip"
                ),
            )
            if not planned_filename:
                return None, None
            output_filename = planned_filename
        else:
            try:
                source_abs = os.path.abspath(source_path)
                target_abs = os.path.abspath(target_path)
                if source_abs != target_abs:
                    if self.material_to_resource_override or not os.path.exists(target_path):
                        from ..toolkit.png_rgba import copy_png_rgba

                        copy_png_rgba(source_path, target_path)
            except Exception as e:
                print(f"复制工作空间贴图失败: {e}")
                return None, None

        resource_name = self._workspace_material_resource_name(material)
        resource_section_name = f"[{resource_name}]"
        texture_ini_folder = str(texture_ini_folder or "Textures").strip().strip("\\/")
        desired_line = f"filename = {texture_ini_folder}/{output_filename}".replace("\\", "/")
        existing_lines = all_sections.get(resource_section_name, [])
        existing_normalized = {
            line.strip().replace("\\", "/")
            for line in existing_lines
        }
        if self.material_to_resource_override or desired_line not in existing_normalized:
            all_sections[resource_section_name] = [desired_line]

        param_name = slot_info.get("param_name", "")
        return f"{param_name} = {resource_name}", resource_name

    def _has_strict_fxmap_material(self, obj):
        if not obj:
            return False
        for material_slot in getattr(obj, "material_slots", []):
            material = material_slot.material
            material_name = str(getattr(material, "name", "") or "")
            if material_name.lower().startswith("fxmap_"):
                return True
        return False

    def _collect_ntemifx_texture_slots(self, obj, workspace_resource_by_slot=None) -> dict[str, str]:
        result: dict[str, str] = {}
        if not self._has_strict_fxmap_material(obj):
            return result

        if workspace_resource_by_slot:
            for slot_label, slot_info in workspace_resource_by_slot.items():
                mark_name = str(slot_info.get("mark_name", "") or "").strip()
                resource_name = str(slot_info.get("resource_name", "") or "").strip()
                if mark_name == "FXMap" and resource_name:
                    result[slot_label] = resource_name
            return result

        for slot_label, slot_info in self._collect_modimp_texture_slots(obj).items():
            mark_name = str(slot_info.get("mark_name", "") or "").strip()
            if mark_name != "FXMap":
                continue
            material = next(iter(self._find_workspace_slot_materials(obj, slot_info)), None)
            if material:
                result[slot_label] = self._workspace_material_resource_name(material)
        return result

    def _collect_ps_texture_slot_materials(self, obj):
        slot_to_materials = OrderedDict()
        if not obj:
            return slot_to_materials

        def collect_from_object(target_obj):
            result = OrderedDict()
            for material_slot in getattr(target_obj, "material_slots", []):
                material = material_slot.material
                if not material:
                    continue
                parsed_slot = self._parse_ps_texture_material_slot(material.name)
                if not parsed_slot:
                    continue
                param_name, texture_type = parsed_slot
                slot_info = result.setdefault(
                    param_name,
                    {
                        "texture_type": texture_type,
                        "materials": OrderedDict(),
                    },
                )
                signature = self._build_material_signature(material)
                if signature not in slot_info["materials"]:
                    slot_info["materials"][signature] = material
            return result
        
        obj_slots = collect_from_object(obj)
        if obj_slots:
            return obj_slots

        return slot_to_materials

    def build_mapping_for_section(self, lines):
        mapping = OrderedDict()
        line_pattern = re.compile(
            r'^(ps-t(?:\d+|\[[^\]]+\])|Resource\\[^\s=]+)\s*=\s*(?:ref\s+)?(.*)$'
        )
        for line in lines:
            resource_match = line_pattern.match(line.strip())
            if resource_match:
                param_name = resource_match.group(1).strip()
                resource_name = resource_match.group(2).strip()
                texture_type = _EFMITTL_SLOT_ROLES.get(param_name.casefold())
                if texture_type is None:
                    texture_type = self.extract_texture_type_from_resource(resource_name)
                if texture_type:
                    mapping[param_name] = texture_type
        return mapping

    def find_matching_materials(self, obj, texture_type):
        texture_type_lower = texture_type.lower()

        def find_in_object(target_obj):
            result = []
            for material_slot in getattr(target_obj, "material_slots", []):
                material = material_slot.material
                if not material:
                    continue
                if texture_type_lower == "fxmap" and not material.name.lower().startswith("fxmap_"):
                    continue
                if not material.name.lower().startswith(texture_type_lower):
                    continue
                material_first_word = material.name.split('_')[0].lower()
                if material_first_word == texture_type_lower:
                    # 多档切换里每个材质占一档，不能按"材质签名"去重：去重会让某个槽位
                    # 的档数少于其它槽位（实机：同一个身体 Diffuse 5 档 / Normal 4 档 /
                    # Light 3 档），切到高档位时缺失的槽位沿用上一档贴图 → 贴图错乱。
                    # 同图材质由 ``create_resource_entry`` 的签名缓存复用同一资源，
                    # 不会重复复制，也不会多出重复的 Resource 段。
                    result.append(material)
            return result
        
        if obj:
            obj_materials = find_in_object(obj)
            if obj_materials:
                return obj_materials

        return []

    def _object_has_matching_materials(self, obj, ini_mapping):
        for slot_info in self._collect_modimp_texture_slots(obj).values():
            texture_type = str(slot_info.get("mark_name", "") or "").strip()
            if texture_type and texture_type != "FXMap" and self._find_workspace_slot_materials(obj, slot_info):
                return True

        for param_name, texture_type in ini_mapping.items():
            param_lower = str(param_name or "").lower()
            is_supported_param = (
                param_lower.startswith("ps-t")
                or param_lower.startswith("resource\\zzmi\\")
                or param_lower in _EFMITTL_SLOT_ROLES
                or _starts_with_fx_resource_prefix(param_lower)
            )
            if not is_supported_param:
                continue
            if texture_type == "FXMap" and param_lower.startswith("ps-t"):
                continue
            if self.find_matching_materials(obj, texture_type):
                return True

        if self._collect_ps_texture_slot_materials(obj):
            return True

        # 贴图类型 → 材质前缀兜底。TTLMap 对所有运行时都算：ZZMI 拆两遍绘制、EFMI 交给
        # EFMITTL 库，两种协议都靠 TTLMap_ 材质认物。把它只留给 HI3FX，会让「没有贴图
        # 标记、段内也没有 ps-t」的物体在这里被拦掉，后面的 FX/TTL 生成跟着一起冻结。
        fallback_texture_types = ["Glowmap", "FXMap", "TTLMap"]
        return any(
            self.find_matching_materials(obj, texture_type)
            for texture_type in fallback_texture_types
        )

    @staticmethod
    def _build_material_signature(material):
        if not material:
            return ("",)

        material_name = str(getattr(material, "name", "") or "")
        type_prefix = material_name.split('_')[0].lower()
        
        main_texture_path = None
        if getattr(material, "use_nodes", False) and getattr(material, "node_tree", None):
            try:
                output_node = next(n for n in material.node_tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output)
                surface_input = output_node.inputs.get('Surface')
                if surface_input and surface_input.is_linked:
                    def find_texture_node_recursively(node):
                        if node.type == 'TEX_IMAGE' and node.image:
                            image = node.image
                            return bpy.path.abspath(getattr(image, "filepath", "") or "") or image.name
                        for input_socket in node.inputs:
                            if input_socket.is_linked:
                                found = find_texture_node_recursively(input_socket.links[0].from_node)
                                if found: return found
                        return None
                    main_texture_path = find_texture_node_recursively(surface_input.links[0].from_node)
            except (StopIteration, AttributeError):
                pass
            
            if not main_texture_path:
                for node in material.node_tree.nodes:
                    if node.type == 'TEX_IMAGE' and node.image:
                        image = node.image
                        main_texture_path = bpy.path.abspath(getattr(image, "filepath", "") or "") or image.name
                        break

        if main_texture_path:
            return (type_prefix, main_texture_path)
        return (type_prefix, material_name)

    def get_texture_from_material(self, material):
        if not material or not material.use_nodes:
            return None
        try:
            output_node = next(n for n in material.node_tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output)
            surface_input = output_node.inputs.get('Surface')
            if surface_input and surface_input.is_linked:
                def find_texture_node_recursively(node):
                    if node.type == 'TEX_IMAGE' and node.image:
                        return node.image
                    for input_socket in node.inputs:
                        if input_socket.is_linked:
                            found_image = find_texture_node_recursively(input_socket.links[0].from_node)
                            if found_image: return found_image
                    return None
                linked_image = find_texture_node_recursively(surface_input.links[0].from_node)
                if linked_image: return linked_image
        except (StopIteration, AttributeError):
            pass
        for node in material.node_tree.nodes:
            if node.type == 'TEX_IMAGE' and node.image:
                return node.image
        return None

    # -- 后台导出细分进度：贴图复制 / 转 DDS --------------------------------
    #
    # 材质转资源pro 的 texconv 转换是耗时大头（实测 26 张 ≈13~20s），期间原来
    # 状态栏停在"材质转资源pro"一动不动，用户会以为卡死。这里按"每张已处理贴图"
    # 上报一次细粒度文本。只影响**显示**：``export_progress`` 没有 stage 文件时
    # （同步导出 / 主线程）静默返回，不改导出流程与产物。

    def _reset_texture_progress(self) -> None:
        """一次导出开始时清零贴图计数。"""
        self._tex_progress_done = 0
        self._tex_progress_total = 0

    def _plan_texture_progress(self, count) -> None:
        """登记本批次预计处理的贴图数（只累加；用于显示 ``i/total`` 的 total）。"""
        try:
            planned = int(getattr(self, "_tex_progress_total", 0) or 0)
            self._tex_progress_total = planned + max(0, int(count or 0))
        except (TypeError, ValueError):
            pass

    def _report_texture_progress(self) -> None:
        """每张进入复制的贴图前上报一次；任何异常都吞掉，绝不影响导出。

        ``export_progress`` 按需导入：轻量 fake 宿主（单测）没有这个子模块，
        同步导出 / 主线程也没有 stage 文件 —— 两种情况都保持静默。
        """
        try:
            from . import export_progress

            done = int(getattr(self, "_tex_progress_done", 0) or 0) + 1
            self._tex_progress_done = done
            total = max(int(getattr(self, "_tex_progress_total", 0) or 0), done)
            self._tex_progress_total = total
            # 前缀用节点名（默认就叫「材质转资源pro」）：节点完成时进度中台会按
            # "<节点名>：" 前缀清掉这段细分文本，避免漏到下一个节点。
            label = str(getattr(self, "name", "") or "").strip() or "材质转资源pro"
            export_progress.report_stage(f"{label}：转换贴图 {done}/{total}")
        except Exception:
            pass

    def _register_texture_plan_entry(self, source_path, target_folder, stem, file_extension,
                                     material, forced_filename=None, workspace_source_path=None,
                                     needs_convert=False, dedup_group=None):
        """把材质贴图登记进「贴图落盘计划」并返回 ini 应写的文件名。

        与 ``copy_texture_file`` 的旧逻辑一一对应：
        - 需要转 DDS：首选名 ``stem.dds``，转换参数交给计划器（落盘时只转一次）；
        - 不需要转换：沿用 ``forced_filename`` / 源扩展名；
        - 落盘规格（spec）只按贴图类型区分：同一类型内按资源合并节点设置的模式
          （MD5 / 像素级 / 相似度）判定为重复就合并，**不看源文件名 / MD5 / 格式**；
          不同类型绝不合并（``("dds", "LightMap")`` 与 ``("dds", "MaterialMap")`` 分开，
          线性贴图与 sRGB 贴图内容相同也不能共用一个 DDS）。
        内容与已登记项重复时计划器直接返回代表文件名，本张不再复制也不再转换。
        """
        is_overwrite = bool(getattr(self, "material_to_resource_override", False))
        if TextureExportPlan is None:
            return None
        texture_type = str(getattr(material, "name", "") or "").strip().split("_")[0]

        if needs_convert:
            preferred_filename = f"{stem}.dds"
            # 规格只按「贴图类型」区分：同类型内重复判定（MD5/像素/相似度，按节点设置）
            # 命中即合并；跨类型（如 LightMap 线性 vs MaterialMap sRGB）永不合并。
            spec = ("dds", texture_type)
            convert_kwargs = {
                "props": bpy.context.scene.texture_tools_props,
                "force": is_overwrite,
                "match_name": stem,
                "texture_type": texture_type,
                "name_hints": (str(getattr(material, "name", "") or ""), stem),
                "workspace_source_path": workspace_source_path or "",
            }
        else:
            if (
                forced_filename
                and os.path.splitext(forced_filename)[1].lower() == file_extension.lower()
            ):
                preferred_filename = forced_filename
            else:
                preferred_filename = f"{stem}{file_extension}"
            spec = ("copy",)
            convert_kwargs = None

        return TextureExportPlan.register(
            source_path,
            target_folder,
            preferred_filename,
            owner=TextureExportPlan.OWNER_MATERIAL,
            owner_label=str(getattr(self, "name", "") or ""),
            spec=spec,
            convert_kwargs=convert_kwargs,
            overwrite_policy="overwrite" if is_overwrite else "skip",
            dedup_group=dedup_group,
        )

    def copy_texture_file(self, texture_image, target_folder, material, forced_filename=None,
                          workspace_source_path=None, dedup_group=None):
        if not texture_image or not texture_image.filepath:
            return None
        try:
            source_path = bpy.path.abspath(texture_image.filepath)
            if not os.path.exists(source_path): return None
            os.makedirs(target_folder, exist_ok=True)

            # stem 只从材质名派生，而 _material_resource_stem 已经剥掉 TTLMap 的
            # 透明度 token：TTLMap_0.75_衣服 与 TTLMap_衣服 落到同一个 png / DDS 名。
            stem = SSMTNode_PostProcess_MaterialBase._material_resource_stem(material)
            _, file_extension = os.path.splitext(os.path.basename(source_path))

            # 贴图计划（落盘前联合去重）：只登记 + 决策，复制 / 转 DDS 由
            # TextureExportPlan.finalize() 统一执行；内容重复时直接复用代表文件名。
            if TextureExportPlan is not None and TextureExportPlan.enabled():
                source_is_dds_for_plan = is_dds_file(source_path)
                return self._register_texture_plan_entry(
                    source_path=source_path,
                    target_folder=target_folder,
                    stem=stem,
                    file_extension=file_extension,
                    material=material,
                    forced_filename=forced_filename,
                    workspace_source_path=workspace_source_path,
                    dedup_group=dedup_group,
                    needs_convert=(
                        (file_extension.lower() != ".dds" or not source_is_dds_for_plan)
                        and getattr(self, "export_textures_as_dds", False)
                    ),
                )

            # 导出 DDS 优先：编辑期贴图常是无损 PNG（避免反复存 DDS 时被过度压缩），但游戏
            # 只认 DDS，所以导出时按现有 DDS 规则转一份放进 Mod，INI 的 filename 靠本函数
            # 的返回值生成，自然跟着指向 .dds。开关在「材质转资源pro」节点上；旧版弃用壳没有
            # 该属性，getattr 兜底为 False，行为与改动前一致。
            #
            # 判断按**文件内容**而不是扩展名：工作空间里的贴图常是「改后缀的 PNG」
            # （F:\library\...\贴图\10.dds 实际是 PNG 字节）。只按扩展名判断会跳过转换、
            # 把 PNG 字节原样复制成 .dds，3DMigoto 按 DDS 读取失败 → 游戏里贴图没效果。
            source_is_dds = is_dds_file(source_path)
            if (file_extension.lower() != ".dds" or not source_is_dds) and getattr(
                self, "export_textures_as_dds", False
            ):
                converted_name = f"{stem}.dds"
                converted_path = os.path.join(target_folder, converted_name)
                # 格式来源优先级：工作空间里这张材质的原贴图 DDS 头 → 材质类型规则 → 源文件名。
                # 引擎读的就是原贴图那份字节（BC5 是双通道格式），照抄它的格式才不会读错。
                texture_type = str(getattr(material, "name", "") or "").strip().split("_")[0]
                ok, reason = convert_texture_to_dds_cached(
                    source_path,
                    converted_path,
                    props=bpy.context.scene.texture_tools_props,
                    force=bool(self.material_to_resource_override),
                    match_name=stem,
                    texture_type=texture_type,
                    name_hints=(getattr(material, "name", ""), stem),
                    workspace_source_path=workspace_source_path or "",
                )
                if ok:
                    return converted_name
                # 转换失败不中断导出：退回原样复制。文件名也必须用回源扩展名 ——
                # forced_filename 可能来自上一轮成功缓存的 .dds，此刻已无对应文件。
                print(f"贴图转 DDS 失败，回退为原样复制: {source_path} - {reason}")

            if forced_filename and os.path.splitext(forced_filename)[1].lower() == file_extension.lower():
                new_filename = forced_filename
            else:
                # 缓存名与本轮源扩展名不一致时不能沿用：forced_filename 可能是上一轮
                # 成功转出的 .dds，此刻已无对应文件（例如本次转换失败、或编辑期贴图刚被
                # 重链成 PNG），照抄会把 PNG 字节写成 .dds，游戏读不出来。
                new_filename = f"{stem}{file_extension}"

            target_path = os.path.join(target_folder, new_filename)
            if (
                os.path.exists(target_path)
                and not self.material_to_resource_override
                and is_dds_file(target_path)
            ):
                return new_filename
            from ..toolkit.png_rgba import copy_png_rgba

            copy_png_rgba(source_path, target_path)
            return new_filename
        except Exception as e:
            print(f"复制纹理文件失败: {e}")
            return None

    def _read_ini_to_ordered_dict(self, ini_file_path):
        sections = OrderedDict()
        current_section = None
        try:
            with open(ini_file_path, 'r', encoding='utf-8') as f:
                for line in f:
                    stripped_line = line.strip()
                    if stripped_line.startswith('[') and stripped_line.endswith(']'):
                        current_section = stripped_line
                        sections[current_section] = []
                    elif not stripped_line:
                        continue
                    elif current_section is not None:
                        sections[current_section].append(line.rstrip())
        except FileNotFoundError:
            return None
        return sections

    def _write_ordered_dict_to_ini(self, sections, ini_file_path):
        with open(ini_file_path, 'w', encoding='utf-8') as f:
            for section_name, lines in sections.items():
                f.write(f"{section_name}\n")
                for line in lines:
                    f.write(f"{line}\n")
                f.write("\n")

    def define_swapkeys_in_sections(self, sections, keys_to_define):
        if not keys_to_define: return
        if '[Constants]' not in sections:
            new_sections = OrderedDict([('[Constants]', [])])
            new_sections.update(sections)
            sections.clear()
            sections.update(new_sections)
        constants_lines = sections['[Constants]']
        existing_definitions = "".join(constants_lines)
        for key in sorted(list(keys_to_define)):
            if key not in existing_definitions:
                definition = f"global persist {key} = 0"
                constants_lines.append(definition)

    def _workspace_source_paths_for_materials(self, obj):
        """材质名 → 工作空间里该材质原贴图的路径。

        优先采用槽位记录中的有效 DDS。旧路径失效时，按物体前缀和材质类型查工作空间。
        """
        mapping = {}
        if obj is None:
            return mapping
        try:
            slots = self._collect_modimp_texture_slots(obj)
        except Exception:
            slots = {}
        for slot_info in slots.values():
            source_path = str(slot_info.get("source_path", "") or "").strip()
            if not is_dds_file(source_path):
                continue
            for material in self._find_workspace_slot_materials(obj, slot_info):
                mapping.setdefault(str(getattr(material, "name", "") or ""), source_path)

        # 手动物体或旧工程可能没有 modimp_texture_slots，但物体名仍保留完整
        # 的 LOD/DrawIB 前缀。此时直接按前缀查工作空间原始 DDS，避免退回
        # 按贴图类型写死的格式（典型：LightMap/MaterialMap 的 BC6H 被写成 BC7）。
        try:
            from ..common.object_prefix_helper import ObjectPrefixHelper
            from ..common.workspace_helper import WorkSpaceHelper

            prefix_info = ObjectPrefixHelper.extract_prefix_info(getattr(obj, "name", ""))
            if prefix_info:
                prefix_parts = ObjectPrefixHelper.parse_prefix_parts(prefix_info[0])
                workspace_unique_str = str(prefix_parts.get("unique_str", "") or "").strip()
                if workspace_unique_str:
                    fallback_by_type = {}
                    for material_slot in getattr(obj, "material_slots", []):
                        material = getattr(material_slot, "material", None)
                        material_name = str(getattr(material, "name", "") or "")
                        if not material_name.strip() or material_name in mapping:
                            continue
                        texture_type = material_name.split("_", 1)[0].strip()
                        if texture_type not in fallback_by_type:
                            fallback_by_type[texture_type] = WorkSpaceHelper.find_submesh_texture_source(
                                workspace_unique_str, texture_type
                            )
                        source_path = fallback_by_type[texture_type]
                        if source_path:
                            mapping[material_name] = source_path
        except Exception:
            pass
        return mapping


    def _order_materials_by_switch_group(self, materials, group_key):
        """按切换组扫描时的档位顺序排列材质（与面板/热键看到的档位一致）。

        导出时 ``find_matching_materials`` 按材质槽顺序返回，而扫描生成的切换组
        ``bindings`` 是排序后的材质名列表；两者顺序不同会让「第 N 档」对不上用户配置
        的第 N 档（切档显示另一档的贴图）。拿不到顺序时保持原样。
        """
        order_map = getattr(self, "_material_group_order", None) or {}
        order = order_map.get(group_key)
        if not order:
            return list(materials)
        by_name = {
            str(getattr(material, "name", "") or ""): material for material in materials
        }
        ordered = [by_name[name] for name in order if name in by_name]
        seen = set(order)
        ordered.extend(
            material
            for material in materials
            if str(getattr(material, "name", "") or "") not in seen
        )
        return ordered

    @staticmethod
    def _best_matching_switch_group(mat_names_tuple, material_group_to_swapkey):
        """材质集合与扫描时 bindings 不完全一致时，找交集最大的已有切换组。"""
        wanted = set(mat_names_tuple)
        best_key = None
        best_hit = 0
        for key in material_group_to_swapkey:
            hit = len(wanted & set(key))
            if hit > best_hit:
                best_key = key
                best_hit = hit
        return best_key

    @staticmethod
    def _parse_switch_key_parts(value):
        """``$swapkey150`` -> ``("$swapkey", 150)``（非贪婪，前缀不能吃掉数字）。"""
        match = re.match(r"^(\$\w+?)(\d+)$", str(value or "").strip())
        if not match:
            return str(value or "").strip() or "$swapkey", 0
        return match.group(1), int(match.group(2))

    def _next_free_switch_key(self, swap_key_prefix, next_swap_key_num):
        """新建切换变量时避开本节点与同蓝图其它切换节点已占用的编号。"""
        used = set()
        try:
            tree = getattr(self, "id_data", None)
            if tree is not None:
                for node in getattr(tree, "nodes", []) or []:
                    containers = []
                    for item in getattr(node, "target_items", []) or []:
                        containers.extend(list(getattr(item, "switch_groups", []) or []))
                    containers.extend(list(getattr(node, "global_switch_groups", []) or []))
                    for group in containers:
                        _p, number = self._parse_switch_key_parts(
                            getattr(group, "switch_variable", "")
                        )
                        if number > 0:
                            used.add(number)
        except Exception:
            pass
        number = int(next_swap_key_num or 0)
        while number in used:
            number += 1
        return swap_key_prefix, number

    @staticmethod
    def _glow_brightness_line(material_name, param_name):
        match = _GLOW_BRIGHTNESS_RE.match(material_name)
        if param_name.casefold() == _EFMITTL_GLOW_PARAM.casefold():
            variable = _EFMITTL_GLOW_BRIGHTNESS
        elif match or GlobalConfig.logic_name == LogicName.EFMI:
            variable = fx_namespace.current_profile().param("brightness")
        else:
            return ""
        return f"{variable} = {match[1] if match else '1'}"

    def generate_material_lines(self, matching_materials, param_name, texture_type, obj,
                                texture_folder, all_sections,
                                object_to_diffuse_swapkey, material_group_to_swapkey,
                                swap_key_prefix, next_swap_key_num, used_swap_keys,
                                resource_name_provider=None, alpha_line_provider=None,
                                slot_info=None):
        generated_lines = []
        # 细分进度：本批次要处理 len(matching_materials) 张贴图（下面每张都会进
        # ``create_resource_entry`` 上报一次），先累加进显示用的 total。
        self._plan_texture_progress(len(matching_materials or []))
        is_glow = texture_type.casefold() == "glowmap"
        # 材质名 → 工作空间里该材质原贴图的路径：导出格式照抄这份原贴图的 DDS 头。
        workspace_source_by_material = self._workspace_source_paths_for_materials(obj)

        if len(matching_materials) == 1:
            material = matching_materials[0]
            resource_name = resource_name_provider(material, 0) if resource_name_provider else None
            new_line = self.create_resource_entry(
                material,
                param_name,
                texture_folder,
                all_sections,
                resource_name_override=resource_name,
                workspace_source_path=workspace_source_by_material.get(str(getattr(material, "name", "") or "")),
                dedup_group=f"{getattr(obj, 'name', '') or ''}|{texture_type}|single",
                obj=obj,
                slot_info=slot_info,
                binding_mode=getattr(self, "_active_binding_mode", "FIXED"),
            )
            if new_line:
                if is_glow and (brightness_line := self._glow_brightness_line(material.name, param_name)):
                    generated_lines.append(brightness_line)
                generated_lines.append(new_line)

        elif len(matching_materials) > 1:
            current_swap_variable = None
            mat_names_tuple = tuple(sorted([mat.name for mat in matching_materials]))
            ordered_materials = self._order_materials_by_switch_group(
                matching_materials, mat_names_tuple
            )
            if texture_type != 'DiffuseMap' and obj.name in object_to_diffuse_swapkey:
                current_swap_variable = object_to_diffuse_swapkey[obj.name]
            else:
                if mat_names_tuple not in material_group_to_swapkey:
                    # 用户改过材质槽时，材质集合与扫描时的 bindings 不再完全一致：
                    # 按「材质名交集最大」复用已有切换组，避免新建一个变量把同一组
                    # 拆成两个（实机：身体出现 $swapkey15152，切换时该槽位不跟组走）。
                    matched_key = self._best_matching_switch_group(
                        mat_names_tuple, material_group_to_swapkey
                    )
                    if matched_key is None:
                        swap_key_prefix, next_swap_key_num = self._next_free_switch_key(
                            swap_key_prefix, next_swap_key_num
                        )
                        new_swap_key = f"{swap_key_prefix}{next_swap_key_num}"
                        material_group_to_swapkey[mat_names_tuple] = new_swap_key
                        next_swap_key_num += 1
                    else:
                        new_swap_key = material_group_to_swapkey[matched_key]
                else:
                    new_swap_key = material_group_to_swapkey[mat_names_tuple]
                current_swap_variable = new_swap_key

                if texture_type == 'DiffuseMap':
                    object_to_diffuse_swapkey[obj.name] = current_swap_variable

            used_swap_keys.add(current_swap_variable)
            marker_namespace = _matswitch_marker_identity(self)

            generated_lines.append(f"; {texture_type} 材质切换 (组: {current_swap_variable})")
            for index, material in enumerate(ordered_materials):
                resource_name = resource_name_provider(material, index) if resource_name_provider else None
                new_line = self.create_resource_entry(
                    material,
                    param_name,
                    texture_folder,
                    all_sections,
                    resource_name_override=resource_name,
                    workspace_source_path=workspace_source_by_material.get(str(getattr(material, "name", "") or "")),
                    # 同一切换组的不同档位是刻意变体（脸妆/服装微调）：联合去重不得把它们
                    # 合并成同一张图，否则切档看起来"没反应"。
                    dedup_group=f"{getattr(obj, 'name', '') or ''}|{texture_type}|{current_swap_variable}",
                    obj=obj,
                    slot_info=slot_info,
                    binding_mode=getattr(self, "_active_binding_mode", "FIXED"),
                )
                if new_line:
                    # 归属标记：重导出只按这对标记删自己的块（不按变量号猜）。
                    generated_lines.append(_matswitch_marker_line(
                        "begin", marker_namespace, current_swap_variable
                    ))
                    generated_lines.append(f"if {current_swap_variable} == {index}")
                    if is_glow and (brightness_line := self._glow_brightness_line(material.name, param_name)):
                        generated_lines.append("    " + brightness_line)
                    generated_lines.append(f"    {new_line}")
                    # 逐张 alpha 必须写在各自的切档分支里，和贴图引用同一个 if：参数在
                    # Draw 前最后一次赋值生效，写到块级只会让后一个分支的值覆盖前一个
                    # （切档时透明度看起来"没反应"）。单材质没有分支，不走这里。
                    if alpha_line_provider is not None:
                        alpha_line = alpha_line_provider(material)
                        if alpha_line:
                            generated_lines.append(f"    {alpha_line}")
                    generated_lines.append("endif")
                    generated_lines.append(_matswitch_marker_line(
                        "end", marker_namespace, current_swap_variable
                    ))
            generated_lines.append("")

        return generated_lines, next_swap_key_num

    # ── dHash 贴图过滤（Filter）绑定 ──────────────────────────────────────────
    # 开启 GlobalProterties.use_dhash_texture() 且目标部件 binding_mode == "DHASH"
    # 时，不再按固定槽位写 ps-tN，而是写 ``ps-t[Filter_...] = ref Resource...``，
    # 并在 INI 顶层注册 ``[Filter_...]`` 段（match_format + match_dhash）。角色映射、
    # 段名、规范化与段体统一由 common/dhash_metadata.py 提供，这里不自己拼一套。

    @classmethod
    def _dhash_texture_enabled(cls):
        """全局总开关；纯 Python 测试宿主没有 bpy 时按关闭处理（保持旧行为）。"""
        try:
            from ..common.global_properties import GlobalProterties
            if GlobalConfig.logic_name == getattr(LogicName, "APMI", "APMI"):
                return False
            if GlobalConfig.logic_name == LogicName.EFMI and cls._efmi_texture_slot_namespace():
                return False
            return bool(GlobalProterties.use_dhash_texture())
        except Exception:
            return False

    @classmethod
    def _dhash_filter_fields(cls, slot_info):
        """从 slot_info 取规范化后的 ``(dhash, format)``；非法时返回空串。"""
        if not isinstance(slot_info, dict):
            return "", ""
        try:
            from ..common.dhash_metadata import normalize_dhash, normalize_format
        except ImportError:  # tests/ 以 fake 包骨架按文件路径加载本模块时走到
            import importlib.util as _importlib_util
            import os as _os
            import sys as _sys

            _dhash_name = "theherta4_dhash_metadata_for_material"
            _dhash_mod = _sys.modules.get(_dhash_name)
            if _dhash_mod is None:
                _dhash_spec = _importlib_util.spec_from_file_location(
                    _dhash_name,
                    _os.path.join(
                        _os.path.dirname(_os.path.abspath(__file__)),
                        "..", "common", "dhash_metadata.py",
                    ),
                )
                _dhash_mod = _importlib_util.module_from_spec(_dhash_spec)
                _sys.modules[_dhash_name] = _dhash_mod
                _dhash_spec.loader.exec_module(_dhash_mod)
            normalize_dhash = _dhash_mod.normalize_dhash
            normalize_format = _dhash_mod.normalize_format

        dhash = ""
        for key in ("source_dhash", "dhash", "texture_dhash", "SourceDHash", "DHash"):
            dhash = normalize_dhash(slot_info.get(key, ""))
            if dhash:
                break
        if not dhash:
            return "", ""
        fmt = ""
        for key in ("source_format", "format", "texture_format", "SourceFormat"):
            fmt = normalize_format(slot_info.get(key, ""))
            if fmt:
                break
        return (dhash, fmt) if fmt else ("", "")

    @classmethod
    def _dhash_role_for_mark_name(cls, mark_name):
        """DiffuseMap/NormalMap/... → Filter 角色名：统一走共享函数。"""
        try:
            from ..common.dhash_metadata import role_for_mark_name
        except ImportError:  # tests/ fake 包
            import importlib.util as _importlib_util
            import os as _os
            import sys as _sys

            _dhash_name = "theherta4_dhash_metadata_for_material"
            _dhash_mod = _sys.modules.get(_dhash_name)
            if _dhash_mod is None:
                _dhash_spec = _importlib_util.spec_from_file_location(
                    _dhash_name,
                    _os.path.join(
                        _os.path.dirname(_os.path.abspath(__file__)),
                        "..", "common", "dhash_metadata.py",
                    ),
                )
                _dhash_mod = _importlib_util.module_from_spec(_dhash_spec)
                _sys.modules[_dhash_name] = _dhash_mod
                _dhash_spec.loader.exec_module(_dhash_mod)
            role_for_mark_name = _dhash_mod.role_for_mark_name
        return role_for_mark_name(mark_name)

    @staticmethod
    def _dhash_token_for(obj, slot_info):
        raw = str(getattr(obj, "name", "") or "").strip()
        if not raw and isinstance(slot_info, dict):
            raw = str(slot_info.get("unique_str", "") or "").strip()
        return raw

    @classmethod
    def _register_dhash_filter_section(cls, all_sections, token, role, fmt, dhash):
        """在 all_sections 顶层注册 ``[Filter_...]``。

        同一份 (format, dhash) 只落一个段：不同物体用同一张贴图时复用已注册的
        Filter 段；同名不同数据用 dhash 前 8 位加后缀消歧，绝不覆盖已有 Filter。
        与 ``ui/universal/efmi.py`` 的 ``_dhash_filter_name`` 同一套命名/去重口径。
        """
        try:
            from ..common.dhash_metadata import (
                filter_name_for,
                filter_name_with_suffix,
                filter_section_lines,
                role_from_filter_name,
            )
        except ImportError:  # tests/ fake 包
            import importlib.util as _importlib_util
            import os as _os
            import sys as _sys

            _dhash_name = "theherta4_dhash_metadata_for_material"
            _dhash_mod = _sys.modules.get(_dhash_name)
            if _dhash_mod is None:
                _dhash_spec = _importlib_util.spec_from_file_location(
                    _dhash_name,
                    _os.path.join(
                        _os.path.dirname(_os.path.abspath(__file__)),
                        "..", "common", "dhash_metadata.py",
                    ),
                )
                _dhash_mod = _importlib_util.module_from_spec(_dhash_spec)
                _sys.modules[_dhash_name] = _dhash_mod
                _dhash_spec.loader.exec_module(_dhash_mod)
            filter_name_for = _dhash_mod.filter_name_for
            filter_name_with_suffix = _dhash_mod.filter_name_with_suffix
            filter_section_lines = _dhash_mod.filter_section_lines
            role_from_filter_name = _dhash_mod.role_from_filter_name

        wanted_lines = [str(line) for line in filter_section_lines(fmt, dhash)]
        wanted_normalized = [line.strip() for line in wanted_lines]
        for section_name, existing in all_sections.items():
            text = str(section_name).strip()
            lowered = text.lower()
            if not (lowered.startswith("[filter_") and text.endswith("]")):
                continue
            # 去重键必须与导出侧一致：(role, fmt, dhash)。同 dhash/format 的
            # Diffuse 与 Material 不能复用同一个 Filter 段。
            if role_from_filter_name(text).casefold() != str(role or "").casefold():
                continue
            if [str(line).strip() for line in existing] == wanted_normalized:
                return text[1:-1]
        name = filter_name_for(token, role)
        existing = all_sections.get("[" + name + "]")
        if existing is not None and [
            str(line).strip() for line in existing
        ] != wanted_normalized:
            suffix = dhash[:8] or "alt"
            name = filter_name_with_suffix(token, role, suffix)
            index = 2
            while True:
                existing = all_sections.get("[" + name + "]")
                if existing is None:
                    break
                if [str(line).strip() for line in existing] == wanted_normalized:
                    return name
                name = filter_name_with_suffix(
                    token, role, suffix + "_" + str(index)
                )
                index += 1
        all_sections["[" + name + "]"] = wanted_lines
        return name

    def _build_dhash_binding_line(self, obj, slot_info, binding_mode, resource_name,
                                  all_sections):
        """DHASH 模式返回按 Filter 选择槽位的材质绑定。"""
        if str(binding_mode or "FIXED").strip().upper() != "DHASH":
            return None
        if not self._dhash_texture_enabled():
            return None
        dhash, fmt = self._dhash_filter_fields(slot_info)
        if not dhash or not fmt:
            return None
        mark_name = slot_info.get("mark_name", "") if isinstance(slot_info, dict) else ""
        role = self._dhash_role_for_mark_name(mark_name)
        token = self._dhash_token_for(obj, slot_info)
        if not role or not token:
            return None
        filter_name = self._register_dhash_filter_section(
            all_sections, token, role, fmt, dhash
        )
        return "ps-t[{}] = {}".format(filter_name, resource_name)

    def create_resource_entry(self, material, param_name, texture_folder, all_sections,
                              resource_name_override=None, workspace_source_path=None,
                              dedup_group=None, obj=None, slot_info=None,
                              binding_mode=None):
        global _material_resource_cache

        # 细分进度：每张材质贴图开始复制/转 DDS 前先刷新状态栏文本。
        # 联合去重模式下这里只登记、不复制/不转换，进度改由落盘阶段统一上报
        # （「贴图落盘 i/total」），否则状态栏会显示并不存在的"转换中"。
        if TextureExportPlan is None or not TextureExportPlan.enabled():
            self._report_texture_progress()

        texture_image = self.get_texture_from_material(material)
        if not texture_image: return None

        # 同内容材质复用同一个 Resource 名称，避免材质后处理把同图资源反复写出。
        material_signature = self._build_material_signature(material)
        resource_name_override = str(resource_name_override or "").strip()
        cache_key = material_signature if not resource_name_override else (material_signature, resource_name_override)
        cached_entry = _material_resource_cache.get(cache_key)

        if cached_entry:
            resource_name = cached_entry.get(
                "resource_name",
                resource_name_override or f"Resource_{self._material_resource_stem(material)}",
            )
            copied_filename = self.copy_texture_file(
                texture_image,
                texture_folder,
                material,
                forced_filename=cached_entry.get("filename"),
                workspace_source_path=workspace_source_path,
                dedup_group=dedup_group,
            )
        else:
            copied_filename = self.copy_texture_file(
                texture_image, texture_folder, material,
                workspace_source_path=workspace_source_path,
                dedup_group=dedup_group,
            )
            resource_name = resource_name_override or f"Resource_{self._material_resource_stem(material)}"
            if copied_filename:
                _material_resource_cache[cache_key] = {
                    "resource_name": resource_name,
                    "filename": copied_filename,
                }

        if not copied_filename: return None
        resource_section_name = f"[{resource_name}]"
        desired_line = f"filename = Textures/{copied_filename}".replace("\\", "/")
        existing_lines = all_sections.get(resource_section_name, [])
        existing_normalized = {
            line.strip().replace("\\", "/")
            for line in existing_lines
        }
        if self.material_to_resource_override or desired_line not in existing_normalized:
            all_sections[resource_section_name] = [desired_line]
        dhash_line = self._build_dhash_binding_line(
            obj, slot_info, binding_mode, resource_name, all_sections
        )
        if dhash_line:
            return dhash_line
        return "{} = {}".format(param_name, resource_name) if not param_name.lower().startswith("resource\\") else "{} = ref {}".format(param_name, resource_name)

    @staticmethod
    def _is_generated_material_line(line: str) -> bool:
        stripped = line.strip()
        if not stripped:
            return False

        generated_prefixes = (
            "Resource\\RabbitFX\\",
            "Resource\\RabbitFx\\",
            "Resource\\ZZMI\\",
            "Resource\\NTEMIFX\\",
            "Resource\\HI3FX\\",
            "ps-t",
            "$\\RabbitFX\\brightness",
            "$\\HI3FX\\brightness",
        )
        generated_exact = {
            "run = CommandList\\RabbitFX\\SetTextures",
            "run = CommandList\\RabbitFx\\SetTextures",
            "run = CommandList\\ZZMI\\SetTextures",
            "run = CommandList\\RabbitFX\\Run",
            "run = CommandList\\NTEMIFX\\Run",
            "run = CommandList\\HI3FX\\Run",
            "run = CommandList\\HI3FX\\Reset",
            fx_namespace.EFMITTL_SET_TEXTURES,
        }
        param_name = stripped.partition("=")[0].strip().casefold()
        return (
            stripped in generated_exact
            or param_name in _EFMITTL_SLOT_ROLES
            or stripped.startswith(generated_prefixes)
            or "材质切换" in stripped
        )

    @staticmethod
    def _should_emit_fx_reset(fx_kinds, next_mesh_fx_kinds) -> bool:
        """当前 mesh 是否需要发射 FX 复位行。

        **恒为 True（2026-09 用户口径）**：每一次绘制都必须自带 FX 复位，因为作者会
        自行调整绘制顺序；"下一个绘制必然重设同名 FX"这个前提在重排后不再成立，
        一旦依赖它就会让上一个 mesh 的 FX 绑定泄漏到不该有的部件上。

        历史上这里做过"下一个 mesh 会重设同名 FX 就跳过复位"的优化（省下每模组
        ~1380 条/帧的 `CommandList\\…\\Run`），已按上述理由撤销；`next_mesh_fx_kinds`
        参数保留以兼容调用点与既有测试。
        """
        return True

    def _find_mesh_block_reset_insert_index(self, lines, mesh_start_index: int) -> int:
        search_end_idx = len(lines)
        for i in range(mesh_start_index + 1, len(lines)):
            if '[mesh:' in lines[i]:
                search_end_idx = i
                break

        draw_idx = -1
        for i in range(mesh_start_index + 1, search_end_idx):
            if 'drawindexed' in lines[i]:
                draw_idx = i
                break

        # 着色器替换模式下 drawindexed 被移到了 run = 引用的段里，
        # 此时用 run = 行作为锚点来确定插入位置。
        if draw_idx == -1:
            run_idx = -1
            for i in range(mesh_start_index + 1, search_end_idx):
                stripped = lines[i].strip()
                if stripped.startswith("run = ") or stripped.startswith("run="):
                    run_idx = i
            if run_idx == -1:
                return -1
            draw_idx = run_idx

        block_depth = 0
        last_endif_idx = -1
        for i in range(mesh_start_index + 1, search_end_idx):
            stripped = lines[i].strip()
            if stripped.startswith("if "):
                block_depth += 1
            elif stripped == "endif":
                if block_depth > 0:
                    block_depth -= 1
                last_endif_idx = i

        if last_endif_idx > draw_idx:
            return last_endif_idx + 1
        return draw_idx + 1

    def _find_matswitch_block_end(self, lines, start_index, namespace, variable,
                                  section_name="", ini_path=""):
        """从 ``@@MATSWITCH:…:begin`` 行起找到配对的 ``end`` 标记，返回 (endif 行号, end 行号)。

        口径：以 end 标记为锚，区间内按 if/endif 嵌套计数校验（if +1 / endif −1，
        最深值不得 < 0，到 end 标记时必须回到 0）。这样既能处理块内嵌套 if，也能
        容忍「块体内被拆成两个同条件 if 段」这种仍然配平的重排。

        找不到 end 标记（扫到段尾）、深度提前变负、区间内又出现本节点/别的节点的
        begin 标记（嵌套或串块）—— 一律抛 :class:`MaterialSwitchMarkerError`
        （点名文件/段/变量），绝不"删一半"。
        """
        depth = 0
        endif_index = None
        for index in range(start_index + 1, len(lines)):
            stripped = str(lines[index]).strip()
            marker = _MATSWITCH_MARKER_RE.match(stripped)
            if marker:
                same_block = (
                    marker.group("ns") == namespace and marker.group("var") == variable
                )
                if marker.group("kind") == "begin":
                    if same_block:
                        # 重排（如 pro 的 if 块拆分）可能把 begin 与 if 头一起复制：
                        # 同一个块出现第二个 begin 仍然属于本节点，继续扫到配对 end。
                        continue
                    raise MaterialSwitchMarkerError(
                        f"标记块内出现别的 begin 标记（{stripped!r}），归属不明",
                        ini_path, section_name, variable,
                    )
                if same_block:
                    if depth != 0:
                        raise MaterialSwitchMarkerError(
                            f"end 标记处 if/endif 未配平（深度 {depth}）",
                            ini_path, section_name, variable,
                        )
                    return endif_index, index
                raise MaterialSwitchMarkerError(
                    f"标记块内出现别的 end 标记（{stripped!r}），归属不明",
                    ini_path, section_name, variable,
                )
            if stripped.startswith("if ") or stripped.startswith("if("):
                depth += 1
            elif stripped == "endif":
                depth -= 1
                if depth < 0:
                    raise MaterialSwitchMarkerError(
                        f"标记块内 endif 多于 if（深度 {depth}）",
                        ini_path, section_name, variable,
                    )
                if depth == 0:
                    endif_index = index

        raise MaterialSwitchMarkerError(
            "标记块扫到段尾仍未找到配对的 end 标记（if/endif 深度未回到 0）",
            ini_path, section_name, variable,
        )

    def _strip_generated_material_lines(self, lines, preserved_ps_slots=None, *,
                                        section_name="", ini_path=""):
        """摘掉**本节点自己写过**的材质切换块：只认成对 ``@@MATSWITCH`` 标记。

        归属不按变量名/编号猜（旧实现按「同前缀 + 编号 ≥ 起始号」），所以作者手写或
        别的节点写的 ``if $swapkeyN == k`` 原样保留；标记块按 if/endif 深度配对整块
        摘除，标记不配平就抛错而不是删半截。
        """
        own_namespace = _matswitch_marker_identity(self)
        cleaned_lines = []
        inside_mesh_block = False
        inside_drag_tear = False
        preserved_ps_slots = {
            str(slot or "").strip().lower()
            for slot in (preserved_ps_slots or [])
            if str(slot or "").strip()
        }

        index = 0
        total = len(lines)
        while index < total:
            line = lines[index]
            stripped = str(line).strip()
            if stripped == _DRAG_TEAR_BEGIN:
                inside_drag_tear = True
            if inside_drag_tear:
                cleaned_lines.append(line)
                inside_drag_tear = stripped != _DRAG_TEAR_END
                index += 1
                continue
            if self.extract_mesh_name(line):
                inside_mesh_block = True
                cleaned_lines.append(line)
                index += 1
                continue

            marker = _MATSWITCH_MARKER_RE.match(stripped)
            if marker:
                namespace = marker.group("ns")
                variable = marker.group("var")
                if marker.group("kind") != "begin":
                    raise MaterialSwitchMarkerError(
                        "出现没有 begin 的 end 标记", ini_path, section_name, variable
                    )
                _endif_index, end_index = self._find_matswitch_block_end(
                    lines, index, namespace, variable, section_name, ini_path
                )
                if namespace != own_namespace:
                    # 别的节点实例（或改名前的自己）的块：整块原样保留，连里面的行也
                    # 不按"生成行"清理，避免把别人的内容削掉。
                    cleaned_lines.extend(lines[index:end_index + 1])
                index = end_index + 1
                continue

            if inside_mesh_block and self._is_generated_material_line(stripped):
                ps_match = re.match(
                    r"^(ps-t(?:\d+|\[[^\]]+\]))\s*=", stripped, re.IGNORECASE
                )
                if ps_match and ps_match.group(1).strip().lower() in preserved_ps_slots:
                    cleaned_lines.append(line)
                    index += 1
                    continue
                index += 1
                continue

            cleaned_lines.append(line)
            index += 1

        return cleaned_lines

    @staticmethod
    def _extract_transparency_value_from_mesh_name(mesh_name):
        match = re.search(r'_透明(\d+(\.\d+)?)', str(mesh_name or ""))
        return match.group(1) if match else None

    @staticmethod
    def _ttl_parse_drawindexed(line):
        # 原生绘制行，以及被本节点注释掉（TTL 已接管）的那一行，都要认：
        # 后者是重导出时唯一还留着的参数来源——块本身不搬走，只把绘制注释掉。
        match = re.match(
            r'^\s*;?\s*(?:\[SSMT TTL 已接管\]\s*)?drawindexed(?:instanced)?\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)',
            str(line or "").strip(),
            re.IGNORECASE,
        )
        if match:
            # TTLib 的调用约定与 drawindexed 一致：
            # _1=index count，_2=first index，_3=first vertex/base vertex。
            # ZZMI RedirectSO 会在正文前保留 3 个 stub 顶点，因此第三项
            # 不能丢弃，否则 TTL 二次绘制会从 base_vertex=0 错读 SO。
            return int(match.group(1)), int(match.group(2)), int(match.group(3))
        return None

    @staticmethod
    def _ttl_group_spans(lines):
        """返回各 TTL 组占用的行号闭区间，供 phase2 跳过组内锚点。"""
        spans = []
        start = None
        marker_prefix = _TTL_GROUP_MARKER.split("{}")[0].strip()
        for index, line in enumerate(lines):
            stripped = str(line).strip()
            if start is None and stripped.startswith(marker_prefix):
                start = index
            elif start is not None and stripped == _TTL_GROUP_END:
                spans.append((start, index))
                start = None
        if start is not None:
            spans.append((start, len(lines) - 1))
        return spans

    @staticmethod
    def _strip_ttl_groups(lines):
        """摘掉上一次导出留在段尾的 TTL 组。

        TTL 组现在跟普通块同处一个段，材质节点每次导出都会重扫这个段；不先摘掉，
        组里的 `; [mesh:]` 锚点就会被当成普通块重写一遍，参数行随之叠加。
        """
        kept = []
        skipping = False
        for line in lines:
            stripped = str(line).strip()
            if stripped.startswith(_TTL_GROUP_MARKER.split("{}")[0].strip()):
                skipping = True
                continue
            if skipping:
                if stripped == _TTL_GROUP_END:
                    skipping = False
                continue
            kept.append(line)
        lines[:] = kept

    @staticmethod
    def _ttl_drag_tear_binding(prefix, sections):
        if not prefix or prefix[-1].strip() != _DRAG_TEAR_END:
            return None

        guard, mask = None, None
        for index in range(len(prefix) - 2, -1, -1):
            line = prefix[index].strip()
            if line == _DRAG_TEAR_BEGIN:
                break
            if match := _DRAG_TEAR_GUARD_RE.fullmatch(line):
                guard = match
            if match := _DRAG_TEAR_MASK_RE.fullmatch(line):
                mask = match[1]
        if guard and mask:
            bind = f"CommandListDragTearTTLBind_{mask}"
            restore = f"CommandListDragTearTTLRestore_{guard[1]}"
            if f"[{bind}]" in sections and f"[{restore}]" in sections:
                return guard[0], bind, restore
        return None

    def _ttl_inline_draws(self, block_lines, param_lines, available_sections):
        """把块里的绘制行就地换成「参数 + TTL 调用」，其余行原样保留。

        TTLib 的捕获走的是 CustomShader，而 3Dmigoto 在执行 CustomShader 前后会把
        ps/vs/混合/深度/光栅/RT 整套备份再还原（CommandList.cpp 的
        RunCustomShaderCommand::run），所以调用留在这一笔绘制原来的位置是安全的：
        同一段里后面的绘制不会被上一次捕获的状态污染，也就不必整组搬到段尾。
        """
        inline = []
        for line in block_lines:
            raw = str(line)
            stripped = raw.strip()
            draw = self._ttl_parse_drawindexed(stripped)
            if draw is None:
                inline.append(line)
                continue
            indent = raw[:len(raw) - len(raw.lstrip())]
            tear_binding = self._ttl_drag_tear_binding(inline, available_sections)
            for param in param_lines:
                inline.append(indent + str(param))
            if tear_binding:
                guard, bind, restore = tear_binding
                inline.extend(indent + line for line in (
                    _DRAG_TEAR_BEGIN, guard, f"\trun = {bind}", "endif", _DRAG_TEAR_END,
                ))
            inline.append("{}${}TTL{}_1 = {}".format(indent, chr(92), chr(92), draw[0]))
            inline.append("{}${}TTL{}_2 = {}".format(indent, chr(92), chr(92), draw[1]))
            inline.append("{}${}TTL{}_3 = {}".format(indent, chr(92), chr(92), draw[2]))
            inline.append("{}run = CommandList{}TTL{}Draw".format(indent, chr(92), chr(92)))
            if tear_binding:
                inline.extend(indent + line for line in (
                    _DRAG_TEAR_BEGIN, guard, f"\trun = {restore}", "endif", _DRAG_TEAR_END,
                ))
        return inline

    def _ttl_material_candidate_filter(self):
        """TTL 链路取物体用的过滤器：只认身上真有 TTLMap 材质的候选。

        不带过滤的解析是「先到先得」：链路分叉出来的空壳副本（没有材质）只要名字排在
        源物体前面就会被选中，TTL / EFMITTL 随即静默跳过。交给过滤器后，解析在过滤
        不过时会继续试下一个候选——也就是反向映射出来的源物体。
        """
        return lambda candidate: bool(self.find_matching_materials(candidate, "TTLMap"))

    def _transparency_node_present(self):
        """处理链所在蓝图（含嵌套）里是否有未禁用的「透明贴图」节点。"""
        tree = getattr(self, "id_data", None)
        visited = set()

        def visit(current):
            if current is None:
                return False
            name = str(getattr(current, "name", "") or "")
            if name and name in visited:
                return False
            if name:
                visited.add(name)
            for node in getattr(current, "nodes", None) or []:
                if bool(getattr(node, "mute", False)):
                    continue
                bl_idname = str(getattr(node, "bl_idname", "") or "")
                if bl_idname == "SSMTNode_Transparency":
                    return True
                if bl_idname == "SSMTNode_Blueprint_Nest":
                    nested = bpy.data.node_groups.get(
                        str(getattr(node, "blueprint_name", "") or "")
                    )
                    if visit(nested):
                        return True
            return False

        return visit(tree)

    def _skip_ttl_for_transparency_node(self):
        # 处理链里存在「透明贴图」节点时，TTL 段整体让位给它接管（主人 2026-11-14 定）：
        # 两套 TTL 写同一组 INI 符号，同时生效会让同一笔绘制被接管两次。
        if not self._transparency_node_present():
            return False
        self.ttl_skipped_reason = "transparency_node_present"
        if not getattr(self, "_ttl_skip_logged", False):
            self._ttl_skip_logged = True
            from ..utils.log_utils import LOG as _LOG
            _LOG.info(
                "ttl_skipped reason=transparency_node_present object="
                + str(getattr(getattr(self, "id_data", None), "name", "") or "")
            )
        return True

    def _process_ttl_sections(self, section_name, lines, all_sections, material_group_to_swapkey,
                              swap_key_prefix, next_swap_key_num, used_swap_keys, texture_folder,
                              *, preserved_tear_sections=()):
        from ..utils.log_utils import LOG as _LOG
        if self._skip_ttl_for_transparency_node():
            return next_swap_key_num
        apmi = GlobalConfig.logic_name == getattr(LogicName, "APMI", "APMI")
        available_sections = all_sections.keys() | preserved_tear_sections
        ttl_core_checked = False
        # 旧版把 TTL 排在段尾；重导出时先摘掉那几组，免得和就地替换叠成两份绘制。
        self._strip_ttl_groups(lines)
        mesh_lines_info = [(i, self.extract_mesh_name(line)) for i, line in enumerate(lines) if self.extract_mesh_name(line)]
        if not mesh_lines_info:
            return next_swap_key_num

        if_stack = []
        if_endif_map = {}
        mesh_cond = {}
        for i, line in enumerate(lines):
            stripped = str(line).strip()
            if re.match(r'^if\s+', stripped, re.IGNORECASE):
                if_stack.append((i, line))
            elif stripped.casefold() == 'endif' and if_stack:
                if_idx, _if_line = if_stack.pop()
                if_endif_map[if_idx] = (i, line)
            mesh_name = self.extract_mesh_name(line)
            if mesh_name:
                mesh_cond[i] = [if_idx for if_idx, _ in if_stack]

        for mesh_index, mesh_name in reversed(mesh_lines_info):
            mesh_alpha = None if apmi else self._extract_transparency_value_from_mesh_name(mesh_name)
            if mesh_alpha is not None:
                mesh_alpha = str(min(1.0, float(mesh_alpha)))
            obj = self.find_object_by_mesh_name(mesh_name, object_filter=self._ttl_material_candidate_filter())
            fx_materials = self.find_matching_materials(obj, "FXMap") if obj is not None else []
            ttl_materials = self.find_matching_materials(obj, "TTLMap") if obj is not None else []
            if fx_materials and ttl_materials:
                _LOG.warning(f"      TTL: 跳过 '{mesh_name}'（同一物体不能同时启用 FX 与 TTL）")
                continue
            if not ttl_materials and mesh_alpha is None:
                continue

            # 块的范围：本 mesh 注释到下一个 mesh 注释之间；若这个块落在 if 分支里，
            # 到所属 if 的 endif 为止（不然会把段级的条件结构切碎）。
            cond_if_indexes = mesh_cond.get(mesh_index, [])
            innermost_endif = None
            if cond_if_indexes:
                innermost_endif = if_endif_map.get(cond_if_indexes[-1], (None, None))[0]
            block_start = mesh_index
            block_end = len(lines)
            for i in range(mesh_index + 1, len(lines)):
                if self.extract_mesh_name(lines[i]):
                    block_end = i
                    break
            if innermost_endif is not None and innermost_endif < block_end:
                block_end = innermost_endif
            block_lines = lines[block_start:block_end]

            # 已有库调用只同步物体名指定的层级与透明度。
            if any(str(bl).strip().casefold() == _TTL_CALL_LINE.casefold() for bl in block_lines):
                if not apmi:
                    layer_index, weight = self._ttl_layer_settings_for_mesh(mesh_name, obj)
                    lines[block_start:block_end] = self._ttl_update_existing_layers(
                        block_lines, layer_index, opacity=self._ttl_apply_weight(mesh_alpha, weight))
                continue
            if not any(self._ttl_parse_drawindexed(str(bl).strip()) is not None for bl in block_lines):
                _LOG.info(f"      TTL: 跳过 '{mesh_name}'（块内无 drawindexed）")
                continue

            if apmi and not ttl_core_checked:
                from ..common.ini_variable_validator import find_runtime_ini
                from ..common.ttl_protocol import require_apmi_ttl_core

                require_apmi_ttl_core(find_runtime_ini(
                    all_sections.get("_config_path", ""), GlobalConfig.current_game_migoto_folder,
                ))
                ttl_core_checked = True

            # 一个物体的所有 TTLMap 共用物体名指定的层号和权重。
            layer_index, layer_weight = self._ttl_layer_settings_for_mesh(mesh_name, obj)
            if apmi and layer_index not in (None, 0):
                raise ValueError(f"APMI：{mesh_name} 的 TTL 目前支持第 0 层，请移除或调整 TTL 层号。")

            # 参数紧贴调用写、落在同一个分支里：TTLib 每笔 Draw 结尾会把 alpha /
            # mask_channel / mask_invert / 遮罩 / _1.._3 全部复位，所以下一个块必须
            # 自己重新交一遍，参数也就不能提到块外。
            param_lines = []
            # 物体名指定常量时仍绑定 TTLMap，由 TTLib 将遮罩覆盖率乘以该常量。
            per_texture_alpha = mesh_alpha is None and any(
                self._ttl_material_has_alpha_token(m) for m in ttl_materials)
            alpha_line_provider = None
            if per_texture_alpha and len(ttl_materials) > 1:
                def alpha_line_provider(material):
                    alpha_text = self._ttl_alpha_for_material(material)
                    alpha_text = self._ttl_apply_weight(alpha_text, layer_weight)
                    alpha_var = self._ttl_ensure_alpha_variable(alpha_text, all_sections)
                    return "${}TTL{}alpha = {}".format(chr(92), chr(92), alpha_var)
            if ttl_materials:
                ttl_ref_lines, next_swap_key_num = self.generate_material_lines(
                    ttl_materials, r"Resource\TTL\TransparencyTex", "TTLMap", obj, texture_folder, all_sections,
                    {}, material_group_to_swapkey, swap_key_prefix, next_swap_key_num, used_swap_keys,
                    alpha_line_provider=alpha_line_provider)
            else:
                ttl_ref_lines = [r"Resource\TTL\TransparencyTex = null"]
            if apmi and not any(line.strip().startswith(r"Resource\TTL\TransparencyTex =") for line in ttl_ref_lines):
                raise ValueError(f"APMI：无法导出 {mesh_name} 的 TTLMap，请检查材质的贴图文件。")
            param_lines.extend(ttl_ref_lines)
            param_lines.append("${}TTL{}mask_channel = 3".format(chr(92), chr(92)))
            param_lines.append(_TTL_MASK_INVERT_LINE)
            if mesh_alpha is not None:
                opacity = self._ttl_apply_weight(mesh_alpha, layer_weight)
                param_lines.append(r"$\TTL\alpha = " + opacity)
            elif alpha_line_provider is None:
                alpha_value = self._ttl_alpha_for_material(ttl_materials[0])
                alpha_value = self._ttl_apply_weight(alpha_value, layer_weight)
                alpha_var = self._ttl_ensure_alpha_variable(alpha_value, all_sections)
                param_lines.append("${}TTL{}alpha = {}".format(chr(92), chr(92), alpha_var))
            if layer_index is not None and not apmi:
                param_lines.append("${}TTL{}layer_index = {}".format(chr(92), chr(92), layer_index))
            param_lines.append("${}TTL{}V = {}".format(chr(92), chr(92), _TTL_DEFAULT_BRIGHTNESS))

            # 就地替换：块位置、mesh 注释、贴图绑定、if 结构都不动，只把这一笔绘制
            # 换成库调用。重导出时块照旧被这张节点认领；拖拽节点的 vb0 换绑也天然
            # 作用在同一段上（命令列表内部的换绑不会传给嵌套的 run）。
            lines[block_start:block_end] = self._ttl_inline_draws(block_lines, param_lines, available_sections)

        return next_swap_key_num

    @staticmethod
    def _ttl_normalize_alpha(alpha_value):
        try:
            return str(float(str(alpha_value)))
        except (TypeError, ValueError):
            return str(alpha_value)

    @classmethod
    def _ttl_layer_token_from_name(cls, name):
        """物体名后缀 ``_TTL层N`` → ``(layer_index, warning)``。

        没有后缀返回 ``(None, None)``；有后缀时必须是 ``0.._TTL_LAYER_MAX_INDEX``
        的整数，否则抛 ``ValueError``（不夹到上限、不回退第 0 层）。合法时返回
        ``(该整数, None)``——第二个元素仅为兼容旧签名保留，层号不再产生告警文本。
        """
        raw_name = str(name or "")
        match = _TTL_LAYER_SUFFIX_RE.search(raw_name)
        if not match:
            return None, None
        token = match.group(1).strip()

        def _invalid(reason):
            return ValueError(
                f"TTL 层级：物体名 '{raw_name}' 的后缀 '_TTL层{token}' {reason}；"
                f"写的值是 '{token}'，合法范围是 0..{_TTL_LAYER_MAX_INDEX} 的整数；"
                f"请改成 0..{_TTL_LAYER_MAX_INDEX} 或删掉后缀"
            )

        if not re.fullmatch(r'[+-]?\d+', token):
            raise _invalid("不是整数")
        value = int(token)
        if not 0 <= value <= _TTL_LAYER_MAX_INDEX:
            raise _invalid("超出范围")
        return value, None

    @classmethod
    def _ttl_weight_token_from_name(cls, name):
        """物体名后缀 ``_TTL权重W`` → ``(weight, warning)``。

        没有后缀返回 ``(None, None)``；合法 ``0..1`` 小数（逗号也当小数点）返回
        float，非法/越界返回 1.0 并带一条告警文本。
        """
        raw_name = str(name or "")
        match = _TTL_WEIGHT_SUFFIX_RE.search(raw_name)
        if not match:
            return None, None
        token = match.group(1).strip()

        def _ignored_warning(reason):
            return (
                f"TTL 层权重：物体名 '{raw_name}' 的后缀 '_TTL权重{token}' {reason}，"
                "要求 0~1 的小数；已按 1.0 处理"
            )

        if not re.fullmatch(r'[+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)', token):
            return 1.0, _ignored_warning("不是数字")
        try:
            value = float(token.replace(",", "."))
        except (TypeError, ValueError):
            return 1.0, _ignored_warning("不是数字")
        if not 0.0 <= value <= 1.0:
            return 1.0, _ignored_warning("超出范围")
        return value, None

    def _ttl_layer_settings_for_mesh(self, mesh_name, obj=None):
        """物体名指定的 ``(layer_index, weight)``，缺省 ``(None, 1.0)``。

        层与权重是**物体级**属性：一个物体多张 TTLMap 材质共用同一组值。先看 mesh
        锚点名（导出产物里就是物体名），没有再退回 ``obj.name``；两边都有时以 mesh
        锚点为准。层号非法/越界抛 ``ValueError``，不在这里捕获（导出失败）；权重的
        告警在这里统一写一次日志。
        """
        from ..utils.log_utils import LOG as _LOG

        names = [str(mesh_name or "")]
        obj_name = str(getattr(obj, "name", "") or "")
        if obj_name and obj_name not in names:
            names.append(obj_name)

        layer_index, weight = None, 1.0
        found_layer = found_weight = False
        warnings = []
        for name in names:
            if not name:
                continue
            if not found_layer:
                # 层号解析失败会抛 ValueError，由调用点冒泡（导出失败）。
                parsed, _warning = self._ttl_layer_token_from_name(name)
                if parsed is not None:
                    layer_index, found_layer = parsed, True
            if not found_weight:
                parsed, warning = self._ttl_weight_token_from_name(name)
                if parsed is not None:
                    weight, found_weight = parsed, True
                    if warning:
                        warnings.append(warning)
            if found_layer and found_weight:
                break
        for warning in warnings:
            _LOG.warning(f"      TTL: {warning}")
        return layer_index, weight

    def _ttl_update_existing_layers(self, block_lines, layer_index, *, opacity=None):
        """同步已有调用的层号与物体透明度，绘制参数保持紧邻调用。"""
        layer_re = re.compile(r"^(\s*)\$\\TTL\\layer_index\s*=", re.IGNORECASE)
        alpha_re = re.compile(r"^(\s*)\$\\TTL\\alpha\s*=", re.IGNORECASE)
        arg_re = re.compile(r"^\$\\TTL\\_[123]\s*=", re.IGNORECASE)
        result = []
        has_layer = False
        for line in block_lines:
            stripped = str(line).strip()
            if opacity is not None and (match := alpha_re.match(str(line))):
                result.append(match[1] + r"$\TTL\alpha = " + opacity)
                continue
            if re.match(r";\s*auto-layer:", stripped, re.IGNORECASE):
                continue
            match = layer_re.match(str(line))
            if match:
                if layer_index is not None:
                    value, separator, comment = str(line)[match.end():].partition(";")
                    if value.strip() == str(layer_index):
                        result.append(line)
                    else:
                        assignment = match[1] + r"$\TTL\layer_index = " + str(layer_index)
                        result.append(assignment + (" ;" + comment if separator else ""))
                    has_layer = True
                continue
            if stripped.casefold() == _TTL_CALL_LINE.casefold():
                if layer_index is not None and not has_layer:
                    start = len(result)
                    while start:
                        previous = str(result[start - 1]).strip()
                        if self.extract_mesh_name(result[start - 1]):
                            break
                        if not previous or previous.startswith(";") or arg_re.match(previous):
                            start -= 1
                        else:
                            break
                    indent = str(line)[:len(str(line)) - len(str(line).lstrip())]
                    result.insert(start, indent + r"$\TTL\layer_index = " + str(layer_index))
                has_layer = False
            result.append(line)
        return result


    @classmethod
    def _ttl_apply_weight(cls, alpha_text, weight):
        """层权重 C：``alpha × W``，W 为 1.0 时原样返回（保证默认产物逐字节不变）。"""
        try:
            if float(weight) == 1.0:
                return alpha_text
            weighted = float(str(alpha_text)) * float(weight)
        except (TypeError, ValueError):
            return alpha_text
        return cls._ttl_normalize_alpha(round(weighted, 6))

    @classmethod
    def _ttl_alpha_token_from_material_name(cls, material_name):
        """从 ``TTLMap_<数值>_<原贴图名>`` 材质名里取这一张的 TTL 透明度。

        返回 ``(alpha_text, warning)``：

        - ``alpha_text`` 是 ``str(float(...))`` 形式（和 [Constants] 里写的值一致），
          没有数值 token / token 不合法时为 None；
        - ``warning`` 是给日志的单行中文提示，合法或「本来就不是数值」时为 None。

        只有**数值形态**的第二段才算想写数值，三种写法：小数（``0.75`` / ``0,5``，
        逗号当小数点）、0/1 特例（``1`` / ``1.0`` / ``0``）、以及 ``%`` 结尾（写错，
        按「百分比不支持」告警）。其余一律当普通材质名，**不告警也不剥**——
        ``TTLMap_2009f0d6-1356-0`` 这种 UUID / 贴图编号、``TTLMap_12345``、
        ``TTLMap_abc_衣服``、``TTLMap_0.75x`` 都不会被误判成参数。
        """
        name = str(material_name or "").strip()
        prefix = "TTLMap_"
        if name[:len(prefix)].lower() != prefix.lower():
            return None, None

        token, _separator, _tail = name[len(prefix):].partition("_")
        if not token:
            return None, None

        is_decimal = re.fullmatch(r'[+-]?\d+[.,]\d+', token) is not None
        is_unit = re.fullmatch(r'[+-]?(?:0|1)(?:[.,]0+)?', token) is not None
        is_percent = token.endswith("%")
        if not (is_decimal or is_unit or is_percent):
            # 普通材质名（TTLMap_衣服 / TTLMap_2009f0d6-1356-0），不是想写数字。
            return None, None

        def _ignored_warning(reason):
            return (
                f"TTL 透明度：材质名 '{name}' 的第二段 '{token}' {reason}，"
                f"要求 0~1 的小数；已忽略，按原行为"
            )

        if is_percent:
            return None, _ignored_warning("写成了百分比")

        alpha_text = token.replace(",", ".")
        try:
            value = float(alpha_text)
        except (TypeError, ValueError):
            return None, _ignored_warning("不是数字")

        if not 0.0 <= value <= 1.0:
            return None, _ignored_warning("超出 0~1 范围")

        return cls._ttl_normalize_alpha(alpha_text), None

    @classmethod
    def _ttl_strip_alpha_token_from_material_name(cls, name):
        """去掉 TTLMap 材质名里**合法**的透明度 token 及其后的下划线。

        ``TTLMap_0.75_衣服`` -> ``TTLMap_衣服``。只对 ``TTLMap_`` 前缀生效，
        token 不合法 / 不存在（含 ``TTLMap_0.75`` 这种没有原名的写法）时原样返回。
        """
        raw_name = str(name or "")
        stripped = raw_name.strip()
        prefix = "TTLMap_"
        if stripped[:len(prefix)].lower() != prefix.lower():
            return name

        token, separator, tail = stripped[len(prefix):].partition("_")
        if not token or not separator or not tail:
            return name

        alpha_text, _warning = cls._ttl_alpha_token_from_material_name(stripped)
        if alpha_text is None:
            return name
        # 前缀按原样保留（大小写不动），只摘掉 token 与紧随的下划线。
        return f"{stripped[:len(prefix)]}{tail}"

    @classmethod
    def _ttl_alpha_for_material(cls, material):
        """这一张 TTLMap 材质的 TTL 透明度文本：材质名 token，没有就 1.0。

        非法 token（越界 / 百分比等）忽略并告警，按 ``"1.0"`` 处理。
        """
        material_name = str(getattr(material, "name", "") or "").strip()
        alpha_text, warning = cls._ttl_alpha_token_from_material_name(material_name)
        if warning:
            from ..utils.log_utils import LOG as _LOG

            _LOG.warning(f"      TTL: {warning}")
        if alpha_text is not None:
            return alpha_text
        return "1.0"

    @classmethod
    def _ttl_material_has_alpha_token(cls, material):
        """材质名里有没有**合法**的逐张透明度 token（下游据此决定走哪条分支）。"""
        alpha_text, _warning = cls._ttl_alpha_token_from_material_name(
            str(getattr(material, "name", "") or "")
        )
        return alpha_text is not None

    @classmethod
    def _ttl_alpha_var_name(cls, alpha_value):
        normalized = cls._ttl_normalize_alpha(alpha_value)
        token = normalized.replace(".", "_")
        return f"$TTLAlpha{token}", normalized

    def _ttl_ensure_alpha_variable(self, alpha_value, all_sections):
        var_name, normalized = self._ttl_alpha_var_name(alpha_value)
        constants_key = '[Constants]'
        if constants_key not in all_sections:
            all_sections[constants_key] = []
        definition = f"global {var_name} = {normalized}"
        existing = {str(line).strip() for line in all_sections[constants_key]}
        if definition not in existing:
            all_sections[constants_key].append(definition)
        return var_name

    @staticmethod
    def _efmi_ttl_library_present():
        """历史兼容保留：不再检测库文件存在，直接放行。"""
        return True

    @classmethod
    def _efmi_ttl_draw_args(cls, draw_args):
        """把 ``drawindexed(instanced)`` 的参数拆成 EFMITTL 要的 ``(count, first)``。

        库自己写死了 ``drawindexed = $count, $first, 0``，所以交接有三个前提，任何
        一条不满足就返回 None（宁可保持原来的不透明绘制，也不画错）：

        - 第三个数（base vertex）必须是 0，库没有 base vertex 的位置；
        - 实例数必须是 1：库只画一个实例，而 EFMI 的实例绘制会被拆成每次一个实例
          的回调，mod 里那句 ``INSTANCE_COUNT`` 就是这种形态；
        - count / first 必须是数字。
        """
        fields = [field.strip() for field in str(draw_args or "").split(",")]
        if len(fields) not in (3, 4, 5):
            return None
        if len(fields) == 3:
            # drawindexed = count, first_index, base_vertex：实例数按 1 处理。
            count, first, base_vertex = fields
            instances = "1"
        else:
            # drawindexedinstanced = count, instances, first_index, base_vertex[, first_instance]
            count, instances, first, base_vertex = fields[:4]
        if not count or not first:
            return None
        if base_vertex not in ("0", ""):
            return None
        if instances.casefold() not in _EFMITTL_SINGLE_INSTANCE_TOKENS:
            return None
        if not count.isdigit() or not first.isdigit():
            return None
        return count, first

    @staticmethod
    def _efmi_ttl_refresh_mask_invert(lines):
        """把已有 EFMI 块里的旧 ``mask_invert`` 同步到当前常量。

        88ecd04 生成的是 ``= 1``；重导时段里已经有库调用，不能整段跳过，否则
        老工程仍留着反相值。只改这一行（重复行只留第一条），参数顺序与其它
        行不动；极老的块没有这一行时补在 ``count`` / ``Draw`` 之前。
        """
        pattern = re.compile(
            r'^(\s*)\$\\EFMITTL\\mask_invert\s*=\s*[^;\s]+',
            re.IGNORECASE,
        )
        first = None
        index = 0
        while index < len(lines):
            match = pattern.match(str(lines[index]))
            if not match:
                index += 1
                continue
            if first is None:
                lines[index] = match.group(1) + _EFMITTL_MASK_INVERT_LINE
                first = index
                index += 1
            else:
                del lines[index]
        if first is not None:
            return

        insert_at = len(lines)
        for index, line in enumerate(lines):
            if re.match(r'^\s*\$\\EFMITTL\\count\s*=', str(line), re.IGNORECASE):
                insert_at = index
                break
        else:
            for index, line in enumerate(lines):
                if _EFMITTL_DRAW_LINE.casefold() in str(line).casefold():
                    insert_at = index
                    break
        indent_match = re.match(r'^(\s*)', str(lines[insert_at])) if insert_at < len(lines) else None
        indent = indent_match.group(1) if indent_match else ''
        lines.insert(insert_at, indent + _EFMITTL_MASK_INVERT_LINE)

    @staticmethod
    def _efmi_texture_slot_namespace():
        try:
            from ..common.global_properties import GlobalProterties
            select_namespace = getattr(GlobalProterties, "efmi_texture_slot_namespace", None)
            if select_namespace is not None:
                return select_namespace()
            return "RabbitFx" if GlobalProterties.use_rabbitfx_slot() else ""
        except (ImportError, AttributeError):
            return ""

    @staticmethod
    def _strip_efmi_material_snapshots(lines):
        # These small blocks own only snapshots/restores, never user draw logic.
        kept = []
        inside = False
        for line in lines:
            marker = str(line).strip()
            if marker == '; EFMI material snapshot begin':
                inside = True
            elif marker == '; EFMI material snapshot end':
                inside = False
            elif not inside:
                kept.append(line)
        lines[:] = kept

    @staticmethod
    def _efmi_rabbit_material_snapshot(section_name, mesh_name, all_sections):
        # Preserve both the semantic aliases and their real shader slots. Restoring
        # just aliases leaves t70-t72 pointing at the last custom mesh's textures.
        bindings = list(fx_namespace.efmi_texture_slots('RabbitFx').values())
        bindings += ['ps-t70', 'ps-t71', 'ps-t72']
        key = hashlib.sha1(f'{section_name}:{mesh_name}'.encode('utf8')).hexdigest()[:16]
        before = ['; EFMI material snapshot begin']
        after = ['; EFMI material snapshot begin']
        for index, binding in enumerate(bindings):
            resource = f'ResourceEFMIMaterialSaved_{key}_{index}'
            all_sections.setdefault(f'[{resource}]', [])
            before.append(f'{resource} = ref {binding}')
            after.append(f'{binding} = ref {resource}')
        before.append('; EFMI material snapshot end')
        after.append('; EFMI material snapshot end')
        return before, after

    @staticmethod
    def _efmi_material_restore_index(lines, mesh_start_index):
        # Stay inside the condition containing the mesh anchor. Inserting after
        # an outer endif would restore an uninitialized/stale snapshot when the
        # entire mesh is disabled. Close only conditions opened after the anchor.
        depth = 0
        restore_at = -1
        for index in range(mesh_start_index + 1, len(lines)):
            line = str(lines[index]).strip()
            if '[mesh:' in line:
                break
            if depth == 0 and (line == 'endif' or line == 'else' or line.startswith('else if ')):
                break
            if line.startswith('if ') or line.startswith('if('):
                depth += 1
            elif line == 'endif':
                depth -= 1
                if restore_at != -1:
                    restore_at = index + 1
            elif line.startswith(('drawindexed', 'run =', 'run=')):
                restore_at = index + 1
        return restore_at

    @staticmethod
    def _strip_efmi_glow_blocks(lines):
        """重导时只摘掉自己的标记块，不碰 TTL/材质参数。"""
        kept = []
        inside = False
        for line in lines:
            text = str(line).strip()
            if text == _EFMITTL_GLOW_BEGIN:
                inside = True
                continue
            if text == _EFMITTL_GLOW_END:
                inside = False
                continue
            if not inside:
                kept.append(line)
        lines[:] = kept

    def _ensure_efmi_glow_in_section(self, lines):
        """把发光设置和切换分支一起放到当前网格的 EFMITTL 绘制前。"""
        mesh_info = [
            (index, self.extract_mesh_name(line))
            for index, line in enumerate(lines)
            if self.extract_mesh_name(line)
        ]
        for position in range(len(mesh_info) - 1, -1, -1):
            mesh_index, _mesh_name = mesh_info[position]
            start = mesh_index + 1
            end = mesh_info[position + 1][0] if position + 1 < len(mesh_info) else len(lines)
            block = lines[start:end]
            try:
                glow_start = block.index(_EFMITTL_GLOW_BEGIN)
                glow_end = block.index(_EFMITTL_GLOW_END, glow_start + 1) + 1
            except ValueError:
                continue
            glow_lines = block[glow_start:glow_end]
            del lines[start + glow_start:start + glow_end]
            del block[glow_start:glow_end]
            ttl_draw_index = next(
                (i for i, line in enumerate(block)
                 if str(line).strip().casefold() == _EFMITTL_DRAW_LINE.casefold()),
                None,
            )
            if ttl_draw_index is not None:
                count_index = next(
                    (i for i, line in enumerate(block)
                     if str(line).strip().casefold().startswith("$\\efmittl\\count")),
                    None,
                )
                insert_at = count_index if count_index is not None else ttl_draw_index
                indent = re.match(r"\s*", str(block[insert_at]))[0]
                lines[start + insert_at:start + insert_at] = [
                    indent + line if line else line for line in glow_lines
                ]
                continue
            draw_index = next(
                (i for i, line in enumerate(block) if _EFMITTL_DRAW_RE.match(str(line))),
                None,
            )
            if draw_index is None:
                continue
            if any("CommandListEFMIGlowFXRun" in str(line) for line in block):
                continue
            draw_match = _EFMITTL_DRAW_RE.match(str(block[draw_index]))
            draw_args = self._efmi_ttl_draw_args(draw_match.group("args"))
            if not draw_args:
                continue
            count, first = draw_args
            indent = draw_match.group("indent")
            replacement = glow_lines + [
                f"$\\EFMITTL\\count = {count}",
                f"$\\EFMITTL\\first = {first}",
                _EFMITTL_DRAW_LINE,
            ]
            lines[start + draw_index:start + draw_index + 1] = [
                indent + line if line else line for line in replacement
            ]

    def _process_efmi_ttl_sections(self, section_name, lines, all_sections,
                                   material_group_to_swapkey, swap_key_prefix,
                                   next_swap_key_num, used_swap_keys, texture_folder):
        """把带 TTLMap 材质的 mesh 的绘制交给 EFMITTL 库（EFMI 专用）。

        与 ``_process_ttl_sections``（ZZMI）的根本区别：这里不新建段、也不做第二遍
        绘制，只把这一段里那一行 ``drawindexed(instanced)`` 就地换成库的调用约定：

        .. code-block:: ini

            Resource\\EFMITTL\\Mask = ref ResourceTTLMap_Body
            $\\EFMITTL\\mask_channel = 3
            $\\EFMITTL\\mask_invert = 0
            $\\EFMITTL\\count = 59679
            $\\EFMITTL\\first = 0
            run = CommandList\\EFMITTL\\Draw

        所以索引缓冲、顶点缓冲、贴图槽都还是这一笔自己的绑定，不需要搬。
        """
        from ..utils.log_utils import LOG as _LOG
        if any(_EFMITTL_DRAW_LINE.casefold() in str(line).casefold() for line in lines):
            # 这个段已经交给库了：别把参数行叠第二遍，但要把旧版本的方向常量
            # 同步到当前值（88ecd04 生成的是 = 1，EFMITTL 需要 0）。
            self._efmi_ttl_refresh_mask_invert(lines)
            return next_swap_key_num

        mesh_lines_info = [(i, self.extract_mesh_name(line))
                           for i, line in enumerate(lines) if self.extract_mesh_name(line)]
        for mesh_index, mesh_name in reversed(mesh_lines_info):
            obj = self.find_object_by_mesh_name(mesh_name, object_filter=self._ttl_material_candidate_filter())
            if obj is None:
                continue
            ttl_materials = self.find_matching_materials(obj, "TTLMap")
            if not ttl_materials:
                continue
            if self._efmi_texture_slot_namespace() == "RabbitFx" and self.find_matching_materials(obj, "FXMap"):
                # 与 ZZMI 同一条规矩：一个物体不能同时走 FX 与半透明。
                _LOG.warning(f"      EFMI TTL: 跳过 '{mesh_name}'（同一物体不能同时启用 FX 与 TTL）")
                continue

            # 层号/权重只在 ZZMI 的 TTLib 多槽层 + $TTLAlpha 链路上兑现；EFMI 的
            # EFMITTL 没有这两个概念。写了后缀就明确告警一次（而不是静默忽略），
            # 产物本身不写 layer_index、也不乘权重。
            layer_index, layer_weight = self._ttl_layer_settings_for_mesh(mesh_name, obj)
            if (layer_index not in (None, 0) or layer_weight != 1.0) and not getattr(
                self, "_ttl_layer_efmi_warned", False
            ):
                _LOG.warning(
                    f"      EFMI TTL: '{mesh_name}' 写了 _TTL层/_TTL权重，"
                    "但层号与层权重在 EFMI/EFMITTL 链路上不生效；本次忽略"
                )
                self._ttl_layer_efmi_warned = True

            block_end = len(lines)
            for i in range(mesh_index + 1, len(lines)):
                if self.extract_mesh_name(lines[i]):
                    block_end = i
                    break
            draw_index = -1
            draw_match = None
            for i in range(mesh_index + 1, block_end):
                match = _EFMITTL_DRAW_RE.match(str(lines[i]))
                if match:
                    draw_index, draw_match = i, match
                    break
            if draw_index < 0:
                _LOG.info(f"      EFMI TTL: 跳过 '{mesh_name}'（块内无 drawindexed）")
                continue

            draw_args = self._efmi_ttl_draw_args(draw_match.group("args"))
            if draw_args is None:
                _LOG.info(
                    f"      EFMI TTL: 跳过 '{mesh_name}'"
                    f"（{draw_match.group('args').strip()} 不是可交接的单实例绘制）"
                )
                continue
            count, first = draw_args

            # 逐张透明度：材质名带合法 token 且是多材质时，alpha 交给每张自己的切档分支
            # 去写（块级那条会在 Draw 前覆盖分支里的值）。
            per_texture_alpha = any(self._ttl_material_has_alpha_token(m) for m in ttl_materials)
            alpha_line_provider = None
            if per_texture_alpha and len(ttl_materials) > 1:
                def alpha_line_provider(material):
                    alpha_text = self._ttl_alpha_for_material(material)
                    return "$\\EFMITTL\\alpha = {}".format(self._ttl_normalize_alpha(alpha_text))
            mask_lines, next_swap_key_num = self.generate_material_lines(
                ttl_materials, _EFMITTL_MASK_PARAM, "TTLMap", obj, texture_folder, all_sections,
                {}, material_group_to_swapkey, swap_key_prefix, next_swap_key_num, used_swap_keys,
                alpha_line_provider=alpha_line_provider)
            # 材质没有贴图时 generate_material_lines 只回一行注释（多材质还会回一对
            # if/endif），所以「有没有遮罩」按是否真的写出了 = ref 行来判断。
            has_mask = any("= ref " in str(line) for line in mask_lines)
            if alpha_line_provider is not None:
                # 已经写在每个切档分支里，块级不能再写一条。
                alpha_value = None
            elif per_texture_alpha:
                # 单材质带合法 token：写材质 token（这已经是 alpha 的唯一来源）。
                alpha_value = self._ttl_alpha_for_material(ttl_materials[0])
            else:
                # 没有 token 就不写 alpha：库按「有遮罩 ⇒ 1，让遮罩决定」处理。
                # 物体名的 _透明N 不参与——带 TTLMap 的物体走 TTL 段，透明代码那条
                # 链路整段不再生成，这个值也就没有来源。
                alpha_value = None
            if not has_mask and alpha_value is None:
                _LOG.info(
                    f"      EFMI TTL: 跳过 '{mesh_name}'（TTLMap 材质没有贴图，没有遮罩可绑）"
                )
                continue

            ttl_lines = []
            if has_mask:
                ttl_lines.extend(mask_lines)
                ttl_lines.append(_EFMITTL_MASK_CHANNEL_LINE)
                ttl_lines.append(_EFMITTL_MASK_INVERT_LINE)
            if alpha_value is not None:
                # 不写 alpha 时库按「有遮罩 ⇒ 1，让遮罩决定」处理；写了就是整体乘一层。
                ttl_lines.append("$\\EFMITTL\\alpha = {}".format(self._ttl_normalize_alpha(alpha_value)))
            ttl_lines.append("$\\EFMITTL\\count = {}".format(count))
            ttl_lines.append("$\\EFMITTL\\first = {}".format(first))
            ttl_lines.append(_EFMITTL_DRAW_LINE)

            # 原绘制在 if 分支里就要跟着缩进，参数行不能跑到条件块外面去。
            indent = draw_match.group("indent") or ""
            lines[draw_index:draw_index + 1] = [
                indent + str(line) if str(line).strip() else line for line in ttl_lines
            ]
            _LOG.info(
                f"      找到 '{mesh_name}'，EFMI TTL: count={count} first={first}"
                + (f"，遮罩材质: {', '.join(str(m.name) for m in ttl_materials)}" if has_mask else "")
            )
        return next_swap_key_num

    def process_texture_override_section(self, section_name, all_sections,
                                          material_group_to_swapkey, swap_key_prefix=None, next_swap_key_num=None,
                                          used_swap_keys=None, transparency_sections_to_add=None,
                                          *, preserved_tear_sections=()):
        from ..utils.log_utils import LOG as _LOG
        debug_disable_fx_ttl = bool(getattr(self, "debug_disable_fx_ttl", False))
        is_efmi = GlobalConfig.logic_name == LogicName.EFMI
        efmi_slot_namespace = self._efmi_texture_slot_namespace() if is_efmi else ""
        efmi_native_glow = efmi_slot_namespace == "EFMITTL" and not debug_disable_fx_ttl
        # 本次导出用哪一套 FX 命名空间：HIMI → HI3FX，NTEMI → NTEMIFX，其余 → RabbitFX。
        fx_profile = fx_namespace.profile_for_logic(getattr(GlobalConfig, "logic_name", ""))
        if material_group_to_swapkey is None or material_group_to_swapkey is Ellipsis:
            material_group_to_swapkey = {}
        if used_swap_keys is None or used_swap_keys is Ellipsis:
            used_swap_keys = set()
        if transparency_sections_to_add is None or transparency_sections_to_add is Ellipsis:
            transparency_sections_to_add = OrderedDict()
        if swap_key_prefix is Ellipsis:
            swap_key_prefix = None
        if next_swap_key_num is Ellipsis:
            next_swap_key_num = None
        if swap_key_prefix is None or next_swap_key_num is None:
            base_swap_var = getattr(self, "material_switch_var", "") or "$swapkey0"
            match = re.match(r'(\$\w+?)(\d+)', str(base_swap_var))
            swap_key_prefix = match.group(1) if match else str(base_swap_var)
            next_swap_key_num = int(match.group(2)) if match else 0

        lines = all_sections[section_name]
        # 以前这里是段级早退：只要段里出现 TTL 的绘制就整段跳过。TTL 不再独立成段，
        # 早退会把同段其它网格的材质一起冻结，所以改成只摘掉 TTL 组、其余照常处理。
        self._strip_ttl_groups(lines)
        mesh_line = next((line for line in lines if self.extract_mesh_name(line)), "")
        section_mesh_name = self.extract_mesh_name(mesh_line) or ""
        section_obj = self.find_object_by_mesh_name(section_mesh_name) if section_mesh_name else None

        if section_mesh_name and section_obj is None:
            return next_swap_key_num

        if is_efmi:
            self._strip_efmi_glow_blocks(lines)
            self._strip_efmi_material_snapshots(lines)

        ini_mapping = self.build_mapping_for_section(lines)
        semantic_aliases = {}
        if efmi_slot_namespace == "EFMITTL" or (
            is_efmi and any(param.casefold() in _EFMITTL_SLOT_ROLES for param in ini_mapping)
        ):
            semantic_aliases = {
                role.casefold(): param for role, param in fx_namespace.EFMITTL_TEXTURE_SLOTS.items()
            }
            for role, param in fx_namespace.EFMITTL_TEXTURE_SLOTS.items():
                ini_mapping.setdefault(param, role)
        elif efmi_slot_namespace == "RabbitFx":
            # Workspace metadata describes capture-time native slots, not a
            # universal per-pass binding. Honor the explicitly selected runtime.
            slots = fx_namespace.efmi_texture_slots('RabbitFx')
            semantic_aliases = {role.casefold(): param for role, param in slots.items()}
            for role, param in slots.items():
                ini_mapping.setdefault(param, role)
        material_candidate_filter = lambda candidate: self._object_has_matching_materials(candidate, ini_mapping)
        preserved_ps_slots = set()
        workspace_slots = OrderedDict()
        if getattr(self, "_ntmi_modimp_extra_ps_t2_diffuse_map", False):
            if section_obj is not None:
                workspace_slots = self._collect_modimp_texture_slots(section_obj)
        diffuse_workspace_slot = self._find_first_slot_by_mark_name(workspace_slots, "DiffuseMap")
        if getattr(self, "_ntmi_modimp_extra_ps_t2_diffuse_map", False) and diffuse_workspace_slot and diffuse_workspace_slot != "ps-t2":
            _self_alias_inserted = self._ensure_alias_assignment_in_lines(lines, diffuse_workspace_slot, "ps-t2")
            if _self_alias_inserted:
                ini_mapping["ps-t2"] = ini_mapping.get(diffuse_workspace_slot, "DiffuseMap")
                preserved_ps_slots.add("ps-t2")
        lines[:] = self._strip_generated_material_lines(
            lines,
            preserved_ps_slots=preserved_ps_slots,
            section_name=section_name,
            ini_path=str(getattr(self, "_current_ini_file", "") or ''),
        )
        config_path = os.path.normpath(all_sections.get('_config_path', ''))
        workspace_texture_ini_folder = "Textures"
        workspace_texture_folder = os.path.join(config_path, workspace_texture_ini_folder)
        texture_folder = os.path.join(config_path, "Textures")
        object_to_diffuse_swapkey = {}

        mesh_lines_info_phase1 = [(i, self.extract_mesh_name(line)) for i, line in enumerate(lines) if self.extract_mesh_name(line)]

        # HIMI/HI3FX 的 TTLMap 只产出资源别名，没有逐张 alpha 变量可写；材质名里写了
        # 数值 token 也落不了地，整段只提示一次，免得每个 mesh 都刷一遍。
        ttl_alpha_unsupported_warned = False

        for insert_index, mesh_name in reversed(mesh_lines_info_phase1):
            obj = self.find_object_by_mesh_name(mesh_name, object_filter=material_candidate_filter)
            if not obj:
                _LOG.info(f"      找到 '{mesh_name}', 所有候选均未匹配到材质")
                continue
            if not obj.material_slots:
                continue
            
            matched_types = []
            
            new_lines_for_this_mesh = []
            generated_zzmi_style, generated_glowmap, generated_fxmap = False, False, False
            generated_ttlmap = False
            generated_ps_slots = set()

            workspace_resource_by_slot = OrderedDict()
            diffuse_workspace_slot = ""
            for param_name, slot_info in self._collect_modimp_texture_slots(obj).items():
                texture_type = str(slot_info.get("mark_name", "") or "").strip()
                if not texture_type or texture_type == "FXMap":
                    continue
                param_name = semantic_aliases.get(texture_type.casefold(), param_name)
                if semantic_aliases and param_name.lower() in generated_ps_slots:
                    continue
                if not diffuse_workspace_slot and texture_type == "DiffuseMap":
                    diffuse_workspace_slot = str(param_name or "").strip().lower()
                matching_materials = self._find_workspace_slot_materials(obj, slot_info)
                if not matching_materials:
                    continue
                matched_types.append(texture_type)
                generated_lines, next_swap_key_num = self.generate_material_lines(
                    matching_materials, param_name, texture_type, obj, workspace_texture_folder, all_sections,
                    object_to_diffuse_swapkey, material_group_to_swapkey,
                    swap_key_prefix, next_swap_key_num, used_swap_keys,
                    slot_info=slot_info)
                if generated_lines:
                    new_lines_for_this_mesh.extend(generated_lines)
                    generated_ps_slots.add(param_name.lower())
                    workspace_resource_by_slot[param_name] = {
                        **dict(slot_info),
                        "resource_name": self._workspace_material_resource_name(matching_materials[0]),
                    }

            if (
                getattr(self, "_ntmi_modimp_extra_ps_t2_diffuse_map", False)
                and diffuse_workspace_slot
                and diffuse_workspace_slot in generated_ps_slots
                and "ps-t2" not in generated_ps_slots
            ):
                diffuse_alias_lines = self._clone_generated_param_lines(
                    new_lines_for_this_mesh,
                    diffuse_workspace_slot,
                    "ps-t2",
                )
                if diffuse_alias_lines:
                    new_lines_for_this_mesh.extend(diffuse_alias_lines)
                    generated_ps_slots.add("ps-t2")
                    matched_types.append("DiffuseMap->ps-t2")

            is_pst_style = any(k.lower().startswith("ps-t") for k in ini_mapping.keys())
            is_zzmi_style = any(k.lower().startswith("resource\\zzmi\\") for k in ini_mapping.keys())
            is_fx_style = any(_starts_with_fx_resource_prefix(k) for k in ini_mapping.keys())
            # 段里真正出现过哪几套 FX 命名空间（决定要不要补 SetTextures，
            # 以及补哪一套的——各运行时的 SetTextures 不是同一个命令列表）。
            fx_profiles_in_section = []
            if is_pst_style or is_zzmi_style or is_fx_style or semantic_aliases:
                for source_param, texture_type in ini_mapping.items():
                    param_name = semantic_aliases.get(texture_type.casefold(), source_param)
                    is_ttl_param = param_name.casefold() in _EFMITTL_SLOT_ROLES
                    is_zzmi_param = param_name.lower().startswith("resource\\zzmi\\")
                    fx_param_profile = _fx_profile_for_param(param_name)
                    is_fx_param = fx_param_profile is not None

                    if not is_ttl_param and not is_zzmi_param and not is_fx_param and not param_name.lower().startswith("ps-t"):
                        continue
                    if texture_type == "FXMap" and param_name.lower().startswith("ps-t"):
                        continue
                    if param_name.lower() in generated_ps_slots:
                        continue
                    matching_materials = self.find_matching_materials(obj, texture_type)
                    if matching_materials:
                        matched_types.append(texture_type)
                        if is_zzmi_param:
                            generated_zzmi_style = True
                        elif is_fx_param:
                            if fx_param_profile not in fx_profiles_in_section:
                                fx_profiles_in_section.append(fx_param_profile)
                        resource_name_provider = None
                        if param_name.lower().startswith("ps-t"):
                            resource_name_provider = lambda material, index: self._ps_texture_material_resource_name(material)
                        fallback_slot_info = self._collect_modimp_texture_slots(obj).get(source_param)
                        generated_lines, next_swap_key_num = self.generate_material_lines(
                            matching_materials, param_name, texture_type, obj, texture_folder, all_sections,
                            object_to_diffuse_swapkey, material_group_to_swapkey,
                            swap_key_prefix, next_swap_key_num, used_swap_keys,
                            resource_name_provider=resource_name_provider,
                            slot_info=fallback_slot_info)
                        new_lines_for_this_mesh.extend(generated_lines)
                        if is_ttl_param or param_name.lower().startswith("ps-t"):
                            generated_ps_slots.add(param_name.lower())

            slot_materials = self._collect_ps_texture_slot_materials(obj)
            for param_name, slot_info in slot_materials.items():
                texture_type = slot_info["texture_type"]
                param_name = semantic_aliases.get(texture_type.casefold(), param_name)
                if param_name.lower() in generated_ps_slots:
                    continue
                matching_materials = list(slot_info["materials"].values())
                if not matching_materials:
                    continue
                matched_types.append(texture_type)
                resource_name_provider = lambda material, index: self._ps_texture_material_resource_name(material)
                generated_lines, next_swap_key_num = self.generate_material_lines(
                    matching_materials, param_name, texture_type, obj, texture_folder, all_sections,
                    object_to_diffuse_swapkey, material_group_to_swapkey,
                    swap_key_prefix, next_swap_key_num, used_swap_keys,
                    resource_name_provider=resource_name_provider,
                    slot_info=slot_info)
                new_lines_for_this_mesh.extend(generated_lines)

            if (
                getattr(self, "_ntmi_modimp_extra_ps_t2_diffuse_map", False)
                and diffuse_workspace_slot
                and "ps-t2" not in generated_ps_slots
            ):
                diffuse_alias_lines = self._clone_generated_param_lines(
                    new_lines_for_this_mesh,
                    diffuse_workspace_slot,
                    "ps-t2",
                )
                if diffuse_alias_lines:
                    new_lines_for_this_mesh.extend(diffuse_alias_lines)
                    generated_ps_slots.add("ps-t2")
                    matched_types.append("DiffuseMap->ps-t2")

            fxmap_lines = []
            # 贴图类型 → 资源别名。TTLMap 是「抖动半透明」专用的第二个遮罩通道，
            # 只有当前命名空间的档案声明了它（目前只有 HI3FX）才会产出：其它运行时
            # 没有这个概念，产出这条引用只会跑一个不存在的语义。
            glow_alias = _EFMITTL_GLOW_PARAM if efmi_native_glow else fx_profile.glow_ref
            fxmap_texture_types = [
                ('Glowmap', glow_alias),
                ('FXMap', fx_profile.fxmap_ref),
            ]
            if fx_profile.ttlmap_ref:
                fxmap_texture_types.append(('TTLMap', fx_profile.ttlmap_ref))
            for texture_type, param_name in fxmap_texture_types:
                if is_efmi and efmi_slot_namespace != "RabbitFx" and not (
                    texture_type == "Glowmap" and efmi_native_glow
                ):
                    continue
                if debug_disable_fx_ttl and texture_type in ('FXMap', 'TTLMap'):
                    continue
                matching_materials = self.find_matching_materials(obj, texture_type)
                if matching_materials:
                    matched_types.append(texture_type)
                    # 命名空间按当前执行逻辑取档案：RabbitFX / NTEMIFX / HI3FX。
                    # HIMI（崩坏 3）走 HI3FX：资源别名是 Resource\HI3FX\GlowMap /
                    # FXMap / TTLMap，变量名与 Run 命令列表都跟着换
                    # （见 blueprint/fx_namespace.py）。
                    if texture_type == 'Glowmap': generated_glowmap = True
                    if texture_type == 'FXMap': generated_fxmap = True
                    if texture_type == 'TTLMap':
                        generated_ttlmap = True
                        # 层号/权重只在 ZZMI 的 TTLib 多槽层 + $TTLAlpha 链路上兑现；
                        # HIMI/HI3FX 的 TTLMap 只是第二个遮罩通道，写了后缀就告警一次并忽略。
                        layer_index, layer_weight = self._ttl_layer_settings_for_mesh(mesh_name, obj)
                        if (layer_index not in (None, 0) or layer_weight != 1.0) and not getattr(
                            self, "_ttl_layer_himi_warned", False
                        ):
                            _LOG.warning(
                                f"      HIMI/HI3FX TTLMap: '{mesh_name}' 写了 _TTL层/_TTL权重，"
                                "但层号与层权重在本链路上不生效；本次忽略"
                            )
                            self._ttl_layer_himi_warned = True
                        # HIMI/HI3FX 的 TTLMap 只有资源别名这一个用途（第二个遮罩通道），
                        # 没有 alpha 变量可以写，所以材质名里的数值 token 在这里不兑现。
                        if (
                            not ttl_alpha_unsupported_warned
                            and any(self._ttl_material_has_alpha_token(m) for m in matching_materials)
                        ):
                            _LOG.warning(
                                "      HIMI/HI3FX TTLMap：不支持材质名里的逐张透明度"
                                "（TTLMap 只有资源别名，改浓淡只能改贴图 alpha）"
                            )
                            ttl_alpha_unsupported_warned = True
                    generated_lines, next_swap_key_num = self.generate_material_lines(
                        matching_materials, param_name, texture_type, obj, texture_folder, all_sections,
                        object_to_diffuse_swapkey, material_group_to_swapkey,
                        swap_key_prefix, next_swap_key_num, used_swap_keys)
                    native_glow_line = texture_type == 'Glowmap' and efmi_native_glow
                    has_texture_ref = any(
                        str(line).strip().lower().startswith(param_name.lower() + ' = ref ')
                        for line in generated_lines
                    )
                    if native_glow_line and has_texture_ref:
                        fxmap_lines.extend([
                            _EFMITTL_GLOW_BEGIN,
                            *generated_lines,
                            *(f"$\\EFMITTL\\{name} = {value}" for name, value in _EFMITTL_GLOW_PARAMS),
                            _EFMITTL_GLOW_END,
                        ])
                    else:
                        fxmap_lines.extend(generated_lines)
                    pending = getattr(self, '_rabbitfx_pending', None)
                    if not native_glow_line and pending is not None and texture_type in ('Glowmap', 'FXMap') and has_texture_ref:
                        marker = '; MaterialRabbitFX ' + hashlib.sha1(
                            f'{obj.name}:{texture_type}:{len(pending)}'.encode('utf-8')
                        ).hexdigest()
                        fxmap_lines.append(marker)
                        pending.append({'object': obj.name, 'type': texture_type,
                                        'marker': marker, 'lines': list(generated_lines)})
                    # Run 行对三种贴图类型是同一条命令列表：调用/使用方法不变，
                    # 只是引用行多了一种贴图类型。EFMI 原生发光不需要 RabbitFX Run。
                    if not native_glow_line:
                        fxmap_lines.append(fx_profile.run_line)

            ntemifx_lines = []
            ntemifx_texture_slots = {} if debug_disable_fx_ttl else self._collect_ntemifx_texture_slots(obj, workspace_resource_by_slot)
            for slot_label, resource_name in ntemifx_texture_slots.items():
                ntemifx_lines.append(f"Resource\\NTEMIFX\\FXMap = ref {resource_name}")
                ntemifx_lines.append("run = CommandList\\NTEMIFX\\Run")
                matched_types.append(f"NTEMIFX/{slot_label}")
            if ntemifx_texture_slots:
                reset_after_draw = []
                reset_after_draw.append("Resource\\NTEMIFX\\FXMap = ref null")
                reset_after_draw.append("run = CommandList\\NTEMIFX\\Run")
                reset_insert_idx = self._find_mesh_block_reset_insert_index(lines, insert_index)
                if reset_insert_idx != -1:
                    lines[reset_insert_idx:reset_insert_idx] = reset_after_draw
            
            if matched_types:
                _LOG.info(f"      找到 '{mesh_name}', 匹配材质: {', '.join(matched_types)}")
            else:
                _LOG.info(f"      找到 '{mesh_name}', 未匹配到材质")
            
            if generated_zzmi_style: new_lines_for_this_mesh.append("run = CommandList\\ZZMI\\SetTextures")
            # SetTextures 是「语义贴图重映射」，各运行时未必都提供（HI3FX 把它放在默认
            # 不加载的 HI3FX.Remap.ini 里），所以只补段里实际出现过、且档案声明了它的
            # 那一套命名空间。
            for fx_param_profile in fx_profiles_in_section:
                if fx_param_profile.set_textures_line:
                    new_lines_for_this_mesh.append(fx_param_profile.set_textures_line)
            if efmi_slot_namespace != "RabbitFx" and semantic_aliases and any(
                line.partition("=")[0].strip().casefold() in _EFMITTL_SLOT_ROLES
                for line in new_lines_for_this_mesh
            ):
                new_lines_for_this_mesh.append(fx_namespace.EFMITTL_SET_TEXTURES)
            rabbit_restore = []
            if efmi_slot_namespace == "RabbitFx" and any(
                line.partition('=')[0].strip().casefold() in {
                    param.casefold() for param in semantic_aliases.values()
                } for line in new_lines_for_this_mesh
            ):
                command = r'run = CommandList\RabbitFx\SetTextures'
                if not any(line.casefold() == command.casefold() for line in new_lines_for_this_mesh):
                    new_lines_for_this_mesh.append(command)
                # TTL owns its draw and replaces these bindings in its own pass.
                if not self.find_matching_materials(obj, 'TTLMap'):
                    snapshot, rabbit_restore = self._efmi_rabbit_material_snapshot(
                        section_name, mesh_name, all_sections
                    )
                    new_lines_for_this_mesh[:0] = snapshot
            new_lines_for_this_mesh.extend(fxmap_lines)
            new_lines_for_this_mesh.extend(ntemifx_lines)
            lines[insert_index + 1:insert_index + 1] = new_lines_for_this_mesh
            reset_lines = list(rabbit_restore)
            if generated_glowmap and not efmi_native_glow:
                reset_lines.append(f"{glow_alias} = ref null")
                if fx_profile.reset_neutralises_variables:
                    # RabbitFX/NTEMIFX 的 Run 结尾会把 $h/$s/$v/$brightness 复位，
                    # 所以「写 0 + 再 Run 一次」就是复位。
                    reset_lines.append(f"{fx_profile.param('brightness')} = 0")
            if generated_fxmap:
                reset_lines.append(f"{fx_profile.fxmap_ref} = ref null")
            if generated_ttlmap:
                reset_lines.append(f"{fx_profile.ttlmap_ref} = ref null")
            if reset_lines:
                # HI3FX 的 Run 不复位变量，必须用 Reset（它自己会 null 别名 + Clean），
                # 否则 $brightness 会一直停在 0，后续绘制全黑。
                if generated_glowmap or generated_fxmap or generated_ttlmap:
                    reset_lines.append(fx_profile.reset_line or fx_profile.run_line)
                reset_insert_idx = (self._efmi_material_restore_index(lines, insert_index)
                                    if rabbit_restore else
                                    self._find_mesh_block_reset_insert_index(lines, insert_index))
                if reset_insert_idx != -1:
                    lines[reset_insert_idx:reset_insert_idx] = reset_lines
        # ZZMI 和 APMI 共用 TTL Draw 协议，EFMI 使用 EFMITTL。
        logic_name = GlobalConfig.logic_name
        if debug_disable_fx_ttl:
            _LOG.info(f"      调试开关已开启，跳过 {section_name} 的 FX/TTL 生成")
        elif logic_name in (LogicName.ZZMI, getattr(LogicName, "APMI", "APMI")):
            next_swap_key_num = self._process_ttl_sections(
                section_name, lines, all_sections, material_group_to_swapkey,
                swap_key_prefix, next_swap_key_num, used_swap_keys, texture_folder,
                preserved_tear_sections=preserved_tear_sections)
        elif logic_name == LogicName.EFMI:
            next_swap_key_num = self._process_efmi_ttl_sections(
                section_name, lines, all_sections, material_group_to_swapkey,
                swap_key_prefix, next_swap_key_num, used_swap_keys, texture_folder)
            if efmi_native_glow:
                self._ensure_efmi_glow_in_section(lines)

        # 旧版把 TTL 组排在本段段尾、组内自带 `; [mesh:]` 锚点。现在改成就地替换，
        # 新产物里不会有组；这里仍跳过旧工程残留的组，免得 phase2 把组内锚点当成
        # 第二个块、连组一起搬进透明段。
        ttl_group_spans = self._ttl_group_spans(lines)
        mesh_lines_info_phase2 = [
            (i, self.extract_mesh_name(line))
            for i, line in enumerate(lines)
            if self.extract_mesh_name(line)
            and not any(start <= i <= end for start, end in ttl_group_spans)
        ]

        # 段体内容 -> 段名：同一个 mesh 在一个段里会随物体切换分支出现多次，
        # 内容（材质 + drawindexed）完全一致时复用同一个透明段，不再生成
        # _2/_3… 这样内容逐字节重复的段。
        transparency_body_section_names: dict = {}
        for existing_section_name, existing_section_body in transparency_sections_to_add.items():
            transparency_body_section_names.setdefault(tuple(existing_section_body), str(existing_section_name))
        for mesh_index, mesh_name in reversed(mesh_lines_info_phase2):
            transparency_shader_name, transparency_value = self.extract_transparency_info_from_mesh_name(mesh_name)
            if transparency_shader_name:
                # 两条链路二选一：物体身上有 TTLMap 材质就走 TTL，透明段压根不生成
                #（不是覆盖，是少写一段用不到的）。判据与 find_matching_materials 的
                # TTLMap 前缀口径一致；解析不到物体就当没有 TTLMap。
                transparency_obj = self.find_object_by_mesh_name(mesh_name)
                if transparency_obj is not None and self.find_matching_materials(transparency_obj, "TTLMap"):
                    continue
                # TTL 接管过的块不再搬：混合已经由 TTL 库的绘制自己做，搬进透明段
                # 等于把这一笔又画一遍。就地替换后块里留着的是库调用本身。
                taken_over = False
                for i in range(mesh_index + 1, len(lines)):
                    probe = lines[i].strip()
                    if (
                        probe.startswith("; [SSMT-TTL]")
                        or probe.startswith(_TTL_DRAW_TAKEN_PREFIX.strip())
                        or probe.casefold() == _TTL_CALL_LINE.casefold()
                    ):
                        taken_over = True
                        break
                    if self.extract_mesh_name(lines[i]) or (
                        probe.startswith('[') and not probe.startswith('[mesh:')
                    ):
                        break
                if taken_over:
                    continue
                start_move_idx = mesh_index + 1
                end_move_idx = len(lines)
                conditional_depth = 0
                draw_seen = False
                for i in range(start_move_idx, len(lines)):
                    stripped = lines[i].strip()
                    if stripped.startswith("; [SSMT-TTL]"):
                        end_move_idx = i
                        break
                    if self.extract_mesh_name(lines[i]) or (
                        stripped.startswith('[') and not stripped.startswith('[mesh:')
                    ):
                        end_move_idx = i
                        break
                    if re.match(r'^if\s+', stripped, re.IGNORECASE):
                        conditional_depth += 1
                    elif stripped.casefold() == 'endif':
                        conditional_depth = max(0, conditional_depth - 1)

                    if re.match(r'^drawindexed(?:instanced)?\s*=', stripped, re.IGNORECASE):
                        draw_seen = True

                    if draw_seen and conditional_depth == 0:
                        end_move_idx = i + 1
                        break
                final_block = []
                if start_move_idx < end_move_idx:
                    block_to_move = lines[start_move_idx:end_move_idx]
                    reset_keywords = _FX_RESET_REF_LINES + _FX_RESET_PARAM_LINES
                    filtered_block_to_move = [
                        line for line in block_to_move
                        if not any(keyword in line for keyword in reset_keywords)
                    ]
                    for line in filtered_block_to_move:
                        if any(run_line in line for run_line in _FX_RUN_LINES):
                            # Run 只有在前面已经出现过资源别名时才搬过去：整段没有
                            # 别名绑定（只剩一条孤立的 Run）时它是空转，丢掉。
                            has_resource_before = any(
                                prefix in prev_line
                                for prev_line in final_block
                                for prefix in _FX_RESOURCE_PREFIXES
                            )
                            if has_resource_before:
                                final_block.append(line)
                        else:
                            final_block.append(line)
                body_lines = [
                    "blend = ADD BLEND_FACTOR INV_BLEND_FACTOR",
                    f"blend_factor[0] = {transparency_value}", f"blend_factor[1] = {transparency_value}",
                    f"blend_factor[2] = {transparency_value}", "blend_factor[3] = 1",
                    "handling = skip",
                    "; --- Start of Overridden Mesh Content ---"
                ] + final_block
                reused_section_name = transparency_body_section_names.get(tuple(body_lines))
                if reused_section_name is not None:
                    transparency_shader_name = reused_section_name
                else:
                    base_shader_name = transparency_shader_name
                    suffix = 2
                    existing_section_names = {
                        str(existing_name or "").strip().strip('[]').casefold()
                        for existing_name in all_sections
                    }
                    generated_section_names = {
                        str(existing_name or "").casefold()
                        for existing_name in transparency_sections_to_add
                    }
                    while (
                        transparency_shader_name.casefold() in generated_section_names
                        or transparency_shader_name.casefold() in existing_section_names
                    ):
                        transparency_shader_name = f"{base_shader_name}_{suffix}"
                        suffix += 1
                    transparency_sections_to_add[transparency_shader_name] = body_lines
                    transparency_body_section_names[tuple(body_lines)] = transparency_shader_name
                lines.insert(mesh_index + 1, f"run = {transparency_shader_name}")
                del lines[mesh_index + 2:end_move_idx + 1]
        return next_swap_key_num

    @staticmethod
    def _material_target_section_names(sections):
        """返回需要执行材质转换的 INI 段，包含 EFMI 合并骨骼绘制回调。

        普通导出把 ``[mesh:*]`` 与 draw 放在 ``TextureOverride`` 段内；EFMI
        合并骨骼则只在 EntryPoint 中挂载 ``Callback_Component_DrawCustom``，实际
        内容位于被引用的 ``CommandList_Draw_*``。这里只跟随该显式引用，避免把
        用户自定义或其它后处理生成的同名前缀 CommandList 误当成绘制段。
        """
        target_names = []
        seen_names = set()

        texture_override_names = [
            section_name
            for section_name in sections
            if section_name.startswith('[TextureOverride_')
        ]
        for section_name in texture_override_names:
            seen_names.add(section_name)
            target_names.append(section_name)

        section_lookup = {
            str(section_name).strip().strip('[]').casefold(): section_name
            for section_name in sections
            if str(section_name).strip().startswith('[')
            and str(section_name).strip().endswith(']')
        }
        callback_pattern = re.compile(
            r'^\s*CommandList\\EFMIv1\\Callback_Component_DrawCustom\s*=\s*'
            r'ref\s+([^;\s]+)',
            re.IGNORECASE,
        )
        for entrypoint_name in texture_override_names:
            for line in sections.get(entrypoint_name, []):
                callback_match = callback_pattern.match(str(line))
                if not callback_match:
                    continue
                referenced_name = callback_match.group(1).strip().strip('[]')
                section_name = section_lookup.get(referenced_name.casefold())
                if section_name is None or section_name in seen_names:
                    continue
                seen_names.add(section_name)
                target_names.append(section_name)

        return target_names

    def _collect_section_zzmi_slot_alias_map(self, lines):
        """汇总一个 TextureOverride 段内各部件槽位对应的 ZZMI 别名。

        SSMT/工作空间的槽位标记（mark_name）才是发光语义的权威来源：
        WengineFx / WengineFX 表示该 ps-t 槽应通过
        Resource\\ZZMI\\WengineFx 别名绑定；GlowMap 表示应通过
        Resource\\ZZMI\\GlowMap 绑定；ZglowMap 表示该贴图专用于 ZZMI 发光，
        同样通过 Resource\\ZZMI\\GlowMap 绑定，且不应再被当作 RabbitFX 发光
        重复处理。这里按 mesh 行找到对应物体并读取其工作空间槽位元数据，
        返回 {ps-tN(小写): 别名} 映射。
        """
        if GlobalConfig.logic_name != LogicName.ZZMI:
            return {}
        result = {}
        seen_params = set()
        for line in lines:
            mesh_name = self.extract_mesh_name(line)
            if not mesh_name:
                continue
            obj = self.find_object_by_mesh_name(mesh_name)
            if obj is None:
                continue
            try:
                slots = self._collect_modimp_texture_slots(obj)
            except Exception:
                slots = {}
            for param_name, slot_info in (slots or {}).items():
                key = str(param_name or "").strip().lower()
                if not key.startswith("ps-t") or key in seen_params:
                    continue
                mark_name = str(slot_info.get("mark_name", "") or "").strip().lower()
                if mark_name == "wenginefx":
                    result[key] = r"Resource\ZZMI\WengineFx"
                    seen_params.add(key)
                elif mark_name in ("glowmap", "glow", "zglowmap", "zglow"):
                    result[key] = r"Resource\ZZMI\GlowMap"
                    seen_params.add(key)
        return result

    def _normalize_zzmi_slot_lines(self, lines, slot_alias_map=None):
        """ZZMI 专用：把直接绑定 ps-tN 的发光槽位改写为资源别名。

        直接写 ps-tN = Resource... 会绕过 SlotFix 按 shader 的槽位分配。
        最终写盘前按 SSMT 标记决定别名：标记为 WengineFx / WengineFX 的槽位
        写成 Resource\\ZZMI\\WengineFx，标记为 GlowMap / ZglowMap（或资源名含
        GlowMap / ZglowMap）的槽位写成 Resource\\ZZMI\\GlowMap。
        """
        if GlobalConfig.logic_name != LogicName.ZZMI:
            return lines
        slot_alias_map = dict(slot_alias_map or {})
        converted = []
        for line in lines:
            stripped = str(line or "")
            match = re.match(
                r"^(\s*)ps-t\d+\s*=\s*(?:ref\s+)?(Resource[^\s=;]+?)\s*$",
                stripped,
                re.IGNORECASE,
            )
            if match:
                indent = match.group(1)
                resource_name = match.group(2)
                param_key = stripped.strip().split("=", 1)[0].strip().lower()
                alias = slot_alias_map.get(param_key)
                resource_lower = resource_name.lower()
                if alias is None:
                    if "wenginefx" in resource_lower:
                        alias = r"Resource\ZZMI\WengineFx"
                    elif "glowmap" in resource_lower:
                        alias = r"Resource\ZZMI\GlowMap"
                if alias is not None:
                    line = f"{indent}{alias} = ref {resource_name}"
            converted.append(line)
        return converted

    def _prewarm_material_sources(self, sections):
        if TextureExportPlan is None or not TextureExportPlan.enabled():
            return
        paths = set()
        objects = {}
        for name in self._material_target_section_names(sections):
            for line in sections[name]:
                mesh_name = self.extract_mesh_name(line)
                if not mesh_name:
                    continue
                obj = self.find_object_by_mesh_name(mesh_name)
                if obj is not None:
                    objects[obj.name] = obj
                cache = _material_lookup_cache.get() or {}
                for candidate in cache.get((id(self), mesh_name), ()):
                    objects[candidate.name] = candidate
        for obj in objects.values():
            if hasattr(self, '_is_custom_target') and not getattr(self, 'use_global_assign', False):
                if not self._is_custom_target(obj):
                    continue
            for slot in obj.material_slots:
                image = self.get_texture_from_material(slot.material)
                if image is not None and image.filepath:
                    paths.add(bpy.path.abspath(image.filepath, library=image.library))
        TextureExportPlan.prewarm_sources(sorted(paths))

    def _iter_draw_units(self, lines, material_target=False):
        """基类兜底：普通材质节点对整个段负责，所有绘制单元都算目标。

        pro 节点覆盖本方法，用 ``material_target=True`` 只返回真正生成了材质行的
        目标单元；快照/还原 wrapper 只依赖本方法的返回结构。
        """
        from . import ini_scope

        return list(ini_scope.iter_draw_units(lines))

    @staticmethod
    def _add_snapshot_restore_for_units(lines, units, *, restore_fixed_slots=False):
        """用原始贴图快照隔离各笔绘制的临时绑定。"""
        edits = []
        claimed_filters = set()
        for unit in units:
            if unit.get("is_target") is False:
                continue
            try:
                start = int(unit.get("start", 0))
                end = int(unit.get("end", 0))
            except (AttributeError, TypeError, ValueError):
                continue
            if start < 0 or end > len(lines) or start >= end:
                continue
            draw_lines = []
            for index in unit.get("draw_lines") or []:
                try:
                    index = int(index)
                except (TypeError, ValueError):
                    continue
                if start <= index < end:
                    draw_lines.append(index)
            if not draw_lines:
                continue
            filter_lines = [
                index
                for index in range(start, end)
                if index not in claimed_filters
                and "ps-t[Filter_" in str(lines[index] or "")
            ]
            fixed_lines = [
                index for index in range(start, end)
                if _FIXED_PS_BINDING_RE.match(str(lines[index]).strip())
            ]
            if not filter_lines and not (restore_fixed_slots and fixed_lines):
                continue
            if any(str(lines[index]).strip() == _DHASH_RESTORE_LINE for index in range(start, end)):
                continue
            snapshot_at = min(filter_lines + fixed_lines)
            restore_at = max(draw_lines) + 1
            if restore_at <= snapshot_at:
                continue
            claimed_filters.update(
                index
                for index in range(start, end)
                if "ps-t[Filter_" in str(lines[index] or "")
            )
            edits.append((snapshot_at, restore_at))

        for snapshot_at, restore_at in reversed(edits):
            lines.insert(restore_at, _DHASH_RESTORE_LINE)
            lines.insert(snapshot_at, _DHASH_RESTORE_LINE)
        return len(edits)

    def _rewrite_block_to_per_draw_groups(self, section_name, lines, draw_units):
        """按部件的默认绑定和物体自己的绑定生成逐绘制组。"""
        try:
            first_unit_start = min(int(unit.get("start", 0)) for unit in draw_units)
        except (AttributeError, TypeError, ValueError):
            return 0

        unit_token_to_meshes = {}
        for unit in draw_units:
            mesh = str(unit.get("mesh", "") or "")
            if not mesh:
                continue
            source_names = self._strip_all_suffixes(mesh)
            source_name = source_names[-1] if source_names else mesh
            token = re.sub(r"[^a-z0-9_]+", "_", source_name.lower()).strip("_")
            if not token:
                continue
            unit_token_to_meshes.setdefault(token, set()).add(mesh)

        efmi_component_section = (
            GlobalConfig.logic_name == LogicName.EFMI
            and _EFMI_COMPONENT_DRAW_SECTION_RE.fullmatch(section_name)
        )
        component_filters = []
        top_filters_by_mesh = {}
        top_filter_indices = []
        for index in range(0, max(0, first_unit_start)):
            stripped = str(lines[index] or "").strip()
            binding = _DHASH_FILTER_BINDING_RE.fullmatch(stripped)
            if not binding:
                continue
            top_filter_indices.append(index)

            # EFMI 的段首原图绑定属于本段全部绘制；共享 Filter 名可能来自其它部件。
            if efmi_component_section and _EFMI_DEFAULT_TEXTURE_REF_RE.match(binding.group(3)):
                component_filters.append(stripped)
                continue

            filter_token = binding.group(2).lower().removeprefix("filter_")
            # Filter 名把 Body.001 编码成 Body_001，Body 不能匹配这个编号物体。
            matched_tokens = [
                token for token in unit_token_to_meshes
                if filter_token == token or (
                    filter_token.startswith(token + "_")
                    and not _DHASH_OBJECT_NUMBER_RE.match(filter_token[len(token) + 1:])
                )
            ]
            if len(matched_tokens) != 1:
                raise ValueError(
                    "dHash 逐绘制重写：块顶 Filter 无法精确分派（匹配 "
                    + str(len(matched_tokens)) + " 个物体 token）: "
                    + stripped + "；可选 token: "
                    + ", ".join(sorted(unit_token_to_meshes))
                )
            for mesh in unit_token_to_meshes[matched_tokens[0]]:
                top_filters_by_mesh.setdefault(mesh, []).append(stripped)

        assigned_unique = set(component_filters) | {
            line for items in top_filters_by_mesh.values() for line in items
        }
        original_unique = {
            str(lines[index] or "").strip() for index in top_filter_indices
        }
        if assigned_unique != original_unique:
            raise ValueError(
                "dHash 逐绘制重写：块顶 Filter 分派不完整: 原 "
                + str(len(original_unique)) + " 条，分派 "
                + str(len(assigned_unique)) + " 条"
            )

        unit_numeric_slots = set()
        for unit in draw_units:
            start = int(unit.get("start", 0))
            end = int(unit.get("end", 0))
            for index in range(max(0, start), min(len(lines), end)):
                match = _FIXED_PS_BINDING_RE.match(str(lines[index] or "").strip())
                if match:
                    unit_numeric_slots.add(match.group(1).lower())

        top_bindings = list(top_filter_indices)
        component_fixed_slots = []
        for index in range(0, max(0, first_unit_start)):
            stripped = str(lines[index] or "").strip()
            match = _FIXED_PS_BINDING_RE.match(stripped)
            if not match:
                continue
            if efmi_component_section:
                # 每次恢复会重置固定槽位，下一笔绘制要重新绑定部件默认贴图。
                component_fixed_slots.append(stripped)
                top_bindings.append(index)
            elif match.group(1).lower() in unit_numeric_slots:
                top_bindings.append(index)
        for index in sorted(set(top_bindings), reverse=True):
            del lines[index]

        lines[:] = [
            line for line in lines if str(line).strip() != _DHASH_RESTORE_LINE
        ]

        # 删完块顶行后行号已漂移，按 mesh 重新取单元，再把各自绑定插到
        # ``; [mesh:...]`` 下面（draw 之前）。倒序插，避免前面单元漂移。
        units = self._iter_draw_units(lines)
        for unit in reversed(units):
            if not unit["draw_lines"]:
                continue
            insert_at = unit["start"] + 1
            lines[insert_at:insert_at] = [
                *component_fixed_slots, *component_filters,
                *top_filters_by_mesh.get(unit["mesh"], ()),
            ]

        self._dedupe_filter_bindings(lines)
        units = self._iter_draw_units(lines)
        return self._add_snapshot_restore_for_units(
            lines, units, restore_fixed_slots=bool(efmi_component_section)
        )

    @staticmethod
    def _remove_legacy_dhash_sections(sections):
        """清理旧导出的伪命令段，保留段间导出标记。"""
        previous_lines = None
        for name, lines in list(sections.items()):
            if not isinstance(lines, list):
                continue
            legacy_command = _LEGACY_DHASH_SECTIONS.get(name.casefold())
            if legacy_command:
                comments = [line for line in lines if line.strip().startswith((";", "//"))]
                commands = [line.strip().casefold() for line in lines if line.strip() and line not in comments]
                if commands == [legacy_command] and (previous_lines is not None or not comments):
                    if previous_lines is not None:
                        previous_lines.extend(comments)
                    del sections[name]
                    continue
            previous_lines = lines

    @staticmethod
    def _dedupe_filter_bindings(lines):
        """同一绘制和分支内，材质绑定优先于同名的默认绑定。"""
        from . import ini_scope

        by_name = {}
        remove = set()
        for index, line in enumerate(lines):
            stripped = str(line or "").strip()
            if (
                "; [mesh:" in stripped
                or ini_scope.classify_line(stripped) in {"if", "endif", "draw", "run"}
                or ini_scope.is_else_line(stripped)
            ):
                by_name.clear()
            match = _DHASH_FILTER_BINDING_RE.match(stripped)
            if not match:
                continue
            lhs, name, rhs = match.groups()
            resource = re.sub(r"^ref\s+", "", rhs, flags=re.IGNORECASE)
            is_material = resource.lower().startswith("resourcetexture_")
            if is_material and resource != rhs:
                indent = str(line)[: len(str(line)) - len(str(line).lstrip())]
                lines[index] = f"{indent}{lhs} = {resource}"
            name = name.lower()
            previous = by_name.get(name)
            if previous:
                previous_index, previous_is_material = previous
                if previous_is_material and not is_material:
                    remove.add(index)
                    continue
                remove.add(previous_index)
            by_name[name] = (index, is_material)
        for index in sorted(remove, reverse=True):
            del lines[index]

    def _apply_snapshot_restore_to_sections(self, sections):
        """序列化前给材质目标段补逐绘制 run 组；全局开关关闭时零改动。

        材质转资源处理后的块如果每笔 draw 都有独立的 ``ps-t[Filter_``，就把
        EFMI 的块级形态重写成逐绘制组（块顶不再留共享绑定）；否则保持 EFMI
        原样，避免把没生成材质行的绘制拆坏。
        """
        if not self._dhash_texture_enabled():
            return 0
        self._remove_legacy_dhash_sections(sections)
        inserted = 0
        section_names = list(self._material_target_section_names(sections))
        # 材质转资源真实输出也可能落在 `[CommandList_Draw_*]` 等非
        # TextureOverride 段；只要段内已有 Filter，就必须纳入逐绘制补 run。
        for _name, _lines in sections.items():
            if _name in section_names or not isinstance(_lines, list):
                continue
            if any("ps-t[Filter_" in str(line or "") for line in _lines):
                section_names.append(_name)
        for section_name in section_names:
            lines = sections.get(section_name)
            if not isinstance(lines, list):
                continue
            self._dedupe_filter_bindings(lines)
            units = self._iter_draw_units(lines, material_target=True)
            if not any("ps-t[Filter_" in str(line or "") for line in lines):
                continue
            draw_units = []
            for unit in units:
                if not unit.get("draw_lines"):
                    continue
                if unit.get("is_target") is False:
                    continue
                start = int(unit.get("start", 0))
                end = int(unit.get("end", 0))
                draw_units.append((unit, start, end))

            section_inserted = 0
            if draw_units:
                every_draw_has_filter = True
                for _unit, start, end in draw_units:
                    if not any(
                        "ps-t[Filter_" in str(lines[index] or "")
                        for index in range(start, end)
                    ):
                        every_draw_has_filter = False
                        break
                # 只处理整块都是材质目标的段；混排段里非目标绘制还依赖块顶的
                # EFMI 共享绑定，不能按目标笔数拆走。
                all_draw_units = [
                    unit
                    for unit in self._iter_draw_units(lines, material_target=False)
                    if unit.get("draw_lines")
                ]
                if len(all_draw_units) != len(draw_units):
                    every_draw_has_filter = False

                # 真实材质转资源输出可能是「块顶一份共享 Filter + 各笔 draw」；
                # 这种形态也要走逐绘制重写，不能只等每笔自己已有 Filter。
                first_draw_start = min(start for _unit, start, _end in draw_units)
                has_top_filters = any(
                    "ps-t[Filter_" in str(lines[index] or "")
                    for index in range(0, max(0, first_draw_start))
                )

                if (every_draw_has_filter or has_top_filters) and len(all_draw_units) == len(draw_units):
                    section_inserted += self._rewrite_block_to_per_draw_groups(
                        section_name, lines, [unit for unit, _start, _end in draw_units]
                    )
                elif not any(str(line).strip() == _DHASH_RESTORE_LINE for line in lines):
                    section_inserted += self._add_snapshot_restore_for_units(lines, units)

            # 兜底：目标部件判定可能因导出后缀、全局分配或材质名匹配
            # 失败而漏掉单元；只要段里实际已有 `ps-t[Filter_`，就按所有绘制
            # 单元补 run。否则实机会出现“绑定有了、run 一条没有”。
            if section_inserted == 0:
                fallback_units = [
                    unit for unit in self._iter_draw_units(lines, material_target=False)
                    if unit.get("draw_lines")
                ]
                if fallback_units:
                    fallback_first = min(int(unit["start"]) for unit in fallback_units)
                    fallback_top = any(
                        "ps-t[Filter_" in str(lines[index] or "")
                        for index in range(0, max(0, fallback_first))
                    )
                    if fallback_top:
                        section_inserted += self._rewrite_block_to_per_draw_groups(
                            section_name, lines, fallback_units
                        )
                    else:
                        section_inserted += self._add_snapshot_restore_for_units(
                            lines, fallback_units
                        )
            inserted += section_inserted

            if GlobalConfig.logic_name == LogicName.EFMI and section_name.casefold().startswith("[textureoverride_"):
                first_texture = next((
                    index for index, line in enumerate(lines)
                    if _DHASH_FILTER_BINDING_RE.match(line.strip()) or _FIXED_PS_BINDING_RE.match(line.strip())
                ), len(lines))
                if first_texture < len(lines) and _DHASH_SNAPSHOT_LINE not in (
                    line.strip() for line in lines[:first_texture]
                ):
                    lines.insert(0, _DHASH_SNAPSHOT_LINE)
        return inserted

    @_material_lookup_scope
    def execute_postprocess(self, mod_export_path, exporter=None):
        from ..utils.log_utils import LOG as _LOG

        _rabbitfx_outputs.clear()

        self._ntmi_modimp_extra_ps_t2_diffuse_map = bool(
            getattr(exporter, "extra_ps_t2_diffuse_map", False)
        )

        ini_files = glob.glob(os.path.join(mod_export_path, "*.ini"))
        if not ini_files:
            return

        _LOG.info("🔧 材质转资源节点开始执行")

        # 同名节点共用 <ns> 的检测：按「导出会话（树名 + 导出目录）」共享。
        # 实例键用 id(self)：**仅用于运行期告警去重，永不写入 ini**（同名节点按名字算不出区别）。
        # 每轮导出开始时清空 seen/warned（由 _register_matswitch_namespaces 检测到
        # 「同一实例再次出现」时重置），所以上轮条目不会让本轮误报，warned 也不会永久生效。
        session_key = (
            str(getattr(getattr(self, "id_data", None), "name", "") or ""),
            os.path.normcase(os.path.abspath(str(mod_export_path or ""))),
        )
        session = self.__class__._matswitch_export_sessions.setdefault(
            session_key, {"seen": {}, "warned": {}, "round": set()}
        )
        while len(self.__class__._matswitch_export_sessions) > 64:
            self.__class__._matswitch_export_sessions.pop(
                next(iter(self.__class__._matswitch_export_sessions))
            )
        _register_matswitch_namespaces(
            session["seen"], session["warned"],
            {_matswitch_marker_identity(self)},
            str(getattr(self, "name", "") or ""),
            id(self),
            report=getattr(self, "report", None),
            round_instances=session["round"],
        )

        # 每次导出重新计贴图进度（多个材质转资源节点各自从 1 开始，文本自带节点前缀）
        self._reset_texture_progress()
        # TTL 让位原因（供面板/报告读取），每次导出重置。
        self.ttl_skipped_reason = ""
        self._ttl_skip_logged = False

        total_found = 0
        total_matched = 0

        for ini_file in ini_files:
            self._rabbitfx_pending = []
            self._create_cumulative_backup(ini_file, mod_export_path)

            with open(ini_file, 'r', encoding='utf-8') as f:
                content = f.read()
            # R3 的对照基线：文件读进来的原始内容（后面 content 会被拆块改写）。
            raw_content = content

            content = ''.join(line for line in content.splitlines(keepends=True)
                              if not line.strip().startswith('; MaterialRabbitFX '))

            preserved_driver_content, content = self.split_anim_driver_block_content(content)
            content = self._strip_previous_transparency_sections(content)
            preserved_tail_content = ""
            content, preserved_tail_content = self.split_auto_appended_tail_content(content)
            # Drag interaction definitions can live in the preserved tail, while
            # the body holds the draws that need to call them.
            preserved_tear_sections = set(_DRAG_TEAR_TTL_SECTION_RE.findall(preserved_tail_content))

            preamble_lines, sections = self._parse_ini_content(content)

            sections['_config_path'] = mod_export_path
            self._current_ini_file = ini_file
            self._prewarm_material_sources(sections)

            transparency_sections_to_add = OrderedDict()
            used_swap_keys = set()
            material_group_to_swapkey = {}
            base_swap_var = self.material_switch_var
            match = re.match(r'(\$\w+?)(\d+)', base_swap_var)
            swap_key_prefix = match.group(1) if match else base_swap_var
            next_swap_key_num = int(match.group(2)) if match else 0

            for section_name in self._material_target_section_names(sections):
                next_swap_key_num = self.process_texture_override_section(
                    section_name, sections,
                    material_group_to_swapkey, swap_key_prefix, next_swap_key_num,
                    used_swap_keys, transparency_sections_to_add,
                    preserved_tear_sections=preserved_tear_sections,
                )

            del sections['_config_path']

            # 原神 GIMI ORFix 适配：只有检测到 ORFix 写法的段才会被重排，
            # 绝区零(ZZZ)/崩铁/NTEMI 等其它游戏的段落原样通过。
            _orfix_adapter = _load_gimi_orfix_adapter()
            if _orfix_adapter is not None:
                for _section_name in list(sections.keys()):
                    if not str(_section_name or "").lower().startswith("[textureoverride"):
                        continue
                    _section_lines = sections[_section_name]
                    if _orfix_adapter.uses_orfix(_section_lines):
                        sections[_section_name] = _orfix_adapter.place_orfix_runs(
                            _section_lines
                        )

            for _section_name in list(sections.keys()):
                if not str(_section_name or "").lower().startswith("[textureoverride"):
                    continue
                _section_lines = sections[_section_name]
                _slot_alias_map = self._collect_section_zzmi_slot_alias_map(_section_lines)
                sections[_section_name] = self._normalize_zzmi_slot_lines(
                    _section_lines,
                    slot_alias_map=_slot_alias_map,
                )

            self.define_swapkeys_in_sections(sections, used_swap_keys)

            # dHash 材质绑定是逐绘制生效的：序列化前按绘制单元补快照/还原，
            # 开关关闭时本方法直接返回，不产生任何新行。
            self._apply_snapshot_restore_to_sections(sections)

            new_content = self._serialize_ini_content(
                preamble_lines,
                sections,
                transparency_sections=transparency_sections_to_add,
                preserved_tail_content=preserved_tail_content,
                preserved_driver_content=preserved_driver_content,
            )
            # R3：落盘前自校验。只判「本节点把结构改坏」——改前就配平、改后不配平，
            # 或改前已坏而改后更差，都回滚并抛错；改前已坏的段打 WARN 后跳过。
            unbalanced_input, relocated_gates = self._guard_material_switch_rewrite(
                ini_file, raw_content, new_content
            )

            with open(ini_file, 'w', encoding='utf-8', newline='\n') as f:
                f.write(new_content)
            # 成功落盘：取证备份不再需要（失败回滚路径会留着它）。
            self._discard_matswitch_backup(ini_file)
            self._warn_unbalanced_input_sections(
                ini_file, unbalanced_input, relocated_gates
            )

            final_sections = self._parse_ini_content(new_content)[1]
            records = []
            for record in self._rabbitfx_pending:
                for name, section_lines in final_sections.items():
                    if record['marker'] in [line.strip() for line in section_lines]:
                        records.append({**record, 'section': name})
            _rabbitfx_outputs[os.path.normcase(os.path.abspath(ini_file))] = records

        _LOG.info(f"   ✅ 材质转资源节点执行完成")


class SSMTNode_PostProcess_Material(SSMTNode_PostProcess_MaterialBase):
    """材质转资源（弃用壳）。

    仅保留 bl_idname 用于加载旧版蓝图文件，避免未知节点类型导致节点被
    Blender 静默丢弃。功能已完全被「材质转资源pro」覆盖；addon 注册/文件
    加载后会自动迁移为 pro 节点（见 node_postprocess_custom_material_assign
    的 _migrate_legacy_material_nodes）。
    """
    bl_idname = 'SSMTNode_PostProcess_Material'
    bl_label = '材质转资源（已弃用）'
    bl_description = '已弃用：功能已被「材质转资源pro」完全覆盖，打开/保存后会自动迁移为 pro 节点。'

    def draw_buttons(self, context, layout):
        layout.label(
            text='已弃用：请改用「材质转资源pro」（本节点将自动迁移并转换）',
            icon='ERROR',
        )


classes = (
    MaterialPrefixItem,
    DetectedMaterialItem,
    SSMT_OT_MaterialDetectAddPrefix,
    SSMT_OT_MaterialDetectAddCustomPrefix,
    SSMT_OT_MaterialDetectRemovePrefix,
    SSMT_OT_MaterialDetect,
    SSMT_OT_MaterialDetectClear,
    SSMTNode_PostProcess_Material,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

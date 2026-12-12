# 蓝图基础设施

## 入口和支持模块

| 任务 | 仓库相对源码路径 | 对 BLMCP 操作的意义 |
| --- | --- | --- |
| 节点、插座及树注册 | `blueprint/__init__.py`、`blueprint/node_base.py`、`blueprint/node_menu.py` | 节点菜单按普通树和动画子树分开。部分模块按可选项注册，加载失败时以当前实例为准。 |
| 导出与链路遍历 | `blueprint/export_helper.py`、`blueprint/chain_traverser.py`、`blueprint/model.py`、`blueprint/preprocess.py` | 负责入口节点发现、物体身份解析、临时工作网格、后处理顺序与导出入口。 |
| 直出、后台、多文件和缓存 | `blueprint/direct_export*.py`、`blueprint/preprocess_parallel.py`、`blueprint/preprocess_cache.py`、`blueprint/export_background.py`、`blueprint/export_parallel.py` | 是导出路径或实现模块。使用现有节点和公开导出操作选择对应路径。 |
| 变量与驱动收集 | `blueprint/variable_registry.py`、`blueprint/anim_driver_collector.py`、`blueprint/anim_driver_preview.py` | 导出时分配或规范变量，处理动画段拓扑、重名及预览烘焙。 |
| 材质、物理与预览子模块 | `blueprint/flow_light_*.py`、`blueprint/drag_*.py`、`blueprint/bone_physics_*.py`、`blueprint/node_bone_physics*.py`、`blueprint/fluid_*.py`、`blueprint/panel_preview_runtime.py` | 对应说明卡覆盖这些子功能。骨骼物理、EFMI 拖拽、流体预览等由节点按钮或字段进入。 |
| 预设与辅助菜单 | `blueprint/node_preset.py`、`blueprint/node_menu.py`、`blueprint/sync.py`、`blueprint/nest_navigate.py` | 预设使用插件用户配置里的 `node_presets.json`。菜单能从选中物体建组、建内部切换、快速添加重命名／映射，或转换选中的动画链。可能使用选中对象、活动树和现有变量。 |
| NTMI 与 Velo | `blueprint/node_result_ntmi_modimp.py`、`blueprint/ntmi_*.py`、`TheHerta4_Velo_Bridge/__init__.py` | 各自有工作空间依赖、导出和兼容后处理逻辑。Velo 是可选独立插件。 |

## 编辑器自带节点

- `NodeFrame` 仅用于布局，可将节点的 `parent` 指向它并调整位置。没有功能端口，导出需要的逻辑仍由实际连线决定。
- `NodeReroute` 用于整理既有连线。普通物体、后处理和动画的遍历各自识别转接路径。跨多个树用节点自己的树引用。需要让自动配置易核对时，可先直接连接，再为布局加转接。

## 文件和对象的边界

- 放置节点会创建蓝图数据。本技能的空白环境逐个创建检查没有观察到新 Object、Mesh、Collection、Material、Action 或 Text。
- 绑定或扫描可能刷新列表和已有数据。视口预览、顶点组应用、骨骼编号、动画拆分和模拟烘焙都有单独的副作用，以各节点说明为准。
- 导出前处理可创建并清理临时合集、克隆、评估网格及合并结果。节点备注中的「运行时」指游戏或 Mod 加载器读取的 INI、Buffer、贴图、shader 和 UI 资源。
- 常规后处理从实际 `Generate Mod` 的 `Post Process` 收集可达的非静音节点，支持转接和嵌套树。旧版兼容入口还有回溯路径，新图按标准端口连接。
- `blueprint/deform_chain.py` 调整特殊执行顺序。启用骨骼矩阵时，同一批参与的多文件、形态键、扩展、材质、骨骼矩阵、拖拽、流体按该顺序排。物体消融排在常规绘制配置之后，文本追加先于缓冲区清理。资源读写依赖仍需在蓝图中显式表达。
- 动画驱动在同一个子图里按连接分段，对每段做拓扑排序。跨节点控制依靠实际变量名称；连接表示执行顺序，并不自动授予写入其他节点所有变量的权限。避免闭环，核对有多个写入方的变量。

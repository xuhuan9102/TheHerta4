# 材质转资源 Pro

`SSMTNode_PostProcess_CustomMaterialAssign` · Blender 标签「材质转资源pro」

从指定部件的材质名称、贴图和切换分组生成导出绑定。也提供有适配器的纯贴图模式。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

主输出后接 `Input`；作为 RabbitFX Pro、Glow FX 或 TTL 的上游时先完成本节点的贴图资源。填 `target_items[].target_object` 及 `binding_mode`，按需设置 `switch_groups` 或全局模式，核对关键材质命名、DDS 选项和槽位。添加选中物体、扫描分组等操作需要正确的节点树和选择。

## 场景与导出产物

单独放置时只新增节点配置。导出写纹理、材质资源引用、绘制段和切换变量。材质切换预览直接换现有网格的材质槽，退出使用 `ssmt.custom_material_preview_restore_all` 恢复。

## 验证

检查实际 GameType 的贴图槽位、对象匹配和目标 `[mesh:...]`，尤其是共享材质、多层对象名和 EFMI 的纯贴图配置。

实现文件为仓库中的 `blueprint/node_postprocess_custom_material_assign.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_CustomMaterialAssign`。

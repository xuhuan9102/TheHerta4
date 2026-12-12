# RabbitFX 贴图后处理（已弃用）

`SSMTNode_PostProcess_Glow` · Blender 标签「RabbitFX贴图后处理（已弃用）」

旧蓝图的兼容壳，保留节点类型用于读取 `.blend`。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

已有 `Input → Output` 可读取。迁移时记录原连线和设置，按 `材质转资源 Pro → RabbitFX 贴图后处理 Pro` 重建，这个旧节点不会自动迁移。

## 场景与导出产物

单独放置时只新增节点配置。旧节点的导出入口输出弃用信息并跳过。

## 验证

重新绑定每个目标物体、发光／裁切资源和对应参数，验证迁移后的 INI。

实现文件为仓库中的 `blueprint/node_postprocess_rabbitfx.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_Glow`。

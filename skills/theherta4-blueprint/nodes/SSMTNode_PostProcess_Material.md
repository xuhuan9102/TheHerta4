# 材质转资源（已弃用）

`SSMTNode_PostProcess_Material` · Blender 标签「材质转资源（已弃用）」

加载旧 `.blend` 时保留原节点类型，用于迁移到 Pro。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

新配置直接使用 `CustomMaterialAssign`。已有旧节点让官方迁移流程处理，再读回连线与目标列表。

## 场景与导出产物

单独放置时只新增节点配置。文件加载或注册阶段可能把旧节点换成 Pro，并迁移对应连线。

## 验证

核对迁移位置、节点类型、资源所用的部件和材质槽。

实现文件为仓库中的 `blueprint/node_postprocess_material.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_Material`。

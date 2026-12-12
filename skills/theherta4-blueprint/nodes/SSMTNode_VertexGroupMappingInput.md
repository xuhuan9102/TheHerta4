# 映射表输入

`SSMTNode_VertexGroupMappingInput` · Blender 标签「映射表输入」

从 Blender Text 引入手工或既有顶点组映射表。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

`mapping_text` 存实际 Text 名称，`target_hash` 按对象使用的 DrawIB/前缀填写。将 `Output` 接顶点组处理的 `映射表 N`。

## 场景与导出产物

单独放置时只新增节点配置。使用已有 Text，映射在后续前处理应用。

## 验证

核对文本按插件映射格式给出源组到目标组，检查映射方向和目标 hash。

实现文件为仓库中的 `blueprint/node_vertex_group_mapping_input.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_VertexGroupMappingInput`。

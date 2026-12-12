# 重命名物体

`SSMTNode_Object_Rename` · Blender 标签「Rename Object」

按规则改写所经物体的导出名称和 SSMT 身份，可用于跨 DrawIB 或 LOD 对接。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

物体/组 → `Input` → `Output` → 主输出或跨 IB。填 `rename_rules`（`search_str`、`replace_str`），按顺序写具体匹配项。需要时检查 `reverse_mapping`、`filter_objects` 与 `defer_until_after_vertex_group_process`。

## 场景与导出产物

单独放置时只新增节点配置。构建或执行导出链时可能短暂改名并维护还原记录。该节点也提供实际改名执行逻辑。

## 验证

核对每条规则的匹配范围和最终前缀，检查名称冲突及 Blender 的 `.001` 后缀。需要匹配原名的后处理时同时核对导出映射。

实现文件为仓库中的 `blueprint/node_rename.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Object_Rename`。

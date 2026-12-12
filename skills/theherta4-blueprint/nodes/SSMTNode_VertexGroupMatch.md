# 顶点组匹配

`SSMTNode_VertexGroupMatch` · Blender 标签「顶点组匹配」

比较源和目标网格上的顶点组位置／分布，生成源到目标的映射表。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

选目标 `target_object`，源填 `source_object` 或 `source_collection`，设置 `match_threshold`、形态键或 Chamfer 选项。执行 `ssmt.vertex_group_match_execute` 后，将 `Output` 接顶点组处理的 `映射表 N`。

## 场景与导出产物

单独放置时只新增节点配置。匹配会建/写映射 Text。合集源可能创建临时合并网格。开启调试会创建父 Empty、标记网格和连线曲线。快速权重编辑另建临时网格，「应用到源物体」会实际改源顶点组。

## 验证

检查 `mapping_text_name`、未匹配或一对多情况及目标 hash。按需运行清理或恢复操作，避免把调试物体填进导出入口。

实现文件为仓库中的 `blueprint/node_vertex_group_match.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_VertexGroupMatch`。

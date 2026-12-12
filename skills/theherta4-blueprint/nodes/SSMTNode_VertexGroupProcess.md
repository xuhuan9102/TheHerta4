# 顶点组处理

`SSMTNode_VertexGroupProcess` · Blender 标签「顶点组处理」

前处理阶段按一张或多张映射表重命名、合并和清理顶点组，并按配置填充和排序。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `物体` · `SSMTSocketObject`<br>`映射表 1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

`物体` 接待处理网格／组，`映射表 N` 接匹配节点或 Text 映射节点，`Output` 接后续节点或输出。必要时设 `fill_missing_groups`。映射口与物体口底层类型相同，按名字接。

## 场景与导出产物

单独放置时只新增节点配置。实际执行会改经处理工作对象的顶点组。导出流程可能使用预处理副本，直接调用执行方法时须确认传入的是副本还是原物体。

## 验证

检查每个网格的有效 hash、匹配顺序和数字顶点组编号，再核对生成的 Blend 数据。

实现文件为仓库中的 `blueprint/node_vertex_group_process.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_VertexGroupProcess`。

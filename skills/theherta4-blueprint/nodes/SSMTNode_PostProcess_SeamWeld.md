# 接缝焊接

`SSMTNode_PostProcess_SeamWeld` · Blender 标签「接缝焊接」

在正式 Buffer 生成前，按分组焊接手动标记过缝合边的顶点。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

该节点通过后处理链挂到主输出供导出前读取。先在网格编辑模式确实标记需要的 seam，再填 `groups[].objects[].object_name` 与 `weld_threshold`。跨组各自处理。

## 场景与导出产物

单独放置时只新增节点配置。在能读取该配置的导出前处理上改变工作网格拓扑。`execute_postprocess` 只打印摘要。

## 验证

核对 seam 标记、分组顺序、对象名和阈值单位，检查导出网格顶点数、接缝与形态键数据。

实现文件为仓库中的 `blueprint/node_postprocess_seam_weld.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_SeamWeld`。

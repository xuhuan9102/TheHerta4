# 物体组

`SSMTNode_Object_Group` · Blender 标签「Group」

聚合多条物体链，便于整组接入切换、前处理和输出。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input 1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

每条支路接独立空闲 `Input N`，再把 `Output` 接下游。连线后末尾会自动补空口。多个组可以层叠。

## 场景与导出产物

单独放置时只新增节点配置。蓝图中产生一组逻辑引用。递归查看或预览可以影响视口里现有物体的可见性。

## 验证

复查所有预期物体支路以及自动多出来的空口。需要真正合并网格时以导出前处理或相应 Blender 网格操作为准。

实现文件为仓库中的 `blueprint/node_obj.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Object_Group`。

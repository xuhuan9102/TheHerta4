# 蓝图嵌套

`SSMTNode_Blueprint_Nest` · Blender 标签「Blueprint Nest」

引用同一个 blend 中另一张普通 SSMT 蓝图，向父蓝图引入可导出的物体及其链。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

将 `blueprint_name` 设为子蓝图 datablock 的精确名称。子蓝图按标准方式放对象与输出，父蓝图中将 `Output` 接物体组、切换选项或主输出。

## 场景与导出产物

单独放置时只新增节点配置。建立节点树之间的名称引用。若子蓝图含可达后处理，导出收集器也会遍历其后处理。

## 验证

核对子树类型、输出可达性及是否存在循环。动画驱动子蓝图通过专用后处理节点引用。

实现文件为仓库中的 `blueprint/node_nest.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Blueprint_Nest`。

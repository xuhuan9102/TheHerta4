# 形态键输出（旧版）

`SSMTNode_ShapeKey_Output` · Blender 标签「Generate ShapeKey Buffer」

旧版形态键配置与 Buffer 流程的终点。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Group 1` · `SSMTSocketObject` |
| 输出 | 无 |

## 接线与配置

将一个或多个 `Shape Key.Output` 接到独立 `Group N`。无输出口。正常物体链和当前主导出节点须另行就绪。

## 场景与导出产物

单独放置时只新增节点配置。旧版路径收集形态键和按键信息，是否生成相应资源取决于导出器。

## 验证

打开既有图时核对旧设置和导出产物。新建主图使用 `Generate Mod.Post Process` 接「形态键配置」。

实现文件为仓库中的 `blueprint/node_shapekey.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_ShapeKey_Output`。

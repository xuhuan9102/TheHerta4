# 形态键（旧版）

`SSMTNode_ShapeKey` · Blender 标签「Shape Key」

为旧蓝图声明一个已有形态键的导出名称、快捷键和注释。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

填写 `shapekey_name`、可选 `key`/`comment`，`Output` 接旧版形态键输出的空闲 `Group N`。保留既有图的上下文，新建运行时驱动用「形态键配置」。

## 场景与导出产物

单独放置时只新增节点配置。增加旧流程的配置项。网格本身需要已有同名形态键。

## 验证

核对键名完全匹配和当前 GameType 的旧版形态键兼容性。

实现文件为仓库中的 `blueprint/node_shapekey.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_ShapeKey`。

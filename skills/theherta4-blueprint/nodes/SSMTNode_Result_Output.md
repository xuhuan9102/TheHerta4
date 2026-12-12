# Mod 输出

`SSMTNode_Result_Output` · Blender 标签「Generate Mod」

普通 TheHerta4 蓝图的导出终点，组织工作空间的前处理、Buffer/INI 生成及相连后处理。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Group 1` · `SSMTSocketObject` |
| 输出 | `Post Process` · `SSMTSocketPostProcess` |

## 接线与配置

物体链接空的 `Group N`，从 `Post Process` 接后处理节点的 `Input`。通过输出操作 `ssmt.generate_mod_blueprint` 启动。输出目录和复制修改器等选项在节点树或 `scene.global_properties`。

## 场景与导出产物

单独放置时只新增节点配置。导出可创建临时前处理合集和对象副本并清理，外部写出对应 GameType 的文件。连接节点本身不触发导出。

## 验证

核对活动蓝图、GameType、根工作空间、导出模式与目录。验证实际 INI、Buffer、贴图和所需后处理节点。

实现文件为仓库中的 `blueprint/node_obj.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Result_Output`。

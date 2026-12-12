# Velo Mod（实验性）

`SSMTNode_VeloExportBridge` · Blender 标签「Velo Mod（实验性）」

可选独立桥接插件提供的出口，调用 Velo Tools 当前工作空间，然后执行其支持的 TheHerta4 后处理。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `物体` · `SSMTSocketObject` |
| 输出 | `Post Process` · `SSMTSocketPostProcess` |

## 接线与配置

启用 TheHerta4 Velo Bridge 和 Velo Tools。多条物体链先汇入 `Group`，再接桥接 `物体`；兼容后处理从 `Post Process` 下接。调用 `ssmt.velo_bridge_execute` 时指定实际 `tree_name` 和 `node_name`。

## 场景与导出产物

单独放置时只新增节点配置。导出临时创建 `VeloBridge_Export` 和相应 Component 子合集，临时链接已有网格，结束时恢复 Velo 配置和清理。

## 验证

对象有效名称需要匹配 `Component N`，并且对应 Velo 元数据合集。检查 Velo 当前游戏、工作空间和生成路径。桥接拥有自己的后处理收集和兼容性判断。

实现文件为仓库中的 `TheHerta4_Velo_Bridge/__init__.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_VeloExportBridge`。

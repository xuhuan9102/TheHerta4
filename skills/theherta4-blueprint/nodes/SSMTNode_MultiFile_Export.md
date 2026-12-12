# 多文件导出

`SSMTNode_MultiFile_Export` · Blender 标签「多文件导出」

按 `object_list` 选择不同网格样本进行多轮导出，常用于逐帧网格动画。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

填有序样本列表，可从已有合集解析。`Output` 接组或 `Generate Mod`。从动画生成样本前设 `split_start_frame`、`split_end_frame`，按需求设置精确采样、线性插值或 `direct_export_mode`。运行时播放另接后处理「多文件配置」。

## 场景与导出产物

单独放置时只新增节点配置。手动添加样本只引用已有物体。执行 `ssmt.multifile_export_split_animation` 会按帧创建评估网格副本和目标合集，同名目标中的已有样本可能被替换。

## 验证

核对序号、帧范围、对象拓扑与导出模式。仅在需要生成样本时运行拆分。

实现文件为仓库中的 `blueprint/node_multifile_export.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_MultiFile_Export`。

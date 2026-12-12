# 形态键动画序列

`SSMTNode_AnimDriver_ShapeKeySequence` · Blender 标签「形态键动画序列」

采样目标形态键的 Blender 时间线，把每个形态键的逐帧数值转换成运行时播放。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

绑定 `target_object` 或 `target_objects`，从真实网格读取形态键，指定 `frame_start`/`frame_end` 后做帧值采样。`shapekey_items` 保留 `name`、`variable`、`frame_values_csv`。常接 `运行时间.链输出`，可用默认／自定义暂停变量控制。

## 场景与导出产物

单独放置时只新增节点配置。采样读取当前 Blender 动画，保存曲线采样到节点数据。导出写入对应变量的时序逻辑。

## 验证

检查各项有效帧数、变量和主图「形态键配置」一一对应，以及循环、往返、保持末值及下游交接。

实现文件为仓库中的 `blueprint/anim_driver_shapekey_seq.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_ShapeKeySequence`。

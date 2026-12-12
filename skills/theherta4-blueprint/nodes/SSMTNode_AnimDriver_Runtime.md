# 运行时间

`SSMTNode_AnimDriver_Runtime` · Blender 标签「运行时间」

根据运行时系统时间与 `fps` 计算帧计数，为按帧推进的节点提供时钟。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

只放在标记 `is_animation_driver` 的子蓝图中，通常作为 `链输出 → 索引播放/往返播放/计时触发` 的上游。配置 `fps`、`playback_rate`，从 `custom_frame_variable_name` 或分配值读取真实帧变量。

## 场景与导出产物

单独放置时只新增节点配置。导出 INI 中的帧变量和计时逻辑。其它驱动的 Blender 预览可用它推导预览 FPS。

## 验证

同一条路径通常使用一份时钟，避免同名时钟争用，确认变量实际被下游引用。

实现文件为仓库中的 `blueprint/anim_driver_runtime.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_Runtime`。

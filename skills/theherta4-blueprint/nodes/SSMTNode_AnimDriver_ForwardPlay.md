# 索引播放

`SSMTNode_AnimDriver_ForwardPlay` · Blender 标签「索引播放」

按帧推进一个索引区间，驱动多文件帧、贴图档位、切换变量或连续形态键。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

`运行时间 → 索引播放`，可续接下一段。填 `frame_start`/`frame_end`、`driven_variable` 或 `driven_variable_list`、时长及循环／保持末值选项。连续形态键模式要绑定 `continuous_target_object`，刷新并核对 `continuous_shape_key_items`。

## 场景与导出产物

单独放置时只新增节点配置。导出变量更新和可选形态键权重控制。`ssmt.anim_driver_preview_bake` 可在 Scene 或形态键数据上新增 Action/关键帧和预览属性。

## 验证

核对播放方向、循环、暂停变量以及下游启动条件。变量须由主图真实消费者使用。

实现文件为仓库中的 `blueprint/anim_driver_forward_play.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_ForwardPlay`。

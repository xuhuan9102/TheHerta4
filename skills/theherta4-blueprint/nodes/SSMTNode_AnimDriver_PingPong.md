# 往返播放

`SSMTNode_AnimDriver_PingPong` · Blender 标签「往返播放」

在区间两端折返写索引，用于来回播放或反向优先的连续变形。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

从运行时间或上一驱动接 `链输入`，`链输出` 可交接下一段。设置起止值、`play_total_duration`、`reverse_playback`、`loop_playback`、驱动变量，连续形态键按节点列表映射。

## 场景与导出产物

单独放置时只新增节点配置。导出方向和索引变量。按需烘焙 Blender 预览时可新增 Action、关键帧和 Scene 自定义预览属性。

## 验证

检查端点、往返时长和末端交接行为。接续其他节点时核对循环是否受链语义影响。

实现文件为仓库中的 `blueprint/anim_driver_pingpong.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_PingPong`。

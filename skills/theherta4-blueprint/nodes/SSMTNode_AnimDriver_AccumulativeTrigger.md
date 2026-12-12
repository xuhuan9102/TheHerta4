# 累计触发

`SSMTNode_AnimDriver_AccumulativeTrigger` · Blender 标签「累计触发」

在条件满足时按时钟累加计量，达到各阈值时给指定变量赋值，最后一个阈值完成后重置。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

从运行时间接入，配 `accumulator_variable`、`condition_list` 的变量／算子／比较值／累计量，`target_list` 的阈值／变量／赋值。需要启动控制时接开关并对齐暂停变量。

## 场景与导出产物

单独放置时只新增节点配置。导出累计计数、周期状态与目标赋值 INI。

## 验证

核对每个有效阈值、最终复位及同一帧满足多个累计条件时的合计量。

实现文件为仓库中的 `blueprint/anim_driver_accumulative_trigger.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_AccumulativeTrigger`。

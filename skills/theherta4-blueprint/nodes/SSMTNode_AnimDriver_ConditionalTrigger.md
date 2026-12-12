# 条件触发

`SSMTNode_AnimDriver_ConditionalTrigger` · Blender 标签「条件触发」

逐帧检查变量条件，成立与不成立可分别给不同变量赋值。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

在驱动子图接入需要的执行链。`condition_list` 配变量比较，`logic_operator` 选 `AND`/`OR`，配置 `target_list` 和可选 `else_target_list`，并核对暂停门控。

## 场景与导出产物

单独放置时只新增节点配置。导出条件分支，每帧按当前条件执行。

## 验证

确认条件成立或不成立时即使长时间重复赋值也符合预期。它与主蓝图给整个 DrawIB 加门控的「条件判断」作用范围不同。

实现文件为仓库中的 `blueprint/anim_driver_conditional_trigger.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_ConditionalTrigger`。

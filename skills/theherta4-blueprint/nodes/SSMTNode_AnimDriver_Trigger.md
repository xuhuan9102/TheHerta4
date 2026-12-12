# 计时触发

`SSMTNode_AnimDriver_Trigger` · Blender 标签「计时触发」

运行态按连接的时钟和播放速率定期给目标变量赋值。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

`运行时间.链输出 → 链输入`。`target_list` 添加 `variable_name`／`trigger_value`，核对 `default_paused`/`custom_paused_var`。由动画驱动开关或上段控制启动。

## 场景与导出产物

单独放置时只新增节点配置。生成 INI 的帧取模触发。可在多个周期写目标变量。

## 验证

检查目标必须是实际被消费的变量，并读回运行门控的取值语义。计时触发可重复触发，使用能承受重复赋值的目标。

实现文件为仓库中的 `blueprint/anim_driver_trigger.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_Trigger`。

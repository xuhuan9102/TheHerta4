# 动画驱动开关

`SSMTNode_AnimDriver_Toggle` · Blender 标签「动画驱动开关」

用运行时按键触发对一个或多个暂停变量的切换。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

放在驱动子图中，可在同一执行段连线，真正受控对象通过 `pause_target_list[].variable_name` 指定。配置 `key_binding`、`switch_type` 和 `toggle_values`，从目标节点读取其实际暂停变量。

## 场景与导出产物

单独放置时只新增节点配置。导出 `[Key…]` 和赋值，按键作用在游戏内。

## 验证

核对按键、切换取值以及每个目标 `default_paused` 对应的运行态。名字带 paused 的若干变量采用 `1=运行`。

实现文件为仓库中的 `blueprint/anim_driver_toggle.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_Toggle`。

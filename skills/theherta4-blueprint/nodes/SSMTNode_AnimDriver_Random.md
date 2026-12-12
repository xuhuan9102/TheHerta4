# 随机驱动

`SSMTNode_AnimDriver_Random` · Blender 标签「随机驱动」

每帧给各目标变量生成指定范围内的伪随机值。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

通常接运行时间或由动画开关控制的支路，设 `seed`、`min_value`、`max_value` 和 `driven_variable_list[].variable_name`。

## 场景与导出产物

单独放置时只新增节点配置。导出随机状态和目标写入。该节点支持烘焙 Blender 预览 Action，按离散帧处理。

## 验证

核对每个目标的允许范围和暂停状态。多个节点驱动同一变量时检查各自门控，暂停状态不会持续每帧清零。

实现文件为仓库中的 `blueprint/anim_driver_random.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_Random`。

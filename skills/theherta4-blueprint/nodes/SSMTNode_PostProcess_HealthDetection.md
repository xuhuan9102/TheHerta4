# 血量检测（ZZZ）

`SSMTNode_PostProcess_HealthDetection` · Blender 标签「血量检测（仅限ZZZ）」

在目标角色处于前台时检测血量并将其映射到可供其他节点消费的变量或档位。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接 ZZMI/ZZZ 对应的后处理链。填 `health_target_character`、`health_param_name` 和 `health_levels`，核对血量图标／条的 VS/PS hash。其他驱动用同一导出变量。

## 场景与导出产物

单独放置时只新增节点配置。导出独立血量检测 INI 模块并更新宿主配置。运行时角色退到后台时保留上次结果。

## 验证

确认目标角色 UI 捕获匹配、档位边界和变量名，检查独立文件有实际生成。

实现文件为仓库中的 `blueprint/node_postprocess_health.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_HealthDetection`。

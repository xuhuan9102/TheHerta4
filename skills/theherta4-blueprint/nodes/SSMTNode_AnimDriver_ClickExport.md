# 点击计数导出

`SSMTNode_AnimDriver_ClickExport` · Blender 标签「点击计数导出」

将主蓝图拖拽区域的运行时点击计数接入驱动变量，也可按 `click_values` 序列在点击边沿赋值。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `链输入` · `SSMTSocketAnimDriver` |
| 输出 | `链输出` · `SSMTSocketAnimDriver` |

## 接线与配置

节点放在动画驱动子图。主图的输出链同时启用「拖拽交互」相应驱动，并用「动画驱动蓝图」引用本子图。`click_zone_id` 绑定已配置区域，填 `click_target_list[].variable_name`，选择 `cycle_length` 和可选 `click_values`。

## 场景与导出产物

单独放置时只新增节点配置。导出点击缓冲回读和变量仲裁。场景区域 Empty 由主蓝图拖拽节点的区域创建操作负责。

## 验证

核对实际区域 ID、拖拽的命名空间与输出资源。缺少可用拖拽驱动或受控变量时不会生成有效段。

实现文件为仓库中的 `blueprint/anim_driver_click_export.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_AnimDriver_ClickExport`。

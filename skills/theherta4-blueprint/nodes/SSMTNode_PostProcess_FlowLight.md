# 模型流光描边

`SSMTNode_PostProcess_FlowLight` · Blender 标签「模型流光描边」

在选定 ZZZ 网格绘制上加边缘光或表面流光，沿用原材质遮挡。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

将节点接材质资源已经确定的后处理下游，`flow_objects[].object_name` 填导出网格，选 `effect_mode`、流动轴／区间、速度、色彩与强度，按需设 `key_toggle`、材质 PS。

## 场景与导出产物

单独放置时只新增节点配置。生成流光相关 shader、材质复用绑定和游戏内开关。

## 验证

核对实际对象名在导出绘制段中命中，且 shader 路径与所用 GameType 相容。

实现文件为仓库中的 `blueprint/node_postprocess_flow_light.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_FlowLight`。

# 物体消融

`SSMTNode_PostProcess_Dissolve` · Blender 标签「物体消融」

为 ZZMI DX11 目标提供随物体切换触发的整体消融或网格破坏效果。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

物体链保留 `ObjectSwap`；本节点在 `Post Process` 下游。`targets[].object` 绑定参与的网格，选 `mode`、方向、时长、边缘颜色或碎片参数。需要方向对象时执行 `ssmt.dissolve_create_arrow` 并调整朝向。

## 场景与导出产物

单独放置时只新增节点配置。方向操作创建名为 `物体消融方向` 的箭头 Empty。导出在最终绘制段附加所需效果资源和 INI。

## 验证

检查目标确实参与可识别的物体切换，配置只针对 ZZMI DX11。导出器会把消融排到常规材质和可见性配置之后。

实现文件为仓库中的 `blueprint/node_postprocess_dissolve.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_Dissolve`。

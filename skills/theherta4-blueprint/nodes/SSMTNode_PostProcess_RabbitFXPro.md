# RabbitFX 贴图后处理 Pro

`SSMTNode_PostProcess_RabbitFXPro` · Blender 标签「RabbitFX贴图后处理pro」

复用材质导出已有的 Glow/FX 贴图，为选中部件配置发光、呼吸、同步、缓冲区模式或颜色偏移。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

`材质转资源 Pro.Output → Input`。`target_items[].target_object` 精确选对象，设发光／呼吸等属性。多个阶段可串联，给每个节点明确目标范围。

## 场景与导出产物

单独放置时只新增节点配置。可选 Blender 预览会交换现有对象材质、生成临时预览材质并在退出时清理。导出改目标绘制、效果资源和调用。

## 验证

检测目标实际含 Glow/FX 资源并符合 `fx_profile`。检查多节点目标重叠、同步源与配置的运行时适配。

实现文件为仓库中的 `blueprint/node_postprocess_rabbitfx_pro.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_RabbitFXPro`。

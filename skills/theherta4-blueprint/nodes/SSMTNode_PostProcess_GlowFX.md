# Glow FX 着色器

`SSMTNode_PostProcess_GlowFX` · Blender 标签「Glow FX着色器」

沿用 RabbitFX 风格的目标和贴图选择，生成专用 GlowFX 发光，可配置原生表面流动、强度和面板滑块。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

通常 `材质转资源 Pro → GlowFX`。`target_items` 绑定网格，配置发光参数及 `halo_radius`/`emission_only`，按兼容游戏决定是否启用原生表面流动和开关。

## 场景与导出产物

单独放置时只新增节点配置。预览可能切换或生成材质预览配置并作用到目标网格。正式导出使用 GlowFX 专用内核写资源和 INI。

## 验证

核对选中的 GameType、发光遮罩和部件命中。专用内核会跳过 RabbitFX 的 W-Engine 同步与 ColorShift。

实现文件为仓库中的 `blueprint/node_postprocess_glow_fx.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_GlowFX`。

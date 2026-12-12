# TTL 贴图后处理

`SSMTNode_PostProcess_TTL` · Blender 标签「TTL 贴图后处理」

调整 EFMI 原生 TTL 的发光、呼吸灯和半透明遮罩。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接在材质／贴图注入之后。按目标设置 `enable_glow`、`glow_mode`、`glow_brightness`，按需启用 `override_ttl_mask`、`override_ttl_alpha`。逐项读回 TTL 通道和 alpha。

## 场景与导出产物

单独放置时只新增节点配置。改写 EFMI INI 中的原生 TTL 参数，导出 Runtime 负责显示。

## 验证

确认当前逻辑为 EFMI，目标对应绘制确有 TTL 绑定，并核对遮罩通道和 alpha 覆盖是否符合预期。

实现文件为仓库中的 `blueprint/node_postprocess_ttl.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_TTL`。

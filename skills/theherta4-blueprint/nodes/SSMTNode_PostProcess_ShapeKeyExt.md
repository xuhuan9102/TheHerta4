# 形态键扩展配置

`SSMTNode_PostProcess_ShapeKeyExt` · Blender 标签「形态键扩展配置」

为上游形态键变量加播放分组、自动播放、速度区间和可选滑块 UI。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

`形态键配置.Output → Input`。填 `play_group_entries` 的对象与形态键、`play_group_settings` 的分组和播放数据，检查播放速度与开关。复用组合面板时配合其面板来源设置。

## 场景与导出产物

单独放置时只新增节点配置。生成运行时播放控制与可选面板资产，可就地刷新指定 INI。

## 验证

核对每组真实写入的形态键变量、起止帧和区间，避免两个节点同时生成同一滑块面板。

实现文件为仓库中的 `blueprint/node_postprocess_shapekey_ext.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_ShapeKeyExt`。

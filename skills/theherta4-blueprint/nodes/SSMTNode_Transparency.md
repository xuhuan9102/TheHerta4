# 透明贴图

`SSMTNode_Transparency` · Blender 标签「透明贴图」

按连线给 ZZMI 或 APMI 的指定物体配置 TTL 透明绘制。插件检测到这个节点时，会由蓝图物体路径确定透明作用范围。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input 1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

物体/组 → `Input N` → `Output` → 主输出。`mode=TEXTURE` 自动引用各物体所属 IB 的 Diffuse，配置 `mask_channel` 和 `mask_invert`。`mode=ALPHA` 使用 `alpha` 常量。两种模式均有 `brightness`。

## 场景与导出产物

单独放置时只新增节点配置。导出在支持此配置的材质与运行时路径设置透明度。场景里没有透明代理物体。

## 验证

确认 GameType、对象链和 Diffuse 绑定。EFMI 原生 TTL 由「TTL 贴图后处理」配置。

实现文件为仓库中的 `blueprint/node_transparency.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Transparency`。

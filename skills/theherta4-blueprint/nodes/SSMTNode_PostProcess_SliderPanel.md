# 滑块面板

`SSMTNode_PostProcess_SliderPanel` · Blender 标签「滑块面板」

扫描已输出的形态键强度变量，为游戏内交互生成滑块 UI。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

连接在形态键配置或扩展后。设置 `check_hash`、`match_index_count`、帮助／重置／缩放按键。若使用切换＆滑块面板来呈现同一组变量，应合并至那个面板。

## 场景与导出产物

单独放置时只新增节点配置。导出 INI、`draw_2d.hlsl` 及相关图片，按配置产生备份。

## 验证

核对 INI `[Constants]` 中确有节点能识别的强度变量（如 `$Freq_…`），并检查 UI 的宿主可见性门控。

实现文件为仓库中的 `blueprint/node_postprocess_slider.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_SliderPanel`。

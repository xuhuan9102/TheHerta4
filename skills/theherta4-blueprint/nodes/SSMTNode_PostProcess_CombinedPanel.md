# 切换＆滑块面板

`SSMTNode_PostProcess_CombinedPanel` · Blender 标签「切换＆滑块面板」

整合游戏内物体切换按钮和形态键滑块，复用物体切换面板与形态键扩展的数据路径。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

通常接 `形态键配置 → 形态键扩展配置 → 本节点`。仅做物体切换时让主物体链包含 `ObjectSwap`，在本节点扫描对应切换项。按需启用 `slider_use_slider_panel`、绑定 `slider_target_object` 或填写检测 hash，并配置按钮、布局、图片。

## 场景与导出产物

单独放置时只新增节点配置。输出游戏内面板的 INI、shader、图像资源。预览生成独立临时文件，按钮可预览已有物体或相关设置。

## 验证

核对扫描到的变量、按钮状态数、滑块变量、宿主检测 hash。已有旧面板时避免两节点同时接管同一个面板块。

实现文件为仓库中的 `blueprint/node_postprocess_swap_panel.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_CombinedPanel`。

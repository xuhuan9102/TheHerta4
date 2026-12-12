# UI 面板注入

`SSMTNode_PostProcess_UIPanel` · Blender 标签「UI面板注入」

把网页 UI 构造器输出的 INI 与 `res`/`font` 文件并入 Mod。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接后处理链。用 `panel_name` 区分实例，`panel_folder` 指向已存在的构造器产物目录。需要刷新已导出面板时用 `ssmt.refresh_ui_panel_export_section`。

## 场景与导出产物

单独放置时只新增节点配置。复制 UI 资源并追加 INI 面板标记块。面板显示在游戏里。

## 验证

核对解析的 UI 源文件、字体／图像资源和每个面板名的唯一性。

实现文件为仓库中的 `blueprint/node_postprocess_ui_panel.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_UIPanel`。

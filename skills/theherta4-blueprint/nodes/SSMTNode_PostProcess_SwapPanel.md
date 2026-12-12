# 物体切换面板（兼容）

`SSMTNode_PostProcess_SwapPanel` · Blender 标签「物体切换面板」

把主物体链的切换变量做成游戏内按钮面板，为旧蓝图保留。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

主链保留 `ObjectSwap`，本节点挂 `Post Process` 下游。扫描变量和开关，配置按钮、图标与检测范围。新建含滑块的图使用「切换＆滑块面板」。

## 场景与导出产物

单独放置时只新增节点配置。生成运行时面板 INI 与相关资源。若操作预览，效果通过现有对象或面板预览文件呈现。

## 验证

回读每条切换变量、描述、选项数和按键，验证面板命中同一主输出。

实现文件为仓库中的 `blueprint/node_postprocess_swap_panel.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_SwapPanel`。

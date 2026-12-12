# 物体切换

`SSMTNode_ObjectSwap` · Blender 标签「物体切换」

给各输入分配游戏内显示选项，可生成循环切换、开关或按住逻辑，供快捷键或面板控制。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `选项_0` · `SSMTSocketObject`<br>`选项_1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

先设 `input_slot_count`，再按 `选项_0`、`选项_1` 等接入物体或物体组。`Output` 接下一层组或主输出。配置 `swap_type`（`cycle`/`toggle`/`hold`）、可选 `hotkey` 和 `custom_var_name`。要有隐藏档时保留明确的空选项。

## 场景与导出产物

单独放置时只新增节点配置。预览切换现有物体可见性，可退出以恢复。导出写切换变量、按键和绘制条件。

## 验证

记录档位与实际网格，回读已分配变量和条件。缩减槽位前核对尾部已有连线。

实现文件为仓库中的 `blueprint/node_swap.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_ObjectSwap`。

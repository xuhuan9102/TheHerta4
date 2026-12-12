# 多文件配置

`SSMTNode_PostProcess_MultiFile` · Blender 标签「多文件配置」

把上游多轮导出的多份样本转成游戏内顶点动画和索引控制。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

物体链用「多文件导出」提供样本，本节点接主输出后处理。`hash_values` 绑定真实目标，设 `animation_swapkey`，必要时用 `active_swapkey`/`active_value` 门控。后面可连形态键配置。

## 场景与导出产物

单独放置时只新增节点配置。导出分析帧差并生成紧凑动画 Buffer、着色器和 INI 绑定。场景样本由「多文件导出」的拆分操作负责。

## 验证

检查 `Meshes_*` 等实际样本输入、帧数与索引变量范围，以及每帧是否基于相同对象与布局。

实现文件为仓库中的 `blueprint/node_postprocess_multifile.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_MultiFile`。

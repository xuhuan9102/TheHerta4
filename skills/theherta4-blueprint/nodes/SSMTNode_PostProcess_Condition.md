# 条件判断

`SSMTNode_PostProcess_Condition` · Blender 标签「条件判断」

给选中物体所属 DrawIB 的整组已登记导出段加门控。条件不满足时该组配置失效，游戏恢复原生绘制。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

在相关节点之后接入后处理。`condition_objects[].object_name` 填本次导出的对象，`condition_list` 配置哈希和可选 index count，或变量、比较运算和阈值。给「跳过」段加门控时接 `Skip.Output → Condition.Input` 并核对 `auto_include_upstream_skip_objects`。

## 场景与导出产物

单独放置时只新增节点配置。改写本次导出的 INI 段和门控状态，覆盖同一 IB 的相关 VB、贴图等登记段。

## 验证

依赖本轮导出模型的段登记。检查影响范围是否整 IB、条件列表的 AND 语义和生成门控。只给物体一个材质或一个按键加条件时选择相应节点。

实现文件为仓库中的 `blueprint/node_postprocess_condition.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_Condition`。

# 形态键配置

`SSMTNode_PostProcess_ShapeKey` · Blender 标签「形态键配置」

将已存在的形态键输出为可独立控制或叠加的运行时变形数据。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

连接主输出后处理，若有多文件通常接在它后面，扩展配置与滑块放在之后。准备分类结果（通用路径读取 `Shape_Key_Classification` Text），核对 `shapekey_variable_items` 中名称、变量、是否导出。按目标后端选择直出、稀疏索引或通道存储等。

## 场景与导出产物

单独放置时只新增节点配置。配置和扫描可以使用 Blender Text。导出生成形态键 Buffer、shader 与 INI；基础场景形态键应提前建好。

## 验证

检查键名和目标对象、变量别名、输出采样与后端限制。需要拖拽时把分配的区域/阶段和拖拽产生的变量逐项对照。

实现文件为仓库中的 `blueprint/node_postprocess_shapekey.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_ShapeKey`。

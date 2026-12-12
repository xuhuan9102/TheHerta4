# 数据类型替换

`SSMTNode_DataType` · Blender 标签「Data Type」

按 DrawIB 替换导出所用 Buffer 类别的 D3D11 元素布局。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

物体/组 → `Input` → `Output` → 主输出。`draw_ib_match` 用逗号分隔多个 IB，`tmp_json_path` 选择含 `CategoryBufferList` 的实际 JSON。

## 场景与导出产物

单独放置时只新增节点配置。路径回调读取 JSON 并更新解析状态。导出更换匹配类别的布局，场景网格引用照常经过。

## 验证

检查 `parse_error` 为空，类别、元素和 `work_game_type` 符合目标布局。IB 不匹配时按原布局导出。

实现文件为仓库中的 `blueprint/node_datatype.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_DataType`。

# UV 偏移

`SSMTNode_PostProcess_UVOffset` · Blender 标签「UV偏移」

对指定对象的顶点区间偏移 UV 通道，可由两个运行时变量分别驱动轴向偏移。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接主输出后处理。配置 `uv_objects[].object_name`，结合导出结果确认 `start_vertex`/`end_vertex`；从 `uv_offset_variable_items` 读取自动分配或手动变量供动画驱动使用。

## 场景与导出产物

单独放置时只新增节点配置。导出修改 Texcoord 的运行时资源、绑定和着色器，场景原网格 UV 不随节点摆放变化。

## 验证

核对对象实际索引范围、Texcoord 格式和 stride、工作空间布局以及轴向变量是否正确。

实现文件为仓库中的 `blueprint/node_postprocess_uv_offset.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_UVOffset`。

# 跨 IB

`SSMTNode_CrossIB` · Blender 标签「Cross IB」

让一个 DrawIB 的物体链与另一个 DrawIB 的运行时绘制资源或绑定配合。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input 1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

物体/组 → 任一 `Input N`，`Output` 接下游。核对 `cross_ib_list` 中源和目标、`match_mode`，以及链上重命名推导的映射。EFMI 使用 `END_FIELD`，ZZMI 方法为 `VB_COPY`、`VB_COPY_CB1`、`VB_REF_SO0`、`VB_COPY_NORMAL`，由当前逻辑过滤。

## 场景与导出产物

单独放置时只新增节点配置。导出生成跨 IB 数据和 INI 资源或 VB 绑定。

## 验证

检查源和目标方向、捕获信息、IB/IndexCount 和必要的 `vb_slot_200`…`vb_slot_204`。工作空间游戏逻辑决定可用模式。

实现文件为仓库中的 `blueprint/node_cross_ib.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_CrossIB`。

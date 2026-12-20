# 骨骼矩阵控制

`SSMTNode_PostProcess_BoneMatrix` · Blender 标签「骨骼矩阵控制」

按全局顶点组号给 ZZMI 导出骨骼矩阵，支持动画骨架、层级挂接、CB1 定身和可选骨骼物理。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接 `Generate Mod.Post Process` 下游，存在变形／材质链时按多文件 → 形态键 → 材质 → 骨骼矩阵 → 拖拽组织。将 `armature` 或 `rigs[].armature` 指到真实骨架，匹配全局槽号、帧范围、宿主挂接槽、播放与帧变量。物理另配 `physics_bodies`、`physics_links` 和碰撞体。

自碰撞仅作用于 `physics_self_colliders` 名单内的动态刚体。在 3D 视图选中至少两个刚体加入名单，再核对双方的碰撞层。普通碰撞的 `allow_deep_overlap` 默认开启。自碰撞的 `allow_self_deep_overlap` 默认关闭，只有双方都开启时，深度重叠才会停止排斥。

### 按需导出定身

「启用定身快照」对应 `cb1_enabled`，默认关闭。关闭后不导出定身快捷键、变量、资源或绘制前后的快照命令。正常蒙皮和骨骼物理仍可读取当前物体变换。没有绑定骨架时也可以单独开启定身。旧蓝图如果需要保留定身，请在重新导出前勾选此项。

启用后可以设置定身变量、快捷键和「使用资源池精简定身 INI」(`cb1_use_pool`)。资源池默认关闭，保持旧版兼容。支持资源池的 ProjectBunny DX11 或 XXMI v1.4.6 可勾选此项。每笔绘制与每个骨架实例分别保留 8 次快照，超出的通道沿用当前 CB1。

## 场景与导出产物

单独放置时只新增节点配置。编号操作可实际改骨骼名。物理编辑/预览可在 `SSMT 骨骼物理胶囊` 下产生胶囊或网格碰撞体，预览也可能使用临时骨架副本。导出写骨骼矩阵、资源和着色器／INI。

## 验证

检查游戏逻辑为代码支持的 ZZMI 路径、数字骨号是否匹配 BlendIndices、各层 slot 与父子关系，以及预览停止后的清理。

实现文件为仓库中的 `blueprint/node_postprocess_bone_matrix.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_BoneMatrix`。

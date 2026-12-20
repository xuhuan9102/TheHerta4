# 拖拽交互

`SSMTNode_PostProcess_DragInteraction` · Blender 标签「拖拽交互」

给运行时网格加入抓取、拖拽回弹和戳；可按平台使用碰撞、撕裂、穿脱路径，以及点击、位移和形态键变量。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

常接多文件和形态键之后。填写真实 `hash_values`、`mod_namespace`。用 `ssmt.drag_zone_add` 创建区域，定位并调其 `ssmt_drag_zone` 半径／强度，设置包含网格和碰撞网格。需要联动时再启用相应输出（如 `enable_shapekey_drive`）。EFMI 与 ZZMI 家族分支独立，上下拖拽要求 ZZMI 合并骨架。

展开区域空物体，在「区域物理参数」编辑抓取阻尼、抓取弹簧、释放阻尼、释放弹簧、目标跟随和释放冲击。节点的「全局倍率」提供半径、强度、弹簧及阻尼调整，其中弹簧和阻尼倍率作用于各区的物理参数。EFMI 已设置区域半径时采用该值，半径倍率用于默认半径。阻尼值表示速度保留率，最终值越小阻尼越强。旧工程的物理档案会迁移到已有区域。

跨哈希碰撞时，把衣物与身体的 DrawIB 一起填入 `hash_values`，用英文逗号分隔。在区域的「包含物体」选择衣物，在「碰撞体」选择身体。确认两者在同一 INI 内、属于同一 ZZMI 合并骨架组且顶点布局兼容。需要上下穿脱时保持区域的「可穿脱」开启。

## 场景与导出产物

单独放置时只新增节点配置。加区域创建 `SSMT_DragZone_<id>` Empty。建立穿脱行程可在 `SSMT_穿脱行程` 创建起点/端点 Empty。权重预览和烘焙处理作用范围，导出写 INI 与 `res/drag_interaction` 等资源。

## 验证

核对 host hash、区域 ID、作用网格、碰撞角色、变量命名空间及蓝图中的形态键映射。只为配线时不要自动生成区域或烘焙。

实现文件为仓库中的 `blueprint/node_postprocess_draginteraction.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_DragInteraction`。

# 物体信息

`SSMTNode_Object_Info` · Blender 标签「Object Info」

引用一件已经存在的网格，把它作为前处理和导出的物体入口。对象名的 SSMT 前缀会解析出 DrawIB、IndexCount、FirstIndex 或 Component。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Object` · `SSMTSocketObject` |

## 接线与配置

将 `object_name` 赋为实际 `MESH` 的精确 Blender 名称，再把 `Object` 接到物体组、切换选项、前处理节点或 `Generate Mod.Group 1`。改用其他 DrawIB 时按已知工作空间规则使用 `object_prefix` 或重命名节点。

## 场景与导出产物

单独放置时只新增节点配置。赋值更新标签、前缀缓存和引用，导出可能产生临时预处理副本。

## 验证

回读 `get_virtual_object_name()` 或前缀相关字段，并确认网格能从主输出逆向到达。`object_id` 是当前 Blender 进程的指针缓存。

实现文件为仓库中的 `blueprint/node_obj.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Object_Info`。

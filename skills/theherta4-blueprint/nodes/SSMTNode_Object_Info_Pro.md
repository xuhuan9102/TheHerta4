# 物体信息 Pro

`SSMTNode_Object_Info_Pro` · Blender 标签「物体信息 Pro」

集中引用多件网格。导出把 `object_list` 的每项展开成一条普通物体入口，各项保留各自前缀。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | 无 |
| 输出 | `Object` · `SSMTSocketObject` |

## 接线与配置

可给同一节点逐个赋 `object_name` 让更新回调加入列表，或调用当前版本的 `_ensure_object_in_list(name)` 并核对列表。`Object` 接组、切换的单个选项、前处理或输出。需要独立处理的部件走不同链。

## 场景与导出产物

单独放置时只新增节点配置。配置增加列表引用，导出仍分别处理每个对象。

## 验证

检查每项的精确名称和虚拟前缀，核对列表中的件数。空列表使用单物体字段。

实现文件为仓库中的 `blueprint/node_obj.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Object_Info_Pro`。

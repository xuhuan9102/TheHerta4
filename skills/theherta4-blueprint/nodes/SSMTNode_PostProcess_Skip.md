# 跳过

`SSMTNode_PostProcess_Skip` · Blender 标签「跳过」

移除选定 DrawIB 的导出登记段，追加 `handling = skip`；支持对未导入的 IB 直接填捕获 hash。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接在相关写出节点下游。网格填 `skip_objects`；手动填 `manual_hash_items` 的 `hash` 及可选 `index_count`/`first_index`。只在条件成立时跳过的情形接 `Skip.Output → Condition.Input`。

## 场景与导出产物

单独放置时只新增节点配置。改写导出 INI 和已登记的段作用域，不删除 Blender 对象。

## 验证

核对选中对象与实际 DrawIB，确认匹配范围是整 hash 还是某个 index 段，条件节点也应收集到新生成的跳过段。

实现文件为仓库中的 `blueprint/node_postprocess_skip.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_Skip`。

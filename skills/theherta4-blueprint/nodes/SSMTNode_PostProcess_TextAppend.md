# 文本追加

`SSMTNode_PostProcess_TextAppend` · Blender 标签「文本追加」

把自定义 INI 内容写在配置表下方，便于保留自定义段或资源。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | 无 |

## 接线与配置

只接 `Input`，放在链尾。使用 `text_source` 选择项目 Text 或本节点的 Text，按实际模式填写 `project_text_name`/`own_text_block_name`。若还有缓冲区清理，给清理保留另一条后处理支路。

## 场景与导出产物

单独放置时只新增节点配置。文本编辑操作按需新建 Blender Text。导出改目标 INI 尾部的节点标记区。

## 验证

核对文本、段名、变量和相对文件路径。节点无 `Output`，内部排序会让该节点先于缓冲区清理执行。

实现文件为仓库中的 `blueprint/node_postprocess_text_append.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_TextAppend`。

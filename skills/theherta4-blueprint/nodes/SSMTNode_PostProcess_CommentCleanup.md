# 配置文件清理

`SSMTNode_PostProcess_CommentCleanup` · Blender 标签「配置文件清理」

把 INI 中的中文和其他非 ASCII 文本转成兼容的英文标识。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接后处理收尾，常在生成主要导出块之后。导出时用当前产物，手动处理已有 INI 时使用节点的文件字段和对应操作。

## 场景与导出产物

单独放置时只新增节点配置。改写 INI 文本。节点的 `last_mod_ini_path` 记录使用过的路径。

## 验证

确认实际写入的是指定配置表，核对被改名的段和引用能相互对应。

实现文件为仓库中的 `blueprint/node_postprocess_comment_cleanup.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_CommentCleanup`。

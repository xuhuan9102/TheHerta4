# 缓冲区清理

`SSMTNode_PostProcess_BufferCleanup` · Blender 标签「缓冲区清理」

扫描目标目录中的 INI 引用，删除未引用的 `.buf`。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

放在收尾。若同时有 `TextAppend`，用并行后处理支路挂文本节点，由插件调整运行顺序，让文本的引用先生成。配置使用本次导出目录。

## 场景与导出产物

单独放置时只新增节点配置。在文件系统实删未引用 Buffer。场景中无清理代理物体。

## 验证

核对目标目录、最终 INI 中的文件引用和删除结果，重用旧导出目录时留意其他配置依赖。

实现文件为仓库中的 `blueprint/node_postprocess_buffer_cleanup.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_BufferCleanup`。

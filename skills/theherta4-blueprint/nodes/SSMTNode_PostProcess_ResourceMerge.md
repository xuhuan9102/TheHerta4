# 贴图资源去重

`SSMTNode_PostProcess_ResourceMerge` · Blender 标签「资源合并」

合并相同或按设置相近的贴图资源，更新 INI 引用，控制未引用贴图清理。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

通常接在资源生成链和贴图替换之后。按需选 `pre_plan_dedup`（导出期可提前规划）、`use_pixel_dedup`、`use_similarity_dedup`、`similarity_threshold` 与 `clean_unreferenced_textures`。

## 场景与导出产物

单独放置时只新增节点配置。主要在文件系统合并引用、删除重复文件或清理无引用纹理。相似度合并可能改变实际使用的贴图。

## 验证

检查改写后每条 `filename` 的目标是否存在，特别注意不同贴图用途和同名跨目录资源。

实现文件为仓库中的 `blueprint/node_postprocess_resource_merge.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_ResourceMerge`。

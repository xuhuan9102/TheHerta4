# 着色器替换

`SSMTNode_ShaderReplace` · Blender 标签「Shader Replace」

把用户提供的 shader 替换配置作用到链上导出的目标，可按 hash 和相应组件限定。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input 1` · `SSMTSocketObject` |
| 输出 | `Output` · `SSMTSocketObject` |

## 接线与配置

物体/组 → `Input N` → `Output` → 主输出。用 `shader_list` 填实际 shader 文件，核对解析得到的 hash、`component_index`、`name_prefix`、`toggle_key`。需要查看文件时通过节点操作打开文本编辑器。

## 场景与导出产物

单独放置时只新增节点配置。预览／编辑可建立 Blender Text、打开编辑器或清理相关文本。导出才生成着色器替换及运行时配置。

## 验证

实读条目状态并核对目标 shader 阶段和 hash，尤其是同一物体有多个 pass 时。

实现文件为仓库中的 `blueprint/node_shader_replace.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_ShaderReplace`。

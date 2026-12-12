# PS 绑定 + IB 限定

`SSMTNode_PostProcess_PSBinding` · Blender 标签「PS绑定 + IB限定」

将指定贴图资源绑定到指定 IB/PS 绘制使用的 `ps-tN`。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接基础贴图／INI 写出之后。填 `ib_hash`、`ps_hash` 或适用的 `shader_suffix`。`ps_bindings` 每项填 `slot`、`resource_suffix`、`texture_filename` 和 `auto_copy`。

## 场景与导出产物

单独放置时只新增节点配置。导出拷贝／转换贴图并在首个有效的匹配 `TextureOverride` 写 PS 绑定，跳过只有 `handling = skip` 的占位段。

## 验证

核对精确 hash、实际生效段、槽位及文件路径，避免把绑定写到相同 IB 的错误 pass。

实现文件为仓库中的 `blueprint/node_postprocess_psbinding.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_PSBinding`。

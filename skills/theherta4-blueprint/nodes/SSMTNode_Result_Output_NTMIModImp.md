# NTMI ModImp 输出

`SSMTNode_Result_Output_NTMIModImp` · Blender 标签「NTMI ModImp Output」

NTMI 专用出口，用 ModImp 合约生成目标 Buffer 和可选 INI。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Group 1` · `SSMTSocketObject` |
| 输出 | `Post Process` · `SSMTSocketPostProcess` |

## 接线与配置

物体链 → 空闲 `Group N`。已核对兼容的后处理接 `Post Process`。配置 `mod_importer_root`（空时自动探测）、目录、`generate_ini`、`run_postprocess_nodes`，按需开启 `export_runtime_shapekeys`。使用 `ssmt.generate_ntmi_modimp_blueprint`。

## 场景与导出产物

单独放置时只新增节点配置。可构建临时导出合集树，默认清理，`keep_temp_collection_tree` 可保留。输出由合约决定，合约缺失时可按配置降级 Buffer-only。

## 验证

检查 NTMI 合约和依赖探测、具体输出目录、是否仅写 Buffer，以及后处理实际是否被允许执行。

实现文件为仓库中的 `blueprint/node_result_ntmi_modimp.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_Result_Output_NTMIModImp`。

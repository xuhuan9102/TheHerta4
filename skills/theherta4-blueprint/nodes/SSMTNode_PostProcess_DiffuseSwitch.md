# 贴图切换 V5.1

`SSMTNode_PostProcess_DiffuseSwitch` · Blender 标签「贴图切换 V5.1」

以原 Diffuse 为一个档位，追加一个或多个贴图档位并生成运行时切换。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接已有贴图资源的后面。`groups` 每组配置 `original_texture`、`new_textures[].path`、`key` 和扫描到的 `targets`（段名/hash/资源）；需要参考旧 INI 时填组对应 `ini_path`。按需求启用复制和 DDS。

## 场景与导出产物

单独放置时只新增节点配置。复制／转码贴图并向目标 INI 写档位变量、按键和资源。手动执行也可处理指定 INI。

## 验证

核对 A/B 对应关系、目标命中和每组实际档位。当前导出 INI 与用于扫描的参考 INI 可能是两个文件。

实现文件为仓库中的 `blueprint/node_postprocess_diffuse_switch.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_DiffuseSwitch`。

# 物体贴图替换与清理

`SSMTNode_PostProcess_ObjectTextureAssign` · Blender 标签「物体贴图替换与清理」

按对象匹配导出 `[mesh:...]`，按组替换 Diffuse、Normal、Light、Material，按配置清理未被 INI 引用的贴图。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接生成基础贴图绑定的节点之后。扫描蓝图导出对象，`object_entries` 关联 `mesh_match` 和 `group_index`，`texture_groups` 填实际贴图路径。批处理已有成品时明确 `ini_file_path`、`create_backup`、`clean_unreferenced`。

## 场景与导出产物

单独放置时只新增节点配置。拷贝或转换贴图到 Mod `Textures` 并改 INI。启用清理会删除实际文件，不会为替换建立场景材质对象。

## 验证

检查对象映射、每组实际替换通道及清理统计。启用清理前核对目标目录与一并存在的其他 INI。

实现文件为仓库中的 `blueprint/node_postprocess_object_texture.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_ObjectTextureAssign`。

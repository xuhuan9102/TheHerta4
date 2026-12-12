# 动画驱动蓝图

`SSMTNode_PostProcess_AnimDriver` · Blender 标签「动画驱动蓝图」

把独立子蓝图的驱动变量、执行段和按键段收集进当前 Mod INI 顶部。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

主输出 `Post Process` → `Input` → 后续节点。`blueprint_name` 填另一张 `SSMTBlueprintTreeType` 的实际名称，子树须含 `is_animation_driver=True`。也可以用 `ssmt.create_anim_driver_blueprint` 创建并绑定。

## 场景与导出产物

单独放置时只新增节点配置。创建子蓝图只新增 NodeTree datablock。导出或刷新可改现有 INI 的驱动段。

## 验证

确认子图里的驱动节点和段落数，检查被写入的变量与形态键、多文件或拖拽真正使用的变量相同。

实现文件为仓库中的 `blueprint/node_postprocess_anim_driver.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_AnimDriver`。

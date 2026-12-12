# 流体探针

`SSMTNode_PostProcess_FluidProbe` · Blender 标签「流体探针」

为兼容运行时部署 `LiquidGravityProbe`，由选定发射器产生屏幕空间流体、喷溅、积液和受力效果。

| 端口 | 新放置时的名称与类型 |
| --- | --- |
| 输入 | `Input` · `SSMTSocketPostProcess` |
| 输出 | `Output` · `SSMTSocketPostProcess` |

## 接线与配置

接宿主导出后处理，常在拖拽之后。先配置宿主 INI/hash（由输出解析或 `host_ini_path`），再通过 `emitters` 绑定网格及面或 IB 锚点，设置偏移、朝向、粒径、流速、触发键和可选力场。用 `ssmt.fluid_check_host` 核对宿主。

## 场景与导出产物

单独放置时只新增节点配置。添加发射器主要记录锚点。构建和力场预览可生成 `SSMT_FluidPreview`、`SSMT_FluidForceFields` 下的辅助网格。模拟烘焙可生成 `SSMT_FluidSim` 中的 `SSMT_FluidParticles`、形态键、动作和 Geometry Nodes。导出生成运行时 INI/资源。

## 验证

读回宿主门控和发射器命中，检查导出兼容性、资源依赖与命名空间冲突。预览对象只在明确请求预览时生成。

实现文件为仓库中的 `blueprint/node_postprocess_fluid.py`。详细属性见 [RNA 表](../rna.json) 中的 `SSMTNode_PostProcess_FluidProbe`。

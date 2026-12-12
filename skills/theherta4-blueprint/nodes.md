# TheHerta4 节点目录

共 61 个节点说明。覆盖 TheHerta4 4.4.62 的 60 个蓝图节点，以及单独启用桥接插件时的 Velo 出口。目录与节点菜单、注册模块和兼容旧蓝图保留类型共同核对。

端口和 RNA 来自归档此次说明时，在独立 Blender 5.0.1 中加载该仓库的插件、逐个创建所有节点的结果。物体链与特殊操作的效果依据该版本源码，实际导出结果仍由当前 GameType、已安装依赖和工作空间决定。

## 物体、前处理与导出（20）

| 节点 | Blender 类型 |
| --- | --- |
| [物体信息](nodes/SSMTNode_Object_Info.md) | `SSMTNode_Object_Info` |
| [物体信息 Pro](nodes/SSMTNode_Object_Info_Pro.md) | `SSMTNode_Object_Info_Pro` |
| [物体组](nodes/SSMTNode_Object_Group.md) | `SSMTNode_Object_Group` |
| [物体切换](nodes/SSMTNode_ObjectSwap.md) | `SSMTNode_ObjectSwap` |
| [重命名物体](nodes/SSMTNode_Object_Rename.md) | `SSMTNode_Object_Rename` |
| [数据类型替换](nodes/SSMTNode_DataType.md) | `SSMTNode_DataType` |
| [蓝图嵌套](nodes/SSMTNode_Blueprint_Nest.md) | `SSMTNode_Blueprint_Nest` |
| [跨 IB](nodes/SSMTNode_CrossIB.md) | `SSMTNode_CrossIB` |
| [着色器替换](nodes/SSMTNode_ShaderReplace.md) | `SSMTNode_ShaderReplace` |
| [透明贴图](nodes/SSMTNode_Transparency.md) | `SSMTNode_Transparency` |
| [多文件导出](nodes/SSMTNode_MultiFile_Export.md) | `SSMTNode_MultiFile_Export` |
| [映射表输入](nodes/SSMTNode_VertexGroupMappingInput.md) | `SSMTNode_VertexGroupMappingInput` |
| [顶点组匹配](nodes/SSMTNode_VertexGroupMatch.md) | `SSMTNode_VertexGroupMatch` |
| [顶点组处理](nodes/SSMTNode_VertexGroupProcess.md) | `SSMTNode_VertexGroupProcess` |
| [Mod 输出](nodes/SSMTNode_Result_Output.md) | `SSMTNode_Result_Output` |
| [NTMI ModImp 输出](nodes/SSMTNode_Result_Output_NTMIModImp.md) | `SSMTNode_Result_Output_NTMIModImp` |
| [Velo Mod（实验性）](nodes/SSMTNode_VeloExportBridge.md) | `SSMTNode_VeloExportBridge` |
| [形态键（旧版）](nodes/SSMTNode_ShapeKey.md) | `SSMTNode_ShapeKey` |
| [形态键输出（旧版）](nodes/SSMTNode_ShapeKey_Output.md) | `SSMTNode_ShapeKey_Output` |
| [Mod 面板（旧版）](nodes/SSMTNode_ModPanel.md) | `SSMTNode_ModPanel` |

## 后处理（31）

| 节点 | Blender 类型 |
| --- | --- |
| [动画驱动蓝图](nodes/SSMTNode_PostProcess_AnimDriver.md) | `SSMTNode_PostProcess_AnimDriver` |
| [骨骼矩阵控制](nodes/SSMTNode_PostProcess_BoneMatrix.md) | `SSMTNode_PostProcess_BoneMatrix` |
| [缓冲区清理](nodes/SSMTNode_PostProcess_BufferCleanup.md) | `SSMTNode_PostProcess_BufferCleanup` |
| [切换＆滑块面板](nodes/SSMTNode_PostProcess_CombinedPanel.md) | `SSMTNode_PostProcess_CombinedPanel` |
| [配置文件清理](nodes/SSMTNode_PostProcess_CommentCleanup.md) | `SSMTNode_PostProcess_CommentCleanup` |
| [条件判断](nodes/SSMTNode_PostProcess_Condition.md) | `SSMTNode_PostProcess_Condition` |
| [材质转资源 Pro](nodes/SSMTNode_PostProcess_CustomMaterialAssign.md) | `SSMTNode_PostProcess_CustomMaterialAssign` |
| [贴图切换 V5.1](nodes/SSMTNode_PostProcess_DiffuseSwitch.md) | `SSMTNode_PostProcess_DiffuseSwitch` |
| [物体消融](nodes/SSMTNode_PostProcess_Dissolve.md) | `SSMTNode_PostProcess_Dissolve` |
| [拖拽交互](nodes/SSMTNode_PostProcess_DragInteraction.md) | `SSMTNode_PostProcess_DragInteraction` |
| [模型流光描边](nodes/SSMTNode_PostProcess_FlowLight.md) | `SSMTNode_PostProcess_FlowLight` |
| [流体探针](nodes/SSMTNode_PostProcess_FluidProbe.md) | `SSMTNode_PostProcess_FluidProbe` |
| [RabbitFX 贴图后处理（已弃用）](nodes/SSMTNode_PostProcess_Glow.md) | `SSMTNode_PostProcess_Glow` |
| [Glow FX 着色器](nodes/SSMTNode_PostProcess_GlowFX.md) | `SSMTNode_PostProcess_GlowFX` |
| [血量检测（ZZZ）](nodes/SSMTNode_PostProcess_HealthDetection.md) | `SSMTNode_PostProcess_HealthDetection` |
| [材质转资源（已弃用）](nodes/SSMTNode_PostProcess_Material.md) | `SSMTNode_PostProcess_Material` |
| [多文件配置](nodes/SSMTNode_PostProcess_MultiFile.md) | `SSMTNode_PostProcess_MultiFile` |
| [物体贴图替换与清理](nodes/SSMTNode_PostProcess_ObjectTextureAssign.md) | `SSMTNode_PostProcess_ObjectTextureAssign` |
| [PS 绑定 + IB 限定](nodes/SSMTNode_PostProcess_PSBinding.md) | `SSMTNode_PostProcess_PSBinding` |
| [RabbitFX 贴图后处理 Pro](nodes/SSMTNode_PostProcess_RabbitFXPro.md) | `SSMTNode_PostProcess_RabbitFXPro` |
| [贴图资源去重](nodes/SSMTNode_PostProcess_ResourceMerge.md) | `SSMTNode_PostProcess_ResourceMerge` |
| [接缝焊接](nodes/SSMTNode_PostProcess_SeamWeld.md) | `SSMTNode_PostProcess_SeamWeld` |
| [形态键配置](nodes/SSMTNode_PostProcess_ShapeKey.md) | `SSMTNode_PostProcess_ShapeKey` |
| [形态键扩展配置](nodes/SSMTNode_PostProcess_ShapeKeyExt.md) | `SSMTNode_PostProcess_ShapeKeyExt` |
| [跳过](nodes/SSMTNode_PostProcess_Skip.md) | `SSMTNode_PostProcess_Skip` |
| [滑块面板](nodes/SSMTNode_PostProcess_SliderPanel.md) | `SSMTNode_PostProcess_SliderPanel` |
| [物体切换面板（兼容）](nodes/SSMTNode_PostProcess_SwapPanel.md) | `SSMTNode_PostProcess_SwapPanel` |
| [TTL 贴图后处理](nodes/SSMTNode_PostProcess_TTL.md) | `SSMTNode_PostProcess_TTL` |
| [文本追加](nodes/SSMTNode_PostProcess_TextAppend.md) | `SSMTNode_PostProcess_TextAppend` |
| [UI 面板注入](nodes/SSMTNode_PostProcess_UIPanel.md) | `SSMTNode_PostProcess_UIPanel` |
| [UV 偏移](nodes/SSMTNode_PostProcess_UVOffset.md) | `SSMTNode_PostProcess_UVOffset` |

## 动画驱动子蓝图（10）

| 节点 | Blender 类型 |
| --- | --- |
| [运行时间](nodes/SSMTNode_AnimDriver_Runtime.md) | `SSMTNode_AnimDriver_Runtime` |
| [索引播放](nodes/SSMTNode_AnimDriver_ForwardPlay.md) | `SSMTNode_AnimDriver_ForwardPlay` |
| [往返播放](nodes/SSMTNode_AnimDriver_PingPong.md) | `SSMTNode_AnimDriver_PingPong` |
| [计时触发](nodes/SSMTNode_AnimDriver_Trigger.md) | `SSMTNode_AnimDriver_Trigger` |
| [累计触发](nodes/SSMTNode_AnimDriver_AccumulativeTrigger.md) | `SSMTNode_AnimDriver_AccumulativeTrigger` |
| [条件触发](nodes/SSMTNode_AnimDriver_ConditionalTrigger.md) | `SSMTNode_AnimDriver_ConditionalTrigger` |
| [随机驱动](nodes/SSMTNode_AnimDriver_Random.md) | `SSMTNode_AnimDriver_Random` |
| [动画驱动开关](nodes/SSMTNode_AnimDriver_Toggle.md) | `SSMTNode_AnimDriver_Toggle` |
| [形态键动画序列](nodes/SSMTNode_AnimDriver_ShapeKeySequence.md) | `SSMTNode_AnimDriver_ShapeKeySequence` |
| [点击计数导出](nodes/SSMTNode_AnimDriver_ClickExport.md) | `SSMTNode_AnimDriver_ClickExport` |

Blender 自带框架、转接及插件支持模块见 [蓝图基础设施](internals.md)。

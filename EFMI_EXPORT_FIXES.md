# EFMI 导出修复：贴图引用、材质槽位与压缩 TBN

## 修复的触发条件

1. **Slot 贴图联合去重后 INI 指向未落盘的旧名字。** 后端先写入 `filename`，随后 `TextureExportPlan.register()` 按内容复用另一张贴图。`preferred_filename` 不保证返回同名文件。Slot 调用方现在登记原名到最终名的映射，收尾时同时解析 DDS 转换回退改名链，重写 Resource 的 filename。第二次 finalize 仍处理晚生成的 INI。
2. **落盘失败仍标记完成，资源合并继续报成功。** 复制失败现在抛出带文件名的异常，并保留 pending 状态以便重试。资源合并传播计划器错误；扫描到 Mod 内缺失的 DDS 引用时，停止该 INI 的改写和重复文件删除。
3. **选择 RabbitFX 后，材质后处理仍写工作空间的原生槽位。** 工作空间里的 `ps-t0/1/15` 是捕获时的绑定，不能代表所有绘制通道。Diffuse/Light/Normal 现在统一使用所选 RabbitFX 语义别名并调用 SetTextures，覆盖工作空间槽位、段映射、材质槽位三个来源。自定义网格前保存别名及 t70–t72，绘制后恢复，且恢复位于同一外层可见性条件内。重复处理不会叠加恢复块。TTL 绘制继续交给其既有运行库路径。
4. **压缩 TBN 与游戏顶点着色器的解码不互逆。** 切线菱形编码改为 `(1-u)/2`；八面体下半球折叠按 `x >= 0 ? 1 : -1` 处理零分量，修复负 Z 轴折叠。切线角度使用量化后法线建立参考基，减少对角线附近误差；拒绝零、非有限或平行的无效 TBN。八面体解码不再修改输入数组。

## 上游已有的相关修复

`d7bb1e6` 已处理合并网格后 `3DMigoto_NORMAL_XYZ` / 切线属性被 Blender 补零的情况：无效行回退到求值后的角点数据，保留有效导入数据。本次基于包含该修复的 `c606961`，增加真实 Blender 合并网格与 NORMAL/ENCODEDDATA 两条打包路径的测试；未重复实现该逻辑。

## 适用范围

- 使用 RabbitFX 槽位时，游戏端仍须安装对应运行库。EFMITTL 仍使用自己的命名空间，未选择运行库时不强行启用 RabbitFX。
- 此补丁未把任意原生固定槽位导出转换为通用的逐 pass 方案。纯原生项目仍需已验证的逐 pass 映射或兼容运行时的 dHash 绑定；不能把同一 `ps-tN` 默认视为所有 pass 都是同一张 Texture2D。
- 不自动反转 LightMap 或漫反射的任何通道。金属度、光滑度、颜色/遮罩等语义取决于具体着色器与材质，不能从个别角色的试验推广为统一转换规则。
- 自动化验证覆盖编码、文件引用、INI 绑定作用域及真实 Blender 网格。最终视觉仍需在游戏里重新导出、完整重载后检查。

## 验证命令

各测试模块按独立进程运行，避免仓库既有 bpy 替身互相污染：

```sh
python -m unittest tests.test_efmi_tbn_codec
python -m unittest tests.test_texture_export_plan
python -m unittest tests.test_slot_texture_plan_integration
python -m unittest tests.test_node_postprocess_resource_merge
python -m unittest tests.test_efmi_material_slots
python -m unittest tests.test_node_postprocess_material_htmi
python -m unittest tests.test_dhash_material_binding
python -m unittest tests.test_obj_buffer_helper_color
python -m unittest tests.test_efmi_pass_mirror
blender --background --factory-startup --python-exit-code 1 --python tests/blender_efmi_export_smoke.py
```

TBN 测试使用独立的游戏着色器解码方程，覆盖 5,000 组随机正交基、轴向/负半球法线、切线象限、符号、翻转选项以及无效输入。Blender 测试从空场景构建原始/自定义三角形、执行真实 join、确认补零属性出现，再将生产导出结果通过独立解码器对比角点 TBN。

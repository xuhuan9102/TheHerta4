# 通过 BLMCP 操作 TheHerta4 蓝图

## 先确认连接目标

如果当前 BLMCP 有实例列表或场景查询，先找用户指定的实例。若使用常见 Blender MCP 的 `execute_blender_code`，可运行下面的只读探查。其他连接器以实际工具 schema 为准。如果打开了多个 Blender，先对比文件路径、场景名和各树名再写入。

```python
import bpy

tree_type = "SSMTBlueprintTreeType"
print("BLENDER", bpy.app.version_string, "FILE", bpy.data.filepath)
print("SCENE", bpy.context.scene.name if bpy.context.scene else None)
print("ADDONS", [
    addon.module for addon in bpy.context.preferences.addons
    if any(word in addon.module.casefold() for word in ("herta", "velo", "mod_importer"))
])
for tree in bpy.data.node_groups:
    if tree.bl_idname == tree_type:
        print("TREE", tree.name, "ANIMATION", bool(tree.get("is_animation_driver")),
              "NODES", len(tree.nodes), "LINKS", len(tree.links))
```

用 `bpy.data.node_groups.get(已确认名称)` 查树。读取真实目标网格时检查 `bpy.data.objects.get(name)` 和 `obj.type == "MESH"`。再核对当前插件的 GameType、工作空间与输出路径。进程中实际生效的 GameType 可从插件的 `common/global_config.py` 中 `GlobalConfig.logic_name` 读取。使用当前已加载包名，安装包名可能带版本后缀。

## 读回既有图和属性

```python
def sockets(items):
    return [
        (socket.name, socket.identifier, socket.bl_idname, socket.is_linked)
        for socket in items
    ]

def describe_tree(tree):
    return {
        "nodes": [
            (node.name, node.bl_idname, node.label, node.mute,
             sockets(node.inputs), sockets(node.outputs))
            for node in tree.nodes
        ],
        "links": [
            (link.from_node.name, link.from_socket.identifier,
             link.to_node.name, link.to_socket.identifier, link.is_valid, link.is_muted)
            for link in tree.links
        ],
    }

def describe_property(owner, key):
    prop = owner.bl_rna.properties.get(key)
    if prop is None:
        raise ValueError(f"{owner.bl_rna.identifier} 没有属性 {key}")
    result = {"type": prop.type, "readonly": prop.is_readonly}
    if prop.type == "ENUM":
        result["enum"] = [item.identifier for item in prop.enum_items if item.identifier]
    if prop.type in {"POINTER", "COLLECTION"}:
        result["fixed_type"] = prop.fixed_type.identifier
    return result

# 确认 tree 指向目标后，输出所需部分。
# print(describe_tree(tree))
```

[RNA 表](rna.json) 以节点 ID 索引。每个 `in`/`out` 条目的顺序为 `[name, bl_idname, identifier, link_limit]`，`props` 按属性名索引。集合属性按 `of` 在 `property_groups` 中查条目字段。`blueprint_properties` 和 `drag_zone_object_properties` 提供树上的导出字段和拖拽区域 Empty 的附加字段。动态枚举和运行时生成的名称需回到连接实例查询。属性表中的默认值来自空白蓝图中新建节点的当前值，其中自动分配的名字只是样例。

用 `node.bl_rna` 验证自定义节点，用 `bpy.data.objects` 验证指针。如果已有字段是 CollectionProperty，先检查有无同一配置，再用 `.add()` 向实际列表追加。例如先确定一个真实网格 `obj`，给「物体消融」写 `node.targets.add().object = obj`。给「接缝焊接」添加分组时先取 `group = node.groups.add()`，再写 `group.objects.add().object_name = obj.name`。如果列表增删还会分配变量、刷新引用或处理预览，采用节点提供的操作并回读结果。输入文件路径可用 `bpy.path.abspath` 在目标 Blender 中确认解析结果。

## 建立连线

以下助手函数从输出到输入检查插座。对同一对插座重复调用可复用已有连接。它会保护已连接的单链接输入，避免 Blender 为了插入新连接而悄悄删除旧线。

```python
def connect(tree, source_socket, target_socket):
    if not source_socket.is_output or target_socket.is_output:
        raise ValueError("连线方向必须是输出 → 输入")
    if source_socket.id_data != tree or target_socket.id_data != tree:
        raise ValueError("必须使用同一张蓝图里的插座")
    if source_socket.bl_idname != target_socket.bl_idname:
        raise ValueError("插座类型不一致")
    for link in target_socket.links:
        if link.from_socket == source_socket:
            return link
    if target_socket.is_linked and not target_socket.is_multi_input:
        raise ValueError(f"{target_socket.node.name}.{target_socket.name} 已连接")
    return tree.links.new(source_socket, target_socket)
```

- 确定要新建蓝图时使用 `bpy.data.node_groups.new(name, "SSMTBlueprintTreeType")`。需要保留独立蓝图时设 `tree.use_fake_user = True`。动画树先设标记再调用 `tree.nodes.new(bl_idname)`。
- 要给同一个节点接多个输入，每次连线后重新读取空闲端口。不要用储存的序号替代切换节点的档位名。已有转接时确认其两端携带相同逻辑类型。
- 涉及 `bpy.ops` 时，核对操作的 `poll()` 和源码所需上下文。依赖节点编辑器的操作需要指向实际包含该蓝图的 `NODE_EDITOR`，使用所在窗口、区域和 `WINDOW` region 的 `bpy.context.temp_override`，并填真实树名或节点名等参数。视口选中对象也应先读取和确认。允许直接写 RNA 时可省去 UI 上下文的依赖。
- 修改既有图前记录将变动的节点、值和连线。一次处理一个可验证链段。失败时查询已生成的状态，并只恢复本次编辑的内容。

## 编辑后核对

1. 对照计划列出实际节点、目标物体、连线和变量。核对空选项、索引范围、被静音的节点、循环引用和当前蓝图。
2. 对普通 Mod 图，可从同版本插件的 `BlueprintExportHelper.get_result_output_node(tree)` 找到常规出口，按 `_collect_postprocess_nodes(tree)` 读实际后处理顺序。这些是开发辅助接口。NTMI 和 Velo 使用各自收集路径。
3. 对比编辑前后的 `bpy.data.objects`、合集、Text 和其他预期 datablock。只有配置图时，新增通常是节点及所需子树。明确要求预览时，核对对象或材质是否被替换、Action 是否写入，以及对应清理／恢复操作。
4. 用户请求导出时，核对导出器、写入路径、模式与本轮日志。依赖输出的节点用生成的 INI、贴图和 Buffer 验证是否生效。图上连线只能验证可达性。

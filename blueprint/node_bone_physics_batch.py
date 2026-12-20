"""Selection-aware RNA controls shared by the Bone Matrix physics node."""

from functools import lru_cache

import bpy

from . import node_bone_physics_viewport as viewport


class SSMT_BonePhysicsBatchSettings(bpy.types.PropertyGroup):
    pass


_DYNAMIC = (
    "mass", "damping", "air_drag", "angle", "stiffness", "gravity_scale",
    "pin_translation", "limit_twist", "twist_angle", "recovery_gap", "allow_deep_overlap",
    "allow_self_deep_overlap", "limit_linear",
)
_FIELDS = {}
_ENUM_MIXED = -1


def selected_bodies(node, context, *, verify=False):
    """Return (bodies, used_viewport_selection), never borrowing a foreign guide's list row."""
    selected = set(getattr(context, "selected_objects", ()) or ())
    own = tuple(body for body in node.physics_bodies
                if body.viewport_object in selected and viewport.is_physics_guide(body.viewport_object))
    if own:
        if verify:
            from .node_bone_physics import bone_sources

            sources = bone_sources(node, context.scene)
            own = tuple(body for body in own if viewport.guide_matches_source(
                body.viewport_object, node, sources.get(body.slot),
            ))
        return own, True
    if any(viewport.is_physics_guide(obj) for obj in selected):
        return (), True
    if node.physics_bodies:
        index = min(max(0, node.physics_index), len(node.physics_bodies) - 1)
        return (node.physics_bodies[index],), False
    return (), False


def _eligible(bodies, field):
    if field in _DYNAMIC:
        return tuple(body for body in bodies if body.kind == "DYNAMIC"
                     and (field != "twist_angle" or body.limit_twist))
    if field in {"radius", "length", "box_size", "box_corner"}:
        shape = "CAPSULE" if field in {"radius", "length"} else "BOX"
        return tuple(body for body in bodies if body.shape == shape and not viewport.edited_guide(body))
    if field == "compound_collection":
        return tuple(body for body in bodies if viewport.uses_compound(body))
    if field == "scale":
        return tuple(body for body in bodies if viewport.is_physics_guide(body.viewport_object)
                     and not viewport.uses_compound(body))
    return bodies


def _owner(proxy):
    for node in proxy.id_data.nodes:
        if getattr(node, "physics_batch_settings", None) == proxy:
            return node
    return None


def _value(body, field, axis):
    if field == "offset":
        return viewport.shape_offset(body)[axis]
    if field == "scale":
        return body.viewport_object.scale[axis]
    value = getattr(body, field)
    return value if axis is None else value[axis]


def _set_value(body, field, axis, value):
    if field == "shape":
        viewport.prepare_guide_shape_change(body, value)
    if field == "scale":
        scale = body.viewport_object.scale.copy()
        scale[axis] = value
        body.viewport_object.scale = scale
    elif axis is None:
        setattr(body, field, value)
    else:
        components = list(getattr(body, field))
        if field == "offset":
            # Only this component changes. Keep that object's other offsets
            # and its pending viewport translation, not the lead object's.
            delta = viewport.shape_offset(body)[axis] - components[axis]
            components[axis] = value - delta
        else:
            components[axis] = value
        setattr(body, field, components)


def _read(proxy, field, axis):
    node = _owner(proxy)
    if node is None:
        return []
    targets, _ = selected_bodies(node, bpy.context)
    return [_value(body, field, axis) for body in _eligible(targets, field)]


def _write(proxy, field, axis, value):
    node = _owner(proxy)
    if node is None or getattr(bpy.context, "scene", None) is None:
        return
    targets, _ = selected_bodies(node, bpy.context, verify=True)
    targets = tuple(body for body in _eligible(targets, field)
                    if _value(body, field, axis) != value)
    if not targets:
        return
    if field == "shape" and any(body.viewport_object and body.viewport_object.mode != "OBJECT" for body in targets):
        return
    refresh = field in {"shape", "kind", "scale", "offset", "radius", "length", "box_size", "box_corner",
                        "compound_collection"}
    with viewport.edit_guide_batch(node, bpy.context.scene, targets, refresh=refresh):
        for body in targets:
            _set_value(body, field, axis, value)


def _enum_property(field, params, items, mapping, default):
    def get(proxy):
        values = _read(proxy, field, None)
        if not values:
            return default
        if any(value != values[0] for value in values[1:]):
            return _ENUM_MIXED
        return next((number for number, value in mapping().items() if value == values[0]), default)

    def set_value(proxy, number):
        matched = mapping()
        if number in matched:
            _write(proxy, field, None, matched[number])

    return bpy.props.EnumProperty(**params, items=items, options=set(), get=get, set=set_value)


@lru_cache(maxsize=None)
def _collection_labels(entries):
    return (("MIXED", "混合", "所选物体的凸件集合不同", _ENUM_MIXED), ("NONE", "无集合", "", 0)) + tuple(
        (f"COLLECTION_{uid}", name, "", uid) for uid, name in entries
    )


def _collection_items(_proxy, _context):
    return _collection_labels(tuple((col.session_uid, col.name_full) for col in bpy.data.collections))


def _collection_map():
    return {0: None, **{col.session_uid: col for col in bpy.data.collections}}


def _scalar_property(field, axis, function, params):
    default = params.get("default", False if function == bpy.props.BoolProperty else 0.0)

    def get(proxy):
        values = _read(proxy, field, axis)
        return values[0] if values else default

    def set_value(proxy, value):
        _write(proxy, field, axis, value)

    return function(**params, options=set(), get=get, set=set_value)


def configure_batch_controls(body_type):
    """Reuse the exact native ranges, units and tooltips, without its single-body bindings."""
    fields = body_type.__annotations__
    annotations = {}
    for field in ("shape", "kind", "radius", "length", "box_corner", "static_friction",
                  "dynamic_friction", "restitution", *_DYNAMIC):
        spec = fields[field]
        params = {key: value for key, value in spec.keywords.items() if key not in {"update", "options"}}
        _FIELDS[field] = field, None
        if spec.function == bpy.props.EnumProperty:
            params = dict(params)
            source = params.pop("items")
            initial = params.pop("default", source[0][0])
            mapping = {number: entry[0] for number, entry in enumerate(source)}
            items = tuple((*entry[:3], number) for number, entry in enumerate(source))
            items += (("MIXED", "混合", "选择一个值统一应用", _ENUM_MIXED),)
            default = next(number for number, name in mapping.items() if name == initial)
            annotations[field] = _enum_property(field, params, items, lambda table=mapping: table, default)
        else:
            annotations[field] = _scalar_property(field, None, spec.function, params)
            if spec.function == bpy.props.BoolProperty:
                key = f"{field}_mixed"
                _FIELDS[key] = field, None
                labels = (("OFF", "关闭", "", 0), ("ON", "开启", "", 1),
                          ("MIXED", "混合", "选择开启或关闭", _ENUM_MIXED))
                annotations[key] = _enum_property(
                    field, {"name": params["name"], "description": params.get("description", "")},
                    labels, lambda: {0: False, 1: True}, int(params.get("default", False)),
                )
    for field in ("box_size", "offset", "scale", "linear_lower", "linear_upper"):
        spec = fields.get(field)
        params = ({key: value for key, value in spec.keywords.items() if key not in {"update", "size", "default"}}
                  if spec else {"name": "物体缩放", "default": 1.0})
        for axis, letter in enumerate("xyz"):
            name = f"{field}_{letter}"
            _FIELDS[name] = field, axis
            details = dict(params, name=letter.upper())
            if spec and "default" in spec.keywords:
                details["default"] = spec.keywords["default"][axis]
            annotations[name] = _scalar_property(field, axis, bpy.props.FloatProperty, details)
    annotations["compound_collection"] = _enum_property(
        "compound_collection", {"name": "凸件集合"}, _collection_items, _collection_map, 0,
    )
    _FIELDS["compound_collection"] = "compound_collection", None
    SSMT_BonePhysicsBatchSettings.__annotations__ = annotations


def _mixed(targets, field, axis):
    v = _value(targets[0], field, axis)
    return any(_value(body, field, axis) != v for body in targets[1:])


def _draw_property(layout, proxy, bodies, name):
    field, axis = _FIELDS[name]
    targets = _eligible(bodies, field)
    if not targets:
        return
    mixed = _mixed(targets, field, axis)
    prop = proxy.bl_rna.properties[name]
    if mixed and prop.type == "BOOLEAN":
        layout.prop(proxy, f"{name}_mixed")
    else:
        caption = f"{prop.name}（混合）" if mixed and prop.type != "ENUM" else prop.name
        layout.prop(proxy, name, text=caption)


def draw_body_controls(node, layout, context):
    bodies, selected = selected_bodies(node, context, verify=True)
    if not bodies:
        if selected:
            layout.label(text="没有选中本节点绑定的物理体", icon="INFO")
        return
    proxy = node.physics_batch_settings
    if selected:
        layout.label(text=f"编辑 3D 视图选中物理体：{len(bodies)} 个", icon="RESTRICT_SELECT_OFF")
    if len(bodies) == 1:
        layout.prop(bodies[0], "slot")
    row = layout.row(align=True)
    _draw_property(row, proxy, bodies, "kind")
    _draw_property(row, proxy, bodies, "static_friction")
    _draw_property(row, proxy, bodies, "dynamic_friction")
    _draw_property(row, proxy, bodies, "restitution")
    shape_row = layout.row()
    shape_row.enabled = not any(body.viewport_object and body.viewport_object.mode != "OBJECT" for body in bodies)
    _draw_property(shape_row, proxy, bodies, "shape")
    if not shape_row.enabled:
        layout.label(text="退出网格编辑后可更换碰撞形状", icon="INFO")

    _draw_property(layout, proxy, bodies, "compound_collection")
    if _eligible(bodies, "box_size"):
        layout.label(text="方盒尺寸")
        row = layout.row(align=True)
        for axis in "xyz":
            _draw_property(row, proxy, bodies, f"box_size_{axis}")
        _draw_property(layout, proxy, bodies, "box_corner")
    if _eligible(bodies, "radius"):
        row = layout.row(align=True)
        for name in ("radius", "length"):
            _draw_property(row, proxy, bodies, name)
    if any(viewport.edited_guide(body) for body in bodies):
        layout.label(text="已编辑的凸形仍保留原网格", icon="MESH_DATA")
    for field, name in (("offset", "骨骼局部偏移"), ("scale", "物体缩放")):
        if _eligible(bodies, field):
            layout.label(text=name)
            row = layout.row(align=True)
            for axis in "xyz":
                _draw_property(row, proxy, bodies, f"{field}_{axis}")

    dynamic = _eligible(bodies, "mass")
    if dynamic:
        block = layout.box() if len(bodies) > 1 else layout
        if len(bodies) > 1:
            block.label(text=f"刚体参数（{len(dynamic)} 个）")
        for field in _DYNAMIC:
            if node.physics_solver == "SPRING" and field in {"pin_translation", "limit_linear", "recovery_gap"}:
                continue
            _draw_property(block, proxy, bodies, field)
        if node.physics_solver == "RIGID" and _eligible(bodies, "limit_linear"):
            for field, name in (("linear_lower", "线性下限"), ("linear_upper", "线性上限")):
                block.label(text=name)
                row = block.row(align=True)
                for axis in "xyz":
                    _draw_property(row, proxy, bodies, f"{field}_{axis}")

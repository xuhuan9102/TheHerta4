"""Private collision geometry for DrawIBs in the same ZZMI skeleton group."""

from pathlib import Path
import re

import numpy as np


def index_components(components, name_key):
    """Only explicitly selected components of this INI can supply body rows."""
    if len(components) < 2:
        return
    sources = []
    for comp in components:
        names = {name_key(name) for part in comp["parts"]
                 for _, count, name in part.get("name_ranges", ()) if name and count}
        # Keep a shallow descriptor without linking the component dictionaries cyclically.
        sources.append((comp.copy(), names))
    for comp in components:
        comp["cross_candidates"] = [(other, names) for other, names in sources
                                    if other["hash"] != comp["hash"] and names]


def collect(node, root, sections, comp, names, name_key, *, wear):
    """Gather just the requested triangles, independent of component draw order."""
    if not comp.get("cross_candidates"):
        return []
    if not wear and not node._is_merged_skeleton_product(sections):
        # Preserve local collision for legacy exports without merged palettes.
        return []
    wanted = set()
    local = {name_key(n) for n in names if n}
    for _, empty in node._collect_enabled_zone_entries():
        zone = empty.ssmt_drag_zone
        if wear and not getattr(zone, "cloth_wear_enabled", True):
            continue
        if not wear and getattr(zone, "collision_override", 0) == 2:
            continue
        targets = {name_key(ref.object.name) for ref in getattr(zone, "include_objects", ())
                   if getattr(ref, "object", None)}
        if (wear or targets) and not targets.intersection(local):
            continue
        wanted.update(name_key(ref.object.name) for ref in getattr(zone, "collider_objects", ())
                      if getattr(ref, "object", None))
    wanted.difference_update(local)
    if not wanted:
        return []
    group, _, reason = node._merged_skeleton_binding(sections, comp)
    sources = []
    for other, available in comp["cross_candidates"]:
        selected = available & wanted
        if not selected:
            continue
        other_group, _, other_reason = node._merged_skeleton_binding(sections, other)
        pair = f"{comp['hash']} ← {other['hash']}"
        if group is None or group != other_group:
            raise ValueError(f"跨哈希碰撞：{pair} 需要同一合并骨架组，当前为 {group} 和 {other_group}。"
                             + (reason or other_reason))
        resource = other["base_resource"]
        layout = sections.get(f"[{resource}]", ())
        stride = node._get_vertex_attribute_layout("position")[0]
        if not any(re.fullmatch(rf"\s*stride\s*=\s*{stride}\s*", line, re.I) for line in layout):
            raise ValueError(f"跨哈希碰撞：{pair} 的 Position 顶点布局不一致")
        positions = node._read_position_buf(root, sections, other, other["vertex_count"])
        normals = node._read_vertex_normals(root, sections, other)
        if positions is None or normals is None:
            raise ValueError(f"跨哈希碰撞：{pair} 无法读取身体位置或法线")
        topology = node._read_component_triangles(root, sections, other, len(positions))
        if topology is None:
            raise ValueError(f"跨哈希碰撞：{pair} 无法读取身体三角形")
        triangles, labels = topology
        keys = np.asarray([name_key(n) for n in labels], object)
        mask = np.isin(keys, list(selected))
        if not mask.any():
            raise ValueError(f"跨哈希碰撞：{pair} 未命中所选身体的有效三角形")
        # The exported IB addresses the unpadded Position file. Its runtime
        # SO base belongs to that draw, never to this private row table.
        rows, remap = np.unique(triangles[mask], return_inverse=True)
        blend_path = Path(root) / node._buffer_dir(sections, other) / (other["base_name"] + "-Blend.buf")
        if not blend_path.is_file() or blend_path.stat().st_size != len(positions) * 32:
            raise ValueError(f"跨哈希碰撞：{pair} 需要 32 字节合并骨骼权重")
        blend = np.fromfile(blend_path, np.uint8).reshape(-1, 32)[rows]
        values = blend.view("<f4")[:, :4]
        indices = blend.view("<u4")[:, 4:]
        if (not np.isfinite(positions[rows]).all() or not np.isfinite(normals[rows]).all()
                or not np.isfinite(values).all() or (values < 0).any() or (values.sum(1) <= 0).any()):
            raise ValueError(f"跨哈希碰撞：{pair} 身体位置、法线或权重无效")
        for slot in (1, 2):
            declaration = sections.get(f"[ResourceZZMergedSkeleton_G{group}_s{slot}]", ())
            size = next((int(m[1]) for line in declaration
                         if (m := re.fullmatch(r"\s*array\s*=\s*(\d+)\s*", line, re.I))), 0)
            if size % 3 or np.any(indices[values > 0] >= size // 3):
                raise ValueError(f"跨哈希碰撞：{pair} 身体骨骼超出骨架组 {group} 的槽位 {slot}")
        sources.append(dict(resource=resource, group=group, rows=rows.astype("<u4"), positions=positions[rows],
                            normals=normals[rows], blend=blend, faces=remap.reshape(-1, 3),
                            names=keys[mask]))
        print(f"[DragInteraction] 跨哈希碰撞 {pair}，骨架组 {group}，{len(rows)} 个身体顶点")
    return sources


def extend(sources, positions, normals, triangles, names, base, count):
    """Append body rows after the complete local draw (including any SO padding)."""
    if not sources:
        return positions, normals, triangles, names
    pad = count - base - len(positions)
    start = count - base
    faces = [triangles]
    for source in sources:
        faces.append(source["faces"] + start)
        start += len(source["rows"])

    def joined(local, field):
        if local is None:
            return None
        return np.concatenate([local, np.zeros((pad, 3), local.dtype), *(s[field] for s in sources)])

    return (joined(positions, "positions"), joined(normals, "normals"), np.concatenate(faces),
            np.concatenate([names, *(s["names"] for s in sources)]))


def extend_blend(sources, blend, base, count):
    local = blend.reshape(-1, 32)
    padding = np.zeros((count - base - len(local), 32), np.uint8)
    return np.concatenate([local, padding, *(s["blend"] for s in sources)])


def pack(sources, put, node, count, *, wear):
    """Generate one gather pass per source. Only the first copies the host prefix."""
    shader = (Path(node._get_toolset_dir()) / "rzm_drag_cross_ib.hlsl").read_text("utf8")
    shader = re.sub(r"struct VertexAttributes\s*\{[^}]*\};", lambda _: node._get_vertex_struct_definition(),
                    shader, count=1, flags=re.DOTALL)
    start = count
    passes = []
    for i, source in enumerate(sources):
        rows = source["rows"]
        stem = f"cross_{i}"
        params = (f"#define LOCAL_COUNT {count if i == 0 else 0}u\n"
                  f"#define BODY_START {start}u\n#define BODY_COUNT {len(rows)}u\n"
                  f"#define WITH_BIND {int(wear)}\n")
        passes.append(dict(resource=source["resource"], rows=put(stem + ".buf", rows),
                           shader=put(stem + ".hlsl", params + shader),
                           dispatch=((count if i == 0 else 0) + len(rows) + 255) // 256))
        start += len(rows)
    return dict(count=start, passes=passes, group=sources[0]["group"])


def emit(sections, prefix, layout, stride, *, local_bind=None):
    """The caller supplies the live host VB, its global Blend rows and its slot palette."""
    live = prefix + "Geometry"
    bind = prefix + "Bind"
    for name in ([live, bind] if local_bind else [live]):
        sections[f"[{name}]"] = ["type = RWStructuredBuffer", f"stride = {stride}",
                                  f"array = {layout['count']}", "bind_flags = shader_resource unordered_access"]
    commands = []
    for i, part in enumerate(layout["passes"]):
        rows = f"{prefix}Rows{i}"
        positions = f"{prefix}Position{i}"
        sections[f"[{rows}]"] = ["type = Buffer", "format = R32_UINT", "filename = " + part["rows"]]
        sections[f"[{positions}]"] = ["type = StructuredBuffer", f"stride = {stride}"]
        call = "CustomShader" + prefix.removeprefix("Resource") + f"Gather{i}"
        sections[f"[{call}]"] = [
            "cs = " + part["shader"],
            f"{positions} = copy {part['resource']}",
            f"cs-t28 = ref {positions}", f"cs-t29 = ref {rows}",
            f"cs-u0 = ref {live}",
            *([f"cs-t111 = ref {local_bind}", f"cs-u1 = ref {bind}"] if local_bind else []),
            f"Dispatch = {part['dispatch']}, 1, 1",
            "cs-u0 = null", *(["cs-u1 = null", "cs-t111 = null"] if local_bind else []),
            "cs-t28 = null", "cs-t29 = null",
        ]
        commands.append("run = " + call)
    return commands

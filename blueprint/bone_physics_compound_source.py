"""Read the authored collision mesh as one convex hull; generate a template only for an untouched guide."""

import bmesh
import numpy as np

from ..common.zzmi_bone_compound import MAX_COMPOUND_PIECES, build_compound, validate_convex_piece

_GUIDE = "SSMT:BonePhysicsCapsule"


def mesh_parts(collection):
    if collection is None:
        raise ValueError("请给凸包指定一个碰撞网格集合")
    parts = sorted(
        (obj for obj in collection.all_objects if obj.type == "MESH" and not obj.get(_GUIDE)),
        key=lambda obj: obj.name_full,
    )
    if not 1 <= len(parts) <= MAX_COMPOUND_PIECES:
        raise ValueError("集合中只能有 1 个自定义碰撞网格")
    return parts


def source_signature(collection):
    # Positions and connectivity, not selection flags or a collection pointer.
    return tuple((obj.as_pointer(), tuple(tuple(row) for row in obj.matrix_world),
                  mesh_snapshot(obj), face_topology(obj)) for obj in mesh_parts(collection))


def _hull(positions):
    mesh = bmesh.new()
    try:
        vertices = [mesh.verts.new(point) for point in positions]
        bmesh.ops.convex_hull(mesh, input=vertices, use_existing_faces=False)
        if not mesh.faces or any(not edge.is_manifold for edge in mesh.edges if edge.link_faces):
            raise ValueError("凸形网格没法形成闭合的立体凸壳")
        bmesh.ops.triangulate(mesh, faces=tuple(mesh.faces))
        bmesh.ops.recalc_face_normals(mesh, faces=tuple(mesh.faces))
        faces = tuple(tuple(face.verts) for face in mesh.faces)
        vertices = tuple(dict.fromkeys(vert for face in faces for vert in face))
        indices = {vert: index for index, vert in enumerate(vertices)}
        return tuple(tuple(vert.co) for vert in vertices), tuple(tuple(indices[v] for v in face) for face in faces)
    finally:
        mesh.free()


def bake_source(collection, mirror):
    pieces = []
    for obj in mesh_parts(collection):
        vertices, edges, faces = mesh_surface(obj)
        transform = np.asarray(obj.matrix_world, dtype=np.float64)
        positions = np.asarray(vertices, dtype=np.float64).reshape(-1, 3) @ transform[:3, :3].T + transform[:3, 3]
        if mirror:
            positions[:, 0] *= -1
        pieces.extend(_authored_islands(positions, edges, faces, obj.name))
    return build_compound(pieces)


def mesh_snapshot(obj):
    """Geometry IDs are stable between object and edit mode; ignore selection state."""
    if obj.mode == "EDIT":
        editable = bmesh.from_edit_mesh(obj.data)
        vertices = tuple(editable.verts)
        indexes = {vert: index for index, vert in enumerate(vertices)}
        return (tuple(tuple(vert.co) for vert in vertices),
                tuple(sorted(tuple(sorted((indexes[a], indexes[b]))) for a, b in
                             (tuple(edge.verts) for edge in editable.edges))))
    return (tuple(tuple(vert.co) for vert in obj.data.vertices),
            tuple(sorted(tuple(sorted(edge.vertices)) for edge in obj.data.edges)))



def mesh_surface(obj):
    """Read Blender's actual face triangulation, retaining every authored point/edge."""
    if obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
        verts = tuple(bm.verts)
        indexes = {vert: index for index, vert in enumerate(verts)}
        points = tuple(tuple(vert.co) for vert in verts)
        edges = tuple(sorted(tuple(sorted((indexes[a], indexes[b]))) for a, b in
                             (tuple(edge.verts) for edge in bm.edges)))
        faces = tuple(tuple(indexes[loop.vert] for loop in loops) for loops in bm.calc_loop_triangles())
        return points, edges, faces
    mesh = obj.data
    mesh.calc_loop_triangles()
    points, edges = mesh_snapshot(obj)
    return points, edges, tuple(tuple(triangle.vertices) for triangle in mesh.loop_triangles)


def face_topology(obj):
    """Topology-only signature; no convexity checks or triangulation on a preview tick."""
    if obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
        indexes = {vert: index for index, vert in enumerate(bm.verts)}
        faces = (tuple(indexes[vert] for vert in face.verts) for face in bm.faces)
    else:
        faces = (tuple(poly.vertices) for poly in obj.data.polygons)
    return tuple(sorted(tuple(sorted(face)) for face in faces))


def face_fingerprint(obj):
    import hashlib

    return hashlib.sha256(repr(face_topology(obj)).encode("ascii")).hexdigest()


def _authored_islands(points, edges, faces, name):
    if not len(points):
        raise ValueError(f"{name}: 空网格不能作为物理形状")
    links = [[] for _ in points]
    for first, second in edges:
        links[first].append(second)
        links[second].append(first)
    parts = []
    owner = [-1] * len(points)
    for vertex in range(len(points)):
        if owner[vertex] >= 0:
            continue
        group = len(parts)
        if group >= MAX_COMPOUND_PIECES:
            raise ValueError(f"{name}: 每个物理体只能有一个凸包，请合并成单个闭合网格")
        pending = [vertex]
        owner[vertex] = group
        island = []
        while pending:
            current = pending.pop()
            island.append(current)
            for neighbor in links[current]:
                if owner[neighbor] < 0:
                    owner[neighbor] = group
                    pending.append(neighbor)
        parts.append(sorted(island))
    part_faces = [[] for _ in parts]
    part_edges = [[] for _ in parts]
    local_id = [0] * len(points)
    for island in parts:
        for position, index in enumerate(island):
            local_id[index] = position
    for triangle in faces:
        group = owner[triangle[0]]
        if any(owner[i] != group for i in triangle):
            raise ValueError(f"{name}: 面跨越了分离部件")
        part_faces[group].append(tuple(local_id[i] for i in triangle))
    for a, b in edges:
        part_edges[owner[a]].append((local_id[a], local_id[b]))
    for index, island in enumerate(parts):
        try:
            yield validate_convex_piece(points[island], part_faces[index], part_edges[index])
        except ValueError as error:
            raise ValueError(f"{name} · 第 {index + 1} 件：{error}") from error


def geometry_fingerprint(points, edges):
    import hashlib

    digest = hashlib.sha256()
    digest.update(np.asarray((len(points), len(edges)), dtype="<u4").tobytes())
    digest.update(np.asarray(points, dtype="<f4").tobytes())
    digest.update(np.asarray(tuple(sorted(tuple(sorted(edge)) for edge in edges)), dtype="<u4").tobytes())
    return digest.hexdigest()


def capsule_seed(radius, length):
    import math

    half = max(0.0, length * .5 - radius)
    points = []
    levels = (-half, half) if half > 1e-7 else (0.0,)
    for y in levels:
        for knot in range(8):
            angle = knot * math.tau / 8
            points.append((radius * math.cos(angle), y, radius * math.sin(angle)))
    for direction in (-1, 1):
        crown = radius / math.sqrt(2.0)
        for knot in range(3):
            angle = knot * math.tau / 3
            points.append((direction * crown * math.cos(angle), direction * (half + crown),
                           direction * crown * math.sin(angle)))
        points.append((0.0, direction * (half + radius), 0.0))
    return _hull(points)


def box_seed(dimensions, corner):
    import itertools

    half = tuple(value * .5 for value in dimensions)
    corner = min(corner, *half)
    core = tuple(value - corner for value in half)
    points = tuple(dict.fromkeys(
        tuple(sign[axis] * (half[axis] if axis == cap else core[axis]) for axis in range(3))
        for sign in itertools.product((1, -1), repeat=3)
        for cap in range(3)
    ))
    return _hull(points)


def bake_guide_shape(obj, bind, center, mirror, seed=None):
    """Bake the affine guide shape once, keeping every authored vertex and edge."""
    if seed is None:
        points, edges, faces = mesh_surface(obj)
    else:
        points, faces = seed
        edges = tuple(sorted({tuple(sorted(edge)) for a, b, c in faces for edge in ((a, b), (b, c), (c, a))}))
    transform = np.asarray(bind, dtype=np.float64)
    local = (np.asarray(points, dtype=np.float64).reshape(-1, 3) * np.asarray(tuple(obj.scale))
             + np.asarray(tuple(center)))
    world = local @ transform[:3, :3].T + transform[:3, 3]
    if mirror:
        world[:, 0] *= -1.0
    return build_compound(_authored_islands(world, edges, faces, obj.name))

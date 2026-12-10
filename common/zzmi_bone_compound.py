"""Rest-space convex proxy geometry shared by the bone solver and its preview."""

from dataclasses import dataclass

import numpy as np


# One convex hull per body: the solver never unions several objects into one shape.
MAX_COMPOUND_PIECES = 1
MAX_MESH_SOURCE_VERTICES = 512
MAX_MESH_PIECE_EDGES = 3 * MAX_MESH_SOURCE_VERTICES - 6


@dataclass(frozen=True)
class ConvexPiece:
    vertices: tuple
    center: tuple
    radius: float
    edges: tuple


@dataclass(frozen=True)
class CompoundShape:
    center: tuple
    radius: float
    inverse_inertia: tuple
    pieces: tuple


def _polyhedron_moments(vertices, faces):
    """Integrate a watertight, outward or inward triangulated hull over its volume."""
    points = np.asarray(vertices, dtype=np.float64)
    a, b, c = points[np.asarray(faces, dtype=np.int64)].transpose(1, 0, 2)
    volume = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0
    total = float(volume.sum())
    scale = float(np.max(np.ptp(points, axis=0)))
    if not np.isfinite(total) or scale <= 0 or abs(total) <= max(1e-18, scale ** 3 * 1e-8):
        raise ValueError("凸体需要有体积；至少四个不共面的点")
    v = volume / total
    sums = a + b + c
    center = (v[:, None] * sums).sum(axis=0) / 4.0
    second = sum(np.einsum("i,ij,ik->jk", v, p, p) for p in (a, b, c, sums)) / 20.0
    return abs(total), center, second



def validate_convex_piece(vertices, faces, edges):
    """Validate the authored closed surface. Never construct or replace its hull."""
    count = len(vertices)
    if count < 4:
        raise ValueError(f"当前部件只有 {count} 个顶点，不能围成有体积的凸形")
    if count > MAX_MESH_SOURCE_VERTICES:
        raise ValueError(f"当前部件有 {count} 个顶点；实时物理每件最多 {MAX_MESH_SOURCE_VERTICES} 个（不会自动减面）")
    points = np.asarray(vertices, dtype=np.float64)
    if not np.isfinite(points).all():
        raise ValueError("凸形网格有无效坐标")
    if len(edges) > MAX_MESH_PIECE_EDGES:
        raise ValueError(f"当前部件有 {len(edges)} 条边；每件最多 {MAX_MESH_PIECE_EDGES} 条（不会自动删边）")
    if not len(faces):
        raise ValueError(f"{count} 个点没有围成闭合的立体凸面")
    triangles = np.asarray(faces, dtype=np.int64)
    if triangles.shape != (len(faces), 3) or triangles.min() < 0 or triangles.max() >= count:
        raise ValueError("凸形的三角面索引无效")
    spans = {}
    for index, (a, b, c) in enumerate(triangles):
        for x, y in ((a, b), (b, c), (c, a)):
            spans.setdefault((min(x, y), max(x, y)), []).append(index)
    if any(len(side) != 2 for side in spans.values()):
        raise ValueError("凸形必须是闭合的，检查破口或重叠三角面")
    adj = [[] for _ in triangles]
    for a, b in spans.values():
        adj[a].append(b)
        adj[b].append(a)
    seen = {0}
    pending = [0]
    while pending:
        for index in adj[pending.pop()]:
            if index not in seen:
                seen.add(index)
                pending.append(index)
    if len(seen) != len(triangles) or len(set(triangles.flat)) - len(spans) + len(triangles) != 2:
        raise ValueError("每件只能有一个闭合的凸形外壳，分开独立部件并检查重叠面")

    # Reorient only the triangles used for the volume integral. This does not
    # change coordinates, faces, or winding in the author's Blender mesh.
    span = float(np.ptp(points, axis=0).max())
    centered = points - points.mean(axis=0)
    tri = centered[triangles]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    sizes = np.linalg.norm(normal, axis=1)
    if span <= 0 or np.any(sizes <= max(1e-16, span * span * 1e-10)):
        raise ValueError("凸形面退化为线或重合点，不能围成有效立体")
    normal = normal / sizes[:, None]
    offset = np.einsum("ij,ij->i", normal, tri[:, 0])
    flip = offset < 0.0
    normal[flip] *= -1.0
    offset[flip] *= -1.0
    # Float32 authoring/subdivision can move a coplanar point by a few ulps.
    # The tolerance only classifies the input; the exported points are unaltered.
    max_outside = float(np.max(centered @ normal.T - offset))
    if max_outside > max(1e-9, span * 2e-6):
        raise ValueError(f"{count} 个点构成的网格含凹面；请将凹处拆成多个闭合凸件（不会自动把凹处填平）")
    triangles = triangles.copy()
    triangles[flip] = triangles[flip][:, (0, 2, 1)]
    return vertices, triangles, edges


def build_compound(hulls):
    """Compute the mass properties of the single authored convex hull."""
    hulls = tuple(hulls)
    if not 1 <= len(hulls) <= MAX_COMPOUND_PIECES:
        raise ValueError("每个物理体只能有一个凸包网格")
    data = []
    origin = np.asarray(hulls[0][0], dtype=np.float64).mean(axis=0)
    for number, (vertices, faces, *authored_edges) in enumerate(hulls, 1):
        points = np.asarray(vertices, dtype=np.float64) - origin
        if len(points) < 4:
            raise ValueError(f"第 {number} 件只有 {len(points)} 个顶点，不能围成立体")
        if len(points) > MAX_MESH_SOURCE_VERTICES:
            raise ValueError(f"第 {number} 件有 {len(points)} 个顶点；每件最多 {MAX_MESH_SOURCE_VERTICES} 个，不会自动减面")
        if not np.isfinite(points).all():
            raise ValueError(f"第 {number} 件含有无效坐标")
        edges = tuple(authored_edges[0]) if authored_edges else tuple(sorted({
            tuple(sorted((a, b))) for i, j, k in faces for a, b in ((i, j), (j, k), (k, i))
        }))
        if len(edges) > MAX_MESH_PIECE_EDGES:
            raise ValueError(f"第 {number} 件有 {len(edges)} 条边；每件最多 {MAX_MESH_PIECE_EDGES} 条")
        data.append((points, *_polyhedron_moments(points, faces), edges))
    total = sum(row[1] for row in data)
    center = sum(volume * centroid for _, volume, centroid, _, _ in data) / total
    second = sum(volume * raw for _, volume, _, raw, _ in data) / total
    covariance = second - np.outer(center, center)
    inertia = np.eye(3) * np.trace(covariance) - covariance
    if not np.isfinite(inertia).all() or np.linalg.eigvalsh(inertia)[0] <= 1e-12:
        raise ValueError("凸形惯性无效：检查是否太薄、重合或接近退化")
    inverse = np.linalg.inv(inertia)
    parts = []
    for points, _, _, _, edges in data:
        points = points - center
        bound_center = (points.min(axis=0) + points.max(axis=0)) * .5
        parts.append(ConvexPiece(
            tuple(map(tuple, points)),
            tuple(bound_center),
            float(np.linalg.norm(points - bound_center, axis=1).max()),
            edges,
        ))
    bounding_radius = max(float(np.linalg.norm(piece.vertices, axis=1).max()) for piece in parts)
    return CompoundShape(tuple(center + origin), bounding_radius, tuple(map(tuple, inverse)), tuple(parts))

"""Immutable authored-shape cache for Blender's physics preview only."""

from collections import OrderedDict
import hashlib

import bmesh
import numpy as np

from .bone_physics_compound_source import bake_guide_shape, bake_source, mesh_parts

# Account for the Python shape and key, not just the raw mesh bytes.
_MAX_BYTES = 12 * 1024 * 1024
_MAX_ENTRIES = 128


def _float_bits(values):
    return np.asarray(values, dtype="<f8").tobytes()


def mesh_signature(obj):
    """Capture exact coordinates and ordered topology, never selection or pointers.

    A n-gon's winding/order can affect tessellation. Edit-mode BMesh uses a
    different triangulator, so keep the modes distinct even with equal arrays.
    """
    if obj.mode == "EDIT":
        mesh = bmesh.from_edit_mesh(obj.data)
        vertices = tuple(mesh.verts)
        indexes = {vertex: index for index, vertex in enumerate(vertices)}
        points = np.asarray([tuple(v.co) for v in vertices], dtype="<f4")
        edges = tuple(i for edge in mesh.edges for i in (indexes[v] for v in edge.verts))
        faces = tuple(tuple(indexes[v] for v in face.verts) for face in mesh.faces)
        topology = (edges, faces)
        topology_bytes = 32 * (len(edges) + len(faces) + sum(map(len, faces)))
        return ("EDIT", points.tobytes(), topology), topology_bytes + points.nbytes * 16

    mesh = obj.data
    arrays = []
    for collection, attribute, count, dtype in (
        (mesh.vertices, "co", 3, "<f4"), (mesh.edges, "vertices", 2, "<i4"),
        (mesh.loops, "vertex_index", 1, "<i4"), (mesh.polygons, "loop_start", 1, "<i4"),
        (mesh.polygons, "loop_total", 1, "<i4"),
    ):
        values = np.empty(len(collection) * count, dtype=dtype)
        if values.size:
            collection.foreach_get(attribute, values)
        arrays.append(values.tobytes())
    return ("OBJECT", *arrays), 16 * sum(map(len, arrays))


def seed_fingerprint(signature):
    # Hash the original guide seed representation without Python edge sorting.
    mode, points, edges, *_ = signature
    if mode == "EDIT":
        edges = np.asarray(edges[0], dtype="<u4")
    else:
        edges = np.frombuffer(edges, dtype="<u4").copy()
    edges = edges.reshape(-1, 2)
    edges.sort(axis=1)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    digest = hashlib.sha256()
    digest.update(np.asarray((len(points) // 12, len(edges)), dtype="<u4").tobytes())
    digest.update(points)
    digest.update(edges[order].tobytes())
    return digest.hexdigest()


def collection_signature(collection):
    parts = []
    weight = 0
    # The actual bake sorts pieces by name; honor that order exactly.
    for obj in mesh_parts(collection):
        shape, size = mesh_signature(obj)
        parts.append((obj.name_full, _float_bits(obj.matrix_world), shape))
        weight += size
    return tuple(parts), weight


class PreviewGeometryCache:
    """Pure bake outputs; eviction never retains Blender RNA objects or mutable state."""

    def __init__(self):
        self._items = OrderedDict()
        self._size = 0

    def clear(self):
        self._items.clear()
        self._size = 0

    def _fetch(self, key, weight, compute):
        entry = self._items.get(key)
        if entry is not None:
            self._items.move_to_end(key)
            return entry[0]
        shape = compute()  # Invalid geometry is never cached.
        weight = max(weight, 512)
        if weight <= _MAX_BYTES:
            self._items[key] = shape, weight
            self._size += weight
            while self._size > _MAX_BYTES or len(self._items) > _MAX_ENTRIES:
                self._size -= self._items.popitem(last=False)[1][1]
        return shape

    def source(self, collection, mirror):
        signature, size = collection_signature(collection)
        return self._fetch(("source", bool(mirror), signature), size, lambda: bake_source(collection, mirror))

    def guide(self, obj, bind, center, mirror, *, seed=None):
        if seed is None:
            geometry, size = mesh_signature(obj)
        else:
            points, faces = seed
            # Seed coordinates are not limited to Blender mesh float32 here.
            geometry = ("seed", _float_bits(points), faces)
            size = len(points) * 128 + len(faces) * 64
        key = ("guide", bool(mirror), _float_bits(bind), _float_bits(tuple(center)),
               _float_bits(tuple(obj.scale)), geometry)
        return self._fetch(key, size, lambda: bake_guide_shape(obj, bind, center, mirror, seed=seed))

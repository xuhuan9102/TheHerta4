"""Align packed ZZMI shading frames along exactly coincident mesh boundaries."""

from itertools import combinations

import numpy


_TRIANGLE_EDGES = ((0, 1), (1, 2), (2, 0))


def _boundary_edges(indices, position_ids, ranges):
    by_position = {}
    for start, end in ranges:
        triangles = indices[start:end].reshape(-1, 3)
        edges = triangles[:, _TRIANGLE_EDGES].reshape(-1, 2)
        endpoints = position_ids[edges]
        keys = numpy.sort(endpoints, axis=1)
        _, first, counts = numpy.unique(keys, axis=0, return_index=True, return_counts=True)
        for row in first[counts == 1]:
            low, high = map(int, keys[row])
            if low == high:
                continue
            forward = endpoints[row, 0] == low
            left, right = map(int, edges[row] if forward else edges[row, ::-1])
            by_position.setdefault((low, high), []).append((start, forward, left, right))
    return by_position


def _compatible(left, right, normals, tangents, matching_channels):
    sign = tangents[left, 3]
    return (
        left != right
        and abs(sign) == 1
        and sign == tangents[right, 3]
        and all(numpy.array_equal(channel[left], channel[right]) for channel in matching_channels)
        and numpy.dot(normals[left], normals[right]) > 0
        and numpy.dot(tangents[left, :3], tangents[right, :3]) > 0
    )


def _link_rows(groups, left, right):
    rows = groups.get(left, {left}) | groups.get(right, {right})
    for row in rows:
        groups[row] = rows


def _same_frame_direction(left, right):
    # Adjacent UV islands can produce slightly different tangents at a
    # shared vertex. Keep differently oriented UV frames independent.
    return numpy.dot(left, right) > 0.98 * numpy.linalg.norm(left) * numpy.linalg.norm(right)


def align_exact_seam_frames(vertices, ib, drawcall_loop_ranges):
    """Align normals and tangents in place, without moving or merging vertices.

    Match open edges in different draw ranges with opposite winding. Compare
    positions exactly. UVs, skinning, and tangent handedness must agree so
    the joined shading frame has the same interpretation on both sides.
    """
    fields = vertices.dtype.names or ()
    if not {"POSITION", "NORMAL", "TANGENT", "TEXCOORD"}.issubset(fields):
        return 0
    ranges = sorted(
        (record["loop_start"], record["loop_start"] + record["loop_count"])
        for record in drawcall_loop_ranges
        if not record["reused"] and record["loop_count"]
    )
    if len(ranges) < 2:
        return 0

    positions = vertices["POSITION"]
    normals = vertices["NORMAL"]
    tangents = vertices["TANGENT"]
    if (
        positions.shape != (len(vertices), 3)
        or normals.shape != positions.shape
        or tangents.shape != (len(vertices), 4)
        or any(array.dtype.kind != "f" for array in (positions, normals, tangents))
    ):
        return 0

    indices = numpy.asarray(ib, dtype=numpy.intp)
    if (
        indices.ndim != 1 or indices.size == 0
        or indices.min() < 0 or indices.max() >= len(vertices)
        or any(start < 0 or end > len(indices) or start % 3 or end % 3 for start, end in ranges)
        or any(end > next_start for (_, end), (next_start, _) in zip(ranges, ranges[1:]))
    ):
        return 0

    skin_channels = [vertices[field] for field in fields if field.startswith(("BLENDINDICES", "BLENDWEIGHT"))]
    matching_channels = [vertices["TEXCOORD"], *skin_channels]
    _, position_ids = numpy.unique(positions, axis=0, return_inverse=True)
    position_ids = position_ids.ravel()
    boundaries = _boundary_edges(indices, position_ids, ranges)

    groups = {}
    shared_points = {}
    for edges in boundaries.values():
        if len(edges) != 2:
            continue
        (owner_a, forward_a, start_a, end_a), (owner_b, forward_b, start_b, end_b) = edges
        if forward_a == forward_b:
            continue
        for left, right in ((start_a, start_b), (end_a, end_b)):
            if not numpy.isfinite(positions[left]).all():
                continue
            if _compatible(left, right, normals, tangents, matching_channels):
                _link_rows(groups, left, right)
                key = (position_ids[left], owner_a, owner_b)
                shared_points.setdefault(key, set()).add((left, right))

    for candidates in shared_points.values():
        for (a_left, a_right), (b_left, b_right) in combinations(sorted(candidates), 2):
            if groups[a_left] is groups[b_left]:
                continue
            if _compatible(a_left, b_left, normals, tangents, skin_channels) and all(
                _same_frame_direction(normals[left], normals[right])
                and _same_frame_direction(tangents[left, :3], tangents[right, :3])
                for left, right in ((a_left, b_left), (a_right, b_right))
            ):
                _link_rows(groups, a_left, b_left)

    repaired = 0
    for rows in {tuple(sorted(group)) for group in groups.values()}:
        rows = list(rows)
        if numpy.all(normals[rows] == normals[rows[0]]) and numpy.all(
            tangents[rows, :3] == tangents[rows[0], :3]
        ):
            continue
        normal = normals[rows].mean(axis=0, dtype=numpy.float64)
        normal_length = numpy.linalg.norm(normal)
        if not numpy.isfinite(normal_length) or normal_length < 1e-8:
            continue
        normal /= normal_length
        tangent = tangents[rows, :3].mean(axis=0, dtype=numpy.float64)
        tangent -= normal * numpy.dot(tangent, normal)
        tangent_length = numpy.linalg.norm(tangent)
        if not numpy.isfinite(tangent_length) or tangent_length < 1e-8:
            continue
        normals[rows] = normal
        tangents[rows, :3] = tangent / tangent_length
        repaired += len(rows)
    return repaired

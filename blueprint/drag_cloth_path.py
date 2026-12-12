"""Explicit garment travel handles, independent of the Blender UI."""

import numpy as np


def path_points(settings):
    start = getattr(settings, "cloth_path_start", None)
    end = getattr(settings, "cloth_path_end", None)
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise ValueError("穿脱箭头需要同时指定起点和端点")
    points = np.array(
        [np.asarray(obj.matrix_world, float)[:3, 3] for obj in (start, end)]
    )
    if not np.isfinite(points).all() or np.linalg.norm(points[1] - points[0]) < 1e-6:
        raise ValueError("穿脱箭头的起点和端点不能重合，坐标必须有效")
    return points


def exported_path(settings, reference=None, export=None, mirror=None):
    points = path_points(settings)
    if points is None:
        return None
    matrix = np.eye(4)
    # Match _evaluate_zone_field: export * reference^-1 * mirror * world.
    for transform in (mirror, reference, export):
        if transform is not None:
            matrix = np.asarray(transform, float).reshape(4, 4) @ matrix
    transformed = np.c_[points, np.ones(2)] @ matrix.T
    return transformed[:, :3]


def proxy_rim(points, faces, up, center=None):
    """Find the moving edge after welding display seams, including thick shells."""
    from .drag_cloth_geometry import _boundary_loops

    _, first, weld = np.unique(np.rint(points / 1e-6).astype(np.int64), axis=0,
                               return_index=True, return_inverse=True)
    topology = np.unique(np.sort(weld[faces], axis=1), axis=0)
    topology = topology[(np.diff(topology, axis=1) > 0).all(1)]
    _, loops = _boundary_loops(topology)
    height = points @ up
    span = float(np.ptp(height))
    lateral = points - height[:, None] * up
    width = np.linalg.norm(np.ptp(lateral, axis=0))
    # Ignore buttonholes and narrow seam slits. Inner and outer rims at
    # the same end must drive a single sleeve, even on disconnected layers.
    rims = [first[loop] for loop in loops if len(loop) >= 3
            and np.linalg.norm(np.ptp(lateral[first[loop]], axis=0)) >= width*.18]
    if rims:
        if center is None:
            primary = max(rims, key=lambda rim: height[rim].mean())
        else:
            primary = min(rims, key=lambda rim: np.linalg.norm(points[rim].mean(0) - center))
        level = height[primary].mean()
        same_end = [rim for rim in rims if abs(height[rim].mean() - level) <= max(.04*span, 1e-5)]
        layered = any(np.linalg.norm(lateral[rim].mean(0)-lateral[primary].mean(0)) < width*.25
                      for rim in same_end if rim is not primary)
        return np.concatenate(same_end), True, layered
    # Use the end face of an oriented bounding box. Grow the support band
    # on a rounded cap, where an exact extremum may be just one vertex.
    band = max(.035*span, 1e-6)
    rim = first[height[first] >= height.max()-band]
    if len(rim) < 3:
        rim = first[np.argsort(height[first])[-min(8, len(first)):]]
    return rim, False, False


def proxy_path(points, faces, direction, up_axis="AUTO", center=None, travel_ratio=.75):
    """Infer a path for the arrow tool or an automatic closed/layered garment."""
    points = np.asarray(points, float)
    if len(points) < 3 or not np.isfinite(points).all():
        raise ValueError("代理需要有效的衣物网格")
    up = np.array([0., 0., 1.])
    if up_axis != "AUTO":
        up = np.eye(3)["XYZ".index(up_axis[-1])] * (-1 if up_axis.startswith("-") else 1)
    else:
        unique = np.unique(points, axis=0)
        if len(unique) < 3:
            raise ValueError("衣物网格没有有效面积")
        _, spread, axes = np.linalg.svd(unique - unique.mean(0), full_matrices=False)
        if spread[0] > 1.6 * spread[1]:
            up = axes[0]
        elif spread[1] > 1.6 * spread[2] and spread[2] > 1e-4 * spread[0]:
            up = axes[2]
        if up[np.argmax(np.abs(up))] < 0:
            up = -up
    if direction == "POSITIVE":
        up = -up
    height = points @ up
    middle = (height.min()+height.max())*.5
    if direction == "AUTO" and center is not None and center @ up < middle:
        up, height = -up, -height
    rim, opened, layered = proxy_rim(points, faces, up, center if direction == "AUTO" else None)
    start = points[rim].mean(0)
    if opened and start @ up < (height.min()+height.max())*.5:
        up = -up
        height = -height
    if not opened:
        start += up * (height.max() - start @ up)
    distance = (start @ up - height.min()) * travel_ratio
    if distance < 1e-6:
        raise ValueError("衣物沿穿脱方向没有有效行程，请调整衣物向上轴或指定行程箭头")
    return np.stack((start, start - up*distance)), opened, layered


def suggest_path(points, faces, center, direction="NEGATIVE", body=None, *, proxy=False):
    """Initial suggestion only; endpoint handles remain the user's authority."""
    from .drag_cloth_geometry import _boundary_loops

    points = np.asarray(points, float)
    if proxy:
        return proxy_path(points, faces, direction, center=center)[0]
    _, loops = _boundary_loops(faces)
    if not loops:
        raise ValueError("未找到衣物开口，请手动指定箭头起点和端点")
    centers = np.array([points[ring].mean(0) for ring in loops])
    distance = np.linalg.norm(centers - center, axis=1)
    chosen = int(np.argmin(distance))
    start = centers[chosen]
    # Pair symmetric sock cuffs at the same level for a shared region handle.
    nearby = abs(centers[:, 2] - start[2]) < max(np.ptp(points[:, 2]) * 0.03, 0.001)
    start = centers[nearby].mean(0)
    up = np.array([0.0, 0.0, 1.0])
    sign = 1 if direction == "POSITIVE" else -1
    height = max(float(np.ptp(points @ up)), 0.01)
    length = height * 0.75
    if sign > 0 and len(loops) >= 4:
        above = centers[:, 2] > start[2] + height * 0.2
        if above.any():
            length = max(
                0.01, float(centers[above, 2].min() - start[2] - height * 0.08)
            )
    elif sign < 0 and len(loops) == 3 and body is not None:
        body = np.asarray(body, float)
        calf = body[:, 2].min() + np.ptp(body[:, 2]) * 0.06 + height
        length = max(0.01, float(start[2] - calf))
    return np.array([start, start + sign * up * length])

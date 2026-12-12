"""Build rest topology and live body bindings for the GPU cloth proxy."""

import numpy as np

from .drag_cloth_proxy_core import (
    BodySections, Followers, ProxySectionCoverageError, SleeveSolver, islands, local_frames, unit,
)
from .drag_cloth_path import proxy_rim


class ProxyRenderStretch:
    """Keep the render mesh connected when neighbouring proxy patches diverge."""

    def __init__(self, vertices, faces, area_ratio=.3):
        self.vertices = np.asarray(vertices, dtype=float)
        self.faces = faces
        _, weld = np.unique(np.rint(self.vertices / 1e-6).astype(np.int64), axis=0, return_inverse=True)
        self.weld = weld
        self.counts = np.bincount(weld)[:, None]
        self.rest = np.zeros((len(self.counts), 3))
        np.add.at(self.rest, weld, self.vertices)
        self.rest /= self.counts

        a, b, c = weld[faces].T
        edges = np.unique(np.sort(np.column_stack((np.r_[a, b, c], np.r_[b, c, a])), axis=1), axis=0)
        self.edges = edges[edges[:, 0] != edges[:, 1]]
        self.edge_lengths = self._lengths(self.rest)
        self.minimum_lengths = .65 * self.edge_lengths
        self.limits = np.maximum(self.edge_lengths * 1.7, self.edge_lengths + 1e-4)
        self.tolerance = np.maximum(self.edge_lengths * 1.82, self.limits)
        self.welded_faces = weld[faces]
        self.rest_normals = self._face_normals(self.rest, self.welded_faces)
        self.minimum_areas = area_ratio * np.linalg.norm(self.rest_normals, axis=1)

        # Edges of the same colour share no vertices and can be projected together.
        occupied = [0] * len(self.rest)
        groups = []
        for index, (left, right) in enumerate(self.edges.tolist()):
            mask = occupied[left] | occupied[right]
            colour = (mask ^ (mask + 1)).bit_length() - 1
            if colour == len(groups):
                groups.append([])
            groups[colour].append(index)
            occupied[left] |= 1 << colour
            occupied[right] |= 1 << colour
        self.groups = []
        for group in groups:
            left, right = self.edges[group].T
            rest_direction = unit(self.rest[right] - self.rest[left])
            self.groups.append((left, right, self.minimum_lengths[group], self.limits[group], rest_direction))

    def _lengths(self, points):
        left, right = self.edges.T
        return np.linalg.norm(points[right] - points[left], axis=1)

    @staticmethod
    def _face_normals(points, faces):
        a, b, c = np.moveaxis(points[faces], 1, 0)
        return np.cross(b - a, c - a)

    def _surface_normals(self, points):
        face_normals = self._face_normals(points, self.faces)
        normals = np.zeros_like(points)
        for corner in self.faces.T:
            np.add.at(normals, corner, face_normals)
        return unit(normals)

    def _restore_area(self, points, face_normals, areas):
        small = areas < self.minimum_areas
        faces = self.welded_faces[small]
        a, b, c = np.moveaxis(points[faces], 1, 0)
        length = areas[small, None]
        normal = np.where(length > 1e-12, unit(face_normals[small]), unit(self.rest_normals[small]))
        gradient = np.stack((np.cross(b - c, normal), np.cross(c - a, normal), np.cross(a - b, normal)), axis=1)
        error = self.minimum_areas[small] - areas[small]
        step = error / np.maximum(np.sum(gradient * gradient, axis=(1, 2)), 1e-12)
        offsets = np.zeros_like(points)
        counts = np.zeros(len(points))
        np.add.at(offsets, faces.ravel(), (gradient * step[:, None, None]).reshape(-1, 3))
        np.add.at(counts, faces.ravel(), 1)
        points += offsets / np.maximum(counts, 1)[:, None]

    def apply(self, positions, normals):
        if not len(self.edges):
            return positions, normals
        displacement = np.zeros_like(self.rest)
        np.add.at(displacement, self.weld, positions - self.vertices)
        displacement /= self.counts
        points = self.rest + displacement
        welded_positions = self.vertices + displacement[self.weld]
        lengths = self._lengths(points)
        for iteration in range(320):
            face_normals = self._face_normals(points, self.welded_faces)
            areas = np.linalg.norm(face_normals, axis=1)
            if (np.all(lengths <= self.tolerance) and np.all(lengths >= self.minimum_lengths * .98)
                    and np.all(areas >= self.minimum_areas * .98)):
                if iteration == 0 and np.all(np.abs(welded_positions - positions) < 1e-6):
                    return positions, normals
                break
            self._restore_area(points, face_normals, areas)
            for left, right, minimum, limit, rest_direction in self.groups:
                delta = points[right] - points[left]
                lengths = np.linalg.norm(delta, axis=1)
                direction = np.where(lengths[:, None] > 1e-12, unit(delta), rest_direction)
                correction = .5 * direction * (lengths - np.clip(lengths, minimum, limit))[:, None]
                points[left] += correction
                points[right] -= correction
            lengths = self._lengths(points)
        else:
            # If the projection has not converged, retain each piece's translation
            # and reduce only its local deformation enough to meet the bound.
            pieces = np.empty(len(self.rest), dtype=int)
            pieces[self.weld] = islands(self.vertices, self.faces)
            edge_pieces = pieces[self.edges[:, 0]]
            for piece in np.unique(edge_pieces[lengths > self.tolerance]):
                mask = (edge_pieces == piece) & (lengths > self.tolerance)
                factor = np.min((self.tolerance[mask] - self.edge_lengths[mask]) /
                                (lengths[mask] - self.edge_lengths[mask]))
                nodes = pieces == piece
                displacement = points[nodes] - self.rest[nodes]
                translation = displacement.mean(axis=0)
                points[nodes] = self.rest[nodes] + translation + factor * (displacement - translation)

        repaired = self.vertices + (points - self.rest)[self.weld]
        return repaired, self.transport_normals(positions, repaired, normals)

    def transport_normals(self, positions, repaired, normals):
        before = self._surface_normals(positions)
        after = self._surface_normals(repaired)
        # Rotate the existing normals with the repaired surface so authored split
        # normals retain their shading offsets.
        axis = np.cross(before, after)
        cross = np.cross(axis, normals)
        cosine = np.einsum("ij,ij->i", before, after)
        rotated = normals + cross + np.cross(axis, cross) / np.maximum(1 + cosine, 1e-6)[:, None]
        rotated[cosine < -.999] = after[cosine < -.999]
        return unit(rotated)


def _rigid_islands(vertices, labels, axial_only):
    span = np.ptp(vertices[:, 2])
    rigid = []
    for label in np.unique(labels):
        extent = np.ptp(vertices[labels == label], axis=0)
        # A hoop can wrap the whole leg while taking up little of the sleeve height.
        size = extent[2] if axial_only else np.linalg.norm(extent)
        if size < span * .16:
            rigid.append(int(label))
    return rigid


def _proxy_guides(body, vertices, lower, upper, motion, labels, rigid):
    def sections(cloth):
        return BodySections(
            body, cloth, lower - .001, upper + .001, 64,
            extend_lower=motion == "track", fit_ends=motion == "compress",
        )

    if motion == "compress":
        span = upper - lower
        low_rows = vertices[vertices[:, 2] < lower + .48 * span, 0]
        if len(low_rows) >= 24:
            left, right = np.quantile(low_rows, (.25, .75))
            center = .5 * (left + right)
            half = vertices[:, 0] <= center
            if right - left > .06 * span and min(half.sum(), (~half).sum()) >= 12:
                try:
                    guides = (sections(vertices[half]), sections(vertices[~half]))
                except ProxySectionCoverageError:
                    guides = None
                if guides is not None:
                    separation = np.abs(guides[0].centers[:, 0] - guides[1].centers[:, 0])
                    if np.count_nonzero(separation > .06 * span) >= 6:
                        transition = .35
                        if np.any(separation < .02 * span):
                            # Above the fork each leg needs its own half of
                            # the common contour. With a shared centre the
                            # angle flips by pi across the middle seam.
                            split = []
                            for sign, subset in ((-1, half), (1, ~half)):
                                keep = np.flatnonzero((body[..., 0].mean(1) - center)*sign >= 0)
                                try:
                                    guide = BodySections(body[keep], vertices[subset], lower-.001,
                                                         upper+.001, 64, fit_ends=True)
                                except ProxySectionCoverageError:
                                    break
                                guide.cuts = [(3*keep[ids//3]+ids%3, blend, height)
                                              for ids, blend, height in guide.cuts]
                                split.append(guide)
                            if len(split) == 2:
                                guides = tuple(split)
                                transition = .84
                        # The shared fabric above the fork blends smoothly. A rigid
                        # island always follows the same leg along its entire track.
                        width = .35 + (transition-.35)*np.clip((vertices[:,2]-lower)/span*6-4,0,1)
                        t = np.clip(.5 + (vertices[:, 0] - center) / (width * (right - left)), 0, 1)
                        t = t * t * (3 - 2 * t)
                        for label in rigid:
                            piece = labels == label
                            t[piece] = float(vertices[piece, 0].mean() > center)
                        return guides, (1 - t, t)

    if motion == "track":
        span = float(np.max(np.linalg.norm(vertices[:, :2] - np.median(vertices[:, :2], axis=0), axis=1)))
        guide = BodySections(body, vertices, lower - .001, upper + .001, 64, span, extend_lower=True, fit_ends=True)
    else:
        guide = sections(vertices)
    return (guide,), (np.ones(len(vertices)),)


def _sliding_hoop(vertices, travel):
    if np.ptp(vertices[:, 2]) >= .4 * travel:
        return False
    offset = vertices[:, :2] - vertices[:, :2].mean(axis=0)
    radii = np.linalg.norm(offset, axis=1)
    if np.quantile(radii, .05) < .35 * np.median(radii):
        return False
    angles = np.mod(np.arctan2(offset[:, 1], offset[:, 0]), 2 * np.pi)
    ordered = np.sort(angles)
    return np.max(np.diff(np.r_[ordered, ordered[0] + 2 * np.pi])) < .5 * np.pi


def _move_hoop(vertices, normals, guide, travel, progress, surface_gap=.001):
    level, angle, radius = guide.parameters(vertices)
    destination = level - travel * progress
    clearance = radius - guide.radius(level, angle)
    clearance = clearance + (np.clip(clearance, surface_gap, surface_gap + .008) - clearance) * min(progress * 4, 1)
    attached = guide.points(destination, angle, clearance)
    center = vertices.mean(axis=0)
    heights = np.array([center[2], center[2] - travel * progress])
    centers = guide.center(heights)
    samples = np.linspace(0, 2 * np.pi, 32, endpoint=False)
    widths = guide.radius(heights[:, None], samples[None]).mean(axis=1)
    scale = np.clip(widths[1] / max(widths[0], 1e-6), .6, 1.5)
    loose = vertices.copy()
    loose[:, :2] = centers[1] + (vertices[:, :2] - centers[0]) * scale
    loose[:, 2] = destination
    moved = loose + .65 * (attached - loose)
    if progress:
        guide.project(moved, surface_gap)
    return moved, normals


def _same_limb(body, vertices, faces):
    middle = (body[:, :, 0].min() + body[:, :, 0].max()) * .5
    panels = vertices[faces]
    area = np.linalg.norm(ProxyRenderStretch._face_normals(vertices, faces), axis=1)
    side = panels[:, :, 0].mean(axis=1) - middle
    support = np.sum(area[side > 0])
    total = area.sum()
    if total <= 0 or max(support, total - support) < .7 * total:
        return np.ones(len(body), dtype=bool)
    direction = 1 if support > total * .5 else -1
    return (body[:, :, 0].mean(axis=1) - middle) * direction > 0


class CompressionPath:
    def __init__(self, rest, faces, start, end, branched):
        self.direction = unit(end - start)
        self.distance = np.linalg.norm(end - start)
        self.material = (rest - start) @ self.direction
        self.fraction = np.clip(self.material / self.distance, 0, 1)
        self.remaining = np.maximum(self.distance - self.material, 0)
        self.past_end = self.material >= self.distance
        # Reserve a narrow strip behind the endpoint while the rest can pleat.
        panels = self.material[faces].mean(axis=1) - self.distance
        beyond = panels > 0
        self.release = 0.
        if beyond.any():
            area = np.linalg.norm(ProxyRenderStretch._face_normals(rest, faces), axis=1)[beyond]
            sorted_panels = np.argsort(panels[beyond])
            cumulative = np.cumsum(area[sorted_panels])
            self.release = panels[beyond][sorted_panels[np.searchsorted(cumulative, .72 * cumulative[-1])]]
        width = max(.012, min(.04, np.ptp(self.material) * .065))
        grip = np.clip(1 - np.abs(self.material) / width, 0, 1)
        self.grip = np.where(self.past_end, 1, grip * grip * (3 - 2 * grip))
        self.fold_depth = min(.032 if branched else .025, .065 * self.distance)

    def apply(self, points, rest, progress, normals=None):
        motion = (points - rest) @ self.direction
        fraction = self.fraction
        wave = 2 * np.pi * 4 * fraction
        guided = motion + (self.distance * progress - motion) * self.grip
        # Keep the solver's profile outside of the fold at the stop. Leave a
        # varying axial depth inside that fold so the hem never forms a cut plane.
        approach = np.clip(1 - (self.remaining - guided) / self.fold_depth, 0, 1)
        pleat = self.fold_depth * progress ** 2 * np.sin(np.pi * fraction) * approach
        advance = np.minimum(guided, self.remaining) - pleat * (.5 - .5 * np.cos(wave))
        advance = np.where(self.past_end, 0, advance)
        moved = points + (advance - motion)[:, None] * self.direction
        if normals is None:
            return moved
        lift = pleat * (.6 + .4 * np.sin(wave))
        if self.release > 0:
            beyond = np.clip((self.material - self.distance) / self.release, 0, 1)
            rear_fold = .02 * progress * np.minimum(beyond * 14, 1) * (1 - beyond ** 3)
            lift += rear_fold * (.74 + .26 * np.cos(4 * np.pi * beyond))
        transverse = normals - (normals @ self.direction)[:, None] * self.direction
        return moved + unit(transverse) * lift[:, None]

    def hold_cuff(self, points, target):
        correction = ((target - points) @ self.direction) * self.grip
        return points + correction[:, None] * self.direction


def _body_bindings(guide, body_faces, base, sides):
    # Two cut edges per sample, four live vertices. Outside the connected
    # limb keep the last contour and the axial distance beyond it.
    data = np.zeros((len(guide.heights), sides, 3, 4), "<f4")
    columns = np.arange(sides) * guide.spokes // sides
    for i, (ids, weights, height) in enumerate(guide.cuts):
        data[i, :, 0].view("<u4")[:] = body_faces.ravel()[ids[columns]] + base
        data[i, :, 1] = weights[columns]
        data[i, :, 2, 0] = guide.heights[i] - height
    return data


def build_limb_proxy(positions, normals, faces, body_faces, path, base, *,
                     motion, paths, runtime_count, min_span=.05, surface_gap=.001, budget=2450):
    """Export only rest particles, body cuts and bilinear follower coordinates."""
    rows = np.unique(faces)
    if np.intersect1d(rows, body_faces).size:
        raise ValueError("衣物与碰撞体不能使用相同顶点")
    used = np.union1d(rows, body_faces)
    if not np.isfinite(positions[used]).all() or not np.isfinite(normals[used]).all():
        raise ValueError("衣物或碰撞体含有非有限坐标或法线")
    faces = np.searchsorted(rows, faces)
    origin, endpoint = np.asarray(path, float)
    distance = float(np.linalg.norm(origin - endpoint))
    if not np.isfinite(distance) or distance < 1e-6:
        raise ValueError("穿脱行程必须有效")
    axis = (origin - endpoint) / distance
    side = np.eye(3)[0 if abs(axis[0]) < .95 else 1]
    side -= np.dot(side, axis) * axis
    side /= np.linalg.norm(side)
    frame = np.column_stack((side, np.cross(axis, side), axis))
    vertices = (positions[rows] - origin) @ frame
    rim, opened, _ = proxy_rim(vertices, faces, np.array([0., 0., 1.]), np.zeros(3))
    rim = rim[np.argsort(np.linalg.norm(vertices[rim], axis=1))]
    body_positions = positions[body_faces]
    body = (body_positions - origin) @ frame
    lo, hi = vertices[:, 2].min(), vertices[:, 2].max()
    if hi - lo < 1e-6:
        raise ValueError("代理沿穿脱方向没有有效长度")
    axes, ends = {}, {}
    for zone, _, arrow in paths:
        vector = arrow[1] - arrow[0]
        length = float(np.linalg.norm(vector))
        if not np.isfinite(length) or length < 1e-6 or abs(vector @ axis) < .7*length:
            raise ValueError("同一代理的穿脱箭头需要沿衣物同一轴向")
        axes[zone] = (*(vector/length), length)
        ends[zone] = 1 if vector @ axis < 0 else 2
    two_ends = 2 in ends.values()
    if two_ends:
        distance = (hi-lo) * (1-min_span)
        if any(value[3] > distance + 1e-6 for value in axes.values()):
            raise ValueError("穿脱箭头超过双端可用长度，请缩短行程或减小双端最小保留长度")
    elif motion == "compress" and distance >= .97 * (hi - lo):
        raise ValueError(
            f"代理穿脱箭头超过衣物可压缩长度（行程 {distance:.4f}，上限 {(hi-lo)*.97:.4f}），"
            "可改用沿肢体整体滑移"
        )
    lower = lo if motion == "compress" else lo - distance
    labels = islands(vertices, faces)
    rigid = _rigid_islands(vertices, labels, axial_only=motion == "compress")
    # A hoop must wrap the whole sleeve. Binding it to a single patch at its
    # centre would swing the far side through the limb on flexion.
    rigid = [label for label in rigid if not _sliding_hoop(vertices[labels == label], distance)]
    same_limb = _same_limb(body_positions, positions[rows], faces)
    try:
        guides, guide_weights = _proxy_guides(body[same_limb], vertices, lower, hi, motion, labels, rigid)
    except ProxySectionCoverageError:
        if same_limb.all():
            raise
        guides, guide_weights = _proxy_guides(body, vertices, lower, hi, motion, labels, rigid)
        same_limb[:] = True

    # One independent D3D11 thread group per sleeve. Even two branches fit
    # the shared budget, and all Jacobi sweeps stay in group memory.
    capacity = max(64, int(budget)) // len(guides)
    sides = 32 if capacity >= 384 else 16 if capacity >= 128 else 8
    rings = min(24, capacity // sides)
    nodes, bindings, followers = [], [], []
    for guide, influence in zip(guides, guide_weights):
        gap = guide.gap(vertices)
        # Anchor the sleeve near the inner skin. Outer layers retain their
        # own depth even where a fold presses the inner layer onto the body.
        near = (influence >= .5) & (gap >= -.003) & ~np.isin(labels, rigid)
        inner = float(np.quantile(gap[near], .05)) if near.any() else surface_gap
        clearance = float(np.clip(inner, surface_gap, surface_gap + .01))
        sleeve = SleeveSolver(guide, lo, hi, rings, sides, clearance, distance, 0., motion)
        support = Followers(vertices, labels, sleeve, rigid)
        z = sleeve.rest[:, 2]
        step = guide.heights[1] - guide.heights[0]
        weight = np.ones_like(z)
        if two_ends:
            weight = sleeve.material
        elif motion == "compress":
            # Pin the grab at the arrow start. Spread the gathered length
            # just beyond the stop so adjacent rings cannot all collapse.
            grip = np.clip(vertices[rim, 2].mean() if opened else hi, lo + distance/.97, hi)
            anchor = max(lo, grip - 1.25 * distance)
            weight = np.clip((z - anchor) / (grip - anchor), 0., 1.)
        rest = np.empty((len(z), 2, 4), "<f4")
        rest[:, 0, :3] = sleeve.rest
        rest[:, 0, 3] = (z - guide.heights[0]) / step
        travel = np.full_like(z, distance) if two_ends else distance * weight
        rest[:, 1] = np.column_stack((travel / step, weight, travel, np.full_like(z, clearance - surface_gap)))
        nodes.append(rest)
        bindings.append(_body_bindings(guide, body_faces[same_limb], base, sides))
        follow = np.empty((len(rows), 3, 4), "<f4")
        follow[:, 0] = np.c_[support.ids[:, 0], support.u, support.v, influence]
        # Measure thickness in the unwrinkled contact frame. A compressed
        # quad can tilt almost 90 degrees at a fold and flatten the lining.
        surface = guide.points(z, sleeve.theta, 0.)
        contact = local_frames(surface[support.ids], support.u, support.v)
        center = np.einsum("ni,nij->nj", support.weights, sleeve.rest[support.ids])
        follow[:, 1, :3] = np.einsum("ni,nij->nj", vertices-center, contact)
        follow[~support.soft, 1, :3] = support.offset[~support.soft]
        # Cap interiors and hardware must not be projected onto the tube wall.
        follow[:, 1, 3] = np.where(support.soft & (gap >= -.003), np.maximum(0., gap-inner), -1.)
        follow[:, 2, :3] = np.einsum("ni,nij->nj", normals[rows] @ frame, support.rest_frames)
        # A long render edge is a chord of the body contour. Estimate how
        # much its midpoint cuts into a curved surface, in sleeve cell units.
        angle = guide.parameters(vertices)[1]
        left, right = faces.ravel(), faces[:, [1, 2, 0]].ravel()
        arc = np.abs((angle[left]-angle[right]+np.pi) % (2*np.pi) - np.pi)
        arc[(gap[left] < -.003) | (gap[right] < -.003)] = 0.
        widest = np.zeros(len(rows))
        np.maximum.at(widest, left, arc)
        np.maximum.at(widest, right, arc)
        sagitta = (1-np.cos(.5*np.minimum(widest, .8))) / (2*np.sin(np.pi/sides))
        follow[:, 2, 3] = support.soft * (1 + sagitta)
        followers.append(follow)
    # Grab routing only needs the selected edge, the direction and a valid
    # support index per render row. No boundary loop or QEM on the render
    # mesh is required, even when the inner and outer layers join at both ends.
    config = np.zeros((17, 4), "<f4")
    particles = len(guides)*rings*sides
    config[0] = [particles, runtime_count, 0, 1]
    config[1, 3] = min(len(rim), 128)
    config[2] = [-.6, .85, surface_gap, .0012]
    config[3] = [3, 3, .00003, .0008]
    config[4, 2] = .016
    config[6] = [*axis, hi-lo]
    config[7, :3] = side
    config[7, 3] = (rings-1)/(hi-lo)
    if two_ends:
        config[13] = [0, 0, 1, min_span]
    config[15, 3] = 1
    followers = np.stack(followers)
    branch = followers[:, :, 0, 3].argmax(0)
    mapping = np.full(runtime_count, 0xFFFFFFFF, "<u4")
    mapping[rows+base] = branch*(rings*sides) + followers[branch, np.arange(len(rows)), 0, 0].astype(int)
    return {
        "config": config, "map": mapping,
        "representatives": (rows[rim[:128]]+base).astype("<u4"),
        "proxy_opening": opened,
        "path_controls": {zone: (end, min(axes[zone][3] / distance, 1.)) for zone, end in ends.items()},
        "path_axes": axes,
        "proxy_rows": (rows + base).astype("<u4"),
        "proxy_nodes": np.stack(nodes),
        "proxy_body": np.stack(bindings),
        "proxy_followers": followers,
        "proxy_sides": sides,
        "proxy_slide": motion == "track",
    }

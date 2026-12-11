"""Bake continuous cloth tracks in garment bind space."""

import numpy as np

from .drag_cloth_proxy_core import (
    BodySections, Followers, ProxySectionCoverageError, SleeveSolver, islands, local_frames, unit,
)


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


class ProxyBodyContact:
    """Resolve contact against actual body faces after expanding the sleeve followers."""

    def __init__(self, positions, normals, body_faces):
        from mathutils.bvhtree import BVHTree

        self.tree_type = BVHTree
        rows = np.unique(body_faces)
        self.body = self._tree(positions[rows], np.searchsorted(rows, body_faces).tolist())
        a, b, c = np.moveaxis(positions[body_faces], 1, 0)
        self.points = a
        self.normals = unit(np.cross(b - a, c - a))
        reverse = np.einsum("ij,ij->i", self.normals, normals[body_faces].sum(axis=1)) < 0
        self.normals[reverse] *= -1

    def limit_lift(self, points, rows, gap):
        limited = points.copy()
        for row in rows:
            nearest, _, face, distance = self.body.find_nearest(points[row], .12)
            if nearest is None or distance <= gap:
                continue
            offset = points[row] - np.asarray(nearest)
            if np.dot(offset, self.normals[face]) > 0:
                limited[row] -= offset * (.75 * (1 - gap / distance))
        return limited

    def _tree(self, positions, faces):
        return self.tree_type.FromPolygons(positions.tolist(), faces, all_triangles=True)

    def apply(self, positions, normals, stretch, rigid_groups, surface_gap):
        faces = stretch.faces.tolist()
        current = positions
        best = positions
        best_count = float("inf")
        passes = 36
        for iteration in range(passes + 1):
            hits = self._tree(current, faces).overlap(self.body)
            if not hits:
                best = current
                break
            cloth, body = np.asarray(hits, dtype=int).T
            count = len(np.unique(cloth))
            if count < best_count:
                best, best_count = current, count
            if iteration == passes:
                break
            vertices = stretch.faces[cloth]
            normal = self.normals[body]
            distance = np.einsum("ijk,ik->ij", current[vertices] - self.points[body, None], normal)
            push = np.clip(surface_gap - distance, 0, .013)
            offsets = np.zeros_like(stretch.rest)
            counts = np.zeros(len(stretch.rest))
            welded = stretch.weld[vertices].ravel()
            np.add.at(offsets, welded, (normal[:, None] * push[:, :, None]).reshape(-1, 3))
            np.add.at(counts, welded, (push > 0).ravel())
            correction = 1.1 * offsets / np.maximum(counts, 1)[:, None]
            for group in rigid_groups:
                active = group[counts[group] > 0]
                if len(active):
                    correction[group] = correction[active].mean(axis=0)
            current = current + correction[stretch.weld]
            if iteration % 3 == 2:
                current, _ = stretch.apply(current, normals)
        if best is positions:
            return positions, normals
        return best, stretch.transport_normals(positions, best, normals)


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
                        # The shared fabric above the fork blends smoothly. A rigid
                        # island always follows the same leg along its entire track.
                        t = np.clip(.5 + (vertices[:, 0] - center) / (.35 * (right - left)), 0, 1)
                        t = t * t * (3 - 2 * t)
                        for label in rigid:
                            piece = labels == label
                            t[piece] = float(vertices[piece, 0].mean() > center)
                        return guides, (1 - t, t)

    if motion == "track":
        span = float(np.max(np.linalg.norm(vertices[:, :2] - np.median(vertices[:, :2], axis=0), axis=1)))
        guide = BodySections(body, vertices, lower - .001, upper + .001, 64, span, extend_lower=True)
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


def _smooth_branch_skin(weights, mesh, flexible):
    # Average the sharp donor changes across short cloth edges, including UV seams.
    support = np.flatnonzero(weights.any(axis=0))
    field = np.zeros((len(mesh.rest), len(support)), dtype=weights.dtype)
    np.add.at(field, mesh.weld, weights[:, support])
    field /= mesh.counts
    left, right = mesh.edges.T
    influence = np.exp(-mesh.edge_lengths / .008)
    count = (np.bincount(left, influence, minlength=len(field))
             + np.bincount(right, influence, minlength=len(field)))[:, None]
    for _ in range(10):
        neighbors = np.zeros_like(field)
        np.add.at(neighbors, left, influence[:, None] * field[right])
        np.add.at(neighbors, right, influence[:, None] * field[left])
        average = np.divide(neighbors, count, out=field.copy(), where=count > 1e-6)
        field = .4 * field + .6 * average
    weights[np.ix_(flexible, support)] = field[mesh.weld[flexible]]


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


def bake_limb_track(positions, normals, faces, body_faces, weights, bones, path, base, compression_frame=None,
                    *, surface_gap=.001):
    from mathutils.kdtree import KDTree

    rows = np.unique(faces)
    faces = np.searchsorted(rows, faces)
    origin, endpoint = np.asarray(path, float)
    distance = float(np.linalg.norm(origin - endpoint))
    axis = (origin - endpoint) / distance
    side = np.eye(3)[int(np.argmin(np.abs(axis)))]
    motion = "track"
    if compression_frame is not None:
        origin = positions[rows].mean(axis=0)
        axis, side = np.array(compression_frame, dtype=float)
        axis /= np.linalg.norm(axis)
        motion = "compress"
    side -= np.dot(side, axis) * axis
    side /= np.linalg.norm(side)
    frame = np.column_stack((side, np.cross(axis, side), axis))
    vertices = (positions[rows] - origin) @ frame
    body_positions = positions[body_faces]
    body = (body_positions - origin) @ frame
    lo, hi = vertices[:, 2].min(), vertices[:, 2].max()
    if motion == "compress" and distance >= .97 * (hi - lo):
        raise ValueError("代理穿脱箭头超过衣物的可压缩行程，可改用沿肢体整体滑移")
    lower = lo if motion == "compress" else lo - distance
    labels = islands(vertices, faces)
    rigid = _rigid_islands(vertices, labels, axial_only=motion == "compress")
    same_limb = _same_limb(body_positions, positions[rows], faces)
    hoop_guide = None
    if motion == "track" and _sliding_hoop(vertices, distance):
        try:
            hoop_guide = BodySections(body[same_limb], vertices, lower - .002, hi + .002, 64, fit_ends=True)
        except ProxySectionCoverageError:
            pass
    if hoop_guide is None:
        try:
            guides, guide_weights = _proxy_guides(body[same_limb], vertices, lower, hi, motion, labels, rigid)
        except ProxySectionCoverageError:
            if same_limb.all():
                raise
            guides, guide_weights = _proxy_guides(body, vertices, lower, hi, motion, labels, rigid)
            same_limb[:] = True
    else:
        guides, guide_weights = (), ()
    source_normals = normals[rows] @ frame
    branched = len(guides) > 1
    followers = []
    for guide, influence in zip(guides, guide_weights):
        clearance = float(np.clip(np.median(guide.gap(vertices[influence >= .5])), surface_gap, surface_gap + .01))
        solver = SleeveSolver(guide, lo, hi, 15, 40, clearance, distance, 0.0, motion)
        follow = Followers(vertices, labels, solver, rigid)
        local_normals = np.einsum("ni,nij->nj", source_normals, follow.rest_frames)
        followers.append((solver, follow, local_normals, influence[:, None]))
    binding_islands = [np.flatnonzero(labels == label) for label in rigid]
    if motion == "track":
        # A short garment sliding over a long path follows one skin frame per
        # piece. Changing its bones independently at each vertex tears the hem.
        for label in np.unique(labels):
            piece = np.flatnonzero(labels == label)
            if label not in rigid and np.ptp(vertices[piece, 2]) < .4 * distance:
                binding_islands.append(piece)
    stretch = ProxyRenderStretch(positions[rows], faces, area_ratio=.45 if branched else .3)
    contact = ProxyBodyContact(positions, normals, body_faces)
    rigid_groups = [np.unique(stretch.weld[labels == label]) for label in rigid]
    flexible = np.flatnonzero(~np.isin(labels, rigid))
    compression = CompressionPath(positions[rows], faces, *path, branched) if motion == "compress" else None
    hardware = np.flatnonzero(np.isin(labels, rigid)) if branched else np.empty(0, int)
    if compression:
        compression.grip[hardware] = 0
    hoops = []
    if branched:
        for part in binding_islands:
            if _sliding_hoop(vertices[part], distance):
                branch = int(np.argmax([influence[part].mean() for influence in guide_weights]))
                hoops.append((part, guides[branch]))
    if hoop_guide is not None:
        binding_islands = [np.arange(len(rows))]
        rigid_groups = [np.arange(len(stretch.rest))]
    body_rows = np.unique(body_faces[same_limb])
    used_bones = bones[body_rows][weights[body_rows] > 0]
    if not len(used_bones):
        raise ValueError("沿肢体整体滑移的碰撞体没有有效蒙皮权重")
    palette_size = int(used_bones.max()) + 1
    tree = KDTree(len(body_rows))
    for row in body_rows:
        tree.insert(positions[row], int(row))
    tree.balance()
    row_indices = np.arange(len(rows))
    samples = 17
    track = np.zeros((samples, len(rows), 4, 4), "<f4")
    neighbor_count = min(8, len(body_rows))
    for index, level in enumerate(np.linspace(0, 1, samples)):
        mesh = np.zeros_like(vertices)
        display_normals = np.zeros_like(vertices)
        if hoop_guide is not None:
            mesh, display_normals = _move_hoop(vertices, source_normals, hoop_guide, distance, level, surface_gap)
        else:
            for solver, follow, local_normals, influence in followers:
                for _ in solver.advance(level):
                    pass
                clearance = surface_gap * min(level * 4, 1) if level else None
                surface = follow.publish(solver.current, clearance)
                mesh += influence * surface
                patches = local_frames(solver.current[follow.ids], follow.u, follow.v)
                display_normals += influence * np.einsum("nij,nj->ni", patches, local_normals)
        for part, guide in hoops:
            center = vertices[part, 2].mean()
            travel = distance * np.clip((center - lo) / (hi - lo), 0, 1)
            mesh[part], display_normals[part] = _move_hoop(vertices[part], source_normals[part], guide, travel, level, surface_gap)
        mesh = mesh @ frame.T + origin
        display_normals = unit(display_normals @ frame.T)
        adjusted = compression.apply(mesh, positions[rows], level, display_normals) if compression else mesh
        adjusted[hardware] = mesh[hardware]
        if branched and index:
            gap = surface_gap + .015 + .012 * level
            adjusted = contact.limit_lift(adjusted, flexible, gap)
        if compression or hoop_guide is not None:
            reference = positions[rows] if hoop_guide is not None else mesh
            display_normals = stretch.transport_normals(reference, adjusted, display_normals)
        mesh = adjusted
        if not np.isfinite(mesh).all() or not np.isfinite(display_normals).all():
            raise ValueError("沿肢体整体滑移生成了无效形变")
        mesh, display_normals = stretch.apply(mesh, display_normals)
        if index:
            mesh, display_normals = contact.apply(mesh, display_normals, stretch, rigid_groups, surface_gap)
            if compression:
                held = compression.hold_cuff(mesh, adjusted)
                display_normals = stretch.transport_normals(mesh, held, display_normals)
                mesh = held
        binding_points = mesh.copy()
        for part in binding_islands:
            binding_points[part] = mesh[part].mean(axis=0)
        neighbors = [tree.find_n(point, neighbor_count) for point in binding_points]
        donors = np.asarray([[row for _, row, _ in group] for group in neighbors])
        separation = np.asarray([[distance for _, _, distance in group] for group in neighbors])
        influence = 1 / np.maximum(separation, .002) ** 2
        donor_weights = weights[donors] * influence[:, :, None]
        donor_bones = np.where(donor_weights > 0, bones[donors], 0)
        merged = np.zeros((len(rows), palette_size), np.float32)
        np.add.at(merged, (row_indices[:, None, None], donor_bones), donor_weights)
        if branched:
            # Normalize each donor mix before spreading it to its neighbours.
            merged /= np.maximum(merged.sum(axis=1, keepdims=True), 1e-8)
            _smooth_branch_skin(merged, stretch, flexible)
        picks = np.argsort(-merged, axis=1)[:, :4]
        values = np.take_along_axis(merged, picks, axis=1)
        total = values.sum(axis=1, keepdims=True)
        if np.any(total <= 0):
            raise ValueError("沿肢体整体滑移无法从碰撞体继承蒙皮")
        track[index, :, 0, :3] = mesh
        track[index, :, 1, :3] = display_normals
        track[index, :, 2, :picks.shape[1]] = picks.astype("<u4").view("<f4")
        track[index, :, 3, :picks.shape[1]] = values / total
    return (rows + base).astype("<u4"), track

"""Geometric evidence for ZZMI bone chains, in the mesh's bind space."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np


@dataclass
class BoneSupport:
    centers: np.ndarray
    axes: np.ndarray
    radii: np.ndarray
    confidence: np.ndarray
    matrices: np.ndarray
    height: float

    @classmethod
    def from_parts(cls, parts, slots, centers, height):
        # Weighted PCA gives an oriented box. The longest axis is unsigned:
        # skinning matrices transform bind-space points, they are not bone frames.
        ids, points, weights = [], [], []
        palette = {}
        for part in parts:
            rows, cols = np.nonzero(part.weights > 0)
            ids.append(np.searchsorted(slots, part.indices[rows, cols]))
            points.append(part.positions[rows])
            weights.append(part.weights[rows, cols].astype(float))
            palette.update(part.palette)
        ids = np.concatenate(ids)
        weights = np.concatenate(weights)
        delta = np.concatenate(points) - centers[ids]
        mass = np.bincount(ids, weights)
        covariance = np.zeros((len(slots), 3, 3))
        for i in range(3):
            for j in range(i + 1):
                values = np.bincount(ids, weights * delta[:, i] * delta[:, j])
                covariance[:, i, j] = covariance[:, j, i] = values / mass
        variance, vectors = np.linalg.eigh(covariance)
        axes = vectors[:, :, ::-1].transpose(0, 2, 1)
        sigma = np.sqrt(np.maximum(variance[:, ::-1], 0.))
        # Limit outliers from tiny weights on distant surfaces.
        radii = np.zeros_like(sigma)
        projected = np.einsum("nij,nj->ni", axes[ids], delta)
        np.maximum.at(radii, ids, np.abs(projected))
        radii = np.minimum(radii, 2.5 * sigma)
        # Round or point-like regions have no reliable preferred direction.
        aspect = sigma[:, 0] / np.maximum(sigma[:, 1], .003 * height)
        confidence = np.clip((aspect - 1.25) / .75, 0., 1.)
        matrices = np.array([palette[s] for s in slots], dtype=float)
        return cls(centers, axes, radii, confidence, matrices, height)

    def _along_box(self, a, b, delta, distance):
        # Extend the box lengthwise, allowing a little room for curved strands.
        # Test its two transverse coordinates before rewarding agreement in angle.
        local = np.abs(np.einsum("nij,nj->ni", self.axes[a], delta))
        margin = .006 * self.height
        lateral = self.radii[a, 1:] + .5 * self.radii[b, 1:2] + margin
        inside = (local[:, 1:] <= lateral).all(axis=1)
        within = local[:, 0] <= self.radii[a, 0] + self.radii[b, 0] + 2 * margin
        alignment = local[:, 0] / np.maximum(distance, margin)
        return inside & within, self.confidence[a] * alignment**2

    def _box_scores(self, a, b):
        delta = self.centers[b] - self.centers[a]
        distance = np.linalg.norm(delta, axis=1)
        inside_a, along_a = self._along_box(a, b, delta, distance)
        inside_b, along_b = self._along_box(b, a, delta, distance)
        along = np.maximum(inside_a * along_a, inside_b * along_b)
        transverse = np.maximum(0., np.maximum(self.confidence[a], self.confidence[b]) - along)
        # A skirt can share more vertices across panels than down a panel.
        # Penalize a cross link only if BOTH boxes point elsewhere.
        cross = np.maximum(0., np.minimum(self.confidence[a], self.confidence[b]) - np.maximum(along_a, along_b))
        direct = 1. + .15 * transverse + 2. * cross**2 - .25 * along

        # A gap needs stronger evidence than a shared weight. Both regions
        # must line up end-to-end, with comparable cross sections.
        width = np.maximum(self.radii[:, 1], .008 * self.height)
        length = self.radii[:, 0]
        continuation = (
            inside_a & inside_b & (np.minimum(along_a, along_b) > .6)
            & (np.minimum(width[a], width[b]) >= .35 * np.maximum(width[a], width[b]))
            & (np.minimum(length[a], length[b]) >= .3 * np.maximum(length[a], length[b]))
            & (distance >= .5 * np.maximum(length[a], length[b]))
        )
        return direct, transverse, continuation

    def edge_factors(self, edges, shared):
        """Return relative costs, never a hard rejection of a bend or fork."""
        a, b = np.array(edges, dtype=int).reshape(-1, 2).T
        costs, _, _ = self._box_scores(a, b)
        if shared:
            weighted = np.array([key in shared for key in edges])
            transitions = np.array([shared[key] for key in edges if key in shared])
            costs[weighted] *= self.joint_factors(
                a[weighted], b[weighted], transitions[:, :3] / transitions[:, 3:],
            )
        return costs

    def attachment_scores(self, anchors, indices, sides, support, slot_ibs):
        """Return fallback costs and whether the winning segment can continue a strand."""
        delta = self.centers[indices, None] - self.centers[anchors]
        gap = np.linalg.norm(delta, axis=2) / self.height
        score = (gap + .05) / support[anchors]
        score[sides[indices, None] * sides[anchors] < 0] = np.inf
        rows, cols = np.nonzero((gap < .18) & np.isfinite(score))
        a, b = anchors[cols], indices[rows]
        _, transverse, aligned = self._box_scores(a, b)
        # Compare matrices only within a common DrawIB. Disjoint palettes can
        # use different object spaces despite coincident bind-space positions.
        same = np.fromiter((not slot_ibs[i].isdisjoint(slot_ibs[j]) for i, j in zip(a, b)), bool)
        points = .5 * (self.centers[a[same]] + self.centers[b[same]])
        pose = self.joint_factors(a[same], b[same], points)
        aligned[same] &= pose < 1.35
        score[rows, cols] *= np.where(aligned, .35, 1. + .8 * transverse)
        score[rows[same], cols[same]] *= pose
        bridge = np.zeros_like(score, dtype=bool)
        bridge[rows, cols] = aligned
        best = score.argmin(axis=1)
        row = np.arange(len(indices))
        return score[row, best], anchors[best], bridge[row, best]

    def joint_factors(self, a, b, points):
        """Compare the two predicted positions of a candidate joint in one palette."""
        diff = self.matrices[a] - self.matrices[b]
        linear = diff[:, :, :3]
        rotation = np.linalg.norm(linear, axis=(1, 2))
        drift = np.linalg.norm(np.einsum("nij,nj->ni", linear, points) + diff[:, :, 3], axis=1)
        # Near-identical transforms provide no orientation or pivot evidence.
        error = drift / (self.height * (.004 + .015 * rotation))
        return np.where(rotation > .04, 1. + .35 * np.clip(error - .5, -.5, 2.), 1.)

    def refine_chains(self, parents, adjacency, fixed, masses):
        """Prefer a local continuation to a shortcut through an adjacent strand."""
        # The shortest path from the torso can skip a joint or enter a parallel
        # panel sideways. Compare two consecutive segments at the junction.
        # Only consider actual neighbours, never replace a component's root.
        candidates = [
            (parents[a], a, b) for a, edges in adjacency.items() if parents[a] in edges
            for b in edges if b not in fixed and parents[b] in adjacency[b] and b != parents[a]
            # Don't insert a tiny decoration between full limb segments.
            and masses[a] >= .12 * masses[b]
        ]
        if not candidates:
            return False
        prev, a, b = np.array(candidates).T
        incoming = self.centers[a] - self.centers[prev]
        outgoing = self.centers[b] - self.centers[a]
        length = np.linalg.norm(incoming, axis=1)
        step = np.linalg.norm(outgoing, axis=1)
        dot = np.einsum("ij,ij->i", incoming, outgoing)
        cosine = dot / np.maximum(length * step, 1e-12)
        inside, _ = self._along_box(a, b, outgoing, step)
        other, _ = self._along_box(b, a, outgoing, step)
        valid = (
            (inside | other) & (cosine > .8)
            & (np.minimum(length, step) > .012 * self.height)
            & (np.minimum(length, step) > .4 * np.maximum(length, step))
        )
        # Preserve turns when no comparable forward edge exists. A fork may
        # retain multiple outgoing edges from the same parent.
        choices = defaultdict(list)
        for k in np.flatnonzero(valid):
            _, parent, child = candidates[k]
            choices[child].append((adjacency[parent][child] * (1.5 - cosine[k]), parent))
        changed = False
        for child in sorted(choices):
            cost, parent = min(choices[child])
            current = parents[child]
            if current == parent or cost >= .9 * adjacency[current][child]:
                continue
            ancestor = parent
            while ancestor is not None and ancestor != child:
                ancestor = parents[ancestor]
            if ancestor is None:
                parents[child] = parent
                changed = True
        return changed


def seam_contacts(parts, slots, height):
    """Find split mesh boundaries by coincident vertices within a skeleton group."""
    groups = defaultdict(list)
    for part in parts:
        if part.skeleton_group is not None:
            groups[part.skeleton_group].append(part)
    for group in groups.values():
        if len(group) < 2:
            continue
        points, dominant = [], []
        for part in group:
            rows = np.flatnonzero(part.weights.max(axis=1) > 0)
            points.append(part.positions[rows])
            dominant.append(part.indices[rows, part.weights[rows].argmax(axis=1)])
        points = np.concatenate(points)
        if not len(points):
            continue
        ids = np.searchsorted(slots, np.concatenate(dominant))
        cells = np.rint((points - points.min(axis=0)) / (height * .00002)).astype(np.int64)
        order = np.lexsort((ids, *cells.T))
        a, b = order[:-1], order[1:]
        same = (cells[a] == cells[b]).all(axis=1) & (ids[a] != ids[b])
        if not same.any():
            continue
        pairs = np.column_stack((ids[a[same]], ids[b[same]]))
        keys, counts = np.unique(pairs, axis=0, return_counts=True)
        for (i, j), count in zip(keys, counts):
            if count >= 3:
                yield (int(i), int(j)), int(count)

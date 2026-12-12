"""Reconstruct a ZZMI bind-pose armature from workspace buffers."""

from collections import defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import pairwise
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree

from ..utils.format_utils import Fatal, FormatUtils
from .mesh_create_helper import MeshCreateHelper
from .ssmt_import_helper import SSMTImportHelper
from .submesh_json import SubmeshJson
from .workspace_helper import WorkSpaceHelper
from .zzmi_armature_support import BoneSupport, seam_contacts
from .zzmi_skeleton import ZZMIBoneMapBuilder, ZZMISkeletonMergeHelper

WORKSPACE_IMPORT_RIG_MARKER = "SSMT:WorkspaceImportRig"
WORKSPACE_IMPORT_RIG_MIRROR_X = "SSMT:WorkspaceImportRigMirrorX"
WORKSPACE_IMPORT_RIG_ROOT = "SSMT:WorkspaceImportRigRoot"
WORKSPACE_IMPORT_BONE_PARENT = "SSMT:WorkspaceImportBoneParent"


@dataclass
class WorkspacePart:
    identity: str
    draw_ib: str
    positions: np.ndarray
    triangles: np.ndarray
    indices: np.ndarray
    weights: np.ndarray
    palette: dict[int, np.ndarray]
    native_last_slot: int
    skeleton_group: int | None = None


def _load_part(identity: str, source: SubmeshJson) -> WorkspacePart:
    if not source.MergedSkeletonMetadataValid or not source.VGCount:
        raise Fatal(f"{identity}：缺少有效的 VGMap，请先生成工作区合并骨骼数据")

    vg_map = MeshCreateHelper._normalize_and_validate_vg_map(source.VGMap, source.VGCount)
    matrix_path = Path(ZZMISkeletonMergeHelper._runtime_cache_path(source.JsonDict, source.JsonFilePath, identity))
    if not matrix_path.is_file():
        raise Fatal(f"{identity}：缺少骨骼矩阵文件 {matrix_path.name}")
    matrices = ZZMIBoneMapBuilder.load_palette(str(matrix_path)).reshape(-1, 3, 4)
    if len(matrices) < source.VGCount or not np.isfinite(matrices[:source.VGCount]).all():
        raise Fatal(f"{identity}：骨骼矩阵条目与 VGMap 不一致")

    position = None
    indices_by_channel = {}
    weights_by_channel = {}
    for buffer in source.CategoryBufferList:
        semantics = {element.SemanticName for element in buffer.D3D11ElementList}
        if not semantics.intersection({"POSITION", "BLENDINDICES", "BLENDWEIGHTS", "BLENDWEIGHT"}):
            continue
        elements, vertex_data, _ = SSMTImportHelper.parse_normal_category_buffer(
            buffer, source.VertexOffset, source.VertexCount,
        )
        for element in elements:
            name = element.SemanticName
            decoded = FormatUtils.apply_format_conversion(vertex_data[element.ElementName], element.Format)
            rows = decoded.reshape(len(decoded), -1)
            if name == "POSITION":
                position = rows[:, :3]
            elif name == "BLENDINDICES":
                indices_by_channel[element.SemanticIndex] = rows
            elif name in {"BLENDWEIGHT", "BLENDWEIGHTS"}:
                weights_by_channel[element.SemanticIndex] = rows
    # Match mesh import for rigid inputs that store only BLENDINDICES.
    if not weights_by_channel:
        for channel, rows in indices_by_channel.items():
            weights_by_channel[channel] = np.zeros(rows.shape, dtype=np.float32)
            weights_by_channel[channel][:, 0] = 1
    if (
        position is None or position.shape[1] != 3 or not indices_by_channel
        or indices_by_channel.keys() != weights_by_channel.keys()
    ):
        raise Fatal(f"{identity}：缺少匹配的位置、骨骼索引或权重缓冲")
    vertex_count = len(position)
    faces, count, _ = SSMTImportHelper.parse_index_buffer(source)
    if count % 3 or faces.min() < 0 or faces.max() >= vertex_count:
        raise Fatal(f"{identity}：IB 引用了无效的绑定姿态顶点")
    used, corners = np.unique(faces, return_inverse=True)
    corners = corners.reshape(-1, 3)
    position = position[used]
    if not np.isfinite(position).all():
        raise Fatal(f"{identity}：位置缓冲含有无效坐标")

    indices = []
    weights = []
    local_slots = np.array([vg_map[i] for i in range(source.VGCount)])
    palette = defaultdict(list)
    for slot, matrix in zip(local_slots, matrices[:source.VGCount]):
        palette[int(slot)].append(matrix)
    for channel in sorted(indices_by_channel):
        ids = indices_by_channel[channel]
        values = weights_by_channel[channel]
        if ids.shape != values.shape or len(ids) != vertex_count:
            raise Fatal(f"{identity}：骨骼索引和权重的缓冲布局不一致")
        ids = ids[used]
        values = values[used]
        if not np.isfinite(values).all() or np.any(values < 0):
            raise Fatal(f"{identity}：权重缓冲含有无效数值")
        active = values > 0
        if np.any((ids[active] < 0) | (ids[active] >= len(local_slots))):
            raise Fatal(f"{identity}：权重引用了 VGMap 外的局部骨骼")
        indices.append(local_slots[np.where(active, ids, 0).astype(np.intp)])
        weights.append(values)
    return WorkspacePart(
        identity, WorkSpaceHelper.parse_lod_unique_str(identity)[1].split("-", 1)[0], position, corners,
        np.concatenate(indices, axis=1), np.concatenate(weights, axis=1),
        {slot: np.asarray(samples).mean(axis=0) for slot, samples in palette.items()},
        source.VGOffset + source.VGCount - 1,
        source.JsonDict.get("SkeletonGroup"),
    )


def _add_evidence(parts):
    # Filter on the union of positive influences in this LOD. Slot numbers
    # remain workspace-global, including holes reserved by other components.
    slots = sorted({int(s) for part in parts for s in np.unique(part.indices[part.weights > 0])})
    if not slots:
        raise Fatal("所选 LOD 的 IB 没有正权重顶点")
    masses = np.zeros(len(slots))
    centroids = np.zeros((len(slots), 3))
    memberships = defaultdict(set)
    shared = {}
    connections = defaultdict(float)
    for part in parts:
        for slot in part.palette:
            memberships[slot].add(part.draw_ib)
        indices = np.searchsorted(slots, np.where(part.weights > 0, part.indices, slots[0]))
        for column, weights in zip(indices.T, part.weights.T):
            np.add.at(masses, column, weights)
            np.add.at(centroids, column, part.positions * weights[:, None])
        for first in range(indices.shape[1]):
            for second in range(first):
                a, b = indices[:, first], indices[:, second]
                weights = np.minimum(part.weights[:, first], part.weights[:, second])
                valid = (a != b) & (weights > 0)
                if not valid.any():
                    continue
                keys = np.sort(np.column_stack((a[valid], b[valid])), axis=1)
                keys, inverse = np.unique(keys, axis=0, return_inverse=True)
                totals = np.bincount(inverse, weights[valid])
                positions = np.zeros((len(keys), 3))
                np.add.at(positions, inverse, part.positions[valid] * weights[valid, None])
                for (a, b), total, point in zip(keys, totals, positions):
                    key = (int(a), int(b))
                    tally = shared.setdefault(key, np.zeros(4))
                    tally[:3] += point
                    tally[3] += total
        dominant = indices[np.arange(len(indices)), part.weights.argmax(axis=1)]
        valid = part.weights.max(axis=1) > 0
        for first, second in ((0, 1), (1, 2), (2, 0)):
            a, b = part.triangles[:, first], part.triangles[:, second]
            different = valid[a] & valid[b] & (dominant[a] != dominant[b])
            edges = np.sort(np.column_stack((dominant[a[different]], dominant[b[different]])), axis=1)
            edges, count = np.unique(edges, axis=0, return_counts=True)
            for (a, b), contribution in zip(edges, count):
                connections[int(a), int(b)] += contribution * .025

    centroids /= masses[:, None]
    for key, evidence in shared.items():
        connections[key] += evidence[3]
    return slots, masses, centroids, memberships, shared, connections


def _find_mirrors(centers, masses, memberships, slots, middle, height):
    sides = np.sign(centers[:, 0] - middle)
    candidates = {side: KDTree(len(centers)) for side in (-1, 1)}
    for index, point in enumerate(centers):
        side = sides[index]
        if abs(point[0] - middle) > height * .009 and masses[index] > 0:
            candidates[side].insert(point, index)
    for tree in candidates.values():
        tree.balance()

    matches = {}
    for index, point in enumerate(centers):
        side = sides[index]
        if abs(point[0] - middle) <= height * .009 or masses[index] == 0:
            continue
        reflected = (2 * middle - point[0], point[1], point[2])
        options = []
        for _, other, dist in candidates[-side].find_range(reflected, height * .011):
            if not memberships[slots[index]].intersection(memberships[slots[other]]):
                continue
            mass_ratio = min(masses[index], masses[other]) / max(masses[index], masses[other])
            if mass_ratio >= .72:
                options.append((dist / height + .012 * (1 - mass_ratio), other))
        if options:
            matches[index] = min(options)[1]
    return {a: b for a, b in matches.items() if matches.get(b) == a}


def _symmetry_plane(positions, centers, masses, memberships, slots, height):
    low, high = np.min(positions[:, 0]), np.max(positions[:, 0])
    box_center = (low + high) * .5
    median = float(np.median(positions[:, 0]))
    tree = KDTree(len(centers))
    for index, (_, y, z) in enumerate(centers):
        tree.insert((0., y, z), index)
    tree.balance()
    steps = .004 * height
    votes = defaultdict(list)
    for i, (x, y, z) in enumerate(centers):
        if masses[i] == 0:
            continue
        for _, j, _ in tree.find_range((0., y, z), .012 * height):
            if (
                j <= i or abs(x - centers[j, 0]) < .045 * height
                or min(masses[i], masses[j]) < .65 * max(masses[i], masses[j])
                or not memberships[slots[i]].intersection(memberships[slots[j]])
            ):
                continue
            midpoint = (x + centers[j, 0]) * .5
            if low + .23 * (high - low) < midpoint < high - .23 * (high - low):
                votes[round((midpoint - median) / steps)].append(midpoint)
    leading = sorted(votes.values(), key=lambda points: (-len(points), abs(np.median(points) - median)))[:4]
    planes = [box_center, median, *(float(np.median(points)) for points in leading)]
    evaluations = [(_find_mirrors(centers, masses, memberships, slots, x, height), x) for x in planes]
    mirrors, plane = max(evaluations, key=lambda evaluation: len(evaluation[0]))
    if len(mirrors) < 4:
        return box_center, _find_mirrors(centers, masses, memberships, slots, box_center, height)
    return plane, mirrors


def _find_spine(positions, centers, masses, body_slots, mirrors, connections, middle, height):
    """Trace the weighted midline from the pelvis, leaving clothing on its own branches."""
    depth = np.median(positions[:, 1])
    origin = np.array([middle, depth, positions[:, 2].min()])
    local = (centers - origin) / height
    # The upper torso can continue into another IB. Only the root needs to
    # be in the main IB, since every subsequent step must have a real edge.
    candidates = [
        i for i in np.flatnonzero(masses > 0) if i not in mirrors and abs(local[i, 0]) < .025
        and abs(local[i, 1]) < .085 and .46 < local[i, 2] < 1.10
    ]
    # The body IB usually ends at the neck. Prefer a well-connected pelvis
    # near 60% of that span over an isolated centerline accessory.
    support = np.zeros(len(centers))
    for (a, b), weight in connections.items():
        support[a] += weight
        support[b] += weight

    def root_cost(i):
        x, y, z = local[i]
        return (x / .025)**2 + (y / .065)**2 + ((z - .58) / .08)**2 - .35 * np.log1p(support[i])

    roots = [i for i in candidates if i in body_slots]
    root = min(roots, key=root_cost) if roots else max(body_slots, key=lambda i: (support[i], masses[i]))
    mate = mirrors.pop(root, None)
    if mate is not None:
        del mirrors[mate]
    spine = [root]
    while roots and local[spine[-1], 2] < .93:
        parent = spine[-1]
        options = []
        for child in candidates:
            dx, dy, dz = local[child] - local[parent]
            if not .012 < dz < .22 or abs(dy) > .065:
                continue
            key = tuple(sorted((parent, child)))
            overlap = connections.get(key, 0.)
            if overlap > .005 * max(masses[parent], masses[child]):
                score = overlap / (1 + (dy / .04)**2 + (dx / .02)**2)
                options.append((score, child))
        if not options:
            break
        spine.append(max(options)[1])
    return spine


def _find_limb_chains(positions, centers, masses, spine, mirrors, shared, middle, height):
    """Identify mirrored limb landmarks on upright humanoid bind poses."""
    low, high = positions.min(axis=0), positions.max(axis=0)
    width = min(middle - low[0], high[0] - middle)
    if len(spine) < 4 or not .17 < width / height < .65:
        return [], []
    side = np.array([i for i in sorted(mirrors) if centers[i, 0] > middle])
    if len(side) < 10:
        return [], []
    lateral = (centers[side, 0] - middle) / width
    vertical = (centers[side, 2] - low[2]) / height
    depth = centers[side, 1]
    importance = .035 * np.log1p(masses[side] / max(np.median(masses[side]), 1))

    # Estimate both sets of landmarks independently. A workspace may contain
    # only the upper body, or have toes weighted to the foot alone.
    arm, leg = [], []
    reach = np.abs(positions[:, 0] - middle)
    end = positions[(reach > .89 * width) & (reach < 1.05 * width) & (positions[:, 2] > low[2] + .43 * height)]
    if len(end) > 8:
        tip_depth, tip_height = np.median(end[:, 1:], axis=0)
        shoulder_height = centers[spine[-2], 2] - .03 * height
        for fraction in (.16, .26, .45, .745, .815):
            expected_height = shoulder_height + (tip_height - shoulder_height) * max(0., (fraction - .17) / .78)
            dz = (centers[side, 2] - expected_height) / height
            dx = lateral - fraction
            dy = (depth - tip_depth) / height
            valid = (np.abs(dx) < .11) & (np.abs(dz) < .115) & (np.abs(dy) < .115)
            if arm:
                valid &= centers[side, 0] > centers[arm[-1], 0] + .025 * width
            if not valid.any():
                arm = []
                break
            score = (dx / .09) ** 2 + (dz / .10) ** 2 + (dy / .075) ** 2 - importance
            arm.append(int(side[np.argmin(np.where(valid, score, np.inf))]))
        if arm:
            arm.insert(0, spine[-3])

    feet = positions[
        (positions[:, 2] < low[2] + .10 * height)
        & (positions[:, 0] > middle + .02 * width) & (positions[:, 0] < middle + .62 * width)
    ]
    if len(feet) > 8:
        leg_x = float(np.median(feet[:, 0]))
        foot_depth = float(np.median(feet[:, 1]))
        toe_depth = float(np.quantile(feet[:, 1], .12))
        for fraction in (.55, .43, .23, .038, .015):
            toe = fraction < .02
            width_target = middle + .65 * (leg_x - middle) if not leg else leg_x
            dx = (centers[side, 0] - width_target) / height
            dy = (depth - (toe_depth if toe else foot_depth)) / height
            dz = vertical - fraction
            tolerance = .053 if fraction < .10 else .103
            valid = (np.abs(dx) < .10) & (np.abs(dy) < .11) & (np.abs(dz) < tolerance)
            if leg:
                valid &= (side != leg[-1]) & (centers[side, 2] < centers[leg[-1], 2])
            if toe:
                valid &= depth < centers[leg[-1], 1] - .012 * height
            if not valid.any():
                if not toe:
                    leg = []
                break
            score = (dx / .065) ** 2 + (dy / (.024 if toe else .075)) ** 2 + (dz / tolerance) ** 2 - importance
            if not leg:
                support = np.array([
                    shared.get(tuple(sorted((spine[0], i))), np.zeros(4))[3] for i in side
                ])
                score -= .55 * np.log1p(12 * support / np.maximum(masses[side], 1))
            leg.append(int(side[np.argmin(np.where(valid, score, np.inf))]))
        if leg:
            leg.insert(0, spine[0])
    if set(leg[1:]).intersection(arm[1:]):
        arm = []
    return arm, leg


def _supported_limb(chain, mirrors, masses, shared):
    """Do not lock a geometric landmark into the hierarchy without bilateral support."""
    for a, b in pairwise(chain):
        for parent, child in ((a, b), (mirrors.get(a, a), mirrors[b])):
            edge = shared.get(tuple(sorted((parent, child))))
            if edge is None or edge[3] < .01 * min(masses[parent], masses[child]):
                return []
    return chain


def _layout_hierarchy(evidence, masses, spine, mirrors, connections, shared, slot_ibs, middle, limbs=()):
    """Trace supported paths first. Attach each disconnected region only once."""
    centers, height = evidence.centers, evidence.height
    parents = {spine[0]: None}
    for chain in (spine, *limbs):
        for parent, child in pairwise(chain):
            parents[child] = parent
            if child in mirrors:
                parents[mirrors[child]] = mirrors.get(parent, parent)

    # Only weight transitions and mesh edges belong in this graph. Nearest
    # neighbours can jump across fingers, folded ribbons or clothing.
    lateral = (centers[:, 0] - middle) / height
    sides = np.where(np.abs(lateral) > .018, np.sign(lateral), 0)
    sides[spine] = 0
    adjacency = defaultdict(dict)
    edges = list(connections)
    for (a, b), factor in zip(edges, evidence.edge_factors(edges, shared)):
        overlap = connections[a, b]
        if sides[a] * sides[b] < 0 or mirrors.get(a) == b:
            continue
        distance = np.linalg.norm(centers[a] - centers[b]) / height
        # Balance absolute overlap with the fraction of each bone's support.
        strength = overlap / max(masses[a] * masses[b], 1.)**.25
        adjacency[a][b] = adjacency[b][a] = factor * (1 + distance / .18) / np.sqrt(strength)

    def grow(seeds):
        pending = [(0., root) for root in sorted(seeds)]
        distances = dict.fromkeys(seeds, 0.)
        while pending:
            distance, parent = heappop(pending)
            if distance != distances[parent]:
                continue
            for child, cost in adjacency[parent].items():
                # Average only corresponding edges that actually exist.
                # Folding mirrors into one node can invent a parent on the
                # other side when there is only one sleeve or helper.
                if child in mirrors and (parent in mirrors or parent in spine):
                    mate = mirrors.get(parent, parent)
                    opposite = adjacency[mate].get(mirrors[child])
                    if opposite is not None:
                        cost = .5 * (cost + opposite)
                candidate = distance + cost
                if candidate < distances.get(child, np.inf):
                    distances[child] = candidate
                    parents[child] = parent
                    heappush(pending, (candidate, child))
        return list(distances)

    landmarks = list(parents)
    anchors = grow(landmarks)
    # Spatial fallback is restricted to separate regions. Prefer a substantial
    # anchor on the same side, e.g. the head rather than a nearby hair tip.
    scale = max(1., np.median(masses[masses > 0]))
    support = 1 + .35 * np.log1p(masses / scale)
    support[landmarks] += .6
    gaps = np.full(len(centers), np.inf)
    nearest = np.zeros(len(centers), dtype=int)
    aligned = np.zeros(len(centers), dtype=bool)
    bridges = {}
    remaining = np.ones(len(centers), dtype=bool)
    while anchors:
        remaining[anchors] = False
        indices = np.flatnonzero(remaining)
        if not len(indices):
            break
        for start in range(0, len(anchors), 64):
            values, best, continuation = evidence.attachment_scores(
                np.array(anchors[start:start + 64]), indices, sides, support, slot_ibs,
            )
            better = values < gaps[indices]
            nearest[indices[better]] = best[better]
            aligned[indices[better]] = continuation[better]
            gaps[indices[better]] = values[better]
        root = int(indices[np.argmin(gaps[indices] / support[indices])])
        parent = int(nearest[root])
        # A remote prop has no credible local joint. Keep it out of the
        # character's deforming branches while preserving a single rig root.
        if np.linalg.norm(centers[parent] - centers[root]) > .25 * height:
            parent = spine[0]
        elif aligned[root]:
            bridges[root] = parent
        parents[root] = parent
        anchors = grow([root])
    # A corrected middle segment can expose the next link at the hem.
    for _ in range(2):
        if not evidence.refine_chains(parents, adjacency, set(landmarks), masses):
            break
    return parents, bridges


def _estimated_joint(prior, parent_slot, slot, part_lookup, height):
    # A joint shared by two transforms maps to approximately the same point.
    # Retain the weight prior along rotation axes and when a capture is static.
    sources = [part.palette for part in part_lookup[slot] if parent_slot in part.palette]
    if not sources:
        return prior
    differences = np.unique([p[parent_slot] - p[slot] for p in sources], axis=0)
    linear = differences[:, :, :3].reshape(-1, 3)
    translation = -differences[:, :, 3].ravel()
    singular = np.linalg.svd(linear, compute_uv=False)
    if singular[1] < .035:
        return prior
    damping = max(.03, .12 * singular[0])
    candidate = np.linalg.lstsq(
        np.vstack((linear, damping * np.eye(3))),
        np.r_[translation, damping * prior], rcond=None,
    )[0]
    if np.linalg.norm(candidate - prior) <= height * .038:
        return candidate
    return prior


def _split_elbow_landmark(arm, leg, mirrors, centers, masses, shared, parts, slots, height):
    """Keep an upper-arm segment when the adjacent weights identify a distinct forearm."""
    if not arm:
        return arm
    shoulder, landmark, wrist = arm[2:5]
    by_side = (
        (shoulder, landmark, wrist),
        (mirrors[shoulder], mirrors[landmark], mirrors[wrist]),
    )
    downstream = np.zeros((2, len(slots)))
    for side, (start, middle, end) in enumerate(by_side):
        axis = centers[end] - centers[start]
        length_sq = float(axis @ axis)
        if length_sq < (.10 * height) ** 2:
            return arm
        if (centers[middle] - centers[start]) @ axis / length_sq >= .50:
            return arm
        for part in parts:
            offsets = part.positions - centers[start]
            t = offsets @ axis / length_sq
            radial = np.linalg.norm(offsets - t[:, None] * axis, axis=1)
            mask = (t > .51) & (t < .85) & (radial < .04 * height)
            indices = np.searchsorted(slots, np.where(part.weights[mask] > 0, part.indices[mask], slots[0]))
            downstream[side] += np.bincount(
                indices.ravel(), part.weights[mask].ravel(), minlength=len(slots),
            )

    reserved = set(arm) | set(leg)
    candidates = []
    for candidate, mate in mirrors.items():
        if candidate in reserved or mate in reserved:
            continue
        scores = []
        for side, (near, far) in enumerate(((landmark, candidate), (mirrors[landmark], mate))):
            overlap = shared.get(tuple(sorted((near, far))))
            minimum_mass = min(masses[near], masses[far])
            if minimum_mass <= 0 or overlap is None or overlap[3] < .08 * minimum_mass:
                break
            coverage = downstream[side, far] / masses[far]
            if coverage < .65 or downstream[side, near] > .25 * masses[near]:
                break
            scores.append(coverage * overlap[3] / np.sqrt(masses[near] * masses[far]))
        if len(scores) == 2:
            candidates.append((min(scores), candidate))
    if not candidates:
        return arm
    _, forearm = max(candidates)
    return [*arm[:4], forearm, *arm[4:]]


def _upper_arm_helpers(parts, slots, heads, parents, arm, mirrors, height):
    """Find downstream helpers whose original weight is on the upper arm."""
    if not arm:
        return {}
    shoulder = arm[2]
    elbow, wrist, palm = arm[-3:]
    by_side = ((shoulder, elbow, wrist, palm), tuple(mirrors[i] for i in (shoulder, elbow, wrist, palm)))
    main = set(arm) | {mirrors[i] for i in arm[1:]}
    total = np.zeros(len(slots))
    proximal = np.zeros((2, len(slots)))
    for part in parts:
        indices = np.searchsorted(slots, np.where(part.weights > 0, part.indices, slots[0]))
        weights = part.weights
        total += np.bincount(indices.ravel(), weights.ravel(), minlength=len(slots))
        for side, (upper, lower, _, _) in enumerate(by_side):
            axis = heads[lower] - heads[upper]
            length_sq = float(axis @ axis)
            if length_sq < (height * .035) ** 2:
                continue
            offsets = part.positions - heads[upper]
            t = offsets @ axis / length_sq
            radial = np.linalg.norm(offsets - t[:, None] * axis, axis=1)
            mask = (t > .08) & (t < .96) & (radial < .025 * height)
            proximal[side] += np.bincount(
                indices[mask].ravel(), weights[mask].ravel(), minlength=len(slots),
            )

    proposals = {}
    for side, (upper, lower, wrist, palm) in enumerate(by_side):
        for index in np.flatnonzero((proximal[side] >= .72 * total) & (total > 0)):
            if index in main:
                continue
            ancestor = parents[index]
            while ancestor is not None and ancestor not in main:
                ancestor = parents[ancestor]
            if ancestor in (lower, wrist, palm):
                proposals[int(index)] = upper
    return {
        index: parent for index, parent in proposals.items()
        if index not in mirrors or proposals.get(mirrors[index]) == mirrors[parent]
    }


def reconstruct_bones(parts: list[WorkspacePart]):
    slots, masses, centers, memberships, shared, connections = _add_evidence(parts)
    by_ib = defaultdict(list)
    part_lookup = defaultdict(list)
    for part in parts:
        by_ib[part.draw_ib].append(part.positions)
        for slot in part.palette:
            part_lookup[slot].append(part)
    geometry = {ib: np.concatenate(rows) for ib, rows in by_ib.items()}
    # A tall rigid prop must not define the character's height or midline.
    active = defaultdict(list)
    for i, slot in enumerate(slots):
        if masses[i] > 0:
            for ib in memberships[slot]:
                active[ib].append(i)
    body = max(sorted(active), key=lambda ib: np.ptp(geometry[ib][:, 2]) * np.sqrt(np.log1p(len(active[ib]))))
    positions = geometry[body]
    body_ibs = {body}
    if np.ptp(positions[:, 0]) < .4 * np.ptp(positions[:, 2]):
        # A lower-body or long hair IB can be taller than the torso. Include
        # the adjoining IBs only if they actually share merged bone slots.
        for ibs in memberships.values():
            if body in ibs:
                body_ibs.update(ibs)
        positions = np.concatenate([geometry[ib] for ib in sorted(body_ibs)])
    height = float(np.ptp(positions[:, 2]))
    if height < 1e-5:
        raise Fatal("工作区网格没有可用于推断骨架的高度")
    middle, mirrors = _symmetry_plane(positions, centers, masses, memberships, slots, height)
    spine = _find_spine(positions, centers, masses, active[body], mirrors, connections, middle, height)
    arm, leg = _find_limb_chains(positions, centers, masses, spine, mirrors, shared, middle, height)
    arm = _split_elbow_landmark(arm, leg, mirrors, centers, masses, shared, parts, slots, height)
    shoulders = _supported_limb(arm[:3], mirrors, masses, shared)
    arm = _supported_limb(arm, mirrors, masses, shared)
    leg = _supported_limb(leg, mirrors, masses, shared)
    limbs = [chain for chain in (arm or shoulders, leg) if chain]
    evidence = BoneSupport.from_parts(parts, slots, centers, height)
    for key, count in seam_contacts(parts, slots, height):
        connections.setdefault(key, .025 * count)
    parents, bridges = _layout_hierarchy(
        evidence, masses, spine, mirrors, connections, shared, [memberships[s] for s in slots], middle, limbs,
    )

    heads = centers.copy()

    def estimate(index, parent):
        key = tuple(sorted((index, parent)))
        if bridges.get(index) == parent:
            # Place a broken strand's joint at the meeting point of the two boxes.
            a, b = evidence.radii[[parent, index], 0]
            prior = centers[parent] + (centers[index] - centers[parent]) * a / (a + b)
            return _estimated_joint(prior, slots[parent], slots[index], part_lookup, height)
        if key not in connections:
            # Do not stretch a detached part's bone back toward a distant parent.
            offset = centers[parent] - centers[index]
            return centers[index] + offset * min(.36, .025 * height / max(np.linalg.norm(offset), 1e-9))
        edge = shared.get(key)
        prior = edge[:3] / edge[3] if edge is not None else .64 * centers[index] + .36 * centers[parent]
        return _estimated_joint(prior, slots[parent], slots[index], part_lookup, height)

    for index, parent in parents.items():
        if parent is not None:
            heads[index] = estimate(index, parent)
    # The weighted surface centroid is usually inside the segment, past the
    # joint. The shared-weight transition gives a better spine head height.
    depth = float(np.median(centers[spine, 1]))
    if leg:
        root = spine[0]
        hips = (leg[1], mirrors[leg[1]])
        boundaries = [shared[tuple(sorted((root, hip)))] for hip in hips if tuple(sorted((root, hip))) in shared]
        if boundaries:
            z = sum(edge[2] for edge in boundaries) / sum(edge[3] for edge in boundaries)
            heads[root, 2] = .65 * heads[root, 2] + .35 * z
    for previous, index in pairwise(spine):
        if heads[index, 2] <= heads[previous, 2] + .01 * height:
            heads[index, 2] = max(centers[index, 2], heads[previous, 2] + .01 * height)
    heads[spine, 0] = middle
    heads[spine, 1] = depth
    if arm:
        shoulder = arm[2]
        elbow, wrist, palm = arm[-3:]
        for side in (lambda i: i, mirrors.__getitem__):
            upper, lower = heads[side(shoulder)], heads[side(palm)]
            # Fix ambiguous single-frame pivots on a straight arm using the
            # span of the supported upper arm and palm.
            elbow_target = upper + .56 * (lower - upper)
            wrist_target = upper + .89 * (lower - upper)
            for idx, target in ((side(elbow), elbow_target), (side(wrist), wrist_target)):
                delta = heads[idx] - target
                limit = .018 * height
                heads[idx] = target + delta * min(1., limit / max(np.linalg.norm(delta), 1e-9))
    if leg:
        for hip in (leg[1], mirrors[leg[1]]):
            heads[hip, 0] = .75 * centers[hip, 0] + .25 * heads[hip, 0]
        if len(leg) == 6:
            for toe in (leg[-1], mirrors[leg[-1]]):
                edge = shared.get(tuple(sorted((toe, parents[toe]))))
                if edge is not None:
                    heads[toe, 2] = edge[2] / edge[3]
    for index, parent in _upper_arm_helpers(parts, slots, heads, parents, arm, mirrors, height).items():
        parents[index] = parent
        heads[index] = estimate(index, parent)
    # Asymmetric clothing can leave only one side with an additional helper.
    # Averaging its endpoints with the other side would move both off-joint.
    paired = {
        left: right for left, right in mirrors.items()
        if parents[right] == mirrors.get(parents[left], parents[left])
    }
    for left, right in paired.items():
        if centers[left, 0] > middle:
            point = (heads[left] + [-heads[right, 0] + 2 * middle, *heads[right, 1:]]) / 2
            heads[left] = point
            heads[right] = (2 * middle - point[0], *point[1:])

    tails = heads.copy()
    children = defaultdict(list)
    for index, parent in parents.items():
        if parent is not None and (bridges.get(index) == parent or tuple(sorted((index, parent))) in connections):
            children[parent].append(index)
    leading = dict(pairwise(spine))
    for chain in limbs:
        for a, b in pairwise(chain[1:]):
            leading[a] = b
            leading[mirrors[a]] = mirrors[b]
    for index in parents:
        if index in leading:
            direction = heads[leading[index]] - heads[index]
        elif children[index] and index not in spine:
            descendants = children[index]
            vectors = heads[descendants] - heads[index]
            target = centers[index] - heads[index]
            lengths = np.linalg.norm(vectors, axis=1) * np.linalg.norm(target)
            alignment = (vectors @ target) / np.maximum(lengths, 1e-9)
            scores = alignment + .25 * np.log1p(masses[descendants])
            direction = vectors[scores.argmax()]
        elif index in spine:
            direction = np.array([0., 0., height * .055])
        else:
            direction = centers[index] - heads[index]
        length = np.linalg.norm(direction)
        if length < height * .002:
            direction = np.array([0., 0., height * .009])
        tails[index] += direction
    for left, right in paired.items():
        if centers[left, 0] > middle:
            point = (tails[left] + [-tails[right, 0] + 2 * middle, *tails[right, 1:]]) / 2
            if np.linalg.norm(point - heads[left]) < height * .002:
                point = heads[left] + [0., 0., height * .009]
            tails[left] = point
            tails[right] = (2 * middle - point[0], *point[1:])
    return slots, heads, tails, parents, mirrors, memberships


def _create_armature(context, collection, parts, workspace: Path, *, mirror_x=False):
    if context.mode != "OBJECT":
        raise Fatal("请切换到物体模式后重建骨架")
    slots, heads, tails, parents, mirrors, memberships = reconstruct_bones(parts)
    if mirror_x:
        heads[:, 0] *= -1
        tails[:, 0] *= -1

    max_slot = max(slots[-1], max(part.native_last_slot for part in parts))
    suffix = f" · 骨架（最大编号 {max_slot}）"
    # Keep the slot visible in Blender's 63-byte name, including a duplicate suffix.
    label_bytes = 59 - len(suffix.encode("utf-8"))
    label = collection.name.encode("utf-8")[:label_bytes].decode("utf-8", errors="ignore")
    name = label + suffix
    armature = bpy.data.armatures.new(name)
    rig = bpy.data.objects.new(name, armature)
    collection.objects.link(rig)
    active = context.view_layer.objects.active
    selected = list(context.selected_objects)
    try:
        for obj in selected:
            obj.select_set(False)
        rig.select_set(True)
        context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode="EDIT")
        for index, slot in enumerate(slots):
            bone = armature.edit_bones.new(str(slot))
            bone.head = tuple(heads[index])
            bone.tail = tuple(tails[index])
            direction = (bone.tail - bone.head).normalized()
            reference = (0., -1., 0.) if abs(direction.y) < .93 else (0., 0., 1.)
            bone.align_roll(Vector(reference))
        for index, parent in parents.items():
            if parent is not None:
                armature.edit_bones[str(slots[index])].parent = armature.edit_bones[str(slots[parent])]
        bpy.ops.object.mode_set(mode="OBJECT")

        armature.display_type = "STICK"
        rig.show_in_front = True
        bone_collections = {}
        if hasattr(armature, "collections"):
            for ib in sorted({part.draw_ib for part in parts}):
                bone_collections[ib] = armature.collections.new(ib)
        for index, slot in enumerate(slots):
            bone = armature.bones[str(slot)]
            parent = parents[index]
            bone[WORKSPACE_IMPORT_BONE_PARENT] = slots[parent] if parent is not None else -1
            bone["DrawIB"] = ", ".join(sorted(memberships[slot]))
            if index in mirrors:
                bone["Mirror slot"] = slots[mirrors[index]]
            for ib in memberships[slot]:
                if ib in bone_collections:
                    bone_collections[ib].assign(bone)
        rig["Workspace"] = str(workspace)
        rig[WORKSPACE_IMPORT_RIG_ROOT] = slots[next(index for index, parent in parents.items() if parent is None)]
        rig["IB count"] = len({part.draw_ib for part in parts})
        rig["Submesh count"] = len(parts)
        context.view_layer.update()
    except Exception:
        if rig.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.data.objects.remove(rig, do_unlink=True)
        bpy.data.armatures.remove(armature)
        context.view_layer.objects.active = active
        for obj in selected:
            obj.select_set(True)
        raise
    return rig


def _bind_meshes(rig, meshes):
    attached = []
    try:
        for obj in meshes:
            world = obj.matrix_world.copy()
            modifier = obj.modifiers.new("原始权重", "ARMATURE")
            attached.append((obj, modifier, obj.parent, obj.matrix_parent_inverse.copy(), world))
            modifier.object = rig
            obj.parent = rig
            obj.matrix_world = world
    except Exception:
        for obj, modifier, parent, inverse, world in reversed(attached):
            obj.modifiers.remove(modifier)
            obj.parent = parent
            obj.matrix_parent_inverse = inverse
            obj.matrix_world = world
        raise


def bind_imported_workspace_rigs(context, workspace: Path, records):
    """Build one rig per imported LOD collection and bind the imported meshes."""
    from .non_mirror_workflow import NonMirrorWorkflowHelper

    groups = defaultdict(list)
    for record in records:
        source = SubmeshJson(record["json_file_path"])
        if source.GPU_PreSkinning and source.VGCount and source.MergedSkeletonMetadataValid:
            groups[record["import_collection"]].append(
                (_load_part(record["import_key"], source), record["imported_obj"])
            )

    rigs = []
    for collection, entries in groups.items():
        parts, meshes = zip(*entries)
        mirror_states = {NonMirrorWorkflowHelper._should_restore_export_object(obj) for obj in meshes}
        if len(mirror_states) != 1:
            raise Fatal(f"{collection.name}：导入网格的非镜像处理结果不一致")
        mirror_x = mirror_states.pop()
        rig = _create_armature(context, collection, parts, workspace, mirror_x=mirror_x)
        try:
            _bind_meshes(rig, meshes)
        except Exception:
            armature = rig.data
            bpy.data.objects.remove(rig, do_unlink=True)
            bpy.data.armatures.remove(armature)
            raise
        rig[WORKSPACE_IMPORT_RIG_MARKER] = True
        rig[WORKSPACE_IMPORT_RIG_MIRROR_X] = mirror_x
        rigs.append(rig)
    return rigs

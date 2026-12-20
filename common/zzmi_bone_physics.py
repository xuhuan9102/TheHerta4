"""Pack capsule bodies and emit their private DX11 resources and controls."""

from collections import Counter
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import math
import struct

import numpy as np


SHADER = "zzmi_bone_physics.hlsl"
PREVIEW_SHADER = "zzmi_bone_physics_preview.hlsl"
PREVIEW_PIXEL_SHADER = "zzmi_bone_physics_preview_pixel.hlsl"
BODIES = "ResourceSSMTBonePhysicsBodies"
FOLLOWERS = "ResourceSSMTBonePhysicsFollowers"
AIR_DRAG = "ResourceSSMTBonePhysicsAirDrag"
JOINT_OPTIONS = "ResourceSSMTBonePhysicsJointOptions"
RESET = "$ssmt_bone_physics_reset"
MAX_BODIES = 128
MAX_COMPOUND_ACTORS = 64  # Leave headroom in the DX11 32 KiB groupshared solver state.
MAX_SOFT_LINKS = 128
MAX_SELF_BODIES = 16
SELF_TAG = 27161.
SELF_END_TAG = 37161.
SOLVER_PARAMS_TAG = 27148
AIR_PARAMS_TAG = 27149
JOINT_PARAMS_TAG = 27150
SPRING_TAG = 27151


def solver_shader_source(source, assets):
    """Keep ordinary exports on the small shader and size the dense solver from its packed inputs."""
    bodies, _, _, _, *joint_options = (payload for _, payload in assets)
    actors = len(bodies) // 80
    links = int(struct.unpack_from("<f", joint_options[0], 4)[0]) if joint_options else 0
    if actors > MAX_BODIES or links > MAX_SOFT_LINKS:
        raise ValueError(f"骨骼物理最多支持 {MAX_BODIES} 个刚体和 {MAX_SOFT_LINKS} 条软连接")
    compounds = bool(joint_options and struct.unpack_from("<f", joint_options[0], 12)[0])
    if compounds:
        if actors > MAX_COMPOUND_ACTORS:
            raise ValueError(f"启用组合凸形时，整组最多 {MAX_COMPOUND_ACTORS} 个物理体和挂接锚点")
        source = b"#define SSMT_PHYSICS_COMPOUND 1\n" + source
    if joint_options and len(joint_options[0]) >= 32:
        if struct.unpack_from("<f", joint_options[0], 16)[0] == SPRING_TAG:
            source = b"#define SSMT_PHYSICS_SPRING 1\n" + source
            if not compounds and struct.unpack_from("<f", joint_options[0], 8)[0] == 4:
                source = b"#define SSMT_PHYSICS_CAPSULES_ONLY 1\n" + source
        tag, first, count, end_tag = struct.unpack_from("<4f", joint_options[0], len(joint_options[0]) - 16)
        if tag == SELF_TAG and end_tag == SELF_END_TAG and 1 <= count <= 120 and first + count + 1 == len(joint_options[0]) // 16:
            source = b"#define SSMT_PHYSICS_SELF_COLLISION 1\n" + source
    if actors <= 32 and links <= 32:
        return source
    actors = max(32, 1 << (actors - 1).bit_length())
    links = max(32, 1 << (links - 1).bit_length())
    return (f"#define SSMT_PHYSICS_BODIES {actors}\n"
            f"#define SSMT_PHYSICS_LINKS {links}\n").encode("ascii") + source


@dataclass(frozen=True)
class RoundedBox:
    half_extents: tuple[float, float, float]
    side: tuple[float, float, float]
    corner: float


@dataclass(frozen=True)
class Capsule:
    slot: int
    parent: int
    mode: int
    center: tuple
    axis: tuple
    head: tuple
    radius: float
    half_segment: float
    mass: float
    damping: float
    stiffness: float
    static_friction: float
    angle: float
    gravity_scale: float = 1.0
    pin_translation: bool = False
    air_drag: float = 0.2
    twist_limit: float | None = None
    recovery_gap: float = 0.0
    dynamic_friction: float | None = None
    restitution: float = 0.0
    group_layers: int = 1
    collision_layers: int = 0xFFFF
    linear_limit: tuple | None = None
    box: RoundedBox | None = None
    allow_deep_overlap: bool = True
    compound: object | None = None
    allow_self_deep_overlap: bool = False

    @property
    def sliding_friction(self) -> float:
        """Dynamic coefficient; without an explicit value it tracks the static one."""
        return self.static_friction if self.dynamic_friction is None else self.dynamic_friction


@dataclass(frozen=True)
class SoftLink:
    first: int
    second: int
    stiffness: float
    damping: float


def soft_link_path(centers, *, closed):
    """Order selected slot IDs by their bind centers, independent of Blender selection order."""
    slots = sorted(centers)
    if len(slots) < (3 if closed else 2):
        raise ValueError("闭合成环至少需要选中 3 个刚体" if closed else "请在 3D 视图选中至少 2 个刚体")
    points = np.asarray([centers[slot] for slot in slots], dtype=np.float64)
    if not np.isfinite(points).all():
        raise ValueError("选中的刚体中心坐标无效")
    distances = np.linalg.norm(points[:, None] - points[None, :], axis=2)
    np.fill_diagonal(distances, np.inf)
    if distances.min() < 1e-5:
        raise ValueError("选中的刚体中心重合，无法确定连接顺序")
    if closed:
        # A tilted skirt need not lie in the world XY plane.
        centered = points - points.mean(axis=0)
        _, spread, axes = np.linalg.svd(centered, full_matrices=False)
        xy = centered @ axes[:2].T
        if spread[1] < 1e-5 or np.min(np.linalg.norm(xy, axis=1)) < 1e-5:
            raise ValueError("无法确定环绕顺序，请只选同一圈刚体")
        order = list(np.argsort(np.arctan2(xy[:, 1], xy[:, 0])))
        # Make winding and start stable when the fitted axes flip.
        start = order.index(0)
        order = order[start:] + order[:start] + [0]
        if order[-2] < order[1]:
            order.reverse()
    else:
        # Grow from both ends of the closest pair, leaving the path open.
        order = list(np.unravel_index(distances.argmin(), distances.shape))
        distances[:, order] = np.inf
        while len(order) < len(slots):
            ends = distances[[order[0], order[-1]]]
            end, neighbor = np.unravel_index(ends.argmin(), ends.shape)
            order.insert(len(order) if end else 0, neighbor)
            distances[:, neighbor] = np.inf
    return [(slots[i], slots[j]) for i, j in zip(order, order[1:])]


@dataclass(frozen=True)
class BonePhysics:
    capsules: tuple
    followers: tuple
    play: str
    debug: str
    play_key: str
    debug_key: str
    reset_key: str
    start_enabled: bool
    start_debug: bool
    gravity: float
    repulsion: float
    step_hz: int = 120
    max_substeps: int = 8
    joint_iterations: int = 4
    use_substeps: bool = True
    adaptive_substeps: bool = False
    frame_steps: int = 1
    joints_per_frame: bool = False
    soft_links: tuple[SoftLink, ...] = ()
    self_collision_slots: tuple[int, ...] = ()
    spring_bones: bool = False

    @property
    def has_boxes(self):
        return any(body.box is not None for body in self.capsules)

    @property
    def has_compounds(self):
        return any(body.compound is not None for body in self.capsules)

    @property
    def preview_vertices_per_body(self):
        # Actual largest wire in this mod, never the global maximum. The
        # analytic shells/force arrows still need the original 378 vertices.
        return max(378, max((2 * sum(len(piece.edges) for piece in body.compound.pieces)
                            for body in self.capsules if body.compound is not None), default=0))

    @property
    def self_collision_pairs(self):
        picked = set(self.self_collision_slots)
        eligible = [index for index, body in enumerate(self.capsules) if body.mode == 2 and body.slot in picked]
        if len(eligible) > MAX_SELF_BODIES:
            raise ValueError(f"自碰撞名单最多 {MAX_SELF_BODIES} 个刚体")
        return tuple((first, second) for i, first in enumerate(eligible) for second in eligible[i + 1:])

    @property
    def requires_precompiled_cache(self):
        return self.has_compounds or bool(self.self_collision_pairs)

    @property
    def has_joint_options(self):
        return self.spring_bones or self.requires_precompiled_cache or bool(self.soft_links) or any(
            body.twist_limit is not None or body.recovery_gap or body.box is not None
            or not body.allow_deep_overlap or body.dynamic_friction is not None
            or body.restitution or body.group_layers != 1 or body.collision_layers != 0xFFFF
            or body.linear_limit is not None
            for body in self.capsules
        )

    @property
    def solver_params(self):
        iterations = -self.joint_iterations if self.joints_per_frame else self.joint_iterations
        if self.spring_bones:
            iterations = 1
        if not self.use_substeps:
            return 0, -self.frame_steps, iterations, SOLVER_PARAMS_TAG
        frequency = -self.step_hz if self.adaptive_substeps and not self.spring_bones else self.step_hz
        return frequency, self.max_substeps, iterations, SOLVER_PARAMS_TAG

    @property
    def state_rows(self):
        count = len(self.capsules)
        # Self-contact rest poses fit in the former pair table on larger rigs.
        # Append them on small rigs without moving preview or diagnostic rows.
        history = max(count * count, 1 + 2 * count)
        extra = 2 * count if history < 1 + 4 * count and self.self_collision_pairs else 0
        return 2 + 6 * count + history + count + 2 + extra

    def assets(self):
        if self.has_compounds and len(self.capsules) > MAX_COMPOUND_ACTORS:
            raise ValueError(f"启用组合凸形时，整组最多 {MAX_COMPOUND_ACTORS} 个物理体和挂接锚点")
        slots = {body.slot: i for i, body in enumerate(self.capsules)}
        rows = []
        for body in self.capsules:
            motion = int(body.pin_translation)
            if body.gravity_scale != 1.0:
                motion = (2.0 + body.gravity_scale) * (-1.0 if body.pin_translation else 1.0)
            fields = (
                (body.slot, slots.get(body.parent, -1), body.mode, body.mass),
                (*body.center, body.radius), (*body.axis, body.half_segment),
                (*body.head, body.angle), (body.damping, body.stiffness, body.static_friction, motion),
            )
            rows.extend(fields)
        assets = (
            ("SSMTBonePhysicsBodies.buf", np.asarray(rows, dtype="<f4").tobytes()),
            ("SSMTBonePhysicsFollowers.buf", np.asarray(self.followers, dtype="<i4").tobytes()),
            ("SSMTBonePhysicsStateInit.buf", bytes(self.state_rows * 16)),
            ("SSMTBonePhysicsAirDrag.buf", np.asarray([body.air_drag for body in self.capsules], dtype="<f4").tobytes()),
        )
        if self.has_joint_options:
            assets += (("SSMTBonePhysicsJointOptions.buf", self._joint_payload(slots)),)
        return assets

    def _joint_payload(self, slots):
        if len(self.soft_links) > MAX_SOFT_LINKS:
            raise ValueError(f"骨骼物理最多支持 {MAX_SOFT_LINKS} 条软连接")
        boxes = self.has_boxes
        rows = [(len(slots), len(self.soft_links), 6 if boxes else 4, 0),
                (SPRING_TAG if self.spring_bones else 0, 0, 0, 0)]
        linked = set()
        if self.spring_bones:
            linked = {slot for link in self.soft_links for slot in (link.first, link.second)}
            # Keep actor indices stable for followers, links, contacts and debug draws.
            # The unused lower-limit w lanes carry a parent-first traversal.
            graph = TopologicalSorter()
            for i, body in enumerate(self.capsules):
                if body.mode == 2 and body.parent in slots:
                    graph.add(i, slots[body.parent])
                else:
                    graph.add(i)
            try:
                order = tuple(graph.static_order())
            except CycleError as error:
                raise ValueError("弹簧骨骼的父骨链存在循环") from error
        for i, body in enumerate(self.capsules):
            if not 1 <= body.group_layers <= 0xFFFF or not 0 <= body.collision_layers <= 0xFFFF:
                raise ValueError(f"骨骼 {body.slot} 的碰撞分组需要落在 1～16 层之间")
            lower, upper = body.linear_limit or ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
            if len(lower) != 3 or len(upper) != 3 or any(high < low for low, high in zip(lower, upper)):
                raise ValueError(f"骨骼 {body.slot} 的线性限位下限不能超过上限")
            if not 0.0 <= body.restitution <= 1.0:
                raise ValueError(f"骨骼 {body.slot} 的弹性回弹需要落在 0～1 之间")
            rows.append((-1.0 if body.twist_limit is None else body.twist_limit,
                         body.recovery_gap, int(not body.allow_deep_overlap), float(body.group_layers)))
            rows.append((body.static_friction, body.sliding_friction, body.restitution,
                         float(body.collision_layers)))
            rows.append((*lower, order[i] if self.spring_bones else 0.0))
            rows.append((*upper, float(body.slot in linked and body.mode == 2)))
            if boxes:
                box = body.box
                if box is None:
                    rows.extend(((0., 0., 0., 0.), (0., 0., 0., 0.)))
                    continue
                if body.mode not in (1, 2) or any(not math.isfinite(value) or value <= 0.0 for value in box.half_extents):
                    raise ValueError(f"骨骼 {body.slot} 的方盒需要是尺寸大于零的刚体或碰撞体")
                if not math.isfinite(box.corner) or not 0.0 <= box.corner <= min(box.half_extents):
                    raise ValueError(f"骨骼 {body.slot} 的圆角半径不能超过方盒最小半边")
                if not math.isclose(math.hypot(*box.side), 1., rel_tol=1e-4):
                    raise ValueError(f"骨骼 {body.slot} 的方盒侧轴无效")
                rows.extend(((*box.half_extents, box.corner), (*box.side, 0.)))
        pairs = Counter(tuple(sorted((link.first, link.second))) for link in self.soft_links)
        for link in self.soft_links:
            pair = tuple(sorted((link.first, link.second)))
            if link.first == link.second or pairs[pair] > 1 or any(slot not in slots for slot in pair):
                raise ValueError(f"软连接的刚体端点缺失、重复或相同：{link.first} / {link.second}")
            first, second = (self.capsules[slots[slot]] for slot in pair)
            if first.mode != 2 and second.mode != 2:
                raise ValueError("软连接至少一端需要动态刚体")
            rest = math.dist(first.center, second.center)
            if not math.isfinite(rest) or rest < 1e-5:
                raise ValueError("软连接两端的胶囊中心不能重合")
            if not math.isfinite(link.stiffness) or link.stiffness <= 0 or not math.isfinite(link.damping) or link.damping < 0:
                raise ValueError("软连接需要大于零的刚度和非负阻尼")
            # Only transmit tension into the matching edge of an adjacent
            # skirt row. Encode actor indices plus one, reserving zero for none.
            upstream = (0, 0)
            if self.spring_bones and first.mode == second.mode == 2:
                parents = (first.parent, second.parent)
                if tuple(sorted(parents)) in pairs and all(
                    slot not in pair and slot in slots and self.capsules[slots[slot]].mode == 2
                    for slot in parents
                ):
                    upstream = tuple(slots[slot] + 1 for slot in parents)
            rows.extend(((slots[first.slot], slots[second.slot], rest, link.stiffness),
                         (link.damping, *upstream, 0)))
        if self.has_compounds:
            table = len(rows)
            rows[0] = (*rows[0][:3], table)
            rows.extend([(0., 0., 0., 0.)] * (3 * len(slots)))
            for index, body in enumerate(self.capsules):
                shape = body.compound
                if shape is None:
                    continue
                first = len(rows)
                record = table + index * 3
                tensor = shape.inverse_inertia
                rows[record:record + 3] = [
                    (first, len(shape.pieces), shape.radius, 0.),
                    (tensor[0][0], tensor[1][1], tensor[2][2], 0.),
                    (tensor[0][1], tensor[0][2], tensor[1][2], 0.),
                ]
                for piece in shape.pieces:
                    edge_start = len(rows) + 2 + len(piece.vertices)
                    next_piece = edge_start + len(piece.edges)
                    rows.extend(((*piece.center, piece.radius), (len(piece.vertices), next_piece, len(piece.edges), edge_start)))
                    rows.extend((*vertex, 0.) for vertex in piece.vertices)
                    rows.extend((first, second, 0., 0.) for first, second in piece.edges)
            rows[table] = (*rows[table][:3], self.preview_vertices_per_body)
        if self_pairs := self.self_collision_pairs:
            first = len(rows)
            for a, b in self_pairs:
                # The former reserved zero also gives old pair records the safe default.
                allow = self.capsules[a].allow_self_deep_overlap and self.capsules[b].allow_self_deep_overlap
                rows.append((a, b, int(allow), 0.))
            rows.append((SELF_TAG, first, len(self_pairs), SELF_END_TAG))
        return np.asarray(rows, dtype="<f4").tobytes()

    def constants(self, marker):
        return [
            marker, f"global {self.play} = {int(self.start_enabled)}",
            marker, f"global {self.debug} = {int(self.start_debug)}",
            f"global {RESET} = 0",
        ]

    def definitions(self):
        lines = [
            "", f"[{BODIES}]", "type = Buffer", "format = R32G32B32A32_FLOAT",
            "filename = res/SSMTBonePhysicsBodies.buf", "",
            f"[{FOLLOWERS}]", "type = Buffer", "format = R32_SINT",
            "filename = res/SSMTBonePhysicsFollowers.buf", "",
            f"[{AIR_DRAG}]", "type = Buffer", "format = R32_FLOAT",
            "filename = res/SSMTBonePhysicsAirDrag.buf", "",
        ]
        if self.has_joint_options:
            lines.extend((f"[{JOINT_OPTIONS}]", "type = Buffer", "format = R32G32B32A32_FLOAT",
                          "filename = res/SSMTBonePhysicsJointOptions.buf", ""))
        for name, key, variable in (
            ("Play", self.play_key, self.play), ("Debug", self.debug_key, self.debug),
        ):
            if key:
                lines.extend((f"[KeySSMTBonePhysics{name}]", f"key = {key}", "type = cycle",
                              f"{variable} = 0,1", ""))
        if self.reset_key:
            lines.extend(("[KeySSMTBonePhysicsReset]", f"key = {self.reset_key}", "type = activate",
                          f"{RESET} = {RESET} + 1", ""))
        return lines


def build_followers(capsules, parents, capacity):
    """Assign unselected descendants to their nearest simulated parent."""
    if len(capsules) > MAX_BODIES:
        raise ValueError(f"骨骼物理最多支持 {MAX_BODIES} 个胶囊和挂接锚点")
    actors = {body.slot: index for index, body in enumerate(capsules) if body.mode == 2}
    if any(not 0 <= body.slot < capacity for body in capsules):
        raise ValueError("骨骼物理包含超出已导出范围的骨骼编号")
    result = []
    for slot in range(capacity):
        ancestor = slot
        visited = set()
        while ancestor >= 0 and ancestor not in actors:
            if ancestor in visited:
                raise ValueError(f"骨骼物理的父骨链存在循环：{ancestor}")
            visited.add(ancestor)
            ancestor = parents.get(ancestor, -1)
        result.append(actors.get(ancestor, -1))
    return tuple(result)

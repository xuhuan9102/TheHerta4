"""Bone-parented capsule guides and temporary Blender model physics preview."""

import math
import time
from contextlib import contextmanager

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector
import numpy as np

from .bone_physics_compound_source import (
    bake_source, box_seed, capsule_seed, face_fingerprint, face_topology, geometry_fingerprint, mesh_snapshot,
)
from .bone_physics_preview_geometry import PreviewGeometryCache, collection_signature, mesh_signature, seed_fingerprint


_COLLECTION = "SSMT 骨骼物理胶囊"
_GUIDE = "SSMT:BonePhysicsCapsule"
_GUIDE_ORIGIN = "SSMT:BonePhysicsGuideOrigin"
_GUIDE_SEED = "SSMT:BonePhysicsGuideSeed"
_GUIDE_FACE_SEED = "SSMT:BonePhysicsGuideFaces"
_GUIDE_KIND = "SSMT:BonePhysicsGuideKind"
_GUIDE_SIZE = "SSMT:BonePhysicsGuideSize"
_session = None
_sync_deferred = 0
_preview_error = None
_preview_geometry = PreviewGeometryCache()


def _guides(scene):
    collection = next((c for c in scene.collection.children if c.get(_GUIDE)), None)
    if collection is None:
        collection = bpy.data.collections.new(_COLLECTION)
        collection[_GUIDE] = True
        collection.hide_render = True
        scene.collection.children.link(collection)
    return collection


def _wire_mesh(data, radius, length):
    radius = float(radius)
    half = max(0.0, float(length) * 0.5 - radius)
    vertices, edges = [], []

    def path(points, closed=False):
        start = len(vertices)
        vertices.extend(points)
        edges.extend((i - 1, i) for i in range(start + 1, len(vertices)))
        if closed:
            edges.append((len(vertices) - 1, start))

    for scale, segments in ((1.0, 16), (0.75, 12), (0.5, 8)):
        r = radius * scale
        for side in (-1, 1):
            path([(r * math.cos(a), side * half, r * math.sin(a))
                  for a in (i * math.tau / segments for i in range(segments))], True)
            for plane in range(2):
                half_steps = segments // 2
                ring = [(r * math.cos(a), side * (half + r * math.sin(a)))
                        for a in (i * math.pi / half_steps for i in range(half_steps + 1))]
                path([(value, y, 0) if plane == 0 else (0, y, value) for value, y in ring])
        for x, z in ((r, 0), (0, r), (-r, 0), (0, -r)):
            path(((x, -half, z), (x, half, z)))
    if data is not None:
        data.clear_geometry()
        data.from_pydata(vertices, edges, [])
        data.update()
    return vertices, edges


def is_physics_guide(obj):
    return obj is not None and obj.type == "MESH" and bool(obj.get(_GUIDE))


def guide_matches_source(obj, node, source):
    if not is_physics_guide(obj) or source is None:
        return False
    armature, bone = source
    preview_rig = _session.clones.get(armature) if _session is not None and _session.node == node else None
    return obj.parent_type == "BONE" and obj.parent_bone == bone.name and (
        obj.parent == armature or (preview_rig is not None and obj.parent == preview_rig)
    )


def uses_box(body):
    return body.shape == "BOX"


def uses_compound(body):
    return body.shape == "COMPOUND"


def _wire_compound(data, collection, armature, bone):
    try:
        shape = bake_source(collection, False)
    except ValueError:
        data.clear_geometry()
        data.update()
        return
    inverse = (armature.matrix_world @ bone.matrix_local).inverted_safe()
    bone_middle = Vector((0.0, bone.length * .5, 0.0))
    center = Vector(shape.center)
    vertices, edges = [], []
    for piece in shape.pieces:
        start = len(vertices)
        vertices.extend(inverse @ (center + Vector(point)) - bone_middle for point in piece.vertices)
        edges.extend((start + first, start + second) for first, second in piece.edges)
    if data is not None:
        data.clear_geometry()
        data.from_pydata(vertices, edges, [])
        data.update()
    return vertices, edges


def _wire_box(data, dimensions, corner):
    half = [size * .5 for size in dimensions]
    radius = min(corner, *half)
    thickness = min(half[0], half[2])
    vertices, edges = [], []
    for shell in range(3):
        inset = shell * thickness * .25
        r = max(0., radius - inset)
        core = [max(0., side - max(radius, inset)) for side in half]
        for u, v in ((0, 1), (1, 2), (2, 0)):
            start = len(vertices)
            for corner_index, (sign_u, sign_v) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1))):
                for sample in range(5):
                    angle = (corner_index + sample / 4) * math.pi / 2
                    point = [0., 0., 0.]
                    point[u] = sign_u * core[u] + r * math.cos(angle)
                    point[v] = sign_v * core[v] + r * math.sin(angle)
                    vertices.append(point)
            edges.extend((start + i, start + (i + 1) % 20) for i in range(20))
    if data is not None:
        data.clear_geometry()
        data.from_pydata(vertices, edges, [])
        data.update()
    return vertices, edges


def has_editable_guide(body):
    obj = body.viewport_object
    return is_physics_guide(obj) and obj.get(_GUIDE_KIND) in {"CAPSULE", "BOX"}


def edited_guide(body, *, preview_mesh=None):
    obj = body.viewport_object
    if not has_editable_guide(body):
        return False
    if preview_mesh is None:
        points, edges = mesh_snapshot(obj)
        current_seed, point_count = geometry_fingerprint(points, edges), len(points)
    else:
        current_seed, point_count = seed_fingerprint(preview_mesh), len(preview_mesh[1]) // 12
    if obj.get(_GUIDE_SEED) != current_seed:
        return True
    previous_faces = obj.get(_GUIDE_FACE_SEED)
    if previous_faces:
        return previous_faces != face_fingerprint(obj)
    # Earlier editable templates were closed triangulated convex polyhedra.
    # If their vertex/edge match but a face was deleted, do not treat as untouched.
    return len(face_topology(obj)) != 2 * point_count - 4


def _uniform_scale(values):
    return max(values) - min(values) <= 1e-6 * max(1.0, max(values))


def scaled_guide_requires_convex(body):
    obj = body.viewport_object
    if not is_physics_guide(obj) or uses_compound(body) or _uniform_scale(tuple(map(abs, obj.scale))):
        return False
    # A box without rounding can keep the analytic path under per-axis
    # scaling when its rest frame itself has no shear/nonuniform scale.
    if uses_box(body) and body.box_corner == 0.0:
        parent = obj.parent
        bone = parent.data.bones.get(obj.parent_bone) if parent and parent.type == "ARMATURE" else None
        if bone is None:
            return False
        axes = (parent.matrix_world @ bone.matrix_local).to_3x3().col
        vectors = tuple(axis.copy() for axis in axes)
        lengths = tuple(axis.length for axis in vectors)
        if min(lengths) > 1e-8 and _uniform_scale(lengths):
            normalized = tuple(axis.normalized() for axis in vectors)
            if all(abs(normalized[i].dot(normalized[j])) <= 1e-6 for i, j in ((0, 1), (0, 2), (1, 2))):
                return False
    # Independent radial scales and an independently scaled end cap/corner
    # cannot be represented by a single analytic sphere radius.
    return True


def analytic_guide_seed(body):
    return box_seed(tuple(body.box_size), body.box_corner) if uses_box(body) else capsule_seed(body.radius, body.length)


def _physical_shape_signature(body):
    if uses_compound(body):
        return collection_signature(body.compound_collection)[0]
    if has_editable_guide(body):
        obj = body.viewport_object
        snapshot = mesh_signature(obj)[0]
        if edited_guide(body, preview_mesh=snapshot):
            return ("EDITED", snapshot, tuple(obj.scale))
    if scaled_guide_requires_convex(body):
        params = (*body.box_size, body.box_corner) if uses_box(body) else (body.radius, body.length)
        return ("AFFINE", params, tuple(body.viewport_object.scale))
    return box_dimensions(body) if uses_box(body) else capsule_dimensions(body)


def _seed_guide_mesh(obj, body, source, *, created):
    # The guide's own mesh is the editable proxy. Sync and solver restarts may
    # regenerate untouched templates, but must never write over author edits.
    if obj.mode == "EDIT" or edited_guide(body):
        return
    kind = obj.get(_GUIDE_KIND)
    if not created and not kind:
        if uses_compound(body):
            # Old externally supplied compound guides remain visual-only.
            return
        legacy = _wire_box(None, body.box_size, body.box_corner) if uses_box(body) else _wire_mesh(
            None, body.radius, body.length,
        )
        if geometry_fingerprint(*mesh_snapshot(obj)) != geometry_fingerprint(*legacy):
            return  # Old modified/unknown wire; preserve it and the old analytic behavior.
    if uses_compound(body):
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        _wire_compound(obj.data, body.compound_collection, *source)
        obj[_GUIDE_KIND] = "EXTERNAL"
        obj[_GUIDE_SEED] = geometry_fingerprint(*mesh_snapshot(obj))
        return
    if kind == "EXTERNAL" and obj.get(_GUIDE_SEED) != geometry_fingerprint(*mesh_snapshot(obj)):
        return  # Do not replace a previously edited, visual-only external wire either.
    size = (*body.box_size, body.box_corner) if uses_box(body) else (body.radius, body.length)
    if kind == body.shape and tuple(obj.get(_GUIDE_SIZE, ())) == size:
        if not obj.get(_GUIDE_FACE_SEED):
            obj[_GUIDE_FACE_SEED] = face_fingerprint(obj)
        return
    if obj.data.users > 1:
        obj.data = obj.data.copy()
    points, faces = analytic_guide_seed(body)
    obj.data.clear_geometry()
    obj.data.from_pydata(points, [], faces)
    obj.data.update()
    obj[_GUIDE_KIND] = body.shape
    obj[_GUIDE_SIZE] = size
    obj[_GUIDE_SEED] = geometry_fingerprint(*mesh_snapshot(obj))
    obj[_GUIDE_FACE_SEED] = face_fingerprint(obj)


def _guide_delta(obj):
    if obj is None or not obj.get(_GUIDE):
        return Vector((0.0, 0.0, 0.0))
    origin = obj.get(_GUIDE_ORIGIN)
    return obj.location - Vector(origin) if origin is not None else Vector((0.0, 0.0, 0.0))


def shape_offset(body):
    return Vector(body.offset) + _guide_delta(body.viewport_object)


def _guide_parent(obj, armature, bone, body):
    scale = (1.0, 1.0, 1.0) if uses_compound(body) else obj.scale.copy()
    delta = _guide_delta(obj)
    if obj.parent != armature or obj.parent_type != "BONE" or obj.parent_bone != bone.name:
        obj.parent = armature
        obj.parent_type = "BONE"
        obj.parent_bone = bone.name
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.matrix_basis = Matrix.Identity(4)
        bpy.context.view_layer.update()
        pose = armature.pose.bones[bone.name]
        obj.matrix_parent_inverse = obj.matrix_world.inverted_safe() @ (armature.matrix_world @ pose.matrix)
    center = Vector(body.offset)
    center.y += bone.length * 0.5
    obj.matrix_basis = Matrix.Translation(center + delta) @ Matrix.Diagonal((*scale, 1.0))
    obj[_GUIDE_ORIGIN] = tuple(center)


def capsule_dimensions(body):
    obj = body.viewport_object
    if obj is None or not obj.get(_GUIDE):
        return body.radius, body.length
    x, y, z = map(abs, obj.scale)
    radius = max(0.001, body.radius * max(x, z))
    cylinder_length = max(0.0, body.length - 2.0 * body.radius)
    return radius, cylinder_length * y + 2.0 * radius


def box_dimensions(body):
    obj = body.viewport_object
    scale = tuple(map(abs, obj.scale)) if obj is not None and obj.get(_GUIDE) else (1., 1., 1.)
    dimensions = tuple(max(.002, size * factor) for size, factor in zip(body.box_size, scale))
    return dimensions, min(body.box_corner * min(scale), .5 * min(dimensions))


def apply_shape_transform(body):
    obj = body.viewport_object
    if obj is None or not obj.get(_GUIDE):
        return
    offset = shape_offset(body)
    box = uses_box(body)
    compound = uses_compound(body)
    custom = not compound and (edited_guide(body) or scaled_guide_requires_convex(body))
    if custom and not has_editable_guide(body):
        raise ValueError("旧线框的各轴缩放已生效，但不能烘入旧线框。保留物体缩放，或同步未修改的旧线框后再应用")
    dimensions = None if compound or custom else box_dimensions(body) if box else capsule_dimensions(body)
    origin = obj.get(_GUIDE_ORIGIN)
    if origin is not None:
        obj.location = Vector(origin)
    if custom:
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        obj.data.transform(Matrix.Diagonal((*obj.scale, 1.0)))
        obj.data.update()
    obj.scale = (1.0, 1.0, 1.0)
    body.offset = offset
    if compound or custom:
        return
    if box:
        body.box_size, body.box_corner = dimensions
    else:
        body.radius, body.length = dimensions


def _sync_one(node, scene, body, sources, *, create):
    target = sources.get(body.slot)
    obj = body.viewport_object
    if target is None:
        if obj:
            obj.hide_set(True)
        return
    armature, bone = target
    created = obj is None and create
    if created:
        data = bpy.data.meshes.new("SSMT 骨骼胶囊")
        obj = bpy.data.objects.new("SSMT 骨骼胶囊", data)
        obj[_GUIDE] = True
        _guides(scene).objects.link(obj)
        obj.hide_render = True
        obj.display_type = "WIRE"
        obj.show_in_front = True
        body.viewport_object = obj
    if obj is None or not obj.get(_GUIDE):
        return
    body.guide_attached = True
    body.slot_known = True
    if _session is not None and _session.node == node:
        armature = _session.clones.get(armature, armature)
    role = "碰撞" if body.kind == "COLLIDER" else "刚体"
    kind = role + ("组合" if uses_compound(body) else "方盒" if uses_box(body) else "胶囊")
    obj.name = f"{body.slot} · {kind}"
    obj.color = (0.18, 0.77, 1.0, 1.0) if body.kind == "COLLIDER" else (0.26, 1.0, 0.40, 1.0)
    obj.lock_scale = (uses_compound(body),) * 3
    _seed_guide_mesh(obj, body, target, created=created)
    _guide_parent(obj, armature, bone, body)
    obj.lock_location = (not node.physics_edit_capsules,) * 3
    obj.lock_rotation = (True, True, True)
    obj.hide_select = False
    obj.hide_set(not node.physics_viewport_shapes)


def prepare_guide_shape_change(body, target):
    """Keep a user's authored mesh, and restore it if they return to its shape."""
    obj = body.viewport_object
    if not is_physics_guide(obj) or obj.mode != "OBJECT" or target == body.shape:
        return
    bank = {"CAPSULE": "saved_capsule_mesh", "BOX": "saved_box_mesh"}
    kind = obj.get(_GUIDE_KIND)
    old_shape = body.shape
    if old_shape != "COMPOUND" and target == "COMPOUND":
        body.saved_native_scale = obj.scale
    elif old_shape == "COMPOUND" and target != "COMPOUND":
        obj.scale = body.saved_native_scale
    replacement = getattr(body, bank[target]) if target in bank else None
    # An unmarked legacy wire might have been edited. Nothing here is allowed
    # to discard it, even though that old wire does not drive collision.
    preserve = old_shape in bank and (edited_guide(body) or not kind)
    if preserve and getattr(body, bank[old_shape]) != obj.data:
        archive = obj.data.copy() if obj.data.users > 1 else obj.data
        for key in (_GUIDE_KIND, _GUIDE_SEED, _GUIDE_FACE_SEED, _GUIDE_SIZE):
            value = obj.get(key)
            if value is not None:
                archive[key] = tuple(value) if key == _GUIDE_SIZE else value
        setattr(body, bank[old_shape], archive)
    if replacement is not None:
        obj.data = replacement
        for key in (_GUIDE_KIND, _GUIDE_SEED, _GUIDE_FACE_SEED, _GUIDE_SIZE):
            if key in obj:
                del obj[key]
            if key in replacement:
                value = replacement[key]
                obj[key] = tuple(value) if key == _GUIDE_SIZE else value
    elif preserve:
        # Detach before sync; the original stays owned by this body.
        obj.data = bpy.data.meshes.new("SSMT 碰撞体网格")
        obj[_GUIDE_KIND] = "RESEED"
        for key in (_GUIDE_SEED, _GUIDE_FACE_SEED, _GUIDE_SIZE):
            if key in obj:
                del obj[key]


@contextmanager
def edit_guide_batch(node, scene, bodies, *, refresh=True):
    global _sync_deferred
    _sync_deferred += 1
    try:
        yield
    finally:
        _sync_deferred -= 1
        if refresh and _sync_deferred == 0:
            sync_capsules(node, scene, bodies=bodies, create=False)


def sync_capsules(node, scene, *, bodies=None, create=True):
    from .node_bone_physics import bone_sources

    sources = bone_sources(node, scene)
    for body in node.physics_bodies if bodies is None else bodies:
        _sync_one(node, scene, body, sources, create=create)


def update_capsule(body, context):
    if _sync_deferred or not body.viewport_object or not getattr(context, "scene", None):
        return
    from .node_bone_physics import bone_sources

    for node in getattr(body.id_data, "nodes", ()):
        if any(item.as_pointer() == body.as_pointer() for item in getattr(node, "physics_bodies", ())):
            _sync_one(node, context.scene, body, bone_sources(node, context.scene), create=False)
            return


def update_guide_visibility(node, context):
    for body in node.physics_bodies:
        if body.viewport_object:
            body.viewport_object.hide_set(not node.physics_viewport_shapes)
            body.viewport_object.hide_select = False
            body.viewport_object.lock_location = (not node.physics_edit_capsules,) * 3


def remove_capsule(body):
    obj = body.viewport_object
    if obj is not None and obj.get(_GUIDE):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None and not data.users:
            bpy.data.meshes.remove(data)


class _LivePreview:
    def __init__(self, node, scene):
        self.node, self.scene = node, scene
        self.clones = {}
        self.modifiers = []
        self.driver = None
        self.signature = None
        self.frame = 0
        self.started = None
        self.preparation_label = None
        self._request_driver()

    def _settings(self):
        from .node_bone_physics import self_collision_slots

        fields = ("slot", "kind", "radius", "length", "mass", "damping", "stiffness", "static_friction",
                  "dynamic_friction", "restitution", "group_layers", "collision_layers", "linear_lower",
                  "linear_upper", "angle", "gravity_scale", "pin_translation", "air_drag", "limit_twist",
                  "twist_angle", "recovery_gap", "shape", "allow_deep_overlap", "allow_self_deep_overlap")
        bodies = tuple(tuple(getattr(body, field) for field in fields) + tuple(shape_offset(body))
                       + (_physical_shape_signature(body),)
                       for body in self.node.physics_bodies)
        links = tuple((link.first, link.second, link.stiffness, link.damping) for link in self.node.physics_links)
        rigs = tuple((item.armature.as_pointer() if item.armature else None, item.attachment_slot,
                      tuple((link.child_slot, link.parent_slot) for link in item.parent_links))
                     for item in (self.node.rigs or (self.node,)))
        return (rigs, bodies, links, self_collision_slots(self.node), self.node.physics_use_substeps, self.node.physics_adaptive_substeps, self.node.physics_step_hz,
                self.node.physics_max_substeps, self.node.physics_joint_iterations, self.node.physics_frame_steps,
                self.node.physics_joints_per_frame, self.node.physics_solver)

    def _request_driver(self):
        from .node_bone_physics import bone_sources, build_bone_physics
        from ..common.zzmi_bone_physics_preview_dx11 import prepare_preview_solver

        sync_capsules(self.node, self.scene)
        rigs = self.node._rig_configuration(self.scene)
        sources = bone_sources(self.node, self.scene)
        if not sources or not self.node.physics_bodies or not rigs:
            raise ValueError("请选择骨架并添加物理胶囊")
        settings = build_bone_physics(
            self.node, self.scene, rigs, max(sources) + 1, lambda _rig: False,
            self.node._physics_reserved_variables(), preview_geometry=_preview_geometry,
        )
        self.pending = (prepare_preview_solver(settings), sources, settings, self._settings())

    def _attach_driver(self, driver, sources, settings, signature):
        if self.driver is not None:
            self.driver.close()
        self.driver = driver
        self.sources = sources
        self.followers = settings.followers
        self.bind = {
            slot: (armature.matrix_world @ bone.matrix_local).inverted_safe()
            for slot, (armature, bone) in self.sources.items()
        }
        locked = set()
        for armature, _bone in self.sources.values():
            locked.add(armature)
        for armature in locked - self.clones.keys():
            clone = armature.copy()
            clone.data = armature.data.copy()
            self.scene.collection.objects.link(clone)
            self.clones[armature] = clone
            clone.name = "SSMT 骨骼物理实时预览"
            clone.animation_data_clear()
            for constraint in list(clone.constraints):
                clone.constraints.remove(constraint)
            clone.parent = None
            clone.hide_render = True
            clone.hide_select = True
            clone.hide_set(True)
            for pose in clone.pose.bones:
                for constraint in list(pose.constraints):
                    pose.constraints.remove(constraint)
            for obj in self.scene.objects:
                if obj.type == "MESH" and not obj.get(_GUIDE):
                    for modifier in obj.modifiers:
                        if modifier.type == "ARMATURE" and modifier.object == armature:
                            self.modifiers.append((modifier, armature, clone))
                            modifier.object = clone
        self.signature = signature
        sync_capsules(self.node, self.scene)

    def tick(self):
        starting = self.started is None
        attached = False
        if self.pending is not None:
            work, sources, settings, signature = self.pending
            if not work.done():
                from ..common.zzmi_bone_physics_preview_dx11 import preview_preparation_status

                label, expired = preview_preparation_status(work)
                if label != self.preparation_label:
                    self.preparation_label = label
                    _redraw_preview_button()
                if expired:
                    raise RuntimeError("预览驱动准备超过 90 秒，已停止等待。后台任务结束前不会被强行终止。")
                return False
            self.pending = None
            driver = work.result()
            if signature != self._settings():
                driver.close()
                self._request_driver()
                return False
            self._attach_driver(driver, sources, settings, signature)
            attached = True
        elif self.signature != self._settings():
            self._request_driver()
            return False
        if starting:
            self.started = time.monotonic()
        evaluated = bpy.context.evaluated_depsgraph_get()
        originals = {arm: arm.evaluated_get(evaluated) for arm in self.clones}
        matrices = np.repeat(np.eye(4, dtype="<f4")[None, :3], len(self.followers), axis=0)
        for slot, (armature, bone) in self.sources.items():
            rig = originals[armature]
            matrices[slot] = np.asarray(rig.matrix_world @ rig.pose.bones[bone.name].matrix @ self.bind[slot])[:3]
        self.frame += 1
        clock = time.monotonic() - self.started
        result = self.driver.step(matrices, clock, self.frame, 0, self.node.physics_gravity,
                                  self.node.physics_force)
        for root, duplicate in self.clones.items():
            reference = originals[root]
            duplicate.matrix_world = reference.matrix_world
            inverse = duplicate.matrix_world.inverted_safe()
            desired = {bone.name: bone.matrix.copy() for bone in reference.pose.bones}
            for slot, (armature, bone) in self.sources.items():
                if armature == root and self.followers[slot] >= 0:
                    transform = Matrix((*result[slot].tolist(), (0., 0., 0., 1.)))
                    desired[bone.name] = inverse @ transform @ self.bind[slot].inverted_safe()
            for pose in duplicate.pose.bones:
                arguments = {}
                if pose.parent is not None:
                    arguments = dict(parent_matrix=desired[pose.parent.name],
                                     parent_matrix_local=pose.parent.bone.matrix_local)
                pose.matrix_basis = pose.bone.convert_local_to_pose(
                    desired[pose.name], pose.bone.matrix_local, invert=True, **arguments,
                )
            duplicate.update_tag()
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D" or (attached and area.type == "NODE_EDITOR"):
                    area.tag_redraw()
        return True

    def stop(self):
        if self.pending is not None:
            from ..common.zzmi_bone_physics_preview_dx11 import discard_preview_solver
            discard_preview_solver(self.pending[0])
            self.pending = None
        if self.driver is None and not self.clones:
            return
        for modifier, original, clone in self.modifiers:
            try:
                if modifier.object == clone:
                    modifier.object = original
            except ReferenceError:
                continue
        try:
            sync_capsules(self.node, self.scene)
        except ReferenceError:
            pass
        finally:
            for clone in self.clones.values():
                try:
                    data = clone.data
                    bpy.data.objects.remove(clone, do_unlink=True)
                    if data is not None and not data.users:
                        bpy.data.armatures.remove(data)
                except ReferenceError:
                    continue
            if self.driver is not None:
                self.driver.close()


def is_running(node):
    return _session is not None and _session.node == node


def is_preparing(node):
    return is_running(node) and _session.pending is not None


def preview_button_label(node):
    if is_preparing(node):
        return _session.preparation_label or "正在准备预览（点击取消）"
    if is_running(node):
        return "停止 Blender 实时预览"
    return "Blender 实时预览"


def preview_error(node):
    return _preview_error[1] if _preview_error and _preview_error[0] == node.as_pointer() else None


def _redraw_preview_button():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "NODE_EDITOR":
                area.tag_redraw()


@persistent
def stop_preview(*_args):
    global _session, _preview_error
    session, _session = _session, None
    _preview_error = None
    if session is not None:
        session.stop()


def _preview_timer():
    global _preview_error
    if _session is None:
        return None
    try:
        active = _session.tick()
    except Exception as exc:
        try:
            node_key = _session.node.as_pointer()
        except ReferenceError:
            node_key = None
        stop_preview()
        if node_key is not None:
            _preview_error = (node_key, str(exc))
        _redraw_preview_button()
        print(f"SSMT 骨骼物理预览已停止：{exc}")
        return None
    return (1 / 30.0) if active else .1


class SSMT_OT_BonePhysicsViewportPreview(bpy.types.Operator):
    bl_idname = "ssmt4.bone_physics_viewport_preview"
    bl_label = "切换 Blender 实时物理预览"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        global _session
        node = getattr(context, "node", None)
        if getattr(node, "bl_idname", "") != "SSMTNode_PostProcess_BoneMatrix":
            return {"CANCELLED"}
        same = is_running(node)
        stop_preview()
        if same:
            return {"FINISHED"}
        if not node.physics_bodies or (not node.rigs and node.armature is None):
            self.report({"ERROR"}, "请选择骨架并添加物理胶囊")
            return {"CANCELLED"}
        try:
            _session = _LivePreview(node, context.scene)
        except Exception as exc:
            stop_preview()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if not bpy.app.timers.is_registered(_preview_timer):
            bpy.app.timers.register(_preview_timer, first_interval=1 / 30.0)
        return {"FINISHED"}


def register():
    for sequence in (bpy.app.handlers.save_pre, bpy.app.handlers.load_pre, bpy.app.handlers.undo_pre):
        if stop_preview not in sequence:
            sequence.append(stop_preview)


def unregister():
    stop_preview()
    _preview_geometry.clear()
    if bpy.app.timers.is_registered(_preview_timer):
        bpy.app.timers.unregister(_preview_timer)
    for sequence in (bpy.app.handlers.save_pre, bpy.app.handlers.load_pre, bpy.app.handlers.undo_pre):
        if stop_preview in sequence:
            sequence.remove(stop_preview)

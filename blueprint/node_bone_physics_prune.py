"""Drop Bone Matrix node rows whose bone no longer exists.

Blender reports a deleted RNA pointer as ``None`` but keeps the owning
PropertyGroup row, so a row outlives its subject until somebody removes it by
hand. A deleted bone is the case that hurts: the export then fails on a capsule
whose binding pose is gone, and on a parent override whose child no longer
exists.

The timer counts consecutive polls in which a row's bone matched nothing, and
drops the row only after enough of them: typing a new number and deleting a bone
look identical within one frame, and a row must not vanish under the cursor.
``prune_node(threshold=0)`` skips the count and drops every row that is dead
right now, which is what an explicit cleanup run asks for. Bone collections stay
stale while an armature is in Edit Mode, so nothing is pruned there at all.

The capsule guide is deliberately not a deletion signal: it lives in its own
collection and the sync rebuilds it on demand, so a deleted wire is just
recreated.
"""

import bpy

_POLL_SECONDS = 1.5
# Twelve polls is long past a keystroke, and short enough that a deleted bone
# leaves no stale row behind for the next export.
_MISS_LIMIT = 12
_timer = None


def _bone_matrix_nodes():
    for tree in bpy.data.node_groups:
        if getattr(tree, "bl_idname", "") != "SSMTBlueprintTreeType":
            continue
        for node in getattr(tree, "nodes", ()):
            if node.bl_idname == "SSMTNode_PostProcess_BoneMatrix":
                yield node


def _entries(node):
    if node.rigs:
        return node.rigs
    return (node,) if node.armature is not None else ()


def _keep_index(value, size):
    return min(max(0, value), max(0, size - 1))


def _drop_slot_rows(node, slot):
    for index in reversed(range(len(node.physics_links))):
        if slot in (node.physics_links[index].first, node.physics_links[index].second):
            node.physics_links.remove(index)
    node.physics_link_index = _keep_index(node.physics_link_index, len(node.physics_links))


def _drop_body(node, index):
    body = node.physics_bodies[index]
    body_id = body.body_id
    slot = body.slot
    if body_id:
        for row in reversed(range(len(node.physics_self_colliders))):
            if node.physics_self_colliders[row].body_id == body_id:
                node.physics_self_colliders.remove(row)
        node.physics_self_index = _keep_index(node.physics_self_index, len(node.physics_self_colliders))
    # The row owned its guide, so it must not linger as a stray wire.
    from . import node_bone_physics_viewport as viewport

    viewport.remove_capsule(body)
    node.physics_bodies.remove(index)
    node.physics_index = _keep_index(node.physics_index, len(node.physics_bodies))
    _drop_slot_rows(node, slot)


def _stale(miss, slot, live, threshold):
    """Count one poll of a slot-keyed row and report whether it must go."""
    if live:
        miss.slot_seen, miss.slot_miss = slot, 0
        return False
    if threshold <= 0:
        return True
    if miss.slot_seen != slot:
        # A different number is a user edit, not evidence of a deleted bone.
        miss.slot_seen, miss.slot_miss = slot, 1
        return False
    miss.slot_miss += 1
    return miss.slot_miss >= threshold


def _prune_self_entries(node, _threshold):
    live = {body.body_id for body in node.physics_bodies if body.body_id and body.kind == "DYNAMIC"}
    dropped = False
    for row in reversed(range(len(node.physics_self_colliders))):
        if node.physics_self_colliders[row].body_id not in live:
            node.physics_self_colliders.remove(row)
            dropped = True
    if dropped:
        node.physics_self_index = _keep_index(node.physics_self_index, len(node.physics_self_colliders))
    return dropped


def _prune_rigs(node, threshold):
    dropped = False
    for index in reversed(range(len(node.rigs))):
        entry = node.rigs[index]
        if entry.armature is not None:
            entry.armature_miss = 0
            continue
        if threshold > 0:
            entry.armature_miss += 1
            if entry.armature_miss < threshold:
                continue
        # An export rejects a rig entry without an armature, so an entry whose
        # armature was deleted is dead weight that must not stay in the list.
        node.rigs.remove(index)
        dropped = True
    if dropped:
        node.rig_index = _keep_index(node.rig_index, len(node.rigs))
    return dropped


def _prune_bodies(node, sources, threshold):
    dropped = False
    for index in reversed(range(len(node.physics_bodies))):
        body = node.physics_bodies[index]
        if _stale(body, body.slot, body.slot in sources, threshold):
            _drop_body(node, index)
            dropped = True
    return dropped


def _prune_links(node, sources, threshold):
    dropped = False
    for index in reversed(range(len(node.physics_links))):
        link = node.physics_links[index]
        live = link.first in sources and link.second in sources
        if live:
            link.slots_miss = 0
            continue
        if threshold > 0:
            link.slots_miss += 1
            if link.slots_miss < threshold:
                continue
        node.physics_links.remove(index)
        dropped = True
    if dropped:
        node.physics_link_index = _keep_index(node.physics_link_index, len(node.physics_links))
    return dropped


def _prune_parent_links(node, sources, threshold):
    dropped = False
    for entry in _entries(node):
        armature = entry.armature
        if armature is None or armature.mode == "EDIT":
            continue
        bones = {
            int(bone.name) for bone in armature.data.bones
            if bone.name.isascii() and bone.name.isdigit()
        }
        for index in reversed(range(len(entry.parent_links))):
            link = entry.parent_links[index]
            # A self-reference means "keep the game's own matrix", so only the
            # child must survive; any other parent must still be a live slot.
            live = link.child_slot in bones and (
                link.parent_slot == link.child_slot or link.parent_slot in sources
            )
            if live:
                link.slots_miss = 0
                continue
            if threshold > 0:
                link.slots_miss += 1
                if link.slots_miss < threshold:
                    continue
            entry.parent_links.remove(index)
            dropped = True
        entry.parent_index = _keep_index(entry.parent_index, len(entry.parent_links))
    return dropped


def prune_node(node, sources=None, threshold=_MISS_LIMIT):
    """Remove the rows this node holds for bones that no longer exist.

    ``threshold`` counts polls before a row goes; ``0`` drops it immediately.
    """
    if not (node.rigs or node.physics_bodies or node.physics_links or node.physics_self_colliders
            or any(entry.parent_links for entry in _entries(node))):
        return False
    changed = _prune_rigs(node, threshold)
    changed = _prune_self_entries(node, threshold) or changed
    armatures = [entry.armature for entry in _entries(node) if entry.armature is not None]
    if any(armature.mode == "EDIT" for armature in armatures):
        return changed
    if sources is None:
        from .node_bone_physics import bone_sources

        scene = getattr(bpy.context, "scene", None)
        if scene is None:
            return changed
        sources = bone_sources(node, scene)
    changed = _prune_bodies(node, sources, threshold) or changed
    changed = _prune_links(node, sources, threshold) or changed
    return _prune_parent_links(node, sources, threshold) or changed


def prune_all(threshold=_MISS_LIMIT):
    """Return how many nodes lost at least one row."""
    try:
        nodes = list(_bone_matrix_nodes())
    except (AttributeError, ReferenceError):
        return 0
    count = 0
    for node in nodes:
        try:
            if prune_node(node, threshold=threshold):
                count += 1
        except (AttributeError, ReferenceError):
            continue
    return count


def _redraw_node_editors():
    windows = getattr(getattr(bpy.context, "window_manager", None), "windows", ())
    for window in windows:
        for area in getattr(window.screen, "areas", ()):
            if area.type == "NODE_EDITOR":
                area.tag_redraw()


def _poll():
    if prune_all():
        _redraw_node_editors()
    return _POLL_SECONDS


def register():
    global _timer
    if _timer is None or not bpy.app.timers.is_registered(_poll):
        _timer = bpy.app.timers.register(_poll, first_interval=_POLL_SECONDS, persistent=True)


def unregister():
    global _timer
    if _timer is not None and bpy.app.timers.is_registered(_poll):
        bpy.app.timers.unregister(_poll)
    _timer = None

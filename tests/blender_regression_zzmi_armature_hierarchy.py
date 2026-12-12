"""Blender --background --factory-startup --python-exit-code 1 --python this_file.py"""

import importlib
import sys
from pathlib import Path

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

rig = importlib.import_module(f"{ROOT.name}.common.zzmi_armature_reconstruction")


def part(centers, edges, *, unused=()):
    positions, ids, weights = [], [], []
    for slot, point in centers.items():
        positions.extend([point] * 20)
        ids.extend([(slot, slot)] * 20)
        weights.extend([(1., 0.)] * 20)
    for a, b in edges:
        positions.extend([(np.array(centers[a]) + centers[b]) / 2] * 4)
        ids.extend([(a, b)] * 4)
        weights.extend([(.5, .5)] * 4)
    return rig.WorkspacePart(
        "body", "body", np.array(positions), np.empty((0, 3), dtype=int),
        np.array(ids), np.array(weights),
        {slot: np.eye(3, 4) for slot in [*centers, *unused]}, max(centers),
    )


def parents_for(source):
    slots, heads, tails, parents, *_ = rig.reconstruct_bones([source])
    assert np.isfinite(heads).all() and np.isfinite(tails).all()
    assert np.all(np.linalg.norm(heads - tails, axis=1) > 0)
    assert sum(p is None for p in parents.values()) == 1
    for i in parents:
        visited = set()
        while i is not None:
            assert i not in visited
            visited.add(i)
            i = parents[i]
    return {slots[i]: slots[p] if p is not None else None for i, p in parents.items()}


def test_skirt_and_back_accessories_are_branches():
    source = part({
        10: (0, 0, .60), 20: (0, 0, .70), 30: (0, 0, .81),
        40: (0, 0, .90), 50: (0, 0, 1.),
        60: (0, .13, .65), 70: (0, .18, .55), 80: (0, -.10, .76),
        90: (.08, 0, 0), 91: (-.08, 0, 0),
    }, [(10, 20), (20, 30), (30, 40), (40, 50), (20, 60), (60, 70),
        (30, 80), (10, 90), (10, 91)], unused=(99,))
    parents = parents_for(source)
    assert parents[10] is None, parents
    assert [parents[i] for i in (20, 30, 40, 50)] == [10, 20, 30, 40]
    assert [parents[i] for i in (60, 70, 80)] == [20, 60, 30]
    assert 99 not in parents and 99 not in parents.values()

    armature = rig._create_armature(bpy.context, bpy.context.scene.collection, [source], ROOT, mirror_x=True)
    assert armature[rig.WORKSPACE_IMPORT_RIG_ROOT] == 10
    assert "99" not in armature.data.bones
    for slot, parent in parents.items():
        bone = armature.data.bones[str(slot)]
        assert (int(bone.parent.name) if bone.parent else None) == parent
        assert bone[rig.WORKSPACE_IMPORT_BONE_PARENT] == (parent if parent is not None else -1)


def test_folded_chain_does_not_take_a_spatial_shortcut():
    # The tip folds back next to the root. Only the next link shares its weights.
    source = part({
        0: (0, 0, .60), 1: (0, 0, 1.), 2: (.19, 0, 0), 3: (-.19, 0, 0),
        4: (.12, .05, .59), 5: (.19, .08, .43), 6: (.04, .01, .58),
    }, [(0, 1), (0, 2), (0, 3), (0, 4), (4, 5), (5, 6)])
    parents = parents_for(source)
    assert [parents[i] for i in (4, 5, 6)] == [0, 4, 5], parents


def test_taller_prop_and_isolated_center_slot_do_not_replace_the_pelvis():
    body = part({
        1: (0, 0, .57), 2: (0, 0, .69), 3: (0, 0, .80), 4: (0, 0, 1.),
        5: (-.25, 0, 0), 6: (.25, 0, 0), 7: (0, 0, .60),
    }, [(1, 2), (2, 3), (3, 4), (1, 5), (1, 6)])
    prop = part({11: (.60, 0, 0), 12: (.60, 0, 1.25)}, [(11, 12)])
    prop.draw_ib = "prop"
    for parts in ([body], [body, prop], [prop, body]):
        slots, _, _, parents, *_ = rig.reconstruct_bones(parts)
        assert parents[slots.index(1)] is None, parents
        assert [slots[parents[slots.index(i)]] for i in (2, 3, 4)] == [1, 2, 3]


def test_one_sided_helper_is_not_copied_to_the_other_arm():
    # The two wrists are a mirror pair. Only the positive side has a helper.
    centers = {
        0: (0, 0, .6), 1: (0, 0, .78), 2: (0, 0, 1.),
        3: (-.08, 0, 0), 4: (.08, 0, 0),
        5: (-.13, 0, .74), 6: (.13, 0, .74),
        7: (-.3, 0, .58), 8: (.3, 0, .58), 9: (.2, 0, .66),
    }
    source = part(centers, [(0, 1), (1, 2), (0, 3), (0, 4), (1, 5), (1, 6),
                            (5, 7), (6, 9), (9, 8)])
    parents = parents_for(source)
    assert parents[7] == 5 and parents[8] == 9 and parents[9] == 6, parents


def test_rigid_vertex_groups_follow_mesh_edges():
    source = part({
        0: (0, 0, .60), 1: (0, 0, 1.), 2: (-.19, 0, 0), 3: (.19, 0, 0),
        4: (.15, .05, .42), 5: (.04, .01, .58),
    }, [(0, 1), (0, 2), (0, 3)])
    # Three rigid groups meet at a seam. The endpoints are close in space,
    # but no triangle directly joins groups 0 and 5.
    source.triangles = np.array([[0, 1, 80], [80, 81, 100]])
    parents = parents_for(source)
    assert parents[4] == 0 and parents[5] == 4, parents


def test_ignore_unused_matrix_slots_but_keep_shared_and_tiny_influences():
    body = part({17: (0, 0, .6), 52: (0, 0, 1.), 31: (.1, 0, 0)},
                [(17, 52), (17, 31)], unused=(2, 43, 97))
    body.indices[:20, 1] = 97  # zero-weight padding above the last used slot
    detail = part({43: (.1, .1, .7)}, [])
    detail.draw_ib = "detail"
    detail.weights[:, 0] = 1e-7
    slots, *_ = rig.reconstruct_bones([body, detail])
    assert slots == [17, 31, 43, 52], slots


def strand_part(segments, edges):
    # Each segment describes the center and half-length vector of its weighted region.
    centers = {i: center for i, (center, _) in segments.items()}
    centers.update({101: (-.35, 0, .7), 102: (.35, 0, .7)})
    source = part(centers, [*edges, (0, 101), (0, 102)])
    for n, (_, axis) in enumerate(segments.values()):
        source.positions[n*20:(n+1)*20] += np.linspace(-1, 1, 20)[:, None] * axis
    return source


def test_skirt_panel_keeps_the_next_row_despite_sideways_weights():
    down = (0, 0, -.05)
    source = strand_part({
        0: ((0, 0, .60), (0, 0, 0)), 1: ((0, 0, 1.), down), 2: ((0, 0, 0), down),
        3: ((.08, .08, .55), down), 4: ((.08, .08, .45), down),
        5: ((.08, .08, .35), down), 6: ((.13, .08, .55), down),
        7: ((.13, .08, .45), down), 8: ((.13, .08, .35), down),
    }, [(0, 1), (0, 2), (0, 3), (3, 4), (4, 5), (0, 6), (6, 7), (7, 8)]
       + [(4, 7), (5, 8), (0, 6)] * 4)
    parents = parents_for(source)
    assert [parents[i] for i in (4, 5, 7, 8)] == [3, 4, 6, 7], parents


def test_hair_gap_prefers_the_end_of_its_strand_and_allows_a_bend():
    down = (0, 0, -.048)
    source = strand_part({
        0: ((0, 0, .6), (0, 0, 0)), 1: ((0, 0, 1.), down), 2: ((0, 0, 0), down),
        3: ((.08, .1, .89), down), 4: ((.08, .1, .79), down),
        5: ((.08, .1, .685), down), 6: ((.14, .1, .635), (.05, 0, 0)),
        7: ((.118, .1, .71), down),
    }, [(0, 1), (0, 2), (1, 3), (3, 4), (5, 6), (1, 7)])
    parents = parents_for(source)
    assert parents[5] == 4 and parents[6] == 5, parents
    slots, heads, tails, *_ = rig.reconstruct_bones([source])
    np.testing.assert_allclose(tails[slots.index(4)], heads[slots.index(5)])


def test_gap_between_nearby_decorations_does_not_latch_onto_the_thigh():
    source = strand_part({
        0: ((0, 0, .60), (0, 0, 0)), 1: ((0, 0, 1.), (0, 0, 0)),
        2: ((0, 0, 0), (0, 0, 0)), 3: ((.08, 0, .44), (0, 0, -.14)),
        4: ((.12, .01, .50), (0, 0, -.031)), 5: ((.12, .01, .432), (0, 0, -.03)),
    }, [(0, 1), (0, 2), (0, 3), (0, 4)])
    parents = parents_for(source)
    assert parents[5] == 4, parents


def test_padding_above_last_active_slot_survives_arm_analysis():
    centers = {0: (0., 0., .8)}
    for i in range(1, 6):
        centers[i] = (.05 * i, 0., .8)
        centers[i + 5] = (-.05 * i, 0., .8)
    source = part(centers, [], unused=(100,))
    source.indices[:, 1] = 100
    slots, masses, *_ = rig._add_evidence([source])
    assert slots == list(range(11)) and np.all(masses == 20)
    heads = np.array([centers[i] for i in slots])
    mirrors = {i: i + 5 for i in range(1, 6)}
    mirrors.update({b: a for a, b in mirrors.items()})
    assert rig._upper_arm_helpers([source], slots, heads, {}, [0, 1, 2, 3, 4, 5], mirrors, 1.) == {}


def test_seams_use_distinct_positions_in_one_skeleton_group():
    left = part({10: (0, 0, .5)}, [])
    right = part({20: (0, 0, .5)}, [])
    left.skeleton_group = right.skeleton_group = 3
    assert not list(rig.seam_contacts([left, right], [10, 20], 1.))
    left.positions[:2, 0] = right.positions[:2, 0] = [-.01, .01]
    assert list(rig.seam_contacts([left, right], [10, 20], 1.)) == [((0, 1), 3)]
    right.skeleton_group = 4
    assert not list(rig.seam_contacts([left, right], [10, 20], 1.))


def test_joint_drift_breaks_a_tie_without_treating_a_matrix_column_as_an_axis():
    source = part({1: (0, 0, .8), 2: (0, 0, .7), 3: (0, 0, .6)}, [])
    matrices = source.palette
    pivot = np.array([.1, 0., .65])
    rotation = np.array([[0., 0., 1.], [0., 1., 0.], [-1., 0., 0.]])
    matrices[2][:, :3] = rotation
    matrices[2][:, 3] = pivot - rotation @ pivot
    matrices[3][:, :3] = rotation
    slots, _, centers, *_ = rig._add_evidence([source])
    boxes = rig.BoneSupport.from_parts([source], slots, centers, 1.)
    cost = boxes.joint_factors(np.array([0, 0, 0]), np.array([0, 1, 2]), np.tile(pivot, (3, 1)))
    assert cost[1] < cost[0] == 1. < cost[2], cost


if __name__ == "__main__":
    test_skirt_and_back_accessories_are_branches()
    test_folded_chain_does_not_take_a_spatial_shortcut()
    test_taller_prop_and_isolated_center_slot_do_not_replace_the_pelvis()
    test_one_sided_helper_is_not_copied_to_the_other_arm()
    test_rigid_vertex_groups_follow_mesh_edges()
    test_ignore_unused_matrix_slots_but_keep_shared_and_tiny_influences()
    test_skirt_panel_keeps_the_next_row_despite_sideways_weights()
    test_hair_gap_prefers_the_end_of_its_strand_and_allows_a_bend()
    test_gap_between_nearby_decorations_does_not_latch_onto_the_thigh()
    test_padding_above_last_active_slot_survives_arm_analysis()
    test_seams_use_distinct_positions_in_one_skeleton_group()
    test_joint_drift_breaks_a_tie_without_treating_a_matrix_column_as_an_axis()
    print("ZZMI armature hierarchy passed")

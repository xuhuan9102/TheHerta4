import importlib.util
from pathlib import Path

import numpy as np
import pytest


SOURCE = Path(__file__).resolve().parents[1] / "common" / "zzmi_seam_shading.py"
SPEC = importlib.util.spec_from_file_location("zzmi_seam_shading", SOURCE)
seams = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seams)


def _split_surface():
    vertices = np.zeros(6, dtype=[
        ("POSITION", "<f4", 3), ("NORMAL", "<f4", 3), ("TANGENT", "<f4", 4),
        ("TEXCOORD", "<f4", 2), ("BLENDWEIGHTS", "<f4", 4), ("BLENDINDICES", "<u4", 4),
    ])
    vertices["POSITION"] = [
        (0, 0, 0), (1, 0, 0), (0, 1, 0),
        (1, 0, 0), (0, 0, 0), (1, -1, 0),
    ]
    vertices["TEXCOORD"] = vertices["POSITION"][:, :2]
    vertices["NORMAL"][:3] = (0, 0, 1)
    vertices["NORMAL"][3:] = (0.12, 0, np.sqrt(1 - 0.12**2))
    vertices["TANGENT"][:3] = (1, 0, 0, 1)
    vertices["TANGENT"][3:] = (np.sqrt(1 - 0.12**2), 0, -0.12, 1)
    vertices["BLENDWEIGHTS"][:, 0] = 1
    indices = np.arange(6)
    ranges = [
        {"loop_start": 0, "loop_count": 3, "reused": False},
        {"loop_start": 3, "loop_count": 3, "reused": False},
        {"loop_start": 3, "loop_count": 3, "reused": True},
    ]
    return vertices, indices, ranges


def test_exact_seam_shares_frames_without_changing_topology():
    vertices, indices, ranges = _split_surface()
    before = vertices.copy()

    assert seams.align_exact_seam_frames(vertices, indices, ranges) == 4
    np.testing.assert_array_equal(vertices["NORMAL"][[0, 1]], vertices["NORMAL"][[4, 3]])
    np.testing.assert_array_equal(vertices["TANGENT"][[0, 1]], vertices["TANGENT"][[4, 3]])
    np.testing.assert_allclose(np.linalg.norm(vertices["NORMAL"], axis=-1), 1)
    np.testing.assert_allclose(
        (vertices["NORMAL"] * vertices["TANGENT"][:, :3]).sum(axis=-1), 0, atol=1e-7)
    np.testing.assert_array_equal(vertices[[2, 5]], before[[2, 5]])
    for field in ("POSITION", "TEXCOORD", "BLENDINDICES", "BLENDWEIGHTS"):
        np.testing.assert_array_equal(vertices[field], before[field])
    np.testing.assert_array_equal(indices, np.arange(6))
    assert seams.align_exact_seam_frames(vertices, indices, ranges) == 0


@pytest.mark.parametrize("second_tangent, aligned", [((1, 0.05, 0), True), ((0, 1, 0), False)])
def test_uv_split_shares_only_compatible_tangent_frames(second_tangent, aligned):
    example, _, _ = _split_surface()
    vertices = np.zeros(12, dtype=example.dtype)
    vertices["POSITION"] = [
        (0, 0, 0), (1, 0, 0), (0.5, 1, 0),
        (0, 0, 0), (0, -1, 0), (-1, -0.5, 0),
        (1, 0, 0), (0, 0, 0), (0.5, -1, 0),
        (0, -1, 0), (0, 0, 0), (1, -0.5, 0),
    ]
    vertices["TEXCOORD"] = vertices["POSITION"][:, :2]
    vertices["TEXCOORD"][[3, 4, 5, 9, 10, 11]] += 0.25
    vertices["NORMAL"] = (0, 0, 1)
    vertices["TANGENT"] = (1, 0, 0, 1)
    vertices["TANGENT"][[3, 4, 5, 9, 10, 11], :3] = second_tangent
    ranges = [
        {"loop_start": 0, "loop_count": 6, "reused": False},
        {"loop_start": 6, "loop_count": 6, "reused": False},
    ]
    old_uvs = vertices["TEXCOORD"].copy()

    seams.align_exact_seam_frames(vertices, np.arange(12), ranges)

    np.testing.assert_array_equal(vertices["TANGENT"][0], vertices["TANGENT"][7])
    np.testing.assert_array_equal(vertices["TANGENT"][3], vertices["TANGENT"][10])
    assert np.array_equal(vertices["TANGENT"][0], vertices["TANGENT"][3]) == aligned
    np.testing.assert_array_equal(vertices["TEXCOORD"], old_uvs)


@pytest.mark.parametrize("difference", ["position", "uv", "skin", "handedness", "face_direction", "same_winding"])
def test_unrelated_boundaries_keep_their_frames(difference):
    vertices, indices, ranges = _split_surface()
    if difference == "position":
        vertices["POSITION"][3:, 2] = 1e-7
    elif difference == "uv":
        vertices["TEXCOORD"][3:] += 0.125
    elif difference == "skin":
        vertices["BLENDINDICES"][3:, 0] = 1
    elif difference == "handedness":
        vertices["TANGENT"][3:, 3] = -1
    elif difference == "face_direction":
        vertices["NORMAL"][3:] *= -1
    elif difference == "same_winding":
        indices[-2:] = indices[-1:-3:-1]
    before = vertices.copy()

    assert seams.align_exact_seam_frames(vertices, indices, ranges) == 0
    np.testing.assert_array_equal(vertices, before)

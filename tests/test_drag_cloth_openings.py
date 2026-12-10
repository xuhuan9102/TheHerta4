"""A closed accessory island must not be mistaken for a garment opening."""

import importlib.util
from pathlib import Path
import unittest

import numpy as np

path = Path(__file__).resolve().parents[1] / "blueprint/drag_cloth_geometry.py"
spec = importlib.util.spec_from_file_location("drag_cloth_geometry_openings", path)
geometry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(geometry)


def tube(radius=0.1, height=0.4, segments=24):
    angles = np.linspace(0, 2 * np.pi, segments, endpoint=False)
    ring = np.c_[np.cos(angles) * radius, np.sin(angles) * radius]
    vertices = np.vstack(
        [
            np.c_[ring, np.zeros(segments)],
            np.c_[ring, np.full(segments, height)],
        ]
    )
    faces = []
    for i in range(segments):
        j = (i + 1) % segments
        faces.append([i, j, segments + j])
        faces.append([i, segments + j, segments + i])
    return vertices.astype(float), np.array(faces)


def box(center=(0.0, 0.0, 0.0), size=0.03):
    half = size / 2
    vertices = np.array(
        [
            [-half, -half, -half],
            [half, -half, -half],
            [half, half, -half],
            [-half, half, -half],
            [-half, -half, half],
            [half, -half, half],
            [half, half, half],
            [-half, half, half],
        ]
    ) + np.asarray(center, float)
    faces = np.array(
        [
            [0, 2, 1],
            [0, 3, 2],
            [4, 5, 6],
            [4, 6, 7],
            [0, 1, 5],
            [0, 5, 4],
            [1, 2, 6],
            [1, 6, 5],
            [2, 3, 7],
            [2, 7, 6],
            [3, 0, 4],
            [3, 4, 7],
        ]
    )
    return vertices, faces


class ClosedIslandTests(unittest.TestCase):
    def setUp(self):
        self.garment, self.garment_faces = tube()
        self.body, self.body_faces = tube(radius=0.085)
        self.block, self.block_faces = box(center=(0.0, 0.0, 0.4))
        self.body_start = len(self.garment)
        self.block_start = self.body_start + len(self.body)

    def scene(self):
        positions = np.vstack([self.garment, self.body, self.block])
        normals = np.tile(np.array([0.0, 0.0, 1.0]), (len(positions), 1))
        cloth_faces = np.vstack(
            [self.garment_faces, self.block_faces + self.block_start]
        )
        body_faces = self.body_faces + self.body_start
        mask = np.zeros(len(positions), bool)
        mask[: self.body_start] = True
        mask[self.block_start :] = True
        start = np.array([0.0, 0.0, 0.43])
        path = np.stack([start, start - np.array([0.0, 0.0, 0.06])])
        return positions, normals, cloth_faces, body_faces, mask, path

    def test_closed_island_never_receives_the_manual_path(self):
        positions, _, cloth_faces, _, mask, path = self.scene()
        components = [
            component
            for component in geometry._components(cloth_faces, len(positions))
            if len(component) >= 3
        ]
        sizes = [len(component) for component in components]
        self.assertEqual(sorted(sizes), [8, 48])

        assigned = geometry._assign_manual_paths(
            positions, cloth_faces, components, components, [(1, mask, path)]
        )

        for component, paths in zip(components, assigned):
            if len(component) == 8:
                self.assertEqual(paths, [], "封闭块不能被穿脱箭头抓取")
            else:
                self.assertEqual(len(paths), 1)

    def test_garment_of_only_closed_islands_reports_closed_mesh(self):
        positions = np.vstack([self.body, self.block])
        normals = np.tile(np.array([0.0, 0.0, 1.0]), (len(positions), 1))
        cloth_faces = self.block_faces + len(self.body)

        with self.assertRaises(ValueError) as caught:
            geometry.bake_garments(
                positions,
                normals,
                cloth_faces,
                self.body_faces,
                runtime_count=len(positions),
                budget=2450,
                up_axis="AUTO",
                automatic_rows=np.zeros(len(positions), bool),
            )

        self.assertIn("封闭网格", str(caught.exception))
        self.assertNotIn("未识别到衣物开口", str(caught.exception))


if __name__ == "__main__":
    unittest.main()

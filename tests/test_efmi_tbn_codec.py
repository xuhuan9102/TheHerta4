"""Round trips against Endfield VS equations, independent of the codec decoder."""
import importlib.util
from pathlib import Path
import unittest
import numpy as np

spec = importlib.util.spec_from_file_location('efmi_tbn_test_codec', Path(__file__).resolve().parents[1] / 'utils/tbn_codec.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
Codec = module.TBNCodec

def unit(v):
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-12)

def shader_decode(packed):
    fields = np.stack([packed & 1023, (packed >> 10) & 1023, (packed >> 20) & 1023], axis=1).astype(np.int32)
    fields = np.where(fields >= 512, fields - 1024, fields) / 511.
    x, y, angle = fields.T
    z = 1 - abs(x) - abs(y)
    n = unit(np.stack([np.where(z < 0, (1-abs(y))*np.where(x >= 0, 1, -1), x),
                       np.where(z < 0, (1-abs(x))*np.where(y >= 0, 1, -1), y), z], axis=1))
    reference = unit(n[:, [1,2,0]] - n[:, [2,0,1]])
    perpendicular = unit(np.cross(reference, n))
    u = 1 - 2 * abs(angle)
    v = np.where(angle >= 0, 1, -1) * (1 - abs(u))
    tangent = unit(reference*u[:,None] + perpendicular*v[:,None])
    return n, tangent, np.where(packed >> 31, 1, -1)

class EFMITBNCodecTests(unittest.TestCase):
    def assert_roundtrip(self, normals, tangents, signs):
        packed = Codec.encode_tbn_data(normals, tangents, signs)
        n, t, s = shader_decode(packed)
        np.testing.assert_allclose(n, normals, atol=.005)
        np.testing.assert_allclose(t, tangents, atol=.01)
        np.testing.assert_array_equal(s, signs)
        np.testing.assert_allclose(Codec.decode_tbn_data(packed), n, atol=1e-6)

    def test_axial_normals_and_diamond_tangent_quadrants(self):
        normals = np.repeat(np.array([[0.,0,1], [0,0,-1], [0,.6,-.8], [.6,0,-.8]]), 4, axis=0)
        ref = unit(np.cross(normals, np.tile([0.,1,0], (len(normals),1))))
        other = np.cross(normals, ref)
        angles = np.tile(np.arange(4)*np.pi/2, 4)
        tangents = ref*np.cos(angles[:,None]) + other*np.sin(angles[:,None])
        self.assert_roundtrip(normals, tangents, np.tile([-1.,1], 8))

    def test_random_orthonormal_frames(self):
        rng = np.random.default_rng(741)
        normals = unit(rng.normal(size=(5000,3)))
        tangents = rng.normal(size=normals.shape)
        tangents = unit(tangents - (tangents*normals).sum(1)[:,None]*normals)
        self.assert_roundtrip(normals, tangents, rng.choice([-1.,1.], len(normals)))

    def test_invalid_surface_data_is_rejected_before_packing(self):
        for normal in ([0.,0,0], [np.nan,0,1], [np.inf,0,1]):
            with self.assertRaises(ValueError):
                Codec.encode_tbn_data(np.array([normal]), np.array([[1.,0,0]]), np.ones(1))

    def test_oct_decoder_does_not_modify_callers_input(self):
        xy = np.array([[1.,1.], [0.,-.75]], dtype=np.float32)
        original = xy.copy()
        Codec.oct_decode_vector(xy)
        np.testing.assert_array_equal(xy, original)

    def test_efmi_wrapper_preserves_flip_options_without_mutating_input(self):
        n = np.array([[0., 0., -1.]])
        t = np.array([[1., 0., 0.]])
        s = np.array([1.])
        for flip_v in (False, True):
            for flip_sign in (False, True):
                packed = Codec.encode_efmi_tools_r32_uint_from_tbn(n, t, s, flip_v, flip_sign)
                actual_n, actual_t, actual_s = shader_decode(packed)
                np.testing.assert_allclose(actual_n, n, atol=.005)
                np.testing.assert_allclose(actual_t, -t if flip_v else t, atol=.01)
                np.testing.assert_array_equal(actual_s, -s if flip_sign else s)
        np.testing.assert_array_equal(t, [[1., 0., 0.]])
        np.testing.assert_array_equal(s, [1.])

    def test_invalid_tangents_signs_and_lengths_are_rejected(self):
        for tangent, sign in (([0., 0., 0.], 1.), ([0., 0., 1.], 1.),
                              ([np.nan, 0., 0.], 1.), ([1., 0., 0.], 0.)):
            with self.assertRaises(ValueError):
                Codec.encode_tbn_data(np.array([[0., 0., 1.]]), np.array([tangent]), np.array([sign]))
        with self.assertRaises(ValueError):
            Codec.encode_tbn_data(np.zeros((2, 3)), np.ones((1, 3)), np.ones(2))

if __name__ == '__main__':
    unittest.main()

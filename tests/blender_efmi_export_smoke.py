"""Run: blender --background --factory-startup --python-exit-code 1 --python <this file>.

Uses actual Blender mesh join/evaluation and production packed export functions.
Only unrelated addon imports are stubbed by the existing unit-test fixture.
"""
from pathlib import Path
import sys
import types
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
real_bpy = bpy
from tests import test_obj_buffer_helper_color as fixture
from tests.test_efmi_tbn_codec import Codec, shader_decode
sys.modules['bpy'] = real_bpy
fixture.obj_buffer_helper_module.bpy = real_bpy
fixture.obj_buffer_helper_module.TBNCodec = Codec
fixture.obj_buffer_helper_module.GlobalConfig.logic_name = 'EFMI'

bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)

def triangle(name, points, imported=False):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], [(0, 1, 2)])
    mesh.uv_layers.new(name='TEXCOORD.xy')
    for loop, uv in zip(mesh.uv_layers.active.data, ((0, 0), (1, 0), (0, 1))):
        loop.uv = uv
    if imported:
        attr = mesh.attributes.new('3DMigoto_NORMAL_XYZ', 'FLOAT_VECTOR', 'POINT')
        for item in attr.data:
            item.vector = (0, 0, 1)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj

original = triangle('original', [(0,0,0), (1,0,0), (0,1,0)], True)
custom = triangle('custom', [(2,0,0), (2,0,1), (3,0,0)])
negative = triangle('negative', [(4,0,0), (4,1,0), (5,0,0)])
for obj in (original, custom, negative):
    obj.select_set(True)
bpy.context.view_layer.objects.active = original
bpy.ops.object.join()
mesh = original.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
mesh.calc_tangents(uvmap='TEXCOORD.xy')
count = len(mesh.loops)
attr = np.empty((len(mesh.vertices), 3), dtype=np.float32)
mesh.attributes['3DMigoto_NORMAL_XYZ'].data.foreach_get('vector', attr.ravel())
assert np.count_nonzero(np.all(attr == 0, axis=1)) == 6, 'join must reproduce missing attributes'
expected_n = np.empty((count, 3), dtype=np.float32)
expected_t = np.empty((count, 3), dtype=np.float32)
expected_s = np.empty(count, dtype=np.float32)
mesh.corner_normals.foreach_get('vector', expected_n.ravel())
mesh.loops.foreach_get('tangent', expected_t.ravel())
mesh.loops.foreach_get('bitangent_sign', expected_s)
element = types.SimpleNamespace(Format='R32_UINT')
for route in ('NORMAL', 'ENCODEDDATA'):
    if route == 'NORMAL':
        packed = fixture.ObjBufferHelper._parse_normal(mesh.loops, count, element, mesh=mesh)
    else:
        packed = fixture.ObjBufferHelper._parse_encodeddata(mesh.loops, count, element)
    n, t, s = shader_decode(packed.reshape(-1))
    np.testing.assert_allclose(n, expected_n, atol=.005)
    np.testing.assert_allclose(t, -expected_t, atol=.01)
    np.testing.assert_array_equal(s, -expected_s)
    assert len(np.unique(packed)) >= 3
    print(f'PASS {route}: {count} corners, imported + missing attributes, shader TBN roundtrip')
print('PASS Blender EFMI joined-mesh export smoke')

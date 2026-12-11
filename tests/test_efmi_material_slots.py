"""EFMI material overrides must respect the selected semantic slot runtime."""
from collections import OrderedDict
import tempfile
import unittest
from tests import test_node_postprocess_material_htmi as fixture


class EFMISelectedSlotTests(unittest.TestCase):
    def setUp(self):
        fixture._fake_bpy.data.objects.clear()
        fixture.node_postprocess_material.clear_name_mapping_cache()
        fixture._rabbitfx_slot_state['value'] = True
        fixture._efmittl_slot_state['value'] = False
        fixture.node_postprocess_material.GlobalConfig.logic_name = 'EFMI'

    def test_workspace_native_slots_follow_rabbit_selection_and_restore_before_neck(self):
        with tempfile.TemporaryDirectory() as directory:
            name = 'LOD0.241deac5-12-56.Body'
            roles = ('DiffuseMap', 'LightMap', 'NormalMap')
            obj = fixture._FakeObject(name, {
                'ps-t' + str(i): {'mark_name': role, 'mark_slot': 'ps-t' + str(i)}
                for i, role in zip((0, 1, 15), roles)
            }, [(role + '_Body', fixture._write_png(directory, role + '.png')) for role in roles])
            fixture._fake_bpy.data.objects[name] = obj
            section = '[CommandList_Draw_LOD0.241deac5_12_56]'
            draw = 'drawindexedinstanced = 12,INSTANCE_COUNT,34,0,FIRST_INSTANCE'
            neck = '; [mesh:OriginalNeck]'
            sections = OrderedDict([(section, [
                r'Resource\RabbitFx\Diffuse = ref Resource_Original',
                r'run = CommandList\RabbitFx\SetTextures',
                'if $enabled', '; [mesh:' + name + ']', 'if $variant', draw,
                'endif', 'endif', neck, 'drawindexed = 3,0,0',
            ]), ('_config_path', directory)])
            node = fixture._ttl_node()
            fixture._run_process(node, sections, section)
            first = list(sections[section])
            fixture._run_process(node, sections, section)
            self.assertEqual(sections[section], first, 'reprocessing must not duplicate snapshots')
            body = sections[section]
            bind = body[body.index('; [mesh:' + name + ']') + 1:body.index(draw)]
            restore = body[body.index(draw) + 1:body.index(neck)]
            self.assertEqual(restore[0], 'endif', 'restore must follow the mesh-internal condition')
            self.assertEqual(restore[-1], 'endif', 'restore must stay inside the outer visibility condition')
            self.assertIn(r'Resource\RabbitFx\Diffuse = ref Resource_DiffuseMap_Body', bind)
            self.assertIn(r'Resource\RabbitFx\LightMap = ref Resource_LightMap_Body', bind)
            self.assertIn(r'Resource\RabbitFx\NormalMap = ref Resource_NormalMap_Body', bind)
            self.assertEqual(sum('SetTextures' in line for line in bind), 1)
            self.assertFalse(any(line.strip().startswith(('ps-t0 =', 'ps-t1 =', 'ps-t15 =')) for line in bind))
            for slot in (70, 71, 72):
                self.assertTrue(any(line.endswith('= ref ps-t' + str(slot)) for line in bind))
                self.assertTrue(any(line.startswith('ps-t' + str(slot) + ' = ref Resource') for line in restore))
            self.assertEqual(sum('= ref ResourceEFMIMaterialSaved_' in line for line in restore), 6)


if __name__ == '__main__':
    unittest.main()

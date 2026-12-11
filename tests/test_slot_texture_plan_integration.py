"""Exercise the real Slot copier/planner contract, not just manual aliases."""
from pathlib import Path
import tempfile
import sys
import types
import unittest
from unittest import mock
from tests import test_shader_replace_export_paths as fixture


class SlotTexturePlanIntegrationTests(unittest.TestCase):
    def test_slot_helper_retargets_previously_emitted_filenames_after_dedup(self):
        host = fixture.ShaderReplaceExportPathTests()
        host.setUp()
        package = types.ModuleType(f'{host.pkg}.toolkit')
        package.__path__ = [str(Path(__file__).resolve().parents[1] / 'toolkit')]
        sys.modules[package.__name__] = package
        fixture._load_module(f'{host.pkg}.common.texture_dedup', 'common/texture_dedup.py')
        planner = fixture._load_module(f'{host.pkg}.common.texture_export_plan', 'common/texture_export_plan.py')
        helper = host.actual_m_ini_module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.dds'
            source.write_bytes(b'identical texture fixture')
            textures = root / 'Textures'
            textures.mkdir()
            infos = [types.SimpleNamespace(mark_type='Slot', mark_filename=name)
                     for name in ('lod1.dds', 'lod0.dds')]
            model = types.SimpleNamespace(
                draw_ib='test', submesh_model_list=[types.SimpleNamespace(unique_str='part')],
                get_submesh_texture_markup_info_list=lambda _: infos,
                get_submesh_part_name=lambda _: 'part',
            )
            ini = root / 'mod.ini'
            ini.write_text('[Resource_original]\nfilename = Textures/lod1.dds\n'
                           '[Resource_neck]\nfilename = Textures/lod0.dds\n', encoding='utf8')
            planner.TextureExportPlan.configure(True, mod_export_path=directory)
            try:
                with mock.patch.object(helper.GlobalProterties, 'forbid_auto_texture_ini', return_value=False), \
                     mock.patch.object(helper.GlobalConfig, 'path_generatemod_texture_folder',
                                       create=True, return_value=str(textures) + '/'), \
                     mock.patch.object(helper.M_IniHelper, '_get_slot_texture_source_path', return_value=str(source)):
                    helper.M_IniHelper.move_slot_style_textures(model)
                planner.TextureExportPlan.finalize(directory)
                self.assertEqual(ini.read_text(encoding='utf8').count('Textures/lod1.dds'), 2)
                self.assertEqual([p.name for p in textures.iterdir()], ['lod1.dds'])
            finally:
                planner.TextureExportPlan.reset()


if __name__ == '__main__':
    unittest.main()

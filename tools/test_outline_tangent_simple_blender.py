"""Verification tests for the simplified Outline & TANGENT Recalc node,
updated 4-game algorithms, built-in SRMI/ZZMI defaults, and legacy recalc removal.

Run via Blender:
    blender --background --factory-startup --python tools/test_outline_tangent_simple_blender.py
"""

import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import numpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
addon.register()

from MIMIBlender.blueprint import blueprint_node_menu as menu
from MIMIBlender.blueprint import blueprint_node_obj
from MIMIBlender.blueprint import blueprint_node_outline_tangent as node_mod
from MIMIBlender.blueprint import outline_tangent_policy as policy
from MIMIBlender.blueprint.blueprint_export_helper import BlueprintExportHelper
from MIMIBlender.blueprint.blueprint_node_base import MIMIBlueprintTree
from MIMIBlender.common.global_config import GlobalConfig, LogicName
from MIMIBlender.common.obj_buffer_helper import ObjBufferHelper
from MIMIBlender.model.blueprint_model import BluePrintModel
from MIMIBlender.utils import himi_tangent, srmi_tangent, tangent_weld
from MIMIBlender.utils.outline_utils import rebuild_himi_preset, rebuild_outline


def category_dtype(d3d11_game_type, category):
    total = d3d11_game_type.get_total_structured_dtype()
    names = {name for name in d3d11_game_type.OrderedFullElementList
             if d3d11_game_type.ElementNameD3D11ElementDict[name].Category == category}
    return numpy.dtype([entry for entry in total.descr if entry[0] in names])


class _FakeOperatorCall:
    def __init__(self):
        self.assigned = {}

    def __setattr__(self, key, value):
        if key == 'assigned':
            super().__setattr__(key, value)
        else:
            self.assigned[key] = value


class _FakeLayout:
    def __init__(self):
        self.calls = []
        self.entries = []
        self.enabled = True

    def row(self, align=False):
        return self

    def column(self, align=False):
        return self

    def box(self):
        return self

    def label(self, text='', icon='NONE'):
        self.calls.append(('label', str(text)))

    def prop(self, data, prop_name, text=None, emboss=True, icon='NONE', toggle=False):
        self.calls.append(('prop', prop_name))

    def prop_search(self, data, prop_name, search_data, search_prop, text='', icon='NONE'):
        self.calls.append(('prop_search', prop_name))

    def operator(self, bl_idname, text='', icon='NONE'):
        self.calls.append(('operator', bl_idname))
        op = _FakeOperatorCall()
        self.entries.append(op)
        return op

    def template_list(self, listtype_name, list_id, dataptr, propname, active_dataptr, active_propname, rows=5):
        self.calls.append(('template_list', listtype_name))

    def menu(self, bl_idname, text='', icon='NONE'):
        self.calls.append(('menu', bl_idname))

    def separator(self):
        self.calls.append(('separator', ''))


DTYPE = numpy.dtype([
    ('POSITION', 'f4', 3),
    ('NORMAL', 'f4', 3),
    ('TANGENT', 'f4', 4),
    ('TEXCOORD', 'f4', 2),
    ('TEXCOORD1', 'f4', 2),
    ('COLOR', 'u1', 4),
])


def make_quad_buffer():
    # Saddle quad (two triangles) in f32
    pos = numpy.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.2],
        [1.0, 1.0, 0.0],
        [0.0, 1.0, 0.25],
    ], dtype=numpy.float32)
    nrm = numpy.array([
        [0.0, 0.0, 1.0],
        [0.1, 0.0, 0.99],
        [0.0, 0.1, 0.99],
        [-0.1, 0.0, 0.99],
    ], dtype=numpy.float32)
    uv = numpy.array([
        [0.0, 0.0],
        [1.0, 0.0],
        [1.0, 1.0],
        [0.0, 1.0],
    ], dtype=numpy.float32)
    tris = numpy.array([[0, 1, 2], [0, 2, 3]], dtype=numpy.int64)
    vb = numpy.zeros(4, dtype=DTYPE)
    vb['POSITION'] = pos
    vb['NORMAL'] = nrm
    vb['TANGENT'] = (1.0, 0.0, 0.0, -1.0)
    vb['TEXCOORD'] = uv
    vb['TEXCOORD1'] = (0.0, 0.0)
    vb['COLOR'] = (10, 20, 30, 177)
    return vb, tris


class SimplifiedNodeAndExportTests(unittest.TestCase):
    def setUp(self):
        self.previous_logic = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous_logic)
        self.tree = bpy.data.node_groups.new('simple_recalc_tree', MIMIBlueprintTree.bl_idname)
        self.addCleanup(bpy.data.node_groups.remove, self.tree)
        self.node = self.tree.nodes.new(policy.NODE_ID)

    def test_legacy_recalc_operators_and_props_are_removed(self):
        self.assertFalse(hasattr(bpy.types, 'MIMI_OT_recalculate_tangent_arithmetic_average_normal'))
        self.assertFalse(hasattr(bpy.types, 'MIMI_OT_recalculate_color_arithmetic_average_normal'))
        with self.assertRaises(AttributeError):
            bpy.ops.mimi.recalculate_tangent_arithmetic_average_normal.poll()
        with self.assertRaises(AttributeError):
            bpy.ops.mimi.recalculate_color_arithmetic_average_normal.poll()
        self.assertFalse(hasattr(bpy.types, 'MIMI_MT_tangent_recalc'))
        props = bpy.context.scene.mimi_global_properties
        self.assertFalse(hasattr(props, 'recalculate_tangent'))
        self.assertFalse(hasattr(props, 'recalculate_color'))
        out = self.tree.nodes.new('MIMINode_Result_Output')
        self.assertFalse(hasattr(out, 'outline_mode'))
        self.assertFalse(hasattr(out, 'outline_himi_target'))
        # Result output draw_buttons should not fail and should not show outline_settings_open
        for preset in (LogicName.GIMI, LogicName.HIMI, LogicName.SRMI, LogicName.ZZMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            out.draw_buttons(bpy.context, layout)
            prop_names = [name for kind, name in layout.calls if kind == 'prop']
            self.assertNotIn('recalculate_tangent', prop_names)
            self.assertNotIn('recalculate_color', prop_names)
            self.assertNotIn('outline_settings_open', prop_names)

    def test_fill_select_all_and_batch_mode_operators(self):
        names = ['LOD0.12345678-0.Hair', 'LOD0.12345678-1.Body']
        GlobalConfig.logic_name = LogicName.GIMI
        with patch.object(BlueprintExportHelper, 'get_tree_submesh_names', return_value=names):
            res = bpy.ops.mimi.outline_tangent_fill_rows(
                tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(res, {'FINISHED'})
        self.assertEqual([r.submesh_name for r in self.node.rows], names)
        self.assertTrue(all(r.enabled for r in self.node.rows))
        self.assertEqual(self.node.rows[0].gimi_mode, policy.GIMI_HAIR)
        self.assertEqual(self.node.rows[1].gimi_mode, policy.GIMI_BODY)

        # Deselect all -> only one checked -> batch set HIMI_1_0 affects only checked rows
        bpy.ops.mimi.outline_tangent_select_all(
            tree_name=self.tree.name, node_name=self.node.name, select=False)
        self.assertTrue(all(not r.enabled for r in self.node.rows))
        self.node.rows[1].enabled = True
        bpy.ops.mimi.outline_tangent_batch_mode(
            tree_name=self.tree.name, node_name=self.node.name, mode=policy.HIMI_1_0)
        self.assertEqual(self.node.rows[0].himi_mode, policy.HIMI_2_0)
        self.assertEqual(self.node.rows[1].himi_mode, policy.HIMI_1_0)

    def test_ui_draws_for_all_four_presets(self):
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        for preset in (LogicName.GIMI, LogicName.HIMI):
            GlobalConfig.logic_name = preset
            list_layout = _FakeLayout()
            node_mod.MIMI_UL_OutlineTangentRows.draw_item(
                SimpleNamespace(layout_type='DEFAULT'), bpy.context, list_layout,
                self.node, row, 0, self.node, 'rows')
            expected_prop = 'himi_mode' if preset == LogicName.HIMI else 'gimi_mode'
            self.assertIn(('prop', expected_prop), list_layout.calls)
            layout = _FakeLayout()
            self.node.draw_buttons(bpy.context, layout)
            self.assertIn(('template_list', node_mod.MIMI_UL_OutlineTangentRows.bl_idname), layout.calls)

        for preset in (LogicName.SRMI, LogicName.ZZMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            self.node.draw_buttons(bpy.context, layout)
            self.assertTrue(any(kind == 'label' for kind, _ in layout.calls))

    def test_himi_three_presets_and_checked_uncheck_behavior(self):
        vb, tris = make_quad_buffer()
        ib = tris.reshape(-1)
        pos = vb['POSITION'].astype(numpy.float64)
        nrm = vb['NORMAL'].astype(numpy.float64)
        uv = vb['TEXCOORD'].astype(numpy.float64)
        smooth_ref = himi_tangent.smooth_outline_normal(pos, tris, uv)
        tan_ref = himi_tangent.tangents_part2(pos, nrm, uv, tris)

        # 1. HIMI_1_0 writes smooth outline normal to TANGENT, leaves COLOR untouched
        r10 = rebuild_himi_preset(vb, ib, himi_tangent.PRESET_1_0)
        numpy.testing.assert_allclose(r10['TANGENT'][:, :3], smooth_ref, atol=1e-6)
        numpy.testing.assert_array_equal(r10['TANGENT'][:, 3], -1.0)
        self.assertEqual(r10['COLOR'].tobytes(), vb['COLOR'].tobytes())

        # 2. HIMI_2_0 writes Unity PART2 real tangent to TANGENT + smooth normal to COLOR.rgb (preserves Alpha!)
        r20 = rebuild_himi_preset(vb, ib, himi_tangent.PRESET_2_0)
        numpy.testing.assert_allclose(r20['TANGENT'][:, :3], tan_ref[:, :3], atol=1e-6)
        numpy.testing.assert_array_equal(r20['TANGENT'][:, 3], tan_ref[:, 3])
        expected_rgb = numpy.rint(numpy.clip(smooth_ref * 0.5 + 0.5, 0.0, 1.0) * 255.0).astype(numpy.uint8)
        numpy.testing.assert_array_equal(r20['COLOR'][:, :3], expected_rgb)
        numpy.testing.assert_array_equal(r20['COLOR'][:, 3], vb['COLOR'][:, 3])

        # 3. HIMI_2_0 without COLOR field or with skip_color=True (morph) still succeeds
        no_col_dtype = numpy.dtype([f for f in DTYPE.descr if f[0] != 'COLOR'])
        vb_nocol = numpy.zeros(len(vb), dtype=no_col_dtype)
        for name in no_col_dtype.names:
            vb_nocol[name] = vb[name]
        r20_nocol = rebuild_himi_preset(vb_nocol, ib, himi_tangent.PRESET_2_0)
        numpy.testing.assert_allclose(r20_nocol['TANGENT'][:, :3], tan_ref[:, :3], atol=1e-6)
        r20_morph = rebuild_himi_preset(vb, ib, himi_tangent.PRESET_2_0, {'skip_color': True})
        self.assertEqual(r20_morph['COLOR'].tobytes(), vb['COLOR'].tobytes())

        # 4. HIMI_2_0_TANGENT_ONLY writes PART2 TANGENT and leaves COLOR untouched
        r20_t = rebuild_himi_preset(vb, ib, himi_tangent.PRESET_2_0_TANGENT_ONLY)
        numpy.testing.assert_allclose(r20_t['TANGENT'][:, :3], tan_ref[:, :3], atol=1e-6)
        self.assertEqual(r20_t['COLOR'].tobytes(), vb['COLOR'].tobytes())

        # 5. Unchecked row in blueprint resolves to {} (does not modify buffer)
        GlobalConfig.logic_name = LogicName.HIMI
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        row.enabled = False
        row.himi_mode = policy.HIMI_2_0
        self.assertEqual(policy.resolve_options('LOD0.12345678-0', '', [], [self.node], 'HIMI'), {})

    def test_srmi_builtin_default_without_any_node(self):
        from MIMIBlender.model.draw_call_model import DrawCallModel
        from MIMIBlender.model.submesh_model import SubMeshModel

        GlobalConfig.logic_name = LogicName.SRMI
        # Even with zero blueprint nodes, resolve_options returns AUTO
        opts = policy.resolve_options('LOD0.12345678-0', '', ['Body'], [], 'SRMI')
        self.assertEqual(opts['policy'], srmi_tangent.POLICY_AUTO)

        vb, tris = make_quad_buffer()
        mesh = bpy.data.meshes.new('srmi_builtin_mesh')
        mesh.from_pydata(vb['POSITION'].tolist(), [], tris.tolist())
        obj = bpy.data.objects.new('srmi_builtin_obj', mesh)
        bpy.context.scene.collection.objects.link(obj)
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)
        loop_uvs = vb['TEXCOORD'][tris.reshape(-1)].reshape(-1)
        mesh.uv_layers.new(name='TEXCOORD.xy').data.foreach_set('uv', loop_uvs.tolist())
        obj.shape_key_add(name='Basis')
        bend = obj.shape_key_add(name='Bend')
        bend.data[2].co.z = 1.0

        elements = [dict(SemanticName=name, SemanticIndex=0, Format=fmt, ByteWidth=width, Category=category)
                    for name, fmt, width, category in (
                        ('POSITION', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('NORMAL', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('TANGENT', 'R32G32B32A32_FLOAT', 16, 'Position'),
                        ('TEXCOORD', 'R32G32_FLOAT', 8, 'Texcoord'))]
        metadata = SimpleNamespace(MatchCS='', MatchUAVBytes=0,
                                   JsonDict={'CategoryBufferList': [{'D3D11ElementList': elements}]})
        draw = DrawCallModel(obj_name=obj.name, submesh_name='LOD0.12345678-0')
        with patch('MIMIBlender.model.submesh_model.MMTWorkSpace.check_and_get_submesh_json_path',
                   return_value='fixture.json'), \
             patch('MIMIBlender.model.submesh_model.SubmeshJson', return_value=metadata), \
             patch('MIMIBlender.utils.export_utils.BlueprintExportHelper.'
                   'get_current_shapekeyname_mkey_dict', return_value={'Bend': SimpleNamespace()}):
            # Pass resolved SRMI builtin options
            model = SubMeshModel(drawcall_model_list=[draw], outline_options=opts)

        pos_dtype = category_dtype(model.d3d11_game_type, 'Position')
        uv_dtype = category_dtype(model.d3d11_game_type, 'Texcoord')
        base = numpy.frombuffer(model.category_buffer_dict['Position'].tobytes(), dtype=pos_dtype)
        uvs = numpy.frombuffer(model.category_buffer_dict['Texcoord'].tobytes(), dtype=uv_dtype)
        exp_tris = numpy.asarray(model.ib, dtype=numpy.int64).reshape(-1, 3)
        expected = srmi_tangent.rebuild(
            base['POSITION'].astype(numpy.float64),
            base['NORMAL'].astype(numpy.float64),
            uvs['TEXCOORD'].astype(numpy.float64),
            exp_tris,
            srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE,
        )
        numpy.testing.assert_allclose(base['TANGENT'][:, :3], expected[:, :3], atol=1e-6)
        numpy.testing.assert_allclose(base['TANGENT'][:, 3], expected[:, 3], atol=1e-6)
        # Shape key also rebuilt
        shape = model.shape_key_buffer_dict['Bend'].element_vertex_ndarray
        shape_expected = srmi_tangent.rebuild(
            shape['POSITION'].astype(numpy.float64),
            shape['NORMAL'].astype(numpy.float64),
            uvs['TEXCOORD'].astype(numpy.float64),
            exp_tris,
            srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE,
        )
        numpy.testing.assert_allclose(shape['TANGENT'][:, :3], shape_expected[:, :3], atol=1e-6)

    def test_zzmi_rebuild_outline_matches_zzmi_tangent_utils_sign(self):
        # Verify outline_utils ZZMI projection agrees with ZZMITangentUtils bitangent sign (+T.w)
        vb, tris = make_quad_buffer()
        vb['TANGENT'] = (1.0, 0.0, 0.0, -1.0)
        # Perturb positions so smooth normal differs along Y
        res = rebuild_outline(vb, tris.reshape(-1), 'ZZMI', {'mode': 'MODERN', 'precision': 8, 'gate': 0.0})
        n0 = vb['NORMAL'][0]
        n0 = n0 / numpy.linalg.norm(n0)
        t0 = numpy.array([1.0, 0.0, 0.0])
        b0 = numpy.cross(n0, t0) * (-1.0)  # game T.w = -1
        # Check res['TEXCOORD1'] is dot(smooth, t0), dot(smooth, b0)
        from MIMIBlender.utils.outline_utils import weld_directions
        smooth = weld_directions(vb['POSITION'][:, :3].astype(float), tris.reshape(-1), precision=8)
        expected_y = float(numpy.dot(smooth[0], b0))
        self.assertAlmostEqual(float(res['TEXCOORD1'][0, 1]), expected_y, places=6)


try:
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(SimplifiedNodeAndExportTests))
    if not result.wasSuccessful():
        raise AssertionError('Simplified node & 4-game regressions failed')
finally:
    addon.unregister()

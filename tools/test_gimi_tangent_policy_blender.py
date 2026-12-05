"""Blender-side regressions of the GIMI per-Submesh TANGENT policy.

    blender --background --factory-startup --python-exit-code 1 \
        --python tools/test_gimi_tangent_policy_blender.py

The weld maths itself needs no Blender and is covered by
``tools/test_tangent_weld.py``.  This file covers everything that does need
``bpy``: the socketless node, the option resolution the export hands to every
SubMeshModel, the buffer dispatch, and the report that travels back into the
node rows.

The fixture is deliberately tiny and asymmetric, so that a wrong weight family
or a wrong weld key cannot pass by accident: on a symmetric shape every family
agrees, which would make the whole suite meaningless.
"""

import contextlib
import importlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bpy
import numpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
addon.register()

from MIMIBlender.blueprint import gimi_tangent_policy as policy
from MIMIBlender.blueprint.blueprint_node_base import MIMIBlueprintTree
from MIMIBlender.common.global_config import GlobalConfig, LogicName
from MIMIBlender.common.obj_buffer_helper import ObjBufferHelper
from MIMIBlender.common.raw_vertex_attributes import (RAW_TANGENT_ATTRIBUTE_PREFIX,
                                                      load_raw_bytes, store_raw_bytes)
from MIMIBlender.utils import tangent_weld
from MIMIBlender.utils.outline_utils import (exact_options_for_shape_key,
                                             rebuild_outline,
                                             rebuild_outline_exact,
                                             rebuild_outline_for_options,
                                             validate_exact_layout)


DTYPE = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4),
                     ('TEXCOORD1', 'f4', 2), ('COLOR', 'u1', 4)])

# The same asymmetric fan the pure tests use.  Two triangles share the origin
# with different corner angles, so the angle weld and the equal weld disagree
# there; every other position has a single corner.  The seventh vertex is
# referenced by no triangle, which is what a loose point looks like after a
# user edit.
POSITIONS = numpy.array([
    [0.0, 0.0, 0.0],
    [1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [0.0, 0.0, 0.0],
    [2.0, 0.0, 0.0],
    [1.0, 0.0, 1.0],
    [5.0, 5.0, 5.0],
], dtype=numpy.float32)
TRIANGLES = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
USED = numpy.unique(TRIANGLES)

# The same fan with the shared position pushed into the third decimal, so a
# rounding weld at precision 1 merges the two copies and the default precision
# keeps them apart.  It exists to prove that a measurement follows the precision
# the row writes with.
NEAR_POSITIONS = numpy.array([
    [0.0, 0.0, 0.0],
    [1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [0.004, 0.0, 0.0],
    [2.0, 0.0, 0.0],
    [1.0, 0.0, 1.0],
], dtype=numpy.float32)


def fan_buffer(stored=None, w=1.0):
    """Return a structured vertex buffer of the fan.

    ``stored`` replaces the first three TANGENT components, which is how a
    test builds a channel that a known family generated.  The default channel
    is a real tangent, so no weld family reproduces it.
    """
    vb = numpy.zeros(len(POSITIONS), dtype=DTYPE)
    vb['POSITION'] = POSITIONS
    vb['NORMAL'] = (0.0, 0.0, 1.0)
    vb['TANGENT'] = (1.0, 0.0, 0.0, w)
    vb['TEXCOORD1'] = (.25, .75)
    vb['COLOR'] = (10, 20, 30, 73)
    if stored is not None:
        vb['TANGENT'][:, :3] = stored
    return vb


def generated_channel(weights):
    """Return the channel one family would have written for the fan.

    Building the reference with the pure module keeps the expectation honest:
    the buffer path has to reproduce what the rule itself produced, including
    the float32 rounding the destination field performs.
    """
    directions = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights=weights)
    return directions.astype(numpy.float32)


def game_type(with_color=False):
    """Return the small game-type double the buffer helpers read.

    Only the two attributes the policy path touches are provided, so a change
    that starts reading something else from the real game type shows up here
    as a failure instead of passing silently.
    """
    elements = ['POSITION', 'NORMAL', 'TANGENT']
    if with_color:
        elements.append('COLOR')
    return SimpleNamespace(
        OrderedFullElementList=elements,
        ElementNameD3D11ElementDict={'TANGENT': SimpleNamespace(ByteWidth=16)})


def category_dtype(d3d11_game_type, category):
    """Structured dtype of one category, in the exported field order.

    The category buffers are byte slices of the total row, so reading one back
    needs the dtype of that slice and not the total one.
    """
    total = d3d11_game_type.get_total_structured_dtype()
    names = {name for name in d3d11_game_type.OrderedFullElementList
             if d3d11_game_type.ElementNameD3D11ElementDict[name].Category == category}
    return numpy.dtype([entry for entry in total.descr if entry[0] in names])


class _FakeLayout:
    """A layout double that validates every property and operator it is given.

    Blender cannot draw a node in a background run, so this stands in for the
    real ``UILayout``.  It fails on a property or an operator that does not
    exist, which is the mistake a panel would otherwise hide until a user
    opens it, and it records what was drawn so a test can tell the collapsed
    view from the expanded one.
    """

    def __init__(self):
        self.calls = []

    def row(self, *args, **kwargs):
        return self

    def column(self, *args, **kwargs):
        return self

    def box(self, *args, **kwargs):
        return self

    def label(self, *args, **kwargs):
        self.calls.append(('label', str(kwargs.get('text', ''))))
        return self

    def prop(self, data, name, *args, **kwargs):
        # Reading the property is what proves the panel names something real.
        getattr(data, name)
        self.calls.append(('prop', name))
        return self

    def prop_search(self, data, name, search_data, search_name, *args, **kwargs):
        getattr(data, name)
        getattr(search_data, search_name)
        self.calls.append(('prop_search', name))
        return self

    def operator(self, bl_idname, *args, **kwargs):
        # bpy.ops raises on an operator that was never registered.
        module, _, function = bl_idname.partition('.')
        getattr(getattr(bpy.ops, module), function)
        self.calls.append(('operator', bl_idname))
        return SimpleNamespace()

    def template_list(self, *args, **kwargs):
        self.calls.append(('template_list', ''))
        return self


class PolicyNodeTests(unittest.TestCase):
    """The socketless node, its rows and the collector that finds it.

    The node is never reached by the object traversal of a blueprint, so the
    collector and the option resolution are the parts that can break silently.
    """

    def setUp(self):
        # Every case runs on GIMI and restores the preset afterwards, so one
        # case cannot leak its preset into the next one.
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)
        GlobalConfig.logic_name = LogicName.GIMI
        self.tree = bpy.data.node_groups.new('gimi_tangent_fixture', MIMIBlueprintTree.bl_idname)
        self.addCleanup(bpy.data.node_groups.remove, self.tree)
        self.node = self.tree.nodes.new(policy.NODE_ID)

    def test_node_defaults_and_every_policy_value(self):
        # The defaults are the safe ones: measuring on export, and a share that
        # a candidate must reach before AUTO is willing to write.
        self.assertTrue(self.node.enabled)
        self.assertTrue(self.node.measure_on_export)
        self.assertAlmostEqual(self.node.auto_min_share, policy.DEFAULT_AUTO_MIN_SHARE)
        # The advanced panel starts closed, so the node only shows the hair /
        # body choice until the user asks for the rest.
        self.assertFalse(self.node.show_advanced)
        row = self.node.rows.add()
        # A new row follows the part preset and starts on body.
        self.assertEqual(row.part, policy.PART_BODY)
        self.assertFalse(row.manual_policy)
        # Every advertised policy, weld key and w mode must be assignable, or a
        # saved blueprint would fail to load its own rows back.
        for value in policy.ROW_POLICIES:
            row.policy = value
            self.assertEqual(row.policy, value)
        for value in tangent_weld.WELD_KEYS:
            row.weld = value
            self.assertEqual(row.weld, value)
        for value in tangent_weld.W_MODES:
            row.w_mode = value
            self.assertEqual(row.w_mode, value)
        for value in policy.PARTS:
            row.part = value
            self.assertEqual(row.part, value)

    def test_the_part_decides_the_rule_until_the_user_pins_one(self):
        # The simple view is one choice per Submesh: hair or body.  Body
        # measures and rebuilds, hair keeps the imported channel.
        base = dict(mode='LEGACY')
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        body = policy.resolve_options(base, 'LOD0.12345678-0', '', ['Hair_LOD0'], [self.node])
        self.assertEqual(body['policy'], tangent_weld.POLICY_AUTO)
        row.part = policy.PART_HAIR
        hair = policy.resolve_options(base, 'LOD0.12345678-0', '', ['Hair_LOD0'], [self.node])
        self.assertEqual(hair['policy'], tangent_weld.POLICY_HAIR)
        # The part never leaks into the report label, which stays what the
        # object names say.
        self.assertEqual(hair['report_sink']['class'], policy.CLASS_HAIR)
        # A pinned rule wins as soon as the advanced panel is in charge, and
        # INHERIT still means "leave this Submesh on the blueprint path".
        row.manual_policy = True
        row.policy = 'equal'
        pinned = policy.resolve_options(base, 'LOD0.12345678-0', '', [], [self.node])
        self.assertEqual(pinned['policy'], 'equal')
        row.policy = policy.POLICY_INHERIT
        self.assertNotIn('policy', policy.resolve_options(
            base, 'LOD0.12345678-0', '', [], [self.node]))

    def test_fill_rows_prefills_the_part_from_the_submesh_name(self):
        # Filling is how a normal user gets the list, so the part has to be
        # prefilled from the name instead of starting every row on body.
        from MIMIBlender.blueprint.blueprint_export_helper import BlueprintExportHelper

        names = ['LOD0.12345678-0.Hair', 'LOD0.12345678-1.Body']
        with patch.object(BlueprintExportHelper, 'get_tree_submesh_names', return_value=names):
            bpy.ops.mimi.gimi_tangent_fill_rows(
                tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual([row.submesh_name for row in self.node.rows], names)
        self.assertEqual(self.node.rows[0].part, policy.PART_HAIR)
        self.assertEqual(self.node.rows[1].part, policy.PART_BODY)
        # Filling twice never duplicates a row or resets a choice.
        self.node.rows[1].part = policy.PART_HAIR
        with patch.object(BlueprintExportHelper, 'get_tree_submesh_names', return_value=names):
            bpy.ops.mimi.gimi_tangent_fill_rows(
                tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(len(self.node.rows), 2)
        self.assertEqual(self.node.rows[1].part, policy.PART_HAIR)

    def test_the_node_draws_both_views_without_a_missing_property(self):
        # The panel is the part of this node a user actually sees, and a
        # background run never draws it, so both views are drawn against a
        # layout that fails on a property or operator that does not exist.
        from MIMIBlender.blueprint.blueprint_node_gimi_tangent import MIMI_UL_GIMITangentRows

        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        layout = _FakeLayout()
        # A list row is drawn by the UIList, not by the node itself.
        MIMI_UL_GIMITangentRows.draw_item(
            SimpleNamespace(layout_type='DEFAULT'), bpy.context, layout,
            self.node, row, 0, self.node, 'rows')
        self.assertIn(('prop', 'part'), layout.calls)
        # The collapsed node shows the choice and never reaches the rule.
        self.node.draw_buttons(bpy.context, layout)
        drawn = [name for kind, name in layout.calls if kind == 'prop']
        self.assertNotIn('auto_min_share', drawn)
        self.assertNotIn('policy', drawn)
        # Opening the advanced panel draws the rule of the selected row.
        self.node.show_advanced = True
        row.manual_policy = True
        layout = _FakeLayout()
        self.node.draw_buttons(bpy.context, layout)
        drawn = [name for kind, name in layout.calls if kind == 'prop']
        for name in ('auto_min_share', 'measure_on_export', 'manual_policy',
                     'policy', 'weld', 'w_mode'):
            self.assertIn(name, drawn)

    def test_collector_reaches_a_group_and_skips_muted_nodes(self):
        # A muted or disabled node behaves like every other muted node.
        self.node.mute = True
        disabled = self.tree.nodes.new(policy.NODE_ID)
        disabled.enabled = False
        # A Blender group keeps its own nodes, so the collector walks into it.
        group_tree = bpy.data.node_groups.new('gimi_tangent_group', MIMIBlueprintTree.bl_idname)
        self.addCleanup(bpy.data.node_groups.remove, group_tree)
        inner = group_tree.nodes.new(policy.NODE_ID)
        group_node = self.tree.nodes.new('SSMTBlueprintGroupNode')
        group_node.node_tree = group_tree
        found = policy.collect_policy_nodes(self.tree)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].as_pointer(), inner.as_pointer())

    def test_find_row_matches_the_alias_spelling_and_counts_duplicates(self):
        # A row can carry either spelling of a Submesh, because the dropdown
        # shows the alias form while the export iterates the plain name.
        first = self.node.rows.add()
        first.submesh_name = 'LOD0.12345678-0'
        second = self.node.rows.add()
        second.submesh_name = 'LOD0.12345678-0.Hair'
        # The alias spelling is what the dropdown shows, so it must match too.
        node, row, duplicates = policy.find_row([self.node], 'LOD0.12345678-0.Hair', '')
        self.assertEqual(duplicates, 0)
        self.assertEqual(row.as_pointer(), second.as_pointer())
        # Two rows for one Submesh: the first wins and the caller is told.
        node, row, duplicates = policy.find_row(
            [self.node], 'LOD0.12345678-0', 'LOD0.12345678-0.Hair')
        self.assertEqual(duplicates, 1)
        self.assertEqual(row.as_pointer(), first.as_pointer())
        # A Submesh nobody configured must come back as "no row at all".
        self.assertEqual(policy.find_row([self.node], 'nope', ''), (None, None, 0))

    def test_resolve_options_gives_every_submesh_its_own_copy(self):
        # Every field of the row has to reach the option dict the export reads,
        # otherwise a row would silently fall back to a default somewhere.
        base = dict(mode='LEGACY', precision=8)
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        # The advanced panel owns this row, so every field it shows has to
        # reach the option dict the export reads.
        row.manual_policy = True
        row.policy = tangent_weld.POLICY_AUTO
        row.weld = 'ROUNDED'
        row.precision = 5
        row.w_mode = 'KEEP_SOURCE'
        options = policy.resolve_options(
            base, 'LOD0.12345678-0', '', ['Hair_LOD0'], [self.node])
        self.assertEqual(options['policy'], tangent_weld.POLICY_AUTO)
        self.assertEqual(options['weld'], 'ROUNDED')
        self.assertEqual(options['precision'], 5)
        self.assertEqual(options['w_mode'], 'KEEP_SOURCE')
        self.assertAlmostEqual(options['auto_min_share'], policy.DEFAULT_AUTO_MIN_SHARE)
        self.assertTrue(options['measure'])
        # The class is a label for the report, never an algorithm input.
        self.assertEqual(options['report_sink']['class'], policy.CLASS_HAIR)
        # The blueprint-level dict must stay untouched: the caller hands the
        # very same dict to every SubMeshModel otherwise.
        self.assertEqual(base, dict(mode='LEGACY', precision=8))
        # A second Submesh gets its own dict and its own report container.
        other = policy.resolve_options(
            base, 'LOD0.12345678-1', '', ['Body_LOD0'], [self.node])
        self.assertNotIn('policy', other)
        self.assertIsNot(other, options)

    def test_inherit_and_measure_all(self):
        # INHERIT is the row that means "do not touch this Submesh", and the
        # Measure button is the only path that scores a Submesh with no row.
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        row.manual_policy = True
        row.policy = policy.POLICY_INHERIT
        base = dict(mode='MODERN')
        # INHERIT leaves the Submesh on the blueprint-level path untouched.
        self.assertNotIn('policy', policy.resolve_options(
            base, 'LOD0.12345678-0', '', [], [self.node]))
        # The Measure button scores every Submesh and writes nothing.
        measured = policy.resolve_options(
            base, 'LOD0.12345678-1', '', ['Body_LOD0'], [self.node], measure_all=True)
        self.assertEqual(measured['policy'], tangent_weld.POLICY_AUTO)
        self.assertTrue(measured['measure_only'])
        self.assertEqual(measured['report_sink']['class'], policy.CLASS_BODY)

    def test_classify_objects_labels_parts_without_picking_an_algorithm(self):
        # The label exists so the node can tell the user what was measured for
        # the hair and what for the body; it must never change the maths.
        self.assertEqual(policy.classify_objects(['Hair_LOD2']), policy.CLASS_HAIR)
        self.assertEqual(policy.classify_objects(['c1367_Bang']), policy.CLASS_HAIR)
        self.assertEqual(policy.classify_objects(['Body_LOD1']), policy.CLASS_BODY)
        self.assertEqual(policy.classify_objects(['EffectMesh01']), policy.CLASS_OTHER)
        self.assertEqual(policy.classify_objects([]), policy.CLASS_OTHER)
        # One Submesh holding both kinds is reported as mixed, not guessed.
        self.assertEqual(policy.classify_objects(['Hair_LOD0', 'Body_LOD0']),
                         policy.CLASS_MIXED)

    def test_write_report_updates_only_existing_rows_unless_asked(self):
        # An export may only refresh rows that already exist; adding rows is
        # the Measure button's job, so a blueprint never grows by surprise.
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        report = {'submesh': 'LOD0.12345678-0', 'class': policy.CLASS_HAIR,
                  'reference': True, 'auto_min_share': 0.2,
                  'best': {'policy': 'equal', 'weld': 'BITWISE',
                           'exact': 0.93, 'median': 1.5e-6}}
        written = policy.write_report([self.node], report)
        self.assertEqual(written.as_pointer(), row.as_pointer())
        self.assertTrue(row.measured)
        self.assertTrue(row.established)
        self.assertTrue(row.has_reference)
        self.assertEqual(row.recommended_policy, 'equal')
        self.assertEqual(row.submesh_class, policy.CLASS_HAIR)
        self.assertIn('best equal BITWISE', row.last_report)
        # A normal export never grows the blueprint.
        self.assertIsNone(policy.write_report(
            [self.node], dict(report, submesh='LOD0.12345678-9')))
        self.assertEqual(len(self.node.rows), 1)
        # The Measure button does, on the node the user clicked.
        created = policy.write_report(
            [self.node], dict(report, submesh='LOD0.12345678-9'),
            create_missing=True, prefer_node=self.node)
        self.assertEqual(len(self.node.rows), 2)
        # A created row follows the part preset, and the report said hair.
        self.assertEqual(created.part, policy.PART_HAIR)
        self.assertFalse(created.manual_policy)

    def test_a_row_without_a_reference_is_told_apart_from_a_failed_measurement(self):
        # Both rows end up "not established", but only one of them is a
        # statement about the data: the other was never scored at all.
        row = self.node.rows.add()
        row.submesh_name = 'LOD0.12345678-0'
        policy.write_report([self.node], {'submesh': 'LOD0.12345678-0',
                                          'class': policy.CLASS_BODY,
                                          'reference': False, 'best': None})
        self.assertTrue(row.measured)
        self.assertFalse(row.established)
        self.assertFalse(row.has_reference)
        # A scored channel that no rule reproduces keeps the reference flag.
        other = self.node.rows.add()
        other.submesh_name = 'LOD0.12345678-1'
        policy.write_report([self.node], {'submesh': 'LOD0.12345678-1',
                                          'class': policy.CLASS_BODY,
                                          'reference': True, 'auto_min_share': 0.5,
                                          'best': {'policy': 'angle', 'weld': 'BITWISE',
                                                   'exact': 0.24, 'median': 2.6e-3}})
        self.assertFalse(other.established)
        self.assertTrue(other.has_reference)

    def test_report_without_a_reference_is_never_established(self):
        # A mesh with no imported channel has no evidence, so the row must say
        # "not established" instead of recommending a rule it cannot support.
        report = {'submesh': 'x', 'reference': False, 'best': None}
        policy.finalize_report(report)
        self.assertFalse(report['established'])
        self.assertEqual(report['recommended_policy'], tangent_weld.WEIGHTS[0])
        # The class summary groups by part and by recommended rule.
        hair = dict(report, **{'class': policy.CLASS_HAIR})
        body = dict(report, **{'class': policy.CLASS_BODY})
        body['best'] = {'policy': 'equal', 'weld': 'BITWISE', 'exact': 0.9, 'median': 0.0}
        body['reference'] = True
        summary = policy.class_summary([hair, body])
        self.assertEqual(summary[policy.CLASS_HAIR], {tangent_weld.WEIGHTS[0]: 1})
        self.assertEqual(summary[policy.CLASS_BODY], {'equal': 1})

    def test_operators_manage_rows_and_apply_recommendations(self):
        # The buttons are the only way a user edits rows, so each one is
        # exercised through bpy.ops exactly as the panel calls it.
        add = bpy.ops.mimi.gimi_tangent_add_row(
            tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(add, {'FINISHED'})
        self.assertEqual(len(self.node.rows), 1)
        row = self.node.rows[0]
        row.submesh_name = 'LOD0.12345678-0'
        # A pinned rule the data supports is replaced by the measured one.
        row.manual_policy = True
        row.policy = 'area'
        row.weld = 'ROUNDED'
        row.measured = True
        row.established = True
        row.recommended_policy = 'angle'
        row.recommended_weld = 'BITWISE'
        # A pinned rule nothing reproduces falls back to keeping the bytes.
        pinned = self.node.rows.add()
        pinned.submesh_name = 'LOD0.12345678-1'
        pinned.manual_policy = True
        pinned.policy = 'equal'
        pinned.measured = True
        pinned.established = False
        # A hair row on the preset keeps its channel although a rule reproduces
        # it; applying the recommendation is the user asking for the rebuild,
        # so the row has to switch to the pinned rule as well.
        hair = self.node.rows.add()
        hair.submesh_name = 'LOD0.12345678-3'
        hair.part = policy.PART_HAIR
        hair.measured = True
        hair.established = True
        hair.recommended_policy = 'equal'
        hair.recommended_weld = 'BITWISE'
        bpy.ops.mimi.gimi_tangent_apply_recommendations(
            tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(row.policy, 'angle')
        self.assertEqual(row.weld, 'BITWISE')
        self.assertEqual(pinned.policy, tangent_weld.POLICY_KEEP)
        self.assertTrue(hair.manual_policy)
        self.assertEqual(hair.policy, 'equal')
        # An unmeasured row is left exactly as the user set it.
        untouched = self.node.rows.add()
        untouched.submesh_name = 'LOD0.12345678-2'
        untouched.manual_policy = True
        untouched.policy = 'area'
        bpy.ops.mimi.gimi_tangent_apply_recommendations(
            tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(untouched.policy, 'area')
        bpy.ops.mimi.gimi_tangent_clear_rows(
            tree_name=self.tree.name, node_name=self.node.name)
        self.assertEqual(len(self.node.rows), 0)

    def test_measure_operator_refuses_a_non_gimi_preset(self):
        GlobalConfig.logic_name = LogicName.SRMI
        # An operator that reports an ERROR makes bpy.ops raise, so the refusal
        # is observed as an exception rather than as a return value.
        with self.assertRaises(RuntimeError):
            bpy.ops.mimi.gimi_tangent_measure(
                tree_name=self.tree.name, node_name=self.node.name)

    def test_model_warns_about_a_row_no_submesh_claimed(self):
        # The report writer and the warning only touch attributes, so a bare
        # instance is enough and keeps this case free of workspace setup.
        from MIMIBlender.model.blueprint_model import BluePrintModel

        row = self.node.rows.add()
        row.submesh_name = 'LOD0.99999999-0'
        model = BluePrintModel.__new__(BluePrintModel)
        model.gimi_tangent_nodes = [self.node]
        model.gimi_tangent_measure_only = False
        model.gimi_tangent_measure_node = None
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            model._warn_unmatched_tangent_rows({'LOD0.12345678-0'})
        self.assertIn('LOD0.99999999-0', stream.getvalue())
        # A claimed row produces no warning at all.
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            model._warn_unmatched_tangent_rows({'LOD0.99999999-0'})
        self.assertEqual(stream.getvalue(), '')


class ExactRebuildTests(unittest.TestCase):
    """The verified rebuild itself, called the way the export calls it.

    These cases call the rebuild directly with a hand-built buffer, so a
    failure points at the rule and not at the pipeline around it.
    """

    def setUp(self):
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)
        GlobalConfig.logic_name = LogicName.GIMI

    def test_explicit_family_writes_the_weld_and_the_game_w(self):
        # A pinned family is the simplest contract: the channel becomes the
        # weld of the exported positions, with the game's fourth component,
        # and nothing outside TANGENT moves.
        vb = fan_buffer()
        original = vb.tobytes()
        result = rebuild_outline_exact(vb, TRIANGLES.reshape(-1), 'GIMI', dict(policy='angle'))
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='angle')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)
        # The game stores -1 on this channel.
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], -1.0)
        # A vertex no triangle references keeps its imported bytes.
        numpy.testing.assert_array_equal(result['TANGENT'][6], [1.0, 0.0, 0.0, 1.0])
        # Only TANGENT is owned by this policy, and the input is immutable.
        for field in ('POSITION', 'NORMAL', 'COLOR', 'TEXCOORD1'):
            self.assertEqual(result[field].tobytes(), vb[field].tobytes())
        self.assertEqual(vb.tobytes(), original)

    def test_every_weight_family_and_the_stored_normal_family(self):
        # Each advertised family has to reach the buffer unchanged, so a user
        # who pins one gets exactly the rule the node names.
        for family in tangent_weld.WEIGHTS:
            result = rebuild_outline_exact(
                fan_buffer(), TRIANGLES.reshape(-1), 'GIMI', dict(policy=family))
            expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights=family)
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED], atol=1e-6, err_msg=family)
        # The stored-normal family follows NORMAL instead of the geometry.
        result = rebuild_outline_exact(
            fan_buffer(), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_STORED_NORMAL))
        expected = numpy.zeros((len(USED), 3))
        expected[:, 2] = 1.0
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected, atol=1e-6)

    def test_w_modes(self):
        # Source w is -1, so the three modes are told apart by their result.
        result = rebuild_outline_exact(
            fan_buffer(w=-1.0), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='angle', w_mode='GAME_MINUS_ONE'))
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], -1.0)
        result = rebuild_outline_exact(
            fan_buffer(w=-1.0), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='angle', w_mode='KEEP_SOURCE'))
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], -1.0)
        result = rebuild_outline_exact(
            fan_buffer(w=-1.0), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='angle', w_mode='LEGACY_FLIP'))
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], 1.0)
        # KEEP_SOURCE really keeps a positive source sign.
        result = rebuild_outline_exact(
            fan_buffer(w=1.0), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='angle', w_mode='KEEP_SOURCE'))
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], 1.0)

    def test_auto_picks_the_family_that_generated_the_channel(self):
        # The whole point of AUTO: a channel that one family generated has to
        # come back out of the export as that family, not as the default.
        vb = fan_buffer(stored=generated_channel('equal'))
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True, report_sink=sink))
        # angle_area coincides with equal on this fixture; both are accepted.
        self.assertIn(sink['policy_used'], ('equal', 'angle_area'))
        self.assertTrue(sink['established'])
        self.assertTrue(sink['written'])
        self.assertEqual(sink['best']['exact'], 1.0)
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='equal')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)

    def test_auto_keeps_the_imported_bytes_when_nothing_reproduces_them(self):
        # A channel no rule explains may be a real tangent or the result of a
        # geometry edit; either way AUTO must not overwrite it.
        vb = fan_buffer()
        original = vb.tobytes()
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True, report_sink=sink))
        # The default channel is a real tangent, so no weld family reaches it
        # and the imported bytes must survive untouched.
        self.assertEqual(sink['policy_used'], tangent_weld.POLICY_KEEP)
        self.assertFalse(sink['established'])
        self.assertFalse(sink['written'])
        self.assertLess(sink['best']['exact'], policy.DEFAULT_AUTO_MIN_SHARE)
        self.assertEqual(result.tobytes(), original)

    def test_auto_without_a_reference_falls_back_to_the_default_family(self):
        # A mesh built or edited in Blender has no shipped channel to score, so
        # AUTO has to write the default family and claim nothing.
        sink = {}
        result = rebuild_outline_exact(
            fan_buffer(), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=False, report_sink=sink))
        # A mesh built in Blender has no channel to score, so nothing is
        # claimed as established and the default family is written.
        self.assertEqual(sink['policy_used'], tangent_weld.WEIGHTS[0])
        self.assertIsNone(sink['best'])
        self.assertFalse(sink['established'])
        self.assertEqual(sink['candidates'], [])
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='angle')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)

    def test_the_hair_preset_keeps_the_imported_channel(self):
        # Hair is the part whose shipped channel the welded families reproduce
        # least, so the preset keeps the imported bytes even when a rule would
        # reproduce them; the measurement still runs so the row can say so.
        vb = fan_buffer(stored=generated_channel('equal'))
        original = vb.tobytes()
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_HAIR, reference=True, report_sink=sink))
        self.assertEqual(sink['policy_used'], tangent_weld.POLICY_KEEP)
        self.assertFalse(sink['written'])
        # The measurement ran, so the node can tell the user a rule exists.
        self.assertTrue(sink['established'])
        self.assertEqual(sink['best']['exact'], 1.0)
        self.assertEqual(result.tobytes(), original)

    def test_the_hair_preset_writes_the_default_family_without_a_reference(self):
        # Without an imported channel there is nothing to keep, so the hair
        # preset falls back to the default family instead of writing nothing.
        sink = {}
        result = rebuild_outline_exact(
            fan_buffer(), TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_HAIR, reference=False, report_sink=sink))
        self.assertEqual(sink['policy_used'], tangent_weld.WEIGHTS[0])
        self.assertIsNone(sink['best'])
        self.assertFalse(sink['established'])
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='angle')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)

    def test_auto_can_pick_the_stored_normal_family(self):
        # A channel welded from the stored NORMAL is one of the measured
        # populations, so AUTO has to be able to select it.
        stored = tangent_weld.welded_directions(
            POSITIONS, TRIANGLES, weights='equal', stored_normals=POSITIONS * 0 + [0.0, 0.0, 1.0])
        vb = fan_buffer(stored=stored.astype(numpy.float32))
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True, report_sink=sink))
        # Every family reproduces this fixture's all-+Z normals, so the winner
        # is whichever the tie-break prefers; the point is that the write path
        # of a non-default family works after AUTO resolved it.
        self.assertTrue(sink['established'])
        self.assertTrue(sink['written'])
        self.assertEqual(sink['policy_used'], sink['best']['policy'])
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], stored[USED], atol=1e-6)

    def test_auto_min_share_decides_whether_a_family_counts(self):
        # Corrupt one position of an otherwise reproducible channel, so the
        # best family reaches five positions out of six and nothing more.
        channel = generated_channel('equal')
        channel[1] = (1.0, 0.0, 0.0)
        vb = fan_buffer(stored=channel)
        original = vb.tobytes()
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True,
                 auto_min_share=0.9, report_sink=sink))
        # Below the required share nothing is claimed, so the imported bytes
        # survive instead of being replaced by a rule the data only partly
        # supports.
        self.assertEqual(sink['policy_used'], tangent_weld.POLICY_KEEP)
        self.assertFalse(sink['established'])
        self.assertAlmostEqual(sink['best']['exact'], 5.0 / 6.0, places=6)
        self.assertEqual(result.tobytes(), original)
        # The same channel is established once the threshold admits it.
        sink = {}
        rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True,
                 auto_min_share=0.8, report_sink=sink))
        self.assertTrue(sink['established'])
        self.assertIn(sink['policy_used'], ('equal', 'angle_area'))

    def test_the_report_follows_the_precision_the_row_writes_with(self):
        # The share the node shows has to describe the bytes the export writes,
        # so a coarse ROUNDED row must be measured at its own precision and not
        # at the default one.
        channel = tangent_weld.welded_directions(
            NEAR_POSITIONS, TRIANGLES, weights='equal', weld='ROUNDED', precision=1)
        vb = numpy.zeros(len(NEAR_POSITIONS), dtype=DTYPE)
        vb['POSITION'] = NEAR_POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (1.0, 0.0, 0.0, -1.0)
        vb['TANGENT'][:, :3] = channel.astype(numpy.float32)
        original = vb.tobytes()
        # At precision 1 the two copies weld, so the channel is fully reproduced
        # and the written bytes are the ones that were measured.
        coarse = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='equal', weld='ROUNDED', precision=1, reference=True,
                 report_sink=coarse))
        self.assertEqual(coarse['best']['exact'], 1.0)
        self.assertEqual(result.tobytes(), original)
        # At the default precision the copies stay apart, so the same channel is
        # only partly reproduced and the report says so.
        fine = {}
        rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy='equal', weld='ROUNDED', precision=8, reference=True,
                 report_sink=fine))
        self.assertLess(fine['best']['exact'], coarse['best']['exact'])

    def test_measure_only_scores_without_writing(self):
        # The Measure button must be safe to press on a live blueprint: it may
        # fill the report, but the buffer it was given has to come back intact.
        vb = fan_buffer(stored=generated_channel('equal'))
        original = vb.tobytes()
        sink = {}
        result = rebuild_outline_exact(
            vb, TRIANGLES.reshape(-1), 'GIMI',
            dict(policy=tangent_weld.POLICY_AUTO, reference=True,
                 measure_only=True, report_sink=sink))
        self.assertEqual(result.tobytes(), original)
        self.assertFalse(sink['written'])
        self.assertTrue(sink['candidates'])
        self.assertEqual(sink['policy_used'], sink['best']['policy'])

    def test_integer_encoded_field_round_trips(self):
        # A SNORM TANGENT field is decoded once for the maths and encoded once
        # at the output boundary, including the fourth component.
        dtype = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'i1', 4)])
        vb = numpy.zeros(len(POSITIONS), dtype=dtype)
        vb['POSITION'] = POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (127, 0, 0, -127)
        result = rebuild_outline_exact(vb, TRIANGLES.reshape(-1), 'GIMI', dict(policy='angle'))
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='angle')
        numpy.testing.assert_array_equal(
            result['TANGENT'][USED, :3],
            numpy.rint(numpy.clip(expected[USED], -1, 1) * 127).astype(numpy.int8))
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], -127)

    def test_dispatch_keeps_other_presets_on_the_shared_path(self):
        # The verified rule was measured on GIMI only, so a stale row in a
        # blueprint of another preset must not change that preset's bytes.
        vb = fan_buffer()
        shared = rebuild_outline(vb, TRIANGLES.reshape(-1), 'GIMI', dict(mode='MODERN'))
        # GIMI with an exact policy takes the verified path.
        exact = rebuild_outline_for_options(
            vb, TRIANGLES.reshape(-1), 'GIMI', dict(policy='angle'))
        self.assertEqual(
            exact.tobytes(),
            rebuild_outline_exact(vb, TRIANGLES.reshape(-1), 'GIMI', dict(policy='angle')).tobytes())
        # GIMI without a policy, and every other preset, keep the old bytes.
        self.assertEqual(
            rebuild_outline_for_options(vb, TRIANGLES.reshape(-1), 'GIMI', dict(mode='MODERN')).tobytes(),
            shared.tobytes())
        self.assertEqual(
            rebuild_outline_for_options(vb, TRIANGLES.reshape(-1), 'SRMI', dict(policy='angle')).tobytes(),
            rebuild_outline(vb, TRIANGLES.reshape(-1), 'SRMI', dict(policy='angle')).tobytes())

    def test_shape_key_options_reuse_the_base_family_and_isolate_the_report(self):
        # A morph is rebuilt after the base buffer, so it has to follow the
        # base decision and must not overwrite the base report the node shows.
        base_sink = {'policy_used': 'equal', 'written': True}
        base = dict(policy=tangent_weld.POLICY_AUTO, report_sink=base_sink, measure=True)
        morph = exact_options_for_shape_key(base)
        # A morph has no channel of its own, so it follows the base decision.
        self.assertEqual(morph['policy'], 'equal')
        self.assertFalse(morph['reference'])
        self.assertFalse(morph['measure'])
        self.assertFalse(morph['measure_only'])
        self.assertIsNot(morph['report_sink'], base_sink)
        self.assertEqual(base_sink, {'policy_used': 'equal', 'written': True})
        # Without a base report the default family is used.
        self.assertEqual(
            exact_options_for_shape_key(dict(policy=tangent_weld.POLICY_AUTO))['policy'],
            tangent_weld.WEIGHTS[0])
        # A hair row that kept the imported channel keeps it on the morph too.
        hair_base = dict(policy=tangent_weld.POLICY_HAIR,
                         report_sink={'policy_used': tangent_weld.POLICY_KEEP})
        self.assertEqual(exact_options_for_shape_key(hair_base)['policy'],
                         tangent_weld.POLICY_KEEP)

    def test_layout_validation_rejects_what_the_weld_cannot_read(self):
        # Validation runs before any temporary copy exists, so a layout the
        # verified rule cannot read has to fail loudly and early.
        self.assertEqual(validate_exact_layout(DTYPE, 'GIMI', dict(policy='angle')), 'TANGENT')
        # The verified weld keys on float32 bit patterns.
        wide = numpy.dtype([('POSITION', 'f8', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4)])
        with self.assertRaises(ValueError):
            validate_exact_layout(wide, 'GIMI', dict(policy='angle'))
        # AUTO, the hair preset and the stored-normal family all read NORMAL.
        no_normal = numpy.dtype([('POSITION', 'f4', 3), ('TANGENT', 'f4', 4)])
        with self.assertRaises(ValueError):
            validate_exact_layout(no_normal, 'GIMI', dict(policy=tangent_weld.POLICY_AUTO))
        with self.assertRaises(ValueError):
            validate_exact_layout(no_normal, 'GIMI', dict(policy=tangent_weld.POLICY_HAIR))
        # An explicit geometric family does not need NORMAL at all.
        self.assertEqual(validate_exact_layout(no_normal, 'GIMI', dict(policy='equal')), 'TANGENT')


class BufferDispatchTests(unittest.TestCase):
    """The real buffer helper, including the raw-attribute reference check.

    The helper is where a preset other than GIMI could accidentally reach the
    verified branch, and where a mesh without the imported attribute could be
    measured against a Blender tangent it never shipped.
    """

    def setUp(self):
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)
        GlobalConfig.logic_name = LogicName.GIMI
        # A real mesh and object, because the reference check reads attributes
        # off the mesh and the colour pass reads an object property.
        self.mesh = bpy.data.meshes.new('gimi_tangent_mesh')
        self.mesh.from_pydata(POSITIONS.tolist(), [], TRIANGLES.tolist())
        self.obj = bpy.data.objects.new('gimi_tangent_obj', self.mesh)
        self.addCleanup(bpy.data.meshes.remove, self.mesh)
        self.addCleanup(bpy.data.objects.remove, self.obj, do_unlink=True)

    def test_raw_attribute_decides_whether_auto_has_a_reference(self):
        game = game_type()
        # A mesh without the imported attribute has nothing to score against.
        self.assertFalse(ObjBufferHelper._has_raw_tangent_reference(self.obj, game))
        store_raw_bytes(self.mesh, RAW_TANGENT_ATTRIBUTE_PREFIX, fan_buffer()['TANGENT'], 16)
        self.assertTrue(ObjBufferHelper._has_raw_tangent_reference(self.obj, game))
        # A caller without a mesh simply has no reference.
        self.assertFalse(ObjBufferHelper._has_raw_tangent_reference({'x': 1}, game))

    def test_the_imported_attribute_survives_the_export_copy_and_join(self):
        # A live export copies every part and joins the copies before the policy
        # runs.  If the attribute were lost there, AUTO would silently fall back
        # to the default family on every real export and the node would report
        # a result nobody could trust.
        from MIMIBlender.utils.obj_utils import ObjUtils

        game = game_type()
        source_bytes = fan_buffer()['TANGENT'].tobytes()
        store_raw_bytes(self.mesh, RAW_TANGENT_ATTRIBUTE_PREFIX, fan_buffer()['TANGENT'], 16)
        bpy.context.scene.collection.objects.link(self.obj)
        copy = ObjUtils.copy_object(context=bpy.context, obj=self.obj,
                                    name='gimi_tangent_copy',
                                    collection=bpy.context.scene.collection)
        copy_name = copy.name
        self.addCleanup(
            lambda: bpy.data.objects.remove(bpy.data.objects[copy_name], do_unlink=True)
            if copy_name in bpy.data.objects else None)
        ObjUtils.join_objects(bpy.context, [self.obj, copy])
        self.assertTrue(ObjBufferHelper._has_raw_tangent_reference(self.obj, game))
        # The payload has to survive as well, not only the attribute name.
        loaded = load_raw_bytes(self.obj.data, RAW_TANGENT_ATTRIBUTE_PREFIX, 16)
        self.assertEqual(loaded.shape, (2 * len(POSITIONS), 16))
        self.assertEqual(loaded[:len(POSITIONS)].tobytes(), source_bytes)

    def test_exact_policy_routes_through_the_verified_rebuild(self):
        # The end-to-end path of an AUTO row: the helper notices the imported
        # attribute, passes the reference flag on, and writes the measured rule.
        game = game_type()
        vb = fan_buffer(stored=generated_channel('equal'))
        store_raw_bytes(self.mesh, RAW_TANGENT_ATTRIBUTE_PREFIX, vb['TANGENT'], 16)
        sink = {}
        result = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE,
            dict(policy=tangent_weld.POLICY_AUTO, report_sink=sink))
        # The raw attribute is present, so AUTO really measured the channel.
        self.assertTrue(sink['reference'])
        self.assertIn(sink['policy_used'], ('equal', 'angle_area'))
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='equal')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)

    def test_exact_policy_still_honours_the_legacy_color_recalculation(self):
        # Only TANGENT is owned by the policy; COLOR keeps the legacy global
        # and per-object behaviour so enabling it still works on these rows.
        game = game_type(with_color=True)
        self.obj['3DMigoto:RecalculateCOLOR'] = True
        vb = fan_buffer()
        result = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, dict(policy='angle'))
        expected = tangent_weld.welded_directions(POSITIONS, TRIANGLES, weights='angle')
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED], atol=1e-6)
        self.assertFalse(numpy.array_equal(result['COLOR'], vb['COLOR']))
        # The alpha channel survives the legacy colour pass.
        numpy.testing.assert_array_equal(result['COLOR'][:, 3], vb['COLOR'][:, 3])

    def test_a_non_gimi_preset_never_reaches_the_exact_branch(self):
        # A row left over in a blueprint of another preset must be ignored, so
        # the bytes of that preset stay exactly what they were.
        GlobalConfig.logic_name = LogicName.SRMI
        game = game_type()
        vb = fan_buffer()
        expected = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, {'mode': 'OFF'})
        actual = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, {'mode': 'OFF', 'policy': 'angle'})
        self.assertEqual(actual.tobytes(), expected.tobytes())


class ExportPipelineTests(unittest.TestCase):
    """One SubMeshModel built the way an export builds it."""

    def test_base_and_morph_both_carry_the_verified_weld(self):
        # The real pipeline joins, triangulates and deduplicates before the
        # policy runs, so this case checks the weld on the exported vertices
        # rather than on the Blender mesh, and checks the morph too.
        from MIMIBlender.model.draw_call_model import DrawCallModel
        from MIMIBlender.model.submesh_model import SubMeshModel

        GlobalConfig.logic_name = LogicName.GIMI
        mesh = bpy.data.meshes.new('gimi_tangent_pipeline')
        mesh.from_pydata(POSITIONS[:6].tolist(), [], TRIANGLES.tolist())
        obj = bpy.data.objects.new('gimi_tangent_pipeline', mesh)
        bpy.context.scene.collection.objects.link(obj)
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)
        mesh.uv_layers.new(name='TEXCOORD.xy').data.foreach_set('uv', [0, 0, 1, 0, 0, 1] * 2)
        obj.shape_key_add(name='Basis')
        bend = obj.shape_key_add(name='Bend')
        bend.data[2].co.z = 1
        source = [tuple(vertex.co) for vertex in mesh.vertices]
        source_shape = [tuple(vertex.co) for vertex in bend.data]

        elements = [dict(SemanticName=name, SemanticIndex=0, Format=fmt, ByteWidth=width,
                         Category=category)
                    for name, fmt, width, category in (
                        ('POSITION', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('NORMAL', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('TANGENT', 'R32G32B32A32_FLOAT', 16, 'Position'),
                        ('TEXCOORD', 'R32G32_FLOAT', 8, 'Texcoord'))]
        metadata = SimpleNamespace(MatchCS='', MatchUAVBytes=0,
                                   JsonDict={'CategoryBufferList': [{'D3D11ElementList': elements}]})
        # mode stays LEGACY on purpose: the exact policy must not depend on the
        # blueprint-level MODERN switch.
        sink = {}
        options = dict(mode='LEGACY', policy='angle', weld='BITWISE', precision=8,
                       w_mode='GAME_MINUS_ONE', report_sink=sink)
        draw = DrawCallModel(obj_name=obj.name, submesh_name='LOD0.12345678-0')
        with patch('MIMIBlender.model.submesh_model.MMTWorkSpace.check_and_get_submesh_json_path',
                   return_value='fixture.json'), \
             patch('MIMIBlender.model.submesh_model.SubmeshJson', return_value=metadata), \
             patch('MIMIBlender.utils.export_utils.BlueprintExportHelper.'
                   'get_current_shapekeyname_mkey_dict', return_value={'Bend': SimpleNamespace()}):
            model = SubMeshModel(drawcall_model_list=[draw], outline_options=options)

        dtype = category_dtype(model.d3d11_game_type, 'Position')
        base = numpy.frombuffer(model.category_buffer_dict['Position'].tobytes(), dtype=dtype)
        triangles = numpy.asarray(model.ib, dtype=numpy.int64).reshape(-1, 3)
        used = numpy.unique(triangles)
        # The base buffer carries the weld of the exported positions.
        expected = tangent_weld.welded_directions(base['POSITION'], triangles, weights='angle')
        numpy.testing.assert_allclose(base['TANGENT'][used, :3], expected[used], atol=1e-6)
        numpy.testing.assert_array_equal(base['TANGENT'][used, 3], -1.0)
        # The morph is rebuilt with the same policy on the deformed positions,
        # so it differs from the base instead of reverting to a raw tangent.
        shape = model.shape_key_buffer_dict['Bend'].element_vertex_ndarray
        shape_expected = tangent_weld.welded_directions(
            shape['POSITION'], triangles, weights='angle')
        numpy.testing.assert_allclose(
            shape['TANGENT'][used, :3], shape_expected[used], atol=1e-6)
        self.assertFalse(numpy.allclose(
            base['TANGENT'][used, :3], shape['TANGENT'][used, :3], atol=1e-6))
        # The report reached the option sink the node reads back.
        self.assertEqual(sink['policy_used'], 'angle')
        self.assertTrue(sink['written'])
        # The source mesh and its shape key are untouched.
        self.assertEqual(source, [tuple(vertex.co) for vertex in mesh.vertices])
        self.assertEqual(source_shape, [tuple(vertex.co) for vertex in bend.data])


def _run(case):
    """Run one test case class and return its result."""
    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(case))


try:
    # Every class runs even when an earlier one failed, so one Blender start
    # reports the whole picture instead of only the first broken group.
    results = [_run(case) for case in (PolicyNodeTests, ExactRebuildTests,
                                       BufferDispatchTests, ExportPipelineTests)]
    if not all(item.wasSuccessful() for item in results):
        raise AssertionError('GIMI TANGENT policy regressions failed')
finally:
    addon.unregister()

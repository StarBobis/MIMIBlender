"""Blender-side regressions of the HIMI and SRMI per-Submesh TANGENT policy.

    blender --background --factory-startup --python-exit-code 1 \
        --python tools/test_game_tangent_policy_blender.py

The rule maths itself needs no Blender: it was verified offline against every
shipped mesh of both games.  This file covers everything that does need
``bpy``: the two socketless nodes, the Add-menu submenu, the option resolution
the export hands to every SubMeshModel, the buffer dispatch, and the report
that travels back into the node rows.

The fixture is deliberately asymmetric, so a wrong weld key or a wrong weight
family cannot pass by accident: on a symmetric shape every family agrees, which
would make the whole suite meaningless.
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

from MIMIBlender.blueprint import blueprint_node_menu as menu
from MIMIBlender.blueprint import blueprint_node_tangent_policy
from MIMIBlender.blueprint import tangent_policy as policy
from MIMIBlender.blueprint.blueprint_node_base import MIMIBlueprintTree
from MIMIBlender.blueprint.blueprint_node_tangent_policy import MIMI_UL_TangentPolicyRows
from MIMIBlender.common.global_config import GlobalConfig, LogicName
from MIMIBlender.common.obj_buffer_helper import ObjBufferHelper
from MIMIBlender.common.raw_vertex_attributes import (RAW_TANGENT_ATTRIBUTE_PREFIX,
                                                      load_raw_bytes, store_raw_bytes)
from MIMIBlender.utils import himi_tangent, himi_tangent_poly, outline_utils, srmi_tangent
from MIMIBlender.utils.outline_utils import (game_options_for_shape_key,
                                             game_tangent_uv_field,
                                             game_tangent_uv_readable,
                                             game_tangent_uv_values,
                                             rebuild_outline,
                                             rebuild_outline_for_options,
                                             rebuild_tangent_game,
                                             validate_game_tangent_layout)


PRESETS = ('HIMI', 'SRMI')

DTYPE = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4),
                     ('TEXCOORD', 'f4', 2), ('COLOR', 'u1', 4)])

# The same layout with the UV set stored the way a UNORM16 game type stores it.
# A rebuild has to decode it instead of refusing the Submesh or reading the raw
# integers as UVs.
QUANTIZED_DTYPE = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                               ('TANGENT', 'f4', 4), ('TEXCOORD', 'u2', 2),
                               ('COLOR', 'u1', 4)])

# An asymmetric fan.  The two triangles share the origin bit for bit, so the
# position weld merges them, while their corner angles and their UV areas
# differ, so every weight family disagrees about that position.  The second
# triangle is not coplanar with the first one and its UV triangle is mirrored,
# so the two UV derivative families disagree there as well.  The seventh vertex
# is referenced by no triangle, which is what a loose point looks like after a
# user edit.
POSITIONS = numpy.array([
    [0.0, 0.0, 0.0],
    [1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [0.0, 0.0, 0.0],
    [2.0, 0.0, 0.0],
    [1.0, 1.0, 1.0],
    [5.0, 5.0, 5.0],
], dtype=numpy.float32)

# UVs chosen so that the first triangle maps u to +X and the second one maps u
# to the (1, 1, 1) diagonal; both determinants are far from zero, so neither
# triangle is dropped as degenerate.
UVS = numpy.array([
    [0.0, 0.0],
    [1.0, 0.0],
    [0.0, 1.0],
    [0.0, 0.0],
    [2.0, 1.0],
    [1.0, 0.0],
    [0.5, 0.5],
], dtype=numpy.float32)

TRIANGLES = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
USED = numpy.unique(TRIANGLES)
# Every rule orthogonalises against the stored shading normal.
NORMALS = numpy.tile(numpy.array([0.0, 0.0, 1.0]), (len(POSITIONS), 1))

# A flat quad in the XY plane for the export pipeline cases.  Every corner
# normal of a flat mesh is +Z, so a channel that copies the normal is exactly
# reproducible there without any custom normal setup.
FLAT_POSITIONS = numpy.array([
    [0.0, 0.0, 0.0],
    [1.0, 0.0, 0.0],
    [0.0, 1.0, 0.0],
    [1.0, 1.0, 0.0],
], dtype=numpy.float32)
FLAT_UVS = numpy.array([
    [0.0, 0.0],
    [1.0, 0.0],
    [0.0, 1.0],
    [1.0, 1.0],
], dtype=numpy.float32)
FLAT_TRIANGLES = numpy.array([[0, 1, 2], [1, 3, 2]], dtype=numpy.int64)

# What the fan fixture is built to separate:
#
# * PART2 and LEGACY (HI3) both read the UV derivative, but PART2 welds on
#   (position, uv) and weights by corner angle times UV area while LEGACY is
#   unweighted and per vertex, so the shared origin comes out as one blend in
#   PART2 and as two different vectors in LEGACY.
# * The three smooth families (HSR) and SMOOTH_FACE (HI3) weld the face
#   normals; they differ only in how the two corners at the origin are
#   weighted, which is exactly what a wrong weight mode would get wrong.
# * UV_TANGENT (HSR) reads the UV derivative, and COPY_NORMAL (HSR) and
#   SMOOTH_STORED (HI3) read the NORMAL channel instead of the geometry, so
#   they cannot be confused with a welded face normal on this mesh.
# * No family produces the default (0, 1, 0) channel, which is what the cases
#   that expect "nothing reproduces it" need.
#
# The flat quad is the opposite: every corner normal is the same vector, so a
# channel that copies the normal is exactly reproducible there, which is what
# the export pipeline cases need in order to reach an established AUTO row.


def module_for(preset):
    """Return the measured rule module of one preset."""
    return himi_tangent if preset == 'HIMI' else srmi_tangent


def fan_buffer(channel=None, w=1.0):
    """Return a structured vertex buffer of the fan.

    ``channel`` replaces the whole TANGENT field, which is how a case builds a
    channel that one family really generated.  The default channel is a real
    tangent that no family of either game produces, so a rebuild that claims to
    reproduce it would be a bug.
    """
    vb = numpy.zeros(len(POSITIONS), dtype=DTYPE)
    vb['POSITION'] = POSITIONS
    vb['NORMAL'] = (0.0, 0.0, 1.0)
    vb['TANGENT'] = (0.0, 1.0, 0.0, w)
    vb['TEXCOORD'] = UVS
    vb['COLOR'] = (10, 20, 30, 73)
    if channel is not None:
        vb['TANGENT'] = channel
    return vb


def generated_channel(preset, family):
    """Return the channel one family would have written for the fan.

    Building the reference with the rule module keeps the expectation honest:
    the buffer path has to reproduce what the rule itself produced, including
    the float32 rounding the destination field performs.
    """
    module = module_for(preset)
    generated = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                               UVS.astype(numpy.float64), TRIANGLES, family)
    return generated.astype(numpy.float32)


def quantized_buffer():
    """Return the fan with its UV set stored the way UNORM16 stores it.

    The export conversion is ``round(clip(u, 0, 1) * 65535)``, so the decoded
    UVs are the ones the rules have to see; a value outside 0..1 is clipped,
    which is exactly why the expectation is rebuilt from the decoded field.
    """
    vb = numpy.zeros(len(POSITIONS), dtype=QUANTIZED_DTYPE)
    vb['POSITION'] = POSITIONS
    vb['NORMAL'] = (0.0, 0.0, 1.0)
    vb['TANGENT'] = (0.0, 1.0, 0.0, 1.0)
    vb['TEXCOORD'] = numpy.rint(numpy.clip(UVS, 0.0, 1.0) * 65535.0).astype(numpy.uint16)
    vb['COLOR'] = (10, 20, 30, 73)
    return vb


def game_type(with_color=False):
    """Return the small game-type double the buffer helpers read.

    Only the attributes the policy path touches are provided, so a change that
    starts reading something else from the real game type shows up here as a
    failure instead of passing silently.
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


class _FakeOperatorProperties(SimpleNamespace):
    """A stand-in for the properties an operator entry returns.

    A menu entry assigns ``type`` to the result of ``node.add_node``, so the
    assignment has to be recorded instead of silently landing on a namespace.
    """

    def __setattr__(self, name, value):
        self.__dict__.setdefault('assigned', {})[name] = value
        super().__setattr__(name, value)


class _FakeLayout:
    """A layout double that validates every property and operator it is given.

    Blender cannot draw a node in a background run, so this stands in for the
    real ``UILayout``.  It fails on a property, an operator or a submenu that
    does not exist, which is the mistake a panel would otherwise hide until a
    user opens it, and it records what was drawn so a case can tell the
    collapsed view from the expanded one.
    """

    def __init__(self):
        self.calls = []
        self.entries = []

    def row(self, *args, **kwargs):
        return self

    def column(self, *args, **kwargs):
        return self

    def box(self, *args, **kwargs):
        return self

    def label(self, *args, **kwargs):
        self.calls.append(('label', str(kwargs.get('text', ''))))
        return self

    def separator(self, *args, **kwargs):
        self.calls.append(('separator', ''))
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
        entry = _FakeOperatorProperties()
        self.calls.append(('operator', bl_idname))
        self.entries.append(entry)
        return entry

    def menu(self, bl_idname, *args, **kwargs):
        # A submenu that was never registered would silently do nothing in a
        # real editor, so its presence in bpy.types is checked here.
        getattr(bpy.types, bl_idname)
        self.calls.append(('menu', bl_idname))
        return self

    def template_list(self, *args, **kwargs):
        self.calls.append(('template_list', ''))
        return self


class PolicyNodeTests(unittest.TestCase):
    """The two socketless nodes, their rows and the collector that finds them.

    The nodes are never reached by the object traversal of a blueprint, so the
    collector and the option resolution are the parts that can break silently.
    """

    def setUp(self):
        # Every case restores the preset afterwards, so one case cannot leak its
        # preset into the next one.
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)
        self.tree = bpy.data.node_groups.new('game_tangent_fixture', MIMIBlueprintTree.bl_idname)
        self.addCleanup(bpy.data.node_groups.remove, self.tree)

    def _node(self, preset):
        """Return a fresh policy node of one preset on the fixture tree."""
        GlobalConfig.logic_name = preset
        return self.tree.nodes.new(policy.node_id_for(preset))

    def test_node_defaults_and_every_policy_value(self):
        # The defaults are the safe ones: measuring on export, and a share that
        # a candidate must reach before the row calls it established.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            self.assertTrue(node.enabled)
            self.assertTrue(node.measure_on_export)
            self.assertAlmostEqual(node.auto_min_share, module.DEFAULT_MIN_SHARE)
            # The advanced panel starts closed, so the node only shows the rule
            # list until the user asks for the rest.
            self.assertFalse(node.show_advanced)
            row = node.rows.add()
            self.assertEqual(row.policy, module.POLICY_AUTO)
            # Every advertised rule and fourth-component mode must be
            # assignable, or a saved blueprint would fail to load its own rows.
            for value in policy.row_policies(preset):
                row.policy = value
                self.assertEqual(row.policy, value)
            # The fourth component is the one thing the simple rule does not
            # decide, so its modes have to round-trip as well.
            for value in policy.w_modes(preset):
                row.w_mode = value
                self.assertEqual(row.w_mode, value)
            # The two modes that copied the imported channel are gone from both
            # lists, and the dropdowns really refuse them.
            self.assertNotIn(module.POLICY_KEEP, policy.row_policies(preset))
            self.assertNotIn(module.W_KEEP_SOURCE, policy.w_modes(preset))
            with self.assertRaises(TypeError):
                row.policy = module.POLICY_KEEP
            with self.assertRaises(TypeError):
                row.w_mode = module.W_KEEP_SOURCE

    def test_the_dropdowns_are_the_lists_the_export_path_uses(self):
        # The node draws its dropdowns from these callbacks while the export
        # path reads row_policies()/w_modes().  A hand-copied list that drifted
        # would make a row mean another rule than the one it shows, and the
        # stored integer index would move with it.
        for preset, policy_items, w_items in (
                ('HIMI', blueprint_node_tangent_policy._himi_policy_items,
                 blueprint_node_tangent_policy._himi_w_items),
                ('SRMI', blueprint_node_tangent_policy._srmi_policy_items,
                 blueprint_node_tangent_policy._srmi_w_items)):
            self.assertEqual([entry[0] for entry in policy_items(None, None)],
                             list(policy.row_policies(preset)))
            self.assertEqual([entry[0] for entry in w_items(None, None)],
                             list(policy.w_modes(preset)))
            # Every drawn entry carries a label and a description, so a rule the
            # list gained later cannot show up as a bare identifier.
            for entry in policy_items(None, None) + w_items(None, None):
                self.assertTrue(entry[1] and entry[2], entry)

    def test_a_row_saved_with_another_rule_list_is_read_through_the_old_list(self):
        # Blender persists a callback enum as an integer index, so a row written
        # before an entry was removed names another rule today.  The index is read
        # through the list this build replaced: a rule that still exists is written
        # back as itself, and only a rule the build removed falls back to the
        # measuring policy and says so.
        for preset in PRESETS:
            module = module_for(preset)
            node = self._node(preset)
            legacy = policy.legacy_row_policies(preset)
            current = policy.row_policies(preset)
            for index, name in enumerate(legacy):
                row = node.rows.add()
                row['policy'] = index
                row['policy_layout'] = policy.POLICY_LAYOUT_UNKNOWN
                row['w_layout'] = policy.POLICY_LAYOUT_UNKNOWN
                if name in current:
                    self.assertFalse(policy.migrate_row(row, preset), name)
                    self.assertEqual(row.policy, name)
                    self.assertFalse(row.policy_migrated)
                else:
                    # KEEP is the one rule this build removed.
                    self.assertEqual(name, module.POLICY_KEEP)
                    self.assertTrue(policy.migrate_row(row, preset))
                    self.assertEqual(row.policy, module.POLICY_AUTO)
                    self.assertTrue(row.policy_migrated)
                self.assertEqual(row.policy_layout, policy.POLICY_LAYOUT_CURRENT)
                # The reset happens once; the second pass has nothing left to do.
                self.assertFalse(policy.migrate_row(row, preset))

            # The fourth component had its own list, and KEEP_SOURCE sat second,
            # so every mode behind it moved down by one.
            legacy_w = policy.legacy_w_modes(preset)
            current_w = policy.w_modes(preset)
            for index, name in enumerate(legacy_w):
                row = node.rows.add()
                row['w_mode'] = index
                row['policy_layout'] = policy.POLICY_LAYOUT_UNKNOWN
                row['w_layout'] = policy.POLICY_LAYOUT_UNKNOWN
                if name in current_w:
                    self.assertFalse(policy.migrate_row(row, preset), name)
                    self.assertEqual(row.w_mode, name)
                else:
                    self.assertEqual(name, module.W_KEEP_SOURCE)
                    self.assertTrue(policy.migrate_row(row, preset))
                    self.assertEqual(row.w_mode, module.W_MODES[0])
                    self.assertTrue(row.policy_migrated)
                self.assertEqual(row.w_layout, policy.POLICY_LAYOUT_CURRENT)

            # Touching one dropdown must not claim that the other one was written
            # by the current list: a row whose rule index is still stale has to be
            # re-read even after its fourth component was re-picked.
            stale = node.rows.add()
            stale['policy'] = 3
            stale['policy_layout'] = policy.POLICY_LAYOUT_UNKNOWN
            stale['w_layout'] = policy.POLICY_LAYOUT_UNKNOWN
            stale.w_mode = module.W_MODES[-1]
            self.assertEqual(stale.policy_layout, policy.POLICY_LAYOUT_UNKNOWN)
            self.assertEqual(stale.w_layout, policy.POLICY_LAYOUT_CURRENT)
            self.assertFalse(policy.migrate_row(stale, preset))
            self.assertEqual(stale.policy, module.POLICY_REBUILD)

            # A row written by the build that still had KEEP carries the older
            # marker value, and it has to be read through the old list too.
            older = node.rows.add()
            older['policy'] = 4
            older['policy_layout'] = policy.POLICY_LAYOUT_LEGACY
            older['w_layout'] = policy.POLICY_LAYOUT_LEGACY
            self.assertFalse(policy.migrate_row(older, preset))
            self.assertEqual(older.policy, legacy[4])
            self.assertFalse(older.policy_migrated)
            self.assertEqual(older.policy_layout, policy.POLICY_LAYOUT_CURRENT)

            # Picking a rule clears the notice that asked for one.
            reset = node.rows.add()
            reset['policy'] = 2
            reset['policy_layout'] = policy.POLICY_LAYOUT_UNKNOWN
            self.assertTrue(policy.migrate_row(reset, preset))
            self.assertTrue(reset.policy_migrated)
            reset.policy = module.POLICY_REBUILD
            self.assertFalse(reset.policy_migrated)

            # A row that stored the first entry is AUTO under every list this
            # add-on ever had, so it only gains the marker.
            fresh = node.rows.add()
            fresh['policy_layout'] = policy.POLICY_LAYOUT_UNKNOWN
            self.assertFalse(policy.migrate_row(fresh, preset))
            self.assertFalse(fresh.policy_migrated)
            self.assertEqual(fresh.policy, module.POLICY_AUTO)

            # A row the node itself wrote keeps its rule.
            picked = node.rows.add()
            picked.policy = module.FAMILIES[-1]
            self.assertFalse(policy.migrate_row(picked, preset))
            self.assertEqual(picked.policy, module.FAMILIES[-1])

    def test_the_add_menu_entry_draws_simplified_node_for_gimi_himi_and_wwmi(self):
        for preset in (LogicName.GIMI, LogicName.HIMI, LogicName.WWMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            menu._draw_tangent_recalc_entry(layout)
            added = [entry.assigned.get('type') for entry in layout.entries]
            self.assertEqual(added, ['MIMINode_Outline_Tangent_Recalc'])
        for preset in (LogicName.SRMI, LogicName.ZZMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            menu._draw_tangent_recalc_entry(layout)
            self.assertEqual(layout.entries, [])
        self.assertIsNotNone(self.tree.nodes.new('MIMINode_Outline_Tangent_Recalc'))

    def test_the_real_add_menu_draws_simplified_node_entry(self):
        space = None
        for screen in bpy.data.screens:
            for area in screen.areas:
                if area.type != 'NODE_EDITOR':
                    continue
                for candidate in area.spaces:
                    if isinstance(candidate, bpy.types.SpaceNodeEditor):
                        space = candidate
                        break
        self.assertIsNotNone(space)
        previous_tree_type = space.tree_type
        self.addCleanup(setattr, space, 'tree_type', previous_tree_type)
        space.tree_type = 'MIMIBlueprintTreeType'
        context = SimpleNamespace(space_data=space)
        for preset in (LogicName.GIMI, LogicName.HIMI, LogicName.WWMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            menu.draw_node_add_menu(SimpleNamespace(layout=layout), context)
            added = [entry.assigned.get('type') for entry in layout.entries]
            self.assertIn('MIMINode_Outline_Tangent_Recalc', added)
        for preset in (LogicName.SRMI, LogicName.ZZMI):
            GlobalConfig.logic_name = preset
            layout = _FakeLayout()
            menu.draw_node_add_menu(SimpleNamespace(layout=layout), context)
            added = [entry.assigned.get('type') for entry in layout.entries]
            self.assertNotIn('MIMINode_Outline_Tangent_Recalc', added)
        # A space of another tree type draws no blueprint entry at all.
        space.tree_type = previous_tree_type
        layout = _FakeLayout()
        menu.draw_node_add_menu(SimpleNamespace(layout=layout), context)
        self.assertEqual(layout.calls, [])

    def test_a_skipped_measurement_is_reported_as_such(self):
        # Measuring switched off is neither a missing channel nor a channel no
        # rule reproduces, so the row and its hint have to say which one it is.
        for preset in PRESETS:
            module = module_for(preset)
            node = self._node(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            policy.write_report([node], {'submesh': 'LOD0.12345678-0',
                                         'class': policy.CLASS_BODY,
                                         'reference': True, 'best': None,
                                         'policy_used': module.DEFAULT_FAMILY,
                                         'measure_disabled': True}, preset)
            self.assertTrue(row.measured)
            self.assertTrue(row.has_reference)
            self.assertTrue(row.measure_skipped)
            self.assertFalse(row.established)
            # Nothing was scored, so the row names the rule that really went out
            # instead of claiming that the imported channel survived.
            self.assertEqual(row.recommended_policy, module.DEFAULT_FAMILY)
            layout = _FakeLayout()
            # The hint text goes through tr(); forcing the key keeps the case
            # independent of the language this run happens to use.
            with patch('MIMIBlender.blueprint.blueprint_node_tangent_policy.tr',
                       lambda text: text):
                node._draw_row_hint(layout, row, module)
            labels = [text for kind, text in layout.calls if kind == 'label']
            self.assertIn("Measuring is off, so nothing was scored and %s was written"
                          % module.DEFAULT_FAMILY, labels)
            self.assertFalse([text for text in labels if 'No rule established' in text])

    def test_a_row_whose_rule_contradicts_the_slot_names_what_went_out(self):
        # When no rule of the kind the slot stores could be built, nothing the
        # data measured may be recommended: the row names the rule that really
        # went out and says that it derives the other kind of vector.
        for preset in PRESETS:
            module = module_for(preset)
            node = self._node(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            policy.write_report([node], {'submesh': 'LOD0.12345678-0',
                                         'class': policy.CLASS_BODY,
                                         'reference': True,
                                         'slot': module.SLOT_TANGENT,
                                         'best': {'family': module.FAMILIES[-1],
                                                  'exact': 0.4, 'median': 1e-3},
                                         'best_for_slot': None,
                                         'kind_mismatch': True,
                                         'policy_used': module.FAMILIES[0],
                                         'written': True}, preset)
            self.assertTrue(row.kind_mismatch)
            self.assertFalse(row.established)
            # The overall best measured better, but it was not written, so it may
            # not be recommended.
            self.assertEqual(row.recommended_policy, module.FAMILIES[0])
            layout = _FakeLayout()
            with patch('MIMIBlender.blueprint.blueprint_node_tangent_policy.tr',
                       lambda text: text):
                node._draw_row_hint(layout, row, module)
            labels = [text for kind, text in layout.calls if kind == 'label']
            self.assertIn("No rule of the kind this Submesh stores could be built, so %s was written"
                          % module.FAMILIES[0], labels)

    def test_the_node_draws_both_views_without_a_missing_property(self):
        # The panel is the part of this node a user actually sees, and a
        # background run never draws it, so both views are drawn against a
        # layout that fails on a property or operator that does not exist.
        for preset in PRESETS:
            node = self._node(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            layout = _FakeLayout()
            # A list row is drawn by the UIList, not by the node itself.
            MIMI_UL_TangentPolicyRows.draw_item(
                SimpleNamespace(layout_type='DEFAULT'), bpy.context, layout,
                node, row, 0, node, 'rows')
            self.assertIn(('prop', 'policy'), layout.calls)
            # The collapsed node shows the rule list and never reaches the rest.
            layout = _FakeLayout()
            node.draw_buttons(bpy.context, layout)
            drawn = [name for kind, name in layout.calls if kind == 'prop']
            self.assertIn('enabled', drawn)
            self.assertIn('show_advanced', drawn)
            self.assertNotIn('auto_min_share', drawn)
            self.assertNotIn('w_mode', drawn)
            self.assertIn(('prop_search', 'submesh_name'), layout.calls)
            # Opening the advanced panel draws the thresholds and the buttons.
            node.show_advanced = True
            layout = _FakeLayout()
            node.draw_buttons(bpy.context, layout)
            drawn = [name for kind, name in layout.calls if kind == 'prop']
            for name in ('auto_min_share', 'measure_on_export', 'w_mode'):
                self.assertIn(name, drawn)
            operators = [name for kind, name in layout.calls if kind == 'operator']
            self.assertIn('mimi.tangent_policy_apply_recommendations', operators)
            self.assertIn('mimi.tangent_policy_clear_rows', operators)
            node.show_advanced = False

    def test_collector_reaches_a_group_and_skips_muted_nodes(self):
        # A muted or disabled node behaves like every other muted node.
        for preset in PRESETS:
            node = self._node(preset)
            node.mute = True
            disabled = self.tree.nodes.new(policy.node_id_for(preset))
            disabled.enabled = False
            # A Blender group keeps its own nodes, so the collector walks into it.
            group_tree = bpy.data.node_groups.new('game_tangent_group', MIMIBlueprintTree.bl_idname)
            self.addCleanup(bpy.data.node_groups.remove, group_tree)
            inner = group_tree.nodes.new(policy.node_id_for(preset))
            group_node = self.tree.nodes.new('SSMTBlueprintGroupNode')
            group_node.node_tree = group_tree
            found = policy.collect_policy_nodes(self.tree, preset)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].as_pointer(), inner.as_pointer())

    def test_resolve_options_gives_every_submesh_its_own_copy(self):
        # Every field of the row has to reach the option dict the export reads,
        # otherwise a row would silently fall back to a default somewhere.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            base = dict(mode='LEGACY', precision=8)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            row.policy = module.FAMILIES[0]
            row.w_mode = policy.w_modes(preset)[1]
            options = policy.resolve_options(
                base, 'LOD0.12345678-0', '', ['Body_LOD0'], [node], preset)
            self.assertEqual(options['policy'], module.FAMILIES[0])
            self.assertEqual(options['w_mode'], policy.w_modes(preset)[1])
            self.assertAlmostEqual(options['auto_min_share'], module.DEFAULT_MIN_SHARE)
            self.assertTrue(options['measure'])
            # The class is a label for the report, never an algorithm input.
            self.assertEqual(options['report_sink']['class'], policy.CLASS_BODY)
            # The blueprint-level dict must stay untouched: the caller hands the
            # very same dict to every SubMeshModel otherwise.
            self.assertEqual(base, dict(mode='LEGACY', precision=8))
            # A second Submesh gets its own dict and its own report container.
            other = policy.resolve_options(
                base, 'LOD0.12345678-1', '', ['Hair_LOD0'], [node], preset)
            self.assertNotIn('policy', other)
            self.assertIsNot(other, options)
            # INHERIT is the row that means "do not touch this Submesh".
            row.policy = policy.POLICY_INHERIT
            self.assertNotIn('policy', policy.resolve_options(
                base, 'LOD0.12345678-0', '', [], [node], preset))

    def test_measure_all_scores_every_submesh_without_a_row(self):
        # The Measure button is the only path that scores a Submesh with no row.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            measured = policy.resolve_options(
                dict(mode='MODERN'), 'LOD0.12345678-1', '', ['Body_LOD0'], [node],
                preset, measure_all=True)
            self.assertEqual(measured['policy'], module.POLICY_AUTO)
            self.assertTrue(measured['measure_only'])
            self.assertEqual(measured['report_sink']['class'], policy.CLASS_BODY)

    def test_write_report_updates_only_existing_rows_unless_asked(self):
        # An export may only refresh rows that already exist; adding rows is
        # the Measure button's job, so a blueprint never grows by surprise.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            report = {'submesh': 'LOD0.12345678-0', 'class': policy.CLASS_HAIR,
                      'reference': True, 'auto_min_share': 0.5,
                      'slot': module.SLOT_TANGENT,
                      'best': {'family': module.FAMILIES[0], 'exact': 0.93,
                               'median': 1.5e-6}}
            written = policy.write_report([node], report, preset)
            self.assertEqual(written.as_pointer(), row.as_pointer())
            self.assertTrue(row.measured)
            self.assertTrue(row.established)
            self.assertTrue(row.has_reference)
            self.assertEqual(row.recommended_policy, module.FAMILIES[0])
            self.assertEqual(row.submesh_class, policy.CLASS_HAIR)
            self.assertEqual(row.slot, module.SLOT_TANGENT)
            self.assertIn(module.FAMILIES[0], row.last_report)
            # A normal export never grows the blueprint.
            self.assertIsNone(policy.write_report(
                [node], dict(report, submesh='LOD0.12345678-9'), preset))
            self.assertEqual(len(node.rows), 1)
            # The Measure button does, on the node the user clicked.
            created = policy.write_report(
                [node], dict(report, submesh='LOD0.12345678-9'), preset,
                create_missing=True, prefer_node=node)
            self.assertEqual(len(node.rows), 2)
            self.assertEqual(created.policy, module.POLICY_AUTO)

    def test_a_row_without_a_reference_is_told_apart_from_a_failed_measurement(self):
        # Both rows end up "not established", but only one of them is a
        # statement about the data: the other was never scored at all.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            policy.write_report([node], {'submesh': 'LOD0.12345678-0',
                                         'class': policy.CLASS_BODY,
                                         'reference': False, 'best': None}, preset)
            self.assertTrue(row.measured)
            self.assertFalse(row.established)
            self.assertFalse(row.has_reference)
            # A scored channel that no rule reproduces keeps the reference flag.
            other = node.rows.add()
            other.submesh_name = 'LOD0.12345678-1'
            policy.write_report([node], {'submesh': 'LOD0.12345678-1',
                                         'class': policy.CLASS_BODY,
                                         'reference': True, 'auto_min_share': 0.5,
                                         'best': {'family': module.FAMILIES[0],
                                                  'exact': 0.24, 'median': 2.6e-3}},
                                preset)
            self.assertFalse(other.established)
            self.assertTrue(other.has_reference)

    def test_a_row_without_a_reference_keeps_its_pin(self):
        # "Not established" on a mesh with no imported channel is not a
        # statement about the data, so applying the recommendations must not
        # take the user's explicit rule away, and the hint has to name the
        # rule that really went out.
        for preset in PRESETS:
            module = module_for(preset)
            node = self._node(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            row.policy = module.FAMILIES[0]
            row.measured = True
            row.established = False
            row.has_reference = False
            bpy.ops.mimi.tangent_policy_apply_recommendations(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(row.policy, module.FAMILIES[0])
            written = policy.finalize_report(
                {'submesh': 'LOD0.12345678-0', 'reference': False, 'best': None,
                 'policy_used': module.FAMILIES[0], 'written': True}, preset)
            policy.write_report([node], written, preset)
            layout = _FakeLayout()
            with patch('MIMIBlender.blueprint.blueprint_node_tangent_policy.tr',
                       lambda text: text):
                node._draw_row_hint(layout, row, module)
            labels = [text for kind, text in layout.calls if kind == 'label']
            self.assertIn("No imported channel to measure; %s was written" % module.FAMILIES[0],
                          labels)

    def test_report_without_a_reference_is_never_established(self):
        # A mesh with no imported channel has no evidence, so the row must say
        # "not established" instead of recommending a rule it cannot support.
        for preset in PRESETS:
            module = module_for(preset)
            # The row still wrote, so the report names the rule that went out.
            report = {'submesh': 'x', 'reference': False, 'best': None,
                      'policy_used': module.DEFAULT_FAMILY, 'written': True}
            policy.finalize_report(report, preset)
            self.assertFalse(report['established'])
            self.assertEqual(report['recommended_policy'], module.DEFAULT_FAMILY)
            # The class summary groups by part and by the rule that was
            # established, so a Submesh nothing reproduces is counted under "-".
            hair = dict(report, **{'class': policy.CLASS_HAIR})
            body = dict(report, **{'class': policy.CLASS_BODY})
            body['best'] = {'family': module.FAMILIES[-1], 'exact': 0.9, 'median': 0.0}
            body['reference'] = True
            summary = policy.class_summary([hair, body], preset)
            self.assertEqual(summary[policy.CLASS_HAIR], {'-': 1})
            self.assertEqual(summary[policy.CLASS_BODY], {module.FAMILIES[-1]: 1})

    def test_operators_manage_rows_and_apply_recommendations(self):
        # The buttons are the only way a user edits rows, so each one is
        # exercised through bpy.ops exactly as the panel calls it.
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            add = bpy.ops.mimi.tangent_policy_add_row(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(add, {'FINISHED'})
            self.assertEqual(len(node.rows), 1)
            row = node.rows[0]
            row.submesh_name = 'LOD0.12345678-0'
            # A pinned rule the data supports is replaced by the measured one.
            row.policy = module.FAMILIES[-1]
            row.measured = True
            row.established = True
            row.has_reference = True
            row.recommended_policy = module.FAMILIES[0]
            # A pinned rule the measurement does not support follows the best
            # measured rule instead, because the export writes either way.  Both
            # rows were scored, which is what separates them from a mesh that
            # carries no imported channel at all.
            pinned = node.rows.add()
            pinned.submesh_name = 'LOD0.12345678-1'
            pinned.policy = module.FAMILIES[0]
            pinned.measured = True
            pinned.established = False
            pinned.has_reference = True
            pinned.recommended_policy = module.FAMILIES[-1]
            bpy.ops.mimi.tangent_policy_apply_recommendations(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(row.policy, module.FAMILIES[0])
            self.assertEqual(pinned.policy, module.FAMILIES[-1])
            # An unmeasured row is left exactly as the user set it.
            untouched = node.rows.add()
            untouched.submesh_name = 'LOD0.12345678-2'
            untouched.policy = module.FAMILIES[1]
            bpy.ops.mimi.tangent_policy_apply_recommendations(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(untouched.policy, module.FAMILIES[1])
            # Removing the selected row keeps the selection inside the list.
            node.row_index = 0
            bpy.ops.mimi.tangent_policy_remove_row(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(len(node.rows), 2)
            self.assertLessEqual(node.row_index, len(node.rows) - 1)
            bpy.ops.mimi.tangent_policy_clear_rows(
                tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(len(node.rows), 0)

    def test_fill_rows_prefills_the_list_without_resetting_a_choice(self):
        # Filling is how a normal user gets the list, and it may only add what
        # is missing: a Submesh the user already configured keeps its rule.
        from MIMIBlender.blueprint.blueprint_export_helper import BlueprintExportHelper

        names = ['LOD0.12345678-0.Hair', 'LOD0.12345678-1.Body']
        for preset in PRESETS:
            node = self._node(preset)
            module = module_for(preset)
            with patch.object(BlueprintExportHelper, 'get_tree_submesh_names', return_value=names):
                bpy.ops.mimi.tangent_policy_fill_rows(
                    tree_name=self.tree.name, node_name=node.name)
            self.assertEqual([row.submesh_name for row in node.rows], names)
            self.assertEqual(node.rows[0].policy, module.POLICY_AUTO)
            node.rows[1].policy = module.FAMILIES[1]
            with patch.object(BlueprintExportHelper, 'get_tree_submesh_names', return_value=names):
                bpy.ops.mimi.tangent_policy_fill_rows(
                    tree_name=self.tree.name, node_name=node.name)
            self.assertEqual(len(node.rows), 2)
            self.assertEqual(node.rows[1].policy, module.FAMILIES[1])

    def test_measure_operator_refuses_another_preset(self):
        # The rules were measured on their own game, so another preset must not
        # be scored against them.  An operator that reports an ERROR makes
        # bpy.ops raise, so the refusal is observed as an exception.
        node = self._node('HIMI')
        GlobalConfig.logic_name = LogicName.GIMI
        with self.assertRaises(RuntimeError):
            bpy.ops.mimi.tangent_policy_measure(
                tree_name=self.tree.name, node_name=node.name)

    def test_model_resolves_and_warns_through_the_game_nodes(self):
        from MIMIBlender.model.blueprint_model import BluePrintModel

        for preset in PRESETS:
            GlobalConfig.logic_name = preset
            node = self._node(preset)
            module = module_for(preset)
            row = node.rows.add()
            row.submesh_name = 'LOD0.12345678-0'
            row.policy = module.FAMILIES[0]
            model = BluePrintModel.__new__(BluePrintModel)
            model.outline_options = {'mode': 'LEGACY'}
            model.outline_tangent_nodes = []
            model.gimi_tangent_nodes = None
            model.game_tangent_nodes = [node]
            model.game_tangent_measure_only = False
            model.game_tangent_measure_node = None
            options = model._resolve_outline_options(None, 'LOD0.12345678-0', [])
            if preset == 'SRMI':
                # SRMI now always resolves through the built-in automatic policy.
                self.assertEqual(options['policy'], srmi_tangent.POLICY_AUTO)
            else:
                self.assertEqual(options['policy'], module.FAMILIES[0])
            self.assertEqual(model.outline_options, {'mode': 'LEGACY'})
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                model._warn_unmatched_tangent_rows({'LOD0.99999999-0'})
            self.assertIn('LOD0.12345678-0', stream.getvalue())
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                model._warn_unmatched_tangent_rows({'LOD0.12345678-0'})
            self.assertEqual(stream.getvalue(), '')


class GameRebuildTests(unittest.TestCase):
    """The measured rebuilds themselves, called the way the export calls them.

    These cases call the rebuild directly with a hand-built buffer, so a failure
    points at the rule and not at the pipeline around it.
    """

    def setUp(self):
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)

    def test_explicit_family_writes_the_rule_and_leaves_everything_else_alone(self):
        # A pinned family is the simplest contract: the channel becomes the rule
        # of the exported positions, and nothing outside TANGENT moves.
        for preset in PRESETS:
            module = module_for(preset)
            for family in module.FAMILIES:
                vb = fan_buffer()
                original = vb.tobytes()
                result = rebuild_tangent_game(
                    vb, TRIANGLES.reshape(-1), preset, dict(policy=family))
                expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                                          UVS.astype(numpy.float64), TRIANGLES, family)
                numpy.testing.assert_allclose(
                    result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6,
                    err_msg='%s %s' % (preset, family))
                if not (preset == 'HIMI' and family == 'PART2'):
                    numpy.testing.assert_allclose(result['TANGENT'][6, :3], (0.0, 0.0, 1.0), atol=1e-6,
                                                  err_msg='%s %s' % (preset, family))
                else:
                    # Unity OrthogonalizeTangent falls back to orthogonal world axes on zero sums.
                    numpy.testing.assert_allclose(result['TANGENT'][6, :3], expected[6, :3], atol=1e-6)
                numpy.testing.assert_allclose(result['TANGENT'][6, 3], expected[6, 3], atol=1e-6,
                                              err_msg='%s %s' % (preset, family))
                # Only TANGENT is owned by this policy, and the input is immutable.
                for field in ('POSITION', 'NORMAL', 'COLOR', 'TEXCOORD'):
                    self.assertEqual(result[field].tobytes(), vb[field].tobytes())
                self.assertEqual(vb.tobytes(), original)

    def test_the_fourth_component_follows_the_row_mode(self):
        # Source w is -1 here, so the modes are told apart by their result.
        index = TRIANGLES.reshape(-1)
        positions = POSITIONS.astype(numpy.float64)
        uvs = UVS.astype(numpy.float64)
        # The two explicit constants are the same on both games; only the rule
        # that derives the sign itself differs between them.
        for w_mode, expected in (('MINUS_ONE', -1.0), ('PLUS_ONE', 1.0)):
            result = rebuild_tangent_game(
                fan_buffer(w=-1.0), index, 'HIMI', dict(policy='PART2', w_mode=w_mode))
            numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], expected)
        # The generator mode writes the sign the measured rule derives itself.
        result = rebuild_tangent_game(
            fan_buffer(w=-1.0), index, 'HIMI', dict(policy='PART2', w_mode='GENERATOR'))
        generator = himi_tangent.tangents_part2(positions, NORMALS, uvs, TRIANGLES)
        numpy.testing.assert_allclose(result['TANGENT'][USED, 3], generator[USED, 3])
        # A stale row that still asks for the imported sign gets the generator
        # rule instead: the export never copies a byte of the imported channel.
        result = rebuild_tangent_game(
            fan_buffer(w=1.0), index, 'HIMI', dict(policy='PART2', w_mode='KEEP_SOURCE'))
        numpy.testing.assert_allclose(result['TANGENT'][USED, 3], generator[USED, 3])
        # HSR writes the measured handedness rule by default.
        direction = srmi_tangent.rebuild_xyz(positions, NORMALS, uvs, TRIANGLES, 'ANGLE')
        handed = srmi_tangent.handedness(
            NORMALS, direction, srmi_tangent.uv_bitangent(positions, uvs, TRIANGLES))
        result = rebuild_tangent_game(
            fan_buffer(w=-1.0), index, 'SRMI', dict(policy='ANGLE', w_mode='HANDEDNESS'))
        numpy.testing.assert_allclose(result['TANGENT'][USED, 3], handed[USED])
        # A channel that copies the normal has cross(N, T) of about zero, so the
        # handedness there is float noise.  The imported sign is not handed to
        # the rule any more, so the export writes exactly what the rule derives.
        copy_direction = srmi_tangent.rebuild_xyz(positions, NORMALS, uvs, TRIANGLES,
                                                  'COPY_NORMAL')
        copy_handed = srmi_tangent.handedness(
            NORMALS, copy_direction, srmi_tangent.uv_bitangent(positions, uvs, TRIANGLES))
        result = rebuild_tangent_game(
            fan_buffer(w=-1.0), index, 'SRMI',
            dict(policy='COPY_NORMAL', w_mode='HANDEDNESS'))
        numpy.testing.assert_allclose(result['TANGENT'][USED, 3], copy_handed[USED])

    def _degenerate_uv_buffer(self):
        """Return the fan with the second triangle collapsed in UV space.

        Three UVs on one point make the UV determinant of that triangle exactly
        zero, so every UV-derivative rule has nothing to accumulate for its three
        vertices.  The first triangle stays usable, which is what makes the
        undefined rows a property of the rule and not of the whole mesh.
        """
        vb = fan_buffer()
        vb['TEXCOORD'][3:6] = (0.5, 0.5)
        return vb

    def test_a_rule_with_no_direction_falls_back_to_the_vertex_normal(self):
        # A UV-degenerate triangle contributes nothing, so a vertex whose every
        # incident triangle is degenerate has no UV derivative at all.  Writing
        # (0, 0, 0) into the channel would be a broken tangent, and copying the
        # imported direction would export a byte of the channel the export no
        # longer keeps, so such a vertex takes the vertex's own normal - the same
        # value the copy-normal family writes.  A fresh or edited buffer has no
        # channel at all, which is why both reference states are checked here.
        index = TRIANGLES.reshape(-1)
        undefined = [3, 4, 5]
        defined = [0, 1, 2]
        # The seventh vertex is referenced by no triangle, so no rule has a
        # direction for it either; it takes the same fallback.
        loose = 6
        for preset, family in (('SRMI', 'UV_TANGENT'), ('HIMI', 'LEGACY')):
            for reference in (True, False):
                vb = self._degenerate_uv_buffer()
                if not reference:
                    vb['TANGENT'] = 0.0
                sink = {}
                result = rebuild_tangent_game(
                    vb, index, preset,
                    dict(policy=family, reference=reference, report_sink=sink))
                self.assertEqual(sink['undefined_directions'], 4,
                                 '%s %s %s' % (preset, family, reference))
                self.assertEqual(sink['normal_fallback_directions'], 4)
                numpy.testing.assert_allclose(
                    result['TANGENT'][undefined, :3],
                    numpy.tile((0.0, 0.0, 1.0), (len(undefined), 1)), atol=1e-6)
                numpy.testing.assert_allclose(
                    result['TANGENT'][loose, :3], (0.0, 0.0, 1.0), atol=1e-6)
                lengths = numpy.linalg.norm(result['TANGENT'][USED, :3], axis=1)
                self.assertTrue(numpy.all(lengths > 0.5), '%s %s' % (preset, family))
                expected = module_for(preset).rebuild(
                    POSITIONS.astype(numpy.float64), NORMALS,
                    vb['TEXCOORD'].astype(numpy.float64), TRIANGLES, family)
                numpy.testing.assert_allclose(
                    result['TANGENT'][defined, :3], expected[defined, :3], atol=1e-6)
        # Unity PART2 falls back to orthogonal world axes when UV degenerates.
        for reference in (True, False):
            vb = self._degenerate_uv_buffer()
            if not reference:
                vb['TANGENT'] = 0.0
            sink = {}
            result = rebuild_tangent_game(
                vb, index, 'HIMI',
                dict(policy='PART2', reference=reference, report_sink=sink))
            self.assertEqual(sink['undefined_directions'], 0)
            lengths = numpy.linalg.norm(result['TANGENT'][:, :3], axis=1)
            self.assertTrue(numpy.all(lengths > 0.99))
            expected = himi_tangent.rebuild(
                POSITIONS.astype(numpy.float64), NORMALS,
                vb['TEXCOORD'].astype(numpy.float64), TRIANGLES, 'PART2')
            numpy.testing.assert_allclose(
                result['TANGENT'][:, :3], expected[:, :3], atol=1e-6)

    def test_a_measurement_that_writes_nothing_reports_no_undefined_rows(self):
        # The counters describe what a write did, so a Measure-only pass has to
        # leave them at zero instead of reporting rows it never wrote.
        vb = self._degenerate_uv_buffer()
        original = vb.tobytes()
        sink = {}
        result = rebuild_tangent_game(
            vb, TRIANGLES.reshape(-1), 'SRMI',
            dict(policy='UV_TANGENT', reference=True, measure_only=True, report_sink=sink))
        self.assertEqual(sink['undefined_directions'], 0)
        self.assertEqual(sink['normal_fallback_directions'], 0)
        self.assertEqual(result.tobytes(), original)

    def test_auto_picks_a_family_that_reproduces_the_channel(self):
        # The whole point of AUTO: a channel that one family generated has to
        # come back out of the export as that family, not as the default.
        for preset in PRESETS:
            module = module_for(preset)
            for family in module.FAMILIES:
                channel = generated_channel(preset, family)
                vb = fan_buffer(channel=channel)
                sink = {}
                result = rebuild_tangent_game(
                    vb, TRIANGLES.reshape(-1), preset,
                    dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
                self.assertEqual(sink['best']['exact'], 1.0,
                                 '%s %s' % (preset, family))
                self.assertTrue(sink['established'])
                self.assertTrue(sink['written'])
                # Several families can coincide on a small fixture, so the
                # winner only has to be one of the ones that reach every vertex.
                perfect = [row['family'] for row in sink['candidates']
                           if row['exact'] == 1.0]
                self.assertIn(sink['policy_used'], perfect)
                # The written direction is the direction that was measured.
                numpy.testing.assert_array_equal(
                    result['TANGENT'][USED, :3], channel[USED, :3])

    def test_auto_writes_the_best_rule_when_nothing_reproduces_the_channel(self):
        # A channel no rule explains may be a real tangent or the result of a
        # geometry edit; either way the export writes, so the row has to say
        # which rule went out and that the measurement did not establish it.
        for preset in PRESETS:
            module = module_for(preset)
            vb = fan_buffer()
            original = vb.tobytes()
            sink = {}
            result = rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
            self.assertEqual(sink['policy_used'], sink['best_for_slot']['family'])
            self.assertEqual(sink['policy_used'], sink['best']['family'])
            self.assertFalse(sink['established'])
            self.assertTrue(sink['written'])
            # The default channel is a real tangent, so no family reaches it.
            self.assertEqual(sink['best']['exact'], 0.0)
            self.assertEqual(sink['slot'], module.SLOT_TANGENT)
            # Not one byte of the imported channel survives.
            self.assertNotEqual(result.tobytes(), original)
            expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                                      UVS.astype(numpy.float64), TRIANGLES,
                                      sink['policy_used'])
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)

    def test_the_pick_never_derives_the_other_kind_of_vector(self):
        # A family that derives the other kind of vector is not a reproduction of
        # anything: a normal written into a slot that stores a tangent breaks the
        # shader that reads it, and a tangent written into a borrowed slot breaks
        # the outline.  The measurement still reports the overall best.
        for preset in PRESETS:
            module = module_for(preset)
            rows = [{'family': family, 'exact': 0.9 - 0.1 * index,
                     'median_deg': 0.0, 'median': 0.0}
                    for index, family in enumerate(module.FAMILIES)]
            for slot in (module.SLOT_TANGENT, module.SLOT_SMOOTH_NORMAL):
                allowed = module.families_for_slot(slot)
                pick = module.pick_for_slot(rows, slot)
                self.assertIn(pick['family'], allowed)
                overall = max(rows, key=lambda row: row['exact'])
                if overall['family'] in allowed:
                    # Nothing of the other kind measured better, so the pick is
                    # the overall best.
                    self.assertEqual(pick, overall)
                else:
                    # The rejected families really did measure better.
                    self.assertGreater(overall['exact'], pick['exact'])
            # A mixed slot does not say what the shader expects, so the
            # measurement decides.
            self.assertIsNone(module.families_for_slot(module.SLOT_MIXED))
            self.assertEqual(module.pick_for_slot(rows, module.SLOT_MIXED), rows[0])
            # No family of the right kind was scored, so nothing may be picked.
            wrong = [row for row in rows
                     if row['family'] not in module.families_for_slot(module.SLOT_TANGENT)]
            self.assertTrue(wrong)
            self.assertIsNone(module.pick_for_slot(wrong, module.SLOT_TANGENT))

    def test_auto_writes_the_kind_of_vector_the_slot_stores(self):
        # The export path has to make the same choice the pick makes: even when a
        # family of the other kind measures better, the rule that goes out
        # derives the kind the slot stores, and the report keeps both rows.
        for preset in PRESETS:
            module = module_for(preset)
            allowed = module.families_for_slot(module.SLOT_TANGENT)
            right = allowed[0]
            wrong = [family for family in module.FAMILIES if family not in allowed][0]
            rows = []
            for family in module.FAMILIES:
                rows.append({'family': family, 'exact': 0.0, 'close': 0.0,
                             'median_deg': 1.0, 'median': 1.0, 'p90': 1.0, 'max': 1.0,
                             'w_agreement': 0.0, 'w_rule': module.W_MODES[0]})
            for row in rows:
                if row['family'] == wrong:
                    row['exact'] = 0.9
                elif row['family'] == right:
                    row['exact'] = 0.1
            best = max(rows, key=lambda row: row['exact'])
            self.assertEqual(best['family'], wrong)
            vb = fan_buffer()
            original = vb.tobytes()
            sink = {}
            with patch.object(module, 'measure', return_value=(rows, best)):
                result = rebuild_tangent_game(
                    vb, TRIANGLES.reshape(-1), preset,
                    dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
            self.assertEqual(sink['slot'], module.SLOT_TANGENT)
            self.assertEqual(sink['best']['family'], wrong)
            self.assertEqual(sink['best_for_slot']['family'], right)
            self.assertEqual(sink['policy_used'], right)
            self.assertFalse(sink['established'])
            self.assertFalse(sink['kind_mismatch'])
            # The rule that went out is the one the slot takes, not the one that
            # measured better.
            expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                                      UVS.astype(numpy.float64), TRIANGLES, right)
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)
            self.assertNotEqual(result.tobytes(), original)

    def test_no_policy_ever_writes_a_byte_of_the_imported_channel(self):
        # The invariant the whole export path rests on: whatever the row asked
        # for and whatever the imported channel holds, the exported TANGENT of
        # every referenced vertex is exactly what the chosen rule derives.  Three
        # imported channels that differ in every byte are fed through each
        # policy, and every export has to match its own rule's output.
        index = TRIANGLES.reshape(-1)
        positions = POSITIONS.astype(numpy.float64)
        uvs = UVS.astype(numpy.float64)
        channels = ((0.0, 1.0, 0.0, 1.0), (0.0, 0.0, 1.0, -1.0), (0.3, -0.7, 0.2, 1.0))
        for preset in PRESETS:
            module = module_for(preset)
            for policy_name in (module.POLICY_AUTO, module.POLICY_REBUILD) + tuple(module.FAMILIES):
                exports = []
                for channel in channels:
                    sink = {}
                    result = rebuild_tangent_game(
                        fan_buffer(channel=numpy.tile(
                            numpy.array(channel, dtype=numpy.float32), (len(POSITIONS), 1))),
                        index, preset,
                        dict(policy=policy_name, reference=True, report_sink=sink))
                    self.assertTrue(sink['written'], '%s %s' % (preset, policy_name))
                    expected = module.rebuild(positions, NORMALS, uvs, TRIANGLES,
                                              sink['policy_used'])
                    numpy.testing.assert_allclose(
                        result['TANGENT'][USED], expected[USED], atol=1e-6,
                        err_msg='%s %s' % (preset, policy_name))
                    exports.append(result['TANGENT'][USED].tobytes())
                # A pinned family never looks at the channel at all, so its three
                # exports are byte-identical.  AUTO and REBUILD may pick a
                # different rule per channel, which is why only the pinned case
                # can be compared across channels - the loop above already
                # checked every one of them against its own rule.
                if policy_name in module.FAMILIES:
                    self.assertEqual(len(set(exports)), 1,
                                     '%s %s' % (preset, policy_name))

    def test_no_row_of_the_export_keeps_a_byte_of_the_imported_channel(self):
        # The invariant itself, checked on bytes instead of against a rule's own
        # output: a poison channel no rule can produce - not a unit vector, and a
        # fourth component that is no legal sign - goes through every policy, and
        # no written value may equal the imported one at any row, including the
        # row no triangle references.
        index = TRIANGLES.reshape(-1)
        poison = numpy.zeros((len(POSITIONS), 4), dtype=numpy.float32)
        poison[:, :3] = (0.3131, 0.5773, -0.7549)
        poison[:, 3] = 0.37
        for preset in PRESETS:
            module = module_for(preset)
            for policy_name in (module.POLICY_AUTO, module.POLICY_REBUILD) + tuple(module.FAMILIES):
                result = rebuild_tangent_game(
                    fan_buffer(channel=poison), index, preset,
                    dict(policy=policy_name, reference=True))
                for row in range(len(POSITIONS)):
                    for component in range(4):
                        self.assertNotEqual(
                            float(result['TANGENT'][row][component]),
                            float(poison[row][component]),
                            '%s %s row %d component %d'
                            % (preset, policy_name, row, component))

    def test_auto_without_a_reference_writes_the_default_family(self):
        # A mesh built or edited in Blender has no shipped channel to score, so
        # AUTO has to write the default family and claim nothing.
        for preset in PRESETS:
            module = module_for(preset)
            expected_default = module.default_family() if preset == 'SRMI' else module.DEFAULT_FAMILY
            sink = {}
            result = rebuild_tangent_game(
                fan_buffer(), TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=False, report_sink=sink))
            self.assertEqual(sink['policy_used'], expected_default)
            self.assertIsNone(sink['best'])
            self.assertFalse(sink['established'])
            self.assertEqual(sink['candidates'], [])
            self.assertEqual(sink['slot'], '')
            expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                                      UVS.astype(numpy.float64), TRIANGLES,
                                      expected_default)
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)

    def test_auto_min_share_only_decides_whether_a_family_counts(self):
        # Corrupt one position of an otherwise reproducible channel, so the best
        # family reaches five positions out of six and nothing more.  The share
        # no longer gates the write, so both thresholds write the same rule and
        # only the established flag differs.
        for preset in PRESETS:
            module = module_for(preset)
            channel = generated_channel(preset, module.DEFAULT_FAMILY)
            channel[2, :3] = (0.0, -1.0, 0.0)
            vb = fan_buffer(channel=channel)
            original = vb.tobytes()
            sink = {}
            result = rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True,
                     auto_min_share=0.9, report_sink=sink))
            # Below the required share nothing is claimed, but the rule the data
            # supports best is still the one that goes out.
            self.assertEqual(sink['policy_used'], sink['best']['family'])
            self.assertFalse(sink['established'])
            self.assertTrue(sink['written'])
            self.assertAlmostEqual(sink['best']['exact'], 5.0 / 6.0, places=6)
            self.assertNotEqual(result.tobytes(), original)
            # The same channel is established once the threshold admits it.
            sink = {}
            rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True,
                     auto_min_share=0.8, report_sink=sink))
            self.assertTrue(sink['established'])
            self.assertEqual(sink['policy_used'], sink['best']['family'])
            self.assertTrue(sink['written'])

    def test_a_row_that_does_not_measure_writes_the_default_rule(self):
        # Switching measuring off is not the same as having no imported channel,
        # but both leave the export without a rule to pick, so both write the
        # default family.  The report still has to tell the two apart.
        for preset in PRESETS:
            module = module_for(preset)
            expected_default = module.default_family() if preset == 'SRMI' else module.DEFAULT_FAMILY
            # The imported channel is built from the last family, so a buffer
            # that comes back holding the default family was really rewritten.
            vb = fan_buffer(channel=generated_channel(preset, module.FAMILIES[-1]))
            sink = {}
            result = rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True, measure=False,
                     report_sink=sink))
            self.assertTrue(sink['written'])
            self.assertEqual(sink['policy_used'], expected_default)
            self.assertTrue(sink['measure_disabled'])
            self.assertFalse(sink['candidates'])
            expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS,
                                      UVS.astype(numpy.float64), TRIANGLES,
                                      expected_default)
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)
            # The report must not blame the data for a setting.
            policy.finalize_report(sink, preset)
            self.assertFalse(sink['established'])
            self.assertEqual(sink['recommended_policy'], expected_default)
            # A pinned rule is an explicit request, so it still writes, and the
            # report has to say what it wrote.
            sink = {}
            rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.FAMILIES[0], reference=True, measure=False,
                     report_sink=sink))
            self.assertTrue(sink['written'])
            self.assertTrue(sink['measure_disabled'])
            policy.finalize_report(sink, preset)
            self.assertEqual(sink['recommended_policy'], module.FAMILIES[0])

    def test_a_normalized_uv_field_is_decoded_like_the_export_converts_it(self):
        # A game type may store TEXCOORD as UNORM.  The rules have to read the
        # UVs the export writes, so the field is decoded with the divisor
        # FormatUtils uses instead of being refused or read as raw integers.
        vb = quantized_buffer()
        decoded = vb['TEXCOORD'].astype(numpy.float64) / 65535.0
        numpy.testing.assert_allclose(game_tangent_uv_values(vb), decoded)
        for preset, family in (('HIMI', himi_tangent.FAMILY_PART2),
                               ('SRMI', srmi_tangent.FAMILY_UV_TANGENT)):
            expected = module_for(preset).rebuild(
                POSITIONS.astype(numpy.float64), NORMALS, decoded, TRIANGLES, family)
            result = rebuild_tangent_game(vb, TRIANGLES.reshape(-1), preset,
                                          dict(policy=family))
            numpy.testing.assert_allclose(
                result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)

    def test_a_candidate_that_kept_the_source_sign_claims_no_agreement(self):
        # COPY_NORMAL switches to KEEP_SOURCE because its handedness would be
        # float noise, so comparing its fourth component with the stored one
        # would only measure itself.  The report has to say so instead of 1.0.
        stored = fan_buffer()['TANGENT'].astype(numpy.float64)
        rows, _best = srmi_tangent.measure(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64),
            TRIANGLES, stored)
        copy_row = [row for row in rows if row['family'] == srmi_tangent.FAMILY_COPY_NORMAL][0]
        self.assertEqual(copy_row['w_rule'], srmi_tangent.W_KEEP_SOURCE)
        # NaN is the only value that is not equal to itself.
        self.assertNotEqual(copy_row['w_agreement'], copy_row['w_agreement'])
        text = policy.format_report({'submesh': 'LOD0.12345678-0', 'candidates': rows}, 'SRMI')
        self.assertIn('w KEEP_SOURCE n/a', text)

    def test_a_mesh_without_a_uv_set_rebuilds_with_what_needs_no_uv(self):
        # A Submesh whose game type carries no TEXCOORD must not abort the
        # export: the UV-free families work from positions and normals, and a
        # row that resolves its rule from the data takes one of them.  Only a
        # pinned UV-reading rule is refused.
        dtype = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4)])
        vb = numpy.zeros(len(POSITIONS), dtype=dtype)
        vb['POSITION'] = POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (0.0, 1.0, 0.0, 1.0)
        original = vb.tobytes()
        index = TRIANGLES.reshape(-1)
        for preset in PRESETS:
            module = module_for(preset)
            # Every pinned UV-free family builds from positions and normals, and
            # its fourth component is the rule's own because no imported sign is
            # handed to it.
            for family in module.uv_free_families():
                expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS, None,
                                          TRIANGLES, family)
                result = rebuild_tangent_game(vb, index, preset, dict(policy=family))
                numpy.testing.assert_allclose(result['TANGENT'][USED], expected[USED],
                                              atol=1e-6)
            # A pinned UV-reading family cannot be built and says so.
            for family in module.FAMILIES:
                if module.needs_uv(family):
                    with self.assertRaises(ValueError):
                        rebuild_tangent_game(vb, index, preset, dict(policy=family))
            # AUTO measures only the rules that need no UV set.
            sink = {}
            rebuild_tangent_game(vb, index, preset,
                                 dict(policy=module.POLICY_AUTO, reference=True,
                                      report_sink=sink))
            self.assertTrue(sink['candidates'])
            self.assertTrue(all(not module.needs_uv(row['family'])
                                for row in sink['candidates']))
            # The slot stores a tangent and no rule of that kind can be built
            # without a UV set, so the rule that goes out derives the other kind
            # of vector - and the report says so instead of looking consistent.
            self.assertEqual(sink['slot'], module.SLOT_TANGENT)
            self.assertTrue(sink['kind_mismatch'])
            self.assertNotIn(sink['policy_used'],
                             module.families_for_slot(sink['slot']))
            # A row that resolves its rule from the data must not take the whole
            # export down when the default rule needs a UV set this mesh has
            # none of: it writes a rule this mesh really supports.
            for policy_name in (module.POLICY_AUTO, module.POLICY_REBUILD):
                sink = {}
                result = rebuild_tangent_game(
                    vb, index, preset,
                    dict(policy=policy_name, reference=False, report_sink=sink))
                self.assertTrue(sink['written'])
                self.assertFalse(sink['uv_missing'])
                self.assertFalse(sink['kind_mismatch'])
                self.assertFalse(module.needs_uv(sink['policy_used']))
                self.assertNotEqual(result.tobytes(), original)
                expected = module.rebuild(POSITIONS.astype(numpy.float64), NORMALS, None,
                                          TRIANGLES, sink['policy_used'])
                numpy.testing.assert_allclose(result['TANGENT'][USED], expected[USED],
                                              atol=1e-6)

    def test_only_the_referenced_vertices_are_scored(self):
        # A loose point left behind by an edit carries no channel to compare, so
        # it must not lower the share a rule reaches on the real vertices.
        for preset in PRESETS:
            module = module_for(preset)
            channel = generated_channel(preset, module.DEFAULT_FAMILY)
            # The loose vertex claims a channel nobody generated.
            channel[6] = (0.0, 0.0, 1.0, 1.0)
            sink = {}
            rebuild_tangent_game(
                fan_buffer(channel=channel), TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
            self.assertEqual(sink['vertices'], len(POSITIONS))
            self.assertEqual(sink['scored'], len(USED))
            self.assertEqual(sink['best']['exact'], 1.0)
            self.assertTrue(sink['established'])

    def test_measure_only_scores_without_writing(self):
        # The Measure button must be safe to press on a live blueprint: it may
        # fill the report, but the buffer it was given has to come back intact.
        for preset in PRESETS:
            module = module_for(preset)
            vb = fan_buffer(channel=generated_channel(preset, module.DEFAULT_FAMILY))
            original = vb.tobytes()
            sink = {}
            result = rebuild_tangent_game(
                vb, TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True,
                     measure_only=True, report_sink=sink))
            self.assertEqual(result.tobytes(), original)
            self.assertFalse(sink['written'])
            self.assertTrue(sink['candidates'])
            self.assertEqual(sink['policy_used'], sink['best']['family'])

    def test_the_slot_family_is_read_from_the_stored_channel(self):
        # One slot offset carries both a real tangent and a borrowed outline
        # normal, so the node can only say which one it is by reading the bytes.
        for preset in PRESETS:
            module = module_for(preset)
            stored = numpy.zeros((len(POSITIONS), 4), dtype=numpy.float32)
            stored[:, :3] = (0.0, 0.0, 1.0)
            stored[:, 3] = -1.0
            sink = {}
            rebuild_tangent_game(
                fan_buffer(channel=stored), TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
            self.assertEqual(sink['slot'], module.SLOT_SMOOTH_NORMAL)
            sink = {}
            rebuild_tangent_game(
                fan_buffer(), TRIANGLES.reshape(-1), preset,
                dict(policy=module.POLICY_AUTO, reference=True, report_sink=sink))
            self.assertEqual(sink['slot'], module.SLOT_TANGENT)

    def test_an_integer_encoded_field_round_trips(self):
        # A SNORM TANGENT field is decoded once for the maths and encoded once
        # at the output boundary, including the fourth component.  Neither game
        # ships one today, but a game type is free to declare the format, and
        # the rebuild must not write a float into an integer field.
        dtype = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                             ('TANGENT', 'i1', 4), ('TEXCOORD', 'f4', 2)])
        vb = numpy.zeros(len(POSITIONS), dtype=dtype)
        vb['POSITION'] = POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (0, 127, 0, -127)
        vb['TEXCOORD'] = UVS
        result = rebuild_tangent_game(
            vb, TRIANGLES.reshape(-1), 'HIMI', dict(policy='PART2'))
        expected = himi_tangent.tangents_part2(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64), TRIANGLES)
        numpy.testing.assert_array_equal(
            result['TANGENT'][USED, :3],
            numpy.rint(numpy.clip(expected[USED, :3], -1, 1) * 127).astype(numpy.int8))
        numpy.testing.assert_array_equal(
            result['TANGENT'][USED, 3],
            numpy.rint(numpy.clip(expected[USED, 3], -1, 1) * 127).astype(numpy.int8))

    def test_dispatch_keeps_other_presets_on_the_shared_path(self):
        # A row left over in a blueprint of another preset must not change that
        # preset's bytes, and the preset's own row does take the measured path.
        vb = fan_buffer()
        index = TRIANGLES.reshape(-1)
        shared = rebuild_outline(vb, index, 'SRMI', dict(mode='MODERN'))
        self.assertEqual(
            rebuild_outline_for_options(vb, index, 'SRMI', dict(policy='PART2')).tobytes(),
            shared.tobytes())
        gimi_shared = rebuild_outline(vb, index, 'GIMI', dict(mode='MODERN'))
        self.assertEqual(
            rebuild_outline_for_options(vb, index, 'GIMI', dict(policy='UV_TANGENT')).tobytes(),
            gimi_shared.tobytes())
        game = rebuild_outline_for_options(vb, index, 'HIMI', dict(policy='PART2'))
        expected = himi_tangent.tangents_part2(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64), TRIANGLES)
        numpy.testing.assert_allclose(
            game['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)

    def test_shape_key_options_follow_the_base_buffer(self):
        # A morph is rebuilt after the base buffer, so it has to follow the base
        # decision and must not overwrite the base report the node shows.
        base_sink = {'policy_used': 'LEGACY', 'written': True}
        morph = game_options_for_shape_key(
            dict(policy=himi_tangent.POLICY_AUTO, report_sink=base_sink, measure=True),
            'HIMI')
        self.assertEqual(morph['policy'], 'LEGACY')
        self.assertFalse(morph['reference'])
        self.assertFalse(morph['measure'])
        self.assertFalse(morph['measure_only'])
        self.assertIsNot(morph['report_sink'], base_sink)
        self.assertEqual(base_sink, {'policy_used': 'LEGACY', 'written': True})
        # A base report that still names the removed keep policy is not honoured:
        # the morph writes the default rule instead of the imported bytes.
        self.assertEqual(game_options_for_shape_key(
            dict(policy=himi_tangent.POLICY_AUTO, report_sink={'policy_used': 'KEEP'}),
            'HIMI')['policy'], himi_tangent.DEFAULT_FAMILY)
        # Without a base report nothing was measured, so the default rule goes
        # out rather than whatever the morph buffer happens to carry.
        self.assertEqual(game_options_for_shape_key(
            dict(policy=himi_tangent.POLICY_AUTO), 'HIMI')['policy'],
            himi_tangent.DEFAULT_FAMILY)
        # A pinned rule is left alone.
        self.assertEqual(game_options_for_shape_key(
            dict(policy='PART2'), 'HIMI')['policy'], 'PART2')

    def test_layout_validation_rejects_what_the_rules_cannot_read(self):
        # Validation runs before any temporary copy exists, so a layout the
        # measured rules cannot read has to fail loudly and early.
        self.assertEqual(validate_game_tangent_layout(DTYPE, 'HIMI', {}), 'TANGENT')
        # Both rules key on float32 bit patterns.
        wide = numpy.dtype([('POSITION', 'f8', 3), ('NORMAL', 'f4', 3),
                            ('TANGENT', 'f4', 4), ('TEXCOORD', 'f4', 2)])
        with self.assertRaises(ValueError):
            validate_game_tangent_layout(wide, 'SRMI', {})
        # Every rule orthogonalises against the shading normal.
        no_normal = numpy.dtype([('POSITION', 'f4', 3), ('TANGENT', 'f4', 4),
                                 ('TEXCOORD', 'f4', 2)])
        with self.assertRaises(ValueError):
            validate_game_tangent_layout(no_normal, 'HIMI', {})
        # The field a row owns has to exist as well.
        no_tangent = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                                  ('TEXCOORD', 'f4', 2)])
        with self.assertRaises(ValueError):
            validate_game_tangent_layout(no_tangent, 'HIMI', {})
        # A layout without a UV set is legal: the UV-free families work from
        # positions and normals.  Only a row that pins a UV-reading rule is
        # refused, and it is refused early.
        no_uv = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4)])
        self.assertEqual(validate_game_tangent_layout(no_uv, 'HIMI', {}), 'TANGENT')
        self.assertEqual(validate_game_tangent_layout(
            no_uv, 'HIMI', dict(policy=himi_tangent.FAMILY_SMOOTH_STORED)), 'TANGENT')
        self.assertEqual(validate_game_tangent_layout(no_uv, 'SRMI', dict(policy='ANGLE')),
                         'TANGENT')
        with self.assertRaises(ValueError):
            validate_game_tangent_layout(no_uv, 'HIMI', dict(policy='PART2'))
        with self.assertRaises(ValueError):
            validate_game_tangent_layout(no_uv, 'SRMI', dict(policy='UV_TANGENT'))
        # A normalized integer UV layout is decoded with the divisor the export
        # conversion uses, so it is read instead of refused.
        quantized = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                                 ('TANGENT', 'f4', 4), ('TEXCOORD', 'u2', 2)])
        self.assertEqual(validate_game_tangent_layout(quantized, 'SRMI', {}), 'TANGENT')
        self.assertTrue(game_tangent_uv_readable(quantized))
        # A plain integer UV layout carries no UV the rules could read, so it is
        # treated exactly like a mesh without one.
        integer = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                               ('TANGENT', 'f4', 4), ('TEXCOORD', 'u4', 2)])
        self.assertFalse(game_tangent_uv_readable(integer))
        self.assertIsNone(game_tangent_uv_values(numpy.zeros(2, dtype=integer)))
        # The second spelling of the first UV set is accepted as well.
        second = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3),
                              ('TANGENT', 'f4', 4), ('TEXCOORD0', 'f4', 2)])
        self.assertEqual(game_tangent_uv_field(second), 'TEXCOORD0')
        self.assertEqual(validate_game_tangent_layout(second, 'SRMI', {}), 'TANGENT')


class BufferDispatchTests(unittest.TestCase):
    """The real buffer helper, including the raw-attribute reference check.

    The helper is where a preset could accidentally reach the measured branch,
    and where a mesh without the imported attribute could be measured against a
    Blender tangent it never shipped.
    """

    def setUp(self):
        self.previous = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, 'logic_name', self.previous)
        # A real mesh and object, because the reference check reads attributes
        # off the mesh and the colour pass reads an object property.
        self.mesh = bpy.data.meshes.new('game_tangent_mesh')
        self.mesh.from_pydata(POSITIONS.tolist(), [], TRIANGLES.tolist())
        self.obj = bpy.data.objects.new('game_tangent_obj', self.mesh)
        self.addCleanup(bpy.data.meshes.remove, self.mesh)
        self.addCleanup(bpy.data.objects.remove, self.obj, do_unlink=True)
        self.plain_mesh = bpy.data.meshes.new('game_tangent_plain_mesh')
        self.plain_mesh.from_pydata(POSITIONS.tolist(), [], TRIANGLES.tolist())
        self.plain_obj = bpy.data.objects.new('game_tangent_plain_obj', self.plain_mesh)
        self.addCleanup(bpy.data.meshes.remove, self.plain_mesh)
        self.addCleanup(bpy.data.objects.remove, self.plain_obj, do_unlink=True)

    def test_the_imported_attribute_decides_whether_auto_has_a_reference(self):
        # A mesh without the imported attribute has nothing to score against.
        game = game_type()
        self.assertFalse(ObjBufferHelper._has_raw_tangent_reference(self.plain_obj, game))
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
                                    name='game_tangent_copy',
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

    def test_the_policy_routes_through_the_measured_rebuild(self):
        # The end-to-end path of an AUTO row: the helper notices the imported
        # attribute, passes the reference flag on, and writes the measured rule.
        # The buffer goes in already carrying the channel one family generated,
        # so the export has to hand the very same bytes back.
        for preset in PRESETS:
            GlobalConfig.logic_name = preset
            module = module_for(preset)
            game = game_type()
            vb = fan_buffer(channel=generated_channel(preset, module.DEFAULT_FAMILY))
            store_raw_bytes(self.mesh, RAW_TANGENT_ATTRIBUTE_PREFIX, vb['TANGENT'], 16)
            sink = {}
            result = ObjBufferHelper.apply_outline_policy(
                self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE,
                dict(policy=module.POLICY_AUTO, report_sink=sink))
            self.assertTrue(sink['reference'])
            self.assertEqual(sink['best']['exact'], 1.0)
            self.assertTrue(sink['written'])
            numpy.testing.assert_array_equal(
                result['TANGENT'][USED, :3], vb['TANGENT'][USED, :3])

    def test_a_mesh_without_the_imported_channel_is_not_scored(self):
        # A Blender tangent is not the channel the game shipped, so AUTO must
        # not measure against it.
        for preset in PRESETS:
            GlobalConfig.logic_name = preset
            module = module_for(preset)
            expected_default = module.default_family() if preset == 'SRMI' else module.DEFAULT_FAMILY
            sink = {}
            ObjBufferHelper.apply_outline_policy(
                self.plain_obj, fan_buffer(), TRIANGLES.reshape(-1), game_type(), DTYPE,
                dict(policy=module.POLICY_AUTO, report_sink=sink))
            self.assertFalse(sink['reference'])
            self.assertEqual(sink['policy_used'], expected_default)
            self.assertIsNone(sink['best'])

    def test_the_row_owns_tangent_whatever_the_blueprint_mode_says(self):
        # Legacy mode='LEGACY' vs mode='OFF': explicit policy runs when not OFF.
        GlobalConfig.logic_name = LogicName.HIMI
        result = ObjBufferHelper.apply_outline_policy(
            self.obj, fan_buffer(), TRIANGLES.reshape(-1), game_type(), DTYPE,
            {'mode': 'LEGACY', 'policy': 'PART2'})
        expected = himi_tangent.tangents_part2(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64), TRIANGLES)
        numpy.testing.assert_allclose(
            result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)

    def test_a_row_of_another_preset_never_reaches_the_measured_branch(self):
        # A row left over in a blueprint of another preset must be ignored, so
        # the bytes of that preset stay exactly what they were.
        GlobalConfig.logic_name = LogicName.SRMI
        game = game_type()
        vb = fan_buffer()
        expected = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, {'mode': 'OFF'})
        actual = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE,
            {'mode': 'OFF', 'policy': 'PART2'})
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_the_legacy_color_recalculation_is_removed_and_simple_presets_control_color(self):
        # Per-object 3DMigoto:RecalculateCOLOR was removed; HIMI_2_0 controls COLOR.
        GlobalConfig.logic_name = LogicName.HIMI
        game = game_type(with_color=True)
        vb = fan_buffer()
        tan_only = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, dict(policy='PART2'))
        expected = himi_tangent.tangents_part2(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64), TRIANGLES)
        numpy.testing.assert_allclose(
            tan_only['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)
        self.assertEqual(tan_only['COLOR'].tobytes(), vb['COLOR'].tobytes())
        himi2 = ObjBufferHelper.apply_outline_policy(
            self.obj, vb, TRIANGLES.reshape(-1), game, DTYPE, dict(policy=himi_tangent.PRESET_2_0))
        numpy.testing.assert_allclose(
            himi2['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)
        self.assertFalse(numpy.array_equal(himi2['COLOR'], vb['COLOR']))
        numpy.testing.assert_array_equal(himi2['COLOR'][:, 3], vb['COLOR'][:, 3])


class ExportPipelineTests(unittest.TestCase):
    """One SubMeshModel built the way an export builds it."""

    def _flat_object(self, name):
        """Return a linked flat quad object with a UV map and one shape key."""
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(FLAT_POSITIONS.tolist(), [], FLAT_TRIANGLES.tolist())
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)
        # Loops follow the triangle order, so the per-loop UVs are the per-vertex
        # UVs indexed by the corner order.
        loop_uvs = FLAT_UVS[FLAT_TRIANGLES.reshape(-1)].reshape(-1)
        mesh.uv_layers.new(name='TEXCOORD.xy').data.foreach_set('uv', loop_uvs.tolist())
        obj.shape_key_add(name='Basis')
        bend = obj.shape_key_add(name='Bend')
        bend.data[2].co.z = 1
        return obj, bend

    def _build(self, obj, options):
        """Return the SubMeshModel an export would build for this object."""
        from MIMIBlender.model.draw_call_model import DrawCallModel
        from MIMIBlender.model.submesh_model import SubMeshModel

        elements = [dict(SemanticName=name, SemanticIndex=0, Format=fmt, ByteWidth=width,
                         Category=category)
                    for name, fmt, width, category in (
                        ('POSITION', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('NORMAL', 'R32G32B32_FLOAT', 12, 'Position'),
                        ('TANGENT', 'R32G32A32_FLOAT', 16, 'Position'),
                        ('TEXCOORD', 'R32G32_FLOAT', 8, 'Texcoord'))]
        metadata = SimpleNamespace(MatchCS='', MatchUAVBytes=0,
                                   JsonDict={'CategoryBufferList': [{'D3D11ElementList': elements}]})
        draw = DrawCallModel(obj_name=obj.name, submesh_name='LOD0.12345678-0')
        with patch('MIMIBlender.model.submesh_model.MMTWorkSpace.check_and_get_submesh_json_path',
                   return_value='fixture.json'), \
             patch('MIMIBlender.model.submesh_model.SubmeshJson', return_value=metadata), \
             patch('MIMIBlender.utils.export_utils.BlueprintExportHelper.'
                   'get_current_shapekeyname_mkey_dict', return_value={'Bend': SimpleNamespace()}):
            return SubMeshModel(drawcall_model_list=[draw], outline_options=options)

    def _exported_arrays(self, model):
        """Return the base buffer, its UVs and the triangle indices."""
        position_dtype = category_dtype(model.d3d11_game_type, 'Position')
        uv_dtype = category_dtype(model.d3d11_game_type, 'Texcoord')
        base = numpy.frombuffer(model.category_buffer_dict['Position'].tobytes(),
                                dtype=position_dtype)
        uvs = numpy.frombuffer(model.category_buffer_dict['Texcoord'].tobytes(), dtype=uv_dtype)
        triangles = numpy.asarray(model.ib, dtype=numpy.int64).reshape(-1, 3)
        return base, uvs, triangles

    def test_base_and_morph_both_carry_the_measured_rule(self):
        # The real pipeline joins, triangulates and deduplicates before the
        # policy runs, so this case checks the rule on the exported vertices
        # rather than on the Blender mesh, and checks the morph too.
        for preset in PRESETS:
            GlobalConfig.logic_name = preset
            module = module_for(preset)
            obj, bend = self._flat_object('game_tangent_pipeline_%s' % preset)
            source = [tuple(vertex.co) for vertex in obj.data.vertices]
            source_shape = [tuple(vertex.co) for vertex in bend.data]
            # mode stays LEGACY on purpose: the row must not depend on the
            # blueprint-level MODERN switch.
            sink = {}
            model = self._build(obj, dict(mode='LEGACY', policy=module.DEFAULT_FAMILY,
                                          w_mode=module.W_MODES[0], report_sink=sink))
            base, uvs, triangles = self._exported_arrays(model)
            used = numpy.unique(triangles)
            uv_field = game_tangent_uv_field(uvs.dtype)
            expected = module.rebuild(base['POSITION'].astype(numpy.float64),
                                      base['NORMAL'].astype(numpy.float64),
                                      uvs[uv_field].astype(numpy.float64),
                                      triangles, module.DEFAULT_FAMILY)
            numpy.testing.assert_allclose(
                base['TANGENT'][used, :3], expected[used, :3], atol=1e-6)
            # The morph is rebuilt with the same rule on the deformed positions,
            # so it differs from the base instead of reverting to a raw tangent.
            shape = model.shape_key_buffer_dict['Bend'].element_vertex_ndarray
            # A morph buffer carries only the Position-category streams, so its
            # own UV field is zero-filled and the rule has to read the UVs of
            # the base rows the morph shares.
            shape_expected = module.rebuild(shape['POSITION'].astype(numpy.float64),
                                            shape['NORMAL'].astype(numpy.float64),
                                            uvs[uv_field].astype(numpy.float64),
                                            triangles, module.DEFAULT_FAMILY)
            numpy.testing.assert_allclose(
                shape['TANGENT'][used, :3], shape_expected[used, :3], atol=1e-6)
            # No morph vertex may be left without a direction.
            self.assertTrue(numpy.all(
                numpy.linalg.norm(shape['TANGENT'][used, :3], axis=1) > 0.5))
            self.assertFalse(numpy.allclose(
                base['TANGENT'][used, :3], shape['TANGENT'][used, :3], atol=1e-6))
            # The report reached the option sink the node reads back.
            self.assertEqual(sink['policy_used'], module.DEFAULT_FAMILY)
            self.assertTrue(sink['written'])
            # The source mesh and its shape key are untouched.
            self.assertEqual(source, [tuple(vertex.co) for vertex in obj.data.vertices])
            self.assertEqual(source_shape, [tuple(vertex.co) for vertex in bend.data])

    def test_an_established_auto_row_is_followed_by_the_morph(self):
        # mode stays MODERN on purpose: a row owns TANGENT whatever the
        # blueprint-level mode says, so the morph has to follow the rule the
        # base buffer ended up with instead of falling back to the default.
        for preset in PRESETS:
            GlobalConfig.logic_name = preset
            module = module_for(preset)
            # The family that has to win is not the default one of either
            # preset, so a morph that fell back to the default would show.
            family = (himi_tangent.FAMILY_SMOOTH_STORED if preset == 'HIMI'
                      else srmi_tangent.FAMILY_UV_TANGENT)
            obj, _bend = self._flat_object('game_tangent_auto_%s' % preset)
            # A first pass reads what the export writes for this mesh: the
            # pipeline rotates Blender space into game space, so the imported
            # channel has to be built from the exported arrays and not from the
            # source ones.  This is what a real import stores as well.
            probe = self._build(obj, dict(mode='MODERN', policy=module.DEFAULT_FAMILY,
                                          report_sink={}))
            probe_base, probe_uvs, probe_triangles = self._exported_arrays(probe)
            self.assertEqual(len(probe_base), len(FLAT_POSITIONS))
            probe_uv = probe_uvs[game_tangent_uv_field(probe_uvs.dtype)]
            stored = module.rebuild(probe_base['POSITION'].astype(numpy.float64),
                                    probe_base['NORMAL'].astype(numpy.float64),
                                    probe_uv.astype(numpy.float64),
                                    probe_triangles, family).astype(numpy.float32)
            store_raw_bytes(obj.data, RAW_TANGENT_ATTRIBUTE_PREFIX, stored, 16)
            # The second pass measures that channel and follows the winner.
            sink = {}
            model = self._build(obj, dict(mode='MODERN', policy=module.POLICY_AUTO,
                                          report_sink=sink))
            base, uvs, triangles = self._exported_arrays(model)
            base_uv = uvs[game_tangent_uv_field(uvs.dtype)]
            used = numpy.unique(triangles)
            self.assertTrue(sink['reference'])
            self.assertTrue(sink['established'])
            self.assertEqual(sink['policy_used'], family)
            # The morph follows that rule, not the default family.
            shape = model.shape_key_buffer_dict['Bend'].element_vertex_ndarray
            # The morph shares the UV stream of the base, so the rule reads the
            # base rows here as well.
            shape_expected = module.rebuild(shape['POSITION'].astype(numpy.float64),
                                            shape['NORMAL'].astype(numpy.float64),
                                            base_uv.astype(numpy.float64),
                                            triangles, family)
            numpy.testing.assert_allclose(
                shape['TANGENT'][used, :3], shape_expected[used, :3], atol=1e-6)
            self.assertTrue(numpy.all(
                numpy.linalg.norm(shape['TANGENT'][used, :3], axis=1) > 0.5))
            # The morph never overwrote the report the node row shows.
            self.assertEqual(sink['policy_used'], family)
            self.assertTrue(sink['written'])
            # The base channel really is the one that was imported.
            numpy.testing.assert_array_equal(base['TANGENT'][used, :3], stored[used, :3])

    def test_the_game_branch_wins_over_the_modern_branch(self):
        # The ordering itself is what the previous case depends on, so it is
        # observed directly: a MODERN blueprint with a row still takes the game
        # shape-key branch, which is the only one that isolates the report.
        GlobalConfig.logic_name = LogicName.SRMI
        obj, _bend = self._flat_object('game_tangent_order')
        with patch('MIMIBlender.utils.outline_utils.game_options_for_shape_key',
                   wraps=outline_utils.game_options_for_shape_key) as spy:
            self._build(obj, dict(mode='MODERN', policy=srmi_tangent.POLICY_AUTO))
        self.assertTrue(spy.called)


class SmoothPolyTests(unittest.TestCase):
    """The source-polygon rules, the families that need Blender's own pairing.

    The real meshes only say that the HI3 rule reaches 51.39 % of the
    borrowed-slot vertices; they cannot say whether the rule is the *right*
    rule, because their source polygons are unknown.  A synthetic grid whose
    source quads are known does: there the rule has to reproduce a ground truth
    computed independently, and the triangle model has to fail, or the control
    proves nothing.

    The two HSR families share the pairing and the polygon normal with the HI3
    rule and differ only in the weight, so the same grid answers all three: the
    weight-one family has to match the HI3 ground truth, the angle family has to
    match a ground truth that weights every corner by the polygon's own interior
    angle, and the two ground truths have to disagree with each other or the
    second family would be a copy of the first.
    """

    @staticmethod
    def _saddle_grid(nx=5, ny=5, shear=0.0, height=0.15):
        """Return ``(positions, quads, triangles)`` of a triangulated quad grid.

        The surface is a saddle rather than a plane, so welding one normal per
        triangle and welding one normal per source quad give different answers;
        on a flat grid every family would agree and the control would be
        meaningless.

        ``shear`` tilts the grid, which is what makes the interior corner angles
        of a cell differ from a right angle.  Spacing cannot do that: on an
        axis-aligned grid every corner of every cell is a right angle however
        the rows and columns are spaced, so the two weight modes would be the
        same rule there.  ``height`` steepens the saddle, which widens the
        spread of the polygon normals around one vertex and therefore how far a
        reweighting can move the answer.

        Blender's pairing is pinned to a 40 degree shape threshold, so a shear
        large enough to push a cell past it makes the rule fall back to lone
        triangles instead of the source quads.  The control below stays well
        inside that limit on purpose; a grid that crossed it would make the
        rule miss its own ground truth and say nothing about the weight.
        """
        xs = numpy.linspace(0.0, 1.0, nx + 1)
        ys = numpy.linspace(0.0, 1.0, ny + 1)
        positions = numpy.array([[x + shear * y, y, height * x * y] for y in ys for x in xs],
                                dtype=numpy.float32)
        quads = []
        for j in range(ny):
            for i in range(nx):
                a = j * (nx + 1) + i
                quads.append((a, a + 1, a + 1 + nx + 1, a + nx + 1))
        quads = numpy.asarray(quads, dtype=numpy.int64)
        # Every quad is split along the same diagonal, so the two triangles
        # share an edge and Blender has something to pair back together.
        triangles = []
        for quad in quads:
            triangles.append((quad[0], quad[1], quad[2]))
            triangles.append((quad[0], quad[2], quad[3]))
        return positions, quads, numpy.asarray(triangles, dtype=numpy.int64)

    @staticmethod
    def _polygon_ground_truth(positions, quads):
        """One unit Newell normal per source quad, weight one, summed per vertex.

        It is a plain loop over the source quads on purpose: the expectation
        shares no code with the rule it is compared against.
        """
        accumulated = numpy.zeros((len(positions), 3), dtype=numpy.float64)
        for quad in quads:
            points = positions[quad].astype(numpy.float64)
            normal = numpy.zeros(3)
            for corner in range(1, len(quad) - 1):
                normal += numpy.cross(points[corner] - points[0],
                                      points[corner + 1] - points[0])
            normal = normal / max(float(numpy.linalg.norm(normal)), 1e-30)
            for corner in range(len(quad)):
                accumulated[quad[corner]] += normal
        length = numpy.linalg.norm(accumulated, axis=1, keepdims=True)
        return accumulated / numpy.maximum(length, 1e-30)

    @staticmethod
    def _polygon_angle_ground_truth(positions, quads):
        """One unit Newell normal per source quad, weighted by its corner angles.

        The weight is the angle the two polygon edges make at that corner, which
        is a property of the quad and not of the two triangles it was split
        into.  Like the weight-one expectation above it is a plain loop, so it
        shares no code with the rule it is compared against.
        """
        accumulated = numpy.zeros((len(positions), 3), dtype=numpy.float64)
        for quad in quads:
            points = positions[quad].astype(numpy.float64)
            normal = numpy.zeros(3)
            for corner in range(1, len(quad) - 1):
                normal += numpy.cross(points[corner] - points[0],
                                      points[corner + 1] - points[0])
            normal = normal / max(float(numpy.linalg.norm(normal)), 1e-30)
            for corner in range(len(quad)):
                following = points[(corner + 1) % len(quad)] - points[corner]
                previous = points[(corner - 1) % len(quad)] - points[corner]
                angle = float(numpy.arctan2(
                    numpy.linalg.norm(numpy.cross(following, previous)),
                    numpy.dot(following, previous)))
                accumulated[quad[corner]] += normal * angle
        length = numpy.linalg.norm(accumulated, axis=1, keepdims=True)
        return accumulated / numpy.maximum(length, 1e-30)

    def test_the_polygon_rule_reproduces_a_known_polygon_channel(self):
        positions, quads, triangles = self._saddle_grid()
        truth = self._polygon_ground_truth(positions, quads)
        generated = himi_tangent.smooth_poly(positions, triangles)
        angle = himi_tangent.tangent_error_deg(truth, generated)
        self.assertLess(float(angle.max()), 1e-4)
        # The fourth component follows the outline slot convention.
        numpy.testing.assert_array_equal(generated[:, 3], -1.0)
        # The triangle model has to miss the same answer, or the control would
        # pass for a rule that welded the wrong thing.
        face = numpy.cross(positions[triangles[:, 1]] - positions[triangles[:, 0]],
                           positions[triangles[:, 2]] - positions[triangles[:, 0]])
        face = face / numpy.maximum(numpy.linalg.norm(face, axis=1, keepdims=True), 1e-30)
        accumulated = numpy.zeros((len(positions), 3), dtype=numpy.float64)
        for corner in range(3):
            for column in range(3):
                accumulated[:, column] += numpy.bincount(
                    triangles[:, corner], weights=face[:, column], minlength=len(positions))
        triangle_direction = accumulated / numpy.maximum(
            numpy.linalg.norm(accumulated, axis=1, keepdims=True), 1e-30)
        self.assertGreater(
            float(himi_tangent.tangent_error_deg(truth, triangle_direction).max()), 0.5)

    def test_the_polygon_rule_runs_without_a_uv_set(self):
        # A mesh whose game type carries no TEXCOORD still has to be measured and
        # written, so the family may not ask for one.
        self.assertFalse(himi_tangent.needs_uv(himi_tangent.FAMILY_SMOOTH_POLY))
        self.assertIn(himi_tangent.FAMILY_SMOOTH_POLY, himi_tangent.uv_free_families())
        self.assertEqual(himi_tangent.available_families(None),
                         (himi_tangent.FAMILY_SMOOTH_STORED, himi_tangent.FAMILY_SMOOTH_FACE,
                          himi_tangent.FAMILY_SMOOTH_POLY))
        # A pinned row on a buffer without TEXCOORD writes instead of refusing.
        dtype = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4)])
        vb = numpy.zeros(len(POSITIONS), dtype=dtype)
        vb['POSITION'] = POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (0.0, 1.0, 0.0, 1.0)
        result = rebuild_tangent_game(vb, TRIANGLES.reshape(-1), 'HIMI',
                                      dict(policy=himi_tangent.FAMILY_SMOOTH_POLY))
        expected = himi_tangent.smooth_poly(POSITIONS, TRIANGLES, None)
        numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED, :3], atol=1e-6)
        numpy.testing.assert_array_equal(result['TANGENT'][USED, 3], -1.0)

    def test_the_polygon_rule_is_appended_so_old_rows_keep_their_meaning(self):
        # A callback based enum list persists an integer index, so a new family
        # may only be appended.  This pins the order the module and the dropdown
        # hand out, which is what an old blueprint stored.
        self.assertEqual(himi_tangent.FAMILIES[-1], himi_tangent.FAMILY_SMOOTH_POLY)
        self.assertEqual(himi_tangent.POLICIES[-1], himi_tangent.FAMILY_SMOOTH_POLY)
        self.assertEqual(policy.row_policies('HIMI')[-1], himi_tangent.FAMILY_SMOOTH_POLY)
        with patch('MIMIBlender.blueprint.blueprint_node_tangent_policy.tr',
                   lambda text: text):
            items = blueprint_node_tangent_policy._himi_policy_items(None, None)
        self.assertEqual([item[0] for item in items][-1], himi_tangent.FAMILY_SMOOTH_POLY)

    def test_the_dump_records_the_knobs_the_polygon_numbers_bind_to(self):
        # The shares belong to one Blender build and four knobs, so a dump that
        # scored a source-polygon rule has to say which ones, and a dump whose
        # candidates carry none has to stay as short as it was.
        stored = fan_buffer()['TANGENT'].astype(numpy.float64)
        rows, _best = himi_tangent.measure(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64),
            TRIANGLES, stored)
        text = policy.format_report({'submesh': 'LOD0.12345678-0', 'candidates': rows}, 'HIMI')
        self.assertIn('topology_influence 1.0', text)
        self.assertIn('SMOOTH_POLY', text)
        # HSR names its own two source-polygon families, and they run on the
        # same pairing, so the same knobs line has to appear for a dump that
        # scored them.
        srmi_rows, _best = srmi_tangent.measure(
            POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64),
            TRIANGLES, stored)
        text = policy.format_report({'submesh': 'LOD0.12345678-0', 'candidates': srmi_rows},
                                    'SRMI')
        self.assertIn('topology_influence 1.0', text)
        self.assertIn('SMOOTH_POLY_ANGLE', text)
        # A dump that scored no source-polygon rule stays as short as it was.
        plain = [row for row in srmi_rows if not row['family'].startswith('SMOOTH_POLY')]
        text = policy.format_report({'submesh': 'LOD0.12345678-0', 'candidates': plain},
                                    'SRMI')
        self.assertNotIn('topology_influence', text)

    def test_the_hsr_polygon_families_reproduce_a_known_polygon_channel(self):
        # The two HSR families share the pairing and the polygon normal with the
        # HI3 rule and differ only in the weight, so the known grid answers both.
        # The sheared grid is what separates them: its cells are parallelograms,
        # so a vertex carries corner angles of about 63 and 117 degrees, and the
        # two weight modes are genuinely different rules there.
        positions, quads, triangles = self._saddle_grid(nx=4, ny=4, shear=0.5, height=0.5)
        one_truth = self._polygon_ground_truth(positions, quads)
        angle_truth = self._polygon_angle_ground_truth(positions, quads)
        # The families read no normal and no UV set, so a zero normal column and
        # ``None`` are what an ordinary caller without them would hand over.
        normals = numpy.zeros((len(positions), 3), dtype=numpy.float64)
        one = srmi_tangent.rebuild_xyz(positions, normals, None, triangles,
                                       srmi_tangent.FAMILY_SMOOTH_POLY_ONE)
        angle = srmi_tangent.rebuild_xyz(positions, normals, None, triangles,
                                         srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE)
        self.assertLess(float(himi_tangent.tangent_error_deg(one_truth, one).max()), 1e-4)
        self.assertLess(float(himi_tangent.tangent_error_deg(angle_truth, angle).max()), 1e-4)
        # The two weights have to be different rules on this grid, or the second
        # family would be a copy of the first and the control above would prove
        # nothing about the weight.
        self.assertGreater(float(himi_tangent.tangent_error_deg(one_truth, angle).max()), 0.5)
        # And the angle family may not be the triangle model in disguise: the
        # published triangle families read the two triangles the quad was split
        # into, so both of them have to miss the polygon-angle answer.
        for family in (srmi_tangent.FAMILY_ONE, srmi_tangent.FAMILY_ANGLE):
            triangle_model = srmi_tangent.rebuild_xyz(positions, normals, None, triangles, family)
            self.assertGreater(
                float(himi_tangent.tangent_error_deg(angle_truth, triangle_model).max()), 0.5,
                family)

    def test_the_hsr_polygon_families_need_no_uv_set(self):
        # A mesh whose game type carries no TEXCOORD still has to be measured
        # and written, so neither family may ask for one.
        for family in (srmi_tangent.FAMILY_SMOOTH_POLY_ONE, srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE):
            self.assertFalse(srmi_tangent.needs_uv(family))
            self.assertIn(family, srmi_tangent.uv_free_families())
            self.assertIn(family, srmi_tangent.available_families(None))
        # A pinned row on a buffer without TEXCOORD writes instead of refusing.
        dtype = numpy.dtype([('POSITION', 'f4', 3), ('NORMAL', 'f4', 3), ('TANGENT', 'f4', 4)])
        vb = numpy.zeros(len(POSITIONS), dtype=dtype)
        vb['POSITION'] = POSITIONS
        vb['NORMAL'] = (0.0, 0.0, 1.0)
        vb['TANGENT'] = (0.0, 1.0, 0.0, 1.0)
        for family in (srmi_tangent.FAMILY_SMOOTH_POLY_ONE, srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE):
            result = rebuild_tangent_game(vb, TRIANGLES.reshape(-1), 'SRMI', dict(policy=family))
            expected = srmi_tangent.rebuild_xyz(POSITIONS.astype(numpy.float64), NORMALS, None,
                                                TRIANGLES, family)
            numpy.testing.assert_allclose(result['TANGENT'][USED, :3], expected[USED, :3],
                                          atol=1e-6)

    def test_the_hsr_polygon_families_are_appended_so_old_rows_keep_their_meaning(self):
        # A callback based enum list persists an integer index, so a new family
        # may only be appended.  This pins the order the module and the dropdown
        # hand out, which is what an old blueprint stored.
        tail = (srmi_tangent.FAMILY_SMOOTH_POLY_ONE, srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE)
        self.assertEqual(srmi_tangent.FAMILIES[-2:], tail)
        self.assertEqual(srmi_tangent.POLICIES[-2:], tail)
        self.assertEqual(policy.row_policies('SRMI')[-2:], tail)
        with patch('MIMIBlender.blueprint.blueprint_node_tangent_policy.tr',
                   lambda text: text):
            items = blueprint_node_tangent_policy._srmi_policy_items(None, None)
        self.assertEqual(tuple(item[0] for item in items)[-2:], tail)

    def test_the_hsr_polygon_families_are_dropped_where_blender_is_missing(self):
        # The pairing needs bmesh, so an interpreter without it has to leave
        # both families out of a measurement instead of failing in the middle
        # of one, while a rule that was pinned by hand stays a loud failure.
        self.assertTrue(himi_tangent_poly.available())
        uvs = UVS.astype(numpy.float64)
        with patch('MIMIBlender.utils.himi_tangent_poly.available', return_value=False):
            families = srmi_tangent.available_families(uvs)
            self.assertNotIn(srmi_tangent.FAMILY_SMOOTH_POLY_ONE, families)
            self.assertNotIn(srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE, families)
            rows, _best = srmi_tangent.measure(
                POSITIONS.astype(numpy.float64), NORMALS, uvs, TRIANGLES,
                fan_buffer()['TANGENT'].astype(numpy.float64))
            with self.assertRaises(ValueError):
                srmi_tangent.rebuild_xyz(POSITIONS.astype(numpy.float64), NORMALS, uvs,
                                         TRIANGLES, srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE)
        scored = [row['family'] for row in rows]
        self.assertNotIn(srmi_tangent.FAMILY_SMOOTH_POLY_ONE, scored)
        self.assertNotIn(srmi_tangent.FAMILY_SMOOTH_POLY_ANGLE, scored)
        # The families that need no pairing are still scored, so dropping the
        # two really is a narrowing and not a refusal.
        self.assertIn(srmi_tangent.FAMILY_ANGLE, scored)

    def test_the_polygon_rule_is_dropped_where_blender_is_missing(self):
        # The rule needs Blender's own triangle pairing, so an interpreter
        # without bmesh has to leave it out of a measurement instead of failing
        # in the middle of one.
        self.assertTrue(himi_tangent_poly.available())
        with patch('MIMIBlender.utils.himi_tangent_poly.available', return_value=False):
            families = himi_tangent.available_families(UVS.astype(numpy.float64))
            self.assertNotIn(himi_tangent.FAMILY_SMOOTH_POLY, families)
            rows, _best = himi_tangent.measure(
                POSITIONS.astype(numpy.float64), NORMALS, UVS.astype(numpy.float64),
                TRIANGLES, fan_buffer()['TANGENT'].astype(numpy.float64))
        self.assertNotIn(himi_tangent.FAMILY_SMOOTH_POLY, [row['family'] for row in rows])

    def test_weld_groups_hands_out_one_representative_per_group(self):
        # weld_key now delegates to weld_groups, so the two have to keep
        # agreeing and the representative has to be a real member of its group.
        positions = POSITIONS.astype(numpy.float64)
        group, representative = himi_tangent.weld_groups(positions)
        numpy.testing.assert_array_equal(group, himi_tangent.weld_key(positions))
        self.assertEqual(len(representative), int(group.max()) + 1)
        self.assertEqual(len(numpy.unique(representative)), len(representative))
        numpy.testing.assert_array_equal(group[representative],
                                        numpy.arange(len(representative)))
        # The fan fixture welds vertex 0 and vertex 3, which share the origin.
        self.assertEqual(int(group[0]), int(group[3]))


def _run(case):
    """Run one test case class and return its result."""
    return unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(case))


try:
    # Every class runs even when an earlier one failed, so one Blender start
    # reports the whole picture instead of only the first broken group.
    results = [_run(case) for case in (PolicyNodeTests, GameRebuildTests,
                                       BufferDispatchTests, ExportPipelineTests,
                                       SmoothPolyTests)]
    if not all(item.wasSuccessful() for item in results):
        raise AssertionError('HIMI / SRMI TANGENT policy regressions failed')
finally:
    addon.unregister()

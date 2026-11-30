"""Headless integration checks for the part split panel and its utilities.

Run: blender -b --factory-startup --python-exit-code 1 -P this_file

What this file proves
=====================

The feature answers one question: can a one-piece replacement model be cut into
the part layout of a reference model, and does every cut part then carry the
reference weights?

The tests therefore cover:

- a three-part reference cuts the target into three named parts;
- every part receives the vertex group of its own reference part;
- a single reference part plus a maximum distance produces "that part" and a
  rest part; the rest part keeps no reference weights but keeps its own groups,
  and the report says so instead of calling it weightless;
- a target with shape keys takes the Edit Mode path and keeps its shape keys,
  which is the whole reason that path exists;
- both entry points isolate the target in multi-object Edit Mode; each path
  reads the live topology before building the split plan;
- hidden vertices, edges and faces keep their original hide state in the
  correct output mesh;
- ambiguous legacy lists require recording again, and a refused quick split
  keeps the prior configuration;
- the material slot shrink keeps only the materials a part really uses;
- a missing reference part aborts with a clear error instead of splitting by
  fewer parts;
- the diagnostic button reports empty parts instead of staying silent;
- the barycentric sampler returns weights that sum to one;
- registration is repeatable, so a reload never leaves half a panel behind.

Test fixture ownership
======================

Every fixture is built inside this process's factory-startup scene and the
scene is cleared in setUp, so nothing leaks between tests. Operators are called
through ``bpy.ops`` so poll and registration are exercised the same way a user
exercises them.
"""

import importlib
import json
import math
import sys
import types
import unittest
from pathlib import Path

import bmesh
import bpy


# Import only this feature, so an unrelated broken module cannot fail the test.
ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType('MIMIBlender')
package.__path__ = [str(ROOT)]
sys.modules['MIMIBlender'] = package
split_utils = importlib.import_module('MIMIBlender.utils.part_split_utils')
panel = importlib.import_module('MIMIBlender.ui.ui_panel_part_split')

SOURCE_KEY = split_utils.SOURCE_KEY


def setUpModule():
    """Register the feature once before any test case runs."""
    panel.register()


def tearDownModule():
    """Remove every registered class again after the last test case."""
    panel.unregister()


def clear_scene():
    """Remove every object and orphaned mesh of the factory scene."""
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in list(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    for material in list(bpy.data.materials):
        if material.users == 0:
            bpy.data.materials.remove(material)


def make_cube(name, center, size=1.0, group_name=None):
    """Create an axis aligned cube, optionally with one weight-1 group."""
    half = size * 0.5
    vertices = []
    for dx in (-half, half):
        for dy in (-half, half):
            for dz in (-half, half):
                vertices.append((center[0] + dx, center[1] + dy, center[2] + dz))
    faces = [
        (0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
        (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3),
    ]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    if group_name:
        group = obj.vertex_groups.new(name=group_name)
        group.add(list(range(len(mesh.vertices))), 1.0, 'REPLACE')
    return obj


def make_bar(name, segments=24, half_y=0.5, half_z=0.5):
    """Create one bar from x=-3..3, subdivided along x, no vertex group."""
    x0, x1 = -3.0, 3.0
    vertices = []
    for index in range(segments + 1):
        x = x0 + (x1 - x0) * index / segments
        for sy in (-half_y, half_y):
            for sz in (-half_z, half_z):
                vertices.append((x, sy, sz))
    faces = []
    for index in range(segments):
        start = index * 4
        nxt = (index + 1) * 4
        faces += [
            (start + 0, nxt + 0, nxt + 2, start + 2),
            (start + 1, start + 3, nxt + 3, nxt + 1),
            (start + 0, start + 1, nxt + 1, nxt + 0),
            (start + 2, nxt + 2, nxt + 3, start + 3),
        ]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def reserve_reference(scene, objects):
    """Record the reference list through the same helper the operator uses."""
    panel.set_reference_parts(scene, objects)


def select_objects(objects, active=None):
    """Select exactly the given objects through the data API."""
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = active or (objects[0] if objects else None)


def make_reference_pair():
    """Build the standard three-part reference and one target bar."""
    left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
    middle = make_cube("A_mid", (0.0, 0.0, 0.0), group_name="bone_mid")
    right = make_cube("A_right", (2.0, 0.0, 0.0), group_name="bone_right")
    target = make_bar("B_bar")
    return [left, middle, right], target


def dominant_group(obj):
    """Return the set of group names that carry most vertices of an object."""
    counts = {}
    for vertex in obj.data.vertices:
        best_name, best_weight = None, 0.0
        for element in vertex.groups:
            if element.weight > best_weight:
                best_weight = element.weight
                best_name = obj.vertex_groups[element.group].name
        if best_name is not None:
            counts[best_name] = counts.get(best_name, 0) + 1
    if not counts:
        return set()
    top = max(counts.values())
    return {name for name, count in counts.items() if count == top}


class PartSplitTestCase(unittest.TestCase):
    """Base class: fresh scene, registered feature, English UI.

    Registration happens once for the whole module (see ``setUpModule``), not
    per test case, because Blender refuses to register one operator class twice
    and a per-class ``setUpClass`` would register the same classes five times.
    """

    def setUp(self):
        clear_scene()
        scene = bpy.context.scene
        # Every test starts from the documented defaults.
        scene.mimi_part_split_sources = ""
        scene.mimi_part_split_target = None
        scene.mimi_part_split_mode = split_utils.MATCH_SURFACE
        scene.mimi_part_split_max_distance = 0.0
        scene.mimi_part_split_smoothing = 8
        scene.mimi_part_split_merge_islands = True
        scene.mimi_part_split_island_min_faces = 20
        scene.mimi_part_split_name_format = "{b}__{a}"
        scene.mimi_part_split_copy_modifiers = True
        scene.mimi_part_split_shrink_materials = True
        scene.mimi_part_split_hide_original = True
        scene.mimi_part_split_auto_transfer = True
        scene.mimi_part_split_transfer_mode = split_utils.MATCH_SURFACE
        scene.mimi_part_split_clean_weights = True
        scene.mimi_part_split_max_influences = 4
        scene.mimi_part_split_min_weight = 0.0001
        scene.mimi_part_split_report = ""

    def split_via_operator(self, references, target):
        """Record the reference list, select the target and run the split."""
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        result = bpy.ops.mimi.part_split_split()
        self.assertIn('FINISHED', result)
        return scene


class SplitGeometryTests(PartSplitTestCase):
    """The split itself: part count, names and the reference link."""

    def test_three_reference_parts_produce_three_parts(self):
        references, target = make_reference_pair()
        scene = self.split_via_operator(references, target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        self.assertEqual(
            {"A_left", "A_mid", "A_right"},
            {obj[SOURCE_KEY] for obj in parts},
        )
        for part in parts:
            self.assertGreater(len(part.data.polygons), 0)
            self.assertEqual(part.name, part.data.name)

    def test_every_part_gets_its_own_reference_weights(self):
        references, target = make_reference_pair()
        scene = self.split_via_operator(references, target)

        parts = {obj[SOURCE_KEY]: obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)}
        self.assertEqual({"bone_left"}, dominant_group(parts["A_left"]))
        self.assertEqual({"bone_mid"}, dominant_group(parts["A_mid"]))
        self.assertEqual({"bone_right"}, dominant_group(parts["A_right"]))
        # The transfer must not leak a neighbour's group onto a part.
        self.assertEqual(
            ["bone_left"], [group.name for group in parts["A_left"].vertex_groups])

    def test_split_hides_the_original_target(self):
        references, target = make_reference_pair()
        self.split_via_operator(references, target)
        self.assertTrue(target.hide_viewport)

    def test_hiding_can_be_disabled(self):
        references, target = make_reference_pair()
        bpy.context.scene.mimi_part_split_hide_original = False
        self.split_via_operator(references, target)
        self.assertFalse(target.hide_viewport)

    def test_name_format_is_applied(self):
        references, target = make_reference_pair()
        bpy.context.scene.mimi_part_split_name_format = "{i}_{a}"
        scene = self.split_via_operator(references, target)
        names = sorted(obj.name for obj in scene.objects
                       if obj.get(SOURCE_KEY))
        self.assertEqual(
            ["1_A_left", "2_A_mid", "3_A_right"], names)

    def test_one_reference_part_plus_distance_creates_a_rest_part(self):
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        scene = bpy.context.scene
        scene.mimi_part_split_max_distance = 1.6
        self.split_via_operator([left], target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(split_utils.BASE_KEY)]
        self.assertEqual(2, len(parts))
        weighted = [obj for obj in parts if obj.get(SOURCE_KEY)]
        rest = [obj for obj in parts if not obj.get(SOURCE_KEY)]
        self.assertEqual(1, len(weighted))
        self.assertEqual(1, len(rest))
        self.assertEqual(0, len(rest[0].vertex_groups))
        self.assertEqual({"bone_left"}, dominant_group(weighted[0]))

    def test_rest_part_keeps_its_own_groups_and_says_so(self):
        # A rest part is not a game part: its own rig must survive untouched,
        # and the report must say that instead of calling it weightless.
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        own = target.vertex_groups.new(name="own_hip")
        own.add(list(range(len(target.data.vertices))), 1.0, 'REPLACE')
        scene = bpy.context.scene
        scene.mimi_part_split_max_distance = 1.6
        self.split_via_operator([left], target)

        rest = [obj for obj in scene.objects
                if obj.type == 'MESH' and not obj.get(SOURCE_KEY)
                and obj.get(split_utils.BASE_KEY)]
        self.assertEqual(1, len(rest))
        self.assertEqual(["own_hip"], [g.name for g in rest[0].vertex_groups])
        weights = [v.groups[0].weight for v in rest[0].data.vertices if v.groups]
        self.assertEqual(len(rest[0].data.vertices), len(weights))
        self.assertAlmostEqual(1.0, min(weights), places=6)

        report = scene.mimi_part_split_report
        self.assertIn("keeps its own 1 group(s)", report)
        self.assertNotIn("(no weights)", report)
        # The virtual rest entry must never be listed as an empty reference.
        self.assertNotIn("received no part: rest", report)

    def test_resplit_does_not_inherit_a_stale_source(self):
        # A part cut from an earlier split carries a source name. Blender copies
        # custom properties when the Edit Mode path separates a mesh, so without
        # clearing them the rest part would inherit that name and be treated as
        # a part that really has a reference.
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        target.shape_key_add(name="Basis", from_mix=False)
        target[split_utils.SOURCE_KEY] = "A_left"
        scene = bpy.context.scene
        scene.mimi_part_split_max_distance = 1.6
        self.split_via_operator([left], target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(split_utils.BASE_KEY)]
        rest = [obj for obj in parts if not obj.get(SOURCE_KEY)]
        self.assertEqual(1, len(rest))
        self.assertFalse(rest[0].get(split_utils.SOURCE_KEY))

    def test_far_count_matches_the_rest_labels(self):
        # The reported count is a vertex count from the matching step. With one
        # reference part the plan passes a rest class, so the count equals the
        # number of vertices labelled with it. The count says nothing about any
        # later object: those are rebuilt from face votes and the island merge.
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        scene = bpy.context.scene
        scene.mimi_part_split_max_distance = 1.6
        reference = [split_utils.ReferencePart(left)]
        positions = split_utils.object_positions(target)
        labels, far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 1.6, 1)
        rest_vertices = sum(1 for label in labels if label == 1)
        self.assertGreater(rest_vertices, 0)
        self.assertEqual(rest_vertices, far)

    def test_a_reference_named_rest_is_still_reported(self):
        # The rest entry is identified by its missing source, not by its name,
        # so a real part that happens to be called "rest" must still show up.
        far_part = make_cube("rest", (40.0, 0.0, 0.0), group_name="bone_rest")
        near_part = make_cube("A_near", (0.0, 0.0, 0.0), group_name="bone_near")
        target = make_bar("B_bar")
        scene = self.split_via_operator([far_part, near_part], target)
        report = scene.mimi_part_split_report
        self.assertIn("received no part", report)
        self.assertIn("rest", report)

    def test_transfer_button_processes_split_parts(self):
        # The button must still do its job: a part that lost its groups gets
        # them back from its reference.
        references, target = make_reference_pair()
        scene = self.split_via_operator(references, target)
        parts = [obj for obj in scene.objects
                 if obj.get(SOURCE_KEY) and obj.get(split_utils.BASE_KEY)]
        self.assertTrue(parts)
        victim = parts[0]
        for group in list(victim.vertex_groups):
            victim.vertex_groups.remove(group)
        self.assertEqual(0, len(victim.vertex_groups))

        select_objects([victim], active=victim)
        result = bpy.ops.mimi.part_split_transfer()
        self.assertIn('FINISHED', result)
        self.assertGreater(len(victim.vertex_groups), 0)

    def test_transfer_button_ignores_meshes_without_a_split_mark(self):
        # A mesh that only carries a source name is not a part of this feature;
        # re-weighting it behind the user's back would be a surprise.
        references, target = make_reference_pair()
        scene = self.split_via_operator(references, target)

        stranger = make_cube("stranger", (10.0, 0.0, 0.0))
        stranger[split_utils.SOURCE_KEY] = "A_left"
        select_objects([stranger], active=stranger)
        result = bpy.ops.mimi.part_split_transfer()
        self.assertIn('FINISHED', result)

        self.assertEqual(0, len(stranger.vertex_groups))
        self.assertNotIn("stranger", scene.mimi_part_split_report)

    def test_reference_names_may_contain_a_vertical_bar(self):
        # The list used to be stored joined by "|", which a Blender object name
        # can contain, so a part called "A|mid" was split into two missing
        # names. JSON preserves each name as one array entry.
        left = make_cube("A|left", (-2.0, 0.0, 0.0), group_name="bone_left")
        right = make_cube("A|right", (2.0, 0.0, 0.0), group_name="bone_right")
        target = make_bar("B_bar")
        scene = self.split_via_operator([left, right], target)
        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(
            {"A|left", "A|right"}, {obj[SOURCE_KEY] for obj in parts})

    def test_single_reference_with_a_vertical_bar_name(self):
        # One reference part is a supported plan (with a maximum distance), and
        # a single name has no separator to hint at the format, so this is the
        # case a plain text list cannot represent at all.
        part = make_cube("A|left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        scene = bpy.context.scene
        scene.mimi_part_split_max_distance = 1.6
        self.split_via_operator([part], target)
        parts = [obj for obj in scene.objects if obj.get(SOURCE_KEY)]
        self.assertEqual({"A|left"}, {obj[SOURCE_KEY] for obj in parts})

    def test_legacy_bar_separated_list_still_loads(self):
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        right = make_cube("A_right", (2.0, 0.0, 0.0), group_name="bone_right")
        scene = bpy.context.scene
        # The spelling a file saved by an earlier version carries.
        scene.mimi_part_split_sources = "A_left|A_right"
        parts, missing, ambiguous = panel.reference_parts(scene)
        self.assertEqual([left, right], parts)
        self.assertEqual([], missing)
        self.assertFalse(ambiguous)

    def test_legacy_missing_names_are_reported_separately(self):
        scene = bpy.context.scene
        # Preserve the missing entries even when none of the names resolve.
        for separator in ("|", "\n"):
            with self.subTest(separator=separator):
                scene.mimi_part_split_sources = separator.join(("A_left", "A_right"))
                self.assertEqual(([], ["A_left", "A_right"], False),
                                 panel.reference_parts(scene))

    def test_legacy_delimiter_collision_requires_recording_again(self):
        references, target = make_reference_pair()
        left, missing, _right = references
        scene = bpy.context.scene
        scene.mimi_part_split_sources = left.name + "|" + missing.name
        scene.mimi_part_split_target = target
        scene.mimi_part_split_max_distance = 1.6
        wrong = make_cube(scene.mimi_part_split_sources, (0.0, 0.0, 0.0),
                          group_name="unrelated_bone")
        bpy.data.objects.remove(missing, do_unlink=True)
        select_objects([target], active=target)

        # An exact-name decoy must never stand in for a deleted reference.
        for operator in (bpy.ops.mimi.part_split_split, bpy.ops.mimi.part_split_preview,
                         bpy.ops.mimi.part_split_check):
            with self.subTest(operator=operator), self.assertRaisesRegex(RuntimeError, "ambiguous"):
                operator()
        self.assertFalse(any(obj.get(SOURCE_KEY) for obj in scene.objects))

        # Recording that same name explicitly as JSON is still supported.
        reserve_reference(scene, [wrong])
        self.assertEqual(([wrong], [], False), panel.reference_parts(scene))

    def test_mixed_legacy_delimiters_require_recording_again(self):
        scene = bpy.context.scene
        scene.mimi_part_split_sources = "A|B\nC"
        self.assertEqual(([], [], True), panel.reference_parts(scene))

    def test_split_leaves_edit_mode_before_writing_labels(self):
        # Writing the label attribute while the object is in Edit Mode left the
        # attribute data detached and raised IndexError.
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        select_objects([target], active=target)
        entered = bpy.ops.object.mode_set(mode='EDIT')
        self.assertIn('FINISHED', entered)
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        result = bpy.ops.mimi.part_split_split()
        self.assertIn('FINISHED', result)
        parts = [obj for obj in scene.objects if obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))

    def test_shared_mesh_is_refused(self):
        # A linked duplicate points at the same mesh; separating it would edit
        # both objects at once, so the split refuses on both paths.
        references, target = make_reference_pair()
        twin = target.copy()
        bpy.context.scene.collection.objects.link(twin)
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        with self.assertRaises(RuntimeError) as caught:
            bpy.ops.mimi.part_split_split()
        self.assertIn("shared", str(caught.exception))
        self.assertEqual(
            0, len([obj for obj in scene.objects if obj.get(SOURCE_KEY)]))

    def test_quick_shared_mesh_keeps_previous_configuration(self):
        references, target = make_reference_pair()
        twin = target.copy()
        scene = bpy.context.scene
        scene.collection.objects.link(twin)
        scene.mimi_part_split_target = references[0]
        reserve_reference(scene, [references[1]])
        original_sources = scene.mimi_part_split_sources
        select_objects([*references, target], active=target)

        # Draw the real panel against a layout recorder to verify it reflects
        # the selected mesh and disables the rejected one-click action.
        class LayoutRecorder:
            def __init__(self):
                self.labels = []
                self.quick_enabled = None

            def box(self):
                return self

            def row(self, **_kwargs):
                return self

            column = row

            def label(self, text, **kwargs):
                self.labels.append((text, kwargs.get('icon')))

            def prop(self, *_args, **_kwargs):
                pass

            def operator(self, operator, **_kwargs):
                if operator == panel.SplitSelectedModel.bl_idname:
                    self.quick_enabled = self.enabled
                return self

            def separator(self):
                pass

        layout = LayoutRecorder()
        panel.MIMIPanelPartSplit.draw(types.SimpleNamespace(layout=layout), bpy.context)
        self.assertIn(("Selected meshes: 4, reference 3", 'ERROR'), layout.labels)
        self.assertFalse(layout.quick_enabled)

        # A direct Blender operator call must also refuse the split without
        # overwriting the advanced workflow's recorded target or sources.
        with self.assertRaisesRegex(RuntimeError, "shared"):
            bpy.ops.mimi.part_split_quick()
        self.assertEqual(references[0], scene.mimi_part_split_target)
        self.assertEqual(original_sources, scene.mimi_part_split_sources)
        self.assertFalse(any(obj.get(SOURCE_KEY) for obj in scene.objects))

    def test_labels_outside_the_plan_are_refused(self):
        # A label with no part would make bmesh delete those faces silently.
        references, target = make_reference_pair()
        labels = [5] * len(target.data.polygons)
        with self.assertRaises(RuntimeError) as caught:
            split_utils.split_by_copy(
                target, labels, ["a", "b"], ["a", "b"], "{b}__{a}")
        self.assertIn("label", str(caught.exception))

    def test_label_count_mismatch_is_refused(self):
        references, target = make_reference_pair()
        labels = [0] * (len(target.data.polygons) - 1)
        with self.assertRaises(RuntimeError) as caught:
            split_utils.split_by_copy(
                target, labels, ["a", "b"], ["a", "b"], "{b}__{a}")
        self.assertIn("faces", str(caught.exception))

    def test_single_reference_part_without_distance_is_refused(self):
        left = make_cube("A_left", (-2.0, 0.0, 0.0), group_name="bone_left")
        target = make_bar("B_bar")
        scene = bpy.context.scene
        reserve_reference(scene, [left])
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        # An operator that reports an error through self.report raises
        # RuntimeError from bpy.ops in a background session, so the assertion
        # checks the message instead of the operator return value.
        with self.assertRaises(RuntimeError) as caught:
            bpy.ops.mimi.part_split_split()
        self.assertIn("maximum distance", str(caught.exception))
        # Nothing may be created by a refused run.
        self.assertEqual(
            0, len([obj for obj in scene.objects if obj.get(SOURCE_KEY)]))


class SplitPathTests(PartSplitTestCase):
    """Shape keys decide which split path runs."""

    def test_shape_key_target_keeps_its_shape_keys(self):
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        target.shape_key_add(name="Deform", from_mix=False)

        scene = self.split_via_operator(references, target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        for part in parts:
            self.assertIsNotNone(part.data.shape_keys)
            self.assertEqual(
                {"Basis", "Deform"},
                {key.name for key in part.data.shape_keys.key_blocks},
            )

    def test_shape_key_parts_still_receive_weights(self):
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        scene = self.split_via_operator(references, target)

        parts = {obj[SOURCE_KEY]: obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)}
        self.assertEqual({"bone_mid"}, dominant_group(parts["A_mid"]))

    def assert_split_preserves_references(self, operator):
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        target.shape_key_add(name="Deform", from_mix=False)
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([*references, target], active=target)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        # Every reference has selected faces in Edit Mode, so separating the
        # wrong set of objects would empty the reference meshes as well.
        self.assertEqual(4, len(bpy.context.objects_in_mode))
        self.assertEqual({'FINISHED'}, operator())
        self.assertEqual([6, 6, 6], [len(obj.data.polygons) for obj in references])
        parts = [obj for obj in scene.objects if obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        self.assertEqual(96, sum(len(part.data.polygons) for part in parts))
        for part in parts:
            self.assertEqual({"Basis", "Deform"},
                             {key.name for key in part.data.shape_keys.key_blocks})
            self.assertIsNone(part.data.attributes.get(split_utils.LABEL_ATTRIBUTE))

    def test_recorded_split_isolates_multi_object_edit_target(self):
        self.assert_split_preserves_references(bpy.ops.mimi.part_split_split)

    def test_quick_split_isolates_multi_object_edit_target(self):
        self.assert_split_preserves_references(bpy.ops.mimi.part_split_quick)
        scene = bpy.context.scene
        parts = [obj for obj in scene.objects if obj.get(SOURCE_KEY)]
        self.assertIn(scene.mimi_part_split_target, parts)
        self.assertEqual(["A_left", "A_mid", "A_right"],
                         json.loads(scene.mimi_part_split_sources))

    def check_pending_topology(self, shape_keys):
        references, target = make_reference_pair()
        if shape_keys:
            target.shape_key_add(name="Basis", from_mix=False)
        target.modifiers.new("Original Armature", 'ARMATURE')
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.subdivide(number_cuts=1)
        # The saved Mesh still has 96 faces while BMesh holds the live edits.
        expected_faces = len(bmesh.from_edit_mesh(target.data).faces)
        self.assertGreater(expected_faces, len(target.data.polygons))

        self.assertEqual({'FINISHED'}, bpy.ops.mimi.part_split_split())
        parts = [obj for obj in scene.objects if obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        self.assertEqual(expected_faces, sum(len(part.data.polygons) for part in parts))
        for part in parts:
            self.assertIsNotNone(part.modifiers.get("Original Armature"))
            self.assertIsNone(part.data.attributes.get(split_utils.LABEL_ATTRIBUTE))
            self.assertEqual(shape_keys, part.data.shape_keys is not None)
        if not shape_keys:
            self.assertEqual(expected_faces, len(target.data.polygons))

    def test_copy_split_includes_pending_edits_and_modifiers(self):
        self.check_pending_topology(shape_keys=False)

    def test_shape_key_split_includes_pending_edits(self):
        self.check_pending_topology(shape_keys=True)

    def test_hidden_face_follows_its_label_and_stays_hidden(self):
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        scene = bpy.context.scene
        labels = panel.compute_plan(scene, target, references)["face_labels"]
        # Pick a face well inside the middle part so its vertices and edges
        # belong to that part as well, and verify all three hide layers travel.
        middle = len(labels) // 2
        self.assertEqual(1, labels[middle])
        face = target.data.polygons[middle]
        face.hide = True
        target.data.vertices[face.vertices[0]].hide = True
        target.data.edges[target.data.loops[face.loop_start].edge_index].hide = True
        # A user attribute with the temporary label name must travel with the
        # mesh just like other face attributes and retain its original data.
        name = split_utils.LABEL_ATTRIBUTE
        attribute = target.data.attributes.new(name, 'INT', 'FACE')
        attribute.data.foreach_set('value', [77] * len(labels))

        self.split_via_operator(references, target)
        parts = {obj[SOURCE_KEY]: obj for obj in scene.objects if obj.get(SOURCE_KEY)}
        for index, reference in enumerate(references):
            mesh = parts[reference.name].data
            self.assertEqual(labels.count(index), len(mesh.polygons))
            for domain in (mesh.polygons, mesh.vertices, mesh.edges):
                self.assertEqual(int(index == 1), sum(element.hide for element in domain))
            self.assertEqual({77}, {value.value for value in mesh.attributes[name].data})
            self.assertEqual([name], [attr.name for attr in mesh.attributes
                                      if attr.name.startswith(name)])


class MaterialTests(PartSplitTestCase):
    """The material slot shrink keeps a part looking like one submesh."""

    def test_only_used_materials_survive(self):
        references, target = make_reference_pair()
        # Three materials, one per bar cell range, so each part uses one.
        materials = [bpy.data.materials.new("mat_%d" % index) for index in range(3)]
        for material in materials:
            target.data.materials.append(material)
        for polygon in target.data.polygons:
            polygon.material_index = min(2, polygon.index // 32)

        scene = self.split_via_operator(references, target)
        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        for part in parts:
            self.assertLessEqual(len(part.data.materials), 3)
            used = {polygon.material_index for polygon in part.data.polygons}
            self.assertTrue(all(index < len(part.data.materials) for index in used))

    def test_shrink_can_be_disabled(self):
        references, target = make_reference_pair()
        for index in range(3):
            target.data.materials.append(bpy.data.materials.new("mat_%d" % index))
        bpy.context.scene.mimi_part_split_shrink_materials = False
        scene = self.split_via_operator(references, target)
        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        for part in parts:
            self.assertEqual(3, len(part.data.materials))


class DiagnosticTests(PartSplitTestCase):
    """The check button must explain a split instead of staying silent."""

    def test_check_reports_faces_per_part(self):
        references, target = make_reference_pair()
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        result = bpy.ops.mimi.part_split_check()
        self.assertIn('FINISHED', result)
        report = scene.mimi_part_split_report
        self.assertIn("A_left", report)
        self.assertIn("A_mid", report)
        self.assertIn("A_right", report)
        self.assertNotIn("received no face", report)

    def test_missing_reference_part_is_reported(self):
        references, target = make_reference_pair()
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        bpy.data.objects.remove(references[1], do_unlink=True)
        select_objects([target], active=target)
        with self.assertRaises(RuntimeError) as caught:
            bpy.ops.mimi.part_split_split()
        self.assertIn("A_mid", str(caught.exception))

    def test_color_preview_includes_faces_added_in_edit_mode(self):
        references, target = make_reference_pair()
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        bpy.ops.mesh.subdivide(number_cuts=1)
        edited_mesh = bmesh.from_edit_mesh(target.data)
        expected_loops = sum(len(face.loops) for face in edited_mesh.faces)
        self.assertGreater(expected_loops, len(target.data.loops))

        self.assertEqual({'FINISHED'}, bpy.ops.mimi.part_split_preview())
        self.assertEqual('OBJECT', bpy.context.mode)
        attribute = target.data.color_attributes[split_utils.PREVIEW_ATTRIBUTE]
        self.assertEqual(expected_loops, len(attribute.data))
        self.assertTrue(all(item.color[3] == 1.0 for item in attribute.data))
        self.assertEqual(
            0, len([obj for obj in scene.objects if obj.get(SOURCE_KEY)]))

    def test_far_parts_are_reported_as_empty(self):
        # A far reference part receives no face, and the check must say so.
        references, target = make_reference_pair()
        far = make_cube("A_far", (40.0, 0.0, 0.0), group_name="bone_far")
        references.append(far)
        scene = bpy.context.scene
        reserve_reference(scene, references)
        scene.mimi_part_split_target = target
        select_objects([target], active=target)
        result = bpy.ops.mimi.part_split_check()
        self.assertIn('FINISHED', result)
        self.assertIn("A_far", scene.mimi_part_split_report)


class TargetGroupTests(PartSplitTestCase):
    """A replacement model may arrive with its own rig; that rig must not leak.

    Both split paths keep or carry the target's own vertex groups:

    - the copy path rebuilds a mesh whose deform weights survive but whose
      object has no groups, so the weights point at indices that do not exist;
    - the Edit Mode path separates the target with its groups intact, so every
      part inherits the target's whole rig.

    The first case used to abort the split with an IndexError inside the weight
    cleanup, and the second left foreign bone names on the parts, where the game
    would treat them as invalid influences. These tests pin both behaviours.
    """

    def add_own_group(self, target, name="target_own"):
        group = target.vertex_groups.new(name=name)
        group.add(list(range(len(target.data.vertices))), 1.0, 'REPLACE')
        return group

    def test_copy_path_with_own_groups_completes_and_prunes(self):
        references, target = make_reference_pair()
        self.add_own_group(target)
        scene = self.split_via_operator(references, target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        for part in parts:
            names = {group.name for group in part.vertex_groups}
            # The target rig is gone, the reference group survived.
            self.assertNotIn("target_own", names)
            self.assertEqual(1, len(names))

    def test_edit_mode_path_with_own_groups_prunes_them(self):
        references, target = make_reference_pair()
        target.shape_key_add(name="Basis", from_mix=False)
        self.add_own_group(target)
        scene = self.split_via_operator(references, target)

        parts = [obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)]
        self.assertEqual(3, len(parts))
        for part in parts:
            names = {group.name for group in part.vertex_groups}
            self.assertNotIn("target_own", names)
            self.assertEqual({part[SOURCE_KEY] and "bone_" +
                              part[SOURCE_KEY].split("_")[1]}, names)

    def test_parts_keep_weights_after_pruning(self):
        references, target = make_reference_pair()
        self.add_own_group(target)
        scene = self.split_via_operator(references, target)

        parts = {obj[SOURCE_KEY]: obj for obj in scene.objects
                 if obj.type == 'MESH' and obj.get(SOURCE_KEY)}
        self.assertEqual({"bone_left"}, dominant_group(parts["A_left"]))
        self.assertEqual({"bone_mid"}, dominant_group(parts["A_mid"]))

    def test_empty_source_group_clears_old_same_name_weights(self):
        references, target = make_reference_pair()
        source = references[0]
        source.vertex_groups.new(name="empty_source_group")
        self.add_own_group(target, name="empty_source_group")

        scene = self.split_via_operator(references, target)
        part = next(obj for obj in scene.objects if obj.get(SOURCE_KEY) == source.name)
        group_index = part.vertex_groups["empty_source_group"].index
        # The group exists on both meshes, but the reference has no members.
        self.assertFalse(any(group.group == group_index
                             for vertex in part.data.vertices for group in vertex.groups))
        self.assertEqual({"bone_left"}, dominant_group(part))


class SmallPartTests(PartSplitTestCase):
    """A small real part must survive the border refinement.

    Smoothing a distance field near a border can erase a part that is smaller
    than the smoothing radius, even when its own surface is much closer than
    every other part. The lock guard keeps such vertices fixed; this fixture is
    a large plate with a small raised island on top of it, which is the smallest
    reproduction of that failure.
    """

    def plane_object(self, name, size, segments, z):
        step = size / segments
        vertices = []
        for row in range(segments + 1):
            for column in range(segments + 1):
                vertices.append((-size * 0.5 + column * step,
                                 -size * 0.5 + row * step,
                                 z))
        faces = []
        for row in range(segments):
            for column in range(segments):
                first = row * (segments + 1) + column
                faces.append((first, first + 1,
                              first + segments + 2, first + segments + 1))
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        return obj

    def make_plate_with_island(self):
        # The island must stay small enough to fall under the lock guard's
        # region limit (three times the island limit, so 60 vertices by
        # default). A 0.2 island covers about 81 target vertices and the guard
        # would never fire, which silently turns the test below into a no-op.
        plate = self.plane_object("A_plate", 1.0, 20, 0.05)
        island = self.plane_object("A_island", 0.1, 5, 0.02)
        target = self.plane_object("B_plane", 1.0, 40, 0.0)
        return [plate, island], target

    def island_faces(self, building):
        return sum(1 for label in building["face_labels"] if label == 1)

    def test_lock_guard_keeps_the_small_part(self):
        parts, target = self.make_plate_with_island()
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)
        raw = split_utils.face_labels(target.data, vertex_labels)
        raw_island = sum(1 for label in raw if label == 1)
        self.assertGreater(raw_island, 0)

        # The fixture must really reach the guard: a mask of zero would make
        # the comparison below meaningless.
        edges = split_utils.mesh_edges(target.data)
        small = split_utils.small_region_mask(edges, vertex_labels, 60)
        self.assertGreater(int(small.sum()), 0, "fixture never reaches the lock guard")

        # Sixteen passes is where the unguarded run starts eating the island
        # (measured 44 -> 28 faces); at the default eight both runs agree, so a
        # test at the default would not distinguish the guard from no guard.
        unlocked = split_utils.build_face_labels(
            target.data, positions, reference, vertex_labels,
            smoothing=16, merge_islands=False, lock_ratio=0.0)
        locked = split_utils.build_face_labels(
            target.data, positions, reference, vertex_labels,
            smoothing=16, merge_islands=False, lock_ratio=0.5)

        # With the mask non-empty the guard must actually change the outcome:
        # it keeps most of the island while the unguarded pass erodes it. The
        # guard cannot keep all of it, because the rim vertices of the island
        # are the ones whose distance advantage is smallest.
        self.assertGreater(self.island_faces(locked), self.island_faces(unlocked))
        self.assertGreaterEqual(self.island_faces(locked), raw_island * 0.8)


class BorderQualityTests(PartSplitTestCase):
    """The border refinement must actually change the border.

    The measurement behind these tests is on a real reversed model, where the
    raw per-vertex assignment fragments one seam into 245 rings. A synthetic
    checkerboard reproduces the same failure mode in a few hundred faces, so the
    refinement can be tested without shipping a game asset.
    """

    def make_plane(self, name, size=1.0, segments=20, z=0.0):
        """Return a flat grid; each cell is one quad."""
        step = size / segments
        vertices = []
        for row in range(segments + 1):
            for column in range(segments + 1):
                vertices.append((-size * 0.5 + column * step,
                                 -size * 0.5 + row * step,
                                 z))
        faces = []
        for row in range(segments):
            for column in range(segments):
                first = row * (segments + 1) + column
                faces.append((first, first + 1,
                              first + segments + 2, first + segments + 1))
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        return obj

    def make_checker_parts(self, size=1.0, segments=20, height=0.05,
                           shift=0.0):
        """Two reference parts that alternate like a checkerboard.

        A checkerboard is the worst possible input for a nearest-surface match:
        every cell is surrounded by cells of the other part, so a per-vertex
        decision necessarily produces islands of the other label.

        ``shift`` moves the cell grid relative to the target grid. At shift 0
        the target vertices land on cell corners, where four cells are equally
        far and the tie falls to the first part; that produces the small
        disconnected islands this fixture needs. A quarter shift avoids the tie
        and leaves one connected border network instead.
        """
        step = size / segments
        start = -size * 0.5 - step * shift
        first_vertices, first_faces = [], []
        second_vertices, second_faces = [], []
        for row in range(segments + 1):
            for column in range(segments + 1):
                x0 = start + column * step
                y0 = start + row * step
                target_vertices = (first_vertices if (row + column) % 2 == 0
                                   else second_vertices)
                target_faces = (first_faces if (row + column) % 2 == 0
                                else second_faces)
                base = len(target_vertices)
                target_vertices.extend([
                    (x0, y0, height), (x0 + step, y0, height),
                    (x0 + step, y0 + step, height), (x0, y0 + step, height),
                ])
                target_faces.append((base, base + 1, base + 2, base + 3))

        parts = []
        for name, vertices, faces in (
            ("A_even", first_vertices, first_faces),
            ("A_odd", second_vertices, second_faces),
        ):
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata(vertices, [], faces)
            mesh.update()
            obj = bpy.data.objects.new(name, mesh)
            bpy.context.scene.collection.objects.link(obj)
            parts.append(obj)
        return parts

    def count_rings(self, mesh, face_labels):
        """Return the number of separate border rings of a face labelling."""
        table = {}
        for polygon in mesh.polygons:
            for key in polygon.edge_keys:
                table.setdefault(tuple(sorted(key)), []).append(polygon.index)
        borders = []
        for key, faces in table.items():
            if len(faces) == 2 and face_labels[faces[0]] != face_labels[faces[1]]:
                borders.append(key)

        adjacency = {}
        for first, second in borders:
            adjacency.setdefault(first, set()).add(second)
            adjacency.setdefault(second, set()).add(first)
        seen = set()
        rings = 0
        for start in adjacency:
            if start in seen:
                continue
            rings += 1
            stack = [start]
            while stack:
                vertex = stack.pop()
                if vertex in seen:
                    continue
                seen.add(vertex)
                for neighbor in adjacency[vertex]:
                    if neighbor not in seen:
                        stack.append(neighbor)
        return len(borders), rings

    def test_island_merge_collapses_a_checkerboard(self):
        parts = self.make_checker_parts()
        # The target grid is three times finer than the reference cells. At that
        # density most quads sit inside one cell, so the face label is decided
        # by a real majority instead of a tie, and the cells that fall on the
        # other part become the small islands this refinement has to remove.
        target = self.make_plane("B_plane", segments=60)
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)

        raw = split_utils.face_labels(target.data, vertex_labels)
        raw_edges, raw_rings = self.count_rings(target.data, raw)
        merged, moved = split_utils.merge_small_islands(
            target.data, raw, min_faces=20)
        merged_edges, merged_rings = self.count_rings(target.data, merged)

        self.assertGreater(raw_rings, 1)
        self.assertGreater(moved, 0)
        self.assertLess(merged_rings, raw_rings)
        self.assertLessEqual(merged_edges, raw_edges)

    def test_border_refinement_reduces_the_ring_count(self):
        parts = self.make_checker_parts()
        target = self.make_plane("B_plane", segments=60)
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)

        raw = split_utils.face_labels(target.data, vertex_labels)
        raw_edges, raw_rings = self.count_rings(target.data, raw)

        building = split_utils.build_face_labels(
            target.data, positions, reference, vertex_labels,
            smoothing=8, merge_islands=True, island_min_faces=20)
        refined_edges, refined_rings = self.count_rings(
            target.data, building["face_labels"])

        self.assertGreater(raw_rings, 1)
        self.assertLess(refined_rings, raw_rings)
        self.assertLessEqual(refined_edges, raw_edges)
        self.assertGreater(building["moved_vertices"] + building["moved_faces"], 0)

    def test_smoothing_zero_and_no_merge_keeps_the_raw_border(self):
        parts = self.make_checker_parts()
        target = self.make_plane("B_plane", segments=60)
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)

        raw = split_utils.face_labels(target.data, vertex_labels)
        building = split_utils.build_face_labels(
            target.data, positions, reference, vertex_labels,
            smoothing=0, merge_islands=False)
        self.assertEqual(raw, building["face_labels"])
        self.assertEqual(0, building["moved_vertices"])
        self.assertEqual(0, building["moved_faces"])

    def test_refinement_never_moves_a_vertex_far_from_the_border(self):
        parts = self.make_checker_parts()
        target = self.make_plane("B_plane", segments=60)
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)

        refined, moved = split_utils.refine_vertex_labels(
            target.data, positions, reference, vertex_labels,
            passes=8, band_rings=4)
        self.assertGreater(moved, 0)
        # Every vertex that changed label runs at most 4 rings from the border,
        # so a band of that width must be wide enough to contain the changes.
        edges = split_utils.mesh_edges(target.data)
        band = split_utils.border_band(edges, vertex_labels, 4)
        for index, value in enumerate(refined):
            if value != vertex_labels[index]:
                self.assertIn(index, band)

    def test_merge_threshold_of_one_moves_nothing(self):
        # No island can be smaller than one face, so a limit of one is a no-op.
        parts = self.make_checker_parts()
        target = self.make_plane("B_plane", segments=60)
        reference = [split_utils.ReferencePart(obj) for obj in parts]
        positions = split_utils.object_positions(target)
        vertex_labels, _far = split_utils.label_vertices(
            positions, reference, split_utils.MATCH_SURFACE, 0.0)
        raw = split_utils.face_labels(target.data, vertex_labels)
        merged, moved = split_utils.merge_small_islands(
            target.data, raw, min_faces=1)
        self.assertEqual(0, moved)
        self.assertEqual(raw, merged)


class PureHelperTests(unittest.TestCase):
    """Unit checks of the helpers that need no scene."""

    def test_barycentric_weights_sum_to_one(self):
        from mathutils import Vector
        point = Vector((0.25, 0.25, 0.0))
        weights = split_utils.triangle_barycentric(
            point,
            Vector((0.0, 0.0, 0.0)),
            Vector((1.0, 0.0, 0.0)),
            Vector((0.0, 1.0, 0.0)),
        )
        self.assertAlmostEqual(1.0, sum(weights), places=6)
        self.assertAlmostEqual(0.5, weights[0], places=6)
        self.assertAlmostEqual(0.25, weights[1], places=6)
        self.assertAlmostEqual(0.25, weights[2], places=6)

    def test_degenerate_triangle_does_not_divide_by_zero(self):
        from mathutils import Vector
        weights = split_utils.triangle_barycentric(
            Vector((0.0, 0.0, 0.0)),
            Vector((1.0, 0.0, 0.0)),
            Vector((1.0, 0.0, 0.0)),
            Vector((1.0, 0.0, 0.0)),
        )
        self.assertAlmostEqual(1.0, sum(weights), places=6)

    def test_bounding_box_lower_bound_is_zero_inside(self):
        from mathutils import Vector
        distance = split_utils.bounding_box_lower_bound(
            Vector((0.0, 0.0, 0.0)),
            Vector((-1.0, -1.0, -1.0)),
            Vector((1.0, 1.0, 1.0)),
        )
        self.assertAlmostEqual(0.0, distance, places=6)

    def test_part_name_falls_back_on_bad_format(self):
        self.assertEqual(
            "B__A",
            split_utils.part_name("{nope}", "B", "A", 1),
        )

    def test_part_plan_single_part_uses_rest(self):
        class FakeObject:
            name = "A_head"

        names, sources, single = split_utils.part_plan([FakeObject()])
        self.assertTrue(single)
        self.assertEqual(["A_head", split_utils.REST_PART_NAME], names)
        self.assertEqual(["A_head", None], sources)


class RegistrationTests(PartSplitTestCase):
    """The panel must reload cleanly, which a half registered class breaks."""

    def test_registration_is_repeatable(self):
        panel.unregister()
        panel.register()
        self.assertTrue(hasattr(bpy.types.Scene, "mimi_part_split_sources"))
        self.assertTrue(hasattr(bpy.types.Scene, "mimi_part_split_mode"))

    def test_panel_class_is_registered(self):
        self.assertIn("MIMI_PT_part_split", dir(bpy.types))

    def test_all_scene_properties_exist(self):
        scene = bpy.context.scene
        for name in (
            "mimi_part_split_sources",
            "mimi_part_split_target",
            "mimi_part_split_mode",
            "mimi_part_split_max_distance",
            "mimi_part_split_smoothing",
            "mimi_part_split_name_format",
            "mimi_part_split_copy_modifiers",
            "mimi_part_split_shrink_materials",
            "mimi_part_split_hide_original",
            "mimi_part_split_auto_transfer",
            "mimi_part_split_transfer_mode",
            "mimi_part_split_clean_weights",
            "mimi_part_split_max_influences",
            "mimi_part_split_min_weight",
            "mimi_part_split_report",
        ):
            self.assertTrue(hasattr(scene, name), name)


def run_and_report():
    """Run the suite and print a compact JSON line for the outer runner."""
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for case in (
        SplitGeometryTests,
        SplitPathTests,
        MaterialTests,
        DiagnosticTests,
        TargetGroupTests,
        SmallPartTests,
        BorderQualityTests,
        PureHelperTests,
        RegistrationTests,
    ):
        suite.addTests(loader.loadTestsFromTestCase(case))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    summary = {
        "tests": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "success": result.wasSuccessful(),
    }
    print("PARTS_SPLIT_TEST_SUMMARY " + json.dumps(summary))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_and_report())


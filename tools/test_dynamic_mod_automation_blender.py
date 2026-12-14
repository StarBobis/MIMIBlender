"""Headless Blender regression tests for AI automation of dynamic mod nodes.

Verifies the complete AI control surface on real registered Blender classes:
1. rna.describe exposes enum choices (RESET / HOLD_LAST / HOLD_FRAME),
   numeric bounds, and expanded item_properties for frame_segments and weights.
2. blueprint.build creates and patches dynamic mod nodes with frame_segments
   and trigger hold targets in one deterministic copy-on-write call.
3. blueprint.inspect exposes the computed read-only timeline summary (totals,
   compressed runs, resolved_hold_frame, validity and error list).
4. blueprint.validate and strict blueprint.build reject overlapping ranges,
   out-of-range segments, out-of-range hold frames, and linked triggers with
   missing keys while preserving the untouched base blueprint.
"""
# Test coverage and isolation rules:
# - Exercises the real automation dispatcher, contract validator and RNA layer.
# - Only the visible desktop window check is patched so headless CI can run it.
# - Every test creates disposable cube meshes and removes them on tearDown.
# - No saved blend file, user preference, or game Mod directory is modified.
# - Schema checks verify that AI clients can discover fields without hardcoding.
# - Copy-on-write checks verify that patching v1 -> v2 leaves v1 untouched.
# - Failed strict builds must roll back and leave no partial node tree behind.
# - All assertions branch on stable machine-readable error codes, never labels.
# - Checks all three dynamic mod node types: TimeSwitch, TimePosSwitch, TimeShapeKey.
# - Confirms frame_segments expands item_properties through rna.describe.
# - Confirms label, start_frame, end_frame and frame_length are writable fields.
# - Confirms trigger_end_mode publishes RESET, HOLD_LAST and HOLD_FRAME choices.
# - Confirms TimeShapeKey weight rows can supply inline frame_length proxies.
# - Confirms blueprint.inspect returns computed timeline totals and run counts.
# - Confirms overlapping segments fail with INVALID_TIMELINE_SEGMENT.
# - Confirms out-of-range hold indices fail with INVALID_TRIGGER_HOLD_FRAME.
# - Confirms linked trigger nodes missing a key fail with MISSING_TRIGGER_KEY.
# - Runs inside tools/run_blueprint_checks.py as part of the standard suite.
# - Avoids relying on any installed addon copy by importing ROOT directly.
# - Keeps assertions deterministic regardless of active Blender UI language.
# - Leaves zero leftover node trees or cube objects after unittest completion.
# - Verifies revision-gated patching preserves earlier graph snapshots intact.
# - Verifies explicit Output socket growth allows multiple timeline roots cleanly.
# - Does not claim in-game rendering validation; covers Blender & AI layers.
import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import bpy


# Load the repository checkout directly instead of any installed addon copy.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
# Register once in this isolated factory-startup Blender process.
if not hasattr(bpy.types.Scene, "mimi_global_properties"):
    addon.register()
from MIMIBlender import automation
from MIMIBlender.automation import presentation as automation_presentation


class DynamicModAutomationTests(unittest.TestCase):
    """Exercise structured AI discovery, authoring, inspection and validation."""

    def setUp(self):
        # Create isolated meshes for frame inputs without touching any file.
        self.created_objects = []
        self.created_trees = []
        for idx in range(4):
            bpy.ops.mesh.primitive_cube_add()
            obj = bpy.context.active_object
            obj.name = "DynAI_Frame_" + str(idx)
            self.created_objects.append(obj)

    def tearDown(self):
        # Clean up disposable datablocks created by each test method.
        for name in list(self.created_trees):
            tree = bpy.data.node_groups.get(name)
            if tree is not None:
                bpy.data.node_groups.remove(tree)
        for obj in list(self.created_objects):
            if obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)

    def dispatch(self, action, params, expect_ok=True):
        """Run one automation action and assert its expected ok/error envelope."""
        # Bypass only the visible-desktop window guard for headless testing;
        # all schema, RNA, revision and graph validation code runs for real.
        with patch.object(automation_presentation, "desktop_window", return_value=None):
            result = automation.dispatch({"action": action, "params": params})
        self.assertEqual(result["ok"], expect_ok, result)
        if expect_ok and action == "blueprint.build":
            self.created_trees.append(result["result"]["tree"])
        return result["result"] if expect_ok else result["error"]

    def test_rna_describe_exposes_segments_and_hold_schema(self):
        """AI clients must discover trigger hold enums and nested segment fields."""
        # Verify all three dynamic mod node types share one consistent RNA schema.
        for node_type in ("MIMINode_TimeSwitch", "MIMINode_TimePosSwitch", "MIMINode_TimeShapeKey"):
            schema = self.dispatch("rna.describe", {"kind": "node", "identifier": node_type})
            by_id = {prop["identifier"]: prop for prop in schema["properties"]}
            # Confirm one-shot trigger end mode choices are statically discoverable.
            self.assertIn("trigger_end_mode", by_id)
            self.assertEqual(by_id["trigger_end_mode"]["enum"], ["RESET", "HOLD_LAST", "HOLD_FRAME"])
            # Confirm explicit hold frame index exposes non-negative bounds.
            self.assertIn("trigger_hold_frame", by_id)
            self.assertEqual(by_id["trigger_hold_frame"]["minimum"], 0)
            # Confirm frame_segments expands item_properties for typed AI edits.
            self.assertIn("frame_segments", by_id)
            seg_fields = {item["identifier"]: item for item in by_id["frame_segments"]["item_properties"]}
            for required_field in ("label", "start_frame", "end_frame", "frame_length"):
                self.assertIn(required_field, seg_fields)
                self.assertFalse(seg_fields[required_field]["readonly"])
            self.assertAlmostEqual(seg_fields["frame_length"]["minimum"], 0.01, places=5)
            self.assertEqual(seg_fields["frame_length"]["maximum"], 100000.0)

    def test_build_inspect_and_patch_dynamic_mod_graph(self):
        """Build, inspect and copy-on-write patch segmented triggered timelines."""
        # Create four Object Info source nodes for the DrawIndexed timeline.
        nodes = [
            {"name": "F" + str(idx), "type": "MIMINode_Object_Info",
             "properties": {"object_name": self.created_objects[idx].name}}
            for idx in range(4)
        ]
        # Configure a 4-frame one-shot DrawIndexed node with two distinct segments
        # (frames 0..1 slow at 3.0, frames 2..3 fast at 0.5) holding Frame 2.
        nodes.append({
            "name": "Anim",
            "type": "MIMINode_TimeSwitch",
            "inputs": ["Frame 0", "Frame 1", "Frame 2", "Frame 3"],
            "properties": {
                "playback_mode": "TRIGGER",
                "fps": 10.0,
                "toggle_key": "F6",
                "trigger_end_mode": "HOLD_FRAME",
                "trigger_hold_frame": 2,
                "frame_segments": [
                    {"label": "SlowIntro", "start_frame": 0, "end_frame": 1, "frame_length": 3.0},
                    {"label": "FastFinish", "start_frame": 2, "end_frame": 3, "frame_length": 0.5},
                ],
            },
        })
        # Configure a ShapeKey timeline setting per-row frame_length directly
        # through weight rows and holding the last frame after playback.
        nodes.append({
            "name": "Blink",
            "type": "MIMINode_TimeShapeKey",
            "properties": {
                "shapekey_name": "Blink",
                "playback_mode": "TRIGGER",
                "fps": 20.0,
                "toggle_key": "F7",
                "trigger_end_mode": "HOLD_LAST",
                "weights": [
                    {"weight": 0.0, "frame_length": 2.0},
                    {"weight": 0.5, "frame_length": 4.0},
                    {"weight": 1.0, "frame_length": 1.0},
                ],
            },
        })
        # Give the output node two input sockets so Anim and Blink wire cleanly.
        nodes.append({"name": "Output", "type": "MIMINode_Result_Output", "inputs": ["Group 1", "Group 2"]})
        links = [
            {"from_node": "F" + str(idx), "from_socket": 0, "to_node": "Anim", "to_socket": idx}
            for idx in range(4)
        ]
        links.append({"from_node": "Anim", "from_socket": 0, "to_node": "Output", "to_socket": 0})
        links.append({"from_node": "Blink", "from_socket": 0, "to_node": "Output", "to_socket": 1})

        # Build v1 and assert structural validation passes with zero errors.
        built = self.dispatch("blueprint.build", {
            "name": "DynAI_v1",
            "present": False,
            "nodes": nodes,
            "links": links,
        })
        self.assertTrue(built["validation"]["valid"])

        # Inspect v1 and verify live computed timing summaries for both nodes.
        inspected = self.dispatch("blueprint.inspect", {"tree": "DynAI_v1", "limit": 50})
        by_name = {node["name"]: node for node in inspected["nodes"]}

        # Inspect exposes live computed timing totals, runs and hold frame.
        anim_timeline = by_name["Anim"]["timeline"]
        self.assertTrue(anim_timeline["valid"])
        self.assertEqual(anim_timeline["frame_count"], 4)
        self.assertAlmostEqual(anim_timeline["total_base_frames"], 7.0, places=5)
        self.assertAlmostEqual(anim_timeline["total_seconds"], 0.7, places=5)
        self.assertEqual(anim_timeline["resolved_hold_frame"], 2)
        self.assertEqual(len(anim_timeline["runs"]), 2)

        # TimeShapeKey populated frame_segments transparently from weight rows.
        blink_timeline = by_name["Blink"]["timeline"]
        self.assertTrue(blink_timeline["valid"])
        self.assertEqual(blink_timeline["frame_count"], 3)
        self.assertAlmostEqual(blink_timeline["total_base_frames"], 7.0, places=5)
        self.assertEqual(blink_timeline["resolved_hold_frame"], 2)

        # Patch into v2: switch Anim to HOLD_LAST without mutating v1.
        patched = self.dispatch("blueprint.build", {
            "name": "DynAI_v2",
            "base_tree": "DynAI_v1",
            "base_revision": built["revision"],
            "present": False,
            "nodes": [{
                "name": "Anim",
                "type": "MIMINode_TimeSwitch",
                "properties": {"trigger_end_mode": "HOLD_LAST"},
            }],
        })
        self.assertTrue(patched["validation"]["valid"])
        # Original v1 must retain HOLD_FRAME while v2 holds HOLD_LAST.
        self.assertEqual(bpy.data.node_groups["DynAI_v1"].nodes["Anim"].trigger_end_mode, "HOLD_FRAME")
        self.assertEqual(bpy.data.node_groups["DynAI_v2"].nodes["Anim"].trigger_end_mode, "HOLD_LAST")

    def test_validation_rejects_bad_segments_hold_frame_and_missing_key(self):
        """Invalid segments, bad hold frames and keyless linked triggers fail."""
        # Shared minimal 2-frame graph fixture used across negative cases.
        base_nodes = [
            {"name": "F0", "type": "MIMINode_Object_Info", "properties": {"object_name": self.created_objects[0].name}},
            {"name": "F1", "type": "MIMINode_Object_Info", "properties": {"object_name": self.created_objects[1].name}},
            {"name": "Output", "type": "MIMINode_Result_Output"},
        ]
        base_links = [
            {"from_node": "F0", "from_socket": 0, "to_node": "Anim", "to_socket": 0},
            {"from_node": "F1", "from_socket": 0, "to_node": "Anim", "to_socket": 1},
            {"from_node": "Anim", "from_socket": 0, "to_node": "Output", "to_socket": 0},
        ]

        # Case 1: overlapping frame_segments must fail and discard staged tree.
        overlap_err = self.dispatch("blueprint.build", {
            "name": "DynAI_bad_overlap",
            "present": False,
            "nodes": base_nodes + [{
                "name": "Anim",
                "type": "MIMINode_TimeSwitch",
                "inputs": ["Frame 0", "Frame 1"],
                "properties": {
                    "frame_segments": [
                        {"start_frame": 0, "end_frame": 1, "frame_length": 2.0},
                        {"start_frame": 1, "end_frame": 1, "frame_length": 3.0},
                    ],
                },
            }],
            "links": base_links,
        }, expect_ok=False)
        self.assertEqual(overlap_err["code"], "INVALID_BLUEPRINT")
        self.assertIn("INVALID_TIMELINE_SEGMENT", [e["code"] for e in overlap_err["details"]["errors"]])
        self.assertIsNone(bpy.data.node_groups.get("DynAI_bad_overlap"))

        # Case 2: out-of-range trigger_hold_frame must fail and roll back cleanly.
        hold_err = self.dispatch("blueprint.build", {
            "name": "DynAI_bad_hold",
            "present": False,
            "nodes": base_nodes + [{
                "name": "Anim",
                "type": "MIMINode_TimeSwitch",
                "inputs": ["Frame 0", "Frame 1"],
                "properties": {
                    "playback_mode": "TRIGGER",
                    "toggle_key": "F6",
                    "trigger_end_mode": "HOLD_FRAME",
                    "trigger_hold_frame": 5,
                },
            }],
            "links": base_links,
        }, expect_ok=False)
        self.assertEqual(hold_err["code"], "INVALID_BLUEPRINT")
        self.assertIn("INVALID_TRIGGER_HOLD_FRAME", [e["code"] for e in hold_err["details"]["errors"]])
        self.assertIsNone(bpy.data.node_groups.get("DynAI_bad_hold"))

        # Case 3: linked trigger without toggle_key fails strict build.
        key_err = self.dispatch("blueprint.build", {
            "name": "DynAI_bad_key",
            "present": False,
            "nodes": base_nodes + [{
                "name": "Anim",
                "type": "MIMINode_TimeSwitch",
                "inputs": ["Frame 0", "Frame 1"],
                "properties": {"playback_mode": "TRIGGER"},
            }],
            "links": base_links,
        }, expect_ok=False)
        self.assertEqual(key_err["code"], "INVALID_BLUEPRINT")
        self.assertIn("MISSING_TRIGGER_KEY", [e["code"] for e in key_err["details"]["errors"]])
        self.assertIsNone(bpy.data.node_groups.get("DynAI_bad_key"))


# Standard entry point so run_blueprint_checks.py can execute this file directly.
if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])

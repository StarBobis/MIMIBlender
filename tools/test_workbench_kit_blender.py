"""Blender end-to-end verification tests for MIMIBlender.workbench_kit.

Run with:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        --python tools/test_workbench_kit_blender.py
"""

# Standard library imports for AST/rule validation and temporary test paths.
import ast
import importlib
from pathlib import Path
import sys

import addon_utils
import bmesh
import bpy

# Ensure the repository parent is discoverable under module name MIMIBlender if needed.
REPO_ROOT = Path(__file__).resolve().parents[1]
KIT_DIR = REPO_ROOT / "workbench_kit"


# Count comment/docstring lines vs non-empty lines to enforce the >=30% rule.
def measure_comment_ratio(text):
    """Compute the ratio of comment and docstring lines among non-empty source lines."""
    lines = text.splitlines()
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return 0.0
    comments = 0
    in_doc = False
    delim = None
    for ln in non_empty:
        stripped = ln.strip()
        if in_doc:
            comments += 1
            if delim in stripped:
                in_doc = False
            continue
        if stripped.startswith("#"):
            comments += 1
            continue
        for token in ('"""', "'''"):
            if stripped.startswith(token):
                comments += 1
                if stripped.count(token) == 1:
                    in_doc = True
                    delim = token
                break
    return comments / len(non_empty)


# Verify AGENTS.md repository constraints on every file under workbench_kit/.
def test_repository_rules():
    """Verify lowercase names, pure ASCII source, valid AST, and >=30% comment ratio."""
    py_files = sorted(KIT_DIR.glob("*.py"))
    assert len(py_files) >= 13, f"Expected all workbench_kit modules, found {len(py_files)}"
    for path in py_files:
        assert path.name == path.name.lower(), f"Non-lowercase filename: {path.name}"
        text = path.read_text(encoding="utf-8")
        non_ascii = [(idx + 1, ch) for idx, ch in enumerate(text) if ord(ch) > 127]
        assert not non_ascii, f"Non-ASCII content found in {path.name}: {non_ascii[:5]}"
        ast.parse(text, filename=path.name)
        ratio = measure_comment_ratio(text)
        assert ratio >= 0.30, f"Comment ratio below 30% in {path.name}: {ratio:.1%}"
    guide = KIT_DIR / "ai_guide.md"
    assert guide.is_file() and guide.name == guide.name.lower()
    guide_text = guide.read_text(encoding="utf-8")
    assert "Never treat built-in helpers as mandatory" in guide_text
    print(f"[OK] Repository rules verified for {len(py_files)} Python modules and ai_guide.md")


# Build a minimal UV-mapped quad-strip test mesh for bake, weight, and weld checks.
def make_test_mesh(name, offset_x=0.0, group_names=()):
    """Create a simple cube mesh object with UVs and optional vertex groups."""
    mesh = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    uv_layer = bm.loops.layers.uv.new("TEXCOORD.xy")
    for face in bm.faces:
        for loop in face.loops:
            loop[uv_layer].uv = (0.25, 0.25)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.location.x = offset_x
    bpy.context.scene.collection.objects.link(obj)
    for gname in group_names:
        vg = obj.vertex_groups.new(name=gname)
        vg.add(list(range(len(mesh.vertices))), 1.0, "REPLACE")
    return obj


# Verify package introspection, lazy exports, static pose baking, weight repair, and seam helpers.
def test_runtime_imports_and_operations():
    """Enable MIMIBlender in Blender and test workbench_kit public entry points end to end."""
    assert addon_utils.enable("MIMIBlender", default_set=False, persistent=False) is not None
    kit = importlib.import_module("MIMIBlender.workbench_kit")
    info = kit.describe_kit()
    assert info["tools"] and len(info["tools"]) == 8
    assert "never treat them as mandatory" in info["policy"].lower()
    guide = kit.read_ai_guide()
    assert "align_to_reference" in guide and "repair_numeric_weights" in guide

    # Verify every lazy top-level export resolves cleanly without import errors.
    for symbol in kit.__all__:
        assert getattr(kit, symbol) is not None, f"Missing export: {symbol}"

    # Verify humanoid name normalization helper.
    humanoid = importlib.import_module("MIMIBlender.workbench_kit.humanoid")
    assert humanoid.humanoid_bone_name("Bip001 L UpperArm") == "lupperarm"
    assert humanoid.humanoid_finger_key("mixamorig:LeftHandThumb1") == ("L", 0, 0)

    # Verify static pose baking embeds weight backup and merges multi-part meshes cleanly.
    part_a = make_test_mesh("PartA", offset_x=0.0, group_names=("0",))
    part_b = make_test_mesh("PartB", offset_x=2.0, group_names=("1",))
    baked_objs, bake_summary = kit.bake_static_pose([part_a, part_b], label="abcd1234")
    assert len(baked_objs) == 1
    baked = baked_objs[0]
    assert bake_summary["vertices"] == len(baked.data.vertices)
    assert "mmt_workbench_weight_backup" in baked.data

    # Verify numeric weight repair recovers backed-up numeric slots against a reference mesh.
    ref_obj = make_test_mesh("RefBody", offset_x=0.0, group_names=("0", "1", "2"))
    weighted, weight_summary = kit.repair_numeric_weights(baked, ref_obj, label="abcd1234")
    assert weighted is not None
    assert sorted(g.name for g in weighted.vertex_groups) == ["0", "1", "2"]
    assert weight_summary["weightSource"] == "mesh_backup"

    # Verify tangent-safe seam welding handles empty groups cleanly.
    assert kit.weld_skin_export(weighted, {}) == 0

    print("[OK] Runtime imports, describe_kit, bake_static_pose, repair_numeric_weights, and weld_skin_export passed")


# Main test runner entry point.
def main():
    """Execute all workbench_kit static and Blender runtime checks."""
    test_repository_rules()
    test_runtime_imports_and_operations()
    print("ALL WORKBENCH_KIT TESTS PASSED")


if __name__ == "__main__":
    main()

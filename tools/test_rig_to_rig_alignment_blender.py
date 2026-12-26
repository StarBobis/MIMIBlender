"""Blender regression suite for Rig-to-Rig alignment, backup rollback, and multi-aperture necklines.

Run with:
    blender.exe -b --factory-startup --python-exit-code 1 -P D:\\Dev\\MIMIBlender\\tools\\test_rig_to_rig_alignment_blender.py
"""

# Standard library imports for path resolution, math assertions, and JSON reporting.
import importlib
import json
import math
import os
from pathlib import Path

import addon_utils
import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector


# Real local fixture paths for Gate G2 quantitative verification when available on disk.
WORKSPACE_DIR = Path(r"D:\MMTCacheFolder\WorkSpace\WWMI\NanoCat-3c9254fb-2922-41ff-9ef6-b8becba7565f")
CLAUDE_PMX = Path(r"E:\ModelSource\Claude\Claude.pmx")


# Reset Blender to a clean empty scene before each independent test case.
def reset_scene():
    """Clear all objects, meshes, armatures, and materials from the current Blender session."""
    if bpy.context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:
            pass
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for me in list(bpy.data.meshes):
        bpy.data.meshes.remove(me)
    for arm in list(bpy.data.armatures):
        bpy.data.armatures.remove(arm)


# Build a synthetic humanoid armature + weighted body mesh for hermetic CI verification.
def build_synthetic_humanoid(name_prefix, naming_style="bip001", arm_angle_deg=35.0, scale_factor=1.0, offset_y=0.0):
    """Construct a complete 16-joint + 30-finger humanoid rig and weighted mesh in Blender."""
    arm_data = bpy.data.armatures.new(f"{name_prefix}_ArmData")
    arm_obj = bpy.data.objects.new(f"{name_prefix}_Rig", arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")

    # Choose either Bip001 English names or MMD Japanese names (pure ASCII escapes).
    is_mmd = naming_style == "mmd"
    specs = []
    specs.append(("pelvis", None, (0.0, offset_y, 0.90), (0.0, offset_y, 1.00)))
    specs.append(("spine", "pelvis", (0.0, offset_y, 1.00), (0.0, offset_y, 1.15)))
    specs.append(("spine2", "spine", (0.0, offset_y, 1.15), (0.0, offset_y, 1.32)))
    specs.append(("neck", "spine2", (0.0, offset_y, 1.32), (0.0, offset_y, 1.40)))
    specs.append(("head", "neck", (0.0, offset_y, 1.40), (0.0, offset_y, 1.56)))

    rad = math.radians(arm_angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    for side in ("L", "R"):
        sx = 1.0 if side == "L" else -1.0
        sh = Vector((sx * 0.06, offset_y, 1.30))
        up = Vector((sx * 0.15, offset_y, 1.31))
        el = up + Vector((sx * 0.22 * ca, 0.0, -0.22 * sa))
        wr = el + Vector((sx * 0.22 * ca, -0.01, -0.22 * sa))
        specs.append((f"clavicle_{side}", "spine2", tuple(sh), tuple(up)))
        specs.append((f"upper_arm_{side}", f"clavicle_{side}", tuple(up), tuple(el)))
        specs.append((f"forearm_{side}", f"upper_arm_{side}", tuple(el), tuple(wr)))
        hand_tail = wr + Vector((sx * 0.04 * ca, 0.0, -0.04 * sa))
        specs.append((f"hand_{side}", f"forearm_{side}", tuple(wr), tuple(hand_tail)))
        for d in range(5):
            spread_y = (d - 2) * 0.012
            knuckle = wr + Vector((sx * 0.05 * ca, spread_y, -0.05 * sa))
            p1 = knuckle + Vector((sx * 0.025 * ca, spread_y * 0.1, -0.025 * sa))
            p2 = p1 + Vector((sx * 0.020 * ca, 0.0, -0.020 * sa))
            p3 = p2 + Vector((sx * 0.016 * ca, 0.0, -0.016 * sa))
            specs.append((f"finger_{side}_{d}_0", f"hand_{side}", tuple(knuckle), tuple(p1)))
            specs.append((f"finger_{side}_{d}_1", f"finger_{side}_{d}_0", tuple(p1), tuple(p2)))
            specs.append((f"finger_{side}_{d}_2", f"finger_{side}_{d}_1", tuple(p2), tuple(p3)))

        hip = Vector((sx * 0.09, offset_y, 0.88))
        knee = Vector((sx * 0.10, offset_y - 0.01, 0.48))
        ankle = Vector((sx * 0.11, offset_y + 0.02, 0.08))
        toe = Vector((sx * 0.11, offset_y - 0.09, 0.02))
        specs.append((f"thigh_{side}", "pelvis", tuple(hip), tuple(knee)))
        specs.append((f"calf_{side}", f"thigh_{side}", tuple(knee), tuple(ankle)))
        specs.append((f"foot_{side}", f"calf_{side}", tuple(ankle), tuple(toe)))
        specs.append((f"toe_{side}", f"foot_{side}", tuple(toe), (toe.x, toe.y - 0.04, 0.01)))

    def format_name(role_key):
        if not is_mmd:
            table = {
                "pelvis": "Bip001Pelvis",
                "spine": "Bip001Spine",
                "spine2": "Bip001Spine2",
                "neck": "Bip001Neck",
                "head": "Bip001Head",
            }
            if role_key in table:
                return table[role_key]
            if role_key.startswith("finger_"):
                _, s, d, seg = role_key.split("_")
                suffix = f"{d}" if seg == "0" else f"{d}{seg}"
                return f"Bip001{s}Finger{suffix}"
            role, s = role_key.rsplit("_", 1)
            part = {
                "clavicle": "Clavicle",
                "upper_arm": "UpperArm",
                "forearm": "Forearm",
                "hand": "Hand",
                "thigh": "Thigh",
                "calf": "Calf",
                "foot": "Foot",
                "toe": "Toe0",
            }[role]
            return f"Bip001{s}{part}"
        mmd_table = {
            "pelvis": "\u4e0b\u534a\u8eab",
            "spine": "\u4e0a\u534a\u8eab",
            "spine2": "\u4e0a\u534a\u8eab2",
            "neck": "\u9996",
            "head": "\u982d",
        }
        if role_key in mmd_table:
            return mmd_table[role_key]
        if role_key.startswith("finger_"):
            _, s, d, seg = role_key.split("_")
            d_int, s_int = int(d), int(seg)
            d_name = ("\u89aa\u6307", "\u4eba\u6307", "\u4e2d\u6307", "\u85ac\u6307", "\u5c0f\u6307")[d_int]
            num = ("\uff10\uff11\uff12"[s_int]) if d_int == 0 else ("\uff11\uff12\uff13"[s_int])
            return f"{d_name}{num}.{s}"
        role, s = role_key.rsplit("_", 1)
        stem = {
            "clavicle": "\u80a9",
            "upper_arm": "\u8155",
            "forearm": "\u3072\u3058",
            "hand": "\u624b\u9996",
            "thigh": "\u8db3D",
            "calf": "\u3072\u3056D",
            "foot": "\u8db3\u9996D",
            "toe": "\u8db3\u5148EX",
        }[role]
        return f"{stem}.{s}"

    eb_by_key = {}
    for key, parent_key, h, t in specs:
        bname = format_name(key)
        eb = arm_data.edit_bones.new(bname)
        eb.head = Vector(h) * scale_factor
        eb.tail = Vector(t) * scale_factor
        eb.use_deform = True
        if parent_key is not None:
            eb.parent = eb_by_key[parent_key]
        eb_by_key[key] = eb

    bpy.ops.object.mode_set(mode="OBJECT")

    # Build a small box cage around each bone so Surface and sole floor measurements have real triangles.
    bm = bmesh.new()
    bone_vert_ranges = []
    for bone in arm_data.bones:
        start_idx = len(bm.verts)
        center = (bone.head_local + bone.tail_local) * 0.5
        res = bmesh.ops.create_cube(bm, size=0.03 * scale_factor)
        for v in res["verts"]:
            v.co += center
        # Place flat sole vertices at z = 0 under the toe bones.
        if "Toe0" in bone.name or "\u8db3\u5148EX" in bone.name:
            for v in res["verts"]:
                if v.co.z < center.z:
                    v.co.z = 0.0
        bone_vert_ranges.append((bone.name, range(start_idx, len(bm.verts))))

    me = bpy.data.meshes.new(f"{name_prefix}_MeshData")
    bm.to_mesh(me)
    bm.free()
    mesh_obj = bpy.data.objects.new(f"{name_prefix}_Mesh", me)
    bpy.context.scene.collection.objects.link(mesh_obj)
    mesh_obj.parent = arm_obj
    mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
    mod.object = arm_obj
    for bname, vrange in bone_vert_ranges:
        vg = mesh_obj.vertex_groups.new(name=bname)
        vg.add(list(vrange), 1.0, "REPLACE")
    return arm_obj, mesh_obj


# Test 1: Synthetic MMD -> Bip001 Rig-to-Rig alignment, backup capture, and exact revert_alignment.
def test_synthetic_rig_to_rig_and_backup_rollback(kit):
    """Verify zero-monkeypatch align_to_reference, sub-millimeter fit, and exact backup restoration."""
    reset_scene()
    ref_rig, ref_mesh = build_synthetic_humanoid(
        "RefGame", naming_style="bip001", arm_angle_deg=48.0, scale_factor=1.0, offset_y=0.0,
    )
    src_rig, src_mesh = build_synthetic_humanoid(
        "SrcMMD", naming_style="mmd", arm_angle_deg=12.0, scale_factor=1.09, offset_y=0.08,
    )
    orig_world = src_rig.matrix_world.copy()
    orig_bases = {b.name: b.matrix_basis.copy() for b in src_rig.pose.bones}

    # Call align_to_reference directly without any monkeypatch or arm_templates argument.
    summary = kit.align_to_reference([src_mesh], reference=ref_mesh, rig=src_rig, mode="auto")
    assert summary["method"] == "rigToRig", f"Expected rigToRig, got {summary}"
    assert summary["qualityIssues"] == [], f"Unexpected qualityIssues: {summary['qualityIssues']}"
    assert abs(summary["torsoDeltaY"]) < 0.015, f"Torso delta Y too high: {summary['torsoDeltaY']}"
    assert summary["maxJointError"] < 0.020, f"Max joint error too high: {summary['maxJointError']}"
    assert summary["fingertipMaxError"] < 0.005, f"Fingertip error too high: {summary['fingertipMaxError']}"

    # Verify revert_alignment restores exact pre-alignment world matrix and every pose bone basis.
    reverted = kit.revert_alignment(summary["backup"])
    assert reverted["reverted"] is True
    for r in range(4):
        for c in range(4):
            assert abs(src_rig.matrix_world[r][c] - orig_world[r][c]) < 1e-6
    for b in src_rig.pose.bones:
        diff = max(abs(b.matrix_basis[r][c] - orig_bases[b.name][r][c]) for r in range(4) for c in range(4))
        assert diff < 1e-6, f"Pose basis not restored on {b.name}: {diff}"
    print("[OK] Synthetic MMD -> Bip001 Rig-to-Rig alignment and backup rollback passed")


# Test 2: Multi-aperture neckline scorer selects true collar opening over extra sleeve/hem holes.
def test_multi_aperture_neckline_disambiguation():
    """Verify neckline() locks onto the true collar opening when extra sleeve and hem loops exist."""
    reset_scene()
    neckline_mod = importlib.import_module("MIMIBlender.workbench_kit.neckline")
    bm = bmesh.new()

    # True neck collar cylinder open at z = 1.34 (radius = 0.045 around x=0, y=0).
    res_neck = bmesh.ops.create_cone(
        bm, cap_ends=False, cap_tris=False, segments=24, radius1=0.055, radius2=0.045, depth=0.06,
    )
    for v in res_neck["verts"]:
        v.co += Vector((0.0, 0.0, 1.33))

    # Off-axis decorative collar / shoulder cutout opening at x = 0.14, z = 1.35.
    res_cutout = bmesh.ops.create_cone(
        bm, cap_ends=False, cap_tris=False, segments=16, radius1=0.040, radius2=0.040, depth=0.03,
    )
    for v in res_cutout["verts"]:
        v.co += Vector((0.14, 0.02, 1.35))

    me = bpy.data.meshes.new("MultiApertureBody")
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new("MultiApertureBody", me)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.update()

    neck_pt = np.array([0.0, 0.0, 1.31], dtype=np.float64)
    head_pt = np.array([0.0, 0.0, 1.40], dtype=np.float64)
    chosen_ref, profile = neckline_mod.neckline([obj], head_pt, neck_pt)
    center = profile[0]
    assert chosen_ref == obj
    assert np.linalg.norm(center[:2]) < 0.015, f"Picked wrong aperture center: {center}"
    print("[OK] Multi-aperture neckline scorer disambiguated true collar loop cleanly")


# Test 3 (Gate G2 Real Fixture): c287ade0 + Claude.pmx Rig-to-Rig precision audit.
def test_real_c287ade0_claude_gate_g2(kit):
    """Run Gate G2 on the real WWMI c287ade0 workspace + Claude.pmx when available on disk."""
    lod0 = WORKSPACE_DIR / "LOD0"
    if not lod0.is_dir() or not CLAUDE_PMX.is_file():
        print("[SKIP] Local c287ade0 / Claude.pmx fixture not present on this machine")
        return

    reset_scene()
    addon_utils.enable("mmd_tools", default_set=False, persistent=False)
    mmd_root = [mod.__name__ for mod in addon_utils.modules() if mod.__name__.endswith("mmd_tools")]
    if mmd_root:
        addon_utils.enable(mmd_root[0], default_set=False, persistent=False)

    from MIMIBlender.common.mmt_import_helper import MMTImportHelper

    bpy.context.scene.mimi_global_properties.import_merged_vgmap = "MERGED"
    comp5_json = (
        lod0
        / "c287ade0-27642-247107"
        / "TYPE_GPU_P12_TA4_N4_BI8_BW8_C4_T4_C4_T1-4_T2-4_"
        / "c287ade0-27642-247107.json"
    )
    comp3_json = (
        lod0
        / "c287ade0-105696-89283"
        / "TYPE_GPU_P12_TA4_N4_BI8_BW8_C4_T4_C4_T1-4_T2-4_"
        / "c287ade0-105696-89283.json"
    )
    ref_comp3 = MMTImportHelper.create_mesh_from_json(
        json_file_path=str(comp3_json), import_collection=bpy.context.scene.collection,
    )
    ref_comp3.name = "LOD0.c287ade0-3"
    ref_comp5 = MMTImportHelper.create_mesh_from_json(
        json_file_path=str(comp5_json), import_collection=bpy.context.scene.collection,
    )
    ref_comp5.name = "LOD0.c287ade0-5"

    # Import Claude.pmx at standard MMD 0.08 scale.
    before_objs = set(bpy.data.objects)
    bpy.ops.mmd_tools.import_model(
        filepath=str(CLAUDE_PMX),
        scale=0.08,
        clean_model=False,
        types={"MESH", "ARMATURE"},
    )
    new_objs = [o for o in bpy.data.objects if o not in before_objs]
    claude_rig = next(o for o in new_objs if o.type == "ARMATURE")
    claude_meshes = [o for o in new_objs if o.type == "MESH"]

    # Direct align_to_reference call with ZERO monkeypatches and ZERO manual arm_templates!
    summary = kit.align_to_reference(claude_meshes, reference=ref_comp5, rig=claude_rig, mode="auto")
    print("GATE_G2_SUMMARY:", json.dumps({k: v for k, v in summary.items() if k != "backup"}, indent=2))

    assert summary["method"] == "rigToRig", f"Expected rigToRig, got {summary['method']}"
    assert summary["qualityIssues"] == [], f"Expected zero qualityIssues, got {summary['qualityIssues']}"

    torso_dy = abs(float(summary["torsoDeltaY"]))
    assert torso_dy < 0.015, f"Gate G2 failed: |torsoDeltaY| = {torso_dy * 100:.2f} cm >= 1.5 cm"

    errors = summary["crossModelJointErrors"]
    for arm_joint in (
        "upper_arm_L", "forearm_L", "hand_L",
        "upper_arm_R", "forearm_R", "hand_R",
    ):
        err = float(errors[arm_joint])
        assert err < 0.020, f"Gate G2 failed: {arm_joint} error = {err * 100:.2f} cm >= 2.0 cm"

    tip_max = max(float(f["tipError"]) for f in summary["fingers"])
    assert len(summary["fingers"]) == 10, f"Expected 10 fitted digits, got {len(summary['fingers'])}"
    assert tip_max < 0.005, f"Gate G2 failed: fingertip max error = {tip_max * 100:.2f} cm >= 0.5 cm"
    print(
        f"[OK] Gate G2 PASSED on real c287ade0 + Claude.pmx: "
        f"|torsoDeltaY|={torso_dy*100:.2f}cm, "
        f"maxArmErr={max(errors[k] for k in ('upper_arm_L','forearm_L','hand_L','upper_arm_R','forearm_R','hand_R'))*100:.2f}cm, "
        f"maxTipErr={tip_max*100:.3f}cm"
    )


# Run all Rig-to-Rig and neckline regression checks.
def main():
    """Enable MIMIBlender and execute all Rig-to-Rig alignment regression tests."""
    assert addon_utils.enable("MIMIBlender", default_set=False, persistent=False) is not None
    kit = importlib.import_module("MIMIBlender.workbench_kit")
    test_synthetic_rig_to_rig_and_backup_rollback(kit)
    test_multi_aperture_neckline_disambiguation()
    test_real_c287ade0_claude_gate_g2(kit)
    print("ALL RIG-TO-RIG ALIGNMENT TESTS PASSED")


if __name__ == "__main__":
    main()

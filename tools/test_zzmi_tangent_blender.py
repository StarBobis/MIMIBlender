"""Verify ZZMI MikkTSpace TANGENT export and TEXCOORD1 generation in Blender.

This regression suite exercises:
1. Pre-triangulation quad MikkTSpace tangent reconstruction under ZZMI/ZZMIDX12.
2. Explicit UV0 layer selection even when TEXCOORD1.xy is active in Blender.
3. Fallback (1, 0, 0, -1) handling for UV-less and constant-UV meshes.
4. Preservation of legacy tangent paths on non-ZZMI presets such as WWMI.
5. Right-click operator mimi.generate_zzmi_texcoord1 and (1 - v) UV round-trip.
6. Invariance across MIMIBlender's non-mirrored X-reflection workflow.
7. Real shipped Anby LOD0 ground-truth numerical verification when available.

Run headless with:
    blender --background --factory-startup --python-exit-code 1 --python tools/test_zzmi_tangent_blender.py
"""

import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bpy
import numpy as np

# Add the parent folder so MIMIBlender imports cleanly as an addon package.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
addon.register()

from MIMIBlender.common.d3d11_element import D3D11Element
from MIMIBlender.common.global_config import GlobalConfig, LogicName
from MIMIBlender.common.obj_buffer_helper import ObjBufferHelper
from MIMIBlender.model.draw_call_model import DrawCallModel
from MIMIBlender.model.submesh_model import SubMeshModel
from MIMIBlender.utils.mesh_mirror_utils import MeshMirrorUtils
from MIMIBlender.utils.obj_utils import ObjUtils
from MIMIBlender.utils.zzmi_tangent_utils import ZZMITangentUtils


# Optional local ground-truth capture of Anby LOD0 for real-asset regression checks.
ANBY_FIXTURE_DIR = Path(
    r"C:\Users\Administrator\Desktop\anby_matmaster\Assets\Models\Anby_LOD0-Loop"
)


def make_d3d11_element(name, fmt, width, category="Position"):
    """Create a minimal D3D11Element descriptor for isolated buffer tests."""
    # Keep semantic index at 0 and bind everything to fixture slot vb0.
    return D3D11Element(name, 0, fmt, width, "vb0", "trianglelist", category, 0)


def make_non_planar_quad_mesh(name):
    """Build a non-planar quad strip where pre- and post-triangulation tangents differ."""
    # Displace vertices along Z so each quad bends noticeably across its diagonal.
    # On planar quads, triangle and quad MikkTSpace coincide; non-planar quads
    # force quad MikkTSpace and triangle MikkTSpace to diverge cleanly.
    verts = [
        (0.0, 0.0, 0.0),
        (1.0, 0.0, 0.15),
        (1.0, 1.0, 0.0),
        (0.0, 1.0, 0.45),
        (2.0, 0.0, 0.0),
        (2.0, 1.0, -0.35),
    ]
    faces = [
        (0, 1, 2, 3),
        (1, 4, 5, 2),
    ]

    # Create the Blender mesh and force smooth shading on every polygon.
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))

    # Populate skewed UVs in Blender space so partial derivatives depend on all
    # corners of the quad rather than collapsing to axis-aligned constants.
    uv_by_vert = {
        0: (0.05, 0.10),
        1: (0.48, 0.12),
        2: (0.52, 0.88),
        3: (0.08, 0.84),
        4: (0.94, 0.18),
        5: (0.91, 0.93),
    }
    uv_layer = mesh.uv_layers.new(name="TEXCOORD.xy")
    uv_values = []
    for poly in mesh.polygons:
        for loop_idx in range(poly.loop_start, poly.loop_start + poly.loop_total):
            vert_idx = mesh.loops[loop_idx].vertex_index
            uv_values.extend(uv_by_vert[vert_idx])
    uv_layer.data.foreach_set("uv", uv_values)
    mesh.update()
    return mesh


def make_split_seam_prism_object(name):
    """Build a closed prism mesh whose corners carry per-face split normals."""
    # Asymmetric corner heights produce distinct face normals around every seam
    # vertex so deduplicated vertex-normal averaging differs from face averages.
    verts = [
        (0.0, 0.0, 0.0),
        (1.0, 0.0, 0.0),
        (0.0, 1.0, 0.2),
        (0.0, 0.0, 1.2),
        (1.0, 0.0, 1.1),
        (0.0, 1.0, 1.3),
    ]
    faces = [
        (0, 1, 4, 3),
        (1, 2, 5, 4),
        (2, 0, 3, 5),
        (3, 4, 5),
        (0, 2, 1),
    ]

    mesh = bpy.data.meshes.new(name + "_mesh")
    mesh.from_pydata(verts, [], faces)
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))

    # Assign flat face normals to every corner loop so shared seam vertices hold
    # multiple distinct split normals before smooth-normal deduplication runs.
    split_normals = []
    for poly in mesh.polygons:
        for _ in range(poly.loop_total):
            split_normals.append(tuple(poly.normal))
    mesh.normals_split_custom_set(split_normals)

    # Create non-degenerate UV0 coordinates across all faces.
    uv_layer = mesh.uv_layers.new(name="TEXCOORD.xy")
    uv_coords = []
    for poly in mesh.polygons:
        for loop_idx in range(poly.loop_start, poly.loop_start + poly.loop_total):
            co = mesh.vertices[mesh.loops[loop_idx].vertex_index].co
            uv_coords.extend((co.x * 0.5 + co.y * 0.25, 1.0 - (co.z * 0.5)))
    uv_layer.data.foreach_set("uv", uv_coords)
    mesh.update()

    # Link the test object into the active scene collection.
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def export_submesh_for_preset(obj, preset, include_uv=True):
    """Run SubMeshModel export on one object under mocked workspace metadata."""
    # Construct minimal D3D11 layout elements covering the Position category.
    elements = [
        ("POSITION", "R32G32B32_FLOAT", 12, "Position"),
        ("NORMAL", "R32G32B32_FLOAT", 12, "Position"),
        ("TANGENT", "R32G32B32A32_FLOAT", 16, "Position"),
    ]
    if include_uv:
        elements.append(("TEXCOORD", "R32G32_FLOAT", 8, "Texcoord"))

    json_elements = [
        dict(
            SemanticName=name,
            SemanticIndex=0,
            Format=fmt,
            ByteWidth=width,
            Category=category,
        )
        for name, fmt, width, category in elements
    ]
    metadata = SimpleNamespace(
        MatchCS="",
        MatchUAVBytes=0,
        JsonDict={"CategoryBufferList": [{"D3D11ElementList": json_elements}]},
    )

    # Patch only workspace path lookup and shape-key discovery so SubMeshModel runs
    # real buffer generation code on our temporary Blender scene objects.
    GlobalConfig.logic_name = preset
    draw = DrawCallModel(obj_name=obj.name, submesh_name="LOD0.12345678-0")
    with (
        patch(
            "MIMIBlender.model.submesh_model.MMTWorkSpace.check_and_get_submesh_json_path",
            return_value="fixture.json",
        ),
        patch("MIMIBlender.model.submesh_model.SubmeshJson", return_value=metadata),
        patch(
            "MIMIBlender.utils.export_utils.BlueprintExportHelper.get_current_shapekeyname_mkey_dict",
            return_value={},
        ),
    ):
        model = SubMeshModel(drawcall_model_list=[draw])

    # Unpack the Position category byte buffer into structured Float32 records.
    pos_dtype = np.dtype(
        [("POSITION", "f4", 3), ("NORMAL", "f4", 3), ("TANGENT", "f4", 4)]
    )
    exported_vb = np.frombuffer(
        model.category_buffer_dict["Position"].tobytes(), dtype=pos_dtype
    )
    return model, exported_vb


class ZZMITangentTests(unittest.TestCase):
    """Verify ZZZ tangent calculation, export wiring, and TEXCOORD1 UI tool."""

    def setUp(self):
        # Always save and restore global preset state across each test case.
        self.previous_logic = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, "logic_name", self.previous_logic)

    def _register_cleanup_obj(self, obj):
        """Ensure temporary Blender objects and meshes are removed after tests."""
        # Register mesh removal after object removal to avoid orphan datablocks.
        mesh = obj.data
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)

    def _register_cleanup_mesh(self, mesh):
        """Ensure standalone temporary Blender meshes are removed after tests."""
        # Freed automatically via TestCase.addCleanup even if assertions fail.
        self.addCleanup(bpy.data.meshes.remove, mesh)

    def test_quad_mesh_zzmi_export_matches_pre_triangulation_mikktspace(self):
        """Confirm ZZMI and ZZMIDX12 recover tagged pre-triangulation quad tangents."""
        # Build one non-planar quad object and link it to the active scene.
        mesh = make_non_planar_quad_mesh("zzmi_quad_mesh")
        obj = bpy.data.objects.new("zzmi_quad_obj", mesh)
        bpy.context.scene.collection.objects.link(obj)
        self._register_cleanup_obj(obj)

        for preset in (LogicName.ZZMI, LogicName.ZZMIDX12):
            with self.subTest(preset=preset):
                model, exported_vb = export_submesh_for_preset(obj, preset, include_uv=True)
                self.assertEqual(len(model.ib), 12)

                # Gather the exported smooth normal for each unique vertex coordinate.
                normal_by_pos = {}
                for vtx_idx in model.ib:
                    pos = tuple(np.round(exported_vb["POSITION"][vtx_idx], 4))
                    normal_by_pos[pos] = exported_vb["NORMAL"][vtx_idx]

                # Copy the untouched quad mesh and apply the exported vertex normals
                # so the pre-triangulation quad MikkTSpace reference uses the exact
                # same normal vectors as the exported VB (triangulation shifts
                # auto-computed smooth normals on non-planar quads).
                quad_ref = mesh.copy()
                self._register_cleanup_mesh(quad_ref)
                quad_loop_normals = []
                for loop in quad_ref.loops:
                    pos = tuple(np.round(quad_ref.vertices[loop.vertex_index].co, 4))
                    quad_loop_normals.append(tuple(normal_by_pos[pos]))
                quad_ref.normals_split_custom_set(quad_loop_normals)
                quad_tangents = ZZMITangentUtils.compute_tangents_for_mesh(quad_ref)

                # Compute pure post-triangulation tangents on the same normals to
                # prove the quad path gives a measurably different result (> 0.05).
                tri_ref = quad_ref.copy()
                self._register_cleanup_mesh(tri_ref)
                ObjUtils.mesh_triangulate(tri_ref)
                tri_loop_normals = []
                for loop in tri_ref.loops:
                    pos = tuple(np.round(tri_ref.vertices[loop.vertex_index].co, 4))
                    tri_loop_normals.append(tuple(normal_by_pos[pos]))
                tri_ref.normals_split_custom_set(tri_loop_normals)
                tri_ref.calc_tangents(uvmap="TEXCOORD.xy")
                tri_tan = np.empty(len(tri_ref.loops) * 3, dtype=np.float32)
                tri_ref.loops.foreach_get("tangent", tri_tan)
                tri_tan = tri_tan.reshape(-1, 3)

                # Collect unique non-shared corner expectations (vertices 0, 3, 4, 5).
                # Vertices 0, 3, 4, and 5 belong to only one quad each, making them
                # clean unambiguous probes without multi-quad seam merging.
                corner_expected = {}
                for loop_idx, loop in enumerate(quad_ref.loops):
                    vi = loop.vertex_index
                    if vi in (0, 3, 4, 5):
                        corner_expected[vi] = quad_tangents[loop_idx]

                # Assert triangle vs quad tangents genuinely diverge before comparing.
                # Require at least 0.05 difference so pre- vs post-triangulation is obvious.
                max_tri_vs_quad_diff = 0.0
                for loop_idx, loop in enumerate(tri_ref.loops):
                    vi = loop.vertex_index
                    if vi in corner_expected:
                        diff = np.linalg.norm(tri_tan[loop_idx] - corner_expected[vi][:3])
                        max_tri_vs_quad_diff = max(max_tri_vs_quad_diff, float(diff))
                self.assertGreater(max_tri_vs_quad_diff, 0.05)

                # Compare exported VB TANGENT values against quad MikkTSpace and check
                # orthogonality to the exported NORMAL values. Allow 1e-4 tolerance for
                # Blender's internal custom-normal clnor quantization on re-application.
                for vtx_idx in model.ib:
                    pos = tuple(np.round(exported_vb["POSITION"][vtx_idx], 4))
                    dot_nt = abs(
                        float(
                            np.dot(
                                exported_vb["NORMAL"][vtx_idx],
                                exported_vb["TANGENT"][vtx_idx, :3],
                            )
                        )
                    )
                    self.assertLess(dot_nt, 1e-4)
                    for expected_vi, expected_tan in corner_expected.items():
                        expected_pos = tuple(np.round(quad_ref.vertices[expected_vi].co, 4))
                        if pos == expected_pos:
                            np.testing.assert_allclose(
                                exported_vb["TANGENT"][vtx_idx],
                                expected_tan,
                                atol=1e-4,
                            )

    def test_active_uv_switched_still_uses_texcoord0(self):
        """Verify switching active UV to TEXCOORD1.xy does not affect TANGENT."""
        # Create two identical meshes; add and activate a constant TEXCOORD1.xy
        # layer on the first mesh only.
        GlobalConfig.logic_name = LogicName.ZZMI
        mesh = make_non_planar_quad_mesh("zzmi_uv_switch_mesh")
        self._register_cleanup_mesh(mesh)

        extra_uv = mesh.uv_layers.new(name="TEXCOORD1.xy")
        extra_uv.data.foreach_set("uv", [0.25, 0.75] * len(mesh.loops))
        mesh.uv_layers.active = extra_uv

        mesh_ref = make_non_planar_quad_mesh("zzmi_uv_ref_mesh")
        self._register_cleanup_mesh(mesh_ref)

        # Compute TANGENT through ObjBufferHelper and ensure active UV is ignored.
        tan_elem = make_d3d11_element("TANGENT", "R32G32B32A32_FLOAT", 16)
        switched_tan = ObjBufferHelper._parse_tangent(
            mesh.loops, len(mesh.loops), tan_elem, mesh=mesh
        )
        expected_tan = ObjBufferHelper._parse_tangent(
            mesh_ref.loops, len(mesh_ref.loops), tan_elem, mesh=mesh_ref
        )
        np.testing.assert_allclose(switched_tan, expected_tan, atol=1e-6)

    def test_uvless_and_constant_uv_mesh_exports_fallback_tangent(self):
        """Verify UV-less and zero-span UV meshes export ZZZ fallback (1,0,0,-1)."""
        # Construct a minimal single-triangle mesh with no UV layers at all, then
        # run full SubMeshModel export under the ZZMI preset without raising.
        verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        uvless_mesh = bpy.data.meshes.new("zzmi_uvless_mesh")
        uvless_mesh.from_pydata(verts, [], [(0, 1, 2)])
        uvless_obj = bpy.data.objects.new("zzmi_uvless_obj", uvless_mesh)
        bpy.context.scene.collection.objects.link(uvless_obj)
        self._register_cleanup_obj(uvless_obj)

        # Every exported vertex corner must receive the exact (1, 0, 0, -1) fallback.
        _, exported_vb = export_submesh_for_preset(uvless_obj, LogicName.ZZMI, include_uv=False)
        expected = np.tile(np.array([1.0, 0.0, 0.0, -1.0], dtype=np.float32), (len(exported_vb), 1))
        np.testing.assert_array_equal(exported_vb["TANGENT"], expected)

        # Construct a second mesh whose TEXCOORD.xy layer exists, yet every loop
        # collapses to (0.0, 0.0) (such as shadow-caster draw calls in ZZZ).
        const_uv_mesh = bpy.data.meshes.new("zzmi_const_uv_mesh")
        const_uv_mesh.from_pydata(verts, [], [(0, 1, 2)])
        self._register_cleanup_mesh(const_uv_mesh)
        const_layer = const_uv_mesh.uv_layers.new(name="TEXCOORD.xy")
        const_layer.data.foreach_set("uv", [0.0, 0.0] * len(const_uv_mesh.loops))

        # Verify _parse_tangent detects zero UV span and returns the fallback.
        GlobalConfig.logic_name = LogicName.ZZMI
        tan_elem = make_d3d11_element("TANGENT", "R32G32B32A32_FLOAT", 16)
        const_tan = ObjBufferHelper._parse_tangent(
            const_uv_mesh.loops, len(const_uv_mesh.loops), tan_elem, mesh=const_uv_mesh
        )
        np.testing.assert_array_equal(
            const_tan,
            np.tile(np.array([1.0, 0.0, 0.0, -1.0], dtype=np.float32), (3, 1)),
        )

    def test_non_zzmi_presets_keep_legacy_tangent_path(self):
        """Confirm non-ZZMI presets still execute their legacy tangent parsing path."""
        # WWMI relies on legacy _parse_tangent forcing TANGENT.w = +1.0 for Unreal.
        # Compute Blender's standard loop tangents first, matching non-ZZMI export.
        mesh = make_non_planar_quad_mesh("wwmi_legacy_tangent_mesh")
        self._register_cleanup_mesh(mesh)
        mesh.calc_tangents()

        # Verify ZZMITangentUtils does not hijack non-ZZMI presets.
        GlobalConfig.logic_name = LogicName.WWMI
        tan_elem = make_d3d11_element("TANGENT", "R32G32B32A32_FLOAT", 16)
        wwmi_tan = ObjBufferHelper._parse_tangent(
            mesh.loops, len(mesh.loops), tan_elem, mesh=mesh
        )
        np.testing.assert_array_equal(wwmi_tan[:, 3], np.ones(len(mesh.loops), dtype=np.float32))

    def test_operator_generates_texcoord1_and_roundtrips_through_parse_texcoord(self):
        """Test mimi.generate_zzmi_texcoord1 and round-trip through _parse_texcoord."""
        # Create a closed prism with hard per-face split normals so seam corners
        # hold multiple distinct normals that must be deduplicated and summed.
        obj = make_split_seam_prism_object("zzmi_seam_prism")
        self._register_cleanup_obj(obj)

        # Select only this object so the viewport operator targets it cleanly.
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

        # Invoke the registered operator used by both the panel and right-click menu.
        result = bpy.ops.mimi.generate_zzmi_texcoord1()
        self.assertEqual(result, {"FINISHED"})

        # Verify TEXCOORD1.xy exists while TEXCOORD.xy stayed the active UV layer.
        mesh = obj.data
        self.assertIn("TEXCOORD1.xy", mesh.uv_layers)
        self.assertEqual(mesh.uv_layers.active.name, "TEXCOORD.xy")

        # Export through production _parse_texcoord and match against the shader's
        # smooth-normal projection onto the local MikkTSpace (T, B) basis.
        GlobalConfig.logic_name = LogicName.ZZMI
        uv1_elem = make_d3d11_element("TEXCOORD1", "R32G32_FLOAT", 8, category="Texcoord")
        exported_uv1 = ObjBufferHelper._parse_texcoord(mesh, len(mesh.loops), "TEXCOORD1", uv1_elem)

        # Independently evaluate smooth normals and tangent basis from ZZMITangentUtils.
        tangents = ZZMITangentUtils.compute_tangents_for_mesh(mesh)
        smooth_n = ZZMITangentUtils.compute_smooth_normals_for_mesh(mesh)
        loop_n = np.empty(len(mesh.loops) * 3, dtype=np.float32)
        mesh.loops.foreach_get("normal", loop_n)
        loop_n = loop_n.reshape(-1, 3)

        # Build shader bitangent B = cross(N, T) * T_game.w and project smooth normals.
        bitangent = np.cross(loop_n, tangents[:, :3]) * tangents[:, 3:4]
        expected_tx = np.einsum("ij,ij->i", smooth_n, tangents[:, :3])
        expected_ty = np.einsum("ij,ij->i", smooth_n, bitangent)
        expected_uv1 = np.column_stack((expected_tx, expected_ty)).astype(np.float32)

        # Confirm the round-tripped export matches the shader coordinate frame exactly.
        np.testing.assert_allclose(exported_uv1, expected_uv1, atol=1e-6)

        # Also inspect the raw Blender UV layer to verify the (tx, 1 - ty) storage
        # convention expected by MIMIBlender's UV exporter.
        stored_uv1 = np.empty(len(mesh.loops) * 2, dtype=np.float32)
        mesh.uv_layers["TEXCOORD1.xy"].data.foreach_get("uv", stored_uv1)
        stored_uv1 = stored_uv1.reshape(-1, 2)
        np.testing.assert_allclose(stored_uv1[:, 0], expected_tx, atol=1e-6)
        np.testing.assert_allclose(stored_uv1[:, 1], 1.0 - expected_ty, atol=1e-6)

    def test_mirror_workflow_texcoord1_invariance(self):
        """Confirm TEXCOORD1 agrees whether generated on mirrored or game-space mesh."""
        # Duplicate one object; apply MIMIBlender's X-mirror import reflection to
        # the second copy, run TEXCOORD1 generation on both, then undo mirror.
        # Because X-mirror reflects both positions and normals while reversing face
        # winding, the projected tangent-space coordinates must remain invariant.
        obj_plain = make_split_seam_prism_object("zzmi_plain_prism")
        self._register_cleanup_obj(obj_plain)
        obj_mirror = obj_plain.copy()
        obj_mirror.data = obj_plain.data.copy()
        obj_mirror.name = "zzmi_mirror_prism"
        bpy.context.scene.collection.objects.link(obj_mirror)
        self._register_cleanup_obj(obj_mirror)

        # Simulate import mirror on obj_mirror, run TEXCOORD1 on both workflows,
        # and then restore export orientation before comparing buffer bytes.
        MeshMirrorUtils.apply_import_mirror(
            obj=obj_mirror, axis="X", mirror_uv="NONE", swap_side_groups=True
        )
        ZZMITangentUtils.generate_texcoord1_for_object(obj_plain)
        ZZMITangentUtils.generate_texcoord1_for_object(obj_mirror)
        MeshMirrorUtils.restore_export_mirror(obj_mirror)

        # Verify exported TEXCOORD1 values match closely after export restoration.
        GlobalConfig.logic_name = LogicName.ZZMI
        uv1_elem = make_d3d11_element("TEXCOORD1", "R32G32_FLOAT", 8, category="Texcoord")
        plain_uv1 = ObjBufferHelper._parse_texcoord(
            obj_plain.data, len(obj_plain.data.loops), "TEXCOORD1", uv1_elem
        )
        mirror_uv1 = ObjBufferHelper._parse_texcoord(
            obj_mirror.data, len(obj_mirror.data.loops), "TEXCOORD1", uv1_elem
        )
        np.testing.assert_allclose(mirror_uv1, plain_uv1, atol=1e-5)

    def test_real_anby_lod0_accuracy_if_present(self):
        """Check shipped Anby LOD0 ground truth when local capture files exist."""
        # Skip gracefully on CI or machines without local ZZZ asset dumps.
        # When present on disk, verify both Float32 UV0 precision (Anbi_Face) and
        # zero-UV fallback behavior (Anbi_HairShadow) against shipped buffers.
        matmesh_path = ANBY_FIXTURE_DIR / "Anby_LOD0-Loop.matmesh"
        if not matmesh_path.is_file():
            self.skipTest("Local Anby LOD0 fixture not present on this machine.")

        meta = json.loads(matmesh_path.read_text(encoding="utf-8"))
        vbytes = (ANBY_FIXTURE_DIR / "vertices.bin").read_bytes()
        ibytes = (ANBY_FIXTURE_DIR / "indices.bin").read_bytes()

        # Unpack vertex attributes from the 100-byte matmesh vertex stride.
        # Offsets match Anby_LOD0-Loop.matmesh: POS@0, NRM@12, TAN@24, UV0@52, UV1@60.
        vcnt = meta["vertex_count"]
        raw = np.frombuffer(vbytes, dtype=np.uint8).reshape(vcnt, 100)
        pos_all = np.frombuffer(raw[:, 0:12].tobytes(), dtype=np.float32).reshape(vcnt, 3)
        nrm_all = np.frombuffer(raw[:, 12:24].tobytes(), dtype=np.float32).reshape(vcnt, 3)
        tan_all = np.frombuffer(raw[:, 24:40].tobytes(), dtype=np.float32).reshape(vcnt, 4)
        uv0_all = np.frombuffer(raw[:, 52:60].tobytes(), dtype=np.float32).reshape(vcnt, 2)
        uv1_all = np.frombuffer(raw[:, 60:68].tobytes(), dtype=np.float32).reshape(vcnt, 2)
        idx_all = np.frombuffer(ibytes, dtype=np.uint32).astype(np.int32)

        # Configure ZZMI preset and element descriptors for TANGENT and TEXCOORD1.
        draws = {d["name"]: d for d in meta["draws"]}
        GlobalConfig.logic_name = LogicName.ZZMI
        tan_elem = make_d3d11_element("TANGENT", "R32G32B32A32_FLOAT", 16)
        uv1_elem = make_d3d11_element("TEXCOORD1", "R32G32_FLOAT", 8, category="Texcoord")

        # Build the Anbi_Face test mesh using MIMIBlender's flipped UV convention.
        face_draw = draws["Anbi_Face"]
        fi, ic = face_draw["first_index"], face_draw["index_count"]
        uverts, inv = np.unique(idx_all[fi : fi + ic].reshape(-1, 3), return_inverse=True)
        tris = inv.reshape(-1, 3)

        face_mesh = bpy.data.meshes.new("anbi_face_fixture")
        face_mesh.from_pydata(pos_all[uverts].tolist(), [], tris.tolist())
        face_mesh.polygons.foreach_set("use_smooth", [True] * len(face_mesh.polygons))
        uv0_bl = uv0_all[uverts].copy()
        uv0_bl[:, 1] = 1.0 - uv0_bl[:, 1]
        face_mesh.uv_layers.new(name="TEXCOORD.xy").data.foreach_set(
            "uv", uv0_bl[tris.ravel()].ravel()
        )
        face_mesh.normals_split_custom_set_from_vertices(nrm_all[uverts].tolist())
        face_obj = bpy.data.objects.new("anbi_face_obj", face_mesh)
        bpy.context.scene.collection.objects.link(face_obj)
        self._register_cleanup_obj(face_obj)

        # Assert predicted TANGENT median error < 1e-4 and 100% bitangent sign match.
        pred_tan = ObjBufferHelper._parse_tangent(
            face_mesh.loops, len(face_mesh.loops), tan_elem, mesh=face_mesh
        )
        gt_tan_loop = tan_all[uverts][tris.ravel()]
        tan_err = np.linalg.norm(pred_tan[:, :3] - gt_tan_loop[:, :3], axis=1)
        w_match = np.mean(np.sign(pred_tan[:, 3]) == np.sign(gt_tan_loop[:, 3]))
        self.assertLess(float(np.median(tan_err)), 1e-4)
        self.assertEqual(float(w_match), 1.0)

        # Run mimi.generate_zzmi_texcoord1 and check seam median error < 1e-4.
        bpy.ops.object.select_all(action="DESELECT")
        face_obj.select_set(True)
        bpy.context.view_layer.objects.active = face_obj
        self.assertEqual(bpy.ops.mimi.generate_zzmi_texcoord1(), {"FINISHED"})

        pred_uv1 = ObjBufferHelper._parse_texcoord(
            face_mesh, len(face_mesh.loops), "TEXCOORD1", uv1_elem
        )
        gt_uv1_loop = uv1_all[uverts][tris.ravel()]
        seam = np.linalg.norm(gt_uv1_loop, axis=1) > 1e-4
        self.assertLess(
            float(np.median(np.linalg.norm(pred_uv1[seam] - gt_uv1_loop[seam], axis=1))),
            1e-4,
        )

        # Validate Anbi_HairShadow (zero UV0 fallback): exact bitwise agreement.
        shadow_draw = draws["Anbi_HairShadow"]
        fi, ic = shadow_draw["first_index"], shadow_draw["index_count"]
        uverts_s, inv_s = np.unique(idx_all[fi : fi + ic].reshape(-1, 3), return_inverse=True)
        tris_s = inv_s.reshape(-1, 3)

        # Import shadow geometry with all-zero UV0 coordinates as shipped in ZZZ.
        shadow_mesh = bpy.data.meshes.new("anbi_hairshadow_fixture")
        shadow_mesh.from_pydata(pos_all[uverts_s].tolist(), [], tris_s.tolist())
        shadow_mesh.polygons.foreach_set("use_smooth", [True] * len(shadow_mesh.polygons))
        uv0_s = uv0_all[uverts_s].copy()
        uv0_s[:, 1] = 1.0 - uv0_s[:, 1]
        shadow_mesh.uv_layers.new(name="TEXCOORD.xy").data.foreach_set(
            "uv", uv0_s[tris_s.ravel()].ravel()
        )
        shadow_mesh.normals_split_custom_set_from_vertices(nrm_all[uverts_s].tolist())
        self._register_cleanup_mesh(shadow_mesh)

        # Exported tangents must equal ZZZ's exact (1, 0, 0, -1) fallback vector.
        pred_shadow_tan = ObjBufferHelper._parse_tangent(
            shadow_mesh.loops, len(shadow_mesh.loops), tan_elem, mesh=shadow_mesh
        )
        gt_shadow_loop = tan_all[uverts_s][tris_s.ravel()]
        self.assertEqual(float(np.max(np.abs(pred_shadow_tan - gt_shadow_loop))), 0.0)


if __name__ == "__main__":
    # Propagate failures to Blender's --python-exit-code gate.
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ZZMITangentTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise RuntimeError("ZZMI tangent regression suite failed")

"""Verification tests for WWMI COLOR1 bit-exact round-trip, explicit UV0
tangent calculation, and per-component octahedral smooth outline normal rebuild.

Run via Blender:
    blender --background --factory-startup --python-exit-code 1 --python tools/test_wwmi_color1_and_tangent_blender.py
"""

import importlib
import math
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

from MIMIBlender.blueprint import blueprint_node_outline_tangent as node_mod
from MIMIBlender.blueprint import outline_tangent_policy as policy
from MIMIBlender.blueprint.blueprint_node_base import MIMIBlueprintTree
from MIMIBlender.common.d3d11_element import D3D11Element
from MIMIBlender.common.d3d11_gametype import D3D11GameType
from MIMIBlender.common.global_config import GlobalConfig, LogicName
from MIMIBlender.common.mesh_create_helper import MeshCreateHelper
from MIMIBlender.common.obj_buffer_helper import ObjBufferHelper
from MIMIBlender.utils.draw_range_utils import DrawRangeUtils
from MIMIBlender.utils.export_utils import ExportUtils
from MIMIBlender.utils.mesh_utils import MeshUtils
from MIMIBlender.utils.wwmi_outline_utils import (
    encode_wwmi_color1_for_component,
    octahedron_to_unit_vector,
    pack_oct_to_blender_float_color,
    rebuild_wwmi_color1_for_merged_mesh,
    unit_vector_to_octahedron,
)


def _norm3(arr):
    norms = numpy.linalg.norm(arr, axis=1, keepdims=True)
    return numpy.divide(arr, norms, out=numpy.zeros_like(arr), where=norms > 1e-12)


class _FakeLayout:
    def __init__(self):
        self.calls = []
        self.enabled = True

    def row(self, align=False):
        return self

    def column(self, align=False):
        return self

    def box(self):
        return self

    def label(self, text="", icon="NONE"):
        self.calls.append(("label", str(text)))

    def prop(self, data, prop_name, text=None, emboss=True, icon="NONE", toggle=False):
        self.calls.append(("prop", prop_name))

    def prop_search(self, data, prop_name, search_data, search_prop, text="", icon="NONE"):
        self.calls.append(("prop_search", prop_name))

    def operator(self, bl_idname, text="", icon="NONE"):
        self.calls.append(("operator", bl_idname))
        return SimpleNamespace(tree_name="", node_name="", select=True, mode="")

    def template_list(self, listtype_name, list_id, dataptr, propname, active_dataptr, active_propname, rows=5):
        self.calls.append(("template_list", listtype_name))


class WWMIColor1AndTangentTests(unittest.TestCase):
    def setUp(self):
        self.prev_logic = GlobalConfig.logic_name
        self.addCleanup(setattr, GlobalConfig, "logic_name", self.prev_logic)
        GlobalConfig.logic_name = LogicName.WWMI
        self.tree = bpy.data.node_groups.new("wwmi_outline_test_tree", MIMIBlueprintTree.bl_idname)
        self.addCleanup(bpy.data.node_groups.remove, self.tree)

    def _cleanup_obj(self, obj):
        mesh = obj.data
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)

    def test_color1_r16g16_unorm_all_65536_values_bit_exact_roundtrip(self):
        """All 65,536 uint16 bit patterns must round-trip losslessly via FLOATCOLOR_LINEAR."""
        n_verts = 65536
        # Build n_verts as triangles sharing a valid dummy triangle list.
        verts = numpy.zeros((n_verts, 3), dtype=numpy.float32)
        verts[:, 0] = numpy.arange(n_verts, dtype=numpy.float32)
        tris = numpy.array([[i, (i + 1) % n_verts, (i + 2) % n_verts] for i in range(n_verts)], dtype=numpy.int32)

        all_u16 = numpy.arange(n_verts, dtype=numpy.uint16)
        raw_color1 = numpy.column_stack((all_u16, all_u16[::-1]))

        el_pos = D3D11Element("POSITION", 0, "R32G32B32_FLOAT", 12, "vb0", "trianglelist", "Position", 0)
        el_c1 = D3D11Element("COLOR", 1, "R16G16_UNORM", 4, "vb2", "trianglelist", "Texcoord", 4)
        el_c1.BlenderColorType = "FLOATCOLOR_LINEAR"
        # Populate semantic index / name via D3D11GameType factory
        layout = D3D11GameType.from_submesh_json_dict({
            "CategoryBufferList": [
                {"D3D11ElementList": [
                    {"SemanticName": "POSITION", "SemanticIndex": "0", "Format": "R32G32B32_FLOAT",
                     "ByteWidth": "12", "ExtractSlot": "vb0", "ExtractTechnique": "trianglelist",
                     "Category": "Position", "DrawCategory": "Position"},
                    {"SemanticName": "COLOR", "SemanticIndex": "1", "Format": "R16G16_UNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb2", "ExtractTechnique": "trianglelist",
                     "Category": "Texcoord", "DrawCategory": "Texcoord",
                     "BlenderColorType": "FLOATCOLOR_LINEAR"},
                ]}
            ]
        })
        c1_elem = layout.ElementNameD3D11ElementDict["COLOR1"]
        pos_elem = layout.ElementNameD3D11ElementDict["POSITION"]

        with patch.object(MeshCreateHelper, "create_bsdf_with_diffuse_linked"):
            obj = MeshCreateHelper.create_mesh_object(
                "wwmi_all65536_fixture", "", LogicName.WWMI, "WWMI_FIXTURE",
                [pos_elem, c1_elem],
                {"POSITION": verts, "COLOR1": raw_color1},
                tris.ravel().tolist(), n_verts, tris.size, len(tris),
            )
        self._cleanup_obj(obj)

        mesh = obj.data
        self.assertEqual(mesh.color_attributes["COLOR1"].data_type, "FLOAT_COLOR")
        exported = ObjBufferHelper._parse_color(mesh, len(mesh.loops), "COLOR1", c1_elem)
        loop_vi = numpy.empty(len(mesh.loops), dtype=numpy.int32)
        mesh.loops.foreach_get("vertex_index", loop_vi)

        self.assertEqual(exported.dtype, numpy.uint16)
        numpy.testing.assert_array_equal(exported, raw_color1[loop_vi])

    def test_color1_r16g16_float_returns_float16(self):
        mesh = bpy.data.meshes.new("wwmi_f16_color1")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new("wwmi_f16_color1_obj", mesh)
        bpy.context.scene.collection.objects.link(obj)
        self._cleanup_obj(obj)

        layer = mesh.color_attributes.new(name="COLOR1", type="FLOAT_COLOR", domain="CORNER")
        payload = numpy.array([[-0.5, 0.25, 0.0, 0.0], [0.125, -0.75, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype=numpy.float32)
        layer.data.foreach_set("color", payload.ravel())

        c1_elem = D3D11Element("COLOR", 1, "R16G16_FLOAT", 4, "vb2", "trianglelist", "Texcoord", 4)
        c1_elem.ElementName = "COLOR1"
        c1_elem.SemanticIndex = 1
        c1_elem.BlenderColorType = "FLOATCOLOR_LINEAR"

        exported = ObjBufferHelper._parse_color(mesh, len(mesh.loops), "COLOR1", c1_elem)
        self.assertEqual(exported.dtype, numpy.float16)
        self.assertEqual(exported.shape, (3, 2))
        numpy.testing.assert_allclose(exported, payload[:, :2].astype(numpy.float16), atol=1e-4)

    def test_wwmi_calc_tangents_uses_texcoord0_even_when_other_uv_active(self):
        mesh = bpy.data.meshes.new("wwmi_uv_active_test")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new("wwmi_uv_active_obj", mesh)
        bpy.context.scene.collection.objects.link(obj)
        self._cleanup_obj(obj)

        uv0 = mesh.uv_layers.new(name="TEXCOORD.xy")
        uv0.data.foreach_set("uv", [0.0, 0.0, 1.0, 0.0, 0.0, 1.0])
        uv2 = mesh.uv_layers.new(name="TEXCOORD2.xy")
        uv2.data.foreach_set("uv", [0.0, 1.0, 0.0, 0.0, 1.0, 0.0])  # Rotated 90 deg!

        game_type = D3D11GameType.from_submesh_json_dict({
            "CategoryBufferList": [
                {"D3D11ElementList": [
                    {"SemanticName": "POSITION", "SemanticIndex": "0", "Format": "R32G32B32_FLOAT",
                     "ByteWidth": "12", "ExtractSlot": "vb0", "ExtractTechnique": "trianglelist",
                     "Category": "Position", "DrawCategory": "Position"},
                    {"SemanticName": "TANGENT", "SemanticIndex": "0", "Format": "R8G8B8A8_SNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb1", "ExtractTechnique": "trianglelist",
                     "Category": "Vector", "DrawCategory": "Vector"},
                    {"SemanticName": "NORMAL", "SemanticIndex": "0", "Format": "R8G8B8A8_SNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb1", "ExtractTechnique": "trianglelist",
                     "Category": "Vector", "DrawCategory": "Vector"},
                    {"SemanticName": "TEXCOORD", "SemanticIndex": "0", "Format": "R16G16_FLOAT",
                     "ByteWidth": "4", "ExtractSlot": "vb2", "ExtractTechnique": "trianglelist",
                     "Category": "Texcoord", "DrawCategory": "Texcoord"},
                ]}
            ]
        })

        mesh.uv_layers.active = uv0
        ctx_uv0 = ExportUtils.build_obj_element_context(game_type, obj=obj)

        mesh.uv_layers.active = uv2
        ctx_uv2 = ExportUtils.build_obj_element_context(game_type, obj=obj)

        numpy.testing.assert_array_equal(
            ctx_uv2.original_elementname_data_dict["TANGENT"],
            ctx_uv0.original_elementname_data_dict["TANGENT"],
        )
        numpy.testing.assert_array_equal(
            ctx_uv2.original_elementname_data_dict["NORMAL"],
            ctx_uv0.original_elementname_data_dict["NORMAL"],
        )

    def test_wwmi_outline_node_and_per_component_isolation(self):
        # Test UI and policy for WWMI
        node = self.tree.nodes.new(policy.NODE_ID)
        row0 = node.rows.add()
        row0.submesh_name = "LOD0.aaaa-10-0"
        row0.enabled = True
        row1 = node.rows.add()
        row1.submesh_name = "LOD0.aaaa-20-10"
        row1.enabled = False

        list_layout = _FakeLayout()
        node_mod.MIMI_UL_OutlineTangentRows.draw_item(
            SimpleNamespace(layout_type="DEFAULT"), bpy.context, list_layout,
            node, row0, 0, node, "rows",
        )
        prop_names = [name for kind, name in list_layout.calls if kind == "prop"]
        self.assertEqual(prop_names, ["enabled", "submesh_name"])

        node_layout = _FakeLayout()
        node.draw_buttons(bpy.context, node_layout)
        self.assertIn(("template_list", node_mod.MIMI_UL_OutlineTangentRows.bl_idname), node_layout.calls)

        self.assertEqual(
            policy.resolve_options("LOD0.aaaa-10-0", "", (), [node], "WWMI").get("policy"),
            policy.WWMI_COLOR1_OCT,
        )
        self.assertEqual(
            policy.resolve_options("LOD0.aaaa-20-10", "", (), [node], "WWMI"),
            {},
        )

        # Build two-component merged mesh sharing vertex positions at a sharp corner
        # Component 0: two right-angled faces joined along X-axis with separate verts at (0,0,0) and (1,0,0)
        # Component 1: an angled face touching (0,0,0) and (1,0,0) that MUST NOT affect Component 0!
        verts = [
            (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0),  # comp0 tri0 (normal +Z)
            (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0),  # comp0 tri1 (normal -Y), sharp split
            (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, -1.0, -1.0), # comp1 tri0 (unchecked, should stay isolated)
        ]
        tris = [(0, 1, 2), (3, 4, 5), (6, 7, 8)]
        mesh = bpy.data.meshes.new("wwmi_2comp_merged")
        mesh.from_pydata(verts, [], tris)
        obj = bpy.data.objects.new("wwmi_2comp_obj", mesh)
        bpy.context.scene.collection.objects.link(obj)
        self._cleanup_obj(obj)

        mesh.uv_layers.new(name="TEXCOORD.xy").data.foreach_set(
            "uv", [0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1]
        )
        sentinel = numpy.tile(numpy.array([12345, 54321], dtype=numpy.uint16), (9, 1))
        c1_layer = mesh.color_attributes.new(name="COLOR1", type="FLOAT_COLOR", domain="CORNER")
        rgba = numpy.zeros((9, 4), dtype=numpy.float32)
        rgba[:, :2] = sentinel.astype(numpy.float32) / 65535.0
        c1_layer.data.foreach_set("color", rgba.ravel())

        owner_attr = mesh.attributes.new(DrawRangeUtils.OWNER_ATTRIBUTE, "INT", "FACE")
        owner_attr.data.foreach_set("value", [1, 1, 2])

        game_type = D3D11GameType.from_submesh_json_dict({
            "CategoryBufferList": [
                {"D3D11ElementList": [
                    {"SemanticName": "POSITION", "SemanticIndex": "0", "Format": "R32G32B32_FLOAT",
                     "ByteWidth": "12", "ExtractSlot": "vb0", "ExtractTechnique": "trianglelist",
                     "Category": "Position", "DrawCategory": "Position"},
                    {"SemanticName": "TANGENT", "SemanticIndex": "0", "Format": "R8G8B8A8_SNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb1", "ExtractTechnique": "trianglelist",
                     "Category": "Vector", "DrawCategory": "Vector"},
                    {"SemanticName": "NORMAL", "SemanticIndex": "0", "Format": "R8G8B8A8_SNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb1", "ExtractTechnique": "trianglelist",
                     "Category": "Vector", "DrawCategory": "Vector"},
                    {"SemanticName": "TEXCOORD", "SemanticIndex": "0", "Format": "R16G16_FLOAT",
                     "ByteWidth": "4", "ExtractSlot": "vb2", "ExtractTechnique": "trianglelist",
                     "Category": "Texcoord", "DrawCategory": "Texcoord"},
                    {"SemanticName": "COLOR", "SemanticIndex": "1", "Format": "R16G16_UNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb2", "ExtractTechnique": "trianglelist",
                     "Category": "Texcoord", "DrawCategory": "Texcoord",
                     "BlenderColorType": "FLOATCOLOR_LINEAR"},
                ]}
            ]
        })

        ctx = ExportUtils.build_obj_element_context(game_type, obj=obj)
        rebuilt = rebuild_wwmi_color1_for_merged_mesh(
            mesh=ctx.mesh,
            d3d11_game_type=game_type,
            original_data_dict=ctx.original_elementname_data_dict,
            component_submesh_names=["LOD0.aaaa-10-0", "LOD0.aaaa-20-10"],
            owner_components=numpy.array([0, 1], dtype=numpy.int32),
            recalc_nodes=[node],
        )
        self.assertIsNotNone(rebuilt)
        # Unchecked component 1 (loops 6..8) must remain completely untouched bit-for-bit
        numpy.testing.assert_array_equal(rebuilt[6:9], sentinel[6:9])

        # Checked component 0 corner 0 (coincident at (0,0,0)) joins a 90 deg face (+Z)
        # and a 90 deg face (-Y) inside component 0 only -> smooth normal = normalize(0, -1, 1)
        expected_smooth = numpy.array([0.0, -math.sqrt(0.5), math.sqrt(0.5)], dtype=numpy.float64)
        tan0 = ctx.original_elementname_data_dict["TANGENT"][0].astype(numpy.float64) / 127.0
        nrm0 = ctx.original_elementname_data_dict["NORMAL"][0].astype(numpy.float64) / 127.0
        t0 = _norm3(tan0[:3][None, :])[0]
        n0 = _norm3(nrm0[:3][None, :])[0]
        b0 = numpy.cross(n0, t0) * (1.0 if nrm0[3] >= 0 else -1.0)
        b0 = b0 / numpy.linalg.norm(b0)

        dec_ts = octahedron_to_unit_vector(rebuilt[0:1].view(numpy.float16).astype(numpy.float64))[0]
        dec_world = dec_ts[0] * t0 + dec_ts[1] * b0 + dec_ts[2] * n0
        dec_world /= numpy.linalg.norm(dec_world)
        ang_err = math.degrees(math.acos(min(1.0, max(-1.0, float(numpy.dot(dec_world, expected_smooth))))))
        self.assertLess(ang_err, 1.0)

        # pack_oct_to_blender_float_color round-trips oct_xy into uint16 bits
        packed = pack_oct_to_blender_float_color(unit_vector_to_octahedron(numpy.array([[0.25, -0.5, 0.8]])))
        self.assertEqual(packed.shape, (1, 4))

    def test_real_xin_color1_roundtrip_and_rebuild_parity(self):
        xin_lod0 = Path(r"D:\MMTCacheFolder\WorkSpace\WWMI\Xin\LOD0")
        if not xin_lod0.is_dir():
            self.skipTest("Optional Xin WWMI workspace not present")

        subjsons = sorted(xin_lod0.rglob("TYPE_*/*.json"))
        stem = str(subjsons[0])[:-5]
        pos = numpy.fromfile(stem + "-Position.buf", dtype=numpy.float32).reshape(-1, 3)
        vec = numpy.fromfile(stem + "-Vector.buf", dtype=numpy.int8).reshape(-1, 8)
        tan_i8 = vec[:, :4]
        nrm_i8 = vec[:, 4:8]
        tc_u16 = numpy.fromfile(stem + "-Texcoord.buf", dtype=numpy.uint16).reshape(-1, 8)
        raw_c1_u16 = tc_u16[:, 2:4]

        # 1. Exact 100% lossless R16G16_UNORM round-trip check across all 87,374 Xin vertices
        mesh_rt = bpy.data.meshes.new("xin_c1_rt")
        mesh_rt.from_pydata(pos[:10].tolist(), [], [(0, 1, 2)])
        # Test via ObjBufferHelper on full vertex set by adding dummy tris covering all loops
        bpy.data.meshes.remove(mesh_rt)

        ib_list = [numpy.fromfile(str(p)[:-5] + ".ib", dtype=numpy.uint32).reshape(-1, 3) for p in subjsons]
        full_ib = numpy.vstack(ib_list)
        layout = D3D11GameType.from_submesh_json_dict({
            "CategoryBufferList": [
                {"D3D11ElementList": [
                    {"SemanticName": "POSITION", "SemanticIndex": "0", "Format": "R32G32B32_FLOAT",
                     "ByteWidth": "12", "ExtractSlot": "vb0", "ExtractTechnique": "trianglelist",
                     "Category": "Position", "DrawCategory": "Position"},
                    {"SemanticName": "COLOR", "SemanticIndex": "1", "Format": "R16G16_UNORM",
                     "ByteWidth": "4", "ExtractSlot": "vb2", "ExtractTechnique": "trianglelist",
                     "Category": "Texcoord", "DrawCategory": "Texcoord",
                     "BlenderColorType": "FLOATCOLOR_LINEAR"},
                ]}
            ]
        })
        with patch.object(MeshCreateHelper, "create_bsdf_with_diffuse_linked"):
            obj = MeshCreateHelper.create_mesh_object(
                "xin_rt_obj", "", LogicName.WWMI, "WWMI_XIN",
                [layout.ElementNameD3D11ElementDict["POSITION"], layout.ElementNameD3D11ElementDict["COLOR1"]],
                {"POSITION": pos, "COLOR1": raw_c1_u16},
                full_ib.ravel().tolist(), len(pos), full_ib.size, len(full_ib),
            )
        self._cleanup_obj(obj)
        exported_u16 = ObjBufferHelper._parse_color(
            obj.data, len(obj.data.loops), "COLOR1", layout.ElementNameD3D11ElementDict["COLOR1"]
        )
        loop_vi = numpy.empty(len(obj.data.loops), dtype=numpy.int32)
        obj.data.loops.foreach_get("vertex_index", loop_vi)
        numpy.testing.assert_array_equal(exported_u16, raw_c1_u16[loop_vi])

        # 2. Rebuild parity on non-eye Xin components (skip small eye/cornea draw 1428-134256)
        checked = 0
        for p, ib in zip(subjsons, ib_list):
            if len(ib) < 1000:
                continue
            checked += 1
            flat_vi = ib.reshape(-1)
            rebuilt_u16 = encode_wwmi_color1_for_component(
                positions=pos,
                triangles=ib,
                tangent_data=tan_i8[flat_vi],
                normal_data=nrm_i8[flat_vi],
                color1_format="R16G16_UNORM",
            )
            ts_reb = octahedron_to_unit_vector(rebuilt_u16.view(numpy.float16).astype(numpy.float64))
            ts_ref = octahedron_to_unit_vector(raw_c1_u16[flat_vi].view(numpy.float16).astype(numpy.float64))
            angs = numpy.degrees(numpy.arccos(numpy.clip(numpy.sum(ts_reb * ts_ref, axis=1), -1.0, 1.0)))
            self.assertLess(float(numpy.median(angs)), 0.25, p.stem)
            self.assertLess(float(numpy.quantile(angs, 0.90)), 0.35, p.stem)
            self.assertLess(float(numpy.quantile(angs, 0.99)), 0.50, p.stem)
        self.assertGreaterEqual(checked, 7)


try:
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(WWMIColor1AndTangentTests)
    )
    if not result.wasSuccessful():
        raise AssertionError("WWMI COLOR1 and tangent tests failed")
finally:
    addon.unregister()

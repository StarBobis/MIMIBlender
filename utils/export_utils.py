import bpy
import numpy

from dataclasses import dataclass, field
from typing import Optional

from ..common.global_config import GlobalConfig
from ..common.global_config import LogicName
from .obj_utils import ObjUtils
from .shapekey_utils import ShapeKeyUtils
from .timer_utils import TimerUtils

from ..common.d3d11_gametype import D3D11GameType
from ..blueprint.blueprint_export_helper import BlueprintExportHelper
from ..common.obj_buffer_helper import ObjBufferHelper


@dataclass
class ObjElementContext:
    obj: bpy.types.Object
    mesh: bpy.types.Mesh
    d3d11_game_type: D3D11GameType
    obj_name: str
    total_structured_dtype: numpy.dtype
    original_elementname_data_dict: dict = field(default_factory=dict)
    final_elementname_data_dict: dict = field(default_factory=dict)
    element_vertex_ndarray: Optional[numpy.ndarray] = field(default=None, repr=False)


@dataclass
class UnityBufferBuildResult:
    obj_name: str
    dtype: numpy.dtype
    element_vertex_ndarray: numpy.ndarray = field(repr=False)
    ib: list = field(default_factory=list)
    category_buffer_dict: dict = field(default_factory=dict, repr=False)
    index_loop_id_dict: Optional[dict] = field(default=None, repr=False)
    shape_key_buffer_dict: dict = field(default_factory=dict, repr=False)


@dataclass
class ShapeKeyBufferBuildResult:
    name: str
    element_vertex_ndarray: numpy.ndarray = field(repr=False)


@dataclass
class WWMIBufferBuildResult:
    obj: bpy.types.Object = field(repr=False)
    mesh: bpy.types.Mesh = field(repr=False)
    d3d11_game_type: D3D11GameType = field(repr=False)
    obj_name: str
    dtype: numpy.dtype
    element_vertex_ndarray: numpy.ndarray = field(repr=False)
    ib: list = field(default_factory=list)
    category_buffer_dict: dict = field(default_factory=dict, repr=False)
    index_vertex_id_dict: Optional[dict] = field(default=None, repr=False)
    shapekey_offsets: list = field(default_factory=list, repr=False)
    shapekey_vertex_ids: list = field(default_factory=list, repr=False)
    shapekey_vertex_offsets: list = field(default_factory=list, repr=False)
    export_shapekey: bool = False
    unique_element_vertex_ndarray: Optional[numpy.ndarray] = field(default=None, repr=False)
    unique_first_loop_indices: Optional[numpy.ndarray] = field(default=None, repr=False)
    shapekey_position_buffer_dict: dict = field(default_factory=dict, repr=False)
    shapekey_vector_buffer_dict: dict = field(default_factory=dict, repr=False)


class ExportUtils:
    @staticmethod
    def _calc_tangents_for_export(mesh: bpy.types.Mesh) -> None:
        use_texcoord0 = (
            GlobalConfig.logic_name in (LogicName.WWMI, LogicName.NTEMI)
            and "TEXCOORD.xy" in mesh.uv_layers
        )
        try:
            if use_texcoord0:
                mesh.calc_tangents(uvmap="TEXCOORD.xy")
            else:
                mesh.calc_tangents()
        except RuntimeError:
            ObjUtils.mesh_triangulate(mesh)
            if use_texcoord0:
                mesh.calc_tangents(uvmap="TEXCOORD.xy")
            else:
                mesh.calc_tangents()

    @staticmethod
    def build_obj_element_context(
        d3d11_game_type: D3D11GameType,
        obj: Optional[bpy.types.Object] = None,
        obj_name: str = "",
        final_elementname_data_dict: Optional[dict] = None,
    ) -> ObjElementContext:
        resolved_obj = obj or ObjUtils.get_obj_by_name(name=obj_name)

        ShapeKeyUtils.reset_all_shapekey_values(resolved_obj)

        mesh = ObjUtils.get_mesh_evaluate_from_obj(obj=resolved_obj)
        # ZZMI computes tangents in ZZMITangentUtils on pre-triangulation faces,
        # so skip Blender's active-UV calc_tangents unless BINORMAL is requested.
        needs_blender_tangents = True
        if LogicName.is_zzmi_family(GlobalConfig.logic_name):
            needs_binormal = any(
                name.startswith("BINORMAL")
                for name in d3d11_game_type.OrderedFullElementList
            )
            needs_blender_tangents = needs_binormal and bool(mesh.uv_layers)

        # APMI has both Position-only meshes and a UV-less tangent stream.
        # The latter reads its original point attribute during vertex packing.
        if (
            len(mesh.polygons) > 0
            and needs_blender_tangents
            and (GlobalConfig.logic_name != LogicName.APMI or mesh.uv_layers)
        ):
            ExportUtils._calc_tangents_for_export(mesh)

        original_elementname_data_dict = ObjBufferHelper.parse_elementname_data_dict(
            mesh=mesh,
            d3d11_game_type=d3d11_game_type,
        )

        return ObjElementContext(
            obj=resolved_obj,
            mesh=mesh,
            d3d11_game_type=d3d11_game_type,
            obj_name=resolved_obj.name,
            total_structured_dtype=d3d11_game_type.get_total_structured_dtype(),
            original_elementname_data_dict=original_elementname_data_dict,
            final_elementname_data_dict=final_elementname_data_dict or {},
        )

    @staticmethod
    def pack_element_vertex_ndarray(
        d3d11_game_type: D3D11GameType,
        mesh: bpy.types.Mesh,
        original_elementname_data_dict: dict,
        final_elementname_data_dict: Optional[dict] = None,
    ) -> numpy.ndarray:
        return ObjBufferHelper.convert_to_element_vertex_ndarray(
            d3d11_game_type=d3d11_game_type,
            mesh=mesh,
            original_elementname_data_dict=original_elementname_data_dict,
            final_elementname_data_dict=final_elementname_data_dict or {},
        )

    @staticmethod
    def build_unity_obj_buffer_result(
        obj: bpy.types.Object,
        d3d11_game_type: D3D11GameType,
        drawcall_model_list: Optional[list] = None,
        outline_options: Optional[dict] = None,
        cloth_source_tables: Optional[list] = None,
        cloth_check_positions: bool = True,
    ) -> UnityBufferBuildResult:
        ObjBufferHelper.check_and_verify_attributes(obj=obj, d3d11_game_type=d3d11_game_type)

        element_context = ExportUtils.build_obj_element_context(
            d3d11_game_type=d3d11_game_type,
            obj=obj,
        )
        element_vertex_ndarray = ExportUtils.pack_element_vertex_ndarray(
            d3d11_game_type=d3d11_game_type,
            mesh=element_context.mesh,
            original_elementname_data_dict=element_context.original_elementname_data_dict,
            final_elementname_data_dict=element_context.final_elementname_data_dict,
        )

        cloth_records = None
        if cloth_source_tables is not None:
            from ..common.yysls_cloth_map import build_draw_loop_map
            cloth_records = build_draw_loop_map(
                element_context.mesh, cloth_source_tables, check_positions=cloth_check_positions)

        ib, category_buffer_dict, index_loop_id_dict = ExportUtils.build_unity_index_buffers(
            obj=obj,
            mesh=element_context.mesh,
            element_vertex_ndarray=element_vertex_ndarray,
            d3d11_game_type=d3d11_game_type,
            dtype=element_context.total_structured_dtype,
            outline_options=outline_options,
            loop_keys=cloth_records,
        )
        # Export cloth identity in the exact same unique-loop order as the VB.
        # Ordinary games never create or consume this additional category.
        if cloth_records is not None:
            loops = [index_loop_id_dict[i] for i in range(len(index_loop_id_dict))]
            category_buffer_dict["YYSLSClothMap"] = cloth_records[loops].view(numpy.uint8).ravel()
        elif GlobalConfig.logic_name == LogicName.YYSLS:
            from ..common.yysls_cloth_map import export_map
            category_buffer_dict["YYSLSClothMap"] = export_map(
                obj, element_context.mesh, index_loop_id_dict)

        # Resolve ownership while the exact evaluated buffer mesh is still available.
        # Keep legacy standalone callers unchanged when no draw list is supplied.
        # Reordering IB triangles does not change the vertex/loop maps used by keys.
        if drawcall_model_list is not None:
            from .draw_range_utils import DrawRangeUtils
            ib = DrawRangeUtils.align_buffer_ranges(element_context.mesh, ib, drawcall_model_list)

        shape_key_buffer_dict = ExportUtils.build_unity_shape_key_buffer_dict(
            obj=obj,
            d3d11_game_type=d3d11_game_type,
            dtype=element_context.total_structured_dtype,
            index_loop_id_dict=index_loop_id_dict,
            outline_options=outline_options,
            outline_indices=ib,
            base_element_vertex_ndarray=element_vertex_ndarray,
        )

        return UnityBufferBuildResult(
            obj_name=element_context.obj_name,
            dtype=element_context.total_structured_dtype,
            element_vertex_ndarray=element_vertex_ndarray,
            ib=ib,
            category_buffer_dict=category_buffer_dict,
            index_loop_id_dict=index_loop_id_dict,
            shape_key_buffer_dict=shape_key_buffer_dict,
        )

    @staticmethod
    def build_unity_index_buffers(
        obj: bpy.types.Object,
        mesh: bpy.types.Mesh,
        element_vertex_ndarray: numpy.ndarray,
        d3d11_game_type: D3D11GameType,
        dtype: numpy.dtype,
        outline_options: Optional[dict] = None,
        loop_keys: Optional[numpy.ndarray] = None,
    ):
        if (
            GlobalConfig.logic_name == LogicName.CPUSkinning
            and "TANGENT" in d3d11_game_type.OrderedFullElementList
        ):
            return ObjBufferHelper.calc_index_vertex_buffer_cpu_preskinning(
                mesh=mesh,
                element_vertex_ndarray=element_vertex_ndarray,
                d3d11_game_type=d3d11_game_type,
                dtype=dtype,
            )

        return ObjBufferHelper.calc_index_vertex_buffer_unified(
            mesh=mesh,
            element_vertex_ndarray=element_vertex_ndarray,
            d3d11_game_type=d3d11_game_type,
            dtype=dtype,
            obj=obj,
            outline_options=outline_options,
            loop_keys=loop_keys,
        )

    @staticmethod
    def build_unity_shape_key_buffer_dict(
        obj: bpy.types.Object,
        d3d11_game_type: D3D11GameType,
        dtype: numpy.dtype,
        index_loop_id_dict: Optional[dict],
        outline_options: Optional[dict] = None,
        outline_indices: Optional[list] = None,
        base_element_vertex_ndarray: Optional[numpy.ndarray] = None,
    ) -> dict:
        shape_key_buffer_dict = {}

        shapekeyname_mkey_dict = BlueprintExportHelper.get_current_shapekeyname_mkey_dict()
        if len(shapekeyname_mkey_dict.keys()) == 0:
            return shape_key_buffer_dict

        if not obj.data.shape_keys or not obj.data.shape_keys.key_blocks:
            return shape_key_buffer_dict

        shapekey_names = list(shapekeyname_mkey_dict.keys())
        shape_keys = [
            sk for sk in obj.data.shape_keys.key_blocks if sk.name in shapekey_names
        ]
        if not shape_keys:
            return shape_key_buffer_dict

        TimerUtils.Start(f"Processing {len(shape_keys)} ShapeKeys for {obj.name}")
        try:
            if index_loop_id_dict is not None:
                target_count = len(index_loop_id_dict)
                indices_map = numpy.zeros(target_count, dtype=int)
                indices_map[:] = list(index_loop_id_dict.values())
            else:
                target_count = len(obj.data.vertices)
                indices_map = numpy.arange(target_count, dtype=int)

            base_shape_vertex_ndarray = numpy.zeros(target_count, dtype=dtype)
            # A morph buffer keeps only the Position-category streams, so its UV
            # field stays zero-filled.  The base rows of the same exported
            # vertices carry the UVs the game really uses for them, and a
            # UV-reading TANGENT rule has to see those on a morph instead of a
            # degenerate set that leaves it with no direction at all.  The base
            # buffer has one row per loop, so it can only be indexed by loop
            # ids: the CPU pre-skinning path has none (its indices_map is vertex
            # ids, and a mesh with loose vertices has fewer loops than vertices),
            # so the lookup is done where it is consumed instead of up here.

            for shapekey in shape_keys:
                shapekey_name = shapekey.name
                ShapeKeyUtils.reset_shapekey_values(
                    obj,
                    configured_shapekey_names=shapekey_names,
                    current_shapekey_name=shapekey_name,
                )
                shapekey.value = 1.0

                mesh_eval = ObjUtils.get_mesh_evaluate_from_obj(obj=obj)
                needs_blender_tangents = True
                if LogicName.is_zzmi_family(GlobalConfig.logic_name):
                    needs_binormal = any(
                        name.startswith("BINORMAL")
                        for name in d3d11_game_type.OrderedFullElementList
                    )
                    needs_blender_tangents = needs_binormal and bool(mesh_eval.uv_layers)
                if needs_blender_tangents and len(mesh_eval.polygons) > 0:
                    mesh_eval.calc_tangents()

                shape_key_buffer_dict[shapekey_name] = ExportUtils.build_shape_key_buffer_result(
                    name=shapekey_name,
                    base_element_vertex_ndarray=base_shape_vertex_ndarray,
                    mesh=mesh_eval,
                    indices_map=indices_map,
                    d3d11_game_type=d3d11_game_type,
                )
                # Position-category tangent morphs must use the same policy as
                # the base. Keep fixed COLOR/UV outline streams out of this path.
                options = outline_options or {}
                from ..utils import tangent_weld
                # Position-category tangent morphs must reuse the family resolved
                # on the base buffer without touching COLOR.
                if options.get('mode') != 'OFF' and outline_indices is not None:
                    exact = (GlobalConfig.logic_name == LogicName.GIMI
                             and tangent_weld.is_exact_policy(options.get('policy')))
                    if GlobalConfig.logic_name == LogicName.HIMI:
                        from ..utils import himi_tangent
                        if options.get('policy') in (himi_tangent.POLICIES + himi_tangent.SIMPLE_PRESETS):
                            from .outline_utils import game_options_for_shape_key, rebuild_outline_for_options
                            result = shape_key_buffer_dict[shapekey_name]
                            morph_options = game_options_for_shape_key(options, GlobalConfig.logic_name)
                            if base_element_vertex_ndarray is not None:
                                morph_options['uv_source'] = base_element_vertex_ndarray[indices_map]
                            result.element_vertex_ndarray = rebuild_outline_for_options(
                                result.element_vertex_ndarray, outline_indices, GlobalConfig.logic_name, morph_options)
                    elif GlobalConfig.logic_name == LogicName.SRMI:
                        from ..utils import srmi_tangent
                        from .outline_utils import (game_options_for_shape_key,
                                                    rebuild_outline_for_options,
                                                    validate_game_tangent_layout)
                        result = shape_key_buffer_dict[shapekey_name]
                        base_opt = dict(options)
                        if base_opt.get('policy') not in srmi_tangent.POLICIES:
                            base_opt['policy'] = srmi_tangent.POLICY_AUTO
                        base_opt.setdefault('w_mode', srmi_tangent.W_HANDEDNESS)
                        morph_options = game_options_for_shape_key(base_opt, GlobalConfig.logic_name)
                        if base_element_vertex_ndarray is not None:
                            morph_options['uv_source'] = base_element_vertex_ndarray[indices_map]
                        try:
                            validate_game_tangent_layout(
                                result.element_vertex_ndarray.dtype, GlobalConfig.logic_name, morph_options)
                        except ValueError:
                            pass
                        else:
                            result.element_vertex_ndarray = rebuild_outline_for_options(
                                result.element_vertex_ndarray, outline_indices, GlobalConfig.logic_name, morph_options)
                    elif exact:
                        from .outline_utils import exact_options_for_shape_key, rebuild_outline_for_options
                        result = shape_key_buffer_dict[shapekey_name]
                        morph_options = exact_options_for_shape_key(options)
                        result.element_vertex_ndarray = rebuild_outline_for_options(
                            result.element_vertex_ndarray, outline_indices, GlobalConfig.logic_name, morph_options)
        finally:
            ShapeKeyUtils.reset_all_shapekey_values(obj)
            TimerUtils.End(f"Processing {len(shape_keys)} ShapeKeys for {obj.name}")

        return shape_key_buffer_dict

    @staticmethod
    def build_shape_key_buffer_result(
        name: str,
        base_element_vertex_ndarray: numpy.ndarray,
        indices_map: numpy.ndarray,
        d3d11_game_type: D3D11GameType,
        mesh: Optional[bpy.types.Mesh] = None,
    ) -> ShapeKeyBufferBuildResult:
        element_vertex_ndarray = base_element_vertex_ndarray.copy()

        if mesh is None:
            return ShapeKeyBufferBuildResult(
                name=name,
                element_vertex_ndarray=element_vertex_ndarray,
            )

        loop_indices = indices_map
        loop_vertex_indices = None
        target_category = "Position"

        for d3d11_element in d3d11_game_type.D3D11ElementList:
            if d3d11_element.Category != target_category:
                continue

            elem_name = d3d11_element.ElementName
            data = None

            if elem_name == "POSITION":
                if loop_vertex_indices is None:
                    all_loop_vertex_indices = numpy.empty(len(mesh.loops), dtype=int)
                    mesh.loops.foreach_get("vertex_index", all_loop_vertex_indices)
                    loop_vertex_indices = all_loop_vertex_indices[loop_indices]

                data = ObjBufferHelper._parse_position(
                    mesh_vertices=mesh.vertices,
                    mesh_vertices_length=len(mesh.vertices),
                    loop_vertex_indices=loop_vertex_indices,
                    d3d11_element=d3d11_element,
                )
                # YYSLS shape-key position buffers share the vertex POSITION
                # layout, so quantized formats need the same re-encoding here.
                # Checked at the call site so other presets never pay for the
                # extra call.
                if GlobalConfig.logic_name == LogicName.YYSLS:
                    data = ObjBufferHelper._quantize_position_for_export(
                        positions=data,
                        d3d11_element=d3d11_element,
                        d3d11_game_type=d3d11_game_type,
                    )

            elif elem_name == "NORMAL":
                all_normals = ObjBufferHelper._parse_normal(
                    mesh_loops=mesh.loops,
                    mesh_loops_length=len(mesh.loops),
                    d3d11_element=d3d11_element,
                )
                data = all_normals[loop_indices]

            elif elem_name == "TANGENT":
                all_tangents = ObjBufferHelper._parse_tangent(
                    mesh_loops=mesh.loops,
                    mesh_loops_length=len(mesh.loops),
                    d3d11_element=d3d11_element,
                    mesh=mesh,
                )
                data = all_tangents[loop_indices]

            elif elem_name.startswith("BINORMAL"):
                all_binormals = ObjBufferHelper._parse_binormal(
                    mesh_loops=mesh.loops,
                    mesh_loops_length=len(mesh.loops),
                    d3d11_element=d3d11_element,
                )
                data = all_binormals[loop_indices]

            if data is not None:
                element_vertex_ndarray[elem_name] = data

        return ShapeKeyBufferBuildResult(
            name=name,
            element_vertex_ndarray=element_vertex_ndarray,
        )

    @staticmethod
    def build_wwmi_index_buffers(
        mesh: bpy.types.Mesh,
        element_vertex_ndarray: numpy.ndarray,
        dtype: numpy.dtype,
        d3d11_game_type: D3D11GameType,
    ):
        return ObjBufferHelper.calc_index_vertex_buffer_wwmi_v2(
            mesh=mesh,
            element_vertex_ndarray=element_vertex_ndarray,
            dtype=dtype,
            d3d11_game_type=d3d11_game_type,
        )

    @staticmethod
    def build_wwmi_shapekey_payload(obj: bpy.types.Object, index_vertex_id_dict: dict):
        if obj.data.shape_keys is None or len(getattr(obj.data.shape_keys, "key_blocks", [])) == 0:
            return [], [], [], False

        shapekey_offsets, shapekey_vertex_ids, shapekey_vertex_offsets = ShapeKeyUtils.extract_shapekey_data(
            merged_obj=obj,
            index_vertex_id_dict=index_vertex_id_dict,
        )
        return shapekey_offsets, shapekey_vertex_ids, shapekey_vertex_offsets, True

    @staticmethod
    def build_wwmi_shape_key_category_buffer_dict(
        obj: bpy.types.Object,
        unique_first_loop_indices: numpy.ndarray,
        d3d11_game_type: D3D11GameType,
    ) -> dict:
        shape_key_category_buffer_dict = {}
        shapekeyname_mkey_dict = BlueprintExportHelper.get_current_shapekeyname_mkey_dict()
        if len(shapekeyname_mkey_dict.keys()) == 0:
            return shape_key_category_buffer_dict

        if obj.data.shape_keys is None or not getattr(obj.data.shape_keys, "key_blocks", None):
            return shape_key_category_buffer_dict

        shapekey_names = list(shapekeyname_mkey_dict.keys())
        shape_keys = [
            shapekey for shapekey in obj.data.shape_keys.key_blocks
            if shapekey.name in shapekey_names
        ]
        if not shape_keys:
            return shape_key_category_buffer_dict

        try:
            for shapekey in shape_keys:
                ShapeKeyUtils.reset_shapekey_values(
                    obj,
                    configured_shapekey_names=shapekey_names,
                    current_shapekey_name=shapekey.name,
                )
                shapekey.value = 1.0

                mesh_eval = ObjUtils.get_mesh_evaluate_from_obj(obj=obj)
                if len(mesh_eval.polygons) > 0:
                    ExportUtils._calc_tangents_for_export(mesh_eval)

                element_data = ObjBufferHelper.parse_elementname_data_dict(
                    mesh=mesh_eval,
                    d3d11_game_type=d3d11_game_type,
                )
                shape_key_category_buffer_dict[shapekey.name] = {
                    "Position": element_data["POSITION"][unique_first_loop_indices].astype(numpy.float32).reshape(-1),
                }

                vector_parts = []
                for element_name in ("TANGENT", "NORMAL"):
                    if element_name in element_data:
                        vector_parts.append(element_data[element_name][unique_first_loop_indices])
                if vector_parts:
                    shape_key_category_buffer_dict[shapekey.name]["Vector"] = numpy.concatenate(vector_parts, axis=1).reshape(-1)
        finally:
            ShapeKeyUtils.reset_all_shapekey_values(obj)

        return shape_key_category_buffer_dict

    @staticmethod
    def build_wwmi_obj_buffer_result(element_context: ObjElementContext) -> WWMIBufferBuildResult:
        element_vertex_ndarray = element_context.element_vertex_ndarray
        if element_vertex_ndarray is None:
            element_vertex_ndarray = ExportUtils.pack_element_vertex_ndarray(
                d3d11_game_type=element_context.d3d11_game_type,
                mesh=element_context.mesh,
                original_elementname_data_dict=element_context.original_elementname_data_dict,
                final_elementname_data_dict=element_context.final_elementname_data_dict,
            )

        ib, category_buffer_dict, index_vertex_id_dict, unique_element_vertex_ndarray, unique_first_loop_indices = ExportUtils.build_wwmi_index_buffers(
            mesh=element_context.mesh,
            element_vertex_ndarray=element_vertex_ndarray,
            dtype=element_context.total_structured_dtype,
            d3d11_game_type=element_context.d3d11_game_type,
        )
        shapekey_offsets, shapekey_vertex_ids, shapekey_vertex_offsets, export_shapekey = ExportUtils.build_wwmi_shapekey_payload(
            obj=element_context.obj,
            index_vertex_id_dict=index_vertex_id_dict,
        )
        shapekey_category_buffer_dict = ExportUtils.build_wwmi_shape_key_category_buffer_dict(
            obj=element_context.obj,
            unique_first_loop_indices=unique_first_loop_indices,
            d3d11_game_type=element_context.d3d11_game_type,
        )

        return WWMIBufferBuildResult(
            obj=element_context.obj,
            mesh=element_context.mesh,
            d3d11_game_type=element_context.d3d11_game_type,
            obj_name=element_context.obj_name,
            dtype=element_context.total_structured_dtype,
            element_vertex_ndarray=element_vertex_ndarray,
            ib=ib,
            category_buffer_dict=category_buffer_dict,
            index_vertex_id_dict=index_vertex_id_dict,
            shapekey_offsets=shapekey_offsets,
            shapekey_vertex_ids=shapekey_vertex_ids,
            shapekey_vertex_offsets=shapekey_vertex_offsets,
            export_shapekey=export_shapekey,
            unique_element_vertex_ndarray=unique_element_vertex_ndarray,
            unique_first_loop_indices=unique_first_loop_indices,
            shapekey_position_buffer_dict={
                name: category_buffers["Position"]
                for name, category_buffers in shapekey_category_buffer_dict.items()
                if "Position" in category_buffers
            },
            shapekey_vector_buffer_dict={
                name: category_buffers["Vector"]
                for name, category_buffers in shapekey_category_buffer_dict.items()
                if "Vector" in category_buffers
            },
        )

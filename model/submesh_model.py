from dataclasses import dataclass, field
from .draw_call_model import DrawCallModel

from ..utils.export_utils import ExportUtils
from ..utils.mesh_mirror_utils import MeshMirrorUtils
from ..utils.obj_utils import ObjUtils
from ..utils.shapekey_utils import ShapeKeyUtils
from ..utils.collection_utils import CollectionUtils
from ..utils.json_utils import JsonUtils
from ..utils.zzmi_tangent_utils import ZZMITangentUtils
from ..common.global_config import LogicName
from ..common.global_config import GlobalConfig
from ..common.d3d11_gametype import D3D11GameType
from ..common.m_export_vertex_attributes import run_collectors, run_preprocessors
from ..common.obj_buffer_helper import ObjBufferHelper
from ..workspace.mmt_workspace import MMTWorkSpace
from ..workspace.submesh_json import SubmeshJson


import bpy
import math
import os


@dataclass
class SubMeshModel:
    # This attribute must be filled in at initialization
    drawcall_model_list:list[DrawCallModel] = field(default_factory=list)
    # Immutable-by-convention snapshot from the selected Generate Mod node.
    outline_options: dict = field(default_factory=dict, repr=False)
    # Position-only animation frames reuse the cloth policy of the base VB.
    cloth_check_positions: bool = True

    # These attributes are computed in post_init
    match_draw_ib:str = field(init=False, default="")
    match_first_index:int = field(init=False, default=-1)
    match_index_count:int = field(init=False, default=-1)
    match_cs:str = field(init=False, default="")
    match_uav_bytes:int = field(init=False, default=0)
    submesh_name:str = field(init=False, default="")

    # These attributes result from merging the objs and computing ib and vb
    vertex_count:int = field(init=False, default=0)
    index_count:int = field(init=False, default=0)

    # Pick the data type directory from the workspace's Import.json, then take d3d11GameType from the matching SubmeshJson
    d3d11_game_type:D3D11GameType = field(init=False,repr=False,default=None)

    # Used for file name generation (after aliases are applied).
    # Defaults to submesh_name; when the user sets an alias on the Custom Submesh Name node,
    # DrawIBModel.apply_alias_dict() updates it to "{lod_prefix}.{alias}" before export.
    display_str:str = field(init=False, default="")

    # Blueprint "Skip Draw" state, folded from the draw calls of this Submesh.
    # The INI works per Submesh, so one marked object hides the whole Submesh;
    # the owner lists keep the export warning and the INI comment accurate.
    skip_draw:bool = field(init=False, default=False)
    skip_draw_owner_list:list = field(init=False,repr=False,default_factory=list)
    skip_draw_unmarked_owner_list:list = field(init=False,repr=False,default_factory=list)

    ib:list = field(init=False,repr=False,default_factory=list)
    category_buffer_dict:dict = field(init=False,repr=False,default_factory=dict)
    index_vertex_id_dict:dict = field(init=False,repr=False,default_factory=dict)
    shape_key_buffer_dict:dict = field(init=False,repr=False,default_factory=dict)
    # Per-vertex attributes captured while the temporary export mesh still
    # existed. The keys are the collector names, so two features never
    # overwrite each other's data.
    export_vertex_attribute_dict:dict = field(init=False,repr=False,default_factory=dict)
    ntemi_bone_palette:list = field(init=False,repr=False,default_factory=list)

    def __post_init__(self):

        # Every DrawCallModel in the list shares the same draw_ib, first_index and index_count, so just take the first one
        if len(self.drawcall_model_list) > 0:
            first_model = self.drawcall_model_list[0]
            self.match_draw_ib = first_model.match_draw_ib
            # In the new format match_index_count can be an empty string -> set 0 first; WorkSpaceModel corrects it later
            try:
                self.match_first_index = int(first_model.match_first_index) if first_model.match_first_index else -1
            except (ValueError, TypeError):
                self.match_first_index = -1
            try:
                self.match_index_count = int(first_model.match_index_count) if first_model.match_index_count else -1
            except (ValueError, TypeError):
                self.match_index_count = -1
            self.submesh_name = first_model.get_submesh_name()
        
        # display_str defaults to submesh_name; apply_alias_dict can override it before export
        self.display_str = self.submesh_name

        # Fold the blueprint "Skip Draw" flags into the one state the INI can
        # express. This runs before calc_buffer() so the state is available to
        # every later reader, including the buffer export.
        from ..common.skip_draw import aggregate_skip_draw
        self.skip_draw, self.skip_draw_owner_list, self.skip_draw_unmarked_owner_list = aggregate_skip_draw(
            self.drawcall_model_list
        )

        self.calc_buffer()

    def fix_indices_from_workspace(self, workspace_model):
        '''
        Fix match_index_count and match_first_index using WorkSpaceModel for
        new-format names (submesh_name like "LOD0.94517393-0"), where values
        start at -1 and are parsed from WorkSpaceModel's legacy folder name.
        Old-format names already carry correct values, so never overwritten.
        '''
        from ..workspace.mmt_workspace import WorkSpaceModel

        # If match_index_count is already >= 0, this is an old-format name that needs no fix
        if self.match_index_count >= 0 and self.match_first_index >= 0:
            return

        if not self.submesh_name or not self.match_draw_ib:
            return

        # Try to parse submesh_name
        parsed = workspace_model.parse_new_format_name(self.submesh_name)
        if parsed is None:
            return

        # Get the true values from WorkSpaceModel
        _, ic, fi = workspace_model.resolve_component_info(
            parsed["lod"], parsed["draw_ib"], parsed["component"]
        )
        if ic > 0 or fi >= 0:
            self.match_index_count = ic
            self.match_first_index = fi

    def calc_buffer(self):
        # Process each obj through its own temporary object so the original ones stay untouched

        submesh_json_path = MMTWorkSpace.check_and_get_submesh_json_path(self.submesh_name)
        submesh_json = SubmeshJson(submesh_json_path)
        if GlobalConfig.logic_name == LogicName.APMI:
            # CPU components sharing an IB can have different original VB0s.
            self.apmi_draw = submesh_json.JsonDict.get("APMIDraw", {})
            self.apmi_vb0 = submesh_json.JsonDict.get("VertexLimitVB", "")
            self.apmi_vb1 = submesh_json.CategoryHash.get("Texcoord", "")
        self.match_cs = submesh_json.MatchCS
        self.match_uav_bytes = submesh_json.MatchUAVBytes
        self.d3d11_game_type = D3D11GameType.from_submesh_json_dict(
            submesh_json.JsonDict, submesh_json_path
        )
        # Layout failures must occur before any temporary source copies exist.
        # Other presets and legacy policies keep their previous validation path.
        from ..utils import tangent_weld
        game_policy = None
        if GlobalConfig.logic_name in (LogicName.HIMI, LogicName.SRMI):
            # The HI3 and HSR rules read NORMAL and the first UV set as well,
            # so a row that owns TANGENT validates its own stricter layout and
            # never depends on the blueprint-level outline target.
            from ..utils import himi_tangent, srmi_tangent
            game_module = himi_tangent if GlobalConfig.logic_name == LogicName.HIMI else srmi_tangent
            if self.outline_options.get('policy') in game_module.POLICIES:
                game_policy = game_module
        if game_policy is not None:
            from ..utils.outline_utils import validate_game_tangent_layout
            validate_game_tangent_layout(self.d3d11_game_type.get_total_structured_dtype(), GlobalConfig.logic_name, self.outline_options)
        elif (tangent_weld.is_exact_policy(self.outline_options.get('policy'))
                and GlobalConfig.logic_name == LogicName.GIMI):
            # The verified per-Submesh rebuild validates its own stricter layout.
            from ..utils.outline_utils import validate_exact_layout
            validate_exact_layout(self.d3d11_game_type.get_total_structured_dtype(), GlobalConfig.logic_name, self.outline_options)
        elif self.outline_options.get('mode') == 'MODERN' and GlobalConfig.logic_name in (LogicName.GIMI, LogicName.SRMI, LogicName.HIMI, LogicName.ZZMI):
            from ..utils.outline_utils import validate_outline_layout
            validate_outline_layout(self.d3d11_game_type.get_total_structured_dtype(), GlobalConfig.logic_name, self.outline_options)
        
        index_offset = 0
        next_zzmi_quad_id = 1
        submesh_temp_obj_list = []
        temp_collection_list = []
        for owner, draw_call_model in enumerate(self.drawcall_model_list, start=1):
            # Fetch the original obj
            source_obj = ObjUtils.get_obj_by_name(draw_call_model.obj_name)

            temp_collection = CollectionUtils.create_new_collection("TEMP_SUBMESH_COLLECTION_" + self.submesh_name)
            bpy.context.scene.collection.children.link(temp_collection)
            temp_collection_list.append(temp_collection)


            # Create a new obj
            temp_obj = ObjUtils.copy_object(
                context=bpy.context,
                obj=source_obj,
                name=source_obj.name + "_temp",
                collection= temp_collection
            )
            ShapeKeyUtils.reset_all_shapekey_values(temp_obj)

            from ..common.interaction.collector import stage_source_groups
            stage_source_groups(source_obj, temp_obj)

            self._normalize_temp_obj_for_export(temp_obj)

            # Restore the optional import mirror before the existing game-space
            # rotation and scale are applied.  The source object stays untouched
            # because this object is deleted after buffer generation.
            if MeshMirrorUtils.restore_export_mirror(temp_obj):
                print("SubMeshModel: restored the workflow mirror for " + temp_obj.name)

            self._apply_export_rotation_for_logic(temp_obj)

            # Tag quad faces before triangulation so ZZMI MikkTSpace tangents
            # can reconstruct exact pre-triangulation quads after joining.
            if LogicName.is_zzmi_family(GlobalConfig.logic_name):
                next_zzmi_quad_id = ZZMITangentUtils.tag_quad_faces_before_triangulation(
                    temp_obj.data,
                    start_quad_id=next_zzmi_quad_id,
                )

            # Triangulate the obj
            ObjUtils.triangulate_object(bpy.context, temp_obj)

            # Keep polygon ownership through the join and evaluated mesh.
            # Disconnected upper/lower faces must remain under the same key.
            from ..utils.draw_range_utils import DrawRangeUtils
            DrawRangeUtils.tag_object(temp_obj, owner)

            # Compute the extra attributes; the loop holds references, so modifying them in place is enough
            draw_call_model.vertex_count = len(temp_obj.data.vertices)
            # After triangulation each face has exactly 3 indices, so *3 is safe
            # This is why the triangulation step above is mandatory, otherwise errors are likely
            draw_call_model.index_count = len(temp_obj.data.polygons) * 3
            draw_call_model.index_offset = index_offset

            index_offset += draw_call_model.index_count

            # Accumulate here so the values can be reused directly
            # if everything is merged up to the DrawIB level later
            self.vertex_count += draw_call_model.vertex_count
            self.index_count += draw_call_model.index_count

            # Collect the temp objects in the list for the merge that follows
            submesh_temp_obj_list.append(temp_obj)

        # Merge the objs next; merging cuts the number of IB and VB computations, saving much time on batch exports
        # Make sure the first one is selected, otherwise join_objects will fail
        if submesh_temp_obj_list:
            # Deselect all objects
            bpy.ops.object.select_all(action='DESELECT')

            # Select the first object and set it as the active object
            target_active = submesh_temp_obj_list[0]
            target_active.select_set(True)
            bpy.context.view_layer.objects.active = target_active

        # Keep each draw's original reference table across Blender's join.
        # Independent replacements may use a different vertex ID space.
        cloth_source_tables = None
        if GlobalConfig.logic_name == LogicName.YYSLS:
            from ..common.yysls_cloth_map import read_draw_source_table
            cloth_source_tables = [
                read_draw_source_table(obj, draw)
                for obj, draw in zip(submesh_temp_obj_list, self.drawcall_model_list)
            ]

        # Merge the objects
        ObjUtils.join_objects(bpy.context, submesh_temp_obj_list)
        
        # The merge lands on the first obj, so grab that obj directly
        submesh_merged_obj = submesh_temp_obj_list[0]

        # Rename it to the expected name for the steps that follow
        merged_obj_name = "TEMP_SUBMESH_MERGED_" + self.submesh_name
        ObjUtils.rename_object(submesh_merged_obj, merged_obj_name)

        # Check and verify that no attributes are missing
        ObjBufferHelper.check_and_verify_attributes(obj=submesh_merged_obj, d3d11_game_type=self.d3d11_game_type)

        # 3b. Let the features prepare the mesh before the buffers are
        # built.  A helper vertex group has to be removed here, because
        # the exporter reads every remaining group as a skin weight.
        from ..common.interaction.collector import CONTROL_GROUP_PREFIX
        had_control_groups = any(group.name.startswith(CONTROL_GROUP_PREFIX)
                                 for group in submesh_merged_obj.vertex_groups)
        run_preprocessors(submesh_merged_obj)
        if had_control_groups:
            # Normalize skin weights only after helper weights were sampled
            # and removed. A locked active helper of weight one would make
            # Blender's Normalize All clear the real bone weights to zero.
            self._normalize_temp_obj_for_export(submesh_merged_obj)

        obj_buffer_result = ExportUtils.build_unity_obj_buffer_result(
            obj=submesh_merged_obj,
            d3d11_game_type=self.d3d11_game_type,
            drawcall_model_list=self.drawcall_model_list,
            outline_options=self.outline_options,
            cloth_source_tables=cloth_source_tables,
            cloth_check_positions=self.cloth_check_positions,
        )
        # Final ranges are derived from the evaluated IB, including generated faces.
        # Do not reuse pre-merge counts when a modifier changes topology or order.
        self.index_count = len(obj_buffer_result.ib)
        self.ib = obj_buffer_result.ib
        self.category_buffer_dict = obj_buffer_result.category_buffer_dict
        self.index_vertex_id_dict = obj_buffer_result.index_loop_id_dict
        self.shape_key_buffer_dict = obj_buffer_result.shape_key_buffer_dict

        if GlobalConfig.logic_name == LogicName.NTEMI:
            # The palette holds the numbered bone groups.  A group that is
            # not a bone must not break the export, but it also must not
            # shift the palette, because the blend indices refer to the
            # position inside the palette.
            bone_palette = []
            for vertex_group in submesh_merged_obj.vertex_groups:
                if vertex_group.name.isdigit():
                    bone_palette.append(int(vertex_group.name))
                else:
                    print("SubMeshModel: the vertex group '" + vertex_group.name
                          + "' is not a numbered bone group and is left out of the"
                          + " NTEMI bone palette. If it stays on the mesh it is read as a"
                          + " skin weight, and the bone indices of the whole mesh shift.")
            self.ntemi_bone_palette = bone_palette

        # 4b. Let the features that need per-vertex data read it now: the
        # temporary merged mesh is deleted in the next step, and the
        # exported vertex order only exists together with this mesh.
        run_collectors(submesh_merged_obj, self)

        # 5. Once the computation is done, delete the temporary obj
        bpy.data.objects.remove(submesh_merged_obj, do_unlink=True)

        # Also delete the temporary collections created earlier
        for temp_collection in temp_collection_list:
            if temp_collection.name in bpy.data.collections:
                if temp_collection.name in bpy.context.scene.collection.children:
                    bpy.context.scene.collection.children.unlink(temp_collection)
                bpy.data.collections.remove(temp_collection)

        print("SubMeshModel: " + self.submesh_name + " computation finished, temp objects deleted")

    def _normalize_temp_obj_for_export(self, temp_obj: bpy.types.Object):
        from ..common.interaction.collector import CONTROL_GROUP_PREFIX
        if any(group.name.startswith(CONTROL_GROUP_PREFIX) for group in temp_obj.vertex_groups):
            # Helper weights are independent of the rig and must never
            # enter Blender's skin-weight normalization. Defer until the
            # merged-mesh preprocessor has extracted their weight fields.
            return
        if self.d3d11_game_type is None:
            return

        if "Blend" not in self.d3d11_game_type.OrderedCategoryNameList:
            return

        # Missing groups may have been filled with empty groups.  A component
        # whose vertices already sum to one (including a single full-weight
        # group) needs no adjustment, and Normalize All can fail for locked
        # groups even though the data is valid.
        if ObjUtils.are_vertex_weights_normalized(temp_obj):
            return

        if ObjUtils.is_all_vertex_groups_locked(temp_obj):
            return

        ObjUtils.normalize_all(temp_obj)

    def _apply_export_rotation_for_logic(self, temp_obj: bpy.types.Object):
        if (GlobalConfig.logic_name == LogicName.SRMI
            or GlobalConfig.logic_name == LogicName.GIMI
            or GlobalConfig.logic_name == LogicName.HIMI
            or GlobalConfig.logic_name == LogicName.APMI
            or GlobalConfig.logic_name == LogicName.GF2
            or GlobalConfig.logic_name == LogicName.YYSLS
            or GlobalConfig.logic_name == LogicName.IdentityV):
            # Unity games whose dumped vertex buffers are Y-up: Blender is
            # Z-up, so the exported mod must be rotated back into game space.
            # GF2 belongs here for the same reason GIMI/HIMI do.
            ObjUtils.select_obj(temp_obj)
            temp_obj.rotation_euler[0] = math.radians(-90)
            temp_obj.rotation_euler[1] = 0
            temp_obj.rotation_euler[2] = 0
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
        
        elif GlobalConfig.logic_name == LogicName.NTEMI or GlobalConfig.logic_name == LogicName.SnowBreak:
            # NTEMI/SnowBreak import: Z rotate 180°, scale 0.01 → reverse: scale 100, Z rotate ±180°
            ObjUtils.select_obj(temp_obj)
            temp_obj.scale = (100.0, 100.0, 100.0)
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            temp_obj.rotation_euler[0] = 0
            temp_obj.rotation_euler[1] = 0
            temp_obj.rotation_euler[2] = math.radians(180)
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)

        elif (GlobalConfig.logic_name == LogicName.EFMI
              or GlobalConfig.logic_name == LogicName.Naraka
              or GlobalConfig.logic_name == LogicName.PGR):
            # PGR dumps its Position data in Z-up model space, exactly like
            # Naraka, so the import never rotated it and the export must not
            # rotate it back either; only the object transform is baked in.
            ObjUtils.select_obj(temp_obj)
            temp_obj.rotation_euler[0] = 0
            temp_obj.rotation_euler[1] = 0
            temp_obj.rotation_euler[2] = 0
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

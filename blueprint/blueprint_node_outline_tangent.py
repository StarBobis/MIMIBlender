"""Unified, simplified blueprint node for Submesh outline & TANGENT recalculation."""

import bpy

from ..common.global_config import GlobalConfig, LogicName
from ..i18n.i18n import I18nOperator, tr, translatable
from . import outline_tangent_policy as policy
from .blueprint_node_base import MIMINodeBase


def _gimi_mode_items(self, context):
    return [
        (policy.GIMI_BODY, tr("Body"),
         tr("Force-recalculate TANGENT outline normals using the body preset")),
        (policy.GIMI_HAIR, tr("Hair"),
         tr("Force-recalculate TANGENT outline normals using the hair preset")),
    ]


def _himi_mode_items(self, context):
    return [
        (policy.HIMI_2_0, tr("HI3 2.0 (TANGENT + COLOR)"),
         tr("Write Unity split real tangents to TANGENT and source-polygon smooth outline normals to COLOR.rgb (preserves Alpha)")),
        (policy.HIMI_1_0, tr("HI3 1.0 (TANGENT)"),
         tr("Write smooth outline normals to TANGENT and leave COLOR untouched")),
        (policy.HIMI_2_0_TANGENT_ONLY, tr("HI3 2.0 (TANGENT Only)"),
         tr("Write Unity split real tangents to TANGENT and leave COLOR untouched")),
    ]


def _find_recalc_node(tree_name, node_name, context):
    from .blueprint_export_helper import BlueprintExportHelper

    tree = bpy.data.node_groups.get(tree_name) if tree_name else None
    tree = tree or BlueprintExportHelper.get_current_blueprint_tree(context=context)
    if tree is None or not node_name:
        return None
    node = tree.nodes.get(node_name)
    if node is None or getattr(node, "bl_idname", "") != policy.NODE_ID:
        return None
    return node


def _populate_missing_submesh_rows(node, default_enabled=True):
    from .blueprint_export_helper import BlueprintExportHelper

    existing = {str(row.submesh_name) for row in node.rows}
    added = 0
    for submesh_name in BlueprintExportHelper.get_tree_submesh_names(tree=node.id_data):
        if submesh_name in existing:
            continue
        row = node.rows.add()
        row.enabled = bool(default_enabled)
        row.submesh_name = submesh_name
        row.gimi_mode = policy.part_for_names([submesh_name])
        row.himi_mode = policy.HIMI_2_0
        added += 1
    if len(node.rows):
        node.row_index = min(node.row_index, len(node.rows) - 1)
    return added


class MIMIOutlineTangentRow(bpy.types.PropertyGroup):
    """One Submesh entry inside the Outline & TANGENT Recalc node."""

    enabled: bpy.props.BoolProperty(name=tr("Recalculate"), default=True) # type: ignore
    submesh_name: bpy.props.StringProperty(name=tr("Submesh"), default="") # type: ignore
    gimi_mode: bpy.props.EnumProperty(name=tr("Mode"), items=_gimi_mode_items) # type: ignore
    himi_mode: bpy.props.EnumProperty(name=tr("Mode"), items=_himi_mode_items) # type: ignore


class MIMI_UL_OutlineTangentRows(bpy.types.UIList):
    """Compact Submesh checklist row with inline mode dropdown."""

    bl_idname = "MIMI_UL_OutlineTangentRows"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            row.prop(item, "enabled", text="")
            row.prop(item, "submesh_name", text="", emboss=False)
            if GlobalConfig.logic_name == LogicName.HIMI:
                row.prop(item, "himi_mode", text="")
            elif GlobalConfig.logic_name == LogicName.GIMI:
                row.prop(item, "gimi_mode", text="")
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.prop(item, "enabled", text="")


class MIMI_OT_OutlineTangentAddRow(I18nOperator):
    """Add one empty Submesh row."""

    bl_idname = "mimi.outline_tangent_add_row"
    bl_label = "Add Row"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        row = node.rows.add()
        row.enabled = True
        row.gimi_mode = policy.GIMI_BODY
        row.himi_mode = policy.HIMI_2_0
        node.row_index = len(node.rows) - 1
        return {'FINISHED'}


class MIMI_OT_OutlineTangentRemoveRow(I18nOperator):
    """Remove the selected Submesh row."""

    bl_idname = "mimi.outline_tangent_remove_row"
    bl_label = "Remove Row"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None or not 0 <= node.row_index < len(node.rows):
            return {'CANCELLED'}
        node.rows.remove(node.row_index)
        node.row_index = min(node.row_index, max(0, len(node.rows) - 1))
        return {'FINISHED'}


class MIMI_OT_OutlineTangentClearRows(I18nOperator):
    """Clear every Submesh row of this node."""

    bl_idname = "mimi.outline_tangent_clear_rows"
    bl_label = "Clear Rows"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        node.rows.clear()
        node.row_index = 0
        return {'FINISHED'}


class MIMI_OT_OutlineTangentFillRows(I18nOperator):
    """Load every Submesh from the current blueprint tree into the list."""

    bl_idname = "mimi.outline_tangent_fill_rows"
    bl_label = "Load All Submeshes"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        added = _populate_missing_submesh_rows(node, default_enabled=True)
        self.report({'INFO'}, tr("Added {count} Submesh row(s)").format(count=added))
        return {'FINISHED'}


class MIMI_OT_OutlineTangentSelectAll(I18nOperator):
    """Check or uncheck all Submesh rows in this node."""

    bl_idname = "mimi.outline_tangent_select_all"
    bl_label = "Select All"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore
    select: bpy.props.BoolProperty(default=True) # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        if self.select and len(node.rows) == 0:
            _populate_missing_submesh_rows(node, default_enabled=True)
        for row in node.rows:
            row.enabled = bool(self.select)
        return {'FINISHED'}


class MIMI_OT_OutlineTangentBatchMode(I18nOperator):
    """Apply one mode preset to every checked Submesh row."""

    bl_idname = "mimi.outline_tangent_batch_mode"
    bl_label = "Apply Mode to Checked"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore
    mode: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_recalc_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        changed = 0
        for row in node.rows:
            if not row.enabled:
                continue
            if self.mode in policy.GIMI_MODES:
                row.gimi_mode = self.mode
                changed += 1
            elif self.mode in policy.HIMI_MODES:
                row.himi_mode = self.mode
                changed += 1
        self.report({'INFO'}, tr("Updated {count} checked Submesh row(s)").format(count=changed))
        return {'FINISHED'}


def _set_op_target(op, node):
    op.tree_name = node.id_data.name if node.id_data else ""
    op.node_name = node.name


@translatable
class MIMINode_Outline_Tangent_Recalc(MIMINodeBase):
    """Simplified node to batch-select Submeshes and assign outline/TANGENT presets."""

    bl_idname = policy.NODE_ID
    bl_label = "Outline & TANGENT Recalc"
    bl_icon = 'NORMALS_VERTEX'
    bl_width_min = 380

    enabled: bpy.props.BoolProperty(
        name=tr("Enable Outline & TANGENT Recalculation"),
        default=True,
    ) # type: ignore
    rows: bpy.props.CollectionProperty(type=MIMIOutlineTangentRow) # type: ignore
    row_index: bpy.props.IntProperty(default=0, min=0) # type: ignore

    def init(self, context):
        self.label = self.default_title()
        self.width = 400

    def width_texts(self):
        return [self.label]

    def draw_buttons(self, context, layout):
        from .blueprint_export_helper import BlueprintExportHelper

        preset = GlobalConfig.logic_name
        if preset == LogicName.SRMI:
            layout.label(text=tr("SRMI exports with built-in automatic TANGENT calculation; no node needed"), icon='INFO')
            return
        if LogicName.is_zzmi_family(preset):
            layout.label(text=tr("ZZMI exports with built-in MikkTSpace TANGENT; use the panel button for TEXCOORD1"), icon='INFO')
            return
        if preset not in (LogicName.GIMI, LogicName.HIMI, LogicName.WWMI):
            layout.label(text=tr("This node only applies to GIMI, HIMI, and WWMI presets"), icon='ERROR')
            return

        layout.prop(self, "enabled", text=tr("Enable Outline & TANGENT Recalculation"))
        col = layout.column()
        col.enabled = self.enabled

        box = col.box()
        top = box.row(align=True)
        fill = top.operator(MIMI_OT_OutlineTangentFillRows.bl_idname,
                            text=tr("Load All Submeshes"), icon='FILE_REFRESH')
        _set_op_target(fill, self)
        sel_all = top.operator(MIMI_OT_OutlineTangentSelectAll.bl_idname,
                               text=tr("Select All"), icon='CHECKBOX_HLT')
        _set_op_target(sel_all, self)
        sel_all.select = True
        desel = top.operator(MIMI_OT_OutlineTangentSelectAll.bl_idname,
                             text=tr("Deselect All"), icon='CHECKBOX_DEHLT')
        _set_op_target(desel, self)
        desel.select = False

        if preset in (LogicName.GIMI, LogicName.HIMI):
            batch = box.row(align=True)
            batch.label(text=tr("Set Checked:"))
            if preset == LogicName.GIMI:
                for mode_id, label in ((policy.GIMI_BODY, tr("Body")),
                                       (policy.GIMI_HAIR, tr("Hair"))):
                    op = batch.operator(MIMI_OT_OutlineTangentBatchMode.bl_idname, text=label)
                    _set_op_target(op, self)
                    op.mode = mode_id
            else:
                for mode_id, label in ((policy.HIMI_1_0, tr("1.0")),
                                       (policy.HIMI_2_0, tr("2.0 (T+C)")),
                                       (policy.HIMI_2_0_TANGENT_ONLY, tr("2.0 TANGENT Only"))):
                    op = batch.operator(MIMI_OT_OutlineTangentBatchMode.bl_idname, text=label)
                    _set_op_target(op, self)
                    op.mode = mode_id
        else:
            box.label(
                text=tr("Checked Submeshes recalculate WWMI COLOR1 octahedral smooth outline normals (uncheck eyes)"),
                icon='INFO',
            )

        list_row = box.row()
        list_row.template_list(MIMI_UL_OutlineTangentRows.bl_idname, "", self, "rows", self, "row_index", rows=5)
        side = list_row.column(align=True)
        add = side.operator(MIMI_OT_OutlineTangentAddRow.bl_idname, text="", icon='ADD')
        _set_op_target(add, self)
        rem = side.operator(MIMI_OT_OutlineTangentRemoveRow.bl_idname, text="", icon='REMOVE')
        _set_op_target(rem, self)
        clr = side.operator(MIMI_OT_OutlineTangentClearRows.bl_idname, text="", icon='TRASH')
        _set_op_target(clr, self)

        entry = self.rows[self.row_index] if 0 <= self.row_index < len(self.rows) else None
        if entry is not None:
            tree = self.id_data if getattr(self.id_data, "bl_idname", "") == 'MIMIBlueprintTreeType' else None
            if tree is not None:
                box.prop_search(entry, "submesh_name", tree, "ssmt_submesh_items",
                                text=tr("Submesh"), icon='OUTLINER_COLLECTION')
                if (entry.submesh_name
                        and entry.submesh_name not in BlueprintExportHelper.get_tree_submesh_names(tree=tree)):
                    box.label(text=tr("This Submesh is not in the current Submesh list"), icon='ERROR')
            else:
                box.prop(entry, "submesh_name", text=tr("Submesh"))
        else:
            box.label(text=tr("Click Load All Submeshes to configure Submesh recalculation"), icon='INFO')


def register():
    for cls in (
        MIMIOutlineTangentRow,
        MIMI_UL_OutlineTangentRows,
        MIMI_OT_OutlineTangentAddRow,
        MIMI_OT_OutlineTangentRemoveRow,
        MIMI_OT_OutlineTangentClearRows,
        MIMI_OT_OutlineTangentFillRows,
        MIMI_OT_OutlineTangentSelectAll,
        MIMI_OT_OutlineTangentBatchMode,
        MIMINode_Outline_Tangent_Recalc,
    ):
        bpy.utils.register_class(cls)


def unregister():
    for cls in (
        MIMINode_Outline_Tangent_Recalc,
        MIMI_OT_OutlineTangentBatchMode,
        MIMI_OT_OutlineTangentSelectAll,
        MIMI_OT_OutlineTangentFillRows,
        MIMI_OT_OutlineTangentClearRows,
        MIMI_OT_OutlineTangentRemoveRow,
        MIMI_OT_OutlineTangentAddRow,
        MIMI_UL_OutlineTangentRows,
        MIMIOutlineTangentRow,
    ):
        bpy.utils.unregister_class(cls)

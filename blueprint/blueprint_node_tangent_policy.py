"""Blueprint nodes that set the TANGENT policy of every HIMI and SRMI Submesh.

The nodes have no sockets: the object routes of the blueprint keep owning the
drawing, and a node only declares which measured TANGENT rule each Submesh
exports with.  They exist because the rule belongs to the individual mesh: on
Honkai Impact 3rd one costume asset stores a real tangent while another stores
a borrowed outline normal in the same slot, and on Honkai: Star Rail the weight
mode of the welded smooth normal is a property of the mesh object.  A single
blueprint-level switch cannot express that.

The default view is one dropdown per Submesh - measure, keep, always rebuild,
or pin one measured rule - because that is all an ordinary export needs.
Everything else sits behind the advanced panel and stays collapsed until it is
opened.

The measurement decides what the data supports and the node shows what it
decided; the rule a user picks decides which of the safe behaviours the Submesh
follows.  A rule that does not reproduce the imported channel never replaces it
unless the user asks for that explicitly.

Every string that reaches the UI goes through ``tr()`` so the node follows the
selected language; the measurement dump stored on a row is numbers and rule ids
only, so it needs no translation.
"""

import bpy

from ..common.global_config import GlobalConfig, LogicName
from ..i18n.i18n import I18nOperator, tr, translatable
from . import tangent_policy as policy
from .blueprint_node_base import MIMINodeBase


def _himi_policy_items(self, context):
    # A dynamic items callback keeps the dropdown in the active language.
    # Callback based enum lists persist an integer index; keep the item order
    # stable or old rows would silently change their meaning.  The first entry
    # is the default a new row starts with, because a callback based list only
    # allows an integer default.
    return [
        ("AUTO", tr("Measure And Keep Unless Reproduced"),
         tr("Rebuild only when a measured rule reproduces the imported channel")),
        (policy.POLICY_INHERIT, tr("Use Blueprint Setting"),
         tr("Keep whatever the Generate Mod node does for this Submesh")),
        ("KEEP", tr("Keep Imported Channel"),
         tr("Write nothing; the imported TANGENT bytes are exported unchanged")),
        ("REBUILD", tr("Always Rebuild"),
         tr("Write the best measured rule, or the default rule when nothing was measured")),
        ("PART2", tr("Part 2 Generator"),
         tr("The measured newer pipeline: angle times UV area over the (position, uv) weld")),
        ("LEGACY", tr("Legacy Generator"),
         tr("The measured older pipeline: unweighted, per vertex, no weld")),
        ("SMOOTH_STORED", tr("Stored-Normal Average (Approximation)"),
         tr("Average of the distinct NORMAL values of a position group; for a borrowed slot")),
        ("SMOOTH_FACE", tr("Welded Face Normal (Approximation)"),
         tr("Angle weighted weld of the face normals; for a borrowed slot")),
    ]


def _srmi_policy_items(self, context):
    # See the HIMI callback for why the order matters.
    return [
        ("AUTO", tr("Measure And Keep Unless Reproduced"),
         tr("Rebuild only when a measured rule reproduces the imported channel")),
        (policy.POLICY_INHERIT, tr("Use Blueprint Setting"),
         tr("Keep whatever the Generate Mod node does for this Submesh")),
        ("KEEP", tr("Keep Imported Channel"),
         tr("Write nothing; the imported TANGENT bytes are exported unchanged")),
        ("REBUILD", tr("Always Rebuild"),
         tr("Write the best measured rule, or the default rule when nothing was measured")),
        ("ANGLE", tr("Corner Angle"),
         tr("Bitwise position weld weighted by the corner angle")),
        ("ONE", tr("Equal Weights"),
         tr("Bitwise position weld with one weight per incident triangle")),
        ("ANGLE_AREA", tr("Angle Times Area"),
         tr("Bitwise position weld weighted by corner angle times triangle area")),
        ("UV_TANGENT", tr("UV Tangent"),
         tr("Per-corner UV derivative tangent, angle weighted, orthogonalised to the normal")),
        ("COPY_NORMAL", tr("Copy Stored Normal"),
         tr("The masks whose tangent is a copy of the stored normal")),
    ]


def _himi_w_items(self, context):
    # The two real-tangent generators derive the handedness themselves, so the
    # first entry is what a rebuild writes unless the user says otherwise.
    return [
        ("GENERATOR", tr("Generator Handedness"),
         tr("Let the measured rule derive the fourth component")),
        ("KEEP_SOURCE", tr("Keep Source Sign"),
         tr("Leave the imported fourth component untouched")),
        ("MINUS_ONE", tr("Constant (-1)"),
         tr("Write -1 on every vertex")),
        ("PLUS_ONE", tr("Constant (+1)"),
         tr("Write +1 on every vertex")),
    ]


def _srmi_w_items(self, context):
    # The measured handedness rule agrees with the shipped channel on most body
    # vertices but not on all, so the row reports the agreement it reached.
    return [
        ("HANDEDNESS", tr("Measured Handedness"),
         tr("sign(dot(cross(N, T), B_uv)); agrees with the shipped channel on most vertices")),
        ("KEEP_SOURCE", tr("Keep Source Sign"),
         tr("Leave the imported fourth component untouched")),
        ("MINUS_ONE", tr("Constant (-1)"),
         tr("Write -1 on every vertex")),
        ("PLUS_ONE", tr("Constant (+1)"),
         tr("Write +1 on every vertex")),
    ]


def _policy_icon(policy_id):
    """Return the list icon of one rule, so a row reads at a glance."""
    if policy_id == policy.POLICY_INHERIT:
        return 'QUESTION'
    if policy_id == "AUTO":
        return 'VIEWZOOM'
    if policy_id == "KEEP":
        return 'LOCKED'
    if policy_id == "REBUILD":
        return 'FILE_REFRESH'
    return 'NORMALS_VERTEX'


class MIMIHIMITangentRow(bpy.types.PropertyGroup):
    """One HI3 Submesh and the TANGENT rule it exports with."""

    submesh_name: bpy.props.StringProperty(name=tr("Submesh"), default="") # type: ignore
    policy: bpy.props.EnumProperty(name=tr("Policy"), items=_himi_policy_items) # type: ignore
    w_mode: bpy.props.EnumProperty(name=tr("TANGENT W"), items=_himi_w_items) # type: ignore

    # Everything below is written back by an export or by the Measure button.
    # It is a record of what the data said, never an input to the algorithm.
    measured: bpy.props.BoolProperty(default=False) # type: ignore
    established: bpy.props.BoolProperty(default=False) # type: ignore
    has_reference: bpy.props.BoolProperty(default=False) # type: ignore
    # True when the last export was told not to measure, so nothing was scored
    # and the row kept the imported bytes.  It is neither a missing channel nor
    # a channel no rule reproduces, and the hint has to say so.
    measure_skipped: bpy.props.BoolProperty(default=False) # type: ignore
    submesh_class: bpy.props.StringProperty(default="") # type: ignore
    slot: bpy.props.StringProperty(default="") # type: ignore
    recommended_policy: bpy.props.StringProperty(default="") # type: ignore
    recommended_exact: bpy.props.FloatProperty(default=0.0) # type: ignore
    recommended_median: bpy.props.FloatProperty(default=0.0) # type: ignore
    last_report: bpy.props.StringProperty(default="") # type: ignore


class MIMISRMITangentRow(bpy.types.PropertyGroup):
    """One HSR Submesh and the TANGENT rule it exports with."""

    submesh_name: bpy.props.StringProperty(name=tr("Submesh"), default="") # type: ignore
    policy: bpy.props.EnumProperty(name=tr("Policy"), items=_srmi_policy_items) # type: ignore
    w_mode: bpy.props.EnumProperty(name=tr("TANGENT W"), items=_srmi_w_items) # type: ignore

    # Everything below is written back by an export or by the Measure button.
    # It is a record of what the data said, never an input to the algorithm.
    measured: bpy.props.BoolProperty(default=False) # type: ignore
    established: bpy.props.BoolProperty(default=False) # type: ignore
    has_reference: bpy.props.BoolProperty(default=False) # type: ignore
    # True when the last export was told not to measure, so nothing was scored
    # and the row kept the imported bytes.  It is neither a missing channel nor
    # a channel no rule reproduces, and the hint has to say so.
    measure_skipped: bpy.props.BoolProperty(default=False) # type: ignore
    submesh_class: bpy.props.StringProperty(default="") # type: ignore
    slot: bpy.props.StringProperty(default="") # type: ignore
    recommended_policy: bpy.props.StringProperty(default="") # type: ignore
    recommended_exact: bpy.props.FloatProperty(default=0.0) # type: ignore
    recommended_median: bpy.props.FloatProperty(default=0.0) # type: ignore
    last_report: bpy.props.StringProperty(default="") # type: ignore


class MIMI_UL_TangentPolicyRows(bpy.types.UIList):
    """The Submesh rows of a TANGENT policy node.

    One list class serves both presets: it only draws properties both row
    types carry, and the icon follows the rule the row actually uses.
    """

    bl_idname = "MIMI_UL_TangentPolicyRows"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            row.label(text="", icon=_policy_icon(item.policy))
            row.prop(item, "submesh_name", text="", emboss=False)
            row.prop(item, "policy", text="")
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text="", icon=_policy_icon(item.policy))


def _find_policy_node(tree_name, node_name, context):
    """Return ``(node, preset)`` of the policy node a button belongs to."""
    from .blueprint_export_helper import BlueprintExportHelper

    # The button passes the tree and node it was drawn on, so an operator works
    # even when several blueprints or several policy nodes exist.  The names are
    # only a fallback for a button that was invoked without them.
    tree = bpy.data.node_groups.get(tree_name) if tree_name else None
    tree = tree or BlueprintExportHelper.get_current_blueprint_tree(context=context)
    if tree is None or not node_name:
        return None, ""
    node = tree.nodes.get(node_name)
    if node is None:
        return None, ""
    # A stale name must never make an operator edit an unrelated node.
    preset = policy.preset_for_node_id(getattr(node, "bl_idname", ""))
    if not preset:
        return None, ""
    return node, preset


class MIMI_OT_TangentPolicyAddRow(I18nOperator):
    """Add one empty Submesh row."""

    bl_idname = "mimi.tangent_policy_add_row"
    bl_label = "Add Row"
    bl_options = {'REGISTER', 'UNDO'}

    # The node the button was drawn on, so the row lands in the right list.
    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node, _preset = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        node.rows.add()
        # Select the new row, so the detail panel below the list shows it.
        node.row_index = len(node.rows) - 1
        return {'FINISHED'}


class MIMI_OT_TangentPolicyRemoveRow(I18nOperator):
    """Remove the selected Submesh row."""

    bl_idname = "mimi.tangent_policy_remove_row"
    bl_label = "Remove Row"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node, _preset = _find_policy_node(self.tree_name, self.node_name, context)
        # An index left over from a shorter list must not remove anything.
        if node is None or not 0 <= node.row_index < len(node.rows):
            return {'CANCELLED'}
        node.rows.remove(node.row_index)
        # Keep the selection inside the list after the last row is removed.
        node.row_index = min(node.row_index, max(0, len(node.rows) - 1))
        return {'FINISHED'}


class MIMI_OT_TangentPolicyFillRows(I18nOperator):
    """Add one row per Submesh of the current list."""

    bl_idname = "mimi.tangent_policy_fill_rows"
    bl_label = "Fill Rows From Submesh List"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        from .blueprint_export_helper import BlueprintExportHelper

        node, _preset = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        # A Submesh the user already configured keeps its own row and rule;
        # filling only adds what is missing.
        existing = {str(row.submesh_name) for row in node.rows}
        added = 0
        for submesh_name in BlueprintExportHelper.get_tree_submesh_names(tree=node.id_data):
            if submesh_name in existing:
                continue
            row = node.rows.add()
            row.submesh_name = submesh_name
            # A new row starts on the safe default: rebuild only when a
            # measured rule really reproduces the imported channel.
            row.policy = "AUTO"
            added += 1
        node.row_index = max(0, len(node.rows) - 1)
        self.report({'INFO'}, tr("Added {count} Submesh row(s)").format(count=added))
        return {'FINISHED'}


class MIMI_OT_TangentPolicyClearRows(I18nOperator):
    """Remove every Submesh row of this node."""

    bl_idname = "mimi.tangent_policy_clear_rows"
    bl_label = "Clear Rows"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node, _preset = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        # Without rows every Submesh falls back to the blueprint-level setting,
        # which is the state a blueprint had before this node existed.
        node.rows.clear()
        node.row_index = 0
        return {'FINISHED'}


class MIMI_OT_TangentPolicyApplyRecommendations(I18nOperator):
    """Set every measured row to the rule its own measurement supports."""

    bl_idname = "mimi.tangent_policy_apply_recommendations"
    bl_label = "Apply Recommendations"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node, _preset = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        changed = 0
        for row in node.rows:
            # A row nobody measured has no evidence behind it, so the user's
            # choice stands.
            if not row.measured:
                continue
            if row.measure_skipped:
                # Measuring was switched off, so there is no evidence either
                # way and no rule may be taken away from the user.
                continue
            if not row.has_reference:
                # A mesh without an imported channel was never scored, so "not
                # established" is not a statement about the data here either.
                continue
            if row.established:
                # A rule reproduces this channel: follow it.  A row on AUTO
                # already does, so only a pinned rule needs to change.
                if row.policy not in ("AUTO", "KEEP") and row.policy != row.recommended_policy:
                    row.policy = row.recommended_policy
                    changed += 1
            elif row.policy not in (policy.POLICY_INHERIT, "AUTO", "KEEP"):
                # Nothing reproduces this channel, so a pinned rebuild would
                # replace data the measurement does not support.  A row on AUTO
                # already keeps the bytes and needs no change.
                row.policy = "KEEP"
                changed += 1
        self.report({'INFO'}, tr("Applied {count} recommendation(s)").format(count=changed))
        return {'FINISHED'}


class MIMI_OT_TangentPolicyMeasure(I18nOperator):
    """Score every measured rule on every Submesh without exporting anything."""

    bl_idname = "mimi.tangent_policy_measure"
    bl_label = "Measure Now"
    # No UNDO: the measurement writes evidence back into the rows, and undoing
    # it would leave the blueprint without the numbers the user just read.
    bl_options = {'REGISTER'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        from ..model.blueprint_model import BluePrintModel
        from .blueprint_export_helper import BlueprintExportHelper
        from .blueprint_node_obj import MIMINode_Result_Output, ObjectPersistentIdManager

        node, preset = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            self.report({'ERROR'}, tr("No current blueprint found"))
            return {'CANCELLED'}
        # The rules were measured on their own game, so another preset must not
        # be scored against them.
        if GlobalConfig.logic_name != preset:
            self.report({'ERROR'}, tr("This node only applies to the {preset} preset").format(
                preset=preset))
            return {'CANCELLED'}
        tree = bpy.data.node_groups.get(self.tree_name) if self.tree_name else None
        tree = tree or BlueprintExportHelper.get_current_blueprint_tree(context=context)
        if tree is None:
            self.report({'ERROR'}, tr("No current blueprint found"))
            return {'CANCELLED'}
        # The buffer pipeline needs the same output node an export would use.
        output_node = BlueprintExportHelper.get_node_from_bl_idname(tree, MIMINode_Result_Output.bl_idname)
        if output_node is None:
            self.report({'ERROR'}, tr("The current blueprint is missing a Generate Mod output node"))
            return {'CANCELLED'}

        # The measurement runs the real buffer pipeline, so it resolves objects
        # exactly like an export does; only the file writing is left out.
        BlueprintExportHelper.set_runtime_blueprint_tree(tree)
        BlueprintExportHelper.runtime_output_node = output_node
        try:
            GlobalConfig.initialize_key_count()
            ObjectPersistentIdManager.refresh_all_nodes(tree=tree, source="export")
            blueprint_model = BluePrintModel(tree=tree, context=context, output_node=output_node)
            # These two fields turn the parse into a measurement pass: every
            # Submesh is scored and the rows are created where they are missing.
            blueprint_model.game_tangent_measure_only = True
            blueprint_model.game_tangent_measure_node = node
            blueprint_model.parse_submesh_model_list()
        except Exception as error:
            # A broken Submesh must report its own reason instead of leaving
            # the user with a silent button.
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        finally:
            BlueprintExportHelper.runtime_output_node = None
        self.report({'INFO'}, tr("Measured the TANGENT policy of every Submesh"))
        return {'FINISHED'}


def _class_label(submesh_class):
    # The label only tells the user which part of the model a row belongs to.
    if submesh_class == policy.CLASS_HAIR:
        return tr("Hair")
    if submesh_class == policy.CLASS_BODY:
        return tr("Body")
    if submesh_class == policy.CLASS_MIXED:
        return tr("Mixed")
    return tr("Other")


class _TangentPolicyNodeMixin:
    """Everything the two TANGENT policy nodes share.

    The concrete nodes only differ in their preset, their row type and their
    title, so the whole panel lives here and reads ``self.preset``.
    """

    preset = ""

    def init(self, context):
        self.label = self.default_title()
        self.width = 420

    def width_texts(self):
        return [self.label]

    def draw_buttons(self, context, layout):
        from .blueprint_export_helper import BlueprintExportHelper

        module = policy.module_for(self.preset)
        # A stale node left in a blueprint of another preset says so instead of
        # looking like it silently does nothing.
        if GlobalConfig.logic_name != self.preset:
            layout.label(text=tr("This node only applies to the {preset} preset").format(
                preset=self.preset), icon='ERROR')
        layout.prop(self, "enabled", text=tr("Enable Per-Submesh TANGENT Policy"))

        # Everything below is dead while the node is disabled, which matches
        # what the collector does with the same flag.
        column = layout.column()
        column.enabled = self.enabled

        # The simple view is the whole node for a normal export: one row per
        # Submesh and one rule per row.
        box = column.box()
        box.label(text=tr("Pick the TANGENT rule for every Submesh"), icon='INFO')
        row = box.row()
        row.template_list(MIMI_UL_TangentPolicyRows.bl_idname, "", self, "rows", self, "row_index", rows=4)
        side = row.column(align=True)
        add = side.operator(MIMI_OT_TangentPolicyAddRow.bl_idname, text="", icon='ADD')
        add.tree_name = self.id_data.name if self.id_data else ""
        add.node_name = self.name
        remove = side.operator(MIMI_OT_TangentPolicyRemoveRow.bl_idname, text="", icon='REMOVE')
        remove.tree_name = self.id_data.name if self.id_data else ""
        remove.node_name = self.name

        # Every button carries the tree and node it was drawn on, so it acts on
        # this node even when the editor shows another blueprint.
        actions = box.row(align=True)
        fill = actions.operator(MIMI_OT_TangentPolicyFillRows.bl_idname,
                                text=tr("Fill Rows From Submesh List"), icon='ADD')
        fill.tree_name = self.id_data.name if self.id_data else ""
        fill.node_name = self.name
        measure = actions.operator(MIMI_OT_TangentPolicyMeasure.bl_idname,
                                   text=tr("Measure Now"), icon='VIEWZOOM')
        measure.tree_name = self.id_data.name if self.id_data else ""
        measure.node_name = self.name

        # The detail block only exists while a row is selected.
        entry = self.rows[self.row_index] if 0 <= self.row_index < len(self.rows) else None
        if entry is not None:
            detail = box.column()
            # The Submesh dropdown only exists inside a real blueprint tree.
            tree = self.id_data if getattr(self.id_data, "bl_idname", "") == 'MIMIBlueprintTreeType' else None
            if tree is not None:
                # The same Submesh dropdown the Object Info node uses.
                detail.prop_search(entry, "submesh_name", tree, "ssmt_submesh_items",
                                   text=tr("Submesh"), icon='OUTLINER_COLLECTION')
                # A row left behind by a workspace change is called out rather
                # than quietly ignored during the export.
                if (entry.submesh_name
                        and entry.submesh_name not in BlueprintExportHelper.get_tree_submesh_names(tree=tree)):
                    detail.label(text=tr("This Submesh is not in the current Submesh list"), icon='ERROR')
            else:
                detail.prop(entry, "submesh_name", text=tr("Submesh"))
            self._draw_row_hint(detail, entry, module)
        else:
            box.label(text=tr("Add a row to set the TANGENT rule of one Submesh"), icon='INFO')

        # Everything the simple view hides lives behind this toggle.
        header = column.row(align=True)
        header.prop(self, "show_advanced", text=tr("Advanced Settings"),
                    icon='TRIA_DOWN' if self.show_advanced else 'TRIA_RIGHT', toggle=True)
        if not self.show_advanced:
            return

        settings = column.box()
        settings.prop(self, "auto_min_share")
        settings.prop(self, "measure_on_export")
        # A row owns TANGENT completely, so the blueprint-level outline switch
        # and the recalculate-TANGENT flag no longer apply to that Submesh.
        settings.label(text=tr("A listed Submesh ignores the Generate Mod outline setting"),
                       icon='INFO')
        # The imported bytes are a point attribute, so moving a vertex does not
        # update them; a rebuild has to be asked for explicitly.  A shape-key
        # buffer is built by its own path and still writes Blender tangents, so
        # the statement only holds for the base buffer.
        settings.label(text=tr("The imported TANGENT bytes are kept until a row rebuilds them; shape keys still write Blender tangents"),
                       icon='INFO')

        actions = column.row(align=True)
        apply_op = actions.operator(MIMI_OT_TangentPolicyApplyRecommendations.bl_idname,
                                    text=tr("Apply Recommendations"), icon='CHECKMARK')
        apply_op.tree_name = self.id_data.name if self.id_data else ""
        apply_op.node_name = self.name
        clear = actions.operator(MIMI_OT_TangentPolicyClearRows.bl_idname,
                                 text=tr("Clear Rows"), icon='TRASH')
        clear.tree_name = self.id_data.name if self.id_data else ""
        clear.node_name = self.name

        # The fourth component is the one thing the simple rule does not decide.
        if entry is not None:
            manual = column.box()
            manual.prop(entry, "w_mode")

        self._draw_class_summary(column)

    def _draw_row_hint(self, layout, entry, module):
        """Show what the measurement said about the selected Submesh."""
        hint = layout.box()
        if not entry.measured:
            hint.label(text=tr("Not measured yet; press Measure Now or export once"), icon='INFO')
            return
        if entry.measure_skipped:
            # The channel is there, but measuring was switched off, so nothing
            # was scored.  Saying "no rule established" here would blame the
            # data for a setting, so the hint says what actually happened.
            if entry.recommended_policy == module.POLICY_KEEP:
                hint.label(text=tr("Measuring is off, so nothing was scored and the imported channel was kept"),
                           icon='INFO')
            else:
                hint.label(text=tr("Measuring is off, so nothing was scored and {policy} was written").format(
                    policy=entry.recommended_policy), icon='INFO')
            return
        if not entry.has_reference:
            # Nothing was scored, so this is not a statement about the data.
            # What went out is what the row really did: a KEEP row writes
            # nothing, and a row that wrote names the rule it really used.
            if entry.recommended_policy == module.POLICY_KEEP:
                hint.label(text=tr("No imported channel to measure; nothing was written"),
                           icon='INFO')
            else:
                hint.label(text=tr("No imported channel to measure; {policy} was written").format(
                    policy=entry.recommended_policy), icon='INFO')
            return
        # The slot family is read from the channel itself, so a Submesh that
        # stores a borrowed outline normal can say so.
        if entry.slot == module.SLOT_TANGENT:
            hint.label(text=tr("This Submesh stores a real tangent"), icon='INFO')
        elif entry.slot == module.SLOT_SMOOTH_NORMAL:
            hint.label(text=tr("This Submesh stores an outline normal, not a tangent"), icon='INFO')
        elif entry.slot:
            hint.label(text=tr("This Submesh mixes a tangent and an outline normal"), icon='INFO')
        if entry.established:
            hint.label(
                text=tr("Recommended: {policy} ({exact} of vertices exact, median {median})").format(
                    policy=entry.recommended_policy,
                    exact="%.4f" % entry.recommended_exact,
                    median="%.3e" % entry.recommended_median),
                icon='CHECKMARK')
        else:
            hint.label(
                text=tr("No rule established: the best rule only reaches {exact}").format(
                    exact="%.4f" % entry.recommended_exact),
                icon='ERROR')
        # A pinned rule that the data does not support is worth a warning.
        if entry.policy in (policy.POLICY_INHERIT, "AUTO", "KEEP", "REBUILD"):
            return
        if entry.established and entry.policy != entry.recommended_policy:
            hint.label(text=tr("The pinned policy differs from the measurement"), icon='ERROR')
        elif not entry.established:
            hint.label(text=tr("The pinned policy rebuilds a channel no rule reproduces"), icon='ERROR')

    def _draw_class_summary(self, layout):
        """Group the measured rows by part of the model and by rule."""
        summary = {}
        for entry in self.rows:
            if not entry.measured:
                continue
            key = entry.recommended_policy if entry.established else "-"
            summary.setdefault(entry.submesh_class, {})
            summary[entry.submesh_class][key] = summary[entry.submesh_class].get(key, 0) + 1
        if not summary:
            return
        box = layout.box()
        box.label(text=tr("Measured Recommendation By Part"), icon='INFO')
        for submesh_class in (policy.CLASS_HAIR, policy.CLASS_BODY,
                              policy.CLASS_MIXED, policy.CLASS_OTHER):
            if submesh_class not in summary:
                continue
            rules = summary[submesh_class]
            text = ", ".join("%s x%d" % (name, count) for name, count in sorted(rules.items()))
            box.label(text="%s: %s" % (_class_label(submesh_class), text))


@translatable
class MIMINode_HIMI_Tangent_Policy(_TangentPolicyNodeMixin, MIMINodeBase):
    """Node that sets the TANGENT policy of every HI3 Submesh."""

    bl_idname = policy.NODE_IDS["HIMI"]
    bl_label = "HIMI TANGENT Policy"
    bl_icon = 'NORMALS_VERTEX'
    bl_width_min = 380
    preset = LogicName.HIMI

    # A disabled node is skipped by the collector, which is the same thing a
    # muted node does everywhere else in a blueprint.
    enabled: bpy.props.BoolProperty(
        name=tr("Enable Per-Submesh TANGENT Policy"), default=True) # type: ignore
    # How much of a channel a rule has to reproduce before AUTO is willing to
    # replace the imported bytes with it.
    auto_min_share: bpy.props.FloatProperty(
        name=tr("Auto Minimum Share"), default=0.5,
        min=0.0, max=1.0, precision=3,
        description=tr("Share of positions a rule must reproduce before it counts as established")) # type: ignore
    # Measuring during a normal export keeps the recommendation fresh after a
    # geometry edit; turning it off makes an export pure and silent.
    measure_on_export: bpy.props.BoolProperty(
        name=tr("Measure On Every Export"), default=True,
        description=tr("Score the rules against the imported channel during export")) # type: ignore
    show_advanced: bpy.props.BoolProperty(name=tr("Advanced Settings"), default=False) # type: ignore
    # One row per Submesh; a Submesh without a row keeps the blueprint setting.
    rows: bpy.props.CollectionProperty(type=MIMIHIMITangentRow) # type: ignore
    row_index: bpy.props.IntProperty(default=0, min=0) # type: ignore


@translatable
class MIMINode_SRMI_Tangent_Policy(_TangentPolicyNodeMixin, MIMINodeBase):
    """Node that sets the TANGENT policy of every HSR Submesh."""

    bl_idname = policy.NODE_IDS["SRMI"]
    bl_label = "SRMI TANGENT Policy"
    bl_icon = 'NORMALS_VERTEX'
    bl_width_min = 380
    preset = LogicName.SRMI

    # A disabled node is skipped by the collector, which is the same thing a
    # muted node does everywhere else in a blueprint.
    enabled: bpy.props.BoolProperty(
        name=tr("Enable Per-Submesh TANGENT Policy"), default=True) # type: ignore
    # How much of a channel a rule has to reproduce before AUTO is willing to
    # replace the imported bytes with it.
    auto_min_share: bpy.props.FloatProperty(
        name=tr("Auto Minimum Share"), default=0.5,
        min=0.0, max=1.0, precision=3,
        description=tr("Share of positions a rule must reproduce before it counts as established")) # type: ignore
    # Measuring during a normal export keeps the recommendation fresh after a
    # geometry edit; turning it off makes an export pure and silent.
    measure_on_export: bpy.props.BoolProperty(
        name=tr("Measure On Every Export"), default=True,
        description=tr("Score the rules against the imported channel during export")) # type: ignore
    show_advanced: bpy.props.BoolProperty(name=tr("Advanced Settings"), default=False) # type: ignore
    # One row per Submesh; a Submesh without a row keeps the blueprint setting.
    rows: bpy.props.CollectionProperty(type=MIMISRMITangentRow) # type: ignore
    row_index: bpy.props.IntProperty(default=0, min=0) # type: ignore


def register():
    """Register the two nodes, their row types, their list and operators."""
    for cls in (MIMIHIMITangentRow, MIMISRMITangentRow, MIMI_UL_TangentPolicyRows,
                MIMI_OT_TangentPolicyAddRow, MIMI_OT_TangentPolicyRemoveRow,
                MIMI_OT_TangentPolicyFillRows, MIMI_OT_TangentPolicyClearRows,
                MIMI_OT_TangentPolicyApplyRecommendations, MIMI_OT_TangentPolicyMeasure,
                MIMINode_HIMI_Tangent_Policy, MIMINode_SRMI_Tangent_Policy):
        bpy.utils.register_class(cls)


def unregister():
    """Unregister the two nodes, their row types, their list and operators."""
    for cls in (MIMINode_SRMI_Tangent_Policy, MIMINode_HIMI_Tangent_Policy,
                MIMI_OT_TangentPolicyMeasure, MIMI_OT_TangentPolicyApplyRecommendations,
                MIMI_OT_TangentPolicyClearRows, MIMI_OT_TangentPolicyFillRows,
                MIMI_OT_TangentPolicyRemoveRow, MIMI_OT_TangentPolicyAddRow,
                MIMI_UL_TangentPolicyRows, MIMISRMITangentRow, MIMIHIMITangentRow):
        bpy.utils.unregister_class(cls)

"""Blueprint node that sets the TANGENT policy of every GIMI Submesh.

The node has no sockets: the object routes of the blueprint keep owning the
drawing, and this node only declares which verified TANGENT rule each Submesh
exports with.  It exists because the rule belongs to the individual mesh: the
same character can carry a hair Submesh generated with equal weights, a hair
Submesh generated from the stored normals, and body Submeshes that no weight
family reproduces.  A single blueprint-level switch cannot express that.

The default view is one choice per Submesh - hair or body - because that is
all an ordinary export needs.  Everything else, including a rule pinned by
hand, sits behind the advanced panel and stays collapsed until it is opened.

The measurement decides what the data supports and the node shows what it
decided; the part a user picks decides which of the two safe behaviours the
Submesh follows.

Every string that reaches the UI goes through ``tr()`` so the node follows the
selected language; the measurement dump stored on a row is numbers and policy
ids only, so it needs no translation.
"""

import bpy

from ..common.global_config import GlobalConfig, LogicName
from ..i18n.i18n import I18nOperator, tr, translatable
from ..utils import tangent_weld
from . import gimi_tangent_policy as policy
from .blueprint_node_base import MIMINodeBase


def _policy_items(self, context):
    # A dynamic items callback keeps the dropdown in the active language.
    # Dynamic items only allow integer defaults, so the first entry is the
    # intended default and no explicit default is passed.
    # Callback based enum lists persist an integer index; keep the item order
    # stable or old rows would silently change their meaning.
    return [
        (policy.POLICY_INHERIT, tr("Use Blueprint Setting"),
         tr("Keep whatever the Generate Mod node does for this Submesh")),
        (tangent_weld.POLICY_KEEP, tr("Keep Imported Channel"),
         tr("Write nothing; the imported TANGENT bytes are exported unchanged")),
        (tangent_weld.POLICY_AUTO, tr("Measure And Pick Best"),
         tr("Score every verified rule against the imported channel and use the best one")),
        ("angle", tr("Corner Angle"),
         tr("Bitwise position weld weighted by the corner angle")),
        ("equal", tr("Equal Weights"),
         tr("Bitwise position weld with one weight per incident triangle")),
        ("area", tr("Triangle Area"),
         tr("Bitwise position weld weighted by the triangle area")),
        ("angle_area", tr("Angle Times Area"),
         tr("Bitwise position weld weighted by corner angle times triangle area")),
        (tangent_weld.POLICY_STORED_NORMAL, tr("Stored-Normal Weld"),
         tr("Weld the stored NORMAL once per incident corner")),
    ]


def _part_items(self, context):
    # A dynamic items callback keeps the dropdown in the active language.
    # Dynamic items only allow integer defaults, so the first entry is the
    # intended default: a new row starts on body.
    # Callback based enum lists persist an integer index; keep the item order
    # stable or old rows would silently change their meaning.
    return [
        (policy.PART_BODY, tr("Body"),
         tr("Rebuild the channel when a verified rule reproduces the imported one")),
        (policy.PART_HAIR, tr("Hair"),
         tr("Keep the imported channel; hair channels are rarely reproduced")),
    ]


def _weld_items(self, context):
    # Callback based enum lists persist an integer index; keep the item order
    # stable or old rows would silently change their meaning.
    return [
        ("BITWISE", tr("Bitwise (Verified)"),
         tr("Vertices weld only when all three float32 coordinates match bit for bit")),
        ("ROUNDED", tr("Rounded"),
         tr("Vertices weld after rounding the coordinates to the given precision")),
    ]


def _w_mode_items(self, context):
    # Callback based enum lists persist an integer index; keep the item order
    # stable or old rows would silently change their meaning.
    return [
        ("GAME_MINUS_ONE", tr("Game Value (-1)"),
         tr("Write -1, which is what the game stores on this channel")),
        ("KEEP_SOURCE", tr("Keep Source Sign"),
         tr("Leave the imported fourth component untouched")),
        ("LEGACY_FLIP", tr("Legacy Flip"),
         tr("Negate whatever sign the source carried, like the previous export did")),
    ]


def _class_label(submesh_class):
    # The label only tells the user which part of the model a row belongs to.
    if submesh_class == policy.CLASS_HAIR:
        return tr("Hair")
    if submesh_class == policy.CLASS_BODY:
        return tr("Body")
    if submesh_class == policy.CLASS_MIXED:
        return tr("Mixed")
    return tr("Other")


def _part_icon(part):
    # The icon of the simple view follows the part the user picked, not the
    # name the game happened to give the object.
    return 'OUTLINER_OB_CURVES' if part == policy.PART_HAIR else 'OUTLINER_OB_ARMATURE'


class MIMIGIMITangentRow(bpy.types.PropertyGroup):
    """One Submesh and the TANGENT rule it exports with."""

    submesh_name: bpy.props.StringProperty(name=tr("Submesh"), default="") # type: ignore
    # The one control the simple view needs: which part of the model this is.
    part: bpy.props.EnumProperty(name=tr("Part"), items=_part_items) # type: ignore
    # The advanced panel hands the rule back to the user when this is on.
    manual_policy: bpy.props.BoolProperty(
        name=tr("Choose The Rule By Hand"), default=False) # type: ignore
    policy: bpy.props.EnumProperty(name=tr("Policy"), items=_policy_items) # type: ignore
    weld: bpy.props.EnumProperty(name=tr("Weld Key"), items=_weld_items) # type: ignore
    precision: bpy.props.IntProperty(name=tr("Weld Precision"), default=8, min=1, max=10) # type: ignore
    w_mode: bpy.props.EnumProperty(name=tr("TANGENT W"), items=_w_mode_items) # type: ignore

    # Everything below is written back by an export or by the Measure button.
    # It is a record of what the data said, never an input to the algorithm.
    measured: bpy.props.BoolProperty(default=False) # type: ignore
    established: bpy.props.BoolProperty(default=False) # type: ignore
    has_reference: bpy.props.BoolProperty(default=False) # type: ignore
    submesh_class: bpy.props.StringProperty(default="") # type: ignore
    recommended_policy: bpy.props.StringProperty(default="") # type: ignore
    recommended_weld: bpy.props.StringProperty(default="") # type: ignore
    recommended_exact: bpy.props.FloatProperty(default=0.0) # type: ignore
    recommended_median: bpy.props.FloatProperty(default=0.0) # type: ignore
    last_report: bpy.props.StringProperty(default="") # type: ignore


class MIMI_UL_GIMITangentRows(bpy.types.UIList):
    """The Submesh rows of the policy node."""

    bl_idname = "MIMI_UL_GIMITangentRows"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname):
        if self.layout_type in {'DEFAULT', 'COMPACT'}:
            row = layout.row(align=True)
            # The icon follows the part the user picked, which is the control
            # an ordinary export actually needs.
            row.label(text="", icon=_part_icon(item.part))
            row.prop(item, "submesh_name", text="", emboss=False)
            # A row that pins a rule by hand shows that rule instead of the
            # part, so the list never claims something the row does not do.
            if item.manual_policy:
                row.prop(item, "policy", text="")
            else:
                row.prop(item, "part", text="")
        elif self.layout_type == 'GRID':
            layout.alignment = 'CENTER'
            layout.label(text="", icon=_part_icon(item.part))


def _find_policy_node(tree_name, node_name, context):
    """Return the policy node an operator button belongs to, or None."""
    from .blueprint_export_helper import BlueprintExportHelper

    # The button passes the tree and node it was drawn on, so an operator works
    # even when several blueprints or several policy nodes exist.  The names are
    # only a fallback for a button that was invoked without them.
    tree = bpy.data.node_groups.get(tree_name) if tree_name else None
    tree = tree or BlueprintExportHelper.get_current_blueprint_tree(context=context)
    if tree is None or not node_name:
        return None
    node = tree.nodes.get(node_name)
    # A stale name must never make an operator edit an unrelated node.
    if node is None or getattr(node, "bl_idname", "") != policy.NODE_ID:
        return None
    return node


class MIMI_OT_GIMITangentAddRow(I18nOperator):
    """Add one empty Submesh row."""

    bl_idname = "mimi.gimi_tangent_add_row"
    bl_label = "Add Row"
    bl_options = {'REGISTER', 'UNDO'}

    # The node the button was drawn on, so the row lands in the right list.
    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        node.rows.add()
        # Select the new row, so the detail panel below the list shows it.
        node.row_index = len(node.rows) - 1
        return {'FINISHED'}


class MIMI_OT_GIMITangentRemoveRow(I18nOperator):
    """Remove the selected Submesh row."""

    bl_idname = "mimi.gimi_tangent_remove_row"
    bl_label = "Remove Row"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_policy_node(self.tree_name, self.node_name, context)
        # An index left over from a shorter list must not remove anything.
        if node is None or not 0 <= node.row_index < len(node.rows):
            return {'CANCELLED'}
        node.rows.remove(node.row_index)
        # Keep the selection inside the list after the last row is removed.
        node.row_index = min(node.row_index, max(0, len(node.rows) - 1))
        return {'FINISHED'}


class MIMI_OT_GIMITangentFillRows(I18nOperator):
    """Add one row per Submesh of the current list, all set to measure."""

    bl_idname = "mimi.gimi_tangent_fill_rows"
    bl_label = "Fill Rows From Submesh List"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        from .blueprint_export_helper import BlueprintExportHelper

        node = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        # A Submesh the user already configured keeps its own row and policy;
        # filling only adds what is missing.
        existing = {str(row.submesh_name) for row in node.rows}
        added = 0
        for submesh_name in BlueprintExportHelper.get_tree_submesh_names(tree=node.id_data):
            if submesh_name in existing:
                continue
            row = node.rows.add()
            row.submesh_name = submesh_name
            # The part is prefilled from the name and stays a choice the user
            # can change; nothing else has to be set before a first export.
            row.part = policy.part_for_names([submesh_name])
            added += 1
        node.row_index = max(0, len(node.rows) - 1)
        self.report({'INFO'}, tr("Added {count} Submesh row(s)").format(count=added))
        return {'FINISHED'}


class MIMI_OT_GIMITangentClearRows(I18nOperator):
    """Remove every Submesh row of this node."""

    bl_idname = "mimi.gimi_tangent_clear_rows"
    bl_label = "Clear Rows"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        # Without rows every Submesh falls back to the blueprint-level setting,
        # which is the state a blueprint had before this node existed.
        node.rows.clear()
        node.row_index = 0
        return {'FINISHED'}


class MIMI_OT_GIMITangentApplyRecommendations(I18nOperator):
    """Set every measured row to the rule its own measurement supports."""

    bl_idname = "mimi.gimi_tangent_apply_recommendations"
    bl_label = "Apply Recommendations"
    bl_options = {'REGISTER', 'UNDO'}

    tree_name: bpy.props.StringProperty(default="") # type: ignore
    node_name: bpy.props.StringProperty(default="") # type: ignore

    def execute(self, context):
        node = _find_policy_node(self.tree_name, self.node_name, context)
        if node is None:
            return {'CANCELLED'}
        changed = 0
        for row in node.rows:
            # A row nobody measured has no evidence behind it, so the user's
            # choice stands.
            if not row.measured:
                continue
            if row.established:
                # A rule reproduces this channel: follow it, weld key included.
                # A row that was following the hair preset has to switch to the
                # pinned rule as well, or the recommendation would edit a
                # setting the export does not read.
                pinned = row.manual_policy and (row.policy != row.recommended_policy
                                                or row.weld != row.recommended_weld)
                hair_preset = not row.manual_policy and row.part == policy.PART_HAIR
                if pinned or hair_preset:
                    row.manual_policy = True
                    row.policy = row.recommended_policy
                    row.weld = row.recommended_weld
                    changed += 1
            elif row.manual_policy and row.policy not in (
                    policy.POLICY_INHERIT, tangent_weld.POLICY_AUTO,
                    tangent_weld.POLICY_KEEP):
                # Nothing reproduces this channel, so a pinned rebuild would
                # replace data the measurement does not support.  A row on the
                # body preset already keeps the bytes and needs no change.
                row.policy = tangent_weld.POLICY_KEEP
                changed += 1
        self.report({'INFO'}, tr("Applied {count} recommendation(s)").format(count=changed))
        return {'FINISHED'}


class MIMI_OT_GIMITangentMeasure(I18nOperator):
    """Score every verified rule on every Submesh without exporting anything."""

    bl_idname = "mimi.gimi_tangent_measure"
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

        # The rules were measured on GIMI avatar meshes only, so another preset
        # must not be scored against them.
        if GlobalConfig.logic_name != LogicName.GIMI:
            self.report({'ERROR'}, tr("This node only applies to the GIMI preset"))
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
            # These two flags turn the parse into a measurement pass: every
            # Submesh is scored and the rows are created where they are missing.
            blueprint_model.gimi_tangent_measure_only = True
            blueprint_model.gimi_tangent_measure_node = tree.nodes.get(self.node_name)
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


@translatable
class MIMINode_GIMI_Tangent_Policy(MIMINodeBase):
    """Node that sets the TANGENT policy of every GIMI Submesh."""

    bl_idname = policy.NODE_ID
    bl_label = "GIMI TANGENT Policy"
    bl_icon = 'NORMALS_VERTEX'
    bl_width_min = 380

    # A disabled node is skipped by the collector, which is the same thing a
    # muted node does everywhere else in a blueprint.
    enabled: bpy.props.BoolProperty(
        name=tr("Enable Per-Submesh TANGENT Policy"), default=True) # type: ignore
    # How much of a channel a rule has to reproduce before AUTO is willing to
    # replace the imported bytes with it.
    auto_min_share: bpy.props.FloatProperty(
        name=tr("Auto Minimum Share"), default=policy.DEFAULT_AUTO_MIN_SHARE,
        min=0.0, max=1.0, precision=3,
        description=tr("Share of positions a rule must reproduce before it counts as established")) # type: ignore
    # Measuring during a normal export keeps the recommendation fresh after a
    # geometry edit; turning it off makes an export pure and silent.
    measure_on_export: bpy.props.BoolProperty(
        name=tr("Measure On Every Export"), default=True,
        description=tr("Score the rules against the imported channel during export")) # type: ignore
    show_advanced: bpy.props.BoolProperty(name=tr("Advanced Settings"), default=False) # type: ignore
    # One row per Submesh; a Submesh without a row keeps the blueprint setting.
    rows: bpy.props.CollectionProperty(type=MIMIGIMITangentRow) # type: ignore
    row_index: bpy.props.IntProperty(default=0, min=0) # type: ignore

    def init(self, context):
        self.label = self.default_title()
        self.width = 420

    def width_texts(self):
        return [self.label]

    def draw_buttons(self, context, layout):
        from .blueprint_export_helper import BlueprintExportHelper

        # A stale node left in a blueprint of another preset says so instead of
        # looking like it silently does nothing.
        if GlobalConfig.logic_name != LogicName.GIMI:
            layout.label(text=tr("This node only applies to the GIMI preset"), icon='ERROR')
        layout.prop(self, "enabled", text=tr("Enable Per-Submesh TANGENT Policy"))

        # Everything below is dead while the node is disabled, which matches
        # what the collector does with the same flag.
        column = layout.column()
        column.enabled = self.enabled

        # The simple view is the whole node for a normal export: one row per
        # Submesh and one choice per row.
        box = column.box()
        box.label(text=tr("Pick Hair or Body for every Submesh"), icon='INFO')
        row = box.row()
        row.template_list(MIMI_UL_GIMITangentRows.bl_idname, "", self, "rows", self, "row_index", rows=4)
        side = row.column(align=True)
        add = side.operator(MIMI_OT_GIMITangentAddRow.bl_idname, text="", icon='ADD')
        add.tree_name = self.id_data.name if self.id_data else ""
        add.node_name = self.name
        remove = side.operator(MIMI_OT_GIMITangentRemoveRow.bl_idname, text="", icon='REMOVE')
        remove.tree_name = self.id_data.name if self.id_data else ""
        remove.node_name = self.name

        # Every button carries the tree and node it was drawn on, so it acts on
        # this node even when the editor shows another blueprint.
        actions = box.row(align=True)
        fill = actions.operator(MIMI_OT_GIMITangentFillRows.bl_idname,
                                text=tr("Fill Rows From Submesh List"), icon='ADD')
        fill.tree_name = self.id_data.name if self.id_data else ""
        fill.node_name = self.name
        measure = actions.operator(MIMI_OT_GIMITangentMeasure.bl_idname,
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
            self._draw_row_hint(detail, entry)
        else:
            box.label(text=tr("Add a row to pick Hair or Body for one Submesh"), icon='INFO')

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

        actions = column.row(align=True)
        apply_op = actions.operator(MIMI_OT_GIMITangentApplyRecommendations.bl_idname,
                                    text=tr("Apply Recommendations"), icon='CHECKMARK')
        apply_op.tree_name = self.id_data.name if self.id_data else ""
        apply_op.node_name = self.name
        clear = actions.operator(MIMI_OT_GIMITangentClearRows.bl_idname,
                                 text=tr("Clear Rows"), icon='TRASH')
        clear.tree_name = self.id_data.name if self.id_data else ""
        clear.node_name = self.name

        # The rule itself only appears once the user asks for it by hand.
        if entry is not None:
            manual = column.box()
            manual.prop(entry, "manual_policy")
            if entry.manual_policy:
                manual.prop(entry, "policy")
                manual.prop(entry, "weld")
                # Precision only means something for the rounding weld key.
                if entry.weld == 'ROUNDED':
                    manual.prop(entry, "precision")
                manual.prop(entry, "w_mode")

        self._draw_class_summary(column)

    def _draw_row_hint(self, layout, entry):
        """Show what the measurement said about the selected Submesh."""
        hint = layout.box()
        if not entry.measured:
            hint.label(text=tr("Not measured yet; press Measure Now or export once"), icon='INFO')
            return
        if not entry.has_reference:
            # Nothing was scored, so this is not a statement about the data:
            # the mesh carries no imported channel and the default family went
            # out without evidence either way.
            hint.label(text=tr("No imported channel to measure; the default family was written"),
                       icon='INFO')
            return
        if entry.established:
            hint.label(
                text=tr("Recommended: {policy} ({exact} of positions within 1e-5, median {median})").format(
                    policy=entry.recommended_policy,
                    exact="%.4f" % entry.recommended_exact,
                    median="%.3e" % entry.recommended_median),
                icon='CHECKMARK')
        else:
            hint.label(
                text=tr("No rule established: the best family only reaches {exact}").format(
                    exact="%.4f" % entry.recommended_exact),
                icon='ERROR')
        if not entry.manual_policy:
            # The simple view keeps an imported hair channel on purpose, so say
            # when a rule would have reproduced it: that is the moment a user
            # may want to open the advanced panel.
            if entry.part == policy.PART_HAIR and entry.established:
                hint.label(
                    text=tr("The hair preset keeps the imported channel; {policy} would rebuild it").format(
                        policy=entry.recommended_policy),
                    icon='INFO')
            return
        # A pinned family that the data does not support is worth a warning.
        if entry.policy in (policy.POLICY_INHERIT, tangent_weld.POLICY_AUTO):
            return
        if entry.established and entry.policy != entry.recommended_policy:
            hint.label(text=tr("The pinned policy differs from the measurement"), icon='ERROR')
        elif not entry.established and entry.policy != tangent_weld.POLICY_KEEP:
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
            policies = summary[submesh_class]
            text = ", ".join("%s x%d" % (name, count) for name, count in sorted(policies.items()))
            box.label(text="%s: %s" % (_class_label(submesh_class), text))


def register():
    """Register the node, its row type, its list and its operators."""
    for cls in (MIMIGIMITangentRow, MIMI_UL_GIMITangentRows,
                MIMI_OT_GIMITangentAddRow, MIMI_OT_GIMITangentRemoveRow,
                MIMI_OT_GIMITangentFillRows, MIMI_OT_GIMITangentClearRows,
                MIMI_OT_GIMITangentApplyRecommendations, MIMI_OT_GIMITangentMeasure,
                MIMINode_GIMI_Tangent_Policy):
        bpy.utils.register_class(cls)


def unregister():
    """Unregister the node, its row type, its list and its operators."""
    for cls in (MIMINode_GIMI_Tangent_Policy, MIMI_OT_GIMITangentMeasure,
                MIMI_OT_GIMITangentApplyRecommendations, MIMI_OT_GIMITangentClearRows,
                MIMI_OT_GIMITangentFillRows, MIMI_OT_GIMITangentRemoveRow,
                MIMI_OT_GIMITangentAddRow, MIMI_UL_GIMITangentRows, MIMIGIMITangentRow):
        bpy.utils.unregister_class(cls)

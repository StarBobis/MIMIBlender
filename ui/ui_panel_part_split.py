"""Part split panel: cut one model by another model's part layout.
This sidebar panel exposes the feature implemented in
``utils/part_split_utils.py``. The split itself is the interesting part of the
feature and lives in that module, so this file only:

- stores the settings on the scene (the same pattern the weight panel uses),
- turns the two models into two clear slots the user fills in (reference parts
  and target model),
- shows the diagnostics a user needs when a split "does nothing",
- runs the split and the weight transfer with one click each.

The panel follows the same sidebar wording as the rest of the add-on: the
English string is the translation key, ``tr()`` translates it at draw time and
``@translatable`` keeps the panel title switchable without a reload.

Why this panel exists next to "Model Processing"
------------------------------------------------
The Model Processing panel already has five split buttons, but every one of
them looks only at the mesh being split: loose parts, UV islands, vertex group
clusters. A replacement model is usually one whole piece with no game vertex
groups, so none of those buttons can produce the part layout the game expects.
This panel splits by *another model's* layout, which is a different question
and deserves its own place in the sidebar.
"""

import json

import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)

from ..i18n.i18n import I18nOperator, tr, translatable
from ..utils import part_split_utils
from ..utils.part_split_utils import MATCH_CENTER, MATCH_SURFACE, MATCH_VERTEX

# The preview palette. Colours are picked to stay distinguishable in the
# default dark viewport and in the light theme, where a saturated colour still
# separates two neighbouring parts.
_PREVIEW_PALETTE = (
    (0.95, 0.32, 0.28),
    (0.30, 0.62, 0.95),
    (0.35, 0.78, 0.52),
    (0.96, 0.68, 0.22),
    (0.66, 0.45, 0.92),
    (0.92, 0.45, 0.70),
    (0.36, 0.80, 0.80),
    (0.55, 0.55, 0.58),
    (0.85, 0.85, 0.30),
    (0.45, 0.35, 0.85),
    (0.20, 0.55, 0.45),
    (0.90, 0.55, 0.15),
)

# How many report lines the panel prints before it counts the rest.
_REPORT_LINE_LIMIT = 24


# ---------------------------------------------------------------------------
# Scene state helpers
# ---------------------------------------------------------------------------

def reference_parts(scene):
    """Return (recorded objects, missing names) from the scene property.

    The list is stored as a JSON array of names. Earlier versions stored plain
    text with a separator, and both a vertical bar and a newline can legitimately
    appear inside a Blender object name, so a stored separator can never be told
    apart from a name that contains the same character. JSON removes that
    ambiguity completely.

    A value that does not parse as a JSON array is read as the old plain text
    form, with a newline preferred over a vertical bar, so scenes saved by an
    earlier version still load.
    """
    raw = scene.mimi_part_split_sources
    names = None
    if raw:
        try:
            decoded = json.loads(raw)
        except (ValueError, TypeError):
            decoded = None
        if (isinstance(decoded, list)
                and all(isinstance(item, str) for item in decoded)):
            names = decoded
    if names is None:
        # Old plain text, which is ambiguous by nature: a value like "A|B" is
        # both a valid single object name and a valid two-part list, and no
        # stored text can say which one the writer meant. The fallback scores
        # every reading by how many of its names resolve to mesh objects and
        # keeps the best one, with an earlier candidate winning a tie:
        #
        #   candidates   whole string, then newline split, then bar split
        #   score        number of names that resolve to a mesh object
        #   tie          the earlier candidate wins
        #
        # In practice a plain text list of several parts resolves more meshes
        # than the joined string does, and a single name containing a separator
        # resolves only as the whole string, so both real cases come out right.
        # The case that cannot be decided is a scene that really holds a mesh
        # named "A|B" *and* meshes "A" and "B"; the split reading then wins.
        candidates = []
        whole = raw.strip()
        if whole:
            candidates.append([whole])
        if "\n" in raw:
            candidates.append([name.strip() for name in raw.split("\n")
                               if name.strip()])
        candidates.append([name.strip() for name in raw.split("|")
                           if name.strip()])

        def resolve_count(names_to_check):
            count = 0
            for name in names_to_check:
                obj = bpy.data.objects.get(name)
                if obj is not None and obj.type == 'MESH':
                    count += 1
            return count

        scores = [resolve_count(candidate) for candidate in candidates]
        best = max(scores) if scores else 0
        if best > 0:
            for index, candidate in enumerate(candidates):
                if scores[index] == best:
                    names = candidate
                    break
        else:
            # Nothing resolves, so the report should name what was actually
            # stored rather than a split that the writer never intended. This
            # keeps the tie rule above true for the zero-score case as well.
            names = candidates[0] if candidates else []

    parts, missing = [], []
    for name in names:
        obj = bpy.data.objects.get(name)
        if obj is not None and obj.type == 'MESH':
            parts.append(obj)
        else:
            missing.append(name)
    return parts, missing


def set_reference_parts(scene, objects):
    """Record the given objects as the reference part list."""
    scene.mimi_part_split_sources = json.dumps(
        [obj.name for obj in objects], ensure_ascii=False)


def target_object(scene, context):
    """Return the target mesh: the explicit slot, else the active object."""
    target = scene.mimi_part_split_target
    if target is not None and target.type == 'MESH':
        return target
    active = context.object
    if active is not None and active.type == 'MESH':
        return active
    return None


def selected_meshes(context):
    """Return the selected mesh objects in a stable name order."""
    objects = [obj for obj in context.selected_objects if obj.type == 'MESH']
    objects.sort(key=lambda obj: obj.name)
    return objects


def split_path_label(path):
    """Translate the split path identifier into a short caption."""
    if path == part_split_utils.PATH_EDIT_MODE:
        return tr("Edit Mode separation")
    return tr("mesh copy")


def compute_plan(scene, target, parts):
    """Run the matching step and return everything the operator needs.

    Returns a dictionary, or ``None`` when the plan cannot be built (one
    reference part without a maximum distance has no border to find). The
    caller reports the specific reason; this helper stays free of UI text.
    """
    names, source_names, single = part_split_utils.part_plan(parts)
    max_distance = scene.mimi_part_split_max_distance
    if single and max_distance <= 0.0:
        return None

    reference = [part_split_utils.ReferencePart(obj) for obj in parts]
    positions = part_split_utils.object_positions(target)
    vertex_labels, far = part_split_utils.label_vertices(
        positions,
        reference,
        scene.mimi_part_split_mode,
        max_distance,
        1 if single else None,
    )
    # One shared refinement call: the preview, the check and the split must see
    # the same border, otherwise the preview would promise a different cut from
    # the one the operator performs.
    building = part_split_utils.build_face_labels(
        target.data,
        positions,
        reference,
        vertex_labels,
        smoothing=scene.mimi_part_split_smoothing,
        merge_islands=scene.mimi_part_split_merge_islands,
        island_min_faces=scene.mimi_part_split_island_min_faces,
    )

    return {
        "names": names,
        "source_names": source_names,
        "single": single,
        "reference": reference,
        "vertex_labels": building["vertex_labels"],
        "face_labels": building["face_labels"],
        "moved_vertices": building["moved_vertices"],
        "moved_faces": building["moved_faces"],
        "far": far,
    }


def write_report(scene, lines):
    """Store the report on the scene so the panel shows it after a redraw."""
    scene.mimi_part_split_report = "\n".join(lines)


def _deselect_all():
    """Clear the selection through the data API, not through an operator.

    The operator version needs a 3D viewport context; this panel can also be
    drawn from a Properties area, where the operator would fail.
    """
    for obj in bpy.context.selected_objects:
        obj.select_set(False)


def _select_only(objects):
    """Select exactly the given objects and make the first one active."""
    _deselect_all()
    for obj in objects:
        obj.select_set(True)
    if objects:
        bpy.context.view_layer.objects.active = objects[0]


def _hide_object(obj):
    """Hide an object in both the viewport and the render state."""
    try:
        obj.hide_set(True)
    except RuntimeError:
        # A hidden collection or a restricted view layer cannot hide further.
        pass
    obj.hide_viewport = True


# ---------------------------------------------------------------------------
# Operators: reference parts
# ---------------------------------------------------------------------------

class RecordReferenceParts(I18nOperator):
    """Store the selected mesh objects as the reference part list."""

    bl_idname = "mimi.part_split_record_parts"
    bl_label = "Record Reference Parts"
    bl_description = (
        "Store the selected mesh objects as the reference part list; the parts "
        "keep their correct game weights and define where the target is cut"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        objects = selected_meshes(context)
        if not objects:
            self.report({"ERROR"}, tr("Select the reference mesh objects first."))
            return {"CANCELLED"}
        set_reference_parts(context.scene, objects)
        self.report({"INFO"}, tr("Recorded {count} reference part(s)").format(
            count=len(objects)))
        return {"FINISHED"}


class CollectReferenceParts(I18nOperator):
    """Collect every mesh of the same collection as the active object."""

    bl_idname = "mimi.part_split_collect_parts"
    bl_label = "Collect Parts of the Same Collection"
    bl_description = (
        "Use the active mesh as a sample and record every other mesh in the "
        "same collection; the target model is always excluded"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        sample = context.view_layer.objects.active
        if sample is None or sample.type != 'MESH':
            self.report({"ERROR"}, tr("Select one reference part as the sample first."))
            return {"CANCELLED"}
        target = scene.mimi_part_split_target
        if target is None:
            self.report({"ERROR"}, tr(
                "Set the target model first so it is not collected as a reference part."))
            return {"CANCELLED"}
        if sample is target:
            self.report({"ERROR"}, tr("The active object is the target model."))
            return {"CANCELLED"}

        found = [sample]
        for collection in sample.users_collection:
            for obj in collection.objects:
                if obj.type != 'MESH' or obj is target or obj in found:
                    continue
                found.append(obj)
        found.sort(key=lambda obj: obj.name)
        if len(found) > 64:
            self.report({"ERROR"}, tr(
                "The collection holds {count} meshes; select the reference parts by hand instead.").format(
                    count=len(found)))
            return {"CANCELLED"}
        set_reference_parts(scene, found)
        self.report({"INFO"}, tr("Collected {count} reference part(s)").format(
            count=len(found)))
        return {"FINISHED"}


class ClearReferenceParts(I18nOperator):
    """Forget the recorded reference part list."""

    bl_idname = "mimi.part_split_clear_parts"
    bl_label = "Clear Reference Parts"
    bl_description = "Forget the recorded reference part list"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        context.scene.mimi_part_split_sources = ""
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Operators: preview and diagnostics
# ---------------------------------------------------------------------------

class PreviewPartColors(I18nOperator):
    """Paint the part assignment onto the target as a colour attribute."""

    bl_idname = "mimi.part_split_preview"
    bl_label = "Preview Part Colors"
    bl_description = (
        "Write a colour attribute that shows which part every face belongs to; "
        "the geometry itself is not changed"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == 'MESH'

    def execute(self, context):
        scene = context.scene
        parts, missing = reference_parts(scene)
        if missing:
            self.report({"ERROR"}, tr("Missing reference part(s): {names}").format(
                names=", ".join(missing)))
            return {"CANCELLED"}
        if not parts:
            self.report({"ERROR"}, tr("No reference part was recorded yet."))
            return {"CANCELLED"}

        target = target_object(scene, context)
        if target is None:
            self.report({"ERROR"}, tr("Select the target mesh first."))
            return {"CANCELLED"}

        plan = compute_plan(scene, target, parts)
        if plan is None:
            self.report({"ERROR"}, tr(
                "Only one reference part was recorded. Record the other parts, "
                "or raise the maximum distance above zero."))
            return {"CANCELLED"}

        mesh = target.data
        existing = mesh.color_attributes.get(part_split_utils.PREVIEW_ATTRIBUTE)
        if existing is not None:
            mesh.color_attributes.remove(existing)
        attribute = mesh.color_attributes.new(
            name=part_split_utils.PREVIEW_ATTRIBUTE,
            type='FLOAT_COLOR',
            domain='CORNER',
        )
        face_labels = plan["face_labels"]
        for polygon in mesh.polygons:
            colour = _PREVIEW_PALETTE[face_labels[polygon.index] % len(_PREVIEW_PALETTE)]
            for loop_index in polygon.loop_indices:
                attribute.data[loop_index].color = (
                    colour[0], colour[1], colour[2], 1.0)

        # Switch the viewport shading so the colours are actually visible.
        # Both calls are best effort: a different area type or a future shading
        # enum must not turn a successful preview into an error.
        try:
            mesh.color_attributes.active_color = attribute
        except (AttributeError, RuntimeError):
            pass
        try:
            for area in context.screen.areas:
                if area.type != 'VIEW_3D':
                    continue
                for space in area.spaces:
                    if space.type == 'VIEW_3D':
                        space.shading.color_type = 'VERTEX'
        except (AttributeError, RuntimeError, TypeError):
            pass

        counts = {}
        for label in face_labels:
            counts[label] = counts.get(label, 0) + 1
        detail = ", ".join(
            "{name}: {faces}".format(name=plan["names"][index],
                                     faces=counts.get(index, 0))
            for index in range(len(plan["names"])))
        self.report({"INFO"}, tr("Faces per part: {detail}").format(detail=detail))
        return {"FINISHED"}


class CheckReferenceAndTarget(I18nOperator):
    """Report how many faces each reference part would receive."""

    bl_idname = "mimi.part_split_check"
    bl_label = "Check Reference and Target"
    bl_description = (
        "Change no geometry: report how many faces each reference part would "
        "receive, so a split that produces nothing can be understood"
    )
    bl_options = {"REGISTER"}

    def execute(self, context):
        scene = context.scene
        parts, missing = reference_parts(scene)
        lines = [tr("Part split check"), ""]

        lines.append(tr("Reference parts: {count}").format(count=len(parts)))
        for part in parts:
            minimum, maximum = part_split_utils.world_bounding_box(part)
            center = (minimum + maximum) * 0.5
            lines.append("  {name}  {x:.3f} {y:.3f} {z:.3f}".format(
                name=part.name, x=center.x, y=center.y, z=center.z))
        for name in missing:
            lines.append(tr("  missing: {name}").format(name=name))

        target = target_object(scene, context)
        if target is None:
            write_report(scene, lines)
            self.report({"WARNING"}, tr("No target mesh is available."))
            return {"CANCELLED"}

        lines.append(tr("Target: {name} ({vertices} vertices, {faces} faces)").format(
            name=target.name,
            vertices=len(target.data.vertices),
            faces=len(target.data.polygons)))

        if not parts:
            write_report(scene, lines)
            self.report({"ERROR"}, tr("No reference part was recorded yet."))
            return {"CANCELLED"}

        plan = compute_plan(scene, target, parts)
        if plan is None:
            lines.append("")
            lines.append(tr(
                "Only one reference part was recorded, so every vertex would "
                "belong to it and the split would return the target unchanged."))
            lines.append(tr(
                "Record the other reference parts, or raise the maximum distance."))
            write_report(scene, lines)
            self.report({"ERROR"}, tr("The plan cannot split anything yet."))
            return {"CANCELLED"}

        analysis = part_split_utils.analyze_assignment(
            parts, target, plan["face_labels"], plan["names"],
            plan["far"], scene.mimi_part_split_mode)

        lines.append("")
        lines.append(tr("Assignment:"))
        for entry in analysis["faces_per_part"]:
            lines.append("  {name}  {faces} ({percent:.1f}%)".format(
                name=entry["name"],
                faces=entry["faces"],
                percent=entry["percent"],
            ))
        lines.append(tr("Vertices beyond the maximum distance: {count}").format(
            count=analysis["far_vertices"]))

        lines.append("")
        if plan["single"]:
            lines.append(tr(
                "One reference part is recorded, so the plan is that part plus "
                "a rest part."))
        elif analysis["empty_parts"]:
            lines.append(tr("These reference parts received no face: {names}").format(
                names=", ".join(analysis["empty_parts"])))
            lines.append(tr(
                "The two models are probably at different positions or scales."))
        else:
            lines.append(tr("Every reference part received at least one face."))

        write_report(scene, lines)
        self.report({"INFO"}, tr("Check written to the report box."))
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Operators: split and transfer
# ---------------------------------------------------------------------------

def _run_split(context, report_callback):
    """Shared body of the two split buttons.

    Returns ``(finished, created_objects)``. The caller decides which selection
    to leave behind and which message to show, so both entry points produce the
    same geometry and the same report.
    """
    scene = context.scene
    parts, missing = reference_parts(scene)
    if missing:
        report_callback({"ERROR"}, tr("Missing reference part(s): {names}").format(
            names=", ".join(missing)))
        return False, []
    if not parts:
        report_callback({"ERROR"}, tr("No reference part was recorded yet."))
        return False, []

    target = target_object(scene, context)
    if target is None:
        report_callback({"ERROR"}, tr("Select the target mesh first."))
        return False, []
    if target in parts:
        report_callback({"ERROR"}, tr(
            "The target model cannot also be a reference part."))
        return False, []
    if not target.data.polygons:
        report_callback({"ERROR"}, tr("The target mesh has no face."))
        return False, []

    plan = compute_plan(scene, target, parts)
    if plan is None:
        report_callback({"ERROR"}, tr(
            "Only one reference part was recorded. Record the other parts, or "
            "raise the maximum distance above zero."))
        return False, []

    base_name = target.get(part_split_utils.BASE_KEY) or target.name
    try:
        created, path = part_split_utils.split_object(
            target,
            plan["face_labels"],
            plan["names"],
            plan["source_names"],
            scene.mimi_part_split_name_format,
            base_name,
            scene.mimi_part_split_copy_modifiers,
            scene.mimi_part_split_shrink_materials,
        )
    except RuntimeError as error:
        # A refused split must read like a user error, not like a crash.
        report_callback({"ERROR"}, str(error))
        return False, []
    if not created:
        report_callback({"ERROR"}, tr(
            "No face was assigned. Check that the two models share one position."))
        return False, []

    for obj in created:
        obj[part_split_utils.BASE_KEY] = base_name

    # The copy path leaves the original target in place; hiding it keeps the
    # viewport clean while the user still has the original mesh to fall back
    # on. The Edit Mode path turns the target into part zero, so hiding it
    # would hide a real part.
    if scene.mimi_part_split_hide_original and target not in created:
        _hide_object(target)

    _select_only(created)

    lines = [
        tr("Part split"),
        "",
        tr("Source model: {name}").format(name=base_name),
        tr("Split path: {path}").format(path=split_path_label(path)),
        tr("Matching: {mode}, smoothing {smoothing}, maximum distance {distance:.4f}").format(
            mode=scene.mimi_part_split_mode,
            smoothing=scene.mimi_part_split_smoothing,
            distance=scene.mimi_part_split_max_distance,
        ),
        tr("Border refinement: {vertices} vertex/vertices and {faces} face(s) moved").format(
            vertices=plan["moved_vertices"], faces=plan["moved_faces"]),
        tr("Vertices beyond the maximum distance: {count}").format(count=plan["far"]),
        "",
        tr("Parts:"),
    ]
    summary = part_split_utils.part_summary(created)
    for entry in summary:
        # A part without a reference source is the "rest" of a single-part
        # split. Calling it "(no weights)" contradicted the transfer section
        # below, which says the part keeps its own groups, so the label now
        # names what it really is.
        source_label = entry["source"] or tr("(rest part)")
        lines.append("  {name}  {vertices} v  {faces} f  <- {source}".format(
            name=entry["name"],
            vertices=entry["vertices"],
            faces=entry["faces"],
            source=source_label,
        ))

    # The rest entry of a single-part plan has no reference source, and that
    # flag — not the literal name — decides which entries are real reference
    # parts. A user is free to name a part "rest"; filtering by name would
    # silently drop it from this report.
    reference_names = [name for index, name in enumerate(plan["names"])
                       if plan["source_names"][index]]
    occupied = {entry["source"] for entry in summary if entry["source"]}
    empty = [name for name in reference_names if name not in occupied]
    if empty:
        lines.append("")
        lines.append(tr("These reference parts received no part: {names}").format(
            names=", ".join(empty)))

    # Weight transfer runs right after the split when the user asked for it,
    # because the reference and the parts are already in the right state.
    if scene.mimi_part_split_auto_transfer:
        transferred, failed = _transfer_all(context, created, lines)
        lines.append("")
        lines.append(tr("Weight transfer: {ok} done, {failed} skipped").format(
            ok=transferred, failed=failed))

    write_report(scene, lines)
    report_callback({"INFO"}, tr("Split finished: {count} part(s)").format(
        count=len(created)))
    return True, created


def _transfer_all(context, objects, report_lines):
    """Transfer weights for every object that carries a reference source name.

    Returns ``(done, skipped)``. Objects without a source (the rest part of a
    single reference split) are skipped silently, because they are supposed to
    keep no game weights.
    """
    scene = context.scene
    done, skipped = 0, 0
    for obj in objects:
        source_name = obj.get(part_split_utils.SOURCE_KEY) or ""
        if not source_name:
            # A part without a reference source is the "rest" of a single-part
            # split. It is not a game part, so its own vertex groups are left
            # alone on purpose; the report says so instead of pretending the
            # part carries no weights.
            skipped += 1
            if obj.vertex_groups:
                report_lines.append(
                    tr("  {name} keeps its own {count} group(s)").format(
                        name=obj.name, count=len(obj.vertex_groups)))
            else:
                report_lines.append(tr("  {name} has no weight source").format(
                    name=obj.name))
            continue
        source = bpy.data.objects.get(source_name)
        if source is None or source.type != 'MESH':
            skipped += 1
            report_lines.append(tr("  skipped {name}: reference {source} is gone").format(
                name=obj.name, source=source_name))
            continue
        try:
            results = part_split_utils.transfer_vertex_groups(
                source,
                [obj],
                mode=scene.mimi_part_split_transfer_mode,
                clean=scene.mimi_part_split_clean_weights,
                max_influences=scene.mimi_part_split_max_influences,
                min_weight=scene.mimi_part_split_min_weight,
            )
        except RuntimeError as error:
            skipped += 1
            report_lines.append(tr("  failed {name}: {error}").format(
                name=obj.name, error=str(error)))
            continue
        if results:
            done += 1
            entry = results[0]
            line = "  {name} <- {source}  {groups} g".format(
                name=entry["target"],
                source=entry["source"],
                groups=entry["groups"],
            )
            if entry.get("removed_groups"):
                # The target's own rig is dropped on purpose; saying so keeps a
                # user from hunting for groups that are gone by design.
                line += tr("  ({count} group(s) that no reference part owns removed)").format(
                    count=entry["removed_groups"])
            report_lines.append(line)
    return done, skipped


class SplitTargetByReference(I18nOperator):
    """Cut the target model by the recorded reference part layout."""

    bl_idname = "mimi.part_split_split"
    bl_label = "Split Target by Reference Parts"
    bl_description = (
        "Cut the target model into the recorded reference part layout and give "
        "every part the matching reference part as its weight source"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return target_object(context.scene, context) is not None

    def execute(self, context):
        finished, _created = _run_split(context, self.report)
        return {"FINISHED"} if finished else {"CANCELLED"}


class SplitSelectedModel(I18nOperator):
    """Record the selection as reference parts and split the active object."""

    bl_idname = "mimi.part_split_quick"
    bl_label = "Split Selected Model"
    bl_description = (
        "Select every reference part, click the target model last so it becomes "
        "active, then press this button: the reference list is filled in and the "
        "split runs in one step"
    )
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return len(selected_meshes(context)) >= 2

    def execute(self, context):
        selection = selected_meshes(context)
        active = context.view_layer.objects.active
        if active is None or active.type != 'MESH' or active not in selection:
            self.report({"ERROR"}, tr(
                "The active object must be the target. Click the target model last."))
            return {"CANCELLED"}

        parts = [obj for obj in selection if obj is not active]
        scene = context.scene
        scene.mimi_part_split_target = active
        set_reference_parts(scene, parts)

        if len(parts) < 2 and scene.mimi_part_split_max_distance <= 0.0:
            self.report({"ERROR"}, tr(
                "Only one reference part is selected, so every vertex would "
                "belong to it. Select the other parts, or raise the maximum "
                "distance above zero."))
            return {"CANCELLED"}

        finished, _created = _run_split(context, self.report)
        return {"FINISHED"} if finished else {"CANCELLED"}


class TransferWeightsToParts(I18nOperator):
    """Transfer weights again for every part that carries a source name."""

    bl_idname = "mimi.part_split_transfer"
    bl_label = "Transfer Weights to Split Parts"
    bl_description = (
        "Copy the reference weights again onto every part that still knows its "
        "reference source; run this after a part was edited further"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        # Only parts produced by this feature are handled. A mesh that happens
        # to carry a source name from an earlier session (an old target left
        # behind by a copy-path split, for example) is not a part and must not
        # be re-weighted behind the user's back.
        objects = [
            obj for obj in scene.objects
            if obj.type == 'MESH'
            and obj.get(part_split_utils.SOURCE_KEY)
            and obj.get(part_split_utils.BASE_KEY)
        ]
        if not objects:
            self.report({"ERROR"}, tr(
                "No split part carries a reference source yet. Split a model first."))
            return {"CANCELLED"}
        objects.sort(key=lambda obj: obj.name)

        lines = [tr("Weight transfer"), ""]
        done, skipped = _transfer_all(context, objects, lines)
        write_report(scene, lines)
        self.report({"INFO"}, tr("Weight transfer: {ok} done, {failed} skipped").format(
            ok=done, failed=skipped))
        return {"FINISHED"}


class AuditGroupCentroids(I18nOperator):
    """Write the weighted centroid of every vertex group of every part."""

    bl_idname = "mimi.part_split_audit"
    bl_label = "Audit Vertex Group Centroids"
    bl_description = (
        "Report the weighted world centre of every vertex group, which shows "
        "whether a weight leaked onto another body part"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        objects = [context.object] if context.object is not None else []
        objects = [obj for obj in objects if obj.type == 'MESH']
        objects += [
            obj for obj in scene.objects
            if obj.type == 'MESH' and obj.get(part_split_utils.SOURCE_KEY)
            and obj.get(part_split_utils.BASE_KEY)
            and obj not in objects
        ]
        if not objects:
            self.report({"ERROR"}, tr("Select one mesh or split a model first."))
            return {"CANCELLED"}

        report = part_split_utils.group_centroid_report(objects)
        lines = [tr("Vertex group centroids"), ""]
        for entry in report:
            lines.append("[{name}]".format(name=entry["name"]))
            if not entry["groups"]:
                lines.append("  " + tr("(no vertex group)"))
                continue
            for group in entry["groups"]:
                if group["center"] is None:
                    lines.append("  {name}  {state}".format(
                        name=group["name"], state=tr("empty")))
                    continue
                lines.append("  {name}  {count} v  {x:.4f} {y:.4f} {z:.4f}".format(
                    name=group["name"],
                    count=group["count"],
                    x=group["center"][0],
                    y=group["center"][1],
                    z=group["center"][2],
                ))
            lines.append("")
        write_report(scene, lines)
        self.report({"INFO"}, tr("Centroid report written for {count} object(s)").format(
            count=len(report)))
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------

@translatable
class MIMIPanelPartSplit(bpy.types.Panel):
    """Sidebar panel for the part split and weight transfer feature."""

    bl_label = "Part Split Panel"
    bl_idname = "MIMI_PT_part_split"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MIMITools"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        parts, missing = reference_parts(scene)
        target = target_object(scene, context)

        # -- One click workflow ------------------------------------------
        box = layout.box()
        box.label(text=tr("Split by Another Model's Parts"), icon='OUTLINER_OB_EMPTY')
        column = box.column(align=True)
        column.label(text=tr("1. Select every reference part"), icon='LAYER_ACTIVE')
        column.label(text=tr("2. Click the target model last"), icon='LAYER_ACTIVE')
        column.label(text=tr("3. Press the button below"), icon='LAYER_ACTIVE')

        selection = selected_meshes(context)
        active = context.view_layer.objects.active
        reference_in_selection = len([obj for obj in selection if obj is not active])
        max_distance = scene.mimi_part_split_max_distance
        # One reference part is a valid plan as soon as a maximum distance is
        # set, but zero reference parts never are, so both tests are needed.
        # Testing only the part count showed "cannot produce a border" next to
        # a button that would have worked; dropping the reference test showed a
        # ready panel for a selection the operator itself refuses.
        has_reference = reference_in_selection >= 1
        usable = has_reference and (reference_in_selection >= 2
                                    or max_distance > 0.0)
        active_is_target = active is not None and active in selection
        # The one-click button always overwrites the target slot with the active
        # object, so readiness has to be judged on the active object too. Using
        # the slot here made the panel disagree with the button in both
        # directions as soon as the slot pointed at a different mesh.
        click_target = active if (active is not None and active.type == 'MESH') else None
        target_has_faces = (click_target is not None
                            and len(click_target.data.polygons) > 0)
        # The panel reports what the operator's execute path would accept, not
        # only what its poll allows: poll is a coarse "two meshes selected"
        # guard, while execute also refuses a missing distance, a target that is
        # not active and a target without faces. Showing "ready" for a state the
        # button then rejects is the failure this mirrors.
        ready = active_is_target and usable and target_has_faces
        row = box.row()
        row.alert = not ready
        row.label(
            text=tr("Selected meshes: {total}, reference {reference}").format(
                total=len(selection), reference=reference_in_selection),
            icon='CHECKMARK' if ready else 'ERROR',
        )
        box.prop(scene, "mimi_part_split_auto_transfer",
                 text=tr("Transfer weights right after the split"))
        row = box.row(align=True)
        row.scale_y = 1.8
        row.operator(SplitSelectedModel.bl_idname,
                     text=tr(SplitSelectedModel.bl_label))
        if not ready:
            hint = box.column(align=True)
            hint.alert = True
            if not has_reference:
                hint.label(text=tr("Select at least one reference part."),
                           icon='INFO')
            elif not usable:
                hint.label(
                    text=tr("Fewer than two reference parts need a maximum distance."),
                    icon='INFO')
            else:
                if not active_is_target:
                    hint.label(
                        text=tr("Select the target model and click it last."),
                        icon='INFO')
                else:
                    hint.label(text=tr("The target mesh has no face."),
                               icon='INFO')

        # -- Reference parts ---------------------------------------------
        box = layout.box()
        box.label(text=tr("1  Reference Parts"), icon='OUTLINER_OB_EMPTY')
        row = box.row(align=True)
        row.operator(RecordReferenceParts.bl_idname, icon='ADD',
                     text=tr(RecordReferenceParts.bl_label))
        row.operator(CollectReferenceParts.bl_idname, icon='OUTLINER_COLLECTION',
                     text="")
        row.operator(ClearReferenceParts.bl_idname, icon='X', text="")
        if parts:
            box.label(text=tr("Recorded {count} part(s)").format(count=len(parts)),
                      icon='INFO')
            column = box.column(align=True)
            for index, part in enumerate(parts):
                column.label(text="{index}. {name}".format(
                    index=index + 1, name=part.name), icon='MESH_DATA')
            if len(parts) < 2 and scene.mimi_part_split_max_distance <= 0.0:
                # A single part is only useless without a distance: with one the
                # operator cuts the part plus a rest part, so the warning must
                # not claim the opposite of what the button would do.
                warning = box.column(align=True)
                warning.alert = True
                warning.label(text=tr("One part has no border to find."), icon='ERROR')
                warning.label(text=tr("Raise the maximum distance or add parts."))
            if missing:
                box.label(text=tr("Missing: {names}").format(
                    names=", ".join(missing)), icon='ERROR')
        else:
            box.label(text=tr("Select the reference parts and press +"), icon='BLANK1')

        # -- Target -------------------------------------------------------
        box = layout.box()
        box.label(text=tr("2  Target Model"), icon='MESH_MONKEY')
        box.prop(scene, "mimi_part_split_target", text="")
        if scene.mimi_part_split_target is None:
            box.label(text=tr("Empty slot uses the active object."), icon='INFO')

        # -- Split settings ----------------------------------------------
        box = layout.box()
        box.label(text=tr("3  Split Settings"), icon='MOD_BOOLEAN')
        column = box.column(align=True)
        column.prop(scene, "mimi_part_split_mode", text=tr("Matching"))
        column.prop(scene, "mimi_part_split_max_distance", text=tr("Maximum Distance"))
        column.prop(scene, "mimi_part_split_smoothing", text=tr("Border Smoothing"))
        column.prop(scene, "mimi_part_split_merge_islands",
                    text=tr("Merge small islands"))
        if scene.mimi_part_split_merge_islands:
            column.prop(scene, "mimi_part_split_island_min_faces",
                        text=tr("Island Size Limit"))
        column.prop(scene, "mimi_part_split_name_format", text=tr("Name Format"))
        column.prop(scene, "mimi_part_split_copy_modifiers",
                    text=tr("Copy modifiers to the parts"))
        column.prop(scene, "mimi_part_split_shrink_materials",
                    text=tr("Keep only the materials a part uses"))
        column.prop(scene, "mimi_part_split_hide_original",
                    text=tr("Hide the original model after the split"))
        row = box.row(align=True)
        row.operator(PreviewPartColors.bl_idname,
                     text=tr(PreviewPartColors.bl_label))
        row.operator(CheckReferenceAndTarget.bl_idname, text="?", icon='QUESTION')
        box.label(text=tr("Press ? when a split seems to do nothing."), icon='INFO')
        row = box.row(align=True)
        row.scale_y = 1.5
        row.operator(SplitTargetByReference.bl_idname,
                     text=tr(SplitTargetByReference.bl_label))

        # -- Weight transfer ---------------------------------------------
        box = layout.box()
        box.label(text=tr("4  Weight Transfer"), icon='GROUP_VERTEX')
        column = box.column(align=True)
        column.prop(scene, "mimi_part_split_transfer_mode", text=tr("Sampling"))
        column.prop(scene, "mimi_part_split_clean_weights",
                    text=tr("Clean and limit influences"))
        if scene.mimi_part_split_clean_weights:
            column.prop(scene, "mimi_part_split_max_influences",
                        text=tr("Maximum Influence"))
            column.prop(scene, "mimi_part_split_min_weight", text=tr("Minimum Weight"))
        row = box.row(align=True)
        row.scale_y = 1.4
        row.operator(TransferWeightsToParts.bl_idname,
                     text=tr(TransferWeightsToParts.bl_label))
        # The transfer drops the target's own rig on purpose, because the game
        # only accepts the reference bone names. Saying so before the click
        # keeps a user from losing a working rig without warning.
        box.label(text=tr("Groups no reference part owns are removed."), icon='INFO')
        box.label(text=tr("Parts without a reference source keep their own groups."),
                  icon='BLANK1')

        # -- Audit --------------------------------------------------------
        box = layout.box()
        box.label(text=tr("5  Check"), icon='CHECKMARK')
        box.operator(AuditGroupCentroids.bl_idname,
                     text=tr(AuditGroupCentroids.bl_label))

        # -- Last report --------------------------------------------------
        report = scene.mimi_part_split_report
        if report:
            box = layout.box()
            box.label(text=tr("Last Report"), icon='TEXT')
            column = box.column(align=True)
            lines = report.split("\n")
            for line in lines[:_REPORT_LINE_LIMIT]:
                column.label(text=line)
            if len(lines) > _REPORT_LINE_LIMIT:
                column.label(text=tr("... {count} more line(s)").format(
                    count=len(lines) - _REPORT_LINE_LIMIT))


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

_OPERATORS = (
    RecordReferenceParts,
    CollectReferenceParts,
    ClearReferenceParts,
    PreviewPartColors,
    CheckReferenceAndTarget,
    SplitSelectedModel,
    SplitTargetByReference,
    TransferWeightsToParts,
    AuditGroupCentroids,
)


def _matching_items(self, context):
    """Return the three matching mode entries with translated captions."""
    return [
        (MATCH_SURFACE, tr("Nearest Surface"),
         tr("Match by the distance to the reference surface; the border follows "
            "the reference shape")),
        (MATCH_VERTEX, tr("Nearest Vertex"),
         tr("Match by the distance to the reference vertices; cheaper but noisier")),
        (MATCH_CENTER, tr("Nearest Centre"),
         tr("Match by the distance to the reference bounding box centre; only for "
            "parts that are far apart")),
    ]


def _transfer_items(self, context):
    """Return the two weight sampling entries with translated captions."""
    return [
        (MATCH_SURFACE, tr("Nearest Surface"),
         tr("Blend the three vertices of the closest reference triangle")),
        (MATCH_VERTEX, tr("Nearest Vertex"),
         tr("Copy the weights of the closest reference vertex without blending")),
    ]


def register():
    """Register the operators, the panel and the scene properties."""
    for operator in _OPERATORS:
        bpy.utils.register_class(operator)
    bpy.utils.register_class(MIMIPanelPartSplit)

    # The reference list is stored as names separated by "|", which keeps the
    # whole state inside the .blend without a custom property group.
    bpy.types.Scene.mimi_part_split_sources = StringProperty(
        name="Reference Parts",
        description="Object names of the reference parts, one per line",
        default="",
    )
    bpy.types.Scene.mimi_part_split_target = PointerProperty(
        type=bpy.types.Object,
        name="Target Model",
        description="Model that is cut into the reference part layout",
        poll=lambda self, obj: obj.type == 'MESH',
    )
    bpy.types.Scene.mimi_part_split_mode = EnumProperty(
        name="Matching",
        description="How a target vertex picks the reference part it belongs to",
        items=_matching_items,
        # A dynamic items callback cannot take a string default: Blender keeps
        # the saved identifier and uses the first entry for a new scene, and
        # the first entry of `_matching_items` is the surface mode on purpose.
    )
    bpy.types.Scene.mimi_part_split_max_distance = FloatProperty(
        name="Maximum Distance",
        description=(
            "Vertices whose nearest reference part is farther than this are "
            "counted in the report. With exactly one reference part they are "
            "labelled as the rest part. Zero disables the rule"
        ),
        default=0.0,
        min=0.0,
        precision=4,
        unit='LENGTH',
    )
    bpy.types.Scene.mimi_part_split_smoothing = IntProperty(
        name="Border Smoothing",
        description=(
            "How many smoothing passes run over the distance fields near the "
            "border; a higher value gives a straighter border. Zero keeps the "
            "raw per-vertex assignment"
        ),
        default=8,
        min=0,
        max=32,
    )
    bpy.types.Scene.mimi_part_split_merge_islands = BoolProperty(
        name="Merge Small Islands",
        description=(
            "Merge tiny islands of one part into the surrounding part, which "
            "turns a fragmented border into one clean seam"
        ),
        default=True,
    )
    bpy.types.Scene.mimi_part_split_island_min_faces = IntProperty(
        name="Island Size Limit",
        description=(
            "Islands smaller than this face count are merged into the "
            "surrounding part; a real small part on the model needs a lower "
            "value"
        ),
        default=20,
        min=1,
        max=500,
    )
    bpy.types.Scene.mimi_part_split_name_format = StringProperty(
        name="Name Format",
        description=(
            "Name of every part; {b} is the target name, {a} the reference part "
            "name and {i} the one based part number"
        ),
        default="{b}__{a}",
    )
    bpy.types.Scene.mimi_part_split_copy_modifiers = BoolProperty(
        name="Copy Modifiers",
        description=(
            "Copy the target modifier stack onto every rebuilt part, so an "
            "Armature modifier keeps deforming the part"
        ),
        default=True,
    )
    bpy.types.Scene.mimi_part_split_shrink_materials = BoolProperty(
        name="Shrink Material Slots",
        description=(
            "Keep only the material slots a part really uses, instead of "
            "carrying every material of the whole model"
        ),
        default=True,
    )
    bpy.types.Scene.mimi_part_split_hide_original = BoolProperty(
        name="Hide Original",
        description=(
            "Hide the target model after a rebuilt split; the Edit Mode path "
            "turns the target itself into the first part, so it is never hidden"
        ),
        default=True,
    )
    bpy.types.Scene.mimi_part_split_auto_transfer = BoolProperty(
        name="Auto Transfer",
        description="Transfer the reference weights immediately after a split",
        default=True,
    )
    bpy.types.Scene.mimi_part_split_transfer_mode = EnumProperty(
        name="Sampling",
        description="How the reference weights are sampled at a target vertex",
        items=_transfer_items,
        # Same reason as the matching property above: the first entry is the
        # default and a dynamic callback cannot carry a string default.
    )
    bpy.types.Scene.mimi_part_split_clean_weights = BoolProperty(
        name="Clean Weights",
        description=(
            "Drop tiny weights, cap the influence count per vertex and "
            "normalize the result after the transfer"
        ),
        default=True,
    )
    bpy.types.Scene.mimi_part_split_max_influences = IntProperty(
        name="Maximum Influence",
        description="Maximum number of bones per vertex; the game exporter keeps four",
        default=4,
        min=1,
        max=16,
    )
    bpy.types.Scene.mimi_part_split_min_weight = FloatProperty(
        name="Minimum Weight",
        description="Weights below this value are dropped after the transfer",
        default=0.0001,
        min=0.0,
        max=0.5,
        precision=6,
    )
    bpy.types.Scene.mimi_part_split_report = StringProperty(
        name="Part Split Report",
        description="Report written by the last part split action",
        default="",
    )


def unregister():
    """Unregister the panel, the operators and every scene property."""
    bpy.utils.unregister_class(MIMIPanelPartSplit)
    for operator in reversed(_OPERATORS):
        bpy.utils.unregister_class(operator)

    del bpy.types.Scene.mimi_part_split_report
    del bpy.types.Scene.mimi_part_split_min_weight
    del bpy.types.Scene.mimi_part_split_max_influences
    del bpy.types.Scene.mimi_part_split_clean_weights
    del bpy.types.Scene.mimi_part_split_transfer_mode
    del bpy.types.Scene.mimi_part_split_auto_transfer
    del bpy.types.Scene.mimi_part_split_hide_original
    del bpy.types.Scene.mimi_part_split_shrink_materials
    del bpy.types.Scene.mimi_part_split_copy_modifiers
    del bpy.types.Scene.mimi_part_split_name_format
    del bpy.types.Scene.mimi_part_split_island_min_faces
    del bpy.types.Scene.mimi_part_split_merge_islands
    del bpy.types.Scene.mimi_part_split_smoothing
    del bpy.types.Scene.mimi_part_split_max_distance
    del bpy.types.Scene.mimi_part_split_mode
    del bpy.types.Scene.mimi_part_split_target
    del bpy.types.Scene.mimi_part_split_sources

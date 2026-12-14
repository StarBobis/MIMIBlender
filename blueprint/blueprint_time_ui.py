"""Shared RNA properties, operators and UI helpers for dynamic mod nodes.

All three dynamic mod nodes (DrawIndex, Position.buf, ShapeKey) share:
- Per-segment frame length editing backed by one CollectionProperty
  (``frame_segments``) as the single source of truth.
- One-shot trigger end behavior (``trigger_end_mode`` + ``trigger_hold_frame``)
  so a play-once animation can either reset or hold any chosen frame.
- Clear programmatic helpers so both humans in Blender and AI automation
  clients can read summaries and update timing deterministically.
"""
# Architecture notes for maintainers:
# - One PropertyGroup (MIMIAnimationSegmentItem) backs all three dynamic nodes.
# - The segment label uses "label" instead of "name" so Blender's built-in
#   PropertyGroup.name never shadows or duplicates the editable RNA field.
# - Inline per-socket / per-weight frame_length fields are stateless proxies
#   reading and writing node.frame_segments, guaranteeing zero drift.
# - Operators accept explicit tree_name and node_name parameters so both UI
#   buttons and headless/MCP Python callers can invoke them reliably.
# - Operators keep the "mimi.time_switch_" prefix so collaboration.py wraps
#   their execution context automatically on AI-bound blueprint trees.
# - UI draw helpers surface invalid ranges, overlaps and out-of-range hold
#   targets immediately with red error labels even while boxes are collapsed.
# - Hold-frame feedback resolves the real linked mesh name or shape weight so
#   artists never have to count sockets mentally to verify the ending pose.
# - Resetting segments clears only node.frame_segments; links and sockets stay.
# - Adding a segment from the UI picks the next uncovered range automatically.
# - Removing the last frame trims trailing segments so saved trees stay clean.
# - Every UI label routes through tr() for English, Simplified and Traditional
#   Chinese parity verified by tools/check_i18n.py.
# - Static enum items keep rna.describe metadata context-independent for AI.
# - Property ranges match common/m_time_timeline.py so RNA and export agree.
# - Undo support is enabled on every operator via bl_options REGISTER + UNDO.
# - Node helper methods delegate here so all three nodes share exact behavior.
# - Programmatic set_frame_segment splits or trims existing overlaps cleanly.
# - Inline frame_length proxies never allocate extra ID properties on sockets.
# - Copy/paste and .blend library save/load persist frame_segments natively.
# - Summary metrics recompute on each draw without caching stale frame counts.
# - Collapsed segment boxes still display total base frames and total seconds.
# - Per-segment cards display span x length = base frames and wall-clock seconds.
# - Object List fan-out links resolve the exact item name for hold previews.
# - Multi-linked frame sockets display the first source name plus a "+N" suffix.
# - Empty hold-frame sockets display an explicit "(empty)" hint to prevent errors.
# - Trigger mode hides Start Enabled because one-shot animations start disarmed.
# - Loop mode hides After Playback and Hold Frame to keep the node uncluttered.
# - Registration order places this module right before the dynamic mod nodes.
# - Unregistration runs in reverse order so add-on reloads leave no stale RNA.
# - All code avoids clever syntax so non-specialists can read and maintain it.
# - No disk I/O or global scene mutations occur inside draw or helper calls.
# - Automation inspection reads get_node_timeline_summary() for live AI parity.
# - Errors reported on the node match the exact codes enforced by blueprint.validate.
import bpy

from ..common.m_time_timeline import (
    DEFAULT_FRAME_LENGTH,
    MAX_FRAME_LENGTH,
    MIN_FRAME_LENGTH,
    extract_segment_specs,
    get_frame_length_from_segments,
    inspect_timeline_config,
    trim_segments_after_remove,
    update_segments_for_frame,
)
from ..i18n.i18n import I18nOperator, tr


# Node bl_idnames that carry timeline segments and trigger end controls.
DYNAMIC_MOD_NODE_IDNAMES = (
    "MIMINode_TimeSwitch",
    "MIMINode_TimePosSwitch",
    "MIMINode_TimeShapeKey",
)

# Socket-based dynamic mod nodes whose frame inputs render inline length boxes.
SOCKET_TIMELINE_NODE_IDNAMES = (
    "MIMINode_TimeSwitch",
    "MIMINode_TimePosSwitch",
)


def trigger_end_mode_items():
    """Return translated EnumProperty items for one-shot end behavior."""
    # Declared via helper so all three dynamic mod nodes expose identical
    # enum identifiers ("RESET", "HOLD_LAST", "HOLD_FRAME") and help texts.
    # Static tuples also keep rna.describe enum discovery context-independent.
    return [
        (
            "RESET",
            tr("Reset to Initial"),
            tr("After playing once, return to the initial idle state (frame 0 / base Position / weight 0)"),
        ),
        (
            "HOLD_LAST",
            tr("Hold Last Frame"),
            tr("After playing once, stay on the last frame until the trigger key is pressed again"),
        ),
        (
            "HOLD_FRAME",
            tr("Hold Specific Frame"),
            tr("After playing once, stay on the chosen 0-based frame index until the trigger key is pressed again"),
        ),
    ]


class MIMIAnimationSegmentItem(bpy.types.PropertyGroup):
    """One inclusive frame range with a shared per-frame length."""

    # Optional label helps both human artists and AI scripts name sections
    # such as "Intro", "SlowMotion" or "EndPose". Using "label" instead of
    # "name" avoids colliding with PropertyGroup's built-in name slot.
    label: bpy.props.StringProperty(
        name=tr("Segment Name"),
        description=tr("Optional label for this animation segment (for example Intro or SlowMo)"),
        default="",
    )  # type: ignore
    # Inclusive 0-based start index; bounds are validated at export/validate
    # time rather than clamped here so AI batch builds can grow sockets later.
    start_frame: bpy.props.IntProperty(
        name=tr("Start"),
        description=tr("First 0-based frame index in this segment (inclusive)"),
        default=0,
        min=0,
    )  # type: ignore
    # Inclusive 0-based end index; start_frame == end_frame targets one frame.
    end_frame: bpy.props.IntProperty(
        name=tr("End"),
        description=tr("Last 0-based frame index in this segment (inclusive)"),
        default=0,
        min=0,
    )  # type: ignore
    # Base-frame length per frame in this range (1.0 = base FPS, 2.0 = slower).
    frame_length: bpy.props.FloatProperty(
        name=tr("Length"),
        description=tr(
            "Length of each frame in this segment, in base frames "
            "(1.0 = normal speed, 2.0 = twice as slow, 0.5 = twice as fast)"
        ),
        default=DEFAULT_FRAME_LENGTH,
        min=MIN_FRAME_LENGTH,
        max=MAX_FRAME_LENGTH,
        soft_min=0.1,
        soft_max=120.0,
        step=10,
        precision=2,
    )  # type: ignore


def get_timeline_frame_count(node) -> int:
    """Return how many frames a dynamic mod node currently defines."""
    # ShapeKey nodes store frames in weights; mesh/position nodes use inputs.
    if getattr(node, "bl_idname", "") == "MIMINode_TimeShapeKey":
        return len(getattr(node, "weights", ()))
    return len(getattr(node, "inputs", ()))


def write_segments_to_node(node, segment_dicts):
    """Replace node.frame_segments cleanly from a list of plain dicts."""
    # Clear and repopulate in order so Blender undo records one clean edit.
    segments = node.frame_segments
    segments.clear()
    for spec in segment_dicts:
        item = segments.add()
        item.label = str(spec.get("label", spec.get("name", "")) or "")
        item.start_frame = int(spec["start_frame"])
        item.end_frame = int(spec["end_frame"])
        item.frame_length = float(spec["frame_length"])


def get_node_frame_length(node, frame_index: int) -> float:
    """Read the effective base-frame length of one frame from node.frame_segments."""
    # Tolerate legacy or partial nodes without frame_segments gracefully.
    if node is None or not hasattr(node, "frame_segments"):
        return DEFAULT_FRAME_LENGTH
    return get_frame_length_from_segments(node.frame_segments, frame_index)


def set_node_frame_length(node, frame_index: int, new_length: float):
    """Update one frame's length inside node.frame_segments cleanly."""
    # Delegate splitting and coalescing to the pure-Python timeline module.
    if node is None or not hasattr(node, "frame_segments"):
        return
    updated = update_segments_for_frame(node.frame_segments, int(frame_index), float(new_length))
    write_segments_to_node(node, updated)


def set_node_frame_segment(node, start_frame: int, end_frame: int, frame_length: float, label: str = ""):
    """Assign a frame length to an inclusive frame range without creating overlaps.

    Existing segments overlapping [start_frame, end_frame] are trimmed or split
    automatically so script/AI callers can adjust ranges incrementally.
    """
    start = int(start_frame)
    end = int(end_frame)
    # Validate basic ordering immediately before touching Blender RNA data.
    if start < 0 or end < start:
        raise ValueError("Segment start_frame must be >= 0 and <= end_frame")
    kept = []
    for spec in extract_segment_specs(node.frame_segments):
        old_start = int(spec["start_frame"])
        old_end = int(spec["end_frame"])
        old_len = float(spec["frame_length"])
        old_label = str(spec["label"] or "")
        # Keep non-overlapping portions of earlier segments intact.
        if old_end < start or old_start > end:
            kept.append({
                "label": old_label,
                "start_frame": old_start,
                "end_frame": old_end,
                "frame_length": old_len,
            })
            continue
        # Preserve the left remainder when the new range trims the tail.
        if old_start < start:
            kept.append({
                "label": old_label,
                "start_frame": old_start,
                "end_frame": start - 1,
                "frame_length": old_len,
            })
        # Preserve the right remainder when the new range trims the head.
        if old_end > end:
            kept.append({
                "label": old_label,
                "start_frame": end + 1,
                "end_frame": old_end,
                "frame_length": old_len,
            })
    # Keep labeled segments even at 1.0, while unlabeled 1.0 resets to default.
    if label or abs(float(frame_length) - DEFAULT_FRAME_LENGTH) > 1e-6:
        kept.append({
            "label": str(label or ""),
            "start_frame": start,
            "end_frame": end,
            "frame_length": float(frame_length),
        })
    # Keep segments ordered by start frame for predictable display and diffs.
    kept.sort(key=lambda item: (item["start_frame"], item["end_frame"]))
    write_segments_to_node(node, kept)


def clear_node_frame_segments(node):
    """Clear all custom frame segments so every frame runs at 1.0 length."""
    if node is not None and hasattr(node, "frame_segments"):
        node.frame_segments.clear()


def trim_node_frame_segments(node):
    """Trim trailing segments after removing the last frame from a node."""
    # Prevents leaving an out-of-range segment when the user clicks Remove.
    if node is None or not hasattr(node, "frame_segments"):
        return
    frame_count = get_timeline_frame_count(node)
    trimmed = trim_segments_after_remove(node.frame_segments, frame_count)
    write_segments_to_node(node, trimmed)


def get_node_timeline_summary(node) -> dict:
    """Build a structured timing summary for UI labels and AI inspection."""
    # Shared call guarantees UI labels and AI validation never disagree.
    return inspect_timeline_config(
        frame_count=get_timeline_frame_count(node),
        fps=float(getattr(node, "fps", 60.0)),
        playback_mode=str(getattr(node, "playback_mode", "LOOP") or "LOOP"),
        toggle_key=str(getattr(node, "toggle_key", "") or ""),
        trigger_end_mode=str(getattr(node, "trigger_end_mode", "RESET") or "RESET"),
        trigger_hold_frame=int(getattr(node, "trigger_hold_frame", 0)),
        segments=getattr(node, "frame_segments", ()),
    )


def _describe_linked_source(link) -> str:
    """Return a concise human-readable name for the node linked into a frame socket."""
    source_node = getattr(link, "from_node", None)
    if source_node is None:
        return ""
    bl_idname = getattr(source_node, "bl_idname", "")
    # Object Info nodes expose the linked mesh object name directly.
    if bl_idname == "MIMINode_Object_Info":
        return str(getattr(source_node, "object_name", "") or source_node.label or source_node.name)
    # Object List fan-out outputs map 1-to-1 to object_items[output_index - 1].
    if bl_idname == "MIMINode_Object_List":
        outputs = list(getattr(source_node, "outputs", ()))
        from_socket = getattr(link, "from_socket", None)
        if from_socket in outputs:
            output_index = outputs.index(from_socket)
            if output_index > 0 and output_index - 1 < len(source_node.object_items):
                item = source_node.object_items[output_index - 1]
                ref = getattr(item, "object_ref", None)
                return ref.name if ref is not None else str(getattr(item, "object_name", "") or source_node.name)
        return str(source_node.label or source_node.name)
    # Fall back to the upstream node label or internal name for groups/switches.
    return str(getattr(source_node, "label", "") or getattr(source_node, "name", ""))


def describe_hold_frame_target(node, frame_index: int) -> str:
    """Describe what mesh or weight sits at the chosen hold frame index."""
    # ShapeKey nodes preview the exact target weight value at that frame.
    if getattr(node, "bl_idname", "") == "MIMINode_TimeShapeKey":
        if 0 <= frame_index < len(node.weights):
            weight = float(node.weights[frame_index].weight)
            return tr("Frame {index} (weight {weight:.2f})").format(index=frame_index, weight=weight)
        return tr("Frame {index}").format(index=frame_index)

    # Mesh/Position nodes inspect the linked upstream object name(s).
    inputs = getattr(node, "inputs", ())
    if not (0 <= frame_index < len(inputs)):
        return tr("Frame {index}").format(index=frame_index)
    socket = inputs[frame_index]
    links = list(getattr(socket, "links", ()))
    if not links:
        return tr("Frame {index} (empty)").format(index=frame_index)
    first_name = _describe_linked_source(links[0])
    # Summarize multi-input sockets concisely without overflowing node width.
    if len(links) > 1:
        return tr("Frame {index} ({name} +{more})").format(
            index=frame_index,
            name=first_name,
            more=len(links) - 1,
        )
    if first_name:
        return tr("Frame {index} ({name})").format(index=frame_index, name=first_name)
    return tr("Frame {index}").format(index=frame_index)


def _resolve_target_node(operator, context):
    """Resolve the operator's target dynamic mod node by tree/node name."""
    # Explicit tree_name supports headless/MCP invocation without active editors.
    tree = bpy.data.node_groups.get(operator.tree_name) if operator.tree_name else None
    if tree is None:
        space = getattr(context, "space_data", None)
        tree = getattr(space, "edit_tree", None) or getattr(space, "node_tree", None)
    if tree is None:
        return None, None
    node = tree.nodes.get(operator.node_name) if operator.node_name else None
    if node is None or getattr(node, "bl_idname", "") not in DYNAMIC_MOD_NODE_IDNAMES:
        return tree, None
    return tree, node


class MMT_OT_TimeSwitch_AddSegment(I18nOperator):
    """Add a frame-length segment to a dynamic mod node."""

    bl_idname = "mimi.time_switch_add_segment"
    bl_label = "Add Frame Segment"
    bl_options = {"REGISTER", "UNDO"}

    # Explicit target identifiers keep operator calls safe from UI focus changes.
    tree_name: bpy.props.StringProperty(default="")  # type: ignore
    node_name: bpy.props.StringProperty(default="")  # type: ignore
    segment_name: bpy.props.StringProperty(default="")  # type: ignore
    # -1 signals automatic range picking when clicked from the node UI button.
    start_frame: bpy.props.IntProperty(default=-1, min=-1)  # type: ignore
    end_frame: bpy.props.IntProperty(default=-1, min=-1)  # type: ignore
    frame_length: bpy.props.FloatProperty(
        default=2.0,
        min=MIN_FRAME_LENGTH,
        max=MAX_FRAME_LENGTH,
    )  # type: ignore

    def execute(self, context):
        tree, node = _resolve_target_node(self, context)
        if node is None:
            return {"CANCELLED"}
        frame_count = get_timeline_frame_count(node)
        last_frame = max(frame_count - 1, 0)
        # Explicit ranges replace/split cleanly; UI clicks pick the next free span.
        if self.start_frame >= 0 and self.end_frame >= self.start_frame:
            set_node_frame_segment(
                node,
                self.start_frame,
                self.end_frame,
                self.frame_length,
                self.segment_name,
            )
        else:
            # Pick the first uncovered frame range so clicking "+" repeatedly
            # creates consecutive, non-overlapping segments automatically.
            covered = set()
            for seg in node.frame_segments:
                if seg.start_frame <= seg.end_frame:
                    covered.update(range(seg.start_frame, seg.end_frame + 1))
            first_free = next((idx for idx in range(frame_count) if idx not in covered), None)
            if first_free is None:
                start = last_frame
                end = last_frame
            else:
                start = first_free
                end = first_free
                while end + 1 < frame_count and (end + 1) not in covered:
                    end += 1
            item = node.frame_segments.add()
            item.label = self.segment_name
            item.start_frame = start
            item.end_frame = end
            item.frame_length = float(self.frame_length)
        # Expand the segment editor so the newly added row is visible at once.
        node.show_frame_segments = True
        tree.update_tag()
        return {"FINISHED"}


class MMT_OT_TimeSwitch_RemoveSegment(I18nOperator):
    """Remove one frame-length segment from a dynamic mod node."""

    bl_idname = "mimi.time_switch_remove_segment"
    bl_label = "Remove Frame Segment"
    bl_options = {"REGISTER", "UNDO"}

    tree_name: bpy.props.StringProperty(default="")  # type: ignore
    node_name: bpy.props.StringProperty(default="")  # type: ignore
    # -1 removes the last segment when no explicit row index is supplied.
    segment_index: bpy.props.IntProperty(default=-1, min=-1)  # type: ignore

    def execute(self, context):
        tree, node = _resolve_target_node(self, context)
        if node is None or len(node.frame_segments) == 0:
            return {"CANCELLED"}
        index = self.segment_index if self.segment_index >= 0 else len(node.frame_segments) - 1
        if 0 <= index < len(node.frame_segments):
            node.frame_segments.remove(index)
            tree.update_tag()
            return {"FINISHED"}
        return {"CANCELLED"}


class MMT_OT_TimeSwitch_ResetSegments(I18nOperator):
    """Reset every frame length of a dynamic mod node back to 1.0."""

    bl_idname = "mimi.time_switch_reset_segments"
    bl_label = "Reset Frame Lengths"
    bl_options = {"REGISTER", "UNDO"}

    tree_name: bpy.props.StringProperty(default="")  # type: ignore
    node_name: bpy.props.StringProperty(default="")  # type: ignore

    def execute(self, context):
        tree, node = _resolve_target_node(self, context)
        if node is None:
            return {"CANCELLED"}
        # Restores uniform 1.0 timing without modifying sockets or connections.
        clear_node_frame_segments(node)
        tree.update_tag()
        return {"FINISHED"}


def draw_trigger_end_controls(node, layout, mode_kind: str):
    """Draw trigger-mode key, end-hold selector and live target feedback."""
    is_trigger = node.playback_mode == "TRIGGER"
    has_key = bool(str(node.toggle_key or "").strip())

    # Rename the key input dynamically so trigger vs loop roles stay obvious.
    layout.prop(
        node,
        "toggle_key",
        text=tr("Trigger Key") if is_trigger else tr("Animation Toggle Key"),
    )

    # Loop mode keeps Start Enabled and off-behavior guidance unchanged.
    if not is_trigger:
        controls = layout.column()
        controls.enabled = has_key
        controls.prop(node, "start_enabled", text=tr("Start Enabled"))
        if has_key:
            if mode_kind == "position":
                layout.label(text=tr("When off: restore base Position"), icon="INFO")
            elif mode_kind == "shapekey":
                layout.label(text=tr("When off: set shape weight to 0"), icon="INFO")
            else:
                layout.label(text=tr("When off: show frame 0"), icon="INFO")
        return

    # One-shot trigger mode controls: where playback stops after one full pass.
    layout.prop(node, "trigger_end_mode", text=tr("After Playback"))
    if node.trigger_end_mode == "HOLD_FRAME":
        layout.prop(node, "trigger_hold_frame", text=tr("Hold Frame"))

    # Warn right on the node if the mandatory trigger key is still blank.
    if not has_key:
        layout.label(text=tr("Enter a Trigger Key for one-shot playback"), icon="ERROR")
        return

    frame_count = get_timeline_frame_count(node)
    # Reset mode preserves the existing concise one-line status hint.
    if node.trigger_end_mode == "RESET":
        if mode_kind == "position":
            layout.label(text=tr("Press: play once, then restore base Position"), icon="INFO")
        elif mode_kind == "shapekey":
            layout.label(text=tr("Press: play once, then weight returns to 0"), icon="INFO")
        else:
            layout.label(text=tr("Press: play once from frame 0"), icon="INFO")
        return

    # Hold modes require at least one frame to point at.
    if frame_count <= 0:
        layout.label(text=tr("Add at least 1 frame to hold after playback"), icon="ERROR")
        return

    # Validate explicit hold frame bounds inline before the user exports.
    if node.trigger_end_mode == "HOLD_LAST":
        hold_index = frame_count - 1
    else:
        hold_index = int(node.trigger_hold_frame)
        if hold_index < 0 or hold_index >= frame_count:
            layout.label(
                text=tr("Hold Frame out of range (0..{max})").format(max=frame_count - 1),
                icon="ERROR",
            )
            return

    # Show the real linked object or shape weight that will stay on screen.
    target_text = describe_hold_frame_target(node, hold_index)
    layout.label(text=tr("After playback: hold {target}").format(target=target_text), icon="INFO")


def draw_frame_segments_box(node, layout):
    """Draw the collapsible segment-duration editor and live timeline summary."""
    summary = get_node_timeline_summary(node)
    frame_count = summary["frame_count"]
    seg_count = len(node.frame_segments)
    tree = getattr(node, "id_data", None)
    tree_name = tree.name if tree is not None else ""

    # Header row holds the foldout toggle plus quick Add and Reset buttons.
    box = layout.box()
    header = box.row(align=True)
    header.prop(
        node,
        "show_frame_segments",
        text=tr("Frame Segments ({count})").format(count=seg_count),
        icon="DISCLOSURE_TRI_DOWN" if node.show_frame_segments else "DISCLOSURE_TRI_RIGHT",
        emboss=False,
    )
    op_add = header.operator("mimi.time_switch_add_segment", text="", icon="ADD")
    op_add.tree_name = tree_name
    op_add.node_name = node.name
    # Reset stays greyed out when all frames are already at default 1.0 length.
    reset_col = header.row(align=True)
    reset_col.enabled = seg_count > 0
    op_reset = reset_col.operator("mimi.time_switch_reset_segments", text="", icon="LOOP_BACK")
    op_reset.tree_name = tree_name
    op_reset.node_name = node.name

    # Show live total duration even while collapsed so users immediately see
    # the impact of changing FPS, socket counts, or individual frame lengths.
    if frame_count > 0:
        box.label(
            text=tr("{frames} frame(s) | {total:.2f} base frames ({seconds:.2f}s)").format(
                frames=frame_count,
                total=summary["total_base_frames"],
                seconds=summary["total_seconds"],
            ),
            icon="TIME",
        )

    # Surface segment errors even while collapsed so invalid ranges are never hidden.
    segment_errors = [err for err in summary["errors"] if err.get("code") == "INVALID_TIMELINE_SEGMENT"]
    if segment_errors and not node.show_frame_segments:
        box.label(text=tr("Invalid frame segment range or overlap"), icon="ERROR")

    if not node.show_frame_segments:
        return

    # Empty state explains both editing paths (segments and inline frame rows).
    if seg_count == 0:
        box.label(text=tr("Default is 1.0 per frame; add segments or edit each frame"), icon="INFO")
        return

    # Map errors by segment index for O(1) inline feedback per card.
    error_by_segment = {err["segment"]: err for err in segment_errors if "segment" in err}
    fps = summary["fps"]
    for index, seg in enumerate(node.frame_segments):
        seg_box = box.box()
        top = seg_box.row(align=True)
        top.prop(seg, "label", text="", placeholder=tr("Segment {index}").format(index=index + 1))
        op_del = top.operator("mimi.time_switch_remove_segment", text="", icon="X")
        op_del.tree_name = tree_name
        op_del.node_name = node.name
        op_del.segment_index = index

        # Keep Start, End and Length aligned on one compact row.
        controls = seg_box.row(align=True)
        controls.prop(seg, "start_frame", text=tr("From"))
        controls.prop(seg, "end_frame", text=tr("To"))
        controls.prop(seg, "frame_length", text=tr("Len"))

        # Show exact per-segment error or live computed duration readout.
        err = error_by_segment.get(index)
        if err is not None:
            if "overlap_segment" in err:
                seg_box.label(
                    text=tr("Overlaps segment {other} at frame {frame}").format(
                        other=err["overlap_segment"] + 1,
                        frame=err["frame"],
                    ),
                    icon="ERROR",
                )
            else:
                seg_box.label(
                    text=tr("Range must stay within 0..{max}").format(max=max(frame_count - 1, 0)),
                    icon="ERROR",
                )
        elif frame_count > 0:
            span = seg.end_frame - seg.start_frame + 1
            total_base = span * float(seg.frame_length)
            seg_box.label(
                text=tr("{span}f x {length:.2f} = {total:.2f}f ({seconds:.2f}s)").format(
                    span=span,
                    length=float(seg.frame_length),
                    total=total_base,
                    seconds=total_base / fps,
                ),
            )


# PropertyGroup must register before any node or operator referencing it.
classes = (
    MIMIAnimationSegmentItem,
    MMT_OT_TimeSwitch_AddSegment,
    MMT_OT_TimeSwitch_RemoveSegment,
    MMT_OT_TimeSwitch_ResetSegments,
)


def register():
    """Register shared dynamic-mod timing PropertyGroup and operators."""
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    """Unregister shared dynamic-mod timing classes in reverse dependency order."""
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

"""Pure-Python timeline duration and trigger-hold helpers for dynamic mods.

This module is intentionally free of bpy so the INI writers, blueprint
parsers, Blender node UIs, AI automation validators and standalone unit
tests all share one single source of truth for:

1. Per-segment / per-frame length resolution (measured in base frames,
   where 1.0 keeps the node's base FPS speed, 2.0 holds twice as long,
   and 0.5 plays twice as fast).
2. Run-length compression of adjacent equal-length frames into compact
   segments so 3Dmigoto INI code stays small even for long baked timelines.
3. Single-frame editing synchronized cleanly back into the segment list
   (splitting enclosing ranges and merging adjacent unnamed equal runs).
4. One-shot (Key Trigger) end behavior: reset to initial state, hold the
   last frame, or hold a specific frame index after playback finishes.
"""
# Design contract and invariants:
# - Every timeline frame defaults to 1.0 base frame when no segment mentions it.
# - Base frames scale uniformly with the node's FPS: seconds = frame_length / fps.
# - A single uniform run of 1.0 frames produces the exact legacy one-line INI.
# - Segment ranges are inclusive [start_frame, end_frame] using 0-based indices.
# - Overlapping segments are explicit errors rather than silent last-writer-wins.
# - Out-of-range segment bounds or hold frames are explicit errors, never clamped.
# - Blender stores FloatProperty values in IEEE 754 float32 precision.
# - Minimum length validation therefore tolerates float32 rounding of 0.01.
# - Adjacent frames with matching lengths merge into one uniform-speed run.
# - Cumulative frame sums are divided by fps once to avoid stepping drift.
# - Single-frame edits split enclosing segments while preserving sibling labels.
# - Adjacent unlabeled single-frame edits with identical lengths coalesce cleanly.
# - Setting a frame back to 1.0 removes redundant unlabeled default segments.
# - Removing trailing sockets trims trailing segments so saved trees stay valid.
# - One-shot trigger end modes are normalized to reset, hold_last or hold_frame.
# - Missing properties on legacy blend files always fall back to reset and 1.0.
# - Inspection helpers never raise on user-in-progress UI edits; they report data.
# - All returned structures are plain finite JSON-compatible Python containers.
# - Keeping this logic bpy-free lets pure-Python INI tests run without Blender.
# - Shared-alias consistency checks compare expanded per-state durations directly.
# - Trigger hold frames are verified against both branch count and LCM state count.
# - Single-frame segments emit constant assignments without unnecessary division.
# - Multi-frame runs emit explicit lower and upper bounds against float32 rounding.
# - The last segment uses an else branch so cycle boundaries never drop a draw.
# - All numeric inputs reject booleans because Python bool subclasses int.
# - Non-finite numbers (NaN, +/-Inf) are rejected before reaching INI writers.
# - Segment lists remain ordered by start_frame after every programmatic update.
# - Named segments keep their label even when split around an edited inner frame.
# - Resetting all segments clears custom timing without altering links or sockets.
# - Re-baking replaces the whole frame layout and clears stale segment bounds.
# - AI clients read the exact same inspect_timeline_config dict as the node UI.
# - Every validation error uses a stable uppercase code for machine handling.
# - Human-readable messages still accompany every code for direct UI reporting.
# - This module performs no file I/O and holds no mutable global state.
import math


# Standard timing bounds shared by RNA metadata, export checks and AI schemas.
# Blender stores FloatProperty values as float32, so validation allows a tiny
# float32 tolerance below MIN_FRAME_LENGTH when checking minimum values.
DEFAULT_FRAME_LENGTH = 1.0
MIN_FRAME_LENGTH = 0.01
MAX_FRAME_LENGTH = 100000.0
_MIN_LENGTH_TOLERANCE = 1e-6
_EQUAL_LENGTH_TOLERANCE = 1e-6

# Normalized lowercase tokens used internally by M_Key and the INI writers.
# Blender EnumProperty identifiers use the uppercase equivalents.
TRIGGER_END_RESET = "reset"
TRIGGER_END_HOLD_LAST = "hold_last"
TRIGGER_END_HOLD_FRAME = "hold_frame"
VALID_TRIGGER_END_MODES = (
    TRIGGER_END_RESET,
    TRIGGER_END_HOLD_LAST,
    TRIGGER_END_HOLD_FRAME,
)


def normalize_trigger_end_mode(raw_mode) -> str:
    """Normalize a node or model trigger-end setting into a lowercase token."""
    # Older saved blend files have no trigger_end_mode property; default to
    # reset so every historical one-shot trigger keeps its exact behavior.
    mode = str(raw_mode or TRIGGER_END_RESET).strip().lower()
    # Reject unknown identifiers loudly instead of falling back silently.
    if mode not in VALID_TRIGGER_END_MODES:
        raise ValueError(
            "Trigger end behavior must be Reset, Hold Last Frame, or Hold Specific Frame"
        )
    return mode


def resolve_trigger_hold_frame(trigger_end_mode, trigger_hold_frame, frame_count: int):
    """Return the 0-based frame held after one-shot playback, or None for reset.

    Returns:
        None when the timeline resets to its initial idle state.
        int in [0, frame_count - 1] when the timeline stays on a frame.
    """
    # Reject booleans explicitly because Python treats bool as a subclass of int.
    if not isinstance(frame_count, int) or isinstance(frame_count, bool) or frame_count < 1:
        raise ValueError("Animation timeline must have at least 1 frame")
    mode = normalize_trigger_end_mode(trigger_end_mode)
    # Reset mode clears back to idle state (frame 0 / base Position / weight 0).
    if mode == TRIGGER_END_RESET:
        return None
    # Hold-last automatically follows socket additions, removals, or rebaking.
    if mode == TRIGGER_END_HOLD_LAST:
        return frame_count - 1
    # Validate explicit hold-frame indices strictly instead of clamping,
    # because silent clamping hides typos in both manual and AI configs.
    if isinstance(trigger_hold_frame, bool):
        raise ValueError("Trigger hold frame must be an integer frame index")
    try:
        index = int(trigger_hold_frame)
    except (TypeError, ValueError) as error:
        raise ValueError("Trigger hold frame must be an integer frame index") from error
    # Ensure fractional floats like 1.5 are never truncated silently into 1.
    if float(trigger_hold_frame) != float(index):
        raise ValueError("Trigger hold frame must be an integer frame index")
    if index < 0 or index >= frame_count:
        raise ValueError(
            "Trigger hold frame " + str(index) + " is out of range (expected 0.."
            + str(frame_count - 1) + ")"
        )
    return index


def extract_segment_specs(segments) -> list[dict]:
    """Read segment records from Blender PropertyGroups or plain dicts.

    Accepting both forms keeps Blender nodes, unit tests and JSON automation
    callers aligned without duplicating parsing code.
    """
    specs = []
    # Iterate defensively over None or empty collections.
    for raw in segments or ():
        if isinstance(raw, dict):
            # Prefer label while still accepting legacy dict inputs using name.
            label = str(raw.get("label", raw.get("name", "")) or "")
            start_frame = raw.get("start_frame", 0)
            end_frame = raw.get("end_frame", 0)
            frame_length = raw.get("frame_length", DEFAULT_FRAME_LENGTH)
        else:
            # Read Blender PropertyGroup attributes without mutating the owner.
            label = str(getattr(raw, "label", getattr(raw, "name", "")) or "")
            start_frame = getattr(raw, "start_frame", 0)
            end_frame = getattr(raw, "end_frame", 0)
            frame_length = getattr(raw, "frame_length", DEFAULT_FRAME_LENGTH)
        specs.append({
            "label": label,
            "start_frame": start_frame,
            "end_frame": end_frame,
            "frame_length": frame_length,
        })
    return specs


def validate_frame_length_value(frame_length, label: str = "Frame length") -> float:
    """Validate one frame length value and return it as a finite float."""
    # Booleans are never valid numeric durations even though int(True) == 1.
    if isinstance(frame_length, bool):
        raise ValueError(label + " must be a finite number")
    try:
        value = float(frame_length)
    except (TypeError, ValueError) as error:
        raise ValueError(label + " must be a finite number") from error
    # Guard against NaN and infinities that would break INI math expressions.
    if not math.isfinite(value):
        raise ValueError(label + " must be a finite number")
    # Allow a tiny tolerance for Blender's float32 storage of MIN_FRAME_LENGTH.
    if value < MIN_FRAME_LENGTH - _MIN_LENGTH_TOLERANCE or value > MAX_FRAME_LENGTH:
        raise ValueError(
            label + " must be between " + str(MIN_FRAME_LENGTH) + " and "
            + str(MAX_FRAME_LENGTH)
        )
    return value


def resolve_frame_lengths(frame_count: int, segments) -> list[float]:
    """Expand validated segment rules into one frame length per timeline frame.

    Frames not covered by any segment keep DEFAULT_FRAME_LENGTH (1.0).
    Overlapping, reversed, or out-of-range segments raise ValueError so
    neither manual edits nor AI patches can silently override one another.
    """
    if not isinstance(frame_count, int) or isinstance(frame_count, bool) or frame_count < 1:
        raise ValueError("Animation timeline must have at least 1 frame")
    # Initialize every frame to the default 1.0 base-frame duration.
    lengths = [DEFAULT_FRAME_LENGTH] * frame_count
    # Track which segment index already claimed each frame so overlaps report
    # both the conflicting segment and the colliding frame clearly.
    claimed_by = {}
    for seg_index, spec in enumerate(extract_segment_specs(segments)):
        raw_start = spec["start_frame"]
        raw_end = spec["end_frame"]
        # Validate that both bounds are non-boolean integers.
        if isinstance(raw_start, bool) or isinstance(raw_end, bool):
            raise ValueError("Segment " + str(seg_index) + " frame bounds must be integers")
        try:
            start = int(raw_start)
            end = int(raw_end)
        except (TypeError, ValueError) as error:
            raise ValueError("Segment " + str(seg_index) + " frame bounds must be integers") from error
        # Reject negative indices, reversed ranges and out-of-bounds endpoints.
        if start < 0 or end < 0:
            raise ValueError("Segment " + str(seg_index) + " frame indices cannot be negative")
        if start > end:
            raise ValueError(
                "Segment " + str(seg_index) + " start frame (" + str(start)
                + ") cannot be greater than end frame (" + str(end) + ")"
            )
        if end >= frame_count:
            raise ValueError(
                "Segment " + str(seg_index) + " end frame (" + str(end)
                + ") exceeds the last frame (" + str(frame_count - 1) + ")"
            )
        # Validate the segment's frame length before claiming any frames.
        length = validate_frame_length_value(
            spec["frame_length"],
            "Segment " + str(seg_index) + " frame length",
        )
        for frame_index in range(start, end + 1):
            # Overlapping ranges are ambiguous and must fail deterministically.
            if frame_index in claimed_by:
                raise ValueError(
                    "Segment " + str(seg_index) + " overlaps segment "
                    + str(claimed_by[frame_index]) + " at frame " + str(frame_index)
                )
            claimed_by[frame_index] = seg_index
            lengths[frame_index] = length
    return lengths


def validate_frame_durations_list(frame_count: int, frame_durations) -> list[float]:
    """Validate an explicit per-frame duration list, or return all-1.0 defaults."""
    if not isinstance(frame_count, int) or isinstance(frame_count, bool) or frame_count < 1:
        raise ValueError("Animation timeline must have at least 1 frame")
    # Empty list preserves backward compatibility for callers that omit timings.
    if not frame_durations:
        return [DEFAULT_FRAME_LENGTH] * frame_count
    # Explicit lists must supply exactly one duration per timeline state.
    if len(frame_durations) != frame_count:
        raise ValueError(
            "Animation frame duration count (" + str(len(frame_durations))
            + ") must match frame count (" + str(frame_count) + ")"
        )
    return [
        validate_frame_length_value(value, "Frame " + str(index) + " length")
        for index, value in enumerate(frame_durations)
    ]


def is_uniform_unit_durations(frame_durations) -> bool:
    """Return True when every frame keeps the default 1.0 base-frame length."""
    # Empty or all-1.0 lists select the exact legacy single-line INI path.
    return all(
        abs(float(value) - DEFAULT_FRAME_LENGTH) <= _EQUAL_LENGTH_TOLERANCE
        for value in (frame_durations or ())
    )


def compress_duration_runs(frame_durations, fps: float) -> dict:
    """Merge adjacent equal-length frames into uniform-speed runs.

    Using cumulative frame sums divided by fps avoids incremental floating
    point drift across long timelines.
    """
    # Keep FPS inside the same finite safe range enforced by M_Key.
    if not math.isfinite(fps) or not 1e-6 <= fps <= 1e6:
        raise ValueError("Animation FPS must be finite and between 0.000001 and 1000000")
    durations = validate_frame_durations_list(len(frame_durations), frame_durations)
    runs = []
    cumulative_frames = 0.0
    index = 0
    total_count = len(durations)
    # Run-length encode adjacent frames that share the same length within tolerance.
    while index < total_count:
        run_length = durations[index]
        run_start = index
        while (
            index + 1 < total_count
            and abs(durations[index + 1] - run_length) <= _EQUAL_LENGTH_TOLERANCE
        ):
            index += 1
        run_end = index
        run_count = run_end - run_start + 1
        start_frames = cumulative_frames
        cumulative_frames += run_length * run_count
        # Compute run endpoints directly from cumulative base frames divided by fps.
        runs.append({
            "start_frame": run_start,
            "end_frame": run_end,
            "count": run_count,
            "frame_length": run_length,
            "step_seconds": run_length / fps,
            "start_seconds": start_frames / fps,
            "end_seconds": cumulative_frames / fps,
        })
        index += 1
    return {
        "runs": runs,
        "total_base_frames": cumulative_frames,
        "total_seconds": cumulative_frames / fps,
        "is_uniform_unit": (
            len(runs) == 1
            and abs(runs[0]["frame_length"] - DEFAULT_FRAME_LENGTH) <= _EQUAL_LENGTH_TOLERANCE
        ),
    }


def get_frame_length_from_segments(segments, frame_index: int) -> float:
    """Return the effective frame length of one frame from segment specs.

    This read helper is used by the Blender UI while the user is editing,
    so it tolerates temporary invalid/out-of-range segments safely instead
    of throwing inside a draw callback.
    """
    # Scan segments in order; return the first valid match or default 1.0.
    for spec in extract_segment_specs(segments):
        try:
            start = int(spec["start_frame"])
            end = int(spec["end_frame"])
            length = float(spec["frame_length"])
        except (TypeError, ValueError):
            continue
        if start <= frame_index <= end and math.isfinite(length) and length > 0.0:
            return length
    return DEFAULT_FRAME_LENGTH


def update_segments_for_frame(segments, frame_index: int, new_length: float) -> list[dict]:
    """Return an updated segment list after changing one single frame's length.

    Preserves all other frames and named segments:
    - Any existing segment containing frame_index is split around it.
    - Default length (1.0) leaves the frame uncovered so the list stays tidy.
    - Adjacent unnamed segments with matching lengths merge automatically.
    """
    length = validate_frame_length_value(new_length, "Frame length")
    updated = []
    for spec in extract_segment_specs(segments):
        start = int(spec["start_frame"])
        end = int(spec["end_frame"])
        seg_length = float(spec["frame_length"])
        label = str(spec["label"] or "")
        # Leave malformed or unrelated entries untouched rather than silently
        # discarding other ranges the user is still editing.
        if start > end or frame_index < start or frame_index > end:
            updated.append({
                "label": label,
                "start_frame": start,
                "end_frame": end,
                "frame_length": seg_length,
            })
            continue
        # Keep the left portion of an enclosing segment before frame_index.
        if start < frame_index:
            updated.append({
                "label": label,
                "start_frame": start,
                "end_frame": frame_index - 1,
                "frame_length": seg_length,
            })
        # Keep the right portion of an enclosing segment after frame_index.
        if end > frame_index:
            updated.append({
                "label": label,
                "start_frame": frame_index + 1,
                "end_frame": end,
                "frame_length": seg_length,
            })
    # Only record non-default lengths so setting a frame back to 1.0 cleans up.
    if abs(length - DEFAULT_FRAME_LENGTH) > _EQUAL_LENGTH_TOLERANCE:
        updated.append({
            "label": "",
            "start_frame": int(frame_index),
            "end_frame": int(frame_index),
            "frame_length": length,
        })
    # Sort by range start and coalesce adjacent unlabeled equal-length ranges so
    # repeated per-frame edits stay compact for both humans and AI readers.
    updated.sort(key=lambda item: (item["start_frame"], item["end_frame"]))
    merged = []
    for item in updated:
        if (
            merged
            and not merged[-1]["label"]
            and not item["label"]
            and merged[-1]["start_frame"] <= merged[-1]["end_frame"]
            and item["start_frame"] <= item["end_frame"]
            and merged[-1]["end_frame"] + 1 == item["start_frame"]
            and abs(merged[-1]["frame_length"] - item["frame_length"]) <= _EQUAL_LENGTH_TOLERANCE
        ):
            merged[-1]["end_frame"] = item["end_frame"]
        else:
            merged.append(item)
    return merged


def trim_segments_after_remove(segments, new_frame_count: int) -> list[dict]:
    """Drop or shrink trailing segments when the last frame socket is removed."""
    # An empty timeline cannot retain any valid frame range.
    if new_frame_count <= 0:
        return []
    last_frame = new_frame_count - 1
    trimmed = []
    for spec in extract_segment_specs(segments):
        start = int(spec["start_frame"])
        end = int(spec["end_frame"])
        # Drop segments that started at or past the removed trailing frame.
        if start > last_frame:
            continue
        # Clamp segments whose tail extended into the removed frame.
        trimmed.append({
            "label": str(spec["label"] or ""),
            "start_frame": start,
            "end_frame": min(end, last_frame),
            "frame_length": float(spec["frame_length"]),
        })
    return trimmed


def inspect_timeline_config(
    frame_count: int,
    fps: float,
    playback_mode: str = "LOOP",
    toggle_key: str = "",
    trigger_end_mode: str = "RESET",
    trigger_hold_frame: int = 0,
    segments=(),
) -> dict:
    """Validate and summarize a timeline configuration without raising.

    Used by both the Blender node UI (for inline warnings and totals) and the
    automation inspection/validation layer (for machine-readable diagnostics).
    """
    errors = []
    # Normalize playback mode and record an error if an unsupported token appears.
    normalized_mode = str(playback_mode or "LOOP").strip().lower()
    if normalized_mode not in ("loop", "trigger"):
        errors.append({
            "code": "INVALID_PLAYBACK_MODE",
            "message": "Playback mode must be Loop or Key Trigger",
        })
        normalized_mode = "loop"

    # Trigger playback requires a non-empty key binding to start playback.
    normalized_key = " ".join(str(toggle_key or "").upper().split())
    if normalized_mode == "trigger" and not normalized_key:
        errors.append({
            "code": "MISSING_TRIGGER_KEY",
            "message": "Key Trigger playback requires a trigger key",
        })

    # Validate FPS while keeping a safe fallback so summary math stays finite.
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or not math.isfinite(fps) or not 1e-6 <= fps <= 1e6:
        errors.append({
            "code": "INVALID_FPS",
            "message": "Animation FPS must be finite and between 0.000001 and 1000000",
        })
        safe_fps = 60.0
    else:
        safe_fps = float(fps)

    # Collect per-segment errors individually so the user or AI sees every
    # broken segment at once instead of fixing them one reload at a time.
    lengths = [DEFAULT_FRAME_LENGTH] * max(frame_count, 0)
    claimed_by = {}
    for seg_index, spec in enumerate(extract_segment_specs(segments)):
        raw_start = spec["start_frame"]
        raw_end = spec["end_frame"]
        raw_length = spec["frame_length"]
        # Check integer bounds before computing ranges.
        if isinstance(raw_start, bool) or isinstance(raw_end, bool):
            errors.append({
                "code": "INVALID_TIMELINE_SEGMENT",
                "segment": seg_index,
                "message": "Segment frame bounds must be integers",
            })
            continue
        start = int(raw_start)
        end = int(raw_end)
        # Empty timelines cannot satisfy any segment range.
        if frame_count <= 0:
            errors.append({
                "code": "INVALID_TIMELINE_SEGMENT",
                "segment": seg_index,
                "message": "Segment has no frames to target",
            })
            continue
        # Report reversed or out-of-range segments with exact bounds.
        if start < 0 or end < 0 or start > end or end >= frame_count:
            errors.append({
                "code": "INVALID_TIMELINE_SEGMENT",
                "segment": seg_index,
                "start_frame": start,
                "end_frame": end,
                "message": "Segment range " + str(start) + ".." + str(end)
                + " is outside 0.." + str(frame_count - 1),
            })
            continue
        # Validate the length value for this segment.
        try:
            length = validate_frame_length_value(raw_length, "Segment frame length")
        except ValueError as error:
            errors.append({
                "code": "INVALID_TIMELINE_SEGMENT",
                "segment": seg_index,
                "message": str(error),
            })
            continue
        # Detect overlaps against any previously validated segment.
        overlap_frame = None
        overlap_other = None
        for frame_index in range(start, end + 1):
            if frame_index in claimed_by:
                overlap_frame = frame_index
                overlap_other = claimed_by[frame_index]
                break
        if overlap_frame is not None:
            errors.append({
                "code": "INVALID_TIMELINE_SEGMENT",
                "segment": seg_index,
                "overlap_segment": overlap_other,
                "frame": overlap_frame,
                "message": "Segment " + str(seg_index) + " overlaps segment "
                + str(overlap_other) + " at frame " + str(overlap_frame),
            })
            continue
        # Record this valid segment's frame coverage and effective lengths.
        for frame_index in range(start, end + 1):
            claimed_by[frame_index] = seg_index
            lengths[frame_index] = length

    # Resolve the one-shot hold frame target when in trigger mode.
    resolved_hold = None
    if normalized_mode == "trigger" and frame_count > 0:
        try:
            resolved_hold = resolve_trigger_hold_frame(
                trigger_end_mode,
                trigger_hold_frame,
                frame_count,
            )
        except ValueError as error:
            errors.append({
                "code": "INVALID_TRIGGER_HOLD_FRAME",
                "message": str(error),
            })
    elif normalized_mode == "trigger" and frame_count <= 0:
        try:
            mode = normalize_trigger_end_mode(trigger_end_mode)
            if mode == TRIGGER_END_HOLD_FRAME:
                errors.append({
                    "code": "INVALID_TRIGGER_HOLD_FRAME",
                    "message": "Trigger hold frame has no frames to target",
                })
        except ValueError as error:
            errors.append({
                "code": "INVALID_TRIGGER_HOLD_FRAME",
                "message": str(error),
            })

    # Compress valid effective lengths into compact runs for total timing display.
    if frame_count > 0:
        compressed = compress_duration_runs(lengths, safe_fps)
        runs = compressed["runs"]
        total_base_frames = compressed["total_base_frames"]
        total_seconds = compressed["total_seconds"]
    else:
        runs = []
        total_base_frames = 0.0
        total_seconds = 0.0

    # Return a plain JSON-safe summary shared by node UIs and AI inspection.
    return {
        "valid": not errors,
        "errors": errors,
        "frame_count": int(frame_count),
        "fps": safe_fps,
        "playback_mode": normalized_mode,
        "trigger_end_mode": str(trigger_end_mode or "RESET").strip().lower(),
        "resolved_hold_frame": resolved_hold,
        "total_base_frames": total_base_frames,
        "total_seconds": total_seconds,
        "runs": [
            {
                "start_frame": run["start_frame"],
                "end_frame": run["end_frame"],
                "frame_length": run["frame_length"],
                "start_seconds": run["start_seconds"],
                "end_seconds": run["end_seconds"],
            }
            for run in runs
        ],
    }

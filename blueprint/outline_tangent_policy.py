"""Per-Submesh outline and TANGENT recalculation policy for the simplified blueprint node.

This module owns the preset choices and Submesh row resolution for
``MIMINode_Outline_Tangent_Recalc`` without importing ``bpy``.

* **GIMI (Genshin Impact)**: checked Submeshes force-recalculate ``TANGENT``
  using ``BODY`` (geometric weld auto-selection with angle fallback) or ``HAIR``
  (including stored-normal candidates with angle fallback).  Unchecked Submeshes
  keep their imported attributes.
* **HIMI (Honkai Impact 3rd)**: checked Submeshes recalculate using one of
  three user presets: ``HIMI_1_0`` (smooth outline normal in ``TANGENT``),
  ``HIMI_2_0`` (Unity split real tangent in ``TANGENT`` + smooth outline normal
  in ``COLOR.rgb`` preserving alpha), or ``HIMI_2_0_TANGENT_ONLY`` (real tangent
  in ``TANGENT``, keeping ``COLOR`` untouched).  Unchecked Submeshes keep their
  imported attributes.
* **SRMI (Honkai: Star Rail)**: built-in default export automatically measures
  and rebuilds ``TANGENT`` (defaulting to ``SMOOTH_POLY_ANGLE`` in Blender) with
  Lagrange ``handedness_w``, so no blueprint node is required.
* **ZZMI / ZZMIDX12 (Zenless Zone Zero)**: MikkTSpace ``TANGENT`` is already
  built-in during vertex parsing.
"""

from ..utils import himi_tangent, srmi_tangent, tangent_weld
from .gimi_tangent_policy import part_for_names


NODE_ID = "MIMINode_Outline_Tangent_Recalc"

GIMI_BODY = "BODY"
GIMI_HAIR = "HAIR"
GIMI_MODES = (GIMI_BODY, GIMI_HAIR)

HIMI_1_0 = himi_tangent.PRESET_1_0
HIMI_2_0 = himi_tangent.PRESET_2_0
HIMI_2_0_TANGENT_ONLY = himi_tangent.PRESET_2_0_TANGENT_ONLY
HIMI_MODES = himi_tangent.SIMPLE_PRESETS

WWMI_COLOR1_OCT = "WWMI_COLOR1_OCT"

DEFAULT_AUTO_MIN_SHARE = 0.5


def collect_recalc_nodes(root_tree):
    """Return every active Outline & TANGENT Recalc node in ``root_tree`` and groups."""
    node_list = []
    visited_tree_ids = set()

    def visit_tree(tree):
        if tree is None:
            return
        tree_id = id(tree)
        if tree_id in visited_tree_ids:
            return
        visited_tree_ids.add(tree_id)
        for node in getattr(tree, "nodes", []):
            if getattr(node, "bl_idname", "") != NODE_ID:
                continue
            if getattr(node, "mute", False):
                continue
            if not getattr(node, "enabled", True):
                continue
            node_list.append(node)
        for node in getattr(tree, "nodes", []):
            visit_tree(getattr(node, "node_tree", None))

    visit_tree(root_tree)
    return node_list


def find_row(nodes, submesh_name, display_str=""):
    """Return ``(node, row, duplicate_count)`` for one Submesh across active nodes."""
    matches = []
    for node in nodes or ():
        for row in getattr(node, "rows", []):
            row_name = str(getattr(row, "submesh_name", "") or "")
            if not row_name:
                continue
            if row_name == submesh_name or (display_str and row_name == display_str):
                matches.append((node, row))
    if not matches:
        return None, None, 0
    return matches[0][0], matches[0][1], len(matches) - 1


def resolve_options(submesh_name, display_str, object_names, nodes, preset):
    """Return the per-Submesh rebuild option dict, or ``{}`` when no rebuild applies."""
    if preset == "SRMI":
        return {
            "policy": srmi_tangent.POLICY_AUTO,
            "w_mode": srmi_tangent.W_HANDEDNESS,
            "auto_min_share": srmi_tangent.DEFAULT_MIN_SHARE,
            "measure": True,
            "report_sink": {
                "submesh": submesh_name,
                "display": display_str,
                "objects": [str(name) for name in (object_names or ())],
            },
        }

    if preset not in ("GIMI", "HIMI", "WWMI"):
        return {}

    _node, row, _dups = find_row(nodes, submesh_name, display_str)
    if row is None or not bool(getattr(row, "enabled", False)):
        return {}

    sink = {
        "submesh": submesh_name,
        "display": display_str,
        "objects": [str(name) for name in (object_names or ())],
    }

    if preset == "WWMI":
        return {
            "policy": WWMI_COLOR1_OCT,
            "report_sink": sink,
        }

    if preset == "GIMI":
        mode = getattr(row, "gimi_mode", GIMI_BODY)
        policy_name = tangent_weld.POLICY_HAIR if mode == GIMI_HAIR else tangent_weld.POLICY_AUTO
        return {
            "policy": policy_name,
            "weld": "BITWISE",
            "precision": 8,
            "w_mode": "GAME_MINUS_ONE",
            "auto_min_share": DEFAULT_AUTO_MIN_SHARE,
            "measure": True,
            "report_sink": sink,
        }

    # HIMI
    himi_mode = getattr(row, "himi_mode", HIMI_2_0)
    if himi_mode not in HIMI_MODES:
        himi_mode = HIMI_2_0
    return {
        "policy": himi_mode,
        "report_sink": sink,
    }

"""Per-Submesh TANGENT policy of the GIMI preset.

The node that owns these rows is socketless: the object traversal of a
blueprint never reaches it, so this module collects it separately, exactly the
way the interaction deformation and the WWMI mod info nodes are collected.

A row is normally one choice: is this Submesh hair or body.  The part decides
which verified rule the Submesh exports with, because the measured hair
channels are authored and take contributions from faces that are not shipped,
so a rebuild would replace shipped data with an approximation.  Everything
else - the weld key, the precision, the fourth component and a rule pinned by
hand - lives behind the advanced panel of the node and never has to be touched
for an ordinary export.

The name tokens below only *prefill* that choice and label the report.  The
measured rule is that the weight mode belongs to the individual mesh, not to
the character and not to the body part, so a name never selects a weight
family; the measurement does, and the row shows what it decided.

This module never imports ``bpy``; the node module owns the UI.
"""

from ..utils import tangent_weld


# The node id the collector looks for.
NODE_ID = "MIMINode_GIMI_Tangent_Policy"

# Row policy that keeps the blueprint-level behaviour of the Generate Mod node.
POLICY_INHERIT = "INHERIT"

# Every policy a row may pin by hand.  INHERIT is the only one that is not a
# rebuild: it leaves the Submesh on the blueprint-level path untouched.
ROW_POLICIES = (POLICY_INHERIT,) + tangent_weld.MANUAL_POLICIES

# The two parts the simple view of the node offers per Submesh.  BODY is first
# because a callback based enum list only allows an integer default, so the
# first entry is what a new row starts with.
PART_BODY = "BODY"
PART_HAIR = "HAIR"
PARTS = (PART_BODY, PART_HAIR)

# Default share of positions a candidate must reproduce within 1e-5 chord
# before AUTO is willing to call the rule established for that Submesh.
#
# The measured GIMI avatar cohort splits cleanly: meshes whose channel a weld
# family really reproduces reach 0.85 and more, and meshes the game generated
# from a polygon source stay at 0.30 and below.  0.5 sits in that gap, so the
# default never replaces an exact shipped channel with an approximation.
# Lower it only when an edited mesh should be rebuilt rather than kept.
DEFAULT_AUTO_MIN_SHARE = 0.5

# Name tokens used only to label a Submesh in the report.  The game's mesh
# object names are the only descriptive text a Submesh carries: the workspace
# names themselves are "[LOD.]DrawIB-Component[.alias]".
HAIR_TOKENS = ("hair", "bang", "braid", "ponytail", "twintail", "ahoge", "fringe")
BODY_TOKENS = (
    "body", "face", "head", "eye", "brow", "lash", "mouth", "teeth", "tongue",
    "skin", "torso", "arm", "leg", "hand", "foot", "cloth", "dress", "skirt",
    "coat", "shirt", "pants", "shoe", "boot", "glove", "neck", "ear", "nose",
    "lip", "cheek", "chest", "waist", "hip", "knee", "finger", "toe", "wing",
    "tail", "hat", "cap", "belt", "collar", "sleeve", "sock", "stocking",
)

# Submesh classes reported back to the node.
CLASS_HAIR = "HAIR"
CLASS_BODY = "BODY"
CLASS_OTHER = "OTHER"
CLASS_MIXED = "MIXED"


def collect_policy_nodes(root_tree):
    """Return every policy node of the tree and of its groups.

    The nodes are socketless, so they are not reached by the object traversal.
    A muted or disabled node behaves like every other muted blueprint node.
    """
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
        # A group can hold its own nodes, so the groups are visited too.
        for node in getattr(tree, "nodes", []):
            visit_tree(getattr(node, "node_tree", None))

    visit_tree(root_tree)
    return node_list


def classify_objects(object_names):
    """Label one Submesh from the object names of its draw calls.

    ``HAIR`` / ``BODY`` / ``OTHER`` / ``MIXED``.  The label is a hint for the
    user and for the report grouping; it never selects an algorithm.
    """
    classes = set()
    for name in object_names:
        lowered = str(name or "").lower()
        if any(token in lowered for token in HAIR_TOKENS):
            classes.add(CLASS_HAIR)
        elif any(token in lowered for token in BODY_TOKENS):
            classes.add(CLASS_BODY)
        else:
            classes.add(CLASS_OTHER)
    if len(classes) == 1:
        return classes.pop()
    return CLASS_MIXED if classes else CLASS_OTHER


def part_for_names(object_names):
    """Return the part a new row starts with for these object names.

    Only a name that reads as hair starts a row on hair; everything else,
    including a Submesh that holds both kinds, starts on body.  The user can
    change it, and the measurement never overwrites the choice.
    """
    return PART_HAIR if classify_objects(object_names) == CLASS_HAIR else PART_BODY


def part_policy(part):
    """Return the verified policy one part of the simple view stands for.

    BODY measures the imported channel and rebuilds it with the family that
    reproduces it.  HAIR keeps the imported channel, because the measured hair
    channels are authored and take contributions from faces that are not
    shipped.
    """
    return tangent_weld.POLICY_HAIR if part == PART_HAIR else tangent_weld.POLICY_AUTO


def find_row(nodes, submesh_name, display_str=""):
    """Return ``(node, row, duplicate_count)`` for one Submesh.

    A row matches on the Submesh name first and on the post-alias display name
    second, because both spellings appear in the workspace list.  When several
    rows match, the first one wins and the caller is told how many were ignored.
    """
    matches = []
    for node in nodes:
        for row in getattr(node, "rows", []):
            row_name = str(getattr(row, "submesh_name", "") or "")
            if not row_name:
                continue
            if row_name == submesh_name or (display_str and row_name == display_str):
                matches.append((node, row))
    if not matches:
        return None, None, 0
    return matches[0][0], matches[0][1], len(matches) - 1


def resolve_options(base_options, submesh_name, display_str, object_names, nodes,
                    measure_all=False):
    """Return the option dict one SubMeshModel must export with.

    The blueprint-level dict is never mutated: every Submesh gets its own copy,
    because the caller hands the same dict to every SubMeshModel otherwise and
    one in-place edit would leak into all of them.
    """
    options = dict(base_options or {})
    if measure_all:
        # The Measure button scores every Submesh without writing anything.
        options["policy"] = tangent_weld.POLICY_AUTO
        options["measure_only"] = True
        options["report_sink"] = _new_sink(submesh_name, display_str, object_names)
        return options

    node, row, duplicates = find_row(nodes, submesh_name, display_str)
    if row is None:
        return options
    if getattr(row, "manual_policy", False):
        # The advanced panel is in charge of this row, so the pinned rule wins
        # and INHERIT still means "leave this Submesh on the blueprint path".
        policy = getattr(row, "policy", POLICY_INHERIT)
        if policy == POLICY_INHERIT:
            return options
        options["policy"] = policy
    else:
        # The simple view: the part the user picked decides the rule.
        options["policy"] = part_policy(getattr(row, "part", PART_BODY))

    options["weld"] = getattr(row, "weld", "BITWISE")
    options["precision"] = int(getattr(row, "precision", 8))
    options["w_mode"] = getattr(row, "w_mode", "GAME_MINUS_ONE")
    options["auto_min_share"] = float(getattr(node, "auto_min_share", DEFAULT_AUTO_MIN_SHARE))
    options["measure"] = bool(getattr(node, "measure_on_export", True))
    sink = _new_sink(submesh_name, display_str, object_names)
    if duplicates:
        sink["duplicate_rows"] = duplicates
    options["report_sink"] = sink
    return options


def _new_sink(submesh_name, display_str, object_names):
    """Return the per-Submesh report container the rebuild fills in."""
    return {
        "submesh": submesh_name,
        "display": display_str,
        "objects": [str(name) for name in object_names],
        "class": classify_objects(object_names),
    }


def finalize_report(report):
    """Turn a raw measurement into the fields the node row displays.

    ``recommended_policy`` is what the measurement supports, which is not
    necessarily what the row asked for: AUTO and an explicit family both get a
    recommendation, so a user can see that a pinned policy is not the one the
    data supports.

    ``no_reference`` separates the two reasons a row can come back without an
    established rule.  A mesh with no imported channel was never scored, so the
    default family was written without evidence; a mesh that was scored and
    failed keeps its imported bytes.  Both end up "not established", but only
    the second one is a statement about the data.
    """
    if not report:
        return report
    best = report.get("best")
    reference = bool(report.get("reference"))
    min_share = float(report.get("auto_min_share", DEFAULT_AUTO_MIN_SHARE))
    report["no_reference"] = not reference
    if not reference or best is None:
        report["established"] = False
        report["recommended_policy"] = tangent_weld.WEIGHTS[0]
        report["recommended_weld"] = "BITWISE"
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report

    report["established"] = bool(best["exact"] >= min_share)
    report["recommended_policy"] = best["policy"]
    report["recommended_weld"] = best["weld"]
    report["recommended_exact"] = float(best["exact"])
    report["recommended_median"] = float(best["median"])
    return report


def write_report(nodes, report, create_missing=False, prefer_node=None):
    """Write one measurement back into the row that owns the Submesh.

    ``create_missing`` is only used by the Measure button: a normal export
    never adds rows to a blueprint.  ``prefer_node`` receives a row that had to
    be created, so the node the user clicked grows its own list.
    """
    if not report or not report.get("submesh"):
        return None
    finalize_report(report)
    node, row, _duplicates = find_row(nodes, report["submesh"], report.get("display", ""))
    if row is None:
        if not create_missing:
            return None
        node = prefer_node or (nodes[0] if nodes else None)
        if node is None:
            return None
        row = node.rows.add()
        row.submesh_name = report["submesh"]
        # A row the Measure button had to create starts on the part its object
        # names read as, or on the class the report already carries when it has
        # no names; the user can still change it afterwards.
        row.part = part_for_names(report.get("objects") or [report.get("class", "")])
    row.submesh_class = report.get("class", CLASS_OTHER)
    row.measured = True
    row.established = bool(report.get("established"))
    # Remember whether anything was actually scored, so the hint can tell a
    # mesh with no imported channel apart from a channel no rule reproduces.
    row.has_reference = not bool(report.get("no_reference"))
    row.recommended_policy = report.get("recommended_policy", "")
    row.recommended_weld = report.get("recommended_weld", "")
    row.recommended_exact = float(report.get("recommended_exact", 0.0))
    row.recommended_median = float(report.get("recommended_median", 0.0))
    row.last_report = format_report(report)
    return row


def format_report(report):
    """Return the technical dump of one Submesh measurement.

    Numbers and policy ids only, so the text needs no translation and stays
    comparable with the offline verification output.
    """
    lines = []
    lines.append("submesh %s  class %s  objects %s"
                 % (report.get("submesh", ""), report.get("class", ""),
                    ",".join(report.get("objects", []))))
    lines.append("requested %s  used %s  weld %s  weights %s  w_mode %s  written %s"
                 % (report.get("policy_requested", ""), report.get("policy_used", ""),
                    report.get("weld", ""), report.get("weights", ""),
                    report.get("w_mode", ""), bool(report.get("written"))))
    lines.append("vertices %d  triangles %d  positions %d  reference %s"
                 % (int(report.get("vertices", 0)), int(report.get("triangles", 0)),
                    int(report.get("positions", 0)), bool(report.get("reference"))))
    if report.get("w_histogram"):
        lines.append("stored w %s" % report["w_histogram"])
    if report.get("zero_sum_positions") or report.get("positions_without_triangles"):
        lines.append("zero-sum positions %d  positions without triangles %d"
                     % (int(report.get("zero_sum_positions", 0)),
                        int(report.get("positions_without_triangles", 0))))
    for row in report.get("candidates", []):
        lines.append("  %-14s %-8s exact %.4f  median %.3e  p90 %.3e  max %.3e"
                     % (row["policy"], row["weld"], row["exact"], row["median"],
                        row["p90"], row["max"]))
    if report.get("best"):
        best = report["best"]
        lines.append("best %s %s exact %.4f median %.3e established %s"
                     % (best["policy"], best["weld"], best["exact"], best["median"],
                        bool(report.get("established"))))
    return "\n".join(lines)


def class_summary(reports):
    """Group the measured Submeshes by class and by recommended policy.

    Returns ``{class: {policy: count}}``; the node uses it to tell the user
    what the hair Submeshes and the body Submeshes each came out as, and
    whether a class follows one rule or several.
    """
    summary = {}
    for report in reports:
        if not report:
            continue
        finalize_report(report)
        submesh_class = report.get("class", CLASS_OTHER)
        policy = report.get("recommended_policy", "") or "-"
        summary.setdefault(submesh_class, {})
        summary[submesh_class][policy] = summary[submesh_class].get(policy, 0) + 1
    return summary

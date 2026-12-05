"""Per-Submesh TANGENT policy rows shared by the HIMI and SRMI nodes.

Both nodes are socketless: the object traversal of a blueprint never reaches
them, so this module collects them separately, exactly the way the GIMI policy
node and the WWMI mod info node are collected.

What a row says
---------------
A row is one Submesh and one rule:

``INHERIT``
    leave the Submesh on the blueprint-level path, so a blueprint without rows
    behaves exactly as it did before these nodes existed;
``AUTO``
    measure the imported channel and rebuild it only when a rule really
    reproduces it, otherwise keep the imported bytes;
``KEEP``
    write nothing at all;
``REBUILD``
    always write, with the best measured rule when there is a reference and the
    default family when there is none;
a family name
    pin one measured rule.

The simple view of the node needs nothing but that dropdown.  The weld key, the
fourth component and the measurement thresholds are properties of the rule
modules, not of the node, so they only appear in the advanced panel.

The Submesh name classification is reused from :mod:`gimi_tangent_policy`: the
name tokens are game agnostic and only label a row in the report.

This module never imports ``bpy``; the node module owns the UI.
"""

from ..utils import himi_tangent, srmi_tangent
from .gimi_tangent_policy import (CLASS_BODY, CLASS_HAIR, CLASS_MIXED, CLASS_OTHER,
                                  classify_objects, find_row)


# Row policy that keeps the blueprint-level behaviour of the Generate Mod node.
POLICY_INHERIT = "INHERIT"

# The node id each preset's policy node registers under.
NODE_IDS = {
    "HIMI": "MIMINode_HIMI_Tangent_Policy",
    "SRMI": "MIMINode_SRMI_Tangent_Policy",
}

# The measured rule module of each preset.
_MODULES = {"HIMI": himi_tangent, "SRMI": srmi_tangent}


def module_for(preset):
    """Return the rule module of one preset."""
    return _MODULES[preset]


def preset_for_node_id(node_id):
    """Return the preset a node id belongs to, or an empty string."""
    for preset, known in NODE_IDS.items():
        if known == node_id:
            return preset
    return ""


def node_id_for(preset):
    """Return the node id one preset registers under."""
    return NODE_IDS[preset]


def row_policies(preset):
    """Every policy a row of this preset may carry, in dropdown order.

    AUTO comes first because a callback based enum list only allows an integer
    default, so the first entry is what a new row starts with.  Keep the order
    stable: an old row stores an integer index.
    """
    module = module_for(preset)
    return ((module.POLICY_AUTO, POLICY_INHERIT, module.POLICY_KEEP, module.POLICY_REBUILD)
            + tuple(module.FAMILIES))


def w_modes(preset):
    """Every fourth-component rule a row of this preset may pin."""
    return tuple(module_for(preset).W_MODES)


def collect_policy_nodes(root_tree, preset):
    """Return every policy node of the tree and of its groups.

    The nodes are socketless, so they are not reached by the object traversal.
    A muted or disabled node behaves like every other muted blueprint node.
    """
    node_id = node_id_for(preset)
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
            if getattr(node, "bl_idname", "") != node_id:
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


def new_sink(submesh_name, display_str, object_names):
    """Return the per-Submesh report container the rebuild fills in."""
    return {
        "submesh": submesh_name,
        "display": display_str,
        "objects": [str(name) for name in object_names],
        "class": classify_objects(object_names),
    }


def resolve_options(base_options, submesh_name, display_str, object_names, nodes, preset,
                    measure_all=False):
    """Return the option dict one SubMeshModel must export with.

    The blueprint-level dict is never mutated: every Submesh gets its own copy,
    because the caller hands the same dict to every SubMeshModel otherwise and
    one in-place edit would leak into all of them.
    """
    options = dict(base_options or {})
    module = module_for(preset)
    if measure_all:
        # The Measure button scores every Submesh without writing anything.
        options["policy"] = module.POLICY_AUTO
        options["measure_only"] = True
        options["report_sink"] = new_sink(submesh_name, display_str, object_names)
        return options

    node, row, duplicates = find_row(nodes, submesh_name, display_str)
    if row is None:
        return options
    policy = getattr(row, "policy", POLICY_INHERIT)
    if policy == POLICY_INHERIT:
        # The row exists but hands the Submesh back to the Generate Mod node.
        return options
    options["policy"] = policy
    options["w_mode"] = getattr(row, "w_mode", module.W_MODES[0])
    options["auto_min_share"] = float(getattr(node, "auto_min_share", module.DEFAULT_MIN_SHARE))
    options["measure"] = bool(getattr(node, "measure_on_export", True))
    sink = new_sink(submesh_name, display_str, object_names)
    if duplicates:
        sink["duplicate_rows"] = duplicates
    options["report_sink"] = sink
    return options


def finalize_report(report, preset):
    """Turn a raw measurement into the fields the node row displays.

    ``recommended_policy`` is what the measurement supports, which is not
    necessarily what the row asked for, so a user can see that a pinned rule is
    not the one the data supports.

    ``no_reference`` separates the two reasons a row can come back without an
    established rule.  A mesh with no imported channel was never scored, so the
    default family was written without evidence; a mesh that was scored and
    failed keeps its imported bytes.  Both end up "not established", but only
    the second one is a statement about the data.

    In every branch the recommendation is what the row really did when nothing
    was measured, so a hint can never claim bytes that were never written.

    ``measure_disabled`` is the third case: the channel is there, but the node
    was told not to measure, so nothing was scored and the bytes were kept.  It
    is reported on its own because blaming the data for it would be wrong.
    """
    if not report:
        return report
    module = module_for(preset)
    best = report.get("best")
    reference = bool(report.get("reference"))
    min_share = float(report.get("auto_min_share", module.DEFAULT_MIN_SHARE))
    report["no_reference"] = not reference
    report["measure_disabled"] = bool(report.get("measure_disabled"))
    if report["measure_disabled"]:
        # Nothing was scored, so no rule may be recommended and no share may be
        # shown.  A row that kept the channel recommends keeping it; a row that
        # was told to write reports what it wrote, so the hint can never claim
        # the imported bytes survived when they did not.
        report["established"] = False
        report["recommended_policy"] = (report.get("policy_used", "")
                                        if report.get("written") else module.POLICY_KEEP)
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report
    if not reference or best is None:
        report["established"] = False
        # Nothing was scored, so no rule may be recommended; report what the row
        # really did, so a hint can never claim bytes that were never written.
        report["recommended_policy"] = (report.get("policy_used", "") if report.get("written")
                                        else module.POLICY_KEEP)
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report

    report["established"] = bool(best["exact"] >= min_share)
    report["recommended_policy"] = best["family"]
    report["recommended_exact"] = float(best["exact"])
    report["recommended_median"] = float(best["median"])
    return report


def write_report(nodes, report, preset, create_missing=False, prefer_node=None):
    """Write one measurement back into the row that owns the Submesh.

    ``create_missing`` is only used by the Measure button: a normal export
    never adds rows to a blueprint.  ``prefer_node`` receives a row that had to
    be created, so the node the user clicked grows its own list.
    """
    if not report or not report.get("submesh"):
        return None
    module = module_for(preset)
    finalize_report(report, preset)
    node, row, _duplicates = find_row(nodes, report["submesh"], report.get("display", ""))
    if row is None:
        if not create_missing:
            return None
        node = prefer_node or (nodes[0] if nodes else None)
        if node is None:
            return None
        row = node.rows.add()
        row.submesh_name = report["submesh"]
        # A row the Measure button had to create starts on the safe default:
        # rebuild only when a rule really reproduces the imported channel.
        row.policy = module.POLICY_AUTO
    row.submesh_class = report.get("class", CLASS_OTHER)
    # The slot family is read from the channel itself, so a Submesh that stores
    # a borrowed outline normal can say so instead of looking like a failure.
    row.slot = report.get("slot", "")
    row.measured = True
    row.established = bool(report.get("established"))
    # Remember whether anything was actually scored, so the hint can tell a
    # mesh with no imported channel apart from a channel no rule reproduces.
    row.has_reference = not bool(report.get("no_reference"))
    # And whether measuring was simply switched off, which is neither of those.
    row.measure_skipped = bool(report.get("measure_disabled"))
    row.recommended_policy = report.get("recommended_policy", "")
    row.recommended_exact = float(report.get("recommended_exact", 0.0))
    row.recommended_median = float(report.get("recommended_median", 0.0))
    row.last_report = format_report(report, preset)
    return row


def format_report(report, preset):
    """Return the technical dump of one Submesh measurement.

    Numbers and rule ids only, so the text needs no translation and stays
    comparable with the offline verification output.
    """
    lines = []
    lines.append("submesh %s  class %s  slot %s  objects %s"
                 % (report.get("submesh", ""), report.get("class", ""),
                    report.get("slot", ""), ",".join(report.get("objects", []))))
    lines.append("requested %s  used %s  w_mode %s  written %s"
                 % (report.get("policy_requested", ""), report.get("policy_used", ""),
                    report.get("w_mode", ""), bool(report.get("written"))))
    lines.append("vertices %d  scored %d  triangles %d  reference %s"
                 % (int(report.get("vertices", 0)), int(report.get("scored", 0)),
                    int(report.get("triangles", 0)), bool(report.get("reference"))))
    if report.get("uv_missing"):
        # The resolved rule needed a UV set this mesh does not carry, so the
        # dump has to say why nothing was written.
        lines.append("uv missing True")
    if report.get("w_histogram"):
        lines.append("stored w %s" % report["w_histogram"])
    for row in report.get("candidates", []):
        # A candidate that copied the imported sign would score itself, so its
        # agreement is not evidence and is printed as n/a instead of 1.0.
        agreement = float(row.get("w_agreement", 0.0))
        lines.append("  %-16s exact %.4f  close %.4f  median %.3e  p90 %.3e  max %.3e  w %s %s"
                     % (row["family"], row["exact"], row["close"], row["median"],
                        row["p90"], row["max"], row.get("w_rule", ""),
                        ("%.4f" % agreement) if agreement == agreement else "n/a"))
    if report.get("best"):
        best = report["best"]
        lines.append("best %s exact %.4f median %.3e established %s"
                     % (best["family"], best["exact"], best["median"],
                        bool(report.get("established"))))
    return "\n".join(lines)


def class_summary(reports, preset):
    """Group the measured Submeshes by class and by recommended rule.

    Returns ``{class: {policy: count}}``; the node groups its own rows the same
    way, so a Submesh no rule reproduces is counted under ``-`` instead of
    under a rule it never followed.
    """
    summary = {}
    for report in reports:
        if not report:
            continue
        finalize_report(report, preset)
        submesh_class = report.get("class", CLASS_OTHER)
        policy = report.get("recommended_policy", "") if report.get("established") else "-"
        summary.setdefault(submesh_class, {})
        summary[submesh_class][policy] = summary[submesh_class].get(policy, 0) + 1
    return summary

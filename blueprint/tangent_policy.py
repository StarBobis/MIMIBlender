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
    score every rule against the imported channel and write the best one, or
    the default family when nothing could be scored;
``REBUILD``
    the same write under its own name.  The export never keeps the imported
    channel, so there is no policy left that could mean "write nothing"; this
    entry stays so a blueprint that named it keeps loading;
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
    stable: an old row stores an integer index.  ``KEEP`` used to be the third
    entry and is gone, so every index after it moved down by one and a row saved
    before that change has to be re-picked by hand.
    """
    module = module_for(preset)
    return ((module.POLICY_AUTO, POLICY_INHERIT, module.POLICY_REBUILD)
            + tuple(module.FAMILIES))


def w_modes(preset):
    """Every fourth-component rule a row of this preset may pin.

    ``KEEP_SOURCE`` is left out on purpose: it would copy the imported sign
    into the export, and the export no longer writes a byte of the imported
    channel.  The rule modules keep the mode for their own derivations, where
    it falls back to the measured rule when no source sign was handed over.
    """
    module = module_for(preset)
    return tuple(mode for mode in module.W_MODES if mode != module.W_KEEP_SOURCE)


# Blender persists a callback EnumProperty as an integer index, so dropping an
# entry from the middle of a dropdown re-labels every row that was saved before
# the change.  A row therefore carries, per dropdown, the layout it was written
# with; the node writes that dropdown's marker whenever the user touches it, and
# a dropdown without the current marker was written by an older list.
#
# The marker is a version and not a flag on purpose: the build that still had
# ``KEEP`` and ``KEEP_SOURCE`` in its dropdowns wrote 1, and its rows store an
# index into a list this build no longer has.  Every marker below the current one
# is therefore read through the legacy list, which is a superset of both.
POLICY_LAYOUT_UNKNOWN = 0
POLICY_LAYOUT_LEGACY = 1
POLICY_LAYOUT_CURRENT = 2

# One marker per dropdown.  They stay separate because touching one dropdown
# says nothing about the list the other one was saved with: a row whose fourth
# component was re-picked still has to have its rule index read through the old
# list.
LAYOUT_KEYS = {"policy": "policy_layout", "w_mode": "w_layout"}


def _stored_index(row, key):
    """Return the integer a row really stores for one dropdown, or None.

    Reading the property would already resolve the index against today's list,
    which is exactly the information a stale row has lost, so the raw stored
    value is what has to be read.  A stand-in that carries the identifier itself
    has no index to read and returns ``None``.
    """
    try:
        raw = row[key]
    except Exception:
        return None
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def legacy_row_policies(preset):
    """The policy dropdown order this build replaced.

    ``KEEP`` sat between ``INHERIT`` and ``REBUILD``, and the source-polygon
    families were appended after it, so this list is a superset of every policy
    list the add-on ever wrote: an index read through it names the same rule for
    a row saved before those families existed and for a row saved with them.
    """
    module = module_for(preset)
    return ((module.POLICY_AUTO, POLICY_INHERIT, module.POLICY_KEEP, module.POLICY_REBUILD)
            + tuple(module.FAMILIES))


def legacy_w_modes(preset):
    """The fourth-component dropdown order this build replaced.

    ``KEEP_SOURCE`` sat second, so every mode behind it moved down by one.
    """
    return tuple(module_for(preset).W_MODES)


def migrate_row(row, preset):
    """Re-read one row whose dropdowns were written by an older rule list.

    An unmarked dropdown stores an index into the list this build replaced, so
    the index is read through that list first.  A rule that still exists is
    written back as itself - a row that pinned ``LEGACY`` keeps pinning
    ``LEGACY`` instead of being reset - and only a rule this build removed
    (``KEEP``, ``KEEP_SOURCE``) or an index no list ever had falls back to the
    measuring policy.  That fallback is what the row reports, because there the
    row really did name something that no longer exists.

    Returns True when a dropdown had to be reset.
    """
    if row is None:
        return False
    module = module_for(preset)
    reset = False
    for key, legacy, current, fallback in (
            ("policy", legacy_row_policies(preset), row_policies(preset), module.POLICY_AUTO),
            ("w_mode", legacy_w_modes(preset), w_modes(preset), module.W_MODES[0])):
        layout_key = LAYOUT_KEYS[key]
        if int(getattr(row, layout_key, POLICY_LAYOUT_UNKNOWN)) == POLICY_LAYOUT_CURRENT:
            continue
        index = _stored_index(row, key)
        if index is None:
            # Not a Blender row: the property already reads as an identifier.
            wanted = getattr(row, key, "")
        else:
            wanted = legacy[index] if 0 <= index < len(legacy) else None
        if wanted in current:
            target = wanted
        else:
            target = fallback
            reset = True
        if getattr(row, key, "") != target:
            setattr(row, key, target)
        try:
            setattr(row, layout_key, POLICY_LAYOUT_CURRENT)
        except Exception:
            # A read-only stand-in (tests, adapters) still resolves the rule.
            pass
    if reset:
        try:
            row.policy_migrated = True
        except Exception:
            pass
    return reset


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
    # A row saved by another rule list stores an index this build reads as a
    # different rule, so it is reset before the export reads it.
    migrate_row(row, preset)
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
    not the one the data supports.  It is also what the row really wrote when
    nothing was scored, so a hint can never claim a rule that never went out.

    ``no_reference`` separates the two reasons a row can come back without an
    established rule.  A mesh with no imported channel was never scored, so the
    default family was written without evidence; a mesh that was scored and
    failed was still written with the best measured rule.  Both end up "not
    established", but only the second one is a statement about the data.

    ``measure_disabled`` is the third case: the channel is there, but the node
    was told not to measure, so nothing was scored and the default family was
    written.  It is reported on its own because blaming the data for it would be
    wrong.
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
        # shown.  The row still wrote, and the hint has to name what it wrote
        # instead of claiming that the imported bytes survived.
        report["established"] = False
        report["recommended_policy"] = report.get("policy_used", "")
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report
    if not reference or best is None:
        report["established"] = False
        # Nothing was scored, so no rule may be recommended; report what the row
        # really did, so a hint can never claim a rule that was never written.
        report["recommended_policy"] = report.get("policy_used", "")
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report

    # The recommendation is the rule an unpinned row would really write: the best
    # candidate whose output kind matches the slot.  A report that never carried
    # that key still recommends its overall best, and a report whose every
    # candidate was of the other kind may not recommend a rule the row did not
    # write - it names what went out instead.
    pick = report["best_for_slot"] if "best_for_slot" in report else best
    if pick is None:
        report["established"] = False
        report["recommended_policy"] = report.get("policy_used", "")
        report["recommended_exact"] = 0.0
        report["recommended_median"] = 0.0
        return report
    report["established"] = bool(pick["exact"] >= min_share)
    report["recommended_policy"] = pick["family"]
    report["recommended_exact"] = float(pick["exact"])
    report["recommended_median"] = float(pick["median"])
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
        # A row the Measure button had to create starts on the default: score the
        # imported channel and write the rule that reproduces it best.
        row.policy = module.POLICY_AUTO
    row.submesh_class = report.get("class", CLASS_OTHER)
    # The slot family is read from the channel itself, so a Submesh that stores
    # a borrowed outline normal can say so instead of looking like a failure.
    row.slot = report.get("slot", "")
    row.measured = True
    row.established = bool(report.get("established"))
    # True when the rule that went out derives the other kind of vector than the
    # slot stores, which only happens when no rule of that kind can be built.
    row.kind_mismatch = bool(report.get("kind_mismatch"))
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
        # A pinned UV-reading rule on a mesh that carries no UV set is the one
        # case that still refuses the export, so the dump has to say why.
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
        # A best rule the export did not write is worth naming: it measured
        # better but derives the other kind of vector than the slot stores.
        pick = report.get("best_for_slot")
        if pick and pick["family"] != best["family"]:
            lines.append("written %s exact %.4f median %.3e - %s derives the other kind of "
                         "vector than slot %s, so it was not written"
                         % (pick["family"], pick["exact"], pick["median"],
                            best["family"], report.get("slot", "")))
    if report.get("kind_mismatch"):
        # No rule of the slot's own kind could be built on this layout, so the
        # rule that went out derives the other kind of vector.
        lines.append("slot %s stores the other kind of vector than the rule that was written (%s)"
                     % (report.get("slot", ""), report.get("policy_used", "")))
    # The source-polygon rules' shares belong to one Blender build and four
    # knobs, so a dump that scored one records what produced them.  Both games
    # name their families differently, so the names are read off the preset's own
    # module instead of being hard-coded here; a preset without any of them
    # contributes an empty string, which no family name can equal.  The lookup
    # goes through the raw table rather than module_for, because this function
    # used to read nothing but the report and a caller that hands it a preset
    # without a rule module must still get its dump back instead of a KeyError.
    module = _MODULES.get(preset)
    poly_families = tuple(getattr(module, name, "") for name in
                          ("FAMILY_SMOOTH_POLY", "FAMILY_SMOOTH_POLY_ONE",
                           "FAMILY_SMOOTH_POLY_ANGLE")) if module is not None else ()
    if any(row["family"] in poly_families for row in report.get("candidates", [])):
        from ..utils import himi_tangent_poly
        lines.append(himi_tangent_poly.knob_line())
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

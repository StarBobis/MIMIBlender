
# Low-level vertex group batch writing and influence normalization helpers.
# Writes vertex weights in grouped batches to avoid slow per-vertex Blender API overhead.
# Normalizes per-vertex skin weights to a target maximum influence count (for example 4 or 8).
# Shared by numeric weight remapping and custom post-processing scripts.
# Stateless and safe to call on any Blender mesh object.

from collections import defaultdict


# Helper routine for write groups.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def write_groups(obj, names, weights):
    groups = {index: obj.vertex_groups.new(name=name) for index, name in names.items()}
    assignments = defaultdict(list)
    for vertex, entry in enumerate(weights):
        for index, weight in entry.items():
            if weight > 0:
                assignments[index, min(weight, 1.)].append(vertex)
    for (index, weight), vertices in assignments.items():
        groups[index].add(vertices, weight, 'REPLACE')


# Helper routine for normalize weights.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def normalize_weights(entry, max_influences=4):
    strongest = sorted(entry.items(), key=lambda item: (-item[1], item[0]))[:max_influences]
    kept = [(slot, weight) for slot, weight in strongest if weight > 1e-7]
    total = sum(weight for _, weight in kept)
    if total <= 0:
        return {}
    return {slot: weight / total for slot, weight in kept}

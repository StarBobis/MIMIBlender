"""Weld matching skin boundaries while retaining independent UV corners."""

# Seam boundary matching and tangent-preserving vertex welding utilities.
# Detects coincident open mesh borders with matching normals and skin weights via KDTree.
# Welds vertices while verifying face order, corner order, and UV coordinates remain unchanged.
# Uses lazy tangent verification to back out welds that would flip or rotate game tangents.
# Recommended when sealing split mesh seams; callers may tune tolerance or weld selectively.


from collections import defaultdict

import bmesh
import bpy
import numpy as np
from mathutils.kdtree import KDTree


# Helper routine for skin distance.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def skin_distance(first, second):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return sum(abs(first.get(slot, 0) - second.get(slot, 0)) for slot in first.keys() | second.keys())


# Helper routine for matching skin edges.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def matching_skin_edges(mesh, weights, protected, tolerance):
    # Compute intermediate geometry, transform, or weight state.
    uses = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for face in mesh.polygons:
        # Compute intermediate geometry, transform, or weight state.
        loops = list(face.loop_indices)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for start, end in zip(loops, loops[1:] + loops[:1]):
            # Compute intermediate geometry, transform, or weight state.
            a, b = mesh.loops[start].vertex_index, mesh.loops[end].vertex_index
            uses[min(a, b), max(a, b)].append((a, b, start, end, face.index))
    # Compute intermediate geometry, transform, or weight state.
    boundary = [use[0] for use in uses.values() if len(use) == 1]
    # Guard boundary conditions and branch according to measured scene state.
    if not boundary:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return []
    # Compute intermediate geometry, transform, or weight state.
    ends = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for edge in boundary:
        ends[edge[1]].append(edge)
    # Compute intermediate geometry, transform, or weight state.
    positions = [vertex.co.copy() for vertex in mesh.vertices]
    # Compute intermediate geometry, transform, or weight state.
    normals = [item.vector.copy() for item in mesh.corner_normals]
    # Compute intermediate geometry, transform, or weight state.
    tree = KDTree(len(ends))
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for index in ends:
        tree.insert(positions[index], index)
    tree.balance()
    # Compute intermediate geometry, transform, or weight state.
    candidates = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for a, b, start, end, face in boundary:
        # Guard boundary conditions and branch according to measured scene state.
        if a in protected or b in protected:
            continue
        # Compute intermediate geometry, transform, or weight state.
        limit = min(tolerance, (positions[a] - positions[b]).length * .04)
        # Compute intermediate geometry, transform, or weight state.
        matches = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for _, c, d_ac in tree.find_range(positions[a], limit):
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for d, _, d_start, d_end, other in ends[c]:
                if other == face or (a == c and b == d) or c in protected or d in protected:
                    continue
                if (positions[b] - positions[d]).length > limit:
                    continue
                if min(normals[start].dot(normals[d_end]), normals[end].dot(normals[d_start])) < .985:
                    continue
                if mesh.polygons[face].normal.dot(mesh.polygons[other].normal) < .8:
                    continue
                if skin_distance(weights[a], weights[c]) > .025 or skin_distance(weights[b], weights[d]) > .025:
                    continue
                matches.append((d, c))
        # Guard boundary conditions and branch according to measured scene state.
        if len(matches) == 1:
            # Compute intermediate geometry, transform, or weight state.
            candidates[a, b] = matches[0]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return [(a, c, b, d) for (a, b), (d, c) in candidates.items()
            # Guard boundary conditions and branch according to measured scene state.
            if (a, b) < (d, c) and candidates.get((d, c)) == (a, b)]


# Helper routine for skin vertex groups.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def skin_vertex_groups(count, pairs):
    # Compute intermediate geometry, transform, or weight state.
    roots = list(range(count))

    def root(index):
        # Converge iterative traversal or topology refinement until stable.
        while roots[index] != index:
            # Compute intermediate geometry, transform, or weight state.
            roots[index] = roots[roots[index]]
            # Compute intermediate geometry, transform, or weight state.
            index = roots[index]
        # Return computed geometry, metrics, or structured diagnostic payload.
        return index

    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for first, second in pairs:
        # Compute intermediate geometry, transform, or weight state.
        i, j = sorted((root(first), root(second)))
        # Compute intermediate geometry, transform, or weight state.
        roots[j] = i

    # Compute intermediate geometry, transform, or weight state.
    targets = {index: root(index) for index in range(len(roots))}
    # Compute intermediate geometry, transform, or weight state.
    groups = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for index, target in targets.items():
        groups[target].append(index)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return targets, groups


# Helper routine for weld skin targets.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def weld_skin_targets(mesh, matches, tolerance):
    # Compute intermediate geometry, transform, or weight state.
    targets, groups = skin_vertex_groups(len(mesh.vertices), (
        (first, second) for a, c, b, d in matches for first, second in ((a, c), (b, d))))

    # Reject chains wider than the tolerance and groups that would collapse
    # a face or produce a non-manifold edge.
    bad = {target for target, indices in groups.items()
           if any((mesh.vertices[index].co - mesh.vertices[target].co).length > tolerance for index in indices)}
    # Converge iterative traversal or topology refinement until stable.
    while True:
        # Compute intermediate geometry, transform, or weight state.
        edge_faces = defaultdict(int)
        # Compute intermediate geometry, transform, or weight state.
        seen_faces = set()
        # Compute intermediate geometry, transform, or weight state.
        invalid = set()
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for face in mesh.polygons:
            # Compute intermediate geometry, transform, or weight state.
            mapped = [index if targets[index] in bad else targets[index] for index in face.vertices]
            # Compute intermediate geometry, transform, or weight state.
            key = tuple(sorted(mapped))
            # Guard boundary conditions and branch according to measured scene state.
            if len(set(mapped)) != len(mapped) or key in seen_faces:
                invalid.update(targets[index] for index in face.vertices if len(groups[targets[index]]) > 1)
            seen_faces.add(key)
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for a, b in zip(mapped, mapped[1:] + mapped[:1]):
                edge_faces[min(a, b), max(a, b)] += 1
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for edge, count in edge_faces.items():
            # Guard boundary conditions and branch according to measured scene state.
            if count > 2:
                invalid.update(targets[i] for i in edge if len(groups[targets[i]]) > 1)
        # Guard boundary conditions and branch according to measured scene state.
        if invalid.issubset(bad):
            break
        bad.update(invalid)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {target: indices for target, indices in groups.items() if len(indices) > 1 and target not in bad}


# Helper routine for weld skin mesh.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def weld_skin_mesh(mesh, groups):
    """Keep face/corner order and validate that loop attributes survive welding."""
    # Guard boundary conditions and branch according to measured scene state.
    if not groups:
        return
    # Compute intermediate geometry, transform, or weight state.
    source = np.array([item.vector[:] for item in mesh.corner_normals], dtype=np.float32)
    # Compute intermediate geometry, transform, or weight state.
    uv_layers = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for uv in mesh.uv_layers:
        # Compute intermediate geometry, transform, or weight state.
        data = np.empty(len(uv.uv) * 2, dtype=np.float32)
        uv.uv.foreach_get("vector", data)
        # Compute intermediate geometry, transform, or weight state.
        uv_layers[uv.name] = data
    # Compute intermediate geometry, transform, or weight state.
    markers = mesh.attributes.new(".mmt_skin_source_corner", "INT", "CORNER")
    markers.data.foreach_set("value", np.arange(len(mesh.loops), dtype=np.int32))
    # Compute intermediate geometry, transform, or weight state.
    face_ids = mesh.attributes.new(".mmt_skin_source_face", "INT", "FACE")
    face_ids.data.foreach_set("value", np.arange(len(mesh.polygons), dtype=np.int32))
    # Compute intermediate geometry, transform, or weight state.
    bm = bmesh.new()
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        bm.from_mesh(mesh)
        bm.verts.ensure_lookup_table()
        bmesh.ops.weld_verts(bm, targetmap={bm.verts[index]: bm.verts[target]
                                           for target, indices in groups.items() for index in indices if index != target})
        # Compute intermediate geometry, transform, or weight state.
        layer = bm.faces.layers.int[".mmt_skin_source_face"]
        bm.faces.sort(key=lambda face: face[layer])
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()
    # Compute intermediate geometry, transform, or weight state.
    markers = mesh.attributes[".mmt_skin_source_corner"]
    # Compute intermediate geometry, transform, or weight state.
    corners = np.empty(len(mesh.loops), dtype=np.int32)
    markers.data.foreach_get("value", corners)
    if not np.array_equal(corners, np.arange(len(source), dtype=np.int32)):
        raise ValueError("Boundary welding changed the replacement face or corner order")
    for name, before in uv_layers.items():
        after = np.empty_like(before)
        mesh.uv_layers[name].uv.foreach_get("vector", after)
        if not np.array_equal(before, after):
            raise ValueError(f"Boundary welding changed UV coordinates in {name}")
    mesh.attributes.remove(markers)
    mesh.attributes.remove(mesh.attributes[".mmt_skin_source_face"])
    mesh.normals_split_custom_set(source)
    return sum(len(group) - 1 for group in groups.values())


# Helper routine for weld skin export.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def weld_skin_export(obj, groups):
    """Back out welds that would flip or substantially rotate the game's tangents."""
    if not groups:
        return 0
    try:
        from ..utils.zzmi_tangent_utils import ZZMITangentUtils
    except ImportError as error:
        raise RuntimeError(
            "MIMIBlender is missing utils.zzmi_tangent_utils (requires MIMIBlender >= 1.0.111). "
            "Restart the Blender workbench session or update MIMIBlender."
        ) from error
    source = obj.data
    tangents = ZZMITangentUtils.compute_tangents_for_mesh(source)
    kept = groups.copy()
    for _ in range(4):
        candidate = source.copy()
        try:
            removed = weld_skin_mesh(candidate, kept)
            updated = ZZMITangentUtils.compute_tangents_for_mesh(candidate)
            rotated = np.linalg.norm(tangents[:, :3] - updated[:, :3], axis=1) > .15
            unstable = rotated | (tangents[:, 3] != updated[:, 3])
            if not np.any(unstable):
                obj.data = candidate
                bpy.data.meshes.remove(source)
                return removed
            affected = set()
            for face in source.polygons:
                if unstable[face.loop_start:face.loop_start + face.loop_total].any():
                    affected.update(face.vertices)
            remaining = {target: group for target, group in kept.items() if affected.isdisjoint(group)}
            if not remaining or remaining.keys() == kept.keys():
                break
            kept = remaining
        finally:
            if obj.data != candidate:
                bpy.data.meshes.remove(candidate)
    return 0

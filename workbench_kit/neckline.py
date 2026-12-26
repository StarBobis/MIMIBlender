"""Measure the original neckline without altering the replacement geometry."""

# Read-only reference neckline aperture detection and plane measurement utilities.
# Evaluates mesh world positions without modifying geometry to locate open neck edge loops.
# Supports both standard Blender humanoid rigs and MMD Japanese/Chinese head/neck bone names.
# Computes a smooth angular height envelope around the neck collar for trimming and bridging.
# Used as a starting measurement; callers can inspect or override the cut plane for custom collars.


from collections import Counter, defaultdict

import bpy
import numpy as np

from .humanoid import humanoid_joint


# Helper routine for mesh geometry.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def mesh_geometry(obj, precision):
    # Compute intermediate geometry, transform, or weight state.
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    # Compute intermediate geometry, transform, or weight state.
    mesh = evaluated.data
    # Guard boundary conditions and branch according to measured scene state.
    if len(mesh.vertices) != len(obj.data.vertices) or len(mesh.polygons) != len(obj.data.polygons):
        # Compute intermediate geometry, transform, or weight state.
        active_mods = [f'{mod.name} ({mod.type})' for mod in obj.modifiers if mod.show_viewport and mod.type != 'ARMATURE']
        # Compute intermediate geometry, transform, or weight state.
        detail = f" Active modifiers: {', '.join(active_mods)}." if active_mods else ''
        raise ValueError(f'{obj.name} has a topology-changing modifier.{detail} Disable it before trimming.')
    # Compute intermediate geometry, transform, or weight state.
    faces = [tuple(face.vertices) for face in mesh.polygons]
    # Guard boundary conditions and branch according to measured scene state.
    if any(tuple(original.vertices) != vertices for original, vertices in zip(obj.data.polygons, faces)):
        # Compute intermediate geometry, transform, or weight state.
        active_mods = [f'{mod.name} ({mod.type})' for mod in obj.modifiers if mod.show_viewport and mod.type != 'ARMATURE']
        # Compute intermediate geometry, transform, or weight state.
        detail = f" Active modifiers: {', '.join(active_mods)}." if active_mods else ''
        raise ValueError(f'{obj.name} changes face ordering during evaluation.{detail} Disable that modifier before trimming.')
    # Compute intermediate geometry, transform, or weight state.
    coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get('co', coords)
    # Compute intermediate geometry, transform, or weight state.
    matrix = np.asarray(evaluated.matrix_world)
    # Compute intermediate geometry, transform, or weight state.
    points = coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
    # Guard boundary conditions and branch according to measured scene state.
    if not np.isfinite(points).all():
        raise ValueError(f'{obj.name} has invalid vertex positions')
    # Weld only for inspection; UVs and positions on the real mesh stay separate.
    _, vertices, welded = np.unique(np.rint(points / precision), axis=0,
                                    return_index=True, return_inverse=True)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return points, points[vertices], welded, faces, [face.material_index for face in mesh.polygons]


# Helper routine for face edges.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def face_edges(vertices):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {tuple(sorted((a, b))) for a, b in zip(vertices, (*vertices[1:], vertices[0])) if a != b}


# Helper routine for connected components.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def connected_components(adjacency):
    # Compute intermediate geometry, transform, or weight state.
    pending = set(adjacency)
    # Converge iterative traversal or topology refinement until stable.
    while pending:
        # Compute intermediate geometry, transform, or weight state.
        queue = [pending.pop()]
        # Compute intermediate geometry, transform, or weight state.
        group = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for vertex in queue:
            group.append(vertex)
            # Compute intermediate geometry, transform, or weight state.
            neighbors = pending.intersection(adjacency[vertex])
            pending.difference_update(neighbors)
            queue.extend(neighbors)
        yield group


# Helper routine for edge graph.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def edge_graph(edges):
    # Compute intermediate geometry, transform, or weight state.
    neighbors = defaultdict(set)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for a, b in edges:
        neighbors[a].add(b)
        neighbors[b].add(a)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return neighbors


# Helper routine for aperture loops.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def aperture_loops(faces):
    # Compute intermediate geometry, transform, or weight state.
    counts = Counter(edge for face in faces for edge in face_edges(face))
    # Compute intermediate geometry, transform, or weight state.
    neighbors = edge_graph(edge for edge, count in counts.items() if count == 1)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for ring in connected_components(neighbors):
        # Guard boundary conditions and branch according to measured scene state.
        if len(ring) >= 8 and all(len(neighbors[vertex]) == 2 for vertex in ring):
            yield ring


# Helper routine for neck bones.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def neck_bones(rig):
    if rig.get('mmt_workbench_blender_rig'):
        head = humanoid_joint(rig, 'head')
        return head, humanoid_joint(rig, 'neck', ancestor_of=head)

    def identify(names):
        candidates = [bone for bone in rig.pose.bones
                      if bone.name.casefold() in names or
                      getattr(getattr(bone.bone, 'mmd_bone', None), 'name_j', '').casefold() in names]
        if len(candidates) != 1:
            raise ValueError('The MMD rig needs one identifiable head bone and one neck bone')
        return candidates[0]

    head = identify({'\u982d', '\u5934', '\u982d\u90e8', '\u5934\u90e8', 'head'})
    neck = identify({'\u9996', '\u9888', '\u9838', 'neck'})
    if neck not in head.parent_recursive:
        raise ValueError('The MMD head and neck do not belong to the same bone chain')
    return head, neck


# Helper routine for loop plane normal.
# Fits an oriented best-fit plane normal for an ordered or unordered 3D boundary loop via SVD.
# Returns a unit 3D vector describing the opening orientation for neckline disambiguation.
def _loop_plane_normal(rim, center):
    # Subtract the loop centroid so singular vectors capture pure planar spread.
    centered = rim - center
    # Guard against degenerate collinear rings with fewer than three distinct points.
    if len(centered) < 3:
        return np.array([0.0, 0.0, 1.0], dtype=np.float64)
    try:
        # The smallest right singular vector gives the least-squares plane normal.
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        normal = np.asarray(vh[-1], dtype=np.float64)
        norm = float(np.linalg.norm(normal))
        if norm > 1e-8:
            return normal / norm
    except np.linalg.LinAlgError:
        pass
    return np.array([0.0, 0.0, 1.0], dtype=np.float64)


# Helper routine for score neckline candidate.
# Evaluates how closely an open boundary loop aligns with the anatomical Neck -> Head axis.
# Combines radial axis proximity, plane normal parallelism, angular closure, and collar height.
def _score_neckline_candidate(rim, center, gap, neck, head, neck_axis, span):
    # Project the loop center onto the anatomical Neck -> Head axis.
    rel = center - neck
    axial_t = float(np.dot(rel, neck_axis))
    radial_vec = rel - axial_t * neck_axis
    radial_dist = float(np.linalg.norm(radial_vec))
    # Score horizontal proximity to the neck axis so off-axis sleeve cuffs drop sharply.
    axis_score = float(np.exp(-((radial_dist / max(span * 0.24, 1e-5)) ** 2)))
    # Score parallelism between the loop plane normal and the neck axis.
    loop_normal = _loop_plane_normal(rim, center)
    parallel_score = float(abs(np.dot(loop_normal, neck_axis)))
    # Score angular closure and cross-sectional aspect balance of the collar opening.
    ptp_x = float(np.ptp(rim[:, 0]))
    ptp_y = float(np.ptp(rim[:, 1]))
    aspect = min(ptp_x, ptp_y) / max(ptp_x, ptp_y, 1e-6)
    closure_score = 0.65 * max(0.0, 1.0 - float(gap) / 1.05) + 0.35 * aspect
    # Score axial position relative to the anatomical neck segment [0.15 * span, 0.95 * span].
    ideal_t = 0.50 * span
    height_score = float(np.exp(-(((axial_t - ideal_t) / max(span * 0.45, 1e-5)) ** 2)))
    total_score = (
        0.42 * axis_score
        + 0.24 * parallel_score
        + 0.20 * closure_score
        + 0.14 * height_score
    )
    return total_score, radial_dist


# Helper routine for neckline.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def neckline(references, head, neck):
    span = float(np.linalg.norm(head - neck))
    if span < 1e-5 or head[2] - neck[2] < span * .55:
        raise ValueError('The current model does not have a measurable upright neck')
    neck_axis = (head - neck) / span
    scored_candidates = []
    for ref in references:
        _, unique, welded, faces, _ = mesh_geometry(ref, span * .0001)
        for loop in aperture_loops([tuple(welded[list(face)]) for face in faces]):
            rim = unique[loop]
            center = rim.mean(axis=0)
            # Allow slightly lower open collars while still bounding the upper head region.
            if not neck[2] - .15 * span < center[2] < head[2] + .85 * span:
                continue
            if np.linalg.norm(center[:2] - head[:2]) > 1.35 * span or np.ptp(rim[:, 0]) > 3.4 * span:
                continue
            theta = np.arctan2(rim[:, 1] - center[1], rim[:, 0] - center[0])
            ordered = np.sort(theta)
            gap = max(np.diff(ordered, append=ordered[0] + 2 * np.pi))
            if gap < 1.02 and np.ptp(rim[:, 0]) > .55 * span and np.ptp(rim[:, 1]) > .42 * span:
                score, radial_dist = _score_neckline_candidate(
                    rim, center, gap, neck, head, neck_axis, span,
                )
                scored_candidates.append((score, radial_dist, ref, rim, center, theta))
    if not scored_candidates:
        raise ValueError('The selected body DrawIB must expose one identifiable open neckline')
    # Rank candidate loops by multi-dimensional neck-axis confidence descending.
    scored_candidates.sort(key=lambda item: (-item[0], item[1]))
    if len(scored_candidates) > 1:
        best_score, best_radial = scored_candidates[0][:2]
        second_score, second_radial = scored_candidates[1][:2]
        # Reject only when two distinct openings around the neck axis remain genuinely ambiguous.
        clearly_wins = (
            best_score >= 0.52
            and (
                (best_score - second_score) >= 0.08
                or best_radial <= second_radial * 0.55
            )
        )
        if not clearly_wins:
            raise ValueError(
                f'Multiple ambiguous collar openings detected near neck axis '
                f'(top scores: {best_score:.3f} vs {second_score:.3f})'
            )
    _, _, ref, rim, center, theta = scored_candidates[0]
    angles = np.linspace(-np.pi, np.pi, 96, endpoint=False)
    delta = np.abs(np.remainder(theta - angles[:, None] + np.pi, 2 * np.pi) - np.pi)
    # The game rim may turn back vertically along the collar. Use its lower
    # envelope, smoothly sampled around the neck, to exclude head geometry.
    nearby = np.argsort(delta, axis=1)[:, :3]
    heights = np.min(rim[nearby, 2] + span * .23 * np.take_along_axis(delta, nearby, axis=1), axis=1)
    return ref, (center, span, angles, heights, rim)


# Helper routine for measure neckline.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def measure_neckline(references, rig):
    bpy.context.view_layer.update()
    head, neck = neck_bones(rig)
    ref, profile = neckline(references, np.array(rig.matrix_world @ head.head),
                           np.array(rig.matrix_world @ neck.head))
    center, span, _, heights, rim = profile
    return head, profile, {
        'necklineSamples': len(rim),
        'neckCenter': center.tolist(),
        'neckSpan': span,
        'neckPlane': float(np.min(heights) - span * .09),
        'neckReference': ref.session_uid,
        # A point on the measured opening identifies its shell after bisecting,
        # even if hair or a separate head crosses the same plane.
        'neckRimPoint': rim[0].tolist(),
    }

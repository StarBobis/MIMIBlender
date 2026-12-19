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


# Helper routine for neckline.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def neckline(references, head, neck):
    span = float(np.linalg.norm(head - neck))
    if span < 1e-5 or head[2] - neck[2] < span * .55:
        raise ValueError('The current model does not have a measurable upright neck')
    candidates = []
    for ref in references:
        _, unique, welded, faces, _ = mesh_geometry(ref, span * .0001)
        for loop in aperture_loops([tuple(welded[list(face)]) for face in faces]):
            rim = unique[loop]
            center = rim.mean(axis=0)
            if not neck[2] + .26 * span < center[2] < head[2] + .8 * span:
                continue
            if np.linalg.norm(center[:2] - head[:2]) > .8 * span or np.ptp(rim[:, 0]) > 3.2 * span:
                continue
            theta = np.arctan2(rim[:, 1] - center[1], rim[:, 0] - center[0])
            ordered = np.sort(theta)
            gap = max(np.diff(ordered, append=ordered[0] + 2 * np.pi))
            if gap < .88 and np.ptp(rim[:, 0]) > .65 * span and np.ptp(rim[:, 1]) > .47 * span:
                candidates.append((ref, rim, center, theta))
    if len(candidates) != 1:
        raise ValueError('The selected body DrawIB must expose one identifiable open neckline')
    ref, rim, center, theta = candidates[0]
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

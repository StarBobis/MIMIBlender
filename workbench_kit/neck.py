"""Retain the game neck, split the replacement below it, and join their rims."""

# Neck seam extraction, selective shell cutting, and rim bridging utilities.
# Preserves the original game upper neck with its original UV coordinates and skin weights.
# Tries selective shell cuts first so separate high collars, hair, or accessories stay intact.
# Provides stateless join_replacement_neck() with automatic reference loop measurement fallback.
# Recommended first choice for body swaps; callers can inspect or rebuild seams with custom bmesh.


import base64
import json
import zlib
from collections import defaultdict
from math import atan2
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree
from .view_utils import present_objects
from ..texcomb.utils.materials import get_image_from_material
from .neckline import aperture_loops, measure_neckline, mesh_geometry


UV_NAME = 'TEXCOORD.xy'
NORMALS = '.mmt_neck_corner_normal'
WEIGHT_POINT = '.mmt_workbench_weight_point'
WEIGHT_BACKUP_PROP = 'mmt_workbench_weight_backup'
BODY_ORIGIN = '.mmt_neck_body_origin'
INHERIT_ACCESS = {'FLOAT_COLOR': ('color', 4), 'BYTE_COLOR': ('color', 4), 'FLOAT2': ('vector', 2),
                  'FLOAT_VECTOR': ('vector', 3), 'FLOAT': ('value', 1)}
INHERIT_SKIP = {'position', 'material_index', 'sharp_edge', 'sharp_face', 'custom_normal', UV_NAME}
# A layer that is an exact affine function of position on the game mesh (WWMI
# TEXCOORD2 is a frontal projection) keeps that function on the replacement.
AFFINE_UV_RMS = 1e-3


def _read_attribute(attribute):
    key, width = INHERIT_ACCESS[attribute.data_type]
    values = np.empty(len(attribute.data) * width, dtype=np.float32)
    attribute.data.foreach_get(key, values)
    return values.reshape(-1, width)


def _corner_vertices(mesh):
    corners = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get('vertex_index', corners)
    return corners


def _vertex_values(mesh, attribute):
    values = _read_attribute(attribute)
    if attribute.domain == 'POINT':
        return values
    corners = _corner_vertices(mesh)
    first = np.full(len(mesh.vertices), -1, dtype=np.int64)
    order = np.arange(len(corners))[::-1]
    first[corners[order]] = order
    result = np.zeros((len(mesh.vertices), values.shape[1]), dtype=np.float32)
    result[first >= 0] = values[first[first >= 0]]
    return result


def _positions(mesh):
    values = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
    mesh.vertices.foreach_get('co', values)
    return values.reshape(-1, 3)


def inherit_reference_attributes(output, body_source, game_source, body_vertices):
    """Give replacement corners game values for layers only the game neck carried.

    Joining the neck BMesh adds its extra layers (WWMI COLOR, COLOR1, TEXCOORD1,
    TEXCOORD2) to the replacement with BMesh defaults: white colors and zero UVs.
    Exporters keep existing layers, so those defaults reached the game and hid a
    WWMI body. Each replacement vertex takes the nearest game vertex value; a UV
    layer that is an exact affine function of position keeps that function.
    """
    names = [attribute.name for attribute in game_source.attributes
             if not attribute.name.startswith('.') and attribute.name not in INHERIT_SKIP
             and attribute.data_type in INHERIT_ACCESS and attribute.domain in ('POINT', 'CORNER')
             and attribute.name not in body_source.attributes and attribute.name in output.attributes]
    body_index = np.flatnonzero(body_vertices)
    if not names or not len(body_index) or not len(game_source.vertices):
        return []
    reference = _positions(game_source)
    tree = KDTree(len(reference))
    for index, co in enumerate(reference):
        tree.insert(co, index)
    tree.balance()
    joined = _positions(output)[body_index]
    nearest = np.fromiter((tree.find(co)[1] for co in joined), dtype=np.int64, count=len(joined))
    corners = _corner_vertices(output)
    rows = np.full(len(output.vertices), -1, dtype=np.int64)
    rows[body_index] = np.arange(len(body_index))
    inherited = []
    for name in names:
        source, target = game_source.attributes[name], output.attributes[name]
        if (source.domain, source.data_type) != (target.domain, target.data_type):
            continue
        known = _vertex_values(game_source, source)
        values = known[nearest]
        if source.data_type == 'FLOAT2' and len(reference) >= 4:
            design = np.c_[reference, np.ones(len(reference))]
            coefficients = np.linalg.lstsq(design, known, rcond=None)[0]
            if np.sqrt(np.mean((design @ coefficients - known) ** 2)) <= AFFINE_UV_RMS:
                values = (np.c_[joined, np.ones(len(joined))] @ coefficients).astype(np.float32)
        current = _read_attribute(target)
        if target.domain == 'POINT':
            current[body_index] = values
        else:
            owners = rows[corners]
            current[owners >= 0] = values[owners[owners >= 0]]
        target.data.foreach_set(INHERIT_ACCESS[target.data_type][0], current.ravel())
        inherited.append(name)
    return inherited


# Helper routine for load mesh weight backup.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _load_mesh_weight_backup(obj):
    # Compute intermediate geometry, transform, or weight state.
    raw = obj.data.get(WEIGHT_BACKUP_PROP) if obj and getattr(obj, 'data', None) else None
    # Guard boundary conditions and branch according to measured scene state.
    if isinstance(raw, str) and raw:
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            decoded = json.loads(zlib.decompress(base64.b64decode(raw.encode('ascii'))).decode('utf-8'))
            # Compute intermediate geometry, transform, or weight state.
            names = list(decoded.get('names') or [])
            # Compute intermediate geometry, transform, or weight state.
            rows = [{int(k): float(v) for k, v in row.items()} for row in (decoded.get('rows') or [])]
            # Guard boundary conditions and branch according to measured scene state.
            if len(rows) == len(obj.data.vertices):
                return (names, rows)
        except Exception:
            pass
    # Guard boundary conditions and branch according to measured scene state.
    if obj and getattr(obj, 'vertex_groups', None) and len(obj.vertex_groups) > 0:
        # Compute intermediate geometry, transform, or weight state.
        names = [group.name for group in obj.vertex_groups]
        # Compute intermediate geometry, transform, or weight state.
        rows = [{entry.group: entry.weight for entry in v.groups if entry.weight > 0} for v in obj.data.vertices]
        # Guard boundary conditions and branch according to measured scene state.
        if any(rows):
            # Return computed geometry, metrics, or structured diagnostic payload.
            return (names, rows)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return None


# Helper routine for store joined weight backup.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _store_joined_weight_backup(mesh, mmd_names, body_weights, ref_names, neck_weights):
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Compute intermediate geometry, transform, or weight state.
        payload = json.dumps(
            {
                'kind': 'joined',
                'names': list(mmd_names),
                'rows': body_weights,
                'refNames': list(ref_names),
                'neckRows': neck_weights,
            },
            separators=(',', ':'),
        ).encode('utf-8')
        # Compute intermediate geometry, transform, or weight state.
        mesh[WEIGHT_BACKUP_PROP] = base64.b64encode(zlib.compress(payload, 1)).decode('ascii')
    except Exception:
        pass


# Helper routine for render uv.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def render_uv(mesh):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return next((layer for layer in mesh.uv_layers if layer.active_render), mesh.uv_layers.active)


# Helper routine for source mesh.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def source_mesh(obj, temporary):
    # Compute intermediate geometry, transform, or weight state.
    mesh = obj.data.copy()
    temporary.append(mesh)
    # Compute intermediate geometry, transform, or weight state.
    uv = mesh.uv_layers.get(UV_NAME) or render_uv(mesh)
    # Guard boundary conditions and branch according to measured scene state.
    if uv is None:
        raise ValueError(f'{obj.name} has no render UV for the neck join')
    # Compute intermediate geometry, transform, or weight state.
    uv.name = UV_NAME
    # Compute intermediate geometry, transform, or weight state.
    source = mesh.attributes.new(NORMALS, 'FLOAT_VECTOR', 'CORNER')
    # Compute intermediate geometry, transform, or weight state.
    matrix = obj.matrix_world.to_3x3().inverted().transposed()
    source.data.foreach_set('vector', [v for normal in mesh.corner_normals for v in (matrix @ normal.vector).normalized()])
    mesh.transform(obj.matrix_world)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return mesh


# Helper routine for cut plane geometry.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _cut_plane_geometry(bm, geometry, height, game_half, precision):
    bmesh.ops.bisect_plane(bm, geom=geometry, dist=precision * .1,
                           plane_co=(0, 0, height), plane_no=(0, 0, 1),
                           clear_inner=game_half, clear_outer=not game_half)
    # Source imports can duplicate vertices at UV seams. Merge only the freshly
    # cut positions, and retain the independent UV values on each face corner.
    seam = [v for v in bm.verts if abs(v.co.z - height) < precision]
    # Guard boundary conditions and branch according to measured scene state.
    if seam:
        bmesh.ops.remove_doubles(bm, verts=seam, dist=precision)


# Helper routine for body shell components.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _body_shell_components(bm, precision):
    """Group faces into position-welded shells so collars/hair can stay intact."""
    # Compute intermediate geometry, transform, or weight state.
    pos_map = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for vert in bm.verts:
        # Compute intermediate geometry, transform, or weight state.
        key = tuple(round(c / precision) for c in vert.co)
        pos_map[key].append(vert)
    # Compute intermediate geometry, transform, or weight state.
    vert_to_faces = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for face in bm.faces:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for vert in face.verts:
            vert_to_faces[vert].append(face)
    # Compute intermediate geometry, transform, or weight state.
    visited = set()
    # Compute intermediate geometry, transform, or weight state.
    shells = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for start in bm.faces:
        # Guard boundary conditions and branch according to measured scene state.
        if start in visited:
            continue
        # Compute intermediate geometry, transform, or weight state.
        queue = [start]
        visited.add(start)
        # Compute intermediate geometry, transform, or weight state.
        shell_faces = []
        # Compute intermediate geometry, transform, or weight state.
        shell_verts = set()
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for face in queue:
            shell_faces.append(face)
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for vert in face.verts:
                shell_verts.add(vert)
                key = tuple(round(c / precision) for c in vert.co)
                for mate in pos_map[key]:
                    for other in vert_to_faces[mate]:
                        if other not in visited:
                            visited.add(other)
                            queue.append(other)
        shells.append((shell_faces, shell_verts))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return shells


# Helper routine for cut half.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def cut_half(mesh, height, game_half, precision, body_weights=None, center=None, span=None, selective_shells=False):
    # Compute intermediate geometry, transform, or weight state.
    bm = bmesh.new()
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        bm.from_mesh(mesh)
        # Guard boundary conditions and branch according to measured scene state.
        if body_weights is not None:
            # Guard boundary conditions and branch according to measured scene state.
            if len(body_weights) != len(bm.verts):
                raise ValueError('The saved MMD weights do not match the baked body')
            bm.verts.index_update()
            # Compute intermediate geometry, transform, or weight state.
            deform = bm.verts.layers.deform.verify()
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for vertex in bm.verts:
                for group, weight in body_weights[vertex.index].items():
                    vertex[deform][group] = weight
        # Guard boundary conditions and branch according to measured scene state.
        if selective_shells and not game_half and center is not None and span is not None:
            # Compute intermediate geometry, transform, or weight state.
            shells = _body_shell_components(bm, precision)
            # Compute intermediate geometry, transform, or weight state.
            neck_faces, neck_verts, neck_edges = set(), set(), set()
            reach = max(span * 1.65, 0.075)
            band_z = max(span * 0.65, 0.032)
            shell_candidates = []
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for s_faces, s_verts in shells:
                zs = [v.co.z for v in s_verts]
                if min(zs) >= height or max(zs) <= height:
                    continue
                near_plane = [v for v in s_verts if abs(v.co.z - height) <= band_z]
                if len(near_plane) < 6:
                    continue
                dists = [(v.co.xy - center.xy).length for v in near_plane]
                if min(dists) <= reach:
                    thetas = np.sort([np.arctan2(v.co.y - center.y, v.co.x - center.x) for v in near_plane])
                    max_gap = float(np.max(np.diff(thetas, append=thetas[0] + 2.0 * np.pi)))
                    mean_r = float(sum(dists) / len(dists))
                    wraps_neck = max_gap < 1.55
                    shell_candidates.append((0 if wraps_neck else 1, mean_r, s_faces, s_verts))
            # Prefer the single innermost closed tubular skin shell so outer stand-up clothing collars stay intact.
            if shell_candidates:
                shell_candidates.sort(key=lambda item: (item[0], item[1]))
                if shell_candidates[0][0] == 0:
                    neck_faces.update(shell_candidates[0][2])
                    neck_verts.update(shell_candidates[0][3])
                else:
                    for _, _, sf, sv in shell_candidates:
                        neck_faces.update(sf)
                        neck_verts.update(sv)
            # Guard boundary conditions and branch according to measured scene state.
            if neck_faces:
                for face in neck_faces:
                    neck_edges.update(face.edges)
                geometry = [*neck_verts, *neck_edges, *neck_faces]
                _cut_plane_geometry(bm, geometry, height, False, precision)
                return bm
        # Compute intermediate geometry, transform, or weight state.
        geometry = [*bm.verts, *bm.edges, *bm.faces]
        _cut_plane_geometry(bm, geometry, height, game_half, precision)
        # Return computed geometry, metrics, or structured diagnostic payload.
        return bm
    except Exception:
        bm.free()
        raise


# Helper routine for retain original neck.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def retain_original_neck(bm, profile, precision):
    """Keep the faces connected to the measured opening on the staging mesh."""
    # Compute intermediate geometry, transform, or weight state.
    height = profile['neckPlane']
    # Compute intermediate geometry, transform, or weight state.
    center = Vector(profile['neckCenter'])
    # Compute intermediate geometry, transform, or weight state.
    span = profile['neckSpan']
    # Guard boundary conditions and branch according to measured scene state.
    if 'neckRimPoint' in profile:
        # Compute intermediate geometry, transform, or weight state.
        anchor = Vector(profile['neckRimPoint'])
        # Compute intermediate geometry, transform, or weight state.
        seeds = [v for v in bm.verts if (v.co - anchor).length < precision]
    else:
        # Older sessions only recorded the cutting plane.
        seeds = [v for v in bm.verts if abs(v.co.z - height) < precision
                 and (v.co.xy - center.xy).length <= span * 1.4]
    # Compute intermediate geometry, transform, or weight state.
    keep = {face for v in seeds for face in v.link_faces}
    # Guard boundary conditions and branch according to measured scene state.
    if not keep:
        raise ValueError(f'No original neck faces at the measured rim (plane z={height:.6g}). '
                         'Inspect the original opening and cut on a working copy.')

    # Follow split UV edges by position without welding the original UVs or weights.
    boundaries = {}
    # Compute intermediate geometry, transform, or weight state.
    mates = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for edge in bm.edges:
        # Guard boundary conditions and branch according to measured scene state.
        if edge.is_boundary:
            # Compute intermediate geometry, transform, or weight state.
            key = frozenset(tuple(round(c / precision) for c in v.co) for v in edge.verts)
            boundaries.setdefault(key, []).append(edge)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for group in boundaries.values():
        # Guard boundary conditions and branch according to measured scene state.
        if len(group) == 2:
            # Compute intermediate geometry, transform, or weight state.
            a, b = group
            # Compute intermediate geometry, transform, or weight state.
            mates[a], mates[b] = b, a
    # Compute intermediate geometry, transform, or weight state.
    pending = list(keep)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for face in pending:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for edge in face.edges:
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for other in mates.get(edge, edge).link_faces:
                if other not in keep:
                    keep.add(other)
                    pending.append(other)
    # Compute intermediate geometry, transform, or weight state.
    excluded = [face for face in bm.faces if face not in keep]
    # Guard boundary conditions and branch according to measured scene state.
    if excluded:
        bmesh.ops.delete(bm, geom=excluded, context='FACES')
    # Compute intermediate geometry, transform, or weight state.
    loose = [v for v in bm.verts if not v.link_faces]
    # Guard boundary conditions and branch according to measured scene state.
    if loose:
        bmesh.ops.delete(bm, geom=loose, context='VERTS')
    # Guard boundary conditions and branch according to measured scene state.
    if any((v.co.xy - center.xy).length > span * 1.85 or v.co.z > center.z + span * 1.6 for v in bm.verts):
        raise ValueError(f'The original cut includes geometry outside the neck even on the connected '
                         f'shell (z={height:.6g}, span={span:.6g}, faces={len(bm.faces)}). '
                         'Inspect the connected faces and choose a local cut on a working copy.')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return len(excluded)


# Helper routine for order ring ccw.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _order_ring_ccw(ring_verts, center):
    """Orient a closed topological ring CCW around XY and rotate to minimum angle."""
    # Compute intermediate geometry, transform, or weight state.
    ring_center = sum((v.co.xy for v in ring_verts), Vector((0.0, 0.0))) / len(ring_verts)
    # Compute intermediate geometry, transform, or weight state.
    area2 = 0.0
    # Compute intermediate geometry, transform, or weight state.
    n = len(ring_verts)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for i in range(n):
        # Compute intermediate geometry, transform, or weight state.
        a = ring_verts[i].co.xy - ring_center
        # Compute intermediate geometry, transform, or weight state.
        b = ring_verts[(i + 1) % n].co.xy - ring_center
        area2 += a.x * b.y - a.y * b.x
    # Compute intermediate geometry, transform, or weight state.
    ordered = list(ring_verts) if area2 >= 0 else list(reversed(ring_verts))
    # Compute intermediate geometry, transform, or weight state.
    start = min(range(n), key=lambda idx: atan2(ordered[idx].co.y - center.y, ordered[idx].co.x - center.x))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return ordered[start:] + ordered[:start]


# Helper routine for seam ring.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def seam_ring(bm, height, center, span, precision, target_radius=None):
    # Compute intermediate geometry, transform, or weight state.
    edges = [e for e in bm.edges if e.is_boundary and
             all(abs(v.co.z - height) < precision for v in e.verts)]
    # Compute intermediate geometry, transform, or weight state.
    adj = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for edge in edges:
        # Compute intermediate geometry, transform, or weight state.
        a, b = edge.verts
        adj[a].append(b)
        adj[b].append(a)
    # Compute intermediate geometry, transform, or weight state.
    visited = set()
    # Compute intermediate geometry, transform, or weight state.
    candidates = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for start in list(adj):
        # Guard boundary conditions and branch according to measured scene state.
        if start in visited:
            continue
        # Compute intermediate geometry, transform, or weight state.
        comp = []
        # Compute intermediate geometry, transform, or weight state.
        queue = [start]
        visited.add(start)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for node in queue:
            comp.append(node)
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for nxt in adj[node]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        # Guard boundary conditions and branch according to measured scene state.
        if len(comp) < 8 or any(len(adj[v]) != 2 for v in comp):
            continue
        # Walk edges topologically instead of sorting by atan2 so slightly
        # off-center or non-convex neck silhouettes still form a valid ring.
        walked = [comp[0]]
        # Compute intermediate geometry, transform, or weight state.
        prev = None
        # Compute intermediate geometry, transform, or weight state.
        curr = comp[0]
        # Converge iterative traversal or topology refinement until stable.
        while True:
            # Compute intermediate geometry, transform, or weight state.
            nxt = adj[curr][0] if adj[curr][0] != prev else adj[curr][1]
            # Guard boundary conditions and branch according to measured scene state.
            if nxt == walked[0]:
                break
            # Guard boundary conditions and branch according to measured scene state.
            if len(walked) > len(comp):
                walked = []
                break
            walked.append(nxt)
            # Compute intermediate geometry, transform, or weight state.
            prev, curr = curr, nxt
        # Guard boundary conditions and branch according to measured scene state.
        if len(walked) != len(comp):
            continue
        # Compute intermediate geometry, transform, or weight state.
        ring_center = sum((v.co.xy for v in walked), Vector((0.0, 0.0))) / len(walked)
        # Compute intermediate geometry, transform, or weight state.
        center_dist = (ring_center - center.xy).length
        # Compute intermediate geometry, transform, or weight state.
        max_rad = max((v.co.xy - ring_center).length for v in walked)
        # Compute intermediate geometry, transform, or weight state.
        avg_rad = sum((v.co.xy - ring_center).length for v in walked) / len(walked)
        # Guard boundary conditions and branch according to measured scene state.
        if center_dist <= span * 1.45 and max_rad <= span * 1.65:
            # Compute intermediate geometry, transform, or weight state.
            rad_ref = target_radius if target_radius is not None else span * 0.55
            # Compute intermediate geometry, transform, or weight state.
            score = center_dist + abs(avg_rad - rad_ref) * 0.5
            candidates.append((score, _order_ring_ccw(walked, center)))
    # Guard boundary conditions and branch according to measured scene state.
    if not candidates:
        # Compute intermediate geometry, transform, or weight state.
        vertices = set(v for e in edges for v in e.verts)
        raise ValueError(f'The cut did not produce a single closed ring inside the neck at z={height:.6g} '
                         f'({len(vertices)} boundary vertices, {len(edges)} edges)')
    candidates.sort(key=lambda item: item[0])
    # Return computed geometry, metrics, or structured diagnostic payload.
    return candidates[0][1]


# Helper routine for align body ring if needed.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _align_body_ring_if_needed(body_ring, game_ring, span, lower_height):
    """Gently align a slightly offset body neck rim toward the original neck rim."""
    # Compute intermediate geometry, transform, or weight state.
    body_center = sum((v.co.xy for v in body_ring), Vector((0.0, 0.0))) / len(body_ring)
    # Compute intermediate geometry, transform, or weight state.
    game_center = sum((v.co.xy for v in game_ring), Vector((0.0, 0.0))) / len(game_ring)
    # Compute intermediate geometry, transform, or weight state.
    body_rad = max(1e-6, sum((v.co.xy - body_center).length for v in body_ring) / len(body_ring))
    # Compute intermediate geometry, transform, or weight state.
    game_rad = max(1e-6, sum((v.co.xy - game_center).length for v in game_ring) / len(game_ring))
    # Compute intermediate geometry, transform, or weight state.
    offset = game_center - body_center
    # Compute intermediate geometry, transform, or weight state.
    scale = game_rad / body_rad
    # Compute intermediate geometry, transform, or weight state.
    needs_align = (
        offset.length > span * 0.04
        or abs(scale - 1.0) > 0.12
    )
    # Guard boundary conditions and branch according to measured scene state.
    if not needs_align or offset.length > span * 0.85 or not (0.4 <= scale <= 2.2):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return False
    # Compute intermediate geometry, transform, or weight state.
    rim_set = set(body_ring)
    # Compute intermediate geometry, transform, or weight state.
    ring_deltas = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for v in body_ring:
        # Compute intermediate geometry, transform, or weight state.
        target_xy = game_center + (v.co.xy - body_center) * scale
        # Compute intermediate geometry, transform, or weight state.
        delta_xy = target_xy - v.co.xy
        # Compute intermediate geometry, transform, or weight state.
        ring_deltas[v] = delta_xy
        v.co.x += delta_xy.x
        v.co.y += delta_xy.y
    # Smoothly feather the 1-ring below the cut to avoid a sharp step.
    neighbor_deltas = defaultdict(list)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for v, delta_xy in ring_deltas.items():
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for edge in v.link_edges:
            # Compute intermediate geometry, transform, or weight state.
            other = edge.other_vert(v)
            # Guard boundary conditions and branch according to measured scene state.
            if other not in rim_set and other.co.z < lower_height:
                neighbor_deltas[other].append(delta_xy)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for other, deltas in neighbor_deltas.items():
        # Compute intermediate geometry, transform, or weight state.
        avg = sum(deltas, Vector((0.0, 0.0))) / len(deltas)
        other.co.x += avg.x * 0.45
        other.co.y += avg.y * 0.45
    # Return computed geometry, metrics, or structured diagnostic payload.
    return True


# Helper routine for capture cut weights.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def capture_cut_weights(bm, sign):
    # Bisect interpolates the deform layer along each cut edge. Record the
    # result before combining meshes whose original group palettes differ.
    marker = bm.verts.layers.int.new(WEIGHT_POINT)
    # Compute intermediate geometry, transform, or weight state.
    layer = bm.verts.layers.deform.active
    # Guard boundary conditions and branch according to measured scene state.
    if layer is None:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return []
    # Compute intermediate geometry, transform, or weight state.
    table = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for vertex in bm.verts:
        table.append(dict(vertex[layer].items()))
        # Compute intermediate geometry, transform, or weight state.
        vertex[marker] = sign * len(table)
    bm.verts.layers.deform.remove(layer)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return table


# Helper routine for reference texture.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def reference_texture(reference, texture_path, created):
    # Guard boundary conditions and branch according to measured scene state.
    if not texture_path:
        # Compute intermediate geometry, transform, or weight state.
        slots = [slot.material for slot in reference.material_slots]
        # Guard boundary conditions and branch according to measured scene state.
        if len(slots) == 1 and slots[0]:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return slots[0], get_image_from_material(slots[0])
        # Compute intermediate geometry, transform, or weight state.
        material = bpy.data.materials.new(f'{reference.name} - Neck')
        created.append(material)
        # Return computed geometry, metrics, or structured diagnostic payload.
        return material, None
    # Compute intermediate geometry, transform, or weight state.
    path = Path(texture_path)
    # Guard boundary conditions and branch according to measured scene state.
    if not path.is_absolute() or not path.is_file() or path.suffix.lower() not in {'.dds', '.png', '.tga', '.bmp', '.jpg', '.jpeg'}:
        raise ValueError('Use an absolute path to the original DrawIB base color texture')
    # Compute intermediate geometry, transform, or weight state.
    image = bpy.data.images.load(str(path), check_existing=False)
    created.append(image)
    # Guard boundary conditions and branch according to measured scene state.
    if min(image.size) <= 0:
        raise ValueError('The chosen original base color is unreadable')
    # Compute intermediate geometry, transform, or weight state.
    image.colorspace_settings.name = 'sRGB'
    image.pack()
    # Compute intermediate geometry, transform, or weight state.
    mat = bpy.data.materials.new(f'{reference.name} - Neck Base Color')
    created.append(mat)
    # Compute intermediate geometry, transform, or weight state.
    mat.use_nodes = True
    # Compute intermediate geometry, transform, or weight state.
    nodes = mat.node_tree.nodes
    # Compute intermediate geometry, transform, or weight state.
    shader = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
    # Guard boundary conditions and branch according to measured scene state.
    if shader is None:
        # Compute intermediate geometry, transform, or weight state.
        shader = nodes.new('ShaderNodeBsdfPrincipled')
    # Compute intermediate geometry, transform, or weight state.
    output_node = next((n for n in nodes if n.type == 'OUTPUT_MATERIAL'), None)
    # Guard boundary conditions and branch according to measured scene state.
    if output_node is None:
        # Compute intermediate geometry, transform, or weight state.
        output_node = nodes.new('ShaderNodeOutputMaterial')
    # Compute intermediate geometry, transform, or weight state.
    surface_in = output_node.inputs.get('Surface') or (output_node.inputs[0] if output_node.inputs else None)
    # Compute intermediate geometry, transform, or weight state.
    bsdf_out = shader.outputs.get('BSDF') or (shader.outputs[0] if shader.outputs else None)
    # Guard boundary conditions and branch according to measured scene state.
    if surface_in is not None and bsdf_out is not None and not surface_in.is_linked:
        mat.node_tree.links.new(bsdf_out, surface_in)
    # Compute intermediate geometry, transform, or weight state.
    texture = nodes.new('ShaderNodeTexImage')
    # Compute intermediate geometry, transform, or weight state.
    texture.image = image
    # Compute intermediate geometry, transform, or weight state.
    color_out = texture.outputs.get('Color') or (texture.outputs[0] if texture.outputs else None)
    # Compute intermediate geometry, transform, or weight state.
    base_in = shader.inputs.get('Base Color') or (shader.inputs[0] if shader.inputs else None)
    # Guard boundary conditions and branch according to measured scene state.
    if color_out is None or base_in is None:
        raise RuntimeError('Could not connect neck base color texture to Principled BSDF')
    mat.node_tree.links.new(color_out, base_in)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return mat, image


# Helper routine for bridge rings.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def bridge_rings(bm, body, game, center, span, slot):
    def angle(vertex):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return atan2(vertex.co.y - center.y, vertex.co.x - center.x)

    # Compute intermediate geometry, transform, or weight state.
    a = b = 0
    # Compute intermediate geometry, transform, or weight state.
    triangles = []
    # Compute intermediate geometry, transform, or weight state.
    uv_layer = bm.loops.layers.uv[UV_NAME]
    # Compute intermediate geometry, transform, or weight state.
    normals = bm.loops.layers.float_vector[NORMALS]
    # Compute intermediate geometry, transform, or weight state.
    rim_vertices = set(body) | set(game)
    # Match the surviving surface normals at both cuts. The upper edge of
    # every shared game face must also keep that face's exact corner UVs.
    rim_normals = {v: sum((loop[normals] for loop in v.link_loops), Vector()).normalized()
                   for v in rim_vertices}
    # Compute intermediate geometry, transform, or weight state.
    upper_uv = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for i, vertex in enumerate(game):
        # Compute intermediate geometry, transform, or weight state.
        other = game[(i + 1) % len(game)]
        # Compute intermediate geometry, transform, or weight state.
        edge = bm.edges.get((vertex, other))
        # Compute intermediate geometry, transform, or weight state.
        edge_uv = {loop.vert: loop[uv_layer].uv.copy() for loop in edge.link_faces[0].loops}
        upper_uv.append((edge_uv[vertex], edge_uv[other]))
    # Converge iterative traversal or topology refinement until stable.
    while a < len(body) or b < len(game):
        # Compute intermediate geometry, transform, or weight state.
        lower, upper = body[a % len(body)], game[b % len(game)]
        # Compute intermediate geometry, transform, or weight state.
        following_lower = angle(body[a + 1]) if a + 1 < len(body) else angle(body[0]) + 2 * np.pi
        # Compute intermediate geometry, transform, or weight state.
        following_upper = angle(game[b + 1]) if b + 1 < len(game) else angle(game[0]) + 2 * np.pi
        # Guard boundary conditions and branch according to measured scene state.
        if b == len(game) or (a < len(body) and following_lower <= following_upper):
            triangles.append(((lower, body[(a + 1) % len(body)], upper), b % len(game)))
            a += 1
        else:
            triangles.append(((lower, game[(b + 1) % len(game)], upper), b))
            b += 1
    # Compute intermediate geometry, transform, or weight state.
    seam_edges = [bm.edges.get((v, ring[(i + 1) % len(ring)]))
                  for ring in (body, game) for i, v in enumerate(ring)]
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for verts, game_index in triangles:
        # Guard boundary conditions and branch according to measured scene state.
        if max((u.co - v.co).length for u, v in zip(verts, (*verts[1:], verts[0]))) > span * 1.15:
            raise ValueError('The two neck rings are too far apart to join')
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for u, v in zip(verts, (*verts[1:], verts[0])):
            # Compute intermediate geometry, transform, or weight state.
            edge = bm.edges.get((u, v))
            # Guard boundary conditions and branch according to measured scene state.
            if edge and edge.is_boundary:
                if edge.link_loops[0].vert == u:
                    verts = tuple(reversed(verts))
                break
        # Compute intermediate geometry, transform, or weight state.
        face = bm.faces.new(verts)
        # Compute intermediate geometry, transform, or weight state.
        face.material_index = slot
        # Compute intermediate geometry, transform, or weight state.
        face.smooth = True
        face.normal_update()
        # Guard boundary conditions and branch according to measured scene state.
        if face.calc_area() < 1e-10:
            raise ValueError('The neck join produced a collapsed triangle')
        # Compute intermediate geometry, transform, or weight state.
        first, last = game[game_index], game[(game_index + 1) % len(game)]
        # Compute intermediate geometry, transform, or weight state.
        edge_vector = last.co.xy - first.co.xy
        # Compute intermediate geometry, transform, or weight state.
        denom = max(edge_vector.length_squared, 1e-12)
        # Compute intermediate geometry, transform, or weight state.
        first_uv, last_uv = upper_uv[game_index]
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for loop in face.loops:
            # Extend the game neck color down the bridge. Projecting onto the
            # full original body can pick up clothing or an unrelated UV island.
            factor = (loop.vert.co.xy - first.co.xy).dot(edge_vector) / denom
            # Compute intermediate geometry, transform, or weight state.
            loop[uv_layer].uv = first_uv.lerp(last_uv, min(1.0, max(0.0, factor)))
            # Compute intermediate geometry, transform, or weight state.
            loop[normals] = rim_normals[loop.vert]
    # Guard boundary conditions and branch according to measured scene state.
    if any(not e.is_manifold or not e.is_contiguous for e in seam_edges):
        raise ValueError('The neck join left a gap or a reversed edge')
    # Every new diagonal must also have two consistently oriented faces.
    if any(not e.is_manifold or not e.is_contiguous for e in bm.edges
           if all(v in rim_vertices for v in e.verts)):
        raise ValueError('The neck join contains an unsealed bridge edge')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return len(triangles)


# Helper routine for measure neckline from references.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _measure_neckline_from_references(references):
    """Fallback neckline detector when no source armature exists (static/scripted meshes)."""
    if 'mesh_geometry' not in globals() or 'aperture_loops' not in globals():
        return None
    best = None
    for ref in references:
        mesh = getattr(ref, 'data', None)
        if mesh is None or not len(mesh.vertices) or not len(mesh.polygons):
            continue
        coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get('co', coords)
        mat = np.asarray(ref.matrix_world)
        world = coords.reshape(-1, 3) @ mat[:3, :3].T + mat[:3, 3]
        z_min, z_max = float(world[:, 2].min()), float(world[:, 2].max())
        height_span = z_max - z_min
        if height_span < 0.05:
            continue
        precision = max(1e-5, height_span * 1e-4)
        _, unique, welded, faces, _ = mesh_geometry(ref, precision)
        for loop in aperture_loops([tuple(welded[list(face)]) for face in faces]):
            rim = unique[loop]
            center = rim.mean(axis=0)
            rel_z = (center[2] - z_min) / height_span
            if not (0.55 <= rel_z <= 0.99):
                continue
            rad_x = float(np.ptp(rim[:, 0])) * 0.5
            rad_y = float(np.ptp(rim[:, 1])) * 0.5
            avg_rad = 0.5 * (rad_x + rad_y)
            if avg_rad < height_span * 0.015 or avg_rad > height_span * 0.25:
                continue
            theta = np.arctan2(rim[:, 1] - center[1], rim[:, 0] - center[0])
            ordered = np.sort(theta)
            gap = float(max(np.diff(ordered, append=ordered[0] + 2 * np.pi)))
            if gap >= 0.95:
                continue
            # Prefer higher, circular, centered openings on the upper torso.
            score = abs(center[0] - float(world[:, 0].mean())) + (1.0 - rel_z) * height_span * 0.5 + abs(rad_x - rad_y)
            span = max(avg_rad * 1.8, height_span * 0.06)
            plane = float(rim[:, 2].min() - span * 0.09)
            cand = (score, {
                'necklineSamples': len(rim),
                'neckCenter': center.tolist(),
                'neckSpan': float(span),
                'neckPlane': plane,
                'neckReference': ref.session_uid,
                'neckRimPoint': rim[0].tolist(),
            })
            if best is None or cand[0] < best[0]:
                best = cand
    return best[1] if best is not None else None


# Helper routine for join neck.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def join_neck(body, reference, profile, texture_path, draw_ib):
    if bpy.context.mode != 'OBJECT':
        raise ValueError('Switch Blender to Object Mode before joining the neck')
    center = Vector(profile['neckCenter'])
    span = profile['neckSpan']
    precision = span * .0002
    upper = profile['neckPlane']
    temporary, created, bmeshes = [], [], []
    try:
        material, image = reference_texture(reference, texture_path, created)
        body_source, game_source = (source_mesh(obj, temporary) for obj in (body, reference))
        snapshot = bpy.app.driver_namespace.get('mmt_workbench_baked_weights', {}).get(body.session_uid)
        if snapshot is None:
            snapshot = _load_mesh_weight_backup(body)
        neck = cut_half(game_source, upper, True, precision)
        bmeshes.append(neck)
        excluded = retain_original_neck(neck, profile, precision)
        game_faces = len(neck.faces)
        neck_weights = capture_cut_weights(neck, -1)
        slot = len(body.material_slots)
        for face in neck.faces:
            face.material_index = slot
        part = bpy.data.meshes.new('Original neck staging')
        temporary.append(part)
        for binding in body.material_slots:
            part.materials.append(binding.material)
        part.materials.append(material)
        neck.to_mesh(part)
        # Measure the original neck ring radius once so body ring selection and bridge span match true collar width.
        probe_span = max(span, 0.085)
        game_probe_ring = seam_ring(neck, upper, center, probe_span, precision)
        game_probe_center = sum((v.co.xy for v in game_probe_ring), Vector((0.0, 0.0))) / len(game_probe_ring)
        game_probe_radius = sum((v.co.xy - game_probe_center).length for v in game_probe_ring) / len(game_probe_ring)
        ring_span = max(span, game_probe_radius * 2.15)

        # Cut only shells intersecting the neck column first so separate collars,
        # hair or accessories crossing the same Z plane are preserved intact; fall
        # back to nearby planes or full-mesh bisect if needed.
        attempts = [
            (upper - span * .12, True),
            (upper - span * .12, False),
            (upper - span * .08, True),
            (upper - span * .16, True),
            (upper - span * .22, True),
            (upper - span * .05, True),
            (upper - span * .28, True),
        ]
        bm = body_weights = body_ring = game_ring = bridges = None
        aligned_rim = False
        chosen_lower = upper - span * .12
        last_error = None
        for lower_candidate, selective in attempts:
            trial_bm = None
            try:
                trial_bm = cut_half(
                    body_source, lower_candidate, False, precision,
                    snapshot[1] if snapshot else None,
                    center=Vector((game_probe_center.x, game_probe_center.y, center.z)),
                    span=ring_span,
                    selective_shells=selective,
                )
                trial_body_weights = capture_cut_weights(trial_bm, 1)
                origin = trial_bm.verts.layers.int.new(BODY_ORIGIN)
                for vertex in trial_bm.verts:
                    vertex[origin] = 1
                trial_bm.from_mesh(part)
                probe_center_3d = Vector((game_probe_center.x, game_probe_center.y, center.z))
                trial_body_ring = seam_ring(trial_bm, lower_candidate, probe_center_3d, ring_span, precision,
                                            target_radius=game_probe_radius)
                trial_game_ring = seam_ring(trial_bm, upper, probe_center_3d, ring_span, precision,
                                            target_radius=game_probe_radius)
                trial_aligned = _align_body_ring_if_needed(trial_body_ring, trial_game_ring, ring_span, lower_candidate)
                trial_bridges = bridge_rings(trial_bm, trial_body_ring, trial_game_ring, probe_center_3d, ring_span, slot)
                bm = trial_bm
                bmeshes.append(bm)
                body_weights = trial_body_weights
                body_ring = trial_body_ring
                game_ring = trial_game_ring
                bridges = trial_bridges
                aligned_rim = trial_aligned
                chosen_lower = lower_candidate
                break
            except ValueError as err:
                last_error = err
                if trial_bm is not None:
                    trial_bm.free()
        if bm is None:
            raise last_error or ValueError('Could not cut and bridge the replacement neck')

        output = bpy.data.meshes.new(f'{draw_ib} - Joined Neck')
        created.append(output)
        for binding in body.material_slots:
            output.materials.append(binding.material)
        output.materials.append(material)
        bm.to_mesh(output)
        uv = output.uv_layers[UV_NAME]
        output.uv_layers.active = uv
        uv.active_render = True
        normal_attr = output.attributes[NORMALS]
        output.normals_split_custom_set([tuple(item.vector) for item in normal_attr.data])
        output.attributes.remove(normal_attr)
        origin_attr = output.attributes[BODY_ORIGIN]
        body_vertices = np.array([item.value for item in origin_attr.data]) > 0
        output.attributes.remove(origin_attr)
        inherited = inherit_reference_attributes(output, body_source, game_source, body_vertices)
        result = bpy.data.objects.new(output.name, output)
        created.append(result)
        bpy.context.scene.collection.objects.link(result)
        present_objects([result.name])
        body.hide_set(True)
        body.hide_render = True
        if snapshot is not None and neck_weights:
            ref_group_names = [group.name for group in reference.vertex_groups]
            bpy.app.driver_namespace.setdefault('mmt_workbench_joined_weights', {})[result.session_uid] = (
                snapshot[0], body_weights, ref_group_names, neck_weights)
            _store_joined_weight_backup(output, snapshot[0], body_weights, ref_group_names, neck_weights)
        reply = {'drawIb': draw_ib, 'meshes': [result.name], 'originalNeckFaces': game_faces,
                 'excludedOriginalFaces': excluded, 'neckPlane': upper, 'neckMaterialIndex': slot,
                 'bridgeFaces': bridges, 'bodyRimVertices': len(body_ring), 'gameRimVertices': len(game_ring),
                 'originalTexture': image.name if image else None,
                 'faces': len(output.polygons), 'referenceUid': reference.session_uid}
        if aligned_rim:
            reply['alignedBodyRim'] = True
            reply['bodyCutPlane'] = chosen_lower
        if inherited:
            reply['inheritedAttributes'] = inherited
        return result, reply
    except Exception:
        if created:
            bpy.data.batch_remove(ids=created)
        raise
    finally:
        for bm in bmeshes:
            bm.free()
        for mesh in temporary:
            bpy.data.meshes.remove(mesh)


# Helper routine for join replacement neck.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def join_replacement_neck(body, reference, measurement=None, rig=None, texture_path=None, label="mod"):
    """Join the upper neck of a game reference mesh onto a static replacement body mesh.

    Parameters:
        body: Static replacement body mesh object or object name.
        reference: Original game mesh object or object name providing the upper neck rim.
        measurement: Optional neck measurement dict from trim_replacement_body or measure_neckline.
            When omitted, measured automatically from rig (if supplied) or directly from reference loops.
        rig: Optional source armature used for neckline measurement when measurement is None.
        texture_path: Optional diffuse texture path to assign to the preserved game neck material.
        label: Short object prefix label (for example a DrawIB hash).

    Returns:
        Tuple (joined_object, summary_dict) with rim vertex counts, bridge faces, and cut plane info.
        Optional helper: for layered collars or fused neck shells, customize the cut or bridge via bmesh.
    """
    scene = bpy.context.scene
    body_obj = scene.objects[body] if isinstance(body, str) else body
    ref_obj = scene.objects[reference] if isinstance(reference, str) else reference
    if body_obj is None or body_obj.type != "MESH":
        raise ValueError("Provide a valid static replacement MESH object for body")
    if ref_obj is None or ref_obj.type != "MESH":
        raise ValueError("Provide a valid reference MESH object for reference")
    # Resolve neckline measurement from explicit input, source rig, or pure reference loop geometry.
    profile = measurement
    if profile is None and rig is not None:
        rig_obj = scene.objects[rig] if isinstance(rig, str) else rig
        _, _, profile = measure_neckline([ref_obj], rig_obj)
    if profile is None:
        profile = _measure_neckline_from_references([ref_obj])
    if profile is None:
        raise ValueError("Could not automatically detect an open neckline loop on the reference mesh")
    return join_neck(body_obj, ref_obj, profile, texture_path, label)

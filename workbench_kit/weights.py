"""Rename the replacement's existing weights to the original DrawIB palette."""

# Numeric bone-slot weight remapping, finger correction, and surface fallback repair.
# Preserves existing valid numeric vertex groups and adapts to 4- or 8-influence reference meshes.
# Recovers embedded baked/joined weight backups or falls back to live groups and surface sampling.
# Provides stateless repair_numeric_weights() suitable for direct AI script invocation.
# Optional helper: callers may also call bpy.ops.mimi.* vertex-group tools or write custom transfers.


import base64
import json
import re
import unicodedata
import zlib
from collections import defaultdict
from math import isfinite

import bpy
from .view_utils import present_objects
from ..utils.part_split_utils import SourceSampler, read_vertex_weights
from ..utils.vertexgroup_utils import VertexGroupUtils
from .hands import reference_digit_chains, weighted_mesh
from .humanoid import humanoid_finger_key
from .static_pose import bake_pose
from .weight_io import normalize_weights, write_groups


WEIGHT_BACKUP_PROP = 'mmt_workbench_weight_backup'


# Helper routine for load weight backup.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _load_weight_backup(obj, reference):
    """Recover serialized weight backup embedded on mesh data (survives copies/merges)."""
    # Compute intermediate geometry, transform, or weight state.
    raw = obj.data.get(WEIGHT_BACKUP_PROP) if obj and getattr(obj, 'data', None) else None
    # Guard boundary conditions and branch according to measured scene state.
    if not isinstance(raw, str) or not raw:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None, False
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Compute intermediate geometry, transform, or weight state.
        decoded = json.loads(zlib.decompress(base64.b64decode(raw.encode('ascii'))).decode('utf-8'))
        # Compute intermediate geometry, transform, or weight state.
        names = list(decoded.get('names') or [])
        # Compute intermediate geometry, transform, or weight state.
        rows = [{int(k): float(v) for k, v in row.items()} for row in (decoded.get('rows') or [])]
        # Guard boundary conditions and branch according to measured scene state.
        if decoded.get('kind') == 'joined':
            # Compute intermediate geometry, transform, or weight state.
            ref_names = list(decoded.get('refNames') or [g.name for g in reference.vertex_groups])
            # Compute intermediate geometry, transform, or weight state.
            neck_rows = [{int(k): float(v) for k, v in row.items()} for row in (decoded.get('neckRows') or [])]
            # Return computed geometry, metrics, or structured diagnostic payload.
            return (names, rows, ref_names, neck_rows), False
        # Return computed geometry, metrics, or structured diagnostic payload.
        return (names, rows, [g.name for g in reference.vertex_groups], []), True
    except Exception:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None, False


# Helper routine for named finger.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def named_finger(name):
    # Compute intermediate geometry, transform, or weight state.
    match = re.fullmatch(r'(\u5de6|\u53f3)?(\u89aa\u6307|\u4eba\u6307|\u4e2d\u6307|\u85ac\u6307|\u5c0f\u6307)([0-3])(?:\.([LR]))?',
                         unicodedata.normalize('NFKC', name))
    # Guard boundary conditions and branch according to measured scene state.
    if not match:
        # Compute intermediate geometry, transform, or weight state.
        finger = humanoid_finger_key(name)
        # Guard boundary conditions and branch according to measured scene state.
        if finger:
            # Compute intermediate geometry, transform, or weight state.
            side, digit, index = finger
            # Return computed geometry, metrics, or structured diagnostic payload.
            return int(side == 'L'), digit, index
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    # Compute intermediate geometry, transform, or weight state.
    prefix, digit, level, suffix = match.groups()
    # Guard boundary conditions and branch according to measured scene state.
    if not (prefix or suffix):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    # Compute intermediate geometry, transform, or weight state.
    finger = ('\u89aa\u6307', '\u4eba\u6307', '\u4e2d\u6307', '\u85ac\u6307', '\u5c0f\u6307').index(digit)
    # Compute intermediate geometry, transform, or weight state.
    level = int(level) - (finger != 0)
    # Guard boundary conditions and branch according to measured scene state.
    if not 0 <= level < 3:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    # Return computed geometry, metrics, or structured diagnostic payload.
    return int(prefix == '\u5de6' or suffix == 'L'), finger, level


# Helper routine for rename mapping.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def rename_mapping(target, reference, palettes):
    # Compute intermediate geometry, transform, or weight state.
    source_names = [group.name for group in target.vertex_groups]
    # Compute intermediate geometry, transform, or weight state.
    accepted = set(palettes.values())
    # Compute intermediate geometry, transform, or weight state.
    max_slot = max(accepted) if accepted else -1
    # Compute intermediate geometry, transform, or weight state.
    locked_numeric = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for group in target.vertex_groups:
        # Guard boundary conditions and branch according to measured scene state.
        if re.fullmatch(r'0|[1-9][0-9]*', group.name):
            # Compute intermediate geometry, transform, or weight state.
            slot = int(group.name)
            # Guard boundary conditions and branch according to measured scene state.
            if 0 <= slot <= max_slot:
                locked_numeric[group.index] = slot
    # Guard boundary conditions and branch according to measured scene state.
    if source_names and len(locked_numeric) == len(source_names):
        # Already carries valid game numeric bone slots; keep exact slot IDs instead of
        # scrambling them with centroid-based spatial matching.
        merged = len(locked_numeric) - len(set(locked_numeric.values()))
        # Return computed geometry, metrics, or structured diagnostic payload.
        return locked_numeric, merged, 0, 0
    # Compute intermediate geometry, transform, or weight state.
    fingers = [(index, finger) for index, name in enumerate(source_names)
               if index not in locked_numeric and (finger := named_finger(name)) is not None]
    # Compute intermediate geometry, transform, or weight state.
    digit_targets = {}
    # Guard boundary conditions and branch according to measured scene state.
    if fingers:
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            chains = reference_digit_chains(*weighted_mesh(reference), group_indices=True)
            # Compute intermediate geometry, transform, or weight state.
            digit_targets = {index: palettes[chains[side, finger, level]] for index, (side, finger, level) in fingers}
        except ValueError:
            # Compute intermediate geometry, transform, or weight state.
            digit_targets = {}
    # The Model panel's "Rename by Location" uses this same implementation.
    VertexGroupUtils.match_vertex_groups(target, reference)
    # Compute intermediate geometry, transform, or weight state.
    mapping = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for group in target.vertex_groups:
        # Blender appends .001 etc. when several MMD groups match one palette entry.
        match = re.fullmatch(r'(\d+)(?:\.\d+)?', group.name)
        # Guard boundary conditions and branch according to measured scene state.
        if match and (slot := int(match[1])) in accepted:
            # Compute intermediate geometry, transform, or weight state.
            mapping[group.index] = slot
    # Compute intermediate geometry, transform, or weight state.
    corrected = sum(mapping.get(index) != slot for index, slot in digit_targets.items())
    mapping.update(digit_targets)
    # Preserve any pre-existing valid game numeric vertex groups untouched even
    # when mixed with named MMD/Blender bone groups on the same mesh.
    mapping.update(locked_numeric)
    # Compute intermediate geometry, transform, or weight state.
    merged = len(mapping) - len(set(mapping.values()))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return mapping, merged, len(digit_targets), corrected


# Helper routine for remap weights.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def remap_weights(entry, mapping):
    # Compute intermediate geometry, transform, or weight state.
    weights = defaultdict(float)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for group, weight in entry.items():
        # Guard boundary conditions and branch according to measured scene state.
        if group in mapping and isfinite(weight) and weight > 0:
            weights[mapping[group]] += weight
    # Return computed geometry, metrics, or structured diagnostic payload.
    return weights


# Helper routine for apply weights.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def apply_weights(scene, atlas, reference, snapshot, draw_ib, baked=False, weight_source='joined_snapshot'):
    # Guard boundary conditions and branch according to measured scene state.
    if bpy.context.mode != 'OBJECT':
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass
    # Compute intermediate geometry, transform, or weight state.
    warnings = []
    # Compute intermediate geometry, transform, or weight state.
    marker_name = '.mmt_workbench_baked_weight_point' if baked else '.mmt_workbench_weight_point'
    # Compute intermediate geometry, transform, or weight state.
    marker = atlas.data.attributes.get(marker_name)
    # Compute intermediate geometry, transform, or weight state.
    mmd_names, body, reference_names, neck = snapshot
    # Compute intermediate geometry, transform, or weight state.
    vertex_count = len(atlas.data.vertices)
    # Compute intermediate geometry, transform, or weight state.
    use_live_groups = False
    # Guard boundary conditions and branch according to measured scene state.
    if marker is not None and marker.domain == 'POINT' and marker.data_type == 'INT':
        # Compute intermediate geometry, transform, or weight state.
        point_ids = [element.value for element in marker.data]
    elif baked and marker is None:
        # Compute intermediate geometry, transform, or weight state.
        point_ids = list(range(1, vertex_count + 1))
    else:
        # Compute intermediate geometry, transform, or weight state.
        point_ids = list(range(1, vertex_count + 1))
        # Compute intermediate geometry, transform, or weight state.
        use_live_groups = True
        warnings.append(
            f'Mesh "{atlas.name}" has no weight snapshot attribute; using live vertex groups / surface transfer.'
        )

    # Guard boundary conditions and branch according to measured scene state.
    if not use_live_groups and (
        len(point_ids) != vertex_count
        or any(point > len(body) or point < -len(neck) or point == 0 for point in point_ids)
    ):
        # Compute intermediate geometry, transform, or weight state.
        use_live_groups = True
        warnings.append(
            f'Mesh "{atlas.name}" topology changed since weight snapshot; falling back to live vertex groups / surface transfer.'
        )

    # Guard boundary conditions and branch according to measured scene state.
    if use_live_groups:
        # Compute intermediate geometry, transform, or weight state.
        live_names = [group.name for group in atlas.vertex_groups]
        # Compute intermediate geometry, transform, or weight state.
        live_rows = [{entry.group: entry.weight for entry in v.groups if entry.weight > 0} for v in atlas.data.vertices]
        # Compute intermediate geometry, transform, or weight state.
        mmd_names, body, neck = live_names, live_rows, []
        # Compute intermediate geometry, transform, or weight state.
        point_ids = list(range(1, vertex_count + 1))
        # Compute intermediate geometry, transform, or weight state.
        weight_source = 'live_vertex_groups' if any(live_rows) else 'surface_transfer'

    # Compute intermediate geometry, transform, or weight state.
    current_names = [group.name for group in reference.vertex_groups]
    # Compute intermediate geometry, transform, or weight state.
    palette = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for index, name in enumerate(current_names):
        # Guard boundary conditions and branch according to measured scene state.
        if re.fullmatch(r'0|[1-9][0-9]*', name):
            # Compute intermediate geometry, transform, or weight state.
            slot = int(name)
            # Guard boundary conditions and branch according to measured scene state.
            if slot not in palette.values():
                palette[index] = slot
    # Guard boundary conditions and branch according to measured scene state.
    if not palette:
        raise ValueError('The original DrawIB reference has no numeric vertex groups to map weights to')
    # Compute intermediate geometry, transform, or weight state.
    palette_size = max(palette.values()) + 1
    # Guard boundary conditions and branch according to measured scene state.
    if palette_size > 10000:
        raise ValueError('The original DrawIB vertex group bone slot exceeds the supported range')
    # Compute intermediate geometry, transform, or weight state.
    ref_max_influences = max(
        (sum(1 for g in v.groups if g.weight > 1e-6) for v in reference.data.vertices),
        default=4,
    )
    # Compute intermediate geometry, transform, or weight state.
    max_influences = max(4, min(8, ref_max_influences))
    # Compute intermediate geometry, transform, or weight state.
    default_slot = min(palette.values())

    # Compute intermediate geometry, transform, or weight state.
    original = [body[point - 1] if 0 < point <= len(body) else {} for point in point_ids]
    # Compute intermediate geometry, transform, or weight state.
    used = sorted({group for entry in body for group, weight in entry.items() if weight > 0 and 0 <= group < len(mmd_names)})
    # Compute intermediate geometry, transform, or weight state.
    view = bpy.context.view_layer
    # Compute intermediate geometry, transform, or weight state.
    selection, active = list(bpy.context.selected_objects), view.objects.active
    # Compute intermediate geometry, transform, or weight state.
    hidden, hidden_render = atlas.hide_get(), atlas.hide_render
    # Compute intermediate geometry, transform, or weight state.
    created = []
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Compute intermediate geometry, transform, or weight state.
        mesh = atlas.data.copy()
        created.append(mesh)
        # Compute intermediate geometry, transform, or weight state.
        target = bpy.data.objects.new(f'{draw_ib} - Repaired Weights', mesh)
        created.append(target)
        # Compute intermediate geometry, transform, or weight state.
        target.matrix_world = atlas.matrix_world
        scene.collection.objects.link(target)
        view.update()
        # Batch assignments without changing the individual MMD influences.
        target.vertex_groups.clear()
        # Compute intermediate geometry, transform, or weight state.
        mmd_indices = {index: group for group, index in enumerate(used)}
        # Compute intermediate geometry, transform, or weight state.
        original = [remap_weights(entry, mmd_indices) for entry in original]
        write_groups(target, dict(enumerate(mmd_names[group] for group in used)),
                     original)
        # Compute intermediate geometry, transform, or weight state.
        mapping, merged, digit_groups, corrected_digits = rename_mapping(target, reference, palette) if used else ({}, 0, 0, 0)
        # Compute intermediate geometry, transform, or weight state.
        unmapped_groups = [mmd_names[used[idx]] for idx in range(len(used)) if idx not in mapping]
        # Compute intermediate geometry, transform, or weight state.
        sampler = None
        # Compute intermediate geometry, transform, or weight state.
        fallback = partial = pruned = neck_pruned = 0
        # Compute intermediate geometry, transform, or weight state.
        repaired = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for vertex, point, entry in zip(mesh.vertices, point_ids, original):
            # Guard boundary conditions and branch according to measured scene state.
            if point < 0 and -point - 1 < len(neck):
                weighted = remap_weights(neck[-point - 1], palette)
            else:
                remapped = sum(group in mapping for group in entry)
                weighted = remap_weights(entry, mapping)
                if weighted:
                    partial += remapped < len(entry)
            # Compute intermediate geometry, transform, or weight state.
            result = normalize_weights(weighted, max_influences=max_influences)
            # Guard boundary conditions and branch according to measured scene state.
            if not result and point > 0:
                # Only vertices with no surviving renamed weight can use the reference surface.
                if sampler is None:
                    sampler = SourceSampler(reference)
                result = normalize_weights(remap_weights(sampler.sample(target.matrix_world @ vertex.co), palette),
                                           max_influences=max_influences)
                fallback += 1
            # Guard boundary conditions and branch according to measured scene state.
            if not result:
                result = {default_slot: 1.0}
                fallback += 1
            # Guard boundary conditions and branch according to measured scene state.
            if len(weighted) > max_influences:
                pruned += 1
                neck_pruned += point < 0
            repaired.append(result)
        target.vertex_groups.clear()
        # The MIMIBlender exporter writes group indices as the blend indices, so
        # always emit contiguous 0..max_slot groups even when the imported
        # reference skipped unused vertex groups.
        write_groups(target, {slot: str(slot) for slot in range(palette_size)}, repaired)
        # Compute intermediate geometry, transform, or weight state.
        written = read_vertex_weights(target)
        # Compute intermediate geometry, transform, or weight state.
        bad_weight_verts = sum(
            1 for entry in written if len(entry) > max_influences or abs(sum(entry.values()) - 1) > 1e-3
        )
        # Guard boundary conditions and branch according to measured scene state.
        if bad_weight_verts:
            warnings.append(
                f'{bad_weight_verts} vertex/vertices had weight sum deviation after write; inspect skinning if needed.'
            )
        # Guard boundary conditions and branch according to measured scene state.
        if marker_name in mesh.attributes:
            mesh.attributes.remove(mesh.attributes[marker_name])
        # Guard boundary conditions and branch according to measured scene state.
        if WEIGHT_BACKUP_PROP in mesh:
            del mesh[WEIGHT_BACKUP_PROP]
        present_objects([target.name])
        atlas.hide_set(True)
        # Compute intermediate geometry, transform, or weight state.
        atlas.hide_render = True
    except Exception:
        # Guard boundary conditions and branch according to measured scene state.
        if created:
            bpy.data.batch_remove(ids=created)
        atlas.hide_set(hidden)
        # Compute intermediate geometry, transform, or weight state.
        atlas.hide_render = hidden_render
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for obj in selection:
            obj.select_set(True)
        # Compute intermediate geometry, transform, or weight state.
        view.objects.active = active
        raise

    # Compute intermediate geometry, transform, or weight state.
    summary = {
        'drawIb': draw_ib, 'meshes': [target.name], 'vertices': len(point_ids), 'neckVertices': len(neck),
        'renamedGroups': len(mapping), 'mergedGroups': merged, 'paletteSize': palette_size,
        'maxInfluences': max_influences, 'weightSource': weight_source,
        'digitGroups': digit_groups, 'correctedDigitGroups': corrected_digits, 'prunedVertices': pruned,
        'neckPrunedVertices': neck_pruned,
        'meshVerticesRemoved': 0, 'partialVertices': partial, 'fallbackVertices': fallback,
    }
    # Guard boundary conditions and branch according to measured scene state.
    if unmapped_groups:
        # Compute intermediate geometry, transform, or weight state.
        summary['unmappedGroups'] = unmapped_groups[:20]
    # Guard boundary conditions and branch according to measured scene state.
    if warnings:
        # Compute intermediate geometry, transform, or weight state.
        summary['warnings'] = warnings
    # Return computed geometry, metrics, or structured diagnostic payload.
    return target, summary


# Helper routine for world aabb.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _world_aabb(obj):
    # Compute intermediate geometry, transform, or weight state.
    mesh = getattr(obj, 'data', None)
    # Guard boundary conditions and branch according to measured scene state.
    if mesh is None or getattr(obj, 'type', '') != 'MESH' or not len(mesh.vertices):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    # Compute intermediate geometry, transform, or weight state.
    mat = obj.matrix_world
    # Compute intermediate geometry, transform, or weight state.
    xs, ys, zs = [], [], []
    # Compute intermediate geometry, transform, or weight state.
    step = max(1, len(mesh.vertices) // 2048)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for idx in range(0, len(mesh.vertices), step):
        # Compute intermediate geometry, transform, or weight state.
        pt = mat @ mesh.vertices[idx].co
        xs.append(pt.x)
        ys.append(pt.y)
        zs.append(pt.z)
    # Guard boundary conditions and branch according to measured scene state.
    if not xs:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    # Return computed geometry, metrics, or structured diagnostic payload.
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


# Helper routine for combine aabbs.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _combine_aabbs(meshes):
    # Compute intermediate geometry, transform, or weight state.
    boxes = [box for obj in meshes if (box := _world_aabb(obj)) is not None]
    # Guard boundary conditions and branch according to measured scene state.
    if not boxes:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return None
    mn = tuple(min(b[0][i] for b in boxes) for i in range(3))
    mx = tuple(max(b[1][i] for b in boxes) for i in range(3))
    return mn, mx


# Helper routine for aabb match score.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _aabb_match_score(target_box, ref_obj):
    if target_box is None:
        return (0.0, 0.0, 0.0)
    ref_box = _world_aabb(ref_obj)
    if ref_box is None:
        return (-1.0, -1.0, -1.0)
    t_min, t_max = target_box
    r_min, r_max = ref_box
    inter = [max(0.0, min(t_max[i], r_max[i]) - max(t_min[i], r_min[i])) for i in range(3)]
    t_ext = [max(0.0, t_max[i] - t_min[i]) for i in range(3)]
    r_ext = [max(0.0, r_max[i] - r_min[i]) for i in range(3)]
    t_vol = t_ext[0] * t_ext[1] * t_ext[2]
    r_vol = r_ext[0] * r_ext[1] * r_ext[2]
    inter_vol = inter[0] * inter[1] * inter[2]
    union_vol = t_vol + r_vol - inter_vol
    iou_3d = (inter_vol / union_vol) if union_vol > 1e-9 else 0.0
    z_union = max(t_max[2], r_max[2]) - min(t_min[2], r_min[2])
    z_iou = (inter[2] / z_union) if z_union > 1e-6 else 0.0
    t_center = [(t_min[i] + t_max[i]) * 0.5 for i in range(3)]
    r_center = [(r_min[i] + r_max[i]) * 0.5 for i in range(3)]
    diag = max(1e-4, ((t_ext[0] ** 2) + (t_ext[1] ** 2) + (t_ext[2] ** 2)) ** 0.5)
    dist_score = -((((t_center[0] - r_center[0]) ** 2 + (t_center[1] - r_center[1]) ** 2 + (t_center[2] - r_center[2]) ** 2) ** 0.5) / diag)
    numeric_vgs = sum(1 for g in getattr(ref_obj, 'vertex_groups', ()) if re.fullmatch(r'0|[1-9][0-9]*', g.name))
    # Round floating-point scores so geometrically identical fixtures tie-break deterministically by name.
    primary = round(iou_3d * 2.0 + z_iou * 1.5 + dist_score * 0.25, 4)
    secondary = round(z_iou, 4)
    return (primary, secondary, numeric_vgs)


# Helper routine for match reference by name.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _match_reference_by_name(references, namespace, requested):
    needle = str(requested or '').strip()
    if not needle:
        return None
    comp_names = namespace.get('mmt_workbench_reference_components', {})
    low = needle.lower()
    exact = [
        obj for obj in references
        if obj.name == needle or comp_names.get(obj.session_uid, '') == needle
    ]
    if exact:
        return exact[0]
    ci = [
        obj for obj in references
        if obj.name.lower() == low or comp_names.get(obj.session_uid, '').lower() == low
    ]
    if ci:
        return ci[0]
    # Support short component suffixes such as "-4" or "4" when unique within this DrawIB.
    suffix = low if low.startswith('-') else f'-{low}'
    suffixed = [
        obj for obj in references
        if comp_names.get(obj.session_uid, obj.name).lower().endswith(suffix)
        or obj.name.lower().split('.')[0].endswith(suffix)
    ]
    if len(suffixed) == 1:
        return suffixed[0]
    return None


# Helper routine for baked reference.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def baked_reference(scene, namespace, source_ids, draw_ib, requested, target_meshes=None):
    draw_ibs = namespace.get('mmt_workbench_reference_draw_ibs', {})
    comp_names = namespace.get('mmt_workbench_reference_components', {})
    all_refs = [obj for obj in scene.objects if obj.type == 'MESH' and draw_ibs.get(obj.session_uid) == draw_ib]
    if not all_refs:
        raise ValueError(f'No imported reference mesh found in the scene for DrawIB {draw_ib}')
    if requested:
        matched = _match_reference_by_name(all_refs, namespace, requested)
        if matched is None:
            available = sorted({comp_names.get(obj.session_uid, obj.name) for obj in all_refs})
            raise ValueError(
                f'Reference "{requested}" not found for DrawIB {draw_ib}. Available submeshes: {", ".join(available)}'
            )
        return matched, False
    references = list(all_refs)
    trim = next((result for (_, target), (ids, result) in namespace.get('mmt_workbench_body_trims', {}).items()
                 if target == draw_ib and tuple(sorted(ids)) == source_ids), None)
    alignment = namespace.get('mmt_workbench_alignments', {}).get(source_ids)
    scripted = source_ids == namespace.get('mmt_workbench_scripted_meshes')
    uid = trim.get('neckReference') if trim else alignment[0] if alignment else None
    if uid is None and scripted:
        uid = namespace.get('mmt_workbench_scripted_reference')
    if uid is not None:
        narrowed = [obj for obj in references if obj.session_uid == uid]
        if narrowed:
            return narrowed[0], False
    saved_submesh = (namespace.get('mmt_workbench_target_submeshes') or {}).get(draw_ib)
    if saved_submesh:
        matched = _match_reference_by_name(references, namespace, saved_submesh)
        if matched is not None:
            return matched, False
    if len(references) == 1:
        return references[0], False
    target_box = _combine_aabbs(target_meshes or ())
    references.sort(
        key=lambda obj: (
            tuple(-v for v in _aabb_match_score(target_box, obj)),
            comp_names.get(obj.session_uid, obj.name),
            obj.name,
        )
    )
    return references[0], True


# Helper routine for repair numeric weights.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def repair_numeric_weights(target, reference, label="mod", baked_snapshot=None, joined_snapshot=None):
    """Map replacement vertex weights onto the reference mesh's numeric bone palette and normalize.

    Parameters:
        target: Replacement mesh object or object name (baked, neck-joined, atlas-packed, or live).
        reference: Original game mesh object or name supplying the target numeric vertex group palette.
        label: Short object/collection prefix label (for example a DrawIB hash).
        baked_snapshot: Optional (group_names, weight_rows) tuple from static pose baking.
        joined_snapshot: Optional (mmd_names, body_rows, ref_names, neck_rows) tuple from neck join.

    Returns:
        Tuple (weighted_object, summary_dict) with mapped/merged/fallback vertex counts and warnings.
        Preserves already-valid numeric bone IDs, adapts automatically to 4- or 8-influence games,
        and falls back to mesh weight backups, live groups, or surface sampling when needed.
    """
    scene = bpy.context.scene
    target_obj = scene.objects[target] if isinstance(target, str) else target
    ref_obj = scene.objects[reference] if isinstance(reference, str) else reference
    if target_obj is None or target_obj.type != "MESH":
        raise ValueError("Provide a valid replacement MESH object for target")
    if ref_obj is None or ref_obj.type != "MESH":
        raise ValueError("Provide a valid reference MESH object for reference")
    # Resolve the best available weight lineage without requiring external state dictionaries.
    ref_names = [group.name for group in ref_obj.vertex_groups]
    if joined_snapshot is not None:
        snapshot = joined_snapshot
        baked = False
        weight_source = "joined_snapshot"
    elif baked_snapshot is not None:
        snapshot = (baked_snapshot[0], baked_snapshot[1], ref_names, [])
        baked = True
        weight_source = "baked_snapshot"
    else:
        backup_snapshot, backup_baked = _load_weight_backup(target_obj, ref_obj)
        if backup_snapshot is not None:
            snapshot = backup_snapshot
            baked = backup_baked
            weight_source = "mesh_backup"
        else:
            live_names = [group.name for group in target_obj.vertex_groups]
            live_rows = [
                {entry.group: entry.weight for entry in v.groups if entry.weight > 0}
                for v in target_obj.data.vertices
            ]
            snapshot = (live_names, live_rows, ref_names, [])
            baked = True
            weight_source = "live_vertex_groups" if any(live_rows) else "surface_transfer"
    return apply_weights(scene, target_obj, ref_obj, snapshot, label, baked=baked, weight_source=weight_source)

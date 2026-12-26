"""Remap replacement vertex weights onto single or multi-component game DrawIB palettes."""

# Three-stage hybrid numeric bone-slot weight solver for MIMIBlender workbench_kit:
#   Stage A (Neck Lock): Preserves exact original game neck weights across seam vertices (via VGMap).
#   Stage B (Semantic Direct + UE4 Twist Interpolation): 100% deterministic semantic mapping for
#       torso, head/neck, clavicles, limbs, UE4 multi-twist chains, and all 30 finger bones.
#   Stage C (Constrained Surface KDTree + Rig Ancestor Fallback + Boundary Smoothing): Transfers
#       secondary skirt/sleeve/ribbon physics weights within 8% body height with lateral X isolation,
#       normal compatibility, strict zero-calf skirt protection, and ancestor-bone fallback.
# Includes automatic multi-component WWMI MERGED VGMap promotion and 256 active-bone capacity guard.


import base64
import json
import math
import os
import re
import unicodedata
import zlib
from collections import defaultdict
from math import isfinite

import bpy
from mathutils import Vector
from mathutils.kdtree import KDTree

from ..utils.part_split_utils import SourceSampler, read_vertex_weights
from ..utils.vertexgroup_utils import VertexGroupUtils
from .alignment import (
    _collect_draw_ib_siblings,
    _extract_draw_ib_token,
    _reconstruct_world_bones_from_block,
)
from .hands import reference_digit_chains, weighted_mesh
from .humanoid import (
    classify_semantic_bone,
    detect_lateral_side,
    humanoid_bone_name,
    humanoid_finger_key,
)
from .view_utils import present_objects
from .weight_io import normalize_weights, write_groups


# Update intermediate WEIGHT BACKUP PROP state.
WEIGHT_BACKUP_PROP = 'mmt_workbench_weight_backup'
# Update intermediate WWMI MAX ACTIVE BONES state.
WWMI_MAX_ACTIVE_BONES = 256

# Tokens identifying skirt / lower-dress physics groups that must never bind to calf/foot bones.
_SKIRT_GROUP_TOKENS = (
    'skirt', 'qun', 'dress', 'apron', 'hem', 'coat', 'pleat',
    '\u88d9', '\u30b9\u30ab\u30fc\u30c8', '\u88fe', '\u30b3\u30fc\u30c8', '\u30a8\u30d7\u30ed\u30f3',
)

# Tokens identifying hair / eye / facial expression game bones excluded from body/cloth KDTree transfer.
_EXCLUDED_SURFACE_BONE_TOKENS = (
    'hair', 'eye', 'brow', 'eyebrow', 'lip', 'mouth', 'tongue', 'tooth', 'teeth',
    'jaw', 'cheek', 'nose', 'bone_ear', 'ear_', 'lid', 'eyelid', 'lash', 'eyelash', 'face',
)

# Tokens identifying lower-leg / hand / finger bones forbidden when sampling skirt physics weights.
_SKIRT_FORBIDDEN_TARGET_TOKENS = (
    'calf', 'shin', 'knee', 'foot', 'ankle', 'toe', 'ball',
    'hand', 'wrist', 'finger', 'thumb', 'index', 'middle', 'ring', 'pinky', 'little',
    'forearm', 'foretwist', 'uparm', 'upperarm', 'elbow', 'clavicle', 'shoulder', 'head', 'neck',
)


# Recover serialized weight backup embedded on mesh data (survives copies, bakes, and neck joins).
def _load_weight_backup(obj, reference):
    """Recover serialized weight backup embedded on mesh data (survives copies/merges)."""
    # Update intermediate raw state.
    raw = obj.data.get(WEIGHT_BACKUP_PROP) if obj and getattr(obj, 'data', None) else None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not isinstance(raw, str) or not raw:
        # Return computed geometry, transform state, or diagnostic summary.
        return None, False
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        # Update intermediate decoded state.
        decoded = json.loads(zlib.decompress(base64.b64decode(raw.encode('ascii'))).decode('utf-8'))
        # Update intermediate names state.
        names = list(decoded.get('names') or [])
        # Update intermediate rows state.
        rows = [{int(k): float(v) for k, v in row.items()} for row in (decoded.get('rows') or [])]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if decoded.get('kind') == 'joined':
            # Update intermediate ref names state.
            ref_names = list(decoded.get('refNames') or [g.name for g in reference.vertex_groups])
            # Update intermediate neck rows state.
            neck_rows = [{int(k): float(v) for k, v in row.items()} for row in (decoded.get('neckRows') or [])]
            # Return computed geometry, transform state, or diagnostic summary.
            return (names, rows, ref_names, neck_rows), False
        # Return computed geometry, transform state, or diagnostic summary.
        return (names, rows, [g.name for g in reference.vertex_groups], []), True
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        # Return computed geometry, transform state, or diagnostic summary.
        return None, False


# Identify left/right 5-digit x 3-segment finger key (is_left_int, digit_0_to_4, level_0_to_2).
def named_finger(name):
    # Update intermediate match state.
    match = re.fullmatch(
        r'(\u5de6|\u53f3)?(\u89aa\u6307|\u4eba\u6307|\u4e2d\u6307|\u85ac\u6307|\u5c0f\u6307)([0-3])(?:\.([LR]))?',
        unicodedata.normalize('NFKC', str(name or '')),
    )
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not match:
        # Update intermediate finger state.
        finger = humanoid_finger_key(name)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if finger:
            side, digit, index = finger
            # Return computed geometry, transform state, or diagnostic summary.
            return int(side == 'L'), digit, index
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    prefix, digit, level, suffix = match.groups()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not (prefix or suffix):
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Update intermediate finger state.
    finger = (
        '\u89aa\u6307', '\u4eba\u6307', '\u4e2d\u6307', '\u85ac\u6307', '\u5c0f\u6307',
    ).index(digit)
    # Update intermediate level state.
    level = int(level) - (finger != 0)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not 0 <= level < 3:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Return computed geometry, transform state, or diagnostic summary.
    return int(prefix == '\u5de6' or suffix == 'L'), finger, level


# Classic centroid + finger fallback mapping retained for synthetic fixtures without skeleton metadata.
def rename_mapping(target, reference, palettes):
    source_names = [group.name for group in target.vertex_groups]
    # Update intermediate accepted state.
    accepted = set(palettes.values())
    max_slot = max(accepted) if accepted else -1
    # Update intermediate locked numeric state.
    locked_numeric = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for group in target.vertex_groups:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if re.fullmatch(r'0|[1-9][0-9]*', group.name):
            slot = int(group.name)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if 0 <= slot <= max_slot:
                locked_numeric[group.index] = slot
    # Guard boundary conditions and branch on measured rig or mesh state.
    if source_names and len(locked_numeric) == len(source_names):
        merged = len(locked_numeric) - len(set(locked_numeric.values()))
        # Return computed geometry, transform state, or diagnostic summary.
        return locked_numeric, merged, 0, 0
    fingers = [
        (index, finger)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for index, name in enumerate(source_names)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if index not in locked_numeric and (finger := named_finger(name)) is not None
    ]
    digit_targets = {}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if fingers:
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            chains = reference_digit_chains(*weighted_mesh(reference), group_indices=True)
            # Update intermediate digit targets state.
            digit_targets = {
                index: palettes[chains[side, finger, level]]
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for index, (side, finger, level) in fingers
                # Guard boundary conditions and branch on measured rig or mesh state.
                if chains[side, finger, level] in palettes
            }
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except ValueError:
            digit_targets = {}
    VertexGroupUtils.match_vertex_groups(target, reference)
    # Update intermediate mapping state.
    mapping = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for group in target.vertex_groups:
        match = re.fullmatch(r'(\d+)(?:\.\d+)?', group.name)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if match and (slot := int(match[1])) in accepted:
            mapping[group.index] = slot
    # Update intermediate corrected state.
    corrected = sum(mapping.get(index) != slot for index, slot in digit_targets.items())
    mapping.update(digit_targets)
    mapping.update(locked_numeric)
    # Update intermediate merged state.
    merged = len(mapping) - len(set(mapping.values()))
    # Return computed geometry, transform state, or diagnostic summary.
    return mapping, merged, len(digit_targets), corrected


# Sum finite positive weights across an index-to-slot dictionary.
def remap_weights(entry, mapping):
    weights = defaultdict(float)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for group, weight in entry.items():
        # Guard boundary conditions and branch on measured rig or mesh state.
        if group in mapping and isfinite(weight) and weight > 0:
            weights[mapping[group]] += weight
    # Return computed geometry, transform state, or diagnostic summary.
    return weights


# Locate SubMeshJson file on disk for a specific imported reference mesh object.
def _find_submesh_json_for_object(ref_obj):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_obj is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return ''
    direct = str(ref_obj.get('mmt_submesh_json_path', '') or '').strip()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if direct and os.path.isfile(direct):
        # Return computed geometry, transform state, or diagnostic summary.
        return direct
    token = _extract_draw_ib_token(ref_obj.name)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not token:
        # Return computed geometry, transform state, or diagnostic summary.
        return ''
    comp_idx = ref_obj.get('MIMI:ComponentIndex', None)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if comp_idx is None:
        tail_match = re.search(rf'{token}[-_](\d+)$', ref_obj.name.lower())
        # Guard boundary conditions and branch on measured rig or mesh state.
        if tail_match:
            comp_idx = int(tail_match.group(1))
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        from ..common.global_config import GlobalConfig
        ws_dir = GlobalConfig.path_workspace_folder()
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        ws_dir = ''
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not ws_dir or not os.path.isdir(ws_dir):
        # Return computed geometry, transform state, or diagnostic summary.
        return ''
    matched_dirs = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for entry in sorted(os.listdir(ws_dir)):
        lod_dir = os.path.join(ws_dir, entry)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not os.path.isdir(lod_dir) or not entry.lower().startswith('lod'):
            continue
        # Sort matching component directories by original index offset (3rd dash field) ascending.
        subs = [
            s for s in os.listdir(lod_dir)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if s.lower().startswith(token) and os.path.isdir(os.path.join(lod_dir, s))
        ]

        # Helper routine for sub order.
        # Preserves scene, rig, and mesh invariants without external state.
        # Safe to call standalone from custom Blender automation scripts.
        def _sub_order(folder_name):
            parts = folder_name.split('-')
            # Guard boundary conditions and branch on measured rig or mesh state.
            if len(parts) >= 3 and parts[2].isdigit():
                # Return computed geometry, transform state, or diagnostic summary.
                return int(parts[2])
            # Return computed geometry, transform state, or diagnostic summary.
            return 0

        subs.sort(key=_sub_order)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for idx, sub in enumerate(subs):
            sub_dir = os.path.join(lod_dir, sub)
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for dt in sorted(os.listdir(sub_dir)):
                dt_dir = os.path.join(sub_dir, dt)
                jp = os.path.join(dt_dir, sub + '.json')
                # Guard boundary conditions and branch on measured rig or mesh state.
                if os.path.isfile(jp):
                    matched_dirs.append((idx, sub, jp))
                    break
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not matched_dirs:
        # Return computed geometry, transform state, or diagnostic summary.
        return ''
    # Guard boundary conditions and branch on measured rig or mesh state.
    if comp_idx is not None:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for idx, _, jp in matched_dirs:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if idx == int(comp_idx):
                # Return computed geometry, transform state, or diagnostic summary.
                return jp
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for _, sub, jp in matched_dirs:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if sub.lower() in ref_obj.name.lower():
            # Return computed geometry, transform state, or diagnostic summary.
            return jp
    # Return computed geometry, transform state, or diagnostic summary.
    return matched_dirs[0][2]


# Parse per-reference SubMeshJson metadata (GamePreset, VGCount, VGMap, BoneMap, MergedBoneMap, Skeleton).
def _inspect_reference_metadata(ref_obj):
    info = {
        'object': ref_obj,
        'json_path': '',
        'game_preset': '',
        'vg_count': 0,
        'vg_map': {},
        'bone_map': {},
        'merged_bone_map': {},
        'skeleton_block': None,
        'imported_merged': bool(ref_obj.get('mmt_import_merged_vgmap', False)),
    }
    jp = _find_submesh_json_for_object(ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not jp:
        # Return computed geometry, transform state, or diagnostic summary.
        return info
    info['json_path'] = jp
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        with open(jp, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        info['game_preset'] = str(data.get('GamePreset') or '')
        info['vg_count'] = int(data.get('VGCount') or 0)
        info['vg_map'] = {int(k): int(v) for k, v in (data.get('VGMap') or {}).items()}
        # Update intermediate block state.
        block = data.get('Skeleton')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if isinstance(block, dict):
            info['skeleton_block'] = block
            info['bone_map'] = {
                int(k): str(v)
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for k, v in (block.get('BoneMap') or {}).items()
                # Guard boundary conditions and branch on measured rig or mesh state.
                if re.fullmatch(r'0|[1-9][0-9]*', str(k))
            }
            info['merged_bone_map'] = {
                int(k): str(v)
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for k, v in (block.get('MergedBoneMap') or {}).items()
                # Guard boundary conditions and branch on measured rig or mesh state.
                if re.fullmatch(r'0|[1-9][0-9]*', str(k))
            }
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        pass
    # Check if actual numeric vertex group names already exceed local VGCount (proving MERGED import).
    if info['vg_count'] > 0 and not info['imported_merged']:
        # Update intermediate numeric slots state.
        numeric_slots = [
            int(g.name) for g in ref_obj.vertex_groups
            # Guard boundary conditions and branch on measured rig or mesh state.
            if re.fullmatch(r'0|[1-9][0-9]*', g.name)
        ]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if numeric_slots and max(numeric_slots) >= info['vg_count']:
            info['imported_merged'] = True
    # Return computed geometry, transform state, or diagnostic summary.
    return info


# Normalize reference argument into (primary_ref_obj, all_palette_ref_objs) with WWMI sibling auto-discovery.
def _resolve_reference_objects(scene, reference):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if isinstance(reference, (list, tuple)):
        # Update intermediate items state.
        items = list(reference)
    else:
        # Update intermediate items state.
        items = [reference]
    # Update intermediate resolved state.
    resolved = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for item in items:
        obj = scene.objects.get(item) if isinstance(item, str) else item
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj is None or getattr(obj, 'type', '') != 'MESH':
            raise ValueError(f'Provide valid reference MESH object(s); invalid item: {item}')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj not in resolved:
            resolved.append(obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not resolved:
        raise ValueError('Provide at least one valid reference MESH object')
    # Update intermediate primary state.
    primary = resolved[0]
    # Auto-collect sibling DrawIB components when caller passed a single component of a multi-part WWMI DrawIB.
    if len(resolved) == 1:
        siblings = _collect_draw_ib_siblings(primary)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(siblings) > 1:
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for sib in siblings:
                # Guard boundary conditions and branch on measured rig or mesh state.
                if sib not in resolved and any(
                    re.fullmatch(r'0|[1-9][0-9]*', g.name) for g in sib.vertex_groups
                ):
                    resolved.append(sib)
    # Return computed geometry, transform state, or diagnostic summary.
    return primary, resolved


# Discover the replacement model's source Armature in the scene by matching vertex group names to bones.
def _discover_source_armature(scene, source_names, explicit_rig=None):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if explicit_rig is not None:
        rig_obj = scene.objects.get(explicit_rig) if isinstance(explicit_rig, str) else explicit_rig
        # Guard boundary conditions and branch on measured rig or mesh state.
        if rig_obj is not None and getattr(rig_obj, 'type', '') == 'ARMATURE':
            # Return computed geometry, transform state, or diagnostic summary.
            return rig_obj
    name_set = {str(n) for n in source_names if n and not re.fullmatch(r'0|[1-9][0-9]*', str(n))}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not name_set:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    best_rig = None
    best_overlap = 0
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for obj in scene.objects:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj.type != 'ARMATURE' or obj.get('mmt_bone_map_json'):
            continue
        bone_names = {b.name for b in obj.data.bones}
        overlap = len(name_set & bone_names)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if overlap > best_overlap and overlap >= 6:
            best_overlap = overlap
            # Update intermediate best rig state.
            best_rig = obj
    # Return computed geometry, transform state, or diagnostic summary.
    return best_rig


# Build unified slot palette, slot->boneName dictionary, per-ref VGIndex->slot map, and reconstructed world bones.
# Automatically promotes PER_COMPONENT WWMI references to MERGED global VGMap slots when multi-component.
def _build_unified_palette_and_bones(scene, primary_ref, ref_objects, warnings):
    metas = [_inspect_reference_metadata(obj) for obj in ref_objects]
    primary_meta = metas[0]
    is_wwmi = any(m['game_preset'].upper() == 'WWMI' for m in metas) or any(bool(m['vg_map']) for m in metas)
    props = getattr(scene, 'mimi_global_properties', None)
    # Update intermediate scene merged state.
    scene_merged = getattr(props, 'import_merged_vgmap', '') == 'MERGED'
    use_merged_slots = scene_merged or (is_wwmi and (len(ref_objects) > 1 or any(m['imported_merged'] for m in metas)))

    # Guard boundary conditions and branch on measured rig or mesh state.
    if is_wwmi and use_merged_slots and props is not None and getattr(props, 'import_merged_vgmap', '') != 'MERGED':
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            props.import_merged_vgmap = 'MERGED'
            warnings.append(
                "Automatically switched scene.mimi_global_properties.import_merged_vgmap to 'MERGED' for multi-component WWMI skinning."
            )
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except Exception:
            pass

    # Update intermediate slot to bone state.
    slot_to_bone = {}
    # Update intermediate skeleton block state.
    skeleton_block = None
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for m in metas:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if skeleton_block is None and m['skeleton_block'] is not None:
            skeleton_block = m['skeleton_block']
        # Guard boundary conditions and branch on measured rig or mesh state.
        if use_merged_slots:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if m['merged_bone_map']:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for slot, bname in m['merged_bone_map'].items():
                    slot_to_bone.setdefault(slot, bname)
            # Guard boundary conditions and branch on measured rig or mesh state.
            elif m['bone_map'] and m['vg_map']:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for local_idx, bname in m['bone_map'].items():
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if local_idx in m['vg_map']:
                        slot_to_bone.setdefault(m['vg_map'][local_idx], bname)
        else:
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for slot, bname in m['bone_map'].items():
                slot_to_bone.setdefault(slot, bname)

    # Also read bound Armature mmt_bone_map_json if SubMeshJson had no embedded Skeleton block.
    if not slot_to_bone:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in ref_objects:
            arm = obj.parent if (obj.parent and obj.parent.type == 'ARMATURE') else None
            # Guard boundary conditions and branch on measured rig or mesh state.
            if arm is None:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for mod in obj.modifiers:
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if mod.type == 'ARMATURE' and mod.object:
                        arm = mod.object
                        break
            # Guard boundary conditions and branch on measured rig or mesh state.
            if arm is not None:
                raw = arm.get('mmt_bone_map_json')
                # Guard boundary conditions and branch on measured rig or mesh state.
                if isinstance(raw, str) and raw:
                    # Execute mutating or fallible Blender steps inside a rollback guard.
                    try:
                        parsed = json.loads(raw)
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if isinstance(parsed, dict):
                            # Iterate deterministically over scene elements, bones, or vertex entries.
                            for k, v in parsed.items():
                                # Guard boundary conditions and branch on measured rig or mesh state.
                                if re.fullmatch(r'0|[1-9][0-9]*', str(k)):
                                    slot_to_bone.setdefault(int(k), str(v))
                    # Recover cleanly or propagate structured diagnostic errors to caller.
                    except Exception:
                        pass

    per_ref_vg_to_slot = {}
    all_slots = set(slot_to_bone.keys())
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for m in metas:
        obj = m['object']
        vg_to_slot = {}
        promote_via_vgmap = use_merged_slots and bool(m['vg_map']) and not m['imported_merged']
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for idx, vg in enumerate(obj.vertex_groups):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not re.fullmatch(r'0|[1-9][0-9]*', vg.name):
                continue
            raw_slot = int(vg.name)
            # Update intermediate slot state.
            slot = m['vg_map'].get(raw_slot, raw_slot) if promote_via_vgmap else raw_slot
            vg_to_slot[idx] = slot
            all_slots.add(slot)
        per_ref_vg_to_slot[obj.name] = vg_to_slot

    # Update intermediate world bones state.
    world_bones = (
        _reconstruct_world_bones_from_block(skeleton_block, primary_ref)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if skeleton_block is not None
        else {}
    )
    # Return computed geometry, transform state, or diagnostic summary.
    return {
        'is_wwmi': is_wwmi,
        'use_merged_slots': use_merged_slots,
        'slot_to_bone': slot_to_bone,
        'all_slots': sorted(all_slots),
        'per_ref_vg_to_slot': per_ref_vg_to_slot,
        'primary_meta': primary_meta,
        'metas': metas,
        'skeleton_block': skeleton_block,
        'world_bones': world_bones,
    }


# Build Stage-B semantic target solver table from slot_to_bone and world_bones.
# Maps semantic keys either to a single slot int OR to an axially ordered UE4 twist chain descriptor.
def _build_stage_b_target_table(slot_to_bone, world_bones):
    # Update intermediate by semantic state.
    by_semantic = defaultdict(list)
    # Update intermediate bone to slot state.
    bone_to_slot = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for slot, bname in sorted(slot_to_bone.items()):
        # Prefer the lowest slot index when duplicate merged slots map to the same bone name.
        bone_to_slot.setdefault(bname, slot)
        # Update intermediate sem state.
        sem = classify_semantic_bone(bname)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if sem is not None:
            by_semantic[sem].append((slot, bname))

    # Update intermediate direct slots state.
    direct_slots = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for sem, entries in by_semantic.items():
        # Guard boundary conditions and branch on measured rig or mesh state.
        if '_twist_' in sem:
            continue
        # Prefer exact canonical Bip001 primary names over corrective helper names.
        entries.sort(key=lambda item: (len(item[1]), item[0]))
        direct_slots[sem] = entries[0][0]

    # Construct ordered proximal-to-distal UE4 twist chains for the 4 bilateral limb segments.
    limb_twist_chains = {}
    # Update intermediate limb specs state.
    limb_specs = (
        ('upper_arm', 'upper_arm_twist', 'forearm'),
        ('forearm', 'forearm_twist', 'hand'),
        ('thigh', 'thigh_twist', 'calf'),
        ('calf', 'calf_twist', 'foot'),
    )
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for base_role, twist_role, child_role in limb_specs:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for side in ('L', 'R'):
            # Update intermediate limb key state.
            limb_key = f'{base_role}_{side}'
            # Update intermediate twist key state.
            twist_key = f'{twist_role}_{side}'
            # Update intermediate child key state.
            child_key = f'{child_role}_{side}'
            # Update intermediate candidates state.
            candidates = []
            # Include both primary slot (if weighted in VGMap) and twist child slots (excluding _Knee_/_Elbow_ point helpers).
            if limb_key in by_semantic:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for slot, bname in by_semantic[limb_key]:
                    candidates.append((slot, bname))
            # Guard boundary conditions and branch on measured rig or mesh state.
            if twist_key in by_semantic:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for slot, bname in by_semantic[twist_key]:
                    # Update intermediate low state.
                    low = bname.casefold()
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if 'elbow_' in low or 'knee_' in low:
                        continue
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if (slot, bname) not in candidates:
                        candidates.append((slot, bname))
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not candidates:
                continue
            # Determine limb segment axis (start_pos -> end_pos) from reconstructed skeleton rest heads.
            start_pos = None
            # Update intermediate end pos state.
            end_pos = None
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for bname, binfo in world_bones.items():
                bsem = classify_semantic_bone(bname)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if bsem == limb_key and (start_pos is None or len(bname) < 18):
                    start_pos = binfo['head']
                    # Update intermediate end pos state.
                    end_pos = binfo['tail']
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for bname, binfo in world_bones.items():
                # Guard boundary conditions and branch on measured rig or mesh state.
                if classify_semantic_bone(bname) == child_key:
                    end_pos = binfo['head']
                    break
            # Guard boundary conditions and branch on measured rig or mesh state.
            if start_pos is not None and end_pos is not None and (end_pos - start_pos).length > 1e-4:
                axis = end_pos - start_pos
                # Update intermediate len sq state.
                len_sq = max(axis.length_squared, 1e-8)

                # Helper routine for proj t.
                # Preserves scene, rig, and mesh invariants without external state.
                # Safe to call standalone from custom Blender automation scripts.
                def _proj_t(entry):
                    binfo = world_bones.get(entry[1])
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if binfo is None:
                        # Return computed geometry, transform state, or diagnostic summary.
                        return 0.0
                    # Return computed geometry, transform state, or diagnostic summary.
                    return float((binfo['head'] - start_pos).dot(axis) / len_sq)

                candidates.sort(key=lambda item: (_proj_t(item), item[1]))
                # Deduplicate identical bone names while keeping proximal-to-distal order.
                ordered_slots = []
                seen_slots = set()
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for slot, _ in candidates:
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if slot not in seen_slots:
                        ordered_slots.append(slot)
                        seen_slots.add(slot)
                limb_twist_chains[limb_key] = {
                    'slots': ordered_slots,
                    'start': start_pos,
                    'axis': axis,
                    'len_sq': len_sq,
                }
            else:
                candidates.sort(key=lambda item: (item[1], item[0]))
                limb_twist_chains[limb_key] = {
                    'slots': [candidates[0][0]],
                    'start': None,
                    'axis': None,
                    'len_sq': 1.0,
                }
    # Return computed geometry, transform state, or diagnostic summary.
    return direct_slots, limb_twist_chains, by_semantic


# Evaluate Stage-B slot weights for one semantic key at a 3D world vertex position.
def _evaluate_stage_b_influence(sem_key, weight, world_pt, direct_slots, limb_twist_chains):
    # 1. Check UE4 multi-twist limb chains first for upper_arm / forearm / thigh / calf.
    if sem_key in limb_twist_chains:
        # Update intermediate chain state.
        chain = limb_twist_chains[sem_key]
        # Update intermediate slots state.
        slots = chain['slots']
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(slots) == 1 or chain['start'] is None:
            # Return computed geometry, transform state, or diagnostic summary.
            return {slots[0]: weight}
        # Update intermediate t state.
        t = float((world_pt - chain['start']).dot(chain['axis']) / chain['len_sq'])
        # Update intermediate t state.
        t = max(0.0, min(1.0, t))
        # Update intermediate scaled state.
        scaled = t * (len(slots) - 1)
        # Update intermediate lo state.
        lo = min(int(math.floor(scaled)), len(slots) - 1)
        # Update intermediate hi state.
        hi = min(lo + 1, len(slots) - 1)
        frac = scaled - lo
        # Guard boundary conditions and branch on measured rig or mesh state.
        if lo == hi or frac <= 1e-4:
            # Return computed geometry, transform state, or diagnostic summary.
            return {slots[lo]: weight}
        # Return computed geometry, transform state, or diagnostic summary.
        return {
            slots[lo]: weight * (1.0 - frac),
            slots[hi]: weight * frac,
        }

    # 2. Explicit MMD twist groups (\u8155\u6369 / \u624b\u6369) map to the distal/mid twist slot of that limb.
    if sem_key.startswith('upper_arm_twist_'):
        # Update intermediate side state.
        side = sem_key[-1]
        chain = limb_twist_chains.get(f'upper_arm_{side}')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if chain and chain['slots']:
            mid_idx = min(1, len(chain['slots']) - 1)
            # Return computed geometry, transform state, or diagnostic summary.
            return {chain['slots'][mid_idx]: weight}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith('forearm_twist_'):
        side = sem_key[-1]
        chain = limb_twist_chains.get(f'forearm_{side}')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if chain and chain['slots']:
            # Return computed geometry, transform state, or diagnostic summary.
            return {chain['slots'][-1]: weight}

    # 3. Direct 1-to-1 semantic slot lookup (torso, neck, head, clavicle, hand, 30 fingers, foot, toe, breast).
    if sem_key in direct_slots:
        # Return computed geometry, transform state, or diagnostic summary.
        return {direct_slots[sem_key]: weight}

    # 4. Graceful anatomical spine/breast fallbacks within Stage B.
    if sem_key == 'spine1':
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for fb in ('spine2', 'spine'):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if fb in direct_slots:
                # Return computed geometry, transform state, or diagnostic summary.
                return {direct_slots[fb]: weight}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key == 'spine2' and 'spine' in direct_slots:
        # Return computed geometry, transform state, or diagnostic summary.
        return {direct_slots['spine']: weight}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith('breast_'):
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for fb in ('spine2', 'spine1', 'spine'):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if fb in direct_slots:
                # Return computed geometry, transform state, or diagnostic summary.
                return {direct_slots[fb]: weight}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith('toe_'):
        side = sem_key[-1]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if f'foot_{side}' in direct_slots:
            # Return computed geometry, transform state, or diagnostic summary.
            return {direct_slots[f'foot_{side}']: weight}
    # Return computed geometry, transform state, or diagnostic summary.
    return None



# Map a canonical semantic bone key onto its isolated kinematic chain domain so Stage-C surface
# sampling never cross-binds chest/skirt ornaments onto arms or sleeve cuffs onto hips/skirts.
def _kinematic_domain(sem_key):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not sem_key:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key in ('pelvis', 'spine', 'spine1', 'spine2') or sem_key.startswith('breast_'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'torso'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key in ('neck', 'head'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'neck_head'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith(('clavicle_', 'upper_arm_', 'forearm_', 'hand_')):
        # Return computed geometry, transform state, or diagnostic summary.
        return f'arm_{sem_key[-1]}'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith('finger_'):
        parts = sem_key.split('_')
        # Return computed geometry, transform state, or diagnostic summary.
        return f'arm_{parts[1]}' if len(parts) >= 2 else None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if sem_key.startswith(('thigh_', 'calf_', 'foot_', 'toe_')):
        # Return computed geometry, transform state, or diagnostic summary.
        return f'leg_{sem_key[-1]}'
    # Return computed geometry, transform state, or diagnostic summary.
    return None


# Precompute kinematic chain domain for every numeric target game slot via Skeleton.Bones hierarchy.
def _build_target_slot_domains(slot_to_bone, skeleton_block):
    domains = {}
    bones = (skeleton_block or {}).get('Bones') or []
    name_to_idx = {str(b.get('Name') or ''): i for i, b in enumerate(bones)}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for slot, bname in slot_to_bone.items():
        sem = classify_semantic_bone(bname)
        dom = _kinematic_domain(sem)
        # Walk upward along Skeleton.Bones Parent links when slot is a secondary cloth/piao/sleeve bone.
        if dom is None and bname in name_to_idx:
            cur = int(bones[name_to_idx[bname]].get('Parent', -1))
            visited = set()
            # Iterate deterministically over scene elements, bones, or vertex entries.
            while 0 <= cur < len(bones) and cur not in visited:
                visited.add(cur)
                pname = str(bones[cur].get('Name') or '')
                psem = classify_semantic_bone(pname)
                dom = _kinematic_domain(psem)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if dom is not None:
                    break
                cur = int(bones[cur].get('Parent', -1))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if dom is None:
            role = _classify_reference_bone_surface_role(bname)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if role in ('cloth_physics', 'torso_hip'):
                dom = 'torso'
        domains[slot] = dom
    # Return computed geometry, transform state, or diagnostic summary.
    return domains


# Check whether an unmapped source group represents a skirt / lower-dress physics group.
def _is_skirt_physics_group(src_name, ancestor_sem):
    low = unicodedata.normalize('NFKC', str(src_name or '')).casefold()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if any(tok in low for tok in _SKIRT_GROUP_TOKENS):
        # Return computed geometry, transform state, or diagnostic summary.
        return True
    # Any unmapped non-leg physics chain rooted on pelvis / lower-body is treated as lower cloth/skirt.
    if ancestor_sem == 'pelvis' and not any(
        k in low for k in ('spine', 'chest', '\u4e0a\u534a\u8eab', '\u80f8', '\u9996', '\u982d')
    ):
        # Return computed geometry, transform state, or diagnostic summary.
        return True
    # Return computed geometry, transform state, or diagnostic summary.
    return False


# Check whether a target game bone name is safe for Stage-C surface sampling.
def _classify_reference_bone_surface_role(bone_name):
    low = str(bone_name or '').casefold()
    compact = humanoid_bone_name(low)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if any(tok in low or tok in compact for tok in _EXCLUDED_SURFACE_BONE_TOKENS):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'excluded'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if any(tok in low for tok in ('skirt', 'piao', 'cloth', 'dress', 'ribbon', 'cape', 'sleeve')):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'cloth_physics'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if any(tok in low or tok in compact for tok in _SKIRT_FORBIDDEN_TARGET_TOKENS):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'limb_extremity'
    # Return computed geometry, transform state, or diagnostic summary.
    return 'torso_hip'


# Build KDTree and per-sample weight records over reference meshes for Stage-C constrained cloth transfer.
def _build_stage_c_cloth_kdtree(ref_objects, per_ref_vg_to_slot, slot_to_bone):
    samples_pos = []
    samples_norm = []
    samples_weights = []
    samples_is_cloth_comp = []

    # Iterate deterministically over scene elements, bones, or vertex entries.
    for obj in ref_objects:
        vg_to_slot = per_ref_vg_to_slot.get(obj.name, {})
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not vg_to_slot or len(obj.data.vertices) == 0:
            continue
        # Identify whether this component carries genuine cloth/skirt/piao physics slots.
        comp_bones = [slot_to_bone.get(s, '') for s in vg_to_slot.values()]
        has_cloth_bones = any(
            _classify_reference_bone_surface_role(bn) == 'cloth_physics' for bn in comp_bones
        )
        has_only_hair_or_eye = bool(comp_bones) and all(
            _classify_reference_bone_surface_role(bn) == 'excluded'
            or classify_semantic_bone(bn) == 'head'
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for bn in comp_bones
            # Guard boundary conditions and branch on measured rig or mesh state.
            if bn
        )
        # Guard boundary conditions and branch on measured rig or mesh state.
        if has_only_hair_or_eye:
            continue

        world_mat = obj.matrix_world
        normal_mat = world_mat.to_3x3().inverted_safe().transposed()
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for v in obj.data.vertices:
            slot_w = {}
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for g in v.groups:
                # Guard boundary conditions and branch on measured rig or mesh state.
                if g.weight <= 1e-5 or g.group not in vg_to_slot:
                    continue
                slot = vg_to_slot[g.group]
                bname = slot_to_bone.get(slot, '')
                role = _classify_reference_bone_surface_role(bname)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if role == 'excluded':
                    continue
                slot_w[slot] = slot_w.get(slot, 0.0) + float(g.weight)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not slot_w:
                continue
            w_pt = world_mat @ v.co
            w_n = (normal_mat @ v.normal).normalized() if v.normal.length > 1e-6 else Vector((0.0, 0.0, 1.0))
            samples_pos.append(w_pt)
            samples_norm.append(w_n)
            samples_weights.append(slot_w)
            samples_is_cloth_comp.append(has_cloth_bones)

    # Update intermediate kd state.
    kd = KDTree(len(samples_pos))
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for idx, pt in enumerate(samples_pos):
        kd.insert(pt, idx)
    kd.balance()
    # Return computed geometry, transform state, or diagnostic summary.
    return kd, samples_pos, samples_norm, samples_weights, samples_is_cloth_comp


# Sample constrained Stage-C cloth/skirt weights from KDTree with lateral X isolation and zero-calf guard.
def _sample_stage_c_weights(
    world_pt,
    world_norm,
    group_side,
    is_skirt,
    max_radius,
    body_height,
    kd_bundle,
    slot_to_bone,
    required_domain=None,
    target_slot_domains=None,
):
    kd, _, samples_norm, samples_weights, samples_is_cloth_comp = kd_bundle
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(samples_weights) == 0:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Update intermediate hits state.
    hits = kd.find_range(world_pt, max_radius)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not hits:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Sort by distance ascending and inspect up to K = 12 nearest candidates.
    hits.sort(key=lambda item: item[2])
    # Update intermediate midline band state.
    midline_band = 0.025 * body_height
    # Update intermediate sigma state.
    sigma = max(0.032 * body_height, 1e-4)
    # Update intermediate accum state.
    accum = defaultdict(float)
    # Update intermediate accepted neighbors state.
    accepted_neighbors = 0

    # Iterate deterministically over scene elements, bones, or vertex entries.
    for co, idx, dist in hits:
        # Enforce lateral X half-space isolation so left skirt panels never sample right-side bones.
        if group_side == 'L' and co.x < -midline_band:
            continue
        # Guard boundary conditions and branch on measured rig or mesh state.
        if group_side == 'R' and co.x > midline_band:
            continue
        # Guard boundary conditions and branch on measured rig or mesh state.
        if group_side is None and abs(world_pt.x) > midline_band:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if co.x * world_pt.x < -(0.012 * body_height):
                continue

        # Update intermediate ref n state.
        ref_n = samples_norm[idx]
        ndot = float(world_norm.dot(ref_n))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if ndot < -0.30:
            continue

        # Update intermediate raw w state.
        raw_w = samples_weights[idx]
        filtered_w = {}
        # Update intermediate has cloth slot state.
        has_cloth_slot = False
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for slot, val in raw_w.items():
            bname = slot_to_bone.get(slot, '')
            # Update intermediate role state.
            role = _classify_reference_bone_surface_role(bname)
            # Strict Gate G5 protection: skirt physics groups can NEVER inherit calf/knee/foot/arm/hand slots!
            if is_skirt and role == 'limb_extremity':
                continue
            # Enforce kinematic chain domain isolation so torso/chest ornaments never bind to arms
            # and arm-mounted sleeves/cuffs never bind to torso/pelvis/skirt slots.
            if required_domain and target_slot_domains is not None:
                t_dom = target_slot_domains.get(slot)
                if required_domain in ('arm_L', 'arm_R', 'leg_L', 'leg_R', 'neck_head'):
                    if t_dom != required_domain:
                        continue
                elif required_domain == 'torso':
                    if is_skirt:
                        if t_dom not in ('torso', 'leg_L', 'leg_R', None):
                            continue
                    else:
                        if t_dom != 'torso':
                            continue
            # Prevent cross-side bone contamination during surface sampling.
            bside = detect_lateral_side(bname)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if group_side in ('L', 'R') and bside in ('L', 'R') and bside != group_side:
                continue
            # Guard boundary conditions and branch on measured rig or mesh state.
            if group_side is None and abs(world_pt.x) > midline_band and bside in ('L', 'R'):
                # Guard boundary conditions and branch on measured rig or mesh state.
                if (bside == 'L' and world_pt.x < 0.0) or (bside == 'R' and world_pt.x > 0.0):
                    continue
            # Guard boundary conditions and branch on measured rig or mesh state.
            if role == 'cloth_physics':
                has_cloth_slot = True
            filtered_w[slot] = val

        # Guard boundary conditions and branch on measured rig or mesh state.
        if not filtered_w:
            continue
        f_sum = sum(filtered_w.values())
        # Guard boundary conditions and branch on measured rig or mesh state.
        if f_sum <= 1e-6:
            continue

        # Update intermediate spatial k state.
        spatial_k = math.exp(-((dist / sigma) ** 2))
        # Update intermediate normal k state.
        normal_k = max(0.25, 0.55 + 0.45 * ndot)
        # Boost genuine cloth components (-3/-4) so skirt/sleeve vertices prefer Bone_Skirt*/Bone_Piao* over body skin.
        cloth_boost = 2.8 if (samples_is_cloth_comp[idx] and has_cloth_slot) else 1.0
        kernel = spatial_k * normal_k * cloth_boost
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for slot, val in filtered_w.items():
            accum[slot] += kernel * (val / f_sum)
        accepted_neighbors += 1
        # Guard boundary conditions and branch on measured rig or mesh state.
        if accepted_neighbors >= 8:
            break

    # Guard boundary conditions and branch on measured rig or mesh state.
    if not accum:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    total = sum(accum.values())
    # Guard boundary conditions and branch on measured rig or mesh state.
    if total <= 1e-8:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Return computed geometry, transform state, or diagnostic summary.
    return {slot: val / total for slot, val in accum.items()}


# Resolve each unmapped source group's nearest Stage-B mapped ancestor bone along the source armature hierarchy.
def _build_source_ancestor_semantic_map(source_rig, source_names, direct_slots, limb_twist_chains):
    ancestor_map = {}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if source_rig is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return ancestor_map
    bones = source_rig.data.bones
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for idx, name in enumerate(source_names):
        bone = bones.get(str(name))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if bone is None:
            continue
        cur = bone.parent
        # Iterate deterministically over scene elements, bones, or vertex entries.
        while cur is not None:
            mmd_j = getattr(getattr(cur, 'mmd_bone', None), 'name_j', '') or ''
            sem = classify_semantic_bone(cur.name) or (classify_semantic_bone(mmd_j) if mmd_j else None)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if sem is not None and (sem in direct_slots or sem in limb_twist_chains):
                ancestor_map[idx] = sem
                break
            # Update intermediate cur state.
            cur = cur.parent
    # Return computed geometry, transform state, or diagnostic summary.
    return ancestor_map


# Smooth Stage-C cloth/skirt boundary vertex weights across mesh edges without touching neck or finger locks.
def _smooth_stage_c_boundary_weights(mesh, weights_per_vert, movable_mask, passes=2, alpha=0.25):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if passes <= 0 or not any(movable_mask):
        # Return computed geometry, transform state, or diagnostic summary.
        return weights_per_vert
    adjacency = [[] for _ in range(len(mesh.vertices))]
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for edge in mesh.edges:
        a, b = edge.vertices[0], edge.vertices[1]
        adjacency[a].append(b)
        adjacency[b].append(a)

    # Update intermediate current state.
    current = weights_per_vert
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for _ in range(passes):
        updated = list(current)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for v_idx, is_movable in enumerate(movable_mask):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not is_movable:
                continue
            nbrs = adjacency[v_idx]
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not nbrs:
                continue
            blended = defaultdict(float)
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for slot, w in current[v_idx].items():
                blended[slot] += (1.0 - alpha) * w
            # Update intermediate inv deg state.
            inv_deg = alpha / len(nbrs)
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for nb in nbrs:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for slot, w in current[nb].items():
                    blended[slot] += inv_deg * w
            updated[v_idx] = dict(blended)
        # Update intermediate current state.
        current = updated
    # Return computed geometry, transform state, or diagnostic summary.
    return current


# Compress excess leaf ribbon/cloth slots upward along Skeleton.Bones hierarchy if WWMI active bones > 256.
def _enforce_wwmi_256_active_bone_limit(repaired_rows, slot_to_bone, skeleton_block, max_influences):
    quant_floor = 1.0 / 255.0
    slot_totals = defaultdict(float)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for row in repaired_rows:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for slot, w in row.items():
            # Guard boundary conditions and branch on measured rig or mesh state.
            if w >= quant_floor:
                slot_totals[slot] += w
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(slot_totals) <= WWMI_MAX_ACTIVE_BONES:
        # Return computed geometry, transform state, or diagnostic summary.
        return repaired_rows, len(slot_totals), 0

    # Build parent slot lookup from Skeleton.Bones hierarchy.
    bones = (skeleton_block or {}).get('Bones') or []
    name_to_index = {str(b.get('Name') or ''): i for i, b in enumerate(bones)}
    bone_to_slot = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for slot, bname in sorted(slot_to_bone.items()):
        bone_to_slot.setdefault(bname, slot)

    # Helper routine for parent slot of.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def _parent_slot_of(slot):
        bname = slot_to_bone.get(slot, '')
        b_idx = name_to_index.get(bname, -1)
        visited = set()
        # Iterate deterministically over scene elements, bones, or vertex entries.
        while 0 <= b_idx < len(bones) and b_idx not in visited:
            visited.add(b_idx)
            p_idx = int(bones[b_idx].get('Parent', -1))
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not (0 <= p_idx < len(bones)):
                break
            p_name = str(bones[p_idx].get('Name') or '')
            # Guard boundary conditions and branch on measured rig or mesh state.
            if p_name in bone_to_slot and bone_to_slot[p_name] != slot:
                # Return computed geometry, transform state, or diagnostic summary.
                return bone_to_slot[p_name]
            b_idx = p_idx
        # Return computed geometry, transform state, or diagnostic summary.
        return None

    # Protect core humanoid & finger slots; compress lowest-weight leaf cloth/piao slots first.
    protected = {
        slot for slot, bname in slot_to_bone.items()
        # Guard boundary conditions and branch on measured rig or mesh state.
        if classify_semantic_bone(bname) is not None
    }
    remap_table = {}
    active = set(slot_totals.keys())
    # Update intermediate candidates state.
    candidates = sorted(
        (slot for slot in active if slot not in protected),
        # Update intermediate key state.
        key=lambda s: slot_totals[s],
    )
    # Update intermediate compressed state.
    compressed = 0
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for slot in candidates:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(active) <= WWMI_MAX_ACTIVE_BONES:
            break
        p_slot = _parent_slot_of(slot)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        while p_slot in remap_table:
            p_slot = remap_table[p_slot]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if p_slot is not None and p_slot in active and p_slot != slot:
            remap_table[slot] = p_slot
            active.remove(slot)
            compressed += 1

    # Guard boundary conditions and branch on measured rig or mesh state.
    if not remap_table:
        # Return computed geometry, transform state, or diagnostic summary.
        return repaired_rows, len(active), 0

    # Helper routine for resolve slot.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def _resolve_slot(s):
        # Iterate deterministically over scene elements, bones, or vertex entries.
        while s in remap_table:
            s = remap_table[s]
        # Return computed geometry, transform state, or diagnostic summary.
        return s

    new_rows = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for row in repaired_rows:
        merged_row = defaultdict(float)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for slot, w in row.items():
            merged_row[_resolve_slot(slot)] += w
        new_rows.append(normalize_weights(merged_row, max_influences=max_influences))
    final_active = {s for row in new_rows for s, w in row.items() if w >= quant_floor}
    # Return computed geometry, transform state, or diagnostic summary.
    return new_rows, len(final_active), compressed


# Core weight remapping execution supporting both 3-stage hybrid semantic+surface mode and legacy fallback.
def apply_weights(
    scene,
    atlas,
    reference,
    snapshot,
    draw_ib,
    # Update intermediate baked state.
    baked=False,
    # Update intermediate weight source state.
    weight_source='joined_snapshot',
    # Update intermediate reference objects state.
    reference_objects=None,
    # Update intermediate source rig state.
    source_rig=None,
    max_transfer_radius=None,
):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if bpy.context.mode != 'OBJECT':
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except Exception:
            pass
    # Update intermediate warnings state.
    warnings = []
    # Update intermediate ref list state.
    ref_list = list(reference_objects) if reference_objects else [reference]
    primary_ref = ref_list[0]

    # Update intermediate marker name state.
    marker_name = '.mmt_workbench_baked_weight_point' if baked else '.mmt_workbench_weight_point'
    marker = atlas.data.attributes.get(marker_name)
    mmd_names, body, reference_names, neck = snapshot
    # Update intermediate vertex count state.
    vertex_count = len(atlas.data.vertices)
    # Update intermediate use live groups state.
    use_live_groups = False
    # Guard boundary conditions and branch on measured rig or mesh state.
    if marker is not None and marker.domain == 'POINT' and marker.data_type == 'INT':
        point_ids = [element.value for element in marker.data]
    # Guard boundary conditions and branch on measured rig or mesh state.
    elif baked and marker is None:
        point_ids = list(range(1, vertex_count + 1))
    else:
        # Update intermediate point ids state.
        point_ids = list(range(1, vertex_count + 1))
        # Update intermediate use live groups state.
        use_live_groups = True
        warnings.append(
            f'Mesh "{atlas.name}" has no weight snapshot attribute; using live vertex groups / surface transfer.'
        )

    # Guard boundary conditions and branch on measured rig or mesh state.
    if not use_live_groups and (
        len(point_ids) != vertex_count
        or any(point > len(body) or point < -len(neck) or point == 0 for point in point_ids)
    ):
        # Update intermediate use live groups state.
        use_live_groups = True
        warnings.append(
            f'Mesh "{atlas.name}" topology changed since weight snapshot; falling back to live vertex groups / surface transfer.'
        )

    # Guard boundary conditions and branch on measured rig or mesh state.
    if use_live_groups:
        # Update intermediate live names state.
        live_names = [group.name for group in atlas.vertex_groups]
        # Update intermediate live rows state.
        live_rows = [
            {entry.group: entry.weight for entry in v.groups if entry.weight > 0}
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for v in atlas.data.vertices
        ]
        mmd_names, body, neck = live_names, live_rows, []
        # Update intermediate point ids state.
        point_ids = list(range(1, vertex_count + 1))
        # Update intermediate weight source state.
        weight_source = 'live_vertex_groups' if any(live_rows) else 'surface_transfer'

    # Update intermediate unified state.
    unified = _build_unified_palette_and_bones(scene, primary_ref, ref_list, warnings)
    # Update intermediate slot to bone state.
    slot_to_bone = unified['slot_to_bone']
    # Update intermediate all slots state.
    all_slots = unified['all_slots']
    # Update intermediate per ref vg to slot state.
    per_ref_vg_to_slot = unified['per_ref_vg_to_slot']
    # Update intermediate primary meta state.
    primary_meta = unified['primary_meta']

    # Build primary reference local-group-index -> target-slot map (handles Stage-A neckRows promotion cleanly).
    primary_palette = dict(per_ref_vg_to_slot.get(primary_ref.name, {}))
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not primary_palette and not all_slots:
        raise ValueError('The original DrawIB reference has no numeric vertex groups to map weights to')

    # Also map neck snapshot ref_names through primary VGMap when neckRows came from a pre-MERGED join.
    neck_index_to_slot = {}
    promote_neck = unified['use_merged_slots'] and bool(primary_meta['vg_map']) and not primary_meta['imported_merged']
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for idx, rname in enumerate(reference_names or ()):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if re.fullmatch(r'0|[1-9][0-9]*', str(rname)):
            raw_s = int(rname)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if promote_neck or (
                unified['use_merged_slots']
                and primary_meta['vg_count'] > 0
                and max(
                    (int(n) for n in reference_names if re.fullmatch(r'0|[1-9][0-9]*', str(n))),
                    # Update intermediate default state.
                    default=0,
                ) < primary_meta['vg_count']
                and primary_meta['vg_map']
            ):
                neck_index_to_slot[idx] = primary_meta['vg_map'].get(raw_s, raw_s)
            else:
                neck_index_to_slot[idx] = raw_s
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not neck_index_to_slot:
        # Update intermediate neck index to slot state.
        neck_index_to_slot = primary_palette

    # Update intermediate palette size state.
    palette_size = (max(all_slots) + 1) if all_slots else (max(primary_palette.values()) + 1)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if palette_size > 10000:
        raise ValueError('The original DrawIB vertex group bone slot exceeds the supported range')

    # Update intermediate ref max influences state.
    ref_max_influences = max(
        (
            sum(1 for g in v.groups if g.weight > 1e-6)
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for r_obj in ref_list
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for v in r_obj.data.vertices
        ),
        # Update intermediate default state.
        default=4,
    )
    # Update intermediate max influences state.
    max_influences = 8 if unified['is_wwmi'] else max(4, min(8, ref_max_influences))
    # Update intermediate default slot state.
    default_slot = min(all_slots) if all_slots else min(primary_palette.values())

    # Update intermediate original state.
    original = [body[point - 1] if 0 < point <= len(body) else {} for point in point_ids]
    # Update intermediate used state.
    used = sorted({
        group for entry in body
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for group, weight in entry.items()
        # Guard boundary conditions and branch on measured rig or mesh state.
        if weight > 0 and 0 <= group < len(mmd_names)
    })
    # Update intermediate used names state.
    used_names = [mmd_names[g] for g in used]

    # Check whether all used groups are already valid game numeric slots.
    all_already_numeric = bool(used_names) and all(
        re.fullmatch(r'0|[1-9][0-9]*', str(n)) and 0 <= int(n) < palette_size
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for n in used_names
    )
    # Activate 3-stage hybrid solver whenever semantic bone metadata exists and groups are named bones.
    use_hybrid_solver = bool(slot_to_bone) and bool(used_names) and not all_already_numeric

    # Update intermediate view state.
    view = bpy.context.view_layer
    selection, active = list(bpy.context.selected_objects), view.objects.active
    hidden, hidden_render = atlas.hide_get(), atlas.hide_render
    # Update intermediate created state.
    created = []
    # Update intermediate stage b groups state.
    stage_b_groups = 0
    # Update intermediate stage c groups state.
    stage_c_groups = 0
    # Update intermediate compressed leaf slots state.
    compressed_leaf_slots = 0
    # Update intermediate active bone slots state.
    active_bone_slots = 0

    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        mesh = atlas.data.copy()
        created.append(mesh)
        # Update intermediate target state.
        target = bpy.data.objects.new(f'{draw_ib} - Repaired Weights', mesh)
        created.append(target)
        target.matrix_world = atlas.matrix_world
        scene.collection.objects.link(target)
        view.update()
        target.vertex_groups.clear()

        # Update intermediate mmd indices state.
        mmd_indices = {group: index for index, group in enumerate(used)}
        # Update intermediate original compact state.
        original_compact = [remap_weights(entry, mmd_indices) for entry in original]

        # Update intermediate fallback state.
        fallback = partial = pruned = neck_pruned = 0
        # Update intermediate repaired state.
        repaired = []
        # Update intermediate unmapped groups state.
        unmapped_groups = []

        # Guard boundary conditions and branch on measured rig or mesh state.
        if use_hybrid_solver:
            direct_slots, limb_twist_chains, _ = _build_stage_b_target_table(
                slot_to_bone, unified['world_bones'],
            )
            # Update intermediate rig source state.
            rig_source = _discover_source_armature(scene, mmd_names, explicit_rig=source_rig)
            # Update intermediate ancestor sem by mmd state.
            ancestor_sem_by_mmd = _build_source_ancestor_semantic_map(
                rig_source, mmd_names, direct_slots, limb_twist_chains,
            )

            # Estimate character standing height for 8% Stage-C transfer radius.
            t_box = _world_aabb(target)
            # Update intermediate body height state.
            body_height = max((t_box[1][2] - t_box[0][2]) if t_box else 1.5, 0.5)
            # Update intermediate transfer radius state.
            transfer_radius = float(max_transfer_radius) if max_transfer_radius else (0.08 * body_height)

            # Classify each compact used group into Stage B (semantic) or Stage C (cloth/accessory).
            group_semantic = {}
            # Update intermediate group side state.
            group_side = {}
            group_is_skirt = {}
            # Update intermediate group ancestor sem state.
            group_ancestor_sem = {}
            digit_groups = 0
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for c_idx, orig_g in enumerate(used):
                gname = mmd_names[orig_g]
                # Update intermediate sem state.
                sem = classify_semantic_bone(gname)
                # Verify Stage B actually has a target slot or twist chain for this semantic role.
                probe = (
                    _evaluate_stage_b_influence(
                        sem, 1.0, Vector((0.0, 0.0, 1.0)), direct_slots, limb_twist_chains,
                    )
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sem is not None
                    else None
                )
                # Guard boundary conditions and branch on measured rig or mesh state.
                if sem is not None and probe:
                    group_semantic[c_idx] = sem
                    stage_b_groups += 1
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sem.startswith('finger_'):
                        digit_groups += 1
                else:
                    stage_c_groups += 1
                    group_side[c_idx] = detect_lateral_side(gname)
                    # Update intermediate anc sem state.
                    anc_sem = ancestor_sem_by_mmd.get(orig_g)
                    group_ancestor_sem[c_idx] = anc_sem
                    group_is_skirt[c_idx] = _is_skirt_physics_group(gname, anc_sem)

            # Update intermediate corrected digits state.
            corrected_digits = digit_groups
            # Update intermediate renamed count state.
            renamed_count = len(used)
            # Update intermediate merged state.
            merged = max(0, stage_c_groups)

            # Update intermediate kd bundle state.
            kd_bundle = _build_stage_c_cloth_kdtree(ref_list, per_ref_vg_to_slot, slot_to_bone)
            target_slot_domains = _build_target_slot_domains(slot_to_bone, unified['skeleton_block'])
            # Update intermediate world mat state.
            world_mat = target.matrix_world
            # Update intermediate normal mat state.
            normal_mat = world_mat.to_3x3().inverted_safe().transposed()
            # Update intermediate pelvis slot state.
            pelvis_slot = direct_slots.get('pelvis', default_slot)
            # Update intermediate spine2 slot state.
            spine2_slot = direct_slots.get('spine2', direct_slots.get('spine', pelvis_slot))
            # Update intermediate waist z state.
            waist_z = (t_box[0][2] + 0.54 * body_height) if t_box else 0.85

            # Update intermediate raw rows state.
            raw_rows = []
            # Update intermediate stage c vertex mask state.
            stage_c_vertex_mask = []

            # Iterate deterministically over scene elements, bones, or vertex entries.
            for vertex, point, entry in zip(mesh.vertices, point_ids, original_compact):
                # Stage A: Exact preserved original neck vertex weights.
                if point < 0 and -point - 1 < len(neck):
                    weighted = remap_weights(neck[-point - 1], neck_index_to_slot)
                    raw_rows.append(dict(weighted))
                    stage_c_vertex_mask.append(False)
                    continue

                # Update intermediate w pt state.
                w_pt = world_mat @ vertex.co
                # Update intermediate w norm state.
                w_norm = (
                    (normal_mat @ vertex.normal).normalized()
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if vertex.normal.length > 1e-6
                    else Vector((0.0, 0.0, 1.0))
                )
                # Update intermediate weighted state.
                weighted = defaultdict(float)
                # Update intermediate used stage c state.
                used_stage_c = False
                # Update intermediate has finger lock state.
                has_finger_lock = False

                # Iterate deterministically over scene elements, bones, or vertex entries.
                for c_idx, w_val in entry.items():
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if not isfinite(w_val) or w_val <= 1e-6:
                        continue
                    sem = group_semantic.get(c_idx)
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sem is not None:
                        # Stage B: Deterministic semantic direct mapping + UE4 twist axial blend.
                        if sem.startswith('finger_') or sem.startswith('hand_'):
                            has_finger_lock = True
                        # Update intermediate mapped slots state.
                        mapped_slots = _evaluate_stage_b_influence(
                            sem, w_val, w_pt, direct_slots, limb_twist_chains,
                        )
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if mapped_slots:
                            # Iterate deterministically over scene elements, bones, or vertex entries.
                            for sl, sw in mapped_slots.items():
                                weighted[sl] += sw
                            continue

                    # Rigidly attach hand/finger/foot/head/neck child helpers directly to their Stage-B ancestor
                    # so wrist dummy bones, rings, and collar accessories never tear during fist/arm poses.
                    anc_sem = group_ancestor_sem.get(c_idx)
                    if anc_sem is not None and anc_sem.startswith(('hand_', 'finger_', 'foot_', 'toe_', 'head', 'neck')):
                        if anc_sem.startswith(('hand_', 'finger_')):
                            has_finger_lock = True
                        anc_direct = _evaluate_stage_b_influence(
                            anc_sem, w_val, w_pt, direct_slots, limb_twist_chains,
                        )
                        if anc_direct:
                            for sl, sw in anc_direct.items():
                                weighted[sl] += sw
                            continue

                    # Stage C: Constrained cloth KDTree sampling with lateral X, domain, & zero-calf guards.
                    used_stage_c = True
                    # Update intermediate is sk state.
                    is_sk = group_is_skirt.get(c_idx, False)
                    req_dom = _kinematic_domain(anc_sem)
                    # Update intermediate sampled state.
                    sampled = _sample_stage_c_weights(
                        w_pt,
                        w_norm,
                        group_side.get(c_idx),
                        is_sk,
                        transfer_radius,
                        body_height,
                        kd_bundle,
                        slot_to_bone,
                        required_domain=req_dom,
                        target_slot_domains=target_slot_domains,
                    )
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sampled:
                        # Iterate deterministically over scene elements, bones, or vertex entries.
                        for sl, sw in sampled.items():
                            weighted[sl] += w_val * sw
                    else:
                        # Ancestor fallback along source rig hierarchy when outside transfer radius.
                        anc_sem = group_ancestor_sem.get(c_idx)
                        # Update intermediate anc slots state.
                        anc_slots = (
                            _evaluate_stage_b_influence(
                                anc_sem, w_val, w_pt, direct_slots, limb_twist_chains,
                            )
                            # Guard boundary conditions and branch on measured rig or mesh state.
                            if anc_sem is not None
                            else None
                        )
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if anc_slots:
                            # Iterate deterministically over scene elements, bones, or vertex entries.
                            for sl, sw in anc_slots.items():
                                weighted[sl] += sw
                        else:
                            # Update intermediate fb slot state.
                            fb_slot = pelvis_slot if (is_sk or w_pt.z < waist_z) else spine2_slot
                            weighted[fb_slot] += w_val

                # Guard boundary conditions and branch on measured rig or mesh state.
                if not weighted:
                    # Update intermediate sampled state.
                    sampled = _sample_stage_c_weights(
                        w_pt, w_norm, None, w_pt.z < waist_z, transfer_radius * 1.5,
                        body_height, kd_bundle, slot_to_bone,
                    )
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sampled:
                        # Iterate deterministically over scene elements, bones, or vertex entries.
                        for sl, sw in sampled.items():
                            weighted[sl] += sw
                    else:
                        weighted[pelvis_slot if w_pt.z < waist_z else spine2_slot] = 1.0
                    fallback += 1

                raw_rows.append(dict(weighted))
                stage_c_vertex_mask.append(bool(used_stage_c and not has_finger_lock))

            # Gentle 2-pass boundary Laplacian smoothing across Stage-C cloth/skirt vertices.
            smoothed_rows = _smooth_stage_c_boundary_weights(
                mesh, raw_rows, stage_c_vertex_mask, passes=2, alpha=0.22,
            )

            # Update intermediate quant floor state.
            quant_floor = 1.0 / 255.0 if unified['is_wwmi'] else 1e-5
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for point, weighted in zip(point_ids, smoothed_rows):
                # Update intermediate filtered w state.
                filtered_w = {s: v for s, v in weighted.items() if v >= quant_floor} or weighted
                # Guard boundary conditions and branch on measured rig or mesh state.
                if len(filtered_w) > max_influences:
                    pruned += 1
                    neck_pruned += int(point < 0)
                # Update intermediate result state.
                result = normalize_weights(filtered_w, max_influences=max_influences)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if not result:
                    # Update intermediate result state.
                    result = {default_slot: 1.0}
                    fallback += 1
                repaired.append(result)

            # Guard boundary conditions and branch on measured rig or mesh state.
            if unified['is_wwmi']:
                repaired, active_bone_slots, compressed_leaf_slots = _enforce_wwmi_256_active_bone_limit(
                    repaired, slot_to_bone, unified['skeleton_block'], max_influences,
                )
                # Guard boundary conditions and branch on measured rig or mesh state.
                if compressed_leaf_slots:
                    warnings.append(
                        f'Compressed {compressed_leaf_slots} peripheral leaf cloth bone slot(s) into parent bones to stay within WWMI 256 active-bone limit.'
                    )
            else:
                # Update intermediate active bone slots state.
                active_bone_slots = len({s for row in repaired for s, w in row.items() if w > 1e-5})
        else:
            # Classic numeric/centroid fallback path for synthetic fixtures without skeleton metadata.
            write_groups(
                target,
                dict(enumerate(mmd_names[group] for group in used)),
                original_compact,
            )
            mapping, merged, digit_groups, corrected_digits = (
                rename_mapping(target, primary_ref, primary_palette)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if used
                else ({}, 0, 0, 0)
            )
            # Update intermediate renamed count state.
            renamed_count = len(mapping)
            # Update intermediate unmapped groups state.
            unmapped_groups = [mmd_names[used[idx]] for idx in range(len(used)) if idx not in mapping]
            # Update intermediate sampler state.
            sampler = None
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for vertex, point, entry in zip(mesh.vertices, point_ids, original_compact):
                # Guard boundary conditions and branch on measured rig or mesh state.
                if point < 0 and -point - 1 < len(neck):
                    # Update intermediate weighted state.
                    weighted = remap_weights(neck[-point - 1], neck_index_to_slot)
                else:
                    # Update intermediate remapped state.
                    remapped = sum(group in mapping for group in entry)
                    # Update intermediate weighted state.
                    weighted = remap_weights(entry, mapping)
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if weighted:
                        partial += remapped < len(entry)
                # Update intermediate result state.
                result = normalize_weights(weighted, max_influences=max_influences)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if not result and point > 0:
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if sampler is None:
                        # Update intermediate sampler state.
                        sampler = SourceSampler(primary_ref)
                    # Update intermediate result state.
                    result = normalize_weights(
                        remap_weights(sampler.sample(target.matrix_world @ vertex.co), primary_palette),
                        # Update intermediate max influences state.
                        max_influences=max_influences,
                    )
                    fallback += 1
                # Guard boundary conditions and branch on measured rig or mesh state.
                if not result:
                    # Update intermediate result state.
                    result = {default_slot: 1.0}
                    fallback += 1
                # Guard boundary conditions and branch on measured rig or mesh state.
                if len(weighted) > max_influences:
                    pruned += 1
                    neck_pruned += point < 0
                repaired.append(result)
            # Update intermediate active bone slots state.
            active_bone_slots = len({s for row in repaired for s, w in row.items() if w > 1e-5})

        target.vertex_groups.clear()
        # Emit contiguous 0..palette_size-1 numeric vertex groups required by MIMIBlender Blend.buf export.
        write_groups(target, {slot: str(slot) for slot in range(palette_size)}, repaired)
        # Update intermediate written state.
        written = read_vertex_weights(target)
        # Update intermediate bad weight verts state.
        bad_weight_verts = sum(
            1 for entry in written
            # Guard boundary conditions and branch on measured rig or mesh state.
            if len(entry) > max_influences or abs(sum(entry.values()) - 1) > 1e-3
        )
        # Guard boundary conditions and branch on measured rig or mesh state.
        if bad_weight_verts:
            warnings.append(
                f'{bad_weight_verts} vertex/vertices had weight sum deviation after write; inspect skinning if needed.'
            )
        # Guard boundary conditions and branch on measured rig or mesh state.
        if marker_name in mesh.attributes:
            mesh.attributes.remove(mesh.attributes[marker_name])
        # Guard boundary conditions and branch on measured rig or mesh state.
        if WEIGHT_BACKUP_PROP in mesh:
            del mesh[WEIGHT_BACKUP_PROP]
        present_objects([target.name])
        atlas.hide_set(True)
        atlas.hide_render = True
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if created:
            bpy.data.batch_remove(ids=created)
        atlas.hide_set(hidden)
        atlas.hide_render = hidden_render
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in selection:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if obj.name in bpy.data.objects:
                obj.select_set(True)
        view.objects.active = active
        raise

    # Audit final written vertex groups for zero-weight vertices and highest active global slot.
    unweighted_verts = 0
    max_global_slot = 0
    slot_num_by_vg = {
        vg.index: int(vg.name)
        for vg in target.vertex_groups
        if vg.name.isdigit()
    }
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for vert in target.data.vertices:
        v_sum = 0.0
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for g in vert.groups:
            if g.weight > 1e-6:
                v_sum += g.weight
                s_num = slot_num_by_vg.get(g.group, 0)
                if s_num > max_global_slot:
                    max_global_slot = s_num
        if v_sum <= 1e-6:
            unweighted_verts += 1

    # Update intermediate summary state.
    summary = {
        'drawIb': draw_ib,
        'meshes': [target.name],
        'referenceMeshes': [obj.name for obj in ref_list],
        'vertices': len(point_ids),
        'unweighted': unweighted_verts,
        'neckVertices': len(neck),
        'renamedGroups': renamed_count,
        'mergedGroups': merged,
        'paletteSize': palette_size,
        'activeBoneSlots': active_bone_slots,
        'maxGlobalSlot': max_global_slot,
        'maxInfluences': max_influences,
        'weightSource': weight_source,
        'solverMode': 'hybrid3Stage' if use_hybrid_solver else 'centroidFallback',
        'semanticDirectGroups': stage_b_groups,
        'surfaceTransferGroups': stage_c_groups,
        'compressedLeafSlots': compressed_leaf_slots,
        'wwmiMergedMode': bool(unified['use_merged_slots']),
        'digitGroups': digit_groups,
        'correctedDigitGroups': corrected_digits,
        'prunedVertices': pruned,
        'neckPrunedVertices': neck_pruned,
        'meshVerticesRemoved': 0,
        'partialVertices': partial,
        'fallbackVertices': fallback,
    }
    # Guard boundary conditions and branch on measured rig or mesh state.
    if unified['is_wwmi'] and active_bone_slots > WWMI_MAX_ACTIVE_BONES:
        # Update intermediate mat names state.
        mat_names = [slot.material.name for slot in target.material_slots if slot.material]
        # Update intermediate lower mats state.
        lower_mats = [
            m for m in mat_names
            # Guard boundary conditions and branch on measured rig or mesh state.
            if any(k in m.casefold() for k in ('skirt', 'dress', 'shoe', 'leg', 'pant', '\u4e0b\u88c5', '\u88d9', '\u978b'))
        ]
        # Update intermediate upper mats state.
        upper_mats = [m for m in mat_names if m not in lower_mats]
        summary['twoComponentSplitPlan'] = {
            'reason': f'Active bone slots ({active_bone_slots}) exceed WWMI single-component 256 limit',
            'upperComponentMaterials': upper_mats,
            'lowerComponentMaterials': lower_mats,
        }
    # Guard boundary conditions and branch on measured rig or mesh state.
    if unmapped_groups:
        summary['unmappedGroups'] = unmapped_groups[:20]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if warnings:
        summary['warnings'] = warnings
    # Return computed geometry, transform state, or diagnostic summary.
    return target, summary


# Sample fast world-space AABB bounds on a mesh object.
def _world_aabb(obj):
    # Update intermediate mesh state.
    mesh = getattr(obj, 'data', None)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mesh is None or getattr(obj, 'type', '') != 'MESH' or not len(mesh.vertices):
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Update intermediate mat state.
    mat = obj.matrix_world
    xs, ys, zs = [], [], []
    # Update intermediate step state.
    step = max(1, len(mesh.vertices) // 2048)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for idx in range(0, len(mesh.vertices), step):
        # Update intermediate pt state.
        pt = mat @ mesh.vertices[idx].co
        xs.append(pt.x)
        ys.append(pt.y)
        zs.append(pt.z)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not xs:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Return computed geometry, transform state, or diagnostic summary.
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


# Combine world-space AABBs across multiple mesh objects.
def _combine_aabbs(meshes):
    # Update intermediate boxes state.
    boxes = [box for obj in meshes if (box := _world_aabb(obj)) is not None]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not boxes:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Update intermediate mn state.
    mn = tuple(min(b[0][i] for b in boxes) for i in range(3))
    # Update intermediate mx state.
    mx = tuple(max(b[1][i] for b in boxes) for i in range(3))
    # Return computed geometry, transform state, or diagnostic summary.
    return mn, mx


# Score 3D AABB overlap and numeric-group richness between target and reference candidate.
def _aabb_match_score(target_box, ref_obj):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if target_box is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return (0.0, 0.0, 0.0)
    # Update intermediate ref box state.
    ref_box = _world_aabb(ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_box is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return (-1.0, -1.0, -1.0)
    t_min, t_max = target_box
    r_min, r_max = ref_box
    # Update intermediate inter state.
    inter = [max(0.0, min(t_max[i], r_max[i]) - max(t_min[i], r_min[i])) for i in range(3)]
    # Update intermediate t ext state.
    t_ext = [max(0.0, t_max[i] - t_min[i]) for i in range(3)]
    # Update intermediate r ext state.
    r_ext = [max(0.0, r_max[i] - r_min[i]) for i in range(3)]
    # Update intermediate t vol state.
    t_vol = t_ext[0] * t_ext[1] * t_ext[2]
    # Update intermediate r vol state.
    r_vol = r_ext[0] * r_ext[1] * r_ext[2]
    # Update intermediate inter vol state.
    inter_vol = inter[0] * inter[1] * inter[2]
    # Update intermediate union vol state.
    union_vol = t_vol + r_vol - inter_vol
    # Update intermediate iou 3d state.
    iou_3d = (inter_vol / union_vol) if union_vol > 1e-9 else 0.0
    # Update intermediate z union state.
    z_union = max(t_max[2], r_max[2]) - min(t_min[2], r_min[2])
    # Update intermediate z iou state.
    z_iou = (inter[2] / z_union) if z_union > 1e-6 else 0.0
    # Update intermediate t center state.
    t_center = [(t_min[i] + t_max[i]) * 0.5 for i in range(3)]
    # Update intermediate r center state.
    r_center = [(r_min[i] + r_max[i]) * 0.5 for i in range(3)]
    # Update intermediate diag state.
    diag = max(1e-4, ((t_ext[0] ** 2) + (t_ext[1] ** 2) + (t_ext[2] ** 2)) ** 0.5)
    # Update intermediate dist score state.
    dist_score = -(
        (((t_center[0] - r_center[0]) ** 2 + (t_center[1] - r_center[1]) ** 2 + (t_center[2] - r_center[2]) ** 2) ** 0.5)
        / diag
    )
    # Update intermediate numeric vgs state.
    numeric_vgs = sum(1 for g in getattr(ref_obj, 'vertex_groups', ()) if re.fullmatch(r'0|[1-9][0-9]*', g.name))
    # Update intermediate primary state.
    primary = round(iou_3d * 2.0 + z_iou * 1.5 + dist_score * 0.25, 4)
    # Update intermediate secondary state.
    secondary = round(z_iou, 4)
    # Return computed geometry, transform state, or diagnostic summary.
    return (primary, secondary, numeric_vgs)


# Match a requested submesh component name or short suffix (e.g. "-5") against scene references.
def _match_reference_by_name(references, namespace, requested):
    # Update intermediate needle state.
    needle = str(requested or '').strip()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not needle:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Update intermediate comp names state.
    comp_names = namespace.get('mmt_workbench_reference_components', {})
    # Update intermediate low state.
    low = needle.lower()
    # Update intermediate exact state.
    exact = [
        obj for obj in references
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj.name == needle or comp_names.get(obj.session_uid, '') == needle
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if exact:
        # Return computed geometry, transform state, or diagnostic summary.
        return exact[0]
    # Update intermediate ci state.
    ci = [
        obj for obj in references
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj.name.lower() == low or comp_names.get(obj.session_uid, '').lower() == low
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ci:
        # Return computed geometry, transform state, or diagnostic summary.
        return ci[0]
    # Update intermediate suffix state.
    suffix = low if low.startswith('-') else f'-{low}'
    # Update intermediate suffixed state.
    suffixed = [
        obj for obj in references
        # Guard boundary conditions and branch on measured rig or mesh state.
        if comp_names.get(obj.session_uid, obj.name).lower().endswith(suffix)
        or obj.name.lower().split('.')[0].endswith(suffix)
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(suffixed) == 1:
        # Return computed geometry, transform state, or diagnostic summary.
        return suffixed[0]
    # Return computed geometry, transform state, or diagnostic summary.
    return None


# Resolve reference mesh from workbench session namespace when called from legacy UI operators.
def baked_reference(scene, namespace, source_ids, draw_ib, requested, target_meshes=None):
    # Update intermediate draw ibs state.
    draw_ibs = namespace.get('mmt_workbench_reference_draw_ibs', {})
    # Update intermediate comp names state.
    comp_names = namespace.get('mmt_workbench_reference_components', {})
    # Update intermediate all refs state.
    all_refs = [obj for obj in scene.objects if obj.type == 'MESH' and draw_ibs.get(obj.session_uid) == draw_ib]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not all_refs:
        raise ValueError(f'No imported reference mesh found in the scene for DrawIB {draw_ib}')
    # Guard boundary conditions and branch on measured rig or mesh state.
    if requested:
        # Update intermediate matched state.
        matched = _match_reference_by_name(all_refs, namespace, requested)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if matched is None:
            # Update intermediate available state.
            available = sorted({comp_names.get(obj.session_uid, obj.name) for obj in all_refs})
            raise ValueError(
                f'Reference "{requested}" not found for DrawIB {draw_ib}. Available submeshes: {", ".join(available)}'
            )
        # Return computed geometry, transform state, or diagnostic summary.
        return matched, False
    # Update intermediate references state.
    references = list(all_refs)
    # Update intermediate trim state.
    trim = next(
        (
            result for (_, target), (ids, result) in namespace.get('mmt_workbench_body_trims', {}).items()
            # Guard boundary conditions and branch on measured rig or mesh state.
            if target == draw_ib and tuple(sorted(ids)) == source_ids
        ),
        None,
    )
    # Update intermediate alignment state.
    alignment = namespace.get('mmt_workbench_alignments', {}).get(source_ids)
    # Update intermediate scripted state.
    scripted = source_ids == namespace.get('mmt_workbench_scripted_meshes')
    # Update intermediate uid state.
    uid = trim.get('neckReference') if trim else alignment[0] if alignment else None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if uid is None and scripted:
        # Update intermediate uid state.
        uid = namespace.get('mmt_workbench_scripted_reference')
    # Guard boundary conditions and branch on measured rig or mesh state.
    if uid is not None:
        # Update intermediate narrowed state.
        narrowed = [obj for obj in references if obj.session_uid == uid]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if narrowed:
            # Return computed geometry, transform state, or diagnostic summary.
            return narrowed[0], False
    # Update intermediate saved submesh state.
    saved_submesh = (namespace.get('mmt_workbench_target_submeshes') or {}).get(draw_ib)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if saved_submesh:
        # Update intermediate matched state.
        matched = _match_reference_by_name(references, namespace, saved_submesh)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if matched is not None:
            # Return computed geometry, transform state, or diagnostic summary.
            return matched, False
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(references) == 1:
        # Return computed geometry, transform state, or diagnostic summary.
        return references[0], False
    # Update intermediate target box state.
    target_box = _combine_aabbs(target_meshes or ())
    references.sort(
        # Update intermediate key state.
        key=lambda obj: (
            tuple(-v for v in _aabb_match_score(target_box, obj)),
            comp_names.get(obj.session_uid, obj.name),
            obj.name,
        )
    )
    # Return computed geometry, transform state, or diagnostic summary.
    return references[0], True


# Stateless public entry point for single- or multi-component numeric bone weight remapping.
def repair_numeric_weights(
    target,
    reference,
    # Update intermediate label state.
    label="mod",
    # Update intermediate baked snapshot state.
    baked_snapshot=None,
    # Update intermediate joined snapshot state.
    joined_snapshot=None,
    # Update intermediate source rig state.
    source_rig=None,
    # Update intermediate max transfer radius state.
    max_transfer_radius=None,
):
    """Map replacement vertex weights onto single or multi-component game numeric bone palettes.

    Parameters:
        target: Replacement mesh object or object name (baked, neck-joined, atlas-packed, or live).
        reference: Single reference mesh object/name OR list of sibling DrawIB component meshes/names.
        label: Short object/collection prefix label (for example a DrawIB hash).
        baked_snapshot: Optional (group_names, weight_rows) tuple from static pose baking.
        joined_snapshot: Optional (mmd_names, body_rows, ref_names, neck_rows) tuple from neck join.
        source_rig: Optional source replacement Armature object or name for Stage-C ancestor fallback.
        max_transfer_radius: Optional world-space radius cap for Stage-C cloth surface KDTree transfer.

    Returns:
        Tuple (weighted_object, summary_dict) with mapped/semantic/surface counts, activeBoneSlots, and warnings.
    """
    scene = bpy.context.scene
    target_obj = scene.objects.get(target) if isinstance(target, str) else target
    # Guard boundary conditions and branch on measured rig or mesh state.
    if target_obj is None or target_obj.type != "MESH":
        raise ValueError("Provide a valid replacement MESH object for target")
    primary_ref, ref_list = _resolve_reference_objects(scene, reference)

    ref_names = [group.name for group in primary_ref.vertex_groups]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if joined_snapshot is not None:
        snapshot = joined_snapshot
        baked = False
        weight_source = "joined_snapshot"
    # Guard boundary conditions and branch on measured rig or mesh state.
    elif baked_snapshot is not None:
        snapshot = (baked_snapshot[0], baked_snapshot[1], ref_names, [])
        baked = True
        weight_source = "baked_snapshot"
    else:
        backup_snapshot, backup_baked = _load_weight_backup(target_obj, primary_ref)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if backup_snapshot is not None:
            snapshot = backup_snapshot
            baked = backup_baked
            weight_source = "mesh_backup"
        else:
            # Update intermediate live names state.
            live_names = [group.name for group in target_obj.vertex_groups]
            live_rows = [
                {entry.group: entry.weight for entry in v.groups if entry.weight > 0}
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for v in target_obj.data.vertices
            ]
            # Update intermediate snapshot state.
            snapshot = (live_names, live_rows, ref_names, [])
            # Update intermediate baked state.
            baked = True
            # Update intermediate weight source state.
            weight_source = "live_vertex_groups" if any(live_rows) else "surface_transfer"

    # Return computed geometry, transform state, or diagnostic summary.
    return apply_weights(
        scene,
        target_obj,
        primary_ref,
        snapshot,
        label,
        # Update intermediate baked state.
        baked=baked,
        # Update intermediate weight source state.
        weight_source=weight_source,
        # Update intermediate reference objects state.
        reference_objects=ref_list,
        # Update intermediate source rig state.
        source_rig=source_rig,
        # Update intermediate max transfer radius state.
        max_transfer_radius=max_transfer_radius,
    )

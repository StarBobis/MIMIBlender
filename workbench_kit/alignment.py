"""Align a replacement rig to a game reference via 3-tier adaptive Rig-First fitting."""

# Three-tier adaptive humanoid pose alignment engine for MIMIBlender workbench_kit:
#   Tier 1 (rigToRig): Direct skeleton-to-skeleton fitting using scene armatures or embedded
#       SubMeshJson["Skeleton"]["Bones"], immune to long hair, wide sleeves, and trailing skirts.
#   Tier 2 (weightedHands): Auto-synthesizes bilateral 20-point arm/finger templates from local
#       reference skeleton data when arm_templates is omitted, fitting weighted finger chains.
#   Tier 3 (bodyContours): Symmetric clean-body shell filtering on both source and reference
#       surfaces plus mandatory crossModelJointErrors / torsoDeltaY residual auditing.
# Provides stateless align_to_reference(), capture_alignment_backup(), and revert_alignment().


import json
import math
import os
import re

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from .hands import (
    DIGITS,
    fit_arm_templates,
    hand_fingers,
    hand_side,
    palm_frame,
    pose_hands,
    reference_digit_chains,
    set_world_bone,
    weighted_mesh,
)
from .humanoid import (
    classify_semantic_bone,
    humanoid_bone_name,
    humanoid_joint,
    humanoid_limbs,
    resolve_rig_semantic_bones,
)
from .landmarks import edit_landmarks, fit_landmarks, landmark_objects
from .view_utils import present_objects


# Vertex-group / bone keywords that identify non-torso hanging shells (hair, skirt, cape, ribbon).
# Stripping vertices dominated by these groups symmetrically prevents Y-axis contour drift.
_NON_BODY_SHELL_TOKENS = (
    'hair', 'skirt', 'qun', 'piao', 'ribbon', 'cape', 'cloak', 'wing', 'tail', 'veil',
    'weapon', 'sword', 'prop', 'hulu', 'sleeve',
    '\u9aea', '\u53d1', '\u88d9', '\u30b9\u30ab\u30fc\u30c8', '\u30de\u30f3\u30c8',
    '\u30ea\u30dc\u30f3', '\u98d8', '\u8896', '\u62ab\u98ce',
)


# Check whether a bone or vertex-group name belongs to a hanging hair/skirt/cape/prop shell.
def _is_non_body_shell_group(name):
    # Update intermediate text state.
    text = str(name or '').strip()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not text:
        # Return computed geometry, transform state, or diagnostic summary.
        return False
    # Update intermediate low state.
    low = text.casefold()
    # Update intermediate compact state.
    compact = humanoid_bone_name(text)
    # Return computed geometry, transform state, or diagnostic summary.
    return any(tok in low or tok in compact for tok in _NON_BODY_SHELL_TOKENS)


# Resolve readable bone name map (numeric slot string -> readable bone name) for a reference mesh.
def _reference_slot_bone_names(obj):
    # Update intermediate slot map state.
    slot_map = {}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if obj is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return slot_map
    # Inspect bound Armature metadata first when numeric BONE_TO_GROUP naming was used.
    arms = []
    # Guard boundary conditions and branch on measured rig or mesh state.
    if obj.parent and obj.parent.type == 'ARMATURE':
        arms.append(obj.parent)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for mod in getattr(obj, 'modifiers', ()):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mod.type == 'ARMATURE' and mod.object and mod.object not in arms:
            arms.append(mod.object)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for arm in arms:
        # Update intermediate raw state.
        raw = arm.get('mmt_bone_map_json')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if isinstance(raw, str) and raw:
            # Execute mutating or fallible Blender steps inside a rollback guard.
            try:
                # Update intermediate parsed state.
                parsed = json.loads(raw)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if isinstance(parsed, dict):
                    slot_map.update({str(k): str(v) for k, v in parsed.items()})
            # Recover cleanly or propagate structured diagnostic errors to caller.
            except Exception:
                pass
    # Inspect embedded SubMeshJson Skeleton block when available on disk.
    block, vg_map, is_merged = _load_reference_skeleton_metadata(obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if isinstance(block, dict):
        merged_bm = block.get('MergedBoneMap') or {}
        local_bm = block.get('BoneMap') or {}
        # Guard boundary conditions and branch on measured rig or mesh state.
        if is_merged and isinstance(merged_bm, dict) and merged_bm:
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for k, v in merged_bm.items():
                slot_map.setdefault(str(k), str(v))
        # Guard boundary conditions and branch on measured rig or mesh state.
        elif isinstance(local_bm, dict) and local_bm:
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for k, v in local_bm.items():
                slot_map.setdefault(str(k), str(v))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if is_merged and not merged_bm and isinstance(local_bm, dict) and isinstance(vg_map, dict):
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for lk, bname in local_bm.items():
                # Guard boundary conditions and branch on measured rig or mesh state.
                if str(lk) in vg_map:
                    slot_map.setdefault(str(vg_map[str(lk)]), str(bname))
    # Return computed geometry, transform state, or diagnostic summary.
    return slot_map


# Extract a leading 8-hex DrawIB token from an object name such as "LOD0.c287ade0-5" or "c287ade0".
def _extract_draw_ib_token(name):
    match = re.search(r'([0-9a-fA-F]{8})', str(name or ''))
    # Return computed geometry, transform state, or diagnostic summary.
    return match.group(1).lower() if match else ''


# Collect sibling imported reference meshes in the active scene that share the same DrawIB hash.
def _collect_draw_ib_siblings(ref_obj):
    scene = getattr(bpy.context, 'scene', None)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if scene is None or ref_obj is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return [ref_obj] if ref_obj is not None else []
    token = _extract_draw_ib_token(ref_obj.name)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not token:
        json_path = str(ref_obj.get('mmt_submesh_json_path', '') or '')
        token = _extract_draw_ib_token(os.path.basename(json_path))
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not token:
        # Return computed geometry, transform state, or diagnostic summary.
        return [ref_obj]
    siblings = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for obj in scene.objects:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj.type != 'MESH':
            continue
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj == ref_obj:
            siblings.append(obj)
            continue
        obj_json = str(obj.get('mmt_submesh_json_path', '') or '')
        # Only collect original imported game components, never replacement/joined work meshes.
        if ' - ' in obj.name and not obj_json:
            continue
        # Guard boundary conditions and branch on measured rig or mesh state.
        if token in obj.name.lower() or token in os.path.basename(obj_json).lower():
            siblings.append(obj)
    # Return computed geometry, transform state, or diagnostic summary.
    return siblings or [ref_obj]


# Locate and parse the SubMeshJson Skeleton block, VGMap, and merged-mode flag for a reference mesh.
def _load_reference_skeleton_metadata(ref_obj):
    candidates = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for obj in _collect_draw_ib_siblings(ref_obj):
        path = str(obj.get('mmt_submesh_json_path', '') or '').strip()
        # Guard boundary conditions and branch on measured rig or mesh state.
        if path and os.path.isfile(path) and path not in candidates:
            candidates.append(path)
    # Fall back to scanning the active MMT workspace LOD directories by DrawIB hash token.
    if not candidates:
        token = _extract_draw_ib_token(getattr(ref_obj, 'name', ''))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if token:
            # Execute mutating or fallible Blender steps inside a rollback guard.
            try:
                from ..common.global_config import GlobalConfig
                ws_dir = GlobalConfig.path_workspace_folder()
            # Recover cleanly or propagate structured diagnostic errors to caller.
            except Exception:
                ws_dir = ''
            # Guard boundary conditions and branch on measured rig or mesh state.
            if ws_dir and os.path.isdir(ws_dir):
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for entry in sorted(os.listdir(ws_dir)):
                    lod_dir = os.path.join(ws_dir, entry)
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if not os.path.isdir(lod_dir) or not entry.lower().startswith('lod'):
                        continue
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for sub in sorted(os.listdir(lod_dir)):
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if not sub.lower().startswith(token):
                            continue
                        sub_dir = os.path.join(lod_dir, sub)
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if not os.path.isdir(sub_dir):
                            continue
                        # Iterate deterministically over scene elements, bones, or vertex entries.
                        for dt in sorted(os.listdir(sub_dir)):
                            dt_dir = os.path.join(sub_dir, dt)
                            # Guard boundary conditions and branch on measured rig or mesh state.
                            if not os.path.isdir(dt_dir):
                                continue
                            jp = os.path.join(dt_dir, sub + '.json')
                            # Guard boundary conditions and branch on measured rig or mesh state.
                            if os.path.isfile(jp):
                                candidates.append(jp)
    # Update intermediate scene state.
    scene = getattr(bpy.context, 'scene', None)
    props = getattr(scene, 'mimi_global_properties', None) if scene is not None else None
    # Update intermediate scene merged state.
    scene_merged = getattr(props, 'import_merged_vgmap', '') == 'MERGED'
    obj_merged = bool(ref_obj.get('mmt_import_merged_vgmap', False)) if ref_obj is not None else False
    # Update intermediate is merged state.
    is_merged = scene_merged or obj_merged
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for jp in candidates:
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            with open(jp, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
            # Update intermediate block state.
            block = data.get('Skeleton')
            # Guard boundary conditions and branch on measured rig or mesh state.
            if isinstance(block, dict) and block.get('Bones'):
                vg_map = {str(k): int(v) for k, v in (data.get('VGMap') or {}).items()}
                # Return computed geometry, transform state, or diagnostic summary.
                return block, vg_map, is_merged
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except Exception:
            continue
    # Return computed geometry, transform state, or diagnostic summary.
    return None, {}, is_merged


# Reconstruct world-space bone (head, tail, matrix_4x4) dictionary from an embedded SubMeshJson Skeleton block.
# Uses the exact same Space transform and child-distance display lengths as SkeletonHelper.build_armature.
def _reconstruct_world_bones_from_block(block, ref_obj=None):
    bones = block.get('Bones') or []
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not bones:
        # Return computed geometry, transform state, or diagnostic summary.
        return {}
    space = block.get('Space') or {}
    scale = float(space.get('Scale', 1.0) or 1.0)
    rotation_z = float(space.get('RotationZ', 0.0) or 0.0)
    alignment = space.get('Alignment') or [0.0, 0.0, 0.0]
    match_mirror_x = bool(space.get('MatchMirrorX', False))

    # Match the mirror state baked into the imported reference mesh.
    mesh_flipped = False
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_obj is not None and 'MIMI:MirrorWorkflowApplied' in ref_obj:
        mesh_flipped = bool(ref_obj.get('MIMI:MirrorWorkflowApplied', False))
    else:
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            from ..common.mimi_global_properties import MIMIGlobalProperties
            # Update intermediate mesh flipped state.
            mesh_flipped = bool(MIMIGlobalProperties.use_mirror_workflow())
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except Exception:
            mesh_flipped = False
    mirror_x = mesh_flipped != match_mirror_x

    from ..utils.skeleton_helper import SkeletonHelper
    # Update intermediate lengths state.
    lengths = SkeletonHelper._bone_lengths(bones)
    # Update intermediate space matrix state.
    space_matrix = SkeletonHelper._space_matrix(scale, rotation_z, alignment)
    # Update intermediate obj world state.
    obj_world = ref_obj.matrix_world if ref_obj is not None else Matrix.Identity(4)

    reconstructed = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for index, bone in enumerate(bones):
        name = str(bone.get('Name') or '').strip()
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not name:
            continue
        # Update intermediate rest state.
        rest = bone.get('Rest') or [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        mat = Matrix([rest[0:4], rest[4:8], rest[8:12], rest[12:16]])
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mirror_x:
            # Update intermediate mat state.
            mat = SkeletonHelper._mirrored_matrix(mat)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if space_matrix is not None:
            mat = space_matrix @ mat
        world_mat = obj_world @ mat
        # Update intermediate head state.
        head = world_mat.translation.copy()
        # EditBone orientation places bone +Y axis along the second column of the rest matrix.
        y_axis = Vector((world_mat[0][1], world_mat[1][1], world_mat[2][1]))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if y_axis.length > 1e-8:
            y_axis.normalize()
        else:
            # Update intermediate y axis state.
            y_axis = Vector((0.0, 1.0, 0.0))
        bone_len = float(lengths[index]) * scale
        # Update intermediate tail state.
        tail = head + y_axis * max(bone_len, 1e-4)
        reconstructed[name] = {
            'name': name,
            'index': index,
            'parent': int(bone.get('Parent', -1)),
            'head': head,
            'tail': tail,
            'matrix': world_mat,
        }
    # Return computed geometry, transform state, or diagnostic summary.
    return reconstructed


# Discover canonical semantic reference joints {semantic_key: {'head': Vector, 'tail': Vector, 'name': str}}.
# Combines live scene Armatures (including BONE_TO_GROUP numeric rigs) with embedded SubMeshJson Skeletons
# so deleted or unweighted UE4 parent FK bones (e.g. Bip001LUpperArm) are always available.
def discover_reference_joints(ref_obj):
    # Update intermediate semantic joints state.
    semantic_joints = {}
    # Update intermediate raw bones state.
    raw_bones = {}

    # 1. Load complete rest skeleton from SubMeshJson first when available (never missing unweighted FK bones).
    block, _, _ = _load_reference_skeleton_metadata(ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if isinstance(block, dict):
        raw_bones.update(_reconstruct_world_bones_from_block(block, ref_obj))

    # 2. Check live Armature attached to ref_obj or any sibling component of the same DrawIB.
    ref_arm = None
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for candidate_mesh in _collect_draw_ib_siblings(ref_obj):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if candidate_mesh.parent and candidate_mesh.parent.type == 'ARMATURE':
            ref_arm = candidate_mesh.parent
            break
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for mod in candidate_mesh.modifiers:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
                ref_arm = mod.object
                break
        # Guard boundary conditions and branch on measured rig or mesh state.
        if ref_arm is not None:
            break

    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_arm is not None:
        slot_names = _reference_slot_bone_names(ref_obj)
        # Update intermediate resolved pose state.
        resolved_pose = resolve_rig_semantic_bones(ref_arm, name_override_map=slot_names)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for key, pbone in resolved_pose.items():
            # Guard boundary conditions and branch on measured rig or mesh state.
            if isinstance(pbone, list):
                continue
            readable = slot_names.get(pbone.name, pbone.name)
            semantic_joints[key] = {
                'name': readable,
                'head': (ref_arm.matrix_world @ pbone.head).copy(),
                'tail': (ref_arm.matrix_world @ pbone.tail).copy(),
            }

    # 3. Fill any missing canonical keys from the complete reconstructed SubMeshJson bone table.
    if raw_bones:
        # Group raw bones by semantic role and prefer parent FK drivers over child twist helpers.
        by_key = {}
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bname, info in raw_bones.items():
            # Update intermediate key state.
            key = classify_semantic_bone(bname)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if key is None or '_twist_' in key:
                continue
            by_key.setdefault(key, []).append(info)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for key, items in by_key.items():
            # Guard boundary conditions and branch on measured rig or mesh state.
            if key in semantic_joints:
                continue
            # Update intermediate index set state.
            index_set = {item['index'] for item in items}
            # Walk ancestor indices to prefer the root-most FK limb bone (e.g. Bip001LCalf over Bip001_L_Calf).
            bones_list = block.get('Bones') or []

            # Helper routine for has ancestor in set.
            # Preserves scene, rig, and mesh invariants without external state.
            # Safe to call standalone from custom Blender automation scripts.
            def _has_ancestor_in_set(entry):
                cur = entry['parent']
                visited = set()
                # Iterate deterministically over scene elements, bones, or vertex entries.
                while 0 <= cur < len(bones_list) and cur not in visited:
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if cur in index_set:
                        # Return computed geometry, transform state, or diagnostic summary.
                        return True
                    visited.add(cur)
                    cur = int(bones_list[cur].get('Parent', -1))
                # Return computed geometry, transform state, or diagnostic summary.
                return False

            roots = [it for it in items if not _has_ancestor_in_set(it)] or items
            roots.sort(key=lambda it: it['index'])
            chosen = roots[0]
            semantic_joints[key] = {
                'name': chosen['name'],
                'head': chosen['head'].copy(),
                'tail': chosen['tail'].copy(),
            }
    # Return computed geometry, transform state, or diagnostic summary.
    return semantic_joints


# Synthesize bilateral (2, 20, 3) arm and finger templates from reference joints when arm_templates is omitted.
# Matches the exact 20-landmark layout expected by hands.fit_arm_templates:
# [upper_arm, forearm, hand, *15_finger_heads(thumb..little x 3), clavicle, neck].
def synthesize_arm_templates(ref_obj):
    joints = discover_reference_joints(ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not joints or 'neck' not in joints:
        # Return computed geometry, transform state, or diagnostic summary.
        return []
    sides_data = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in ('R', 'L'):
        required = [f'upper_arm_{side}', f'forearm_{side}', f'hand_{side}', f'clavicle_{side}']
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for digit in range(5):
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for seg in range(3):
                required.append(f'finger_{side}_{digit}_{seg}')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not all(k in joints for k in required):
            # Return computed geometry, transform state, or diagnostic summary.
            return []
        pts = [
            list(joints[f'upper_arm_{side}']['head']),
            list(joints[f'forearm_{side}']['head']),
            list(joints[f'hand_{side}']['head']),
        ]
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for digit in range(5):
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for seg in range(3):
                pts.append(list(joints[f'finger_{side}_{digit}_{seg}']['head']))
        pts.append(list(joints[f'clavicle_{side}']['head']))
        pts.append(list(joints['neck']['head']))
        sides_data.append(pts)
    # Update intermediate arr state.
    arr = np.asarray(sides_data, dtype=np.float64)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if arr.shape != (2, 20, 3) or not np.isfinite(arr).all():
        # Return computed geometry, transform state, or diagnostic summary.
        return []
    # Return computed geometry, transform state, or diagnostic summary.
    return [arr.tolist()]


# Evaluated world-space mesh surface wrapper supporting symmetric clean-body shell filtering.
class Surface:
    # Helper routine for init.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def __init__(self, objects, role='mesh', strip_non_body=False):
        # Evaluate deformed world-space vertex positions and edges across all supplied mesh objects.
        depsgraph = bpy.context.evaluated_depsgraph_get()
        self.role = role
        self.label = f"{role} ({', '.join(obj.name for obj in objects)})"
        vertices, starts, ends = [], [], []
        clean_vertices, clean_starts, clean_ends = [], [], []
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in objects:
            slot_names = _reference_slot_bone_names(obj) if strip_non_body else {}
            non_body_groups = set()
            # Guard boundary conditions and branch on measured rig or mesh state.
            if strip_non_body:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for vg in obj.vertex_groups:
                    readable = slot_names.get(vg.name, vg.name)
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if _is_non_body_shell_group(vg.name) or _is_non_body_shell_group(readable):
                        non_body_groups.add(vg.index)
            # Update intermediate evaluated state.
            evaluated = obj.evaluated_get(depsgraph)
            mesh = evaluated.to_mesh()
            # Execute mutating or fallible Blender steps inside a rollback guard.
            try:
                # Guard boundary conditions and branch on measured rig or mesh state.
                if len(mesh.vertices) == 0:
                    continue
                coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
                # Update intermediate indices state.
                indices = np.empty(len(mesh.edges) * 2, dtype=np.int32)
                mesh.vertices.foreach_get('co', coords)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if len(mesh.edges):
                    mesh.edges.foreach_get('vertices', indices)
                # Update intermediate matrix state.
                matrix = np.asarray(evaluated.matrix_world)
                # Update intermediate world state.
                world = coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
                vertices.append(world)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if len(mesh.edges):
                    starts.append(world[indices[::2]])
                    ends.append(world[indices[1::2]])
                # Build symmetric clean-body mask excluding vertices dominated (>= 0.52) by hair/skirt/cape groups.
                if strip_non_body and non_body_groups and len(mesh.vertices) == len(obj.data.vertices):
                    # Update intermediate keep state.
                    keep = np.ones(len(mesh.vertices), dtype=bool)
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for v_idx, src_v in enumerate(obj.data.vertices):
                        total_w = 0.0
                        # Update intermediate shell w state.
                        shell_w = 0.0
                        # Iterate deterministically over scene elements, bones, or vertex entries.
                        for g in src_v.groups:
                            # Guard boundary conditions and branch on measured rig or mesh state.
                            if g.weight > 1e-5:
                                total_w += g.weight
                                # Guard boundary conditions and branch on measured rig or mesh state.
                                if g.group in non_body_groups:
                                    shell_w += g.weight
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if total_w > 1e-4 and (shell_w / total_w) >= 0.52:
                            keep[v_idx] = False
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if int(keep.sum()) >= 40:
                        clean_vertices.append(world[keep])
                        # Guard boundary conditions and branch on measured rig or mesh state.
                        if len(mesh.edges):
                            e0 = indices[::2]
                            e1 = indices[1::2]
                            # Update intermediate ek state.
                            ek = keep[e0] & keep[e1]
                            # Guard boundary conditions and branch on measured rig or mesh state.
                            if np.any(ek):
                                clean_starts.append(world[e0[ek]])
                                clean_ends.append(world[e1[ek]])
                # Guard boundary conditions and branch on measured rig or mesh state.
                elif strip_non_body:
                    clean_vertices.append(world)
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if len(mesh.edges):
                        clean_starts.append(world[indices[::2]])
                        clean_ends.append(world[indices[1::2]])
            finally:
                evaluated.to_mesh_clear()

        # Guard boundary conditions and branch on measured rig or mesh state.
        if not vertices:
            raise ValueError(f'{self.label} needs finite body geometry')
        # Update intermediate full verts state.
        full_verts = np.concatenate(vertices)
        # Update intermediate full starts state.
        full_starts = np.concatenate(starts) if starts else np.zeros((0, 3), dtype=np.float32)
        # Update intermediate full ends state.
        full_ends = np.concatenate(ends) if ends else np.zeros((0, 3), dtype=np.float32)
        # Activate clean-body geometry when enough body vertices and edges survive symmetric shell stripping.
        if strip_non_body and clean_vertices and clean_starts:
            # Update intermediate cand verts state.
            cand_verts = np.concatenate(clean_vertices)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if len(cand_verts) >= 240:
                self.vertices = cand_verts
                self.starts = np.concatenate(clean_starts)
                self.ends = np.concatenate(clean_ends)
            else:
                self.vertices, self.starts, self.ends = full_verts, full_starts, full_ends
        else:
            self.vertices, self.starts, self.ends = full_verts, full_starts, full_ends
        self.full_vertices = full_verts
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(self.vertices) < 40 or not np.isfinite(self.vertices).all():
            raise ValueError(f'{self.label} needs finite body geometry')

    # Helper routine for section.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def section(self, axis, coordinate):
        """Intersect mesh edges with a coordinate plane so sparse vertex bands remain measurable."""
        a, b = self.starts[:, axis], self.ends[:, axis]
        # Update intermediate crossed state.
        crossed = ((a <= coordinate) & (b > coordinate)) | ((b <= coordinate) & (a > coordinate))
        # Update intermediate t state.
        t = (coordinate - a[crossed]) / (b[crossed] - a[crossed])
        # Update intermediate start state.
        start = self.starts[crossed]
        # Return computed geometry, transform state, or diagnostic summary.
        return np.unique(np.round(start + t[:, None] * (self.ends[crossed] - start), 6), axis=0)

    # Helper routine for band points.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def band_points(self, axis, coordinate, half_width):
        mask = np.abs(self.vertices[:, axis] - coordinate) <= half_width
        # Return computed geometry, transform state, or diagnostic summary.
        return self.vertices[mask]

    # Helper routine for floor.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def floor(self):
        # Return computed geometry, transform state, or diagnostic summary.
        return float(np.quantile(self.vertices[:, 2], 0.002))


# Measure accurate shoe/foot sole floor Z near the ankle/toe joints so trailing ribbons below floor cannot bias Z.
def _measure_foot_sole_floor(objects, foot_points):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    all_pts = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for obj in objects:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj is None or obj.type != 'MESH':
            continue
        ev = obj.evaluated_get(depsgraph)
        me = ev.to_mesh()
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if len(me.vertices) == 0:
                continue
            coords = np.empty(len(me.vertices) * 3, dtype=np.float32)
            me.vertices.foreach_get('co', coords)
            mat = np.asarray(ev.matrix_world)
            world = coords.reshape(-1, 3) @ mat[:3, :3].T + mat[:3, 3]
            all_pts.append(world)
        finally:
            ev.to_mesh_clear()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not all_pts:
        # Return computed geometry, transform state, or diagnostic summary.
        return min(pt.z for pt in foot_points) if foot_points else 0.0
    pts = np.concatenate(all_pts)
    z_span = max(float(np.ptp(pts[:, 2])), 0.2)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if foot_points:
        min_foot_z = min(float(pt.z) for pt in foot_points)
        # Only accept sole vertices at or below the lowest foot/toe bone so mid-calf skirt hems never masquerade as soles.
        sole_ceiling_z = min_foot_z + 0.006 * z_span
        radius_sq = (0.20 * z_span) ** 2
        # Update intermediate near mask state.
        near_mask = np.zeros(len(pts), dtype=bool)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for fp in foot_points:
            dx = pts[:, 0] - float(fp.x)
            dy = pts[:, 1] - float(fp.y)
            near_mask |= ((dx * dx + dy * dy) <= radius_sq) & (pts[:, 2] <= sole_ceiling_z)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if int(near_mask.sum()) >= 8:
            # Return computed geometry, transform state, or diagnostic summary.
            return float(np.quantile(pts[near_mask, 2], 0.005))
        # Derive ground floor from toe/foot bone height when shoe meshes are absent from partial component imports.
        if 0.0 <= min_foot_z <= 0.06 * z_span:
            # Return computed geometry, transform state, or diagnostic summary.
            return 0.0
        # Return computed geometry, transform state, or diagnostic summary.
        return float(min_foot_z - 0.012 * z_span)
    # Return computed geometry, transform state, or diagnostic summary.
    return float(np.quantile(pts[:, 2], 0.002))


# Capture a complete, restorable pose and display snapshot for align_to_reference / revert_alignment.
# Fixes the signature mismatch with alignment_pose_state(rig, chains, joints) without monkeypatches.
def capture_alignment_backup(rig_obj, ref_obj=None):
    # Return computed geometry, transform state, or diagnostic summary.
    return {
        'rig': rig_obj.name,
        'matrixWorld': [list(row) for row in rig_obj.matrix_world],
        'bases': {
            bone.name: [list(row) for row in bone.matrix_basis]
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for bone in rig_obj.pose.bones
        },
        'constraints': [
            [bone.name, constraint.name, bool(constraint.mute)]
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for bone in rig_obj.pose.bones
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for constraint in bone.constraints
        ],
        'reference': ref_obj.name if ref_obj is not None else '',
        'displayType': getattr(ref_obj, 'display_type', 'TEXTURED') if ref_obj is not None else 'TEXTURED',
    }


# Compute independent cross-model world-space joint errors (12 primary limb joints + torsoDeltaY + fingertips).
# Appends explicit qualityIssues whenever any core limb joint exceeds 2.5% height or |torsoDeltaY| exceeds 1.5% height.
def audit_cross_model_joint_errors(rig_obj, ref_obj, body_height=None, existing_issues=None):
    # Update intermediate issues state.
    issues = list(existing_issues or [])
    # Update intermediate src map state.
    src_map = resolve_rig_semantic_bones(rig_obj)
    # Update intermediate ref map state.
    ref_map = discover_reference_joints(ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not src_map or not ref_map:
        # Return computed geometry, transform state, or diagnostic summary.
        return {}, 0.0, 0.0, 0.0, issues

    # Estimate reference character standing height for normalized gate thresholds.
    if body_height is None or body_height <= 1e-4:
        z_vals = [info['head'].z for info in ref_map.values()]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if 'head' in ref_map:
            z_vals.append(ref_map['head']['tail'].z)
        body_height = max(max(z_vals) - min(0.0, min(z_vals)), 1.0) if z_vals else 1.5

    core_keys = (
        'upper_arm_L', 'forearm_L', 'hand_L',
        'upper_arm_R', 'forearm_R', 'hand_R',
        'thigh_L', 'calf_L', 'foot_L',
        'thigh_R', 'calf_R', 'foot_R',
    )
    # Update intermediate joint errors state.
    joint_errors = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for key in core_keys:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if key in src_map and key in ref_map:
            # Update intermediate s pos state.
            s_pos = rig_obj.matrix_world @ src_map[key].head
            # Update intermediate r pos state.
            r_pos = ref_map[key]['head']
            joint_errors[key] = float((s_pos - r_pos).length)

    # Compute signed torso front-back Y offset across bilateral shoulders and hips.
    y_deltas = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for pair in (('upper_arm_L', 'upper_arm_R'), ('thigh_L', 'thigh_R'), ('pelvis',)):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if all(k in src_map and k in ref_map for k in pair):
            s_y = sum((rig_obj.matrix_world @ src_map[k].head).y for k in pair) / len(pair)
            # Update intermediate r y state.
            r_y = sum(ref_map[k]['head'].y for k in pair) / len(pair)
            y_deltas.append(float(s_y - r_y))
    # Update intermediate torso delta y state.
    torso_delta_y = float(sum(y_deltas) / len(y_deltas)) if y_deltas else 0.0

    # Measure 10-finger distal joint / tip alignment error when both rigs expose 30 finger bones.
    tip_errors = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in ('L', 'R'):
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for digit in range(5):
            fkey = f'finger_{side}_{digit}_2'
            # Guard boundary conditions and branch on measured rig or mesh state.
            if fkey in src_map and fkey in ref_map:
                s_head = rig_obj.matrix_world @ src_map[fkey].head
                r_head = ref_map[fkey]['head']
                tip_errors.append(float((s_head - r_head).length))
    # Update intermediate fingertip max err state.
    fingertip_max_err = max(tip_errors) if tip_errors else 0.0

    max_joint_err = max(joint_errors.values()) if joint_errors else 0.0
    # Update intermediate joint limit state.
    joint_limit = 0.025 * body_height
    torso_y_limit = 0.015 * body_height

    # Guard boundary conditions and branch on measured rig or mesh state.
    if abs(torso_delta_y) > torso_y_limit:
        issues.append({
            'part': 'torsoCenterlineY',
            'message': (
                f'Torso front-back Y offset ({torso_delta_y * 1000.0:+.1f} mm) exceeds '
                f'1.5% height limit ({torso_y_limit * 1000.0:.1f} mm)'
            ),
            'torsoDeltaY': torso_delta_y,
            'torsoLimit': torso_y_limit,
        })
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for key, err in joint_errors.items():
        # Guard boundary conditions and branch on measured rig or mesh state.
        if err > joint_limit:
            issues.append({
                'part': key,
                'message': (
                    f'Cross-model joint error at {key} ({err * 1000.0:.1f} mm) exceeds '
                    f'2.5% height limit ({joint_limit * 1000.0:.1f} mm)'
                ),
                'jointError': err,
                'jointLimit': joint_limit,
            })
    # Return computed geometry, transform state, or diagnostic summary.
    return joint_errors, max_joint_err, torso_delta_y, fingertip_max_err, issues


# Mute IK, Copy Rotation/Transforms, Track, and MMD additional transform constraints on driven pose bones.
# Snapshots current evaluated pose matrices first so muting constraints does not snap limbs unpredictably.
def _mute_interfering_constraints(rig_obj, driven_bones):
    # Update intermediate view state.
    view = bpy.context.view_layer
    # Update intermediate affected state.
    affected = set()
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for pbone in driven_bones:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if pbone is None:
            continue
        affected.add(pbone)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for child in pbone.children_recursive:
            affected.add(child)
    # Update intermediate ordered state.
    ordered = sorted(affected, key=lambda b: len(b.parent_recursive))
    # Update intermediate snap state.
    snap = {b: b.matrix.copy() for b in ordered}
    # Update intermediate muted state.
    muted = []
    # Update intermediate interfering types state.
    interfering_types = {
        'IK', 'SPLINE_IK', 'COPY_ROTATION', 'COPY_TRANSFORMS',
        'TRANSFORM', 'DAMPED_TRACK', 'TRACK_TO', 'LOCKED_TRACK',
    }
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for pbone in rig_obj.pose.bones:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for con in pbone.constraints:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if con.mute:
                continue
            # Update intermediate should mute state.
            should_mute = (
                con.name.startswith('mmd_additional_')
                or con.type in ('IK', 'SPLINE_IK')
                or (pbone in affected and con.type in interfering_types)
            )
            # Guard boundary conditions and branch on measured rig or mesh state.
            if should_mute:
                con.mute = True
                muted.append(con)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if muted:
        view.update()
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for b in ordered:
            b.matrix = snap[b]
        view.update()
    # Return computed geometry, transform state, or diagnostic summary.
    return muted


# Rotate a PoseBone around its current head so (end_world - start_world) aligns with desired_world_dir.
def _rotate_bone_direction(rig_obj, pbone, start_world, end_world, desired_world_dir, max_degrees=85.0):
    # Update intermediate cur vec state.
    cur_vec = end_world - start_world
    # Guard boundary conditions and branch on measured rig or mesh state.
    if cur_vec.length < 1e-6 or desired_world_dir.length < 1e-6:
        # Return computed geometry, transform state, or diagnostic summary.
        return 0.0
    # Update intermediate cur dir state.
    cur_dir = cur_vec.normalized()
    # Update intermediate des dir state.
    des_dir = desired_world_dir.normalized()
    # Update intermediate rot world state.
    rot_world = cur_dir.rotation_difference(des_dir)
    # Update intermediate deg state.
    deg = math.degrees(rot_world.angle)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if deg > max_degrees and deg > 1e-6:
        # Update intermediate rot world state.
        rot_world = Quaternion(rot_world.axis, math.radians(max_degrees))
        # Update intermediate deg state.
        deg = max_degrees
    # Update intermediate rig rot inv state.
    rig_rot_inv = rig_obj.matrix_world.to_3x3().normalized().inverted()
    # Update intermediate rig rot state.
    rig_rot = rig_obj.matrix_world.to_3x3().normalized()
    # Update intermediate local delta state.
    local_delta = (rig_rot_inv @ rot_world.to_matrix() @ rig_rot).to_4x4()
    # Update intermediate head local state.
    head_local = pbone.matrix.translation.copy()
    # Update intermediate new mat state.
    new_mat = local_delta @ pbone.matrix
    new_mat.translation = head_local
    pbone.matrix = new_mat
    bpy.context.view_layer.update()
    # Return computed geometry, transform state, or diagnostic summary.
    return deg


# Fit one limb segment in world space with optional gentle axial length matching and bounded start translation.
def _fit_world_segment(
    rig_obj,
    pbone,
    orig_world_mat,
    orig_start,
    orig_end,
    target_start,
    target_end,
    *,
    # Update intermediate allow translate state.
    allow_translate=True,
    # Update intermediate min ratio state.
    min_ratio=0.55,
    # Update intermediate max ratio state.
    max_ratio=1.65,
):
    # Update intermediate before state.
    before = orig_end - orig_start
    # Update intermediate after state.
    after = target_end - target_start
    # Guard boundary conditions and branch on measured rig or mesh state.
    if before.length < 1e-6 or after.length < 1e-6:
        # Return computed geometry, transform state, or diagnostic summary.
        return 0.0
    # Update intermediate ratio state.
    ratio = max(min_ratio, min(max_ratio, after.length / before.length))
    # Update intermediate axis state.
    axis = before.normalized()
    # Update intermediate stretch state.
    stretch = (
        Matrix.Identity(3)
        + Matrix([tuple(axis[i] * axis[j] for j in range(3)) for i in range(3)]) * (ratio - 1.0)
    )
    # Update intermediate rot diff state.
    rot_diff = before.rotation_difference(after)
    # Update intermediate delta 3x3 state.
    delta_3x3 = rot_diff.to_matrix() @ stretch
    # Update intermediate world 3x3 state.
    world_3x3 = delta_3x3 @ orig_world_mat.to_3x3()
    # Update intermediate world mat state.
    world_mat = world_3x3.to_4x4()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if allow_translate:
        world_mat.translation = target_start
    else:
        world_mat.translation = (rig_obj.matrix_world @ pbone.matrix).translation.copy()
    pbone.matrix = rig_obj.matrix_world.inverted() @ world_mat
    bpy.context.view_layer.update()
    # Return computed geometry, transform state, or diagnostic summary.
    return math.degrees(rot_diff.angle)


# Tier 1: Direct Rig-to-Rig full-body, palm-plane, and 30-finger alignment engine.
# Completely immune to long hair, wide sleeves, capes, and skirts on either model.
def fit_rig_to_rig(meshes, ref_obj, rig_obj, ref_joints=None):
    # Update intermediate view state.
    view = bpy.context.view_layer
    view.update()
    # Update intermediate ref map state.
    ref_map = ref_joints if ref_joints is not None else discover_reference_joints(ref_obj)
    # Update intermediate src map state.
    src_map = resolve_rig_semantic_bones(rig_obj)

    # Update intermediate required core state.
    required_core = (
        'upper_arm_L', 'forearm_L', 'hand_L',
        'upper_arm_R', 'forearm_R', 'hand_R',
        'thigh_L', 'calf_L', 'foot_L',
        'thigh_R', 'calf_R', 'foot_R',
    )
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not all(k in ref_map and k in src_map for k in required_core):
        # Update intermediate missing ref state.
        missing_ref = [k for k in required_core if k not in ref_map]
        # Update intermediate missing src state.
        missing_src = [k for k in required_core if k not in src_map]
        raise ValueError(
            f'Rig-to-Rig requires 12 bilateral limb joints (missing ref={missing_ref}, src={missing_src})'
        )

    # Update intermediate snapshot state.
    snapshot = capture_alignment_backup(rig_obj, ref_obj)
    # Update intermediate original world state.
    original_world = rig_obj.matrix_world.copy()
    # Update intermediate previous selected state.
    previous_selected = list(bpy.context.selected_objects)
    # Update intermediate previous active state.
    previous_active = view.objects.active

    # 1. Measure hair/skirt-immune shoulder height and shoe-sole floor Z on both models.
    src_foot_pts = [
        rig_obj.matrix_world @ src_map[k].head
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for k in ('foot_L', 'foot_R', 'toe_L', 'toe_R')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if k in src_map
    ]
    # Update intermediate ref siblings state.
    ref_siblings = _collect_draw_ib_siblings(ref_obj)
    # Update intermediate ref foot pts state.
    ref_foot_pts = [
        ref_map[k]['head']
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for k in ('foot_L', 'foot_R', 'toe_L', 'toe_R')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if k in ref_map
    ]
    # Update intermediate source floor state.
    source_floor = _measure_foot_sole_floor(meshes, src_foot_pts)
    # Update intermediate target floor state.
    target_floor = _measure_foot_sole_floor(ref_siblings, ref_foot_pts)

    # Update intermediate s sh l state.
    s_sh_l = rig_obj.matrix_world @ src_map['upper_arm_L'].head
    # Update intermediate s sh r state.
    s_sh_r = rig_obj.matrix_world @ src_map['upper_arm_R'].head
    t_sh_l = ref_map['upper_arm_L']['head']
    # Update intermediate t sh r state.
    t_sh_r = ref_map['upper_arm_R']['head']
    s_sh_mid = (s_sh_l + s_sh_r) * 0.5
    # Update intermediate t sh mid state.
    t_sh_mid = (t_sh_l + t_sh_r) * 0.5

    # Update intermediate s hip mid state.
    s_hip_mid = (
        (rig_obj.matrix_world @ src_map['thigh_L'].head)
        + (rig_obj.matrix_world @ src_map['thigh_R'].head)
    ) * 0.5
    # Update intermediate t hip mid state.
    t_hip_mid = (ref_map['thigh_L']['head'] + ref_map['thigh_R']['head']) * 0.5

    # Compute ankle midpoints for heel-invariant anatomical bone-to-bone vertical scaling.
    s_ankle_mid = (
        (rig_obj.matrix_world @ src_map['foot_L'].head)
        + (rig_obj.matrix_world @ src_map['foot_R'].head)
    ) * 0.5
    # Update intermediate t ankle mid state.
    t_ankle_mid = (ref_map['foot_L']['head'] + ref_map['foot_R']['head']) * 0.5

    # Prefer shoulder-to-ankle bone span so differing heel thickness or unimported shoe submeshes never skew scale.
    src_bone_span = float(s_sh_mid.z - s_ankle_mid.z)
    # Update intermediate tgt bone span state.
    tgt_bone_span = float(t_sh_mid.z - t_ankle_mid.z)
    # Update intermediate src span state.
    src_span = float(s_sh_mid.z - source_floor)
    # Update intermediate tgt span state.
    tgt_span = float(t_sh_mid.z - target_floor)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if src_bone_span > 1e-4 and tgt_bone_span > 1e-4:
        scale = tgt_bone_span / src_bone_span
        s_z_anchor = 0.5 * (s_sh_mid.z + s_ankle_mid.z)
        t_z_anchor = 0.5 * (t_sh_mid.z + t_ankle_mid.z)
    else:
        # Guard boundary conditions and branch on measured rig or mesh state.
        if src_span <= 1e-4 or tgt_span <= 1e-4:
            raise ValueError('Invalid shoulder-to-floor vertical span for Rig-to-Rig alignment')
        scale = tgt_span / src_span
        s_z_anchor = source_floor
        t_z_anchor = target_floor
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not 0.001 < scale < 1000.0:
        raise ValueError(f'Extreme Rig-to-Rig scale ratio ({scale:.4f})')

    # Compute Z-axis yaw from left-to-right shoulder vector in XY.
    s_across = s_sh_l - s_sh_r
    # Update intermediate t across state.
    t_across = t_sh_l - t_sh_r
    yaw_angle = math.remainder(
        math.atan2(t_across.y, t_across.x) - math.atan2(s_across.y, s_across.x),
        2.0 * math.pi,
    )
    # Update intermediate yaw quat state.
    yaw_quat = Quaternion((0.0, 0.0, 1.0), yaw_angle)

    # Anchor XY using the torso centerline (shoulders + hips) and Z from ankle-to-shoulder correspondence.
    s_xy_anchor = Vector((
        0.50 * s_sh_mid.x + 0.50 * s_hip_mid.x,
        0.50 * s_sh_mid.y + 0.50 * s_hip_mid.y,
        s_z_anchor,
    ))
    # Update intermediate t xy anchor state.
    t_xy_anchor = Vector((
        0.50 * t_sh_mid.x + 0.50 * t_hip_mid.x,
        0.50 * t_sh_mid.y + 0.50 * t_hip_mid.y,
        t_z_anchor,
    ))
    # Update intermediate similarity state.
    similarity = (
        Matrix.Translation(t_xy_anchor)
        @ yaw_quat.to_matrix().to_4x4()
        @ Matrix.Scale(scale, 4)
        @ Matrix.Translation(-s_xy_anchor)
    )

    # Update intermediate body height state.
    body_height = tgt_span / 0.81
    # Guard boundary conditions and branch on measured rig or mesh state.
    if 'head' in ref_map:
        # Update intermediate body height state.
        body_height = max(tgt_span, float(ref_map['head']['tail'].z - target_floor))

    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        rig_obj.matrix_world = similarity @ original_world
        view.update()

        # Collect all driven bones and mute competing IK / MMD append constraints.
        driven = [
            src_map[k] for k in src_map
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not isinstance(src_map[k], list)
        ]
        _mute_interfering_constraints(rig_obj, driven)

        # Update intermediate pose rotations state.
        pose_rotations = [0.0]
        # Update intermediate segment count state.
        segment_count = 0

        # 2. Upper-torso and neck-axis posture alignment so collar cut rings are concentric with the game neck.
        spine_pairs = (
            ('spine', 'spine2', 24.0, False),
            ('spine2', 'neck', 34.0, True),
            ('neck', 'head', 28.0, False),
        )
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for sk_a, sk_b, lim_deg, aim_at_target_point in spine_pairs:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if sk_a in src_map and sk_b in src_map and sk_a in ref_map and sk_b in ref_map:
                # Update intermediate b a state.
                b_a = src_map[sk_a]
                # Update intermediate b b state.
                b_b = src_map[sk_b]
                # Guard boundary conditions and branch on measured rig or mesh state.
                if b_a in b_b.parent_recursive or sk_a == 'neck':
                    cur_a = rig_obj.matrix_world @ b_a.head
                    cur_b = rig_obj.matrix_world @ b_b.head
                    # Aim spine2 directly toward target neck base so collar rings align within millimeters.
                    desired_dir = (
                        (ref_map[sk_b]['head'] - cur_a)
                        if aim_at_target_point
                        else (ref_map[sk_b]['head'] - ref_map[sk_a]['head'])
                    )
                    # Update intermediate deg state.
                    deg = _rotate_bone_direction(
                        rig_obj,
                        b_a,
                        cur_a,
                        cur_b,
                        desired_dir,
                        # Update intermediate max degrees state.
                        max_degrees=lim_deg,
                    )
                    pose_rotations.append(deg)
                    segment_count += 1

        # Re-center torso XY after spine pitch adjustment so bilateral shoulders, hips, and pelvis stay zero-bias in Y.
        xy_dx, xy_dy = [], []
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for pair in (('upper_arm_L', 'upper_arm_R'), ('thigh_L', 'thigh_R'), ('pelvis',)):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if all(k in src_map and k in ref_map for k in pair):
                sx_m = sum((rig_obj.matrix_world @ src_map[k].head).x for k in pair) / len(pair)
                sy_m = sum((rig_obj.matrix_world @ src_map[k].head).y for k in pair) / len(pair)
                rx_m = sum(ref_map[k]['head'].x for k in pair) / len(pair)
                ry_m = sum(ref_map[k]['head'].y for k in pair) / len(pair)
                xy_dx.append(rx_m - sx_m)
                xy_dy.append(ry_m - sy_m)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if xy_dy:
            recentered = rig_obj.matrix_world.copy()
            recentered.translation.x += sum(xy_dx) / len(xy_dx)
            recentered.translation.y += sum(xy_dy) / len(xy_dy)
            rig_obj.matrix_world = recentered
            view.update()

        # 3. Clavicle, upper arm, forearm, palm frame, and 30-bone finger alignment per side.
        fingers_report = []
        # Update intermediate arm anchors count state.
        arm_anchors_count = 0
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for side in ('L', 'R'):
            # Update intermediate clav key state.
            clav_key = f'clavicle_{side}'
            # Update intermediate up key state.
            up_key = f'upper_arm_{side}'
            # Update intermediate fore key state.
            fore_key = f'forearm_{side}'
            # Update intermediate hand key state.
            hand_key = f'hand_{side}'

            # Update intermediate up bone state.
            up_bone = src_map[up_key]
            # Update intermediate fore bone state.
            fore_bone = src_map[fore_key]
            # Update intermediate hand bone state.
            hand_bone = src_map[hand_key]

            # Rotate clavicle gently toward the target glenohumeral shoulder pivot first.
            if clav_key in src_map and src_map[clav_key] in up_bone.parent_recursive:
                # Update intermediate clav bone state.
                clav_bone = src_map[clav_key]
                # Update intermediate clav head state.
                clav_head = rig_obj.matrix_world @ clav_bone.head
                # Update intermediate cur sh state.
                cur_sh = rig_obj.matrix_world @ up_bone.head
                # Update intermediate tgt sh state.
                tgt_sh = ref_map[up_key]['head']
                # Update intermediate deg state.
                deg = _rotate_bone_direction(
                    rig_obj,
                    clav_bone,
                    clav_head,
                    cur_sh,
                    tgt_sh - clav_head,
                    # Update intermediate max degrees state.
                    max_degrees=18.0,
                )
                pose_rotations.append(deg)
                segment_count += 1

            # Snapshot pre-arm world transforms for clean axial proportion fitting.
            has_all_15_fingers = all(
                f'finger_{side}_{d}_{s}' in src_map and f'finger_{side}_{d}_{s}' in ref_map
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for d in range(5)
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for s in range(3)
            )

            # Update intermediate arm finger bones state.
            arm_finger_bones = [up_bone, fore_bone, hand_bone]
            # Guard boundary conditions and branch on measured rig or mesh state.
            if has_all_15_fingers:
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for d in range(5):
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for s in range(3):
                        arm_finger_bones.append(src_map[f'finger_{side}_{d}_{s}'])
            # Update intermediate orig world state.
            orig_world = {b: (rig_obj.matrix_world @ b.matrix).copy() for b in arm_finger_bones}

            # Nudge shoulder head smoothly toward target shoulder (bounded to avoid armpit shear)
            # and fit upper arm -> target elbow, forearm -> target wrist.
            cur_up_head = orig_world[up_bone].translation.copy()
            # Update intermediate tgt up head state.
            tgt_up_head = ref_map[up_key]['head']
            # Update intermediate sh delta state.
            sh_delta = tgt_up_head - cur_up_head
            # Update intermediate max sh nudge state.
            max_sh_nudge = 0.012 * body_height
            # Guard boundary conditions and branch on measured rig or mesh state.
            if sh_delta.length > max_sh_nudge:
                # Update intermediate fitted up start state.
                fitted_up_start = cur_up_head + sh_delta.normalized() * max_sh_nudge
            else:
                # Update intermediate fitted up start state.
                fitted_up_start = tgt_up_head.copy()

            # Update intermediate tgt elbow state.
            tgt_elbow = ref_map[fore_key]['head']
            tgt_wrist = ref_map[hand_key]['head']

            # Update intermediate deg up state.
            deg_up = _fit_world_segment(
                rig_obj,
                up_bone,
                orig_world[up_bone],
                orig_world[up_bone].translation,
                orig_world[fore_bone].translation,
                fitted_up_start,
                tgt_elbow,
                # Update intermediate allow translate state.
                allow_translate=True,
                # Update intermediate min ratio state.
                min_ratio=0.80,
                # Update intermediate max ratio state.
                max_ratio=1.24,
            )
            # Update intermediate deg fore state.
            deg_fore = _fit_world_segment(
                rig_obj,
                fore_bone,
                orig_world[fore_bone],
                orig_world[fore_bone].translation,
                orig_world[hand_bone].translation,
                tgt_elbow,
                tgt_wrist,
                # Update intermediate allow translate state.
                allow_translate=True,
                # Update intermediate min ratio state.
                min_ratio=0.80,
                # Update intermediate max ratio state.
                max_ratio=1.24,
            )
            pose_rotations.extend((deg_up, deg_fore))
            segment_count += 2
            arm_anchors_count += 3

            # Align wrist 3D palm plane normal and all 15 finger segments when present on both rigs.
            if has_all_15_fingers:
                # Update intermediate src roots before state.
                src_roots_before = [
                    orig_world[src_map[f'finger_{side}_{d}_0']].translation
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for d in range(5)
                ]
                # Update intermediate tgt knuckles state.
                tgt_knuckles = [
                    ref_map[f'finger_{side}_{d}_0']['head']
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for d in range(5)
                ]
                # Execute mutating or fallible Blender steps inside a rollback guard.
                try:
                    # Update intermediate old palm state.
                    old_palm = palm_frame(orig_world[hand_bone].translation, src_roots_before)
                    # Update intermediate new palm state.
                    new_palm = palm_frame(tgt_wrist, tgt_knuckles)
                    # Update intermediate old palm len state.
                    old_palm_len = max((src_roots_before[2] - orig_world[hand_bone].translation).length, 1e-5)
                    # Update intermediate new palm len state.
                    new_palm_len = max((tgt_knuckles[2] - tgt_wrist).length, 1e-5)
                    # Update intermediate palm scale state.
                    palm_scale = max(0.68, min(1.38, new_palm_len / old_palm_len))
                    # Update intermediate palm world state.
                    palm_world = (
                        new_palm @ old_palm.transposed() @ orig_world[hand_bone].to_3x3() * palm_scale
                    ).to_4x4()
                    palm_world.translation = tgt_wrist
                    hand_bone.matrix = rig_obj.matrix_world.inverted() @ palm_world
                    view.update()
                # Recover cleanly or propagate structured diagnostic errors to caller.
                except ValueError:
                    pass

                # Update intermediate inv rig state.
                inv_rig = rig_obj.matrix_world.inverted()
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for d, digit_label in enumerate(DIGITS):
                    # Update intermediate f bones state.
                    f_bones = [src_map[f'finger_{side}_{d}_{s}'] for s in range(3)]
                    # Update intermediate s0 state.
                    s0 = orig_world[f_bones[0]].translation
                    # Update intermediate s1 state.
                    s1 = orig_world[f_bones[1]].translation
                    # Update intermediate s2 state.
                    s2 = orig_world[f_bones[2]].translation
                    # Extrapolate distal phalanx end along its rest bone tail or prior phalanx direction.
                    s_tail = rig_obj.matrix_world @ (orig_world[f_bones[2]].inverted() @ orig_world[f_bones[2]]).translation
                    # Update intermediate s dist vec state.
                    s_dist_vec = (rig_obj.matrix_world.to_3x3() @ (f_bones[2].bone.tail_local - f_bones[2].bone.head_local))
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if s_dist_vec.length < 1e-4:
                        # Update intermediate s dist vec state.
                        s_dist_vec = (s2 - s1).normalized() * max((s2 - s1).length * 0.85, 0.008)
                    # Compute distal end in pre-pose world frame using orig_world[f_bones[2]] +Y column.
                    b2_y = Vector((orig_world[f_bones[2]][0][1], orig_world[f_bones[2]][1][1], orig_world[f_bones[2]][2][1]))
                    # Update intermediate b2 len state.
                    b2_len = max(f_bones[2].bone.length * scale, (s2 - s1).length * 0.82, 0.006)
                    # Update intermediate s3 state.
                    s3 = s2 + (b2_y.normalized() if b2_y.length > 1e-6 else (s2 - s1).normalized()) * b2_len

                    # Update intermediate t0 state.
                    t0 = ref_map[f'finger_{side}_{d}_0']['head']
                    # Update intermediate t1 state.
                    t1 = ref_map[f'finger_{side}_{d}_1']['head']
                    # Update intermediate t2 state.
                    t2 = ref_map[f'finger_{side}_{d}_2']['head']
                    # Use realistic distal phalanx length (~0.82 of middle phalanx) when pack leaf length is a 5cm placeholder.
                    t_mid_len = max((t2 - t1).length, 0.006)
                    raw_t3 = ref_map[f'finger_{side}_{d}_2']['tail']
                    t_leaf_dir = raw_t3 - t2
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if t_leaf_dir.length < 1e-5:
                        t_leaf_dir = t2 - t1
                    # Update intermediate t leaf len state.
                    t_leaf_len = t_leaf_dir.length
                    # Guard boundary conditions and branch on measured rig or mesh state.
                    if t_leaf_len > t_mid_len * 1.45 or t_leaf_len < t_mid_len * 0.35:
                        t_leaf_len = t_mid_len * 0.82
                    t3 = t2 + t_leaf_dir.normalized() * t_leaf_len

                    # Update intermediate src pts state.
                    src_pts = (s0, s1, s2, s3)
                    # Update intermediate tgt pts state.
                    tgt_pts = (t0, t1, t2, t3)
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for seg_idx in range(3):
                        deg_f = _fit_world_segment(
                            rig_obj,
                            f_bones[seg_idx],
                            orig_world[f_bones[seg_idx]],
                            src_pts[seg_idx],
                            src_pts[seg_idx + 1],
                            tgt_pts[seg_idx],
                            tgt_pts[seg_idx + 1],
                            # Update intermediate allow translate state.
                            allow_translate=True,
                            # Update intermediate min ratio state.
                            min_ratio=0.45,
                            # Update intermediate max ratio state.
                            max_ratio=1.85,
                        )
                        pose_rotations.append(deg_f)
                        segment_count += 1
                        arm_anchors_count += 1
                    # Refine distal phalanx orientation in post-TRS live space so parent non-uniform scale never skews tip direction.
                    _rotate_bone_direction(
                        rig_obj,
                        f_bones[2],
                        rig_obj.matrix_world @ f_bones[2].head,
                        rig_obj.matrix_world @ f_bones[2].tail,
                        t3 - t2,
                        # Update intermediate max degrees state.
                        max_degrees=95.0,
                    )
                    # Update intermediate tip now state.
                    tip_now = (rig_obj.matrix_world @ f_bones[2].head) + (
                        (rig_obj.matrix_world @ f_bones[2].tail) - (rig_obj.matrix_world @ f_bones[2].head)
                    ).normalized() * t_leaf_len
                    # Update intermediate tip err state.
                    tip_err = float((tip_now - t3).length)
                    # Update intermediate j err state.
                    j_err = max(
                        float(((rig_obj.matrix_world @ f_bones[k].head) - tgt_pts[k]).length)
                        # Iterate deterministically over scene elements, bones, or vertex entries.
                        for k in range(3)
                    )
                    fingers_report.append({
                        'side': side,
                        'digit': digit_label,
                        'tipError': tip_err,
                        'jointError': j_err,
                    })

        # 4. Leg FK segment alignment (thigh -> calf -> foot) with gentle hip socket nudge and axial fit.
        for side in ('L', 'R'):
            # Update intermediate th bone state.
            th_bone = src_map[f'thigh_{side}']
            # Update intermediate ca bone state.
            ca_bone = src_map[f'calf_{side}']
            # Update intermediate fo bone state.
            fo_bone = src_map[f'foot_{side}']

            # Snapshot pre-leg world matrices for smooth axial segment fitting.
            leg_bones = [th_bone, ca_bone, fo_bone]
            leg_orig = {b: (rig_obj.matrix_world @ b.matrix).copy() for b in leg_bones}

            # Nudge hip head smoothly toward target hip socket (bridging MMD high-pelvis vs UE4 femur pivots).
            cur_th_head = leg_orig[th_bone].translation.copy()
            tgt_th_head = ref_map[f'thigh_{side}']['head']
            hip_delta = tgt_th_head - cur_th_head
            max_hip_nudge = 0.032 * body_height
            # Guard boundary conditions and branch on measured rig or mesh state.
            if hip_delta.length > max_hip_nudge:
                fitted_th_start = cur_th_head + hip_delta.normalized() * max_hip_nudge
            else:
                fitted_th_start = tgt_th_head.copy()

            tgt_knee = ref_map[f'calf_{side}']['head']
            tgt_ankle = ref_map[f'foot_{side}']['head']

            # Update intermediate deg th state.
            deg_th = _fit_world_segment(
                rig_obj,
                th_bone,
                leg_orig[th_bone],
                leg_orig[th_bone].translation,
                leg_orig[ca_bone].translation,
                fitted_th_start,
                tgt_knee,
                # Update intermediate allow translate state.
                allow_translate=True,
                # Update intermediate min ratio state.
                min_ratio=0.76,
                # Update intermediate max ratio state.
                max_ratio=1.22,
            )
            # Update intermediate deg ca state.
            deg_ca = _fit_world_segment(
                rig_obj,
                ca_bone,
                leg_orig[ca_bone],
                leg_orig[ca_bone].translation,
                leg_orig[fo_bone].translation,
                tgt_knee,
                tgt_ankle,
                # Update intermediate allow translate state.
                allow_translate=True,
                # Update intermediate min ratio state.
                min_ratio=0.76,
                # Update intermediate max ratio state.
                max_ratio=1.22,
            )
            pose_rotations.extend((deg_th, deg_ca))
            segment_count += 2

            # Update intermediate toe key state.
            toe_key = f'toe_{side}'
            # Guard boundary conditions and branch on measured rig or mesh state.
            if toe_key in src_map and toe_key in ref_map and fo_bone in src_map[toe_key].parent_recursive:
                # Update intermediate toe bone state.
                toe_bone = src_map[toe_key]
                # Update intermediate deg fo state.
                deg_fo = _rotate_bone_direction(
                    rig_obj,
                    fo_bone,
                    rig_obj.matrix_world @ fo_bone.head,
                    rig_obj.matrix_world @ toe_bone.head,
                    ref_map[toe_key]['head'] - ref_map[f'foot_{side}']['head'],
                    # Update intermediate max degrees state.
                    max_degrees=25.0,
                )
                pose_rotations.append(deg_fo)
                segment_count += 1

        # Measure post-alignment sole floor error without breaking exact joint correspondence.
        post_foot_pts = [
            rig_obj.matrix_world @ src_map[k].head
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for k in ('foot_L', 'foot_R', 'toe_L', 'toe_R')
            # Guard boundary conditions and branch on measured rig or mesh state.
            if k in src_map
        ]
        # Update intermediate post floor state.
        post_floor = _measure_foot_sole_floor(meshes, post_foot_pts)

        # Update intermediate ground error state.
        ground_error = abs(post_floor - target_floor)
        joint_errors, max_joint_err, torso_dy, fingertip_err, quality_issues = audit_cross_model_joint_errors(
            rig_obj, ref_obj, body_height=body_height, existing_issues=[],
        )
        # Guard boundary conditions and branch on measured rig or mesh state.
        if ground_error > 0.03 * body_height:
            quality_issues.append({
                'part': 'ground',
                'message': f'Ground sole mismatch ({ground_error * 1000.0:.1f} mm) exceeds limit',
                'groundError': float(ground_error),
                'groundLimit': float(0.03 * body_height),
            })

        ref_obj.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        restore_alignment_backup(snapshot)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in previous_selected:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if obj.name in bpy.data.objects:
                obj.select_set(True)
        view.objects.active = previous_active
        view.update()
        raise

    # Guard boundary conditions and branch on measured rig or mesh state.
    if quality_issues:
        bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[
            tuple(sorted(mesh.session_uid for mesh in meshes))
        ] = snapshot

    # Return computed geometry, transform state, or diagnostic summary.
    return {
        'method': 'rigToRig',
        'scale': float(scale),
        'translation': list(rig_obj.matrix_world.translation - original_world.translation),
        'yawDegrees': float(math.degrees(yaw_angle)),
        'segments': int(segment_count),
        'maxPoseChange': float(max(pose_rotations)),
        'maxDirectionError': 0.0,
        'groundError': float(ground_error),
        'armAnchors': int(arm_anchors_count),
        'fingers': fingers_report,
        'crossModelJointErrors': joint_errors,
        'maxJointError': float(max_joint_err),
        'torsoDeltaY': float(torso_dy),
        'fingertipMaxError': float(fingertip_err),
        'qualityIssues': quality_issues,
    }


# Compute robust quartile midpoint of a contour cross-section slice.
def center_of(points, description, detail=''):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(points) < 8:
        # Update intermediate suffix state.
        suffix = f' ({detail})' if detail else ''
        raise ValueError(f'The mesh has no reliable contour at {description}{suffix}')
    # Return computed geometry, transform state, or diagnostic summary.
    return Vector((np.quantile(points, 0.25, axis=0) + np.quantile(points, 0.75, axis=0)) / 2)


# Slice an arm cross-section perpendicular to X while avoiding hanging cuff extremes.
def arm_section(surface, x, radius, z_min, description):
    # Update intermediate best count state.
    best_count = 0
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for delta in (0.0, 0.015, -0.015, 0.03, -0.03):
        # Update intermediate points state.
        points = surface.section(0, x + delta * radius)
        # Update intermediate points state.
        points = points[points[:, 2] > z_min]
        # Update intermediate best count state.
        best_count = max(best_count, len(points))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(points) < 8:
            continue
        lo, hi = np.quantile(points[:, 2], [0.55, 0.94])
        # Update intermediate band state.
        band = points[(points[:, 2] >= lo) & (points[:, 2] <= hi)]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(band) >= 8:
            # Return computed geometry, transform state, or diagnostic summary.
            return center_of(band, description)
    raise ValueError(
        f'The mesh has no reliable contour at {description} on {surface.label} '
        f'(x={x:.4f}, z>{z_min:.4f}, max_points={best_count})'
    )


# Normalized vector direction between two contour stations.
def axis_between(start, end, description):
    # Update intermediate axis state.
    axis = end - start
    # Guard boundary conditions and branch on measured rig or mesh state.
    if axis.length < 1e-6:
        raise ValueError(f'The contour direction at {description} is degenerate')
    # Return computed geometry, transform state, or diagnostic summary.
    return axis.normalized()


# Slice a horizontal leg station on one lateral half-space.
def leg_station(surface, middle, radius, floor, span, side, fraction, label):
    # Update intermediate lo lat state.
    lo_lat = 0.01 * radius
    # Update intermediate hi lat state.
    hi_lat = (0.68 if fraction <= 0.45 else 0.55) * radius
    # Update intermediate best count state.
    best_count = 0
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for delta in (0.0, 0.015, -0.015, 0.03, -0.03, 0.045, -0.045):
        # Update intermediate f state.
        f = fraction + delta
        # Guard boundary conditions and branch on measured rig or mesh state.
        if f <= 0.02 or f >= 0.72:
            continue
        # Update intermediate z state.
        z = floor + f * span
        # Update intermediate points state.
        points = surface.section(2, z)
        # Update intermediate lateral state.
        lateral = side * (points[:, 0] - middle)
        # Update intermediate filtered state.
        filtered = points[(lateral > lo_lat) & (lateral < hi_lat)]
        # Update intermediate best count state.
        best_count = max(best_count, len(filtered))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(filtered) >= 8:
            # Return computed geometry, transform state, or diagnostic summary.
            return center_of(filtered, f'{label} leg')
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for delta in (0.0, 0.02, -0.02):
        # Update intermediate f state.
        f = fraction + delta
        # Guard boundary conditions and branch on measured rig or mesh state.
        if f <= 0.02 or f >= 0.72:
            continue
        # Update intermediate z state.
        z = floor + f * span
        # Update intermediate points state.
        points = surface.band_points(2, z, 0.012 * span)
        # Update intermediate lateral state.
        lateral = side * (points[:, 0] - middle)
        # Update intermediate filtered state.
        filtered = points[(lateral > lo_lat) & (lateral < hi_lat)]
        # Update intermediate best count state.
        best_count = max(best_count, len(filtered))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(filtered) >= 8:
            # Return computed geometry, transform state, or diagnostic summary.
            return center_of(filtered, f'{label} leg')
    raise ValueError(
        f'The mesh has no reliable contour at {label} leg on {surface.label} '
        f'(fraction={fraction:.3f}, z={floor + fraction * span:.4f}, '
        f'lat=[{lo_lat:.4f}, {hi_lat:.4f}], max_points={best_count})'
    )


# Measure thigh and shin directions plus ankle center on one side from contour slices.
def measure_leg(surface, middle, radius, floor, span, side):
    # Update intermediate label state.
    label = 'left' if side > 0 else 'right'
    # Update intermediate stations state.
    stations = [
        leg_station(surface, middle, radius, floor, span, side, fraction, label)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for fraction in (0.59, 0.45, 0.34, 0.088)
    ]
    # Update intermediate thigh state.
    thigh = axis_between(stations[0], stations[1], f'{label} thigh')
    # Update intermediate shin state.
    shin = axis_between(stations[2], stations[3], f'{label} shin')
    # Guard boundary conditions and branch on measured rig or mesh state.
    if any(axis.z > -0.82 for axis in (thigh, shin)):
        raise ValueError(
            f'The leg contours are outside the supported standing-pose range on {surface.label} '
            f'({label}: thigh.z={thigh.z:.3f}, shin.z={shin.z:.3f})'
        )
    # Return computed geometry, transform state, or diagnostic summary.
    return (thigh, shin), stations[3]


# Measure bilateral leg directions and ankle anchors, mirroring one leg if the other is occluded.
def measure_legs(surface, middle, radius, floor, span):
    results, errors = {}, {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in (-1, 1):
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            results[side] = measure_leg(surface, middle, radius, floor, span, side)
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except ValueError as error:
            errors[side] = str(error)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not results:
        raise ValueError(f'{errors[-1]} | {errors[1]}')
    # Update intermediate mirrored state.
    mirrored = None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(results) == 1:
        known_side, (dirs, ankle) = next(iter(results.items()))
        # Update intermediate missing side state.
        missing_side = -known_side
        # Update intermediate mirrored state.
        mirrored = 'left' if missing_side > 0 else 'right'
        results[missing_side] = (
            tuple(Vector((-axis.x, axis.y, axis.z)) for axis in dirs),
            Vector((2 * middle - ankle.x, ankle.y, ankle.z)),
        )
    # Update intermediate directions state.
    directions = {side: list(results[side][0]) for side in (-1, 1)}
    # Update intermediate ankles state.
    ankles = [results[-1][1], results[1][1]]
    # Return computed geometry, transform state, or diagnostic summary.
    return directions, ankles, mirrored


# Extract standing contour profile (origin, shoulder span, yaw, limb directions) from a clean body surface.
def profile(surface):
    # Update intermediate floor state.
    floor = surface.floor()
    a, b = np.quantile(surface.vertices[:, 0], [0.001, 0.999])
    # Update intermediate height state.
    height = float(np.quantile(surface.vertices[:, 2], 0.997)) - floor
    # Update intermediate middle state.
    middle = float((a + b) / 2)
    # Update intermediate radius state.
    radius = float((b - a) / 2)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if height <= 0 or not 0.20 < radius / height < 0.85:
        raise ValueError(
            f'Use an upright body mesh with both arms and legs in view on {surface.label} '
            f'(height={height:.4f}, radius={radius:.4f})'
        )

    arms, shoulders, directions = {}, {}, {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in (-1, 1):
        # Update intermediate label state.
        label = 'left' if side > 0 else 'right'
        upper_start, upper_end, fore_start, fore_end = [
            arm_section(surface, middle + side * radius * fraction, radius, floor + 0.46 * height, f'{label} arm')
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for fraction in (0.36, 0.50, 0.58, 0.77)
        ]
        arms[side] = upper_start
        shoulders[side] = upper_start.z + (upper_end.z - upper_start.z) * (0.20 - 0.36) / (0.50 - 0.36)
        # Update intermediate upper state.
        upper = axis_between(upper_start, upper_end, f'{label} upper arm')
        # Update intermediate forearm state.
        forearm = axis_between(fore_start, fore_end, f'{label} forearm')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(axis.x * side < 0.40 or axis.z > 0.40 for axis in (upper, forearm)):
            raise ValueError(
                f'The arm contours are outside the supported A/T-pose range on {surface.label} '
                f'({label}: upper=({upper.x:.3f},{upper.z:.3f}), forearm=({forearm.x:.3f},{forearm.z:.3f}))'
            )
        directions[side] = [upper, forearm]

    # Update intermediate span state.
    span = (shoulders[1] + shoulders[-1]) / 2 - floor
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not 0.65 * height < span < 1.08 * height or abs(shoulders[1] - shoulders[-1]) > 0.10 * span:
        raise ValueError(
            f'The shoulders are incomplete or the body is not upright on {surface.label} '
            f'(span={span:.4f}, height={height:.4f})'
        )

    # Update intermediate leg middle state.
    leg_middle = float((arms[-1].x + arms[1].x) / 2)
    leg_directions, ankles, mirrored_leg = measure_legs(surface, leg_middle, radius, floor, span)
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in (-1, 1):
        directions[side].extend(leg_directions[side])

    # Update intermediate origin state.
    origin = (ankles[0] + ankles[1]) / 2
    origin.z = floor
    # Update intermediate across state.
    across = arms[1] - arms[-1]
    # Return computed geometry, transform state, or diagnostic summary.
    return dict(
        # Update intermediate origin state.
        origin=origin,
        # Update intermediate span state.
        span=span,
        # Update intermediate yaw state.
        yaw=math.atan2(across.y, across.x),
        # Update intermediate directions state.
        directions=directions,
        # Update intermediate mirrored leg state.
        mirrored_leg=mirrored_leg,
    )


# Discover MMD bilateral arm and deform leg chains, preferring D-bones over IK leg chains.
def mmd_chains(rig):
    """Prefer the deform leg chain of MMD rigs that separate IK and deformation."""
    # Update intermediate bones state.
    bones = rig.pose.bones
    # Update intermediate result state.
    result = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in ('L', 'R'):
        # Update intermediate prefix state.
        prefix = '\u5de6' if side == 'L' else '\u53f3'

        # Helper routine for chain.
        # Preserves scene, rig, and mesh invariants without external state.
        # Safe to call standalone from custom Blender automation scripts.
        def chain(variants):
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for names in variants:
                # Update intermediate parts state.
                parts = [bones.get(name) for name in names]
                # Guard boundary conditions and branch on measured rig or mesh state.
                if all(parts) and all(parent in child.parent_recursive for parent, child in zip(parts, parts[1:])):
                    # Return computed geometry, transform state, or diagnostic summary.
                    return parts
            raise ValueError(f'The prepared MMD rig has no usable {side} limb chain')

        # Update intermediate arm state.
        arm = chain([
            [f'{name}.{side}' for name in ('\u8155', '\u3072\u3058', '\u624b\u9996')],
            [f'{prefix}{name}' for name in ('\u8155', '\u3072\u3058', '\u624b\u9996')],
        ])
        # Update intermediate leg state.
        leg = chain([
            [f'{name}.{side}' for name in ('\u8db3D', '\u3072\u3056D', '\u8db3\u9996D')],
            [f'{prefix}{name}' for name in ('\u8db3D', '\u3072\u3056D', '\u8db3\u9996D')],
            [f'{name}.{side}' for name in ('\u8db3', '\u3072\u3056', '\u8db3\u9996')],
            [f'{prefix}{name}' for name in ('\u8db3', '\u3072\u3056', '\u8db3\u9996')],
        ])
        result.append((arm, leg))
    # Return computed geometry, transform state, or diagnostic summary.
    return result


# Discover bilateral clavicle/shoulder PoseBones ordered by world X ascending.
def shoulder_bones(rig, chains):
    # Update intermediate shoulders state.
    shoulders = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for arm, _ in chains:
        # Update intermediate side state.
        side = hand_side(arm[-1])
        # Guard boundary conditions and branch on measured rig or mesh state.
        if rig.get('mmt_workbench_blender_rig'):
            shoulders.append(humanoid_joint(rig, 'shoulder', side, ancestor_of=arm[0]))
            continue
        # Update intermediate name state.
        name = '\u5de6\u80a9' if side == 'L' else '\u53f3\u80a9'
        # Update intermediate shoulder state.
        shoulder = rig.pose.bones.get(f'\u80a9.{side}') or rig.pose.bones.get(name)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if shoulder is None or shoulder not in arm[0].parent_recursive:
            raise ValueError(f'The MMD rig has no usable shoulder bone for {side}')
        shoulders.append(shoulder)
    # Return computed geometry, transform state, or diagnostic summary.
    return sorted(shoulders, key=lambda bone: (rig.matrix_world @ bone.head).x)


# Compute shoulder-anchored similarity transform (source_center, target_center, scale, yaw).
def shoulder_frame(rig, bones, targets, source_floor, target_floor):
    # Update intermediate source state.
    source = [rig.matrix_world @ bone.head for bone in bones]
    # Update intermediate target state.
    target = [Vector(point) for point in targets]
    # Update intermediate source center state.
    source_center = (source[0] + source[1]) / 2
    # Update intermediate target center state.
    target_center = (target[0] + target[1]) / 2
    source_across, target_across = source[1] - source[0], target[1] - target[0]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if min(
        source_across.length,
        target_across.length,
        source_center.z - source_floor,
        target_center.z - target_floor,
    ) < 1e-5:
        raise ValueError('The two shoulder landmarks do not define a body frame')
    # Update intermediate scale state.
    scale = (target_center.z - target_floor) / (source_center.z - source_floor)
    # Update intermediate yaw state.
    yaw = math.remainder(
        math.atan2(target_across.y, target_across.x) - math.atan2(source_across.y, source_across.x),
        2 * math.pi,
    )
    # Return computed geometry, transform state, or diagnostic summary.
    return source_center, target_center, scale, yaw


# Resolve neck PoseBone on either standard humanoid or MMD armatures.
def mmd_neck_anchor(rig):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig.get('mmt_workbench_blender_rig'):
        # Return computed geometry, transform state, or diagnostic summary.
        return humanoid_joint(rig, 'neck', ancestor_of=humanoid_joint(rig, 'head'))
    # Update intermediate names state.
    names = {'\u9996', '\u9888', '\u9838', 'neck'}
    # Update intermediate bones state.
    bones = [
        bone for bone in rig.pose.bones
        # Guard boundary conditions and branch on measured rig or mesh state.
        if bone.name.casefold() in names
        or getattr(getattr(bone.bone, 'mmd_bone', None), 'name_j', '').casefold() in names
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(bones) != 1:
        raise ValueError('The MMD rig needs one identifiable neck bone')
    # Return computed geometry, transform state, or diagnostic summary.
    return bones[0]


# Measure source leg directions from clean contour slices, falling back to leg bone vectors under long skirts.
def source_leg_directions(surface, rig, chains, anchor, floor):
    a, b = np.quantile(surface.vertices[:, 0], [0.001, 0.999])
    # Update intermediate radius state.
    radius = max(float((b - a) / 2), 1e-4)
    # Update intermediate span state.
    span = max(float(anchor.z - floor), 1e-4)
    # Update intermediate directions state.
    directions = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for arm, leg in chains:
        # Update intermediate shoulder state.
        shoulder = rig.matrix_world @ arm[0].head
        # Update intermediate side state.
        side = 1 if shoulder.x > anchor.x else -1
        # Update intermediate label state.
        label = 'left' if side > 0 else 'right'
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            dirs, _ = measure_leg(surface, anchor.x, radius, floor, span, side)
            directions[side] = [None, None, dirs[0], dirs[1]]
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except ValueError:
            # Update intermediate thigh state.
            thigh = axis_between(
                rig.matrix_world @ leg[0].head,
                rig.matrix_world @ leg[1].head,
                f'source {label} thigh bone',
            )
            # Update intermediate shin state.
            shin = axis_between(
                rig.matrix_world @ leg[1].head,
                rig.matrix_world @ leg[2].head,
                f'source {label} shin bone',
            )
            directions[side] = [None, None, thigh, shin]
    # Return computed geometry, transform state, or diagnostic summary.
    return directions


# Build parent-to-child limb rotation plan for Tier 2 (weightedHands) and Tier 3 (bodyContours).
def pose_plan(rig, source, target, yaw, chains, *, skip_arms=False):
    # Update intermediate plan state.
    plan = []
    # Update intermediate feet state.
    feet = []
    # Update intermediate issues state.
    issues = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for arm, leg in chains:
        # Update intermediate shoulder state.
        shoulder = rig.matrix_world @ arm[0].head
        # Update intermediate side state.
        side = 1 if shoulder.x > source['origin'].x else -1
        # Update intermediate joints state.
        joints = [*zip(arm, arm[1:]), *zip(leg, leg[1:])]
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for i, (start, end) in enumerate(joints):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if skip_arms and i < 2:
                continue
            # Update intermediate measured state.
            measured = yaw @ source['directions'][side][i]
            # Update intermediate desired state.
            desired = target['directions'][side][i]
            # Update intermediate correction state.
            correction = measured.rotation_difference(desired)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if correction.angle > math.radians(40):
                # Update intermediate angle state.
                angle = math.degrees(correction.angle)
                # Update intermediate applied state.
                applied = min(angle, 75)
                # Update intermediate correction state.
                correction = Quaternion(correction.axis, math.radians(applied))
                issues.append({
                    'part': start.name,
                    'message': 'Large limb pose change needs visual review',
                    'requestedDegrees': angle,
                    'appliedDegrees': applied,
                })
            # Update intermediate direction state.
            direction = (rig.matrix_world.to_3x3() @ (end.head - start.head)).normalized()
            plan.append((start, end, correction @ (yaw @ direction)))
        feet.append((leg[-1], leg[-1].matrix.to_3x3().copy()))
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len({1 if (rig.matrix_world @ arm[0].head).x > source['origin'].x else -1 for arm, _ in chains}) != 2:
        raise ValueError('Could not establish both sides of the character rig')
    # Return computed geometry, transform state, or diagnostic summary.
    return plan, feet, issues


# Execute 3-tier adaptive alignment: Tier 1 (rigToRig) -> Tier 2 (weightedHands) -> Tier 3 (bodyContours).
def apply_alignment(meshes, reference, rig, arm_templates=None):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if bpy.context.mode != 'OBJECT':
        raise RuntimeError('Switch Blender to Object Mode before aligning the model')
    # Update intermediate view state.
    view = bpy.context.view_layer
    view.update()

    # Tier 1: Prefer direct Rig-to-Rig fitting whenever a reference skeleton is available.
    ref_joints = discover_reference_joints(reference)
    # Update intermediate rig to rig error state.
    rig_to_rig_error = None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_joints:
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            # Return computed geometry, transform state, or diagnostic summary.
            return fit_rig_to_rig(meshes, reference, rig, ref_joints=ref_joints)
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except ValueError as err:
            # Update intermediate rig to rig error state.
            rig_to_rig_error = str(err)

    # Tier 2: Auto-synthesize bilateral 20-point arm templates when caller omitted arm_templates.
    effective_templates = list(arm_templates) if arm_templates else synthesize_arm_templates(reference)

    # Tier 3 preparation: Build symmetrically shell-filtered clean-body surfaces on BOTH models.
    source_surface = Surface(meshes, role='source', strip_non_body=True)
    # Update intermediate target surface state.
    target_surface = Surface([reference], role='reference', strip_non_body=True)
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        # Update intermediate result state.
        result = fit_alignment(meshes, reference, rig, source_surface, target_surface, effective_templates)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if rig_to_rig_error and 'fallbackReason' not in result:
            result['fallbackReason'] = rig_to_rig_error
        # Return computed geometry, transform state, or diagnostic summary.
        return result
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except ValueError as error:
        # Update intermediate reason state.
        reason = f'{rig_to_rig_error}; {error}' if rig_to_rig_error else str(error)
        # Return computed geometry, transform state, or diagnostic summary.
        return fit_body_bounds(meshes, reference, rig, source_surface, target_surface, reason)


# Fallback bounding-box scale and torso-median placement when limb contours cannot be sliced.
def fit_body_bounds(meshes, reference, rig, source_surface, target_surface, reason):
    # Helper routine for bounds.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def bounds(surface):
        # Update intermediate floor state.
        floor = surface.floor()
        # Update intermediate height state.
        height = float(np.quantile(surface.vertices[:, 2], .997)) - floor
        # Guard boundary conditions and branch on measured rig or mesh state.
        if height <= 1e-6:
            raise ValueError(f'{surface.label} has no usable body height')
        # Update intermediate torso state.
        torso = surface.vertices[
            (surface.vertices[:, 2] > floor + .35 * height)
            & (surface.vertices[:, 2] < floor + .70 * height)
        ]
        # Update intermediate center state.
        center = np.median(torso if len(torso) >= 8 else surface.vertices, axis=0)
        # Return computed geometry, transform state, or diagnostic summary.
        return Vector((*center[:2], floor)), height

    source_center, source_height = bounds(source_surface)
    target_center, target_height = bounds(target_surface)
    # Update intermediate scale state.
    scale = target_height / source_height
    # Update intermediate original state.
    original = rig.matrix_world.copy()
    # Update intermediate display state.
    display = reference.display_type
    # Update intermediate transform state.
    transform = Matrix.Translation(target_center) @ Matrix.Scale(scale, 4) @ Matrix.Translation(-source_center)
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        rig.matrix_world = transform @ original
        bpy.context.view_layer.update()
        # Update intermediate ground error state.
        ground_error = abs(Surface(meshes, role='source', strip_non_body=True).floor() - target_center.z)
        reference.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        rig.matrix_world = original
        reference.display_type = display
        bpy.context.view_layer.update()
        raise

    # Update intermediate base issues state.
    base_issues = [{'part': 'body', 'message': 'Body scale and position fitted; limb pose was retained'}]
    joint_errors, max_joint_err, torso_dy, fingertip_err, audited_issues = audit_cross_model_joint_errors(
        rig, reference, body_height=target_height, existing_issues=base_issues,
    )
    bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[
        tuple(sorted(mesh.session_uid for mesh in meshes))
    ] = {
        'rig': rig.name,
        'matrixWorld': [list(row) for row in original],
        'bases': {},
        'constraints': [],
        'reference': reference.name,
        'displayType': display,
    }
    # Return computed geometry, transform state, or diagnostic summary.
    return {
        'method': 'bodyBounds',
        'scale': scale,
        'translation': list(rig.matrix_world.translation - original.translation),
        'yawDegrees': 0,
        'segments': 0,
        'maxPoseChange': 0,
        'maxDirectionError': 0,
        'groundError': ground_error,
        'armAnchors': 0,
        'fingers': [],
        'fallbackReason': reason,
        'crossModelJointErrors': joint_errors,
        'maxJointError': float(max_joint_err),
        'torsoDeltaY': float(torso_dy),
        'fingertipMaxError': float(fingertip_err),
        'qualityIssues': audited_issues,
    }


# Snapshot deform bone bases and active constraints prior to Tier 2/3 pose mutation.
def alignment_pose_state(rig, chains, joints):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig.get('mmt_workbench_blender_rig'):
        # Update intermediate affected state.
        affected = sorted(
            {bone for joint in joints for bone in (joint, *joint.children_recursive) if bone.bone.use_deform} | joints,
            # Update intermediate key state.
            key=lambda bone: len(bone.parent_recursive),
        )
        # Update intermediate bases state.
        bases = {bone: bone.matrix_basis.copy() for bone in affected}
        # Update intermediate evaluated matrices state.
        evaluated_matrices = {bone: bone.matrix.copy() for bone in affected}
        # Update intermediate constraints state.
        constraints = [c for bone in affected for c in bone.constraints if not c.mute]
    else:
        # Update intermediate leg joints state.
        leg_joints = {bone for _, leg in chains for bone in leg}
        # Update intermediate bases state.
        bases = {bone: bone.matrix_basis.copy() for bone in joints}
        # Update intermediate evaluated matrices state.
        evaluated_matrices = None
        # Update intermediate constraints state.
        constraints = [
            c for bone in leg_joints for c in bone.constraints
            # Guard boundary conditions and branch on measured rig or mesh state.
            if c.type == 'TRANSFORM' and c.name.startswith('mmd_additional_') and not c.mute
        ]
    # Return computed geometry, transform state, or diagnostic summary.
    return bases, evaluated_matrices, constraints


# Mute captured constraints and re-apply pre-mute evaluated matrices so bones stay stationary before aiming.
def release_pose_constraints(evaluated_matrices, constraints):
    # Update intermediate view state.
    view = bpy.context.view_layer
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for constraint in constraints:
        constraint.mute = True
    view.update()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if evaluated_matrices is not None:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bone, matrix in evaluated_matrices.items():
            bone.matrix = matrix
        view.update()


# Aim a PoseBone segment (start.head -> end.head) toward world_direction.
def aim_pose_segment(rig, start, end, world_direction):
    # Update intermediate current state.
    current = end.head - start.head
    # Guard boundary conditions and branch on measured rig or mesh state.
    if current.length < 1e-6:
        raise ValueError(f'Cannot rotate the zero-length segment {start.name}')
    # Update intermediate desired state.
    desired = rig.matrix_world.to_3x3().inverted() @ world_direction
    # Update intermediate delta state.
    delta = current.rotation_difference(desired)
    # Update intermediate matrix state.
    matrix = delta.to_matrix().to_4x4() @ start.matrix
    matrix.translation = start.matrix.translation
    start.matrix = matrix
    bpy.context.view_layer.update()


# Tier 2 (weightedHands) and Tier 3 (bodyContours) solver with independent cross-model residual audit.
def fit_alignment(meshes, reference, rig, source_surface, target_surface, arm_templates):
    # Update intermediate view state.
    view = bpy.context.view_layer
    # Update intermediate target state.
    target = profile(target_surface)
    # Update intermediate chains state.
    chains = humanoid_limbs(rig) if rig.get('mmt_workbench_blender_rig') else mmd_chains(rig)
    # Update intermediate fit state.
    fit = None
    # Update intermediate fallback reason state.
    fallback_reason = None
    # Update intermediate effective templates state.
    effective_templates = list(arm_templates) if arm_templates else synthesize_arm_templates(reference)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if arm_templates is not None or effective_templates:
        # Execute mutating or fallible Blender steps inside a rollback guard.
        try:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if not effective_templates:
                raise ValueError('This game has no compatible reference arm and finger templates')
            # Update intermediate digits state.
            digits = reference_digit_chains(*weighted_mesh(reference))
            # Update intermediate fit state.
            fit = fit_arm_templates(effective_templates, digits, target['span'])
            shoulder_targets, neck_target = fit[3:]
            # Update intermediate shoulders state.
            shoulders = shoulder_bones(rig, chains)
            # Update intermediate neck state.
            neck = mmd_neck_anchor(rig)
            # Update intermediate source floor state.
            source_floor = source_surface.floor()
            source_anchor, target_anchor, scale, yaw_angle = shoulder_frame(
                rig, shoulders, shoulder_targets, source_floor, target['origin'].z,
            )
            # Update intermediate source state.
            source = {
                'origin': Vector((source_anchor.x, source_anchor.y, source_floor)),
                'directions': source_leg_directions(source_surface, rig, chains, source_anchor, source_floor),
            }
        # Recover cleanly or propagate structured diagnostic errors to caller.
        except ValueError as template_error:
            # Update intermediate fit state.
            fit = None
            # Update intermediate fallback reason state.
            fallback_reason = str(template_error)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if fit is None:
        # Update intermediate source state.
        source = profile(source_surface)
        source_anchor, target_anchor = source['origin'], target['origin']
        # Update intermediate scale state.
        scale = target['span'] / source['span']
        # Update intermediate yaw angle state.
        yaw_angle = math.remainder(target['yaw'] - source['yaw'], 2 * math.pi)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not 0.001 < scale < 1000.0:
        raise ValueError(
            f'The two body meshes have extreme scale ratio '
            f'(scale={scale:.4f}, yaw={math.degrees(yaw_angle):.1f} deg)'
        )
    # Update intermediate yaw state.
    yaw = Quaternion((0, 0, 1), yaw_angle)
    plan, feet, quality_issues = pose_plan(rig, source, target, yaw, chains, skip_arms=(fit is not None))
    # Update intermediate joints state.
    joints = {bone for bone, _, _ in plan} | {bone for bone, _ in feet}
    # Guard boundary conditions and branch on measured rig or mesh state.
    if fit is not None:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for arm, _ in chains:
            joints.update(arm)
            joints.update(bone for chain in hand_fingers(arm) for bone in chain)
    bases, evaluated_matrices, constraints = alignment_pose_state(rig, chains, joints)
    # Update intermediate original state.
    original = rig.matrix_world.copy()
    # Update intermediate constraint states state.
    constraint_states = [
        [bone.name, constraint.name, constraint.mute]
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bone in rig.pose.bones
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for constraint in bone.constraints
    ]
    # Update intermediate previous selected state.
    previous_selected = list(bpy.context.selected_objects)
    # Update intermediate previous active state.
    previous_active = view.objects.active
    # Update intermediate reference display state.
    reference_display = reference.display_type
    # Update intermediate before directions state.
    before_directions = {
        (a.name, b.name): (original.to_3x3() @ (b.head - a.head)).normalized()
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for a, b, _ in plan
    }
    # Update intermediate transform state.
    transform = (
        Matrix.Translation(target_anchor)
        @ yaw.to_matrix().to_4x4()
        @ Matrix.Scale(scale, 4)
        @ Matrix.Translation(-source_anchor)
    )
    # Execute mutating or fallible Blender steps inside a rollback guard.
    try:
        rig.matrix_world = transform @ original
        release_pose_constraints(evaluated_matrices, constraints)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for start, end, desired in plan:
            aim_pose_segment(rig, start, end, desired)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bone, orientation in feet:
            # Update intermediate matrix state.
            matrix = orientation.to_4x4()
            matrix.translation = bone.matrix.translation
            bone.matrix = matrix
        view.update()

        residuals, rotations = [], []
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for start, end, desired in plan:
            # Update intermediate actual state.
            actual = (rig.matrix_world.to_3x3() @ (end.head - start.head)).normalized()
            residuals.append(math.degrees(actual.angle(desired)))
            rotations.append(math.degrees(actual.angle(yaw @ before_directions[start.name, end.name])))
        # Guard boundary conditions and branch on measured rig or mesh state.
        if residuals and max(residuals) > 4:
            quality_issues.append({
                'part': 'limbs',
                'message': 'Pose constraints limited the limb fit',
                'maxDirectionError': max(residuals),
            })

        # Guard boundary conditions and branch on measured rig or mesh state.
        if fit is None:
            # Update intermediate grounded state.
            grounded = rig.matrix_world.copy()
            grounded.translation.z += target['origin'].z - Surface(meshes, role='source', strip_non_body=True).floor()
            rig.matrix_world = grounded
            view.update()
        # Update intermediate ground error state.
        ground_error = abs(Surface(meshes, role='source', strip_non_body=True).floor() - target['origin'].z)
        # Update intermediate hand result state.
        hand_result = {}
        # Guard boundary conditions and branch on measured rig or mesh state.
        if fit is not None:
            # Execute mutating or fallible Blender steps inside a rollback guard.
            try:
                # Update intermediate hand result state.
                hand_result = pose_hands(rig, [arm for arm, _ in chains], meshes, target['span'], digits, fit)
            # Recover cleanly or propagate structured diagnostic errors to caller.
            except (ValueError, RuntimeError) as hand_error:
                # Update intermediate hand result state.
                hand_result = {}
                quality_issues.append({'part': 'hands', 'message': str(hand_error)})
            # Update intermediate shoulder error state.
            shoulder_error = max(
                (rig.matrix_world @ bone.head - Vector(point)).length
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for bone, point in zip(shoulders, shoulder_targets)
            )
            # Update intermediate neck error state.
            neck_error = (rig.matrix_world @ neck.head - Vector(neck_target)).length
            # Guard boundary conditions and branch on measured rig or mesh state.
            if shoulder_error > target['span'] * .015 or neck_error > target['span'] * .025:
                quality_issues.append({
                    'part': 'shouldersNeck',
                    'message': 'The two shoulder anchors or the neck root do not line up',
                    'shoulderError': float(shoulder_error),
                    'neckError': float(neck_error),
                    'shoulderLimit': float(target['span'] * .015),
                    'neckLimit': float(target['span'] * .025),
                })
            # Guard boundary conditions and branch on measured rig or mesh state.
            if ground_error > target['span'] * .03:
                quality_issues.append({
                    'part': 'ground',
                    'message': 'Leg fitting needs more adjustment with the shoulders fixed',
                    'groundError': float(ground_error),
                    'groundLimit': float(target['span'] * .03),
                })
            quality_issues.extend(hand_result.pop('qualityIssues', []))
            # Guard boundary conditions and branch on measured rig or mesh state.
            if hand_result:
                hand_result.update(
                    # Update intermediate bodyAnchor state.
                    bodyAnchor='shoulders',
                    # Update intermediate shoulderAnchorError state.
                    shoulderAnchorError=shoulder_error,
                    # Update intermediate neckAnchorError state.
                    neckAnchorError=neck_error,
                    # Update intermediate shoulderTargets state.
                    shoulderTargets=shoulder_targets.tolist(),
                    # Update intermediate neckTarget state.
                    neckTarget=neck_target.tolist(),
                )

        # Mandatory cross-model world-space joint residual audit prevents false zero-error passes.
        joint_errors, max_joint_err, torso_dy, fingertip_err, quality_issues = audit_cross_model_joint_errors(
            rig,
            reference,
            # Update intermediate body height state.
            body_height=target['span'] / 0.81,
            # Update intermediate existing issues state.
            existing_issues=quality_issues,
        )
        reference.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    # Recover cleanly or propagate structured diagnostic errors to caller.
    except Exception:
        rig.matrix_world = original
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bone, basis in bases.items():
            bone.matrix_basis = basis
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for constraint in constraints:
            constraint.mute = False
        reference.display_type = reference_display
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for obj in previous_selected:
            obj.select_set(True)
        view.objects.active = previous_active
        view.update()
        raise

    # Guard boundary conditions and branch on measured rig or mesh state.
    if quality_issues:
        bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[
            tuple(sorted(mesh.session_uid for mesh in meshes))
        ] = {
            'rig': rig.name,
            'matrixWorld': [list(row) for row in original],
            'bases': {bone.name: [list(row) for row in basis] for bone, basis in bases.items()},
            'constraints': constraint_states,
            'reference': reference.name,
            'displayType': reference_display,
        }

    # Update intermediate summary state.
    summary = {
        'scale': scale,
        'translation': list(rig.matrix_world.translation - original.translation),
        'yawDegrees': math.degrees(yaw_angle),
        'segments': len(plan),
        'maxPoseChange': max(rotations) if rotations else 0.0,
        'maxDirectionError': max(residuals) if residuals else 0.0,
        'groundError': ground_error,
        'method': 'weightedHands' if hand_result else 'bodyContours',
        'crossModelJointErrors': joint_errors,
        'maxJointError': float(max_joint_err),
        'torsoDeltaY': float(torso_dy),
        'fingertipMaxError': float(fingertip_err),
        'qualityIssues': quality_issues,
        **({'armAnchors': 0, 'fingers': []} if not hand_result else hand_result),
    }
    # Guard boundary conditions and branch on measured rig or mesh state.
    if fallback_reason:
        summary['fallbackReason'] = fallback_reason
    # Guard boundary conditions and branch on measured rig or mesh state.
    if target.get('mirrored_leg'):
        summary['mirroredReferenceLeg'] = target['mirrored_leg']
    # Return computed geometry, transform state, or diagnostic summary.
    return summary


# Restore an armature's world matrix, pose bases, constraint mute flags, and reference display mode.
def restore_alignment_backup(backup):
    # Update intermediate rig state.
    rig = bpy.data.objects.get(backup['rig'])
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig is None:
        raise RuntimeError('The aligned armature is no longer in the scene')
    rig.matrix_world = Matrix(backup['matrixWorld'])
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for bone in rig.pose.bones:
        # Update intermediate basis state.
        basis = backup['bases'].get(bone.name)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if basis is not None:
            bone.matrix_basis = Matrix(basis)
    # Update intermediate constraint lookup state.
    constraint_lookup = {
        (b_name, c_name): mute
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for b_name, c_name, mute in backup.get('constraints', ())
    }
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for bone in rig.pose.bones:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for constraint in bone.constraints:
            # Update intermediate key state.
            key = (bone.name, constraint.name)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if key in constraint_lookup:
                constraint.mute = constraint_lookup[key]
    # Update intermediate ref name state.
    ref_name = backup.get('reference') or ''
    # Update intermediate reference state.
    reference = bpy.data.objects.get(ref_name) if ref_name else None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if reference is not None and 'displayType' in backup:
        reference.display_type = backup['displayType']
    bpy.context.view_layer.update()


# Resolve either a live Blender Object or an object name string in the active scene.
def _resolve_object(item):
    """Resolve either a live Blender object or an object name in the active scene."""
    # Guard boundary conditions and branch on measured rig or mesh state.
    if isinstance(item, str):
        # Update intermediate obj state.
        obj = bpy.context.scene.objects.get(item)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if obj is None:
            raise ValueError(f"Object not found in active scene: {item}")
        # Return computed geometry, transform state, or diagnostic summary.
        return obj
    # Return computed geometry, transform state, or diagnostic summary.
    return item


# Stateless entry point for 3-tier adaptive humanoid pose alignment against a game reference mesh.
def align_to_reference(meshes, reference, rig=None, arm_templates=None, mode="auto", markers=None):
    """Align a rigged replacement model to a reference mesh without external workflow state.

    Parameters:
        meshes: Sequence of mesh objects or mesh names belonging to the replacement model.
        reference: Reference game mesh object or object name.
        rig: Optional armature object or name (inferred from mesh parents or armature modifiers if omitted).
        arm_templates: Optional list of bilateral 20-point arm templates (auto-synthesized if omitted).
        mode: "auto" for 3-tier Rig-First fitting, or "landmarks" when passing edited marker handles.
        markers: Optional dict mapping landmark label to Empty object (used when mode="landmarks").

    Returns:
        A summary dict containing alignment metrics, crossModelJointErrors, qualityIssues, and a backup snapshot.
    """
    # Update intermediate resolved meshes state.
    resolved_meshes = [_resolve_object(item) for item in meshes]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not resolved_meshes or any(obj.type != "MESH" for obj in resolved_meshes):
        raise ValueError("Provide one or more valid MESH objects to align")
    # Update intermediate ref obj state.
    ref_obj = _resolve_object(reference)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if ref_obj.type != "MESH":
        raise ValueError("Reference must be a valid MESH object")
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig is not None:
        # Update intermediate rig obj state.
        rig_obj = _resolve_object(rig)
    else:
        # Update intermediate candidate rigs state.
        candidate_rigs = set()
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for mesh_obj in resolved_meshes:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if mesh_obj.parent and mesh_obj.parent.type == "ARMATURE":
                candidate_rigs.add(mesh_obj.parent)
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for mod in mesh_obj.modifiers:
                # Guard boundary conditions and branch on measured rig or mesh state.
                if mod.type == "ARMATURE" and mod.object:
                    candidate_rigs.add(mod.object)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if len(candidate_rigs) != 1:
            raise ValueError("Specify rig explicitly when replacement meshes do not share one armature")
        # Update intermediate rig obj state.
        rig_obj = next(iter(candidate_rigs))
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig_obj.type != "ARMATURE":
        raise ValueError("Rig must be an ARMATURE object")

    # Capture a complete restorable snapshot before mutating pose or world transforms.
    backup = capture_alignment_backup(rig_obj, ref_obj)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mode == "landmarks":
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not markers:
            raise ValueError("Pass markers dict when mode='landmarks'")
        # Update intermediate summary state.
        summary = fit_landmarks(resolved_meshes, ref_obj, rig_obj, markers)
    else:
        # Update intermediate summary state.
        summary = apply_alignment(resolved_meshes, ref_obj, rig_obj, arm_templates)
    # Update intermediate summary state.
    summary = dict(summary)
    summary["reference"] = ref_obj.name
    summary["rig"] = rig_obj.name
    summary["meshes"] = [obj.name for obj in resolved_meshes]
    summary["backup"] = backup
    # Return computed geometry, transform state, or diagnostic summary.
    return summary


# Revert an armature and reference display state back to a snapshot captured by align_to_reference.
def revert_alignment(backup):
    """Restore an armature and reference display state from a backup returned by align_to_reference."""
    restore_alignment_backup(backup)
    # Return computed geometry, transform state, or diagnostic summary.
    return {"reverted": True, "rig": backup.get("rig")}

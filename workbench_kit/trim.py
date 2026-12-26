"""Copy only the MMD body geometry that belongs to the selected replacement."""

# Head-shell separation and neckline planning for body replacement meshes.
# Classifies welded material islands by head-bone weight influence while leaving originals untouched.
# Supports deferred neck cutting when continuous skin should be bisected after static baking.
# Provides stateless trim_replacement_body() returning fresh body copies and neck measurements.
# Optional helper: callers may trim selectively with custom bmesh edits for unusual outfits.


import json

import bmesh
import bpy
import numpy as np
from .view_utils import present_objects
from .neckline import connected_components, edge_graph, face_edges, measure_neckline, mesh_geometry


# Helper routine for islands.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def islands(welded_faces, materials):
    # Keep material boundaries for classification. Within one material, inspect
    # each welded shell separately even if PMX stored everything in one object.
    owners = {}
    # Compute intermediate geometry, transform, or weight state.
    adjacency = {i: set() for i in range(len(welded_faces))}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for i, vertices in enumerate(welded_faces):
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for edge in face_edges(vertices):
            # Compute intermediate geometry, transform, or weight state.
            first = owners.setdefault((materials[i], edge), i)
            # Guard boundary conditions and branch according to measured scene state.
            if first != i:
                adjacency[first].add(i)
                adjacency[i].add(first)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return connected_components(adjacency)


# Helper routine for head influences.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def head_influences(obj, rig, head):
    # Compute intermediate geometry, transform, or weight state.
    head_bones = {bone.name for bone in (head, *head.children_recursive)}
    # Compute intermediate geometry, transform, or weight state.
    deform_bones = {bone.name for bone in rig.pose.bones if bone.bone.use_deform}
    # Compute intermediate geometry, transform, or weight state.
    groups = {group.index: group.name in head_bones for group in obj.vertex_groups if group.name in deform_bones}
    # Compute intermediate geometry, transform, or weight state.
    weights = np.zeros(len(obj.data.vertices), dtype=np.float32)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for vertex in obj.data.vertices:
        # Compute intermediate geometry, transform, or weight state.
        total, head_total = 0.0, 0.0
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for link in vertex.groups:
            # Guard boundary conditions and branch according to measured scene state.
            if link.group in groups:
                total += link.weight
                if groups[link.group]:
                    head_total += link.weight
        # Guard boundary conditions and branch according to measured scene state.
        if total > 1e-5:
            # Compute intermediate geometry, transform, or weight state.
            weights[vertex.index] = head_total / total
    # Return computed geometry, metrics, or structured diagnostic payload.
    return weights


# Helper routine for body faces.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def body_faces(obj, rig, head, profile, *, defer_neck_cut=False):
    # Compute intermediate geometry, transform, or weight state.
    center, span, angles, heights, _ = profile
    # Compute intermediate geometry, transform, or weight state.
    points, _, welded, faces, materials = mesh_geometry(obj, span * .0001)
    # Compute intermediate geometry, transform, or weight state.
    weights = head_influences(obj, rig, head)
    # Compute intermediate geometry, transform, or weight state.
    welded_faces = [tuple(welded[list(face)]) for face in faces]
    # Compute intermediate geometry, transform, or weight state.
    centers = np.array([points[list(face)].mean(axis=0) for face in faces])
    # Guard boundary conditions and branch according to measured scene state.
    if not len(centers):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return set(), 0, 0
    # Compute intermediate geometry, transform, or weight state.
    theta = np.arctan2(centers[:, 1] - center[1], centers[:, 0] - center[0])
    # Compute intermediate geometry, transform, or weight state.
    levels = np.interp(theta, angles, heights, period=2 * np.pi)
    # Compute intermediate geometry, transform, or weight state.
    above = centers[:, 2] > levels
    # Compute intermediate geometry, transform, or weight state.
    remove = set()
    # Compute intermediate geometry, transform, or weight state.
    removed_shells, trimmed_faces = 0, 0
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for region in islands(welded_faces, materials):
        # Compute intermediate geometry, transform, or weight state.
        vertices = np.unique([vertex for i in region for vertex in faces[i]])
        # Compute intermediate geometry, transform, or weight state.
        influence = weights[vertices]
        # Guard boundary conditions and branch according to measured scene state.
        if np.mean(influence >= .7) >= .87:
            remove.update(region)
            removed_shells += 1
            continue
        # Compute intermediate geometry, transform, or weight state.
        edge_region = [i for i in region if above[i]]
        # Guard boundary conditions and branch according to measured scene state.
        if not edge_region:
            continue
        # A body shell that crosses the rim is eligible only if it has a clear
        # head-weighted section and a body section below it. Keep ambiguous
        # objects untouched by failing the whole operation before editing.
        # Non-head-weighted clothing collars rising above the cut plane stay intact with the body.
        if influence.max() < .5:
            continue
        # Guard against disconnected head-weighted floating islands wholly above the cut plane.
        if len(edge_region) == len(region):
            raise ValueError(f'Cannot assign geometry above the neckline on {obj.name} to the head or body')
        # Guard boundary conditions and branch according to measured scene state.
        if np.max(np.linalg.norm(centers[edge_region, :2] - center[:2], axis=1)) > span * 2.15:
            raise ValueError(f'The proposed neckline reaches outside the head and neck on {obj.name}')
        # Guard boundary conditions and branch according to measured scene state.
        if defer_neck_cut:
            # A triangle chosen by its centroid produces a jagged or broken
            # rim after the shoulder frame moves. Keep this continuous skin
            # shell until the baked mesh can be bisected through its faces.
            continue
        # Compute intermediate geometry, transform, or weight state.
        kept_region = set(region) - set(edge_region)
        # Compute intermediate geometry, transform, or weight state.
        cut_edges = ({edge for i in edge_region for edge in face_edges(welded_faces[i])} &
                     {edge for i in kept_region for edge in face_edges(welded_faces[i])})
        # Compute intermediate geometry, transform, or weight state.
        border = edge_graph(cut_edges)
        # Compute intermediate geometry, transform, or weight state.
        ends = sum(len(neighbors) == 1 for neighbors in border.values())
        # Guard boundary conditions and branch according to measured scene state.
        if (len(cut_edges) < 8 or ends not in (0, 2) or any(len(neighbors) > 2 for neighbors in border.values())
                or len(next(connected_components(border), [])) != len(border)):
            raise ValueError(f'The proposed cut has no continuous neck border on {obj.name}')
        remove.update(edge_region)
        trimmed_faces += len(edge_region)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return remove, removed_shells, trimmed_faces


# Helper routine for clean materials.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def clean_materials(obj):
    # Compute intermediate geometry, transform, or weight state.
    slots = obj.material_slots
    # Compute intermediate geometry, transform, or weight state.
    count = len(slots)
    # Guard boundary conditions and branch according to measured scene state.
    if not count or len({face.material_index for face in obj.data.polygons}) == count:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return 0
    # Compute intermediate geometry, transform, or weight state.
    before = [slots[face.material_index].material for face in obj.data.polygons]
    # Guard boundary conditions and branch according to measured scene state.
    if bpy.ops.object.material_slot_remove_unused() != {'FINISHED'}:
        raise RuntimeError('Could not compact the replacement material slots')
    # Compute intermediate geometry, transform, or weight state.
    after = [slots[face.material_index].material for face in obj.data.polygons]
    # Guard boundary conditions and branch according to measured scene state.
    if before != after:
        raise RuntimeError('Material slot cleanup changed the retained faces; the trim was cancelled')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return count - len(slots)


# Helper routine for trim copy.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def trim_copy(scene, meshes, draw_ib, plans):
    # Compute intermediate geometry, transform, or weight state.
    view = bpy.context.view_layer
    # Compute intermediate geometry, transform, or weight state.
    selection = list(bpy.context.selected_objects)
    # Compute intermediate geometry, transform, or weight state.
    active = view.objects.active
    # Compute intermediate geometry, transform, or weight state.
    visibility = [(obj, obj.hide_get(), obj.hide_render) for obj in meshes]
    # Compute intermediate geometry, transform, or weight state.
    created, copies = [], []
    # Compute intermediate geometry, transform, or weight state.
    removed_materials, removed_keys = 0, 0
    try:
        collection = bpy.data.collections.new(f'{draw_ib} - Replacement')
        created.append(collection)
        scene.collection.children.link(collection)
        for mesh, (remove, _, _) in zip(meshes, plans):
            if len(remove) == len(mesh.data.polygons):
                continue
            copy = mesh.copy()
            created.append(copy)
            copy.data = mesh.data.copy()
            created.append(copy.data)
            copy.name = f'{mesh.name} - Body {draw_ib}'
            collection.objects.link(copy)
            copy.hide_set(False)
            copy.hide_render = False
            if remove:
                for obj in bpy.context.selected_objects:
                    obj.select_set(False)
                copy.select_set(True)
                view.objects.active = copy
                bpy.ops.object.mode_set(mode='EDIT')
                try:
                    edit = bmesh.from_edit_mesh(copy.data)
                    edit.faces.ensure_lookup_table()
                    bmesh.ops.delete(edit, geom=[edit.faces[i] for i in sorted(remove)], context='FACES')
                    bmesh.update_edit_mesh(copy.data, loop_triangles=True, destructive=True)
                finally:
                    bpy.ops.object.mode_set(mode='OBJECT')
                if len(copy.data.polygons) != len(mesh.data.polygons) - len(remove):
                    raise RuntimeError('The trimmed copy does not contain the planned body faces')
                removed_materials += clean_materials(copy)
                if not (copy.parent and copy.parent.get('mmt_workbench_blender_rig')):
                    count = len(copy.data.shape_keys.key_blocks) if copy.data.shape_keys else 0
                    if bpy.ops.mimi.remove_mmd_invalid_shape_keys() != {'FINISHED'}:
                        raise RuntimeError('Could not check the surviving shape keys')
                    removed_keys += count - (len(copy.data.shape_keys.key_blocks) if copy.data.shape_keys else 0)
            copies.append(copy)
        if not copies:
            raise ValueError('The selection contains no verified replacement body mesh')
        for obj in meshes:
            obj.hide_set(True)
            obj.hide_render = True
        view.update()
        present_objects([obj.name for obj in copies])
        return copies, removed_materials, removed_keys
    except Exception:
        bpy.data.batch_remove(ids=created)
        for obj, hidden, render in visibility:
            obj.hide_set(hidden)
            obj.hide_render = render
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        for obj in selection:
            obj.select_set(True)
        view.objects.active = active
        raise


# Helper routine for trim replacement body.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def trim_replacement_body(meshes, references, rig=None, label="mod", defer_neck_cut=False):
    """Separate head-bound shells on a replacement copy and measure the reference neckline.

    Parameters:
        meshes: Replacement mesh objects or names attached to one armature.
        references: Original game reference mesh objects or names exposing an open neckline.
        rig: Optional armature object or name (inferred from mesh parents when omitted).
        label: Short collection/object suffix label (for example a DrawIB hash).
        defer_neck_cut: Keep continuous skin shells intact for cutting after static pose baking.

    Returns:
        Tuple (created_copies, summary_dict) including neckPlane and neckCenter measurements.
        Optional helper: for complex collars or fused heads, edit faces directly with bmesh instead.
    """
    scene = bpy.context.scene
    resolved_meshes = [scene.objects[m] if isinstance(m, str) else m for m in meshes]
    resolved_refs = [scene.objects[r] if isinstance(r, str) else r for r in references]
    if not resolved_meshes or any(obj is None or obj.type != "MESH" for obj in resolved_meshes):
        raise ValueError("Provide valid replacement MESH objects to trim")
    if not resolved_refs or any(obj is None or obj.type != "MESH" for obj in resolved_refs):
        raise ValueError("Provide valid reference MESH objects for neckline measurement")
    if rig is not None:
        rig_obj = scene.objects[rig] if isinstance(rig, str) else rig
    else:
        rigs = {obj.parent for obj in resolved_meshes if obj.parent and obj.parent.type == "ARMATURE"}
        if len(rigs) != 1:
            raise ValueError("Provide rig explicitly when replacement meshes do not share one parent armature")
        rig_obj = next(iter(rigs))
    # Ensure Blender is in Object Mode before duplicating and editing copies.
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    head, profile, measurement = measure_neckline(resolved_refs, rig_obj)
    plans = [body_faces(obj, rig_obj, head, profile, defer_neck_cut=defer_neck_cut) for obj in resolved_meshes]
    copies, removed_materials, removed_keys = trim_copy(scene, resolved_meshes, label, plans)
    summary = {
        "label": label,
        "meshes": [obj.name for obj in copies],
        "removedFaces": sum(len(remove) for remove, _, _ in plans),
        "removedHeadShells": sum(shells for _, shells, _ in plans),
        "necklineFaces": sum(faces for _, _, faces in plans),
        "deferredNeckCut": bool(defer_neck_cut),
        **measurement,
        "remainingFaces": sum(len(obj.data.polygons) for obj in copies),
        "removedMaterials": removed_materials,
        "removedShapeKeys": removed_keys,
    }
    return copies, summary

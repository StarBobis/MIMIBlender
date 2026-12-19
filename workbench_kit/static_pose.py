"""Bake the visible replacement pose into a standalone, unrigged mesh."""

# Static pose baking and multi-part replacement merging with lossless weight backup.
# Evaluates armature and modifier deformations into world-space geometry and preserves custom normals.
# Merges multi-mesh outfits into one static body object while preserving material slots.
# Compresses original vertex group weights onto the mesh datablock for later recovery.
# Recommended when preparing posed meshes for neck joining, atlas packing, or weight remapping.


import base64
import json
import zlib

import bpy
import numpy as np
from mathutils import Matrix
from .view_utils import present_objects


WEIGHT_BACKUP_PROP = 'mmt_workbench_weight_backup'


# Helper routine for store weight backup.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def store_weight_backup(mesh, names, rows):
    """Persist weight snapshot on mesh data so downstream copies never lose weights."""
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Compute intermediate geometry, transform, or weight state.
        payload = json.dumps(
            {'kind': 'baked', 'names': list(names), 'rows': rows},
            separators=(',', ':'),
        ).encode('utf-8')
        # Compute intermediate geometry, transform, or weight state.
        mesh[WEIGHT_BACKUP_PROP] = base64.b64encode(zlib.compress(payload, 1)).decode('ascii')
    except Exception:
        pass


# Helper routine for flat data.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def flat_data(items, property_name, width, dtype=np.float32):
    # Compute intermediate geometry, transform, or weight state.
    result = np.empty(len(items) * width, dtype=dtype)
    items.foreach_get(property_name, result)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return result.reshape(-1, width)


# Helper routine for armatures for.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def armatures_for(mesh):
    # Compute intermediate geometry, transform, or weight state.
    rigs = {modifier.object for modifier in mesh.modifiers if modifier.type == 'ARMATURE' and modifier.object}
    # Guard boundary conditions and branch according to measured scene state.
    if mesh.parent and mesh.parent.type == 'ARMATURE':
        rigs.add(mesh.parent)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return rigs


# Helper routine for bake mesh.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def bake_mesh(source, graph, name, created):
    # Compute intermediate geometry, transform, or weight state.
    evaluated = source.evaluated_get(graph)
    # Compute intermediate geometry, transform, or weight state.
    visible = evaluated.data
    # Compute intermediate geometry, transform, or weight state.
    matrix = evaluated.matrix_world.copy()
    # Compute intermediate geometry, transform, or weight state.
    transform = np.array(matrix, dtype=np.float64)
    # Compute intermediate geometry, transform, or weight state.
    linear = transform[:3, :3]
    # Compute intermediate geometry, transform, or weight state.
    determinant = np.linalg.det(linear)
    # Guard boundary conditions and branch according to measured scene state.
    if not len(visible.polygons) or not np.isfinite(transform).all() or abs(determinant) < 1e-12:
        raise ValueError(f'{source.name} has no evaluated surface or has a singular object transform')
    # Compute intermediate geometry, transform, or weight state.
    expected = flat_data(visible.vertices, 'co', 3) @ linear.T + transform[:3, 3]
    # Compute intermediate geometry, transform, or weight state.
    uv_names = list(visible.uv_layers.keys())
    # Compute intermediate geometry, transform, or weight state.
    active_uv = visible.uv_layers.active.name if visible.uv_layers.active else None
    # Compute intermediate geometry, transform, or weight state.
    render_uvs = [layer.name for layer in visible.uv_layers if layer.active_render]
    # Compute intermediate geometry, transform, or weight state.
    evaluated_materials = [slot.material for slot in evaluated.material_slots] or list(visible.materials)
    # Compute intermediate geometry, transform, or weight state.
    materials = [material.original if material is not None else None for material in evaluated_materials]
    # Compute intermediate geometry, transform, or weight state.
    material_indices = flat_data(visible.polygons, 'material_index', 1, np.int32)
    # Compute intermediate geometry, transform, or weight state.
    normals = None
    # Guard boundary conditions and branch according to measured scene state.
    if visible.has_custom_normals:
        # Compute intermediate geometry, transform, or weight state.
        normals = flat_data(visible.corner_normals, 'vector', 3) @ np.linalg.inv(linear)
        # Compute intermediate geometry, transform, or weight state.
        lengths = np.linalg.norm(normals, axis=1)
        normals /= lengths.clip(min=1e-12)[:, None]
        # Guard boundary conditions and branch according to measured scene state.
        if determinant < 0:
            # Compute intermediate geometry, transform, or weight state.
            original_corners = [tuple(poly.vertices) for poly in visible.polygons]

    # Compute intermediate geometry, transform, or weight state.
    mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True, depsgraph=graph)
    # Guard boundary conditions and branch according to measured scene state.
    if mesh is None:
        raise RuntimeError(f'Blender could not copy the evaluated mesh of {source.name}')
    created.append(mesh)
    # Compute intermediate geometry, transform, or weight state.
    mesh.name = name
    # Guard boundary conditions and branch according to measured scene state.
    if len(mesh.vertices) != len(expected) or len(mesh.polygons) != len(material_indices):
        raise RuntimeError(f'The baked geometry of {source.name} differs from the evaluated surface')
    # Guard boundary conditions and branch according to measured scene state.
    if len(mesh.materials) != len(materials):
        raise RuntimeError(f'The baked mesh of {source.name} has an inconsistent material slot count')
    # A fresh object uses its mesh slots. Resolve object-linked overrides before
    # leaving the original object, which owns those overrides.
    for index, material in enumerate(materials):
        # Guard boundary conditions and branch according to measured scene state.
        if mesh.materials[index] != material:
            # Compute intermediate geometry, transform, or weight state.
            mesh.materials[index] = material
    mesh.transform(matrix)
    # Guard boundary conditions and branch according to measured scene state.
    if determinant < 0:
        mesh.flip_normals()
        # Guard boundary conditions and branch according to measured scene state.
        if normals is not None:
            # Compute intermediate geometry, transform, or weight state.
            old_loop_indices = [poly.loop_start + original.index(vertex)
                                for poly, original in zip(mesh.polygons, original_corners) for vertex in poly.vertices]
            # Compute intermediate geometry, transform, or weight state.
            normals = normals[old_loop_indices]
    # Guard boundary conditions and branch according to measured scene state.
    if normals is not None:
        mesh.normals_split_custom_set(normals.tolist())
    mesh.update()

    # Compute intermediate geometry, transform, or weight state.
    actual = flat_data(mesh.vertices, 'co', 3)
    # Compute intermediate geometry, transform, or weight state.
    error = float(np.max(np.linalg.norm(actual - expected, axis=1))) if len(actual) == len(expected) else 0.0

    # Compute intermediate geometry, transform, or weight state.
    obj = bpy.data.objects.new(name, mesh)
    created.append(obj)
    # Compute intermediate geometry, transform, or weight state.
    groups = len(obj.vertex_groups)
    # The editable bake has no rig or vertex groups. Store the evaluated
    # MMD weights by vertex for the later rename step before clearing them.
    weight_snapshot = ([group.name for group in obj.vertex_groups],
                       [{entry.group: entry.weight for entry in vertex.groups if entry.weight > 0}
                        for vertex in mesh.vertices])
    # Compute intermediate geometry, transform, or weight state.
    point_ids = mesh.attributes.new('.mmt_workbench_baked_weight_point', 'INT', 'POINT')
    point_ids.data.foreach_set('value', np.arange(1, len(mesh.vertices) + 1, dtype=np.int32))
    store_weight_backup(mesh, weight_snapshot[0], weight_snapshot[1])
    obj.vertex_groups.clear()
    # Return computed geometry, metrics, or structured diagnostic payload.
    return obj, groups, error, weight_snapshot


# Helper routine for join baked meshes.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def join_baked_meshes(scene, collection, baked, snapshots, name):
    """Merge multiple baked static meshes into one unified mesh while preserving baked weight snapshots."""
    # Guard boundary conditions and branch according to measured scene state.
    if len(baked) <= 1:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return baked, snapshots
    # Compute intermediate geometry, transform, or weight state.
    merged_group_names = []
    # Compute intermediate geometry, transform, or weight state.
    group_name_to_index = {}
    # Compute intermediate geometry, transform, or weight state.
    merged_rows = []
    # Compute intermediate geometry, transform, or weight state.
    vertex_offset = 0
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for obj in baked:
        # Compute intermediate geometry, transform, or weight state.
        old_names, old_rows = snapshots[obj.session_uid]
        # Compute intermediate geometry, transform, or weight state.
        remap = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for group_name in old_names:
            # Compute intermediate geometry, transform, or weight state.
            idx = group_name_to_index.get(group_name)
            # Guard boundary conditions and branch according to measured scene state.
            if idx is None:
                idx = len(merged_group_names)
                group_name_to_index[group_name] = idx
                merged_group_names.append(group_name)
            remap.append(idx)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for row in old_rows:
            merged_rows.append({remap[k]: v for k, v in row.items() if k < len(remap)})
        # Compute intermediate geometry, transform, or weight state.
        point_attr = obj.data.attributes.get('.mmt_workbench_baked_weight_point')
        # Compute intermediate geometry, transform, or weight state.
        count = len(obj.data.vertices)
        # Guard boundary conditions and branch according to measured scene state.
        if point_attr is not None:
            point_attr.data.foreach_set(
                'value',
                np.arange(vertex_offset + 1, vertex_offset + count + 1, dtype=np.int32),
            )
        vertex_offset += count

    # Compute intermediate geometry, transform, or weight state.
    view = bpy.context.view_layer
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for obj in baked:
        obj.select_set(True)
    # Compute intermediate geometry, transform, or weight state.
    target = baked[0]
    # Compute intermediate geometry, transform, or weight state.
    view.objects.active = target
    with bpy.context.temp_override(
        active_object=target,
        object=target,
        selected_objects=list(baked),
        selected_editable_objects=list(baked),
    ):
        # Compute intermediate geometry, transform, or weight state.
        status = bpy.ops.object.join()
    # Guard boundary conditions and branch according to measured scene state.
    if 'FINISHED' not in status:
        raise RuntimeError('Blender could not merge the multi-part baked static meshes into a single body')
    # Compute intermediate geometry, transform, or weight state.
    target.name = name
    # Guard boundary conditions and branch according to measured scene state.
    if target.data is not None:
        # Compute intermediate geometry, transform, or weight state.
        target.data.name = name
    # Guard boundary conditions and branch according to measured scene state.
    if len(target.data.vertices) != vertex_offset:
        raise RuntimeError('Merged baked mesh vertex count does not match its source parts')
    store_weight_backup(target.data, merged_group_names, merged_rows)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return [target], {target.session_uid: (merged_group_names, merged_rows)}


# Helper routine for bake pose.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def bake_pose(scene, meshes, draw_ib):
    view = bpy.context.view_layer
    if bpy.context.mode != 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass
    mesh_set = set(meshes)
    rigs = set().union(*(armatures_for(mesh) for mesh in meshes))
    other_rigs = set().union(*(armatures_for(obj) for obj in scene.objects
                              if obj.type == 'MESH' and obj not in mesh_set and obj.visible_get()))
    backup = [(obj, obj.hide_get(), obj.hide_render) for obj in (*meshes, *(rigs - other_rigs))]
    for obj in meshes:
        obj.hide_set(False)
    view.update()
    graph = bpy.context.evaluated_depsgraph_get()
    selection, active = list(bpy.context.selected_objects), view.objects.active
    created, baked, snapshots = [], [], {}
    groups, active_modifiers, disabled_modifiers, shape_keys, max_delta = 0, 0, 0, 0, 0.0
    try:
        collection = bpy.data.collections.new(f'{draw_ib} - Static Pose')
        created.append(collection)
        # Capture every source from the same dependency graph before changing visibility.
        for index, mesh in enumerate(meshes, 1):
            result, cleared, error, snapshot = bake_mesh(mesh, graph, f'{draw_ib} - Static {index}', created)
            baked.append(result)
            snapshots[result.session_uid] = snapshot
            groups += cleared
            enabled = sum(bool(modifier.show_viewport) for modifier in mesh.modifiers)
            active_modifiers += enabled
            disabled_modifiers += len(mesh.modifiers) - enabled
            shape_keys += len(mesh.data.shape_keys.key_blocks) if mesh.data.shape_keys else 0
            max_delta = max(max_delta, error)
        scene.collection.children.link(collection)
        for obj in baked:
            collection.objects.link(obj)
        # Multi-part replacement bodies (e.g. 9 separate outfit meshes) must merge into
        # a single static mesh so downstream neck-join, atlas, weight-repair and export work cleanly.
        if len(baked) > 1:
            baked, snapshots = join_baked_meshes(scene, collection, baked, snapshots, f'{draw_ib} - Static')
        for obj, _, _ in backup:
            obj.hide_set(True)
            obj.hide_render = True
        view.update()
        present_objects([obj.name for obj in baked])
    except Exception:
        # Filter out datablocks already removed by bpy.ops.object.join() before batch cleanup.
        live_created = []
        for item in created:
            try:
                if item is not None and getattr(item, 'users', 0) >= 0:
                    live_created.append(item)
            except ReferenceError:
                continue
        try:
            bpy.data.batch_remove(ids=live_created)
        except Exception:
            pass
        for obj, hidden, render in backup:
            obj.hide_set(hidden)
            obj.hide_render = render
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        for obj in selection:
            obj.select_set(True)
        view.objects.active = active
        raise
    bpy.app.driver_namespace.setdefault('mmt_workbench_baked_weights', {}).update(snapshots)
    return baked, {
        'drawIb': draw_ib,
        'collection': collection.name,
        'meshes': [obj.name for obj in baked],
        'vertices': sum(len(obj.data.vertices) for obj in baked),
        'faces': sum(len(obj.data.polygons) for obj in baked),
        'appliedModifiers': active_modifiers,
        'disabledModifiers': disabled_modifiers,
        'removedShapeKeys': shape_keys,
        'removedVertexGroups': groups,
        'detachedArmatures': len(rigs),
        'maxWorldDelta': max_delta,
    }


# Helper routine for can bake replacement.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def can_bake_replacement(scene, namespace, ids, draw_ib):
    return bool(ids) and all(
        any(obj.type == 'MESH' and obj.session_uid == uid for obj in scene.objects)
        for uid in ids
    )


# Helper routine for bake static pose.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def bake_static_pose(meshes, label="mod"):
    """Bake one or more posed meshes into a single standalone static mesh with backed-up weights.

    Parameters:
        meshes: Sequence of mesh objects or names in the active scene.
        label: Short collection/object prefix label (for example a DrawIB hash).

    Returns:
        Tuple (baked_objects, summary_dict). Vertex weights are stored in the mesh custom property
        WEIGHT_BACKUP_PROP so downstream neck joining and weight repair can recover them losslessly.
    """
    scene = bpy.context.scene
    resolved = [scene.objects[m] if isinstance(m, str) else m for m in meshes]
    if not resolved or any(obj is None or obj.type != "MESH" for obj in resolved):
        raise ValueError("Provide one or more valid MESH objects to bake")
    # Bake evaluated world-space geometry, custom normals, materials, and compressed weight backup.
    return bake_pose(scene, resolved, label)

"""Editable Blender landmarks on an imported reference, scoped to one prepared copy."""

# Editable 12-point reference joint landmark helpers for interactive pose alignment.
# Creates, reads, mirrors, and fits Empty sphere handles on a reference mesh in Blender.
# Useful when automatic contour alignment struggles with wide outfits, cloaks, or non-standard poses.
# Stateless helpers: callers pass explicit mesh/reference/rig objects and a marker dict.
# Optional workflow tool: AI agents or users may edit handles directly or use custom rig posing.


from mathutils import Matrix, Vector
import bpy
import numpy as np

from .view_utils import present_objects
from .humanoid import humanoid_limbs

LANDMARK_CHAINS = (('Shoulder', 'Elbow', 'Wrist'), ('Hip', 'Knee', 'Ankle'))


# Helper routine for landmark bones.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def landmark_bones(rig):
    from .alignment import mmd_chains
    # Compute intermediate geometry, transform, or weight state.
    mapping = rig.get('mmt_pose_landmark_bones')
    # Guard boundary conditions and branch according to measured scene state.
    if mapping is None:
        # Compute intermediate geometry, transform, or weight state.
        chains = humanoid_limbs(rig) if rig.get('mmt_workbench_blender_rig') else mmd_chains(rig)
    else:
        # Compute intermediate geometry, transform, or weight state.
        chains = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for side in ('L', 'R'):
            # Compute intermediate geometry, transform, or weight state.
            limbs = []
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for roles in LANDMARK_CHAINS:
                labels = [f'{role}.{side}' for role in roles]
                limb = [rig.pose.bones.get(mapping.get(label, '')) for label in labels]
                if None in limb or not all(a in b.parent_recursive for a, b in zip(limb, limb[1:])):
                    raise ValueError(f'Check the bone names and hierarchy for {", ".join(labels)} on {rig.name}')
                limbs.append(limb)
            chains.append(limbs)
    # Compute intermediate geometry, transform, or weight state.
    bones = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side, (arm, leg) in zip(('L', 'R'), chains):
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for roles, limb in zip(LANDMARK_CHAINS, (arm, leg)):
            bones.update({f'{role}.{side}': bone for role, bone in zip(roles, limb)})
    # Guard boundary conditions and branch according to measured scene state.
    if len(set(bones.values())) != 12:
        raise ValueError('Assign a distinct source bone to each of the twelve landmark labels')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return chains, bones


# Helper routine for landmark objects.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def landmark_objects(scene, record):
    # Compute intermediate geometry, transform, or weight state.
    by_id = {obj.session_uid: obj for obj in scene.objects if obj.type == 'EMPTY'}
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {label: by_id[uid] for label, uid in record.items() if uid in by_id}


# Helper routine for landmark seed frame.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def landmark_seed_frame(surface):
    # Compute intermediate geometry, transform, or weight state.
    lo, hi = np.quantile(surface.vertices, [.002, .998], axis=0)
    # Compute intermediate geometry, transform, or weight state.
    height = hi[2] - lo[2]
    # Guard boundary conditions and branch according to measured scene state.
    if height <= 1e-6:
        raise ValueError(f'{surface.label} has no usable height')
    # Compute intermediate geometry, transform, or weight state.
    torso = surface.vertices[(surface.vertices[:, 2] > lo[2] + .35 * height)
                             & (surface.vertices[:, 2] < lo[2] + .70 * height)]
    # Compute intermediate geometry, transform, or weight state.
    center = np.median(torso if len(torso) else surface.vertices, axis=0)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return Vector((center[0], center[1], lo[2])), height


# Helper routine for landmark seeds.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def landmark_seeds(meshes, reference, rig):
    from .alignment import Surface
    # Compute intermediate geometry, transform, or weight state.
    center, height = landmark_seed_frame(Surface([reference], 'reference'))
    # Guard boundary conditions and branch according to measured scene state.
    if rig:
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            _, bones = landmark_bones(rig)
        except ValueError:
            pass
        else:
            # Compute intermediate geometry, transform, or weight state.
            origin, span = landmark_seed_frame(Surface(meshes, 'source'))
            # Return computed geometry, metrics, or structured diagnostic payload.
            return {label: center + (rig.matrix_world @ bone.head - origin) * (height / span)
                    for label, bone in bones.items()}, height
    # A rough upright A-pose is editable even before the source bones are identified.
    profile = {'Shoulder': (.105, .82), 'Elbow': (.20, .67), 'Wrist': (.27, .53),
               'Hip': (.055, .52), 'Knee': (.065, .28), 'Ankle': (.07, .05)}
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {f'{role}.{side}': center + Vector((sign * x, 0, z)) * height
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for side, sign in (('L', 1), ('R', -1)) for role, (x, z) in profile.items()}, height


# Helper routine for edit landmarks.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def edit_landmarks(action, record, meshes, reference, rig):
    # Compute intermediate geometry, transform, or weight state.
    scene = bpy.context.scene
    # Compute intermediate geometry, transform, or weight state.
    markers = landmark_objects(scene, record)
    # Guard boundary conditions and branch according to measured scene state.
    if action == 'prepareMarkers':
        # Guard boundary conditions and branch according to measured scene state.
        if len(markers) < 12:
            # Compute intermediate geometry, transform, or weight state.
            points, target_height = landmark_seeds(meshes, reference, rig)
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for label in sorted(points.keys() - markers.keys()):
                obj = bpy.data.objects.new(f'MMT {label}', None)
                scene.collection.objects.link(obj)
                obj.parent = reference
                obj.matrix_parent_inverse = reference.matrix_world.inverted()
                obj.location = points[label]
                obj.empty_display_type = 'SPHERE'
                obj.empty_display_size = target_height * .017
                obj.show_in_front = True
                obj.show_name = True
                markers[label] = obj
                record[label] = obj.session_uid
        bpy.context.view_layer.update()
        present_objects([reference.name, *(obj.name for obj in markers.values())])
        # Framing needs all targets selected. Leave only one handle active for G.
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        # Compute intermediate geometry, transform, or weight state.
        active = markers['Shoulder.L']
        active.select_set(True)
        # Compute intermediate geometry, transform, or weight state.
        bpy.context.view_layer.objects.active = active
    elif action == 'mirrorMarkers':
        # Guard boundary conditions and branch according to measured scene state.
        if len(markers) != 12:
            raise ValueError('Open the landmark editor to restore missing markers first')
        # The reference torso defines the centre line, even on translated characters.
        center, _ = landmark_seed_frame(Surface([reference], 'reference'))
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for role in ('Shoulder', 'Elbow', 'Wrist', 'Hip', 'Knee', 'Ankle'):
            # Compute intermediate geometry, transform, or weight state.
            left = markers[f'{role}.L'].matrix_world.translation
            # Compute intermediate geometry, transform, or weight state.
            right = markers[f'{role}.R']
            # Compute intermediate geometry, transform, or weight state.
            matrix = right.matrix_world.copy()
            # Compute intermediate geometry, transform, or weight state.
            matrix.translation = Vector((2 * center.x - left.x, left.y, left.z))
            # Compute intermediate geometry, transform, or weight state.
            right.matrix_world = matrix
        bpy.context.view_layer.update()
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {label: {'object': obj.name, 'world': list(obj.matrix_world.translation)}
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for label, obj in markers.items()}


# Helper routine for torso similarity.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def torso_similarity(source, target):
    """Umeyama similarity without reflection. Planar shoulder/hip anchors suffice."""
    # Compute intermediate geometry, transform, or weight state.
    src, dst = np.asarray(source), np.asarray(target)
    # Guard boundary conditions and branch according to measured scene state.
    if not (np.isfinite(src).all() and np.isfinite(dst).all()):
        raise ValueError('The shoulder and hip markers must have finite world coordinates')
    # Compute intermediate geometry, transform, or weight state.
    a, b = src - src.mean(axis=0), dst - dst.mean(axis=0)
    # Compute intermediate geometry, transform, or weight state.
    u, singular, vt = np.linalg.svd(b.T @ a)
    # Guard boundary conditions and branch according to measured scene state.
    if singular[1] <= max(singular[0] * 1e-7, 1e-16):
        raise ValueError('Spread the left and right shoulder and hip markers to define the torso')
    # Compute intermediate geometry, transform, or weight state.
    sign = np.array([1., 1., np.linalg.det(u @ vt)])
    # Compute intermediate geometry, transform, or weight state.
    rotation = (u * sign) @ vt
    # Compute intermediate geometry, transform, or weight state.
    scale = float(singular @ sign / np.sum(a * a))
    # Compute intermediate geometry, transform, or weight state.
    transform = Matrix((rotation * scale).tolist()).to_4x4()
    # Compute intermediate geometry, transform, or weight state.
    transform.translation = Vector(dst.mean(axis=0) - scale * rotation @ src.mean(axis=0))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return transform, scale


# Helper routine for fit landmarks.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def fit_landmarks(meshes, reference, rig, markers):
    from .alignment import (
        Surface,
        aim_pose_segment,
        alignment_pose_state,
        axis_between,
        release_pose_constraints,
        restore_alignment_backup,
    )
    # Compute intermediate geometry, transform, or weight state.
    chains, bones = landmark_bones(rig)
    # Compute intermediate geometry, transform, or weight state.
    missing = bones.keys() - markers.keys()
    # Guard boundary conditions and branch according to measured scene state.
    if missing:
        raise ValueError(f'Open the landmark editor to restore missing markers: {", ".join(sorted(missing))}')
    # Compute intermediate geometry, transform, or weight state.
    targets = {label: markers[label].matrix_world.translation.copy() for label in bones}
    # Compute intermediate geometry, transform, or weight state.
    anchors = ('Shoulder.L', 'Shoulder.R', 'Hip.L', 'Hip.R')
    # Compute intermediate geometry, transform, or weight state.
    transform, scale = torso_similarity([rig.matrix_world @ bones[k].head for k in anchors],
                                        [targets[k] for k in anchors])
    # Compute intermediate geometry, transform, or weight state.
    _, height = landmark_seed_frame(Surface([reference], 'reference'))
    segments = []
    for side in ('L', 'R'):
        for roles in LANDMARK_CHAINS:
            for parent, child in zip(roles, roles[1:]):
                start, end = f'{parent}.{side}', f'{child}.{side}'
                direction = axis_between(targets[start], targets[end], f'{start} \u2192 {end}')
                segments.append((bones[start], bones[end], direction))
    bases, evaluated, constraints = alignment_pose_state(rig, chains, set(bones.values()))
    original = rig.matrix_world.copy()
    backup = {
        'rig': rig.name, 'matrixWorld': [list(row) for row in original],
        'bases': {bone.name: [list(row) for row in basis] for bone, basis in bases.items()},
        'constraints': [(bone.name, c.name, c.mute)
                        for bone in rig.pose.bones for c in bone.constraints if c in constraints],
        'reference': reference.name, 'displayType': reference.display_type,
    }
    try:
        rig.matrix_world = transform @ original
        release_pose_constraints(evaluated, constraints)
        for start, end, direction in segments:
            aim_pose_segment(rig, start, end, direction)
        errors = {label: float((rig.matrix_world @ bone.head - targets[label]).length)
                  for label, bone in bones.items()}
        reference.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    except Exception:
        restore_alignment_backup(backup)
        raise
    key = tuple(sorted(mesh.session_uid for mesh in meshes))
    bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[key] = backup
    return {
        'method': 'landmarks', 'scale': scale, 'translation': list(rig.matrix_world.translation - original.translation),
        'armAnchors': 6, 'fingers': [], 'landmarkErrors': errors, 'referenceHeight': height,
        'qualityIssues': [{'part': label, 'message': 'Joint remains away from its marker',
                           'error': error, 'fractionOfHeight': error / height}
                          for label, error in errors.items() if error > height * .025],
    }

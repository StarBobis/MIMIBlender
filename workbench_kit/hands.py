"""Locate upper-body landmarks using skin-weight overlap and bilateral rig templates."""

# Upper-body and bilateral ten-finger pose estimation helpers.
# Inspects reference mesh vertex weight overlap to locate finger chains and palm orientation.
# Fits source rig finger bones toward measured reference chains while recording per-finger errors.
# Non-fatal finger warnings are returned as structured data so callers can inspect or refine locally.
# Optional convenience helper: callers may adjust fingers manually or with custom scripts.


import bpy
import numpy as np
from mathutils import Matrix, Vector

from .humanoid import humanoid_fingers, humanoid_hand_side


DIGITS = ('thumb', 'index', 'middle', 'ring', 'little')


# Helper routine for weighted mesh.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def weighted_mesh(obj, groups=None, evaluated=False, group_count=None):
    # Armature and shape-key evaluation preserve the source vertex order;
    # topology-changing modifiers use evaluated.to_mesh() so interpolated weights stay aligned.
    if groups is None:
        # Compute intermediate geometry, transform, or weight state.
        groups = {group.index: group.index for group in obj.vertex_groups}
    # Compute intermediate geometry, transform, or weight state.
    count = group_count if group_count is not None else len(groups)
    # Guard boundary conditions and branch according to measured scene state.
    if evaluated:
        # Compute intermediate geometry, transform, or weight state.
        mesh_obj = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        # Compute intermediate geometry, transform, or weight state.
        mesh = mesh_obj.to_mesh()
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get('co', coords)
            # Compute intermediate geometry, transform, or weight state.
            matrix = np.asarray(mesh_obj.matrix_world)
            # Compute intermediate geometry, transform, or weight state.
            points = coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
            # Compute intermediate geometry, transform, or weight state.
            weights = np.zeros((len(points), count), dtype=np.float32)
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for vertex in mesh.vertices:
                for group in vertex.groups:
                    column = groups.get(group.group)
                    if column is not None:
                        weights[vertex.index, column] = group.weight
        finally:
            mesh_obj.to_mesh_clear()
    else:
        # Compute intermediate geometry, transform, or weight state.
        mesh = obj.data
        # Compute intermediate geometry, transform, or weight state.
        coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
        mesh.vertices.foreach_get('co', coords)
        # Compute intermediate geometry, transform, or weight state.
        matrix = np.asarray(obj.matrix_world)
        # Compute intermediate geometry, transform, or weight state.
        points = coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
        # Compute intermediate geometry, transform, or weight state.
        weights = np.zeros((len(points), count), dtype=np.float32)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for vertex in mesh.vertices:
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for group in vertex.groups:
                column = groups.get(group.group)
                if column is not None:
                    weights[vertex.index, column] = group.weight
    # Guard boundary conditions and branch according to measured scene state.
    if not np.isfinite(points).all() or not np.isfinite(weights).all():
        raise ValueError('Non-finite hand geometry or skin weights')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return points, weights


# Helper routine for weighted joint.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def weighted_joint(points, first, second):
    # Compute intermediate geometry, transform, or weight state.
    weights = first * second
    # Guard boundary conditions and branch according to measured scene state.
    if weights.sum() < 0.1:
        raise ValueError('A finger has no usable joint weights')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return np.average(points, axis=0, weights=weights)


# Helper routine for finger tip.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def finger_tip(points, weights, origin, axis):
    # Compute intermediate geometry, transform, or weight state.
    vertices = points[weights > 0.45]
    # Guard boundary conditions and branch according to measured scene state.
    if len(vertices) < 6 or np.linalg.norm(axis) < 1e-6:
        raise ValueError('A finger has no measurable tip')
    # Compute intermediate geometry, transform, or weight state.
    projection = (vertices - origin) @ (axis / np.linalg.norm(axis))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return vertices[projection >= np.quantile(projection, 0.94)].mean(axis=0)


# Helper routine for reference digit chains.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def reference_digit_chains(points, weights, *, group_indices=False):
    # Remove duplicated UV-seam vertices before comparing influence magnitudes.
    unique = np.unique(np.round(points, 5), return_index=True, axis=0)[1]
    # Compute intermediate geometry, transform, or weight state.
    points, weights = points[unique], weights[unique]
    # Compute intermediate geometry, transform, or weight state.
    mass = weights.sum(axis=0)
    # Compute intermediate geometry, transform, or weight state.
    centroids = weights.T @ points / mass.clip(1e-6)[:, None]
    # Compute intermediate geometry, transform, or weight state.
    overlap = weights.T @ weights / np.sqrt(mass[:, None] * mass).clip(1e-6)
    np.fill_diagonal(overlap, 0)
    # Compute intermediate geometry, transform, or weight state.
    low, high = np.quantile(points[:, 0], [0.001, 0.999])
    # Compute intermediate geometry, transform, or weight state.
    middle, radius = (high + low) / 2, (high - low) / 2
    # Compute intermediate geometry, transform, or weight state.
    floor, top = np.quantile(points[:, 2], [0.002, 0.997])
    # Compute intermediate geometry, transform, or weight state.
    result = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in (-1, 1):
        # Compute intermediate geometry, transform, or weight state.
        outward = side * (centroids[:, 0] - middle)
        # Compute intermediate geometry, transform, or weight state.
        distal = np.flatnonzero((outward > radius * 0.71) & (centroids[:, 2] > floor + 0.48 * (top - floor))
                                & (mass >= 5))
        # Compute intermediate geometry, transform, or weight state.
        chains = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for last in distal:
            # Compute intermediate geometry, transform, or weight state.
            parents = np.flatnonzero(overlap[last] >= .08)
            # Guard boundary conditions and branch according to measured scene state.
            if len(parents) != 1 or mass[parents[0]] < 5:
                continue
            # Compute intermediate geometry, transform, or weight state.
            mid = parents[0]
            # Compute intermediate geometry, transform, or weight state.
            parents = np.flatnonzero((overlap[mid] >= .08) & (np.arange(len(mass)) != last))
            # Guard boundary conditions and branch according to measured scene state.
            if len(parents) != 1 or mass[parents[0]] < 5:
                continue
            # Compute intermediate geometry, transform, or weight state.
            root = parents[0]
            # Guard boundary conditions and branch according to measured scene state.
            if outward[root] < radius * 0.72 or not outward[root] < outward[mid] < outward[last]:
                continue
            # Compute intermediate geometry, transform, or weight state.
            first = weighted_joint(points, weights[:, root], weights[:, mid])
            # Compute intermediate geometry, transform, or weight state.
            second = weighted_joint(points, weights[:, mid], weights[:, last])
            # Compute intermediate geometry, transform, or weight state.
            tip = finger_tip(points, weights[:, last], second, centroids[last] - second)
            # Guard boundary conditions and branch according to measured scene state.
            if not radius * .015 < np.linalg.norm(tip - second) < radius * .10:
                continue
            chains.append(((root, mid, last), np.array([first, second, tip])))
        # Compute intermediate geometry, transform, or weight state.
        unique_groups = len({index for group, _ in chains for index in group})
        # Guard boundary conditions and branch according to measured scene state.
        if len(chains) != 5 or unique_groups != 15:
            # Compute intermediate geometry, transform, or weight state.
            label = 'left' if side > 0 else 'right'
            raise ValueError(
                f'The reference does not contain five distinct weighted finger chains on each hand '
                f'({label} hand: found {len(chains)} chains, {unique_groups} groups)'
            )
        # The thumb has the shortest lateral reach. The remaining tips run from
        # the thumb side of the palm to the opposite side along its depth axis.
        thumb = min(chains, key=lambda chain: side * chain[1][-1, 0])
        # Compute intermediate geometry, transform, or weight state.
        fingers = [chain for chain in chains if chain is not thumb]
        # Compute intermediate geometry, transform, or weight state.
        direction = np.sign(sum(chain[1][-1, 1] - thumb[1][-1, 1] for chain in fingers))
        fingers.sort(key=lambda chain: direction * (chain[1][-1, 1] - thumb[1][-1, 1]))
        # Guard boundary conditions and branch according to measured scene state.
        if direction == 0 or direction * (fingers[0][1][-1, 1] - thumb[1][-1, 1]) < radius * .025:
            raise ValueError('Cannot distinguish the thumb and the first finger reliably')
        result.append([groups if group_indices else landmarks for groups, landmarks in [thumb, *fingers]])
    # Return computed geometry, metrics, or structured diagnostic payload.
    return np.array(result)


# Helper routine for fit arm templates.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def fit_arm_templates(templates, digits, span):
    # Compute intermediate geometry, transform, or weight state.
    measured = digits[:, :, :2].reshape(-1, 3)
    # Compute intermediate geometry, transform, or weight state.
    centered = measured - measured.mean(axis=0)
    # Compute intermediate geometry, transform, or weight state.
    candidates = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for arms in templates:
        # Compute intermediate geometry, transform, or weight state.
        arms = np.asarray(arms)
        # Guard boundary conditions and branch according to measured scene state.
        if arms.shape != (2, 20, 3) or not np.isfinite(arms).all():
            continue
        # Compute intermediate geometry, transform, or weight state.
        arms = arms[np.argsort(arms[:, 2, 0])]
        # Compute intermediate geometry, transform, or weight state.
        joints = arms[:, 3:18].reshape(2, 5, 3, 3)
        # Compute intermediate geometry, transform, or weight state.
        anchors = joints[:, :, 1:].reshape(-1, 3)
        # Compute intermediate geometry, transform, or weight state.
        source = anchors - anchors.mean(axis=0)
        # Compute intermediate geometry, transform, or weight state.
        variance = np.square(source).sum()
        # Guard boundary conditions and branch according to measured scene state.
        if variance < 1e-8:
            continue
        # Compute intermediate geometry, transform, or weight state.
        u, singular, vh = np.linalg.svd(source.T @ centered)
        # Compute intermediate geometry, transform, or weight state.
        rotation = u @ vh
        # Guard boundary conditions and branch according to measured scene state.
        if np.linalg.det(rotation) < 0 or np.trace(rotation) < 2.6:
            continue
        # Compute intermediate geometry, transform, or weight state.
        scale = singular.sum() / variance
        # Compute intermediate geometry, transform, or weight state.
        translation = measured.mean(axis=0) - anchors.mean(axis=0) @ rotation * scale
        # Compute intermediate geometry, transform, or weight state.
        error = np.linalg.norm(anchors @ rotation * scale + translation - measured, axis=1)
        # Compute intermediate geometry, transform, or weight state.
        rms = np.sqrt(np.mean(error ** 2))
        # Guard boundary conditions and branch according to measured scene state.
        if max(error) > span * .006 or rms > span * .0035:
            continue
        # Compute intermediate geometry, transform, or weight state.
        fitted = arms @ rotation * scale + translation
        candidates.append((rms, fitted))
    # Guard boundary conditions and branch according to measured scene state.
    if not candidates:
        raise ValueError('The measured fingers do not certify shoulder, elbow and wrist targets in the skeleton pack')
    # Compute intermediate geometry, transform, or weight state.
    best = min(score for score, _ in candidates)
    # Compute intermediate geometry, transform, or weight state.
    matches = np.array([fit for score, fit in candidates if score <= best + span * .0006])
    # Compute intermediate geometry, transform, or weight state.
    fit = np.median(matches, axis=0)
    # Compute intermediate geometry, transform, or weight state.
    anchors = [0, 1, 2, 18, 19]
    # Guard boundary conditions and branch according to measured scene state.
    if np.max(np.linalg.norm(matches[:, :, anchors] - fit[:, anchors], axis=-1)) > span * .014:
        raise ValueError('Several skeleton templates agree at the fingers but disagree at the shoulders, elbows, or neck')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return (fit[:, :3], fit[:, 3:18].reshape(2, 5, 3, 3)[:, :, :1], float(best),
            fit[:, 18], fit[:, 19].mean(axis=0))


# Helper routine for mmd side.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def mmd_side(hand):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return hand.name[-1:] if hand.name.endswith(('.L', '.R')) else 'L' if hand.name.startswith('\u5de6') else 'R'


# Helper routine for mmd fingers.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def mmd_fingers(arm):
    # Compute intermediate geometry, transform, or weight state.
    hand = arm[-1]
    # Compute intermediate geometry, transform, or weight state.
    side = mmd_side(hand)
    # Compute intermediate geometry, transform, or weight state.
    prefix = '\u5de6' if side == 'L' else '\u53f3'
    # Compute intermediate geometry, transform, or weight state.
    bones = hand.id_data.pose.bones
    # Compute intermediate geometry, transform, or weight state.
    digits = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for name, numbers in (('\u89aa\u6307', '\uff10\uff11\uff12'), ('\u4eba\u6307', '\uff11\uff12\uff13'), ('\u4e2d\u6307', '\uff11\uff12\uff13'), ('\u85ac\u6307', '\uff11\uff12\uff13'), ('\u5c0f\u6307', '\uff11\uff12\uff13')):
        # Compute intermediate geometry, transform, or weight state.
        chain = []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for number in numbers:
            names = (f'{name}{number}.{side}', f'{prefix}{name}{number}',
                     f'{name}{int(number)}.{side}', f'{prefix}{name}{int(number)}')
            bone = next((bones.get(key) for key in names if bones.get(key) is not None), None)
            if bone is None or (chain[-1] if chain else hand) not in bone.parent_recursive:
                raise ValueError(f'The prepared MMD rig is missing a usable finger bone: {names[0]}')
            chain.append(bone)
        digits.append(chain)
    return digits


# Helper routine for hand side.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def hand_side(hand):
    return humanoid_hand_side(hand) if hand.id_data.get('mmt_workbench_blender_rig') else mmd_side(hand)


# Helper routine for hand fingers.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def hand_fingers(arm):
    hand = arm[-1]
    return humanoid_fingers(hand) if hand.id_data.get('mmt_workbench_blender_rig') else mmd_fingers(arm)


# Helper routine for palm frame.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def palm_frame(wrist, roots):
    forward = (roots[2] - wrist).normalized()
    across = roots[4] - roots[1]
    normal = forward.cross(across).normalized()
    if normal.length < .9:
        raise ValueError('The palm landmarks do not define a rotation')
    return Matrix((forward, normal.cross(forward), normal)).transposed()


# Helper routine for set world bone.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def set_world_bone(bone, original, start, end, target_start, target_end, world_inverse):
    before, after = end - start, target_end - target_start
    if min(before.length, after.length) < 1e-5 or not .45 < after.length / before.length < 1.8:
        raise ValueError(f'The proportions at {bone.name} cannot be fitted safely')
    axis = before.normalized()
    stretch = Matrix.Identity(3) + Matrix([tuple(axis[i] * axis[j] for j in range(3)) for i in range(3)]) * (after.length / before.length - 1)
    delta = before.rotation_difference(after).to_matrix() @ stretch
    matrix = (delta @ original.to_3x3()).to_4x4()
    matrix.translation = target_start
    bone.matrix = world_inverse @ matrix
    bpy.context.view_layer.update()


# Helper routine for finger mesh samples.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def finger_mesh_samples(meshes, columns):
    samples = []
    for mesh in meshes:
        groups = {group.index: columns[group.name] for group in mesh.vertex_groups if group.name in columns}
        if groups:
            samples.append(weighted_mesh(mesh, groups, evaluated=True, group_count=len(columns)))
    if not samples:
        raise ValueError('The prepared mesh has missing finger weights')
    points, weights = (np.concatenate(items) for items in zip(*samples))
    if np.any(weights.sum(axis=0) < .5):
        raise ValueError('The prepared mesh has missing finger weights')
    return points, weights


# Helper routine for pose hands.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def pose_hands(rig, arm_chains, meshes, target_span, digits, fit):
    arms, roots, fit_error, _, _ = fit
    chains = sorted(arm_chains, key=lambda arm: (rig.matrix_world @ arm[0].head).x)
    fingers = [hand_fingers(arm) for arm in chains]
    joints = [bone for arm, hand in zip(chains, fingers) for bone in (*arm, *(b for chain in hand for b in chain))]
    original = {bone: rig.matrix_world @ bone.matrix for bone in joints}
    group_names = [bone.name for hand in fingers for chain in hand for bone in chain]
    columns = {name: i for i, name in enumerate(group_names)}
    before_points, before_weights = finger_mesh_samples(meshes, columns)
    tips = {}
    for hand in fingers:
        for chain in hand:
            last, prev = chain[-1], chain[-2]
            prior, head = original[prev].translation, original[last].translation
            tips[last] = Vector(finger_tip(before_points, before_weights[:, columns[last.name]],
                                           np.asarray(head), np.asarray(head - prior)))

    position_checks = []
    checks = []
    inverse = rig.matrix_world.inverted()
    for arm, hand, target_arm, target_roots, target_joints in zip(chains, fingers, arms, roots, digits):
        arm_points = [Vector(point) for point in target_arm]
        knuckles = [Vector(points[0]) for points in target_roots]
        for i, (bone, child) in enumerate(zip(arm, arm[1:])):
            set_world_bone(bone, original[bone], original[bone].translation, original[child].translation,
                           arm_points[i], arm_points[i + 1], inverse)
        wrist = arm[-1]
        wrist_before = original[wrist].translation
        roots_before = [original[chain[0]].translation for chain in hand]
        old_palm = palm_frame(wrist_before, roots_before)
        new_palm = palm_frame(arm_points[-1], knuckles)
        size = (knuckles[2] - arm_points[-1]).length / (roots_before[2] - wrist_before).length
        palm = (new_palm @ old_palm.transposed() @ original[wrist].to_3x3() * size).to_4x4()
        palm.translation = arm_points[-1]
        wrist.matrix = inverse @ palm
        bpy.context.view_layer.update()
        position_checks.extend(zip(arm, arm_points))
        for digit, chain, root, measurements in zip(DIGITS, hand, knuckles, target_joints):
            points = [root, *(Vector(point) for point in measurements)]
            starts = [original[bone].translation for bone in chain]
            ends = [*starts[1:], tips[chain[-1]]]
            for i, bone in enumerate(chain):
                set_world_bone(bone, original[bone], starts[i], ends[i], points[i], points[i + 1], inverse)
                position_checks.append((bone, points[i]))
            checks.append((hand_side(wrist), digit, [columns[bone.name] for bone in chain], measurements))

    anchors_error = max((rig.matrix_world @ bone.head - point).length for bone, point in position_checks)
    quality_issues = []
    if anchors_error > target_span * .002:
        # A single missed joint must not discard every fitted limb: report it
        # and let the user decide whether to keep, retry or revert.
        quality_issues.append({
            'part': 'armAndFingerAnchors',
            'message': 'Pose constraints prevented one or more joints from reaching the reference',
            'anchorsError': float(anchors_error),
            'anchorsLimit': float(target_span * .002),
        })
    # Check deformed mesh vertices independently of the pose assignment.
    points, weights = finger_mesh_samples(meshes, columns)
    fingers_report = []
    for side, digit, (root, middle, last), (joint1, joint2, tip) in checks:
        measured_tip = finger_tip(points, weights[:, last], joint2, tip - joint2)
        tip_error = float(np.linalg.norm(measured_tip - tip))
        joint_error = max(np.linalg.norm(weighted_joint(points, weights[:, a], weights[:, b]) - goal)
                          for a, b, goal in ((root, middle, joint1), (middle, last, joint2)))
        entry = {'side': side, 'digit': digit, 'tipError': tip_error, 'jointError': float(joint_error)}
        if tip_error > target_span * .007 or joint_error > target_span * .009:
            entry['warning'] = True
            quality_issues.append({
                'part': f'{side} {digit}',
                'message': 'Mesh fit outside tolerance',
                'tipError': tip_error,
                'jointError': float(joint_error),
                'tipLimit': float(target_span * .007),
                'jointLimit': float(target_span * .009),
            })
        fingers_report.append(entry)
    return {'armAnchors': 6, 'fingers': fingers_report, 'armAndFingerAnchorError': anchors_error,
            'referenceFitError': fit_error, 'qualityIssues': quality_issues}

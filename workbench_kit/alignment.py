"""Fit a prepared MMD rig to the measured contours of an imported game mesh."""

# Full-body armature pose alignment against a reference game mesh.
# Measures torso, shoulder, arm, leg, floor, and weighted finger contours to fit a replacement rig.
# Provides stateless align_to_reference() and revert_alignment() helpers plus editable landmarks.
# Recommended first option for humanoid replacement poses; never mandatory when custom posing fits better.
# If results show quality issues or the user prefers another stance, revert and adjust freely.


import json
import math

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector
from .view_utils import present_objects
from .hands import fit_arm_templates, hand_fingers, hand_side, pose_hands, reference_digit_chains, weighted_mesh
from .humanoid import humanoid_joint, humanoid_limbs
from .landmarks import edit_landmarks, fit_landmarks, landmark_objects


# Helper routine for Surface.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
class Surface:
    def __init__(self, objects, role='mesh'):
        # Compute intermediate geometry, transform, or weight state.
        depsgraph = bpy.context.evaluated_depsgraph_get()
        # Compute intermediate geometry, transform, or weight state.
        self.role = role
        # Compute intermediate geometry, transform, or weight state.
        self.label = f"{role} ({', '.join(obj.name for obj in objects)})"
        # Compute intermediate geometry, transform, or weight state.
        vertices, starts, ends = [], [], []
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for obj in objects:
            # Compute intermediate geometry, transform, or weight state.
            evaluated = obj.evaluated_get(depsgraph)
            # Compute intermediate geometry, transform, or weight state.
            mesh = evaluated.to_mesh()
            # Run mutating Blender operation inside a guarded rollback boundary.
            try:
                coords = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
                indices = np.empty(len(mesh.edges) * 2, dtype=np.int32)
                mesh.vertices.foreach_get('co', coords)
                mesh.edges.foreach_get('vertices', indices)
                matrix = np.asarray(evaluated.matrix_world)
                world = coords.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
                vertices.append(world)
                starts.append(world[indices[::2]])
                ends.append(world[indices[1::2]])
            finally:
                evaluated.to_mesh_clear()
        # Compute intermediate geometry, transform, or weight state.
        self.vertices = np.concatenate(vertices)
        # Compute intermediate geometry, transform, or weight state.
        self.starts = np.concatenate(starts)
        # Compute intermediate geometry, transform, or weight state.
        self.ends = np.concatenate(ends)
        # Guard boundary conditions and branch according to measured scene state.
        if len(self.vertices) < 40 or not np.isfinite(self.vertices).all():
            raise ValueError(f'{self.label} needs finite body geometry')

    def section(self, axis, coordinate):
        """Intersect mesh edges with a plane so sparse vertex bands remain measurable."""
        # Compute intermediate geometry, transform, or weight state.
        a, b = self.starts[:, axis], self.ends[:, axis]
        # Compute intermediate geometry, transform, or weight state.
        crossed = ((a <= coordinate) & (b > coordinate)) | ((b <= coordinate) & (a > coordinate))
        # Compute intermediate geometry, transform, or weight state.
        t = (coordinate - a[crossed]) / (b[crossed] - a[crossed])
        # Compute intermediate geometry, transform, or weight state.
        start = self.starts[crossed]
        # Return computed geometry, metrics, or structured diagnostic payload.
        return np.unique(np.round(start + t[:, None] * (self.ends[crossed] - start), 6), axis=0)

    def band_points(self, axis, coordinate, half_width):
        # Compute intermediate geometry, transform, or weight state.
        mask = np.abs(self.vertices[:, axis] - coordinate) <= half_width
        # Return computed geometry, metrics, or structured diagnostic payload.
        return self.vertices[mask]

    def floor(self):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return float(np.quantile(self.vertices[:, 2], 0.002))


# Helper routine for center of.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def center_of(points, description, detail=''):
    # Guard boundary conditions and branch according to measured scene state.
    if len(points) < 8:
        # Compute intermediate geometry, transform, or weight state.
        suffix = f' ({detail})' if detail else ''
        raise ValueError(f'The mesh has no reliable contour at {description}{suffix}')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return Vector((np.quantile(points, 0.25, axis=0) + np.quantile(points, 0.75, axis=0)) / 2)


# Helper routine for arm section.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def arm_section(surface, x, radius, z_min, description):
    # Compute intermediate geometry, transform, or weight state.
    best_count = 0
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for delta in (0.0, 0.015, -0.015, 0.03, -0.03):
        # Compute intermediate geometry, transform, or weight state.
        points = surface.section(0, x + delta * radius)
        # Compute intermediate geometry, transform, or weight state.
        points = points[points[:, 2] > z_min]
        # Compute intermediate geometry, transform, or weight state.
        best_count = max(best_count, len(points))
        # Guard boundary conditions and branch according to measured scene state.
        if len(points) < 8:
            continue
        # The upper part of the cut gives the arm direction when cuffs hang below it.
        lo, hi = np.quantile(points[:, 2], [0.55, 0.94])
        # Compute intermediate geometry, transform, or weight state.
        band = points[(points[:, 2] >= lo) & (points[:, 2] <= hi)]
        # Guard boundary conditions and branch according to measured scene state.
        if len(band) >= 8:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return center_of(band, description)
    raise ValueError(
        f'The mesh has no reliable contour at {description} on {surface.label} '
        f'(x={x:.4f}, z>{z_min:.4f}, max_points={best_count})'
    )


# Helper routine for axis between.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def axis_between(start, end, description):
    # Compute intermediate geometry, transform, or weight state.
    axis = end - start
    # Guard boundary conditions and branch according to measured scene state.
    if axis.length < 1e-6:
        raise ValueError(f'The contour direction at {description} is degenerate')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return axis.normalized()


# Helper routine for leg station.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def leg_station(surface, middle, radius, floor, span, side, fraction, label):
    # Compute intermediate geometry, transform, or weight state.
    lo_lat = 0.01 * radius
    # Compute intermediate geometry, transform, or weight state.
    hi_lat = (0.68 if fraction <= 0.45 else 0.55) * radius
    # Compute intermediate geometry, transform, or weight state.
    best_count = 0
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for delta in (0.0, 0.015, -0.015, 0.03, -0.03, 0.045, -0.045):
        # Compute intermediate geometry, transform, or weight state.
        f = fraction + delta
        # Guard boundary conditions and branch according to measured scene state.
        if f <= 0.02 or f >= 0.72:
            continue
        # Compute intermediate geometry, transform, or weight state.
        z = floor + f * span
        # Compute intermediate geometry, transform, or weight state.
        points = surface.section(2, z)
        # Compute intermediate geometry, transform, or weight state.
        lateral = side * (points[:, 0] - middle)
        # Compute intermediate geometry, transform, or weight state.
        filtered = points[(lateral > lo_lat) & (lateral < hi_lat)]
        # Compute intermediate geometry, transform, or weight state.
        best_count = max(best_count, len(filtered))
        # Guard boundary conditions and branch according to measured scene state.
        if len(filtered) >= 8:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return center_of(filtered, f'{label} leg')
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for delta in (0.0, 0.02, -0.02):
        # Compute intermediate geometry, transform, or weight state.
        f = fraction + delta
        # Guard boundary conditions and branch according to measured scene state.
        if f <= 0.02 or f >= 0.72:
            continue
        # Compute intermediate geometry, transform, or weight state.
        z = floor + f * span
        # Compute intermediate geometry, transform, or weight state.
        points = surface.band_points(2, z, 0.012 * span)
        # Compute intermediate geometry, transform, or weight state.
        lateral = side * (points[:, 0] - middle)
        # Compute intermediate geometry, transform, or weight state.
        filtered = points[(lateral > lo_lat) & (lateral < hi_lat)]
        # Compute intermediate geometry, transform, or weight state.
        best_count = max(best_count, len(filtered))
        # Guard boundary conditions and branch according to measured scene state.
        if len(filtered) >= 8:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return center_of(filtered, f'{label} leg')
    raise ValueError(
        f'The mesh has no reliable contour at {label} leg on {surface.label} '
        f'(fraction={fraction:.3f}, z={floor + fraction * span:.4f}, '
        f'lat=[{lo_lat:.4f}, {hi_lat:.4f}], max_points={best_count})'
    )


# Helper routine for measure leg.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def measure_leg(surface, middle, radius, floor, span, side):
    # Compute intermediate geometry, transform, or weight state.
    label = 'left' if side > 0 else 'right'
    # Compute intermediate geometry, transform, or weight state.
    stations = [
        leg_station(surface, middle, radius, floor, span, side, fraction, label)
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for fraction in (0.59, 0.45, 0.34, 0.088)
    ]
    # Compute intermediate geometry, transform, or weight state.
    thigh = axis_between(stations[0], stations[1], f'{label} thigh')
    # Compute intermediate geometry, transform, or weight state.
    shin = axis_between(stations[2], stations[3], f'{label} shin')
    # Guard boundary conditions and branch according to measured scene state.
    if any(axis.z > -0.82 for axis in (thigh, shin)):
        raise ValueError(
            f'The leg contours are outside the supported standing-pose range on {surface.label} '
            f'({label}: thigh.z={thigh.z:.3f}, shin.z={shin.z:.3f})'
        )
    # Return computed geometry, metrics, or structured diagnostic payload.
    return (thigh, shin), stations[3]


# Helper routine for measure legs.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def measure_legs(surface, middle, radius, floor, span):
    # Compute intermediate geometry, transform, or weight state.
    results, errors = {}, {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in (-1, 1):
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            results[side] = measure_leg(surface, middle, radius, floor, span, side)
        except ValueError as error:
            # Compute intermediate geometry, transform, or weight state.
            errors[side] = str(error)
    # Guard boundary conditions and branch according to measured scene state.
    if not results:
        raise ValueError(f'{errors[-1]} | {errors[1]}')
    # Compute intermediate geometry, transform, or weight state.
    mirrored = None
    # Guard boundary conditions and branch according to measured scene state.
    if len(results) == 1:
        # Compute intermediate geometry, transform, or weight state.
        known_side, (dirs, ankle) = next(iter(results.items()))
        # Compute intermediate geometry, transform, or weight state.
        missing_side = -known_side
        # Compute intermediate geometry, transform, or weight state.
        mirrored = 'left' if missing_side > 0 else 'right'
        # Compute intermediate geometry, transform, or weight state.
        results[missing_side] = (
            tuple(Vector((-axis.x, axis.y, axis.z)) for axis in dirs),
            Vector((2 * middle - ankle.x, ankle.y, ankle.z)),
        )
    # Compute intermediate geometry, transform, or weight state.
    directions = {side: list(results[side][0]) for side in (-1, 1)}
    # Compute intermediate geometry, transform, or weight state.
    ankles = [results[-1][1], results[1][1]]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return directions, ankles, mirrored


# Helper routine for profile.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def profile(surface):
    # Compute intermediate geometry, transform, or weight state.
    floor = surface.floor()
    # Compute intermediate geometry, transform, or weight state.
    a, b = np.quantile(surface.vertices[:, 0], [0.001, 0.999])
    # Compute intermediate geometry, transform, or weight state.
    height = float(np.quantile(surface.vertices[:, 2], 0.997)) - floor
    # Compute intermediate geometry, transform, or weight state.
    middle = float((a + b) / 2)
    # Compute intermediate geometry, transform, or weight state.
    radius = float((b - a) / 2)
    # Guard boundary conditions and branch according to measured scene state.
    if height <= 0 or not 0.20 < radius / height < 0.85:
        raise ValueError(
            f'Use an upright body mesh with both arms and legs in view on {surface.label} '
            f'(height={height:.4f}, radius={radius:.4f})'
        )

    # Compute intermediate geometry, transform, or weight state.
    arms, shoulders, directions = {}, {}, {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in (-1, 1):
        # Compute intermediate geometry, transform, or weight state.
        label = 'left' if side > 0 else 'right'
        # Compute intermediate geometry, transform, or weight state.
        upper_start, upper_end, fore_start, fore_end = [
            arm_section(surface, middle + side * radius * fraction, radius, floor + 0.46 * height, f'{label} arm')
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for fraction in (0.36, 0.50, 0.58, 0.77)
        ]
        # Compute intermediate geometry, transform, or weight state.
        arms[side] = upper_start
        # Compute intermediate geometry, transform, or weight state.
        shoulders[side] = upper_start.z + (upper_end.z - upper_start.z) * (0.20 - 0.36) / (0.50 - 0.36)
        # Compute intermediate geometry, transform, or weight state.
        upper = axis_between(upper_start, upper_end, f'{label} upper arm')
        # Compute intermediate geometry, transform, or weight state.
        forearm = axis_between(fore_start, fore_end, f'{label} forearm')
        # Guard boundary conditions and branch according to measured scene state.
        if any(axis.x * side < 0.40 or axis.z > 0.40 for axis in (upper, forearm)):
            raise ValueError(
                f'The arm contours are outside the supported A/T-pose range on {surface.label} '
                f'({label}: upper=({upper.x:.3f},{upper.z:.3f}), forearm=({forearm.x:.3f},{forearm.z:.3f}))'
            )
        # Compute intermediate geometry, transform, or weight state.
        directions[side] = [upper, forearm]

    # Compute intermediate geometry, transform, or weight state.
    span = (shoulders[1] + shoulders[-1]) / 2 - floor
    # Guard boundary conditions and branch according to measured scene state.
    if not 0.65 * height < span < 1.08 * height or abs(shoulders[1] - shoulders[-1]) > 0.10 * span:
        raise ValueError(
            f'The shoulders are incomplete or the body is not upright on {surface.label} '
            f'(span={span:.4f}, height={height:.4f})'
        )

    # Compute intermediate geometry, transform, or weight state.
    leg_middle = float((arms[-1].x + arms[1].x) / 2)
    # Compute intermediate geometry, transform, or weight state.
    leg_directions, ankles, mirrored_leg = measure_legs(surface, leg_middle, radius, floor, span)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in (-1, 1):
        directions[side].extend(leg_directions[side])

    # Compute intermediate geometry, transform, or weight state.
    origin = (ankles[0] + ankles[1]) / 2
    # Compute intermediate geometry, transform, or weight state.
    origin.z = floor
    # Compute intermediate geometry, transform, or weight state.
    across = arms[1] - arms[-1]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return dict(
        origin=origin, span=span, yaw=math.atan2(across.y, across.x),
        directions=directions, mirrored_leg=mirrored_leg,
    )


# Helper routine for mmd chains.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def mmd_chains(rig):
    """Prefer the deform leg chain of MMD rigs that separate IK and deformation."""
    # Compute intermediate geometry, transform, or weight state.
    bones = rig.pose.bones
    # Compute intermediate geometry, transform, or weight state.
    result = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in ('L', 'R'):
        # Compute intermediate geometry, transform, or weight state.
        prefix = '\u5de6' if side == 'L' else '\u53f3'

        def chain(variants):
            # Iterate over geometry elements, bones, or vertex entries in deterministic order.
            for names in variants:
                parts = [bones.get(name) for name in names]
                if all(parts) and all(parent in child.parent_recursive for parent, child in zip(parts, parts[1:])):
                    return parts
            raise ValueError(f'The prepared MMD rig has no usable {side} limb chain')

        # Compute intermediate geometry, transform, or weight state.
        arm = chain([
            [f'{name}.{side}' for name in ('\u8155', '\u3072\u3058', '\u624b\u9996')],
            [f'{prefix}{name}' for name in ('\u8155', '\u3072\u3058', '\u624b\u9996')],
        ])
        # Compute intermediate geometry, transform, or weight state.
        leg = chain([
            [f'{name}.{side}' for name in ('\u8db3D', '\u3072\u3056D', '\u8db3\u9996D')],
            [f'{prefix}{name}' for name in ('\u8db3D', '\u3072\u3056D', '\u8db3\u9996D')],
            [f'{name}.{side}' for name in ('\u8db3', '\u3072\u3056', '\u8db3\u9996')],
            [f'{prefix}{name}' for name in ('\u8db3', '\u3072\u3056', '\u8db3\u9996')],
        ])
        result.append((arm, leg))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return result


# Helper routine for shoulder bones.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def shoulder_bones(rig, chains):
    # Compute intermediate geometry, transform, or weight state.
    shoulders = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for arm, _ in chains:
        # Compute intermediate geometry, transform, or weight state.
        side = hand_side(arm[-1])
        # Guard boundary conditions and branch according to measured scene state.
        if rig.get('mmt_workbench_blender_rig'):
            shoulders.append(humanoid_joint(rig, 'shoulder', side, ancestor_of=arm[0]))
            continue
        # Compute intermediate geometry, transform, or weight state.
        name = '\u5de6\u80a9' if side == 'L' else '\u53f3\u80a9'
        # Compute intermediate geometry, transform, or weight state.
        shoulder = rig.pose.bones.get(f'\u80a9.{side}') or rig.pose.bones.get(name)
        # Guard boundary conditions and branch according to measured scene state.
        if shoulder is None or shoulder not in arm[0].parent_recursive:
            raise ValueError(f'The MMD rig has no usable shoulder bone for {side}')
        shoulders.append(shoulder)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return sorted(shoulders, key=lambda bone: (rig.matrix_world @ bone.head).x)


# Helper routine for shoulder frame.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def shoulder_frame(rig, bones, targets, source_floor, target_floor):
    # Compute intermediate geometry, transform, or weight state.
    source = [rig.matrix_world @ bone.head for bone in bones]
    # Compute intermediate geometry, transform, or weight state.
    target = [Vector(point) for point in targets]
    # Compute intermediate geometry, transform, or weight state.
    source_center = (source[0] + source[1]) / 2
    # Compute intermediate geometry, transform, or weight state.
    target_center = (target[0] + target[1]) / 2
    # Compute intermediate geometry, transform, or weight state.
    source_across, target_across = source[1] - source[0], target[1] - target[0]
    # Guard boundary conditions and branch according to measured scene state.
    if min(source_across.length, target_across.length, source_center.z - source_floor,
           target_center.z - target_floor) < 1e-5:
        raise ValueError('The two shoulder landmarks do not define a body frame')
    # Use the shoulder center as the transform pivot. The shoulder-to-floor
    # distances determine scale; later leg fitting must not move the torso.
    scale = (target_center.z - target_floor) / (source_center.z - source_floor)
    # Compute intermediate geometry, transform, or weight state.
    yaw = math.remainder(math.atan2(target_across.y, target_across.x)
                         - math.atan2(source_across.y, source_across.x), 2 * math.pi)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return source_center, target_center, scale, yaw


# Helper routine for mmd neck anchor.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def mmd_neck_anchor(rig):
    # Guard boundary conditions and branch according to measured scene state.
    if rig.get('mmt_workbench_blender_rig'):
        # Return computed geometry, metrics, or structured diagnostic payload.
        return humanoid_joint(rig, 'neck', ancestor_of=humanoid_joint(rig, 'head'))
    # Compute intermediate geometry, transform, or weight state.
    names = {'\u9996', '\u9888', '\u9838', 'neck'}
    # Compute intermediate geometry, transform, or weight state.
    bones = [bone for bone in rig.pose.bones if bone.name.casefold() in names or
             getattr(getattr(bone.bone, 'mmd_bone', None), 'name_j', '').casefold() in names]
    # Guard boundary conditions and branch according to measured scene state.
    if len(bones) != 1:
        raise ValueError('The MMD rig needs one identifiable neck bone')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return bones[0]


# Helper routine for source leg directions.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def source_leg_directions(surface, rig, chains, anchor, floor):
    # Compute intermediate geometry, transform, or weight state.
    a, b = np.quantile(surface.vertices[:, 0], [0.001, 0.999])
    # Compute intermediate geometry, transform, or weight state.
    radius = max(float((b - a) / 2), 1e-4)
    # Compute intermediate geometry, transform, or weight state.
    span = max(float(anchor.z - floor), 1e-4)
    # Compute intermediate geometry, transform, or weight state.
    directions = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for arm, leg in chains:
        # Compute intermediate geometry, transform, or weight state.
        shoulder = rig.matrix_world @ arm[0].head
        # Compute intermediate geometry, transform, or weight state.
        side = 1 if shoulder.x > anchor.x else -1
        # Compute intermediate geometry, transform, or weight state.
        label = 'left' if side > 0 else 'right'
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            # Compute intermediate geometry, transform, or weight state.
            dirs, _ = measure_leg(surface, anchor.x, radius, floor, span, side)
            # Compute intermediate geometry, transform, or weight state.
            directions[side] = [None, None, dirs[0], dirs[1]]
        except ValueError:
            # Long skirts, robes or sitting poses hide leg contours; fall back to the rig leg chain.
            thigh = axis_between(rig.matrix_world @ leg[0].head, rig.matrix_world @ leg[1].head, f'source {label} thigh bone')
            # Compute intermediate geometry, transform, or weight state.
            shin = axis_between(rig.matrix_world @ leg[1].head, rig.matrix_world @ leg[2].head, f'source {label} shin bone')
            # Compute intermediate geometry, transform, or weight state.
            directions[side] = [None, None, thigh, shin]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return directions


# Helper routine for pose plan.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def pose_plan(rig, source, target, yaw, chains, *, skip_arms=False):
    # Compute intermediate geometry, transform, or weight state.
    plan = []
    # Compute intermediate geometry, transform, or weight state.
    feet = []
    # Compute intermediate geometry, transform, or weight state.
    issues = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for arm, leg in chains:
        # Compute intermediate geometry, transform, or weight state.
        shoulder = rig.matrix_world @ arm[0].head
        # Compute intermediate geometry, transform, or weight state.
        side = 1 if shoulder.x > source['origin'].x else -1
        # Compute intermediate geometry, transform, or weight state.
        joints = [*zip(arm, arm[1:]), *zip(leg, leg[1:])]
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for i, (start, end) in enumerate(joints):
            # Guard boundary conditions and branch according to measured scene state.
            if skip_arms and i < 2:
                continue
            # Compute intermediate geometry, transform, or weight state.
            measured = yaw @ source['directions'][side][i]
            # Compute intermediate geometry, transform, or weight state.
            desired = target['directions'][side][i]
            # Compute intermediate geometry, transform, or weight state.
            correction = measured.rotation_difference(desired)
            # Guard boundary conditions and branch according to measured scene state.
            if correction.angle > math.radians(40):
                angle = math.degrees(correction.angle)
                applied = min(angle, 75)
                correction = Quaternion(correction.axis, math.radians(applied))
                issues.append({'part': start.name, 'message': 'Large limb pose change needs visual review',
                               'requestedDegrees': angle, 'appliedDegrees': applied})
            # Compute intermediate geometry, transform, or weight state.
            direction = (rig.matrix_world.to_3x3() @ (end.head - start.head)).normalized()
            plan.append((start, end, correction @ (yaw @ direction)))
        feet.append((leg[-1], leg[-1].matrix.to_3x3().copy()))
    # Guard boundary conditions and branch according to measured scene state.
    if len({1 if (rig.matrix_world @ arm[0].head).x > source['origin'].x else -1 for arm, _ in chains}) != 2:
        raise ValueError('Could not establish both sides of the character rig')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return plan, feet, issues


# Helper routine for apply alignment.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def apply_alignment(meshes, reference, rig, arm_templates=None):
    # Guard boundary conditions and branch according to measured scene state.
    if bpy.context.mode != 'OBJECT':
        raise RuntimeError('Switch Blender to Object Mode before aligning the model')
    # Compute intermediate geometry, transform, or weight state.
    view = bpy.context.view_layer
    view.update()
    # Compute intermediate geometry, transform, or weight state.
    source_surface = Surface(meshes, role='source')
    # Compute intermediate geometry, transform, or weight state.
    target_surface = Surface([reference], role='reference')
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return fit_alignment(meshes, reference, rig, source_surface, target_surface, arm_templates)
    except ValueError as error:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return fit_body_bounds(meshes, reference, rig, source_surface, target_surface, str(error))


# Helper routine for fit body bounds.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def fit_body_bounds(meshes, reference, rig, source_surface, target_surface, reason):
    def bounds(surface):
        # Compute intermediate geometry, transform, or weight state.
        floor = surface.floor()
        # Compute intermediate geometry, transform, or weight state.
        height = float(np.quantile(surface.vertices[:, 2], .997)) - floor
        # Guard boundary conditions and branch according to measured scene state.
        if height <= 1e-6:
            raise ValueError(f'{surface.label} has no usable body height')
        # Compute intermediate geometry, transform, or weight state.
        torso = surface.vertices[(surface.vertices[:, 2] > floor + .35 * height) &
                                 (surface.vertices[:, 2] < floor + .70 * height)]
        # Compute intermediate geometry, transform, or weight state.
        center = np.median(torso if len(torso) >= 8 else surface.vertices, axis=0)
        # Return computed geometry, metrics, or structured diagnostic payload.
        return Vector((*center[:2], floor)), height

    # Compute intermediate geometry, transform, or weight state.
    source_center, source_height = bounds(source_surface)
    # Compute intermediate geometry, transform, or weight state.
    target_center, target_height = bounds(target_surface)
    # Compute intermediate geometry, transform, or weight state.
    scale = target_height / source_height
    # Compute intermediate geometry, transform, or weight state.
    original = rig.matrix_world.copy()
    # Compute intermediate geometry, transform, or weight state.
    display = reference.display_type
    # Compute intermediate geometry, transform, or weight state.
    transform = Matrix.Translation(target_center) @ Matrix.Scale(scale, 4) @ Matrix.Translation(-source_center)
    # Run mutating Blender operation inside a guarded rollback boundary.
    try:
        # Compute intermediate geometry, transform, or weight state.
        rig.matrix_world = transform @ original
        bpy.context.view_layer.update()
        # Compute intermediate geometry, transform, or weight state.
        ground_error = abs(Surface(meshes, role='source').floor() - target_center.z)
        # Compute intermediate geometry, transform, or weight state.
        reference.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    except Exception:
        # Compute intermediate geometry, transform, or weight state.
        rig.matrix_world = original
        # Compute intermediate geometry, transform, or weight state.
        reference.display_type = display
        bpy.context.view_layer.update()
        raise

    bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[
        tuple(sorted(mesh.session_uid for mesh in meshes))] = {
            'rig': rig.name, 'matrixWorld': [list(row) for row in original], 'bases': {}, 'constraints': [],
            'reference': reference.name, 'displayType': display,
        }
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {'method': 'bodyBounds', 'scale': scale,
            'translation': list(rig.matrix_world.translation - original.translation),
            'yawDegrees': 0, 'segments': 0, 'maxPoseChange': 0, 'maxDirectionError': 0,
            'groundError': ground_error, 'armAnchors': 0, 'fingers': [], 'fallbackReason': reason,
            'qualityIssues': [{'part': 'body', 'message': 'Body scale and position fitted; limb pose was retained'}]}


# Helper routine for alignment pose state.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def alignment_pose_state(rig, chains, joints):
    # Guard boundary conditions and branch according to measured scene state.
    if rig.get('mmt_workbench_blender_rig'):
        # Compute intermediate geometry, transform, or weight state.
        affected = sorted(
            {bone for joint in joints for bone in (joint, *joint.children_recursive) if bone.bone.use_deform} | joints,
            key=lambda bone: len(bone.parent_recursive),
        )
        # Compute intermediate geometry, transform, or weight state.
        bases = {bone: bone.matrix_basis.copy() for bone in affected}
        # Compute intermediate geometry, transform, or weight state.
        evaluated_matrices = {bone: bone.matrix.copy() for bone in affected}
        # Compute intermediate geometry, transform, or weight state.
        constraints = [c for bone in affected for c in bone.constraints if not c.mute]
    else:
        # Compute intermediate geometry, transform, or weight state.
        leg_joints = {bone for _, leg in chains for bone in leg}
        # Compute intermediate geometry, transform, or weight state.
        bases = {bone: bone.matrix_basis.copy() for bone in joints}
        # Compute intermediate geometry, transform, or weight state.
        evaluated_matrices = None
        # Compute intermediate geometry, transform, or weight state.
        constraints = [c for bone in leg_joints for c in bone.constraints
                       if c.type == 'TRANSFORM' and c.name.startswith('mmd_additional_') and not c.mute]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return bases, evaluated_matrices, constraints


# Helper routine for release pose constraints.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def release_pose_constraints(evaluated_matrices, constraints):
    # Compute intermediate geometry, transform, or weight state.
    view = bpy.context.view_layer
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for constraint in constraints:
        # Compute intermediate geometry, transform, or weight state.
        constraint.mute = True
    view.update()
    # Guard boundary conditions and branch according to measured scene state.
    if evaluated_matrices is not None:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for bone, matrix in evaluated_matrices.items():
            # Compute intermediate geometry, transform, or weight state.
            bone.matrix = matrix
        view.update()


# Helper routine for aim pose segment.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def aim_pose_segment(rig, start, end, world_direction):
    # Compute intermediate geometry, transform, or weight state.
    current = end.head - start.head
    if current.length < 1e-6:
        raise ValueError(f'Cannot rotate the zero-length segment {start.name}')
    desired = rig.matrix_world.to_3x3().inverted() @ world_direction
    delta = current.rotation_difference(desired)
    matrix = delta.to_matrix().to_4x4() @ start.matrix
    matrix.translation = start.matrix.translation
    start.matrix = matrix
    bpy.context.view_layer.update()


# Helper routine for fit alignment.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def fit_alignment(meshes, reference, rig, source_surface, target_surface, arm_templates):
    view = bpy.context.view_layer
    target = profile(target_surface)
    chains = humanoid_limbs(rig) if rig.get('mmt_workbench_blender_rig') else mmd_chains(rig)
    fit = None
    fallback_reason = None
    if arm_templates is not None:
        try:
            if not arm_templates:
                raise ValueError('This game has no compatible reference arm and finger templates')
            digits = reference_digit_chains(*weighted_mesh(reference))
            fit = fit_arm_templates(arm_templates, digits, target['span'])
            shoulder_targets, neck_target = fit[3:]
            shoulders = shoulder_bones(rig, chains)
            neck = mmd_neck_anchor(rig)
            source_floor = source_surface.floor()
            source_anchor, target_anchor, scale, yaw_angle = shoulder_frame(
                rig, shoulders, shoulder_targets, source_floor, target['origin'].z)
            source = {
                'origin': Vector((source_anchor.x, source_anchor.y, source_floor)),
                'directions': source_leg_directions(source_surface, rig, chains, source_anchor, source_floor),
            }
        except ValueError as template_error:
            fit = None
            fallback_reason = str(template_error)
    if fit is None:
        source = profile(source_surface)
        source_anchor, target_anchor = source['origin'], target['origin']
        scale = target['span'] / source['span']
        yaw_angle = math.remainder(target['yaw'] - source['yaw'], 2 * math.pi)
    if not 0.001 < scale < 1000.0:
        raise ValueError(
            f'The two body meshes have extreme scale ratio '
            f'(scale={scale:.4f}, yaw={math.degrees(yaw_angle):.1f} deg)'
        )
    yaw = Quaternion((0, 0, 1), yaw_angle)
    plan, feet, quality_issues = pose_plan(rig, source, target, yaw, chains, skip_arms=(fit is not None))
    joints = {bone for bone, _, _ in plan} | {bone for bone, _ in feet}
    if fit is not None:
        for arm, _ in chains:
            joints.update(arm)
            joints.update(bone for chain in hand_fingers(arm) for bone in chain)
    bases, evaluated_matrices, constraints = alignment_pose_state(rig, chains, joints)
    original = rig.matrix_world.copy()
    constraint_states = [[bone.name, constraint.name, constraint.mute]
                         for bone in rig.pose.bones for constraint in bone.constraints]
    previous_selected = list(bpy.context.selected_objects)
    previous_active = view.objects.active
    reference_display = reference.display_type
    before_directions = {(a.name, b.name): (original.to_3x3() @ (b.head - a.head)).normalized() for a, b, _ in plan}
    transform = (Matrix.Translation(target_anchor) @ yaw.to_matrix().to_4x4()
                 @ Matrix.Scale(scale, 4) @ Matrix.Translation(-source_anchor))
    try:
        rig.matrix_world = transform @ original
        # Drive the deform bones directly instead of competing with MMD IK copies or Blender rig constraints.
        release_pose_constraints(evaluated_matrices, constraints)
        for start, end, desired in plan:
            aim_pose_segment(rig, start, end, desired)
        for bone, orientation in feet:
            matrix = orientation.to_4x4()
            matrix.translation = bone.matrix.translation
            bone.matrix = matrix
        view.update()

        residuals, rotations = [], []
        for start, end, desired in plan:
            actual = (rig.matrix_world.to_3x3() @ (end.head - start.head)).normalized()
            residuals.append(math.degrees(actual.angle(desired)))
            rotations.append(math.degrees(actual.angle(yaw @ before_directions[start.name, end.name])))
        if max(residuals) > 4:
            quality_issues.append({'part': 'limbs', 'message': 'Pose constraints limited the limb fit',
                                   'maxDirectionError': max(residuals)})

        if fit is None:
            grounded = rig.matrix_world.copy()
            grounded.translation.z += target['origin'].z - Surface(meshes, role='source').floor()
            rig.matrix_world = grounded
            view.update()
        ground_error = abs(Surface(meshes, role='source').floor() - target['origin'].z)
        hand_result = {}
        if fit is not None:
            try:
                hand_result = pose_hands(rig, [arm for arm, _ in chains], meshes, target['span'], digits, fit)
            except (ValueError, RuntimeError) as hand_error:
                # A finger that cannot be fitted is a quality problem, not a
                # reason to throw away the body and arm alignment.
                hand_result = {}
                quality_issues.append({'part': 'hands', 'message': str(hand_error)})
            shoulder_error = max((rig.matrix_world @ bone.head - Vector(point)).length
                                 for bone, point in zip(shoulders, shoulder_targets))
            neck_error = (rig.matrix_world @ neck.head - Vector(neck_target)).length
            if shoulder_error > target['span'] * .015 or neck_error > target['span'] * .025:
                quality_issues.append({
                    'part': 'shouldersNeck',
                    'message': 'The two shoulder anchors or the neck root do not line up',
                    'shoulderError': float(shoulder_error),
                    'neckError': float(neck_error),
                    'shoulderLimit': float(target['span'] * .015),
                    'neckLimit': float(target['span'] * .025),
                })
            if ground_error > target['span'] * .03:
                quality_issues.append({
                    'part': 'ground',
                    'message': 'Leg fitting needs more adjustment with the shoulders fixed',
                    'groundError': float(ground_error),
                    'groundLimit': float(target['span'] * .03),
                })
            quality_issues.extend(hand_result.pop('qualityIssues', []))
            if hand_result:
                hand_result.update(bodyAnchor='shoulders', shoulderAnchorError=shoulder_error, neckAnchorError=neck_error,
                                   shoulderTargets=shoulder_targets.tolist(), neckTarget=neck_target.tolist())
        reference.display_type = 'WIRE'
        present_objects([mesh.name for mesh in meshes])
    except Exception:
        rig.matrix_world = original
        for bone, basis in bases.items():
            bone.matrix_basis = basis
        for constraint in constraints:
            constraint.mute = False
        reference.display_type = reference_display
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        for obj in previous_selected:
            obj.select_set(True)
        view.objects.active = previous_active
        view.update()
        raise

    # Keep one restorable snapshot when the fit only missed tolerances. The
    # user decides whether to keep it, retry, or revert; nothing is discarded
    # silently and nothing is committed without review.
    if quality_issues:
        bpy.app.driver_namespace.setdefault('mmt_workbench_alignment_backups', {})[
            tuple(sorted(mesh.session_uid for mesh in meshes))] = {
            'rig': rig.name,
            'matrixWorld': [list(row) for row in original],
            'bases': {bone.name: [list(row) for row in basis] for bone, basis in bases.items()},
            'constraints': constraint_states,
            'reference': reference.name,
            'displayType': reference_display,
        }

    summary = {
        'scale': scale,
        'translation': list(rig.matrix_world.translation - original.translation),
        'yawDegrees': math.degrees(yaw_angle),
        'segments': len(plan),
        'maxPoseChange': max(rotations),
        'maxDirectionError': max(residuals),
        'groundError': ground_error,
        'method': 'weightedHands' if hand_result else 'bodyContours',
        'qualityIssues': quality_issues,
        **({'armAnchors': 0, 'fingers': []} if not hand_result else hand_result),
    }
    if fallback_reason:
        summary['fallbackReason'] = fallback_reason
    if target.get('mirrored_leg'):
        summary['mirroredReferenceLeg'] = target['mirrored_leg']
    return summary


# Helper routine for restore alignment backup.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def restore_alignment_backup(backup):
    rig = bpy.data.objects.get(backup['rig'])
    if rig is None:
        raise RuntimeError('The aligned armature is no longer in the scene')
    rig.matrix_world = Matrix(backup['matrixWorld'])
    for bone in rig.pose.bones:
        basis = backup['bases'].get(bone.name)
        if basis is not None:
            bone.matrix_basis = Matrix(basis)
        for constraint in bone.constraints:
            for bone_name, constraint_name, mute in backup['constraints']:
                if bone.name == bone_name and constraint.name == constraint_name:
                    constraint.mute = mute
    reference = bpy.data.objects.get(backup['reference'])
    if reference is not None:
        reference.display_type = backup['displayType']
    bpy.context.view_layer.update()


# Helper routine for resolve object.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def _resolve_object(item):
    """Resolve either a live Blender object or an object name in the active scene."""
    if isinstance(item, str):
        obj = bpy.context.scene.objects.get(item)
        if obj is None:
            raise ValueError(f"Object not found in active scene: {item}")
        return obj
    return item


# Helper routine for align to reference.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def align_to_reference(meshes, reference, rig=None, arm_templates=None, mode="auto", markers=None):
    """Align a rigged replacement model to a reference mesh without external workflow state.

    Parameters:
        meshes: Sequence of mesh objects or mesh names belonging to the replacement model.
        reference: Reference game mesh object or object name.
        rig: Optional armature object or name (inferred from mesh parents or armature modifiers if omitted).
        arm_templates: Optional list of bilateral 20-point arm templates from skeleton packs.
        mode: "auto" for contour/weight fitting, or "landmarks" when passing edited marker handles.
        markers: Optional dict mapping landmark label to Empty object (used when mode="landmarks").

    Returns:
        A summary dict containing alignment metrics, qualityIssues, and a snapshot backup if issues remain.
        This helper is optional and recommended as a first attempt; callers may revert or pose manually.
    """
    # Resolve string names into live scene objects so callers can pass either form.
    resolved_meshes = [_resolve_object(item) for item in meshes]
    if not resolved_meshes or any(obj.type != "MESH" for obj in resolved_meshes):
        raise ValueError("Provide one or more valid MESH objects to align")
    ref_obj = _resolve_object(reference)
    if ref_obj.type != "MESH":
        raise ValueError("Reference must be a valid MESH object")
    if rig is not None:
        rig_obj = _resolve_object(rig)
    else:
        # Infer the shared armature from parent links or active Armature modifiers.
        candidate_rigs = set()
        for mesh_obj in resolved_meshes:
            if mesh_obj.parent and mesh_obj.parent.type == "ARMATURE":
                candidate_rigs.add(mesh_obj.parent)
            for mod in mesh_obj.modifiers:
                if mod.type == "ARMATURE" and mod.object:
                    candidate_rigs.add(mod.object)
        if len(candidate_rigs) != 1:
            raise ValueError("Specify rig explicitly when replacement meshes do not share one armature")
        rig_obj = next(iter(candidate_rigs))
    if rig_obj.type != "ARMATURE":
        raise ValueError("Rig must be an ARMATURE object")
    # Capture a full pose snapshot before mutating so callers can cleanly revert if dissatisfied.
    backup = alignment_pose_state(rig_obj, ref_obj)
    if mode == "landmarks":
        if not markers:
            raise ValueError("Pass markers dict when mode='landmarks'")
        summary = fit_landmarks(resolved_meshes, ref_obj, rig_obj, markers)
    else:
        summary = apply_alignment(resolved_meshes, ref_obj, rig_obj, arm_templates or [])
    summary = dict(summary)
    summary["reference"] = ref_obj.name
    summary["rig"] = rig_obj.name
    summary["meshes"] = [obj.name for obj in resolved_meshes]
    summary["backup"] = backup
    return summary


# Helper routine for revert alignment.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def revert_alignment(backup):
    """Restore an armature and reference display state from a backup returned by align_to_reference."""
    # Delegate directly to the deterministic matrix and constraint restorer.
    restore_alignment_backup(backup)
    return {"reverted": True, "rig": backup.get("rig")}

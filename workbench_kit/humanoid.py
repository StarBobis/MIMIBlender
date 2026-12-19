"""Resolve common humanoid bone names without renaming Blender rig data."""

# Humanoid skeleton name normalization and bone-chain discovery utilities.
# Supports common naming styles across Bip001, Mixamo, ValveBiped, VRM, and Blender rigs.
# Purely read-only: resolves deform bones without renaming or mutating the user's armature.
# Used by alignment, hand fitting, neckline measurement, and numeric weight remapping.
# AI agents should prefer these resolvers first, or write custom rig matching for non-humanoid meshes.


import re
import unicodedata


HUMANOID_JOINTS = {
    'shoulder': (('shoulder', 'clavicle', 'collar', 'collarbone'),
                 ('shoulder01', 'shoulder1', 'clavicle01', 'clavicle1', 'collar01', 'shoulderx')),
    'upper arm': (('upperarm', 'arm'),
                  ('upperarmstretch', 'armstretch', 'upperarm01', 'upperarm1', 'arm01', 'arm1')),
    'forearm': (('forearm', 'lowerarm', 'elbow'),
                ('forearmstretch', 'lowerarmstretch', 'forearm01', 'forearm1', 'lowerarm01', 'lowerarm1')),
    'hand': (('hand', 'wrist'), ('hand01', 'hand1', 'handx')),
    'thigh': (('thigh', 'upperleg', 'upleg'),
              ('thighstretch', 'upperlegstretch', 'uplegstretch', 'thigh01', 'thigh1', 'upleg01', 'upperleg01')),
    'shin': (('shin', 'calf', 'lowerleg', 'leg', 'knee'),
             ('shinstretch', 'calfstretch', 'lowerlegstretch', 'legstretch', 'shin01', 'shin1', 'calf01', 'calf1', 'lowerleg01', 'leg01')),
    'foot': (('foot', 'ankle'), ('foot01', 'foot1', 'footx')),
    'neck': (('neck', 'neck01', 'neck1'), ('neckx', 'neck02', 'neck2')),
    'head': (('head',), ('headx', 'head01', 'head1')),
}

HUMANOID_DIGITS = (
    ('thumb',), ('index', 'indexfinger', 'forefinger', 'findex'), ('middle', 'middlefinger', 'fmiddle'),
    ('ring', 'ringfinger', 'fring'), ('little', 'littlefinger', 'pinky', 'pinkie', 'flittle', 'fpinky'),
)

_DELIMITED_PREFIXES = ('def-', 'def_', 'deform-', 'deform_', 'c_', 'j_bip_', 'cc_base_')
_COMPACT_PREFIXES = ('mixamorig', 'bip001', 'bip01', 'valvebiped', 'jbip')


# Helper routine for humanoid bone name.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_bone_name(name):
    # Compute intermediate geometry, transform, or weight state.
    name = unicodedata.normalize('NFKC', name).casefold().rsplit(':', 1)[-1]
    # Converge iterative traversal or topology refinement until stable.
    while True:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for prefix in _DELIMITED_PREFIXES:
            # Guard boundary conditions and branch according to measured scene state.
            if name.startswith(prefix):
                name = name[len(prefix):]
                break
        else:
            break
    # Compute intermediate geometry, transform, or weight state.
    compact = re.sub(r'[^a-z0-9]', '', name)
    # Converge iterative traversal or topology refinement until stable.
    while True:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for prefix in _COMPACT_PREFIXES:
            # Guard boundary conditions and branch according to measured scene state.
            if compact.startswith(prefix):
                compact = compact[len(prefix):]
                break
        else:
            break
    # Return computed geometry, metrics, or structured diagnostic payload.
    return compact


# Helper routine for humanoid aliases.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_aliases(names, side=None):
    # Guard boundary conditions and branch according to measured scene state.
    if side is None:
        # Return computed geometry, metrics, or structured diagnostic payload.
        return set(names)
    # Compute intermediate geometry, transform, or weight state.
    sides = (side.lower(), 'left' if side == 'L' else 'right')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return {candidate for name in names for suffix in sides for candidate in (suffix + name, name + suffix)}


# Helper routine for humanoid joint.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_joint(rig, role, side=None, *, descendant_of=None, ancestor_of=None):
    # Compute intermediate geometry, transform, or weight state.
    primary, fallback = HUMANOID_JOINTS[role]

    def match(stems):
        # Compute intermediate geometry, transform, or weight state.
        names = humanoid_aliases(stems, side)
        # Return computed geometry, metrics, or structured diagnostic payload.
        return [bone for bone in rig.pose.bones if bone.bone.use_deform and humanoid_bone_name(bone.name) in names
                and (descendant_of is None or descendant_of in bone.parent_recursive)
                and (ancestor_of is None or bone in ancestor_of.parent_recursive)]

    # Compute intermediate geometry, transform, or weight state.
    candidates = match(primary)
    # Guard boundary conditions and branch according to measured scene state.
    if not candidates and fallback:
        # Compute intermediate geometry, transform, or weight state.
        candidates = match(fallback)
    # Guard boundary conditions and branch according to measured scene state.
    if len(candidates) != 1:
        # Compute intermediate geometry, transform, or weight state.
        label = f'{side} {role}' if side else role
        # Compute intermediate geometry, transform, or weight state.
        found = [bone.name for bone in candidates]
        raise ValueError(f'Expected one deform bone for {label} on {rig.name}, found {len(candidates)} ({found})')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return candidates[0]


# Helper routine for humanoid limbs.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_limbs(rig):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return [(humanoid_chain(rig, side, ('upper arm', 'forearm', 'hand')),
             humanoid_chain(rig, side, ('thigh', 'shin', 'foot'))) for side in ('L', 'R')]


# Helper routine for humanoid chain.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_chain(rig, side, roles):
    # Compute intermediate geometry, transform, or weight state.
    result = []
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for role in roles:
        result.append(humanoid_joint(rig, role, side, descendant_of=result[-1] if result else None))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return result


# Helper routine for humanoid finger aliases.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_finger_aliases():
    # Compute intermediate geometry, transform, or weight state.
    lookup = {}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for side in ('L', 'R'):
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for digit, stems in enumerate(HUMANOID_DIGITS):
            segments = ('metacarpal', 'proximal', 'distal') if digit == 0 else ('proximal', 'intermediate', 'distal')
            for index, segment in enumerate(segments):
                names = {prefix + stem + suffix for stem in stems for prefix in ('', 'hand')
                         for suffix in (str(index + 1), f'0{index + 1}', segment)}
                names.add(f'finger{digit}' if index == 0 else f'finger{digit}{index}')
                for alias in humanoid_aliases(names, side):
                    lookup[alias] = side, digit, index
    return lookup


HUMANOID_FINGER_KEYS = humanoid_finger_aliases()


# Helper routine for humanoid finger key.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_finger_key(name):
    return HUMANOID_FINGER_KEYS.get(humanoid_bone_name(name))


# Helper routine for humanoid hand side.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_hand_side(hand):
    name = humanoid_bone_name(hand.name)
    hand_stems = HUMANOID_JOINTS['hand'][0] + HUMANOID_JOINTS['hand'][1]
    for side in ('L', 'R'):
        if name in humanoid_aliases(hand_stems, side):
            return side
    raise ValueError(f'Cannot determine the side of the hand bone {hand.name}')


# Helper routine for humanoid fingers.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def humanoid_fingers(hand):
    side = humanoid_hand_side(hand)
    bones = [(bone, humanoid_finger_key(bone.name)) for bone in hand.children_recursive if bone.bone.use_deform]
    result = []
    for digit, stems in enumerate(HUMANOID_DIGITS):
        chain = []
        for index in range(3):
            parent = chain[-1] if chain else hand
            candidates = [bone for bone, key in bones if key == (side, digit, index) and parent in bone.parent_recursive]
            if len(candidates) != 1:
                raise ValueError(f'Expected one deform bone for {side} {stems[0]} segment {index + 1}, found {len(candidates)}')
            chain.append(candidates[0])
        result.append(chain)
    return result

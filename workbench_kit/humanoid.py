"""Resolve common humanoid and MMD bone names without renaming Blender rig data."""

# Humanoid and MMD skeleton name normalization, semantic classification, and bone-chain discovery.
# Supports Bip001, Mixamo, ValveBiped, Rigify, Auto-Rig Pro, VRM, UE4/Unity, and MMD rigs.
# Purely read-only: resolves deform bones without renaming or mutating the user's armature.
# Used by Rig-to-Rig alignment, hand fitting, neckline measurement, and hybrid weight remapping.
# AI agents should prefer these resolvers first, or write custom rig matching for non-humanoid meshes.


import json
import re
import unicodedata


# Core joint stem tables for English humanoid rig conventions (primary stems, fallback stems).
HUMANOID_JOINTS = {
    'pelvis': (
        ('pelvis', 'hips', 'hip'),
        ('pelvis01', 'hips01', 'waist', 'lowerbody', 'crootmaster'),
    ),
    'spine': (
        ('spine', 'spine01', 'spine1', 'torso'),
        ('abdomen', 'upperbody'),
    ),
    'spine1': (
        ('spine1', 'spine02', 'chest'),
        ('spine2', 'upperbody1'),
    ),
    'spine2': (
        ('spine2', 'spine03', 'upperchest', 'chest'),
        ('spine3', 'spine1', 'upperbody2', 'upperbody3'),
    ),
    'shoulder': (
        ('shoulder', 'clavicle', 'collar', 'collarbone'),
        ('shoulder01', 'shoulder1', 'clavicle01', 'clavicle1', 'collar01', 'shoulderx'),
    ),
    'upper arm': (
        ('upperarm', 'arm', 'uparm'),
        ('upperarmstretch', 'armstretch', 'upperarm01', 'upperarm1', 'arm01', 'arm1'),
    ),
    'forearm': (
        ('forearm', 'lowerarm', 'elbow', 'lowarm'),
        ('forearmstretch', 'lowerarmstretch', 'forearm01', 'forearm1', 'lowerarm01', 'lowerarm1'),
    ),
    'hand': (
        ('hand', 'wrist'),
        ('hand01', 'hand1', 'handx'),
    ),
    'thigh': (
        ('thigh', 'upperleg', 'upleg'),
        ('thighstretch', 'upperlegstretch', 'uplegstretch', 'thigh01', 'thigh1', 'upleg01', 'upperleg01'),
    ),
    'shin': (
        ('shin', 'calf', 'lowerleg', 'leg', 'knee'),
        ('shinstretch', 'calfstretch', 'lowerlegstretch', 'legstretch', 'shin01', 'shin1', 'calf01', 'calf1', 'lowerleg01', 'leg01'),
    ),
    'foot': (
        ('foot', 'ankle'),
        ('foot01', 'foot1', 'footx'),
    ),
    'toe': (
        ('toe', 'toe0', 'toes', 'ball', 'toebase'),
        ('toe01', 'toe1', 'foottoe', 'toex'),
    ),
    'neck': (
        ('neck', 'neck01', 'neck1'),
        ('neckx', 'neck02', 'neck2'),
    ),
    'head': (
        ('head',),
        ('headx', 'head01', 'head1'),
    ),
}

# Ordered five-digit stem table from thumb (0) through pinky/little finger (4).
HUMANOID_DIGITS = (
    ('thumb',),
    ('index', 'indexfinger', 'forefinger', 'findex'),
    ('middle', 'middlefinger', 'fmiddle'),
    ('ring', 'ringfinger', 'fring'),
    ('little', 'littlefinger', 'pinky', 'pinkie', 'flittle', 'fpinky'),
)

# Common delimited rig prefixes stripped before compact alphanumeric normalization.
_DELIMITED_PREFIXES = (
    'def-', 'def_', 'org-', 'org_', 'mch-', 'mch_',
    'deform-', 'deform_', 'c_', 'j_bip_', 'cc_base_', 'bip001_', 'bip01_',
)

# Compact alphanumeric prefixes stripped after punctuation removal.
_COMPACT_PREFIXES = ('mixamorig', 'bip001', 'bip01', 'valvebiped', 'jbip', 'ccbase')

# MMD Japanese and Chinese digit stems using pure ASCII Unicode escapes.
_MMD_DIGIT_STEMS = (
    '\u89aa\u6307',  # Thumb ( digit 0 )
    '\u4eba\u6307',  # Index ( digit 1 )
    '\u4e2d\u6307',  # Middle ( digit 2 )
    '\u85ac\u6307',  # Ring ( digit 3 )
    '\u5c0f\u6307',  # Little ( digit 4 )
)
# Update intermediate  MMD DIGIT ALT STEMS state.
_MMD_DIGIT_ALT_STEMS = {
    '\u62c7\u6307': 0,
    '\u5927\u62c7\u6307': 0,
    '\u98df\u6307': 1,
    '\u4eba\u5dee\u6307': 1,
    '\u4e2d\u6307': 2,
    '\u65e0\u540d\u6307': 3,
    '\u7121\u540d\u6307': 3,
    '\u836f\u6307': 3,
    '\u5c0f\u62c7\u6307': 4,
}


# Normalize an English humanoid bone name into a compact lowercase alphanumeric token.
# Strips namespace colons and common rig prefixes across Bip001, Mixamo, Rigify, ARP, and VRM.
# Preserves deterministic matching without modifying any underlying Blender bone data.
def humanoid_bone_name(name):
    # Normalize full-width characters and strip leading namespace qualifiers.
    name = unicodedata.normalize('NFKC', str(name or '')).casefold().rsplit(':', 1)[-1]
    # Iteratively strip delimited prefixes such as DEF-, ORG-, c_, or J_Bip_.
    while True:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for prefix in _DELIMITED_PREFIXES:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if name.startswith(prefix):
                # Update intermediate name state.
                name = name[len(prefix):]
                break
        else:
            break
    # Collapse remaining punctuation so Bip001_L_Calf and Bip001LCalf normalize identically.
    compact = re.sub(r'[^a-z0-9]', '', name)
    # Iteratively strip compact vendor prefixes such as mixamorig or bip001.
    while True:
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for prefix in _COMPACT_PREFIXES:
            # Guard boundary conditions and branch on measured rig or mesh state.
            if compact.startswith(prefix):
                # Update intermediate compact state.
                compact = compact[len(prefix):]
                break
        else:
            break
    # Return computed geometry, transform state, or diagnostic summary.
    return compact


# Expand base stem names with left/right prefix and suffix variants when side is requested.
# Supports both single-letter ('l'/'r') and full-word ('left'/'right') lateral markers.
def humanoid_aliases(names, side=None):
    # Centerline joints have no lateral prefix or suffix variants.
    if side is None:
        # Return computed geometry, transform state, or diagnostic summary.
        return set(names)
    # Generate both prefix and suffix combinations for the requested side.
    sides = (side.lower(), 'left' if side == 'L' else 'right')
    # Return computed geometry, transform state, or diagnostic summary.
    return {
        candidate
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for name in names
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for suffix in sides
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for candidate in (suffix + name, name + suffix)
    }


# Disambiguate multiple matching deform bones on the same limb role (e.g. Bip001LCalf vs Bip001_L_Calf).
# Prefers the root-most candidate when one candidate is a direct or indirect ancestor of the others,
# because UE4/Kuro rigs attach twist sub-bones as children under the primary FK limb bone.
def _disambiguate_joint_candidates(candidates):
    # Return immediately when zero or one candidate matched.
    if len(candidates) <= 1:
        # Return computed geometry, transform state, or diagnostic summary.
        return candidates
    # Filter out candidates whose ancestor is already present in the candidate set.
    candidate_set = set(candidates)
    # Update intermediate roots state.
    roots = [
        bone for bone in candidates
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not any(parent in candidate_set for parent in bone.parent_recursive)
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(roots) == 1:
        # Return computed geometry, transform state, or diagnostic summary.
        return roots
    # Prefer candidates that actually carry deform descendants over leaf helper stubs.
    with_children = [
        bone for bone in (roots or candidates)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(child.bone.use_deform for child in bone.children_recursive)
    ]
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(with_children) == 1:
        # Return computed geometry, transform state, or diagnostic summary.
        return with_children
    # Return computed geometry, transform state, or diagnostic summary.
    return candidates


# Resolve a single deform PoseBone on a standard humanoid rig for the given anatomical role.
# Supports optional ancestor_of / descendant_of hierarchy filters for strict chain consistency.
def humanoid_joint(rig, role, side=None, *, descendant_of=None, ancestor_of=None):
    # Fetch primary and fallback stem tuples for the requested anatomical role.
    primary, fallback = HUMANOID_JOINTS[role]

    # Helper routine for match.
    # Preserves scene, rig, and mesh invariants without external state.
    # Safe to call standalone from custom Blender automation scripts.
    def match(stems):
        # Match deform pose bones whose normalized name belongs to the expanded alias set.
        names = humanoid_aliases(stems, side)
        # Update intermediate found state.
        found = [
            bone for bone in rig.pose.bones
            # Guard boundary conditions and branch on measured rig or mesh state.
            if bone.bone.use_deform
            and humanoid_bone_name(bone.name) in names
            and (descendant_of is None or descendant_of in bone.parent_recursive)
            and (ancestor_of is None or bone in ancestor_of.parent_recursive)
        ]
        # Return computed geometry, transform state, or diagnostic summary.
        return _disambiguate_joint_candidates(found)

    # Update intermediate candidates state.
    candidates = match(primary)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not candidates and fallback:
        # Update intermediate candidates state.
        candidates = match(fallback)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if len(candidates) != 1:
        # Update intermediate label state.
        label = f'{side} {role}' if side else role
        # Update intermediate found state.
        found = [bone.name for bone in candidates]
        raise ValueError(
            f'Expected one deform bone for {label} on {rig.name}, found {len(candidates)} ({found})'
        )
    # Return computed geometry, transform state, or diagnostic summary.
    return candidates[0]


# Discover bilateral (arm_chain, leg_chain) tuples for standard humanoid armatures.
def humanoid_limbs(rig):
    # Return computed geometry, transform state, or diagnostic summary.
    return [
        (
            humanoid_chain(rig, side, ('upper arm', 'forearm', 'hand')),
            humanoid_chain(rig, side, ('thigh', 'shin', 'foot')),
        )
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for side in ('L', 'R')
    ]


# Resolve an ordered parent-to-child sequence of humanoid limb roles on one side.
def humanoid_chain(rig, side, roles):
    # Update intermediate result state.
    result = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for role in roles:
        result.append(
            humanoid_joint(rig, role, side, descendant_of=result[-1] if result else None)
        )
    # Return computed geometry, transform state, or diagnostic summary.
    return result


# Build the lookup dictionary mapping normalized English finger bone aliases to (side, digit, segment).
# Covers Bip001 Finger0..42, Mixamo HandThumb1..3, Rigify f_index.01..03, VRM, and ValveBiped names.
def humanoid_finger_aliases():
    # Update intermediate lookup state.
    lookup = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in ('L', 'R'):
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for digit, stems in enumerate(HUMANOID_DIGITS):
            # Update intermediate segments state.
            segments = (
                ('metacarpal', 'proximal', 'distal')
                # Guard boundary conditions and branch on measured rig or mesh state.
                if digit == 0
                else ('proximal', 'intermediate', 'distal')
            )
            # Iterate deterministically over scene elements, bones, or vertex entries.
            for index, segment in enumerate(segments):
                # Update intermediate names state.
                names = {
                    prefix + stem + suffix
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for stem in stems
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for prefix in ('', 'hand')
                    # Iterate deterministically over scene elements, bones, or vertex entries.
                    for suffix in (str(index + 1), f'0{index + 1}', segment)
                }
                # Bip001 uses Finger0, Finger01, Finger02 .. Finger4, Finger41, Finger42.
                names.add(f'finger{digit}' if index == 0 else f'finger{digit}{index}')
                # UE4 / VRM variants occasionally use thumb_01_l .. pinky_03_r.
                for stem in stems:
                    names.add(f'{stem}0{index + 1}')
                    names.add(f'{stem}{index + 1}')
                # Iterate deterministically over scene elements, bones, or vertex entries.
                for alias in humanoid_aliases(names, side):
                    lookup[alias] = (side, digit, index)
    # Return computed geometry, transform state, or diagnostic summary.
    return lookup


# Update intermediate HUMANOID FINGER KEYS state.
HUMANOID_FINGER_KEYS = humanoid_finger_aliases()


# Map a bone or vertex-group name to (side, digit_index_0_to_4, segment_index_0_to_2) when it is a finger.
# Supports both English humanoid naming styles and Japanese/Chinese MMD finger names.
def humanoid_finger_key(name):
    # Update intermediate raw state.
    raw = unicodedata.normalize('NFKC', str(name or '')).strip()
    # Check standard English humanoid finger lookup first.
    english = HUMANOID_FINGER_KEYS.get(humanoid_bone_name(raw))
    # Guard boundary conditions and branch on measured rig or mesh state.
    if english is not None:
        # Return computed geometry, transform state, or diagnostic summary.
        return english
    # Check MMD finger naming patterns: optional Left/Right prefix + digit stem + 0..3 + optional .L/.R suffix.
    mmd_match = re.fullmatch(
        r'(\u5de6|\u53f3)?'
        r'(\u89aa\u6307|\u4eba\u6307|\u4e2d\u6307|\u85ac\u6307|\u5c0f\u6307|'
        r'\u62c7\u6307|\u5927\u62c7\u6307|\u98df\u6307|\u4eba\u5dee\u6307|'
        r'\u65e0\u540d\u6307|\u7121\u540d\u6307|\u836f\u6307|\u5c0f\u62c7\u6307)'
        r'([0-3])(?:[._-]?([LRlr]))?',
        raw,
    )
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not mmd_match:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    prefix, digit_text, level_text, suffix = mmd_match.groups()
    # Update intermediate side state.
    side = None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if suffix:
        # Update intermediate side state.
        side = suffix.upper()
    # Guard boundary conditions and branch on measured rig or mesh state.
    elif prefix == '\u5de6':
        # Update intermediate side state.
        side = 'L'
    # Guard boundary conditions and branch on measured rig or mesh state.
    elif prefix == '\u53f3':
        # Update intermediate side state.
        side = 'R'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if side not in ('L', 'R'):
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Guard boundary conditions and branch on measured rig or mesh state.
    if digit_text in _MMD_DIGIT_STEMS:
        # Update intermediate digit state.
        digit = _MMD_DIGIT_STEMS.index(digit_text)
    else:
        # Update intermediate digit state.
        digit = _MMD_DIGIT_ALT_STEMS.get(digit_text, -1)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if digit < 0:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # MMD thumb segments are numbered 0, 1, 2 while index..little are usually 1, 2, 3 (or 0, 1, 2).
    raw_level = int(level_text)
    # Update intermediate level state.
    level = raw_level if digit == 0 else (raw_level - 1 if raw_level >= 1 else 0)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not 0 <= level < 3:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Return computed geometry, transform state, or diagnostic summary.
    return (side, digit, level)


# Determine 'L' or 'R' for a hand PoseBone on a standard humanoid armature.
def humanoid_hand_side(hand):
    # Update intermediate name state.
    name = humanoid_bone_name(hand.name)
    # Update intermediate hand stems state.
    hand_stems = HUMANOID_JOINTS['hand'][0] + HUMANOID_JOINTS['hand'][1]
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for side in ('L', 'R'):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if name in humanoid_aliases(hand_stems, side):
            # Return computed geometry, transform state, or diagnostic summary.
            return side
    raise ValueError(f'Cannot determine the side of the hand bone {hand.name}')


# Discover the 5x3 finger PoseBone chains descending from a humanoid hand PoseBone.
def humanoid_fingers(hand):
    # Update intermediate side state.
    side = humanoid_hand_side(hand)
    # Update intermediate bones state.
    bones = [
        (bone, humanoid_finger_key(bone.name))
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for bone in hand.children_recursive
        # Guard boundary conditions and branch on measured rig or mesh state.
        if bone.bone.use_deform
    ]
    # Update intermediate result state.
    result = []
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for digit, stems in enumerate(HUMANOID_DIGITS):
        # Update intermediate chain state.
        chain = []
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for index in range(3):
            # Update intermediate parent state.
            parent = chain[-1] if chain else hand
            # Update intermediate candidates state.
            candidates = [
                bone for bone, key in bones
                # Guard boundary conditions and branch on measured rig or mesh state.
                if key == (side, digit, index) and parent in bone.parent_recursive
            ]
            # Update intermediate candidates state.
            candidates = _disambiguate_joint_candidates(candidates)
            # Guard boundary conditions and branch on measured rig or mesh state.
            if len(candidates) != 1:
                raise ValueError(
                    f'Expected one deform bone for {side} {stems[0]} segment {index + 1}, found {len(candidates)}'
                )
            chain.append(candidates[0])
        result.append(chain)
    # Return computed geometry, transform state, or diagnostic summary.
    return result


# Extract lateral side ('L', 'R', or None) from an arbitrary MMD or humanoid bone/group name.
def detect_lateral_side(name):
    # Update intermediate raw state.
    raw = unicodedata.normalize('NFKC', str(name or '')).strip()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not raw:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Explicit Blender / Rigify / Auto-Rig Pro trailing side suffixes (.L, .R, _L, _R, -L, -R).
    suffix_match = re.search(r'(?:[._\-\s])([LRlr])(?:\.\d+)?$', raw)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if suffix_match:
        # Return computed geometry, transform state, or diagnostic summary.
        return suffix_match.group(1).upper()
    # Explicit Japanese/Chinese MMD leading side markers (\u5de6 = Left, \u53f3 = Right).
    if raw.startswith('\u5de6'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'L'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if raw.startswith('\u53f3'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'R'
    # Bip001 / Mixamo / UE4 compact lateral prefixes or suffixes after vendor prefix removal.
    compact = humanoid_bone_name(raw)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if compact.startswith('left'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'L'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if compact.startswith('right'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'R'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if compact.endswith('left'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'L'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if compact.endswith('right'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'R'
    # Check Bip001LUpperArm / Bip001_L_Calf style tokens right after Bip001 removal.
    stripped_vendor = re.sub(
        r'^(?:mixamorig:|bip001[\s_]*|bip01[\s_]*|j_bip_[\s_]*|def[-_]|org[-_]|c_)',
        '',
        raw.casefold(),
    )
    lead_match = re.match(r'^([lr])(?:[_\s]|[a-z])', stripped_vendor)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if lead_match:
        token = stripped_vendor
        # Guard words like 'leg', 'lower', 'root', 'rib', 'ring' that naturally begin with l or r.
        if not token.startswith(('leg', 'low', 'lip', 'lid', 'root', 'rib', 'ring', 'ribbon')):
            # Return computed geometry, transform state, or diagnostic summary.
            return lead_match.group(1).upper()
    # Return computed geometry, transform state, or diagnostic summary.
    return None


# Classify a single bone or vertex-group name into a canonical semantic key across MMD and humanoid rigs.
# Returns keys such as 'pelvis', 'spine', 'spine1', 'spine2', 'neck', 'head',
# 'clavicle_L', 'upper_arm_L', 'upper_arm_twist_L', 'forearm_L', 'forearm_twist_L', 'hand_L',
# 'thigh_L', 'thigh_twist_L', 'calf_L', 'calf_twist_L', 'foot_L', 'toe_L', 'breast_L',
# or 'finger_L_0_0' .. 'finger_R_4_2', or None when the bone is a secondary cloth/hair/prop bone.
def classify_semantic_bone(name):
    raw = unicodedata.normalize('NFKC', str(name or '')).strip()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not raw:
        # Return computed geometry, transform state, or diagnostic summary.
        return None
    # Exclude IK target controllers and non-deforming pole/shadow targets up front.
    low_raw = raw.casefold()
    # Guard boundary conditions and branch on measured rig or mesh state.
    if 'ik' in low_raw or '\uff29\uff2b' in raw or low_raw.endswith(('target', 'pole', '\u5148')):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if not low_raw.startswith(('\u8db3\u5148', '\u5de6\u8db3\u5148', '\u53f3\u8db3\u5148')):
            # Return computed geometry, transform state, or diagnostic summary.
            return None

    # 1. Check 30 finger bones first (both English humanoid and MMD Japanese/Chinese).
    finger = humanoid_finger_key(raw)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if finger is not None:
        f_side, digit, seg = finger
        # Return computed geometry, transform state, or diagnostic summary.
        return f'finger_{f_side}_{digit}_{seg}'

    side = detect_lateral_side(raw)
    # Strip leading \u5de6/\u53f3 and trailing .L/.R/_L/_R to inspect clean MMD stems.
    mmd_stem = re.sub(r'(?:[._\-])([LRlr])(?:\.\d+)?$', '', raw)
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_stem.startswith(('\u5de6', '\u53f3')) and len(mmd_stem) > 1:
        mmd_stem = mmd_stem[1:]
    mmd_fold = mmd_stem.casefold()

    # 2. Match MMD centerline torso and head/neck stems (exclude non-deform Center/Groove roots).
    if mmd_fold in ('\u4e0b\u534a\u8eab', '\u8170'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'pelvis'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_fold in ('\u4e0a\u534a\u8eab',):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'spine'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_fold in ('\u4e0a\u534a\u8eab1',):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'spine1'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_fold in ('\u4e0a\u534a\u8eab2', '\u4e0a\u534a\u8eab3', '\u80f8\u4e0a'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'spine2'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_fold in ('\u9996', '\u9888', '\u9838'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'neck'
    # Guard boundary conditions and branch on measured rig or mesh state.
    if mmd_fold in ('\u982d', '\u5934', '\u982d\u90e8', '\u5934\u90e8'):
        # Return computed geometry, transform state, or diagnostic summary.
        return 'head'

    # 3. Match MMD bilateral limb, twist, toe, shoulder, and bust stems.
    if side in ('L', 'R'):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u80a9', '\u9396\u9aa8', '\u9501\u9aa8'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'clavicle_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u8155', '\u4e0a\u8155'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'upper_arm_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold.startswith(('\u8155\u6369', '\u8155\u637b')):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'upper_arm_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u3072\u3058', '\u8098', '\u524d\u8155'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'forearm_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold.startswith(('\u624b\u6369', '\u624b\u637b')):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'forearm_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u624b\u9996', '\u624b\u8155', '\u624b\u638c'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'hand_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u8db3d', '\u8db3', '\u5927\u817f', '\u817f'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'thigh_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u3072\u3056d', '\u3072\u3056', '\u819d', '\u5c0f\u817f', '\u811b'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'calf_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u8db3\u9996d', '\u8db3\u9996', '\u8e1d', '\u811a\u8e1d'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'foot_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u8db3\u5148ex', '\u3064\u307e\u5148', '\u8db3\u5148', '\u811a\u8dbe', '\u8dbe'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'toe_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if mmd_fold in ('\u80f8', '\u80f81', '\u80f82', '\u4e73', 'chest001', 'bone_chest001'):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'breast_{side}'

    # 4. Match English / game-engine humanoid and UE4 twist naming conventions.
    compact = humanoid_bone_name(raw)
    # Guard secondary cloth/hair/skirt/ribbon/face/eye bones from matching limb substrings.
    if any(
        tag in compact
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for tag in (
            'hair', 'skirt', 'qun', 'piao', 'ribbon', 'cape', 'cloak', 'cloth', 'dress',
            'sleeve', 'collar', 'eye', 'brow', 'lip', 'jaw', 'tongue', 'cheek',
            'weapon', 'prop', 'hulu',
        )
    ) or ('ear' in compact and 'forearm' not in compact):
        # Return computed geometry, transform state, or diagnostic summary.
        return None

    # Detect UE4 / Bip001 twist and corrective joint helpers explicitly before primary limbs.
    if side in ('L', 'R'):
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(tag in compact for tag in ('uparmtwist', 'upperarmtwist', 'armtwist')):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'upper_arm_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(tag in compact for tag in ('foretwist', 'forearmtwist', 'lowerarmtwist', 'wristtwist', 'elbow')):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if compact not in humanoid_aliases(('elbow',), side):
                # Return computed geometry, transform state, or diagnostic summary.
                return f'forearm_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(tag in compact for tag in ('thightwist', 'uplegtwist', 'upperlegtwist')):
            # Return computed geometry, transform state, or diagnostic summary.
            return f'thigh_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if any(tag in compact for tag in ('calftwist', 'shintwist', 'lowerlegtwist', 'kneetwist', 'knee')):
            # Guard boundary conditions and branch on measured rig or mesh state.
            if compact not in humanoid_aliases(('knee',), side):
                # Return computed geometry, transform state, or diagnostic summary.
                return f'calf_twist_{side}'
        # Guard boundary conditions and branch on measured rig or mesh state.
        if 'chest' in compact or 'breast' in compact or 'bust' in compact:
            # Return computed geometry, transform state, or diagnostic summary.
            return f'breast_{side}'

    # Centerline humanoid roles.
    for role in ('pelvis', 'spine2', 'spine1', 'spine', 'neck', 'head'):
        primary, fallback = HUMANOID_JOINTS[role]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if compact in primary:
            # Return computed geometry, transform state, or diagnostic summary.
            return role
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for role in ('pelvis', 'spine2', 'spine1', 'spine', 'neck', 'head'):
        _, fallback = HUMANOID_JOINTS[role]
        # Guard boundary conditions and branch on measured rig or mesh state.
        if compact in fallback:
            # Return computed geometry, transform state, or diagnostic summary.
            return role

    # Bilateral primary humanoid limb roles.
    if side in ('L', 'R'):
        role_map = (
            ('shoulder', f'clavicle_{side}'),
            ('upper arm', f'upper_arm_{side}'),
            ('forearm', f'forearm_{side}'),
            ('hand', f'hand_{side}'),
            ('thigh', f'thigh_{side}'),
            ('shin', f'calf_{side}'),
            ('foot', f'foot_{side}'),
            ('toe', f'toe_{side}'),
        )
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for joint_role, canonical_key in role_map:
            primary, _ = HUMANOID_JOINTS[joint_role]
            # Guard boundary conditions and branch on measured rig or mesh state.
            if compact in humanoid_aliases(primary, side):
                # Return computed geometry, transform state, or diagnostic summary.
                return canonical_key
        # Iterate deterministically over scene elements, bones, or vertex entries.
        for joint_role, canonical_key in role_map:
            _, fallback = HUMANOID_JOINTS[joint_role]
            # Guard boundary conditions and branch on measured rig or mesh state.
            if compact in humanoid_aliases(fallback, side):
                # Return computed geometry, transform state, or diagnostic summary.
                return canonical_key
    # Return computed geometry, transform state, or diagnostic summary.
    return None


# Resolve a complete dictionary of canonical semantic PoseBones on any humanoid or MMD Blender armature.
# Supports BONE_TO_GROUP numeric-named armatures via name_override_map or embedded mmt_bone_map_json.
# Prefers MMD deform D-bone leg chains (\u8db3D/\u3072\u3056D/\u8db3\u9996D) over IK driver chains and orders twist lists proximally.
def resolve_rig_semantic_bones(rig, name_override_map=None):
    # Guard boundary conditions and branch on measured rig or mesh state.
    if rig is None or getattr(rig, 'type', '') != 'ARMATURE':
        # Return computed geometry, transform state, or diagnostic summary.
        return {}
    override = dict(name_override_map or {})
    # Guard boundary conditions and branch on measured rig or mesh state.
    if not override:
        raw_json = rig.get('mmt_bone_map_json')
        # Guard boundary conditions and branch on measured rig or mesh state.
        if isinstance(raw_json, str) and raw_json:
            # Execute mutating or fallible Blender steps inside a rollback guard.
            try:
                loaded = json.loads(raw_json)
                # Guard boundary conditions and branch on measured rig or mesh state.
                if isinstance(loaded, dict):
                    override = {str(k): str(v) for k, v in loaded.items()}
            # Recover cleanly or propagate structured diagnostic errors to caller.
            except Exception:
                override = {}

    grouped = {}
    label_of = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for pbone in rig.pose.bones:
        # Resolve readable bone name when the armature uses numeric BONE_TO_GROUP naming.
        readable = override.get(pbone.name, pbone.name)
        mmd_j = getattr(getattr(pbone.bone, 'mmd_bone', None), 'name_j', '') or ''
        key = classify_semantic_bone(readable) or (classify_semantic_bone(mmd_j) if mmd_j else None)
        # Guard boundary conditions and branch on measured rig or mesh state.
        if key is None:
            continue
        label_of[pbone.name] = readable
        grouped.setdefault(key, []).append(pbone)

    resolved = {}
    # Iterate deterministically over scene elements, bones, or vertex entries.
    for key, candidates in grouped.items():
        # Keep twist chains as proximal-to-distal ordered lists of PoseBones.
        if '_twist_' in key:
            resolved[key] = sorted(candidates, key=lambda b: len(b.parent_recursive))
            continue
        # Prefer MMD \u4e0b\u534a\u8eab (LowerBody) over parent \u8170 (Waist) helper when both exist.
        if key == 'pelvis':
            lower_body = [
                b for b in candidates
                if '\u4e0b\u534a\u8eab' in label_of.get(b.name, b.name)
                or '\u4e0b\u534a\u8eab' in (getattr(getattr(b.bone, 'mmd_bone', None), 'name_j', '') or '')
            ]
            if lower_body:
                candidates = lower_body
        # Prefer MMD deform D-bones (\u8db3D, \u3072\u3056D, \u8db3\u9996D) over non-D IK bones when both exist.
        d_bones = [
            b for b in candidates
            # Guard boundary conditions and branch on measured rig or mesh state.
            if 'd.' in label_of.get(b.name, b.name).casefold()
            or label_of.get(b.name, b.name).casefold().endswith('d')
        ]
        pool = d_bones if d_bones else candidates
        # Prefer deform bones that carry child chains over disconnected empty stubs (e.g. dummy \u80a9 bones).
        deform_pool = [b for b in pool if b.bone.use_deform] or pool
        # Guard boundary conditions and branch on measured rig or mesh state.
        if key.startswith(('clavicle_', 'upper_arm_', 'forearm_', 'thigh_', 'calf_', 'spine')):
            connected = [b for b in deform_pool if len(b.children) > 0]
            # Guard boundary conditions and branch on measured rig or mesh state.
            if connected:
                deform_pool = connected
        disambiguated = _disambiguate_joint_candidates(deform_pool)
        # Tie-break deterministically by hierarchy depth (root-most primary FK bone first).
        disambiguated.sort(key=lambda b: (len(b.parent_recursive), b.name))
        resolved[key] = disambiguated[0]
    # Return computed geometry, transform state, or diagnostic summary.
    return resolved

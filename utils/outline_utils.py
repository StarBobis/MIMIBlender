"""Shared geometry weld with explicit per-game output semantics.

This module never builds indices or changes vertex ownership.
It receives the final structured vertices and the existing triangle indices.
Fields not selected by a game's outline policy remain byte-for-byte intact.
The caller opts in; legacy exports keep their previous implementation.
"""

import numpy


def validate_outline_layout(dtype, preset, options):
    # Validate before temporary model construction as well as direct buffer calls.
    # Opting into modern reconstruction must never silently write the wrong field.
    from ..i18n.i18n import tr
    target = 'TEXCOORD1' if preset == 'ZZMI' else 'COLOR' if preset == 'HIMI' and options.get('himi_target') == 'COLOR' else 'TANGENT'
    required = {'POSITION': 3, target: 4 if target == 'COLOR' else 2 if target == 'TEXCOORD1' else 3}
    if preset == 'ZZMI' or options.get('custom_normals'):
        required['NORMAL'] = 3
    if preset == 'ZZMI':
        required['TANGENT'] = 4
    for name, width in required.items():
        if name not in (dtype.names or ()) or not dtype.fields[name][0].shape or dtype.fields[name][0].shape[0] < width:
            raise ValueError(tr('Outline rebuild is missing a required vertex semantic'))
    if target == 'TEXCOORD1' and dtype.fields[target][0].base.kind != 'f':
        raise ValueError(tr('ZZMI outline rebuild requires floating TEXCOORD1'))
    return target


def unit_vectors(values):
    # Degenerate faces contribute zero instead of NaNs to neighboring welds.
    norms = numpy.linalg.norm(values, axis=1, keepdims=True)
    return values / numpy.where(norms > 0, norms, 1)


def weld_directions(positions, indices, precision=8, normals=None):
    # atan2 preserves obtuse interior angles, unlike abs-based arccos.
    # Group corners rather than vertices so split seams share the weld.
    indices = numpy.asarray(indices, dtype=numpy.int64).reshape(-1)
    if len(indices) % 3 or numpy.any(indices < 0) or numpy.any(indices >= len(positions)):
        from ..i18n.i18n import tr
        raise ValueError(tr('Outline rebuild requires valid triangle indices'))
    result = numpy.zeros((len(positions), 3), dtype=numpy.float64)
    if not len(indices):
        return result
    corners = positions[indices].reshape(-1, 3, 3)
    angles = []
    for corner in range(3):
        a = corners[:, (corner + 1) % 3] - corners[:, corner]
        b = corners[:, (corner + 2) % 3] - corners[:, corner]
        angles.append(numpy.arctan2(numpy.linalg.norm(numpy.cross(a, b), axis=1), numpy.einsum('ij,ij->i', a, b)))
    weights = numpy.stack(angles, axis=1).reshape(-1, 1)
    if normals is None:
        faces = unit_vectors(numpy.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]))
        directions = numpy.repeat(faces, 3, axis=0)
    else:
        # Custom normals are a deliberate opt-in, never an implicit fallback.
        directions = unit_vectors(normals[indices])
    groups, inverse = numpy.unique(numpy.round(positions[indices], precision), axis=0, return_inverse=True)
    accumulated = numpy.zeros((len(groups), 3), dtype=numpy.float64)
    numpy.add.at(accumulated, inverse, directions * weights)
    result[indices] = unit_vectors(accumulated[inverse])
    return result


def decode_direction(values):
    # Integer NORMAL/TANGENT fields have already passed the format packer.
    # Decode them once for math and encode once at the output boundary.
    dtype = values.dtype
    if dtype.kind == 'i':
        return numpy.maximum(values.astype(float) / numpy.iinfo(dtype).max, -1)
    if dtype.kind == 'u':
        return values.astype(float) / numpy.iinfo(dtype).max * 2 - 1
    return values.astype(float)


def encode_direction(values, dtype):
    if dtype.kind == 'u':
        return numpy.rint((numpy.clip(values, -1, 1) + 1) * .5 * numpy.iinfo(dtype).max).astype(dtype)
    if dtype.kind == 'i':
        return numpy.rint(numpy.clip(values, -1, 1) * numpy.iinfo(dtype).max).astype(dtype)
    return values.astype(dtype)


def rebuild_outline(vertices, indices, preset, options):
    # Work on a private structured buffer; never mutate the source mesh.
    vb = vertices.copy()
    names = vb.dtype.names or ()
    target = validate_outline_layout(vb.dtype, preset, options)
    if not len(vb):
        return vb
    normal = decode_direction(vb['NORMAL'])[:, :3] if 'NORMAL' in names else None
    weld = weld_directions(vb['POSITION'][:, :3].astype(float), indices,
                           int(options.get('precision', 8)), normal if options.get('custom_normals') else None)
    # Unreferenced vertices retain their original bytes, including loose points.
    used = numpy.unique(numpy.asarray(indices, dtype=numpy.int64).reshape(-1))
    field = vb[target]
    if target == 'COLOR':
        # COLOR is UNORM or float color, not a signed direction. Preserve alpha.
        rgb = (weld[used] + 1) * .5
        if field.dtype.kind in 'ui':
            rgb = numpy.rint(rgb * numpy.iinfo(field.dtype).max)
        field[used, :3] = rgb.astype(field.dtype)
    elif target == 'TANGENT':
        field[used, :3] = encode_direction(weld[used], field.dtype)
        if field.shape[1] >= 4:
            # Retain the established Unity export convention for tangent.w.
            w = decode_direction(field[used, 3])
            field[used, 3] = encode_direction(numpy.where(w >= 0, -1, 1), field.dtype)
    else:
        # Project into the exported smooth TBN basis, leaving TANGENT intact.
        tangent = decode_direction(vb['TANGENT'])
        tangent_xyz = unit_vectors(tangent[:, :3])
        # Match ZZMITangentUtils bitangent reconstruction: B = cross(N, T) * T_game.w.
        bitangent = numpy.cross(normal, tangent_xyz) * tangent[:, 3:4]
        projected = numpy.stack((numpy.einsum('ij,ij->i', weld, tangent_xyz), numpy.einsum('ij,ij->i', weld, bitangent)), axis=1)
        angle = numpy.degrees(numpy.arccos(numpy.clip(numpy.einsum('ij,ij->i', weld, normal), -1, 1)))
        projected[angle < float(options.get('gate', 10))] = 0
        field[used, :2] = projected[used].astype(field.dtype)
    return vb


def validate_exact_layout(dtype, preset, options):
    """Validate the fields the verified TANGENT rebuild reads and writes.

    The shared validator only guarantees POSITION and the target field.  The
    verified weld is stricter: it keys on float32 bit patterns, and both the
    stored-normal family and the AUTO measurement read NORMAL.
    """
    from ..i18n.i18n import tr
    from . import tangent_weld

    target = validate_outline_layout(dtype, preset, options)
    if target != 'TANGENT':
        raise ValueError(tr('The verified rebuild only writes the TANGENT field'))
    position_dtype = dtype.fields['POSITION'][0]
    # A field with a component count is a subarray dtype, so its own itemsize
    # is the whole row; the element type is the base of that subarray.
    element_dtype = position_dtype.base
    if element_dtype.kind != 'f' or element_dtype.itemsize != 4:
        raise ValueError(tr('The verified weld requires 32-bit float positions'))
    if options.get('policy') in (tangent_weld.POLICY_AUTO, tangent_weld.POLICY_HAIR,
                                 tangent_weld.POLICY_STORED_NORMAL):
        normal_field = dtype.fields.get('NORMAL')
        if normal_field is None or not normal_field[0].shape or normal_field[0].shape[0] < 3:
            raise ValueError(tr('The stored-normal TANGENT rebuild needs a NORMAL field'))
    return target


def rebuild_outline_exact(vertices, indices, preset, options):
    """Rebuild TANGENT with the verified bitwise weld rules.

    Only the GIMI preset reaches this path.  The shared rounding rebuild above
    is untouched, so every other preset and every saved blueprint keeps its
    previous bytes.

    ``options`` carries the per-Submesh policy resolved by
    ``blueprint/gimi_tangent_policy.resolve_options``:

    ``policy``
        one of ``tangent_weld.EXACT_POLICIES``.  ``KEEP`` writes nothing,
        ``AUTO`` measures the stored channel and picks the family that
        reproduces it, and ``HAIR`` keeps the imported channel whenever the
        mesh still carries one.
    ``weld`` / ``precision``
        the weld key; ``BITWISE`` is the verified one.
    ``w_mode``
        how the fourth component is written; the game stores ``-1.0``.
    ``reference``
        True only when the buffer's TANGENT really is the channel the game
        shipped, which the caller decides from the imported raw attribute.
    ``measure_only``
        score every candidate and write nothing, used by the Measure button.
    ``report_sink``
        a per-Submesh dict that receives the measurement.
    """
    from ..i18n.i18n import tr
    from . import tangent_weld

    vb = vertices.copy()
    names = vb.dtype.names or ()
    target = validate_exact_layout(vb.dtype, preset, options)
    if not len(vb):
        return vb

    index = numpy.asarray(indices, dtype=numpy.int64).reshape(-1)
    if len(index) % 3 or numpy.any(index < 0) or numpy.any(index >= len(vb)):
        raise ValueError(tr('Outline rebuild requires valid triangle indices'))
    triangles = index.reshape(-1, 3)
    used = numpy.unique(index)

    # The weld runs on the positions the export actually writes, so it stays
    # correct after the game-space rotation and after any edit the user made.
    positions = numpy.ascontiguousarray(vb['POSITION'][:, :3])
    field = vb[target]
    stored = decode_direction(field)
    normals = decode_direction(vb['NORMAL'])[:, :3] if 'NORMAL' in names else None

    policy = options.get('policy', tangent_weld.WEIGHTS[0])
    weld = options.get('weld', 'BITWISE')
    precision = int(options.get('precision', 8))
    w_mode = options.get('w_mode', 'GAME_MINUS_ONE')
    min_share = float(options.get('auto_min_share', 0.2))
    measure_only = bool(options.get('measure_only', False))
    reference = bool(options.get('reference', False))

    report = options.get('report_sink')
    if not isinstance(report, dict):
        report = {}
    report.update({
        'policy_requested': policy,
        'weld': weld,
        'w_mode': w_mode,
        'reference': reference,
        'vertices': int(len(vb)),
        'triangles': int(len(triangles)),
        'auto_min_share': min_share,
        'w_histogram': tangent_weld.stored_w_histogram(stored),
    })

    # Every candidate is scored the way the destination field can store it, so
    # the reported shares describe the bytes that will be written.  The weld
    # precision goes in as well, otherwise a coarse ROUNDED row would be scored
    # at the default precision and the report would describe other bytes.
    candidates = []
    best = None
    if reference and options.get('measure', True):
        # Measure geometric families for body; also measure stored_normal for hair.
        include_stored = (policy == tangent_weld.POLICY_HAIR)
        scored_normals = normals if include_stored else None
        measure_keys = tangent_weld.WELD_KEYS if policy in (tangent_weld.POLICY_AUTO, tangent_weld.POLICY_HAIR) else (weld,)
        candidates, best = tangent_weld.measure(
            positions, triangles, stored, stored_normals=scored_normals, weld_keys=measure_keys,
            precision=precision,
            quantize=lambda values: decode_direction(encode_direction(values, field.dtype)))

    chosen_policy = policy
    chosen_weld = weld
    written = True
    if policy == tangent_weld.POLICY_AUTO:
        if best is not None and best['exact'] >= min_share:
            chosen_policy = best['policy']
            chosen_weld = best['weld']
        else:
            # Force recalculate with default corner-angle weld when checked.
            chosen_policy = tangent_weld.WEIGHTS[0]
    elif policy == tangent_weld.POLICY_HAIR:
        # User explicitly opted to force-recalculate this Submesh when checked.
        if best is not None and best['exact'] >= min_share:
            chosen_policy = best['policy']
            chosen_weld = best['weld']
        else:
            chosen_policy = tangent_weld.WEIGHTS[0]
    # The weights follow the policy that was actually chosen, which AUTO may
    # have changed; a bare family name is its own weight mode.
    chosen_weights = chosen_policy
    if chosen_policy == tangent_weld.POLICY_STORED_NORMAL:
        chosen_weights = 'equal'
    elif chosen_policy == tangent_weld.POLICY_KEEP:
        written = False

    report.update({
        'policy_used': chosen_policy,
        'weights': chosen_weights,
        'weld': chosen_weld,
        'candidates': candidates,
        'best': best,
        'established': bool(best is not None and best['exact'] >= min_share),
        'written': bool(written and not measure_only),
    })
    if measure_only or not written:
        if candidates:
            report['positions'] = int(candidates[0]['positions'])
        return vb

    stats = {}
    directions = tangent_weld.welded_directions(
        positions, triangles, weights=chosen_weights, weld=chosen_weld, precision=precision,
        stored_normals=normals if chosen_policy == tangent_weld.POLICY_STORED_NORMAL else None,
        stats=stats)
    report['positions'] = int(stats.get('positions', 0))
    report['zero_sum_positions'] = int(stats.get('zero_sum_positions', 0))
    report['positions_without_triangles'] = int(stats.get('positions_without_triangles', 0))

    # Only the vertices the index buffer references are written; a loose point
    # keeps its imported bytes.
    field[used, :3] = encode_direction(directions[used], field.dtype)
    if field.shape[1] >= 4 and w_mode != 'KEEP_SOURCE':
        if w_mode == 'LEGACY_FLIP':
            # The historical export convention: negate whatever sign came in.
            source_w = decode_direction(field[used, 3])
            field[used, 3] = encode_direction(numpy.where(source_w >= 0, -1, 1), field.dtype)
        else:
            # The game stores -1.0 on this channel.
            field[used, 3] = encode_direction(numpy.full(len(used), -1.0), field.dtype)
    return vb


def exact_options_for_shape_key(options):
    """Return the option copy a shape-key morph must be rebuilt with.

    A morph has no channel of its own to measure, so AUTO reuses the family the
    base buffer ended up with, and the morph never overwrites the base report.
    """
    from . import tangent_weld

    resolved = dict(options or {})
    base_report = options.get('report_sink') if isinstance(options, dict) else None
    # AUTO and the hair preset both decide from data the morph does not have,
    # so both follow whatever the base buffer ended up with.
    if resolved.get('policy') in (tangent_weld.POLICY_AUTO, tangent_weld.POLICY_HAIR):
        used = (base_report or {}).get('policy_used')
        resolved['policy'] = used or tangent_weld.WEIGHTS[0]
    resolved['report_sink'] = {}
    resolved['reference'] = False
    resolved['measure'] = False
    resolved['measure_only'] = False
    return resolved


def game_tangent_uv_field(dtype):
    """Return the field that carries the first UV set, or None when absent.

    The semantic index of the first UV set is zero, so its field name is the
    bare semantic; the second spelling only covers a hand-written game type.
    """
    names = dtype.names or ()
    for candidate in ('TEXCOORD', 'TEXCOORD0'):
        if candidate in names:
            return candidate
    return None


# How a normalized integer UV field is scaled back to a float pair.  These are
# the exact divisors FormatUtils applies when it converts the same formats, so
# the rules read the UVs the export is about to write and not raw integers.
_UV_NORMALIZE_SCALE = {'u2': 65535.0, 'u1': 255.0, 'i2': 32767.0, 'i1': 127.0}


def game_tangent_uv_values(vb):
    """Return the first UV set of a packed buffer as float64, or None.

    A float field is read as it is and a UNORM or SNORM field is decoded with
    the divisor the export conversion uses.  A field that is neither carries no
    UV the rules could read, so it is refused instead of guessed.  A packed
    buffer cannot tell UNORM from a plain UINT of the same width; both are
    scaled here, which leaves every tangent unchanged because a uniform scale
    of both UV axes only rescales the weights.
    """
    name = game_tangent_uv_field(vb.dtype)
    if name is None:
        return None
    field = vb.dtype.fields[name][0]
    if not field.shape or field.shape[0] < 2:
        return None
    values = vb[name][:, :2].astype(numpy.float64)
    if field.base.kind == 'f':
        return values
    scale = _UV_NORMALIZE_SCALE.get(field.base.kind + str(field.base.itemsize))
    if scale is None:
        return None
    return values / scale


def game_tangent_uv_readable(dtype):
    """True when a layout carries a first UV set the rules can decode."""
    name = game_tangent_uv_field(dtype)
    if name is None:
        return False
    field = dtype.fields[name][0]
    if not field.shape or field.shape[0] < 2:
        return False
    return (field.base.kind == 'f'
            or (field.base.kind + str(field.base.itemsize)) in _UV_NORMALIZE_SCALE)


def validate_game_tangent_layout(dtype, preset, options):
    """Validate the fields the HI3 and HSR TANGENT rebuilds read and write.

    Both rules derive a tangent from the geometry, so they need more than the
    shared validator guarantees: a 32-bit float POSITION for the bitwise weld
    key, a NORMAL to orthogonalise against, and a TANGENT to write.  The target
    is always TANGENT here, whatever the blueprint-level outline target says,
    because a row of these nodes owns that field completely.

    A UV set is only required by the rules that read one: the UV-free families
    work from positions and normals, so a layout without TEXCOORD is not an
    error here.  A row that pins a UV-reading rule on such a layout is refused
    by :func:`rebuild_tangent_game` when it actually writes, with the same
    message this function used to raise.
    """
    from ..i18n.i18n import tr
    from . import himi_tangent, srmi_tangent

    module = himi_tangent if preset == 'HIMI' else srmi_tangent
    missing = tr('Outline rebuild is missing a required vertex semantic')
    position = dtype.fields.get('POSITION')
    if position is None or not position[0].shape or position[0].shape[0] < 3:
        raise ValueError(missing)
    # A field with a component count is a subarray dtype, so the element type
    # is the base of that subarray.
    if position[0].base.kind != 'f' or position[0].base.itemsize != 4:
        raise ValueError(tr('The verified weld requires 32-bit float positions'))
    normal = dtype.fields.get('NORMAL')
    if normal is None or not normal[0].shape or normal[0].shape[0] < 3:
        raise ValueError(tr('The stored-normal TANGENT rebuild needs a NORMAL field'))
    tangent = dtype.fields.get('TANGENT')
    if tangent is None or not tangent[0].shape or tangent[0].shape[0] < 3:
        raise ValueError(missing)
    # Only a pinned UV-reading rule can be refused this early: AUTO and REBUILD
    # resolve their family from the data, which happens on the real buffer.
    policy = (options or {}).get('policy')
    if policy in module.FAMILIES and module.needs_uv(policy) and not game_tangent_uv_readable(dtype):
        raise ValueError(tr('The TANGENT rebuild needs a TEXCOORD field'))
    return 'TANGENT'


def rebuild_tangent_game(vertices, indices, preset, options):
    """Rebuild TANGENT with the measured rules of the HI3 or the HSR preset.

    ``options`` carries the per-Submesh policy resolved by the preset's policy
    module:

    ``policy``
        one of that preset's policies.  A family name pins one rule; ``AUTO``
        and ``REBUILD`` both score the stored channel and write the best
        measured rule, or the default family when nothing could be scored.  The
        export never keeps the imported channel, so a stale ``KEEP`` is
        normalised to ``AUTO`` and still writes a generated channel.
    ``w_mode``
        how the fourth component is written; the default is the rule the
        measured family derives itself.  A stale ``KEEP_SOURCE`` is normalised
        to that default for the same reason: it would copy the imported sign.
    ``reference``
        True only when the buffer's TANGENT really is the channel the game
        shipped, which the caller decides from the imported raw attribute.
    ``measure``
        False when the node was told not to score the candidates.  Nothing is
        scored then, so the default family is written; the imported bytes are
        read for nothing else and never reach the output.
    ``measure_only``
        score every candidate and write nothing, used by the Measure button.
    ``report_sink``
        a per-Submesh dict that receives the measurement.
    ``uv_source``
        an optional packed buffer whose first UV set replaces the one of
        ``vertices``.  A shape-key morph carries only the Position-category
        streams, so its own UV field is zero-filled; the caller hands over the
        base rows of the same vertices, which are the UVs the game really uses
        for them.  It is a morph-only option: a morph has no channel of its own,
        so the caller passes it together with ``reference=False`` and
        ``measure=False``.  Handing it to a call that also scores candidates
        would score them on UVs the reference channel was not built from, so a
        rule could be credited for a match it did not derive.
    """
    from ..i18n.i18n import tr
    from . import himi_tangent, srmi_tangent, tangent_weld

    if preset not in ('HIMI', 'SRMI'):
        raise ValueError(tr('The verified rebuild only writes the TANGENT field'))
    module = himi_tangent if preset == 'HIMI' else srmi_tangent

    # Work on a private copy: the caller's buffer belongs to the export and a
    # measurement that writes nothing must leave it byte-identical.
    vb = vertices.copy()
    validate_game_tangent_layout(vb.dtype, preset, options)
    if not len(vb):
        return vb

    index = numpy.asarray(indices, dtype=numpy.int64).reshape(-1)
    if len(index) % 3 or numpy.any(index < 0) or numpy.any(index >= len(vb)):
        raise ValueError(tr('Outline rebuild requires valid triangle indices'))
    triangles = index.reshape(-1, 3)
    used = numpy.unique(index)

    # The rules run on the positions and UVs the export actually writes, so
    # they stay correct after the game-space rotation and after any edit.
    positions = numpy.ascontiguousarray(vb['POSITION'][:, :3])
    normals = decode_direction(vb['NORMAL'])[:, :3]
    # A mesh without a readable UV set is not an error: the UV-free families
    # work from positions and normals.  Only the rules that read a UV set are
    # narrowed out below.  A morph buffer carries only the Position-category
    # streams, so the caller can hand over the base rows of the same vertices;
    # those are the UVs the game really uses for them.
    uv_source = options.get('uv_source')
    uvs = game_tangent_uv_values(vb if uv_source is None else uv_source)
    field = vb['TANGENT']
    # The stored channel is decoded once here and used only as the reference the
    # candidates are scored against.  No byte of it is written back.
    stored = decode_direction(field)

    # A stale row or an old option dict may still name the two modes that used
    # to copy the imported channel.  They are normalised here instead of being
    # honoured, because the export has to leave with an algorithm-derived one.
    policy = options.get('policy', module.POLICY_AUTO)
    if policy == module.POLICY_KEEP:
        policy = module.POLICY_AUTO
    w_mode = options.get('w_mode', module.W_MODES[0])
    if w_mode == module.W_KEEP_SOURCE:
        w_mode = module.W_MODES[0]
    min_share = float(options.get('auto_min_share', module.DEFAULT_MIN_SHARE))
    measure_only = bool(options.get('measure_only', False))
    reference = bool(options.get('reference', False))

    # The slot family is read from the channel itself, so the node can say
    # whether a Submesh stores a tangent or a borrowed outline normal - and so
    # the rule that goes out can be one that derives the same kind of vector.
    slot = module.classify_slot(stored, normals) if reference else ''

    # A caller without a sink still gets a report; it is simply discarded, so
    # the code below never has to test for one.
    report = options.get('report_sink')
    if not isinstance(report, dict):
        report = {}
    report.update({
        'policy_requested': policy,
        'w_mode': w_mode,
        'reference': reference,
        'vertices': int(len(vb)),
        # How many of those vertices a candidate is actually scored on.
        'scored': int(len(used)),
        'triangles': int(len(triangles)),
        'auto_min_share': min_share,
        'slot': slot,
        'w_histogram': tangent_weld.stored_w_histogram(stored),
        # A rule that cannot derive a direction for a vertex never writes a zero
        # vector: that vertex takes its own normal instead.  Both counters report
        # that one event - how many rows had no direction, and how many of them
        # took the fallback - and they stay zero on a path that writes nothing.
        'undefined_directions': 0,
        'normal_fallback_directions': 0,
    })

    # Every candidate is scored the way the destination field can store it, so
    # the reported shares describe the bytes that will be written.  Only the
    # vertices the index buffer references are scored: a loose point left behind
    # by an edit carries no channel to compare and would otherwise lower every
    # share, while a real game mesh references all of its vertices anyway.
    # Turning measuring off is not the same as having no imported channel: both
    # write the default rule now, but the report still has to tell them apart.
    measure_enabled = bool(options.get('measure', True))
    candidates = []
    best = None
    if reference and measure_enabled:
        # Dropping the unreferenced vertices cannot change any scored value,
        # because no corner accumulates into them.
        remap = numpy.full(len(vb), -1, dtype=numpy.int64)
        remap[used] = numpy.arange(len(used), dtype=numpy.int64)
        # Without a readable UV set only the rules that need none are scored,
        # so a mesh that carries no UV is measured instead of refused.  The
        # module also drops a rule its interpreter cannot build, which is how
        # the HI3 source-polygon rule stays out of an offline measurement.
        available = module.available_families(uvs)
        candidates, best = module.measure(
            positions[used], normals[used],
            None if uvs is None else uvs[used], remap[triangles], stored[used],
            quantize=lambda values: decode_direction(encode_direction(values, field.dtype)),
            families=available)

    # The export never keeps the imported channel.  A row that pins a family
    # writes it; every other policy resolves the family from the data and writes
    # that too, so the only thing left to decide is which rule goes out.  The
    # measurement ranks every family by how well it reproduces the channel, but
    # a family that derives the other kind of vector would write a normal where
    # the shader reads a tangent (or a tangent where the outline shader reads a
    # normal), so the rule that goes out is the best one whose output kind
    # matches the slot.  The overall best stays in the report.  The measurement
    # still says whether that rule reproduces the channel - that is what
    # ``established`` reports - but it no longer gates the write.  A mesh whose
    # slot stores a tangent but carries no readable UV set has no rule of that
    # kind to build at all; the fallback below writes one of the other kind and
    # the report says so through ``kind_mismatch``.
    default_family = module.default_family() if preset == 'SRMI' and hasattr(module, 'default_family') else module.DEFAULT_FAMILY
    slot_best = module.pick_for_slot(candidates, slot) if candidates else None
    if policy in module.FAMILIES:
        chosen = policy
    else:
        chosen = slot_best['family'] if slot_best is not None else default_family

    # A rule that reads a UV set cannot be built on a mesh that carries none.
    # An explicit pin is a configuration error and stays a loud failure, but a
    # row that resolves its rule from the data takes a rule this mesh really
    # supports instead of taking the whole export down.
    uv_missing = bool(uvs is None and module.needs_uv(chosen))
    if uv_missing and policy not in module.FAMILIES:
        buildable = module.available_families(uvs)
        if default_family in buildable:
            chosen = default_family
        elif buildable:
            chosen = buildable[0]
        else:
            # No rule at all can be derived from this layout, so refusing is the
            # only honest answer left.
            raise ValueError(tr('The TANGENT rebuild needs a TEXCOORD field'))
        uv_missing = False

    # Two ways the rule that goes out can derive the other kind of vector than
    # the slot stores: the user pinned such a rule, or the slot stores a tangent
    # while the buffer carries no UV set, so no rule of that kind can be built.
    # Either way the report says so instead of leaving the row looking consistent.
    allowed = module.families_for_slot(slot)
    kind_mismatch = bool(allowed is not None and chosen not in allowed)

    # The report is completed before any early return, so a measurement that
    # writes nothing still tells the node what it found.
    report.update({
        'policy_used': chosen,
        'candidates': candidates,
        'best': best,
        # The row an unpinned export really writes: the best candidate whose
        # output kind matches the slot, which is not always the overall best.
        'best_for_slot': slot_best,
        # True when no rule of the slot's own kind could be built, so the rule
        # that went out derives the other kind of vector.
        'kind_mismatch': kind_mismatch,
        'established': bool(slot_best is not None and slot_best['exact'] >= min_share),
        # A refusal below writes nothing, so the report must not claim it did.
        'written': bool(not measure_only and not uv_missing),
        # A report that scored nothing because measuring was switched off must
        # never be read as "this mesh carries no imported channel".
        'measure_disabled': bool(reference and not measure_enabled),
        # True when the resolved rule needed a UV set this mesh does not have.
        'uv_missing': uv_missing,
    })
    if measure_only:
        return vb

    # Nothing above needs a UV set, but the rule that was chosen may: a pinned
    # UV-reading family on a mesh that carries no readable UV is the one case
    # that really cannot be built, and it says so instead of writing nonsense.
    if uv_missing:
        raise ValueError(tr('The TANGENT rebuild needs a TEXCOORD field'))
    # The fourth component is derived by the rule as well: handing the stored
    # sign to the rebuild would copy a byte of the imported channel into the
    # export, which is exactly what this path no longer does.
    generated = module.rebuild(positions, normals, uvs, triangles, chosen, w_mode=w_mode)
    # A rule can leave a vertex with no direction at all.  A UV-degenerate
    # triangle contributes nothing, so a vertex whose every incident triangle is
    # degenerate has no UV derivative, and a weld group whose weighted sum
    # cancels can fall back to a zero-area face normal.  A zero vector is not a
    # tangent, so such a vertex takes the vertex's own normal - the only
    # direction this buffer still carries that no rule has to derive.  The
    # measurement above still scored those rows as not reproduced, so a rule is
    # never credited for bytes it did not derive.  Both events are counted in
    # the report.
    direction = generated[:, :3]
    undefined = numpy.linalg.norm(direction, axis=1) <= 1e-12
    report.update({
        'undefined_directions': int(undefined.sum()),
        'normal_fallback_directions': int(undefined.sum()),
    })
    # Every row of the buffer is written, not only the ones the index buffer
    # references: a row left alone would still carry the imported bytes, and the
    # export no longer keeps any of them.  A rule has no direction for a row no
    # triangle touches, so that row takes the vertex normal like any other
    # undefined row, and the rule still derives its sign.
    rows = numpy.arange(len(vb))
    values = numpy.array(direction[rows], dtype=numpy.float64, copy=True)
    undefined_rows = undefined[rows]
    if undefined_rows.any():
        normal_length = numpy.linalg.norm(normals[rows], axis=1, keepdims=True)
        values[undefined_rows] = (normals[rows] / numpy.maximum(normal_length, 1e-20))[undefined_rows]
    field[rows, :3] = encode_direction(values, field.dtype)
    if field.shape[1] >= 4 and generated.shape[1] >= 4:
        field[rows, 3] = encode_direction(generated[rows, 3], field.dtype)
    if field.shape[1] > 4:
        # No game layout stores more than four components, but a field that does
        # must not keep the imported bytes in the ones no rule derives.
        field[rows, 4:] = 0
    return vb


def _apply_normal_fallback(direction, normals):
    """Replace zero-length directions with normalized vertex normals."""
    out = numpy.array(direction, dtype=numpy.float64, copy=True)
    undefined = numpy.linalg.norm(out, axis=1) <= 1e-12
    if undefined.any():
        nlen = numpy.linalg.norm(normals, axis=1, keepdims=True)
        n_unit = normals / numpy.maximum(nlen, 1e-20)
        out[undefined] = n_unit[undefined]
    return out


def _encode_color_normal(directions, dtype):
    """Encode unit smooth normals into COLOR.rgb [0, 1] preserving integer ranges."""
    rgb01 = numpy.clip(numpy.asarray(directions, dtype=numpy.float64)[:, :3] * 0.5 + 0.5, 0.0, 1.0)
    if dtype.kind == 'u':
        return numpy.rint(rgb01 * numpy.iinfo(dtype).max).astype(dtype)
    if dtype.kind == 'i':
        return numpy.rint(numpy.clip(directions[:, :3], -1.0, 1.0) * numpy.iinfo(dtype).max).astype(dtype)
    return rgb01.astype(dtype)


def rebuild_himi_preset(vertices, indices, preset_mode, options=None):
    """Rebuild HI3 TANGENT (and 2.0 COLOR.rgb outline normals) for a simple preset."""
    from ..i18n.i18n import tr
    from . import himi_tangent

    if preset_mode not in himi_tangent.SIMPLE_PRESETS:
        raise ValueError("unknown HI3 simple preset %r" % (preset_mode,))

    options = options or {}
    vb = vertices.copy()
    validate_game_tangent_layout(vb.dtype, 'HIMI', {'policy': preset_mode})
    if not len(vb):
        return vb

    index = numpy.asarray(indices, dtype=numpy.int64).reshape(-1)
    if len(index) % 3 or numpy.any(index < 0) or numpy.any(index >= len(vb)):
        raise ValueError(tr('Outline rebuild requires valid triangle indices'))
    triangles = index.reshape(-1, 3)

    positions = numpy.ascontiguousarray(vb['POSITION'][:, :3])
    normals = decode_direction(vb['NORMAL'])[:, :3]
    uv_source = options.get('uv_source')
    uvs = game_tangent_uv_values(vb if uv_source is None else uv_source)

    field = vb['TANGENT']
    if preset_mode == himi_tangent.PRESET_1_0:
        smooth = _apply_normal_fallback(
            himi_tangent.smooth_outline_normal(positions, triangles, uvs), normals)
        field[:, :3] = encode_direction(smooth, field.dtype)
        if field.shape[1] >= 4:
            field[:, 3] = encode_direction(numpy.full(len(vb), -1.0), field.dtype)
        if field.shape[1] > 4:
            field[:, 4:] = 0
        return vb

    # PRESET_2_0 and PRESET_2_0_TANGENT_ONLY both write Unity ImportMeshUtility PART2 tangents.
    if uvs is None:
        raise ValueError(tr('The TANGENT rebuild needs a TEXCOORD field'))
    generated = himi_tangent.tangents_part2(positions, normals, uvs, triangles)
    tan_xyz = _apply_normal_fallback(generated[:, :3], normals)
    field[:, :3] = encode_direction(tan_xyz, field.dtype)
    if field.shape[1] >= 4:
        w_out = numpy.where(numpy.linalg.norm(generated[:, :3], axis=1) <= 1e-12, 1.0, generated[:, 3])
        field[:, 3] = encode_direction(w_out, field.dtype)
    if field.shape[1] > 4:
        field[:, 4:] = 0

    if (preset_mode == himi_tangent.PRESET_2_0
            and not options.get('skip_color', False)
            and 'COLOR' in (vb.dtype.names or ())
            and vb['COLOR'].ndim == 2
            and vb['COLOR'].shape[1] >= 3):
        color_field = vb['COLOR']
        smooth = _apply_normal_fallback(
            himi_tangent.smooth_outline_normal(positions, triangles, uvs), normals)
        color_field[:, :3] = _encode_color_normal(smooth, color_field.dtype)

    return vb


def game_options_for_shape_key(options, preset):
    """Return the option copy a shape-key morph must be rebuilt with.

    A morph has no channel of its own to measure, so AUTO and REBUILD follow
    the family the base buffer ended up with.  A base always writes a family, so
    the morph always has one to follow; without a base report the default family
    is used, because a morph must not export an imported channel either.
    """
    from . import himi_tangent, srmi_tangent

    module = himi_tangent if preset == 'HIMI' else srmi_tangent
    resolved = dict(options or {})
    if preset == 'HIMI' and resolved.get('policy') in himi_tangent.SIMPLE_PRESETS:
        resolved['skip_color'] = True
        resolved['report_sink'] = {}
        resolved['reference'] = False
        resolved['measure'] = False
        resolved['measure_only'] = False
        return resolved

    base_report = resolved.get('report_sink') if isinstance(options, dict) else None
    if resolved.get('policy') in (module.POLICY_AUTO, module.POLICY_REBUILD):
        used = (base_report or {}).get('policy_used')
        fallback = module.default_family() if preset == 'SRMI' and hasattr(module, 'default_family') else module.DEFAULT_FAMILY
        # A report written before the keep option was removed may still name it,
        # and an empty one says nothing, so both fall back to the default rule.
        resolved['policy'] = (fallback if used in (None, '', module.POLICY_KEEP)
                              else used)
    # A fresh sink keeps the morph from overwriting the report the node shows.
    resolved['report_sink'] = {}
    resolved['reference'] = False
    resolved['measure'] = False
    resolved['measure_only'] = False
    return resolved


def rebuild_outline_for_options(vertices, indices, preset, options):
    """Dispatch one rebuild to the verified path of its preset or to the shared one."""
    from . import tangent_weld
    from . import himi_tangent, srmi_tangent

    policy = (options or {}).get('policy')
    if preset == 'GIMI' and tangent_weld.is_exact_policy(policy):
        return rebuild_outline_exact(vertices, indices, preset, options)
    if preset == 'HIMI' and policy in himi_tangent.SIMPLE_PRESETS:
        return rebuild_himi_preset(vertices, indices, policy, options)
    # The HI3 and HSR rules were measured on their own games, so another preset
    # keeps the shared rebuild even if a stale blueprint still carries the rows.
    if preset == 'HIMI' and policy in himi_tangent.POLICIES:
        return rebuild_tangent_game(vertices, indices, preset, options)
    if preset == 'SRMI' and policy in srmi_tangent.POLICIES:
        return rebuild_tangent_game(vertices, indices, preset, options)
    return rebuild_outline(vertices, indices, preset, options)

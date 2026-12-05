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
        # The existing Unity packer negates Blender's bitangent sign in w.
        bitangent = numpy.cross(normal, tangent_xyz) * -tangent[:, 3:4]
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
        # AUTO and the hair preset both score every family, because both need
        # the measurement to tell the user what the data supports.
        scored = policy in (tangent_weld.POLICY_AUTO, tangent_weld.POLICY_HAIR)
        measure_keys = tangent_weld.WELD_KEYS if scored else (weld,)
        candidates, best = tangent_weld.measure(
            positions, triangles, stored, stored_normals=normals, weld_keys=measure_keys,
            precision=precision,
            quantize=lambda values: decode_direction(encode_direction(values, field.dtype)))

    chosen_policy = policy
    chosen_weld = weld
    written = True
    if policy == tangent_weld.POLICY_AUTO:
        if best is None:
            # No usable reference channel: fall back to the default family.
            chosen_policy = tangent_weld.WEIGHTS[0]
        elif best['exact'] >= min_share:
            chosen_policy = best['policy']
            chosen_weld = best['weld']
        else:
            # Nothing reproduces this channel.  It may be a real tangent, or
            # the geometry may have changed; either way the imported bytes are
            # kept instead of being replaced by a rule the data does not
            # support.  The report says so and the user can pin a family.
            chosen_policy = tangent_weld.POLICY_KEEP
    elif policy == tangent_weld.POLICY_HAIR:
        # The hair preset never rebuilds a channel the mesh still carries: the
        # measured hair channels are authored and take contributions from faces
        # that are not shipped, so a rebuild would replace shipped data with an
        # approximation.  The measurement still runs, so the row can say which
        # rule would have reproduced it.  Without an imported channel there is
        # nothing to keep, and the default family is written instead.
        chosen_policy = tangent_weld.POLICY_KEEP if reference else tangent_weld.WEIGHTS[0]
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


def rebuild_outline_for_options(vertices, indices, preset, options):
    """Dispatch one rebuild to the verified GIMI path or to the shared path."""
    from . import tangent_weld

    # The verified policy was measured on GIMI only, so another preset keeps
    # the shared rebuild even if a stale blueprint still carries the rows.
    if preset == 'GIMI' and tangent_weld.is_exact_policy((options or {}).get('policy')):
        return rebuild_outline_exact(vertices, indices, preset, options)
    return rebuild_outline(vertices, indices, preset, options)

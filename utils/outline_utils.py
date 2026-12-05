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

    A UV set is only required by the rules that read one: ``KEEP`` writes
    nothing at all and the UV-free families work from positions and normals, so
    a layout without TEXCOORD is not an error here.  A row that pins a
    UV-reading rule on such a layout is refused by :func:`rebuild_tangent_game`
    when it actually writes, with the same message this function used to raise.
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
        one of that preset's policies.  ``KEEP`` writes nothing, ``AUTO``
        measures the stored channel and only rebuilds when a rule reproduces
        it, ``REBUILD`` always writes, and a family name pins one rule.
    ``w_mode``
        how the fourth component is written; the default is the rule the
        measured family derives itself.
    ``reference``
        True only when the buffer's TANGENT really is the channel the game
        shipped, which the caller decides from the imported raw attribute.
    ``measure``
        False when the node was told not to score the candidates.  With a
        reference channel that is not the same as having none: AUTO then keeps
        the imported bytes instead of replacing them with the default family.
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
    # policy that decides to keep the channel must leave it byte-identical.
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
    # A mesh without a readable UV set is not an error: KEEP writes nothing and
    # the UV-free families work from positions and normals.  Only the rules
    # that read a UV set are narrowed out below.  A morph buffer carries only
    # the Position-category streams, so the caller can hand over the base rows
    # of the same vertices; those are the UVs the game really uses for them.
    uv_source = options.get('uv_source')
    uvs = game_tangent_uv_values(vb if uv_source is None else uv_source)
    field = vb['TANGENT']
    # The stored channel is decoded once here and used both as the reference
    # the candidates are scored against and as the source of the fourth
    # component a KEEP_SOURCE row preserves.
    stored = decode_direction(field)

    policy = options.get('policy', module.POLICY_AUTO)
    w_mode = options.get('w_mode', module.W_MODES[0])
    min_share = float(options.get('auto_min_share', module.DEFAULT_MIN_SHARE))
    measure_only = bool(options.get('measure_only', False))
    reference = bool(options.get('reference', False))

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
        # The slot family is read from the channel itself, so the node can say
        # whether a Submesh stores a tangent or a borrowed outline normal.
        'slot': module.classify_slot(stored, normals) if reference else '',
        'w_histogram': tangent_weld.stored_w_histogram(stored),
        # A rule that cannot derive a direction for a vertex never writes a zero
        # vector; these three counters say how often that happened and what the
        # vertex received instead.  They stay zero on a path that writes nothing.
        'undefined_directions': 0,
        'kept_buffer_directions': 0,
        'normal_fallback_directions': 0,
    })

    # Every candidate is scored the way the destination field can store it, so
    # the reported shares describe the bytes that will be written.  Only the
    # vertices the index buffer references are scored: a loose point left behind
    # by an edit carries no channel to compare and would otherwise lower every
    # share, while a real game mesh references all of its vertices anyway.
    # Turning measuring off is not the same as having no imported channel: a row
    # that was not allowed to look at the bytes must never replace them.
    measure_enabled = bool(options.get('measure', True))
    candidates = []
    best = None
    if reference and measure_enabled:
        # Dropping the unreferenced vertices cannot change any scored value,
        # because no corner accumulates into them.
        remap = numpy.full(len(vb), -1, dtype=numpy.int64)
        remap[used] = numpy.arange(len(used), dtype=numpy.int64)
        # Without a readable UV set only the rules that need none are scored,
        # so a mesh that carries no UV is measured instead of refused.
        available = module.FAMILIES if uvs is not None else module.uv_free_families()
        candidates, best = module.measure(
            positions[used], normals[used],
            None if uvs is None else uvs[used], remap[triangles], stored[used],
            quantize=lambda values: decode_direction(encode_direction(values, field.dtype)),
            families=available)

    # A policy that names a family writes it; AUTO and REBUILD resolve the
    # family first, and KEEP leaves the imported bytes alone.
    chosen = policy
    written = True
    if policy == module.POLICY_AUTO:
        if reference and not measure_enabled:
            # The node was told not to measure, so there is no evidence to
            # rebuild from.  AUTO promises to replace the channel only when a
            # rule reproduces it, so the imported bytes stay exactly as they
            # are; the report says why instead of blaming the data.
            chosen = module.POLICY_KEEP
            written = False
        elif best is None:
            # No usable reference channel: fall back to the default family.
            chosen = module.DEFAULT_FAMILY
        elif best['exact'] >= min_share:
            chosen = best['family']
        else:
            # Nothing reproduces this channel.  It may be a borrowed outline
            # normal, or the geometry may have changed; either way the imported
            # bytes are kept instead of being replaced by a rule the data does
            # not support.  The report says so and the user can pin a family.
            chosen = module.POLICY_KEEP
            # Nothing may be written here: KEEP is a policy, not a family, so
            # the rebuild below would be asked for a family that does not exist.
            written = False
    elif policy == module.POLICY_REBUILD:
        # The user asked for a rebuild, so the best measured rule is written
        # even when it does not reach the share AUTO would require.
        chosen = best['family'] if best is not None else module.DEFAULT_FAMILY
    elif policy == module.POLICY_KEEP:
        written = False

    # A rule that reads a UV set cannot be built on a mesh that carries none.
    # An explicit pin is a configuration error and stays a loud failure, but a
    # row that resolves its rule from the data must never take the whole export
    # down: it keeps the buffer and says why.
    uv_missing = bool(uvs is None and module.needs_uv(chosen))
    if uv_missing and policy in (module.POLICY_AUTO, module.POLICY_REBUILD):
        chosen = module.POLICY_KEEP
        written = False

    # The report is completed before any early return, so a measurement that
    # writes nothing still tells the node what it found.
    report.update({
        'policy_used': chosen,
        'candidates': candidates,
        'best': best,
        'established': bool(best is not None and best['exact'] >= min_share),
        'written': bool(written and not measure_only),
        # A report that scored nothing because measuring was switched off must
        # never be read as "this mesh carries no imported channel".
        'measure_disabled': bool(reference and not measure_enabled),
        # True when the resolved rule needed a UV set this mesh does not have.
        'uv_missing': uv_missing,
    })
    if measure_only or not written:
        return vb

    # Nothing above needs a UV set, but the rule that was chosen may: a pinned
    # UV-reading family on a mesh that carries no readable UV is the one case
    # that really cannot be built, and it says so instead of writing nonsense.
    if uv_missing:
        raise ValueError(tr('The TANGENT rebuild needs a TEXCOORD field'))
    # A morph or an edited mesh has no shipped sign to keep, so KEEP_SOURCE
    # falls back to the rule itself when the field carries no fourth component.
    source_w = stored[:, 3] if stored.shape[1] >= 4 else None
    generated = module.rebuild(positions, normals, uvs, triangles, chosen,
                               w_mode=w_mode, source_w=source_w)
    # A rule can leave a vertex with no direction at all.  A UV-degenerate
    # triangle contributes nothing, so a vertex whose every incident triangle is
    # degenerate has no UV derivative, and a weld group whose weighted sum
    # cancels can fall back to a zero-area face normal.  A zero vector is not a
    # tangent, so such a vertex keeps the direction the buffer already carries -
    # the imported channel on a mesh that has one - and only falls back to the
    # vertex's own normal when the buffer carries none.  The measurement above
    # still scored those rows as not reproduced, so a rule is never credited for
    # bytes it did not derive.  Both events are counted in the report.
    direction = generated[:, :3]
    undefined = numpy.linalg.norm(direction, axis=1) <= 1e-12
    kept = undefined & (numpy.linalg.norm(stored[:, :3], axis=1) > 1e-12)
    invented = undefined & ~kept
    report.update({
        'undefined_directions': int(undefined[used].sum()),
        'kept_buffer_directions': int(kept[used].sum()),
        'normal_fallback_directions': int(invented[used].sum()),
    })
    # Only the vertices the index buffer references are written, and a vertex
    # that keeps the buffer's own direction is left byte-identical instead of
    # being decoded and encoded again.
    rows = used[~kept[used]]
    values = numpy.array(direction[rows], dtype=numpy.float64, copy=True)
    invented_rows = invented[rows]
    if invented_rows.any():
        normal_length = numpy.linalg.norm(normals[rows], axis=1, keepdims=True)
        values[invented_rows] = (normals[rows] / numpy.maximum(normal_length, 1e-20))[invented_rows]
    field[rows, :3] = encode_direction(values, field.dtype)
    if field.shape[1] >= 4 and generated.shape[1] >= 4:
        field[rows, 3] = encode_direction(generated[rows, 3], field.dtype)
    return vb


def game_options_for_shape_key(options, preset):
    """Return the option copy a shape-key morph must be rebuilt with.

    A morph has no channel of its own to measure, so AUTO and REBUILD follow
    the family the base buffer ended up with, and a base that kept its imported
    bytes keeps them in the morph too.
    """
    from . import himi_tangent, srmi_tangent

    module = himi_tangent if preset == 'HIMI' else srmi_tangent
    resolved = dict(options or {})
    base_report = resolved.get('report_sink') if isinstance(options, dict) else None
    if resolved.get('policy') in (module.POLICY_AUTO, module.POLICY_REBUILD):
        # Without a base report nothing was measured, so the safe answer is to
        # keep whatever the morph buffer already carries.
        resolved['policy'] = (base_report or {}).get('policy_used') or module.POLICY_KEEP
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
    # The HI3 and HSR rules were measured on their own games, so another preset
    # keeps the shared rebuild even if a stale blueprint still carries the rows.
    if preset == 'HIMI' and policy in himi_tangent.POLICIES:
        return rebuild_tangent_game(vertices, indices, preset, options)
    if preset == 'SRMI' and policy in srmi_tangent.POLICIES:
        return rebuild_tangent_game(vertices, indices, preset, options)
    return rebuild_outline(vertices, indices, preset, options)

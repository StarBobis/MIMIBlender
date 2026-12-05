"""Honkai Impact 3rd TANGENT channel: the measured rules and the measurement.

What the channel is
-------------------
On HI3 character meshes the ``TANGENT`` slot holds **two different things**, and
which one a mesh carries is a property of the mesh asset (the costume CAB), not
of the character and not of the game version:

* a **real tangent** produced by one of two generators.  ``PART2`` is the newer
  pipeline, ``LEGACY`` the older one; both were solved from the shipped data by
  regressing the corner weights on two-corner positions, and both are exact to
  float32 precision on most vertices (82.3 % and 65.0 % of the vertices of the
  meshes that carry them, to better than 0.01 degrees).
* a **borrowed slot**: a smooth outline normal welded by position, stored where
  a tangent would be.  It is *not* a tangent - it is parallel to the shading
  normal instead of orthogonal to it - and no rule measured so far reproduces
  it (the best candidate reaches 13.09 % of the vertices as a mean over the
  1,051 measured meshes, 11.97 % pooled over their 3,823,311 vertices).

So nothing here may assume a family: :func:`classify_slot` reads the stored
channel and :func:`measure` scores every rule against it.  A Submesh whose slot
is borrowed therefore comes back with no established rule, which is a statement
about the data and not a failure of the tool.

The two real-tangent generators
-------------------------------
``PART2`` (game version 7.3+ pipeline)::

    sdir, tdir, det = Lengyel surface gradient of the triangle
    weight          = corner angle * |det|
    key             = vertices that are bitwise identical in (position, uv0)
    t               = normalize( sum over the key group of weight * unit(sdir) )
    t               = normalize( t - n * dot(n, t) )      n = the vertex's own NORMAL
    w               = sign( dot( cross(n, t), b ) )       b = per *vertex* sum of
                                                          weight * unit(tdir)

The handedness accumulates per vertex while xyz accumulates per weld group; on
mirror-seam vertices whose group mixes UV handedness the per-vertex form is
right 99.6 % of the time and the per-group form only 88.2 %.

``LEGACY`` (older pipeline)::

    t = normalize( sum over the vertex's own corners of unit(sdir) )
    t = normalize( t - n * dot(n, t) )
    w = sign( dot( cross(n, t), sum over the vertex's own corners of unit(tdir) ) )

No weights and no welding at all, so duplicated vertices get different tangents.

Both are pure numpy on purpose: no ``bpy`` import, so the rules can be checked
outside Blender against the offline analysis that derived them.
"""

import numpy


# Slot families read from the stored channel.  A real tangent is orthogonal to
# the shading normal, a smooth outline normal is parallel to it, and a mesh that
# mixes both is reported as mixed instead of being forced into one family.
SLOT_TANGENT = "TANGENT"
SLOT_SMOOTH_NORMAL = "SMOOTH_NORMAL"
SLOT_MIXED = "MIXED"

# The two verified real-tangent generators.
FAMILY_PART2 = "PART2"
FAMILY_LEGACY = "LEGACY"
REAL_TANGENT_FAMILIES = (FAMILY_PART2, FAMILY_LEGACY)

# Approximations for the borrowed slot.  Neither reproduces the shipped channel
# (13.09 % and 3.57 % of the vertices to better than 0.01 degrees, as a mean over
# the 1,051 measured meshes), so AUTO establishes one of them on only 54 of those
# meshes; they exist for a Submesh whose geometry was edited and whose outline
# normal has to be rebuilt anyway.
#   SMOOTH_STORED - average of the *distinct* NORMAL values of a position group
#   SMOOTH_FACE   - angle weighted weld of the unit face normals of the group
FAMILY_SMOOTH_STORED = "SMOOTH_STORED"
FAMILY_SMOOTH_FACE = "SMOOTH_FACE"
FAMILIES = REAL_TANGENT_FAMILIES + (FAMILY_SMOOTH_STORED, FAMILY_SMOOTH_FACE)

# The families that read the first UV set.  Both real-tangent generators derive
# their direction and their handedness from the UV derivative; the two
# approximations of the borrowed slot work from positions and normals alone.
_UV_FAMILIES = REAL_TANGENT_FAMILIES


def needs_uv(family):
    """True when one family cannot be built without the first UV set."""
    return family in _UV_FAMILIES


def uv_free_families():
    """Every family that can be measured and written without a UV set."""
    return tuple(family for family in FAMILIES if not needs_uv(family))

# Row policies.  KEEP writes nothing, AUTO measures and only rebuilds when a
# rule really reproduces the imported channel, and REBUILD always writes - the
# best measured rule when there is a reference, the default family otherwise.
POLICY_KEEP = "KEEP"
POLICY_AUTO = "AUTO"
POLICY_REBUILD = "REBUILD"
POLICIES = (POLICY_KEEP, POLICY_AUTO, POLICY_REBUILD) + FAMILIES

# The family REBUILD falls back to when there is nothing to measure against.
DEFAULT_FAMILY = FAMILY_PART2

# How the fourth component is written.  GENERATOR keeps what the family itself
# derives - the handedness of the two real-tangent generators, and -1 for the
# two approximations of the borrowed slot.  The other modes exist for a channel
# whose sign has to follow the mesh instead of the rule.
W_GENERATOR = "GENERATOR"
W_KEEP_SOURCE = "KEEP_SOURCE"
W_MINUS_ONE = "MINUS_ONE"
W_PLUS_ONE = "PLUS_ONE"
W_MODES = (W_GENERATOR, W_KEEP_SOURCE, W_MINUS_ONE, W_PLUS_ONE)

# Share of vertices a rule has to reproduce to better than 0.01 degrees before
# AUTO is willing to call it established.  The measured cohort splits cleanly:
# the real-tangent generators reach 0.65 and more, and every approximation of
# the borrowed slot stays at 0.13 and below.  0.5 sits in that gap.
DEFAULT_MIN_SHARE = 0.5

# The angle that counts as an exact reproduction.  This is the threshold the
# offline analysis reports, so a number shown here means the same thing there.
EXACT_DEGREES = 0.01
CLOSE_DEGREES = 1.0


def _unit(values):
    """Normalise rows, leaving a zero row untouched instead of producing NaN."""
    length = numpy.linalg.norm(values, axis=-1, keepdims=True)
    safe = numpy.where(length > 1e-20, length, 1.0)
    return numpy.where(length > 1e-20, values / safe, values)


def _bits(values):
    """View an array as one uint8 row per element, so exact bits can be compared."""
    packed = numpy.ascontiguousarray(numpy.asarray(values, dtype=numpy.float64))
    return packed.view(numpy.uint8).reshape(len(packed), -1)


def weld_key(*parts):
    """Group index for vertices that are bitwise identical in every given array.

    The measured generators weld on exact float bits, not on a tolerance:
    welding positions on a grid of the bounding-box diagonal only made the
    reproduction worse.  ``-0.0`` is canonicalised first, because the export
    pipeline rotates the mesh by exactly 90 degrees twice and a negated zero
    would otherwise split a group the game keeps together.
    """
    columns = []
    for part in parts:
        values = numpy.asarray(part, dtype=numpy.float64)
        # Adding +0.0 turns -0.0 into +0.0 without touching any other value.
        columns.append(_bits(values + 0.0))
    if not columns:
        return numpy.zeros(0, dtype=numpy.int64)
    key = numpy.concatenate(columns, axis=1)
    if not len(key):
        return numpy.zeros(0, dtype=numpy.int64)
    return numpy.unique(key, axis=0, return_inverse=True)[1].reshape(-1).astype(numpy.int64)


def tri_derivatives(pos, uv, tris):
    """Per-triangle ``(dP/du, dP/dv, det)`` - Lengyel's surface gradient basis.

    ``det`` is the UV space Jacobian determinant, i.e. twice the signed UV area.
    Triangles with ``|det| <= 1e-20`` contribute nothing, which is what the
    measured generators do with a degenerate UV triangle.
    """
    p1, p2, p3 = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    w1, w2, w3 = uv[tris[:, 0]], uv[tris[:, 1]], uv[tris[:, 2]]
    e1, e2 = p2 - p1, p3 - p1
    s1, s2 = w2[:, 0] - w1[:, 0], w3[:, 0] - w1[:, 0]
    t1, t2 = w2[:, 1] - w1[:, 1], w3[:, 1] - w1[:, 1]
    det = s1 * t2 - s2 * t1
    usable = numpy.abs(det) > 1e-20
    # A degenerate triangle gets a zero inverse, so it contributes a zero vector
    # instead of an infinity.
    inverse = numpy.where(usable, 1.0 / numpy.where(usable, det, 1.0), 0.0)
    sdir = (t2[:, None] * e1 - t1[:, None] * e2) * inverse[:, None]
    tdir = (s1[:, None] * e2 - s2[:, None] * e1) * inverse[:, None]
    return sdir, tdir, det


def _accumulate(index, values, weights, count):
    """Weighted sum of ``values`` into ``count`` buckets addressed by ``index``."""
    out = numpy.zeros((count, 3), dtype=numpy.float64)
    if not len(index):
        return out
    for column in range(3):
        out[:, column] = numpy.bincount(index, weights=values[:, column] * weights,
                                       minlength=count)
    return out


def _corner_arrays(pos, uv, tris):
    """Per-corner unit directions, ``|det|`` and corner angles, in corner order."""
    count = len(tris)
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(count), 3)
    sdir, tdir, det = tri_derivatives(pos, uv, tris)
    points = pos[tris]
    angles = numpy.empty((count, 3), dtype=numpy.float64)
    for corner in range(3):
        a = points[:, (corner + 1) % 3] - points[:, corner]
        b = points[:, (corner + 2) % 3] - points[:, corner]
        # atan2 keeps obtuse interior angles, unlike an arccos of a clipped dot.
        angles[:, corner] = numpy.arctan2(numpy.linalg.norm(numpy.cross(a, b), axis=1),
                                         numpy.sum(a * b, axis=1))
    return (corner_vertex, _unit(sdir[corner_triangle]), _unit(tdir[corner_triangle]),
            numpy.abs(det)[corner_triangle], angles.reshape(-1))


def _finish(accumulated, normals, bitangent):
    """Gram-Schmidt against the vertex's own normal, normalise, derive w."""
    n = _unit(normals)
    t = _unit(accumulated - n * numpy.sum(n * accumulated, axis=1, keepdims=True))
    w = numpy.sign(numpy.sum(numpy.cross(n, t) * bitangent, axis=1))
    # A vertex whose bitangent cancels has no handedness; the game stores +1.
    w = numpy.where(w == 0, 1.0, w)
    return numpy.concatenate([t, w[:, None]], axis=1)


def tangents_part2(pos, nrm, uv, tris):
    """``angle * |det| * unit(dP/du)`` over the ``(position, uv0)`` weld group."""
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    uv = numpy.asarray(uv, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    if not len(pos) or not len(tris):
        return numpy.zeros((len(pos), 4), dtype=numpy.float64)
    corner_vertex, unit_sdir, unit_tdir, abs_det, angles = _corner_arrays(pos, uv, tris)
    weights = angles * abs_det
    key = weld_key(pos, uv)
    groups = int(key.max()) + 1
    # xyz accumulates per weld group, the handedness per vertex.
    accumulated = _accumulate(key[corner_vertex], unit_sdir, weights, groups)[key]
    bitangent = _accumulate(corner_vertex, unit_tdir, weights, len(pos))
    return _finish(accumulated, nrm, bitangent)


def tangents_legacy(pos, nrm, uv, tris):
    """Unweighted ``unit(dP/du)`` accumulated per vertex, with no welding."""
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    uv = numpy.asarray(uv, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    if not len(pos) or not len(tris):
        return numpy.zeros((len(pos), 4), dtype=numpy.float64)
    corner_vertex, unit_sdir, unit_tdir, _abs_det, _angles = _corner_arrays(pos, uv, tris)
    ones = numpy.ones(len(corner_vertex), dtype=numpy.float64)
    accumulated = _accumulate(corner_vertex, unit_sdir, ones, len(pos))
    bitangent = _accumulate(corner_vertex, unit_tdir, ones, len(pos))
    return _finish(accumulated, nrm, bitangent)


def smooth_stored(pos, nrm):
    """Average of the *distinct* NORMAL values of every position group.

    The argument is the mesh's NORMAL channel and not the TANGENT slot: a
    borrowed slot is parallel to the shading normal, so averaging the shading
    normals of a position group is the closest approximation that needs no
    geometry.  It is the best candidate measured for the borrowed slot (13.09 %
    of the vertices to better than 0.01 degrees, as a mean over the 1,051
    measured meshes; the analysis probe's own build of the same rule reaches
    11.97 % pooled over their 3,823,311 vertices, and the two builds were never
    compared bit for bit).  It
    writes the stored fourth component convention of the outline slot, which is
    ``-1``.
    """
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    if not len(pos):
        return numpy.zeros((0, 4), dtype=numpy.float64)
    group = weld_key(pos)
    groups = int(group.max()) + 1
    # A (group, normal) pair is counted once, so a position that repeats the
    # same normal in three vertices does not outvote a second distinct normal.
    pair_key = numpy.concatenate(
        [group.reshape(-1, 1).astype(numpy.float64).view(numpy.uint8).reshape(len(group), -1),
         _bits(nrm + 0.0)], axis=1)
    _unique, first, _inverse = numpy.unique(pair_key, axis=0, return_index=True,
                                            return_inverse=True)
    accumulated = numpy.zeros((groups, 3), dtype=numpy.float64)
    numpy.add.at(accumulated, group[first], nrm[first])
    direction = _unit(accumulated)[group]
    return numpy.concatenate([direction, numpy.full((len(pos), 1), -1.0)], axis=1)


def smooth_face(pos, tris, weights="angle"):
    """Angle weighted weld of the unit face normals, the shared outline rule.

    It reuses the verified GIMI weld, so the borrowed slot gets exactly the
    vector the blueprint-level outline rebuild writes.  It reproduces 3.6 % of
    the measured borrowed-slot vertices, so it stays an approximation.
    """
    from . import tangent_weld

    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    if not len(pos) or not len(tris):
        return numpy.zeros((len(pos), 4), dtype=numpy.float64)
    direction = tangent_weld.welded_directions(pos, tris, weights=weights, weld="BITWISE")
    return numpy.concatenate([direction, numpy.full((len(pos), 1), -1.0)], axis=1)


def rebuild(positions, normals, uvs, triangles, family, w_mode=W_GENERATOR, source_w=None):
    """Return the ``(n, 4)`` channel one family writes for this mesh.

    ``uvs`` may be ``None`` when the mesh carries no UV set the rules can read;
    a family that needs one is then refused by name instead of failing deep
    inside the maths.
    """
    if uvs is None and needs_uv(family):
        raise ValueError("the HI3 TANGENT family %r needs the first UV set" % family)
    generated = _rebuild_family(positions, normals, uvs, triangles, family)
    if w_mode == W_GENERATOR:
        return generated
    if not len(generated):
        return generated
    if w_mode == W_KEEP_SOURCE and source_w is not None:
        kept = numpy.where(numpy.asarray(source_w, dtype=numpy.float64) >= 0, 1.0, -1.0)
    elif w_mode == W_PLUS_ONE:
        kept = numpy.ones(len(generated), dtype=numpy.float64)
    elif w_mode in (W_MINUS_ONE, W_KEEP_SOURCE):
        # Nothing to keep and no rule asked for: the outline slot convention.
        kept = numpy.full(len(generated), -1.0)
    else:
        raise ValueError("unknown HI3 TANGENT w mode %r (expected one of %s)"
                         % (w_mode, W_MODES))
    result = generated.copy()
    result[:, 3] = kept
    return result


def _rebuild_family(positions, normals, uvs, triangles, family):
    """Return the channel one family derives, including its own fourth component."""
    if family == FAMILY_PART2:
        return tangents_part2(positions, normals, uvs, triangles)
    if family == FAMILY_LEGACY:
        return tangents_legacy(positions, normals, uvs, triangles)
    if family == FAMILY_SMOOTH_STORED:
        return smooth_stored(positions, normals)
    if family == FAMILY_SMOOTH_FACE:
        return smooth_face(positions, triangles)
    raise ValueError("unknown HI3 TANGENT family %r (expected one of %s)"
                     % (family, FAMILIES))


def classify_slot(tangent, normal):
    """``TANGENT`` / ``SMOOTH_NORMAL`` / ``MIXED`` read from the stored channel.

    The two families are not separated by the stream offset - the same offset
    carries both - so the test is semantic: a real tangent is orthogonal to the
    shading normal and a smooth outline normal is parallel to it.
    """
    t = _unit(numpy.asarray(tangent, dtype=numpy.float64)[:, :3])
    n = _unit(numpy.asarray(normal, dtype=numpy.float64)[:, :3])
    if not len(t):
        return SLOT_MIXED
    orthogonal = float(numpy.mean(numpy.abs(numpy.sum(t * n, axis=1)) < 0.05))
    if orthogonal > 0.9:
        return SLOT_TANGENT
    if orthogonal < 0.2:
        return SLOT_SMOOTH_NORMAL
    return SLOT_MIXED


def tangent_error_deg(a, b):
    """Angle in degrees between the xyz parts of two ``(n, >=3)`` channels."""
    left = _unit(numpy.asarray(a, dtype=numpy.float64)[:, :3])
    right = _unit(numpy.asarray(b, dtype=numpy.float64)[:, :3])
    dot = numpy.clip(numpy.sum(left * right, axis=1), -1.0, 1.0)
    return numpy.degrees(numpy.arccos(dot))


def score(stored, generated, w_rule=W_GENERATOR):
    """Per-vertex agreement of one candidate with the stored channel.

    ``w_rule`` records where the candidate's fourth component came from, so a
    constant sign is never reported as a handedness rule that matched.  A
    candidate that copied the imported sign agrees with the channel by
    construction, so its agreement is NaN and the report prints ``n/a``.
    """
    stored = numpy.asarray(stored, dtype=numpy.float64)
    generated = numpy.asarray(generated, dtype=numpy.float64)
    if not len(stored):
        return {"family": "", "exact": 0.0, "close": 0.0, "median_deg": 0.0,
                "median": 0.0, "p90": 0.0, "max": 0.0, "w_agreement": 0.0, "w_rule": w_rule}
    degrees = tangent_error_deg(stored, generated)
    chord = numpy.linalg.norm(stored[:, :3] - generated[:, :3], axis=1)
    row = {
        "exact": float(numpy.mean(degrees < EXACT_DEGREES)),
        "close": float(numpy.mean(degrees < CLOSE_DEGREES)),
        "median_deg": float(numpy.median(degrees)),
        "median": float(numpy.median(chord)),
        "p90": float(numpy.percentile(chord, 90)),
        "max": float(chord.max()),
        "w_rule": w_rule,
    }
    if w_rule == W_KEEP_SOURCE:
        # Copying the stored sign and then scoring against the stored sign is a
        # tautology, so no agreement is claimed for it.
        row["w_agreement"] = float("nan")
    elif stored.shape[1] >= 4 and generated.shape[1] >= 4:
        # The handedness is part of the generator, so it is scored with it.
        row["w_agreement"] = float(numpy.mean(
            numpy.sign(stored[:, 3]) == numpy.sign(generated[:, 3])))
    else:
        row["w_agreement"] = 0.0
    return row


def measure(positions, normals, uvs, triangles, stored, quantize=None, families=None):
    """Score every family against the stored channel.

    ``stored`` is the channel as the game shipped it, in the same vertex order
    as ``positions``.  ``quantize`` rounds a regenerated channel the way the
    destination field will store it, so the reported shares describe the bytes
    that are actually written.  ``families`` narrows the candidates, which is
    how a mesh without a readable UV set is scored on the rules that need none.

    Returns ``(rows, best)``.  ``rows`` is one dict per family and ``best`` is
    the row with the highest exact share, ties decided by the smaller median
    angle.
    """
    rows = []
    best = None
    if not len(stored):
        return rows, best
    for family in (FAMILIES if families is None else families):
        generated = rebuild(positions, normals, uvs, triangles, family)
        if quantize is not None:
            generated = quantize(generated)
        # Only the two real-tangent generators derive a handedness; the two
        # approximations of the borrowed slot write the outline convention.
        rule = W_GENERATOR if family in REAL_TANGENT_FAMILIES else W_MINUS_ONE
        row = score(stored, generated, w_rule=rule)
        row["family"] = family
        rows.append(row)
        if best is None or (row["exact"], -row["median_deg"]) > (best["exact"], -best["median_deg"]):
            best = row
    return rows, best

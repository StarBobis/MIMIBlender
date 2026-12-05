"""Honkai: Star Rail TANGENT channel: the measured rules and the measurement.

What the channel is
-------------------
On HSR character meshes ``TANGENT.xyz`` is **not a UV tangent**.  It is a unit
vector that behaves as a smoothed outline normal, welded by position, and the
game's outline pass extrudes along it.  The measured facts this module encodes:

* the vector is accumulated over the polygons of the **source polygon mesh**
  (quads and triangles) with Newell polygon normals, and the **weight mode is a
  property of the individual mesh object** - corner angle on most meshes, one
  weight per polygon on some body meshes, corner angle times polygon area on a
  few masks.  Clothes and hair use the same family, but not necessarily the
  same weight mode.
* the shipped triangulation does **not** carry the quad pairing, so a rebuild
  on triangles reproduces the family and lands close (median 6.8e-3 .. 4.6e-2
  chord, 0.4 .. 2.6 degrees on body) without being exact.
* ``Face_Mask`` is three different things: a real UV tangent on four assets
  (reproduced to 84 .. 95 % of the vertices), a copy of the stored normal on
  three, and an equal-weight welded smooth normal on three more.

So :func:`measure` scores every rule against the imported channel and the node
only rebuilds when a rule really reproduces it.  On an ordinary body or hair
Submesh nothing does, and the imported bytes are kept - that is a statement
about the data, not a failure of the tool.  A user who edited the geometry can
still pin a rule and get the closest measured approximation.

The fourth component
--------------------
``w`` is ``+1`` or ``-1`` and the best measured definition is
``sign(dot(cross(N, T), B_uv))`` with ``B_uv`` the per-corner UV bitangent
accumulated with angle weights.  It agrees with the shipped channel on 0.90 ..
0.96 of the body vertices, and the residual has no explanation, so the node
reports the agreement instead of pretending the rule is exact.

Pure numpy on purpose: no ``bpy`` import, so the rules can be checked outside
Blender against the offline analysis that derived them.
"""

import numpy


# Slot families read from the stored channel.  A real tangent is orthogonal to
# the shading normal, a smooth outline normal is parallel to it, and a channel
# that carries both is reported as mixed instead of being forced into one.
SLOT_TANGENT = "TANGENT"
SLOT_SMOOTH_NORMAL = "SMOOTH_NORMAL"
SLOT_MIXED = "MIXED"

# The welded smooth-normal family, in the three weight modes the shipped data
# shows.  The names carry the weight mode because that is what varies per mesh.
FAMILY_ANGLE = "ANGLE"
FAMILY_ONE = "ONE"
FAMILY_ANGLE_AREA = "ANGLE_AREA"
# The real UV tangent of the Face_Mask assets that store one: per-corner UV
# derivative tangent, angle weighted, orthogonalised against the stored normal.
FAMILY_UV_TANGENT = "UV_TANGENT"
# The masks whose tangent is a copy of the stored normal.
FAMILY_COPY_NORMAL = "COPY_NORMAL"
FAMILIES = (FAMILY_ANGLE, FAMILY_ONE, FAMILY_ANGLE_AREA, FAMILY_UV_TANGENT, FAMILY_COPY_NORMAL)

# The only family whose direction reads the first UV set.  The three smooth
# families weld face normals and COPY_NORMAL copies the stored normal, so they
# still work on a mesh that carries no UV set the rules could read; only their
# handedness has to fall back, which _resolve_w does.
_UV_FAMILIES = (FAMILY_UV_TANGENT,)


def needs_uv(family):
    """True when one family cannot be built without the first UV set."""
    return family in _UV_FAMILIES


def uv_free_families():
    """Every family that can be measured and written without a UV set."""
    return tuple(family for family in FAMILIES if not needs_uv(family))

# The weight mode each smooth family asks the shared weld for.
_SMOOTH_WEIGHTS = {FAMILY_ANGLE: "angle", FAMILY_ONE: "equal", FAMILY_ANGLE_AREA: "angle_area"}

# Row policies.  KEEP writes nothing, AUTO measures and only rebuilds when a
# rule really reproduces the imported channel, and REBUILD always writes - the
# best measured rule when there is a reference, the default family otherwise.
POLICY_KEEP = "KEEP"
POLICY_AUTO = "AUTO"
POLICY_REBUILD = "REBUILD"
POLICIES = (POLICY_KEEP, POLICY_AUTO, POLICY_REBUILD) + FAMILIES

# The family REBUILD falls back to when there is nothing to measure against.
# Corner angle is the mode of every hair mesh and of most body meshes.
DEFAULT_FAMILY = FAMILY_ANGLE

# Share of vertices a rule has to reproduce within 1e-5 chord before AUTO is
# willing to call it established.  The measured cohort splits cleanly: the mask
# families reach 0.72 and more, and the triangle approximation of the smooth
# normal stays at 0.09 and below.  0.5 sits in that gap.
DEFAULT_MIN_SHARE = 0.5

# The chord that counts as an exact reproduction.  This is the threshold the
# offline analysis reports, so a number shown here means the same thing there.
EXACT_CHORD = 1e-5
CLOSE_CHORD = 1e-3

# How the fourth component is written.  HANDEDNESS is the measured rule,
# KEEP_SOURCE leaves the imported sign untouched, and the two constants exist
# for the assets whose channel is constant.
W_HANDEDNESS = "HANDEDNESS"
W_KEEP_SOURCE = "KEEP_SOURCE"
W_MINUS_ONE = "MINUS_ONE"
W_PLUS_ONE = "PLUS_ONE"
W_MODES = (W_HANDEDNESS, W_KEEP_SOURCE, W_MINUS_ONE, W_PLUS_ONE)


def _unit(values):
    """Normalise rows, leaving a zero row untouched instead of producing NaN."""
    length = numpy.linalg.norm(values, axis=-1, keepdims=True)
    safe = numpy.where(length > 1e-20, length, 1.0)
    return numpy.where(length > 1e-20, values / safe, values)


def _corner_angles(points, tris):
    """Interior angle of every triangle corner, in interleaved corner order."""
    count = len(tris)
    angles = numpy.empty((count, 3), dtype=numpy.float64)
    for corner in range(3):
        a = points[:, (corner + 1) % 3] - points[:, corner]
        b = points[:, (corner + 2) % 3] - points[:, corner]
        # atan2 keeps obtuse interior angles, unlike an arccos of a clipped dot.
        angles[:, corner] = numpy.arctan2(numpy.linalg.norm(numpy.cross(a, b), axis=1),
                                         numpy.sum(a * b, axis=1))
    return angles.reshape(-1)


def uv_frames(pos, uv, tris):
    """Per-triangle UV tangent and bitangent, with degenerate triangles dropped.

    A triangle whose UV determinant vanishes carries no direction at all; the
    earlier probe divided by a clamped determinant and produced contributions
    of about 1e20, so the inverse is zeroed here instead.
    """
    p1, p2, p3 = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    w1, w2, w3 = uv[tris[:, 0]], uv[tris[:, 1]], uv[tris[:, 2]]
    e1, e2 = p2 - p1, p3 - p1
    # Edge one is vertex one minus vertex zero, edge two is vertex two minus
    # vertex zero; each edge carries its own u and v difference.
    du1, dv1 = w2[:, 0] - w1[:, 0], w2[:, 1] - w1[:, 1]
    du2, dv2 = w3[:, 0] - w1[:, 0], w3[:, 1] - w1[:, 1]
    det = du1 * dv2 - du2 * dv1
    usable = numpy.abs(det) > 1e-12
    inverse = numpy.where(usable, 1.0 / numpy.where(usable, det, 1.0), 0.0)
    tangent = (e1 * (dv2 * inverse)[:, None] - e2 * (dv1 * inverse)[:, None])
    bitangent = (e2 * (du1 * inverse)[:, None] - e1 * (du2 * inverse)[:, None])
    return tangent, bitangent


def _accumulate(index, values, weights, count):
    """Weighted sum of ``values`` into ``count`` buckets addressed by ``index``."""
    out = numpy.zeros((count, 3), dtype=numpy.float64)
    if not len(index):
        return out
    for column in range(3):
        out[:, column] = numpy.bincount(index, weights=values[:, column] * weights,
                                       minlength=count)
    return out


def smooth_normal(pos, tris, family):
    """Welded smooth normal of one weight mode, from the shared verified weld."""
    from . import tangent_weld

    weights = _SMOOTH_WEIGHTS.get(family)
    if weights is None:
        raise ValueError("unknown HSR smooth family %r (expected one of %s)"
                         % (family, tuple(_SMOOTH_WEIGHTS)))
    return tangent_weld.welded_directions(pos, tris, weights=weights, weld="BITWISE")


def uv_tangent(pos, nrm, uv, tris):
    """Per-vertex angle weighted UV derivative tangent, orthogonalised to N."""
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(len(tris)), 3)
    angles = _corner_angles(pos[tris], tris)
    tangent, _bitangent = uv_frames(pos, uv, tris)
    accumulated = _accumulate(corner_vertex, tangent[corner_triangle], angles, len(pos))
    n = _unit(nrm)
    return _unit(accumulated - n * numpy.sum(n * accumulated, axis=1, keepdims=True))


def uv_bitangent(pos, uv, tris):
    """Per-vertex angle weighted UV bitangent, the handedness reference."""
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(len(tris)), 3)
    angles = _corner_angles(pos[tris], tris)
    _tangent, bitangent = uv_frames(pos, uv, tris)
    return _accumulate(corner_vertex, bitangent[corner_triangle], angles, len(pos))


def handedness(nrm, tan, bitangent):
    """``sign(dot(cross(N, T), B_uv))`` - the measured fourth component."""
    n = _unit(numpy.asarray(nrm, dtype=numpy.float64)[:, :3])
    t = _unit(numpy.asarray(tan, dtype=numpy.float64)[:, :3])
    w = numpy.sign(numpy.sum(numpy.cross(n, t) * bitangent, axis=1))
    # A vertex whose bitangent cancels has no handedness; the game stores +1.
    return numpy.where(w == 0, 1.0, w)


def rebuild_xyz(positions, normals, uvs, triangles, family):
    """Return the ``(n, 3)`` direction one family writes for this mesh.

    ``uvs`` may be ``None`` when the mesh carries no UV set the rules can read;
    only the UV tangent needs one, and it is refused by name instead of failing
    deep inside the maths.
    """
    pos = numpy.asarray(positions, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(normals, dtype=numpy.float64)[:, :3]
    uv = None if uvs is None else numpy.asarray(uvs, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    if not len(pos):
        return numpy.zeros((0, 3), dtype=numpy.float64)
    if family in _SMOOTH_WEIGHTS:
        return smooth_normal(pos, tris, family)
    if family == FAMILY_UV_TANGENT:
        if uv is None:
            raise ValueError("the HSR TANGENT family %r needs the first UV set" % family)
        if not len(tris):
            return numpy.zeros((len(pos), 3), dtype=numpy.float64)
        return uv_tangent(pos, nrm, uv, tris)
    if family == FAMILY_COPY_NORMAL:
        # The masks that store a copy of the normal need no geometry at all.
        return _unit(nrm)
    raise ValueError("unknown HSR TANGENT family %r (expected one of %s)"
                     % (family, FAMILIES))


def rebuild(positions, normals, uvs, triangles, family, w_mode=W_HANDEDNESS, source_w=None):
    """Return the ``(n, 4)`` channel one family writes for this mesh."""
    pos = numpy.asarray(positions, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(normals, dtype=numpy.float64)[:, :3]
    uv = None if uvs is None else numpy.asarray(uvs, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    direction = rebuild_xyz(pos, nrm, uv, tris, family)
    if not len(pos):
        return numpy.zeros((0, 4), dtype=numpy.float64)
    w = _resolve_w(pos, nrm, uv, tris, direction,
                   effective_w_mode(family, w_mode, source_w, has_uv=uv is not None),
                   source_w)
    return numpy.concatenate([direction, w[:, None]], axis=1)


def effective_w_mode(family, w_mode, source_w=None, has_uv=True):
    """Return the fourth-component rule a family really writes with.

    A channel that copies the stored normal has ``cross(N, T)`` of about 3e-8,
    so the handedness rule there is decided by float rounding and writes noise.
    Such a channel keeps the sign it imported whenever there is one.  Without a
    UV set there is no bitangent to derive a handedness from at all, so the same
    fallback applies to every family.
    """
    if w_mode != W_HANDEDNESS:
        return w_mode
    if not has_uv:
        return W_KEEP_SOURCE
    if family == FAMILY_COPY_NORMAL and source_w is not None:
        return W_KEEP_SOURCE
    return w_mode


def _resolve_w(pos, nrm, uv, tris, direction, w_mode, source_w):
    """Return the fourth component for one mode, as ``+1`` / ``-1`` floats."""
    if w_mode == W_HANDEDNESS:
        if not len(tris) or uv is None:
            # No bitangent exists to derive a handedness from.  The game stores
            # +1 on a vertex whose bitangent cancels, so that is the fallback.
            return numpy.ones(len(pos), dtype=numpy.float64)
        return handedness(nrm, direction, uv_bitangent(pos, uv, tris))
    if w_mode == W_KEEP_SOURCE:
        if source_w is None:
            # Nothing to keep: fall back to the measured rule rather than
            # writing a sign the mesh never carried.
            if not len(tris) or uv is None:
                return numpy.ones(len(pos), dtype=numpy.float64)
            return handedness(nrm, direction, uv_bitangent(pos, uv, tris))
        return numpy.where(numpy.asarray(source_w, dtype=numpy.float64) >= 0, 1.0, -1.0)
    if w_mode == W_MINUS_ONE:
        return numpy.full(len(pos), -1.0)
    if w_mode == W_PLUS_ONE:
        return numpy.full(len(pos), 1.0)
    raise ValueError("unknown HSR TANGENT w mode %r (expected one of %s)"
                     % (w_mode, W_MODES))


def classify_slot(tangent, normal):
    """``TANGENT`` / ``SMOOTH_NORMAL`` / ``MIXED`` read from the stored channel."""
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


def score(stored, generated, w_rule=W_HANDEDNESS):
    """Per-vertex agreement of one candidate with the stored channel.

    ``w_rule`` records which fourth-component rule produced the candidate, so a
    row that kept the imported sign is never reported as a rule that matched:
    such a candidate would agree with the channel by construction, so its
    agreement is NaN and the report prints ``n/a`` instead of a 1.0 it did not
    earn.
    """
    stored = numpy.asarray(stored, dtype=numpy.float64)
    generated = numpy.asarray(generated, dtype=numpy.float64)
    if not len(stored):
        return {"family": "", "exact": 0.0, "close": 0.0, "median": 0.0, "p90": 0.0,
                "max": 0.0, "w_agreement": 0.0, "w_rule": w_rule}
    chord = numpy.linalg.norm(stored[:, :3] - generated[:, :3], axis=1)
    row = {
        "exact": float(numpy.mean(chord < EXACT_CHORD)),
        "close": float(numpy.mean(chord < CLOSE_CHORD)),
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
        # The handedness is part of what the export writes, so it is scored too.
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
    that are actually written.  The candidate is written with the measured
    handedness rule, because that is what a rebuild writes by default.
    ``families`` narrows the candidates, which is how a mesh without a readable
    UV set is scored on the rules that need none.

    Returns ``(rows, best)``.  ``rows`` is one dict per family and ``best`` is
    the row with the highest exact share, ties decided by the smaller median
    chord.
    """
    rows = []
    best = None
    if not len(stored):
        return rows, best
    stored = numpy.asarray(stored, dtype=numpy.float64)
    source_w = stored[:, 3] if stored.shape[1] >= 4 else None
    has_uv = uvs is not None
    for family in (FAMILIES if families is None else families):
        rule = effective_w_mode(family, W_HANDEDNESS, source_w, has_uv=has_uv)
        generated = rebuild(positions, normals, uvs, triangles, family,
                            w_mode=W_HANDEDNESS, source_w=source_w)
        if quantize is not None:
            generated = quantize(generated)
        row = score(stored, generated, w_rule=rule)
        row["family"] = family
        rows.append(row)
        if best is None or (row["exact"], -row["median"]) > (best["exact"], -best["median"]):
            best = row
    return rows, best

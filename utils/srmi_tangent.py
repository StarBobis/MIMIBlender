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

The two source-polygon families
-------------------------------
``SMOOTH_POLY_ONE`` and ``SMOOTH_POLY_ANGLE`` rebuild the pairing HSR's
triangulation does not carry, with Blender's own ``join_triangles`` and the same
four knobs the HI3 source-polygon rule is pinned to.  They score one unit Newell
normal per polygon at every corner of that polygon, weighted by one or by the
polygon's own interior corner angle.

Neither reproduces the shipped channel, and the numbers say how far they are.
On the 48-mesh measured cohort, pooled over vertices:

* ``SMOOTH_POLY_ONE`` reaches 0.0719 within 1e-5 chord (0.1009 within 0.01
  degrees) and crosses the AUTO bar on 3 meshes;
* ``SMOOTH_POLY_ANGLE`` reaches 0.3150 (0.3881) and crosses it on 9.

The angle-weighted one is the closest rule that was measured, which is not the
same thing as being the right one: on a mesh where it reaches 0.51 it leaves
the other 49 % of the vertices on an approximation.  How close it really is has
to be read off the numbers a measurement prints rather than assumed from here.

Both need ``bmesh``, so they are the only families of this module that are
dropped from a measurement outside Blender.  Everything else here stays pure
numpy, so the rules can still be checked outside Blender against the offline
analysis that derived them.

So :func:`measure` scores every rule against the imported channel, and the export
always writes the best one whose output kind matches the slot - a rule that
derives the other kind of vector would put a normal where the shader reads a
tangent.  Adding the two families moved the meshes that reach the 0.5 bar from
11 to 21 of the 48 measured meshes, and none of the 11 moved the other way.  The
ten new ones are all body or hair Submeshes: nine are won by the angle-weighted
rule at 0.50 to 0.66, and one - qingque Body at 0.6526 - by the weight-one rule.
That a mesh stays under the bar is a statement about the data, not a failure of
the tool: a rule still goes out, and a user who edited the geometry can pin a
different one.

The fourth component
--------------------
``w`` is ``+1`` or ``-1`` and the best measured definition is
``sign(dot(cross(N, T), B_uv))`` with ``B_uv`` the per-corner UV bitangent
accumulated with angle weights.  It agrees with the shipped channel on 0.90 ..
0.96 of the body vertices, and the residual has no explanation, so the node
reports the agreement instead of pretending the rule is exact.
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
# The two source-polygon families.  They are appended, never inserted: a
# callback based enum list persists an integer index, so the dropdown order an
# old blueprint stored has to keep its meaning.
FAMILY_SMOOTH_POLY_ONE = "SMOOTH_POLY_ONE"
FAMILY_SMOOTH_POLY_ANGLE = "SMOOTH_POLY_ANGLE"
FAMILIES = (FAMILY_ANGLE, FAMILY_ONE, FAMILY_ANGLE_AREA, FAMILY_UV_TANGENT, FAMILY_COPY_NORMAL,
            FAMILY_SMOOTH_POLY_ONE, FAMILY_SMOOTH_POLY_ANGLE)

# The only family whose direction reads the first UV set.  The three smooth
# families weld face normals and COPY_NORMAL copies the stored normal, so they
# still work on a mesh that carries no UV set the rules could read; only their
# handedness has to fall back, which _resolve_w does.  The two source-polygon
# families read the UV set only to decide which triangles Blender may pair, so
# they are usable on a mesh that carries none as well.
_UV_FAMILIES = (FAMILY_UV_TANGENT,)

# The families that need Blender's own triangle pairing, and are therefore left
# out of a measurement where Blender is not there.
_POLY_FAMILIES = (FAMILY_SMOOTH_POLY_ONE, FAMILY_SMOOTH_POLY_ANGLE)

# Which kind of vector each family derives.  A real tangent is orthogonal to
# the shading normal and an outline normal is parallel to it, so a family of
# one kind written into a slot that stores the other kind is a different
# quantity rather than a reproduction of anything.  The kind a slot stores is
# read from the imported channel by :func:`classify_slot`.
_TANGENT_KIND_FAMILIES = (FAMILY_UV_TANGENT,)
_SMOOTH_KIND_FAMILIES = (FAMILY_ANGLE, FAMILY_ONE, FAMILY_ANGLE_AREA, FAMILY_COPY_NORMAL,
                         FAMILY_SMOOTH_POLY_ONE, FAMILY_SMOOTH_POLY_ANGLE)


def needs_uv(family):
    """True when one family cannot be built without the first UV set."""
    return family in _UV_FAMILIES


def uv_free_families():
    """Every family that can be measured and written without a UV set."""
    return tuple(family for family in FAMILIES if not needs_uv(family))


def _poly_available():
    """True when the source-polygon families can run in this process."""
    from . import himi_tangent_poly

    return himi_tangent_poly.available()


def available_families(uvs=None):
    """Every family that can be built for a mesh that carries this UV set.

    Every family of this module but the two source-polygon ones is pure numpy,
    so nothing has to be dropped for the interpreter and only a missing UV set
    narrows the list.  The source-polygon families need Blender's own triangle
    pairing, so they are dropped outside Blender instead of failing in the
    middle of a measurement.  The HI3 module carries the same name for the same
    reason.
    """
    families = [family for family in FAMILIES
                if family not in _POLY_FAMILIES or _poly_available()]
    if uvs is None:
        families = [family for family in families if not needs_uv(family)]
    return tuple(families)


# The weight mode each smooth family asks the shared weld for.
_SMOOTH_WEIGHTS = {FAMILY_ANGLE: "angle", FAMILY_ONE: "equal", FAMILY_ANGLE_AREA: "angle_area"}

# Row policies.  AUTO and REBUILD both score the stored channel and write the
# best measured rule - the default family when there is nothing to measure
# against - and a family name pins one rule.  KEEP is kept only as the name an
# old option dict may still carry: the export normalises it to AUTO, because it
# no longer exports the imported bytes under any policy.
POLICY_KEEP = "KEEP"
POLICY_AUTO = "AUTO"
POLICY_REBUILD = "REBUILD"
POLICIES = (POLICY_KEEP, POLICY_AUTO, POLICY_REBUILD) + FAMILIES

# The family REBUILD falls back to when there is nothing to measure against.
# Corner angle is the mode of every hair mesh and of most body meshes.
DEFAULT_FAMILY = FAMILY_ANGLE


def default_family():
    """Preferred HSR default family in the active runtime (poly-angle in Blender)."""
    return FAMILY_SMOOTH_POLY_ANGLE if _poly_available() else FAMILY_ANGLE

# Share of vertices a rule has to reproduce within 1e-5 chord before a row
# reports it as established.  The bar was set when the five original families
# looked bimodal: UV_TANGENT and COPY_NORMAL reach 0.7170 and more on the nine
# meshes they explain, and ANGLE never reaches it at all.  It was never a clean
# split - ONE reaches 0.7794 and ANGLE_AREA 0.9298 on Face_Mask meshes - and the
# two source-polygon families land in the same middle band (0.3150 pooled for
# the angle-weighted one, over the bar on 9 of the 48 measured meshes).  The
# share no longer decides whether anything is written - an export always writes
# - so it only labels the measurement; a user who wants a stricter label raises
# it on the node.
DEFAULT_MIN_SHARE = 0.5

# The chord that counts as an exact reproduction.  This is the threshold the
# offline analysis reports, so a number shown here means the same thing there.
EXACT_CHORD = 1e-5
CLOSE_CHORD = 1e-3

# How the fourth component is written.  HANDEDNESS is the measured rule and the
# two constants exist for the assets whose channel is constant.  KEEP_SOURCE is
# only reachable through a direct call: the export normalises it away, because
# it would copy the imported sign into the buffer.
W_HANDEDNESS = "HANDEDNESS"
W_KEEP_SOURCE = "KEEP_SOURCE"
W_MINUS_ONE = "MINUS_ONE"
W_PLUS_ONE = "PLUS_ONE"
W_MODES = (W_HANDEDNESS, W_KEEP_SOURCE, W_MINUS_ONE, W_PLUS_ONE)


def _unit(values):
    """Normalise rows in float64, zeroing vectors shorter than 1e-20."""
    values = numpy.asarray(values, dtype=numpy.float64)
    length = numpy.linalg.norm(values, axis=-1, keepdims=True)
    safe = numpy.where(length > 1e-20, length, 1.0)
    return numpy.where(length > 1e-20, values / safe, 0.0)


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


def smooth_poly(pos, tris, uv, family):
    """One unit source-polygon normal per corner, paired by Blender itself.

    HSR ships triangles, so the quad pairing has to be rebuilt.  The pairing and
    its four pinned knobs are the ones :mod:`himi_tangent_poly` carries for the
    HI3 source-polygon rule, which is why this module reaches for that helper
    instead of writing a second pairing of its own.  ``uv`` is the first UV set
    or ``None``: it only decides which triangles Blender may pair and never how
    a polygon normal is built.
    """
    from . import himi_tangent_poly

    if not himi_tangent_poly.available():
        # Outside Blender both families are left out of a measurement, so this
        # is only reached by a caller that pinned one by hand.
        raise ValueError("the HSR TANGENT family %r needs Blender's triangle pairing"
                         % family)
    weights = "one" if family == FAMILY_SMOOTH_POLY_ONE else "angle"
    return himi_tangent_poly.welded_directions(pos, tris, uvs=uv, weights=weights)


def uv_tangent(pos, nrm, uv, tris):
    """Per-corner ``unit(proj_n(dP/du))`` unweighted sum per vertex, no weld."""
    nv = len(pos)
    if not nv or not len(tris):
        return numpy.zeros((nv, 3), dtype=numpy.float64)
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(len(tris)), 3)
    sdir, _tdir, det = _uv_derivatives(pos, uv, tris)
    usable = (numpy.abs(det)[corner_triangle] > 1e-12).astype(numpy.float64)
    n = _unit(nrm)
    nc = n[corner_vertex]
    sc = _unit(sdir[corner_triangle])
    p_us = _unit(sc - nc * numpy.sum(nc * sc, axis=1, keepdims=True))
    return _unit(_accumulate(corner_vertex, p_us, usable, nv))


def _uv_derivatives(pos, uv, tris):
    """Per-triangle ``(dP/du, dP/dv, det)`` with ``|det| <= 1e-12`` zeroed."""
    p1, p2, p3 = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    w1, w2, w3 = uv[tris[:, 0]], uv[tris[:, 1]], uv[tris[:, 2]]
    e1, e2 = p2 - p1, p3 - p1
    du1, dv1 = w2[:, 0] - w1[:, 0], w2[:, 1] - w1[:, 1]
    du2, dv2 = w3[:, 0] - w1[:, 0], w3[:, 1] - w1[:, 1]
    det = du1 * dv2 - du2 * dv1
    usable = numpy.abs(det) > 1e-12
    inverse = numpy.where(usable, 1.0 / numpy.where(usable, det, 1.0), 0.0)
    sdir = (e1 * (dv2 * inverse)[:, None] - e2 * (dv1 * inverse)[:, None])
    tdir = (e2 * (du1 * inverse)[:, None] - e1 * (du2 * inverse)[:, None])
    return sdir, tdir, det


def uv_bitangent(pos, uv, tris):
    """Per-vertex angle weighted UV bitangent."""
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(len(tris)), 3)
    angles = _corner_angles(pos[tris], tris)
    _tangent, bitangent = uv_frames(pos, uv, tris)
    return _accumulate(corner_vertex, bitangent[corner_triangle], angles, len(pos))


def handedness_w(pos, nrm, uv, tris, tan_xyz, weights="angle"):
    """Fourth component ``w`` in ``{-1.0, +1.0}`` via Lagrange ``B_maya`` rule.

    Computes ``sign(dot(T, sum_{v} sign(det) * w_c * unit(proj_n(dP/du))))``
    with tie/zero defaulting to ``+1.0``.
    """
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    tan = numpy.asarray(tan_xyz, dtype=numpy.float64)[:, :3]
    uv = numpy.asarray(uv, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    nv = len(pos)
    if not nv:
        return numpy.zeros(0, dtype=numpy.float64)
    if not len(tris):
        return numpy.ones(nv, dtype=numpy.float64)
    corner_vertex = tris.reshape(-1)
    corner_triangle = numpy.repeat(numpy.arange(len(tris)), 3)
    sdir, _tdir, det = _uv_derivatives(pos, uv, tris)
    usable = (numpy.abs(det)[corner_triangle] > 1e-12).astype(numpy.float64)
    w_c = _corner_angles(pos[tris], tris) * usable if weights == "angle" else usable
    n = _unit(nrm)
    t = _unit(tan)
    nc = n[corner_vertex]
    sc = _unit(sdir[corner_triangle])
    p_us = _unit(sc - nc * numpy.sum(nc * sc, axis=1, keepdims=True))
    sd = numpy.where(det[corner_triangle] >= 0.0, 1.0, -1.0)
    v_ref = _accumulate(corner_vertex, p_us * sd[:, None], w_c, nv)
    dp = numpy.sum(t * v_ref, axis=1)
    return numpy.where(dp < 0.0, -1.0, 1.0)


def handedness(nrm, tan, bitangent):
    """``sign(dot(cross(N, T), B_uv))`` helper."""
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
    if family in _POLY_FAMILIES:
        # The pairing is rebuilt inside, so an empty triangle list is not a
        # special case here: the helper returns zeros for every vertex.
        return smooth_poly(pos, tris, uv, family)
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

    The export never hands a source sign over, so on that path a COPY_NORMAL
    channel writes the sign the degenerate cross product decides: that is
    rounding noise rather than a handedness, and it can differ from the sign the
    game shipped.  Only a direct caller that passes ``source_w`` gets the
    imported sign back.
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
        return handedness_w(pos, nrm, uv, tris, direction)
    if w_mode == W_KEEP_SOURCE:
        if source_w is None:
            # Nothing to keep: fall back to the measured rule rather than
            # writing a sign the mesh never carried.
            if not len(tris) or uv is None:
                return numpy.ones(len(pos), dtype=numpy.float64)
            return handedness_w(pos, nrm, uv, tris, direction)
        return numpy.where(numpy.asarray(source_w, dtype=numpy.float64) >= 0, 1.0, -1.0)
    if w_mode == W_MINUS_ONE:
        return numpy.full(len(pos), -1.0)
    if w_mode == W_PLUS_ONE:
        return numpy.full(len(pos), 1.0)
    raise ValueError("unknown HSR TANGENT w mode %r (expected one of %s)"
                     % (w_mode, W_MODES))


def classify_slot(tangent, normal):
    """``TANGENT`` / ``SMOOTH_NORMAL`` / ``MIXED`` read from the stored channel.

    A channel that carries NaN has no dot product to read and comes back as
    ``SMOOTH_NORMAL``; an all-zero one comes back as ``TANGENT``.  Neither can be
    reproduced by a rule, so both are reported as not established.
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


def families_for_slot(slot):
    """The families that derive the kind of vector ``slot`` stores.

    ``None`` means every family, which is what a mixed slot - and a slot that was
    never read - gets: there the channel itself does not say what the shader
    expects, so the measurement decides.
    """
    if slot == SLOT_TANGENT:
        return _TANGENT_KIND_FAMILIES
    if slot == SLOT_SMOOTH_NORMAL:
        return _SMOOTH_KIND_FAMILIES
    return None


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
    UV set is scored on the rules that need none.  Without it every family that
    can be built here is scored, so a mesh that carries no UV set is measured
    instead of refused and an interpreter without Blender leaves the two
    source-polygon families out.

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
    for family in (available_families(uvs) if families is None else families):
        rule = effective_w_mode(family, W_HANDEDNESS, source_w, has_uv=has_uv)
        generated = rebuild(positions, normals, uvs, triangles, family,
                            w_mode=W_HANDEDNESS, source_w=source_w)
        if quantize is not None:
            generated = quantize(generated)
        row = score(stored, generated, w_rule=rule)
        row["family"] = family
        rows.append(row)
        if best is None or _better(row, best):
            best = row
    return rows, best


def _better(row, other):
    """True when ``row`` beats ``other``: higher exact share, then smaller median chord."""
    return (row["exact"], -row["median"]) > (other["exact"], -other["median"])


def pick_for_slot(rows, slot):
    """The measured row an export writes for a slot of this kind.

    ``rows`` is what :func:`measure` returned.  A family that derives the other
    kind of vector is never picked: a normal written into a slot that stores a
    tangent is not a tangent, and a tangent written into a borrowed slot is not
    an outline normal.  ``None`` comes back when no family of the right kind was
    scored, which is what a mesh without a readable UV set does to the UV
    tangent.
    """
    allowed = families_for_slot(slot)
    best = None
    for row in rows:
        if allowed is not None and row["family"] not in allowed:
            continue
        if best is None or _better(row, best):
            best = row
    return best

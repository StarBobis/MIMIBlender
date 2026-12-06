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
  normal instead of orthogonal to it - and no rule reproduces it.  The best one
  is the source-polygon rule of :mod:`himi_tangent_poly`, which reaches 51.39 %
  of the vertices to better than 0.01 degrees pooled over the 3,814,489 finite
  vertices of the 1,051 measured meshes (62.01 % to better than one degree,
  median 0.0017 degrees).  The approximations that need no Blender pairing stay
  at 13.09 % and 3.57 %.

So nothing here may assume a family: :func:`classify_slot` reads the stored
channel and :func:`measure` scores every rule against it.  A Submesh whose slot
is borrowed usually comes back with no established rule, which is a statement
about the data and not a failure of the tool; the source-polygon rule is the one
that can change that, and only on the meshes it reproduces well enough.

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
outside Blender against the offline analysis that derived them.  The
source-polygon rule is the one exception and lives in its own module, so this
module stays importable and measurable outside Blender.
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

# Simplified user-facing HI3 recalc presets exposed in the blueprint node.
PRESET_1_0 = "HIMI_1_0"
PRESET_2_0 = "HIMI_2_0"
PRESET_2_0_TANGENT_ONLY = "HIMI_2_0_TANGENT_ONLY"
SIMPLE_PRESETS = (PRESET_1_0, PRESET_2_0, PRESET_2_0_TANGENT_ONLY)

# Unity ImportMeshUtility.cpp constants verified on HI3 part2 (doc section 19).
PART2_DET_EPS = 1e-8
PART2_HARD_DOT = float(numpy.cos(numpy.radians(89.0)) - 0.001)
PART2_UV_TOL = 1e-3
PART2_ORTHO_EPS = 1e-6

# Approximations for the borrowed slot.  None of them reproduces the shipped
# channel: the first two reach 13.09 % and 3.57 % of the vertices to better than
# 0.01 degrees, as a mean over the 1,051 measured meshes, and the third reaches
# 51.39 % pooled.  They exist for a Submesh whose geometry was edited and whose
# outline normal has to be rebuilt anyway.
#   SMOOTH_STORED - average of the *distinct* NORMAL values of a position group
#   SMOOTH_FACE   - angle weighted weld of the unit face normals of the group
#   SMOOTH_POLY   - one unit Newell normal per Blender paired polygon, weight one
FAMILY_SMOOTH_STORED = "SMOOTH_STORED"
FAMILY_SMOOTH_FACE = "SMOOTH_FACE"
FAMILY_SMOOTH_POLY = "SMOOTH_POLY"
# New families are appended, never inserted: a callback based enum list persists
# an integer index, so the dropdown order an old blueprint stored has to keep
# its meaning.
FAMILIES = REAL_TANGENT_FAMILIES + (FAMILY_SMOOTH_STORED, FAMILY_SMOOTH_FACE,
                                    FAMILY_SMOOTH_POLY)

# The families that read the first UV set.  Both real-tangent generators derive
# their direction and their handedness from the UV derivative.  The three
# approximations of the borrowed slot work from positions alone; SMOOTH_POLY
# reads the UV set only to decide which triangles Blender may pair, so it is
# usable on a mesh that carries none.
_UV_FAMILIES = REAL_TANGENT_FAMILIES

# Which kind of vector each family derives.  A real tangent is orthogonal to
# the shading normal and an outline normal is parallel to it, so a family of
# one kind written into a slot that stores the other kind is a different
# quantity rather than a reproduction of anything.  The kind a slot stores is
# read from the imported channel by :func:`classify_slot`.
_TANGENT_KIND_FAMILIES = REAL_TANGENT_FAMILIES
_SMOOTH_KIND_FAMILIES = (FAMILY_SMOOTH_STORED, FAMILY_SMOOTH_FACE, FAMILY_SMOOTH_POLY)


def needs_uv(family):
    """True when one family cannot be built without the first UV set."""
    return family in _UV_FAMILIES


def uv_free_families():
    """Every family that can be measured and written without a UV set."""
    return tuple(family for family in FAMILIES if not needs_uv(family))


def _poly_available():
    """True when the source-polygon rule can run in this process."""
    from . import himi_tangent_poly

    return himi_tangent_poly.available()


def available_families(uvs=None):
    """Every family that can actually be built right now.

    The source-polygon rule needs Blender's own triangle pairing, so it is
    dropped outside Blender instead of failing in the middle of a measurement.
    A mesh without a readable first UV set drops the families that read one.
    """
    families = [family for family in FAMILIES
                if family != FAMILY_SMOOTH_POLY or _poly_available()]
    if uvs is None:
        families = [family for family in families if not needs_uv(family)]
    return tuple(families)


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
DEFAULT_FAMILY = FAMILY_PART2

# How the fourth component is written.  GENERATOR keeps what the family itself
# derives - the handedness of the two real-tangent generators, and -1 for the
# two approximations of the borrowed slot.  The other modes exist for a channel
# whose sign has to follow the mesh instead of the rule.  KEEP_SOURCE is only
# reachable through a direct call: the export normalises it away, because it
# would copy the imported sign into the buffer.
W_GENERATOR = "GENERATOR"
W_KEEP_SOURCE = "KEEP_SOURCE"
W_MINUS_ONE = "MINUS_ONE"
W_PLUS_ONE = "PLUS_ONE"
W_MODES = (W_GENERATOR, W_KEEP_SOURCE, W_MINUS_ONE, W_PLUS_ONE)

# Share of vertices a rule has to reproduce to better than 0.01 degrees before a
# row reports it as established.  0.5 was chosen when the measured cohort split
# cleanly: the real-tangent generators reach 0.65 and more, and every
# approximation of the borrowed slot stayed at 0.13 and below, so 0.5 sat in
# that gap.  The source-polygon rule broke the gap.  Scored the way
# :func:`score` scores it - every vertex the index buffer references, with a
# vertex that has no direction counting as 90 degrees - it reaches 0.5127 pooled,
# 0.5 or more on 588 of the 1,051 borrowed-slot meshes and 0.8 or more on 120 of
# them.  The share no longer decides whether anything is written - an export
# always writes - so it only labels the measurement; a blueprint that wants a
# stricter label raises ``auto_min_share`` on its node.
DEFAULT_MIN_SHARE = 0.5

# The angle that counts as an exact reproduction.  This is the threshold the
# offline analysis reports, so a number shown here means the same thing there.
EXACT_DEGREES = 0.01
CLOSE_DEGREES = 1.0


def _unit(values):
    """Normalise rows in float64, zeroing vectors shorter than 1e-20."""
    values = numpy.asarray(values, dtype=numpy.float64)
    length = numpy.linalg.norm(values, axis=-1, keepdims=True)
    safe = numpy.where(length > 1e-20, length, 1.0)
    return numpy.where(length > 1e-20, values / safe, 0.0)


def _bits(values):
    """View an array as one uint8 row per element, so exact bits can be compared."""
    packed = numpy.ascontiguousarray(numpy.asarray(values, dtype=numpy.float64))
    return packed.view(numpy.uint8).reshape(len(packed), -1)


def weld_groups(*parts):
    """Group index and one representative vertex for bitwise identical rows.

    Returns ``(group_of_vertex, representative)``.  The representative is the
    index of the first vertex of every group, which is what a caller needs when
    it has to build one object per welded position instead of one per vertex.

    The measured generators weld on exact float bits, not on a tolerance:
    welding positions on a grid of the bounding-box diagonal only made the
    reproduction worse.  ``-0.0`` is canonicalised first, because the import
    and the export each rotate the mesh by 90 degrees and rotating a negated
    zero can come back with the other sign, which would split a group the game
    keeps together.  Those two rotations are not bit-exact inverses: the
    measured round trip moves almost every position by one float32 step, so the
    weld always runs on the positions the export writes and never on the ones
    the import read.
    """
    columns = []
    for part in parts:
        values = numpy.asarray(part, dtype=numpy.float64)
        # Adding +0.0 turns -0.0 into +0.0 without touching any other value.
        columns.append(_bits(values + 0.0))
    if not columns:
        return numpy.zeros(0, dtype=numpy.int64), numpy.zeros(0, dtype=numpy.int64)
    key = numpy.concatenate(columns, axis=1)
    if not len(key):
        return numpy.zeros(0, dtype=numpy.int64), numpy.zeros(0, dtype=numpy.int64)
    _unique, first, inverse = numpy.unique(key, axis=0, return_index=True,
                                           return_inverse=True)
    return (inverse.reshape(-1).astype(numpy.int64),
            first.reshape(-1).astype(numpy.int64))


def weld_key(*parts):
    """Group index for vertices that are bitwise identical in every given array.

    :func:`weld_groups` carries the reason the key is bitwise and not a
    tolerance; this is the same grouping without the representative index.
    """
    return weld_groups(*parts)[0]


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


def _orthogonalize_unity(acc_t, acc_b, normals, eps=PART2_ORTHO_EPS):
    """Exact port of Unity's ``OrthogonalizeTangent`` (``ImportMeshUtility.cpp``).

    Normalises the accumulated tangent and bitangent, Gram-Schmidt orthogonalises
    against the vertex's own normal (preserving Unity's ``TdotB * magT`` term),
    falls back to the two world axes with smallest ``|dot(axis, n)|`` whenever
    ``magT <= eps`` or ``magB <= eps``, and sets ``w = +1`` if
    ``dot(cross(n, t), b) > 0`` else ``-1``.
    """
    n = _unit(normals)
    t_in = _unit(acc_t)
    b_in = _unit(acc_b)

    new_t = t_in - numpy.sum(n * t_in, axis=1, keepdims=True) * n
    mag_t = numpy.linalg.norm(new_t, axis=1)
    safe_mt = numpy.where(mag_t > 1e-20, mag_t, 1.0)
    new_t_u = numpy.where(mag_t[:, None] > 1e-20, new_t / safe_mt[:, None], 0.0)

    tdotb = numpy.sum(new_t_u * b_in, axis=1, keepdims=True) * mag_t[:, None]
    new_b = b_in - numpy.sum(n * b_in, axis=1, keepdims=True) * n - tdotb * new_t_u
    mag_b = numpy.linalg.norm(new_b, axis=1)
    safe_mb = numpy.where(mag_b > 1e-20, mag_b, 1.0)
    new_b_u = numpy.where(mag_b[:, None] > 1e-20, new_b / safe_mb[:, None], 0.0)

    bad = (mag_t <= eps) | (mag_b <= eps)
    if bad.any():
        nb = n[bad]
        ax, ay, az = numpy.abs(nb[:, 0]), numpy.abs(nb[:, 1]), numpy.abs(nb[:, 2])
        a1 = numpy.zeros_like(nb)
        a2 = numpy.zeros_like(nb)
        c1 = (ax <= ay) & (ax <= az)
        c2 = (~c1) & (ay <= ax) & (ay <= az)
        c3 = (~c1) & (~c2)
        a1[c1, 0] = 1.0
        a2[c1 & (ay <= az), 1] = 1.0
        a2[c1 & (ay > az), 2] = 1.0
        a1[c2, 1] = 1.0
        a2[c2 & (ax <= az), 0] = 1.0
        a2[c2 & (ax > az), 2] = 1.0
        a1[c3, 2] = 1.0
        a2[c3 & (ax <= ay), 0] = 1.0
        a2[c3 & (ax > ay), 1] = 1.0

        tf = a1 - numpy.sum(nb * a1, axis=1, keepdims=True) * nb
        tf_u = _unit(tf)
        bf = (a2 - numpy.sum(nb * a2, axis=1, keepdims=True) * nb
              - numpy.sum(tf * a2, axis=1, keepdims=True) * tf_u)
        new_t_u[bad] = tf_u
        new_b_u[bad] = _unit(bf)

    dp = numpy.sum(numpy.cross(n, new_t_u) * new_b_u, axis=1)
    w4 = numpy.where(dp > 0.0, 1.0, -1.0)
    return numpy.concatenate([new_t_u, w4[:, None]], axis=1)


def tangents_part2(pos, nrm, uv, tris, *, det_eps=PART2_DET_EPS,
                   hard_dot=PART2_HARD_DOT, uv_tol=PART2_UV_TOL):
    """Newer-pipeline generator: Unity ``ImportMeshUtility.cpp`` split tangents.

    Per-corner weight ``angle * |det|`` for triangles with ``|det| > det_eps``;
    for each vertex, sums corners in its exact position weld group whose UV lies
    within ``uv_tol`` (L2; exact match if ``uv_tol == 0``) and whose unit
    tangent/bitangent independently satisfies ``dot > hard_dot`` against the
    vertex's first valid corner; finally runs :func:`_orthogonalize_unity`.
    """
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    uv = numpy.asarray(uv, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    nv = len(pos)
    if nv == 0:
        return numpy.zeros((0, 4), dtype=numpy.float64)
    if not len(tris):
        z = numpy.zeros((nv, 3), dtype=numpy.float64)
        return _orthogonalize_unity(z, z, nrm)

    corner_vertex, unit_sdir, unit_tdir, abs_det, angles = _corner_arrays(pos, uv, tris)
    w = numpy.where(abs_det > det_eps, angles * abs_det, 0.0)
    valid_ci = numpy.flatnonzero(w > 0)
    if not len(valid_ci):
        z = numpy.zeros((nv, 3), dtype=numpy.float64)
        return _orthogonalize_unity(z, z, nrm)

    v_first = numpy.full(nv, -1, dtype=numpy.int64)
    v_first[corner_vertex[valid_ci[::-1]]] = valid_ci[::-1]

    k_p = weld_key(pos + 0.0)
    ng = int(k_p.max()) + 1

    v_kp = k_p[corner_vertex[valid_ci]]
    order = numpy.argsort(v_kp, kind="mergesort")
    sk = v_kp[order]
    splits = numpy.flatnonzero(numpy.diff(sk)) + 1
    starts = numpy.concatenate([[0], splits])
    ends = numpy.concatenate([splits, [len(order)]])
    g_start = numpy.zeros(ng, dtype=numpy.int64)
    g_end = numpy.zeros(ng, dtype=numpy.int64)
    g_ids = sk[starts]
    g_start[g_ids] = starts
    g_end[g_ids] = ends

    o_ci = valid_ci[order]
    o_cv = corner_vertex[o_ci]
    o_us = unit_sdir[o_ci]
    o_ut = unit_tdir[o_ci]
    o_w = w[o_ci]
    o_uv = uv[o_cv]

    active_v = numpy.flatnonzero(v_first >= 0)
    g_of_v = k_p[active_v]
    s0 = g_start[g_of_v]
    lens = g_end[g_of_v] - s0
    acc = numpy.zeros((nv, 3), dtype=numpy.float64)
    bit = numpy.zeros((nv, 3), dtype=numpy.float64)
    uv_tol2 = uv_tol * uv_tol

    chunk = 500_000
    cum = numpy.cumsum(lens)
    i0 = 0
    na = len(active_v)
    while i0 < na:
        base = int(cum[i0 - 1]) if i0 > 0 else 0
        i1 = int(numpy.searchsorted(cum, base + chunk, side="right"))
        if i1 <= i0:
            i1 = i0 + 1
        av = active_v[i0:i1]
        ls = lens[i0:i1]
        ss = s0[i0:i1]
        npairs = int(ls.sum())
        if npairs:
            p_v = numpy.repeat(av, ls)
            p_o = (numpy.repeat(ss, ls) + numpy.arange(npairs, dtype=numpy.int64)
                   - numpy.repeat(numpy.cumsum(ls) - ls, ls))
            if uv_tol == 0.0:
                du = o_uv[p_o] - uv[p_v]
                mv = (du[:, 0] == 0.0) & (du[:, 1] == 0.0)
            elif uv_tol > 0.0:
                du = o_uv[p_o] - uv[p_v]
                mv = (du[:, 0] * du[:, 0] + du[:, 1] * du[:, 1]) <= uv_tol2
            else:
                mv = numpy.ones(npairs, dtype=bool)
            p_v = p_v[mv]
            p_o = p_o[mv]
            p_c0 = v_first[p_v]

            ds = numpy.sum(o_us[p_o] * unit_sdir[p_c0], axis=1) > hard_dot
            if ds.any():
                pv_s, po_s = p_v[ds], p_o[ds]
                ws = o_w[po_s]
                for c in range(3):
                    acc[:, c] += numpy.bincount(pv_s, weights=o_us[po_s, c] * ws, minlength=nv)

            dt = numpy.sum(o_ut[p_o] * unit_tdir[p_c0], axis=1) > hard_dot
            if dt.any():
                pv_t, po_t = p_v[dt], p_o[dt]
                wt = o_w[po_t]
                for c in range(3):
                    bit[:, c] += numpy.bincount(pv_t, weights=o_ut[po_t, c] * wt, minlength=nv)
        i0 = i1

    return _orthogonalize_unity(acc, bit, nrm)


def tangents_legacy(pos, nrm, uv, tris):
    """Per-corner ``unit(proj_n(dP/du))`` unweighted sum per vertex, no welding."""
    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    nrm = numpy.asarray(nrm, dtype=numpy.float64)[:, :3]
    uv = numpy.asarray(uv, dtype=numpy.float64)[:, :2]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    nv = len(pos)
    if not nv or not len(tris):
        return _finish(numpy.zeros((nv, 3)), nrm, numpy.zeros((nv, 3)))
    corner_vertex, unit_sdir, unit_tdir, _abs_det, _angles = _corner_arrays(pos, uv, tris)
    n = _unit(nrm)
    nc = n[corner_vertex]
    p_us = _unit(unit_sdir - nc * numpy.sum(nc * unit_sdir, axis=1, keepdims=True))
    ones = numpy.ones(len(corner_vertex), dtype=numpy.float64)
    accumulated = _accumulate(corner_vertex, p_us, ones, nv)
    bitangent = _accumulate(corner_vertex, unit_tdir, ones, nv)
    return _finish(accumulated, nrm, bitangent)


def smooth_stored(pos, nrm):
    """Average of the *distinct* NORMAL values of every position group.

    The argument is the mesh's NORMAL channel and not the TANGENT slot: a
    borrowed slot is parallel to the shading normal, so averaging the shading
    normals of a position group is the closest approximation that needs no
    geometry.  It reaches 13.09 % of the vertices to better than 0.01 degrees,
    as a mean over the 1,051 measured meshes; the analysis probe's own build of
    the same rule reaches 11.97 % pooled over their 3,823,311 vertices, and the
    two builds were never compared bit for bit.  :func:`smooth_poly` is the
    better approximation of the same slot and needs Blender to run.  This rule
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


def smooth_poly(pos, tris, uv=None):
    """One unit Newell normal per Blender paired polygon, the source-polygon rule.

    It reproduces 51.39 % of the measured borrowed-slot vertices to better than
    0.01 degrees (62.01 % to better than one degree, median 0.0017 degrees),
    against 13.09 % for :func:`smooth_stored` and 3.57 % for :func:`smooth_face`.
    It needs Blender's own triangle pairing, so it is the one rule of this module
    that cannot run outside Blender; :mod:`himi_tangent_poly` carries the
    measured knobs and what they bind to.  ``uv`` is the first UV set or
    ``None``: without one the pairing runs with ``cmp_uvs`` off, which was
    measured at 51.03 % against 51.39 % with it.
    """
    from . import himi_tangent_poly

    if not himi_tangent_poly.available():
        # Outside Blender the family is left out of a measurement, so this is
        # only reached by a caller that pinned it by hand.
        raise ValueError("the HI3 TANGENT family %r needs Blender's triangle pairing"
                         % FAMILY_SMOOTH_POLY)
    direction = himi_tangent_poly.welded_directions(pos, tris, uv)
    return numpy.concatenate([direction, numpy.full((len(direction), 1), -1.0)], axis=1)


def smooth_outline_normal(pos, tris, uv=None):
    """Return ``(n, 3)`` unit outline smooth normals for HI3 1.0 TANGENT & 2.0 COLOR.

    Uses ``himi_tangent_poly`` (source-polygon weight-one Newell normals) inside
    Blender and falls back to equal-weight bitwise triangle weld outside Blender.
    """
    from . import himi_tangent_poly, tangent_weld

    pos = numpy.asarray(pos, dtype=numpy.float64)[:, :3]
    tris = numpy.asarray(tris, dtype=numpy.int64).reshape(-1, 3)
    if not len(pos) or not len(tris):
        return numpy.zeros((len(pos), 3), dtype=numpy.float64)
    if himi_tangent_poly.available():
        return himi_tangent_poly.welded_directions(pos, tris, uvs=uv, weights="one")
    return tangent_weld.welded_directions(pos, tris, weights="equal", weld="BITWISE")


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
    if family == FAMILY_SMOOTH_POLY:
        return smooth_poly(positions, triangles, uvs)
    raise ValueError("unknown HI3 TANGENT family %r (expected one of %s)"
                     % (family, FAMILIES))


def classify_slot(tangent, normal):
    """``TANGENT`` / ``SMOOTH_NORMAL`` / ``MIXED`` read from the stored channel.

    The two families are not separated by the stream offset - the same offset
    carries both - so the test is semantic: a real tangent is orthogonal to the
    shading normal and a smooth outline normal is parallel to it.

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
    Without it every family that can be built here is scored, so the
    source-polygon rule is left out of an interpreter that has no Blender.

    Returns ``(rows, best)``.  ``rows`` is one dict per family and ``best`` is
    the row with the highest exact share, ties decided by the smaller median
    angle.
    """
    rows = []
    best = None
    if not len(stored):
        return rows, best
    for family in (available_families(uvs) if families is None else families):
        generated = rebuild(positions, normals, uvs, triangles, family)
        if quantize is not None:
            generated = quantize(generated)
        # Only the two real-tangent generators derive a handedness; the two
        # approximations of the borrowed slot write the outline convention.
        rule = W_GENERATOR if family in REAL_TANGENT_FAMILIES else W_MINUS_ONE
        row = score(stored, generated, w_rule=rule)
        row["family"] = family
        rows.append(row)
        if best is None or _better(row, best):
            best = row
    return rows, best


def _better(row, other):
    """True when ``row`` beats ``other``: higher exact share, then smaller median angle."""
    return (row["exact"], -row["median_deg"]) > (other["exact"], -other["median_deg"])


def pick_for_slot(rows, slot):
    """The measured row an export writes for a slot of this kind.

    ``rows`` is what :func:`measure` returned.  A family that derives the other
    kind of vector is never picked: a normal written into a slot that stores a
    tangent is not a tangent, and a tangent written into a borrowed slot is not
    an outline normal.  ``None`` comes back when no family of the right kind was
    scored, which is what a mesh without a readable UV set does to the two
    real-tangent generators.
    """
    allowed = families_for_slot(slot)
    best = None
    for row in rows:
        if allowed is not None and row["family"] not in allowed:
            continue
        if best is None or _better(row, best):
            best = row
    return best

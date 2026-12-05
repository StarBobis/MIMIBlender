"""Verified GIMI TANGENT channel generation.

What the channel is
-------------------
On Genshin Impact avatar meshes the ``TANGENT`` slot does not hold a tangent.
It holds the *welded smooth normal* of the surface, and the outline pass
extrudes along it, which is why the channel exists: a normal welded across hard
edges keeps the extruded outline shell closed.  A minority of meshes are the
exception and really do store a UV tangent there, so nothing here may assume
the welded form without measuring it.

This module implements the generation rule that was measured against the
installed game build, plus the measurement that tells which variant of the rule
a given mesh follows.  It is pure numpy on purpose: no ``bpy`` import, so the
rule can be cross-checked outside Blender.

The rule
--------
1. Weld the vertices by position.  The verified key is *bitwise*: all three
   float32 coordinates must have identical bit patterns, after ``-0.0`` has
   been canonicalised to ``+0.0``.  No tolerance and no quantisation, because
   both were measured to merge positions that the shipped channel keeps apart.
   ``ROUNDED`` keeps the historical rounding key for meshes whose export
   transform leaves coincident positions in different bit patterns.
2. For every position group accumulate::

       n = normalize( sum over the triangles t touching the position of
                      w(t, p) * faceNormal(t) )

   ``faceNormal`` is the unit geometric normal of the exported triangle and
   ``w(t, p)`` is the corner angle (``angle``, the default), ``1`` (``equal``),
   the triangle area (``area``) or angle times area (``angle_area``).
   ``STORED_NORMAL`` replaces the face normal with the *stored* NORMAL of the
   corner's vertex, weighted once per incident corner.
3. Write ``(n, -1.0)``.  The shipped channel carries ``w = -1.0``; a small
   minority of vertices carry ``+1.0`` and the sign there does not select
   between different directions.
4. A group whose weighted sum cancels to within 1e-12 has no direction, so the
   generator falls back to the normal of the largest incident triangle (ties:
   the lowest triangle index) and counts the event.  A group that touches no
   triangle at all keeps a zero vector here; the caller never writes those
   vertices, so they retain their imported bytes.

The weight mode is a property of the individual mesh.  It is not per character
and not per body part: the same container can hold a hair mesh generated with
``equal`` weights, a hair mesh generated from the stored normals, and body
meshes that neither family reproduces.  Measure, do not assume.

``POLICY_HAIR`` is the one policy that is picked by the part of the model
instead of by a measurement.  It keeps whatever the mesh imported and only
falls back to the default family when there is nothing to keep, so choosing
"hair" never replaces shipped hair data with an approximation.
"""

import numpy


# Weight families of the geometric weld.  ``angle`` is the best family for
# every mesh measured unless the measurement says otherwise.
WEIGHTS = ("angle", "equal", "area", "angle_area")

# Weld keys.  BITWISE is the verified one; ROUNDED is kept because two objects
# with different export transforms can leave coincident positions in different
# float32 bit patterns, and only a rounded key welds those back together.
WELD_KEYS = ("BITWISE", "ROUNDED")

# How the fourth component is written.  The game stores -1.0, the legacy export
# negated whatever the source carried, and KEEP_SOURCE leaves it untouched.
W_MODES = ("GAME_MINUS_ONE", "KEEP_SOURCE", "LEGACY_FLIP")

# Policies that route through this module.  KEEP writes nothing at all, AUTO
# measures the stored channel and then picks the family that reproduces it.
POLICY_KEEP = "KEEP"
POLICY_AUTO = "AUTO"
POLICY_STORED_NORMAL = "STORED_NORMAL"
# The hair preset of the simple node view.  It keeps the shipped channel
# whenever the mesh still carries one, because the measured hair channels are
# authored and carry contributions from faces that are not shipped, so the
# welded families reproduce them far less often than they reproduce a body
# channel.  A mesh with no imported channel at all still gets the default
# family, because writing nothing would leave the channel as it came in.
POLICY_HAIR = "HAIR"
# The policies a user may pin by hand on a row.  The hair preset is not in this
# list: it is what the hair choice of the simple view resolves to.
MANUAL_POLICIES = (POLICY_KEEP, POLICY_AUTO, POLICY_STORED_NORMAL) + WEIGHTS
EXACT_POLICIES = (POLICY_KEEP, POLICY_AUTO, POLICY_HAIR, POLICY_STORED_NORMAL) + WEIGHTS


def is_exact_policy(policy) -> bool:
    """Return True when ``policy`` is one of the verified rebuild policies."""
    return policy in EXACT_POLICIES


def weld_groups(positions, weld: str = "BITWISE", precision: int = 8):
    """Group the vertices by position.

    Returns ``(group_of_vertex, group_count)``.  Two vertices are welded only
    when the key built from their positions is identical, so the result is
    stable under any deterministic transform applied before the export.
    """
    points = numpy.ascontiguousarray(positions[:, :3], dtype=numpy.float32)
    if weld == "BITWISE":
        # Adding +0.0 turns -0.0 into +0.0 without touching any other value, so
        # numerically equal positions weld while every other bit pattern stays
        # distinct.
        points = points + numpy.float32(0.0)
        key = points.view(numpy.uint32).reshape(len(points), 3)
    elif weld == "ROUNDED":
        key = numpy.round(points.astype(numpy.float64), int(precision))
    else:
        raise ValueError("unknown weld key %r (expected one of %s)" % (weld, WELD_KEYS))
    _unique, inverse, counts = numpy.unique(key, axis=0, return_inverse=True, return_counts=True)
    # NumPy 2 returns the inverse with the shape of the compared axis, so the
    # flat form has to be requested explicitly.
    return inverse.reshape(-1).astype(numpy.int64), int(len(counts))


def face_data(positions, triangles):
    """Return unit face normals ``(T, 3)``, areas ``(T,)`` and corner angles ``(T, 3)``."""
    points = numpy.asarray(positions, dtype=numpy.float64)[:, :3]
    index = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    p0, p1, p2 = points[index[:, 0]], points[index[:, 1]], points[index[:, 2]]
    cross = numpy.cross(p1 - p0, p2 - p0)
    length = numpy.linalg.norm(cross, axis=1)
    # A degenerate face contributes a zero vector instead of NaN.
    normals = cross / numpy.maximum(length, 1e-20)[:, None]
    area = 0.5 * length

    def corner_angle(a, b, c):
        # The angle at b, with both edges normalised first so the dot product
        # stays inside [-1, 1] for float32 inputs.
        u = a - b
        v = c - b
        u = u / numpy.maximum(numpy.linalg.norm(u, axis=1), 1e-20)[:, None]
        v = v / numpy.maximum(numpy.linalg.norm(v, axis=1), 1e-20)[:, None]
        return numpy.arccos(numpy.clip((u * v).sum(axis=1), -1.0, 1.0))

    angles = numpy.stack(
        [corner_angle(p1, p0, p2), corner_angle(p0, p1, p2), corner_angle(p0, p2, p1)],
        axis=1,
    )
    return normals, area, angles


def corner_weights(area, angles, weights: str):
    """Per-corner weights in interleaved corner order ``(t0c0, t0c1, t0c2, t1c0, ...)``."""
    if weights == "angle":
        return angles.reshape(-1)
    if weights == "equal":
        return numpy.ones(angles.size, dtype=numpy.float64)
    if weights == "area":
        return numpy.repeat(area / 3.0, 3)
    if weights == "angle_area":
        return angles.reshape(-1) * numpy.repeat(area, 3)
    raise ValueError("unknown weight family %r (expected one of %s)" % (weights, WEIGHTS))


def _accumulate(face_normals, area, angles, triangles, group_of_vertex, group_count,
                weights: str, stored_normals=None):
    """Accumulate one weighted direction per position group."""
    corner_groups = group_of_vertex[triangles].reshape(-1)
    if stored_normals is None:
        # A face normal is per triangle, so it is repeated into corner order.
        per_corner = numpy.repeat(face_normals, 3, axis=0)
    else:
        # A stored normal is per vertex, so it is indexed by the corner's vertex.
        per_corner = stored_normals[numpy.asarray(triangles, dtype=numpy.int64).reshape(-1)]
    corner_weight = corner_weights(area, angles, weights)
    accumulated = numpy.zeros((group_count, 3), dtype=numpy.float64)
    numpy.add.at(accumulated, corner_groups, per_corner * corner_weight[:, None])
    return accumulated


def _finish(accumulated, face_normals, area, triangles, group_of_vertex, group_count, stats):
    """Normalize the groups, applying the zero-sum fallback."""
    length = numpy.linalg.norm(accumulated, axis=1)
    cancelled = numpy.zeros(group_count, dtype=bool)
    isolated = numpy.zeros(group_count, dtype=bool)
    if (length <= 1e-12).any():
        flat_group = group_of_vertex[triangles].reshape(-1)
        flat_triangle = numpy.repeat(numpy.arange(len(triangles)), 3)
        for group in numpy.flatnonzero(length <= 1e-12):
            selection = flat_triangle[flat_group == group]
            if len(selection) == 0:
                # No incident triangle: the caller keeps the imported bytes of
                # this vertex, so a zero vector here is never written out.
                isolated[group] = True
                continue
            # The largest incident triangle decides; argmax returns the first
            # index on a tie, which is the lowest triangle index.
            accumulated[group] = face_normals[selection[int(numpy.argmax(area[selection]))]]
            cancelled[group] = True
        length = numpy.linalg.norm(accumulated, axis=1)
    if stats is not None:
        stats["positions"] = int(group_count)
        stats["zero_sum_positions"] = int(cancelled.sum())
        stats["zero_sum_vertices"] = int(cancelled[group_of_vertex].sum())
        stats["positions_without_triangles"] = int(isolated.sum())
        stats["vertices_without_triangles"] = int(isolated[group_of_vertex].sum())
    unit = accumulated / numpy.maximum(length, 1e-20)[:, None]
    return unit[group_of_vertex]


def welded_directions(positions, triangles, weights: str = "angle", weld: str = "BITWISE",
                      precision: int = 8, stored_normals=None, stats=None):
    """Per-vertex unit direction, identical for every vertex of a position group.

    ``stored_normals`` selects the stored-normal family: the corner's own NORMAL
    is accumulated once per incident corner instead of the face normal.

    ``stats``, when given, receives the zero-sum and isolated counters.
    """
    index = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    if not len(index):
        return numpy.zeros((len(positions), 3), dtype=numpy.float64)
    face_normals, area, angles = face_data(positions, index)
    if stored_normals is not None:
        stored_normals = numpy.asarray(stored_normals, dtype=numpy.float64)[:, :3]
        stored_normals = stored_normals / numpy.maximum(
            numpy.linalg.norm(stored_normals, axis=1, keepdims=True), 1e-20)
    group_of_vertex, group_count = weld_groups(positions, weld=weld, precision=precision)
    accumulated = _accumulate(face_normals, area, angles, index, group_of_vertex, group_count,
                              weights, stored_normals)
    return _finish(accumulated, face_normals, area, index, group_of_vertex, group_count, stats)


def compare(stored, regenerated):
    """Chord statistics between a stored channel and a regenerated one.

    ``median`` / ``p90`` / ``max`` and the ``exact_*`` shares are chords
    ``|s - r|`` in ``[0, 2]``; ``*_angle`` / ``*_deg`` are the true angles
    ``2 * asin(chord / 2)``.  The chord is the robust form: the dot-product
    arccos is badly conditioned when both vectors are unit length to within
    float32 noise.
    """
    source = numpy.asarray(stored, dtype=numpy.float64)[:, :3]
    target = numpy.asarray(regenerated, dtype=numpy.float64)[:, :3]
    chord = numpy.linalg.norm(source - target, axis=1)
    angle = 2.0 * numpy.arcsin(numpy.clip(chord / 2.0, 0.0, 1.0))
    return {
        "count": int(len(chord)),
        "exact_1e_6": float((chord < 1e-6).mean()),
        "exact_1e_5": float((chord < 1e-5).mean()),
        "exact_1e_4": float((chord < 1e-4).mean()),
        "median": float(numpy.median(chord)),
        "p90": float(numpy.percentile(chord, 90)),
        "max": float(chord.max()),
        "median_angle": float(numpy.median(angle)),
        "median_deg": float(numpy.degrees(numpy.median(angle))),
    }


def _position_chords(stored_group, regenerated, representative):
    """Chord error of one candidate, measured once per position group."""
    chord = numpy.linalg.norm(stored_group - regenerated[representative], axis=1)
    return {
        "exact": float((chord < 1e-5).mean()),
        "median": float(numpy.median(chord)),
        "p90": float(numpy.percentile(chord, 90)),
        "max": float(chord.max()),
    }


def measure(positions, triangles, stored_channel, stored_normals=None, weld_keys=WELD_KEYS,
            precision: int = 8, quantize=None):
    """Score every candidate policy against the stored channel.

    ``stored_channel`` is the channel as the game shipped it, in the same
    vertex order as ``positions``.  The comparison is per position group: the
    group's last vertex is the representative, exactly as the verification
    probes did, so a position that carries two different stored values can only
    ever count as a hit for one of them.

    ``precision`` is the rounding precision of the ``ROUNDED`` key.  It has to
    be the value the caller will write with, otherwise a coarse key would be
    scored at the default precision and the reported share would describe bytes
    the export never produces.

    ``quantize`` rounds a regenerated direction the way the destination field
    will store it.  The exported TANGENT is float32 on the measured meshes and
    an integer on the SNORM/UNORM layouts, so measuring the value that is
    actually written keeps the report comparable with the shipped channel
    instead of reporting a precision the buffer cannot hold.

    Returns ``(rows, best)``.  ``rows`` is one dict per candidate and ``best``
    is the row with the highest exact share, ties decided by the smaller median
    chord.
    """
    index = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    stored = numpy.asarray(stored_channel, dtype=numpy.float64)[:, :3]
    if not len(index) or not len(stored):
        return [], None
    if stored_normals is not None:
        stored_normals = numpy.asarray(stored_normals, dtype=numpy.float64)[:, :3]

    rows = []
    best = None
    for weld in weld_keys:
        group_of_vertex, group_count = weld_groups(positions, weld=weld, precision=precision)
        representative = numpy.zeros(group_count, dtype=numpy.int64)
        representative[group_of_vertex] = numpy.arange(len(group_of_vertex))
        stored_group = stored[representative]

        candidates = [(family, None, family) for family in WEIGHTS]
        if stored_normals is not None:
            # Once per incident corner, which is the verified stored-normal rule.
            candidates.append((POLICY_STORED_NORMAL, stored_normals, "equal"))

        for policy, normals, weights in candidates:
            directions = welded_directions(positions, index, weights=weights, weld=weld,
                                           precision=precision, stored_normals=normals)
            if quantize is not None:
                # Score what the destination field can actually store.
                directions = quantize(directions)
            row = {"policy": policy, "weld": weld, "positions": group_count}
            row.update(_position_chords(stored_group, directions, representative))
            rows.append(row)
            if best is None or (row["exact"], -row["median"]) > (best["exact"], -best["median"]):
                best = row
    return rows, best


def stored_w_histogram(stored_channel):
    """Return ``{w value: vertex count}`` of a stored channel.

    A mesh whose coincident vertex copies carry both signs is one of the
    populations that no single rule explains, so the split is reported.
    """
    values = numpy.asarray(stored_channel, dtype=numpy.float64)
    if values.ndim != 2 or values.shape[1] < 4:
        return {}
    unique, counts = numpy.unique(values[:, 3], return_counts=True)
    return {float(value): int(count) for value, count in zip(unique, counts)}

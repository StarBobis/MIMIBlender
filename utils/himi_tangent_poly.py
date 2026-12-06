"""Honkai Impact 3rd borrowed TANGENT slot: the source-polygon rule.

Why this module exists
----------------------
The HI3 borrowed slot holds a smooth outline normal welded by position.  The
triangle model of :mod:`himi_tangent` reaches 9.06 % of the vertices of the
1,051 measured borrowed-slot meshes, and the two approximations that read
positions and normals reach 13.09 % and 3.57 %.  What the shipped channel
follows is the *source polygon* of the mesh: pairing the triangles back into
quads and accumulating one unit normal per polygon, weighted by one and welded
by position, reaches 51.39 % of the vertices to better than 0.01 degrees
(62.01 % to better than one degree, median 0.0017 degrees).

So this rule needs Blender's pairing and nothing else.  It is the only rule of
the HI3 set that cannot be written in pure numpy: ``bmesh.ops.join_triangles``
is the measured part of it.  On the 200-mesh subset the probe's own greedy
dihedral pairing reaches 23.86 % with the same polygon normal and the same
weight, against 48.50 % for Blender's pairing on that subset, so the pairing is
what carries the result and not the normal formulation.  The ``bpy`` and
``bmesh`` imports therefore live inside the functions, so this module stays
importable outside Blender and the caller can skip the family when Blender is
not there.

The four knobs
--------------
The numbers above belong to Blender 5.2.0 LTS with

* ``angle_face_threshold`` = 40 degrees
* ``angle_shape_threshold`` = 40 degrees
* ``topology_influence`` = 1.0
* ``cmp_uvs`` = True when the mesh carries a first UV set

They are module constants on purpose.  A different Blender version or a
different threshold pair is a different rule and has to be measured again;
:func:`knob_line` names what a measurement ran on.

A polygon Blender refuses to pair stays two lone triangles, and nothing in the
return value says so.  On a synthetic grid whose cells are sheared past the
pinned thresholds the rule stops reproducing its own source polygons and
silently measures as the triangle model instead.  Measured: the error against a
known ground truth jumps from 0 to 2.56 degrees between a shear of 0.8 and one
of 1.2, and the binding knob is ``SHAPE_ANGLE_DEGREES`` alone - relaxing
``FACE_ANGLE_DEGREES`` to 180 degrees leaves the error at 2.56, relaxing the
shape threshold to 180 degrees brings it back to 0.  That is the threshold doing
its job, not a bug, but it means a mesh of strongly skewed quads is measured on
a different rule than this docstring describes and only the numbers a
measurement prints will show it.

Two weight modes
----------------
``welded_directions`` takes a ``weights`` argument, because the same pairing and
the same unit polygon normal were measured twice and only the weight differs:

``"one"``
    one weight per polygon corner.  This is the HI3 rule above, and the whole
    published HI3 evidence belongs to it.
``"angle"``
    the polygon's **own interior corner angle** - the angle the two polygon
    edges make at that corner.  This is the weight Honkai: Star Rail's channel
    follows, and :mod:`srmi_tangent` names it ``SMOOTH_POLY_ANGLE``.

The angle is a property of the polygon, not of the triangulation the mesh was
delivered with, which is exactly why it cannot be read off the triangles the
way the earlier HSR probes read theirs.  The weight-one path below is left
byte for byte as it was measured, so adding the second mode cannot move any
published HI3 number.

Two shares, two definitions
---------------------------
51.39 % is the share the offline analysis reports: the mean of
``error < 0.01`` over the vertices whose error is finite.  The node scores with
:func:`himi_tangent.score`, which takes the same mean over every vertex the
index buffer references and counts a vertex that has no direction as 90
degrees.  Under that definition the same cohort gives 0.5127 pooled and 0.5 or
more on 588 of the 1,051 meshes, and that is the number AUTO acts on.

What is measured and what is not
--------------------------------
``cmp_uvs`` is the only knob that depends on the mesh.  With a first UV set the
rule reaches 51.39 %, and with ``cmp_uvs`` switched off it reaches 51.03 % -
the UV comparison only changes which triangles pair up, never how a polygon
normal is built.  A bmesh that carries no UV layer at all was measured too and
gave exactly the ``cmp_uvs`` off numbers, so the no-UV path of an export is
covered.  Blender produced a triangle or a quad for every face of every mesh of
the cohort, so the branch below that reads a longer ring is a safety net and not
a measured path.

The pairing depends on order, because ``join_triangles`` walks the faces in
order and a repeated triangle keeps its first occurrence.  Permuting vertex,
triangle and corner order at random moves 1.18 % of the vertices by more than
0.01 degrees and flips the AUTO decision of 8 of the 1,051 meshes.  The order an
export really produces is milder: the exporter renumbers vertices by first
appearance and leaves the triangle and the corner order alone, which moves no
AUTO decision at all, although 193 meshes change their exact share by up to
4.8 percentage points.

The fourth component follows the outline slot convention, which is -1.
"""

import math

import numpy


# The pinned knobs of the measured rule.  Changing any of them measures a
# different rule, so they are constants here rather than arguments.
FACE_ANGLE_DEGREES = 40.0
SHAPE_ANGLE_DEGREES = 40.0
TOPOLOGY_INFLUENCE = 1.0

# A polygon whose Newell sum is shorter than this has no area at all.  The probe
# that measured the rule divides by this floor, so a collapsed polygon
# contributes a zero vector instead of a denormal one.
_TINY = 1e-30


def available():
    """True when Blender's own triangle pairing can be used in this process.

    Importing ``bpy`` is not enough: an empty ``bpy`` directory on the path is
    a namespace package that imports cleanly and then fails deep inside the
    pairing, so the runtime itself has to be there.
    """
    try:
        import bmesh
        import bpy
    except ImportError:
        return False
    return hasattr(bpy, "app") and hasattr(bmesh, "ops")


def blender_version():
    """Return the Blender build this rule runs on, or an empty string."""
    try:
        import bpy
    except ImportError:
        return ""
    return str(getattr(getattr(bpy, "app", None), "version_string", ""))


def knob_line():
    """One line naming the Blender build and the knobs the numbers bind to."""
    return ("blender %s  face %.1f deg  shape %.1f deg  topology_influence %.1f  "
            "cmp_uvs when a first UV set exists"
            % (blender_version() or "unknown", FACE_ANGLE_DEGREES,
               SHAPE_ANGLE_DEGREES, TOPOLOGY_INFLUENCE))


def _unit(values):
    """Normalise rows, dividing by the probe's floor instead of by zero."""
    length = numpy.linalg.norm(values, axis=-1, keepdims=True)
    return values / numpy.maximum(length, _TINY)


def _kept_triangles(triangles):
    """Indices of the triangles that survive the position weld.

    A triangle whose three corners weld to fewer than three positions carries no
    area, and a triangle that repeats an earlier one would make bmesh refuse the
    face.  Both are dropped before the pairing, exactly as the probe that
    measured the rule dropped them; the first occurrence of a repeated triangle
    is the one that is kept.
    """
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    distinct = (a != b) & (b != c) & (a != c)
    candidates = numpy.flatnonzero(distinct)
    if not len(candidates):
        return candidates
    # Sorting the corners makes a triangle and its rotated or reversed spelling
    # one key, so the duplicate test needs no packed integer and cannot overflow
    # on a mesh with a lot of positions.
    ordered = numpy.sort(triangles[candidates], axis=1)
    _unique, first = numpy.unique(ordered, axis=0, return_index=True)
    return numpy.sort(candidates[first])


def _build_bmesh(positions, triangles, corner_uvs):
    """Return a welded bmesh with one triangle face per kept triangle."""
    import bmesh

    mesh = bmesh.new()
    # One bmesh vertex per welded position, created in group order, so a bmesh
    # vertex index is also the index of its position group.
    vertices = [mesh.verts.new((float(p[0]), float(p[1]), float(p[2])))
                for p in positions]
    mesh.verts.ensure_lookup_table()
    uv_layer = None
    if corner_uvs is not None:
        uv_layer = mesh.loops.layers.uv.new("uv0")
    for index in range(len(triangles)):
        a, b, c = (int(value) for value in triangles[index])
        try:
            face = mesh.faces.new((vertices[a], vertices[b], vertices[c]))
        except ValueError:
            # bmesh refuses a face it already has.  Such a triangle pairs with
            # nothing and contributes nothing, exactly as in the probe.
            continue
        if uv_layer is not None:
            # The UV set is per vertex, so the corner UVs follow the corner
            # order the face was created with.
            corner = corner_uvs[index]
            for slot, loop in enumerate(face.loops):
                loop[uv_layer].uv = (float(corner[slot, 0]), float(corner[slot, 1]))
    mesh.faces.ensure_lookup_table()
    # join_triangles reads the stored face normals, so they have to be current
    # before the pairing runs.
    mesh.normal_update()
    return mesh


def _read_rings(mesh):
    """Ordered vertex index ring of every polygon of a joined bmesh."""
    # index_update numbers the vertices in creation order, which is the order
    # the positions were handed over in.  Reading the rings straight out of
    # bmesh avoids creating and removing a temporary mesh datablock.
    mesh.verts.index_update()
    mesh.faces.ensure_lookup_table()
    counts = numpy.fromiter((len(face.verts) for face in mesh.faces),
                            dtype=numpy.int32, count=len(mesh.faces))
    rings = numpy.fromiter((vertex.index for face in mesh.faces
                            for vertex in face.verts),
                           dtype=numpy.int64, count=int(counts.sum()))
    return counts, rings


def _corner_angles(points, size):
    """Interior angle of every polygon corner, in ring order.

    ``points`` is ``(polygons, size, 3)``.  The angle is the one the two polygon
    edges make at that corner, taken with ``atan2`` of the cross product length
    against the dot product so an obtuse corner keeps its real value instead of
    being clipped by an ``arccos``.  It is unsigned, so it does not care which
    way the ring winds.
    """
    angles = numpy.empty((len(points), size), dtype=numpy.float64)
    for corner in range(size):
        current = points[:, corner]
        # Rolling by one step is the previous and the next corner of the ring,
        # which is what makes a triangle's own corner angle and a quad's corner
        # angle come out of the same loop.
        following = points[:, (corner + 1) % size] - current
        previous = points[:, (corner - 1) % size] - current
        angles[:, corner] = numpy.arctan2(
            numpy.linalg.norm(numpy.cross(following, previous), axis=1),
            numpy.sum(following * previous, axis=1))
    return angles


def _accumulate(positions, counts, rings, group_count, weights="one"):
    """One unit Newell normal per polygon, into every corner group.

    Polygons are handled one size at a time, because the ring length decides how
    many fan triangles the Newell sum needs.  Blender's pairing produced only
    triangles and quads on the measured cohort, so a longer ring is handled by
    the same fan rather than by dropping the polygon.

    ``weights`` is ``"one"`` or ``"angle"``; see the module docstring.  The
    weight-one branch is written out separately on purpose: it has to stay
    byte for byte the expression the HI3 numbers were measured with, so the
    angle branch may never be reached by refactoring it into a shared one.
    """
    if weights not in ("one", "angle"):
        raise ValueError("unknown source-polygon weight mode %r (expected 'one' or 'angle')"
                         % (weights,))
    accumulated = numpy.zeros((group_count, 3), dtype=numpy.float64)
    if not len(counts):
        return accumulated
    starts = numpy.concatenate([[0], numpy.cumsum(counts)[:-1]])
    for size in numpy.unique(counts):
        selection = numpy.flatnonzero(counts == size)
        index = starts[selection][:, None] + numpy.arange(size, dtype=numpy.int64)[None, :]
        ring = rings[index]
        points = positions[ring]
        # The Newell sum of the polygon: a fan from corner zero.  For a quad it
        # is algebraically cross(P2 - P0, P3 - P1), which is the form the probe
        # measured, so no diagonal has to be identified.
        normal = numpy.zeros((len(selection), 3), dtype=numpy.float64)
        for corner in range(1, size - 1):
            normal += numpy.cross(points[:, corner] - points[:, 0],
                                  points[:, corner + 1] - points[:, 0])
        normal = _unit(normal)
        flat = ring.reshape(-1)
        if weights == "one":
            for column in range(3):
                accumulated[:, column] += numpy.bincount(
                    flat, weights=numpy.repeat(normal[:, column], size),
                    minlength=group_count)
            continue
        # One angle per corner, flattened in the same ring order the repeated
        # normal is in, so the two line up corner by corner.
        angles = _corner_angles(points, int(size)).reshape(-1)
        for column in range(3):
            accumulated[:, column] += numpy.bincount(
                flat, weights=numpy.repeat(normal[:, column], size) * angles,
                minlength=group_count)
    return accumulated


def welded_directions(positions, triangles, uvs=None, weights="one"):
    """Per-vertex unit direction of the source-polygon rule.

    ``uvs`` is the first UV set of the mesh or ``None``.  It is never required:
    without it the pairing runs with ``cmp_uvs`` off, which was measured at
    51.03 % against 51.39 % with it.  ``weights`` is ``"one"`` for the measured
    HI3 rule and ``"angle"`` for the measured HSR one.
    """
    import bmesh

    from . import himi_tangent

    positions = numpy.asarray(positions)[:, :3]
    triangles = numpy.asarray(triangles, dtype=numpy.int64).reshape(-1, 3)
    if not len(positions) or not len(triangles):
        return numpy.zeros((len(positions), 3), dtype=numpy.float64)
    # The weld key is the one every other HI3 rule uses, so a position group
    # means the same thing here as it does in the rest of the module.
    group, representative = himi_tangent.weld_groups(positions)
    welded = positions[representative].astype(numpy.float64)
    group_count = len(representative)
    welded_triangles = group[triangles]
    kept = _kept_triangles(welded_triangles)
    corner_uvs = None
    if uvs is not None:
        corner_uvs = numpy.asarray(uvs, dtype=numpy.float64)[triangles][kept]
    mesh = None
    try:
        mesh = _build_bmesh(welded, welded_triangles[kept], corner_uvs)
        bmesh.ops.join_triangles(
            mesh, faces=mesh.faces[:], cmp_seam=False, cmp_sharp=False,
            cmp_uvs=corner_uvs is not None, cmp_vcols=False, cmp_materials=False,
            angle_face_threshold=math.radians(FACE_ANGLE_DEGREES),
            angle_shape_threshold=math.radians(SHAPE_ANGLE_DEGREES),
            topology_influence=float(TOPOLOGY_INFLUENCE))
        counts, rings = _read_rings(mesh)
    finally:
        # The bmesh is always released, so a failure while building it or while
        # pairing cannot leak one into the export.
        if mesh is not None:
            mesh.free()
    accumulated = _accumulate(welded, counts, rings, group_count, weights=weights)
    return _unit(accumulated)[group]

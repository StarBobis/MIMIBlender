"""Split one mesh by the part layout of a reference model, then move weights.

The Mod workflow this module serves
===================================

Making a replacement Mod usually starts from two models:

- the reference model, already cut into the parts the game draws (a reversed
  game mesh: hair, torso, skirt, boots, ...). Every part is bound to the game
  skeleton and carries correct skinning weights;
- the new model the user wants to put into the game. It is habitually one
  whole piece with no game weights at all.

The add-on has to shape the new model into the reference part layout, then
copy the weights of each reference part onto the matching new part. The
existing "split by loose parts" and "split by vertex group" buttons cannot do
that: they only look at the mesh itself, so a one-piece dress stays one piece.

How a vertex picks its part
===========================

Three matching modes answer the same question: which reference part does this
vertex belong to?

- SURFACE: nearest reference surface (BVH tree). The border follows the shape
  of the reference part, so a hand that overlaps a sleeve still lands on the
  correct side. Recommended default.
- VERTEX: nearest reference vertex (KD tree). Closer to the plain "find the
  nearest vertex" intuition, but the border can be noisy.
- CENTER: nearest bounding-box centre. Only reasonable when the parts are far
  apart and roughly convex.

Face labels are then smoothed by a majority vote over shared edges, which
removes the single-face islands a nearest-surface test leaves on a curved
seam.

Two split paths
===============

- The copy path rebuilds every part with bmesh. It is fast and deterministic,
  but it loses shape keys and custom split normals.
- The Edit Mode path separates the selected faces with Blender's own
  ``mesh.separate``. It keeps shape keys, vertex groups and custom normals,
  which is why it is chosen automatically whenever the target has shape keys.

Only the reference objects are read, never modified. The target object either
becomes the first part or is hidden, so a user never loses the original mesh
by accident.

Why the weights are copied by hand
==================================

Blender's Data Transfer modifier gives exactly the result a user wants, but
the transfer has to be baked into the mesh with ``modifier_apply``, and
Blender refuses to apply a modifier to a mesh that owns shape keys. WWMI and
YYSLS models depend on shape keys, so the modifier path fails on precisely the
models this feature is built for. The transfer below therefore reads the
reference weights, samples the nearest triangle, and writes the result
through the vertex group API, which works on a mesh with shape keys.

Everything here takes objects and plain numbers, so the functions can be
tested inside headless Blender without registering a single operator.
"""

import bmesh
import bpy

from collections import Counter

from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

from .weight_audit_utils import WeightAuditUtils


# Custom property on a split part: the reference object that supplies weights.
SOURCE_KEY = "mimi_part_split_source"

# Custom property on a split part: the target object the part was cut from.
BASE_KEY = "mimi_part_split_base"

# Temporary face attribute that carries the part number during an Edit Mode
# separation. It is removed again from every part before the operator ends.
LABEL_ATTRIBUTE = "mimi_part_split_label"

# Native Edit Mode separation ignores hidden geometry. These mesh layers can
# travel as ordinary attributes during the cut and regain their names after it.
_HIDE_ATTRIBUTES = (".hide_vert", ".hide_edge", ".hide_poly")

# Temporary corner colour attribute written by the preview button.
PREVIEW_ATTRIBUTE = "mimi_part_split_preview"

# Matching modes. The values are stored in the scene property, so the strings
# are identifiers (never translated) while the UI supplies their captions.
MATCH_SURFACE = "SURFACE"
MATCH_VERTEX = "VERTEX"
MATCH_CENTER = "CENTER"

# Part name used for "everything else" when the user recorded only one
# reference part. It stays ASCII because it becomes an object name, and object
# names end up in file names and INI sections later.
REST_PART_NAME = "rest"

# Split path captions returned to the caller. They are identifiers, not
# sentences: the panel translates them for display.
PATH_COPY = "copy"
PATH_EDIT_MODE = "edit_mode"

# The batch weight writer groups equal weights before calling the vertex group
# API, because one call per vertex would be slow on a dense mesh. 1/4096 is far
# below any weight that survives cleaning, so the rounding is invisible.
_WEIGHT_SCALE = 4096.0


# ---------------------------------------------------------------------------
# Small geometry helpers
# ---------------------------------------------------------------------------

def world_bounding_box(obj):
    """Return the world space (minimum, maximum) corners of an object's box.

    ``obj.bound_box`` is in local space and is the cached object bound, which
    is what the user sees as the part's extent in the viewport.
    """
    matrix = obj.matrix_world
    corners = [matrix @ Vector(corner) for corner in obj.bound_box]
    minimum = Vector((
        min(corner.x for corner in corners),
        min(corner.y for corner in corners),
        min(corner.z for corner in corners),
    ))
    maximum = Vector((
        max(corner.x for corner in corners),
        max(corner.y for corner in corners),
        max(corner.z for corner in corners),
    ))
    return minimum, maximum


def world_vertices(obj):
    """Return every vertex of the object's own mesh in world space."""
    matrix = obj.matrix_world
    return [matrix @ vertex.co for vertex in obj.data.vertices]


def object_positions(obj):
    """Return the target vertex positions used by the matching step."""
    return world_vertices(obj)


def bounding_box_lower_bound(point, minimum, maximum):
    """Return the shortest possible distance from a point to a box.

    This is a lower bound of the real distance to the geometry inside the box,
    so a part whose bound is already farther away than the best hit so far can
    be skipped without querying its tree.
    """
    dx = max(minimum.x - point.x, 0.0, point.x - maximum.x)
    dy = max(minimum.y - point.y, 0.0, point.y - maximum.y)
    dz = max(minimum.z - point.z, 0.0, point.z - maximum.z)
    return (dx * dx + dy * dy + dz * dz) ** 0.5


def triangle_barycentric(point, vertex_a, vertex_b, vertex_c):
    """Return the barycentric coordinates of ``point`` on a triangle.

    The result is clamped to the triangle, because the sampled point always
    lies on the closest triangle but rounding can push one coordinate a hair
    below zero.
    """
    edge_ab = vertex_b - vertex_a
    edge_ac = vertex_c - vertex_a
    relative = point - vertex_a
    d00 = edge_ab.dot(edge_ab)
    d01 = edge_ab.dot(edge_ac)
    d11 = edge_ac.dot(edge_ac)
    d20 = relative.dot(edge_ab)
    d21 = relative.dot(edge_ac)
    denominator = d00 * d11 - d01 * d01
    # A degenerate triangle has no usable barycentric frame; give its first
    # vertex the full weight instead of dividing by zero.
    if abs(denominator) < 1e-12:
        return 1.0, 0.0, 0.0
    weight_b = (d11 * d20 - d01 * d21) / denominator
    weight_c = (d00 * d21 - d01 * d20) / denominator
    weight_a = 1.0 - weight_b - weight_c
    clamped = [max(0.0, min(1.0, value))
               for value in (weight_a, weight_b, weight_c)]
    total = sum(clamped)
    if total <= 0.0:
        return 1.0, 0.0, 0.0
    return clamped[0] / total, clamped[1] / total, clamped[2] / total


# ---------------------------------------------------------------------------
# Reference parts
# ---------------------------------------------------------------------------

class ReferencePart:
    """One reference part with its matching structures built only on demand.

    Building the BVH / KD tree once per part and reusing it for every vertex of
    the target is what keeps the operator usable on a dense mesh: twenty parts
    build twenty trees, instead of evaluating the dependency graph once per
    vertex and part.
    """

    def __init__(self, obj):
        # The object itself is kept so the split result can store its name.
        self.object = obj
        self.name = obj.name
        # The cached object bound is enough for both the centre mode and the
        # pruning test of the surface mode.
        self.minimum, self.maximum = world_bounding_box(obj)
        self.center = (self.minimum + self.maximum) * 0.5
        # The trees are built on first use; a CENTER run never touches them.
        self._bvh = None
        self._kd_tree = None

    def bvh(self):
        """Return the world space BVH of the evaluated mesh, built on demand."""
        if self._bvh is None:
            self._bvh = build_world_bvh(self.object)
        return self._bvh

    def kd_tree(self):
        """Return a world space KD tree of the object's own vertices.

        The evaluated mesh is deliberately not used here: the vertex mode is
        defined as "nearest original vertex", and a modifier that moves the
        surface (an Armature in a posed state, for example) would make the
        nearest vertex and the surface answer disagree.
        """
        if self._kd_tree is None:
            positions = world_vertices(self.object)
            tree = KDTree(len(positions))
            for index, position in enumerate(positions):
                tree.insert(position, index)
            tree.balance()
            self._kd_tree = tree
        return self._kd_tree


def build_world_bvh(obj):
    """Return a world space BVH of the object's evaluated surface."""
    dependency_graph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(dependency_graph)
    mesh = evaluated.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.transform(obj.matrix_world)
        return BVHTree.FromBMesh(bm)
    finally:
        bm.free()
        evaluated.to_mesh_clear()


def _finish_label(best_index, distance, max_distance, rest_class, far_count):
    """Apply the maximum-distance rule to one already matched vertex.

    Returns the final label and how many vertices were farther than
    ``max_distance``; a vertex moved into ``rest_class`` is counted too.
    ``rest_class`` is only supplied when the plan has exactly one reference
    part. The count belongs to this matching step.
    """
    if max_distance > 0.0 and distance > max_distance:
        if rest_class is not None:
            return rest_class, far_count + 1
        return best_index, far_count + 1
    return best_index, far_count


def label_vertices(positions, parts, mode=MATCH_SURFACE, max_distance=0.0,
                   rest_class=None):
    """Assign every target vertex to one reference part.

    Args:
        positions: world space coordinates of the target vertices.
        parts: list of ``ReferencePart`` objects, already ordered.
        mode: one of MATCH_SURFACE / MATCH_VERTEX / MATCH_CENTER.
        max_distance: vertices farther than this from their part are reported
            (or moved into ``rest_class``). Zero disables the rule.
        rest_class: label used for vertices beyond ``max_distance``.

    Returns:
        ``(labels, far_count)`` where ``labels`` has one integer per position.
    """
    labels = [0] * len(positions)
    if not parts:
        return labels, 0

    far_count = 0

    if mode == MATCH_CENTER:
        # Only the centres are needed here, so no tree is ever built.
        centers = [part.center for part in parts]
        for index, point in enumerate(positions):
            best_index, best_distance = 0, float("inf")
            for part_index, center in enumerate(centers):
                distance = (point - center).length
                if distance < best_distance:
                    best_index, best_distance = part_index, distance
            labels[index], far_count = _finish_label(
                best_index, best_distance, max_distance, rest_class, far_count)
        return labels, far_count

    if mode == MATCH_VERTEX:
        trees = [part.kd_tree() for part in parts]
        for index, point in enumerate(positions):
            best_index, best_distance = 0, float("inf")
            for part_index, tree in enumerate(trees):
                found = tree.find(point)
                # An empty tree returns (None, None, ...); skipping keeps the
                # remaining parts in the race.
                if found is None or found[0] is None:
                    continue
                if found[2] < best_distance:
                    best_index, best_distance = part_index, found[2]
            labels[index], far_count = _finish_label(
                best_index, best_distance, max_distance, rest_class, far_count)
        return labels, far_count

    # MATCH_SURFACE is the default and the only mode that walks every BVH.
    trees = [part.bvh() for part in parts]
    boxes = [(part.minimum, part.maximum) for part in parts]
    for index, point in enumerate(positions):
        best_index, best_distance = 0, float("inf")
        for part_index, tree in enumerate(trees):
            # Skip a part that cannot beat the best hit found so far.
            lower_bound = bounding_box_lower_bound(point, *boxes[part_index])
            if lower_bound >= best_distance:
                continue
            found = tree.find_nearest(point)
            if found is None or found[0] is None:
                continue
            if found[3] < best_distance:
                best_index, best_distance = part_index, found[3]
        labels[index], far_count = _finish_label(
            best_index, best_distance, max_distance, rest_class, far_count)
    return labels, far_count


def face_labels(mesh, vertex_labels):
    """Give every face the part most of its vertices voted for."""
    labels = []
    for polygon in mesh.polygons:
        votes = Counter(vertex_labels[index] for index in polygon.vertices)
        labels.append(votes.most_common(1)[0][0])
    return labels


# ---------------------------------------------------------------------------
# Border refinement
#
# Why the old majority vote had to go
# -----------------------------------
# The first version of this feature smoothed the *face* labels by majority vote
# and offered a "border smoothing" count. Measured on a real reversed model,
# that parameter changes nothing at all: a regular saw tooth is a 2-vs-2 tie on
# a quad, and the vote only flips on a strict majority, so 0 and 48 passes give
# byte-identical results.
#
# What a user calls a "chewed" border is really two defects:
#
# 1. the border is decided per vertex, so it zig-zags between triangles;
# 2. small islands of one label survive inside another label, which fragments
#    one seam into hundreds of tiny rings (measured: 245 rings on that model).
#
# The two routines below address them separately. Both are measured in the
# test suite, so the effect is a number rather than an impression.
# ---------------------------------------------------------------------------

# A distance assigned to a part that the band does not evaluate. It only has to
# be larger than any real distance; the argmin never picks it in practice.
_FAR_DISTANCE = 1e6


def mesh_edges(mesh):
    """Return the mesh edges as an (E, 2) int64 array for numpy work."""
    import numpy

    buffer = numpy.empty(len(mesh.edges) * 2, dtype=numpy.int64)
    mesh.edges.foreach_get("vertices", buffer)
    return buffer.reshape(-1, 2)


def _neighbour_mean(edges, values):
    """Return (sum of neighbour values, neighbour count) for every vertex."""
    import numpy

    vertex_count = len(values)
    total = (numpy.bincount(edges[:, 0], weights=values[edges[:, 1]],
                            minlength=vertex_count)
             + numpy.bincount(edges[:, 1], weights=values[edges[:, 0]],
                              minlength=vertex_count))
    degree = (numpy.bincount(edges[:, 0], minlength=vertex_count)
              + numpy.bincount(edges[:, 1], minlength=vertex_count))
    return total, degree


def border_band(edges, labels, rings):
    """Return the vertices within ``rings`` hops of a label border.

    Refinement only ever moves vertices near a border, so evaluating the
    distance to every part for the whole mesh would be wasted work on a dense
    model. The band keeps that cost proportional to the border length instead
    of the vertex count.

    The walk itself is done with numpy over the edge array. A Python adjacency
    list per call is O(vertices + edges) in interpreted code and dominated the
    refinement on a 260k vertex mesh (measured about one second), while the
    vectorised version keeps the same result at a fraction of the cost.
    """
    import numpy

    labels = numpy.asarray(labels, dtype=numpy.int64)
    vertex_count = len(labels)
    if vertex_count == 0 or len(edges) == 0 or rings < 0:
        return set()

    first = edges[:, 0]
    second = edges[:, 1]
    crossing = labels[first] != labels[second]

    band = numpy.zeros(vertex_count, dtype=bool)
    band[first[crossing]] = True
    band[second[crossing]] = True

    frontier = band.copy()
    for _ring in range(rings):
        if not frontier.any():
            break
        # An edge with one end on the frontier reaches its other end.
        touched = frontier[first] | frontier[second]
        reached = numpy.zeros(vertex_count, dtype=bool)
        reached[first[touched]] = True
        reached[second[touched]] = True
        frontier = reached & ~band
        if not frontier.any():
            break
        band |= frontier

    return set(int(index) for index in numpy.nonzero(band)[0])


def small_region_mask(edges, labels, min_vertices):
    """Return a boolean mask of vertices that sit in a small same-label region.

    A part is one connected piece, so a same-label connected group with only a
    few vertices is either a genuinely small part or a fragment left by the
    nearest-surface test. Both are exactly the places where aggressive smoothing
    must not win, while the interior of a large part should stay free to move.

    A union-find pass over the same-label edges is the cheapest way to get the
    regions without an interpreted adjacency list; on a 24k vertex mesh it costs
    a few hundredths of a second and runs once per refinement.
    """
    import numpy

    labels = numpy.asarray(labels, dtype=numpy.int64)
    vertex_count = len(labels)
    mask = numpy.zeros(vertex_count, dtype=bool)
    if vertex_count == 0 or min_vertices <= 0 or len(edges) == 0:
        return mask

    parent = list(range(vertex_count))

    def find(node):
        root = node
        while parent[root] != root:
            root = parent[root]
        # Path compression keeps the repeated lookups near constant time.
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    for first, second in edges:
        first = int(first)
        second = int(second)
        if labels[first] != labels[second]:
            continue
        root_first = find(first)
        root_second = find(second)
        if root_first != root_second:
            parent[root_first] = root_second

    sizes = {}
    roots = [0] * vertex_count
    for vertex in range(vertex_count):
        root = find(vertex)
        roots[vertex] = root
        sizes[root] = sizes.get(root, 0) + 1

    for vertex in range(vertex_count):
        if sizes[roots[vertex]] < min_vertices:
            mask[vertex] = True
    return mask


def refine_vertex_labels(mesh, positions, parts, labels, passes=8,
                         band_rings=16, strength=0.5, lock_ratio=0.0,
                         lock_region_scale=3, island_min_faces=20):
    """Smooth the distance fields near the border and re-label the vertices.

    Every reference part owns a distance field over the mesh. A zig-zag border
    is a high-frequency wobble of that field along the surface, so a few
    Laplacian passes flatten the wobble and the equal-distance surface becomes
    a smooth curve. Taking the argmin of the smoothed fields then follows that
    curve instead of jumping between triangles.

    Only the band around the current border is evaluated and moved; the mesh
    interior keeps its label. That is what makes the cost proportional to the
    border rather than to the whole mesh, and it is also a safety property: a
    smoothing pass can never relocate a part, only straighten its rim.

    ``lock_ratio`` protects small parts. A vertex whose current part is closer
    than ``lock_ratio`` times the nearest other part keeps its label as a hard
    constraint, and its field is pinned to a one-hot value so smoothing cannot
    pull it over. Without that guard a genuine part smaller than the smoothing
    radius gets swallowed: measured on a real model, an 8 to 24 face part lost
    its whole area at eight passes even when its own surface was three times
    closer than any other part.

    The guard only applies inside a *small* same-label region, sized below
    ``lock_region_scale`` times the island limit. Locking every confident
    vertex instead was measured to blunt the refinement: the border count fell
    from 253 to 557 on the real model, because most of a large part is also
    "confidently" its own. Restricting the lock to small regions keeps the small
    part alive without freezing the interior of a large one. Set the ratio to
    zero to disable the guard entirely.

    Returns ``(labels, changed_count)``. ``passes`` of zero returns the input
    unchanged, which keeps the historical result available.
    """
    if passes <= 0 or len(parts) < 2 or not labels:
        return list(labels), 0

    import numpy

    vertex_count = len(positions)
    edges = mesh_edges(mesh)
    if len(edges) == 0:
        return list(labels), 0

    band = border_band(edges, labels, band_rings)
    if not band:
        return list(labels), 0
    band_vertices = sorted(band)
    band_mask = numpy.zeros(vertex_count, dtype=bool)
    band_mask[band_vertices] = True

    # Only edges that live entirely inside the band take part in the averaging.
    # Leaving out the outside neighbours is deliberate: with them, a pinned
    # interior vertex would inject its zero cost into the band and drag the
    # border outward. Dropping them is the discrete equivalent of a zero
    # gradient boundary, which keeps the border where the data put it.
    inner = band_mask[edges[:, 0]] & band_mask[edges[:, 1]]
    band_edges = edges[inner]

    matrix = numpy.full((len(parts), vertex_count), _FAR_DISTANCE,
                        dtype=numpy.float64)
    for part_index, part in enumerate(parts):
        tree = part.bvh()
        for vertex in band_vertices:
            hit = tree.find_nearest(positions[vertex])
            if hit is not None and hit[0] is not None:
                matrix[part_index, vertex] = hit[3]

    label_array = numpy.asarray(labels, dtype=numpy.int64)
    index = numpy.arange(vertex_count)

    # A vertex whose own part is clearly the closest keeps its label, but only
    # inside a region small enough to be a real small part or a fragment. A
    # large part is left alone so its rim can still be straightened.
    locked_vertices = []
    locked_fields = None
    if lock_ratio > 0.0 and len(band_vertices) and lock_region_scale > 0:
        own_distance = matrix[label_array, index].copy()
        others = matrix.copy()
        others[label_array, index] = _FAR_DISTANCE
        nearest_other = others.min(axis=0)
        min_region = max(4, int(lock_region_scale) * int(island_min_faces))
        small = small_region_mask(edges, labels, min_region)
        with numpy.errstate(invalid="ignore", divide="ignore"):
            strong = ((nearest_other > 1e-9)
                      & (own_distance <= lock_ratio * nearest_other)
                      & band_mask
                      & small)
        locked_vertices = numpy.nonzero(strong)[0]
        if len(locked_vertices):
            # Keep the true distance values. Writing a large constant into the
            # other parts instead would make the lock spread: the averaging
            # pass would push that constant into the neighbours and grow the
            # locked region far beyond the vertices it was meant to protect
            # (measured: an island of 48 faces ballooned to 276).
            locked_fields = matrix[:, locked_vertices].copy()

    for _pass in range(passes):
        updated = matrix.copy()
        for part_index in range(len(parts)):
            if len(band_edges) == 0:
                break
            total, degree = _neighbour_mean(band_edges, matrix[part_index])
            degree = numpy.maximum(1, degree)
            smoothed = (matrix[part_index] * (1.0 - strength)
                        + strength * total / degree)
            updated[part_index, band_vertices] = smoothed[band_vertices]
        # The locked vertices are restored after every pass; otherwise a single
        # averaging step would soften the constraint they stand for.
        if locked_fields is not None:
            updated[:, locked_vertices] = locked_fields
        matrix = updated

    refined = numpy.argmin(matrix, axis=0).astype(numpy.int64)
    changed = 0
    result = list(labels)
    for vertex in band_vertices:
        value = int(refined[vertex])
        if value != labels[vertex]:
            result[vertex] = value
            changed += 1
    return result, changed


def face_adjacency(mesh):
    """Return every pair of faces that share an edge."""
    edge_faces = {}
    for polygon in mesh.polygons:
        for key in polygon.edge_keys:
            edge_faces.setdefault(tuple(sorted(key)), []).append(polygon.index)
    pairs = []
    for faces in edge_faces.values():
        if len(faces) == 2:
            pairs.append((faces[0], faces[1]))
    return pairs


def label_face_components(face_labels, adjacency, label):
    """Return the connected face groups that carry one label."""
    neighbors = {}
    for first, second in adjacency:
        if face_labels[first] == label and face_labels[second] == label:
            neighbors.setdefault(first, []).append(second)
            neighbors.setdefault(second, []).append(first)

    seen = set()
    components = []
    for face in range(len(face_labels)):
        if face_labels[face] != label or face in seen:
            continue
        stack = [face]
        component = []
        seen.add(face)
        while stack:
            current = stack.pop()
            component.append(current)
            for neighbor in neighbors.get(current, ()):
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        components.append(component)
    return components


def merge_small_islands(mesh, face_labels, min_faces=20, max_rounds=8):
    """Merge small label islands into the label that surrounds them.

    A game part is one connected piece. A handful of faces of one label inside
    another label is always a mislabelled region, and it is exactly what turns
    one seam into hundreds of tiny rings. Each island below ``min_faces`` is
    given to the neighbouring label it touches most, repeating until nothing is
    left to merge.

    Returns ``(labels, moved_face_count)``. A large island is never merged, so
    a small part that really exists on the model stays intact.
    """
    if min_faces <= 0 or not face_labels:
        return list(face_labels), 0

    adjacency = face_adjacency(mesh)
    neighbors = {}
    for first, second in adjacency:
        neighbors.setdefault(first, set()).add(second)
        neighbors.setdefault(second, set()).add(first)

    labels = list(face_labels)
    moved_total = 0
    for _round in range(max_rounds):
        changed = 0
        for label in sorted(set(labels)):
            for component in label_face_components(labels, adjacency, label):
                if len(component) >= min_faces:
                    continue
                contacts = {}
                for face in component:
                    for neighbor in neighbors.get(face, ()):
                        if labels[neighbor] != label:
                            contacts[labels[neighbor]] = (
                                contacts.get(labels[neighbor], 0) + 1)
                if not contacts:
                    continue
                winner = max(contacts.items(), key=lambda item: item[1])[0]
                for face in component:
                    labels[face] = winner
                changed += len(component)
        moved_total += changed
        if changed == 0:
            break
    return labels, moved_total


def build_face_labels(mesh, positions, parts, vertex_labels, smoothing=8,
                      band_rings=16, strength=0.5, merge_islands=True,
                      island_min_faces=20, lock_ratio=0.0):
    """Turn vertex labels into face labels with the border refinements applied.

    This is the one entry point the operators and the tests use, so a split and
    a preview always agree on the border. Returns a dictionary with the final
    face labels and the numbers a report wants to show.
    """
    refined, moved_vertices = refine_vertex_labels(
        mesh, positions, parts, vertex_labels,
        passes=smoothing, band_rings=band_rings, strength=strength,
        lock_ratio=lock_ratio, island_min_faces=island_min_faces)
    faces = face_labels(mesh, refined)
    moved_faces = 0
    if merge_islands:
        faces, moved_faces = merge_small_islands(
            mesh, faces, min_faces=island_min_faces)
    return {
        "vertex_labels": refined,
        "face_labels": faces,
        "moved_vertices": moved_vertices,
        "moved_faces": moved_faces,
    }


# ---------------------------------------------------------------------------
# Split plan
# ---------------------------------------------------------------------------

def part_plan(part_objects):
    """Return (part names, source name per part, is_single_part).

    With exactly one reference part there is no border to find, so the plan
    cuts the target into "that part" plus "everything else". The second part
    keeps no source object and therefore receives no weights.
    """
    if len(part_objects) == 1:
        name = part_objects[0].name
        return [name, REST_PART_NAME], [name, None], True
    names = [obj.name for obj in part_objects]
    return names, list(names), False


def part_name(name_format, base_name, part_name_value, index):
    """Build one part name from the user format and fall back to a safe name.

    ``{b}`` is the target object name, ``{a}`` the reference part name and
    ``{i}`` the one-based part number. A malformed format must never abort a
    split that is already running, so any formatting error falls back to
    ``base__part``.
    """
    try:
        return name_format.format(b=base_name, a=part_name_value, i=index)
    except (KeyError, IndexError, ValueError):
        return "%s__%s" % (base_name, part_name_value)


def _link_like(target, new_object):
    """Link a new object into every collection the target object lives in."""
    for collection in target.users_collection:
        collection.objects.link(new_object)
    # An object that is not in any collection yet must still be reachable.
    if not new_object.users_collection:
        bpy.context.scene.collection.objects.link(new_object)


def shrink_material_slots(mesh):
    """Drop material slots that no face of this part uses.

    A part normally needs one or two of the source materials, while the copy
    path hands it every slot of the whole model. Keeping the full list makes
    each part look like it still uses the full material set, which confuses the
    texture tools and the export. Faces are remapped before the slot list is
    rewritten.

    Returns the number of removed slots. A mesh with an empty slot is left
    alone, because a remap cannot tell "empty slot" from "slot 3".
    """
    materials = list(mesh.materials)
    if not materials or any(material is None for material in materials):
        return 0
    used = sorted({polygon.material_index for polygon in mesh.polygons})
    if not used or len(used) == len(materials):
        return 0

    new_index = {old: new for new, old in enumerate(used)}
    for polygon in mesh.polygons:
        polygon.material_index = new_index.get(polygon.material_index, 0)
    kept = [materials[old] for old in used]
    mesh.materials.clear()
    for material in kept:
        mesh.materials.append(material)
    return len(materials) - len(kept)


def split_by_copy(target, labels, names, source_names, name_format,
                  base_name=None, copy_modifiers=True, shrink_materials=True):
    """Rebuild every part as a new mesh object (fast path, no shape keys).

    Each part is built from a full bmesh copy of the target with the faces of
    the other parts deleted. Vertices on a part border are duplicated into both
    parts, which is exactly what Blender's own separate does and what the
    weight transfer expects: every part is an independent mesh.

    Returns the list of created objects. A part that received no face is
    skipped instead of leaving an empty object behind.
    """
    ensure_object_mode()
    mesh = target.data
    base_name = base_name or target.name
    if len(labels) != len(mesh.polygons):
        # A label list that does not cover every face would silently drop
        # faces or raise a bare IndexError deep inside bmesh, so it is stopped
        # here with a message that names the numbers.
        raise RuntimeError(
            "the mesh has %d faces but %d labels were supplied"
            % (len(mesh.polygons), len(labels)))
    if labels and (min(labels) < 0 or max(labels) >= len(names)):
        # An out of range label has no part to belong to; bmesh would delete
        # those faces without a word.
        raise RuntimeError(
            "%d part(s) are planned but a label outside 0..%d was supplied"
            % (len(names), len(names) - 1))
    if len(source_names) != len(names):
        raise RuntimeError(
            "%d part name(s) but %d source name(s)" % (len(names), len(source_names)))
    created = []

    for part_index, part_name_value in enumerate(names):
        new_mesh = None
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            bm.faces.ensure_lookup_table()
            bm.faces.index_update()
            doomed = [face for face in bm.faces
                      if labels[face.index] != part_index]
            # A part with no face at all is skipped instead of creating an
            # empty object the user would have to delete by hand.
            if len(doomed) == len(bm.faces):
                continue
            if doomed:
                bmesh.ops.delete(bm, geom=doomed, context='FACES')

            new_name = part_name(name_format, base_name,
                                 part_name_value, part_index + 1)
            new_mesh = bpy.data.meshes.new(new_name)
            bm.to_mesh(new_mesh)
        finally:
            bm.free()
        if new_mesh is None:
            continue

        for material in mesh.materials:
            new_mesh.materials.append(material)
        if shrink_materials:
            shrink_material_slots(new_mesh)

        new_object = bpy.data.objects.new(new_mesh.name, new_mesh)
        new_object.matrix_world = target.matrix_world.copy()
        # bmesh keeps the deform weights of the copied mesh, but vertex groups
        # are stored on the object and a fresh object starts with none. Without
        # this the weights would point at group indices that do not exist. That
        # only breaks the weight cleanup when the target owns more groups than
        # the part ends up with, which is exactly the case of a replacement
        # model that arrives with its own rig, so the failure looked
        # intermittent on a target that owns a single unneeded group. The names
        # are copied in order so the indices stay aligned.
        for group in target.vertex_groups:
            new_object.vertex_groups.new(name=group.name)
        if source_names[part_index]:
            new_object[SOURCE_KEY] = source_names[part_index]
        _link_like(target, new_object)
        created.append(new_object)

    if copy_modifiers and created:
        share_modifiers(created, target)
    return created


def share_modifiers(created_objects, source_object):
    """Copy the source object's modifier stack onto every created part.

    The rebuilt meshes have no Armature modifier of their own, so a part would
    silently stop following the skeleton. Blender's ``make_links_data`` copies
    the whole stack at once, which is what the original add-on did and what
    keeps a posed reference and a rebuilt part consistent.
    """
    # Limit the native link operation to the parts, including when references
    # were selected before the split or an object operator cannot deselect them.
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    for obj in created_objects:
        obj.select_set(True)
    source_object.select_set(True)
    bpy.context.view_layer.objects.active = source_object
    try:
        bpy.ops.object.make_links_data(type='MODIFIERS')
    except RuntimeError as error:
        # A missing modifier list must not lose the whole split result, so the
        # failure is printed and the parts stay without modifiers.
        print("[PartSplit] modifier copy failed: %s" % error)


def shared_mesh_error(mesh):
    """Describe a mesh used by several objects, ignoring non-object users."""
    # Most meshes have one user, so drawing the panel does not scan the scene.
    if mesh.users <= 1:
        return None
    users = sum(obj.type == 'MESH' and obj.data == mesh for obj in bpy.data.objects)
    if users > 1:
        return "The target mesh is shared by multiple objects. Make it single user first."
    return None


def mesh_has_faces(mesh):
    """Check the live edit mesh when pending changes have changed its faces."""
    if mesh.is_editmode:
        return bool(bmesh.from_edit_mesh(mesh).faces)
    return bool(mesh.polygons)


def ensure_object_mode():
    """Commit any pending Edit Mode changes before reading mesh data."""
    if bpy.context.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
        if bpy.context.mode != 'OBJECT':
            raise RuntimeError("Switch to Object Mode before using Part Split.")


def split_by_edit_mode(target, face_part_labels, names, source_names,
                       name_format, base_name=None):
    """Separate the parts with Blender's own Edit Mode separation.

    This path keeps shape keys, vertex groups and custom split normals, which
    the copy path cannot do. It is slower because it drives the operator once
    per part, but a shape key model would otherwise lose exactly the data the
    Mod needs.

    The part number travels inside a temporary face attribute, which the
    separate operator copies onto every new object, so the parts can be
    identified again after they exist.
    """
    mesh = target.data
    if error := shared_mesh_error(mesh):
        raise RuntimeError(error)
    ensure_object_mode()
    base_name = base_name or target.name
    if len(face_part_labels) != len(mesh.polygons):
        raise RuntimeError(
            "the mesh has %d faces but %d labels were supplied"
            % (len(mesh.polygons), len(face_part_labels)))
    if face_part_labels and (min(face_part_labels) < 0
                             or max(face_part_labels) >= len(names)):
        raise RuntimeError(
            "%d part(s) are planned but a label outside 0..%d was supplied"
            % (len(names), len(names) - 1))
    if len(source_names) != len(names):
        raise RuntimeError(
            "%d part name(s) but %d source name(s)" % (len(names), len(source_names)))

    # Only clear object selection after exiting Edit Mode. Any other selected
    # meshes would otherwise go back into Edit Mode alongside the target, and
    # mesh.separate would also cut their selected faces.
    for obj in bpy.context.selected_objects:
        obj.select_set(False)
    target.select_set(True)
    bpy.context.view_layer.objects.active = target

    # Blender assigns a unique name if the mesh already owns this attribute.
    # Keep the user attribute and use the generated name throughout the cut.
    attribute = mesh.attributes.new(LABEL_ATTRIBUTE, 'INT', 'FACE')
    label_name = attribute.name
    created = [target]
    hidden_layers = {}
    tool_settings = bpy.context.tool_settings
    selection_mode = tuple(tool_settings.mesh_select_mode)
    try:
        attribute.data.foreach_set('value', face_part_labels)
        # Temporarily rename the hide layers so every planned face can be cut.
        # Separation carries the hidden state with each output's topology.
        for original_name in _HIDE_ATTRIBUTES:
            hidden = mesh.attributes.get(original_name)
            if hidden is not None:
                hidden.name = LABEL_ATTRIBUTE + original_name
                hidden_layers[hidden.name] = original_name

        try:
            bpy.ops.object.mode_set(mode='EDIT')
            if set(bpy.context.objects_in_mode) != {target}:
                raise RuntimeError("Could not isolate the target mesh for Part Split.")
            tool_settings.mesh_select_mode = (False, False, True)

            # Part zero stays in the target, so only later parts are separated.
            for part_index in range(1, len(names)):
                bm = bmesh.from_edit_mesh(target.data)
                layer = bm.faces.layers.int.get(label_name)
                if layer is None:
                    raise RuntimeError("the part label attribute disappeared")
                selected_any = False
                for face in bm.faces:
                    selected = face[layer] == part_index
                    face.select_set(selected)
                    selected_any |= selected
                bm.select_flush(True)
                bmesh.update_edit_mesh(target.data)
                if not selected_any:
                    continue
                before = set(bpy.data.objects)
                bpy.ops.mesh.separate(type='SELECTED')
                created.extend(obj for obj in set(bpy.data.objects) - before
                               if obj.type == 'MESH')
        finally:
            ensure_object_mode()
            tool_settings.mesh_select_mode = selection_mode

        named = []
        for obj in created:
            part_index = _part_index_of_object(obj, names, label_name)
            # Blender copies custom properties when separating an object. The
            # rest part must not inherit a weight source from an earlier cut.
            if SOURCE_KEY in obj.keys():
                del obj[SOURCE_KEY]
            if source_names[part_index]:
                obj[SOURCE_KEY] = source_names[part_index]
            new_name = part_name(name_format, base_name,
                                 names[part_index], part_index + 1)
            obj.name = new_name
            obj.data.name = new_name
            if len(obj.data.polygons):
                named.append(obj)
        return named
    finally:
        for obj in created:
            attributes = obj.data.attributes
            for layer_name, original_name in hidden_layers.items():
                hidden = attributes.get(layer_name)
                if hidden is not None:
                    hidden.name = original_name
            label = attributes.get(label_name)
            if label is not None:
                attributes.remove(label)


def _part_index_of_object(obj, names, label_name):
    """Return the part number stored in a separated object's face attribute."""
    attribute = obj.data.attributes.get(label_name)
    if attribute is not None and len(attribute.data):
        value = int(attribute.data[0].value)
        if 0 <= value < len(names):
            return value
    # A mesh that lost the attribute falls back to part zero: the split has
    # already happened and guessing a later part could attach wrong weights.
    return 0


def split_object(target, face_part_labels, names, source_names, name_format,
                 base_name=None, copy_modifiers=True, shrink_materials=True):
    """Split with the cheapest path that keeps the target's shape keys.

    Returns ``(created objects, path caption)``. The caption is an identifier
    the UI translates; no sentence is built here.
    """
    # Both paths are refused here, so a shared mesh cannot slip through the copy
    # path, which never reaches split_by_edit_mode's own check.
    if error := shared_mesh_error(target.data):
        raise RuntimeError(error)

    if target.data.shape_keys:
        created = split_by_edit_mode(
            target, face_part_labels, names, source_names,
            name_format, base_name)
        if created:
            # The Edit Mode path keeps the whole material list of the target on
            # every separated object; trimming it here gives both paths the
            # same result.
            if shrink_materials:
                for obj in created:
                    shrink_material_slots(obj.data)
            return created, PATH_EDIT_MODE
        # A failed Edit Mode run must still produce a usable result.
        created = split_by_copy(
            target, face_part_labels, names, source_names,
            name_format, base_name, copy_modifiers, shrink_materials)
        return created, PATH_COPY
    created = split_by_copy(
        target, face_part_labels, names, source_names,
        name_format, base_name, copy_modifiers, shrink_materials)
    return created, PATH_COPY


# ---------------------------------------------------------------------------
# Weight transfer
# ---------------------------------------------------------------------------

def read_vertex_weights(obj):
    """Return one ``{group index: weight}`` mapping per vertex of the object.

    Weights at or below zero are dropped: the game exporter ignores them and
    carrying them into the sampler would spend time on influences that can
    never survive cleaning.
    """
    table = []
    for vertex in obj.data.vertices:
        entry = {}
        for element in vertex.groups:
            if element.weight > 0.0:
                entry[element.group] = element.weight
        table.append(entry)
    return table


def source_geometry(source):
    """Return (world vertex positions, triangle vertex indices) for a source.

    The positions come from the evaluated mesh so a posed Armature or a Mirror
    modifier is respected, but the triangles come from the original mesh so the
    indices keep pointing at the weight table read from ``data.vertices``. A
    modifier that changes the vertex count makes the two disagree, and in that
    case the original positions are used instead of silently pairing weights
    with the wrong vertex.
    """
    mesh = source.data
    mesh.calc_loop_triangles()
    triangles = [tuple(triangle.vertices) for triangle in mesh.loop_triangles]

    dependency_graph = bpy.context.evaluated_depsgraph_get()
    evaluated = source.evaluated_get(dependency_graph)
    evaluated_mesh = evaluated.to_mesh()
    try:
        if len(evaluated_mesh.vertices) == len(mesh.vertices):
            matrix = source.matrix_world
            positions = [matrix @ vertex.co for vertex in evaluated_mesh.vertices]
        else:
            positions = world_vertices(source)
    finally:
        evaluated.to_mesh_clear()
    return positions, triangles


class SourceSampler:
    """Samples reference weights at any world space point.

    The sampler owns three prepared structures: the triangle list, the BVH used
    for nearest surface queries and the per-vertex weight table. Building them
    once and reusing them for every target vertex is the difference between a
    second and a minute on a dense mesh.
    """

    def __init__(self, source):
        self.source = source
        self.group_names = [group.name for group in source.vertex_groups]
        self.positions, self.triangles = source_geometry(source)
        self.weights = read_vertex_weights(source)
        # A source without triangles cannot be sampled; the BVH call would
        # raise, so the sampler reports empty results instead.
        self.bvh = None
        if self.triangles:
            self.bvh = BVHTree.FromPolygons(
                self.positions, self.triangles, all_triangles=True)
        # The nearest-vertex mode is built once and reused, never per query.
        self._kd_tree = None
        if self.positions:
            self._kd_tree = KDTree(len(self.positions))
            for index, position in enumerate(self.positions):
                self._kd_tree.insert(position, index)
            self._kd_tree.balance()

    def sample(self, point):
        """Return ``{source group index: weight}`` interpolated at one point.

        The nearest triangle is found with the BVH, then the weights of its
        three vertices are blended with the barycentric coordinates of the hit.
        Returns an empty dictionary when the source has no usable surface.
        """
        if self.bvh is None:
            return {}
        hit = self.bvh.find_nearest(point)
        if hit is None or hit[0] is None:
            return {}
        location = hit[0]
        indices = self.triangles[hit[2]]
        barycentric = triangle_barycentric(
            location,
            self.positions[indices[0]],
            self.positions[indices[1]],
            self.positions[indices[2]],
        )
        blended = {}
        for coefficient, vertex_index in zip(barycentric, indices):
            if coefficient <= 0.0:
                continue
            for group_index, weight in self.weights[vertex_index].items():
                blended[group_index] = (
                    blended.get(group_index, 0.0) + weight * coefficient)
        return blended

    def nearest_vertex_weights(self, point):
        """Return the weight set of the closest source vertex (cheap mode)."""
        if self._kd_tree is None:
            return {}
        _coordinate, index, _distance = self._kd_tree.find(point)
        if index is None:
            return {}
        return self.weights[index]


def transfer_vertex_groups(source, targets, mode=MATCH_SURFACE, clean=True,
                           max_influences=4, min_weight=0.0,
                           prune_unknown_groups=True):
    """Copy the source weights onto every target object, matched by name.

    Only groups that exist on the source are written, and a target group is
    created when it is missing, so the source stays the authority on which bone
    names the model uses. Existing weights of the written groups are replaced,
    which mirrors the "REPLACE" mix mode of the Data Transfer modifier.

    A replacement model usually arrives with its own rig, and the Edit Mode
    split path keeps those groups on every separated part. The game only knows
    the reference bone names, so a group that no reference part owns is both
    dead weight and a wrong influence. Removing it is what makes the result
    "this part carries its reference weights" instead of "this part carries its
    reference weights plus whatever the target happened to have".

    Returns a list of dictionaries, one per target, with the numbers the caller
    wants to report.
    """
    results = []
    sampler = SourceSampler(source)
    source_names = set(sampler.group_names)

    for target in targets:
        target_matrix = target.matrix_world

        # Prune first: removing a group remaps the deform indices of the mesh,
        # so the indices below have to be read after the removal.
        removed_groups = 0
        if prune_unknown_groups:
            for group in list(target.vertex_groups):
                if group.name not in source_names:
                    target.vertex_groups.remove(group)
                    removed_groups += 1

        target_group_index = {}
        for name in sampler.group_names:
            group = target.vertex_groups.get(name)
            if group is None:
                group = target.vertex_groups.new(name=name)
            target_group_index[name] = group.index

        source_to_target = {}
        for index, name in enumerate(sampler.group_names):
            source_to_target[index] = target_group_index[name]

        # Collect every vertex weight first, then write in batches: one vertex
        # group call per (group, weight) pair instead of one per vertex.
        batches = {}
        sampled_vertices = 0
        for vertex in target.data.vertices:
            point = target_matrix @ vertex.co
            if mode == MATCH_VERTEX:
                weights = sampler.nearest_vertex_weights(point)
            else:
                weights = sampler.sample(point)
            if not weights:
                continue
            sampled_vertices += 1
            for source_index, weight in weights.items():
                if weight <= 0.0:
                    continue
                target_group = source_to_target.get(source_index)
                if target_group is None:
                    continue
                # Rounding keeps the batch key count small; the stored weight
                # differs from the sampled one by less than 1/4096.
                bucket = int(round(weight * _WEIGHT_SCALE))
                if bucket <= 0:
                    continue
                batches.setdefault((target_group, bucket), []).append(vertex.index)

        # Replace every source group, including ones with no sampled weights.
        # Clearing only nonempty batches leaves stale influences in empty groups.
        written_groups = {group_index for group_index, _bucket in batches}
        all_vertices = [vertex.index for vertex in target.data.vertices]
        for group_index in target_group_index.values():
            target.vertex_groups[group_index].remove(all_vertices)

        for (group_index, bucket), vertices in batches.items():
            target.vertex_groups[group_index].add(
                vertices, bucket / _WEIGHT_SCALE, 'REPLACE')

        cleaned = 0
        if clean:
            cleaned = WeightAuditUtils.clean_weights(
                target, min_weight, max_influences)

        entry = {
            "target": target.name,
            "source": source.name,
            "sampled": sampled_vertices,
            "vertices": len(target.data.vertices),
            "groups": len(written_groups),
            "cleaned": cleaned,
            "removed_groups": removed_groups,
        }
        results.append(entry)
    return results


def group_centroid(obj, group_name):
    """Return (weighted world centroid, vertex count) of one vertex group.

    The centroid is weighted by the weight itself, so a group that only touches
    a vertex with 0.05 does not pull the reported position as hard as a group
    that owns it with 1.0. This is the number the audit report shows to prove
    that weights did not leak onto another body part.
    """
    group = obj.vertex_groups.get(group_name)
    if group is None:
        return None
    matrix = obj.matrix_world
    accumulated = Vector((0.0, 0.0, 0.0))
    total = 0.0
    count = 0
    for vertex in obj.data.vertices:
        for element in vertex.groups:
            if element.group == group.index and element.weight > 1e-4:
                accumulated += (matrix @ vertex.co) * element.weight
                total += element.weight
                count += 1
    if total <= 0.0:
        return None
    return accumulated / total, count


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

def analyze_assignment(part_objects, target, face_part_labels, names,
                       far_count, mode):
    """Return the numbers the diagnostic report needs, as a plain dictionary.

    ``part_objects`` holds the reference objects themselves (not the prepared
    ``ReferencePart`` wrappers), because the caller has them in hand and the
    report only needs their names. The panel turns these numbers into
    translated lines, so this function owns no user-facing sentence.
    """
    counts = Counter(face_part_labels)
    total_faces = max(1, len(face_part_labels))
    faces_per_part = []
    for index, name in enumerate(names):
        faces = counts.get(index, 0)
        faces_per_part.append({
            "name": name,
            "faces": faces,
            "percent": faces * 100.0 / total_faces,
        })

    return {
        "mode": mode,
        "reference_names": [part.name for part in part_objects],
        "target_name": target.name if target is not None else "",
        "target_vertices": len(target.data.vertices) if target is not None else 0,
        "target_faces": len(target.data.polygons) if target is not None else 0,
        "faces_per_part": faces_per_part,
        "far_vertices": far_count,
        "empty_parts": [entry["name"] for entry in faces_per_part
                        if entry["faces"] == 0],
    }


def group_centroid_report(objects):
    """Return one dictionary per object with the centroid of every group."""
    report = []
    for obj in objects:
        groups = []
        for group in obj.vertex_groups:
            result = group_centroid(obj, group.name)
            if result is None:
                groups.append({"name": group.name, "count": 0,
                               "center": None})
                continue
            centroid, count = result
            groups.append({"name": group.name, "count": count,
                           "center": tuple(centroid)})
        report.append({"name": obj.name, "groups": groups})
    return report


def part_summary(objects):
    """Return a compact (name, vertices, faces, source) list for a report."""
    summary = []
    for obj in objects:
        summary.append({
            "name": obj.name,
            "vertices": len(obj.data.vertices),
            "faces": len(obj.data.polygons),
            "source": obj.get(SOURCE_KEY) or "",
            "groups": len(obj.vertex_groups),
        })
    return summary


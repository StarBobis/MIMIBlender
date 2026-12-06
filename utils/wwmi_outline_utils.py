"""WWMI (Wuthering Waves) COLOR1 / UV1 octahedral smooth outline normal utilities.

WuWa stores outline smoothing normals in GPU UV1 (historically mapped to
``COLOR1`` in WWMI):
1. Within each Submesh / component independently (do not weld across component
   seams), group vertices sharing a coincident 3D position.
2. Accumulate unit triangle face normals weighted by each corner's interior
   angle and normalize the resulting smooth vector.
3. Project onto the vertex's UE4 tangent basis:
       T = normalize(TANGENT.xyz)
       N = normalize(NORMAL.xyz)
       Nw = +1 if NORMAL.w >= 0 else -1
       B = normalize(cross(N, T) * Nw)
       ts = normalize(dot(N_smooth, T), dot(N_smooth, B), dot(N_smooth, N))
4. Encode ``ts`` with UE4's ``UnitVectorToOctahedron(ts)`` in ``[-1, 1]^2``.
5. Store as IEEE-754 float16 (or reinterpret its raw 16-bit pattern as ``uint16``
   for ``R16G16_UNORM`` COLOR1 streams).
"""

import numpy

from ..blueprint.outline_tangent_policy import resolve_options
from .draw_range_utils import DrawRangeUtils


def _normalize_rows(vectors: numpy.ndarray) -> numpy.ndarray:
    norms = numpy.linalg.norm(vectors, axis=1, keepdims=True)
    return numpy.divide(vectors, norms, out=numpy.zeros_like(vectors), where=norms > 1e-12)


def _decode_signed_vectors(data: numpy.ndarray) -> numpy.ndarray:
    arr = numpy.asarray(data)
    if arr.dtype == numpy.int8:
        return arr.astype(numpy.float64) / 127.0
    if arr.dtype == numpy.int16:
        return arr.astype(numpy.float64) / 32767.0
    return arr.astype(numpy.float64)


def unit_vector_to_octahedron(vectors: numpy.ndarray) -> numpy.ndarray:
    """Encode unit 3D vectors with UE4 UnitVectorToOctahedron into [-1, 1]^2 float32."""
    vecs = numpy.asarray(vectors, dtype=numpy.float64)
    if vecs.shape[0] == 0:
        return numpy.zeros((0, 2), dtype=numpy.float32)

    l1 = numpy.abs(vecs[:, 0]) + numpy.abs(vecs[:, 1]) + numpy.abs(vecs[:, 2])
    n = numpy.divide(vecs, l1[:, None], out=numpy.zeros_like(vecs), where=l1[:, None] > 1e-12)

    x = n[:, 0].copy()
    y = n[:, 1].copy()
    fold = n[:, 2] <= 0.0
    if numpy.any(fold):
        nx = (1.0 - numpy.abs(y[fold])) * numpy.where(x[fold] >= 0.0, 1.0, -1.0)
        ny = (1.0 - numpy.abs(x[fold])) * numpy.where(y[fold] >= 0.0, 1.0, -1.0)
        x[fold] = nx
        y[fold] = ny

    oct_xy = numpy.column_stack((x, y)).astype(numpy.float32)
    if not numpy.isfinite(oct_xy).all():
        oct_xy = numpy.nan_to_num(oct_xy, nan=0.0, posinf=0.0, neginf=0.0)
    return oct_xy


def octahedron_to_unit_vector(uv: numpy.ndarray) -> numpy.ndarray:
    """Decode [-1, 1]^2 octahedral coordinates via UE4 OctahedronToUnitVector."""
    coords = numpy.asarray(uv, dtype=numpy.float64)
    if coords.shape[0] == 0:
        return numpy.zeros((0, 3), dtype=numpy.float64)

    x = coords[:, 0]
    y = coords[:, 1]
    z = 1.0 - numpy.abs(x) - numpy.abs(y)
    t = numpy.maximum(-z, 0.0)
    x2 = x + numpy.where(x >= 0.0, -t, t)
    y2 = y + numpy.where(y >= 0.0, -t, t)
    return _normalize_rows(numpy.column_stack((x2, y2, z)))


def compute_angle_weighted_smooth_normals(
    positions: numpy.ndarray,
    triangles: numpy.ndarray,
    loop_normals: numpy.ndarray,
    position_decimals: int = 4,
) -> numpy.ndarray:
    """Compute corner-angle-weighted smooth normals welded by rounded position."""
    pos = numpy.asarray(positions, dtype=numpy.float64)
    tris = numpy.asarray(triangles, dtype=numpy.int32)
    loop_nrm = numpy.asarray(loop_normals, dtype=numpy.float64)

    n_tris = tris.shape[0]
    n_loops = n_tris * 3
    if n_loops == 0:
        return numpy.zeros((0, 3), dtype=numpy.float64)

    flat_vi = tris.reshape(-1)
    pos_keys = numpy.round(pos[flat_vi], position_decimals)
    _, loop_group_ids = numpy.unique(pos_keys, axis=0, return_inverse=True)
    n_groups = int(loop_group_ids.max()) + 1

    p0 = pos[tris[:, 0]]
    p1 = pos[tris[:, 1]]
    p2 = pos[tris[:, 2]]
    fn = numpy.cross(p1 - p0, p2 - p0)
    fn_u = _normalize_rows(fn)

    # Align face normal orientation with the supplied vertex/loop normals so
    # both raw UE4 winding and Blender flipped winding produce identical sums.
    ref_n0 = loop_nrm[0::3]
    valid_fn = numpy.linalg.norm(fn, axis=1) > 1e-12
    if numpy.any(valid_fn):
        mean_dot = float(numpy.mean(numpy.sum(fn_u[valid_fn] * ref_n0[valid_fn], axis=1)))
        if mean_dot < 0.0:
            fn_u = -fn_u

    accum = numpy.zeros((n_groups, 3), dtype=numpy.float64)
    tri_corners = (p0, p1, p2)
    for corner in range(3):
        va = _normalize_rows(tri_corners[(corner + 1) % 3] - tri_corners[corner])
        vb = _normalize_rows(tri_corners[(corner + 2) % 3] - tri_corners[corner])
        dots = numpy.clip(numpy.sum(va * vb, axis=1), -1.0, 1.0)
        angles = numpy.arccos(dots)[:, None]
        corner_groups = loop_group_ids[corner::3]
        numpy.add.at(accum, corner_groups, fn_u * angles)

    norms = numpy.linalg.norm(accum, axis=1, keepdims=True)
    valid_group = norms[:, 0] > 1e-12
    group_smooth = numpy.zeros_like(accum)
    group_smooth[valid_group] = accum[valid_group] / norms[valid_group]

    smooth = group_smooth[loop_group_ids]
    fallback = ~valid_group[loop_group_ids]
    if numpy.any(fallback):
        smooth[fallback] = _normalize_rows(loop_nrm[fallback])
    return smooth


def encode_wwmi_color1_for_component(
    positions: numpy.ndarray,
    triangles: numpy.ndarray,
    tangent_data: numpy.ndarray,
    normal_data: numpy.ndarray,
    color1_format: str,
    position_decimals: int = 4,
) -> numpy.ndarray:
    """Encode one component's smooth outline normals into WWMI COLOR1 layout."""
    if color1_format not in ("R16G16_UNORM", "R16G16_FLOAT"):
        raise ValueError(f"Unsupported WWMI COLOR1 format: {color1_format}")

    n_loops = len(triangles) * 3
    if n_loops == 0:
        dtype = numpy.uint16 if color1_format == "R16G16_UNORM" else numpy.float16
        return numpy.zeros((0, 2), dtype=dtype)

    tan_f = _decode_signed_vectors(tangent_data)
    nrm_f = _decode_signed_vectors(normal_data)

    t_vec = _normalize_rows(tan_f[:, :3])
    n_vec = _normalize_rows(nrm_f[:, :3])
    n_w = numpy.where(nrm_f[:, 3:4] >= 0.0, 1.0, -1.0)

    b_raw = numpy.cross(n_vec, t_vec) * n_w
    b_len = numpy.linalg.norm(b_raw, axis=1, keepdims=True)
    b_vec = numpy.divide(b_raw, b_len, out=numpy.zeros_like(b_raw), where=b_len > 1e-8)

    smooth = compute_angle_weighted_smooth_normals(
        positions, triangles, n_vec, position_decimals=position_decimals
    )

    tx = numpy.sum(smooth * t_vec, axis=1)
    ty = numpy.sum(smooth * b_vec, axis=1)
    tz = numpy.sum(smooth * n_vec, axis=1)
    ts = _normalize_rows(numpy.column_stack((tx, ty, tz)))

    # Fallback to shading normal (oct=(0, 0)) if T or B collapsed on this corner.
    t_len = numpy.linalg.norm(t_vec, axis=1)
    degenerate = (t_len <= 1e-8) | (b_len[:, 0] <= 1e-8) | (~numpy.isfinite(ts).all(axis=1))
    if numpy.any(degenerate):
        ts[degenerate] = (0.0, 0.0, 1.0)

    oct_f16 = unit_vector_to_octahedron(ts).astype(numpy.float16)
    if color1_format == "R16G16_UNORM":
        return oct_f16.view(numpy.uint16).copy()
    return oct_f16


def pack_oct_to_blender_float_color(oct_xy: numpy.ndarray) -> numpy.ndarray:
    """Pack [-1, 1]^2 oct XY as WWMI FLOAT_COLOR RGBA values (rg=u16/65535, ba=0)."""
    half_bits = numpy.asarray(oct_xy, dtype=numpy.float16).view(numpy.uint16)
    rgba = numpy.zeros((len(half_bits), 4), dtype=numpy.float32)
    rgba[:, :2] = half_bits.astype(numpy.float32) / 65535.0
    return rgba


def rebuild_wwmi_color1_for_merged_mesh(
    mesh,
    d3d11_game_type,
    original_data_dict: dict,
    component_submesh_names: list,
    owner_components: numpy.ndarray,
    recalc_nodes,
    display_name_map: dict | None = None,
) -> numpy.ndarray | None:
    """Rebuild checked WWMI components' COLOR1 buffers on a merged export mesh."""
    color1_el = d3d11_game_type.ElementNameD3D11ElementDict.get("COLOR1")
    if color1_el is None or color1_el.Format not in ("R16G16_UNORM", "R16G16_FLOAT"):
        return None
    if any(k not in original_data_dict for k in ("COLOR1", "TANGENT", "NORMAL")):
        return None

    checked_components = set()
    for component_id, submesh_name in enumerate(component_submesh_names):
        display_str = (display_name_map or {}).get(submesh_name, submesh_name)
        opts = resolve_options(submesh_name, display_str, (), recalc_nodes, "WWMI")
        if opts:
            checked_components.add(component_id)
    if not checked_components:
        return None

    n_polys = len(mesh.polygons)
    n_loops = len(mesh.loops)
    if n_polys == 0 or n_loops != n_polys * 3:
        return None

    attr = mesh.attributes.get(DrawRangeUtils.OWNER_ATTRIBUTE)
    if attr is None or len(attr.data) != n_polys:
        raise ValueError("WWMI export mesh lost polygon ownership.")
    owners = numpy.empty(n_polys, dtype=numpy.int32)
    attr.data.foreach_get("value", owners)
    if numpy.any((owners < 1) | (owners > len(owner_components))):
        raise ValueError("WWMI export mesh contains unowned polygons.")

    poly_components = owner_components[owners - 1]
    loop_components = numpy.repeat(poly_components, 3)

    n_verts = len(mesh.vertices)
    positions = numpy.empty(n_verts * 3, dtype=numpy.float32)
    mesh.vertices.foreach_get("co", positions)
    positions = positions.reshape(-1, 3)

    loop_vi = numpy.empty(n_loops, dtype=numpy.int32)
    mesh.loops.foreach_get("vertex_index", loop_vi)
    tris = loop_vi.reshape(n_polys, 3)

    tangent_all = original_data_dict["TANGENT"]
    normal_all = original_data_dict["NORMAL"]
    rebuilt = original_data_dict["COLOR1"].copy()

    for component_id in sorted(checked_components):
        poly_mask = poly_components == component_id
        if not numpy.any(poly_mask):
            continue
        loop_mask = loop_components == component_id
        rebuilt[loop_mask] = encode_wwmi_color1_for_component(
            positions=positions,
            triangles=tris[poly_mask],
            tangent_data=tangent_all[loop_mask],
            normal_data=normal_all[loop_mask],
            color1_format=color1_el.Format,
        )

    return rebuilt

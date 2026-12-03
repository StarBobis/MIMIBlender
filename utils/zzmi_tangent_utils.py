"""Reusable Zenless Zone Zero (ZZMI) tangent and TEXCOORD1 utilities.

Zenless Zone Zero computes vertex tangents offline using Morten Mikkelsen's
MikkTSpace algorithm (the same reference implementation used inside Blender's
calc_tangents routine) on pre-triangulation polygons with Float32 UV0 data,
prior to Unity triangulation and Float16 UV compression.

Zenless Zone Zero also packs outline-smoothing normals into TEXCOORD1.xy:
1. Group loops that share a coincident 3D vertex coordinate.
2. Within each position group, deduplicate identical split normals so vertices
   joining high-valence and low-valence patches receive equal directional vote.
3. Sum the deduplicated unit normals and normalize the resulting smooth vector.
4. Project the smooth normal onto the per-corner local tangent basis:
       B = cross(N, T) * T_game.w
       TEXCOORD1.x = dot(N_smooth, T)
       TEXCOORD1.y = dot(N_smooth, B)

Because MIMIBlender's UV importer and exporter always flip the UV V axis via
(1.0 - V), Blender UV layers store V_blender = 1.0 - V_game. Storing and
computing tangents in this class accounts for that flip explicitly so both
exported TANGENT.xyzw and exported TEXCOORD1.xy match the game shaders.
"""

import bpy
import numpy

from .mesh_mirror_utils import MeshMirrorUtils


class ZZMITangentUtils:
    """Compute ZZMI MikkTSpace tangents and smooth-normal TEXCOORD1 layers."""

    # Standard UV layer name for primary texture coordinates (UV0) imported by
    # MIMIBlender. Selecting another UV layer as active in Blender must never
    # redirect tangent generation away from UV0.
    DEFAULT_UV_LAYER_NAME = "TEXCOORD.xy"

    # Standard UV layer name for outline smooth normals (UV1 / TEXCOORD1.xy).
    # MIMIBlender exports this layer through _parse_texcoord with a (1 - V) flip.
    TEXCOORD1_UV_LAYER_NAME = "TEXCOORD1.xy"

    # Temporary FACE-domain INT attribute attached to quad polygons right
    # before bmesh triangulation so each split triangle pair can be re-paired
    # into its original quad topology during buffer export.
    QUAD_ID_ATTRIBUTE_NAME = "MIMI:ZZMIQuadId"

    # Exact fallback tangent written by ZZZ for meshes without valid UV0 data
    # (for example shadow meshes whose TEXCOORD0 coordinates are all zero).
    FALLBACK_TANGENT = (1.0, 0.0, 0.0, -1.0)

    # Decimal rounding precision used to merge coincident seam vertex positions
    # before averaging split normals into smooth outline normals.
    POSITION_ROUND_DECIMALS = 5

    # Decimal rounding precision used to deduplicate nearly identical split
    # normals belonging to the same coincident 3D position group.
    NORMAL_ROUND_DECIMALS = 4

    # Maximum UV delta allowed across shared diagonal corners when deciding
    # whether two triangles came from one smooth pre-triangulation quad.
    UV_CONTINUITY_TOLERANCE = 1e-6

    # Maximum normal delta allowed across shared diagonal corners when deciding
    # whether two triangles came from one smooth pre-triangulation quad.
    NORMAL_CONTINUITY_TOLERANCE = 1e-4

    # Minimum UV coordinate span required before treating UV0 as non-degenerate.
    DEGENERATE_UV_EPSILON = 1e-9

    @staticmethod
    def resolve_uv0_layer(
        mesh: bpy.types.Mesh,
        uv_layer_name: str = DEFAULT_UV_LAYER_NAME,
    ):
        """Return the UV0 layer used for tangent computation, or None.

        Prefer the named UV0 layer (TEXCOORD.xy by default) instead of
        mesh.uv_layers.active. Artists frequently activate TEXCOORD1.xy or
        mask UV layers while painting, and using active would corrupt TANGENT.
        """
        # Guard against None meshes or mock objects without UV layer storage.
        if mesh is None or not hasattr(mesh, "uv_layers"):
            return None

        # Always check the explicit UV0 layer name first.
        uv_layer = mesh.uv_layers.get(uv_layer_name)
        if uv_layer is not None:
            return uv_layer

        # Only fall back to the active UV layer for user meshes whose primary
        # UV map carries a custom Blender name such as "UVMap".
        return mesh.uv_layers.active

    @staticmethod
    def tag_quad_faces_before_triangulation(
        mesh: bpy.types.Mesh,
        start_quad_id: int = 1,
    ) -> int:
        """Tag every quad polygon with a unique positive integer face ID.

        During SubMeshModel export, ObjUtils.triangulate_object runs
        bmesh.ops.triangulate on each temporary object before joining objects.
        BMesh triangulation modifies one triangle in-place and appends the
        second triangle at the end of the polygon list, while preserving
        FACE-domain INT attributes across both child triangles. Tagging quads
        before triangulation lets ZZMITangentUtils recover the exact original
        quads later, even across merged objects.
        """
        # Return immediately when the mesh has no polygons to inspect.
        if mesh is None or len(mesh.polygons) == 0:
            return start_quad_id

        # Reuse an existing FACE INT attribute if present, or recreate it when
        # an unrelated attribute type or domain occupies the same name.
        attr = mesh.attributes.get(ZZMITangentUtils.QUAD_ID_ATTRIBUTE_NAME)
        if attr is not None and (attr.data_type != "INT" or attr.domain != "FACE"):
            mesh.attributes.remove(attr)
            attr = None
        if attr is None:
            attr = mesh.attributes.new(
                name=ZZMITangentUtils.QUAD_ID_ATTRIBUTE_NAME,
                type="INT",
                domain="FACE",
            )

        # Read loop counts for every polygon in bulk so non-quads receive 0.
        n_polys = len(mesh.polygons)
        poly_totals = numpy.empty(n_polys, dtype=numpy.int32)
        mesh.polygons.foreach_get("loop_total", poly_totals)

        # Assign sequential positive IDs strictly to 4-sided polygons. Using a
        # shared start_quad_id counter across objects keeps IDs unique after
        # ObjUtils.join_objects combines multiple meshes into one buffer.
        quad_ids = numpy.zeros(n_polys, dtype=numpy.int32)
        next_id = int(start_quad_id)
        for poly_index in range(n_polys):
            if poly_totals[poly_index] == 4:
                quad_ids[poly_index] = next_id
                next_id += 1

        # Store the per-face tag values in one vectorized Blender API call.
        attr.data.foreach_set("value", quad_ids)
        return next_id

    @staticmethod
    def _build_fallback_tangents(n_loops: int) -> numpy.ndarray:
        """Return the ZZZ fallback tangent (1, 0, 0, -1) for every loop.

        Unity's MikkTSpace wrapper assigns (1, 0, 0, -1) whenever a submesh
        has no UV channel or completely collapsed zero-area UVs.
        """
        # Allocate a zero-initialized float32 buffer matching loop count.
        result = numpy.zeros((n_loops, 4), dtype=numpy.float32)

        # Populate X = +1.0 and W = -1.0 while leaving Y and Z at 0.0.
        if n_loops > 0:
            result[:, 0] = ZZMITangentUtils.FALLBACK_TANGENT[0]
            result[:, 3] = ZZMITangentUtils.FALLBACK_TANGENT[3]
        return result

    @staticmethod
    def _has_continuous_diagonal(
        loop_uv: numpy.ndarray,
        loop_nrm: numpy.ndarray,
        pair_a: tuple[int, int],
        pair_b: tuple[int, int],
    ) -> bool:
        """Return whether both endpoints of a shared diagonal agree in UV and normal.

        An authored quad shares both position and corner UV/normal values at
        each endpoint of its internal split diagonal. If two triangles have a
        UV seam or hard normal split along their shared edge, they were already
        separate authored triangles and must not be fused into a quad.
        """
        # Check both shared diagonal endpoints against UV and normal tolerances.
        for src_a, src_b in (pair_a, pair_b):
            uv_diff = numpy.max(numpy.abs(loop_uv[src_a] - loop_uv[src_b]))
            if uv_diff >= ZZMITangentUtils.UV_CONTINUITY_TOLERANCE:
                return False
            nrm_diff = numpy.max(numpy.abs(loop_nrm[src_a] - loop_nrm[src_b]))
            if nrm_diff >= ZZMITangentUtils.NORMAL_CONTINUITY_TOLERANCE:
                return False
        return True

    @staticmethod
    def _match_tagged_triangle_pair(
        s0: int,
        s1: int,
        v0: tuple[int, int, int],
        v1: tuple[int, int, int],
        loop_uv: numpy.ndarray,
        loop_nrm: numpy.ndarray,
    ):
        """Reconstruct a quad from two triangles carrying the same quad ID.

        Finds the shared opposite-directed edge between triangle 0 and
        triangle 1 regardless of how bmesh.ops.triangulate rotated the corners,
        verifies diagonal UV/normal continuity, and returns both corner maps,
        the four quad source loop indices, and the four ordered vertex IDs.
        """
        # Test each directed edge in triangle 0 against every edge in tri 1.
        for e0 in range(3):
            e0_next = (e0 + 1) % 3
            e0_opp = (e0 + 2) % 3
            v_start0 = v0[e0]
            v_end0 = v0[e0_next]

            for e1 in range(3):
                e1_next = (e1 + 1) % 3
                e1_opp = (e1 + 2) % 3

                # Adjacent manifold triangles always cross the shared edge in
                # opposite directions: v0[e0 -> e0_next] vs v1[e1_next -> e1].
                if v1[e1] == v_end0 and v1[e1_next] == v_start0:
                    va = v_end0
                    vb = v0[e0_opp]
                    vc = v_start0
                    vd = v1[e1_opp]

                    # Skip degenerate triangles that share a third vertex.
                    if len({va, vb, vc, vd}) != 4:
                        return None

                    # Confirm UV0 and normal values match at both diagonal ends.
                    pair_a = (s0 + e0_next, s1 + e1)
                    pair_c = (s0 + e0, s1 + e1_next)
                    if not ZZMITangentUtils._has_continuous_diagonal(
                        loop_uv, loop_nrm, pair_a, pair_c
                    ):
                        return None

                    # Record where each original triangle corner lands in quad
                    # corner order (0=va, 1=vb, 2=vc, 3=vd).
                    map_t0 = [0, 0, 0]
                    map_t0[e0_next] = 0
                    map_t0[e0_opp] = 1
                    map_t0[e0] = 2

                    map_t1 = [0, 0, 0]
                    map_t1[e1] = 0
                    map_t1[e1_next] = 2
                    map_t1[e1_opp] = 3

                    quad_src_loops = (
                        s0 + e0_next,
                        s0 + e0_opp,
                        s0 + e0,
                        s1 + e1_opp,
                    )
                    quad_verts = (va, vb, vc, vd)
                    return tuple(map_t0), tuple(map_t1), quad_src_loops, quad_verts

        return None

    @staticmethod
    def _match_unity_consecutive_pair(
        s0: int,
        s1: int,
        v0: tuple[int, int, int],
        v1: tuple[int, int, int],
        loop_uv: numpy.ndarray,
        loop_nrm: numpy.ndarray,
        mirrored_winding: bool,
    ):
        """Reconstruct a quad from two consecutive Unity-triangulated triangles.

        When importing an already-triangulated game mesh into Blender (no
        quad tags present), Unity's importer triangulated each quad (0,1,2,3)
        into consecutive index tuples (0,1,2) and (0,2,3). Using this strict
        positional pattern recovers authored quads accurately while avoiding
        false merges between unrelated adjacent triangles.
        """
        # Standard un-mirrored winding: (va, vb, vc) followed by (va, vc, vd).
        if not mirrored_winding:
            if v0[0] != v1[0] or v0[2] != v1[1]:
                return None
            quad_verts = (v0[0], v0[1], v0[2], v1[2])
            if len(set(quad_verts)) != 4:
                return None
            if not ZZMITangentUtils._has_continuous_diagonal(
                loop_uv, loop_nrm, (s0, s1), (s0 + 2, s1 + 1)
            ):
                return None
            map_t0 = (0, 1, 2)
            map_t1 = (0, 2, 3)
            quad_src_loops = (s0, s0 + 1, s0 + 2, s1 + 2)
            return map_t0, map_t1, quad_src_loops, quad_verts

        # Mirrored workflow winding (after MeshMirrorUtils reverse_faces):
        # (va, vc, vb) followed by (va, vd, vc) reconstructs quad (va, vd, vc, vb).
        if v0[0] != v1[0] or v0[1] != v1[2]:
            return None
        quad_verts = (v0[0], v1[1], v0[1], v0[2])
        if len(set(quad_verts)) != 4:
            return None
        if not ZZMITangentUtils._has_continuous_diagonal(
            loop_uv, loop_nrm, (s0, s1), (s0 + 1, s1 + 2)
        ):
            return None
        map_t0 = (0, 2, 3)
        map_t1 = (0, 1, 2)
        quad_src_loops = (s0, s1 + 1, s0 + 1, s0 + 2)
        return map_t0, map_t1, quad_src_loops, quad_verts

    @staticmethod
    def _append_ngon_fan(
        s0: int,
        t0: int,
        poly_verts: list[int],
        loop_uv: numpy.ndarray,
        loop_nrm: numpy.ndarray,
        scratch_faces: list,
        scratch_uvs: list,
        scratch_nrms: list,
        orig_to_scratch: numpy.ndarray,
        cursor: int,
    ) -> int:
        """Fan-triangulate an N-gon into the scratch mesh without mutating source data.

        Blender's calc_tangents supports only triangles and quads. Fanning any
        N-gon (>4 vertices) inside the temporary scratch mesh keeps the caller's
        mesh untouched while preserving a valid tangent mapping for all corners.
        """
        # Split polygon (0, 1, ..., t0-1) into triangles (0, offset, offset+1).
        for offset in range(1, t0 - 1):
            tri_verts = (poly_verts[0], poly_verts[offset], poly_verts[offset + 1])
            scratch_faces.append(tri_verts)

            # Copy UV0 and loop normal for each triangle corner in fan order.
            src_corners = (s0, s0 + offset, s0 + offset + 1)
            for src_loop in src_corners:
                scratch_uvs.append(loop_uv[src_loop])
                scratch_nrms.append(loop_nrm[src_loop])

            # Map original loop indices onto the fan triangle corners.
            if offset == 1:
                orig_to_scratch[s0] = cursor
                orig_to_scratch[s0 + 1] = cursor + 1
            orig_to_scratch[s0 + offset + 1] = cursor + 2
            cursor += 3
        return cursor

    @staticmethod
    def _build_pre_triangulation_faces(
        mesh: bpy.types.Mesh,
        loop_vi: numpy.ndarray,
        loop_uv: numpy.ndarray,
        loop_nrm: numpy.ndarray,
        mirrored_winding: bool,
    ):
        """Build pre-triangulation faces and a loop map back to the input mesh.

        Reconstructs quads in priority order:
        1. Triangles tagged with a shared MIMI:ZZMIQuadId before triangulation.
        2. Native quad polygons directly present on the input mesh.
        3. Consecutive triangles matching Unity's ((0,0),(2,1)) quad split.
        Remaining triangles are kept as-is, and N-gons are fan-split.
        """
        n_loops = len(loop_vi)
        n_polys = len(mesh.polygons)
        poly_starts = numpy.empty(n_polys, dtype=numpy.int32)
        poly_totals = numpy.empty(n_polys, dtype=numpy.int32)
        mesh.polygons.foreach_get("loop_start", poly_starts)
        mesh.polygons.foreach_get("loop_total", poly_totals)

        # Read optional pre-triangulation quad tags if present on this mesh.
        quad_id_by_poly = None
        attr = mesh.attributes.get(ZZMITangentUtils.QUAD_ID_ATTRIBUTE_NAME)
        if (
            attr is not None
            and attr.data_type == "INT"
            and attr.domain == "FACE"
            and len(attr.data) == n_polys
        ):
            quad_id_by_poly = numpy.empty(n_polys, dtype=numpy.int32)
            attr.data.foreach_get("value", quad_id_by_poly)

        scratch_faces = []
        scratch_uvs = []
        scratch_nrms = []
        orig_to_scratch = numpy.empty(n_loops, dtype=numpy.int32)
        consumed_poly = numpy.zeros(n_polys, dtype=bool)
        cursor = 0

        # Priority 1: recover quads whose split triangles share a unique quad ID.
        if quad_id_by_poly is not None:
            id_to_polys = {}
            for poly_idx in range(n_polys):
                qid = int(quad_id_by_poly[poly_idx])
                if qid > 0 and int(poly_totals[poly_idx]) == 3:
                    id_to_polys.setdefault(qid, []).append(poly_idx)

            # Only re-pair groups with exactly two child triangles; duplicated IDs
            # from modifiers such as Mirror fall through safely untouched.
            for poly_pair in id_to_polys.values():
                if len(poly_pair) != 2:
                    continue
                p0, p1 = poly_pair[0], poly_pair[1]
                s0, s1 = int(poly_starts[p0]), int(poly_starts[p1])
                v0 = (int(loop_vi[s0]), int(loop_vi[s0 + 1]), int(loop_vi[s0 + 2]))
                v1 = (int(loop_vi[s1]), int(loop_vi[s1 + 1]), int(loop_vi[s1 + 2]))
                matched = ZZMITangentUtils._match_tagged_triangle_pair(
                    s0, s1, v0, v1, loop_uv, loop_nrm
                )
                if matched is None:
                    continue

                map_t0, map_t1, quad_src_loops, quad_verts = matched
                scratch_faces.append(quad_verts)
                for src_loop in quad_src_loops:
                    scratch_uvs.append(loop_uv[src_loop])
                    scratch_nrms.append(loop_nrm[src_loop])
                for corner_idx in range(3):
                    orig_to_scratch[s0 + corner_idx] = cursor + map_t0[corner_idx]
                    orig_to_scratch[s1 + corner_idx] = cursor + map_t1[corner_idx]
                consumed_poly[p0] = True
                consumed_poly[p1] = True
                cursor += 4

        # Priority 2 & 3: emit remaining quads, consecutive Unity pairs, and tris.
        poly_idx = 0
        while poly_idx < n_polys:
            if consumed_poly[poly_idx]:
                poly_idx += 1
                continue

            s0 = int(poly_starts[poly_idx])
            t0 = int(poly_totals[poly_idx])

            # Check whether two consecutive untagged triangles match Unity's split.
            if (
                t0 == 3
                and poly_idx + 1 < n_polys
                and not consumed_poly[poly_idx + 1]
                and int(poly_totals[poly_idx + 1]) == 3
            ):
                s1 = int(poly_starts[poly_idx + 1])
                v0 = (int(loop_vi[s0]), int(loop_vi[s0 + 1]), int(loop_vi[s0 + 2]))
                v1 = (int(loop_vi[s1]), int(loop_vi[s1 + 1]), int(loop_vi[s1 + 2]))
                matched = ZZMITangentUtils._match_unity_consecutive_pair(
                    s0, s1, v0, v1, loop_uv, loop_nrm, mirrored_winding
                )
                if matched is not None:
                    map_t0, map_t1, quad_src_loops, quad_verts = matched
                    scratch_faces.append(quad_verts)
                    for src_loop in quad_src_loops:
                        scratch_uvs.append(loop_uv[src_loop])
                        scratch_nrms.append(loop_nrm[src_loop])
                    for corner_idx in range(3):
                        orig_to_scratch[s0 + corner_idx] = cursor + map_t0[corner_idx]
                        orig_to_scratch[s1 + corner_idx] = cursor + map_t1[corner_idx]
                    consumed_poly[poly_idx] = True
                    consumed_poly[poly_idx + 1] = True
                    cursor += 4
                    poly_idx += 2
                    continue

            # Keep triangles (t0 == 3) and un-triangulated quads (t0 == 4) directly.
            poly_verts = [int(loop_vi[s0 + k]) for k in range(t0)]
            if t0 in (3, 4):
                scratch_faces.append(tuple(poly_verts))
                for k in range(t0):
                    scratch_uvs.append(loop_uv[s0 + k])
                    scratch_nrms.append(loop_nrm[s0 + k])
                    orig_to_scratch[s0 + k] = cursor + k
                cursor += t0
            else:
                # Fan-split any N-gon so scratch.calc_tangents always succeeds.
                cursor = ZZMITangentUtils._append_ngon_fan(
                    s0,
                    t0,
                    poly_verts,
                    loop_uv,
                    loop_nrm,
                    scratch_faces,
                    scratch_uvs,
                    scratch_nrms,
                    orig_to_scratch,
                    cursor,
                )
            consumed_poly[poly_idx] = True
            poly_idx += 1

        return (
            scratch_faces,
            numpy.asarray(scratch_uvs, dtype=numpy.float32),
            numpy.asarray(scratch_nrms, dtype=numpy.float32),
            orig_to_scratch,
        )

    @staticmethod
    def compute_tangents_for_mesh(
        mesh: bpy.types.Mesh,
        uv_layer_name: str = DEFAULT_UV_LAYER_NAME,
        mirrored_winding: bool = False,
    ) -> numpy.ndarray:
        """Compute game-space MikkTSpace TANGENT float4 values per mesh loop.

        Returns a float32 array of shape (len(mesh.loops), 4).
        Blender UV layers store V as (1 - V_game), which flips dP/dv and
        negates Blender's MikkTSpace bitangent_sign relative to Unity's T.w.
        This method restores Unity's T.w sign directly on the returned buffer.
        """
        # Handle empty or missing meshes cleanly without touching bpy.data.meshes.
        if mesh is None:
            return numpy.zeros((0, 4), dtype=numpy.float32)

        n_loops = len(mesh.loops)
        if n_loops == 0 or len(mesh.polygons) == 0:
            return ZZMITangentUtils._build_fallback_tangents(n_loops)

        # Resolve UV0 explicitly by name; meshes without UV0 take fallback tangent.
        uv_layer = ZZMITangentUtils.resolve_uv0_layer(mesh, uv_layer_name)
        if uv_layer is None:
            return ZZMITangentUtils._build_fallback_tangents(n_loops)

        loop_uv = numpy.empty(n_loops * 2, dtype=numpy.float32)
        uv_layer.data.foreach_get("uv", loop_uv)
        loop_uv = loop_uv.reshape(-1, 2)

        # Degenerate or constant UVs (e.g. shadow meshes) use ZZZ's fallback.
        if not numpy.isfinite(loop_uv).all():
            loop_uv = numpy.nan_to_num(loop_uv, nan=0.0, posinf=0.0, neginf=0.0)
        uv_span = float(numpy.max(numpy.ptp(loop_uv, axis=0)))
        if uv_span < ZZMITangentUtils.DEGENERATE_UV_EPSILON:
            return ZZMITangentUtils._build_fallback_tangents(n_loops)

        # Gather vertex positions, corner vertex IDs, and corner normals in bulk.
        n_verts = len(mesh.vertices)
        verts = numpy.empty(n_verts * 3, dtype=numpy.float32)
        mesh.vertices.foreach_get("co", verts)
        verts = verts.reshape(-1, 3)

        loop_vi = numpy.empty(n_loops, dtype=numpy.int32)
        mesh.loops.foreach_get("vertex_index", loop_vi)

        loop_nrm = numpy.empty(n_loops * 3, dtype=numpy.float32)
        mesh.loops.foreach_get("normal", loop_nrm)
        loop_nrm = loop_nrm.reshape(-1, 3)

        # Reconstruct pre-triangulation polygons and record loop mapping.
        (
            scratch_faces,
            scratch_uvs,
            scratch_nrms,
            orig_to_scratch,
        ) = ZZMITangentUtils._build_pre_triangulation_faces(
            mesh, loop_vi, loop_uv, loop_nrm, mirrored_winding
        )

        # Run Blender's native C MikkTSpace implementation on an isolated scratch
        # mesh so the source mesh's topology, normals, and UV selection stay intact.
        scratch = bpy.data.meshes.new("__mimi_zzmi_tangent_scratch")
        try:
            scratch.from_pydata(verts.tolist(), [], scratch_faces)

            # Newly created meshes default to flat shading; smooth faces must
            # be enabled before normals_split_custom_set and calc_tangents so
            # MikkTSpace receives exact per-corner smooth shading topology.
            scratch.polygons.foreach_set("use_smooth", [True] * len(scratch.polygons))

            scratch_uv_layer = scratch.uv_layers.new(name="UV0")
            scratch_uv_layer.data.foreach_set("uv", scratch_uvs.ravel())
            scratch.normals_split_custom_set(scratch_nrms.tolist())
            scratch.calc_tangents(uvmap="UV0")

            # Read computed tangent vectors and bitangent signs back in bulk.
            scratch_loop_count = len(scratch.loops)
            scratch_tangents = numpy.empty(scratch_loop_count * 3, dtype=numpy.float32)
            scratch_signs = numpy.empty(scratch_loop_count, dtype=numpy.float32)
            scratch.loops.foreach_get("tangent", scratch_tangents)
            scratch.loops.foreach_get("bitangent_sign", scratch_signs)
            scratch_tangents = scratch_tangents.reshape(-1, 3)

            result = numpy.empty((n_loops, 4), dtype=numpy.float32)
            result[:, :3] = scratch_tangents[orig_to_scratch]

            # Negate Blender's bitangent_sign to compensate for Blender's (1 - V)
            # UV storage convention, restoring the game shader's T.w sign.
            result[:, 3] = -scratch_signs[orig_to_scratch]
        finally:
            # Always free temporary mesh data even if Blender raises an error.
            bpy.data.meshes.remove(scratch)

        # Replace any degenerate zero-length or non-finite rows with ZZZ fallback.
        tan_len_sq = numpy.sum(result[:, :3] * result[:, :3], axis=1)
        invalid_mask = (~numpy.isfinite(result).all(axis=1)) | (tan_len_sq < 1e-12)
        if numpy.any(invalid_mask):
            result[invalid_mask] = ZZMITangentUtils.FALLBACK_TANGENT

        # Ensure T.w is strictly +1.0 or -1.0 for every valid loop.
        result[:, 3] = numpy.where(result[:, 3] >= 0.0, 1.0, -1.0).astype(numpy.float32)
        return result

    @staticmethod
    def compute_smooth_normals_for_mesh(
        mesh: bpy.types.Mesh,
        position_decimals: int = POSITION_ROUND_DECIMALS,
        normal_decimals: int = NORMAL_ROUND_DECIMALS,
    ) -> numpy.ndarray:
        """Compute ZZZ smoothed outline normals by averaging unique normals per point.

        For every group of loops sharing a coincident 3D vertex coordinate,
        identical split normals are deduplicated before summing and normalizing.
        This eliminates outline weighting drift along split seams where adjacent
        patches have unequal triangle valences.
        """
        # Handle empty or missing meshes safely.
        if mesh is None:
            return numpy.zeros((0, 3), dtype=numpy.float32)

        n_loops = len(mesh.loops)
        if n_loops == 0:
            return numpy.zeros((0, 3), dtype=numpy.float32)

        # Read loop vertex coordinates and split normals in bulk arrays.
        n_verts = len(mesh.vertices)
        verts = numpy.empty(n_verts * 3, dtype=numpy.float32)
        mesh.vertices.foreach_get("co", verts)
        verts = verts.reshape(-1, 3)

        loop_vi = numpy.empty(n_loops, dtype=numpy.int32)
        mesh.loops.foreach_get("vertex_index", loop_vi)

        loop_nrm = numpy.empty(n_loops * 3, dtype=numpy.float32)
        mesh.loops.foreach_get("normal", loop_nrm)
        loop_nrm = loop_nrm.reshape(-1, 3)

        # Group all loops that occupy the same rounded 3D vertex coordinate.
        pos_keys = numpy.round(verts[loop_vi], position_decimals)
        _, pos_group_ids = numpy.unique(pos_keys, axis=0, return_inverse=True)
        n_groups = int(pos_group_ids.max()) + 1

        # Deduplicate repeated split normals within each coincident position
        # group so a hard seam corner votes once per unique direction.
        rounded_normals = numpy.round(loop_nrm, normal_decimals)
        dedup_keys = numpy.column_stack(
            (pos_group_ids.astype(numpy.float64), rounded_normals.astype(numpy.float64))
        )
        _, unique_loop_indices = numpy.unique(dedup_keys, axis=0, return_index=True)

        # Accumulate unique normals per position group in float64 precision.
        accum = numpy.zeros((n_groups, 3), dtype=numpy.float64)
        numpy.add.at(
            accum,
            pos_group_ids[unique_loop_indices],
            loop_nrm[unique_loop_indices].astype(numpy.float64),
        )
        norms = numpy.linalg.norm(accum, axis=1, keepdims=True)
        valid_group = norms[:, 0] > 1e-12
        group_smooth = numpy.zeros_like(accum)
        group_smooth[valid_group] = accum[valid_group] / norms[valid_group]

        # Broadcast each group's smoothed normal back to every member loop,
        # falling back to the loop's own normal if opposing directions cancel.
        smooth_normals = group_smooth[pos_group_ids].astype(numpy.float32)
        zero_loop_mask = ~valid_group[pos_group_ids]
        if numpy.any(zero_loop_mask):
            smooth_normals[zero_loop_mask] = loop_nrm[zero_loop_mask]
        return smooth_normals

    @staticmethod
    def compute_texcoord1_for_mesh(
        mesh: bpy.types.Mesh,
        uv_layer_name: str = DEFAULT_UV_LAYER_NAME,
        mirrored_winding: bool = False,
        tangents_game: numpy.ndarray | None = None,
    ) -> numpy.ndarray:
        """Compute game-space TEXCOORD1.xy smooth normals projected onto (T, B).

        ZZZ shaders reconstruct the local outline normal as:
            z = sqrt(max(0, 1 - dot(uv1, uv1)))
            N_smooth = T * uv1.x + (cross(N, T) * T.w) * uv1.y + N * z
        """
        # Guard against empty or None mesh inputs.
        if mesh is None:
            return numpy.zeros((0, 2), dtype=numpy.float32)

        n_loops = len(mesh.loops)
        if n_loops == 0:
            return numpy.zeros((0, 2), dtype=numpy.float32)

        # Compute MikkTSpace tangents on pre-triangulation faces unless supplied.
        if tangents_game is None:
            tangents_game = ZZMITangentUtils.compute_tangents_for_mesh(
                mesh,
                uv_layer_name=uv_layer_name,
                mirrored_winding=mirrored_winding,
            )

        # Fetch per-loop normals and deduplicated smooth normals.
        loop_nrm = numpy.empty(n_loops * 3, dtype=numpy.float32)
        mesh.loops.foreach_get("normal", loop_nrm)
        loop_nrm = loop_nrm.reshape(-1, 3)

        smooth_normals = ZZMITangentUtils.compute_smooth_normals_for_mesh(mesh)

        # Reconstruct the exact shader bitangent B = cross(N, T) * T_game.w.
        tangent_xyz = tangents_game[:, :3]
        tangent_w = tangents_game[:, 3:4]
        bitangent = numpy.cross(loop_nrm, tangent_xyz) * tangent_w

        # Project smooth normals onto T (stored in x) and B (stored in y).
        tx = numpy.einsum("ij,ij->i", smooth_normals, tangent_xyz)
        ty = numpy.einsum("ij,ij->i", smooth_normals, bitangent)

        # Sanitize any non-finite numbers into clean float32 output.
        texcoord1 = numpy.column_stack((tx, ty)).astype(numpy.float32)
        if not numpy.isfinite(texcoord1).all():
            texcoord1 = numpy.nan_to_num(texcoord1, nan=0.0, posinf=0.0, neginf=0.0)
        return texcoord1

    @staticmethod
    def write_texcoord1_to_mesh(
        mesh: bpy.types.Mesh,
        uv_layer_name: str = DEFAULT_UV_LAYER_NAME,
        target_uv_layer_name: str = TEXCOORD1_UV_LAYER_NAME,
        mirrored_winding: bool = False,
    ) -> numpy.ndarray:
        """Write computed ZZZ smooth normals into Blender UV layer TEXCOORD1.xy.

        MIMIBlender exports UV layers with V flipped as (1 - V), matching its
        importer. Store (tx, 1.0 - ty) here so exported TEXCOORD1 equals (tx, ty).
        Returns the computed game-space (tx, ty) float32 array.
        """
        # Compute game-space (tx, ty) projection coordinates first.
        texcoord1_game = ZZMITangentUtils.compute_texcoord1_for_mesh(
            mesh,
            uv_layer_name=uv_layer_name,
            mirrored_winding=mirrored_winding,
        )
        if len(mesh.loops) == 0:
            return texcoord1_game

        # Save the active UV index so creating TEXCOORD1.xy never switches the
        # user's active UV layer away from TEXCOORD.xy.
        previous_active_index = mesh.uv_layers.active_index

        target_layer = mesh.uv_layers.get(target_uv_layer_name)
        if target_layer is None:
            target_layer = mesh.uv_layers.new(name=target_uv_layer_name)

        # Flip V to Blender's storage convention (1.0 - ty) so export yields ty.
        blender_uv = texcoord1_game.copy()
        blender_uv[:, 1] = 1.0 - blender_uv[:, 1]
        target_layer.data.foreach_set("uv", blender_uv.ravel())

        # Restore whichever UV layer was previously active.
        if 0 <= previous_active_index < len(mesh.uv_layers):
            mesh.uv_layers.active_index = previous_active_index

        return texcoord1_game

    @staticmethod
    def generate_texcoord1_for_object(
        obj: bpy.types.Object,
        uv_layer_name: str = DEFAULT_UV_LAYER_NAME,
        target_uv_layer_name: str = TEXCOORD1_UV_LAYER_NAME,
    ) -> bool:
        """Generate TEXCOORD1.xy on one Blender mesh object and return success."""
        # Skip non-mesh or unlinked objects cleanly.
        if obj is None or getattr(obj, "type", None) != "MESH" or obj.data is None:
            return False

        # Detect whether this object carries MIMIBlender's X-mirror workflow flag,
        # which reverses polygon winding relative to Unity's quad split pattern.
        mirrored_winding = MeshMirrorUtils.has_workflow_mirror(obj)
        ZZMITangentUtils.write_texcoord1_to_mesh(
            obj.data,
            uv_layer_name=uv_layer_name,
            target_uv_layer_name=target_uv_layer_name,
            mirrored_winding=mirrored_winding,
        )

        # Refresh Blender's evaluated mesh data so viewport and exporters see updates.
        obj.data.update()
        return True

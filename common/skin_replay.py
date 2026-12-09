"""Replay the ZZMI draw's recorded vertex shader skinning on exported buffers."""

import json
from pathlib import Path

import numpy as np


ZZMI_BLEND = np.dtype([("weights", "<f4", 4), ("slots", "<u4", 4)])


def replay_positions(points, weights, slots, matrices):
    if (not len(points) or len(points) != len(weights) or slots.shape != weights.shape
            or not len(matrices) or len(matrices) > 4096 or not np.isfinite(matrices).all()
            or not np.isfinite(points).all() or not np.isfinite(weights).all()
            or np.any((weights < 0) | (weights > 1.0001))
            or not np.allclose(weights.sum(axis=1), 1., atol=2e-5, rtol=0)
            or np.any(slots[weights > 0] >= len(matrices))):
        raise ValueError("The ZZMI Blend buffer does not match the captured skin palette")
    result = np.zeros_like(points)
    for influence in range(4):
        use = weights[:, influence] > 0
        transforms = matrices[slots[use, influence]]
        result[use] += (np.einsum("nij,nj->ni", transforms[:, :, :3], points[use])
                        + transforms[:, :, 3]) * weights[use, influence, None]
    return result


def read_skin_replays(component):
    """Read a self-contained MMT extract and reproduce its observed output.

    Frame matrices are already inverse-bind-composed and indexed by the exact
    runtime palette. Names and a Blender armature are irrelevant to the replay.
    Rechecking the retained output also detects stale or swapped sidecars.
    """
    path = Path(component).resolve(strict=True)
    metadata = json.loads(path.read_text(encoding="utf-8-sig"))
    evidence = metadata.get("SkinReplay", {})
    if evidence.get("Version") != 1 or metadata.get("GamePreset") != "ZZMI":
        raise ValueError("Select a ZZMI SubMesh JSON with a verified game skin capture")

    def resource(name):
        file = (path.parent / name).resolve(strict=True)
        if file.parent != path.parent:
            raise ValueError("A skin replay resource must be beside its SubMesh JSON")
        return file

    # Reuse the same Position and Blend streams as the standard model importer.
    channels = {row["D3D11ElementList"][0]["Category"]: row["FileName"]
                for row in metadata["CategoryBufferList"] if row["D3D11ElementList"]}
    points = np.fromfile(resource(channels["Position"]), dtype="<f4").reshape(-1, 10)[:, :3]
    weights = np.fromfile(resource(channels["Blend"]), dtype=ZZMI_BLEND)
    height = float(np.ptp(points[:, 2]))
    proofs = []
    for frame in evidence["Poses"]:
        matrices = np.fromfile(resource(frame["MatrixFile"]), dtype="<f4").reshape(-1, 3, 4)
        posed = np.fromfile(resource(frame["PosedPositionFile"]), dtype="<f4").reshape(-1, 10)[:, :3]
        actual = replay_positions(points, weights["weights"], weights["slots"], matrices)
        if posed.shape != actual.shape or not np.isfinite(posed).all():
            raise ValueError("The recorded skin output does not match its original mesh")
        error = float(np.max(np.linalg.norm(posed - actual, axis=1)))
        if error > max(height * 1e-5, 1e-6):
            raise ValueError("The stored matrices do not reproduce the captured game vertices")
        proofs.append({"inputCall": frame["InputCall"], "outputCall": frame["OutputCall"],
                       "originalError": error, "matrices": matrices})
    if not proofs:
        raise ValueError("This SubMesh has no verified runtime skin pose")
    return metadata, proofs


def skin_draw_buffers(generated, draw_ib=None, first_index=None):
    root = Path(generated["output"])
    buffers = [Path(row["path"]) for row in generated["files"]]
    if draw_ib is not None:
        buffers = [file for file in buffers
                   if file.name.lower().startswith(draw_ib + "-") or "." + draw_ib + "-" in file.name.lower()]

    def find(suffix):
        matches = [file for file in buffers if file.name.lower().endswith(suffix)]
        if len(matches) > 1 and suffix == "-index.buf" and first_index is not None:
            matches = [file for file in matches if file.name.lower().endswith(f"-{first_index}{suffix}")]
        if len(matches) != 1:
            raise ValueError(f"Expected one ZZMI {suffix} for runtime skin verification")
        return root / matches[0]

    position = np.fromfile(find("-position.buf"), dtype="<f4").reshape(-1, 10)[:, :3]
    blend = np.fromfile(find("-blend.buf"), dtype=ZZMI_BLEND)
    tris = np.fromfile(find("-index.buf"), dtype="<u4").reshape(-1, 3)
    if not len(tris) or int(tris.max()) >= len(position):
        raise ValueError("The ZZMI DrawIB references an invalid exported vertex")
    return position, blend["weights"], blend["slots"], tris


def skin_weight_arrays(weights):
    palette = np.zeros((len(weights), 4), dtype=np.uint32)
    values = np.zeros((len(weights), 4), dtype=np.float32)
    for i, row in enumerate(weights):
        for channel, (slot, value) in enumerate(sorted(row.items(), key=lambda item: -item[1])[:4]):
            palette[i, channel] = slot
            values[i, channel] = value
    return values, palette


def replay_edges(points, triangles):
    first, second = triangles.ravel(), triangles[:, [1, 2, 0]].ravel()
    rest = np.linalg.norm(points[first] - points[second], axis=1)
    return first, second, rest


def replay_stretch(deformed, edges, height):
    first, second, rest = edges
    lengths = np.linalg.norm(deformed[first] - deformed[second], axis=1)
    extension = lengths - rest
    substantial = rest >= height * .00054
    substantial &= rest > 0
    if not np.any(substantial) or not np.isfinite(lengths).all() or height <= 0:
        raise ValueError("The replay has no measurable skin deformation")
    strain = np.abs(lengths[substantial] / rest[substantial] - 1)
    return {
        "strainP99": float(np.quantile(strain, .99)),
        "worstStretch": float(np.max(extension)),
        "longEdges": int(np.count_nonzero(extension > height * .039)),
    }


def measure_skin_replays(points, weights, slots, edges, height, replays):
    return [replay_stretch(replay_positions(points, weights, slots, pose["matrices"]), edges, height)
            for pose in replays]


def replay_export(generated, replays, draw_ib=None, first_index=None):
    """Measure the native files that the game will consume after F10."""
    points, weights, slots, triangles = skin_draw_buffers(generated, draw_ib, first_index)
    return measure_skin_replays(points, weights, slots, replay_edges(points, triangles),
                                float(np.ptp(points[:, 2])), replays)


def comparable_skin_replay(reference, candidate):
    return bool(reference) and len(reference) == len(candidate) and all(new["longEdges"] <= old["longEdges"]
               and new["strainP99"] <= old["strainP99"] * 1.025 + .005
               and new["worstStretch"] <= old["worstStretch"] * 1.08 + .0007
               for old, new in zip(reference, candidate))


def replay_skin_report(replays, before, after):
    return [{key: value for key, value in pose.items() if key != "matrices"}
            | {"before": old, "after": new}
            for pose, old, new in zip(replays, before, after)]


def inspect_skin_replay(component, candidate, baseline, preview_scene=None):
    """Measure two native exports, with optional independent Blender previews."""
    from ..automation.audits import audit_directory

    metadata, replays = read_skin_replays(component)
    draw = metadata["SkinReplay"]["DrawIb"].lower()
    offset = metadata["IndexOffset"]
    chosen, reference = audit_directory(candidate), audit_directory(baseline)
    after = replay_export(chosen, replays, draw, offset)
    before = replay_export(reference, replays, draw, offset)
    report = {
        "status": "passed" if comparable_skin_replay(before, after) else "regressed",
        "drawIb": draw,
        "poses": replay_skin_report(replays, before, after),
    }
    if preview_scene is not None:
        # An immutable archive digest distinguishes different exported versions
        # with the same folder name. Never show a stale side-by-side scene.
        from hashlib import sha256
        signatures = sorted(row["sha256"] for archive in (reference, chosen) for row in archive["files"])
        identity = sha256("".join(signatures).encode()).hexdigest()[:10]
        report["objects"] = build_replay_meshes(
            preview_scene, reference, chosen, replays[0], f"{draw}-{identity} - Game Capture", draw, offset)
    return report


def build_replay_meshes(scene, baseline, candidate, pose, prefix, draw_ib=None, first_index=None):
    """Create two review objects from verified buffers, without posing the edit mesh."""
    import bpy

    names = [prefix + " - Before", prefix + " - After"]
    if all(name in scene.objects for name in names):
        return names
    # Skinning does not need a Blender rig. These solid copies show the exact
    # positions read from the game palette, with only a side-by-side offset.
    created = []
    try:
        for name, archive, side in zip(names, (baseline, candidate), (-1, 1)):
            points, weights, slots, triangles = skin_draw_buffers(archive, draw_ib, first_index)
            samples = replay_positions(points, weights, slots, pose["matrices"])
            mesh = bpy.data.meshes.new(name)
            created.append(mesh)
            mesh.from_pydata(samples.tolist(), [], triangles.tolist())
            mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=bool))
            mesh.update()
            obj = bpy.data.objects.new(name, mesh)
            created.append(obj)
            scene.collection.objects.link(obj)
            obj.location.x += side * np.ptp(samples[:, 0]) * .62
    except Exception:
        bpy.data.batch_remove(ids=created)
        raise
    return [obj.name for obj in created if isinstance(obj, bpy.types.Object)]


def present_replay_meshes(names):
    """Isolate only the comparison objects in the current Blender viewport."""
    import bpy
    from ..automation.presentation import desktop_window, editor_area, present_objects

    window = desktop_window()
    present_objects(names, focus=False)
    area = editor_area(window, "VIEW_3D")
    space = area.spaces.active
    region = next(region for region in area.regions if region.type == "WINDOW")
    with bpy.context.temp_override(window=window, area=area, region=region):
        if not space.local_view:
            bpy.ops.view3d.localview(frame_selected=False)
        if not space.local_view:
            raise RuntimeError("Could not isolate the captured skin preview")
        for obj in bpy.context.view_layer.objects:
            obj.local_view_set(space, obj.name in names)
        bpy.ops.view3d.view_selected()

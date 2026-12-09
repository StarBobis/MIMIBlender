"""Orthographic review views of actual exported geometry in one game pose."""

from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .skin_replay import replay_positions, skin_draw_buffers


# Directions use the ZZMI body export's rest axes, with -Y toward the viewer
# in the front view and Z up. A front view shows the character's left on the
# viewer's right (+X). The pose rotates these axes with the torso.
VIEWS = {
    "torso": (("front", (0, -1, .08)), ("back", (0, 1, .08))),
    "left-arm": (("front-oblique", (.75, -1, .22)), ("back-oblique", (.85, 1, .13))),
    "right-arm": (("front-oblique", (-.75, -1, .22)), ("back-oblique", (-.85, 1, .13))),
    "hips-legs": (("front-oblique", (.7, -1, .10)), ("back-oblique", (-.85, 1, .10))),
}


def review_regions(rest):
    """Select review windows by the static body coordinates, before posing."""
    minimum, maximum = rest.min(axis=0), rest.max(axis=0)
    width, height = maximum[0] - minimum[0], maximum[2] - minimum[2]
    if width <= 0 or height <= 0:
        raise ValueError("The exported mesh has no usable body bounds")
    x = (rest[:, 0] - (minimum[0] + maximum[0]) / 2) / width
    z = (rest[:, 2] - minimum[2]) / height
    # Use broad, overlapping review windows. A shoulder can be relevant in
    # both a torso and an arm view. Do not cut the mesh along these bounds.
    return {
        "anchor": (np.abs(x) < .13) & (z > .55) & (z < .82),
        "torso": (np.abs(x) < .24) & (z > .53) & (z < .94),
        "left-arm": (x > .115) & (z > .56),
        "right-arm": (x < -.115) & (z > .56),
        "hips-legs": (z > .21) & (z < .65),
    }


def review_rotation(rest, posed, anchor):
    """Fit the camera axes to a rigid approximation of the posed torso."""
    if np.count_nonzero(anchor) < 8:
        anchor = np.ones(len(rest), dtype=bool)
    source, target = rest[anchor], posed[anchor]
    covariance = (target - target.mean(axis=0)).T @ (source - source.mean(axis=0))
    left, _, right = np.linalg.svd(covariance)
    # Keep the fit a proper rotation so a side of the character cannot be
    # mirrored by the camera fit when the torso twists far from rest.
    if np.linalg.det(left @ right) < 0:
        left[:, -1] *= -1
    return left @ right


def review_surface_areas(rest, posed, triangles, regions):
    """Report surface contraction, a review hint rather than a muscle judgment."""
    def areas(points):
        face = points[triangles]
        return np.linalg.norm(np.cross(face[:, 1] - face[:, 0], face[:, 2] - face[:, 0]), axis=1)

    before, after = areas(rest), areas(posed)
    # Skip degenerate faces so almost-zero rest areas do not dominate a ratio.
    # Count only faces lying within the selected body window.
    substantial = before > float(np.ptp(rest[:, 2])) ** 2 * 1e-8
    metrics = {}
    for part in VIEWS:
        select = substantial & np.all(regions[part][triangles], axis=1)
        if np.any(select):
            ratio = after[select] / before[select]
            metrics[part] = {"areaRatioP10": round(float(np.quantile(ratio, .1)), 4),
                             "facesBelowHalfArea": int(np.count_nonzero(ratio < .5)),
                             "facesMeasured": int(len(ratio))}
    return metrics


def render_panel(bpy, scene, meshes, side, path, pixels):
    """Render each model independently so a limb cannot cross the divider."""
    for index, mesh in enumerate(meshes):
        mesh.hide_render = index != side
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True, scene=scene.name)
    panel = bpy.data.images.load(str(path), check_existing=False)
    try:
        panel.pixels.foreach_get(pixels.reshape(-1))
    finally:
        bpy.data.images.remove(panel)


def save_comparison(bpy, path, pixels):
    height, width, _ = pixels.shape
    comparison = bpy.data.images.new("Skin Review Comparison", width, height, alpha=True)
    try:
        comparison.pixels.foreach_set(pixels.reshape(-1))
        comparison.filepath_raw = str(path)
        comparison.file_format = "PNG"
        comparison.save()
    finally:
        bpy.data.images.remove(comparison)


def render_skin_review(reference, candidate, pose, output, scope="all"):
    """Render matched-scale views from exact archived Position/Blend/Index data.

    A disposable Workbench scene keeps the artist's imported models, lighting,
    visibility and viewport orientation out of the diagnostic images.
    """
    import bpy
    from mathutils import Matrix, Vector

    archives = []
    for item in (reference, candidate):
        rest, weights, slots, triangles = skin_draw_buffers(item)
        posed = replay_positions(rest, weights, slots, pose["matrices"])
        archives.append((rest, posed, triangles, review_regions(rest)))
    first_rest, first_posed, _, first_regions = archives[0]
    rotation = review_rotation(first_rest, first_posed, first_regions["anchor"])
    parts = {"all": tuple(VIEWS), "arms": ("left-arm", "right-arm")}.get(scope, (scope,))
    desired = [part for part in parts if all(np.any(archive[3][part]) for archive in archives)]
    if not desired:
        raise ValueError("The selected review region is absent from the exported DrawIB")

    scene = bpy.data.scenes.new("Skin Review")
    owned = []
    meshes = []
    views = []
    try:
        for side, (_, posed, triangles, _) in enumerate(archives):
            mesh = bpy.data.meshes.new("Review Mesh")
            owned.append(mesh)
            mesh.from_pydata(posed.tolist(), [], triangles.tolist())
            mesh.polygons.foreach_set("use_smooth", np.ones(len(mesh.polygons), dtype=bool))
            obj = bpy.data.objects.new("Baseline" if side == 0 else "Candidate", mesh)
            owned.append(obj)
            scene.collection.objects.link(obj)
            meshes.append(obj)

        camera_data = bpy.data.cameras.new("Skin Review Camera")
        owned.append(camera_data)
        camera = bpy.data.objects.new("Skin Review Camera", camera_data)
        owned.append(camera)
        scene.collection.objects.link(camera)
        scene.camera = camera
        camera_data.type = "ORTHO"
        scene.render.engine = "BLENDER_WORKBENCH"
        scene.render.resolution_x, scene.render.resolution_y = 448, 500
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        shading = scene.display.shading
        shading.color_type = "SINGLE"
        shading.single_color = (.64, .67, .72)
        shading.light = "STUDIO"
        shading.show_shadows = False
        shading.show_cavity = True
        shading.cavity_type = "BOTH"

        panel_width, panel_height = scene.render.resolution_x, scene.render.resolution_y
        aspect = panel_width / panel_height
        gap = 8
        with TemporaryDirectory(dir=output) as scratch:
            for part in desired:
                region = np.concatenate([posed[mask[part]] for _, posed, _, mask in archives])
                # One image per body region fits the agent's attachment limit.
                # The first view is at the top, and each row uses the same
                # camera for baseline (left) and current export (right).
                pixels = np.full((panel_height * 2 + gap, panel_width * 2 + gap, 4), .22, dtype=np.float32)
                pixels[..., 3] = 1
                panel = np.empty((panel_height, panel_width, 4), dtype=np.float32)
                for row, (_, direction) in enumerate(VIEWS[part]):
                    backward = Vector(rotation @ np.asarray(direction)).normalized()
                    right = Vector(rotation[:, 2]).cross(backward).normalized()
                    up = backward.cross(right)
                    # Frame both posed regions while retaining the rest of the
                    # body, including real occlusion by nearby limbs.
                    projection = region @ np.column_stack((right, up, backward))
                    lower, upper = projection.min(axis=0), projection.max(axis=0)
                    center_x, center_y, center_z = (lower + upper) / 2
                    width, height = (upper - lower)[:2]
                    camera.location = right * center_x + up * center_y + backward * (center_z + 4)
                    camera.rotation_euler = Matrix((right, up, backward)).transposed().to_euler()
                    camera_data.ortho_scale = max(float(width) / aspect, float(height), .01) * 1.16
                    # Blender image pixels start at the bottom row.
                    top = (1 - row) * (panel_height + gap)
                    for side in range(len(meshes)):
                        path = Path(scratch) / f"panel-{row}-{side}.png"
                        render_panel(bpy, scene, meshes, side, path, panel)
                        left = side * (panel_width + gap)
                        pixels[top:top + panel_height, left:left + panel_width] = panel
                path = (output / f"{part}.png").resolve()
                save_comparison(bpy, path, pixels)
                views.append({"part": part, "angles": [view for view, _ in VIEWS[part]], "path": str(path)})
    finally:
        bpy.data.batch_remove(ids=[scene, *owned])
    return {
        "views": views,
        "unrenderedParts": [part for part in parts if part not in desired],
        "surfaces": dict(zip(("baseline", "candidate"),
                             [review_surface_areas(*archive) for archive in archives])),
    }

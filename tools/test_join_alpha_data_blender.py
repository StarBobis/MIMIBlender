"""Blender regression for neck join attributes and base color data alpha.

Run with:
    blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
        --python tools/test_join_alpha_data_blender.py

Covers two defects seen on a WWMI body replacement:
1. The neck join gave the replacement white COLOR/COLOR1 and zero TEXCOORD1/2,
   which caused the body mesh to disappear in game.
2. An opaque base color atlas lost the captured DiffuseMap's shader-data alpha
   (~0.4), which caused the body to glow brightly in game.
All fixtures below are synthetic meshes and 8x8 PNGs generated in temp folders.
"""

import importlib
import sys
import tempfile
from pathlib import Path

import addon_utils
import bmesh
import bpy
import numpy as np

# Enable the add-on so package imports resolve the same way as in normal use.
addon_utils.enable("MIMIBlender", default_set=False, persistent=False)
neck = importlib.import_module("MIMIBlender.workbench_kit.neck")
data_alpha = importlib.import_module("MIMIBlender.texcomb.core.data_alpha")
dds_match = importlib.import_module("MIMIBlender.texcomb.core.dds_match")

# Temporary point attribute used only here to separate body from neck vertices.
ORIGIN = ".test_body_origin"


def grid(name, offset, extra):
    """Build a 6x6 vertical grid; ``extra`` adds the game-only WWMI layers."""
    # Create a clean mesh datablock with predictable vertex positions.
    mesh = bpy.data.meshes.new(name)
    # Six samples per axis give enough vertices to distinguish affine vs nearest.
    size = 6
    verts = [(x * .1 + offset[0], offset[1], z * .1 + offset[2]) for z in range(size) for x in range(size)]
    # Build quad faces in consistent counter-clockwise winding order.
    faces = [(z * size + x, z * size + x + 1, (z + 1) * size + x + 1, (z + 1) * size + x)
             for z in range(size - 1) for x in range(size - 1)]
    mesh.from_pydata(verts, [], faces)
    # Every mesh has at least the primary render UV map.
    mesh.uv_layers.new(name="TEXCOORD.xy")
    if extra:
        # Fill values shaped like a captured WWMI body: dark COLOR, mid COLOR1,
        # an arbitrary UV1, and a TEXCOORD2 that is an exact frontal projection.
        co = np.array(verts)
        # Create both vertex color attributes in corner FLOAT_COLOR format.
        color = mesh.color_attributes.new("COLOR", "FLOAT_COLOR", "CORNER")
        color1 = mesh.color_attributes.new("COLOR1", "FLOAT_COLOR", "CORNER")
        # Create secondary and tertiary UV maps used by WWMI shaders.
        uv1 = mesh.uv_layers.new(name="TEXCOORD1.xy")
        uv2 = mesh.uv_layers.new(name="TEXCOORD2.xy")
        # Populate each face corner from its owning vertex coordinates.
        for loop in mesh.loops:
            x, _, z = co[loop.vertex_index]
            color.data[loop.index].color = (0.0, 0.2 + z, 0.0, 0.8)
            color1.data[loop.index].color = (0.3, 0.4, 0.0, 0.0)
            uv1.data[loop.index].uv = (0.9 - x, 0.1 + z)
            uv2.data[loop.index].uv = (0.6 * x + 0.5, -0.6 * z + 0.99)
    return mesh


def joined(body, reference):
    """Join two meshes the same way the neck join does via BMesh.from_mesh."""
    # Allocate a temporary BMesh so both meshes share one combined attribute set.
    bm = bmesh.new()
    # Load the replacement body first and tag its vertices with ORIGIN=1.
    bm.from_mesh(body)
    marker = bm.verts.layers.int.new(ORIGIN)
    for vertex in bm.verts:
        vertex[marker] = 1
    # Merging the game neck brings its extra layers onto body corners with defaults.
    bm.from_mesh(reference)
    # Write the combined BMesh back to a fresh Mesh datablock and release BMesh.
    output = bpy.data.meshes.new("Joined")
    bm.to_mesh(output)
    bm.free()
    return output


def read(mesh, name, key="color", width=4):
    """Read one mesh attribute as a (count, width) float32 numpy array."""
    # Pre-allocate a flat float32 buffer for fast foreach_get extraction.
    values = np.empty(len(mesh.attributes[name].data) * width, dtype=np.float32)
    mesh.attributes[name].data.foreach_get(key, values)
    return values.reshape(-1, width)


def check_neck_inheritance():
    """Verify that replacement vertices inherit game values instead of defaults."""
    # Offset the body slightly so nearest-vertex lookup and affine fit are exercised.
    reference = grid("Reference", (0, 0, 0), True)
    body = grid("Body", (0.01, 0.002, 0.003), False)
    output = joined(body, reference)
    # Build corner masks separating body corners from retained neck corners.
    body_vertices = np.array([item.value for item in output.attributes[ORIGIN].data]) > 0
    corners = np.empty(len(output.loops), dtype=np.int64)
    output.loops.foreach_get("vertex_index", corners)
    body_corners = body_vertices[corners]
    # Reproduce the original bug first so the test proves what it fixes.
    assert np.allclose(read(output, "COLOR")[body_corners], 1.0), "expected white BMesh COLOR defaults"
    assert np.allclose(read(output, "TEXCOORD2.xy", "vector", 2)[body_corners], 0.0)
    neck_before = read(output, "COLOR")[~body_corners].copy()

    # Run the shared attribute inheritance helper.
    names = neck.inherit_reference_attributes(output, body, reference, body_vertices)
    assert sorted(names) == ["COLOR", "COLOR1", "TEXCOORD1.xy", "TEXCOORD2.xy"], names
    color = read(output, "COLOR")
    # Retained neck corners must keep their exact original game values.
    assert np.allclose(color[~body_corners], neck_before)
    assert np.all(color[body_corners, 0] < 1e-6) and np.allclose(color[body_corners, 3], .8)
    assert np.allclose(read(output, "COLOR1")[body_corners], (0.3, 0.4, 0.0, 0.0))
    # Affine TEXCOORD2 must evaluate the fitted frontal projection at body positions.
    co = np.empty(len(output.vertices) * 3, dtype=np.float32)
    output.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)[corners]
    expected = np.c_[0.6 * co[body_corners, 0] + 0.5, -0.6 * co[body_corners, 2] + 0.99]
    assert np.allclose(read(output, "TEXCOORD2.xy", "vector", 2)[body_corners], expected, atol=1e-5)
    # A body that already owns every layer requires no inheritance at all.
    assert neck.inherit_reference_attributes(output, body, body, body_vertices) == []
    print("[OK] neck attribute inheritance", names)


def write_png(root, name, pixels_array):
    """Write an 8x8 straight-alpha PNG from a (64, 4) float32 array."""
    # Create an offscreen image datablock with straight alpha storage.
    image = bpy.data.images.new(name, width=8, height=8, alpha=True)
    image.alpha_mode = "STRAIGHT"
    image.pixels.foreach_set(pixels_array.astype(np.float32).ravel())
    # Save directly to the temporary test directory and remove the datablock.
    path = Path(root) / (name + ".png")
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)
    return path


def solid_png(root, name, rgba, translucent_every=0):
    """Write an 8x8 PNG with optional translucent texels at regular strides."""
    # Tile the base RGBA value across all 64 texels.
    pixels = np.tile(np.array(rgba, dtype=np.float32), (64, 1))
    # Vary red slightly so RGB preservation checks catch colour corruption.
    pixels[::5, 0] = 0.25
    # Optionally mark sample texels with partial alpha to verify preservation.
    if translucent_every:
        pixels[::translucent_every, 3] = 0.3
    return write_png(root, name, pixels)


def read_pixels(path):
    """Read a PNG back as rounded 0-255 straight-alpha RGBA values."""
    # Load as an uncached straight-alpha image so colour bytes are unaltered.
    image = bpy.data.images.load(str(path), check_existing=False)
    image.alpha_mode = "STRAIGHT"
    values = np.empty(image.size[0] * image.size[1] * 4, dtype=np.float32)
    image.pixels.foreach_get(values)
    # Remove the temporary image datablock before returning rounded bytes.
    bpy.data.images.remove(image)
    return np.rint(values.reshape(-1, 4) * 255)


def check_data_alpha():
    """Verify shader-data alpha restoration and all opacity/cutout guards."""
    with tempfile.TemporaryDirectory() as root:
        # Case 1: Standard WWMI body DiffuseMap (dominant alpha = 102/255).
        data = solid_png(root, "DataAlpha_DiffuseMap", (.6, .5, .4, 102 / 255))
        # Case 2: WWMI hair DiffuseMap where >55% is alpha=0 background and rest is 92.
        hair_px = np.tile(np.array([.6, .5, .4, 0.0], dtype=np.float32), (64, 1))
        hair_px[:28, 3] = 92 / 255.0
        hair = write_png(root, "Hair_DiffuseMap", hair_px)
        # Case 3: Standard opaque DiffuseMap (alpha = 255).
        opaque = solid_png(root, "Opaque_DiffuseMap", (.6, .5, .4, 1.0))
        # Case 4: Standard cutout DiffuseMap (70% alpha=0 background, 30% alpha=255).
        cutout_px = np.tile(np.array([.6, .5, .4, 0.0], dtype=np.float32), (64, 1))
        cutout_px[:19, 3] = 1.0
        cutout = write_png(root, "Cutout_DiffuseMap", cutout_px)
        # Case 5: Mixed map with significant opaque share (25% alpha=255, 55% alpha=128).
        mixed_px = np.tile(np.array([.6, .5, .4, 0.0], dtype=np.float32), (64, 1))
        mixed_px[:35, 3] = 128 / 255.0
        mixed_px[35:51, 3] = 1.0
        mixed = write_png(root, "Mixed_DiffuseMap", mixed_px)
        # Case 6: All-zero alpha map must never wipe replacement alpha to zero.
        all_zero = solid_png(root, "Zero_DiffuseMap", (.6, .5, .4, 0.0))

        # Replacement atlas with mostly opaque texels plus some translucent neck texels.
        atlas = solid_png(root, "Atlas", (.2, .7, .9, 1.0), translucent_every=7)

        # Body DiffuseMap rewrites opaque texels to 102 while keeping RGB and translucent texels.
        result, alpha = data_alpha.restore_data_alpha(str(atlas), str(data), root)
        assert alpha == 102 and Path(result) != atlas, (result, alpha)
        before, after = read_pixels(atlas), read_pixels(result)
        opaque_texels = before[:, 3] >= 250
        assert np.all(after[opaque_texels, 3] == 102)
        assert np.array_equal(after[~opaque_texels, 3], before[~opaque_texels, 3])
        assert np.array_equal(before[:, :3], after[:, :3])

        # Hair DiffuseMap (>55% alpha=0) must pick 92 instead of zero.
        hair_res, hair_alpha = data_alpha.restore_data_alpha(str(atlas), str(hair), root)
        assert hair_alpha == 92 and Path(hair_res) != atlas, (hair_res, hair_alpha)
        assert np.all(read_pixels(hair_res)[opaque_texels, 3] == 92)

        # Opaque, cutout, mixed-opaque, and all-zero maps must leave the atlas untouched.
        assert data_alpha.restore_data_alpha(str(atlas), str(opaque), root) == (str(atlas), None)
        assert data_alpha.restore_data_alpha(str(atlas), str(cutout), root) == (str(atlas), None)
        assert data_alpha.restore_data_alpha(str(atlas), str(mixed), root) == (str(atlas), None)
        assert data_alpha.restore_data_alpha(str(atlas), str(all_zero), root) == (str(atlas), None)

        # The shared DDS stage applies the rule to base color rows (by hint or capture name)
        # and skips normal/mask/DATA rows.
        with dds_match.DDSReplacementStage() as stage:
            assert Path(stage._data_alpha_source(str(atlas), str(data), "AUTO", "DiffuseMap ps-t3")) != atlas
            assert Path(stage._data_alpha_source(str(atlas), str(data), "AUTO", "")) != atlas
            assert stage._data_alpha_source(str(atlas), str(data), "AUTO", "NormalMap ps-t0") == str(atlas)
            assert stage._data_alpha_source(str(atlas), str(data), "DATA", "DiffuseMap") == str(atlas)
    print("[OK] base color data alpha (including hair/cutout/mixed/zero guards)")


# Execute both regression checks and exit non-zero on any failure.
try:
    check_neck_inheritance()
    check_data_alpha()
    print("ALL JOIN AND DATA ALPHA TESTS PASSED")
except Exception:
    # Print the full traceback so Blender CLI logs show the failing assertion.
    import traceback
    traceback.print_exc()
    sys.exit(1)

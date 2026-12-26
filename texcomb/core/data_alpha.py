"""Keep the shader-data meaning of a captured base color alpha channel.

Some games store shader data instead of opacity in the alpha channel of their
base color (DiffuseMap) textures. Every measured WWMI DiffuseMap holds about
0.4 (102/255) or 0 in alpha and never 1. A replacement painted or packed from
ordinary textures carries opaque alpha, which the WWMI shader reads as a strong
glow. This module copies the dominant alpha value of the captured texture onto
the opaque texels of such a replacement before it is converted to DDS.

The helpers need Blender only to decode the captured DDS and the replacement
image. Outside Blender they report "nothing to do" so texcomb.core stays
importable by plain Python tests.
"""

import hashlib
import os


# Mark or file names that identify a base color texture. The check is a plain
# lowercase substring test, the same style as dds_match.is_data_role.
BASE_COLOR_TOKENS = ('diffuse', 'basecolor', 'base_color', 'albedo')

# Alpha bytes at or above this value count as opaque. A dominant value in this
# range means the captured alpha really is opacity, so nothing is changed.
OPAQUE_ALPHA = 250

# Maximum share of opaque texels among non-zero alpha texels for a texture to
# count as using alpha as a non-opaque shader data channel. Real WWMI diffuse
# maps sit below 0.2%; mixed opaque/translucent masks stay well above 10%.
MAX_OPAQUE_SHARE = 0.10

# Image types Blender can decode and save without losing the colour bytes.
RESTORABLE_SUFFIXES = ('.png', '.tga', '.bmp', '.jpg', '.jpeg')


def is_base_color_role(text):
    """Return True when a mark name, slot or file stem names a base color."""
    # Lowercase once so 'DiffuseMap' and 'diffusemap' behave the same.
    lowered = str(text or '').lower()
    return any(token in lowered for token in BASE_COLOR_TOKENS)


def _load_pixels(path):
    """Return (image, flat float pixels) for a 4-channel image, or (image, None)."""
    # Imported here so this module can be imported without Blender.
    import bpy
    import numpy

    # check_existing=False keeps the user's own loaded images untouched.
    image = bpy.data.images.load(str(path), check_existing=False)
    # Straight alpha keeps the colour bytes independent of the alpha value.
    image.alpha_mode = 'STRAIGHT'
    if min(image.size) <= 0 or image.channels != 4:
        return image, None
    pixels = numpy.empty(image.size[0] * image.size[1] * 4, dtype=numpy.float32)
    image.pixels.foreach_get(pixels)
    return image, pixels


def dominant_alpha(original_path):
    """Return the dominant non-zero shader-data alpha byte, or None.

    Zero alpha is excluded from the vote because unused UV background and
    cutout margins often cover more than half of the texture (measured on
    WWMI hair maps at 50-55% zero, with 85-93% of non-zero texels at 92).
    Textures whose non-zero pixels are opaque or carry a material share of
    opaque pixels return None so normal opacity/cutout maps stay untouched.
    """
    try:
        import bpy
        import numpy
    except ImportError:
        # Plain Python has no image decoder here; behave as "opaque".
        return None
    image = None
    try:
        image, pixels = _load_pixels(original_path)
        if pixels is None:
            return None
        # Count every alpha byte, then ignore alpha=0 background/cutout texels.
        alpha = numpy.clip(numpy.rint(pixels[3::4] * 255), 0, 255).astype(numpy.int64)
        counts = numpy.bincount(alpha, minlength=256)
        counts[0] = 0
        nonzero = int(counts.sum())
        if nonzero == 0:
            # An all-zero alpha map has no safe non-zero data value to apply.
            return None
        dominant = int(counts.argmax())
        if dominant >= OPAQUE_ALPHA:
            return None
        # Keep opaque-capable maps (standard diffuse or mixed alpha masks) intact.
        opaque_share = int(counts[OPAQUE_ALPHA:].sum()) / nonzero
        if opaque_share >= MAX_OPAQUE_SHARE:
            return None
        return dominant
    except RuntimeError:
        # Blender raises RuntimeError for files it cannot decode.
        return None
    finally:
        if image is not None:
            bpy.data.images.remove(image)


def restore_data_alpha(source, original_path, output_dir):
    """Return (image path, alpha byte) to convert instead of ``source``.

    When the captured texture's dominant alpha is not opaque, every opaque
    texel of the replacement receives that dominant value. Texels that are
    already translucent (for example regions copied from the original
    texture) keep their own alpha. The second value is None when the source
    is returned unchanged.
    """
    # DDS sources are copied byte-exactly elsewhere; never re-encode them here.
    suffix = os.path.splitext(str(source))[1].lower()
    if suffix not in RESTORABLE_SUFFIXES or not original_path:
        return str(source), None
    target_alpha = dominant_alpha(original_path)
    if target_alpha is None or target_alpha >= OPAQUE_ALPHA:
        return str(source), None

    import bpy
    import numpy

    image = None
    try:
        image, pixels = _load_pixels(source)
        if pixels is None:
            return str(source), None
        # Only opaque texels are rewritten; partial alpha is kept as authored.
        alpha = numpy.rint(pixels[3::4] * 255)
        opaque = alpha >= OPAQUE_ALPHA
        if not opaque.any():
            return str(source), None
        alpha_values = pixels[3::4]
        alpha_values[opaque] = target_alpha / 255.0
        pixels[3::4] = alpha_values
        image.pixels.foreach_set(pixels)
        # A content-derived name lets repeated exports reuse the same file.
        digest = hashlib.sha256()
        with open(source, 'rb') as handle:
            digest.update(handle.read())
        digest.update(str(target_alpha).encode('ascii'))
        os.makedirs(output_dir, exist_ok=True)
        target = os.path.join(output_dir, 'data_alpha_' + digest.hexdigest()[:16] + '.png')
        image.filepath_raw = target
        image.file_format = 'PNG'
        image.save()
        return target, target_alpha
    finally:
        if image is not None:
            bpy.data.images.remove(image)

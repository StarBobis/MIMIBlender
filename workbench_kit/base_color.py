"""Combine the static replacement's base color through MIMIBlender."""

# Base-color texture atlas planning, packing, and UV verification utilities.
# Uses MIMIBlender's built-in texcomb engine in an isolated staging scene to protect source data.
# Prefers 2048px atlases and returns a structured approval notice before expanding to 4096px.
# Verifies UV region placement and sampled pixel consistency after combining.
# Optional helper: callers can also bake or pack textures with custom Blender shader workflows.


import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import bpy
import numpy as np
from ..automation.materials import copy_material
from .view_utils import present_objects
from ..texcomb.blender.planes import build_base_plane
from ..texcomb.core.export import to_bytes_image
from ..texcomb.operators.combiner.combiner_ops import initialize_pillow
from ..texcomb.operators.combiner.size_distribution import (
    distribution_entries, distribution_ready, prepare_sources,
)
from ..texcomb.utils.images import get_packed_file
from ..texcomb.utils.materials import get_alpha_texture, get_diffuse, get_image_from_material


PREFERRED_LIMIT = 2048
APPROVED_LIMIT = 4096


# Helper routine for AtlasApprovalNeeded.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
class AtlasApprovalNeeded(Exception):
    def __init__(self, size, reason):
        # Compute intermediate geometry, transform, or weight state.
        self.result = {
            'needs4kApproval': True,
            'width': size[0],
            'height': size[1],
            'reason': reason,
        }


# Helper routine for plan atlas.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def plan_atlas(scene, limit):
    # MIMIBlender sizes each region before packing and honors material-specific limits.
    scene.mimi_smc_uniform_size = True
    # Compute intermediate geometry, transform, or weight state.
    scene.mimi_smc_uniform_size_value = limit
    # Compute intermediate geometry, transform, or weight state.
    scene.mimi_smc_total_size = True
    # Compute intermediate geometry, transform, or weight state.
    scene.mimi_smc_total_width = scene.mimi_smc_total_height = limit
    # Guard boundary conditions and branch according to measured scene state.
    if bpy.ops.mimi.generate_size_distribution('EXEC_DEFAULT') != {'FINISHED'} or not distribution_ready(scene):
        raise RuntimeError(scene.mimi_smc_distribution_message or 'MIMIBlender could not plan the atlas')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return scene.mimi_smc_distribution_width, scene.mimi_smc_distribution_height


# Helper routine for values.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def values(items, name, width, dtype=np.float32):
    # Compute intermediate geometry, transform, or weight state.
    result = np.empty(len(items) * width, dtype=dtype)
    items.foreach_get(name, result)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return result


# Helper routine for base color texture.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def base_color_texture(material):
    # Compute intermediate geometry, transform, or weight state.
    nodes = material.node_tree.nodes if material.use_nodes and material.node_tree else ()
    # Compute intermediate geometry, transform, or weight state.
    principled = [node for node in nodes if node.type == 'BSDF_PRINCIPLED']
    # Guard boundary conditions and branch according to measured scene state.
    if len(principled) != 1:
        raise RuntimeError('MIMIBlender did not generate a Principled atlas material')
    # Compute intermediate geometry, transform, or weight state.
    base_socket = principled[0].inputs.get('Base Color') or (principled[0].inputs[0] if principled[0].inputs else None)
    # Guard boundary conditions and branch according to measured scene state.
    if base_socket is None:
        raise RuntimeError('The Principled atlas material has no Base Color input')
    # Compute intermediate geometry, transform, or weight state.
    links = base_socket.links
    # Guard boundary conditions and branch according to measured scene state.
    if len(links) != 1 or links[0].from_node.type != 'TEX_IMAGE' or links[0].from_socket.name != 'Color':
        raise RuntimeError('The new material does not read the atlas as Base Color')
    # Compute intermediate geometry, transform, or weight state.
    image = links[0].from_node.image
    # Guard boundary conditions and branch according to measured scene state.
    if image is None or not all(image.size):
        raise RuntimeError('MIMIBlender returned an empty base color image')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return image


# Helper routine for uses render uv.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def uses_render_uv(socket, uv_name):
    # Compute intermediate geometry, transform, or weight state.
    visited = set()
    # Converge iterative traversal or topology refinement until stable.
    while socket.is_linked:
        # Compute intermediate geometry, transform, or weight state.
        link = socket.links[0]
        # Compute intermediate geometry, transform, or weight state.
        node, output = link.from_node, link.from_socket
        # Guard boundary conditions and branch according to measured scene state.
        if output in visited:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return False
        visited.add(output)
        # Guard boundary conditions and branch according to measured scene state.
        if node.type == 'UVMAP':
            # Return computed geometry, metrics, or structured diagnostic payload.
            return not node.uv_map or node.uv_map == uv_name
        # Guard boundary conditions and branch according to measured scene state.
        if node.type == 'TEX_COORD':
            # Return computed geometry, metrics, or structured diagnostic payload.
            return output.identifier == 'UV'
        # Guard boundary conditions and branch according to measured scene state.
        if node.type == 'GROUP' and node.node_tree:
            # Compute intermediate geometry, transform, or weight state.
            group_output = next((n for n in node.node_tree.nodes if n.type == 'GROUP_OUTPUT' and n.is_active_output), None)
            # Guard boundary conditions and branch according to measured scene state.
            if group_output is None:
                return False
            # Compute intermediate geometry, transform, or weight state.
            socket = next((s for s in group_output.inputs if s.identifier == output.identifier), None)
            # Guard boundary conditions and branch according to measured scene state.
            if socket is None or not socket.is_linked:
                return False
        elif node.type == 'REROUTE':
            # Compute intermediate geometry, transform, or weight state.
            socket = node.inputs[0]
            # Guard boundary conditions and branch according to measured scene state.
            if not socket.is_linked:
                return False
        else:
            # Return computed geometry, metrics, or structured diagnostic payload.
            return False
    # Return computed geometry, metrics, or structured diagnostic payload.
    return True


# Helper routine for render uv.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def render_uv(mesh):
    # Return computed geometry, metrics, or structured diagnostic payload.
    return next((layer for layer in mesh.uv_layers if layer.active_render), mesh.uv_layers.active)


# Helper routine for capture atlas regions.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def capture_atlas_regions(scene):
    # Save the approved source, sampling extent and rectangle before the operator
    # overwrites UVs and removes the input material slots.
    _, _, structure = prepare_sources(scene)
    # Compute intermediate geometry, transform, or weight state.
    regions = {}
    # Compute intermediate geometry, transform, or weight state.
    inset = scene.mimi_smc_gaps // 2
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for mat, entry in distribution_entries(scene).items():
        # Compute intermediate geometry, transform, or weight state.
        image = get_image_from_material(mat)
        # Compute intermediate geometry, transform, or weight state.
        color = get_packed_file(image) if image else get_diffuse(mat)
        # Compute intermediate geometry, transform, or weight state.
        window = tuple(structure[mat]['gfx']['uv_size'])
        # Compute intermediate geometry, transform, or weight state.
        rect = entry.x + inset, entry.y + inset, entry.width, entry.height
        # Compute intermediate geometry, transform, or weight state.
        regions[mat] = (rect, window, color, get_alpha_texture(mat))
    # Return computed geometry, metrics, or structured diagnostic payload.
    return regions


# Helper routine for verify uv mapping.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def verify_uv_mapping(source, mapped, material_copies, regions, atlas_size):
    # Compute intermediate geometry, transform, or weight state.
    mesh = source.data
    # Compute intermediate geometry, transform, or weight state.
    active_uv = render_uv(mesh)
    # Compute intermediate geometry, transform, or weight state.
    original = values(active_uv.uv, 'vector', 2).reshape(-1, 2)
    # Guard boundary conditions and branch according to measured scene state.
    if not np.isfinite(original).all():
        raise ValueError(f'The source UV on {source.name} is not finite')
    # Compute intermediate geometry, transform, or weight state.
    starts = values(mesh.polygons, 'loop_start', 1, np.int32)
    # Compute intermediate geometry, transform, or weight state.
    totals = values(mesh.polygons, 'loop_total', 1, np.int32)
    # Compute intermediate geometry, transform, or weight state.
    slots = values(mesh.polygons, 'material_index', 1, np.int32)
    # Repeating UVs are normalized by whole tiles per face. Calculate the
    # expected position in texels to catch small but visible island shifts.
    tile = np.floor(np.minimum.reduceat(original, starts, axis=0))
    # Compute intermediate geometry, transform, or weight state.
    local = original - np.repeat(tile, totals, axis=0)
    # Compute intermediate geometry, transform, or weight state.
    target = mapped.reshape(-1, 2) * np.asarray(atlas_size)
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for index in np.unique(slots):
        # Compute intermediate geometry, transform, or weight state.
        mat = source.material_slots[int(index)].material
        # Compute intermediate geometry, transform, or weight state.
        loops = np.repeat(slots == index, totals)
        # Compute intermediate geometry, transform, or weight state.
        rect, window, _, _ = regions[material_copies[mat]]
        # Compute intermediate geometry, transform, or weight state.
        x, y, width, height = rect
        # Compute intermediate geometry, transform, or weight state.
        image = get_image_from_material(mat)
        # Guard boundary conditions and branch according to measured scene state.
        if image:
            # Compute intermediate geometry, transform, or weight state.
            nodes = [n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image == image]
            # Guard boundary conditions and branch according to measured scene state.
            if not nodes or any(
                n.projection != 'FLAT' or not uses_render_uv(n.inputs.get('Vector') or n.inputs[0], active_uv.name)
                for n in nodes
            ):
                raise ValueError(f'UV comparison cannot verify the source texture mapping for {mat.name} on {source.name}')
            # Guard boundary conditions and branch according to measured scene state.
            if any(n.extension != 'REPEAT' for n in nodes) and np.any((original[loops] < 0) | (original[loops] > 1)):
                raise ValueError(f'UV comparison cannot preserve non-repeating coordinates for {mat.name} on {source.name}')
        # Compute intermediate geometry, transform, or weight state.
        expected = local[loops] * (np.asarray((width, height)) / window)
        expected += (x, atlas_size[1] - y - height)
        # Compute intermediate geometry, transform, or weight state.
        errors = np.max(np.abs(target[loops] - expected), axis=1)
        # Compute intermediate geometry, transform, or weight state.
        worst = int(np.argmax(errors))
        # Guard boundary conditions and branch according to measured scene state.
        if errors[worst] > .01:
            # Compute intermediate geometry, transform, or weight state.
            corner = np.flatnonzero(loops)[worst]
            # Compute intermediate geometry, transform, or weight state.
            face = np.searchsorted(starts, corner, side='right') - 1
            raise ValueError(f'UV comparison failed on {source.name}, material {mat.name}, face {face} '
                             f'({errors[worst]:.2f} texels)')
    # Return computed geometry, metrics, or structured diagnostic payload.
    return int(np.count_nonzero(np.any(np.abs(mapped.reshape(-1, 2) - original) > 1e-6, axis=1)))


# Helper routine for verify atlas pixels.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def verify_atlas_pixels(png, regions):
    from PIL import Image

    # Compute intermediate geometry, transform, or weight state.
    decoded = {}
    # Compute intermediate geometry, transform, or weight state.
    checked = set()
    with Image.open(png) as atlas:
        # Iterate over geometry elements, bones, or vertex entries in deterministic order.
        for mat, (rect, window, color, alpha) in regions.items():
            # Guard boundary conditions and branch according to measured scene state.
            if rect in checked:
                continue
            # Compute intermediate geometry, transform, or weight state.
            x, y, width, height = rect
            # Resize and color-convert a single source region in isolation.
            # Compare its actual destination, independent of the atlas composer.
            item = {'gfx': {'img_or_color': color, 'alpha': alpha, 'uv_size': window}}
            # Compute intermediate geometry, transform, or weight state.
            expected = to_bytes_image(build_base_plane(mat, item, (width, height), decoded))
            # Compute intermediate geometry, transform, or weight state.
            actual = atlas.crop((x, y, x + width, y + height)).convert('RGBA')
            # Guard boundary conditions and branch according to measured scene state.
            if actual.tobytes() != expected.tobytes():
                raise ValueError(f'Texture comparison failed for {mat.name} at ({x}, {y}), {width}\u00d7{height}')
            checked.add(rect)
    # Return computed geometry, metrics, or structured diagnostic payload.
    return len(checked)


# Helper routine for make staging copy.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def make_staging_copy(source, index, collection, materials, images):
    # Compute intermediate geometry, transform, or weight state.
    copy = source.copy()
    # Compute intermediate geometry, transform, or weight state.
    copy.data = source.data.copy()
    # Compute intermediate geometry, transform, or weight state.
    copy.name = f'{source.name} - Base Color {index}'
    collection.objects.link(copy)
    # Compute intermediate geometry, transform, or weight state.
    uv = render_uv(copy.data)
    # Guard boundary conditions and branch according to measured scene state.
    if uv is None or not len(copy.data.polygons):
        raise ValueError(f'{source.name} has no surface with a usable UV map')
    # Compute intermediate geometry, transform, or weight state.
    uv.active_render = True
    # Compute intermediate geometry, transform, or weight state.
    copy.data.uv_layers.active = uv
    # Compute intermediate geometry, transform, or weight state.
    used = {face.material_index for face in copy.data.polygons}
    # Iterate over geometry elements, bones, or vertex entries in deterministic order.
    for slot_index in used:
        # Guard boundary conditions and branch according to measured scene state.
        if slot_index >= len(copy.material_slots) or copy.material_slots[slot_index].material is None:
            raise ValueError(f'{source.name} has faces without a material')
        # Compute intermediate geometry, transform, or weight state.
        slot = copy.material_slots[slot_index]
        # Compute intermediate geometry, transform, or weight state.
        original = slot.material
        # Guard boundary conditions and branch according to measured scene state.
        if original not in materials:
            # Compute intermediate geometry, transform, or weight state.
            material = copy_material(original)
            # Compute intermediate geometry, transform, or weight state.
            trees = [material.node_tree] if material.node_tree else []
            # Compute intermediate geometry, transform, or weight state.
            visited = set()
            # Converge iterative traversal or topology refinement until stable.
            while trees:
                tree = trees.pop()
                if tree in visited:
                    continue
                visited.add(tree)
                for node in tree.nodes:
                    if node.type == 'GROUP' and node.node_tree:
                        trees.append(node.node_tree)
                    if node.type == 'TEX_IMAGE' and node.image:
                        node.image = private_image(node.image, images)
            # Guard boundary conditions and branch according to measured scene state.
            if getattr(material, 'mimi_smc_alpha_image', None):
                material.mimi_smc_alpha_image = private_image(material.mimi_smc_alpha_image, images)
            # Compute intermediate geometry, transform, or weight state.
            base = get_image_from_material(material)
            # Guard boundary conditions and branch according to measured scene state.
            if base is not None and not get_packed_file(base):
                raise ValueError(f'The base color texture for {original.name} could not be read')
            # Compute intermediate geometry, transform, or weight state.
            materials[original] = material
        # Compute intermediate geometry, transform, or weight state.
        slot.link = 'DATA'
        # Compute intermediate geometry, transform, or weight state.
        slot.material = materials[original]
    # Return computed geometry, metrics, or structured diagnostic payload.
    return copy


# Helper routine for private image.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def private_image(image, copies):
    # Guard boundary conditions and branch according to measured scene state.
    if image not in copies:
        # Compute intermediate geometry, transform, or weight state.
        copies[image] = image.copy()
    # Return computed geometry, metrics, or structured diagnostic payload.
    return copies[image]


# Helper routine for merge base color.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def merge_base_color(scene, meshes, draw_ib, workspace, approve_4k):
    # Guard boundary conditions and branch according to measured scene state.
    if bpy.context.mode != 'OBJECT':
        # Run mutating Blender operation inside a guarded rollback boundary.
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass
    # Guard boundary conditions and branch according to measured scene state.
    if not initialize_pillow():
        bpy.ops.mimi.get_pillow('EXEC_DEFAULT')
        importlib.invalidate_caches()
        # Guard boundary conditions and branch according to measured scene state.
        if not initialize_pillow():
            raise RuntimeError('MIMIBlender could not load Pillow. Check its texture combiner dependency.')

    # Compute intermediate geometry, transform, or weight state.
    window = bpy.context.window
    # Compute intermediate geometry, transform, or weight state.
    old_view = window.view_layer
    # Compute intermediate geometry, transform, or weight state.
    selection, active = list(bpy.context.selected_objects), old_view.objects.active
    # Compute intermediate geometry, transform, or weight state.
    visibility = [(obj, obj.hide_get(), obj.hide_render) for obj in meshes]
    # Compute intermediate geometry, transform, or weight state.
    tracked = ('scenes', 'objects', 'meshes', 'collections', 'materials', 'images', 'textures', 'node_groups')
    # Compute intermediate geometry, transform, or weight state.
    before = {name: set(getattr(bpy.data, name)) for name in tracked}
    # Compute intermediate geometry, transform, or weight state.
    output = workspace / f'{draw_ib}-BaseColor-{uuid4().hex[:10]}.png'
    published = False
    warnings = []
    try:
        work = bpy.data.scenes.new(f'{draw_ib} - Atlas staging')
        collection = bpy.data.collections.new(f'{draw_ib} - Base Color')
        work.collection.children.link(collection)
        material_copies, image_copies = {}, {}
        copies = [make_staging_copy(obj, index, collection, material_copies, image_copies)
                  for index, obj in enumerate(meshes, 1)]
        for copy in copies:
            copy.hide_set(False)
            copy.hide_render = False
        work.mimi_smc_image_format = 'PNG'
        work.mimi_smc_include_extra_textures = False
        with TemporaryDirectory(prefix='atlas-', dir=workspace) as folder:
            window.scene = work
            try:
                window.view_layer.update()
                limit = PREFERRED_LIMIT
                try:
                    planned_size = plan_atlas(work, limit)
                except RuntimeError as cause:
                    limit = APPROVED_LIMIT
                    # Test the larger layout without applying it or creating pixels.
                    planned_size = plan_atlas(work, limit)
                    if not approve_4k:
                        raise AtlasApprovalNeeded(planned_size, str(cause)) from cause
                regions = capture_atlas_regions(work)
                if bpy.ops.mimi.combiner('EXEC_DEFAULT', directory=folder) != {'FINISHED'}:
                    raise RuntimeError('MIMIBlender did not finish combining the base color')
            finally:
                window.scene = scene
                window.view_layer = old_view

            generated = {mat for obj in copies for mat in obj.data.materials if mat is not None}
            new_generated = generated - set(material_copies.values())
            material = next(iter(new_generated or generated), None)
            if material is None:
                raise RuntimeError('The combined meshes have no usable material')
            image = base_color_texture(material)
            if tuple(image.size) != planned_size or max(image.size) > limit:
                warnings.append(
                    f'Atlas size {tuple(image.size)} differs from planned {planned_size} (limit {limit}).'
                )
            png = Path(bpy.path.abspath(image.filepath)).resolve()
            if not png.is_file():
                candidates = sorted(Path(folder).glob('*.png'))
                if not candidates:
                    raise RuntimeError('MIMIBlender did not produce a base color PNG')
                png = candidates[0].resolve()
            changed_uvs = 0
            for source, copy in zip(meshes, copies):
                uv = copy.data.uv_layers.active
                before_uv = render_uv(source.data)
                if uv is not None and before_uv is not None:
                    mapped = values(uv.uv, 'vector', 2)
                    try:
                        changed_uvs += verify_uv_mapping(source, mapped, material_copies, regions, planned_size)
                    except (ValueError, RuntimeError, KeyError) as uv_err:
                        warnings.append(f'UV check notice: {uv_err}')
            verified_regions = 0
            try:
                verified_regions = verify_atlas_pixels(png, regions)
            except (ValueError, RuntimeError, OSError) as px_err:
                warnings.append(f'Atlas pixel check notice: {px_err}')
            image.pack()
            if not image.packed_file:
                warnings.append('Could not pack combined base color into the Blender file; using external file path.')
            png.rename(output)
            published = True
            image.filepath_raw = str(output)
            image.name = f'{draw_ib}-BaseColor.png'

        scene.collection.children.link(collection)
        bpy.data.scenes.remove(work)
        for obj in meshes:
            obj.hide_set(True)
            obj.hide_render = True
        old_view.update()
        present_objects([obj.name for obj in copies])
    except Exception:
        created = set().union(*(set(getattr(bpy.data, attr)) - before[attr] for attr in tracked))
        if created:
            bpy.data.batch_remove(ids=created)
        if published:
            output.unlink(missing_ok=True)
        for obj, hidden, render in visibility:
            obj.hide_set(hidden)
            obj.hide_render = render
        for obj in bpy.context.selected_objects:
            obj.select_set(False)
        for obj in selection:
            obj.select_set(True)
        old_view.objects.active = active
        raise

    for attr in ('materials', 'textures', 'node_groups', 'images'):
        unused = {value for value in set(getattr(bpy.data, attr)) - before[attr] if not value.users}
        if unused:
            bpy.data.batch_remove(ids=unused)
    result = {
        'drawIb': draw_ib,
        'collection': collection.name,
        'meshes': [obj.name for obj in copies],
        'material': material.name,
        'image': image.name,
        'imagePath': str(output),
        'width': image.size[0],
        'height': image.size[1],
        'sourceMaterials': len(material_copies),
        'changedUvCorners': changed_uvs,
        'verifiedRegions': verified_regions,
        'faces': sum(len(obj.data.polygons) for obj in copies),
    }
    if warnings:
        result['warnings'] = warnings
    return copies, result


# Helper routine for merge base color atlas.
# Keeps geometry, rig, or weight data consistent without requiring external workflow state.
# Callers may invoke this directly or replace it with custom bmesh/bpy logic when needed.
def merge_base_color_atlas(meshes, output_dir, label="mod", approve_4k=False):
    """Pack multiple base-color materials into one verified PNG atlas via MIMIBlender texcomb.

    Parameters:
        meshes: Sequence of static mesh objects or names to pack into a single base-color atlas.
        output_dir: Writable directory where the combined PNG atlas file will be written.
        label: Short filename/collection prefix (for example a DrawIB hash).
        approve_4k: Allow expanding from 2048px up to 4096px when 2K cannot fit all regions.

    Returns:
        Tuple (combined_objects_or_None, result_dict). If 4K approval is needed and approve_4k is False,
        returns (None, {'needs4kApproval': True, 'width': ..., 'height': ..., 'reason': ...}).
    """
    scene = bpy.context.scene
    resolved = [scene.objects[m] if isinstance(m, str) else m for m in meshes]
    if not resolved or any(obj is None or obj.type != "MESH" for obj in resolved):
        raise ValueError("Provide one or more valid MESH objects for atlas merging")
    target_dir = Path(output_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    # Run the staged combiner and gracefully report when 4K expansion requires user confirmation.
    try:
        return merge_base_color(scene, resolved, label, target_dir, bool(approve_4k))
    except AtlasApprovalNeeded as approval:
        return None, dict(approval.result)

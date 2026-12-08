"""Helpers for finding and removing material slots that no polygon uses.

Shared by the MMD cleanup sidebar panel and the texture combiner list so
both features agree on what an "unused material slot" is: a slot whose
index is never referenced by any polygon of the object's mesh.

Blender remaps polygon material indices when a slot is popped. Let it
perform that remap once so the remaining faces keep their materials.
"""

import bpy


def collect_used_slot_indices(obj):
    """Return the set of material slot indices referenced by any polygon.

    Args:
        obj: The mesh object to inspect.

    Returns:
        A set of integer slot indices. Empty for non-mesh objects.
    """
    # Non-mesh objects cannot own polygon material assignments at all.
    if obj is None or obj.type != 'MESH':
        return set()
    # A set comprehension keeps exactly one entry per referenced slot.
    return {polygon.material_index for polygon in obj.data.polygons}


def remove_unused_material_slots(obj):
    """Remove every material slot that no polygon of the mesh references.

    Slots are removed from the highest index downwards. Blender shifts
    polygon indices above the removed slot as part of each pop. Doing
    that again here can silently assign a face to a different material.

    Args:
        obj: The mesh object to clean up.

    Returns:
        The number of material slots that were removed.
    """
    # Guard against the same accidental misuse as the collector above.
    if obj is None or obj.type != 'MESH':
        return 0
    mesh = obj.data
    used_indices = collect_used_slot_indices(obj)
    original_count = len(mesh.materials)
    unused = [index for index in range(original_count) if index not in used_indices]
    if not unused:
        return 0

    # Polygon indices belong to the shared mesh, but OBJECT overrides belong
    # to each of its users. Blender's mesh-level pop does not move those.
    users = [obj] if mesh.users == 1 else [user for user in bpy.data.objects if user.data == mesh]
    retained = sorted(used_indices)
    bindings = {
        user: [(user.material_slots[index].link, user.material_slots[index].material) for index in retained]
        for user in users if any(slot.link == "OBJECT" for slot in user.material_slots)
    }
    # Walk from the last slot to the first so earlier removals never
    # disturb the indices of slots that have not been checked yet.
    for slot_index in reversed(unused):
        # The RNA pop updates polygon indices.
        mesh.materials.pop(index=slot_index)
    for user, original_slots in bindings.items():
        for current, (link, material) in zip(user.material_slots, original_slots):
            if current.link != link:
                current.link = link
            if link == "OBJECT" and current.material != material:
                current.material = material
    return len(unused)

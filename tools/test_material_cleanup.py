"""Run with Blender in background mode to check the native slot remap."""

from pathlib import Path
from runpy import run_path

import bpy


# Load this checkout without depending on whichever add-on version is installed.
source = Path(__file__).resolve().parents[1] / "utils/material_cleanup.py"
remove_unused_material_slots = run_path(str(source))["remove_unused_material_slots"]

mesh = bpy.data.meshes.new("Slot cleanup mesh")
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)], [], [(0, 1, 2), (1, 3, 2)])
obj = bpy.data.objects.new("Slot cleanup object", mesh)
bpy.context.scene.collection.objects.link(obj)
for name in ("unused first", "first", "unused middle", "last", "unused last"):
    mesh.materials.append(bpy.data.materials.new(name))
for face, index in zip(mesh.polygons, (1, 3)):
    face.material_index = index

# The active object can also override a material that shares the mesh's data.
obj.material_slots[3].link = "OBJECT"
obj.material_slots[3].material = bpy.data.materials.new("last override")
peer = bpy.data.objects.new("Shared mesh object", mesh)
bpy.context.scene.collection.objects.link(peer)
peer.material_slots[1].link = "OBJECT"
peer.material_slots[1].material = bpy.data.materials.new("first override")
expected = [obj.material_slots[face.material_index].material for face in mesh.polygons]
expected_peer = [peer.material_slots[face.material_index].material for face in mesh.polygons]
assert remove_unused_material_slots(obj) == 3
assert [face.material_index for face in mesh.polygons] == [0, 1]
assert [obj.material_slots[face.material_index].material for face in mesh.polygons] == expected
assert [peer.material_slots[face.material_index].material for face in mesh.polygons] == expected_peer
assert remove_unused_material_slots(obj) == 0
print("Material slot cleanup kept both face assignments.")

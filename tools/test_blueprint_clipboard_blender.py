"""Exercise the blueprint clipboard across independent Blender processes."""
import importlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import bpy


# Register the shipped add-on, including all preset-specific nodes and menus.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
addon.register()
groups = addon.blueprint_node_group
config = importlib.import_module(f"{ROOT.name}.common.global_config")
inspection = importlib.import_module(f"{ROOT.name}.automation.inspection")


def tree(name):
    return bpy.data.node_groups.new(name, groups.TREE_IDNAME)


def node_types():
    base = addon.blueprint_node_base.MIMINodeBase
    return sorted(cls.bl_idname for cls, kind in inspection.addon_classes()
                  if kind == "Node" and issubclass(cls, base))


def editor(graph):
    # A real editor space makes Blender run the same native clipboard as UI.
    area = bpy.context.screen.areas[0]
    area.type = "NODE_EDITOR"
    area.spaces.active.tree_type = groups.TREE_IDNAME
    area.spaces.active.node_tree = graph
    region = next(region for region in area.regions if region.type == "WINDOW")
    return bpy.context.temp_override(area=area, region=region)


def interface(graph):
    for direction, name in (("INPUT", "Model In"), ("OUTPUT", "Model Out")):
        graph.interface.new_socket(name=name, in_out=direction, socket_type="MIMISocketObject")
    return graph.nodes.new("NodeGroupInput"), graph.nodes.new("NodeGroupOutput")


def write_clipboard(directory):
    """Populate the native clipboard, then let the source process exit."""
    bpy.context.preferences.filepaths.temporary_directory = str(directory)
    config.GlobalConfig.logic_name = config.LogicName.WWMI
    graph = tree("Clipboard source")
    for idname in node_types():
        graph.nodes.new(idname).label = idname
    by_type = {node.bl_idname: node for node in graph.nodes}

    # A genuine nested group, with a separate interface and links inside it.
    child = tree("Clipboard nested group")
    group_input, group_output = interface(child)
    child.links.new(group_input.outputs[0], group_output.inputs[0])
    group = by_type[groups.GROUP_NODE_IDNAME]
    group.node_tree = child
    model_in, model_out = interface(graph)
    obj_list = by_type["MIMINode_Object_List"]
    obj_list.label = "Configured list"
    mesh = bpy.data.meshes.new("Clipboard fixture mesh")
    obj = bpy.data.objects.new("Clipboard fixture object", mesh)
    bpy.context.scene.collection.objects.link(obj)
    item = addon.blueprint_node_object_list._append_object_list_item(obj_list, obj.name)
    item.skip_draw = True
    graph.links.new(model_in.outputs[0], group.inputs[0])
    graph.links.new(group.outputs[0], model_out.inputs[0])
    output = by_type["MIMINode_Result_Output"]
    graph.links.new(obj_list.outputs[1], output.inputs[0]).is_muted = True

    # Exercise collection data, preset-specific scalar values and a nondefault
    # layout. Selecting only the outer frame must include both descendants.
    row = by_type["MIMINode_Hash_Texture_Global"].texture_hash_items.add()
    row.texture_hash = "1234abcd"
    row.file_path = "D:/clipboard-fixture/texture.dds"
    by_type["MIMINode_WWMI_Mod_Info"].mod_name = "Clipboard fixture"
    frame = graph.nodes.new("NodeFrame")
    inner = graph.nodes.new("NodeFrame")
    inner.parent = frame
    obj_list.parent = inner
    frame.location = (150, 225)
    inner.location = (30, -25)
    obj_list.location = (40, -65)
    graph.nodes.new("NodeReroute")
    unrelated = graph.nodes.new("MIMINode_Object_Info")
    unrelated.label = "Unselected"
    for node in graph.nodes:
        node.select = node not in {unrelated, inner, obj_list}
    with editor(graph):
        assert bpy.ops.mimi.copy_blueprint_nodes() == {"FINISHED"}
    assert not inner.select and not obj_list.select and not unrelated.select
    assert all(not any(key.startswith("_mimi_clipboard") for key in node.keys()) for node in graph.nodes)


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        # Keep Blender's file-backed clipboard out of the user's temp folder.
        scratch = ROOT / "tmp"
        scratch.mkdir(exist_ok=True)
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=scratch))
        self.directory = Path(directory)
        bpy.context.preferences.filepaths.temporary_directory = directory

    def test_all_nodes_across_processes(self):
        command = [
            bpy.app.binary_path, "-b", "--factory-startup", "--python-exit-code", "1",
            "--python", __file__, "--", "write", str(self.directory),
        ]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Traceback (most recent call last)", result.stdout + result.stderr)
        config.GlobalConfig.logic_name = config.LogicName.GIMI
        same_name = tree("Clipboard nested group")
        same_name.nodes.new("MIMINode_Result_Output")
        graph = tree("Clipboard destination")
        extra = graph.interface.new_socket(name="Destination port", in_out="INPUT",
                                           socket_type="MIMISocketObject")
        extra_id = extra.identifier
        existing = graph.nodes.new("MIMINode_Result_Output")
        existing.label = "Existing"
        with editor(graph):
            self.assertEqual(bpy.ops.mimi.paste_blueprint_nodes(), {"FINISHED"})
            copied = {node.bl_idname: node for node in graph.nodes if node != existing}
            self.assertEqual(set(copied), set(node_types()) | {
                "NodeFrame", "NodeReroute", "NodeGroupInput", "NodeGroupOutput",
            })
            self.assertEqual(len(graph.nodes), len(node_types()) + 6)
            extra, = (item for item in graph.interface.items_tree if item.name == "Destination port")
            self.assertEqual(extra.identifier, extra_id)
            self.assertEqual(existing.label, "Existing")
            self.assertEqual(len(graph.links), 3)
            group = copied[groups.GROUP_NODE_IDNAME]
            imported_group = group.node_tree
            self.assertNotEqual(imported_group, same_name)
            self.assertEqual(len(same_name.nodes), 1)
            self.assertEqual(len(group.node_tree.links), 1)
            self.assertEqual({(link.from_socket.name, link.to_socket.name)
                              for link in graph.links if not link.is_muted},
                             {("Model In", "Model In"), ("Model Out", "Model Out")})
            muted, = (link for link in graph.links if link.is_muted)
            obj_list = copied["MIMINode_Object_List"]
            self.assertEqual(muted.from_socket, obj_list.outputs[1])
            self.assertTrue(obj_list.object_items[0].skip_draw)
            self.assertEqual(obj_list.object_items[0].object_ref.name, "Clipboard fixture object")
            self.assertEqual(tuple(obj_list.location), (40, -65))
            self.assertEqual(tuple(obj_list.parent.location), (30, -25))
            self.assertEqual(tuple(obj_list.parent.parent.location), (150, 225))
            row = copied["MIMINode_Hash_Texture_Global"].texture_hash_items[0]
            self.assertEqual((row.texture_hash, row.file_path),
                             ("1234abcd", "D:/clipboard-fixture/texture.dds"))
            self.assertEqual(copied["MIMINode_WWMI_Mod_Info"].mod_name, "Clipboard fixture")
            self.assertTrue(all(not any(key.startswith("_mimi_clipboard") for key in node.keys())
                                for node in graph.nodes))

            # Repeat paste without making duplicate interface sockets.
            self.assertEqual(bpy.ops.mimi.paste_blueprint_nodes(), {"FINISHED"})
            self.assertEqual(len(graph.interface.items_tree), 3)
            self.assertEqual(len(graph.links), 6)
            self.assertEqual({node.node_tree for node in graph.nodes
                              if node.bl_idname == groups.GROUP_NODE_IDNAME}, {imported_group})

    def test_empty_clipboard_and_recursive_paste_preserve_destination(self):
        root = tree("Clipboard recursion")
        child = tree("Clipboard child")
        start, finish = interface(child)
        child.links.new(start.outputs[0], finish.inputs[0])
        child.nodes.active = start
        start.select = True
        finish.select = False
        with editor(child):
            self.assertEqual(bpy.ops.mimi.paste_blueprint_nodes(), {"CANCELLED"})

        # Copy a group and another node. A recursive paste must reject the
        # whole selection, including the otherwise compatible plain node.
        root.nodes.new("MIMINode_Object_Info").select = True
        group = root.nodes.new(groups.GROUP_NODE_IDNAME)
        group.node_tree = child
        group.select = True
        with editor(root):
            self.assertEqual(bpy.ops.mimi.copy_blueprint_nodes(), {"FINISHED"})
        with editor(child):
            self.assertEqual(bpy.ops.mimi.paste_blueprint_nodes(), {"CANCELLED"})
            self.assertEqual(list(child.nodes), [start, finish])
            self.assertEqual(len(child.links), 1)
            self.assertEqual(child.nodes.active, start)
            self.assertTrue(start.select)
            self.assertFalse(finish.select)
        # A rejected paste does not consume the clipboard.
        with editor(root):
            self.assertEqual(bpy.ops.mimi.paste_blueprint_nodes(), {"FINISHED"})
            self.assertEqual(len(root.nodes), 4)


if __name__ == "__main__":
    if "--" in sys.argv and sys.argv[sys.argv.index("--") + 1] == "write":
        write_clipboard(Path(sys.argv[-1]))
    else:
        result = unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(ClipboardTests))
        if not result.wasSuccessful():
            raise AssertionError("Blueprint clipboard regression failed")

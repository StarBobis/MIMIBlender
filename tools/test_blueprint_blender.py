"""Real Blender regression coverage for blueprint UI and graph operations.

Run with blender -b --factory-startup --python-exit-code 1 --python this_file.
The suite uses a disposable factory scene and never opens a user's blend file.
"""
import importlib
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
import tempfile

import bpy

# Load the checkout as an addon so RNA registration is exercised as shipped.
# Using the real entry point also exposes missing dependency registrations.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
addon = importlib.import_module(ROOT.name)
addon.register()
base = addon.blueprint_node_base
groups = addon.blueprint_node_group
lists = addon.blueprint_node_object_list


class _FakeLayout:
    """Minimal UILayout stand-in so node draw code can run without a window.

    Every attribute call returns another fake layout, which lets one test call
    ``draw_buttons`` on a real node and collect the texts it would show.
    """

    def __init__(self, calls=None):
        self.calls = calls if calls is not None else []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return _FakeLayout(self.calls)
        return call


class BlueprintTests(unittest.TestCase):
    def setUp(self):
        # Each case owns its trees; a failure must not contaminate later cases.
        self.tree = bpy.data.node_groups.new("audit", base.MIMIBlueprintTree.bl_idname)

    def tearDown(self):
        # Clear only this factory-process test data, never external files.
        for tree in list(bpy.data.node_groups):
            if tree.bl_idname == base.MIMIBlueprintTree.bl_idname:
                bpy.data.node_groups.remove(tree)

    def test_group_rna_properties(self):
        # Deferred Python annotations must not swallow Blender properties.
        node = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        self.assertIn("node_tree", node.bl_rna.properties)
        self.assertIn("group_name", bpy.ops.mimi.make_group.get_rna_type().properties)

    def test_global_hash_node_collection(self):
        # Global hash rows must work without sockets or an object traversal.
        node = self.tree.nodes.new("MIMINode_Hash_Texture_Global")
        self.assertEqual(len(node.inputs), 0)
        self.assertEqual(len(node.outputs), 0)
        item = node.texture_hash_items.add()
        item.texture_hash = "0123abcd"
        item.source_type = 'FILE'
        source_path = Path(tempfile.gettempdir()) / "mimi_global_hash_test.dds"
        source_path.write_bytes(b"test dds")
        item.file_path = str(source_path)

        result = bpy.ops.mimi.texture_row_select_file(
            node_name=node.name,
            tree_name=self.tree.name,
            row_key=item.texture_hash,
            filepath=str(source_path),
        )
        self.assertIn('FINISHED', result)
        source_ids = [entry[0] for entry in addon.blueprint_node_hash_texture._texture_hash_source_type_items(item, bpy.context)]
        self.assertIn('MARK', source_ids)

        mark_source_path = Path(tempfile.gettempdir()) / "mimi_global_mark_test.dds"
        mark_source_path.write_bytes(b"marked dds")
        mark_item = node.texture_hash_items.add()
        mark_identifier = "global_hash_fedc9876_94517393_0_DiffuseMap"
        old_loader = addon.blueprint_node_hash_texture._load_global_hash_mark_entries
        addon.blueprint_node_hash_texture._load_global_hash_mark_entries = lambda: [{
            "identifier": mark_identifier,
            "label": "DiffuseMap [94517393-0]",
            "name": "DiffuseMap",
            "submesh_name": "94517393-0",
            "hash": "fedc9876",
            "filename": "diffuse.dds",
            "source_path": str(mark_source_path),
        }]
        try:
            mark_item.source_type = 'MARK'
            mark_item.mark_name = mark_identifier
            self.assertEqual(mark_item.texture_hash, "fedc9876")
            self.assertEqual(mark_item.mark_source_file_path, str(mark_source_path))
        finally:
            addon.blueprint_node_hash_texture._load_global_hash_mark_entries = old_loader

        from MIMIBlender.model.blueprint_model import BluePrintModel
        rows = BluePrintModel._collect_global_hash_texture_bindings(self.tree)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["texture_hash"], "0123abcd")
        self.assertEqual(rows[0]["source_type"], "FILE")
        self.assertEqual(rows[0]["file_path"], bpy.path.abspath(str(source_path)))
        self.assertEqual(rows[1]["texture_hash"], "fedc9876")
        self.assertEqual(rows[1]["source_type"], "MARK")
        self.assertEqual(rows[1]["mark_source_file_path"], str(mark_source_path))
        source_path.unlink(missing_ok=True)
        mark_source_path.unlink(missing_ok=True)

    def test_wwmi_connected_hash_file_export(self):
        # Exercise the screenshot's real node chain and the WWMI constructor.
        # Only geometry assembly and workspace lookups are mocked: parsing,
        # binding resolution, INI sections and file copying stay real.
        from contextlib import ExitStack
        from types import SimpleNamespace
        from MIMIBlender.games.wwmi import model as wwmi
        from MIMIBlender.model.draw_call_model import DrawCallModel
        from MIMIBlender.common.m_ini_helper import M_IniHelper
        from MIMIBlender.common.m_ini_builder import M_IniBuilder
        from MIMIBlender.workspace.texture_metadata_helper import TextureMarkUpInfo

        # Byte-only file-copy fixtures intentionally do not exercise DDS
        # conversion; the exact-format suites own real texture headers.
        scratch = ROOT / 'tmp'
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory, ExitStack() as stack:
            stack.enter_context(patch('MIMIBlender.common.m_ini_helper._exact_format_enabled', return_value=False))
            root = Path(directory)
            source = root / 'Components-0 t=679ad2f5.dds'
            source.write_bytes(b'external replacement bytes')
            mark_source = root / 'light.dds'
            mark_source.write_bytes(b'marked light bytes')
            output = root / 'Textures'
            output.mkdir()
            target = output / '6077b727_DiffuseMap.dds'
            target.write_bytes(b'old generated texture')

            # Object List -> Group -> Hash Bind -> Group -> Generate Mod.
            objects = self.tree.nodes.new('MIMINode_Object_List')
            for name in ('mesh_a', 'mesh_b'):
                lists._append_object_list_item(objects, name)
            before = self.tree.nodes.new('MIMINode_Object_Group')
            bind = self.tree.nodes.new('MIMINode_Hash_Texture_Bind')
            after = self.tree.nodes.new('MIMINode_Object_Group')
            result = self.tree.nodes.new('MIMINode_Result_Output')
            for upstream, downstream in ((objects, before), (before, bind), (bind, after), (after, result)):
                self.tree.links.new(upstream.outputs[0], downstream.inputs[0])

            marks = []
            for name, texture_hash, slot in (('DiffuseMap', '6077b727', 'ps-t0'), ('LightMap', '10d9df5f', 'ps-t1')):
                mark = TextureMarkUpInfo()
                mark.mark_name, mark.mark_type, mark.mark_hash = name, 'Hash', texture_hash
                mark.mark_slot = slot
                mark.mark_filename = name + '.dds'
                marks.append(mark)
            # Stable enum items isolate discovery, not the actual RNA rows or
            # the blueprint collector that serializes the user's selection.
            stack.enter_context(patch.object(addon.blueprint_node_hash_texture, '_texture_hash_bind_mark_name_items', return_value=[
                ('DiffuseMap', 'DiffuseMap', ''), ('LightMap', 'LightMap', ''),
            ]))
            for name, texture_hash, source_type, slot in (
                ('DiffuseMap', '6077b727', 'FILE', 'ps-t0'),
                ('LightMap', '10d9df5f', 'MARK', 'ps-t1'),
            ):
                item = bind.texture_hash_items.add()
                item.mark_name = name
                item.texture_hash = texture_hash
                item.source_type = source_type
                # A refreshed row records the mark slot, which is what scopes
                # the replacement to the objects below instead of the hash.
                item.mark_source_slot = slot
                if source_type == 'FILE':
                    item.file_path = str(source)

            parser, _ = self.parser()
            parser.ordered_draw_obj_data_model_list = []
            submesh_name = 'LOD0.94517393-0'
            def emit(**kwargs):
                parser.ordered_draw_obj_data_model_list.append(DrawCallModel(
                    obj_name=kwargs['object_name'], submesh_name=submesh_name,
                ))
            parser._emit_object_source = emit
            parser.parse_current_node(result, [])
            self.assertEqual(len(parser.ordered_draw_obj_data_model_list), 2)
            self.assertTrue(all(len(draw.hash_texture_binding_list) == 2 for draw in parser.ordered_draw_obj_data_model_list))

            # WWMI owns a separate model and does not run DrawIBModel.__init__.
            # Mock expensive geometry while still calling WWMI.__post_init__.
            game_type = SimpleNamespace(GameTypeName='test', CategoryStrideDict={'Position': 12})
            # Keep an empty real mesh so newer geometry validation can run
            # without hiding the texture-resolution constructor under test.
            # Ownership exists even when this fixture has zero polygons.
            from MIMIBlender.utils.draw_range_utils import DrawRangeUtils
            mesh = bpy.data.meshes.new('wwmi_texture_test')
            self.addCleanup(bpy.data.meshes.remove, mesh)
            mesh.attributes.new(DrawRangeUtils.OWNER_ATTRIBUTE, 'INT', 'FACE')
            merged = bpy.data.objects.new('wwmi_texture_test', mesh)
            merged_name = merged.name
            self.addCleanup(lambda: bpy.data.objects.remove(bpy.data.objects[merged_name]) if merged_name in bpy.data.objects else None)
            stack.enter_context(patch.object(wwmi.MMTWorkSpace, 'get_drawib_aliasname_dict', return_value={}))
            stack.enter_context(patch.object(wwmi.MMTWorkSpace, 'check_and_get_submesh_json_path', return_value='test.json'))
            stack.enter_context(patch.object(wwmi.MMTWorkSpace, 'get_ordered_submesh_name_list_by_drawib', return_value=[submesh_name]))
            stack.enter_context(patch.object(wwmi, 'SubmeshJson', return_value=SimpleNamespace(JsonDict={})))
            stack.enter_context(patch.object(wwmi.D3D11GameType, 'from_submesh_json_dict', return_value=game_type))
            # This texture-only fixture has no vertices or bone metadata.
            # Offline bone conversion is covered by its dedicated mesh suite.
            stack.enter_context(patch.object(wwmi.MIMIGlobalProperties, 'import_merged_vgmap', return_value='MERGED'))
            stack.enter_context(patch.object(wwmi.WWMIInfoHelper, 'build_from_json_list', return_value=SimpleNamespace(shapekeys=SimpleNamespace(batches=[]))))
            stack.enter_context(patch.object(wwmi.DrawIBModelWWMI, 'build_merged_object', return_value=SimpleNamespace(object=merged, components=[])))
            stack.enter_context(patch.object(wwmi.TextureMetadataResolver, 'load_submesh_texture_markup_info_from_all_submeshes', return_value={submesh_name: marks}))
            # No vertex buffers are needed to test a texture export. Keep the
            # constructor running past resolution with a zero-sized Position
            # buffer, rather than bypassing the constructor under test.
            stack.enter_context(patch.object(wwmi.ObjBufferHelper, 'check_and_verify_attributes'))
            stack.enter_context(patch.object(wwmi.ExportUtils, 'build_obj_element_context', return_value=SimpleNamespace(obj=merged, mesh=mesh, original_elementname_data_dict={}, final_elementname_data_dict={})))
            stack.enter_context(patch.object(wwmi.ObjBufferHelper, 'convert_to_element_vertex_ndarray', return_value={}))
            stack.enter_context(patch.object(wwmi.ExportUtils, 'build_wwmi_obj_buffer_result', return_value=SimpleNamespace(category_buffer_dict={'Position': b''}, ib=[])))
            stack.enter_context(patch.object(M_IniHelper, '_get_slot_texture_source_path', return_value=str(mark_source)))
            # Explicit bindings must still work with automatic textures off.
            # Redirect all copy destinations into the disposable test folder;
            # this test must never overwrite a user's generated Mod textures.
            stack.enter_context(patch.object(wwmi.MIMIGlobalProperties, 'forbid_auto_texture_ini', return_value=True))
            stack.enter_context(patch.object(wwmi.GlobalConfig, 'path_generatemod_texture_folder', return_value=str(output)))
            model = wwmi.DrawIBModelWWMI(draw_ib='94517393', blueprint_model=parser)
            # Check both job generation and object identity: detached copies
            # would leave the INI writer looking at unresolved draw calls.
            self.assertEqual(len(model.object_texture_binding_file_list), 2)
            self.assertIs(model.submesh_model_list[0].drawcall_model_list[0], model.submesh_drawcall_groups[0][0])
            self.assertEqual(M_IniHelper._collect_hash_binding_managed_hashes({'94517393': model}), {'6077b727', '10d9df5f'})

            # A slot-bearing row binds inside the owning object's draw section,
            # so it never becomes a hash override that would also hit every
            # other object using the same texture.
            for draw_model in model.submesh_model_list[0].drawcall_model_list:
                self.assertEqual(len(draw_model.resolved_hash_texture_binding_list), 0)
                # Connected replacements now preserve and restore each slot.
                # Verify both resources and the restoration pairing, rather
                # than rejecting the backup lines added by this contract.
                lines = draw_model.resolved_texture_slot_lines
                self.assertEqual(len(lines), 4)
                expected_restores = []
                for slot in ('ps-t0', 'ps-t1'):
                    binding = next(line for line in lines if line.startswith(slot + ' = ResourceTex_'))
                    backup = next(line for line in lines if line.endswith(' = ref ' + slot))
                    self.assertLess(lines.index(backup), lines.index(binding))
                    expected_restores.append(slot + ' = ' + backup.split(' = ')[0])
                self.assertCountEqual(draw_model.resolved_texture_slot_restore_lines, expected_restores)

            builder = M_IniBuilder()
            M_IniHelper.add_object_texture_binding_resource_sections(builder, model)
            M_IniHelper.generate_hash_style_object_texture_ini(
                builder, {'94517393': model}, global_hash_texture_binding_list=[],
            )
            text = '\n'.join(line for section in builder.ini_section_list for line in section.SectionLineList)
            self.assertNotIn('[TextureOverride_Texture_', text)
            # The draw section carries the per-object bindings in the shared
            # emitter used by every game preset, before the drawindexed line.
            from MIMIBlender.common.m_ini_builder import M_IniSection, M_SectionType
            draw_section = M_IniSection(M_SectionType.TextureOverrideIB)
            M_IniHelper.append_drawindexed_with_slot_lines(
                section=draw_section,
                ordered_draw_obj_model_list=model.submesh_model_list[0].drawcall_model_list,
                slot_line_provider=lambda obj_model: [],
            )
            draw_text = '\n'.join(draw_section.SectionLineList)
            self.assertIn('ps-t0 = ResourceTex_', draw_text)
            self.assertLess(draw_text.index('ps-t0 = ResourceTex_'), draw_text.index('drawindexed'))

            M_IniHelper.move_object_texture_binding_files(model)
            # Object scoped copies use their own filename, so the global
            # replacement of the same hash can no longer be overwritten.
            object_target = output / '6077b727_DiffuseMap_94517393.dds'
            self.assertEqual(object_target.read_bytes(), source.read_bytes())
            self.assertEqual((output / '10d9df5f_LightMap_94517393.dds').read_bytes(), mark_source.read_bytes())
            # Re-export must refresh an existing generated file, not skip it.
            source.write_bytes(b'changed external bytes')
            M_IniHelper.move_object_texture_binding_files(model)
            self.assertEqual(object_target.read_bytes(), source.read_bytes())

            # With a global replacement for the same hash, one section carries
            # the global default and the object switch state overrides it.
            global_builder = M_IniBuilder()
            global_rows = [{
                'enabled': True, 'texture_hash': '6077b727', 'source_type': 'FILE',
                'file_path': str(source), 'mark_name': 'DiffuseMap', 'node_label': 'GlobalTest',
            }]
            switch_model = SimpleNamespace(submesh_model_list=[SimpleNamespace(drawcall_model_list=[
                SimpleNamespace(resolved_hash_texture_binding_list=[
                    {'texture_hash': '6077b727', 'condition_str': '$swapkey0 == 0', 'resource_name': 'ResourceObject'},
                ]),
            ])])
            M_IniHelper.generate_hash_style_global_texture_ini(
                global_builder, global_rows, drawib_drawibmodel_dict={'94517393': switch_model},
            )
            global_text = '\n'.join(line for section in global_builder.ini_section_list for line in section.SectionLineList)
            self.assertEqual(global_text.count('[TextureOverride_Texture_6077b727]'), 1)
            self.assertIn('this = ResourceHashGlobal_6077b727', global_text)
            self.assertIn('if $swapkey0 == 0', global_text)
            self.assertIn('  this = ResourceObject', global_text)

    def test_socket_draw_labels(self):
        # Socket circles are drawn by Blender, independently of this callback.
        # Record labels for linked and unlinked input/output sockets alike.
        node = self.tree.nodes.new("MIMINode_Object_List")
        labels = []

        class Layout:
            def label(self, **kwargs):
                labels.append(kwargs["text"])

        base.MIMISocketObject.draw(node.outputs[0], bpy.context, Layout(), node, "All")
        self.assertEqual(labels, ["All"])

    def test_clone_object_list(self):
        # Item collections and dynamic output sockets must survive grouping.
        node = self.tree.nodes.new("MIMINode_Object_List")
        lists._append_object_list_item(node, "body")
        lists._append_object_list_item(node, "hair")
        node.object_items[1].submesh_name = "hair_submesh"
        child = bpy.data.node_groups.new("child", self.tree.bl_idname)
        clone = groups._clone_node(node, child)
        self.assertEqual([item.object_name for item in clone.object_items], ["body", "hair"])
        self.assertEqual(clone.object_items[1].submesh_name, "hair_submesh")
        self.assertEqual([socket.name for socket in clone.outputs], ["All", "body", "hair"])

    def test_group_roundtrip(self):
        # Exercise the real node editor context, not a simulated graph.
        # The Object List exposes two independent boundary outputs.
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        area.spaces.active.tree_type = self.tree.bl_idname
        area.spaces.active.node_tree = self.tree
        source = self.tree.nodes.new("MIMINode_Object_List")
        lists._append_object_list_item(source, "body")
        lists._append_object_list_item(source, "hair")
        target = self.tree.nodes.new("MIMINode_SwitchKey")
        target.inputs.new("MIMISocketObject", "Status 1")
        self.tree.links.new(source.outputs[1], target.inputs[0])
        self.tree.links.new(source.outputs[2], target.inputs[1])
        target.select = False
        source.select = True
        with bpy.context.temp_override(area=area):
            group = groups.make_group_from_selection(bpy.context)
        self.assertEqual(len(group.outputs), 2)
        self.assertEqual(len(self.tree.links), 2)
        # Refreshing an unchanged interface must never disconnect the caller.
        groups.sync_group_node_sockets(group)
        self.assertEqual(len(self.tree.links), 2)
        groups.ungroup_node(self.tree, group)
        self.assertEqual(len(self.tree.links), 2)
        self.assertEqual([link.from_socket.name for link in self.tree.links], ["body", "hair"])

    def parser(self):
        # Keep real graph traversal; isolate external workspace file lookups.
        from MIMIBlender.model.blueprint_model import BluePrintModel
        model = BluePrintModel.__new__(BluePrintModel)
        model._group_instance_stack = []
        model._emit_object_source = lambda **kwargs: emitted.append(kwargs['object_name'])
        emitted = []
        return model, emitted

    def test_reroute_and_cycle_export(self):
        # Reroutes must pass data through, while a cycle gives a useful error.
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = 'mesh'
        reroute = self.tree.nodes.new('NodeReroute')
        self.tree.links.new(source.outputs[0], reroute.inputs[0])
        model, emitted = self.parser()
        model.parse_single_node(reroute, [])
        self.assertEqual(emitted, ['mesh'])
        first = self.tree.nodes.new('MIMINode_Object_Group')
        second = self.tree.nodes.new('MIMINode_Object_Group')
        self.tree.links.new(first.outputs[0], second.inputs[0])
        self.tree.links.new(second.outputs[0], first.inputs[0])
        with self.assertRaisesRegex(ValueError, 'cycle'):
            model.parse_single_node(first, [])
        self.assertFalse(model._active_parse_path)

    def test_group_export_ports_and_preview(self):
        # Two outputs from one child must remain separate at export/preview.
        from MIMIBlender.blueprint.blueprint_graph import iter_object_sources
        child = bpy.data.node_groups.new('child', self.tree.bl_idname)
        source = child.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, 'body')
        lists._append_object_list_item(source, 'hair')
        output = child.nodes.new('NodeGroupOutput')
        for index, name in enumerate(('body', 'hair')):
            child.interface.new_socket(name=name, in_out='OUTPUT', socket_type='MIMISocketObject')
            child.links.new(source.outputs[index + 1], output.inputs[index])
        group = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        group.node_tree = child
        target = self.tree.nodes.new('MIMINode_Object_Group')
        self.tree.links.new(group.outputs[1], target.inputs[0])
        model, emitted = self.parser()
        model.parse_single_node(target, [])
        self.assertEqual(emitted, ['hair'])
        self.assertEqual([row.object_name for row in iter_object_sources(target)], ['hair'])
        # Renaming and adding interfaces must preserve the existing caller wire.
        child.interface.items_tree[1].name = 'renamed'
        child.interface.new_socket(name='extra', in_out='OUTPUT', socket_type='MIMISocketObject')
        # Run the deferred custom-tree interface synchronization explicitly.
        groups._sync_group_interfaces()
        self.assertEqual(len(group.outputs), 3)
        self.assertEqual(len(self.tree.links), 1)
        self.assertEqual(self.tree.links[0].from_socket.name, 'renamed')

    def test_group_failure_rolls_back(self):
        # This used to dereference removed NodeLink structs and crash Blender.
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        area.spaces.active.tree_type = self.tree.bl_idname
        area.spaces.active.node_tree = self.tree
        source = self.tree.nodes.new('MIMINode_Object_Info')
        target = self.tree.nodes.new('MIMINode_SwitchKey')
        target.select = False
        self.tree.links.new(source.outputs[0], target.inputs[0])
        with bpy.context.temp_override(area=area):
            with patch.object(groups, '_clone_node', side_effect=RuntimeError('injected')):
                with self.assertRaisesRegex(RuntimeError, 'injected'):
                    groups.make_group_from_selection(bpy.context)
        self.assertEqual(len(self.tree.nodes), 2)
        self.assertEqual(len(self.tree.links), 1)
        self.assertTrue(source.select)

    def test_object_identity_after_rename(self):
        # Reusing the old name must not redirect an existing object reference.
        objects = addon.blueprint_node_obj
        mesh = bpy.data.objects.new('original', None)
        node = self.tree.nodes.new('MIMINode_Object_Info')
        node.object_name = mesh.name
        listed = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(listed, mesh.name)
        mesh.name = 'renamed'
        other = bpy.data.objects.new('original', None)
        self.assertEqual(objects.ObjectPersistentIdManager.resolve_node_target(node), mesh)
        lists._sync_item_socket_integrity(listed)
        self.assertEqual(listed.object_items[0].object_name, mesh.name)
        self.assertEqual(listed.outputs[1].name, mesh.name)
        bpy.data.objects.remove(mesh)
        bpy.data.objects.remove(other)

    def test_nested_group_passthrough(self):
        # Group Input inside a nested switch must resolve the outer caller.
        # The final ungroup also covers a child containing only a direct wire.
        def passthrough(name):
            tree = bpy.data.node_groups.new(name, self.tree.bl_idname)
            tree.interface.new_socket(name='in', in_out='INPUT', socket_type='MIMISocketObject')
            tree.interface.new_socket(name='out', in_out='OUTPUT', socket_type='MIMISocketObject')
            first, last = groups._make_group_input_output(tree)
            return tree, first, last
        inner, inner_in, inner_out = passthrough('inner')
        switch = inner.nodes.new('MIMINode_SwitchKey')
        inner.links.new(inner_in.outputs[0], switch.inputs[0])
        inner.links.new(switch.outputs[0], inner_out.inputs[0])
        outer, outer_in, outer_out = passthrough('outer')
        nested = outer.nodes.new(groups.GROUP_NODE_IDNAME)
        nested.node_tree = inner
        outer.links.new(outer_in.outputs[0], nested.inputs[0])
        outer.links.new(nested.outputs[0], outer_out.inputs[0])
        instance = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        instance.node_tree = outer
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = 'nested_mesh'
        self.tree.links.new(source.outputs[0], instance.inputs[0])
        model, emitted = self.parser()
        model.parse_single_node(instance, [], instance.outputs[0])
        self.assertEqual(emitted, ['nested_mesh'])
        self.assertFalse(model._group_instance_stack)
        # Replace the outer's internal group with a direct interface wire.
        outer.nodes.remove(nested)
        outer.links.new(outer_in.outputs[0], outer_out.inputs[0])
        target = self.tree.nodes.new('MIMINode_Object_Group')
        self.tree.links.new(instance.outputs[0], target.inputs[0])
        groups.ungroup_node(self.tree, instance)
        self.assertEqual(len(self.tree.links), 1)
        self.assertEqual(self.tree.links[0].from_node, source)

    def test_shape_refresh_owns_output(self):
        # Refresh must affect its own output and include Object List meshes.
        mesh = bpy.data.meshes.new('shape_mesh')
        obj = bpy.data.objects.new('shape_object', mesh)
        bpy.context.scene.collection.objects.link(obj)
        obj.shape_key_add(name='Basis')
        obj.shape_key_add(name='Smile')
        source = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, obj.name)
        first = self.tree.nodes.new('MIMINode_Result_Output')
        second = self.tree.nodes.new('MIMINode_Result_Output')
        first.shapekey_items.add().shapekey_name = 'keep'
        self.tree.links.new(source.outputs[0], second.inputs[0])
        result = bpy.ops.mimi.refresh_shapekey_list(tree_name=self.tree.name, node_name=second.name)
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in second.shapekey_items], ['Smile'])
        self.assertEqual(first.shapekey_items[0].shapekey_name, 'keep')
        bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.meshes.remove(mesh)

    def _shape_object(self, name, shape_name):
        # Register cleanup immediately so failed assertions cannot leak meshes.
        # These objects exist only in the isolated factory-startup process.
        mesh = bpy.data.meshes.new(name + '_mesh')
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        self.addCleanup(bpy.data.meshes.remove, mesh)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)
        obj.shape_key_add(name='Basis')
        obj.shape_key_add(name=shape_name)
        return obj

    def _refresh_shapes(self, output):
        # Explicit target names reproduce the actual button, not active selection.
        return bpy.ops.mimi.refresh_shapekey_list(tree_name=self.tree.name, node_name=output.name)

    def test_shape_refresh_switch_and_intermediates(self):
        # Exercise every switch state through the screenshot's composition chain.
        # Also include reroute and texture nodes, which must remain transparent.
        output = self.tree.nodes.new('MIMINode_Result_Output')
        final = self.tree.nodes.new('MIMINode_Object_Group')
        switch = self.tree.nodes.new('MIMINode_SwitchKey')
        self.tree.links.new(final.outputs[0], output.inputs[0])
        self.tree.links.new(switch.outputs[0], final.inputs[0])
        for index, name in enumerate(('Smile', 'Blink', 'Smile')):
            obj = self._shape_object('state_' + str(index), name)
            source = self.tree.nodes.new('MIMINode_Object_Info')
            source.object_name = obj.name
            branch = self.tree.nodes.new('MIMINode_Object_Group')
            texture = self.tree.nodes.new('MIMINode_Texture_Bind')
            reroute = self.tree.nodes.new('NodeReroute')
            if index:
                switch.inputs.new('MIMISocketObject', 'Status ' + str(index))
            self.tree.links.new(source.outputs[0], branch.inputs[0])
            self.tree.links.new(branch.outputs[0], texture.inputs[0])
            self.tree.links.new(texture.outputs[0], reroute.inputs[0])
            self.tree.links.new(reroute.outputs[0], switch.inputs[index])
        # A repeated shape name represents one shared hotkey, not a missing row.
        # Retain the user's enabled flag, key and remark across refreshes.
        saved = output.shapekey_items.add()
        saved.shapekey_name, saved.key, saved.comment = 'Smile', 'F6', 'face'
        saved.enabled = True
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Smile', 'Blink'])
        self.assertEqual(output.shapekey_items[0].key, 'F6')
        self.assertEqual(output.shapekey_items[0].comment, 'face')
        self.assertTrue(output.shapekey_items[0].enabled)

    def test_shape_refresh_nested_group_input(self):
        # Resolve a caller's object through two Group Input instance contexts.
        # Switch states inside the nested group must not lose the caller wire.
        inner = bpy.data.node_groups.new('shape_inner', self.tree.bl_idname)
        outer = bpy.data.node_groups.new('shape_outer', self.tree.bl_idname)
        for tree in (inner, outer):
            tree.interface.new_socket(name='in', in_out='INPUT', socket_type='MIMISocketObject')
            tree.interface.new_socket(name='out', in_out='OUTPUT', socket_type='MIMISocketObject')
        inner_in, inner_out = groups._make_group_input_output(inner)
        switch = inner.nodes.new('MIMINode_SwitchKey')
        inner.links.new(inner_in.outputs[0], switch.inputs[0])
        inner.links.new(switch.outputs[0], inner_out.inputs[0])
        outer_in, outer_out = groups._make_group_input_output(outer)
        nested = outer.nodes.new(groups.GROUP_NODE_IDNAME)
        nested.node_tree = inner
        outer.links.new(outer_in.outputs[0], nested.inputs[0])
        outer.links.new(nested.outputs[0], outer_out.inputs[0])
        instance = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        instance.node_tree = outer
        obj = self._shape_object('nested_shape', 'Nested')
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = obj.name
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(source.outputs[0], instance.inputs[0])
        self.tree.links.new(instance.outputs[0], output.inputs[0])
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Nested'])

    def test_shape_refresh_list_port_and_renamed_reference(self):
        # A per-row output must read only that row, even after object renaming.
        # A new object taking the old name must not hijack the pointer reference.
        first = self._shape_object('shape_first', 'First')
        second = self._shape_object('shape_second', 'Second')
        source = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, first.name)
        lists._append_object_list_item(source, second.name)
        old_name = second.name
        second.name = 'shape_renamed'
        self._shape_object(old_name, 'Wrong')
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(source.outputs[2], output.inputs[0])
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Second'])

    def test_shape_refresh_custom_group_output_ports(self):
        # A group's unconnected output is deliberately outside this Mod's scope.
        # Verify switching the connected output refreshes the exact object subset.
        child = bpy.data.node_groups.new('shape_ports', self.tree.bl_idname)
        child_out = child.nodes.new('NodeGroupOutput')
        for index, shape in enumerate(('Body', 'Hair')):
            obj = self._shape_object('port_' + str(index), shape)
            source = child.nodes.new('MIMINode_Object_Info')
            source.object_name = obj.name
            child.interface.new_socket(name=shape, in_out='OUTPUT', socket_type='MIMISocketObject')
            child.links.new(source.outputs[0], child_out.inputs[index])
        instance = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        instance.node_tree = child
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(instance.outputs[1], output.inputs[0])
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Hair'])

    def test_shape_refresh_muting_and_missing_objects(self):
        # Missing object nodes contribute nothing, but cannot hide valid siblings.
        # Shape-key mute is not node mute: refresh still lists muted shape keys.
        obj = self._shape_object('visible_shape', 'Visible')
        obj.data.shape_keys.key_blocks['Visible'].mute = True
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = obj.name
        missing = self.tree.nodes.new('MIMINode_Object_Info')
        missing.object_name = 'nonexistent_shape_object'
        group = self.tree.nodes.new('MIMINode_Object_Group')
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(source.outputs[0], group.inputs[0])
        self.tree.links.new(missing.outputs[0], group.inputs[1])
        self.tree.links.new(group.outputs[0], output.inputs[0])
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Visible'])
        # The export parser also treats muted blueprint nodes as disabled paths.
        # Restoring the middle node must immediately restore the scanned list.
        group.mute = True
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual(len(output.shapekey_items), 0)
        group.mute = False
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Visible'])

    def test_shape_refresh_object_uuid_after_rename(self):
        # Unlike Object List pointers, Object Info follows the persistent UUID.
        # Reusing the old object's name must not redirect shape-key detection.
        obj = self._shape_object('uuid_shape', 'Original')
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = obj.name
        old_name = obj.name
        obj.name = 'uuid_shape_renamed'
        self._shape_object(old_name, 'Replacement')
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(source.outputs[0], output.inputs[0])
        self.assertEqual(self._refresh_shapes(output), {'FINISHED'})
        self.assertEqual([item.shapekey_name for item in output.shapekey_items], ['Original'])

    def test_shape_refresh_cycle_keeps_settings(self):
        # A real wire cycle previously disappeared silently from the refresh.
        # Even a valid sibling must not turn an invalid scan into partial success.
        output = self.tree.nodes.new('MIMINode_Result_Output')
        first = self.tree.nodes.new('MIMINode_Object_Group')
        second = self.tree.nodes.new('MIMINode_Object_Group')
        self.tree.links.new(first.outputs[0], second.inputs[0])
        self.tree.links.new(second.outputs[0], first.inputs[0])
        self.tree.links.new(second.outputs[0], output.inputs[0])
        saved = output.shapekey_items.add()
        saved.shapekey_name, saved.key = 'Saved', 'F9'
        self.assertEqual(self._refresh_shapes(output), {'CANCELLED'})
        self.assertEqual(output.shapekey_items[0].shapekey_name, 'Saved')
        self.assertEqual(output.shapekey_items[0].key, 'F9')

    def test_shape_refresh_orphan_port_keeps_settings(self):
        # Object-list port/row mismatches are also errors in the export parser.
        # Refresh must report the mismatch rather than erase all saved hotkeys.
        source = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, 'missing')
        orphan = source.outputs.new('MIMISocketObject', 'orphan')
        output = self.tree.nodes.new('MIMINode_Result_Output')
        self.tree.links.new(orphan, output.inputs[0])
        output.shapekey_items.add().shapekey_name = 'Saved'
        self.assertEqual(self._refresh_shapes(output), {'CANCELLED'})
        self.assertEqual(output.shapekey_items[0].shapekey_name, 'Saved')

    def test_shape_refresh_failure_keeps_settings(self):
        # A broken upstream traversal must not erase the previously saved list.
        # Simulate a late error, after one valid object has already been scanned.
        from MIMIBlender.blueprint import blueprint_graph
        obj = self._shape_object('partial_shape', 'Partial')
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = obj.name
        output = self.tree.nodes.new('MIMINode_Result_Output')
        saved = output.shapekey_items.add()
        saved.shapekey_name, saved.key, saved.comment = 'Saved', 'F8', 'keep'
        saved.enabled = True
        def broken_sources(root, strict=False):
            # Yield first to expose partially overwritten collections as well.
            yield source
            raise ValueError('injected traversal failure')
        with patch.object(blueprint_graph, 'iter_object_sources', broken_sources):
            self.assertEqual(self._refresh_shapes(output), {'CANCELLED'})
        self.assertEqual(len(output.shapekey_items), 1)
        self.assertEqual(output.shapekey_items[0].shapekey_name, 'Saved')
        self.assertEqual(output.shapekey_items[0].key, 'F8')
        self.assertEqual(output.shapekey_items[0].comment, 'keep')
        self.assertTrue(output.shapekey_items[0].enabled)

    def test_group_output_batch_connect(self):
        # A pass-through group can connect to the input-only Generate Mod node.
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        area.spaces.active.tree_type = self.tree.bl_idname
        area.spaces.active.node_tree = self.tree
        source = self.tree.nodes.new('MIMINode_Object_Group')
        target = self.tree.nodes.new('MIMINode_Result_Output')
        with bpy.context.temp_override(area=area):
            result = bpy.ops.mimi.batch_connect_nodes()
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(len(self.tree.links), 1)
        self.assertEqual(self.tree.links[0].from_node, source)
        self.assertEqual(self.tree.links[0].to_node, target)

    def test_save_load_collections_and_ports(self):
        # Library roundtrip exercises Blender serialization without replacing
        # the running test's context or loading any user-owned blend file.
        source = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, 'first')
        lists._append_object_list_item(source, 'second')
        target = self.tree.nodes.new('MIMINode_SwitchKey')
        self.tree.links.new(source.outputs[2], target.inputs[0])
        with tempfile.TemporaryDirectory() as directory:
            filepath = str(Path(directory) / 'blueprint.blend')
            bpy.data.libraries.write(filepath, {self.tree})
            with bpy.data.libraries.load(filepath) as (saved, loaded):
                loaded.node_groups = saved.node_groups
            restored = loaded.node_groups[0]
        lists._sync_item_socket_integrity(restored.nodes[source.name])
        self.assertEqual(len(restored.links), 1)
        self.assertEqual(restored.links[0].from_socket.name, 'second')
        self.assertEqual(len(restored.nodes[source.name].object_items), 2)

    def test_clone_all_node_types(self):
        # Every registered node should be groupable without losing its ports.
        # This includes collection-backed shape and texture settings.
        child = bpy.data.node_groups.new('clones', self.tree.bl_idname)
        # Preset-specific nodes are deliberately unavailable in other games.
        # Clone the currently offered types; WWMI metadata has its own fixture.
        node_types = [cls.bl_idname for cls in base.MIMINodeBase.__subclasses__() if cls.poll(self.tree)] + ['NodeReroute', 'NodeFrame']
        for node_type in node_types:
            with self.subTest(node=node_type):
                node = self.tree.nodes.new(node_type)
                clone = groups._clone_node(node, child)
                self.assertEqual(len(node.inputs), len(clone.inputs))
                self.assertEqual(len(node.outputs), len(clone.outputs))

    def test_dynamic_target_group_roundtrip(self):
        # Removing all incoming wires can delete a Group node's empty sockets.
        # Both transformations must keep every target port alive until rewired.
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        area.spaces.active.tree_type = self.tree.bl_idname
        area.spaces.active.node_tree = self.tree
        source = self.tree.nodes.new('MIMINode_Object_List')
        for name in ('body', 'hair', 'clothes'):
            lists._append_object_list_item(source, name)
        target = self.tree.nodes.new('MIMINode_Object_Group')
        for socket in list(source.outputs)[1:]:
            self.tree.links.new(socket, target.inputs[-1])
        target.select = False
        with bpy.context.temp_override(area=area):
            group = groups.make_group_from_selection(bpy.context)
        self.assertEqual(len(self.tree.links), 3)
        group.location.x += 100
        groups.ungroup_node(self.tree, group)
        self.assertEqual(len(self.tree.links), 3)
        self.assertEqual([link.from_socket.name for link in self.tree.links], ['body', 'hair', 'clothes'])
        clone = self.tree.links[0].from_node
        self.assertAlmostEqual(clone.location.x, 100)

    def test_exit_group_without_runtime_stack(self):
        # A restored Blender path must not trap the user inside a group.
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        space = area.spaces.active
        space.tree_type = self.tree.bl_idname
        space.node_tree = self.tree
        child = bpy.data.node_groups.new('child', self.tree.bl_idname)
        group = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        group.node_tree = child
        groups._enter_group(space, group)
        groups._navigation_state.clear()
        groups._exit_group(space)
        self.assertEqual(len(space.path), 1)
        self.assertEqual(space.edit_tree, self.tree)

    def test_stale_explicit_tree_is_not_retargeted(self):
        # Stale buttons must cancel rather than delete/edit another blueprint.
        helper = addon.blueprint_node_obj.BlueprintExportHelper
        self.tree.use_fake_user = True
        helper.set_runtime_blueprint_tree(self.tree)
        self.assertIsNone(helper.get_selected_blueprint_tree('deleted_tree', bpy.context))
        node = self.tree.nodes.new('MIMINode_Object_List')
        area = bpy.context.screen.areas[0]
        area.type = 'NODE_EDITOR'
        area.spaces.active.tree_type = self.tree.bl_idname
        area.spaces.active.node_tree = self.tree
        with bpy.context.temp_override(area=area):
            result = bpy.ops.mimi.objlist_add_item(tree_name='deleted_tree', node_name=node.name)
        self.assertEqual(result, {'CANCELLED'})
        self.assertFalse(node.object_items)

    def test_reused_group_instances_are_not_cycles(self):
        # Serial instances share child RNA addresses but represent a valid DAG.
        from MIMIBlender.blueprint.blueprint_graph import iter_object_sources
        child = bpy.data.node_groups.new('shared', self.tree.bl_idname)
        child.interface.new_socket(name='in', in_out='INPUT', socket_type='MIMISocketObject')
        child.interface.new_socket(name='out', in_out='OUTPUT', socket_type='MIMISocketObject')
        first, last = groups._make_group_input_output(child)
        switch = child.nodes.new('MIMINode_SwitchKey')
        child.links.new(first.outputs[0], switch.inputs[0])
        child.links.new(switch.outputs[0], last.inputs[0])
        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = 'shared_mesh'
        instances = [self.tree.nodes.new(groups.GROUP_NODE_IDNAME) for _ in range(2)]
        for instance in instances:
            instance.node_tree = child
        self.tree.links.new(source.outputs[0], instances[0].inputs[0])
        self.tree.links.new(instances[0].outputs[0], instances[1].inputs[0])
        model, emitted = self.parser()
        model.parse_single_node(instances[1], [], instances[1].outputs[0])
        self.assertEqual(emitted, ['shared_mesh'])
        self.assertEqual([row.object_name for row in iter_object_sources(instances[1])], ['shared_mesh'])

    def test_texture_settings_survive_group_clone(self):
        # PropertyGroup rows, enum selections and row flags are user data.
        # Copy them without needing external workspace marks or image files.
        source = self.tree.nodes.new('MIMINode_Texture_Bind')
        item = source.texture_slot_items.add()
        item.source_type = 'RESOURCE'
        item.resource_name = 'ResourceBody'
        item.slot = 'ps-t2'
        item.enabled = False
        item.restore_after_draw = True
        child = bpy.data.node_groups.new('child', self.tree.bl_idname)
        clone = groups._clone_node(source, child)
        copied = clone.texture_slot_items[0]
        self.assertEqual(copied.source_type, 'RESOURCE')
        self.assertEqual(copied.resource_name, 'ResourceBody')
        self.assertEqual(copied.slot, 'ps-t2')
        self.assertFalse(copied.enabled)
        self.assertTrue(copied.restore_after_draw)

    def test_mark_row_image_and_switch_state(self):
        # A marked row can own an image, which is what lets two objects of one
        # Submesh bind two pictures on the same slot. The image survives a
        # group clone and the node shows the generated per-object file name.
        from MIMIBlender.blueprint import blueprint_node_texture

        info = self.tree.nodes.new('MIMINode_Object_Info')
        info.object_name = '94517393-0.Hair_A'
        info.submesh_name = '94517393-0'
        bind = self.tree.nodes.new('MIMINode_Texture_Bind')
        self.tree.links.new(info.outputs[0], bind.inputs[0])
        image = Path(tempfile.gettempdir()) / "mimi_mark_replacement.dds"
        image.write_bytes(b"mark replacement bytes")
        try:
            item = bind.texture_slot_items.add()
            item.source_type = 'MARK'
            item.slot = 'ps-t3'
            item.mark_file_path = str(image)
            # The list label reveals that this row owns an image.
            self.assertIn('mimi_mark_replacement.dds', item.name)

            generated, suffix, _certain, can_rename, _reason = (
                blueprint_node_texture._slot_row_output_name(bind, item)
            )
            self.assertTrue(generated.startswith('ResourceTex_94517393_'), generated)
            self.assertTrue(generated.endswith(suffix))
            self.assertTrue(can_rename)
            # Drawing the row must not need a workspace mark; the image alone
            # already decides the name.
            layout = _FakeLayout()
            bind.draw_buttons(bpy.context, layout)
            texts = "".join(kwargs.get("text", "") for name, _args, kwargs in layout.calls if name == "label")
            self.assertIn(generated, texts)
            self.assertIn('Not inside a key switch', texts)

            # A group clone keeps the per-object image.
            child = bpy.data.node_groups.new('child_mark', self.tree.bl_idname)
            copied = groups._clone_node(bind, child).texture_slot_items[0]
            self.assertEqual(copied.mark_file_path, str(image))
        finally:
            image.unlink(missing_ok=True)

        # Wiring the node into one state of a Switch Key is reported in the
        # node, so the effect of the key is visible without opening the INI.
        switch = self.tree.nodes.new('MIMINode_SwitchKey')
        switch.key_name = '6'
        switch.key_alias = 'COLOR'
        switch.inputs.new('MIMISocketObject', 'Status 1')
        # A reroute between the binding and the switch is transparent.
        reroute = self.tree.nodes.new('NodeReroute')
        self.tree.links.new(bind.outputs[0], reroute.inputs[0])
        self.tree.links.new(reroute.outputs[0], switch.inputs[1])
        self.assertEqual(
            blueprint_node_texture.downstream_switch_state(bind), ('6', 'COLOR', 1, 2)
        )
        switch_layout = _FakeLayout()
        bind.draw_buttons(bpy.context, switch_layout)
        switch_text = "".join(
            kwargs.get("text", "") for name, _args, kwargs in switch_layout.calls if name == "label"
        )
        self.assertIn('state 2 of 2', switch_text)
        self.assertIn('$color', switch_text)

    def test_generated_texture_names_and_alias_draw(self):
        # Every texture replacement node shows the generated file name and an
        # alias field; draw both states so a bad RNA field cannot break the
        # node editor. The name itself must match the exporter's naming rules.
        from MIMIBlender.blueprint import blueprint_node_texture, blueprint_node_hash_texture
        from MIMIBlender.blueprint import texture_output_widgets

        info = self.tree.nodes.new('MIMINode_Object_Info')
        info.object_name = '94517393-0.Hair_A'
        info.submesh_name = '94517393-0'
        bind = self.tree.nodes.new('MIMINode_Texture_Bind')
        self.tree.links.new(info.outputs[0], bind.inputs[0])
        source = Path(tempfile.gettempdir()) / "mimi_alias_ui.png"
        source.write_bytes(b"alias ui test bytes")
        try:
            item = bind.texture_slot_items.add()
            item.source_type = 'FILE'
            item.slot = 'ps-t0'
            item.file_path = str(source)

            generated, suffix, _certain, can_rename, _reason = (
                blueprint_node_texture._slot_row_output_name(bind, item)
            )
            # The generated name contains the DrawIB and the object name. The
            # suffix follows the source image or the format conversion, so the
            # test asserts the shared rule instead of one environment default.
            self.assertEqual(generated, 'ResourceTex_94517393_94517393_0_Hair_A_ps_t0' + suffix)
            self.assertIn(suffix, ('.png', '.dds'))
            self.assertTrue(can_rename)

            layout = _FakeLayout()
            bind.draw_buttons(bpy.context, layout)
            self.assertIn(generated, "".join(
                kwargs.get("text", "") for name, _args, kwargs in layout.calls if name == "label"
            ))

            # The alias replaces the whole stem and keeps the real suffix.
            item.output_name = 'MyHair'
            renamed = texture_output_widgets.alias_preview(item, suffix)
            self.assertEqual(renamed, 'MyHair' + suffix)
            alias_layout = _FakeLayout()
            bind.draw_buttons(bpy.context, alias_layout)
            self.assertIn(renamed, "".join(
                kwargs.get("text", "") for name, _args, kwargs in alias_layout.calls if name == "label"
            ))

            # Global Hash Texture Replacement names one file per hash; the suffix again
            # follows whether the replacement has to be converted.
            global_hash = self.tree.nodes.new('MIMINode_Hash_Texture_Global')
            hash_item = global_hash.texture_hash_items.add()
            hash_item.texture_hash = '6077b727'
            hash_item.global_detected = True
            hash_item.mark_source_name = 'DiffuseMap'
            hash_item.mark_source_slot = 'ps-t0'
            hash_item.file_path = str(source)
            hash_name, hash_suffix, _hash_certain = blueprint_node_hash_texture._hash_row_output_name(
                global_hash, hash_item
            )
            self.assertEqual(hash_name, '6077b727_DiffuseMap' + hash_suffix)
            self.assertIn(hash_suffix, ('.png', '.dds'))
            global_hash.draw_buttons(bpy.context, _FakeLayout())

            # Global Slot Texture Replacement shows the DrawIB and a placeholder row
            # index, because the index is decided by the export pass.
            global_slot = self.tree.nodes.new('MIMINode_Texture_Global')
            row = global_slot.items.add()
            row.submesh = '94517393-0'
            row.slot = 'ps-t0'
            row.mark_name = 'DiffuseMap'
            row.file_path = str(source)
            slot_layout = _FakeLayout()
            global_slot.draw_buttons(bpy.context, slot_layout)
            self.assertIn('ResourceGlobalSlot_94517393_<N>.dds', "".join(
                kwargs.get("text", "") for name, _args, kwargs in slot_layout.calls if name == "label"
            ))
        finally:
            source.unlink(missing_ok=True)

    def test_ungroup_failure_preserves_original(self):
        # An exception after creating a clone must remove only temporary nodes.
        child = bpy.data.node_groups.new('child', self.tree.bl_idname)
        child.nodes.new('MIMINode_Object_List')
        group = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
        group.node_tree = child
        clone_node = groups._clone_node

        def fail_after_clone(source, tree):
            clone_node(source, tree)
            raise RuntimeError('injected clone failure')

        with patch.object(groups, '_clone_node', side_effect=fail_after_clone):
            with self.assertRaisesRegex(RuntimeError, 'injected clone failure'):
                groups.ungroup_node(self.tree, group)
        self.assertEqual(list(self.tree.nodes), [group])
        self.assertEqual(group.node_tree, child)

    def test_orphan_list_port_rejected(self):
        # A stale extra port must not silently export the entire object list.
        source = self.tree.nodes.new('MIMINode_Object_List')
        lists._append_object_list_item(source, 'body')
        orphan = source.outputs.new('MIMISocketObject', 'orphan')
        model, emitted = self.parser()
        with self.assertRaisesRegex(ValueError, 'no matching item'):
            model.parse_single_node(source, [], orphan)
        self.assertFalse(emitted)

    def test_batch_ports_respect_node_contracts(self):
        # Fixed texture/group interfaces cannot acquire arbitrary extra inputs.
        menu = addon.blueprint_node_menu
        texture = self.tree.nodes.new('MIMINode_Texture_Bind')
        self.assertIsNone(menu._new_batch_input(texture))
        self.assertEqual(len(texture.inputs), 1)
        timeline = self.tree.nodes.new('MIMINode_TimeSwitch')
        self.assertEqual(menu._new_batch_input(timeline).name, 'Frame 1')

    def test_naraka_cross_ib_batch_properties(self):
        # The batch belongs to the timeline node itself: one host for every
        # frame, and the provenance key must match between parser and export.
        from MIMIBlender.blueprint.blueprint_node_time_switch import time_switch_owner_key

        from MIMIBlender.common.global_config import GlobalConfig, LogicName

        node = self.tree.nodes.new('MIMINode_TimeSwitch')
        self.assertFalse(node.cross_ib_enabled)
        self.assertIsNone(node.cross_ib_host_object)

        mesh = bpy.data.meshes.new("cross_ib_host_mesh")
        host = bpy.data.objects.new("cross_ib_host", mesh)
        node.cross_ib_host_object = host
        node.cross_ib_enabled = True
        self.assertEqual(node.cross_ib_host_object, host)
        self.assertEqual(
            time_switch_owner_key(node),
            self.tree.name + "::" + node.name,
        )

        # The panel also works on a preset without a cross-IB INI writer.
        original_logic_name = GlobalConfig.logic_name
        GlobalConfig.logic_name = LogicName.ZZMIDX12
        try:
            node.cross_ib_host_object = None
            missing_host_layout = _FakeLayout()
            node.draw_buttons(bpy.context, missing_host_layout)
            self.assertTrue(any(
                name == "prop" and len(args) > 1 and args[1] == "cross_ib_host_object"
                for name, args, _kwargs in missing_host_layout.calls
            ))

            node.cross_ib_host_object = host
            ready_layout = _FakeLayout()
            node.draw_buttons(bpy.context, ready_layout)
            # The ready state adds the informational "N frames follow this
            # host" line; assert its icon instead of translated text.
            self.assertTrue(any(
                name == "label" and kwargs.get("icon") == "INFO"
                for name, _args, kwargs in ready_layout.calls
            ))

            # Exercise the real tree scan with real Blender nodes, not a fake
            # node list: the provenance key must line up on both sides.
            from MIMIBlender.games.naraka.cross_ib import apply_cross_ib_render_nodes
            from MIMIBlender.model.draw_call_model import DrawCallModel

            owner_key = time_switch_owner_key(node)
            frame_draw = DrawCallModel("Frame0", "LOD0.guest-3")
            frame_draw.time_switch_owner_key = owner_key
            host_draw = DrawCallModel(host.name, "LOD0.host-0")
            fake_model = types.SimpleNamespace(
                ordered_draw_obj_data_model_list=[host_draw, frame_draw],
                parsed_time_switch_owner_keys={owner_key},
            )
            apply_cross_ib_render_nodes(self.tree, fake_model)
            self.assertEqual(frame_draw.cross_render_at_submesh, "LOD0.host-0")
        finally:
            GlobalConfig.logic_name = original_logic_name

        bpy.data.objects.remove(host, do_unlink=True)
        bpy.data.meshes.remove(mesh)

    def test_highlight_restore_saved_color(self):
        # ID properties deserialize arrays as IDPropertyArray, not Python lists.
        # Simulate a reload by clearing the nonpersistent pointer cache.
        highlight = addon.blueprint_node_highlight
        node = self.tree.nodes.new("MIMINode_Object_List")
        original = tuple(node.color)
        highlight._set_highlight(node, (0.0, 0.26, 0.27))
        highlight._base_color_cache.clear()
        highlight._restore_base_color(node)
        for actual, expected in zip(node.color, original):
            self.assertAlmostEqual(actual, expected)

    def test_texture_bind_mark_identity_uses_string_field(self):
        # The dropdown enum is an index into a dynamic list; only the stored
        # string may identify the mark after the list order changes.
        texture = addon.blueprint_node_texture
        from MIMIBlender.model.blueprint_model import BluePrintModel
        node = self.tree.nodes.new("MIMINode_Texture_Bind")
        row = node.texture_slot_items.add()
        row.source_type = 'MARK'
        # The dropdown starts at "(none)"; the durable value is what must win.
        row.mark_name_value = "NormalMap"
        bindings = BluePrintModel._collect_texture_bindings(node)
        self.assertEqual(bindings[0]["mark_name"], "NormalMap")

        class _LegacyRow:
            mark_name = "DiffuseMap"
            mark_name_value = ""

        legacy = _LegacyRow()
        self.assertEqual(texture.mark_name_of(legacy), "DiffuseMap")
        # The first read migrates the old enum value into the durable field,
        # so a later empty dropdown cannot change the row's meaning.
        self.assertEqual(legacy.mark_name_value, "DiffuseMap")
        legacy.mark_name = ""
        self.assertEqual(texture.mark_name_of(legacy), "DiffuseMap")

    def test_generated_texture_refreshes_when_source_changed(self):
        # Re-generating must follow the current capture, not keep the file a
        # previous export wrote under the same name.
        from MIMIBlender.common.m_ini_helper import M_IniHelper
        helper = M_IniHelper._refresh_generated_texture
        source = Path(tempfile.gettempdir()) / "mimi_refresh_source.dds"
        target = Path(tempfile.gettempdir()) / "mimi_refresh_target.dds"
        try:
            source.write_bytes(b"first")
            self.assertEqual(helper(str(source), str(target)), "copied")
            self.assertEqual(target.read_bytes(), b"first")
            self.assertEqual(helper(str(source), str(target)), "unchanged")
            source.write_bytes(b"second")
            self.assertEqual(helper(str(source), str(target)), "copied")
            self.assertEqual(target.read_bytes(), b"second")
        finally:
            for path in (source, target):
                if path.exists():
                    path.unlink()

    def test_converted_explicit_texture_uses_selected_image_timestamp(self):
        from MIMIBlender.common.m_ini_helper import M_IniHelper

        # An explicit replacement can be older than the generated file.
        # Its timestamp comes from the selected image, not conversion time.
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder:
            source = Path(folder) / "selected.png"
            converted = Path(folder) / "converted.dds"
            target = Path(folder) / "generated.dds"
            for path, stamp in ((source, 1_000_000_000), (converted, 3_000_000_000),
                                (target, 2_000_000_000)):
                path.write_bytes(path.stem.encode())
                os.utime(path, ns=(stamp, stamp))
            self.assertEqual(
                M_IniHelper._refresh_generated_texture(str(converted), str(target), str(source)),
                "copied",
            )
            self.assertEqual(target.read_bytes(), b"converted")
            self.assertEqual(target.stat().st_mtime_ns, 1_000_000_000)


    def test_refresh_blueprint_refreshes_every_texture_node(self):
        # One right-click must make every texture node current. The slot rows
        # rebuild their labels, the hash and global slot rows keep their
        # replacement choices across the re-scan, and a texture node inside a
        # nested group tree is visited exactly once even with two instances.
        refresh = importlib.import_module("MIMIBlender.blueprint.texture_node_refresh")

        slot_node = self.tree.nodes.new('MIMINode_Texture_Bind')
        slot_row = slot_node.texture_slot_items.add()
        slot_row.source_type = 'RESOURCE'
        slot_row.resource_name = 'ResourceBody'
        slot_row.slot = 'ps-t2'
        # A saved file can carry a label that no longer matches its fields.
        slot_row.name = 'stale label'

        hash_node = self.tree.nodes.new('MIMINode_Hash_Texture_Global')
        hash_row = hash_node.texture_hash_items.add()
        hash_row.texture_hash = '0123abcd'
        hash_row.source_type = 'FILE'
        replacement = Path(tempfile.gettempdir()) / "mimi_refresh_replacement.dds"
        replacement.write_bytes(b"replacement bytes")
        hash_row.file_path = str(replacement)

        global_node = self.tree.nodes.new('MIMINode_Texture_Global')
        global_row = global_node.items.add()
        global_row.identity = 'identity-a'
        global_row.submesh = 'SubmeshA'
        global_row.slot = 'ps-t0'
        global_row.mark_name = 'DiffuseMap'
        global_row.file_path = str(replacement)

        # A texture node inside a group proves the nested traversal.
        child = bpy.data.node_groups.new('refresh_child', self.tree.bl_idname)
        child.interface.new_socket(name='in', in_out='INPUT', socket_type='MIMISocketObject')
        child.interface.new_socket(name='out', in_out='OUTPUT', socket_type='MIMISocketObject')
        child_input, child_output = groups._make_group_input_output(child)
        inner = child.nodes.new('MIMINode_Texture_Bind')
        inner_row = inner.texture_slot_items.add()
        inner_row.source_type = 'RESOURCE'
        inner_row.resource_name = 'ResourceInner'
        child.links.new(child_input.outputs[0], inner.inputs[0])
        child.links.new(inner.outputs[0], child_output.inputs[0])
        for _instance_index in range(2):
            instance = self.tree.nodes.new(groups.GROUP_NODE_IDNAME)
            instance.node_tree = child

        try:
            summary = refresh.refresh_tree_texture_nodes(self.tree)
            # Two slot nodes, one hash node and one global slot node.
            self.assertEqual(summary["node_count"], 4)
            self.assertEqual(summary["row_count"], 4)
            # The list label was rebuilt from the current row fields.
            self.assertNotEqual(slot_row.name, 'stale label')
            self.assertIn('ResourceBody', slot_row.name)
            self.assertIn('ps-t2', slot_row.name)
            self.assertIn('ResourceInner', inner_row.name)
            # Configured replacements survive a scan that finds no workspace.
            self.assertEqual(len(hash_node.texture_hash_items), 1)
            self.assertEqual(hash_node.texture_hash_items[0].file_path, str(replacement))
            self.assertEqual(len(global_node.items), 1)
            self.assertEqual(global_node.items[0].file_path, str(replacement))
        finally:
            replacement.unlink(missing_ok=True)

    def test_refresh_blueprint_operator_reaches_texture_nodes(self):
        # The context menu entry is the only way users refresh a whole
        # blueprint, so the operator itself must rebuild a texture row label,
        # not just the helper it delegates to.
        helper = addon.blueprint_node_obj.BlueprintExportHelper
        self.tree.use_fake_user = True
        helper.set_runtime_blueprint_tree(self.tree)
        node = self.tree.nodes.new('MIMINode_Texture_Bind')
        row = node.texture_slot_items.add()
        row.source_type = 'RESOURCE'
        row.resource_name = 'ResourceBody'
        row.slot = 'ps-t2'
        row.name = 'stale label'
        result = bpy.ops.mimi.refresh_blueprint()
        self.assertEqual(result, {'FINISHED'})
        self.assertIn('ResourceBody', row.name)
        self.assertIn('ps-t2', row.name)

    def _binding_parser(self):
        """Parser stub that records emitted objects and their slot bindings.

        The real ``_emit_object_source`` needs mesh data and a workspace, so it
        is replaced by a small stub that keeps the same bookkeeping the texture
        pass-through relies on: every emitted object becomes one draw model
        that the node then tags.
        """
        from MIMIBlender.model.blueprint_model import BluePrintModel

        model = BluePrintModel.__new__(BluePrintModel)
        model._group_instance_stack = []
        model.ordered_draw_obj_data_model_list = []
        emitted = []

        class _StubDraw:
            def __init__(self, name):
                self.obj_name = name
                self.texture_slot_binding_list = []
                self.hash_texture_binding_list = []

        def emit(**kwargs):
            name = kwargs['object_name']
            emitted.append(name)
            model.ordered_draw_obj_data_model_list.append(_StubDraw(name))

        model._emit_object_source = emit
        return model, emitted

    def test_texture_bind_channel_pairing(self):
        # Channel N is input N plus output N: two branches share one node but
        # never see each other's objects, and both carry the same rows.
        from MIMIBlender.blueprint import texture_bind_channels

        first = self.tree.nodes.new('MIMINode_Object_Info')
        first.object_name = 'mesh_a'
        second = self.tree.nodes.new('MIMINode_Object_Info')
        second.object_name = 'mesh_b'
        bind = self.tree.nodes.new('MIMINode_Texture_Bind')
        row = bind.texture_slot_items.add()
        row.source_type = 'RESOURCE'
        row.resource_name = 'ResourceBody'
        row.slot = 'ps-t2'
        self.assertTrue(texture_bind_channels.add_channel(bind))
        self.tree.links.new(first.outputs[0], bind.inputs[0])
        self.tree.links.new(second.outputs[0], bind.inputs[1])

        # Visiting the node through output 1 parses input 1 only, and the rows
        # of the node are tagged onto the object that came through that channel.
        model, emitted = self._binding_parser()
        model.parse_single_node(bind, [], bind.outputs[0])
        self.assertEqual(emitted, ['mesh_a'])
        self.assertEqual(len(model.ordered_draw_obj_data_model_list), 1)
        tagged = model.ordered_draw_obj_data_model_list[0].texture_slot_binding_list
        self.assertEqual(tagged[0]['slot'], 'ps-t2')

        # The second channel reaches the second object, not the first one.
        model, emitted = self._binding_parser()
        model.parse_single_node(bind, [], bind.outputs[1])
        self.assertEqual(emitted, ['mesh_b'])

        # An unconnected channel contributes nothing instead of falling back to
        # the other branch, which would duplicate geometry into the wrong state.
        for link in list(bind.inputs[0].links):
            self.tree.links.remove(link)
        model, emitted = self._binding_parser()
        model.parse_single_node(bind, [], bind.outputs[0])
        self.assertEqual(emitted, [])
        model, emitted = self._binding_parser()
        model.parse_single_node(bind, [], bind.outputs[1])
        self.assertEqual(emitted, ['mesh_b'])

        # A node saved before channels existed keeps its single pass-through.
        single = self.tree.nodes.new('MIMINode_Texture_Bind')
        self.tree.links.new(first.outputs[0], single.inputs[0])
        model, emitted = self._binding_parser()
        model.parse_single_node(single, [], single.outputs[0])
        self.assertEqual(emitted, ['mesh_a'])

        # The node reports both channels separately instead of one state.
        layout = _FakeLayout()
        bind.draw_buttons(bpy.context, layout)
        texts = [kwargs.get("text", "") for name, _args, kwargs in layout.calls if name == "label"]
        self.assertTrue(any('Channel 1' in text for text in texts), texts)
        self.assertTrue(any('Channel 2' in text for text in texts), texts)

    def test_texture_bind_channel_operators(self):
        # The +- buttons are the only way to create channels; numbering appears
        # with the second pair and a wired channel is never removed silently.
        node = self.tree.nodes.new('MIMINode_Texture_Bind')
        self.assertEqual([socket.name for socket in node.inputs], ['Object'])
        self.assertEqual(bpy.ops.mimi.texture_bind_add_channel(
            node_name=node.name, tree_name=self.tree.name), {'FINISHED'})
        self.assertEqual(len(node.inputs), 2)
        self.assertEqual([socket.name for socket in node.inputs], ['Object 1', 'Object 2'])
        self.assertEqual([socket.name for socket in node.outputs], ['Output 1', 'Output 2'])

        source = self.tree.nodes.new('MIMINode_Object_Info')
        source.object_name = 'mesh'
        self.tree.links.new(source.outputs[0], node.inputs[1])
        self.assertEqual(bpy.ops.mimi.texture_bind_remove_channel(
            node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        self.assertEqual(len(node.inputs), 2)

        for link in list(node.inputs[1].links):
            self.tree.links.remove(link)
        self.assertEqual(bpy.ops.mimi.texture_bind_remove_channel(
            node_name=node.name, tree_name=self.tree.name), {'FINISHED'})
        self.assertEqual(len(node.inputs), 1)
        self.assertEqual([socket.name for socket in node.outputs], ['Output 1'])

        # The last channel is the node's contract with the object flow.
        self.assertEqual(bpy.ops.mimi.texture_bind_remove_channel(
            node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        self.assertEqual(len(node.inputs), 1)

    def test_object_list_reorder_syncs_sockets_wires_and_draw_order(self):
        """Verify Object List moves keep rows, sockets, wires, and draw order aligned.

        Checks single-step moves, Shift-style edge jumps, SKIP_SAVE reset,
        multi-link preservation, preview traversal, and INI drawindexed order.
        """
        from MIMIBlender.blueprint.blueprint_graph import iter_object_sources
        from MIMIBlender.common.m_ini_helper import M_IniHelper

        # Build four real Blender mesh objects so object_ref pointer tracking
        # is verified alongside string names and per-row export flags.
        created_objects = []
        created_meshes = []
        source = self.tree.nodes.new('MIMINode_Object_List')
        for index in range(4):
            # Create one mesh datablock and one scene-independent object per row.
            mesh = bpy.data.meshes.new(f'reorder_mesh_{index}')
            obj = bpy.data.objects.new(f'reorder_obj_{index}', mesh)
            created_meshes.append(mesh)
            created_objects.append(obj)
            # Append the item through the production helper so sockets mirror rows.
            item = lists._append_object_list_item(source, obj.name)
            item.submesh_name = f'sub_{index}'
            # Mark one entry to confirm per-row flags travel with the moved row.
            item.skip_draw = (index == 1)

        # Plain helpers keep every order check short and easy to read.
        def item_names():
            return [item.object_name for item in source.object_items]

        def socket_names():
            return [socket.name for socket in source.outputs]

        try:
            # Wire the aggregate All socket, a multi-link middle socket, and
            # the last item socket to confirm every wire follows its object.
            all_group = self.tree.nodes.new('MIMINode_Object_Group')
            single_group = self.tree.nodes.new('MIMINode_Object_Group')
            single_group_extra = self.tree.nodes.new('MIMINode_Object_Group')
            tail_group = self.tree.nodes.new('MIMINode_Object_Group')
            all_link = self.tree.links.new(source.outputs[0], all_group.inputs[0])
            single_link = self.tree.links.new(source.outputs[2], single_group.inputs[0])
            single_link_extra = self.tree.links.new(source.outputs[2], single_group_extra.inputs[0])
            tail_link = self.tree.links.new(source.outputs[4], tail_group.inputs[0])

            # Move item 2 ("reorder_obj_2") up one step to index 1.
            source.object_index = 2
            self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=source.name, tree_name=self.tree.name), {'FINISHED'})
            # Active index must track the moved row for repeated clicks.
            self.assertEqual(source.object_index, 1)
            # Item names, object_ref pointers, submesh names, and skip flags must all move together.
            moved_up_order = ['reorder_obj_0', 'reorder_obj_2', 'reorder_obj_1', 'reorder_obj_3']
            self.assertEqual(item_names(), moved_up_order)
            self.assertEqual([item.object_ref.name for item in source.object_items], moved_up_order)
            self.assertEqual([item.submesh_name for item in source.object_items], ['sub_0', 'sub_2', 'sub_1', 'sub_3'])
            self.assertEqual([item.skip_draw for item in source.object_items], [False, False, True, False])
            # Mirrored outputs must match the new row order with All pinned at index 0.
            self.assertEqual(socket_names(), ['All'] + moved_up_order)
            # All links (including multiple links on one socket) must stay on their original object.
            self.assertEqual(list(source.outputs).index(all_link.from_socket), 0)
            self.assertEqual(list(source.outputs).index(single_link.from_socket), 3)
            self.assertEqual(list(source.outputs).index(single_link_extra.from_socket), 3)
            self.assertEqual(single_link.from_socket.name, 'reorder_obj_1')
            self.assertEqual(list(source.outputs).index(tail_link.from_socket), 4)
            self.assertEqual(tail_link.from_socket.name, 'reorder_obj_3')

            # Move the active item ("reorder_obj_2") back down to index 2.
            self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=source.name, tree_name=self.tree.name), {'FINISHED'})
            self.assertEqual(source.object_index, 2)
            original_order = ['reorder_obj_0', 'reorder_obj_1', 'reorder_obj_2', 'reorder_obj_3']
            self.assertEqual(item_names(), original_order)
            self.assertEqual(list(source.outputs).index(single_link.from_socket), 2)

            # Shift-click behavior (to_edge=True) moves the last item straight to index 0.
            source.object_index = 3
            self.assertEqual(
                bpy.ops.mimi.objlist_move_up(node_name=source.name, tree_name=self.tree.name, to_edge=True),
                {'FINISHED'},
            )
            # Confirm rows, sockets, and both links shifted cleanly across the jump.
            self.assertEqual(source.object_index, 0)
            top_order = ['reorder_obj_3', 'reorder_obj_0', 'reorder_obj_1', 'reorder_obj_2']
            self.assertEqual(item_names(), top_order)
            self.assertEqual(socket_names(), ['All'] + top_order)
            self.assertEqual(list(source.outputs).index(tail_link.from_socket), 1)
            self.assertEqual(list(source.outputs).index(single_link.from_socket), 3)

            # Verify SKIP_SAVE on move_up: a plain move_up after to_edge=True
            # must shift only one step (index 2 -> 1), never jump to index 0.
            source.object_index = 2
            self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=source.name, tree_name=self.tree.name), {'FINISHED'})
            self.assertEqual(source.object_index, 1)
            expected_order = ['reorder_obj_3', 'reorder_obj_1', 'reorder_obj_0', 'reorder_obj_2']
            self.assertEqual(item_names(), expected_order)

            # Confirm preview traversal (iter_object_sources) and export parsing
            # (BluePrintModel) both emit objects in the new manual list order.
            self.assertEqual([row.object_name for row in iter_object_sources(all_group)], expected_order)
            model, emitted = self._binding_parser()
            model.parse_single_node(all_group, [])
            self.assertEqual(emitted, expected_order)

            # Plain factory builds a simple drawindexed formatter per stub draw.
            def make_drawindexed_formatter(index_offset):
                def format_drawindexed(_offsets=None):
                    return f"drawindexed = 3,{index_offset},0"
                return format_drawindexed

            # Attach minimal draw fields and confirm INI drawindexed comments
            # appear in the exact top-to-bottom Object List order.
            for offset_index, draw in enumerate(model.ordered_draw_obj_data_model_list):
                draw.vertex_count = 3
                draw.get_condition_str = lambda: ""
                draw.get_drawindexed_str = make_drawindexed_formatter(offset_index * 3)
            ini_lines = M_IniHelper.get_drawindexed_str_list(model.ordered_draw_obj_data_model_list)
            mesh_comments = [line for line in ini_lines if line.startswith('; [mesh:')]
            expected_comments = [f'; [mesh:{name}] [vertex_count:3]' for name in expected_order]
            self.assertEqual(mesh_comments, expected_comments)

            # Individual per-item wires must still emit only their original object.
            single_model, single_emitted = self._binding_parser()
            single_model.parse_single_node(single_group, [])
            self.assertEqual(single_emitted, ['reorder_obj_1'])
            tail_model, tail_emitted = self._binding_parser()
            tail_model.parse_single_node(tail_group, [])
            self.assertEqual(tail_emitted, ['reorder_obj_3'])

            # Move the top item straight to bottom (to_edge=True) and verify link tracking.
            source.object_index = 0
            self.assertEqual(
                bpy.ops.mimi.objlist_move_down(node_name=source.name, tree_name=self.tree.name, to_edge=True),
                {'FINISHED'},
            )
            self.assertEqual(source.object_index, 3)
            self.assertEqual(item_names(), ['reorder_obj_1', 'reorder_obj_0', 'reorder_obj_2', 'reorder_obj_3'])
            self.assertEqual(list(source.outputs).index(tail_link.from_socket), 4)

            # Verify SKIP_SAVE on move_down: a plain move_down after to_edge=True
            # must shift only one row (index 0 -> 1), not jump to index 3.
            source.object_index = 0
            self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=source.name, tree_name=self.tree.name), {'FINISHED'})
            self.assertEqual(source.object_index, 1)
            self.assertEqual(item_names(), original_order)
            # Periodic socket integrity sync must agree completely with moved outputs.
            lists._sync_item_socket_integrity(source)
            self.assertEqual(socket_names(), ['All'] + original_order)
        finally:
            # Remove only the temporary objects and meshes created by this test.
            for obj in created_objects:
                bpy.data.objects.remove(obj, do_unlink=True)
            for mesh in created_meshes:
                bpy.data.meshes.remove(mesh)

    def test_object_list_reorder_invoke_and_foreign_socket_safety(self):
        """Verify invoke() Shift handling and atomic refusal on foreign sockets.

        Ensures event.shift selects top/bottom jumps without leaking, and any
        foreign socket inside the move span cancels before mutating rows.
        """
        # Populate three entries so both adjacent and jumping moves are testable.
        node = self.tree.nodes.new('MIMINode_Object_List')
        for name in ('first', 'second', 'third'):
            lists._append_object_list_item(node, name)

        # Helper to exercise an operator class's invoke() with a simulated event.
        def run_invoke(operator_cls, shift_state):
            # Lightweight object that forwards execute() to the real class method.
            fake_op = types.SimpleNamespace(node_name=node.name, tree_name=self.tree.name, to_edge=False)
            fake_op.execute = lambda ctx: operator_cls.execute(fake_op, ctx)
            fake_event = None if shift_state is None else types.SimpleNamespace(shift=shift_state)
            return operator_cls.invoke(fake_op, bpy.context, fake_event)

        # Shift-click on Move Up jumps the last item directly to index 0.
        node.object_index = 2
        self.assertEqual(run_invoke(lists.MMT_OT_ObjectListMoveUp, True), {'FINISHED'})
        self.assertEqual([item.object_name for item in node.object_items], ['third', 'first', 'second'])

        # Normal click (shift=False) on Move Down shifts only one step.
        node.object_index = 0
        self.assertEqual(run_invoke(lists.MMT_OT_ObjectListMoveDown, False), {'FINISHED'})
        self.assertEqual([item.object_name for item in node.object_items], ['first', 'third', 'second'])

        # Missing event (event=None) falls back to a normal one-step move.
        self.assertEqual(run_invoke(lists.MMT_OT_ObjectListMoveUp, None), {'FINISHED'})
        self.assertEqual([item.object_name for item in node.object_items], ['third', 'first', 'second'])

        # Shift-click on Move Down jumps index 0 directly to the last slot.
        node.object_index = 0
        self.assertEqual(run_invoke(lists.MMT_OT_ObjectListMoveDown, True), {'FINISHED'})
        self.assertEqual([item.object_name for item in node.object_items], ['first', 'second', 'third'])

        # Replace outputs[2] with a foreign socket and wire outputs[1] ("first")
        # so we can confirm neither adjacent nor jumping moves misroute wires.
        target = self.tree.nodes.new('MIMINode_Object_Group')
        first_link = self.tree.links.new(node.outputs[1], target.inputs[0])
        node.outputs.remove(node.outputs[2])
        foreign = node.outputs.new('NodeSocketFloat', 'foreign_slot')
        node.outputs.move(len(node.outputs) - 1, 2)
        self.assertEqual([socket.name for socket in node.outputs], ['All', 'first', 'foreign_slot', 'third'])

        # Adjacent move into the foreign socket must cancel with zero mutation.
        node.object_index = 0
        self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        # Non-adjacent jump across the intermediate foreign socket must also cancel.
        self.assertEqual(
            bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name, to_edge=True),
            {'CANCELLED'},
        )
        # Rows, sockets, and the existing link must stay intact even after sync.
        self.assertEqual([item.object_name for item in node.object_items], ['first', 'second', 'third'])
        self.assertEqual([socket.name for socket in node.outputs], ['All', 'first', 'foreign_slot', 'third'])
        lists._sync_item_socket_integrity(node)
        self.assertEqual(first_link.from_socket.name, 'first')
        self.assertEqual(foreign.name, 'foreign_slot')

    def test_object_list_reorder_boundaries_legacy_and_ui(self):
        """Verify boundary guards, legacy socket repair, and expanded UI controls.

        Covers empty/single lists, edge limits, bad indices, deleted tree names,
        missing sockets on older files, and Move Up/Down draw_buttons metadata.
        """
        # Empty list moves must cancel cleanly with no state change.
        node = self.tree.nodes.new('MIMINode_Object_List')
        self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})

        # A list with only one item cannot move up or down either.
        lists._append_object_list_item(node, 'first')
        self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})

        # Populate three items to test top/bottom limits and out-of-range indices.
        lists._append_object_list_item(node, 'second')
        lists._append_object_list_item(node, 'third')

        # Top item cannot move up; bottom item cannot move down.
        node.object_index = 0
        self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
        node.object_index = 2
        self.assertEqual(bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})

        # Out-of-range indices must cancel safely for both normal and edge moves.
        for bad_index in (-1, 3, 99):
            node.object_index = bad_index
            self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name=self.tree.name), {'CANCELLED'})
            self.assertEqual(
                bpy.ops.mimi.objlist_move_down(node_name=node.name, tree_name=self.tree.name, to_edge=True),
                {'CANCELLED'},
            )

        # Explicit deleted tree name must never retarget the open tree.
        node.object_index = 1
        self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name='deleted_tree'), {'CANCELLED'})
        self.assertEqual([item.object_name for item in node.object_items], ['first', 'second', 'third'])

        # Simulate an older saved node missing its trailing output socket;
        # reordering must repair socket integrity first so outputs stay aligned.
        node.outputs.remove(node.outputs[-1])
        self.assertEqual(len(node.outputs), 3)
        node.object_index = 2
        self.assertEqual(bpy.ops.mimi.objlist_move_up(node_name=node.name, tree_name=self.tree.name), {'FINISHED'})
        self.assertEqual([item.object_name for item in node.object_items], ['first', 'third', 'second'])
        self.assertEqual([socket.name for socket in node.outputs], ['All', 'first', 'third', 'second'])

        # Minimal UILayout spy that captures enabled flags and assigned operator
        # properties (node_name and tree_name) while draw_buttons runs.
        class _TrackingLayout:
            def __init__(self, ops_log=None):
                # Share one flat record list across nested rows and columns.
                self.ops_log = ops_log if ops_log is not None else []
                self.enabled = True

            def column(self, **_kwargs):
                # Sub-columns share the log while keeping independent enabled state.
                return _TrackingLayout(self.ops_log)

            def row(self, **_kwargs):
                # Rows share the same operator log as their parent container.
                return _TrackingLayout(self.ops_log)

            def box(self, **_kwargs):
                # Detail boxes also return a compatible tracking layout.
                return _TrackingLayout(self.ops_log)

            def operator(self, idname, **kwargs):
                # Keep the returned property object on the log record so callers
                # can assert the exact target tree_name and node_name assigned.
                props = types.SimpleNamespace(node_name="", tree_name="")
                self.ops_log.append({"idname": idname, "kwargs": kwargs, "enabled": self.enabled, "props": props})
                return props

            def __getattr__(self, _name):
                # Ignore non-operator layout helpers such as label or separator.
                return lambda *_args, **_kwargs: _TrackingLayout(self.ops_log)

        # Verify icons, enabled states, and target bindings for valid and bad indices.
        node.show_details = True
        cases = ((0, False, True), (1, True, True), (2, True, False), (-1, False, False), (99, False, False))
        for selected_index, expected_up, expected_down in cases:
            node.object_index = selected_index
            layout = _TrackingLayout()
            node.draw_buttons(bpy.context, layout)
            by_id = {entry["idname"]: entry for entry in layout.ops_log}
            # Both move operators must appear with standard Blender arrow icons.
            self.assertEqual(by_id["mimi.objlist_move_up"]["kwargs"].get("icon"), "TRIA_UP")
            self.assertEqual(by_id["mimi.objlist_move_down"]["kwargs"].get("icon"), "TRIA_DOWN")
            # Boundary and out-of-range states must disable the appropriate arrows.
            self.assertEqual(by_id["mimi.objlist_move_up"]["enabled"], expected_up)
            self.assertEqual(by_id["mimi.objlist_move_down"]["enabled"], expected_down)
            # Both buttons must bind the exact owner node and tree names.
            self.assertEqual(by_id["mimi.objlist_move_up"]["props"].node_name, node.name)
            self.assertEqual(by_id["mimi.objlist_move_up"]["props"].tree_name, self.tree.name)
            self.assertEqual(by_id["mimi.objlist_move_down"]["props"].node_name, node.name)
            self.assertEqual(by_id["mimi.objlist_move_down"]["props"].tree_name, self.tree.name)


if __name__ == "__main__":
    # Blender's --python-exit-code turns failed assertions into a failing job.
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(BlueprintTests))
    addon.unregister()
    if not result.wasSuccessful():
        raise AssertionError("Blueprint regression suite failed")

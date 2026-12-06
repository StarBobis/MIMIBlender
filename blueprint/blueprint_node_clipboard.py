"""Extend Blender's cross-window node clipboard for blueprint frames and ports."""
from contextlib import contextmanager
import json
import uuid

import bpy

from ..i18n.i18n import I18nOperator, tr
from .blueprint_node_group import (
    GROUP_NODE_IDNAME,
    GROUP_INPUT_IDNAME,
    GROUP_OUTPUT_IDNAME,
    RECURSIVE_GROUP_COPY,
    _all_interface_items,
    _expand_frame_selection,
    _interface_socket_type,
    _ordered_links,
    _tree_from_context,
)


_PORT_NODES = {GROUP_INPUT_IDNAME, GROUP_OUTPUT_IDNAME}
_NODE_INDEX = "_mimi_clipboard_index"
_LINKS = "_mimi_clipboard_links_v1"
_GROUP_NAME = "_mimi_clipboard_group_name"
# Session IDs distinguish live datablocks even after a rename. Blender's
# file-backed clipboard can outlive this process and these IDs.
_group_aliases = {}


def _group_dependencies(nodes):
    """Find local custom groups that Blender will write with the selection."""
    pending = list(nodes)
    seen = set()
    while pending:
        node = pending.pop()
        if node.bl_idname != GROUP_NODE_IDNAME or not node.node_tree:
            continue
        child = node.node_tree
        if child.library is None and child not in seen:
            seen.add(child)
            pending.extend(child.nodes)
    return seen


@contextmanager
def _temporary_names(names, *, remember_original=False):
    """Use unique names only while Blender serializes or merges group IDs."""
    previous = {}
    try:
        for group, alias in names.items():
            previous[group] = (group.name, group.get(_GROUP_NAME))
            if remember_original:
                group[_GROUP_NAME] = group.name
            group.name = alias
        yield
    finally:
        for group, (name, stored_name) in previous.items():
            group.name = name
            if remember_original:
                if stored_name is None:
                    if _GROUP_NAME in group:
                        del group[_GROUP_NAME]
                else:
                    group[_GROUP_NAME] = stored_name


def _fresh_group_names(nodes):
    # Blender's clipboard merge reuses matching datablock names, including
    # unrelated groups in a different unsaved project. Unique names prevent
    # that remap without bypassing Blender's native dependency serialization.
    return {group: "_mimi_group_" + uuid.uuid4().hex for group in _group_dependencies(nodes)}


def _collect_pasted_groups(existing):
    return [group for group in bpy.data.node_groups
            if group.session_uid not in existing and _GROUP_NAME in group]


def _restore_group_names(groups):
    # Use Blender's standard name suffix when the original name is taken.
    # Retain each alias for repeat paste to preserve shared group instances.
    for group in groups:
        _group_aliases[group.session_uid] = group.name
        group.name = group[_GROUP_NAME]
        del group[_GROUP_NAME]


def _capture_links(tree, selected):
    """Record edges Blender may discard, rebind to a different port or unmute."""
    indices = {node: index for index, node in enumerate(selected)}
    links = [
        [indices[link.from_node], link.from_socket.identifier,
         indices[link.to_node], link.to_socket.identifier, link.is_muted]
        for link in _ordered_links(tree.links)
        if link.from_node in indices and link.to_node in indices
        and (link.is_muted or link.from_node.bl_idname in _PORT_NODES
             or link.to_node.bl_idname in _PORT_NODES)
    ]
    directions = {
        "INPUT" if node.bl_idname == GROUP_INPUT_IDNAME else "OUTPUT"
        for node in selected if node.bl_idname in _PORT_NODES
    }
    ports = [
        [item.identifier, item.name, item.in_out, _interface_socket_type(item), item.description]
        for item in _all_interface_items(tree) if item.in_out in directions
    ]
    if ports or links:
        return json.dumps({"ports": ports, "links": links})
    return None


def _restore_links(tree, nodes, created_ports):
    """Restore group interface connections and muted links after native paste."""
    metadata = next((node[_LINKS] for node in nodes if _LINKS in node), None)
    if metadata is None:
        # Ordinary nodes and older Blender clipboard entries need no fixups.
        return
    data = json.loads(metadata)
    indexed = {node[_NODE_INDEX]: node for node in nodes}
    available = _all_interface_items(tree)
    port_ids = {}
    for identifier, name, direction, socket_type, description in data["ports"]:
        matches = [
            item for item in available
            if item.in_out == direction and item.name == name
            and _interface_socket_type(item) == socket_type
        ]
        item = next((item for item in matches if item.identifier == identifier), None)
        if item is None:
            item = next(iter(matches), None)
        if item is None:
            item = tree.interface.new_socket(name=name, in_out=direction, socket_type=socket_type)
            created_ports.append(item)
            item.description = description
        else:
            available.remove(item)
        port_ids[(direction, identifier)] = item.identifier

    # Blender may have dropped edges or attached them by a coinciding port ID.
    # Replace only edges incident to the newly pasted interface nodes.
    copied = set(nodes)
    ports = {node for node in nodes if node.bl_idname in _PORT_NODES}
    preserved = {}
    for link in list(tree.links):
        if link.from_node in ports or link.to_node in ports:
            tree.links.remove(link)
        elif link.from_node in copied and link.to_node in copied:
            preserved[(link.from_socket, link.to_socket)] = link

    def socket(node, identifier, direction):
        if node in ports:
            identifier = port_ids[(direction, identifier)]
        sockets = node.outputs if direction == "INPUT" else node.inputs
        return next(item for item in sockets if item.identifier == identifier)

    for source, output, target, input_, muted in data["links"]:
        sockets = (socket(indexed[source], output, "INPUT"),
                   socket(indexed[target], input_, "OUTPUT"))
        link = preserved.get(sockets)
        if link is None:
            link = tree.links.new(*sockets)
        link.is_muted = muted

    for node in nodes:
        del node[_NODE_INDEX]
        if _LINKS in node:
            del node[_LINKS]


class MMT_OT_CopyBlueprintNodes(I18nOperator):
    bl_idname = "mimi.copy_blueprint_nodes"
    bl_label = "Copy Blueprint Nodes"
    bl_description = "Copy selected blueprint nodes and their connections to another Blender window"

    @classmethod
    def poll(cls, context):
        tree = _tree_from_context(context)
        return tree is not None and any(node.select for node in tree.nodes)

    def execute(self, context):
        tree = _tree_from_context(context)
        selection = {node for node in tree.nodes if node.select}
        selected = _expand_frame_selection(selection)
        # Copy settings, nested trees and native datablock references through
        # Blender itself. Supplemental link metadata travels in the same
        # buffer as the nodes so it survives a different process.
        tagged = []
        try:
            ordered = [node for node in tree.nodes if node in selected]
            metadata = _capture_links(tree, ordered)
            if metadata:
                for index, node in enumerate(ordered):
                    fields = {_NODE_INDEX: index}
                    if index == 0:
                        fields[_LINKS] = metadata
                    for key, value in fields.items():
                        previous = node.get(key)
                        node[key] = value
                        tagged.append((node, key, previous))
            for node in selected - selection:
                node.select = True
            names = _fresh_group_names(selected)
            with _temporary_names(names, remember_original=True):
                result = bpy.ops.node.clipboard_copy()
            if "FINISHED" in result:
                _group_aliases.clear()
                _group_aliases.update((group.session_uid, alias) for group, alias in names.items())
            return result
        except RuntimeError:
            self.report({"WARNING"}, tr("Could not copy blueprint nodes"))
            return {"CANCELLED"}
        finally:
            for node, key, previous in reversed(tagged):
                if previous is None:
                    del node[key]
                else:
                    node[key] = previous
            # Frame expansion is local to this command; retain the user's
            # original selection even if writing to the clipboard failed.
            for node in tree.nodes:
                node.select = node in selection


class MMT_OT_PasteBlueprintNodes(I18nOperator):
    bl_idname = "mimi.paste_blueprint_nodes"
    bl_label = "Paste Blueprint Nodes"
    bl_description = "Paste blueprint nodes and restore their connections"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _tree_from_context(context) is not None and bpy.ops.node.clipboard_paste.poll()

    def invoke(self, context, event):
        # Match Blender's native pointer placement for keyboard and popup menus.
        return self._paste(context, "INVOKE_DEFAULT")

    def execute(self, context):
        return self._paste(context, "EXEC_DEFAULT")

    def _paste(self, context, execution):
        tree = _tree_from_context(context)
        existing = set(tree.nodes)
        selection = {node for node in existing if node.select}
        active = tree.nodes.active
        created_ports = []
        message = tr("No compatible blueprint nodes could be pasted")
        existing_groups = {group.session_uid: group for group in bpy.data.node_groups}
        local_names = {existing_groups[uid]: alias for uid, alias in _group_aliases.items()
                       if uid in existing_groups}
        try:
            # Reuse the live source or previously pasted groups in this
            # document. A different document imports the clipboard copies.
            with _temporary_names(local_names):
                result = bpy.ops.node.clipboard_paste(execution)
            pasted = [node for node in tree.nodes if node not in existing]
            if "FINISHED" in result and pasted:
                if any(node.get(RECURSIVE_GROUP_COPY) for node in pasted):
                    message = tr("Pasting these nodes would create a recursive node group")
                    raise ValueError(message)
                _restore_links(tree, pasted, created_ports)
                _restore_group_names(_collect_pasted_groups(existing_groups))
                tree.nodes.active = next((node for node in pasted if node.bl_idname != "NodeFrame"), pasted[0])
                self.report({"INFO"}, tr("Pasted {count} blueprint node(s)").format(count=len(pasted)))
                return {"FINISHED"}
        except (RuntimeError, TypeError, ValueError, KeyError, StopIteration):
            pass
        # An interrupted or incompatible paste must leave existing nodes,
        # links and interface sockets intact.
        for node in list(tree.nodes):
            if node not in existing:
                tree.nodes.remove(node)
        for port in reversed(created_ports):
            tree.interface.remove(port)
        # A failed paste may have appended group dependencies before the
        # native operator detected a conflict. Discard only those staged IDs.
        staged_groups = _collect_pasted_groups(existing_groups)
        if staged_groups:
            bpy.data.batch_remove(ids=staged_groups)
        for node in existing:
            node.select = node in selection
        tree.nodes.active = active
        self.report({"WARNING"}, message)
        return {"CANCELLED"}


CLASSES = (MMT_OT_CopyBlueprintNodes, MMT_OT_PasteBlueprintNodes)

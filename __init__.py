'''
MIMIBlender - Blender add-on for MIMITools (3Dmigoto modding).
'''


# UI language support must register first so every other module picks up the
# saved language while its classes are being registered.
from .i18n import i18n

from .common import mimi_global_properties

# Skeleton binding settings are shared by the reverse import and the workspace
# import, so they register before any panel that draws them.
from .utils import skeleton_ui

# Auto-update feature (GitHub release checker). Imported before the updater
# panel module, because the panel imports this module itself.
from . import addon_updater_ops

# Game-specific feature modules (kept inside their game packages).
from .games.gimi import outline as gimi_body_outline


# UI panels
from .ui import ui_panel_basic
from .ui import ui_panel_model
# Part split turns a one-piece replacement model into the game's part layout and
# moves the reference weights; it sits right after the model panel because both
# edit the same mesh before any skeleton binding happens.
from .ui import ui_panel_part_split
# The weight audit panel sits right below the model processing panel, because
# weight repair happens after the mesh is edited and bound to a skeleton.
from .ui import ui_panel_weight
# Merged Sculpt panel sits directly below the Model Processing panel.
from .ui import ui_panel_merged_sculpt
from .sword import ui_panel_sword
from .ui import ui_func_import_mmt
from .ui import ui_panel_fast_texture
from .ui import ui_panel_updater
# MMD cleanup is independent of the optional mmd_tools importer.
from .ui import ui_panel_mmd

from .blueprint import blueprint_node_obj
from .blueprint import blueprint_node_object_list
# Shared exact-format UI/operators must register before the texture nodes draw.
from .blueprint import texture_format_widgets
# The socketless managers share one row gallery, registered with them.
from .blueprint import texture_row_ui
from .blueprint import blueprint_node_texture
from .blueprint import blueprint_node_naraka_opacity
from .blueprint import blueprint_node_hash_texture
# Socketless Slot defaults register independently of connected texture nodes.
from .blueprint import blueprint_node_global_slot
from .blueprint import blueprint_node_wwmi_mod_info
from .blueprint import blueprint_node_base
# Channel operators must exist before the connected texture nodes draw them.
from .blueprint import texture_bind_channels
from .blueprint import blueprint_node_menu
from .blueprint import blueprint_node_shapekey
# Shared timeline segment PropertyGroup and operators register before dynamic mod nodes.
from .blueprint import blueprint_time_ui
from .blueprint import blueprint_node_time_switch
from .blueprint import blueprint_node_time_pos_switch
from .blueprint import blueprint_node_time_shapekey
from .blueprint import blueprint_time_bake
from .games.naraka import nodes as blueprint_node_naraka
# The interaction deformation node and its region tool are preset agnostic.
from .blueprint import blueprint_node_interaction
from .blueprint import blueprint_interaction_region_tools
# The per-Submesh TANGENT policy node is GIMI only and socketless, so it
# registers with the other socketless managers.
from .blueprint import blueprint_node_gimi_tangent
# The HI3 and HSR TANGENT policy nodes share one module and are socketless too.
from .blueprint import blueprint_node_tangent_policy
# Unified simplified outline & TANGENT recalculation node.
from .blueprint import blueprint_node_outline_tangent
# The collector samples the control vertex groups while the export mesh exists.
from .common.interaction import collector as interaction_collector

from .blueprint import blueprint_node_face_mod
from .blueprint import blueprint_node_group
from .blueprint import blueprint_file_drop
from .blueprint import blueprint_node_highlight

from .ui import ui_func_export

# Texture combiner tool (texcomb) - material merge feature integrated from another add-on
from . import texcomb

bl_info = {
    "name": "MIMIBlender",
    "description": "The Blender add-on for MIMITools",
    "blender": (5, 2, 0),
    # Keep the updater and manual-install package on the same release version.
    "version": (1, 0, 116),
    "location": "View3D",
    "category": "Generic"
}


def register():
    # Fault-tolerant registration per module: in the past a single node class
    # failing to register broke the whole register chain and made all the
    # sidebar panels disappear. This guarantees that one failing module does
    # not affect the others; failures are printed to the console for debugging.
    for step in _register_steps():
        try:
            step()
        except Exception:
            import traceback
            print(f"[MIMIBlender] register step failed: {getattr(step, '__module__', step)}")
            traceback.print_exc()


def _register_interaction_backends():
    """Register the interaction backend of every preset that has one.

    The backends are declared by the presets themselves, so the shared
    code never has to know which preset can run the feature.
    """
    from .games.naraka.interaction import register_backend as register_naraka_backend
    from .games.pgr.interaction import register_backend as register_pgr_backend
    register_naraka_backend()
    register_pgr_backend()


def _register_steps():
    # 0. i18n (language preference must exist before any class registers)
    yield i18n.register

    # 1. Configs
    yield mimi_global_properties.register
    yield gimi_body_outline.register
    # Shared import settings: the panels below draw their properties and the
    # register step also converts scenes saved before the settings were split.
    yield skeleton_ui.register

    # 2. Addon Updater (engine configuration + sidebar panel).
    # Registers after i18n so the updater preferences already exist, and
    # after apply_language has run so the updater classes freeze their RNA
    # labels in the saved language.
    def _register_updater():
        addon_updater_ops.register(bl_info)
        ui_panel_updater.register()
    yield _register_updater

    # 3. UI Panels & Logic
    yield blueprint_node_base.register
    yield blueprint_node_group.register
    yield ui_panel_basic.register
    yield ui_panel_model.register
    # Part split registers right after the model panel: it also edits mesh
    # geometry, and the weight panel below it repairs the weights this feature
    # leaves behind.
    yield ui_panel_part_split.register
    # Weight audit registers right after the model panel so it appears next to
    # it in the sidebar and its scene properties exist before the panel draws.
    yield ui_panel_weight.register
    # Panel order inside the MIMITools category follows registration order,
    # so the Merged Sculpt panel appears directly below Model Processing.
    yield ui_panel_merged_sculpt.register
    yield ui_panel_sword.register
    yield ui_func_import_mmt.register
    yield ui_panel_fast_texture.register

    # Blueprint system
    # The ShapeKey PropertyGroup must be registered before the Generate Mod node that references it.
    yield blueprint_node_shapekey.register
    yield blueprint_node_obj.register
    # Object List keeps many objects in one collapsible fan-out node.
    yield blueprint_node_object_list.register
    # Textures register their shared exact-format operators before the nodes.
    yield texture_format_widgets.register
    # The shared row gallery of the two socketless texture managers.
    yield texture_row_ui.register
    # Channel operators are drawn by the two connected texture nodes.
    yield texture_bind_channels.register
    # Texture Bind node and its PropertyGroup register right after the base object nodes.
    yield blueprint_node_texture.register
    yield blueprint_node_naraka_opacity.register
    yield blueprint_node_hash_texture.register
    yield blueprint_node_global_slot.register
    yield blueprint_node_wwmi_mod_info.register
    # Shared segment PropertyGroup and operators must exist before dynamic mod nodes.
    yield blueprint_time_ui.register
    # Time Switch node and its animation baker register right after the base object nodes.
    yield blueprint_node_time_switch.register
    # Time Position Switch and Time Shape Key build on the same timeline machinery.
    yield blueprint_node_time_pos_switch.register
    yield blueprint_node_time_shapekey.register
    yield blueprint_time_bake.register
    # Naraka-only nodes register right after the base object nodes.
    yield blueprint_node_naraka.register
    # The interaction deformation node and its region tool are shared by
    # every preset that provides an interaction backend.
    yield blueprint_node_interaction.register
    yield blueprint_interaction_region_tools.register
    yield blueprint_node_gimi_tangent.register
    yield blueprint_node_tangent_policy.register
    yield blueprint_node_outline_tangent.register
    # The collector samples the control vertex groups while the temporary
    # export mesh still exists, so it has to be active during the export.
    yield interaction_collector.register
    # The backends have to exist before the node menu asks for them.
    yield _register_interaction_backends
    yield ui_func_export.register
    yield blueprint_node_menu.register

    yield blueprint_node_face_mod.register
    yield blueprint_file_drop.register
    yield blueprint_node_highlight.register

    # Texture combiner tool (texcomb)
    yield texcomb.register
    # The new panel follows Texture Combiner in the sidebar.
    yield ui_panel_mmd.register

    # 4. Blueprint data migration: blueprints that were saved before a node was
    # renamed still carry the old title, so refresh them once the node classes
    # are registered. Files opened later are handled by the load_post handler.
    yield blueprint_node_base.migrate_legacy_node_titles

    # Bound AI blueprints keep using their own source workspace in native UI.
    # Install wrappers only after all original node/operator classes exist.
    from .automation import collaboration
    yield collaboration.register
    # Task/recovery panels share the native desktop and never start a transport.
    # Register only these new owned classes, after original native classes exist.
    from .automation import ui as automation_ui
    yield automation_ui.register


def unregister():
    # Unregister in the reverse order of register to avoid type dependency issues.
    # Step-by-step fault tolerance: a previous session may have left a half-registered
    # state (for example a class that never registered successfully). Unregistering it
    # directly would raise RuntimeError and break all later unregister steps, causing
    # "already registered" failures and missing panels on the next enable.
    def _unregister_updater():
        # The panel class goes away before the updater operators it draws.
        ui_panel_updater.unregister()
        addon_updater_ops.unregister()

    from .automation import collaboration
    from .automation import ui as automation_ui
    steps = [
        # Remove only the collaboration-owned panels before their native peers.
        automation_ui.unregister,
        # Restore native callbacks before unregistering the owned RNA classes.
        collaboration.unregister,
        gimi_body_outline.unregister,
        # Remove MMD controls before the earlier texture-combiner module.
        ui_panel_mmd.unregister,
        texcomb.unregister,
        blueprint_node_highlight.unregister,
        blueprint_file_drop.unregister,
        blueprint_node_face_mod.unregister,
        blueprint_node_group.unregister,
        blueprint_node_menu.unregister,
        ui_func_export.unregister,
        # Reverse position of the interaction collector registration so its
        # export hooks are removed cleanly during add-on reload and shutdown.
        interaction_collector.unregister,
        # Reverse position of its register step: right after the export UI,
        # before the other socketless blueprint nodes.
        blueprint_node_outline_tangent.unregister,
        blueprint_node_gimi_tangent.unregister,
        blueprint_node_tangent_policy.unregister,
        # Unregister the interaction region tools and node class in reverse
        # order so Blender: Reload Addons never hits duplicate class errors.
        blueprint_interaction_region_tools.unregister,
        blueprint_node_interaction.unregister,
        blueprint_node_naraka.unregister,
        blueprint_time_bake.unregister,
        blueprint_node_time_shapekey.unregister,
        blueprint_node_time_pos_switch.unregister,
        blueprint_node_time_switch.unregister,
        blueprint_time_ui.unregister,
        blueprint_node_obj.unregister,
        blueprint_node_object_list.unregister,
        blueprint_node_naraka_opacity.unregister,
        blueprint_node_texture.unregister,
        texture_bind_channels.unregister,
        blueprint_node_global_slot.unregister,
        blueprint_node_wwmi_mod_info.unregister,
        blueprint_node_hash_texture.unregister,
        # Reverse of the register order: the gallery goes before the shared
        # exact-format widgets it draws with.
        texture_row_ui.unregister,
        texture_format_widgets.unregister,
        blueprint_node_shapekey.unregister,
        ui_panel_fast_texture.unregister,
        ui_func_import_mmt.unregister,
        ui_panel_sword.unregister,
        # Reverse position of its register step (right after ui_panel_model).
        ui_panel_merged_sculpt.unregister,
        # Remove the weight panel before the model panel it follows.
        ui_panel_weight.unregister,
        # Mirror of its register position: between the model and weight panels.
        ui_panel_part_split.unregister,
        ui_panel_model.unregister,
        ui_panel_basic.unregister,
        blueprint_node_base.unregister,
        _unregister_updater,
        mimi_global_properties.unregister,
        # The shared import settings are used by panels above, so they go last.
        skeleton_ui.unregister,
        # i18n unregisters last so the language preference outlives every UI class.
        i18n.unregister,
    ]
    for step in steps:
        try:
            step()
        except Exception:
            import traceback
            print(f"[MIMIBlender] unregister step failed: {getattr(step, '__module__', step)}")
            traceback.print_exc()



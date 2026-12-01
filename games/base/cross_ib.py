"""Draw guest geometry in a host Submesh using the guest's live vertex buffers."""

from ...common.cross_ib_support import CROSS_IB_ERROR_PREFIX
from ...common.m_ini_builder import M_IniBuilder, M_IniSection, M_SectionType
from ...common.m_ini_helper import M_IniHelper
from .standard_exporter import StandardExporter


class CrossIBExporter(StandardExporter):
    """Shared INI routing for presets that can capture draw-stage vertex slots."""

    def __init__(self, blueprint_model):
        super().__init__(blueprint_model)
        # Pre-scan every DrawIB and group the cross-marked draw calls by the
        # host Submesh they render at.  Running before the first section is
        # written keeps a pair that names an unknown host from half-writing an
        # INI: the export fails and nothing is left behind.
        self.cross_ib_host_entries = self.collect_cross_ib_host_entries()

    # ------------------------------------------------------------------
    # Cross-IB rendering helpers
    # ------------------------------------------------------------------

    @staticmethod
    def get_cross_ib_backup_resource_name(drawib_model, submesh_model, vb_slot: str) -> str:
        """Return the backup resource name of one guest vertex-buffer slot.

        The name carries the Submesh identity and the slot directly, so any
        number of backups never collide (no auto-increment numbers), e.g.
        Resource_LOD0_fd1dede6_0_BK_VB0.  The slot arrives as the game type
        spells it ("vb0"), and only its number goes into the name so the
        existing Naraka naming style is preserved.
        """
        return "Resource_" + drawib_model.get_submesh_unique_key(submesh_model) + "_BK_" + vb_slot.upper()

    @staticmethod
    def get_cross_ib_backup_slot_list(drawib_model) -> list:
        """Every vertex-buffer slot this DrawIB's VB overrides replace.

        The list is read from the game type instead of being hard-coded:
        GF2's GPU-pre-skinning types keep BLENDWEIGHTS/BLENDINDICES in vb2,
        so a guest that only restored vb0/vb1 would be deformed with the
        host's weights.  The CPU-drawn types put everything in vb0 and
        produce a one-slot list with the same code.
        """
        game_type = drawib_model.d3d11_game_type
        slots = set()

        # A category lands in a slot only when its draw category matches the
        # category whose TextureOverrideVB section emits the binding.
        for category, draw_category in game_type.CategoryDrawCategoryDict.items():
            if draw_category in game_type.OrderedCategoryNameList:
                slot = game_type.CategoryExtractSlotDict.get(category, "")
                if slot.startswith("vb"):
                    slots.add(slot)

        # Sorted so the emitted INI stays identical no matter how the capture
        # ordered the categories.
        return sorted(slots)

    @staticmethod
    def local_draw_calls(submesh_model):
        """Keep unpaired objects in their original Submesh and blueprint order."""
        return [draw for draw in submesh_model.drawcall_model_list
                if not getattr(draw, "cross_render_at_submesh", "")]

    @staticmethod
    def submesh_has_cross_ib_draw_call(submesh_model) -> bool:
        """True when at least one draw call of this Submesh renders elsewhere.

        Such a Submesh is a cross-IB guest: it has to capture its live vertex
        buffers, because its own section no longer issues those draws.
        """
        for draw_call_model in getattr(submesh_model, "drawcall_model_list", []):
            if getattr(draw_call_model, "cross_render_at_submesh", ""):
                return True
        return False

    def collect_cross_ib_host_entries(self) -> dict:
        """Group the cross-marked draw calls by their host Submesh.

        Returns host submesh_name -> list of guest entries, keeping the
        blueprint parse order inside each group so the host section draws the
        guests in the order the user wired them.
        """
        submesh_name_set = set()
        for drawib_model in self.drawib_model_list:
            for submesh_model in drawib_model.submesh_model_list:
                submesh_name_set.add(submesh_model.submesh_name)

        host_entries = {}
        for drawib_model in self.drawib_model_list:
            for submesh_model in drawib_model.submesh_model_list:
                # Collect the crossed draws of this Submesh per host first.
                crossed_per_host = {}
                for draw_call_model in getattr(submesh_model, "drawcall_model_list", []):
                    host_submesh_name = getattr(draw_call_model, "cross_render_at_submesh", "")
                    if not host_submesh_name:
                        continue
                    crossed_per_host.setdefault(host_submesh_name, []).append(draw_call_model)

                for host_submesh_name, draw_call_list in crossed_per_host.items():
                    # A host that is not part of this export can never be
                    # matched by the game, so fail instead of writing a
                    # section that silently does nothing.
                    if host_submesh_name not in submesh_name_set:
                        raise ValueError(
                            CROSS_IB_ERROR_PREFIX + "host Submesh '" + host_submesh_name
                            + "' does not exist in this export"
                        )
                    entry = {
                        "guest_drawib_model": drawib_model,
                        "guest_submesh_model": submesh_model,
                        "draw_call_list": draw_call_list,
                    }
                    host_entries.setdefault(host_submesh_name, []).append(entry)

        return host_entries

    def append_cross_ib_lines(self, section, drawib_model, submesh_model):
        """Write the guest backup and the host blocks of one Submesh section.

        Order matters and is the whole trick:
        - the guest backup sits after the guest's own draws, while the mod's
          vertex buffers are still the live bindings,
        - the host blocks sit after the host's own draws, so the host never
          has to restore anything afterwards.
        """
        # Guest backup: capture the live vertex buffers of this DrawIB.
        if self.submesh_has_cross_ib_draw_call(submesh_model):
            for slot_name in self.get_cross_ib_backup_slot_list(drawib_model):
                section.append(
                    self.get_cross_ib_backup_resource_name(drawib_model, submesh_model, slot_name)
                    + " = ref " + slot_name
                )

        # Host blocks: re-emit every guest draw call with the guest index
        # buffer and the guest vertex buffers restored from the backup.
        for cross_entry in self.cross_ib_host_entries.get(submesh_model.submesh_name, []):
            guest_drawib_model = cross_entry["guest_drawib_model"]
            guest_submesh_model = cross_entry["guest_submesh_model"]
            section.append(
                "; Cross-IB: " + guest_submesh_model.display_str
                + " rendered at " + submesh_model.display_str
            )
            section.append("ib = " + guest_drawib_model.get_submesh_ib_resource_name(guest_submesh_model))

            # The guest's own slot list is used, not the host's: these are the
            # buffers that belong to the geometry now being drawn.
            for slot_name in self.get_cross_ib_backup_slot_list(guest_drawib_model):
                section.append(
                    slot_name + " = "
                    + self.get_cross_ib_backup_resource_name(guest_drawib_model, guest_submesh_model, slot_name)
                )

            for drawindexed_str in M_IniHelper.get_drawindexed_str_list(
                cross_entry["draw_call_list"],
                obj_name_draw_offset_dict=guest_drawib_model.obj_name_draw_offset,
            ):
                section.append(drawindexed_str)

    def add_cross_ib_resource_sections(self, ini_builder: M_IniBuilder, drawib_model):
        """Declare one empty resource per guest vertex-buffer backup.

        The sections carry no type and no filename on purpose: 3Dmigoto fills
        them at run time from the "ref <slot>" line that captures the live
        binding, so a backup always holds the buffer the mod had bound and
        never a copy taken at export time.
        """
        if not self.cross_ib_host_entries:
            return
        resource_section = M_IniSection(M_SectionType.ResourceBuffer)

        for submesh_model in drawib_model.submesh_model_list:
            if not self.submesh_has_cross_ib_draw_call(submesh_model):
                continue
            for slot_name in self.get_cross_ib_backup_slot_list(drawib_model):
                resource_section.append(
                    "[" + self.get_cross_ib_backup_resource_name(drawib_model, submesh_model, slot_name) + "]"
                )
                resource_section.new_line()

        # An empty section would only add a stray marker line to the INI.
        if not resource_section.empty():
            ini_builder.append_section(resource_section)

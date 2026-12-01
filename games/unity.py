"""
Unity-style mod exporters (vertex-shader and compute-shader variants).

This module used to hold a single ExportUnity class that picked the VS or
CS path by checking GlobalConfig.logic_name at runtime.  The registry now
maps every LogicName straight to the right variant, so the runtime check
is gone:

- UnityVsExporter: CPU pre-skinning presets (CPUSkinning, HIMI).
- UnityCsExporter: GPU pre-skinning games (NarakaM, AILIMIT).

All section builders live in games/base/sections.py; this file only
declares the section assembly order of each variant.
"""

from ..common.m_ini_builder import M_IniBuilder
from .base.cross_ib import CrossIBExporter
from .base import sections


class UnityVsExporter(CrossIBExporter):
    """Vertex-shader (CPU pre-skinning) Unity-style exporter."""

    def add_drawib_sections(self, ini_builder: M_IniBuilder, drawib_model):
        sections.add_unity_vs_texture_override_vlr_section(ini_builder=ini_builder, drawib_model=drawib_model)
        sections.add_unity_vs_texture_override_vb_sections(ini_builder=ini_builder, drawib_model=drawib_model, blueprint_model=self.blueprint_model)
        sections.add_unity_vs_texture_override_ib_sections(ini_builder, drawib_model, self.blueprint_model, cross_ib=self)
        sections.add_unity_vs_resource_vb_sections(ini_builder=ini_builder, drawib_model=drawib_model)
        self.add_cross_ib_resource_sections(ini_builder, drawib_model)
        sections.add_resource_texture_sections(ini_builder=ini_builder, drawib_model=drawib_model)


class UnityCsExporter(CrossIBExporter):
    """Compute-shader (GPU pre-skinning) Unity-style exporter."""

    @staticmethod
    def get_cross_ib_backup_slot_list(drawib_model) -> list:
        game_type = drawib_model.d3d11_game_type
        if not game_type.GPU_PreSkinning:
            return CrossIBExporter.get_cross_ib_backup_slot_list(drawib_model)

        # The compute dispatch reads Position and Blend before the indexed
        # draw. Capture its skinned output at vb0 and the other vertex inputs
        # bound for drawing (such as Texcoord at vb1).
        slots = {"vb0"}
        for category, slot in game_type.CategoryExtractSlotDict.items():
            if category not in {"Position", "Blend"} and slot.startswith("vb"):
                slots.add(slot)
        return sorted(slots)

    def add_drawib_sections(self, ini_builder: M_IniBuilder, drawib_model):
        sections.add_unity_vs_texture_override_vlr_section(ini_builder=ini_builder, drawib_model=drawib_model)
        sections.add_unity_cs_texture_override_vb_sections(ini_builder=ini_builder, drawib_model=drawib_model, blueprint_model=self.blueprint_model)
        sections.add_unity_cs_texture_override_ib_sections(ini_builder, drawib_model, self.blueprint_model, cross_ib=self)
        sections.add_unity_cs_resource_vertexlimit(ini_builder=ini_builder, drawib_model=drawib_model)
        sections.add_unity_cs_resource_vb_sections(ini_builder=ini_builder, drawib_model=drawib_model)
        self.add_cross_ib_resource_sections(ini_builder, drawib_model)
        sections.add_resource_texture_sections(ini_builder=ini_builder, drawib_model=drawib_model)

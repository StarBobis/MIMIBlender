"""Which game presets can consume the cross-IB render configuration.

Cross-IB rendering has two halves:

1. the blueprint half (the node scan, the Skip Draw validation and the two
   user entry points) is game neutral: it only fills
   ``DrawCallModel.cross_render_at_submesh`` with the host Submesh name,
2. the INI half recovers the guest vertex buffers during the host draw.
   Exporters with compatible vertex bindings can share this implementation.

A preset may therefore only be listed here when its exporter really turns
that annotation into sections. The standalone node can be added to any
blueprint. Its status message and the timeline controls use this list to
describe what the current preset can export.
"""

from .global_config import LogicName


# Everything the exports share, including the diagnostic prefix, so a user can
# search the console output for one string no matter which preset failed.
CROSS_IB_ERROR_PREFIX = "Cross-IB Render: "


# Presets whose exporter implements the cross-IB sections.
# - Naraka: the modded vertex data is written into the game's own vertex
#   buffers by a compute shader, so the guest backup captures those buffers.
# - GF2: the vertex buffer slots themselves are replaced by the mod's own
#   resource buffers, so the backup captures the mod's buffers.
# - PGR: its exporter owns the same compute-shader backup path as Naraka,
#   and its preset regression already verifies the generated host/guest INI.
# - Unity VS/CS: both shared exporters route the draw in the host section.
#   The compute variant captures the position stream after skinning.
# - ZZMI: the indexed draw captures live slots after the DRAW_TYPE bindings.
CROSS_IB_SUPPORTED_LOGIC_NAMES = (
    LogicName.Naraka,
    LogicName.GF2,
    LogicName.PGR,
    LogicName.CPUSkinning,
    LogicName.HIMI,
    LogicName.NarakaM,
    LogicName.AILIMIT,
    LogicName.ZZMI,
)


def supports_cross_ib(logic_name) -> bool:
    """Return True when this preset can export cross-IB render pairs."""
    return logic_name in CROSS_IB_SUPPORTED_LOGIC_NAMES

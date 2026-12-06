"""Legacy outline settings shim kept only so old imports stay harmless."""


def snapshot(node):
    """Outline recalculation is no longer configured on Generate Mod nodes."""
    return {}


def draw(node, layout):
    """No-op: legacy Outline Rebuild UI was removed in favor of MIMINode_Outline_Tangent_Recalc."""
    return None

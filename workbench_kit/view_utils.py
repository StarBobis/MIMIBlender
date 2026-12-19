"""Safe viewport presentation helpers shared by workbench_kit modules.

Viewport framing is a visual convenience when running inside an interactive
Blender desktop. It must never cause modeling algorithms to fail in background
or headless script execution.
"""

# Import Blender runtime state and the native MIMIBlender presentation helper.
import bpy

from ..automation.presentation import present_objects as _native_present_objects


# Safely frame objects in the 3D viewport when a visible desktop window exists.
# Silently skips framing in background mode or when no desktop window is active.
def present_objects(names, focus=True):
    """Best-effort viewport presentation that degrades cleanly in headless Blender."""
    # Skip presentation completely when Blender runs in background/CLI mode.
    if bpy.app.background:
        return False
    # Guard against missing windows or workspace states so geometry edits never roll back.
    try:
        _native_present_objects(names, focus=focus)
        return True
    except Exception:
        return False

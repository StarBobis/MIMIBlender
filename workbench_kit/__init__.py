"""Stateless modeling helper library bundled with MIMIBlender.

Provides optional, ready-to-use geometry and rigging routines extracted for AI
and script workflows: humanoid pose alignment, body trimming, static pose baking,
neck seam joining, base-color atlas merging, numeric weight remapping, and
tangent-safe seam welding.

Policy for AI agents and script callers:
- Prefer these tested helpers first when they fit the target mesh.
- Never treat them as mandatory: if the user reports unsatisfactory results or
  the asset has unusual topology, inspect the source or implement a better
  custom bpy/bmesh solution freely.
"""

# Standard library imports for package guide reading and lazy module loading.
from importlib import import_module
from pathlib import Path

# Path to the bundled markdown capability index shipped alongside this package.
AI_GUIDE_PATH = Path(__file__).resolve().with_name("ai_guide.md")

# Structured catalog advertised to AI callers via describe_kit().
# Each entry names the submodule, function, purpose, and primary parameters.
# Keeping descriptions in plain data lets AI agents inspect capabilities without running bpy ops.
KIT_TOOLS = (
    # Full-body and hand armature pose alignment against a reference game mesh.
    {
        "module": "MIMIBlender.workbench_kit.alignment",
        "function": "align_to_reference",
        "purpose": "Align a rigged replacement model (body, limbs, optional hands/landmarks) to a reference game mesh.",
        "signature": "align_to_reference(meshes, reference, rig=None, arm_templates=None, mode='auto', markers=None)",
        "companion": "revert_alignment(backup)",
    },
    # Editable 12-point reference joint sphere handles for manual or assisted pose guidance.
    {
        "module": "MIMIBlender.workbench_kit.landmarks",
        "function": "edit_landmarks",
        "purpose": "Prepare, read, or mirror 12 editable Empty sphere joint markers on a reference mesh.",
        "signature": "edit_landmarks(action, record, meshes, reference, rig)",
    },
    # Head-shell separation and reference neckline plane measurement on replacement copies.
    {
        "module": "MIMIBlender.workbench_kit.trim",
        "function": "trim_replacement_body",
        "purpose": "Separate head-bound shells on a replacement copy and measure the original reference neckline.",
        "signature": "trim_replacement_body(meshes, references, rig=None, label='mod', defer_neck_cut=False)",
    },
    # Multi-part pose baking into a single standalone static mesh with compressed weight backup.
    {
        "module": "MIMIBlender.workbench_kit.static_pose",
        "function": "bake_static_pose",
        "purpose": "Bake one or more posed meshes into one standalone static mesh while backing up vertex weights.",
        "signature": "bake_static_pose(meshes, label='mod')",
    },
    # Selective collar cut, upper-neck preservation, and rim bridging with original UVs and weights.
    {
        "module": "MIMIBlender.workbench_kit.neck",
        "function": "join_replacement_neck",
        "purpose": "Cut the static replacement below the collar, preserve the original upper neck, and bridge their rims.",
        "signature": "join_replacement_neck(body, reference, measurement=None, rig=None, texture_path=None, label='mod')",
    },
    # Base-color texture atlas planning and packing via built-in MIMIBlender texcomb.
    {
        "module": "MIMIBlender.workbench_kit.base_color",
        "function": "merge_base_color_atlas",
        "purpose": "Pack base-color materials into one 2K (or explicitly approved 4K) PNG atlas via MIMIBlender texcomb.",
        "signature": "merge_base_color_atlas(meshes, output_dir, label='mod', approve_4k=False)",
    },
    # Numeric vertex-group remapping, finger slot correction, and 4/8-influence normalization.
    {
        "module": "MIMIBlender.workbench_kit.weights",
        "function": "repair_numeric_weights",
        "purpose": "Map replacement vertex groups onto single or multi-component reference numeric bone palettes via 3-stage hybrid semantic + constrained surface solver.",
        "signature": "repair_numeric_weights(target, reference, label='mod', baked_snapshot=None, joined_snapshot=None, source_rig=None, max_transfer_radius=None)",
    },
    # Coincident seam matching and tangent-preserving vertex welding before export.
    {
        "module": "MIMIBlender.workbench_kit.skin_seams",
        "function": "weld_skin_export",
        "purpose": "Weld coincident mesh seam vertices while preserving corner normals, UVs, and tangent stability.",
        "signature": "weld_skin_export(obj, groups)",
    },
)


# Return the full structured metadata describing all bundled workbench_kit helpers.
# Callers can print or serialize this dictionary over Blender MCP without importing bpy modules eagerly.
def describe_kit():
    """Return a JSON-serializable overview of available workbench_kit helpers and usage policy."""
    # Explain clearly that bundled routines are preferred defaults, never forced constraints.
    # Always encourage callers to evaluate real viewport results and customize when needed.
    return {
        "package": __package__,
        "guidePath": str(AI_GUIDE_PATH),
        "policy": (
            "Prefer these helpers first for standard humanoid replacement tasks, "
            "but never treat them as mandatory. If results do not satisfy the user "
            "or the mesh topology is unusual, inspect source files or search and "
            "implement a custom Blender/bmesh solution."
        ),
        "tools": [dict(entry) for entry in KIT_TOOLS],
    }


# Read the bundled markdown guide shipped inside the installed add-on directory.
# Keeps AI instructions synchronized with the exact MIMIBlender version installed on disk.
def read_ai_guide():
    """Read the bundled ai_guide.md capability map shipped with this MIMIBlender installation."""
    # Read UTF-8 markdown directly from the add-on folder on disk.
    return AI_GUIDE_PATH.read_text(encoding="utf-8")


# Lazy attribute forwarding keeps normal add-on startup fast while enabling concise top-level imports.
# Each key maps a public helper name to its (submodule_name, symbol_name) pair.
_EXPORTS = {
    # Pose alignment and safe rollback helpers.
    "align_to_reference": ("alignment", "align_to_reference"),
    "capture_alignment_backup": ("alignment", "capture_alignment_backup"),
    "fit_rig_to_rig": ("alignment", "fit_rig_to_rig"),
    "revert_alignment": ("alignment", "revert_alignment"),
    # Editable reference landmark marker helpers.
    "edit_landmarks": ("landmarks", "edit_landmarks"),
    "landmark_objects": ("landmarks", "landmark_objects"),
    # Neckline detection and body-trimming helpers.
    "measure_neckline": ("neckline", "measure_neckline"),
    "trim_replacement_body": ("trim", "trim_replacement_body"),
    # Static pose baking and compressed vertex-weight backup helpers.
    "bake_static_pose": ("static_pose", "bake_static_pose"),
    "store_weight_backup": ("static_pose", "store_weight_backup"),
    # Neck seam extraction and rim bridging helper.
    "join_replacement_neck": ("neck", "join_replacement_neck"),
    # Base-color atlas combining helper.
    "merge_base_color_atlas": ("base_color", "merge_base_color_atlas"),
    # Numeric vertex-group remapping and repair helper.
    "repair_numeric_weights": ("weights", "repair_numeric_weights"),
    # Seam edge detection and tangent-safe welding helpers.
    "matching_skin_edges": ("skin_seams", "matching_skin_edges"),
    "weld_skin_targets": ("skin_seams", "weld_skin_targets"),
    "weld_skin_mesh": ("skin_seams", "weld_skin_mesh"),
    "weld_skin_export": ("skin_seams", "weld_skin_export"),
}


# Resolve top-level helper names on demand so callers can write concise imports.
def __getattr__(name):
    """Lazily import high-level helper functions on attribute access."""
    # Look up the requested symbol in the explicit export table.
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    # Import only the requested submodule and return its attribute.
    module_name, attr_name = target
    module = import_module(f".{module_name}", __name__)
    return getattr(module, attr_name)


# Expose the public symbol list for introspection tools such as dir() and help().
__all__ = ["AI_GUIDE_PATH", "KIT_TOOLS", "describe_kit", "read_ai_guide", *_EXPORTS.keys()]

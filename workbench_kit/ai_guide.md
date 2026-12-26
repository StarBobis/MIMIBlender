# MIMIBlender AI Capability Map

Use this map as a fast starting point when driving Blender through Blender MCP or Python scripts.
Inspect the actual source files inside the installed `MIMIBlender` directory whenever you need exact signatures, properties, or game-specific behavior.

## Usage Policy (Prefer First, Never Force)

1. **Prefer `MIMIBlender.workbench_kit` and built-in `MIMIBlender` operators first** for standard tasks (workspace import, humanoid pose alignment, body trimming, static pose baking, neck seam bridging, 2K base-color atlas packing, numeric vertex-group repair, and blueprint mod export).
2. **Never treat built-in helpers as mandatory**: if an automatic helper fails, produces artifacts, or the user says the result looks wrong (for example unusual collars, non-humanoid proportions, multi-layer outfits, or custom shading), freely revert, inspect the scene, search for better methods, and write custom `bpy` / `bmesh` / shader / INI scripts instead.
3. **Always verify actual Blender geometry, vertex groups, viewport screenshots, and exported `.ini` / `.buf` files** before claiming completion.

## 1. Stateless Modeling Helpers (`MIMIBlender.workbench_kit`)

Inspect the live catalog in Blender:

```python
from MIMIBlender.workbench_kit import describe_kit, read_ai_guide
print(describe_kit())
```

High-level entry points (all accept Blender objects or scene object names, with no external state machine required):

- **Pose alignment (3-Tier Rig-First Engine)**:
  - `from MIMIBlender.workbench_kit import align_to_reference, capture_alignment_backup, revert_alignment`
  - `summary = align_to_reference(meshes, reference, rig=None, arm_templates=None, mode="auto", markers=None)`
  - Automatically selects Tier 1 `rigToRig` (when scene armature or `SubMeshJson["Skeleton"]["Bones"]` exists), Tier 2 `weightedHands` (auto-synthesizing 20-point `arm_templates`), or Tier 3 symmetrically shell-filtered `bodyContours`.
  - Always inspect `summary["crossModelJointErrors"]`, `summary["torsoDeltaY"]`, `summary["qualityIssues"]`, and visually inspect front/side/hand viewport overlays before proceeding; pass `summary["backup"]` to `revert_alignment(...)` to roll back cleanly.
  - Editable 12-point reference handles: `from MIMIBlender.workbench_kit.landmarks import edit_landmarks, landmark_objects`.
- **Body trim & neckline measurement**:
  - `from MIMIBlender.workbench_kit import trim_replacement_body, measure_neckline`
  - `copies, info = trim_replacement_body(meshes, references, rig=None, label="mod", defer_neck_cut=False)`
- **Static pose bake & multi-mesh merge**:
  - `from MIMIBlender.workbench_kit import bake_static_pose`
  - `baked_objs, info = bake_static_pose(meshes, label="mod")`
  - Merges multi-part outfits into one static mesh and embeds a compressed vertex-weight backup in `mesh["mmt_workbench_weight_backup"]`.
- **Neck seam joining**:
  - `from MIMIBlender.workbench_kit import join_replacement_neck`
  - `joined_obj, info = join_replacement_neck(body, reference, measurement=None, rig=None, texture_path=None, label="mod")`
  - Automatically inherits reference-only vertex attributes (`COLOR`, `COLOR1`, `TEXCOORD1.xy`, affine `TEXCOORD2.xy`, etc.) onto the replacement body so BMesh white/zero defaults never leak into games like WWMI.
- **Base-color atlas merging (2K default, explicit 4K opt-in)**:
  - `from MIMIBlender.workbench_kit import merge_base_color_atlas`
  - `objs, info = merge_base_color_atlas(meshes, output_dir, label="mod", approve_4k=False)`
  - If `info.get("needs4kApproval")` is `True`, ask the user before retrying with `approve_4k=True`.
  - When converting a base-color PNG to DDS against a captured DiffuseMap (via blueprint texture nodes, `DDSReplacementStage`, or `MIMIBlender.texcomb.core.data_alpha.restore_data_alpha`), non-opaque shader-data alpha (such as WWMI's `~0.4`) is preserved automatically so the model does not glow in game.
- **Numeric vertex-group remapping & 3-stage hybrid weight solver**:
  - `from MIMIBlender.workbench_kit import repair_numeric_weights`
  - `weighted_obj, info = repair_numeric_weights(target, reference, label="mod", source_rig=None)`
  - `reference` accepts a single mesh or a `list` of sibling DrawIB component meshes (e.g. `["LOD0.c287ade0-3", "LOD0.c287ade0-4", "LOD0.c287ade0-5"]`) and auto-promotes multi-component WWMI workspaces to `scene.mimi_global_properties.import_merged_vgmap = 'MERGED'`.
  - Runs Stage A (locked neck seam weights), Stage B (100% semantic direct mapping for torso, limbs, UE4 twist chains, and 30 finger bones), and Stage C (constrained cloth/skirt KDTree transfer with lateral X isolation, zero-calf skirt protection, source-rig ancestor fallback, and WWMI 256 active-bone capacity guard).
- **Tangent-preserving seam welding**:
  - `from MIMIBlender.workbench_kit import matching_skin_edges, weld_skin_targets, weld_skin_mesh, weld_skin_export`

## 2. Structured Automation & Blueprint API (`MIMIBlender.automation`)

```python
from MIMIBlender import automation
print(automation.tools())
result = automation.dispatch({"action": "system.capabilities", "params": {}})
```

Key actions include `system.capabilities`, `scene.inspect`, `settings.inspect`, `settings.update`, `workspace.inspect`, `workspace.import`, `blueprint.inspect`, `blueprint.build`, `blueprint.validate`, `mod.export`, `mod.audit`, `job.inspect`, `job.cancel`, `skin.replay`.

## 3. Frequently Used Built-in Operators

- Workspace import: `bpy.ops.mimi.import_all_from_workspace()`
- Blueprint mod generation: `bpy.ops.mimi.generate_mod_blueprint("INVOKE_DEFAULT", tree_name=..., node_name=...)`
- Vertex-group cleanup (run in Object Mode with target mesh active):
  - `bpy.ops.mimi.merge_vertex_group_with_same_number()`
  - `bpy.ops.mimi.remove_not_number_vertex_group()`
  - `bpy.ops.mimi.fill_vertex_group_gaps()`
  - `bpy.ops.mimi.sort_vertex_group_by_name()`
  - `bpy.ops.mimiblender.vertex_group_rename_by_location()` (select reference first, target active)
- MMD cleanup:
  - `bpy.ops.mimi.remove_mmd_invalid_vertex_groups()`
  - `bpy.ops.mimi.remove_mmd_invalid_shape_keys()`

## 4. Source Directory Map (Read Directly When Needed)

- `workbench_kit/` — stateless modeling/rigging/neck/atlas/weight helpers listed above
- `automation/` — structured action dispatch, blueprint graph builders, workspace import, export jobs, `mcp_bridge.py`
- `blueprint/` — blueprint node classes (`MIMINode_Object_Info`, `MIMINode_Object_List`, `MIMINode_Result_Output`, `MIMINode_Hash_Texture_Global`, `MIMINode_Texture_Global`, `MIMINode_Texture_Bind`, etc.)
- `games/` — per-game exporters and conventions (`gimi`, `zzmi`, `wwmi`, `efmi`, `gf2`, `srmi`, `himi`, `naraka`, `unity`, etc.)
- `common/` — `mmt_import_helper.py`, `global_config.py`, `skin_replay.py`, `skin_review.py`, `texture_format_service.py`
- `utils/` — `vertexgroup_utils.py`, `part_split_utils.py`, `skeleton_helper.py`, `zzmi_tangent_utils.py`, `export_utils.py`
- `texcomb/` — built-in base-color texture combiner and DDS matching utilities

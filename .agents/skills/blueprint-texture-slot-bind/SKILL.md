---
name: blueprint-texture-slot-bind
description: Change per-object texture replacement in the blueprint (Slot Texture Bind, Global Slot Texture Bind, key switches); explains why a marked texture cannot be swapped per object and where the copy has to come from.
---

# Blueprint Texture Slot Bind

## The 3Dmigoto fact that drives the whole design

| Mark style | What the automatic pipeline writes | Can a draw reference it? |
|---|---|---|
| `SharedSlot` | `[Resource-<capture stem>]` + `filename = Textures\<hash>_<name>.dds` | yes, the section exists |
| `Slot` | only the image file `Textures\<DrawIB>-<submesh index>-<name>.dds` | **no** — there is no resource section |
| `Hash` | `[TextureOverride_Texture_<hash>]` + `this = Resource...` | global only, never per draw |

Consequences:

- A `Slot` mark replaces the texture for the **whole Submesh by file name**. Two objects of
  one Submesh therefore always look the same unless each row owns its own image file.
- `ps-t3 = Resource-<capture stem>` for a `Slot` mark is a **dangling reference**: 3Dmigoto
  keeps the previous binding, so the mod exports and the key toggles but the picture never
  changes. This is the classic "switch does nothing" report.
- `ResourceTex_<DrawIB>_<Object>_<slot>` (see `common/texture_output_naming.file_resource_stem`)
  is the only name that can differ per object.

## Where each piece lives

| Concern | File |
|---|---|
| Row RNA, node drawing, mark dropdown, generated-name preview | `blueprint/blueprint_node_texture.py` |
| Shared row gallery of the socketless managers (list, previews, chooser, panel order) | `blueprint/texture_row_ui.py` |
| Collecting rows into plain dicts at export time | `model/blueprint_model.py` `_collect_texture_bindings` |
| Deciding the resource + copy job per row | `model/drawib_model.py` `resolve_texture_slot_bindings` |
| Generated file names shared by UI and export | `common/texture_output_naming.py` |
| Conversion (exact format) status + batch convert | `common/texture_format_service.py`, `blueprint/texture_format_widgets.py` |
| Refreshing every texture node from one menu entry | `blueprint/texture_node_refresh.py` |
| Channel socket pairs of the connected texture nodes | `blueprint/texture_bind_channels.py` |
| Emitting lines inside the switch condition | `common/m_control_flow.py` |

## The two socketless managers share one gallery

`Global Hash Texture Replacement` and `Global Slot Texture Replacement` organise rows differently
on purpose (a hash is globally unique; a slot default belongs to one Submesh) **but must never
look different while being edited**. Both draw `texture_row_ui.draw_texture_row_panel`, so the
list class, the preview pair, the chooser operator, the refresh button and the order of the detail
box are single-sourced.

The node-specific half is a `TextureRowProfile` the node module registers at import time
(`register_profile(...)`), which is where `rows_prop` / `index_prop` / the field names live. The
connected `Targeted Hash Texture Replacement` registers the same profile because it owns the same
row RNA; it reuses the shared list, previews and chooser but draws its own detail box instead of
the shared one, because it alone carries switch conditions and the manual-format fallback.

The four node labels were renamed from `... Texture Bind` to `Targeted Slot/Hash Texture
Replacement` and `Global Slot/Hash Texture Replacement`. The old spellings stay in both
translation dictionaries and in `blueprint_node_base._LEGACY_TITLES_BY_IDNAME` (through
`_renamed_titles`), because a node title is instance data: a blueprint saved before the rename
carries the old spelling in whichever language was active then. Never delete those dictionary
rows, and never drop the current spelling from `_renamed_titles` — it is what keeps a migrated
title following the UI language afterwards.

Rules to keep:

- A profile field is display data only. Never move an export rule (restore bytes, ref backup,
  INI section shape) into the profile: `Disabled` means "write the original bytes back" for a
  hash row and "stop emitting the binding" for a slot row, and that stays in the export path.
- Each manager names its own disabled/empty/scope caption through the profile, so two identical
  panels still explain their different rule. Every panel that shows a row must show its rule:
  the connected node draws the same hash `disabled_hint` in its own detail box.
- Rows are found by `profile.key(item)` (`texture_hash` / `identity`) first and by the drawn
  position only as a fallback: a refresh can insert rows while the Blender file browser is open,
  while a duplicated identity or a row without one has no other way to be addressed.
- There is no conversion button anywhere. A row panel draws the status line only
  (`draw_row_status`), and Generate Mod converts every pending replacement in its own modal phase
  before it writes anything, reporting progress in the window status bar. Do not add a manual
  convert operator back: it can only duplicate work the export already owns.
- `original_path`, `replacement_path`, `set_file` and `warnings` are the only places that know
  the per-node RNA field names. Assigning a path goes through `set_file` because the Hash row
  has a property `update` callback that retypes the source, records that a replacement existed
  and clears stale mark fields.
- The panel contract (control order) is asserted in
  `tools/test_global_hash_blender.py::test_socketless_managers_share_one_panel`; extend that test
  when a control is added instead of letting the two nodes drift again.

## Legacy "conversion could not start" report

The old manual Convert operator treated `start_conversion(...) == 0` as failure,
even when a validated matching DDS had no plan and should be copied unchanged.
That is a historical false error, not proof that texconv is missing or the DDS
is damaged. The same generic report could also hide a real planning error; ask
for the first console exception when the supplied file is unavailable.

The operator was removed in `f6bfe1e`. Current file selection only assigns the
replacement; Generate Mod owns required conversion. Updating MMT does not
reload the Blender add-on: update MIMIBlender and restart Blender. Do not bring
back the old Convert button to make a screenshot look familiar.

Pin the no-op boundary with
`tools/test_global_hash_blender.py::test_matching_dds_is_a_successful_noop_not_a_startup_failure`.
It checks real file selection, no executable call, exact exported DDS bytes,
and a truncated-DDS negative that preserves prior output. A zero result with
current planning errors must not be reclassified as success.

[Diagnostic and user recovery steps](../../../docs/texture_conversion_startup_message.md).

## Channels: one node, several branches

`Slot Texture Bind` and `Hash Texture Bind` expose N pass-through channel pairs. **Channel N is
input N plus output N**, the same convention `_parse_custom_group` already uses for a group
instance. The node owns one row set; every channel shares it.

Rules:

- `texture_bind_channels.channel_inputs(node, from_socket)` is the only place that decides which
  input a visit follows. `BluePrintModel._parse_single_node_impl` must keep calling it for both
  node types; "parse all inputs" would emit every branch into every switch state.
- A single pair (every file saved before channels) and a node whose socket counts disagree fall
  back to "all inputs", because no pairing decision is possible or needed there.
- `+`/`-` create and remove one pair; the last pair and a wired pair are refused, so a node never
  silently drops out of the object flow and never deletes links.
- A `MARK` row resolves per object, so a multi-channel node may feed several Submeshes — but the
  mark name has to exist in each of them. `_mark_missing_submeshes` reports the gap inline, and
  `texture_format_service.collect_tree_jobs` pre-converts one job per upstream Submesh.
- `iter_object_sources` already follows every input, so the mark dropdown lists the union of the
  upstream Submeshes' marks; keep the dedupe by name.

## Rules to keep

1. A per-object row must own a file. `MARK` + `mark_file_path` (the row's own image) or a plain
   `Slot` mark (copy of the capture) both go through `_resolve_mark_image_resource`; only a
   `SharedSlot` mark without an image may reuse the shared resource.
2. Never bind a name the INI does not declare. If a new row type appears, add it to
   `object_texture_binding_resource_list` so `add_object_texture_binding_resource_sections`
   writes its `[Resource...]` block.
3. The row's own image is a real replacement source: `_row_file_path`, `job_for_row`,
   `row_target_format` and `row_status` must all see it, otherwise "Convert Now" and the status
   line silently ignore the row.
4. `MARK` rows resolve their original capture by **mark name** (`row_selectors`), external files
   by slot. A slot can carry several marks, so the name is the precise selector.
5. `GIMI` submits known mark names through `Resource\GIMI\...`; those rows cannot carry a
   per-object image and must keep rejecting it loudly.
6. When two switch states bind the same resource for one object and slot, the switch cannot
   change anything — `_warn_identical_switch_states` prints the warning. Keep that check alive
   whenever the resolver changes.

## Supporting the duplicate-Object-Info switch flow

`Object Info -> Slot Texture Bind -> Switch Key (Status N)` needs one branch per state. Each
branch produces its own `DrawCallModel` for the same object; the geometry is merged twice and
the two draws differ only in their condition and their slot lines. `downstream_switch_state`
in the node file reads that wiring back so the node can show "state 2 of 2" instead of leaving
the user guessing whether the key is connected.

## Colour space of a replacement (texconv)

A replacement is converted to the capture's DXGI format, width/mips and header style. The
colour space is a separate decision and the historical bug was to pass both `-srgbi` and
`-srgbo` unconditionally: texconv then declares both ends sRGB, performs **no** conversion and
only re-tags the bytes. Measured with the bundled texconv:

| Source | Target | Flags | Stored value for sRGB 16..112 |
|---|---|---|---|
| sRGB PNG | BC7_UNORM_SRGB | `-srgbi -srgbo` | unchanged (correct) |
| sRGB PNG | BC6H_UF16 | `-srgbi` | linear `0.0052` (correct); with both flags `0.0627`, ~12x too bright |
| linear DDS | BC7_UNORM_SRGB | `-srgbo` | encoded back to `16..112`; with both flags stays dark |
| normal/mask data | any | `-srgbi -srgbo` | values untouched |

Rules in `texcomb/core/dds_match.py`:

- `source_color_space()`: DDS from its DXGI format; PNG/JPEG/BMP/TGA are sRGB.
- `colour_flags()`: AUTO by default; `DATA_ROLE_TOKENS` (normal, mask, roughness, metallic,
  occlusion, specular, gloss, smoothness, height, displacement, materialmap, aomap) mean data.
- `run_conversion_plan()` emits both flags only when the spaces are equal or the row is data;
  otherwise exactly `-srgbi` or `-srgbo`. `ConversionPlan` carries the decision and
  `ConversionCache` keys it (bump `CACHE_VERSION` when the flags change).
- The row has a `Color Space` override (`AUTO/SRGB/LINEAR/DATA`) for a DDS whose editor dropped
  the sRGB tag; the node status shows the treatment, e.g. `Converts on export: BC6H_UF16
  (sRGB -> linear)`.

## Generate Mod owns the conversion

There is no manual conversion step left. The row panels draw a status line only, and Generate Mod
converts every pending replacement itself. Two independent guarantees make that safe:

- `ui_func_export.MMTGenerateModBlueprint.invoke` collects the rows whose plan is not None,
  starts the same background service, and waits on a modal timer. `window_manager.progress_*`
  draws the bar and `_set_progress_status()` writes "Converting 3/12: <file>" into the status
  text, so a large blueprint never looks frozen. ESC cancels; a conversion error aborts the
  export with the offending row's label instead of writing a wrong-format texture.
- `ConversionCache.key()` hashes the source **bytes**, and the export copy stage calls
  `prepare_replacement_job` for every registered row, so a Photoshop re-save is a cache miss and
  is converted during the export itself even if the modal phase were skipped.

`texture_format_service.cache_root()` resolves `%LOCALAPPDATA%/MIMIBlenderTextureCache/<workspace>`
automatically. The output node exposes cache usage and clearing, and legacy scene folder values are
ignored. In Blender tests that clear the cache, redirect `GlobalConfig.path_appdata_local` to a
fixture under `tmp/`. To test the export write boundary, patch `cache_root()` to return a path
inside the fixture's source directory.

`Refresh Blueprint` (`mimi.refresh_blueprint`, node editor context menu) is therefore a pure
metadata pass: it rebuilds the Submesh list, re-resolves the object nodes and calls
`blueprint/texture_node_refresh.py` to re-read every texture node (nested groups included). It
must not start conversions again - a refresh that secretly bakes textures makes the command look
slow for no visible reason. A row the user never touches is still converted when the Mod is
generated; never add a rule that makes the export depend on a previously pressed button.

## Regenerating keeps the newer file

`M_IniHelper._refresh_generated_texture()` is the one rule for every generated texture: the
automatic Slot / Hash / SharedSlot copies, the global hash rows and the per-object replacement
images all go through it.

- identical bytes: nothing is touched (a repeated export stays free);
- target missing: copy;
- **target newer than its source: keep it** and print `kept the generated texture you edited by
  hand`, because artists re-save the generated DDS from Photoshop/NVTT to fix a colour and the
  next export used to restore the capture over that fix;
- otherwise (source edited, workspace re-extracted): copy.

The copy carries the source timestamp (`os.utime`), so "newer" stays meaningful across exports.
A converted replacement passes `source_stamp_path` = the picture the user picked, never the
temporary conversion product (whose time is when texconv ran).

Two earlier rules were each wrong for somebody: "target exists -> skip" kept yesterday's picture
after a re-extract, and "always copy when the bytes differ" (1.0.66) overwrote a hand-corrected
texture on the next export. Do not go back to either.

## Mark identity is a string, not an enum index

Blender persists a dynamic `EnumProperty` as an **integer index**. The mark dropdown is rebuilt
from the Submesh JSON, so re-extracting, re-marking or switching the active workspace silently
rebound rows to another mark (exactly "the generated texture is not the one I specified").
`MIMITextureSlotItem` / `MIMITextureHashItem` now store `mark_name_value` (the identifier) and
`mark_name_of(item)` is the only reader; the enum is just the picker and its update callback
writes the string. Old rows migrate on first read. Never read `item.mark_name` directly again.

## Verification

```
python tools/test_texture_bind_ini.py                 # resolver, aliases, switch states
python tools/test_hash_texture_bind_ini.py            # hash rows, shared slot copy
python tools/test_texture_format_color_space.py       # real texconv colour matrix (no Blender)
python tools/test_texture_format_conversion.py        # exact-format end-to-end (needs Pillow)
python tools/check_i18n.py                            # every tr() msgid has a zh_CN entry
python tools/run_blueprint_checks.py <blender.exe>     # real Blender suites
blender -b --factory-startup --python tools/test_global_hash_blender.py
                                                      # refresh, chooser, panel parity
```

The Blender suites need the executable spelled out (`"C:\Program Files\Blender Foundation\
Blender 5.2\blender.exe"`); `blender` is not on PATH on this machine. `test_global_hash_blender.py`
is not part of `run_blueprint_checks.py`, so run it separately when touching either manager.

A headless export of a user blend is the fastest end-to-end check: point
`scene.mimi_global_properties` at a `CUSTOM` workspace, set `generate_mod_folder_path` to a temp
folder, call `ui_func_export.generate_mod_from_output_node`, then decode the produced
`Textures/*.dds` with the bundled texconv and compare the values with the source image.

`tools/check_i18n.py` already reports 11 missing keys from `recycle/component_routing_blender.py`
on a clean checkout (plus about 22 unused legacy keys); compare the MISSING/UNUSED counts before
and after a change instead of expecting a zero exit code.

`tools/test_blueprint_blender.py::test_wwmi_connected_hash_file_export` fails on a clean
checkout too (its `WWMIInfoHelper` stub has no `shapekeys`); do not read that as a regression
of a texture change.

# Cross-IB rendering

Status labels used here: **verified** (reproduced from the current source or a
committed test), **hypothesis** (consistent with the code but not observed),
**unverified** (no evidence either way).

## What the feature actually moves

A cross-IB pair moves where a draw call is *issued*, not which index buffer it
uses. The guest's `drawindexed` lines are removed from the guest Submesh
section and appended to the host Submesh section, so the guest geometry is
rendered while the host's pixel shader and textures are bound. Every draw still
binds its own index buffer (`ib = <guest IB>`).

**Verified**: `games/naraka/exporter.py` (`add_naraka_cs_texture_override_ib_sections`),
`games/gf2/exporter.py` (`add_unity_vs_texture_override_ib_sections`), and the
INI text asserted by `tools/test_naraka_cross_ib_blender.py` and
`tools/test_gf2_cross_ib.py`.

Consequence: the name "cross-IB" is a modder shorthand. What crosses is the
TextureOverride section.

## Why the vertex-buffer backup exists

A guest's vertex buffers are only bound while the game draws that guest. By the
time the host section runs, `vb0..vbN` point at the host's buffers. The guest
section therefore ends with one `ref` line per slot:

```ini
Resource_LOD0_200_0_BK_VB0 = ref vb0
```

and the host section restores them right before re-emitting the guest draw:

```ini
ib = Resourced58050d1_LOD0-200-0_IB
vb0 = Resource_LOD0_200_0_BK_VB0
vb2 = Resource_LOD0_200_0_BK_VB2
```

The backup resources are declared with no `type` and no `filename`; 3Dmigoto
fills them from the live binding at run time.

**Verified**: generated INI of `tools/test_gf2_cross_ib.py` (structure, ordering,
resource declarations).

## Per-preset slot list

| preset | slots backed up | why |
| --- | --- | --- |
| Naraka | `vb0`, `vb1` | Its compute path writes the skinned position into the game's own VB and replaces the texcoord stream; the blend data never reaches the final draw. |
| GF2 (GPU types) | `vb0`, `vb1`, `vb2` | The blend stream (BLENDWEIGHTS/BLENDINDICES) has its own slot and the game's own skinning reads it. |
| GF2 (CPU-drawn types) | `vb0` | The whole vertex stream lives in one slot. |
| PGR | `vb0`, `vb1` | Its compute path has the same position/texcoord backup shape as Naraka, while the exporter remains PGR-branded. |
| ZZMI (DX11) | Live `vb0` and the vertex slots recorded in the game type, typically `vb1` and `vb2` for GPU types | The Blend override binds Texcoord and Blend before `checktextureoverride = ib` in `DRAW_TYPE` 2/4. The IB override captures those bindings and the live position stream. |

The list is derived from the game type
(`GF2Exporter.get_cross_ib_backup_slot_list`), not hard-coded, so a type with a
different slot split works without editing the exporter.

**Verified**: `tools/test_gf2_cross_ib.py` asserts all three slots for a GPU
type and exactly one for a CPU type.

The Blender export test covers ZZMI CPU and GPU layouts, including source
index offsets, switch conditions and restoration of local draws when a pair
is removed. ProjectBunny DX12 handles named references and vertex-slot copies
through different commands. The DX11 `Resource = ref vbN` assignment has no
DX12 vertex-slot handler, and `copy recording` snapshots are scoped to one
command list. Cross-IB support for `ZZMIDX12` requires its own runtime path.

PGR uses the shared blueprint post-processor and its own exporter copy.
**Verified**: `tools/test_pgr_preset.py` checks the generated PGR host/guest
sections, and `tools/test_naraka_cross_ib_blender.py` checks that PGR reaches
the shared node path.

## Constraints the exporter enforces

- The standalone pair node and the DrawIndexed timeline controls are available
  under every preset. The blueprint resolves pairs for the selected output;
  Generate Mod checks the selected writer's `cross_ib_host_entries` and reports
  an error before writing the mod if requested draws have no export plan.
  Empty pairs, muted nodes and disabled timelines do not request routing.
- The host object must be part of the export and must map to exactly one
  Submesh (`collect_cross_ib_host_entries`, `_resolve_host_submesh_name`).
- A Submesh that takes part in a pair cannot be Skip Draw: its section would
  never run, so the backup would stay empty (`common/skip_draw.py`).
- Two requests for the same draw with different hosts abort the export
  instead of leaving half the draws rewritten.

## Unverified / hypotheses

- **Hypothesis**: the host draw must be issued after the guest draw in the same
  frame. The backup is filled by the guest section, so a host that is drawn
  first would restore an empty resource on the first frame. No capture was
  taken to confirm the draw order.
- **Unverified**: how a GF2 host shader behaves when the guest uses a different
  `vb1` variant (28 / 24 / 20 bytes). The host's input layout reads the guest's
  buffer, so a mismatched element layout should produce wrong UVs or normals.
  Nothing in code prevents such a pair today.
- **Unverified in game**: none of this change was run in either game. The
  regression tests only prove the generated INI.

## Blueprint node display callback regression (2026-11-07)

The reported failure was a `TypeError` for missing `layout` in Object List,
Object Group and Result Output node drawing. Their original methods accept
`(self, context, layout)`, but the shared collaboration wrapper declared only
`(self, context, *args, **kwargs)`. This affected ordinary unbound blueprints too.

The wrapper now gives both `draw_buttons` and `draw_buttons_ext` an explicit
three-argument callback. Operator `execute` retains its two-argument contract.
The shared read-only source context, original callbacks and failure handling
remain in use. No cross-IB export rules or user project resources are changed.

**Verified offline**: `python -B tools/test_automation_ui_callbacks.py` first
reproduced the missing-layout failures with the old wrapper, then passed all
seven cases with the corrected wrapper. Dispatch is modeled from the callable's
actual positional slots, not `inspect.signature`, whose wrapped metadata would
hide the bug. Tests also cover keyword layout diagnostics, bound context cleanup,
operator errors and restoration of both draw callbacks during unregister.

**Not verified this run**: actual native Blender redraw and in-game output.
No Blender desktop was running and MCP was unavailable. Do not inherit earlier
visible-test results as evidence for this fix. On a visible desktop, reopen the
cross-IB blueprint and check Object List, Object Group and Result Output controls
in both the node editor and extended properties without repeated tracebacks.
A fresh Blender session loads the corrected callbacks; no project rewrite is
needed. If the old session is still running elsewhere, save work before restarting.

## Acceptance

```text
python tools/test_gf2_cross_ib.py
python tools/test_pgr_preset.py
blender -b --factory-startup --python-exit-code 1 --python tools/test_naraka_cross_ib_blender.py
```

In-game check, still outstanding: build a two-Submesh mod with one pair and
confirm the guest appears at the host's draw with the host's material and its
own silhouette.

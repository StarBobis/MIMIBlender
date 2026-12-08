"""Cross-IB timeline-level batch regression tests.

The batch feature has two layers:

1. the parser stamps every draw of a DrawIndex timeline with the timeline's
   graph-provenance key (covered by test_dynamic_animation_blender.py),
2. the shared post-processor turns that key into one host Submesh and rejects
   ambiguous or contradictory configurations (covered here).

The post-processor lives with the Naraka preset but serves every preset in
common/cross_ib_support.py, so the last check also proves that the support
list, not a hard-coded game name, decides which presets may use it.

Run with:
    blender -b --factory-startup --python-exit-code 1 --python this_file
"""
import sys
import types
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "naraka_cross_ib_test_addon"
package = types.ModuleType(PACKAGE_NAME)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE_NAME] = package

from naraka_cross_ib_test_addon.common.global_config import GlobalConfig, LogicName
from naraka_cross_ib_test_addon.common.m_ini_builder import M_IniBuilder
from naraka_cross_ib_test_addon.games import get_exporter_class, get_tree_post_processor
from naraka_cross_ib_test_addon.model.draw_call_model import DrawCallModel
from naraka_cross_ib_test_addon.blueprint.blueprint_node_group import GROUP_NODE_IDNAME
from naraka_cross_ib_test_addon.blueprint.blueprint_node_time_switch import (
    MIMINode_TimeSwitch,
    time_switch_owner_key,
)
from naraka_cross_ib_test_addon.games.naraka.nodes import MIMINode_NarakaCrossIBRender
from naraka_cross_ib_test_addon.games.naraka.cross_ib import apply_cross_ib_render_nodes


HOST_SUBMESH = "LOD0.host-0"
GUEST_SUBMESH = "LOD0.guest-3"
TIMELINE_KEY = "Blueprint::Timeline"


def rejects(function, expected_message):
    """Assert that a call fails with the specific diagnostic we expect."""
    try:
        function()
    except ValueError as error:
        assert expected_message in str(error), str(error)
    else:
        raise AssertionError("Expected validation error: " + expected_message)


def make_draw(obj_name, submesh_name, owner_key=""):
    """One parsed draw call with the fields the post-processor reads."""
    draw = DrawCallModel(obj_name=obj_name, submesh_name=submesh_name)
    draw.time_switch_owner_key = owner_key
    return draw


def make_model(draw_list, parsed_keys):
    """Minimal model surface used by the tree post-processor."""
    return types.SimpleNamespace(
        ordered_draw_obj_data_model_list=list(draw_list),
        parsed_time_switch_owner_keys=set(parsed_keys),
    )


def make_time_node(name="Timeline", enabled=True, host_name="Host", muted=False):
    """Fake DrawIndex timeline node; the real class supplies the bl_idname."""
    host_object = None
    if host_name:
        host_object = types.SimpleNamespace(name=host_name, type='MESH')
    node = types.SimpleNamespace(
        bl_idname=MIMINode_TimeSwitch.bl_idname,
        mute=muted,
        name=name,
        id_data=types.SimpleNamespace(name="Blueprint"),
        cross_ib_enabled=enabled,
        cross_ib_host_object=host_object,
    )
    node.as_pointer = lambda: id(node)
    return node


def make_cross_node(pair_list):
    """Fake manual Cross-IB node with (source, target) rows."""
    pairs = []
    for source_name, target_name in pair_list:
        pairs.append(types.SimpleNamespace(source_object=source_name, target_object=target_name))
    return types.SimpleNamespace(
        bl_idname=MIMINode_NarakaCrossIBRender.bl_idname,
        mute=False,
        name="CrossIB",
        pairs=pairs,
    )


def make_group_node(child_tree):
    """Fake custom group node so the scan has to recurse into its tree."""
    return types.SimpleNamespace(
        bl_idname=GROUP_NODE_IDNAME,
        mute=False,
        node_tree=child_tree,
    )


def make_tree(node_list):
    return types.SimpleNamespace(nodes=list(node_list))


def run_with_logic(logic_name, tree, model):
    """Run the post-processor under a chosen preset and restore it afterwards."""
    original_logic_name = GlobalConfig.logic_name
    GlobalConfig.logic_name = logic_name
    try:
        apply_cross_ib_render_nodes(tree, model)
    finally:
        GlobalConfig.logic_name = original_logic_name


def run_naraka(tree, model):
    run_with_logic(LogicName.Naraka, tree, model)


def test_batch_marks_every_frame():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw_list = [
        make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY),
        make_draw("Frame1", GUEST_SUBMESH, TIMELINE_KEY),
        make_draw("Frame2", GUEST_SUBMESH, TIMELINE_KEY),
    ]
    model = make_model([host_draw] + frame_draw_list, [TIMELINE_KEY])

    run_naraka(make_tree([make_time_node()]), model)

    assert all(draw.cross_render_at_submesh == HOST_SUBMESH for draw in frame_draw_list)
    assert host_draw.cross_render_at_submesh == ""
    print("PASS: every frame of one timeline is marked with the host Submesh")


def test_manual_pair_still_works():
    host_draw = make_draw("Host", HOST_SUBMESH)
    guest_draw = make_draw("Guest", GUEST_SUBMESH)
    model = make_model([host_draw, guest_draw], [])

    run_naraka(make_tree([make_cross_node([("Guest", "Host")])]), model)

    assert guest_draw.cross_render_at_submesh == HOST_SUBMESH
    assert host_draw.cross_render_at_submesh == ""
    print("PASS: the original manual pair path is unchanged")


def test_group_nested_timeline_is_found():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, frame_draw], [TIMELINE_KEY])
    inner_tree = make_tree([make_time_node()])
    root_tree = make_tree([make_group_node(inner_tree)])

    run_naraka(root_tree, model)

    assert frame_draw.cross_render_at_submesh == HOST_SUBMESH
    print("PASS: a timeline inside a custom group is found by the scan")


def test_conflicting_hosts_are_rejected():
    host_draw = make_draw("Host", HOST_SUBMESH)
    other_host_draw = make_draw("OtherHost", "LOD0.other-1")
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, other_host_draw, frame_draw], [TIMELINE_KEY])
    tree = make_tree([
        make_time_node(),
        # The manual pair asks for a different host for the same draw.
        make_cross_node([("Frame0", "OtherHost")]),
    ])

    rejects(lambda: run_naraka(tree, model), "two different host Submeshes")
    print("PASS: a timeline and a manual pair cannot disagree silently")


def test_frames_already_at_host_are_rejected():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", HOST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, frame_draw], [TIMELINE_KEY])

    rejects(
        lambda: run_naraka(make_tree([make_time_node()]), model),
        "needs no cross-IB",
    )
    print("PASS: frames already inside the host Submesh produce a clear error")


def test_missing_host_is_rejected():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, frame_draw], [TIMELINE_KEY])

    rejects(
        lambda: run_naraka(make_tree([make_time_node(host_name=None)]), model),
        "no host object",
    )
    print("PASS: enabling the batch without a host object is rejected")


def test_empty_timeline_is_rejected():
    host_draw = make_draw("Host", HOST_SUBMESH)
    model = make_model([host_draw], [TIMELINE_KEY])

    rejects(
        lambda: run_naraka(make_tree([make_time_node()]), model),
        "no exported frame objects",
    )
    print("PASS: a connected timeline without exported frames is rejected")


def test_unconnected_timeline_is_ignored():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    # The key is not in the parsed set: the timeline is not wired to the output.
    model = make_model([host_draw, frame_draw], [])

    run_naraka(make_tree([make_time_node()]), model)

    assert frame_draw.cross_render_at_submesh == ""
    print("PASS: an unconnected timeline node does not affect the export")


def test_muted_timeline_is_ignored():
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, frame_draw], [TIMELINE_KEY])

    run_naraka(make_tree([make_time_node(muted=True)]), model)

    assert frame_draw.cross_render_at_submesh == ""
    print("PASS: a muted timeline node does not affect the export")


def test_host_with_multiple_submeshes_is_rejected():
    host_draw_a = make_draw("Host", "LOD0.host-0")
    host_draw_b = make_draw("Host", "LOD0.host-1")
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw_a, host_draw_b, frame_draw], [TIMELINE_KEY])

    rejects(
        lambda: run_naraka(make_tree([make_time_node()]), model),
        "more than one Submesh",
    )
    print("PASS: a host object with two Submeshes is rejected")


def test_source_equal_to_target_is_rejected():
    host_draw = make_draw("Host", HOST_SUBMESH)
    model = make_model([host_draw], [])

    rejects(
        lambda: run_naraka(make_tree([make_cross_node([("Host", "Host")])]), model),
        "must be different objects",
    )
    print("PASS: a self-referencing manual pair is rejected")


def test_support_list_decides_the_preset():
    # Timeline frames and standalone pairs use the same preset registration.
    for preset in (LogicName.GF2, LogicName.ZZMI):
        host_draw = make_draw("Host", HOST_SUBMESH)
        frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
        model = make_model([host_draw, frame_draw], [TIMELINE_KEY])
        run_with_logic(preset, make_tree([make_time_node()]), model)
        assert frame_draw.cross_render_at_submesh == HOST_SUBMESH
        print("PASS:", preset, "timeline renders at the host Submesh")

    unsupported_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    unsupported_model = make_model([make_draw("Host", HOST_SUBMESH), unsupported_draw], [TIMELINE_KEY])
    rejects(
        lambda: run_with_logic(LogicName.GIMI, make_tree([make_time_node()]), unsupported_model),
        "no cross-IB export",
    )
    print("PASS: a preset without exporter support is rejected")


def test_pgr_uses_the_shared_cross_ib_path():
    # PGR has its own exporter copy, but the blueprint-side scan is shared.
    # Leaving PGR out of the support list hides the node even though the
    # exporter already writes the guest backup and host draw blocks.
    host_draw = make_draw("Host", HOST_SUBMESH)
    frame_draw = make_draw("Frame0", GUEST_SUBMESH, TIMELINE_KEY)
    model = make_model([host_draw, frame_draw], [TIMELINE_KEY])

    run_with_logic(LogicName.PGR, make_tree([make_time_node()]), model)

    assert frame_draw.cross_render_at_submesh == HOST_SUBMESH
    print("PASS: PGR uses the shared cross-IB blueprint path")


def test_shared_cross_ib_ini():
    # Use the production preset registry, post-processor and INI builders.
    # Only the extracted meshes and their captured layouts are fixtures.
    sys.path.insert(0, str(ROOT / "tools"))
    import test_gf2_cross_ib as fixture
    import test_naraka_shapekeys as buffers

    def render(preset, host_model, guest_model):
        # Resolve the exporter through the same registry used by Generate Mod.
        blueprint = fixture.FakeBlueprintModel([host_model, guest_model])
        with patch.object(GlobalConfig, "logic_name", preset):
            exporter = get_exporter_class(preset)(blueprint)
            builder = M_IniBuilder()
            for drawib in exporter.drawib_model_list:
                exporter.add_drawib_sections(builder, drawib)
            return "\n".join(line for section in builder.ini_section_list for line in section.SectionLineList)

    # The standalone node remains editable when the current exporter skips it.
    assert get_tree_post_processor(LogicName.GIMI) is None
    for preset, gpu in ((LogicName.CPUSkinning, False), (LogicName.HIMI, True),
                        (LogicName.AILIMIT, False), (LogicName.AILIMIT, True), (LogicName.NarakaM, True),
                        (LogicName.ZZMI, False), (LogicName.ZZMI, True)):
        host = make_draw("Host", HOST_SUBMESH)
        guest = make_draw("Guest", GUEST_SUBMESH)
        local = make_draw("Local", GUEST_SUBMESH)
        for draw in (host, guest, local):
            draw.index_count = 3
        guest.work_key_list = [types.SimpleNamespace(key_name="$switch", tmp_value=1)]
        model = make_model([host, guest, local], [])
        assert get_tree_post_processor(preset) is apply_cross_ib_render_nodes
        run_with_logic(preset, make_tree([make_cross_node([("Guest", "Host")])]), model)

        guest_part = fixture.build_submesh(GUEST_SUBMESH, 3, [guest, local])
        host_part = fixture.build_submesh(HOST_SUBMESH, 0, [host])
        guest_model = fixture.build_drawib_model(buffers, "12345678", "Guest", [guest_part], gpu)
        host_model = fixture.build_drawib_model(buffers, "abcdef01", "Host", [host_part], False)
        guest_model.obj_name_draw_offset = {id(guest): 90, id(local): 30}
        expected_slots = {"vb0"}
        if gpu:
            expected_slots.add("vb1")
            # HIMI reads Blend in vb1 during skinning and Texcoord from vb1
            # during drawing. Compute presets feed Position and Blend via CS.
            slots = guest_model.d3d11_game_type.CategoryExtractSlotDict
            if preset == LogicName.ZZMI:
                # The indexed DRAW_TYPE 2/4 path binds Texcoord and Blend
                # before checking the IB. The live position stream is in vb0.
                expected_slots.add("vb2")
            elif preset == LogicName.HIMI:
                slots["Blend"] = "vb1"
            else:
                slots.update(Position="cs-t0", Blend="cs-t1")

        ini = render(preset, host_model, guest_model)
        host_ini = fixture.extract_ini_block(ini, "[TextureOverride_abcdef01_" + HOST_SUBMESH + "]")
        guest_ini = fixture.extract_ini_block(ini, "[TextureOverride_12345678_" + GUEST_SUBMESH + "]")
        if preset == LogicName.ZZMI and gpu:
            preskin = fixture.extract_ini_block(ini, "[TextureOverride_VB_12345678_Guest_PreSkinning]")
            assert preskin.index("if DRAW_TYPE == 2 || DRAW_TYPE == 4") < preskin.index("vb2 = Resource12345678Blend")
            assert preskin.index("vb2 = Resource12345678Blend") < preskin.index("checktextureoverride = ib")
        assert "drawindexed = 3,30,0" in guest_ini
        assert "drawindexed = 3,90,0" not in guest_ini and ini.count("drawindexed = 3,90,0") == 1
        assert host_ini.index("drawindexed = 3,0,0") < host_ini.index("ib = Resource12345678_")
        assert host_ini.index("if $switch == 1") < host_ini.index("drawindexed = 3,90,0") < host_ini.index("endif")
        # Every captured slot needs a declaration and a rebind before the draw.
        assert {line.split(" = ref ")[1] for line in guest_ini.splitlines() if "_BK_" in line} == expected_slots
        for slot in expected_slots:
            backup = "Resource_" + guest_model.get_submesh_unique_key(guest_part) + "_BK_" + slot.upper()
            assert "[" + backup + "]" in ini and backup + " = ref " + slot in guest_ini
            assert host_ini.index(slot + " = " + backup) < host_ini.index("drawindexed = 3,90,0")

        # Removing the pair must put the draw back with its local sibling.
        guest.cross_render_at_submesh = ""
        text = render(preset, host_model, guest_model)
        local_ini = fixture.extract_ini_block(text, "[TextureOverride_12345678_" + GUEST_SUBMESH + "]")
        assert "_BK_" not in text and text.count("drawindexed = 3,90,0") == 1
        assert "drawindexed = 3,90,0" in local_ini and "drawindexed = 3,30,0" in local_ini
        print("PASS:", preset, "GPU" if gpu else "CPU", "cross-IB slots, offsets and conditional draw")


def main():
    # The provenance helper itself must stay stable because the parser and the
    # post-processor independently rebuild it from the same node.
    assert time_switch_owner_key(make_time_node()) == TIMELINE_KEY

    test_batch_marks_every_frame()
    test_manual_pair_still_works()
    test_group_nested_timeline_is_found()
    test_conflicting_hosts_are_rejected()
    test_frames_already_at_host_are_rejected()
    test_missing_host_is_rejected()
    test_empty_timeline_is_rejected()
    test_unconnected_timeline_is_ignored()
    test_muted_timeline_is_ignored()
    test_host_with_multiple_submeshes_is_rejected()
    test_source_equal_to_target_is_rejected()
    test_support_list_decides_the_preset()
    test_pgr_uses_the_shared_cross_ib_path()
    test_shared_cross_ib_ini()
    print("ALL NARAKA CROSS-IB BATCH CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

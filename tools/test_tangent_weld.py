"""Unit tests of the verified GIMI TANGENT weld, runnable without Blender.

    python tools/test_tangent_weld.py

The module under test imports numpy only, so this file needs no ``bpy``.  When
``MIMI_TANGENT_REFERENCE_LIB`` points at the delivered HoyoRender library and
``MIMI_TANGENT_REFERENCE_MESHES`` at a folder of ``*.npz`` mesh dumps, the same
geometry is also cross-checked against that library and the checks are
reported; without those variables those cases are skipped, never faked.
"""

import importlib.util
import os
import sys
import unittest
from pathlib import Path

import numpy

ROOT = Path(__file__).resolve().parents[1]

# The add-on package imports bpy at import time, so the module under test is
# loaded straight from its file; it only needs numpy.
_spec = importlib.util.spec_from_file_location(
    "tangent_weld", ROOT / "utils" / "tangent_weld.py")
tangent_weld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tangent_weld)


def two_triangles():
    """Two triangles that share the position (0, 0, 0)."""
    positions = numpy.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [-1.0, 0.0, 0.0],
    ], dtype=numpy.float32)
    triangles = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
    return positions, triangles


def asymmetric_fan():
    """Two triangles at one shared position with different normals and angles.

    The corner angle at the origin is 90 degrees on the first triangle and 45
    degrees on the second, so the angle-weighted and the equal-weighted weld
    disagree there while every other position has a single corner.
    """
    positions = numpy.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0],
        [2.0, 0.0, 0.0],
        [1.0, 0.0, 1.0],
    ], dtype=numpy.float32)
    triangles = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
    return positions, triangles


def bowtie():
    """Two opposite triangles that cancel exactly at their shared position.

    Only the origin is shared, so the cancellation happens on exactly one
    position group; both triangles have the same area, so the fallback picks
    the lowest triangle index.
    """
    positions = numpy.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0],
        [0.0, -1.0, 0.0],
        [-1.0, 0.0, 0.0],
    ], dtype=numpy.float32)
    triangles = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
    return positions, triangles


def near_coincident_fan():
    """Two triangles whose shared position differs only in the third decimal.

    Rounding to one decimal welds the two copies into one position, while the
    default precision keeps them apart.  A measurement taken at the wrong
    precision therefore describes bytes the export never writes.
    """
    positions = numpy.array([
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.004, 0.0, 0.0],
        [2.0, 0.0, 0.0],
        [1.0, 0.0, 1.0],
    ], dtype=numpy.float32)
    triangles = numpy.array([[0, 1, 2], [3, 4, 5]], dtype=numpy.int64)
    return positions, triangles


class WeldKeyTests(unittest.TestCase):
    def test_bitwise_key_keeps_last_bit_apart(self):
        # The verified key is exact, so two positions that differ only in the
        # last float32 bit must stay two groups; a rounding key would merge
        # them and silently change the shipped channel.
        positions = numpy.array([[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=numpy.float32)
        # One unit in the last place of float32 must not weld.
        positions[1, 0] = numpy.nextafter(numpy.float32(1.0), numpy.float32(2.0))
        groups, count = tangent_weld.weld_groups(positions, weld="BITWISE")
        self.assertEqual(count, 2)
        self.assertNotEqual(groups[0], groups[1])

    def test_bitwise_key_welds_negative_zero(self):
        # -0.0 and +0.0 are the same position numerically, so the key has to
        # canonicalise them or a mirrored export would split one surface.
        positions = numpy.array([[0.0, 0.0, 0.0], [-0.0, 0.0, 0.0]], dtype=numpy.float32)
        groups, count = tangent_weld.weld_groups(positions, weld="BITWISE")
        self.assertEqual(count, 1)
        self.assertEqual(groups[0], groups[1])

    def test_rounded_key_merges_what_bitwise_keeps_apart(self):
        # The rounding key is kept for meshes whose export transform leaves
        # coincident positions in different bit patterns; it must behave the
        # opposite way from the bitwise key on the same input.
        positions = numpy.array([[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=numpy.float32)
        positions[1, 0] = numpy.nextafter(numpy.float32(1.0), numpy.float32(2.0))
        groups, count = tangent_weld.weld_groups(positions, weld="ROUNDED", precision=4)
        self.assertEqual(count, 1)
        self.assertEqual(groups[0], groups[1])

    def test_unknown_key_is_rejected(self):
        # A typo in a saved blueprint must fail loudly instead of silently
        # falling back to a key the user did not ask for.
        with self.assertRaises(ValueError):
            tangent_weld.weld_groups(numpy.zeros((1, 3), dtype=numpy.float32), weld="NOPE")


class DirectionTests(unittest.TestCase):
    def test_every_vertex_of_a_group_shares_one_direction(self):
        # The whole point of the weld: split vertices of one position must end
        # up with one direction, and that direction must stay unit length.
        positions, triangles = two_triangles()
        for weights in tangent_weld.WEIGHTS:
            directions = tangent_weld.welded_directions(positions, triangles, weights=weights)
            numpy.testing.assert_allclose(directions[0], directions[3], atol=0)
            numpy.testing.assert_allclose(
                numpy.linalg.norm(directions, axis=1), 1.0, atol=1e-12)

    def test_angle_and_equal_weights_differ_on_an_asymmetric_fan(self):
        # A symmetric fixture would make every family agree, so this case
        # proves the families are actually distinct implementations.
        positions, triangles = asymmetric_fan()
        angle = tangent_weld.welded_directions(positions, triangles, weights="angle")
        equal = tangent_weld.welded_directions(positions, triangles, weights="equal")
        self.assertGreater(float(numpy.abs(angle[0] - equal[0]).max()), 1e-6)

    def test_stored_normal_family_uses_the_corner_normals(self):
        # The stored-normal family must ignore the geometry entirely, which is
        # what makes it the only family that can reproduce some hair meshes.
        positions, triangles = two_triangles()
        normals = numpy.zeros_like(positions)
        normals[:, 2] = 1.0
        # A stored normal family ignores the geometry and follows NORMAL.
        directions = tangent_weld.welded_directions(
            positions, triangles, weights="equal", stored_normals=normals)
        numpy.testing.assert_allclose(directions[0], [0.0, 0.0, 1.0], atol=1e-12)

    def test_zero_sum_group_falls_back_to_the_largest_triangle(self):
        # A group whose weighted normals cancel has no direction at all, so the
        # documented fallback decides and the event is counted.
        positions, triangles = bowtie()
        stats = {}
        directions = tangent_weld.welded_directions(
            positions, triangles, weights="equal", stats=stats)
        self.assertEqual(stats["zero_sum_positions"], 1)
        self.assertEqual(stats["positions_without_triangles"], 0)
        # The fallback keeps the channel unit length instead of writing zero,
        # and the tie goes to the lowest triangle index.
        numpy.testing.assert_allclose(directions[0], [0.0, 0.0, 1.0], atol=1e-12)
        numpy.testing.assert_allclose(directions[3], directions[0], atol=0)

    def test_isolated_vertex_is_counted_and_stays_zero(self):
        # A loose point touches no triangle, so the caller never writes it and
        # the counter tells the report why that vertex kept its bytes.
        positions, triangles = two_triangles()
        positions = numpy.vstack([positions, numpy.array([[5.0, 5.0, 5.0]], dtype=numpy.float32)])
        stats = {}
        directions = tangent_weld.welded_directions(
            positions, triangles, weights="angle", stats=stats)
        self.assertEqual(stats["positions_without_triangles"], 1)
        numpy.testing.assert_allclose(directions[-1], [0.0, 0.0, 0.0], atol=0)

    def test_empty_index_buffer_returns_zeros(self):
        # A Submesh with no triangles must not crash the export; it returns a
        # correctly shaped array of zeros and writes nothing.
        positions, _triangles = two_triangles()
        directions = tangent_weld.welded_directions(
            positions, numpy.zeros((0, 3), dtype=numpy.int64))
        self.assertEqual(directions.shape, (len(positions), 3))
        self.assertFalse(directions.any())


class MeasurementTests(unittest.TestCase):
    def test_measure_picks_the_family_that_generated_the_channel(self):
        # AUTO depends on this: a channel built by one family must be scored
        # as fully reproduced by that family and by no other.
        positions, triangles = asymmetric_fan()
        generated = tangent_weld.welded_directions(positions, triangles, weights="equal")
        channel = numpy.zeros((len(positions), 4), dtype=numpy.float32)
        channel[:, :3] = generated
        channel[:, 3] = -1.0
        rows, best = tangent_weld.measure(positions, triangles, channel)
        self.assertEqual(best["exact"], 1.0)
        # angle_area coincides with equal on this fixture; both are accepted.
        self.assertIn(best["policy"], ("equal", "angle_area"))
        self.assertEqual(len(rows), len(tangent_weld.WEIGHTS) * len(tangent_weld.WELD_KEYS))

    def test_measure_reports_a_real_tangent_as_unreproduced(self):
        # A minority of meshes really store a UV tangent; AUTO must see that no
        # weld family reaches it and therefore keep the imported bytes.
        positions, triangles = two_triangles()
        channel = numpy.zeros((len(positions), 4), dtype=numpy.float32)
        # A tangent is orthogonal to the surface, so no weld family reaches it.
        channel[:, 0] = 1.0
        channel[:, 3] = 1.0
        _rows, best = tangent_weld.measure(positions, triangles, channel)
        self.assertLess(best["exact"], 0.2)

    def test_quantize_scores_what_the_field_can_store(self):
        # The report must describe the bytes that will be written, so an
        # integer field has to be scored after its own rounding.
        positions, triangles = asymmetric_fan()
        generated = tangent_weld.welded_directions(positions, triangles, weights="equal")
        channel = numpy.zeros((len(positions), 4), dtype=numpy.float32)
        channel[:, :3] = generated
        channel[:, 3] = -1.0
        plain_rows, plain_best = tangent_weld.measure(positions, triangles, channel)
        coarse = lambda values: numpy.round(values * 127.0) / 127.0
        coarse_rows, coarse_best = tangent_weld.measure(
            positions, triangles, channel, quantize=coarse)
        self.assertEqual(plain_best["exact"], 1.0)
        # An 8-bit field cannot hold the exact direction, so the share drops.
        self.assertLess(coarse_best["exact"], plain_best["exact"])
        self.assertEqual(len(coarse_rows), len(plain_rows))

    def test_measure_follows_the_rounding_precision(self):
        # The report is the node's only evidence, so it has to be taken at the
        # precision the row will write with; the default precision would score
        # a coarse key against bytes the export never produces.
        positions, triangles = near_coincident_fan()
        generated = tangent_weld.welded_directions(
            positions, triangles, weights="equal", weld="ROUNDED", precision=1)
        channel = numpy.zeros((len(positions), 4), dtype=numpy.float32)
        channel[:, :3] = generated
        channel[:, 3] = -1.0
        _coarse_rows, coarse_best = tangent_weld.measure(
            positions, triangles, channel, weld_keys=("ROUNDED",), precision=1)
        _fine_rows, fine_best = tangent_weld.measure(
            positions, triangles, channel, weld_keys=("ROUNDED",), precision=8)
        self.assertEqual(coarse_best["exact"], 1.0)
        # At the default precision the two copies stay apart, so the channel
        # the coarse key wrote is only partly reproduced.
        self.assertLess(fine_best["exact"], coarse_best["exact"])

    def test_stored_w_histogram_counts_both_signs(self):
        # Coincident vertices carrying both signs are one of the populations
        # no single rule explains, so the split has to reach the report.
        channel = numpy.zeros((4, 4), dtype=numpy.float32)
        channel[:, 3] = [-1.0, -1.0, 1.0, -1.0]
        self.assertEqual(tangent_weld.stored_w_histogram(channel), {-1.0: 3, 1.0: 1})

    def test_compare_reports_chord_and_angle(self):
        # The chord is the robust form; the angle is derived from it, so both
        # have to agree with a hand-computed orthogonal pair.
        stored = numpy.array([[1.0, 0.0, 0.0, -1.0]], dtype=numpy.float32)
        regenerated = numpy.array([[0.0, 1.0, 0.0]], dtype=numpy.float64)
        stats = tangent_weld.compare(stored, regenerated)
        self.assertAlmostEqual(stats["median"], numpy.sqrt(2.0), places=6)
        self.assertAlmostEqual(stats["median_deg"], 90.0, places=4)


class ReferenceLibraryTests(unittest.TestCase):
    """Optional cross-check against the delivered HoyoRender library."""

    @classmethod
    def setUpClass(cls):
        cls.library = os.environ.get("MIMI_TANGENT_REFERENCE_LIB", "")
        cls.meshes = os.environ.get("MIMI_TANGENT_REFERENCE_MESHES", "")
        cls.available = bool(cls.library) and bool(cls.meshes) and Path(cls.library).is_dir()

    def load_library(self):
        sys.path.insert(0, self.library)
        spec = importlib.util.spec_from_file_location(
            "avatar_outline_normal", Path(self.library) / "avatar_outline_normal.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_same_geometry_gives_the_same_directions(self):
        if not self.available:
            self.skipTest("reference library or mesh dumps not configured")
        reference = self.load_library()
        for path in sorted(Path(self.meshes).glob("*.npz")):
            data = numpy.load(path)
            positions = data["positions"]
            triangles = data["triangles"].astype(numpy.int64)
            mine_groups, mine_count = tangent_weld.weld_groups(positions)
            their_groups, their_count = reference.weld_positions(positions)
            self.assertEqual(mine_count, their_count, path.name)
            numpy.testing.assert_array_equal(mine_groups, their_groups)
            for family in tangent_weld.WEIGHTS:
                mine = tangent_weld.welded_directions(positions, triangles, weights=family)
                theirs = reference.welded_smooth_normal(positions, triangles, weights=family)
                self.assertLess(float(numpy.abs(mine - theirs).max()), 1e-12, path.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)

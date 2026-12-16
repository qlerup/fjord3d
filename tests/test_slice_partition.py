"""Cross-section proposals and verified, printable multi-plate partitions."""

import math

import manifold3d as md
import numpy as np
import pytest
import trimesh

import slice_cut as cutter
import slice_geometry as geometry
import slice_partition as split


def box(size=(24, 18, 8)):
    return trimesh.creation.box(extents=size)


def params(**kwargs):
    return dict(
        dict(mode="plug", axis="z", offset=4, pins=[[0, 0]], diameter=3, clearance=0.15, depth=2, extra=0.2),
        **kwargs,
    )


@pytest.mark.parametrize("axis", "xyz")
@pytest.mark.parametrize("shape", ["round", "hex", "square"])
def test_auto_fits_real_ring_on_every_axis(tmp_path, axis, shape):
    ring = trimesh.creation.annulus(r_min=6, r_max=23, height=9, sections=96)
    options = dict(action="auto", axis=axis, shape=shape, mode="plug", offset=4.5 if axis == "z" else 23)
    suggestion = cutter.process(ring.copy(), options, tmp_path)["suggestion"]
    assert not list(tmp_path.iterdir())
    assert len(suggestion["pins"]) >= 2
    assert all(6 < math.hypot(*p) < 23 for p in suggestion["pins"])
    parts = cutter.cut(ring, {**options, **suggestion})
    assert parts["a"].is_volume and parts["b"].is_volume


def test_wall_includes_clearance_and_end_of_recess():
    # A 3 mm plug with 0.15 mm clearance would leave 0.95 mm at x=9.4.
    for values in (
        dict(wall=0.99),
        dict(wall=True),
        dict(wall=11),
        dict(pins=[[9.4, 0]]),
        dict(depth=2.81),
        dict(mode="dowel", offset=3),
        dict(wall=2),
    ):
        with pytest.raises(cutter.CutError):
            cutter.cut(box(), params(**values))
    assert cutter.cut(box(), params(pins=[[9.3, 0]], depth=2.8))["a"].is_volume
    assert cutter.cut(box(), params(wall=2, depth=1.8))["b"].is_volume
    with pytest.raises(cutter.CutError, match="Ingen plads"):
        cutter.auto_pins(box((24, 18, 1.5)), dict(axis="z", mode="plug", offset=0.75))


def assert_layout(plan, bed, occupied=()):
    positions = [(0, *rect) for rect in occupied]
    counts = [0] * plan["plates"]
    counts[0] = len(positions)
    for (plate, x, y), (w, h, z) in zip(plan["layout"], plan["sizes"], strict=True):
        assert np.all(np.array([2 * abs(x) + w, 2 * abs(y) + h, z]) <= np.array(bed) + 0.0001)
        for previous, cx, cy, dx, dy in positions:
            if plate == previous:
                assert max(abs(x - cx) - (w + dx) / 2, abs(y - cy) - (h + dy) / 2) >= 4.9999
        positions.append((plate, x, y, w, h))
        counts[plate] += 1
    assert 0 < min(counts) <= max(counts) <= 32


def test_exhaustive_cube_output_and_companion_plugs(tmp_path):
    options = dict(size=[100] * 3, bed=[320, 320, 325], mode="dowel")
    plan = cutter.process(box([500] * 3), dict(options, action="preview"), tmp_path)["plan"]
    assert not list(tmp_path.iterdir())
    assert plan["count"] == 125
    assert plan["plates"] == 15
    assert not plan["missing"]
    contacts = {tuple(j["parts"]) for j in plan["joints"]}
    assert len(contacts) == 3 * 4 * 5 * 5
    assert all(j["loose"] for j in plan["joints"])
    assert sum(pack["qty"] for pack in plan["packs"]) == len(plan["joints"])
    assert_layout(plan, options["bed"])
    result = cutter.process(
        box([500] * 3), dict(options, action="divide", signature=plan["signature"]), tmp_path
    )
    assert result["plan"] == plan
    for key, size in zip(result["parts"], plan["sizes"], strict=True):
        part = trimesh.load(tmp_path / (key + ".stl"))
        assert part.is_volume and np.all(part.extents <= 100)
        assert np.allclose(part.extents, size) and abs(part.bounds[0, 2]) < 1e-5


def test_default_dowels_transforms_and_existing_occupant(tmp_path):
    source = box([48, 36, 16])
    options = dict(
        size=[24, 24, 100],
        bed=[40, 35, 40],
        occupied=[[0, 0, 25, 30]],
        geometry=dict(sx=-150, x=-70, y=12),
        rotation=dict(z=90),
    )
    plan = cutter.process(source.copy(), dict(options, action="preview"), tmp_path)["plan"]
    assert plan["count"] == 6 and not plan["missing"]
    assert plan["mode"] == "dowel" and plan["packs"]
    assert {j["loose"] for j in plan["joints"]} == {True}
    assert_layout(plan, options["bed"], options["occupied"])
    assert plan["plates"] > 1
    result = cutter.process(
        source.copy(), dict(options, action="divide", signature=plan["signature"]), tmp_path
    )
    assert result["plan"] == plan
    for key, size in zip(result["parts"], plan["sizes"], strict=True):
        part = trimesh.load(tmp_path / (key + ".stl"))
        assert part.is_volume and np.allclose(part.extents, size)
        assert np.all(part.extents <= np.array(plan["limit"]) + 1e-5)


@pytest.mark.parametrize("action", ["preview", "divide"])
def test_old_fixed_pin_requests_cannot_create_a_new_split(tmp_path, action):
    source = box([48, 36, 16])
    cfg = dict(size=[24] * 3, bed=[100] * 3, mode="plug", action=action, allowMissing=True)
    with pytest.raises(cutter.CutError, match="gyldig samling"):
        cutter.process(source, cfg, tmp_path)
    assert not list(tmp_path.iterdir())


def test_adaptive_tree_skips_empty_corner_and_respects_bed():
    corner = md.Manifold.cube((80, 80, 40)) - md.Manifold.cube((50, 50, 45)).translate((30, 30, 0))
    plan, pieces = split.plan(corner, dict(size=[100] * 3, bed=[40] * 3, mode="none"))
    assert plan["count"] == 3
    assert not plan["packs"] and not plan["joints"] and not plan["missing"]
    assert plan["limit"] == [40] * 3
    assert sum(s.volume() for _, s in split.build(plan, pieces)) == pytest.approx(corner.volume())
    assert_layout(plan, [40] * 3)


def test_no_unsafe_plugs_or_unreviewed_files(tmp_path):
    options = dict(size=[16, 20, 20], bed=[100] * 3, wall=8, engrave=False)
    thin = box((32, 18, 16))
    plan = cutter.process(thin.copy(), dict(options, action="preview"), tmp_path)["plan"]
    assert plan["missing"] == [[1, 2]] and not plan["joints"]
    reviewed = dict(options, action="divide", signature=plan["signature"])
    with pytest.raises(cutter.CutError, match="Bekræft"):
        cutter.process(thin.copy(), reviewed, tmp_path)
    with pytest.raises(cutter.CutError, match="ændret"):
        cutter.process(box((32, 18, 19)), dict(reviewed, allowMissing=True), tmp_path)
    assert not list(tmp_path.iterdir())
    result = cutter.process(thin, dict(reviewed, allowMissing=True), tmp_path)
    assert result["parts"] == ["part001", "part002"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"size": [0, 10, 10]},
        {"size": [100, 10]},
        {"size": [1] * 3},
        {"mode": "bad"},
        {"size": [True] * 3},
        {"bed": [20, 10, float("inf")]},
        {"wall": 0.5},
        {"occupied": [[]]},
        {"occupied": [[0, 0, 1, 1]] * 32},
        {"otherModels": geometry.MAX_MODELS},
        {"otherPlates": geometry.MAX_PLATES},
    ],
)
def test_bad_partition_options_are_rejected(invalid):
    with pytest.raises(cutter.CutError):
        split.plan(md.Manifold.cube((48, 36, 16)), dict(dict(size=[24] * 3, bed=[100] * 3), **invalid))

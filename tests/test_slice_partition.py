"""Cross-section proposals and verified, printable multi-plate partitions."""

import math

import manifold3d as md
import numpy as np
import pytest
import trimesh

import slice_cut as cutter
import slice_geometry as geometry
import slice_guide as guide
import slice_partition as split
from slice_planner import Cut


def box(size=(24, 18, 8)):
    return trimesh.creation.box(extents=size)


def test_row_retries_include_a_different_first_plane():
    first = Cut(2, 120, 2, 2)
    ranked = [(0, {1: first, 2: Cut(1, z, 1, 1)}) for z in range(53, 58)]
    different = (1, {1: Cut(0, 100, 1, 1)})
    assert split._row_attempts(ranked + [different]) == ranked[:3] + [different]
    assert split._row_attempts([different, *ranked]) == [different, *ranked[:2]]
    assert split._row_attempts(ranked) == ranked[:3]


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


def test_large_assembly_fits_all_pins_and_uses_more_than_256_parts():
    bed = [350, 320, 325]
    plan, pieces = split.plan(md.Manifold.cube((700, 700, 600)), {"size": [100] * 3, "bed": bed})
    assert plan["count"] == len(pieces) == 7 * 7 * 6
    assert len(plan["nodes"]) == 2 * len(pieces) - 1
    assert len(plan["joints"]) > 1200
    assert not plan["missing"] and not plan["assembly"]["unmarked"]
    assert sum(pack["qty"] for pack in plan["packs"]) == len(plan["joints"])
    assert all(len(piece.marks) == len(piece.tools) // 2 for piece in pieces)
    assert_layout(plan, bed)
    meshes = [guide.illustration_mesh(p.solid, np.zeros(3)) for p in pieces]
    step = next(s for s in plan["assembly"]["steps"] if s["a"][0] > 255)
    image, _ = guide.exploded(plan, step, meshes, width=320)
    assert (np.array(image) != 255).any()


def test_centred_planes_avoid_thin_corners_on_a_rounded_model():
    body = md.Manifold.sphere(100, 48)
    limit = np.array([40.0, 38.0, 35.0])
    cuts = split._centred(body, limit, (1, 0.4))
    assert cuts
    parts, _, contacts = split._planned_tree(body, limit, cuts, scheduled=True)
    assert contacts
    assert sum(piece.solid.volume() for piece in parts) == pytest.approx(body.volume())
    for piece in parts:
        assert np.all(piece.high - piece.low >= 15 - split.EPS)
        assert np.all(piece.high - piece.low <= limit + split.EPS)


def test_staggered_rows_share_a_cut_instead_of_leaving_a_three_mm_contact():
    row = md.Manifold.cube((181, 45, 40))
    body = row + row.translate((3, 45, 0))
    limit = np.array([100.0, 45.0, 40.0])
    seed = split._planned_tree(body, np.array([200, 45, 40]), {1: Cut(1, 45, 1, 1)})
    spec = split.Joint.read(dict(shape="round", side="a", mode="dowel"), auto=True)
    cuts = split.row_cuts(seed, 0, limit, spec, (1, 0.4))
    # Independent midpoints at 90.5 and 93.5 would create a fifth contact.
    assert cuts[2].level == cuts[3].level
    result = split._planned_tree(body, limit, cuts, scheduled=True)
    parts, _, contacts = result
    assert len(parts) == len(contacts) == 4
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume())
    settings = split._JoinOptions(spec, True, 1, 0.4, geometry.MAX_MODELS)
    _, _, missing, guide = split._join(result, np.zeros(3), limit, settings, None)
    assert not missing and not guide["unmarked"]
    assert all(pair["label"] and pair["joints"] for pair in guide["pairs"])


@pytest.mark.parametrize("size", [15, 20])
def test_small_cubes_can_share_project_space_with_other_models(size):
    # There is room for 27 cubes and four packs of 16 plugs. The 20 mm
    # case only runs out of space once the actual diameters are known.
    body = md.Manifold.cube((3 * size,) * 3)
    cfg = dict(size=[size] * 3, bed=[350, 320, 325], otherModels=geometry.MAX_MODELS - 31)
    plan, pieces = split.plan(body, cfg)
    assert plan["count"] == len(pieces) == 27 and len(plan["packs"]) == 4
    assert len(plan["joints"]) == len(plan["assembly"]["pairs"]) == 54
    assert not plan["missing"] and not plan["assembly"]["unmarked"]
    assert all(pair["label"] and len(pair["joints"]) == 1 for pair in plan["assembly"]["pairs"])
    assert all(np.allclose(part.high - part.low, size) for part in pieces)
    assert_layout(plan, cfg["bed"])

"""Motion, contact labelling and print dimensions for unrelated solids."""

import manifold3d as md
import numpy as np
import pytest
import trimesh
from pypdf import PdfReader

import slice_assembly as sa
import slice_cut as cut
import slice_partition as sp
from slice_connectors import AXES, CutError, placed

M = md.Manifold


def options(**kwargs):
    return {**dict(size=[40, 40, 40], bed=[160, 160, 160], mode="plug", engrave=True), **kwargs}


@pytest.mark.parametrize("rotation", [(0, 90, 0), (90, 0, 0), (0, 0, 0)])
def test_preserve_projecting_handle_and_aperture(rotation):
    shell = M.cylinder(156, 28, 28, 48) - M.cylinder(158, 19, 19, 48).translate((0, 0, -1))
    handle = M.cube((35, 9, 29)).translate((24, -4.5, 64)) - M.cube((19, 14, 17)).translate((33, -7, 70))
    cup = (shell + handle).rotate(rotation)
    result, parts = sp.plan(cup, options(size=[90] * 3))
    outside = M.cube((29, 9, 29)).translate((30, -4.5, 64)).rotate(rotation)
    # Count bodies touching the handle instead of assuming a particular axis.
    assert sum((part.solid ^ outside).volume() > 0.0001 for part in parts) == 1
    assert not result["missing"] and not result["assembly"]["unmarked"]
    assert all(len(p.solid.decompose()) == 1 for p in parts)
    assert all(max(extent) <= 90.00001 for extent in result["sizes"])


@pytest.mark.parametrize("rotation", [(0, 0, 0), (0, 90, 0), (90, 0, 0)])
def test_fork_arms_are_individual_prints_with_two_matching_pairs(rotation):
    fork = M.cube((60, 15, 150)) - M.cube((32, 17, 144)).translate((14, -1, 16))
    source = fork.rotate(rotation)
    result, parts = sp.plan(source, options(size=[80] * 3))
    assert result["count"] == 3 and not result["missing"]
    assert sum(p.solid.volume() for p in parts) == pytest.approx(source.volume())
    assert all(len(p.build().decompose()) == 1 for p in parts)
    guide = result["assembly"]
    assert [pair["number"] for pair in guide["pairs"]] == ["1.1", "1.2"]
    assert len(guide["steps"]) == 1 and not guide["unmarked"]
    assert sorted(len(p.marks) for p in parts) == [1, 1, 2]


def test_tilted_air_gap_stays_empty_and_internal_cavity_stays_in_the_part():
    source = (M.cube((58, 46, 15)) + M.cube((58, 46, 15)).translate((0, 0, 17))).rotate((0, 23, 0))
    result, parts = sp.plan(source, options(size=[65, 50, 43]))
    assert result["count"] == 2 and result["nodes"][0][0] == 3
    assert not result["joints"] and not result["assembly"]["steps"]
    assert result["assembly"]["groups"] == [[1, 1], [2, 2]]
    assert sum(p.solid.volume() for p in parts) == pytest.approx(source.volume())
    hollow = M.sphere(41, 52) - M.sphere(32, 52)
    result, _ = sp.plan(hollow, options(size=[66] * 3))
    assert len(result["assembly"]["groups"]) == 1
    assert all(node[0] != 3 for node in result["nodes"])


@pytest.mark.parametrize("mode", ["plug", "dowel"])
def test_matches_in_sequence_and_collision_free_travel(mode):
    source = M.cube((62, 55, 52)).rotate((0, 0, 7))
    plan, pieces = sp.plan(source, options(mode=mode))
    guide = plan["assembly"]
    assert len(guide["steps"]) == plan["count"] - 1
    assert not plan["missing"] and not guide["unmarked"]
    assert len(guide["pairs"]) > len(guide["steps"])
    groups = {(i, i): p.build() for i, p in enumerate(pieces, 1)}
    claimed = set()
    for number, step in enumerate(guide["steps"], 1):
        a, b = (groups.pop(tuple(step[key])) for key in ("a", "b"))
        normal = np.eye(3)[step["axis"]]
        for count, idx in enumerate(step["matches"], 1):
            pair = guide["pairs"][idx]
            expected = str(number) if len(step["matches"]) == 1 else f"{number}.{count}"
            assert pair["number"] == expected
            assert pair["label"] and len(pair["parts"]) == 2
            for part in pair["parts"]:
                assert [m[0] for m in pieces[part - 1].marks].count(expected) == 1
            for j in pair["joints"]:
                assert j not in claimed
                claimed.add(j)
                connector = plan["joints"][j]
                assert connector["axis"] == step["axis"]
                if connector["loose"]:
                    center = np.array(connector["xyz"]) + sp.bounds(source)[0]
                    axis = AXES["xyz"[connector["axis"]]]
                    a = a + placed(
                        axis,
                        center,
                        "round",
                        connector["diameter"] / 2,
                        -connector["depth"],
                        connector["depth"],
                    )
        for gap in (12, 4.1, 0.5, 0.02, 0):
            overlap = a ^ b.translate(normal * gap)
            assert overlap.status() == md.Error.NoError
            assert abs(overlap.volume()) < 1e-5
        groups[step["a"][0], step["b"][1]] = a + b
    assert len(groups) == 1
    assert len(claimed) == len(plan["joints"])


def test_wrong_axis_wrong_group_and_pins_sticking_out_are_rejected():
    pieces = [sp.Piece(M.cube((14, 15, 16)).translate((x, 0, 0))) for x in (0, 14)]
    link = dict(parts=[1, 2], xyz=[14, 7, 5], axis=0, diameter=3, depth=4, loose=False)
    args = pieces, np.zeros(3)

    def sp_check(joints, owned):
        sa._check_slide(*args, joints, 0, 14, [1, 1], [2, 2], owned)

    sp_check([link], {0})
    for change in (dict(axis=1), dict(parts=[2, 1]), dict(xyz=[13, 7, 5])):
        with pytest.raises(CutError):
            sp_check([{**link, **change}], {0})
    with pytest.raises(CutError):
        sp_check([link], set())
    with pytest.raises(CutError):
        sp_check([link, link], {0, 1})


@pytest.mark.parametrize("axis", list(AXES))
def test_engraving_on_both_faces_reads_the_same_from_outside(axis):
    axes = AXES[axis]
    k, u, v = axes
    center = np.zeros(3)
    first, second = (sa.stamp("26.9", 5.6, False, axes, center, side) for side in "ab")
    # Turn the upper half to face the reader. Both glyphs must coincide.
    turned = second.rotate(np.eye(3)[v] * 180)
    assert first.volume() > 1
    assert (first - turned).volume() == pytest.approx(0, abs=1e-6)
    assert sp.bounds(first)[0, k] == pytest.approx(-sa.DEPTH)
    assert sp.bounds(second)[1, k] == pytest.approx(sa.DEPTH)


def test_guide_and_recesses_belong_to_reviewed_plan(tmp_path):
    source = trimesh.creation.box(extents=[62, 55, 18])
    config = options(guide=True)
    plan = cut.process(source.copy(), dict(config, action="preview"), tmp_path)["plan"]
    assert not list(tmp_path.iterdir())
    assert [p["number"] for p in plan["assembly"]["pairs"]] == ["1", "2", "3.1", "3.2"]
    with pytest.raises(CutError, match="ændret"):
        cut.process(
            source.copy(), dict(config, action="divide", engrave=False, signature=plan["signature"]), tmp_path
        )
    result = cut.process(source.copy(), dict(config, action="divide", signature=plan["signature"]), tmp_path)
    assert result["plan"] == plan and result["guide"]
    doc = PdfReader(tmp_path / "assembly.pdf")
    assert len(doc.outline) == len(plan["assembly"]["steps"])
    text = " ".join(page.extract_text() for page in doc.pages)
    assert text.count("3.1") == 2 and text.count("3.2") == 2 and "Trin 3" in text
    assert sum(len(page.images) for page in doc.pages) >= 3
    for key in result["parts"]:
        assert trimesh.load(tmp_path / (key + ".stl")).is_volume


def test_only_remove_material_when_both_halves_can_take_the_number():
    seam = M.cube((32, 32, 28))
    cfg = options(size=[32, 32, 18], mode="none")
    result, parts = sp.plan(seam, cfg)
    assert not result["assembly"]["unmarked"]
    for p in parts:
        assert len(p.marks) == 1
        tool = sa.stamp(*p.marks[0])
        assert p.solid.volume() - p.build().volume() == pytest.approx(
            tool.volume() * sa.DEPTH / (sa.DEPTH + 0.1)
        )
    other, plain = sp.plan(seam, dict(cfg, engrave=False))
    assert not any(p.marks for p in plain)
    assert other["signature"] != result["signature"]
    thin, pieces = sp.plan(M.cube((32, 2, 28)), cfg)
    assert thin["assembly"]["unmarked"] == ["1"]
    assert not any(p.marks for p in pieces)

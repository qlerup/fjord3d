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
    return {**dict(size=[40, 40, 40], bed=[160, 160, 160], mode="dowel", engrave=True), **kwargs}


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
    fork = M.cube((60, 15, 150)) - M.cube((30, 17, 144)).translate((15, -1, 16))
    source = fork.rotate(rotation)
    result, parts = sp.plan(source, options(size=[80] * 3))
    assert result["count"] == 3 and not result["missing"]
    assert sum(p.solid.volume() for p in parts) == pytest.approx(source.volume())
    assert all(len(p.build().decompose()) == 1 for p in parts)
    guide = result["assembly"]
    assert [pair["number"] for pair in guide["pairs"]] == ["1", "2"]
    assert len(guide["steps"]) == 1 and not guide["unmarked"]
    assert sorted(len(p.marks) for p in parts) == [1, 1, 2]


def test_three_matching_blocks_get_distinct_numbers_on_one_face():
    body = M.cube((70, 25, 156))
    for x in (20, 45):
        body -= M.cube((5, 30, 143)).translate((x, -2, 18))
    plan, parts = sp.plan(body, options(size=[99, 99, 85]))
    guide = plan["assembly"]
    assert len(guide["steps"]) == 1 and guide["steps"][0]["matches"] == [0, 1, 2]
    assert [q["parts"] for q in guide["pairs"]] == [[1, 2], [1, 3], [1, 4]]
    assert [[m[0] for m in p.marks] for p in parts] == [["1", "2", "3"], ["1"], ["2"], ["3"]]
    for mark, other in zip(parts[0].marks, parts[1:], strict=True):
        mate, = other.marks
        assert mark[:4] == mate[:4] and np.array_equal(mark[4], mate[4])
        assert mark[5] == "a" and mate[5] == "b"
        assert mark[3] == AXES["z"] and mark[4][2] == pytest.approx(parts[0].high[2])
    assert all(p.build().status() == md.Error.NoError for p in parts)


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


def test_matches_in_sequence_and_collision_free_travel():
    source = M.cube((62, 55, 52)).rotate((0, 0, 7))
    plan, pieces = sp.plan(source, options())
    guide = plan["assembly"]
    assert len(guide["steps"]) == plan["count"] - 1
    assert not plan["missing"] and not guide["unmarked"]
    assert len(guide["pairs"]) > len(guide["steps"])
    groups = {(i, i): p.build() for i, p in enumerate(pieces, 1)}
    claimed = set()
    seen = []
    for step in guide["steps"]:
        a, b = (groups.pop(tuple(step[key])) for key in ("a", "b"))
        normal = np.eye(3)[step["axis"]]
        for idx in step["matches"]:
            pair = guide["pairs"][idx]
            expected = str(len(seen) + 1)
            assert pair["number"] == expected
            seen.append(idx)
            assert pair["label"] and len(pair["parts"]) == 2
            for part in pair["parts"]:
                assert [m[0] for m in pieces[part - 1].marks].count(expected) == 1
            for j in pair["joints"]:
                assert j not in claimed
                claimed.add(j)
                connector = plan["joints"][j]
                assert connector["axis"] == step["axis"]
                assert connector["loose"]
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
    assert seen == list(range(len(guide["pairs"])))
    assert len(claimed) == len(plan["joints"])


def test_wrong_axis_wrong_group_and_pins_sticking_out_are_rejected():
    pieces = [sp.Piece(M.cube((14, 15, 16)).translate((x, 0, 0))) for x in (0, 14)]
    link = dict(parts=[1, 2], xyz=[14, 7, 5], axis=0, diameter=3, depth=4, loose=True)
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
    k, _, v = axes
    center = np.zeros(3)
    first, second = (sa.stamp("269", 5.6, False, axes, center, side) for side in "ab")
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
    assert [p["number"] for p in plan["assembly"]["pairs"]] == ["1", "2", "3", "4"]
    with pytest.raises(CutError, match="ændret"):
        cut.process(
            source.copy(), dict(config, action="divide", engrave=False, signature=plan["signature"]), tmp_path
        )
    result = cut.process(source.copy(), dict(config, action="divide", signature=plan["signature"]), tmp_path)
    assert result["plan"] == plan and result["guide"]
    doc = PdfReader(tmp_path / "assembly.pdf")
    assert len(doc.outline) == len(plan["assembly"]["steps"])
    text = " ".join(page.extract_text() for page in doc.pages)
    assert "1 mod 1, 2 mod 2" in text and "punktum" not in text
    final = text.split("Trin 3")[-1].splitlines()
    assert final.count("3") == final.count("4") == 2
    assert sum(len(page.images) for page in doc.pages) >= 3
    for key in result["parts"]:
        assert trimesh.load(tmp_path / (key + ".stl")).is_volume


def test_only_remove_material_when_both_halves_can_take_the_number():
    seam = M.cube((32, 32, 30))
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
    # The two printable parts share a land just 2 mm wide.
    block = M.cube((32, 32, 15))
    thin_body = block + block.translate((0, 30, 15))
    with pytest.raises(CutError, match="læsbare samlenumre"):
        sp.plan(thin_body, dict(cfg, size=[32, 62, 15]))
    thin, pieces = sp.plan(thin_body, dict(cfg, size=[32, 62, 15], engrave=False))
    assert not thin["assembly"]["engraved"] and not thin["assembly"]["unmarked"]
    assert thin["assembly"]["pairs"][0]["label"] is None
    assert not any(p.marks for p in pieces)


@pytest.mark.parametrize("mode", ["dowel", "none"])
def test_number_can_use_a_small_contact_when_readable_but_pin_consent_cannot_waive_it(mode):
    block = M.cube((32, 32, 15))
    # One digit fits on this 6.5 x 6.2 mm corner with a 0.4 mm nozzle.
    # Reserving the number takes priority even when a pin would also fit alone.
    body = block + block.translate((25.5, 25.8, 15))
    cfg = options(size=[64, 64, 15], mode=mode, allowMissing=True)
    result, parts = sp.plan(body, cfg)
    guide = result["assembly"]
    assert guide["engraved"] and not guide["unmarked"]
    assert guide["pairs"][0]["label"]["height"] == (3.2 if mode == "dowel" else 3.4)
    assert [len(p.marks) for p in parts] == [1, 1]
    assert all(p.build().volume() < p.solid.volume() for p in parts)
    assert result["missing"] == ([] if mode == "none" else [[1, 2]])
    # A wider nozzle needs thicker strokes and a taller digit. These two
    # halves are exactly 15 mm high, so there is no alternate cut height.
    with pytest.raises(CutError, match="læsbare samlenumre"):
        sp.plan(body, dict(cfg, engraveNozzle=0.8))
    plain, unmarked = sp.plan(body, dict(cfg, engrave=False, engraveNozzle=0.8))
    assert not plain["assembly"]["engraved"]
    assert all(not part.marks for part in unmarked)
    if mode == "dowel":
        assert plain["joints"] and not plain["missing"]
    else:
        assert not plain["joints"] and not plain["packs"]


@pytest.mark.parametrize(("width", "fits"), [(9.97, False), (10.2, True)])
def test_pins_around_reserved_numbers_allow_one_full_wall(monkeypatch, width, fits):
    # Simulate a contact where we cannot just slide the existing pin.
    # A new position beside the reserved number needs one 1 mm wall.
    monkeypatch.setattr(sa, "_alternatives", lambda *args: None)
    block = M.cube((32, 32, 15))
    body = block + block.translate((32 - width, 24.5, 15))
    cfg = options(size=[64, 64, 24], engraveNozzle=0.6)
    plan, parts = sp.plan(body, cfg)
    label = plan["assembly"]["pairs"][0]["label"]
    assert label["height"] == 4.2 and label["compact"]
    assert [len(p.marks) for p in parts] == [1, 1]
    assert plan["missing"] == ([] if fits else [[1, 2]])
    assert len(plan["joints"]) == int(fits)
    for part in parts:
        assert len(part.reserved) == len(part.tools) + 1
        if fits:
            _, center, spec, _ = part.tools[0]
            gap = abs(center[0] - label["xyz"][0]) - sa._dimensions("1", 4.2, True)[0] / 2
            assert spec.reach <= gap < spec.reach + spec.wall
        assert part.build().status() == md.Error.NoError


def test_outer_dimensions_do_not_prove_there_is_material_for_both_recesses():
    # There is a 20 mm square at the seam. The upper half is solid only
    # for the first 0.3 mm before a cavity, with a 1 mm rim around it.
    block = M.cube((20, 20, 30))
    body = block - M.cube((18, 18, 12)).translate((1, 1, 15.3))
    cfg = options(size=[20, 20, 15], mode="none")
    with pytest.raises(CutError, match="læsbare samlenumre"):
        sp.plan(body, cfg)
    plain, _ = sp.plan(body, dict(cfg, engrave=False))
    assert plain["count"] == 2 and len(plain["assembly"]["pairs"]) == 1


@pytest.mark.parametrize("height", [3.2, 3.4, 4.9, 5.6])
@pytest.mark.parametrize("rotate", [False, True])
def test_largest_readable_size_is_shared_by_both_faces(height, rotate):
    a = sp.Piece(M.cube((35, 35, 20)))
    b = sp.Piece(M.cube((35, 35, 20)).translate((0, 0, 20)))
    digits = "1058"
    # Leave only one strip free on the upper side. The other side has
    # room for full-height text, so independent fitting would be wrong.
    width = sa._dimensions(digits, height)[1] + 2.04
    pos = np.array([0.0, 0.0, 20.0])
    pos[0 if rotate else 1] = width - 1
    b.reserved.append((pos, np.array([35.0, 35.0, 25.0])))
    label = sa._place(a, b, AXES["z"], 20, md.CrossSection.square((35, 35)), digits, 1, np.zeros(3))
    assert label["height"] == height and label["rotated"] is rotate
    assert [len(part.reserved) for part in (a, b)] == [1, 2]
    for part in a, b:
        (mark,) = part.marks
        assert mark[:3] == (digits, height, rotate)
        assert part.solid.volume() - part.build().volume() == pytest.approx(
            sa._number(digits).area() * height**2 * sa.DEPTH
        )


@pytest.mark.parametrize("nozzle, minimum", [(0.2, 3.2), (0.4, 3.2), (0.6, 4.2), (0.8, 5.6), (1.0, 7.0)])
def test_never_shrink_below_nozzle_or_readability_floor(nozzle, minimum):
    a = sp.Piece(M.cube((35, 35, 20)))
    b = sp.Piece(M.cube((35, 35, 20)).translate((0, 0, 20)))
    for gap in (-0.01, 0):
        size = sa._dimensions("886", minimum) + 2 + gap
        section = md.CrossSection.square(size)
        label = sa._place(a, b, AXES["z"], 20, section, "886", 1, np.zeros(3), nozzle)
        if gap:
            assert label is None and not a.marks and not b.marks and not a.reserved and not b.reserved
        else:
            assert label["height"] == minimum
            assert minimum * sa.STROKE >= nozzle


@pytest.mark.parametrize("compact", [False, True])
def test_readable_counters_baseline_and_spacing(compact):
    # 8 has two enclosed counters. The underline remains separate, and
    # neither the full nor condensed version may scale the strokes down.
    glyph = sa._number("8", compact).scale((3.2, 3.2))
    digit, line = sorted(glyph.decompose(), key=lambda p: -p.area())
    assert len(digit.to_polygons()) == 3
    assert line.bounds()[3] - line.bounds()[1] == pytest.approx(0.48)
    assert digit.bounds()[1] - line.bounds()[3] == pytest.approx(0.48)
    for loop in digit.to_polygons():
        assert min(np.ptp(loop, axis=0)) >= 0.48
    group = sa._number("619", compact)
    assert len(group.decompose()) == 4


@pytest.mark.parametrize("axis", list(AXES))
def test_shift_matching_pins_only_if_both_numbers_fit(axis):
    axes = AXES[axis]
    k, u, v = axes
    dims = np.full(3, 24.0)
    dims[k] = 16
    offset = np.zeros(3)
    offset[k], offset[u] = 16, 14.5
    a = sp.Piece(M.cube(dims))
    b = sp.Piece(M.cube(dims).translate(offset))
    section = sp._contact(a, b, axes, 16)
    spec = sp.Joint.read(dict(shape="round", mode="dowel", side="a"), auto=True)
    pins, _ = sp._connect(a, b, axes, 16, spec, np.full(3, 50.0), 4, section, True)
    rows = [dict(xyz=xy.tolist()) for xy, _ in pins]
    before = np.array([xy for xy, _ in pins])
    assert len(rows) == 2
    args = a, b, axes, 16, section, "9386", 1, np.zeros(3)
    assert not sa._place(*args) and not sa._place(*args, compact=True)
    move = (0, 0), rows
    assert not sa._place(*args, nozzle=1, compact=True, move=move)
    assert np.array_equal(before, [row["xyz"] for row in rows])
    assert not a.marks and not b.marks
    label = sa._place(*args, compact=True, move=move)
    assert label["compact"] and label["rotated"] and label["height"] >= 3.2
    after = np.array([row["xyz"] for row in rows])
    assert after[1, v] - after[0, v] > before[1, v] - before[0, v]
    for piece in (a, b):
        assert np.allclose([tool[1] for tool in piece.tools], after)
        assert [tool[2] for tool in piece.tools] == [pin[1] for pin in pins]
        assert piece.build().status() == md.Error.NoError
        assert len(piece.marks) == 1 and len(piece.reserved) == 3
    assert (a.build() ^ b.build()).volume() == pytest.approx(0, abs=1e-6)

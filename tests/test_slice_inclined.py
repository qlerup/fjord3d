"""Model-aware plane selection through preview, motion and STL export."""

import manifold3d as md
import numpy as np
import pytest
import trimesh
from pypdf import PdfReader

import slice_assembly as assembly
import slice_cut
import slice_partition as sp
import slice_staged as st
from slice_connectors import CutError, placed
from slice_planes import Incline, frame

M = md.Manifold


def options(size, mode="dowel"):
    return {"size": size, "bed": [240] * 3, "mode": mode, "engrave": True, "guide": True}


def bridge(rotation=(0, 0, 0)):
    # The narrow land is inclined. Every feasible cut normal to X also
    # crosses a broad shoulder, leaving unnecessary steps in the seam.
    bar = M.cube((86, 16, 16), center=True)
    shoulder = M.cube((38, 34, 32), center=True)
    body = bar + shoulder.translate((-23, 0, 0)) + shoulder.translate((23, 0, 0))
    return body.rotate((0, 0, 24)).rotate(rotation).translate((30.4, -121.4, 6.1))


def save(body, folder):
    mesh = body.to_mesh64()
    source = folder / "test.stl"
    trimesh.Trimesh(mesh.vert_properties, mesh.tri_verts, process=False).export(source)
    return source


def staged(body, config, folder):
    source = save(body, folder)
    task = st.Staged(source, config, folder, lambda *_: None)
    return sp.plan(None, config, staged=task)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("obstacle", ["neck", "cavity"])
def test_shift_a_seam_only_when_numbers_are_required(tmp_path, monkeypatch, stream, obstacle):
    if obstacle == "neck":
        shoulder = M.cube((32, 20, 20))
        bridge = M.cube((80, 2, 20)).translate((0, 9, 0))
        body = shoulder + bridge + shoulder.translate((48, 0, 0))
    else:
        # A broad 20 mm square with only 0.3 mm of material behind it.
        body = M.cube((80, 20, 20)) - M.cube((7, 18, 18)).translate((40.3, 1, 1))
    cfg = options([52, 24, 24], mode="none")
    cuts = {1: st.planner.Cut(0, 40.0, 1, 1)}
    # Force the initial analysis to split at the centre.
    # Its parts both pass the 15 mm check, but no digit fits at the seam.
    monkeypatch.setattr(sp, "analysis", lambda *_: cuts)
    monkeypatch.setattr(sp, "partition", lambda shape, limit, _: sp._planned_tree(shape, limit, cuts))

    def run(engrave):
        opts = dict(cfg, engrave=engrave)
        if stream:
            target = tmp_path / str(engrave)
            target.mkdir()
            return staged(body, opts, target)
        return sp.plan(body, opts)

    plain, bare = run(False)
    assert plain["nodes"][0][:2] == [0, 40]
    assert not any(p.marks for p in bare)
    plan, parts = run(True)
    assert plan["count"] == 2 and not plan["assembly"]["unmarked"]
    assert plan["nodes"][0][:2] != [0, 40]
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume())
    assert all(max(p.high - p.low) <= 52 and min(p.high - p.low) >= 15 for p in parts)
    assert [p.marks[0][0] for p in parts] == ["1", "1"]
    assert all(p.build().volume() < p.solid.volume() for p in parts)


def test_seam_shift_can_borrow_space_from_the_next_row():
    body = M.cube((100, 25, 25))
    limit = np.array([40, 25, 25])
    cuts = {1: st.planner.Cut(0, 70, 2, 1), 2: st.planner.Cut(0, 30, 1, 1)}
    layout = sp.seams.Layout(sp._planned_tree(body, limit, cuts), cuts, limit)
    changes = layout.follow(layout.group(2), 26)
    assert {k: c.level for k, c in changes.items()} == {1: 66, 2: 26}
    pieces, _, _ = sp._planned_tree(body, limit, {**cuts, **changes})
    assert [p.high[0] - p.low[0] for p in pieces] == pytest.approx([26, 40, 34])
    assert layout.follow(layout.group(2), 18) is None


def test_common_plane_is_restored_when_original_extends_past_analysis_mesh(tmp_path, monkeypatch):
    # The simplified model has two identical rows. On the original the
    # first starts 0.2 mm earlier. Clamping only that cut creates a new,
    # unnumberable strip between the rows.
    body = M.cube((40, 40, 22)) + M.cube((20, 1, 22)).translate((0, -0.2, 0))
    monkeypatch.setattr(st.planner, "proxy_mesh", lambda *_: (M.cube((40, 40, 22)), 1.0))
    cuts = {1: st.planner.Cut(0, 20, 1, 1), 2: st.planner.Cut(1, 25, 1, 1), 3: st.planner.Cut(1, 25, 1, 1)}
    monkeypatch.setattr(sp, "analysis", lambda *_: cuts)
    cfg = options([20, 25, 22], mode="none")
    plan, parts = staged(body, cfg, tmp_path)
    assert len(parts) == 4 and len(plan["assembly"]["pairs"]) == 4
    assert all(pair["label"] for pair in plan["assembly"]["pairs"])
    assert parts[0].high[1] == pytest.approx(parts[2].high[1])
    assert all((part.high - part.low <= np.array(cfg["size"]) + sp.EPS).all() for part in parts)
    assert sum(part.solid.volume() for part in parts) == pytest.approx(body.volume())
    assert not list(tmp_path.glob("*.bin"))


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "rotation,size",
    [
        ((0, 0, 0), [54, 75, 60]),
        ((0, 90, 0), [60, 75, 54]),
        ((0, 0, -90), [75, 54, 60]),
    ],
)
def test_inclined_seam_pins_and_clearance(tmp_path, rotation, size, stream):
    body = bridge(rotation)
    config = options(size)
    result, parts = staged(body, config, tmp_path) if stream else sp.plan(body, config)
    root = result["nodes"][0]
    assert root[0] == 4 and len(parts) == 2
    assert not result["missing"] and not result["assembly"]["unmarked"]
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume(), rel=1e-6)
    assert all(len(p.solid.decompose()) == 1 for p in parts)
    (step,) = result["assembly"]["steps"]
    n = np.asarray(step["normal"])
    assert np.linalg.norm(n) == pytest.approx(1)
    assert np.count_nonzero(n) == 2
    assert step["normal"] == root[4:] and "°" in step["direction"]
    origin = sp.bounds(body)[0]
    assert all(p.marks for p in parts)
    lower, upper = [p.build() for p in parts]
    for solid, extent in zip((lower, upper), result["sizes"][:2], strict=True):
        assert solid.status() == md.Error.NoError
        assert np.allclose(np.ptp(sp.bounds(solid), axis=0), extent)
        assert np.all(np.asarray(extent) <= np.asarray(size) + sp.EPS)
    for pin in result["joints"]:
        assert pin["normal"] == step["normal"]
        assert pin["loose"]
        point = np.asarray(pin["xyz"])
        assert point @ n == pytest.approx(root[1], abs=1e-5)
        lower += placed(
            Incline(tuple(n)), point + origin, "round", pin["diameter"] / 2, -pin["depth"], pin["depth"]
        )
    for distance in (10, 3.2, 0.02, 0):
        overlap = lower ^ upper.translate(distance * n)
        assert overlap.status() == md.Error.NoError
        assert abs(overlap.volume()) < 1e-5


def test_staggered_profile_keeps_both_projections(tmp_path):
    base = M.cube((75, 140, 80)).translate((0, 85, 0))
    tabs = [M.cube((18, 33, 25)).translate((x, 54, 30)) for x in (8, 49)]
    upper = M.cube((75, 144, 82)).translate((0, 0, 78))
    body = base + tabs[0] + tabs[1] + upper
    # The previous three-by-two grid sliced both projections into loose ends.
    result, parts = staged(body, options([100] * 3), tmp_path)
    assert result["count"] == 4
    assert not result["islands"] and not result["missing"] and not result["assembly"]["unmarked"]
    assert all(len(p.solid.decompose()) == 1 for p in parts)
    assert any("normal" in step for step in result["assembly"]["steps"])
    for tab in tabs:
        assert sum((p.solid ^ tab).volume() > 0.001 for p in parts) == 1
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume())


@pytest.mark.parametrize("mode", ["dowel", "none"])
def test_review_and_export_match_on_inclined_staged_model(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(st, "STAGE_AT", 1)
    monkeypatch.setattr(st, "BLOCK", 7)
    source = save(bridge(), tmp_path)
    raw = source.read_bytes()
    config = options([54, 75, 60], mode)
    plan = slice_cut.execute(source, dict(config, action="preview"), tmp_path, lambda *_: None)["plan"]
    assert plan["staged"] and plan["nodes"][0][0] == 4
    assert list(tmp_path.iterdir()) == [source]
    request = dict(config, action="divide", signature=plan["signature"])
    out = slice_cut.execute(source, request, tmp_path, lambda *_: None)
    assert source.read_bytes() == raw
    assert out["plan"] == plan and out["guide"]
    page = PdfReader(str(tmp_path / "assembly.pdf")).pages[0]
    assert plan["assembly"]["steps"][0]["direction"] in page.extract_text()
    for key, size in zip(out["parts"], plan["sizes"], strict=True):
        part = trimesh.load(tmp_path / f"{key}.stl")
        assert part.is_volume and np.allclose(part.extents, size)
        assert np.all(part.extents <= np.array(plan["limit"]) + sp.EPS)


def test_tilted_corner_touch_is_not_a_contact_but_a_thin_land_is():
    lower = sp.Piece(M.cube((10, 10, 10)).translate((0, 0, -10)))
    n = np.array([1.0, 0.0, 0.3])
    body = M.cube((22, 10, 10))
    for pos, real in [(10, False), (9.99, True)]:
        upper = sp.Piece(body.split_by_plane(n, pos / np.linalg.norm(n))[0])
        assert (sp._contact(lower, upper, frame(2), 0) is not None) == real


def test_align_nearby_rows_to_avoid_an_unnecessary_contact_strip():
    body = M.cube((80, 80, 20))
    limit = np.full(3, 50.0)
    cuts = {1: st.planner.Cut(1, 40, 1, 1), 2: st.planner.Cut(0, 38, 1, 1), 3: st.planner.Cut(0, 42, 1, 1)}
    before = sp._planned_tree(body, limit, cuts)
    aligned = sp._align_nearby(body, cuts, limit, None)
    after = sp._planned_tree(body, limit, aligned)
    assert aligned[2].level == aligned[3].level == 40
    assert len(before[0]) == len(after[0]) == 4
    assert len(before[2]) == 5 and len(after[2]) == 4
    assert sum(p.solid.volume() for p in after[0]) == pytest.approx(body.volume())


def test_staged_rows_snap_to_the_only_shared_level_that_fits(tmp_path):
    # The lower row spans [4,84], the upper [0,80]. The mid-point of
    # the proposed cuts (42.5) would exceed the 42 mm limit upstairs.
    row = M.cube((80, 40, 20))
    body = row.translate((4, 0, 0)) + row.translate((0, 40, 0))
    limit = np.array([42.0, 40.0, 20.0])
    job = st.Staged(save(body, tmp_path), options(limit.tolist()), tmp_path, lambda *_: None)
    job.cut_limit = limit
    job.cuts = {
        1: st.planner.Cut(1, 40, 1, 1),
        2: st.planner.Cut(0, 44, 1, 1),
        3: st.planner.Cut(0, 41, 1, 1),
    }
    initial = job._split(limit, job.cuts, scheduled=True)
    assert len(initial[2]) == 5
    settings = sp._JoinOptions(None, True, 1, 0.4, 640)
    final, result = sp._fit_layout(initial, None, job, job.origin, limit, settings, realign=False)
    assert len(final[2]) == 4 and len(result[3]["pairs"]) == 4
    assert not result[3]["unmarked"]
    assert [n[1] for n in final[1] if n[0] == 0] == [42, 42]
    assert sum(p.solid.volume() for p in final[0]) == pytest.approx(body.volume())
    assert all(np.all(p.high - p.low <= limit + sp.EPS) for p in final[0])


def test_wrong_tilt_rejected_even_on_same_principal_axis():
    body = bridge()
    plan, parts = sp.plan(body, options([54, 75, 60]))
    row = plan["nodes"][0]
    axis = Incline(tuple(row[4:]))
    origin = sp.bounds(body)[0]
    pins = plan["joints"]
    with pytest.raises(CutError, match="skubbes"):
        assembly._check_slide(
            parts,
            origin,
            [dict(pins[0], normal=[1.0, 0.0, 0.0])],
            axis,
            row[1] + origin @ axis.normal,
            [1, 1],
            [2, 2],
            {0},
        )


def test_both_dowel_holes_must_clear_a_sloping_face():
    slope = Incline((0.8, 0.0, 0.6))
    poly = M.cube((24, 24, 16)).split_by_plane(slope.normal, 27.8)[1]
    pin = sp.Joint.read(dict(mode="dowel", diameter=2, depth=4))
    # Both sockets need the entire wall along the extra hole depth, even
    # where the outside dimensions of each piece appear wide enough.
    for side in "ab":
        piece = sp.Piece(poly if side == "a" else poly.mirror((0, 0, 1)).translate((0, 0, 32)))
        for x, allowed in ((14, True), (21, False)):
            center = np.array([x, 12.0, 16.0])
            z = pin.distance(side)
            box = (
                center - [pin.reach, pin.reach, z if side == "a" else 0],
                center + [pin.reach, pin.reach, z if side == "b" else 0],
            )
            assert piece.available(*box)
            assert piece.fits(frame(2), center, pin, side, box) == allowed


def test_full_size_check_discards_infeasible_incline(tmp_path, monkeypatch):
    from slice_planner import Cut, TiltedCut

    # A sketch may underestimate the extremities. A full cuboid needs the
    # centre cut at X=60 to stay inside the 60 mm limit.
    n = (float(np.cos(0.3)), float(np.sin(0.3)), 0.0)
    proposal = TiltedCut(Incline(n), 60 * n[0] + 25 * n[1], None)
    monkeypatch.setattr(sp, "analysis", lambda *_: {1: Cut(0, 60.0, 1, 1, proposal)})
    body = M.cube((120, 50, 45))
    plan, parts = staged(body, options([60] * 3), tmp_path)
    assert plan["nodes"][0][:2] == [0, 60.0]
    assert plan["count"] == 2
    assert all(max(extent) <= 60 + sp.EPS for extent in plan["sizes"])
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume())


def test_independent_tilts_preserve_existing_air_gap():
    first = bridge()
    second = bridge((0, 0, 180)).translate((0, 0, 55))
    body = first + second
    plan, parts = sp.plan(body, options([54, 75, 60]))
    assert plan["nodes"][0][0] == 3
    assert plan["assembly"]["groups"] == [[1, 2], [3, 4]]
    assert len(plan["assembly"]["steps"]) == 2 and all("normal" in step for step in plan["assembly"]["steps"])
    origin = sp.bounds(body)[0]
    for i, part in enumerate(parts):
        point = sp.bounds(part.solid).mean(axis=0) - origin
        node = plan["nodes"][0]
        while node[0] >= 0:
            k, h, l, r, *n = node
            distance = point @ n if n else point[k]
            node = plan["nodes"][l if distance < h else r]
        assert node[1] == i


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("mode", ["dowel", "none"])
def test_plugs_never_require_an_extra_cut_on_a_full_size_part(tmp_path, stream, mode):
    source = M.cube((80, 28, 25))
    config = options([40, 30, 30], mode)
    plan, parts = staged(source, config, tmp_path) if stream else sp.plan(source, config)
    assert plan["count"] == 2 and not plan["missing"]
    assert np.allclose(plan["sizes"][:2], [(40, 28, 25)] * 2)
    assert bool(plan["joints"]) == bool(plan["packs"]) == (mode == "dowel")
    assert all(j["loose"] for j in plan["joints"])
    assert all(pair["label"] for pair in plan["assembly"]["pairs"])
    assert all(part.build().volume() < part.solid.volume() for part in parts)


@pytest.mark.parametrize("stream", [False, True])
def test_minimum_applies_to_the_model_before_connectors_not_to_loose_pins(tmp_path, stream):
    source = M.cube((30, 30, 30))
    config = options([15] * 3, mode="dowel")
    plan, parts = staged(source, config, tmp_path) if stream else sp.plan(source, config)
    assert len(parts) == plan["count"] == 8
    assert all(np.allclose(part.high - part.low, 15) for part in parts)
    assert plan["packs"] and all(pack["size"][2] < 15 for pack in plan["packs"])
    assert sum(part.solid.volume() for part in parts) == pytest.approx(source.volume())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "span, size, bed",
    [
        ([50, 30, 14.99], [25] * 3, [150] * 3),
        ([50, 30, 35], [25, 14.9, 25], [150] * 3),
        ([50, 30, 35], [25] * 3, [14, 150, 150]),
        # A pin would extend the first half beyond 15 mm. The cut itself
        # would leave only 14.5 mm of the original model on either side.
        ([29, 30, 35], [17, 35, 35], [150] * 3),
    ],
)
def test_minimum_cannot_be_waived_by_accepting_warnings(tmp_path, span, size, bed, stream):
    source = M.cube(span)
    config = dict(options(size), bed=bed, allowMissing=True, acceptSurface=True)
    with pytest.raises(CutError, match="15 mm"):
        staged(source, config, tmp_path) if stream else sp.plan(source, config)


@pytest.mark.parametrize("stream", [False, True, "evicted"])
def test_reposition_cut_to_keep_small_tip_attached(tmp_path, monkeypatch, stream):
    main = M.cube((80, 22, 22))
    base = M.cube((24, 12, 16)).translate((0, 20, 3))
    tip = M.cube((27, 6, 10)).translate((16, 30, 6))
    body = main + base + tip
    config = options([50] * 3)
    if stream:
        # Force the fallback grid. At x=40 the right part contains the
        # separate 3 x 6 x 10 mm tip. Retry the cut after writing the left.
        monkeypatch.setattr(st.planner, "proxy_mesh", lambda *_: None)
        if stream == "evicted":
            monkeypatch.setattr(st, "RETRY_BYTES", 0)
        events = []
        job = st.Staged(save(body, tmp_path), config, tmp_path, lambda p, s: events.append((p, s)))
        plan, parts = sp.plan(None, config, staged=job)
        assert any("Flytter snit" in msg for _, msg in events)
        assert [p for p, _ in events] == sorted(p for p, _ in events)
        assert not plan["islands"] and not list(tmp_path.glob("*.bin"))
        assert len(list(tmp_path.glob("*.npz"))) == 2
    else:
        plan, parts = sp.plan(body, config)
    assert plan["count"] == 2
    assert sum((part.solid ^ tip).volume() > 0.001 for part in parts) == 1
    assert sum(part.solid.volume() for part in parts) == pytest.approx(body.volume())
    assert all(len(part.solid.decompose()) == 1 for part in parts)
    assert all(np.all(part.high - part.low >= 15) for part in parts)
    assert all(max(extent) <= 50 for extent in plan["sizes"])
    assert len(plan["assembly"]["steps"]) == 1 and not plan["assembly"]["unmarked"]


@pytest.mark.parametrize("side", [0, 80])
def test_replay_one_branch_keeps_accepted_siblings(tmp_path, monkeypatch, side):
    main = M.cube((160, 22, 22))
    base = M.cube((24, 12, 16)).translate((side, 20, 3))
    tip = M.cube((27, 6, 10)).translate((side + 16, 30, 6))
    body = main + base + tip
    monkeypatch.setattr(st.planner, "proxy_mesh", lambda *_: None)
    results = []
    for budget in (st.RETRY_BYTES, 0):
        monkeypatch.setattr(st, "RETRY_BYTES", budget)
        folder = tmp_path / str(budget)
        folder.mkdir()
        plan, parts = staged(body, options([50] * 3), folder)
        assert len(parts) == 4 and len(list(folder.glob("*.npz"))) == 4
        assert not list(folder.glob("*.bin"))
        assert sum(part.solid.volume() for part in parts) == pytest.approx(body.volume())
        assert sum((part.solid ^ tip).volume() > 0.001 for part in parts) == 1
        results.append(plan)
    assert results[0] == results[1]


def test_staged_cut_on_a_dense_ledge_only_counts_the_perimeter(tmp_path, monkeypatch):
    # X=40 is the only two-piece cut and coincides with the end of the
    # ledge. Its many internal edges can span multiple triangle blocks.
    body = (M.cube((80, 22, 22)) + M.cube((40, 32, 22))).refine(8)
    src = save(body, tmp_path)
    monkeypatch.setattr(st, "BLOCK", 300)
    monkeypatch.setattr(st, "MAX_SECTION", 128)
    limit = np.array([40.0, 50.0, 50.0])
    job = st.Staged(src, options(limit.tolist()), tmp_path, lambda *_: None)
    parts, nodes, _ = job._split(limit, {})
    assert nodes[0][:2] == [0, 40] and len(parts) == 2
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume())
    # A true perimeter above the budget still rules out that layout.
    monkeypatch.setattr(st, "MAX_SECTION", 4)
    with pytest.raises(st.planner.NoRoom, match="for kompleks"):
        job.alternative()._split(limit, {})


def test_exact_multiple_can_use_an_extra_slab_instead_of_losing_a_tip(tmp_path, monkeypatch):
    main = M.cube((80, 22, 22))
    base = M.cube((24, 12, 16)).translate((0, 20, 3))
    tip = M.cube((27, 6, 10)).translate((16, 30, 6))
    body = main + base + tip
    monkeypatch.setattr(st.planner, "proxy_mesh", lambda *_: None)
    config = dict(options([40, 50, 50]), reviewFragments=True)
    job = st.Staged(save(body, tmp_path), config, tmp_path, lambda *_: None)
    # The only 2-piece split is at X=40. A cut there severs the tip.
    pieces, _, _ = job.partition(np.array(config["size"], dtype=float))
    assert len(pieces) == 3 and not job.omitted and not job.islands
    assert all(15 <= (p.high - p.low)[0] <= 40 for p in pieces)
    assert sum((part.solid ^ tip).volume() > 0.001 for part in pieces) == 1
    assert sum(part.solid.volume() for part in pieces) == pytest.approx(body.volume())


@pytest.mark.parametrize("maximum, expected", [(50, 40.5), (40, 40.0)])
def test_full_mesh_can_avoid_grazing_a_small_recess(tmp_path, monkeypatch, maximum, expected):
    # A bent channel just reaches the proposed plane. Avoid the tiny inner
    # outline when possible, but retain the channel and exact size limits.
    block = M.cube((80, 40, 40))
    tunnel = M.cylinder(10.2, 0.8, 0.8, 24).rotate((0, 90, 0)).translate((30, 20, 20))
    entry = M.cube((4, 21, 4)).translate((29, 0, 18))
    source = block - (tunnel + entry)
    monkeypatch.setattr(sp, "analysis", lambda *_: {1: st.planner.Cut(0, 40.0, 1, 1)})
    result, parts = staged(source, options([maximum, 50, 50], mode="dowel"), tmp_path)
    assert result["count"] == 2 and result["nodes"][0][:2] == [0, expected]
    assert not list(tmp_path.glob("*.trial"))
    assert sum(q.solid.volume() for q in parts) == pytest.approx(source.volume(), rel=1e-6)
    assert all(p.high[0] - p.low[0] <= maximum for p in parts)


@pytest.mark.parametrize(
    "reverse, x, shoulder",
    [(False, 24, 38), (False, 56, 38), (True, 24, 38), (True, 56, 38), (False, 24, 35)],
)
def test_lean_across_a_second_cut_to_clear_recesses(tmp_path, monkeypatch, reverse, x, shoulder):
    # A thin front meets a wide back in a T. The initial straight cut
    # grazes four blind bores. Only one direction of tilt clears them all.
    # Bringing the shoulders forward makes that turn clip an extra piece.
    body = M.cube((44, 40, 40)).translate((18, 0, 0))
    body += M.cube((80, 66 - shoulder, 40)).translate((0, shoulder, 0))
    drill = M.cylinder(26.4, 0.8, 0.8, 24).rotate((-90, 0, 0))
    for z in (8, 16, 24, 32):
        body -= drill.translate((x, 0, z))
    if reverse:
        body = body.mirror((0, 1, 0)).translate((0, 66, 0))
    cut = st.planner.Cut(1, 40.0 if reverse else 26.0, 1, 1)
    monkeypatch.setattr(sp, "analysis", lambda *_: {1: cut})
    plan, parts = staged(body, options([50, 48, 50]), tmp_path)
    root = plan["nodes"][0]
    if shoulder == 38:
        assert root[0] == 4 and (root[4] > 0) == ((x < 40) != reverse)
        assert len(plan["assembly"]["steps"][-1]["matches"]) == 2
        assert plan["assembly"]["steps"][-1]["normal"] == root[4:]
    else:
        assert root[:2] == [1, 26.5]
    assert len(parts) == 3 and not plan["missing"] and not plan["assembly"]["unmarked"]
    assert not list(tmp_path.glob("*.trial"))
    assert sum(p.solid.volume() for p in parts) == pytest.approx(body.volume(), rel=1e-6)
    assert all(min(p.high - p.low) >= 15 for p in parts)
    assert all(np.all(s <= np.array(plan["limit"]) + sp.EPS) for s in plan["sizes"])
    assert all(s.status() == md.Error.NoError for _, s in sp.build(plan, parts))


def test_stl_precision_is_checked_on_both_sides_of_a_proposed_seam():
    # A thin triangle can survive rounding near the base of one part but
    # disappear near the top of its taller neighbour.
    triangle = np.array([[[0.0, 0, 100], [1.0, 0, 100], [0.5, 0, 100.000002]]])
    short = sp.Piece(M.cube((35, 18, 30)).translate((0, 0, 99)))
    tall = sp.Piece(M.cube((35, 18, 120)).translate((0, -18, 0)))
    assert st._survives_rounding(triangle, [short])
    assert not st._survives_rounding(triangle, [short, tall])
    triangle[0, 2, 2] += 0.001
    assert st._survives_rounding(triangle, [short, tall])


@pytest.mark.parametrize("backend", ["memory", "staged", "dense"])
@pytest.mark.parametrize("axis", [0, 1, 2])
def test_maximum_is_not_a_required_cut_spacing(tmp_path, monkeypatch, backend, axis):
    # Dividing a 200 mm model into two pieces forces a seam on a 3 mm
    # bridge. A third part lets both seams pass through the broad shoulders.
    shoulder = M.cube((80, 40, 40))
    bridge = M.cube((60, 3, 40)).translate((70, 18, 0))
    model = shoulder + bridge + shoulder.translate((120, 0, 0))
    model = model.rotate(((0, 0, 0), (0, 0, 90), (0, 90, 0))[axis])
    size = [50] * 3
    size[axis] = 100
    cfg = options(size)
    if backend != "memory":
        if backend == "dense":
            # Force the one-row planning pass to stay within the leaf
            # budget while keeping every original triangle for printing.
            model = model.refine(6)
            monkeypatch.setattr(st, "MAX_LEAF", model.num_tri() - 1)
        events = []
        job = st.Staged(save(model, tmp_path), cfg, tmp_path, lambda n, _: events.append(n))
        plan, pieces = sp.plan(None, cfg, staged=job)
        assert events == sorted(events)
        assert not plan["islands"]
        if backend == "dense":
            assert sum(p.solid.num_tri() for p in pieces) >= model.num_tri()
    else:
        plan, pieces = sp.plan(model, cfg)
    assert len(pieces) == 3
    assert len(plan["assembly"]["pairs"]) == 2
    assert all(pair["label"] and pair["joints"] for pair in plan["assembly"]["pairs"])
    assert not plan["missing"]
    assert sum(p.solid.volume() for p in pieces) == pytest.approx(model.volume())
    for part in pieces:
        assert np.all(part.high - part.low >= 15 - sp.EPS)
        assert np.all(part.high - part.low <= np.array(size) + sp.EPS)
        assert part.build().status() == md.Error.NoError

"""Surface repair, staged cuts and supervisor limits without private model files."""

import zipfile

import numpy as np
import pytest
import trimesh

import slice_cut
import slice_cut_jobs as jobs
import slice_geometry
import slice_partition
import slice_repair
import slice_staged
import slice_stl
from slice_connectors import CutError


def report(*_):
    pass


@pytest.mark.parametrize("defect", ["hole", "inverted", "flipped", "duplicate", "degenerate", "collinear"])
def test_verify_repaired_copy_preserves_source_and_scale(tmp_path, defect):
    model = trimesh.creation.box(extents=[16, 8, 10])
    source = tmp_path / "source.stl"
    faces = model.faces.copy()
    if defect == "hole":
        model.update_faces(model.face_normals[:, 2] < 0.9)
    elif defect == "flipped":
        faces[:3] = faces[:3, ::-1]
        model.faces = faces
    elif defect == "inverted":
        model.invert()
    elif defect == "duplicate":
        model.faces = np.vstack([faces, faces[:2]])
    elif defect == "degenerate":
        model.faces = np.vstack([faces, faces[0][[0, 0, 1]]])
    else:
        a, b, c = faces[0]
        m = len(model.vertices)
        model.vertices = np.vstack([model.vertices, (model.vertices[a] + model.vertices[b]) / 2])
        model.faces = np.vstack([faces[1:], [a, m, c], [m, b, c], [b, a, m]])
    model.export(source)
    raw = source.read_bytes()
    info = slice_cut.execute(source, {"action": "inspect"}, tmp_path, report)["inspection"]
    assert info["needsRepair"] and list(tmp_path.iterdir()) == [source]
    request = {"action": "repair", "signature": info["signature"]}
    with pytest.raises(CutError, match="bekræft"):
        slice_cut.execute(source, request, tmp_path, report)
    with pytest.raises(CutError, match="igen"):
        slice_cut.execute(source, dict(request, confirmRepair=True, signature="old"), tmp_path, report)
    assert list(tmp_path.iterdir()) == [source]
    result = slice_cut.execute(source, dict(request, confirmRepair=True), tmp_path, report)
    assert not result["inspection"]["needsRepair"]
    mesh = slice_stl.mesh(tmp_path / "repaired.stl", 100)
    assert mesh.is_volume and mesh.volume == pytest.approx(16 * 8 * 10)
    assert source.read_bytes() == raw


def test_refuse_flat_copy(tmp_path):
    source = tmp_path / "open.stl"
    model = trimesh.creation.box()
    model.update_faces([0])
    model.export(source)
    info = slice_repair.inspect(source, {}, tmp_path, report).info()
    with pytest.raises(CutError):
        slice_cut.execute(
            source,
            {"action": "repair", "confirmRepair": True, "signature": info["signature"]},
            tmp_path,
            report,
        )
    assert source.is_file()


@pytest.mark.parametrize("hole", [False, True])
def test_export_retriangulates_only_straight_zero_area_strips(tmp_path, hole):
    model = trimesh.creation.box(extents=[24, 30, 18])
    a, b, c = model.faces[0]
    start, end = model.vertices[[a, b]]
    p, q = len(model.vertices), len(model.vertices) + 1
    points = np.vstack((model.vertices, (3 * start + end) / 4, (start + end) / 2))
    # One side follows A-P-Q-B. The other still follows B-A. Float32
    # rounding has flattened the two intervening triangles.
    strip = [(a, p, c), (p, q, c), (q, b, c), (a, b, q), (a, q, p)]
    faces = np.vstack((model.faces[2 if hole else 1 :], strip))
    path = tmp_path / "output.stl"
    trimesh.Trimesh(points, faces, process=False).export(path)
    original = path.read_bytes()
    before = slice_repair.inspect(path, {}, tmp_path, report)
    assert before.degenerate == 2 and before.open
    if hole:
        assert not slice_repair.verify_export(path, tmp_path)
        assert path.read_bytes() == original
        return
    assert slice_repair.verify_export(path, tmp_path)
    after = slice_repair.inspect(path, {}, tmp_path, report)
    assert not after.info()["needsRepair"] and after.faces == before.faces
    final = slice_stl.mesh(path, 100)
    assert final.is_volume and final.volume == pytest.approx(model.volume)
    assert set(map(tuple, final.vertices)) == set(map(tuple, points))


def test_export_matches_both_chains_of_a_flattened_strip(tmp_path):
    model = trimesh.creation.box(extents=[24, 30, 18])
    a, b, c, d = 0, 1, 3, 4
    start, end = model.vertices[[a, b]]
    p, q = len(model.vertices), len(model.vertices) + 1
    points = np.vstack((model.vertices, (3 * start + end) / 4, (start + end) / 2))
    # Neither the A-P-B nor the B-Q-A side has a single edge long enough
    # to span the whole strip. Both need to use the same subdivision.
    strip = [(a, p, c), (p, b, c), (b, q, d), (q, a, d), (p, a, q), (p, q, b)]
    faces = np.vstack((model.faces[2:], strip))
    path = tmp_path / "strip.stl"
    trimesh.Trimesh(points, faces, process=False).export(path)
    assert slice_repair.inspect(path, {}, tmp_path, report).degenerate == 2
    assert slice_repair.verify_export(path, tmp_path)
    final = slice_stl.mesh(path, 100)
    assert final.is_volume and final.volume == pytest.approx(model.volume)
    assert len(final.faces) == len(faces)
    assert set(map(tuple, final.vertices)) == set(map(tuple, points))


def test_rounding_preserves_the_order_of_close_corners_on_a_cut(tmp_path):
    model = trimesh.creation.box(extents=[24, 30, 200]).apply_translation((0, 0, 100))
    z = [142.1682695, 142.1682545, 142.1682522]
    points = np.vstack((model.vertices, [[-12, -15, value] for value in z]))
    # 9 and 10 round together. Moving 10 towards the top of the part
    # would put it exactly on top of 8, creating two non-manifold edges.
    chain = [1, 8, 9, 10, 0]
    strip = [face for a, b in zip(chain, chain[1:]) for face in [(a, b, 4), (b, a, 3)]]
    model = trimesh.Trimesh(points, np.vstack((model.faces[2:], strip)), process=False)
    rounded = slice_cut._print_mesh(model)
    assert np.all(np.diff(rounded.vertices[chain, 2]) < 0)
    assert np.array_equal(rounded.bounds, model.bounds)
    path = tmp_path / "corners.stl"
    slice_stl.write_binary(rounded, path)
    assert slice_repair.verify_export(path, tmp_path)


@pytest.mark.parametrize("project", [True, False])
def test_streamed_caps_with_holes_and_mirrored_coordinates(tmp_path, monkeypatch, project):
    monkeypatch.setattr(slice_staged, "STAGE_AT", 1)
    monkeypatch.setattr(slice_staged, "BLOCK", 7)
    model = trimesh.creation.annulus(r_min=6, r_max=23, height=32, sections=64)
    if project:
        source = tmp_path / "ring.3mf"
        slice_geometry.painted_project(model, {}, 1, source)
        small = slice_geometry.project_mesh(source)
        compact = slice_geometry.project_mesh(source, compact=True)
        assert np.array_equal(small.faces, compact.faces)
        assert np.allclose(small.vertices, compact.vertices)
    else:
        source = tmp_path / "ring.stl"
        model.export(source)
    options = {
        "action": "preview",
        "size": [50, 50, 18],
        "bed": [120] * 3,
        "mode": "none",
        "engrave": False,
        "geometry": {"sy": -100},
    }
    events = []
    plan = slice_cut.execute(source, options, tmp_path, lambda p, s: events.append(p))["plan"]
    assert plan["staged"] and plan["count"] == 2 and events == sorted(events)
    assert list(tmp_path.iterdir()) == [source]
    options.update(action="divide", signature="stale")
    with pytest.raises(CutError, match="forhåndsvisning"):
        slice_cut.execute(source, options, tmp_path, report)
    options["signature"] = plan["signature"]
    out = slice_cut.execute(source, options, tmp_path, report)
    parts = [slice_stl.mesh(tmp_path / (key + ".stl"), 4096) for key in out["parts"]]
    assert all(p.is_volume and p.euler_number == 0 for p in parts)
    assert sum(p.volume for p in parts) == pytest.approx(model.volume, rel=1e-5)
    assert not list(tmp_path.glob("*.bin"))


def test_staged_parts_use_same_labels_and_plugs_as_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(slice_staged, "STAGE_AT", 0)
    source = tmp_path / "box.stl"
    trimesh.creation.box(extents=[48, 36, 16]).export(source)
    options = {
        "action": "preview",
        "size": [24, 24, 20],
        "bed": [200] * 3,
        "mode": "dowel",
        "engrave": True,
        "guide": True,
    }
    plan = slice_cut.execute(source, options, tmp_path, report)["plan"]
    options.update(action="divide", signature=plan["signature"])
    out = slice_cut.execute(source, options, tmp_path, report)
    assert out["plan"] == plan and plan["count"] == 4 and len(plan["assembly"]["steps"]) == 3
    assert plan["joints"] and not plan["missing"] and out["guide"]
    assert (tmp_path / "assembly.pdf").read_bytes().startswith(b"%PDF")
    assert len(out["parts"]) == len(plan["sizes"])


def test_compact_xml_rejects_doctype(tmp_path):
    source = tmp_path / "invalid.3mf"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("3D/3dmodel.model", '<!DOCTYPE model [<!ENTITY size "42">]><model/>')
    with pytest.raises(ValueError, match="XML"):
        slice_geometry.project_mesh(source, compact=True)


def test_supervisor_reports_limit_and_runs_next_request(tmp_path, monkeypatch):
    source = tmp_path / "box.stl"
    trimesh.creation.box().export(source)
    with monkeypatch.context() as m:
        m.setattr(jobs, "_memory", lambda pid: (5000, 5100))
        with pytest.raises(jobs.JobError, match="Hukommelsesgrænsen"):
            jobs.run(source, {"action": "inspect"}, tmp_path)
    with monkeypatch.context() as m:
        m.setattr(jobs, "_disk", lambda directory: 99999 * jobs.MIB)
        with pytest.raises(jobs.JobError, match="diskplads"):
            jobs.run(source, {"action": "inspect"}, tmp_path)
    result = jobs.run(source, {"action": "inspect"}, tmp_path)
    assert not result["inspection"]["needsRepair"] and result["inspection"]["triangles"] == 12


def test_staged_rejects_unavoidable_part_count_before_cutting(tmp_path):
    # Volume alone gives only 488 parts. Separated samples along each
    # axis prove the box requires at least 576, regardless of cut order.
    source = tmp_path / "large.stl"
    trimesh.creation.box(extents=[752, 762, 851]).export(source)
    job = slice_staged.Staged(source, {}, tmp_path, report)
    with pytest.raises(CutError, match="mindst 576 dele.*512 dele"):
        job.partition(np.full(3, 100.0))
    assert job.root.path.exists()


def test_staged_explains_the_volume_limit_and_thin_edges(tmp_path):
    source = tmp_path / "thin.stl"
    tab = trimesh.creation.box(extents=[100, 25, 8])
    tall = trimesh.creation.box(extents=[25, 25, 32]).apply_translation((40, 0, 20))
    trimesh.util.concatenate([tab, tall]).export(source)
    job = slice_staged.Staged(source, {}, tmp_path, report)
    assert "8 mm på Z" in job.edge_hint(np.array([20, 40, 40]))
    assert job.edge_hint(np.array([95, 40, 40])) is None
    with pytest.raises(CutError, match="mindst 1000 dele.*512 dele"):
        slice_partition.check_volume(200**3, np.full(3, 20.0))


def test_part_bound_preserves_spacing_across_air_gaps(tmp_path):
    # Both islands fit within one X span. Counting each interval separately
    # would incorrectly double the bound. Unequal dimensions avoid edge hits.
    source = tmp_path / "gap.stl"
    block = trimesh.creation.box(extents=[30, 45, 50])
    trimesh.util.concatenate([block, block.copy().apply_translation([50, 0, 0])]).export(source)
    job = slice_staged.Staged(source, {}, tmp_path, report)
    assert slice_staged._part_lower_bound(job.root, np.full(3, 100.0), [1, 1, 1]) == 1


def test_staged_fallback_reads_original_again_after_a_failed_row(tmp_path, monkeypatch):
    source = tmp_path / "source.stl"
    trimesh.creation.box(extents=[120, 60, 35]).export(source)
    options = dict(size=[60, 30, 35], bed=[150] * 3, mode="none")
    job = slice_staged.Staged(source, options, tmp_path, report)
    trial = job.alternative()
    assert trial.root.path.is_file() and not job.root.path.exists()
    # A speculative layout can exceed the budget even if the basic grid fits.
    monkeypatch.setattr(slice_partition, "MAX_PIECES", 3)
    with pytest.raises(slice_partition.planner.NoRoom, match="For mange dele"):
        trial.row_partition(0, {}, np.array(options["size"]), None, None)
    monkeypatch.setattr(slice_partition, "MAX_PIECES", 4)
    plan, pieces = slice_partition.plan(None, options, staged=job)
    assert plan["count"] == 4
    assert sum(p.solid.volume() for p in pieces) == pytest.approx(120 * 60 * 35)

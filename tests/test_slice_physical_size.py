"""Split the model in final print coordinates, independent of the source units."""

import manifold3d as md
import numpy as np
import pytest
import trimesh

import slice_cut
import slice_geometry as geometry
import slice_objects
import slice_partition as sp
import slice_staged as st
from slice_connectors import CutError


def settings(scale):
    return dict(
        action="preview",
        geometry=dict(sx=scale, sy=scale, sz=scale),
        bed=[350, 320, 325],
        size=[100, 100, 100],
        engrave=True,
    )


def model(*bodies):
    # Keep the independent surfaces of a scanner export. Taking a Boolean
    # union here would remove the internal detail we want to exercise.
    return trimesh.util.concatenate([slice_cut.mesh_of(b) for b in bodies])


def preview(tmp_path, source, scale, stream):
    config = settings(scale)
    if stream:
        path = tmp_path / "source.stl"
        source.export(path)
        task = st.Staged(path, config, tmp_path, lambda *_: None)
        return sp.plan(None, config, staged=task)
    return sp.plan(slice_cut.prepared(source, config), config)


@pytest.mark.parametrize("stream", [False, True])
def test_internal_scan_surface_is_not_a_separate_print_at_any_scale(tmp_path, stream):
    # A thin tetrahedron crosses the old absolute volume cutoff when the
    # user doubles the size. It stays embedded in the same print throughout.
    block = md.Manifold.cube((160, 48, 48), center=True)
    detail = md.Manifold.tetrahedron().scale((0.03125, 0.03125, 0.00001)).translate((41, 0, 0))
    assert detail.volume() / 8 < 1e-8 < detail.volume()
    expected = None
    for scale in (100, 200, 25600, 0.78125):
        source = model(block, detail).apply_scale(100 / scale)
        result, parts = preview(tmp_path, source, scale, stream)
        assert result["count"] == 2 and not result.get("islands")
        # The small surface is still in the original coordinates of its
        # parent. No source triangles were discarded to get past the check.
        assert sorted(len(p.solid.decompose()) for p in parts) == [1, 2]
        assert all(len(sp.material_shells(p.solid)) == 1 for p in parts)
        if expected is None:
            expected = result
        assert result == expected


@pytest.mark.parametrize("stream", [False, True])
def test_floating_fragment_in_cavity_cannot_bypass_minimum(tmp_path, stream):
    outer = md.Manifold.cube((160, 60, 60), center=True)
    inner = md.Manifold.cube((24, 24, 24), center=True).translate((41, 0, 0))
    # A loose speck is inside the bounding box but surrounded by air.
    loose = md.Manifold.cube((2, 2, 2), center=True).translate((41, 0, 0))
    source = model(outer - inner, loose)
    assert len(sp.material_shells(slice_cut.solid_of(source))) == 2
    with pytest.raises(CutError, match="15 mm|løse stykker"):
        preview(tmp_path, source, 100, stream)


@pytest.mark.parametrize("stream", [False, True])
def test_omitting_source_fragments_needs_its_own_review(tmp_path, monkeypatch, stream):
    outer = md.Manifold.cube((160, 60, 60), center=True)
    cavity = md.Manifold.cube((24, 24, 24), center=True).translate((41, 0, 0))
    floating = md.Manifold.cube((2, 2, 2), center=True).translate((41, 0, 0))
    chip = md.Manifold.cube((4, 3, 5), center=True).translate((-90, 0, 0))
    path = tmp_path / "source.stl"
    model(outer - cavity, floating, chip).export(path)
    original = path.read_bytes()
    if stream:
        monkeypatch.setattr(st, "STAGE_AT", 1)
        monkeypatch.setattr(st.planner, "proxy_mesh", lambda *_: None)
    config = dict(settings(100), mode="none", engrave=False, reviewFragments=True)
    result = slice_cut.execute(path, config, tmp_path, lambda *_: None)["plan"]
    assert result["count"] == 2 and len(result["omitted"]) == 2
    assert np.allclose(np.ptp(result["omitted"], axis=1), [[4, 3, 5], [2, 2, 2]])
    assert result["omitted"][0][0][0] == 0
    # The preview still shows the original input, including the chip on
    # the left. The split plane must stay relative to its original origin.
    assert result["nodes"][0][1] == pytest.approx(result["sizes"][0][0] + 12)
    export = dict(
        config, action="divide", signature=result["signature"], allowMissing=True, acceptSurface=True
    )
    with pytest.raises(CutError, match="Bekræft.*små"):
        slice_cut.execute(path, export, tmp_path, lambda *_: None)
    assert list(tmp_path.iterdir()) == [path]
    with pytest.raises(CutError, match="ændret"):
        slice_cut.execute(
            path, dict(export, acceptFragments=True, signature="old"), tmp_path, lambda *_: None
        )
    built = slice_cut.execute(path, dict(export, acceptFragments=True), tmp_path, lambda *_: None)
    assert built["plan"] == result
    assert path.read_bytes() == original
    parts = [trimesh.load(tmp_path / (k + ".stl")) for k in built["parts"]]
    assert all(p.is_volume for p in parts)
    assert sum(p.volume for p in parts) == pytest.approx(outer.volume() - cavity.volume())


def test_fragment_review_preserves_embedded_and_hollow_geometry():
    main = md.Manifold.cube((40, 60, 60))
    detail = md.Manifold.cube((2, 2, 2)).translate((10, 10, 10))
    hollow = md.Manifold.cube((10, 10, 10)) - md.Manifold.cube((4, 4, 4)).translate((3, 3, 3))
    body = slice_cut.solid_of(model(main, detail, hollow.translate((50, 0, 0))))
    reviewed, _, omitted = sp.review_fragments(body, np.zeros(3))
    assert reviewed is body and not omitted


@pytest.mark.parametrize("offset, touches_main", [(0, False), (0.5, False), (0, True)])
def test_review_only_includes_inner_faces_that_share_an_edge_exclusively_with_the_chip(offset, touches_main):
    # A scanner can produce a tiny inward-facing tetrahedron pinched
    # against an otherwise detached chip. A bounding box or a shared corner
    # alone is insufficient to identify its owner.
    main = md.Manifold.cube((160, 60, 60)).translate((-160 if touches_main else -170, -60, -60))
    chip = md.Manifold.cube((4, 4, 4))
    vertices = np.array([[offset, 0, 0], [4, 0, 0], [2, 1, 1], [2, 1, 2]], dtype="d")
    triangles = np.array([[0, 1, 2], [0, 3, 1], [0, 2, 3], [1, 3, 2]], dtype="u8")
    inward = md.Manifold(md.Mesh64(vertices, triangles))
    assert inward.volume() < 0
    body = sp.planner.shell_mesh([main, chip, inward])
    reviewed, _, omitted = sp.review_fragments(body, np.zeros(3))
    if offset or touches_main:
        assert reviewed is body and not omitted
    else:
        assert omitted == [[[0, 0, 0], [4, 4, 4]]]
        assert reviewed.volume() == pytest.approx(main.volume())
        assert len(reviewed.decompose()) == 1


def test_life_size_height_and_mirror_survive_scaling(tmp_path):
    source = trimesh.creation.box(extents=[0.25, 0.125, 1.75])
    opts = settings(100000)
    opts.update(size=[300, 300, 300], mode="none", engrave=False)
    opts["geometry"]["sx"] *= -1
    plan = slice_cut.process(source.copy(), opts, tmp_path)["plan"]
    out = slice_cut.process(source.copy(), dict(opts, action="divide", signature=plan["signature"]), tmp_path)
    sizes = [trimesh.load(tmp_path / (key + ".stl")).extents for key in out["parts"]]
    assert len(sizes) == 6 and all(np.allclose(s[:2], [250, 125]) for s in sizes)
    assert sum(s[2] for s in sizes) == pytest.approx(1750)
    assert all(15 <= min(s) <= max(s) <= 300 for s in sizes)


@pytest.mark.parametrize("scale", [0.125, 12345.6789, 100000])
def test_object_and_project_scales_agree(scale):
    config = dict(manual=True, objects=[dict(file_id=1, filament=1, scale=scale)])
    value = slice_objects.prepare(config, 1)["objects"][0]["scale"]
    assert geometry.transform(dict(sx=-value))["sx"] == -scale
    matrix = np.diag([scale / 100] * 3 + [1])[:3].ravel().tolist()
    assert geometry.transform(dict(edits=[dict(part=0, matrix=matrix)]))["edits"][0]["matrix"] == matrix


@pytest.mark.parametrize("value", [0, None, False, 1e-290, 1e100, float("nan"), float("inf")])
def test_invalid_scale_is_rejected(value):
    with pytest.raises(ValueError):
        geometry.transform({"sx": value})
    with pytest.raises(ValueError):
        geometry.transform({"x": 1001, "sx": 100000})

"""STL block boundaries, preview-only diagnostics and bounded mesh reduction."""

import gzip
import json
import os
import struct
import zipfile

import numpy as np
import pytest
import trimesh

import slice_geometry
import slice_stl
import thumbnail_mesh as tm
import thumbnail_sources as src


def binary(triangles, count=None):
    data = np.zeros(len(triangles), dtype=slice_stl.RECORD)
    data["points"] = triangles
    return (
        b"solid binary".ljust(80, b"\0")
        + struct.pack("<I", len(data) if count is None else count)
        + data.tobytes()
    )


def sample():
    return np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 0, -0.0], [0, 1, 0], [0, 0, 1]]], dtype="<f4")


def test_binary_solid_header_preserves_the_painted_facet_order(tmp_path):
    p = tmp_path / "a.stl"
    p.write_bytes(binary(sample()))
    assert slice_stl.binary_count(p) == 2
    mesh = slice_stl.mesh(p, 2)
    assert len(mesh.vertices) == 4
    np.testing.assert_array_equal(mesh.triangles, sample())
    with pytest.raises(ValueError, match="trekanter"):
        slice_stl.mesh(p, 1)


def test_streamed_3mf_volume_keeps_face_order_and_normals(tmp_path, monkeypatch):
    mesh = trimesh.creation.box(extents=[24, 18, 8])
    mesh.apply_transform(trimesh.transformations.rotation_matrix(0.35, [1, 2, 0]))
    monkeypatch.setattr(slice_stl, "BLOCK", 5 * slice_stl.RECORD.itemsize)
    header, *blocks = slice_stl.binary_blocks(mesh)
    assert len(header) == 84 and int.from_bytes(header[80:], "little") == 12
    assert [len(block) for block in blocks] == [250, 250, 100]
    data = np.frombuffer(b"".join(blocks), dtype=slice_stl.RECORD)
    np.testing.assert_array_equal(data["points"], mesh.triangles.astype("<f4"))
    np.testing.assert_allclose(data["normal"], mesh.face_normals, atol=1e-6)
    target = tmp_path / "input.stl"
    slice_stl.write_binary(mesh, target)
    assert target.read_bytes() == header + b"".join(blocks)


@pytest.mark.parametrize("scale,angles", [
    ((100, 100, 100), (0, 0, 0)),
    ((80, 80, 80), (0, 0, 0)),
    ((-125, 70, 50), (23, -15, 72)),
    ((40, -110, -80), (0, 0, 90)),
])
def test_streamed_placement_matches_editor_across_blocks(tmp_path, monkeypatch, scale, angles):
    source, target = tmp_path / "source.stl", tmp_path / "placed.stl"
    original = trimesh.creation.icosphere(subdivisions=1, radius=23)
    original.apply_translation([117.25, -40, 120])
    original.export(source)
    expected = slice_geometry.load(source)
    params = slice_geometry.transform(dict(x=49, y=-57, sx=scale[0], sy=scale[1], sz=scale[2]))
    bed = (330, 320)
    slice_geometry.arrange(expected, params, angles, bed)
    monkeypatch.setattr(slice_stl, "BLOCK", 7 * slice_stl.RECORD.itemsize)
    monkeypatch.setattr(trimesh, "load", lambda *a, **k: pytest.fail("loaded a whole STL"))
    [bounds] = slice_geometry.place_stl(source, target, params, angles, bed)
    np.testing.assert_allclose(bounds, expected.bounds, atol=1e-6)
    np.testing.assert_allclose(bounds.mean(axis=0)[:2], [214, 103])
    assert slice_stl.binary_count(target) == len(original.faces)
    data = np.frombuffer(target.read_bytes(), offset=84, dtype=slice_stl.RECORD)
    np.testing.assert_allclose(data["points"], expected.triangles, atol=2e-5)
    np.testing.assert_allclose(data["normal"], expected.face_normals, atol=2e-5)


def test_streamed_placement_rejects_outside_instead_of_moving_model(tmp_path):
    source, target = tmp_path / "source.stl", tmp_path / "placed.stl"
    trimesh.creation.box(extents=[25, 30, 12]).export(source, file_type="stl_ascii")
    with pytest.raises(ValueError, match="uden for printpladen"):
        slice_geometry.place_stl(source, target, slice_geometry.transform({"x": 159}), (0, 0, 0), (330, 320))
    assert not target.exists()


def test_streamed_plate_preserves_offsets_order_and_overlap_checks(tmp_path, monkeypatch):
    a, b, output = (tmp_path / name for name in ("left.stl", "right.3mf", "placed.stl"))
    cube = trimesh.creation.box(extents=[20, 12, 8])
    cube.export(a)
    slice_geometry.painted_project(cube, {}, 1, b)
    params = slice_geometry.transform({"x": -38, "y": -14})
    params["parts"] = [dict(path=b, source_plate=1, geometry=slice_geometry.transform({"x": 26, "y": 17}),
                            rotation=(0, 0, 90))]
    monkeypatch.setattr(slice_geometry, "combine_parts", lambda *a: pytest.fail("whole plate in memory"))
    bounds = slice_geometry.place_stl(a, output, params, (0, 0, 0), (330, 320))
    assert slice_stl.binary_count(output) == 24
    data = np.frombuffer(output.read_bytes(), offset=84, dtype=slice_stl.RECORD)
    for box, part, center in zip(bounds, np.split(data["points"], 2), [(127, 146), (191, 177)], strict=True):
        np.testing.assert_allclose(box, [part.min((0, 1)), part.max((0, 1))], atol=1e-5)
        np.testing.assert_allclose(box.mean(axis=0)[:2], center)
    original = output.read_bytes()
    params["parts"][0]["geometry"].update(x=-36, y=-13)
    with pytest.raises(ValueError, match="overlapper"):
        slice_geometry.place_stl(a, output, params, (0, 0, 0), (330, 320))
    assert output.read_bytes() == original


def test_preview_preserves_source_order_and_aligns_positions(tmp_path, monkeypatch):
    import app

    p = tmp_path / "source.stl"
    p.write_bytes(binary(sample()))
    mesh = slice_stl.mesh(p, 2)
    monkeypatch.setattr(slice_stl, "BLOCK", 36)
    parts = [{"name": "Æske", "ranges": [[0, 0, 2]]}]
    response = app._point_preview(slice_stl.preview_blocks(mesh), len(mesh.faces), parts)
    assert response.is_streamed
    header, first, second = list(response.response)
    assert len(header) % 4 == 0
    assert len(header) == int.from_bytes(header[:4], "little") + 4
    assert json.loads(header[4:]) == parts
    assert response.content_length == len(header) + 72
    np.testing.assert_array_equal(np.frombuffer(first + second, dtype="<f4").reshape(-1, 3, 3), sample())


def test_ascii_whitespace_and_block_boundaries(tmp_path, monkeypatch):
    p = tmp_path / "a.stl"
    monkeypatch.setattr(slice_stl, "BLOCK", 37)
    header = b"\xef\xbb\xbfsolid shape\r\n"
    start = b"  FACET normal 0 0 1\r\n    OUTER\t loop\r\n"
    end = b"   endloop\r\n endfacet\r\n"
    vertices = [b"   vertex 0 0 0\r\n", b"   vertex 1e0 +0 0\r\n", b"   vertex\t0  1 0\r\n"]
    p.write_bytes(header + (start + b"".join(vertices) + end) * 3 + b"endsolid shape")
    assert slice_stl.binary_count(p) is None
    np.testing.assert_array_equal(slice_stl.mesh(p, 3).triangles, np.repeat(sample()[:1], 3, axis=0))
    with pytest.raises(ValueError, match="trekanter"):
        slice_stl.mesh(p, 2)
    # A missing vertex next to a four-vertex loop must not be silently borrowed.
    p.write_bytes(
        header + start + b"".join(vertices[:2]) + end + start + b"".join(vertices + vertices[:1]) + end
    )
    with pytest.raises(ValueError):
        slice_stl.mesh(p, 20)


def test_print_is_strict_and_a_partial_preview_carries_a_warning(tmp_path):
    p = tmp_path / "part.stl"
    raw = binary(sample(), 4) + b"cut short"
    p.write_bytes(b"Binary STL".ljust(80, b"\0") + raw[80:])
    with pytest.raises(ValueError):
        slice_stl.mesh(p, 8)
    issues = set()
    np.testing.assert_array_equal(np.concatenate(list(src.stl(p, issues))), sample())
    assert len(issues) == 1
    broken = sample()
    broken[0] = np.nan
    p.write_bytes(binary(broken))
    with pytest.raises(ValueError):
        slice_stl.mesh(p, 2)
    np.testing.assert_array_equal(np.concatenate(list(src.stl(p, issues))), sample()[1:])
    assert len(issues) == 2


def test_reduction_is_bounded_and_small_models_do_not_move(tmp_path):
    original = sample() + np.float32(2300000)
    np.testing.assert_array_equal(tm.compact([original], 20), original)
    sphere = trimesh.creation.icosphere(subdivisions=4)
    compact = tm.compact(np.array_split(sphere.triangles, 7), 700)
    assert 0 < len(compact) <= 700
    assert np.isfinite(compact).all() and (np.ptp(compact.reshape(-1, 3), axis=0) > 1.7).all()
    p = tmp_path / "poster.png"
    p.write_bytes(b"image")
    tm.write_turntable(p, compact)
    current = tm.current_turntable(p)
    assert gzip.decompress(current.read_bytes()) == compact.astype("<f4").tobytes()
    stamp = p.stat().st_mtime_ns + 2_000_000_000
    os.utime(p, ns=(stamp, stamp))
    assert not tm.current_turntable(p)
    with pytest.raises(ValueError):
        tm.write_turntable(p, [[[np.inf, 0, 1]] * 3])


def test_repeated_triangles_around_zero_retain_both_sides():
    triangle = np.array([[-1, -1, 0], [1, -1, 0], [0, 1, 0]], dtype="f")
    repeated = np.repeat(triangle[None, :, :], 1000, axis=0)
    # Opposite sides of the coordinate origin stay distinct at every grid scale.
    points = tm.compact([np.concatenate((repeated - [0, 0, 1], repeated + [0, 0, 1]))], 20)
    assert len(points) == 2
    assert np.ptp(points[:, :, 2]) == 2


@pytest.mark.parametrize("ext", [".lys", ".lyt", ".pwscene"])
def test_embedded_mesh_streams_are_numeric_and_bounded(tmp_path, ext):
    p = tmp_path / ("scene" + ext)
    indices = np.arange(6, dtype="<u4")
    vertices = sample().ravel()
    if ext == ".pwscene":
        record = (
            struct.pack("<4I", 1, 3, 1, len(vertices))
            + vertices.tobytes()
            + struct.pack("<I", 6)
            + indices.tobytes()
        )
        with zipfile.ZipFile(p, "w") as archive:
            archive.writestr("Data/1.vf", record)
        args = ()
    else:
        record = (
            struct.pack("<5I", 2, 12, len(indices), len(vertices), 0) + indices.tobytes() + vertices.tobytes()
        )
        p.write_bytes(b"header" + record)
        args = ({"mangoFiles": {"mesh.bin": {"offset": 0, "size": len(record)}}}, 6)
    points = tm.compact(src.scene(p, *args), 100)
    assert points.shape == (2, 3, 3)
    np.testing.assert_allclose(np.ptp(points.reshape(-1, 3), axis=0), [1, 1, 1])
    with pytest.raises(ValueError):
        list(src.indexed(vertices, [0, 1, 99]))


def test_obj_relative_indices_ignore_materials(tmp_path):
    p = tmp_path / "mesh.obj"
    p.write_bytes(b"mtllib missing.mtl\nv 1 0 0\nv 1 1 0\nv 0 1 0\nv 0 0 0\nf -4/1 -3/2 -2/3 -1/4\n")
    assert tm.compact(src.obj(p), 10).shape == (2, 3, 3)
    p.write_text("v 1 2 3\nf 0 1 2\n")
    with pytest.raises(ValueError):
        list(src.obj(p))


def test_3mf_transform_and_nested_component_limit(tmp_path):
    p = tmp_path / "model.3mf"

    def save(components):
        with zipfile.ZipFile(p, "w") as a:
            a.writestr(
                "3D/3dmodel.model",
                '<model><resources><object id="1"><mesh><vertices>'
                '<vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/>'
                '</vertices><triangles><triangle v1="0" v2="1" v3="2"/></triangles></mesh></object>'
                '<object id="2"><components>' + components + "</components></object></resources>"
                '<build><item objectid="2" transform="1 0 0 0 1 0 0 0 1 11 2 0"/></build></model>',
            )

    save('<component objectid="1"/>')
    np.testing.assert_allclose(tm.compact(src.project(p), 10), sample()[:1] + [11, 2, 0])
    save('<component objectid="2"/>')
    with pytest.raises(ValueError):
        list(src.project(p))

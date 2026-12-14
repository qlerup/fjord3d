"""Solid geometry, clearances and multi-part assembly invariants."""
import math

import numpy as np
import pytest
import trimesh

import slice_cut as cutter
import slice_geometry as geometry


def box():
    return trimesh.creation.box(extents=[24, 18, 8])


def options(**kwargs):
    return dict(dict(mode="plug", axis="z", offset=4, pins=[[-4, 0], [4, 0]],
                     diameter=3, clearance=.15, depth=2, extra=.2), **kwargs)


@pytest.mark.parametrize("axis,offset", [("x", 5), ("y", 10), ("z", 3)])
def test_plane_splits_and_caps_transformed_geometry(axis, offset):
    parts = cutter.cut(box(), dict(axis=axis, offset=offset, rotation=dict(z=90),
                                  geometry=dict(sx=-150, x=26), flat=True))
    assert set(parts) == {"a", "b"}
    assert all(m.is_volume and np.isclose(m.bounds[0, 2], 0) for m in parts.values())
    assert np.isclose(sum(m.volume for m in parts.values()), 24*18*8*1.5)
    assert np.isclose(parts["a"].extents[2], offset)
    assert np.isclose(parts["b"].extents[2], dict(x=18,y=36,z=8)[axis]-offset)


@pytest.mark.parametrize("shape", ["round", "hex", "square"])
@pytest.mark.parametrize("side", ["a", "b"])
def test_plug_socket_fit(shape, side):
    parts = cutter.cut(box(), options(shape=shape, side=side))
    assert all(m.is_volume for m in parts.values())
    area = dict(round=32*math.sin(math.pi/32), hex=2*math.sqrt(3), square=4)[shape]
    assert np.isclose(parts[side].volume, 24*18*4 + 2*2*area*1.5**2)
    socket = parts["a" if side=="b" else "b"]
    assert np.isclose(socket.volume, 24*18*4 - 2*2.2*area*1.65**2)


def test_dowel_is_reusable_and_separate():
    parts = cutter.cut(box(), options(mode="dowel"))
    assert parts.keys() == {"a", "b", "pins"}
    assert np.isclose(parts["a"].volume, parts["b"].volume)
    assert parts["a"].volume < 24*18*4
    np.testing.assert_allclose(parts["pins"].extents, (3,3,4))
    assert all(m.is_volume for m in parts.values())


@pytest.mark.parametrize("invalid", [
    {"offset": 0}, {"offset": float("nan")}, {"offset": 8}, {"axis": "w"}, {"mode": "bad"},
    {"pins": []}, {"pins": [[0,0]]*25}, {"pins": [[0,0],[1,1]]}, {"pins": [[12,0]]},
    {"depth": 3.9}, {"clearance": -1}, {"diameter": True}, {"extra": 7}, {"geometry": {"sx": 0}},
])
def test_reject_unsafe_cut(invalid):
    with pytest.raises(cutter.CutError):
        cutter.cut(box(), options(**invalid))


def test_void_and_thin_wall():
    sphere = trimesh.creation.icosphere(radius=10)
    with pytest.raises(cutter.CutError, match="uden for"):
        cutter.cut(sphere, options(offset=10,pins=[[7,0]],depth=6))
    ring = trimesh.creation.annulus(r_min=4,r_max=12,height=8)
    with pytest.raises(cutter.CutError, match="uden for"):
        cutter.cut(ring, options(pins=[[0,0]]))
    assert cutter.cut(ring, options(pins=[[8,0]],keep="a"))["a"].is_volume


def test_combine_parts_keeps_positions_and_rejects_overlap(tmp_path):
    a=box()
    geometry.arrange(a,geometry.transform({"x":-25}),(0,0,0),(100,80))
    path=tmp_path/"test.stl"
    box().export(path)
    parts=[dict(path=str(path),source_plate=1,geometry=geometry.transform({"x":25}),rotation=[0,0,90])]
    combined=geometry.combine_parts(a,parts,(100,80))
    np.testing.assert_allclose(combined.bounds,[[13,28,0],[84,52,8]])
    assert np.isclose(combined.volume,2*a.volume)
    parts[0]["geometry"]["x"]=-22
    with pytest.raises(ValueError,match="overlapper"):
        geometry.combine_parts(a,parts,(100,80))

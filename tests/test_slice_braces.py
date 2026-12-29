import numpy as np
import pytest
import trimesh

import slice_braces as braces
import slice_paint as paint


def cylinder():
    return trimesh.creation.revolve(
        [(0, 0), (5, 0), (5, 80), (5, 88), (5, 120), (0, 120)], sections=64
    ).apply_translation([100, 100, 0])


def stroke(mesh, gap):
    faces = {
        str(i): 5
        for i, v in enumerate(mesh.face_normals)
        if abs(v[0]) > 0.85 and 80 < mesh.triangles_center[i, 2] < 88
    }
    return dict(type="normal(manual)", faces=faces, brace_gap=gap)


@pytest.mark.parametrize("gap", [0.1, 0.15, 0.3, 0.5])
def test_curved_shoes_follow_stroke_and_have_independent_roots(gap):
    mesh = cylinder()
    out = braces.add(mesh, [stroke(mesh, gap)], [200, 200])
    assert np.allclose(out.triangles[: len(mesh.faces)], mesh.triangles)
    body = braces._solid(mesh)
    guides = out.submesh([np.arange(len(mesh.faces), len(out.faces))], append=True)
    assert guides.is_volume
    assert sum(c.volume > 0 for c in guides.split()) == 2
    solid = braces._solid(guides)
    assert gap - 0.001 <= solid.min_gap(body, 1) < gap + 0.025
    assert solid.slice(1).area() > solid.slice(65).area() > 0
    assert solid.slice(89).is_empty()
    for side in (-1, 1):
        for angle in (-0.35, 0, 0.35):
            origin = np.array([100.0, 100.0, 84.0])
            direction = np.array([side * np.cos(angle), np.sin(angle), 0])
            hit = solid.ray_cast(origin, origin + direction * 10)[0]
            assert abs(hit.distance * 10 - 5 - gap) < 0.025


def test_stabilizer_placement_and_unsupported_faces():
    mesh = cylinder()
    layer = stroke(mesh, 0.15)
    with pytest.raises(ValueError, match="ud over"):
        braces.add(mesh, [layer], [110, 200])
    top = np.argmax(mesh.face_normals[:, 2])
    with pytest.raises(ValueError, match="lodret"):
        braces.add(mesh, [dict(layer, faces={str(top): 5})], [200, 200])
    assert braces.add(mesh, [dict(layer, faces={"2": 3})], None) is mesh


def test_subdivision_mapping():
    points = np.array([[0.0, 0.0, 0.0], [8.0, 0.0, 0.0], [0.0, 0.0, 8.0]])
    (selected,) = braces._triangles("2C4843", points)
    assert np.allclose(selected, [[0, 0, 0], [4, 0, 0], [0, 0, 4]])
    mirrored = paint.convert("2C4843", 5, mirror=True)
    (other,) = braces._triangles(mirrored, points[::-1])
    # The reflected corner may start on a different vertex.
    assert any(np.allclose(np.roll(other[::-1], k, axis=0), selected) for k in range(3))


def test_two_objects_retain_face_order_and_material_paint():
    one = cylinder()
    two = cylinder().apply_translation([70, 0, 0])
    mesh = trimesh.util.concatenate([one, two])
    size = len(one.faces)
    mesh.metadata.update(part_counts=[size, size], mirrored_ranges=[(size, size * 2)])
    out = braces.add(mesh, [stroke(one, 0.2), stroke(two, 0.25)], [220, 220])
    offset, last = out.metadata["part_counts"]
    assert last > size and offset > size
    assert np.allclose(out.triangles[offset : offset + size], two.triangles)
    colors = paint.merge(out, [{"1": 2}, {"2": "84443"}], 2)
    assert colors == {1: 2, offset + 2: paint.convert("84443", 2, mirror=True)}


def test_trunk_cannot_pass_through_another_object():
    one = cylinder()
    two = trimesh.creation.box([8, 8, 16]).apply_translation([119, 100, 8])
    mesh = trimesh.util.concatenate([one, two])
    mesh.metadata["part_counts"] = [len(one.faces), len(two.faces)]
    with pytest.raises(ValueError, match="fri plads"):
        braces.add(mesh, [stroke(one, 0.15), dict(type="normal(manual)", faces={})], [220, 220])

"""Generate removable, bed-rooted guides from the editor's stabilizer paint."""

import math

import manifold3d as md
import numpy as np
import trimesh

import slice_paint

M = md.Manifold
BLOCKED = "Der er ikke fri plads til stabilisering. Mal et mindre felt med fri vej til pladen."
SIDE = "Mal stabilisering på en lodret eller næsten lodret side af modellen."


def _triangles(value, triangle):
    """Match the editor's split order, including imported two- and three-child nodes."""
    if type(value) is int:
        if value == 5:
            yield triangle
        return
    digits = iter(int(c, 16) for c in reversed(value))

    def visit(t):
        node = next(digits)
        count = node & 3
        if not count:
            if node == 12 and next(digits) == 2:
                yield t
            return
        a, b, c = np.roll(t, -(node >> 2), axis=0)
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        if count == 1:
            children = [(a, b, bc), (bc, c, a)]
        elif count == 2:
            children = [(a, ab, ca), (ab, b, ca), (b, c, ca)]
        else:
            children = [(a, ab, ca), (ab, b, bc), (bc, c, ca), (ab, bc, ca)]
        for child in reversed(children):
            yield from visit(np.asarray(child))

    yield from visit(triangle)


def _patches(tris):
    # Connected patches on opposing sides need independent roots. Split broad
    # curved strokes into quadrants so the projection never folds back.
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    length = np.linalg.norm(normals, axis=1)
    if np.any(length < 1e-10) or np.any(abs(normals[:, 2]) > 0.45 * length):
        raise ValueError(SIDE)
    parents = list(range(len(tris)))

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    seen = {}
    for i, points in enumerate(np.rint(tris * 10000).astype(np.int64)):
        n = normals[i]
        sector = round(math.atan2(n[1], n[0]) * 2 / math.pi) % 4
        for xyz in points:
            other = seen.setdefault((sector, *xyz), i)
            parents[root(other)] = root(i)
    groups = {}
    for i in range(len(tris)):
        groups.setdefault(root(i), []).append(i)
    for indices in groups.values():
        direction = normals[indices, :2].sum(axis=0)
        yield tris[indices], direction / np.linalg.norm(direction)


def _solid(mesh):
    data = md.Mesh64(np.array(mesh.vertices, dtype=float), np.array(mesh.faces, dtype=np.uint64))
    data.merge()
    body = M(data)
    if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
        raise ValueError("Reparér åbne kanter og flader i modellen før stabilisering.")
    return body


def _guide(body, patch, normal, gap):
    # Local X points outwards. Preserve the stroke silhouette in the tangent
    # plane and carve its inner surface against the actual curved solid.
    x, y = normal
    axes = np.array([[x, -y, 0], [y, x, 0], [0, 0, 1]])
    local = patch @ axes
    low, high = local.min(axis=(0, 1)), local.max(axis=(0, 1))
    width, height = (high - low)[1:]
    if width < 0.7 or height < 0.6 or high[2] < 4:
        raise ValueError("Mal et større felt højere oppe på siden til stabilisering.")
    if width > 50 or high[0] - low[0] > 15:
        raise ValueError("Mal flere mindre felter til stabilisering i stedet for ét stort felt.")
    centre = (low[1] + high[1]) / 2
    back = high[0] + gap + 2.2
    # Merge sub-pixel cracks at unequal subdivision depths before extrusion.
    outline = md.CrossSection(list(local[:, :, 1:]), md.FillRule.NonZero)
    outline = outline.offset(0.06).offset(-0.06).simplify(0.025)
    pad = outline.extrude(back - low[0] + 0.1).transform(
        [[0, 0, 1, low[0] - 0.1], [1, 0, 0, 0], [0, 1, 0, 0]]
    )
    # A short sloping transition carries the shoe, tapering into a hollow
    # trunk. Widen the foot with height and lean away from the workpiece.
    radius = min(16, 2.6 + high[2] * 0.044)
    tip = 2.0
    shoulder = max(
        min(high[2] - 0.5, (radius + 1.0) / 0.28), low[2] - max(width * 0.65, 5.0 + high[0] - low[0])
    )
    top = high[2] - 0.1
    stem = back + tip - 0.85
    lean = max(radius + 0.5, min(shoulder * 0.28, radius + 4.0))
    foot = stem + lean
    trunk = M.cylinder(shoulder, radius, tip, 32)
    if shoulder > 8:
        trunk -= M.cylinder(shoulder - 2, radius - 1.4, 0.55, 32).translate((0, 0, 0.8))
    trunk = trunk.transform([[1, 0, -lean / shoulder, foot], [0, 1, 0, centre], [0, 0, 1, 0]])
    base = M.cylinder(0.65, radius + 2, radius + 1.6, 40).translate((foot, centre, 0))
    join = min(shoulder - 0.2, max(0.0, low[2] - width * 0.65 - 4))
    neck = M.cylinder(top - join, tip, tip, 24).translate((stem, centre, join))
    # Keep the backing behind the contact face. Only the painted silhouette
    # reaches the requested clearance, even for an irregular brush stroke.
    backing = M.cube((1.5, width, height)).translate((back - 1.2, low[1], low[2]))
    rib = M.batch_hull([neck, backing])
    to_world = np.column_stack((axes, np.zeros(3)))
    frame = (base + trunk + rib).transform(to_world)
    if frame.min_gap(body, gap + 0.01) < gap - 0.0001 or (frame ^ body).volume() > 1e-6:
        raise ValueError(BLOCKED)
    pad = pad.transform(to_world)
    # Limit the expensive offset to the neighbourhood of this shoe.
    bounds = np.array(pad.bounding_box()).reshape(2, 3)
    crop = M.cube(bounds[1] - bounds[0] + 2).translate(bounds[0] - 1)
    near = (body ^ crop).simplify(0.0001)
    if near.is_empty() or near.num_tri() > 6000:
        raise ValueError("Overfladen er for kompleks. Mal et mindre felt til stabilisering.")
    # Circumscribed XY polygon guarantees the minimum radial clearance.
    r = (gap + 0.0002) / math.cos(math.pi / 16)
    tool = M.cylinder(2 * gap, r, r, 16).translate((0, 0, -gap))
    pad -= near.minkowski_sum(tool)
    guide = frame + pad
    clearance = guide.min_gap(body, gap + 0.08)
    if (
        guide.status() != md.Error.NoError
        or sum(p.volume() > 0 for p in guide.decompose()) != 1
        or not gap - 0.001 <= clearance <= gap + 0.06
        or (guide ^ body).volume() > 1e-6
    ):
        raise ValueError(BLOCKED)
    return guide


def add(mesh, layers, bed):
    """Append guides to their owning objects, preserving all original paint indices."""
    if not any(v == 5 or isinstance(v, str) and "2C" in v for s in layers for v in s["faces"].values()):
        return mesh
    marks = slice_paint.merge(mesh, [s["faces"] for s in layers], 5)
    sizes = mesh.metadata.get("part_counts", [len(mesh.faces)])
    body = _solid(mesh)
    parts, mirrored, guides = [], [], []
    start = extra = count = 0
    for size, layer in zip(sizes, layers):
        stop = start + size
        part = mesh.submesh([np.arange(start, stop)], append=True, repair=False)
        for a, b in mesh.metadata.get("mirrored_ranges", []):
            if start <= a < stop:
                mirrored.append((a + extra, b + extra))
        triangles = []
        for key in layer["faces"]:
            i = start + int(key)
            for t in _triangles(marks[i], mesh.vertices[mesh.faces[i]]):
                triangles.append(t)
                if len(triangles) > 120000:
                    raise ValueError("Mal færre felter til stabilisering.")
        if triangles:
            roots = []
            for patch, normal in _patches(np.array(triangles)):
                count += 1
                if count > 32:
                    raise ValueError("Brug højst 32 stabiliseringsfelter pr. plade.")
                roots.append(_guide(body, patch, normal, layer.get("brace_gap", 0.15)))
            union = M.batch_boolean(roots, md.OpType.Add)
            if union.status() != md.Error.NoError or union.is_empty():
                raise ValueError(BLOCKED)
            if any(union.min_gap(g, 0.5) < 0.45 or (union ^ g).volume() > 0 for g in guides):
                raise ValueError("Flyt modellerne længere fra hinanden for at give plads til stabilisering.")
            guides.append(union)
            data = union.to_mesh64()
            brace = trimesh.Trimesh(data.vert_properties[:, :3], data.tri_verts, process=False)
            if bed is not None and (np.any(brace.bounds[0, :2] < 0) or np.any(brace.bounds[1, :2] > bed)):
                raise ValueError("Stabiliseringen går ud over pladen. Flyt modellen længere ind.")
            part = trimesh.util.concatenate([part, brace])
            extra += len(brace.faces)
            if extra > 500000:
                raise ValueError("Stabiliseringen er for detaljeret. Mal færre felter.")
        parts.append(part)
        start = stop
    result = trimesh.util.concatenate(parts)
    result.metadata.update(
        part_counts=[len(p.faces) for p in parts],
        part_bounds=[p.bounds for p in parts],
        mirrored_ranges=mirrored,
    )
    return result

"""Out-of-core cuts in print coordinates. No decimation of the source surface.

Split triangle streams, including their common cap, before constructing a
Manifold. A branch occupies disk only until both children have been written.
The leaves use the same connector, label, motion and packing code as small
models. Only their indexed geometry is paged in on demand.
"""

import math
from collections import defaultdict
from pathlib import Path

import manifold3d as md
import numpy as np
import trimesh

import slice_geometry as geometry
import slice_partition as sp
import slice_stl
from slice_connectors import CutError, bounds, horizontal, number

BLOCK = 32768
MAX_STAGED_FACES = geometry.MAX_STL_BYTES // 50
STAGE_AT = 150_000
MAX_LEAF = 470_000
MAX_SECTION = 160_000
DISK_ERROR = "Ikke nok midlertidig diskplads til opdelingen. Frigør plads eller vælg en mindre fil."
OPEN = "Modellen har åbne kanter eller fejl i overfladen. Reparér modellen før opdeling."


def _loops(edges):
    """Follow oriented segments, splitting any cycles sharing a corner."""
    points, inverse = np.unique(edges.reshape(-1, edges.shape[-1]), axis=0, return_inverse=True)
    links = defaultdict(list)
    for i, j in inverse.reshape(-1, 2).tolist():
        if i != j:
            links[i].append(j)
    while links:
        start = next(iter(links))
        path, seen = [], {}
        i = start
        while True:
            if i in seen:
                pos = seen[i]
                loop = path[pos:]
                if len(loop) >= 3:
                    yield points[loop]
                for k in loop:
                    del seen[k]
                del path[pos:]
                if not path:
                    break
            if i not in links:
                raise CutError(OPEN)
            seen[i] = len(path)
            path.append(i)
            j = links[i].pop()
            if not links[i]:
                del links[i]
            i = j


def _bisect(tri, axis, level, left, right):
    """Clip both sides in one pass, computing each crossing low to high.

    The same edge may be encountered in reverse order many blocks later.
    Its new endpoint must be bit-identical for welding and cap construction.
    """
    coords = tri[:, :, axis]
    below = coords < level
    above = coords > level
    lo = below.any(1)
    hi = above.any(1)
    flat = ~lo & ~hi
    if flat.any():
        a, b, c = tri[flat].transpose(1, 0, 2)
        lo[flat] = np.cross(b - a, c - a)[:, axis] > 0
        hi[flat] = ~lo[flat]
    lower = tri[~hi]
    left.add(lower)
    right.add(tri[~lo])
    # Existing edges on the plane contribute the reversed lower outline.
    on = lower[:, :, axis] == level
    for i in range(3):
        mask = on[:, i] & on[:, i - 1]
        if mask.any():
            yield lower[mask][:, [i, i - 1]]
    both = lo & hi
    if not both.any():
        return
    for single, a_out, b_out in ((below, left, right), (~below, right, left)):
        mask = both & (single.sum(1) == 1)
        if not mask.any():
            continue
        corners = tri[mask]
        i = single[mask].argmax(1)
        rows = np.arange(len(i))
        a, b, c = (corners[rows, (i + k) % 3] for k in range(3))

        def intersect(x, y, reverse=a_out is right):
            if reverse:
                x, y = y, x
            t = (level - x[:, axis]) / (y[:, axis] - x[:, axis])
            point = x + t[:, None] * (y - x)
            equal = y[:, axis] == level
            point[equal] = y[equal]
            point[:, axis] = level
            return point

        p, q = intersect(a, b), intersect(a, c)
        a_out.add(np.stack((a, p, q), 1))
        for face in (np.stack((p, b, c), 1), np.stack((p, c, q), 1)):
            keep = np.any(face[:, 0] != face[:, 1], 1) & np.any(face[:, 1] != face[:, 2], 1)
            keep &= np.any(face[:, 2] != face[:, 0], 1)
            b_out.add(face[keep])
        yield np.stack((q, p) if a_out is left else (p, q), 1)


def _cap(edges, axis, level):
    # A cyclic basis keeps the positive normal on the lower half, even on Y.
    uv = [(axis + 1) % 3, (axis + 2) % 3]
    loops = list(_loops(np.concatenate(edges)[:, :, uv]))
    if not loops:
        return None
    faces = md.triangulate(loops, epsilon=1e-10, allow_convex=False)
    points = np.empty((sum(map(len, loops)), 3))
    points[:, uv] = np.concatenate(loops)
    points[:, axis] = level
    return points[faces]


class Stream:
    def __init__(self, path):
        self.path = path
        self.low = np.full(3, np.inf)
        self.high = -self.low
        self.count = 0

    def __enter__(self):
        self.file = self.path.open("xb")
        return self

    def __exit__(self, *exc):
        self.file.close()

    def add(self, tri):
        if not len(tri):
            return
        tri = np.ascontiguousarray(tri, dtype="d")
        self.count += len(tri)
        self.low = np.minimum(self.low, tri.reshape(-1, 3).min(0))
        self.high = np.maximum(self.high, tri.reshape(-1, 3).max(0))
        self.file.write(memoryview(tri))

    def blocks(self):
        with self.path.open("rb") as stream:
            while len(block := np.fromfile(stream, dtype="d", count=9 * BLOCK)):
                yield block.reshape(-1, 3, 3)

    def split(self, axis, level, left, right):
        edges = []
        n = 0
        with left, right:
            for block in self.blocks():
                for segment in _bisect(block, axis, level, left, right):
                    n += len(segment)
                    if n > MAX_SECTION:
                        raise CutError(
                            "Snitfladen er for kompleks. Rotér modellen eller justér delstørrelsen."
                        )
                    edges.append(segment)
            if edges:
                cap = _cap(edges, axis, level)
                if cap is not None:
                    left.add(cap)
                    right.add(cap[:, ::-1])
        if not left.count or not right.count:
            raise CutError("Snittet gav en tom del. Justér delstørrelsen.")
        self.path.unlink()


def _solid(v, f):
    return md.Manifold(md.Mesh64(np.ascontiguousarray(v, dtype="d"), np.ascontiguousarray(f, dtype="u8")))


def _indexed(stream):
    points = np.fromfile(stream.path, dtype="d").reshape(-1, 3)
    points[points == 0] = 0
    _, take, idx = np.unique(points.view("V24").ravel(), return_index=True, return_inverse=True)
    vertices = points[take]
    del points
    faces = idx.reshape(-1, 3).astype("u8")
    faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 2] != faces[:, 0])]
    solid = _solid(vertices, faces)
    if solid.status() != md.Error.NoError or solid.is_empty() or solid.volume() <= 0:
        raise CutError(OPEN)
    return solid


def _source(source, options, report):
    rotation = options.get("rotation", {})
    if not isinstance(rotation, dict):
        raise CutError("Ugyldig rotation.")
    angles = [number(rotation.get(k, 0), -180, 180, "Rotation") for k in "xyz"]
    params = geometry.transform(options.get("geometry", {}))
    if source.suffix.lower() == ".3mf":
        mesh = geometry.project_mesh(
            source,
            plate=options.get("source_plate", 1),
            source_model=options.get("source_model"),
            compact=True,
        )
        params["x"] = params["y"] = 0
        geometry.arrange(mesh, params, angles, None)
        v, f = np.asarray(mesh.vertices), np.asarray(mesh.faces)
        for i in range(0, len(f), BLOCK):
            yield v[f[i : i + BLOCK]]
        return
    if params.get("edits"):
        raise CutError("3MF-delene passer ikke med den valgte model.")
    basis = np.diag([params[k] / 100 for k in ("sx", "sy", "sz")])
    for angle, axis in zip(angles, np.eye(3), strict=True):
        basis = trimesh.transformations.rotation_matrix(math.radians(angle), axis)[:3, :3] @ basis
    flip = np.linalg.det(basis) < 0
    for block in slice_stl.triangles(source, MAX_STAGED_FACES):
        yield np.einsum("...j,ij->...i", block[:, ::-1] if flip else block, basis)


class _Plane:
    """Retain small 2D sections, never the rotated solids of all the parts."""

    def __init__(self, part, axes):
        self.part, self.axes = part, axes
        self.cache = {}

    def bounding_box(self):
        axis, u, v = self.axes
        return np.r_[self.part.low[[u, v, axis]], self.part.high[[u, v, axis]]]

    def slice(self, z):
        if z not in self.cache:
            self.cache[z] = horizontal(self.part.solid, self.axes).slice(z)
        return self.cache[z]


class DiskPiece(sp.Piece):
    def __init__(self, job, path, solid):
        self.job = job
        self.path = path
        self.low, self.high = bounds(solid)
        self.top = self.high.copy()
        self.box = abs(float(np.prod(self.high - self.low)) - solid.volume()) < 1e-8
        self.tools, self.reserved, self.marks, self.sections = [], [], [], {}
        mesh = solid.to_mesh64()
        v, f = mesh.vert_properties[:, :3], mesh.tri_verts
        np.savez(path, vertices=v, faces=f)
        # A compact bounds index lets most interior probes avoid rebuilding
        # the complete neighbouring solid for each attempted peg or digit.
        boxes = np.empty((2, 3, len(f)))
        for start in range(0, len(f), BLOCK):
            tri = v[f[start : start + BLOCK]]
            boxes[0, :, start : start + BLOCK] = tri.min(1).T
            boxes[1, :, start : start + BLOCK] = tri.max(1).T
        np.save(self.path.with_suffix(".npy"), boxes)

    def encloses(self, probe, axes, side):
        # If no boundary triangle can possibly enter the open box, membership
        # is constant inside it. Test a point on the already computed section
        # just behind the mating plane. Otherwise use the full 3D difference.
        low, high = bounds(probe)
        axis, u, v = axes
        boxes = np.load(self.path.with_suffix(".npy"), mmap_mode="r")
        candidate = (boxes[0, axis] < high[axis]) & (boxes[1, axis] > low[axis])
        for k in (u, v):
            candidate &= (boxes[0, k] < high[k]) & (boxes[1, k] > low[k])
        if candidate.any():
            return super().encloses(probe, axes, side)
        z = high[axis] - 0.0001 if side == "a" else low[axis] + 0.0001
        center = (low[[u, v]] + high[[u, v]]) / 2
        test = md.CrossSection.square((0.01, 0.01), center=True).translate(center)
        return (test - self.aligned(axes).slice(z)).is_empty()

    @property
    def solid(self):
        return self.job.load(self.path)

    def aligned(self, axes):
        if axes not in self.sections:
            self.sections[axes] = _Plane(self, axes)
        return self.sections[axes]


class Staged:
    def __init__(self, source, options, directory, report):
        self.directory = Path(directory)
        self.report = report
        self.loaded = self.current = None
        self.islands = []
        self.root = Stream(self.directory / "1.bin")
        report(2, "Indlæser modellen i blokke")
        volume = 0
        with self.root as root:
            for block in _source(source, options, report):
                if not np.isfinite(block).all() or np.max(np.abs(block)) > 1e6:
                    raise CutError("Kontrollér modellens skalering og dimensioner.")
                root.add(block)
                a, b, c = block.transpose(1, 0, 2)
                volume += np.einsum("ij,ij->", a, np.cross(b, c)) / 6
        if not root.count or np.any(root.high - root.low < 0.001):
            raise CutError("Modellen har ugyldige dimensioner.")
        self.origin = root.low
        self.volume = volume
        self.finished = 0
        report(10, "Planlægger snit")

    def load(self, path):
        if self.current != path:
            self.loaded = None
            self.current = None
            with np.load(path) as data:
                solid = _solid(data["vertices"], data["faces"])
            if solid.status() != md.Error.NoError:
                raise CutError(OPEN)
            self.loaded, self.current = solid, path
        return self.loaded

    def partition(self, limit):
        root = self.root
        pieces, nodes, contacts = [], [], []
        counts = np.maximum(1, np.ceil((root.high - root.low - sp.EPS) / limit).astype(int))
        if max(counts) > sp.MAX_PIECES or abs(self.volume) > sp.MAX_PIECES * float(np.prod(limit)) + sp.EPS:
            raise CutError(f"Modellen kræver flere end {sp.MAX_PIECES} dele. Øg målene.")
        grid = [
            np.linspace(l, h, count + 1)[1:-1]
            for l, h, count in zip(root.low, root.high, counts, strict=True)
        ]
        if self.volume < 0:
            raise CutError("Modellens overflade vender indad. Reparér modellen før opdeling.")

        def visit(stream, path):
            first = len(pieces)
            if first >= sp.MAX_PIECES or path.bit_length() > 25:
                raise CutError(f"For mange dele. Øg målene, så der højst dannes {sp.MAX_PIECES} dele.")
            here = len(nodes)
            nodes.append(None)
            span = stream.high - stream.low
            n = np.maximum(1, np.ceil((span - sp.EPS) / limit).astype(int))
            if max(n) > 1:
                axis, level = sp._balanced(stream, limit, n, grid)
            elif stream.count > MAX_LEAF and (path != 1 or max(counts) > 1):
                # Detail may be concentrated in a small area. This is a real
                # seam and therefore appears in both preview and assembly.
                axis = int(span.argmax())
                level = (stream.low[axis] + stream.high[axis]) / 2
            else:
                if path == 1:
                    raise CutError(
                        "Modellen passer allerede inden for målene. Vælg mindre mål for at opdele den."
                    )
                self.report(
                    10 + min(28, int(28 * self.finished / root.count)),
                    f"Kontrollerer del {first + 1}",
                )
                solid = _indexed(stream)
                gap = None
                if sum(s.volume() > 1e-3 for s in solid.decompose()) > 1:
                    try:
                        gap = sp._empty_gap(sp.Piece(solid))
                    except CutError:
                        self.islands.append(first + 1)
                if gap is None:
                    self.finished += stream.count
                    pieces.append(DiskPiece(self, self.directory / f"part{first}.npz", solid))
                    stream.path.unlink()
                    nodes[here] = [-1, first, 0, 0]
                    return here
                axis, level = gap
                del solid
            left = Stream(self.directory / f"{2 * path}.bin")
            right = Stream(self.directory / f"{2 * path + 1}.bin")
            stream.split(axis, level, left, right)
            lower = visit(left, path * 2)
            mid = len(pieces)
            upper = visit(right, path * 2 + 1)
            nodes[here] = [
                axis,
                round(float(level - self.origin[axis]), 6),
                lower,
                upper,
            ]
            sp.contacts_at(pieces, contacts, first, mid, axis, level)
            return here

        visit(root, 1)
        return pieces, nodes, contacts

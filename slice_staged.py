"""Out-of-core cuts in print coordinates. No decimation of the source surface.

Split triangle streams, including their common cap, before constructing a
Manifold. A bounded set of parent streams is kept for local retries.
The leaves use the same connector, label, motion and packing code as small
models. Only their indexed geometry is paged in on demand.
"""

import math
import tempfile
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from pathlib import Path

import manifold3d as md
import numpy as np
import trimesh

import slice_geometry as geometry
import slice_partition as sp
import slice_planner as planner
import slice_stl
from slice_connectors import CutError, bounds, horizontal, number
from slice_planes import Incline, cut_node, normal

BLOCK = 32768
MAX_STAGED_FACES = geometry.MAX_STL_BYTES // 50
STAGE_AT = 150_000
MAX_LEAF = 470_000
MAX_SECTION = 160_000
RETRY_BYTES = 100 * 1024**2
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

    def project(p):
        if isinstance(axis, Incline):
            return np.einsum("...j,j->...", p, axis.normal)
        return p[..., axis]

    coords = project(tri)
    below = coords < level
    above = coords > level
    lo = below.any(1)
    hi = above.any(1)
    flat = ~lo & ~hi
    if flat.any():
        a, b, c = tri[flat].transpose(1, 0, 2)
        lo[flat] = project(np.cross(b - a, c - a)) > 0
        hi[flat] = ~lo[flat]
    lower = tri[~hi]
    left.add(lower)
    right.add(tri[~lo])
    # Existing edges on the plane contribute the reversed lower outline.
    on = coords[~hi] == level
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
            sx, sy = project(x), project(y)
            t = (level - sx) / (sy - sx)
            point = x + t[:, None] * (y - x)
            equal = sy == level
            point[equal] = y[equal]
            if not isinstance(axis, Incline):
                point[:, axis] = level
            return point

        p, q = intersect(a, b), intersect(a, c)
        a_out.add(np.stack((a, p, q), 1))
        for face in (np.stack((p, b, c), 1), np.stack((p, c, q), 1)):
            keep = np.any(face[:, 0] != face[:, 1], 1) & np.any(face[:, 1] != face[:, 2], 1)
            keep &= np.any(face[:, 2] != face[:, 0], 1)
            b_out.add(face[keep])
        yield np.stack((q, p) if a_out is left else (p, q), 1)


def _survives_rounding(cap, children):
    """Preview both STL origins before moving a seam towards fine detail.

    A shallow pocket can disappear at the cost of a long, almost flat
    triangle. Keep looking if any triangle collapses at print precision.
    """
    for child in children:
        offset = (child.low + child.high) / 2
        offset[2] = child.low[2]
        for start in range(0, len(cap), BLOCK):
            local = (cap[start : start + BLOCK] - offset).astype("f").astype("d")
            a, b, c = local.transpose(1, 0, 2)
            if not np.any(np.cross(b - a, c - a), axis=1).all():
                return False
    return True


def _boundary_edges(blocks):
    """Cancel exact opposite edges inside a coplanar patch.

    An existing flat face on the cut can contribute three edges per
    triangle. Only its perimeter belongs to the new cross-section. Match
    across triangle blocks, preserving the order and winding of the rim.
    Never merge nearby points or cancel ambiguous non-manifold groups.
    """
    edges = np.concatenate(blocks)
    _, points = np.unique(edges.reshape(-1, 3), axis=0, return_inverse=True)
    ends = points.reshape(-1, 2)
    _, index, count = np.unique(np.sort(ends, axis=1), axis=0, return_inverse=True, return_counts=True)
    index = index.ravel()
    a, b = ends.T
    balance = np.bincount(index, weights=np.sign(a - b))
    internal = (count == 2) & (balance == 0)
    return edges[(a != b) & ~internal[index]]


def _cap(edges, axis, level):
    if isinstance(axis, Incline):
        # Triangulate in the plane, then reuse the existing XYZ endpoints
        # verbatim. Round-tripping through a rotation would break edge welds.
        contours = list(_loops(np.concatenate(edges)))
        if not contours:
            return None, planner.Rim()
        flat = [loop @ axis.basis[:, :2] for loop in contours]
        faces = md.triangulate(flat, epsilon=1e-10, allow_convex=False)
        return np.concatenate(contours)[faces], planner.Rim.measure(flat)
    # A cyclic basis keeps the positive normal on the lower half, even on Y.
    uv = [(axis + 1) % 3, (axis + 2) % 3]
    loops = list(_loops(np.concatenate(edges)[:, :, uv]))
    if not loops:
        return None, planner.Rim()
    faces = md.triangulate(loops, epsilon=1e-10, allow_convex=False)
    points = np.empty((sum(map(len, loops)), 3))
    points[:, uv] = np.concatenate(loops)
    points[:, axis] = level
    return points[faces], planner.Rim.measure(loops)


def _part_lower_bound(stream, limit, counts):
    """Count material points that cannot share a print-sized bounding box.

    Parallel X rays are spaced slightly farther apart than a part along Y
    and Z. On each ray greedily place points in solid intervals, keeping
    the X spacing across cavities too. Missing a feature only weakens the
    bound. Skip ambiguous rays through triangle edges or open surfaces.
    """
    step = limit + 0.001
    # Offset from the regular cut grid to avoid edges on symmetric models.
    base = stream.low + step * 0.137
    rays = defaultdict(list)
    ambiguous = set()
    hits = 0
    for block in stream.blocks():
        z = block[:, :, 2]
        first = np.ceil((z.min(1) - base[2]) / step[2])
        last = np.floor((z.max(1) - base[2]) / step[2])
        active = first <= last
        first, last, block = first[active], last[active], block[active]
        for k in range(counts[2]):
            tri = block[(first <= k) & (last >= k)]
            if not len(tri):
                continue
            h = base[2] + step[2] * k
            a, b, c = tri.transpose(1, 0, 2)
            d, e = b - a, c - a
            det = d[:, 1] * e[:, 2] - d[:, 2] * e[:, 1]
            ymin, ymax = tri[:, :, 1].min(1), tri[:, :, 1].max(1)
            for j in range(counts[1]):
                y = base[1] + step[1] * j
                key = k, j
                if key in ambiguous:
                    continue
                # Barycentric coordinates in the YZ projection.
                if np.any((ymin <= y) & (y <= ymax) & (np.abs(det) < 1e-12)):
                    ambiguous.add(key)
                    continue
                with np.errstate(divide="ignore", invalid="ignore"):
                    u = ((y - a[:, 1]) * e[:, 2] - (h - a[:, 2]) * e[:, 1]) / det
                    v = ((h - a[:, 2]) * d[:, 1] - (y - a[:, 1]) * d[:, 2]) / det
                    margin = np.minimum(np.minimum(u, v), 1 - u - v)
                if np.any(np.abs(margin) < 1e-9):
                    ambiguous.add(key)
                    continue
                mask = margin > 0
                x = a[mask, 0] + u[mask] * d[mask, 0] + v[mask] * e[mask, 0]
                hits += len(x)
                if hits > MAX_SECTION:
                    return 0
                rays[key].extend(zip(x, np.sign(det[mask]), strict=True))

    total = 0
    for key, crossings in rays.items():
        if key in ambiguous or len(crossings) % 2:
            continue
        crossings.sort()
        if any(sign != (-1 if i % 2 == 0 else 1) for i, (_, sign) in enumerate(crossings)):
            continue
        next_x = -math.inf
        for (start, _), (end, _) in zip(crossings[::2], crossings[1::2], strict=True):
            next_x = max(start, next_x)
            if next_x <= end:
                count = 1 + math.floor((end - next_x) / step[0])
                total += count
                next_x += count * step[0]
    return total


class _Fragment(planner.NoRoom):
    """Bounds of a small island found only on the full-resolution mesh."""

    def __init__(self, lo, hi):
        super().__init__(planner.MINIMUM_ERROR)
        self.low, self.high = lo, hi

    def offsets(self, axis, level, window, *, first, extra=None):
        # Backtrack to the seam that actually touches this fragment. First
        # try to take it back into the opposite side without moving the seam
        # farther than necessary. Then try more room on the current side.
        lo, hi = window
        if lo > hi or not self.low[axis] - sp.EPS <= level <= self.high[axis] + sp.EPS:
            return []
        sign = 1 if self.low[axis] >= level - sp.EPS else -1
        width = self.high[axis] - self.low[axis]
        targets = [level + sign * (width + 0.5), (lo + hi) / 2, lo, hi]
        choices = list(dict.fromkeys(min(hi, max(lo, z)) for z in targets))
        if extra is not None:
            # An exact multiple of the maximum can leave zero slack. Permit
            # one more slab so that the problematic plane can move anyway.
            # Replan children against the same hard size and count limits.
            a, b, count = extra
            step = (b - a) / (count + 1)
            if step >= planner.MIN_PART - sp.EPS:
                i = math.floor((first - a) / step)
                candidates = [a + step * j for j in (i, i + 1) if 0 < j <= count]
                choices.extend(sorted(candidates, key=lambda x: (abs(first - x), -sign * (x - first))))
        return choices


class Stream:
    def __init__(self, path):
        self.path = path
        self.low = np.full(3, np.inf)
        self.high = -self.low
        self.count = 0
        self.checked = None

    def __enter__(self):
        # A replay only needs one side of a previous plane. Count the
        # opposite triangles for split validation without storing them.
        self.file = self.path.open("xb") if self.path is not None else None
        return self

    def __exit__(self, *exc):
        if self.file is not None:
            self.file.close()

    def add(self, tri):
        if not len(tri):
            return
        tri = np.ascontiguousarray(tri, dtype="d")
        self.count += len(tri)
        self.low = np.minimum(self.low, tri.reshape(-1, 3).min(0))
        self.high = np.maximum(self.high, tri.reshape(-1, 3).max(0))
        if self.file is not None:
            self.file.write(memoryview(tri))

    def blocks(self):
        with self.path.open("rb") as stream:
            while len(block := np.fromfile(stream, dtype="d", count=9 * BLOCK)):
                yield block.reshape(-1, 3, 3)

    def split(self, axis, level, left, right, *, trial=False):
        edges = []
        n = 0
        compacted = False
        rim = planner.Rim()
        with left, right:
            for block in self.blocks():
                for segment in _bisect(block, axis, level, left, right):
                    n += len(segment)
                    edges.append(segment)
                if n > MAX_SECTION:
                    # Keep the cap budget on actual boundary segments, even
                    # when the plane coincides with a finely meshed ledge.
                    boundary = _boundary_edges(edges)
                    n = len(boundary)
                    if n > MAX_SECTION:
                        raise planner.NoRoom(
                            "Snitfladen er for kompleks. Rotér modellen eller justér delstørrelsen."
                        )
                    edges = [boundary] if n else []
                    compacted = True
            if edges:
                if compacted and len(edges) > 1:
                    edges = [_boundary_edges(edges)]
                cap, rim = _cap(edges, axis, level)
                if cap is not None:
                    left.add(cap)
                    right.add(cap[:, ::-1])
                    if trial and rim.simple and not _survives_rounding(cap, (left, right)):
                        rim = planner.Rim()
        if not left.count or not right.count:
            raise planner.NoRoom("Snittet gav en tom del. Justér delstørrelsen.")
        return rim

    def avoid_pocket(self, axis, level, left, right, limit, window, rim):
        """A shallow dimple can be invisible on the analysis mesh. Move a
        single independent seam only if this removes all its extra contours
        without increasing the number of cuts on either side.
        """

        def counts(child):
            return np.ceil((child.high - child.low - sp.EPS) / limit)

        def choices():
            # At a T junction, try leaning across the next cut. Move the
            # centre slightly into the wider branch to leave room for both
            # of its contacts with the single part. Cap the extra work at
            # two trials and only inspect branches small enough to index.
            a, b = counts(left), counts(right)
            other = int((a + b).argmax())
            if (
                other != axis
                and sorted((a.prod(), b.prod())) == [1, 2]
                and max(left.count, right.count) <= MAX_LEAF
            ):
                center = (self.low + self.high) / 2
                center[axis] = level
                shift = min(2, 0.05 * min(limit)) * (b[other] - a[other])
                for angle in (12, -12):
                    n = normal(axis).copy()
                    n[other] = math.tan(math.radians(angle))
                    n /= np.linalg.norm(n)
                    yield Incline(tuple(n.tolist())), center @ n + shift
            for offset in (0.5, -0.5, 1.0, -1.0, 1.5, -1.5):
                if window[0] <= level + offset <= window[1]:
                    yield axis, level + offset

        for direction, trial in choices():
            children = [Stream(c.path.with_suffix(".trial")) for c in (left, right)]
            try:
                new = self.split(direction, trial, *children, trial=True)
                ok = new.simple and all(
                    not planner.undersized(c.high - c.low)
                    and np.array_equal(counts(c), counts(old))
                    and (c.count <= MAX_LEAF or old.count > MAX_LEAF)
                    for c, old in zip(children, (left, right), strict=True)
                )
                if ok and isinstance(direction, Incline):
                    # A sloping T junction must shorten the outline while
                    # keeping at least as much surface for pins and numbers.
                    ok = new.length < 0.95 * rim.length and new.area >= rim.area
                    for child in children:
                        if not ok:
                            break
                        body = _indexed(child)
                        ok = len(sp.material_shells(body)) == 1
                        if max(counts(child)) == 1:
                            child.checked = body
                        del body
            except CutError:
                ok = False
            if ok:
                left.path.unlink()
                right.path.unlink()
                return direction, trial, *children
            for c in children:
                c.path.unlink(missing_ok=True)
        return axis, level, left, right

    def try_incline(self, axis, level, left, right, limit):
        """Only commit the tilted seam when the original gives two whole parts.

        Hold on to both indexed results just until they are written as leaves.
        A small ridge can disappear during analysis and reappear as a separate
        shell, and a projected dimension can be slightly larger than predicted.
        """
        try:
            self.split(axis, level, left, right)
            for child in (left, right):
                span = child.high - child.low
                if child.count > MAX_LEAF or planner.undersized(span) or np.any(span > limit + sp.EPS):
                    return False
                child.checked = _indexed(child)
                if len(sp.material_shells(child.checked)) > 1:
                    return False
        except CutError:
            # The parent is intact. Retry its verified axial alternative,
            # which will still surface any underlying error in the original.
            return False
        return True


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


def distinct_vertices(vertices, f, *, dtype):
    """Preserve distinct indexed fans in unindexed triangle streams.

    Manifold can separate a pinched surface into two vertices at exactly
    the same location. A subsequent weld in a staged cut or an STL would
    merge those fans again. Move only such duplicates toward their own
    neighbours, by a few float32 units and never outside the original box.
    """
    v = np.array(vertices, dtype=dtype, order="C", copy=True)
    key_type = f"V{v.itemsize * 3}"
    v[v == 0] = 0
    keys, inverse, counts = np.unique(v.view(key_type).ravel(), return_inverse=True, return_counts=True)
    mask = counts[inverse] > 1
    if mask.any():
        ids = np.flatnonzero(mask)
        if len(ids) > 20000:
            raise CutError("For mange sammenfaldende punkter. Kontrollér modellens overflade.")
        # Accumulate neighbouring positions only for the affected corners.
        neighbours = np.zeros_like(v, dtype="d")
        for i in range(3):
            adjacent = f[mask[f[:, i]]]
            np.add.at(
                neighbours,
                adjacent[:, i],
                v[adjacent[:, i - 1]] + v[adjacent[:, i - 2]] - 2 * v[adjacent[:, i]],
            )
        low, high = v.min(0), v.max(0)
        first = {}
        moved = set()
        for i in ids:
            xyz = v[i]
            peer = first.setdefault(inverse[i], i)
            if peer == i:
                continue
            # Keep the original order of two distinct corners that rounded
            # together. Only true pinches need a direction from their fan.
            direction = vertices[i] - vertices[peer]
            if not direction.any():
                direction = neighbours[i]
            length = np.linalg.norm(direction)
            if not length:
                continue
            direction /= length
            for n in range(1, 9):
                trial = np.clip(xyz + direction * n * 0.00001, low, high).astype(dtype)
                trial[trial == 0] = 0
                # The next float along a cut edge can already belong to a
                # third vertex. Check *all* original points, not just ties.
                key = trial.view(key_type)[0]
                pos = keys.searchsorted(key)
                if (pos == len(keys) or keys[pos] != key) and tuple(trial) not in moved:
                    xyz[:] = trial
                    moved.add(tuple(trial))
                    break
    return v


@dataclass
class _Reviewed:
    stream: Stream
    origin: np.ndarray
    omitted: list


def _source(source, options, report):
    if isinstance(source, _Reviewed):
        yield from source.stream.blocks()
        return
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
        if isinstance(self.axes, Incline):
            if not hasattr(self, "extent"):
                with np.load(self.part.path) as data:
                    local = data["vertices"] @ self.axes.basis
                self.extent = np.r_[local.min(0), local.max(0)]
            return self.extent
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
        if isinstance(axes, Incline):
            return super().encloses(probe, axes, side)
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
    def __init__(self, source, options, directory, report, *, previous=None):
        self.directory = Path(directory)
        self._notify = report
        self.progress = 0
        self.source, self.options = source, options
        self.review_leaves = previous.review_leaves if previous else options.get("reviewFragments") is True
        self.report(2, "Indlæser modellen i blokke")
        self._read(previous)
        self.report(10, "Planlægger snit")

    def report(self, percent, message):
        # A new layout revisits earlier operations in the same worker.
        self.progress = max(self.progress, percent)
        self._notify(self.progress, message)

    def _read(self, previous=None):
        self.loaded = self.current = None
        self.islands = []
        self.omitted = list(self.source.omitted) if isinstance(self.source, _Reviewed) else []
        self.finished = 0
        # A row search can have several passes. Move the uncut stream to
        # the next pass instead of retaining multiple full-size copies.
        if previous is not None and previous.root.path.is_file():
            self.root = copy(previous.root)
            self.root.path = previous.root.path.replace(self.directory / "1.bin")
            self.origin, self.volume = previous.origin, previous.volume
            return
        self.root, self.volume = self._source_stream()
        self.origin = self.source.origin if isinstance(self.source, _Reviewed) else self.root.low

    def review_fragments(self):
        # A pinched, unindexed source can be welded into different shells
        # after a cut. Resolve the original connectivity once when it fits
        # the indexing budget and reuse the exact same input in every pass.
        if self.root.count > MAX_LEAF or isinstance(self.source, _Reviewed):
            return
        self.review_leaves = False
        self.report(10, "Kontrollerer løse stykker i originalen")
        body, _, omitted = sp.review_fragments(_indexed(self.root), self.origin)
        if not omitted:
            return
        mesh = body.to_mesh64()
        faces = mesh.tri_verts
        vertices = distinct_vertices(mesh.vert_properties[:, :3], faces, dtype=np.float64)
        with Stream(self.directory / "reviewed.bin") as saved:
            for start in range(0, len(faces), BLOCK):
                saved.add(vertices[faces[start : start + BLOCK]])
        self.source = _Reviewed(saved, self.origin, omitted)
        self.root.path.unlink()
        self._read()

    def _source_stream(self):
        volume = 0
        with Stream(self.directory / "1.bin") as root:
            for block in _source(self.source, self.options, self.report):
                if not np.isfinite(block).all() or np.max(np.abs(block)) > 1e6:
                    raise CutError("Kontrollér modellens skalering og dimensioner.")
                root.add(block)
                a, b, c = block.transpose(1, 0, 2)
                volume += np.einsum("ij,ij->", a, np.cross(b, c)) / 6
        if not root.count or np.any(root.high - root.low < 0.001):
            raise CutError("Modellen har ugyldige dimensioner.")
        return root, volume

    def _restore(self, trail):
        """Recover an evicted branch from the closest available ancestor.

        Replay the exact planes, including any earlier corrections, without
        writing over siblings or loading the full model into memory.
        """
        if not trail:
            return self._source_stream()[0]
        parent, axis, level, target, upper = trail[-1]
        released = not parent.path.exists()
        if released:
            parent = self._restore(trail[:-1])
        try:
            child, skip = Stream(target), Stream(None)
            parent.split(axis, level, *([skip, child] if upper else [child, skip]))
            return child
        finally:
            if released:
                parent.path.unlink()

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

    def check_limit(self, limit):
        root = self.root
        counts = np.maximum(1, np.ceil((root.high - root.low - sp.EPS) / limit).astype(int))
        if max(counts) > sp.MAX_PIECES:
            raise CutError(f"Modellen kræver flere end {sp.MAX_PIECES} dele. Øg målene.")
        if self.volume < 0:
            raise CutError("Modellens overflade vender indad. Reparér modellen før opdeling.")
        sp.check_volume(self.volume, limit)
        # Bound the extra scan on very wide grids and large source files.
        if np.prod(counts) > sp.MAX_PIECES and counts[1] * counts[2] <= 256 and root.count <= 5_000_000:
            minimum = _part_lower_bound(root, limit, counts)
            if minimum > sp.MAX_PIECES:
                raise CutError(
                    f"Med den valgte orientering kræver modellen mindst {minimum} dele. "
                    f"Grænsen er {sp.MAX_PIECES} dele. Øg de maksimale mål, eller rotér modellen."
                )
        return counts

    def edge_hint(self, limit):
        """Explain a minimum-size failure at a thin extremity.

        A part containing the extreme point must fit in the outermost
        slab. Include whole intersecting triangles for a conservative
        upper bound, even for an inclined cut or a long triangle.
        """
        root = self.root
        slabs = {
            (k, side): (np.full(3, np.inf), np.full(3, -np.inf))
            for k in range(3)
            if root.high[k] - root.low[k] > limit[k] + sp.EPS
            for side in (0, 1)
        }
        for block in _source(self.source, self.options, self.report):
            low, high = block.min(1), block.max(1)
            for (k, side), (a, b) in list(slabs.items()):
                if side:
                    intersects = high[:, k] >= root.high[k] - limit[k] - sp.EPS
                else:
                    intersects = low[:, k] <= root.low[k] + limit[k] + sp.EPS
                if intersects.any():
                    a[:] = np.minimum(a, low[intersects].min(0))
                    b[:] = np.maximum(b, high[intersects].max(0))
                    if not planner.undersized(b - a):
                        del slabs[k, side]
            if not slabs:
                return None
        for (k, _), (a, b) in slabs.items():
            axis = int(np.argmin(b - a))
            maximum = math.ceil((b[axis] - a[axis]) * 100) / 100
            if maximum < planner.MIN_PART:
                return (
                    f"Med maks. {'XYZ'[k]} på {limit[k]:g} mm kan den yderste del højst måle "
                    f"{maximum:g} mm på {'XYZ'[axis]}. Minimum er 15 mm. "
                    f"Øg {'XYZ'[k]}, eller rotér modellen."
                )
        return None

    def partition(self, limit, joint=None, lettering=None):
        if not self.root.path.is_file():
            self._read()
        root = self.root
        counts = self.check_limit(limit)
        cuts = {}
        if max(counts) > 1 and (analysis := planner.proxy_mesh(root, self.volume, limit)):
            self.report(10, "Sammenligner lige og skrå snit")
            model, pitch = analysis
            cuts = sp.analysis(model, limit, joint, pitch)
            if lettering and cuts:
                cuts = sp.numbered_cuts(
                    model,
                    cuts,
                    limit,
                    joint,
                    *lettering,
                    pitch,
                    self.report,
                    lambda: planner.proxy_mesh(root, self.volume, limit, detailed=True),
                )
            del analysis, model
        self.cuts, self.cut_limit = cuts, limit
        return self._split(limit, cuts)

    def alternative(self):
        # Keep new piece numbers separate from any partially built tree.
        # Returned DiskPieces retain their job and its private directory.
        folder = tempfile.TemporaryDirectory(dir=self.directory)
        job = Staged(self.source, self.options, folder.name, self.report, previous=self)
        job.folder = folder
        return job

    def row_partition(self, axis, seed, limit, joint, lettering, *, proxy=None):
        """Measure the neighbours on full detail before replaying all axes."""
        partial = limit.copy()
        partial[axis] = self.root.high[axis] - self.root.low[axis] + 1

        def progress(value, message):
            if value >= 10:
                self.report(10 + (value - 10) // 3, message)

        if np.all(self.root.high - self.root.low <= partial + sp.EPS):
            # A single long row may be too dense to index as one piece.
            # Propose its planes on the proxy, then cut and verify the source.
            model = _indexed(self.root) if self.root.count <= MAX_LEAF else proxy
            if model is None:
                raise planner.NoRoom(planner.MINIMUM_ERROR)
            candidate = [sp.Piece(model)], [[-1, 0, 0, 0]], []
            cuts = sp.row_cuts(candidate, axis, limit, joint, lettering)
            del model
        else:
            with tempfile.TemporaryDirectory(dir=self.directory) as work:
                stage = Staged(self.source, self.options, work, progress, previous=self)
                candidate = stage._split(partial, seed)
                if any(isinstance(axes, Incline) for _, _, axes, _ in candidate[2]):
                    raise planner.NoRoom(planner.MINIMUM_ERROR)
                self.report(20, "Finder snit med plads til samlinger")
                cuts = sp.row_cuts(candidate, axis, limit, joint, lettering, origin=self.origin)
            del stage
            self._read()
        del candidate
        self.cuts, self.cut_limit = cuts, limit
        return self._split(limit, cuts, progress=20, scheduled=True)

    def realign(self, candidate, lettering, *, scheduled=False):
        """One bounded replay for narrow contacts found on the full mesh."""
        if not self.cuts:
            return None
        if scheduled:
            pieces, _, contacts = candidate
            labels = sp.seams.Labels(*lettering)
            for i, j, axes, level in contacts:
                a, b = pieces[i], pieces[j]
                section = sp._contact(a, b, axes, level)
                if section is not None:
                    labels.measure(i, j, a, b, axes, level, section)
            layout = sp.seams.Layout(candidate, {}, self.cut_limit, origin=self.origin)
            changes = layout.match_strips(labels.tight)
        else:
            layout = sp.seams.Layout(candidate, self.cuts, self.cut_limit, origin=self.origin)
            changes = layout.align()
        if not changes:
            return None
        # Release the failed layout before re-reading the original in blocks.
        # This keeps only one set of triangles and spatial indexes on disk.
        self.report(70, "Finder snit med plads til samlenumre")
        for piece in candidate[0]:
            piece.path.unlink()
            piece.path.with_suffix(".npy").unlink()
        self._read()
        return self._split(self.cut_limit, {**layout.cuts, **changes}, progress=70, scheduled=scheduled)

    def _split(self, limit, cuts, progress=10, *, scheduled=False):
        root = self.root
        counts = np.maximum(1, np.ceil((root.high - root.low - sp.EPS) / limit).astype(int))
        pieces, nodes, contacts = [], [], []
        used = [set() for _ in range(3)]
        grid = [
            np.linspace(l, h, count + 1)[1:-1]
            for l, h, count in zip(root.low, root.high, counts, strict=True)
        ]
        start = min(38, progress)
        retries = min(64, max(12, 2 * sum(counts)))
        aligned = Counter((c.axis, round(c.level, 4)) for c in cuts.values())

        def visit(stream, path, retained=0, trail=()):
            nonlocal retries, progress
            first = len(pieces)
            if first >= sp.MAX_PIECES or path.bit_length() > 25:
                raise planner.NoRoom(f"For mange dele. Øg målene, så der højst dannes {sp.MAX_PIECES} dele.")
            here = len(nodes)
            nodes.append(None)
            span = stream.high - stream.low
            if planner.undersized(span):
                raise _Fragment(stream.low, stream.high)
            n = np.maximum(1, np.ceil((span - sp.EPS) / limit).astype(int))
            tilt = None
            window = None
            if max(n) > 1 or (scheduled and path in cuts):
                cut = cuts.get(path)
                # The last row may deliberately have more than the minimum
                # number of parts to keep both ends of a narrow seam intact.
                if (
                    scheduled
                    and cut
                    and not stream.low[cut.axis] + sp.EPS < cut.level < stream.high[cut.axis] - sp.EPS
                ):
                    raise planner.NoRoom(planner.MINIMUM_ERROR)
                if (
                    cut
                    and (scheduled or n[cut.axis] == cut.before + cut.after)
                    and stream.low[cut.axis] + sp.EPS < cut.level < stream.high[cut.axis] - sp.EPS
                ):
                    axis, level = cut.straight(stream, limit)
                    tilt = cut.tilt
                    window = planner.cut_window(stream, axis, limit, cut.before, cut.after)
                else:
                    axis, level = sp._balanced(stream, limit, n, grid)
                    extra, unit = int(n[axis]), limit[axis]
                    before = extra // 2
                    lower, upper = window = planner.cut_window(stream, axis, limit, before, extra - before)
                    level = min(
                        (
                            x
                            for x in sorted(used[axis])
                            if lower <= x <= upper and abs(x - level) < 0.15 * unit
                        ),
                        key=lambda x: abs(x - level),
                        default=level,
                    )
            elif stream.count > MAX_LEAF and (path != 1 or max(counts) > 1):
                # Detail may be concentrated in a small area. This is a real
                # seam and therefore appears in both preview and assembly.
                axis = int(span.argmax())
                level = (stream.low[axis] + stream.high[axis]) / 2
                window = planner.cut_window(stream, axis, limit, 1, 1)
                # Align a density-driven subdivision with a neighbouring seam
                # instead of creating a second, almost coincident, mating face.
                level = min(
                    (
                        x
                        for x in sorted(used[axis])
                        if abs(x - level) < 0.2 * span[axis] and window[0] <= x <= window[1]
                    ),
                    key=lambda x: abs(x - level),
                    default=level,
                )
            else:
                if path == 1:
                    raise CutError(
                        "Modellen passer allerede inden for målene. Vælg mindre mål for at opdele den."
                    )
                progress = max(
                    progress, start + min(38 - start, int((38 - start) * self.finished / root.count))
                )
                self.report(progress, f"Kontrollerer del {first + 1}")
                solid = stream.checked if stream.checked is not None else _indexed(stream)
                stream.checked = None
                gap = None
                # Empty cavities belong to their outer shell. Disconnected
                # positive volumes must each meet the minimum, even when a
                # user is willing to position separate islands manually.
                omitted = []
                if self.review_leaves:
                    planes = [(k, z) for _, k, z, _, _ in trail]
                    solid, material, omitted = sp.review_fragments(solid, self.origin, planes)
                else:
                    material = sp.material_shells(solid)
                for shell in material:
                    low, high = bounds(shell)
                    if planner.undersized(high - low):
                        raise _Fragment(low, high)
                if len(material) > 1:
                    try:
                        gap = sp._empty_gap(sp.Piece(solid))
                    except CutError:
                        self.islands.append(first + 1)
                del material
                if gap is None:
                    self.finished += stream.count
                    self.omitted.extend(omitted)
                    pieces.append(DiskPiece(self, self.directory / f"part{first}.npz", solid))
                    stream.path.unlink()
                    nodes[here] = [-1, first, 0, 0]
                    return here
                axis, level = gap
                del solid
            # The disk cache controls replay cost, never which seams can move.
            size = stream.count * 9 * 8
            keep = window is not None and retries and retained + size <= RETRY_BYTES
            checkpoint = len(contacts), len(self.islands), len(self.omitted), self.finished
            planes = [s.copy() for s in used]
            attempted = []
            while True:
                left = Stream(self.directory / f"{2 * path}.bin")
                right = Stream(self.directory / f"{2 * path + 1}.bin")
                if tilt:
                    angle, h = tilt.resolve(stream, level)
                    if stream.try_incline(angle, h, left, right, limit):
                        axis, level = angle, h
                    else:
                        for child in (left, right):
                            child.path.unlink(missing_ok=True)
                        left, right = Stream(left.path), Stream(right.path)
                    tilt = None
                if not isinstance(axis, Incline):
                    rim = stream.split(axis, level, left, right)
                    if (
                        not scheduled
                        and rim.pocket
                        and window is not None
                        and not attempted
                        and aligned[axis, round(level, 4)] == 1
                        and stream.count <= 3 * MAX_LEAF
                    ):
                        axis, level, left, right = stream.avoid_pocket(
                            axis, level, left, right, limit, window, rim
                        )
                    if not isinstance(axis, Incline):
                        used[axis].add(level)
                if not keep:
                    stream.path.unlink()
                try:
                    held = retained + (size if keep else 0)
                    lower = visit(left, path * 2, held, (*trail, (stream, axis, level, left.path, False)))
                    mid = len(pieces)
                    upper = visit(
                        right, path * 2 + 1, held, (*trail, (stream, axis, level, right.path, True))
                    )
                    break
                except _Fragment as fragment:
                    for child in (left, right):
                        child.path.unlink(missing_ok=True)
                    if window is None or not retries or isinstance(axis, Incline) or len(attempted) >= 6:
                        raise
                    attempted.append(level)
                    extra = None
                    if not scheduled and n[axis] >= 2:
                        extra = stream.low[axis], stream.high[axis], int(n[axis])
                    offsets = fragment.offsets(axis, level, window, first=attempted[0], extra=extra)
                    retry = next((z for z in offsets if min(abs(z - h) for h in attempted) > sp.EPS), None)
                    if retry is None:
                        raise
                    # Discard only this branch. Siblings already accepted by
                    # the parent retain their original file and part numbers.
                    retries -= 1
                    level = retry
                    self.report(progress, "Flytter snit for at undgå små dele")
                    self.current = self.loaded = None
                    for piece in pieces[first:]:
                        piece.path.unlink()
                        piece.path.with_suffix(".npy").unlink()
                    del pieces[first:], nodes[here + 1 :]
                    contact_count, island_count, omitted_count, self.finished = checkpoint
                    del contacts[contact_count:], self.islands[island_count:], self.omitted[omitted_count:]
                    used[:] = [s.copy() for s in planes]
                    if not keep:
                        stream = self._restore(trail)
            if keep:
                stream.path.unlink()
            nodes[here] = cut_node(axis, level, self.origin, lower, upper)
            sp.contacts_at(pieces, contacts, first, mid, axis, level)
            return here

        try:
            visit(root, 1)
        finally:
            visit = None
        return pieces, nodes, contacts

"""Choose cuts on a bounded analysis mesh, never used for print geometry."""

import math
from dataclasses import dataclass

import manifold3d as md
import numpy as np

from slice_connectors import CutError, bounds, horizontal
from slice_planes import Incline, frame, normal

EPS = 1e-5
MIN_PART = 15.0
GRID_SLACK = 1.5
MINIMUM_ERROR = (
    "Der blev ikke fundet en opdeling med mindst 15 mm på alle tre akser. "
    "Øg de maksimale mål, eller rotér modellen."
)


class NoRoom(CutError):
    """A different cut layout can still be tried on the same input."""


def undersized(span):
    """Measure the model material in print coordinates, excluding separate plugs."""
    return min(span) < MIN_PART - EPS


def cut_window(piece, axis, limit, before, after):
    """Range leaving enough room for both runs of full-sized slabs."""
    low, high = piece.low[axis], piece.high[axis]
    return (
        max(high - after * limit[axis], low + before * MIN_PART),
        min(low + before * limit[axis], high - after * MIN_PART),
    )


@dataclass(frozen=True)
class TiltedCut:
    axis: Incline
    level: float
    anchor: tuple | None

    @classmethod
    def at(cls, piece, axis, level, straight):
        """Record a shared edge as a hinge, not an absolute proxy offset."""
        n = axis.normal
        k = axis.axis
        for side, corner in enumerate((piece.low, piece.high)):
            for other in range(3):
                if other != k and n[other]:
                    h = straight * n[k] + corner[other] * n[other]
                    if abs(h - level) < EPS:
                        return cls(axis, level, (side, other))
        return cls(axis, level, None)

    def resolve(self, piece, straight):
        if self.anchor is None:
            return self.axis, self.level
        side, other = self.anchor
        n = self.axis.normal
        corner = (piece.low, piece.high)[side]
        return self.axis, straight * n[self.axis.axis] + corner[other] * n[other]


@dataclass(frozen=True)
class Cut:
    axis: int
    level: float
    before: int
    after: int
    tilt: TiltedCut | None = None

    def straight(self, piece, limit):
        lo, hi = cut_window(piece, self.axis, limit, self.before, self.after)
        return self.axis, min(max(self.level, lo), hi) if lo <= hi else self.level


def shell_mesh(shells):
    """Reindex separate boundaries without a Boolean union or a float32 round trip."""
    if len(shells) == 1:
        return shells[0]
    points, faces, offset = [], [], 0
    for shell in shells:
        mesh = shell.to_mesh64()
        points.append(mesh.vert_properties[:, :3])
        faces.append(mesh.tri_verts + offset)
        offset += len(points[-1])
    return md.Manifold(md.Mesh64(np.vstack(points), np.vstack(faces)))


def proxy_mesh(stream, volume, limit, *, detailed=False):
    """Cluster adjacent vertices, discarding only collapsed analysis faces.

    Retain representative coordinates rather than grid cell centres. This
    preserves the orientation of sloping faces. Bound both retained triangles
    and temporary memory independently of the size of the original STL.
    """
    span = stream.high - stream.low
    if detailed:
        # A slow second look only for difficult lettering. Retain the
        # finer silhouette at narrow contacts, within one leaf's budget.
        pitch = max(span.max() / 340, min(limit) / 55)
        capacity = 460_000
    else:
        pitch = max(span.max() / 125, min(limit) / 35)
        capacity = 160_000
    scale = np.ceil(span / pitch).astype(int) + 1
    packed, points = [], []
    total = 0
    for block in stream.blocks():
        x, y, z = np.rint((block - stream.low) / pitch).astype(int).transpose(2, 0, 1)
        ids = x + (y + z * scale[1]) * scale[0]
        a, b, c = ids.T
        mask = (a != b) & (b != c) & (a != c)
        total += mask.sum()
        if total > capacity:
            return None
        packed.append(ids[mask])
        points.append(block[mask])
    if not total:
        return None
    _, idx = np.unique(np.concatenate(packed).ravel(), return_inverse=True)
    pts = np.concatenate(points).reshape(-1, 3)
    v = np.stack([np.bincount(idx, weights=k) for k in pts.T]) / np.bincount(idx)
    mesh = md.Mesh64(np.ascontiguousarray(v.T), idx.reshape(-1, 3).astype("u8"))
    body = md.Manifold(mesh)
    del mesh, packed, points, pts, idx, v
    if body.status() != md.Error.NoError or body.is_empty():
        return None
    body = body.simplify(min(0.12, pitch * 0.23) if detailed else pitch * 0.23)
    if body.status() != md.Error.NoError or abs(body.volume() - volume) > volume * 0.08:
        return None
    shells = body.decompose()
    if len(shells) > 1:
        kept = [p for p in shells if abs(p.volume()) > pitch**3 * 0.2]
        if not kept or len(kept) > 40:
            return None
        # Unioning the shells fills enclosed cavities. Keep their signed
        # boundaries so a thin skin cannot look safe for an engraving.
        if len(kept) != len(shells):
            body = shell_mesh(kept)
            if body.status() != md.Error.NoError or body.is_empty():
                return None
    low, high = bounds(body)
    if np.max(np.abs(np.stack((low - stream.low, high - stream.high)))) > pitch * 1.75:
        return None
    return body.translate(-low).scale(span / (high - low)).translate(stream.low), pitch


@dataclass(frozen=True)
class Rim:
    """Measure the seam and the available face in the cutting plane."""

    simple: bool = False
    pocket: bool = False
    length: float = 0.0
    area: float = 0.0

    @classmethod
    def measure(cls, loops):
        length = area = 0.0
        pocket = False
        for loop in loops:
            x, y = (loop - loop[0]).T
            dx, dy = np.roll(x, -1) - x, np.roll(y, -1) - y
            length += np.hypot(dx, dy).sum()
            signed = 0.5 * (x @ dy - y @ dx)
            area += signed
            # A small inner contour exposes a speck of the next part in a recess.
            if -4 < signed < -EPS:
                pocket = True
        return cls(len(loops) == 1, len(loops) > 1 and pocket, length, area)


def _seam(section, span):
    """Crossing several islands or grazing a thin feature risks loose tips."""
    area = section.area()
    if area < EPS:
        return -0.5
    patches = section.decompose()
    cost = 1.8 * (len(patches) - 1) + 2.5 * sum(k.area() < 36 for k in patches)
    rim = Rim.measure(section.to_polygons())
    if rim.pocket:
        cost += 2.5
    return cost + 0.4 * area / np.prod(span) + 0.9 * rim.length / (2 * sum(span))


def shared_levels(low, high, limit, counts, primary, *, align_ends=False, flush=None):
    """Reference planes for adjacent branches of a large assembly.

    Allow some slack for adjusting seams on the full-resolution mesh.
    Share the remainder between two layers at one end of the run.
    This lets several neighbouring rows meet at a common seam even if one
    projection just misses the uniform spacing.
    """
    levels = [set(np.linspace(a, b, n + 1)[1:-1]) for a, b, n in zip(low, high, counts, strict=True)]
    for k, n in enumerate(counts):
        if n <= 2 or (k != primary and not align_ends):
            continue
        pitch = limit[k] if k == flush else max(limit[k] - GRID_SLACK, (high[k] - low[k]) / n)
        first = (high[k] - low[k] - (n - 2) * pitch) / 2
        if first >= MIN_PART:
            offsets = np.r_[first, 2 * first + np.arange(n - 2) * pitch]
            levels[k] = set(low[k] + offsets if k == primary else high[k] - offsets)
    return levels


class Planner:
    def __init__(self, limit, order, margin=0, shared=None):
        self.limit = limit
        self.order = order
        self.margin = margin
        self.anchored = shared is not None
        self.planes = [set(z) for z in shared] if shared is not None else [set() for _ in range(3)]
        self.pending = {}
        self.cuts = {}
        self.terminal = {}

    def __call__(self, piece, counts, path):
        k = next(i for i in self.order if counts[i] > 1)
        planned = self.pending.pop(path, None)
        if planned is None or planned[0] != k or planned[2] + planned[3] != counts[k]:
            levels = self.layers(piece, k, int(counts[k]))
            self.schedule(levels, path)
            planned = self.pending.pop(path)
        axis, level, before, after = planned
        if counts[k] == 2:
            self.terminal[path] = piece, axis, level
        self.planes[k].add(level)
        self.cuts[path] = Cut(axis, level, before, after)
        return axis, level

    def schedule(self, levels, path):
        if not levels:
            return
        i = len(levels) // 2
        self.pending[path] = (*levels[i], i + 1, len(levels) - i)
        self.schedule(levels[:i], 2 * path)
        self.schedule(levels[i + 1 :], 2 * path + 1)

    def layers(self, piece, k, count):
        """Find the cheapest set of consecutive slabs by dynamic programming.

        Include the actual outline at each end of a slab. Using vertices alone
        underestimates the required width along long, sparsely meshed faces.
        """
        _, u, v = axes = frame(k)
        low, high = piece.low[k], piece.high[k]
        span = piece.high - piece.low
        unit = self.limit[k]
        shared = self.planes[k]
        local = piece.aligned(axes)
        verts = piece.solid.to_mesh64().vert_properties[:, :3]
        order = np.argsort(verts[:, k], kind="stable")
        x = verts[order, k]
        transverse = verts[order][:, [u, v]]
        limits = self.limit[[u, v]]
        # Each state is an end plane with the best prefix ending there.
        states = [(low, 0, None, 0, [])]
        for j in range(1, count + 1):
            ideal = low + span[k] * j / count
            if j == count:
                levels = [high]
            else:
                start = max(high - (count - j) * unit, ideal - unit * 0.46)
                end = min(low + j * unit, ideal + unit * 0.46)
                steps = 17 if count <= 10 else 7
                levels = sorted(
                    {ideal, *np.linspace(start, end, steps), *(z for z in shared if start <= z <= end)}
                )
            layer = []
            for z in levels:
                rim, cost = None, 0
                if j != count:
                    section = local.slice(z)
                    if section.area() > EPS:
                        rim = np.array(section.bounds()).reshape(2, 2)
                    cost = _seam(section, span[[u, v]])
                    dist = min((abs(z - a) for a in shared), default=unit)
                    target = unit * (0.40 if self.anchored else 0.16)
                    if dist < EPS:
                        cost -= 1.65 if self.anchored else 0.35
                    elif dist < target:
                        cost += (3.2 if self.anchored else 1.1) * (1 - dist / target)
                    cost += abs(ideal - z) / unit * 0.35
                best = math.inf
                stop = x.searchsorted(z, side="right")
                for a, start, first, prefix, previous in states:
                    depth = z - a
                    if depth > unit + EPS or depth < max(MIN_PART - EPS, unit * 0.18):
                        continue
                    points = transverse[start:stop]
                    boxes = [x for x in (first, rim, points) if x is not None and len(x)]
                    if not boxes:
                        continue
                    width = np.ptp(np.concatenate(boxes), axis=0)
                    if undersized(width):
                        continue
                    n = np.maximum(1, np.ceil((width - EPS) / limits))
                    price = cost + prefix + np.prod(n)
                    price += 0.35 * max(0, 1 - (unit - depth) / min(5.0, unit * 0.07))
                    price += 0.36 * np.sum((n * limits - width < self.margin) & (span[[u, v]] > limits + EPS))
                    price += 0.9 * max(0, 1 - depth / (0.43 * unit))
                    if price < best:
                        best, cuts = price, previous + [(k, z)]
                if best < math.inf:
                    layer.append((z, x.searchsorted(z), rim, best, cuts))
            states = layer
        if not states:
            raise CutError("Snittene passer ikke inden for målene.")
        levels = states[0][-1]
        return levels[:-1]


def _turns(loop, spacing):
    """Extra bending of the exposed seam after ignoring sub-mm texture."""
    edges = np.roll(loop, -1, 0) - loop
    distances = np.r_[0.0, np.linalg.norm(edges, axis=1).cumsum()]
    length = distances[-1]
    if length <= spacing * 4:
        return 0.0
    sample = np.linspace(0, length, min(160, round(length / spacing)), endpoint=False)
    pts = np.stack([np.interp(sample, distances, np.r_[x, x[0]]) for x in loop.T], axis=1)
    edges = np.roll(pts, -1, 0) - pts
    a, b = edges.T
    x, y = np.roll(edges, 1, 0).T
    return max(0.0, np.abs(np.arctan2(a * y - b * x, a * x + b * y)).sum() - 2 * math.pi)


def _witnesses(piece, k, unit, inset):
    """A plane must leave all material outside one part's reach in the other.

    Extremal support points of a clipped mesh are either original vertices or
    vertices of its rim. One pair of sets tests all candidate orientations.
    """
    axes = frame(k)
    verts = piece.solid.to_mesh64().vert_properties[:, :3]
    for low, x in [(True, piece.high[k] - unit + inset), (False, piece.low[k] + unit - inset)]:
        pts = verts[verts[:, k] <= x if low else verts[:, k] >= x]
        rim = piece.aligned(axes).slice(x).to_polygons()
        if rim:
            uv = np.concatenate(rim)
            points = np.full((len(uv), 3), x)
            points[:, list(axes[1:])] = uv
            pts = np.concatenate((pts, points))
        yield pts


def alternatives(piece, k, z, limit, inset=0, features=(), *, shift=False):
    """Try inclinations independently, around either transverse direction."""
    _, u, v = frame(k)
    span = piece.high - piece.low
    unit = limit[k]
    reach = min(span[u], span[v], unit)
    center = (piece.high + piece.low) / 2
    # Keep any small projection that the original cut successfully avoided.
    protected = []
    for a, b in features:
        if a[k] + EPS < z < b[k] - EPS or np.any(a >= piece.high) or np.any(b <= piece.low):
            continue
        # The axial detector pads each band by a sampling interval and wall
        # margin. Test its core to avoid vetoing a cut past an empty corner.
        lo, hi = np.maximum(piece.low, a), np.minimum(piece.high, b)
        protected.append(((lo + hi) / 2, (hi - lo) / 4))
    lower, upper = _witnesses(piece, k, unit, inset)
    if not len(lower) or not len(upper):
        return
    for other in (u, v):
        for angle in (0, -8, 8, -16, 16, -24, 24, -32, 32):
            if not angle:
                if other == v:
                    continue
                axis = k
                levels = [z]
                if shift:
                    lo = piece.high[k] - unit + inset
                    hi = piece.low[k] + unit - inset
                    if lo < hi:
                        levels.extend(p for p in np.linspace(lo, hi, 9) if abs(p - z) > 0.03 * unit)
                n = normal(k)
            else:
                n = normal(k).copy()
                n[other] = math.tan(math.radians(angle))
                n /= np.linalg.norm(n)
                l = (lower @ n).max()
                h = (upper @ n).min()
                if h - l < EPS:
                    continue
                axis = Incline(tuple(n.tolist()))
                # Preserve a common edge where the neighbouring panel
                # already ends on the original straight plane.
                levels = [(l + h) / 2, l + (h - l) * 0.16, h - (h - l) * 0.16]
                for end in (piece.low[other], piece.high[other]):
                    pivot = z * n[k] + end * n[other]
                    if l <= pivot <= h:
                        levels.append(pivot)
            local = horizontal(piece.solid, frame(axis))
            for level in levels:
                if any(abs(mid @ n - level) < half @ np.abs(n) for mid, half in protected):
                    continue
                section = local.slice(level)
                loops = section.to_polygons()
                bends = sum(_turns(loop, max(1.0, reach * 0.05)) for loop in loops[:8])
                seam = _seam(section, span[[u, v]])
                cost = seam + 0.22 * min(8, bends) + 0.35 * abs(level - center @ n) / unit
                if angle:
                    cost += 0.10 + 0.004 * abs(angle)
                yield cost, axis, level

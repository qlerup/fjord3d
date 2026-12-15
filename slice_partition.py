"""Plan and materialize an adaptive, axis-aligned split in print coordinates.

The partition tree also drives the WebGL preview. All coordinates returned to
the browser are relative to the selected model's lower bounding-box corner.
"""

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, field, replace

import manifold3d as md
import numpy as np

from slice_connectors import (
    AXES,
    CutError,
    Joint,
    bounds,
    contains,
    feature,
    horizontal,
    number,
    pin,
    placed,
    propose,
)
from slice_geometry import MAX_MODELS, MAX_PLATES

MAX_PIECES = 192
MAX_JOINTS = 1200
EPS = 1e-5


def _dimensions(raw, label):
    if not isinstance(raw, list) or len(raw) != 3:
        raise CutError(f"Angiv X, Y og Z for {label}.")
    return np.array([number(n, 1, 2000, label) for n in raw])


@dataclass
class Piece:
    solid: md.Manifold
    tools: list = field(default_factory=list)
    reserved: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)

    def __post_init__(self):
        self.low, self.high = bounds(self.solid)
        self.top = self.high.copy()
        self.box = abs(float(np.prod(self.high - self.low)) - self.solid.volume()) < 1e-8

    def aligned(self, axes):
        if axes not in self.sections:
            self.sections[axes] = horizontal(self.solid, axes)
        return self.sections[axes]

    def fits(self, axes, xyz, spec, side, region):
        low, high = region
        if np.any(self.low > low + EPS) or np.any(self.high < high - EPS):
            return False
        if any(np.all(low < end) and np.all(high > start) for start, end in self.reserved):
            return False
        if self.box:
            return True
        length = spec.distance(side)
        start, end = (-length, 0) if side == "a" else (0, length)
        return contains(self.solid, placed(axes, xyz, spec.shape, spec.outer, start, end))

    def build(self):
        solid = self.solid
        for op, socket in ((md.OpType.Subtract, True), (md.OpType.Add, False)):
            tools = [
                feature(axes, point, spec, side)
                for axes, point, spec, side in self.tools
                if spec.socket(side) == socket
            ]
            if tools:
                solid = md.Manifold.batch_boolean([solid, *tools], op)
        return solid


def _split_point(piece, limit, counts):
    # Compare feasible cuts around the balanced position. Minimise the number
    # of subdivisions first, then prefer short seams away from tiny slivers.
    span = piece.high - piece.low
    best = None
    for axis in sorted(range(3), key=lambda k: -span[k] / limit[k]):
        count = int(counts[axis])
        if count < 2:
            continue
        left = count // 2
        ideal = span[axis] * left / count
        if piece.box:
            return axis, piece.low[axis] + ideal
        lower = max(span[axis] - (count - left) * limit[axis], ideal - 0.22 * limit[axis])
        upper = min(left * limit[axis], ideal + 0.22 * limit[axis])
        local = piece.aligned(AXES["xyz"[axis]])
        cross = float(np.prod(np.delete(span, axis)))
        for delta in dict.fromkeys((ideal, lower, upper)):
            level = piece.low[axis] + delta
            area = local.slice(level).area()
            # A gap between unconnected shells is preferable to a cut.
            cost = 0 if area == 0 else area / cross + (0.7 if area < 16 else 0)
            score = (cost + 0.5 * abs(delta - ideal) / limit[axis], -count, axis, level)
            if best is None or score < best:
                best = score
    return best[2:]


def _aligned_cut(piece, limit, counts, grid):
    # Reuse the same planes on neighbouring branches wherever they still give
    # the minimum subdivision count for this sub-volume. Avoid narrow T joints.
    span = piece.high - piece.low
    axis = max(range(3), key=lambda k: (counts[k], span[k] / limit[k]))
    count = int(counts[axis])
    left = count // 2
    ideal = piece.low[axis] + span[axis] * left / count
    lower = piece.high[axis] - (count - left) * limit[axis]
    upper = piece.low[axis] + left * limit[axis]
    feasible = [x for x in grid[axis] if lower - EPS <= x <= upper + EPS]
    return axis, min(feasible, key=lambda x: abs(x - ideal), default=ideal)


def _tree(body, limit, grid=None):
    """Split only occupied volumes and re-measure both children at every cut."""
    origin = bounds(body)[0]
    nodes, pieces, contacts = [], [], []

    def visit(solid, depth):
        if len(pieces) >= MAX_PIECES or depth > 24:
            raise CutError(f"For mange dele. Øg målene, så der højst dannes {MAX_PIECES} dele.")
        here = len(nodes)
        nodes.append(None)
        piece = Piece(solid)
        counts = np.ceil((piece.high - piece.low - EPS) / limit)
        first = len(pieces)
        if max(counts) <= 1:
            pieces.append(piece)
            nodes[here] = [-1, first, 0, 0]
            return here
        if grid is None:
            axis, level = _split_point(piece, limit, counts)
        else:
            axis, level = _aligned_cut(piece, limit, counts, grid)
        upper, lower = solid.split_by_plane(np.eye(3)[axis], level)
        if any(p.status() != md.Error.NoError or p.is_empty() or p.volume() <= 0 for p in (lower, upper)):
            raise CutError("Et snit gav en ugyldig del. Justér målene, eller reparér modellen.")
        left = visit(lower, depth + 1)
        mid = len(pieces)
        right = visit(upper, depth + 1)
        nodes[here] = [axis, round(float(level - origin[axis]), 6), left, right]
        axes = AXES["xyz"[axis]]
        for i in range(first, mid):
            a = pieces[i]
            if abs(a.high[axis] - level) > EPS:
                continue
            for j in range(mid, len(pieces)):
                b = pieces[j]
                if abs(b.low[axis] - level) > EPS:
                    continue
                if all(min(a.high[k], b.high[k]) - max(a.low[k], b.low[k]) > EPS for k in axes[1:]):
                    contacts.append((i, j, axes, level))
        return here

    if body.volume() > MAX_PIECES * float(np.prod(limit)) + EPS:
        raise CutError(f"Modellen kræver flere end {MAX_PIECES} dele. Øg målene.")
    visit(body, 0)
    return pieces, nodes, contacts


def partition(body, limit, joint=None):
    """Compare adaptive and aligned cuts, penalising seams too thin for pins."""
    adaptive = _tree(body, limit)
    if len(adaptive[0]) <= 2 or Piece(body).box:
        return adaptive
    low, high = bounds(body)
    counts = np.ceil((high - low - EPS) / limit).astype(int)
    # A model consisting of sparse shells can have a very large empty span.
    if max(counts) > MAX_PIECES:
        return adaptive
    grid = [np.linspace(l, h, count + 1)[1:-1] for l, h, count in zip(low, high, counts, strict=True)]
    try:
        aligned = _tree(body, limit, grid)
    except CutError:
        return adaptive

    def score(candidate):
        pieces, _, contacts = candidate
        cost = len(pieces) + 0.04 * len(contacts)
        for i, j, axes, _ in contacts:
            a, b = pieces[i], pieces[j]
            span = np.minimum(a.high, b.high) - np.maximum(a.low, b.low)
            width, height = span[list(axes[1:])]
            cost += 0.02 * width * height / (limit[axes[1]] * limit[axes[2]])
            if joint and min(width, height) < 1.5 + 2 * (joint.wall + joint.gap):
                cost += 0.4
        return cost

    return min((adaptive, aligned), key=score)


def _connect(a, b, axes, level, spec, limit, remaining):
    axis, u, v = axes
    position = np.zeros(3)
    position[axis] = level

    def regions(choice, xy):
        position[[u, v]] = xy
        result = []
        for side in ("a", "b"):
            lo = position - choice.reach
            hi = position + choice.reach
            lo[axis] = level - choice.distance(side) if side == "a" else level
            hi[axis] = level + choice.distance(side) if side == "b" else level
            result.append((lo, hi))
        return result

    def valid(choice, xy):
        left, right = regions(choice, xy)
        return a.fits(axes, position, choice, "a", left) and b.fits(axes, position, choice, "b", right)

    # All integral pins point in a positive direction. Never enlarge a part
    # past the selected dimensions. Use two sockets and a loose pin instead.
    room = limit[axis] - (level - a.low[axis])
    integral = spec.mode == "plug" and room >= 1.5
    if not integral:
        spec = replace(spec, mode="dowel")
    choice, points, touching = propose(
        a.aligned(axes),
        b.aligned(axes),
        level,
        spec,
        valid,
        count_limit=min(4, remaining),
        depth_limit=room if integral else limit[2] / 2,
        diameter_limit=min(limit[:2]),
    )
    if not points:
        return [], touching
    joints = []
    for xy in points:
        left, right = regions(choice, xy)
        a.reserved.append(left)
        b.reserved.append(right)
        xyz = position.copy()
        a.tools.append((axes, xyz, choice, "a"))
        b.tools.append((axes, xyz, choice, "b"))
        if integral:
            a.top[axis] = max(a.top[axis], level + choice.depth)
        joints.append((xyz, choice))
    return joints, True


def _packs(counts, limit):
    """Batch upright, disconnected loose plugs. Each batch also fits the limits."""
    for (diameter, depth), count in sorted(counts.items()):
        pitch = diameter + 2
        nx, ny = [min(32, int((n + 2 + EPS) // pitch)) for n in limit[:2]]
        if not nx or not ny:
            raise CutError("Der er ikke plads til de løse plugs. Øg målene.")
        while count:
            qty = min(count, nx * ny)
            columns = min(nx, max(math.ceil(math.sqrt(qty)), math.ceil(qty / ny)))
            rows = math.ceil(qty / columns)
            size = [(columns - 1) * pitch + diameter, (rows - 1) * pitch + diameter, 2 * depth]
            yield dict(diameter=diameter, depth=depth, qty=qty, columns=columns, size=size)
            count -= qty


def _batch(pack):
    d = pack["diameter"]
    n = pack["columns"]
    single = pin("round", d / 2, 2 * pack["depth"])
    copies = [single.translate(((i % n) * (d + 2), (i // n) * (d + 2), 0)) for i in range(pack["qty"])]
    return md.Manifold.batch_boolean(copies, md.OpType.Add)


def _reserve(free, box):
    """Split the free rectangles around a placed footprint and remove subsets."""
    x, y, r, t = box
    result = []
    for l, b, h, k in free:
        if x >= h or r <= l or y >= k or t <= b:
            result.append((l, b, h, k))
            continue
        if l < x:
            result.append((l, b, x, k))
        if b < y:
            result.append((l, b, h, y))
        if r < h:
            result.append((r, b, h, k))
        if t < k:
            result.append((l, t, h, k))
    result = list(dict.fromkeys(result))
    return [
        rect
        for rect in result
        if not any(
            other != rect
            and other[0] <= rect[0]
            and other[1] <= rect[1]
            and other[2] >= rect[2]
            and other[3] >= rect[3]
            for other in result
        )
    ]


def pack(sizes, bed, occupied):
    """Best short-side fit, with 5 mm between footprints. No axis swaps."""
    if not isinstance(occupied, list) or len(occupied) > 31:
        raise CutError("Ugyldig plade.")
    gap = 5
    w, h = bed[:2]
    base = [(0.0, 0.0, w + gap, h + gap)]
    free = [base]
    used = [len(occupied)]
    for rect in occupied:
        if not isinstance(rect, list) or len(rect) != 4:
            raise CutError("Kontrollér de andre modeller på pladen.")
        x, y, dx, dy = [number(n, -1000000, 1000000, "Placering") for n in rect]
        x += (w - dx) / 2
        y += (h - dy) / 2
        free[0] = _reserve(free[0], (x, y, x + dx + gap, y + dy + gap))
    locations = [None] * len(sizes)
    for index in sorted(range(len(sizes)), key=lambda i: -sizes[i][0] * sizes[i][1]):
        width, depth = sizes[index][:2]
        dx, dy = width + gap, depth + gap
        best = None
        for j, spaces in enumerate(free):
            if used[j] >= 32:
                continue
            for x, y, r, t in spaces:
                sx, sy = r - x - dx, t - y - dy
                if min(sx, sy) < -EPS:
                    continue
                score = (j, min(sx, sy), max(sx, sy), y, x)
                if best is None or score < best:
                    best = score
            if best:
                break
        if best is None:
            best = (len(free), 0, 0, 0, 0)
            free.append(base)
            used.append(0)
        j, _, _, y, x = best
        free[j] = _reserve(free[j], (x, y, x + dx, y + dy))
        used[j] += 1
        locations[index] = [j, round(float(x + (width - w) / 2), 5), round(float(y + (depth - h) / 2), 5)]
    # Centre each new layout as a unit without moving any existing models.
    for j in range(len(free)):
        if j == 0 and occupied:
            continue
        group = [(p, s) for p, s in zip(locations, sizes, strict=True) if p[0] == j]
        for k in (1, 2):
            lo = min(p[k] - s[k - 1] / 2 for p, s in group)
            hi = max(p[k] + s[k - 1] / 2 for p, s in group)
            for p, _ in group:
                p[k] = round(float(p[k] - (lo + hi) / 2), 5)
    return locations


def plan(body, options):
    limit = _dimensions(options.get("size"), "maksimal delstørrelse")
    bed = _dimensions(options.get("bed"), "printerens byggevolumen")
    limit = np.minimum(limit, bed)
    mode = options.get("mode", "plug")
    if mode not in ("plug", "dowel", "none"):
        raise CutError("Vælg en gyldig samling.")
    spec = None
    if mode != "none":
        spec = Joint.read({**options, "shape": "round", "side": "a", "mode": mode}, auto=True)
    pieces, nodes, contacts = partition(body, limit, spec)
    origin = bounds(body)[0]
    joints, loose, missing = [], Counter(), []
    if spec:
        for i, j, axes, level in contacts:
            pins, touching = _connect(
                pieces[i], pieces[j], axes, level, spec, limit, MAX_JOINTS - len(joints)
            )
            if not pins and touching:
                if len(joints) >= MAX_JOINTS:
                    raise CutError("For mange samlinger. Øg delstørrelsen.")
                missing.append([i + 1, j + 1])
            for point, choice in pins:
                if choice.mode == "dowel":
                    loose[choice.diameter, choice.depth] += 1
                joints.append(
                    dict(
                        parts=[i + 1, j + 1],
                        axis=axes[0],
                        xyz=(point - origin).round(5).tolist(),
                        diameter=choice.diameter,
                        depth=choice.depth,
                        loose=choice.mode == "dowel",
                    )
                )
    packs = list(_packs(loose, limit))
    sizes = [(p.top - p.low).round(6).tolist() for p in pieces] + [p["size"] for p in packs]
    existing = number(options.get("otherModels", 0), 0, MAX_MODELS, "Andre modeller")
    other_plates = number(options.get("otherPlates", 0), 0, MAX_PLATES, "Andre plader")
    if len(sizes) + existing > MAX_MODELS or any(np.any(np.array(size) > limit + EPS) for size in sizes):
        raise CutError("Opdelingen overstiger projektets grænser. Vælg større dele.")
    locations = pack(sizes, bed, options.get("occupied", []))
    plates = 1 + max(p[0] for p in locations)
    if plates + other_plates > MAX_PLATES:
        raise CutError(f"Projektet har plads til {MAX_PLATES} plader. Vælg større dele.")
    result = dict(
        nodes=nodes,
        count=len(pieces),
        limit=limit.tolist(),
        joints=joints,
        missing=missing,
        packs=packs,
        sizes=sizes,
        layout=locations,
        plates=plates,
    )
    result["signature"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result, pieces


def build(result, pieces):
    for i, piece in enumerate(pieces, 1):
        yield f"part{i:03}", piece.build()
    for i, batch in enumerate(result["packs"], 1):
        yield f"pack{i:03}", _batch(batch)

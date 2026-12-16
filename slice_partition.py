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

from slice_assembly import assembly, stamp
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
    marks: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)

    def __post_init__(self):
        self.low, self.high = bounds(self.solid)
        self.top = self.high.copy()
        self.box = abs(float(np.prod(self.high - self.low)) - self.solid.volume()) < 1e-8

    def aligned(self, axes):
        if axes not in self.sections:
            self.sections[axes] = horizontal(self.solid, axes)
        return self.sections[axes]

    def available(self, low, high):
        if np.any(self.low > low + EPS) or np.any(self.high < high - EPS):
            return False
        return not any(np.all(low < end) and np.all(high > start) for start, end in self.reserved)

    def encloses(self, probe, axes, side):
        return contains(self.solid, probe)

    def fits(self, axes, xyz, spec, side, region):
        if not self.available(*region):
            return False
        if self.box:
            return True
        length = spec.distance(side)
        start, end = (-length, 0) if side == "a" else (0, length)
        return self.encloses(placed(axes, xyz, spec.shape, spec.outer, start, end), axes, side)

    def build(self):
        solid = self.solid
        for op, socket in ((md.OpType.Subtract, True), (md.OpType.Add, False)):
            tools = [
                feature(axes, point, spec, side)
                for axes, point, spec, side in self.tools
                if spec.socket(side) == socket
            ]
            if socket:
                tools.extend(stamp(*mark) for mark in self.marks)
            if tools:
                solid = md.Manifold.batch_boolean([solid, *tools], op)
        return solid


def _separator(a, b):
    """Look for an empty plane between two existing, possibly tilted, shells.

    Project the closest point estimate onto the segment to the next support
    point of B - A. A positive minimum projection proves a separating plane.
    Always verify the gap against the original vertices, not a simplified mesh.
    """
    if a.volume() <= 0 or b.volume() <= 0:
        return None  # The inner wall of a hollow part isn't another object.
    av = a.to_mesh().vert_properties[:, :3].astype(float)
    bv = b.to_mesh().vert_properties[:, :3].astype(float)
    direction = bounds(b).mean(axis=0) - bounds(a).mean(axis=0)
    for _ in range(32):
        length = np.linalg.norm(direction)
        if length < 0.001:
            break
        normal = direction / length
        left = av[np.argmax(np.einsum("ij,j->i", av, normal))]
        right = bv[np.argmin(np.einsum("ij,j->i", bv, normal))]
        support = right - left
        if support @ normal > 0.002:
            return normal, float((left + right) @ normal / 2)
        delta = support - direction
        step = -(direction @ delta) / max(float(delta @ delta), 1e-12)
        direction += delta * min(1.0, max(0.0, step))
    return None


def _balanced(piece, limit, counts, grid=()):
    span = piece.high - piece.low
    axis = max(range(3), key=lambda k: (counts[k], span[k] / limit[k]))
    count = int(counts[axis])
    left = count // 2
    ideal = piece.low[axis] + span[axis] * left / count
    if not grid:
        return axis, ideal
    lower = piece.high[axis] - (count - left) * limit[axis]
    upper = piece.low[axis] + left * limit[axis]
    feasible = [x for x in grid[axis] if lower - EPS <= x <= upper + EPS]
    return axis, min(feasible, key=lambda x: abs(x - ideal), default=ideal)


def _protrusions(body, limit):
    """Mark thin projections that disappear into the main shape from other angles.

    An ear or a handle can look like part of one broad section in the direction
    of a proposed cut. Look for its detached cross sections on all three axes
    before splitting the object. Bound the work on highly fragmented surfaces.
    """
    low, high = bounds(body)
    margin = np.minimum(2.5, limit * 0.035)
    features = []
    for axis, u, v in AXES.values():
        local = horizontal(body, (axis, u, v))
        steps = min(48, max(24, math.ceil((high[axis] - low[axis]) * 24 / limit[axis])))
        pitch = (high[axis] - low[axis]) / steps
        for level in np.linspace(low[axis], high[axis], steps + 1)[1:-1]:
            islands = local.slice(level).decompose()
            if len(islands) < 2:
                continue
            main = max(part.area() for part in islands)
            for part in islands:
                if not 4 < part.area() < 0.75 * main:
                    continue
                start = np.zeros(3)
                end = np.zeros(3)
                start[u], start[v], end[u], end[v] = part.bounds()
                start[axis], end[axis] = level - pitch, level + pitch
                if np.all(end - start < 0.75 * limit):
                    features.append((start - margin, end + margin))
                    if len(features) >= 128:
                        return features
    return features


def _bands(piece, axis, features):
    """Project the features present in this branch into intervals to avoid."""
    ranges = sorted(
        (lo[axis], hi[axis])
        for lo, hi in features
        if np.all(hi > piece.low + EPS) and np.all(lo < piece.high - EPS)
    )
    merged = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _crosses(level, bands):
    return any(start + EPS < level < end - EPS for start, end in bands)


def _recess(piece, axis, low, high):
    """Prefer a seam in a local recess between two protrusions."""
    local = piece.aligned(AXES["xyz"[axis]])
    levels = np.linspace(low, high, 9)
    contours = np.array([local.slice(z).bounds() for z in levels])
    if not np.all(np.isfinite(contours)):
        return (low + high) / 2
    # Compare each silhouette with both neighbours in four directions. A
    # straight taper has no minimum, so keep its cut in the middle of the gap.
    margins = contours * [1, 1, -1, -1]
    inset = margins[1:-1] - np.maximum(margins[:-2], margins[2:])
    peak = np.max(inset, axis=1)
    if peak.max() < 0.1:
        return (low + high) / 2
    return levels[1 + np.argmax(peak)]


def _protect_middle(piece, axis, limit, features):
    """For three layers, try a wider centre covering the most exposed band.

    Where possible put its ends in the gaps *between* nearby details. Leave
    space for an integral connector without forcing another layer.
    """
    bands = _bands(piece, axis, features)
    if not bands:
        return None
    unit = limit[axis]
    low, high = piece.low[axis], piece.high[axis]
    index = max(range(len(bands)), key=lambda i: bands[i][1] - bands[i][0])
    start, end = bands[index]
    width = max(high - low - 2 * unit, unit - min(2, 0.04 * unit))
    first = (high + low - width) / 2
    if index:
        first = _recess(piece, axis, bands[index - 1][1], start)
    elif index + 1 < len(bands):
        first = _recess(piece, axis, end, bands[index + 1][0]) - width
    first = max(high - unit - width, min(first, low + unit))
    if first < start and first + width > end and min(first - low, high - first - width) > unit * 0.28:
        return first, first + width
    return None


def _split_point(piece, limit, counts, planes, prefer, features):
    """Score feasible sections and the bounding boxes on both sides.

    Uneven thirds can isolate an extremity that needs no further cuts. Prefer
    connected sections, avoid grazing small details and reuse neighbouring
    planes when doing so doesn't introduce extra pieces.
    """
    span = piece.high - piece.low
    if piece.box:
        return _balanced(piece, limit, counts, planes)
    vertices = piece.solid.to_mesh().vert_properties[:, :3]
    best = None
    for axis, u, v in AXES.values():
        count = int(counts[axis])
        if count < 2 or (prefer is not None and counts[prefer] >= 2 and axis != prefer):
            continue
        local = piece.aligned((axis, u, v))
        unit = limit[axis]
        bands = _bands(piece, axis, features)
        for left in sorted({count // 2, count - count // 2}):
            ideal = piece.low[axis] + span[axis] * left / count
            lower = max(piece.high[axis] - (count - left) * unit, ideal - 0.34 * unit)
            upper = min(piece.low[axis] + left * unit, ideal + 0.34 * unit)
            shared = [x for x in planes[axis] if lower <= x <= upper]
            # Try both sides of a fragile band, allowing one extra piece when
            # every minimum-count solution would bisect the same small feature.
            edges = [
                x
                for band in bands
                for x in band
                if abs(x - ideal) < 0.45 * unit
                and piece.low[axis] + unit * 0.28 < x < piece.high[axis] - unit * 0.28
            ]
            # If no two-way cut can avoid a projection, move the extra
            # seam clear of its stem as well as its detached cross section.
            if (
                count == 2
                and any(lo < lower and hi > upper for lo, hi in bands)
                and len(local.slice(ideal).decompose()) > 1
            ):
                edges = [x + np.sign(x - ideal) * 0.065 * unit for x in edges]
            levels = [*shared, ideal, *np.linspace(lower, upper, 9), *edges]
            for level in dict.fromkeys(levels):
                section = local.slice(level)
                area = section.area()
                cost = 0.35 * abs(level - ideal) / unit
                if area > 0:
                    if _crosses(level, bands):
                        cost += 7
                    islands = section.decompose()
                    cost += 1.8 * (len(islands) - 1)
                    cost += 2.5 * sum(island.area() < 36 for island in islands)
                    cost += 0.65 * area / (span[u] * span[v])
                    distance = min((abs(level - x) for x in planes[axis]), default=unit)
                    if distance < EPS:
                        cost -= 0.45
                    elif distance < unit * 0.16:
                        cost += 1.6
                else:
                    cost -= 1
                # A child can shrink on either of the transverse axes. Include
                # the interpolated rim so sparse triangles aren't underestimated.
                footprint = np.array(section.bounds()).reshape(2, 2) if area > 0 else None
                below = vertices[:, axis] < level
                for mask, depth in ((below, level - piece.low[axis]), (~below, piece.high[axis] - level)):
                    points = vertices[mask][:, [u, v]]
                    if footprint is not None:
                        points = np.concatenate((points, footprint))
                    if len(points):
                        n = math.ceil((depth - EPS) / unit)
                        extent = np.ptp(points, axis=0)
                        cost += n * np.prod(np.maximum(1, np.ceil((extent - EPS) / limit[[u, v]])))
                score = (cost, -count, axis, level)
                if best is None or score < best:
                    best = score
    return best[2:]


def _empty_gap(piece):
    """Separate detached limbs without cutting through any more material.

    A crosscut of a fork can leave multiple independent tips within the same
    size limit. Give each its own part, contact pair and number. Include
    internal cavity boundaries when looking for a completely empty interval.
    """
    if piece.box:
        return None
    shells = piece.solid.decompose()
    if sum(s.volume() > 0 for s in shells) < 2:
        return None
    boxes = np.array([bounds(s) for s in shells])
    options = []
    for axis in range(3):
        ordered = boxes[boxes[:, 0, axis].argsort(), :, axis]
        for k, (start, end) in enumerate(
            zip(np.maximum.accumulate(ordered[:-1, 1]), ordered[1:, 0], strict=True), 1
        ):
            if end - start > 2 * EPS:
                options.append((abs(2 * k - len(boxes)), start - end, axis, (start + end) / 2))
    if not options:
        raise CutError(
            "Et snit efterlader flere løse stykker, der ikke kan adskilles sikkert. Justér målene eller rotér modellen."
        )
    return min(options)[2:]


def contacts_at(pieces, contacts, first, mid, axis, level):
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


def _tree(body, limit, choose, *, separate=False):
    """Split only occupied volumes and re-measure both children at every cut."""
    origin = bounds(body)[0]
    nodes, pieces, contacts = [], [], []

    def visit(solid, path):
        if len(pieces) >= MAX_PIECES or path.bit_length() > 25:
            raise CutError(f"For mange dele. Øg målene, så der højst dannes {MAX_PIECES} dele.")
        here = len(nodes)
        nodes.append(None)
        piece = Piece(solid)
        counts = np.ceil((piece.high - piece.low - EPS) / limit).astype(int)
        first = len(pieces)
        if max(counts) <= 1:
            gap = _empty_gap(piece) if separate and path != 1 else None
            if gap is None:
                pieces.append(piece)
                nodes[here] = [-1, first, 0, 0]
                return here
            axis, level = gap
        else:
            axis, level = choose(piece, counts, path)
        piece.sections.clear()
        upper, lower = solid.split_by_plane(np.eye(3)[axis], level)
        if any(p.status() != md.Error.NoError or p.is_empty() or p.volume() <= 0 for p in (lower, upper)):
            raise CutError("Et snit gav en ugyldig del. Justér målene, eller reparér modellen.")
        left = visit(lower, path * 2)
        mid = len(pieces)
        right = visit(upper, path * 2 + 1)
        nodes[here] = [axis, round(float(level - origin[axis]), 6), left, right]
        contacts_at(pieces, contacts, first, mid, axis, level)
        return here

    visit(body, 1)
    return pieces, nodes, contacts


def _material_count(piece):
    if piece.box:
        return 1
    return sum(shell.volume() > 0 for shell in piece.solid.decompose())


def _score(candidate, limit, joint):
    pieces, nodes, contacts = candidate
    cost = len(pieces)
    # Closely spaced seams on neighbouring pieces leave thin contact strips.
    # A shared plane has no penalty.
    for k in range(3):
        gaps = np.diff(sorted({x for axis, x, _, _ in nodes if axis == k}))
        cost += np.maximum(0, 1 - gaps / (0.2 * limit[k])).sum()
    volume = float(np.prod(limit))
    for piece in pieces:
        # An enclosed void has negative volume and travels with its shell.
        cost += MAX_PIECES * max(0, _material_count(piece) - 1)
        cost += max(0.0, 1.0 - piece.solid.volume() / (0.025 * volume))
    clearance = 0.75 + joint.wall + joint.gap if joint else 1
    for i, j, axes, level in contacts:
        a, b = pieces[i], pieces[j]
        section = a.aligned(axes).slice(level - 0.0001) ^ b.aligned(axes).slice(level + 0.0001)
        area = section.area()
        if area <= 1e-6:
            continue
        cost += 0.06 + 0.08 * area / (limit[axes[1]] * limit[axes[2]])
        if section.offset(-clearance, circular_segments=12).area() < 1:
            cost += 1.2
    return cost


def _optimize(body, limit, joint):
    # Evaluate alternatives cheaply. Only the axis choices and plane locations
    # survive. Every exported surface and plug is cut from the full input.
    if max(np.ptp(bounds(body), axis=0) - limit) <= EPS or Piece(body).box:
        return _tree(body, limit, lambda p, n, _: _balanced(p, limit, n))
    proxy = body.simplify(min(0.25, min(limit) / 400)) if body.num_tri() > 20000 else body
    if proxy.is_empty() or proxy.status() != md.Error.NoError:
        proxy = body
    low, high = bounds(proxy)
    counts = np.ceil((high - low - EPS) / limit).astype(int)
    if max(counts) > MAX_PIECES:
        return _tree(body, limit, lambda p, n, _: _balanced(p, limit, n), separate=True)
    grid = [np.linspace(l, h, count + 1)[1:-1] for l, h, count in zip(low, high, counts, strict=True)]
    features = _protrusions(proxy, limit)
    best, cuts = math.inf, {}
    choices = [("grid", None), (None, None)]
    if np.prod(counts) <= 64:
        # Give the longest detail first choice of a full middle layer.
        longest = None
        if features:
            extent = np.max([(hi - lo) / limit for lo, hi in features], axis=0)
            longest = int(np.argmax(extent))
        for axis, count in enumerate(counts):
            if count > 1 and sum(counts > 1) > 1:
                choices.append((axis, None))
            if (
                count == 3
                and axis == longest
                and (pair := _protect_middle(Piece(proxy), axis, limit, features))
            ):
                choices.append((axis, pair))
    for preference, pair in choices:
        planes = [[], [], []]
        trial = {}

        def choose(piece, n, path, preference=preference, pair=pair, planes=planes, trial=trial):
            if pair and path in (1, 3) and n[preference] > 1:
                axis, pos = preference, pair[int(path == 3)]
            elif preference == "grid":
                axis, pos = _balanced(piece, limit, n, grid)
            else:
                axis, pos = _split_point(piece, limit, n, planes, preference, features)
            planes[axis].append(pos)
            left = math.ceil((pos - piece.low[axis] - EPS) / limit[axis])
            right = math.ceil((piece.high[axis] - pos - EPS) / limit[axis])
            trial[path] = (axis, pos, left, right, _crosses(pos, _bands(piece, axis, features)))
            return axis, pos

        try:
            candidate = _tree(proxy, limit, choose)
        except CutError:
            continue
        score = _score(candidate, limit, joint) + 4 * sum(cut[-1] for cut in trial.values())
        if score < best:
            best, cuts = score, trial
        del candidate

    def replay(piece, n, path):
        if path not in cuts:
            return _balanced(piece, limit, n)
        axis, pos, left, right, _ = cuts[path]
        if n[axis] < 2:
            return _balanced(piece, limit, n)
        if n[axis] > left + right or not piece.low[axis] + EPS < pos < piece.high[axis] - EPS:
            return _balanced(piece, limit, n)
        lower = piece.high[axis] - right * limit[axis]
        upper = piece.low[axis] + left * limit[axis]
        return axis, min(max(pos, lower), upper)

    # Once the topology is chosen, widen cramped contacts at T-junctions.
    # Moving the common terminal plane preserves alignment between neighbours.
    # Compare contact area after reserving a wall and room for the strokes.
    def contact_cost(candidate):
        parts, _, contacts = candidate
        cost = 0.0
        margin = 2.5 + (joint.wall if joint else 1)
        for i, j, axes, level in contacts:
            section = parts[i].aligned(axes).slice(level - 0.0001) ^ parts[j].aligned(axes).slice(
                level + 0.0001
            )
            if section.area() > 1e-6:
                land = section.offset(-margin, circular_segments=12).area()
                cost += max(0.0, 1 - land / 36)
        return cost

    def adjusted(fraction, shifts):
        def choose(piece, n, path):
            axis, x = replay(piece, n, path)
            if sum(n) != 4 or path not in cuts:
                return axis, x
            ideal = (piece.low[axis] + piece.high[axis]) / 2
            key = (axis, round(cuts[path][1], 3))
            bands = _bands(piece, axis, features)
            if key not in shifts and abs(x - ideal) > limit[axis] * 0.12:
                target = x + (ideal - x) * fraction
                for lower, upper in bands:
                    if lower < target < upper:
                        target = lower if x < lower else upper
                shifts[key] = target
            target = shifts.get(key, x)
            if piece.high[axis] - limit[axis] < target < piece.low[axis] + limit[axis] and not _crosses(
                target, bands
            ):
                return axis, target
            return axis, x

        return choose

    chosen = replay
    if cuts and len(cuts) <= 64:
        result = _tree(proxy, limit, replay)
        tight = contact_cost(result)
        if tight:
            best = _score(result, limit, joint) + 2 * tight
            for fraction in (0.25, 0.5, 0.6, 0.75, 1):
                shifts = {}
                move = adjusted(fraction, shifts)
                try:
                    candidate = _tree(proxy, limit, move)
                except CutError:
                    continue
                if not shifts:
                    break
                score = _score(candidate, limit, joint) + 2 * contact_cost(candidate)
                if score < best:
                    chosen, best = move, score
                del candidate
        del result
    return _tree(body, limit, chosen, separate=True)


def partition(body, limit, joint=None):
    if body.volume() > MAX_PIECES * float(np.prod(limit)) + EPS:
        raise CutError(f"Modellen kræver flere end {MAX_PIECES} dele. Øg målene.")
    origin, top = bounds(body)
    if np.any(top - origin > limit + EPS) and not Piece(body).box:
        shells = body.decompose()
        if len(shells) == 2 and (plane := _separator(*shells)):
            normal, level = plane
            nodes = [[3, round(float(level - origin @ normal), 6), 1, 0, *normal.tolist()]]
            pieces, contacts = [], []
            for index, shell in enumerate(shells):
                branch, subtree, joins = _optimize(shell, limit, joint)
                start = len(pieces)
                child = len(nodes)
                nodes[0][index + 2] = child
                offset = bounds(shell)[0] - origin
                for axis, position, left, right in subtree:
                    if axis < 0:
                        nodes.append([-1, start + position, 0, 0])
                    else:
                        nodes.append(
                            [axis, round(float(position + offset[axis]), 6), left + child, right + child]
                        )
                pieces.extend(branch)
                contacts.extend((start + i, start + j, axes, h) for i, j, axes, h in joins)
            if len(pieces) > MAX_PIECES:
                raise CutError(f"Modellen kræver flere end {MAX_PIECES} dele. Øg målene.")
            return pieces, nodes, contacts
        del shells
    return _optimize(body, limit, joint)


def _connect(a, b, axes, level, spec, limit, remaining, section, engrave):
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
        section=section,
        reserve_label=engrave,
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


def plan(body, options, *, staged=None):
    limit = _dimensions(options.get("size"), "maksimal delstørrelse")
    bed = _dimensions(options.get("bed"), "printerens byggevolumen")
    limit = np.minimum(limit, bed)
    mode = options.get("mode", "plug")
    if mode not in ("plug", "dowel", "none"):
        raise CutError("Vælg en gyldig samling.")
    spec = None
    if mode != "none":
        spec = Joint.read({**options, "shape": "round", "side": "a", "mode": mode}, auto=True)
    if staged:
        pieces, nodes, contacts = staged.partition(limit)
        origin = staged.origin
    else:
        pieces, nodes, contacts = partition(body, limit, spec)
        origin = bounds(body)[0]
    joints, loose, missing = [], Counter(), []
    faces = {}
    engrave = options.get("engrave", mode != "none")
    if type(engrave) is not bool:
        raise CutError("Vælg, om samlenumre skal indgraveres.")
    wall = spec.wall if spec else number(options.get("wall", 1), 1, 10, "Kantafstand")
    for index, (i, j, axes, level) in enumerate(contacts, 1):
        if staged:
            staged.report(
                39 + int(22 * index / len(contacts)),
                f"Beregner samlinger · {index} af {len(contacts)}",
            )
        section = pieces[i].aligned(axes).slice(level - 0.0001) ^ pieces[j].aligned(axes).slice(
            level + 0.0001
        )
        if section.is_empty() or section.area() < 1e-6:
            continue
        first = len(joints)
        if spec:
            pins, _ = _connect(
                pieces[i],
                pieces[j],
                axes,
                level,
                spec,
                limit,
                MAX_JOINTS - len(joints),
                section,
                engrave,
            )
            if not pins:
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
        faces[i + 1, j + 1] = (axes, level, section, list(range(first, len(joints))))
    instructions = assembly(
        nodes,
        pieces,
        origin,
        faces,
        joints,
        engrave,
        wall,
        progress=staged.report if staged else None,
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
        assembly=instructions,
        count=len(pieces),
        limit=limit.tolist(),
        joints=joints,
        missing=missing,
        packs=packs,
        sizes=sizes,
        layout=locations,
        plates=plates,
    )
    if staged:
        result.update(staged=True, islands=staged.islands)
    result["signature"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result, pieces


def build(result, pieces):
    for i, piece in enumerate(pieces, 1):
        yield f"part{i:03}", piece.build()
    for i, batch in enumerate(result["packs"], 1):
        yield f"pack{i:03}", _batch(batch)

"""Plan and materialize an adaptive split in print coordinates.

The partition tree also drives the WebGL preview. All coordinates returned to
the browser are relative to the selected model's lower bounding-box corner.
"""

import hashlib
import itertools
import json
import math
from collections import Counter
from dataclasses import dataclass, field, replace

import manifold3d as md
import numpy as np

import slice_planner as planner
import slice_rows as rows
import slice_seams as seams
from slice_assembly import NO_LABEL_ROOM, assembly, minimum_footprint, reserve_numbers, stamp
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
from slice_planes import (
    Incline,
    coordinates,
    cut_node,
    describe,
    direction,
    frame,
    normal,
    transform_box,
)

# A full binary tree uses 2*N - 1 texels in the split preview.
MAX_PIECES = 512
MAX_JOINTS = 4096
EPS = 1e-5


def _dimensions(raw, label):
    if not isinstance(raw, list) or len(raw) != 3:
        raise CutError(f"Angiv X, Y og Z for {label}.")
    return np.array([number(n, 1, 2000, label) for n in raw])


def check_volume(volume, limit):
    # Even perfect rectangular pieces cannot hold more than this volume.
    minimum = math.ceil(volume / float(np.prod(limit + EPS)))
    if minimum > MAX_PIECES:
        raise CutError(
            f"Modellens volumen kræver mindst {minimum} dele ved de valgte mål. "
            f"Grænsen er {MAX_PIECES} dele. Øg de maksimale mål."
        )


@dataclass
class Piece:
    solid: md.Manifold
    tools: list = field(default_factory=list)
    reserved: list = field(default_factory=list)
    marks: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)

    def __post_init__(self):
        self.low, self.high = bounds(self.solid)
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
        tools = [feature(axes, point, spec, side) for axes, point, spec, side in self.tools]
        tools.extend(stamp(*mark) for mark in self.marks)
        return md.Manifold.batch_boolean([solid, *tools], md.OpType.Subtract) if tools else solid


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
    lower, upper = planner.cut_window(piece, axis, limit, left, count - left)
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
                    if section.num_contour() > 1 and planner.Rim.measure(section.to_polygons()).pocket:
                        cost += 2.5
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
                        if depth < planner.MIN_PART - EPS or planner.undersized(extent):
                            cost += MAX_PIECES
                        cost += n * np.prod(np.maximum(1, np.ceil((extent - EPS) / limit[[u, v]])))
                score = (cost, -count, axis, level)
                if best is None or score < best:
                    best = score
    return best[2:]


def material_shells(solid):
    """Find separate printed pieces without editing the source surface.

    A disconnected triangle fan in a scan can lie in the material of the
    surrounding part. Its volume grows cubically when scaled, but it never
    becomes a separate print. Test actual overlap in finished coordinates.
    Keep inward-facing cavity walls in the test so an object floating in a
    hollow model is still caught. A bounding box alone cannot prove overlap.
    """
    return _material_shells(solid.decompose())


def _material_shells(shells, *, reviewing=False):
    positive = [s for s in shells if s.volume() > 0]
    if len(positive) < 2:
        return positive
    main, details = [], []
    for shell in positive:
        low, high = bounds(shell)
        # Coplanar cut triangles can sum to a tiny positive signed volume.
        # A shell with exactly zero extent encloses no printed material.
        if np.any(high == low):
            continue
        (details if planner.undersized(high - low) else main).append(shell)
    if not main or not details:
        return main or details
    host = planner.shell_mesh(main + [s for s in shells if s.volume() < 0])
    if host.status() != md.Error.NoError:
        if reviewing:
            raise planner.NoRoom(planner.MINIMUM_ERROR)
        return positive
    for detail in details:
        overlap = host ^ detail
        if reviewing and overlap.status() != md.Error.NoError:
            raise planner.NoRoom(planner.MINIMUM_ERROR)
        if overlap.status() != md.Error.NoError or overlap.volume() <= 0:
            main.append(detail)
    return main


def _private_walls(walls, keep):
    """Prove that pinched inner faces belong to the proposed fragments.

    Reindex exact XYZ coordinates across the separate surfaces. A shared
    edge with the fragment is required, and even a single corner in the
    retained geometry makes the association ambiguous.
    """
    owners = list(dict.fromkeys(walls.values()))
    surfaces = [*walls, *owners, *keep]
    points = [s.to_mesh64().vert_properties[:, :3] for s in surfaces]
    xyz = np.vstack(points)
    xyz[xyz == 0] = 0
    _, indices = np.unique(xyz.view("V24").ravel(), return_inverse=True)
    groups = np.split(indices, np.cumsum([len(p) for p in points[:-1]]))
    vertices = dict(zip(surfaces, groups, strict=True))
    if np.intersect1d(np.concatenate(groups[: len(walls)]), np.concatenate(groups[-len(keep) :])).size:
        return False

    def edges(shell):
        a = vertices[shell][shell.to_mesh64().tri_verts]
        b = np.roll(a, -1, axis=1)
        return np.minimum(a, b) * len(indices) + np.maximum(a, b)

    boundaries = {s: edges(s) for s in owners}
    return all(np.intersect1d(edges(wall), boundaries[owner]).size for wall, owner in walls.items())


def review_fragments(solid, origin, planes=()):
    """Propose omitting detached undersized source shells, never cut-offs.

    Every newly detached tip touches an ancestor plane. Keep all such tips
    for replanning, as well as embedded detail and inward-facing cavities.
    The user must approve the exact proposed omissions before export.
    """
    shells = solid.decompose()
    material = _material_shells(shells, reviewing=True)
    if len(material) < 2:
        return solid, material, []
    small = [s for s in material if planner.undersized(np.ptp(bounds(s), axis=0))]
    if not small:
        return solid, material, []
    for shell in small:
        low, high = bounds(shell)
        if any(isinstance(k, Incline) or low[k] - EPS <= h <= high[k] + EPS for k, h in planes):
            # Report the fragment the planner can actually reattach first,
            # even if a separate source chip precedes it in this same leaf.
            return solid, [shell] + [s for s in material if s is not shell], []
    if len(small) == len(material):
        return solid, material, []
    omitted = []
    cavities = [(s, *bounds(s)) for s in shells if s.volume() < 0]
    walls = {}
    for shell in small:
        low, high = bounds(shell)
        for wall, a, b in cavities:
            if np.all(a >= low - EPS) and np.all(b <= high + EPS):
                if wall in walls:
                    return solid, material, []
                walls[wall] = shell
        omitted.append((np.array([low, high]) - origin).round(6).tolist())
    excluded = set(small).union(walls)
    keep = [s for s in shells if s not in excluded]
    if walls and not _private_walls(walls, keep):
        return solid, material, []
    clean = planner.shell_mesh(keep)
    if clean.status() != md.Error.NoError or clean.is_empty() or clean.volume() <= 0:
        return solid, material, []
    return clean, material_shells(clean), omitted


def _empty_gap(piece):
    """Separate detached limbs without cutting through any more material.

    A crosscut of a fork can leave multiple independent tips within the same
    size limit. Give each its own part, contact pair and number. Include
    internal cavity boundaries when looking for a completely empty interval.
    """
    if piece.box:
        return None
    if len(material_shells(piece.solid)) < 2:
        return None
    shells = piece.solid.decompose()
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
        raise planner.NoRoom(
            "Et snit efterlader flere løse stykker, der ikke kan adskilles sikkert. Justér målene eller rotér modellen."
        )
    return min(options)[2:]


def contacts_at(pieces, contacts, first, mid, axis, level):
    axes = frame(axis)
    boxes = [bounds(piece.aligned(axes)) for piece in pieces[first:]]
    for i, (start, high) in enumerate(boxes[: mid - first], first):
        if abs(high[2] - level) > EPS:
            continue
        for j, (low, top) in enumerate(boxes[mid - first :], mid):
            if abs(low[2] - level) < EPS and np.all(
                np.minimum(high, top)[:2] - np.maximum(start, low)[:2] > EPS
            ):
                contacts.append((i, j, axes, level))


def _tree(body, limit, choose, *, separate=False, splits=None, required=()):
    """Split only occupied volumes and re-measure both children at every cut."""
    origin = bounds(body)[0]
    nodes, pieces, contacts = [], [], []

    def visit(solid, path):
        if len(pieces) >= MAX_PIECES or path.bit_length() > 25:
            raise planner.NoRoom(f"For mange dele. Øg målene, så der højst dannes {MAX_PIECES} dele.")
        here = len(nodes)
        nodes.append(None)
        piece = Piece(solid)
        counts = np.ceil((piece.high - piece.low - EPS) / limit).astype(int)
        first = len(pieces)
        if max(counts) <= 1 and path not in required:
            gap = _empty_gap(piece) if separate and path != 1 else None
            if gap is None:
                pieces.append(piece)
                nodes[here] = [-1, first, 0, 0]
                return here
            axis, level = gap
        else:
            axis, level = choose(piece, counts, path)
        piece.sections.clear()
        # A local engraving adjustment leaves most branches unchanged.
        # Reuse a split only for the identical parent and plane. Overwrite
        # the previous entry so trials cannot accumulate whole mesh trees.
        previous = splits.get(path) if splits is not None else None
        if previous and previous[0] is solid and previous[1:3] == (axis, level):
            upper, lower = previous[3:]
        else:
            upper, lower = solid.split_by_plane(normal(axis), level)
            if splits is not None:
                splits[path] = solid, axis, level, upper, lower
        if any(p.status() != md.Error.NoError or p.is_empty() or p.volume() <= 0 for p in (lower, upper)):
            raise planner.NoRoom("Et snit gav en ugyldig del. Justér målene, eller reparér modellen.")
        left = visit(lower, path * 2)
        mid = len(pieces)
        right = visit(upper, path * 2 + 1)
        nodes[here] = cut_node(axis, level, origin, left, right)
        contacts_at(pieces, contacts, first, mid, axis, level)
        return here

    try:
        visit(body, 1)
    finally:
        # Release the recursive closure and its native meshes immediately,
        # including after a rejected trial.
        visit = None
    return pieces, nodes, contacts


def _material_count(piece):
    if piece.box:
        return 1
    return len(material_shells(piece.solid))


def _contact(a, b, axes, level):
    """Intersect the two interior sections just behind a mating plane.

    Two panels meeting at an edge can appear to overlap by a sliver when
    either adjacent cut is inclined. Ignore contact within the sampling
    tolerance. A real narrow land still needs an explicit plug warning.
    """
    inset = 0.0001
    section = a.aligned(axes).slice(level - inset) ^ b.aligned(axes).slice(level + inset)
    if section.area() <= 1e-6 or section.offset(-2 * inset, circular_segments=4).is_empty():
        return None
    return section


def _score(candidate, limit, joint, *, check_land=False, labels=None):
    pieces, nodes, contacts = candidate
    cost = len(pieces)
    # Closely spaced seams on neighbouring pieces leave thin contact strips.
    # A shared plane has no penalty.
    for k in range(3):
        gaps = np.diff(sorted({row[1] for row in nodes if row[0] == k}))
        cost += np.maximum(0, 1 - gaps / (0.2 * limit[k])).sum()
    volume = float(np.prod(limit))
    for piece in pieces:
        # An enclosed void has negative volume and travels with its shell.
        cost += MAX_PIECES * max(0, _material_count(piece) - 1)
        if planner.undersized(piece.high - piece.low):
            cost += MAX_PIECES * MAX_PIECES
        cost += max(0.0, 1.0 - piece.solid.volume() / (0.025 * volume))
    clearance = 0.75 + joint.wall + joint.gap if joint else 1
    for i, j, axes, level in contacts:
        a, b = pieces[i], pieces[j]
        section = _contact(a, b, axes, level)
        if section is None:
            continue
        area = section.area()
        if labels is not None:
            labels.measure(i, j, a, b, axes, level, section)
        if check_land:
            cost += _land_cost(section, joint)
        _, u, v = frame(axes.axis) if isinstance(axes, Incline) else axes
        cost += 0.06 + 0.08 * area / (limit[u] * limit[v])
        if section.offset(-clearance, circular_segments=12).area() < 1:
            cost += 1.2
    return cost


def _land_cost(section, joint):
    if section is None:
        return 0
    # Prefer few substantial contact patches, with room for a wall and
    # several strokes of a shared number even after the pins are placed.
    margin = 2.2 + (joint.wall if joint else 1)
    land = section.offset(-margin, circular_segments=12).area()
    return 0.09 + 1.5 * max(0.0, 1 - land / 22) + (1.0 if land < EPS else 0.0)


def _refine(candidate, tips, limit, joint, margin, features=()):
    """Compare local rotations against the actual neighbouring contact patches.

    A shorter seam across one part can create a narrow strip on a neighbour.
    Recut the two children on the analysis mesh and include all such contacts
    in the decision, also for neighbours that have already been adjusted.
    """
    parts, nodes, contacts = candidate
    parts = list(parts)
    pairs, mates = {}, {}

    def walk(index, path):
        k, _, i, j = nodes[index][:4]
        if k < 0:
            return
        if path in tips and nodes[i][0] == nodes[j][0] == -1:
            a, b = nodes[i][1], nodes[j][1]
            pairs[path] = a, b
            mates[a] = b
            mates[b] = a
        else:
            walk(i, path * 2)
            walk(j, path * 2 + 1)

    walk(0, 1)
    walk = None
    changed = {}
    budget = 120
    for path, (a, b) in pairs.items():
        piece, k, z = tips[path]
        if piece.box or budget <= 0:
            continue
        adjacent = set()
        for i, j, axes, h in contacts:
            if (i, j) == (a, b):
                continue
            if i in (a, b) or j in (a, b):
                first = i in (a, b)
                other = j if first else i
                adjacent.add((other, axes, h, first))
                if other in mates:
                    adjacent.add((mates[other], axes, h, first))

        def land(children, axis, level, adjacent=adjacent):
            cost = _land_cost(_contact(*children, frame(axis), level), joint)
            for other, axes, h, first in sorted(adjacent):
                for child in children:
                    x, y = (child, parts[other]) if first else (parts[other], child)
                    cost += _land_cost(_contact(x, y, axes, h), joint)
            return cost

        old = land((parts[a], parts[b]), k, z)
        if any(planner.undersized(p.high - p.low) for p in (parts[a], parts[b])):
            old += MAX_PIECES
        narrow = old >= 1.5
        choices = list(planner.alternatives(piece, k, z, limit, margin, features, shift=narrow))
        if not choices:
            continue
        initial = choices[0][0]
        ranked = sorted(choices[1:], key=lambda row: row[0])
        best = 0.12
        for price, axis, level in ranked[:16]:
            if budget <= 0 or initial - price + old < best or (not narrow and initial - price < 0.12):
                break
            budget -= 1
            right, left = piece.solid.split_by_plane(normal(axis), level)
            if any(s.status() != md.Error.NoError or s.is_empty() or s.volume() <= 0 for s in (left, right)):
                continue
            children = Piece(left), Piece(right)
            if any(
                planner.undersized(p.high - p.low)
                or np.any(p.high - p.low > limit + EPS)
                or _material_count(p) != 1
                for p in children
            ):
                continue
            gain = initial - price + old - land(children, axis, level)
            if gain > best:
                best = gain
                if isinstance(axis, Incline):
                    changed[path] = planner.Cut(k, z, 1, 1, planner.TiltedCut.at(piece, axis, level, z))
                else:
                    changed[path] = planner.Cut(k, level, 1, 1)
                parts[a], parts[b] = children
    return changed


def _planned_tree(body, limit, cuts, *, separate=False, splits=None, scheduled=False):
    def replay(piece, counts, path):
        cut = cuts.get(path)
        if cut is None or (not scheduled and counts[cut.axis] != cut.before + cut.after):
            return _balanced(piece, limit, counts)
        k, z = cut.straight(piece, limit)
        return cut.tilt.resolve(piece, z) if cut.tilt else (k, z)

    return _tree(body, limit, replay, separate=separate, splits=splits, required=cuts if scheduled else ())


def _align_nearby(body, cuts, limit, joint):
    """Try removing narrow strips between almost aligned rows.

    Two adjacent rows can choose different levels that each fit locally.
    Move each close pair by equal amounts, keeping repeated levels together.
    Evaluate one extra layout on the analysis mesh. A move can cost a part
    or detach a corner elsewhere, even if it helps the original two rows.
    """
    replacements = {}
    for k in range(3):
        levels = sorted({c.level for c in cuts.values() if c.axis == k and c.tilt is None})
        gaps = sorted((b - a, a, b) for a, b in itertools.pairwise(levels))
        for gap, a, b in gaps:
            if gap > min(6, limit[k] * 0.1):
                break
            if gap > EPS and (k, a) not in replacements and (k, b) not in replacements:
                replacements[k, a] = replacements[k, b] = (a + b) / 2
    if not replacements:
        return cuts
    aligned = {
        path: replace(c, level=replacements[c.axis, c.level])
        if c.tilt is None and (c.axis, c.level) in replacements
        else c
        for path, c in cuts.items()
    }
    try:
        before = _planned_tree(body, limit, cuts)
        after = _planned_tree(body, limit, aligned)
    except CutError:
        return cuts
    if len(after[0]) <= len(before[0]) and _score(after, limit, joint, check_land=True) < _score(
        before, limit, joint, check_land=True
    ):
        return aligned
    return cuts


def _fit_numbers(
    body, cuts, limit, joint, wall, nozzle, margin=0, report=None, *, precise=False, allowance=0
):
    """Replan tight joints as groups, measuring all affected neighbours."""
    splits = {}

    def evaluate(trial):
        candidate = _planned_tree(body, limit, trial, splits=splits)
        labels = seams.Labels(wall, nozzle, precise=precise, allowance=allowance)
        score = _score(candidate, limit, joint, check_land=True, labels=labels)
        rank = len(labels.tight), len(candidate[0]), labels.shortfall, labels.cost + score
        return rank, seams.Layout(candidate, trial, limit), labels

    try:
        best, layout, labels = evaluate(cuts)
        if precise and labels.tight:
            aligned = layout.align()
            if aligned:
                cuts = {**cuts, **aligned}
                best, layout, labels = evaluate(cuts)
    except CutError:
        return cuts, math.inf
    if not labels.tight:
        return cuts, 0
    original = layout
    budget = 72
    seen = {tuple(sorted(cuts.items()))}
    while labels.tight and budget:
        if report:
            report(10, "Finder snit med plads til samlenumre")
        for batch in layout.proposals(labels.tight, precise=precise):
            winner = None
            for changes in batch:
                trial = {**cuts, **changes}
                key = tuple(sorted(trial.items()))
                if key in seen:
                    continue
                seen.add(key)
                budget -= 1
                try:
                    value, placement, space = evaluate(trial)
                    improved = value[:3] < best[:3] if precise else value < best
                    if improved and value[1] <= best[1] and value[-1] < best[-1] + MAX_PIECES / 2:
                        best, winner = value, (trial, placement, space)
                        if precise and len(space.tight) < len(labels.tight):
                            break
                except CutError:
                    pass
                if not budget:
                    break
            if winner:
                cuts, layout, labels = winner
                break
            if not budget:
                break
        else:
            break
    if margin and (changes := layout.protect_alignment(original, margin / 2)):
        trial = {**cuts, **changes}
        try:
            value, _, _ = evaluate(trial)
            if value[0] <= best[0] and value[1] <= best[1] and value[-1] < best[-1] + MAX_PIECES / 2:
                return trial, value[0]
        except CutError:
            pass
    return cuts, len(labels.tight)


def numbered_cuts(body, cuts, limit, joint, wall, nozzle, margin, report, detail):
    """Try alternate alignments if the first arrangement leaves thin contacts."""
    revised, remaining = _fit_numbers(body, cuts, limit, joint, wall, nozzle, margin, report)
    if not remaining:
        return revised
    low, high = bounds(body)
    counts = np.maximum(1, np.ceil((high - low - EPS) / limit).astype(int))
    order = tuple(
        sorted((k for k in range(3) if counts[k] > 1), key=lambda k: -(high[k] - low[k]) / limit[k])
    )
    best = math.inf
    seed = cuts
    for k in order[1:]:
        if counts[k] < 3:
            continue
        shared = planner.shared_levels(low, high, limit, counts, order[0], align_ends=True, flush=k)
        search = planner.Planner(limit, order, margin, shared)
        try:
            candidate = _tree(body, limit, search)
            search.cuts.update(_refine(candidate, search.terminal, limit, joint, margin))
            choice = _align_nearby(body, search.cuts, limit, joint)
            labels = seams.Labels(wall, nozzle)
            score = _score(_planned_tree(body, limit, choice), limit, joint, check_land=True, labels=labels)
        except CutError:
            continue
        score += labels.cost + 4 * len(labels.tight)
        if score < best:
            best, seed = score, choice
    fine = detail()
    model = fine[0] if fine else body
    # Give the detailed mesh some allowance for simplification. Only the
    # final placement on the original can determine the exact minimum.
    adjusted, missing = _fit_numbers(
        model, seed, limit, joint, wall, nozzle, report=report, precise=True, allowance=0.15
    )
    return adjusted if missing <= remaining else revised


def row_seeds(model, limit, pitch, joint):
    """Compare axis orders before committing the source to long rows.

    The first pass leaves one dimension unrestricted. Rank using the width
    of the shared faces and the number of disconnected projections. Keep
    alternative orders for details lost during simplification.
    """
    low, high = bounds(model)
    span = high - low
    counts = np.maximum(1, np.ceil((span - EPS) / limit).astype(int))
    axes = tuple(sorted((k for k in range(3) if counts[k] > 1), key=lambda k: -span[k] / limit[k]))
    if len(axes) < 2:
        return [(axes[0], {})] if axes else []
    ranked = []
    seen = set()
    for align in (None, True, False):
        anchors = None
        if align is not None:
            anchors = planner.shared_levels(low, high, limit, counts, axes[0], align_ends=align)
        for order in itertools.permutations(axes):
            axis = order[-1]
            partial = limit.copy()
            partial[axis] = span[axis] + 1
            search = planner.Planner(limit, order, pitch, anchors)
            try:
                pieces, _, contacts = _tree(model, partial, search)
            except CutError:
                continue
            key = axis, tuple(search.cuts.items())
            if key in seen:
                continue
            seen.add(key)
            loose = sum(max(0, _material_count(piece) - 1) for piece in pieces)
            small = sum(planner.undersized(piece.high - piece.low) for piece in pieces)
            estimate = sum(math.ceil((p.high[axis] - p.low[axis] - EPS) / limit[axis]) for p in pieces)
            narrow = 0
            margin = 5 + (joint.wall if joint else 1)
            for i, j, plane, h in contacts:
                face = _contact(pieces[i], pieces[j], plane, h)
                if face is not None and face.offset(-margin, circular_segments=12).area() < 25:
                    narrow += 1
            ranked.append(((small, loose, narrow, estimate), axis, search.cuts))
    return [(axis, cuts) for _, axis, cuts in sorted(ranked, key=lambda item: item[0])]


def row_cuts(candidate, axis, limit, joint, lettering, *, origin=None):
    """Keep the exact first-stage tree, appending each chosen row of cuts."""
    levels = rows.arrange(candidate, axis, limit, joint, lettering, _contact)
    if len(levels) + sum(map(len, levels.values())) > MAX_PIECES:
        raise planner.NoRoom(f"For mange dele. Øg målene, så der højst dannes {MAX_PIECES} dele.")
    layout = seams.Layout(candidate, {}, limit, origin=origin)
    schedule = planner.Planner(limit, (axis,))
    for i, positions in levels.items():
        schedule.schedule([(axis, z) for z in positions], layout.leaves[i])
    layout.cuts.update({path: planner.Cut(*fields) for path, fields in schedule.pending.items()})
    return layout.cuts


def analysis(body, limit, joint, margin):
    """Select the slab order on an analysis mesh and discard its geometry."""
    span = np.ptp(bounds(body), axis=0)
    counts = np.maximum(1, np.ceil((span - EPS) / limit).astype(int))
    if max(counts) <= 1 or Piece(body).box:
        return {}
    order = tuple(sorted(range(3), key=lambda k: -span[k] / limit[k]))
    active = tuple(k for k in order if counts[k] > 1)
    orders = list(itertools.permutations(active))
    searches = [(axes, None) for axes in orders]
    cells = np.prod(counts)
    if cells > 64:
        for align in (False, True):
            shared = planner.shared_levels(*bounds(body), limit, counts, order[0], align_ends=align)
            searches += [(axes, shared) for axes in orders if order[0] in axes[:2]]
    best = math.inf
    chosen = None
    for axes, anchors in searches:
        search = planner.Planner(limit, axes, margin, anchors)
        try:
            candidate = _tree(body, limit, search)
            # A local tilt can remove the only thin joint and turn a compact
            # layout into the winner. For larger assemblies bound this more
            # expensive pass to the best arrangement of axial cuts.
            if cells <= 16:
                changes = _refine(candidate, search.terminal, limit, joint, margin)
                if changes:
                    search.cuts.update(changes)
                    candidate = _planned_tree(body, limit, search.cuts)
        except CutError:
            continue
        value = _score(candidate, limit, joint, check_land=True)
        if value < best:
            best, chosen = value, (search, candidate)
    if chosen is None:
        return {}
    search, candidate = chosen
    if cells > 16:
        search.cuts.update(_refine(candidate, search.terminal, limit, joint, margin))
    return _align_nearby(body, search.cuts, limit, joint)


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
    tips = {}

    def collect(piece, n, path):
        axis, level = chosen(piece, n, path)
        if n[axis] == 2:
            tips[path] = piece, axis, level
        return axis, level

    original = _tree(body, limit, collect, separate=True)
    changes = _refine(original, tips, limit, joint, 0, features)
    if not changes:
        return original

    def tilt(piece, n, path):
        axis, level = chosen(piece, n, path)
        if path in changes:
            change = changes[path]
            return change.tilt.resolve(piece, level) if change.tilt else (axis, change.level)
        return axis, level

    return _tree(body, limit, tilt, separate=True)


def partition(body, limit, joint=None):
    check_volume(body.volume(), limit)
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
                for axis, position, left, right, *vector in subtree:
                    if axis < 0:
                        nodes.append([-1, start + position, 0, 0])
                    else:
                        displacement = offset @ vector if vector else offset[axis]
                        nodes.append(
                            [
                                axis,
                                round(float(position + displacement), 6),
                                left + child,
                                right + child,
                                *vector,
                            ]
                        )
                pieces.extend(branch)
                contacts.extend((start + i, start + j, axes, h) for i, j, axes, h in joins)
            if len(pieces) > MAX_PIECES:
                raise CutError(f"Modellen kræver flere end {MAX_PIECES} dele. Øg målene.")
            return pieces, nodes, contacts
        del shells
    return _optimize(body, limit, joint)


def _connect(a, b, axes, level, spec, limit, remaining, section, engrave):
    matrix = coordinates(axes)

    def regions(choice, xy):
        local = np.array([*xy, level])
        pos = matrix @ local
        extent = np.array([choice.reach, choice.reach, 0])
        left = transform_box(matrix, local - extent - [0, 0, choice.distance("a")], local + extent)
        right = transform_box(matrix, local - extent, local + extent + [0, 0, choice.distance("b")])
        return pos, left, right

    def valid(choice, xy):
        pos, left, right = regions(choice, xy)
        return a.fits(axes, pos, choice, "a", left) and b.fits(axes, pos, choice, "b", right)

    choice, points, touching = propose(
        a.aligned(axes),
        b.aligned(axes),
        level,
        spec,
        valid,
        section=section,
        reserve_label=engrave,
        count_limit=min(4, remaining),
        depth_limit=limit[2] / 2,
        diameter_limit=min(limit[:2]),
    )
    if not points:
        return [], touching
    joints = []
    for xy in points:
        xyz, left, right = regions(choice, xy)
        # Pin reservations must keep their tool indices, even when a tight
        # face already has a number reserved at the end of the list.
        a.reserved.insert(len(a.tools), left)
        b.reserved.insert(len(b.tools), right)
        a.tools.append((axes, xyz, choice, "a"))
        b.tools.append((axes, xyz, choice, "b"))
        joints.append((xyz, choice))
    return joints, True


def _pack_grid(diameter, limit):
    pitch = diameter + 2
    return tuple(min(32, int((n + 2 + EPS) // pitch)) for n in limit[:2])


def _packs(counts, limit):
    """Batch upright, disconnected loose plugs. Each batch also fits the limits."""
    for (diameter, depth), count in sorted(counts.items()):
        pitch = diameter + 2
        nx, ny = _pack_grid(diameter, limit)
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


class _NoLabel(planner.NoRoom):
    def __init__(self):
        super().__init__(NO_LABEL_ROOM)


@dataclass(frozen=True)
class _JoinOptions:
    joint: Joint | None
    engrave: bool
    wall: float
    nozzle: float
    model_limit: int

    @property
    def lettering(self):
        return (self.wall, self.nozzle) if self.engrave else None


def _join(candidate, origin, limit, settings, staged):
    spec, engrave = settings.joint, settings.engrave
    wall, nozzle = settings.wall, settings.nozzle
    pieces, _, contacts = candidate
    # Check the final full-resolution geometry, even when the analysis mesh
    # or the fallback grid missed a small extremity. Never count a plug.
    if any(planner.undersized(p.high - p.low) for p in pieces):
        raise planner.NoRoom(planner.MINIMUM_ERROR)
    surfaces = {}
    # Reject obviously impossible contacts before allocating all the pins.
    # Even the narrowest single digit must fit in one of two orientations.
    minimum = np.sort(minimum_footprint(1, wall, nozzle)) if engrave else None
    for i, j, axes, level in contacts:
        section = _contact(pieces[i], pieces[j], axes, level)
        if section is not None:
            if engrave:
                room = np.ptp(np.array(section.bounds()).reshape(2, 2), axis=0)
                if np.any(np.sort(room) + EPS < minimum):
                    raise _NoLabel()
            surfaces[i + 1, j + 1] = (axes, level, section)
    # Allow for the packages of loose plugs as well as the model pieces.
    # If two plugs per contact would exceed even the capacity for our
    # smallest dowels, prioritise one on each connected face.
    capacity = (settings.model_limit - len(pieces)) * math.prod(_pack_grid(1.5, limit))
    singles = surfaces.keys() if 2 * len(surfaces) > min(MAX_JOINTS, capacity) else ()
    joints, packs, missing, guide = _fit_contacts(
        candidate, surfaces, origin, limit, settings, staged, singles
    )
    if spec and not singles:
        # The actual dowel diameters may require more packs. A narrow
        # labelled contact can also have room for just one of two pins.
        if len(pieces) + len(packs) > settings.model_limit:
            singles = surfaces.keys()
        elif guide["unmarked"]:
            singles = {tuple(p["parts"]) for p in guide["pairs"] if not p["label"] and len(p["joints"]) > 1}
        if singles:
            for piece in pieces:
                piece.tools.clear()
                piece.reserved.clear()
                piece.marks.clear()
            joints, packs, missing, guide = _fit_contacts(
                candidate, surfaces, origin, limit, settings, staged, singles
            )
    if engrave and guide["unmarked"]:
        raise _NoLabel()
    if len(pieces) + len(packs) > settings.model_limit:
        raise planner.NoRoom("Opdelingen overstiger projektets grænser. Vælg større dele.")
    return joints, packs, missing, guide


def _fit_contacts(candidate, surfaces, origin, limit, settings, staged, singles):
    pieces, nodes, _ = candidate
    spec, engrave = settings.joint, settings.engrave
    wall, nozzle = settings.wall, settings.nozzle
    # First try the maximum useful number of plugs, with room in the
    # centre. If the pins on this or an adjacent face still get in the
    # way, reserve those numbers first, then refit the pins around them.
    reserved = None
    priority = {}
    for attempt in range(3):
        joints, loose, missing = [], Counter(), []
        faces = {}
        # A proposed pin already reserves the entire wall around its hole.
        # While fitting pins use just the engraved footprint, then restore
        # the wall for placement of the other numbers. This gives the same
        # clearance whichever feature was allocated first.
        saved = [(p, p.reserved) for p in pieces if p.marks]
        for part, _ in saved:
            part.reserved = [bounds(stamp(*mark)) for mark in part.marks]
        for index, ((x, y), (axes, level, section)) in enumerate(surfaces.items(), 1):
            i, j = x - 1, y - 1
            if staged and not attempt:
                staged.report(
                    39 + int(22 * index / len(surfaces)),
                    f"Beregner samlinger · {index} af {len(surfaces)}",
                )
            first = len(joints)
            # Connectors reserve consecutive slots on each part. An engraving
            # can then move both sockets together as a last resort.
            slots = (len(pieces[i].tools), len(pieces[j].tools))
            if spec:
                # Leave at least one slot for each remaining contact.
                available = MAX_JOINTS - len(joints)
                if available:
                    available = max(1, available - (len(surfaces) - index))
                if (x, y) in singles:
                    available = min(available, len(section.decompose()))
                pins, _ = _connect(
                    pieces[i],
                    pieces[j],
                    axes,
                    level,
                    spec,
                    limit,
                    available,
                    section,
                    engrave and (x, y) not in priority,
                )
                if not pins:
                    if len(joints) >= MAX_JOINTS:
                        raise planner.NoRoom("For mange samlinger. Øg delstørrelsen.")
                    missing.append([i + 1, j + 1])
                for point, choice in pins:
                    loose[choice.diameter, choice.depth] += 1
                    joints.append(
                        dict(
                            parts=[i + 1, j + 1],
                            **describe(direction(axes)),
                            xyz=(point - origin).round(5).tolist(),
                            diameter=choice.diameter,
                            depth=choice.depth,
                            loose=True,
                        )
                    )
            faces[i + 1, j + 1] = (axes, level, section, list(range(first, len(joints))), slots)
        for part, regions in saved:
            part.reserved[len(part.tools) :] = regions
        instructions = assembly(
            nodes,
            pieces,
            origin,
            faces,
            joints,
            engrave,
            wall,
            progress=staged.report if staged and not attempt else None,
            nozzle=nozzle,
            reserved=reserved,
        )
        if not instructions["unmarked"] or not spec or attempt == 2:
            break
        if staged:
            staged.report(70, "Tilpasser huller til samlenumrene")
        for pair in instructions["pairs"]:
            if not pair["label"]:
                priority[tuple(pair["parts"])] = pair
        reserved = reserve_numbers(pieces, surfaces, priority.values(), wall, origin, nozzle)
        if reserved is None:
            break
    return joints, list(_packs(loose, limit)), missing, instructions


def _centred(model, limit, lettering):
    """Try common planes through both sides when independent rows failed."""
    low, high = bounds(model)
    order = sorted(range(3), key=lambda k: -(high[k] - low[k]) / limit[k])
    for grid in rows.centred_grids(low, high, limit):
        cuts = {}

        def choose(piece, counts, path, grid=grid, cuts=cuts):
            axis = next(k for k in order if counts[k] > 1)
            lo, hi = piece.low[axis], piece.high[axis]
            planes = grid[axis]
            usable = planes[(planes >= lo + planner.MIN_PART - EPS) & (planes <= hi - planner.MIN_PART + EPS)]
            if not len(usable):
                raise planner.NoRoom(planner.MINIMUM_ERROR)
            level = min(usable, key=lambda x: abs(x - (lo + hi) / 2))
            before = math.ceil((level - lo - EPS) / limit[axis])
            after = math.ceil((hi - level - EPS) / limit[axis])
            cuts[path] = planner.Cut(axis, level, before, after)
            return axis, level

        try:
            pieces, _, contacts = _tree(model, limit, choose)
        except CutError:
            continue
        if any(planner.undersized(p.high - p.low) or _material_count(p) != 1 for p in pieces):
            continue
        if lettering:
            labels = seams.Labels(*lettering)
            for i, j, axes, level in contacts:
                a, b = pieces[i], pieces[j]
                section = _contact(a, b, axes, level)
                if section is not None:
                    labels.measure(i, j, a, b, axes, level, section)
                    if labels.tight:
                        break
            if labels.tight:
                continue
        return cuts
    return None


def _row_attempts(choices):
    """Keep the best rows and a different first cut if all share one."""
    attempts = choices[:3]
    if len(choices) > 3:

        def first(choice):
            root = choice[1].get(1)
            return (root.axis, round(root.level, 4)) if root else None

        roots = {first(choice) for choice in attempts}
        if len(roots) == 1 and None not in roots:
            for other in choices[3:]:
                if first(other) not in roots:
                    attempts.append(other)
                    break
    return attempts


def _rows(body, staged, limit, joint, lettering):
    """Divide the model in rows, leaving the final axis flexible."""
    if staged:
        trial = staged.alternative()
        analysis = planner.proxy_mesh(trial.root, trial.volume, limit)
        if analysis:
            model, pitch = analysis
        else:
            model = None
    else:
        model = body.simplify(min(0.25, min(limit) / 400)) if body.num_tri() > 20000 else body
        pitch = 0
    if model is not None:
        choices = row_seeds(model, limit, pitch, joint)
    else:
        choices = []
    if not choices:
        span = staged.root.high - staged.root.low if staged else np.ptp(bounds(body), axis=0)
        choices = [(int(k), {}) for k in np.argsort(-span / limit) if span[k] > limit[k] + EPS]
    # Bound full resolution replays independently of the size of the tree.
    for index, (axis, seed) in enumerate(_row_attempts(choices)):
        try:
            if staged:
                if index:
                    trial = staged.alternative()
                yield trial.row_partition(axis, seed, limit, joint, lettering, proxy=model), trial
            else:
                partial = limit.copy()
                partial[axis] = np.ptp(bounds(body), axis=0)[axis] + 1
                candidate = _planned_tree(body, partial, seed, separate=True)
                cuts = row_cuts(candidate, axis, limit, joint, lettering)
                yield _planned_tree(body, limit, cuts, separate=True, scheduled=True), None
        except planner.NoRoom:
            continue
    if model is not None and (cuts := _centred(model, limit, lettering)):
        try:
            if staged:
                trial = staged.alternative()
                trial.cuts, trial.cut_limit = cuts, limit
                yield trial._split(limit, cuts, scheduled=True), trial
            else:
                yield _planned_tree(body, limit, cuts, separate=True, scheduled=True), None
        except planner.NoRoom:
            return


def _fit_layout(candidate, body, staged, origin, limit, settings, *, realign):
    def fit(layout, job):
        # A detached source chip can define the original lower corner.
        # In-memory trees start at the retained material, whereas the
        # assembly, connectors and preview all reference the source.
        if not staged:
            offset = bounds(body)[0] - origin
            if offset.any():
                for node in layout[1]:
                    k = node[0]
                    if k >= 0:
                        delta = offset @ node[4:] if k >= 3 else offset[k]
                        node[1] = round(float(node[1] + delta), 6)
        return _join(layout, origin, limit, settings, job)

    try:
        result = fit(candidate, staged)
    except _NoLabel:
        if (not realign and not staged) or candidate[1][0][0] == 3:
            raise
        if staged:
            retry = staged.realign(candidate, settings.lettering, scheduled=not realign)
            if not retry:
                raise
            candidate = retry
        else:
            cuts = seams.Layout(candidate, {}, limit, origin=origin).cuts
            revised, _ = _fit_numbers(body, cuts, limit, settings.joint, *settings.lettering, precise=True)
            if revised == cuts:
                raise
            candidate = _planned_tree(body, limit, revised, separate=True)
        result = fit(candidate, None)
    return candidate, result


def _layout(body, staged, origin, limit, settings):
    """Retry a different layout when the actual pins and marks cannot fit."""
    span = staged.root.high - staged.root.low if staged else np.ptp(bounds(body), axis=0)
    counts = np.maximum(1, np.ceil((span - EPS) / limit).astype(int))
    if max(counts) > MAX_PIECES:
        raise CutError(f"Modellen kræver flere end {MAX_PIECES} dele. Øg målene.")
    large = sum(counts > 1) >= 2 and np.prod(counts) > 128
    if large and staged:
        staged.check_limit(limit)
    elif large:
        check_volume(body.volume(), limit)
    error = planner.MINIMUM_ERROR
    best, fewest_missing = None, math.inf
    spec, lettering = settings.joint, settings.lettering
    for use_rows in (True, False) if large else (False, True):
        if use_rows:
            if not np.any((counts > 1) & (span > counts * planner.MIN_PART + EPS)):
                continue
            attempts = _rows(body, staged, limit, spec, lettering)
        else:
            try:
                base = staged.partition(limit, spec, lettering) if staged else partition(body, limit, spec)
            except planner.NoRoom as exc:
                if error != NO_LABEL_ROOM:
                    error = str(exc)
                continue
            attempts = [(base, staged)]
        for candidate, job in attempts:
            try:
                candidate, result = _fit_layout(
                    candidate, body, job, origin, limit, settings, realign=not use_rows
                )
            except planner.NoRoom as exc:
                if error != NO_LABEL_ROOM:
                    error = str(exc)
                continue
            missing = len(result[2])
            if not missing:
                return candidate, job, result
            # Keep the existing confirmation path if none of the other
            # layouts can accommodate every requested plug.
            if missing < fewest_missing:
                fewest_missing = missing
                best = candidate, job, result
    if best:
        return best
    if error == planner.MINIMUM_ERROR and staged:
        error = staged.edge_hint(limit) or error
    raise CutError(error)


def plan(body, options, *, staged=None):
    limit = _dimensions(options.get("size"), "maksimal delstørrelse")
    bed = _dimensions(options.get("bed"), "printerens byggevolumen")
    limit = np.minimum(limit, bed)
    if min(limit) < planner.MIN_PART:
        raise CutError("Angiv mindst 15 mm på alle tre akser inden for printerens byggevolumen.")
    span = staged.root.high - staged.root.low if staged else np.ptp(bounds(body), axis=0)
    if planner.undersized(span):
        raise CutError(
            "Modellen måler under 15 mm på mindst én akse. Rotér eller skalér modellen før opdeling."
        )
    mode = options.get("mode", "dowel")
    if mode not in ("dowel", "none"):
        raise CutError("Vælg en gyldig samling.")
    spec = None
    if mode != "none":
        spec = Joint.read({**options, "shape": "round", "side": "a", "mode": mode}, auto=True)
    engrave = options.get("engrave", mode != "none")
    if type(engrave) is not bool:
        raise CutError("Vælg, om samlenumre skal indgraveres.")
    nozzle = number(options.get("engraveNozzle", 0.4), 0.2, 1, "Dysediameter") if engrave else 0.4
    wall = spec.wall if spec else 1
    if engrave and not spec:
        wall = number(options.get("wall", 1), 1, 10, "Kantafstand")
    origin = staged.origin if staged else bounds(body)[0]
    omitted = []
    if options.get("reviewFragments") is True and np.any(span > limit + EPS):
        if staged:
            check_volume(staged.volume, limit)
            staged.review_fragments()
        else:
            body, _, omitted = review_fragments(body, origin)
    existing = number(options.get("otherModels", 0), 0, MAX_MODELS, "Andre modeller")
    settings = _JoinOptions(spec, engrave, wall, nozzle, int(MAX_MODELS - existing))
    candidate, staged, joined = _layout(body, staged, origin, limit, settings)
    joints, packs, missing, instructions = joined
    pieces, nodes, _ = candidate
    if staged:
        omitted = staged.omitted
    sizes = [(p.high - p.low).round(6).tolist() for p in pieces] + [p["size"] for p in packs]
    other_plates = number(options.get("otherPlates", 0), 0, MAX_PLATES, "Andre plader")
    if len(sizes) > settings.model_limit or any(np.any(np.array(size) > limit + EPS) for size in sizes):
        raise CutError("Opdelingen overstiger projektets grænser. Vælg større dele.")
    locations = pack(sizes, bed, options.get("occupied", []))
    plates = 1 + max(p[0] for p in locations)
    if plates + other_plates > MAX_PLATES:
        raise CutError(f"Projektet har plads til {MAX_PLATES} plader. Vælg større dele.")
    result = dict(
        nodes=nodes,
        mode=mode,
        assembly=instructions,
        count=len(pieces),
        minimum=planner.MIN_PART,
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
    if omitted:
        result["omitted"] = sorted(omitted)
    result["signature"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result, pieces


def build(result, pieces):
    for i, piece in enumerate(pieces, 1):
        yield f"part{i:03}", piece.build()
    for i, batch in enumerate(result["packs"], 1):
        yield f"pack{i:03}", _batch(batch)

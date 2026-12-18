"""Plan the final row of cuts against actual contact surfaces on both sides."""

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from slice_assembly import minimum_footprint
from slice_planes import frame
from slice_planner import EPS, GRID_SLACK, MIN_PART, MINIMUM_ERROR, NoRoom


@dataclass(frozen=True)
class Strip:
    """Projection of a shared face onto the last axis still to be divided.

    Project the usable interior separately. A long tapered corner can look
    wide enough in the bounding box even where no marking will fit.
    """

    low: float
    high: float
    interior: tuple

    @classmethod
    def measure(cls, a, b, axes, level, section, axis, depth, radii):
        k = axes.index(axis) - 1
        low, high = np.array(section.bounds()).reshape(2, 2)[:, k]
        land = section ^ a.aligned(axes).slice(level - depth) ^ b.aligned(axes).slice(level + depth)
        interior = []
        for radius, weight in radii:
            safe = land.offset(-radius, circular_segments=12)
            if not safe.is_empty():
                x, y = np.array(safe.bounds()).reshape(2, 2)[:, k]
                interior.append((x + radius, y - radius, weight))
        return cls(low, high, tuple(interior))

    def cost(self, levels, adjacent, spacing):
        # A coincident cut adds no contact. A near miss creates a narrow
        # strip that must accommodate another plug and another number.
        inside = (levels > self.low + EPS) & (levels < self.high - EPS)
        distance = np.minimum(levels - self.low, self.high - levels)
        for z in adjacent:
            if self.low <= z <= self.high:
                distance = np.minimum(distance, abs(levels - z))
                inside &= abs(levels - z) > EPS
        price = 0.26 + 0.6 * np.clip(1 - distance / (spacing + 10), 0, 1)
        price += np.minimum(500, 2 * np.maximum(spacing - distance, 0) ** 2)
        for lo, hi, weight in self.interior:
            price += weight * np.clip(np.maximum(lo - levels, levels - hi), 0, 60)
        return np.where(inside, price, 0)


def _path(levels, price, unit, ideal):
    """Shortest path over valid slab widths, allowing an extra part if useful."""
    cost = np.full(len(levels), np.inf)
    previous = np.zeros(len(levels), dtype=int)
    cost[0] = 0
    starts = levels.searchsorted(levels - unit - EPS)
    for i, start in enumerate(starts[1:], 1):
        if start == i:
            continue
        depth = levels[i] - levels[start:i]
        value = cost[start:i] + ((depth - ideal) / unit) ** 2
        value += np.maximum(0, 0.4 * unit - depth) / unit * 3
        value[depth < MIN_PART - EPS] = np.inf
        index = value.argmin()
        cost[i] = value[index] + price[i] + 2
        previous[i] = start + index
    if not np.isfinite(cost[-1]):
        raise NoRoom(MINIMUM_ERROR)
    i = previous[-1]
    result = []
    while i:
        result.append(levels[i])
        i = previous[i]
    return result[::-1]


def _row(piece, axis, unit, neighbours, levels, previous, avoid, spacing):
    low, high = piece.low[axis], piece.high[axis]
    if high - low <= unit + EPS:
        return []
    count = math.ceil((high - low - EPS) / unit)
    ideal = (high - low) / count
    shared = {
        z for other, face in neighbours for z in levels.get(other, ()) if face.low + EPS < z < face.high - EPS
    }
    # Keep both ends of a run of full-size slabs as well as an evenly
    # divided grid. At the exact size limit there may be just one solution.
    grid = np.linspace(low, high, 1 + 60 * count)
    points = np.unique(
        np.r_[grid, list(shared), previous, np.arange(low, high, unit), np.arange(high, low, -unit)]
    )
    points = points[(points >= low) & (points <= high)]
    price = np.zeros(len(points))
    for other, face in neighbours:
        price += face.cost(points, levels.get(other, ()), spacing)
    price += np.where(np.isin(points, list(shared)), 0, 0.12)
    for z in avoid:
        price[abs(points - z) < 5] += 5000

    # Only slice the shortlisted planes. A separate island at a seam may
    # turn into a loose tip. Replan the entire row when that happens, so
    # the next seam can absorb the displacement as well.
    solid = None
    for _ in range(16):
        cuts = _path(points, price, unit, ideal)
        rejected = set()
        for z in cuts:
            if z in previous or z in avoid:
                continue
            if solid is None:
                solid = piece.aligned(frame(axis))
            section = solid.slice(z)
            if len(section.decompose()) > 1 or section.offset(-5, circular_segments=12).area() < 20:
                rejected.add(z)
                price[abs(points - z) < 5] += 5000
        if not rejected:
            break
        avoid.update(rejected)
    return cuts


def arrange(candidate, axis, limit, joint, lettering, contact):
    """Fit neighbouring rows in both directions before cutting any of them.

    All scores are preferences. Final dimensions, detached components,
    dowel envelopes and matching labels are verified on the original mesh.
    """
    pieces, _, contacts = candidate
    wall = joint.wall if joint else lettering[0] if lettering else 1
    # Use the narrow side of a four-digit mark since it can be rotated.
    # Reward extra room for a dowel, with a much stronger penalty when
    # even the smallest useful interior behind a contact disappears.
    reach = min(minimum_footprint(8888, *lettering)) / 2 if lettering else 0
    radius = max(3.2, reach, wall + 0.75 + joint.gap if joint else 0)
    radii = ((radius + 2.8, 0.18), (radius + 0.8, 3), (radius, 20))
    depth = wall + (1.8 + joint.extra if joint else 0.5)
    spacing = 2 * radius + 7.6
    neighbours = defaultdict(list)
    for i, j, axes, level in contacts:
        if axes[0] == axis:
            continue
        a, b = pieces[i], pieces[j]
        section = contact(a, b, axes, level)
        if section is None:
            continue
        face = Strip.measure(a, b, axes, level, section, axis, depth, radii)
        neighbours[i].append((j, face))
        neighbours[j].append((i, face))

    levels = {}
    avoid = defaultdict(set)
    # Reverse the order once so earlier rows also see the constraints of
    # their later neighbours. Preserve exact shared coordinates in both passes.
    for order in (range(len(pieces)), reversed(range(len(pieces)))):
        for i in order:
            levels[i] = _row(
                pieces[i], axis, limit[axis], neighbours[i], levels, levels.get(i, []), avoid[i], spacing
            )
    return levels


def centred_grids(low, high, limit):
    """Align the two halves of a curved surface about the model centre.

    Matching outer bands can avoid the tiny corners left by equally spaced
    sections through a convex shape. Use the same preferred end thickness
    on all axes, clamped to the feasible range of each half.
    """
    half = (high - low) / 2
    count = np.ceil((half - EPS) / limit).astype(int)
    active = count > 1
    if not active.any() or np.any(half[active] < count[active] * MIN_PART - EPS):
        return
    lower = np.maximum(MIN_PART, half - (count - 1) * limit)
    upper = np.minimum(limit, half - (count - 1) * MIN_PART)
    target = max(lower[active])
    seen = set()
    for delta in (0, -1, 1, -2, 2):
        ends = tuple(np.clip(target + delta * GRID_SLACK, lower, upper))
        if ends in seen:
            continue
        seen.add(ends)
        planes = []
        for k, n in enumerate(count):
            if n == 1:
                positions = np.array([0.0])
            else:
                last = half[k] - ends[k]
                step = min(limit[k], (last - MIN_PART) / (n - 2)) if n > 2 else 0
                levels = last - step * np.arange(n - 1)
                positions = np.r_[-levels, 0, levels[::-1]]
            planes.append(positions + low[k] + half[k])
        yield planes

"""Move shared seams together when a matching number has too little material."""

import math
from dataclasses import dataclass, replace

import numpy as np

from slice_assembly import DEPTH, label_centres, minimum_footprint
from slice_planes import Incline, coordinates, direction, normal
from slice_planner import EPS, Cut, TiltedCut, cut_window


@dataclass
class Region:
    low: np.ndarray
    high: np.ndarray

    def adjacent(self, other):
        return np.all(np.maximum(self.low, other.low) <= np.minimum(self.high, other.high) + EPS)


class Labels:
    """Score contacts in the same post-order as the final assembly guide.

    These are search hints. Only full 3D probes with the actual pins and
    neighbouring marks in place can authorize a numbered layout.
    """

    def __init__(self, wall, nozzle, *, precise=False, allowance=0):
        self.wall, self.nozzle = wall, nozzle
        self.count = 0
        self.tight = []
        self.cost = 0.0
        self.precise = precise
        self.allowance = allowance
        self.shortfall = 0.0

    def measure(self, i, j, a, b, axes, level, section):
        self.count += 1
        reach = minimum_footprint(self.count, self.wall, self.nozzle) / 2 + self.allowance
        depth = self.wall + DEPTH - EPS
        # A broad face can still be a thin lid over a cavity. Check both
        # depths before taking the fast path for generous contact areas.
        land = section ^ a.aligned(axes).slice(level - depth) ^ b.aligned(axes).slice(level + depth)
        if not land.is_empty():
            target = np.maximum(4, reach)
            if land.offset(-math.hypot(*target), circular_segments=12).area() > 1:
                return
            space = max(label_centres(land, r).area() for r in (reach, reach[::-1]))
            if space > 0:
                # Aim for an 8 mm square, but allow a smaller surface when
                # the actual number fits. Prefer a little placement freedom.
                self.cost += max(0, 1 - label_centres(land, target).area()) + max(0, 1 - space)
                return
        if self.precise:
            # Compare near misses without ever reducing the printable size.
            # A second move at a corner can clear the remaining obstruction.
            fraction = 0
            if not land.is_empty():
                for scale in (0.95, 0.85, 0.7, 0.5, 0.25):
                    if any(not label_centres(land, scale * r).is_empty() for r in (reach, reach[::-1])):
                        fraction = scale
                        break
            self.shortfall += 1 - fraction
        points = np.concatenate(section.to_polygons())
        xyz = np.column_stack((points, np.full(len(points), level))) @ coordinates(axes).T
        self.tight.append((i, j, direction(axes), xyz, max(8, 2 * max(reach))))
        self.cost += 2 + max(0, 1 - land.area() / (4 * np.prod(reach)))


class Layout:
    def __init__(self, candidate, cuts, limit, *, origin=None):
        pieces, nodes, _ = candidate
        if origin is None:
            origin = np.min([p.low for p in pieces], axis=0)
        self.limit = limit
        self.regions, self.cuts, self.leaves = {}, {}, {}

        def walk(index, path):
            k, offset, left, right, *vector = nodes[index]
            if k < 0:
                self.leaves[offset] = path
                return Region(pieces[offset].low, pieces[offset].high)
            a, b = walk(left, 2 * path), walk(right, 2 * path + 1)
            region = Region(np.minimum(a.low, b.low), np.maximum(a.high, b.high))
            self.regions[path] = region
            if k == 3:
                return region
            if path in cuts:
                self.cuts[path] = cuts[path]
            else:
                axis = Incline(tuple(vector)) if k == 4 else k
                k = axis.axis if vector else k
                level = float(origin @ normal(axis)) + offset
                if vector:
                    mid = (region.low[k] + region.high[k]) / 2
                    self.cuts[path] = Cut(k, mid, 1, 1, TiltedCut(axis, level, None))
                else:
                    before = math.ceil((level - region.low[k] - EPS) / limit[k])
                    after = math.ceil((region.high[k] - level - EPS) / limit[k])
                    self.cuts[path] = Cut(k, level, before, after)
            return region

        walk(0, 1)
        walk = None

    def window(self, path):
        c = self.cuts[path]
        return cut_window(self.regions[path], c.axis, self.limit, c.before, c.after)

    def group(self, path):
        """Only couple coplanar cuts with a common edge, transitively."""
        cut = self.cuts[path]
        group = [path]
        if not cut.tilt:
            same = {
                p
                for p, c in self.cuts.items()
                if p != path and not c.tilt and c.axis == cut.axis and abs(c.level - cut.level) < EPS
            }
            for p in group:
                found = sorted(q for q in same if self.regions[p].adjacent(self.regions[q]))
                group.extend(found)
                same.difference_update(found)
        return tuple(sorted(group))

    def protect_alignment(self, previous, margin):
        """Leave space where moving one seam shortened another's window.

        A projection on the full mesh can be slightly larger than on the
        analysis mesh. If just one of two aligned cuts gets clamped there,
        this creates a *new* sliver between the rows. Move the entire row
        into its common safe interval before replaying the source.
        """
        changes = {}
        seen = set()
        for path, c in self.cuts.items():
            if c.tilt or path in seen or c != previous.cuts.get(path):
                continue
            group = self.group(path)
            seen.update(group)
            if len(group) < 2 or any(self.cuts[p] != previous.cuts.get(p) for p in group):
                continue
            lower = -math.inf
            upper = math.inf
            for p in group:
                lo, hi = self.window(p)
                old_lo, old_hi = previous.window(p)
                lower = max(lower, lo + min(margin, max(0, c.level - old_lo)))
                upper = min(upper, hi - min(margin, max(0, old_hi - c.level)))
            if lower <= upper:
                target = min(max(c.level, lower), upper)
                if abs(target - c.level) > EPS:
                    changes.update({p: replace(self.cuts[p], level=target) for p in group})
        return changes

    def align(self):
        changes = {}
        seen = set()
        for path, c in self.cuts.items():
            if path in seen or c.tilt:
                continue
            group = self.group(path)
            seen.update(group)
            if len(group) < 2:
                continue
            lo = max(self.window(p)[0] for p in group)
            hi = min(self.window(p)[1] for p in group)
            if lo <= hi and not lo - EPS <= c.level <= hi + EPS:
                pad = min(0.25, (hi - lo) / 2)
                level = min(max(c.level, lo + pad), hi - pad)
                changes.update({p: replace(self.cuts[p], level=level) for p in group})
        return changes

    def edges(self, face):
        """Find the cuts actually bounding this patch, not just its parts."""
        i, j, axis, xyz, _ = face
        seen = set()
        for part in (i, j):
            path = self.leaves[part] // 2
            while path:
                if path in self.cuts and path not in seen:
                    seen.add(path)
                    c, r = self.cuts[path], self.regions[path]
                    k, z = c.straight(r, self.limit)
                    d, h = c.tilt.resolve(r, z) if c.tilt else (k, z)
                    values = xyz @ normal(d) - h
                    if np.min(np.abs(values)) < 0.001:
                        yield (d == axis, not c.tilt, np.ptp(values), path)
                path //= 2

    def match_strips(self, faces):
        """Close a thin contact strip between two nearly coincident rows.

        Only move the edges bounding an actual unmarkable contact. A row
        can be up against its size limit even if the other has room, so
        clamp their common plane to the intersection of *all* windows.
        """
        changes = {}
        for face in faces:
            _, _, _, points, target = face
            edges = [p for same, straight, _, p in self.edges(face) if straight and not same]
            for axis in range(3):
                low, high = points[:, axis].min(), points[:, axis].max()
                if not EPS < high - low <= target:
                    continue
                paths = [p for p in edges if self.cuts[p].axis == axis]
                a = next((p for p in paths if abs(self.cuts[p].level - low) < 0.001), None)
                b = next((p for p in paths if abs(self.cuts[p].level - high) < 0.001), None)
                if not a or not b or a == b or a in changes or b in changes:
                    continue
                group = self.group(a) + self.group(b)
                lo = max(self.window(p)[0] for p in group)
                hi = min(self.window(p)[1] for p in group)
                if lo <= hi:
                    level = min(hi, max(lo, (low + high) / 2))
                    changes.update({p: replace(self.cuts[p], level=level) for p in group})
                    break
        return changes

    def follow(self, group, level):
        """Move a neighbouring row too if it would otherwise exceed the limit.

        For example, eliminating a small tip may make a part 52 mm wide in
        a 50 mm layout. Take the extra 2 mm out of the next row, provided
        every aligned neighbour can absorb the change.
        """
        pending = [(group, level)]
        moves = {}
        while pending:
            row, z = pending.pop()
            for path in row:
                c = self.cuts[path]
                if path in moves:
                    if abs(moves[path].level - z) > EPS:
                        return None
                    continue
                moves[path] = replace(c, level=z)
                lo, hi = self.window(path)
                if lo - EPS <= z <= hi + EPS:
                    continue
                r, k = self.regions[path], c.axis
                edge = r.high[k] if z < lo else r.low[k]
                parent = path // 2
                while parent:
                    p = self.cuts.get(parent)
                    if p and p.axis == k and not p.tilt and abs(p.level - edge) <= EPS:
                        break
                    parent //= 2
                if not parent:
                    return None
                pending.append((self.group(parent), z + (c.after if z < lo else -c.before) * self.limit[k]))
        return moves

    def shifts(self, group, target, xyz, *, precise):
        low = max(self.window(p)[0] for p in group)
        high = min(self.window(p)[1] for p in group)
        c = self.cuts[group[0]]
        if low >= high - EPS:
            return
        if precise and len(group) > 1:
            pad = min(0.25, (high - low) / 2)
            low, high = min(c.level, low + pad), max(c.level, high - pad)
        seen = {round(c.level, 5)}
        if precise:
            # Move past the far edge of the offending patch. Small steps
            # can also enlarge it without shifting a second row.
            dist = xyz[:, c.axis] - c.level
            far = dist[np.argmax(abs(dist))]
            if EPS < abs(far) <= 2 * target:
                z = c.level + far + math.copysign(0.15, far)
                if changes := self.follow(group, z):
                    seen.add(round(z, 5))
                    yield changes
        steps = (0.125, 0.25, 0.5, 1) if precise else (0.5, 1, 1.5)
        levels = [c.level + sign * target * step for step in steps for sign in (-1, 1)]
        if precise:
            levels.extend((low, high))
        for value in levels:
            z = min(max(value, low), high)
            if round(z, 5) not in seen:
                seen.add(round(z, 5))
                yield {p: replace(self.cuts[p], level=z) for p in group}

    def turns(self, path, axis, xyz):
        c, r = self.cuts[path], self.regions[path]
        if 2 * path in self.regions or 2 * path + 1 in self.regions:
            return
        if c.tilt and c.tilt.anchor:
            side, other = c.tilt.anchor
            sign = np.sign(c.tilt.axis.normal[other])
            angles = (sign * deg for deg in (8, 12, 16, 20, 24, 28, 32, 0))
        elif not isinstance(axis, Incline) and axis != c.axis:
            other = axis
            side = int(abs(xyz[0, other] - r.low[other]) < abs(xyz[0, other] - r.high[other]))
            angles = (-8, 8, -16, 16, -20, 20, -24, 24, -32, 32)
        else:
            return
        for degrees in angles:
            n = normal(c.axis).copy()
            n[other] = math.tan(math.radians(degrees))
            n /= np.linalg.norm(n)
            if c.tilt and np.allclose(n, c.tilt.axis.normal, atol=EPS):
                continue
            h = c.level * n[c.axis] + (r.low, r.high)[side][other] * n[other]
            tilt = TiltedCut(Incline(tuple(n.tolist())), h, (side, other)) if degrees else None
            yield {path: replace(c, tilt=tilt)}

    def proposals(self, faces, *, precise=False):
        seen = set()
        if precise:
            faces = sorted(faces, key=lambda face: np.ptp(face[3], axis=0).sum())
        for face in faces:
            _, _, axis, xyz, target = face
            edges = sorted(self.edges(face))
            for _, _, _, path in edges:
                group = self.group(path)
                if group in seen:
                    continue
                seen.add(group)
                if self.cuts[path].tilt:
                    yield list(self.turns(path, axis, xyz))
                else:
                    yield list(self.shifts(group, target, xyz, precise=precise))
            for _, _, _, path in edges:
                if not self.cuts[path].tilt:
                    yield list(self.turns(path, axis, xyz))

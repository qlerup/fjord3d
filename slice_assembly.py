"""Plan straight insertions and cut readable matching numbers into contact faces."""

import math
from functools import lru_cache

import manifold3d as md
import numpy as np

from slice_connectors import CutError, _candidates

DEPTH = 0.5
EPS = 0.00005
SEGMENTS = ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "acdefg", "abc", "abcdefg", "abcdfg")


def _dimensions(number, height):
    # Include a separate baseline to make 6, 9 and upside-down groups unambiguous.
    text = str(number)
    width = sum(0.19 if digit in "1." else 0.6 for digit in text) + 0.19 * (len(text) - 1)
    return height * np.array([max(0.55, width), 1.28])


@lru_cache(maxsize=256)
def _number(number):
    """Continuous strokes, with no dependency on fonts installed on the host."""
    width, height = _dimensions(number, 1)
    left = -width / 2
    bottom = -height / 2
    bars = [md.CrossSection.square((width, 0.13)).translate((left, bottom))]
    if str(number) == "1":
        left += (width - 0.19) / 2
    for digit in str(number):
        if digit == ".":
            bars.append(md.CrossSection.square((0.19, 0.19)).translate((left, bottom + 0.28)))
            left += 0.38
            continue
        for segment in SEGMENTS[int(digit)]:
            if segment in "adg":
                y = {"a": 0.85, "g": 0.425, "d": 0}[segment]
                offset, size = (0, y), (0.6, 0.15)
            else:
                x = 0.02 if digit == "1" else (0 if segment in "ef" else 0.45)
                offset, size = (x, 0.425 if segment in "bf" else 0), (0.15, 0.575)
            bars.append(md.CrossSection.square(size).translate((left + offset[0], bottom + 0.28 + offset[1])))
        left += 0.38 if digit == "1" else 0.79
    return md.CrossSection.batch_boolean(bars, md.OpType.Add).simplify(0.00001)


def stamp(number, height, rotated, axes, center, side):
    """Look at each face from outside, keeping its vertical direction fixed."""
    axis, u, v = axes
    shape = _number(number).scale((height, height))
    transform = np.eye(3)[:, [u, v, axis]]
    if axis == 1:
        transform[:, 0] *= -1
    if rotated:
        transform[:, [0, 1]] = transform[:, [1, 0]] * [1, -1]
    if side == "b":
        transform[:, [0, 2]] *= -1
    # The outer 0.1 mm crosses the cutting plane, avoiding coincident faces.
    offset = center - DEPTH * transform[:, 2]
    return shape.extrude(DEPTH + 0.1).transform(np.column_stack((transform, offset)))


def _place(a, b, axes, level, section, number, wall, origin):
    """Find a common footprint with solid material behind BOTH recesses."""
    axis, u, v = axes
    low, high = np.array(section.bounds()).reshape(2, 2)
    if min(high - low) < 2 * wall + 2:
        return None
    depth = wall + DEPTH
    if min(level - a.low[axis], b.high[axis] - level) < depth:
        return None
    keep = []
    for lo, hi in a.reserved + b.reserved:
        if lo[axis] < level + DEPTH and hi[axis] > level - DEPTH:
            keep.append((lo[[u, v]], hi[[u, v]]))
    land = section ^ a.aligned(axes).slice(level - depth + EPS) ^ b.aligned(axes).slice(level + depth - EPS)
    if land.is_empty():
        return None
    for height in (5.6, 4.4, 3.6):
        dim = _dimensions(number, height)
        for rotated in (False, True):
            reach = (dim[::-1] if rotated else dim) / 2 + wall
            if np.any(high - low < 2 * reach):
                continue
            # Keep all four corners on the same contact patch, including
            # the material behind the engraving. Test the full solid below.
            safe = land.offset(-min(reach), circular_segments=12)
            for x, y in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                if safe.is_empty():
                    break
                safe = safe ^ land.translate(reach * [x, y])
            if safe.is_empty():
                continue
            # Reserved regions already include one full wall around each
            # connector. Only the ink footprint must stay clear of that wall.
            ink = reach - wall
            masks = [
                md.CrossSection.square(hi - lo + 2 * ink).translate(lo - ink)
                for lo, hi in keep
                if np.all(hi >= low) and np.all(lo <= high)
            ]
            if masks:
                safe = md.CrossSection.batch_boolean([safe, *masks], md.OpType.Subtract)
            if safe.is_empty():
                continue
            mid = (low + high) / 2
            choices = _candidates(safe)
            nearest = np.argsort(((choices - mid) ** 2).sum(axis=1), kind="stable")
            attempts = 0
            for xy in np.vstack((mid, choices[nearest])):
                if np.any(xy - reach < low - EPS) or np.any(xy + reach > high + EPS):
                    continue
                pos = np.empty(3)
                pos[[u, v]], pos[axis] = xy, level
                half = np.zeros(3)
                half[[u, v]] = reach
                first, last = pos - half, pos + half
                first[axis] -= depth
                last[axis] += depth
                envelopes = ((first, pos + half), (pos - half, last))
                if any(
                    np.any(p.low > lo + EPS)
                    or np.any(p.high < hi - EPS)
                    or not p.available(lo + wall * (lo < pos), hi - wall * (hi > pos))
                    for p, (lo, hi) in zip((a, b), envelopes, strict=True)
                ):
                    continue
                attempts += 1
                if all(
                    p.box or p.encloses(md.Manifold.cube(hi - lo).translate(lo), axes, side)
                    for p, side, (lo, hi) in zip((a, b), "ab", envelopes, strict=True)
                ):
                    for p, side, box in zip((a, b), "ab", envelopes, strict=True):
                        p.reserved.append(box)
                        p.marks.append((number, height, rotated, axes, pos, side))
                    return dict(xyz=(pos - origin).round(5).tolist(), height=height, rotated=rotated)
                if attempts >= 8:
                    break
    return None


def _blocked():
    raise CutError("Delene kan ikke skubbes sammen i én retning pr. trin. Justér målene.")


def _check_slide(pieces, origin, joints, axis, level, left, right, members):
    """Prove clearance for the entire straight motion, without frame sampling.

    Assemble the lower and upper subtrees first. Their original solids lie in
    disjoint half-spaces. Pins attached to other faces must stay in the same
    half-space as their owner. Only pins matching a socket on this seam may
    cross it. These are parallel and have constant cross section, so every
    intermediate penetration is contained in the final, verified socket.
    """
    for lo, hi, side in ((left[0], left[1], "a"), (right[0], right[1], "b")):
        for piece in pieces[lo - 1 : hi]:
            if piece.high[axis] > level + EPS if side == "a" else piece.low[axis] < level - EPS:
                _blocked()

    meeting = []
    for idx, joint in enumerate(joints):
        a, b = joint["parts"]
        k = joint["axis"]
        center = np.asarray(joint["xyz"]) + origin
        radius = joint["diameter"] / 2
        if idx in members:
            if not (left[0] <= a <= left[1] and right[0] <= b <= right[1]):
                _blocked()
            if k != axis or abs(center[axis] - level) > EPS:
                _blocked()
            if any(math.dist(center, xy) < radius + r - EPS for xy, r in meeting):
                _blocked()
            meeting.append((center, radius))
            continue
        if not left[0] <= a <= right[1]:
            continue
        if joint["loose"] and not left[0] <= b <= right[1]:
            # Insert loose dowels only when their own seam is assembled.
            continue
        start = center[axis] - (radius if k != axis else (joint["depth"] if joint["loose"] else 0))
        end = center[axis] + (radius if k != axis else joint["depth"])
        if end > level + EPS if a <= left[1] else start < level - EPS:
            _blocked()


def assembly(nodes, pieces, origin, contacts, joints, engrave, wall, progress=None):
    """Group all simultaneous matches into one post-order insertion per plane."""
    steps, pairs, unmarked = [], [], []
    pending = dict(contacts)
    claimed = set()

    def visit(index):
        axis, offset, lower, upper = nodes[index][:4]
        if axis < 0:
            return [offset + 1, offset + 1]
        left, right = visit(lower), visit(upper)
        if axis == 3:
            # An existing oblique gap separates two independent source shells.
            return [left[0], right[1]]
        level = origin[axis] + offset
        matches, members = [], set()
        matching = [
            (i, j)
            for i in range(left[0], left[1] + 1)
            for j in range(right[0], right[1] + 1)
            if (i, j) in pending
        ]
        step = len(steps) + 1
        for seq, (i, j) in enumerate(matching, 1):
            axes, plane, section, pins = pending.pop((i, j))
            if progress:
                done = len(contacts) - len(pending)
                progress(
                    61 + int(9 * done / len(contacts)),
                    f"Kontrollerer samletrin · {done} af {len(contacts)}",
                )
            if axes[0] != axis or abs(plane - level) > EPS:
                _blocked()
            number = str(step) if len(matching) == 1 else f"{step}.{seq}"
            label = None
            if engrave:
                label = _place(pieces[i - 1], pieces[j - 1], axes, plane, section, number, wall, origin)
                if not label:
                    unmarked.append(number)
            pairs.append(dict(number=number, parts=[i, j], joints=pins, label=label))
            matches.append(len(pairs) - 1)
            members.update(pins)
        if matches:
            _check_slide(pieces, origin, joints, axis, level, left, right, members)
            claimed.update(members)
            steps.append(dict(a=left, b=right, axis=axis, matches=matches))
        return [left[0], right[1]]

    roots = nodes[0][2:4] if nodes[0][0] == 3 else [0]
    groups = [visit(root) for root in roots]
    if pending or claimed != set(range(len(joints))):
        _blocked()
    return dict(steps=steps, pairs=pairs, groups=groups, engraved=engrave, unmarked=unmarked)

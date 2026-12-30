"""Plan straight insertions and cut readable matching numbers into contact faces."""

import math
from copy import copy
from functools import cache, lru_cache

import manifold3d as md
import numpy as np

from slice_connectors import _candidates, pin_centres
from slice_planner import NoRoom
from slice_planes import (
    Incline,
    basis,
    coordinates,
    describe,
    direction,
    normal,
    pin_range,
    transform_box,
)

DEPTH = 0.5
EPS = 0.00005
STROKE = 0.15
MIN_DIGIT = 3.2
NORMAL_DIGIT = 5.6
NO_LABEL_ROOM = (
    "Der blev ikke fundet plads til læsbare samlenumre på begge sider af alle samlinger. "
    "Prøv større dele, rotér modellen, eller slå indgravering fra."
)
SEGMENTS = ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "acdefg", "abc", "abcdefg", "abcdfg")


def _widths(compact):
    # Condense the counters and tracking, never the strokes. At 3.2 mm
    # the narrowest gap between adjacent characters is still 0.512 mm.
    return (0.48, 0.16) if compact else (0.60, 0.19)


def _dimensions(number, height, compact=False):
    # Include a separate baseline to make 6, 9 and upside-down groups unambiguous.
    text = str(number)
    wide, narrow = _widths(compact)
    width = sum(narrow if digit == "1" else wide for digit in text) + narrow * (len(text) - 1)
    return height * np.array([max(0.55, width), 1 + 2 * STROKE])


def _minimum_tenths(nozzle):
    # Keep both the strokes and the gap above the underline at least one
    # nominal extrusion width across. Use the same floor during cut planning.
    return math.ceil(10 * max(MIN_DIGIT, 1.05 * nozzle / STROKE) - EPS)


def minimum_footprint(number, wall, nozzle):
    return _dimensions(number, _minimum_tenths(nozzle) / 10, True) + 2 * wall


def label_centres(land, reach):
    """Candidate centres with all four corners on the overlapping material."""
    # A centre exactly on the feasible boundary can collapse to a point.
    # Expand only this search by the numerical tolerance. The final probes
    # use the real 3D envelope, including walls and recess depth.
    safe = land.offset(-min(reach) + EPS, circular_segments=12)
    for x, y in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        if safe.is_empty():
            break
        safe = safe ^ land.translate((reach - EPS) * [x, y])
    return safe


@lru_cache(maxsize=256)
def _number(number, compact=False):
    """Continuous strokes, with no dependency on fonts installed on the host."""
    wide, narrow = _widths(compact)
    width, height = _dimensions(number, 1, compact)
    left = -width / 2
    bottom = -height / 2
    bars = [md.CrossSection.square((width, STROKE)).translate((left, bottom))]
    bottom += 2 * STROKE
    if str(number) == "1":
        left += (width - narrow) / 2
    for digit in str(number):
        for segment in SEGMENTS[int(digit)]:
            if segment in "adg":
                y = {"a": 0.85, "g": 0.425, "d": 0}[segment]
                offset, size = (0, y), (wide, STROKE)
            else:
                x = (narrow - STROKE) / 2 if digit == "1" else (0 if segment in "ef" else wide - STROKE)
                offset, size = (x, 0.425 if segment in "bf" else 0), (STROKE, 0.575)
            bars.append(md.CrossSection.square(size).translate((left + offset[0], bottom + offset[1])))
        left += (narrow if digit == "1" else wide) + narrow
    return md.CrossSection.batch_boolean(bars, md.OpType.Add).simplify(0.00001)


def stamp(number, height, rotated, axes, center, side, compact=False):
    """Look at each face from outside, keeping its vertical direction fixed."""
    shape = _number(number, compact).scale((height, height))
    transform = basis(axes)
    if rotated:
        transform[:, [0, 1]] = transform[:, [1, 0]] * [1, -1]
    if side == "b":
        transform[:, [0, 2]] *= -1
    # The outer 0.1 mm crosses the cutting plane, avoiding coincident faces.
    offset = center - DEPTH * transform[:, 2]
    return shape.extrude(DEPTH + 0.1).transform(np.column_stack((transform, offset)))


def _alternatives(a, b, axes, level, section, slots, count):
    """Reposition one or two pins on one connected patch without resizing.

    On axial faces moving sideways cannot change the outside dimensions.
    Keep the original solution on sloping faces and on separate patches.
    """
    if count not in (1, 2) or isinstance(axes, Incline) or len(section.decompose()) != 1:
        return None
    tools = a.tools[slots[0] : slots[0] + count]
    choice = tools[0][2]
    safe = pin_centres(section, a.aligned(axes), b.aligned(axes), level, choice)
    if safe.is_empty() or len(safe.decompose()) != 1:
        return None
    k, u, v = axes
    old = np.array([point[[u, v]] for _, point, _, _ in tools])
    lo, hi = np.array(safe.bounds()).reshape(2, 2)
    mid = (lo + hi) / 2
    edges = [np.where(np.eye(2, dtype=bool), end, mid) for end in (lo, hi)]
    points = np.vstack((old, *edges, _candidates(safe)))
    # Prefer the least movement. Never bring a pair closer together.
    if count == 2:
        distance = np.linalg.norm(points[:, None] - points, axis=2)
        i, j = np.where(np.triu(distance >= distance[0, 1] - EPS, 1))
        cost = np.minimum(distance[0, i] + distance[1, j], distance[0, j] + distance[1, i])
        options = np.column_stack((i, j))[np.argsort(cost, kind="stable")]
    else:
        options = np.argsort(np.linalg.norm(points - old, axis=1), kind="stable")[:, None]
    extent = np.full(3, choice.reach)
    extent[k] = 0
    n = normal(k)
    checks = 0

    @cache
    def probe(index):
        nonlocal checks
        if checks >= 32:
            return None
        checks += 1
        point = coordinates(axes) @ np.array([*points[index], level])
        regions = (
            (point - extent - n * choice.distance("a"), point + extent),
            (point - extent, point + extent + n * choice.distance("b")),
        )
        if a.fits(axes, point, choice, "a", regions[0]) and b.fits(axes, point, choice, "b", regions[1]):
            return point, regions
        return None

    def arrange(center, ink):
        free = np.any(np.abs(center - points) >= ink + choice.reach + EPS, axis=1)
        for indices in options[free[options].all(axis=1)]:
            placement = [probe(i) for i in indices]
            if all(placement):
                return placement
        return None

    return arrange


def _place(
    a, b, axes, level, section, number, wall, origin, nozzle=0.4, *, compact=False, move=None, minimum=False
):
    """Find a common footprint with solid material behind BOTH recesses."""
    matrix = coordinates(axes)
    low, high = np.array(section.bounds()).reshape(2, 2)
    smallest = _minimum_tenths(nozzle)
    preferred = smallest if minimum else max(smallest, round(10 * NORMAL_DIGIT))
    unit = _dimensions(number, 1, compact)
    room = high - low - 2 * wall
    upper = math.floor(10 * max(min(room / unit), min(room / unit[::-1])) + EPS)
    if upper < smallest:
        return None
    depth = wall + DEPTH
    if min(level - a.aligned(axes).bounding_box()[2], b.aligned(axes).bounding_box()[5] - level) < depth:
        return None
    land = section ^ a.aligned(axes).slice(level - depth + EPS) ^ b.aligned(axes).slice(level + depth - EPS)
    if land.is_empty():
        return None

    original = a, b
    if move:
        # Try the number in the space currently occupied by this pair's
        # pins. Keep every other pin, wall and previously accepted mark.
        slots, rows = move
        a, b = copy(a), copy(b)
        for part, start in zip((a, b), slots, strict=True):
            part.reserved = part.reserved[:start] + part.reserved[start + len(rows) :]
        arrange = _alternatives(a, b, axes, level, section, slots, len(rows))
        if arrange is None:
            return None

    keep = []
    for lo, hi in a.reserved + b.reserved:
        lo, hi = transform_box(matrix.T, lo, hi)
        if lo[2] < level + DEPTH and hi[2] > level - DEPTH:
            keep.append((lo[:2], hi[:2]))

    def fit(tenths):
        dim = unit * (tenths / 10)
        for rotated in (False, True):
            reach = (dim[::-1] if rotated else dim) / 2 + wall
            if np.any(high - low + EPS < 2 * reach):
                continue
            safe = label_centres(land, reach)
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
            # The closest points can all graze the very same hole or ridge.
            # Interleave the largest triangle interiors with the central
            # choices so a tiny bore cannot hide the rest of a broad face.
            order = dict.fromkeys(np.column_stack((nearest, np.arange(len(choices)))).ravel())
            candidates = np.vstack((mid, choices[list(order)]))
            if minimum and not (inside := safe.offset(-0.04, circular_segments=8)).is_empty():
                # This number has to go in before the pins. Start at the
                # end leaving the broadest strip for a pin and its wall.
                inner = _candidates(inside)
                room = np.maximum(inner - low, high - inner) - ink
                best = room.max(axis=1).argmax()
                candidates = np.vstack((inner[best], candidates))
            for xy in candidates:
                if np.any(xy - reach < low - EPS) or np.any(xy + reach > high + EPS):
                    continue
                pos = np.array([*xy, level])
                half = np.array([*reach, 0])
                first, last = pos - half, pos + half
                first[2] -= depth
                last[2] += depth
                envelopes = ((first, pos + half), (pos - half, last))
                boxes = [transform_box(matrix, lo, hi) for lo, hi in envelopes]
                if any(
                    np.any(p.low > start + EPS)
                    or np.any(p.high < end - EPS)
                    or not p.available(*transform_box(matrix, lo + wall * (lo < pos), hi - wall * (hi > pos)))
                    for p, (lo, hi), (start, end) in zip((a, b), envelopes, boxes, strict=True)
                ):
                    continue
                attempts += 1
                if all(
                    p.box
                    or p.encloses(
                        md.Manifold.cube(hi - lo).transform(np.column_stack((matrix, matrix @ lo))),
                        axes,
                        side,
                    )
                    for p, side, (lo, hi) in zip((a, b), "ab", envelopes, strict=True)
                ):
                    placements = arrange(xy, ink) if move else ()
                    if placements is not None:
                        return matrix @ pos, rotated, boxes, placements
                if attempts >= 8:
                    break
        return None

    # Both orientations and both sides must pass the same checks. Probe
    # without reserving any space until we know the largest fitting size.
    size = min(preferred, upper)
    match = fit(size)
    if match is None:
        if size == smallest or (match := fit(smallest)) is None:
            return None
        size, stop = smallest, size
        while stop - size > 1:
            trial = (size + stop) // 2
            candidate = fit(trial)
            if candidate is None:
                stop = trial
            else:
                size, match = trial, candidate
    pos, rotated, boxes, placements = match
    height = size / 10
    if move:
        for index, (point, regions) in enumerate(placements):
            rows[index]["xyz"] = (point - origin).round(5).tolist()
            for part, slot, region in zip(original, slots, regions, strict=True):
                tool = slot + index
                _, _, spec, side = part.tools[tool]
                part.tools[tool] = (axes, point, spec, side)
                part.reserved[tool] = region
    for p, side, box in zip(original, "ab", boxes, strict=True):
        p.reserved.append(box)
        p.marks.append((number, height, rotated, axes, pos, side, compact))
    return dict(xyz=(pos - origin).round(5).tolist(), height=height, rotated=rotated, compact=compact)


def reserve_numbers(pieces, faces, pairs, wall, origin, nozzle):
    """Reserve the tightest numbers before searching for compatible pins."""
    for part in pieces:
        part.tools.clear()
        part.reserved.clear()
        part.marks.clear()
    reserved = {}
    for pair in pairs:
        i, j = pair["parts"]
        number = pair["number"]
        axes, plane, section = faces[i, j]
        label = _place(
            pieces[i - 1],
            pieces[j - 1],
            axes,
            plane,
            section,
            number,
            wall,
            origin,
            nozzle,
            compact=True,
            minimum=True,
        )
        if not label:
            return None
        reserved[i, j, number] = label
    return reserved


def _blocked():
    raise NoRoom("Delene kan ikke skubbes sammen i én retning pr. trin. Justér målene.")


def _check_slide(pieces, origin, joints, axis, level, left, right, members):
    """Prove clearance for the entire straight motion, without frame sampling.

    Assemble the lower and upper subtrees first. Their original solids lie in
    disjoint half-spaces. Dowels in finished subassemblies stay in the same
    half-space as both their sockets. Only dowels matching this seam may
    cross it. These are parallel and have constant cross section, so every
    intermediate penetration is contained in the final, verified socket.
    """
    n = normal(axis)
    for lo, hi, side in ((left[0], left[1], "a"), (right[0], right[1], "b")):
        for piece in pieces[lo - 1 : hi]:
            if isinstance(axis, Incline):
                box = piece.aligned(axis).bounding_box()
                low, high = box[2], box[5]
            else:
                low, high = piece.low[axis], piece.high[axis]
            if high > level + EPS if side == "a" else low < level - EPS:
                _blocked()

    meeting = []
    for idx, joint in enumerate(joints):
        a, b = joint["parts"]
        k = Incline(tuple(joint["normal"])) if "normal" in joint else joint["axis"]
        center = np.asarray(joint["xyz"]) + origin
        radius = joint["diameter"] / 2
        if idx in members:
            if not (left[0] <= a <= left[1] and right[0] <= b <= right[1]):
                _blocked()
            if k != axis or abs(center @ n - level) > EPS:
                _blocked()
            if any(math.dist(center, xy) < radius + r - EPS for xy, r in meeting):
                _blocked()
            meeting.append((center, radius))
            continue
        if not (left[0] <= a <= right[1] and left[0] <= b <= right[1]):
            # Insert loose dowels only when their own seam is assembled.
            continue
        start, end = pin_range(center, radius, joint["depth"], normal(k), n)
        if end > level + EPS if a <= left[1] else start < level - EPS:
            _blocked()


def assembly(
    nodes, pieces, origin, contacts, joints, engrave, wall, progress=None, nozzle=0.4, reserved=None
):
    """Group all simultaneous matches into one post-order insertion per plane."""
    steps, pairs, unmarked = [], [], []
    pending = dict(contacts)
    claimed = set()
    motions = []

    def visit(index):
        axis, offset, lower, upper = nodes[index][:4]
        if axis < 0:
            return [offset + 1, offset + 1]
        left, right = visit(lower), visit(upper)
        if axis == 3:
            # An existing oblique gap separates two independent source shells.
            return [left[0], right[1]]
        if axis == 4:
            axis = Incline(tuple(nodes[index][4:]))
        level = origin @ normal(axis) + offset
        matches, members = [], set()
        matching = (
            (i, j)
            for i in range(left[0], left[1] + 1)
            for j in range(right[0], right[1] + 1)
            if (i, j) in pending
        )
        for i, j in matching:
            axes, plane, section, pins, slots = pending.pop((i, j))
            if progress:
                done = len(contacts) - len(pending)
                progress(
                    61 + int(9 * done / len(contacts)),
                    f"Kontrollerer samletrin · {done} af {len(contacts)}",
                )
            if direction(axes) != axis or abs(plane - level) > EPS:
                _blocked()
            # One permanent number per contact, independent of the motion.
            # A common face can meet several parts during the same step.
            number = str(len(pairs) + 1)
            label = reserved.get((i, j, number)) if reserved else None
            if engrave and not label:
                args = pieces[i - 1], pieces[j - 1], axes, plane, section, number, wall, origin, nozzle
                label = _place(*args) or _place(*args, compact=True)
                if label is None and pins:
                    move = slots, [joints[idx] for idx in pins]
                    label = _place(*args, compact=True, move=move)
                if not label:
                    unmarked.append(number)
            pairs.append(dict(number=number, parts=[i, j], joints=pins, label=label))
            matches.append(len(pairs) - 1)
            members.update(pins)
        if matches:
            motions.append((axis, level, left, right, members))
            claimed.update(members)
            entry = dict(a=left, b=right, **describe(axis), matches=matches)
            if isinstance(axis, Incline):
                # Move the upper subtree towards the lower one, along -N.
                k = axis.axis
                tilt = max((i for i in range(3) if i != k), key=lambda i: abs(axis.normal[i]))
                angle = round(math.degrees(math.acos(axis.normal[k])))
                sign = "-" if axis.normal[tilt] > 0 else "+"
                entry["direction"] = f"-{'XYZ'[k]}, {angle}° mod {sign}{'XYZ'[tilt]}"
            steps.append(entry)
        return [left[0], right[1]]

    roots = nodes[0][2:4] if nodes[0][0] == 3 else [0]
    try:
        groups = [visit(root) for root in roots]
    finally:
        # A retry should release the previous contact sections immediately.
        visit = None
    if pending or claimed != set(range(len(joints))):
        _blocked()
    # Check all insertions after the final locations of the pins are known.
    for motion in motions:
        _check_slide(pieces, origin, joints, *motion)
    return dict(steps=steps, pairs=pairs, groups=groups, engraved=engrave, unmarked=unmarked)

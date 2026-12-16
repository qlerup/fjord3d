"""Solid connector geometry and deterministic, section-aware pin placement."""

import math
from dataclasses import dataclass, replace

import manifold3d as md
import numpy as np

from slice_planes import AXES, Incline, basis


class CutError(ValueError):
    """An actionable message that may be shown in the slicer."""


MAX_PINS = 24


def number(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise CutError(f"{label} skal være mellem {low:g} og {high:g}.")
    return float(value)


def pin(shape, radius, length):
    """The diameter of a polygon is measured across flats."""
    if shape == "square":
        return md.Manifold.cube((2 * radius, 2 * radius, length)).translate((-radius, -radius, 0))
    if shape == "hex":
        return md.Manifold.cylinder(length, radius / math.cos(math.pi / 6), circular_segments=6)
    return md.Manifold.cylinder(length, radius, circular_segments=64)


def bounds(body):
    return np.asarray(body.bounding_box()).reshape((2, 3))


@dataclass(frozen=True)
class Joint:
    mode: str
    shape: str
    side: str
    gap: float
    extra: float
    wall: float
    diameter: float
    depth: float

    @classmethod
    def read(cls, options, auto=False):
        mode = options.get("mode")
        shape = options.get("shape", "round")
        side = options.get("side", "a")
        if mode not in ("plug", "dowel") or shape not in ("round", "hex", "square") or side not in ("a", "b"):
            raise CutError("Vælg en gyldig samling, form og side.")
        return cls(
            mode,
            shape,
            side,
            number(options.get("clearance", 0.15), 0, 5, "Tolerancen pr. side"),
            number(options.get("extra", 0.2), 0, 5, "Ekstra huldybde"),
            number(options.get("wall", 1), 1, 10, "Kantafstand"),
            0 if auto else number(options.get("diameter"), 0.5, 100, "Diameter"),
            0 if auto else number(options.get("depth"), 0.25, 100, "Dybde"),
        )

    def socket(self, side):
        return self.mode == "dowel" or self.side != side

    @property
    def outer(self):
        # The 64-gon's edge, not its vertices, must leave the required wall.
        return (
            self.diameter / 2
            + self.gap
            + self.wall / (math.cos(math.pi / 64) if self.shape == "round" else 1)
        )

    @property
    def reach(self):
        return self.outer * {"round": 1, "hex": 2 / math.sqrt(3), "square": math.sqrt(2)}[self.shape]

    def distance(self, side):
        return self.wall + (self.depth + self.extra if self.socket(side) else 0.1)


def placed(axes, point, shape, radius, start, end):
    transform = basis(axes)
    origin = np.asarray(point, dtype=float) + start * transform[:, 2]
    return pin(shape, radius, end - start).transform(np.column_stack((transform, origin)))


def envelope(axes, point, spec):
    return placed(axes, point, spec.shape, spec.outer, -spec.distance("a"), spec.distance("b"))


def contains(body, solid):
    outside = solid - body
    return outside.status() == md.Error.NoError and outside.volume() <= 1e-7


def feature(axes, point, spec, side):
    if spec.socket(side):
        length = spec.depth + spec.extra
        start, end = (-length, 0.1) if side == "a" else (-0.1, length)
        return placed(axes, point, spec.shape, spec.diameter / 2 + spec.gap, start, end)
    start, end = (-0.1, spec.depth) if side == "a" else (-spec.depth, 0.1)
    return placed(axes, point, spec.shape, spec.diameter / 2, start, end)


def horizontal(body, axes):
    """Working plane XY matches the preview, including its Y cut orientation."""
    if isinstance(axes, Incline):
        return body.transform(np.column_stack((axes.basis.T, np.zeros(3))))
    if axes == AXES["z"]:
        return body
    return body.transform(np.column_stack((np.eye(3)[[axes[1], axes[2], axes[0]]], np.zeros(3))))


def _candidates(section):
    # Triangulation handles concavities and inner contours. The aligned grid
    # supplies symmetric choices for simple shapes; every point is checked in 3D.
    loops = section.to_polygons()
    xy = np.concatenate(loops)
    faces = md.triangulate(loops)
    if not len(faces):
        return xy[:64]
    a, b, c = xy[faces].transpose(1, 0, 2)
    ab, ac = b - a, c - a
    area = np.abs(ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0])
    centers = ((a + b + c) / 3)[np.argsort(-area, kind="stable")[:64]]
    return np.concatenate((centers, xy[:: max(1, len(xy) // 48)][:48]))


def _spread(section, count, spec, accept, reserve_label=False):
    """Cover separate islands before adding more pins to a connected face."""
    islands = sorted(section.decompose(), key=lambda s: -s.area())
    points = []
    calls = 0
    for i, island in enumerate(islands[:count]):
        if len(points) == count or calls >= 72:
            break
        low, high = np.array(island.bounds()).reshape(2, 2)
        mid = (low + high) / 2
        span = high - low
        # Prefer opposed pins inset from corners. Use one on a short land.
        n = max(1, count - len(points) - max(0, len(islands) - i - 1))
        if max(span) < spec.diameter * 1.6:
            n = 1
        delta = span * 0.29
        if n == 2 and reserve_label:
            # Leave a central strip for a readable digit when the land is
            # narrow. The full wall check still applies to both pins.
            k = np.argmax(span)
            delta[k] = min(0.46 * span[k], max(delta[k], spec.reach + 1.4))
        if n == 1:
            targets = [mid]
        elif n == 2 and min(span) < max(span) * 0.55:
            delta[np.argmin(span)] = 0
            targets = [mid - delta, mid + delta]
        else:
            targets = [mid - delta, mid + delta, mid + delta * [1, -1], mid + delta * [-1, 1]]
            if n > 4:
                targets += [
                    mid,
                    mid + delta * [0, 1],
                    mid + delta * [0, -1],
                    mid + delta * [1, 0],
                    mid + delta * [-1, 0],
                ]
        candidates = None
        for target in targets[:n]:

            def check(point):
                nonlocal calls
                point = np.round(point, 3)
                if any(math.dist(point, prev) < 2 * spec.reach + 0.4 for prev in points):
                    return False
                calls += 1
                if accept(point):
                    points.append(point)
                    return True
                return False

            if check(target):
                continue
            if candidates is None:
                candidates = _candidates(island)
            order = np.argsort(((candidates - target) ** 2).sum(axis=1), kind="stable")
            for index in order[:16]:
                if calls >= 72 or check(candidates[index]):
                    break
    return points


def pin_centres(section, lower, upper, plane, choice):
    """Conservative candidate centres at both socket depths, before 3D checks."""
    for solid, z in (
        (lower, plane - choice.distance("a") + 0.0001),
        (upper, plane + choice.distance("b") - 0.0001),
    ):
        section = section ^ solid.slice(z)
    return section.offset(-choice.reach - 0.04, circular_segments=24)


def propose(
    lower,
    upper,
    plane,
    spec,
    accept,
    *,
    count_limit=MAX_PINS,
    depth_limit=100,
    diameter_limit=100,
    section=None,
    reserve_label=False,
):
    """Find a printable standard size and safe positions on two aligned solids.

    Sections eliminate unsuitable regions cheaply. The caller tests each
    candidate's full 3D envelope, including walls, recesses and other joints.
    """
    lo = plane - lower.bounding_box()[2]
    hi = upper.bounding_box()[5] - plane
    if section is None:
        section = lower.slice(plane - 0.0001) ^ upper.slice(plane + 0.0001)
    if section.is_empty() or section.area() < 1e-6:
        return None, [], False
    if not count_limit:
        return None, [], True
    allowance = min(
        depth_limit,
        *(length - spec.wall - spec.extra for side, length in (("a", lo), ("b", hi)) if spec.socket(side)),
    )
    if allowance < 1 or min(lo, hi) < spec.wall + 0.1:
        return None, [], True
    x, y, right, top = section.bounds()
    width, height = right - x, top - y
    area = section.area()
    target = min(diameter_limit, max(1.5, min(min(width, height) * 0.22, math.sqrt(area) * 0.16, 8)))
    islands = len(section.decompose())
    count = min(
        count_limit,
        max(
            islands,
            1 if max(width, height) < 11 else 2,
            math.ceil(max(width, height) / 65),
            math.ceil(math.sqrt(area) / 55),
        ),
    )
    for diameter in (8, 6, 5, 4, 3, 2, 1.5):
        if diameter > target:
            continue
        depth = math.floor(min(allowance, max(1.5, diameter * 0.8)) * 10) / 10
        choice = replace(spec, diameter=diameter, depth=depth)
        safe = pin_centres(section, lower, upper, plane, choice)
        if safe.is_empty():
            continue
        points = _spread(safe, count, choice, lambda p, choice=choice: accept(choice, p), reserve_label)
        if points:
            return choice, points, True
    return None, [], True

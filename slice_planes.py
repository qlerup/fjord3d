"""Common coordinates for cutting, fitting and assembling planar joints.

The scalar offset of a plane is always a distance along its unit normal.
Axis-aligned plans retain their compact representation. A node of type 3
separates existing shells through air, type 4 is an actual inclined cut.
"""

from dataclasses import dataclass
from functools import cached_property

import numpy as np

AXES = {"x": (0, 1, 2), "y": (1, 0, 2), "z": (2, 0, 1)}
UNIT = np.eye(3)


@dataclass(frozen=True)
class Incline:
    normal: tuple

    @cached_property
    def axis(self):
        return int(np.argmax(np.abs(self.normal)))

    @cached_property
    def basis(self):
        """Columns are the two in-plane directions and the outward normal."""
        n = np.asarray(self.normal)
        v = UNIT[AXES["xyz"[self.axis]][2]]
        u = np.cross(v, n)
        u /= np.linalg.norm(u)
        return np.column_stack((u, np.cross(n, u), n))


def normal(axis):
    return np.asarray(axis.normal) if isinstance(axis, Incline) else UNIT[axis]


def frame(axis):
    return axis if isinstance(axis, Incline) else AXES["xyz"[axis]]


def direction(axes):
    return axes if isinstance(axes, Incline) else axes[0]


def describe(axis):
    if isinstance(axis, Incline):
        return {"axis": axis.axis, "normal": list(axis.normal)}
    return {"axis": axis}


def cut_node(axis, level, origin, left, right):
    offset = round(float(level - origin @ normal(axis)), 6)
    if isinstance(axis, Incline):
        return [4, offset, left, right, *axis.normal]
    return [axis, offset, left, right]


def basis(axes):
    """Right-handed transform used for physical features, including lettering."""
    if isinstance(axes, Incline):
        return axes.basis.copy()
    axis, u, v = axes
    transform = UNIT[:, [u, v, axis]]
    if axis == 1:
        transform[:, 0] *= -1
    return transform


def coordinates(axes):
    """Map XY section coordinates and signed height back to world space."""
    if isinstance(axes, Incline):
        return axes.basis
    axis, u, v = axes
    return UNIT[:, [u, v, axis]]


def pin_range(center, radius, depth, loose, pin_normal, plane_normal):
    """Support interval of a cylinder along a given plane normal."""
    projection = center @ plane_normal
    dot = float(pin_normal @ plane_normal)
    reach = radius * np.sqrt(max(0.0, 1 - dot * dot))
    start = -depth * dot if loose else 0
    end = depth * dot
    return projection + min(start, end) - reach, projection + max(start, end) + reach


def transform_box(matrix, lo, hi):
    center = matrix @ ((lo + hi) / 2)
    extent = np.abs(matrix) @ ((hi - lo) / 2)
    return center - extent, center + extent

"""Reduce preview geometry without punching holes through continuous surfaces."""

import gzip
import math
import os
import tempfile
from pathlib import Path

import numpy as np

MAX_PREVIEW_FACES = 200_000


def turntable_path(poster: Path) -> Path:
    return poster.with_suffix(".turn.gz")


def current_turntable(poster: Path):
    # Publish only a matched pair. If a render was interrupted between atomic
    # renames, the previous geometry must not be used with a different image.
    path = turntable_path(poster)
    try:
        if path.stat().st_mtime_ns == poster.stat().st_mtime_ns and not path.is_symlink():
            return path
    except OSError:
        pass
    return None


def write_turntable(poster: Path, triangles):
    """Save only positions. No file names, textures, metadata or external URLs."""
    points = np.asarray(triangles, dtype="<f4")
    if points.ndim != 3 or points.shape[1:] != (3, 3) or not 1 <= len(points) <= MAX_PREVIEW_FACES:
        raise ValueError("Ugyldig geometri i miniaturebilledet.")
    if not np.isfinite(points).all():
        raise ValueError("Ugyldige koordinater i miniaturebilledet.")
    stamp = poster.stat().st_mtime_ns
    with tempfile.NamedTemporaryFile(dir=poster.parent, suffix=".turn.tmp", delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_bytes(gzip.compress(points.tobytes(), compresslevel=2, mtime=0))
        os.utime(temp, ns=(stamp, stamp))
        temp.replace(turntable_path(poster))
    finally:
        temp.unlink(missing_ok=True)


def _cells(triangles, width):
    # CAD assemblies can be a long way from their coordinate origin.
    xyz = np.floor(triangles / width).astype(np.int64)
    return xyz.view("V24").reshape((-1, 3))


def _survivors(triangles, width):
    a, b, c = _cells(triangles, width).T
    return triangles[(a != b) & (b != c) & (a != c)]


def compact(blocks, limit):
    """Incrementally cluster vertices. Adjacent faces share one new position.

    The grid is anchored at zero and grows by powers of two. Once any two
    corners share a cell they stay together for the rest of the stream, so
    collapsed faces can be discarded even when the file is larger than RAM.
    Only thumbnail rendering uses this reduced geometry.
    """
    retained = []
    count = 0
    width = 0.0

    def reduce_mesh(points, target, step):
        if len(points) <= target:
            return points, step
        if not step:
            extent = float(np.ptp(points.reshape(-1, 3), axis=0).max())
            step = max(0.000001, extent * 0.7 / math.sqrt(limit))
        while len(points) > target:
            step *= 2
            smaller = _survivors(points, step)
            if not len(smaller) or step > np.max(np.abs(points)):
                # Very coarse repeated faces, including triangles straddling
                # zero that can never collapse. Keep distinct cell triplets
                # across the full mesh rather than cropping its last objects.
                cells = _cells(points, step / 2).view("V72").ravel()
                _, keep = np.unique(cells, return_index=True)
                if len(keep) > target:
                    keep = keep[np.linspace(0, len(keep) - 1, target, dtype=int)]
                return points[keep], step / 2
            points = smaller
        return points, step

    for block in blocks:
        points = np.ascontiguousarray(block, dtype=np.float32)
        if not points.size:
            continue
        if points.ndim != 3 or points.shape[1:] != (3, 3):
            raise ValueError("Ugyldig geometri i miniaturebilledet.")
        if not np.isfinite(points).all() or np.max(np.abs(points)) > 1e9:
            raise ValueError("Modellen har ugyldige koordinater.")
        if width:
            points = _survivors(points, width)
        if not len(points):
            continue
        retained.append(points)
        count += len(points)
        if count > limit * 3:
            points, width = reduce_mesh(np.concatenate(retained), limit * 2, width)
            retained = [points]
            count = len(points)

    if not count:
        raise ValueError("Mesh is empty")
    points, width = reduce_mesh(np.concatenate(retained), limit, width)
    if not width:
        return points

    _, indices = np.unique(_cells(points, width).ravel(), return_inverse=True)
    indices = indices.ravel()
    positions = points.reshape(-1, 3)
    weights = np.bincount(indices)
    centers = np.column_stack([np.bincount(indices, values) / weights for values in positions.T])
    return centers[indices].reshape(-1, 3, 3).astype(np.float32)

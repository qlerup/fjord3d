"""Inspect exact STL edges in disk buckets. Repair only a separate, verified copy."""

import hashlib
import math
import tempfile
from collections import Counter
from itertools import pairwise
from pathlib import Path

import manifold3d as md
import numpy as np

import slice_geometry
import slice_stl
from slice_connectors import CutError

# Coordinates are canonical binary STL vertices, including after 3MF import.
# Hashes only choose disk buckets. Matching always compares all 24 edge bytes.
MAX_BAD = 100_000
BLOCK = 32768
FAILED = "Kan ikke lukke overfladen sikkert. Originalen er bevaret. Prøv Reparer i Bambu Studio."
EDGE = np.dtype([("vertices", "<f4", (2, 3)), ("sign", "i1")])


def _source(path, options):
    if path.suffix.lower() == ".stl":
        yield from slice_stl.triangles(path, slice_geometry.MAX_STL_BYTES // 50)
    else:
        mesh = slice_geometry.project_mesh(
            path,
            plate=options.get("source_plate", 1),
            source_model=options.get("source_model"),
            compact=True,
        )
        for start in range(0, len(mesh.faces), BLOCK):
            yield np.asarray(mesh.vertices[mesh.faces[start : start + BLOCK]], dtype="<f4")


def _records(tri):
    a, b, c = tri.transpose(1, 0, 2)
    normals = np.cross(b.astype("d") - a, c.astype("d") - a)
    keep = np.any(normals != 0, 1)
    return keep, normals


def _buckets(tri, count):
    # Compare lexicographically in uint32 space (including negative coords).
    bits = tri.view("<u4")
    h = (bits[:, :, 0] * 0x9E3779B1) ^ (bits[:, :, 1] * 0x85EBCA77) ^ (bits[:, :, 2] * 0xC2B2AE3D)
    h ^= h >> 16
    bucket = ((h ^ np.roll(h, -1, axis=1)) % count).ravel()
    nxt = np.roll(bits, -1, axis=1)
    equal = bits == nxt
    lt = bits < nxt
    forward = (lt[:, :, 0] | (equal[:, :, 0] & (lt[:, :, 1] | (equal[:, :, 1] & lt[:, :, 2])))).ravel()
    edges = np.empty(len(bucket), dtype=EDGE)
    start, end = tri.reshape(-1, 3), nxt.view("<f4").reshape(-1, 3)
    edges["vertices"][:, 0] = np.where(forward[:, None], start, end)
    edges["vertices"][:, 1] = np.where(forward[:, None], end, start)
    edges["sign"] = np.where(forward, 1, -1)
    order = bucket.argsort(kind="stable")
    sizes = np.bincount(bucket, minlength=count)
    for i, block in enumerate(np.split(edges[order], np.cumsum(sizes)[:-1])):
        if len(block):
            yield i, block


class Audit:
    def __init__(self):
        self.open = []
        self.nonmanifold = []
        self.reversed = []
        self.degenerate = 0
        self.faces = 0
        self.volume = 0
        self.hash = hashlib.sha256()

    def info(self):
        return {
            "open": len(self.open),
            "nonmanifold": len(self.nonmanifold),
            "reversed": len(self.reversed),
            "degenerate": self.degenerate,
            "inverted": bool(self.volume < 0),
            "triangles": self.faces,
            "signature": self.hash.hexdigest(),
            "needsRepair": bool(
                self.open or self.nonmanifold or self.reversed or self.degenerate or self.volume < 0
            ),
        }

    def check(self, path):
        if path.stat().st_size > 32 * 1024**2:
            raise CutError("For mange gentagne kanter i modellen. Reparér filen før import.")
        edges = np.fromfile(path, dtype=EDGE)
        keys = edges["vertices"].copy().reshape(-1, 6).view("V24").ravel()
        order = keys.argsort()
        keys = keys[order]
        starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]])
        counts = np.diff(np.r_[starts, len(keys)])
        balance = np.add.reduceat(edges["sign"][order], starts)
        bad = (counts != 2) | (balance != 0)
        if bad.sum() + len(self.open) + len(self.nonmanifold) + len(self.reversed) > MAX_BAD:
            raise CutError("Modellen har for mange defekte kanter. Reparér filen før import.")
        for k in np.flatnonzero(bad):
            i = order[starts[k]]
            a, b = edges["vertices"][i].tolist()
            if edges["sign"][i] < 0:
                a, b = b, a
            pair = (tuple(a), tuple(b))
            if counts[k] == 1:
                self.open.append(pair)
            elif counts[k] == 2:
                self.reversed.append(pair)
            else:
                self.nonmanifold.append(pair)


def inspect(path, options, directory, report):
    audit = Audit()
    size = path.stat().st_size
    buckets = min(128, max(1, math.ceil(size / (3 * 1024**2)))) if path.suffix.lower() == ".stl" else 36
    files = [directory / f"edges-{i}" for i in range(buckets)]
    report(2, "Kontrollerer modellens overflade")
    for tri in _source(path, options):
        tri = np.ascontiguousarray(tri, dtype="<f4")
        if not np.isfinite(tri).all() or np.max(np.abs(tri)) > 1e6:
            raise CutError("Modellen har ugyldige koordinater.")
        tri[tri == 0] = 0
        audit.hash.update(tri)
        audit.faces += len(tri)
        keep, normals = _records(tri)
        audit.degenerate += len(tri) - int(keep.sum())
        audit.volume += np.einsum("ij,ij->", tri[:, 0], normals) / 6
        for i, block in _buckets(tri[keep], buckets):
            with files[i].open("ab") as out:
                out.write(block)
    if audit.faces <= audit.degenerate:
        raise CutError("Modellen indeholder ingen gyldige trekanter.")
    for i, file in enumerate(files):
        if file.exists():
            audit.check(file)
            file.unlink()
        report(20 + int(75 * (i + 1) / len(files)), "Kontrollerer kanter")
    return audit


def _patch(loop):
    """Fill a local boundary in its best-fit plane without moving the rim."""
    if len(loop) < 3 or len(loop) > 1024:
        raise CutError(FAILED)
    if len(loop) == 3:
        return loop[None]
    center = loop.mean(axis=0)
    _, _, axes = np.linalg.svd(loop - center, full_matrices=False)
    local = (loop - center) @ axes.T
    if np.ptp(local[:, 2]) > max(0.5, 0.02 * np.ptp(local[:, :2], axis=0).max()):
        raise CutError(FAILED)
    xy = local[:, :2].copy()
    x, y = xy.T
    if np.dot(x, np.roll(y, -1)) < np.dot(y, np.roll(x, -1)):
        xy[:, 0] *= -1
    # A new centre avoids reusing an existing diagonal across a small tear.
    if len(loop) <= 16 and np.linalg.norm(np.ptp(loop, axis=0)) <= 0.5:
        return np.stack(
            (loop, np.roll(loop, -1, axis=0), np.broadcast_to(center, loop.shape)),
            axis=1,
        )
    faces = md.triangulate([xy], epsilon=1e-10, allow_convex=False)
    if len(faces) != len(loop) - 2:
        raise CutError(FAILED)
    return loop[faces]


def _straight_seams(edges):
    """Match T-junctions by splitting the long edge at existing vertices.

    A row of collinear zero-area triangles is common on 3MF base plates.
    Filling it as a hole would just recreate the same invalid triangles.
    """
    from slice_staged import _loops

    seams = {}
    if not edges:
        return seams
    try:
        for loop in _loops(np.array(edges)):
            # A flattened strip can have intermediate corners on *both*
            # sides (A-P-B and B-Q-A). Subdivide both along the same line.
            dim = np.ptp(loop, axis=0).argmax()
            order = np.argsort(loop[:, dim])
            chain = loop[order]
            axis = chain[-1] - chain[0]
            if np.linalg.norm(np.cross(chain - chain[0], axis), axis=1).max() > 1e-10:
                continue
            rank = np.argsort(order)
            steps = np.roll(rank, -1) - rank
            # Each sub-edge must be covered exactly once in each direction.
            if np.any(np.diff(chain[:, dim]) <= 0) or abs(steps).sum() != 2 * (len(loop) - 1):
                continue
            for i in np.flatnonzero(abs(steps) > 1):
                a, b = rank[i], rank[i] + steps[i]
                seams[tuple(chain[a]), tuple(chain[b])] = (
                    chain[a : b + 1] if a < b else chain[b : a + 1][::-1]
                )
    except CutError:
        # Removing the non-manifold neighbourhood can close an incomplete rim.
        return {}
    return seams


def _orient(path, options, target):
    """Keep the original triangles when duplicate faces or winding are the problem.

    Follow pairs of edges on a bounded indexed mesh. Prefer the solution that
    changes the fewest faces of each shell. Leave ambiguous edges to rim repair.
    """
    triangles = np.concatenate(list(_source(path, options)))
    triangles[triangles == 0] = 0
    triangles = triangles[_records(triangles)[0]]
    _, ids = np.unique(triangles.view("V12").ravel(), return_inverse=True)
    faces = ids.reshape(-1, 3)
    _, unique = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
    unique.sort()
    faces, triangles = faces[unique], triangles[unique]
    starts = faces.ravel()
    ends = np.roll(faces, -1, axis=1).ravel()
    keys = np.minimum(starts, ends) * (int(faces.max()) + 1) + np.maximum(starts, ends)
    order = keys.argsort()
    offsets = np.flatnonzero(np.r_[True, np.diff(keys[order]) != 0, True])
    pairs = offsets[:-1][np.diff(offsets) == 2]
    adjacent = [[] for _ in faces]
    for a, b in zip(order[pairs].tolist(), order[pairs + 1].tolist()):
        flip = int(starts[a] == starts[b])
        adjacent[a // 3].append((b // 3, flip))
        adjacent[b // 3].append((a // 3, flip))
    flips = np.full(len(faces), -1, dtype="i1")
    for start in range(len(faces)):
        if flips[start] >= 0:
            continue
        flips[start] = 0
        component = [start]
        for i in component:
            for other, flip in adjacent[i]:
                required = int(flips[i]) ^ flip
                if flips[other] < 0:
                    flips[other] = required
                    component.append(other)
                elif flips[other] != required:
                    raise CutError(FAILED)
        if int(flips[component].sum()) * 2 > len(component):
            flips[component] ^= 1
    mask = flips.astype(bool)
    triangles[mask] = triangles[mask, ::-1]
    data = np.zeros(len(faces), dtype=slice_stl.RECORD)
    data["points"] = triangles
    with target.open("xb") as file:
        file.write(bytes(80) + len(data).to_bytes(4, "little"))
        file.write(data)


def _write(path, options, audit, output, *, straight_only=False):
    from slice_staged import _loops

    # Drop only the immediate triangle fan of a multiply occupied edge.
    # An ordinary open rim keeps its existing vertices and triangles.
    bad = {v for pair in audit.nonmanifold + audit.reversed for v in pair}
    points = np.asarray(list(bad), dtype="<f4").reshape(-1, 3).view("V12").ravel()
    rim = Counter((b, a) for a, b in audit.open)
    seams = _straight_seams(audit.open)
    for (a, b), chain in seams.items():
        del rim[b, a]
        for x, y in pairwise(chain):
            del rim[tuple(x), tuple(y)]
    if straight_only:
        # A freshly generated STL may have rounded a thin strip onto one
        # straight edge. Only subdivide that edge at its existing vertices.
        # No patching, vertex displacement, face removal or reorientation.
        if bad or rim or sum(len(chain) - 2 for chain in seams.values()) != audit.degenerate:
            raise CutError(FAILED)
        if any(np.any(np.cross(c - c[0], c[-1] - c[0])) for c in seams.values()):
            raise CutError(FAILED)
    starts = np.array([a for a, b in seams], dtype="<f4").reshape(-1, 3).view("V12").ravel()
    count = 0
    removed = 0
    with output.open("xb") as file:
        file.write(bytes(84))

        def emit(tri):
            nonlocal count
            if audit.volume < 0:
                tri = tri[:, ::-1]
            keep, normals = _records(tri)
            if not keep.all():
                raise CutError(FAILED)
            data = np.zeros(len(tri), dtype=slice_stl.RECORD)
            data["points"] = tri
            data["normal"] = normals / np.linalg.norm(normals, axis=1)[:, None]
            file.write(data)
            count += len(data)

        for tri in _source(path, options):
            tri = np.ascontiguousarray(tri, dtype="<f4")
            tri[tri == 0] = 0
            keep, _ = _records(tri)
            tri = tri[keep]
            if bad:
                remove = np.isin(tri.view("V12").reshape(-1, 3), points).any(axis=1)
                removed += int(remove.sum())
                if removed > min(MAX_BAD, audit.faces // 4):
                    raise CutError(FAILED)
                for face in tri[remove].tolist():
                    for i in range(3):
                        a, b = tuple(face[i - 1]), tuple(face[i])
                        if a not in bad and b not in bad:
                            rim[a, b] += 1
                tri = tri[~remove]
            if seams:
                split = []
                indices = np.flatnonzero(np.isin(tri.view("V12").reshape(-1, 3), starts).any(axis=1))
                for index in indices:
                    face = tri[index]
                    for i in range(3):
                        key = tuple(face[i - 1]), tuple(face[i])
                        if key in seams:
                            chain = seams.pop(key)
                            tip = np.broadcast_to(face[i - 2], chain[:-1].shape)
                            emit(np.stack((chain[:-1], chain[1:], tip), axis=1))
                            split.append(index)
                            break
                tri = np.delete(tri, split, axis=0)
            emit(tri)
        for a, b in list(rim):
            if a in bad or b in bad:
                del rim[a, b]
            elif rim[b, a]:
                n = min(rim[a, b], rim[b, a])
                rim[a, b] -= n
                rim[b, a] -= n
        links = list(rim.elements())
        if links:
            for loop in _loops(np.array(links)):
                emit(_patch(loop))
        if straight_only and (seams or count != audit.faces):
            raise CutError(FAILED)
        if not count or count * 50 + 84 > slice_geometry.MAX_STL_BYTES:
            raise CutError(FAILED)
        file.seek(80)
        file.write(count.to_bytes(4, "little"))


def verify_export(path, directory):
    """Validate a generated part after float32 rounding, before publication."""
    audit = inspect(path, {}, directory, lambda *_: None)
    if audit.volume <= 0 or audit.nonmanifold or audit.reversed:
        return False
    if not audit.degenerate:
        return not audit.open
    output = directory / "retriangulated.stl"
    try:
        _write(path, {}, audit, output, straight_only=True)
    except CutError:
        return False
    check = inspect(output, {}, directory, lambda *_: None)
    if check.info()["needsRepair"] or not math.isclose(check.volume, audit.volume, rel_tol=1e-9):
        return False
    output.replace(path)
    return True


def execute(path, options, output, report):
    repair = options["action"] == "repair"
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        audit = inspect(path, options, Path(tmp), lambda p, s: report(p // 3 if repair else p, s))
        info = audit.info()
        if not repair:
            return {"inspection": info}
        if options.get("confirmRepair") is not True or options.get("signature") != info["signature"]:
            raise CutError("Kontrollér modellen igen, og bekræft reparationen.")
        if not info["needsRepair"]:
            raise CutError("Ingen overfladefejl fundet.")
        report(34, "Reparerer en separat STL-kopi")
        if audit.faces <= 120_000 and (audit.reversed or audit.nonmanifold):
            clean = Path(tmp) / "oriented.stl"
            _orient(path, options, clean)
            path = clean
            audit = inspect(path, {}, Path(tmp), lambda p, s: report(35 + p // 5, s))
        target = output / "repaired.stl"
        _write(path, options, audit, target)
        check = inspect(
            target,
            {},
            Path(tmp),
            lambda p, s: report(60 + int(0.38 * p), "Kontrollerer den reparerede kopi"),
        )
        if check.info()["needsRepair"] or check.volume <= 0:
            raise CutError(FAILED)
        return {"parts": ["repaired"], "inspection": check.info()}

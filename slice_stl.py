"""Bounded STL input, preserving facet order for painting and the cut preview."""

import re
import warnings
from itertools import chain
from pathlib import Path

import numpy as np

BLOCK = 4 * 1024**2
RECORD = np.dtype([("normal", "<f4", 3), ("points", "<f4", (3, 3)), ("attribute", "<u2")])
VERTEX = rb"vertex[ \t]+(\S+[ \t]+\S+[ \t]+\S+)\s+"
FACET = re.compile(rb"outer[ \t]+loop\s+" + VERTEX * 3 + rb"endloop\s+endfacet")
INVALID = "STL-filen er ufuldstændig eller har ugyldige trekanter."


def binary_count(path, preview_warnings=None):
    """Recognise binary STLs even when the 80-byte header starts with 'solid'."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        header = stream.read(84)
    count = int.from_bytes(header[80:84], "little")
    if count and 0 <= size - 84 - count * RECORD.itemsize <= 1024:
        return count
    if header.removeprefix(b"\xef\xbb\xbf").lstrip().lower().startswith(b"solid"):
        return None
    available = (size - 84) // RECORD.itemsize
    if preview_warnings is not None and 0 < available < count:
        preview_warnings.add("STL-filen er ufuldstændig. Billedet viser kun de tilgængelige trekanter.")
        return available
    raise ValueError(INVALID)


def _binary(stream, count):
    stream.seek(84)
    while count:
        size = min(count, BLOCK // RECORD.itemsize)
        raw = stream.read(size * RECORD.itemsize)
        if len(raw) != size * RECORD.itemsize:
            raise ValueError(INVALID)
        yield np.frombuffer(raw, dtype=RECORD)["points"].copy()
        count -= size


def _ascii(stream):
    # Finish a complete facet before parsing. A malformed facet must never
    # borrow a fourth vertex from its neighbour, even across a block boundary.
    tail = b""
    faces = 0
    while raw := stream.read(BLOCK):
        block = tail + raw.lower()
        end = block.rfind(b"endfacet")
        if end < 0:
            if len(block) > 65536:
                raise ValueError(INVALID)
            tail = block
            continue
        block, tail = block[: end + 8], block[end + 8 :]
        values = FACET.findall(block)
        if not values or len(values) != block.count(b"endfacet") or len(values) != block.count(b"endloop"):
            raise ValueError(INVALID)
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            try:
                points = np.fromstring(b" ".join(chain.from_iterable(values)), dtype=np.float32, sep=" ")
            except (ValueError, DeprecationWarning) as exc:
                raise ValueError(INVALID) from exc
        if points.size != 9 * len(values):
            raise ValueError(INVALID)
        faces += len(values)
        yield points.reshape(-1, 3, 3)
    if not faces or re.search(rb"(?m)^[ \t]*(?:facet|outer|vertex)\b", tail):
        raise ValueError(INVALID)


def triangles(path, max_faces, *, max_coordinate=1e6, preview_warnings=None):
    """Stream float32 blocks. Only previews may display an incomplete binary mesh."""
    path = Path(path)
    count = binary_count(path, preview_warnings)
    too_large = f"STL-filen har flere end {max_faces:,} trekanter.".replace(",", ".")
    if count is not None and count > max_faces:
        raise ValueError(too_large)
    with path.open("rb") as stream:
        blocks = _ascii(stream) if count is None else _binary(stream, count)
        remaining = max_faces
        for points in blocks:
            remaining -= len(points)
            if remaining < 0:
                raise ValueError(too_large)
            valid = np.isfinite(points).all(axis=(1, 2))
            if not valid.all():
                if preview_warnings is None:
                    raise ValueError(INVALID)
                preview_warnings.add("STL-filen har ugyldige trekanter. Kun de læsbare trekanter vises.")
                points = points[valid]
            if not len(points):
                continue
            if np.max(np.abs(points)) > max_coordinate:
                raise ValueError(INVALID)
            yield points


def mesh(path, max_faces, *, max_coordinate=1e6):
    """Weld identical STL corners before transforms, without decimating the print."""
    import trimesh

    points = np.concatenate(list(triangles(path, max_faces, max_coordinate=max_coordinate))).reshape(-1, 3)
    points[points == 0] = 0  # Canonicalise negative zero before comparing bytes.
    _, selected, faces = np.unique(points.view("V12").ravel(), return_index=True, return_inverse=True)
    return trimesh.Trimesh(vertices=points[selected], faces=faces.reshape(-1, 3), process=False)


def preview_blocks(mesh):
    """Unindexed points in source triangle order, without a second full STL."""
    step = BLOCK // 36
    for start in range(0, len(mesh.faces), step):
        triangles = mesh.vertices[mesh.faces[start : start + step]]
        yield triangles.astype("<f4", copy=False).tobytes()


def binary_records(points):
    """Encode one block of triangles, including normals after the final transform."""
    normal = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
    length = np.linalg.norm(normal, axis=1, keepdims=True)
    np.divide(normal, length, out=normal, where=length > 0)
    records = np.zeros(len(points), dtype=RECORD)
    records["normal"] = normal
    records["points"] = points
    return records.tobytes()


def binary_blocks(mesh):
    """Stream indexed volumes to a printer or viewer without caching all face normals."""
    yield bytes(80) + len(mesh.faces).to_bytes(4, "little")
    step = BLOCK // RECORD.itemsize
    for start in range(0, len(mesh.faces), step):
        triangles = np.asarray(mesh.vertices)[mesh.faces[start : start + step]]
        yield binary_records(triangles)


def write_binary(mesh, path):
    with path.open("wb") as output:
        output.writelines(binary_blocks(mesh))

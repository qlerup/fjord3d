"""Read numeric geometry only for the library turntable. Never execute a scene."""

import math
import posixpath
import struct
import zipfile
from array import array
from collections import Counter
from xml.parsers import expat

import numpy as np

import slice_geometry
import slice_stl

MAX_ARCHIVE_ENTRIES = 8192
MAX_XML = 2 * 1024**3
MAX_SCENE = 512 * 1024**2
BATCH = 50_000
BAD_MESH = "Modellen har ugyldige trekanter."


def indexed(vertices, indices, matrix=None):
    """Expand only one block at a time, including instance transformations."""
    if len(vertices) == 0 or len(indices) == 0 or len(indices) % 3 or len(vertices) % 3:
        raise ValueError(BAD_MESH)
    v = np.asarray(vertices).reshape(-1, 3)
    faces = np.asarray(indices).reshape(-1, 3)
    if faces.min() < 0 or faces.max() >= len(v):
        raise ValueError(BAD_MESH)
    for start in range(0, len(faces), BATCH):
        points = v[faces[start : start + BATCH]]
        if matrix is not None:
            points = points @ matrix[:3, :3].T + matrix[:3, 3]
        yield points


def _scene_parts(path, manifest, start):
    """Read Lychee geometry records and Photon Workshop vertex/face streams."""
    if path.suffix.lower() in {".lys", ".lyt"}:
        size = path.stat().st_size
        remaining = MAX_SCENE
        entries = manifest.get("mangoFiles", {})
        if not isinstance(entries, dict) or len(entries) > MAX_ARCHIVE_ENTRIES:
            raise ValueError(BAD_MESH)
        with path.open("rb") as stream:
            for name, info in entries.items():
                if not name.lower().endswith(".bin") or not isinstance(info, dict):
                    continue
                length, offset = int(info["size"]), int(info["offset"])
                if length < 20 or offset < 0 or start + offset + length > size:
                    continue
                stream.seek(start + offset)
                version, header, ni, nv, flags = struct.unpack("<5I", stream.read(20))
                if (version, header, flags) != (2, 12, 0):
                    continue  # Embedded support data and project settings.
                remaining -= length
                if remaining < 0 or length != 20 + 4 * (ni + nv):
                    raise ValueError(BAD_MESH)
                indices = np.frombuffer(stream.read(4 * ni), "<u4")
                vertices = np.frombuffer(stream.read(4 * nv), "<f4")
                yield vertices, indices
        return

    with zipfile.ZipFile(path) as archive:
        files = [info for info in archive.infolist() if info.filename.lower().endswith(".vf")]
        if len(files) > MAX_ARCHIVE_ENTRIES or sum(f.file_size for f in files) > MAX_SCENE:
            raise ValueError("Scenen er for stor til en miniature.")
        for info in files:
            with archive.open(info) as stream:
                _, axes, version, nv = struct.unpack("<4I", stream.read(16))
                if (axes, version) != (3, 1) or 20 + 4 * nv > info.file_size:
                    raise ValueError(BAD_MESH)
                vertices = np.frombuffer(stream.read(4 * nv), "<f4")
                ni = struct.unpack("<I", stream.read(4))[0]
                if 20 + 4 * (nv + ni) != info.file_size:
                    raise ValueError(BAD_MESH)
                yield vertices, np.frombuffer(stream.read(4 * ni), "<u4")


def scene(path, manifest=None, start=0):
    # Scene assets use local coordinates. Show distinct source meshes together
    # in a contact sheet, without inventing supports or printing transforms.
    parts = list(_scene_parts(path, manifest or {}, start))
    if not parts:
        raise ValueError("Scenen indeholder ingen læsbar 3D-model.")
    cols = math.ceil(math.sqrt(len(parts)))
    bounds = []
    for vertices, _ in parts:
        points = vertices.reshape(-1, 3)
        bounds.append((points.min(axis=0), points.max(axis=0)))
    spacing = 1.08 * max(np.max(hi[:2] - lo[:2]) for lo, hi in bounds)
    for i, ((vertices, faces), (lo, hi)) in enumerate(zip(parts, bounds, strict=True)):
        matrix = np.eye(4)
        matrix[:2, 3] = np.array([i % cols, i // cols]) * spacing - (lo[:2] + hi[:2]) / 2
        matrix[2, 3] = -lo[2]
        yield from indexed(vertices, faces, matrix)


def _document(archive, name):
    """Stream 3MF into packed numeric arrays, never a DOM of every triangle."""
    objects, build = {}, []
    unit = 1.0
    current = None
    depth = 0

    def begin(tag, attrs):
        nonlocal unit, current, depth
        depth += 1
        if depth > 64:
            raise ValueError(BAD_MESH)
        kind = tag.rsplit("}", 1)[-1]
        if kind == "model":
            unit = slice_geometry.UNITS[attrs.get("unit", "millimeter")]
        elif kind == "object":
            current = (array("f"), array("I"), [])
            objects[attrs["id"]] = current
            if len(objects) > MAX_ARCHIVE_ENTRIES:
                raise ValueError(BAD_MESH)
        elif kind == "vertex":
            values = current[0]
            if len(values) >= 3 * 10_000_000:
                raise ValueError(BAD_MESH)
            values.extend((float(attrs["x"]), float(attrs["y"]), float(attrs["z"])))
        elif kind == "triangle":
            values = current[1]
            if len(values) >= 3 * 20_000_000:
                raise ValueError(BAD_MESH)
            values.extend((int(attrs["v1"]), int(attrs["v2"]), int(attrs["v3"])))
        elif kind in {"component", "item"}:
            target = build if kind == "item" else current[2]
            if len(target) >= MAX_ARCHIVE_ENTRIES:
                raise ValueError(BAD_MESH)
            target.append(attrs)

    def end(tag):
        nonlocal depth, current
        if tag.rsplit("}", 1)[-1] == "object":
            current = None
        depth -= 1

    def no_doctype(*_):
        raise ValueError("Ugyldig 3MF XML.")

    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler = begin
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = no_doctype
    with archive.open(name) as stream:
        while data := stream.read(512 * 1024):
            parser.Parse(data, False)
        parser.Parse(b"", True)
    return objects, build, unit


def project(path):
    """Use the first populated plate and resolve only objects in this archive."""
    groups = slice_geometry.plates(path)
    members = next((p["members"] for p in groups if p["members"]), None)
    root = "3d/3dmodel.model"
    instances = Counter()
    budget, visits, triangles = MAX_XML, 4 * MAX_ARCHIVE_ENTRIES, 50_000_000
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) > MAX_ARCHIVE_ENTRIES:
            raise ValueError("For mange filer i 3MF-projektet.")
        names = {i.filename.lower(): i for i in archive.infolist() if i.filename.lower().endswith(".model")}

        def read(name):
            nonlocal budget
            info = names[name]
            budget -= info.file_size
            if budget < 0 or info.file_size > MAX_SCENE:
                raise ValueError("3MF-projektet er for stort til en miniature.")
            return _document(archive, info)

        def visit(item, parent, objects, transform, level):
            nonlocal visits, triangles
            visits -= 1
            if visits < 0 or level > 24:
                raise ValueError("For mange komponenter i 3MF.")
            ref = next((value for key, value in item.items() if key.endswith("}path")), "")
            name = (
                posixpath.normpath(posixpath.join(posixpath.dirname(parent), ref)).lstrip("/").lower()
                if ref
                else parent
            )
            if name != parent:
                objects, _, _ = read(name)
            transform = transform @ slice_geometry._matrix(item)
            vertices, indices, children = objects[item["objectid"]]
            if vertices or indices:
                triangles -= len(indices) // 3
                if triangles < 0:
                    raise ValueError(BAD_MESH)
                yield from indexed(vertices, indices, transform)
            for child in children:
                yield from visit(child, name, objects, transform, level + 1)

        objects, build, unit = read(root)
        for item in build:
            ident = item["objectid"]
            index = instances[ident]
            instances[ident] += 1
            if members and (ident, index) not in members:
                continue
            if item.get("printable", "1").lower() not in ("0", "false"):
                yield from visit(item, root, objects, np.diag([unit, unit, unit, 1.0]), 0)


def obj(path):
    """Read only OBJ positions and faces, with no material or texture I/O."""
    vertices = array("f")
    faces = array("I")
    total = 0
    with path.open("rb") as stream:
        while line := stream.readline(1024 * 1024):
            if len(line) == 1024 * 1024:
                raise ValueError(BAD_MESH)
            line = line.lstrip()
            if not line.startswith((b"v ", b"v\t", b"f ", b"f\t")):
                continue
            fields = line.partition(b"#")[0].split()
            if len(fields) < 4:
                raise ValueError(BAD_MESH)
            if fields[0] == b"v":
                if len(vertices) >= 30_000_000:
                    raise ValueError(BAD_MESH)
                vertices.extend(map(float, fields[1:4]))
                continue
            size = len(vertices) // 3
            polygon = []
            for field in fields[1:]:
                index = int(field.partition(b"/")[0])
                if index == 0 or abs(index) > size:
                    raise ValueError(BAD_MESH)
                polygon.append(index - 1 if index > 0 else size + index)
            for i in range(1, len(polygon) - 1):
                faces.extend((polygon[0], polygon[i], polygon[i + 1]))
            total += len(polygon) - 2
            if total > 25_000_000:
                raise ValueError(BAD_MESH)
            if len(faces) >= 3 * BATCH:
                yield from indexed(vertices, faces)
                faces = array("I")
    if faces:
        yield from indexed(vertices, faces)


def gltf(mesh):
    # glTF uses Y-up. Rotate once before generating both representations.
    for i in range(0, len(mesh.faces), BATCH):
        points = mesh.vertices[mesh.faces[i : i + BATCH]][:, :, [0, 2, 1]]
        points[:, :, 1] *= -1
        yield points


def stl(path, warnings):
    yield from slice_stl.triangles(path, 200_000_000, preview_warnings=warnings, max_coordinate=1e9)

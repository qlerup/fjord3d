"""Import printable 3MF geometry without forwarding uploaded scripts to Studio."""
from array import array
import math
import os
import posixpath
import tempfile
import threading
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import trimesh

import slice_paint
import slice_stl

UNITS = {"micron": .001, "millimeter": 1, "centimeter": 10, "meter": 1000,
         "inch": 25.4, "foot": 304.8}
MAX_FACES = 2_000_000
MAX_PLATE_FACES = 4_000_000
MAX_STL_BYTES = 768 * 1024**2
_LARGE_STL_BYTES = 16 * 1024**2
MAX_MODEL_BYTES = 192 * 1024**2
MAX_PLATE_MODEL_BYTES = 384 * 1024**2
# A multi-plate package can be much larger than the geometry requested by
# one operation. Bound the whole package as well as each decoded selection.
MAX_PROJECT_MODEL_BYTES = 1024**3
MAX_PLATES = 144
# Allow room for the model parts and the separately packed dowels.
MAX_MODELS = 640
# Percentages are a unit conversion, not print dimensions. Allow six
# orders of magnitude either way while keeping the transform invertible.
MIN_SCALE = 0.0001
MAX_SCALE = 100_000_000


def transform(raw):
    if not isinstance(raw, dict):
        raise ValueError("Ugyldig transformation.")
    result = {}
    for key in ("x", "y", "z", "sx", "sy", "sz"):
        scale = key.startswith("s")
        value = raw.get(key, 100 if scale else 0)
        lower, upper = (MIN_SCALE, MAX_SCALE) if scale else (0, 1000)
        if type(value) not in (int, float) or not lower <= abs(value) <= upper:
            raise ValueError("Kontrollér skalaen i procent." if scale else "Positionen må højst være ±1000 mm.")
        result[key] = value
    edits = raw.get("edits", [])
    if not isinstance(edits, list) or len(edits) > 1024:
        raise ValueError("For mange ændrede 3MF-dele.")
    seen = set()
    for edit in edits:
        index = edit.get("part") if isinstance(edit, dict) else None
        matrix = edit.get("matrix") if isinstance(edit, dict) else None
        if (type(index) is not int or index < 0 or index in seen or not isinstance(matrix, list)
                or len(matrix) != 12 or any(type(x) not in (int, float) or not abs(x) <= MAX_SCALE / 100 for x in matrix)):
            raise ValueError("Ugyldig del eller transformation i 3MF-projektet.")
        values = np.linalg.svd(np.array(matrix).reshape(3, 4)[:, :3], compute_uv=False)
        if values[-1] < MIN_SCALE / 100 or values[0] > MAX_SCALE / 100:
            raise ValueError("Ugyldig skalering af en 3MF-del.")
        result.setdefault("edits", []).append({"part": index, "matrix": matrix})
        seen.add(index)
    return result


def _matrix(node):
    raw = node.get("transform")
    if raw is None:
        return np.eye(4)
    numbers = np.array([float(x) for x in raw.split()])
    if numbers.size != 12 or not np.isfinite(numbers).all():
        raise ValueError("Ugyldig 3MF-transformation.")
    matrix = np.eye(4)
    matrix[:3, :] = numbers.reshape(4, 3).T
    return matrix


class ProjectError(ValueError):
    """Import problems with a fixed, user-facing explanation."""


def _model_settings(path):
    with zipfile.ZipFile(path) as archive:
        name = "Metadata/model_settings.config"
        if name not in archive.namelist():
            return ET.Element("config")
        if archive.getinfo(name).file_size > 16_000_000:
            raise ValueError("For store pladedata.")
        raw = archive.read(name)
        if b"<!DOCTYPE" in raw or b"\0" in raw:
            raise ValueError("Ugyldig 3MF XML.")
        return ET.fromstring(raw)


def plates(path):
    return _groups(_model_settings(path))


def _groups(config):
    def metadata(node):
        return {entry.get("key"): entry.get("value") for entry in node.findall("metadata")}
    result = []
    for i, plate in enumerate(config.findall("plate"), 1):
        info = metadata(plate)
        members = set()
        for instance in plate.findall("model_instance"):
            data = metadata(instance)
            members.add((data["object_id"], int(data.get("instance_id", "0"))))
        result.append(dict(name=info.get("plater_name") or f"Plade {i}", members=members))
    return result


def _read_model(archive, member):
    raw = archive.read(member)
    if b"<!DOCTYPE" in raw or b"\0" in raw:
        raise ValueError("Ugyldig 3MF XML.")
    root = ET.fromstring(raw)
    return root, {o.get("id"): o for o in root.findall("{*}resources/{*}object")}


class _PackedModelReader(ET.TreeBuilder):
    """Keep 3MF references, but pack millions of geometry tags as numbers.

    Preserve the original triangle order when reading Studio materials.
    Geometry-only reads can skip colour attributes entirely.
    """

    def __init__(self, chunks, colors):
        super().__init__()
        self.chunks = chunks
        self.colors = colors
        self.mesh = None
        self.count = 0

    def doctype(self, *args):
        raise ValueError("Ugyldig 3MF XML.")

    def start(self, tag, attrs):
        kind = tag.rsplit("}", 1)[-1]
        if self.mesh is not None and kind in ("vertex", "triangle"):
            if kind == "vertex":
                self.vertices.extend(float(attrs[k]) for k in "xyz")
                if len(self.vertices) > 9 * MAX_FACES:
                    raise ValueError("For mange punkter i 3MF.")
            else:
                self.faces.extend(int(attrs[k]) for k in ("v1", "v2", "v3"))
                self.count += 1
                # A material import can select just one of several plates
                # sharing a document. The visitor budgets the selected faces.
                if self.colors is not None:
                    self.colors[self.mesh].append(attrs.get("paint_color", ""))
                elif self.count > MAX_FACES:
                    raise ValueError("For mange trekanter i 3MF.")
            return
        elem = super().start(tag, attrs)
        if kind == "mesh":
            self.mesh = elem
            self.vertices, self.faces = array("d"), array("I")
            if self.colors is not None:
                self.colors[elem] = []
        return elem

    def data(self, data):
        # The model traversal reads attributes, never free text.
        pass

    def end(self, tag):
        kind = tag.rsplit("}", 1)[-1]
        if self.mesh is not None and kind in ("vertex", "triangle"):
            return
        if kind == "mesh":
            self.chunks[self.mesh] = (np.frombuffer(self.vertices, dtype=np.float64).reshape(-1, 3),
                                      np.frombuffer(self.faces, dtype=np.uint32).reshape(-1, 3))
            self.mesh = None
        return super().end(tag)


def _read_packed_model(archive, member, chunks, colors=None):
    parser = ET.XMLParser(target=_PackedModelReader(chunks, colors))
    with archive.open(member) as stream:
        while block := stream.read(1024 * 1024):
            if b"\0" in block:
                raise ValueError("Ugyldig 3MF XML.")
            parser.feed(block)
    root = parser.close()
    return root, {o.get("id"): o for o in root.findall("{*}resources/{*}object")}


def draft_mesh(source):
    """Read one server-resolved volume, without applying the build plate transform."""
    chunks = {}
    try:
        with zipfile.ZipFile(source["archive"]) as archive:
            member = "3D/Objects/" + source["ref"] + ".model"
            _read_packed_model(archive, member, chunks)
        (vertices, faces), = chunks.values()
        if (not len(faces) or 84 + 50 * len(faces) != source["size"] or faces.max() >= len(vertices)
                or not np.isfinite(vertices).all()):
            raise ValueError
    except (OSError, KeyError, ValueError, ET.ParseError, zipfile.BadZipFile) as exc:
        raise ValueError("Den midlertidige 3MF er udløbet eller beskadiget.") from exc
    # The cut verifier uses float32. Keep exactly those corners on subsequent cuts.
    return trimesh.Trimesh(vertices.astype(np.float32), faces, process=False)


class _PackedObjects:
    """Keep independent XML fragments instead of a large live vertex tree."""

    def __init__(self, objects):
        self.data = {key: zlib.compress(ET.tostring(value, encoding="utf-8"), 1)
                     for key, value in objects.items()}

    def get(self, key):
        data = self.data.get(key)
        return ET.fromstring(zlib.decompress(data)) if data else None


_editor_lock = threading.Lock()
_editor_snapshot = None


def _editor_document(archive, member):
    # The editor requests one model per HTTP call. A split project may have
    # hundreds. Share only the last large, immutable document in this process.
    # File access is still checked for every request. Use the already opened
    # descriptor to invalidate the snapshot even on atomic replacement.
    global _editor_snapshot
    info = archive.getinfo(member)
    if info.file_size < 1_000_000 or not archive.filename:
        return _read_model(archive, member)
    st = os.fstat(archive.fp.fileno())
    key = (archive.filename, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns,
           info.filename, info.CRC)
    with _editor_lock:
        if _editor_snapshot and _editor_snapshot[0] == key:
            return _editor_snapshot[1]
        root, objects = _read_model(archive, member)
        items = root.findall("{*}build/{*}item")
        if not 8 <= len(objects) <= 4096 or len(items) > 4096:
            return root, objects
        header = ET.Element("model", unit=root.get("unit", "millimeter"))
        build = ET.SubElement(header, "build")
        for item in items:
            ET.SubElement(build, "item", item.attrib)
        packed = _PackedObjects(objects)
        if sum(map(len, packed.data.values())) <= 32 * 1024**2:
            _editor_snapshot = key, (header, packed)
        return header, packed


def _subtract_negative_parts(meshes, budget):
    """Bake a component's sockets into its own solid before exporting to STL."""
    import manifold3d as md

    def solid(mesh):
        data = md.Mesh64(np.ascontiguousarray(mesh.vertices, dtype=np.float64),
                         np.ascontiguousarray(mesh.faces, dtype=np.uint64))
        body = md.Manifold(data)
        if body.status() != md.Error.NoError and data.merge():
            body = md.Manifold(data)
        if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0:
            raise ProjectError("En del med negative volumener har en ugyldig overflade. Brug Bambu Studio.")
        return body

    def checked_data(body):
        if body.status() != md.Error.NoError or body.is_empty() or body.volume() <= 0 or body.num_tri() > budget:
            raise ProjectError("De negative volumener giver en tom, ugyldig eller for stor model. Brug Bambu Studio.")
        return body.to_mesh64()

    body = md.Manifold.batch_boolean([solid(mesh) for mesh in meshes], md.OpType.Subtract)
    data = checked_data(body)
    # A socket can intersect a wall within one float32 step of an existing
    # edge. Resolve collapsed faces at STL precision before assigning face
    # numbers to the preview, paint and other parts of the plate.
    corners = data.vert_properties[:, :3].astype(np.float32)
    for start in range(0, len(data.tri_verts), 65536):
        points = corners[data.tri_verts[start:start + 65536]].astype(np.float64)
        normal = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
        if (normal == 0).all(axis=1).any():
            data = checked_data(md.Manifold(body.to_mesh()))
            break
    return trimesh.Trimesh(data.vert_properties[:, :3], data.tri_verts, process=False)


def project_mesh(path, paint=None, plate=1, *, first_nonempty=False, structure=None, source_model=None, compact=False):
    """Read an entire printable plate or one original model from our editable 3MF.

    In the editor only, recover the original local vertices. Its validated
    placement and component edits are applied once by the stage or slicer.
    """
    if source_model is not None and (type(source_model) is not int or not 1 <= source_model <= 32):
        raise ProjectError("Ugyldigt modelnummer på pladen.")
    config = _model_settings(path)
    groups = _groups(config)
    if first_nonempty:
        plate = next((i for i, group in enumerate(groups, 1) if group["members"]), 1)
    if type(plate) is not int or not 1 <= plate <= max(1, len(groups)):
        raise ValueError("Ugyldig plade.")
    members = groups[plate-1]["members"] if groups else None
    if groups and len(groups) == 1 and not members:
        members = None
    seen = set()
    instances = {}
    parts = []
    # A thumbnail can show a full plate assembled from individually bounded
    # objects. Keep the smaller selection limit for edits and geometry work.
    thumbnail = first_nonempty and compact and paint is None and source_model is None
    face_limit = MAX_PLATE_FACES if thumbnail else MAX_FACES
    remaining = face_limit
    written = 0
    documents = {}
    chunks = {}
    colors = {} if paint is not None else None
    detail_left = slice_paint.MAX_DETAIL
    visits = 0
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) > 4096 or sum(i.file_size for i in archive.infolist()
                                                 if i.filename.lower().endswith(".model")) > MAX_PROJECT_MODEL_BYTES:
            raise ValueError("3MF-projektet er for stort.")
        names = {p.lower(): p for p in archive.namelist() if p.lower().endswith(".model")}
        bytes_left = MAX_PLATE_MODEL_BYTES if thumbnail else MAX_MODEL_BYTES

        def document(name):
            nonlocal bytes_left
            if name not in documents:
                if name not in names:
                    raise ValueError("Manglende 3MF-model.")
                bytes_left -= archive.getinfo(names[name]).file_size
                if bytes_left < 0:
                    raise ValueError("3MF-projektet er for stort.")
                read = _editor_document if name == main and source_model is not None else _read_model
                if (compact or paint is not None) and read is _read_model:
                    documents[name] = _read_packed_model(archive, names[name], chunks, colors)
                else:
                    documents[name] = read(archive, names[name])
            return documents[name]

        settings = {obj.get("id"): obj for obj in config.findall("object")}

        def part_name(node, default):
            name = node.find("metadata[@key='name']") if node is not None else None
            return (name.get("value") if name is not None else None) or default

        def extruder(node, default):
            material = node.find("metadata[@key='extruder']")
            if material is None or paint is None:
                return default
            value = int(material.get("value", "0"))
            if value < 0:
                raise ProjectError("Ugyldigt filamentnummer i 3MF-projektet.")
            return value or default

        unsupported = ("Pladen har negative dele, modifikatorer eller støttevolumener, som ikke kan kombineres. "
                       "Brug Bambu Studio, så de ikke bliver printet som massive dele.")

        def append_piece(piece, oid, obj):
            nonlocal written
            if written + len(piece.faces) > face_limit:
                raise ValueError("For stor eller ugyldig 3MF-geometri.")
            parts.append(piece)
            if structure is not None:
                root_obj = settings.get(structure[-1]["id"])
                part = next((p for p in root_obj.findall("part") if p.get("id") == oid), None) if root_obj is not None else None
                label = part_name(part, obj.get("name") or f"Del {len(structure[-1]['parts']) + 1}")
                structure[-1]["parts"].append(label[:240])
                structure[-1].setdefault("ranges", []).append([len(parts) - 1, written, len(piece.faces)])
            written += len(piece.faces)

        def visit(item, parent, matrix, depth, color=1, volumes=None, operand=False):
            nonlocal remaining, visits, detail_left
            visits += 1
            if depth > 24 or visits > 4096:
                raise ValueError("For mange komponenter i 3MF.")
            ref = next((v for k, v in item.attrib.items() if k.endswith("}path")), "")
            name = posixpath.normpath(posixpath.join(posixpath.dirname(parent), ref)).lstrip("/").lower() if ref else parent
            obj = document(name)[1].get(item.get("objectid"))
            if obj is None:
                raise ValueError("Manglende 3MF-objekt.")
            placement = matrix if source_model is not None and depth <= 1 else matrix @ _matrix(item)
            oid = item.get("objectid")
            children = obj.findall("{*}components/{*}component")
            mesh = obj.find("{*}mesh")
            if operand and (children or mesh is None):
                raise ProjectError(unsupported)
            if depth == 0 and oid in settings:
                color = extruder(settings[oid], 1)
                volumes = {}
                negative = []
                for part in settings[oid].findall("part"):
                    subtype = part.get("subtype") or part.get("sub_type") or "normal_part"
                    if subtype == "negative_part":
                        negative.append(part.get("id"))
                    elif subtype != "normal_part":
                        raise ProjectError(unsupported)
                    volumes[part.get("id")] = extruder(part, color)
                if negative:
                    # The normal volume owns these cutters. Resolve every ID
                    # in this instance before consuming any of the geometry.
                    refs = {child.get("objectid"): child for child in children}
                    normal = volumes.keys() - set(negative)
                    if (len(normal) != 1 or len(refs) != len(children) or refs.keys() != volumes.keys()
                            or len(volumes) != len(settings[oid].findall("part")) or mesh is not None
                            or source_model is not None):
                        raise ProjectError(unsupported)
                    primary, = normal
                    operands = [visit(refs[key], name, placement, depth + 1, color, volumes, operand=True)
                                for key in [primary, *negative]]
                    piece = _subtract_negative_parts(operands, face_limit - written)
                    if paint is not None and volumes[primary] != 1:
                        value = slice_paint.convert(volumes[primary])
                        paint.update((str(written + i), value) for i in range(len(piece.faces)))
                    append_piece(piece, primary, obj)
                    return
            if volumes:
                color = volumes.get(oid, color)
            for child in children:
                visit(child, name, placement, depth + 1, color, volumes)
            if mesh is None:
                return
            if mesh in chunks:
                v, f = chunks[mesh]
                # Apply instance transforms only to private coordinates.
                v = v.copy()
            else:
                vertices = mesh.findall("{*}vertices/{*}vertex")
                faces = mesh.findall("{*}triangles/{*}triangle")
                if len(faces) > remaining or len(vertices) > 3 * len(faces):
                    raise ValueError("For stor eller ugyldig 3MF-geometri.")
                v = np.array([[float(n.get(k)) for k in "xyz"] for n in vertices])
                f = np.array([[int(n.get(k)) for k in ("v1", "v2", "v3")] for n in faces])
            remaining -= len(f)
            if remaining < 0 or len(v) > 3 * len(f):
                raise ValueError("For stor eller ugyldig 3MF-geometri.")
            if not len(f) or f.min() < 0 or f.max() >= len(v) or not np.isfinite(v).all():
                raise ValueError("Ugyldige trekanter i 3MF.")
            if paint is not None:
                codes = colors[mesh] if mesh in chunks else (face.get("paint_color", "") for face in faces)
                if operand and any(codes):
                    raise ProjectError("Brug Bambu Studio til malede modeller med negative dele.")
                mirrored = np.linalg.det(placement[:3, :3]) < 0
                for index, raw in enumerate(() if operand else codes):
                    if not raw and color == 1:
                        continue
                    code = raw.upper()
                    # Repeated component references may multiply a compact tree
                    # from a small XML document far beyond the editing budget.
                    if len(code) > 2:
                        detail_left -= len(code)
                        if detail_left < 0:
                            raise ProjectError("3MF-projektet indeholder for meget detaljemaling.")
                    try:
                        value = slice_paint.convert(code or color, default=color, mirror=mirrored)
                    except ValueError as exc:
                        raise ProjectError(str(exc)) from exc
                    if value != 1:
                        paint[str(written + index)] = value
            piece = trimesh.Trimesh(v, f, process=False)
            piece.apply_transform(placement)
            if operand:
                return piece
            append_piece(piece, oid, obj)

        main = "3d/3dmodel.model"
        root, _ = document(main)
        scale = UNITS.get(root.get("unit", "millimeter"))
        if not scale:
            raise ValueError("Ukendt 3MF-enhed.")
        for item in root.findall("{*}build/{*}item"):
            oid = item.get("objectid")
            index = instances.get(oid, 0)
            instances[oid] = index + 1
            if members is not None and (oid, index) not in members:
                continue
            seen.add((oid, index))
            if source_model is not None:
                obj = settings.get(oid)
                if obj is None or obj.find(f"metadata[@key='fjord3d_model'][@value='{source_model}']") is None:
                    continue
            if item.get("printable", "1").lower() not in {"0", "false"}:
                if structure is not None:
                    name = part_name(settings.get(oid), f"Objekt {len(structure)+1}")
                    structure.append({"id": oid, "name": name[:240], "parts": []})
                visit(item, main, np.diag([scale, scale, scale, 1]), 0)
    if members and not members.issubset(seen):
        raise ValueError("Ukendt objekt på pladen. Kontrollér 3MF-projektet.")
    if not parts:
        raise ValueError("Projektet har ingen printbare objekter.")
    # visit() references itself. Release its large captured containers now,
    # before the next model on the same print plate is opened.
    documents.clear()
    chunks.clear()
    if colors is not None:
        colors.clear()
    combined = parts[0] if len(parts) == 1 else trimesh.util.concatenate(parts)
    combined.metadata["volume_counts"] = [len(piece.faces) for piece in parts]
    parts.clear()
    return combined


def load(path, *, weld=False):
    if path.suffix.lower() == ".3mf":
        return project_mesh(path)
    if path.stat().st_size >= _LARGE_STL_BYTES:
        count = slice_stl.binary_count(path)
        if count is None:
            return slice_stl.mesh(path, MAX_FACES)
        if weld:
            # Share exact corners before allocating per-vertex transform data.
            # Independent edits still need a separate vertex per source part.
            return slice_stl.mesh(path, count, max_coordinate=np.inf)
    return trimesh.load(str(path), file_type="stl", force="mesh", process=False)


def _basis(params, angles):
    basis = np.diag([params[k] / 100 for k in ("sx", "sy", "sz")] + [1.])
    for angle, axis in zip(angles, np.eye(3)):
        basis = trimesh.transformations.rotation_matrix(math.radians(angle), axis) @ basis
    return basis


def _translation(low, high, params, bed):
    span = high - low
    if not np.isfinite(span).all() or np.any(span < .001):
        raise ValueError("Modellen har ugyldige dimensioner.")
    offset = np.array([params["x"], params["y"]])
    if bed is not None:
        size = np.array(bed)
        offset = offset + size / 2
    return [*(offset - (low[:2] + high[:2]) / 2), params.get("z", 0) - low[2]]


def _check_bounds(bounds, bed):
    if bed is not None:
        lo, hi = bounds
        if np.any(lo[:2] < -.001) or np.any(hi[:2] > np.asarray(bed) + .001) or lo[2] < -.001:
            raise ValueError("Modellen ligger uden for printpladen eller under den.")


def _placed_blocks(source, params, angles, bed):
    """Transform a whole STL without retaining vertices or normals between blocks."""
    basis = _basis(params, angles)
    mirrored = np.linalg.det(basis[:3, :3]) < 0

    def read():
        return slice_stl.triangles(source, max_faces=0xffffffff, max_coordinate=np.inf)

    def scan(blocks):
        low, high = np.full(3, np.inf), np.full(3, -np.inf)
        count = 0
        for points in blocks:
            low = np.minimum(low, points.min(axis=(0, 1)))
            high = np.maximum(high, points.max(axis=(0, 1)))
            count += len(points)
        return np.array([low, high]), count

    # Match the editor's pivot even for a model far from the origin. Computing
    # the pivot before scaling also avoids loss of precision in narrow models.
    original, count = scan(read())
    pivot = original.mean(axis=0)

    def blocks():
        for block in read():
            points = trimesh.transform_points(block.reshape(-1, 3) - pivot, basis).reshape(-1, 3, 3)
            yield points[:, ::-1] if mirrored else points

    if any(angles):
        (low, high), _ = scan(blocks())
    else:
        low, high = np.sort(trimesh.transform_points(original - pivot, basis), axis=0)
    offset = _translation(low, high, params, bed)
    bounds = np.array([low, high]) + offset
    _check_bounds(bounds, bed)
    return bounds, count, (slice_stl.binary_records(points + offset) for points in blocks())


def _check_part(bounds, box, total):
    if total > MAX_PLATE_FACES:
        raise ValueError("Der er for mange trekanter på pladen. Flyt en del til en ny plade.")
    lo, hi = box
    if any(np.all(lo + .001 < b) and np.all(hi - .001 > a) for a, b in bounds):
        raise ValueError(f"Del {len(bounds)+1} overlapper en anden del. Vælg Arrangér under Objekter.")


def place_stl(source, output, params, angles, bed):
    """Write all unpainted solids into a single binary STL, in plate order."""
    items = [dict(path=source, geometry=params, rotation=angles), *params.get("parts", ())]
    # Reject an invalid part without leaving a truncated print input.
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        pending = Path(tmp) / "plate.stl"
        bounds = _write_plate(items, pending, bed)
        pending.replace(output)
    return bounds


def _write_plate(items, output, bed):
    bounds = []
    total = 0
    with output.open("wb") as stream:
        stream.write(bytes(84))
        for item in items:
            path = Path(item["path"])
            g, rotation = item["geometry"], item["rotation"]
            if path.suffix.lower() == ".stl" and not g.get("edits"):
                box, count, blocks = _placed_blocks(path, g, rotation, bed)
            else:
                # Edited 3MF volumes need their original per-part face ranges.
                mesh = _part_mesh(item)
                arrange(mesh, g, rotation, bed)
                box, count = mesh.bounds.copy(), len(mesh.faces)
                blocks = slice_stl.binary_blocks(mesh)
                next(blocks)  # one header for the entire plate
                del mesh
            total += count
            if bounds:
                _check_part(bounds, box, total)
            bounds.append(box)
            stream.writelines(blocks)
            if stream.tell() != 84 + total * slice_stl.RECORD.itemsize:
                raise ValueError("STL-filen blev ændret under slicing.")
        stream.seek(80)
        stream.write(total.to_bytes(4, "little"))
    return bounds


def placement(mesh, params, angles, bed):
    # Keep the original file's pivot when a child moves. Recentring the
    # resulting bounding box would also move every unselected sibling.
    mesh.apply_translation(-mesh.bounds.mean(axis=0))
    basis = _basis(params, angles)
    points = trimesh.transform_points(mesh.vertices, basis)
    return basis, _translation(points.min(axis=0), points.max(axis=0), params, bed)


def arrange(mesh, params, angles, bed):
    basis, translation = placement(mesh, params, angles, bed)
    mesh.apply_transform(basis)
    reflected = np.linalg.det(basis[:3, :3]) < 0
    reversed_parts = set()
    if params.get("edits"):
        # Ranges always come from the server's 3MF traversal, never from a client.
        counts = params.get("volume_counts") or mesh.metadata.get("volume_counts", [])
        if not counts or sum(counts) != len(mesh.faces):
            raise ValueError("3MF-delene passer ikke med den valgte model.")
        starts = np.cumsum([0, *counts])
        inverse = np.linalg.inv(basis)
        for edit in params["edits"]:
            part = edit["part"]
            if part >= len(counts):
                raise ValueError("Den valgte 3MF-del findes ikke.")
            span_faces = slice(starts[part], starts[part + 1])
            vertices = np.unique(mesh.faces[span_faces].ravel())
            local = np.eye(4)
            local[:3, :] = np.array(edit["matrix"]).reshape(3, 4)
            matrix = basis @ local @ inverse
            mesh.vertices[vertices] = trimesh.transform_points(mesh.vertices[vertices], matrix)
            if np.linalg.det(matrix[:3, :3]) < 0:
                mesh.faces[span_faces] = mesh.faces[span_faces, ::-1]
                reversed_parts.add(part)
    if reversed_parts:
        mesh.metadata["mirrored_ranges"] = [(starts[i], starts[i+1]) for i in range(len(counts))
                                              if (i in reversed_parts) != reflected]
    elif reflected:
        mesh.metadata["mirrored_ranges"] = [(0, len(mesh.faces))]
    mesh.apply_translation(translation)
    _check_bounds(mesh.bounds, bed)


def _part_mesh(item):
    source = Path(item["path"])
    if source.suffix.lower() == ".3mf":
        return project_mesh(source, plate=item["source_plate"], source_model=item.get("source_model"), compact=True)
    return load(source, weld=not item["geometry"].get("edits"))


def combine_parts(primary, parts, bed):
    """Keep the offsets seen in the workspace when exporting disconnected solids."""
    meshes, bounds = [primary], [primary.bounds]
    total = len(primary.faces)
    for item in parts:
        mesh = _part_mesh(item)
        total += len(mesh.faces)
        arrange(mesh, item["geometry"], item["rotation"], bed)
        _check_part(bounds, mesh.bounds, total)
        bounds.append(mesh.bounds)
        meshes.append(mesh)
    combined = trimesh.util.concatenate(meshes)
    counts, reversed_ranges = [], []
    offset = 0
    for part in meshes:
        counts.append(len(part.faces))
        reversed_ranges.extend((a + offset, b + offset) for a, b in part.metadata.get("mirrored_ranges", []))
        offset += counts[-1]
    combined.metadata.update(part_counts=counts, mirrored_ranges=reversed_ranges, part_bounds=bounds)
    return combined


def painted_project(mesh, assignments, count, path, other_parts=(), supports=None, *, separate=False):
    """Pass only normalized per-face assignments and printable geometry to Studio."""
    colors = slice_paint.merge(mesh, [assignments, *other_parts], count)
    sizes = mesh.metadata.get("part_counts", [len(mesh.faces)])
    markings = {}
    if supports:
        supports = slice_paint.support_layers(supports, len(sizes))
        markings = slice_paint.merge(mesh, [s["faces"] for s in supports], 3)
        if len(sizes) == 1 or (not separate and len({s["type"] for s in supports}) == 1):
            # Keep assemblies together, including parts intentionally above Z=0.
            sizes = [len(mesh.faces)]
        elif any(abs(lo[2]) > .001 for lo, hi in mesh.metadata["part_bounds"]):
            raise ValueError("Ved forskellige supporttyper skal hvert objekt stå på pladen.")
    else:
        sizes = [len(mesh.faces)]
    mesh.merge_vertices()
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
                   'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        with z.open("3D/3dmodel.model", "w") as model:
            model.write(b'<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
                        b'<resources>')
            config = ET.Element("config")
            start = 0
            for oid, size in enumerate(sizes, 1):
                faces = mesh.faces[start:start+size]
                vertices = mesh.vertices
                if len(sizes) > 1:
                    ids, local = np.unique(faces.ravel(), return_inverse=True)
                    vertices, faces = mesh.vertices[ids], local.reshape(-1, 3)
                model.write(f'<object type="model" id="{oid}"><mesh><vertices>'.encode())
                for x, y, zval in vertices:
                    model.write(f'<vertex x="{x}" y="{y}" z="{zval}"/>'.encode())
                model.write(b'</vertices><triangles>')
                for i, (a, b, c) in enumerate(faces, start):
                    detail = ""
                    if not supports or i in colors:
                        color = colors.get(i, 1)
                        code = slice_paint.code(color) if type(color) is int else color
                        detail = f' paint_color="{code}"'
                    if i in markings:
                        detail += f' paint_supports="{slice_paint.support_code(markings[i])}"'
                    model.write(f'<triangle v1="{a}" v2="{b}" v3="{c}"{detail}/>'.encode())
                model.write(b'</triangles></mesh></object>')
                start += size
                if supports:
                    obj = ET.SubElement(config, "object", id=str(oid))
                    if separate:
                        ET.SubElement(obj, "metadata", key="name", value=f"Fjord3D-{oid}")
                    for key, value in (("enable_support", "1"), ("support_type", supports[oid-1]["type"]),
                                       ("support_style", "default")):
                        ET.SubElement(obj, "metadata", key=key, value=value)
                    ET.SubElement(obj, "part", id=str(oid), subtype="normal_part")
            model.write(b'</resources><build>')
            for oid in range(1, len(sizes)+1):
                model.write(f'<item objectid="{oid}"/>'.encode())
            model.write(b'</build></model>')
        if supports:
            z.writestr("Metadata/model_settings.config", ET.tostring(config))

"""Import printable 3MF geometry without forwarding uploaded scripts to Studio."""
from array import array
import math
import os
import posixpath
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


class _CutModelReader(ET.TreeBuilder):
    """Keep 3MF references, but pack millions of geometry tags as numbers.

    Cutting doesn't use paint or face metadata. Avoid materializing the XML
    element tree and two additional Python lists of lists for every triangle.
    """

    def __init__(self, chunks):
        super().__init__()
        self.chunks = chunks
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
                if self.count > MAX_FACES:
                    raise ValueError("For mange trekanter i 3MF.")
            return
        elem = super().start(tag, attrs)
        if kind == "mesh":
            self.mesh = elem
            self.vertices, self.faces = array("d"), array("I")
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


def _read_cut_model(archive, member, chunks):
    parser = ET.XMLParser(target=_CutModelReader(chunks))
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
            _read_cut_model(archive, member, chunks)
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
    documents = {}
    chunks = {}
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
                if compact and paint is None and read is _read_model:
                    documents[name] = _read_cut_model(archive, names[name], chunks)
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

        def visit(item, parent, matrix, depth, color=1, volumes=None):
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
            if depth == 0 and oid in settings:
                color = extruder(settings[oid], 1)
                volumes = {}
                for part in settings[oid].findall("part"):
                    subtype = part.get("subtype") or part.get("sub_type") or "normal_part"
                    if subtype != "normal_part":
                        raise ProjectError(
                            "Pladen har negative dele, modifikatorer eller støttevolumener. "
                            "Brug Bambu Studio, så de ikke bliver printet som massive dele.")
                    volumes[part.get("id")] = extruder(part, color)
            if volumes:
                color = volumes.get(oid, color)
            for child in obj.findall("{*}components/{*}component"):
                visit(child, name, placement, depth + 1, color, volumes)
            mesh = obj.find("{*}mesh")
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
            first = face_limit - remaining
            remaining -= len(f)
            if remaining < 0 or len(v) > 3 * len(f):
                raise ValueError("For stor eller ugyldig 3MF-geometri.")
            if not len(f) or f.min() < 0 or f.max() >= len(v) or not np.isfinite(v).all():
                raise ValueError("Ugyldige trekanter i 3MF.")
            if paint is not None:
                mirrored = np.linalg.det(placement[:3, :3]) < 0
                for index, face in enumerate(faces):
                    code = face.get("paint_color", "").upper()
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
                        paint[str(first + index)] = value
            piece = trimesh.Trimesh(v, f, process=False)
            piece.apply_transform(placement)
            parts.append(piece)
            if structure is not None:
                root_obj = settings.get(structure[-1]["id"])
                part = next((p for p in root_obj.findall("part") if p.get("id") == oid), None) if root_obj is not None else None
                label = part_name(part, obj.get("name") or f"Del {len(structure[-1]['parts']) + 1}")
                structure[-1]["parts"].append(label[:240])
                structure[-1].setdefault("ranges", []).append([len(parts) - 1, first, len(f)])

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
    combined = parts[0] if len(parts) == 1 else trimesh.util.concatenate(parts)
    combined.metadata["volume_counts"] = [len(piece.faces) for piece in parts]
    return combined


def load(path):
    if path.suffix.lower() == ".3mf":
        return project_mesh(path)
    if path.stat().st_size >= 16 * 1024**2 and slice_stl.binary_count(path) is None:
        return slice_stl.mesh(path, MAX_FACES)
    return trimesh.load(str(path), file_type="stl", force="mesh", process=False)


def placement(mesh, params, angles, bed):
    # Keep the original file's pivot when a child moves. Recentring the
    # resulting bounding box would also move every unselected sibling.
    mesh.apply_translation(-mesh.bounds.mean(axis=0))
    basis = np.diag([params[k] / 100 for k in ("sx", "sy", "sz")] + [1.])
    for angle, axis in zip(angles, np.eye(3)):
        basis = trimesh.transformations.rotation_matrix(math.radians(angle), axis) @ basis
    points = trimesh.transform_points(mesh.vertices, basis)
    low, high = points.min(axis=0), points.max(axis=0)
    span = high - low
    if not np.isfinite(span).all() or np.any(span < .001):
        raise ValueError("Modellen har ugyldige dimensioner.")
    offset = np.array([params["x"], params["y"]])
    if bed is not None:
        size = np.array(bed)
        offset = offset + size / 2
    translation = [*(offset - (low[:2] + high[:2]) / 2), params.get("z", 0) - low[2]]
    return basis, translation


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
    if bed is not None:
        size = np.array(bed)
        lo, hi = mesh.bounds
        if np.any(lo[:2] < -.001) or np.any(hi[:2] > size + .001) or lo[2] < -.001:
            raise ValueError("Modellen ligger uden for printpladen eller under den.")


def combine_parts(primary, parts, bed):
    """Keep the offsets seen in the workspace when exporting disconnected solids."""
    meshes, bounds = [primary], [primary.bounds]
    total = len(primary.faces)
    for i, item in enumerate(parts, 2):
        source = Path(item["path"])
        mesh = (project_mesh(source, plate=item["source_plate"], source_model=item.get("source_model"), compact=True)
                if source.suffix.lower() == ".3mf" else load(source))
        total += len(mesh.faces)
        if total > MAX_PLATE_FACES:
            raise ValueError("Der er for mange trekanter på pladen. Flyt en del til en ny plade.")
        arrange(mesh, item["geometry"], item["rotation"], bed)
        lo, hi = mesh.bounds
        if any(np.all(lo + .001 < b) and np.all(hi - .001 > a) for a,b in bounds):
            raise ValueError(f"Del {i} overlapper en anden del. Vælg Arrangér under Objekter.")
        bounds.append((lo, hi))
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


def painted_project(mesh, assignments, count, path, other_parts=()):
    """Pass only normalized per-face assignments and printable geometry to Studio."""
    colors = slice_paint.merge(mesh, [assignments, *other_parts], count)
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
                        b'<resources><object type="model" id="1"><mesh><vertices>')
            for x, y, zval in mesh.vertices:
                model.write(f'<vertex x="{x}" y="{y}" z="{zval}"/>'.encode())
            model.write(b'</vertices><triangles>')
            for i, (a, b, c) in enumerate(mesh.faces):
                color = colors.get(i, 1)
                code = slice_paint.code(color) if type(color) is int else color
                model.write(f'<triangle v1="{a}" v2="{b}" v3="{c}" paint_color="{code}"/>'.encode())
            model.write(b'</triangles></mesh></object></resources><build><item objectid="1"/></build></model>')
